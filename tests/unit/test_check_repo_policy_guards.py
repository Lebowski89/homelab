"""Repository-wide policy guard tests with sanitized Git environments."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.ci import check_repo_policy_guards as guards

integration = pytest.mark.integration


def _git_env() -> dict[str, str]:
    return {
        **guards.sanitized_git_env(),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Policy guard tests",
        "GIT_AUTHOR_EMAIL": "policy-guard@example.invalid",
        "GIT_COMMITTER_NAME": "Policy guard tests",
        "GIT_COMMITTER_EMAIL": "policy-guard@example.invalid",
    }


def _git(repository: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(),
    )


def _init_repo(repository: Path, files: dict[str, str]) -> tuple[Path, str]:
    repository.mkdir(parents=True, exist_ok=True)
    _git(repository, "init", "-b", "main")
    _git(repository, "config", "user.name", "Policy guard tests")
    _git(repository, "config", "user.email", "policy-guard@example.invalid")
    for relative_path, content in files.items():
        path = repository / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repository, "add", "-A")
    _git(repository, "commit", "-m", "base")
    return repository, _git(repository, "rev-parse", "HEAD").stdout.strip()


def _violation_marker(guard_name: str) -> str:
    if guard_name == "private_lan_cidr":
        return guards.PRIVATE_LAN_CIDR
    if guard_name == "removed_container_host_fields":
        return sorted(guards.REMOVED_CONTAINER_HOST_FIELDS)[0]
    return guards.FORBIDDEN_OPENCLOUD_FIELDS[0]


def test_sanitized_git_env_strips_repository_override_variables() -> None:
    base_env = {
        "PATH": "/usr/bin",
        "HOME": "/home/example",
        "GIT_CONFIG_COUNT": "1",
        "GIT_DIR": "/tmp/one",
        "GIT_WORK_TREE": "/tmp/two",
        "GIT_COMMON_DIR": "/tmp/three",
        "GIT_INDEX_FILE": "/tmp/four",
        "GIT_OBJECT_DIRECTORY": "/tmp/five",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": "/tmp/six",
    }
    result = guards.sanitized_git_env(base_env)
    assert result == {"PATH": "/usr/bin", "HOME": "/home/example", "GIT_CONFIG_COUNT": "1"}
    for name in guards.GIT_REPO_ENV_VARS:
        assert name not in result


@integration
def test_clean_repository_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repository, _ = _init_repo(tmp_path / "clean", {"README.md": "# Clean\n", "docs/guide.md": "# Guide\n"})
    exit_code = guards.main(["--repository", str(repository)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == ""
    assert captured.err == ""


@integration
@pytest.mark.parametrize(
    ("guard_name", "filename"),
    [
        ("private_lan_cidr", "docs/leak.md"),
        ("removed_container_host_fields", "docs/legacy.yml"),
        ("opencloud_host_fields", "docs/custom.yml"),
    ],
)
def test_policy_guard_violations_fail_closed_without_leaking_matched_content(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    guard_name: str,
    filename: str,
) -> None:
    repository, _ = _init_repo(tmp_path / "violation", {"README.md": "# Clean\n"})
    marker = _violation_marker(guard_name)
    sensitive_content = f"sensitive-prefix {marker} sensitive-suffix\n"
    target = repository / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(sensitive_content, encoding="utf-8")
    _git(repository, "add", "-A")
    _git(repository, "commit", "-m", "add violation")

    exit_code = guards.main(["--repository", str(repository)])
    captured = capsys.readouterr()
    output = captured.out + captured.err

    assert exit_code == 1
    assert guard_name in output
    assert filename in output
    assert marker not in output
    assert "sensitive-prefix" not in output
    assert "sensitive-suffix" not in output


@integration
def test_removed_field_guard_checks_non_ignored_untracked_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository, _ = _init_repo(tmp_path / "untracked", {"README.md": "# Clean\n"})
    marker = sorted(guards.REMOVED_CONTAINER_HOST_FIELDS)[0]
    (repository / "untracked.yml").write_text(f"sensitive-prefix {marker}\n", encoding="utf-8")

    exit_code = guards.main(["--repository", str(repository)])
    captured = capsys.readouterr()
    output = captured.out + captured.err

    assert exit_code == 1
    assert "removed_container_host_fields" in output
    assert "untracked.yml" in output
    assert marker not in output
    assert "sensitive-prefix" not in output


@integration
def test_policy_guards_strip_conflicting_git_repository_environment(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_a, _ = _init_repo(tmp_path / "repo_a", {"README.md": "# Clean\n"})
    repo_b, _ = _init_repo(tmp_path / "repo_b", {"README.md": "# B\n"})
    marker = guards.PRIVATE_LAN_CIDR
    (repo_b / "leak.md").write_text(f"{marker}\n", encoding="utf-8")
    _git(repo_b, "add", "-A")
    _git(repo_b, "commit", "-m", "leak")
    (repo_b / "README.md").write_text("# B uncommitted\n", encoding="utf-8")
    head_b_before = _git(repo_b, "rev-parse", "HEAD").stdout.strip()
    status_b_before = _git(repo_b, "status", "--porcelain=v1").stdout
    readme_b_before = (repo_b / "README.md").read_bytes()

    monkeypatch.setenv("GIT_DIR", str(repo_b / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo_b))

    exit_code = guards.main(["--repository", str(repo_a)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ""
    assert captured.err == ""
    assert _git(repo_b, "rev-parse", "HEAD").stdout.strip() == head_b_before
    assert _git(repo_b, "status", "--porcelain=v1").stdout == status_b_before
    assert (repo_b / "README.md").read_bytes() == readme_b_before


@integration
def test_policy_guard_missing_or_invalid_git_repository_fails_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "missing"
    exit_code = guards.main(["--repository", str(missing)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "policy guard error" in captured.err

    not_a_repo = tmp_path / "not-a-repo"
    not_a_repo.mkdir()
    exit_code = guards.main(["--repository", str(not_a_repo)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "policy guard error" in captured.err
