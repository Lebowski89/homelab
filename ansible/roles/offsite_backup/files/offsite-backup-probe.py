#!/usr/bin/python3
"""Confined socket-activated metadata probe for off-site backups."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import fcntl
import importlib.util
import json
import os
import platform
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SELINUX_ENFORCE_PATH = Path("/sys/fs/selinux/enforce")
SELF_SELINUX_CONTEXT_PATH = Path("/proc/self/attr/current")
OOM_SCORE = 1000


def _load_security_module():
    candidate = SCRIPT_DIR / "offsite_backup_security.py"
    spec = importlib.util.spec_from_file_location("offsite_backup_security", candidate)
    if spec is None or spec.loader is None:
        raise RuntimeError("security contract module is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules["offsite_backup_security"] = module
    spec.loader.exec_module(module)
    return module


security = _load_security_module()


class ProbeError(RuntimeError):
    pass


def _selinux_domain_from_context(text: str) -> str:
    parts = text.strip().split(":")
    if len(parts) < 3 or not all(parts):
        raise ProbeError("SELinux context is invalid")
    domain = parts[2]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", domain):
        raise ProbeError("SELinux domain is invalid")
    return domain


def _path_selinux_domain(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ProbeError("SELinux context is unavailable") from None
    return _selinux_domain_from_context(text)


def verify_probe_confinement(policy: dict[str, Any]) -> None:
    try:
        enforce = SELINUX_ENFORCE_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise ProbeError("SELinux enforcing state is unavailable; metadata probe refuses to run") from None
    if enforce != "1":
        raise ProbeError("SELinux is not enforcing; metadata probe refuses to run")
    domain = _path_selinux_domain(SELF_SELINUX_CONTEXT_PATH)
    if domain != policy["selinux_probe_domain"]:
        raise ProbeError("metadata probe is not running in its confined SELinux domain")


def _peer_credentials(connection: socket.socket) -> tuple[int, int, int]:
    try:
        raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, gid = struct.unpack("3i", raw)
    except (OSError, struct.error):
        raise ProbeError("peer credentials are unavailable") from None
    if pid <= 0:
        raise ProbeError("peer credentials are invalid")
    return pid, uid, gid


def _peer_selinux_context(connection: socket.socket) -> str:
    try:
        raw = connection.getsockopt(socket.SOL_SOCKET, getattr(socket, "SO_PEERSEC", 31), 256)
    except OSError:
        raise ProbeError("socket-bound peer SELinux context is unavailable") from None
    if isinstance(raw, bytes):
        try:
            text = raw.rstrip(b"\x00").decode("utf-8")
        except UnicodeDecodeError:
            raise ProbeError("socket-bound peer SELinux context is invalid") from None
    else:
        text = str(raw)
    if not text:
        raise ProbeError("socket-bound peer SELinux context is empty")
    return text


def verify_peer(connection: socket.socket, policy: dict[str, Any]) -> None:
    _pid, uid, _gid = _peer_credentials(connection)
    if uid != policy["worker_uid"]:
        raise ProbeError("peer UID is not authorised to query metadata")
    domain = _selinux_domain_from_context(_peer_selinux_context(connection))
    if domain != policy["selinux_worker_domain"]:
        raise ProbeError("peer SELinux domain is not authorised to query metadata")


def _load_current_policy(config_path: str | Path) -> tuple[dict[str, Any], str]:
    if Path(config_path).name != "probe.json":
        raise ProbeError("metadata probe requires the isolated probe metadata view")
    config_root, generation, files = security.load_generation_bundle(
        config_path,
        require_layout=True,
        manifest_name="probe-manifest.json",
        required_files={"probe.json"},
    )
    raw = files["probe.json"]
    data = security.strict_json_loads(raw, max_bytes=256 * 1024)
    if not isinstance(data, dict):
        raise ProbeError("probe metadata generation is not a JSON object")
    required = {
        "schema_version",
        "probe_uid",
        "worker_uid",
        "probe_listener_uid",
        "selinux_worker_domain",
        "selinux_probe_domain",
        "selinux_listener_domain",
        "probe_socket",
        "approval_dir",
        "zpool_path",
        "zfs_path",
        "source",
    }
    if set(data) != required:
        raise ProbeError("probe metadata generation has missing or unknown fields")
    if isinstance(data["schema_version"], bool) or data["schema_version"] != 1:
        raise ProbeError("probe metadata schema version is invalid")
    source = data["source"]
    if not isinstance(source, dict) or set(source) != {
        "pool",
        "pool_guid",
        "dataset",
        "snapshot_name_pattern",
        "staging_views",
    }:
        raise ProbeError("probe metadata source declaration is invalid")
    if not security.POOL_NAME.fullmatch(str(source["pool"])):
        raise ProbeError("probe metadata source pool is invalid")
    if not security.GUID.fullmatch(str(source["pool_guid"])):
        raise ProbeError("probe metadata source pool GUID is invalid")
    dataset = str(source["dataset"])
    if not security.DATASET_NAME.fullmatch(dataset) or ".." in dataset or "//" in dataset:
        raise ProbeError("probe metadata source dataset is invalid")
    staging_views = source["staging_views"]
    if not isinstance(staging_views, dict) or set(staging_views) != {"pilot", "complete"}:
        raise ProbeError("probe metadata staging views are invalid")
    for value in staging_views.values():
        if not isinstance(value, str) or not security.CANONICAL_PATH.fullmatch(value):
            raise ProbeError("probe metadata staging view path is invalid")
    if staging_views["pilot"] == staging_views["complete"]:
        raise ProbeError("probe metadata staging views must be distinct")
    for key in ("probe_uid", "worker_uid", "probe_listener_uid"):
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ProbeError("probe metadata identity field is invalid")
    if data["probe_uid"] <= 0 or data["worker_uid"] <= 0 or data["probe_uid"] == data["worker_uid"]:
        raise ProbeError("probe metadata UIDs must be distinct and non-root")
    for key in ("probe_socket", "approval_dir", "zpool_path", "zfs_path"):
        value = data[key]
        if not isinstance(value, str) or not security.CANONICAL_PATH.fullmatch(value):
            raise ProbeError("probe metadata path field is invalid")
    for key in ("selinux_worker_domain", "selinux_probe_domain", "selinux_listener_domain"):
        value = data[key]
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
            raise ProbeError("probe metadata SELinux domain is invalid")
    try:
        data["_trusted_owner"] = int(os.lstat(config_root).st_uid)
    except OSError:
        raise ProbeError("probe metadata generation ownership is unavailable") from None
    data["policy_generation"] = generation
    return data, generation


def _load_approval(policy: dict[str, Any], scope: str) -> dict[str, Any]:
    approval_dir = Path(policy["approval_dir"])
    try:
        approval_dir_stat = os.lstat(approval_dir)
    except OSError:
        raise ProbeError("approved staging publication directory is missing") from None
    if stat.S_ISLNK(approval_dir_stat.st_mode) or not stat.S_ISDIR(approval_dir_stat.st_mode):
        raise ProbeError("approved staging publication directory is unsafe")
    if approval_dir_stat.st_mode & 0o022:
        raise ProbeError("approved staging publication directory permissions are unsafe")
    trusted_owner = policy.get("_trusted_owner")
    if trusted_owner is not None and approval_dir_stat.st_uid != trusted_owner:
        raise ProbeError("approved staging publication directory ownership is unsafe")
    path = approval_dir / f"{scope}.json"
    try:
        file_stat = os.lstat(path)
    except OSError:
        raise ProbeError("approved staging publication is missing") from None
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        raise ProbeError("approved staging publication must be a regular non-symlink file")
    if file_stat.st_mode & 0o022:
        raise ProbeError("approved staging publication permissions are unsafe")
    trusted_owner = policy.get("_trusted_owner")
    if trusted_owner is not None and file_stat.st_uid != trusted_owner:
        raise ProbeError("approved staging publication ownership is unsafe")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise ProbeError("approved staging publication is unreadable") from None
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > 4 * 1024 * 1024:
                raise ProbeError("approved staging publication is too large")
            chunks.append(chunk)
    except OSError:
        raise ProbeError("approved staging publication is unreadable") from None
    finally:
        os.close(descriptor)
    try:
        raw = security.strict_json_loads(b"".join(chunks), max_bytes=4 * 1024 * 1024)
        approval = security.validate_approval(raw)
    except security.ContractError:
        raise ProbeError("approved staging publication is invalid") from None
    if approval["scope"] != scope:
        raise ProbeError("approved staging publication scope does not match")
    if approval["policy_generation"] != policy["policy_generation"]:
        raise ProbeError("approved staging publication is bound to another policy generation")
    staging_views = policy.get("source", {}).get("staging_views")
    if not isinstance(staging_views, dict) or staging_views.get(scope) != approval["staging_view_path"]:
        raise ProbeError("approved staging publication does not match the configured staged view")
    pattern = policy["source"]["snapshot_name_pattern"]
    if not isinstance(pattern, str) or re.fullmatch(pattern, approval["original_snapshot_name"]) is None:
        raise ProbeError("approved original snapshot name does not match the configured pattern")
    pool = policy["source"]["pool"]
    if not (approval["staging_dataset"] == pool or approval["staging_dataset"].startswith(pool + "/")):
        raise ProbeError("approved staging dataset is outside the declared pool")
    return approval


def _validate_target(policy: dict[str, Any], approval: dict[str, Any], request: dict[str, Any]) -> None:
    operation = request["operation"]
    target = request["target"]
    if operation == "pool_status":
        if target["pool"] != policy["source"]["pool"]:
            raise ProbeError("probe target pool is not the approved pool")
        return
    kind = target["kind"]
    if kind == "original":
        if target["dataset"] != policy["source"]["dataset"] or target["snapshot"] != approval["original_snapshot_name"]:
            raise ProbeError("probe target is not the approved original snapshot")
    elif target["dataset"] != approval["staging_dataset"] or target["snapshot"] != approval["staging_snapshot_name"]:
        raise ProbeError("probe target is not the approved staging snapshot")


def _validate_binary(path_value: str, trusted_owner: int) -> str:
    path = Path(path_value)
    try:
        file_stat = os.lstat(path)
    except OSError:
        raise ProbeError("fixed metadata binary is unavailable") from None
    if (
        stat.S_ISLNK(file_stat.st_mode)
        or not stat.S_ISREG(file_stat.st_mode)
        or file_stat.st_uid != trusted_owner
        or file_stat.st_mode & 0o022
        or not file_stat.st_mode & 0o111
    ):
        raise ProbeError("fixed metadata binary is not trusted")
    return str(path)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProbeError("metadata probe deadline expired")
    return remaining


def _run_fixed(argv: list[str], *, deadline: float) -> bytes:
    remaining = _remaining(deadline)
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LANG": "C"}
    process: subprocess.Popen[bytes] | None = None
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            shell=False,
            close_fds=True,
            start_new_session=True,
        )
        stdout, _stderr = process.communicate(timeout=remaining)
    except subprocess.TimeoutExpired:
        if process is not None:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                process.communicate(timeout=2)
        raise ProbeError("metadata query timed out") from None
    except OSError:
        raise ProbeError("metadata query could not be started") from None
    if process is None or process.returncode != 0:
        raise ProbeError("metadata query failed")
    if len(stdout) > 65536:
        raise ProbeError("metadata query output is too large")
    return stdout


def _query_pool(policy: dict[str, Any], request: dict[str, Any], *, deadline: float) -> dict[str, Any]:
    target = request["target"]
    trusted_owner = int(policy.get("_trusted_owner", 0))
    binary = _validate_binary(policy["zpool_path"], trusted_owner)
    output = _run_fixed(
        [binary, "list", "-H", "-p", "-o", "name,guid,health,cap,free", target["pool"]],
        deadline=deadline,
    )
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        raise ProbeError("pool metadata output is invalid") from None
    lines = [line for line in text.splitlines() if line]
    if len(lines) != 1:
        raise ProbeError("pool metadata output is invalid")
    fields = lines[0].split("\t")
    if len(fields) != 5:
        raise ProbeError("pool metadata output is invalid")
    name, guid, health, capacity_raw, free_raw = fields
    if capacity_raw.endswith("%"):
        capacity_raw = capacity_raw[:-1]
    if not re.fullmatch(r"[0-9]+", capacity_raw) or not re.fullmatch(r"[0-9]+", free_raw):
        raise ProbeError("pool metadata output is invalid")
    capacity = int(capacity_raw)
    free_bytes = int(free_raw)
    if not 0 <= capacity <= 100:
        raise ProbeError("pool metadata output is invalid")
    return {
        "schema_version": security.PROBE_SCHEMA_VERSION,
        "operation": "pool_status",
        "nonce": request["nonce"],
        "policy_generation": request["policy_generation"],
        "scope": request["scope"],
        "target": {"pool": target["pool"]},
        "pool": name,
        "pool_guid": guid,
        "health": health,
        "capacity_percent": capacity,
        "free_bytes": free_bytes,
    }


def _query_snapshot(policy: dict[str, Any], request: dict[str, Any], *, deadline: float) -> dict[str, Any]:
    target = request["target"]
    trusted_owner = int(policy.get("_trusted_owner", 0))
    binary = _validate_binary(policy["zfs_path"], trusted_owner)
    dataset_snapshot = f"{target['dataset']}@{target['snapshot']}"
    output = _run_fixed(
        [binary, "get", "-H", "-p", "-o", "property,value", "type,guid,creation", dataset_snapshot],
        deadline=deadline,
    )
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        raise ProbeError("snapshot metadata output is invalid") from None
    lines = [line for line in text.splitlines() if line]
    if len(lines) != 3:
        raise ProbeError("snapshot metadata output is invalid")
    properties: dict[str, str] = {}
    for line in lines:
        parts = line.split("\t")
        if len(parts) != 2 or parts[0] not in {"type", "guid", "creation"} or parts[0] in properties:
            raise ProbeError("snapshot metadata output is invalid")
        properties[parts[0]] = parts[1]
    if set(properties) != {"type", "guid", "creation"} or properties["type"] != "snapshot":
        raise ProbeError("snapshot metadata output is invalid")
    if not security.GUID.fullmatch(properties["guid"]) or not re.fullmatch(r"[0-9]+", properties["creation"]):
        raise ProbeError("snapshot metadata output is invalid")
    creation = int(properties["creation"])
    if creation <= 0:
        raise ProbeError("snapshot metadata output is invalid")
    return {
        "schema_version": security.PROBE_SCHEMA_VERSION,
        "operation": "snapshot_identity",
        "nonce": request["nonce"],
        "policy_generation": request["policy_generation"],
        "scope": request["scope"],
        "target": {
            "dataset": target["dataset"],
            "snapshot": target["snapshot"],
            "kind": target["kind"],
        },
        "dataset": target["dataset"],
        "snapshot": target["snapshot"],
        "kind": target["kind"],
        "snapshot_type": "snapshot",
        "snapshot_guid": properties["guid"],
        "creation": creation,
    }


def _connection_fileno(connection: socket.socket) -> int | None:
    fileno = getattr(connection, "fileno", None)
    if not callable(fileno):
        return None
    try:
        fd = fileno()
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    if isinstance(fd, int) and fd >= 0:
        return fd
    return None


def _set_nonblocking(fd: int) -> None:
    try:
        os.set_blocking(fd, False)
    except OSError:
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)


def _read_frame(connection: socket.socket, *, deadline: float) -> bytes:
    chunks: list[bytes] = []
    total = 0
    fd = _connection_fileno(connection)
    if fd is not None:
        _set_nonblocking(fd)
    while True:
        remaining = _remaining(deadline)
        if fd is not None:
            try:
                ready, _writable, _exceptional = select.select([fd], [], [], remaining)
            except InterruptedError:
                continue
            if not ready:
                raise ProbeError("metadata probe deadline expired")
            try:
                chunk = connection.recv(min(4096, security.PROBE_MAX_REQUEST_BYTES + 1 - total))
            except BlockingIOError:
                continue
            except OSError:
                raise ProbeError("metadata probe request is unreadable") from None
        else:
            connection.settimeout(remaining)
            try:
                chunk = connection.recv(min(4096, security.PROBE_MAX_REQUEST_BYTES + 1 - total))
            except TimeoutError:
                raise ProbeError("metadata probe deadline expired") from None
            except OSError:
                raise ProbeError("metadata probe request is unreadable") from None
        if not chunk:
            break
        total += len(chunk)
        if total > security.PROBE_MAX_REQUEST_BYTES:
            raise ProbeError("metadata probe request exceeds size limit")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw.endswith(b"\n"):
        raise ProbeError("metadata probe request frame is incomplete")
    if raw.count(b"\n") != 1:
        raise ProbeError("metadata probe request contains extra data")
    framed = raw[:-1]
    if not framed:
        raise ProbeError("metadata probe request is empty")
    return framed


def handle_request(
    connection: socket.socket,
    policy: dict[str, Any],
    *,
    request_bytes: bytes,
    deadline: float,
) -> dict[str, Any]:
    try:
        decoded = security.strict_json_loads(request_bytes, max_bytes=security.PROBE_MAX_REQUEST_BYTES)
        request = security.validate_probe_request(decoded)
    except security.ContractError:
        raise ProbeError("metadata probe request is invalid") from None
    if request["policy_generation"] != policy["policy_generation"]:
        raise ProbeError("metadata probe request is bound to another policy generation")
    approval = _load_approval(policy, request["scope"])
    _validate_target(policy, approval, request)
    if request["operation"] == "pool_status":
        reply = _query_pool(policy, request, deadline=deadline)
    else:
        reply = _query_snapshot(policy, request, deadline=deadline)
    try:
        validated = security.validate_probe_reply(reply)
    except security.ContractError:
        raise ProbeError("metadata probe produced an invalid reply") from None
    return validated


def _write_reply(connection: socket.socket, reply: dict[str, Any], *, deadline: float) -> None:
    encoded = json.dumps(reply, separators=(",", ":"), sort_keys=True, ensure_ascii=True).encode("utf-8") + b"\n"
    if len(encoded) > security.PROBE_MAX_REPLY_BYTES:
        raise ProbeError("metadata probe reply exceeds size limit")
    fd = _connection_fileno(connection)
    if fd is not None:
        _set_nonblocking(fd)
        view = memoryview(encoded)
        sent = 0
        while sent < len(encoded):
            remaining = _remaining(deadline)
            try:
                _readable, writable, _exceptional = select.select([], [fd], [], remaining)
            except InterruptedError:
                continue
            if not writable:
                raise ProbeError("metadata probe deadline expired")
            try:
                written = connection.send(view[sent:])
            except BlockingIOError:
                continue
            except InterruptedError:
                continue
            except OSError:
                raise ProbeError("metadata probe reply could not be sent") from None
            if written <= 0:
                raise ProbeError("metadata probe reply could not be sent")
            sent += written
        return
    connection.settimeout(_remaining(deadline))
    try:
        connection.sendall(encoded)
    except OSError:
        raise ProbeError("metadata probe reply could not be sent") from None


def _build_ioctl_seccomp_program(machine: str):
    expected_arch = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}.get(machine)
    ioctl_syscall = {"x86_64": 16, "aarch64": 29}.get(machine)
    if expected_arch is None or ioctl_syscall is None:
        raise ProbeError("unsupported architecture for metadata ioctl confinement")
    expected_arch &= 0xFFFFFFFF

    class SockFilter(ctypes.Structure):
        _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]

    bpf_ld_w_abs = 0x20
    bpf_jmp_jeq_k = 0x15
    bpf_jmp_jge_k = 0x35
    bpf_ret_k = 0x06
    ret_allow = 0x7FFF0000
    ret_errno_eperm = 0x00050000 | errno.EPERM
    ret_kill_process = 0x80000000
    x32_syscall_bit = 0x40000000

    program = [
        SockFilter(bpf_ld_w_abs, 0, 0, 4),
        SockFilter(bpf_jmp_jeq_k, 0, 0, expected_arch),
        SockFilter(bpf_ld_w_abs, 0, 0, 0),
        SockFilter(bpf_jmp_jge_k, 0, 0, x32_syscall_bit),
        SockFilter(bpf_jmp_jeq_k, 0, 0, ioctl_syscall),
        SockFilter(bpf_ld_w_abs, 0, 0, 24),
    ]
    for allowed in security.OPENZFS_IOCTL_ALLOWLIST:
        program.append(SockFilter(bpf_jmp_jeq_k, 0, 0, allowed))
    program.append(SockFilter(bpf_ret_k, 0, 0, ret_errno_eperm))
    allow_index = len(program)
    program.append(SockFilter(bpf_ret_k, 0, 0, ret_allow))
    kill_index = len(program)
    program.append(SockFilter(bpf_ret_k, 0, 0, ret_kill_process))

    program[1].jt = 0
    program[1].jf = kill_index - 2
    program[3].jt = kill_index - 4
    program[3].jf = 0
    program[4].jt = 0
    program[4].jf = allow_index - 5
    for index in range(6, 6 + len(security.OPENZFS_IOCTL_ALLOWLIST)):
        program[index].jt = allow_index - (index + 1)
        program[index].jf = 0
    return program, SockFilter


def apply_ioctl_allowlist() -> None:
    """Install an inherited seccomp filter allowing only approved ZFS ioctls."""
    program, sock_filter_type = _build_ioctl_seccomp_program(platform.machine())
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        raise ProbeError("C library is unavailable for metadata confinement") from None
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(sock_filter_type))]

    array_type = sock_filter_type * len(program)
    bpf_array = array_type(*program)
    fprog = SockFprog(len(program), ctypes.cast(bpf_array, ctypes.POINTER(sock_filter_type)))
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise ProbeError("metadata probe could not enable no_new_privs")
    if libc.prctl(22, 2, ctypes.addressof(fprog), 0, 0) != 0:  # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        raise ProbeError("metadata probe could not install ioctl confinement")


def handle_connection(connection: socket.socket, config_path: str | Path) -> None:
    started = time.monotonic()
    policy, _generation = _load_current_policy(config_path)
    deadline = started + 30.0
    verify_probe_confinement(policy)
    apply_ioctl_allowlist()
    verify_peer(connection, policy)
    request_bytes = _read_frame(connection, deadline=deadline)
    reply = handle_request(connection, policy, request_bytes=request_bytes, deadline=deadline)
    _write_reply(connection, reply, deadline=deadline)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--socket-peer", action="store_true")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        policy, generation = _load_current_policy(args.config)
        if os.environ.get("OFFSITE_BACKUP_POLICY_GENERATION") != generation:
            raise ProbeError("metadata probe launch and active generation differ")
        if os.geteuid() == 0:
            raise ProbeError("metadata probe must not run as root")
        if os.geteuid() != policy["probe_uid"]:
            raise ProbeError("metadata probe UID does not match the policy")
        if policy["probe_uid"] == policy["worker_uid"]:
            raise ProbeError("metadata probe and worker UIDs must be distinct")
        verify_probe_confinement(policy)
        if not args.socket_peer:
            raise ProbeError("metadata probe requires socket activation")
        apply_ioctl_allowlist()
        connection = socket.socket(fileno=0)
        try:
            started = time.monotonic()
            deadline = started + 30.0
            verify_peer(connection, policy)
            request_bytes = _read_frame(connection, deadline=deadline)
            reply = handle_request(connection, policy, request_bytes=request_bytes, deadline=deadline)
            _write_reply(connection, reply, deadline=deadline)
        finally:
            with contextlib.suppress(OSError):
                connection.close()
        return 0
    except (ProbeError, security.ContractError) as error:
        print(f"offsite-backup-probe: {error}", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        print(f"offsite-backup-probe: operation failed ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
