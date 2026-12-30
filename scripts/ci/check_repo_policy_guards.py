#!/usr/bin/env python3
"""Repository-wide policy guards with sanitized Git environments."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

try:
    from .classify_renovate_docker_tag_only import GIT_REPO_ENV_VARS as GIT_REPO_ENV_VARS
    from .classify_renovate_docker_tag_only import sanitized_git_env
except ImportError:
    from classify_renovate_docker_tag_only import GIT_REPO_ENV_VARS as GIT_REPO_ENV_VARS
    from classify_renovate_docker_tag_only import sanitized_git_env

PRIVATE_LAN_CIDR = "192.168." + "80.0/24"
REMOVED_CONTAINER_HOST_FIELDS = frozenset(f"{'docker'}_{'host'}_{suffix}" for suffix in ("puid", "pgid", "appdata_root", "data_root"))
FORBIDDEN_OPENCLOUD_FIELDS = (
    "docker_" + "host_" + "opencloud_",
    "container_host_" + "opencloud_",
)

GUARD_NAMES = (
    "private_lan_cidr",
    "removed_container_host_fields",
    "opencloud_host_fields",
)


class PolicyGuardError(RuntimeError):
    """Safe, content-free policy guard failure."""


def _git(repository: Path, *args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repository,
            check=True,
            capture_output=True,
            env=sanitized_git_env(),
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise PolicyGuardError("unable to inspect repository") from error


def _listed_paths(repository: Path, *args: str) -> tuple[str, ...]:
    raw = _git(repository, *args, "-z")
    fields = raw.decode("utf-8", errors="surrogateescape").split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    paths: list[str] = []
    for path in fields:
        if not path or path.startswith("/") or "\\" in path:
            raise PolicyGuardError("unsafe tracked path")
        if any(part in {"", ".", ".."} for part in path.split("/")):
            raise PolicyGuardError("unsafe tracked path")
        paths.append(path)
    return tuple(paths)


def _file_contains_any(repository: Path, relative_path: str, markers: tuple[str, ...]) -> bool:
    candidate = (repository / relative_path).resolve()
    root = repository.resolve()
    if candidate != root and root not in candidate.parents:
        raise PolicyGuardError("unsafe repository path")
    if not candidate.is_file():
        return False
    try:
        data = candidate.read_bytes()
    except OSError as error:
        raise PolicyGuardError("unable to read repository file") from error
    return any(marker.encode("utf-8") in data for marker in markers)


def _find_marker_violations(repository: Path, paths: tuple[str, ...], markers: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(path for path in paths if _file_contains_any(repository, path, markers)))


def find_private_lan_cidr_violations(repository: Path) -> tuple[str, ...]:
    paths = _listed_paths(repository, "ls-files")
    return _find_marker_violations(repository, paths, (PRIVATE_LAN_CIDR,))


def find_removed_container_host_field_violations(repository: Path) -> tuple[str, ...]:
    paths = _listed_paths(repository, "ls-files", "--cached", "--others", "--exclude-standard")
    return _find_marker_violations(repository, paths, tuple(sorted(REMOVED_CONTAINER_HOST_FIELDS)))


def find_opencloud_host_field_violations(repository: Path) -> tuple[str, ...]:
    paths = _listed_paths(repository, "ls-files")
    return _find_marker_violations(repository, paths, FORBIDDEN_OPENCLOUD_FIELDS)


def check_repository(repository: Path) -> dict[str, tuple[str, ...]]:
    return {
        "private_lan_cidr": find_private_lan_cidr_violations(repository),
        "removed_container_host_fields": find_removed_container_host_field_violations(repository),
        "opencloud_host_fields": find_opencloud_host_field_violations(repository),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        results = check_repository(args.repository)
    except PolicyGuardError as error:
        print(f"policy guard error: {error}", file=sys.stderr)
        return 1
    failed = False
    for guard_name in GUARD_NAMES:
        offenders = results.get(guard_name, ())
        if not offenders:
            continue
        failed = True
        print(f"{guard_name}: {', '.join(offenders)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
