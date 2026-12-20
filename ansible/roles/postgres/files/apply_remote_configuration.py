#!/usr/bin/python3
"""Apply staged PostgreSQL remote backup configuration under the runner lock."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def safe_child_path(directory: Path, name: str) -> Path:
    if not isinstance(name, str) or not name or "/" in name or name in (".", ".."):
        fail("Staged configuration source name is unsafe.")
    candidate = directory / name
    if candidate.parent != directory or candidate.name != name:
        fail("Staged configuration source path is unsafe.")
    return candidate


def validate_destination(config_dir: Path, raw: str) -> Path:
    if not isinstance(raw, str) or not raw or "\n" in raw:
        fail("Remote backup configuration destination is unsafe.")
    destination = Path(raw)
    if not destination.is_absolute() or destination.parent != config_dir:
        fail("Remote backup configuration destination must be a direct child of the config directory.")
    if destination.name in ("", ".", "..") or destination == config_dir:
        fail("Remote backup configuration destination is unsafe.")
    return destination


def atomic_write(config_dir: Path, destination: Path, payload: bytes, mode: int = 0o600) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=".apply-", dir=config_dir)
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        directory_fd = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        temporary.unlink(missing_ok=True)
        raise


def main() -> None:
    if len(sys.argv) != 6:
        fail("Expected STATE_DIR CONFIG_DIR STAGING_DIR STAGED_RUNNER RUNNER_PATH.")
    state_dir = Path(sys.argv[1])
    config_dir = Path(sys.argv[2])
    staging_dir = Path(sys.argv[3])
    staged_runner = Path(sys.argv[4])
    runner_path = Path(sys.argv[5])
    if not all(path.is_absolute() for path in (state_dir, config_dir, staging_dir, staged_runner, runner_path)):
        fail("Remote configuration paths must be absolute.")
    if staging_dir != config_dir / ".transition":
        fail("Remote configuration staging directory is not the managed transition path.")
    if staged_runner.parent != runner_path.parent or staged_runner == runner_path:
        fail("Staged runner must be beside the installed runner.")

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
        if not isinstance(plan, dict) or set(plan) != {"writes", "removals"}:
            fail("Remote configuration plan has an invalid structure.")
        writes = plan["writes"]
        removals = plan["removals"]
        if not isinstance(writes, list) or not isinstance(removals, list):
            fail("Remote configuration plan operations must be lists.")

        write_destinations: set[Path] = set()
        write_operations: list[tuple[Path, Path]] = []
        for entry in writes:
            if not isinstance(entry, dict) or set(entry) != {"source", "dest"}:
                fail("Remote configuration write entry is invalid.")
            source = safe_child_path(staging_dir, entry["source"])
            destination = validate_destination(config_dir, entry["dest"])
            try:
                source_stat = os.lstat(source)
            except OSError as error:
                fail(f"Unable to inspect staged remote configuration file: {error.strerror}.")
            if not stat.S_ISREG(source_stat.st_mode) or source_stat.st_uid != os.geteuid():
                fail("Staged remote configuration file has an unexpected type or owner.")
            if destination in write_destinations:
                fail("Remote configuration plan contains duplicate write destinations.")
            write_destinations.add(destination)
            write_operations.append((source, destination))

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

        try:
            staged_runner_stat = os.lstat(staged_runner)
        except OSError as error:
            fail(f"Unable to inspect the staged PostgreSQL remote runner: {error.strerror}.")
        if not stat.S_ISREG(staged_runner_stat.st_mode) or staged_runner_stat.st_uid != os.geteuid():
            fail("Staged PostgreSQL remote runner has an unexpected type or owner.")

        old_runner: bytes | None = None
        old_runner_mode = 0o755
        try:
            runner_stat = os.lstat(runner_path)
        except FileNotFoundError:
            runner_stat = None
        except OSError as error:
            fail(f"Unable to inspect the installed PostgreSQL remote runner: {error.strerror}.")
        if runner_stat is not None:
            if not stat.S_ISREG(runner_stat.st_mode):
                fail("Installed PostgreSQL remote runner is not a regular file.")
            old_runner_mode = stat.S_IMODE(runner_stat.st_mode)
            old_runner = runner_path.read_bytes()

        try:
            os.replace(staged_runner, runner_path)
            for source, destination in write_operations:
                atomic_write(config_dir, destination, source.read_bytes())
            for destination in removal_destinations:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(destination)
        except OSError as error:
            try:
                if old_runner is None:
                    runner_path.unlink(missing_ok=True)
                else:
                    atomic_write(runner_path.parent, runner_path, old_runner, old_runner_mode)
            except OSError:
                pass
            fail(f"Unable to apply PostgreSQL remote backup configuration: {error.strerror}.")
        print("POSTGRES_BACKUP_REMOTE_CONFIGURATION=APPLIED")
    finally:
        with contextlib.suppress(OSError):
            staged_runner.unlink(missing_ok=True)
        try:
            if staging_dir.is_dir() and not staging_dir.is_symlink() and staging_dir == config_dir / ".transition":
                shutil.rmtree(staging_dir)
        except OSError:
            pass
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    main()
