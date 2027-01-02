"""Shared strict contracts for off-site backup approvals and metadata probe frames."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

HEX64 = re.compile(r"[0-9a-f]{64}")
GUID = re.compile(r"[0-9]{1,20}")
CANONICAL_PATH = re.compile(r"/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+")
POOL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
DATASET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,254}")
SAFE_SNAPSHOT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,254}")
FILESYSTEM_ID = re.compile(r"[0-9a-f]{8}:[0-9a-f]{8}:[0-9a-f]{8}")
PROBE_ERROR = "metadata_probe_protocol_error"

APPROVAL_SCHEMA_VERSION = 1
PROBE_SCHEMA_VERSION = 1
PROBE_SCOPES = ("pilot", "complete")
PROBE_OPERATIONS = ("pool_status", "snapshot_identity")
PROBE_TARGET_KINDS = ("original", "staging")
PROBE_MAX_REQUEST_BYTES = 2048
PROBE_MAX_REPLY_BYTES = 4096

APPROVAL_KEYS = frozenset(
    {
        "schema_version",
        "scope",
        "policy_generation",
        "selection_sha256",
        "original_snapshot_name",
        "original_snapshot_guid",
        "staging_dataset",
        "staging_snapshot_name",
        "staging_snapshot_guid",
        "staging_view_path",
        "staging_filesystem_id",
        "staging_st_dev",
        "staging_root_ino",
        "issued_at",
        "expires_at",
    }
)

REQUEST_COMMON_KEYS = frozenset({"schema_version", "nonce", "operation", "policy_generation", "scope", "target"})
POOL_TARGET_KEYS = frozenset({"pool"})
SNAPSHOT_TARGET_KEYS = frozenset({"dataset", "snapshot", "kind"})

REPLY_COMMON_KEYS = frozenset({"schema_version", "operation", "nonce", "policy_generation", "scope", "target"})
POOL_REPLY_KEYS = REPLY_COMMON_KEYS | frozenset({"pool", "pool_guid", "health", "capacity_percent", "free_bytes"})
SNAPSHOT_REPLY_KEYS = REPLY_COMMON_KEYS | frozenset({"dataset", "snapshot", "kind", "snapshot_type", "snapshot_guid", "creation"})

# OpenZFS 2.4.5 registers ZFS ioctls directly as the ioctl request number.
# Derived from libzfs calls made by the two fixed metadata getters:
#   zpool list -H -p -o name,guid,health,cap,free <pool>
#   zfs get -H -p -o property,value type,guid,creation <dataset>@<snapshot>
# ZFS_IOC_POOL_CONFIGS, ZFS_IOC_POOL_STATS, ZFS_IOC_OBJSET_STATS,
# ZFS_IOC_POOL_GET_PROPS, and ZFS_IOC_OBJSET_RECVD_PROPS are read-only
# metadata requests.  No mutating, send/receive, clone, hold, destroy, scrub,
# sync, property-setting, or delegation ioctl is included.
OPENZFS_IOCTL_ALLOWLIST = (
    0x5A04,  # ZFS_IOC_POOL_CONFIGS
    0x5A05,  # ZFS_IOC_POOL_STATS
    0x5A12,  # ZFS_IOC_OBJSET_STATS
    0x5A27,  # ZFS_IOC_POOL_GET_PROPS
    0x5A33,  # ZFS_IOC_OBJSET_RECVD_PROPS
)


class ContractError(ValueError):
    pass


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ContractError("duplicate JSON object field")
        result[key] = value
    return result


def strict_json_loads(data: bytes | str, *, max_bytes: int | None = None) -> Any:
    if isinstance(data, bytes):
        if max_bytes is not None and len(data) > max_bytes:
            raise ContractError("JSON frame exceeds size limit")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ContractError("JSON frame is not UTF-8") from None
    else:
        if max_bytes is not None and len(data.encode("utf-8")) > max_bytes:
            raise ContractError("JSON frame exceeds size limit")
        text = data
    try:
        return json.loads(text, object_pairs_hook=_strict_object_pairs)
    except ContractError:
        raise
    except (json.JSONDecodeError, ValueError):
        raise ContractError("JSON frame is invalid") from None


def _require_exact_keys(value: Any, expected: frozenset[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError("JSON value must be an object")
    keys = set(value)
    if keys != expected:
        raise ContractError("JSON object fields are missing or unknown")
    return value


def _require_str(value: Any, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ContractError(f"{label} is invalid")
    return value


def _require_int(value: Any, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ContractError(f"{label} is invalid")
    return value


def _validate_canonical_path(value: Any, label: str) -> str:
    path = _require_str(value, CANONICAL_PATH, label)
    if any(part in {".", ".."} for part in path.split("/")):
        raise ContractError(f"{label} is invalid")
    return path


def validate_approval(value: Any) -> dict[str, Any]:
    data = _require_exact_keys(value, APPROVAL_KEYS)
    if isinstance(data["schema_version"], bool) or data["schema_version"] != APPROVAL_SCHEMA_VERSION:
        raise ContractError("approval schema version is invalid")
    if data["scope"] not in PROBE_SCOPES:
        raise ContractError("approval scope is invalid")
    _require_str(data["policy_generation"], HEX64, "approval policy generation")
    _require_str(data["selection_sha256"], HEX64, "approval selection digest")
    _require_str(data["original_snapshot_name"], SAFE_SNAPSHOT_NAME, "approval original snapshot name")
    _require_str(data["original_snapshot_guid"], GUID, "approval original snapshot GUID")
    dataset = _require_str(data["staging_dataset"], DATASET_NAME, "approval staging dataset")
    if ".." in dataset or "//" in dataset or dataset.endswith("/") or any(part in {".", "..", ""} for part in dataset.split("/")):
        raise ContractError("approval staging dataset is invalid")
    _require_str(data["staging_snapshot_name"], SAFE_SNAPSHOT_NAME, "approval staging snapshot name")
    _require_str(data["staging_snapshot_guid"], GUID, "approval staging snapshot GUID")
    if data["staging_snapshot_guid"] == data["original_snapshot_guid"]:
        raise ContractError("approval staging snapshot GUID must be distinct from the original snapshot GUID")
    _validate_canonical_path(data["staging_view_path"], "approval staging view path")
    _require_str(data["staging_filesystem_id"], FILESYSTEM_ID, "approval staging filesystem ID")
    _require_int(data["staging_st_dev"], "approval staging device", 0, 2**64 - 1)
    _require_int(data["staging_root_ino"], "approval staging root inode", 1, 2**64 - 1)
    issued_at = _require_int(data["issued_at"], "approval issue time", 0, 2**63 - 1)
    expires_at = _require_int(data["expires_at"], "approval expiry time", 0, 2**63 - 1)
    if expires_at <= issued_at:
        raise ContractError("approval expiry is invalid")
    return data


def validate_probe_request(value: Any) -> dict[str, Any]:
    data = _require_exact_keys(value, REQUEST_COMMON_KEYS)
    if isinstance(data["schema_version"], bool) or data["schema_version"] != PROBE_SCHEMA_VERSION:
        raise ContractError("metadata probe request schema version is invalid")
    _require_str(data["nonce"], HEX64, "metadata probe nonce")
    if data["operation"] not in PROBE_OPERATIONS:
        raise ContractError("metadata probe operation is invalid")
    _require_str(data["policy_generation"], HEX64, "metadata probe policy generation")
    if data["scope"] not in PROBE_SCOPES:
        raise ContractError("metadata probe scope is invalid")
    if data["operation"] == "pool_status":
        target = _require_exact_keys(data["target"], POOL_TARGET_KEYS)
        _require_str(target["pool"], POOL_NAME, "metadata probe pool target")
    else:
        target = _require_exact_keys(data["target"], SNAPSHOT_TARGET_KEYS)
        _require_str(target["dataset"], DATASET_NAME, "metadata probe dataset target")
        _require_str(target["snapshot"], SAFE_SNAPSHOT_NAME, "metadata probe snapshot target")
        if target["kind"] not in PROBE_TARGET_KINDS:
            raise ContractError("metadata probe snapshot target kind is invalid")
    return data


def validate_probe_reply(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError("metadata probe reply is invalid")
    operation = value.get("operation")
    if operation not in PROBE_OPERATIONS:
        raise ContractError("metadata probe reply operation is invalid")
    data = _require_exact_keys(value, POOL_REPLY_KEYS if operation == "pool_status" else SNAPSHOT_REPLY_KEYS)
    if isinstance(data["schema_version"], bool) or data["schema_version"] != PROBE_SCHEMA_VERSION:
        raise ContractError("metadata probe reply schema version is invalid")
    _require_str(data["nonce"], HEX64, "metadata probe reply nonce")
    _require_str(data["policy_generation"], HEX64, "metadata probe reply policy generation")
    if data["scope"] not in PROBE_SCOPES:
        raise ContractError("metadata probe reply scope is invalid")
    if operation == "pool_status":
        target = _require_exact_keys(data["target"], POOL_TARGET_KEYS)
        _require_str(target["pool"], POOL_NAME, "metadata probe reply target pool")
        _require_str(data["pool"], POOL_NAME, "metadata probe reply pool")
        _require_str(data["pool_guid"], GUID, "metadata probe reply pool GUID")
        _require_str(data["health"], re.compile(r"[A-Z_]{1,32}"), "metadata probe reply health")
        _require_int(data["capacity_percent"], "metadata probe reply capacity", 0, 100)
        _require_int(data["free_bytes"], "metadata probe reply free bytes", 0, 2**63 - 1)
    else:
        target = _require_exact_keys(data["target"], SNAPSHOT_TARGET_KEYS)
        _require_str(target["dataset"], DATASET_NAME, "metadata probe reply target dataset")
        _require_str(target["snapshot"], SAFE_SNAPSHOT_NAME, "metadata probe reply target snapshot")
        if target["kind"] not in PROBE_TARGET_KINDS:
            raise ContractError("metadata probe reply target kind is invalid")
        _require_str(data["dataset"], DATASET_NAME, "metadata probe reply dataset")
        _require_str(data["snapshot"], SAFE_SNAPSHOT_NAME, "metadata probe reply snapshot")
        if data["kind"] not in PROBE_TARGET_KINDS:
            raise ContractError("metadata probe reply source kind is invalid")
        if data["snapshot_type"] != "snapshot":
            raise ContractError("metadata probe reply object is not a snapshot")
        _require_str(data["snapshot_guid"], GUID, "metadata probe reply snapshot GUID")
        _require_int(data["creation"], "metadata probe reply creation time", 1, 2**63 - 1)
    return data


class _Statfs(ctypes.Structure):
    _fields_ = [
        ("f_type", ctypes.c_long),
        ("f_bsize", ctypes.c_long),
        ("f_blocks", ctypes.c_ulong),
        ("f_bfree", ctypes.c_ulong),
        ("f_bavail", ctypes.c_ulong),
        ("f_files", ctypes.c_ulong),
        ("f_ffree", ctypes.c_ulong),
        ("f_fsid", ctypes.c_uint32 * 2),
        ("f_namelen", ctypes.c_long),
        ("f_frsize", ctypes.c_long),
        ("f_flags", ctypes.c_long),
        ("f_spare", ctypes.c_long * 4),
    ]


def descriptor_filesystem_identity(fd: int) -> tuple[str, int, int]:
    """Return the descriptor-derived filesystem ID and root device/inode."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        raise ContractError("C library is unavailable for filesystem identity") from None
    libc.fstatfs.argtypes = [ctypes.c_int, ctypes.POINTER(_Statfs)]
    libc.fstatfs.restype = ctypes.c_int
    buffer = _Statfs()
    ctypes.set_errno(0)
    if libc.fstatfs(int(fd), ctypes.byref(buffer)) != 0:
        raise ContractError("descriptor filesystem identity is unavailable")
    f_type = int(buffer.f_type) & 0xFFFFFFFF
    fsid0 = int(buffer.f_fsid[0]) & 0xFFFFFFFF
    fsid1 = int(buffer.f_fsid[1]) & 0xFFFFFFFF
    filesystem_id = f"{f_type:08x}:{fsid0:08x}:{fsid1:08x}"
    st = os_fstat(int(fd))
    return filesystem_id, int(st.st_dev), int(st.st_ino)


def os_fstat(fd: int):
    return os.fstat(fd)


GENERATION_MANIFEST_KEYS = frozenset({"schema_version", "generation", "files"})
_RELATIVE_GENERATION_FILE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")


def _read_regular_bytes(
    path: Path,
    *,
    max_bytes: int = 1024 * 1024,
    expected_owner: int | None = None,
) -> bytes:
    try:
        file_stat = os.lstat(path)
    except OSError:
        raise ContractError("generation input is missing") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise ContractError("generation input must be a regular non-symlink file")
    if file_stat.st_mode & 0o022:
        raise ContractError("generation input permissions are unsafe")
    if expected_owner is not None and file_stat.st_uid != expected_owner:
        raise ContractError("generation input ownership is unsafe")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise ContractError("generation input is unreadable") from None
    try:
        current = os.fstat(descriptor)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_ino != file_stat.st_ino
            or current.st_dev != file_stat.st_dev
            or current.st_uid != file_stat.st_uid
        ):
            raise ContractError("generation input changed during validation")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ContractError("generation input is too large")
            chunks.append(chunk)
    except OSError:
        raise ContractError("generation input is unreadable") from None
    finally:
        os.close(descriptor)
    return b"".join(chunks)


def load_generation_bundle(
    config_path: str | Path,
    *,
    require_layout: bool = True,
    manifest_name: str = "generation.json",
    required_files: set[str] | None = None,
) -> tuple[Path, str, dict[str, bytes]]:
    """Load and verify one immutable policy generation without taking operation.lock."""
    path = Path(config_path)
    config_dir = path.parent
    generation_dir: Path | None = None
    generation_id: str | None = None
    expected_owner: int | None = None
    if config_dir.name == "current":
        config_root = config_dir.parent
        try:
            root_stat = os.lstat(config_root)
            link_stat = os.lstat(config_dir)
        except OSError:
            raise ContractError("policy generation pointer is unavailable") from None
        if (
            stat.S_ISLNK(root_stat.st_mode)
            or not stat.S_ISDIR(root_stat.st_mode)
            or root_stat.st_mode & 0o022
            or not stat.S_ISLNK(link_stat.st_mode)
            or link_stat.st_uid != root_stat.st_uid
        ):
            raise ContractError("policy generation pointer is unsafe")
        marker_path = config_root / ".publication-incomplete"
        if os.path.lexists(marker_path):
            try:
                marker_stat = os.lstat(marker_path)
            except OSError:
                raise ContractError("configuration publication is incomplete or unsafe") from None
            if (
                stat.S_ISLNK(marker_stat.st_mode)
                or not stat.S_ISREG(marker_stat.st_mode)
                or marker_stat.st_uid != root_stat.st_uid
                or marker_stat.st_nlink != 1
            ):
                raise ContractError("configuration publication marker is unsafe")
            raise ContractError("configuration publication is incomplete")
        try:
            link_target = os.readlink(config_dir)
        except OSError:
            raise ContractError("policy generation pointer is unreadable") from None
        match = re.fullmatch(r"generations/([0-9a-f]{64})", link_target)
        if match is None:
            raise ContractError("policy generation pointer target is invalid")
        generation_id = match.group(1)
        generation_dir = config_root / link_target
        expected_owner = root_stat.st_uid
        if path.name not in {"policy.json", "probe.json"}:
            raise ContractError("policy generation config path is invalid")
    elif require_layout:
        raise ContractError("policy config path must use the current generation pointer")
    else:
        manifest_path = config_dir / "generation.json"
        if os.path.lexists(manifest_path):
            generation_dir = config_dir
            try:
                generation_id = config_dir.name
            except ValueError:
                raise ContractError("policy generation identity is invalid") from None
            if not HEX64.fullmatch(generation_id):
                raise ContractError("policy generation identity is invalid")
            try:
                expected_owner = os.lstat(config_dir).st_uid
            except OSError:
                raise ContractError("policy generation directory is unavailable") from None
        else:
            if path.name != "policy.json":
                raise ContractError("policy file name is invalid")
            try:
                stat_result = os.lstat(config_dir)
            except OSError:
                raise ContractError("policy directory is unavailable") from None
            if stat.S_ISLNK(stat_result.st_mode) or not stat.S_ISDIR(stat_result.st_mode) or stat_result.st_mode & 0o022:
                raise ContractError("policy directory permissions are unsafe")
            raw = _read_regular_bytes(path, expected_owner=stat_result.st_uid)
            return config_dir, "legacy", {"policy.json": raw}
    assert generation_dir is not None and generation_id is not None and expected_owner is not None
    try:
        generation_stat = os.lstat(generation_dir)
    except OSError:
        raise ContractError("policy generation directory is unavailable") from None
    if (
        stat.S_ISLNK(generation_stat.st_mode)
        or not stat.S_ISDIR(generation_stat.st_mode)
        or generation_stat.st_uid != expected_owner
        or generation_stat.st_mode & 0o022
    ):
        raise ContractError("policy generation directory is unsafe")
    manifest_bytes = _read_regular_bytes(generation_dir / manifest_name, max_bytes=256 * 1024, expected_owner=expected_owner)
    manifest = strict_json_loads(manifest_bytes, max_bytes=256 * 1024)
    manifest = _require_exact_keys(manifest, GENERATION_MANIFEST_KEYS)
    if isinstance(manifest["schema_version"], bool) or manifest["schema_version"] != 1:
        raise ContractError("generation manifest schema is invalid")
    if manifest["generation"] != generation_id:
        raise ContractError("generation manifest identity does not match the active pointer")
    raw_files = manifest["files"]
    if not isinstance(raw_files, dict):
        raise ContractError("generation manifest files are invalid")
    if required_files is None:
        if "policy.json" not in raw_files:
            raise ContractError("generation manifest files are invalid")
        selected_files = set(raw_files)
    else:
        if not required_files or not required_files <= set(raw_files):
            raise ContractError("generation manifest is missing required files")
        selected_files = set(required_files)
    files: dict[str, bytes] = {}
    for relative in sorted(selected_files):
        digest = raw_files[relative]
        if not isinstance(relative, str) or relative in {"", ".", ".."} or not _RELATIVE_GENERATION_FILE.fullmatch(relative):
            raise ContractError("generation manifest path is invalid")
        if any(part in {".", ".."} for part in relative.split("/")):
            raise ContractError("generation manifest path is invalid")
        if not isinstance(digest, str) or not HEX64.fullmatch(digest):
            raise ContractError("generation manifest digest is invalid")
        data = _read_regular_bytes(generation_dir / relative, expected_owner=expected_owner)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ContractError("generation file digest does not match its manifest")
        files[relative] = data
    if required_files is None and "policy.json" not in files:
        raise ContractError("generation manifest does not contain policy.json")
    return generation_dir.parent.parent, generation_id, files
