"""Check that the backup workflow promotes and copies only complete captures."""

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[2] / "ansible/roles/app_state_backup/files/app-state-backup.py"
FEDORA_CAPTURE = BACKUP.with_name("fedora-media-capture.py")
FEDORA_VALIDATE = BACKUP.with_name("fedora-media-validate.py")


def load_backup_script(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    backup = load_backup_script(BACKUP)
    monkeypatch.setattr(backup, "CAPTURE", tmp_path / "capture")
    monkeypatch.setattr(backup, "CONFIG", tmp_path / "config")
    monkeypatch.setattr(backup, "STATE", tmp_path / "state")
    backup.CONFIG.mkdir()
    backup.STATE.mkdir()
    return backup


def capture_adapter(backup, *argv, **_kwargs):
    _, action, path = argv
    capture = Path(path)
    if action == "prepare":
        state = capture / "state"
        state.mkdir()
        metadata = state / "metadata"
        metadata.write_text("synthetic persisted metadata")
        metadata.chmod(0o640)
        os.setxattr(metadata, "user.test", b"expected")
        (state / "live.db").write_text("exclude this inconsistent database")
        (capture / "verified.db").write_text("backed up database")
        (capture / "manifest.json").write_text(
            json.dumps({"paths": ["state", "verified.db"], "excludes": ["state/live.db"], "evidence": {}})
        )
    elif action == "verify":
        assert (backup.CAPTURE / "receipt.json").is_file()
    else:
        assert action == "cleanup"


def test_incomplete_snapshot_is_never_promoted(workflow, monkeypatch):
    calls = []

    def adapter(*argv, **kwargs):
        calls.append(argv[1])
        return capture_adapter(workflow, *argv, **kwargs)

    def incomplete(*argv):
        calls.append(argv[1])
        if argv[1] == "cat":
            return b"{}"
        raise RuntimeError("restic exited with status 3")

    monkeypatch.setattr(workflow, "execute", adapter)
    monkeypatch.setattr(workflow, "restic", incomplete)
    with pytest.raises(RuntimeError, match="status 3"):
        workflow.publish({"capture": "adapter", "stream": "sample"}, {})
    assert calls == ["cleanup", "cat", "prepare", "backup", "cleanup"]
    assert not workflow.CAPTURE.exists()


def test_destination_forgets_only_old_unverified_candidate_ids(workflow, monkeypatch):
    now = 2_000_000_000
    monkeypatch.setattr(workflow.time, "time", lambda: now)
    monkeypatch.setattr(workflow, "captured_at", lambda item: item["time"])
    run = "run-" + "a" * 32
    old = now - workflow.ABANDONED_AGE - 1
    candidates = [
        {"id": "1" * 64, "time": old, "tags": [run, workflow.CANDIDATE]},
        {"id": "2" * 64, "time": now, "tags": [run, workflow.CANDIDATE]},
        {"id": "3" * 64, "time": old, "tags": [run, workflow.CANDIDATE, workflow.VERIFIED]},
        {"id": "4" * 64, "time": old, "tags": ["foreign", workflow.CANDIDATE]},
    ]
    calls = []

    def list_candidates(repository, stream, tag):
        assert (repository, stream, tag) == ("primary", "sample", workflow.CANDIDATE)
        return candidates

    monkeypatch.setattr(workflow, "snapshots", list_candidates)
    monkeypatch.setattr(workflow, "restic", lambda *args: calls.append(args))
    workflow.collect_abandoned_candidates("sample")
    assert calls == [("primary", "forget", "1" * 64)]


@pytest.mark.parametrize(
    ("attr", "tag", "remove"),
    [("swi-------", True, True), ("swi-aos---", True, False), ("swi-------", False, False)],
)
def test_snapshot_cleanup_after_systemd_removes_workspace(tmp_path, monkeypatch, attr, tag, remove):
    capture = load_backup_script(FEDORA_CAPTURE)
    monkeypatch.setattr(capture, "STAGING_RECORD", tmp_path / "plex-staging.json")
    commands = []
    orphan = {
        "vg_name": "fedora",
        "lv_name": capture.SNAPSHOT.name,
        "origin": "root",
        "lv_attr": attr,
        "lv_tags": capture.OWNER_TAG if tag else "unrelated",
    }

    def command(*args):
        commands.append(args)
        if args[0] == "lvs":
            return json.dumps({"report": [{"lv": [orphan]}]})
        return ""

    monkeypatch.setattr(capture, "command", command)
    workspace = tmp_path / "removed-runtime-directory"
    if remove:
        capture.cleanup(workspace)
        assert commands[-1] == ("lvremove", "--yes", f"fedora/{capture.SNAPSHOT.name}")
    else:
        with pytest.raises(RuntimeError, match="Refusing to"):
            capture.cleanup(workspace)
        assert [args[0] for args in commands] == ["lvs"]


@pytest.mark.parametrize("active_writer", [False, True])
def test_plex_staging_recovery_targets_only_recorded_container_and_path(tmp_path, monkeypatch, active_writer):
    capture = load_backup_script(FEDORA_CAPTURE)
    record = tmp_path / "plex-staging.json"
    monkeypatch.setattr(capture, "STAGING_RECORD", record)
    container, nonce = "a" * 64, "b" * 32
    capture.record_plex_staging(container, nonce)

    def command(*args):
        if args[1] == "ps":
            assert f"id={container}" in args
            return container
        assert args[:5] == ("podman", "exec", "--user", "abc", container)
        assert args[-3:] == (capture.STAGING_PREFIX + nonce, *capture.DATABASES)
        assert "flock --no-fork --nonblock" in args[7]
        if active_writer:
            raise RuntimeError("Backup stage lock is busy")
        return ""

    monkeypatch.setattr(capture, "command", command)
    if active_writer:
        with pytest.raises(RuntimeError, match="stage lock is busy"):
            capture.cleanup_plex_staging()
    else:
        capture.cleanup_plex_staging()
    assert record.exists() is active_writer


def test_sftp_capacity_reports_space_available_to_the_restricted_user(workflow, monkeypatch):
    output = b"""sftp> df /repo
        Size         Used        Avail       (root)    %Capacity
   104857600     73400320     10485760     31457280          70%
"""
    monkeypatch.setattr(workflow, "execute", lambda *_args, **_kwargs: output)
    assert workflow.secondary_free_bytes("backup-target") == 10 * 1024**3


@pytest.mark.parametrize("exhausted", [False, True])
def test_lock_contention_waits_and_exhaustion_fails(workflow, monkeypatch, exhausted):
    clock = 0
    attempts = []

    def sleep(seconds):
        nonlocal clock
        clock += seconds

    def flock(lock, flags):
        attempts.append(clock)
        assert lock == "backup-lock"
        assert flags == workflow.fcntl.LOCK_EX | workflow.fcntl.LOCK_NB
        if not clock or exhausted:
            raise BlockingIOError

    monkeypatch.setattr(workflow, "LOCK_WAIT_SECONDS", 1)
    monkeypatch.setattr(workflow.time, "monotonic", lambda: clock)
    monkeypatch.setattr(workflow.time, "sleep", sleep)
    monkeypatch.setattr(workflow.fcntl, "flock", flock)
    if exhausted:
        with pytest.raises(RuntimeError, match="Timed out waiting"):
            workflow.wait_for_lock("backup-lock")
    else:
        workflow.wait_for_lock("backup-lock")
    assert attempts == [0, 1]


@pytest.mark.parametrize("mirror_failed", [False, True])
def test_capacity_errors_do_not_mask_mirror_result(workflow, tmp_path, monkeypatch, mirror_failed):
    metrics_dir = tmp_path / "metrics"
    metrics_dir.mkdir()
    (workflow.CONFIG / "config.json").write_text(
        json.dumps(
            {
                "metrics_dir": str(metrics_dir),
                "stream": "fedora-media",
                "capacity_path": "/missing",
                "secondary_sftp_host": "protected",
            }
        )
    )
    state_file = workflow.STATE / "mirror.json"
    state_file.write_text(json.dumps({"last_success": 1, "last_run_success": 1, "available_bytes": 100}))

    def mirror(_config):
        if mirror_failed:
            raise RuntimeError("Copy failed")
        return (2, 0)

    def unavailable(_path):
        raise FileNotFoundError

    def unavailable_secondary(_host):
        raise workflow.CommandFailure("sftp", 1)

    monkeypatch.setattr(workflow, "copy_to_secondary", mirror)
    monkeypatch.setattr(workflow.shutil, "disk_usage", unavailable)
    monkeypatch.setattr(workflow, "secondary_free_bytes", unavailable_secondary)
    monkeypatch.setattr(workflow.os, "umask", lambda _mask: 0)
    if mirror_failed:
        with pytest.raises(RuntimeError, match="Copy failed"):
            workflow.run("mirror")
    else:
        workflow.run("mirror")
    state = json.loads(state_file.read_text())
    assert state["last_run_success"] == int(not mirror_failed)
    assert (state["last_success"] == 1) is mirror_failed
    assert state["available_bytes"] is None and state["secondary_available_bytes"] is None
    metrics = (metrics_dir / "app_state_backup_fedora-media_mirror.prom").read_text()
    labels = '{stream="fedora-media",operation="mirror"}'
    assert f"app_state_backup_last_run_success{labels} {int(not mirror_failed)}\n" in metrics
    assert f"app_state_backup_available_bytes{labels} NaN\n" in metrics
    assert f"app_state_backup_secondary_available_bytes{labels} NaN\n" in metrics


@pytest.fixture
def fedora_recovery_tree(tmp_path):
    tree = tmp_path / "restore"
    plex = tree / "root/opt/plex/Library/Application Support/Plex Media Server"
    (plex / "Metadata").mkdir(parents=True)
    prefs = plex / "Preferences.xml"
    prefs.write_text('<Preferences MachineIdentifier="plex-id" ProcessedMachineIdentifier="processed-id"/>')
    dns = tree / "root/opt/technitium-recovery"
    dns.mkdir(parents=True)
    for name in ("cluster.config", "auth.config", "webservice.config", "dns.config", "server.pfx", "test.zone"):
        (dns / name).write_text("synthetic")
    checksums = {}
    (tree / "databases").mkdir()
    for name in ("com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db"):
        database_path = tree / "databases" / name
        with sqlite3.connect(database_path) as database:
            database.execute("CREATE TABLE synthetic (id INTEGER)")
        database.close()
        checksums[name] = {"sha256": hashlib.sha256(database_path.read_bytes()).hexdigest()}
    metadata = prefs.stat()
    receipt = {
        "consistency": "xfs-snapshot-with-online-plex-db-copies",
        "images": {"plex": "lscr.io/example/plex@sha256:" + "a" * 64},
        "metadata": {
            str(prefs.relative_to(tree)): {
                "uid": metadata.st_uid,
                "gid": metadata.st_gid,
                "mode": metadata.st_mode,
                "xattrs": {},
            }
        },
        "databases": checksums,
        "plex_identity_sha256": hashlib.sha256(json.dumps(["plex-id", "processed-id"]).encode()).hexdigest(),
    }
    (tree / "receipt.json").write_text(json.dumps(receipt))
    return tree, prefs


@pytest.mark.parametrize("altered", [None, "database", "identity"])
def test_actual_fedora_restore_validator(fedora_recovery_tree, monkeypatch, altered):
    validator = load_backup_script(FEDORA_VALIDATE)
    tree, prefs = fedora_recovery_tree
    calls = []

    def podman(args, **_kwargs):
        assert args[0:2] == ["podman", "run"]
        assert "--network=none" in args and "--read-only" in args
        assert args[-2].endswith("?immutable=1")
        calls.append(args[-2])
        return subprocess.CompletedProcess(args, 0, stdout=b"ok\n")

    monkeypatch.setattr(validator.subprocess, "run", podman)
    if altered == "database":
        (tree / "databases/com.plexapp.plugins.library.db").write_bytes(b"altered database")
        with pytest.raises(ValueError, match="database does not match"):
            validator.validate(tree, full=True)
        assert not calls
    elif altered == "identity":
        prefs.write_text('<Preferences MachineIdentifier="different-id" ProcessedMachineIdentifier="processed-id"/>')
        with pytest.raises(ValueError, match="Plex identity does not match"):
            validator.validate(tree, full=True)
        assert len(calls) == 2
    else:
        validator.validate(tree, full=True)
        assert len(calls) == 2


@pytest.mark.integration
def test_verified_point_survives_protected_copy_and_full_readback(workflow, tmp_path, monkeypatch):
    binary = os.environ.get("RESTIC") or shutil.which("restic")
    if not binary:
        pytest.skip("distribution Restic binary unavailable")
    execute = workflow.execute

    def run(*argv, **kwargs):
        if argv[0] == "/usr/bin/restic":
            return execute(binary, *argv[1:], **kwargs)
        return capture_adapter(workflow, *argv, **kwargs)

    monkeypatch.setattr(workflow, "execute", run)
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))
    for repository in ("primary", "secondary"):
        (workflow.CONFIG / repository).write_text(str(tmp_path / repository) + "\n")
        (workflow.CONFIG / f"{repository}.password").write_text(f"synthetic-test-{repository}\n")
        workflow.restic(repository, "init")

    stream = "sample"
    captured, _ = workflow.publish({"capture": "adapter", "stream": stream}, {})
    primary = workflow.newest("primary", stream)
    assert "app-state-candidate" not in primary["tags"]
    workflow.copy_to_secondary({"stream": stream})
    workflow.copy_to_secondary({"stream": stream})
    assert len(workflow.snapshots("secondary", stream)) == 1
    protected = workflow.newest("secondary", stream)
    assert workflow.receipt("secondary", protected)["captured_at"] == captured

    target = tmp_path / "restore"
    workflow.restic("secondary", "restore", f"{protected['id']}:{workflow.CAPTURE}", "--verify", "--target", str(target))
    recovered = target
    assert not (recovered / "state/live.db").exists()
    assert (recovered / "verified.db").read_text() == "backed up database"
    metadata = recovered / "state/metadata"
    assert metadata.read_text() == "synthetic persisted metadata"
    assert metadata.stat().st_mode & 0o777 == 0o640
    assert os.getxattr(metadata, "user.test") == b"expected"
