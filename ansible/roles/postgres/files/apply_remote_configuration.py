#!/usr/bin/python3
"""Apply staged PostgreSQL remote backup configuration under the runner lock."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

Snapshot = tuple[bytes, int] | None
SecretSource = re.compile(r"^secret-(?:0|[1-9][0-9]*)$")
InternalSources = {"repository", "password", "environment", "maintenance-state"}


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def safe_child_path(directory: Path, name: object) -> Path:
    if not isinstance(name, str) or not name or "/" in name or name in (".", ".."):
        fail("Staged configuration source name is unsafe.")
    candidate = directory / name
    if candidate.parent != directory or candidate.name != name:
        fail("Staged configuration source path is unsafe.")
    return candidate


def validate_source(staging_dir: Path, raw: object, *, allow_manifest: bool = False) -> Path:
    if not isinstance(raw, str):
        fail("Remote configuration plan source is invalid.")
    source = safe_child_path(staging_dir, raw)
    if allow_manifest:
        if raw != "manifest":
            fail("Remote configuration plan manifest source is invalid.")
        return source
    if raw == "manifest" or (raw not in InternalSources and not SecretSource.fullmatch(raw)):
        fail("Remote configuration plan references an unexpected staged source.")
    return source


def validate_destination(config_dir: Path, raw: object) -> Path:
    if not isinstance(raw, str) or not raw or "\n" in raw:
        fail("Remote backup configuration destination is unsafe.")
    destination = Path(raw)
    if not destination.is_absolute() or destination.parent != config_dir:
        fail("Remote backup configuration destination must be a direct child of the config directory.")
    if destination.name in ("", ".", "..") or destination == config_dir:
        fail("Remote backup configuration destination is unsafe.")
    return destination


def atomic_write(directory: Path, destination: Path, payload: bytes, mode: int = 0o600) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=".apply-", dir=directory)
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        temporary.unlink(missing_ok=True)
        raise


def snapshot(path: Path, label: str) -> Snapshot:
    try:
        path_stat = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        fail(f"Unable to inspect {label}: {error.strerror}.")
    if not stat.S_ISREG(path_stat.st_mode):
        fail(f"{label} exists but is not a regular file.")
    return path.read_bytes(), stat.S_IMODE(path_stat.st_mode)


def snapshot_staged_file(path: Path, label: str) -> tuple[bytes, int]:
    try:
        source_stat = os.lstat(path)
    except OSError as error:
        fail(f"Unable to inspect {label}: {error.strerror}.")
    if not stat.S_ISREG(source_stat.st_mode) or source_stat.st_uid != os.geteuid():
        fail(f"{label} has an unexpected type or owner.")
    return path.read_bytes(), stat.S_IMODE(source_stat.st_mode)


def cleanup_owned_staging(
    config_dir: Path,
    staging_dir: Path,
    staged_runner: Path,
    runner_path: Path,
    *,
    strict: bool,
) -> None:
    try:
        staging_stat = os.lstat(staging_dir)
    except FileNotFoundError:
        staging_stat = None
    except OSError as error:
        if strict:
            fail(f"Unable to inspect invocation-owned transition staging: {error.strerror}.")
        staging_stat = None
    if staging_stat is not None:
        if (
            not stat.S_ISDIR(staging_stat.st_mode)
            or staging_stat.st_uid != os.geteuid()
            or stat.S_IMODE(staging_stat.st_mode) & 0o077
            or staging_dir.parent != config_dir
            or not staging_dir.name.startswith(".transition-")
        ):
            if strict:
                fail("Invocation-owned transition staging has an unexpected type, owner, or path.")
        else:
            try:
                shutil.rmtree(staging_dir)
            except OSError as error:
                if strict:
                    fail(f"Unable to remove invocation-owned transition staging: {error.strerror}.")
    try:
        staged_stat = os.lstat(staged_runner)
    except FileNotFoundError:
        staged_stat = None
    except OSError as error:
        if strict:
            fail(f"Unable to inspect invocation-owned staged runner: {error.strerror}.")
        staged_stat = None
    if staged_stat is not None:
        if (
            not stat.S_ISREG(staged_stat.st_mode)
            or staged_stat.st_uid != os.geteuid()
            or staged_runner.parent != runner_path.parent
            or not staged_runner.name.startswith(runner_path.name + ".transition-")
        ):
            if strict:
                fail("Invocation-owned staged runner has an unexpected type, owner, or path.")
        else:
            try:
                staged_runner.unlink(missing_ok=True)
            except OSError as error:
                if strict:
                    fail(f"Unable to remove invocation-owned staged runner: {error.strerror}.")


def cleanup_main(args: list[str]) -> None:
    if len(args) != 3:
        fail("Expected --cleanup CONFIG_DIR STAGING_DIR RUNNER_PATH.")
    config_dir = Path(args[0])
    staging_dir = Path(args[1])
    runner_path = Path(args[2])
    if not all(path.is_absolute() for path in (config_dir, staging_dir, runner_path)):
        fail("Remote configuration cleanup paths must be absolute.")
    if staging_dir.parent != config_dir or not staging_dir.name.startswith(".transition-"):
        fail("Remote configuration staging directory is not an invocation-owned transition path.")
    staged_runner = runner_path.parent / (runner_path.name + staging_dir.name)
    os.umask(0o077)
    cleanup_owned_staging(config_dir, staging_dir, staged_runner, runner_path, strict=True)
    print("POSTGRES_BACKUP_REMOTE_CONFIGURATION_STAGING=CLEANED")


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--cleanup":
        cleanup_main(sys.argv[2:])
        return
    if len(sys.argv) != 6:
        fail("Expected STATE_DIR CONFIG_DIR STAGING_DIR STAGED_RUNNER RUNNER_PATH.")
    state_dir = Path(sys.argv[1])
    config_dir = Path(sys.argv[2])
    staging_dir = Path(sys.argv[3])
    staged_runner = Path(sys.argv[4])
    runner_path = Path(sys.argv[5])
    if not all(path.is_absolute() for path in (state_dir, config_dir, staging_dir, staged_runner, runner_path)):
        fail("Remote configuration paths must be absolute.")
    if staging_dir.parent != config_dir or not staging_dir.name.startswith(".transition-"):
        fail("Remote configuration staging directory is not an invocation-owned transition path.")
    if staged_runner.parent != runner_path.parent or not staged_runner.name.startswith(runner_path.name + ".transition-"):
        fail("Staged runner must be an invocation-owned sibling of the installed runner.")

    os.umask(0o077)
    lock_fd: int | None = None
    try:
        for label, directory in (("state", state_dir), ("config", config_dir)):
            try:
                directory_stat = os.lstat(directory)
            except OSError as error:
                fail(f"Unable to inspect PostgreSQL remote backup {label} directory: {error.strerror}.")
            if not stat.S_ISDIR(directory_stat.st_mode):
                fail(f"PostgreSQL remote backup {label} directory is not a real directory.")
            if directory_stat.st_uid != os.geteuid():
                fail(f"PostgreSQL remote backup {label} directory has an unexpected owner.")

        lock_file = state_dir / "remote.lock"
        try:
            lock_fd = os.open(lock_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as error:
            fail(f"Unable to open the PostgreSQL remote runner lock: {error.strerror}.")
        lock_stat = os.fstat(lock_fd)
        if not stat.S_ISREG(lock_stat.st_mode):
            fail("PostgreSQL remote runner lock is not a regular file.")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail(
                "The PostgreSQL remote runner lock is held by an active backup operation; "
                "let it finish before changing repository credentials."
            )

        try:
            staging_stat = os.lstat(staging_dir)
        except OSError as error:
            fail(f"Unable to inspect the remote configuration staging directory: {error.strerror}.")
        if not stat.S_ISDIR(staging_stat.st_mode):
            fail("Remote configuration staging path is not a real directory.")
        if staging_stat.st_uid != os.geteuid():
            fail("Remote configuration staging directory has an unexpected owner.")
        if stat.S_IMODE(staging_stat.st_mode) & 0o077:
            fail("Remote configuration staging directory must be private.")

        plan_path = staging_dir / "plan.json"
        try:
            plan_stat = os.lstat(plan_path)
        except OSError as error:
            fail(f"Unable to inspect the remote configuration plan: {error.strerror}.")
        if not stat.S_ISREG(plan_stat.st_mode):
            fail("Remote configuration plan is not a regular file.")
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            fail("Remote configuration plan is not valid JSON.")
        if not isinstance(plan, dict) or set(plan) != {"writes", "manifest", "removals"}:
            fail("Remote configuration plan has an invalid structure.")
        writes = plan["writes"]
        manifest_entry = plan["manifest"]
        removals = plan["removals"]
        if not isinstance(writes, list) or not isinstance(removals, list):
            fail("Remote configuration plan operations must be lists.")

        seen_sources: set[Path] = set()
        write_destinations: set[Path] = set()
        write_operations: list[tuple[Path, Path, bytes]] = []
        for entry in writes:
            if not isinstance(entry, dict) or set(entry) != {"source", "dest"}:
                fail("Remote configuration write entry is invalid.")
            source = validate_source(staging_dir, entry["source"])
            destination = validate_destination(config_dir, entry["dest"])
            if entry["source"] == "maintenance-state" and destination.name != ".managed-maintenance-unit":
                fail("Remote configuration plan maps the managed maintenance state to an unexpected destination.")
            payload, _ = snapshot_staged_file(source, "Staged remote configuration file")
            if source in seen_sources:
                fail("Remote configuration plan maps one staged input to multiple destinations.")
            if destination in write_destinations:
                fail("Remote configuration plan contains duplicate write destinations.")
            seen_sources.add(source)
            write_destinations.add(destination)
            write_operations.append((source, destination, payload))

        if not isinstance(manifest_entry, dict) or set(manifest_entry) != {"source", "dest"}:
            fail("Remote configuration plan manifest entry is invalid.")
        manifest_source = validate_source(staging_dir, manifest_entry["source"], allow_manifest=True)
        manifest_destination = validate_destination(config_dir, manifest_entry["dest"])
        manifest_payload, _ = snapshot_staged_file(manifest_source, "Staged manifest file")
        if manifest_source in seen_sources:
            fail("Remote configuration plan maps one staged input to multiple destinations.")
        seen_sources.add(manifest_source)
        if manifest_destination in write_destinations:
            fail("Remote configuration plan duplicates the manifest destination.")
        write_destinations.add(manifest_destination)

        removal_destinations: list[Path] = []
        seen_removals: set[Path] = set()
        for raw in removals:
            destination = validate_destination(config_dir, raw)
            if destination in seen_removals:
                fail("Remote configuration plan contains duplicate removal destinations.")
            if destination in write_destinations:
                fail("Remote configuration plan both writes and removes the same destination.")
            seen_removals.add(destination)
            removal_destinations.append(destination)

        staged_runner_payload, staged_runner_mode = snapshot_staged_file(staged_runner, "Staged PostgreSQL remote runner")
        if not staged_runner_mode & 0o111:
            fail("Staged PostgreSQL remote runner is not executable.")

        snapshots: dict[Path, Snapshot] = {}
        for _, destination, _ in write_operations:
            snapshots[destination] = snapshot(destination, f"remote configuration target {destination.name}")
        snapshots[manifest_destination] = snapshot(manifest_destination, "managed-secret manifest")
        for destination in removal_destinations:
            snapshots[destination] = snapshot(destination, f"obsolete configuration target {destination.name}")
        snapshots[runner_path] = snapshot(runner_path, "installed PostgreSQL remote runner")

        config_writes: list[tuple[Path, bytes]] = []
        for _, destination, payload in write_operations:
            existing = snapshots[destination]
            if existing is not None and existing[0] == payload and existing[1] == 0o600:
                continue
            config_writes.append((destination, payload))
        manifest_existing = snapshots[manifest_destination]
        manifest_changed = manifest_existing is None or manifest_existing[0] != manifest_payload or manifest_existing[1] != 0o600
        removal_changes = [destination for destination in removal_destinations if snapshots[destination] is not None]
        runner_existing = snapshots[runner_path]
        runner_changed = runner_existing is None or runner_existing[0] != staged_runner_payload or runner_existing[1] != staged_runner_mode

        if not config_writes and not manifest_changed and not removal_changes and not runner_changed:
            print("POSTGRES_BACKUP_REMOTE_CONFIGURATION=UNCHANGED")
            return

        modified: list[Path] = []

        def rollback() -> list[str]:
            errors: list[str] = []
            for path in reversed(modified):
                original = snapshots[path]
                try:
                    if original is None:
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(path)
                    else:
                        atomic_write(path.parent, path, original[0], original[1])
                except OSError as rollback_error:
                    detail = rollback_error.strerror or str(rollback_error)
                    errors.append(f"{path.name}: {detail}")
            return errors

        try:
            for destination, payload in config_writes:
                modified.append(destination)
                atomic_write(config_dir, destination, payload, 0o600)
            for destination in removal_changes:
                modified.append(destination)
                os.unlink(destination)
            if manifest_changed:
                modified.append(manifest_destination)
                atomic_write(config_dir, manifest_destination, manifest_payload, 0o600)
            if runner_changed:
                modified.append(runner_path)
                os.replace(staged_runner, runner_path)
        except OSError as error:
            rollback_failures = rollback()
            detail = error.strerror or str(error)
            if rollback_failures:
                fail(f"Unable to apply PostgreSQL remote backup configuration ({detail}); rollback failed: {', '.join(rollback_failures)}.")
            fail(f"Unable to apply PostgreSQL remote backup configuration: {detail}.")
        print("POSTGRES_BACKUP_REMOTE_CONFIGURATION=APPLIED")
    finally:
        cleanup_owned_staging(config_dir, staging_dir, staged_runner, runner_path, strict=False)
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    main()
