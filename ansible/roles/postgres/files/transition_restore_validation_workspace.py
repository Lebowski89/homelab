#!/usr/bin/python3
"""Serialize the restore-validation workspace transition with the runner lock."""

from __future__ import annotations

import fcntl
import grp
import os
import stat
import sys
import tempfile
from pathlib import Path


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def process_holds_runner(runner_path: Path, inode: int, device: int, *, match_path: bool) -> list[int]:
    holders: list[int] = []
    runner_text = str(runner_path)
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        if match_path:
            try:
                arguments = (entry / "cmdline").read_bytes().split(b"\0")
                if any(argument.decode(errors="ignore") == runner_text for argument in arguments):
                    holders.append(pid)
                    continue
            except OSError:
                pass
        try:
            for descriptor in (entry / "fd").iterdir():
                try:
                    descriptor_stat = descriptor.stat()
                except OSError:
                    continue
                if (descriptor_stat.st_dev, descriptor_stat.st_ino) == (device, inode):
                    holders.append(pid)
                    break
        except OSError:
            continue
    return sorted(holders)


def atomic_replace(directory: Path, destination: Path, payload: bytes, mode: int) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=".restore-transition-", dir=directory)
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        temporary.unlink(missing_ok=True)
        raise


def sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def main() -> None:
    if len(sys.argv) != 6:
        fail("Expected WORK_ROOT LOCK_FILE GROUP STAGED_RUNNER RUNNER_PATH.")
    work_root = Path(sys.argv[1])
    lock_file = Path(sys.argv[2])
    group_name = sys.argv[3]
    staged_runner = Path(sys.argv[4])
    runner_path = Path(sys.argv[5])
    transition_marker = work_root / ".validation-transition"
    if not work_root.is_absolute() or not lock_file.is_absolute():
        fail("Restore-validation work root and lock file must be absolute paths.")
    if lock_file != work_root / "validation.lock":
        fail("Restore-validation lock file must be the runner lock beneath the work root.")
    if staged_runner.parent != runner_path.parent or not staged_runner.name.startswith(runner_path.name + ".transition-"):
        fail("Staged restore-validation runner must be an invocation-owned sibling of the installed runner.")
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

        old_inode: tuple[int, int] | None = None
        old_runner: bytes | None = None
        old_runner_mode = 0o755
        try:
            installed_stat = os.lstat(runner_path)
        except FileNotFoundError:
            installed_stat = None
        except OSError as error:
            fail(f"Unable to inspect the installed restore-validation runner: {error.strerror}.")
        if installed_stat is not None:
            if not stat.S_ISREG(installed_stat.st_mode):
                fail("Installed restore-validation runner is not a regular file.")
            old_inode = (installed_stat.st_dev, installed_stat.st_ino)
            old_runner_mode = stat.S_IMODE(installed_stat.st_mode)
            old_runner = runner_path.read_bytes()
            holders = process_holds_runner(runner_path, old_inode[1], old_inode[0], match_path=True)
            if holders:
                fail(
                    "A restore-validation process has opened the current runner; "
                    "wait for it to finish before changing the workspace owner group."
                )

        try:
            marker_stat = os.lstat(transition_marker)
        except FileNotFoundError:
            marker_stat = None
        except OSError as error:
            fail(f"Unable to inspect the restore-validation transition marker: {error.strerror}.")
        if marker_stat is not None and (not stat.S_ISREG(marker_stat.st_mode) or marker_stat.st_uid != os.geteuid()):
            fail("Restore-validation transition marker has an unexpected type or owner.")

        marker_existed = marker_stat is not None
        previous_group = root_stat.st_gid
        previous_mode = stat.S_IMODE(root_stat.st_mode)
        marker_fd = os.open(
            transition_marker,
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
        try:
            os.ftruncate(marker_fd, 0)
            os.write(marker_fd, b"incomplete\n")
            os.fsync(marker_fd)
        finally:
            os.close(marker_fd)
        sync_directory(work_root)

        try:
            os.replace(staged_runner, runner_path)
            if old_inode is not None:
                holders = process_holds_runner(runner_path, old_inode[1], old_inode[0], match_path=False)
                if holders:
                    raise RuntimeError("old runner process opened during transition")
            os.chown(work_root, -1, validation_group.gr_gid, follow_symlinks=False)
            os.chmod(work_root, 0o710, follow_symlinks=False)
        except (OSError, RuntimeError) as error:
            rollback_ok = True
            try:
                os.chown(work_root, -1, previous_group, follow_symlinks=False)
                os.chmod(work_root, previous_mode, follow_symlinks=False)
                if old_runner is None:
                    runner_path.unlink(missing_ok=True)
                else:
                    atomic_replace(runner_path.parent, runner_path, old_runner, old_runner_mode)
            except OSError:
                rollback_ok = False
            if rollback_ok and not marker_existed:
                try:
                    transition_marker.unlink(missing_ok=True)
                    sync_directory(work_root)
                except OSError:
                    pass
            detail = str(error) if isinstance(error, RuntimeError) else error.strerror
            fail(f"Unable to complete the restore-validation workspace transition: {detail}.")
        transition_marker.unlink()
        sync_directory(work_root)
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
