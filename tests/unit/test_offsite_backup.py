"""Behavioural coverage for the encrypted off-site Restic backup role."""

import ast
import contextlib
import copy
import dataclasses
import fcntl
import fnmatch
import grp
import hashlib
import importlib.util
import json
import logging
import os
import pwd
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "ansible/roles/offsite_backup"
SCRIPT = ROLE / "files/offsite-backup.py"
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
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(f"4242 1 0:50 / {mount} rw,relatime shared:1 - zfs {source_dataset} rw,noatime\n")
    policy = {
        "schema_version": 1,
        "repository_file": str(repository_file),
        "password_file": str(password_file),
        "rclone_config_file": str(rclone_config_file),
        "rclone_remote_name": REMOTE_NAME,
        "selection_file": str(selection_file),
        "state_dir": str(state_dir),
        "cache_dir": str(cache_dir),
        "runtime_dir": str(runtime_dir),
        "metrics_file": str(metrics_file),
        "restic_path": "/usr/bin/restic",
        "rclone_path": "/usr/bin/rclone",
        "zpool_path": str(tmp_path / "bin" / "zpool"),
        "snapshot_host": "offsite-backup",
        "expected_repository_id": expected_repository_id,
        "source": {
            "pool": source_pool,
            "pool_guid": source_pool_guid,
            "dataset": source_dataset,
            "mountpoint": str(mount),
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
        state_dir=state_dir,
        cache_dir=cache_dir,
        runtime_dir=runtime_dir,
        metrics_dir=metrics_dir,
        metrics_file=metrics_file,
        repository_file=repository_file,
        password_file=password_file,
        rclone_config_file=rclone_config_file,
        selection_file=selection_file,
        mountinfo=mountinfo,
        policy=policy,
        policy_file=policy_file,
    )


def install_zpool_execute(controller, monkeypatch, policy_env, *, response=None, error=None):
    calls = []

    def fake_execute(argv, *, timeout, env=None):
        calls.append((list(argv), timeout, dict(env or {})))
        if error is not None:
            raise error
        source = policy_env.policy["source"]
        assert argv[0] == policy_env.policy["zpool_path"]
        assert argv[1:] == ["list", "-H", "-o", "name,guid,health", source["pool"]]
        assert env is not None
        assert env.get("RCLONE_CONFIG") == policy_env.policy["rclone_config_file"]
        assert env.get("RESTIC_CACHE_DIR") == policy_env.policy["cache_dir"]
        assert timeout == policy_env.policy["probe_timeout_seconds"]
        if response is not None:
            return response
        return f"{source['pool']}\t{source['pool_guid']}\tONLINE\n".encode()

    monkeypatch.setattr(controller, "execute", fake_execute)
    return calls


def install_identity_execute(controller, monkeypatch, env, **kwargs):
    calls = install_zpool_execute(controller, monkeypatch, env, **kwargs)
    monkeypatch.setattr(controller, "MOUNTINFO_PATH", env.mountinfo)
    return calls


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
        candidate_tags=None,
        tag_error=None,
        promoted_records=None,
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
        self.candidate_tags = candidate_tags
        self.tag_error = tag_error
        self.promoted_records = promoted_records
        self.check_error = check_error
        self.restore_error = restore_error
        self.restore_callback = restore_callback
        self.snapshot_records = snapshot_records or {}
        self.calls = []
        self.run_id = None
        self.backup_args = None
        self.paths_content = None
        self.tag_args = None
        self.check_args = None
        self.restore_args = None
        self.promoted_query_args = None

    def __call__(self, policy, *args, timeout):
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
            if self.backup_error is not None:
                raise self.backup_error
            tag = args[args.index("--tag") + 1]
            run_parts = [part for part in tag.split(",") if part.startswith("run:")]
            if run_parts:
                self.run_id = run_parts[0].split(":", 1)[1]
            paths_value = Path(args[args.index("--files-from-verbatim") + 1])
            self.paths_content = paths_value.read_text() if paths_value.exists() else None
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
                mode = tag.split(",")[0].split(":", 1)[1]
                tags = ["offsite-backup", f"state:{mode}"]
                if self.run_id:
                    tags.append(f"run:{self.run_id}")
                return json.dumps([{"id": self.promoted_id, "tags": tags}]).encode()
            selector = args[2]
            if selector == self.candidate_id and self.candidate_tags is not None:
                tags = self.candidate_tags
            elif selector in self.snapshot_records:
                tags = self.snapshot_records[selector]
            elif selector == self.candidate_id:
                tags = ["offsite-backup", "candidate"]
                if self.run_id:
                    tags.append(f"run:{self.run_id}")
            else:
                return b"[]"
            return json.dumps([{"id": selector, "tags": tags}]).encode()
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
    environment = Environment(undefined=StrictUndefined, keep_trailing_newline=True)
    return environment.from_string(path.read_text()).render(**context)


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
    assert snapshot.st_dev == os.lstat(env.mount).st_dev
    assert snapshot.selection_sha256 == hashlib.sha256(canonical).hexdigest()
    assert snapshot.resolved_paths == tuple(str(env.mount / entry) for entry in expected_entries)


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
        (f"{POOL_NAME}\t9999999999999999\tONLINE\n", "source_identity_mismatch"),
        (f"{POOL_NAME}\t{POOL_GUID}\tDEGRADED\n", "source_identity_mismatch"),
        (f"otherpool\t{POOL_GUID}\tONLINE\n", "source_identity_mismatch"),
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
    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} rw,relatime shared:1 - {fstype} {source} rw,noatime\n")
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"


def test_verify_source_identity_rejects_symlink_mountpoint_and_ancestor(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    link_mount = tmp_path / "symlink_mount"
    link_mount.symlink_to(env.mount, target_is_directory=True)
    env.policy["source"]["mountpoint"] = str(link_mount)
    env.mountinfo.write_text(f"4242 1 0:50 / {link_mount} rw,relatime shared:1 - zfs {DATASET} rw,noatime\n")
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
    env2.mountinfo.write_text(f"4242 1 0:50 / {link_parent / 'nested'} rw,relatime shared:1 - zfs {DATASET} rw,noatime\n")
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
        f"4242 1 0:50 / {env.mount} rw,relatime shared:1 - zfs {DATASET} rw,noatime\n"
        f"4343 4242 0:51 / {child_mount} rw,relatime - zfs {DATASET}/child rw,noatime\n"
    )
    with pytest.raises(controller.BackupError) as error:
        controller.verify_source_identity(env.policy)
    assert error.value.code == "source_identity_mismatch"

    env.mountinfo.write_text(f"4242 1 0:50 / {env.mount} rw,relatime shared:1 - zfs {DATASET} rw,noatime\n")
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
    env = build_environment(tmp_path)
    env.selection_file.unlink()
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
        target.mkdir()
        if operation == "restore-verify":
            fake = FakeRestic(
                env,
                snapshot_records={HEX_C: ["offsite-backup", "state:complete", "run:x"]},
                restore_callback=lambda destination: None,
            )
            monkeypatch.setattr(controller, "run_restic", fake)
            receipt = controller.restore_verify(env.policy, HEX_C, target)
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
    env = build_environment(tmp_path)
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
    env = build_environment(tmp_path)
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
    if operation == "restore-verify":
        target = tmp_path / "restore_target"
        target.mkdir()

    with pytest.raises(controller.BackupError) as error:
        if operation == "backup":
            controller.backup(env.policy, "complete")
        elif operation == "check":
            controller.check(env.policy)
        else:
            controller.restore_verify(env.policy, HEX_C, target)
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
    target.mkdir()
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
    restore_target.mkdir()
    restore_fake = FakeRestic(env)
    monkeypatch.setattr(controller, "run_restic", restore_fake)
    controller.restore(env.policy, HEX_C, restore_target)
    expected_snapshot = f"{HEX_C}:{env.policy['source']['mountpoint']}"
    assert restore_fake.restore_args[1] == expected_snapshot
    assert restore_fake.restore_args[restore_fake.restore_args.index("--exclude-xattr") + 1] == "security.selinux"

    verify_target = tmp_path / "verify_target"
    verify_target.mkdir()
    verify_fake = FakeRestic(
        env,
        snapshot_records={HEX_C: ["offsite-backup", "state:complete", "run:x"]},
        restore_callback=lambda destination: None,
    )
    monkeypatch.setattr(controller, "run_restic", verify_fake)
    controller.restore_verify(env.policy, HEX_C, verify_target)
    assert verify_fake.restore_args[1] == expected_snapshot
    assert verify_fake.restore_args[verify_fake.restore_args.index("--exclude-xattr") + 1] == "security.selinux"


def test_restore_verify_rejects_candidate_and_target_overlap(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    target = tmp_path / "verify_target"
    target.mkdir()
    fake = FakeRestic(
        env,
        candidate_tags=["offsite-backup", "candidate", "run:abc"],
        snapshot_records={HEX_C: ["offsite-backup", "candidate", "run:abc"]},
    )
    monkeypatch.setattr(controller, "run_restic", fake)
    with pytest.raises(controller.BackupError) as error:
        controller.restore_verify(env.policy, HEX_C, target)
    assert error.value.code == "snapshot_not_promoted"
    assert fake.operation_calls("restore") == []
    state = read_recovery_state(controller, env)
    assert state["last_restore_verify_success_timestamp"] == prior["last_restore_verify_success_timestamp"]
    assert state["operation_failed"]["restore_verify"] == 1

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    (nonempty / "existing.txt").write_text("occupied")
    for bad_target, expected_code in [
        (nonempty, "restore_target_not_empty"),
        (env.mount, "invalid_restore_target"),
        (env.mount / "approved_dir", "invalid_restore_target"),
        (tmp_path, "invalid_restore_target"),
    ]:
        with pytest.raises(controller.BackupError) as target_error:
            controller.restore_verify(env.policy, HEX_C, bad_target)
        assert target_error.value.code == expected_code


def test_restore_verify_manifest_mismatch_does_not_leak_filenames(tmp_path, controller, monkeypatch):
    env = build_environment(tmp_path)
    prior = prior_recovery_state(controller)
    seed_recovery_state(controller, env, prior)
    target = tmp_path / "verify_target"
    target.mkdir()

    def restore_callback(destination):
        (destination / "approved_dir").mkdir(parents=True)
        (destination / "approved_dir" / "doc.txt").write_text(DOC_CONTENT)
        (destination / "standalone.txt").write_text(STANDALONE_CONTENT)

    fake = FakeRestic(
        env,
        snapshot_records={HEX_C: ["offsite-backup", "state:complete", "run:x"]},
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
    target.mkdir()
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
            snapshot_records={HEX_C: ["offsite-backup", f"state:{state_tag}", "run:x"]},
            restore_callback=restore_callback,
        )

    complete_target = tmp_path / "complete_target"
    complete_target.mkdir()
    complete_fake = make_fake("complete")
    monkeypatch.setattr(controller, "run_restic", complete_fake)
    complete_receipt = controller.restore_verify(env.policy, HEX_C, complete_target, manifest_file)
    assert complete_receipt["snapshot_state"] == "complete"
    assert complete_receipt["verified_file_count"] == 2
    expected_snapshot = f"{HEX_C}:{env.policy['source']['mountpoint']}"
    assert complete_fake.restore_args[1] == expected_snapshot
    assert complete_fake.restore_args[complete_fake.restore_args.index("--exclude-xattr") + 1] == "security.selinux"
    state = read_recovery_state(controller, env)
    assert state["last_restore_verify_success_timestamp"] > 1200
    assert state["last_pilot_restore_verify_success_timestamp"] == 1100
    complete_timestamp = state["last_restore_verify_success_timestamp"]

    pilot_target = tmp_path / "pilot_target"
    pilot_target.mkdir()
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

    def sampling_restic(policy_arg, *args, timeout):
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
        return fake(policy_arg, *args, timeout=timeout)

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
        ("check", "7500s", "check"),
    ],
)
def test_service_and_timer_templates_render_with_strict_undefined(operation, expected_timeout, expected_exec):
    defaults = yaml.safe_load(DEFAULTS.read_text())
    context = dict(defaults)
    context["offsite_backup_operation"] = operation
    context["offsite_backup_source_mountpoint"] = "/srv/synthetic-source"
    context["ansible_managed"] = "Ansible managed"
    service = render_template(SERVICE_TEMPLATE, **context)
    timer = render_template(TIMER_TEMPLATE, **context)
    lines = service.splitlines()
    assert "[Install]" not in service
    assert "Requires=" not in service
    assert "Wants=network-online.target" in lines
    assert "After=network-online.target" in lines
    assert not any("skynet-storage-optional-boot.service" in line for line in lines)
    for expected in (
        "Type=oneshot",
        "User=offsite-backup",
        "Group=offsite-backup",
        "UMask=0077",
        "RuntimeDirectory=offsite-backup",
        "CacheDirectory=offsite-backup",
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
        "DeviceAllow=/dev/zfs r",
        "ReadOnlyPaths=/etc/offsite-backup",
        "ReadOnlyPaths=-/srv/synthetic-source",
        "ReadWritePaths=/var/lib/offsite-backup /var/cache/offsite-backup /var/lib/node_exporter/textfile_collector_offsite_backup",
        "Nice=10",
        "IOSchedulingClass=best-effort",
        "IOSchedulingPriority=6",
        f"TimeoutStartSec={expected_timeout}",
        f"ExecStart=/usr/local/sbin/offsite-backup --config /etc/offsite-backup/policy.json {expected_exec}",
    ):
        assert expected in lines, expected
    read_only_source = [line for line in lines if line.startswith("ReadOnlyPaths=-")]
    assert len(read_only_source) == 1 and read_only_source[0] == "ReadOnlyPaths=-/srv/synthetic-source"
    assert ".service" not in read_only_source[0]
    assert "ReadWritePaths=" in service
    assert "ReadWritePaths=/var/lib/node_exporter/textfile_collector " not in service
    assert "textfile_collector_offsite_backup" in service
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
    assert "[Install]" not in service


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


def test_ansible_secret_tasks_check_mode_and_token_preservation_contracts():
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    action_tasks = yaml.safe_load(ACTION_TASKS.read_text())
    main_tasks = yaml.safe_load(MAIN_TASKS.read_text())
    setup_source = SETUP_TASKS.read_text()
    assert "infisical.vault.read_secrets" in setup_source
    resolve_tasks = [task for task in setup_tasks if "infisical.vault.read_secrets" in json.dumps(task)]
    assert len(resolve_tasks) == 5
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
        "Validate resolved repository password",
        "Validate resolved rclone credentials",
        "Validate resolved selection allowlist",
        "Install immutable repository endpoint file",
        "Install immutable repository password file",
        "Copy operator-supplied local selection allowlist",
        "Install Infisical selection allowlist",
        "Install rclone configuration for off-site backup",
    ]
    for name in secret_task_names:
        task = task_named(setup_tasks, name)
        assert task["no_log"] is True, name
        assert task["diff"] is False, name
    assert task_named(action_tasks, "Verify encrypted off-site backup restore")["no_log"] is True
    assert task_named(action_tasks, "Verify encrypted off-site backup restore")["diff"] is False
    standin_text = json.dumps([task_named(setup_tasks, name) for name in secret_task_names if name.startswith("Build deterministic")])
    for sentinel in (
        "CHECK_MODE_OFFSITE_BACKUP_PASSWORD",
        "CHECK_MODE_GDRIVE_CLIENT_ID",
        "CHECK_MODE_GDRIVE_CLIENT_SECRET",
        "CHECK_MODE_ACCESS_TOKEN",
        "CHECK_MODE_REFRESH_TOKEN",
        "CHECK_MODE_SELECTION_ENTRY",
    ):
        assert sentinel in standin_text

    template_task = task_named(setup_tasks, "Install rclone configuration for off-site backup")
    template_when = template_task["when"]
    assert isinstance(template_when, list)
    assert "not offsite_backup_rclone_config_stat.stat.exists or offsite_backup_rclone_reseed_config" in template_when
    assert "ansible.builtin.template" in template_task
    assert template_task["ansible.builtin.template"]["mode"] == "0600"
    metadata_task = task_named(setup_tasks, "Preserve refreshed rclone configuration and enforce ownership and mode")
    metadata_when = metadata_task["when"]
    assert isinstance(metadata_when, list)
    assert "offsite_backup_rclone_config_stat.stat.exists" in metadata_when
    assert "not offsite_backup_rclone_reseed_config" in metadata_when
    assert metadata_task["ansible.builtin.file"]["state"] == "file"
    assert metadata_task["ansible.builtin.file"]["follow"] is False
    assert metadata_task["ansible.builtin.file"]["mode"] == "0600"
    assert "content" not in metadata_task["ansible.builtin.file"]
    assert "src" not in metadata_task["ansible.builtin.file"]

    validate_task = task_named(main_tasks, "Validate off-site backup inputs before host changes")
    assert {
        "offsite_backup",
        "offsite_backup_validate",
        "offsite_backup_setup",
        "offsite_backup_action",
    } <= set(validate_task["tags"])
    live_action_names = [
        "Initialize encrypted off-site backup repository",
        "Run encrypted off-site backup",
        "Check encrypted off-site backup repository integrity",
        "Verify encrypted off-site backup restore",
    ]
    for name in live_action_names:
        task = task_named(action_tasks, name)
        when_value = task["when"]
        assert isinstance(when_value, list) and "not ansible_check_mode" in when_value, name
    init_task = task_named(action_tasks, "Initialize encrypted off-site backup repository")
    assert init_task["register"] == "offsite_backup_init_result"
    changed_when = init_task["changed_when"]
    assert "OFFSITE_BACKUP_RESULT=INITIALIZED " in changed_when
    assert "offsite_backup_init_result.stdout" in changed_when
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
expected = ["list", "-H", "-o", "name,guid,health", {POOL_NAME!r}]
if sys.argv[1:] != expected:
    print("unexpected zpool arguments", file=sys.stderr)
    raise SystemExit(1)
print("{POOL_NAME}\\t{POOL_GUID}\\tONLINE")
"""
    write_text(zpool_script, zpool_code, 0o755)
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
    env.policy["restic_path"] = str(shim)
    write_json(env.policy_file, env.policy)
    return SimpleNamespace(
        bin_dir=bin_dir,
        rclone_script=rclone_script,
        zpool_script=zpool_script,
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
        restore_target = tmp_path / "restore_target"
        restore_target.mkdir()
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

        verify_target = tmp_path / "verify_target"
        verify_target.mkdir()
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
        lock_path = env.state_dir / "operation.lock"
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

    invalid_variants = [
        {"offsite_backup_source_pool": "phase1rocky", "offsite_backup_source_dataset": "phase1rocky/data"},
        {"offsite_backup_source_pool_guid": ""},
        {"offsite_backup_repository": "sftp:invalid:/repo"},
        {"offsite_backup_user": "root"},
        {"offsite_backup_selection_file": str(tmp_path / "absent_state" / "selection.json")},
        {"offsite_backup_state_dir": str(env.mount / "state")},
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
def test_ansible_routine_rerun_preserves_refreshed_rclone_token(tmp_path):
    if not ANSIBLE_PLAYBOOK.is_file():
        pytest.skip("ansible-playbook is not available in the verification environment")
    setup_tasks = yaml.safe_load(SETUP_TASKS.read_text())
    selected_names = {
        "Inspect existing rclone configuration",
        "Install rclone configuration for off-site backup",
        "Preserve refreshed rclone configuration and enforce ownership and mode",
    }
    selected = [task for task in setup_tasks if task.get("name") in selected_names]
    assert len(selected) == len(selected_names)
    play_dir = tmp_path / "preservation_play"
    play_dir.mkdir()
    (play_dir / "preservation_tasks.yml").write_text(yaml.safe_dump(selected, sort_keys=False))
    shutil.copyfile(RCLONE_TEMPLATE, play_dir / RCLONE_TEMPLATE.name)
    playbook = [
        {
            "name": "Preserve refreshed rclone token",
            "hosts": "localhost",
            "gather_facts": False,
            "connection": "local",
            "tasks": [{"ansible.builtin.import_tasks": "preservation_tasks.yml"}],
        }
    ]
    playbook_path = play_dir / "playbook.yml"
    playbook_path.write_text(yaml.safe_dump(playbook, sort_keys=False))
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    rclone_config = config_dir / "rclone.conf"
    refreshed_content = '[gdrive-offsite]\ntype = drive\ntoken = {"access_token":"REFRESHED_OAUTH_TOKEN_SENTINEL"}\n'
    write_text(rclone_config, refreshed_content, 0o600)
    current_user = pwd.getpwuid(os.getuid()).pw_name
    current_group = grp.getgrgid(os.getgid()).gr_name
    variables = {
        "offsite_backup_user": current_user,
        "offsite_backup_group": current_group,
        "offsite_backup_rclone_config_file": str(rclone_config),
        "offsite_backup_rclone_remote_name": REMOTE_NAME,
        "offsite_backup_rclone_drive_scope": "drive.file",
        "offsite_backup_rclone_root_folder_id": "synthetic-root-folder",
        "offsite_backup_resolved_rclone_client_id": "NEW_CLIENT_ID_SENTINEL",
        "offsite_backup_resolved_rclone_client_secret": "NEW_CLIENT_SECRET_SENTINEL",
        "offsite_backup_resolved_rclone_token": '{"access_token":"NEW_OAUTH_TOKEN_SENTINEL"}',
        "offsite_backup_rclone_reseed_config": False,
    }
    variables_file = tmp_path / "vars.json"
    write_json(variables_file, variables)
    ansible_env = _isolated_ansible_environment(tmp_path)

    def run_preservation():
        return subprocess.run(
            [
                str(ANSIBLE_PLAYBOOK),
                "-i",
                "localhost,",
                "-c",
                "local",
                "-e",
                f"@{variables_file}",
                "-e",
                "ansible_become=false",
                str(playbook_path),
            ],
            env=ansible_env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    rerun = run_preservation()
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert rclone_config.read_text() == refreshed_content
    assert stat.S_IMODE(rclone_config.stat().st_mode) == 0o600
    assert "Install rclone configuration for off-site backup" in rerun.stdout
    assert "REFRESHED_OAUTH_TOKEN_SENTINEL" in rclone_config.read_text()
    assert "NEW_CLIENT_ID_SENTINEL" not in rclone_config.read_text()

    variables["offsite_backup_rclone_reseed_config"] = True
    write_json(variables_file, variables)
    reseeded = run_preservation()
    assert reseeded.returncode == 0, reseeded.stdout + reseeded.stderr
    content = rclone_config.read_text()
    assert "NEW_CLIENT_ID_SENTINEL" in content
    assert "NEW_CLIENT_SECRET_SENTINEL" in content
    assert "NEW_OAUTH_TOKEN_SENTINEL" in content
    assert "REFRESHED_OAUTH_TOKEN_SENTINEL" not in content
    assert "synthetic-root-folder" in content
    assert stat.S_IMODE(rclone_config.stat().st_mode) == 0o600
