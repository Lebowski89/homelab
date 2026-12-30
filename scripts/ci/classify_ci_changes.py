#!/usr/bin/env python3
"""Classify a repository change set into a change-aware CI validation profile."""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from .classify_renovate_docker_tag_only import SERVICE_FILE_RE
    from .classify_renovate_docker_tag_only import classify as classify_renovate_docker_tag_only
except ImportError:
    from classify_renovate_docker_tag_only import SERVICE_FILE_RE
    from classify_renovate_docker_tag_only import classify as classify_renovate_docker_tag_only

PROFILES = (
    "renovate_tag_only",
    "docs_only",
    "ci_utility",
    "service_definition",
    "isolated_role",
    "full_regression",
)
PROFILE_SET = frozenset(PROFILES)
FULL_REGRESSION_LABEL = "ci:full-regression"
GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")

DOC_EXACT_SAFE_FILES = frozenset({"README.md", "AI_DISCLOSURE.md"})
DOC_EXACT_EXCLUSIONS = frozenset(
    {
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
    }
)
DOC_NAMESPACE_RE = re.compile(r"^docs/(?:[A-Za-z0-9._+-]+/)*[A-Za-z0-9._+-]+\.md$")
DOC_ROLE_README_RE = re.compile(r"^ansible/roles/[A-Za-z0-9_-]+/README\.md$")
DOC_TERRAFORM_README_RE = re.compile(r"^terraform/(?:[A-Za-z0-9._+-]+/)*README\.md$")

CI_UTILITY_BUNDLES: dict[str, dict[str, tuple[str, ...]]] = {
    "coderabbit_retry": {
        "paths": (
            "scripts/ci/coderabbit_retry.py",
            "tests/unit/test_coderabbit_retry.py",
            ".coderabbit.yaml",
            ".github/workflows/coderabbit-review-retry.yml",
        ),
        "pytest_targets": ("tests/unit/test_coderabbit_retry.py",),
    }
}
CI_UTILITY_PATH_TO_BUNDLE = {path: bundle_name for bundle_name, bundle in CI_UTILITY_BUNDLES.items() for path in bundle["paths"]}

ORDINARY_SERVICE_FILES = (
    "imagemaid.yml",
    "jdownloader2.yml",
    "kometa.yml",
    "lidarr.yml",
    "mullvad-browser.yml",
    "opencloud.yml",
    "prowlarr.yml",
    "qui.yml",
    "radarr.yml",
    "recyclarr.yml",
    "sabnzbd.yml",
    "seerr.yml",
    "sonarr.yml",
    "sportarr.yml",
    "stash.yml",
    "syncthing.yml",
    "tautulli.yml",
    "thelounge.yml",
    "unpackerr.yml",
    "upbrr.yml",
    "whisparr.yml",
)
ORDINARY_SERVICE_PATHS = frozenset(f"ansible/group_vars/all/services/{name}" for name in ORDINARY_SERVICE_FILES)
SERVICES_DIRECTORY = "ansible/group_vars/all/services/"
DISALLOWED_SERVICE_PATTERNS = (
    re.compile(r"runtime:\s*native", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*prepare:", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*firewall:", re.IGNORECASE | re.MULTILINE),
    re.compile(r"^\s*protected:", re.IGNORECASE | re.MULTILINE),
    re.compile(r"network_mode:\s*['\"]?host['\"]?", re.IGNORECASE | re.MULTILINE),
    re.compile(r"privileged:\s*true", re.IGNORECASE | re.MULTILINE),
)

ISOLATED_ROLES: dict[str, dict[str, Any]] = {
    "hugo": {
        "prefix": "ansible/roles/hugo/",
        "ansible_lint_target": "ansible/roles/hugo",
        "integration_targets": ("tests/unit/test_services_host_contract.py",),
    }
}


@dataclass(frozen=True)
class ProfileSpec:
    quality_needs_ansible: bool
    quality_needs_molecule: bool
    quality_needs_python_lint: bool
    quality_ansible_lint_target: str
    run_tests: bool
    renovate_docker_tag_only: bool = False


PROFILE_SPECS: dict[str, ProfileSpec] = {
    "renovate_tag_only": ProfileSpec(False, False, False, "", False, True),
    "docs_only": ProfileSpec(False, False, False, "", False),
    "ci_utility": ProfileSpec(False, False, True, "", True),
    "service_definition": ProfileSpec(True, False, True, "ansible", True),
    "isolated_role": ProfileSpec(True, False, True, "ansible/roles/hugo", True),
    "full_regression": ProfileSpec(True, True, True, "ansible", True),
}


@dataclass(frozen=True)
class Classification:
    profile: str
    reason: str
    quality_mode: str
    quality_needs_ansible: bool
    quality_needs_molecule: bool
    quality_needs_python_lint: bool
    quality_ansible_lint_target: str
    run_tests: bool
    test_matrix: list[dict[str, Any]]
    renovate_docker_tag_only: bool
    comparison_base: str
    changed_files: tuple[str, ...] = ()
    ci_utility_bundles: tuple[str, ...] = ()
    isolated_role: str | None = None
    recommended_commands: tuple[str, ...] = ()


@dataclass(frozen=True)
class Change:
    status: str
    old_path: str
    new_path: str

    @property
    def kind(self) -> str:
        return self.status[0]

    @property
    def paths(self) -> tuple[str, ...]:
        if self.old_path == self.new_path:
            return (self.new_path,)
        return (self.old_path, self.new_path)


def _unit_job() -> dict[str, Any]:
    return {
        "name": "unit",
        "mode": "pytest",
        "needs_ansible": True,
        "pytest_args": ["tests/unit", "-m", "not integration", "--durations=30", "--durations-min=1"],
    }


def _resolve_ci_utility_bundles(ci_utility_bundles: tuple[str, ...]) -> tuple[str, ...]:
    if not ci_utility_bundles:
        return tuple(sorted(CI_UTILITY_BUNDLES))
    unknown = sorted(set(ci_utility_bundles) - set(CI_UTILITY_BUNDLES))
    if unknown:
        raise ValueError(f"unknown CI utility bundle(s): {', '.join(unknown)}")
    return tuple(sorted(set(ci_utility_bundles)))


def _ci_utility_pytest_targets(ci_utility_bundles: tuple[str, ...]) -> tuple[str, ...]:
    bundles = _resolve_ci_utility_bundles(ci_utility_bundles)
    return tuple(sorted({target for bundle in bundles for target in CI_UTILITY_BUNDLES[bundle]["pytest_targets"]}))


def _resolve_isolated_role(isolated_role: str | None) -> str:
    role = isolated_role if isolated_role is not None else next(iter(ISOLATED_ROLES))
    if role not in ISOLATED_ROLES:
        raise ValueError(f"unknown isolated role: {role}")
    return role


def test_matrix_for_profile(
    profile: str,
    ci_utility_bundles: tuple[str, ...] = (),
    isolated_role: str | None = None,
) -> list[dict[str, Any]]:
    if profile not in PROFILE_SET:
        raise ValueError(f"unknown profile: {profile}")
    if profile in {"renovate_tag_only", "docs_only"}:
        return [{"name": "none", "mode": "none", "needs_ansible": False, "pytest_args": []}]
    if profile == "ci_utility":
        targets = list(_ci_utility_pytest_targets(ci_utility_bundles))
        return [
            {
                "name": "ci-utility",
                "mode": "pytest",
                "needs_ansible": False,
                "pytest_args": [*targets, "--durations=30", "--durations-min=1"],
            }
        ]
    if profile == "service_definition":
        return [
            _unit_job(),
            {
                "name": "service-integration",
                "mode": "pytest",
                "needs_ansible": True,
                "pytest_args": [
                    "tests/unit/test_service_catalog_action.py",
                    "tests/unit/test_service_catalog_filter.py",
                    "tests/unit/test_renovate_container_images.py",
                    "tests/unit/test_mgt_podman_migration.py",
                    "tests/unit/test_container_host_defaults.py",
                    "tests/unit/test_service_prepare.py",
                    "tests/unit/test_scoped_operations.py",
                    "tests/unit/test_haproxy_cutover_batch.py",
                    "tests/unit/test_worker_backend_firewall.py",
                    "tests/unit/test_mgt_firewall.py",
                    "-m",
                    "integration",
                    "--durations=30",
                    "--durations-min=1",
                ],
            },
        ]
    if profile == "isolated_role":
        role = _resolve_isolated_role(isolated_role)
        return [
            _unit_job(),
            {
                "name": "role-integration",
                "mode": "pytest",
                "needs_ansible": True,
                "pytest_args": [
                    *ISOLATED_ROLES[role]["integration_targets"],
                    "-m",
                    "integration",
                    "--durations=30",
                    "--durations-min=1",
                ],
            },
        ]
    matrix: list[dict[str, Any]] = [
        _unit_job(),
        {
            "name": "operator",
            "mode": "pytest",
            "needs_ansible": True,
            "pytest_args": [
                "tests/unit/test_haproxy_operator_workflow.py",
                "-m",
                "integration",
                "--durations=30",
                "--durations-min=1",
            ],
        },
    ]
    for shard in range(4):
        matrix.append(
            {
                "name": f"integration-{shard}",
                "mode": "pytest",
                "needs_ansible": True,
                "pytest_args": [
                    "tests/unit",
                    "-m",
                    "integration",
                    "--ignore=tests/unit/test_haproxy_operator_workflow.py",
                    f"--integration-shard={shard}/4",
                    "--durations=30",
                    "--durations-min=1",
                ],
            }
        )
    return matrix


def _make_classification(
    profile: str,
    reason: str,
    *,
    comparison_base: str = "",
    changed_files: tuple[str, ...] = (),
    ansible_lint_target: str | None = None,
    ci_utility_bundles: tuple[str, ...] = (),
    isolated_role: str | None = None,
) -> Classification:
    spec = PROFILE_SPECS[profile]
    resolved_bundles = tuple(ci_utility_bundles) if profile == "ci_utility" else ()
    resolved_role = isolated_role if profile == "isolated_role" else None
    if profile == "ci_utility":
        resolved_bundles = _resolve_ci_utility_bundles(resolved_bundles)
    if profile == "isolated_role" and resolved_role is not None:
        target = ISOLATED_ROLES[_resolve_isolated_role(resolved_role)]["ansible_lint_target"]
    elif ansible_lint_target is not None:
        target = ansible_lint_target
    else:
        target = spec.quality_ansible_lint_target
    return Classification(
        profile=profile,
        reason=_single_line(reason),
        quality_mode=profile,
        quality_needs_ansible=spec.quality_needs_ansible,
        quality_needs_molecule=spec.quality_needs_molecule,
        quality_needs_python_lint=spec.quality_needs_python_lint,
        quality_ansible_lint_target=target,
        run_tests=spec.run_tests,
        test_matrix=test_matrix_for_profile(
            profile,
            ci_utility_bundles=resolved_bundles,
            isolated_role=resolved_role,
        ),
        renovate_docker_tag_only=spec.renovate_docker_tag_only,
        comparison_base=comparison_base,
        changed_files=changed_files,
        ci_utility_bundles=resolved_bundles,
        isolated_role=resolved_role,
        recommended_commands=_recommended_commands(
            profile,
            comparison_base,
            ci_utility_bundles=resolved_bundles,
            isolated_role=resolved_role,
        ),
    )


def _full_regression(
    reason: str,
    *,
    comparison_base: str = "",
    changed_files: tuple[str, ...] = (),
) -> Classification:
    return _make_classification(
        "full_regression",
        reason,
        comparison_base=comparison_base,
        changed_files=changed_files,
    )


def _single_line(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ")


def _has_safe_segments(path: str) -> bool:
    if not path or path.startswith("/") or "\\" in path:
        return False
    if any(ord(character) < 32 or ord(character) == 127 for character in path):
        return False
    return all(segment and segment not in {".", ".."} for segment in path.split("/"))


def is_safe_doc_path(path: str) -> bool:
    if not _has_safe_segments(path):
        return False
    if path == "AGENTS.md" or path.endswith("/AGENTS.md"):
        return False
    if path in DOC_EXACT_EXCLUSIONS:
        return False
    if path in DOC_EXACT_SAFE_FILES:
        return True
    return bool(DOC_NAMESPACE_RE.fullmatch(path) or DOC_ROLE_README_RE.fullmatch(path) or DOC_TERRAFORM_README_RE.fullmatch(path))


def _isolated_role_for_path(path: str) -> str | None:
    for role, config in ISOLATED_ROLES.items():
        if path.startswith(config["prefix"]):
            return role
    return None


def _run_git(repository: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
    ).stdout


def _git_show(repository: Path, revision: str, path: str) -> str | None:
    try:
        return _run_git(repository, "show", f"{revision}:{path}").decode("utf-8")
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError):
        return None


def _local_head_content(repository: Path, path: str) -> str | None:
    if not _has_safe_segments(path):
        return None
    candidate = repository / path
    try:
        root = repository.resolve()
        resolved = candidate.resolve()
        if root != resolved and root not in resolved.parents:
            return None
        if not resolved.is_file():
            return None
        return resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _parse_name_status(data: bytes) -> list[Change] | None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    fields = text.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    changes: list[Change] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        index += 1
        if not status:
            return None
        kind = status[0]
        if kind in {"R", "C"}:
            if re.fullmatch(r"[RC][0-9]{1,3}", status) is None:
                return None
            if index + 1 >= len(fields):
                return None
            old_path = fields[index]
            new_path = fields[index + 1]
            index += 2
            if not old_path or not new_path:
                return None
            changes.append(Change(status, old_path, new_path))
        elif status in {"A", "M", "D", "T"}:
            if index >= len(fields):
                return None
            path = fields[index]
            index += 1
            if not path or not _has_safe_segments(path):
                return None
            changes.append(Change(status, path, path))
        else:
            return None
    return changes


def _diff_changes(repository: Path, base: str, head: str, *extra: str) -> list[Change] | None:
    try:
        raw = _run_git(
            repository,
            "diff",
            *extra,
            "--name-status",
            "-z",
            "-M",
            "-C",
            base,
            head,
            "--",
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return _parse_name_status(raw)


def _collect_untracked(repository: Path) -> list[Change] | None:
    try:
        raw = _run_git(repository, "ls-files", "--others", "--exclude-standard", "-z")
        text = raw.decode("utf-8")
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError):
        return None
    fields = text.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    changes: list[Change] = []
    for path in fields:
        if not path or not _has_safe_segments(path):
            return None
        changes.append(Change("A", path, path))
    return changes


def _service_content_allowed(content: str) -> bool:
    return not any(pattern.search(content) for pattern in DISALLOWED_SERVICE_PATTERNS)


def _check_service_contents(
    repository: Path,
    path: str,
    comparison_base: str,
    head_sha: str,
    *,
    local: bool,
) -> str | None:
    base_content = _git_show(repository, comparison_base, path)
    if base_content is None:
        return f"unable to read base service definition: {path}"
    if not _service_content_allowed(base_content):
        return f"service definition base content requires full regression: {path}"
    head_content = _local_head_content(repository, path) if local else _git_show(repository, head_sha, path)
    if head_content is None:
        return f"unable to read head service definition: {path}"
    if not _service_content_allowed(head_content):
        return f"service definition head content requires full regression: {path}"
    return None


def _classify_changes(
    changes: list[Change],
    repository: Path,
    comparison_base: str,
    head_sha: str,
    *,
    local: bool,
) -> tuple[str, str, tuple[str, ...], tuple[str, ...], str | None]:
    evaluated_paths = tuple(sorted({path for change in changes for path in change.paths}))
    if not changes:
        return "full_regression", "change set is empty", evaluated_paths, (), None

    categories: list[tuple[str, dict[str, str]]] = []

    def fail(reason: str) -> tuple[str, str, tuple[str, ...], tuple[str, ...], str | None]:
        return "full_regression", reason, evaluated_paths, (), None

    for change in changes:
        kind = change.kind
        paths = change.paths
        if not all(_has_safe_segments(path) for path in paths):
            return fail("change set contains an unsafe path")
        if kind == "T":
            return fail(f"type change requires full regression: {change.new_path}")
        if kind == "D":
            if is_safe_doc_path(change.old_path):
                categories.append(("docs", {}))
                continue
            return fail(f"deletion of non-documentation path requires full regression: {change.old_path}")
        if kind == "R" and not is_safe_doc_path(change.old_path):
            return fail(f"rename of non-documentation path requires full regression: {change.old_path}")
        if kind in {"R", "C"}:
            old_category = _non_modify_category(change.old_path)
            new_category = _non_modify_category(change.new_path)
            if old_category is None:
                return fail(f"{'rename' if kind == 'R' else 'copy'} source path is not allowlisted: {change.old_path}")
            if new_category is None:
                return fail(f"{'rename' if kind == 'R' else 'copy'} target path is not allowlisted: {change.new_path}")
            old_name, old_detail = old_category
            new_name, new_detail = new_category
            if old_name != new_name:
                return fail(
                    f"{'rename' if kind == 'R' else 'copy'} crosses classification categories: {change.old_path} -> {change.new_path}"
                )
            if old_name == "ci_utility" and old_detail["bundle"] != new_detail["bundle"]:
                return fail(f"rename crosses CI utility bundles: {change.old_path} -> {change.new_path}")
            if old_name == "isolated_role" and old_detail["role"] != new_detail["role"]:
                return fail(f"rename crosses isolated roles: {change.old_path} -> {change.new_path}")
            categories.append((old_name, old_detail))
            continue

        path = change.new_path
        if is_safe_doc_path(path):
            categories.append(("docs", {}))
            continue
        if path in CI_UTILITY_PATH_TO_BUNDLE:
            categories.append(("ci_utility", {"bundle": CI_UTILITY_PATH_TO_BUNDLE[path]}))
            continue
        if path in ORDINARY_SERVICE_PATHS:
            if kind != "M":
                return fail(f"service definition must be modified in place: {path}")
            content_error = _check_service_contents(
                repository,
                path,
                comparison_base,
                head_sha,
                local=local,
            )
            if content_error is not None:
                return fail(content_error)
            categories.append(("service", {}))
            continue
        if path.startswith(SERVICES_DIRECTORY):
            return fail(f"service definition is not in the ordinary service allowlist: {path}")
        role = _isolated_role_for_path(path)
        if role is not None:
            categories.append(("isolated_role", {"role": role}))
            continue
        return fail(f"path is not in any verified allowlist: {path}")

    category_names = {name for name, _ in categories}
    isolated_roles = {detail["role"] for name, detail in categories if name == "isolated_role"}

    if category_names == {"docs"}:
        return "docs_only", "only verified documentation paths changed", evaluated_paths, (), None
    if "ci_utility" in category_names:
        if category_names <= {"docs", "ci_utility"}:
            bundles = tuple(sorted({detail["bundle"] for name, detail in categories if name == "ci_utility"}))
            return (
                "ci_utility",
                f"only verified CI utility paths changed: {', '.join(bundles)}",
                evaluated_paths,
                bundles,
                None,
            )
        return fail(f"mixed change categories require full regression: {', '.join(sorted(category_names))}")
    if "service" in category_names:
        if category_names <= {"docs", "service"}:
            return (
                "service_definition",
                "only allowlisted ordinary service definitions modified",
                evaluated_paths,
                (),
                None,
            )
        return fail(f"mixed change categories require full regression: {', '.join(sorted(category_names))}")
    if "isolated_role" in category_names:
        if len(isolated_roles) != 1:
            return fail(f"changes touch multiple isolated roles: {', '.join(sorted(isolated_roles))}")
        role = next(iter(isolated_roles))
        if category_names <= {"docs", "isolated_role"}:
            return (
                "isolated_role",
                f"only isolated role paths changed: {role}",
                evaluated_paths,
                (),
                role,
            )
        return fail(f"mixed change categories require full regression: {', '.join(sorted(category_names))}")
    return fail("change set did not match any verified profile")


def _non_modify_category(path: str) -> tuple[str, dict[str, str]] | None:
    if not _has_safe_segments(path):
        return None
    if is_safe_doc_path(path):
        return "docs", {}
    if path in CI_UTILITY_PATH_TO_BUNDLE:
        return "ci_utility", {"bundle": CI_UTILITY_PATH_TO_BUNDLE[path]}
    if path in ORDINARY_SERVICE_PATHS or path.startswith(SERVICES_DIRECTORY):
        return None
    role = _isolated_role_for_path(path)
    if role is not None:
        return "isolated_role", {"role": role}
    return None


def _parse_pr_labels(raw: str) -> list[str] | None:
    if raw.strip() == "":
        return []
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return None
    return value


def _valid_sha(value: str) -> bool:
    return GIT_SHA_RE.fullmatch(value) is not None


def _all_zero_sha(value: str) -> bool:
    return _valid_sha(value) and set(value) == {"0"}


def _try_renovate_classification(
    *,
    pr_author: str,
    base_sha: str,
    head_sha: str,
    repository: Path,
    comparison_base: str,
    changes: list[Change],
) -> Classification | None:
    try:
        result = classify_renovate_docker_tag_only(
            event_name="pull_request",
            pr_author=pr_author,
            base_sha=base_sha,
            head_sha=head_sha,
            repository=repository,
        )
    except Exception as error:  # fail closed on any unexpected classifier failure
        return _full_regression(
            f"unable to evaluate Renovate tag-only classification: {type(error).__name__}",
            comparison_base=comparison_base,
        )
    if not result.renovate_docker_tag_only:
        return None
    if not changes or any(change.status != "M" for change in changes):
        return None
    paths = tuple(change.new_path for change in changes)
    if any(SERVICE_FILE_RE.fullmatch(path) is None for path in paths):
        return None
    if set(paths) != set(result.changed_files):
        return None
    if result.comparison_base != comparison_base:
        return None
    if any(SERVICE_FILE_RE.fullmatch(path) is None for path in result.changed_files) or not result.changed_files:
        return None
    return _make_classification(
        "renovate_tag_only",
        "verified Renovate container image tag-only pull request",
        comparison_base=comparison_base,
        changed_files=tuple(result.changed_files),
    )


def classify(
    *,
    event_name: str,
    repository: Path,
    pr_author: str = "",
    base_sha: str = "",
    head_sha: str = "",
    push_before_sha: str = "",
    pr_labels_json: str = "",
    force_full_regression: bool = False,
) -> Classification:
    labels = _parse_pr_labels(pr_labels_json)
    if labels is None:
        return _full_regression("pr_labels_json is malformed")
    if force_full_regression:
        return _full_regression("manual full-regression override (--force-full-regression)")
    if FULL_REGRESSION_LABEL in labels:
        return _full_regression(f"manual full-regression override ({FULL_REGRESSION_LABEL} label)")

    if event_name not in {"pull_request", "push", "workflow_dispatch"}:
        return _full_regression(f"unsupported event: {event_name or '<empty>'}")
    if event_name == "workflow_dispatch":
        return _full_regression("workflow_dispatch always selects full regression")

    if event_name == "push":
        if not _valid_sha(head_sha):
            return _full_regression("push head SHA is malformed")
        if not push_before_sha:
            return _full_regression("push before SHA is missing")
        if not _valid_sha(push_before_sha):
            return _full_regression("push before SHA is malformed")
        if _all_zero_sha(push_before_sha):
            return _full_regression("push before SHA is all zeros")
        changes = _diff_changes(repository, push_before_sha, head_sha)
        if changes is None:
            return _full_regression("unable to diff push comparison range", comparison_base=push_before_sha)
        if not changes:
            return _full_regression("push diff is empty", comparison_base=push_before_sha)
        profile, reason, paths, _, _ = _classify_changes(
            changes,
            repository,
            push_before_sha,
            head_sha,
            local=False,
        )
        if profile != "docs_only":
            detail = reason if profile == "full_regression" else "only docs_only reductions are allowed on push"
            return _full_regression(f"push requires full regression: {detail}", comparison_base=push_before_sha, changed_files=paths)
        return _make_classification("docs_only", reason, comparison_base=push_before_sha, changed_files=paths)

    if not _valid_sha(base_sha) or not _valid_sha(head_sha):
        return _full_regression("pull_request base or head SHA is malformed")
    try:
        raw_merge_base = _run_git(repository, "merge-base", base_sha, head_sha)
    except (OSError, subprocess.CalledProcessError):
        return _full_regression("unable to compute merge-base for pull_request")
    comparison_base = raw_merge_base.decode("ascii", errors="replace").strip()
    if not _valid_sha(comparison_base):
        return _full_regression("merge-base SHA is malformed")
    changes = _diff_changes(repository, comparison_base, head_sha)
    if changes is None:
        return _full_regression("unable to diff pull_request comparison range", comparison_base=comparison_base)
    if not changes:
        return _full_regression("pull_request diff is empty", comparison_base=comparison_base)

    renovate = _try_renovate_classification(
        pr_author=pr_author,
        base_sha=base_sha,
        head_sha=head_sha,
        repository=repository,
        comparison_base=comparison_base,
        changes=changes,
    )
    if renovate is not None:
        if renovate.profile == "full_regression":
            return _full_regression(renovate.reason, comparison_base=comparison_base)
        return renovate

    profile, reason, paths, ci_utility_bundles, isolated_role = _classify_changes(
        changes,
        repository,
        comparison_base,
        head_sha,
        local=False,
    )
    return _make_classification(
        profile,
        reason,
        comparison_base=comparison_base,
        changed_files=paths,
        ci_utility_bundles=ci_utility_bundles,
        isolated_role=isolated_role,
    )


def classify_local(*, repository: Path, base_ref: str = "origin/main") -> tuple[Classification, tuple[str, ...]]:
    try:
        raw_head = _run_git(repository, "rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return _full_regression("unable to resolve HEAD"), ()
    head_sha = raw_head.decode("ascii", errors="replace").strip()
    if not _valid_sha(head_sha):
        return _full_regression("HEAD SHA is malformed"), ()
    try:
        raw_merge_base = _run_git(repository, "merge-base", base_ref, "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return _full_regression(f"unable to compute merge-base for {base_ref}"), ()
    comparison_base = raw_merge_base.decode("ascii", errors="replace").strip()
    if not _valid_sha(comparison_base):
        return _full_regression("merge-base SHA is malformed"), ()

    committed = _diff_changes(repository, comparison_base, "HEAD")
    if committed is None:
        return _full_regression("unable to diff committed local changes", comparison_base=comparison_base), ()
    staged = _diff_cached(repository)
    if staged is None:
        return _full_regression("unable to diff staged local changes", comparison_base=comparison_base), ()
    unstaged = _diff_worktree(repository)
    if unstaged is None:
        return _full_regression("unable to diff unstaged local changes", comparison_base=comparison_base), ()
    untracked = _collect_untracked(repository)
    if untracked is None:
        return _full_regression("unable to list untracked local files", comparison_base=comparison_base), ()

    changes = [*committed, *staged, *unstaged, *untracked]
    profile, reason, paths, ci_utility_bundles, isolated_role = _classify_changes(
        changes,
        repository,
        comparison_base,
        head_sha,
        local=True,
    )
    classification = _make_classification(
        profile,
        reason,
        comparison_base=comparison_base,
        changed_files=paths,
        ci_utility_bundles=ci_utility_bundles,
        isolated_role=isolated_role,
    )
    return classification, paths


def _diff_cached(repository: Path) -> list[Change] | None:
    try:
        raw = _run_git(repository, "diff", "--cached", "--name-status", "-z", "-M", "-C", "--")
    except (OSError, subprocess.CalledProcessError):
        return None
    return _parse_name_status(raw)


def _diff_worktree(repository: Path) -> list[Change] | None:
    try:
        raw = _run_git(repository, "diff", "--name-status", "-z", "-M", "-C", "--")
    except (OSError, subprocess.CalledProcessError):
        return None
    return _parse_name_status(raw)


def _recommended_commands(
    profile: str,
    comparison_base: str,
    ci_utility_bundles: tuple[str, ...] = (),
    isolated_role: str | None = None,
) -> tuple[str, ...]:
    diff_check = f"git diff --check {comparison_base} HEAD" if _valid_sha(comparison_base) else "git diff --check"
    if profile == "renovate_tag_only":
        return (diff_check, "yamllint ansible/group_vars/all/services")
    if profile == "docs_only":
        return (diff_check,)
    if profile == "ci_utility":
        bundles = _resolve_ci_utility_bundles(ci_utility_bundles)
        targets = " ".join(_ci_utility_pytest_targets(bundles))
        bundle_paths = sorted({path for bundle in bundles for path in CI_UTILITY_BUNDLES[bundle]["paths"]})
        python_paths = [path for path in bundle_paths if path.endswith(".py")]
        yaml_paths = [path for path in bundle_paths if path.endswith((".yml", ".yaml"))]
        lint_paths = " ".join(python_paths) if python_paths else "scripts/ci tests/unit"
        yaml_lint_paths = " ".join(yaml_paths) if yaml_paths else "."
        return (
            f"python -m pytest {targets} -q --tb=short",
            f"ruff check {lint_paths}",
            f"ruff format --check --diff {lint_paths}",
            f"yamllint {yaml_lint_paths}",
        )
    if profile == "service_definition":
        return (
            'python -m pytest tests/unit -m "not integration" -q --tb=short',
            "python -m pytest tests/unit/test_service_catalog_action.py tests/unit/test_service_catalog_filter.py "
            "tests/unit/test_renovate_container_images.py tests/unit/test_mgt_podman_migration.py "
            "tests/unit/test_container_host_defaults.py tests/unit/test_service_prepare.py "
            "tests/unit/test_scoped_operations.py tests/unit/test_haproxy_cutover_batch.py "
            "tests/unit/test_worker_backend_firewall.py tests/unit/test_mgt_firewall.py -m integration -q --tb=short",
            "ruff check scripts/ci tests/unit",
            "yamllint ansible/group_vars/all/services",
            "ansible-lint --offline --format=pep8 ansible",
        )
    if profile == "isolated_role":
        role = _resolve_isolated_role(isolated_role)
        config = ISOLATED_ROLES[role]
        integration_targets = " ".join(config["integration_targets"])
        ansible_lint_target = config["ansible_lint_target"]
        return (
            'python -m pytest tests/unit -m "not integration" -q --tb=short',
            f"python -m pytest {integration_targets} -m integration -q --tb=short",
            "ruff check scripts/ci tests/unit",
            f"yamllint {ansible_lint_target}",
            f"ansible-lint --offline --format=pep8 {ansible_lint_target}",
        )
    return (
        'python -m pytest tests/unit -m "not integration" -q --tb=short',
        "python -m pytest tests/unit/test_haproxy_operator_workflow.py -m integration -q --tb=short",
        "python -m pytest tests/unit -m integration --ignore=tests/unit/test_haproxy_operator_workflow.py -q --tb=short",
        "ruff check .",
        "ruff format --check --diff .",
        "yamllint .",
        "ansible-lint --offline --format=pep8 ansible",
    )


def _selected_stages(profile: str) -> str:
    if profile == "renovate_tag_only":
        return "quality (Renovate tag-only validation)"
    if profile == "docs_only":
        return "quality (documentation checks)"
    if profile == "ci_utility":
        return "quality (Python/YAML lint); tests (ci-utility)"
    if profile == "service_definition":
        return "quality (Python/YAML lint, ansible-lint); tests (unit, service-integration)"
    if profile == "isolated_role":
        return "quality (Python/YAML lint, ansible-lint target); tests (unit, role-integration)"
    return "quality (Python/YAML lint, ansible-lint, Molecule); tests (unit, operator, integration-0..3)"


def _md_escape(value: str) -> str:
    return _single_line(value).replace("|", "\\|")


def _append_summary(path: Path, classification: Classification) -> None:
    changed = ", ".join(_md_escape(path_value) for path_value in classification.changed_files) or "(none)"
    lines = [
        "",
        "### Change-aware CI plan",
        "",
        "| Profile | Reason | Changed files | Selected stages |",
        "| --- | --- | --- | --- |",
        f"| `{classification.profile}` | {_md_escape(classification.reason)} | {changed} | "
        f"{_md_escape(_selected_stages(classification.profile))} |",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def _boolean(value: bool) -> str:
    return str(value).lower()


def _format_github_outputs(classification: Classification) -> str:
    lines = [
        f"profile={_single_line(classification.profile)}",
        f"reason={_single_line(classification.reason)}",
        f"quality_mode={_single_line(classification.quality_mode)}",
        f"quality_needs_ansible={_boolean(classification.quality_needs_ansible)}",
        f"quality_needs_molecule={_boolean(classification.quality_needs_molecule)}",
        f"quality_needs_python_lint={_boolean(classification.quality_needs_python_lint)}",
        f"quality_ansible_lint_target={_single_line(classification.quality_ansible_lint_target)}",
        f"run_tests={_boolean(classification.run_tests)}",
        f"test_matrix={json.dumps(classification.test_matrix, separators=(',', ':'))}",
        f"renovate_docker_tag_only={_boolean(classification.renovate_docker_tag_only)}",
        f"comparison_base={_single_line(classification.comparison_base)}",
    ]
    if classification.profile == "renovate_tag_only" and classification.changed_files:
        for path_value in classification.changed_files:
            if SERVICE_FILE_RE.fullmatch(path_value) is None or "\n" in path_value or "\r" in path_value:
                raise ValueError("renovate changed file path failed validation")
        delimiter = f"CHANGED_FILES_{secrets.token_hex(12)}"
        lines.append(f"changed_files<<{delimiter}")
        lines.extend(classification.changed_files)
        lines.append(delimiter)
    else:
        lines.append("changed_files=")
    return "\n".join(lines) + "\n"


def _emit_github_outputs(classification: Classification, output_path: Path | None) -> None:
    text = _format_github_outputs(classification)
    if output_path is None:
        sys.stdout.write(text)
        return
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("a", encoding="utf-8") as handle:
        handle.write(text)


def _local_json(classification: Classification, paths: tuple[str, ...]) -> str:
    commands = classification.recommended_commands
    payload = {
        "profile": classification.profile,
        "reason": classification.reason,
        "evaluated_paths": list(paths),
        "comparison_base": classification.comparison_base,
        "recommended_commands": list(commands),
    }
    return json.dumps(payload, sort_keys=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-name", default="")
    parser.add_argument("--pr-author", default="")
    parser.add_argument("--base-sha", default="")
    parser.add_argument("--head-sha", default="")
    parser.add_argument("--push-before-sha", default="")
    parser.add_argument("--pr-labels-json", default="")
    parser.add_argument("--force-full-regression", action="store_true")
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument("--github-output", type=Path, default=None)
    parser.add_argument("--summary-file", type=Path, default=None)
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--base-ref", default="origin/main")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.local:
        classification, paths = classify_local(repository=args.repository, base_ref=args.base_ref)
        commands = classification.recommended_commands
        if args.json:
            print(_local_json(classification, paths))
        else:
            print(f"Profile: {classification.profile}")
            print(f"Reason: {_single_line(classification.reason)}")
            print("Evaluated paths:")
            if paths:
                for path_value in paths:
                    print(f"  - {_single_line(path_value)}")
            else:
                print("  (none)")
            print("Recommended local validation commands:")
            for command in commands:
                print(f"  - {command}")
        return 0

    classification = classify(
        event_name=args.event_name,
        repository=args.repository,
        pr_author=args.pr_author,
        base_sha=args.base_sha,
        head_sha=args.head_sha,
        push_before_sha=args.push_before_sha,
        pr_labels_json=args.pr_labels_json,
        force_full_regression=args.force_full_regression,
    )
    _emit_github_outputs(classification, args.github_output)
    if args.summary_file is not None:
        _append_summary(args.summary_file, classification)
    print(f"Change-aware CI profile: {classification.profile} ({classification.reason})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
