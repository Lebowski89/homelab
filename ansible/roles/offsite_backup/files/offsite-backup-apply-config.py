#!/usr/bin/python3
"""Atomically apply off-site backup configuration generations under the host lock."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

_HEX64 = re.compile(r"[0-9a-f]{64}")
_RELATIVE_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")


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


def _validate_relative_path(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _RELATIVE_PATH.fullmatch(value):
        raise ApplyError(f"{label} must be a normalized relative path")
    if any(part in {".", ".."} for part in value.split("/")):
        raise ApplyError(f"{label} must be a normalized relative path")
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


def _parse_file_entry(entry: Any, *, generation: bool = False) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ApplyError("configuration plan entry is invalid")
    if generation:
        allowed = {"path", "content", "uid", "gid", "mode"}
        if set(entry) != allowed:
            raise ApplyError("generation configuration entry has missing or unknown fields")
        path = _validate_relative_path(entry.get("path"), "generation configuration target")
        uid = _parse_owner(entry.get("uid"))
        gid = _parse_owner(entry.get("gid"))
        mode = _parse_mode(entry.get("mode"))
        if mode & 0o022:
            raise ApplyError("generation configuration target permissions are too broad")
        content = entry.get("content")
        if not isinstance(content, str):
            raise ApplyError("configuration target content is invalid")
        return {
            "path": path,
            "content": content,
            "uid": uid,
            "gid": gid,
            "mode": mode,
        }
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


def _validate_plan(plan: Any) -> tuple[str | None, str, str, int, list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(plan, dict):
        raise ApplyError("configuration apply plan is invalid")
    if isinstance(plan.get("schema_version"), bool) or plan.get("schema_version") != 3:
        raise ApplyError("configuration apply plan schema must be version 3")
    allowed_plan_keys = {"schema_version", "lock_file", "state_dir", "config_root", "probe_gid", "generation_files", "files"}
    if set(plan) != allowed_plan_keys:
        raise ApplyError("configuration apply plan contains missing or unknown fields")
    lock_file = _validate_canonical_path(plan.get("lock_file"), "lock_file")
    raw_state_dir = plan.get("state_dir")
    state_dir = None if raw_state_dir is None else _validate_canonical_path(raw_state_dir, "state_dir")
    config_root = _validate_canonical_path(plan.get("config_root"), "config_root")
    probe_gid = plan.get("probe_gid")
    if isinstance(probe_gid, bool) or not isinstance(probe_gid, int) or not 0 <= probe_gid <= 2**32 - 2:
        raise ApplyError("configuration probe group is invalid")
    raw_generation_files = plan.get("generation_files")
    if not isinstance(raw_generation_files, list) or not raw_generation_files:
        raise ApplyError("configuration generation plan contains no files")
    generation_files = [_parse_file_entry(entry, generation=True) for entry in raw_generation_files]
    seen_generation: set[str] = set()
    reserved = {"generation.json", "probe-manifest.json", "probe.json"}
    for entry in generation_files:
        if entry["path"] in seen_generation:
            raise ApplyError("configuration generation contains duplicate targets")
        if entry["path"] in reserved:
            raise ApplyError("configuration generation contains a reserved target")
        seen_generation.add(entry["path"])
    if "policy.json" not in seen_generation:
        raise ApplyError("configuration generation must contain policy.json")
    raw_files = plan.get("files")
    if not isinstance(raw_files, list):
        raise ApplyError("configuration apply plan files must be a list")
    files = [_parse_file_entry(entry) for entry in raw_files]
    seen_paths: set[str] = set()
    for entry in files:
        if entry["path"] in seen_paths:
            raise ApplyError("configuration apply plan contains duplicate targets")
        seen_paths.add(entry["path"])
    return state_dir, lock_file, config_root, probe_gid, generation_files, files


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


def _validate_generation_root(config_root: str) -> os.stat_result:
    config_stat = _validate_path_ancestors(config_root, privileged=True, require_exists=True, require_directory=True)
    if config_stat is None:
        raise ApplyError("configuration root is unavailable")
    if config_stat.st_mode & 0o022:
        raise ApplyError("configuration root permissions are unsafe")
    return config_stat


def _validate_all_plan_paths(
    state_dir: str | None,
    lock_file: str,
    config_root: str,
    files: list[dict[str, Any]],
) -> None:
    _validate_path_ancestors(lock_file, privileged=True, require_exists=True)
    if state_dir is not None:
        _validate_path_ancestors(state_dir, privileged=False, require_exists=True, require_directory=True)
        _validate_managed_state_subdirectories(state_dir)
    _validate_generation_root(config_root)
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


GENERATION_TOKEN = "__OFFSITE_BACKUP_POLICY_GENERATION__"


def _validate_generation_files(generation_files: list[dict[str, Any]]) -> dict[str, Any]:
    contents: dict[str, bytes] = {}
    for entry in generation_files:
        content = entry["content"].encode("utf-8")
        contents[entry["path"]] = content
        if entry["path"] == "policy.json":
            try:
                policy = json.loads(content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                raise ApplyError("generation policy.json is not valid JSON") from None
            if not isinstance(policy, dict):
                raise ApplyError("generation policy.json must be a JSON object")
            return policy
    raise ApplyError("generation plan must contain policy.json")


def _probe_metadata_from_policy(policy: dict[str, Any]) -> bytes:
    try:
        source = policy["source"]
        metadata = {
            "schema_version": 1,
            "probe_uid": policy["probe_uid"],
            "worker_uid": policy["worker_uid"],
            "probe_listener_uid": policy["probe_listener_uid"],
            "selinux_probe_domain": policy["selinux_probe_domain"],
            "selinux_worker_domain": policy["selinux_worker_domain"],
            "selinux_listener_domain": policy["selinux_listener_domain"],
            "probe_socket": policy["probe_socket"],
            "approval_dir": policy["approval_dir"],
            "zpool_path": policy["zpool_path"],
            "zfs_path": policy["zfs_path"],
            "source": {
                "pool": source["pool"],
                "pool_guid": source["pool_guid"],
                "dataset": source["dataset"],
                "snapshot_name_pattern": source["snapshot_name_pattern"],
                "staging_views": {
                    "pilot": source["staging_views"]["pilot"],
                    "complete": source["staging_views"]["complete"],
                },
            },
        }
    except (KeyError, TypeError):
        raise ApplyError("generation policy is missing required probe metadata fields") from None
    if not isinstance(policy["probe_uid"], int) or not isinstance(policy["worker_uid"], int):
        raise ApplyError("generation policy identity fields are invalid")
    if policy["probe_uid"] == policy["worker_uid"] or policy["probe_uid"] <= 0 or policy["worker_uid"] <= 0:
        raise ApplyError("generation policy requires distinct non-root probe and worker UIDs")
    return (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _hash_map(entries: list[dict[str, Any]]) -> dict[str, str]:
    return {
        entry["path"]: hashlib.sha256(entry["content"].encode("utf-8")).hexdigest()
        for entry in sorted(entries, key=lambda item: item["path"])
    }


def _manifest_matches(target: Path, files_hashes: dict[str, str]) -> bool:
    manifest_path = target / "generation.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return False
    return isinstance(manifest, dict) and manifest.get("files") == files_hashes


def _choose_generation_id(config_path: Path, entries: list[dict[str, Any]]) -> str:
    files_hashes = _hash_map(entries)
    policy = next(entry for entry in entries if entry["path"] == "policy.json")
    current_link = config_path / "current"
    if os.path.lexists(current_link):
        try:
            if os.path.islink(current_link):
                target_name = os.readlink(current_link)
                match = re.fullmatch(r"generations/([0-9a-f]{64})", target_name)
                if match is not None:
                    target = config_path / target_name
                    manifest = target / "generation.json"
                    manifest_stat = manifest.lstat()
                    if (
                        stat.S_ISREG(manifest_stat.st_mode)
                        and manifest_stat.st_uid == policy["uid"]
                        and manifest_stat.st_gid == policy["gid"]
                        and stat.S_IMODE(manifest_stat.st_mode) == 0o640
                        and _manifest_matches(target, files_hashes)
                    ):
                        return match.group(1)
        except OSError:
            pass
    return secrets.token_hex(32)


def _write_directory_tree(
    root: Path,
    entries: list[dict[str, Any]],
    generation_id: str,
    files_hashes: dict[str, str],
    probe_files_hashes: dict[str, str],
    *,
    directory_uid: int,
    directory_gid: int,
) -> None:
    root.mkdir(mode=0o700)
    with contextlib.suppress(PermissionError):
        os.chown(root, directory_uid, directory_gid)
    root.chmod(0o755)
    created_dirs: set[Path] = {root}
    for entry in sorted(entries, key=lambda item: item["path"]):
        relative = Path(entry["path"])
        parent = root
        for part in relative.parts[:-1]:
            parent = parent / part
            if parent not in created_dirs:
                parent.mkdir(mode=0o750)
                with contextlib.suppress(PermissionError):
                    os.chown(parent, directory_uid, directory_gid)
                parent.chmod(0o755)
                created_dirs.add(parent)
        target = root / relative
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            _set_fd_owner_and_mode(descriptor, entry["uid"], entry["gid"], entry["mode"])
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(entry["content"].encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    policy = next(entry for entry in entries if entry["path"] == "policy.json")
    probe = next(entry for entry in entries if entry["path"] == "probe.json")
    for manifest_name, manifest_data, manifest_gid in (
        (
            "generation.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "generation": generation_id,
                    "files": files_hashes,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            policy["gid"],
        ),
        (
            "probe-manifest.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "generation": generation_id,
                    "files": probe_files_hashes,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            probe["gid"],
        ),
    ):
        manifest_path = root / manifest_name
        manifest_bytes = manifest_data.encode("utf-8")
        descriptor = os.open(
            manifest_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            _set_fd_owner_and_mode(descriptor, directory_uid, manifest_gid, 0o640)
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(manifest_bytes)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    for directory in sorted(created_dirs, key=lambda item: len(item.parts), reverse=True):
        _fsync_directory(directory)


def _generation_matches(target: Path, generation_id: str, entries: list[dict[str, Any]]) -> bool:
    try:
        target_stat = os.lstat(target)
    except OSError:
        return False
    if stat.S_ISLNK(target_stat.st_mode) or not stat.S_ISDIR(target_stat.st_mode):
        raise ApplyError("existing configuration generation is not a directory")
    manifest_path = target / "generation.json"
    try:
        manifest_stat = os.lstat(manifest_path)
        if stat.S_ISLNK(manifest_stat.st_mode) or not stat.S_ISREG(manifest_stat.st_mode):
            raise ApplyError("existing configuration generation manifest is invalid")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ApplyError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ApplyError("existing configuration generation manifest is unreadable") from None
    if not isinstance(manifest, dict) or manifest.get("generation") != generation_id:
        raise ApplyError("existing configuration generation identity conflicts")
    expected = _hash_map(entries)
    if manifest.get("files") != expected:
        raise ApplyError("existing configuration generation content conflicts")
    for entry in entries:
        path = target / entry["path"]
        try:
            file_stat = os.lstat(path)
        except OSError:
            raise ApplyError("existing configuration generation is incomplete") from None
        if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
            raise ApplyError("existing configuration generation contains an invalid target")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected[entry["path"]]:
            raise ApplyError("existing configuration generation content is inconsistent")
    return True


def _remove_tree(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return
    for child in path.iterdir():
        _remove_tree(child)
    path.rmdir()


def _build_generation_entries(generation_files: list[dict[str, Any]], probe_gid: int) -> tuple[list[dict[str, Any]], dict[str, str]]:
    policy = _validate_generation_files(generation_files)
    probe_metadata = _probe_metadata_from_policy(policy)
    entries = [dict(entry) for entry in generation_files]
    probe_entry = {
        "path": "probe.json",
        "content": probe_metadata.decode("utf-8"),
        "uid": os.geteuid(),
        "gid": probe_gid,
        "mode": 0o640,
    }
    entries.append(probe_entry)
    return entries, {"probe.json": hashlib.sha256(probe_metadata).hexdigest()}


def _stage_generation(
    config_root: str,
    entries: list[dict[str, Any]],
    probe_files_hashes: dict[str, str],
) -> tuple[str, bool]:
    config_path = Path(config_root)
    config_stat = os.lstat(config_path)
    generations_dir = config_path / "generations"
    if os.path.lexists(generations_dir):
        generations_stat = os.lstat(generations_dir)
        if stat.S_ISLNK(generations_stat.st_mode) or not stat.S_ISDIR(generations_stat.st_mode):
            raise ApplyError("configuration generations path is unsafe")
        if generations_stat.st_uid != config_stat.st_uid or generations_stat.st_mode & 0o022:
            raise ApplyError("configuration generations directory permissions are unsafe")
    else:
        generations_dir.mkdir(mode=0o755)
        with contextlib.suppress(PermissionError):
            os.chown(generations_dir, config_stat.st_uid, config_stat.st_gid)
        generations_dir.chmod(0o755)
        _fsync_directory(config_path)
    generation_id = _choose_generation_id(config_path, entries)
    target = generations_dir / generation_id
    files_hashes = _hash_map(entries)
    if os.path.lexists(target):
        if not _generation_matches(target, generation_id, entries):
            raise ApplyError("existing configuration generation conflicts")
        return generation_id, False
    staging = config_path / f".staging-generation-{secrets.token_hex(8)}"
    try:
        _write_directory_tree(
            staging,
            entries,
            generation_id,
            files_hashes,
            probe_files_hashes,
            directory_uid=config_stat.st_uid,
            directory_gid=config_stat.st_gid,
        )
        os.rename(staging, target)
        _fsync_directory(generations_dir)
    except ApplyError:
        raise
    except OSError:
        raise ApplyError("configuration generation could not be staged and published") from None
    finally:
        if os.path.lexists(staging):
            with contextlib.suppress(OSError):
                _remove_tree(staging)
    return generation_id, True


def _publish_current_link(config_root: str, generation_id: str) -> bool:
    config_path = Path(config_root)
    current_link = config_path / "current"
    desired_target = f"generations/{generation_id}"
    if os.path.lexists(current_link):
        current_stat = os.lstat(current_link)
        if not stat.S_ISLNK(current_stat.st_mode):
            raise ApplyError("active configuration generation pointer is not a symlink")
        try:
            if os.readlink(current_link) == desired_target:
                return False
        except OSError:
            raise ApplyError("active configuration generation pointer is unreadable") from None
    temporary_link = config_path / f".current.{secrets.token_hex(8)}"
    try:
        os.symlink(desired_target, temporary_link)
        os.replace(temporary_link, current_link)
        _fsync_directory(config_path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temporary_link)
        raise ApplyError("active configuration generation could not be published") from None
    return True


def _publication_marker(config_root: str) -> Path:
    return Path(config_root) / ".publication-incomplete"


def _write_publication_marker(config_root: str, generation_id: str) -> None:
    marker = _publication_marker(config_root)
    config_path = Path(config_root)
    config_stat = os.lstat(config_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(marker, flags, 0o600)
    except OSError:
        raise ApplyError("configuration publication marker could not be written") from None
    try:
        with contextlib.suppress(PermissionError):
            os.fchown(descriptor, config_stat.st_uid, config_stat.st_gid)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write((generation_id + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        _fsync_directory(config_path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _clear_publication_marker(config_root: str) -> None:
    marker = _publication_marker(config_root)
    try:
        marker.unlink()
    except FileNotFoundError:
        return
    except OSError:
        raise ApplyError("configuration publication marker could not be cleared") from None
    _fsync_directory(Path(config_root))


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


def _systemctl(*args: str) -> str:
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        raise ApplyError("Systemd could not reconcile the off-site backup units") from None
    return result.stdout


_UNIT_DIRECTORY = Path("/etc/systemd/system")
_UNIT_KEYS = {
    "Unit": "Description Wants After Requires CollectMode StartLimitIntervalSec StartLimitBurst",
    "Service": (
        "Type KillMode User Group UMask RuntimeDirectory RuntimeDirectoryMode CacheDirectory CacheDirectoryMode Environment "
        "NoNewPrivileges CapabilityBoundingSet AmbientCapabilities PrivateTmp PrivateMounts MountFlags PrivateDevices "
        "ProtectProc ProcSubset RootDirectory MountAPIVFS ProtectSystem ProtectHome ProtectKernelTunables ProtectKernelModules "
        "ProtectControlGroups ProtectClock ProtectHostname RestrictSUIDSGID LockPersonality RestrictNamespaces RestrictRealtime "
        "DevicePolicy DeviceAllow SELinuxContext BindReadOnlyPaths BindPaths InaccessiblePaths Nice IOSchedulingClass "
        "IOSchedulingPriority TimeoutStartSec TimeoutStopSec ExecStart RestrictAddressFamilies ReadOnlyPaths SystemCallArchitectures "
        "SystemCallFilter SystemCallErrorNumber StandardInput StandardOutput StandardError TasksMax MemoryMax"
    ),
    "Timer": "OnCalendar Persistent RandomizedDelaySec AccuracySec Unit",
    "Socket": (
        "ListenStream SocketMode SocketUser SocketGroup DirectoryMode Accept Backlog MaxConnections "
        "MaxConnectionsPerSource TriggerLimitIntervalSec TriggerLimitBurst RemoveOnStop"
    ),
    "Install": "WantedBy",
}
_UNIT_PROPERTIES = ["Id", "Names", "LoadState", "ActiveState", "FragmentPath", "DropInPaths", "NeedDaemonReload"]
_DEPENDENCY_DIRECTORIES = {"requires", "wants", "upholds"}
_UNIT_RELATIONSHIPS = [
    "Requires",
    "Requisite",
    "Wants",
    "BindsTo",
    "PartOf",
    "Upholds",
    "Conflicts",
    "Triggers",
    "OnFailure",
    "OnSuccess",
    "PropagatesReloadTo",
    "PropagatesStopTo",
    "JoinsNamespaceOf",
    "RequiredBy",
    "RequisiteOf",
    "WantedBy",
    "BoundBy",
    "UpheldBy",
    "ConsistsOf",
    "ConflictedBy",
    "Before",
    "After",
    "TriggeredBy",
    "OnFailureOf",
    "OnSuccessOf",
    "ReloadPropagatedFrom",
    "StopPropagatedFrom",
]
_UNIT_EMERGENCY_ACTIONS = ["FailureAction", "SuccessAction", "StartLimitAction", "JobTimeoutAction"]
_SERVICE_HOOKS = ["ExecCondition", "ExecStartPre", "ExecStartPost", "ExecReload", "ExecStop", "ExecStopPost"]
_SOCKET_HOOKS = ["ExecStartPre", "ExecStartPost", "ExecStopPre", "ExecStopPost"]


def _unit_properties(properties: list[str], unit: str | None = None) -> dict[str, str]:
    arguments = ["--system", "--no-pager", "show"]
    if unit is not None:
        arguments.append("--all")
    for name in properties:
        arguments.extend(("--property", name))
    if unit is not None:
        arguments.append(unit)
    output = _systemctl(*arguments)
    result: dict[str, str] = {}
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        if not separator or key not in properties or key in result:
            raise ApplyError("Systemd properties could not be identified reliably")
        result[key] = value
    return result


def _unit_file_bytes(path: Path) -> bytes:
    info = _validate_path_ancestors(str(path), privileged=True, require_exists=True)
    if info is None or info.st_mode & 0o022:
        raise ApplyError("Systemd launch file is not a trusted regular file")
    return path.read_bytes()


def _unit_directives(path: Path, allowed: dict[str, str]) -> dict[str, list[str]]:
    section = ""
    directives: dict[str, list[str]] = {}
    for raw_line in _unit_file_bytes(path).decode("utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]") and line[1:-1] in allowed:
            section = line[1:-1]
            continue
        key, separator, value = line.partition("=")
        if not separator or key not in allowed.get(section, "").split() or line.endswith("\\"):
            raise ApplyError("Unrecognised systemd unit directive")
        key = f"{section}.{key}"
        if key in directives and key not in {"Unit.After", "Service.Environment"}:
            raise ApplyError("Systemd unit contains a repeated directive")
        directives.setdefault(key, []).append(value.strip())
    return directives


def _check_unit_dropin(path: Path) -> None:
    # The distribution may ship this service-wide default. It does not alter launch.
    if path.parent.name != "service.d" or path.name != "10-timeout-abort.conf":
        raise ApplyError("Unrecognised systemd unit drop-in")
    if path.is_symlink() and path.readlink() == Path("/dev/null"):
        _validate_path_ancestors(str(path.parent), privileged=True, require_exists=True, require_directory=True)
        if path.lstat().st_uid != os.geteuid():
            raise ApplyError("Systemd drop-in mask is not trusted")
        return
    if _unit_directives(path, {"Service": "TimeoutStopFailureMode"}) != {"Service.TimeoutStopFailureMode": ["abort"]}:
        raise ApplyError("Unrecognised service-wide systemd drop-in")


def _check_unit_launch(command: str, environment: list[str], arguments: str, config_root: str) -> None:
    probe = arguments == "--socket-peer"
    binary, policy = ("offsite-backup-probe", "probe.json") if probe else ("offsite-backup", "policy.json")
    match = re.fullmatch(
        rf"(?P<root>(?:/[A-Za-z0-9_.-]+)+)/generations/(?P<generation>[0-9a-f]{{64}})/bin/{binary}"
        rf" --config (?P=root)/current/{policy} {re.escape(arguments)}",
        command,
    )
    if match is None:
        raise ApplyError("Legacy or unrecognised systemd launch command")
    if match["root"] != config_root:
        raise ApplyError("Existing systemd launch uses a different publication root")
    generation_id = match["generation"]
    expected = f"OFFSITE_BACKUP_POLICY_GENERATION={generation_id}"
    if probe:
        accepted = environment == [expected]
    else:
        accepted = (
            len(environment) == 2
            and expected in environment
            and any(re.fullmatch(r"RESTIC_CACHE_DIR=(?:/[A-Za-z0-9_.-]+)+", value) for value in environment)
        )
    if not accepted:
        raise ApplyError("Unrecognised systemd launch environment")
    generation = Path(config_root) / "generations" / generation_id
    manifest = json.loads(_unit_file_bytes(generation / "generation.json"))
    executable = f"bin/{binary}"
    if (
        not isinstance(manifest, dict)
        or type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
        or manifest.get("generation") != generation_id
        or not isinstance(manifest.get("files"), dict)
        or manifest["files"].get(executable) != hashlib.sha256(_unit_file_bytes(generation / executable)).hexdigest()
    ):
        raise ApplyError("Systemd launch does not identify a trusted Package A generation")


def _check_worker_namespace(readonly: str, writable: str, root_directory: str, config_root: str) -> None:
    _validate_canonical_path(root_directory, "Systemd worker root")
    expected = 0
    for read_only, paths in ((True, readonly), (False, writable)):
        for bind in paths.split():
            parts = bind.removeprefix("-").split(":")
            source, destination = parts[0], parts[1] if len(parts) > 1 else parts[0]
            if len(parts) > 3 or (len(parts) == 3 and parts[2] not in {"rbind", "norbind"}):
                raise ApplyError("Systemd worker has an unrecognised bind")
            for path in (source, destination):
                if path != "/":
                    _validate_canonical_path(path, "Systemd worker bind")
                    if not re.fullmatch(r"(?:/[A-Za-z0-9_.-]+)+", path):
                        raise ApplyError("Systemd worker has an unrecognised bind path")
            if not (
                destination == "/"
                or destination == config_root
                or destination.startswith(config_root + "/")
                or config_root.startswith(destination + "/")
            ):
                continue
            if (
                read_only
                and source == destination == config_root
                and not bind.startswith("-")
                and (len(parts) <= 2 or parts[2:] == ["norbind"])
            ):
                expected += 1
            else:
                raise ApplyError("Systemd worker has an unrecognised configuration bind")
    if expected != 1:
        raise ApplyError("Systemd worker lacks its read-only configuration bind")


def _check_disk_unit(path: Path, arguments: str, config_root: str, prefix: str) -> None:
    kind = {".service": "Service", ".timer": "Timer", ".socket": "Socket"}[path.suffix]
    directives = _unit_directives(path, {section: _UNIT_KEYS[section] for section in ("Unit", kind, "Install")})
    if kind == "Timer":
        if directives.get("Timer.Unit") != [arguments] or directives.get("Timer.Persistent") != ["true"]:
            raise ApplyError("Unrecognised systemd timer target")
    elif kind == "Socket":
        listener = directives.get("Socket.ListenStream", [""])[0]
        if directives.get("Socket.Accept") != ["yes"] or not re.fullmatch(r"(?:/[A-Za-z0-9_.-]+)+", listener):
            raise ApplyError("Unrecognised systemd probe socket")
        _validate_canonical_path(listener, "Systemd probe listener")
    else:
        if directives.get("Service.Type") != ["oneshot"] or directives.get("Service.NoNewPrivileges") != ["yes"]:
            raise ApplyError("Unrecognised systemd service launch settings")
        command = directives.get("Service.ExecStart", [""])[0]
        _check_unit_launch(command, directives.get("Service.Environment", []), arguments, config_root)
        expected_directory = None if arguments == "--socket-peer" else ["offsite-backup"]
        if directives.get("Service.PrivateTmp") != ["yes"] or any(
            directives.get(f"Service.{setting}") != expected_directory for setting in ("RuntimeDirectory", "CacheDirectory")
        ):
            raise ApplyError("Unrecognised systemd launch directories")
        if arguments == "--socket-peer":
            if any(f"Service.{key}" in directives for key in ("RootDirectory", "BindPaths", "BindReadOnlyPaths")):
                raise ApplyError("Unrecognised systemd probe namespace")
        else:
            _check_worker_namespace(
                directives.get("Service.BindReadOnlyPaths", [""])[0],
                directives.get("Service.BindPaths", [""])[0],
                directives.get("Service.RootDirectory", [""])[0],
                config_root,
            )
    worker = kind == "Service" and arguments != "--socket-peer"
    socket_unit = f"{prefix}-probe.socket"
    install_target = {"Timer": ["timers.target"], "Socket": ["sockets.target"]}.get(kind, [])
    expected = {
        "Unit.Requires": [socket_unit] if worker else [],
        "Unit.Wants": ["network-online.target"] if worker else [],
        "Unit.After": ["network-online.target", socket_unit] if worker else [],
        "Install.WantedBy": install_target,
    }
    for key, values in expected.items():
        actual = [unit for value in directives.get(key, []) for unit in value.split()]
        if sorted(actual) != sorted(values):
            raise ApplyError(f"Unrecognised systemd launch relationship {key}")


def _systemd_escape(value: str) -> str:
    escaped = re.sub(rb"[^A-Za-z0-9_.:/]", lambda match: f"\\x{match[0][0]:02x}".encode(), value.encode()).decode().replace("/", "-")
    return r"\x2e" + escaped[1:] if escaped.startswith(".") else escaped


def _mount_units(paths: set[str]) -> set[str]:
    mounts = set()
    for path in paths:
        for component in (Path(path), *Path(path).parents):
            mounts.add((_systemd_escape(str(component).lstrip("/")) or "-") + ".mount")
    return mounts


def _check_loaded_relationships(
    loaded: dict[str, str], unit: str, kind: str, arguments: str, prefix: str, version: int, probe_instances: set[str]
) -> None:
    if set(_UNIT_RELATIONSHIPS) - loaded.keys():
        raise ApplyError("Systemd did not return all launch relationships")
    present = loaded["LoadState"] == "loaded"
    probe = arguments == "--socket-peer"
    worker = kind == ".service" and not probe
    socket_unit = f"{prefix}-probe.socket"
    expected: dict[str, set[str]] = {}
    allowed: dict[str, set[str]] = {}
    if worker:
        if present:
            expected.update(Requires={socket_unit}, Wants={"network-online.target"}, After={socket_unit, "network-online.target"})
        if unit in {f"{prefix}-backup.service", f"{prefix}-check.service"}:
            timer = unit.removesuffix(".service") + ".timer"
            allowed.update(TriggeredBy={timer}, After={timer})
    elif probe:
        allowed.update(TriggeredBy={socket_unit}, After={socket_unit})
    elif kind == ".timer":
        if present:
            expected["Triggers"] = {arguments}
        allowed.update(WantedBy={"timers.target"}, Before={arguments, "timers.target"})
    else:
        allowed.update(
            WantedBy={"sockets.target"},
            Triggers=probe_instances,
            RequiredBy={
                f"{prefix}-{suffix}.service"
                for suffix in (
                    "backup",
                    "pilot-backup",
                    "check",
                    "manual-init",
                    "manual-resume-complete",
                    "manual-resume-pilot",
                    "manual-restore-verify",
                )
            },
        )
        allowed["Before"] = allowed["RequiredBy"] | probe_instances | {"sockets.target"}

    if present:
        if loaded["DefaultDependencies"] != "yes" or loaded["StopWhenUnneeded"] != "no":
            raise ApplyError("Unrecognised loaded systemd dependency settings")
        for action in _UNIT_EMERGENCY_ACTIONS:
            if loaded[action] != "none":
                raise ApplyError(f"Unrecognised loaded systemd launch action {action}")
        allowed["Conflicts"] = {"shutdown.target"}
        allowed["Requires"] = {"sysinit.target"}
        allowed.setdefault("Before", set()).add("shutdown.target")
        after = allowed.setdefault("After", set())
        after.add("sysinit.target")
        if kind != ".timer":
            slice_unit = "system.slice"
            if "@" in unit:
                slice_unit = "system-" + _systemd_escape(unit.split("@", 1)[0]) + ".slice"
            allowed["Requires"].add(slice_unit)
            after.update((slice_unit, "nss-user-lookup.target"))

        # Mount units vary by host. Only the ancestors of the role's actual mount inputs qualify.
        required_paths, wanted_paths = set(), set()
        if kind == ".service":
            after.update(("basic.target", "systemd-journald.socket", "systemd-tmpfiles-setup.service"))
            if (loaded["RuntimeDirectory"], loaded["CacheDirectory"]) != (("", "") if probe else ("offsite-backup", "offsite-backup")):
                raise ApplyError("Unrecognised loaded systemd launch directories")
            if worker:
                required_paths.update(("/run/offsite-backup", "/var/cache/offsite-backup"))
                after.add("systemd-remount-fs.service")
            temporary_paths = {"/var/tmp"}
            if worker:
                temporary_paths.add(loaded["RootDirectory"])
            if version >= 256:
                wanted_paths.update(temporary_paths | {"/tmp"})
            else:
                required_paths.update(temporary_paths)
                allowed["Wants"] = {"tmp.mount"}
                after.add("tmp.mount")
        elif kind == ".socket":
            listener = re.fullmatch(r"((?:/[A-Za-z0-9_.-]+)+) \(Stream\)", loaded["Listen"])
            if listener is None:
                raise ApplyError("Unrecognised loaded systemd probe listener")
            required_paths.add(_validate_canonical_path(listener[1], "Systemd probe listener"))
        else:
            required_paths.add("/var/lib/systemd/timers")
            after.update(("time-set.target", "time-sync.target"))
        for property_name, paths in (("RequiresMountsFor", required_paths), ("WantsMountsFor", wanted_paths)):
            if set(shlex.split(loaded.get(property_name, ""))) - paths:
                raise ApplyError(f"Unrecognised loaded systemd launch relationship {property_name}")
        allowed["Requires"].update(_mount_units(required_paths))
        allowed.setdefault("Wants", set()).update(_mount_units(wanted_paths))
        after.update(_mount_units(required_paths | wanted_paths))

    for property_name in _UNIT_RELATIONSHIPS:
        required = expected.get(property_name, set())
        # systemctl shell-quotes array members, including escaped mount and slice names.
        actual = set(shlex.split(loaded[property_name]))
        if not required <= actual <= required | allowed.get(property_name, set()):
            raise ApplyError(f"Unrecognised loaded systemd launch relationship {property_name}")


def _check_loaded_unit(
    unit: str, path: Path, arguments: str, config_root: str, prefix: str, version: int, probe_instances: set[str]
) -> None:
    properties = {
        ".service": [
            *_SERVICE_HOOKS,
            "ExecStartEx",
            "Environment",
            "EnvironmentFiles",
            "PassEnvironment",
            "UnsetEnvironment",
            "Type",
            "NoNewPrivileges",
            "RootDirectory",
            "RootImage",
            "BindReadOnlyPaths",
            "BindPaths",
            "TemporaryFileSystem",
            "MountImages",
            "ExtensionImages",
            "ExtensionDirectories",
            "PrivateTmp",
            "RuntimeDirectory",
            "CacheDirectory",
            "Restart",
            "RemainAfterExit",
        ],
        ".socket": [*_SOCKET_HOOKS, "Accept", "Listen"],
        ".timer": ["Unit", "Persistent"],
    }[path.suffix]
    dependency_settings = ["DefaultDependencies", "StopWhenUnneeded", "RequiresMountsFor", *_UNIT_EMERGENCY_ACTIONS]
    if version >= 256:
        dependency_settings.append("WantsMountsFor")
    loaded = _unit_properties([*_UNIT_PROPERTIES, *_UNIT_RELATIONSHIPS, *dependency_settings, *properties], unit)
    # A cached alias can survive removal of its on-disk symlink until the next reload.
    if set(_UNIT_PROPERTIES) - loaded.keys() or loaded["Id"] != unit or shlex.split(loaded["Names"]) != [unit]:
        raise ApplyError("Systemd could not identify the role-owned unit")
    if loaded["NeedDaemonReload"] not in {"yes", "no"}:
        raise ApplyError("Systemd reload state could not be identified")
    for dropin in shlex.split(loaded["DropInPaths"]):
        _check_unit_dropin(Path(_validate_canonical_path(dropin, "Systemd loaded drop-in")))
    if loaded["LoadState"] == "not-found":
        if loaded["FragmentPath"] or loaded["ActiveState"] != "inactive" or loaded.get("ExecStartEx"):
            raise ApplyError("Systemd returned inconsistent details for an absent unit")
        _check_loaded_relationships(loaded, unit, path.suffix, arguments, prefix, version, probe_instances)
        return
    if loaded["LoadState"] != "loaded" or loaded["FragmentPath"] != str(path) or not os.path.lexists(path):
        raise ApplyError("Unrecognised or missing systemd unit fragment")
    # systemctl show --all omits empty Exec* and EnvironmentFiles lists.
    if set(properties + dependency_settings) - loaded.keys() - {*_SERVICE_HOOKS, *_SOCKET_HOOKS, "EnvironmentFiles"}:
        raise ApplyError("Systemd did not return all launch properties")
    if path.suffix == ".timer":
        if loaded["Unit"] != arguments or loaded["Persistent"] != "yes":
            raise ApplyError("Unrecognised loaded systemd timer target")
    elif path.suffix == ".socket":
        if loaded["Accept"] != "yes" or any(loaded.get(key) for key in _SOCKET_HOOKS):
            raise ApplyError("Unrecognised loaded systemd probe socket")
    else:
        extra = [
            *_SERVICE_HOOKS,
            "EnvironmentFiles",
            "PassEnvironment",
            "UnsetEnvironment",
            "RootImage",
            "TemporaryFileSystem",
            "MountImages",
            "ExtensionImages",
            "ExtensionDirectories",
        ]
        if any(loaded.get(key) for key in extra) or (
            loaded["Type"],
            loaded["NoNewPrivileges"],
            loaded["PrivateTmp"],
            loaded["Restart"],
            loaded["RemainAfterExit"],
        ) != ("oneshot", "yes", "yes", "no", "no"):
            raise ApplyError("Unrecognised loaded systemd service launch settings")
        command = re.fullmatch(r"\{ path=([^ ;]+) ; argv\[\]=([^;]+) ; flags= ; [^{}]+ \}", loaded["ExecStartEx"])
        if command is None or command[1] != command[2].partition(" ")[0]:
            raise ApplyError("Unrecognised loaded systemd service command")
        _check_unit_launch(command[2], loaded["Environment"].split(), arguments, config_root)
        if arguments == "--socket-peer":
            if any(loaded[key] for key in ("RootDirectory", "BindPaths", "BindReadOnlyPaths")):
                raise ApplyError("Unrecognised loaded systemd probe namespace")
        else:
            _check_worker_namespace(loaded["BindReadOnlyPaths"], loaded["BindPaths"], loaded["RootDirectory"], config_root)
    _check_loaded_relationships(loaded, unit, path.suffix, arguments, prefix, version, probe_instances)


def _check_dependency_directory(path: Path, role_scope: bool, units: dict[str, str], probe_instance: re.Pattern) -> None:
    stem, _, suffix = path.name.rpartition(".")
    if role_scope:
        _validate_path_ancestors(str(path), privileged=True, require_exists=True, require_directory=True)
        if next(path.iterdir(), None) is not None:
            raise ApplyError(f"Unrecognised systemd dependency directory {path.name}")
    elif path.is_dir():
        # Inspect only incoming links naming a managed unit. Leave unrelated host dependencies alone.
        for link in path.iterdir():
            if link.name not in units and not probe_instance.fullmatch(link.name):
                continue
            expected_target = {".timer": "timers.target", ".socket": "sockets.target"}.get(link.suffix)
            if not (suffix == "wants" and stem == expected_target and link.is_symlink() and link.resolve() == _UNIT_DIRECTORY / link.name):
                raise ApplyError(f"Unrecognised systemd activation link for {link.name} in {path.name}")
            _validate_path_ancestors(str(path), privileged=True, require_exists=True, require_directory=True)
            if link.lstat().st_uid != os.geteuid():
                raise ApplyError(f"Systemd activation link for {link.name} is not trusted")


def _preflight_existing_units(config_root: str, prefix: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+", prefix):
        raise ApplyError("Off-site backup unit prefix is invalid")
    units = {
        f"{prefix}-backup.service": "backup --mode complete",
        f"{prefix}-pilot-backup.service": "backup --mode pilot",
        f"{prefix}-check.service": "check",
        f"{prefix}-probe@.service": "--socket-peer",
        f"{prefix}-probe.socket": "",
        f"{prefix}-backup.timer": f"{prefix}-backup.service",
        f"{prefix}-check.timer": f"{prefix}-check.service",
    }
    manager = _unit_properties(["UnitPath", "Version"])
    unit_paths = [
        Path(_validate_canonical_path(value, "Systemd unit lookup directory")) for value in shlex.split(manager.get("UnitPath", ""))
    ]
    if _UNIT_DIRECTORY not in unit_paths:
        raise ApplyError("Systemd unit lookup directories could not be identified")
    version = re.match(r"v?([0-9]+)\b", manager.get("Version", ""))
    if version is None:
        raise ApplyError("Systemd manager version could not be identified")
    major = int(version[1])
    probe_instance = re.compile(rf"{re.escape(prefix)}-probe@[^/]+\.service")
    fragments = {_UNIT_DIRECTORY / name for name in units}
    lookup_roots = {directory.resolve() for directory in unit_paths}
    role_names = {"service", "timer", "socket"}
    probe_prefixes = {f"{prefix}-probe"}
    loaded_names = {}
    for name in units:
        stem, kind = name.rsplit(".", 1)
        queried = name.replace("@.service", "@readiness-check.service")
        loaded_names[queried] = name
        role_names.update({name, queried})
        prefixes = {stem[: index + 1] for index, char in enumerate(stem.partition("@")[0]) if char == "-" and index != 0}
        role_names.update(f"{short}.{kind}" for short in prefixes)
        if name.endswith("@.service"):
            probe_prefixes.update(prefixes)
    probe_dropin = re.compile(rf"(?:{'|'.join(re.escape(short) for short in sorted(probe_prefixes))})@[^/]*\.service")
    for directory in unit_paths:
        try:
            for entry in directory.iterdir():
                if entry.name in units and entry not in fragments:
                    raise ApplyError(f"Unrecognised on-disk systemd unit {entry.name}")
                if probe_instance.fullmatch(entry.name):
                    raise ApplyError("Unrecognised on-disk systemd probe instance")
                if entry.suffix in {".service", ".timer", ".socket"} and entry.is_symlink():
                    # Inside the lookup path systemd uses the target basename, even when the link is dangling.
                    # Checking every edge also catches the last alias in a chain that leads to a role-owned name.
                    target = entry.parent / entry.readlink()
                    # Resolve the containing path, leaving the destination unit symlink itself untouched.
                    target = Path(os.path.normpath(target.parent.resolve() / target.name))
                    alias_to_role = (target.name in units or probe_instance.fullmatch(target.name) is not None) and any(
                        target.parent.is_relative_to(root) for root in lookup_roots
                    )
                    if entry in fragments or alias_to_role or entry.resolve() in fragments:
                        raise ApplyError(f"Unrecognised systemd alias for a role-owned unit: {entry.name!r}")
                unit_name, _, suffix = entry.name.rpartition(".")
                role_scope = unit_name in role_names or probe_dropin.fullmatch(unit_name) is not None
                if suffix in _DEPENDENCY_DIRECTORIES:
                    _check_dependency_directory(entry, role_scope, units, probe_instance)
                if suffix == "d" and role_scope:
                    _validate_path_ancestors(str(entry), privileged=True, require_exists=True, require_directory=True)
                    for dropin in entry.iterdir():
                        if dropin.suffix == ".conf":
                            _check_unit_dropin(dropin)
        except FileNotFoundError:
            if directory.exists():
                raise
    # Inspect actual connection instances as well as the template's readiness instance.
    connections = _systemctl("--system", "--no-pager", "--no-legend", "--plain", "list-units", "--all", f"{prefix}-probe@*.service")
    probe_instances = set()
    for line in connections.splitlines():
        instance = line.split(maxsplit=1)[0] if line.strip() else ""
        if not probe_instance.fullmatch(instance):
            raise ApplyError("Systemd probe instances could not be identified reliably")
        probe_instances.add(instance)
        loaded_names[instance] = f"{prefix}-probe@.service"
    for name, arguments in units.items():
        path = _UNIT_DIRECTORY / name
        if os.path.lexists(path):
            try:
                _check_disk_unit(path, arguments, config_root, prefix)
            except ApplyError as error:
                raise ApplyError(f"{name} on disk: {error}") from None
    for queried, name in loaded_names.items():
        path = _UNIT_DIRECTORY / name
        try:
            _check_loaded_unit(queried, path, units[name], config_root, prefix, major, probe_instances)
        except ApplyError as error:
            raise ApplyError(f"{queried} in systemd: {error}") from None


def _finish_publication(config_root: str, lock_file: str, generation_id: str, prefix: str) -> bool:
    _validate_generation_root(config_root)
    if not _HEX64.fullmatch(generation_id) or not re.fullmatch(r"[A-Za-z0-9_.@-]+", prefix):
        raise ApplyError("Configuration generation or unit prefix is invalid")
    current = Path(config_root) / "current"
    marker = _publication_marker(config_root)
    with _operation_lock(lock_file):
        if not current.is_symlink() or os.readlink(current) != f"generations/{generation_id}":
            raise ApplyError("Active configuration generation changed before unit reconciliation")
        if not os.path.lexists(marker):
            return False
        marker_stat = marker.lstat()
        if (
            not stat.S_ISREG(marker_stat.st_mode)
            or marker_stat.st_nlink != 1
            or marker_stat.st_uid != os.geteuid()
            or stat.S_IMODE(marker_stat.st_mode) != 0o600
            or marker.read_text(encoding="ascii") != generation_id + "\n"
        ):
            raise ApplyError("Configuration publication marker does not match the active generation")
        units = {
            f"{prefix}-backup.service": "offsite-backup",
            f"{prefix}-pilot-backup.service": "offsite-backup",
            f"{prefix}-check.service": "offsite-backup",
            f"{prefix}-probe@readiness-check.service": "offsite-backup-probe",
            f"{prefix}-probe.socket": None,
        }
        expected_env = f"OFFSITE_BACKUP_POLICY_GENERATION={generation_id}"
        for _attempt in range(5):
            _systemctl("daemon-reload")
            ready = True
            for unit, binary in units.items():
                props = dict(
                    line.split("=", 1)
                    for line in _systemctl(
                        "show",
                        "-p",
                        "LoadState",
                        "-p",
                        "NeedDaemonReload",
                        "-p",
                        "Environment",
                        "-p",
                        "ExecStart",
                        unit,
                    ).splitlines()
                    if "=" in line
                )
                if props.get("LoadState") != "loaded" or props.get("NeedDaemonReload") != "no":
                    ready = False
                    break
                if binary is not None:
                    executable = f"path={config_root}/generations/{generation_id}/bin/{binary} ;"
                    if expected_env not in shlex.split(props.get("Environment", "")) or executable not in props.get("ExecStart", ""):
                        ready = False
                        break
            if ready:
                _systemctl("restart", f"{prefix}-probe.socket")
                _clear_publication_marker(config_root)
                return True
        raise ApplyError("Systemd did not load the expected off-site backup generation")


def main(argv: list[str] | None = None) -> int:
    try:
        args = sys.argv[1:] if argv is None else argv
        if args:
            if len(args) == 3 and args[0] == "--preflight-units":
                _preflight_existing_units(_validate_canonical_path(args[1], "config_root"), args[2])
                return 0
            if len(args) != 5 or args[0] != "--finalize":
                raise ApplyError("Invalid configuration publication command")
            config_root = _validate_canonical_path(args[1], "config_root")
            lock_file = _validate_canonical_path(args[2], "lock_file")
            changed = _finish_publication(config_root, lock_file, args[3], args[4])
            print(json.dumps({"changed": changed}))
            return 0
        raw_plan = sys.stdin.read()
        try:
            plan = json.loads(raw_plan)
        except (json.JSONDecodeError, ValueError):
            raise ApplyError("configuration apply plan is not valid JSON") from None
        state_dir, lock_file, config_root, probe_gid, generation_files, files = _validate_plan(plan)
        entries, probe_files_hashes = _build_generation_entries(generation_files, probe_gid)
        _validate_all_plan_paths(state_dir, lock_file, config_root, files)
        updated_count = 0
        with _operation_lock(lock_file):
            if state_dir is not None:
                _validate_managed_state_subdirectories(state_dir)
            generation_id, generation_staged = _stage_generation(config_root, entries, probe_files_hashes)
            substituted_files = [
                {
                    **entry,
                    "content": entry["content"].replace(GENERATION_TOKEN, generation_id),
                }
                for entry in files
            ]
            link_changed = False
            _write_publication_marker(config_root, generation_id)
            try:
                for entry in substituted_files:
                    if _apply_file(entry):
                        updated_count += 1
                link_changed = _publish_current_link(config_root, generation_id)
            except ApplyError:
                raise
            except OSError:
                raise ApplyError("configuration transaction could not complete") from None
        print(
            json.dumps(
                {
                    "changed": bool(generation_staged or updated_count or link_changed),
                    "updated_count": updated_count,
                    "generation": generation_id,
                },
                sort_keys=True,
            )
        )
        return 0
    except ApplyError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        print(f"configuration apply failed ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
