#!/usr/bin/python3
"""Encrypted off-site Restic backup controller with strict source verification."""

import argparse
import contextlib
import dataclasses
import fcntl
import hashlib
import json
import logging
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MOUNTINFO_PATH = Path("/proc/self/mountinfo")
SCHEMA_VERSION = 1
LOCK_RETRY_SECONDS = 0.25
GRACEFUL_STOP_TIMEOUT_SECONDS = 30
DESCENDANT_STOP_TIMEOUT_SECONDS = 5
OPERATIONS = ("backup", "check", "restore_verify")
FORBIDDEN_POOL_PREFIX = "phase1rocky"

_HEX64 = re.compile(r"[0-9a-f]{64}")
_GUID = re.compile(r"[0-9]{1,20}")
_REPOSITORY = re.compile(r"rclone:([A-Za-z0-9][A-Za-z0-9_.-]{0,63}):([A-Za-z0-9][A-Za-z0-9_./-]{0,255})")
_REMOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_CANONICAL_PATH = re.compile(r"/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+")
_POOL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_DATASET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,254}")
_GO_DURATION = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?(?:ns|us|ms|s|m|h))+")
_READ_DATA_SUBSET = re.compile(r"(?:[1-9][0-9]*%|[1-9][0-9]*/[1-9][0-9]*)")
_SNAPSHOT_HOST = re.compile(r"[A-Za-z0-9_.-]+")
_MANIFEST_DIGEST = re.compile(r"[0-9A-Fa-f]{64}")
_OCTAL_ESCAPE = re.compile(r"\\([0-7]{3})")
_SOURCE_VIEW_MODES = ("snapshot_view", "live_dataset")
_SOURCE_REQUIRED_KEYS = (
    "pool",
    "pool_guid",
    "dataset",
    "mountpoint",
    "view_mode",
    "live_mountpoint",
    "snapshot_name_pattern",
    "snapshot_max_start_age_seconds",
    "snapshot_max_retention_age_seconds",
    "capacity_check_interval_seconds",
    "max_pool_capacity_percent",
    "min_pool_free_bytes",
)

_REQUIRED_POLICY_KEYS = (
    "schema_version",
    "repository_file",
    "password_file",
    "rclone_config_file",
    "rclone_remote_name",
    "selection_file",
    "pilot_selection_file",
    "lock_file",
    "state_dir",
    "cache_dir",
    "runtime_dir",
    "metrics_file",
    "restic_path",
    "rclone_path",
    "zpool_path",
    "zfs_path",
    "snapshot_host",
    "expected_repository_id",
    "source",
    "retry_lock",
    "lock_wait_seconds",
    "probe_timeout_seconds",
    "probe_max_retries",
    "probe_retry_delay_seconds",
    "backup_timeout_seconds",
    "check_timeout_seconds",
    "restore_timeout_seconds",
    "check_read_data_subset",
    "rclone_timeout",
    "rclone_contimeout",
    "rclone_retries",
    "rclone_low_level_retries",
)


class BackupError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class CommandFailure(RuntimeError):
    def __init__(self, tool_name: str, returncode: int):
        self.tool_name = tool_name
        self.tool = tool_name
        self.returncode = returncode
        self.code = returncode
        super().__init__(f"{tool_name} exited with status {returncode}")


class CommandTimeout(RuntimeError):
    def __init__(self, tool_name: str, timeout: int | float):
        self.tool_name = tool_name
        self.timeout = timeout
        super().__init__(f"{tool_name} timed out after {timeout} seconds")


class TerminationRequested(BaseException):
    pass


@dataclasses.dataclass(frozen=True)
class SourceIdentitySnapshot:
    pool: str
    pool_guid: str
    dataset: str
    mountpoint: str
    mount_id: int
    mount_root: str
    mountpoint_ino: int
    st_dev: int
    selection_sha256: str
    resolved_paths: tuple[str, ...]
    entry_identities: tuple[tuple[str, int, int, int], ...]
    view_mode: str
    snapshot_name: str | None
    snapshot_guid: str | None
    snapshot_creation: int | None
    snapshot_age_seconds: int | None
    snapshot_retention_exceeded: bool


@dataclasses.dataclass(frozen=True)
class ResumeApproval:
    snapshot_guid: str
    repository_id: str
    selection_sha256: str


@dataclasses.dataclass(frozen=True)
class MountInfoEntry:
    mount_id: int
    mount_root: str
    mount_point: str
    vfs_options: tuple[str, ...]
    optional_fields: tuple[str, ...]
    fstype: str
    mount_source: str
    super_options: tuple[str, ...]


def default_recovery_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "in_progress": {operation: 0 for operation in OPERATIONS},
        "last_attempt": {operation: 0 for operation in OPERATIONS},
        "operation_failed": {operation: 0 for operation in OPERATIONS},
        "last_run_success": {operation: 0 for operation in OPERATIONS},
        "last_duration": {operation: 0 for operation in OPERATIONS},
        "last_complete_backup": None,
        "last_pilot_backup": None,
        "last_complete_success_timestamp": 0,
        "last_pilot_success_timestamp": 0,
        "last_processed_bytes": 0,
        "last_added_bytes": 0,
        "last_integrity_check": None,
        "last_integrity_check_success_timestamp": 0,
        "last_restore_verification": None,
        "last_pilot_restore_verification": None,
        "last_restore_verify_success_timestamp": 0,
        "last_pilot_restore_verify_success_timestamp": 0,
        "partial_backup_detected": 0,
        "source_snapshot_age_seconds": 0,
        "source_snapshot_retention_exceeded": 0,
    }


def _state_base(policy: dict[str, Any]) -> Path:
    return Path(policy["state_dir"])


def _state_dir(policy: dict[str, Any]) -> Path:
    return _state_base(policy) / "state"


def _receipts_dir(policy: dict[str, Any]) -> Path:
    return _state_dir(policy) / "receipts"


def _recovery_state_path(policy: dict[str, Any]) -> Path:
    return _state_dir(policy) / "recovery_state.json"


def _repository_identity_path(policy: dict[str, Any]) -> Path:
    return _state_dir(policy) / "repository_identity.json"


def _operation_lock_path(policy: dict[str, Any]) -> Path:
    return Path(policy["lock_file"])


def _forbidden_pool_or_dataset(value: str) -> bool:
    return value == FORBIDDEN_POOL_PREFIX or value.startswith(FORBIDDEN_POOL_PREFIX + "/")


def _canonical_path(value: Any, field: str, code: str = "invalid_policy") -> str:
    if not isinstance(value, str) or not _CANONICAL_PATH.fullmatch(value) or any(part in {".", ".."} for part in value.split("/")):
        raise BackupError(code, f"{field} must be a canonical absolute path")
    return value


def _require_string(policy: dict[str, Any], key: str) -> str:
    value = policy.get(key)
    if not isinstance(value, str):
        raise BackupError("invalid_policy", f"{key} must be a string")
    return value


def _require_int(policy: dict[str, Any], key: str, minimum: int, maximum: int) -> int:
    value = policy.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise BackupError("invalid_policy", f"{key} must be an integer from {minimum} through {maximum}")
    return value


def _require_go_duration(policy: dict[str, Any], key: str) -> str:
    value = _require_string(policy, key)
    if not _GO_DURATION.fullmatch(value):
        raise BackupError("invalid_policy", f"{key} must be a Go duration")
    return value


def _read_regular_file_text(
    path: Path,
    label: str,
    *,
    code: str = "invalid_policy",
    mode_mask: int = 0,
    max_bytes: int = 1024 * 1024,
) -> str:
    try:
        file_stat = os.lstat(path)
    except OSError:
        raise BackupError(code, f"{label} is missing or unreadable") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise BackupError(code, f"{label} must be a regular non-symlink file")
    if file_stat.st_mode & mode_mask:
        raise BackupError(code, f"{label} permissions are too broad")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
    except OSError:
        raise BackupError(code, f"{label} is unreadable") from None
    try:
        current_stat = os.fstat(descriptor)
        if not stat.S_ISREG(current_stat.st_mode) or current_stat.st_ino != file_stat.st_ino or current_stat.st_dev != file_stat.st_dev:
            raise BackupError(code, f"{label} changed during validation")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise BackupError(code, f"{label} is too large")
            chunks.append(chunk)
    except OSError:
        raise BackupError(code, f"{label} is unreadable") from None
    finally:
        os.close(descriptor)
    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        raise BackupError(code, f"{label} is not valid UTF-8") from None


def _repository_parts(policy: dict[str, Any]) -> tuple[str, str]:
    raw = _read_regular_file_text(Path(policy["repository_file"]), "repository_file", max_bytes=4096)
    if raw.endswith("\n"):
        raw = raw[:-1]
    if not raw or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise BackupError("invalid_policy", "repository_file must contain a single repository endpoint")
    match = _REPOSITORY.fullmatch(raw)
    if not match:
        raise BackupError("invalid_policy", "repository_file must contain a valid rclone repository endpoint")
    remote, repository_path = match.groups()
    if remote != policy["rclone_remote_name"]:
        raise BackupError("invalid_policy", "repository_file remote does not match rclone_remote_name")
    if (
        ".." in repository_path
        or "//" in repository_path
        or repository_path.startswith("/")
        or repository_path.endswith("/")
        or any(part in {"", ".", ".."} for part in repository_path.split("/"))
    ):
        raise BackupError("invalid_policy", "repository_file path must not contain unsafe path components")
    return remote, repository_path


@dataclasses.dataclass(frozen=True)
class SourceSettings:
    pool: str
    pool_guid: str
    dataset: str
    mountpoint: str
    view_mode: str
    live_mountpoint: str
    snapshot_name_pattern: str
    snapshot_max_start_age_seconds: int
    snapshot_max_retention_age_seconds: int
    capacity_check_interval_seconds: int
    max_pool_capacity_percent: int
    min_pool_free_bytes: int


def _paths_overlap(first: str, second: str) -> bool:
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


def _source_int(source: dict[str, Any], key: str, minimum: int, maximum: int) -> int:
    value = source.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise BackupError(
            "invalid_policy",
            f"source {key} must be an integer from {minimum} through {maximum}",
        )
    return value


def _validate_source(source: Any) -> SourceSettings:
    if not isinstance(source, dict) or any(key not in source for key in _SOURCE_REQUIRED_KEYS):
        raise BackupError("invalid_policy", "source must declare all required pool, dataset, mountpoint, and snapshot view fields")
    pool = source["pool"]
    if not isinstance(pool, str) or not _POOL_NAME.fullmatch(pool) or _forbidden_pool_or_dataset(pool):
        raise BackupError("invalid_policy", "source pool declaration is invalid or forbidden")
    pool_guid = source["pool_guid"]
    if not isinstance(pool_guid, str) or not _GUID.fullmatch(pool_guid):
        raise BackupError("invalid_policy", "source pool_guid must be a decimal ZFS GUID")
    dataset = source["dataset"]
    if (
        not isinstance(dataset, str)
        or not _DATASET_NAME.fullmatch(dataset)
        or _forbidden_pool_or_dataset(dataset)
        or ".." in dataset
        or "//" in dataset
        or dataset.endswith("/")
        or any(part in {"", ".", ".."} for part in dataset.split("/"))
        or not (dataset == pool or dataset.startswith(pool + "/"))
    ):
        raise BackupError("invalid_policy", "source dataset declaration is invalid or forbidden")
    mountpoint = _canonical_path(source["mountpoint"], "source mountpoint")
    view_mode = source["view_mode"]
    if not isinstance(view_mode, str) or view_mode not in _SOURCE_VIEW_MODES:
        raise BackupError("invalid_policy", "source view_mode must be snapshot_view or live_dataset")
    live_mountpoint_raw = source["live_mountpoint"]
    if not isinstance(live_mountpoint_raw, str):
        raise BackupError("invalid_policy", "source live_mountpoint must be a string")
    live_mountpoint = _canonical_path(live_mountpoint_raw, "source live_mountpoint") if live_mountpoint_raw else ""
    if live_mountpoint and _paths_overlap(live_mountpoint, mountpoint):
        raise BackupError("invalid_policy", "source live_mountpoint must not overlap source mountpoint")
    pattern = source["snapshot_name_pattern"]
    if not isinstance(pattern, str) or not pattern or len(pattern) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in pattern):
        raise BackupError("invalid_policy", "source snapshot_name_pattern is invalid")
    try:
        compiled_pattern = re.compile(pattern)
    except re.error:
        raise BackupError("invalid_policy", "source snapshot_name_pattern is not a valid regular expression") from None
    if not pattern.startswith("^") or not pattern.endswith("$"):
        raise BackupError("invalid_policy", "source snapshot_name_pattern must be anchored with ^ and $")
    _ = compiled_pattern
    max_start_age = _source_int(source, "snapshot_max_start_age_seconds", 60, 2592000)
    max_retention_age = _source_int(source, "snapshot_max_retention_age_seconds", 300, 7776000)
    if max_retention_age < max_start_age:
        raise BackupError(
            "invalid_policy",
            "source snapshot_max_retention_age_seconds must be at least snapshot_max_start_age_seconds",
        )
    capacity_check_interval = _source_int(source, "capacity_check_interval_seconds", 0, 86400)
    max_pool_capacity = _source_int(source, "max_pool_capacity_percent", 1, 95)
    min_pool_free = _source_int(source, "min_pool_free_bytes", 0, 2**63 - 1)
    return SourceSettings(
        pool=pool,
        pool_guid=pool_guid,
        dataset=dataset,
        mountpoint=mountpoint,
        view_mode=view_mode,
        live_mountpoint=live_mountpoint,
        snapshot_name_pattern=pattern,
        snapshot_max_start_age_seconds=max_start_age,
        snapshot_max_retention_age_seconds=max_retention_age,
        capacity_check_interval_seconds=capacity_check_interval,
        max_pool_capacity_percent=max_pool_capacity,
        min_pool_free_bytes=min_pool_free,
    )


def _parse_resume_approval(snapshot_guid: Any, repository_id: Any, selection_sha256: Any) -> ResumeApproval | None:
    values = (snapshot_guid, repository_id, selection_sha256)
    if all(value is None or value == "" for value in values):
        return None
    if any(value is None or value == "" for value in values):
        raise BackupError(
            "invalid_resume_approval",
            "Same-snapshot resumption requires all snapshot GUID, repository ID, and selection SHA-256 bindings",
        )
    if not all(isinstance(value, str) for value in values) or not (
        _GUID.fullmatch(snapshot_guid) and _HEX64.fullmatch(repository_id) and _HEX64.fullmatch(selection_sha256)
    ):
        raise BackupError("invalid_resume_approval", "Same-snapshot resumption bindings are not valid identifiers")
    return ResumeApproval(
        snapshot_guid=snapshot_guid,
        repository_id=repository_id,
        selection_sha256=selection_sha256,
    )


def validate_policy(policy: Any) -> dict[str, Any]:
    if not isinstance(policy, dict):
        raise BackupError("invalid_policy", "Policy must be a JSON object")
    for key in _REQUIRED_POLICY_KEYS:
        if key not in policy:
            raise BackupError("invalid_policy", f"Policy is missing required field {key}")
    schema_version = policy.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != SCHEMA_VERSION:
        raise BackupError("invalid_policy", "Unsupported policy schema version")

    for key in (
        "repository_file",
        "password_file",
        "rclone_config_file",
        "selection_file",
        "pilot_selection_file",
        "lock_file",
        "state_dir",
        "cache_dir",
        "runtime_dir",
        "metrics_file",
        "restic_path",
        "rclone_path",
        "zpool_path",
        "zfs_path",
    ):
        _canonical_path(policy[key], key)

    remote_name = _require_string(policy, "rclone_remote_name")
    if not _REMOTE_NAME.fullmatch(remote_name) or ".." in remote_name:
        raise BackupError("invalid_policy", "rclone_remote_name is invalid")
    snapshot_host = _require_string(policy, "snapshot_host")
    if not _SNAPSHOT_HOST.fullmatch(snapshot_host):
        raise BackupError("invalid_policy", "snapshot_host is invalid")

    expected_repository_id = _require_string(policy, "expected_repository_id")
    if expected_repository_id and not _HEX64.fullmatch(expected_repository_id):
        raise BackupError("invalid_policy", "expected_repository_id must be 64 lowercase hexadecimal characters")

    if policy["selection_file"] == policy["pilot_selection_file"]:
        raise BackupError("invalid_policy", "pilot_selection_file must be distinct from selection_file")

    source = _validate_source(policy.get("source"))
    if source.live_mountpoint:
        managed_paths = [
            str(Path(policy["lock_file"]).parent),
            policy["lock_file"],
            policy["state_dir"],
            policy["cache_dir"],
            policy["runtime_dir"],
            policy["metrics_file"],
            str(Path(policy["metrics_file"]).parent),
            str(Path(policy["repository_file"]).parent),
            str(Path(policy["password_file"]).parent),
            str(Path(policy["selection_file"]).parent),
            str(Path(policy["pilot_selection_file"]).parent),
            str(Path(policy["rclone_config_file"]).parent),
        ]
        for managed in managed_paths:
            if _paths_overlap(source.live_mountpoint, managed):
                raise BackupError("invalid_policy", "source live_mountpoint must not overlap managed off-site backup paths")
    lock_path = Path(policy["lock_file"])
    lock_dir = str(lock_path.parent)
    lock_managed_paths = [
        source.mountpoint,
        policy["state_dir"],
        policy["cache_dir"],
        policy["runtime_dir"],
        policy["metrics_file"],
        str(Path(policy["metrics_file"]).parent),
        policy["repository_file"],
        policy["password_file"],
        policy["selection_file"],
        policy["pilot_selection_file"],
        policy["rclone_config_file"],
    ]
    if source.live_mountpoint:
        lock_managed_paths.append(source.live_mountpoint)
    for managed in lock_managed_paths:
        if _paths_overlap(policy["lock_file"], managed) or _paths_overlap(lock_dir, managed):
            raise BackupError("invalid_policy", "lock_file must not overlap the source or managed paths")
    _repository_parts(policy)

    _read_regular_file_text(Path(policy["password_file"]), "password_file", mode_mask=0o027)
    _read_regular_file_text(Path(policy["rclone_config_file"]), "rclone_config_file", mode_mask=0o077)

    _require_go_duration(policy, "retry_lock")
    _require_go_duration(policy, "rclone_timeout")
    _require_go_duration(policy, "rclone_contimeout")
    _require_int(policy, "lock_wait_seconds", 0, 86400)
    _require_int(policy, "probe_timeout_seconds", 1, 3600)
    _require_int(policy, "probe_max_retries", 0, 20)
    _require_int(policy, "probe_retry_delay_seconds", 0, 3600)
    _require_int(policy, "backup_timeout_seconds", 1, 1209600)
    _require_int(policy, "check_timeout_seconds", 1, 604800)
    _require_int(policy, "restore_timeout_seconds", 1, 604800)
    _require_int(policy, "rclone_retries", 0, 20)
    _require_int(policy, "rclone_low_level_retries", 1, 100)

    subset = _require_string(policy, "check_read_data_subset")
    if subset and not _READ_DATA_SUBSET.fullmatch(subset):
        raise BackupError("invalid_policy", "check_read_data_subset is invalid")
    return policy


def load_policy(path: str | Path) -> dict[str, Any]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise BackupError("invalid_policy", "Policy file is unreadable") from None
    try:
        policy = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        raise BackupError("invalid_policy", "Policy file is not valid JSON") from None
    return validate_policy(policy)


def _validate_lock_settings(policy: Any) -> tuple[Path, int]:
    if not isinstance(policy, dict):
        raise BackupError("invalid_policy", "Policy must be a JSON object")
    if "lock_file" not in policy:
        raise BackupError("invalid_policy", "Policy is missing required field lock_file")
    lock_file = Path(_canonical_path(policy.get("lock_file"), "lock_file"))
    wait_seconds = policy.get("lock_wait_seconds")
    if isinstance(wait_seconds, bool) or not isinstance(wait_seconds, int) or not 0 <= wait_seconds <= 86400:
        raise BackupError("invalid_policy", "lock_wait_seconds must be an integer from 0 through 86400")
    return lock_file, wait_seconds


def _read_lock_bootstrap(config_path: Path) -> tuple[Path, int]:
    text = _read_regular_file_text(config_path, "policy_file", max_bytes=4 * 1024 * 1024)
    try:
        policy = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        raise BackupError("invalid_policy", "Policy file is not valid JSON") from None
    return _validate_lock_settings(policy)


def clean_environment(policy: dict[str, Any]) -> dict[str, str]:
    environment = {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "LC_ALL": "C",
        "LANG": "C",
    }
    rclone_config = policy.get("rclone_config_file")
    if rclone_config:
        environment["RCLONE_CONFIG"] = str(rclone_config)
        environment["XDG_CONFIG_HOME"] = str(Path(rclone_config).parent)
    cache_dir = policy.get("cache_dir")
    if cache_dir:
        environment["RESTIC_CACHE_DIR"] = str(cache_dir)
        environment["HOME"] = str(cache_dir)
        environment["XDG_CACHE_HOME"] = str(cache_dir)
    return environment


def _close_process_streams(process: Any) -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(process, stream_name, None)
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.close()


def _process_group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _wait_process_group_gone(pgid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while _process_group_exists(pgid):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))
    return True


def _graceful_stop_process(process: Any) -> None:
    pid = int(process.pid)
    try:
        if process.poll() is None:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
        try:
            process.wait(timeout=GRACEFUL_STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                os.killpg(pid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=DESCENDANT_STOP_TIMEOUT_SECONDS)
        if _process_group_exists(pid):
            with contextlib.suppress(OSError):
                os.killpg(pid, signal.SIGTERM)
            if not _wait_process_group_gone(pid, DESCENDANT_STOP_TIMEOUT_SECONDS):
                with contextlib.suppress(OSError):
                    os.killpg(pid, signal.SIGKILL)
                _wait_process_group_gone(pid, DESCENDANT_STOP_TIMEOUT_SECONDS)
    finally:
        _close_process_streams(process)


def execute(
    argv: list[str] | tuple[str, ...],
    *,
    timeout: int | float,
    env: dict[str, str] | None = None,
    watchdog: Any = None,
    watchdog_interval: int | float | None = None,
) -> bytes:
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(argument, str) and argument for argument in argv):
        raise BackupError("invalid_command", "Command invocation is invalid")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise BackupError("invalid_command", "Command timeout must be positive")
    tool = Path(argv[0]).name or "command"
    process: Any = None
    if watchdog is None or not watchdog_interval or watchdog_interval <= 0:
        try:
            try:
                process = subprocess.Popen(
                    list(argv),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    shell=False,
                    start_new_session=True,
                )
            except OSError:
                raise CommandFailure(tool, 127) from None
            stdout, _stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if process is not None:
                _graceful_stop_process(process)
            raise CommandTimeout(tool, timeout) from None
        except BaseException:
            if process is not None:
                _graceful_stop_process(process)
            raise
        finally:
            if process is not None and process.returncode is not None:
                _close_process_streams(process)
        if process.returncode != 0:
            raise CommandFailure(tool, process.returncode)
        return stdout

    stdout_chunks: list[bytes] = []
    threads: list[threading.Thread] = []

    def drain(stream: Any, chunks: list[bytes] | None) -> None:
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                if chunks is not None:
                    chunks.append(chunk)
        except (OSError, ValueError):
            return

    try:
        try:
            process = subprocess.Popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                shell=False,
                start_new_session=True,
            )
        except OSError:
            raise CommandFailure(tool, 127) from None
        threads = [
            threading.Thread(target=drain, args=(process.stdout, stdout_chunks), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, None), daemon=True),
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + timeout
        next_watchdog = time.monotonic() + watchdog_interval
        while True:
            if process.returncode is not None:
                break
            now = time.monotonic()
            if now >= deadline:
                raise CommandTimeout(tool, timeout)
            wait_until = min(deadline, next_watchdog)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=max(0.0, wait_until - now))
            if process.returncode is not None:
                break
            now = time.monotonic()
            if now >= deadline:
                raise CommandTimeout(tool, timeout)
            if now >= next_watchdog:
                watchdog()
                next_watchdog = time.monotonic() + watchdog_interval
    except subprocess.TimeoutExpired:
        if process is not None:
            _graceful_stop_process(process)
        raise CommandTimeout(tool, timeout) from None
    except BaseException:
        if process is not None:
            _graceful_stop_process(process)
        raise
    finally:
        for thread in threads:
            thread.join(timeout=2.0)
        if process is not None and process.returncode is not None:
            _close_process_streams(process)
    if process.returncode != 0:
        raise CommandFailure(tool, process.returncode)
    return b"".join(stdout_chunks)


def restic_command(policy: dict[str, Any], *args: str) -> list[str]:
    rclone_args = (
        f"serve restic --stdio --config {policy['rclone_config_file']} "
        f"--timeout {policy['rclone_timeout']} "
        f"--contimeout {policy['rclone_contimeout']} "
        f"--retries {policy['rclone_retries']} "
        f"--low-level-retries {policy['rclone_low_level_retries']}"
    )
    return [
        policy["restic_path"],
        "--repository-file",
        str(policy["repository_file"]),
        "--password-file",
        str(policy["password_file"]),
        "--retry-lock",
        str(policy["retry_lock"]),
        "-o",
        f"rclone.program={policy['rclone_path']}",
        "-o",
        f"rclone.args={rclone_args}",
        *args,
    ]


def run_restic(
    policy: dict[str, Any],
    *args: str,
    timeout: int,
    watchdog: Any = None,
    watchdog_interval: int | float | None = None,
) -> bytes:
    kwargs: dict[str, Any] = {}
    if watchdog is not None or watchdog_interval is not None:
        kwargs = {"watchdog": watchdog, "watchdog_interval": watchdog_interval}
    return execute(
        restic_command(policy, *args),
        timeout=timeout,
        env=clean_environment(policy),
        **kwargs,
    )


def parse_repository_config(output: bytes) -> dict[str, Any]:
    try:
        data = json.loads(output.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise BackupError("invalid_repository_config", "Repository configuration response is invalid") from None
    if not isinstance(data, dict):
        raise BackupError("invalid_repository_config", "Repository configuration response is invalid")
    repository_id = data.get("id")
    if not isinstance(repository_id, str) or not _HEX64.fullmatch(repository_id):
        raise BackupError("invalid_repository_config", "Repository configuration did not contain a valid identifier")
    return data


def probe_repository(policy: dict[str, Any], *, allow_retry: bool = True) -> dict[str, Any]:
    max_retries = int(policy.get("probe_max_retries", 0)) if allow_retry else 0
    delay = int(policy.get("probe_retry_delay_seconds", 0))
    timeout = int(policy.get("probe_timeout_seconds", 60))
    attempts = 1 + max_retries
    for attempt in range(attempts):
        try:
            output = run_restic(policy, "cat", "config", timeout=timeout)
        except CommandFailure as error:
            if error.returncode != 1 or attempt == attempts - 1:
                raise
            if delay > 0:
                time.sleep(delay)
            continue
        except (CommandTimeout, subprocess.TimeoutExpired):
            if attempt == attempts - 1:
                raise
            if delay > 0:
                time.sleep(delay)
            continue
        return parse_repository_config(output)
    raise BackupError("repository_probe_failed", "Repository probe failed")


def require_expected_repository(policy: dict[str, Any]) -> dict[str, Any]:
    expected = policy.get("expected_repository_id")
    if not isinstance(expected, str) or not _HEX64.fullmatch(expected):
        raise BackupError("missing_expected_repository_id", "Expected repository identity is not configured")
    try:
        config = probe_repository(policy)
    except CommandFailure as error:
        if error.returncode == 10:
            raise BackupError("repository_uninitialized", "Repository is not initialized") from None
        if error.returncode == 12:
            raise BackupError("repository_password_rejected", "Repository password was rejected") from None
        raise BackupError("repository_probe_failed", f"Repository backend failure with status {error.returncode}") from None
    except (CommandTimeout, subprocess.TimeoutExpired):
        raise BackupError("repository_probe_failed", "Repository probe timed out") from None
    if config["id"] != expected:
        raise BackupError("repository_identity_mismatch", "Repository identity does not match the expected identity")
    return config


def _decode_mountinfo_field(value: str) -> str:
    return _OCTAL_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), value)


def parse_mountinfo(text: str) -> list[MountInfoEntry]:
    entries: list[MountInfoEntry] = []
    for raw_line in text.splitlines():
        if not raw_line:
            continue
        fields = raw_line.split(" ")
        try:
            separator = fields.index("-", 6)
        except ValueError:
            raise BackupError("mountinfo_invalid", "Mount information could not be parsed") from None
        if separator < 6 or len(fields) < separator + 4:
            raise BackupError("mountinfo_invalid", "Mount information could not be parsed")
        before = fields[:separator]
        after = fields[separator + 1 :]
        try:
            mount_id = int(before[0])
        except ValueError:
            raise BackupError("mountinfo_invalid", "Mount information could not be parsed") from None
        if mount_id < 0:
            raise BackupError("mountinfo_invalid", "Mount information could not be parsed")
        entries.append(
            MountInfoEntry(
                mount_id=mount_id,
                mount_root=_decode_mountinfo_field(before[3]),
                mount_point=_decode_mountinfo_field(before[4]),
                vfs_options=tuple(before[5].split(",")),
                optional_fields=tuple(before[6:]),
                fstype=after[0],
                mount_source=_decode_mountinfo_field(after[1]),
                super_options=tuple(after[2].split(",")),
            )
        )
    return entries


def _selection_failure(index: int, reason: str) -> BackupError:
    return BackupError("invalid_selection", f"Selection entry #{index} {reason}")


def _validate_directory_symlink(link_path: Path, entry_root: Path, mountpoint: Path, index: int) -> None:
    try:
        target = os.readlink(link_path)
    except OSError:
        raise _selection_failure(index, "contains an unreadable symlink") from None
    if os.path.isabs(target):
        raise _selection_failure(index, "contains an absolute symlink")
    parent_real = os.path.realpath(os.path.dirname(link_path))
    normalized = os.path.normpath(os.path.join(parent_real, target))
    normalized_path = Path(normalized)
    resolved_target = Path(os.path.realpath(normalized))
    try:
        for candidate in (normalized_path, resolved_target):
            if candidate != entry_root and not candidate.is_relative_to(entry_root):
                raise _selection_failure(index, "contains a symlink escaping the selected path")
            if candidate != mountpoint and not candidate.is_relative_to(mountpoint):
                raise _selection_failure(index, "contains a symlink escaping the source mountpoint")
    except ValueError:
        raise _selection_failure(index, "contains a symlink escaping the selected path") from None


def _validate_directory_tree(
    entry_root: Path,
    entry_root_real: Path,
    mountpoint: Path,
    mountpoint_dev: int,
    index: int,
) -> None:
    def walk_error(_error: OSError) -> None:
        raise _selection_failure(index, "is unreadable")

    try:
        for dirpath, dirnames, filenames in os.walk(entry_root, topdown=True, followlinks=False, onerror=walk_error):
            base = Path(dirpath)
            for name in [*dirnames, *filenames]:
                child = base / name
                try:
                    child_stat = os.lstat(child)
                except OSError:
                    raise _selection_failure(index, "contains an unreadable entry") from None
                if child_stat.st_dev != mountpoint_dev:
                    raise _selection_failure(index, "contains an unexpected nested mountpoint")
                if stat.S_ISLNK(child_stat.st_mode):
                    _validate_directory_symlink(child, entry_root_real, mountpoint, index)
                    continue
                if not (stat.S_ISDIR(child_stat.st_mode) or stat.S_ISREG(child_stat.st_mode)):
                    raise _selection_failure(index, "contains an unsupported file type")
    except BackupError:
        raise
    except OSError:
        raise _selection_failure(index, "is unreadable") from None


def _load_and_validate_selection_details(
    selection_file: str | Path,
    mountpoint: str | Path,
    mountpoint_dev: int,
    *,
    expected_scope: str | None = None,
) -> tuple[str, tuple[str, ...], tuple[tuple[str, int, int, int], ...]]:
    selection_path = Path(selection_file)
    mountpoint_path = Path(mountpoint)
    raw_text = _read_regular_file_text(
        selection_path,
        "selection_file",
        code="invalid_selection",
        mode_mask=0o027,
        max_bytes=4 * 1024 * 1024,
    )
    try:
        data = json.loads(raw_text)
    except (json.JSONDecodeError, ValueError):
        raise BackupError("invalid_selection", "Selection allowlist is not valid JSON") from None
    if not isinstance(data, dict):
        raise BackupError("invalid_selection", "Selection allowlist must be a JSON object")
    version = data.get("version")
    if isinstance(version, bool) or version != 1:
        raise BackupError("invalid_selection", "Selection allowlist schema version is invalid")
    scope = data.get("scope")
    if scope is not None:
        if not isinstance(scope, str) or scope not in ("pilot", "complete"):
            raise BackupError("invalid_selection", "Selection allowlist scope must be pilot or complete")
        if expected_scope is not None and scope != expected_scope:
            raise BackupError("invalid_selection", "Selection allowlist scope does not match the requested backup mode")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        raise BackupError("invalid_selection", "Selection allowlist must contain a non-empty entries list")

    validated: list[tuple[str, int]] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, str) or not entry or not entry.strip() or entry != entry.strip():
            raise _selection_failure(index, "is empty or invalid")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in entry):
            raise _selection_failure(index, "contains a control character")
        if entry in {".", "./", "/", ".."}:
            raise _selection_failure(index, "is not a valid relative path")
        if entry.startswith("/") or entry.endswith("/") or "//" in entry:
            raise _selection_failure(index, "must be a normalized relative path")
        if any(character in entry for character in "*?[]"):
            raise _selection_failure(index, "must not contain glob characters")
        parts = entry.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise _selection_failure(index, "must not contain dot or empty path components")
        if entry in seen:
            raise _selection_failure(index, "duplicates an earlier selected path")
        seen.add(entry)
        validated.append((entry, index))

    for entry, index in validated:
        parts = entry.split("/")
        for depth in range(1, len(parts)):
            if "/".join(parts[:depth]) in seen:
                raise _selection_failure(index, "overlaps another selected path")

    sorted_entries = sorted(validated, key=lambda item: item[0])
    canonical_entries = [entry for entry, _index in sorted_entries]
    selection_sha256 = hashlib.sha256(json.dumps(canonical_entries, separators=(",", ":"), ensure_ascii=True).encode("utf-8")).hexdigest()

    mountpoint_real = Path(os.path.realpath(mountpoint_path))
    resolved_paths: list[str] = []
    identities: dict[str, tuple[str, int, int, int]] = {}
    for entry, index in sorted_entries:
        current = mountpoint_path
        final_stat: os.stat_result | None = None
        for component in entry.split("/"):
            current = current / component
            try:
                current_stat = os.lstat(current)
            except OSError:
                raise _selection_failure(index, "is missing or unreadable") from None
            if stat.S_ISLNK(current_stat.st_mode):
                raise _selection_failure(index, "contains a symlink component")
            if current_stat.st_dev != mountpoint_dev:
                raise _selection_failure(index, "crosses a mount boundary")
            identities[str(current)] = (
                str(current),
                current_stat.st_dev,
                current_stat.st_ino,
                stat.S_IFMT(current_stat.st_mode),
            )
            final_stat = current_stat
        if final_stat is None:
            raise _selection_failure(index, "is missing or unreadable")
        if not (stat.S_ISREG(final_stat.st_mode) or stat.S_ISDIR(final_stat.st_mode)):
            raise _selection_failure(index, "must be a regular file or directory")
        resolved = Path(os.path.realpath(current))
        if resolved != current:
            raise _selection_failure(index, "resolved outside the canonical selected path")
        if resolved == mountpoint_real or not resolved.is_relative_to(mountpoint_real):
            raise _selection_failure(index, "escapes the source mountpoint")
        if not os.access(current, os.R_OK):
            raise _selection_failure(index, "is not readable")
        if stat.S_ISREG(final_stat.st_mode):
            try:
                descriptor = os.open(current, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                raise _selection_failure(index, "is not readable") from None
            os.close(descriptor)
        else:
            try:
                with os.scandir(current) as iterator:
                    next(iterator, None)
            except OSError:
                raise _selection_failure(index, "is not readable") from None
            _validate_directory_tree(current, resolved, mountpoint_real, mountpoint_dev, index)
        resolved_paths.append(str(current))

    entry_identities = tuple(identities[path] for path in sorted(identities))
    return selection_sha256, tuple(resolved_paths), entry_identities


def load_and_validate_selection(
    selection_file: str | Path,
    mountpoint: str | Path,
    mountpoint_dev: int,
    *,
    expected_scope: str | None = None,
) -> tuple[str, tuple[str, ...]]:
    selection_sha256, resolved_paths, _entry_identities = _load_and_validate_selection_details(
        selection_file,
        mountpoint,
        mountpoint_dev,
        expected_scope=expected_scope,
    )
    return selection_sha256, resolved_paths


def _verify_source_pool(
    policy: dict[str, Any],
    source: SourceSettings,
    *,
    stage: str,
    timeout: int,
) -> None:
    zpool_path = policy.get("zpool_path", "/usr/sbin/zpool")
    try:
        output = execute(
            [zpool_path, "list", "-H", "-p", "-o", "name,guid,health,cap,free", source.pool],
            timeout=timeout,
            env=clean_environment(policy),
        )
    except (CommandFailure, CommandTimeout, subprocess.TimeoutExpired):
        raise BackupError("source_identity_failed", "Could not verify source ZFS pool identity; refusing to continue") from None
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        raise BackupError("source_identity_failed", "Source ZFS pool identity output was invalid") from None
    lines = [line for line in text.splitlines() if line]
    if len(lines) != 1:
        raise BackupError("source_identity_failed", "Source ZFS pool identity output was invalid")
    fields = lines[0].split("\t")
    if len(fields) != 5:
        raise BackupError("source_identity_failed", "Source ZFS pool identity output was invalid")
    actual_name, actual_guid, health, capacity_raw, free_raw = fields
    if actual_name != source.pool or actual_guid != source.pool_guid:
        raise BackupError("source_identity_mismatch", "Source ZFS pool identity does not match the declared pool and GUID")
    if health != "ONLINE":
        raise BackupError("source_identity_mismatch", "Source ZFS pool is not ONLINE")
    if capacity_raw.endswith("%"):
        capacity_raw = capacity_raw[:-1]
    if re.fullmatch(r"[0-9]+", capacity_raw) is None or re.fullmatch(r"[0-9]+", free_raw) is None:
        raise BackupError("source_identity_failed", "Source ZFS pool capacity output was invalid")
    capacity = int(capacity_raw)
    free_bytes = int(free_raw)
    if not 0 <= capacity <= 100:
        raise BackupError("source_identity_failed", "Source ZFS pool capacity output was invalid")
    if capacity > source.max_pool_capacity_percent or (source.min_pool_free_bytes > 0 and free_bytes < source.min_pool_free_bytes):
        raise BackupError("pool_capacity_exceeded", "Source ZFS pool capacity or free-space safety threshold was exceeded")


def _read_snapshot_identity(
    policy: dict[str, Any],
    dataset: str,
    snapshot_name: str,
    *,
    timeout: int,
) -> tuple[str, int]:
    zfs_path = policy.get("zfs_path", "/usr/sbin/zfs")
    try:
        output = execute(
            [
                zfs_path,
                "get",
                "-H",
                "-p",
                "-o",
                "property,value",
                "type,guid,creation",
                f"{dataset}@{snapshot_name}",
            ],
            timeout=timeout,
            env=clean_environment(policy),
        )
    except (CommandFailure, CommandTimeout, subprocess.TimeoutExpired):
        raise BackupError("source_identity_failed", "Could not verify source snapshot identity; refusing to continue") from None
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        raise BackupError("source_identity_failed", "Source snapshot identity output was invalid") from None
    lines = [line for line in text.splitlines() if line]
    if len(lines) != 3:
        raise BackupError("source_identity_failed", "Source snapshot identity output was invalid")
    properties: dict[str, str] = {}
    for line in lines:
        parts = line.split("\t")
        if len(parts) != 2:
            raise BackupError("source_identity_failed", "Source snapshot identity output was invalid")
        key, value = parts
        if key not in ("type", "guid", "creation") or key in properties:
            raise BackupError("source_identity_failed", "Source snapshot identity output was invalid")
        properties[key] = value
    if set(properties) != {"type", "guid", "creation"}:
        raise BackupError("source_identity_failed", "Source snapshot identity output was invalid")
    if properties["type"] != "snapshot":
        raise BackupError("source_identity_mismatch", "Declared source is not a snapshot")
    if not _GUID.fullmatch(properties["guid"]):
        raise BackupError("source_identity_failed", "Source snapshot GUID output was invalid")
    creation_raw = properties["creation"]
    if re.fullmatch(r"[0-9]+", creation_raw) is None:
        raise BackupError("source_identity_failed", "Source snapshot creation output was invalid")
    creation = int(creation_raw)
    if creation <= 0:
        raise BackupError("source_identity_failed", "Source snapshot creation output was invalid")
    return properties["guid"], creation


def verify_source_identity(
    policy: dict[str, Any],
    *,
    mountinfo_path: str | Path | None = None,
    selection_file: str | Path | None = None,
    expected_scope: str | None = None,
    stage: str = "pre",
    pin_fd: int | None = None,
    resume_approval: ResumeApproval | None = None,
) -> SourceIdentitySnapshot:
    if stage not in ("pre", "post"):
        raise BackupError("invalid_policy", "Source verification stage must be pre or post")
    source = _validate_source(policy.get("source"))
    if resume_approval is not None and source.view_mode != "snapshot_view":
        raise BackupError(
            "invalid_resume_approval",
            "Same-snapshot resumption is only valid in snapshot_view mode",
        )
    pool, pool_guid, dataset, mountpoint = (
        source.pool,
        source.pool_guid,
        source.dataset,
        source.mountpoint,
    )
    timeout = int(policy.get("probe_timeout_seconds", 60))
    _verify_source_pool(policy, source, stage=stage, timeout=timeout)

    mountinfo_file = Path(mountinfo_path) if mountinfo_path is not None else Path(MOUNTINFO_PATH)
    try:
        mountinfo_text = mountinfo_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise BackupError("source_identity_failed", "Source mount information is unavailable") from None
    entries = parse_mountinfo(mountinfo_text)
    matching = [entry for entry in entries if entry.mount_point == mountpoint]
    if len(matching) != 1:
        raise BackupError("source_identity_mismatch", "Declared source mountpoint is not uniquely present in the mount table")
    selected_entry = matching[0]
    if selected_entry.fstype != "zfs":
        raise BackupError("source_identity_mismatch", "Declared source mountpoint does not match the expected ZFS dataset")
    if selected_entry.mount_root != "/":
        raise BackupError("source_identity_mismatch", "Declared source mountpoint is a bind-mounted subtree rather than a dataset root")
    nested_prefix = mountpoint.rstrip("/") + "/"
    for entry in entries:
        if entry is not selected_entry and entry.mount_point.startswith(nested_prefix):
            raise BackupError("source_identity_mismatch", "Unexpected nested mount exists beneath the source mountpoint")

    snapshot_name: str | None = None
    snapshot_guid: str | None = None
    snapshot_creation: int | None = None
    snapshot_age_seconds: int | None = None
    snapshot_retention_exceeded = False
    if source.view_mode == "snapshot_view":
        if "ro" not in selected_entry.vfs_options or "ro" not in selected_entry.super_options:
            raise BackupError("source_not_read_only", "Snapshot source view must be mounted read-only")
        prefix = dataset + "@"
        if not selected_entry.mount_source.startswith(prefix):
            raise BackupError(
                "source_identity_mismatch",
                "Snapshot source view must be mounted from a snapshot rather than the live dataset",
            )
        snapshot_name = selected_entry.mount_source[len(prefix) :]
        if (
            not snapshot_name
            or any(character.isspace() for character in snapshot_name)
            or "/" in snapshot_name
            or "@" in snapshot_name
            or re.fullmatch(source.snapshot_name_pattern, snapshot_name) is None
        ):
            raise BackupError("snapshot_name_invalid", "Source snapshot name is not permitted by the configured pattern")
        snapshot_guid, snapshot_creation = _read_snapshot_identity(
            policy,
            dataset,
            snapshot_name,
            timeout=timeout,
        )
        snapshot_age_seconds = int(time.time()) - snapshot_creation
        if snapshot_age_seconds < -60:
            raise BackupError("snapshot_clock_invalid", "Source snapshot creation time is implausibly in the future")
        if snapshot_age_seconds < 0:
            raise BackupError("snapshot_stale_or_future", "Source snapshot creation time is in the future")
        snapshot_retention_exceeded = snapshot_age_seconds > source.snapshot_max_retention_age_seconds
        if stage == "pre" and (
            snapshot_retention_exceeded or (snapshot_age_seconds > source.snapshot_max_start_age_seconds and resume_approval is None)
        ):
            raise BackupError("snapshot_stale", "Source snapshot exceeds the configured start-age or retention limit")
    else:
        if selected_entry.mount_source != dataset:
            raise BackupError("source_identity_mismatch", "Declared source mountpoint does not match the expected ZFS dataset")

    mountpoint_path = Path(mountpoint)
    current = Path("/")
    final_stat: os.stat_result | None = None
    parts = mountpoint_path.parts[1:]
    try:
        for part in parts:
            current = current / part
            current_stat = os.lstat(current)
            if stat.S_ISLNK(current_stat.st_mode):
                raise BackupError("source_identity_mismatch", "Source mountpoint path contains a symlink")
            if not stat.S_ISDIR(current_stat.st_mode):
                raise BackupError("source_identity_mismatch", "Source mountpoint path is not a directory")
            final_stat = current_stat
    except BackupError:
        raise
    except OSError:
        raise BackupError("source_identity_failed", "Source mountpoint is missing or unreadable") from None
    if final_stat is None or not stat.S_ISDIR(final_stat.st_mode) or stat.S_ISLNK(final_stat.st_mode):
        raise BackupError("source_identity_mismatch", "Source mountpoint is not a directory")
    if os.path.realpath(mountpoint_path) != mountpoint:
        raise BackupError("source_identity_mismatch", "Source mountpoint does not resolve to its canonical path")
    if pin_fd is not None:
        try:
            pinned_stat = os.fstat(pin_fd)
        except OSError:
            raise BackupError("source_identity_failed", "Pinned source mountpoint is unavailable") from None
        if not stat.S_ISDIR(pinned_stat.st_mode) or pinned_stat.st_dev != final_stat.st_dev or pinned_stat.st_ino != final_stat.st_ino:
            raise BackupError("source_identity_mismatch", "Source mountpoint changed while pinned")

    selected_selection_file = selection_file if selection_file is not None else policy["selection_file"]
    selection_sha256, resolved_paths, entry_identities = _load_and_validate_selection_details(
        Path(selected_selection_file),
        mountpoint_path,
        final_stat.st_dev,
        expected_scope=expected_scope,
    )
    if resume_approval is not None and (
        resume_approval.repository_id != policy.get("expected_repository_id")
        or resume_approval.snapshot_guid != snapshot_guid
        or resume_approval.selection_sha256 != selection_sha256
    ):
        raise BackupError(
            "resume_binding_mismatch",
            "Same-snapshot resumption bindings do not match the verified repository, snapshot, and selection identity",
        )
    return SourceIdentitySnapshot(
        pool=pool,
        pool_guid=pool_guid,
        dataset=dataset,
        mountpoint=mountpoint,
        mount_id=selected_entry.mount_id,
        mount_root=selected_entry.mount_root,
        mountpoint_ino=final_stat.st_ino,
        st_dev=final_stat.st_dev,
        selection_sha256=selection_sha256,
        resolved_paths=resolved_paths,
        entry_identities=entry_identities,
        view_mode=source.view_mode,
        snapshot_name=snapshot_name,
        snapshot_guid=snapshot_guid,
        snapshot_creation=snapshot_creation,
        snapshot_age_seconds=snapshot_age_seconds,
        snapshot_retention_exceeded=snapshot_retention_exceeded,
    )


def _ensure_state_layout(policy: dict[str, Any]) -> None:
    base = _state_base(policy)
    for directory in (base, _state_dir(policy), _receipts_dir(policy)):
        try:
            if directory.is_symlink():
                raise BackupError("state_unavailable", "Persistent state directory is unavailable")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory_stat = os.lstat(directory)
            if stat.S_ISLNK(directory_stat.st_mode) or not stat.S_ISDIR(directory_stat.st_mode):
                raise BackupError("state_unavailable", "Persistent state directory is unavailable")
        except BackupError:
            raise
        except OSError:
            raise BackupError("state_unavailable", "Persistent state directory is unavailable") from None


@contextlib.contextmanager
def _operation_lock_file(lock_file: Path, lock_wait_seconds: int):
    parent = lock_file.parent
    current = Path("/")
    try:
        root_stat = os.lstat(current)
    except OSError:
        raise BackupError("lock_failed", "Host-local operation lock directory is unavailable") from None
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        raise BackupError("lock_failed", "Host-local operation lock directory is unavailable")
    parent_stat: os.stat_result | None = root_stat if parent == current else None
    for part in parent.parts[1:]:
        current = current / part
        try:
            current_stat = os.lstat(current)
        except OSError:
            raise BackupError("lock_failed", "Host-local operation lock directory is unavailable") from None
        if stat.S_ISLNK(current_stat.st_mode) or not stat.S_ISDIR(current_stat.st_mode):
            raise BackupError("lock_failed", "Host-local operation lock directory is unavailable")
        if current == parent:
            parent_stat = current_stat
    if parent_stat is None:
        raise BackupError("lock_failed", "Host-local operation lock directory is unavailable")
    try:
        dir_fd = os.open(
            parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
    except OSError:
        raise BackupError("lock_failed", "Host-local operation lock directory is unavailable") from None
    try:
        dir_stat = os.fstat(dir_fd)
        if not stat.S_ISDIR(dir_stat.st_mode) or dir_stat.st_dev != parent_stat.st_dev or dir_stat.st_ino != parent_stat.st_ino:
            raise BackupError("lock_failed", "Host-local operation lock directory changed during validation")
        if dir_stat.st_mode & 0o022:
            raise BackupError("lock_failed", "Host-local operation lock directory permissions are unsafe")
        try:
            descriptor = os.open(
                lock_file.name,
                os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=dir_fd,
            )
        except OSError:
            raise BackupError("lock_failed", "Could not open the host-local operation lock") from None
    finally:
        with contextlib.suppress(OSError):
            os.close(dir_fd)
    try:
        lock_stat = os.fstat(descriptor)
        if not stat.S_ISREG(lock_stat.st_mode):
            raise BackupError("lock_failed", "Host-local operation lock is not a regular file")
        if lock_stat.st_nlink != 1:
            raise BackupError("lock_failed", "Host-local operation lock must not be hardlinked")
        deadline = time.monotonic() + int(lock_wait_seconds)
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BackupError("lock_timeout", "Timed out waiting for the host-local operation lock") from None
                time.sleep(min(LOCK_RETRY_SECONDS, remaining))
            except OSError:
                raise BackupError("lock_failed", "Could not acquire the host-local operation lock") from None
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(descriptor)


@contextlib.contextmanager
def operation_lock(policy: dict[str, Any]):
    lock_file, lock_wait_seconds = _validate_lock_settings(policy)
    with _operation_lock_file(lock_file, lock_wait_seconds):
        yield


@contextlib.contextmanager
def _operation_scope(policy: dict[str, Any], *, lock_held: bool):
    if lock_held:
        validate_policy(policy)
        yield
        return
    lock_file, lock_wait_seconds = _validate_lock_settings(policy)
    with _operation_lock_file(lock_file, lock_wait_seconds):
        validate_policy(policy)
        if Path(policy["lock_file"]) != lock_file:
            raise BackupError("lock_failed", "Host-local operation lock path changed during validation")
        yield


def atomic_write(path: Path, content: bytes | str, mode: int = 0o600) -> None:
    path = Path(path)
    data = content.encode("utf-8") if isinstance(content, str) else content
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise BackupError("write_failed", "Could not create persistent directory") from None
    try:
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    except OSError:
        raise BackupError("write_failed", "Could not create temporary persistent file") from None
    temporary_path = Path(temporary_name)
    try:
        try:
            os.fchmod(descriptor, mode)
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        os.replace(temporary_path, path)
        directory_fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        raise BackupError("write_failed", "Could not write persistent file") from None
    finally:
        with contextlib.suppress(OSError):
            temporary_path.unlink()


def atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> None:
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n", mode)


def load_recovery_state(policy: dict[str, Any]) -> dict[str, Any]:
    path = _recovery_state_path(policy)
    try:
        file_stat = os.lstat(path)
    except FileNotFoundError:
        return default_recovery_state()
    except OSError:
        raise BackupError("recovery_state_corrupt", "Persistent recovery state is unreadable") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise BackupError("recovery_state_corrupt", "Persistent recovery state is not a regular file")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise BackupError("recovery_state_corrupt", "Persistent recovery state is corrupt or unreadable") from None
    if not isinstance(data, dict):
        raise BackupError("recovery_state_corrupt", "Persistent recovery state must be a JSON object")
    merged = default_recovery_state()
    nested_sections = ("in_progress", "last_attempt", "operation_failed", "last_run_success", "last_duration")
    for key, value in data.items():
        if key in nested_sections:
            if not isinstance(value, dict):
                raise BackupError("recovery_state_corrupt", "Persistent recovery state is corrupt")
            section = dict(merged[key])
            section.update(value)
            merged[key] = section
        else:
            merged[key] = value
    for section_name in nested_sections:
        section = merged[section_name]
        if not isinstance(section, dict):
            raise BackupError("recovery_state_corrupt", "Persistent recovery state is corrupt")
        for operation in OPERATIONS:
            section.setdefault(operation, 0)
    return merged


def _metric_value(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    return 0


def _operation_metric(state: dict[str, Any], section: str, operation: str) -> int:
    values = state.get(section)
    if not isinstance(values, dict):
        return 0
    return _metric_value(values.get(operation, 0))


def render_metrics(state: dict[str, Any], generated_at: int | None = None) -> str:
    timestamp = int(time.time()) if generated_at is None else generated_at
    lines: list[str] = []

    def add_operation_metric(name: str, help_text: str, section: str) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        for operation in OPERATIONS:
            lines.append(f'{name}{{operation="{operation}"}} {_operation_metric(state, section, operation)}')

    def add_scalar_metric(name: str, help_text: str, value: Any) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name} {_metric_value(value)}")

    add_operation_metric(
        "offsite_backup_in_progress",
        "Whether an off-site backup operation is currently in progress.",
        "in_progress",
    )
    add_operation_metric(
        "offsite_backup_last_attempt_timestamp_seconds",
        "Last off-site backup operation attempt timestamp.",
        "last_attempt",
    )
    add_operation_metric(
        "offsite_backup_operation_failed",
        "Whether the last off-site backup operation failed.",
        "operation_failed",
    )
    add_operation_metric(
        "offsite_backup_last_run_success",
        "Whether the last off-site backup operation succeeded.",
        "last_run_success",
    )
    add_operation_metric(
        "offsite_backup_last_duration_seconds",
        "Last off-site backup operation duration.",
        "last_duration",
    )
    add_scalar_metric(
        "offsite_backup_last_complete_success_timestamp_seconds",
        "Last complete off-site backup success timestamp.",
        state.get("last_complete_success_timestamp", 0),
    )
    add_scalar_metric(
        "offsite_backup_last_pilot_success_timestamp_seconds",
        "Last pilot off-site backup success timestamp.",
        state.get("last_pilot_success_timestamp", 0),
    )
    add_scalar_metric(
        "offsite_backup_last_processed_bytes",
        "Last complete off-site backup processed bytes.",
        state.get("last_processed_bytes", 0),
    )
    add_scalar_metric(
        "offsite_backup_last_added_bytes",
        "Last complete off-site backup added bytes.",
        state.get("last_added_bytes", 0),
    )
    add_scalar_metric(
        "offsite_backup_last_integrity_check_success_timestamp_seconds",
        "Last off-site backup integrity check success timestamp.",
        state.get("last_integrity_check_success_timestamp", 0),
    )
    add_scalar_metric(
        "offsite_backup_last_restore_verify_success_timestamp_seconds",
        "Last complete restore verification success timestamp.",
        state.get("last_restore_verify_success_timestamp", 0),
    )
    add_scalar_metric(
        "offsite_backup_last_pilot_restore_verify_success_timestamp_seconds",
        "Last pilot restore verification success timestamp.",
        state.get("last_pilot_restore_verify_success_timestamp", 0),
    )
    add_scalar_metric(
        "offsite_backup_partial_backup_detected",
        "Whether a partial off-site backup was detected.",
        state.get("partial_backup_detected", 0),
    )
    add_scalar_metric(
        "offsite_backup_source_snapshot_age_seconds",
        "Age in seconds of the verified read-only source snapshot at backup completion.",
        state.get("source_snapshot_age_seconds", 0),
    )
    add_scalar_metric(
        "offsite_backup_source_snapshot_retention_exceeded",
        "Whether the verified source snapshot exceeded the retention age limit.",
        state.get("source_snapshot_retention_exceeded", 0),
    )
    add_scalar_metric(
        "offsite_backup_metrics_generated_timestamp_seconds",
        "Off-site backup metrics generation timestamp.",
        timestamp,
    )
    return "\n".join(lines) + "\n"


def publish_metrics(policy: dict[str, Any], state: dict[str, Any]) -> None:
    atomic_write(Path(policy["metrics_file"]), render_metrics(state), 0o644)


def _persist_state_and_metrics(policy: dict[str, Any], state: dict[str, Any]) -> None:
    atomic_write_json(_recovery_state_path(policy), state, 0o600)
    publish_metrics(policy, state)


def _persist_final_state(policy: dict[str, Any], state: dict[str, Any], primary_failure: BaseException | None) -> None:
    try:
        atomic_write_json(_recovery_state_path(policy), state, 0o600)
    except BaseException:
        if primary_failure is None:
            raise
    try:
        publish_metrics(policy, state)
    except BaseException:
        if primary_failure is None:
            raise


def _metadata_timeout(policy: dict[str, Any]) -> int:
    return int(policy["probe_timeout_seconds"])


def _parse_snapshot_list(output: bytes) -> list[dict[str, Any]]:
    try:
        data = json.loads(output.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise BackupError("invalid_snapshot_output", "Snapshot metadata output is invalid") from None
    if not isinstance(data, list):
        raise BackupError("invalid_snapshot_output", "Snapshot metadata output is invalid")
    for item in data:
        if not isinstance(item, dict):
            raise BackupError("invalid_snapshot_output", "Snapshot metadata output is invalid")
        snapshot_id = item.get("id")
        if not isinstance(snapshot_id, str) or not _HEX64.fullmatch(snapshot_id):
            raise BackupError("invalid_snapshot_output", "Snapshot metadata contains an invalid identifier")
        tags = item.get("tags")
        if tags is not None and (not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags)):
            raise BackupError("invalid_snapshot_output", "Snapshot metadata contains invalid tags")
        paths = item.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(path, str) and path for path in paths):
            raise BackupError("invalid_snapshot_output", "Snapshot metadata contains invalid paths")
    return data


def _snapshot_tags(snapshot: dict[str, Any]) -> list[str]:
    tags = snapshot.get("tags")
    if tags is None:
        return []
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise BackupError("invalid_snapshot_output", "Snapshot metadata contains invalid tags")
    return tags


def _snapshot_paths(snapshot: dict[str, Any]) -> list[str]:
    paths = snapshot.get("paths")
    if not isinstance(paths, list) or not paths or not all(isinstance(path, str) and path for path in paths):
        raise BackupError("invalid_snapshot_output", "Snapshot metadata contains invalid paths")
    return paths


def _require_exact_snapshot_paths(snapshot: dict[str, Any], expected_paths: tuple[str, ...], code: str, message: str) -> None:
    paths = _snapshot_paths(snapshot)
    if len(paths) != len(expected_paths) or set(paths) != set(expected_paths):
        raise BackupError(code, message)


def _query_snapshots(policy: dict[str, Any], *selector: str) -> list[dict[str, Any]]:
    output = run_restic(policy, "snapshots", "--json", *selector, timeout=_metadata_timeout(policy))
    return _parse_snapshot_list(output)


def _parse_backup_output(output: bytes) -> tuple[str, int, int]:
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        raise BackupError("invalid_backup_output", "Backup output was not valid UTF-8") from None
    summary: dict[str, Any] | None = None
    for line in text.splitlines():
        if line == "":
            continue
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            raise BackupError("invalid_backup_output", "Backup output was malformed JSON") from None
        if not isinstance(entry, dict):
            raise BackupError("invalid_backup_output", "Backup output line was not a JSON object")
        if entry.get("message_type") == "summary":
            summary = entry
    if summary is None:
        raise BackupError("missing_backup_summary", "Backup did not report a summary")
    candidate_id = summary.get("snapshot_id")
    if not isinstance(candidate_id, str) or not _HEX64.fullmatch(candidate_id):
        raise BackupError("invalid_backup_summary", "Backup summary did not contain a valid snapshot identifier")
    total_bytes = summary.get("total_bytes_processed")
    if isinstance(total_bytes, bool) or not isinstance(total_bytes, int) or total_bytes < 0:
        raise BackupError("invalid_backup_summary", "Backup summary did not contain valid processed byte count")
    added_bytes = summary.get("data_added_packed")
    if added_bytes is None:
        added_bytes = summary.get("data_added")
    if isinstance(added_bytes, bool) or not isinstance(added_bytes, int) or added_bytes < 0:
        raise BackupError("invalid_backup_summary", "Backup summary did not contain valid added byte count")
    return candidate_id, total_bytes, added_bytes


def _escape_restic_include_pattern(relative_path: str) -> str:
    escaped: list[str] = []
    for character in relative_path:
        if character in "\\*?[]":
            escaped.append("\\")
        escaped.append(character)
    return "/" + "".join(escaped)


def _write_ephemeral_paths(policy: dict[str, Any], paths: tuple[str, ...]) -> Path:
    contents = ("\n".join(paths) + "\n").encode("utf-8")
    candidates = [Path(policy["runtime_dir"]), _state_dir(policy)]
    for directory in candidates:
        try:
            if directory.is_symlink():
                continue
            if not directory.exists():
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not directory.is_dir():
                continue
            descriptor, temporary_name = tempfile.mkstemp(prefix="paths-", dir=directory)
        except OSError:
            continue
        temporary_path = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(contents)
                handle.flush()
                os.fsync(handle.fileno())
            return temporary_path
        except OSError:
            if descriptor >= 0:
                os.close(descriptor)
            with contextlib.suppress(OSError):
                temporary_path.unlink()
    raise BackupError("runtime_unavailable", "Could not create private ephemeral paths file")


def _write_ephemeral_include_file(policy: dict[str, Any], relative_paths: tuple[str, ...]) -> Path:
    contents = ("\n".join(_escape_restic_include_pattern(path) for path in relative_paths) + "\n").encode("utf-8")
    candidates = [Path(policy["runtime_dir"]), _state_dir(policy)]
    for directory in candidates:
        try:
            if directory.is_symlink():
                continue
            if not directory.exists():
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not directory.is_dir():
                continue
            descriptor, temporary_name = tempfile.mkstemp(prefix="include-", dir=directory)
        except OSError:
            continue
        temporary_path = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(contents)
                handle.flush()
                os.fsync(handle.fileno())
            return temporary_path
        except OSError:
            if descriptor >= 0:
                os.close(descriptor)
            with contextlib.suppress(OSError):
                temporary_path.unlink()
    raise BackupError("runtime_unavailable", "Could not create private ephemeral restore include file")


def _verify_candidate_snapshot(
    policy: dict[str, Any],
    candidate_id: str,
    mode: str,
    run_id: str,
    expected_paths: tuple[str, ...],
    selection_sha256: str,
    snapshot_guid: str | None = None,
) -> None:
    items = _query_snapshots(policy, candidate_id)
    matches = [item for item in items if item.get("id") == candidate_id]
    if len(matches) != 1:
        raise BackupError("candidate_snapshot_missing", "Candidate snapshot could not be verified")
    snapshot = matches[0]
    tags = _snapshot_tags(snapshot)
    required_tags = {
        "offsite-backup",
        f"mode:{mode}",
        "candidate",
        f"run:{run_id}",
        f"selection:{selection_sha256[:16]}",
    }
    if snapshot_guid is not None:
        required_tags.add(f"zfs-snap-guid:{snapshot_guid}")
    if not required_tags <= set(tags):
        raise BackupError("candidate_snapshot_invalid", "Candidate snapshot is missing required tags")
    _require_exact_snapshot_paths(
        snapshot,
        expected_paths,
        "candidate_snapshot_invalid",
        "Candidate snapshot paths do not match the validated selection",
    )


def _query_promoted_snapshot(
    policy: dict[str, Any],
    mode: str,
    run_id: str,
    expected_paths: tuple[str, ...],
    selection_sha256: str,
    snapshot_guid: str | None = None,
) -> str:
    items = _query_snapshots(policy, "--tag", f"state:{mode},run:{run_id}")
    if len(items) != 1:
        raise BackupError("promoted_snapshot_invalid", "Expected exactly one promoted snapshot")
    snapshot = items[0]
    tags = _snapshot_tags(snapshot)
    required_tags = {
        "offsite-backup",
        f"mode:{mode}",
        f"state:{mode}",
        f"run:{run_id}",
        f"selection:{selection_sha256[:16]}",
    }
    if snapshot_guid is not None:
        required_tags.add(f"zfs-snap-guid:{snapshot_guid}")
    if "candidate" in tags or not required_tags <= set(tags):
        raise BackupError("promoted_snapshot_invalid", "Promoted snapshot tags do not match the requested backup state")
    _require_exact_snapshot_paths(
        snapshot,
        expected_paths,
        "promoted_snapshot_invalid",
        "Promoted snapshot paths do not match the validated selection",
    )
    return str(snapshot["id"])


def _apply_backup_success(
    state: dict[str, Any],
    mode: str,
    snapshot_id: str,
    run_id: str,
    completed_at: int,
    receipt_file: str,
    total_bytes: int,
    added_bytes: int,
) -> None:
    record = {
        "snapshot_id": snapshot_id,
        "run_id": run_id,
        "timestamp": completed_at,
        "receipt_file": receipt_file,
    }
    if mode == "complete":
        state["last_complete_backup"] = record
        state["last_complete_success_timestamp"] = completed_at
        state["last_processed_bytes"] = total_bytes
        state["last_added_bytes"] = added_bytes
        state["partial_backup_detected"] = 0
    else:
        state["last_pilot_backup"] = record
        state["last_pilot_success_timestamp"] = completed_at


def _immutable_source_identity(snapshot: SourceIdentitySnapshot) -> tuple[Any, ...]:
    return (
        snapshot.pool,
        snapshot.pool_guid,
        snapshot.dataset,
        snapshot.mountpoint,
        snapshot.mount_id,
        snapshot.mount_root,
        snapshot.mountpoint_ino,
        snapshot.st_dev,
        snapshot.selection_sha256,
        snapshot.resolved_paths,
        snapshot.entry_identities,
        snapshot.view_mode,
        snapshot.snapshot_name,
        snapshot.snapshot_guid,
        snapshot.snapshot_creation,
    )


def backup(
    policy: dict[str, Any],
    mode: str,
    *,
    resume_snapshot_guid: str | None = None,
    resume_repository_id: str | None = None,
    resume_selection_sha256: str | None = None,
    _lock_held: bool = False,
) -> str:
    with _operation_scope(policy, lock_held=_lock_held):
        return _backup_locked(
            policy,
            mode,
            resume_snapshot_guid=resume_snapshot_guid,
            resume_repository_id=resume_repository_id,
            resume_selection_sha256=resume_selection_sha256,
        )


def _backup_locked(
    policy: dict[str, Any],
    mode: str,
    *,
    resume_snapshot_guid: str | None = None,
    resume_repository_id: str | None = None,
    resume_selection_sha256: str | None = None,
) -> str:
    if not isinstance(mode, str) or mode not in ("pilot", "complete"):
        raise BackupError("invalid_backup_mode", "Backup mode must be pilot or complete")
    resume_approval = _parse_resume_approval(
        resume_snapshot_guid,
        resume_repository_id,
        resume_selection_sha256,
    )
    source = _validate_source(policy.get("source"))
    if resume_approval is not None and source.view_mode != "snapshot_view":
        raise BackupError(
            "invalid_resume_approval",
            "Same-snapshot resumption is only valid in snapshot_view mode",
        )
    selection_policy_key = "pilot_selection_file" if mode == "pilot" else "selection_file"
    selection_file = Path(policy[selection_policy_key])
    _ensure_state_layout(policy)
    state = load_recovery_state(policy)
    started_at = int(time.time())
    run_id = uuid.uuid4().hex
    paths_file: Path | None = None
    pin_fd: int | None = None
    primary_failure: BaseException | None = None
    state["in_progress"]["backup"] = 1
    state["last_attempt"]["backup"] = started_at
    try:
        _persist_state_and_metrics(policy, state)
        repository_config = require_expected_repository(policy)
        repository_id = str(repository_config["id"])
        if resume_approval is not None and (
            resume_approval.repository_id != policy["expected_repository_id"] or resume_approval.repository_id != repository_id
        ):
            raise BackupError(
                "resume_binding_mismatch",
                "Same-snapshot resumption repository binding does not match the verified repository identity",
            )
        mountpoint = policy["source"]["mountpoint"]
        try:
            pin_fd = os.open(
                mountpoint,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            )
        except OSError:
            raise BackupError("source_identity_failed", "Could not pin the source mountpoint") from None
        pre_identity = verify_source_identity(
            policy,
            selection_file=selection_file,
            expected_scope=mode,
            stage="pre",
            pin_fd=pin_fd,
            resume_approval=resume_approval,
        )
        state["source_snapshot_age_seconds"] = int(pre_identity.snapshot_age_seconds or 0)
        state["source_snapshot_retention_exceeded"] = int(pre_identity.snapshot_retention_exceeded)
        paths_file = _write_ephemeral_paths(policy, pre_identity.resolved_paths)
        backup_tags = [
            "offsite-backup",
            f"mode:{mode}",
            "candidate",
            f"run:{run_id}",
            f"selection:{pre_identity.selection_sha256[:16]}",
        ]
        if pre_identity.snapshot_guid is not None:
            backup_tags.append(f"zfs-snap-guid:{pre_identity.snapshot_guid}")
        watchdog: Any = None
        watchdog_interval: int | None = None
        if source.capacity_check_interval_seconds > 0:

            def monitor_mid_backup() -> None:
                _verify_source_pool(policy, source, stage="monitor", timeout=_metadata_timeout(policy))
                if pre_identity.snapshot_creation is not None:
                    age = int(time.time()) - pre_identity.snapshot_creation
                    state["source_snapshot_age_seconds"] = max(0, age)
                    if age > source.snapshot_max_retention_age_seconds:
                        state["source_snapshot_retention_exceeded"] = 1
                        raise BackupError(
                            "snapshot_retention_exceeded",
                            "Source snapshot exceeded retention limit during backup; stopping gracefully without promotion",
                        )

            watchdog = monitor_mid_backup
            watchdog_interval = source.capacity_check_interval_seconds
        backup_kwargs: dict[str, Any] = {}
        if watchdog is not None:
            backup_kwargs = {"watchdog": watchdog, "watchdog_interval": watchdog_interval}
        try:
            output = run_restic(
                policy,
                "backup",
                "--json",
                "--one-file-system",
                "--host",
                policy["snapshot_host"],
                "--tag",
                ",".join(backup_tags),
                "--files-from-verbatim",
                str(paths_file),
                timeout=int(policy["backup_timeout_seconds"]),
                **backup_kwargs,
            )
        except CommandFailure as error:
            if error.returncode == 3:
                state["partial_backup_detected"] = 1
                raise BackupError("partial_backup", "Restic exited with status 3 (partial backup); failing closed") from None
            raise
        candidate_id, total_bytes, added_bytes = _parse_backup_output(output)
        post_identity = verify_source_identity(
            policy,
            selection_file=selection_file,
            expected_scope=mode,
            stage="post",
            pin_fd=pin_fd,
        )
        state["source_snapshot_age_seconds"] = int(post_identity.snapshot_age_seconds or 0)
        state["source_snapshot_retention_exceeded"] = int(post_identity.snapshot_retention_exceeded)
        if _immutable_source_identity(post_identity) != _immutable_source_identity(pre_identity):
            raise BackupError(
                "source_changed",
                "Source identity changed during backup; candidate snapshot was not promoted",
            )
        _verify_candidate_snapshot(
            policy,
            candidate_id,
            mode,
            run_id,
            pre_identity.resolved_paths,
            pre_identity.selection_sha256,
            pre_identity.snapshot_guid,
        )
        run_restic(
            policy,
            "tag",
            "--add",
            f"state:{mode}",
            "--remove",
            "candidate",
            candidate_id,
            timeout=_metadata_timeout(policy),
        )
        promoted_id = _query_promoted_snapshot(
            policy,
            mode,
            run_id,
            pre_identity.resolved_paths,
            pre_identity.selection_sha256,
            pre_identity.snapshot_guid,
        )
        completed_at = int(time.time())
        receipt_relative = f"state/receipts/{run_id}.json"
        receipt = {
            "schema_version": 1,
            "operation": "backup",
            "mode": mode,
            "selection_scope": mode,
            "run_id": run_id,
            "repository_id": repository_id,
            "snapshot_id": promoted_id,
            "started_at": started_at,
            "completed_at": completed_at,
            "duration_seconds": max(0, completed_at - started_at),
            "total_bytes_processed": total_bytes,
            "data_added_bytes": added_bytes,
            "selection_sha256": pre_identity.selection_sha256,
            "view_mode": pre_identity.view_mode,
            "snapshot_guid": pre_identity.snapshot_guid,
            "snapshot_creation": pre_identity.snapshot_creation,
            "resumed_snapshot_continuation": resume_approval is not None,
            "resumed_snapshot_guid": (resume_approval.snapshot_guid if resume_approval is not None else None),
            "source_identity": {
                "pool": pre_identity.pool,
                "pool_guid": pre_identity.pool_guid,
                "dataset": pre_identity.dataset,
                "mountpoint": pre_identity.mountpoint,
                "mount_id": pre_identity.mount_id,
                "view_mode": pre_identity.view_mode,
                "snapshot_name": pre_identity.snapshot_name,
                "snapshot_guid": pre_identity.snapshot_guid,
                "snapshot_creation": pre_identity.snapshot_creation,
            },
        }
        atomic_write_json(_receipts_dir(policy) / f"{run_id}.json", receipt, 0o600)
        _apply_backup_success(
            state,
            mode,
            promoted_id,
            run_id,
            completed_at,
            receipt_relative,
            total_bytes,
            added_bytes,
        )
        state["operation_failed"]["backup"] = 0
        state["last_run_success"]["backup"] = 1
        return promoted_id
    except BaseException as error:
        primary_failure = error
        state["operation_failed"]["backup"] = 1
        state["last_run_success"]["backup"] = 0
        raise
    finally:
        if paths_file is not None:
            with contextlib.suppress(OSError):
                paths_file.unlink()
        if pin_fd is not None:
            with contextlib.suppress(OSError):
                os.close(pin_fd)
        state["in_progress"]["backup"] = 0
        state["last_duration"]["backup"] = max(0, int(time.time()) - started_at)
        _persist_final_state(policy, state, primary_failure)


def check(policy: dict[str, Any], *, _lock_held: bool = False) -> None:
    with _operation_scope(policy, lock_held=_lock_held):
        return _check_locked(policy)


def _check_locked(policy: dict[str, Any]) -> None:
    _ensure_state_layout(policy)
    state = load_recovery_state(policy)
    started_at = int(time.time())
    primary_failure: BaseException | None = None
    state["in_progress"]["check"] = 1
    state["last_attempt"]["check"] = started_at
    try:
        _persist_state_and_metrics(policy, state)
        require_expected_repository(policy)
        subset = str(policy["check_read_data_subset"])
        check_arguments = ["check"]
        if subset:
            check_arguments.extend(["--read-data-subset", subset])
        run_restic(policy, *check_arguments, timeout=int(policy["check_timeout_seconds"]))
        completed_at = int(time.time())
        state["last_integrity_check_success_timestamp"] = completed_at
        state["last_integrity_check"] = {
            "timestamp": completed_at,
            "read_data_subset": subset,
            "repository_id": policy["expected_repository_id"],
        }
        state["operation_failed"]["check"] = 0
        state["last_run_success"]["check"] = 1
    except BaseException as error:
        primary_failure = error
        state["operation_failed"]["check"] = 1
        state["last_run_success"]["check"] = 0
        raise
    finally:
        state["in_progress"]["check"] = 0
        state["last_duration"]["check"] = max(0, int(time.time()) - started_at)
        _persist_final_state(policy, state, primary_failure)


def init_repository(
    policy: dict[str, Any],
    confirm_empty_target: bool,
    *,
    _lock_held: bool = False,
) -> dict[str, str]:
    with _operation_scope(policy, lock_held=_lock_held):
        return _init_repository_locked(policy, confirm_empty_target)


def _init_repository_locked(policy: dict[str, Any], confirm_empty_target: bool) -> dict[str, str]:
    if confirm_empty_target is not True:
        raise BackupError("confirmation_required", "Initialization requires --confirm-empty-target")
    _ensure_state_layout(policy)
    try:
        existing_config = probe_repository(policy, allow_retry=False)
    except CommandFailure as error:
        if error.returncode == 10:
            if policy.get("expected_repository_id"):
                raise BackupError(
                    "pinned_repository_missing",
                    "previously pinned repository is missing; refusing initialization",
                ) from None
            if os.path.lexists(_repository_identity_path(policy)):
                raise BackupError(
                    "existing_repository_identity_present",
                    "repository identity record exists; refusing initialization",
                ) from None
            recovery_state_path = _recovery_state_path(policy)
            if os.path.lexists(recovery_state_path):
                try:
                    existing_state = load_recovery_state(policy)
                except BackupError:
                    raise BackupError(
                        "existing_recovery_state_present",
                        "persistent recovery state is corrupt or unreadable; refusing initialization",
                    ) from None
                recovery_keys = (
                    "last_complete_backup",
                    "last_pilot_backup",
                    "last_integrity_check",
                    "last_restore_verification",
                    "last_pilot_restore_verification",
                )
                if any(existing_state.get(key) is not None for key in recovery_keys):
                    raise BackupError(
                        "existing_recovery_state_present",
                        "persistent recovery points exist; refusing initialization",
                    ) from None
            existing_config = None
        elif error.returncode == 12:
            raise BackupError("repository_password_rejected", "repository password rejected; refusing initialization") from None
        else:
            raise BackupError("repository_backend_error", "repository/backend error; refusing initialization") from None
    except (CommandTimeout, subprocess.TimeoutExpired):
        raise BackupError("repository_backend_error", "repository/backend error; refusing initialization") from None
    if existing_config is not None:
        expected = policy.get("expected_repository_id") or ""
        if expected and existing_config["id"] != expected:
            raise BackupError("repository_identity_mismatch", "Repository identity does not match the expected identity")
        return {"result": "ALREADY_INITIALIZED", "repository_id": str(existing_config["id"])}

    remote, repository_path = _repository_parts(policy)
    lsf_argv = [
        policy["rclone_path"],
        "lsf",
        "--max-depth",
        "1",
        "--config",
        str(policy["rclone_config_file"]),
        "--timeout",
        str(policy["rclone_timeout"]),
        "--contimeout",
        str(policy["rclone_contimeout"]),
        f"{remote}:{repository_path}",
    ]
    try:
        listing = execute(lsf_argv, timeout=int(policy["probe_timeout_seconds"]), env=clean_environment(policy))
    except (CommandFailure, CommandTimeout, subprocess.TimeoutExpired):
        raise BackupError(
            "target_not_verified_empty",
            "could not positively confirm empty target directory; refusing initialization",
        ) from None
    if listing:
        raise BackupError("target_not_empty", "target directory is not empty; refusing initialization")

    init_timeout = min(
        int(policy["backup_timeout_seconds"]),
        max(int(policy["probe_timeout_seconds"]), 120),
    )
    try:
        run_restic(policy, "init", timeout=init_timeout)
    except CommandFailure as error:
        raise BackupError("repository_init_failed", f"Repository initialization failed with status {error.returncode}") from None
    except (CommandTimeout, subprocess.TimeoutExpired):
        raise BackupError("repository_init_failed", "Repository initialization timed out") from None
    try:
        initialized_config = probe_repository(policy, allow_retry=False)
    except (CommandFailure, CommandTimeout, subprocess.TimeoutExpired):
        raise BackupError("repository_init_unverified", "Repository initialization could not be verified") from None
    repository_id = str(initialized_config["id"])
    atomic_write_json(
        _repository_identity_path(policy),
        {
            "schema_version": 1,
            "repository_id": repository_id,
            "initialized_at": int(time.time()),
        },
        0o600,
    )
    return {"result": "INITIALIZED", "repository_id": repository_id}


def _require_snapshot_id(value: Any) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise BackupError("invalid_snapshot_id", "Snapshot identifier must be 64 lowercase hexadecimal characters")
    return value


def _protected_restore_roots(policy: dict[str, Any]) -> list[str]:
    source = policy.get("source")
    source_mountpoint = source.get("mountpoint") if isinstance(source, dict) else None
    if not isinstance(source_mountpoint, str):
        raise BackupError("invalid_policy", "source mountpoint declaration is invalid")
    roots = [source_mountpoint]
    source_live_mountpoint = source.get("live_mountpoint") if isinstance(source, dict) else None
    if isinstance(source_live_mountpoint, str) and source_live_mountpoint:
        roots.append(source_live_mountpoint)
    for key in (
        "repository_file",
        "password_file",
        "selection_file",
        "pilot_selection_file",
        "rclone_config_file",
        "metrics_file",
        "lock_file",
    ):
        value = policy.get(key)
        if isinstance(value, str):
            roots.append(value)
            roots.append(str(Path(value).parent))
    for key in ("state_dir", "cache_dir", "runtime_dir"):
        value = policy.get(key)
        if isinstance(value, str):
            roots.append(value)
    unique_roots: list[str] = []
    for root in roots:
        if root not in unique_roots:
            unique_roots.append(root)
    return unique_roots


def _validate_restore_target(policy: dict[str, Any], target: Any) -> str:
    if isinstance(target, Path):
        target = str(target)
    target_value = _canonical_path(target, "restore target", code="invalid_restore_target")
    for protected_root in _protected_restore_roots(policy):
        if _paths_overlap(target_value, protected_root):
            raise BackupError(
                "invalid_restore_target",
                "Restore target must not overlap protected off-site backup paths or the source mountpoint",
            )
    target_path = Path(target_value)
    if target_path.parent == Path("/"):
        raise BackupError(
            "restore_parent_not_private",
            "Restore target must be beneath a private 0700 parent directory",
        )
    try:
        parent_stat = os.lstat(target_path.parent)
    except OSError:
        raise BackupError("restore_parent_not_private", "Restore target parent is unavailable") from None
    if (
        stat.S_ISLNK(parent_stat.st_mode)
        or not stat.S_ISDIR(parent_stat.st_mode)
        or parent_stat.st_uid != os.geteuid()
        or stat.S_IMODE(parent_stat.st_mode) & 0o077 != 0
    ):
        raise BackupError(
            "restore_parent_not_private",
            "Restore target parent must be a private 0700 directory owned by the current effective user",
        )
    current = Path("/")
    final_stat: os.stat_result | None = None
    parts = target_path.parts[1:]
    try:
        for part in parts:
            current = current / part
            current_stat = os.lstat(current)
            if stat.S_ISLNK(current_stat.st_mode):
                raise BackupError("invalid_restore_target", "Restore target must not contain symlinks")
            if not stat.S_ISDIR(current_stat.st_mode):
                raise BackupError("invalid_restore_target", "Restore target must be an existing directory")
            if current_stat.st_mode & 0o002 and not current_stat.st_mode & stat.S_ISVTX:
                raise BackupError("invalid_restore_target", "Restore target ancestor must not be world-writable without a sticky bit")
            final_stat = current_stat
    except BackupError:
        raise
    except OSError:
        raise BackupError("invalid_restore_target", "Restore target must be an existing directory") from None
    if final_stat is None or not stat.S_ISDIR(final_stat.st_mode) or stat.S_ISLNK(final_stat.st_mode):
        raise BackupError("invalid_restore_target", "Restore target must be an existing directory")
    if final_stat.st_uid != os.geteuid():
        raise BackupError("invalid_restore_target", "Restore target must be owned by the current effective user")
    if stat.S_IMODE(final_stat.st_mode) & 0o077 != 0:
        raise BackupError("invalid_restore_target", "Restore target must be strictly private to the current effective user")
    if os.path.realpath(target_path) != target_value:
        raise BackupError("invalid_restore_target", "Restore target must be a canonical directory")
    try:
        with os.scandir(target_path) as iterator:
            if next(iterator, None) is not None:
                raise BackupError("restore_target_not_empty", "Restore target must be empty")
    except BackupError:
        raise
    except OSError:
        raise BackupError("invalid_restore_target", "Restore target is unreadable") from None
    return target_value


def _require_promoted_snapshot(policy: dict[str, Any], snapshot_id: str) -> tuple[str, dict[str, Any]]:
    validated_snapshot = _require_snapshot_id(snapshot_id)
    items = _query_snapshots(policy, validated_snapshot)
    matches = [item for item in items if item.get("id") == validated_snapshot]
    if len(matches) != 1:
        raise BackupError("snapshot_not_found", "Requested snapshot was not uniquely found")
    snapshot = matches[0]
    tags = _snapshot_tags(snapshot)
    if "candidate" in tags:
        raise BackupError("snapshot_not_promoted", "Candidate snapshots cannot be used for restore operations")
    if "offsite-backup" not in tags:
        raise BackupError("snapshot_not_promoted", "Requested snapshot is not an off-site backup snapshot")
    promoted_states = [tag for tag in tags if tag in ("state:complete", "state:pilot")]
    if len(promoted_states) != 1:
        raise BackupError("snapshot_not_promoted", "Requested snapshot does not have exactly one promoted state")
    snapshot_state = promoted_states[0].split(":", 1)[1]
    if f"mode:{snapshot_state}" not in tags:
        raise BackupError("snapshot_not_promoted", "Requested snapshot mode tag does not match its promoted state")
    return snapshot_state, snapshot


def restore(
    policy: dict[str, Any],
    snapshot_id: str,
    target: str | Path,
    *,
    _lock_held: bool = False,
) -> None:
    with _operation_scope(policy, lock_held=_lock_held):
        return _restore_locked(policy, snapshot_id, target)


def _restore_locked(policy: dict[str, Any], snapshot_id: str, target: str | Path) -> None:
    validated_snapshot = _require_snapshot_id(snapshot_id)
    target_value = _validate_restore_target(policy, target)
    require_expected_repository(policy)
    _ensure_state_layout(policy)
    _require_promoted_snapshot(policy, validated_snapshot)
    source_mountpoint = policy["source"]["mountpoint"]
    run_restic(
        policy,
        "restore",
        f"{validated_snapshot}:{source_mountpoint}",
        "--target",
        target_value,
        "--verify",
        "--exclude-xattr",
        "security.selinux",
        timeout=int(policy["restore_timeout_seconds"]),
    )


def load_expected_manifest(value: Any) -> dict[str, str] | None:
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        data: Any = value
    elif isinstance(value, (str, Path)):
        raw_path = str(value)
        if not _CANONICAL_PATH.fullmatch(raw_path) or any(part in {".", ".."} for part in raw_path.split("/")):
            raise BackupError("invalid_expected_manifest", "Expected manifest must be a canonical file path")
        text = _read_regular_file_text(
            Path(raw_path),
            "expected_manifest",
            code="invalid_expected_manifest",
            mode_mask=0o027,
        )
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            raise BackupError("invalid_expected_manifest", "Expected manifest is not valid JSON") from None
    else:
        raise BackupError("invalid_expected_manifest", "Expected manifest must be JSON")
    if not isinstance(data, dict):
        raise BackupError("invalid_expected_manifest", "Expected manifest must be a JSON object")
    normalized: dict[str, str] = {}
    for relative_path, digest in data.items():
        if not isinstance(relative_path, str) or not relative_path:
            raise BackupError("invalid_expected_manifest", "Expected manifest contains an invalid relative path")
        if relative_path != relative_path.strip():
            raise BackupError(
                "invalid_expected_manifest",
                "Expected manifest path must not have leading or trailing whitespace",
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in relative_path):
            raise BackupError("invalid_expected_manifest", "Expected manifest contains an invalid relative path")
        if (
            relative_path.startswith("/")
            or relative_path.endswith("/")
            or "//" in relative_path
            or any(part in {"", ".", ".."} for part in relative_path.split("/"))
        ):
            raise BackupError("invalid_expected_manifest", "Expected manifest contains an invalid relative path")
        if not isinstance(digest, str) or not _MANIFEST_DIGEST.fullmatch(digest):
            raise BackupError("invalid_expected_manifest", "Expected manifest contains an invalid SHA-256 digest")
        normalized[relative_path] = digest.lower()
    return normalized


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        raise BackupError("restore_verification_failed", "Could not read a restored file") from None
    return digest.hexdigest()


def _inspect_restored_tree(target: Path, expected_manifest: dict[str, str] | None) -> tuple[int, int]:
    seen: set[str] = set()
    file_count = 0
    byte_count = 0

    def walk_error(_error: OSError) -> None:
        raise BackupError("restore_verification_failed", "Could not inspect restored files")

    try:
        for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False, onerror=walk_error):
            base = Path(dirpath)
            for name in [*dirnames, *filenames]:
                child = base / name
                try:
                    child_stat = os.lstat(child)
                except OSError:
                    raise BackupError("restore_verification_failed", "Could not inspect restored files") from None
                if stat.S_ISLNK(child_stat.st_mode):
                    if expected_manifest is not None:
                        raise BackupError("restore_verification_failed", "Restore verification found unexpected files")
                    continue
                if stat.S_ISDIR(child_stat.st_mode):
                    continue
                if stat.S_ISREG(child_stat.st_mode):
                    relative = child.relative_to(target).as_posix()
                    file_count += 1
                    byte_count += child_stat.st_size
                    if expected_manifest is not None:
                        expected_digest = expected_manifest.get(relative)
                        if expected_digest is None:
                            raise BackupError("restore_verification_failed", "Restore verification found unexpected files")
                        if _sha256_file(child) != expected_digest:
                            raise BackupError(
                                "restore_verification_failed",
                                "Restored file content did not match the expected manifest",
                            )
                        seen.add(relative)
                elif expected_manifest is not None:
                    raise BackupError("restore_verification_failed", "Restore verification found unexpected entries")
    except BackupError:
        raise
    except OSError:
        raise BackupError("restore_verification_failed", "Could not inspect restored files") from None
    if expected_manifest is not None and seen != set(expected_manifest):
        raise BackupError("restore_verification_failed", "Restore verification did not find every expected file")
    return file_count, byte_count


def restore_verify(
    policy: dict[str, Any],
    snapshot_id: str,
    target: str | Path,
    expected_manifest: Any = None,
    *,
    representative: bool = False,
    _lock_held: bool = False,
) -> dict[str, Any]:
    with _operation_scope(policy, lock_held=_lock_held):
        return _restore_verify_locked(
            policy,
            snapshot_id,
            target,
            expected_manifest,
            representative=representative,
        )


def _restore_verify_locked(
    policy: dict[str, Any],
    snapshot_id: str,
    target: str | Path,
    expected_manifest: Any = None,
    *,
    representative: bool = False,
) -> dict[str, Any]:
    if not isinstance(representative, bool):
        raise BackupError("invalid_argument", "Representative restore verification must be a boolean")
    _ensure_state_layout(policy)
    state = load_recovery_state(policy)
    started_at = int(time.time())
    run_id = uuid.uuid4().hex
    primary_failure: BaseException | None = None
    include_file: Path | None = None
    state["in_progress"]["restore_verify"] = 1
    state["last_attempt"]["restore_verify"] = started_at
    try:
        _persist_state_and_metrics(policy, state)
        validated_snapshot = _require_snapshot_id(snapshot_id)
        target_value = _validate_restore_target(policy, target)
        manifest = load_expected_manifest(expected_manifest)
        if not manifest:
            raise BackupError(
                "manifest_required",
                "Restore verification requires a non-empty expected manifest",
            )
        require_expected_repository(policy)
        repository_id = policy["expected_repository_id"]
        snapshot_state, _snapshot = _require_promoted_snapshot(policy, validated_snapshot)
        source_mountpoint = policy["source"]["mountpoint"]
        restore_arguments = [
            "restore",
            f"{validated_snapshot}:{source_mountpoint}",
            "--target",
            target_value,
            "--verify",
            "--exclude-xattr",
            "security.selinux",
            "--no-cache",
        ]
        if representative:
            include_file = _write_ephemeral_include_file(policy, tuple(sorted(manifest)))
            restore_arguments.extend(["--include-file", str(include_file)])
        run_restic(
            policy,
            *restore_arguments,
            timeout=int(policy["restore_timeout_seconds"]),
        )
        file_count, byte_count = _inspect_restored_tree(Path(target_value), manifest)
        completed_at = int(time.time())
        receipt_relative = f"state/receipts/restore-{run_id}.json"
        receipt = {
            "schema_version": 1,
            "operation": "restore_verify",
            "run_id": run_id,
            "repository_id": repository_id,
            "snapshot_id": validated_snapshot,
            "snapshot_state": snapshot_state,
            "verification_scope": "local_host_restore_verify",
            "fresh_cache_used": True,
            "representative_subset": representative,
            "started_at": started_at,
            "completed_at": completed_at,
            "duration_seconds": max(0, completed_at - started_at),
            "verified_file_count": file_count,
            "verified_bytes": byte_count,
            "manifest_verified": True,
            "receipt_file": receipt_relative,
        }
        atomic_write_json(_receipts_dir(policy) / f"restore-{run_id}.json", receipt, 0o600)
        record = {
            "snapshot_id": validated_snapshot,
            "run_id": run_id,
            "timestamp": completed_at,
            "receipt_file": receipt_relative,
            "snapshot_state": snapshot_state,
            "verified_file_count": file_count,
            "verified_bytes": byte_count,
        }
        if snapshot_state == "complete":
            state["last_restore_verify_success_timestamp"] = completed_at
            state["last_restore_verification"] = record
        else:
            state["last_pilot_restore_verify_success_timestamp"] = completed_at
            state["last_pilot_restore_verification"] = record
        state["operation_failed"]["restore_verify"] = 0
        state["last_run_success"]["restore_verify"] = 1
        return receipt
    except BaseException as error:
        primary_failure = error
        state["operation_failed"]["restore_verify"] = 1
        state["last_run_success"]["restore_verify"] = 0
        raise
    finally:
        if include_file is not None:
            with contextlib.suppress(OSError):
                include_file.unlink()
        state["in_progress"]["restore_verify"] = 0
        state["last_duration"]["restore_verify"] = max(0, int(time.time()) - started_at)
        _persist_final_state(policy, state, primary_failure)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    subparsers = parser.add_subparsers(dest="operation", required=True)

    init_parser = subparsers.add_parser("init")
    init_parser.add_argument("--confirm-empty-target", action="store_true")

    backup_parser = subparsers.add_parser("backup")
    backup_parser.add_argument("--mode", choices=("pilot", "complete"), required=True)
    backup_parser.add_argument("--resume-snapshot-guid", default=None)
    backup_parser.add_argument("--resume-repository-id", default=None)
    backup_parser.add_argument("--resume-selection-sha256", default=None)

    subparsers.add_parser("check")

    restore_parser = subparsers.add_parser("restore")
    restore_parser.add_argument("--snapshot-id", required=True)
    restore_parser.add_argument("--target", required=True)

    restore_verify_parser = subparsers.add_parser("restore-verify")
    restore_verify_parser.add_argument("--snapshot-id", required=True)
    restore_verify_parser.add_argument("--target", required=True)
    restore_verify_parser.add_argument("--expected-manifest", required=True)
    restore_verify_parser.add_argument("--representative", action="store_true")

    return parser


def _handle_termination_signal(_signum: int, _frame: Any) -> None:
    raise TerminationRequested()


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    previous_handler: Any = None
    try:
        previous_handler = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle_termination_signal)
    except (ValueError, OSError):
        previous_handler = None
    try:
        lock_file, lock_wait_seconds = _read_lock_bootstrap(Path(args.config))
        with _operation_lock_file(lock_file, lock_wait_seconds):
            policy = load_policy(Path(args.config))
            if Path(policy["lock_file"]) != lock_file:
                raise BackupError("lock_failed", "Host-local operation lock path changed during validation")
            if args.operation == "init":
                result = init_repository(policy, args.confirm_empty_target, _lock_held=True)
                print(f"OFFSITE_BACKUP_RESULT={result['result']} REPOSITORY_ID={result['repository_id']}")
            elif args.operation == "backup":
                backup(
                    policy,
                    args.mode,
                    resume_snapshot_guid=args.resume_snapshot_guid,
                    resume_repository_id=args.resume_repository_id,
                    resume_selection_sha256=args.resume_selection_sha256,
                    _lock_held=True,
                )
            elif args.operation == "check":
                check(policy, _lock_held=True)
            elif args.operation == "restore":
                restore(policy, args.snapshot_id, args.target, _lock_held=True)
            elif args.operation == "restore-verify":
                restore_verify(
                    policy,
                    args.snapshot_id,
                    args.target,
                    args.expected_manifest,
                    representative=args.representative,
                    _lock_held=True,
                )
            else:
                raise BackupError("invalid_operation", "Unsupported off-site backup operation")
    except TerminationRequested:
        logging.error("Operation terminated by signal")
        return 1
    except (BackupError, CommandFailure, CommandTimeout) as error:
        logging.error("%s", error)
        return 1
    except (subprocess.TimeoutExpired, ValueError, KeyError, OSError) as error:
        logging.error("Operation failed (%s)", type(error).__name__)
        return 1
    except Exception as error:  # noqa: BLE001
        logging.error("Operation failed (%s)", type(error).__name__)
        return 1
    finally:
        if previous_handler is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    sys.exit(main())
