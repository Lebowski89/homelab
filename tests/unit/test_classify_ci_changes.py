"""Change-aware CI profile classification and fail-closed contracts."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.ci import classify_ci_changes as classifier
from scripts.ci import classify_renovate_docker_tag_only as renovate_classifier

ROOT = Path(__file__).resolve().parents[2]
integration = pytest.mark.integration
RENOVATE_AUTHOR = "renovate[bot]"
QUI_PATH = "ansible/group_vars/all/services/qui.yml"
SONARR_PATH = "ansible/group_vars/all/services/sonarr.yml"
HUGO_TASK_PATH = "ansible/roles/hugo/tasks/main.yml"
CODERABBIT_SCRIPT_PATH = "scripts/ci/coderabbit_retry.py"
CODERABBIT_TEST_PATH = "tests/unit/test_coderabbit_retry.py"
CODERABBIT_CONFIG_PATH = ".coderabbit.yaml"
CODERABBIT_WORKFLOW_PATH = ".github/workflows/coderabbit-review-retry.yml"
CODERABBIT_DOC_PATH = "docs/coderabbit-review-automation.md"
QUI_PREFLIGHT_NODE_ID = (
    "tests/unit/test_service_firewall_preflight.py::test_real_swarm_environment_preview_uses_current_service_context[qui]"
)
DOC_GUIDE_PATH = "docs/guide.md"
DOC_SAFE_PATH = "docs/safe.md"
PUSH_BEFORE_ZERO = "0" * 40
ABSENT_SHA = "f" * 40

GIT_ENV = {
    **classifier.sanitized_git_env(),
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_AUTHOR_NAME": "CI classifier tests",
    "GIT_AUTHOR_EMAIL": "ci-classifier@example.invalid",
    "GIT_COMMITTER_NAME": "CI classifier tests",
    "GIT_COMMITTER_EMAIL": "ci-classifier@example.invalid",
}


def _service_yaml(name: str) -> str:
    stem = Path(name).stem
    return f"---\n{stem}:\n  enabled: true\n  runtime: podman\n  image: example/{stem}:1.0.0\n  deploy:\n    type: container\n"


def _qui_service(extra: str = "") -> str:
    return _service_yaml("qui.yml") + extra


def _targets_service(target_image: str) -> str:
    return f"---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  targets:\n    main:\n      image: {target_image}\n"


def _base_files() -> dict[str, str]:
    files: dict[str, str] = {
        "README.md": "# Repository\n",
        "AI_DISCLOSURE.md": "# AI disclosure\n",
        "docs/guide.md": "# Guide\n",
        "docs/nested/guide.md": "# Nested guide\n",
        "docs/safe.md": "# Safe document\n",
        "docs/coderabbit-review-automation.md": "# CodeRabbit\n",
        "docs/foo.txt": "not markdown\n",
        "docs/ansible/collection-bundles.md": "# Collection bundles\n",
        "docs/ansible/requirements.md": "# Requirements\n",
        "docs/mgt-native-operator.md": "# MGT native operator\n",
        "docs/rocky-storage-daily-use.md": "# Daily storage\n",
        "docs/service-firewall.md": "# Service firewall\n",
        "docs/cheat_sheets/workstation-setup.md": "# Workstation setup\n",
        "docs/testing.md": "# Testing\n",
        "ansible/roles/hugo/README.md": "# Hugo\n",
        HUGO_TASK_PATH: "---\n- name: Hugo placeholder\n  ansible.builtin.debug:\n    msg: ok\n",
        "terraform/README.md": "# Terraform\n",
        "terraform/module/README.md": "# Terraform module\n",
        ".github/workflows/README.md": "# Workflows\n",
        "molecule/README.md": "# Molecule\n",
        "ansible/group_vars/all/services/README.md": "# Services\n",
        "ansible/roles/service_common/tasks/main.yml": "---\n- name: Common role\n  ansible.builtin.debug:\n    msg: ok\n",
        "ansible/roles/app_state_backup/tasks/main.yml": "---\n- name: Backup role\n  ansible.builtin.debug:\n    msg: ok\n",
        "ansible/roles/service_firewall/tasks/main.yml": "---\n- name: Firewall role\n  ansible.builtin.debug:\n    msg: ok\n",
        "ansible/roles/mgt_firewall/tasks/main.yml": "---\n- name: MGT firewall role\n  ansible.builtin.debug:\n    msg: ok\n",
        "ansible/roles/podman_services/tasks/main.yml": "---\n- name: Podman role\n  ansible.builtin.debug:\n    msg: ok\n",
        "ansible/roles/docker_services/tasks/main.yml": "---\n- name: Docker role\n  ansible.builtin.debug:\n    msg: ok\n",
        "ansible/roles/system/tasks/main.yml": "---\n- name: System role\n  ansible.builtin.debug:\n    msg: ok\n",
        "ansible/playbook.yml": "---\n- hosts: all\n  gather_facts: false\n",
        "scripts/other.py": "print('other')\n",
        "scripts/ci/classify_ci_changes.py": "# classifier placeholder\n",
        "scripts/ci/classify_renovate_docker_tag_only.py": "# renovate classifier placeholder\n",
        "tests/conftest.py": "# conftest placeholder\n",
        "tests/integration-durations.json": '{"modules": {}}\n',
        "tests/unit/test_ci_test_execution.py": "# execution tests placeholder\n",
        "tests/unit/test_classify_ci_changes.py": "# classifier tests placeholder\n",
        "tests/unit/test_classify_renovate_docker_tag_only.py": "# renovate tests placeholder\n",
        ".github/workflows/lint.yml": "---\nname: Lint\n",
        "pyproject.toml": "[tool.ruff]\n",
    }
    for path in classifier.CI_UTILITY_BUNDLES["coderabbit_retry"]["paths"]:
        files.setdefault(path, f"# ci utility placeholder: {path}\n")
    for name in classifier.ORDINARY_SERVICE_FILES:
        files[f"ansible/group_vars/all/services/{name}"] = _service_yaml(name)
    for special in ("haproxy", "alloy", "romm", "authelia", "prometheus", "traefik"):
        files[f"ansible/group_vars/all/services/{special}.yml"] = (
            f"---\n{special}:\n  enabled: true\n  runtime: docker\n  image: example/{special}:1.0.0\n"
        )
    return files


def _git(repository: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
        env=GIT_ENV,
    )


def _apply_changes(repository: Path, changes: dict[str, str | None]) -> None:
    for relative_path, content in changes.items():
        path = repository / relative_path
        if content is None:
            if path.exists() or path.is_symlink():
                path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _commit(repository: Path, message: str, changes: dict[str, str | None] | None = None) -> str:
    if changes:
        _apply_changes(repository, changes)
    _git(repository, "add", "-A")
    _git(repository, "commit", "-m", message)
    return _git(repository, "rev-parse", "HEAD").stdout.strip()


def _modified(repository: Path, paths: list[str]) -> dict[str, str]:
    return {path: (repository / path).read_text(encoding="utf-8") + "\n# changed\n" for path in paths}


def _init_repo(repository: Path, files: dict[str, str]) -> tuple[Path, str]:
    repository.mkdir(parents=True, exist_ok=True)
    _git(repository, "init", "-b", "main")
    _git(repository, "config", "user.name", "CI classifier tests")
    _git(repository, "config", "user.email", "ci-classifier@example.invalid")
    _apply_changes(repository, files)
    base_sha = _commit(repository, "base")
    return repository, base_sha


@pytest.fixture(scope="session")
def repo_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    template = tmp_path_factory.mktemp("ci-classifier-template")
    _init_repo(template, _base_files())
    return template


@pytest.fixture
def repo(tmp_path: Path, repo_template: Path) -> tuple[Path, str]:
    destination = tmp_path / "repo"
    shutil.copytree(repo_template, destination)
    base_sha = _git(destination, "rev-parse", "HEAD").stdout.strip()
    return destination, base_sha


def _classify_pr(
    repository: Path,
    base_sha: str,
    head_sha: str,
    *,
    author: str = "maintainer",
    labels_json: str = "[]",
    force: bool = False,
) -> classifier.Classification:
    return classifier.classify(
        event_name="pull_request",
        repository=repository,
        pr_author=author,
        base_sha=base_sha,
        head_sha=head_sha,
        pr_labels_json=labels_json,
        force_full_regression=force,
    )


def _classify_push(
    repository: Path,
    before_sha: str,
    head_sha: str,
    *,
    labels_json: str = "[]",
    force: bool = False,
) -> classifier.Classification:
    return classifier.classify(
        event_name="push",
        repository=repository,
        push_before_sha=before_sha,
        head_sha=head_sha,
        pr_labels_json=labels_json,
        force_full_regression=force,
    )


def _assert_sentinel_matrix(classification: classifier.Classification) -> None:
    assert classification.test_matrix == [{"name": "none", "mode": "none", "needs_ansible": False, "pytest_args": []}]


def _assert_full_regression(classification: classifier.Classification) -> None:
    assert classification.profile == "full_regression"
    assert classification.quality_mode == "full_regression"
    assert classification.quality_needs_ansible is True
    assert classification.quality_needs_molecule is True
    assert classification.quality_needs_python_lint is True
    assert classification.quality_ansible_lint_target == "ansible"
    assert classification.run_tests is True
    assert classification.renovate_docker_tag_only is False
    assert [job["name"] for job in classification.test_matrix] == [
        "unit",
        "operator",
        "integration-0",
        "integration-1",
        "integration-2",
        "integration-3",
    ]
    assert all(job["mode"] == "pytest" and job["needs_ansible"] is True for job in classification.test_matrix)


@integration
@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "AI_DISCLOSURE.md",
        "docs/guide.md",
        "docs/nested/guide.md",
        "docs/coderabbit-review-automation.md",
        "ansible/roles/hugo/README.md",
        "terraform/README.md",
        "terraform/module/README.md",
    ],
)
def test_docs_only_allows_safe_markdown_paths(repo: tuple[Path, str], path: str) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "docs update", _modified(repository, [path]))

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == "docs_only"
    assert classification.quality_mode == "docs_only"
    assert classification.quality_needs_ansible is False
    assert classification.quality_needs_molecule is False
    assert classification.quality_needs_python_lint is False
    assert classification.quality_ansible_lint_target == ""
    assert classification.run_tests is False
    assert classification.renovate_docker_tag_only is False
    assert classification.comparison_base == base_sha
    assert path in classification.changed_files
    _assert_sentinel_matrix(classification)


@integration
@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        "ansible/AGENTS.md",
        "ansible/group_vars/all/services/README.md",
        ".github/workflows/README.md",
        "molecule/README.md",
        "docs/ansible/collection-bundles.md",
        "docs/ansible/requirements.md",
        "docs/mgt-native-operator.md",
        "docs/rocky-storage-daily-use.md",
        "docs/service-firewall.md",
        "docs/cheat_sheets/workstation-setup.md",
        "docs/testing.md",
        "docs/foo.txt",
    ],
)
def test_excluded_or_operational_docs_never_use_docs_only(repo: tuple[Path, str], path: str) -> None:
    repository, base_sha = repo
    existing = repository / path
    changes = _modified(repository, [path]) if existing.exists() else {path: "# excluded operational document\n"}
    head_sha = _commit(repository, "excluded doc update", changes)

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
@pytest.mark.parametrize(
    "path",
    [
        CODERABBIT_SCRIPT_PATH,
        CODERABBIT_TEST_PATH,
        CODERABBIT_CONFIG_PATH,
        CODERABBIT_WORKFLOW_PATH,
    ],
)
def test_isolated_ci_utility_changes_use_ci_utility_profile(repo: tuple[Path, str], path: str) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "ci utility update", _modified(repository, [path]))

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == "ci_utility"
    assert classification.quality_mode == "ci_utility"
    assert classification.quality_needs_ansible is False
    assert classification.quality_needs_molecule is False
    assert classification.quality_needs_python_lint is True
    assert classification.quality_ansible_lint_target == ""
    assert classification.run_tests is True
    assert classification.renovate_docker_tag_only is False
    assert classification.comparison_base == base_sha
    assert classification.test_matrix == [
        {
            "name": "ci-utility",
            "mode": "pytest",
            "needs_ansible": False,
            "pytest_args": [
                "tests/unit/test_coderabbit_retry.py",
                "--durations=30",
                "--durations-min=1",
            ],
        }
    ]


@integration
@pytest.mark.parametrize("path", [QUI_PATH, SONARR_PATH])
def test_ordinary_service_definitions_use_service_definition_profile(repo: tuple[Path, str], path: str) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "service update", _modified(repository, [path]))

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == "service_definition"
    assert classification.quality_mode == "service_definition"
    assert classification.quality_needs_ansible is True
    assert classification.quality_needs_molecule is False
    assert classification.quality_needs_python_lint is True
    assert classification.quality_ansible_lint_target == "ansible"
    assert classification.run_tests is True
    assert classification.renovate_docker_tag_only is False
    assert [job["name"] for job in classification.test_matrix] == ["unit", "service-integration"]
    assert all(job["mode"] == "pytest" and job["needs_ansible"] is True for job in classification.test_matrix)
    unit, integration_job = classification.test_matrix
    assert unit["pytest_args"] == ["tests/unit", "-m", "not integration", "--durations=30", "--durations-min=1"]
    assert integration_job["pytest_args"] == [
        "tests/unit/test_service_catalog_action.py",
        "tests/unit/test_service_catalog_filter.py",
        "tests/unit/test_renovate_container_images.py",
        "tests/unit/test_controller_podman_contract.py",
        "tests/unit/test_container_host_defaults.py",
        "tests/unit/test_service_prepare.py",
        "tests/unit/test_scoped_operations.py",
        "tests/unit/test_haproxy_cutover_batch.py",
        "tests/unit/test_worker_backend_firewall.py",
        "tests/unit/test_mgt_firewall.py",
        QUI_PREFLIGHT_NODE_ID,
        "-m",
        "integration",
        "--durations=30",
        "--durations-min=1",
    ]


@integration
def test_every_ordinary_service_allowlisted_definition_is_recognized(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    paths = [f"ansible/group_vars/all/services/{name}" for name in classifier.ORDINARY_SERVICE_FILES]
    head_sha = _commit(repository, "update all ordinary services", _modified(repository, paths))

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == "service_definition"
    assert set(classification.changed_files) == set(paths)


@integration
@pytest.mark.parametrize(
    "path",
    [
        "ansible/group_vars/all/services/haproxy.yml",
        "ansible/group_vars/all/services/alloy.yml",
        "ansible/group_vars/all/services/romm.yml",
        "ansible/group_vars/all/services/authelia.yml",
        "ansible/group_vars/all/services/prometheus.yml",
        "ansible/group_vars/all/services/traefik.yml",
    ],
)
def test_special_service_definitions_require_full_regression(repo: tuple[Path, str], path: str) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "special service update", _modified(repository, [path]))

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
@pytest.mark.parametrize(
    ("label", "old", "new"),
    [
        ("runtime-native", "  runtime: podman\n", "  runtime: native\n"),
        ("prepare", "  runtime: podman\n", "  runtime: podman\n  prepare: true\n"),
        ("firewall", "  runtime: podman\n", "  runtime: podman\n  firewall: true\n"),
        ("protected", "  runtime: podman\n", "  runtime: podman\n  protected: true\n"),
        ("network-mode-host", "  runtime: podman\n", "  runtime: podman\n  network_mode: host\n"),
        ("privileged", "  runtime: podman\n", "  runtime: podman\n  privileged: true\n"),
    ],
)
def test_service_content_guard_rejects_disallowed_runtime_or_privilege_patterns(
    repo: tuple[Path, str],
    label: str,
    old: str,
    new: str,
) -> None:
    repository, base_sha = repo
    content = (repository / QUI_PATH).read_text(encoding="utf-8")
    assert old in content
    head_sha = _commit(repository, f"service {label}", {QUI_PATH: content.replace(old, new, 1)})

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == "full_regression"
    assert "strict YAML" in classification.reason


@integration
def test_service_content_guard_rejects_disallowed_base_content_even_when_removed(tmp_path: Path) -> None:
    base_content = "---\nqui:\n  enabled: true\n  runtime: native\n  image: example/qui:1.0.0\n"
    head_content = base_content.replace("runtime: native", "runtime: podman")
    repository, base_sha = _init_repo(tmp_path / "custom", {QUI_PATH: base_content})
    head_sha = _commit(repository, "make service safer", {QUI_PATH: head_content})

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
def test_added_and_deleted_service_yaml_require_full_regression(
    repo: tuple[Path, str],
    repo_template: Path,
) -> None:
    repository, base_sha = repo
    added = _commit(
        repository,
        "add service",
        {"ansible/group_vars/all/services/newservice.yml": _service_yaml("newservice.yml")},
    )
    _assert_full_regression(_classify_pr(repository, base_sha, added))

    repository2 = repository.parent / "repo-deleted"
    shutil.copytree(repo_template, repository2)
    deleted = _commit(repository2, "delete service", {QUI_PATH: None})
    _assert_full_regression(_classify_pr(repository2, base_sha, deleted))


@integration
def test_isolated_hugo_role_uses_isolated_role_profile(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "hugo update", _modified(repository, [HUGO_TASK_PATH]))

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == "isolated_role"
    assert classification.quality_mode == "isolated_role"
    assert classification.quality_needs_ansible is True
    assert classification.quality_needs_molecule is False
    assert classification.quality_needs_python_lint is True
    assert classification.quality_ansible_lint_target == "ansible/roles/hugo"
    assert classification.run_tests is True
    assert classification.renovate_docker_tag_only is False
    assert classification.test_matrix == [
        {
            "name": "unit",
            "mode": "pytest",
            "needs_ansible": True,
            "pytest_args": ["tests/unit", "-m", "not integration", "--durations=30", "--durations-min=1"],
        },
        {
            "name": "role-integration",
            "mode": "pytest",
            "needs_ansible": True,
            "pytest_args": [
                "tests/unit/test_services_host_contract.py",
                "-m",
                "integration",
                "--durations=30",
                "--durations-min=1",
            ],
        },
    ]


@integration
@pytest.mark.parametrize(
    "path",
    [
        "ansible/roles/service_common/tasks/main.yml",
        "ansible/roles/app_state_backup/tasks/main.yml",
        "ansible/roles/service_firewall/tasks/main.yml",
        "ansible/roles/mgt_firewall/tasks/main.yml",
        "ansible/roles/podman_services/tasks/main.yml",
        "ansible/roles/docker_services/tasks/main.yml",
        "ansible/roles/system/tasks/main.yml",
    ],
)
def test_shared_storage_backup_security_firewall_network_runtime_roles_require_full_regression(
    repo: tuple[Path, str],
    path: str,
) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "role update", _modified(repository, [path]))

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
@pytest.mark.parametrize(
    "path",
    [
        "scripts/ci/classify_ci_changes.py",
        "scripts/ci/classify_renovate_docker_tag_only.py",
        "tests/conftest.py",
        "tests/integration-durations.json",
        "tests/unit/test_ci_test_execution.py",
        "tests/unit/test_classify_ci_changes.py",
        "tests/unit/test_classify_renovate_docker_tag_only.py",
        ".github/workflows/lint.yml",
        "pyproject.toml",
    ],
)
def test_classifier_shared_test_infra_and_ci_orchestration_paths_require_full_regression(
    repo: tuple[Path, str],
    path: str,
) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "shared infrastructure update", _modified(repository, [path]))

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
@pytest.mark.parametrize(
    "changes",
    [
        {"ansible/playbook.yml": "---\n- hosts: all\n  gather_facts: false\n# changed\n"},
        {"scripts/other.py": "print('other')\n# changed\n"},
        {"docs/foo.txt": "not markdown\n# changed\n"},
        {"opentofu/main.tf": 'resource "example" "changed" {}\n'},
    ],
)
def test_unknown_paths_require_full_regression(repo: tuple[Path, str], changes: dict[str, str]) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "unknown change", changes)

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
@pytest.mark.parametrize(
    ("paths", "expected_profile"),
    [
        ([DOC_GUIDE_PATH, CODERABBIT_SCRIPT_PATH], "ci_utility"),
        ([CODERABBIT_DOC_PATH, CODERABBIT_SCRIPT_PATH], "ci_utility"),
        ([DOC_GUIDE_PATH, QUI_PATH], "service_definition"),
        ([DOC_GUIDE_PATH, HUGO_TASK_PATH], "isolated_role"),
        ([CODERABBIT_SCRIPT_PATH, QUI_PATH], "full_regression"),
        ([QUI_PATH, HUGO_TASK_PATH], "full_regression"),
        ([CODERABBIT_SCRIPT_PATH, HUGO_TASK_PATH], "full_regression"),
        ([DOC_GUIDE_PATH, "ansible/playbook.yml"], "full_regression"),
        ([CODERABBIT_SCRIPT_PATH, "ansible/playbook.yml"], "full_regression"),
        ([QUI_PATH, "ansible/playbook.yml"], "full_regression"),
        ([HUGO_TASK_PATH, "ansible/playbook.yml"], "full_regression"),
    ],
)
def test_mixed_changes_select_only_compatible_reduced_profiles(
    repo: tuple[Path, str],
    paths: list[str],
    expected_profile: str,
) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "mixed change", _modified(repository, paths))

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == expected_profile


@integration
def test_rename_crossing_from_role_into_docs_requires_full_regression(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    source = "ansible/roles/service_common/tasks/main.yml"
    target = repository / "docs/moved.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    (repository / source).rename(target)
    head_sha = _commit(repository, "rename role file into docs")

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
def test_rename_from_safe_doc_to_excluded_agents_requires_full_regression(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    (repository / DOC_SAFE_PATH).rename(repository / "AGENTS.md")
    head_sha = _commit(repository, "rename doc to AGENTS")

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
def test_rename_across_ci_utility_and_doc_categories_requires_full_regression(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    (repository / CODERABBIT_SCRIPT_PATH).rename(repository / "docs/renamed-ci.py")
    head_sha = _commit(repository, "rename CI utility to docs")

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)


@integration
@pytest.mark.parametrize(
    ("source", "target"),
    [
        (CODERABBIT_SCRIPT_PATH, ".coderabbit.yaml"),
        (CODERABBIT_SCRIPT_PATH, "tests/unit/test_coderabbit_retry.py"),
        (HUGO_TASK_PATH, "ansible/roles/hugo/tasks/other.yml"),
    ],
)
def test_non_doc_rename_within_reduced_category_requires_full_regression(
    tmp_path: Path,
    source: str,
    target: str,
) -> None:
    repository, base_sha = _init_repo(tmp_path / "rename-repo", {source: "# source content\n"})
    destination = repository / target
    destination.parent.mkdir(parents=True, exist_ok=True)
    (repository / source).rename(destination)
    head_sha = _commit(repository, "rename non-doc file")

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)
    assert "rename of non-documentation path" in classification.reason


@integration
def test_same_category_doc_rename_and_doc_deletion_remain_docs_only(
    repo: tuple[Path, str],
    repo_template: Path,
) -> None:
    repository, base_sha = repo
    (repository / DOC_GUIDE_PATH).rename(repository / "docs/guide-renamed.md")
    head_sha = _commit(repository, "rename doc")
    assert _classify_pr(repository, base_sha, head_sha).profile == "docs_only"

    repository2 = repository.parent / "repo-doc-delete"
    shutil.copytree(repo_template, repository2)
    deleted = _commit(repository2, "delete doc", {DOC_SAFE_PATH: None})
    assert _classify_pr(repository2, base_sha, deleted).profile == "docs_only"


@integration
def test_deleting_service_or_ci_utility_file_requires_full_regression(
    repo: tuple[Path, str],
    repo_template: Path,
) -> None:
    repository, base_sha = repo
    deleted_service = _commit(repository, "delete service", {QUI_PATH: None})
    _assert_full_regression(_classify_pr(repository, base_sha, deleted_service))

    repository2 = repository.parent / "repo-delete-ci"
    shutil.copytree(repo_template, repository2)
    deleted_utility = _commit(repository2, "delete ci utility", {CODERABBIT_SCRIPT_PATH: None})
    _assert_full_regression(_classify_pr(repository2, base_sha, deleted_utility))


@integration
@pytest.mark.parametrize(
    "kwargs",
    [
        {"base_sha": "not-a-sha"},
        {"head_sha": "not-a-sha"},
        {"base_sha": ABSENT_SHA},
        {"head_sha": ABSENT_SHA},
        {"pr_labels_json": "not-json"},
        {"pr_labels_json": "{}"},
        {"pr_labels_json": "[1]"},
        {"pr_labels_json": '"docs_only"'},
        {"event_name": "schedule"},
        {"event_name": ""},
        {"same_revision": True},
    ],
)
def test_missing_or_invalid_pull_request_comparison_data_requires_full_regression(
    repo: tuple[Path, str],
    kwargs: dict[str, object],
) -> None:
    repository, base_sha = repo
    options = dict(kwargs)
    event_name = str(options.pop("event_name", "pull_request"))
    base_sha_value = str(options.pop("base_sha", base_sha))
    head_sha_value = base_sha if options.pop("same_revision", False) else str(options.pop("head_sha", base_sha))
    labels_json = str(options.pop("pr_labels_json", "[]"))
    assert not options
    classification = classifier.classify(
        event_name=event_name,
        repository=repository,
        pr_author="maintainer",
        base_sha=base_sha_value,
        head_sha=head_sha_value,
        pr_labels_json=labels_json,
    )
    _assert_full_regression(classification)


@integration
def test_workflow_dispatch_always_selects_full_regression(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "docs update", _modified(repository, [DOC_GUIDE_PATH]))
    classification = classifier.classify(
        event_name="workflow_dispatch",
        repository=repository,
        base_sha=base_sha,
        head_sha=head_sha,
    )
    _assert_full_regression(classification)


@integration
@pytest.mark.parametrize(
    ("before_sha", "head_mode"),
    [
        ("", "valid"),
        ("not-a-sha", "valid"),
        (PUSH_BEFORE_ZERO, "valid"),
        (ABSENT_SHA, "valid"),
        ("valid", "malformed"),
        ("valid", "same"),
    ],
)
def test_missing_or_invalid_push_comparison_data_requires_full_regression(
    repo: tuple[Path, str],
    before_sha: str,
    head_mode: str,
) -> None:
    repository, base_sha = repo
    resolved_before = base_sha if before_sha == "valid" else before_sha
    if head_mode == "valid":
        head_sha = _commit(repository, "docs update", _modified(repository, [DOC_GUIDE_PATH]))
    elif head_mode == "malformed":
        head_sha = "not-a-sha"
    else:
        head_sha = base_sha
    classification = _classify_push(repository, resolved_before, head_sha)
    _assert_full_regression(classification)


@integration
def test_multi_commit_pull_request_evaluates_complete_merge_base_range(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    _commit(repository, "ci utility change", _modified(repository, [CODERABBIT_SCRIPT_PATH]))
    head_sha = _commit(repository, "docs change", _modified(repository, [DOC_GUIDE_PATH]))

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == "ci_utility"
    assert classification.comparison_base == base_sha


@integration
def test_diverged_base_branch_evaluates_only_merge_base_to_head_diff(repo: tuple[Path, str]) -> None:
    repository, original_base = repo
    _git(repository, "checkout", "-b", "feature")
    _commit(repository, "feature service change", _modified(repository, [QUI_PATH]))
    feature_head = _commit(repository, "feature docs change", _modified(repository, [DOC_GUIDE_PATH]))
    _git(repository, "checkout", "main")
    main_head = _commit(repository, "main unrelated change", _modified(repository, ["ansible/playbook.yml"]))

    classification = _classify_pr(repository, main_head, feature_head)

    assert classification.profile == "service_definition"
    assert classification.comparison_base == original_base


@integration
@pytest.mark.parametrize("labels_json", ["[]", "null"])
def test_push_main_allows_verified_docs_only_exemption(repo: tuple[Path, str], labels_json: str) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "docs update", _modified(repository, [DOC_GUIDE_PATH]))

    classification = _classify_push(repository, base_sha, head_sha, labels_json=labels_json)

    assert classification.profile == "docs_only"
    assert classification.run_tests is False
    assert classification.renovate_docker_tag_only is False
    assert classification.comparison_base == base_sha
    _assert_sentinel_matrix(classification)


@integration
@pytest.mark.parametrize(
    "paths",
    [
        [QUI_PATH],
        [CODERABBIT_SCRIPT_PATH],
        [HUGO_TASK_PATH],
        ["ansible/playbook.yml"],
        ["scripts/other.py"],
        [DOC_GUIDE_PATH, "ansible/playbook.yml"],
        [SONARR_PATH],
    ],
)
def test_push_main_requires_full_regression_for_non_doc_changes(
    repo: tuple[Path, str],
    paths: list[str],
) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "push change", _modified(repository, paths))

    classification = _classify_push(repository, base_sha, head_sha)

    _assert_full_regression(classification)
    assert classification.comparison_base == base_sha


@integration
def test_manual_full_regression_label_and_flag_override_all_reduced_profiles(
    repo: tuple[Path, str],
    repo_template: Path,
) -> None:
    repository, base_sha = repo
    docs_head = _commit(repository, "docs update", _modified(repository, [DOC_GUIDE_PATH]))
    labeled = _classify_pr(repository, base_sha, docs_head, labels_json=json.dumps([classifier.FULL_REGRESSION_LABEL]))
    _assert_full_regression(labeled)
    forced = _classify_pr(repository, base_sha, docs_head, force=True)
    _assert_full_regression(forced)

    for index, path in enumerate((CODERABBIT_SCRIPT_PATH, QUI_PATH, HUGO_TASK_PATH)):
        other = repository.parent / f"repo-override-{index}"
        shutil.copytree(repo_template, other)
        head = _commit(other, "reduced change", _modified(other, [path]))
        reduced = _classify_pr(other, base_sha, head)
        assert reduced.profile != "full_regression"
        _assert_full_regression(_classify_pr(other, base_sha, head, labels_json=json.dumps([classifier.FULL_REGRESSION_LABEL])))
        _assert_full_regression(_classify_pr(other, base_sha, head, force=True))

    repository2 = repository.parent / "repo-renovate"
    shutil.copytree(repo_template, repository2)
    base_content = (repository2 / QUI_PATH).read_text(encoding="utf-8")
    tag_head = _commit(
        repository2,
        "renovate tag update",
        {QUI_PATH: base_content.replace("example/qui:1.0.0", "example/qui:1.1.0")},
    )
    labeled_tag = _classify_pr(
        repository2,
        base_sha,
        tag_head,
        author=RENOVATE_AUTHOR,
        labels_json=json.dumps([classifier.FULL_REGRESSION_LABEL]),
    )
    _assert_full_regression(labeled_tag)
    forced_tag = _classify_pr(repository2, base_sha, tag_head, author=RENOVATE_AUTHOR, force=True)
    _assert_full_regression(forced_tag)
    assert _classify_pr(repository2, base_sha, tag_head, author=RENOVATE_AUTHOR).profile == "renovate_tag_only"


@integration
def test_renovate_tag_only_pull_request_compatibility_is_preserved(repo: tuple[Path, str]) -> None:
    repository, base_sha = repo
    base_content = (repository / QUI_PATH).read_text(encoding="utf-8")
    head_sha = _commit(
        repository,
        "renovate tag update",
        {QUI_PATH: base_content.replace("example/qui:1.0.0", "example/qui:1.1.0")},
    )

    classification = _classify_pr(repository, base_sha, head_sha, author=RENOVATE_AUTHOR)

    assert classification.profile == "renovate_tag_only"
    assert classification.quality_mode == "renovate_tag_only"
    assert classification.quality_needs_ansible is False
    assert classification.quality_needs_molecule is False
    assert classification.quality_needs_python_lint is False
    assert classification.quality_ansible_lint_target == ""
    assert classification.run_tests is False
    assert classification.renovate_docker_tag_only is True
    assert classification.comparison_base == base_sha
    assert classification.changed_files == (QUI_PATH,)
    _assert_sentinel_matrix(classification)

    human = _classify_pr(repository, base_sha, head_sha)
    assert human.profile == "service_definition"
    assert human.renovate_docker_tag_only is False


@integration
def test_local_advisory_mode_combines_committed_staged_unstaged_and_untracked_changes(
    repo: tuple[Path, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, base_sha = repo
    _git(repository, "checkout", "-b", "feature")
    committed = _modified(repository, [DOC_GUIDE_PATH])
    _commit(repository, "committed doc update", committed)
    (repository / CODERABBIT_SCRIPT_PATH).write_text(
        (repository / CODERABBIT_SCRIPT_PATH).read_text(encoding="utf-8") + "\n# staged\n",
        encoding="utf-8",
    )
    _git(repository, "add", CODERABBIT_SCRIPT_PATH)
    (repository / "docs/nested/guide.md").write_text("# unstaged\n", encoding="utf-8")
    untracked_path = repository / "docs/new-untracked.md"
    untracked_path.write_text("# untracked\n", encoding="utf-8")

    status_before = _git(repository, "status", "--porcelain=v1").stdout
    classification, paths = classifier.classify_local(repository=repository, base_ref="main")
    status_after = _git(repository, "status", "--porcelain=v1").stdout

    assert status_before == status_after
    assert classification.profile == "ci_utility"
    assert classification.comparison_base == base_sha
    assert set(paths) == {
        DOC_GUIDE_PATH,
        CODERABBIT_SCRIPT_PATH,
        "docs/nested/guide.md",
        "docs/new-untracked.md",
    }

    exit_code = classifier.main(["--local", "--base-ref", "main", "--json", "--repository", str(repository)])
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["profile"] == "ci_utility"
    assert payload["reason"]
    assert set(payload["evaluated_paths"]) == set(paths)
    assert any("pytest" in command for command in payload["recommended_commands"])
    assert any("ruff" in command for command in payload["recommended_commands"])
    assert any("yamllint" in command for command in payload["recommended_commands"])
    assert _git(repository, "status", "--porcelain=v1").stdout == status_before


@integration
def test_local_advisory_mode_prints_commands_for_full_regression_without_mutating_repo(
    repo: tuple[Path, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, _ = repo
    (repository / "unknown-file.txt").write_text("unexpected\n", encoding="utf-8")
    status_before = _git(repository, "status", "--porcelain=v1").stdout

    exit_code = classifier.main(["--local", "--base-ref", "main", "--repository", str(repository)])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "Profile: full_regression" in output
    assert "Reason:" in output
    assert "Evaluated paths:" in output
    assert "unknown-file.txt" in output
    assert "Recommended local validation commands:" in output
    for tool in ("pytest", "ruff", "yamllint", "ansible-lint"):
        assert tool in output
    assert _git(repository, "status", "--porcelain=v1").stdout == status_before


@integration
def test_local_advisory_mode_fails_closed_for_missing_base_ref(repo: tuple[Path, str]) -> None:
    repository, _ = repo
    classification, paths = classifier.classify_local(repository=repository, base_ref="missing-ref")
    _assert_full_regression(classification)
    assert paths == ()


@integration
def test_github_outputs_use_random_delimiter_for_renovate_and_summary_table(
    repo: tuple[Path, str],
    tmp_path: Path,
) -> None:
    repository, base_sha = repo
    base_content = (repository / QUI_PATH).read_text(encoding="utf-8")
    head_sha = _commit(
        repository,
        "renovate tag update",
        {QUI_PATH: base_content.replace("example/qui:1.0.0", "example/qui:1.1.0")},
    )
    output_path = tmp_path / "github-output"
    summary_path = tmp_path / "summary.md"
    summary_path.write_text("existing summary\n", encoding="utf-8")

    exit_code = classifier.main(
        [
            "--event-name",
            "pull_request",
            "--pr-author",
            RENOVATE_AUTHOR,
            "--base-sha",
            base_sha,
            "--head-sha",
            head_sha,
            "--pr-labels-json",
            "[]",
            "--repository",
            str(repository),
            "--github-output",
            str(output_path),
            "--summary-file",
            str(summary_path),
        ]
    )

    assert exit_code == 0
    lines = output_path.read_text(encoding="utf-8").splitlines()
    assert "profile=renovate_tag_only" in lines
    assert "quality_mode=renovate_tag_only" in lines
    assert "quality_needs_ansible=false" in lines
    assert "quality_needs_molecule=false" in lines
    assert "quality_needs_python_lint=false" in lines
    assert "quality_ansible_lint_target=" in lines
    assert "run_tests=false" in lines
    assert "renovate_docker_tag_only=true" in lines
    assert f"comparison_base={base_sha}" in lines
    matrix_line = next(line for line in lines if line.startswith("test_matrix="))
    assert json.loads(matrix_line.split("=", 1)[1]) == [{"name": "none", "mode": "none", "needs_ansible": False, "pytest_args": []}]
    header = next(line for line in lines if line.startswith("changed_files<<"))
    delimiter = header.split("<<", 1)[1]
    assert re.fullmatch(r"CHANGED_FILES_[0-9a-f]{24}", delimiter)
    header_index = lines.index(header)
    footer_index = lines.index(delimiter)
    assert lines[header_index + 1 : footer_index] == [QUI_PATH]

    summary = summary_path.read_text(encoding="utf-8")
    assert summary.startswith("existing summary\n")
    assert "| Profile | Reason | Changed files | Selected stages |" in summary
    assert "| `renovate_tag_only` |" in summary
    assert QUI_PATH in summary
    assert "Renovate tag-only validation" in summary


@integration
def test_non_renovate_outputs_do_not_emit_filenames_and_sanitize_reason(
    repo: tuple[Path, str],
    repo_template: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "docs update", _modified(repository, [DOC_GUIDE_PATH]))
    output_path = tmp_path / "github-output"
    exit_code = classifier.main(
        [
            "--event-name",
            "pull_request",
            "--pr-author",
            "maintainer",
            "--base-sha",
            base_sha,
            "--head-sha",
            head_sha,
            "--pr-labels-json",
            "[]",
            "--repository",
            str(repository),
            "--github-output",
            str(output_path),
        ]
    )
    assert exit_code == 0
    lines = output_path.read_text(encoding="utf-8").splitlines()
    assert "profile=docs_only" in lines
    assert "changed_files=" in lines
    assert not any(line.startswith("changed_files<<") for line in lines)

    repository2 = repository.parent / "repo-control"
    shutil.copytree(repo_template, repository2)
    malicious = "docs/evil\nprofile=docs_only.md"
    head2 = _commit(repository2, "malicious path", {malicious: "text\n"})
    output2 = tmp_path / "github-output-2"
    assert (
        classifier.main(
            [
                "--event-name",
                "pull_request",
                "--pr-author",
                "maintainer",
                "--base-sha",
                base_sha,
                "--head-sha",
                head2,
                "--pr-labels-json",
                "[]",
                "--repository",
                str(repository2),
                "--github-output",
                str(output2),
            ]
        )
        == 0
    )
    capsys.readouterr()
    lines2 = output2.read_text(encoding="utf-8").splitlines()
    assert "profile=full_regression" in lines2
    assert "profile=docs_only" not in lines2
    assert all("\n" not in line and "\r" not in line for line in lines2)


@integration
@pytest.mark.parametrize(
    ("base_content", "head_content", "expected_profile"),
    [
        (
            _qui_service(),
            _qui_service().replace("example/qui:1.0.0", "example/qui:2.0.0"),
            "service_definition",
        ),
        (_qui_service(), _qui_service("  description: Safe description\n"), "service_definition"),
        (_qui_service(), _qui_service("  tags: [alpha, beta]\n"), "service_definition"),
        (
            _qui_service(),
            _qui_service('  healthcheck:\n    test:\n      - CMD-SHELL\n      - "true"\n'),
            "service_definition",
        ),
        (_qui_service(), _qui_service("  shm_size: 1gb\n"), "service_definition"),
        (
            _targets_service("example/qui:1.0.0"),
            _targets_service("example/qui:2.0.0"),
            "service_definition",
        ),
        (
            "---\nqui:\n  runtime: podman\n  enabled: yes\n  image: example/qui:1.0.0\n",
            "---\nqui: {runtime: 'podman', enabled: true, image: \"example/qui:1.0.0\"}\n",
            "service_definition",
        ),
        (_qui_service(), _qui_service().replace("  runtime: podman\n", "  runtime: docker\n"), "full_regression"),
        (_qui_service(), _qui_service().replace("  runtime: podman\n", "  runtime: native\n"), "full_regression"),
        (
            _qui_service(),
            _qui_service().replace("  runtime: podman\n", '  runtime: "{{ runtime }}"\n'),
            "full_regression",
        ),
        (
            _qui_service(),
            _qui_service().replace("  enabled: true\n", "  enabled: false\n"),
            "full_regression",
        ),
        (
            _qui_service(),
            _qui_service().replace("  enabled: true\n", "  enabled: 1\n"),
            "full_regression",
        ),
        (
            _qui_service(),
            _qui_service().replace("example/qui:1.0.0", '"{{ image }}"'),
            "full_regression",
        ),
        (_qui_service(), _qui_service('  description: "{{ description }}"\n'), "full_regression"),
        (_qui_service(), _qui_service('  tags: [alpha, ""]\n'), "full_regression"),
        (_qui_service(), _qui_service('  healthcheck: "{{ healthcheck }}"\n'), "full_regression"),
        (_qui_service(), _qui_service("  shm_size: true\n"), "full_regression"),
        (
            _qui_service(),
            _qui_service("  volumes:\n    data:\n      type: bind\n"),
            "full_regression",
        ),
        (
            _qui_service('  network_mode: "container:gluetun"\n'),
            _qui_service('  network_mode: "container:other"\n'),
            "full_regression",
        ),
        (_qui_service(), _qui_service("  network_mode: host\n"), "full_regression"),
        (
            _qui_service(),
            _qui_service("  targets:\n    main:\n      image: example/qui:1.0.0\n"),
            "full_regression",
        ),
        (_targets_service("example/qui:1.0.0"), _qui_service(), "full_regression"),
        (
            _targets_service("example/qui:1.0.0"),
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  targets:\n"
            "    main:\n      image: example/qui:1.0.0\n"
            "    extra:\n      image: example/qui:1.0.0\n",
            "full_regression",
        ),
        (
            _targets_service("example/qui:1.0.0"),
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  targets:\n"
            "    main:\n      runtime: native\n      image: example/qui:1.0.0\n",
            "full_regression",
        ),
        (
            _targets_service("example/qui:1.0.0"),
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  targets:\n"
            "    main:\n      image: example/qui:1.0.0\n      deploy:\n        type: container\n",
            "full_regression",
        ),
        (
            _qui_service(),
            "---\nqui:\n  runtime: podman\n  image: !!str example/qui:1.0.0\n",
            "full_regression",
        ),
        (
            _qui_service(),
            "---\nqui:\n  runtime: podman\n  description: &desc safe\n  image: example/qui:1.0.0\n  tags: [*desc]\n",
            "full_regression",
        ),
        (
            _qui_service(),
            "---\nqui:\n  runtime: podman\n  runtime: podman\n  image: example/qui:1.0.0\n",
            "full_regression",
        ),
        (
            _qui_service(),
            "---\nqui:\n  <<: {runtime: podman}\n  runtime: podman\n  image: example/qui:1.0.0\n",
            "full_regression",
        ),
        (
            _qui_service(),
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  true: value\n",
            "full_regression",
        ),
        (
            _qui_service(),
            _qui_service() + "---\nother:\n  runtime: podman\n",
            "full_regression",
        ),
        (
            _qui_service(),
            "---\nqui:\n  image: example/qui:1.0.0\n",
            "full_regression",
        ),
        (_qui_service(), "---\nqui: [\n", "full_regression"),
        (
            _qui_service(),
            _qui_service().replace("  runtime: podman\n", '  runtime: "native"\n'),
            "full_regression",
        ),
        (
            _qui_service(),
            _qui_service().replace("  runtime: podman\n", "  runtime: 'native'\n"),
            "full_regression",
        ),
        (_qui_service(), _qui_service('  "firewall": true\n'), "full_regression"),
        (_qui_service(), _qui_service("  privileged: yes\n"), "full_regression"),
        (_qui_service(), _qui_service("  privileged: on\n"), "full_regression"),
        (_qui_service(), _qui_service('  privileged: "true"\n'), "full_regression"),
        (
            _qui_service(),
            "---\nqui: {runtime: native, image: example/qui:1.0.0}\n",
            "full_regression",
        ),
        (
            _qui_service(),
            "---\nqui: {runtime: podman, privileged: yes, image: example/qui:1.0.0}\n",
            "full_regression",
        ),
        (
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  volumes:\n    media:\n      type: bind\n      read_only: true\n",
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  volumes:\n    media:\n      type: bind\n      read_only: false\n",
            "full_regression",
        ),
        (
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  deploy:\n"
            "    execution:\n      storage_mount:\n        dataset: matrix/data\n"
            "        mountpoint: /mnt/matrix/data\n",
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  deploy:\n"
            "    execution:\n      storage_mount:\n        dataset: other/data\n"
            "        mountpoint: /mnt/matrix/data\n",
            "full_regression",
        ),
        (
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  deploy:\n"
            "    execution:\n      storage_mount:\n        dataset: matrix/data\n"
            "        mountpoint: /mnt/matrix/data\n",
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  deploy:\n"
            "    execution:\n      storage_mount:\n        dataset: matrix/data\n"
            "        mountpoint: /mnt/other\n",
            "full_regression",
        ),
        (
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  ports:\n"
            "    web_backend:\n      exposure: private\n      published: 22608\n      target: 7476\n",
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  ports:\n"
            "    web_backend:\n      exposure: public\n      published: 22608\n      target: 7476\n",
            "full_regression",
        ),
        (
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  traefik:\n    enable: true\n    exposure: private\n",
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  traefik:\n    enable: true\n    exposure: public\n",
            "full_regression",
        ),
        (
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  environment:\n    AUTH: enabled\n",
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  environment:\n    AUTH: disabled\n",
            "full_regression",
        ),
        (
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  infisical:\n"
            "    secrets_map:\n      - var: postgres_user\n        path: /Postgres\n        name: USER\n",
            "---\nqui:\n  runtime: podman\n  image: example/qui:1.0.0\n  infisical:\n"
            "    secrets_map:\n      - var: postgres_user\n        path: /Postgres\n        name: ADMIN\n",
            "full_regression",
        ),
        (
            _qui_service(),
            _qui_service().replace("  image: example/qui:1.0.0\n", ""),
            "full_regression",
        ),
    ],
)
def test_service_yaml_strict_structural_and_safe_field_policy(
    tmp_path: Path,
    base_content: str,
    head_content: str,
    expected_profile: str,
) -> None:
    repository, base_sha = _init_repo(tmp_path / "service-policy", {QUI_PATH: base_content})
    head_sha = _commit(repository, "service policy change", {QUI_PATH: head_content})

    classification = _classify_pr(repository, base_sha, head_sha)

    assert classification.profile == expected_profile


@integration
def test_service_validation_fails_closed_when_pyyaml_is_unavailable(
    repo: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository, base_sha = repo
    head_sha = _commit(repository, "service update", _modified(repository, [QUI_PATH]))
    monkeypatch.setattr(classifier, "yaml", None)

    classification = _classify_pr(repository, base_sha, head_sha)

    _assert_full_regression(classification)
    assert "PyYAML is unavailable for strict YAML service validation" in classification.reason


@integration
def test_git_repository_environment_isolation_for_all_classifiers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_a, base_a = _init_repo(
        tmp_path / "repo_a",
        {QUI_PATH: _service_yaml("qui.yml"), DOC_GUIDE_PATH: "# Guide\n"},
    )
    _git(repo_a, "checkout", "-b", "feature")
    current_service = (repo_a / QUI_PATH).read_text(encoding="utf-8")
    head_a = _commit(
        repo_a,
        "tag update",
        {QUI_PATH: current_service.replace("example/qui:1.0.0", "example/qui:1.1.0")},
    )
    repo_b, _ = _init_repo(
        tmp_path / "repo_b",
        {"README.md": "# B\n", DOC_GUIDE_PATH: "# B guide\n"},
    )
    (repo_b / DOC_GUIDE_PATH).write_text("# B staged\n", encoding="utf-8")
    _git(repo_b, "add", DOC_GUIDE_PATH)
    (repo_b / "README.md").write_text("# B uncommitted\n", encoding="utf-8")
    (repo_b / "untracked.txt").write_text("untracked\n", encoding="utf-8")
    head_b_before = _git(repo_b, "rev-parse", "HEAD").stdout.strip()
    index_b_before = _git(repo_b, "ls-files", "-s").stdout
    status_b_before = _git(repo_b, "status", "--porcelain=v1").stdout
    readme_b_before = (repo_b / "README.md").read_bytes()
    guide_b_before = (repo_b / DOC_GUIDE_PATH).read_bytes()
    untracked_b_before = (repo_b / "untracked.txt").read_bytes()

    monkeypatch.setenv("GIT_DIR", str(repo_b / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo_b))
    monkeypatch.setenv("GIT_COMMON_DIR", str(repo_b / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo_b / ".git/index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(repo_b / ".git/objects"))
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", str(repo_b / ".git/objects"))

    classification = _classify_pr(repo_a, base_a, head_a)
    local_classification, local_paths = classifier.classify_local(repository=repo_a, base_ref="main")
    renovate_classification = renovate_classifier.classify(
        event_name="pull_request",
        pr_author=RENOVATE_AUTHOR,
        base_sha=base_a,
        head_sha=head_a,
        repository=repo_a,
    )

    assert classification.profile == "service_definition"
    assert classification.comparison_base == base_a
    assert local_classification.profile == "service_definition"
    assert local_paths == (QUI_PATH,)
    assert renovate_classification.renovate_docker_tag_only is True
    assert renovate_classification.changed_files == (QUI_PATH,)
    assert renovate_classification.comparison_base == base_a
    assert _git(repo_b, "rev-parse", "HEAD").stdout.strip() == head_b_before
    assert _git(repo_b, "ls-files", "-s").stdout == index_b_before
    assert _git(repo_b, "status", "--porcelain=v1").stdout == status_b_before
    assert (repo_b / "README.md").read_bytes() == readme_b_before
    assert (repo_b / DOC_GUIDE_PATH).read_bytes() == guide_b_before
    assert (repo_b / "untracked.txt").read_bytes() == untracked_b_before


@integration
@pytest.mark.parametrize(
    ("path", "appended", "expected_exit"),
    [
        ("ansible/roles/hugo/README.md", "| `True` |    \n", 0),
        ("ansible/roles/hugo/README.md", "Prose line   \n", 1),
        ("docs/guide.md", "| table |   \n", 1),
        ("docs/guide.md", "Prose line   \n", 1),
        ("ansible/roles/hugo/README.md", "Prose line\r\n", 1),
        ("ansible/roles/hugo/README.md", " \tIndented\n", 1),
        ("ansible/roles/hugo/README.md", "<<<<<<< HEAD\n", 1),
        ("docs/guide.md", ">>>>>>> branch\n", 1),
    ],
)
def test_validate_docs_generated_readme_and_handwritten_rules(
    repo: tuple[Path, str],
    capsys: pytest.CaptureFixture[str],
    path: str,
    appended: str,
    expected_exit: int,
) -> None:
    repository, base_sha = repo
    original = (repository / path).read_text(encoding="utf-8")
    head_sha = _commit(repository, "documentation update", {path: original + appended})

    exit_code = classifier.main(
        [
            "--validate-docs",
            "--comparison-base",
            base_sha,
            "--head-sha",
            head_sha,
            "--repository",
            str(repository),
        ]
    )

    capsys.readouterr()
    assert exit_code == expected_exit


def test_validate_docs_rejects_malformed_shas_without_git_access() -> None:
    errors = classifier.validate_docs(ROOT, "not-a-sha", "not-a-sha")
    assert errors


def test_github_output_delimiters_are_unique() -> None:
    classification = classifier.Classification(
        profile="renovate_tag_only",
        reason="verified",
        quality_mode="renovate_tag_only",
        quality_needs_ansible=False,
        quality_needs_molecule=False,
        quality_needs_python_lint=False,
        quality_ansible_lint_target="",
        run_tests=False,
        test_matrix=classifier.test_matrix_for_profile("renovate_tag_only"),
        renovate_docker_tag_only=True,
        comparison_base="a" * 40,
        changed_files=(QUI_PATH,),
    )
    first = classifier._format_github_outputs(classification)
    second = classifier._format_github_outputs(classification)
    delimiters = {line.split("<<", 1)[1] for line in (first + second).splitlines() if line.startswith("changed_files<<")}
    assert len(delimiters) == 2
    assert all(re.fullmatch(r"CHANGED_FILES_[0-9a-f]{24}", delimiter) for delimiter in delimiters)


def test_test_matrix_and_recommendations_use_matched_ci_bundles_and_role_dynamically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        classifier.CI_UTILITY_BUNDLES,
        "alpha",
        {
            "paths": ("scripts/ci/alpha.py", "tests/unit/test_alpha.py"),
            "pytest_targets": ("tests/unit/test_beta.py", "tests/unit/test_alpha.py"),
        },
    )
    monkeypatch.setitem(
        classifier.CI_UTILITY_BUNDLES,
        "beta",
        {
            "paths": ("scripts/ci/beta.py", "tests/unit/test_beta.py"),
            "pytest_targets": ("tests/unit/test_beta.py", "tests/unit/test_gamma.py"),
        },
    )

    matched_matrix = classifier.test_matrix_for_profile("ci_utility", ci_utility_bundles=("beta", "alpha"))
    assert matched_matrix == [
        {
            "name": "ci-utility",
            "mode": "pytest",
            "needs_ansible": False,
            "pytest_args": [
                "tests/unit/test_alpha.py",
                "tests/unit/test_beta.py",
                "tests/unit/test_gamma.py",
                "--durations=30",
                "--durations-min=1",
            ],
        }
    ]
    default_matrix = classifier.test_matrix_for_profile("ci_utility")
    default_args = default_matrix[0]["pytest_args"]
    assert "tests/unit/test_alpha.py" in default_args
    assert "tests/unit/test_beta.py" in default_args
    assert "tests/unit/test_gamma.py" in default_args
    assert "tests/unit/test_coderabbit_retry.py" in default_args

    dynamic = classifier._make_classification("ci_utility", "reason", ci_utility_bundles=("alpha",))
    assert dynamic.ci_utility_bundles == ("alpha",)
    assert dynamic.test_matrix[0]["pytest_args"] == [
        "tests/unit/test_alpha.py",
        "tests/unit/test_beta.py",
        "--durations=30",
        "--durations-min=1",
    ]
    ci_commands = classifier._recommended_commands("ci_utility", "a" * 40, ci_utility_bundles=("alpha",))
    assert ci_commands == dynamic.recommended_commands
    assert any(
        "pytest" in command and "tests/unit/test_alpha.py" in command and "tests/unit/test_beta.py" in command for command in ci_commands
    )
    assert all("test_gamma.py" not in command for command in ci_commands)

    monkeypatch.setitem(
        classifier.ISOLATED_ROLES,
        "demo",
        {
            "prefix": "ansible/roles/demo/",
            "ansible_lint_target": "ansible/roles/demo",
            "integration_targets": ("tests/unit/test_demo_one.py", "tests/unit/test_demo_two.py"),
        },
    )
    isolated_matrix = classifier.test_matrix_for_profile("isolated_role", isolated_role="demo")
    assert isolated_matrix[1]["pytest_args"] == [
        "tests/unit/test_demo_one.py",
        "tests/unit/test_demo_two.py",
        "-m",
        "integration",
        "--durations=30",
        "--durations-min=1",
    ]
    isolated = classifier._make_classification("isolated_role", "reason", isolated_role="demo")
    assert isolated.isolated_role == "demo"
    assert isolated.quality_ansible_lint_target == "ansible/roles/demo"
    role_commands = classifier._recommended_commands("isolated_role", "a" * 40, isolated_role="demo")
    assert role_commands == isolated.recommended_commands
    assert any("ansible-lint" in command and "ansible/roles/demo" in command for command in role_commands)
    assert any(
        "pytest" in command and "tests/unit/test_demo_one.py" in command and "tests/unit/test_demo_two.py" in command
        for command in role_commands
    )
    assert all("hugo" not in command for command in role_commands)
    default_isolated = classifier.test_matrix_for_profile("isolated_role")
    assert "tests/unit/test_services_host_contract.py" in default_isolated[1]["pytest_args"]


def test_docs_only_recommended_commands_match_ci_validation() -> None:
    comparison_base = "a" * 40
    commands = classifier._recommended_commands("docs_only", comparison_base)
    assert commands == (
        f"python3 scripts/ci/classify_ci_changes.py --validate-docs --comparison-base {comparison_base} --head-sha HEAD",
        "python3 scripts/ci/check_repo_policy_guards.py",
    )
    fallback = classifier._recommended_commands("docs_only", "not-a-sha")
    assert fallback == ("git diff --check", "python3 scripts/ci/check_repo_policy_guards.py")


def test_ci_utility_paths_are_disjoint_from_safe_docs() -> None:
    assert classifier.CI_UTILITY_PATH_TO_BUNDLE
    assert not [path for path in classifier.CI_UTILITY_PATH_TO_BUNDLE if classifier.is_safe_doc_path(path)]
    assert CODERABBIT_DOC_PATH not in classifier.CI_UTILITY_PATH_TO_BUNDLE
    assert classifier.is_safe_doc_path(CODERABBIT_DOC_PATH)


def test_real_repository_allowlists_and_workflow_contracts_are_consistent() -> None:
    assert len(classifier.ORDINARY_SERVICE_FILES) == 21
    assert len(set(classifier.ORDINARY_SERVICE_FILES)) == 21
    for name in classifier.ORDINARY_SERVICE_FILES:
        service_path = ROOT / "ansible/group_vars/all/services" / name
        assert service_path.is_file()
        assert f"ansible/group_vars/all/services/{name}" in classifier.ORDINARY_SERVICE_PATHS
        document = classifier._load_strict_service_yaml(service_path.read_text(encoding="utf-8"))
        classifier._validate_service_structure(next(iter(document.values())))
    for bundle in classifier.CI_UTILITY_BUNDLES.values():
        for path in bundle["paths"]:
            assert (ROOT / path).is_file(), path
        for target in bundle["pytest_targets"]:
            assert (ROOT / target).exists(), target
    for config in classifier.ISOLATED_ROLES.values():
        assert (ROOT / config["prefix"]).is_dir()
        assert (ROOT / config["ansible_lint_target"]).is_dir()
        for target in config["integration_targets"]:
            assert (ROOT / target).is_file()

    allowed_doc_samples = (
        "README.md",
        "AI_DISCLOSURE.md",
        "docs/testing-guide.md",
        "docs/nested/guide.md",
        "ansible/roles/hugo/README.md",
        "terraform/module/README.md",
    )
    for sample in allowed_doc_samples:
        assert classifier.is_safe_doc_path(sample), sample
    rejected_doc_samples = (
        "AGENTS.md",
        "ansible/AGENTS.md",
        "docs/../AGENTS.md",
        "docs/../secret.md",
        "docs/foo.txt",
        "docs/ansible/collection-bundles.md",
        "docs/ansible/requirements.md",
        "docs/mgt-native-operator.md",
        "docs/rocky-storage-daily-use.md",
        "docs/service-firewall.md",
        "docs/cheat_sheets/workstation-setup.md",
        "docs/testing.md",
        "molecule/README.md",
        ".github/workflows/README.md",
        "ansible/group_vars/all/services/README.md",
    )
    for sample in rejected_doc_samples:
        assert not classifier.is_safe_doc_path(sample), sample

    for profile in classifier.PROFILES:
        matrix = classifier.test_matrix_for_profile(profile)
        assert matrix
        for job in matrix:
            assert set(job) == {"name", "mode", "needs_ansible", "pytest_args"}
            assert job["mode"] in {"none", "pytest"}
            assert isinstance(job["needs_ansible"], bool)
            if job["mode"] == "pytest":
                assert job["pytest_args"]
                assert all(isinstance(arg, str) and "\n" not in arg for arg in job["pytest_args"])
            else:
                assert job["pytest_args"] == []
            skip_next = False
            for arg in job["pytest_args"]:
                if skip_next:
                    skip_next = False
                    continue
                if arg == "-m":
                    skip_next = True
                    continue
                if arg.startswith("-"):
                    continue
                if "/" in arg:
                    path_part, _, node_part = arg.partition("::")
                    file_path = ROOT / path_part
                    assert file_path.exists(), (profile, arg)
                    if node_part:
                        function_name = node_part.split("[", 1)[0].split("::")[-1]
                        assert re.search(
                            rf"^def {re.escape(function_name)}\s*\(",
                            file_path.read_text(encoding="utf-8"),
                            re.MULTILINE,
                        ), (profile, arg)

    full_matrix = classifier.test_matrix_for_profile("full_regression")
    assert [job["name"] for job in full_matrix] == [
        "unit",
        "operator",
        "integration-0",
        "integration-1",
        "integration-2",
        "integration-3",
    ]
    shards = []
    for job in full_matrix:
        if job["name"].startswith("integration-"):
            matches = [arg for arg in job["pytest_args"] if arg.startswith("--integration-shard=")]
            assert len(matches) == 1
            index_text, count_text = matches[0].split("=", 1)[1].split("/")
            shards.append((int(index_text), int(count_text)))
            assert "--ignore=tests/unit/test_haproxy_operator_workflow.py" in job["pytest_args"]
    assert shards == [(0, 4), (1, 4), (2, 4), (3, 4)]
    assert len(set(shards)) == 4
    service_definition_matrix = classifier.test_matrix_for_profile("service_definition")
    service_integration_job = next(job for job in service_definition_matrix if job["name"] == "service-integration")
    assert QUI_PREFLIGHT_NODE_ID in service_integration_job["pytest_args"]
    service_definition_commands = classifier._recommended_commands("service_definition", "a" * 40)
    assert any(QUI_PREFLIGHT_NODE_ID in command for command in service_definition_commands)

    workflow = yaml.load((ROOT / ".github/workflows/lint.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"]["cancel-in-progress"] == "true"
    assert "workflow_dispatch" in workflow["on"]
    plan_steps = workflow["jobs"]["plan"]["steps"]
    classify_step = next(step for step in plan_steps if step.get("id") == "classify")
    assert "PR_AUTHOR" in classify_step["env"]
    assert "PR_BASE_SHA" in classify_step["env"]
    assert "PR_HEAD_SHA" in classify_step["env"]
    assert "PUSH_BEFORE_SHA" in classify_step["env"]
    assert "PR_LABELS_JSON" in classify_step["env"]
    assert "--event-name" in classify_step["run"]
    assert "--pr-labels-json" in classify_step["run"]
    assert '--github-output "$GITHUB_OUTPUT"' in classify_step["run"]
    assert '--summary-file "$GITHUB_STEP_SUMMARY"' in classify_step["run"]
    for job_name, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            run_script = step.get("run", "")
            assert "${{" not in run_script, (job_name, step.get("name"))
    for job_name, step_name in (
        ("plan", "Classify change-aware CI profile"),
        ("quality", "Renovate container image tag-only validation"),
        ("quality", "Documentation validation"),
        ("quality", "ansible-lint (isolated target)"),
        ("tests", "Validate test matrix mode"),
        ("lint", "Require plan, quality and test groups"),
    ):
        step = next(item for item in workflow["jobs"][job_name]["steps"] if item.get("name") == step_name)
        assert step["run"].startswith("set -euo pipefail\n"), (job_name, step_name)
    quality_steps = {step.get("name"): step for step in workflow["jobs"]["quality"]["steps"]}
    assert quality_steps["Set up Python"]["if"] == "needs.plan.outputs.profile != 'docs_only'"
    docs_validation_run = quality_steps["Documentation validation"]["run"]
    assert "--validate-docs" in docs_validation_run
    assert '--comparison-base "$COMPARISON_BASE"' in docs_validation_run
    assert '--head-sha "$HEAD_SHA"' in docs_validation_run
    policy_guard_step = quality_steps["Repository-wide policy guards"]
    assert policy_guard_step["if"] == "needs.plan.outputs.profile != 'renovate_tag_only'"
    assert "python3 scripts/ci/check_repo_policy_guards.py" in policy_guard_step["run"]
    plan_steps = {step.get("name"): step for step in workflow["jobs"]["plan"]["steps"]}
    assert plan_steps["Set up Python"]["with"]["python-version"] == "3.14.9"
    assert plan_steps["Set up Python"]["with"]["cache"] == "pip"
    assert plan_steps["Set up Python"]["with"]["cache-dependency-path"] == "ansible/requirements.txt"
    assert plan_steps["Install pinned PyYAML"]["run"] == "python -m pip install --constraint ansible/requirements.txt pyyaml"
    tests_job = workflow["jobs"]["tests"]
    pytest_step = next(step for step in tests_job["steps"] if step.get("name") == "pytest")
    assert pytest_step["env"] == {"TEST_PYTEST_ARGS_JSON": "${{ toJSON(matrix.pytest_args) }}"}
    assert 'subprocess.run([sys.executable, "-m", "pytest", *args], check=False).returncode' in pytest_step["run"]
    assert "${{" not in pytest_step["run"]
    guard_step = tests_job["steps"][0]
    assert "TEST_MODE" in guard_step["env"]
    assert '"$TEST_MODE" != "pytest"' in guard_step["run"]
