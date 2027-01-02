"""Keep CI partitions complete and their required result gate fail-closed."""

import importlib.util
import json
import os
import re
import subprocess
import time
from fnmatch import fnmatchcase
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GROUPS = load("tests/conftest.py", "test_group_contract")
CLOCK = load("tests/fixtures/ansible/retry_playbook.py", "test_retry_clock")


def test_module_shards_are_disjoint_complete_and_keep_parameter_cases_together():
    items = [SimpleNamespace(path=Path(name), get_closest_marker=lambda marker: True) for name in ["a.py", "b.py", "a.py", "c.py", "d.py"]]
    partitions = []
    for index in range(3):
        removed = []
        config = SimpleNamespace(
            getoption=lambda option, index=index: f"{index}/3",
            hook=SimpleNamespace(pytest_deselected=lambda items, removed=removed: removed.extend(items)),
        )
        selected = items.copy()
        GROUPS.pytest_collection_modifyitems(config, selected)
        assert len(selected) + len(removed) == len(items)
        partitions.append(selected)
    assert sorted(id(item) for partition in partitions for item in partition) == sorted(map(id, items))
    assert next(i for i, group in enumerate(partitions) if items[0] in group) == next(
        i for i, group in enumerate(partitions) if items[2] in group
    )


def test_duration_partition_balances_modules_and_includes_new_modules(tmp_path, monkeypatch):
    monkeypatch.setattr(GROUPS, "__file__", str(tmp_path / "conftest.py"))
    (tmp_path / "integration-durations.json").write_text(
        json.dumps({"modules": {"heavy.py": 9, "medium.py": 6, "small.py": 3, "no-longer-collected.py": 100}})
    )
    paths = [Path(name) for name in ["heavy.py", "medium.py", "small.py", "new.py", "heavy.py"]]
    assignments = GROUPS.integration_shards(paths, 2)
    assert assignments == GROUPS.integration_shards(reversed(paths), 2)
    assert set(assignments) == set(paths)
    assert assignments[Path("heavy.py")] != assignments[Path("medium.py")]
    assert assignments[Path("small.py")] == assignments[Path("medium.py")]
    assert assignments[Path("new.py")] == assignments[Path("heavy.py")]


@pytest.mark.parametrize("value", ["bad", "1/0", "2/2", "-1/2", "0/-2"])
def test_bad_shards_are_rejected(value):
    with pytest.raises(pytest.UsageError, match="INDEX/COUNT"):
        GROUPS.pytest_collection_modifyitems(SimpleNamespace(getoption=lambda option: value), [])


def test_sharding_cannot_silently_discard_unit_tests():
    item = SimpleNamespace(get_closest_marker=lambda marker: None)
    with pytest.raises(pytest.UsageError, match="only -m integration"):
        GROUPS.pytest_collection_modifyitems(SimpleNamespace(getoption=lambda option: "0/2"), [item])


def test_unit_process_boundary_rejects_an_unmarked_process():
    with pytest.raises(AssertionError, match="mark this regression integration"):
        subprocess.run(["must-not-execute-nonproduction"])


def test_retry_clock_only_shortens_synthetic_backoffs(tmp_path, monkeypatch):
    log = tmp_path / "sleeps.jsonl"
    monkeypatch.setenv("ANSIBLE_TEST_RETRY_LOG", str(log))
    observed = []
    monkeypatch.setattr(CLOCK.time, "sleep", observed.append)
    clock = CLOCK.RetryClock()
    clock.sleep(2)
    assert observed == [0.001] and log.read_text() == "2\n"
    assert clock.monotonic is time.monotonic


@pytest.mark.integration
@pytest.mark.parametrize(
    ("plan_result", "profile", "run_tests", "quality_result", "test_result", "expected"),
    [
        ("success", "full_regression", "true", "success", "success", True),
        ("success", "ci_utility", "true", "success", "success", True),
        ("success", "service_definition", "true", "success", "success", True),
        ("success", "isolated_role", "true", "success", "success", True),
        ("success", "docs_only", "true", "success", "success", True),
        ("success", "docs_only", "false", "success", "skipped", True),
        ("success", "renovate_tag_only", "false", "success", "skipped", True),
        ("failure", "full_regression", "true", "success", "success", False),
        ("cancelled", "full_regression", "true", "success", "success", False),
        ("skipped", "full_regression", "true", "success", "success", False),
        ("success", "full_regression", "true", "failure", "success", False),
        ("success", "full_regression", "true", "cancelled", "success", False),
        ("success", "full_regression", "true", "skipped", "success", False),
        ("success", "full_regression", "true", "success", "failure", False),
        ("success", "full_regression", "true", "success", "cancelled", False),
        ("success", "full_regression", "true", "success", "skipped", False),
        ("success", "docs_only", "false", "success", "success", False),
        ("success", "docs_only", "false", "success", "failure", False),
        ("success", "docs_only", "false", "success", "cancelled", False),
        ("success", "docs_only", "false", "failure", "skipped", False),
        ("success", "docs_only", "false", "cancelled", "skipped", False),
        ("success", "docs_only", "false", "skipped", "skipped", False),
        ("success", "renovate_tag_only", "false", "success", "success", False),
        ("success", "renovate_tag_only", "false", "success", "failure", False),
        ("success", "invalid_profile", "true", "success", "success", False),
        ("success", "", "true", "success", "success", False),
        ("success", "full_regression", "false", "success", "skipped", False),
        ("success", "ci_utility", "false", "success", "skipped", False),
        ("success", "service_definition", "false", "success", "skipped", False),
        ("success", "isolated_role", "false", "success", "skipped", False),
        ("success", "full_regression", "maybe", "success", "skipped", False),
        ("success", "full_regression", "", "success", "skipped", False),
        ("success", "full_regression", "false", "success", "success", False),
    ],
)
def test_existing_required_lint_gate_propagates_all_group_failures(
    plan_result,
    profile,
    run_tests,
    quality_result,
    test_result,
    expected,
):
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    gate = workflow["jobs"]["lint"]
    assert gate["if"] == "always()" and set(gate["needs"]) == {"plan", "quality", "tests"}
    assert workflow["jobs"]["tests"]["strategy"]["fail-fast"] is False
    step = gate["steps"][0]
    assert step["env"] == {
        "PLAN_RESULT": "${{ needs.plan.result }}",
        "PLAN_PROFILE": "${{ needs.plan.outputs.profile }}",
        "RUN_TESTS": "${{ needs.plan.outputs.run_tests }}",
        "QUALITY_RESULT": "${{ needs.quality.result }}",
        "TEST_RESULT": "${{ needs.tests.result }}",
    }
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        env={
            **os.environ,
            "PLAN_RESULT": plan_result,
            "PLAN_PROFILE": profile,
            "RUN_TESTS": run_tests,
            "QUALITY_RESULT": quality_result,
            "TEST_RESULT": test_result,
        },
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is expected


def test_workflow_filters_feature_pushes_but_keeps_pr_updates_and_main_validation():
    # BaseLoader preserves the GitHub YAML key "on" rather than YAML 1.1's boolean.
    workflow = yaml.load((ROOT / ".github/workflows/lint.yml").read_text(), Loader=yaml.BaseLoader)
    triggers = workflow["on"]
    assert set(triggers) == {"push", "pull_request", "workflow_dispatch"}
    assert triggers["push"]["branches"] == ["main"]
    assert set(triggers["pull_request"]) == {"types", "paths"}
    assert triggers["pull_request"]["types"] == ["opened", "synchronize", "reopened", "labeled"]
    assert triggers["push"]["paths"] == triggers["pull_request"]["paths"]
    assert ".coderabbit.yaml" in triggers["pull_request"]["paths"]
    assert ".github/workflows/coderabbit-review-retry.yml" in triggers["pull_request"]["paths"]
    for event, branch, path, expected in [
        ("push", "feat/mgt-podman-migration", "ansible/playbook.yml", False),
        ("pull_request", "feat/mgt-podman-migration", "ansible/playbook.yml", True),
        ("push", "main", "ansible/playbook.yml", True),
        ("pull_request", "other-feature", "tests/unit/test_ci_test_execution.py", True),
        ("pull_request", "other-feature", ".github/workflows/lint.yml", True),
        ("pull_request", "other-feature", ".coderabbit.yaml", True),
        ("push", "main", ".coderabbit.yaml", True),
        ("pull_request", "other-feature", ".github/workflows/coderabbit-review-retry.yml", True),
        ("push", "main", ".github/workflows/coderabbit-review-retry.yml", True),
        ("push", "feat/mgt-podman-migration", ".coderabbit.yaml", False),
        ("push", "main", "docs/testing.md", True),
        ("pull_request", "other-feature", "docs/testing.md", True),
        ("pull_request", "other-feature", ".github/workflows/README.md", True),
        ("push", "main", "README.md", True),
        ("pull_request", "other-feature", "AI_DISCLOSURE.md", True),
        ("pull_request", "other-feature", "terraform/module/README.md", True),
        ("push", "main", "unrelated.txt", False),
    ]:
        trigger = triggers[event]
        selected = ("branches" not in trigger or branch in trigger["branches"]) and any(
            fnmatchcase(path, pattern) for pattern in trigger["paths"]
        )
        assert selected is expected, (event, branch, path)


def test_workflow_path_filters_cover_advertised_and_excluded_documentation_paths():
    workflow = yaml.load((ROOT / ".github/workflows/lint.yml").read_text(), Loader=yaml.BaseLoader)
    triggers = workflow["on"]
    assert triggers["push"]["paths"] == triggers["pull_request"]["paths"]
    paths = triggers["pull_request"]["paths"]
    for path in [
        "README.md",
        "AI_DISCLOSURE.md",
        "docs/guide.md",
        "docs/nested/guide.md",
        "docs/coderabbit-review-automation.md",
        "ansible/roles/hugo/README.md",
        "terraform/README.md",
        "terraform/module/README.md",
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
    ]:
        assert any(fnmatchcase(path, pattern) for pattern in paths), path
    assert not any(fnmatchcase("unrelated.txt", pattern) for pattern in paths)


def test_workflow_plan_installs_pinned_pyyaml_and_quality_runs_policy_guards():
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    plan_steps = workflow["jobs"]["plan"]["steps"]
    setup_index = next(index for index, step in enumerate(plan_steps) if step.get("uses") == "actions/setup-python@v7.0.0")
    setup_step = plan_steps[setup_index]
    assert setup_step["with"] == {
        "python-version": "3.14.9",
        "cache": "pip",
        "cache-dependency-path": "ansible/requirements.txt",
    }
    install_index = next(index for index, step in enumerate(plan_steps) if step.get("name") == "Install pinned PyYAML")
    assert plan_steps[install_index]["run"].strip() == "python -m pip install --constraint ansible/requirements.txt pyyaml"
    classify_index = next(index for index, step in enumerate(plan_steps) if step.get("id") == "classify")
    assert setup_index < install_index < classify_index

    quality_steps = workflow["jobs"]["quality"]["steps"]
    policy_guards = [step for step in quality_steps if step.get("name") == "Repository-wide policy guards"]
    assert len(policy_guards) == 1
    assert policy_guards[0]["if"] == "needs.plan.outputs.profile != 'renovate_tag_only'"
    assert "python3 scripts/ci/check_repo_policy_guards.py" in policy_guards[0]["run"]


def test_superseded_runs_share_a_concurrency_group_without_cancelling_other_prs():
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    concurrency = workflow["concurrency"]
    assert concurrency["cancel-in-progress"] is True

    def group(ref, pr=None, name=workflow["name"], sha="first-revision"):
        values = {"github.workflow": name, "github.event.pull_request.number": pr, "github.ref": ref, "github.sha": sha}

        # Evaluate only the dotted-context fallback expressions used by this key;
        # unknown contexts fail instead of silently modelling them incorrectly.
        def expand(match):
            return next(str(values[key.strip()]) for key in match[1].split("||") if values[key.strip()])

        return re.sub(r"\$\{\{(.*?)\}\}", expand, concurrency["group"])

    assert group("refs/pull/680/merge", 680) == group("refs/pull/680/head", 680)
    assert group("refs/pull/680/merge", 680) != group("refs/pull/681/merge", 681)
    assert group("refs/heads/main") == group("refs/heads/main", sha="next-revision")
    assert group("refs/heads/main") != group("refs/heads/feature")
    assert group("refs/heads/main") != group("refs/pull/680/merge", 680)
    assert group("refs/pull/680/merge", 680) != group("refs/pull/680/merge", 680, "Other workflow")
