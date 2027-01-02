#!/usr/bin/python3
"""Encrypted off-site Restic backup controller with strict source verification."""

import argparse
import contextlib
import dataclasses
import fcntl
import hashlib
import importlib.util
import json
import logging
import math
import os
import re
import secrets
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import Future
from pathlib import Path
from typing import Any

MOUNTINFO_PATH = Path("/proc/self/mountinfo")
SELF_PROC_ROOT = Path("/proc")
PEER_PROC_ROOT = Path("/proc")
MANAGED_CONFIG_PATH = Path("/etc/offsite-backup/current/policy.json")
MANAGED_ROOT_UID = 0
SELF_CGROUP_PATH = Path("/proc/self/cgroup")
SELF_STAT_PATH = Path("/proc/self/stat")
SELINUX_ENFORCE_PATH = Path("/sys/fs/selinux/enforce")
SELF_SELINUX_CONTEXT_PATH = Path("/proc/self/attr/current")
POLICY_GENERATION_ENV = "OFFSITE_BACKUP_POLICY_GENERATION"
SCHEMA_VERSION = 1
LOCK_RETRY_SECONDS = 0.25
GRACEFUL_STOP_TIMEOUT_SECONDS = 30
DESCENDANT_STOP_TIMEOUT_SECONDS = 5
MIN_STOP_TIMEOUT_SECONDS = 45
MAX_STOP_TIMEOUT_SECONDS = 300
OPERATIONS = ("backup", "check", "restore_verify")
LOCKED_OPERATION_NAMES = ("init", "backup", "check", "restore", "restore_verify")
FORBIDDEN_POOL_PREFIX = "phase1rocky"


def _load_security_module():
    module_path = Path(__file__).resolve().parent / "offsite_backup_security.py"
    spec = importlib.util.spec_from_file_location("offsite_backup_security", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("offsite backup security contract module is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules["offsite_backup_security"] = module
    spec.loader.exec_module(module)
    return module


security = _load_security_module()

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
_SOURCE_VIEW_MODES = ("snapshot_view",)
_SELINUX_DOMAIN = re.compile(r"[A-Za-z0-9_.-]+")
_SOURCE_REQUIRED_KEYS = (
    "pool",
    "pool_guid",
    "dataset",
    "mountpoint",
    "view_mode",
    "live_mountpoint",
    "staging_views",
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
    "probe_socket",
    "probe_uid",
    "worker_uid",
    "probe_listener_uid",
    "approval_dir",
    "selinux_worker_domain",
    "selinux_probe_domain",
    "selinux_listener_domain",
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
    "stop_timeout_seconds",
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


class _ShutdownState:
    def __init__(self) -> None:
        self.termination_requested = False
        self.interruption_raised = False
        self.signal_count = 0
        self.critical_depth = 0


_SHUTDOWN_STATE = _ShutdownState()


def _reset_shutdown_state() -> None:
    global _SHUTDOWN_STATE
    _SHUTDOWN_STATE = _ShutdownState()


@contextlib.contextmanager
def _shutdown_critical_section():
    state = _SHUTDOWN_STATE
    state.critical_depth += 1
    try:
        yield
    finally:
        state.critical_depth = max(0, state.critical_depth - 1)


def _raise_if_termination_requested() -> None:
    state = _SHUTDOWN_STATE
    if state.termination_requested and not state.interruption_raised and state.critical_depth == 0:
        state.interruption_raised = True
        raise TerminationRequested()


def _stop_headroom_seconds() -> float:
    return float(GRACEFUL_STOP_TIMEOUT_SECONDS + DESCENDANT_STOP_TIMEOUT_SECONDS)


@dataclasses.dataclass
class OperationBudget:
    operation: str
    timeout_seconds: float
    started_monotonic: float
    deadline_monotonic: float

    @classmethod
    def start(cls, operation: str, timeout_seconds: int | float) -> "OperationBudget":
        started = time.monotonic()
        return cls(
            operation=operation,
            timeout_seconds=float(timeout_seconds),
            started_monotonic=started,
            deadline_monotonic=started + float(timeout_seconds),
        )

    @property
    def child_deadline(self) -> float:
        return self.deadline_monotonic - _stop_headroom_seconds()

    def remaining(self) -> float:
        return self.deadline_monotonic - time.monotonic()

    def child_remaining(self) -> float:
        return self.child_deadline - time.monotonic()

    def require_remaining(self) -> None:
        if self.remaining() <= 0:
            raise BackupError("operation_timeout", "Operation exceeded its bounded monotonic deadline")

    def require_child_window(self) -> None:
        if self.child_remaining() <= 0:
            raise BackupError(
                "operation_timeout",
                "Operation deadline left insufficient time for graceful child shutdown",
            )

    def command_window(
        self,
        requested_timeout: int | float,
        *,
        additional_not_after: float | None = None,
    ) -> tuple[float, float]:
        boundary = self.child_deadline
        if additional_not_after is not None:
            boundary = min(boundary, additional_not_after)
        remaining = boundary - time.monotonic()
        if remaining <= 0:
            raise BackupError("operation_timeout", "Operation deadline left insufficient time for graceful child shutdown")
        return min(float(requested_timeout), remaining), boundary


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
    staging_snapshot_name: str
    staging_snapshot_guid: str
    staging_filesystem_id: str
    policy_generation: str
    approval_scope: str
    approval_expires_at: int = 0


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


def _active_operation_path(policy: dict[str, Any]) -> Path:
    return _state_dir(policy) / "active_operation.json"


def _pending_promotion_path(policy: dict[str, Any]) -> Path:
    return _state_dir(policy) / "pending_promotion.json"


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
    staging_views: dict[str, str]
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
    if not isinstance(view_mode, str) or view_mode != "snapshot_view":
        raise BackupError("invalid_policy", "source view_mode must be snapshot_view; live_dataset is rejected")
    live_mountpoint_raw = source["live_mountpoint"]
    if not isinstance(live_mountpoint_raw, str):
        raise BackupError("invalid_policy", "source live_mountpoint must be a string")
    live_mountpoint = _canonical_path(live_mountpoint_raw, "source live_mountpoint") if live_mountpoint_raw else ""
    if live_mountpoint and _paths_overlap(live_mountpoint, mountpoint):
        raise BackupError("invalid_policy", "source live_mountpoint must not overlap source mountpoint")
    raw_staging_views = source["staging_views"]
    if not isinstance(raw_staging_views, dict) or set(raw_staging_views) != {"pilot", "complete"}:
        raise BackupError("invalid_policy", "source staging_views must declare separate pilot and complete published views")
    staging_views: dict[str, str] = {}
    for scope_name in ("pilot", "complete"):
        staging_view = _canonical_path(raw_staging_views[scope_name], f"source staging_views {scope_name}")
        if _paths_overlap(staging_view, mountpoint):
            raise BackupError("invalid_policy", "source staging views must not overlap the logical source mountpoint")
        staged_target = str(Path(staging_view) / "selected")
        if _paths_overlap(staged_target, mountpoint):
            raise BackupError("invalid_policy", "source staging views must not overlap the logical source mountpoint")
        staging_views[scope_name] = staging_view
    if staging_views["pilot"] == staging_views["complete"]:
        raise BackupError("invalid_policy", "pilot and complete staging views must be distinct")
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
    capacity_check_interval = _source_int(source, "capacity_check_interval_seconds", 1, 86400)
    max_pool_capacity = _source_int(source, "max_pool_capacity_percent", 1, 95)
    min_pool_free = _source_int(source, "min_pool_free_bytes", 0, 2**63 - 1)
    return SourceSettings(
        pool=pool,
        pool_guid=pool_guid,
        dataset=dataset,
        mountpoint=mountpoint,
        view_mode=view_mode,
        live_mountpoint=live_mountpoint,
        staging_views=staging_views,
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
        "probe_socket",
        "approval_dir",
    ):
        _canonical_path(policy[key], key)

    if policy.get("policy_generation") not in (None, ""):
        policy_generation = _require_string(policy, "policy_generation")
        if not _HEX64.fullmatch(policy_generation):
            raise BackupError("invalid_policy", "policy_generation must be 64 lowercase hexadecimal characters")
    for key in ("probe_uid", "worker_uid"):
        value = policy.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 2**32 - 2:
            raise BackupError("invalid_policy", f"{key} must be a non-root numeric UID")
    if policy["probe_uid"] == policy["worker_uid"]:
        raise BackupError("invalid_policy", "probe_uid and worker_uid must be distinct")
    listener_uid = policy.get("probe_listener_uid")
    if isinstance(listener_uid, bool) or not isinstance(listener_uid, int) or not 0 <= listener_uid <= 2**32 - 2:
        raise BackupError("invalid_policy", "probe_listener_uid must be a numeric UID")
    for key in ("selinux_worker_domain", "selinux_probe_domain", "selinux_listener_domain"):
        value = _require_string(policy, key)
        if not _SELINUX_DOMAIN.fullmatch(value):
            raise BackupError("invalid_policy", f"{key} must be a valid SELinux domain type")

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
        policy["approval_dir"],
        policy["probe_socket"],
        str(Path(policy["probe_socket"]).parent),
        *source.staging_views.values(),
    ]
    if source.live_mountpoint:
        lock_managed_paths.append(source.live_mountpoint)
    for managed in lock_managed_paths:
        if _paths_overlap(policy["lock_file"], managed) or _paths_overlap(lock_dir, managed):
            raise BackupError("invalid_policy", "lock_file must not overlap the source or managed paths")
    managed_roots = [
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
        policy["approval_dir"],
        *source.staging_views.values(),
    ]
    if source.live_mountpoint:
        managed_roots.append(source.live_mountpoint)
    for managed in managed_roots:
        if _paths_overlap(policy["approval_dir"], managed) and managed != policy["approval_dir"]:
            raise BackupError("invalid_policy", "approval_dir must not overlap other managed paths")
        if _paths_overlap(policy["probe_socket"], managed) and managed != policy["probe_socket"]:
            raise BackupError("invalid_policy", "probe_socket must not overlap other managed paths")
    staging_list = list(source.staging_views.values())
    for index, staging in enumerate(staging_list):
        for other in staging_list[index + 1 :]:
            if _paths_overlap(staging, other):
                raise BackupError("invalid_policy", "pilot and complete staging views must not overlap")
        for protected in (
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
            policy["approval_dir"],
            policy["probe_socket"],
            str(Path(policy["probe_socket"]).parent),
            policy["lock_file"],
            str(Path(policy["lock_file"]).parent),
        ):
            if _paths_overlap(staging, protected):
                raise BackupError("invalid_policy", "source staging views must not overlap managed or probe paths")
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
    stop_timeout_seconds = _require_int(
        policy,
        "stop_timeout_seconds",
        MIN_STOP_TIMEOUT_SECONDS,
        MAX_STOP_TIMEOUT_SECONDS,
    )
    if stop_timeout_seconds <= GRACEFUL_STOP_TIMEOUT_SECONDS + DESCENDANT_STOP_TIMEOUT_SECONDS:
        raise BackupError(
            "invalid_policy",
            "stop_timeout_seconds must exceed the controller graceful and descendant shutdown window",
        )
    _require_int(policy, "rclone_retries", 0, 20)
    _require_int(policy, "rclone_low_level_retries", 1, 100)

    subset = _require_string(policy, "check_read_data_subset")
    if subset and not _READ_DATA_SUBSET.fullmatch(subset):
        raise BackupError("invalid_policy", "check_read_data_subset is invalid")
    return policy


def _required_generation_files(operation: str) -> set[str]:
    base = {"policy.json", "repository", "repository.password"}
    if operation in {"backup", "publish-approval"}:
        base |= {"selection.json", "pilot-selection.json"}
    return base


def load_policy(
    path: str | Path,
    *,
    require_layout: bool = False,
    required_files: set[str] | None = None,
    resolve_generation_paths: bool = False,
) -> dict[str, Any]:
    try:
        config_root, generation, files = security.load_generation_bundle(
            path,
            require_layout=require_layout,
            required_files=required_files,
        )
    except security.ContractError:
        raise BackupError("invalid_policy", "Policy generation is unreadable or unsafe") from None
    raw = files.get("policy.json")
    if raw is None:
        raise BackupError("invalid_policy", "Policy file is unavailable")
    try:
        policy = security.strict_json_loads(raw, max_bytes=1024 * 1024)
    except security.ContractError:
        raise BackupError("invalid_policy", "Policy file is not valid JSON") from None
    validated = validate_policy(policy)
    if generation != "legacy":
        declared_generation = validated.get("policy_generation")
        if declared_generation and declared_generation != generation:
            raise BackupError("invalid_policy", "Policy generation does not match the active pointer")
        validated["policy_generation"] = generation
        validated["_config_root"] = str(config_root)
    if resolve_generation_paths and generation != "legacy":
        config_root_path = Path(config_root)
        current_prefix = str(config_root_path / "current")
        generation_dir = config_root_path / "generations" / generation
        for key in ("repository_file", "password_file", "selection_file", "pilot_selection_file"):
            value = validated.get(key)
            if isinstance(value, str) and value.startswith(current_prefix + "/"):
                validated[key] = str(generation_dir) + value[len(current_prefix) :]
    try:
        if Path(path).parent.name == "current":
            validated["_trusted_owner"] = int(os.lstat(Path(path).parent.parent).st_uid)
        else:
            validated["_trusted_owner"] = int(os.lstat(path).st_uid)
    except OSError:
        raise BackupError("invalid_policy", "Policy file ownership is unavailable") from None
    return validated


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


def _read_lock_bootstrap(
    config_path: Path,
    *,
    require_layout: bool = False,
    required_files: set[str] | None = None,
) -> tuple[Path, int]:
    try:
        _root, _generation, files = security.load_generation_bundle(
            config_path,
            require_layout=require_layout,
            required_files=required_files or {"policy.json"},
        )
    except security.ContractError:
        raise BackupError("invalid_policy", "Policy generation is unreadable or unsafe") from None
    raw = files.get("policy.json")
    if raw is None:
        raise BackupError("invalid_policy", "Policy file is unavailable")
    try:
        policy = security.strict_json_loads(raw, max_bytes=1024 * 1024)
    except security.ContractError:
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
    with _shutdown_critical_section():
        try:
            group_kill_sent = False
            if process.poll() is None:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
            try:
                process.wait(timeout=GRACEFUL_STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    os.killpg(pid, signal.SIGKILL)
                group_kill_sent = True
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=DESCENDANT_STOP_TIMEOUT_SECONDS)
            if _process_group_exists(pid):
                if not group_kill_sent:
                    with contextlib.suppress(OSError):
                        os.killpg(pid, signal.SIGTERM)
                    if _wait_process_group_gone(pid, DESCENDANT_STOP_TIMEOUT_SECONDS):
                        return
                if _process_group_exists(pid):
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
    not_after: float | None = None,
) -> bytes:
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(argument, str) and argument for argument in argv):
        raise BackupError("invalid_command", "Command invocation is invalid")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise BackupError("invalid_command", "Command timeout must be positive")
    _raise_if_termination_requested()
    tool = Path(argv[0]).name or "command"
    started = time.monotonic()
    deadline = started + timeout if not_after is None else min(started + timeout, not_after)
    if started >= deadline:
        raise CommandTimeout(tool, timeout)
    process: Any = None
    if watchdog is None or not watchdog_interval or watchdog_interval <= 0:
        try:
            try:
                _raise_if_termination_requested()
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
            remaining = timeout if not_after is None else max(0.0, deadline - time.monotonic())
            stdout, _stderr = process.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            if process is not None:
                _graceful_stop_process(process)
            _raise_if_termination_requested()
            raise CommandTimeout(tool, timeout) from None
        except BaseException:
            if process is not None:
                _graceful_stop_process(process)
            _raise_if_termination_requested()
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

    def observe(completion: Future[None]) -> None:
        try:
            watchdog()
        except BaseException as error:
            completion.set_exception(error)
        else:
            completion.set_result(None)

    try:
        try:
            _raise_if_termination_requested()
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
        next_watchdog = time.monotonic() + watchdog_interval
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise CommandTimeout(tool, timeout)
            if process.poll() is not None:
                break
            if now >= next_watchdog:
                # An observation can block in filesystem I/O while Restic is still uploading.
                completion: Future[None] = Future()
                threading.Thread(target=observe, args=(completion,), daemon=True).start()
                try:
                    error = completion.exception(timeout=max(0.0, deadline - time.monotonic()))
                except TimeoutError:
                    raise CommandTimeout(tool, timeout) from None
                if error is not None:
                    raise error
                next_watchdog = time.monotonic() + watchdog_interval
            else:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=min(deadline, next_watchdog) - now)
    except subprocess.TimeoutExpired:
        if process is not None:
            _graceful_stop_process(process)
        _raise_if_termination_requested()
        raise CommandTimeout(tool, timeout) from None
    except BaseException:
        if process is not None:
            _graceful_stop_process(process)
        _raise_if_termination_requested()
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
    timeout: int | float,
    watchdog: Any = None,
    watchdog_interval: int | float | None = None,
    not_after: float | None = None,
) -> bytes:
    kwargs: dict[str, Any] = {}
    if watchdog is not None or watchdog_interval is not None:
        kwargs = {"watchdog": watchdog, "watchdog_interval": watchdog_interval}
    if not_after is not None:
        kwargs["not_after"] = not_after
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


def _budgeted_timeout_window(not_after: float | None, requested_timeout: int | float) -> tuple[float, float | None]:
    if not_after is None:
        return float(requested_timeout), None
    remaining = not_after - time.monotonic()
    if remaining <= 0:
        raise BackupError("operation_timeout", "Operation exceeded its bounded monotonic deadline")
    return min(float(requested_timeout), remaining), not_after


def probe_repository(
    policy: dict[str, Any],
    *,
    allow_retry: bool = True,
    not_after: float | None = None,
) -> dict[str, Any]:
    max_retries = int(policy.get("probe_max_retries", 0)) if allow_retry else 0
    delay = int(policy.get("probe_retry_delay_seconds", 0))
    timeout = int(policy.get("probe_timeout_seconds", 60))
    attempts = 1 + max_retries
    for attempt in range(attempts):
        _raise_if_termination_requested()
        command_timeout, command_not_after = _budgeted_timeout_window(not_after, timeout)
        kwargs: dict[str, Any] = {}
        if command_not_after is not None:
            kwargs["not_after"] = command_not_after
        try:
            output = run_restic(policy, "cat", "config", timeout=command_timeout, **kwargs)
        except CommandFailure as error:
            _raise_if_termination_requested()
            if error.returncode != 1 or attempt == attempts - 1:
                raise
            if delay > 0:
                if not_after is not None and time.monotonic() + delay >= not_after:
                    raise BackupError("operation_timeout", "Operation exceeded its bounded monotonic deadline") from None
                _raise_if_termination_requested()
                time.sleep(delay)
            _raise_if_termination_requested()
            continue
        except (CommandTimeout, subprocess.TimeoutExpired):
            _raise_if_termination_requested()
            if not_after is not None and (time.monotonic() >= not_after - 0.05 or command_timeout < float(timeout)):
                raise BackupError("operation_timeout", "Operation exceeded its bounded monotonic deadline") from None
            if attempt == attempts - 1:
                raise
            if delay > 0:
                if not_after is not None and time.monotonic() + delay >= not_after:
                    raise BackupError("operation_timeout", "Operation exceeded its bounded monotonic deadline") from None
                _raise_if_termination_requested()
                time.sleep(delay)
            _raise_if_termination_requested()
            continue
        return parse_repository_config(output)
    raise BackupError("repository_probe_failed", "Repository probe failed")


def require_expected_repository(policy: dict[str, Any], *, not_after: float | None = None) -> dict[str, Any]:
    expected = policy.get("expected_repository_id")
    if not isinstance(expected, str) or not _HEX64.fullmatch(expected):
        raise BackupError("missing_expected_repository_id", "Expected repository identity is not configured")
    try:
        config = probe_repository(policy, not_after=not_after)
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


def _parse_selection_entries(
    selection_file: str | Path,
    *,
    expected_scope: str | None = None,
) -> tuple[str, tuple[str, ...], tuple[tuple[str, int], ...]]:
    selection_path = Path(selection_file)
    raw_text = _read_regular_file_text(
        selection_path,
        "selection_file",
        code="invalid_selection",
        mode_mask=0o027,
        max_bytes=4 * 1024 * 1024,
    )
    try:
        data = security.strict_json_loads(raw_text, max_bytes=4 * 1024 * 1024)
    except security.ContractError:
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
    return selection_sha256, tuple(canonical_entries), tuple(sorted_entries)


def _resolve_selection_entries_only(
    selection_file: str | Path,
    mountpoint: str | Path,
    mountpoint_dev: int,
    *,
    expected_scope: str | None = None,
) -> tuple[str, tuple[str, ...], tuple[tuple[str, int, int, int], ...]]:
    selection_sha256, _canonical_entries, sorted_entries = _parse_selection_entries(
        selection_file,
        expected_scope=expected_scope,
    )
    mountpoint_path = Path(mountpoint)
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
        if final_stat is None or not (stat.S_ISREG(final_stat.st_mode) or stat.S_ISDIR(final_stat.st_mode)):
            raise _selection_failure(index, "must be a regular file or directory")
        resolved_paths.append(str(current))
    entry_identities = tuple(identities[path] for path in sorted(identities))
    return selection_sha256, tuple(resolved_paths), entry_identities


def _build_selection_trie(entries: tuple[str, ...]) -> list[Any]:
    # Node is [terminal: bool, children: dict[str, node]]; filenames never
    # collide with the terminal marker because it is stored out-of-band.
    root: list[Any] = [False, {}]
    for entry in entries:
        node = root
        for part in entry.split("/"):
            children = node[1]
            if part not in children:
                children[part] = [False, {}]
            node = children[part]
        node[0] = True
    return root


def _validate_staging_layout(mountpoint: Path, entries: tuple[str, ...]) -> None:
    trie = _build_selection_trie(entries)

    def walk(directory: Path, node: list[Any]) -> None:
        if node[0]:
            return
        try:
            children = sorted(os.listdir(directory))
        except OSError:
            raise BackupError("invalid_selection", "Staging view directory is unreadable") from None
        expected_children = set(node[1])
        if set(children) != expected_children:
            raise BackupError("invalid_selection", "Staging view contains entries outside the approved selection")
        for name in children:
            child = directory / name
            child_node = node[1][name]
            if child_node[0]:
                continue
            try:
                child_stat = os.lstat(child)
            except OSError:
                raise BackupError("invalid_selection", "Staging view entry is unreadable") from None
            if stat.S_ISLNK(child_stat.st_mode) or not stat.S_ISDIR(child_stat.st_mode):
                raise BackupError("invalid_selection", "Staging view structure does not match the approved selection")
            walk(child, child_node)

    walk(mountpoint, trie)


def _validate_staging_layout_fd(root_fd: int, entries: tuple[str, ...]) -> None:
    trie = _build_selection_trie(entries)

    def walk(directory_fd: int, node: list[Any]) -> None:
        if node[0]:
            return
        try:
            children = sorted(os.listdir(directory_fd))
        except OSError:
            raise BackupError("invalid_selection", "Staging view directory is unreadable") from None
        if set(children) != set(node[1]):
            raise BackupError("invalid_selection", "Staging view contains entries outside the approved selection")
        for name in children:
            child_node = node[1][name]
            if child_node[0]:
                continue
            try:
                child_stat = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except OSError:
                raise BackupError("invalid_selection", "Staging view entry is unreadable") from None
            if stat.S_ISLNK(child_stat.st_mode) or not stat.S_ISDIR(child_stat.st_mode):
                raise BackupError("invalid_selection", "Staging view structure does not match the approved selection")
            try:
                child_fd = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                    dir_fd=directory_fd,
                )
            except OSError:
                raise BackupError("invalid_selection", "Staging view directory is unreadable") from None
            try:
                walk(child_fd, child_node)
            finally:
                os.close(child_fd)

    walk(root_fd, trie)


def _validate_selection_tree_fd(directory_fd: int, entry_root_rel: str, mountpoint_dev: int, index: int) -> None:
    try:
        names = sorted(os.listdir(directory_fd))
    except OSError:
        raise _selection_failure(index, "is unreadable") from None
    _validate_selection_tree_fd_children(directory_fd, names, entry_root_rel, entry_root_rel, mountpoint_dev, index)


def _validate_selection_tree_fd_children(
    directory_fd: int,
    names: list[str],
    entry_root_rel: str,
    directory_rel_mount: str,
    mountpoint_dev: int,
    index: int,
) -> None:
    for name in names:
        try:
            child_stat = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        except OSError:
            raise _selection_failure(index, "contains an unreadable entry") from None
        if child_stat.st_dev != mountpoint_dev:
            raise _selection_failure(index, "contains an unexpected nested mountpoint")
        child_rel_mount = f"{directory_rel_mount}/{name}" if directory_rel_mount else name
        if stat.S_ISLNK(child_stat.st_mode):
            try:
                target = os.readlink(name, dir_fd=directory_fd)
            except OSError:
                raise _selection_failure(index, "contains an unreadable symlink") from None
            if os.path.isabs(target):
                raise _selection_failure(index, "contains an absolute symlink")
            normalized = os.path.normpath(os.path.join(os.path.dirname(child_rel_mount), target))
            if normalized == ".." or normalized.startswith("../") or os.path.isabs(normalized):
                raise _selection_failure(index, "contains a symlink escaping the selected path")
            entry_root_parts = entry_root_rel.split("/")
            normalized_parts = normalized.split("/")
            if normalized_parts[: len(entry_root_parts)] != entry_root_parts or len(normalized_parts) < len(entry_root_parts):
                raise _selection_failure(index, "contains a symlink escaping the selected path")
            continue
        if stat.S_ISDIR(child_stat.st_mode):
            try:
                child_fd = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                    dir_fd=directory_fd,
                )
            except OSError:
                raise _selection_failure(index, "is unreadable") from None
            try:
                try:
                    sub_names = sorted(os.listdir(child_fd))
                except OSError:
                    raise _selection_failure(index, "is unreadable") from None
                _validate_selection_tree_fd_children(
                    child_fd,
                    sub_names,
                    entry_root_rel,
                    child_rel_mount,
                    mountpoint_dev,
                    index,
                )
            finally:
                os.close(child_fd)
            continue
        if not stat.S_ISREG(child_stat.st_mode):
            raise _selection_failure(index, "contains an unsupported file type")


def _resolve_selection_entries_fd(
    selection_file: str | Path,
    root_fd: int,
    mountpoint_display: str,
    *,
    expected_scope: str | None = None,
    validate_tree: bool = False,
    validate_staging_layout: bool = False,
) -> tuple[str, tuple[str, ...], tuple[tuple[str, int, int, int], ...]]:
    selection_sha256, canonical_entries, sorted_entries = _parse_selection_entries(
        selection_file,
        expected_scope=expected_scope,
    )
    try:
        root_stat = os.fstat(root_fd)
    except OSError:
        raise BackupError("source_identity_failed", "Pinned source root is unavailable") from None
    if not stat.S_ISDIR(root_stat.st_mode):
        raise BackupError("source_identity_failed", "Pinned source root is not a directory")
    mountpoint_dev = int(root_stat.st_dev)
    mountpoint_path = Path(mountpoint_display)
    resolved_paths: list[str] = []
    identities: dict[str, tuple[str, int, int, int]] = {}
    for entry, index in sorted_entries:
        current_fd = root_fd
        opened_fds: list[int] = []
        display_current = mountpoint_path
        final_stat: os.stat_result | None = None
        components = entry.split("/")
        try:
            for component_index, component in enumerate(components):
                is_final = component_index == len(components) - 1
                try:
                    current_stat = os.stat(component, dir_fd=current_fd, follow_symlinks=False)
                except OSError:
                    raise _selection_failure(index, "is missing or unreadable") from None
                if stat.S_ISLNK(current_stat.st_mode):
                    raise _selection_failure(index, "contains a symlink component")
                if current_stat.st_dev != mountpoint_dev:
                    raise _selection_failure(index, "crosses a mount boundary")
                display_current = display_current / component
                identities[str(display_current)] = (
                    str(display_current),
                    current_stat.st_dev,
                    current_stat.st_ino,
                    stat.S_IFMT(current_stat.st_mode),
                )
                final_stat = current_stat
                if not is_final:
                    if not stat.S_ISDIR(current_stat.st_mode):
                        raise _selection_failure(index, "is missing or unreadable")
                    try:
                        next_fd = os.open(
                            component,
                            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                            dir_fd=current_fd,
                        )
                    except OSError:
                        raise _selection_failure(index, "is unreadable") from None
                    opened_fds.append(next_fd)
                    current_fd = next_fd
            if final_stat is None:
                raise _selection_failure(index, "is missing or unreadable")
            if not (stat.S_ISREG(final_stat.st_mode) or stat.S_ISDIR(final_stat.st_mode)):
                raise _selection_failure(index, "must be a regular file or directory")
            if stat.S_ISREG(final_stat.st_mode):
                try:
                    file_fd = os.open(
                        components[-1],
                        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                        dir_fd=current_fd,
                    )
                except OSError:
                    raise _selection_failure(index, "is not readable") from None
                os.close(file_fd)
            else:
                try:
                    dir_fd = os.open(
                        components[-1],
                        os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                        dir_fd=current_fd,
                    )
                except OSError:
                    raise _selection_failure(index, "is not readable") from None
                opened_fds.append(dir_fd)
                try:
                    next(os.scandir(dir_fd), None)
                except OSError:
                    raise _selection_failure(index, "is not readable") from None
                if validate_tree:
                    _validate_selection_tree_fd(dir_fd, entry, mountpoint_dev, index)
            resolved_paths.append(str(display_current))
        finally:
            for fd in reversed(opened_fds):
                with contextlib.suppress(OSError):
                    os.close(fd)
    if validate_staging_layout:
        _validate_staging_layout_fd(root_fd, canonical_entries)
    entry_identities = tuple(identities[path] for path in sorted(identities))
    return selection_sha256, tuple(resolved_paths), entry_identities


def _load_and_validate_selection_details(
    selection_file: str | Path,
    mountpoint: str | Path,
    mountpoint_dev: int,
    *,
    expected_scope: str | None = None,
    validate_staging_layout: bool = True,
) -> tuple[str, tuple[str, ...], tuple[tuple[str, int, int, int], ...]]:
    selection_sha256, canonical_entries, sorted_entries = _parse_selection_entries(
        selection_file,
        expected_scope=expected_scope,
    )
    mountpoint_path = Path(mountpoint)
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

    if validate_staging_layout:
        _validate_staging_layout(mountpoint_path, canonical_entries)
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


def _selinux_domain_from_context(text: str) -> str:
    parts = text.strip().split(":")
    if len(parts) < 3 or not all(parts):
        raise BackupError("worker_confinement_failed", "SELinux context is invalid")
    domain = parts[2]
    if not _SELINUX_DOMAIN.fullmatch(domain):
        raise BackupError("worker_confinement_failed", "SELinux domain is invalid")
    return domain


def verify_worker_confinement(policy: dict[str, Any]) -> None:
    try:
        enforce = SELINUX_ENFORCE_PATH.read_text(encoding="utf-8").strip()
        context = SELF_SELINUX_CONTEXT_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise BackupError("worker_confinement_failed", "Worker SELinux confinement is unavailable; refusing to run") from None
    if enforce != "1":
        raise BackupError("worker_confinement_failed", "Worker SELinux is not enforcing; refusing to run")
    domain = _selinux_domain_from_context(context)
    if domain != policy["selinux_worker_domain"]:
        raise BackupError("worker_confinement_failed", "Worker is not running in its confined SELinux domain")


def verify_policy_generation_admission(policy: dict[str, Any]) -> None:
    expected = os.environ.get(POLICY_GENERATION_ENV)
    if not expected or not _HEX64.fullmatch(expected):
        raise BackupError(
            "missing_policy_generation",
            "Loaded unit policy generation is missing; refusing to run without matching unit and policy admission",
        )
    if expected != policy["policy_generation"]:
        raise BackupError(
            "policy_generation_mismatch",
            "Loaded unit policy generation does not match the active policy generation; refusing to run",
        )


def _validate_probe_listener(policy: dict[str, Any]) -> None:
    socket_path = Path(policy["probe_socket"])
    parent = socket_path.parent
    current = Path("/")
    for part in socket_path.parts[1:-1]:
        current = current / part
        try:
            ancestor_stat = os.lstat(current)
        except OSError:
            raise BackupError("metadata_probe_unavailable", "Protected metadata probe listener is unavailable") from None
        if stat.S_ISLNK(ancestor_stat.st_mode) or not stat.S_ISDIR(ancestor_stat.st_mode):
            raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener path contains an unsafe ancestor")
        if ancestor_stat.st_mode & 0o022 and not ancestor_stat.st_mode & stat.S_ISVTX:
            raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener ancestor permissions are unsafe")
    try:
        parent_stat = os.lstat(parent)
        socket_stat = os.lstat(socket_path)
    except OSError:
        raise BackupError("metadata_probe_unavailable", "Protected metadata probe listener is unavailable") from None
    if stat.S_ISLNK(parent_stat.st_mode) or not stat.S_ISDIR(parent_stat.st_mode):
        raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener directory is unsafe")
    if parent_stat.st_mode & 0o022 or parent_stat.st_uid != socket_stat.st_uid:
        raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener directory ownership or mode is unsafe")
    trusted_owner = policy.get("_trusted_owner")
    if trusted_owner is not None and (parent_stat.st_uid != trusted_owner or socket_stat.st_uid != trusted_owner):
        raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener ownership is not trusted")
    if stat.S_ISLNK(socket_stat.st_mode) or not stat.S_ISSOCK(socket_stat.st_mode):
        raise BackupError("metadata_probe_identity_mismatch", "Metadata probe endpoint is not a protected socket")
    if socket_stat.st_mode & 0o007:
        raise BackupError("metadata_probe_identity_mismatch", "Metadata probe socket is accessible to other users")


def _fd_mount_id(fd: int) -> int:
    info_path = SELF_PROC_ROOT / "self" / "fdinfo" / str(fd)
    try:
        text = info_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise BackupError("source_identity_failed", "Pinned descriptor mount identity is unavailable") from None
    for line in text.splitlines():
        if line.startswith("mnt_id:"):
            value = line.split(":", 1)[1].strip()
            if value.isdigit() and int(value) >= 0:
                return int(value)
    raise BackupError("source_identity_failed", "Pinned descriptor mount identity is invalid")


def _peer_selinux_context(connection: socket.socket) -> str:
    try:
        raw = connection.getsockopt(socket.SOL_SOCKET, getattr(socket, "SO_PEERSEC", 31), 256)
    except OSError:
        raise BackupError("metadata_probe_identity_mismatch", "Socket-bound peer SELinux context is unavailable") from None
    if isinstance(raw, bytes):
        try:
            text = raw.rstrip(b"\x00").decode("utf-8")
        except UnicodeDecodeError:
            raise BackupError("metadata_probe_identity_mismatch", "Socket-bound peer SELinux context is invalid") from None
    else:
        text = str(raw)
    if not text:
        raise BackupError("metadata_probe_identity_mismatch", "Socket-bound peer SELinux context is empty")
    return text


def _probe_deadline(policy: dict[str, Any], timeout: int | float | None) -> float:
    seconds = float(policy.get("probe_timeout_seconds", 60) if timeout is None else timeout)
    if seconds <= 0:
        raise BackupError("invalid_policy", "Metadata probe timeout must be positive")
    return time.monotonic() + seconds


def _remaining_timeout(deadline: float, code: str, message: str) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise BackupError(code, message)
    return remaining


def query_metadata_probe(
    policy: dict[str, Any],
    operation: str,
    target: dict[str, Any],
    *,
    scope: str,
    timeout: int | float | None = None,
) -> dict[str, Any]:
    request = {
        "schema_version": security.PROBE_SCHEMA_VERSION,
        "nonce": secrets.token_hex(32),
        "operation": operation,
        "policy_generation": policy["policy_generation"],
        "scope": scope,
        "target": target,
    }
    try:
        request = security.validate_probe_request(request)
    except security.ContractError:
        raise BackupError("metadata_probe_protocol_error", "Metadata probe request construction failed") from None
    encoded = json.dumps(request, separators=(",", ":"), sort_keys=True, ensure_ascii=True).encode("utf-8") + b"\n"
    if len(encoded) > security.PROBE_MAX_REQUEST_BYTES:
        raise BackupError("metadata_probe_protocol_error", "Metadata probe request exceeds the permitted size")
    deadline = _probe_deadline(policy, timeout)
    _validate_probe_listener(policy)
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            connection.settimeout(_remaining_timeout(deadline, "metadata_probe_timeout", "Metadata probe deadline expired"))
            connection.connect(policy["probe_socket"])
        except TimeoutError:
            raise BackupError("metadata_probe_timeout", "Metadata probe connection timed out") from None
        except OSError:
            raise BackupError("metadata_probe_unavailable", "Metadata probe could not be contacted") from None
        try:
            raw_credentials = connection.getsockopt(
                socket.SOL_SOCKET,
                socket.SO_PEERCRED,
                struct.calcsize("3i"),
            )
            peer_pid, peer_uid, _peer_gid = struct.unpack("3i", raw_credentials)
        except (OSError, struct.error):
            raise BackupError("metadata_probe_identity_mismatch", "Metadata probe peer credentials are unavailable") from None
        if peer_pid <= 0 or peer_uid != policy["probe_listener_uid"]:
            raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener UID is not the approved listener account")
        listener_context = _peer_selinux_context(connection)
        try:
            listener_domain = _selinux_domain_from_context(listener_context)
        except BackupError:
            raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener SELinux context is invalid") from None
        if listener_domain != policy["selinux_listener_domain"]:
            raise BackupError("metadata_probe_identity_mismatch", "Metadata probe listener is not in the approved SELinux domain")
        try:
            connection.settimeout(_remaining_timeout(deadline, "metadata_probe_timeout", "Metadata probe deadline expired"))
            connection.sendall(encoded)
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_WR)
        except TimeoutError:
            raise BackupError("metadata_probe_timeout", "Metadata probe request timed out") from None
        except OSError:
            raise BackupError("metadata_probe_unavailable", "Metadata probe request could not be sent") from None
        chunks: list[bytes] = []
        total = 0
        while True:
            try:
                connection.settimeout(_remaining_timeout(deadline, "metadata_probe_timeout", "Metadata probe deadline expired"))
                chunk = connection.recv(security.PROBE_MAX_REPLY_BYTES + 1 - total)
            except TimeoutError:
                raise BackupError("metadata_probe_timeout", "Metadata probe reply timed out") from None
            except OSError:
                raise BackupError("metadata_probe_unavailable", "Metadata probe reply could not be read") from None
            if not chunk:
                break
            total += len(chunk)
            if total > security.PROBE_MAX_REPLY_BYTES:
                raise BackupError("metadata_probe_protocol_error", "Metadata probe reply exceeds the permitted size")
            chunks.append(chunk)
    finally:
        with contextlib.suppress(OSError):
            connection.close()
    raw_reply = b"".join(chunks)
    if not raw_reply.endswith(b"\n") or raw_reply.count(b"\n") != 1:
        raise BackupError("metadata_probe_protocol_error", "Metadata probe reply frame is invalid")
    try:
        decoded = security.strict_json_loads(raw_reply[:-1], max_bytes=security.PROBE_MAX_REPLY_BYTES)
        reply = security.validate_probe_reply(decoded)
    except security.ContractError:
        raise BackupError("metadata_probe_protocol_error", "Metadata probe reply is malformed or contains unknown fields") from None
    if (
        reply["operation"] != request["operation"]
        or reply["nonce"] != request["nonce"]
        or reply["policy_generation"] != request["policy_generation"]
        or reply["scope"] != request["scope"]
        or reply["target"] != request["target"]
    ):
        raise BackupError("metadata_probe_protocol_error", "Metadata probe reply is not bound to the fresh request")
    return reply


def probe_pool_status(
    policy: dict[str, Any],
    source: SourceSettings,
    *,
    scope: str,
    timeout: int | float,
) -> dict[str, Any]:
    try:
        reply = query_metadata_probe(
            policy,
            "pool_status",
            {"pool": source.pool},
            scope=scope,
            timeout=timeout,
        )
    except BackupError as error:
        if error.code.startswith("metadata_probe_"):
            raise BackupError("source_identity_failed", f"Could not verify source ZFS pool identity: {error.code}") from None
        raise
    if reply["pool"] != source.pool or reply["pool_guid"] != source.pool_guid:
        raise BackupError("source_identity_mismatch", "Source ZFS pool identity does not match the declared pool and GUID")
    if reply["health"] != "ONLINE":
        raise BackupError("source_identity_mismatch", "Source ZFS pool is not ONLINE")
    capacity = reply["capacity_percent"]
    free_bytes = reply["free_bytes"]
    if not 0 <= capacity <= 100:
        raise BackupError("source_identity_failed", "Source ZFS pool capacity output was invalid")
    if capacity > source.max_pool_capacity_percent or (source.min_pool_free_bytes > 0 and free_bytes < source.min_pool_free_bytes):
        raise BackupError("pool_capacity_exceeded", "Source ZFS pool capacity or free-space safety threshold was exceeded")
    return reply


def _read_snapshot_identity(
    policy: dict[str, Any],
    source: SourceSettings,
    approval: dict[str, Any],
    *,
    scope: str,
    kind: str,
    timeout: int | float,
) -> tuple[str, str, int]:
    if kind == "original":
        dataset = source.dataset
        snapshot_name = approval["original_snapshot_name"]
    else:
        dataset = approval["staging_dataset"]
        snapshot_name = approval["staging_snapshot_name"]
    try:
        reply = query_metadata_probe(
            policy,
            "snapshot_identity",
            {"dataset": dataset, "snapshot": snapshot_name, "kind": kind},
            scope=scope,
            timeout=timeout,
        )
    except BackupError as error:
        if error.code.startswith("metadata_probe_"):
            raise BackupError("source_identity_failed", f"Could not verify source snapshot identity: {error.code}") from None
        raise
    if reply["dataset"] != dataset or reply["snapshot"] != snapshot_name or reply["kind"] != kind or reply["snapshot_type"] != "snapshot":
        raise BackupError("source_identity_failed", "Source snapshot identity output was invalid")
    return reply["snapshot_guid"], dataset, reply["creation"]


def _approval_path(policy: dict[str, Any], scope: str) -> Path:
    return Path(policy["approval_dir"]) / f"{scope}.json"


def _load_approval(policy: dict[str, Any], scope: str, *, now: int | None = None) -> dict[str, Any]:
    if scope not in ("pilot", "complete"):
        raise BackupError("invalid_approval", "Approval scope is invalid")
    approval_dir = Path(policy["approval_dir"])
    try:
        dir_stat = os.lstat(approval_dir)
    except OSError:
        raise BackupError("invalid_approval", "Approval directory is unavailable") from None
    if stat.S_ISLNK(dir_stat.st_mode) or not stat.S_ISDIR(dir_stat.st_mode):
        raise BackupError("invalid_approval", "Approval directory must be a non-symlink directory")
    if dir_stat.st_mode & 0o022:
        raise BackupError("invalid_approval", "Approval directory permissions are unsafe")
    trusted_owner = policy.get("_trusted_owner")
    if trusted_owner is not None and dir_stat.st_uid != trusted_owner:
        raise BackupError("invalid_approval", "Approval directory ownership is unsafe")
    path = _approval_path(policy, scope)
    try:
        file_stat = os.lstat(path)
    except OSError:
        raise BackupError("invalid_approval", "Root-owned staging approval is missing") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise BackupError("invalid_approval", "Staging approval must be a regular non-symlink file")
    if file_stat.st_nlink != 1 or file_stat.st_uid != dir_stat.st_uid:
        raise BackupError("invalid_approval", "Staging approval ownership or link count is unsafe")
    if trusted_owner is not None and file_stat.st_uid != trusted_owner:
        raise BackupError("invalid_approval", "Approval ownership is unsafe")
    if file_stat.st_mode & 0o027:
        raise BackupError("invalid_approval", "Staging approval permissions are too broad")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise BackupError("invalid_approval", "Staging approval is unreadable") from None
    try:
        current = os.fstat(descriptor)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_ino != file_stat.st_ino
            or current.st_dev != file_stat.st_dev
            or current.st_uid != file_stat.st_uid
        ):
            raise BackupError("invalid_approval", "Staging approval changed during validation")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > 64 * 1024:
                raise BackupError("invalid_approval", "Staging approval is too large")
            chunks.append(chunk)
    except OSError:
        raise BackupError("invalid_approval", "Staging approval is unreadable") from None
    finally:
        os.close(descriptor)
    try:
        decoded = security.strict_json_loads(b"".join(chunks), max_bytes=64 * 1024)
        approval = security.validate_approval(decoded)
    except security.ContractError:
        raise BackupError("invalid_approval", "Staging approval is malformed or contains unknown fields") from None
    if approval["scope"] != scope:
        raise BackupError("approval_scope_mismatch", "Staging approval scope does not match the requested backup scope")
    if approval["policy_generation"] != policy["policy_generation"]:
        raise BackupError("approval_stale", "Staging approval is bound to another policy generation")
    source = _validate_source(policy.get("source"))
    if approval["staging_view_path"] != source.staging_views[scope]:
        raise BackupError("approval_binding_mismatch", "Staging approval does not match the configured published view for its scope")
    if re.fullmatch(source.snapshot_name_pattern, approval["original_snapshot_name"]) is None:
        raise BackupError("approval_binding_mismatch", "Approved original snapshot name does not match the configured pattern")
    staging_dataset = approval["staging_dataset"]
    if not (staging_dataset == source.pool or staging_dataset.startswith(source.pool + "/")):
        raise BackupError("approval_binding_mismatch", "Approved staging dataset is outside the declared source pool")
    if _forbidden_pool_or_dataset(staging_dataset):
        raise BackupError("approval_binding_mismatch", "Approved staging dataset is forbidden")
    if (
        staging_dataset == source.dataset
        or staging_dataset.startswith(source.dataset + "/")
        or source.dataset.startswith(staging_dataset + "/")
    ):
        raise BackupError("approval_binding_mismatch", "Approved staging dataset must be distinct from the original source dataset")
    if approval["staging_snapshot_guid"] == approval["original_snapshot_guid"]:
        raise BackupError("approval_binding_mismatch", "Approved staging snapshot identity must be distinct from the original snapshot")
    observed_now = int(time.time()) if now is None else now
    if approval["issued_at"] > observed_now + 60:
        raise BackupError("approval_stale", "Staging approval issue time is implausibly in the future")
    if approval["expires_at"] <= observed_now:
        raise BackupError("approval_stale", "Staging approval has expired")
    return approval


def _validate_source_mount_topology(
    entries: list[MountInfoEntry],
    source: SourceSettings,
    approval: dict[str, Any],
) -> MountInfoEntry:
    matching = [entry for entry in entries if entry.mount_point == source.mountpoint]
    if len(matching) != 1:
        raise BackupError("source_identity_mismatch", "Declared source mountpoint is not uniquely present in the mount table")
    selected_entry = matching[0]
    if selected_entry.fstype != "zfs":
        raise BackupError("source_identity_mismatch", "Declared source mountpoint does not match the expected ZFS dataset")
    if selected_entry.mount_root != "/":
        raise BackupError("source_identity_mismatch", "Declared source mountpoint is a bind-mounted subtree rather than a dataset root")
    if "ro" not in selected_entry.vfs_options or "ro" not in selected_entry.super_options:
        raise BackupError("source_not_read_only", "Approved staging view must be mounted read-only")
    expected_source = f"{approval['staging_dataset']}@{approval['staging_snapshot_name']}"
    if selected_entry.mount_source != expected_source:
        if selected_entry.mount_source.startswith(source.dataset + "@") and not approval["staging_dataset"].startswith(
            source.dataset + "/"
        ):
            raise BackupError(
                "snapshot_name_invalid",
                "Source mountpoint is not mounted from the approved staging snapshot",
            )
        raise BackupError(
            "source_identity_mismatch",
            "Source mountpoint does not match the approved published staging snapshot",
        )
    nested_prefix = source.mountpoint.rstrip("/") + "/"
    for entry in entries:
        if entry is selected_entry:
            continue
        if entry.mount_point.startswith(nested_prefix):
            raise BackupError("source_identity_mismatch", "Unexpected nested mount exists beneath the source mountpoint")
        if entry.fstype == "zfs":
            raise BackupError("source_identity_mismatch", "Unrelated ZFS filesystem entries are visible in the worker view")
        if entry.mount_source == source.dataset or entry.mount_source.startswith(source.dataset + "@"):
            raise BackupError("source_identity_mismatch", "Original dataset or snapshot entry is visible in the worker view")
        if entry.mount_source == source.live_mountpoint and source.live_mountpoint:
            raise BackupError("source_identity_mismatch", "Live dataset entry is visible in the worker view")
    return selected_entry


def _verify_pinned_source(
    policy: dict[str, Any],
    source: SourceSettings,
    approval: dict[str, Any],
    selected_entry: MountInfoEntry,
    *,
    pin_fd: int | None,
) -> tuple[int, int, int, str, int]:
    mountpoint_path = Path(source.mountpoint)
    current = Path("/")
    final_stat: os.stat_result | None = None
    try:
        for part in mountpoint_path.parts[1:]:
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
    if os.path.realpath(mountpoint_path) != source.mountpoint:
        raise BackupError("source_identity_mismatch", "Source mountpoint does not resolve to its canonical path")
    local_fd = False
    descriptor = pin_fd
    if descriptor is None:
        try:
            descriptor = os.open(
                mountpoint_path,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            )
        except OSError:
            raise BackupError("source_identity_failed", "Could not pin the approved source view") from None
        local_fd = True
    try:
        try:
            pinned_stat = os.fstat(descriptor)
        except OSError:
            raise BackupError("source_identity_failed", "Pinned source mountpoint is unavailable") from None
        if not stat.S_ISDIR(pinned_stat.st_mode) or pinned_stat.st_dev != final_stat.st_dev or pinned_stat.st_ino != final_stat.st_ino:
            raise BackupError("source_identity_mismatch", "Source mountpoint changed while pinned")
        try:
            filesystem_id, st_dev, st_ino = security.descriptor_filesystem_identity(descriptor)
        except security.ContractError:
            raise BackupError("source_identity_failed", "Approved staging filesystem identity is unavailable") from None
        if (
            filesystem_id != approval["staging_filesystem_id"]
            or st_dev != approval["staging_st_dev"]
            or st_ino != approval["staging_root_ino"]
            or st_dev != int(final_stat.st_dev)
            or st_ino != int(final_stat.st_ino)
        ):
            raise BackupError("approval_binding_mismatch", "Pinned source root does not match the approved staging filesystem identity")
        mount_id = _fd_mount_id(descriptor)
        if mount_id != selected_entry.mount_id:
            raise BackupError("approval_binding_mismatch", "Pinned descriptor mount ID does not match the effective mount topology")
        return st_dev, st_ino, mount_id, filesystem_id, int(pinned_stat.st_ino)
    finally:
        if local_fd:
            with contextlib.suppress(OSError):
                os.close(descriptor)


def verify_source_identity(
    policy: dict[str, Any],
    *,
    mountinfo_path: str | Path | None = None,
    selection_file: str | Path | None = None,
    expected_scope: str | None = None,
    approval_scope: str | None = None,
    stage: str = "pre",
    pin_fd: int | None = None,
    resume_approval: ResumeApproval | None = None,
    validate_selection: bool = True,
    observation_not_after: float | None = None,
) -> SourceIdentitySnapshot:
    if stage not in ("pre", "post", "monitor"):
        raise BackupError("invalid_policy", "Source verification stage must be pre, post, or monitor")
    source = _validate_source(policy.get("source"))
    scope = approval_scope or expected_scope or "complete"
    if scope not in ("pilot", "complete"):
        raise BackupError("invalid_approval", "Approval scope is invalid")
    if resume_approval is not None and source.view_mode != "snapshot_view":
        raise BackupError(
            "invalid_resume_approval",
            "Same-snapshot resumption is only valid in snapshot_view mode",
        )
    timeout = int(policy.get("probe_timeout_seconds", 60))
    observation_started = time.monotonic()
    approval = _load_approval(policy, scope, now=int(time.time()))
    observation_deadline = min(
        observation_started + timeout,
        observation_started + max(0.0, float(approval["expires_at"]) - time.time()),
    )
    if observation_not_after is not None:
        observation_deadline = min(observation_deadline, observation_not_after)
    if observation_deadline <= observation_started:
        raise BackupError("approval_stale", "Staging approval has expired")
    probe_pool_status(
        policy,
        source,
        scope=scope,
        timeout=_remaining_timeout(
            observation_deadline,
            "metadata_probe_timeout",
            "Metadata observation deadline expired before the pool status query",
        ),
    )
    original_guid, original_dataset, original_creation = _read_snapshot_identity(
        policy,
        source,
        approval,
        scope=scope,
        kind="original",
        timeout=_remaining_timeout(
            observation_deadline,
            "metadata_probe_timeout",
            "Metadata observation deadline expired before the original snapshot query",
        ),
    )
    staging_guid, _staging_dataset, staging_creation = _read_snapshot_identity(
        policy,
        source,
        approval,
        scope=scope,
        kind="staging",
        timeout=_remaining_timeout(
            observation_deadline,
            "metadata_probe_timeout",
            "Metadata observation deadline expired before the staging snapshot query",
        ),
    )
    if time.monotonic() > observation_deadline:
        raise BackupError("metadata_probe_timeout", "Metadata observation deadline expired during source verification")
    if original_guid != approval["original_snapshot_guid"]:
        raise BackupError("source_identity_mismatch", "Approved original snapshot identity does not match the live snapshot")
    if staging_guid != approval["staging_snapshot_guid"]:
        raise BackupError("source_identity_mismatch", "Approved staging snapshot identity does not match the live snapshot")
    if original_creation <= 0 or staging_creation <= 0:
        raise BackupError("source_identity_failed", "Source snapshot creation output was invalid")

    mountinfo_file = Path(mountinfo_path) if mountinfo_path is not None else Path(MOUNTINFO_PATH)
    try:
        mountinfo_text = mountinfo_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise BackupError("source_identity_failed", "Source mount information is unavailable") from None
    entries = parse_mountinfo(mountinfo_text)
    selected_entry = _validate_source_mount_topology(entries, source, approval)

    mountpoint_path = Path(source.mountpoint)
    selected_selection_file = selection_file if selection_file is not None else policy["selection_file"]
    prewalk_sha256, _canonical_entries, _sorted_entries = _parse_selection_entries(
        selected_selection_file,
        expected_scope=scope,
    )
    if prewalk_sha256 != approval["selection_sha256"]:
        raise BackupError(
            "approval_binding_mismatch",
            "Approved selection digest does not match the staged selection",
        )
    local_pin_fd = False
    descriptor = pin_fd
    if descriptor is None:
        current = Path("/")
        try:
            for part in mountpoint_path.parts[1:]:
                current = current / part
                current_stat = os.lstat(current)
                if stat.S_ISLNK(current_stat.st_mode):
                    raise BackupError("source_identity_mismatch", "Source mountpoint path contains a symlink")
                if not stat.S_ISDIR(current_stat.st_mode):
                    raise BackupError("source_identity_mismatch", "Source mountpoint path is not a directory")
        except BackupError:
            raise
        except OSError:
            raise BackupError("source_identity_failed", "Source mountpoint is missing or unreadable") from None
        if os.path.realpath(mountpoint_path) != source.mountpoint:
            raise BackupError("source_identity_mismatch", "Source mountpoint does not resolve to its canonical path")
        try:
            descriptor = os.open(
                mountpoint_path,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
            )
        except OSError:
            raise BackupError("source_identity_failed", "Could not pin the approved source view") from None
        local_pin_fd = True
    try:
        st_dev, st_ino, mount_id, filesystem_id, _pinned_ino = _verify_pinned_source(
            policy,
            source,
            approval,
            selected_entry,
            pin_fd=descriptor,
        )
        _ = (st_dev, st_ino)
        if validate_selection:
            selection_sha256, resolved_paths, entry_identities = _resolve_selection_entries_fd(
                selected_selection_file,
                descriptor,
                source.mountpoint,
                expected_scope=scope,
                validate_tree=True,
                validate_staging_layout=True,
            )
        else:
            selection_sha256, resolved_paths, entry_identities = _resolve_selection_entries_fd(
                selected_selection_file,
                descriptor,
                source.mountpoint,
                expected_scope=scope,
                validate_tree=False,
                validate_staging_layout=False,
            )
    finally:
        if local_pin_fd:
            with contextlib.suppress(OSError):
                os.close(descriptor)
    if selection_sha256 != approval["selection_sha256"]:
        raise BackupError(
            "approval_binding_mismatch",
            "Approved selection digest does not match the staged selection",
        )
    observed_now = int(time.time())
    if approval["expires_at"] <= observed_now:
        raise BackupError("approval_stale", "Staging approval expired during source verification")
    snapshot_age_seconds = observed_now - original_creation
    if snapshot_age_seconds < -60:
        raise BackupError("snapshot_clock_invalid", "Source snapshot creation time is implausibly in the future")
    if snapshot_age_seconds < 0:
        raise BackupError("snapshot_stale_or_future", "Source snapshot creation time is in the future")
    snapshot_retention_exceeded = snapshot_age_seconds > source.snapshot_max_retention_age_seconds
    if stage == "pre":
        if snapshot_retention_exceeded or (snapshot_age_seconds > source.snapshot_max_start_age_seconds and resume_approval is None):
            raise BackupError("snapshot_stale", "Source snapshot exceeds the configured start-age or retention limit")
    elif stage == "post" and snapshot_retention_exceeded:
        raise BackupError(
            "snapshot_retention_exceeded",
            "Source snapshot exceeded the retention limit before promotion; refusing to promote",
        )
    if resume_approval is not None and (
        resume_approval.repository_id != policy.get("expected_repository_id")
        or resume_approval.snapshot_guid != original_guid
        or resume_approval.selection_sha256 != selection_sha256
    ):
        raise BackupError(
            "resume_binding_mismatch",
            "Same-snapshot resumption bindings do not match the verified repository, snapshot, and selection identity",
        )
    return SourceIdentitySnapshot(
        pool=source.pool,
        pool_guid=source.pool_guid,
        dataset=original_dataset,
        mountpoint=source.mountpoint,
        mount_id=mount_id,
        mount_root=selected_entry.mount_root,
        mountpoint_ino=int(approval["staging_root_ino"]),
        st_dev=int(approval["staging_st_dev"]),
        selection_sha256=selection_sha256,
        resolved_paths=tuple(resolved_paths),
        entry_identities=tuple(entry_identities),
        view_mode=source.view_mode,
        snapshot_name=approval["original_snapshot_name"],
        snapshot_guid=original_guid,
        snapshot_creation=original_creation,
        snapshot_age_seconds=snapshot_age_seconds,
        snapshot_retention_exceeded=snapshot_retention_exceeded,
        staging_snapshot_name=approval["staging_snapshot_name"],
        staging_snapshot_guid=staging_guid,
        staging_filesystem_id=filesystem_id,
        policy_generation=policy["policy_generation"],
        approval_scope=scope,
        approval_expires_at=int(approval["expires_at"]),
    )


def publish_approval(
    policy: dict[str, Any],
    *,
    scope: str,
    original_snapshot_name: str,
    original_snapshot_guid: str,
    staging_dataset: str,
    staging_snapshot_name: str,
    staging_snapshot_guid: str,
    staging_live_mountpoint: str,
    expires_at: int | None = None,
    _lock_held: bool = False,
) -> dict[str, Any]:
    _require_root_operator()
    if _lock_held:
        return _publish_approval_locked(
            policy,
            scope=scope,
            original_snapshot_name=original_snapshot_name,
            original_snapshot_guid=original_snapshot_guid,
            staging_dataset=staging_dataset,
            staging_snapshot_name=staging_snapshot_name,
            staging_snapshot_guid=staging_snapshot_guid,
            staging_live_mountpoint=staging_live_mountpoint,
            expires_at=expires_at,
        )
    with _operation_scope(policy, lock_held=False):
        return _publish_approval_locked(
            policy,
            scope=scope,
            original_snapshot_name=original_snapshot_name,
            original_snapshot_guid=original_snapshot_guid,
            staging_dataset=staging_dataset,
            staging_snapshot_name=staging_snapshot_name,
            staging_snapshot_guid=staging_snapshot_guid,
            staging_live_mountpoint=staging_live_mountpoint,
            expires_at=expires_at,
        )


def _publish_approval_locked(
    policy: dict[str, Any],
    *,
    scope: str,
    original_snapshot_name: str,
    original_snapshot_guid: str,
    staging_dataset: str,
    staging_snapshot_name: str,
    staging_snapshot_guid: str,
    staging_live_mountpoint: str,
    expires_at: int | None,
) -> dict[str, Any]:
    _require_root_operator()
    if scope not in ("pilot", "complete"):
        raise BackupError("invalid_approval", "Approval scope is invalid")
    source = _validate_source(policy.get("source"))
    if not isinstance(original_snapshot_name, str) or re.fullmatch(source.snapshot_name_pattern, original_snapshot_name) is None:
        raise BackupError("invalid_approval", "Original snapshot name does not match the configured pattern")
    for name, value in (
        ("original_snapshot_guid", original_snapshot_guid),
        ("staging_snapshot_guid", staging_snapshot_guid),
    ):
        if not isinstance(value, str) or not _GUID.fullmatch(value):
            raise BackupError("invalid_approval", f"{name} must be a decimal ZFS GUID")
    if staging_snapshot_guid == original_snapshot_guid:
        raise BackupError("invalid_approval", "Staging snapshot GUID must be distinct from the original snapshot GUID")
    if not isinstance(staging_snapshot_name, str) or not security.SAFE_SNAPSHOT_NAME.fullmatch(staging_snapshot_name):
        raise BackupError("invalid_approval", "Staging snapshot name is invalid")
    if staging_snapshot_name == original_snapshot_name:
        raise BackupError("invalid_approval", "Staging snapshot name must be distinct from the original snapshot name")
    if (
        not isinstance(staging_dataset, str)
        or not _DATASET_NAME.fullmatch(staging_dataset)
        or _forbidden_pool_or_dataset(staging_dataset)
        or ".." in staging_dataset
        or "//" in staging_dataset
        or staging_dataset.endswith("/")
        or any(part in {"", ".", ".."} for part in staging_dataset.split("/"))
        or not (staging_dataset == source.pool or staging_dataset.startswith(source.pool + "/"))
    ):
        raise BackupError("invalid_approval", "Staging dataset is invalid or outside the declared pool")
    if (
        staging_dataset == source.dataset
        or staging_dataset.startswith(source.dataset + "/")
        or source.dataset.startswith(staging_dataset + "/")
    ):
        raise BackupError("invalid_approval", "Staging dataset must be distinct from the original source dataset")
    trusted_owner = int(policy.get("_trusted_owner", os.geteuid()))
    staging_view = source.staging_views[scope]
    staging_live_mountpoint = _canonical_path(staging_live_mountpoint, "staging live mountpoint", code="invalid_approval")
    _safe_path_ancestors(staging_view, trusted_owner, "Published staging view")
    _safe_path_ancestors(staging_live_mountpoint, trusted_owner, "Staging live mountpoint")
    try:
        view_stat = os.lstat(staging_view)
        live_stat = os.lstat(staging_live_mountpoint)
    except OSError:
        raise BackupError("invalid_approval", "Published staging view or live mountpoint is unavailable") from None
    if stat.S_ISLNK(view_stat.st_mode) or not stat.S_ISDIR(view_stat.st_mode):
        raise BackupError("invalid_approval", "Published staging view must be a non-symlink directory")
    if stat.S_ISLNK(live_stat.st_mode) or not stat.S_ISDIR(live_stat.st_mode):
        raise BackupError("invalid_approval", "Staging live mountpoint must be a non-symlink directory")
    try:
        view_fd = os.open(
            staging_view,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        live_fd = os.open(
            staging_live_mountpoint,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        )
    except OSError:
        with contextlib.suppress(Exception):
            os.close(view_fd)
        raise BackupError("invalid_approval", "Published staging view could not be opened") from None
    try:
        mountinfo_text = Path(MOUNTINFO_PATH).read_text(encoding="utf-8")
        entries = parse_mountinfo(mountinfo_text)
        matching = [entry for entry in entries if entry.mount_point == staging_view]
        if len(matching) != 1:
            raise BackupError("invalid_approval", "Published staging view is not uniquely mounted")
        mounted = matching[0]
        if mounted.fstype != "zfs" or mounted.mount_root != "/":
            raise BackupError("invalid_approval", "Published staging view is not a ZFS dataset snapshot root")
        if "ro" not in mounted.vfs_options or "ro" not in mounted.super_options:
            raise BackupError("invalid_approval", "Published staging view is not read-only")
        expected_source = f"{staging_dataset}@{staging_snapshot_name}"
        if mounted.mount_source != expected_source:
            raise BackupError("invalid_approval", "Published staging view mount does not match the declared staging snapshot")
        nested_prefix = staging_view.rstrip("/") + "/"
        for entry in entries:
            if entry is not mounted and entry.mount_point.startswith(nested_prefix):
                raise BackupError("invalid_approval", "Unexpected nested mount exists beneath the published staging view")
        live_matching = [entry for entry in entries if entry.mount_point == staging_live_mountpoint]
        if len(live_matching) != 1:
            raise BackupError("invalid_approval", "Staging live dataset mountpoint is not uniquely mounted")
        live_entry = live_matching[0]
        if live_entry.fstype != "zfs" or live_entry.mount_root != "/" or live_entry.mount_source != staging_dataset:
            raise BackupError("invalid_approval", "Staging live mountpoint does not match the declared staging dataset")
        try:
            filesystem_id, st_dev, st_ino = security.descriptor_filesystem_identity(view_fd)
        except security.ContractError:
            raise BackupError("invalid_approval", "Staging filesystem identity is unavailable") from None
        try:
            pinned = os.fstat(view_fd)
        except OSError:
            raise BackupError("invalid_approval", "Published staging view descriptor is unavailable") from None
        if pinned.st_dev != st_dev or pinned.st_ino != st_ino or pinned.st_ino != view_stat.st_ino:
            raise BackupError("invalid_approval", "Published staging view changed during publication")
        if _fd_mount_id(view_fd) != mounted.mount_id:
            raise BackupError("invalid_approval", "Published staging view mount identity is inconsistent")
        if _fd_mount_id(live_fd) != live_entry.mount_id:
            raise BackupError("invalid_approval", "Staging live mountpoint descriptor identity is inconsistent")
        _verify_publication_guids(
            policy,
            source.dataset,
            original_snapshot_name,
            original_snapshot_guid,
            staging_dataset,
            staging_snapshot_name,
            staging_snapshot_guid,
            live_fd,
            filesystem_id,
        )
        selection_policy_key = "pilot_selection_file" if scope == "pilot" else "selection_file"
        selection_sha256, _resolved_paths, _identities = _resolve_selection_entries_fd(
            policy[selection_policy_key],
            view_fd,
            staging_view,
            expected_scope=scope,
            validate_tree=True,
            validate_staging_layout=True,
        )
    finally:
        with contextlib.suppress(OSError):
            os.close(view_fd)
        with contextlib.suppress(OSError):
            os.close(live_fd)
    issued_at = int(time.time())
    if expires_at is None:
        expires_at = issued_at + source.snapshot_max_retention_age_seconds
    if expires_at <= issued_at:
        raise BackupError("invalid_approval", "Approval expiry must be in the future")
    approval = {
        "schema_version": security.APPROVAL_SCHEMA_VERSION,
        "scope": scope,
        "policy_generation": policy["policy_generation"],
        "selection_sha256": selection_sha256,
        "original_snapshot_name": original_snapshot_name,
        "original_snapshot_guid": original_snapshot_guid,
        "staging_dataset": staging_dataset,
        "staging_snapshot_name": staging_snapshot_name,
        "staging_snapshot_guid": staging_snapshot_guid,
        "staging_view_path": staging_view,
        "staging_filesystem_id": filesystem_id,
        "staging_st_dev": st_dev,
        "staging_root_ino": st_ino,
        "issued_at": issued_at,
        "expires_at": expires_at,
    }
    try:
        validated = security.validate_approval(approval)
    except security.ContractError:
        raise BackupError("invalid_approval", "Constructed staging approval is invalid") from None
    approval_dir = Path(policy["approval_dir"])
    try:
        dir_stat = os.lstat(approval_dir)
    except OSError:
        raise BackupError("invalid_approval", "Approval directory is unavailable") from None
    if stat.S_ISLNK(dir_stat.st_mode) or not stat.S_ISDIR(dir_stat.st_mode) or dir_stat.st_mode & 0o022:
        raise BackupError("invalid_approval", "Approval directory is unsafe")
    if dir_stat.st_uid != trusted_owner:
        raise BackupError("invalid_approval", "Approval directory ownership is unsafe")
    target = _approval_path(policy, scope)
    if os.path.lexists(target):
        existing = os.lstat(target)
        if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode) or existing.st_nlink != 1:
            raise BackupError("invalid_approval", "Existing staging approval target is unsafe")
        if existing.st_uid != trusted_owner:
            raise BackupError("invalid_approval", "Existing staging approval ownership is unsafe")
    atomic_write(target, json.dumps(validated, indent=2, sort_keys=True) + "\n", 0o640)
    try:
        os.chown(target, dir_stat.st_uid, dir_stat.st_gid)
        os.chmod(target, 0o640)
    except OSError:
        raise BackupError("invalid_approval", "Staging approval ownership could not be applied") from None
    return validated


def _require_root_operator() -> None:
    if os.geteuid() != 0:
        raise BackupError("permission_denied", "Approval publication requires root")


def _verify_managed_launch(policy: dict[str, Any], operation: str, mode: str | None) -> None:
    if os.geteuid() != policy.get("worker_uid"):
        raise BackupError("worker_identity_mismatch", "Effective worker UID does not match the policy worker_uid")
    prefix = policy.get("unit_prefix")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_.@-]+", prefix):
        raise BackupError("managed_launch_required", "Managed unit prefix is unavailable")
    if operation == "backup":
        installed = "pilot-backup" if mode == "pilot" else "backup"
        unit_names = (installed, f"manual-resume-{mode}")
    elif operation == "check":
        unit_names = ("check",)
    else:
        unit_names = (f"manual-{operation}",)
    try:
        cgroups = SELF_CGROUP_PATH.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        raise BackupError("managed_launch_required", "Managed system service cgroup is unavailable") from None
    expected_cgroups = {f"0::/system.slice/{prefix}-{name}.service" for name in unit_names}
    if expected_cgroups.isdisjoint(cgroups):
        raise BackupError("managed_launch_required", "Operation requires its assigned off-site backup system service")


def _validate_managed_config_ownership(config_path: Path, expected_root_uid: int) -> None:
    path = Path(config_path)
    if path.name != "policy.json" or path.parent.name != "current":
        raise BackupError("untrusted_config_layout", "Managed configuration must use the immutable current generation layout")
    config_root = path.parent.parent
    current = path.parent
    try:
        root_stat = os.lstat(config_root)
        current_stat = os.lstat(current)
    except OSError:
        raise BackupError("untrusted_config_layout", "Managed configuration root is unavailable") from None
    if (
        stat.S_ISLNK(root_stat.st_mode)
        or not stat.S_ISDIR(root_stat.st_mode)
        or root_stat.st_uid != expected_root_uid
        or root_stat.st_mode & 0o022
    ):
        raise BackupError("untrusted_config_layout", "Managed configuration root ownership or permissions are unsafe")
    if not stat.S_ISLNK(current_stat.st_mode) or current_stat.st_uid != expected_root_uid:
        raise BackupError("untrusted_config_layout", "Managed configuration pointer ownership is unsafe")
    try:
        target = os.readlink(current)
    except OSError:
        raise BackupError("untrusted_config_layout", "Managed configuration pointer is unreadable") from None
    match = re.fullmatch(r"generations/([0-9a-f]{32,64})", target)
    if match is None:
        raise BackupError("untrusted_config_layout", "Managed configuration pointer target is invalid")
    marker_path = config_root / ".publication-incomplete"
    if os.path.lexists(marker_path):
        raise BackupError(
            "configuration_publication_incomplete",
            "Managed configuration publication is incomplete; refusing operation",
        )
    generations = config_root / "generations"
    generation_dir = config_root / target
    try:
        generations_stat = os.lstat(generations)
        generation_stat = os.lstat(generation_dir)
    except OSError:
        raise BackupError("untrusted_config_layout", "Managed configuration generation is unavailable") from None
    for label, directory_stat in (("generations", generations_stat), ("generation", generation_stat)):
        if (
            stat.S_ISLNK(directory_stat.st_mode)
            or not stat.S_ISDIR(directory_stat.st_mode)
            or directory_stat.st_uid != expected_root_uid
            or directory_stat.st_mode & 0o022
        ):
            raise BackupError("untrusted_config_layout", f"Managed configuration {label} ownership or permissions are unsafe")


def _safe_path_ancestors(path_value: str | Path, trusted_owner: int, label: str) -> None:
    path = Path(path_value)
    current = Path("/")
    for part in path.parts[1:-1]:
        current = current / part
        try:
            current_stat = os.lstat(current)
        except OSError:
            raise BackupError("invalid_approval", f"{label} ancestor is unavailable") from None
        if stat.S_ISLNK(current_stat.st_mode) or not stat.S_ISDIR(current_stat.st_mode):
            raise BackupError("invalid_approval", f"{label} path contains an unsafe ancestor")
        if current_stat.st_uid not in {0, trusted_owner}:
            raise BackupError("invalid_approval", f"{label} ancestor ownership is unsafe")
        if current_stat.st_mode & 0o022 and not (current_stat.st_uid == 0 and current_stat.st_mode & stat.S_ISVTX):
            raise BackupError("invalid_approval", f"{label} ancestor permissions are unsafe")


def _snapshot_reference_filesystem_identity(live_fd: int, snapshot_name: str) -> str:
    parent_fd = live_fd
    opened: list[int] = []
    try:
        for component in (".zfs", "snapshot"):
            try:
                child_fd = os.open(
                    component,
                    os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=parent_fd,
                )
            except OSError:
                raise BackupError("invalid_approval", "Staging snapshot reference path is unavailable") from None
            opened.append(child_fd)
            parent_fd = child_fd
        try:
            child_fd = os.open(
                snapshot_name,
                os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=parent_fd,
            )
        except OSError:
            raise BackupError("invalid_approval", "Staging snapshot reference path is unavailable") from None
        opened.append(child_fd)
        try:
            child_stat = os.fstat(child_fd)
        except OSError:
            raise BackupError("invalid_approval", "Staging snapshot reference path is unavailable") from None
        if not stat.S_ISDIR(child_stat.st_mode) or stat.S_ISLNK(child_stat.st_mode):
            raise BackupError("invalid_approval", "Staging snapshot reference path is unavailable")
        try:
            filesystem_id, _st_dev, _st_ino = security.descriptor_filesystem_identity(child_fd)
        except security.ContractError:
            raise BackupError("invalid_approval", "Staging snapshot reference filesystem identity is unavailable") from None
        return filesystem_id
    finally:
        for fd in reversed(opened):
            with contextlib.suppress(OSError):
                os.close(fd)


def _publication_snapshot_guid(policy: dict[str, Any], dataset: str, snapshot: str) -> str:
    binary = Path(policy["zfs_path"])
    _safe_path_ancestors(binary, 0, "Publication metadata binary")
    try:
        binary_stat = binary.lstat()
        if not stat.S_ISREG(binary_stat.st_mode) or binary_stat.st_uid != 0 or binary_stat.st_mode & 0o022:
            raise BackupError("invalid_approval", "Publication metadata binary is unsafe")
        output = execute(
            [str(binary), "get", "-H", "-p", "-o", "value", "guid", f"{dataset}@{snapshot}"],
            timeout=_metadata_timeout(policy),
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
        )
        guid = output.decode("ascii").removesuffix("\n")
    except (OSError, UnicodeError, CommandFailure, CommandTimeout):
        raise BackupError("invalid_approval", "Could not verify publication snapshot GUID") from None
    if not _GUID.fullmatch(guid):
        raise BackupError("invalid_approval", "Publication snapshot GUID is invalid")
    return guid


def _verify_publication_guids(
    policy: dict[str, Any],
    original_dataset: str,
    original_name: str,
    original_guid: str,
    staging_dataset: str,
    staging_name: str,
    staging_guid: str,
    live_fd: int,
    filesystem_id: str,
) -> None:
    if _publication_snapshot_guid(policy, original_dataset, original_name) != original_guid:
        raise BackupError("invalid_approval", "Original snapshot GUID does not match the approved snapshot")
    if (
        _publication_snapshot_guid(policy, staging_dataset, staging_name) != staging_guid
        or _snapshot_reference_filesystem_identity(live_fd, staging_name) != filesystem_id
        or _publication_snapshot_guid(policy, staging_dataset, staging_name) != staging_guid
    ):
        raise BackupError("invalid_approval", "Pinned staging view does not match the approved snapshot GUID and filesystem")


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
            getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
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


def _unlink_file_and_fsync(path: Path) -> bool:
    path = Path(path)
    try:
        os.unlink(path)
    except FileNotFoundError:
        return False
    except OSError:
        raise BackupError("write_failed", "Could not remove persistent state file") from None
    try:
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        raise BackupError("write_failed", "Could not synchronize persistent state directory") from None
    return True


def _read_proc_text(path: Path, *, max_bytes: int = 65536) -> str | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(16384, max_bytes + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            os.close(descriptor)
    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        return None


def _parse_proc_stat_starttime(text: str | None) -> int | None:
    if not isinstance(text, str):
        return None
    closing = text.rfind(")")
    if closing < 0 or closing + 1 >= len(text) or text[closing + 1] != " ":
        return None
    fields = text[closing + 2 :].split()
    if len(fields) <= 19:
        return None
    starttime = fields[19]
    if not re.fullmatch(r"[0-9]{1,20}", starttime):
        return None
    return int(starttime)


def _read_self_proc_starttime() -> int:
    for candidate in (SELF_PROC_ROOT / "self" / "stat", SELF_STAT_PATH):
        parsed = _parse_proc_stat_starttime(_read_proc_text(candidate))
        if parsed is not None:
            return parsed
    raise BackupError("proc_identity_unavailable", "Own process start time is unavailable")


def _normalize_cgroup_path(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw.startswith("/"):
        return None
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    return "/" + "/".join(parts) if parts else "/"


def _parse_cgroup_path(text: str | None) -> str | None:
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        hierarchy, first_separator, remainder = line.partition(":")
        if not first_separator:
            continue
        controllers, second_separator, raw_path = remainder.partition(":")
        if not second_separator:
            continue
        if hierarchy == "0" and controllers == "":
            return _normalize_cgroup_path(raw_path)
    return None


def _read_current_cgroup_path() -> str:
    cgroup_path = _parse_cgroup_path(_read_proc_text(SELF_CGROUP_PATH))
    if cgroup_path is None:
        raise BackupError("cgroup_identity_unavailable", "Current worker cgroup identity is unavailable")
    return cgroup_path


def _managed_unit_prefix(policy: dict[str, Any]) -> str:
    prefix = policy.get("unit_prefix")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_.@-]+", prefix):
        raise BackupError("managed_launch_required", "Managed unit prefix is unavailable")
    return prefix


def _is_managed_worker_cgroup(cgroup_path: str, prefix: str) -> bool:
    parts = [part for part in cgroup_path.split("/") if part]
    for index, part in enumerate(parts[1:], start=1):
        if parts[index - 1] != "system.slice":
            continue
        if part.startswith(prefix + "-") and part.endswith(".service") and len(part) > len(prefix) + len("-.service"):
            return True
    return False


def _read_boot_id() -> str | None:
    boot_id_path = SELF_PROC_ROOT / "sys" / "kernel" / "random" / "boot_id"
    text = _read_proc_text(boot_id_path, max_bytes=256)
    if text is None:
        return None
    boot_id = text.strip()
    if not boot_id or len(boot_id) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in boot_id):
        return None
    return boot_id


def _load_active_operation_lease(policy: dict[str, Any]) -> dict[str, Any] | None:
    path = _active_operation_path(policy)
    try:
        file_stat = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise BackupError("active_operation_corrupt", "Active operation record is unreadable") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise BackupError("active_operation_corrupt", "Active operation record must be a regular non-symlink file")
    try:
        text = _read_regular_file_text(
            path,
            "Active operation record",
            code="active_operation_corrupt",
            max_bytes=65536,
        )
        data = security.strict_json_loads(text.encode("utf-8"), max_bytes=65536)
    except (BackupError, security.ContractError):
        raise BackupError("active_operation_corrupt", "Active operation record is malformed or unreadable") from None
    required_keys = {
        "schema_version",
        "operation",
        "run_id",
        "pid",
        "proc_starttime",
        "cgroup_path",
        "unit_name",
        "started_at",
    }
    if not isinstance(data, dict) or not required_keys <= set(data) or set(data) - (required_keys | {"boot_id"}):
        raise BackupError("active_operation_corrupt", "Active operation record contains an invalid structure")
    if isinstance(data["schema_version"], bool) or data["schema_version"] != 1:
        raise BackupError("active_operation_corrupt", "Active operation record schema is unsupported")
    if data["operation"] not in LOCKED_OPERATION_NAMES:
        raise BackupError("active_operation_corrupt", "Active operation record operation is invalid")
    if not isinstance(data["run_id"], str) or not re.fullmatch(r"[0-9a-f]{32}", data["run_id"]):
        raise BackupError("active_operation_corrupt", "Active operation record run identifier is invalid")
    for key in ("pid", "proc_starttime", "started_at"):
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise BackupError("active_operation_corrupt", "Active operation record contains an invalid numeric field")
    if data["pid"] == 0:
        raise BackupError("active_operation_corrupt", "Active operation record process identifier is invalid")
    if not isinstance(data["cgroup_path"], str) or _normalize_cgroup_path(data["cgroup_path"]) != data["cgroup_path"]:
        raise BackupError("active_operation_corrupt", "Active operation record cgroup path is invalid")
    if not isinstance(data["unit_name"], str) or not data["unit_name"]:
        raise BackupError("active_operation_corrupt", "Active operation record unit name is invalid")
    if "boot_id" in data and (
        not isinstance(data["boot_id"], str)
        or not data["boot_id"]
        or len(data["boot_id"]) > 128
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in data["boot_id"])
    ):
        raise BackupError("active_operation_corrupt", "Active operation record boot identifier is invalid")
    return data


def _write_active_operation_lease(policy: dict[str, Any], operation: str, run_id: str) -> None:
    cgroup_path = _read_current_cgroup_path()
    lease: dict[str, Any] = {
        "schema_version": 1,
        "operation": operation,
        "run_id": run_id,
        "pid": os.getpid(),
        "proc_starttime": _read_self_proc_starttime(),
        "cgroup_path": cgroup_path,
        "unit_name": cgroup_path.rsplit("/", 1)[-1] or cgroup_path,
        "started_at": int(time.time()),
    }
    boot_id = _read_boot_id()
    if boot_id is not None:
        lease["boot_id"] = boot_id
    atomic_write_json(_active_operation_path(policy), lease, 0o600)


def _remove_active_operation(policy: dict[str, Any], expected_run_id: str) -> bool:
    with _shutdown_critical_section():
        return _remove_active_operation_impl(policy, expected_run_id)


def _remove_active_operation_impl(policy: dict[str, Any], expected_run_id: str) -> bool:
    path = _active_operation_path(policy)
    try:
        file_stat = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        raise BackupError("active_operation_corrupt", "Active operation record is unreadable") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise BackupError("active_operation_corrupt", "Active operation record must be a regular non-symlink file")
    try:
        text = _read_regular_file_text(
            path,
            "Active operation record",
            code="active_operation_corrupt",
            max_bytes=65536,
        )
        data = security.strict_json_loads(text.encode("utf-8"), max_bytes=65536)
    except (BackupError, security.ContractError):
        raise BackupError("active_operation_corrupt", "Active operation record is malformed or unreadable") from None
    if not isinstance(data, dict) or data.get("run_id") != expected_run_id:
        return False
    return _unlink_file_and_fsync(path)


def _cleanup_temp_directory(directory: Path, predicate) -> bool:
    try:
        directory_stat = os.lstat(directory)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return False
    if stat.S_ISLNK(directory_stat.st_mode) or not stat.S_ISDIR(directory_stat.st_mode):
        return False
    try:
        directory_fd = os.open(
            directory,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
        )
    except OSError:
        return False
    removed = False
    try:
        for name in os.listdir(directory_fd):
            if not predicate(name):
                continue
            try:
                entry_stat = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                raise BackupError("write_failed", "Could not inspect an orphaned private temporary file") from None
            if not stat.S_ISREG(entry_stat.st_mode):
                continue
            try:
                os.unlink(name, dir_fd=directory_fd)
            except FileNotFoundError:
                continue
            except OSError:
                raise BackupError("write_failed", "Could not remove an orphaned private temporary file") from None
            removed = True
        if removed:
            with contextlib.suppress(OSError):
                os.fsync(directory_fd)
    finally:
        with contextlib.suppress(OSError):
            os.close(directory_fd)
    return removed


def _cleanup_orphan_private_temp_files(policy: dict[str, Any]) -> bool:
    removed = False

    def ephemeral_predicate(name: str) -> bool:
        return name.startswith("paths-") or name.startswith("include-")

    state_atomic_prefixes = (
        ".recovery_state.json.",
        ".repository_identity.json.",
        ".pending_promotion.json.",
        ".active_operation.json.",
    )

    def state_predicate(name: str) -> bool:
        return ephemeral_predicate(name) or name.startswith(state_atomic_prefixes)

    def receipt_predicate(name: str) -> bool:
        return name.startswith(".") and ".json." in name

    metrics_name = Path(policy["metrics_file"]).name

    def metrics_predicate(name: str) -> bool:
        return name.startswith(f".{metrics_name}.")

    for directory, predicate in (
        (Path(policy["runtime_dir"]), ephemeral_predicate),
        (_state_dir(policy), state_predicate),
        (_receipts_dir(policy), receipt_predicate),
        (Path(policy["metrics_file"]).parent, metrics_predicate),
    ):
        if _cleanup_temp_directory(directory, predicate):
            removed = True
    return removed


def _verify_cgroup_cleanup(policy: dict[str, Any], active_lease: dict[str, Any] | None) -> None:
    current_cgroup = _read_current_cgroup_path()
    prefix = _managed_unit_prefix(policy)
    lease_cgroup = active_lease["cgroup_path"] if active_lease is not None else None
    lease_pid = active_lease["pid"] if active_lease is not None else None
    lease_starttime = active_lease["proc_starttime"] if active_lease is not None else None
    lease_boot_id = active_lease.get("boot_id") if active_lease is not None else None
    current_boot_id = _read_boot_id() if lease_boot_id else None
    same_boot = not (lease_boot_id and current_boot_id and lease_boot_id != current_boot_id)
    try:
        entries = os.listdir(SELF_PROC_ROOT)
    except OSError:
        raise BackupError("proc_scan_failed", "Process table is unavailable for cgroup cleanup verification") from None
    effective_uid = os.geteuid()
    current_pid = os.getpid()
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == current_pid:
            continue
        pid_directory = SELF_PROC_ROOT / entry
        try:
            directory_stat = os.stat(pid_directory, follow_symlinks=False)
        except (FileNotFoundError, ProcessLookupError, PermissionError, NotADirectoryError):
            continue
        except OSError:
            continue
        if not stat.S_ISDIR(directory_stat.st_mode) or directory_stat.st_uid != effective_uid:
            continue
        cgroup_path = _parse_cgroup_path(_read_proc_text(pid_directory / "cgroup"))
        if cgroup_path is not None and cgroup_path == current_cgroup:
            raise BackupError(
                "lingering_cgroup_processes",
                "Refusing operation while another process remains in the current worker cgroup",
            )
        if lease_cgroup is not None and cgroup_path is not None and cgroup_path == lease_cgroup:
            raise BackupError(
                "lingering_cgroup_processes",
                "Refusing operation while another process remains in a previously recorded operation cgroup",
            )
        if cgroup_path is not None and _is_managed_worker_cgroup(cgroup_path, prefix):
            raise BackupError(
                "lingering_cgroup_processes",
                "Refusing operation while another process remains in a managed worker unit cgroup",
            )
        if same_boot and lease_pid == pid and lease_starttime is not None:
            proc_starttime = _parse_proc_stat_starttime(_read_proc_text(pid_directory / "stat"))
            if proc_starttime is not None and proc_starttime == lease_starttime:
                raise BackupError(
                    "lingering_cgroup_processes",
                    "Refusing operation while the previously recorded operation process is still running",
                )


def _reconcile_stale_state_and_temps(
    policy: dict[str, Any],
    operation: str,
    active_lease: dict[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    try:
        state = load_recovery_state(policy)
    except BackupError:
        if operation == "init":
            raise BackupError(
                "existing_recovery_state_present",
                "persistent recovery state is corrupt or unreadable; refusing initialization",
            ) from None
        raise
    changed = False
    affected: set[str] = set()
    for tracked_operation in OPERATIONS:
        if state["in_progress"].get(tracked_operation) == 1:
            affected.add(tracked_operation)
    if active_lease is not None and active_lease["operation"] in OPERATIONS:
        affected.add(active_lease["operation"])
    for tracked_operation in sorted(affected):
        if state["in_progress"].get(tracked_operation) != 0:
            state["in_progress"][tracked_operation] = 0
            changed = True
        if state["operation_failed"].get(tracked_operation) != 1:
            state["operation_failed"][tracked_operation] = 1
            changed = True
        if state["last_run_success"].get(tracked_operation) != 0:
            state["last_run_success"][tracked_operation] = 0
            changed = True
    if active_lease is not None and _unlink_file_and_fsync(_active_operation_path(policy)):
        changed = True
    if _cleanup_orphan_private_temp_files(policy):
        changed = True
    return state, changed


_PENDING_PROMOTION_KEYS = {
    "schema_version",
    "run_id",
    "mode",
    "repository_id",
    "candidate_id",
    "started_at",
    "total_bytes_processed",
    "data_added_bytes",
    "selection_sha256",
    "resolved_paths",
    "view_mode",
    "snapshot_guid",
    "snapshot_creation",
    "staging_snapshot_guid",
    "staging_snapshot_name",
    "staging_filesystem_id",
    "policy_generation",
    "approval_scope",
    "resumed_snapshot_continuation",
    "resumed_snapshot_guid",
    "source_identity",
    "promotion_deadline_epoch",
    "recorded_at",
}
_PENDING_SOURCE_IDENTITY_KEYS = {
    "pool",
    "pool_guid",
    "dataset",
    "mountpoint",
    "mount_id",
    "view_mode",
    "snapshot_name",
    "snapshot_guid",
    "snapshot_creation",
    "staging_snapshot_name",
    "staging_snapshot_guid",
    "staging_filesystem_id",
    "policy_generation",
    "approval_scope",
}


def _pending_int(value: Any, *, minimum: int = 0) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= minimum


def _load_pending_promotion(policy: dict[str, Any]) -> dict[str, Any] | None:
    path = _pending_promotion_path(policy)
    try:
        file_stat = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise BackupError("promotion_recovery_failed", "Pending promotion record is unreadable") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise BackupError("promotion_recovery_failed", "Pending promotion record must be a regular non-symlink file")
    try:
        text = _read_regular_file_text(
            path,
            "Pending promotion record",
            code="promotion_recovery_failed",
            max_bytes=256 * 1024,
        )
        data = security.strict_json_loads(text.encode("utf-8"), max_bytes=256 * 1024)
    except (BackupError, security.ContractError):
        raise BackupError("promotion_recovery_failed", "Pending promotion record is malformed or unreadable") from None
    if not isinstance(data, dict) or set(data) != _PENDING_PROMOTION_KEYS:
        raise BackupError("promotion_recovery_failed", "Pending promotion record has an invalid structure")
    if not _pending_int(data["schema_version"]) or data["schema_version"] != 1:
        raise BackupError("promotion_recovery_failed", "Pending promotion record schema is unsupported")
    if not isinstance(data["run_id"], str) or not re.fullmatch(r"[0-9a-f]{32}", data["run_id"]):
        raise BackupError("promotion_recovery_failed", "Pending promotion run identifier is invalid")
    if data["mode"] not in ("pilot", "complete"):
        raise BackupError("promotion_recovery_failed", "Pending promotion mode is invalid")
    for key in ("repository_id", "candidate_id", "selection_sha256", "policy_generation"):
        if not isinstance(data[key], str) or not _HEX64.fullmatch(data[key]):
            raise BackupError("promotion_recovery_failed", "Pending promotion identifier is invalid")
    if data["repository_id"] != policy.get("expected_repository_id"):
        raise BackupError(
            "promotion_recovery_failed",
            "Pending promotion repository identity does not match the configured repository",
        )
    if data["approval_scope"] not in ("pilot", "complete") or data["approval_scope"] != data["mode"]:
        raise BackupError("promotion_recovery_failed", "Pending promotion approval scope is invalid")
    if data["view_mode"] != "snapshot_view":
        raise BackupError("promotion_recovery_failed", "Pending promotion view mode is invalid")
    if not _pending_int(data["started_at"]) or not _pending_int(data["recorded_at"]):
        raise BackupError("promotion_recovery_failed", "Pending promotion timestamps are invalid")
    if not _pending_int(data["total_bytes_processed"]) or not _pending_int(data["data_added_bytes"]):
        raise BackupError("promotion_recovery_failed", "Pending promotion byte counters are invalid")
    resolved_paths = data["resolved_paths"]
    if not isinstance(resolved_paths, list) or not resolved_paths:
        raise BackupError("promotion_recovery_failed", "Pending promotion resolved paths are invalid")
    for path_value in resolved_paths:
        _canonical_path(path_value, "pending promotion resolved path", code="promotion_recovery_failed")
    if len(resolved_paths) != len(set(resolved_paths)):
        raise BackupError("promotion_recovery_failed", "Pending promotion resolved paths are not unique")
    snapshot_guid = data["snapshot_guid"]
    if snapshot_guid is not None and (not isinstance(snapshot_guid, str) or not _GUID.fullmatch(snapshot_guid)):
        raise BackupError("promotion_recovery_failed", "Pending promotion snapshot GUID is invalid")
    snapshot_creation = data["snapshot_creation"]
    if snapshot_creation is not None and not _pending_int(snapshot_creation):
        raise BackupError("promotion_recovery_failed", "Pending promotion snapshot creation time is invalid")
    for key in ("staging_snapshot_guid",):
        if not isinstance(data[key], str) or not _GUID.fullmatch(data[key]):
            raise BackupError("promotion_recovery_failed", "Pending promotion staging snapshot GUID is invalid")
    for key in ("staging_snapshot_name", "staging_filesystem_id"):
        if not isinstance(data[key], str) or not data[key] or any(ord(ch) < 32 or ord(ch) == 127 for ch in data[key]):
            raise BackupError("promotion_recovery_failed", "Pending promotion staging metadata is invalid")
    resumed_continuation = data["resumed_snapshot_continuation"]
    resumed_guid = data["resumed_snapshot_guid"]
    if not isinstance(resumed_continuation, bool):
        raise BackupError("promotion_recovery_failed", "Pending promotion resumption flag is invalid")
    if resumed_continuation:
        if not isinstance(resumed_guid, str) or not _GUID.fullmatch(resumed_guid):
            raise BackupError("promotion_recovery_failed", "Pending promotion resumed snapshot GUID is invalid")
    elif resumed_guid is not None:
        raise BackupError("promotion_recovery_failed", "Pending promotion resumed snapshot GUID is inconsistent")
    deadline = data["promotion_deadline_epoch"]
    if isinstance(deadline, bool) or not isinstance(deadline, (int, float)) or not math.isfinite(float(deadline)) or deadline <= 0:
        raise BackupError("promotion_recovery_failed", "Pending promotion deadline is invalid")
    source_identity = data["source_identity"]
    if not isinstance(source_identity, dict) or set(source_identity) != _PENDING_SOURCE_IDENTITY_KEYS:
        raise BackupError("promotion_recovery_failed", "Pending promotion source identity is invalid")
    for key in (
        "pool",
        "pool_guid",
        "dataset",
        "mountpoint",
        "view_mode",
        "snapshot_name",
        "staging_snapshot_name",
        "staging_snapshot_guid",
        "staging_filesystem_id",
        "policy_generation",
        "approval_scope",
    ):
        if not isinstance(source_identity[key], str) or not source_identity[key]:
            raise BackupError("promotion_recovery_failed", "Pending promotion source identity is invalid")
    if not _pending_int(source_identity["mount_id"]):
        raise BackupError("promotion_recovery_failed", "Pending promotion source identity is invalid")
    if source_identity["snapshot_guid"] is not None and (
        not isinstance(source_identity["snapshot_guid"], str) or not _GUID.fullmatch(source_identity["snapshot_guid"])
    ):
        raise BackupError("promotion_recovery_failed", "Pending promotion source identity is invalid")
    if source_identity["snapshot_creation"] is not None and not _pending_int(source_identity["snapshot_creation"]):
        raise BackupError("promotion_recovery_failed", "Pending promotion source identity is invalid")
    return data


def _classify_pending_promotion_snapshots(
    snapshots: list[dict[str, Any]],
    pending: dict[str, Any],
) -> tuple[str, str | None]:
    if len(snapshots) == 0:
        return "absent", None
    if len(snapshots) != 1:
        return "ambiguous", None
    snapshot = snapshots[0]
    tags = set(_snapshot_tags(snapshot))
    mode = pending["mode"]
    required_tags = {
        "offsite-backup",
        f"mode:{mode}",
        f"run:{pending['run_id']}",
        f"selection:{pending['selection_sha256'][:16]}",
    }
    if pending["snapshot_guid"] is not None:
        required_tags.add(f"zfs-snap-guid:{pending['snapshot_guid']}")
    if not required_tags <= tags:
        return "ambiguous", None
    expected_paths = tuple(pending["resolved_paths"])
    try:
        _require_exact_snapshot_paths(
            snapshot,
            expected_paths,
            "promotion_recovery_failed",
            "Pending promotion snapshot paths do not match the recorded selection",
        )
    except BackupError:
        return "ambiguous", None
    state_tags = {tag for tag in tags if tag.startswith("state:")}
    has_candidate = "candidate" in tags
    if state_tags == {f"state:{mode}"} and not has_candidate:
        if "original" in snapshot and snapshot["original"] != pending["candidate_id"]:
            return "ambiguous", None
        return "promoted", str(snapshot["id"])
    if has_candidate and not state_tags:
        if snapshot.get("id") != pending["candidate_id"]:
            return "ambiguous", None
        return "candidate", None
    return "ambiguous", None


def _finalize_pending_promotion_success(
    policy: dict[str, Any],
    pending: dict[str, Any],
    promoted_id: str,
) -> None:
    completed_at = int(time.time())
    run_id = pending["run_id"]
    mode = pending["mode"]
    receipt_relative = f"state/receipts/{run_id}.json"
    receipt = {
        "schema_version": 1,
        "operation": "backup",
        "mode": mode,
        "selection_scope": mode,
        "run_id": run_id,
        "repository_id": pending["repository_id"],
        "snapshot_id": promoted_id,
        "started_at": pending["started_at"],
        "completed_at": completed_at,
        "duration_seconds": max(0, completed_at - pending["started_at"]),
        "total_bytes_processed": pending["total_bytes_processed"],
        "data_added_bytes": pending["data_added_bytes"],
        "selection_sha256": pending["selection_sha256"],
        "view_mode": pending["view_mode"],
        "snapshot_guid": pending["snapshot_guid"],
        "snapshot_creation": pending["snapshot_creation"],
        "staging_snapshot_guid": pending["staging_snapshot_guid"],
        "staging_snapshot_name": pending["staging_snapshot_name"],
        "staging_filesystem_id": pending["staging_filesystem_id"],
        "policy_generation": pending["policy_generation"],
        "approval_scope": pending["approval_scope"],
        "resumed_snapshot_continuation": pending["resumed_snapshot_continuation"],
        "resumed_snapshot_guid": pending["resumed_snapshot_guid"],
        "source_identity": pending["source_identity"],
    }
    try:
        state = load_recovery_state(policy)
    except BackupError:
        raise BackupError(
            "promotion_recovery_failed",
            "Persistent recovery state is unreadable during promotion recovery",
        ) from None
    atomic_write_json(_receipts_dir(policy) / f"{run_id}.json", receipt, 0o600)
    _apply_backup_success(
        state,
        mode,
        promoted_id,
        run_id,
        completed_at,
        receipt_relative,
        pending["total_bytes_processed"],
        pending["data_added_bytes"],
    )
    state["in_progress"]["backup"] = 0
    state["operation_failed"]["backup"] = 0
    state["last_run_success"]["backup"] = 1
    _persist_state_and_metrics(policy, state)
    _unlink_file_and_fsync(_pending_promotion_path(policy))


def _finalize_pending_promotion_absent(
    policy: dict[str, Any],
    pending: dict[str, Any],
    *,
    candidate_exists: bool,
) -> None:
    try:
        state = load_recovery_state(policy)
    except BackupError:
        raise BackupError(
            "promotion_recovery_failed",
            "Persistent recovery state is unreadable during promotion recovery",
        ) from None
    if pending["mode"] == "complete" or candidate_exists:
        state["partial_backup_detected"] = 1
    state["in_progress"]["backup"] = 0
    state["operation_failed"]["backup"] = 1
    state["last_run_success"]["backup"] = 0
    _persist_state_and_metrics(policy, state)
    _unlink_file_and_fsync(_pending_promotion_path(policy))


def _recover_pending_promotion(policy: dict[str, Any], budget: OperationBudget) -> bool:
    pending = _load_pending_promotion(policy)
    if pending is None:
        return False
    try:
        repo_config = require_expected_repository(policy, not_after=budget.child_deadline)
        if repo_config["id"] != pending["repository_id"]:
            raise BackupError(
                "promotion_recovery_failed",
                "Pending promotion repository identity does not match the live repository",
            )
        snapshots = _query_snapshots(
            policy,
            "--tag",
            f"run:{pending['run_id']}",
            not_after=budget.child_deadline,
        )
        classification, promoted_id = _classify_pending_promotion_snapshots(snapshots, pending)
    except TerminationRequested:
        raise
    except BackupError as error:
        if error.code == "promotion_recovery_failed":
            raise
        raise BackupError(
            "promotion_recovery_failed",
            "Pending promotion could not be verified against the repository",
        ) from None
    except Exception:
        raise BackupError(
            "promotion_recovery_failed",
            "Pending promotion could not be verified against the repository",
        ) from None
    if classification == "promoted":
        if promoted_id is None:
            raise BackupError("promotion_recovery_failed", "Pending promotion snapshot identifier is unavailable")
        _finalize_pending_promotion_success(policy, pending, promoted_id)
        return True
    if classification == "absent":
        _finalize_pending_promotion_absent(policy, pending, candidate_exists=False)
        return True
    if classification == "candidate":
        _finalize_pending_promotion_absent(policy, pending, candidate_exists=True)
        return True
    raise BackupError("promotion_recovery_failed", "Pending promotion remote repository state is ambiguous")


@dataclasses.dataclass
class LockedOperationContext:
    operation: str
    run_id: str
    budget: OperationBudget


def _operation_timeout_seconds(policy: dict[str, Any], operation: str) -> int:
    if operation == "backup":
        return int(policy["backup_timeout_seconds"])
    if operation == "check":
        return int(policy["check_timeout_seconds"])
    if operation in ("restore", "restore_verify"):
        return int(policy["restore_timeout_seconds"])
    if operation == "init":
        return min(int(policy["backup_timeout_seconds"]), max(int(policy["probe_timeout_seconds"]), 120))
    raise BackupError("invalid_operation", "Unsupported off-site backup operation")


@contextlib.contextmanager
def _admitting_locked_operation(policy: dict[str, Any], operation: str):
    budget = OperationBudget.start(operation, _operation_timeout_seconds(policy, operation))
    active_lease = _load_active_operation_lease(policy)
    _verify_cgroup_cleanup(policy, active_lease)
    if operation == "init":
        if os.path.lexists(_pending_promotion_path(policy)):
            raise BackupError("promotion_recovery_failed", "Pending promotion state blocks initialization")
        state, changed = _reconcile_stale_state_and_temps(policy, operation, active_lease)
        _ensure_state_layout(policy)
        if changed:
            _persist_state_and_metrics(policy, state)
        budget.require_remaining()
        run_id = uuid.uuid4().hex
        _write_active_operation_lease(policy, operation, run_id)
        try:
            yield LockedOperationContext(operation=operation, run_id=run_id, budget=budget)
        finally:
            with _shutdown_critical_section():
                _remove_active_operation(policy, run_id)
        return
    state, changed = _reconcile_stale_state_and_temps(policy, operation, active_lease)
    _ensure_state_layout(policy)
    if changed:
        _persist_state_and_metrics(policy, state)
    budget.require_remaining()
    run_id = uuid.uuid4().hex
    _write_active_operation_lease(policy, operation, run_id)
    try:
        if os.path.lexists(_pending_promotion_path(policy)):
            _recover_pending_promotion(policy, budget)
        budget.require_remaining()
        yield LockedOperationContext(operation=operation, run_id=run_id, budget=budget)
    finally:
        with _shutdown_critical_section():
            _remove_active_operation(policy, run_id)


def _verify_source_identity_budgeted(
    policy: dict[str, Any],
    budget: OperationBudget,
    **kwargs: Any,
) -> SourceIdentitySnapshot:
    try:
        return verify_source_identity(policy, **kwargs)
    except BackupError:
        if budget.child_remaining() <= 0.05 or time.monotonic() >= budget.child_deadline - 0.05:
            raise BackupError("operation_timeout", "Source verification exceeded the operation deadline") from None
        raise


def _budgeted_run_restic(
    policy: dict[str, Any],
    budget: OperationBudget,
    *args: str,
    timeout: int | float,
    additional_not_after: float | None = None,
    watchdog: Any = None,
    watchdog_interval: int | float | None = None,
) -> bytes:
    command_timeout, command_not_after = budget.command_window(
        timeout,
        additional_not_after=additional_not_after,
    )
    kwargs: dict[str, Any] = {}
    if watchdog is not None or watchdog_interval is not None:
        kwargs = {"watchdog": watchdog, "watchdog_interval": watchdog_interval}
    try:
        return run_restic(
            policy,
            *args,
            timeout=command_timeout,
            not_after=command_not_after,
            **kwargs,
        )
    except CommandTimeout:
        operation_limited = additional_not_after is None or budget.child_deadline <= additional_not_after
        if operation_limited and (budget.child_remaining() <= 0.05 or time.monotonic() >= budget.child_deadline - 0.05):
            raise BackupError("operation_timeout", "Operation exceeded its bounded monotonic deadline") from None
        raise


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
    with _shutdown_critical_section():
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


def _query_snapshots(
    policy: dict[str, Any],
    *selector: str,
    not_after: float | None = None,
) -> list[dict[str, Any]]:
    timeout = _metadata_timeout(policy)
    command_timeout, command_not_after = _budgeted_timeout_window(not_after, timeout)
    kwargs: dict[str, Any] = {}
    if command_not_after is not None:
        kwargs["not_after"] = command_not_after
    try:
        output = run_restic(policy, "snapshots", "--json", *selector, timeout=command_timeout, **kwargs)
    except CommandTimeout:
        if not_after is not None and (time.monotonic() >= not_after - 0.05 or command_timeout < float(timeout)):
            raise BackupError("operation_timeout", "Operation exceeded its bounded monotonic deadline") from None
        raise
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
    *,
    not_after: float | None = None,
) -> None:
    items = _query_snapshots(policy, candidate_id, not_after=not_after)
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
    *,
    not_after: float | None = None,
) -> str:
    items = _query_snapshots(policy, "--tag", f"state:{mode},run:{run_id}", not_after=not_after)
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
        snapshot.staging_snapshot_name,
        snapshot.staging_snapshot_guid,
        snapshot.staging_filesystem_id,
        snapshot.policy_generation,
        snapshot.approval_scope,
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
    with _admitting_locked_operation(policy, "backup") as admission:
        budget = admission.budget
        run_id = admission.run_id
        _ensure_state_layout(policy)
        state = load_recovery_state(policy)
        started_at = int(time.time())
        paths_file: Path | None = None
        pin_fd: int | None = None
        primary_failure: BaseException | None = None
        pending_written = False
        state["in_progress"]["backup"] = 1
        state["last_attempt"]["backup"] = started_at
        try:
            _persist_state_and_metrics(policy, state)
            budget.require_remaining()
            mountpoint = policy["source"]["mountpoint"]
            try:
                pin_fd = os.open(
                    mountpoint,
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                )
            except OSError:
                raise BackupError("source_identity_failed", "Could not pin the approved source view") from None
            pre_identity = _verify_source_identity_budgeted(
                policy,
                budget,
                selection_file=selection_file,
                expected_scope=mode,
                approval_scope=mode,
                stage="pre",
                pin_fd=pin_fd,
                resume_approval=resume_approval,
                observation_not_after=budget.child_deadline,
            )
            budget.require_remaining()
            repository_config = require_expected_repository(policy, not_after=budget.child_deadline)
            repository_id = str(repository_config["id"])
            if resume_approval is not None and (
                resume_approval.repository_id != policy["expected_repository_id"] or resume_approval.repository_id != repository_id
            ):
                raise BackupError(
                    "resume_binding_mismatch",
                    "Same-snapshot resumption repository binding does not match the verified repository identity",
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

            retention_expires = (
                pre_identity.snapshot_creation + source.snapshot_max_retention_age_seconds
                if pre_identity.snapshot_creation is not None
                else pre_identity.approval_expires_at
            )
            validity_end = min(pre_identity.approval_expires_at, retention_expires)
            validity_error = "snapshot_retention_exceeded" if retention_expires <= pre_identity.approval_expires_at else "approval_stale"
            # Initiate the existing graceful stop early enough to allow its full cleanup window.
            upload_started = time.monotonic()
            stop_headroom = _stop_headroom_seconds()
            validity_remaining = validity_end - time.time() - stop_headroom
            if validity_remaining <= 0:
                raise BackupError(validity_error, "Source validity window cannot accommodate backup and graceful stop")
            budget.require_child_window()
            backup_timeout = int(policy["backup_timeout_seconds"])
            validity_stop_at = upload_started + min(float(backup_timeout), validity_remaining)
            operation_stop_at = budget.child_deadline
            upload_stop_at = min(validity_stop_at, operation_stop_at)
            upload_timeout = upload_stop_at - upload_started
            if upload_timeout <= 0:
                raise BackupError("operation_timeout", "Backup deadline cannot accommodate graceful stop")
            last_observation = pre_identity

            def monitor_mid_backup() -> None:
                nonlocal last_observation
                # Use an independently opened descriptor so this read can finish safely after
                # the upload supervisor has stopped the child and closed its own descriptor.
                try:
                    runtime_identity = verify_source_identity(
                        policy,
                        selection_file=selection_file,
                        expected_scope=mode,
                        approval_scope=mode,
                        stage="monitor",
                        validate_selection=False,
                        observation_not_after=upload_stop_at,
                    )
                except BackupError:
                    if budget.child_remaining() <= 0.05 or time.monotonic() >= budget.child_deadline - 0.05:
                        raise BackupError(
                            "operation_timeout",
                            "Off-site backup exceeded its bounded monotonic deadline",
                        ) from None
                    raise
                last_observation = runtime_identity
                if runtime_identity.snapshot_retention_exceeded:
                    raise BackupError(
                        "snapshot_retention_exceeded",
                        "Source snapshot exceeded retention limit during backup; stopping gracefully without promotion",
                    )
                if _immutable_source_identity(runtime_identity) != _immutable_source_identity(pre_identity):
                    raise BackupError("source_changed", "Source identity changed during upload; stopping gracefully without promotion")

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
                    timeout=upload_timeout,
                    watchdog=monitor_mid_backup,
                    watchdog_interval=source.capacity_check_interval_seconds,
                    not_after=upload_stop_at,
                )
            except CommandTimeout:
                if operation_stop_at <= validity_stop_at and (
                    budget.child_remaining() <= 0.05 or time.monotonic() >= operation_stop_at - 0.05
                ):
                    raise BackupError("operation_timeout", "Off-site backup exceeded its bounded monotonic deadline") from None
                if upload_timeout < float(backup_timeout):
                    raise BackupError(validity_error, "Backup stopped within the source validity window") from None
                raise
            except CommandFailure as error:
                if error.returncode == 3:
                    state["partial_backup_detected"] = 1
                    raise BackupError("partial_backup", "Restic exited with status 3 (partial backup); failing closed") from None
                raise
            finally:
                # Only the supervising thread writes state. Discard any later observation result.
                observed = last_observation
                state["source_snapshot_age_seconds"] = int(observed.snapshot_age_seconds or 0)
                state["source_snapshot_retention_exceeded"] = int(observed.snapshot_retention_exceeded)
            candidate_id, total_bytes, added_bytes = _parse_backup_output(output)
            budget.require_child_window()
            try:
                post_identity = _verify_source_identity_budgeted(
                    policy,
                    budget,
                    selection_file=selection_file,
                    expected_scope=mode,
                    approval_scope=mode,
                    stage="post",
                    pin_fd=pin_fd,
                    observation_not_after=budget.child_deadline,
                )
            except BackupError as error:
                if error.code == "snapshot_retention_exceeded" and pre_identity.snapshot_creation is not None:
                    state["source_snapshot_age_seconds"] = max(0, int(time.time()) - pre_identity.snapshot_creation)
                    state["source_snapshot_retention_exceeded"] = 1
                raise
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
                not_after=budget.child_deadline,
            )
            budget.require_child_window()
            try:
                promotion_identity = _verify_source_identity_budgeted(
                    policy,
                    budget,
                    selection_file=selection_file,
                    expected_scope=mode,
                    approval_scope=mode,
                    stage="post",
                    pin_fd=pin_fd,
                    validate_selection=False,
                    observation_not_after=budget.child_deadline,
                )
            except BackupError as error:
                if error.code == "snapshot_retention_exceeded" and pre_identity.snapshot_creation is not None:
                    state["source_snapshot_age_seconds"] = max(0, int(time.time()) - pre_identity.snapshot_creation)
                    state["source_snapshot_retention_exceeded"] = 1
                raise
            state["source_snapshot_age_seconds"] = int(promotion_identity.snapshot_age_seconds or 0)
            state["source_snapshot_retention_exceeded"] = int(promotion_identity.snapshot_retention_exceeded)
            if _immutable_source_identity(promotion_identity) != _immutable_source_identity(pre_identity):
                raise BackupError(
                    "source_changed",
                    "Source identity changed before promotion; candidate snapshot was not promoted",
                )
            promotion_deadline_epoch = min(
                float(promotion_identity.approval_expires_at),
                float(pre_identity.snapshot_creation + source.snapshot_max_retention_age_seconds)
                if pre_identity.snapshot_creation is not None
                else float(promotion_identity.approval_expires_at),
            )
            promotion_remaining = promotion_deadline_epoch - time.time()
            if promotion_remaining <= 0:
                if pre_identity.snapshot_creation is not None and time.time() >= float(
                    pre_identity.snapshot_creation + source.snapshot_max_retention_age_seconds
                ):
                    state["source_snapshot_age_seconds"] = max(0, int(time.time()) - pre_identity.snapshot_creation)
                    state["source_snapshot_retention_exceeded"] = 1
                    raise BackupError(
                        "snapshot_retention_exceeded",
                        "Source snapshot retention expired before final promotion; refusing to promote",
                    )
                raise BackupError("approval_stale", "Staging approval expired before final promotion; refusing to promote")
            budget.require_child_window()
            source_identity_payload = {
                "pool": pre_identity.pool,
                "pool_guid": pre_identity.pool_guid,
                "dataset": pre_identity.dataset,
                "mountpoint": pre_identity.mountpoint,
                "mount_id": pre_identity.mount_id,
                "view_mode": pre_identity.view_mode,
                "snapshot_name": pre_identity.snapshot_name,
                "snapshot_guid": pre_identity.snapshot_guid,
                "snapshot_creation": pre_identity.snapshot_creation,
                "staging_snapshot_name": pre_identity.staging_snapshot_name,
                "staging_snapshot_guid": pre_identity.staging_snapshot_guid,
                "staging_filesystem_id": pre_identity.staging_filesystem_id,
                "policy_generation": pre_identity.policy_generation,
                "approval_scope": pre_identity.approval_scope,
            }
            pending_promotion = {
                "schema_version": 1,
                "run_id": run_id,
                "mode": mode,
                "repository_id": repository_id,
                "candidate_id": candidate_id,
                "started_at": started_at,
                "total_bytes_processed": total_bytes,
                "data_added_bytes": added_bytes,
                "selection_sha256": pre_identity.selection_sha256,
                "resolved_paths": list(pre_identity.resolved_paths),
                "view_mode": pre_identity.view_mode,
                "snapshot_guid": pre_identity.snapshot_guid,
                "snapshot_creation": pre_identity.snapshot_creation,
                "staging_snapshot_guid": pre_identity.staging_snapshot_guid,
                "staging_snapshot_name": pre_identity.staging_snapshot_name,
                "staging_filesystem_id": pre_identity.staging_filesystem_id,
                "policy_generation": pre_identity.policy_generation,
                "approval_scope": pre_identity.approval_scope,
                "resumed_snapshot_continuation": resume_approval is not None,
                "resumed_snapshot_guid": (resume_approval.snapshot_guid if resume_approval is not None else None),
                "source_identity": source_identity_payload,
                "promotion_deadline_epoch": promotion_deadline_epoch,
                "recorded_at": int(time.time()),
            }
            if os.path.lexists(_pending_promotion_path(policy)):
                raise BackupError("promotion_recovery_failed", "Pending promotion record already exists before promotion")
            _raise_if_termination_requested()
            atomic_write_json(_pending_promotion_path(policy), pending_promotion, 0o600)
            pending_written = True
            tag_timeout, tag_not_after = budget.command_window(
                float(_metadata_timeout(policy)),
                additional_not_after=time.monotonic() + promotion_remaining,
            )
            _raise_if_termination_requested()
            try:
                run_restic(
                    policy,
                    "tag",
                    "--add",
                    f"state:{mode}",
                    "--remove",
                    "candidate",
                    candidate_id,
                    timeout=tag_timeout,
                    not_after=tag_not_after,
                )
            except CommandTimeout:
                if budget.child_remaining() <= 0.05 or time.monotonic() >= budget.child_deadline - 0.05:
                    raise BackupError(
                        "operation_timeout", "Off-site backup exceeded its bounded monotonic deadline during promotion"
                    ) from None
                raise
            if time.time() >= promotion_deadline_epoch:
                if pre_identity.snapshot_creation is not None and time.time() >= float(
                    pre_identity.snapshot_creation + source.snapshot_max_retention_age_seconds
                ):
                    state["source_snapshot_age_seconds"] = max(0, int(time.time()) - pre_identity.snapshot_creation)
                    state["source_snapshot_retention_exceeded"] = 1
                    raise BackupError(
                        "snapshot_retention_exceeded",
                        "Source snapshot retention expired during final promotion",
                    )
                raise BackupError("approval_stale", "Staging approval expired during final promotion")
            budget.require_remaining()
            _raise_if_termination_requested()
            promoted_id = _query_promoted_snapshot(
                policy,
                mode,
                run_id,
                pre_identity.resolved_paths,
                pre_identity.selection_sha256,
                pre_identity.snapshot_guid,
                not_after=budget.child_deadline,
            )
            budget.require_remaining()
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
                "staging_snapshot_guid": pre_identity.staging_snapshot_guid,
                "staging_snapshot_name": pre_identity.staging_snapshot_name,
                "staging_filesystem_id": pre_identity.staging_filesystem_id,
                "policy_generation": pre_identity.policy_generation,
                "approval_scope": pre_identity.approval_scope,
                "resumed_snapshot_continuation": resume_approval is not None,
                "resumed_snapshot_guid": (resume_approval.snapshot_guid if resume_approval is not None else None),
                "source_identity": source_identity_payload,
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
            with _shutdown_critical_section():
                if paths_file is not None:
                    with contextlib.suppress(OSError):
                        paths_file.unlink()
                if pin_fd is not None:
                    with contextlib.suppress(OSError):
                        os.close(pin_fd)
                state["in_progress"]["backup"] = 0
                state["last_duration"]["backup"] = max(0, int(time.time()) - started_at)
                _persist_final_state(policy, state, primary_failure)
                if primary_failure is None and pending_written:
                    _unlink_file_and_fsync(_pending_promotion_path(policy))


def check(policy: dict[str, Any], *, _lock_held: bool = False) -> None:
    with _operation_scope(policy, lock_held=_lock_held):
        return _check_locked(policy)


def _check_locked(policy: dict[str, Any]) -> None:
    with _admitting_locked_operation(policy, "check") as admission:
        budget = admission.budget
        _ensure_state_layout(policy)
        state = load_recovery_state(policy)
        started_at = int(time.time())
        primary_failure: BaseException | None = None
        state["in_progress"]["check"] = 1
        state["last_attempt"]["check"] = started_at
        try:
            _persist_state_and_metrics(policy, state)
            budget.require_remaining()
            require_expected_repository(policy, not_after=budget.child_deadline)
            subset = str(policy["check_read_data_subset"])
            check_arguments = ["check"]
            if subset:
                check_arguments.extend(["--read-data-subset", subset])
            _budgeted_run_restic(
                policy,
                budget,
                *check_arguments,
                timeout=int(policy["check_timeout_seconds"]),
            )
            budget.require_remaining()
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
            with _shutdown_critical_section():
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
    with _admitting_locked_operation(policy, "init") as admission:
        budget = admission.budget
        _ensure_state_layout(policy)
        budget.require_remaining()
        try:
            existing_config = probe_repository(policy, allow_retry=False, not_after=budget.child_deadline)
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
            budget.require_remaining()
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
        lsf_timeout, lsf_not_after = budget.command_window(int(policy["probe_timeout_seconds"]))
        try:
            listing = execute(
                lsf_argv,
                timeout=lsf_timeout,
                env=clean_environment(policy),
                not_after=lsf_not_after,
            )
        except CommandTimeout:
            if budget.child_remaining() <= 0.05 or time.monotonic() >= budget.child_deadline - 0.05:
                raise BackupError("operation_timeout", "Repository initialization exceeded its bounded monotonic deadline") from None
            raise BackupError(
                "target_not_verified_empty",
                "could not positively confirm empty target directory; refusing initialization",
            ) from None
        except (CommandFailure, subprocess.TimeoutExpired):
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
        budget.require_child_window()
        try:
            _budgeted_run_restic(policy, budget, "init", timeout=init_timeout)
        except CommandFailure as error:
            raise BackupError("repository_init_failed", f"Repository initialization failed with status {error.returncode}") from None
        except (CommandTimeout, subprocess.TimeoutExpired):
            raise BackupError("repository_init_failed", "Repository initialization timed out") from None
        budget.require_remaining()
        try:
            initialized_config = probe_repository(policy, allow_retry=False, not_after=budget.child_deadline)
        except (CommandFailure, CommandTimeout, subprocess.TimeoutExpired):
            raise BackupError("repository_init_unverified", "Repository initialization could not be verified") from None
        budget.require_remaining()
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
    staging_views = source.get("staging_views", {})
    roots.extend(path for path in staging_views.values() if isinstance(path, str))
    for key in (
        "repository_file",
        "password_file",
        "selection_file",
        "pilot_selection_file",
        "rclone_config_file",
        "metrics_file",
        "lock_file",
        "probe_socket",
    ):
        value = policy.get(key)
        if isinstance(value, str):
            roots.append(value)
            roots.append(str(Path(value).parent))
    for key in ("state_dir", "cache_dir", "runtime_dir", "approval_dir", "worker_root_dir", "_config_root"):
        value = policy.get(key)
        if isinstance(value, str):
            roots.append(value)
    unique_roots: list[str] = []
    for root in roots:
        if root not in unique_roots:
            unique_roots.append(root)
    return unique_roots


def _validate_restore_target(policy: dict[str, Any], target: Any, *, owner_uid: int | None = None) -> str:
    owner_uid = os.geteuid() if owner_uid is None else owner_uid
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
        or parent_stat.st_uid != owner_uid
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
    if final_stat.st_uid != owner_uid:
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


def _validate_restore_bind(policy: dict[str, Any], target: str, expected_manifest: str | None = None) -> None:
    target_path = Path(_canonical_path(target, "restore target", code="invalid_restore_target"))
    parent = target_path.parent
    if parent == Path("/") or any(_paths_overlap(str(parent), path) for path in _protected_restore_roots(policy)):
        raise BackupError("invalid_restore_target", "Restore bind parent overlaps a protected path")
    try:
        _safe_path_ancestors(parent, MANAGED_ROOT_UID, "Restore bind parent")
        anchor = parent.parent.lstat()
    except (OSError, BackupError):
        raise BackupError("invalid_restore_target", "Restore bind parent lacks trusted host ancestors") from None
    if anchor.st_uid != MANAGED_ROOT_UID or anchor.st_mode & 0o022:
        raise BackupError("invalid_restore_target", "Restore bind parent requires a root-owned, non-writable host anchor")
    _validate_restore_target(policy, target, owner_uid=policy["worker_uid"])
    if expected_manifest is not None:
        _validate_restore_manifest_bind(policy, expected_manifest)


def _validate_restore_manifest_bind(policy: dict[str, Any], manifest: str) -> None:
    code = "invalid_expected_manifest"
    manifest_path = Path(_canonical_path(manifest, "Expected manifest", code=code))
    if any(_paths_overlap(str(manifest_path), path) for path in _protected_restore_roots(policy)):
        raise BackupError(code, "Expected manifest overlaps a protected path")
    try:
        _safe_path_ancestors(manifest_path, MANAGED_ROOT_UID, "Expected manifest")
        anchor = manifest_path.parent.lstat()
    except (OSError, BackupError):
        raise BackupError(code, "Expected manifest lacks trusted host ancestors") from None
    if anchor.st_uid != MANAGED_ROOT_UID or anchor.st_mode & 0o022:
        raise BackupError(code, "Expected manifest requires a root-owned, non-writable host parent")
    try:
        before = manifest_path.lstat()
        # Inspect the inode without reading the private manifest or opening a special device.
        descriptor = os.open(manifest_path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            pinned = os.fstat(descriptor)
        finally:
            os.close(descriptor)
    except OSError:
        raise BackupError(code, "Expected manifest is unavailable on the host") from None
    if (
        (pinned.st_dev, pinned.st_ino) != (before.st_dev, before.st_ino)
        or not stat.S_ISREG(pinned.st_mode)
        or pinned.st_nlink != 1
        or pinned.st_uid not in {MANAGED_ROOT_UID, policy["worker_uid"]}
        or pinned.st_mode & 0o027
    ):
        raise BackupError(code, "Expected manifest must be a private, single-link regular file with trusted ownership")


def _require_promoted_snapshot(
    policy: dict[str, Any],
    snapshot_id: str,
    *,
    not_after: float | None = None,
) -> tuple[str, dict[str, Any]]:
    validated_snapshot = _require_snapshot_id(snapshot_id)
    items = _query_snapshots(policy, validated_snapshot, not_after=not_after)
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
    with _admitting_locked_operation(policy, "restore") as admission:
        budget = admission.budget
        budget.require_remaining()
        require_expected_repository(policy, not_after=budget.child_deadline)
        _ensure_state_layout(policy)
        _require_promoted_snapshot(policy, validated_snapshot, not_after=budget.child_deadline)
        budget.require_child_window()
        source_mountpoint = policy["source"]["mountpoint"]
        _budgeted_run_restic(
            policy,
            budget,
            "restore",
            f"{validated_snapshot}:{source_mountpoint}",
            "--target",
            target_value,
            "--verify",
            "--exclude-xattr",
            "security.selinux",
            timeout=int(policy["restore_timeout_seconds"]),
        )
        budget.require_remaining()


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


def _sha256_file(path: Path, *, deadline: float | None = None) -> str:
    digest = hashlib.sha256()
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as handle:
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    raise BackupError("operation_timeout", "Restore verification exceeded its bounded monotonic deadline")
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except BackupError:
        raise
    except OSError:
        raise BackupError("restore_verification_failed", "Could not read a restored file") from None
    return digest.hexdigest()


def _inspect_restored_tree(
    target: Path,
    expected_manifest: dict[str, str] | None,
    *,
    deadline: float | None = None,
) -> tuple[int, int]:
    seen: set[str] = set()
    file_count = 0
    byte_count = 0

    def walk_error(_error: OSError) -> None:
        raise BackupError("restore_verification_failed", "Could not inspect restored files")

    try:
        for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False, onerror=walk_error):
            if deadline is not None and time.monotonic() >= deadline:
                raise BackupError("operation_timeout", "Restore verification exceeded its bounded monotonic deadline")
            base = Path(dirpath)
            for name in [*dirnames, *filenames]:
                if deadline is not None and time.monotonic() >= deadline:
                    raise BackupError("operation_timeout", "Restore verification exceeded its bounded monotonic deadline")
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
                        if _sha256_file(child, deadline=deadline) != expected_digest:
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
    with _admitting_locked_operation(policy, "restore_verify") as admission:
        budget = admission.budget
        run_id = admission.run_id
        _ensure_state_layout(policy)
        state = load_recovery_state(policy)
        started_at = int(time.time())
        primary_failure: BaseException | None = None
        include_file: Path | None = None
        state["in_progress"]["restore_verify"] = 1
        state["last_attempt"]["restore_verify"] = started_at
        try:
            _persist_state_and_metrics(policy, state)
            budget.require_remaining()
            validated_snapshot = _require_snapshot_id(snapshot_id)
            target_value = _validate_restore_target(policy, target)
            manifest = load_expected_manifest(expected_manifest)
            if not manifest:
                raise BackupError(
                    "manifest_required",
                    "Restore verification requires a non-empty expected manifest",
                )
            require_expected_repository(policy, not_after=budget.child_deadline)
            repository_id = policy["expected_repository_id"]
            snapshot_state, _snapshot = _require_promoted_snapshot(
                policy,
                validated_snapshot,
                not_after=budget.child_deadline,
            )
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
            _budgeted_run_restic(
                policy,
                budget,
                *restore_arguments,
                timeout=int(policy["restore_timeout_seconds"]),
            )
            file_count, byte_count = _inspect_restored_tree(
                Path(target_value),
                manifest,
                deadline=budget.deadline_monotonic,
            )
            budget.require_remaining()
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
            with _shutdown_critical_section():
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

    restore_preflight_parser = subparsers.add_parser("validate-restore-bind")
    restore_preflight_parser.add_argument("--target", required=True)
    restore_preflight_parser.add_argument("--generation", required=True)
    restore_preflight_parser.add_argument("--expected-manifest")

    approval_parser = subparsers.add_parser("publish-approval")
    approval_parser.add_argument("--scope", choices=("pilot", "complete"), required=True)
    approval_parser.add_argument("--original-snapshot-name", required=True)
    approval_parser.add_argument("--original-snapshot-guid", required=True)
    approval_parser.add_argument("--staging-dataset", required=True)
    approval_parser.add_argument("--staging-snapshot-name", required=True)
    approval_parser.add_argument("--staging-snapshot-guid", required=True)
    approval_parser.add_argument("--staging-live-mountpoint", required=True)
    approval_parser.add_argument("--expires-at", type=int, default=None)

    return parser


def _handle_termination_signal(_signum: int, _frame: Any) -> None:
    state = _SHUTDOWN_STATE
    state.signal_count += 1
    state.termination_requested = True
    if state.critical_depth > 0 or state.interruption_raised:
        return
    state.interruption_raised = True
    raise TerminationRequested()


def main(argv: list[str] | None = None) -> int:
    _reset_shutdown_state()
    parser = _build_parser()
    args = parser.parse_args(argv)
    previous_handler: Any = None
    try:
        previous_handler = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle_termination_signal)
    except (ValueError, OSError):
        previous_handler = None
    try:
        config_path = Path(args.config)
        if args.operation in {"publish-approval", "validate-restore-bind"}:
            _require_root_operator()
            if config_path != MANAGED_CONFIG_PATH:
                raise BackupError("untrusted_config_path", "Publication requires the fixed managed configuration path")
            _validate_managed_config_ownership(config_path, MANAGED_ROOT_UID)
            lock_file, lock_wait_seconds = _read_lock_bootstrap(
                config_path,
                require_layout=True,
                required_files={"policy.json"},
            )
            with _operation_lock_file(lock_file, lock_wait_seconds):
                policy = load_policy(
                    config_path,
                    require_layout=True,
                    required_files=_required_generation_files(args.operation),
                    resolve_generation_paths=True,
                )
                if policy.get("_trusted_owner") != MANAGED_ROOT_UID:
                    raise BackupError("untrusted_config_layout", "Managed configuration ownership does not match the trusted root")
                if Path(policy["lock_file"]) != lock_file:
                    raise BackupError("lock_failed", "Host-local operation lock path changed during validation")
                if args.operation == "validate-restore-bind":
                    if args.generation != policy["policy_generation"]:
                        raise BackupError("policy_generation_mismatch", "Restore launch and active generation differ")
                    _validate_restore_bind(policy, args.target, args.expected_manifest)
                    return 0
                approval = publish_approval(
                    policy,
                    scope=args.scope,
                    original_snapshot_name=args.original_snapshot_name,
                    original_snapshot_guid=args.original_snapshot_guid,
                    staging_dataset=args.staging_dataset,
                    staging_snapshot_name=args.staging_snapshot_name,
                    staging_snapshot_guid=args.staging_snapshot_guid,
                    staging_live_mountpoint=args.staging_live_mountpoint,
                    expires_at=args.expires_at,
                    _lock_held=True,
                )
                print(
                    f"OFFSITE_BACKUP_RESULT=APPROVAL_PUBLISHED SCOPE={approval['scope']} POLICY_GENERATION={approval['policy_generation']}"
                )
                return 0
        if config_path != MANAGED_CONFIG_PATH:
            raise BackupError("untrusted_config_path", "Operation requires the fixed managed configuration path")
        _validate_managed_config_ownership(config_path, MANAGED_ROOT_UID)
        lock_file, lock_wait_seconds = _read_lock_bootstrap(
            config_path,
            require_layout=True,
            required_files={"policy.json"},
        )
        with _operation_lock_file(lock_file, lock_wait_seconds):
            policy = load_policy(
                config_path,
                require_layout=True,
                required_files=_required_generation_files(args.operation),
                resolve_generation_paths=True,
            )
            if policy.get("_trusted_owner") != MANAGED_ROOT_UID:
                raise BackupError("untrusted_config_layout", "Managed configuration ownership does not match the trusted root")
            if Path(policy["lock_file"]) != lock_file:
                raise BackupError("lock_failed", "Host-local operation lock path changed during validation")
            verify_worker_confinement(policy)
            _verify_managed_launch(policy, args.operation, getattr(args, "mode", None))
            verify_policy_generation_admission(policy)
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
