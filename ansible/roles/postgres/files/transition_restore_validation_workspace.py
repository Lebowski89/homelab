#!/usr/bin/python3
"""Serialize the restore-validation workspace transition with the runner lock."""

from __future__ import annotations

import fcntl
import grp
import os
import stat
import sys
from pathlib import Path


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> None:
    if len(sys.argv) != 6:
        fail("Expected WORK_ROOT LOCK_FILE GROUP STAGED_RUNNER RUNNER_PATH.")
    work_root = Path(sys.argv[1])
    lock_file = Path(sys.argv[2])
    group_name = sys.argv[3]
    staged_runner = Path(sys.argv[4])
    runner_path = Path(sys.argv[5])
    if not work_root.is_absolute() or not lock_file.is_absolute():
        fail("Restore-validation work root and lock file must be absolute paths.")
    if lock_file != work_root / "validation.lock":
        fail("Restore-validation lock file must be the runner lock beneath the work root.")
    if staged_runner.parent != runner_path.parent or staged_runner == runner_path:
        fail("Staged restore-validation runner must be beside the installed runner.")
    if not group_name or "/" in group_name or "\n" in group_name:
        fail("Restore-validation group name is unsafe.")

    os.umask(0o077)
    lock_fd: int | None = None
    try:
        try:
            lock_fd = os.open(lock_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as error:
            fail(f"Unable to open the restore-validation runner lock: {error.strerror}.")
        lock_stat = os.fstat(lock_fd)
        if not stat.S_ISREG(lock_stat.st_mode):
            fail("Restore-validation runner lock is not a regular file.")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail(
                "The restore-validation runner lock is held by another validation; "
                "finish the active restore before changing the workspace owner group."
            )

        try:
            root_stat = os.lstat(work_root)
        except OSError as error:
            fail(f"Unable to inspect the restore-validation work root: {error.strerror}.")
        if not stat.S_ISDIR(root_stat.st_mode):
            fail("Restore-validation work root is not a real directory.")
        if root_stat.st_uid != os.geteuid():
            fail("Restore-validation work root must be owned by root.")
        try:
            pending = []
            with os.scandir(work_root) as entries:
                for entry in entries:
                    if entry.name.startswith("run-"):
                        pending.append(entry.name)
        except OSError as error:
            fail(f"Unable to inspect the restore-validation work root: {error.strerror}.")
        if pending:
            fail("Finish or recover the previous validation runs before changing the workspace owner group.")

        try:
            validation_group = grp.getgrnam(group_name)
        except KeyError:
            fail(f"Restore-validation group is missing: {group_name}.")
        try:
            staged_stat = os.lstat(staged_runner)
        except OSError as error:
            fail(f"Unable to inspect the staged restore-validation runner: {error.strerror}.")
        if not stat.S_ISREG(staged_stat.st_mode):
            fail("Staged restore-validation runner is not a regular file.")
        if staged_stat.st_uid != os.geteuid():
            fail("Staged restore-validation runner has an unexpected owner.")

        previous_group = root_stat.st_gid
        previous_mode = stat.S_IMODE(root_stat.st_mode)
        try:
            os.chown(work_root, -1, validation_group.gr_gid, follow_symlinks=False)
            os.chmod(work_root, 0o710, follow_symlinks=False)
            os.replace(staged_runner, runner_path)
        except OSError as error:
            try:
                os.chown(work_root, -1, previous_group, follow_symlinks=False)
                os.chmod(work_root, previous_mode, follow_symlinks=False)
            except OSError:
                pass
            fail(f"Unable to complete the restore-validation workspace transition: {error.strerror}.")
        print("POSTGRES_BACKUP_RESTORE_VALIDATION_TRANSITION=COMPLETE")
    finally:
        try:
            staged_runner.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    main()
