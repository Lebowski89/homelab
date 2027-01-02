"""Behavioural coverage for the encrypted off-site Restic backup role."""

import ast
import contextlib
import copy
import ctypes
import dataclasses
import errno
import fcntl
import fnmatch
import hashlib
import importlib.util
import inspect
import io
import json
import logging
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "ansible/roles/offsite_backup"
SCRIPT = ROLE / "files/offsite-backup.py"
APPLY_HELPER = ROLE / "files/offsite-backup-apply-config.py"
DEFAULTS = ROLE / "defaults/main.yml"
SETUP_TASKS = ROLE / "tasks/setup.yml"
VALIDATE_TASKS = ROLE / "tasks/validate.yml"
ACTION_TASKS = ROLE / "tasks/action.yml"
MAIN_TASKS = ROLE / "tasks/main.yml"
SERVICE_TEMPLATE = ROLE / "templates/offsite-backup.service.j2"
TIMER_TEMPLATE = ROLE / "templates/offsite-backup.timer.j2"
RCLONE_TEMPLATE = ROLE / "templates/offsite-backup-rclone.conf.j2"
NODE_EXPORTER_TEMPLATE = ROOT / "ansible/roles/native_services/templates/node_exporter/node_exporter.service.j2"
_ANSIBLE_PLAYBOOK_BIN = shutil.which("ansible-playbook") or str(Path(sys.executable).with_name("ansible-playbook"))
ANSIBLE_PLAYBOOK = Path(_ANSIBLE_PLAYBOOK_BIN)
REAL_RESTIC = Path("/usr/bin/restic")

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64
POOL_NAME = "syntheticpool"
POOL_GUID = "1000000000000001"
DATASET = "syntheticpool/private"
STAGING_DATASET = "syntheticpool/staging"
REMOTE_NAME = "gdrive-offsite"
REPOSITORY_PATH = "offsite/repo"
REPOSITORY_ENDPOINT = f"rclone:{REMOTE_NAME}:{REPOSITORY_PATH}"

DOC_CONTENT = "DOC_PLAINTEXT_SENTINEL_a71c9e3d"
PHOTO_CONTENT = "PHOTO_PLAINTEXT_SENTINEL_b20f6d1a"
STANDALONE_CONTENT = "STANDALONE_PLAINTEXT_SENTINEL_c83e5a44"
UNSELECTED_SENTINEL = "UNSELECTED_SENTINEL_DO_NOT_UPLOAD"


def load_controller():
    spec = importlib.util.spec_from_file_location("offsite_backup_controller", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_probe_module():
    spec = importlib.util.spec_from_file_location(
        "offsite_backup_probe",
        ROLE / "files/offsite-backup-probe.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_apply_helper():
    spec = importlib.util.spec_from_file_location("offsite_backup_apply_config", APPLY_HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_security():
    spec = importlib.util.spec_from_file_location(
        "offsite_backup_security_test",
        ROLE / "files/offsite_backup_security.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SECURITY = load_security()
GENERATION = "f" * 64
STAGING_SNAPSHOT_NAME = "offsite-backup-staging-20260101T000000Z"
STAGING_SNAPSHOT_GUID = "3000000000000001"


def write_text(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(mode)


def write_json(path: Path, value, mode: int = 0o600) -> None:
    write_text(path, json.dumps(value, indent=2) + "\n", mode)


def real_mount_id(path: Path) -> int:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        text = Path(f"/proc/self/fdinfo/{descriptor}").read_text()
    finally:
        os.close(descriptor)
    for line in text.splitlines():
        if line.startswith("mnt_id:"):
            value = int(line.split(":", 1)[1].strip())
            return value
    raise AssertionError("mount id unavailable")


def write_approval(env, scope: str, *, entries, mount_path: Path | None = None, **overrides):
    mount_path = mount_path or env.mount
    descriptor = os.open(mount_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        filesystem_id, st_dev, st_ino = _SECURITY.descriptor_filesystem_identity(descriptor)
    finally:
        os.close(descriptor)
    now = int(time.time())
    approval = {
        "schema_version": 1,
        "scope": scope,
        "policy_generation": env.policy["policy_generation"],
        "selection_sha256": selection_sha256(entries),
        "original_snapshot_name": env.snapshot_name,
        "original_snapshot_guid": env.snapshot_guid,
        "staging_dataset": env.staging_dataset,
        "staging_snapshot_name": env.staging_snapshot_name,
        "staging_snapshot_guid": env.staging_snapshot_guid,
        "staging_view_path": env.policy["source"]["staging_views"][scope],
        "staging_filesystem_id": filesystem_id,
        "staging_st_dev": st_dev,
        "staging_root_ino": st_ino,
        "issued_at": now - 60,
        "expires_at": now + 1_200_000,
    }
    approval.update(overrides)
    approval_dir = Path(env.policy["approval_dir"])
    approval_dir.mkdir(parents=True, exist_ok=True)
    approval_dir.chmod(0o750)
    write_json(approval_dir / f"{scope}.json", approval, 0o640)
    (approval_dir / f"{scope}.json").chmod(0o640)
    return approval


def write_probe_state(env, **updates):
    state = getattr(env, "probe_state", None)
    if state is None:
        state = {
            "original_guid": env.snapshot_guid,
            "original_creation": env.snapshot_creation,
            "staging_guid": env.staging_snapshot_guid,
            "staging_creation": env.staging_snapshot_creation,
            "capacity": 12,
            "health": "ONLINE",
            "free_bytes": 1_000_000_000_000,
        }
    state.update(updates)
    env.probe_state = state
    write_json(env.probe_state_file, state, 0o600)


def start_fake_probe_server(env):
    workspace = env.root
    proc_root = workspace / "proc"
    proc_root.mkdir(mode=0o755, exist_ok=True)
    socket_dir = Path(env.policy["probe_socket"]).parent
    socket_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
    ready = workspace / "probe.ready"
    with contextlib.suppress(FileNotFoundError):
        ready.unlink()
    server_script = workspace / "fake_probe_server.py"
    server_code = f"""#!{sys.executable}
import importlib.util, json, os, signal, socket, sys
from pathlib import Path

SOCKET_PATH = {str(env.policy["probe_socket"])!r}
POLICY_FILE = {str(env.policy_file)!r}
APPROVAL_DIR = {str(env.policy["approval_dir"])!r}
STATE_FILE = {str(env.probe_state_file)!r}
READY = {str(ready)!r}
CALLS_FILE = {str(env.root / "probe_calls.json")!r}
SECURITY_PATH = {str(ROLE / "files/offsite_backup_security.py")!r}

spec = importlib.util.spec_from_file_location('security', SECURITY_PATH)
security = importlib.util.module_from_spec(spec)
spec.loader.exec_module(security)

def handle(conn):
    chunks = []
    total = 0
    while True:
        chunk = conn.recv(4096)
        if not chunk:
            break
        total += len(chunk)
        if total > security.PROBE_MAX_REQUEST_BYTES:
            raise ValueError('oversized')
        chunks.append(chunk)
        if b'\\n' in chunk:
            break
    raw = b''.join(chunks)
    if not raw.endswith(b'\\n') or raw.count(b'\\n') != 1:
        raise ValueError('frame')
    request = security.validate_probe_request(security.strict_json_loads(raw[:-1], max_bytes=security.PROBE_MAX_REQUEST_BYTES))
    policy = json.loads(Path(POLICY_FILE).read_text())
    if request['policy_generation'] != policy['policy_generation']:
        raise ValueError('generation')
    approval = security.validate_approval(json.loads((Path(APPROVAL_DIR) / (request['scope'] + '.json')).read_text()))
    state = json.loads(Path(STATE_FILE).read_text())
    calls = json.loads(Path(CALLS_FILE).read_text()) if Path(CALLS_FILE).exists() else {{}}
    calls[request['operation']] = calls.get(request['operation'], 0) + 1
    Path(CALLS_FILE).write_text(json.dumps(calls))
    if request['operation'] == 'pool_status':
        reply = {{
            'schema_version': 1,
            'operation': 'pool_status',
            'nonce': request['nonce'],
            'policy_generation': request['policy_generation'],
            'scope': request['scope'],
            'target': dict(request['target']),
            'pool': policy['source']['pool'],
            'pool_guid': policy['source']['pool_guid'],
            'health': state['health'],
            'capacity_percent': int(state['capacity']),
            'free_bytes': int(state['free_bytes']),
        }}
    else:
        target = request['target']
        kind = target['kind']
        if kind == 'original':
            dataset = policy['source']['dataset']
            snapshot = approval['original_snapshot_name']
            guid = state['original_guid']
            creation = int(state['original_creation'])
        else:
            dataset = approval['staging_dataset']
            snapshot = approval['staging_snapshot_name']
            guid = state['staging_guid']
            creation = int(state['staging_creation'])
        if target['dataset'] != dataset or target['snapshot'] != snapshot:
            raise ValueError('target')
        reply = {{
            'schema_version': 1,
            'operation': 'snapshot_identity',
            'nonce': request['nonce'],
            'policy_generation': request['policy_generation'],
            'scope': request['scope'],
            'target': dict(target),
            'dataset': dataset,
            'snapshot': snapshot,
            'kind': kind,
            'snapshot_type': 'snapshot',
            'snapshot_guid': guid,
            'creation': creation,
        }}
    security.validate_probe_reply(reply)
    conn.sendall(json.dumps(reply, separators=(',', ':'), sort_keys=True).encode() + b'\\n')

path = Path(SOCKET_PATH)
if path.exists():
    path.unlink()
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(SOCKET_PATH)
os.chmod(SOCKET_PATH, 0o660)
server.listen(16)
Path(READY).write_text(str(os.getpid()))
while True:
    conn, _ = server.accept()
    try:
        handle(conn)
    except Exception:
        pass
    finally:
        conn.close()
"""
    write_text(server_script, server_code, 0o700)
    env.proc_root = proc_root
    process = subprocess.Popen(
        [sys.executable, str(server_script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
    )
    deadline = time.monotonic() + 10
    while not ready.exists() and time.monotonic() < deadline:
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            pytest.fail(f"fake probe server exited early: {stdout}\n{stderr}")
        time.sleep(0.02)
    if not ready.exists():
        process.kill()
        process.communicate()
        pytest.fail("fake probe server did not become ready")
    pid = int(ready.read_text())
    attr_dir = proc_root / str(pid) / "attr"
    attr_dir.mkdir(parents=True, exist_ok=True)
    (attr_dir / "current").write_text("system_u:system_r:offsite_backup_probe_t:s0")
    env.probe_process = process
    env.probe_pid = pid
    _FAKE_PROBE_PROCESSES.append(process)
    return process


def stop_fake_probe_server(env):
    process = getattr(env, "probe_process", None)
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.close()


def build_environment(
    tmp_path: Path,
    *,
    selection_entries=("approved_dir", "standalone.txt"),
    selection_content=None,
    selection_mode=0o640,
    pilot_selection_entries=None,
    pilot_selection_content=None,
    pilot_selection_mode=0o640,
    password_content="SYNTHETIC_REPOSITORY_PASSWORD_a1b2c3",
    rclone_config_content=None,
    expected_repository_id=HEX_A,
    source_pool=POOL_NAME,
    source_pool_guid=POOL_GUID,
    source_dataset=DATASET,
    mount_file_contents=True,
) -> SimpleNamespace:
    tmp_path.mkdir(parents=True, exist_ok=True)
    mount = tmp_path / "source_mount"
    mount.mkdir()
    all_entries = set(selection_entries) | set(pilot_selection_entries or selection_entries)
    if "approved_dir" in all_entries:
        approved = mount / "approved_dir"
        approved.mkdir()
        (approved / "nested").mkdir(parents=True)
        if mount_file_contents:
            (approved / "doc.txt").write_text(DOC_CONTENT)
            (approved / "nested" / "photo.bin").write_text(PHOTO_CONTENT)
    if "standalone.txt" in all_entries and (mount_file_contents or not (mount / "standalone.txt").exists()):
        (mount / "standalone.txt").write_text(STANDALONE_CONTENT)
    config_dir = tmp_path / "etc_offsite"
    config_dir.mkdir(mode=0o750)
    lock_dir = tmp_path / "var_offsite_lock"
    lock_dir.mkdir(mode=0o750)
    lock_file = lock_dir / "operation.lock"
    write_text(lock_file, "", 0o660)
    state_dir = tmp_path / "var_offsite"
    cache_dir = tmp_path / "var_cache_offsite"
    runtime_dir = tmp_path / "run_offsite"
    runtime_dir.mkdir(mode=0o700)
    metrics_dir = tmp_path / "metrics_offsite"
    metrics_dir.mkdir(mode=0o755)
    metrics_file = metrics_dir / "offsite_backup.prom"
    repository_file = config_dir / "repository"
    password_file = config_dir / "repository.password"
    rclone_config_file = state_dir / "rclone" / "rclone.conf"
    selection_file = config_dir / "selection.json"
    pilot_selection_file = config_dir / "pilot-selection.json"
    if pilot_selection_entries is None:
        pilot_selection_entries = selection_entries
    write_text(repository_file, REPOSITORY_ENDPOINT + "\n", 0o640)
    write_text(password_file, password_content, 0o640)
    if rclone_config_content is None:
        rclone_config_content = (
            f"[{REMOTE_NAME}]\n"
            "type = drive\n"
            "scope = drive.file\n"
            "client_id = SYNTHETIC_CLIENT_ID\n"
            "client_secret = SYNTHETIC_CLIENT_SECRET_d4e5f6\n"
            'token = {"access_token":"SYNTHETIC_ACCESS_TOKEN","refresh_token":"SYNTHETIC_REFRESH_TOKEN",'
            '"expiry":"2099-01-01T00:00:00Z"}\n'
        )
    write_text(rclone_config_file, rclone_config_content, 0o600)
    selection_file.parent.mkdir(parents=True, exist_ok=True)
    if selection_content is None:
        selection_content = json.dumps({"version": 1, "entries": list(selection_entries)})
    write_text(selection_file, selection_content, selection_mode)
    if pilot_selection_content is None:
        pilot_selection_content = json.dumps({"version": 1, "entries": list(pilot_selection_entries)})
    write_text(pilot_selection_file, pilot_selection_content, pilot_selection_mode)
    snapshot_name = "offsite-backup-20260101T000000Z"
    snapshot_guid = "2000000000000001"
    snapshot_creation = int(time.time()) - 60
    mount_id = real_mount_id(mount)
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(f"{mount_id} 1 0:50 / {mount} ro,relatime shared:1 - zfs {STAGING_DATASET}@{STAGING_SNAPSHOT_NAME} ro,noatime\n")
    approval_dir = config_dir / "approvals"
    approval_dir.mkdir(mode=0o750)
    staging_root = tmp_path / "staging_views"
    (staging_root / "complete").mkdir(parents=True)
    (staging_root / "pilot").mkdir(parents=True)
    policy = {
        "schema_version": 1,
        "repository_file": str(repository_file),
        "password_file": str(password_file),
        "rclone_config_file": str(rclone_config_file),
        "rclone_remote_name": REMOTE_NAME,
        "selection_file": str(selection_file),
        "pilot_selection_file": str(pilot_selection_file),
        "lock_file": str(lock_file),
        "state_dir": str(state_dir),
        "cache_dir": str(cache_dir),
        "runtime_dir": str(runtime_dir),
        "metrics_file": str(metrics_file),
        "restic_path": "/usr/bin/restic",
        "rclone_path": "/usr/bin/rclone",
        "zpool_path": str(tmp_path / "bin" / "zpool"),
        "zfs_path": str(tmp_path / "bin" / "zfs"),
        "policy_generation": GENERATION,
        "probe_socket": str(tmp_path / "run_probe" / "probe.sock"),
        "probe_uid": os.getuid() + 1,
        "worker_uid": os.getuid(),
        "unit_prefix": "offsite-backup",
        "probe_listener_uid": os.getuid(),
        "approval_dir": str(approval_dir),
        "selinux_worker_domain": "offsite_backup_worker_t",
        "selinux_probe_domain": "offsite_backup_probe_t",
        "selinux_listener_domain": "offsite_backup_listener_test_t",
        "snapshot_host": "offsite-backup",
        "expected_repository_id": expected_repository_id,
        "source": {
            "pool": source_pool,
            "pool_guid": source_pool_guid,
            "dataset": source_dataset,
            "mountpoint": str(mount),
            "view_mode": "snapshot_view",
            "live_mountpoint": "",
            "staging_views": {
                "pilot": str(staging_root / "pilot"),
                "complete": str(staging_root / "complete"),
            },
            "snapshot_name_pattern": "^offsite-backup-[0-9]{8}T[0-9]{6}Z$",
            "snapshot_max_start_age_seconds": 86400,
            "snapshot_max_retention_age_seconds": 604800,
            "capacity_check_interval_seconds": 900,
            "max_pool_capacity_percent": 80,
            "min_pool_free_bytes": 0,
        },
        "retry_lock": "5m",
        "lock_wait_seconds": 2,
        "probe_timeout_seconds": 5,
        "probe_max_retries": 2,
        "probe_retry_delay_seconds": 0,
        "backup_timeout_seconds": 60,
        "check_timeout_seconds": 60,
        "restore_timeout_seconds": 60,
        "stop_timeout_seconds": 60,
        "check_read_data_subset": "1%",
        "rclone_timeout": "60s",
        "rclone_contimeout": "30s",
        "rclone_retries": 3,
        "rclone_low_level_retries": 5,
    }
    policy_file = tmp_path / "policy.json"
    write_json(policy_file, policy)
    env = SimpleNamespace(
        root=tmp_path,
        mount=mount,
        config_dir=config_dir,
        lock_dir=lock_dir,
        lock_file=lock_file,
        snapshot_name=snapshot_name,
        snapshot_guid=snapshot_guid,
        snapshot_creation=snapshot_creation,
        staging_dataset=STAGING_DATASET,
        staging_snapshot_name=STAGING_SNAPSHOT_NAME,
        staging_snapshot_guid=STAGING_SNAPSHOT_GUID,
        staging_snapshot_creation=snapshot_creation + 30,
        mount_id=mount_id,
        state_dir=state_dir,
        cache_dir=cache_dir,
        runtime_dir=runtime_dir,
        metrics_dir=metrics_dir,
        metrics_file=metrics_file,
        repository_file=repository_file,
        password_file=password_file,
        rclone_config_file=rclone_config_file,
        selection_file=selection_file,
        pilot_selection_file=pilot_selection_file,
        selection_entries=tuple(selection_entries),
        pilot_selection_entries=tuple(pilot_selection_entries),
        mountinfo=mountinfo,
        policy=policy,
        policy_file=policy_file,
        probe_state_file=tmp_path / "probe_state.json",
        probe_state=None,
        proc_root=tmp_path / "proc",
    )
    env.probe_state = {
        "original_guid": env.snapshot_guid,
        "original_creation": env.snapshot_creation,
        "staging_guid": env.staging_snapshot_guid,
        "staging_creation": env.staging_snapshot_creation,
        "capacity": 12,
        "health": "ONLINE",
        "free_bytes": 1_000_000_000_000,
    }
    write_probe_state(env)
    write_approval(env, "complete", entries=selection_entries)
    write_approval(env, "pilot", entries=pilot_selection_entries)
    return env


def _decode_pool_response(env, response):
    text = response.decode("utf-8") if isinstance(response, bytes) else str(response)
    lines = [line for line in text.splitlines() if line]
    assert len(lines) == 1
    fields = lines[0].split("\t")
    assert len(fields) == 5
    name, guid, health, capacity, free = fields
    if capacity.endswith("%"):
        capacity = capacity[:-1]
    return {
        "schema_version": 1,
        "operation": "pool_status",
        "nonce": "0" * 64,
        "policy_generation": env.policy["policy_generation"],
        "scope": "complete",
        "target": {"pool": env.policy["source"]["pool"]},
        "pool": name,
        "pool_guid": guid,
        "health": health,
        "capacity_percent": int(capacity),
        "free_bytes": int(free),
    }


def install_identity_probe(controller, monkeypatch, env, *, response=None, zfs_response=None, error=None):
    calls = []

    def fake_query(policy, operation, target, *, scope, timeout=None):
        calls.append((operation, dict(target), scope, timeout))
        if error is not None:
            raise error
        if operation == "pool_status":
            if response is not None:
                reply = _decode_pool_response(env, response)
            else:
                reply = {
                    "schema_version": 1,
                    "operation": "pool_status",
                    "nonce": "0" * 64,
                    "policy_generation": policy["policy_generation"],
                    "scope": scope,
                    "target": dict(target),
                    "pool": env.policy["source"]["pool"],
                    "pool_guid": env.policy["source"]["pool_guid"],
                    "health": "ONLINE",
                    "capacity_percent": 12,
                    "free_bytes": 1_000_000_000_000,
                }
            reply["scope"] = scope
            reply["target"] = dict(target)
            reply["nonce"] = "0" * 64
            reply["policy_generation"] = policy["policy_generation"]
            return reply
        if operation == "snapshot_identity":
            kind = target["kind"]
            if zfs_response is not None:
                text = zfs_response.decode("utf-8") if isinstance(zfs_response, bytes) else str(zfs_response)
                props = dict(line.split("\t", 1) for line in text.splitlines() if line)
                guid = props.get("guid", "")
                creation = int(props.get("creation", "0"))
                snapshot_type = props.get("type", "snapshot")
            elif kind == "original":
                guid = env.snapshot_guid
                creation = env.snapshot_creation
                snapshot_type = "snapshot"
            else:
                guid = env.staging_snapshot_guid
                creation = env.staging_snapshot_creation
                snapshot_type = "snapshot"
            return {
                "schema_version": 1,
                "operation": "snapshot_identity",
                "nonce": "0" * 64,
                "policy_generation": policy["policy_generation"],
                "scope": scope,
                "target": dict(target),
                "dataset": target["dataset"],
                "snapshot": target["snapshot"],
                "kind": kind,
                "snapshot_type": snapshot_type,
                "snapshot_guid": guid,
                "creation": creation,
            }
        raise AssertionError(f"Unexpected probe operation: {operation}")

    monkeypatch.setattr(controller, "query_metadata_probe", fake_query)

    def fake_fd_mount_id(fd):
        try:
            entries = controller.parse_mountinfo(Path(controller.MOUNTINFO_PATH).read_text())
            matches = [entry for entry in entries if entry.mount_point == env.policy["source"]["mountpoint"]]
            if len(matches) == 1:
                return matches[0].mount_id
        except OSError:
            pass
        raise controller.BackupError("source_identity_failed", "Pinned descriptor mount identity is unavailable")

    monkeypatch.setattr(controller, "_fd_mount_id", fake_fd_mount_id)
    return calls


def install_zpool_execute(controller, monkeypatch, policy_env, **kwargs):
    return install_identity_probe(controller, monkeypatch, policy_env, **kwargs)


def install_identity_execute(controller, monkeypatch, env, **kwargs):
    calls = install_identity_probe(controller, monkeypatch, env, **kwargs)
    monkeypatch.setattr(controller, "MOUNTINFO_PATH", env.mountinfo)
    return calls


def selection_sha256(entries):
    canonical = json.dumps(sorted(entries), separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def default_snapshot_paths(env, entries=None):
    selected = env.selection_entries if entries is None else entries
    return [str(env.mount / entry) for entry in sorted(selected)]


def snapshot_tags(env, *, mode="complete", state=None, run="x", selection=None, extra=(), omit=()):
    entries = env.selection_entries if selection is None else selection
    tags = ["offsite-backup", f"mode:{mode}"]
    if state is not None:
        tags.append(f"state:{state}")
    if run is not None:
        tags.append(f"run:{run}")
    if selection is not None:
        if isinstance(selection, str):
            tags.append(selection if selection.startswith("selection:") else f"selection:{selection}")
        else:
            tags.append(f"selection:{selection_sha256(entries)[:16]}")
    else:
        tags.append(f"selection:{selection_sha256(entries)[:16]}")
    tags.extend(extra)
    for tag in omit:
        if tag in tags:
            tags.remove(tag)
    return tags


def snapshot_record(env, *, mode="complete", state="complete", run="x", selection=None, extra=(), omit=(), paths=None, tags=None):
    if tags is None:
        tags = snapshot_tags(env, mode=mode, state=state, run=run, selection=selection, extra=extra, omit=omit)
    if paths is None:
        entries = env.selection_entries if selection is None else selection
        paths = default_snapshot_paths(env, entries)
    return {"tags": tags, "paths": list(paths)}


def default_backup_output(snapshot_id=HEX_B, total=1000, added=250):
    return (
        json.dumps({"message_type": "status", "percent_done": 0.5})
        + "\n"
        + json.dumps(
            {
                "message_type": "summary",
                "snapshot_id": snapshot_id,
                "total_bytes_processed": total,
                "data_added_packed": added,
            }
        )
        + "\n"
    ).encode()


class FakeRestic:
    def __init__(
        self,
        env,
        *,
        repo_id=None,
        candidate_id=HEX_B,
        promoted_id=HEX_C,
        probe_sequence=None,
        backup_error=None,
        backup_output=None,
        backup_callback=None,
        candidate_tags=None,
        candidate_paths=None,
        tag_error=None,
        promoted_records=None,
        promoted_tags=None,
        promoted_paths=None,
        check_error=None,
        restore_error=None,
        restore_callback=None,
        snapshot_records=None,
        run_query_records=None,
    ):
        self.env = env
        self.repo_id = repo_id if repo_id is not None else env.policy["expected_repository_id"] or HEX_A
        self.candidate_id = candidate_id
        self.promoted_id = promoted_id
        self.probe_sequence = list(probe_sequence or [])
        self.backup_error = backup_error
        self.backup_output = backup_output
        self.backup_callback = backup_callback
        self.candidate_tags = candidate_tags
        self.candidate_paths = candidate_paths
        self.tag_error = tag_error
        self.promoted_records = promoted_records
        self.promoted_tags = promoted_tags
        self.promoted_paths = promoted_paths
        self.check_error = check_error
        self.restore_error = restore_error
        self.restore_callback = restore_callback
        self.snapshot_records = snapshot_records or {}
        self.run_query_records = run_query_records
        self.run_query_args = None
        self.calls = []
        self.run_id = None
        self.backup_mode = None
        self.backup_tag = None
        self.backup_selection_tag = None
        self.backup_paths = None
        self.backup_args = None
        self.paths_content = None
        self.tag_args = None
        self.check_args = None
        self.restore_args = None
        self.promoted_query_args = None
        self.backup_watchdog = None
        self.backup_watchdog_interval = None
        self.default_paths = tuple(default_snapshot_paths(env))

    def _default_tags(self, *, state=None, candidate=False, mode=None):
        actual_mode = mode or self.backup_mode or "complete"
        selection_tag = self.backup_selection_tag or f"selection:{selection_sha256(self.env.selection_entries)[:16]}"
        tags = ["offsite-backup", f"mode:{actual_mode}"]
        if candidate:
            tags.append("candidate")
        if state is not None:
            tags.append(f"state:{state}")
        if self.run_id:
            tags.append(f"run:{self.run_id}")
        tags.append(selection_tag)
        if self.env.policy["source"].get("view_mode") == "snapshot_view":
            tags.append(f"zfs-snap-guid:{self.env.snapshot_guid}")
        return tags

    def __call__(self, policy, *args, timeout, **kwargs):
        self.calls.append((args, timeout))
        if args[:2] == ("cat", "config"):
            if self.probe_sequence:
                item = self.probe_sequence.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            return json.dumps({"id": self.repo_id}).encode()
        if args[0] == "init":
            return b""
        if args[0] == "backup":
            self.backup_args = args
            self.backup_watchdog = kwargs.get("watchdog")
            self.backup_watchdog_interval = kwargs.get("watchdog_interval")
            if self.backup_error is not None:
                raise self.backup_error
            tag = args[args.index("--tag") + 1]
            self.backup_tag = tag
            tag_parts = tag.split(",")
            mode_parts = [part for part in tag_parts if part.startswith("mode:")]
            if mode_parts:
                self.backup_mode = mode_parts[0].split(":", 1)[1]
            run_parts = [part for part in tag_parts if part.startswith("run:")]
            if run_parts:
                self.run_id = run_parts[0].split(":", 1)[1]
            selection_parts = [part for part in tag_parts if part.startswith("selection:")]
            if selection_parts:
                self.backup_selection_tag = selection_parts[0]
            paths_value = Path(args[args.index("--files-from-verbatim") + 1])
            self.paths_content = paths_value.read_text() if paths_value.exists() else None
            if self.paths_content is not None:
                self.backup_paths = tuple(line for line in self.paths_content.splitlines() if line)
            if self.backup_callback is not None:
                self.backup_callback(self)
            if self.backup_output is not None:
                return self.backup_output
            return default_backup_output(self.candidate_id)
        if args[0] == "tag":
            self.tag_args = args
            if self.tag_error is not None:
                raise self.tag_error
            return b""
        if args[0] == "snapshots":
            if "--tag" in args:
                tag = args[args.index("--tag") + 1]
                if tag.startswith("run:") and "state:" not in tag:
                    self.run_query_args = args
                    if callable(self.run_query_records):
                        records = self.run_query_records(self, tag)
                    elif self.run_query_records is not None:
                        records = self.run_query_records
                    else:
                        records = []
                    return json.dumps(records).encode()
                self.promoted_query_args = args
                if self.promoted_records is not None:
                    return json.dumps(self.promoted_records).encode()
                mode = next(part.split(":", 1)[1] for part in tag.split(",") if part.startswith("state:"))
                if callable(self.promoted_tags):
                    tags = self.promoted_tags(self)
                elif self.promoted_tags is not None:
                    tags = self.promoted_tags
                else:
                    tags = self._default_tags(state=mode, mode=mode)
                paths = self.promoted_paths if self.promoted_paths is not None else (self.backup_paths or tuple(self.default_paths))
                return json.dumps([{"id": self.promoted_id, "tags": tags, "paths": list(paths)}]).encode()
            selector = args[-1]
            if selector in self.snapshot_records:
                record = self.snapshot_records[selector]
                if isinstance(record, dict):
                    tags = record["tags"]
                    paths = record.get("paths", list(self.default_paths))
                else:
                    tags = record
                    paths = list(self.default_paths)
            elif selector == self.candidate_id:
                if callable(self.candidate_tags):
                    tags = self.candidate_tags(self)
                elif self.candidate_tags is not None:
                    tags = self.candidate_tags
                else:
                    tags = self._default_tags(candidate=True)
                paths = self.candidate_paths if self.candidate_paths is not None else (self.backup_paths or self.default_paths)
            elif selector == self.promoted_id:
                if callable(self.promoted_tags):
                    tags = self.promoted_tags(self)
                elif self.promoted_tags is not None:
                    tags = self.promoted_tags
                else:
                    tags = self._default_tags(state="complete", mode="complete")
                paths = self.promoted_paths if self.promoted_paths is not None else (self.backup_paths or self.default_paths)
            else:
                return b"[]"
            return json.dumps([{"id": selector, "tags": tags, "paths": list(paths)}]).encode()
        if args[0] == "check":
            self.check_args = args
            if self.check_error is not None:
                raise self.check_error
            return b""
        if args[0] == "restore":
            self.restore_args = args
            if self.restore_error is not None:
                raise self.restore_error
            if self.restore_callback is not None:
                self.restore_callback(Path(args[args.index("--target") + 1]))
            return b""
        raise AssertionError(f"Unexpected restic call: {args}")

    def operation_calls(self, operation):
        return [args for args, _timeout in self.calls if args and args[0] == operation]

    def probe_calls(self):
        return [args for args, _timeout in self.calls if args[:2] == ("cat", "config")]


def prior_recovery_state(controller):
    state = controller.default_recovery_state()
    state["last_complete_backup"] = {
        "snapshot_id": HEX_C,
        "run_id": "previous-complete",
        "timestamp": 1500,
        "receipt_file": "state/receipts/previous-complete.json",
    }
    state["last_complete_success_timestamp"] = 1500
    state["last_pilot_backup"] = {
        "snapshot_id": HEX_B,
        "run_id": "previous-pilot",
        "timestamp": 1400,
        "receipt_file": "state/receipts/previous-pilot.json",
    }
    state["last_pilot_success_timestamp"] = 1400
    state["last_processed_bytes"] = 111
    state["last_added_bytes"] = 22
    state["last_integrity_check"] = {
        "timestamp": 1300,
        "read_data_subset": "1%",
        "repository_id": HEX_A,
    }
    state["last_integrity_check_success_timestamp"] = 1300
    state["last_restore_verification"] = {
        "snapshot_id": HEX_C,
        "run_id": "previous-restore",
        "timestamp": 1200,
        "receipt_file": "state/receipts/restore-previous.json",
    }
    state["last_restore_verify_success_timestamp"] = 1200
    state["last_pilot_restore_verify_success_timestamp"] = 1100
    state["last_run_success"] = {"backup": 1, "check": 1, "restore_verify": 1}
    return state


def seed_recovery_state(controller, env, state):
    controller._ensure_state_layout(env.policy)
    controller.atomic_write_json(controller._recovery_state_path(env.policy), state, 0o600)


def read_recovery_state(controller, env):
    return json.loads(controller._recovery_state_path(env.policy).read_text())


def parse_metrics(text):
    metrics = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, value = line.rsplit(" ", 1)
        metrics[name] = int(float(value))
    return metrics


def task_named(tasks, name):
    matches = [task for task in tasks if task.get("name") == name]
    assert len(matches) == 1, f"Expected exactly one task named {name!r}"
    return matches[0]


def walk_tasks(tasks):
    for task in tasks:
        yield task
        for key in ("block", "rescue", "always"):
            if isinstance(task.get(key), list):
                yield from walk_tasks(task[key])


def render_template(path, **context):
    environment = Environment(undefined=StrictUndefined, keep_trailing_newline=True, trim_blocks=True)
    return environment.from_string(path.read_text()).render(**context)


def render_jinja_literal(template, **context):
    environment = Environment(undefined=StrictUndefined)
    rendered = environment.from_string(template).render(**context)
    return ast.literal_eval(rendered)


@pytest.fixture
def controller(tmp_path_factory, monkeypatch):
    module = load_controller()
    synthetic = tmp_path_factory.mktemp("controller-selinux")
    enforce = synthetic / "enforce"
    enforce.write_text("1")
    context = synthetic / "current"
    context.write_text("system_u:system_r:offsite_backup_worker_t:s0")
    monkeypatch.setattr(module, "SELINUX_ENFORCE_PATH", enforce)
    monkeypatch.setattr(module, "SELF_SELINUX_CONTEXT_PATH", context)
    proc_root = tmp_path_factory.mktemp("controller-self-proc")
    (proc_root / "self").symlink_to("/proc/self")
    monkeypatch.setattr(module, "SELF_PROC_ROOT", proc_root)
    monkeypatch.setattr(
        module,
        "_peer_selinux_context",
        lambda connection: "system_u:system_r:offsite_backup_listener_test_t:s0",
    )
    monkeypatch.setenv(module.POLICY_GENERATION_ENV, GENERATION)
    return module


_FAKE_PROBE_PROCESSES = []


@pytest.fixture(autouse=True)
def _cleanup_fake_probe_processes():
    _FAKE_PROBE_PROCESSES.clear()
    yield
    for process in list(_FAKE_PROBE_PROCESSES):
        if process.poll() is None:
            process.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=5)
            if process.poll() is None:
                process.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=5)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()
    _FAKE_PROBE_PROCESSES.clear()


def test_clean_environment_exposes_writable_home_and_xdg_paths(tmp_path, controller):
    env = build_environment(tmp_path)
    environment = controller.clean_environment(env.policy)
    assert environment["RCLONE_CONFIG"] == str(env.rclone_config_file)
    assert environment["RESTIC_CACHE_DIR"] == str(env.cache_dir)
    assert environment["HOME"] == str(env.cache_dir)
    assert environment["XDG_CACHE_HOME"] == str(env.cache_dir)
    assert environment["XDG_CONFIG_HOME"] == str(env.rclone_config_file.parent)


# ---------------------------------------------------------------------------
# Source identity and mount verification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("selection_entries", [("approved_dir",), ("standalone.txt",)])
def test_verify_source_identity_accepts_selected_directory_and_file(tmp_path, controller, monkeypatch, selection_entries):
    env = build_environment(tmp_path, selection_entries=selection_entries)
    install_identity_execute(controller, monkeypatch, env)
    snapshot = controller.verify_source_identity(env.policy)
    expected_entries = sorted(selection_entries)
    canonical = json.dumps(expected_entries, separators=(",", ":"), ensure_ascii=True).encode()
    assert snapshot.pool == POOL_NAME
    assert snapshot.pool_guid == POOL_GUID
    assert snapshot.dataset == DATASET
    assert snapshot.mountpoint == str(env.mount)
    assert snapshot.mount_id == env.mount_id
    assert snapshot.mount_root == "/"
    assert snapshot.mountpoint_ino == os.lstat(env.mount).st_ino
    assert snapshot.st_dev == os.lstat(env.mount).st_dev
    assert snapshot.selection_sha256 == hashlib.sha256(canonical).hexdigest()
    assert snapshot.resolved_paths == tuple(str(env.mount / entry) for entry in expected_entries)
    assert snapshot.entry_identities
    for canonical_path, device, inode, file_type in snapshot.entry_identities:
        info = os.lstat(canonical_path)
        assert (device, inode, file_type) == (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode))


def test_verify_source_identity_rejects_missing_or_unmounted_mountpoint(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    env.mountinfo.write_text("")
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"

    env2 = build_environment(tmp_path / "missing")
    shutil.rmtree(env2.mount)
    install_identity_execute(controller, monkeypatch, env2)
    with pytest.raises(controller.BackupError) as error2:
        controller.verify_source_identity(env2.policy)
    assert error2.value.code == "source_identity_failed"


@pytest.mark.parametrize(
    ("response", "expected_code"),
    [
        (f"{POOL_NAME}\t9999999999999999\tONLINE\t12%\t1000000\n", "source_identity_mismatch"),
        (f"{POOL_NAME}\t{POOL_GUID}\tDEGRADED\t12%\t1000000\n", "source_identity_mismatch"),
        (f"otherpool\t{POOL_GUID}\tONLINE\t12%\t1000000\n", "source_identity_mismatch"),
    ],
)
def test_verify_source_identity_rejects_wrong_pool_identity_and_health(tmp_path, controller, monkeypatch, response, expected_code):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env, response=response.encode())
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == expected_code


@pytest.mark.parametrize(
    ("pool", "dataset"),
    [("phase1rocky", "phase1rocky/data"), (POOL_NAME, "phase1rocky/data")],
)
def test_phase1rocky_is_rejected_unconditionally_in_controller_and_ansible(tmp_path, controller, monkeypatch, pool, dataset):
    env = build_environment(tmp_path, source_pool=pool, source_dataset=dataset)
    with pytest.raises(controller.BackupError) as error:
        controller.validate_policy(env.policy)
    assert error.value.code == "invalid_policy"
    with pytest.raises(controller.BackupError):
        controller.verify_source_identity(env.policy)

    validate_source = VALIDATE_TASKS.read_text()
    assert "offsite_backup_source_pool is match('^phase1rocky(?:/|$)')" in validate_source
    assert "offsite_backup_source_dataset is match('^phase1rocky(?:/|$)')" in validate_source


@pytest.mark.parametrize(("fstype", "source"), [("ext4", DATASET), ("tmpfs", DATASET), ("zfs", "syntheticpool/other")])
def test_verify_source_identity_rejects_wrong_dataset_or_fstype(tmp_path, controller, monkeypatch, fstype, source):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    env.mountinfo.write_text(f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - {fstype} {source} ro,noatime\n")
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"


def test_verify_source_identity_rejects_bind_mounted_subtree_mount_root(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    env.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 /subdir {env.mount} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
    )
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"


def test_verify_source_identity_rejects_symlink_mountpoint_and_ancestor(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    link_mount = tmp_path / "symlink_mount"
    link_mount.symlink_to(env.mount, target_is_directory=True)
    env.policy["source"]["mountpoint"] = str(link_mount)
    env.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 / {link_mount} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
    )
    install_identity_execute(controller, monkeypatch, env)
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"

    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    nested = real_parent / "nested"
    nested.mkdir()
    (nested / "standalone.txt").write_text(STANDALONE_CONTENT)
    link_parent = tmp_path / "linked_parent"
    link_parent.symlink_to(real_parent, target_is_directory=True)
    env2 = build_environment(tmp_path / "ancestor")
    env2.mount = nested
    env2.policy["source"]["mountpoint"] = str(link_parent / "nested")
    env2.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 / {link_parent / 'nested'} ro,relatime shared:1 - zfs {env2.staging_dataset}@{env2.staging_snapshot_name} ro,noatime\n"
    )
    env2.selection_file.write_text(json.dumps({"version": 1, "entries": ["standalone.txt"]}))
    env2.selection_file.chmod(0o640)
    write_approval(env2, "complete", entries=("standalone.txt",))
    install_identity_execute(controller, monkeypatch, env2)
    with pytest.raises(controller.BackupError) as error2:
        controller.verify_source_identity(env2.policy)
    assert error2.value.code == "source_identity_mismatch"


def test_selection_rejects_symlink_entry_and_escaping_symlinks(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path, selection_entries=("approved_dir",))
    install_identity_execute(controller, monkeypatch, env)

    link_file = env.mount / "linked.txt"
    link_file.symlink_to("approved_dir/doc.txt")
    write_text(env.selection_file, json.dumps({"version": 1, "entries": ["linked.txt"]}), 0o640)
    write_approval(env, "complete", entries=("linked.txt",))
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "invalid_selection"
    assert "approved_dir" not in str(error.value)
    link_file.unlink()

    write_text(env.selection_file, json.dumps({"version": 1, "entries": ["approved_dir"]}), 0o640)
    write_approval(env, "complete", entries=("approved_dir",))
    absolute_link = env.mount / "approved_dir" / "absolute_link"
    absolute_link.symlink_to(env.mount / "standalone.txt")
    with pytest.raises(controller.BackupError) as absolute_error:
        controller.verify_source_identity(env.policy)
    assert absolute_error.value.code == "invalid_selection"
    absolute_link.unlink()

    relative_escape = env.mount / "approved_dir" / "relative_escape"
    relative_escape.symlink_to("../standalone.txt")
    with pytest.raises(controller.BackupError) as relative_error:
        controller.verify_source_identity(env.policy)
    assert relative_error.value.code == "invalid_selection"
    relative_escape.unlink()

    dangling_escape = env.mount / "approved_dir" / "dangling_escape"
    dangling_escape.symlink_to("../missing-target")
    with pytest.raises(controller.BackupError) as dangling_error:
        controller.verify_source_identity(env.policy)
    assert dangling_error.value.code == "invalid_selection"
    dangling_escape.unlink()

    inner_link = env.mount / "approved_dir" / "inner_link"
    inner_link.symlink_to("doc.txt")
    snapshot = controller.verify_source_identity(env.policy)
    assert snapshot.resolved_paths == (str(env.mount / "approved_dir"),)


def test_verify_source_identity_rejects_nested_mount_entry_and_device_change(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    child_mount = env.mount / "approved_dir"
    env.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
        f"{env.mount_id + 1} {env.mount_id} 0:51 / {child_mount} ro,relatime - zfs {DATASET}/child ro,noatime\n"
    )
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"

    env.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
    )
    real_stat = os.stat

    def altered_stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if path == "doc.txt" and "dir_fd" in kwargs:
            values = list(result)
            values[2] = result.st_dev + 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(controller.os, "stat", altered_stat)
    with pytest.raises(controller.BackupError) as device_error:
        controller.verify_source_identity(env.policy)
    assert device_error.value.code == "invalid_selection"


@pytest.mark.parametrize("field", ["mount_id", "st_dev", "pool_guid"])
def test_post_backup_source_change_fails_closed_without_promotion(tmp_path, controller, monkeypatch, field):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    original_verify = controller.verify_source_identity
    calls = []

    def changed_verify(policy, **kwargs):
        snapshot = original_verify(policy, **kwargs)
        calls.append(snapshot)
        if len(calls) == 2:
            if field == "pool_guid":
                return dataclasses.replace(snapshot, pool_guid="1000000000000002")
            return dataclasses.replace(snapshot, **{field: getattr(snapshot, field) + 1})
        return snapshot

    monkeypatch.setattr(controller, "verify_source_identity", changed_verify)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "source_changed"
    assert len(calls) == 2
    assert fake.operation_calls("tag") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["last_pilot_success_timestamp"] == prior["last_pilot_success_timestamp"]
    assert state["last_processed_bytes"] == prior["last_processed_bytes"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_last_complete_success_timestamp_seconds"] == prior["last_complete_success_timestamp"]
    assert metrics['offsite_backup_operation_failed{operation="backup"}'] == 1


@pytest.mark.parametrize("scenario", ["snapshot_guid", "pin_mismatch"])
def test_post_backup_snapshot_guid_or_pin_mismatch_fails_closed_without_promotion(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    if scenario == "snapshot_guid":
        expected_code = "source_identity_mismatch"

        def rotate_guid(fake_obj):
            env.snapshot_guid = "2000000000000002"

        fake.backup_callback = rotate_guid
    else:
        expected_code = "source_identity_mismatch"
        original_verify = controller.verify_source_identity

        def changed_pin(policy, **kwargs):
            if kwargs.get("stage") == "post":
                bad_fd = os.open(tmp_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    return original_verify(policy, **{**kwargs, "pin_fd": bad_fd})
                finally:
                    os.close(bad_fd)
            return original_verify(policy, **kwargs)

        monkeypatch.setattr(controller, "verify_source_identity", changed_pin)

    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == expected_code
    assert fake.operation_calls("tag") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert not list(controller._receipts_dir(env.policy).glob("*.json"))


def test_multiday_initial_seeding_past_start_age_blocks_promotion_after_retention_expiry(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    clock = {"now": float(int(time.time()))}
    fake_clock = SimpleNamespace(
        time=lambda: clock["now"],
        monotonic=time.monotonic,
        sleep=time.sleep,
    )
    monkeypatch.setattr(controller, "time", fake_clock)
    fake = FakeRestic(env)

    def advance_clock(fake_obj):
        clock["now"] += 700000

    fake.backup_callback = advance_clock
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "snapshot_retention_exceeded"
    state = read_recovery_state(controller, env)
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["source_snapshot_age_seconds"] >= 700000
    assert state["source_snapshot_retention_exceeded"] == 1
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_source_snapshot_age_seconds"] >= 700000
    assert metrics["offsite_backup_source_snapshot_retention_exceeded"] == 1
    assert fake.operation_calls("tag") == []


def test_backup_start_age_fails_closed_and_explicit_same_snapshot_resumption_succeeds(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    env.snapshot_creation = int(time.time()) - 100000
    install_identity_execute(controller, monkeypatch, env)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)

    with pytest.raises(controller.BackupError) as stale:
        controller.backup(env.policy, "complete")
    assert stale.value.code == "snapshot_stale"
    assert fake.operation_calls("backup") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["in_progress"]["backup"] == 0
    assert list(controller._receipts_dir(env.policy).glob("*.json")) == []

    resumption_sha = selection_sha256(env.selection_entries)
    result = controller.backup(
        env.policy,
        "complete",
        resume_snapshot_guid=env.snapshot_guid,
        resume_repository_id=HEX_A,
        resume_selection_sha256=resumption_sha,
    )
    assert result == HEX_C
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"]["snapshot_id"] == HEX_C
    assert state["operation_failed"]["backup"] == 0
    assert state["last_run_success"]["backup"] == 1
    receipt_files = sorted(controller._receipts_dir(env.policy).glob("*.json"))
    assert len(receipt_files) == 1
    assert stat.S_IMODE(receipt_files[0].stat().st_mode) == 0o600
    receipt = json.loads(receipt_files[0].read_text())
    assert receipt["resumed_snapshot_continuation"] is True
    assert receipt["resumed_snapshot_guid"] == env.snapshot_guid
    assert receipt["snapshot_guid"] == env.snapshot_guid
    assert receipt["selection_sha256"] == resumption_sha


@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("partial", "invalid_resume_approval"),
        ("invalid_format", "invalid_resume_approval"),
        ("wrong_repository", "resume_binding_mismatch"),
        ("wrong_snapshot_guid", "resume_binding_mismatch"),
        ("wrong_selection", "resume_binding_mismatch"),
        ("live_dataset", "invalid_policy"),
        ("beyond_retention", "snapshot_stale"),
        ("capacity_exceeded", "pool_capacity_exceeded"),
    ],
)
def test_explicit_resumption_rejects_invalid_unbound_or_unsafe_approval(tmp_path, controller, monkeypatch, scenario, expected_code):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    resumption_sha = selection_sha256(env.selection_entries)
    kwargs = {
        "resume_snapshot_guid": env.snapshot_guid,
        "resume_repository_id": HEX_A,
        "resume_selection_sha256": resumption_sha,
    }
    response = None
    if scenario == "partial":
        kwargs = {"resume_snapshot_guid": env.snapshot_guid}
    elif scenario == "invalid_format":
        kwargs["resume_selection_sha256"] = "A" * 64
    elif scenario == "wrong_repository":
        kwargs["resume_repository_id"] = HEX_B
    elif scenario == "wrong_snapshot_guid":
        kwargs["resume_snapshot_guid"] = "2000000000000099"
    elif scenario == "wrong_selection":
        kwargs["resume_selection_sha256"] = HEX_C
    elif scenario == "live_dataset":
        env.policy["source"]["view_mode"] = "live_dataset"
        env.mountinfo.write_text(f"{env.mount_id} 1 0:50 / {env.mount} rw,relatime shared:1 - zfs {DATASET} rw,noatime\n")
    elif scenario == "beyond_retention":
        env.snapshot_creation = int(time.time()) - 700000
    elif scenario == "capacity_exceeded":
        response = f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t85%\t1000000000000\n".encode()
    install_identity_execute(controller, monkeypatch, env, response=response)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete", **kwargs)
    assert error.value.code == expected_code
    assert fake.operation_calls("backup") == []
    assert fake.operation_calls("tag") == []
    assert list(controller._receipts_dir(env.policy).glob("*.json")) == []
    if scenario not in {"partial", "invalid_format", "live_dataset"}:
        state = read_recovery_state(controller, env)
        assert state["last_complete_backup"] == prior["last_complete_backup"]
        assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
        assert state["operation_failed"]["backup"] == 1
        assert state["last_run_success"]["backup"] == 0
        assert state["in_progress"]["backup"] == 0


@pytest.mark.parametrize("scenario", ["capacity", "free", "health", "retention"])
def _probe_reply_pool(policy, env, scope, target, *, capacity=12, health="ONLINE", free=1_000_000_000_000):
    return {
        "schema_version": 1,
        "operation": "pool_status",
        "nonce": "0" * 64,
        "policy_generation": policy["policy_generation"],
        "scope": scope,
        "target": dict(target),
        "pool": env.policy["source"]["pool"],
        "pool_guid": env.policy["source"]["pool_guid"],
        "health": health,
        "capacity_percent": capacity,
        "free_bytes": free,
    }


def _probe_reply_snapshot(policy, env, scope, target):
    kind = target["kind"]
    return {
        "schema_version": 1,
        "operation": "snapshot_identity",
        "nonce": "0" * 64,
        "policy_generation": policy["policy_generation"],
        "scope": scope,
        "target": dict(target),
        "dataset": target["dataset"],
        "snapshot": target["snapshot"],
        "kind": kind,
        "snapshot_type": "snapshot",
        "snapshot_guid": env.snapshot_guid if kind == "original" else env.staging_snapshot_guid,
        "creation": env.snapshot_creation if kind == "original" else env.staging_snapshot_creation,
    }


@pytest.mark.parametrize("scenario", ["capacity", "free", "health", "retention", "probe_loss", "identity"])
def test_mid_backup_watchdog_stops_and_fails_closed_on_pool_or_retention_breach(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path)
    if scenario == "free":
        env.policy["source"]["min_pool_free_bytes"] = 500_000_000_000
    clock = {"now": float(int(time.time()))}
    if scenario == "retention":
        env.snapshot_creation = int(clock["now"]) - 60
        monkeypatch.setattr(
            controller,
            "time",
            SimpleNamespace(time=lambda: clock["now"], monotonic=time.monotonic, sleep=time.sleep),
        )
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    install_identity_execute(controller, monkeypatch, env)
    pool_calls = []

    def fake_query(policy, operation, target, *, scope, timeout=None):
        if operation == "pool_status":
            pool_calls.append(timeout)
            if len(pool_calls) == 1:
                return _probe_reply_pool(policy, env, scope, target)
            if scenario == "probe_loss":
                raise controller.BackupError("metadata_probe_unavailable", "probe connection lost")
            if scenario == "capacity":
                return _probe_reply_pool(policy, env, scope, target, capacity=85)
            if scenario == "free":
                return _probe_reply_pool(policy, env, scope, target, free=1_000_000)
            if scenario == "health":
                return _probe_reply_pool(policy, env, scope, target, health="DEGRADED")
            return _probe_reply_pool(policy, env, scope, target)
        return _probe_reply_snapshot(policy, env, scope, target)

    monkeypatch.setattr(controller, "query_metadata_probe", fake_query)
    real_open = os.open
    mount_fds = []

    def tracking_open(path, flags, *args, **kwargs):
        descriptor = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == str(env.mount):
            mount_fds.append(descriptor)
        return descriptor

    monkeypatch.setattr(controller.os, "open", tracking_open)
    fake = FakeRestic(env)

    def trigger_mid_backup_watchdog(fake_obj):
        assert fake_obj.backup_watchdog is not None
        assert fake_obj.backup_watchdog_interval == 900
        if scenario == "retention":
            clock["now"] += 700000
        if scenario == "identity":
            env.snapshot_guid = "2000000000000002"
        fake_obj.backup_watchdog()

    fake.backup_callback = trigger_mid_backup_watchdog
    monkeypatch.setattr(controller, "run_restic", fake)
    expected_codes = {
        "capacity": "pool_capacity_exceeded",
        "free": "pool_capacity_exceeded",
        "health": "source_identity_mismatch",
        "retention": "snapshot_retention_exceeded",
        "probe_loss": "source_identity_failed",
        "identity": "source_identity_mismatch",
    }
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == expected_codes[scenario]
    assert len(pool_calls) >= 2
    assert fake.operation_calls("tag") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["in_progress"]["backup"] == 0
    assert list(env.runtime_dir.glob("paths-*")) == []
    assert list(controller._receipts_dir(env.policy).glob("*.json")) == []
    assert mount_fds
    for descriptor in mount_fds:
        with pytest.raises(OSError):
            os.fstat(descriptor)
    if scenario == "retention":
        assert state["source_snapshot_retention_exceeded"] == 1
        assert state["source_snapshot_age_seconds"] >= 700000
        metrics = parse_metrics(env.metrics_file.read_text())
        assert metrics["offsite_backup_source_snapshot_retention_exceeded"] == 1
        assert metrics["offsite_backup_source_snapshot_age_seconds"] >= 700000
    lock_path = controller._operation_lock_path(env.policy)
    descriptor = real_open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def test_post_backup_pool_capacity_breach_fails_closed_without_promotion(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    install_identity_execute(controller, monkeypatch, env)
    pool_calls = []

    def fake_query(policy, operation, target, *, scope, timeout=None):
        if operation == "pool_status":
            pool_calls.append(timeout)
            if len(pool_calls) == 1:
                return _probe_reply_pool(policy, env, scope, target)
            return _probe_reply_pool(policy, env, scope, target, capacity=85)
        return _probe_reply_snapshot(policy, env, scope, target)

    monkeypatch.setattr(controller, "query_metadata_probe", fake_query)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "pool_capacity_exceeded"
    assert len(pool_calls) == 2
    assert fake.operation_calls("tag") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["in_progress"]["backup"] == 0
    assert list(controller._receipts_dir(env.policy).glob("*.json")) == []


def test_snapshot_view_enforces_read_only_snapshot_freshness_and_capacity(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    snapshot = controller.verify_source_identity(env.policy, stage="pre")
    assert snapshot.view_mode == "snapshot_view"
    assert snapshot.snapshot_name == env.snapshot_name
    assert snapshot.snapshot_guid == env.snapshot_guid
    assert snapshot.snapshot_creation == env.snapshot_creation
    assert snapshot.snapshot_age_seconds is not None and snapshot.snapshot_age_seconds >= 0
    assert snapshot.snapshot_retention_exceeded is False

    env.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 / {env.mount} rw,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
    )
    with pytest.raises(controller.BackupError) as writable:
        controller.verify_source_identity(env.policy)
    assert writable.value.code == "source_not_read_only"

    env.mountinfo.write_text(f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET} ro,noatime\n")
    with pytest.raises(controller.BackupError) as live:
        controller.verify_source_identity(env.policy)
    assert live.value.code == "source_identity_mismatch"

    env.mountinfo.write_text(f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET}@unexpected ro,noatime\n")
    with pytest.raises(controller.BackupError) as name_error:
        controller.verify_source_identity(env.policy)
    assert name_error.value.code == "snapshot_name_invalid"
    env.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
    )

    now = int(time.time())
    env.snapshot_creation = now - 700000
    with pytest.raises(controller.BackupError) as stale:
        controller.verify_source_identity(env.policy, stage="pre")
    assert stale.value.code == "snapshot_stale"
    with pytest.raises(controller.BackupError) as stale_post:
        controller.verify_source_identity(env.policy, stage="post")
    assert stale_post.value.code == "snapshot_retention_exceeded"

    env.snapshot_creation = now + 120
    with pytest.raises(controller.BackupError) as clock_error:
        controller.verify_source_identity(env.policy)
    assert clock_error.value.code == "snapshot_clock_invalid"

    env.snapshot_creation = now + 10
    with pytest.raises(controller.BackupError) as future:
        controller.verify_source_identity(env.policy)
    assert future.value.code == "snapshot_stale_or_future"

    env.snapshot_creation = now - 60
    install_identity_execute(
        controller,
        monkeypatch,
        env,
        response=f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t81%\t1000000000000\n".encode(),
    )
    with pytest.raises(controller.BackupError) as capacity:
        controller.verify_source_identity(env.policy, stage="pre")
    assert capacity.value.code == "pool_capacity_exceeded"

    env.policy["source"]["min_pool_free_bytes"] = 2000000000000
    install_identity_execute(
        controller,
        monkeypatch,
        env,
        response=f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t10%\t1000000000000\n".encode(),
    )
    with pytest.raises(controller.BackupError) as free_floor:
        controller.verify_source_identity(env.policy, stage="pre")
    assert free_floor.value.code == "pool_capacity_exceeded"


def test_live_dataset_mode_is_rejected_for_managed_sources(tmp_path, controller):
    env = build_environment(tmp_path)
    env.policy["source"]["view_mode"] = "live_dataset"
    with pytest.raises(controller.BackupError) as error:
        controller.validate_policy(env.policy)
    assert error.value.code == "invalid_policy"
    with pytest.raises(controller.BackupError) as verify_error:
        controller.verify_source_identity(env.policy)
    assert verify_error.value.code == "invalid_policy"


def test_candidate_and_promoted_snapshot_require_snapshot_guid_tag(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(
        env,
        candidate_tags=lambda fake_obj: [tag for tag in fake_obj._default_tags(candidate=True) if not tag.startswith("zfs-snap-guid:")],
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as candidate_error:
        controller.backup(env.policy, "complete")
    assert candidate_error.value.code == "candidate_snapshot_invalid"

    fake = FakeRestic(
        env,
        promoted_tags=lambda fake_obj: [
            tag for tag in fake_obj._default_tags(state="complete", mode="complete") if not tag.startswith("zfs-snap-guid:")
        ],
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as promoted_error:
        controller.backup(env.policy, "complete")
    assert promoted_error.value.code == "promoted_snapshot_invalid"


def test_restore_verify_representative_include_subset_and_receipt(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    target = tmp_path / "verify_target"
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    manifest = {
        "approved_dir/doc.txt": hashlib.sha256(DOC_CONTENT.encode()).hexdigest(),
        "standalone.txt": hashlib.sha256(STANDALONE_CONTENT.encode()).hexdigest(),
    }
    manifest_file = tmp_path / "manifest.json"
    write_json(manifest_file, manifest, 0o600)
    include_holder = {}

    def restore_callback(destination):
        include_index = fake.restore_args.index("--include-file")
        include_path = Path(fake.restore_args[include_index + 1])
        include_holder["path"] = include_path
        include_holder["content"] = include_path.read_text()
        include_holder["mode"] = stat.S_IMODE(include_path.stat().st_mode)
        for relative, content in (
            ("approved_dir/doc.txt", DOC_CONTENT),
            ("standalone.txt", STANDALONE_CONTENT),
        ):
            path = destination / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

    fake = FakeRestic(
        env,
        snapshot_records={HEX_C: snapshot_record(env, mode="complete", state="complete")},
        restore_callback=restore_callback,
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    receipt = controller.restore_verify(env.policy, HEX_C, target, manifest_file, representative=True)
    assert "--include" not in fake.restore_args
    assert include_holder["mode"] == 0o600
    assert include_holder["content"].splitlines() == ["/approved_dir/doc.txt", "/standalone.txt"]
    assert include_holder["path"].name.startswith("include-")
    assert not include_holder["path"].exists()
    assert list(env.runtime_dir.glob("include-*")) == []
    assert list(env.state_dir.rglob("include-*")) == []
    joined_args = " ".join(fake.restore_args)
    for manifest_path in manifest:
        assert manifest_path not in joined_args
    assert "--no-cache" in fake.restore_args
    assert receipt["representative_subset"] is True
    assert receipt["verified_file_count"] == 2


def test_representative_include_file_escapes_special_paths_and_cleans_up_on_failure(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    target = tmp_path / "verify_target"
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    manifest = {
        "a [1] *?.txt": "0" * 64,
        "dir with spaces/sub [x]/f?.txt": "1" * 64,
        "back\\slash.txt": "2" * 64,
        "#hash.txt": "3" * 64,
        "!bang.txt": "4" * 64,
    }
    manifest_file = tmp_path / "special_manifest.json"
    write_json(manifest_file, manifest, 0o600)
    holder = {}

    def restore_callback(destination):
        include_index = fake.restore_args.index("--include-file")
        include_path = Path(fake.restore_args[include_index + 1])
        holder["path"] = include_path
        holder["content"] = include_path.read_text()
        holder["mode"] = stat.S_IMODE(include_path.stat().st_mode)
        raise RuntimeError("synthetic restore failure")

    fake = FakeRestic(
        env,
        snapshot_records={HEX_C: snapshot_record(env, mode="complete", state="complete")},
        restore_callback=restore_callback,
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(RuntimeError):
        controller.restore_verify(env.policy, HEX_C, target, manifest_file, representative=True)
    assert holder["mode"] == 0o600
    assert holder["content"].splitlines() == [
        "/!bang.txt",
        "/#hash.txt",
        "/a \\[1\\] \\*\\?.txt",
        "/back\\\\slash.txt",
        "/dir with spaces/sub \\[x\\]/f\\?.txt",
    ]
    assert not holder["path"].exists()
    assert list(env.runtime_dir.glob("include-*")) == []
    assert list(env.state_dir.rglob("include-*")) == []
    assert controller._escape_restic_include_pattern("a [1] *?\\#!.txt") == "/a \\[1\\] \\*\\?\\\\#!.txt"
    state = read_recovery_state(controller, env)
    assert state["operation_failed"]["restore_verify"] == 1
    assert state["in_progress"]["restore_verify"] == 0


@pytest.mark.parametrize(
    "bad_path",
    [
        " leading.txt",
        "trailing.txt ",
        " padded/path.txt ",
        "\ttab.txt",
        "new\nline.txt",
        "carriage\rreturn.txt",
        "nul\x00byte.txt",
        "../escape.txt",
        "/absolute.txt",
        "a//double.txt",
        "a/./dot.txt",
        "a/../dotdot.txt",
        "directory/",
    ],
)
def test_expected_manifest_rejects_unsupported_relative_paths(controller, bad_path):
    with pytest.raises(controller.BackupError) as error:
        controller.load_expected_manifest({bad_path: "0" * 64})
    assert error.value.code == "invalid_expected_manifest"


def test_restore_target_requires_private_parent(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {"standalone.txt": "0" * 64}, 0o600)

    public_parent = tmp_path / "public"
    public_parent.mkdir(mode=0o755)
    public_parent.chmod(0o755)
    child = public_parent / "target"
    child.mkdir(mode=0o700)
    child.chmod(0o700)
    with pytest.raises(controller.BackupError) as error:
        controller.restore_verify(env.policy, HEX_C, child, manifest)
    assert error.value.code == "restore_parent_not_private"

    symlink_parent = tmp_path / "link_parent"
    symlink_parent.symlink_to(public_parent, target_is_directory=True)
    via_link = symlink_parent / "target"
    with pytest.raises(controller.BackupError):
        controller.restore_verify(env.policy, HEX_C, via_link, manifest)

    private_parent = tmp_path / "private"
    private_parent.mkdir(mode=0o700)
    private_parent.chmod(0o700)
    private_target = private_parent / "target"
    private_target.mkdir(mode=0o700)
    private_target.chmod(0o700)

    def restore_callback(destination):
        (destination / "standalone.txt").write_text(STANDALONE_CONTENT)

    fake = FakeRestic(
        env,
        snapshot_records={HEX_C: snapshot_record(env, mode="complete", state="complete")},
        restore_callback=restore_callback,
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    verified_manifest = tmp_path / "manifest_ok.json"
    write_json(
        verified_manifest,
        {"standalone.txt": hashlib.sha256(STANDALONE_CONTENT.encode()).hexdigest()},
        0o600,
    )
    receipt = controller.restore_verify(env.policy, HEX_C, private_target, verified_manifest)
    assert receipt["snapshot_state"] == "complete"


def test_controller_lock_requires_existing_root_safe_lock_file_and_validates_inside_lock(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    env.policy["lock_wait_seconds"] = 0
    install_identity_execute(controller, monkeypatch, env)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)

    original_lock = env.lock_file.read_text()
    env.lock_file.unlink()
    with pytest.raises(controller.BackupError) as missing:
        controller.check(env.policy)
    assert missing.value.code == "lock_failed"
    assert not env.lock_file.exists()
    write_text(env.lock_file, original_lock, 0o660)

    hardlink = env.lock_dir / "second.lock"
    os.link(env.lock_file, hardlink)
    try:
        with pytest.raises(controller.BackupError) as linked:
            controller.check(env.policy)
        assert linked.value.code == "lock_failed"
    finally:
        hardlink.unlink()

    env.lock_dir.chmod(0o775)
    try:
        with pytest.raises(controller.BackupError) as writable_dir:
            controller.check(env.policy)
        assert writable_dir.value.code == "lock_failed"
    finally:
        env.lock_dir.chmod(0o750)

    invalid_policy = copy.deepcopy(env.policy)
    invalid_policy["repository_file"] = str(tmp_path / "missing_repository")
    holder = os.open(env.lock_file, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(controller.BackupError) as lock_first:
            controller.check(invalid_policy)
        assert lock_first.value.code == "lock_timeout"
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        os.close(holder)


def test_operation_lock_opens_parent_with_path_directory_flags_and_lock_uses_dir_fd(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    real_open = os.open
    real_fstat = os.fstat
    opened = []
    fstat_descriptors = []

    def tracking_open(path, flags, *args, **kwargs):
        descriptor = real_open(path, flags, *args, **kwargs)
        opened.append((path, flags, kwargs.get("dir_fd"), descriptor))
        return descriptor

    def tracking_fstat(descriptor):
        result = real_fstat(descriptor)
        fstat_descriptors.append(descriptor)
        return result

    monkeypatch.setattr(controller.os, "open", tracking_open)
    monkeypatch.setattr(controller.os, "fstat", tracking_fstat)
    with controller.operation_lock(env.policy):
        pass

    parent_opens = [entry for entry in opened if Path(entry[0]) == env.lock_dir]
    assert len(parent_opens) == 1
    _parent_path, parent_flags, parent_dir_fd, parent_fd = parent_opens[0]
    assert parent_dir_fd is None
    if hasattr(os, "O_PATH"):
        assert parent_flags & os.O_PATH
    assert parent_flags & os.O_DIRECTORY
    assert parent_flags & os.O_NOFOLLOW
    assert parent_flags & os.O_CLOEXEC
    assert not (parent_flags & (os.O_WRONLY | os.O_RDWR))

    lock_opens = [entry for entry in opened if entry[2] == parent_fd]
    assert len(lock_opens) == 1
    lock_path, lock_flags, lock_dir_fd, lock_fd = lock_opens[0]
    assert lock_path == env.lock_file.name
    assert lock_dir_fd == parent_fd
    assert lock_flags & os.O_RDWR
    assert lock_flags & os.O_NOFOLLOW
    assert parent_fd in fstat_descriptors
    assert lock_fd in fstat_descriptors


def test_main_acquires_lock_before_repository_policy_validation(tmp_path, controller, caplog, monkeypatch):
    env = build_environment(tmp_path)
    env.policy["lock_wait_seconds"] = 0
    env.policy["repository_file"] = str(tmp_path / "missing_repository_file")
    write_json(env.policy_file, env.policy)
    managed_policy = install_managed_runtime(controller, monkeypatch, env)
    holder = os.open(env.lock_file, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            assert controller.main(["--config", str(managed_policy), "check"]) == 1
        assert "lock_timeout" in caplog.text
        assert "invalid_policy" not in caplog.text
        assert not controller._recovery_state_path(env.policy).exists()
    finally:
        fcntl.flock(holder, fcntl.LOCK_UN)
        os.close(holder)


def test_main_fails_closed_when_lock_path_changes_after_lock_bootstrap(tmp_path, controller, monkeypatch, caplog):
    env = build_environment(tmp_path)
    drift_lock = env.lock_dir / "drifted.lock"
    write_text(drift_lock, "", 0o660)
    managed_policy = install_managed_runtime(controller, monkeypatch, env)
    original_load = controller.load_policy

    def drifting_load(*args, **kwargs):
        policy = original_load(*args, **kwargs)
        policy["lock_file"] = str(drift_lock)
        return policy

    monkeypatch.setattr(controller, "load_policy", drifting_load)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "check"]) == 1
    assert "lock_failed" in caplog.text
    assert "lock path changed during validation" in caplog.text
    assert not controller._recovery_state_path(env.policy).exists()


# ---------------------------------------------------------------------------
# Privacy and explicit inclusion allowlist
# ---------------------------------------------------------------------------


def test_backup_selection_missing_symlink_and_loose_permissions_rejected(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path, selection_mode=0o644)
    install_identity_execute(controller, monkeypatch, env)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)

    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "invalid_selection"

    env.selection_file.chmod(0o660)
    with pytest.raises(controller.BackupError) as group_write_error:
        controller.backup(env.policy, "complete")
    assert group_write_error.value.code == "invalid_selection"

    env.selection_file.chmod(0o600)
    real_selection = tmp_path / "real_selection.json"
    real_selection.write_text(env.selection_file.read_text())
    real_selection.chmod(0o600)
    env.selection_file.unlink()
    env.selection_file.symlink_to(real_selection)
    with pytest.raises(controller.BackupError) as symlink_error:
        controller.backup(env.policy, "complete")
    assert symlink_error.value.code == "invalid_selection"

    env.selection_file.unlink()
    with pytest.raises(controller.BackupError) as missing_error:
        controller.backup(env.policy, "complete")
    assert missing_error.value.code == "invalid_selection"


@pytest.mark.parametrize("operation", ["init", "check", "restore", "restore-verify"])
def test_operations_without_selection_requirement_succeed_when_selection_missing(tmp_path, controller, monkeypatch, operation):
    env = build_environment(tmp_path, expected_repository_id="" if operation == "init" else HEX_A)
    env.selection_file.unlink()
    env.pilot_selection_file.unlink()
    if operation == "init":
        calls = []

        def fake_restic(policy, *args, timeout, **kwargs):
            calls.append(args)
            if args[:2] == ("cat", "config"):
                if sum(1 for call in calls if call[:2] == ("cat", "config")) == 1:
                    raise controller.CommandFailure("restic", 10)
                return json.dumps({"id": HEX_A}).encode()
            if args[0] == "init":
                return b""
            raise AssertionError(args)

        monkeypatch.setattr(controller, "run_restic", fake_restic)
        monkeypatch.setattr(controller, "execute", lambda argv, *, timeout, env=None, **kwargs: b"")
        result = controller.init_repository(env.policy, True)
        assert result["result"] == "INITIALIZED"
    else:
        target = tmp_path / "target"
        target.mkdir(mode=0o700)
        if operation == "restore-verify":

            def restore_callback(destination):
                (destination / "standalone.txt").write_text(STANDALONE_CONTENT)

            fake = FakeRestic(
                env,
                snapshot_records={HEX_C: snapshot_record(env, mode="complete", state="complete")},
                restore_callback=restore_callback,
            )
            monkeypatch.setattr(controller, "run_restic", fake)
            manifest_file = tmp_path / "manifest.json"
            write_json(
                manifest_file,
                {"standalone.txt": hashlib.sha256(STANDALONE_CONTENT.encode()).hexdigest()},
                0o600,
            )
            receipt = controller.restore_verify(env.policy, HEX_C, target, manifest_file)
            assert receipt["snapshot_state"] == "complete"
        elif operation == "restore":
            fake = FakeRestic(env)
            monkeypatch.setattr(controller, "run_restic", fake)
            controller.restore(env.policy, HEX_C, target)
            assert len(fake.operation_calls("restore")) == 1
        else:
            fake = FakeRestic(env)
            monkeypatch.setattr(controller, "run_restic", fake)
            controller.check(env.policy)
            assert len(fake.operation_calls("check")) == 1
    assert not env.selection_file.exists()
    assert not env.pilot_selection_file.exists()


@pytest.mark.parametrize(
    "selection",
    [
        {"version": 1, "entries": []},
        {"version": 2, "entries": ["approved_dir"]},
        {"version": True, "entries": ["approved_dir"]},
        {"version": 1, "entries": ["approved_dir", 3]},
        {"version": 1, "entries": ["."]},
        {"version": 1, "entries": ["./"]},
        {"version": 1, "entries": ["/"]},
        {"version": 1, "entries": [".."]},
        {"version": 1, "entries": ["/approved_dir"]},
        {"version": 1, "entries": ["approved_dir/"]},
        {"version": 1, "entries": ["approved_dir//doc.txt"]},
        {"version": 1, "entries": ["approved_dir/../standalone.txt"]},
        {"version": 1, "entries": ["*"]},
        {"version": 1, "entries": ["photo?.bin"]},
        {"version": 1, "entries": ["[ab]"]},
        {"version": 1, "entries": ["approved_dir", "approved_dir"]},
        {"version": 1, "entries": ["approved_dir", "approved_dir/nested"]},
        {"version": 1, "entries": ["   "]},
        {"version": 1, "entries": ["approved_dir\nstandalone.txt"]},
        {"version": 1, "entries": ["approved_dir", "standalone.txt\x00"]},
    ],
)
def test_selection_rejects_empty_schema_broad_duplicate_and_overlap(tmp_path, controller, selection):
    env = build_environment(tmp_path, selection_content=json.dumps(selection), selection_mode=0o600)
    with pytest.raises(controller.BackupError) as error:
        controller.load_and_validate_selection(env.selection_file, env.mount, os.lstat(env.mount).st_dev)
    assert error.value.code == "invalid_selection"
    message = str(error.value)
    assert "approved_dir" not in message
    assert "standalone.txt" not in message


# ---------------------------------------------------------------------------
# Repository and initialization safety
# ---------------------------------------------------------------------------


def test_init_refuses_without_confirm_empty_target(tmp_path, controller, monkeypatch, caplog):
    env = build_environment(tmp_path)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.init_repository(env.policy, False)
    assert error.value.code == "confirmation_required"
    assert fake.calls == []
    managed_policy = install_managed_runtime(controller, monkeypatch, env, unit="manual-init")
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "init"]) == 1
    assert "confirmation_required" in caplog.text
    assert fake.calls == []


@pytest.mark.parametrize(
    ("code", "expected_message"),
    [
        (12, "password rejected"),
        (1, "backend error"),
        (2, "backend error"),
        (99, "backend error"),
    ],
)
def test_init_refuses_password_transport_or_ambiguous_probe(tmp_path, controller, monkeypatch, code, expected_message):
    env = build_environment(tmp_path)
    fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", code)])
    lsf_calls = []
    monkeypatch.setattr(controller, "run_restic", fake)
    monkeypatch.setattr(
        controller,
        "execute",
        lambda argv, *, timeout, env=None, **kwargs: lsf_calls.append(argv) or b"",
    )
    with pytest.raises(controller.BackupError) as error:
        controller.init_repository(env.policy, True)
    assert expected_message in str(error.value)
    assert len(fake.probe_calls()) == 1
    assert fake.operation_calls("init") == []
    assert lsf_calls == []


def test_init_does_not_reinitialize_and_checks_expected_id(tmp_path, controller, monkeypatch, capsys):
    env = build_environment(tmp_path, expected_repository_id=HEX_A)
    fake = FakeRestic(env, repo_id=HEX_A)
    monkeypatch.setattr(controller, "run_restic", fake)
    managed_policy = install_managed_runtime(controller, monkeypatch, env, unit="manual-init")
    assert controller.main(["--config", str(managed_policy), "init", "--confirm-empty-target"]) == 0
    assert f"OFFSITE_BACKUP_RESULT=ALREADY_INITIALIZED REPOSITORY_ID={HEX_A}" in capsys.readouterr().out
    assert fake.operation_calls("init") == []
    assert len(fake.probe_calls()) == 1

    env.policy["expected_repository_id"] = HEX_B
    write_json(env.policy_file, env.policy)
    fake2 = FakeRestic(env, repo_id=HEX_A)
    monkeypatch.setattr(controller, "run_restic", fake2)
    with pytest.raises(controller.BackupError) as error:
        controller.init_repository(env.policy, True)
    assert error.value.code == "repository_identity_mismatch"
    assert fake2.operation_calls("init") == []


@pytest.mark.parametrize(
    ("lsf_result", "expected_code"),
    [
        ("error", "target_not_verified_empty"),
        ("timeout", "target_not_verified_empty"),
        ("stray-file\n", "target_not_empty"),
    ],
)
def test_init_exit10_requires_positive_empty_target_confirmation(tmp_path, controller, monkeypatch, lsf_result, expected_code):
    env = build_environment(tmp_path, expected_repository_id="")
    fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 10)])
    lsf_calls = []

    def fake_lsf(argv, *, timeout, env=None, **kwargs):
        lsf_calls.append((list(argv), timeout, dict(env or {})))
        if lsf_result == "error":
            raise controller.CommandFailure("rclone", 3)
        if lsf_result == "timeout":
            raise controller.CommandTimeout("rclone", timeout)
        return lsf_result.encode()

    monkeypatch.setattr(controller, "run_restic", fake)
    monkeypatch.setattr(controller, "execute", fake_lsf)
    with pytest.raises(controller.BackupError) as error:
        controller.init_repository(env.policy, True)
    assert error.value.code == expected_code
    assert len(lsf_calls) == 1
    argv, _timeout, environment = lsf_calls[0]
    assert argv[:2] == [env.policy["rclone_path"], "lsf"]
    assert "--max-depth" in argv and argv[argv.index("--max-depth") + 1] == "1"
    assert "--config" in argv and argv[argv.index("--config") + 1] == str(env.rclone_config_file)
    assert "--timeout" in argv and argv[argv.index("--timeout") + 1] == "60s"
    assert "--contimeout" in argv and argv[argv.index("--contimeout") + 1] == "30s"
    assert argv[-1] == f"{REMOTE_NAME}:{REPOSITORY_PATH}"
    assert environment["RCLONE_CONFIG"] == str(env.rclone_config_file)
    assert environment["RESTIC_CACHE_DIR"] == str(env.cache_dir)
    assert fake.operation_calls("init") == []


def test_init_exit10_succeeds_only_after_empty_lsf_and_confirms_identity(tmp_path, controller, monkeypatch, capsys):
    env = build_environment(tmp_path, expected_repository_id="")
    env.policy["backup_timeout_seconds"] = 6000
    env.policy["probe_timeout_seconds"] = 30
    write_json(env.policy_file, env.policy)
    calls = []
    init_timeouts = []

    def fake_restic(policy, *args, timeout, **kwargs):
        calls.append(args)
        if args[:2] == ("cat", "config"):
            cat_calls = sum(1 for call in calls if call[:2] == ("cat", "config"))
            if cat_calls == 1:
                raise controller.CommandFailure("restic", 10)
            return json.dumps({"id": HEX_A}).encode()
        if args[0] == "init":
            init_timeouts.append(timeout)
            return b""
        raise AssertionError(args)

    lsf_calls = []

    def fake_execute(argv, *, timeout, env=None, **kwargs):
        lsf_calls.append(list(argv))
        return b""

    monkeypatch.setattr(controller, "run_restic", fake_restic)
    monkeypatch.setattr(controller, "execute", fake_execute)
    managed_policy = install_managed_runtime(controller, monkeypatch, env, unit="manual-init")
    assert controller.main(["--config", str(managed_policy), "init", "--confirm-empty-target"]) == 0
    assert f"OFFSITE_BACKUP_RESULT=INITIALIZED REPOSITORY_ID={HEX_A}" in capsys.readouterr().out
    assert len(lsf_calls) == 1
    assert [call[0] for call in calls] == ["cat", "init", "cat"]
    assert len(init_timeouts) == 1
    assert 0 < init_timeouts[0] <= 120 - 35
    identity_path = env.state_dir / "state" / "repository_identity.json"
    assert identity_path.exists()
    assert stat.S_IMODE(identity_path.stat().st_mode) == 0o600
    identity = json.loads(identity_path.read_text())
    assert identity["repository_id"] == HEX_A


@pytest.mark.parametrize("operation", ["backup", "check", "restore-verify"])
@pytest.mark.parametrize(
    ("scenario", "expected_code", "probe_calls"),
    [
        ("uninitialized", "repository_uninitialized", 1),
        ("password", "repository_password_rejected", 1),
        ("transport", "repository_probe_failed", 3),
        ("mismatch", "repository_identity_mismatch", 1),
    ],
)
def test_operations_fail_closed_on_repository_probe_errors_without_auto_init(
    tmp_path, controller, monkeypatch, operation, scenario, expected_code, probe_calls
):
    env = build_environment(tmp_path)
    env.policy["probe_max_retries"] = 2
    env.policy["probe_retry_delay_seconds"] = 7
    sleeps = []
    monkeypatch.setattr(controller.time, "sleep", lambda seconds: sleeps.append(seconds))
    if scenario == "uninitialized":
        fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 10)] * 4)
    elif scenario == "password":
        fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 12)] * 4)
    elif scenario == "transport":
        fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 1)] * 4)
    else:
        fake = FakeRestic(env, repo_id=HEX_B)
    if operation == "backup":
        install_identity_execute(controller, monkeypatch, env)
    monkeypatch.setattr(controller, "run_restic", fake)
    manifest_file = None
    if operation == "restore-verify":
        target = tmp_path / "restore_target"
        target.mkdir(mode=0o700)
        manifest_file = tmp_path / "manifest.json"
        write_json(manifest_file, {"standalone.txt": "0" * 64}, 0o600)

    with pytest.raises(controller.BackupError) as error:
        if operation == "backup":
            controller.backup(env.policy, "complete")
        elif operation == "check":
            controller.check(env.policy)
        else:
            controller.restore_verify(env.policy, HEX_C, target, manifest_file)
    assert error.value.code == expected_code
    assert len(fake.probe_calls()) == probe_calls
    assert sleeps == ([7, 7] if probe_calls == 3 else [])
    assert fake.operation_calls("init") == []
    if operation == "backup":
        assert fake.operation_calls("backup") == []
    elif operation == "check":
        assert fake.operation_calls("check") == []
    else:
        assert fake.operation_calls("restore") == []
    state = read_recovery_state(controller, env)
    assert state["last_run_success"][operation.replace("-", "_")] == 0
    assert state["operation_failed"][operation.replace("-", "_")] == 1


# ---------------------------------------------------------------------------
# Backup lifecycle, partial backups, malformed output, recovery state isolation
# ---------------------------------------------------------------------------


def test_pilot_backup_promotes_and_preserves_complete_state(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env, candidate_id=HEX_B, promoted_id=HEX_C)
    monkeypatch.setattr(controller, "run_restic", fake)
    result = controller.backup(env.policy, "pilot")
    assert result == HEX_C
    tag_args = fake.tag_args
    assert "--add" in tag_args and tag_args[tag_args.index("--add") + 1] == "state:pilot"
    assert "--remove" in tag_args and tag_args[tag_args.index("--remove") + 1] == "candidate"
    assert tag_args[-1] == HEX_B
    state = read_recovery_state(controller, env)
    assert state["last_pilot_backup"]["snapshot_id"] == HEX_C
    assert state["last_pilot_backup"]["run_id"] == fake.run_id
    assert state["last_pilot_success_timestamp"] > 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["last_processed_bytes"] == prior["last_processed_bytes"]
    assert state["last_added_bytes"] == prior["last_added_bytes"]
    assert state["last_integrity_check_success_timestamp"] == prior["last_integrity_check_success_timestamp"]
    assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
    assert state["operation_failed"]["backup"] == 0
    assert state["last_run_success"]["backup"] == 1
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_last_pilot_success_timestamp_seconds"] > 0
    assert metrics["offsite_backup_last_complete_success_timestamp_seconds"] == prior["last_complete_success_timestamp"]
    receipt_file = controller._receipts_dir(env.policy) / f"{fake.run_id}.json"
    receipt = json.loads(receipt_file.read_text())
    assert receipt["snapshot_id"] == HEX_C
    assert receipt["mode"] == "pilot"
    assert "approved_dir" not in receipt_file.read_text()
    assert "standalone.txt" not in receipt_file.read_text()


def test_complete_backup_promotion_receipt_and_metrics(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env, candidate_id=HEX_B, promoted_id=HEX_C)
    monkeypatch.setattr(controller, "run_restic", fake)
    result = controller.backup(env.policy, "complete")
    assert result == HEX_C
    tag_args = fake.tag_args
    assert tag_args[tag_args.index("--add") + 1] == "state:complete"
    assert fake.promoted_query_args[-1] == f"state:complete,run:{fake.run_id}"
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"]["snapshot_id"] == HEX_C
    assert state["last_complete_backup"]["run_id"] == fake.run_id
    assert state["last_complete_success_timestamp"] > 0
    assert state["last_processed_bytes"] == 1000
    assert state["last_added_bytes"] == 250
    assert state["partial_backup_detected"] == 0
    assert state["operation_failed"]["backup"] == 0
    assert state["last_run_success"]["backup"] == 1
    assert state["last_pilot_success_timestamp"] == prior["last_pilot_success_timestamp"]
    receipt_path = controller._receipts_dir(env.policy) / f"{fake.run_id}.json"
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    receipt = json.loads(receipt_path.read_text())
    assert receipt["schema_version"] == 1
    assert receipt["operation"] == "backup"
    assert receipt["mode"] == "complete"
    assert receipt["snapshot_id"] == HEX_C
    assert receipt["run_id"] == fake.run_id
    assert (
        receipt["selection_sha256"]
        == hashlib.sha256(json.dumps(["approved_dir", "standalone.txt"], separators=(",", ":")).encode()).hexdigest()
    )
    assert receipt["source_identity"]["mount_id"] == env.mount_id
    assert receipt["view_mode"] == "snapshot_view"
    assert receipt["snapshot_guid"] == env.snapshot_guid
    assert receipt["snapshot_creation"] == env.snapshot_creation
    assert receipt["source_identity"]["snapshot_guid"] == env.snapshot_guid
    receipt_text = receipt_path.read_text()
    assert "approved_dir" not in receipt_text
    assert "standalone.txt" not in receipt_text
    assert stat.S_IMODE(env.metrics_file.stat().st_mode) == 0o644
    assert sorted(path.name for path in env.metrics_dir.iterdir()) == ["offsite_backup.prom"]
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics['offsite_backup_in_progress{operation="backup"}'] == 0
    assert metrics['offsite_backup_last_run_success{operation="backup"}'] == 1
    assert metrics["offsite_backup_last_processed_bytes"] == 1000
    assert metrics["offsite_backup_last_added_bytes"] == 250
    assert metrics["offsite_backup_last_complete_success_timestamp_seconds"] == state["last_complete_success_timestamp"]
    assert metrics["offsite_backup_metrics_generated_timestamp_seconds"] > 0
    assert metrics["offsite_backup_source_snapshot_age_seconds"] >= 0
    assert metrics["offsite_backup_source_snapshot_retention_exceeded"] == 0
    assert state["source_snapshot_age_seconds"] >= 0
    assert state["source_snapshot_retention_exceeded"] == 0
    assert f"zfs-snap-guid:{env.snapshot_guid}" in fake.backup_tag.split(",")
    for metric_line in env.metrics_file.read_text().splitlines():
        if metric_line.startswith("#") or not metric_line.strip():
            continue
        assert "{operation=" in metric_line or " " in metric_line
        assert "approved_dir" not in metric_line
        assert "snapshot_id" not in metric_line
        assert HEX_C not in metric_line


def test_partial_backup_exit3_fails_closed_and_preserves_all_success_state(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env, backup_error=controller.CommandFailure("restic", 3))
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "partial_backup"
    assert "status 3 (partial backup)" in str(error.value)
    assert fake.operation_calls("tag") == []
    assert fake.operation_calls("snapshots") == []
    state = read_recovery_state(controller, env)
    assert state["partial_backup_detected"] == 1
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    for field in (
        "last_complete_backup",
        "last_pilot_backup",
        "last_complete_success_timestamp",
        "last_pilot_success_timestamp",
        "last_processed_bytes",
        "last_added_bytes",
        "last_integrity_check",
        "last_integrity_check_success_timestamp",
        "last_restore_verification",
        "last_restore_verify_success_timestamp",
        "last_pilot_restore_verify_success_timestamp",
    ):
        assert state[field] == prior[field]
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_partial_backup_detected"] == 1
    assert metrics['offsite_backup_in_progress{operation="backup"}'] == 0
    assert metrics["offsite_backup_last_complete_success_timestamp_seconds"] == prior["last_complete_success_timestamp"]
    assert list(env.runtime_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("backup_output", "expected_code"),
    [
        (b"{not json}\n", "invalid_backup_output"),
        (b'{"message_type":"status"}\n', "missing_backup_summary"),
        (
            json.dumps(
                {
                    "message_type": "summary",
                    "snapshot_id": "not-a-snapshot",
                    "total_bytes_processed": 1,
                    "data_added_packed": 1,
                }
            ).encode()
            + b"\n",
            "invalid_backup_summary",
        ),
        (
            json.dumps(
                {
                    "message_type": "summary",
                    "snapshot_id": HEX_B,
                    "total_bytes_processed": -1,
                    "data_added_packed": 1,
                }
            ).encode()
            + b"\n",
            "invalid_backup_summary",
        ),
        (
            json.dumps(
                {
                    "message_type": "summary",
                    "snapshot_id": HEX_B,
                    "total_bytes_processed": 1,
                    "data_added_packed": -1,
                }
            ).encode()
            + b"\n",
            "invalid_backup_summary",
        ),
    ],
)
def test_malformed_restic_backup_output_fails_closed_and_preserves_success_state(
    tmp_path, controller, monkeypatch, backup_output, expected_code
):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env, backup_output=backup_output)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == expected_code
    assert fake.operation_calls("tag") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["last_processed_bytes"] == prior["last_processed_bytes"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["partial_backup_detected"] == 0


def test_interrupted_backup_records_failure_without_advancing_success(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env, backup_error=KeyboardInterrupt())
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(KeyboardInterrupt):
        controller.backup(env.policy, "complete")
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["in_progress"]["backup"] == 0
    assert list(env.runtime_dir.iterdir()) == []


def test_corrupt_recovery_state_fails_closed_without_clobbering(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    state_path = controller._recovery_state_path(env.policy)
    state_path.parent.mkdir(parents=True)
    state_path.write_text("{corrupt")
    state_path.chmod(0o600)
    env.metrics_file.write_text("ORIGINAL_METRICS\n")
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "recovery_state_corrupt"
    assert state_path.read_text() == "{corrupt"
    assert env.metrics_file.read_text() == "ORIGINAL_METRICS\n"
    assert fake.calls == []


def test_check_updates_and_preserves_integrity_timestamp(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    controller.check(env.policy)
    assert fake.check_args == ("check", "--read-data-subset", "1%")
    state = read_recovery_state(controller, env)
    assert state["last_integrity_check_success_timestamp"] > prior["last_integrity_check_success_timestamp"]
    assert state["last_integrity_check"]["timestamp"] == state["last_integrity_check_success_timestamp"]
    assert state["operation_failed"]["check"] == 0
    assert state["last_run_success"]["check"] == 1
    prior_integrity = state["last_integrity_check_success_timestamp"]
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_last_integrity_check_success_timestamp_seconds"] == prior_integrity

    failing = FakeRestic(env, check_error=controller.CommandFailure("restic", 1))
    monkeypatch.setattr(controller, "run_restic", failing)
    with pytest.raises(controller.CommandFailure):
        controller.check(env.policy)
    state = read_recovery_state(controller, env)
    assert state["last_integrity_check_success_timestamp"] == prior_integrity
    assert state["operation_failed"]["check"] == 1
    assert state["last_run_success"]["check"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_last_integrity_check_success_timestamp_seconds"] == prior_integrity
    assert metrics['offsite_backup_operation_failed{operation="check"}'] == 1


@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("uninitialized", "repository_uninitialized"),
        ("password", "repository_password_rejected"),
        ("mismatch", "repository_identity_mismatch"),
    ],
)
def test_restore_requires_expected_repository_and_fails_closed(tmp_path, controller, monkeypatch, scenario, expected_code):
    env = build_environment(tmp_path)
    target = tmp_path / "restore_target"
    target.mkdir(mode=0o700)
    if scenario == "uninitialized":
        fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 10)])
    elif scenario == "password":
        fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 12)])
    else:
        fake = FakeRestic(env, repo_id=HEX_B)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.restore(env.policy, HEX_C, target)
    assert error.value.code == expected_code
    assert fake.operation_calls("restore") == []
    assert not controller._recovery_state_path(env.policy).exists()
    assert not env.metrics_file.exists()


def test_restore_and_restore_verify_use_mountpoint_subfolder_and_omit_selinux_xattrs(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    restore_target = tmp_path / "restore_target"
    restore_target.mkdir(mode=0o700)
    restore_fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", restore_fake)
    controller.restore(env.policy, HEX_C, restore_target)
    expected_snapshot = f"{HEX_C}:{env.policy['source']['mountpoint']}"
    assert restore_fake.restore_args[1] == expected_snapshot
    assert restore_fake.restore_args[restore_fake.restore_args.index("--exclude-xattr") + 1] == "security.selinux"

    verify_target = tmp_path / "verify_target"
    verify_target.mkdir(mode=0o700)

    def restore_callback(destination):
        (destination / "standalone.txt").write_text(STANDALONE_CONTENT)

    verify_fake = FakeRestic(
        env,
        snapshot_records={HEX_C: snapshot_record(env, mode="complete", state="complete")},
        restore_callback=restore_callback,
    )
    monkeypatch.setattr(controller, "run_restic", verify_fake)
    manifest_file = tmp_path / "manifest.json"
    write_json(manifest_file, {"standalone.txt": hashlib.sha256(STANDALONE_CONTENT.encode()).hexdigest()}, 0o600)
    receipt = controller.restore_verify(env.policy, HEX_C, verify_target, manifest_file)
    assert verify_fake.restore_args[1] == expected_snapshot
    assert verify_fake.restore_args[verify_fake.restore_args.index("--exclude-xattr") + 1] == "security.selinux"
    assert "--no-cache" in verify_fake.restore_args
    assert receipt["verification_scope"] == "local_host_restore_verify"
    assert receipt["fresh_cache_used"] is True


def test_restore_verify_rejects_candidate_and_target_overlap(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    target = tmp_path / "verify_target"
    target.mkdir(mode=0o700)
    manifest_file = tmp_path / "manifest.json"
    write_json(manifest_file, {"standalone.txt": "0" * 64}, 0o600)
    fake = FakeRestic(
        env,
        snapshot_records={HEX_C: {"tags": ["offsite-backup", "candidate", "run:abc"], "paths": default_snapshot_paths(env)}},
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.restore_verify(env.policy, HEX_C, target, manifest_file)
    assert error.value.code == "snapshot_not_promoted"
    assert fake.operation_calls("restore") == []
    state = read_recovery_state(controller, env)
    assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
    assert state["operation_failed"]["restore_verify"] == 1

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir(mode=0o700)
    (nonempty / "existing.txt").write_text("occupied")
    for bad_target, expected_code in [
        (nonempty, "restore_target_not_empty"),
        (env.mount, "invalid_restore_target"),
        (env.mount / "approved_dir", "invalid_restore_target"),
        (tmp_path, "invalid_restore_target"),
    ]:
        with pytest.raises(controller.BackupError) as target_error:
            controller.restore_verify(env.policy, HEX_C, bad_target, manifest_file)
        assert target_error.value.code == expected_code


def test_restore_verify_manifest_mismatch_does_not_leak_filenames(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    target = tmp_path / "verify_target"
    target.mkdir(mode=0o700)

    def restore_callback(destination):
        (destination / "approved_dir").mkdir(parents=True)
        (destination / "approved_dir" / "doc.txt").write_text(DOC_CONTENT)
        (destination / "standalone.txt").write_text(STANDALONE_CONTENT)

    fake = FakeRestic(
        env,
        snapshot_records={HEX_C: snapshot_record(env, mode="complete", state="complete")},
        restore_callback=restore_callback,
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    manifest = {
        "approved_dir/doc.txt": "0" * 64,
        "standalone.txt": hashlib.sha256(STANDALONE_CONTENT.encode()).hexdigest(),
    }
    manifest_file = tmp_path / "expected_manifest.json"
    write_json(manifest_file, manifest, 0o600)
    with pytest.raises(controller.BackupError) as error:
        controller.restore_verify(env.policy, HEX_C, target, manifest_file)
    assert error.value.code == "restore_verification_failed"
    message = str(error.value)
    assert "approved_dir" not in message
    assert "doc.txt" not in message
    assert "standalone.txt" not in message
    state = read_recovery_state(controller, env)
    assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
    assert state["operation_failed"]["restore_verify"] == 1
    assert not list(controller._receipts_dir(env.policy).glob("restore-*.json"))


def test_expected_manifest_rejects_inline_json_and_unsafe_permissions(tmp_path, controller, monkeypatch, caplog):
    env = build_environment(tmp_path)
    manifest = {"approved_dir/doc.txt": "0" * 64}
    inline_json = json.dumps(manifest)
    with pytest.raises(controller.BackupError) as inline_error:
        controller.load_expected_manifest(inline_json)
    assert inline_error.value.code == "invalid_expected_manifest"

    manifest_file = tmp_path / "manifest.json"
    write_json(manifest_file, manifest, 0o644)
    with pytest.raises(controller.BackupError) as mode_error:
        controller.load_expected_manifest(str(manifest_file))
    assert mode_error.value.code == "invalid_expected_manifest"
    manifest_file.chmod(0o600)
    assert controller.load_expected_manifest(str(manifest_file)) == manifest

    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    managed_policy = install_managed_runtime(controller, monkeypatch, env, unit="manual-restore-verify")
    with caplog.at_level(logging.ERROR):
        result = controller.main(
            [
                "--config",
                str(managed_policy),
                "restore-verify",
                "--snapshot-id",
                HEX_C,
                "--target",
                str(target),
                "--expected-manifest",
                inline_json,
            ]
        )
    assert result == 1
    assert "invalid_expected_manifest" in caplog.text
    assert "approved_dir" not in caplog.text
    assert fake.calls == []


def test_restore_verify_keeps_complete_and_pilot_timestamps_separate(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    prior["last_restore_verify_success_timestamp"] = 1200
    prior["last_pilot_restore_verify_success_timestamp"] = 1100
    seed_recovery_state(controller, env, prior)
    files = {"approved_dir/doc.txt": DOC_CONTENT, "standalone.txt": STANDALONE_CONTENT}
    manifest = {name: hashlib.sha256(content.encode()).hexdigest() for name, content in files.items()}
    manifest_file = tmp_path / "expected_manifest.json"
    write_json(manifest_file, manifest, 0o600)

    def make_fake(state_tag):
        def restore_callback(destination):
            for relative, content in files.items():
                file_path = destination / relative
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(content)

        return FakeRestic(
            env,
            snapshot_records={HEX_C: snapshot_record(env, mode=state_tag, state=state_tag)},
            restore_callback=restore_callback,
        )

    complete_target = tmp_path / "complete_target"
    complete_target.mkdir(mode=0o700)
    complete_fake = make_fake("complete")
    monkeypatch.setattr(controller, "run_restic", complete_fake)
    complete_receipt = controller.restore_verify(env.policy, HEX_C, complete_target, manifest_file)
    assert complete_receipt["snapshot_state"] == "complete"
    assert complete_receipt["verified_file_count"] == 2
    assert complete_receipt["verification_scope"] == "local_host_restore_verify"
    assert complete_receipt["fresh_cache_used"] is True
    expected_snapshot = f"{HEX_C}:{env.policy['source']['mountpoint']}"
    assert complete_fake.restore_args[1] == expected_snapshot
    assert complete_fake.restore_args[complete_fake.restore_args.index("--exclude-xattr") + 1] == "security.selinux"
    assert "--no-cache" in complete_fake.restore_args
    state = read_recovery_state(controller, env)
    assert state["last_restore_verify_success_timestamp"] > 1200
    assert state["last_pilot_restore_verify_success_timestamp"] == 1100
    complete_timestamp = state["last_restore_verify_success_timestamp"]

    pilot_target = tmp_path / "pilot_target"
    pilot_target.mkdir(mode=0o700)
    pilot_fake = make_fake("pilot")
    monkeypatch.setattr(controller, "run_restic", pilot_fake)
    pilot_receipt = controller.restore_verify(env.policy, HEX_C, pilot_target, manifest_file)
    assert pilot_receipt["snapshot_state"] == "pilot"
    assert pilot_fake.restore_args[1] == expected_snapshot
    state = read_recovery_state(controller, env)
    assert state["last_restore_verify_success_timestamp"] == complete_timestamp
    assert state["last_pilot_restore_verify_success_timestamp"] > 1100
    receipts = sorted(controller._receipts_dir(env.policy).glob("restore-*.json"))
    assert len(receipts) == 2
    for receipt_path in receipts:
        assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
        assert "approved_dir" not in receipt_path.read_text()
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_last_restore_verify_success_timestamp_seconds"] == complete_timestamp
    assert metrics["offsite_backup_last_pilot_restore_verify_success_timestamp_seconds"] > 1100


# ---------------------------------------------------------------------------
# Locking, sanitization, metrics, forbidden commands
# ---------------------------------------------------------------------------


def test_lock_contention_fails_closed_without_modifying_state_or_metrics(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    env.policy["lock_wait_seconds"] = 0
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    state_path = controller._recovery_state_path(env.policy)
    original_state = state_path.read_text()
    env.metrics_file.write_text("ORIGINAL_METRICS\n")
    lock_path = controller._operation_lock_path(env.policy)
    holder = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fake = FakeRestic(env)
        monkeypatch.setattr(controller, "run_restic", fake)
        with pytest.raises(controller.BackupError) as error:
            controller.backup(env.policy, "complete")
        assert error.value.code == "lock_timeout"
        assert state_path.read_text() == original_state
        assert env.metrics_file.read_text() == "ORIGINAL_METRICS\n"
        assert fake.calls == []
        contender = os.open(lock_path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(contender)
    finally:
        os.close(holder)


@pytest.mark.parametrize("fail_backup", [False, True])
def test_in_progress_metric_is_one_during_work_and_zero_after(tmp_path, controller, monkeypatch, fail_backup):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    fake = FakeRestic(env, candidate_id=HEX_B, promoted_id=HEX_C)
    seen = {}

    def sampling_restic(policy_arg, *args, timeout, **kwargs):
        if args[:2] == ("cat", "config"):
            return json.dumps({"id": HEX_A}).encode()
        if args[0] == "backup":
            metrics = parse_metrics(env.metrics_file.read_text())
            seen["during"] = metrics['offsite_backup_in_progress{operation="backup"}']
            seen["attempt"] = metrics['offsite_backup_last_attempt_timestamp_seconds{operation="backup"}']
            seen["temps"] = sorted(path.name for path in env.metrics_dir.iterdir())
            tag = args[args.index("--tag") + 1]
            fake.run_id = next(part.split(":", 1)[1] for part in tag.split(",") if part.startswith("run:"))
            if fail_backup:
                raise controller.CommandFailure("restic", 1)
            return default_backup_output(HEX_B)
        return fake(policy_arg, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", sampling_restic)
    if fail_backup:
        with pytest.raises(controller.CommandFailure):
            controller.backup(env.policy, "complete")
    else:
        controller.backup(env.policy, "complete")
    assert seen["during"] == 1
    assert seen["attempt"] > 0
    assert seen["temps"] == ["offsite_backup.prom"]
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics['offsite_backup_in_progress{operation="backup"}'] == 0
    assert stat.S_IMODE(env.metrics_file.stat().st_mode) == 0o644
    assert sorted(path.name for path in env.metrics_dir.iterdir()) == ["offsite_backup.prom"]
    assert metrics['offsite_backup_last_run_success{operation="backup"}'] == (0 if fail_backup else 1)


def test_outputs_logs_exceptions_receipts_and_metrics_are_sanitized(tmp_path, controller, monkeypatch, caplog, capsys):
    password = "PASSWORD_SENTINEL_7f2c"
    client_secret = "CLIENT_SECRET_SENTINEL_9a4d"
    token = '{"access_token":"TOKEN_SENTINEL_3b8e","refresh_token":"REFRESH_SENTINEL"}'
    selection_dir = "private_dir_5d1e"
    selection_file = "private_file_8c3a.txt"
    env = build_environment(
        tmp_path,
        selection_entries=(selection_dir, selection_file),
        password_content=password,
        rclone_config_content=(
            f"[{REMOTE_NAME}]\ntype = drive\nclient_id = synthetic-client\nclient_secret = {client_secret}\ntoken = {token}\n"
        ),
    )
    (env.mount / selection_dir).mkdir()
    (env.mount / selection_dir / "private_doc.txt").write_text("private")
    (env.mount / selection_file).write_text("private standalone")
    install_identity_execute(controller, monkeypatch, env)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with caplog.at_level(logging.DEBUG):
        snapshot_id = controller.backup(env.policy, "complete")
    captured = capsys.readouterr()
    state = read_recovery_state(controller, env)
    receipt_path = env.state_dir / state["last_complete_backup"]["receipt_file"]
    receipt_text = receipt_path.read_text()
    metrics_text = env.metrics_file.read_text()
    log_text = "\n".join(record.getMessage() for record in caplog.records) + caplog.text
    sensitive = [
        password,
        client_secret,
        "TOKEN_SENTINEL_3b8e",
        "REFRESH_SENTINEL",
        selection_dir,
        selection_file,
        str(env.mount / selection_dir),
        str(env.mount / selection_file),
        snapshot_id,
        HEX_B,
    ]
    for text in (captured.out, captured.err, metrics_text, log_text):
        for value in sensitive:
            assert value not in text
    for value in sensitive[:-2]:
        assert value not in receipt_text
    assert snapshot_id in receipt_text

    malformed = FakeRestic(env, backup_output=f"bad {password} {client_secret} {snapshot_id}".encode())
    monkeypatch.setattr(controller, "run_restic", malformed)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    caught = str(error.value)
    for value in (password, client_secret, "TOKEN_SENTINEL_3b8e", selection_dir, selection_file, snapshot_id):
        assert value not in caught
        assert value not in caplog.text

    wrong_password = tmp_path / "wrong-password"
    write_text(wrong_password, "WRONG_PASSWORD_SENTINEL")
    env.policy["password_file"] = str(wrong_password)
    write_json(env.policy_file, env.policy)
    password_fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 12)])
    monkeypatch.setattr(controller, "run_restic", password_fake)
    managed_policy = install_managed_runtime(controller, monkeypatch, env)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "check"]) == 1
    captured = capsys.readouterr()
    for value in (password, client_secret, "TOKEN_SENTINEL_3b8e", "WRONG_PASSWORD_SENTINEL", selection_dir, selection_file):
        assert value not in caplog.text
        assert value not in captured.out
        assert value not in captured.err


def test_no_forbidden_backup_or_storage_commands_are_invoked(tmp_path, controller):
    source = SCRIPT.read_text()
    for forbidden in (
        "restic unlock",
        "restic forget",
        "restic prune",
        "zpool import",
        "zpool export",
        "zfs mount",
        "zfs unmount",
        "zfs snapshot",
        "zfs set",
        "rclone sync",
        "rclone copy",
    ):
        assert forbidden not in source.lower()
    tree = ast.parse(source)
    string_constants = {node.value.lower() for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert not {"unlock", "forget", "prune"} & string_constants
    assert "rclone sync" not in string_constants and "rclone copy" not in string_constants
    env = build_environment(tmp_path, mount_file_contents=False)
    command = " ".join(controller.restic_command(env.policy, "backup"))
    for forbidden in ("unlock", "forget", "prune", "rclone sync", "rclone copy"):
        assert forbidden not in command


# ---------------------------------------------------------------------------
# Ansible role, templates, check-mode safety, and token preservation
# ---------------------------------------------------------------------------


def test_role_defaults_are_disabled_and_contain_no_real_identities():
    defaults = yaml.safe_load(DEFAULTS.read_text())
    assert defaults["offsite_backup_manage"] is False
    assert defaults["offsite_backup_schedule_enabled"] is False
    assert defaults["offsite_backup_rclone_reseed_config"] is False
    assert defaults["offsite_backup_repository"] == ""
    assert defaults["offsite_backup_expected_repository_id"] == ""
    assert defaults["offsite_backup_source_pool"] == ""
    assert defaults["offsite_backup_source_pool_guid"] == ""
    assert defaults["offsite_backup_source_dataset"] == ""
    assert defaults["offsite_backup_source_mountpoint"] == ""
    assert defaults["offsite_backup_selection_secret"] == {"path": "", "name": ""}
    assert defaults["offsite_backup_pilot_selection_source"] == "host_file"
    assert defaults["offsite_backup_pilot_selection_file"] == "{{ offsite_backup_config_dir }}/pilot-selection.json"
    assert defaults["offsite_backup_pilot_selection_local_file"] == ""
    assert defaults["offsite_backup_pilot_selection_secret"] == {"path": "", "name": ""}
    for key in (
        "offsite_backup_password_secret",
        "offsite_backup_rclone_client_id_secret",
        "offsite_backup_rclone_client_secret_secret",
        "offsite_backup_rclone_token_secret",
    ):
        declaration = defaults[key]
        assert set(declaration) == {"path", "name"}
        assert declaration["path"] and declaration["name"]
    text = DEFAULTS.read_text()
    for forbidden in ("skynet/skynetz1", "phase1rocky", "/home/", "GOCSPX", "refresh_token", "access_token"):
        assert forbidden not in text
    assert not any(ch.isdigit() for ch in defaults["offsite_backup_source_pool_guid"])


@pytest.mark.parametrize(
    ("operation", "expected_timeout", "expected_exec"),
    [
        ("backup", "21960s", "backup --mode complete"),
        ("pilot-backup", "21960s", "backup --mode pilot"),
        ("check", "7560s", "check"),
    ],
)
@pytest.mark.parametrize("live_mountpoint", ["/srv/synthetic-live", ""])
def test_service_and_timer_templates_render_with_strict_undefined(operation, expected_timeout, expected_exec, live_mountpoint):
    defaults = yaml.safe_load(DEFAULTS.read_text())
    context = dict(defaults)
    context["offsite_backup_operation"] = operation
    context["offsite_backup_source_mountpoint"] = "/srv/synthetic-source"
    context["offsite_backup_source_pilot_staging_view"] = "/srv/staging/pilot"
    context["offsite_backup_source_complete_staging_view"] = "/srv/staging/complete"
    context["offsite_backup_source_live_mountpoint"] = live_mountpoint
    context["offsite_backup_lock_file"] = "/var/lib/offsite-backup-lock/operation.lock"
    context["offsite_backup_policy_generation"] = GENERATION
    context["ansible_managed"] = "Ansible managed"
    service = render_template(SERVICE_TEMPLATE, **context)
    lines = service.splitlines()
    for forbidden_resume in (
        "--resume-snapshot-guid",
        "--resume-repository-id",
        "--resume-selection-sha256",
    ):
        assert forbidden_resume not in service
    assert "[Install]" not in service
    assert "Requires=offsite-backup-probe.socket" in lines
    assert "Wants=network-online.target" in lines
    assert "After=network-online.target" in lines
    assert not any("skynet-storage-optional-boot.service" in line for line in lines)
    assert not any("DeviceAllow=" in line for line in lines)
    expected_lines = [
        "Type=oneshot",
        "KillMode=mixed",
        "User=offsite-backup",
        "Group=offsite-backup",
        "UMask=0077",
        "RuntimeDirectory=offsite-backup",
        "RuntimeDirectoryMode=0700",
        "CacheDirectory=offsite-backup",
        "CacheDirectoryMode=0700",
        "Environment=RESTIC_CACHE_DIR=/var/cache/offsite-backup",
        f"Environment=OFFSITE_BACKUP_POLICY_GENERATION={GENERATION}",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        "PrivateTmp=yes",
        "PrivateMounts=yes",
        "MountFlags=private",
        "PrivateDevices=yes",
        "ProtectProc=invisible",
        "ProcSubset=pid",
        "RootDirectory=/var/lib/offsite-backup-root",
        "MountAPIVFS=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictNamespaces=yes",
        "RestrictRealtime=yes",
        "DevicePolicy=closed",
        "SELinuxContext=system_u:system_r:offsite_backup_worker_t:s0",
        "Nice=10",
        "IOSchedulingClass=best-effort",
        "IOSchedulingPriority=6",
        f"TimeoutStartSec={expected_timeout}",
        "TimeoutStopSec=60s",
        f"ExecStart=/etc/offsite-backup/generations/{GENERATION}/bin/offsite-backup --config /etc/offsite-backup/current/policy.json {expected_exec}",
    ]
    assert lines.count("Nice=10") == 1
    bind_paths_line = next(line for line in lines if line.startswith("BindPaths="))
    assert bind_paths_line.split("=", 1)[1].split() == [
        "/var/lib/offsite-backup-lock/operation.lock:/var/lib/offsite-backup-lock/operation.lock:norbind",
        "/var/lib/offsite-backup:/var/lib/offsite-backup:norbind",
        "/var/cache/offsite-backup:/var/cache/offsite-backup:norbind",
        "/var/lib/node_exporter/textfile_collector_offsite_backup:/var/lib/node_exporter/textfile_collector_offsite_backup:norbind",
        "/run/offsite-backup:/run/offsite-backup:norbind",
    ]
    readonly_line = next(line for line in lines if line.startswith("BindReadOnlyPaths="))
    readonly_tokens = readonly_line.split("=", 1)[1].split()
    assert "/usr:/usr:norbind" in readonly_tokens
    assert "/etc/offsite-backup:/etc/offsite-backup:norbind" in readonly_tokens
    assert "/run/offsite-backup-probe:/run/offsite-backup-probe:norbind" in readonly_tokens
    assert all(":norbind" in token for token in readonly_tokens)
    if operation == "backup":
        assert "/srv/staging/complete:/srv/synthetic-source:norbind" in readonly_tokens
    elif operation == "pilot-backup":
        assert "/srv/staging/pilot:/srv/synthetic-source:norbind" in readonly_tokens
    else:
        assert not any("/srv/staging/" in line for line in lines)
        assert not any("/srv/synthetic-source" in line for line in lines)
    inaccessible_line = next(line for line in lines if line.startswith("InaccessiblePaths="))
    expected_inaccessible = [
        "-/etc/app-state-backup",
        "-/etc/restic",
        "-/var/backups",
        "-/var/lib/app-state-backup",
        "-/var/lib/postgres-logical-backup-remote",
    ]
    if live_mountpoint:
        expected_inaccessible.append("-" + live_mountpoint)
    assert inaccessible_line.split("=", 1)[1].split() == expected_inaccessible
    for expected in expected_lines:
        assert expected in lines, expected
    if operation != "pilot-backup":
        timer = render_template(TIMER_TEMPLATE, **context)
        assert "OnCalendar=" + defaults["offsite_backup_schedules"][operation] in timer.splitlines()
        for expected_timer in (
            "Persistent=true",
            "RandomizedDelaySec=15m",
            "AccuracySec=1m",
            f"Unit=offsite-backup-{operation}.service",
            "[Install]",
            "WantedBy=timers.target",
        ):
            assert expected_timer in timer.splitlines()


def test_role_installs_three_services_but_only_backup_and_check_timers_or_pilot_timer():
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    service_task = task_named(setup_tasks, "Install off-site backup service units")
    timer_task = task_named(setup_tasks, "Install off-site backup timer units")
    assert service_task["loop"] == ["backup", "pilot-backup", "check"]
    assert timer_task["loop"] == ["backup", "check"]
    scheduling_task = task_named(setup_tasks, "Apply the explicit off-site backup scheduling choice")
    assert scheduling_task["loop"] == ["backup", "check"]
    assert "pilot-backup" not in json.dumps(scheduling_task)
    defaults = yaml.safe_load(DEFAULTS.read_text())
    assert defaults["offsite_backup_schedule_enabled"] is False


def test_dedicated_metrics_directory_matches_node_exporter_wildcard():
    textfile_dir = "/var/lib/node_exporter/textfile_collector"
    rendered = render_template(
        NODE_EXPORTER_TEMPLATE,
        node_exporter_user="node_exporter",
        node_exporter_group="node_exporter",
        node_exporter_install_dir="/usr/local/bin",
        node_exporter_listen_address="0.0.0.0:9100",
        node_exporter_enabled_collectors=["textfile"],
        node_exporter_disabled_collectors=[],
        node_exporter_textfile_dir=textfile_dir,
        node_exporter_extra_args=[],
    )
    assert f"--collector.textfile.directory={textfile_dir}*" in rendered
    defaults = yaml.safe_load(DEFAULTS.read_text())
    metrics_dir = defaults["offsite_backup_metrics_dir"]
    assert metrics_dir == "/var/lib/node_exporter/textfile_collector_offsite_backup"
    assert fnmatch.fnmatch(metrics_dir, textfile_dir + "*")
    assert metrics_dir not in (textfile_dir, textfile_dir + "_postgres")


def test_ansible_setup_secret_policy_and_atomic_apply_contracts():
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    action_tasks = yaml.safe_load(ACTION_TASKS.read_text())
    main_tasks = yaml.safe_load(MAIN_TASKS.read_text())
    setup_source = SETUP_TASKS.read_text()
    assert "infisical.vault.read_secrets" in setup_source
    resolve_tasks = [task for task in setup_tasks if "infisical.vault.read_secrets" in json.dumps(task)]
    assert len(resolve_tasks) == 6
    for task in resolve_tasks:
        assert task["no_log"] is True
        assert task["diff"] is False
        when_value = task["when"]
        when_text = " ".join(when_value) if isinstance(when_value, list) else str(when_value)
        assert "not ansible_check_mode" in when_text
        assert task.get("delegate_to") == "{{ services_controller_host }}"

    secret_task_names = [
        "Reset resolved off-site backup credential facts",
        "Build deterministic check-mode repository password",
        "Build deterministic check-mode rclone credentials",
        "Build deterministic check-mode selection allowlist",
        "Build deterministic check-mode pilot selection allowlist",
        "Validate resolved repository password",
        "Validate resolved rclone credentials",
        "Validate resolved selection allowlist",
        "Validate resolved pilot selection allowlist",
        "Inspect existing selection allowlist file",
        "Validate existing selection allowlist file is a regular file",
        "Inspect existing pilot selection allowlist file",
        "Validate existing pilot selection allowlist file is a regular file",
        "Install current off-site backup configuration applier helper",
        "Build off-site backup configuration apply plan",
        "Apply off-site backup configuration atomically under host operation lock",
    ]
    for name in secret_task_names:
        task = task_named(setup_tasks, name)
        assert task["no_log"] is True, name
        assert task["diff"] is False, name
    restore_verify_task = task_named(action_tasks, "Verify encrypted off-site backup restore in hardened transient unit")
    assert restore_verify_task["no_log"] is True
    assert restore_verify_task["diff"] is False
    resumed_task = task_named(action_tasks, "Run explicitly resumed encrypted off-site backup in hardened transient unit")
    assert resumed_task["no_log"] is True
    assert resumed_task["diff"] is False
    standin_names = [name for name in secret_task_names if name.startswith("Build deterministic")]
    standin_text = json.dumps([task_named(setup_tasks, name) for name in standin_names])
    for sentinel in (
        "CHECK_MODE_OFFSITE_BACKUP_PASSWORD",
        "CHECK_MODE_GDRIVE_CLIENT_ID",
        "CHECK_MODE_GDRIVE_CLIENT_SECRET",
        "CHECK_MODE_ACCESS_TOKEN",
        "CHECK_MODE_REFRESH_TOKEN",
        "CHECK_MODE_SELECTION_ENTRY",
        "CHECK_MODE_PILOT_SELECTION_ENTRY",
    ):
        assert sentinel in standin_text

    helper_copy = task_named(setup_tasks, "Install current off-site backup configuration applier helper")
    assert helper_copy["when"] == "not ansible_check_mode"
    assert helper_copy["ansible.builtin.copy"]["src"] == "offsite-backup-apply-config.py"
    assert helper_copy["ansible.builtin.copy"]["follow"] is False
    assert helper_copy["ansible.builtin.copy"].get("force", True) is True
    plan_task = task_named(setup_tasks, "Build off-site backup configuration apply plan")
    assert plan_task["when"] == "not ansible_check_mode"
    policy_template = plan_task["vars"]["offsite_backup_policy_base"]
    assert "capacity_check_interval_seconds" in policy_template
    assert "offsite_backup_source_capacity_check_interval_seconds" in policy_template
    assert "staging_views" in policy_template
    assert "probe_socket" in policy_template
    assert "probe_listener_uid" in policy_template
    plan_text = plan_task["ansible.builtin.set_fact"]["offsite_backup_apply_plan"]
    assert "'schema_version': 3" in plan_text
    assert "'generation_files':" in plan_text
    assert "'probe_gid':" in plan_text
    assert "'content': lookup('file', role_path ~ '/files/offsite-backup-probe.py'" in plan_text
    assert "'content': lookup('file', role_path ~ '/files/offsite_backup.cil'" not in plan_text
    for resume_name in (
        "offsite_backup_resume_snapshot_guid",
        "offsite_backup_resume_repository_id",
        "offsite_backup_resume_selection_sha256",
    ):
        assert resume_name not in policy_template
        assert resume_name not in setup_source
    for name in (
        "Link off-site backup controller into the active configuration generation",
        "Link off-site backup metadata probe into the active configuration generation",
        "Finalize off-site backup publication after verifying loaded systemd units",
    ):
        assert task_named(setup_tasks, name)["when"] == "not ansible_check_mode"
    assert (
        task_named(setup_tasks, "Install off-site backup probe socket unit")["ansible.builtin.template"]["src"]
        == "offsite-backup-probe.socket.j2"
    )
    assert (
        task_named(setup_tasks, "Install off-site backup probe service template")["ansible.builtin.template"]["src"]
        == "offsite-backup-probe@.service.j2"
    )
    assert "OFFSITE_BACKUP_POLICY_GENERATION" in (ROLE / "templates/offsite-backup.service.j2").read_text()
    assert "MountFlags=private" in (ROLE / "templates/offsite-backup.service.j2").read_text()
    assert "DeviceAllow=" not in (ROLE / "templates/offsite-backup.service.j2").read_text()
    apply_task = task_named(setup_tasks, "Apply off-site backup configuration atomically under host operation lock")
    assert apply_task["when"] == "not ansible_check_mode"
    apply_command = apply_task["ansible.builtin.command"]
    assert apply_command["argv"][0] == "/usr/bin/python3"
    assert apply_command["argv"][1] == "{{ offsite_backup_script_path }}.apply-config"
    assert "stdin" in apply_command and apply_command["stdin"] == "{{ offsite_backup_apply_plan | to_json }}"
    assert apply_task["changed_when"]
    deferred_apply = task_named(setup_tasks, "Report deferred off-site backup configuration apply in check mode")
    assert deferred_apply["when"] == "ansible_check_mode"
    assert "Check mode" in deferred_apply["ansible.builtin.debug"]["msg"]
    setup_names = [task.get("name") for task in setup_tasks]
    assert "Install immutable repository endpoint file" not in setup_names
    assert "Install immutable repository password file" not in setup_names
    assert "Install immutable off-site backup policy file" not in setup_names
    assert "Install rclone configuration for off-site backup" not in setup_names

    validate_task = task_named(main_tasks, "Validate off-site backup inputs before host changes")
    assert {
        "offsite_backup",
        "offsite_backup_validate",
        "offsite_backup_setup",
        "offsite_backup_action",
    } <= set(validate_task["tags"])
    deferred_task = task_named(action_tasks, "Report deferred off-site backup action in check mode")
    assert deferred_task["when"] == "ansible_check_mode"
    deferred_message = deferred_task["ansible.builtin.debug"]["msg"]
    assert "Check mode" in deferred_message and "deferred" in deferred_message
    assert "resolved" not in deferred_message and "selection" not in deferred_message

    for tasks in (setup_tasks, yaml.safe_load(VALIDATE_TASKS.read_text()), action_tasks, main_tasks):
        for task in walk_tasks(tasks):
            if "block" in task:
                assert "rescue" in task, task.get("name")
    for task in walk_tasks(main_tasks):
        if "ansible.builtin.include_tasks" in task:
            include = task["ansible.builtin.include_tasks"]
            assert isinstance(include, dict)
            apply = include.get("apply", {})
            assert isinstance(apply.get("tags"), list) and apply["tags"], task["name"]
            assert isinstance(task.get("tags"), list) and task["tags"], task["name"]


def test_setup_directory_tasks_are_separate_parent_first_and_symlink_safe():
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    directory_names = [
        "Create immutable off-site backup configuration directory",
        "Create private off-site backup state root directory",
        "Create private off-site backup state directory",
        "Create private off-site backup receipts directory",
        "Create private off-site backup rclone directory",
        "Create private off-site backup cache directory",
        "Create off-site backup metrics directory",
    ]
    names = [task.get("name") for task in setup_tasks]
    positions = [names.index(name) for name in directory_names]
    assert positions == sorted(positions)
    expected_paths = [
        "{{ offsite_backup_config_dir }}",
        "{{ offsite_backup_state_dir }}",
        "{{ offsite_backup_state_dir }}/state",
        "{{ offsite_backup_state_dir }}/state/receipts",
        "{{ offsite_backup_rclone_dir }}",
        "{{ offsite_backup_cache_dir }}",
        "{{ offsite_backup_metrics_dir }}",
    ]
    for name, expected_path in zip(directory_names, expected_paths, strict=True):
        task = task_named(setup_tasks, name)
        file_args = task["ansible.builtin.file"]
        assert file_args["path"] == expected_path
        assert file_args["state"] == "directory"
        assert file_args["follow"] is False
        assert "loop" not in task
    assert "Create private off-site backup state directories" not in names

    lock_dir_task = task_named(setup_tasks, "Create root-owned off-site backup lock directory")
    lock_dir_args = lock_dir_task["ansible.builtin.file"]
    assert lock_dir_args["path"] == "{{ offsite_backup_lock_dir }}"
    assert lock_dir_args["state"] == "directory"
    assert lock_dir_args["owner"] == "root"
    assert lock_dir_args["mode"] == "0750"
    assert lock_dir_args["follow"] is False
    assert "become_user" not in lock_dir_task
    lock_file_task = task_named(setup_tasks, "Create root-owned off-site backup lock file")
    lock_file_args = lock_file_task["ansible.builtin.file"]
    assert lock_file_args["path"] == "{{ offsite_backup_lock_file }}"
    assert lock_file_args["state"] == "touch"
    assert lock_file_args["owner"] == "root"
    assert lock_file_args["mode"] == "0660"
    assert lock_file_args["follow"] is False
    assert "become_user" not in lock_file_task
    helper_position = names.index("Install current off-site backup configuration applier helper")
    assert names.index("Create root-owned off-site backup lock directory") < helper_position
    assert names.index("Create root-owned off-site backup lock file") < helper_position

    for name in (
        "Create private off-site backup state directory",
        "Create private off-site backup receipts directory",
        "Create private off-site backup rclone directory",
    ):
        task = task_named(setup_tasks, name)
        assert task["become"] is True
        assert task["become_user"] == "{{ offsite_backup_user }}"
        assert "owner" not in task["ansible.builtin.file"]
        assert task["ansible.builtin.file"]["follow"] is False
    metrics_task = task_named(setup_tasks, "Pre-initialize off-site backup metrics file")
    assert metrics_task["become"] is True
    assert metrics_task["become_user"] == "{{ offsite_backup_user }}"
    assert "owner" not in metrics_task["ansible.builtin.copy"]
    assert "group" not in metrics_task["ansible.builtin.copy"]
    assert metrics_task["ansible.builtin.copy"]["follow"] is False
    for root_created in (
        "Create immutable off-site backup configuration directory",
        "Create root-owned off-site backup lock directory",
        "Create root-owned off-site backup lock file",
        "Create private off-site backup state root directory",
        "Create private off-site backup cache directory",
        "Create off-site backup metrics directory",
    ):
        task = task_named(setup_tasks, root_created)
        assert "become_user" not in task

    active_check = task_named(setup_tasks, "Check active off-site backup systemd units")
    assert active_check["when"] == "not ansible_check_mode"
    assert active_check["ansible.builtin.command"]["argv"][:2] == ["systemctl", "is-active"]
    assert active_check["loop"] == [
        "{{ offsite_backup_unit_prefix }}-backup.service",
        "{{ offsite_backup_unit_prefix }}-pilot-backup.service",
        "{{ offsite_backup_unit_prefix }}-check.service",
    ]
    assert active_check["failed_when"] is False
    assert names.index("Check active off-site backup systemd units") < positions[0]
    refusal = task_named(setup_tasks, "Refuse off-site backup setup while operations are active")
    assert refusal["when"] == "not ansible_check_mode"
    assert "active" in json.dumps(refusal) and "activating" in json.dumps(refusal)


def test_worker_root_bind_target_tasks_use_configured_role_paths():
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    directories_task = task_named(setup_tasks, "Create minimal worker root bind target directories")
    placeholders_task = task_named(setup_tasks, "Create minimal worker root file placeholders")
    context = {
        "offsite_backup_config_dir": "/custom/etc/offsite-backup",
        "offsite_backup_state_dir": "/custom/var/lib/offsite-state",
        "offsite_backup_cache_dir": "/custom/var/cache/offsite-cache",
        "offsite_backup_lock_dir": "/custom/var/lib/offsite-lock",
        "offsite_backup_metrics_dir": "/custom/var/lib/metrics/offsite",
        "offsite_backup_runtime_dir": "/custom/run/offsite",
        "offsite_backup_probe_socket_dir": "/custom/run/probe",
        "offsite_backup_source_mountpoint": "/custom/source",
        "offsite_backup_lock_file": "/custom/var/lib/offsite-lock/operation.lock",
    }
    directory_loop = directories_task["loop"]
    placeholder_loop = placeholders_task["loop"]
    assert "| unique" in directory_loop
    assert "| unique" in placeholder_loop
    for variable in (
        "offsite_backup_config_dir",
        "offsite_backup_state_dir",
        "offsite_backup_cache_dir",
        "offsite_backup_lock_dir",
        "offsite_backup_metrics_dir",
        "offsite_backup_runtime_dir",
    ):
        assert variable in directory_loop
    assert "offsite_backup_lock_file" in placeholder_loop
    rendered_directories = render_jinja_literal(directory_loop, **context)
    for configured_path in (
        context["offsite_backup_config_dir"],
        context["offsite_backup_state_dir"],
        context["offsite_backup_cache_dir"],
        context["offsite_backup_lock_dir"],
        context["offsite_backup_metrics_dir"],
        context["offsite_backup_runtime_dir"],
    ):
        assert configured_path in rendered_directories
    for default_path in (
        "/etc/offsite-backup",
        "/var/lib/offsite-backup",
        "/var/cache/offsite-backup",
        "/var/lib/offsite-backup-lock",
        "/var/lib/node_exporter/textfile_collector_offsite_backup",
        "/run/offsite-backup",
    ):
        assert default_path not in rendered_directories
    assert len(rendered_directories) == len(set(rendered_directories))
    rendered_placeholders = render_jinja_literal(placeholder_loop, **context)
    assert "/custom/var/lib/offsite-lock/operation.lock" in rendered_placeholders
    assert "/var/lib/offsite-backup-lock/operation.lock" not in rendered_placeholders
    assert len(rendered_placeholders) == len(set(rendered_placeholders))


def test_restic_version_and_xattr_capability_contract():
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    setup_source = SETUP_TASKS.read_text()
    assert "is version('0.18.0', '>=')" in setup_source
    assert "is version('0.17.1', '>=')" not in setup_source
    version_task = task_named(setup_tasks, "Require supported Restic version")
    assert "is version('0.18.0', '>=')" in json.dumps(version_task)
    help_task = task_named(setup_tasks, "Query Restic restore help")
    assert help_task["when"] == "not ansible_check_mode"
    assert help_task["ansible.builtin.command"]["argv"] == [
        "{{ offsite_backup_restic_path }}",
        "restore",
        "--help",
    ]
    assert help_task["changed_when"] is False
    xattr_task = task_named(setup_tasks, "Require Restic restore xattr exclusion support")
    assert "'--exclude-xattr' in offsite_backup_restic_restore_help_result.stdout" in json.dumps(xattr_task)
    for name in ("Install off-site backup packages with apt", "Install off-site backup packages with dnf"):
        task = task_named(setup_tasks, name)
        module = "ansible.builtin.apt" if "apt" in name else "ansible.builtin.dnf"
        assert task[module]["name"] == ["restic", "rclone", "acl"]
        assert task[module]["state"] == "present"
        assert task[module]["state"] != "latest"
        if module == "ansible.builtin.dnf":
            assert task[module]["disable_gpg_check"] is False
            assert task[module]["allowerasing"] is False
    deferred_packages = task_named(setup_tasks, "Explain deferred off-site backup package installation")
    assert "acl" in deferred_packages["ansible.builtin.debug"]["msg"]


def test_action_manual_execution_uses_systemd_sandbox_not_become_user():
    action_source = ACTION_TASKS.read_text()
    action_tasks = yaml.safe_load(action_source)
    assert "become_user" not in action_source
    assert "DeviceAllow=/dev/zfs" not in action_source
    assert "MountFlags=private" in action_source
    sandbox_properties = [
        "User=",
        "Group=",
        "UMask=0077",
        "KillMode=mixed",
        "TimeoutStopSec=",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        "PrivateTmp=yes",
        "PrivateMounts=yes",
        "MountFlags=private",
        "ProtectProc=invisible",
        "ProcSubset=pid",
        "PrivateDevices=yes",
        "RootDirectory=",
        "MountAPIVFS=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictNamespaces=yes",
        "RestrictRealtime=yes",
        "DevicePolicy=closed",
        "SELinuxContext=system_u:system_r:offsite_backup_worker_t:s0",
        "Requires=offsite-backup-probe.socket",
        "BindReadOnlyPaths=",
        "BindPaths=",
        "InaccessiblePaths=-",
        "RuntimeDirectory=offsite-backup",
        "RuntimeDirectoryMode=0700",
        "CacheDirectory=offsite-backup",
        "CacheDirectoryMode=0700",
        "Environment=RESTIC_CACHE_DIR=/var/cache/offsite-backup",
        "Environment=OFFSITE_BACKUP_POLICY_GENERATION=" + GENERATION,
    ]
    action_context = {
        "offsite_backup_unit_prefix": "offsite-backup",
        "offsite_backup_user": "offsite-backup",
        "offsite_backup_group": "offsite-backup",
        "offsite_backup_probe_user": "offsite-backup-probe",
        "offsite_backup_probe_group": "offsite-backup-probe",
        "offsite_backup_config_dir": "/etc/offsite-backup",
        "offsite_backup_lock_file": "/var/lib/offsite-backup-lock/operation.lock",
        "offsite_backup_state_dir": "/var/lib/offsite-backup",
        "offsite_backup_cache_dir": "/var/cache/offsite-backup",
        "offsite_backup_metrics_dir": "/var/lib/node_exporter/textfile_collector_offsite_backup",
        "offsite_backup_runtime_dir": "/run/offsite-backup",
        "offsite_backup_worker_root_dir": "/var/lib/offsite-backup-root",
        "offsite_backup_selinux_worker_domain": "offsite_backup_worker_t",
        "offsite_backup_policy_generation": GENERATION,
        "offsite_backup_source_mountpoint": "/srv/synthetic-source",
        "offsite_backup_source_pilot_staging_view": "/srv/staging/pilot",
        "offsite_backup_source_complete_staging_view": "/srv/staging/complete",
        "offsite_backup_source_live_mountpoint": "/srv/synthetic-live",
        "offsite_backup_restore_representative": False,
        "offsite_backup_script_path": "/usr/local/sbin/offsite-backup",
        "offsite_backup_restore_snapshot_id": HEX_C,
        "offsite_backup_restore_target_dir": "/srv/verify-target",
        "offsite_backup_restore_expected_manifest": "/srv/manifest.json",
        "offsite_backup_probe_timeout_seconds": 60,
        "offsite_backup_restore_timeout_seconds": 7200,
        "offsite_backup_backup_mode": "complete",
        "offsite_backup_backup_timeout_seconds": 21600,
        "offsite_backup_stop_timeout_seconds": 60,
        "offsite_backup_resume_snapshot_guid": "2000000000000001",
        "offsite_backup_resume_repository_id": HEX_A,
        "offsite_backup_resume_selection_sha256": HEX_B,
        "offsite_backup_probe_socket_dir": "/run/offsite-backup-probe",
        "offsite_backup_optional_readonly_binds": yaml.safe_load(DEFAULTS.read_text())["offsite_backup_optional_readonly_binds"],
    }
    init_task = task_named(action_tasks, "Initialize encrypted off-site backup repository in hardened transient unit")
    init_argv = render_jinja_literal(init_task["ansible.builtin.command"]["argv"], **action_context)
    init_argv_text = " ".join(init_argv)
    assert init_argv[0] == "systemd-run"
    for flag in ("--wait", "--collect", "--pipe", "--quiet"):
        assert flag in init_argv
    for prop in sandbox_properties:
        assert prop in init_argv_text, prop
    init_ro = next(arg for arg in init_argv if arg.startswith("--property=BindReadOnlyPaths="))
    assert "/etc/offsite-backup:/etc/offsite-backup:norbind" in init_ro
    assert "/run/offsite-backup-probe:/run/offsite-backup-probe:norbind" in init_ro
    assert "/srv/staging/" not in init_ro
    assert all(token.endswith(":norbind") for token in init_ro.split("=", 1)[1].split())
    init_bind = next(arg for arg in init_argv if arg.startswith("--property=BindPaths="))
    assert "/var/lib/offsite-backup-lock/operation.lock:/var/lib/offsite-backup-lock/operation.lock:norbind " in init_bind
    assert "/var/lib/offsite-backup-lock:/var/lib/offsite-backup-lock:norbind" not in init_bind
    assert all(token.endswith(":norbind") for token in init_bind.split("=", 1)[1].split())
    assert "--property=TimeoutStartSec=480s" in init_argv
    assert init_task["register"] == "offsite_backup_init_result"
    assert "OFFSITE_BACKUP_RESULT=INITIALIZED " in init_task["changed_when"]
    assert "offsite_backup_init_result.stdout" in init_task["changed_when"]
    assert init_argv[-1] == "--confirm-empty-target"

    for name, mode, unit in [
        ("Run encrypted complete off-site backup", "complete", "backup"),
        ("Run encrypted pilot off-site backup", "pilot", "pilot-backup"),
    ]:
        task = task_named(action_tasks, name)
        assert task["when"] == [
            "offsite_backup_action == 'backup'",
            f"offsite_backup_backup_mode == '{mode}'",
            "offsite_backup_resume_snapshot_guid == ''",
            "not ansible_check_mode",
        ]
        assert task["ansible.builtin.command"]["argv"] == [
            "systemctl",
            "start",
            "--wait",
            "{{ offsite_backup_unit_prefix }}-" + unit + ".service",
        ]
        assert "become_user" not in task

    resumed_task = task_named(action_tasks, "Run explicitly resumed encrypted off-site backup in hardened transient unit")
    assert resumed_task["when"] == [
        "offsite_backup_action == 'backup'",
        "offsite_backup_resume_snapshot_guid | length > 0",
        "not ansible_check_mode",
    ]
    assert resumed_task["no_log"] is True
    assert resumed_task["diff"] is False
    assert "become_user" not in resumed_task
    resumed_argv = render_jinja_literal(resumed_task["ansible.builtin.command"]["argv"], **action_context)
    resumed_text = " ".join(resumed_argv)
    assert resumed_argv[0] == "systemd-run"
    for flag in ("--wait", "--collect", "--pipe", "--quiet"):
        assert flag in resumed_argv
    for prop in sandbox_properties:
        assert prop in resumed_text, prop
    assert any("/srv/staging/complete:/srv/synthetic-source:norbind" in arg for arg in resumed_argv)
    assert "--property=TimeoutStartSec=21960s" in resumed_argv
    assert "--property=Nice=10" in resumed_argv
    assert resumed_argv[-13:] == [
        "--",
        f"/etc/offsite-backup/generations/{GENERATION}/bin/offsite-backup",
        "--config",
        "/etc/offsite-backup/current/policy.json",
        "backup",
        "--mode",
        "complete",
        "--resume-snapshot-guid",
        "2000000000000001",
        "--resume-repository-id",
        HEX_A,
        "--resume-selection-sha256",
        HEX_B,
    ]
    pilot_resumed_argv = render_jinja_literal(
        resumed_task["ansible.builtin.command"]["argv"],
        **dict(action_context, offsite_backup_backup_mode="pilot"),
    )
    assert pilot_resumed_argv[pilot_resumed_argv.index("--mode") + 1] == "pilot"
    assert any("/srv/staging/pilot:/srv/synthetic-source:norbind" in arg for arg in pilot_resumed_argv)
    check_task = task_named(action_tasks, "Check encrypted off-site backup repository integrity")
    assert check_task["ansible.builtin.command"]["argv"] == [
        "systemctl",
        "start",
        "--wait",
        "{{ offsite_backup_unit_prefix }}-check.service",
    ]
    assert check_task["changed_when"] is False

    verify_task = task_named(action_tasks, "Verify encrypted off-site backup restore in hardened transient unit")
    assert verify_task["when"] == [
        "offsite_backup_action == 'restore-verify'",
        "not ansible_check_mode",
    ]
    verify_argv = render_jinja_literal(verify_task["ansible.builtin.command"]["argv"], **action_context)
    verify_text = " ".join(verify_argv)
    assert verify_argv[0] == "systemd-run"
    for flag in ("--wait", "--collect", "--pipe", "--quiet"):
        assert flag in verify_argv
    for prop in sandbox_properties:
        assert prop in verify_text, prop
    verify_ro = next(arg for arg in verify_argv if arg.startswith("--property=BindReadOnlyPaths="))
    assert "/srv/manifest.json:/srv/manifest.json:norbind" in verify_ro
    assert all(token.endswith(":norbind") for token in verify_ro.split("=", 1)[1].split())
    verify_bind = next(arg for arg in verify_argv if arg.startswith("--property=BindPaths="))
    assert "/srv:/srv:norbind" in verify_bind
    assert "/srv/verify-target" not in verify_bind
    assert all(token.endswith(":norbind") for token in verify_bind.split("=", 1)[1].split())
    assert "--property=TimeoutStartSec=7560s" in verify_argv
    assert verify_argv[-7:] == [
        "restore-verify",
        "--snapshot-id",
        HEX_C,
        "--target",
        "/srv/verify-target",
        "--expected-manifest",
        "/srv/manifest.json",
    ]
    assert "--representative" not in verify_argv
    representative_context = dict(action_context, offsite_backup_restore_representative=True)
    representative_argv = render_jinja_literal(verify_task["ansible.builtin.command"]["argv"], **representative_context)
    assert representative_argv[-1] == "--representative"
    restore_task = task_named(action_tasks, "Restore encrypted off-site backup in hardened transient unit")
    assert restore_task["when"] == ["offsite_backup_action == 'restore'", "not ansible_check_mode"]
    assert restore_task["no_log"] is True
    assert restore_task["diff"] is False
    restore_argv = render_jinja_literal(restore_task["ansible.builtin.command"]["argv"], **action_context)
    restore_text = " ".join(restore_argv)
    for prop in sandbox_properties:
        if prop == "Requires=offsite-backup-probe.socket":
            continue
        assert prop in restore_text, prop
    restore_bind = next(arg for arg in restore_argv if arg.startswith("--property=BindPaths="))
    assert "/srv:/srv:norbind" in restore_bind
    assert "/srv/verify-target" not in restore_bind
    assert restore_argv[-5:] == [
        "restore",
        "--snapshot-id",
        HEX_C,
        "--target",
        "/srv/verify-target",
    ]
    assert "Requires=offsite-backup-probe.socket" not in restore_text
    for task in action_tasks:
        if task.get("name") != "Report deferred off-site backup action in check mode":
            assert "not ansible_check_mode" in task["when"]


# ---------------------------------------------------------------------------
# Negative regression coverage for P2 remediation items
# ---------------------------------------------------------------------------


def test_execute_timeout_terminates_before_kill_and_waits_for_grace(monkeypatch, controller):
    events = []

    class FakeStream:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True
            events.append(("close_stream",))

    class FakeProcess:
        def __init__(self, *, kill_after_grace, group_lingers):
            self.pid = 4321
            self.kill_after_grace = kill_after_grace
            self.group_lingers = group_lingers
            self.returncode = None
            self.communicate_calls = 0
            self.wait_calls = 0
            self.stdout = FakeStream()
            self.stderr = FakeStream()

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.wait_calls += 1
            events.append(("wait", timeout))
            if self.kill_after_grace and self.wait_calls == 1 and timeout is not None:
                raise controller.subprocess.TimeoutExpired(cmd="restic", timeout=timeout)
            self.returncode = 0
            return 0

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            events.append(("communicate", timeout))
            if timeout is not None and self.communicate_calls == 1:
                raise controller.subprocess.TimeoutExpired(cmd="restic", timeout=timeout)
            return (b"", b"")

    group_exists = {"value": True}

    def fake_killpg(pgid, sig):
        events.append(("killpg", pgid, sig))
        if sig == 0:
            if not group_exists["value"]:
                raise ProcessLookupError
            return
        if (sig == controller.signal.SIGTERM and not kill_after_grace) or sig == controller.signal.SIGKILL:
            group_exists["value"] = False

    def fake_kill(pid, sig):
        events.append(("kill", pid, sig))

    monkeypatch.setattr(controller.os, "kill", fake_kill)
    monkeypatch.setattr(controller.os, "killpg", fake_killpg)
    monkeypatch.setattr(controller.time, "sleep", lambda _seconds: None)

    for kill_after_grace in (False, True):
        events.clear()
        group_exists["value"] = True
        process = FakeProcess(kill_after_grace=kill_after_grace, group_lingers=False)
        popen_calls = []

        def fake_popen(argv, _process=process, _calls=popen_calls, **kwargs):
            _calls.append((list(argv), kwargs))
            return _process

        monkeypatch.setattr(controller.subprocess, "Popen", fake_popen)
        with pytest.raises(controller.CommandTimeout) as error:
            controller.execute(["/usr/bin/restic", "backup"], timeout=12)
        assert error.value.tool_name == "restic"
        _, popen_kwargs = popen_calls[-1]
        assert popen_kwargs["stdin"] == controller.subprocess.DEVNULL
        assert popen_kwargs["stdout"] == controller.subprocess.PIPE
        assert popen_kwargs["stderr"] == controller.subprocess.PIPE
        assert popen_kwargs["shell"] is False
        assert popen_kwargs["start_new_session"] is True
        assert events[0] == ("communicate", 12)
        assert events[1] == ("kill", 4321, controller.signal.SIGTERM)
        assert ("wait", controller.GRACEFUL_STOP_TIMEOUT_SECONDS) in events
        if not kill_after_grace:
            assert not any(event[0] == "killpg" and event[2] == controller.signal.SIGKILL for event in events)
        else:
            assert ("killpg", 4321, controller.signal.SIGKILL) in events
            assert events.index(("kill", 4321, controller.signal.SIGTERM)) < events.index(("killpg", 4321, controller.signal.SIGKILL))
        assert process.stdout.closed and process.stderr.closed


def test_execute_timeout_kills_lingering_descendants_and_closes_streams(monkeypatch, controller):
    events = []
    group_exists = {"value": True}

    class FakeStream:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    class FakeProcess:
        def __init__(self):
            self.pid = 8765
            self.returncode = None
            self.stdout = FakeStream()
            self.stderr = FakeStream()

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            self.returncode = 0
            return 0

        def communicate(self, timeout=None):
            raise controller.subprocess.TimeoutExpired(cmd="restic", timeout=timeout)

    def fake_killpg(pgid, sig):
        events.append(("killpg", pgid, sig))
        if sig == 0:
            if not group_exists["value"]:
                raise ProcessLookupError
            return
        if sig == controller.signal.SIGTERM:
            return
        if sig == controller.signal.SIGKILL:
            group_exists["value"] = False

    monkeypatch.setattr(controller.os, "kill", lambda pid, sig: events.append(("kill", pid, sig)))
    monkeypatch.setattr(controller.os, "killpg", fake_killpg)
    monkeypatch.setattr(controller.time, "sleep", lambda _seconds: None)
    process = FakeProcess()
    monkeypatch.setattr(controller.subprocess, "Popen", lambda *a, **k: process)
    with pytest.raises(controller.CommandTimeout):
        controller.execute(["/usr/bin/restic", "backup"], timeout=12)
    term_group = ("killpg", 8765, controller.signal.SIGTERM)
    kill_group = ("killpg", 8765, controller.signal.SIGKILL)
    assert term_group in events and kill_group in events
    assert events.index(term_group) < events.index(kill_group)
    assert process.stdout.closed and process.stderr.closed


def test_execute_base_exception_gracefully_stops_child(monkeypatch, controller):
    events = []

    class FakeStream:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True
            events.append(("close_stream",))

    class FakeProcess:
        def __init__(self):
            self.pid = 9876
            self.calls = 0
            self.returncode = None
            self.stdout = FakeStream()
            self.stderr = FakeStream()

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            self.returncode = 0
            return 0

        def communicate(self, timeout=None):
            self.calls += 1
            events.append(("communicate", timeout))
            if self.calls == 1:
                raise KeyboardInterrupt()
            return (b"", b"")

    process = FakeProcess()
    monkeypatch.setattr(controller.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(controller.os, "kill", lambda pid, sig: events.append(("kill", pid, sig)))
    monkeypatch.setattr(
        controller.os,
        "killpg",
        lambda pgid, sig: (_ for _ in ()).throw(ProcessLookupError()) if sig == 0 else events.append(("killpg", pgid, sig)),
    )
    with pytest.raises(KeyboardInterrupt):
        controller.execute(["/usr/bin/restic", "backup"], timeout=12)
    assert ("kill", 9876, controller.signal.SIGTERM) in events
    assert ("wait", controller.GRACEFUL_STOP_TIMEOUT_SECONDS) in events
    assert process.stdout.closed and process.stderr.closed


def test_pilot_and_complete_use_distinct_selection_files_and_scopes(tmp_path, controller, monkeypatch):
    env = build_environment(
        tmp_path,
        selection_entries=("approved_dir",),
        pilot_selection_entries=("standalone.txt",),
    )
    shutil.rmtree(env.mount / "standalone.txt") if (env.mount / "standalone.txt").is_dir() else (env.mount / "standalone.txt").unlink(
        missing_ok=True
    )
    install_identity_execute(controller, monkeypatch, env)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)

    complete_id = controller.backup(env.policy, "complete")
    assert complete_id == HEX_C
    assert fake.backup_mode == "complete"
    complete_paths = [str(env.mount / "approved_dir")]
    assert fake.paths_content.strip().splitlines() == complete_paths
    complete_digest = selection_sha256(["approved_dir"])
    assert f"selection:{complete_digest[:16]}" in fake.backup_tag
    complete_receipt = json.loads((controller._receipts_dir(env.policy) / f"{fake.run_id}.json").read_text())
    assert complete_receipt["selection_scope"] == "complete"
    assert complete_receipt["selection_sha256"] == complete_digest

    shutil.rmtree(env.mount / "approved_dir")
    (env.mount / "standalone.txt").write_text(STANDALONE_CONTENT)
    fake2 = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake2)
    pilot_id = controller.backup(env.policy, "pilot")
    assert pilot_id == HEX_C
    assert fake2.backup_mode == "pilot"
    assert fake2.paths_content.strip().splitlines() == [str(env.mount / "standalone.txt")]
    pilot_digest = selection_sha256(["standalone.txt"])
    assert f"selection:{pilot_digest[:16]}" in fake2.backup_tag
    pilot_receipt = json.loads((controller._receipts_dir(env.policy) / f"{fake2.run_id}.json").read_text())
    assert pilot_receipt["selection_scope"] == "pilot"
    assert pilot_receipt["selection_sha256"] == pilot_digest

    write_text(
        env.selection_file,
        json.dumps({"version": 1, "scope": "pilot", "entries": ["approved_dir"]}),
        0o640,
    )
    with pytest.raises(controller.BackupError) as scope_error:
        controller.backup(env.policy, "complete")
    assert scope_error.value.code == "invalid_selection"
    write_text(
        env.pilot_selection_file,
        json.dumps({"version": 1, "scope": "complete", "entries": ["standalone.txt"]}),
        0o640,
    )
    with pytest.raises(controller.BackupError) as pilot_scope_error:
        controller.backup(env.policy, "pilot")
    assert pilot_scope_error.value.code == "invalid_selection"


def test_validate_policy_rejects_shared_complete_and_pilot_selection_file(tmp_path, controller):
    env = build_environment(tmp_path)
    env.policy["pilot_selection_file"] = env.policy["selection_file"]
    with pytest.raises(controller.BackupError) as error:
        controller.validate_policy(env.policy)
    assert error.value.code == "invalid_policy"


def test_restore_verify_requires_non_empty_manifest(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    manifest_values = [None, ""]
    target = tmp_path / "empty_target"
    target.mkdir(mode=0o700)
    empty_manifest = tmp_path / "empty_manifest.json"
    write_json(empty_manifest, {}, 0o600)
    manifest_values.append(empty_manifest)
    for index, manifest in enumerate(manifest_values):
        target = tmp_path / f"empty_{index}"
        target.mkdir(mode=0o700)
        with pytest.raises(controller.BackupError) as error:
            controller.restore_verify(env.policy, HEX_C, target, manifest)
        assert error.value.code == "manifest_required"
        state = read_recovery_state(controller, env)
        assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
        assert state["operation_failed"]["restore_verify"] == 1
        assert state["last_run_success"]["restore_verify"] == 0
        assert state["in_progress"]["restore_verify"] == 0
        assert fake.operation_calls("restore") == []
    with pytest.raises(SystemExit) as exit_error:
        controller.main(["--config", str(env.policy_file), "restore-verify", "--snapshot-id", HEX_C, "--target", str(target)])
    assert exit_error.value.code == 2


@pytest.mark.parametrize(
    "scenario",
    [
        "missing_path",
        "extra_path",
        "missing_selection_tag",
        "missing_mode_tag",
        "wrong_mode_tag",
    ],
)
def test_candidate_snapshot_paths_and_tags_mismatch_fails_closed(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    default_paths = default_snapshot_paths(env)
    kwargs = {}
    if scenario == "missing_path":
        kwargs["candidate_paths"] = tuple(default_paths[:-1])
    elif scenario == "extra_path":
        kwargs["candidate_paths"] = tuple(default_paths + [str(env.mount / "unexpected.txt")])
    elif scenario == "missing_selection_tag":
        kwargs["candidate_tags"] = lambda fake: [tag for tag in fake._default_tags(candidate=True) if not tag.startswith("selection:")]
    elif scenario == "missing_mode_tag":
        kwargs["candidate_tags"] = lambda fake: [tag for tag in fake._default_tags(candidate=True) if not tag.startswith("mode:")]
    else:
        kwargs["candidate_tags"] = lambda fake: [
            "mode:pilot" if tag == "mode:complete" else tag for tag in fake._default_tags(candidate=True)
        ]
    fake = FakeRestic(env, **kwargs)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "candidate_snapshot_invalid"
    assert fake.operation_calls("tag") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert not list(controller._receipts_dir(env.policy).glob("*.json"))


@pytest.mark.parametrize(
    "scenario",
    [
        "missing_path",
        "extra_path",
        "missing_selection_tag",
        "missing_mode_tag",
        "wrong_mode_tag",
        "candidate_tag",
    ],
)
def test_promoted_snapshot_paths_and_tags_mismatch_fails_closed(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    default_paths = default_snapshot_paths(env)
    kwargs = {}
    if scenario == "missing_path":
        kwargs["promoted_paths"] = tuple(default_paths[:-1])
    elif scenario == "extra_path":
        kwargs["promoted_paths"] = tuple(default_paths + [str(env.mount / "unexpected.txt")])
    elif scenario == "missing_selection_tag":
        kwargs["promoted_tags"] = lambda fake: [
            tag for tag in fake._default_tags(state="complete", mode="complete") if not tag.startswith("selection:")
        ]
    elif scenario == "missing_mode_tag":
        kwargs["promoted_tags"] = lambda fake: [
            tag for tag in fake._default_tags(state="complete", mode="complete") if not tag.startswith("mode:")
        ]
    elif scenario == "wrong_mode_tag":
        kwargs["promoted_tags"] = lambda fake: [
            "mode:pilot" if tag == "mode:complete" else tag for tag in fake._default_tags(state="complete", mode="complete")
        ]
    else:
        kwargs["promoted_tags"] = lambda fake: [
            *fake._default_tags(state="complete", mode="complete"),
            "candidate",
        ]
    fake = FakeRestic(env, **kwargs)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "promoted_snapshot_invalid"
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert not list(controller._receipts_dir(env.policy).glob("*.json"))


@pytest.mark.parametrize("operation", ["backup", "check", "restore_verify"])
def test_initial_metrics_failure_still_finalizes_state(tmp_path, controller, monkeypatch, operation):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    prior_state_text = controller._recovery_state_path(env.policy).read_text()

    def failing_publish(policy, state):
        raise controller.BackupError("write_failed", "simulated metrics publication failure")

    monkeypatch.setattr(controller, "publish_metrics", failing_publish)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {"standalone.txt": "0" * 64}, 0o600)
    with pytest.raises(controller.BackupError) as error:
        if operation == "backup":
            controller.backup(env.policy, "complete")
        elif operation == "check":
            controller.check(env.policy)
        else:
            controller.restore_verify(env.policy, HEX_C, target, manifest)
    assert error.value.code == "write_failed"
    state_name = operation
    state = read_recovery_state(controller, env)
    assert state["in_progress"][state_name] == 0
    assert state["operation_failed"][state_name] == 1
    assert state["last_run_success"][state_name] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert controller._recovery_state_path(env.policy).read_text() != prior_state_text
    assert fake.calls == []


def test_sigterm_termination_requested_cleans_ephemeral_paths_state_and_lock(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env, backup_error=controller.TerminationRequested())
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.TerminationRequested):
        controller.backup(env.policy, "complete")
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert list(env.runtime_dir.iterdir()) == []
    lock_path = controller._operation_lock_path(env.policy)
    descriptor = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def test_termination_handler_raises_and_main_restores_previous_handler(tmp_path, controller, monkeypatch):
    with pytest.raises(controller.TerminationRequested):
        controller._handle_termination_signal(15, None)
    env = build_environment(tmp_path)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    sentinel = object()
    registrations = []

    def fake_signal(signum, handler):
        registrations.append((signum, handler))
        return sentinel

    monkeypatch.setattr(controller.signal, "signal", fake_signal)
    monkeypatch.setattr(controller.signal, "getsignal", lambda signum: sentinel)
    managed_policy = install_managed_runtime(controller, monkeypatch, env)
    assert controller.main(["--config", str(managed_policy), "check"]) == 0
    assert registrations[0][0] == controller.signal.SIGTERM
    assert callable(registrations[0][1])
    assert registrations[1] == (controller.signal.SIGTERM, sentinel)
    with pytest.raises(controller.TerminationRequested):
        registrations[0][1](controller.signal.SIGTERM, None)


@pytest.mark.parametrize("swap", ["inode", "file_type"])
def test_post_backup_selected_entry_inode_or_type_swap_fails_closed(tmp_path, controller, monkeypatch, swap):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)

    def mutating_restic(policy, *args, timeout, **kwargs):
        result = fake(policy, *args, timeout=timeout, **kwargs)
        if args and args[0] == "backup":
            target = env.mount / "standalone.txt"
            if swap == "inode":
                replacement = env.mount / ".standalone.replacement"
                replacement.write_text(STANDALONE_CONTENT)
                os.replace(replacement, target)
            else:
                target.unlink()
                target.mkdir()
        return result

    monkeypatch.setattr(controller, "run_restic", mutating_restic)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "source_changed"
    assert fake.operation_calls("tag") == []
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert not list(controller._receipts_dir(env.policy).glob("*.json"))


def test_large_selection_validates_quickly_and_overlap_still_rejected(tmp_path, controller):
    env = build_environment(tmp_path, mount_file_contents=False, selection_entries=("bulk_dir",))
    bulk = env.mount / "bulk_dir"
    bulk.mkdir()
    entries = []
    for index in range(500):
        name = f"file_{index:03d}.txt"
        write_text(bulk / name, "synthetic", 0o600)
        entries.append(f"bulk_dir/{name}")
    write_text(env.selection_file, json.dumps({"version": 1, "entries": entries}), 0o640)
    start = time.monotonic()
    digest, resolved = controller.load_and_validate_selection(
        env.selection_file,
        env.mount,
        os.lstat(env.mount).st_dev,
        expected_scope="complete",
    )
    elapsed = time.monotonic() - start
    assert elapsed < 5.0
    assert len(resolved) == 500
    assert digest == selection_sha256(entries)
    write_text(
        env.selection_file,
        json.dumps({"version": 1, "entries": [*entries, "bulk_dir"]}),
        0o640,
    )
    with pytest.raises(controller.BackupError) as error:
        controller.load_and_validate_selection(env.selection_file, env.mount, os.lstat(env.mount).st_dev)
    assert error.value.code == "invalid_selection"


@pytest.mark.parametrize("scenario", ["candidate", "missing_tags", "wrong_mode", "not_found"])
def test_restore_rejects_unpromoted_or_invalid_snapshot(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path)
    target = tmp_path / "restore_target"
    target.mkdir(mode=0o700)
    paths = default_snapshot_paths(env)
    if scenario == "candidate":
        record = {
            "tags": ["offsite-backup", "mode:complete", "candidate", "run:x", f"selection:{selection_sha256(env.selection_entries)[:16]}"],
            "paths": paths,
        }
        snapshot_id = HEX_C
        expected_code = "snapshot_not_promoted"
    elif scenario == "missing_tags":
        record = {"tags": ["offsite-backup", "state:complete"], "paths": paths}
        snapshot_id = HEX_C
        expected_code = "snapshot_not_promoted"
    elif scenario == "wrong_mode":
        record = {"tags": snapshot_tags(env, mode="pilot", state="complete"), "paths": paths}
        snapshot_id = HEX_C
        expected_code = "snapshot_not_promoted"
    else:
        record = None
        snapshot_id = HEX_A
        expected_code = "snapshot_not_found"
    snapshot_records = {HEX_C: record} if record is not None else {}
    fake = FakeRestic(env, snapshot_records=snapshot_records)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.restore(env.policy, snapshot_id, target)
    assert error.value.code == expected_code
    assert fake.operation_calls("restore") == []


def test_restore_fails_closed_on_lock_contention(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    env.policy["lock_wait_seconds"] = 0
    target = tmp_path / "restore_target"
    target.mkdir(mode=0o700)
    controller._ensure_state_layout(env.policy)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    lock_path = controller._operation_lock_path(env.policy)
    holder = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(controller.BackupError) as error:
            controller.restore(env.policy, HEX_C, target)
        assert error.value.code == "lock_timeout"
        assert fake.operation_calls("restore") == []
    finally:
        os.close(holder)


@pytest.mark.parametrize("operation", ["restore", "restore_verify"])
def test_restore_and_restore_verify_reject_unsafe_targets(tmp_path, controller, monkeypatch, operation):
    env = build_environment(tmp_path)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {"standalone.txt": "0" * 64}, 0o600)

    def invoke(target):
        if operation == "restore":
            controller.restore(env.policy, HEX_C, target)
        else:
            controller.restore_verify(env.policy, HEX_C, target, manifest)

    for index, mode in enumerate((0o755, 0o750, 0o777)):
        bad = tmp_path / f"bad_perm_{index}"
        bad.mkdir(mode=0o700)
        bad.chmod(mode)
        with pytest.raises(controller.BackupError) as error:
            invoke(bad)
        assert error.value.code == "invalid_restore_target"
        bad.chmod(0o700)

    for _index, protected in enumerate(
        [
            env.config_dir,
            env.state_dir,
            env.cache_dir,
            env.runtime_dir,
            env.rclone_config_file.parent,
            env.metrics_dir,
        ]
    ):
        with pytest.raises(controller.BackupError) as error:
            invoke(protected)
        assert error.value.code == "invalid_restore_target"

    owned = tmp_path / "owner_target"
    owned.mkdir(mode=0o700)
    real_lstat = os.lstat

    def altered_lstat(path, *args, **kwargs):
        result = real_lstat(path, *args, **kwargs)
        if Path(path) == owned:
            values = list(result)
            values[4] = os.geteuid() + 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(controller.os, "lstat", altered_lstat)
    with pytest.raises(controller.BackupError) as error:
        invoke(owned)
    assert error.value.code == "invalid_restore_target"
    assert fake.operation_calls("restore") == []


@pytest.mark.parametrize(
    "scenario",
    ["pinned_missing", "identity_exists", "recovery_records", "recovery_corrupt"],
)
def test_init_exit10_refuses_pinned_identity_or_existing_recovery_state(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path, expected_repository_id="" if scenario != "pinned_missing" else HEX_A)
    if scenario == "identity_exists":
        identity = controller._repository_identity_path(env.policy)
        identity.parent.mkdir(parents=True, exist_ok=True)
        write_text(identity, json.dumps({"repository_id": HEX_A}), 0o600)
        original_identity = identity.read_text()
    elif scenario == "recovery_records":
        seed_recovery_state(controller, env, prior_recovery_state(controller))
        original_state = controller._recovery_state_path(env.policy).read_text()
    elif scenario == "recovery_corrupt":
        state_path = controller._recovery_state_path(env.policy)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        write_text(state_path, "{corrupt", 0o600)
        original_state = state_path.read_text()
    fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 10)])
    lsf_calls = []
    monkeypatch.setattr(controller, "run_restic", fake)
    monkeypatch.setattr(controller, "execute", lambda argv, *, timeout, env=None, **kwargs: lsf_calls.append(argv) or b"")
    expected = {
        "pinned_missing": "pinned_repository_missing",
        "identity_exists": "existing_repository_identity_present",
        "recovery_records": "existing_recovery_state_present",
        "recovery_corrupt": "existing_recovery_state_present",
    }[scenario]
    with pytest.raises(controller.BackupError) as error:
        controller.init_repository(env.policy, True)
    assert error.value.code == expected
    assert fake.operation_calls("init") == []
    assert lsf_calls == []
    if scenario == "identity_exists":
        assert controller._repository_identity_path(env.policy).read_text() == original_identity
    elif scenario in {"recovery_records", "recovery_corrupt"}:
        assert controller._recovery_state_path(env.policy).read_text() == original_state


def _helper_workspace(tmp_path, *, rclone_mode=0o600, config_mode=0o750):
    root = tmp_path / "helper"
    root.mkdir(mode=0o755, exist_ok=True)
    root.chmod(0o755)
    state = root / "state"
    config = root / "config"
    lock_dir = root / "lock"
    bin_dir = root / "bin"
    for directory, mode in (
        (state, 0o700),
        (state / "state", 0o700),
        (state / "state" / "receipts", 0o700),
        (state / "rclone", 0o700),
        (config, config_mode),
        (lock_dir, 0o750),
        (bin_dir, 0o755),
    ):
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(mode)
    lock_file = lock_dir / "operation.lock"
    write_text(lock_file, "", 0o660)
    return SimpleNamespace(
        root=root,
        state=state,
        config=config,
        lock_dir=lock_dir,
        lock_file=lock_file,
        bin_dir=bin_dir,
    )


def _helper_policy():
    return {
        "schema_version": 1,
        "probe_uid": 2001,
        "worker_uid": 2002,
        "probe_listener_uid": 0,
        "selinux_worker_domain": "offsite_backup_worker_t",
        "selinux_probe_domain": "offsite_backup_probe_t",
        "selinux_listener_domain": "offsite_backup_probe_t",
        "probe_socket": "/run/offsite-backup-probe/probe.sock",
        "approval_dir": "/etc/offsite-backup/approvals",
        "zpool_path": "/usr/sbin/zpool",
        "zfs_path": "/usr/sbin/zfs",
        "source": {
            "pool": POOL_NAME,
            "pool_guid": POOL_GUID,
            "dataset": DATASET,
            "snapshot_name_pattern": "^offsite-backup-[0-9]{8}T[0-9]{6}Z$",
            "staging_views": {"pilot": "/srv/staging/pilot", "complete": "/srv/staging/complete"},
        },
    }


def _helper_plan(workspace, *, uid=None, gid=None, reseed=False, rclone_content="NEW_TOKEN_SENTINEL\n", generation=None):
    file_uid = os.getuid() if uid is None else uid
    file_gid = os.getgid() if gid is None else gid
    policy_content = json.dumps(_helper_policy(), sort_keys=True) + "\n"
    return {
        "schema_version": 3,
        "lock_file": str(workspace.lock_file),
        "state_dir": str(workspace.state),
        "config_root": str(workspace.config),
        "probe_gid": file_gid,
        "generation_files": [
            {
                "path": "repository",
                "content": "rclone:gdrive-offsite:offsite/repo\n",
                "uid": file_uid,
                "gid": file_gid,
                "mode": "0640",
            },
            {
                "path": "repository.password",
                "content": "PASSWORD_SENTINEL_do_not_print\n",
                "uid": file_uid,
                "gid": file_gid,
                "mode": "0640",
            },
            {
                "path": "policy.json",
                "content": policy_content,
                "uid": file_uid,
                "gid": file_gid,
                "mode": "0640",
            },
        ],
        "files": [
            {
                "path": str(workspace.state / "rclone" / "rclone.conf"),
                "content": rclone_content,
                "uid": file_uid,
                "gid": file_gid,
                "mode": "0600",
                "privileged": False,
                "only_if_absent_or_reseed": True,
                "reseed": reseed,
            },
            {
                "path": str(workspace.bin_dir / "offsite-backup"),
                "content": "#!/usr/bin/python3\n",
                "uid": file_uid,
                "gid": file_gid,
                "mode": "0755",
                "privileged": True,
            },
        ],
    }


def _run_helper_in_process(helper, plan):
    original_stdin = sys.stdin
    stdout = io.StringIO()
    stderr = io.StringIO()
    sys.stdin = io.StringIO(json.dumps(plan))
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            return helper.main([]), stdout.getvalue(), stderr.getvalue()
    finally:
        sys.stdin = original_stdin


def _finish_fixture_publication(helper, workspace, generation, monkeypatch, *, loaded_generation=None):
    commands = []

    def systemctl(*args):
        commands.append(args)
        if args[0] != "show":
            return ""
        unit = args[-1]
        binary = "offsite-backup-probe" if "probe@" in unit else "offsite-backup"
        effective_generation = loaded_generation or generation
        return (
            "LoadState=loaded\nNeedDaemonReload=no\n"
            f"Environment=OFFSITE_BACKUP_POLICY_GENERATION={effective_generation}\n"
            f"ExecStart={{ path={workspace.config}/generations/{effective_generation}/bin/{binary} ; }}\n"
        )

    monkeypatch.setattr(helper, "_systemctl", systemctl)
    assert helper._finish_publication(str(workspace.config), str(workspace.lock_file), generation, "offsite-backup")
    assert commands[-1] == ("restart", "offsite-backup-probe.socket")


def test_apply_config_helper_atomic_generation_apply_preserve_reseed_and_sanitized_summary(tmp_path):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 0, stderr
    summary = json.loads(stdout)
    generation_id = summary["generation"]
    assert summary["changed"] is True
    assert summary["updated_count"] == 2
    assert len(generation_id) == 64 and all(ch in "0123456789abcdef" for ch in generation_id)
    assert "PASSWORD_SENTINEL" not in stdout
    assert str(workspace.config) not in stdout
    assert str(workspace.root) not in stdout
    current = workspace.config / "current"
    assert current.is_symlink()
    assert os.readlink(current) == f"generations/{generation_id}"
    generation_path = workspace.config / "generations" / generation_id
    manifest = json.loads((generation_path / "generation.json").read_text())
    assert manifest["generation"] == generation_id
    assert set(manifest["files"]) == {"policy.json", "repository", "repository.password", "probe.json"}
    assert stat.S_IMODE((generation_path / "generation.json").stat().st_mode) == 0o640
    probe_manifest = json.loads((generation_path / "probe-manifest.json").read_text())
    assert set(probe_manifest["files"]) == {"probe.json"}
    assert stat.S_IMODE((generation_path / "probe-manifest.json").stat().st_mode) == 0o640
    assert stat.S_IMODE((generation_path / "probe.json").stat().st_mode) == 0o640
    assert (current / "repository").read_text() == "rclone:gdrive-offsite:offsite/repo\n"
    assert stat.S_IMODE((current / "repository").stat().st_mode) == 0o640
    assert stat.S_IMODE((workspace.state / "rclone" / "rclone.conf").stat().st_mode) == 0o600
    assert (workspace.bin_dir / "offsite-backup").read_text().startswith("#!")
    assert (workspace.config / ".publication-incomplete").exists()

    rclone_config = workspace.state / "rclone" / "rclone.conf"
    rclone_config.write_text("REFRESHED_TOKEN_SENTINEL\n")
    rclone_config.chmod(0o600)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 0, stderr
    summary = json.loads(stdout)
    assert summary["changed"] is False and summary["updated_count"] == 0
    assert summary["generation"] == generation_id
    assert rclone_config.read_text() == "REFRESHED_TOKEN_SENTINEL\n"
    rclone_config.chmod(0o644)
    code, stdout, _ = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 0
    summary = json.loads(stdout)
    assert summary["changed"] is True and summary["updated_count"] == 1
    assert summary["generation"] == generation_id
    assert stat.S_IMODE(rclone_config.stat().st_mode) == 0o600
    assert rclone_config.read_text() == "REFRESHED_TOKEN_SENTINEL\n"
    code, stdout, _ = _run_helper_in_process(helper, _helper_plan(workspace, reseed=True))
    assert code == 0 and json.loads(stdout)["changed"] is True
    assert rclone_config.read_text() == "NEW_TOKEN_SENTINEL\n"


@pytest.mark.parametrize(
    "symlink_case",
    [
        "config_dir",
        "state_dir_subdir",
        "receipts_dir",
        "rclone_dir",
        "repository_target",
        "rclone_target",
        "script_target",
        "ancestor",
    ],
)
def test_apply_config_helper_rejects_symlinks_without_mutation(tmp_path, symlink_case):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    outside_file = outside / "sensitive.txt"
    write_text(outside_file, "OUTSIDE_UNCHANGED\n", 0o600)
    if symlink_case == "config_dir":
        real_config = tmp_path / "real_config"
        real_config.mkdir(mode=0o750)
        workspace.config.rmdir()
        workspace.config.symlink_to(real_config, target_is_directory=True)
        protected_target = real_config / "current"
    elif symlink_case == "state_dir_subdir":
        shutil.rmtree(workspace.state / "state")
        (workspace.state / "state").symlink_to(outside, target_is_directory=True)
        protected_target = workspace.config / "current"
    elif symlink_case == "receipts_dir":
        shutil.rmtree(workspace.state / "state" / "receipts")
        (workspace.state / "state" / "receipts").symlink_to(outside, target_is_directory=True)
        protected_target = workspace.config / "current"
    elif symlink_case == "rclone_dir":
        shutil.rmtree(workspace.state / "rclone")
        (workspace.state / "rclone").symlink_to(outside, target_is_directory=True)
        protected_target = workspace.config / "current"
    elif symlink_case == "repository_target":
        generations = workspace.config / "generations"
        generations.symlink_to(outside, target_is_directory=True)
        protected_target = outside / "repository"
    elif symlink_case == "rclone_target":
        rclone_config = workspace.state / "rclone" / "rclone.conf"
        rclone_config.symlink_to(outside_file)
        protected_target = workspace.config / "current"
    elif symlink_case == "script_target":
        script = workspace.bin_dir / "offsite-backup"
        script.symlink_to(outside_file)
        protected_target = workspace.config / "current"
    else:
        real_parent = tmp_path / "real_parent"
        real_parent.mkdir(mode=0o750)
        workspace.config.rmdir()
        link_parent = tmp_path / "link_parent"
        link_parent.symlink_to(real_parent, target_is_directory=True)
        workspace.config = link_parent / "config"
        protected_target = real_parent / "config" / "current"
        outside.mkdir(exist_ok=True)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 1
    assert stdout == ""
    assert "symlink" in stderr.lower() or "missing" in stderr.lower() or "unsafe" in stderr.lower()
    assert outside_file.read_text() == "OUTSIDE_UNCHANGED\n"
    if symlink_case != "repository_target":
        assert not protected_target.exists()
    assert not (workspace.config / "current").exists() or workspace.config.is_symlink()
    if symlink_case != "rclone_target":
        assert not (workspace.state / "rclone" / "rclone.conf").exists()
    if symlink_case != "script_target":
        assert not (workspace.bin_dir / "offsite-backup").exists()


def test_apply_config_helper_rejects_hardlinked_targets_without_mutation(tmp_path):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    target = workspace.bin_dir / "offsite-backup"
    outside = tmp_path / "outside_repository"
    write_text(outside, "ORIGINAL_HARDLINK_CONTENT\n", 0o600)
    os.link(outside, target)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 1
    assert stdout == ""
    assert "hardlink" in stderr.lower()
    assert outside.read_text() == "ORIGINAL_HARDLINK_CONTENT\n"
    assert target.read_text() == "ORIGINAL_HARDLINK_CONTENT\n"
    assert not (workspace.config / "current").exists()
    assert not (workspace.config / "generations").exists()
    assert not (workspace.state / "rclone" / "rclone.conf").exists()


@pytest.mark.parametrize("mismatch", ["uid", "gid", "parent_uid"])
def test_apply_config_helper_rejects_foreign_worker_target_without_fchown(tmp_path, monkeypatch, mismatch):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    rclone_config = workspace.state / "rclone" / "rclone.conf"
    original_content = "REFRESHED_OWNER_TEST\n"
    write_text(rclone_config, original_content, 0o600)
    plan = _helper_plan(workspace)
    entry = next(item for item in plan["files"] if item["path"] == str(rclone_config))
    fchown_calls = []

    def forbidden_fchown(*args, **kwargs):
        fchown_calls.append((args, kwargs))
        raise AssertionError("fchown must not be called on existing worker targets")

    monkeypatch.setattr(helper.os, "geteuid", lambda: 0)
    monkeypatch.setattr(helper.os, "fchown", forbidden_fchown)
    real_fstat = os.fstat
    real_lstat = os.lstat

    def altered_fstat(descriptor):
        result = real_fstat(descriptor)
        if stat.S_ISREG(result.st_mode):
            values = list(result)
            if mismatch == "uid":
                values[4] = 424242
            elif mismatch == "gid":
                values[5] = 424242
            return os.stat_result(values)
        return result

    def altered_lstat(path, *args, **kwargs):
        result = real_lstat(path, *args, **kwargs)
        if mismatch == "parent_uid" and Path(path) == rclone_config.parent:
            values = list(result)
            values[4] = 424242
            return os.stat_result(values)
        return result

    if mismatch in ("uid", "gid"):
        monkeypatch.setattr(helper.os, "fstat", altered_fstat)
    else:
        monkeypatch.setattr(helper.os, "lstat", altered_lstat)
    with pytest.raises(helper.ApplyError) as error:
        helper._apply_file(entry)
    assert "unexpected owner" in str(error.value).lower()
    assert fchown_calls == []
    assert rclone_config.read_text() == original_content
    assert stat.S_IMODE(rclone_config.stat().st_mode) == 0o600


def test_apply_config_helper_rejects_unsafe_privileged_ancestor_without_mutation(tmp_path, monkeypatch):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    workspace.config.chmod(0o777)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 1
    assert stdout == ""
    assert "permissions" in stderr.lower()
    assert not (workspace.config / "current").exists()
    assert not (workspace.config / "generations").exists()
    assert workspace.lock_file.exists()

    workspace.config.chmod(0o750)
    foreign_uid = 99999
    if foreign_uid in {0, os.geteuid(), os.lstat("/").st_uid}:
        foreign_uid = 424242
    assert foreign_uid not in {0, os.geteuid(), os.lstat("/").st_uid}
    real_lstat = os.lstat

    def altered_lstat(path, *args, **kwargs):
        result = real_lstat(path, *args, **kwargs)
        if Path(path) == workspace.config:
            values = list(result)
            values[4] = foreign_uid
            return os.stat_result(values)
        return result

    monkeypatch.setattr(helper.os, "lstat", altered_lstat)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 1
    assert stdout == ""
    assert "ownership" in stderr.lower()
    assert not (workspace.config / "current").exists()
    assert not (workspace.config / "generations").exists()
    assert workspace.lock_file.exists()


def test_apply_config_helper_validates_plan_and_entry_shape(tmp_path):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    valid = _helper_plan(workspace)
    duplicate_generation = copy.deepcopy(valid)
    duplicate_generation["generation_files"].append(copy.deepcopy(duplicate_generation["generation_files"][0]))
    duplicate_direct = copy.deepcopy(valid)
    duplicate_direct["files"].append(copy.deepcopy(duplicate_direct["files"][0]))
    reserved_generation = copy.deepcopy(valid)
    reserved_generation["generation_files"].append(
        {
            "path": "probe.json",
            "content": "{}",
            "uid": os.getuid(),
            "gid": os.getgid(),
            "mode": "0640",
        }
    )
    missing_probe_fields = copy.deepcopy(valid)
    next(entry for entry in missing_probe_fields["generation_files"] if entry["path"] == "policy.json")["content"] = (
        json.dumps({"schema_version": 1}) + "\n"
    )
    unknown_field = copy.deepcopy(valid)
    unknown_field["unknown"] = True
    bad_entries = [
        None,
        {"state_dir": str(workspace.state), "files": []},
        valid | {"schema_version": 2},
        valid | {"lock_file": "/tmp/../tmp/x"},
        valid | {"config_root": "/tmp/../config"},
        valid | {"probe_gid": True},
        valid | {"probe_gid": -1},
        duplicate_generation,
        duplicate_direct,
        reserved_generation,
        missing_probe_fields,
        unknown_field,
    ]
    for bad_plan in bad_entries:
        code, stdout, _stderr = _run_helper_in_process(helper, bad_plan)
        assert code == 1
        assert stdout == ""


def test_sensitive_values_are_absent_from_recovery_state_identity_receipts_metrics_and_logs(
    tmp_path, controller, monkeypatch, caplog, capsys
):
    password = "PASSWORD_STATE_SENTINEL_44aa"
    client_secret = "CLIENT_SECRET_STATE_SENTINEL_55bb"
    token = '{"access_token":"TOKEN_STATE_SENTINEL_66cc","refresh_token":"REFRESH_STATE_SENTINEL_77dd"}'
    private_dir = "private_dir_state_88ee"
    private_file = "private_file_state_99ff.txt"
    env = build_environment(
        tmp_path,
        selection_entries=(private_dir, private_file),
        password_content=password,
        rclone_config_content=(f"[{REMOTE_NAME}]\ntype = drive\nclient_id = synthetic\nclient_secret = {client_secret}\ntoken = {token}\n"),
    )
    write_text(env.mount / private_file, "private")
    (env.mount / private_dir).mkdir()
    install_identity_execute(controller, monkeypatch, env)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with caplog.at_level(logging.DEBUG):
        snapshot_id = controller.backup(env.policy, "complete")
    captured = capsys.readouterr()
    state_text = controller._recovery_state_path(env.policy).read_text()
    receipt_files = sorted(controller._receipts_dir(env.policy).glob("*.json"))
    assert receipt_files
    receipt_text = receipt_files[-1].read_text()
    metrics_text = env.metrics_file.read_text()
    log_text = "\n".join(record.getMessage() for record in caplog.records) + caplog.text
    sensitive = [
        password,
        client_secret,
        "TOKEN_STATE_SENTINEL_66cc",
        "REFRESH_STATE_SENTINEL_77dd",
        private_dir,
        private_file,
        str(env.mount / private_dir),
        str(env.mount / private_file),
        str(env.config_dir),
        str(env.state_dir),
    ]
    for text in (state_text, receipt_text, metrics_text, log_text, captured.out, captured.err):
        for value in sensitive:
            assert value not in text, value
    assert snapshot_id not in metrics_text
    assert snapshot_id not in log_text

    identity_path = controller._repository_identity_path(env.policy)
    controller.atomic_write_json(
        identity_path,
        {"schema_version": 1, "repository_id": HEX_A, "initialized_at": 1},
        0o600,
    )
    identity_text = identity_path.read_text()
    for value in sensitive:
        assert value not in identity_text
    assert set(json.loads(identity_text)) == {"schema_version", "repository_id", "initialized_at"}


# ---------------------------------------------------------------------------
# Package A security hardening: approval binding, probe confinement and generation
# ---------------------------------------------------------------------------


def write_generation_bundle(config_root: Path, policy: dict, generation_id: str = GENERATION) -> Path:
    config_root.mkdir(mode=0o755, exist_ok=True)
    config_root.chmod(0o755)
    generations = config_root / "generations"
    generations.mkdir(mode=0o755, exist_ok=True)
    generations.chmod(0o755)
    generation_dir = generations / generation_id
    generation_dir.mkdir(mode=0o755, exist_ok=True)
    generation_dir.chmod(0o755)
    policy_content = json.dumps(policy, sort_keys=True, indent=2) + "\n"
    policy_path = generation_dir / "policy.json"
    write_text(policy_path, policy_content, 0o640)
    generated_files = {"policy.json": policy_content.encode()}
    for relative_name, policy_key in (
        ("repository", "repository_file"),
        ("repository.password", "password_file"),
        ("selection.json", "selection_file"),
        ("pilot-selection.json", "pilot_selection_file"),
    ):
        source_value = policy.get(policy_key)
        if isinstance(source_value, str) and Path(source_value).is_file():
            content = Path(source_value).read_text()
            write_text(generation_dir / relative_name, content, 0o640)
            generated_files[relative_name] = content.encode()
    probe_metadata = {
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
            "pool": policy["source"]["pool"],
            "pool_guid": policy["source"]["pool_guid"],
            "dataset": policy["source"]["dataset"],
            "snapshot_name_pattern": policy["source"]["snapshot_name_pattern"],
            "staging_views": dict(policy["source"]["staging_views"]),
        },
    }
    probe_content = json.dumps(probe_metadata, sort_keys=True, indent=2) + "\n"
    write_text(generation_dir / "probe.json", probe_content, 0o640)
    generated_files["probe.json"] = probe_content.encode()
    manifest = {
        "schema_version": 1,
        "generation": generation_id,
        "files": {name: hashlib.sha256(content).hexdigest() for name, content in sorted(generated_files.items())},
    }
    write_text(generation_dir / "generation.json", json.dumps(manifest, sort_keys=True, indent=2) + "\n", 0o644)
    probe_manifest = {
        "schema_version": 1,
        "generation": generation_id,
        "files": {"probe.json": hashlib.sha256(probe_content.encode()).hexdigest()},
    }
    write_text(
        generation_dir / "probe-manifest.json",
        json.dumps(probe_manifest, sort_keys=True, indent=2) + "\n",
        0o644,
    )
    current = config_root / "current"
    if current.is_symlink() or current.exists():
        current.unlink()
    current.symlink_to(f"generations/{generation_id}")
    return current / "policy.json"


def install_managed_runtime(controller, monkeypatch, env, *, config_root=None, policy=None, unit="check"):
    policy_data = policy if policy is not None else json.loads(Path(env.policy_file).read_text())
    generation_id = policy_data.get("policy_generation") or GENERATION
    root = Path(config_root) if config_root is not None else Path(env.root) / "managed_config"
    managed_policy_path = write_generation_bundle(root, policy_data, generation_id)
    runtime_root = Path(env.root) / "managed_runtime"
    runtime_root.mkdir(mode=0o755, exist_ok=True)
    enforce = runtime_root / "selinux_enforce"
    enforce.write_text("1")
    context = runtime_root / "selinux_context"
    context.write_text("system_u:system_r:offsite_backup_worker_t:s0")
    cgroup = runtime_root / "cgroup"
    cgroup.write_text(f"0::/system.slice/offsite-backup-{unit}.service\n")
    monkeypatch.setattr(controller, "SELINUX_ENFORCE_PATH", enforce)
    monkeypatch.setattr(controller, "SELF_SELINUX_CONTEXT_PATH", context)
    monkeypatch.setattr(controller, "MANAGED_CONFIG_PATH", managed_policy_path)
    monkeypatch.setattr(controller, "MANAGED_ROOT_UID", os.getuid())
    monkeypatch.setattr(controller, "SELF_CGROUP_PATH", cgroup)
    monkeypatch.setenv(controller.POLICY_GENERATION_ENV, generation_id)
    return managed_policy_path


def test_approval_publication_binds_staging_view_identity_and_selection(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    published_view = tmp_path / "published_complete"
    shutil.copytree(env.mount, published_view)
    staging_live = tmp_path / "staging_live"
    staging_live.mkdir(mode=0o755)
    env.policy["source"]["staging_views"]["complete"] = str(published_view)
    monkeypatch.setattr(
        controller,
        "_publication_snapshot_guid",
        lambda policy, dataset, name: env.staging_snapshot_guid if dataset == env.staging_dataset else env.snapshot_guid,
    )
    selection_file = Path(env.policy["selection_file"])
    write_text(selection_file, json.dumps({"version": 1, "scope": "complete", "entries": list(env.selection_entries)}), 0o640)
    mount_id = real_mount_id(published_view)
    live_mount_id = real_mount_id(staging_live)
    mountinfo = tmp_path / "publish_mountinfo"
    mountinfo.write_text(
        f"{mount_id} 1 0:50 / {published_view} ro,relatime shared:1 - zfs "
        f"{env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
        f"{live_mount_id} 1 0:51 / {staging_live} rw,relatime shared:2 - zfs {env.staging_dataset} rw,noatime\n"
    )
    monkeypatch.setattr(controller, "MOUNTINFO_PATH", mountinfo)
    descriptor = os.open(published_view, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        expected_filesystem_id, _st_dev, _st_ino = _SECURITY.descriptor_filesystem_identity(descriptor)
    finally:
        os.close(descriptor)
    monkeypatch.setattr(
        controller,
        "_snapshot_reference_filesystem_identity",
        lambda live_fd, snapshot_name: expected_filesystem_id,
    )
    monkeypatch.setattr(
        controller,
        "_load_and_validate_selection_details",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("pathname walker must not be used")),
    )
    Path(env.policy["approval_dir"]).mkdir(parents=True, exist_ok=True)
    Path(env.policy["approval_dir"]).chmod(0o750)
    for scope in ("complete", "pilot"):
        approval_file = Path(env.policy["approval_dir"]) / f"{scope}.json"
        if approval_file.exists():
            approval_file.unlink()
    env.policy["_trusted_owner"] = os.getuid()
    real_geteuid = os.geteuid
    monkeypatch.setattr(controller.os, "geteuid", lambda: 0)
    try:
        approval = controller.publish_approval(
            env.policy,
            scope="complete",
            original_snapshot_name=env.snapshot_name,
            original_snapshot_guid=env.snapshot_guid,
            staging_dataset=env.staging_dataset,
            staging_snapshot_name=env.staging_snapshot_name,
            staging_snapshot_guid=env.staging_snapshot_guid,
            staging_live_mountpoint=str(staging_live),
        )
    finally:
        monkeypatch.setattr(controller.os, "geteuid", real_geteuid)
    approval_path = Path(env.policy["approval_dir"]) / "complete.json"
    assert stat.S_IMODE(approval_path.stat().st_mode) == 0o640
    stored = json.loads(approval_path.read_text())
    assert stored == approval
    assert stored["staging_filesystem_id"] == expected_filesystem_id
    assert stored["staging_st_dev"] == os.lstat(published_view).st_dev
    assert stored["staging_root_ino"] == os.lstat(published_view).st_ino
    assert stored["selection_sha256"] == selection_sha256(env.selection_entries)
    assert stored["policy_generation"] == env.policy["policy_generation"]
    assert stored["original_snapshot_guid"] == env.snapshot_guid
    assert stored["staging_snapshot_guid"] == env.staging_snapshot_guid

    # Publication requires the host operation lock and fails closed under contention.
    env.policy["lock_wait_seconds"] = 0
    lock_descriptor = os.open(env.lock_file, os.O_RDWR)
    monkeypatch.setattr(controller.os, "geteuid", lambda: 0)
    try:
        fcntl.flock(lock_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(controller.BackupError) as lock_error:
            controller.publish_approval(
                env.policy,
                scope="complete",
                original_snapshot_name=env.snapshot_name,
                original_snapshot_guid=env.snapshot_guid,
                staging_dataset=env.staging_dataset,
                staging_snapshot_name=env.staging_snapshot_name,
                staging_snapshot_guid=env.staging_snapshot_guid,
                staging_live_mountpoint=str(staging_live),
            )
        assert lock_error.value.code == "lock_timeout"
    finally:
        fcntl.flock(lock_descriptor, fcntl.LOCK_UN)
        os.close(lock_descriptor)
        monkeypatch.setattr(controller.os, "geteuid", real_geteuid)


def test_snapshot_reference_identity_uses_final_path_open_without_directory(tmp_path, controller, monkeypatch):
    live_root = tmp_path / "live"
    snapshot_root = live_root / ".zfs" / "snapshot"
    snapshot_name = "offsite-backup-20260101T000000Z"
    (snapshot_root / snapshot_name).mkdir(parents=True)
    (snapshot_root / "plain-file").write_text("not a directory")
    outside = tmp_path / "outside"
    outside.mkdir()
    (snapshot_root / "snapshot-link").symlink_to(outside, target_is_directory=True)
    live_fd = os.open(live_root, os.O_RDONLY | os.O_DIRECTORY)
    real_open = os.open
    opened = []

    def tracking_open(path, flags, *args, **kwargs):
        descriptor = real_open(path, flags, *args, **kwargs)
        opened.append((path, flags, kwargs.get("dir_fd"), descriptor))
        return descriptor

    identity_calls = []
    monkeypatch.setattr(controller.os, "open", tracking_open)
    monkeypatch.setattr(
        controller.security,
        "descriptor_filesystem_identity",
        lambda descriptor: identity_calls.append(descriptor) or ("00000000:00000000:00000001", 1, 2),
    )
    try:
        assert controller._snapshot_reference_filesystem_identity(live_fd, snapshot_name) == "00000000:00000000:00000001"
        assert [entry[0] for entry in opened] == [".zfs", "snapshot", snapshot_name]
        flags_by_component = {path: flags for path, flags, _dir_fd, _descriptor in opened}
        for component in (".zfs", "snapshot"):
            flags = flags_by_component[component]
            assert flags & os.O_PATH
            assert flags & os.O_DIRECTORY
            assert flags & os.O_NOFOLLOW
            assert flags & os.O_CLOEXEC
        final_flags = flags_by_component[snapshot_name]
        assert final_flags & os.O_PATH
        assert final_flags & os.O_NOFOLLOW
        assert final_flags & os.O_CLOEXEC
        assert not final_flags & os.O_DIRECTORY
        assert identity_calls == [opened[-1][3]]
        assert opened[0][2] == live_fd
        assert opened[1][2] == opened[0][3]
        assert opened[2][2] == opened[1][3]

        opened.clear()
        identity_calls.clear()
        with pytest.raises(controller.BackupError) as non_directory:
            controller._snapshot_reference_filesystem_identity(live_fd, "plain-file")
        assert non_directory.value.code == "invalid_approval"
        assert "Staging snapshot reference path is unavailable" in str(non_directory.value)
        assert identity_calls == []

        opened.clear()
        identity_calls.clear()
        with pytest.raises(controller.BackupError) as symlink_error:
            controller._snapshot_reference_filesystem_identity(live_fd, "snapshot-link")
        assert symlink_error.value.code == "invalid_approval"
        assert "Staging snapshot reference path is unavailable" in str(symlink_error.value)
        assert identity_calls == []
    finally:
        os.close(live_fd)


@pytest.mark.parametrize(
    ("tamper", "expected_code"),
    [
        ("reference_mismatch", "invalid_approval"),
        ("guid_rebound_after_reference", "invalid_approval"),
        ("nested_view_mount", "invalid_approval"),
        ("writable_ancestor", "invalid_approval"),
        ("same_dataset", "invalid_approval"),
        ("same_guid", "invalid_approval"),
        ("extra_staged_entry", "invalid_selection"),
    ],
)
def test_approval_publication_rejects_unbound_or_unsafe_staging(tmp_path, controller, monkeypatch, tamper, expected_code):
    env = build_environment(tmp_path)
    base = tmp_path / "publish_case"
    base.mkdir(mode=0o755)
    base.chmod(0o755)
    published_view = base / "published_complete"
    shutil.copytree(env.mount, published_view)
    staging_live = base / "staging_live"
    staging_live.mkdir(mode=0o755)
    if tamper == "extra_staged_entry":
        (published_view / "unapproved.txt").write_text(UNSELECTED_SENTINEL)
    env.policy["source"]["staging_views"]["complete"] = str(published_view)
    write_text(
        Path(env.policy["selection_file"]),
        json.dumps({"version": 1, "scope": "complete", "entries": list(env.selection_entries)}),
        0o640,
    )
    mount_id = real_mount_id(published_view)
    live_mount_id = real_mount_id(staging_live)
    mountinfo = base / "mountinfo"
    lines = [
        f"{mount_id} 1 0:50 / {published_view} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime",
        f"{live_mount_id} 1 0:51 / {staging_live} rw,relatime shared:2 - zfs {env.staging_dataset} rw,noatime",
    ]
    if tamper == "nested_view_mount":
        lines.append(f"{mount_id + 1} {mount_id} 0:52 / {published_view / 'approved_dir'} ro,relatime - tmpfs tmpfs ro")
    if tamper == "writable_ancestor":
        writable = tmp_path / "writable_parent"
        writable.mkdir(mode=0o777)
        writable.chmod(0o777)
        published_view = writable / "published_complete"
        shutil.copytree(env.mount, published_view)
        env.policy["source"]["staging_views"]["complete"] = str(published_view)
        mount_id = real_mount_id(published_view)
        lines[0] = (
            f"{mount_id} 1 0:50 / {published_view} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime"
        )
    mountinfo.write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(controller, "MOUNTINFO_PATH", mountinfo)
    descriptor = os.open(published_view, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        expected_filesystem_id, _st_dev, _st_ino = _SECURITY.descriptor_filesystem_identity(descriptor)
    finally:
        os.close(descriptor)
    reference_id = "00000000:00000000:00000000" if tamper == "reference_mismatch" else expected_filesystem_id
    monkeypatch.setattr(controller, "_snapshot_reference_filesystem_identity", lambda live_fd, snapshot_name: reference_id)
    staging_guids = iter(
        (env.staging_snapshot_guid, env.snapshot_guid if tamper == "guid_rebound_after_reference" else env.staging_snapshot_guid)
    )
    monkeypatch.setattr(
        controller,
        "_publication_snapshot_guid",
        lambda policy, dataset, name: next(staging_guids) if dataset == env.staging_dataset else env.snapshot_guid,
    )
    env.policy["_trusted_owner"] = os.getuid()
    staging_dataset = env.policy["source"]["dataset"] if tamper == "same_dataset" else env.staging_dataset
    staging_guid = env.snapshot_guid if tamper == "same_guid" else env.staging_snapshot_guid
    real_geteuid = os.geteuid
    monkeypatch.setattr(controller.os, "geteuid", lambda: 0)
    try:
        with pytest.raises(controller.BackupError) as error:
            controller.publish_approval(
                env.policy,
                scope="complete",
                original_snapshot_name=env.snapshot_name,
                original_snapshot_guid=env.snapshot_guid,
                staging_dataset=staging_dataset,
                staging_snapshot_name=env.staging_snapshot_name,
                staging_snapshot_guid=staging_guid,
                staging_live_mountpoint=str(staging_live),
            )
    finally:
        monkeypatch.setattr(controller.os, "geteuid", real_geteuid)
    assert error.value.code == expected_code


def test_selection_trie_marker_collision_and_digest_before_traversal_are_rejected(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path, selection_entries=("prefix/__selected__/selected.txt",))
    prefix = env.mount / "prefix"
    selected_dir = prefix / "__selected__"
    selected_dir.mkdir(parents=True)
    write_text(selected_dir / "selected.txt", "selected", 0o600)
    write_text(prefix / "excluded_sibling.txt", UNSELECTED_SENTINEL, 0o600)
    write_text(
        env.selection_file,
        json.dumps({"version": 1, "scope": "complete", "entries": ["prefix/__selected__/selected.txt"]}),
        0o640,
    )
    write_approval(env, "complete", entries=("prefix/__selected__/selected.txt",))
    install_identity_execute(controller, monkeypatch, env)
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "invalid_selection"

    digest_env = build_environment(tmp_path / "digest")
    install_identity_execute(controller, monkeypatch, digest_env)
    write_approval(digest_env, "complete", entries=digest_env.selection_entries, selection_sha256="0" * 64)
    called = {"walk": False}

    def should_not_walk(*args, **kwargs):
        called["walk"] = True
        raise AssertionError("selection traversal must not run before digest validation")

    monkeypatch.setattr(controller, "_resolve_selection_entries_fd", should_not_walk)
    with pytest.raises(controller.BackupError) as digest_error:
        controller.verify_source_identity(digest_env.policy)
    assert digest_error.value.code == "approval_binding_mismatch"
    assert called["walk"] is False


@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("missing_approval", "invalid_approval"),
        ("wrong_original_guid", "source_identity_mismatch"),
        ("wrong_staging_guid", "source_identity_mismatch"),
        ("wrong_selection_digest", "approval_binding_mismatch"),
        ("expired", "approval_stale"),
        ("future_issued", "approval_stale"),
        ("wrong_generation", "approval_stale"),
        ("wrong_view_path", "approval_binding_mismatch"),
        ("wrong_scope_file", "approval_scope_mismatch"),
        ("bad_filesystem_identity", "approval_binding_mismatch"),
        ("descriptor_mount_mismatch", "approval_binding_mismatch"),
    ],
)
def test_backup_rejects_unapproved_or_changed_source_before_repository_contact(tmp_path, controller, monkeypatch, scenario, expected_code):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    now = int(time.time())
    if scenario == "missing_approval":
        (Path(env.policy["approval_dir"]) / "complete.json").unlink()
    elif scenario == "wrong_original_guid":
        write_approval(env, "complete", entries=env.selection_entries, original_snapshot_guid="9999999999999999")
    elif scenario == "wrong_staging_guid":
        write_approval(env, "complete", entries=env.selection_entries, staging_snapshot_guid="9999999999999999")
    elif scenario == "wrong_selection_digest":
        write_approval(env, "complete", entries=env.selection_entries, selection_sha256="0" * 64)
    elif scenario == "expired":
        write_approval(
            env,
            "complete",
            entries=env.selection_entries,
            issued_at=now - 1000,
            expires_at=now - 1,
        )
    elif scenario == "future_issued":
        write_approval(
            env,
            "complete",
            entries=env.selection_entries,
            issued_at=now + 3600,
            expires_at=now + 7200,
        )
    elif scenario == "wrong_generation":
        write_approval(env, "complete", entries=env.selection_entries, policy_generation="e" * 64)
    elif scenario == "wrong_view_path":
        write_approval(env, "complete", entries=env.selection_entries, staging_view_path="/srv/other")
    elif scenario == "wrong_scope_file":
        approval = write_approval(env, "complete", entries=env.selection_entries)
        approval["scope"] = "pilot"
        write_json(Path(env.policy["approval_dir"]) / "complete.json", approval, 0o640)
    elif scenario == "bad_filesystem_identity":
        write_approval(env, "complete", entries=env.selection_entries, staging_filesystem_id="00000000:00000000:00000000")
    elif scenario == "descriptor_mount_mismatch":
        original_fd_mount_id = controller._fd_mount_id
        monkeypatch.setattr(controller, "_fd_mount_id", lambda fd: original_fd_mount_id(fd) + 1)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == expected_code
    assert fake.calls == []
    assert fake.operation_calls("backup") == []
    assert fake.operation_calls("tag") == []
    assert list(controller._receipts_dir(env.policy).glob("*.json")) == []


@pytest.mark.parametrize(
    "tamper",
    [
        "extra_top_level_file",
        "extra_file_in_prefix_dir",
        "symlink_extra",
        "missing_selected",
        "wrong_mount_source",
        "original_mount_visible",
        "nested_mount",
    ],
)
def test_source_rejects_selection_expansion_and_unapproved_mount_topology(tmp_path, controller, monkeypatch, tamper):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    if tamper == "extra_top_level_file":
        (env.mount / "unselected_private.txt").write_text(UNSELECTED_SENTINEL)
    elif tamper == "extra_file_in_prefix_dir":
        nested_env = build_environment(
            tmp_path / "nested",
            selection_entries=("prefix/selected.txt",),
        )
        env = nested_env
        install_identity_execute(controller, monkeypatch, env)
        write_text(env.selection_file, json.dumps({"version": 1, "entries": ["prefix/selected.txt"]}), 0o640)
        write_approval(env, "complete", entries=("prefix/selected.txt",))
        write_text(env.mount / "prefix" / "selected.txt", "selected", 0o600)
        write_text(env.mount / "prefix" / "other.txt", "other", 0o600)
    elif tamper == "symlink_extra":
        (env.mount / "extra_symlink").symlink_to("standalone.txt")
    elif tamper == "missing_selected":
        (env.mount / "standalone.txt").unlink()
    elif tamper == "wrong_mount_source":
        env.mountinfo.write_text(
            f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET}@{env.snapshot_name} ro,noatime\n"
        )
    elif tamper == "original_mount_visible":
        env.mountinfo.write_text(
            f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs "
            f"{env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
            f"{env.mount_id + 1} 1 0:51 / /mnt/original-source ro,relatime - zfs "
            f"{DATASET}@{env.snapshot_name} ro,noatime\n"
        )
    elif tamper == "nested_mount":
        env.mountinfo.write_text(
            f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs "
            f"{env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
            f"{env.mount_id + 1} {env.mount_id} 0:51 / {env.mount / 'approved_dir'} ro,relatime - zfs "
            f"{DATASET}/child ro,noatime\n"
        )
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError):
        controller.backup(env.policy, "complete")
    assert fake.calls == []
    assert fake.operation_calls("backup") == []
    assert list(controller._receipts_dir(env.policy).glob("*.json")) == []


def test_worker_entry_points_fail_closed_on_missing_confinement_and_generation(tmp_path, controller, monkeypatch, caplog):
    env = build_environment(tmp_path)
    managed_policy = install_managed_runtime(controller, monkeypatch, env)
    monkeypatch.delenv(controller.POLICY_GENERATION_ENV, raising=False)
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "check"]) == 1
    assert "missing_policy_generation" in caplog.text
    monkeypatch.setenv(controller.POLICY_GENERATION_ENV, "e" * 64)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "check"]) == 1
    assert "policy_generation_mismatch" in caplog.text
    monkeypatch.setenv(controller.POLICY_GENERATION_ENV, GENERATION)
    monkeypatch.setattr(controller, "SELINUX_ENFORCE_PATH", tmp_path / "missing-enforce")
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "check"]) == 1
    assert "worker_confinement_failed" in caplog.text
    enforce = tmp_path / "enforce-zero"
    enforce.write_text("0")
    monkeypatch.setattr(controller, "SELINUX_ENFORCE_PATH", enforce)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "check"]) == 1
    assert "worker_confinement_failed" in caplog.text
    context = tmp_path / "wrong-domain"
    context.write_text("system_u:system_r:unconfined_service_t:s0")
    monkeypatch.setattr(controller, "SELF_SELINUX_CONTEXT_PATH", context)
    enforce.write_text("1")
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed_policy), "check"]) == 1
    assert "worker_confinement_failed" in caplog.text


def test_direct_entry_requires_fixed_root_owned_managed_config_and_launch(tmp_path, controller, monkeypatch, caplog):
    env = build_environment(tmp_path)
    managed = install_managed_runtime(controller, monkeypatch, env)

    # Direct caller-supplied config path is rejected even with valid generation env.
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(env.policy_file), "check"]) == 1
    assert "untrusted_config_path" in caplog.text

    # Legacy layout at the fixed managed path is rejected.
    legacy = tmp_path / "legacy_current"
    legacy.mkdir()
    write_json(legacy / "policy.json", env.policy)
    monkeypatch.setattr(controller, "MANAGED_CONFIG_PATH", legacy / "policy.json")
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(legacy / "policy.json"), "check"]) == 1
    assert "untrusted_config_layout" in caplog.text

    # Wrong configured root ownership is rejected.
    monkeypatch.setattr(controller, "MANAGED_CONFIG_PATH", managed)
    monkeypatch.setattr(controller, "MANAGED_ROOT_UID", os.getuid() + 1)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed), "check"]) == 1
    assert "untrusted_config_layout" in caplog.text
    monkeypatch.setattr(controller, "MANAGED_ROOT_UID", os.getuid())

    # Wrong effective worker UID is rejected.
    policy_data = json.loads(Path(env.policy_file).read_text())
    policy_data["worker_uid"] = os.getuid() + 1
    policy_data["probe_uid"] = os.getuid() + 2
    write_json(env.policy_file, policy_data)
    managed = install_managed_runtime(controller, monkeypatch, env)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed), "check"]) == 1
    assert "worker_identity_mismatch" in caplog.text

    # An unrelated systemd unit cannot claim admission with the right UID and generation.
    policy_data["worker_uid"] = os.getuid()
    env.policy["worker_uid"] = os.getuid()
    write_json(env.policy_file, env.policy)
    managed = install_managed_runtime(controller, monkeypatch, env)
    controller.SELF_CGROUP_PATH.write_text("0::/system.slice/unrelated.service\n")
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed), "check"]) == 1
    assert "managed_launch_required" in caplog.text


def test_publish_approval_entry_point_requires_explicit_root(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    with pytest.raises(controller.BackupError) as error:
        controller.publish_approval(
            env.policy,
            scope="complete",
            original_snapshot_name=env.snapshot_name,
            original_snapshot_guid=env.snapshot_guid,
            staging_dataset=env.staging_dataset,
            staging_snapshot_name=env.staging_snapshot_name,
            staging_snapshot_guid=env.staging_snapshot_guid,
            staging_live_mountpoint=str(tmp_path),
        )
    assert error.value.code == "permission_denied"


def test_probe_client_rejects_unauthorised_peer_and_malformed_or_bound_replies(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    socket_path = Path(env.policy["probe_socket"])
    socket_path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)

    def serve_once(response_builder=None, mode=0o660):
        if socket_path.exists():
            socket_path.unlink()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(socket_path))
        os.chmod(socket_path, mode)
        server.listen(1)
        import threading

        def worker():
            conn, _ = server.accept()
            try:
                chunks = b""
                while b"\n" not in chunks:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    chunks += chunk
                if not chunks:
                    return
                request = security_strict_validate_request(chunks)
                payload = response_builder(request) if response_builder is not None else b""
                if payload:
                    conn.sendall(payload)
            finally:
                conn.close()
                server.close()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        return thread

    def security_strict_validate_request(raw: bytes):
        return json.loads(raw[:-1].decode())

    # success positive control
    def valid_reply(request):
        reply = _probe_reply_pool(env.policy, env, request["scope"], request["target"])
        reply["nonce"] = request["nonce"]
        reply["target"] = dict(request["target"])
        return json.dumps(reply, separators=(",", ":")).encode() + b"\n"

    thread = serve_once(valid_reply)
    result = controller.query_metadata_probe(
        env.policy,
        "pool_status",
        {"pool": POOL_NAME},
        scope="complete",
        timeout=2,
    )
    thread.join(timeout=2)
    assert result["pool"] == POOL_NAME
    assert result["capacity_percent"] == 12

    # Wrong listener UID peer
    wrong_uid_policy = copy.deepcopy(env.policy)
    wrong_uid_policy["probe_listener_uid"] = os.getuid() + 1
    thread = serve_once(valid_reply)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(wrong_uid_policy, "pool_status", {"pool": POOL_NAME}, scope="complete", timeout=2)
    thread.join(timeout=2)
    assert error.value.code == "metadata_probe_identity_mismatch"

    # Wrong listener SELinux domain
    monkeypatch.setattr(
        controller,
        "_peer_selinux_context",
        lambda connection: "system_u:system_r:unconfined_service_t:s0",
    )
    thread = serve_once(valid_reply)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(env.policy, "pool_status", {"pool": POOL_NAME}, scope="complete", timeout=2)
    thread.join(timeout=2)
    assert error.value.code == "metadata_probe_identity_mismatch"
    monkeypatch.setattr(
        controller,
        "_peer_selinux_context",
        lambda connection: "system_u:system_r:offsite_backup_listener_test_t:s0",
    )

    # Malformed/unknown/duplicate/misbound/oversized frames
    bad_frames = [
        b"not-json\n",
        b'{"schema_version":1,"extra":true}\n',
        b"",
    ]

    def malformed(request):
        return bad_frames[0]

    thread = serve_once(malformed)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(env.policy, "pool_status", {"pool": POOL_NAME}, scope="complete", timeout=2)
    thread.join(timeout=2)
    assert error.value.code == "metadata_probe_protocol_error"

    def wrong_nonce(request):
        reply = json.loads(valid_reply(request))
        reply["nonce"] = "0" * 64
        return json.dumps(reply, separators=(",", ":")).encode() + b"\n"

    thread = serve_once(wrong_nonce)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(env.policy, "pool_status", {"pool": POOL_NAME}, scope="complete", timeout=2)
    thread.join(timeout=2)
    assert error.value.code == "metadata_probe_protocol_error"

    def oversized_reply(request):
        return b"x" * 5000

    thread = serve_once(oversized_reply)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(env.policy, "pool_status", {"pool": POOL_NAME}, scope="complete", timeout=2)
    thread.join(timeout=2)
    assert error.value.code == "metadata_probe_protocol_error"

    # Protected listener metadata checks happen before connect
    socket_path.chmod(0o666)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(env.policy, "pool_status", {"pool": POOL_NAME}, scope="complete", timeout=2)
    assert error.value.code == "metadata_probe_identity_mismatch"
    socket_path.chmod(0o660)

    # Late reply deadline
    import threading

    def late_server():
        if socket_path.exists():
            socket_path.unlink()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(socket_path))
        os.chmod(socket_path, 0o660)
        server.listen(1)
        conn, _ = server.accept()
        try:
            conn.recv(4096)
            time.sleep(1.5)
            conn.sendall(b"{}\n")
        except OSError:
            pass
        finally:
            conn.close()
            server.close()

    late_thread = threading.Thread(target=late_server, daemon=True)
    late_thread.start()
    time.sleep(0.05)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(
            env.policy,
            "pool_status",
            {"pool": POOL_NAME},
            scope="complete",
            timeout=0.3,
        )
    assert error.value.code == "metadata_probe_timeout"
    late_thread.join(timeout=3)


def test_confined_probe_script_validates_frames_auth_and_fixed_getters(tmp_path, controller, monkeypatch):
    probe = load_probe_module()
    env = build_environment(tmp_path)
    config_path = write_generation_bundle(env.config_dir, env.policy, GENERATION).parent / "probe.json"
    enforce = tmp_path / "enforce"
    enforce.write_text("1")
    self_context = tmp_path / "probe-context"
    self_context.write_text("system_u:system_r:offsite_backup_probe_t:s0")
    monkeypatch.setattr(probe, "SELINUX_ENFORCE_PATH", enforce)
    monkeypatch.setattr(probe, "SELF_SELINUX_CONTEXT_PATH", self_context)
    monkeypatch.setattr(
        probe,
        "_peer_selinux_context",
        lambda connection: "system_u:system_r:offsite_backup_worker_t:s0",
    )
    for binary in (env.policy["zpool_path"], env.policy["zfs_path"]):
        write_text(Path(binary), "#!/bin/sh\n", 0o755)
    calls = []

    def fake_run_fixed(argv, *, deadline):
        calls.append(argv)
        if argv[0] == env.policy["zpool_path"]:
            return f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t12%\t1000000000000\n".encode()
        if argv[-1].endswith("@" + env.staging_snapshot_name):
            return f"type\tsnapshot\nguid\t{env.staging_snapshot_guid}\ncreation\t{env.staging_snapshot_creation}\n".encode()
        return f"type\tsnapshot\nguid\t{env.snapshot_guid}\ncreation\t{env.snapshot_creation}\n".encode()

    monkeypatch.setattr(probe, "_run_fixed", fake_run_fixed)
    lock_descriptor = os.open(env.lock_file, os.O_RDWR)
    try:
        fcntl.flock(lock_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        policy, generation = probe._load_current_policy(config_path)
        assert generation == GENERATION
    finally:
        fcntl.flock(lock_descriptor, fcntl.LOCK_UN)
        os.close(lock_descriptor)
    probe.verify_probe_confinement(policy)
    left, right = socket.socketpair()
    try:
        probe.verify_peer(left, policy)
        wrong_uid_policy = copy.deepcopy(policy)
        wrong_uid_policy["worker_uid"] = os.getuid() + 1
        with pytest.raises(probe.ProbeError):
            probe.verify_peer(left, wrong_uid_policy)
    finally:
        left.close()
        right.close()
    monkeypatch.setattr(
        probe,
        "_peer_selinux_context",
        lambda connection: "system_u:system_r:unconfined_service_t:s0",
    )
    left, right = socket.socketpair()
    try:
        with pytest.raises(probe.ProbeError):
            probe.verify_peer(left, policy)
    finally:
        left.close()
        right.close()
    monkeypatch.setattr(
        probe,
        "_peer_selinux_context",
        lambda connection: "system_u:system_r:offsite_backup_worker_t:s0",
    )

    deadline = time.monotonic() + 5
    request = {
        "schema_version": 1,
        "nonce": "a" * 64,
        "operation": "pool_status",
        "policy_generation": GENERATION,
        "scope": "complete",
        "target": {"pool": POOL_NAME},
    }
    reply = probe.handle_request(
        None,
        policy,
        request_bytes=json.dumps(request, separators=(",", ":")).encode(),
        deadline=deadline,
    )
    assert reply["pool"] == POOL_NAME
    assert reply["nonce"] == "a" * 64
    assert calls[-1] == [
        env.policy["zpool_path"],
        "list",
        "-H",
        "-p",
        "-o",
        "name,guid,health,cap,free",
        POOL_NAME,
    ]
    snapshot_request = dict(
        request,
        operation="snapshot_identity",
        target={"dataset": env.staging_dataset, "snapshot": env.staging_snapshot_name, "kind": "staging"},
    )
    snapshot_reply = probe.handle_request(
        None,
        policy,
        request_bytes=json.dumps(snapshot_request, separators=(",", ":")).encode(),
        deadline=deadline,
    )
    assert snapshot_reply["snapshot_guid"] == env.staging_snapshot_guid
    assert calls[-1] == [
        env.policy["zfs_path"],
        "get",
        "-H",
        "-p",
        "-o",
        "property,value",
        "type,guid,creation",
        f"{env.staging_dataset}@{env.staging_snapshot_name}",
    ]

    invalid_requests = [
        {"extra": 1},
        dict(request, policy_generation="e" * 64),
        dict(request, target={"pool": "otherpool"}),
        dict(request, nonce="short"),
        dict(snapshot_request, target={"dataset": DATASET, "snapshot": "unapproved", "kind": "staging"}),
        dict(request, scope="other"),
    ]
    before_calls = len(calls)
    for invalid in invalid_requests:
        with pytest.raises(probe.ProbeError):
            probe.handle_request(
                None,
                policy,
                request_bytes=json.dumps(invalid, separators=(",", ":")).encode(),
                deadline=deadline,
            )
    assert len(calls) == before_calls

    # Strict frame reader rejects incomplete, oversized and extra frames.
    def frame_error(payload: bytes):
        a, b = socket.socketpair()
        try:
            b.sendall(payload)
            b.shutdown(socket.SHUT_WR)
            with pytest.raises(probe.ProbeError):
                probe._read_frame(a, deadline=time.monotonic() + 2)
        finally:
            a.close()
            b.close()

    frame_error(b"{}")
    frame_error(b"x" * 3000 + b"\n")
    frame_error(b"{}\n{}\n")
    frame_error(b"{}\nextra\n")
    a, b = socket.socketpair()
    try:
        valid = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        b.sendall(valid)
        b.shutdown(socket.SHUT_WR)
        assert probe._read_frame(a, deadline=time.monotonic() + 2) == valid[:-1]
    finally:
        a.close()
        b.close()

    # Probe refuses missing/wrong SELinux confinement.
    enforce.write_text("0")
    with pytest.raises(probe.ProbeError):
        probe.verify_probe_confinement(policy)
    enforce.write_text("1")
    self_context.write_text("system_u:system_r:unconfined_service_t:s0")
    with pytest.raises(probe.ProbeError):
        probe.verify_probe_confinement(policy)


def test_probe_templates_and_unit_confine_probe_and_remove_worker_zfs_device(tmp_path):
    defaults = yaml.safe_load(DEFAULTS.read_text())
    context = dict(defaults)
    context["offsite_backup_probe_socket"] = "/run/offsite-backup-probe/probe.sock"
    context["offsite_backup_script_path"] = "/usr/local/sbin/offsite-backup-probe"
    context["offsite_backup_config_dir"] = "/etc/offsite-backup"
    context["offsite_backup_selinux_probe_domain"] = "offsite_backup_probe_t"
    context["ansible_managed"] = "Ansible managed"
    socket_unit = render_template(ROLE / "templates/offsite-backup-probe.socket.j2", **context)
    assert "ListenStream=/run/offsite-backup-probe/probe.sock" in socket_unit
    assert "SocketMode=0660" in socket_unit
    assert "SocketUser=root" in socket_unit
    assert "SocketGroup=offsite-backup" in socket_unit
    assert "Accept=yes" in socket_unit
    assert "MaxConnections=32" in socket_unit
    assert "MaxConnectionsPerSource=8" in socket_unit
    assert "Backlog=32" in socket_unit
    assert "TriggerLimitIntervalSec=30s" in socket_unit
    assert "TriggerLimitBurst=128" in socket_unit
    probe_template_source = (ROLE / "templates/offsite-backup-probe@.service.j2").read_text()
    assert "ReadOnlyPaths={{ offsite_backup_config_dir }}" in probe_template_source
    service_unit = render_template(ROLE / "templates/offsite-backup-probe@.service.j2", **context)
    assert "ReadOnlyPaths=/etc/offsite-backup" in service_unit
    assert "User=offsite-backup-probe" in service_unit
    assert "Group=offsite-backup-probe" in service_unit
    assert "NoNewPrivileges=yes" in service_unit
    assert "CapabilityBoundingSet=" in service_unit
    assert "DevicePolicy=closed" in service_unit
    assert "DeviceAllow=/dev/zfs rw" in service_unit
    assert "DeviceAllow=/dev/zfs r\n" not in service_unit
    assert "SELinuxContext=system_u:system_r:offsite_backup_probe_t:s0" in service_unit
    assert "RestrictAddressFamilies=AF_UNIX" in service_unit
    assert "StandardInput=socket" in service_unit
    assert "TimeoutStartSec=30s" in service_unit
    assert "CollectMode=inactive-or-failed" in service_unit
    assert "ProtectProc=invisible" in service_unit
    assert "ProcSubset=pid" in service_unit
    assert (
        f"ExecStart=/etc/offsite-backup/generations/{context['offsite_backup_policy_generation']}/bin/offsite-backup-probe --config /etc/offsite-backup/current/probe.json --socket-peer"
        in service_unit
    )
    for path in (
        ROLE / "templates/offsite-backup.service.j2",
        ROLE / "tasks/action.yml",
    ):
        assert "DeviceAllow=/dev/zfs" not in path.read_text()
    cil = (ROLE / "files/offsite_backup.cil").read_text()
    assert "(type offsite_backup_worker_t)" in cil
    assert "(type offsite_backup_probe_t)" in cil
    assert "(type offsite_backup_staging_t)" in cil
    assert "(type offsite_backup_probe_config_t)" in cil
    assert "offsite_backup_zfs_device_t" not in cil
    assert "(allow offsite_backup_probe_t device_t (chr_file" in cil
    assert "(allow offsite_backup_worker_t device_t" not in cil
    assert "(typeattributeset chr_file" not in cil
    assert "(allow offsite_backup_worker_t self (process (fork" in cil
    assert "(neverallow offsite_backup_probe_t shadow_t" in cil
    assert "(neverallow offsite_backup_probe_t offsite_backup_config_t (file (read open)))" in cil
    setup_source = SETUP_TASKS.read_text()
    assert "offsite-backup-probe.conf" in setup_source
    assert "d {{ offsite_backup_probe_socket_dir }} 0750 root {{ offsite_backup_group }} -" in setup_source
    assert "setype: offsite_backup_staging_t" not in setup_source
    assert "setype: offsite_backup_zfs_device_t" not in setup_source
    assert "- name: Restore staged view SELinux labels" not in setup_source
    security_source = (ROLE / "files/offsite_backup_security.py").read_text()
    for ioctl_number in ("0x5A04", "0x5A05", "0x5A12", "0x5A27", "0x5A33"):
        assert ioctl_number in security_source
    for forbidden in ("0x5A47", "0x5A18", "0x5A1C", "0x5A23", "0x5A42", "0x5A16", "0x5A26"):
        assert forbidden not in security_source
    probe_source = (ROLE / "files/offsite-backup-probe.py").read_text()
    assert "SO_PEERSEC" in probe_source
    assert "PEER_PROC_ROOT" not in probe_source
    assert "def verify_peer(connection" in probe_source
    assert defaults["offsite_backup_selinux_listener_domain"] == "{{ offsite_backup_selinux_probe_domain }}"
    validate_source = VALIDATE_TASKS.read_text()
    assert "offsite_backup_selinux_listener_domain != offsite_backup_selinux_worker_domain" in validate_source
    assert "offsite_backup_selinux_listener_domain not in [" not in validate_source


def test_config_generation_publication_is_atomic_and_admission_refuses_mixed_state(tmp_path, controller, monkeypatch):
    helper = load_apply_helper()
    security = load_security()
    workspace = _helper_workspace(tmp_path)
    first_plan = _helper_plan(workspace)
    code, stdout, stderr = _run_helper_in_process(helper, first_plan)
    assert code == 0, stderr
    first_id = json.loads(stdout)["generation"]
    assert (workspace.config / "current").is_symlink()
    assert os.readlink(workspace.config / "current") == f"generations/{first_id}"

    second_plan = _helper_plan(workspace)
    second_plan["generation_files"].append(
        {
            "path": "extra.txt",
            "content": "SECOND_GENERATION\n",
            "uid": os.getuid(),
            "gid": os.getgid(),
            "mode": "0640",
        }
    )
    real_replace = helper.os.replace

    def failing_replace(src, dst, *args, **kwargs):
        if str(dst).endswith("/current"):
            raise OSError("simulated interruption before pointer switch")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(helper.os, "replace", failing_replace)
    code, stdout, stderr = _run_helper_in_process(helper, second_plan)
    assert code == 1
    assert stdout == ""
    assert "could not be published" in stderr.lower()
    assert os.readlink(workspace.config / "current") == f"generations/{first_id}"
    assert (workspace.config / "current" / "repository").read_text() == "rclone:gdrive-offsite:offsite/repo\n"
    assert (workspace.config / ".publication-incomplete").exists()
    with pytest.raises(security.ContractError) as error:
        security.load_generation_bundle(workspace.config / "current" / "policy.json", require_layout=True)
    assert "incomplete" in str(error.value).lower()
    monkeypatch.setattr(helper.os, "replace", real_replace)
    code, stdout, stderr = _run_helper_in_process(helper, second_plan)
    assert code == 0, stderr
    second_id = json.loads(stdout)["generation"]
    assert second_id != first_id
    assert json.loads(stdout)["changed"] is True
    assert os.readlink(workspace.config / "current") == f"generations/{second_id}"
    assert (workspace.config / "current" / "repository").read_text() == "rclone:gdrive-offsite:offsite/repo\n"
    assert (workspace.config / ".publication-incomplete").exists()
    assert (workspace.config / "generations" / second_id / "extra.txt").read_text() == "SECOND_GENERATION\n"

    with pytest.raises(helper.ApplyError, match="did not load"):
        _finish_fixture_publication(helper, workspace, second_id, monkeypatch, loaded_generation=first_id)
    assert (workspace.config / ".publication-incomplete").exists()
    with pytest.raises(security.ContractError, match="incomplete"):
        security.load_generation_bundle(
            workspace.config / "current" / "probe.json", manifest_name="probe-manifest.json", required_files={"probe.json"}
        )
    _finish_fixture_publication(helper, workspace, second_id, monkeypatch)
    config_policy = workspace.config / "current" / "policy.json"
    config_policy.write_text(config_policy.read_text() + " ")
    with pytest.raises(security.ContractError):
        security.load_generation_bundle(config_policy, require_layout=True)

    # Unit reload admission requires exact unit/policy generation agreement.
    policy = {"policy_generation": first_id}
    monkeypatch.setenv("OFFSITE_BACKUP_POLICY_GENERATION", second_id)
    with pytest.raises(controller.BackupError) as error:
        controller.verify_policy_generation_admission(policy)
    assert error.value.code == "policy_generation_mismatch"
    monkeypatch.delenv("OFFSITE_BACKUP_POLICY_GENERATION", raising=False)
    with pytest.raises(controller.BackupError) as error:
        controller.verify_policy_generation_admission(policy)
    assert error.value.code == "missing_policy_generation"
    monkeypatch.setenv("OFFSITE_BACKUP_POLICY_GENERATION", first_id)
    controller.verify_policy_generation_admission(policy)


def test_config_generation_transaction_rejects_concurrent_start_and_recovers_marker(tmp_path, monkeypatch):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    plan = _helper_plan(workspace)
    lock_descriptor = os.open(workspace.lock_file, os.O_RDWR)
    try:
        fcntl.flock(lock_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, stdout, stderr = _run_helper_in_process(helper, plan)
        assert code == 1
        assert "active off-site backup" in stderr.lower()
        assert not (workspace.config / "current").exists()
        assert not (workspace.config / "generations").exists()
    finally:
        fcntl.flock(lock_descriptor, fcntl.LOCK_UN)
        os.close(lock_descriptor)
    marker = workspace.config / ".publication-incomplete"
    marker.write_text("0" * 64 + "\n")
    marker.chmod(0o600)
    code, stdout, stderr = _run_helper_in_process(helper, plan)
    assert code == 0, stderr
    assert marker.exists()
    _finish_fixture_publication(helper, workspace, json.loads(stdout)["generation"], monkeypatch)
    assert not marker.exists()
    assert (workspace.config / "current").is_symlink()


def test_final_pre_promotion_probe_loss_or_identity_change_blocks_promotion(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)
    calls = {"n": 0}
    original_verify = controller.verify_source_identity

    def fail_on_final_check(policy, **kwargs):
        if kwargs.get("validate_selection") is False and kwargs.get("stage") == "post":
            raise controller.BackupError("source_identity_mismatch", "Probe identity changed in final interval")
        calls["n"] += 1
        return original_verify(policy, **kwargs)

    monkeypatch.setattr(controller, "verify_source_identity", fail_on_final_check)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "source_identity_mismatch"
    assert fake.operation_calls("tag") == []
    assert calls["n"] >= 2
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert list(controller._receipts_dir(env.policy).glob("*.json")) == []


# ---------------------------------------------------------------------------
# Integration: real Restic 0.18 with local simulated rclone backend
# ---------------------------------------------------------------------------


def _integration_scripts(env, tmp_path):
    bin_dir = tmp_path / "synthetic_bin"
    bin_dir.mkdir(mode=0o755)
    remote_target = tmp_path / "simulated_remote_repo"
    remote_target.mkdir(mode=0o755)
    local_repo_file = tmp_path / "local_repo_file"
    write_text(local_repo_file, str(remote_target) + "\n", 0o600)
    rclone_conf = env.rclone_config_file
    rclone_script = bin_dir / "rclone"
    rclone_code = f"""#!{sys.executable}
import sys
from pathlib import Path

args = sys.argv[1:]
assert args[0] == "lsf", args
assert args[args.index("--max-depth") + 1] == "1", args
assert args[args.index("--config") + 1] == {str(rclone_conf)!r}, args
assert args[args.index("--timeout") + 1] == "60s", args
assert args[args.index("--contimeout") + 1] == "30s", args
assert args[-1] == "gdrive-offsite:offsite/repo", args
target = Path({str(remote_target)!r})
if not target.is_dir():
    print("target missing", file=sys.stderr)
    raise SystemExit(3)
for entry in sorted(target.iterdir()):
    print(entry.name)
"""
    write_text(rclone_script, rclone_code, 0o755)
    zpool_script = bin_dir / "zpool"
    zpool_code = f"""#!{sys.executable}
import sys
expected = ["list", "-H", "-p", "-o", "name,guid,health,cap,free", {POOL_NAME!r}]
if sys.argv[1:] != expected:
    print("unexpected zpool arguments", file=sys.stderr)
    raise SystemExit(1)
print("{POOL_NAME}\\t{POOL_GUID}\\tONLINE\\t12%\\t1000000000000")
"""
    write_text(zpool_script, zpool_code, 0o755)
    zfs_script = bin_dir / "zfs"
    zfs_code = f"""#!{sys.executable}
import sys
snapshot = {env.snapshot_name!r}
expected = [
    "get",
    "-H",
    "-p",
    "-o",
    "property,value",
    "type,guid,creation",
    {DATASET!r} + "@" + snapshot,
]
if sys.argv[1:] != expected:
    print("unexpected zfs arguments", file=sys.stderr)
    raise SystemExit(1)
print("type\\tsnapshot")
print("guid\\t" + {env.snapshot_guid!r})
print("creation\\t" + str({env.snapshot_creation!r}))
"""
    write_text(zfs_script, zfs_code, 0o755)
    shim = bin_dir / "restic-shim"
    shim_code = f"""#!{sys.executable}
import os
import sys
from pathlib import Path

REAL_RESTIC = {str(REAL_RESTIC)!r}
LOCAL_REPO_FILE = {str(local_repo_file)!r}
EXPECTED_ENDPOINT = {REPOSITORY_ENDPOINT!r}
RCLONE_SCRIPT = {str(rclone_script)!r}
RCLONE_CONF = {str(rclone_conf)!r}
CACHE_DIR = {str(env.cache_dir)!r}

args = list(sys.argv[1:])
if "--repository-file" not in args:
    print("missing --repository-file", file=sys.stderr)
    raise SystemExit(90)
repo_index = args.index("--repository-file") + 1
original_repo = Path(args[repo_index]).read_text().strip()
if original_repo != EXPECTED_ENDPOINT:
    print("unexpected repository endpoint", file=sys.stderr)
    raise SystemExit(91)
if os.environ.get("RCLONE_CONFIG") != RCLONE_CONF:
    print("missing RCLONE_CONFIG", file=sys.stderr)
    raise SystemExit(92)
if os.environ.get("RESTIC_CACHE_DIR") != CACHE_DIR:
    print("missing RESTIC_CACHE_DIR", file=sys.stderr)
    raise SystemExit(93)
if "--retry-lock" not in args or args[args.index("--retry-lock") + 1] != "5m":
    print("missing --retry-lock", file=sys.stderr)
    raise SystemExit(94)
if "-o" not in args or f"rclone.program={{RCLONE_SCRIPT}}" not in args:
    print("missing rclone.program", file=sys.stderr)
    raise SystemExit(95)
expected_rclone_args = (
    f"rclone.args=serve restic --stdio --config {{RCLONE_CONF}} "
    "--timeout 60s --contimeout 30s --retries 3 --low-level-retries 5"
)
if expected_rclone_args not in args:
    print("missing rclone.args", file=sys.stderr)
    raise SystemExit(96)
if "backup" in args:
    if "--one-file-system" not in args or "--files-from-verbatim" not in args:
        print("missing backup flags", file=sys.stderr)
        raise SystemExit(97)
args[repo_index] = LOCAL_REPO_FILE
os.execv(REAL_RESTIC, [REAL_RESTIC, *args])
"""
    write_text(shim, shim_code, 0o755)
    env.policy["rclone_path"] = str(rclone_script)
    env.policy["zpool_path"] = str(zpool_script)
    env.policy["zfs_path"] = str(zfs_script)
    env.policy["restic_path"] = str(shim)
    write_json(env.policy_file, env.policy)
    start_fake_probe_server(env)
    return SimpleNamespace(
        bin_dir=bin_dir,
        rclone_script=rclone_script,
        zpool_script=zpool_script,
        zfs_script=zfs_script,
        restic_shim=shim,
        remote_target=remote_target,
        local_repo_file=local_repo_file,
    )


def _restore_source_permissions(source):
    if source is None or not source.exists():
        return
    for path in [source, *source.rglob("*")]:
        if path.is_symlink():
            continue
        with contextlib.suppress(OSError):
            path.chmod(0o755 if path.is_dir() else 0o644)


def _isolated_ansible_environment(root):
    home = root / "ah"
    tmp_dir = root / "at"
    local_temp = root / "al"
    remote_temp = root / "ar"
    for directory in (home, tmp_dir, local_temp, remote_temp):
        directory.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.update(
        {
            "HOME": str(home),
            "TMPDIR": str(tmp_dir),
            "ANSIBLE_LOCAL_TEMP": str(local_temp),
            "ANSIBLE_REMOTE_TEMP": str(remote_temp),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return environment


def _normalized_output(result):
    return " ".join((result.stdout + "\n" + result.stderr).split())


def _run_local_tasks(tmp_path, tasks, variables):
    if not ANSIBLE_PLAYBOOK.is_file():
        pytest.skip("ansible-playbook is not available in the verification environment")
    playbook = tmp_path / "tasks.yml"
    playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "vars": variables, "tasks": tasks}]))
    return subprocess.run(
        [str(ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local", "-e", "ansible_become=false", str(playbook)],
        cwd=ROOT,
        env=_isolated_ansible_environment(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _stub_unit_manager(unit_paths, units, *args, version="257.6-1.el10"):
    assert args[:2] == ("--system", "--no-pager")
    if args[2:5] == ("--no-legend", "--plain", "list-units"):
        return "".join(f"{unit} loaded active running Synthetic probe\n" for unit in units if "@connection-" in unit)
    assert args[2] == "show"
    if args[3] != "--all":
        assert args[3:] == ("--property", "UnitPath", "--property", "Version")
        return f"UnitPath={' '.join(unit_paths)}\nVersion={version}\n"
    unit = args[-1]
    reply = {
        "Id": unit,
        "Names": unit,
        "LoadState": "not-found",
        "ActiveState": "inactive",
        "FragmentPath": "",
        "DropInPaths": "",
        "NeedDaemonReload": "no",
        **dict.fromkeys(
            [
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
                "TriggeredBy",
                "OnFailureOf",
                "OnSuccessOf",
                "ReloadPropagatedFrom",
                "StopPropagatedFrom",
                "After",
                "RequiresMountsFor",
                "WantsMountsFor",
            ],
            "",
        ),
        **dict.fromkeys(("FailureAction", "SuccessAction", "StartLimitAction", "JobTimeoutAction"), "none"),
        **units.get(unit, {}),
    }
    return "".join(f"{name}={reply[name]}\n" for name in args[5:-1:2] if name in reply and reply[name] is not None)


def _setup_unit_preflight_stub(tmp_path, task, unit_directory, loaded, additional_unit_paths=()):
    stub = tmp_path / "systemctl"
    unit_paths = [str(path) for path in (unit_directory, *additional_unit_paths)]
    write_text(
        stub,
        f"#!{sys.executable}\nimport sys\n{inspect.getsource(_stub_unit_manager)}\n"
        f"sys.stdout.write(_stub_unit_manager({unit_paths!r}, {loaded!r}, *sys.argv[1:]))\n",
        0o700,
    )
    helper = tmp_path / "preflight.py"
    write_text(
        helper,
        APPLY_HELPER.read_text()
        .replace('"/usr/bin/systemctl"', repr(str(stub)))
        .replace('Path("/etc/systemd/system")', f"Path({str(unit_directory)!r})"),
    )
    task["ansible.builtin.command"]["stdin"] = "{{ lookup('file', " + repr(str(helper)) + ", rstrip=False) }}"
    task["ansible.builtin.command"]["argv"][0] = sys.executable


@pytest.mark.integration
def test_setup_runs_worker_links_and_selinux_label_tasks_on_localhost(tmp_path):
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    root = tmp_path / "root"
    root.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    executable = tmp_path / "offsite-backup"
    executable.symlink_to(config / "controller")
    events = tmp_path / "label-events"
    command = tmp_path / "label-command"
    write_text(
        command,
        f"""#!{sys.executable}
import json
import sys

args = sys.argv[1:]
with open({str(events)!r}, "a") as log:
    log.write(json.dumps(args) + "\\n")
if args == ["fcontext", "-a", "-t", "offsite_backup_config_t", {str(config)!r}]:
    print("already defined", file=sys.stderr)
    sys.exit(1)
""",
        0o700,
    )
    create_links, add_labels, reconcile, stat_labels, apply_labels = (
        task_named(setup_tasks, name)
        for name in (
            "Create minimal worker root library compatibility links",
            "Declare SELinux labels for off-site backup managed paths",
            "Reconcile existing SELinux labels for off-site backup managed paths",
            "Inspect SELinux relabel targets for off-site backups",
            "Apply SELinux labels to off-site backup managed paths",
        )
    )
    add_labels["loop"] = [
        {"target": str(config), "setype": "offsite_backup_config_t"},
        {"target": str(executable), "setype": "offsite_backup_worker_exec_t"},
    ]
    for task in (add_labels, reconcile, apply_labels):
        task["ansible.builtin.command"]["argv"][0] = str(command)
    variables = {
        "ansible_facts": {"selinux": {"status": "enabled"}},
        "offsite_backup_config_dir": str(config),
        "offsite_backup_worker_root_dir": str(root),
        "offsite_backup_script_path": str(executable),
        **{
            f"offsite_backup_{name}": str(tmp_path / name)
            for name in ("approval_dir", "state_dir", "cache_dir", "metrics_dir", "lock_dir", "probe_socket_dir", "probe_script_path")
        },
    }
    result = _run_local_tasks(tmp_path, [create_links, add_labels, reconcile, stat_labels, apply_labels], variables)
    assert result.returncode == 0, result.stdout + result.stderr
    for name, source in {"bin": "usr/bin", "sbin": "usr/sbin", "lib": "usr/lib", "lib64": "usr/lib64"}.items():
        assert os.readlink(root / name) == source
    assert [json.loads(line) for line in events.read_text().splitlines()] == [
        ["fcontext", "-a", "-t", "offsite_backup_config_t", str(config)],
        ["fcontext", "-a", "-t", "offsite_backup_worker_exec_t", str(executable)],
        ["fcontext", "-m", "-t", "offsite_backup_config_t", str(config)],
        ["-RF", str(config)],
        ["-F", str(executable)],
    ]


@pytest.mark.parametrize(
    ("installation", "error"),
    [
        ("fresh", ""),
        ("package_a", ""),
        ("interrupted_package_a", ""),
        ("legacy_policy", "Pre-Package A off-site backup files prevent safe publication"),
        ("legacy_controller", "Pre-Package A off-site backup files prevent safe publication"),
        ("legacy_link", "Pre-Package A off-site backup files prevent safe publication"),
        ("legacy_alternate_paths", "offsite-backup-check.service on disk: Legacy or unrecognised systemd launch command"),
        ("legacy_dependency_on_disk", "Unrecognised systemd dependency directory offsite-backup-check.service.requires"),
        ("legacy_dependency_stale", "offsite-backup-check.service in systemd: Unrecognised loaded systemd launch relationship Requires"),
        ("legacy_alias_dependency", "Unrecognised systemd alias for a role-owned unit"),
    ],
)
@pytest.mark.integration
def test_setup_refuses_legacy_offsite_backup_before_any_mutation(tmp_path, installation, error):
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    first_mutation = setup_tasks.index(task_named(setup_tasks, "Ensure off-site backup system group exists"))
    config = tmp_path / "config"
    config.mkdir(mode=0o755)
    executable = tmp_path / "offsite-backup"
    state = tmp_path / "state"
    preserved = {
        state / "rclone" / "rclone.conf": "synthetic refreshable configuration",
        state / "state" / "recovery.json": "synthetic recovery evidence",
        tmp_path / "backend" / "config": "synthetic repository",
    }
    marker = config / ".publication-incomplete"
    unit_directory = tmp_path / "system-units"
    unit_directory.mkdir(mode=0o755)
    additional_unit_paths = []
    loaded = {}
    if installation == "package_a":
        generation = config / "generations" / GENERATION
        write_text(generation / "bin" / "offsite-backup", "synthetic managed controller")
        (config / "current").symlink_to(generation.relative_to(config))
        executable.symlink_to(config / "current" / "bin" / "offsite-backup")
    elif installation in {"interrupted_package_a", "legacy_dependency_on_disk", "legacy_dependency_stale", "legacy_alias_dependency"}:
        _unit_guard_generation(config, HEX_A)
        _unit_guard_generation(config, GENERATION)
        (config / "current").symlink_to(f"generations/{GENERATION}")
        executable.symlink_to(config / "current" / "bin" / "offsite-backup")
        preserved[marker] = GENERATION + "\n"
        service = unit_directory / "offsite-backup-check.service"
        preserved[service] = _unit_guard_rendered_unit(SERVICE_TEMPLATE, config, GENERATION)
        loaded[service.name] = _unit_guard_loaded_service(service, _unit_guard_rendered_unit(SERVICE_TEMPLATE, config, HEX_A))
        loaded[service.name]["NeedDaemonReload"] = "yes"
        if installation != "interrupted_package_a":
            dependency_owner = service.name
            if installation == "legacy_alias_dependency":
                vendor = tmp_path / "vendor-units"
                vendor.mkdir(mode=0o755)
                additional_unit_paths.append(vendor)
                dependency_owner = "retired-check-alias.service"
                alias = unit_directory / dependency_owner
                alias.symlink_to(vendor / service.name)
                assert alias.is_symlink() and not alias.exists()
            retired_unit = unit_directory / "retired-offsite-check.service"
            preserved[retired_unit] = "[Service]\nType=oneshot\nExecStart=/opt/retired/offsite-backup check\n"
            dependency = unit_directory / f"{dependency_owner}.requires" / retired_unit.name
            dependency.parent.mkdir(mode=0o755)
            dependency.symlink_to(retired_unit)
            if installation == "legacy_dependency_stale":
                loaded[service.name]["Requires"] += " " + retired_unit.name
                dependency.unlink()
                dependency.parent.rmdir()
    elif installation == "legacy_policy":
        preserved[config / "policy.json"] = "synthetic legacy policy"
        preserved[config / "repository.password"] = "synthetic legacy credential"
    elif installation == "legacy_controller":
        preserved[executable] = "synthetic legacy controller"
    elif installation == "legacy_link":
        executable.symlink_to(tmp_path / "legacy-controller")
    elif installation == "legacy_alternate_paths":
        legacy_executable = tmp_path / "old-bin" / "offsite-backup"
        legacy_policy = tmp_path / "old-config" / "policy.json"
        preserved[legacy_executable] = "synthetic legacy controller"
        preserved[legacy_policy] = "synthetic legacy policy"
        service = unit_directory / "offsite-backup-check.service"
        preserved[service] = f"[Service]\nType=oneshot\nNoNewPrivileges=yes\nExecStart={legacy_executable} --config {legacy_policy} check\n"
        loaded[service.name] = {
            "LoadState": "loaded",
            "FragmentPath": str(service),
            "ExecStartEx": f"{{ path={legacy_executable} ; argv[]={legacy_executable} --config {legacy_policy} check ; flags= ; pid=0 }}",
        }
    for path, content in preserved.items():
        write_text(path, content)
    before = {path: path.stat().st_mtime_ns for path in preserved}
    mutation = tmp_path / "first-mutation"
    guard = task_named(setup_tasks, "Verify existing off-site backup unit launches before setup")
    _setup_unit_preflight_stub(tmp_path, guard, unit_directory, loaded, additional_unit_paths)
    result = _run_local_tasks(
        tmp_path,
        [
            *setup_tasks[:first_mutation],
            {"name": "Record that setup would begin mutation", "ansible.builtin.copy": {"dest": str(mutation), "content": "started"}},
        ],
        {
            "offsite_backup_config_dir": str(config),
            "offsite_backup_script_path": str(executable),
            "offsite_backup_unit_prefix": "offsite-backup",
        },
    )
    if error:
        assert not mutation.exists(), result.stdout + result.stderr
        assert result.returncode != 0
        assert error in _normalized_output(result)
        if installation == "legacy_alternate_paths":
            assert not executable.exists()
            assert not (config / "policy.json").exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert mutation.exists()
    assert marker.exists() == (marker in preserved)
    assert {path: path.read_text() for path in preserved} == preserved
    assert {path: path.stat().st_mtime_ns for path in preserved} == before


def _unit_guard_generation(config, generation_id):
    root = config / "generations" / generation_id
    for path in (config, root.parent, root, root / "bin"):
        path.mkdir(mode=0o755, exist_ok=True)
    files = {}
    for binary in ("offsite-backup", "offsite-backup-probe"):
        name = f"bin/{binary}"
        content = f"synthetic {binary}\n"
        write_text(root / name, content, 0o755)
        files[name] = hashlib.sha256(content.encode()).hexdigest()
    write_json(root / "generation.json", {"schema_version": 1, "generation": generation_id, "files": files}, 0o640)


def _unit_guard_rendered_unit(template, config, generation_id, operation="check"):
    return render_template(
        template,
        **(
            yaml.safe_load(DEFAULTS.read_text())
            | {
                "ansible_managed": "Synthetic unit",
                "offsite_backup_operation": operation,
                "offsite_backup_policy_generation": generation_id,
                "offsite_backup_config_dir": str(config),
                "offsite_backup_source_mountpoint": "/srv/synthetic-source",
                "offsite_backup_source_pilot_staging_view": "/srv/staging/pilot",
                "offsite_backup_source_complete_staging_view": "/srv/staging/complete",
                "offsite_backup_probe_socket": "/run/offsite-backup-probe/probe.sock",
                "offsite_backup_lock_file": "/var/lib/offsite-backup-lock/operation.lock",
            }
        ),
    )


def _unit_guard_loaded_service(fragment, text):
    directives = [line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#")]
    fields = dict(directives)
    command = fields["ExecStart"]
    probe = command.endswith(" --socket-peer")
    slice_unit = r'"system-offsite\\x2dbackup\\x2dprobe.slice"' if probe else "system.slice"
    requires = ["sysinit.target", slice_unit]
    if not probe:
        requires.extend(["-.mount", *fields["Requires"].split()])
    wants = ["tmp.mount", "var-tmp.mount", *fields.get("Wants", "").split()]
    required_mounts_for = "" if probe else "/run/offsite-backup /var/cache/offsite-backup"
    wanted_mounts_for = " ".join(["/tmp", "/var/tmp", *fields.get("RootDirectory", "").split()])
    return dict.fromkeys(
        (
            "PassEnvironment",
            "UnsetEnvironment",
            "RootImage",
            "TemporaryFileSystem",
            "MountImages",
            "ExtensionImages",
            "ExtensionDirectories",
        ),
        "",
    ) | {
        "LoadState": "loaded",
        "FragmentPath": str(fragment),
        "ExecStartEx": f"{{ path={command.split()[0]} ; argv[]={command} ; flags= ; start_time=[n/a] ; pid=0 }}",
        "Environment": " ".join(value for key, value in directives if key == "Environment"),
        "Type": fields["Type"],
        "NoNewPrivileges": fields["NoNewPrivileges"],
        "PrivateTmp": fields["PrivateTmp"],
        "RuntimeDirectory": fields.get("RuntimeDirectory", ""),
        "CacheDirectory": fields.get("CacheDirectory", ""),
        "Restart": "no",
        "RemainAfterExit": "no",
        "DefaultDependencies": "yes",
        "StopWhenUnneeded": "no",
        "Requires": " ".join(requires),
        "Wants": " ".join(wants),
        "After": " ".join(
            ["sysinit.target", "basic.target", slice_unit, "systemd-journald.socket", "systemd-tmpfiles-setup.service", "var-tmp.mount"]
            + [value for key, value in directives if key == "After"]
        ),
        "Before": "shutdown.target",
        "Conflicts": "shutdown.target",
        "RequiresMountsFor": required_mounts_for,
        "WantsMountsFor": wanted_mounts_for,
        "RootDirectory": fields.get("RootDirectory", ""),
        "BindPaths": fields.get("BindPaths", "").replace(":norbind", ""),
        "BindReadOnlyPaths": fields.get("BindReadOnlyPaths", "").replace(":norbind", ""),
    }


@pytest.mark.parametrize(
    ("scenario", "error"),
    [
        ("interrupted", ""),
        ("disk_only", ""),
        ("stale_loaded_legacy", "in systemd: Legacy or unrecognised"),
        ("legacy_on_disk", "on disk: Legacy or unrecognised"),
        ("wrong_publication_root", "different publication root"),
        ("unknown_manager", "lookup directories could not be identified"),
        ("incomplete_properties", "did not return all launch properties"),
        ("stale_removed_dropin", "Unrecognised systemd unit drop-in"),
        ("pending_prefix_dropin", "Unrecognised systemd unit drop-in"),
        ("pending_type_dropin", "Unrecognised systemd unit drop-in"),
        ("pending_probe_dropin", "Unrecognised systemd unit drop-in"),
        ("loaded_extra_command", "Unrecognised loaded systemd service launch settings"),
        ("loaded_probe_instance_override", "Unrecognised loaded systemd service launch settings"),
        ("unmanaged_alias", "Unrecognised systemd alias"),
        ("cross_directory_alias_chain", "Unrecognised systemd alias"),
        ("shadowed_role_alias", "Unrecognised systemd alias"),
        ("normalised_role_alias", "Unrecognised systemd alias"),
        ("probe_instance_alias", "Unrecognised systemd alias"),
        ("stale_alias_names", "Systemd could not identify the role-owned unit"),
        ("unrelated_alias_chain", ""),
        ("tampered_generation", "trusted Package A generation"),
    ],
)
def test_existing_systemd_units_require_recognised_disk_and_loaded_launches(tmp_path, monkeypatch, scenario, error):
    helper = load_apply_helper()
    unit_directory, vendor, config = (tmp_path / directory for directory in ("units", "vendor", "config"))
    for directory in (unit_directory, vendor):
        directory.mkdir(mode=0o755)
    monkeypatch.setattr(helper, "_UNIT_DIRECTORY", unit_directory)
    _unit_guard_generation(config, HEX_A)
    _unit_guard_generation(config, HEX_B)
    (config / "current").symlink_to(f"generations/{HEX_B}")
    marker = config / ".publication-incomplete"
    write_text(marker, HEX_B + "\n")
    fragment = unit_directory / "offsite-backup-check.service"
    old = _unit_guard_rendered_unit(SERVICE_TEMPLATE, config, HEX_A)
    new = _unit_guard_rendered_unit(SERVICE_TEMPLATE, config, HEX_B)
    write_text(fragment, new, 0o644)
    # On interruption the manager may still hold the previous immutable generation.
    props = _unit_guard_loaded_service(fragment, old) | {"NeedDaemonReload": "yes"}
    manager = {fragment.name: props}
    directories = [str(unit_directory), str(vendor)]
    if scenario in {"interrupted", "loaded_probe_instance_override"}:
        (vendor / "service.d").mkdir(mode=0o755)
        dropin = vendor / "service.d" / "10-timeout-abort.conf"
        write_text(dropin, "[Service]\nTimeoutStopFailureMode=abort\n", 0o644)
        props["DropInPaths"] = str(dropin)
        # Exercise the other executable and triggering units from the shipped templates.
        for operation in ("backup", "pilot-backup"):
            worker = unit_directory / f"offsite-backup-{operation}.service"
            text = _unit_guard_rendered_unit(SERVICE_TEMPLATE, config, HEX_B, operation)
            write_text(worker, text, 0o644)
            manager[worker.name] = _unit_guard_loaded_service(worker, text)
        for operation in ("backup", "check"):
            timer = unit_directory / f"offsite-backup-{operation}.timer"
            write_text(timer, _unit_guard_rendered_unit(TIMER_TEMPLATE, config, HEX_B, operation), 0o644)
            target = f"offsite-backup-{operation}.service"
            manager[timer.name] = {
                "LoadState": "loaded",
                "FragmentPath": str(timer),
                "Unit": target,
                "Persistent": "yes",
                "Triggers": target,
                "DefaultDependencies": "yes",
                "StopWhenUnneeded": "no",
                "Requires": "sysinit.target var-lib.mount",
                "RequiresMountsFor": "/var/lib/systemd/timers",
                "Conflicts": "shutdown.target",
                "WantedBy": "timers.target",
            }
            manager[target]["TriggeredBy"] = timer.name
            enabled_timers = unit_directory / "timers.target.wants"
            enabled_timers.mkdir(mode=0o755, exist_ok=True)
            (enabled_timers / timer.name).symlink_to(timer)
        socket_unit = unit_directory / "offsite-backup-probe.socket"
        socket_template = ROLE / "templates/offsite-backup-probe.socket.j2"
        write_text(socket_unit, _unit_guard_rendered_unit(socket_template, config, HEX_B), 0o644)
        enabled_sockets = unit_directory / "sockets.target.wants"
        enabled_sockets.mkdir(mode=0o755)
        (enabled_sockets / socket_unit.name).symlink_to(socket_unit)
        manager[socket_unit.name] = {
            "LoadState": "loaded",
            "FragmentPath": str(socket_unit),
            "Accept": "yes",
            "Listen": "/run/offsite-backup-probe/probe.sock (Stream)",
            "DefaultDependencies": "yes",
            "StopWhenUnneeded": "no",
            "WantedBy": "sockets.target",
            "Requires": "system.slice sysinit.target run.mount",
            "RequiresMountsFor": "/run/offsite-backup-probe/probe.sock",
            "RequiredBy": "offsite-backup-check.service offsite-backup-backup.service offsite-backup-manual-init.service",
            "Conflicts": "shutdown.target",
            "Triggers": "offsite-backup-probe@connection-1.service",
        }
        probe = unit_directory / "offsite-backup-probe@.service"
        probe_template = ROLE / "templates/offsite-backup-probe@.service.j2"
        text = _unit_guard_rendered_unit(probe_template, config, HEX_A)
        write_text(probe, _unit_guard_rendered_unit(probe_template, config, HEX_B), 0o644)
        manager["offsite-backup-probe@readiness-check.service"] = _unit_guard_loaded_service(probe, text)
        actual_probe = _unit_guard_loaded_service(probe, text) | {"TriggeredBy": socket_unit.name}
        if scenario == "loaded_probe_instance_override":
            actual_probe["ExecStartPre"] = "{ path=/usr/bin/false }"
        manager["offsite-backup-probe@connection-1.service"] = actual_probe
    elif scenario == "disk_only":
        manager.clear()
    elif scenario in {"stale_loaded_legacy", "legacy_on_disk"}:
        old_exec = "/opt/previous/offsite-backup --config /etc/previous/policy.json check"
        legacy = re.sub(r"(?m)^ExecStart=.*$", f"ExecStart={old_exec}", old)
        if scenario == "stale_loaded_legacy":
            props.update(_unit_guard_loaded_service(fragment, legacy))
        else:
            write_text(fragment, legacy, 0o644)
    elif scenario == "wrong_publication_root":
        other = tmp_path / "previous-config"
        props.update(_unit_guard_loaded_service(fragment, _unit_guard_rendered_unit(SERVICE_TEMPLATE, other, HEX_A)))
    elif scenario == "unknown_manager":
        directories = []
    elif scenario == "incomplete_properties":
        props.pop("ExecStartEx")
    elif scenario == "stale_removed_dropin":
        props["DropInPaths"] = str(unit_directory / f"{fragment.name}.d" / "removed.conf")
    elif scenario.startswith("pending_"):
        name = {
            "pending_prefix_dropin": "offsite-.service.d",
            "pending_type_dropin": "service.d",
            "pending_probe_dropin": "offsite-backup-probe@123.service.d",
        }[scenario]
        dropin_dir = vendor / name
        dropin_dir.mkdir(mode=0o755)
        write_text(dropin_dir / "unexpected.conf", "[Service]\nExecStartPre=/usr/bin/false\n", 0o644)
    elif scenario == "loaded_extra_command":
        props["ExecStartPre"] = "{ path=/usr/bin/false }"
    elif scenario == "unmanaged_alias":
        (vendor / "another-check.service").symlink_to(fragment)
    elif scenario in {"cross_directory_alias_chain", "unrelated_alias_chain"}:
        name = fragment.name if scenario == "cross_directory_alias_chain" else "unrelated.service"
        (unit_directory / "inner-alias.service").symlink_to(Path("../vendor") / name)
        (unit_directory / "outer-alias.service").symlink_to(vendor / "inner-alias.service")
        dependency = vendor / "outer-alias.service.upholds" / "unrelated.service"
        target = unit_directory / dependency.name
        write_text(target, "[Service]\nType=oneshot\nExecStart=/usr/bin/true\n", 0o644)
        dependency.parent.mkdir(mode=0o755)
        dependency.symlink_to(target)
        if scenario == "unrelated_alias_chain":
            linked_unit = tmp_path / "linked-units" / fragment.name
            write_text(linked_unit, target.read_text(), 0o644)
            (vendor / "unrelated-linked.service").symlink_to(linked_unit)
    elif scenario == "shadowed_role_alias":
        write_text(unit_directory / "another-check.service", "[Service]\nExecStart=/usr/bin/true\n", 0o644)
        (vendor / "another-check.service").symlink_to("nested/offsite-backup-check.service")
    elif scenario == "normalised_role_alias":
        (vendor / "nested" / fragment.name / "optional").mkdir(parents=True)
        (unit_directory / "another-check.service").symlink_to(vendor / "nested" / fragment.name / "optional" / "..")
    elif scenario == "probe_instance_alias":
        probe = unit_directory / "offsite-backup-probe@.service"
        probe_template = ROLE / "templates/offsite-backup-probe@.service.j2"
        write_text(probe, _unit_guard_rendered_unit(probe_template, config, HEX_B), 0o644)
        (unit_directory / "another-probe@peer.service").symlink_to("../vendor/offsite-backup-probe@peer.service")
    elif scenario == "stale_alias_names":
        alias = vendor / "another-check.service"
        alias.symlink_to(fragment)
        props["Names"] = f"{fragment.name} {alias.name}"
        dependency = vendor / f"{alias.name}.wants" / "unrelated.service"
        dependency.parent.mkdir(mode=0o755)
        dependency.symlink_to(unit_directory / dependency.name)
        alias.unlink()
    elif scenario == "tampered_generation":
        write_text(config / "generations" / HEX_A / "bin/offsite-backup", "changed synthetic file", 0o755)

    monkeypatch.setattr(helper, "_systemctl", lambda *args: _stub_unit_manager(directories, manager, *args))
    if error:
        with pytest.raises(helper.ApplyError, match=error):
            helper._preflight_existing_units(str(config), "offsite-backup")
    else:
        helper._preflight_existing_units(str(config), "offsite-backup")
    assert marker.read_text() == HEX_B + "\n"
    assert (config / "current").readlink() == Path(f"generations/{HEX_B}")


@pytest.mark.parametrize(
    ("source", "setting", "value", "message"),
    [
        pytest.param("disk", "Requires", "offsite-backup-probe.socket retired.service", "Unit.Requires", id="fragment-requires"),
        pytest.param("disk", "Wants", "network-online.target retired.service", "Unit.Wants", id="fragment-wants"),
        pytest.param("disk", "After", "retired.service", "Unit.After", id="fragment-order"),
        pytest.param("disk", "WantedBy", "multi-user.target", "Install.WantedBy", id="fragment-install-target"),
        *[
            pytest.param("disk", key, "retired.service", "Unrecognised systemd unit directive", id=f"fragment-{key.lower()}")
            for key in ("BindsTo", "Upholds", "OnFailure", "OnSuccess", "Requisite", "PartOf", "RequiresMountsFor", "WantsMountsFor")
        ],
        pytest.param("directory", "offsite-backup-check.service", "requires", "dependency directory", id="worker-requires-dir"),
        pytest.param("directory", "offsite-backup-backup.timer", "wants", "dependency directory", id="timer-wants-dir"),
        pytest.param("directory", "offsite-backup-probe.socket", "upholds", "dependency directory", id="socket-upholds-dir"),
        pytest.param("directory", "offsite-backup-probe@.service", "wants", "dependency directory", id="probe-template-dir"),
        pytest.param("directory", "offsite-backup-probe@123.service", "requires", "dependency directory", id="probe-instance-dir"),
        pytest.param("directory", "offsite-backup-@123.service", "wants", "dependency directory", id="probe-instance-prefix-dir"),
        pytest.param("directory", "offsite-@.service", "upholds", "dependency directory", id="probe-template-prefix-dir"),
        pytest.param("directory", "offsite-.service", "wants", "dependency directory", id="dash-prefix-dir"),
        pytest.param("directory", "service", "upholds", "dependency directory", id="type-wide-dir"),
        pytest.param("incoming", "multi-user.target", "wants", "activation link", id="unexpected-enable-link"),
        pytest.param("incoming", "retired.service", "upholds", "activation link", id="unexpected-upholder-link"),
        pytest.param("dropin", "OnFailure", "retired.service", "Unrecognised systemd unit drop-in", id="dependency-in-dropin"),
        *[
            pytest.param("loaded", key, "retired.service", f"relationship {key}", id=f"stale-{key.lower()}")
            for key in (
                "Requires",
                "Wants",
                "BindsTo",
                "Upholds",
                "OnFailure",
                "OnSuccess",
                "Requisite",
                "PartOf",
                "Conflicts",
                "PropagatesReloadTo",
                "PropagatesStopTo",
                "JoinsNamespaceOf",
                "Triggers",
                "TriggeredBy",
                "RequiredBy",
                "WantedBy",
                "UpheldBy",
                "OnFailureOf",
                "OnSuccessOf",
            )
        ],
        pytest.param("loaded", "Requires", "unrelated.mount", "relationship Requires", id="unrelated-requires-mount"),
        pytest.param("loaded", "Wants", "unrelated.mount", "relationship Wants", id="unrelated-wants-mount"),
        pytest.param("loaded", "Requires", "", "relationship Requires", id="missing-role-socket"),
        pytest.param("loaded", "After", "network-online.target", "relationship After", id="missing-role-order"),
        pytest.param(
            "loaded", "After", "network-online.target offsite-backup-probe.socket retired.service", "relationship After", id="stale-after"
        ),
        pytest.param("loaded", "Before", "shutdown.target retired.service", "relationship Before", id="stale-before"),
        pytest.param("loaded", "WantsMountsFor", "/unrelated", "relationship WantsMountsFor", id="unrelated-wants-path"),
        pytest.param("loaded", "RequiresMountsFor", "/unrelated", "relationship RequiresMountsFor", id="unrelated-requires-path"),
        pytest.param("loaded", "SuccessAction", "reboot", "launch action SuccessAction", id="stale-emergency-action"),
        pytest.param("loaded", "OnSuccess", None, "did not return all launch relationships", id="missing-manager-property"),
        pytest.param("loaded", "WantsMountsFor", None, "did not return all launch properties", id="missing-manager-mount-property"),
        pytest.param("unrelated", "another.service", "requires", "", id="unrelated-directory"),
        pytest.param("platform", "v257.6", "", "", id="platform-mounts-modern"),
        pytest.param("platform", "252-46.el9", "", "", id="platform-mounts-older"),
        pytest.param("manager", "unidentified", "", "manager version could not be identified", id="unknown-manager-version"),
    ],
)
def test_existing_systemd_units_verify_launch_relationships(tmp_path, monkeypatch, source, setting, value, message):
    helper = load_apply_helper()
    unit_directory, config = tmp_path / "units", tmp_path / "config"
    unit_directory.mkdir(mode=0o755)
    monkeypatch.setattr(helper, "_UNIT_DIRECTORY", unit_directory)
    _unit_guard_generation(config, HEX_A)
    _unit_guard_generation(config, HEX_B)
    fragment = unit_directory / "offsite-backup-check.service"
    disk = _unit_guard_rendered_unit(SERVICE_TEMPLATE, config, HEX_B)
    cached = _unit_guard_rendered_unit(SERVICE_TEMPLATE, config, HEX_A)
    props = _unit_guard_loaded_service(fragment, cached) | {"NeedDaemonReload": "yes"}
    version = "257.6-1.el10"
    if source == "disk":
        if setting == "WantedBy":
            disk += f"\n[Install]\n{setting}={value}\n"
        elif re.search(rf"(?m)^{setting}=", disk):
            disk = re.sub(rf"(?m)^{setting}=.*$", f"{setting}={value}", disk, count=1)
        else:
            disk = disk.replace("[Unit]\n", f"[Unit]\n{setting}={value}\n")
    elif source in {"directory", "incoming", "unrelated"}:
        directory = unit_directory / f"{setting}.{value}"
        directory.mkdir(mode=0o755)
        if source == "incoming":
            (directory / fragment.name).symlink_to(fragment)
        else:
            retired = unit_directory / "retired.service"
            write_text(retired, "[Service]\nExecStart=/opt/retired/offsite-backup check\n", 0o644)
            (directory / retired.name).symlink_to(retired)
    elif source == "dropin":
        write_text(unit_directory / (fragment.name + ".d") / "dependency.conf", f"[Unit]\n{setting}={value}\n", 0o644)
    elif source == "loaded":
        props[setting] = f"{props[setting]} {value}" if value and setting in {"Requires", "Wants"} else value
    elif source in {"platform", "manager"}:
        version = setting
    if source == "platform":
        # This mount is generated for the loaded worker's RootDirectory, even while the disk unit points elsewhere.
        props["RootDirectory"] = "/worker-root/chroot"
        if version.startswith("v257"):
            props["WantsMountsFor"] = "/tmp /var/tmp /worker-root/chroot"
            props["Wants"] += r' "worker\\x2droot.mount"'
        else:
            props["RequiresMountsFor"] += " /var/tmp /worker-root/chroot"
            props["Requires"] += r' var-tmp.mount "worker\\x2droot.mount"'
            props["Wants"] = "network-online.target tmp.mount"
    write_text(fragment, disk, 0o644)
    monkeypatch.setattr(
        helper, "_systemctl", lambda *args: _stub_unit_manager([str(unit_directory)], {fragment.name: props}, *args, version=version)
    )
    if message:
        with pytest.raises(helper.ApplyError, match=re.escape(message)):
            helper._preflight_existing_units(str(config), "offsite-backup")
    else:
        helper._preflight_existing_units(str(config), "offsite-backup")


def _controller_runtime_paths(workspace: Path):
    selinux_root = workspace / "selinux"
    selinux_root.mkdir(exist_ok=True)
    enforce = selinux_root / "enforce"
    enforce.write_text("1")
    context = selinux_root / "current"
    context.write_text("system_u:system_r:offsite_backup_worker_t:s0")
    proc_root = workspace / "proc"
    proc_root.mkdir(exist_ok=True)
    self_link = proc_root / "self"
    if not self_link.is_symlink():
        self_link.symlink_to("/proc/self")
    return enforce, context, proc_root, selinux_root / "cgroup"


def _prepare_managed_bundle(policy_path, root: Path) -> Path:
    policy_data = json.loads(Path(policy_path).read_text())
    config_root = Path(root) / "managed_config"
    managed = write_generation_bundle(config_root, policy_data, GENERATION)
    generation_dir = managed.resolve().parent
    policy_document = json.loads(managed.read_text())
    policy_document.pop("policy_generation", None)
    legacy_config_dir = Path(policy_data["repository_file"]).parent
    for key, relative in (
        ("repository_file", "repository"),
        ("password_file", "repository.password"),
        ("selection_file", "selection.json"),
        ("pilot_selection_file", "pilot-selection.json"),
    ):
        value = policy_data.get(key)
        if isinstance(value, str) and Path(value).parent == legacy_config_dir:
            policy_document[key] = str(config_root / "current" / relative)
    managed.write_text(json.dumps(policy_document, sort_keys=True, indent=2) + "\n")
    manifest_document = json.loads((generation_dir / "generation.json").read_text())
    manifest_document["files"]["policy.json"] = hashlib.sha256(managed.read_bytes()).hexdigest()
    (generation_dir / "generation.json").write_text(json.dumps(manifest_document, sort_keys=True, indent=2) + "\n")
    return managed


def _controller_launcher_code(policy_path, args, mountinfo_path=None, runtime_paths=None, overrides=None):
    runtime_paths = runtime_paths or _controller_runtime_paths(Path(policy_path).parent)
    enforce, context, proc_root, cgroup = runtime_paths
    operation = args[0]
    if operation == "backup":
        mode = args[args.index("--mode") + 1]
        unit = "pilot-backup" if mode == "pilot" else "backup"
    else:
        unit = "check" if operation == "check" else f"manual-{operation}"
    cgroup.write_text(f"0::/system.slice/offsite-backup-{unit}.service\n")
    policy_path = Path(policy_path)
    if policy_path.parent.name != "current":
        policy_path = _prepare_managed_bundle(policy_path, Path(policy_path).parent)
    lines = [
        "import importlib.util, sys",
        "from pathlib import Path",
        f"spec = importlib.util.spec_from_file_location('offsite_backup_cli', {str(SCRIPT)!r})",
        "module = importlib.util.module_from_spec(spec)",
        "spec.loader.exec_module(module)",
        f"module.MOUNTINFO_PATH = Path({str(mountinfo_path)!r})" if mountinfo_path is not None else "",
        f"module.SELINUX_ENFORCE_PATH = Path({str(enforce)!r})",
        f"module.SELF_SELINUX_CONTEXT_PATH = Path({str(context)!r})",
        f"module.MANAGED_CONFIG_PATH = Path({str(policy_path)!r})",
        f"module.MANAGED_ROOT_UID = {os.getuid()}",
        f"module.SELF_CGROUP_PATH = Path({str(cgroup)!r})",
        f"module.SELF_PROC_ROOT = Path({str(proc_root)!r})",
        f"module.PEER_PROC_ROOT = Path({str(proc_root)!r})",
        "module._peer_selinux_context = lambda connection: 'system_u:system_r:offsite_backup_listener_test_t:s0'",
        *[f"module.{name} = {value!r}" for name, value in (overrides or {}).items()],
        f"sys.exit(module.main({['--config', str(policy_path), *args]!r}))",
    ]
    return "\n".join(line for line in lines if line)


def _run_controller_cli(policy_path, *args, timeout=120, mountinfo_path=None, workspace=None):
    command = [sys.executable]
    if mountinfo_path is None and workspace is None:
        root = Path(policy_path).parent
        managed_policy = _prepare_managed_bundle(policy_path, root)
    else:
        root = Path(workspace) if workspace is not None else Path(mountinfo_path).parent
        managed_policy = _prepare_managed_bundle(policy_path, root)
    launcher = _controller_launcher_code(
        managed_policy,
        args,
        mountinfo_path=mountinfo_path if mountinfo_path is not None else root / "mountinfo",
        runtime_paths=_controller_runtime_paths(root),
    )
    command.extend(["-c", launcher])
    environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    environment["OFFSITE_BACKUP_POLICY_GENERATION"] = GENERATION
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=environment,
        check=False,
    )


def _real_restic_snapshots(local_repo_file, password_file):
    result = subprocess.run(
        [
            str(REAL_RESTIC),
            "--repository-file",
            str(local_repo_file),
            "--password-file",
            str(password_file),
            "snapshots",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(result.stdout)


@pytest.mark.integration
def test_real_restic_end_to_end_encrypted_offsite_workflow(tmp_path):
    if not REAL_RESTIC.is_file():
        pytest.skip("real restic is not installed")
    env = build_environment(tmp_path, expected_repository_id="")
    source = env.mount
    approved_doc = source / "approved_dir" / "doc.txt"
    approved_photo = source / "approved_dir" / "nested" / "photo.bin"
    standalone = source / "standalone.txt"
    excluded_source = tmp_path / "original_source" / "unselected_private"
    excluded_source.mkdir(parents=True)
    excluded_canary = excluded_source / "secret.txt"
    excluded_canary.write_text(UNSELECTED_SENTINEL)
    for directory in [
        source,
        source / "approved_dir",
        source / "approved_dir" / "nested",
    ]:
        directory.chmod(0o555)
    for file_path in [approved_doc, approved_photo, standalone]:
        file_path.chmod(0o444)
    restore_target = None
    verify_target = None
    try:
        with pytest.raises(PermissionError):
            (source / "forbidden-write.tmp").write_text("should fail")

        def run_cli(policy_path, *arguments):
            return _run_controller_cli(policy_path, *arguments, mountinfo_path=env.mountinfo)

        scripts = _integration_scripts(env, tmp_path)
        (scripts.remote_target / "stray.txt").write_text("unexpected")
        refused = run_cli(env.policy_file, "init", "--confirm-empty-target")
        assert refused.returncode != 0
        assert "not empty" in refused.stderr.lower() or "not empty" in refused.stdout.lower()
        assert not (scripts.remote_target / "config").exists()
        (scripts.remote_target / "stray.txt").unlink()

        initialized = run_cli(env.policy_file, "init", "--confirm-empty-target")
        assert initialized.returncode == 0, initialized.stderr
        line = initialized.stdout.strip().splitlines()[-1]
        assert line.startswith("OFFSITE_BACKUP_RESULT=INITIALIZED REPOSITORY_ID=")
        repository_id = line.rsplit("=", 1)[1]
        assert len(repository_id) == 64 and all(ch in "0123456789abcdef" for ch in repository_id)
        identity_path = env.state_dir / "state" / "repository_identity.json"
        assert json.loads(identity_path.read_text())["repository_id"] == repository_id
        assert stat.S_IMODE(identity_path.stat().st_mode) == 0o600
        env.policy["expected_repository_id"] = repository_id
        write_json(env.policy_file, env.policy)

        pilot = run_cli(env.policy_file, "backup", "--mode", "pilot")
        assert pilot.returncode == 0, pilot.stderr
        state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
        assert state["last_pilot_success_timestamp"] > 0
        assert state["last_complete_success_timestamp"] == 0
        real_snapshots = _real_restic_snapshots(scripts.local_repo_file, env.password_file)
        pilot_snapshot = next(snapshot for snapshot in real_snapshots if snapshot["id"] == state["last_pilot_backup"]["snapshot_id"])
        assert "state:pilot" in pilot_snapshot["tags"]
        assert "candidate" not in pilot_snapshot["tags"]

        complete = run_cli(env.policy_file, "backup", "--mode", "complete")
        assert complete.returncode == 0, complete.stderr
        state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
        assert state["last_complete_success_timestamp"] > 0
        assert state["last_processed_bytes"] > 0
        complete_snapshot_id = state["last_complete_backup"]["snapshot_id"]
        assert len(complete_snapshot_id) == 64
        receipt_path = env.state_dir / "state" / "receipts" / f"{state['last_complete_backup']['run_id']}.json"
        assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
        receipt = json.loads(receipt_path.read_text())
        assert receipt["snapshot_id"] == complete_snapshot_id
        assert receipt["selection_sha256"]
        assert receipt["resumed_snapshot_continuation"] is False
        assert receipt["resumed_snapshot_guid"] is None
        assert "approved_dir" not in receipt_path.read_text()
        assert "standalone.txt" not in receipt_path.read_text()

        plaintext_markers = [
            DOC_CONTENT.encode(),
            PHOTO_CONTENT.encode(),
            STANDALONE_CONTENT.encode(),
            UNSELECTED_SENTINEL.encode(),
            b"approved_dir",
            b"doc.txt",
            b"standalone.txt",
            b"unselected_private",
            b"secret.txt",
            b"photo.bin",
        ]
        repository_files = [path for path in scripts.remote_target.rglob("*") if path.is_file()]
        assert repository_files
        for repo_file in repository_files:
            blob = repo_file.read_bytes()
            for marker in plaintext_markers:
                assert marker not in blob, (repo_file.name, marker)

        listed = subprocess.run(
            [
                str(REAL_RESTIC),
                "--repository-file",
                str(scripts.local_repo_file),
                "--password-file",
                str(env.password_file),
                "ls",
                complete_snapshot_id,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        snapshot_paths = []
        for raw_line in listed.stdout.splitlines():
            stripped = raw_line.strip()
            if not stripped.startswith("/"):
                continue
            listed_path = Path(stripped)
            assert listed_path == source or listed_path.is_relative_to(source) or source.is_relative_to(listed_path)
            assert "unselected_private" not in stripped and "secret.txt" not in stripped
            if listed_path != source and listed_path.is_relative_to(source):
                snapshot_paths.append(str(listed_path.relative_to(source)))
        assert snapshot_paths
        assert all(path == "approved_dir" or path.startswith("approved_dir/") or path == "standalone.txt" for path in snapshot_paths)
        assert not any("unselected_private" in path or "secret.txt" in path for path in snapshot_paths)

        prior_complete_timestamp = state["last_complete_success_timestamp"]
        prior_complete_record = copy.deepcopy(state["last_complete_backup"])
        prior_metrics = env.metrics_file.read_text()
        wrong_password_file = tmp_path / "wrong_password"
        write_text(wrong_password_file, "WRONG_PASSWORD_SENTINEL_4b2a", 0o640)
        wrong_policy = copy.deepcopy(env.policy)
        wrong_policy["password_file"] = str(wrong_password_file)
        wrong_policy_file = tmp_path / "wrong_policy.json"
        write_json(wrong_policy_file, wrong_policy)
        wrong_attempt = run_cli(wrong_policy_file, "backup", "--mode", "complete")
        assert wrong_attempt.returncode != 0
        state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
        assert state["last_complete_success_timestamp"] == prior_complete_timestamp
        assert state["last_complete_backup"] == prior_complete_record
        assert "WRONG_PASSWORD_SENTINEL_4b2a" not in wrong_attempt.stderr
        assert "WRONG_PASSWORD_SENTINEL_4b2a" not in wrong_attempt.stdout
        assert prior_metrics != ""

        approved_doc.chmod(0o000)
        try:
            partial = run_cli(env.policy_file, "backup", "--mode", "complete")
        finally:
            approved_doc.chmod(0o444)
        assert partial.returncode != 0
        state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
        assert state["partial_backup_detected"] == 1
        assert state["last_complete_success_timestamp"] == prior_complete_timestamp
        assert state["last_complete_backup"] == prior_complete_record

        checked = run_cli(env.policy_file, "check")
        assert checked.returncode == 0, checked.stderr
        state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
        assert state["last_integrity_check_success_timestamp"] > 0

        state_before_restore = (env.state_dir / "state" / "recovery_state.json").read_text()
        metrics_before_restore = env.metrics_file.read_text()
        restore_outer = tmp_path / "restore_outer"
        restore_outer.mkdir(mode=0o700)
        restore_outer.chmod(0o700)
        restore_target = restore_outer / "restore_target"
        restore_target.mkdir(mode=0o700)
        restore_target.chmod(0o700)
        restored = run_cli(
            env.policy_file,
            "restore",
            "--snapshot-id",
            complete_snapshot_id,
            "--target",
            str(restore_target),
        )
        assert restored.returncode == 0, restored.stderr
        assert (env.state_dir / "state" / "recovery_state.json").read_text() == state_before_restore
        assert env.metrics_file.read_text() == metrics_before_restore
        restored_files = [path for path in restore_target.rglob("*") if path.is_file()]
        assert len(restored_files) == 3
        assert {path.relative_to(restore_target).as_posix() for path in restored_files} == {
            "approved_dir/doc.txt",
            "approved_dir/nested/photo.bin",
            "standalone.txt",
        }
        restored_contents = {path.name: path.read_text() for path in restored_files}
        assert restored_contents["doc.txt"] == DOC_CONTENT
        assert restored_contents["photo.bin"] == PHOTO_CONTENT
        assert restored_contents["standalone.txt"] == STANDALONE_CONTENT
        assert all("unselected_private" not in str(path) and "secret.txt" not in str(path) for path in restored_files)

        verify_target = restore_outer / "verify_target"
        verify_target.mkdir(mode=0o700)
        verify_target.chmod(0o700)
        manifest = {
            "approved_dir/doc.txt": hashlib.sha256(approved_doc.read_bytes()).hexdigest(),
            "approved_dir/nested/photo.bin": hashlib.sha256(approved_photo.read_bytes()).hexdigest(),
            "standalone.txt": hashlib.sha256(standalone.read_bytes()).hexdigest(),
        }
        manifest_file = tmp_path / "expected_manifest.json"
        write_json(manifest_file, manifest, 0o600)
        verified = run_cli(
            env.policy_file,
            "restore-verify",
            "--snapshot-id",
            complete_snapshot_id,
            "--target",
            str(verify_target),
            "--expected-manifest",
            str(manifest_file),
        )
        assert verified.returncode == 0, verified.stderr
        state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
        assert state["last_restore_verify_success_timestamp"] > 0
        restore_receipts = sorted((env.state_dir / "state" / "receipts").glob("restore-*.json"))
        assert restore_receipts
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in restore_receipts)
        assert json.loads(restore_receipts[-1].read_text())["verified_file_count"] == 3
        verified_files = [path for path in verify_target.rglob("*") if path.is_file()]
        assert len(verified_files) == 3
        assert {path.name: path.read_text() for path in verified_files} == {
            "doc.txt": DOC_CONTENT,
            "photo.bin": PHOTO_CONTENT,
            "standalone.txt": STANDALONE_CONTENT,
        }
        metrics_text = env.metrics_file.read_text()
        assert "offsite_backup_last_restore_verify_success_timestamp_seconds" in metrics_text
        assert "DOC_PLAINTEXT_SENTINEL_a71c9e3d" not in metrics_text
        assert repository_id not in metrics_text

        lock_policy = copy.deepcopy(env.policy)
        lock_policy["lock_wait_seconds"] = 1
        lock_policy_file = tmp_path / "lock_policy.json"
        write_json(lock_policy_file, lock_policy)
        lock_path = env.lock_file
        holder_code = (
            "import fcntl, os, sys, time\n"
            f"fd = os.open({str(lock_path)!r}, os.O_CREAT | os.O_RDWR, 0o600)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX)\n"
            "print('locked', flush=True)\n"
            "time.sleep(30)\n"
        )
        holder = subprocess.Popen(
            [sys.executable, "-c", holder_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert holder.stdout is not None
            assert holder.stdout.readline().strip() == "locked"
            state_before_lock = (env.state_dir / "state" / "recovery_state.json").read_text()
            metrics_before_lock = env.metrics_file.read_text()
            contender = run_cli(lock_policy_file, "check")
            assert contender.returncode != 0
            assert (env.state_dir / "state" / "recovery_state.json").read_text() == state_before_lock
            assert env.metrics_file.read_text() == metrics_before_lock
        finally:
            holder.terminate()
            with contextlib.suppress(Exception):
                holder.wait(timeout=10)
            if holder.poll() is None:
                holder.kill()
    finally:
        _restore_source_permissions(source)
        _restore_source_permissions(restore_target)
        _restore_source_permissions(verify_target)


@pytest.mark.integration
def test_real_restic_multisnapshot_rotation_paths_tags_and_representative_restore(tmp_path):
    if not REAL_RESTIC.is_file():
        pytest.skip("real restic is not installed")
    env = build_environment(tmp_path, expected_repository_id="")
    source = env.mount
    approved_doc = source / "approved_dir" / "doc.txt"
    standalone = source / "standalone.txt"
    original_standalone_content = standalone.read_text()
    updated_standalone_content = "STANDALONE_V2_PLAINTEXT_SENTINEL_d94f0b27"
    new_secret_content = "NEW_UNSELECTED_SECRET_SENTINEL_e83a5c11"

    def run_cli(policy_path, *arguments):
        return _run_controller_cli(policy_path, *arguments, mountinfo_path=env.mountinfo)

    scripts = _integration_scripts(env, tmp_path)
    initialized = run_cli(env.policy_file, "init", "--confirm-empty-target")
    assert initialized.returncode == 0, initialized.stderr
    repository_id = initialized.stdout.strip().splitlines()[-1].rsplit("=", 1)[1]
    assert len(repository_id) == 64
    env.policy["expected_repository_id"] = repository_id
    write_json(env.policy_file, env.policy)

    first_snapshot_name = env.snapshot_name
    first_snapshot_guid = env.snapshot_guid
    first = run_cli(env.policy_file, "backup", "--mode", "complete")
    assert first.returncode == 0, first.stderr
    state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
    snapshot_one_id = state["last_complete_backup"]["snapshot_id"]
    assert len(snapshot_one_id) == 64

    second_snapshot_name = "offsite-backup-20260102T000000Z"
    second_snapshot_guid = "2000000000000002"
    second_staging_name = "offsite-backup-staging-20260102T000000Z"
    second_staging_guid = "3000000000000002"
    second_creation = int(time.time()) - 60
    standalone.write_text(updated_standalone_content)
    excluded_source = tmp_path / "original_source" / "unselected_private"
    excluded_source.mkdir(parents=True, exist_ok=True)
    (excluded_source / "new_secret.txt").write_text(new_secret_content)
    env.snapshot_name = second_snapshot_name
    env.snapshot_guid = second_snapshot_guid
    env.snapshot_creation = second_creation
    env.staging_snapshot_name = second_staging_name
    env.staging_snapshot_guid = second_staging_guid
    env.staging_snapshot_creation = second_creation + 20
    write_probe_state(
        env,
        original_guid=second_snapshot_guid,
        original_creation=second_creation,
        staging_guid=second_staging_guid,
        staging_creation=env.staging_snapshot_creation,
    )
    write_approval(env, "complete", entries=env.selection_entries)
    env.mountinfo.write_text(
        f"{env.mount_id} 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {env.staging_dataset}@{env.staging_snapshot_name} ro,noatime\n"
    )

    second = run_cli(env.policy_file, "backup", "--mode", "complete")
    assert second.returncode == 0, second.stderr
    state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
    snapshot_two_id = state["last_complete_backup"]["snapshot_id"]
    assert len(snapshot_two_id) == 64 and snapshot_two_id != snapshot_one_id

    real_snapshots = {item["id"]: item for item in _real_restic_snapshots(scripts.local_repo_file, env.password_file)}
    snapshot_one = real_snapshots[snapshot_one_id]
    snapshot_two = real_snapshots[snapshot_two_id]
    assert sorted(snapshot_one["paths"]) == sorted(snapshot_two["paths"])
    assert f"zfs-snap-guid:{first_snapshot_guid}" in snapshot_one["tags"]
    assert f"zfs-snap-guid:{second_snapshot_guid}" in snapshot_two["tags"]
    assert first_snapshot_guid != second_snapshot_guid
    assert first_snapshot_name != second_snapshot_name

    for snapshot_id in (snapshot_one_id, snapshot_two_id):
        listed = subprocess.run(
            [
                str(REAL_RESTIC),
                "--repository-file",
                str(scripts.local_repo_file),
                "--password-file",
                str(env.password_file),
                "ls",
                snapshot_id,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        for forbidden in ("unselected_private", "new_secret.txt", "secret.txt"):
            assert forbidden not in listed.stdout

    plaintext_markers = [
        DOC_CONTENT.encode(),
        PHOTO_CONTENT.encode(),
        original_standalone_content.encode(),
        updated_standalone_content.encode(),
        UNSELECTED_SENTINEL.encode(),
        new_secret_content.encode(),
        b"unselected_private",
        b"new_secret.txt",
        b"secret.txt",
    ]
    repository_files = [path for path in scripts.remote_target.rglob("*") if path.is_file()]
    assert repository_files
    for repo_file in repository_files:
        blob = repo_file.read_bytes()
        for marker in plaintext_markers:
            assert marker not in blob, (repo_file.name, marker)

    restore_outer = tmp_path / "restore_outer"
    restore_outer.mkdir(mode=0o700)
    restore_outer.chmod(0o700)
    representative_target = restore_outer / "representative_target"
    representative_target.mkdir(mode=0o700)
    representative_target.chmod(0o700)
    expected_doc_digest = hashlib.sha256(approved_doc.read_bytes()).hexdigest()
    expected_standalone_digest = hashlib.sha256(updated_standalone_content.encode()).hexdigest()
    manifest = {
        "approved_dir/doc.txt": expected_doc_digest,
        "standalone.txt": expected_standalone_digest,
    }
    manifest_file = tmp_path / "representative_manifest.json"
    write_json(manifest_file, manifest, 0o600)
    verified = run_cli(
        env.policy_file,
        "restore-verify",
        "--snapshot-id",
        snapshot_two_id,
        "--target",
        str(representative_target),
        "--expected-manifest",
        str(manifest_file),
        "--representative",
    )
    assert verified.returncode == 0, verified.stderr
    restored_files = [path for path in representative_target.rglob("*") if path.is_file()]
    assert {path.relative_to(representative_target).as_posix() for path in restored_files} == {
        "approved_dir/doc.txt",
        "standalone.txt",
    }
    assert (representative_target / "approved_dir" / "doc.txt").read_text() == DOC_CONTENT
    assert (representative_target / "standalone.txt").read_text() == updated_standalone_content
    assert not (representative_target / "approved_dir" / "nested" / "photo.bin").exists()
    restore_receipts = sorted((env.state_dir / "state" / "receipts").glob("restore-*.json"))
    assert restore_receipts
    receipt_path = restore_receipts[-1]
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    receipt = json.loads(receipt_path.read_text())
    assert receipt["representative_subset"] is True
    assert receipt["verified_file_count"] == 2
    assert receipt["snapshot_id"] == snapshot_two_id
    assert receipt["snapshot_state"] == "complete"
    state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
    assert state["last_restore_verify_success_timestamp"] > 0


@pytest.mark.integration
def test_real_restic_explicit_same_snapshot_resumption_past_start_age(tmp_path):
    if not REAL_RESTIC.is_file():
        pytest.skip("real restic is not installed")
    env = build_environment(tmp_path, expected_repository_id="")
    _integration_scripts(env, tmp_path)

    def run_cli(policy_path, *arguments):
        return _run_controller_cli(policy_path, *arguments, mountinfo_path=env.mountinfo)

    initialized = run_cli(env.policy_file, "init", "--confirm-empty-target")
    assert initialized.returncode == 0, initialized.stderr
    repository_id = initialized.stdout.strip().splitlines()[-1].rsplit("=", 1)[1]
    env.policy["expected_repository_id"] = repository_id
    write_json(env.policy_file, env.policy)

    first = run_cli(env.policy_file, "backup", "--mode", "complete")
    assert first.returncode == 0, first.stderr
    state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
    prior_complete = state["last_complete_backup"]
    prior_timestamp = state["last_complete_success_timestamp"]
    assert prior_complete is not None and prior_timestamp > 0

    old_creation = int(time.time()) - 100000
    env.snapshot_creation = old_creation
    write_probe_state(env, original_creation=old_creation)

    stale = run_cli(env.policy_file, "backup", "--mode", "complete")
    assert stale.returncode != 0
    assert "snapshot_stale" in stale.stderr
    state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
    assert state["last_complete_backup"] == prior_complete
    assert state["last_complete_success_timestamp"] == prior_timestamp

    resumption_sha = selection_sha256(env.selection_entries)
    resumed = run_cli(
        env.policy_file,
        "backup",
        "--mode",
        "complete",
        "--resume-snapshot-guid",
        env.snapshot_guid,
        "--resume-repository-id",
        repository_id,
        "--resume-selection-sha256",
        resumption_sha,
    )
    assert resumed.returncode == 0, resumed.stderr
    state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
    assert state["last_complete_backup"]["snapshot_id"] != prior_complete["snapshot_id"]
    assert state["last_complete_success_timestamp"] >= prior_timestamp
    receipt_path = env.state_dir / "state" / "receipts" / f"{state['last_complete_backup']['run_id']}.json"
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    receipt = json.loads(receipt_path.read_text())
    assert receipt["resumed_snapshot_continuation"] is True
    assert receipt["resumed_snapshot_guid"] == env.snapshot_guid
    assert receipt["repository_id"] == repository_id
    assert receipt["selection_sha256"] == resumption_sha


@pytest.mark.integration
def test_real_restic_representative_restore_escapes_include_file_patterns_and_hides_filenames(tmp_path):
    if not REAL_RESTIC.is_file():
        pytest.skip("real restic is not installed")
    env = build_environment(tmp_path, expected_repository_id="", selection_entries=("approved_dir",))
    source = env.mount
    special_files = {
        "approved_dir/a [1] *?.txt": "SPECIAL_A_SENTINEL_1f9a",
        "approved_dir/#hash.txt": "SPECIAL_HASH_SENTINEL_2c7b",
        "approved_dir/!bang.txt": "SPECIAL_BANG_SENTINEL_3d6e",
        "approved_dir/dir with spaces/sub [x]/f?.txt": "SPECIAL_NESTED_SENTINEL_4e5f",
    }
    decoy_files = {
        "approved_dir/a 1 x.txt": "DECOY_A_SENTINEL_5a4b",
        "approved_dir/dir with spaces/sub x/fZ.txt": "DECOY_B_SENTINEL_6b3c",
        "approved_dir/decoy/sub x/fa.txt": "DECOY_C_SENTINEL_7c2d",
    }
    for relative, content in {**special_files, **decoy_files}.items():
        write_text(source / relative, content, 0o640)
    scripts = _integration_scripts(env, tmp_path)
    recorded_args = tmp_path / "restic_args.jsonl"
    shim_code = scripts.restic_shim.read_text()
    assert "import os\n" in shim_code
    shim_code = shim_code.replace("import os\n", "import json\nimport os\n", 1)
    record_line = f"Path({str(recorded_args)!r}).open('a', encoding='utf-8').write(json.dumps(args) + '\\n')\n"
    shim_code = shim_code.replace("os.execv(REAL_RESTIC", record_line + "os.execv(REAL_RESTIC", 1)
    write_text(scripts.restic_shim, shim_code, 0o755)

    def run_cli(policy_path, *arguments):
        return _run_controller_cli(policy_path, *arguments, mountinfo_path=env.mountinfo)

    initialized = run_cli(env.policy_file, "init", "--confirm-empty-target")
    assert initialized.returncode == 0, initialized.stderr
    repository_id = initialized.stdout.strip().splitlines()[-1].rsplit("=", 1)[1]
    env.policy["expected_repository_id"] = repository_id
    write_json(env.policy_file, env.policy)
    backed_up = run_cli(env.policy_file, "backup", "--mode", "complete")
    assert backed_up.returncode == 0, backed_up.stderr
    state = json.loads((env.state_dir / "state" / "recovery_state.json").read_text())
    snapshot_id = state["last_complete_backup"]["snapshot_id"]

    manifest = {relative: hashlib.sha256(content.encode()).hexdigest() for relative, content in special_files.items()}
    manifest_file = tmp_path / "special_manifest.json"
    write_json(manifest_file, manifest, 0o600)
    restore_outer = tmp_path / "restore_outer"
    restore_outer.mkdir(mode=0o700)
    restore_outer.chmod(0o700)
    target = restore_outer / "representative_target"
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    verified = run_cli(
        env.policy_file,
        "restore-verify",
        "--snapshot-id",
        snapshot_id,
        "--target",
        str(target),
        "--expected-manifest",
        str(manifest_file),
        "--representative",
    )
    assert verified.returncode == 0, verified.stderr
    restored_files = [path for path in target.rglob("*") if path.is_file()]
    assert {path.relative_to(target).as_posix() for path in restored_files} == set(manifest)
    for relative, content in special_files.items():
        assert (target / relative).read_text() == content
    calls = [json.loads(line) for line in recorded_args.read_text().splitlines()]
    restore_calls = [call for call in calls if "restore" in call and "--include-file" in call]
    assert len(restore_calls) == 1
    restore_args = restore_calls[0]
    assert "--include" not in restore_args
    include_paths = [restore_args[index + 1] for index, argument in enumerate(restore_args) if argument == "--include-file"]
    assert len(include_paths) == 1
    assert include_paths[0].startswith("/")
    assert not Path(include_paths[0]).exists()
    for manifest_name in manifest:
        for call in calls:
            assert all(manifest_name not in argument for argument in call)
    assert list(env.runtime_dir.rglob("include-*")) == []
    assert list(env.state_dir.rglob("include-*")) == []
    receipt_path = next((env.state_dir / "state" / "receipts").glob("restore-*.json"))
    receipt = json.loads(receipt_path.read_text())
    assert receipt["representative_subset"] is True
    assert receipt["verified_file_count"] == len(manifest)


@pytest.mark.integration
def test_local_ansible_check_mode_and_invalid_input_validation(tmp_path):
    if not ANSIBLE_PLAYBOOK.is_file():
        pytest.skip("ansible-playbook is not available in the verification environment")
    env = build_environment(tmp_path / "valid")
    valid_vars = {
        "offsite_backup_hosts": "localhost",
        "services_controller_host": "localhost",
        "offsite_backup_manage": True,
        "offsite_backup_schedule_enabled": False,
        "offsite_backup_action": "",
        "offsite_backup_source_pool": POOL_NAME,
        "offsite_backup_source_pool_guid": POOL_GUID,
        "offsite_backup_source_dataset": DATASET,
        "offsite_backup_source_mountpoint": str(env.mount),
        "offsite_backup_source_pilot_staging_view": str(tmp_path / "staging_pilot"),
        "offsite_backup_source_complete_staging_view": str(tmp_path / "staging_complete"),
        "offsite_backup_repository": REPOSITORY_ENDPOINT,
        "offsite_backup_expected_repository_id": HEX_A,
        "offsite_backup_config_dir": str(tmp_path / "absent_config"),
        "offsite_backup_state_dir": str(tmp_path / "absent_state"),
        "offsite_backup_cache_dir": str(tmp_path / "absent_cache"),
        "offsite_backup_runtime_dir": str(tmp_path / "absent_run"),
        "offsite_backup_script_path": str(tmp_path / "absent_bin" / "offsite-backup"),
        "offsite_backup_restic_path": "/usr/bin/restic",
        "offsite_backup_rclone_path": "/usr/bin/rclone",
        "offsite_backup_zpool_path": "/usr/sbin/zpool",
    }

    ansible_env = _isolated_ansible_environment(tmp_path)

    def run_playbook(variables, tmp_name, tags=None):
        vars_file = tmp_path / f"{tmp_name}.json"
        write_json(vars_file, variables)
        command = [
            str(ANSIBLE_PLAYBOOK),
            "-i",
            "localhost,",
            "-c",
            "local",
            "--check",
            "-e",
            f"@{vars_file}",
            "-e",
            "ansible_become=false",
        ]
        if tags is not None:
            command.extend(["--tags", tags])
        command.append(str(ROOT / "ansible/offsite-backup.yml"))
        return subprocess.run(
            command,
            cwd=ROOT,
            env=ansible_env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    default_vars = {"offsite_backup_hosts": "localhost", "services_controller_host": "localhost"}
    default_run = run_playbook(default_vars, "default_vars")
    assert default_run.returncode == 0, default_run.stdout + default_run.stderr

    enabled_run = run_playbook(valid_vars, "valid_vars")
    assert enabled_run.returncode == 0, enabled_run.stdout + enabled_run.stderr
    for absent in ("absent_config", "absent_state", "absent_cache", "absent_run", "absent_bin"):
        assert not (tmp_path / absent).exists()

    resumed_backup_vars = dict(
        valid_vars,
        offsite_backup_action="backup",
        offsite_backup_resume_snapshot_guid=env.snapshot_guid,
        offsite_backup_resume_repository_id=HEX_A,
        offsite_backup_resume_selection_sha256=selection_sha256(env.selection_entries),
    )
    resumed_run = run_playbook(resumed_backup_vars, "resumed_backup")
    assert resumed_run.returncode == 0, resumed_run.stdout + resumed_run.stderr
    resumed_pilot = run_playbook(
        dict(resumed_backup_vars, offsite_backup_backup_mode="pilot"),
        "resumed_pilot_backup",
    )
    assert resumed_pilot.returncode == 0, resumed_pilot.stdout + resumed_pilot.stderr

    restore_verify_vars = dict(
        valid_vars,
        offsite_backup_action="restore-verify",
        offsite_backup_restore_snapshot_id=HEX_A,
        offsite_backup_restore_target_dir=str(tmp_path / "restore_target"),
        offsite_backup_restore_expected_manifest=str(tmp_path / "manifest.json"),
    )
    restore_empty_live = run_playbook(restore_verify_vars, "restore_verify_empty_live")
    assert restore_empty_live.returncode == 0, restore_empty_live.stdout + restore_empty_live.stderr
    restore_with_live = dict(
        restore_verify_vars,
        offsite_backup_source_live_mountpoint=str(tmp_path / "live_source"),
    )
    restore_live_run = run_playbook(restore_with_live, "restore_verify_live")
    assert restore_live_run.returncode == 0, restore_live_run.stdout + restore_live_run.stderr

    absent_config = tmp_path / "absent_config"
    absent_state = tmp_path / "absent_state"
    invalid_variants = [
        {"offsite_backup_source_pool": "phase1rocky", "offsite_backup_source_dataset": "phase1rocky/data"},
        {"offsite_backup_source_pool_guid": ""},
        {"offsite_backup_repository": "sftp:invalid:/repo"},
        {"offsite_backup_repository": "rclone:gdrive-offsite:offsite/./repo"},
        {"offsite_backup_user": "root"},
        {"offsite_backup_selection_file": str(absent_state / "selection.json")},
        {"offsite_backup_state_dir": str(env.mount / "state")},
        {"offsite_backup_restic_path": "/usr/bin/../bin/restic"},
        {"offsite_backup_rclone_path": "/usr/bin/./rclone"},
        {"offsite_backup_zpool_path": "/usr/sbin/../sbin/zpool"},
        {"offsite_backup_rclone_config_file": str(absent_state) + "/rclone/./rclone.conf"},
        {"offsite_backup_metrics_file": str(absent_state / "metrics" / ".." / "offsite.prom")},
        {"offsite_backup_script_path": str(env.mount / "standalone.txt")},
        {"offsite_backup_script_path": str(absent_state / "offsite-backup")},
        {"offsite_backup_script_path": str(absent_config / "offsite-backup")},
        {"offsite_backup_pilot_selection_file": str(absent_config / "selection.json")},
        {"offsite_backup_cache_dir": str(absent_config / "cache")},
        {"offsite_backup_rclone_dir": str(absent_state / "state")},
        {"offsite_backup_rclone_config_file": str(absent_state / "rclone" / ".." / "rclone.conf")},
        {"offsite_backup_source_view_mode": "writable_snapshot"},
        {"offsite_backup_source_view_mode": "live_dataset"},
        {"offsite_backup_source_pilot_staging_view": str(tmp_path / "staging_complete")},
        {"offsite_backup_source_pilot_staging_view": ""},
        {"offsite_backup_source_pilot_staging_view": str(env.mount)},
        {"offsite_backup_probe_socket": "/run/offsite-backup-probe/../evil.sock"},
        {"offsite_backup_approval_dir": str(env.mount / "approvals")},
        {"offsite_backup_source_snapshot_name_pattern": "offsite-backup-[0-9]{8}T[0-9]{6}Z"},
        {"offsite_backup_source_snapshot_name_pattern": "^[invalid$"},
        {"offsite_backup_source_snapshot_name_pattern": "^offsite\nbackup$"},
        {"offsite_backup_source_snapshot_name_pattern": "^offsite\rbackup$"},
        {"offsite_backup_source_snapshot_max_retention_age_seconds": 300},
        {"offsite_backup_source_live_mountpoint": str(env.mount)},
        {
            "offsite_backup_lock_dir": str(absent_state),
            "offsite_backup_lock_file": str(absent_state / "operation.lock"),
        },
        {"offsite_backup_source_capacity_check_interval_seconds": -1},
        {"offsite_backup_source_capacity_check_interval_seconds": 86401},
        {"offsite_backup_source_capacity_check_interval_seconds": True},
        {"offsite_backup_source_capacity_check_interval_seconds": "900"},
        {"offsite_backup_stop_timeout_seconds": 44},
        {"offsite_backup_stop_timeout_seconds": 301},
        {"offsite_backup_stop_timeout_seconds": True},
        {"offsite_backup_stop_timeout_seconds": "60"},
        {"offsite_backup_resume_snapshot_guid": env.snapshot_guid},
        {
            "offsite_backup_resume_snapshot_guid": env.snapshot_guid,
            "offsite_backup_resume_repository_id": HEX_A,
            "offsite_backup_resume_selection_sha256": selection_sha256(env.selection_entries),
        },
        {
            "offsite_backup_action": "backup",
            "offsite_backup_resume_snapshot_guid": env.snapshot_guid,
            "offsite_backup_resume_repository_id": HEX_B,
            "offsite_backup_resume_selection_sha256": selection_sha256(env.selection_entries),
        },
        {
            "offsite_backup_action": "backup",
            "offsite_backup_resume_snapshot_guid": "not-a-guid",
            "offsite_backup_resume_repository_id": HEX_A,
            "offsite_backup_resume_selection_sha256": selection_sha256(env.selection_entries),
        },
        {
            "offsite_backup_action": "backup",
            "offsite_backup_resume_snapshot_guid": env.snapshot_guid,
            "offsite_backup_resume_repository_id": HEX_A,
            "offsite_backup_resume_selection_sha256": HEX_C.upper(),
        },
        {
            "offsite_backup_action": "backup",
            "offsite_backup_source_view_mode": "live_dataset",
            "offsite_backup_resume_snapshot_guid": env.snapshot_guid,
            "offsite_backup_resume_repository_id": HEX_A,
            "offsite_backup_resume_selection_sha256": selection_sha256(env.selection_entries),
        },
        {
            "offsite_backup_action": "backup",
            "offsite_backup_manage": False,
            "offsite_backup_resume_snapshot_guid": env.snapshot_guid,
            "offsite_backup_resume_repository_id": HEX_A,
            "offsite_backup_resume_selection_sha256": selection_sha256(env.selection_entries),
        },
    ]
    for index, overrides in enumerate(invalid_variants):
        invalid = dict(valid_vars, **overrides)
        result = run_playbook(invalid, f"invalid_vars_{index}")
        assert result.returncode != 0, result.stdout + result.stderr
        combined = _normalized_output(result)
        assert "Validate off-site backup" in combined

    tagged_invalid = dict(
        valid_vars,
        offsite_backup_source_pool="phase1rocky",
        offsite_backup_source_dataset="phase1rocky/data",
    )
    tagged_result = run_playbook(tagged_invalid, "tagged_invalid", tags="offsite_backup_setup")
    assert tagged_result.returncode != 0, tagged_result.stdout + tagged_result.stderr
    assert "Validate off-site backup" in _normalized_output(tagged_result)


@pytest.mark.integration
def test_real_ansible_apply_plan_policy_and_repository_use_real_lf(tmp_path):
    if not ANSIBLE_PLAYBOOK.is_file():
        pytest.skip("ansible-playbook is not available in the verification environment")
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    plan_task = task_named(setup_tasks, "Build off-site backup configuration apply plan")
    assert plan_task["vars"]["offsite_backup_lf"] == "\n"
    assert "offsite_backup_lf" in plan_task["ansible.builtin.set_fact"]["offsite_backup_apply_plan"]
    config_dir = tmp_path / "config"
    generation_bin = config_dir / "generations" / GENERATION / "bin"
    write_text(generation_bin / "offsite-backup", "#!/usr/bin/python3\n", 0o755)
    write_text(generation_bin / "offsite-backup-probe", "#!/usr/bin/python3\n", 0o755)
    (config_dir / "current").symlink_to(f"generations/{GENERATION}")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_dir = tmp_path / "state"
    lock_dir = tmp_path / "lock"
    variables = yaml.safe_load(DEFAULTS.read_text())
    variables.pop("offsite_backup_policy_generation", None)
    variables.update(
        {
            "offsite_backup_config_dir": str(config_dir),
            "offsite_backup_script_path": str(bin_dir / "offsite-backup"),
            "offsite_backup_probe_script_path": str(bin_dir / "offsite-backup-probe"),
            "offsite_backup_policy_generation": GENERATION,
            "offsite_backup_state_dir": str(state_dir),
            "offsite_backup_cache_dir": str(tmp_path / "cache"),
            "offsite_backup_runtime_dir": str(tmp_path / "run"),
            "offsite_backup_lock_dir": str(lock_dir),
            "offsite_backup_lock_file": str(lock_dir / "operation.lock"),
            "offsite_backup_rclone_config_file": str(config_dir / "rclone.conf"),
            "offsite_backup_selection_file": str(config_dir / "selection.json"),
            "offsite_backup_pilot_selection_file": str(config_dir / "pilot-selection.json"),
            "offsite_backup_metrics_file": str(tmp_path / "metrics" / "offsite.prom"),
            "offsite_backup_group_gid": os.getgid(),
            "offsite_backup_user_uid": os.getuid(),
            "offsite_backup_repository": REPOSITORY_ENDPOINT,
            "offsite_backup_expected_repository_id": HEX_A,
            "offsite_backup_source_pool": POOL_NAME,
            "offsite_backup_source_pool_guid": POOL_GUID,
            "offsite_backup_source_dataset": DATASET,
            "offsite_backup_source_mountpoint": "/srv/synthetic-source",
            "offsite_backup_source_live_mountpoint": "/srv/synthetic-live",
            "offsite_backup_source_pilot_staging_view": "/srv/staging/pilot",
            "offsite_backup_source_complete_staging_view": "/srv/staging/complete",
            "offsite_backup_probe_uid": 424,
            "offsite_backup_probe_group_gid": os.getgid(),
            "offsite_backup_resolved_password": "SYNTHETIC_PASSWORD",
            "offsite_backup_host_selection_content": json.dumps({"version": 1, "entries": ["approved_dir"]}) + "\n",
            "offsite_backup_host_pilot_selection_content": json.dumps({"version": 1, "entries": ["standalone.txt"]}) + "\n",
            "offsite_backup_rclone_config_stat": {"stat": {"exists": True}},
            "offsite_backup_rclone_reseed_config": False,
            "offsite_backup_selection_source": "host_file",
            "offsite_backup_pilot_selection_source": "host_file",
            "role_path": str(ROLE),
        }
    )
    plan_output = tmp_path / "rendered_apply_plan.json"
    playbook = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            "tasks": [
                {
                    "name": "Evaluate actual apply plan expressions",
                    "vars": plan_task["vars"],
                    "ansible.builtin.set_fact": {
                        "offsite_backup_apply_plan": plan_task["ansible.builtin.set_fact"]["offsite_backup_apply_plan"],
                    },
                },
                {
                    "name": "Write rendered apply plan",
                    "ansible.builtin.copy": {
                        "dest": str(plan_output),
                        "content": "{{ offsite_backup_apply_plan | to_json }}",
                        "mode": "0600",
                    },
                },
                *[
                    task_named(setup_tasks, name)
                    for name in (
                        "Link off-site backup controller into the active configuration generation",
                        "Link off-site backup metadata probe into the active configuration generation",
                        "Inspect off-site backup executable generation links",
                        "Verify off-site backup executable links target the active generation",
                    )
                ],
            ],
        }
    ]
    playbook_file = tmp_path / "apply_plan_playbook.yml"
    playbook_file.write_text(yaml.safe_dump(playbook, sort_keys=False))
    vars_file = tmp_path / "apply_plan_vars.json"
    write_json(vars_file, variables)
    result = subprocess.run(
        [
            str(ANSIBLE_PLAYBOOK),
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            f"@{vars_file}",
            str(playbook_file),
        ],
        cwd=ROOT,
        env=_isolated_ansible_environment(tmp_path / "ae"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (bin_dir / "offsite-backup").resolve() == generation_bin / "offsite-backup"
    assert (bin_dir / "offsite-backup-probe").resolve() == generation_bin / "offsite-backup-probe"
    plan = json.loads(plan_output.read_text())
    assert plan["schema_version"] == 3
    assert plan["config_root"] == str(config_dir)
    assert plan["probe_gid"] == os.getgid()
    generation_files = {entry["path"]: entry["content"] for entry in plan["generation_files"]}
    policy_content = generation_files["policy.json"]
    repository_content = generation_files["repository"]
    assert policy_content.endswith("\n")
    assert not policy_content.endswith("\\n")
    assert "\\n" not in policy_content
    assert repository_content == REPOSITORY_ENDPOINT + "\n"
    assert not repository_content.endswith("\\n")
    assert "\\n" not in repository_content
    parsed_policy = json.loads(policy_content)
    assert parsed_policy["schema_version"] == 1
    assert "policy_generation" not in parsed_policy
    assert parsed_policy["source"]["capacity_check_interval_seconds"] == 900
    assert parsed_policy["repository_file"] == str(config_dir / "current/repository")
    assert parsed_policy["source"]["staging_views"] == {
        "pilot": "/srv/staging/pilot",
        "complete": "/srv/staging/complete",
    }
    assert parsed_policy["approval_dir"] == str(config_dir / "approvals")
    assert parsed_policy["probe_uid"] == 424
    assert json.loads(generation_files["selection.json"])["entries"] == ["approved_dir"]
    assert json.loads(generation_files["pilot-selection.json"])["entries"] == ["standalone.txt"]
    assert "bin/offsite-backup" in generation_files
    assert "bin/offsite-backup-probe" in generation_files
    assert "bin/offsite_backup_security.py" in generation_files
    assert "probe.json" not in generation_files
    direct_paths = {entry["path"] for entry in plan["files"]}
    assert str(config_dir / "rclone.conf") in direct_paths
    assert str(tmp_path / "absent_bin" / "offsite-backup") not in direct_paths


@pytest.mark.integration
def test_real_ansible_rclone_validation_rejects_real_newlines_and_accepts_single_line(tmp_path):
    if not ANSIBLE_PLAYBOOK.is_file():
        pytest.skip("ansible-playbook is not available in the verification environment")
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    validation_task = task_named(setup_tasks, "Validate resolved rclone credentials")
    assert validation_task["vars"]["offsite_backup_lf"] == "\n"
    assert validation_task["vars"]["offsite_backup_cr"] == "\r"
    generated_task = {
        "name": validation_task["name"],
        "vars": validation_task["vars"],
        "ansible.builtin.assert": validation_task["ansible.builtin.assert"],
    }
    playbook = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            "tasks": [generated_task],
        }
    ]
    playbook_file = tmp_path / "rclone_validation_playbook.yml"
    playbook_file.write_text(yaml.safe_dump(playbook, sort_keys=False))
    base_vars = {
        "offsite_backup_resolved_rclone_client_id": "SYNTHETIC_CLIENT_ID",
        "offsite_backup_resolved_rclone_client_secret": "SYNTHETIC_CLIENT_SECRET",
        "offsite_backup_resolved_rclone_token": "SYNTHETIC_TOKEN",
    }
    cases = [
        (
            "lf",
            dict(base_vars, offsite_backup_resolved_rclone_client_id="abc\ndef"),
            False,
        ),
        (
            "cr",
            dict(base_vars, offsite_backup_resolved_rclone_token="abc\rdef"),
            False,
        ),
        ("single_line", base_vars, True),
    ]
    ansible_env = _isolated_ansible_environment(tmp_path / "ae")
    for name, variables, expected_success in cases:
        vars_file = tmp_path / f"rclone_validation_{name}.json"
        write_json(vars_file, variables)
        result = subprocess.run(
            [
                str(ANSIBLE_PLAYBOOK),
                "-i",
                "localhost,",
                "-c",
                "local",
                "-e",
                f"@{vars_file}",
                str(playbook_file),
            ],
            cwd=ROOT,
            env=ansible_env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        combined = _normalized_output(result)
        if expected_success:
            assert result.returncode == 0, combined
        else:
            assert result.returncode != 0, combined
            assert "Off-site backup rclone credential resolution returned an empty or invalid value." in combined


@pytest.mark.integration
def test_ansible_routine_rerun_preserves_refreshed_rclone_token(tmp_path):
    root = tmp_path / "ob-preserve"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    try:
        state = root / "state"
        config_dir = root / "config"
        lock_dir = root / "lock"
        bin_dir = root / "bin"
        for directory, mode in (
            (state, 0o700),
            (state / "state", 0o700),
            (state / "state" / "receipts", 0o700),
            (state / "rclone", 0o700),
            (config_dir, 0o750),
            (lock_dir, 0o750),
            (bin_dir, 0o755),
        ):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(mode)
        lock_file = lock_dir / "operation.lock"
        write_text(lock_file, "", 0o660)
        rclone_config = state / "rclone" / "rclone.conf"
        refreshed_content = '[gdrive-offsite]\ntype = drive\ntoken = {"access_token":"REFRESHED_OAUTH_TOKEN_SENTINEL"}\n'
        write_text(rclone_config, refreshed_content, 0o600)
        uid, gid = os.getuid(), os.getgid()
        new_content = (
            f"[{REMOTE_NAME}]\ntype = drive\n"
            "client_id = NEW_CLIENT_ID_SENTINEL\n"
            "client_secret = NEW_CLIENT_SECRET_SENTINEL\n"
            'token = {"access_token":"NEW_OAUTH_TOKEN_SENTINEL"}\n'
        )

        def run_helper(reseed):
            plan = {
                "schema_version": 3,
                "lock_file": str(lock_file),
                "state_dir": str(state),
                "config_root": str(config_dir),
                "probe_gid": gid,
                "generation_files": [
                    {
                        "path": "policy.json",
                        "content": json.dumps(_helper_policy()) + "\n",
                        "uid": uid,
                        "gid": gid,
                        "mode": "0640",
                    },
                    {
                        "path": "repository",
                        "content": REPOSITORY_ENDPOINT + "\n",
                        "uid": uid,
                        "gid": gid,
                        "mode": "0640",
                    },
                ],
                "files": [
                    {
                        "path": str(rclone_config),
                        "content": new_content,
                        "uid": uid,
                        "gid": gid,
                        "mode": "0600",
                        "privileged": False,
                        "only_if_absent_or_reseed": True,
                        "reseed": reseed,
                    },
                    {
                        "path": str(bin_dir / "offsite-backup"),
                        "content": "#!/usr/bin/python3\n",
                        "uid": uid,
                        "gid": gid,
                        "mode": "0755",
                        "privileged": True,
                    },
                ],
            }
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            result = subprocess.run(
                [sys.executable, str(APPLY_HELPER)],
                input=json.dumps(plan),
                capture_output=True,
                text=True,
                timeout=60,
                env=env,
                check=False,
            )
            return result

        rerun = run_helper(False)
        assert rerun.returncode == 0, rerun.stderr
        rerun_summary = json.loads(rerun.stdout)
        assert rerun_summary["changed"] is True
        generation_id = rerun_summary["generation"]
        assert len(generation_id) == 64 and all(ch in "0123456789abcdef" for ch in generation_id)
        assert rclone_config.read_text() == refreshed_content
        assert stat.S_IMODE(rclone_config.stat().st_mode) == 0o600
        assert "REFRESHED_OAUTH_TOKEN_SENTINEL" in rclone_config.read_text()
        assert "NEW_CLIENT_ID_SENTINEL" not in rclone_config.read_text()
        for sentinel in ("NEW_CLIENT_ID_SENTINEL", "NEW_CLIENT_SECRET_SENTINEL", "NEW_OAUTH_TOKEN_SENTINEL", str(config_dir)):
            assert sentinel not in rerun.stdout

        again = run_helper(False)
        assert again.returncode == 0
        again_summary = json.loads(again.stdout)
        assert again_summary["changed"] is False
        assert again_summary["updated_count"] == 0
        assert again_summary["generation"] == generation_id

        reseeded = run_helper(True)
        assert reseeded.returncode == 0, reseeded.stderr
        content = rclone_config.read_text()
        assert "NEW_CLIENT_ID_SENTINEL" in content
        assert "NEW_CLIENT_SECRET_SENTINEL" in content
        assert "NEW_OAUTH_TOKEN_SENTINEL" in content
        assert "REFRESHED_OAUTH_TOKEN_SENTINEL" not in content
        assert stat.S_IMODE(rclone_config.stat().st_mode) == 0o600
        assert str(rclone_config) not in reseeded.stdout
    finally:
        shutil.rmtree(root)


@pytest.mark.integration
def test_execute_real_child_graceful_sigterm_and_kill_after_grace(tmp_path, controller, monkeypatch):
    graceful_script = tmp_path / "graceful_child.py"
    graceful_marker = tmp_path / "graceful.marker"
    graceful_script.write_text(
        "import pathlib, signal, sys, time\n"
        "def handler(_signum, _frame):\n"
        "    pathlib.Path(sys.argv[1]).write_text('terminated')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, handler)\n"
        "time.sleep(30)\n"
    )
    ignore_script = tmp_path / "ignore_child.py"
    ignore_marker = tmp_path / "ignore.marker"
    ignore_script.write_text(
        "import pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_: None)\n"
        f"pathlib.Path({str(ignore_marker)!r}).write_text('started')\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(controller, "GRACEFUL_STOP_TIMEOUT_SECONDS", 1)
    start = time.monotonic()
    with pytest.raises(controller.CommandTimeout):
        controller.execute([sys.executable, str(graceful_script), str(graceful_marker)], timeout=0.4)
    assert graceful_marker.exists()
    assert time.monotonic() - start < 5
    with pytest.raises(controller.CommandTimeout):
        controller.execute([sys.executable, str(ignore_script), str(ignore_marker)], timeout=0.4)
    assert ignore_marker.exists()
    assert time.monotonic() - start < 8


@pytest.mark.integration
def test_execute_kills_stdout_holding_grandchild_and_does_not_hang(tmp_path, controller, monkeypatch):
    grandchild_marker = tmp_path / "grandchild.pid"
    parent_script = tmp_path / "parent_with_grandchild.py"
    parent_script.write_text(
        "import pathlib, signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, lambda *_: None)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pathlib.Path({str(grandchild_marker)!r}).write_text(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    monkeypatch.setattr(controller, "GRACEFUL_STOP_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(controller, "DESCENDANT_STOP_TIMEOUT_SECONDS", 2)
    start = time.monotonic()
    with pytest.raises(controller.CommandTimeout):
        controller.execute([sys.executable, str(parent_script)], timeout=0.4)
    elapsed = time.monotonic() - start
    assert elapsed < 8
    assert grandchild_marker.exists()
    grandchild_pid = int(grandchild_marker.read_text())
    deadline = time.monotonic() + 3
    while True:
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            break
        if time.monotonic() >= deadline:
            pytest.fail(f"grandchild process {grandchild_pid} survived timeout cleanup")
        time.sleep(0.05)


@pytest.mark.integration
def test_controller_mid_backup_capacity_watchdog_stops_active_backup_and_cleans_up(tmp_path, controller):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    bin_dir = tmp_path / "watchdog_bin"
    bin_dir.mkdir(mode=0o755)
    started_marker = tmp_path / "backup.started"
    terminated_marker = tmp_path / "backup.terminated"
    restic_script = bin_dir / "restic"
    restic_code = f"""#!{sys.executable}
import json
import pathlib
import signal
import sys
import time
args = sys.argv[1:]
if "cat" in args and "config" in args:
    print(json.dumps({{"id": {HEX_A!r}}}))
    raise SystemExit(0)
if "backup" in args:
    def terminate(_signum, _frame):
        pathlib.Path({str(terminated_marker)!r}).write_text("terminated")
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, terminate)
    pathlib.Path({str(started_marker)!r}).write_text("started")
    while True:
        time.sleep(0.2)
raise SystemExit(0)
"""
    write_text(restic_script, restic_code, 0o755)
    env.policy["restic_path"] = str(restic_script)
    env.policy["source"]["capacity_check_interval_seconds"] = 1
    env.policy["backup_timeout_seconds"] = 300
    write_json(env.policy_file, env.policy)
    start_fake_probe_server(env)
    launcher = _controller_launcher_code(
        env.policy_file,
        ["backup", "--mode", "complete"],
        mountinfo_path=env.mountinfo,
        runtime_paths=_controller_runtime_paths(env.root),
    )
    environment = dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE="1",
        OFFSITE_BACKUP_POLICY_GENERATION=GENERATION,
    )
    start = time.monotonic()
    process = subprocess.Popen(
        [sys.executable, "-c", launcher],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    try:
        deadline = time.monotonic() + 10
        while not started_marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                pytest.fail(f"controller exited before backup started: {stdout}\n{stderr}")
            time.sleep(0.05)
        assert started_marker.exists()
        write_probe_state(env, capacity=85)
        stdout, stderr = process.communicate(timeout=20)
        assert process.returncode != 0, stdout + stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    elapsed = time.monotonic() - start
    assert "pool_capacity_exceeded" in stderr
    assert elapsed < 15
    assert terminated_marker.exists()
    calls = json.loads((env.root / "probe_calls.json").read_text())
    assert calls.get("pool_status", 0) >= 2
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["in_progress"]["backup"] == 0
    assert list(env.runtime_dir.glob("paths-*")) == []
    assert list(env.runtime_dir.glob("include-*")) == []
    lock_path = controller._operation_lock_path(env.policy)
    descriptor = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


@pytest.mark.integration
def test_stalled_observation_leaves_active_upload_its_reserved_shutdown_time(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    env.policy["source"]["capacity_check_interval_seconds"] = 1
    grace = 1.3
    descendant_grace = 0.2
    monkeypatch.setattr(controller, "GRACEFUL_STOP_TIMEOUT_SECONDS", grace)
    monkeypatch.setattr(controller, "DESCENDANT_STOP_TIMEOUT_SECONDS", descendant_grace)
    observing = threading.Event()
    release_observer = threading.Event()
    observer_done = threading.Event()
    verify = controller.verify_source_identity

    def stall_observation(policy, **kwargs):
        if kwargs["stage"] != "monitor":
            return verify(policy, **kwargs)
        observing.set()
        try:
            release_observer.wait(timeout=6)
            return verify(policy, **kwargs)
        finally:
            observer_done.set()

    monkeypatch.setattr(controller, "verify_source_identity", stall_observation)
    restic = tmp_path / "restic"
    writes = tmp_path / "upload-writes"
    ended = tmp_path / "upload-end"
    tags = tmp_path / "tagged"
    write_text(
        restic,
        f"""#!{sys.executable}
import json
from pathlib import Path
import signal
import sys
import time

args = sys.argv[1:]
if "cat" in args and "config" in args:
    print(json.dumps({{"id": {HEX_A!r}}}))
    raise SystemExit(0)
if "tag" in args:
    Path({str(tags)!r}).touch()
    raise SystemExit(0)
if "backup" not in args:
    raise SystemExit(1)

def terminate(_signum, _frame):
    received = time.time()
    time.sleep(0.4)
    Path({str(ended)!r}).write_text(json.dumps([received, time.time()]))
    raise SystemExit(143)

signal.signal(signal.SIGTERM, terminate)
with Path({str(writes)!r}).open("w", buffering=1) as stream:
    while True:
        print(time.time(), file=stream)
        time.sleep(0.05)
""",
        0o700,
    )
    env.policy["restic_path"] = str(restic)
    issued = int(time.time())
    expires = issued + 4
    write_approval(env, "complete", entries=env.selection_entries, issued_at=issued - 60, expires_at=expires)
    try:
        with pytest.raises(controller.BackupError) as error:
            controller.backup(env.policy, "complete")
        assert observing.is_set()
        assert not observer_done.is_set()
        assert error.value.code == "approval_stale"
        received, finished = json.loads(ended.read_text())
        cutoff = expires - grace - descendant_grace
        assert cutoff - 0.25 <= received <= cutoff + 0.25
        assert 0.35 <= finished - received < grace
        assert finished < expires
        upload_writes = [float(value) for value in writes.read_text().splitlines()]
        assert len(upload_writes) > 10
        assert upload_writes[-1] <= received
        assert not tags.exists()
        assert not list(env.runtime_dir.glob("paths-*"))
        state = read_recovery_state(controller, env)
        assert state["last_complete_backup"] == prior["last_complete_backup"]
        assert state["operation_failed"]["backup"] == 1
        assert state["in_progress"]["backup"] == 0
        with controller.operation_lock(env.policy):
            pass
    finally:
        release_observer.set()
        if observing.is_set():
            assert observer_done.wait(5)


@pytest.mark.integration
def test_controller_sigterm_during_active_backup_cleans_up_state_paths_and_lock(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    bin_dir = tmp_path / "live_bin"
    bin_dir.mkdir(mode=0o755)
    marker = tmp_path / "backup.started"
    restic_script = bin_dir / "restic"
    write_text(
        restic_script,
        f"#!{sys.executable}\n"
        "import json, pathlib, sys, time\n"
        "args = sys.argv[1:]\n"
        "if 'cat' in args and 'config' in args:\n"
        f"    print(json.dumps({{'id': {HEX_A!r}}}))\n"
        "    raise SystemExit(0)\n"
        "if 'backup' in args:\n"
        f"    pathlib.Path({str(marker)!r}).write_text('started')\n"
        "    time.sleep(30)\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(0)\n",
        0o755,
    )
    env.policy["restic_path"] = str(restic_script)
    write_json(env.policy_file, env.policy)
    start_fake_probe_server(env)
    launcher = _controller_launcher_code(
        env.policy_file,
        ["backup", "--mode", "complete"],
        mountinfo_path=env.mountinfo,
        runtime_paths=_controller_runtime_paths(env.root),
    )
    environment = dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE="1",
        OFFSITE_BACKUP_POLICY_GENERATION=GENERATION,
    )
    process = subprocess.Popen(
        [sys.executable, "-c", launcher],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                pytest.fail(f"controller exited before backup started: {stdout}\n{stderr}")
            time.sleep(0.05)
        assert marker.exists()
        assert list(env.runtime_dir.glob("paths-*"))
        os.kill(process.pid, signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=15)
        assert process.returncode != 0, stdout + stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert list(env.runtime_dir.glob("paths-*")) == []
    lock_path = controller._operation_lock_path(env.policy)
    descriptor = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


@pytest.mark.integration
def test_probe_ioctl_allowlist_denies_mutating_requests_and_allows_metadata(tmp_path):
    script = tmp_path / "ioctl_probe.py"
    script.write_text(
        "import ctypes, errno, importlib.util, os, sys\n"
        f"spec = importlib.util.spec_from_file_location('probe', {str(ROLE / 'files/offsite-backup-probe.py')!r})\n"
        "probe = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(probe)\n"
        "probe.apply_ioctl_allowlist()\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "libc.ioctl.restype = ctypes.c_int\n"
        "fd = os.open('/dev/null', os.O_RDONLY)\n"
        "results = {}\n"
        "for name, request in [('pool_stats', 0x5a05), ('pool_sync', 0x5a47), ('destroy', 0x5a18), ('send', 0x5a1c)]:\n"
        "    ctypes.set_errno(0)\n"
        "    rc = libc.ioctl(fd, request, 0)\n"
        "    results[name] = (rc, ctypes.get_errno())\n"
        "os.close(fd)\n"
        "print(results)\n"
    )
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=30,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    results = eval(result.stdout.strip())
    assert results["pool_stats"][0] == -1
    assert results["pool_stats"][1] == errno.ENOTTY
    for denied in ("pool_sync", "destroy", "send"):
        assert results[denied][0] == -1
        assert results[denied][1] == errno.EPERM


@pytest.mark.integration
def test_apply_config_helper_lock_contention_blocks_all_writes(tmp_path):
    workspace = _helper_workspace(tmp_path)
    plan = _helper_plan(workspace)
    lock_path = workspace.lock_file
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        result = subprocess.run(
            [sys.executable, str(APPLY_HELPER)],
            input=json.dumps(plan),
            capture_output=True,
            text=True,
            timeout=60,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            check=False,
        )
        assert result.returncode == 1
        assert result.stdout == ""
        assert "active off-site backup operation holds host lock; refusing configuration update" in result.stderr
        assert not (workspace.config / "current").exists()
        assert not (workspace.config / "generations").exists()
        assert not (workspace.state / "rclone" / "rclone.conf").exists()
        assert not (workspace.bin_dir / "offsite-backup").exists()
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
    unlocked = subprocess.run(
        [sys.executable, str(APPLY_HELPER)],
        input=json.dumps(plan),
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=False,
    )
    assert unlocked.returncode == 0, unlocked.stderr
    unlocked_summary = json.loads(unlocked.stdout)
    assert unlocked_summary["changed"] is True
    assert unlocked_summary["updated_count"] == 2
    assert len(unlocked_summary["generation"]) == 64
    assert all(ch in "0123456789abcdef" for ch in unlocked_summary["generation"])


@pytest.mark.integration
def test_apply_config_helper_real_symlink_refusal_and_reseed_flow(tmp_path):
    workspace = _helper_workspace(tmp_path)
    outside = tmp_path / "outside_target"
    write_text(outside, "OUTSIDE\n", 0o600)
    workspace.config.rmdir()
    real_config = tmp_path / "real_config"
    real_config.mkdir(mode=0o750)
    workspace.config.symlink_to(real_config, target_is_directory=True)
    result = subprocess.run(
        [sys.executable, str(APPLY_HELPER)],
        input=json.dumps(_helper_plan(workspace)),
        capture_output=True,
        text=True,
        timeout=60,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=False,
    )
    assert result.returncode == 1
    assert "symlink" in result.stderr.lower()
    assert not (real_config / "current").exists()
    assert not (real_config / "generations").exists()
    assert outside.read_text() == "OUTSIDE\n"


def test_probe_metadata_view_is_secret_blind_and_identities_are_separated(tmp_path, monkeypatch):
    probe = load_probe_module()
    helper = load_apply_helper()
    env = build_environment(tmp_path)
    probe_path = write_generation_bundle(env.config_dir, env.policy, GENERATION).parent / "probe.json"
    generation_dir = probe_path.parent
    for secret_name in ("policy.json", "repository", "repository.password", "selection.json", "pilot-selection.json"):
        secret_path = generation_dir / secret_name
        assert secret_path.exists()
        secret_path.chmod(0o000)
    try:
        metadata, generation = probe._load_current_policy(probe_path)
        assert generation == GENERATION
        assert metadata["probe_uid"] != metadata["worker_uid"]
        assert "repository_file" not in metadata
        assert "password_file" not in metadata
        assert "selection_file" not in metadata
        with pytest.raises(probe.ProbeError):
            probe._load_current_policy(generation_dir / "policy.json")
    finally:
        for secret_name in ("policy.json", "repository", "repository.password", "selection.json", "pilot-selection.json"):
            (generation_dir / secret_name).chmod(0o640)

    # Probe metadata generation refuses equal UIDs.
    equal_uid_policy = copy.deepcopy(env.policy)
    equal_uid_policy["probe_uid"] = equal_uid_policy["worker_uid"]
    with pytest.raises(helper.ApplyError):
        helper._probe_metadata_from_policy(equal_uid_policy)
    equal_root = tmp_path / "equal_uid_config"
    equal_probe_path = write_generation_bundle(equal_root, equal_uid_policy, GENERATION).parent / "probe.json"
    with pytest.raises(probe.ProbeError):
        probe._load_current_policy(equal_probe_path)
    controller = load_controller()
    with pytest.raises(controller.BackupError) as error:
        controller.validate_policy(equal_uid_policy)
    assert error.value.code == "invalid_policy"

    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    worker_user_task = task_named(setup_tasks, "Ensure off-site backup system user exists")
    probe_user_task = task_named(setup_tasks, "Ensure off-site backup probe system user exists")
    assert worker_user_task["ansible.builtin.user"]["groups"] == ["{{ offsite_backup_probe_group }}"]
    assert probe_user_task["ansible.builtin.user"]["groups"] == []
    assert probe_user_task["ansible.builtin.user"]["group"] == "{{ offsite_backup_probe_group }}"
    config_dir_task = task_named(setup_tasks, "Create immutable off-site backup configuration directory")
    assert config_dir_task["ansible.builtin.file"]["mode"] == "0755"
    assert config_dir_task["ansible.builtin.file"]["group"] == "root"
    approval_dir_task = task_named(setup_tasks, "Create root-owned off-site backup approval directory")
    assert approval_dir_task["ansible.builtin.file"]["group"] == "{{ offsite_backup_probe_group }}"
    plan_task = task_named(setup_tasks, "Build off-site backup configuration apply plan")
    plan_text = plan_task["ansible.builtin.set_fact"]["offsite_backup_apply_plan"]
    for secret_path in (
        "'path': 'repository'",
        "'path': 'repository.password'",
        "'path': 'selection.json'",
        "'path': 'pilot-selection.json'",
        "'path': 'policy.json'",
    ):
        position = plan_text.index(secret_path)
        snippet = plan_text[position : position + 250]
        assert "'gid': offsite_backup_group_gid | int" in snippet
    assert "'probe_gid': offsite_backup_probe_group_gid | int" in plan_text
    assert "offsite_backup_probe_uid | int" in plan_task["vars"]["offsite_backup_policy_base"]


def test_cil_policy_structure_is_balanced_scoped_and_free_of_invalid_constructs():
    source = (ROLE / "files/offsite_backup.cil").read_text()
    depth = 0
    for ch in source:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            assert depth >= 0
    assert depth == 0
    assert "typeattributeset chr_file" not in source
    assert "(type shadow_t)" not in source
    for line in source.splitlines():
        if "(allow " in line and "(process" in line:
            assert " exec " not in line
            assert " exec)" not in line
    assert "(allow offsite_backup_probe_t init_t (unix_stream_socket (read write getattr ioctl shutdown)))" in source
    assert "(allow offsite_backup_worker_t init_t (unix_stream_socket (connectto read write getattr ioctl shutdown)))" in source
    assert "(allow init_t offsite_backup_probe_t (fd (use)))" in source
    assert "(allow init_t offsite_backup_probe_t (process (transition" in source
    assert "(allow offsite_backup_worker_t offsite_backup_code_t (file (execute execute_no_trans entrypoint" in source
    assert "(allow offsite_backup_worker_t offsite_backup_config_t (lnk_file (read getattr open)))" in source
    assert "(allow offsite_backup_probe_t offsite_backup_config_t (lnk_file (read getattr open)))" in source
    assert "(neverallow offsite_backup_probe_t shadow_t" in source
    assert "(neverallow offsite_backup_probe_t offsite_backup_config_t (file (read open)))" in source
    setup_source = SETUP_TASKS.read_text()
    assert "/dev/zfs" not in setup_source
    setup_tasks = yaml.safe_load(setup_source)
    stat_task = next(task for task in setup_tasks if task.get("name") == "Inspect SELinux relabel targets for off-site backups")
    loop_items = "\n".join(str(item) for item in stat_task["loop"])
    assert "source_pilot_staging_view" not in loop_items
    assert "source_complete_staging_view" not in loop_items
    assert "setype: offsite_backup_staging_t" not in setup_source
    assert "setype: offsite_backup_zfs_device_t" not in setup_source


def test_cil_ast_uses_reviewed_rocky_types_bounded_security_access_and_system_r():
    source = (ROLE / "files/offsite_backup.cil").read_text()

    def strip_comments(text):
        return "\n".join(line.split(";", 1)[0] for line in text.splitlines())

    uncommented_source = strip_comments(source)
    assert '"' not in uncommented_source

    def tokenize(text):
        return re.findall(r"\(|\)|[^\s()]+", text)

    tokens = tokenize(uncommented_source)
    position = 0

    def parse_expression():
        nonlocal position
        assert position < len(tokens)
        token = tokens[position]
        position += 1
        if token == "(":
            items = []
            while True:
                assert position < len(tokens), "unbalanced CIL S-expression"
                if tokens[position] == ")":
                    position += 1
                    return items
                items.append(parse_expression())
        assert token != ")", "unexpected closing parenthesis in CIL"
        return token

    expressions = []
    while position < len(tokens):
        expressions.append(parse_expression())
    identifiers = set()

    def collect_identifiers(node):
        if isinstance(node, str):
            identifiers.add(node)
        else:
            for child in node:
                collect_identifiers(child)

    collect_identifiers(expressions)
    assert "selinuxfs_t" not in source
    assert "selinuxfs_t" not in identifiers
    assert "unlabeled_t" not in source
    assert "unlabeled_t" not in identifiers
    assert "security_t" in identifiers

    declared_types = {
        expression[1] for expression in expressions if isinstance(expression, list) and len(expression) == 2 and expression[0] == "type"
    }
    declared_attributes = {
        expression[1]
        for expression in expressions
        if isinstance(expression, list) and len(expression) == 2 and expression[0] == "typeattribute"
    }
    assert not declared_attributes
    type_references = set()
    referenced_attributes = set()
    roletypes = set()
    security_rules = {"offsite_backup_worker_t": {}, "offsite_backup_probe_t": {}}
    security_class_grants = {"offsite_backup_worker_t": [], "offsite_backup_probe_t": []}
    allow_rules = {}

    def add_permissions(target, class_name, permissions_node):
        assert isinstance(permissions_node, list)
        assert all(isinstance(permission, str) for permission in permissions_node)
        target.setdefault(class_name, set()).update(permissions_node)

    for expression in expressions:
        assert isinstance(expression, list) and expression
        head = expression[0]
        assert isinstance(head, str)
        if head in ("allow", "neverallow"):
            assert len(expression) == 4
            source_type, target_type, class_rule = expression[1], expression[2], expression[3]
            assert isinstance(source_type, str) and isinstance(target_type, str)
            if source_type != "self":
                type_references.add(source_type)
            if target_type != "self":
                type_references.add(target_type)
            assert isinstance(class_rule, list) and len(class_rule) == 2
            class_name, permissions_node = class_rule
            assert isinstance(class_name, str)
            assert isinstance(permissions_node, list)
            assert all(isinstance(permission, str) for permission in permissions_node)
            if head == "allow":
                allow_rules.setdefault((source_type, target_type, class_name), set()).update(permissions_node)
            if source_type in security_rules:
                if class_name == "security":
                    security_class_grants[source_type].append((target_type, head))
                if head == "allow" and target_type == "security_t":
                    add_permissions(security_rules[source_type], class_name, permissions_node)
        elif head == "typeattributeset":
            assert len(expression) == 3
            referenced_attributes.add(expression[1])

            def collect_members(node):
                if isinstance(node, str):
                    if node not in {"and", "or", "not", "all"}:
                        type_references.add(node)
                else:
                    for child in node:
                        collect_members(child)

            collect_members(expression[2])
        elif head == "roletype":
            assert len(expression) == 3
            roletypes.add((expression[1], expression[2]))
        elif head in ("type", "typeattribute"):
            assert len(expression) == 2 and isinstance(expression[1], str)
        else:
            raise AssertionError(f"Unsupported top-level CIL statement: {head!r}")

    reviewed_external_types = {
        "bin_t",
        "cert_t",
        "device_t",
        "etc_t",
        "fs_t",
        "init_t",
        "init_var_lib_t",
        "ld_so_cache_t",
        "ld_so_t",
        "lib_t",
        "locale_t",
        "net_conf_t",
        "null_device_t",
        "proc_t",
        "random_device_t",
        "security_t",
        "shadow_t",
        "sysfs_t",
        "tmp_t",
        "urandom_device_t",
        "usr_t",
        "var_lib_t",
        "var_run_t",
        "var_t",
    }
    assert "security_t" in reviewed_external_types
    assert "selinuxfs_t" not in reviewed_external_types
    assert "unlabeled_t" not in reviewed_external_types
    external_types = (type_references - declared_types) - declared_attributes
    assert external_types == reviewed_external_types
    assert referenced_attributes == {"domain", "file_type"}
    assert roletypes == {
        ("system_r", "offsite_backup_worker_t"),
        ("system_r", "offsite_backup_probe_t"),
    }

    defaults = yaml.safe_load(DEFAULTS.read_text())
    worker_domain = defaults["offsite_backup_selinux_worker_domain"]
    probe_domain = defaults["offsite_backup_selinux_probe_domain"]
    assert (worker_domain, probe_domain) == ("offsite_backup_worker_t", "offsite_backup_probe_t")
    service_source = SERVICE_TEMPLATE.read_text()
    probe_service_source = (ROLE / "templates/offsite-backup-probe@.service.j2").read_text()
    action_source = ACTION_TASKS.read_text()
    assert service_source.count("SELinuxContext=") == 1
    assert probe_service_source.count("SELinuxContext=") == 1
    assert "SELinuxContext=system_u:system_r:{{ offsite_backup_selinux_worker_domain }}:s0" in service_source
    assert "SELinuxContext=system_u:system_r:{{ offsite_backup_selinux_probe_domain }}:s0" in probe_service_source
    transient_context = "'--property=SELinuxContext=system_u:system_r:' ~ offsite_backup_selinux_worker_domain ~ ':s0'"
    assert action_source.count(transient_context) == action_source.count("SELinuxContext=")
    assert action_source.count(transient_context) >= 1

    for domain in (worker_domain, probe_domain):
        rules = security_rules[domain]
        assert set(rules) == {"dir", "file"}
        assert "search" in rules["dir"]
        assert rules["dir"] <= {"search", "getattr"}
        assert not (rules["dir"] & {"open", "read", "write", "add_name", "create", "remove_name", "rmdir"})
        assert rules["file"] == {"read", "getattr", "open"}
        assert security_class_grants[domain] == []

    init_probe_socket = allow_rules[("init_t", "offsite_backup_probe_t", "unix_stream_socket")]
    assert {"create", "bind", "listen", "accept", "getopt", "setopt", "shutdown"} <= init_probe_socket
    assert not (init_probe_socket & {"read", "write"})
    for domain in (worker_domain, probe_domain):
        assert "use" in allow_rules[(domain, "init_t", "fd")]
        assert "getopt" in allow_rules[(domain, "self", "unix_stream_socket")]
    assert "connect" in allow_rules[("offsite_backup_worker_t", "self", "unix_stream_socket")]
    worker_journal_socket = allow_rules[("offsite_backup_worker_t", "init_t", "unix_stream_socket")]
    assert worker_journal_socket == {"connectto", "read", "write", "getattr", "ioctl", "shutdown"}
    for object_type in ("var_lib_t", "init_var_lib_t"):
        for domain in (worker_domain, probe_domain):
            directory_permissions = allow_rules.get((domain, object_type, "dir"), set())
            assert not (directory_permissions & {"open", "read"})
    probe_targets = {target for source, target, _class_name in allow_rules if source == probe_domain}
    assert "cert_t" not in probe_targets
    assert "net_conf_t" not in probe_targets
    worker_init_var_lib_dir = allow_rules[("offsite_backup_worker_t", "init_var_lib_t", "dir")]
    assert worker_init_var_lib_dir == {"search", "getattr"}
    assert not (worker_init_var_lib_dir & {"open", "read", "write"})
    assert not any(
        source == "offsite_backup_worker_t" and target == "init_var_lib_t" and class_name != "dir"
        for source, target, class_name in allow_rules
    )
    assert not any("init_var_lib_t" in (source, target) and probe_domain in (source, target) for source, target, _class_name in allow_rules)
    for writable_type in (
        "tmp_t",
        "offsite_backup_state_t",
        "offsite_backup_cache_t",
        "offsite_backup_metrics_t",
    ):
        for class_name in ("dir", "file"):
            assert "setattr" in allow_rules[("offsite_backup_worker_t", writable_type, class_name)]
    for read_only_type in (
        "offsite_backup_config_t",
        "offsite_backup_staging_t",
        "offsite_backup_approval_t",
    ):
        for class_name in ("dir", "file"):
            assert "setattr" not in allow_rules.get(("offsite_backup_worker_t", read_only_type, class_name), set())
    assert not any(
        source == "offsite_backup_probe_t" and class_name in {"dir", "file"} and "setattr" in permissions
        for (source, _target, class_name), permissions in allow_rules.items()
    )
    fs_t_rules = {key for key in allow_rules if "fs_t" in key[:2]}
    assert fs_t_rules == {("offsite_backup_worker_t", "fs_t", "filesystem")}
    assert allow_rules[("offsite_backup_worker_t", "fs_t", "filesystem")] == {"getattr"}
    assert not any(probe_domain in (source, target) for source, target, _class_name in fs_t_rules)


def test_cil_compiles_with_linux_access_vectors():
    try:
        compiler = ctypes.CDLL("libsepol.so.2")
    except OSError:
        pytest.skip("libsepol CIL compiler is unavailable")
    compiler.cil_db_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    compiler.cil_db_destroy.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    compiler.cil_add_file.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    compiler.cil_compile.argtypes = [ctypes.c_void_p]
    # Kernel classmap access vectors used by this module, with a minimal base policy.
    file_perms = "ioctl read write create getattr setattr lock relabelfrom relabelto append map unlink link rename execute quotaon mounton audit_access open"
    socket_perms = "ioctl read write create getattr setattr lock relabelfrom relabelto append map bind connect listen accept getopt setopt shutdown recvfrom sendto name_bind"
    classes = {
        "process": "fork transition sigchld sigkill sigstop signull signal ptrace getsched setsched getsession getpgid setpgid getcap setcap share getattr setexec setfscreate noatsecure siginh setrlimit rlimitinh dyntransition setcurrent execmem execstack execheap setkeycreate setsockcreate getrlimit",
        "process2": "nnp_transition nosuid_transition",
        "file": file_perms + " execute_no_trans entrypoint",
        "dir": file_perms + " add_name remove_name reparent search rmdir",
        "lnk_file": file_perms,
        "sock_file": file_perms,
        "chr_file": file_perms,
        "fifo_file": file_perms,
        "unix_stream_socket": socket_perms + " connectto",
        "netlink_socket": socket_perms,
        "tcp_socket": socket_perms + " node_bind name_connect",
        "udp_socket": socket_perms + " node_bind",
        "filesystem": "getattr mount remount unmount",
        "fd": "use",
    }
    platform_types = [
        "init_t",
        "init_var_lib_t",
        "fs_t",
        "tmp_t",
        "var_t",
        "etc_t",
        "proc_t",
        "sysfs_t",
        "security_t",
        "lib_t",
        "ld_so_t",
        "ld_so_cache_t",
        "null_device_t",
        "random_device_t",
        "bin_t",
        "usr_t",
        "device_t",
        "shadow_t",
        "cert_t",
        "locale_t",
        "net_conf_t",
        "urandom_device_t",
        "var_lib_t",
        "var_run_t",
    ]
    base = "\n".join(
        [f"(class {name} ({perms}))" for name, perms in classes.items()]
        + [f"(classorder ({' '.join(classes)}))", "(typeattribute domain)", "(typeattribute file_type)"]
        + [f"(type {name})" for name in platform_types]
        + [
            "(sid kernel)",
            "(sidorder (kernel))",
            "(role r)",
            "(role system_r)",
            "(user u)",
            "(roletype r init_t)",
            "(userrole u r)",
            "(sensitivity s0)",
            "(sensitivityorder (s0))",
            "(userlevel u (s0))",
            "(userrange u ((s0) (s0)))",
            "(sidcontext kernel (u r init_t ((s0) (s0))))",
        ]
    ).encode()
    source = (ROLE / "files/offsite_backup.cil").read_bytes()
    database = ctypes.c_void_p()
    compiler.cil_db_init(ctypes.byref(database))
    try:
        assert compiler.cil_add_file(database, b"linux-base.cil", base, len(base)) == 0
        assert compiler.cil_add_file(database, b"offsite_backup.cil", source, len(source)) == 0
        assert compiler.cil_compile(database) == 0
    finally:
        compiler.cil_db_destroy(ctypes.byref(database))
    invalid_source = source.replace(b"security_t", b"selinuxfs_t")
    assert invalid_source != source
    invalid_database = ctypes.c_void_p()
    compiler.cil_db_init(ctypes.byref(invalid_database))
    try:
        assert compiler.cil_add_file(invalid_database, b"linux-base.cil", base, len(base)) == 0
        assert (
            compiler.cil_add_file(
                invalid_database,
                b"offsite_backup.cil",
                invalid_source,
                len(invalid_source),
            )
            == 0
        )
        assert compiler.cil_compile(invalid_database) != 0
    finally:
        compiler.cil_db_destroy(ctypes.byref(invalid_database))


def test_restore_bind_preflight_checks_the_host_parent_and_staging_roots(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    monkeypatch.setattr(controller, "MANAGED_ROOT_UID", os.getuid())
    anchor = tmp_path / "recovery-anchor"
    anchor.mkdir(mode=0o755)
    parent = anchor / "private"
    target = parent / "target"
    parent.mkdir(mode=0o700)
    target.mkdir(mode=0o700)
    controller._validate_restore_bind(env.policy, str(target))
    alias = anchor / "alias"
    alias.symlink_to(parent, target_is_directory=True)
    with pytest.raises(controller.BackupError, match="symlinks|ancestors|parent"):
        controller._validate_restore_bind(env.policy, str(alias / "target"))
    env.policy["source"]["staging_views"]["pilot"] = str(parent / "other-child")
    with pytest.raises(controller.BackupError, match="overlaps a protected path"):
        controller._validate_restore_bind(env.policy, str(target))


@pytest.mark.parametrize("tamper", ["ancestor_symlink", "hardlink", "writable_parent", "broad_mode", "protected_path"])
def test_host_manifest_preflight_refuses_unsafe_bind_sources(tmp_path, controller, monkeypatch, tamper):
    env = build_environment(tmp_path)
    monkeypatch.setattr(controller, "MANAGED_ROOT_UID", os.getuid())
    anchor = tmp_path / "recovery-anchor"
    anchor.mkdir(mode=0o755)
    manifest = anchor / "manifest.json"
    write_text(manifest, "{}")
    if tamper == "ancestor_symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(anchor)
        manifest = alias / manifest.name
    elif tamper == "hardlink":
        os.link(manifest, anchor / "other")
    elif tamper == "writable_parent":
        anchor.chmod(0o775)
    elif tamper == "broad_mode":
        manifest.chmod(0o644)
    else:
        env.policy["source"]["staging_views"]["pilot"] = str(anchor)
    with pytest.raises(controller.BackupError) as error:
        controller._validate_restore_manifest_bind(env.policy, str(manifest))
    assert error.value.code == "invalid_expected_manifest"


@pytest.mark.integration
@pytest.mark.parametrize("action", ["restore", "restore-verify", "restore-verify-symlink"])
def test_restore_action_preflights_the_host_manifest_before_launch(tmp_path, action):
    env = build_environment(tmp_path / "host")
    managed = write_generation_bundle(env.config_dir, env.policy, GENERATION)
    anchor = tmp_path / "recovery-anchor"
    anchor.mkdir(mode=0o755)
    target = anchor / "private" / "target"
    target.parent.mkdir(mode=0o700, parents=True)
    target.mkdir(mode=0o700)
    manifest = anchor / "manifest.json"
    write_text(manifest, "{}")
    path = manifest
    if action in {"restore", "restore-verify-symlink"}:
        path = anchor / "symlink.json"
        path.symlink_to(manifest)
    shim = tmp_path / "controller"
    errors = tmp_path / "preflight-errors"
    write_text(
        shim,
        f"""#!{sys.executable}
import importlib.util
import logging
import os
from pathlib import Path

spec = importlib.util.spec_from_file_location("offsite_backup_cli", {str(SCRIPT)!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.MANAGED_CONFIG_PATH = Path({str(managed)!r})
module.MANAGED_ROOT_UID = os.getuid()
module._require_root_operator = lambda: None
logging.basicConfig(filename={str(errors)!r}, level=logging.ERROR)
raise SystemExit(module.main())
""",
        0o700,
    )
    tasks = yaml.safe_load(ACTION_TASKS.read_text())
    preflight = task_named(tasks, "Validate the host restore bind before creating a transient namespace")
    launch = task_named(
        tasks,
        "Restore encrypted off-site backup in hardened transient unit"
        if action == "restore"
        else "Verify encrypted off-site backup restore in hardened transient unit",
    )
    launched = tmp_path / "launch"
    # Keep the same task order while replacing systemd with a harmless launch witness.
    launch["ansible.builtin.command"]["argv"] = [str(sys.executable), "-c", f"open({str(launched)!r}, 'w').close()"]
    result = _run_local_tasks(
        tmp_path,
        [task for task in tasks if task is preflight or task is launch],
        {
            "offsite_backup_action": "restore" if action == "restore" else "restore-verify",
            "offsite_backup_config_dir": str(env.config_dir),
            "offsite_backup_script_path": str(shim),
            "offsite_backup_restore_target_dir": str(target),
            "offsite_backup_restore_expected_manifest": str(path),
            "offsite_backup_policy_generation": GENERATION,
        },
    )
    if action == "restore-verify-symlink":
        assert result.returncode != 0
        assert "invalid_expected_manifest" in errors.read_text()
        assert not launched.exists()
    else:
        assert result.returncode == 0, (result.stdout, result.stderr, errors.read_text() if errors.exists() else "")
        assert launched.exists()


def test_direct_entry_rejects_incomplete_generation_publication_marker(tmp_path, controller, monkeypatch, caplog):
    env = build_environment(tmp_path)
    managed = install_managed_runtime(controller, monkeypatch, env)
    marker = Path(managed).parent.parent / ".publication-incomplete"
    marker.write_text(GENERATION + "\n")
    marker.chmod(0o600)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed), "check"]) == 1
    assert "configuration_publication_incomplete" in caplog.text
    marker.unlink()
    # Malformed generation pointer target is also rejected.
    current = Path(managed).parent
    current.unlink()
    current.symlink_to("../outside")
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(managed), "check"]) == 1
    assert "untrusted_config_layout" in caplog.text


def test_generation_paths_are_pinned_per_operation_and_selection_independent_for_check_and_recovery(tmp_path, controller):
    env = build_environment(tmp_path)
    managed = write_generation_bundle(env.config_dir, env.policy, GENERATION)
    generation_dir = managed.resolve().parent
    # write_generation_bundle resolves current-relative inputs from the legacy source paths.
    policy_document = json.loads(managed.read_text())
    policy_document.pop("policy_generation", None)
    for key, relative in (
        ("repository_file", "repository"),
        ("password_file", "repository.password"),
        ("selection_file", "selection.json"),
        ("pilot_selection_file", "pilot-selection.json"),
    ):
        policy_document[key] = str(env.config_dir / "current" / relative)
    managed.write_text(json.dumps(policy_document, sort_keys=True, indent=2) + "\n")
    manifest_document = json.loads((generation_dir / "generation.json").read_text())
    manifest_document["files"]["policy.json"] = hashlib.sha256(managed.read_bytes()).hexdigest()
    (generation_dir / "generation.json").write_text(json.dumps(manifest_document, sort_keys=True, indent=2) + "\n")
    policy = controller.load_policy(
        managed,
        require_layout=True,
        required_files=controller._required_generation_files("check"),
        resolve_generation_paths=True,
    )
    assert policy["repository_file"] == str(generation_dir / "repository")
    assert policy["password_file"] == str(generation_dir / "repository.password")
    assert policy["selection_file"] == str(generation_dir / "selection.json")
    assert policy["policy_generation"] == GENERATION
    assert policy["_trusted_owner"] == os.getuid()
    for operation in ("init", "check", "restore", "restore-verify"):
        assert "selection.json" not in controller._required_generation_files(operation)
        assert "pilot-selection.json" not in controller._required_generation_files(operation)
    assert "selection.json" in controller._required_generation_files("backup")
    assert "pilot-selection.json" in controller._required_generation_files("backup")
    assert "selection.json" in controller._required_generation_files("publish-approval")

    # A second current pointer switch after load cannot change paths already loaded.
    second_id = "1" * 64
    second_dir = env.config_dir / "generations" / second_id
    shutil.copytree(generation_dir, second_dir)
    second_manifest = json.loads((second_dir / "generation.json").read_text())
    second_manifest["generation"] = second_id
    write_json(second_dir / "generation.json", second_manifest, 0o644)
    current = env.config_dir / "current"
    current.unlink()
    current.symlink_to(f"generations/{second_id}")
    assert Path(policy["repository_file"]).read_text() == REPOSITORY_ENDPOINT + "\n"
    assert Path(policy["repository_file"]).parent == generation_dir
    reloaded = controller.load_policy(
        managed,
        require_layout=True,
        required_files=controller._required_generation_files("check"),
        resolve_generation_paths=True,
    )
    assert reloaded["repository_file"] == str(second_dir / "repository")
    assert reloaded["policy_generation"] == second_id

    # Selection files absent from the generation do not block check/recovery admission.
    manifest_path = generation_dir / "generation.json"
    manifest = json.loads(manifest_path.read_text())
    for selection_name in ("selection.json", "pilot-selection.json"):
        manifest["files"].pop(selection_name)
        (generation_dir / selection_name).unlink()
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    manifest_path.chmod(0o644)
    current.unlink()
    current.symlink_to(f"generations/{GENERATION}")
    for operation in ("check", "init", "restore", "restore-verify"):
        loaded = controller.load_policy(
            managed,
            require_layout=True,
            required_files=controller._required_generation_files(operation),
            resolve_generation_paths=True,
        )
        assert loaded["repository_file"] == str(generation_dir / "repository")
    with pytest.raises(controller.BackupError) as error:
        controller.load_policy(
            managed,
            require_layout=True,
            required_files=controller._required_generation_files("backup"),
            resolve_generation_paths=True,
        )
    assert error.value.code == "invalid_policy"


def test_probe_frame_reader_confirms_end_of_frame_under_deadline(tmp_path):
    probe = load_probe_module()
    request = {
        "schema_version": 1,
        "nonce": "a" * 64,
        "operation": "pool_status",
        "policy_generation": GENERATION,
        "scope": "complete",
        "target": {"pool": POOL_NAME},
    }
    wire = json.dumps(request, separators=(",", ":")).encode() + b"\n"
    a, b = socket.socketpair()
    try:
        b.sendall(wire)
        started = time.monotonic()
        with pytest.raises(probe.ProbeError) as error:
            probe._read_frame(a, deadline=time.monotonic() + 0.25)
        assert "deadline" in str(error.value).lower()
        assert time.monotonic() - started < 2.0
    finally:
        a.close()
        b.close()
    a, b = socket.socketpair()
    try:
        b.sendall(wire)
        b.shutdown(socket.SHUT_WR)
        assert probe._read_frame(a, deadline=time.monotonic() + 1) == wire[:-1]
    finally:
        a.close()
        b.close()
    a, b = socket.socketpair()
    try:
        b.sendall(b'{"partial"')
        with pytest.raises(probe.ProbeError):
            probe._read_frame(a, deadline=time.monotonic() + 0.25)
    finally:
        a.close()
        b.close()


def test_probe_frame_functions_use_settimeout_fallback_without_fileno():
    probe = load_probe_module()
    request = {
        "schema_version": 1,
        "nonce": "a" * 64,
        "operation": "pool_status",
        "policy_generation": GENERATION,
        "scope": "complete",
        "target": {"pool": POOL_NAME},
    }
    wire = json.dumps(request, separators=(",", ":")).encode() + b"\n"

    class SyntheticSocket:
        def __init__(self):
            self.chunks = [wire, b""]
            self.sent = bytearray()
            self.timeouts = []

        def settimeout(self, timeout):
            self.timeouts.append(timeout)

        def recv(self, size):
            return self.chunks.pop(0) if self.chunks else b""

        def sendall(self, data):
            self.sent.extend(data)

    connection = SyntheticSocket()
    assert probe._read_frame(connection, deadline=time.monotonic() + 2) == wire[:-1]
    reply = {"schema_version": 1, "nonce": "a" * 64}
    probe._write_reply(connection, reply, deadline=time.monotonic() + 2)
    assert json.loads(connection.sent.decode("utf-8")) == reply
    assert connection.sent.endswith(b"\n")
    assert len(connection.timeouts) == 3


def test_probe_client_requires_reply_end_of_frame_before_deadline(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    socket_path = Path(env.policy["probe_socket"])
    socket_path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    import threading

    def stalling_server():
        if socket_path.exists():
            socket_path.unlink()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(socket_path))
        os.chmod(socket_path, 0o660)
        server.listen(1)
        conn, _ = server.accept()
        try:
            conn.recv(4096)
            conn.sendall(b'{"schema_version":1}\n')
            time.sleep(1.0)
        except OSError:
            pass
        finally:
            conn.close()
            server.close()

    thread = threading.Thread(target=stalling_server, daemon=True)
    thread.start()
    time.sleep(0.05)
    with pytest.raises(controller.BackupError) as error:
        controller.query_metadata_probe(
            env.policy,
            "pool_status",
            {"pool": POOL_NAME},
            scope="complete",
            timeout=0.25,
        )
    assert error.value.code == "metadata_probe_timeout"
    thread.join(timeout=3)


def test_single_observation_deadline_covers_probe_sequence_and_final_promotion(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    base_query = controller.query_metadata_probe
    clock = SimpleNamespace(value=float(int(time.time())), time=lambda: clock.value, monotonic=lambda: clock.value, sleep=lambda _s: None)
    monkeypatch.setattr(controller, "time", clock)
    env.policy["probe_timeout_seconds"] = 5
    write_approval(env, "complete", entries=env.selection_entries)
    calls = []

    def advancing_query(policy, operation, target, *, scope, timeout=None):
        calls.append((operation, timeout))
        result = base_query(policy, operation, target, scope=scope, timeout=timeout)
        clock.value += 6.0
        return result

    monkeypatch.setattr(controller, "query_metadata_probe", advancing_query)
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "metadata_probe_timeout"
    assert len(calls) == 1
    assert calls[0][1] <= 5.0

    # Approval expiry is part of the same observation deadline.
    clock.value = float(int(time.time()))
    now = int(time.time())
    write_approval(env, "complete", entries=env.selection_entries, issued_at=now - 60, expires_at=now + 20)
    calls.clear()

    def slow_query(policy, operation, target, *, scope, timeout=None):
        calls.append((operation, timeout))
        result = base_query(policy, operation, target, scope=scope, timeout=timeout)
        clock.value += 30.0
        return result

    monkeypatch.setattr(controller, "query_metadata_probe", slow_query)
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "metadata_probe_timeout"
    assert len(calls) == 1
    assert calls[0][1] <= 20.0

    # Final promotion is bounded by the same approval/retention validity window.
    monkeypatch.setattr(
        controller,
        "time",
        SimpleNamespace(
            value=lambda: float(int(time.time())),
            time=lambda: float(int(time.time())),
            monotonic=lambda: float(time.monotonic()),
            sleep=time.sleep,
        ),
    )
    install_identity_execute(controller, monkeypatch, env)
    now = int(time.time())
    write_approval(env, "complete", entries=env.selection_entries, issued_at=now - 60, expires_at=now + 60)
    fake = FakeRestic(env)
    promotion_clock = {"now": float(now)}

    def run_with_promotion_clock(policy, *args, timeout, **kwargs):
        if args and args[0] == "tag":
            promotion_clock["now"] += 120.0
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller.time, "time", lambda: promotion_clock["now"])
    monkeypatch.setattr(controller.time, "monotonic", lambda: promotion_clock["now"])
    monkeypatch.setattr(controller, "run_restic", run_with_promotion_clock)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code in {"approval_stale", "snapshot_retention_exceeded"}
    state = read_recovery_state(controller, env)
    assert state["last_run_success"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1


@pytest.mark.parametrize("expiry", ["approval", "retention"])
def test_active_upload_reserves_shutdown_time_before_source_validity_ends(tmp_path, controller, monkeypatch, expiry):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    env.policy["backup_timeout_seconds"] = 3600
    now = int(time.time())
    remaining = 90
    clock = SimpleNamespace(time=lambda: float(now), monotonic=lambda: 100.0)
    monkeypatch.setattr(controller, "time", clock)
    if expiry == "retention":
        env.snapshot_creation = now - env.policy["source"]["snapshot_max_retention_age_seconds"] + remaining
    write_approval(
        env,
        "complete",
        entries=env.selection_entries,
        issued_at=now - 60,
        expires_at=now + (remaining if expiry == "approval" else 300),
    )
    fake = FakeRestic(env)

    def run(policy, *args, timeout, **kwargs):
        if args[0] == "backup":
            assert timeout == remaining - controller.GRACEFUL_STOP_TIMEOUT_SECONDS - controller.DESCENDANT_STOP_TIMEOUT_SECONDS
            raise controller.CommandTimeout("restic", timeout)
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", run)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(
            env.policy,
            "complete",
            resume_snapshot_guid=env.snapshot_guid,
            resume_repository_id=HEX_A,
            resume_selection_sha256=selection_sha256(env.selection_entries),
        )
    assert error.value.code == ("approval_stale" if expiry == "approval" else "snapshot_retention_exceeded")
    assert fake.operation_calls("tag") == []


def test_seccomp_filter_explicit_abi_x32_rejection_and_exec_getter_boundary(tmp_path):
    probe = load_probe_module()
    if probe.platform.machine() not in {"x86_64", "aarch64"}:
        pytest.skip("supported architecture required")
    program, _filter_type = probe._build_ioctl_seccomp_program(probe.platform.machine())
    arch = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}[probe.platform.machine()]
    ioctl_nr = {"x86_64": 16, "aarch64": 29}[probe.platform.machine()]
    allow = 0x7FFF0000
    kill = 0x80000000
    eperm = 0x00050000 | errno.EPERM

    def evaluate(nr, sys_arch, request):
        fields = {0: nr, 4: sys_arch, 24: request}
        pc = 0
        while True:
            ins = program[pc]
            if ins.code == 0x20:
                value = fields[ins.k]
                pc += 1
            elif ins.code == 0x15:
                pc += 1 + (ins.jt if value == ins.k else ins.jf)
            elif ins.code == 0x35:
                pc += 1 + (ins.jt if value >= ins.k else ins.jf)
            elif ins.code == 0x06:
                return ins.k
            else:
                raise AssertionError(ins.code)

    assert evaluate(ioctl_nr, arch, 0x5A05) == allow
    assert evaluate(ioctl_nr, arch, 0x5A47) == eperm
    assert evaluate(1, arch, 0) == allow
    assert evaluate(ioctl_nr, arch ^ 1, 0x5A05) == kill
    assert evaluate(ioctl_nr | 0x40000000, arch, 0x5A05) == kill
    assert evaluate(0xFFFFFFFF, arch, 0x5A05) == kill

    probe_source = (ROLE / "files/offsite-backup-probe.py").read_text()
    main_source = probe_source[probe_source.index("def main(") :]
    apply_position = main_source.index("apply_ioctl_allowlist()")
    assert apply_position < main_source.index("verify_peer(")
    assert apply_position < main_source.index("_read_frame(")
    assert apply_position < main_source.index("handle_request(")
    service_template = (ROLE / "templates/offsite-backup-probe@.service.j2").read_text()
    assert "SystemCallArchitectures=native" in service_template


def test_installed_and_transient_mount_policy_are_consistent():
    defaults = yaml.safe_load(DEFAULTS.read_text())
    context = dict(defaults)
    context.update(
        {
            "offsite_backup_operation": "check",
            "offsite_backup_source_mountpoint": "/srv/synthetic-source",
            "offsite_backup_source_pilot_staging_view": "/srv/staging/pilot",
            "offsite_backup_source_complete_staging_view": "/srv/staging/complete",
            "offsite_backup_source_live_mountpoint": "",
            "offsite_backup_lock_file": "/var/lib/offsite-backup-lock/operation.lock",
            "offsite_backup_policy_generation": GENERATION,
            "ansible_managed": "Ansible managed",
        }
    )
    service_check = render_template(SERVICE_TEMPLATE, **context)
    check_ro = next(line for line in service_check.splitlines() if line.startswith("BindReadOnlyPaths=")).split("=", 1)[1].split()
    check_rw = next(line for line in service_check.splitlines() if line.startswith("BindPaths=")).split("=", 1)[1].split()
    context_backup = dict(context, offsite_backup_operation="backup")
    service_backup = render_template(SERVICE_TEMPLATE, **context_backup)
    backup_ro = next(line for line in service_backup.splitlines() if line.startswith("BindReadOnlyPaths=")).split("=", 1)[1].split()
    backup_rw = next(line for line in service_backup.splitlines() if line.startswith("BindPaths=")).split("=", 1)[1].split()
    action_tasks = yaml.safe_load(ACTION_TASKS.read_text())
    action_context = {
        "offsite_backup_unit_prefix": "offsite-backup",
        "offsite_backup_user": defaults["offsite_backup_user"],
        "offsite_backup_group": defaults["offsite_backup_group"],
        "offsite_backup_config_dir": defaults["offsite_backup_config_dir"],
        "offsite_backup_lock_file": "/var/lib/offsite-backup-lock/operation.lock",
        "offsite_backup_state_dir": defaults["offsite_backup_state_dir"],
        "offsite_backup_cache_dir": defaults["offsite_backup_cache_dir"],
        "offsite_backup_metrics_dir": defaults["offsite_backup_metrics_dir"],
        "offsite_backup_runtime_dir": defaults["offsite_backup_runtime_dir"],
        "offsite_backup_worker_root_dir": defaults["offsite_backup_worker_root_dir"],
        "offsite_backup_probe_socket_dir": defaults["offsite_backup_probe_socket_dir"],
        "offsite_backup_optional_readonly_binds": defaults["offsite_backup_optional_readonly_binds"],
        "offsite_backup_selinux_worker_domain": defaults["offsite_backup_selinux_worker_domain"],
        "offsite_backup_policy_generation": GENERATION,
        "offsite_backup_source_mountpoint": "/srv/synthetic-source",
        "offsite_backup_source_pilot_staging_view": "/srv/staging/pilot",
        "offsite_backup_source_complete_staging_view": "/srv/staging/complete",
        "offsite_backup_source_live_mountpoint": "",
        "offsite_backup_script_path": "/usr/local/sbin/offsite-backup",
        "offsite_backup_backup_mode": "complete",
        "offsite_backup_resume_snapshot_guid": "2000000000000001",
        "offsite_backup_resume_repository_id": HEX_A,
        "offsite_backup_resume_selection_sha256": HEX_B,
        "offsite_backup_probe_timeout_seconds": 60,
        "offsite_backup_restore_timeout_seconds": 7200,
        "offsite_backup_backup_timeout_seconds": 21600,
        "offsite_backup_stop_timeout_seconds": 60,
        "offsite_backup_restore_representative": False,
        "offsite_backup_restore_snapshot_id": HEX_C,
        "offsite_backup_restore_target_dir": "/srv/verify-target",
        "offsite_backup_restore_expected_manifest": "/srv/manifest.json",
    }
    init_task = task_named(action_tasks, "Initialize encrypted off-site backup repository in hardened transient unit")
    init_argv = render_jinja_literal(init_task["ansible.builtin.command"]["argv"], **action_context)
    init_ro = next(arg for arg in init_argv if arg.startswith("--property=BindReadOnlyPaths=")).split("BindReadOnlyPaths=", 1)[1].split()
    init_rw = next(arg for arg in init_argv if arg.startswith("--property=BindPaths=")).split("BindPaths=", 1)[1].split()
    assert init_ro == check_ro
    assert init_rw == check_rw
    resumed_task = task_named(action_tasks, "Run explicitly resumed encrypted off-site backup in hardened transient unit")
    resumed_argv = render_jinja_literal(resumed_task["ansible.builtin.command"]["argv"], **action_context)
    resumed_ro = (
        next(arg for arg in resumed_argv if arg.startswith("--property=BindReadOnlyPaths=")).split("BindReadOnlyPaths=", 1)[1].split()
    )
    resumed_rw = next(arg for arg in resumed_argv if arg.startswith("--property=BindPaths=")).split("BindPaths=", 1)[1].split()
    assert resumed_ro == backup_ro
    assert resumed_rw == backup_rw
    assert all(token.endswith(":norbind") for token in [*init_ro, *init_rw, *resumed_ro, *resumed_rw])


def test_setup_reload_retry_and_restore_action_are_coordinated():
    setup_source = SETUP_TASKS.read_text()
    setup_tasks = yaml.safe_load(setup_source)
    reload_task = task_named(setup_tasks, "Finalize off-site backup publication after verifying loaded systemd units")
    reload_argv = reload_task["ansible.builtin.command"]["argv"]
    assert reload_argv[2] == "--finalize"
    assert reload_argv[5] == "{{ offsite_backup_policy_generation }}"
    preflight = "Validate the host restore bind before creating a transient namespace"
    setup_action_names = [task["name"] for task in yaml.safe_load(ACTION_TASKS.read_text())]
    assert setup_action_names.index(preflight) < setup_action_names.index("Restore encrypted off-site backup in hardened transient unit")
    assert task_named(setup_tasks, "Inspect off-site backup executable generation links")
    assert task_named(setup_tasks, "Verify off-site backup executable links target the active generation")
    validate_source = VALIDATE_TASKS.read_text()
    assert "'restore', 'restore-verify'" in validate_source
    action_tasks = yaml.safe_load(ACTION_TASKS.read_text())
    restore_task = task_named(action_tasks, "Restore encrypted off-site backup in hardened transient unit")
    assert restore_task["when"] == ["offsite_backup_action == 'restore'", "not ansible_check_mode"]
    defaults = yaml.safe_load(DEFAULTS.read_text())
    assert defaults["offsite_backup_probe_socket_max_connections"] >= 32
    assert defaults["offsite_backup_probe_socket_max_connections_per_source"] >= 8
    assert defaults["offsite_backup_probe_socket_trigger_limit_burst"] >= 128


@pytest.mark.integration
def test_probe_frames_work_after_ioctl_seccomp_without_fionbio(tmp_path):
    assert 0x5421 not in _SECURITY.OPENZFS_IOCTL_ALLOWLIST
    assert 0x5421 not in load_security().OPENZFS_IOCTL_ALLOWLIST
    assert "FIONBIO" not in (ROLE / "files/offsite_backup_security.py").read_text()
    assert "FIONBIO" not in (ROLE / "files/offsite-backup-probe.py").read_text()
    child_code = f"""
import importlib.util
import json
import select
import socket
import time

spec = importlib.util.spec_from_file_location("probe", {str(ROLE / "files/offsite-backup-probe.py")!r})
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
probe.apply_ioctl_allowlist()
request = {{
    "schema_version": 1,
    "nonce": "a" * 64,
    "operation": "pool_status",
    "policy_generation": {GENERATION!r},
    "scope": "complete",
    "target": {{"pool": {POOL_NAME!r}}},
}}
wire = json.dumps(request, separators=(",", ":")).encode() + b"\\n"
a, b = socket.socketpair()
try:
    b.sendall(wire)
    b.shutdown(socket.SHUT_WR)
    assert probe._read_frame(a, deadline=time.monotonic() + 2) == wire[:-1]
    reply = {{"schema_version": 1, "operation": "pool_status", "nonce": "a" * 64}}
    probe._write_reply(a, reply, deadline=time.monotonic() + 2)
    received = b""
    while not received.endswith(b"\\n"):
        ready, _writable, _exceptional = select.select([b], [], [], 2)
        assert ready
        chunk = b.recv(4096)
        assert chunk
        received += chunk
    assert json.loads(received.decode("utf-8")) == reply
finally:
    a.close()
    b.close()
print("SECCOMP_FRAME_OK")
"""
    result = subprocess.run(
        [sys.executable, "-c", child_code],
        capture_output=True,
        text=True,
        timeout=30,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SECCOMP_FRAME_OK" in result.stdout


@pytest.mark.integration
def test_probe_seccomp_filter_survives_exec_getter_attempts(tmp_path):
    child_code = (
        "import ctypes, errno, json, os\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "libc.ioctl.restype = ctypes.c_int\n"
        "fd = os.open('/dev/null', os.O_RDONLY)\n"
        "out = {}\n"
        "for name, req in [('allowed', 0x5A05), ('denied', 0x5A47), ('destroy', 0x5A18)]:\n"
        "    ctypes.set_errno(0)\n"
        "    rc = libc.ioctl(fd, req, 0)\n"
        "    out[name] = [rc, ctypes.get_errno()]\n"
        "os.close(fd)\n"
        "print(json.dumps(out))\n"
    )
    launcher = tmp_path / "seccomp_exec_launcher.py"
    launcher.write_text(
        "import importlib.util, os, sys\n"
        f"spec = importlib.util.spec_from_file_location('probe', {str(ROLE / 'files/offsite-backup-probe.py')!r})\n"
        "probe = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(probe)\n"
        "probe.apply_ioctl_allowlist()\n"
        f"os.execv(sys.executable, [sys.executable, '-c', {child_code!r}])\n"
    )
    result = subprocess.run(
        [sys.executable, str(launcher)],
        capture_output=True,
        text=True,
        timeout=30,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=False,
    )
    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert outcomes["allowed"][0] == -1
    assert outcomes["allowed"][1] != errno.EPERM
    for denied in ("denied", "destroy"):
        assert outcomes[denied][0] == -1
        assert outcomes[denied][1] == errno.EPERM


# ---------------------------------------------------------------------------
# Package B: bounded shutdown, cgroup cleanup, reconciliation, and promotion
# ---------------------------------------------------------------------------


def _package_b_fake_proc_root(controller, monkeypatch, tmp_path, *, current_cgroup="/system.slice/offsite-backup-backup.service"):
    proc_root = tmp_path / "package_b_proc"
    proc_root.mkdir()
    (proc_root / "self").symlink_to("/proc/self")
    cgroup_file = tmp_path / "package_b_current_cgroup"
    cgroup_file.write_text(f"0::{current_cgroup}\n")
    monkeypatch.setattr(controller, "SELF_PROC_ROOT", proc_root)
    monkeypatch.setattr(controller, "SELF_CGROUP_PATH", cgroup_file)
    return proc_root


def _write_fake_proc_entry(proc_root: Path, pid: int, *, cgroup_path: str, starttime: int):
    pid_dir = proc_root / str(pid)
    pid_dir.mkdir()
    (pid_dir / "cgroup").write_text(f"0::{cgroup_path}\n")
    fields = [
        "S",
        "1",
        "1",
        "1",
        "0",
        "-1",
        "0",
        "0",
        "0",
        "0",
        "0",
        "0",
        "0",
        "0",
        "0",
        "20",
        "0",
        "1",
        "0",
        str(starttime),
        "0",
        "0",
    ]
    (pid_dir / "stat").write_text(f"{pid} (synthetic-worker) " + " ".join(fields) + "\n")


def _active_lease_payload(
    *,
    operation="backup",
    run_id="1" * 32,
    pid=5150,
    proc_starttime=12345,
    cgroup_path="/system.slice/offsite-backup-backup.service",
    started_at=None,
):
    return {
        "schema_version": 1,
        "operation": operation,
        "run_id": run_id,
        "pid": pid,
        "proc_starttime": proc_starttime,
        "cgroup_path": cgroup_path,
        "unit_name": cgroup_path.rsplit("/", 1)[-1] or cgroup_path,
        "started_at": int(time.time()) if started_at is None else started_at,
    }


def _write_pending_promotion(controller, env, **overrides):
    mode = overrides.get("mode", "complete")
    run_id = overrides.get("run_id", "1234567890abcdef1234567890abcdef")
    candidate_id = overrides.get("candidate_id", HEX_B)
    payload = {
        "schema_version": 1,
        "run_id": run_id,
        "mode": mode,
        "repository_id": env.policy["expected_repository_id"] or HEX_A,
        "candidate_id": candidate_id,
        "started_at": int(time.time()) - 10,
        "total_bytes_processed": 4096,
        "data_added_bytes": 1024,
        "selection_sha256": selection_sha256(env.selection_entries),
        "resolved_paths": default_snapshot_paths(env),
        "view_mode": "snapshot_view",
        "snapshot_guid": env.snapshot_guid,
        "snapshot_creation": env.snapshot_creation,
        "staging_snapshot_guid": env.staging_snapshot_guid,
        "staging_snapshot_name": env.staging_snapshot_name,
        "staging_filesystem_id": "00000000:00000000:00000001",
        "policy_generation": env.policy["policy_generation"],
        "approval_scope": mode,
        "resumed_snapshot_continuation": False,
        "resumed_snapshot_guid": None,
        "source_identity": {
            "pool": env.policy["source"]["pool"],
            "pool_guid": env.policy["source"]["pool_guid"],
            "dataset": env.policy["source"]["dataset"],
            "mountpoint": env.policy["source"]["mountpoint"],
            "mount_id": env.mount_id,
            "view_mode": "snapshot_view",
            "snapshot_name": env.snapshot_name,
            "snapshot_guid": env.snapshot_guid,
            "snapshot_creation": env.snapshot_creation,
            "staging_snapshot_name": env.staging_snapshot_name,
            "staging_snapshot_guid": env.staging_snapshot_guid,
            "staging_filesystem_id": "00000000:00000000:00000001",
            "policy_generation": env.policy["policy_generation"],
            "approval_scope": mode,
        },
        "promotion_deadline_epoch": float(int(time.time()) + 600),
        "recorded_at": int(time.time()),
    }
    payload.update(overrides)
    path = controller._pending_promotion_path(env.policy)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload, 0o600)
    return payload


def _pending_snapshot_record(pending, *, promoted: bool):
    mode = pending["mode"]
    tags = [
        "offsite-backup",
        f"mode:{mode}",
        f"run:{pending['run_id']}",
        f"selection:{pending['selection_sha256'][:16]}",
    ]
    if promoted:
        tags.append(f"state:{mode}")
    else:
        tags.append("candidate")
    if pending["snapshot_guid"] is not None:
        tags.append(f"zfs-snap-guid:{pending['snapshot_guid']}")
    record = {
        "id": HEX_C if promoted else pending["candidate_id"],
        "tags": tags,
        "paths": list(pending["resolved_paths"]),
    }
    if promoted:
        record["original"] = pending["candidate_id"]
    return record


def _seed_prior_receipts(controller, env):
    receipts = controller._receipts_dir(env.policy)
    receipts.mkdir(parents=True, exist_ok=True)
    receipt = receipts / "previous-pilot.json"
    write_text(receipt, '{"schema_version": 1, "operation": "backup"}\n', 0o600)
    return receipt


def test_package_b_worker_units_and_policy_enforce_bounded_stop_controls(tmp_path, controller):
    defaults = yaml.safe_load(DEFAULTS.read_text())
    assert defaults["offsite_backup_stop_timeout_seconds"] == 60
    validate_source = VALIDATE_TASKS.read_text()
    assert "offsite_backup_stop_timeout_seconds is integer and offsite_backup_stop_timeout_seconds is not boolean" in validate_source
    assert "45 <= offsite_backup_stop_timeout_seconds <= 300" in validate_source

    service_context = dict(defaults)
    service_context.update(
        {
            "offsite_backup_source_mountpoint": "/srv/synthetic-source",
            "offsite_backup_source_pilot_staging_view": "/srv/staging/pilot",
            "offsite_backup_source_complete_staging_view": "/srv/staging/complete",
            "offsite_backup_source_live_mountpoint": "",
            "offsite_backup_lock_file": "/var/lib/offsite-backup-lock/operation.lock",
            "offsite_backup_policy_generation": GENERATION,
            "ansible_managed": "Ansible managed",
        }
    )
    for operation, timeout_seconds, stop_timeout, start_timeout in (
        ("backup", 21600, 60, 21960),
        ("pilot-backup", 21600, 60, 21960),
        ("check", 7200, 60, 7560),
    ):
        rendered = render_template(
            SERVICE_TEMPLATE,
            **dict(service_context, offsite_backup_operation=operation, offsite_backup_stop_timeout_seconds=stop_timeout),
        )
        lines = rendered.splitlines()
        assert "KillMode=mixed" in lines
        assert f"TimeoutStopSec={stop_timeout}s" in lines
        timeout_line = next(line for line in lines if line.startswith("TimeoutStartSec="))
        rendered_timeout = int(timeout_line.removeprefix("TimeoutStartSec=").removesuffix("s"))
        assert rendered_timeout == start_timeout
        assert rendered_timeout > timeout_seconds + stop_timeout

    action_tasks = yaml.safe_load(ACTION_TASKS.read_text())
    action_context = {
        "offsite_backup_unit_prefix": "offsite-backup",
        "offsite_backup_user": "offsite-backup",
        "offsite_backup_group": "offsite-backup",
        "offsite_backup_config_dir": "/etc/offsite-backup",
        "offsite_backup_lock_file": "/var/lib/offsite-backup-lock/operation.lock",
        "offsite_backup_state_dir": "/var/lib/offsite-backup",
        "offsite_backup_cache_dir": "/var/cache/offsite-backup",
        "offsite_backup_metrics_dir": "/var/lib/node_exporter/textfile_collector_offsite_backup",
        "offsite_backup_runtime_dir": "/run/offsite-backup",
        "offsite_backup_worker_root_dir": "/var/lib/offsite-backup-root",
        "offsite_backup_selinux_worker_domain": "offsite_backup_worker_t",
        "offsite_backup_policy_generation": GENERATION,
        "offsite_backup_source_mountpoint": "/srv/synthetic-source",
        "offsite_backup_source_pilot_staging_view": "/srv/staging/pilot",
        "offsite_backup_source_complete_staging_view": "/srv/staging/complete",
        "offsite_backup_source_live_mountpoint": "",
        "offsite_backup_restore_representative": False,
        "offsite_backup_script_path": "/usr/local/sbin/offsite-backup",
        "offsite_backup_restore_snapshot_id": HEX_C,
        "offsite_backup_restore_target_dir": "/srv/verify-target",
        "offsite_backup_restore_expected_manifest": "/srv/manifest.json",
        "offsite_backup_probe_timeout_seconds": 60,
        "offsite_backup_restore_timeout_seconds": 7200,
        "offsite_backup_backup_mode": "complete",
        "offsite_backup_backup_timeout_seconds": 21600,
        "offsite_backup_stop_timeout_seconds": 60,
        "offsite_backup_resume_snapshot_guid": "2000000000000001",
        "offsite_backup_resume_repository_id": HEX_A,
        "offsite_backup_resume_selection_sha256": HEX_B,
        "offsite_backup_probe_socket_dir": "/run/offsite-backup-probe",
        "offsite_backup_optional_readonly_binds": defaults["offsite_backup_optional_readonly_binds"],
    }
    transient_units = (
        "Initialize encrypted off-site backup repository in hardened transient unit",
        "Run explicitly resumed encrypted off-site backup in hardened transient unit",
        "Verify encrypted off-site backup restore in hardened transient unit",
        "Restore encrypted off-site backup in hardened transient unit",
    )
    expected_start_timeouts = {
        transient_units[0]: "--property=TimeoutStartSec=480s",
        transient_units[1]: "--property=TimeoutStartSec=21960s",
        transient_units[2]: "--property=TimeoutStartSec=7560s",
        transient_units[3]: "--property=TimeoutStartSec=7560s",
    }
    for name in transient_units:
        task = task_named(action_tasks, name)
        argv = render_jinja_literal(task["ansible.builtin.command"]["argv"], **action_context)
        assert argv[0] == "systemd-run"
        assert "--property=KillMode=mixed" in argv
        assert "--property=TimeoutStopSec=60s" in argv
        assert expected_start_timeouts[name] in argv
    custom_stop_argv = render_jinja_literal(
        task_named(action_tasks, transient_units[1])["ansible.builtin.command"]["argv"],
        **dict(action_context, offsite_backup_stop_timeout_seconds=120),
    )
    assert "--property=TimeoutStopSec=120s" in custom_stop_argv
    assert "--property=TimeoutStartSec=22020s" in custom_stop_argv

    env = build_environment(tmp_path)
    for value in (45, 300):
        accept = copy.deepcopy(env.policy)
        accept["stop_timeout_seconds"] = value
        assert controller.validate_policy(accept)["stop_timeout_seconds"] == value
    for bad in (44, 301, True, "60", None):
        invalid = copy.deepcopy(env.policy)
        invalid["stop_timeout_seconds"] = bad
        with pytest.raises(controller.BackupError) as error:
            controller.validate_policy(invalid)
        assert error.value.code == "invalid_policy"


def test_whole_operation_deadline_reserves_graceful_stop_headroom_and_blocks_promotion(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    env.policy["backup_timeout_seconds"] = 100
    now_epoch = float(int(time.time()))
    clock = {"monotonic": 1000.0, "epoch": now_epoch}
    monkeypatch.setattr(
        controller,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock["monotonic"],
            time=lambda: clock["epoch"],
            sleep=lambda _seconds: None,
        ),
    )
    write_approval(env, "complete", entries=env.selection_entries, issued_at=int(now_epoch) - 60, expires_at=int(now_epoch) + 10000)
    fake = FakeRestic(env)
    observed = {}

    def bounded_run(policy, *args, timeout, **kwargs):
        if args and args[0] == "backup":
            observed["timeout"] = timeout
            observed["not_after"] = kwargs["not_after"]
            clock["monotonic"] = kwargs["not_after"]
            raise controller.CommandTimeout("restic", timeout)
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", bounded_run)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "operation_timeout"
    assert observed["timeout"] == 100 - controller.GRACEFUL_STOP_TIMEOUT_SECONDS - controller.DESCENDANT_STOP_TIMEOUT_SECONDS
    assert observed["not_after"] == 1000.0 + (100 - controller.GRACEFUL_STOP_TIMEOUT_SECONDS - controller.DESCENDANT_STOP_TIMEOUT_SECONDS)
    assert fake.operation_calls("tag") == []
    assert not controller._pending_promotion_path(env.policy).exists()
    assert not list(controller._receipts_dir(env.policy).glob("*.json"))
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert not controller._active_operation_path(env.policy).exists()
    assert list(env.runtime_dir.glob("paths-*")) == []
    with controller.operation_lock(env.policy):
        pass


@pytest.mark.parametrize("operation", ["check", "restore", "restore_verify", "init"])
def test_whole_operation_deadline_bounds_check_restore_restore_verify_and_init(
    tmp_path,
    controller,
    monkeypatch,
    operation,
):
    env = build_environment(tmp_path, expected_repository_id="" if operation == "init" else HEX_A)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    if operation != "init":
        seed_recovery_state(controller, env, prior)
    clock = {"monotonic": 2000.0, "epoch": float(int(time.time()))}
    monkeypatch.setattr(
        controller,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock["monotonic"],
            time=lambda: clock["epoch"],
            sleep=lambda _seconds: None,
        ),
    )
    operation_timeout = 100
    if operation == "check":
        env.policy["check_timeout_seconds"] = operation_timeout
    elif operation in ("restore", "restore_verify"):
        env.policy["restore_timeout_seconds"] = operation_timeout
    else:
        env.policy["backup_timeout_seconds"] = operation_timeout
    fake = FakeRestic(env, probe_sequence=[controller.CommandFailure("restic", 10)] if operation == "init" else None)
    observed = []

    def bounded_run(policy, *args, timeout, **kwargs):
        target = "init" if operation == "init" else "check" if operation == "check" else "restore"
        if args and args[0] == target:
            observed.append((timeout, kwargs.get("not_after")))
            clock["monotonic"] = kwargs["not_after"]
            raise controller.CommandTimeout("restic", timeout)
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", bounded_run)
    if operation == "init":
        monkeypatch.setattr(controller, "execute", lambda argv, *, timeout, env=None, not_after=None: b"")
    target_dir = tmp_path / "target"
    target_dir.mkdir(mode=0o700)
    manifest = tmp_path / "manifest.json"
    write_json(manifest, {"standalone.txt": "0" * 64}, 0o600)
    with pytest.raises(controller.BackupError) as error:
        if operation == "init":
            controller.init_repository(env.policy, True)
        elif operation == "check":
            controller.check(env.policy)
        elif operation == "restore":
            controller.restore(env.policy, HEX_C, target_dir)
        else:
            controller.restore_verify(env.policy, HEX_C, target_dir, manifest)
    assert error.value.code == "operation_timeout"
    assert len(observed) == 1
    assert observed[0][0] == operation_timeout - controller.GRACEFUL_STOP_TIMEOUT_SECONDS - controller.DESCENDANT_STOP_TIMEOUT_SECONDS
    assert (
        observed[0][1] == 2000.0 + operation_timeout - controller.GRACEFUL_STOP_TIMEOUT_SECONDS - controller.DESCENDANT_STOP_TIMEOUT_SECONDS
    )
    if operation in ("check", "restore_verify"):
        state = read_recovery_state(controller, env)
        state_key = "check" if operation == "check" else "restore_verify"
        assert state["in_progress"][state_key] == 0
        assert state["operation_failed"][state_key] == 1
        assert state["last_run_success"][state_key] == 0
        assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert not controller._active_operation_path(env.policy).exists()


def test_repeated_sigterm_is_deferred_during_cleanup_and_persists_failed_state(tmp_path, controller, monkeypatch):
    controller._reset_shutdown_state()
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)

    def terminating_backup(_fake):
        controller._handle_termination_signal(signal.SIGTERM, None)

    fake.backup_callback = terminating_backup
    original_persist = controller._persist_final_state
    signal_counts = []

    def signal_during_persist(policy, state, primary_failure):
        controller._handle_termination_signal(signal.SIGTERM, None)
        controller._handle_termination_signal(signal.SIGTERM, None)
        signal_counts.append(controller._SHUTDOWN_STATE.signal_count)
        return original_persist(policy, state, primary_failure)

    monkeypatch.setattr(controller, "_persist_final_state", signal_during_persist)
    monkeypatch.setattr(controller, "run_restic", fake)
    try:
        with pytest.raises(controller.TerminationRequested):
            controller.backup(env.policy, "complete")
        assert signal_counts == [3]
        assert controller._SHUTDOWN_STATE.critical_depth == 0
    finally:
        controller._reset_shutdown_state()
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert list(env.runtime_dir.glob("paths-*")) == []
    assert list(env.runtime_dir.glob("include-*")) == []
    assert not controller._active_operation_path(env.policy).exists()
    assert not controller._pending_promotion_path(env.policy).exists()
    with controller.operation_lock(env.policy):
        pass


def test_repeated_sigterm_inside_graceful_stop_does_not_interrupt_process_cleanup(controller, monkeypatch):
    controller._reset_shutdown_state()
    events = []

    class FakeProcess:
        pid = 7654
        returncode = None
        stdout = None
        stderr = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            controller._handle_termination_signal(signal.SIGTERM, None)
            controller._handle_termination_signal(signal.SIGTERM, None)
            self.returncode = 0
            return 0

    process = FakeProcess()
    monkeypatch.setattr(controller.os, "kill", lambda pid, sig: events.append(("kill", pid, sig)))
    monkeypatch.setattr(
        controller.os,
        "killpg",
        lambda pgid, sig: (_ for _ in ()).throw(ProcessLookupError()) if sig == 0 else events.append(("killpg", pgid, sig)),
    )
    try:
        controller._graceful_stop_process(process)
        assert events == [("kill", 7654, controller.signal.SIGTERM), ("wait", controller.GRACEFUL_STOP_TIMEOUT_SECONDS)]
        assert controller._SHUTDOWN_STATE.signal_count == 2
        assert controller._SHUTDOWN_STATE.critical_depth == 0
    finally:
        controller._reset_shutdown_state()


@pytest.mark.parametrize(
    "scenario",
    ["current_cgroup", "prior_cgroup", "managed_unit_cgroup", "prior_pid"],
)
def test_cgroup_cleanup_lingering_processes_fail_closed_before_mutation(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    state_path = controller._recovery_state_path(env.policy)
    state_text = state_path.read_text()
    original_metrics = "ORIGINAL_METRICS\n"
    env.metrics_file.write_text(original_metrics)
    proc_root = _package_b_fake_proc_root(
        controller,
        monkeypatch,
        tmp_path,
        current_cgroup="/system.slice/offsite-backup-check.service",
    )
    lease_path = controller._active_operation_path(env.policy)
    if scenario == "current_cgroup":
        _write_fake_proc_entry(proc_root, 9101, cgroup_path="/system.slice/offsite-backup-check.service", starttime=111)
    elif scenario == "prior_cgroup":
        lease = _active_lease_payload(
            operation="restore",
            pid=9100,
            proc_starttime=110,
            cgroup_path="/synthetic/prior-operation-cgroup",
        )
        write_json(lease_path, lease, 0o600)
        _write_fake_proc_entry(proc_root, 9102, cgroup_path="/synthetic/prior-operation-cgroup", starttime=112)
    elif scenario == "managed_unit_cgroup":
        _write_fake_proc_entry(
            proc_root,
            9103,
            cgroup_path="/system.slice/offsite-backup-manual-restore.service",
            starttime=113,
        )
    else:
        lease = _active_lease_payload(
            operation="backup",
            pid=9104,
            proc_starttime=424242,
            cgroup_path="/synthetic/other-cgroup",
        )
        write_json(lease_path, lease, 0o600)
        _write_fake_proc_entry(proc_root, 9104, cgroup_path="/synthetic/not-matching", starttime=424242)
    before_lease = lease_path.read_text() if lease_path.exists() else None
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.check(env.policy)
    assert error.value.code == "lingering_cgroup_processes"
    assert fake.calls == []
    assert state_path.read_text() == state_text
    assert env.metrics_file.read_text() == original_metrics
    assert (lease_path.read_text() if lease_path.exists() else None) == before_lease


def test_cgroup_cleanup_reconciles_controller_death_state_and_private_temp_files(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    prior["in_progress"]["backup"] = 1
    prior["last_run_success"]["backup"] = 1
    seed_recovery_state(controller, env, prior)
    prior_receipt = _seed_prior_receipts(controller, env)
    prior_receipt_text = prior_receipt.read_text()
    _package_b_fake_proc_root(
        controller,
        monkeypatch,
        tmp_path,
        current_cgroup="/system.slice/offsite-backup-check.service",
    )
    lease = _active_lease_payload(
        operation="backup",
        run_id="2" * 32,
        pid=5150,
        proc_starttime=777,
        cgroup_path="/system.slice/offsite-backup-backup.service",
    )
    write_json(controller._active_operation_path(env.policy), lease, 0o600)

    outside = tmp_path / "outside_sentinel"
    outside.write_text("OUTSIDE_SENTINEL")
    state_root = controller._state_dir(env.policy)
    receipts = controller._receipts_dir(env.policy)
    receipts.mkdir(parents=True, exist_ok=True)
    state_root.mkdir(parents=True, exist_ok=True)
    env.runtime_dir.mkdir(parents=True, exist_ok=True)
    stale_paths = [
        env.runtime_dir / "paths-stale-a",
        env.runtime_dir / "include-stale-b",
        state_root / "paths-stale-c",
        state_root / "include-stale-d",
        state_root / ".recovery_state.json.orphan",
        state_root / ".repository_identity.json.orphan",
        state_root / ".pending_promotion.json.orphan",
        state_root / ".active_operation.json.orphan",
        receipts / ".orphan.json.123456",
        env.metrics_dir / f".{env.metrics_file.name}.orphan",
    ]
    for path in stale_paths:
        if path.parent.exists():
            write_text(path, "STALE_TEMP\n", 0o600)
    symlinks = [
        env.runtime_dir / "paths-link",
        state_root / ".recovery_state.json.link",
        receipts / ".receipt.json.link",
        env.metrics_dir / f".{env.metrics_file.name}.link",
    ]
    for link in symlinks:
        link.symlink_to(outside)
    non_regular = [
        env.runtime_dir / "paths-directory",
        state_root / ".pending_promotion.json.directory",
    ]
    for directory in non_regular:
        directory.mkdir(parents=True, exist_ok=True)
    canonical_identity = controller._repository_identity_path(env.policy)
    write_text(canonical_identity, '{"repository_id": "' + HEX_A + '"}\n', 0o600)

    fake = FakeRestic(env)
    reconciled_during_check = {}

    def observing_check(policy, *args, timeout, **kwargs):
        if args and args[0] == "check":
            state = read_recovery_state(controller, env)
            active = json.loads(controller._active_operation_path(policy).read_text())
            reconciled_during_check.update(
                {
                    "in_progress": state["in_progress"]["backup"],
                    "failed": state["operation_failed"]["backup"],
                    "last_run_success": state["last_run_success"]["backup"],
                    "active_operation": active["operation"],
                    "metrics": parse_metrics(env.metrics_file.read_text()),
                }
            )
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", observing_check)
    controller.check(env.policy)

    assert reconciled_during_check["in_progress"] == 0
    assert reconciled_during_check["failed"] == 1
    assert reconciled_during_check["last_run_success"] == 0
    assert reconciled_during_check["active_operation"] == "check"
    assert reconciled_during_check["metrics"]['offsite_backup_in_progress{operation="backup"}'] == 0
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["last_pilot_backup"] == prior["last_pilot_backup"]
    assert state["last_pilot_success_timestamp"] == prior["last_pilot_success_timestamp"]
    assert state["last_integrity_check_success_timestamp"] > prior["last_integrity_check_success_timestamp"]
    assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
    assert prior_receipt.read_text() == prior_receipt_text
    assert canonical_identity.exists()
    assert not controller._active_operation_path(env.policy).exists()
    assert not controller._pending_promotion_path(env.policy).exists()
    for path in stale_paths:
        assert not path.exists(), path
    for link in symlinks:
        assert link.is_symlink()
    for directory in non_regular:
        assert directory.is_dir()
    assert outside.read_text() == "OUTSIDE_SENTINEL"


def test_cgroup_cleanup_reboot_recovery_allows_reused_pid_and_hidden_proc_sys(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    prior["in_progress"]["backup"] = 1
    seed_recovery_state(controller, env, prior)
    proc_root = _package_b_fake_proc_root(
        controller,
        monkeypatch,
        tmp_path,
        current_cgroup="/system.slice/offsite-backup-backup.service",
    )
    _write_fake_proc_entry(proc_root, 5150, cgroup_path="/system.slice/unrelated.service", starttime=999999)
    lease = _active_lease_payload(
        operation="backup",
        run_id="3" * 32,
        pid=5150,
        proc_starttime=777,
        cgroup_path="/system.slice/offsite-backup-backup.service",
    )
    write_json(controller._active_operation_path(env.policy), lease, 0o600)
    fake = FakeRestic(env)
    observed_boot_id = {}

    def observing_check(policy, *args, timeout, **kwargs):
        if args and args[0] == "check":
            active = json.loads(controller._active_operation_path(policy).read_text())
            observed_boot_id["present"] = "boot_id" in active
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", observing_check)
    controller.check(env.policy)
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert observed_boot_id["present"] is False
    assert not controller._active_operation_path(env.policy).exists()


def test_pending_promotion_written_before_tag_removed_after_commit(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    fake = FakeRestic(env)
    observed = {}

    def promotion_run(policy, *args, timeout, **kwargs):
        if args and args[0] == "tag":
            pending_path = controller._pending_promotion_path(policy)
            assert pending_path.exists()
            assert stat.S_IMODE(pending_path.stat().st_mode) == 0o600
            pending_text = pending_path.read_text()
            pending = json.loads(pending_text)
            observed.update(
                {
                    "keys": set(pending),
                    "pending": pending,
                    "tag_args": args,
                    "mode": stat.S_IMODE(pending_path.stat().st_mode),
                }
            )
            assert not list(controller._receipts_dir(policy).glob("*.json"))
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", promotion_run)
    promoted_id = controller.backup(env.policy, "complete")
    assert promoted_id == HEX_C
    assert observed["keys"] == controller._PENDING_PROMOTION_KEYS
    pending = observed["pending"]
    assert pending["mode"] == "complete"
    assert pending["repository_id"] == HEX_A
    assert pending["candidate_id"] == HEX_B
    assert pending["run_id"] == fake.run_id
    assert pending["selection_sha256"] == selection_sha256(env.selection_entries)
    assert pending["resolved_paths"] == default_snapshot_paths(env)
    assert pending["source_identity"]["mountpoint"] == env.policy["source"]["mountpoint"]
    assert "--add" in observed["tag_args"]
    assert not controller._pending_promotion_path(env.policy).exists()
    receipt_path = controller._receipts_dir(env.policy) / f"{fake.run_id}.json"
    assert receipt_path.exists()
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"]["snapshot_id"] == HEX_C
    assert state["last_pilot_backup"] == prior["last_pilot_backup"]
    assert not controller._active_operation_path(env.policy).exists()


def test_lost_promotion_ack_success_recovery_preserves_verified_points(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    prior_receipt = _seed_prior_receipts(controller, env)
    prior_receipt_text = prior_receipt.read_text()
    fake = FakeRestic(env)

    def lost_ack_run(policy, *args, timeout, **kwargs):
        if args and args[0] == "tag":
            fake(policy, *args, timeout=timeout, **kwargs)
            raise controller.CommandFailure("restic", 1)
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", lost_ack_run)
    with pytest.raises(controller.CommandFailure):
        controller.backup(env.policy, "pilot")
    pending_path = controller._pending_promotion_path(env.policy)
    assert pending_path.exists()
    pending = json.loads(pending_path.read_text())
    assert pending["mode"] == "pilot"
    fake.run_query_records = [_pending_snapshot_record(pending, promoted=True)]
    state = read_recovery_state(controller, env)
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_pilot_backup"] == prior["last_pilot_backup"]
    assert not controller._receipts_dir(env.policy).joinpath(f"{pending['run_id']}.json").exists()

    target = tmp_path / "recovery_target"
    target.mkdir(mode=0o700)
    controller.restore(env.policy, HEX_C, target)
    assert not pending_path.exists()
    assert fake.run_query_args is not None
    assert fake.run_query_args[fake.run_query_args.index("--tag") + 1] == f"run:{pending['run_id']}"
    recovery_receipt = controller._receipts_dir(env.policy) / f"{pending['run_id']}.json"
    assert recovery_receipt.exists()
    assert stat.S_IMODE(recovery_receipt.stat().st_mode) == 0o600
    receipt = json.loads(recovery_receipt.read_text())
    assert receipt["snapshot_id"] == HEX_C
    assert receipt["run_id"] == pending["run_id"]
    assert receipt["resumed_snapshot_continuation"] is False
    state = read_recovery_state(controller, env)
    assert state["last_pilot_backup"]["snapshot_id"] == HEX_C
    assert state["last_pilot_backup"]["run_id"] == pending["run_id"]
    assert state["last_pilot_success_timestamp"] > prior["last_pilot_success_timestamp"]
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["last_integrity_check_success_timestamp"] == prior["last_integrity_check_success_timestamp"]
    assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
    assert state["operation_failed"]["backup"] == 0
    assert state["last_run_success"]["backup"] == 1
    assert prior_receipt.read_text() == prior_receipt_text
    assert len(fake.operation_calls("tag")) == 1
    snapshot_index = next(
        index
        for index, (args, _timeout) in enumerate(fake.calls)
        if args[:2] == ("snapshots", "--json") and "--tag" in args and args[args.index("--tag") + 1].startswith("run:")
    )
    restore_index = next(index for index, (args, _timeout) in enumerate(fake.calls) if args and args[0] == "restore")
    assert snapshot_index < restore_index
    assert not controller._active_operation_path(env.policy).exists()


@pytest.mark.parametrize(
    ("mode", "candidate_exists", "expected_partial"),
    [
        ("pilot", False, 0),
        ("pilot", True, 1),
        ("complete", False, 1),
        ("complete", True, 1),
    ],
)
def test_lost_promotion_ack_absent_or_candidate_never_auto_promotes(
    tmp_path,
    controller,
    monkeypatch,
    mode,
    candidate_exists,
    expected_partial,
):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    prior["partial_backup_detected"] = 0
    seed_recovery_state(controller, env, prior)
    prior_receipt = _seed_prior_receipts(controller, env)
    prior_receipt_text = prior_receipt.read_text()
    fake = FakeRestic(env)

    def lost_ack_run(policy, *args, timeout, **kwargs):
        if args and args[0] == "tag":
            fake(policy, *args, timeout=timeout, **kwargs)
            raise controller.CommandFailure("restic", 1)
        return fake(policy, *args, timeout=timeout, **kwargs)

    monkeypatch.setattr(controller, "run_restic", lost_ack_run)
    with pytest.raises(controller.CommandFailure):
        controller.backup(env.policy, mode)
    pending_path = controller._pending_promotion_path(env.policy)
    pending = json.loads(pending_path.read_text())
    fake.run_query_records = [_pending_snapshot_record(pending, promoted=False)] if candidate_exists else []
    target = tmp_path / "recovery_target"
    target.mkdir(mode=0o700)
    controller.restore(env.policy, HEX_C, target)
    assert not pending_path.exists()
    state = read_recovery_state(controller, env)
    assert state["partial_backup_detected"] == expected_partial
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert state["last_pilot_backup"] == prior["last_pilot_backup"]
    assert state["last_pilot_success_timestamp"] == prior["last_pilot_success_timestamp"]
    assert state["last_integrity_check_success_timestamp"] == prior["last_integrity_check_success_timestamp"]
    assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
    assert prior_receipt.read_text() == prior_receipt_text
    assert len(fake.operation_calls("tag")) == 1
    assert not controller._receipts_dir(env.policy).joinpath(f"{pending['run_id']}.json").exists()
    assert not controller._active_operation_path(env.policy).exists()


@pytest.mark.parametrize("scenario", ["corrupt", "repo_mismatch", "unreachable", "ambiguous"])
def test_pending_promotion_recovery_fails_closed_without_mutating_state(tmp_path, controller, monkeypatch, scenario):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    prior_receipt = _seed_prior_receipts(controller, env)
    prior_receipt_text = prior_receipt.read_text()
    state_path = controller._recovery_state_path(env.policy)
    original_state = state_path.read_text()
    original_metrics = "ORIGINAL_METRICS\n"
    env.metrics_file.write_text(original_metrics)
    pending_path = controller._pending_promotion_path(env.policy)
    fake = FakeRestic(env)
    if scenario == "corrupt":
        write_text(pending_path, "{corrupt", 0o600)
        original_pending = pending_path.read_text()
    elif scenario == "repo_mismatch":
        pending = _write_pending_promotion(controller, env, repository_id=HEX_B)
        original_pending = pending_path.read_text()
        assert pending["repository_id"] == HEX_B
    else:
        pending = _write_pending_promotion(controller, env)
        original_pending = pending_path.read_text()
        record = _pending_snapshot_record(pending, promoted=True)
        if scenario == "ambiguous":
            fake.run_query_records = [record, record]
        else:

            def run(policy, *args, timeout, **kwargs):
                if args[:2] == ("snapshots", "--json") and "--tag" in args and args[args.index("--tag") + 1].startswith("run:"):
                    raise controller.CommandTimeout("restic", timeout)
                return fake(policy, *args, timeout=timeout, **kwargs)

            monkeypatch.setattr(controller, "run_restic", run)
    if scenario in ("corrupt", "repo_mismatch", "ambiguous"):
        monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.check(env.policy)
    assert error.value.code == "promotion_recovery_failed"
    assert pending_path.read_text() == original_pending
    assert state_path.read_text() == original_state
    assert env.metrics_file.read_text() == original_metrics
    assert prior_receipt.read_text() == prior_receipt_text
    assert not controller._receipts_dir(env.policy).joinpath(f"{pending_path.stem}.json").exists()
    assert not controller._active_operation_path(env.policy).exists()
    if scenario in ("corrupt", "repo_mismatch"):
        assert fake.calls == []
    elif scenario == "ambiguous":
        assert len(fake.operation_calls("snapshots")) == 1
        assert fake.operation_calls("tag") == []
    else:
        assert fake.operation_calls("snapshots") == []
        assert fake.operation_calls("tag") == []


def test_operator_only_unlock_not_wired_anywhere_in_role():
    role_files = [path for path in ROLE.rglob("*") if path.is_file() and path.suffix in {".py", ".yml", ".yaml", ".j2", ".cil"}]
    assert role_files
    for path in role_files:
        assert "unlock" not in path.read_text().lower(), path
    source = SCRIPT.read_text()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call_name = None
        if isinstance(node.func, ast.Name):
            call_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            call_name = node.func.attr
        if call_name in {"run_restic", "execute", "restic_command"}:
            for argument in node.args:
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    assert argument.value.lower() != "unlock"
    test_source = Path(__file__).read_text()
    assert not re.search(r"""run_restic\([^)]*["']unlock["']""", test_source)
    assert not re.search(r"""execute\([^)]*["']unlock["']""", test_source)


def _decrypted_repository_canary_scan(repo_source: Path, password_file: Path, work_root: Path, *, markers, names):
    if not REAL_RESTIC.is_file():
        pytest.skip("real restic is not installed")
    repo_copy = work_root / "repository_copy"
    if repo_copy.exists():
        shutil.rmtree(repo_copy)
    shutil.copytree(repo_source, repo_copy)
    base = [
        str(REAL_RESTIC),
        "--repo",
        str(repo_copy),
        "--password-file",
        str(password_file),
        "--no-cache",
    ]
    repair = subprocess.run([*base, "repair", "index"], capture_output=True, text=True, timeout=120, check=False)
    assert repair.returncode == 0, repair.stdout + repair.stderr
    snapshots_result = subprocess.run(
        [*base, "snapshots", "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert snapshots_result.returncode == 0, snapshots_result.stdout + snapshots_result.stderr
    snapshots = json.loads(snapshots_result.stdout)
    assert snapshots
    blob_listing = subprocess.run(
        [*base, "list", "blobs"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert blob_listing.returncode == 0, blob_listing.stdout + blob_listing.stderr
    blob_records = [line.split() for line in blob_listing.stdout.splitlines() if line.strip()]
    assert blob_records
    assert all(len(record) == 2 and record[0] in {"data", "tree"} for record in blob_records)
    needles = [marker.encode() for marker in markers] + [name.encode() for name in names]
    snapshot_bytes = json.dumps(snapshots).encode()
    for needle in needles:
        assert needle not in snapshot_bytes
    for _kind, blob_id in blob_records:
        result = subprocess.run(
            [*base, "cat", "blob", blob_id],
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, blob_id
        for needle in needles:
            assert needle not in result.stdout, (blob_id, needle)
    return snapshots, [record[1] for record in blob_records]


def _live_pids_for_commandline_fragment(fragment: str):
    encoded = fragment.encode()
    current_pid = os.getpid()
    matches = []
    proc_root = Path("/proc")
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == current_pid:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if encoded in cmdline:
            matches.append(pid)
    return matches


@pytest.mark.integration
def test_repeated_sigterm_mid_real_restic_backup_releases_locks_and_cleans_up(tmp_path):
    if not REAL_RESTIC.is_file():
        pytest.skip("real restic is not installed")
    env = build_environment(tmp_path, expected_repository_id="", selection_entries=("approved_dir",))
    scripts = _integration_scripts(env, tmp_path)
    initialized = _run_controller_cli(env.policy_file, "init", "--confirm-empty-target", mountinfo_path=env.mountinfo)
    assert initialized.returncode == 0, initialized.stderr
    repository_id = initialized.stdout.strip().splitlines()[-1].rsplit("=", 1)[1]
    env.policy["expected_repository_id"] = repository_id
    write_json(env.policy_file, env.policy)

    first = _run_controller_cli(env.policy_file, "backup", "--mode", "complete", mountinfo_path=env.mountinfo)
    assert first.returncode == 0, first.stderr
    state = read_recovery_state(load_controller(), env)
    prior_complete = copy.deepcopy(state["last_complete_backup"])
    prior_complete_timestamp = state["last_complete_success_timestamp"]
    prior_receipts = sorted((env.state_dir / "state" / "receipts").glob("*.json"))
    assert len(prior_receipts) == 1
    prior_receipt_text = prior_receipts[0].read_text()

    canary_dir = tmp_path / "original_source" / "unselected_private"
    canary_dir.mkdir(parents=True)
    (canary_dir / "secret.txt").write_text(UNSELECTED_SENTINEL)
    bulk = env.mount / "approved_dir" / "bulk"
    bulk.mkdir()
    payload = "SYNTHETIC_BULK_ROW_" + ("x" * 64) + "\n"
    for index in range(8000):
        (bulk / f"row-{index:05d}.txt").write_text(payload)

    marker = tmp_path / "backup-wrapper.started"
    wrapper = tmp_path / "restic_wrapper"
    write_text(
        wrapper,
        f"""#!{sys.executable}
import os
import pathlib
import sys
args = sys.argv[1:]
if "backup" in args and "--files-from-verbatim" in args:
    pathlib.Path({str(marker)!r}).write_text("started")
os.execv({str(scripts.restic_shim)!r}, [{str(scripts.restic_shim)!r}, *args])
""",
        0o700,
    )
    env.policy["restic_path"] = str(wrapper)
    write_json(env.policy_file, env.policy)
    managed_policy = _prepare_managed_bundle(env.policy_file, env.root)
    launcher = _controller_launcher_code(
        managed_policy,
        ["backup", "--mode", "complete"],
        mountinfo_path=env.mountinfo,
        runtime_paths=_controller_runtime_paths(env.root),
        overrides={"GRACEFUL_STOP_TIMEOUT_SECONDS": 5, "DESCENDANT_STOP_TIMEOUT_SECONDS": 2},
    )
    environment = dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE="1",
        OFFSITE_BACKUP_POLICY_GENERATION=GENERATION,
    )
    process = subprocess.Popen(
        [sys.executable, "-c", launcher],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    try:
        deadline = time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                pytest.fail(f"controller exited before backup started: {stdout}\n{stderr}")
            time.sleep(0.01)
        assert marker.exists(), "real restic backup did not start"
        locks_dir = scripts.remote_target / "locks"
        lock_deadline = time.monotonic() + 10
        while lock_deadline > time.monotonic():
            if locks_dir.exists() and any(locks_dir.iterdir()):
                break
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                pytest.fail(f"controller exited before repository lock appeared: {stdout}\n{stderr}")
            time.sleep(0.01)
        assert locks_dir.exists() and any(locks_dir.iterdir()), "real restic repository lock did not appear"
        os.kill(process.pid, signal.SIGTERM)
        time.sleep(0.03)
        os.kill(process.pid, signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=20)
        assert process.returncode != 0, stdout + stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
        stop_fake_probe_server(env)

    controller = load_controller()
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior_complete
    assert state["last_complete_success_timestamp"] == prior_complete_timestamp
    assert not controller._pending_promotion_path(env.policy).exists()
    assert not controller._active_operation_path(env.policy).exists()
    assert list(env.runtime_dir.glob("paths-*")) == []
    assert list(env.runtime_dir.glob("include-*")) == []
    receipts = sorted((env.state_dir / "state" / "receipts").glob("*.json"))
    assert receipts == prior_receipts
    assert receipts[0].read_text() == prior_receipt_text
    lock_path = controller._operation_lock_path(env.policy)
    descriptor = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)

    repo_args = [
        str(REAL_RESTIC),
        "--repository-file",
        str(scripts.local_repo_file),
        "--password-file",
        str(env.password_file),
        "--no-cache",
    ]
    listed_locks = subprocess.run(
        [*repo_args, "list", "locks"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert listed_locks.returncode == 0, listed_locks.stdout + listed_locks.stderr
    assert listed_locks.stdout.strip() == ""
    checked = subprocess.run(
        [*repo_args, "check"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    snapshots = _real_restic_snapshots(scripts.local_repo_file, env.password_file)
    promoted = [snapshot for snapshot in snapshots if "state:complete" in snapshot.get("tags", [])]
    assert len(promoted) == 1
    assert promoted[0]["id"] == prior_complete["snapshot_id"]
    assert not any(
        "state:complete" in snapshot.get("tags", []) and snapshot["id"] != prior_complete["snapshot_id"] for snapshot in snapshots
    )

    deadline = time.monotonic() + 5
    while _live_pids_for_commandline_fragment(str(scripts.local_repo_file)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _live_pids_for_commandline_fragment(str(scripts.local_repo_file)) == []
    assert _live_pids_for_commandline_fragment(str(wrapper)) == []
    _decrypted_repository_canary_scan(
        scripts.remote_target,
        env.password_file,
        tmp_path / "canary-scan",
        markers=[UNSELECTED_SENTINEL],
        names=["unselected_private", "secret.txt"],
    )


@pytest.mark.integration
def test_real_restic_promotion_recovery_on_lost_tag_acknowledgement(tmp_path):
    if not REAL_RESTIC.is_file():
        pytest.skip("real restic is not installed")
    env = build_environment(tmp_path, expected_repository_id="", selection_entries=("approved_dir",))
    scripts = _integration_scripts(env, tmp_path)
    initialized = _run_controller_cli(env.policy_file, "init", "--confirm-empty-target", mountinfo_path=env.mountinfo)
    assert initialized.returncode == 0, initialized.stderr
    repository_id = initialized.stdout.strip().splitlines()[-1].rsplit("=", 1)[1]
    env.policy["expected_repository_id"] = repository_id
    write_json(env.policy_file, env.policy)
    first = _run_controller_cli(env.policy_file, "backup", "--mode", "complete", mountinfo_path=env.mountinfo)
    assert first.returncode == 0, first.stderr
    controller = load_controller()
    state = read_recovery_state(controller, env)
    prior_complete = copy.deepcopy(state["last_complete_backup"])
    prior_complete_timestamp = state["last_complete_success_timestamp"]
    complete_receipt = env.state_dir / "state" / "receipts" / f"{prior_complete['run_id']}.json"
    complete_receipt_text = complete_receipt.read_text()

    tag_ran_flag = tmp_path / "tag-ack-wrapper.flag"
    tag_ack_wrapper = tmp_path / "restic_tag_ack_wrapper"
    write_text(
        tag_ack_wrapper,
        f"""#!{sys.executable}
import os
import pathlib
import subprocess
import sys
args = sys.argv[1:]
if "tag" in args and "--add" in args and not pathlib.Path({str(tag_ran_flag)!r}).exists():
    pathlib.Path({str(tag_ran_flag)!r}).write_text("ran")
    subprocess.run([{str(scripts.restic_shim)!r}, *args], check=False)
    raise SystemExit(1)
os.execv({str(scripts.restic_shim)!r}, [{str(scripts.restic_shim)!r}, *args])
""",
        0o700,
    )
    env.policy["restic_path"] = str(tag_ack_wrapper)
    write_json(env.policy_file, env.policy)
    lost_ack = _run_controller_cli(env.policy_file, "backup", "--mode", "pilot", mountinfo_path=env.mountinfo)
    assert lost_ack.returncode != 0
    pending_path = controller._pending_promotion_path(env.policy)
    assert pending_path.exists()
    pending = json.loads(pending_path.read_text())
    assert pending["mode"] == "pilot"
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior_complete
    assert state["last_pilot_backup"] is None
    assert state["operation_failed"]["backup"] == 1

    env.policy["restic_path"] = str(scripts.restic_shim)
    write_json(env.policy_file, env.policy)
    restore_target = tmp_path / "real_recovery_restore"
    restore_target.mkdir(mode=0o700)
    recovered = _run_controller_cli(
        env.policy_file,
        "restore",
        "--snapshot-id",
        prior_complete["snapshot_id"],
        "--target",
        str(restore_target),
        mountinfo_path=env.mountinfo,
    )
    assert recovered.returncode == 0, recovered.stderr
    assert not pending_path.exists()
    state = read_recovery_state(controller, env)
    assert state["last_complete_backup"] == prior_complete
    assert state["last_complete_success_timestamp"] == prior_complete_timestamp
    snapshots = _real_restic_snapshots(scripts.local_repo_file, env.password_file)
    pilot_snapshot = next(
        snapshot
        for snapshot in snapshots
        if f"run:{pending['run_id']}" in snapshot.get("tags", []) and "state:pilot" in snapshot.get("tags", [])
    )
    assert int(pilot_snapshot.get("original", "0") != pending["candidate_id"]) == 0
    promoted_pilot_id = pilot_snapshot["id"]
    assert promoted_pilot_id != pending["candidate_id"]
    assert state["last_pilot_backup"]["snapshot_id"] == promoted_pilot_id
    assert state["last_pilot_backup"]["run_id"] == pending["run_id"]
    assert state["last_pilot_success_timestamp"] > 0
    assert state["operation_failed"]["backup"] == 0
    assert state["last_run_success"]["backup"] == 1
    pilot_receipt_path = env.state_dir / "state" / "receipts" / f"{pending['run_id']}.json"
    assert pilot_receipt_path.exists()
    assert stat.S_IMODE(pilot_receipt_path.stat().st_mode) == 0o600
    assert json.loads(pilot_receipt_path.read_text())["snapshot_id"] == promoted_pilot_id
    assert complete_receipt.read_text() == complete_receipt_text
    assert "candidate" not in pilot_snapshot["tags"]
    assert len([snapshot for snapshot in snapshots if "state:complete" in snapshot.get("tags", [])]) == 1

    tag_fail_flag = tmp_path / "tag-fail-wrapper.flag"
    tag_fail_wrapper = tmp_path / "restic_tag_fail_wrapper"
    write_text(
        tag_fail_wrapper,
        f"""#!{sys.executable}
import os
import pathlib
import sys
args = sys.argv[1:]
if "tag" in args and "--add" in args and not pathlib.Path({str(tag_fail_flag)!r}).exists():
    pathlib.Path({str(tag_fail_flag)!r}).write_text("failed")
    raise SystemExit(1)
os.execv({str(scripts.restic_shim)!r}, [{str(scripts.restic_shim)!r}, *args])
""",
        0o700,
    )
    env.policy["restic_path"] = str(tag_fail_wrapper)
    write_json(env.policy_file, env.policy)
    absent_ack = _run_controller_cli(env.policy_file, "backup", "--mode", "pilot", mountinfo_path=env.mountinfo)
    assert absent_ack.returncode != 0
    pending_path = controller._pending_promotion_path(env.policy)
    assert pending_path.exists()
    unpromoted = json.loads(pending_path.read_text())
    assert unpromoted["mode"] == "pilot"
    prior_pilot_record = copy.deepcopy(state["last_pilot_backup"])
    prior_pilot_timestamp = state["last_pilot_success_timestamp"]
    prior_pilot_receipt = pilot_receipt_path.read_text()

    env.policy["restic_path"] = str(scripts.restic_shim)
    write_json(env.policy_file, env.policy)
    second_target = tmp_path / "real_absent_restore"
    second_target.mkdir(mode=0o700)
    recovered_absent = _run_controller_cli(
        env.policy_file,
        "restore",
        "--snapshot-id",
        prior_complete["snapshot_id"],
        "--target",
        str(second_target),
        mountinfo_path=env.mountinfo,
    )
    assert recovered_absent.returncode == 0, recovered_absent.stderr
    assert not pending_path.exists()
    state = read_recovery_state(controller, env)
    assert state["partial_backup_detected"] == 1
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior_complete
    assert state["last_complete_success_timestamp"] == prior_complete_timestamp
    assert state["last_pilot_backup"] == prior_pilot_record
    assert state["last_pilot_success_timestamp"] == prior_pilot_timestamp
    assert pilot_receipt_path.read_text() == prior_pilot_receipt
    assert not (env.state_dir / "state" / "receipts" / f"{unpromoted['run_id']}.json").exists()
    snapshots = _real_restic_snapshots(scripts.local_repo_file, env.password_file)
    candidate = next(snapshot for snapshot in snapshots if snapshot["id"] == unpromoted["candidate_id"])
    assert "candidate" in candidate["tags"]
    assert "state:pilot" not in candidate["tags"]
    assert len([snapshot for snapshot in snapshots if "state:pilot" in snapshot.get("tags", [])]) == 1


@pytest.mark.integration
def test_hung_restic_escalates_to_process_group_sigkill_without_orphans(tmp_path):
    env = build_environment(tmp_path)
    controller = load_controller()
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    bin_dir = tmp_path / "hung_bin"
    bin_dir.mkdir(mode=0o755)
    started_marker = tmp_path / "hung.started"
    child_pid_marker = tmp_path / "hung.child.pid"
    calls_log = tmp_path / "hung.calls.jsonl"
    restic_script = bin_dir / "restic"
    write_text(
        restic_script,
        f"""#!{sys.executable}
import json
import pathlib
import signal
import subprocess
import sys
import time
args = sys.argv[1:]
with pathlib.Path({str(calls_log)!r}).open("a") as stream:
    stream.write(json.dumps(args) + "\\n")
if "cat" in args and "config" in args:
    print(json.dumps({{"id": {HEX_A!r}}}))
    raise SystemExit(0)
if "backup" in args:
    signal.signal(signal.SIGTERM, lambda *_: None)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pathlib.Path({str(child_pid_marker)!r}).write_text(str(child.pid))
    pathlib.Path({str(started_marker)!r}).write_text("started")
    while True:
        time.sleep(0.2)
raise SystemExit(0)
""",
        0o700,
    )
    env.policy["restic_path"] = str(restic_script)
    write_json(env.policy_file, env.policy)
    start_fake_probe_server(env)
    managed_policy = _prepare_managed_bundle(env.policy_file, env.root)
    launcher = _controller_launcher_code(
        managed_policy,
        ["backup", "--mode", "complete"],
        mountinfo_path=env.mountinfo,
        runtime_paths=_controller_runtime_paths(env.root),
        overrides={"GRACEFUL_STOP_TIMEOUT_SECONDS": 1, "DESCENDANT_STOP_TIMEOUT_SECONDS": 1},
    )
    environment = dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE="1",
        OFFSITE_BACKUP_POLICY_GENERATION=GENERATION,
    )
    process = subprocess.Popen(
        [sys.executable, "-c", launcher],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    try:
        deadline = time.monotonic() + 10
        while not started_marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                pytest.fail(f"controller exited before hung backup started: {stdout}\n{stderr}")
            time.sleep(0.02)
        assert started_marker.exists()
        assert child_pid_marker.exists()
        child_pid = int(child_pid_marker.read_text())
        started = time.monotonic()
        os.kill(process.pid, signal.SIGTERM)
        time.sleep(0.2)
        os.kill(process.pid, signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=15)
        elapsed = time.monotonic() - started
        assert process.returncode != 0, stdout + stderr
        assert elapsed < 8
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
        stop_fake_probe_server(env)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"descendant process {child_pid} survived SIGKILL escalation")
    state = read_recovery_state(controller, env)
    assert state["in_progress"]["backup"] == 0
    assert state["operation_failed"]["backup"] == 1
    assert state["last_run_success"]["backup"] == 0
    assert state["last_complete_backup"] == prior["last_complete_backup"]
    assert state["last_complete_success_timestamp"] == prior["last_complete_success_timestamp"]
    assert not controller._pending_promotion_path(env.policy).exists()
    assert not controller._active_operation_path(env.policy).exists()
    assert list(env.runtime_dir.glob("paths-*")) == []
    assert list(env.runtime_dir.glob("include-*")) == []
    calls = [json.loads(line) for line in calls_log.read_text().splitlines() if line]
    assert any("backup" in call for call in calls)
    assert all("unlock" not in call for call in calls)
    lock_path = controller._operation_lock_path(env.policy)
    descriptor = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def test_pending_promotion_remote_repository_mismatch_fails_closed_without_mutation(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    state_path = controller._recovery_state_path(env.policy)
    original_state = state_path.read_text()
    original_metrics = "ORIGINAL_METRICS\n"
    env.metrics_file.write_text(original_metrics)
    pending = _write_pending_promotion(controller, env)
    pending_path = controller._pending_promotion_path(env.policy)
    original_pending = pending_path.read_text()
    require_calls = []
    query_calls = []

    def mismatched_repository(policy, *, not_after=None):
        require_calls.append(not_after)
        return {"id": HEX_B}

    def unexpected_query(policy, *selector, **kwargs):
        query_calls.append((selector, kwargs))
        raise AssertionError("Snapshot query must not run when repository identity mismatches")

    monkeypatch.setattr(controller, "require_expected_repository", mismatched_repository)
    monkeypatch.setattr(controller, "_query_snapshots", unexpected_query)
    with pytest.raises(controller.BackupError) as error:
        controller.check(env.policy)
    assert error.value.code == "promotion_recovery_failed"
    assert len(require_calls) == 1
    assert require_calls[0] is not None
    assert require_calls[0] > time.monotonic()
    assert query_calls == []
    assert pending["repository_id"] == env.policy["expected_repository_id"]
    assert pending_path.read_text() == original_pending
    assert state_path.read_text() == original_state
    assert env.metrics_file.read_text() == original_metrics
    assert not controller._active_operation_path(env.policy).exists()


def test_pending_promotion_recovery_passes_operation_deadline_to_probe_and_query(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    state_path = controller._recovery_state_path(env.policy)
    original_state = state_path.read_text()
    original_metrics = "ORIGINAL_METRICS\n"
    env.metrics_file.write_text(original_metrics)
    pending = _write_pending_promotion(controller, env)
    pending_path = controller._pending_promotion_path(env.policy)
    original_pending = pending_path.read_text()
    require_calls = []
    query_calls = []

    def matching_repository(policy, *, not_after=None):
        require_calls.append(not_after)
        return {"id": pending["repository_id"]}

    def timed_out_query(policy, *selector, not_after=None):
        query_calls.append((selector, not_after))
        raise controller.CommandTimeout("restic", 5)

    monkeypatch.setattr(controller, "require_expected_repository", matching_repository)
    monkeypatch.setattr(controller, "_query_snapshots", timed_out_query)
    with pytest.raises(controller.BackupError) as error:
        controller.check(env.policy)
    assert error.value.code == "promotion_recovery_failed"
    assert len(require_calls) == 1
    assert len(query_calls) == 1
    selector, query_not_after = query_calls[0]
    assert selector == ("--tag", f"run:{pending['run_id']}")
    assert require_calls[0] is not None
    assert query_not_after == require_calls[0]
    assert query_not_after > time.monotonic()
    assert query_not_after - time.monotonic() <= env.policy["check_timeout_seconds"]
    assert pending_path.read_text() == original_pending
    assert state_path.read_text() == original_state
    assert env.metrics_file.read_text() == original_metrics
    assert not controller._active_operation_path(env.policy).exists()


def test_sigterm_inside_graceful_stop_during_probe_retry_timeout_prevents_retry(tmp_path, controller, monkeypatch):
    controller._reset_shutdown_state()
    env = build_environment(tmp_path)
    env.policy["probe_timeout_seconds"] = 5
    env.policy["probe_max_retries"] = 3
    env.policy["probe_retry_delay_seconds"] = 3
    popen_calls = []
    sleeps = []

    class FakeProcess:
        pid = 4321
        returncode = None
        stdout = None
        stderr = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            raise controller.subprocess.TimeoutExpired(cmd="restic", timeout=timeout)

    def fake_popen(*args, **kwargs):
        popen_calls.append((args, kwargs))
        return FakeProcess()

    def graceful_stop_with_sigterm(_process):
        with controller._shutdown_critical_section():
            controller._handle_termination_signal(signal.SIGTERM, None)
            controller._handle_termination_signal(signal.SIGTERM, None)

    monkeypatch.setattr(controller.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(controller.time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(controller, "_graceful_stop_process", graceful_stop_with_sigterm)
    try:
        with pytest.raises(controller.TerminationRequested):
            controller.probe_repository(env.policy)
        assert len(popen_calls) == 1
        assert sleeps == []
        assert controller._SHUTDOWN_STATE.signal_count == 2
        assert controller._SHUTDOWN_STATE.termination_requested is True
        assert controller._SHUTDOWN_STATE.interruption_raised is True
        assert controller._SHUTDOWN_STATE.critical_depth == 0
    finally:
        controller._reset_shutdown_state()


def test_init_refuses_pending_promotion_fail_closed_without_mutation(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path, expected_repository_id="")
    pending = _write_pending_promotion(controller, env)
    pending_path = controller._pending_promotion_path(env.policy)
    original_pending = pending_path.read_text()
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.init_repository(env.policy, True)
    assert error.value.code == "promotion_recovery_failed"
    assert pending["mode"] == "complete"
    assert pending_path.read_text() == original_pending
    assert fake.calls == []
    assert not controller._recovery_state_path(env.policy).exists()
    assert not env.metrics_file.exists()
    assert not controller._active_operation_path(env.policy).exists()


def test_parse_proc_stat_starttime_handles_nested_parentheses_and_spaces(controller):
    fields = " ".join(str(field) for field in range(1, 19))
    stat_line = f"1234 (restic (worker) 1) S {fields} 424242 19 20\n"
    assert controller._parse_proc_stat_starttime(stat_line) == 424242
    assert controller._parse_proc_stat_starttime("1234 (restic worker) S 1 2 3") is None
    assert controller._parse_proc_stat_starttime(None) is None


@pytest.mark.parametrize(
    ("cgroup_path", "expect_lingering"),
    [
        ("/synthetic/not-matching", False),
        ("/system.slice/offsite-backup-backup.service", True),
    ],
)
def test_cgroup_cleanup_boot_id_change_skips_stale_pid_match_but_checks_managed_cgroups(
    tmp_path,
    controller,
    monkeypatch,
    cgroup_path,
    expect_lingering,
):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    prior = prior_recovery_state(controller)
    prior["in_progress"]["backup"] = 1
    seed_recovery_state(controller, env, prior)
    state_path = controller._recovery_state_path(env.policy)
    state_text = state_path.read_text()
    proc_root = _package_b_fake_proc_root(
        controller,
        monkeypatch,
        tmp_path,
        current_cgroup="/system.slice/offsite-backup-check.service",
    )
    boot_id_path = proc_root / "sys" / "kernel" / "random" / "boot_id"
    boot_id_path.parent.mkdir(parents=True)
    boot_id_path.write_text("new-boot-id\n")
    _write_fake_proc_entry(proc_root, 9104, cgroup_path=cgroup_path, starttime=424242)
    lease = _active_lease_payload(
        operation="backup",
        pid=9104,
        proc_starttime=424242,
        cgroup_path="/synthetic/previous-cgroup",
    )
    lease["boot_id"] = "old-boot-id"
    write_json(controller._active_operation_path(env.policy), lease, 0o600)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    if expect_lingering:
        with pytest.raises(controller.BackupError) as error:
            controller.check(env.policy)
        assert error.value.code == "lingering_cgroup_processes"
        assert fake.calls == []
        assert state_path.read_text() == state_text
    else:
        controller.check(env.policy)
        state = read_recovery_state(controller, env)
        assert state["in_progress"]["backup"] == 0
        assert state["operation_failed"]["backup"] == 1
        assert state["last_complete_backup"] == prior["last_complete_backup"]
        assert not controller._active_operation_path(env.policy).exists()
