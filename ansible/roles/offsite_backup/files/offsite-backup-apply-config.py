#!/usr/bin/python3
"""Atomically apply off-site backup configuration files under the host operation lock."""

import contextlib
import fcntl
import json
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Any


class ApplyError(RuntimeError):
    pass


def _validate_canonical_path(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.startswith("/") or value == "/":
        raise ApplyError(f"{label} must be a canonical absolute path")
    if value.endswith("/") or "//" in value:
        raise ApplyError(f"{label} must be a canonical absolute path")
    parts = value.split("/")[1:]
    if any(part in {"", ".", ".."} for part in parts):
        raise ApplyError(f"{label} must be a canonical absolute path")
    return value


def _parse_mode(value: Any) -> int:
    if isinstance(value, bool):
        raise ApplyError("file mode is invalid")
    if isinstance(value, int):
        mode = value
    elif isinstance(value, str) and value:
        try:
            mode = int(value, 8)
        except ValueError:
            raise ApplyError("file mode is invalid") from None
    else:
        raise ApplyError("file mode is invalid")
    if mode < 0 or mode > 0o7777:
        raise ApplyError("file mode is invalid")
    return mode


def _parse_owner(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ApplyError("file ownership is invalid")
    return value


def _parse_file_entry(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ApplyError("configuration plan entry is invalid")
    path = _validate_canonical_path(entry.get("path"), "configuration target")
    content = entry.get("content")
    if not isinstance(content, str):
        raise ApplyError("configuration target content is invalid")
    uid = _parse_owner(entry.get("uid"))
    gid = _parse_owner(entry.get("gid"))
    mode = _parse_mode(entry.get("mode"))
    privileged = entry.get("privileged", False)
    if not isinstance(privileged, bool):
        raise ApplyError("configuration target privilege flag is invalid")
    only_if_absent_or_reseed = entry.get("only_if_absent_or_reseed", False)
    if not isinstance(only_if_absent_or_reseed, bool):
        raise ApplyError("configuration target preservation flag is invalid")
    reseed = entry.get("reseed", False)
    if not isinstance(reseed, bool):
        raise ApplyError("configuration target reseed flag is invalid")
    return {
        "path": path,
        "content": content,
        "uid": uid,
        "gid": gid,
        "mode": mode,
        "privileged": privileged,
        "only_if_absent_or_reseed": only_if_absent_or_reseed,
        "reseed": reseed,
    }


def _validate_plan(plan: Any) -> tuple[str | None, str, list[dict[str, Any]]]:
    if not isinstance(plan, dict):
        raise ApplyError("configuration apply plan is invalid")
    lock_file = _validate_canonical_path(plan.get("lock_file"), "lock_file")
    raw_state_dir = plan.get("state_dir")
    state_dir = None if raw_state_dir is None else _validate_canonical_path(raw_state_dir, "state_dir")
    raw_files = plan.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise ApplyError("configuration apply plan contains no files")
    files = [_parse_file_entry(entry) for entry in raw_files]
    seen_paths: set[str] = set()
    for entry in files:
        if entry["path"] in seen_paths:
            raise ApplyError("configuration apply plan contains duplicate targets")
        seen_paths.add(entry["path"])
    return state_dir, lock_file, files


def _privileged_owner_allowed(owner: int) -> bool:
    euid = os.geteuid()
    if euid == 0:
        return owner == 0
    return owner in {0, euid, os.lstat("/").st_uid}


def _validate_path_ancestors(
    path_value: str,
    *,
    privileged: bool,
    require_exists: bool = False,
    require_directory: bool = False,
) -> os.stat_result | None:
    parts = path_value.split("/")[1:]
    current = Path("/")
    current_stat = os.lstat(current)
    if not stat.S_ISDIR(current_stat.st_mode):
        raise ApplyError("configuration path ancestor is invalid")
    if privileged:
        if not _privileged_owner_allowed(current_stat.st_uid):
            raise ApplyError("configuration path ancestor ownership is unsafe")
        if current_stat.st_mode & 0o022 and not current_stat.st_mode & stat.S_ISVTX:
            raise ApplyError("configuration path ancestor permissions are unsafe")
    final_stat: os.stat_result | None = None
    for index, part in enumerate(parts):
        current = current / part
        is_final = index == len(parts) - 1
        try:
            current_stat = os.lstat(current)
        except FileNotFoundError:
            if is_final and not require_exists:
                return None
            raise ApplyError("configuration path is missing") from None
        except OSError:
            raise ApplyError("configuration path is unreadable") from None
        if stat.S_ISLNK(current_stat.st_mode):
            raise ApplyError("configuration path must not contain symlinks")
        if not is_final:
            if not stat.S_ISDIR(current_stat.st_mode):
                raise ApplyError("configuration path ancestor is not a directory")
            if privileged:
                if not _privileged_owner_allowed(current_stat.st_uid):
                    raise ApplyError("configuration path ancestor ownership is unsafe")
                if current_stat.st_mode & 0o022 and not current_stat.st_mode & stat.S_ISVTX:
                    raise ApplyError("configuration path ancestor permissions are unsafe")
        else:
            if require_directory:
                if not stat.S_ISDIR(current_stat.st_mode):
                    raise ApplyError("configuration path is not a directory")
            elif not stat.S_ISREG(current_stat.st_mode):
                raise ApplyError("configuration target is not a regular file")
            elif current_stat.st_nlink != 1:
                raise ApplyError("configuration target must not be hardlinked")
            if privileged and not _privileged_owner_allowed(current_stat.st_uid):
                raise ApplyError("configuration path ownership is unsafe")
            final_stat = current_stat
    return final_stat


def _validate_managed_state_subdirectories(state_dir: str) -> None:
    for suffix in ("state", "state/receipts"):
        managed = Path(state_dir) / suffix
        if not os.path.lexists(managed):
            continue
        try:
            current = os.lstat(managed)
        except OSError:
            raise ApplyError("managed state directory is unreadable") from None
        if stat.S_ISLNK(current.st_mode) or not stat.S_ISDIR(current.st_mode):
            raise ApplyError("managed state directory must be a non-symlink directory")


def _validate_all_plan_paths(state_dir: str | None, lock_file: str, files: list[dict[str, Any]]) -> None:
    _validate_path_ancestors(lock_file, privileged=True, require_exists=True)
    if state_dir is not None:
        _validate_path_ancestors(state_dir, privileged=False, require_exists=True, require_directory=True)
        _validate_managed_state_subdirectories(state_dir)
    for entry in files:
        _validate_path_ancestors(entry["path"], privileged=entry["privileged"], require_exists=False)


def _set_fd_owner_and_mode(descriptor: int, uid: int, gid: int, mode: int) -> None:
    current = os.fstat(descriptor)
    if current.st_uid != uid or current.st_gid != gid:
        try:
            os.fchown(descriptor, uid, gid)
        except PermissionError:
            raise ApplyError("configuration file ownership could not be applied") from None
    os.fchmod(descriptor, mode)


def _read_existing(path: Path) -> tuple[bytes, os.stat_result]:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise ApplyError("configuration target could not be read") from None
    try:
        current = os.fstat(descriptor)
        if not stat.S_ISREG(current.st_mode):
            raise ApplyError("configuration target is not a regular file")
        if current.st_nlink != 1:
            raise ApplyError("configuration target must not be hardlinked")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks), current
    except OSError:
        raise ApplyError("configuration target could not be read") from None
    finally:
        os.close(descriptor)


def _open_pinned_parent(path: Path, *, privileged: bool, uid: int) -> int:
    parent = path.parent
    try:
        dir_fd = os.open(
            parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
    except OSError:
        raise ApplyError("configuration target parent directory is unavailable") from None
    try:
        dir_stat = os.fstat(dir_fd)
        if not stat.S_ISDIR(dir_stat.st_mode):
            raise ApplyError("configuration target parent directory is invalid")
        if not privileged and os.geteuid() == 0 and dir_stat.st_uid != uid:
            raise ApplyError("configuration target parent directory has unexpected owner")
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(dir_fd)
        raise
    return dir_fd


def _atomic_replace(
    path_value: str,
    content: bytes,
    uid: int,
    gid: int,
    mode: int,
    *,
    privileged: bool = False,
) -> None:
    path = Path(path_value)
    dir_fd = _open_pinned_parent(path, privileged=privileged, uid=uid)
    temporary_name: str | None = None
    descriptor = -1
    try:
        for _attempt in range(16):
            candidate = f".{path.name}.{secrets.token_hex(8)}.tmp"
            try:
                descriptor = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                    dir_fd=dir_fd,
                )
            except FileExistsError:
                continue
            except OSError:
                raise ApplyError("configuration target could not be written") from None
            temporary_name = candidate
            break
        if temporary_name is None:
            raise ApplyError("configuration target could not be written")
        temporary_stat = os.fstat(descriptor)
        if not stat.S_ISREG(temporary_stat.st_mode) or temporary_stat.st_nlink != 1:
            raise ApplyError("temporary configuration file is invalid")
        _set_fd_owner_and_mode(descriptor, uid, gid, mode)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        temporary_name = None
        os.fsync(dir_fd)
    except ApplyError:
        raise
    except OSError:
        raise ApplyError("configuration target could not be written") from None
    finally:
        if descriptor >= 0:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        if temporary_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(temporary_name, dir_fd=dir_fd)
        with contextlib.suppress(OSError):
            os.close(dir_fd)


def _validate_non_privileged_parent(entry: dict[str, Any]) -> None:
    if entry["privileged"]:
        return
    parent = Path(entry["path"]).parent
    try:
        parent_stat = os.lstat(parent)
    except OSError:
        raise ApplyError("configuration target parent directory is unavailable") from None
    if stat.S_ISLNK(parent_stat.st_mode) or not stat.S_ISDIR(parent_stat.st_mode):
        raise ApplyError("configuration target parent directory is invalid")
    if os.geteuid() == 0 and parent_stat.st_uid != entry["uid"]:
        raise ApplyError("configuration target parent directory has unexpected owner")


def _apply_file(entry: dict[str, Any]) -> bool:
    path_value = entry["path"]
    path = Path(path_value)
    _validate_path_ancestors(path_value, privileged=entry["privileged"], require_exists=False)
    _validate_non_privileged_parent(entry)
    existing = os.path.lexists(path)
    if entry["only_if_absent_or_reseed"] and existing and not entry["reseed"]:
        dir_fd = _open_pinned_parent(path, privileged=entry["privileged"], uid=entry["uid"])
        try:
            try:
                descriptor = os.open(
                    path.name,
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=dir_fd,
                )
            except OSError:
                raise ApplyError("existing configuration target could not be opened") from None
            try:
                current = os.fstat(descriptor)
                if not stat.S_ISREG(current.st_mode):
                    raise ApplyError("existing configuration target is not a regular file")
                if current.st_nlink != 1:
                    raise ApplyError("configuration target must not be hardlinked")
                if not entry["privileged"]:
                    if current.st_uid != entry["uid"] or (os.geteuid() == 0 and current.st_gid != entry["gid"]):
                        raise ApplyError("existing worker target has unexpected owner")
                    if stat.S_IMODE(current.st_mode) == entry["mode"]:
                        return False
                    try:
                        os.fchmod(descriptor, entry["mode"])
                    except OSError:
                        raise ApplyError("existing configuration target could not be updated") from None
                    return True
                mode_matches = stat.S_IMODE(current.st_mode) == entry["mode"]
                owner_matches = current.st_uid == entry["uid"] and current.st_gid == entry["gid"]
                if mode_matches and owner_matches:
                    return False
                _set_fd_owner_and_mode(descriptor, entry["uid"], entry["gid"], entry["mode"])
                return True
            except ApplyError:
                raise
            except OSError:
                raise ApplyError("existing configuration target could not be updated") from None
            finally:
                os.close(descriptor)
        finally:
            os.close(dir_fd)

    content = entry["content"].encode("utf-8")
    if existing:
        existing_content, existing_stat = _read_existing(path)
        if (
            existing_content == content
            and existing_stat.st_uid == entry["uid"]
            and existing_stat.st_gid == entry["gid"]
            and stat.S_IMODE(existing_stat.st_mode) == entry["mode"]
        ):
            return False
    _atomic_replace(
        path_value,
        content,
        entry["uid"],
        entry["gid"],
        entry["mode"],
        privileged=entry["privileged"],
    )
    return True


@contextlib.contextmanager
def _operation_lock(lock_file: str):
    _validate_path_ancestors(lock_file, privileged=True, require_exists=True)
    lock_path = Path(lock_file)
    try:
        descriptor = os.open(lock_path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise ApplyError("host operation lock is unavailable") from None
    try:
        current = os.fstat(descriptor)
        if not stat.S_ISREG(current.st_mode):
            raise ApplyError("host operation lock is not a regular file")
        if current.st_nlink != 1:
            raise ApplyError("host operation lock must not be hardlinked")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ApplyError("active off-site backup operation holds host lock; refusing configuration update") from None
        except OSError:
            raise ApplyError("host operation lock could not be acquired") from None
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        with contextlib.suppress(OSError):
            os.close(descriptor)


def main() -> int:
    try:
        raw_plan = sys.stdin.read()
        try:
            plan = json.loads(raw_plan)
        except (json.JSONDecodeError, ValueError):
            raise ApplyError("configuration apply plan is not valid JSON") from None
        state_dir, lock_file, files = _validate_plan(plan)
        _validate_all_plan_paths(state_dir, lock_file, files)
        updated_count = 0
        with _operation_lock(lock_file):
            if state_dir is not None:
                _validate_managed_state_subdirectories(state_dir)
            for entry in files:
                if _apply_file(entry):
                    updated_count += 1
        print(json.dumps({"changed": updated_count > 0, "updated_count": updated_count}, sort_keys=True))
        return 0
    except ApplyError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        print(f"configuration apply failed ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
