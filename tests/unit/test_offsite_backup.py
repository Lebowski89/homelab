"""Behavioural coverage for the encrypted off-site Restic backup role."""

import ast
import contextlib
import copy
import dataclasses
import fcntl
import fnmatch
import hashlib
import importlib.util
import io
import json
import logging
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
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


def load_apply_helper():
    spec = importlib.util.spec_from_file_location("offsite_backup_apply_config", APPLY_HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_text(path: Path, content: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(mode)


def write_json(path: Path, value, mode: int = 0o600) -> None:
    write_text(path, json.dumps(value, indent=2) + "\n", mode)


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
    approved = mount / "approved_dir"
    (approved / "nested").mkdir(parents=True)
    if mount_file_contents:
        (approved / "doc.txt").write_text(DOC_CONTENT)
        (approved / "nested" / "photo.bin").write_text(PHOTO_CONTENT)
        (mount / "standalone.txt").write_text(STANDALONE_CONTENT)
        unselected = mount / "unselected_private"
        unselected.mkdir()
        (unselected / "secret.txt").write_text(UNSELECTED_SENTINEL)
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
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(f"4242 1 0:50 / {mount} ro,relatime shared:1 - zfs {source_dataset}@{snapshot_name} ro,noatime\n")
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
        "snapshot_host": "offsite-backup",
        "expected_repository_id": expected_repository_id,
        "source": {
            "pool": source_pool,
            "pool_guid": source_pool_guid,
            "dataset": source_dataset,
            "mountpoint": str(mount),
            "view_mode": "snapshot_view",
            "live_mountpoint": "",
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
        "check_read_data_subset": "1%",
        "rclone_timeout": "60s",
        "rclone_contimeout": "30s",
        "rclone_retries": 3,
        "rclone_low_level_retries": 5,
    }
    policy_file = tmp_path / "policy.json"
    write_json(policy_file, policy)
    return SimpleNamespace(
        root=tmp_path,
        mount=mount,
        config_dir=config_dir,
        lock_dir=lock_dir,
        lock_file=lock_file,
        snapshot_name=snapshot_name,
        snapshot_guid=snapshot_guid,
        snapshot_creation=snapshot_creation,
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
    )


def install_zpool_execute(
    controller,
    monkeypatch,
    policy_env,
    *,
    response=None,
    zfs_response=None,
    error=None,
):
    calls = []

    def fake_execute(argv, *, timeout, env=None):
        calls.append((list(argv), timeout, dict(env or {})))
        if error is not None:
            raise error
        source = policy_env.policy["source"]
        assert env is not None
        assert env.get("RCLONE_CONFIG") == policy_env.policy["rclone_config_file"]
        assert env.get("RESTIC_CACHE_DIR") == policy_env.policy["cache_dir"]
        assert timeout == policy_env.policy["probe_timeout_seconds"]
        if argv[0] == policy_env.policy["zpool_path"]:
            assert argv[1:] == [
                "list",
                "-H",
                "-p",
                "-o",
                "name,guid,health,cap,free",
                source["pool"],
            ]
            if response is not None:
                return response
            return f"{source['pool']}\t{source['pool_guid']}\tONLINE\t12%\t1000000000000\n".encode()
        if argv[0] == policy_env.policy["zfs_path"]:
            snapshot_name = policy_env.snapshot_name
            assert argv[1:] == [
                "get",
                "-H",
                "-p",
                "-o",
                "property,value",
                "type,guid,creation",
                f"{source['dataset']}@{snapshot_name}",
            ]
            if zfs_response is not None:
                return zfs_response
            return (f"type\tsnapshot\nguid\t{policy_env.snapshot_guid}\ncreation\t{policy_env.snapshot_creation}\n").encode()
        raise AssertionError(f"Unexpected execute invocation: {argv}")

    monkeypatch.setattr(controller, "execute", fake_execute)
    return calls


def install_identity_execute(controller, monkeypatch, env, **kwargs):
    calls = install_zpool_execute(controller, monkeypatch, env, **kwargs)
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
                self.promoted_query_args = args
                if self.promoted_records is not None:
                    return json.dumps(self.promoted_records).encode()
                tag = args[args.index("--tag") + 1]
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
def controller():
    return load_controller()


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
    assert snapshot.mount_id == 4242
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
    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} ro,relatime shared:1 - {fstype} {source} ro,noatime\n")
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"


def test_verify_source_identity_rejects_bind_mounted_subtree_mount_root(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
    env.mountinfo.write_text(f"4242 1 0:50 /subdir {env.mount} ro,relatime shared:1 - zfs {DATASET}@{env.snapshot_name} ro,noatime\n")
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"


def test_verify_source_identity_rejects_symlink_mountpoint_and_ancestor(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    link_mount = tmp_path / "symlink_mount"
    link_mount.symlink_to(env.mount, target_is_directory=True)
    env.policy["source"]["mountpoint"] = str(link_mount)
    env.mountinfo.write_text(f"4242 1 0:50 / {link_mount} ro,relatime shared:1 - zfs {DATASET}@{env.snapshot_name} ro,noatime\n")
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
        f"4242 1 0:50 / {link_parent / 'nested'} ro,relatime shared:1 - zfs {DATASET}@{env2.snapshot_name} ro,noatime\n"
    )
    env2.selection_file.write_text(json.dumps({"version": 1, "entries": ["standalone.txt"]}))
    env2.selection_file.chmod(0o640)
    install_identity_execute(controller, monkeypatch, env2)
    with pytest.raises(controller.BackupError) as error2:
        controller.verify_source_identity(env2.policy)
    assert error2.value.code == "source_identity_mismatch"


def test_selection_rejects_symlink_entry_and_escaping_symlinks(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)

    link_file = env.mount / "linked.txt"
    link_file.symlink_to("approved_dir/doc.txt")
    write_text(env.selection_file, json.dumps({"version": 1, "entries": ["linked.txt"]}), 0o640)
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "invalid_selection"
    assert "approved_dir" not in str(error.value)

    write_text(env.selection_file, json.dumps({"version": 1, "entries": ["approved_dir"]}), 0o640)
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
        f"4242 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET}@{env.snapshot_name} ro,noatime\n"
        f"4343 4242 0:51 / {child_mount} ro,relatime - zfs {DATASET}/child ro,noatime\n"
    )
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"

    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET}@{env.snapshot_name} ro,noatime\n")
    real_lstat = os.lstat
    target_child = env.mount / "approved_dir" / "doc.txt"

    def altered_lstat(path, *args, **kwargs):
        result = real_lstat(path, *args, **kwargs)
        if Path(path) == target_child:
            values = list(result)
            values[2] = result.st_dev + 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(controller.os, "lstat", altered_lstat)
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
        expected_code = "source_changed"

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


def test_multiday_initial_seeding_succeeds_past_start_age_and_records_retention_metric(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    install_identity_execute(controller, monkeypatch, env)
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
    result = controller.backup(env.policy, "complete")
    assert result == HEX_C
    state = read_recovery_state(controller, env)
    assert state["last_run_success"]["backup"] == 1
    assert state["source_snapshot_age_seconds"] >= 700000
    assert state["source_snapshot_retention_exceeded"] == 1
    metrics = parse_metrics(env.metrics_file.read_text())
    assert metrics["offsite_backup_source_snapshot_age_seconds"] >= 700000
    assert metrics["offsite_backup_source_snapshot_retention_exceeded"] == 1
    assert len(fake.operation_calls("tag")) == 1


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
        ("live_dataset", "invalid_resume_approval"),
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
        env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} rw,relatime shared:1 - zfs {DATASET} rw,noatime\n")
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
    zpool_calls = []
    outer_env = env

    def fake_execute(argv, *, timeout, env=None):
        assert env is not None
        if argv[0] == outer_env.policy["zpool_path"]:
            zpool_calls.append(timeout)
            if len(zpool_calls) == 1:
                return f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t12%\t1000000000000\n".encode()
            if scenario == "capacity":
                return f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t85%\t1000000000000\n".encode()
            if scenario == "free":
                return f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t12%\t1000000\n".encode()
            if scenario == "health":
                return f"{POOL_NAME}\t{POOL_GUID}\tDEGRADED\t12%\t1000000000000\n".encode()
            return f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t12%\t1000000000000\n".encode()
        if argv[0] == outer_env.policy["zfs_path"]:
            return (f"type\tsnapshot\nguid\t{outer_env.snapshot_guid}\ncreation\t{outer_env.snapshot_creation}\n").encode()
        raise AssertionError(f"Unexpected execute invocation: {argv}")

    monkeypatch.setattr(controller, "execute", fake_execute)
    monkeypatch.setattr(controller, "MOUNTINFO_PATH", env.mountinfo)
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
        fake_obj.backup_watchdog()

    fake.backup_callback = trigger_mid_backup_watchdog
    monkeypatch.setattr(controller, "run_restic", fake)
    expected_codes = {
        "capacity": "pool_capacity_exceeded",
        "free": "pool_capacity_exceeded",
        "health": "source_identity_mismatch",
        "retention": "snapshot_retention_exceeded",
    }
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == expected_codes[scenario]
    assert len(zpool_calls) >= 2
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
    zpool_calls = []
    outer_env = env

    def fake_execute(argv, *, timeout, env=None):
        assert env is not None
        if argv[0] == outer_env.policy["zpool_path"]:
            zpool_calls.append(timeout)
            if len(zpool_calls) == 1:
                return f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t12%\t1000000000000\n".encode()
            return f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t85%\t1000000000000\n".encode()
        if argv[0] == outer_env.policy["zfs_path"]:
            return (f"type\tsnapshot\nguid\t{outer_env.snapshot_guid}\ncreation\t{outer_env.snapshot_creation}\n").encode()
        raise AssertionError(f"Unexpected execute invocation: {argv}")

    monkeypatch.setattr(controller, "execute", fake_execute)
    monkeypatch.setattr(controller, "MOUNTINFO_PATH", env.mountinfo)
    fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.backup(env.policy, "complete")
    assert error.value.code == "pool_capacity_exceeded"
    assert len(zpool_calls) == 2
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

    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} rw,relatime shared:1 - zfs {DATASET}@{env.snapshot_name} ro,noatime\n")
    with pytest.raises(controller.BackupError) as writable:
        controller.verify_source_identity(env.policy)
    assert writable.value.code == "source_not_read_only"

    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET} ro,noatime\n")
    with pytest.raises(controller.BackupError) as live:
        controller.verify_source_identity(env.policy)
    assert live.value.code == "source_identity_mismatch"

    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET}@unexpected ro,noatime\n")
    with pytest.raises(controller.BackupError) as name_error:
        controller.verify_source_identity(env.policy)
    assert name_error.value.code == "snapshot_name_invalid"
    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET}@{env.snapshot_name} ro,noatime\n")

    now = int(time.time())
    env.snapshot_creation = now - 700000
    with pytest.raises(controller.BackupError) as stale:
        controller.verify_source_identity(env.policy, stage="pre")
    assert stale.value.code == "snapshot_stale"
    stale_post = controller.verify_source_identity(env.policy, stage="post")
    assert stale_post.snapshot_retention_exceeded is True
    assert stale_post.snapshot_age_seconds >= 700000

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


def test_live_dataset_mode_preserves_legacy_identity_checks_without_snapshot_probe(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    env.policy["source"]["view_mode"] = "live_dataset"
    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} rw,relatime shared:1 - zfs {DATASET} rw,noatime\n")
    calls = install_identity_execute(controller, monkeypatch, env)
    snapshot = controller.verify_source_identity(env.policy)
    assert snapshot.view_mode == "live_dataset"
    assert snapshot.snapshot_name is None and snapshot.snapshot_guid is None
    assert snapshot.snapshot_creation is None and snapshot.snapshot_age_seconds is None
    assert snapshot.snapshot_retention_exceeded is False
    assert all(call[0][0] == env.policy["zpool_path"] for call in calls)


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


def test_main_acquires_lock_before_repository_policy_validation(tmp_path, controller, caplog):
    env = build_environment(tmp_path)
    env.policy["lock_wait_seconds"] = 0
    env.policy["repository_file"] = str(tmp_path / "missing_repository_file")
    write_json(env.policy_file, env.policy)
    holder = os.open(env.lock_file, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            assert controller.main(["--config", str(env.policy_file), "check"]) == 1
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
    original_bootstrap = controller._read_lock_bootstrap

    def drifting_bootstrap(config_path):
        result = original_bootstrap(config_path)
        policy = json.loads(env.policy_file.read_text())
        policy["lock_file"] = str(drift_lock)
        write_json(env.policy_file, policy)
        return result

    monkeypatch.setattr(controller, "_read_lock_bootstrap", drifting_bootstrap)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(env.policy_file), "check"]) == 1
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

        def fake_restic(policy, *args, timeout):
            calls.append(args)
            if args[:2] == ("cat", "config"):
                if sum(1 for call in calls if call[:2] == ("cat", "config")) == 1:
                    raise controller.CommandFailure("restic", 10)
                return json.dumps({"id": HEX_A}).encode()
            if args[0] == "init":
                return b""
            raise AssertionError(args)

        monkeypatch.setattr(controller, "run_restic", fake_restic)
        monkeypatch.setattr(controller, "execute", lambda argv, *, timeout, env=None: b"")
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
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(env.policy_file), "init"]) == 1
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
        lambda argv, *, timeout, env=None: lsf_calls.append(argv) or b"",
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
    assert controller.main(["--config", str(env.policy_file), "init", "--confirm-empty-target"]) == 0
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

    def fake_lsf(argv, *, timeout, env=None):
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

    def fake_restic(policy, *args, timeout):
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

    def fake_execute(argv, *, timeout, env=None):
        lsf_calls.append(list(argv))
        return b""

    monkeypatch.setattr(controller, "run_restic", fake_restic)
    monkeypatch.setattr(controller, "execute", fake_execute)
    assert controller.main(["--config", str(env.policy_file), "init", "--confirm-empty-target"]) == 0
    assert f"OFFSITE_BACKUP_RESULT=INITIALIZED REPOSITORY_ID={HEX_A}" in capsys.readouterr().out
    assert len(lsf_calls) == 1
    assert [call[0] for call in calls] == ["cat", "init", "cat"]
    assert init_timeouts == [120]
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
    assert receipt["source_identity"]["mount_id"] == 4242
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
    with caplog.at_level(logging.ERROR):
        result = controller.main(
            [
                "--config",
                str(env.policy_file),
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
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert controller.main(["--config", str(env.policy_file), "check"]) == 1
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
        ("backup", "21900s", "backup --mode complete"),
        ("pilot-backup", "21900s", "backup --mode pilot"),
        ("check", "7500s", "check"),
    ],
)
@pytest.mark.parametrize("live_mountpoint", ["/srv/synthetic-live", ""])
def test_service_and_timer_templates_render_with_strict_undefined(operation, expected_timeout, expected_exec, live_mountpoint):
    defaults = yaml.safe_load(DEFAULTS.read_text())
    context = dict(defaults)
    context["offsite_backup_operation"] = operation
    context["offsite_backup_source_mountpoint"] = "/srv/synthetic-source"
    context["offsite_backup_source_live_mountpoint"] = live_mountpoint
    context["offsite_backup_lock_file"] = "/var/lib/offsite-backup-lock/operation.lock"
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
    assert "Requires=" not in service
    assert "Wants=network-online.target" in lines
    assert "After=network-online.target" in lines
    assert not any("skynet-storage-optional-boot.service" in line for line in lines)
    expected_lines = [
        "Type=oneshot",
        "User=offsite-backup",
        "Group=offsite-backup",
        "UMask=0077",
        "RuntimeDirectory=offsite-backup",
        "RuntimeDirectoryMode=0700",
        "CacheDirectory=offsite-backup",
        "CacheDirectoryMode=0700",
        "Environment=RESTIC_CACHE_DIR=/var/cache/offsite-backup",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        "PrivateTmp=yes",
        "PrivateMounts=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "DevicePolicy=closed",
        "ReadOnlyPaths=/etc/offsite-backup",
        "ReadWritePaths=/var/lib/offsite-backup-lock/operation.lock /var/lib/offsite-backup /var/cache/offsite-backup /var/lib/node_exporter/textfile_collector_offsite_backup",
        "Nice=10",
        "IOSchedulingClass=best-effort",
        "IOSchedulingPriority=6",
        f"TimeoutStartSec={expected_timeout}",
        f"ExecStart=/usr/local/sbin/offsite-backup --config /etc/offsite-backup/policy.json {expected_exec}",
    ]
    assert lines.count("Nice=10") == 1
    assert "Nice=10" in lines
    inaccessible_line = next(line for line in lines if line.startswith("InaccessiblePaths="))
    expected_inaccessible = [
        "-/etc/app-state-backup",
        "-/etc/restic",
        "-/var/backups",
        "-/var/lib/app-state-backup",
        "-/var/lib/postgres-logical-backup-remote",
    ]
    if operation == "check":
        expected_inaccessible.append("-/srv/synthetic-source")
    if live_mountpoint:
        expected_inaccessible.append("-" + live_mountpoint)
    assert inaccessible_line.split("=", 1)[1].split() == expected_inaccessible
    assert "Nice=10" not in inaccessible_line
    assert not any(token.endswith("Nice=10") for token in inaccessible_line.split("=", 1)[1].split())
    rw_line = next(line for line in lines if line.startswith("ReadWritePaths="))
    assert rw_line.split("=", 1)[1].split() == [
        "/var/lib/offsite-backup-lock/operation.lock",
        "/var/lib/offsite-backup",
        "/var/cache/offsite-backup",
        "/var/lib/node_exporter/textfile_collector_offsite_backup",
    ]
    assert "/var/lib/offsite-backup-lock " not in rw_line
    if operation == "check":
        assert "DeviceAllow=/dev/zfs r" not in lines
        assert "ReadOnlyPaths=-/srv/synthetic-source" not in lines
    else:
        expected_lines.append("DeviceAllow=/dev/zfs r")
        expected_lines.append("ReadOnlyPaths=-/srv/synthetic-source")
    for expected in expected_lines:
        assert expected in lines, expected
    assert "ReadWritePaths=" in service
    assert "ReadWritePaths=/var/lib/node_exporter/textfile_collector " not in service
    assert "textfile_collector_offsite_backup" in service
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
        "Install off-site backup configuration applier helper",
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

    helper_copy = task_named(setup_tasks, "Install off-site backup configuration applier helper")
    assert helper_copy["when"] == "not ansible_check_mode"
    assert helper_copy["ansible.builtin.copy"]["src"] == "offsite-backup-apply-config.py"
    assert helper_copy["ansible.builtin.copy"]["follow"] is False
    plan_task = task_named(setup_tasks, "Build off-site backup configuration apply plan")
    assert plan_task["when"] == "not ansible_check_mode"
    policy_template = plan_task["vars"]["offsite_backup_policy_json"]
    assert "capacity_check_interval_seconds" in policy_template
    assert "offsite_backup_source_capacity_check_interval_seconds" in policy_template
    for resume_name in (
        "offsite_backup_resume_snapshot_guid",
        "offsite_backup_resume_repository_id",
        "offsite_backup_resume_selection_sha256",
    ):
        assert resume_name not in policy_template
        assert resume_name not in setup_source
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
    helper_position = names.index("Install off-site backup configuration applier helper")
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
    sandbox_properties = [
        "User=",
        "Group=",
        "UMask=0077",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "AmbientCapabilities=",
        "PrivateTmp=yes",
        "PrivateMounts=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "DevicePolicy=closed",
        "ReadOnlyPaths=",
        "ReadWritePaths=",
        "InaccessiblePaths=-",
        "RuntimeDirectory=offsite-backup",
        "RuntimeDirectoryMode=0700",
        "CacheDirectory=offsite-backup",
        "CacheDirectoryMode=0700",
        "Environment=RESTIC_CACHE_DIR=/var/cache/offsite-backup",
    ]
    action_context = {
        "offsite_backup_user": "offsite-backup",
        "offsite_backup_group": "offsite-backup",
        "offsite_backup_config_dir": "/etc/offsite-backup",
        "offsite_backup_lock_file": "/var/lib/offsite-backup-lock/operation.lock",
        "offsite_backup_state_dir": "/var/lib/offsite-backup",
        "offsite_backup_cache_dir": "/var/cache/offsite-backup",
        "offsite_backup_metrics_dir": "/var/lib/node_exporter/textfile_collector_offsite_backup",
        "offsite_backup_source_mountpoint": "/srv/synthetic-source",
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
        "offsite_backup_resume_snapshot_guid": "2000000000000001",
        "offsite_backup_resume_repository_id": HEX_A,
        "offsite_backup_resume_selection_sha256": HEX_B,
    }
    init_task = task_named(action_tasks, "Initialize encrypted off-site backup repository in hardened transient unit")
    init_argv = render_jinja_literal(init_task["ansible.builtin.command"]["argv"], **action_context)
    init_argv_text = " ".join(init_argv)
    assert init_argv[0] == "systemd-run"
    for flag in ("--wait", "--collect", "--pipe", "--quiet"):
        assert flag in init_argv
    for prop in sandbox_properties:
        assert prop in init_argv_text, prop
    assert any(arg.startswith("--property=InaccessiblePaths=-/srv/synthetic-source") for arg in init_argv)
    assert any("-/srv/synthetic-live" in arg for arg in init_argv if arg.startswith("--property=InaccessiblePaths="))
    init_rw = next(arg for arg in init_argv if arg.startswith("--property=ReadWritePaths="))
    assert "/var/lib/offsite-backup-lock/operation.lock " in init_rw
    assert "/var/lib/offsite-backup-lock " not in init_rw
    assert "--property=TimeoutStartSec=420s" in init_argv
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
    inferred_properties = [
        "--property=DevicePolicy=closed",
        "--property=DeviceAllow=/dev/zfs r",
        "--property=ReadOnlyPaths=/etc/offsite-backup -/srv/synthetic-source",
        "--property=ReadWritePaths=/var/lib/offsite-backup-lock/operation.lock "
        "/var/lib/offsite-backup /var/cache/offsite-backup "
        "/var/lib/node_exporter/textfile_collector_offsite_backup",
        "--property=TimeoutStartSec=21900s",
        "--property=Nice=10",
        "--property=IOSchedulingClass=best-effort",
        "--property=IOSchedulingPriority=6",
    ]
    for expected_property in inferred_properties:
        assert expected_property in resumed_argv, expected_property
    resumed_inaccessible = next(arg for arg in resumed_argv if arg.startswith("--property=InaccessiblePaths="))
    for hidden in (
        "-/srv/synthetic-live",
        "-/etc/app-state-backup",
        "-/etc/restic",
        "-/var/backups",
        "-/var/lib/app-state-backup",
        "-/var/lib/postgres-logical-backup-remote",
    ):
        assert hidden in resumed_inaccessible
    assert "-/srv/synthetic-source" not in resumed_inaccessible
    assert resumed_argv[-13:] == [
        "--",
        "/usr/local/sbin/offsite-backup",
        "--config",
        "/etc/offsite-backup/policy.json",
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
    assert "--property=ReadOnlyPaths=/etc/offsite-backup /srv/manifest.json" in verify_argv
    assert (
        "--property=ReadWritePaths=/var/lib/offsite-backup-lock/operation.lock /var/lib/offsite-backup "
        "/var/cache/offsite-backup /var/lib/node_exporter/textfile_collector_offsite_backup /srv/verify-target"
    ) in verify_argv
    assert any(arg.startswith("--property=InaccessiblePaths=-/srv/synthetic-source") for arg in verify_argv)
    assert any("-/srv/synthetic-live" in arg for arg in verify_argv if arg.startswith("--property=InaccessiblePaths="))
    assert "--property=TimeoutStartSec=7500s" in verify_argv
    assert verify_argv[-7:] == [
        "restore-verify",
        "--snapshot-id",
        HEX_C,
        "--target",
        "/srv/verify-target",
        "--expected-manifest",
        "/srv/manifest.json",
    ]
    assert verify_argv[verify_argv.index("--expected-manifest") + 1] == "/srv/manifest.json"
    assert "--representative" not in verify_argv
    representative_context = dict(action_context, offsite_backup_restore_representative=True)
    representative_argv = render_jinja_literal(verify_task["ansible.builtin.command"]["argv"], **representative_context)
    assert representative_argv[-1] == "--representative"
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
    assert controller.main(["--config", str(env.policy_file), "check"]) == 0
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
    monkeypatch.setattr(controller, "execute", lambda argv, *, timeout, env=None: lsf_calls.append(argv) or b"")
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


def _helper_plan(workspace, *, uid=None, gid=None, reseed=False, rclone_content="NEW_TOKEN_SENTINEL\n"):
    uid = os.getuid() if uid is None else uid
    gid = os.getgid() if gid is None else gid
    return {
        "lock_file": str(workspace.lock_file),
        "state_dir": str(workspace.state),
        "files": [
            {
                "path": str(workspace.config / "repository"),
                "content": "rclone:gdrive-offsite:offsite/repo\n",
                "uid": uid,
                "gid": gid,
                "mode": "0640",
                "privileged": True,
            },
            {
                "path": str(workspace.config / "repository.password"),
                "content": "PASSWORD_SENTINEL_do_not_print\n",
                "uid": uid,
                "gid": gid,
                "mode": "0640",
                "privileged": True,
            },
            {
                "path": str(workspace.config / "policy.json"),
                "content": "{}\n",
                "uid": uid,
                "gid": gid,
                "mode": "0640",
                "privileged": True,
            },
            {
                "path": str(workspace.state / "rclone" / "rclone.conf"),
                "content": rclone_content,
                "uid": uid,
                "gid": gid,
                "mode": "0600",
                "privileged": False,
                "only_if_absent_or_reseed": True,
                "reseed": reseed,
            },
            {
                "path": str(workspace.bin_dir / "offsite-backup"),
                "content": "#!/usr/bin/python3\n",
                "uid": uid,
                "gid": gid,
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
            return helper.main(), stdout.getvalue(), stderr.getvalue()
    finally:
        sys.stdin = original_stdin


def test_apply_config_helper_atomic_apply_preserve_reseed_and_sanitized_summary(tmp_path):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 0, stderr
    summary = json.loads(stdout)
    assert summary == {"changed": True, "updated_count": 5}
    assert "PASSWORD_SENTINEL" not in stdout
    assert str(workspace.config) not in stdout
    assert str(workspace.root) not in stdout
    assert (workspace.config / "repository").read_text() == "rclone:gdrive-offsite:offsite/repo\n"
    assert stat.S_IMODE((workspace.config / "repository").stat().st_mode) == 0o640
    assert stat.S_IMODE((workspace.state / "rclone" / "rclone.conf").stat().st_mode) == 0o600
    assert (workspace.bin_dir / "offsite-backup").read_text().startswith("#!")

    rclone_config = workspace.state / "rclone" / "rclone.conf"
    rclone_config.write_text("REFRESHED_TOKEN_SENTINEL\n")
    rclone_config.chmod(0o600)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 0, stderr
    assert json.loads(stdout) == {"changed": False, "updated_count": 0}
    assert rclone_config.read_text() == "REFRESHED_TOKEN_SENTINEL\n"
    rclone_config.chmod(0o644)
    code, stdout, _ = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 0 and json.loads(stdout) == {"changed": True, "updated_count": 1}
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
    protected_target = workspace.config / "repository"
    if symlink_case == "config_dir":
        real_config = tmp_path / "real_config"
        real_config.mkdir(mode=0o750)
        workspace.config.rmdir()
        workspace.config.symlink_to(real_config, target_is_directory=True)
        protected_target = real_config / "repository"
    elif symlink_case == "state_dir_subdir":
        shutil.rmtree(workspace.state / "state")
        (workspace.state / "state").symlink_to(outside, target_is_directory=True)
    elif symlink_case == "receipts_dir":
        shutil.rmtree(workspace.state / "state" / "receipts")
        (workspace.state / "state" / "receipts").symlink_to(outside, target_is_directory=True)
    elif symlink_case == "rclone_dir":
        shutil.rmtree(workspace.state / "rclone")
        (workspace.state / "rclone").symlink_to(outside, target_is_directory=True)
    elif symlink_case == "repository_target":
        protected_target.symlink_to(outside_file)
    elif symlink_case == "rclone_target":
        rclone_config = workspace.state / "rclone" / "rclone.conf"
        rclone_config.symlink_to(outside_file)
    elif symlink_case == "script_target":
        script = workspace.bin_dir / "offsite-backup"
        script.symlink_to(outside_file)
    else:
        real_parent = tmp_path / "real_parent"
        real_parent.mkdir(mode=0o750)
        workspace.config.rmdir()
        link_parent = tmp_path / "link_parent"
        link_parent.symlink_to(real_parent, target_is_directory=True)
        workspace.config = link_parent / "config"
        protected_target = real_parent / "config" / "repository"
        outside.mkdir(exist_ok=True)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 1
    assert stdout == ""
    assert "symlink" in stderr.lower() or "missing" in stderr.lower()
    assert outside_file.read_text() == "OUTSIDE_UNCHANGED\n"
    if symlink_case not in ("repository_target", "rclone_target", "script_target"):
        assert not protected_target.exists()
    assert not (workspace.config / "repository.password").exists()
    if symlink_case != "rclone_target":
        assert not (workspace.state / "rclone" / "rclone.conf").exists()
    if symlink_case != "script_target":
        assert not (workspace.bin_dir / "offsite-backup").exists()


def test_apply_config_helper_rejects_hardlinked_targets_without_mutation(tmp_path):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    target = workspace.config / "repository"
    outside = tmp_path / "outside_repository"
    write_text(outside, "ORIGINAL_HARDLINK_CONTENT\n", 0o640)
    os.link(outside, target)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 1
    assert stdout == ""
    assert "hardlink" in stderr.lower()
    assert outside.read_text() == "ORIGINAL_HARDLINK_CONTENT\n"
    assert target.read_text() == "ORIGINAL_HARDLINK_CONTENT\n"
    assert not (workspace.config / "policy.json").exists()
    assert not (workspace.config / "repository.password").exists()
    assert not (workspace.state / "rclone" / "rclone.conf").exists()
    assert not (workspace.bin_dir / "offsite-backup").exists()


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
    target = workspace.config / "repository"
    write_text(target, "ORIGINAL_CONTENT\n", 0o640)
    code, stdout, stderr = _run_helper_in_process(helper, _helper_plan(workspace))
    assert code == 1
    assert stdout == ""
    assert "permissions" in stderr.lower()
    assert target.read_text() == "ORIGINAL_CONTENT\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert not (workspace.config / "policy.json").exists()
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
    assert target.read_text() == "ORIGINAL_CONTENT\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert not (workspace.config / "policy.json").exists()
    assert workspace.lock_file.exists()


def test_apply_config_helper_validates_plan_and_entry_shape(tmp_path):
    helper = load_apply_helper()
    workspace = _helper_workspace(tmp_path)
    for bad_plan in (
        None,
        {"state_dir": str(workspace.state), "files": []},
        {"state_dir": str(workspace.state), "files": [_helper_plan(workspace)["files"][0], _helper_plan(workspace)["files"][0]]},
        {"state_dir": str(workspace.state / ".." / "state"), "files": _helper_plan(workspace)["files"]},
    ):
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


def _run_controller_cli(policy_path, *args, timeout=120, mountinfo_path=None):
    command = [sys.executable]
    if mountinfo_path is None:
        command.extend([str(SCRIPT), "--config", str(policy_path), *args])
    else:
        launcher = (
            "import importlib.util, sys\n"
            "from pathlib import Path\n"
            f"spec = importlib.util.spec_from_file_location('offsite_backup_cli', {str(SCRIPT)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            f"module.MOUNTINFO_PATH = Path({str(mountinfo_path)!r})\n"
            f"sys.exit(module.main({['--config', str(policy_path), *args]!r}))\n"
        )
        command.extend(["-c", launcher])
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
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
    unselected = source / "unselected_private" / "secret.txt"
    for directory in [
        source,
        source / "approved_dir",
        source / "approved_dir" / "nested",
        source / "unselected_private",
    ]:
        directory.chmod(0o555)
    for file_path in [approved_doc, approved_photo, standalone, unselected]:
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
    second_creation = int(time.time()) - 60
    standalone.write_text(updated_standalone_content)
    (source / "unselected_private" / "new_secret.txt").write_text(new_secret_content)
    env.mountinfo.write_text(f"4343 1 0:50 / {env.mount} ro,relatime shared:1 - zfs {DATASET}@{second_snapshot_name} ro,noatime\n")
    zfs_code = f"""#!{sys.executable}
import sys
snapshot = {second_snapshot_name!r}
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
print("guid\\t" + {second_snapshot_guid!r})
print("creation\\t" + str({second_creation!r}))
"""
    write_text(scripts.zfs_script, zfs_code, 0o755)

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
    scripts = _integration_scripts(env, tmp_path)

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
print("creation\\t" + str({old_creation!r}))
"""
    write_text(scripts.zfs_script, zfs_code, 0o755)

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
        combined = result.stdout + result.stderr
        assert "Validate off-site backup" in combined

    tagged_invalid = dict(
        valid_vars,
        offsite_backup_source_pool="phase1rocky",
        offsite_backup_source_dataset="phase1rocky/data",
    )
    tagged_result = run_playbook(tagged_invalid, "tagged_invalid", tags="offsite_backup_setup")
    assert tagged_result.returncode != 0, tagged_result.stdout + tagged_result.stderr
    assert "Validate off-site backup" in tagged_result.stdout + tagged_result.stderr


@pytest.mark.integration
def test_real_ansible_apply_plan_policy_and_repository_use_real_lf(tmp_path):
    if not ANSIBLE_PLAYBOOK.is_file():
        pytest.skip("ansible-playbook is not available in the verification environment")
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    plan_task = task_named(setup_tasks, "Build off-site backup configuration apply plan")
    assert plan_task["vars"]["offsite_backup_lf"] == "\n"
    assert "offsite_backup_lf" in plan_task["ansible.builtin.set_fact"]["offsite_backup_apply_plan"]
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    lock_dir = tmp_path / "lock"
    variables = yaml.safe_load(DEFAULTS.read_text())
    variables.update(
        {
            "offsite_backup_config_dir": str(config_dir),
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
            "offsite_backup_resolved_password": "SYNTHETIC_PASSWORD",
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
                    "vars": {
                        "offsite_backup_lf": plan_task["vars"]["offsite_backup_lf"],
                        "offsite_backup_policy_json": plan_task["vars"]["offsite_backup_policy_json"],
                        "offsite_backup_rclone_config_content": plan_task["vars"]["offsite_backup_rclone_config_content"],
                    },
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
    plan = json.loads(plan_output.read_text())
    contents = {entry["path"]: entry["content"] for entry in plan["files"]}
    policy_content = contents[str(config_dir / "policy.json")]
    repository_content = contents[str(config_dir / "repository")]
    assert policy_content.endswith("\n")
    assert not policy_content.endswith("\\n")
    assert "\\n" not in policy_content
    assert repository_content == REPOSITORY_ENDPOINT + "\n"
    assert not repository_content.endswith("\\n")
    assert "\\n" not in repository_content
    parsed_policy = json.loads(policy_content)
    assert parsed_policy["schema_version"] == 1
    assert parsed_policy["source"]["capacity_check_interval_seconds"] == 900
    assert parsed_policy["repository_file"] == str(config_dir / "repository")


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
        combined = result.stdout + result.stderr
        if expected_success:
            assert result.returncode == 0, combined
        else:
            assert result.returncode != 0, combined
            assert "Off-site backup rclone credential resolution returned an empty or invalid value." in combined


@pytest.mark.integration
def test_ansible_routine_rerun_preserves_refreshed_rclone_token(tmp_path):
    root = Path(tempfile.mkdtemp(prefix="ob-preserve-", dir="/tmp"))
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
                "lock_file": str(lock_file),
                "state_dir": str(state),
                "files": [
                    {
                        "path": str(config_dir / "repository"),
                        "content": REPOSITORY_ENDPOINT + "\n",
                        "uid": uid,
                        "gid": gid,
                        "mode": "0640",
                        "privileged": True,
                    },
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
        assert json.loads(rerun.stdout)["changed"] is True
        assert rclone_config.read_text() == refreshed_content
        assert stat.S_IMODE(rclone_config.stat().st_mode) == 0o600
        assert "REFRESHED_OAUTH_TOKEN_SENTINEL" in rclone_config.read_text()
        assert "NEW_CLIENT_ID_SENTINEL" not in rclone_config.read_text()
        for sentinel in ("NEW_CLIENT_ID_SENTINEL", "NEW_CLIENT_SECRET_SENTINEL", "NEW_OAUTH_TOKEN_SENTINEL", str(config_dir)):
            assert sentinel not in rerun.stdout

        again = run_helper(False)
        assert again.returncode == 0
        assert json.loads(again.stdout) == {"changed": False, "updated_count": 0}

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
    counter_file = tmp_path / "zpool_count"
    started_marker = tmp_path / "backup.started"
    terminated_marker = tmp_path / "backup.terminated"
    zpool_script = bin_dir / "zpool"
    zpool_code = f"""#!{sys.executable}
import sys
from pathlib import Path
assert sys.argv[1:] == ["list", "-H", "-p", "-o", "name,guid,health,cap,free", {POOL_NAME!r}]
counter = Path({str(counter_file)!r})
count = int(counter.read_text()) if counter.exists() else 0
count += 1
counter.write_text(str(count))
capacity = "12%" if count == 1 else "85%"
print(f"{POOL_NAME}\t{POOL_GUID}\tONLINE\t{{capacity}}\t1000000000000")
"""
    write_text(zpool_script, zpool_code, 0o755)
    zfs_script = bin_dir / "zfs"
    zfs_code = f"""#!{sys.executable}
import sys
assert sys.argv[1:] == [
    "get",
    "-H",
    "-p",
    "-o",
    "property,value",
    "type,guid,creation",
    {DATASET!r} + "@" + {env.snapshot_name!r},
]
print("type\tsnapshot")
print("guid\t" + {env.snapshot_guid!r})
print("creation\t" + str({env.snapshot_creation!r}))
"""
    write_text(zfs_script, zfs_code, 0o755)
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
    env.policy["zpool_path"] = str(zpool_script)
    env.policy["zfs_path"] = str(zfs_script)
    env.policy["restic_path"] = str(restic_script)
    env.policy["source"]["capacity_check_interval_seconds"] = 1
    env.policy["backup_timeout_seconds"] = 30
    write_json(env.policy_file, env.policy)
    launcher = (
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        f"spec = importlib.util.spec_from_file_location('offsite_backup_cli', {str(SCRIPT)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        f"module.MOUNTINFO_PATH = Path({str(env.mountinfo)!r})\n"
        f"sys.exit(module.main(['--config', {str(env.policy_file)!r}, 'backup', '--mode', 'complete']))\n"
    )
    start = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-c", launcher],
        capture_output=True,
        text=True,
        timeout=20,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        check=False,
    )
    elapsed = time.monotonic() - start
    assert result.returncode != 0
    assert "pool_capacity_exceeded" in result.stderr
    assert elapsed < 15
    assert started_marker.exists()
    assert terminated_marker.exists()
    assert int(counter_file.read_text()) >= 2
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
def test_controller_sigterm_during_active_backup_cleans_up_state_paths_and_lock(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    bin_dir = tmp_path / "live_bin"
    bin_dir.mkdir(mode=0o755)
    marker = tmp_path / "backup.started"
    zpool_script = bin_dir / "zpool"
    write_text(
        zpool_script,
        f"#!{sys.executable}\n"
        "import sys\n"
        "assert sys.argv[1:] == ['list', '-H', '-p', '-o', 'name,guid,health,cap,free', 'syntheticpool']\n"
        "print('syntheticpool\\t1000000000000001\\tONLINE\\t12%\\t1000000000000')\n",
        0o755,
    )
    zfs_script = bin_dir / "zfs"
    write_text(
        zfs_script,
        f"#!{sys.executable}\n"
        "import sys\n"
        f"assert sys.argv[1:] == ['get', '-H', '-p', '-o', 'property,value', 'type,guid,creation', {DATASET!r} + '@' + {env.snapshot_name!r}]\n"
        "print('type\\tsnapshot')\n"
        f"print('guid\\t{env.snapshot_guid}')\n"
        f"print('creation\\t{env.snapshot_creation}')\n",
        0o755,
    )
    restic_script = bin_dir / "restic"
    write_text(
        restic_script,
        f"#!{sys.executable}\n"
        "import json, pathlib, sys, time\n"
        "args = sys.argv[1:]\n"
        "if 'cat' in args and 'config' in args:\n"
        "    print(json.dumps({'id': 'a' * 64}))\n"
        "    raise SystemExit(0)\n"
        "if 'backup' in args:\n"
        f"    pathlib.Path({str(marker)!r}).write_text('started')\n"
        "    time.sleep(30)\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(0)\n",
        0o755,
    )
    env.policy["zpool_path"] = str(zpool_script)
    env.policy["zfs_path"] = str(zfs_script)
    env.policy["restic_path"] = str(restic_script)
    write_json(env.policy_file, env.policy)
    launcher = (
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        f"spec = importlib.util.spec_from_file_location('offsite_backup_cli', {str(SCRIPT)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        f"module.MOUNTINFO_PATH = Path({str(env.mountinfo)!r})\n"
        f"sys.exit(module.main(['--config', {str(env.policy_file)!r}, 'backup', '--mode', 'complete']))\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", launcher],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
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
        assert not (workspace.config / "repository").exists()
        assert not (workspace.config / "repository.password").exists()
        assert not (workspace.config / "policy.json").exists()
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
    assert json.loads(unlocked.stdout) == {"changed": True, "updated_count": 5}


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
    assert not (real_config / "repository").exists()
    assert outside.read_text() == "OUTSIDE\n"
