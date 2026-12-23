"""Check that the backup workflow promotes and copies only complete captures."""

import datetime
import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

BACKUP = Path(__file__).resolve().parents[2] / "ansible/roles/app_state_backup/files/app-state-backup.py"
FEDORA_CAPTURE = BACKUP.with_name("fedora-media-capture.py")
FEDORA_VALIDATE = BACKUP.with_name("fedora-media-validate.py")
RULES = BACKUP.parents[2] / "service_common/templates/configs/prometheus/rules"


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


@pytest.mark.parametrize("ready", [True, False])
def test_publish_waits_for_repository_before_staging(workflow, monkeypatch, ready):
    attempts = []
    stages = []
    clock = 0

    def sleep(seconds):
        nonlocal clock
        clock += seconds

    def restic(*args, timeout):
        assert args == ("primary", "cat", "config")
        assert 0 < timeout <= 20
        attempts.append(clock)
        if not ready or len(attempts) == 1:
            raise workflow.CommandFailure("restic", 1)
        return b"{}"

    def adapter(_capture, action, _path, **_kwargs):
        stages.append(action)
        if action == "prepare":
            assert len(attempts) == 2
            raise RuntimeError("stop after confirming readiness")

    monkeypatch.setattr(workflow.time, "monotonic", lambda: clock)
    monkeypatch.setattr(workflow.time, "sleep", sleep)
    monkeypatch.setattr(workflow, "restic", restic)
    monkeypatch.setattr(workflow, "execute", adapter)
    state = {}
    error = "confirming readiness" if ready else "not ready before the capture deadline"
    with pytest.raises(RuntimeError, match=error):
        workflow.publish({"capture": "adapter", "stream": "sample", "primary_ready_wait_seconds": 16}, state)
    if ready:
        assert stages == ["cleanup", "prepare", "cleanup"]
        assert state["upload_failed"] == 0
    else:
        assert attempts[0] == 0 and attempts[-1] <= 16
        assert stages == ["cleanup"]
        assert state["upload_failed"] == 1


@pytest.mark.parametrize("resumes", [True, False])
def test_wake_job_waits_for_logind_before_repository_work(workflow, monkeypatch, resumes):
    clock = 0
    probes = []

    def sleep(seconds):
        nonlocal clock
        clock += seconds

    def read_logind(*args, timeout):
        assert args[0] == "/usr/bin/busctl" and args[-1] == "PreparingForSleep"
        assert 0 < timeout <= 5
        probes.append(clock)
        return b"b false\n" if resumes and clock == 1 else b"b true\n"

    monkeypatch.setattr(workflow, "RESUME_WAIT_SECONDS", 3)
    monkeypatch.setattr(workflow.time, "monotonic", lambda: clock)
    monkeypatch.setattr(workflow.time, "sleep", sleep)
    monkeypatch.setattr(workflow, "execute", read_logind)
    if resumes:
        monkeypatch.setattr(workflow, "restic", lambda *args, **kwargs: b"{}")
        workflow.resume_gate("mirror")
        assert probes == [0, 1]
        assert list(workflow.STATE.iterdir()) == []
    else:
        with pytest.raises(RuntimeError, match="Logind did not finish resuming"):
            workflow.wait_for_resume()
        assert probes == [0, 1, 2]


@pytest.mark.parametrize(
    ("operation", "failure"),
    [("mirror", "deadline"), ("maintain", "busctl"), ("restore", "busctl_timeout"), ("restore-full", "unexpected")],
)
def test_failed_resume_records_attempt_without_changing_recovery_evidence(workflow, tmp_path, monkeypatch, operation, failure):
    started = 2_000_000_000
    previous = dict.fromkeys(workflow.METRICS, 0) | {
        "last_attempt": started - 110,
        "last_success": started - 100,
        "last_run_success": 1,
        "recovery_point": started - 200,
        "available_bytes": 12345,
    }
    path = workflow.STATE / f"{operation}.json"
    path.write_text(json.dumps(previous))
    (workflow.CONFIG / "config.json").write_text(json.dumps({"metrics_dir": str(tmp_path), "stream": "sample"}))
    clock = iter([0, 0, 60, 60])

    def read_logind(*args, **_kwargs):
        assert args[0] == "/usr/bin/busctl" and args[-1] == "PreparingForSleep"
        if failure == "busctl":
            raise workflow.CommandFailure("busctl", 1)
        if failure == "busctl_timeout":
            raise subprocess.TimeoutExpired("busctl", 5)
        return b"b true" if failure == "deadline" else b"invalid"

    def unexpected(*_args, **_kwargs):
        pytest.fail("A resume gate must not access repositories or probe capacity")

    monkeypatch.setattr(workflow.time, "time", lambda: started)
    monkeypatch.setattr(workflow.time, "monotonic", lambda: next(clock, 60))
    monkeypatch.setattr(workflow.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(workflow, "execute", read_logind)
    monkeypatch.setattr(workflow, "restic", unexpected)
    monkeypatch.setattr(workflow, "collect_capacity", unexpected)
    error = subprocess.TimeoutExpired if failure == "busctl_timeout" else RuntimeError
    with pytest.raises(error):
        workflow.resume_gate(operation)
    expected = previous | {"last_attempt": started, "last_run_success": 0}
    assert json.loads(path.read_text()) == expected
    labels = f'stream="sample",operation="{operation}"'
    metric_path = tmp_path / f"app_state_backup_sample_{operation}.prom"
    assert set(metric_path.read_text().splitlines()) == {f"app_state_backup_{key}{{{labels}}} {value}" for key, value in expected.items()}


@pytest.mark.parametrize("outcome", ["delayed", "unreachable", "timeout", "invalid-repository"])
def test_wake_gate_requires_pinned_secondary_readiness(workflow, monkeypatch, outcome):
    (workflow.CONFIG / "config.json").write_text(json.dumps({"metrics_dir": str(workflow.STATE), "stream": "sample"}))
    clock = 0
    probes = []
    previous = dict.fromkeys(workflow.METRICS, 0) | {"last_success": 7, "last_run_success": 1, "recovery_point": 5}
    state = workflow.STATE / "mirror.json"
    state.write_text(json.dumps(previous))

    def sleep(seconds):
        nonlocal clock
        clock += seconds

    def execute(*args, timeout):
        if args[0] == "/usr/bin/busctl":
            return b"b false\n"
        assert args[0] == "/usr/bin/restic"
        assert args[args.index("--repository-file") + 1] == str(workflow.CONFIG / "secondary")
        assert "-oStrictHostKeyChecking=yes" in args[args.index("-o") + 1]
        assert f"-oUserKnownHostsFile={workflow.CONFIG}/known_hosts" in args[args.index("-o") + 1]
        assert args[-2:] == ("cat", "config") and 0 < timeout <= 4
        probes.append(clock)
        if outcome == "delayed" and len(probes) == 2:
            return b"{}"
        if outcome == "timeout":
            sleep(timeout)
            raise subprocess.TimeoutExpired("restic", timeout)
        raise workflow.CommandFailure("restic", 10 if outcome == "invalid-repository" else 1)

    monkeypatch.setattr(workflow.time, "monotonic", lambda: clock)
    monkeypatch.setattr(workflow.time, "time", lambda: 100 + clock)
    monkeypatch.setattr(workflow.time, "sleep", sleep)
    monkeypatch.setattr(workflow, "execute", execute)
    monkeypatch.setattr(workflow, "SECONDARY_READY_WAIT_SECONDS", 4)
    monkeypatch.setattr(workflow, "PRIMARY_RETRY_SECONDS", 2)

    if outcome == "delayed":
        workflow.resume_gate("mirror")
        assert probes == [0, 2]
        assert json.loads(state.read_text()) == previous
    else:
        match = "status 10" if outcome == "invalid-repository" else "not ready before the destination deadline"
        with pytest.raises(RuntimeError, match=match):
            workflow.resume_gate("mirror")
        assert clock == (0 if outcome == "invalid-repository" else 4)
        assert len(probes) == (2 if outcome == "unreachable" else 1)
        assert json.loads(state.read_text()) == previous | {"last_run_success": 0, "last_attempt": 100}


def test_unit_start_failure_preserves_recovery_evidence(workflow, monkeypatch):
    (workflow.CONFIG / "config.json").write_text(json.dumps({"metrics_dir": str(workflow.STATE), "stream": "sample"}))
    state = workflow.STATE / "mirror.json"
    previous = dict.fromkeys(workflow.METRICS, 0) | {"last_success": 10, "last_run_success": 1, "recovery_point": 8}
    state.write_text(json.dumps(previous))
    monkeypatch.setenv("SERVICE_RESULT", "exit-code")
    monkeypatch.setattr(workflow.time, "time", lambda: 20)
    workflow.record_unit_failure("mirror")
    expected = previous | {"last_run_success": 0, "last_attempt": 20}
    assert json.loads(state.read_text()) == expected
    monkeypatch.setattr(workflow.time, "time", lambda: 30)
    workflow.record_unit_failure("mirror")
    assert json.loads(state.read_text()) == expected


@pytest.mark.parametrize("crosses_midnight", [False, True])
def test_early_mirror_waits_for_todays_verified_primary(workflow, monkeypatch, crosses_midnight):
    now = datetime.datetime(2026, 1, 16, 0, 0, 5).timestamp()
    clock = now - 10 if crosses_midnight else now
    today = {"time": datetime.datetime.fromtimestamp(now).astimezone().isoformat(), "id": "a" * 64, "tags": ["run-" + "a" * 32]}
    old = {"time": datetime.datetime.fromtimestamp(now - 2 * 86400).astimezone().isoformat(), "id": "b" * 64}
    listings = iter([[old], [old, today]])
    attempts = []
    calls = []

    def sleep(seconds):
        nonlocal clock
        attempts.append(seconds)
        clock = now

    def snapshots(repository, stream, *, timeout):
        assert (repository, stream) == ("primary", "sample")
        return next(listings)

    def receipt(_repository, snapshot):
        assert snapshot is today
        return {"run": today["tags"][0], "stream": "sample"}

    monkeypatch.setattr(workflow.time, "time", lambda: clock)
    monkeypatch.setattr(workflow.time, "sleep", sleep)
    monkeypatch.setattr(workflow, "snapshots", snapshots)
    monkeypatch.setattr(workflow, "receipt", receipt)
    monkeypatch.setattr(workflow, "exact_snapshot", lambda *_args: today)
    monkeypatch.setattr(workflow, "restic", lambda *args: calls.append(args))
    assert workflow.copy_to_secondary({"stream": "sample", "mirror_wait_seconds": 30}) == (int(now), 0)
    assert attempts == [workflow.PRIMARY_RETRY_SECONDS]
    assert calls[0][-1] == today["id"]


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


def test_backup_alerts_merge_multiple_streams_without_duplicate_rules():
    environment = Environment(loader=FileSystemLoader(RULES), undefined=StrictUndefined)
    rendered = environment.get_template("infrastructure.yml.j2").render(
        app_state_backup_alert_streams=["fedora-media", "rocky-apps"],
        app_state_backup_sleeping_streams=["fedora-media"],
    )
    groups = yaml.safe_load(rendered)["groups"]
    rules = [rule for group in groups for rule in group["rules"]]
    backup_rules = [rule for rule in rules if rule["alert"].startswith("ApplicationState")]
    assert [rule["alert"] for rule in backup_rules] == [
        "ApplicationStateDatabaseBackupInvalid",
        "ApplicationStateBackupFailed",
        "ApplicationStateBackupStale",
        "ApplicationStateBackupVerificationStale",
        "ApplicationStateBackupCapacityLow",
    ]
    expressions = "\n".join(str(rule["expr"]) for rule in backup_rules)
    assert 'stream=~"fedora-media|rocky-apps"' in backup_rules[0]["expr"]
    assert 'stream="fedora-media"' in expressions and "expected_sleep" in expressions
    assert 'stream="rocky-apps"' in expressions
    failed = next(rule for rule in backup_rules if rule["alert"] == "ApplicationStateBackupFailed")
    assert 'app_state_backup_last_run_success{stream="rocky-apps"} == 0' in failed["expr"]
    for rule in backup_rules:
        assert "{{ $labels.stream }}" in rule["annotations"]["summary"]


@pytest.mark.integration
def test_sleeping_destination_alerts_keep_recovery_evidence(tmp_path):
    promtool = os.environ.get("PROMTOOL") or shutil.which("promtool")
    if not promtool:
        pytest.skip("promtool unavailable")
    environment = Environment(loader=FileSystemLoader(RULES), undefined=StrictUndefined)
    files = ["infrastructure.yml", "node-exporter.yml"]
    for filename in files:
        rules = environment.get_template(filename + ".j2").render(
            app_state_backup_alert_streams=["fedora-media"],
            app_state_backup_sleeping_streams=["fedora-media"],
        )
        (tmp_path / filename).write_text(rules)
    stream = ',stream="fedora-media"'
    mirror_labels = {"instance": "blacktop", "operation": "mirror", "stream": "fedora-media", "expected_sleep": "true"}
    tests = [
        {
            "interval": "5m",
            "input_series": [
                {"series": 'up{instance="blacktop",job="node-exporter",expected_sleep="true"}', "values": "0+0x440"},
                {"series": 'up{instance="server",job="node-exporter"}', "values": "0+0x440"},
                {"series": 'app_state_backup_recovery_point{operation="publish"' + stream + "}", "values": "0+300x440"},
                {
                    "series": 'app_state_backup_recovery_point{instance="blacktop",operation="mirror",expected_sleep="true"' + stream + "}",
                    "values": "0 0 stale",
                },
                {
                    "series": 'app_state_backup_recovery_point{instance="blacktop",operation="mirror"' + stream + "}",
                    "values": "-129600 stale",
                },
                {"series": 'app_state_backup_last_run_success{instance="plex",operation="publish"' + stream + "}", "values": "0+0x5"},
                {
                    "series": 'app_state_backup_last_run_success{instance="blacktop",operation="mirror",expected_sleep="true"'
                    + stream
                    + "}",
                    "values": "1 0 stale",
                },
            ],
            "alert_rule_test": [
                {
                    "eval_time": "15m",
                    "alertname": "PrometheusTargetDown",
                    "exp_alerts": [
                        {
                            "exp_labels": {"instance": "server", "job": "node-exporter", "severity": "critical"},
                            "exp_annotations": {
                                "summary": "Prometheus target down: node-exporter/server",
                                "description": "Prometheus has been unable to scrape node-exporter on server for 5 minutes.",
                                "priority": "8",
                            },
                        }
                    ],
                },
                {
                    "eval_time": "15m",
                    "alertname": "NodeExporterDown",
                    "exp_alerts": [
                        {
                            "exp_labels": {"instance": "server", "job": "node-exporter", "severity": "critical"},
                            "exp_annotations": {
                                "summary": "Node exporter down on server",
                                "description": "Prometheus has been unable to scrape node-exporter on server for 5 minutes.",
                                "priority": "9",
                            },
                        }
                    ],
                },
                {
                    "eval_time": "15m",
                    "alertname": "ApplicationStateBackupFailed",
                    "exp_alerts": [
                        {
                            "exp_labels": {"instance": "plex", "operation": "publish", "stream": "fedora-media", "severity": "warning"},
                            "exp_annotations": {
                                "summary": "Application state backup operation failed for fedora-media",
                                "description": "Inspect the backup unit for the operation in the alert labels. "
                                "The previous verified recovery point remains eligible for recovery.",
                            },
                        },
                        {
                            "exp_labels": mirror_labels | {"severity": "warning"},
                            "exp_annotations": {
                                "summary": "Application state backup operation failed for fedora-media",
                                "description": "Inspect the backup unit for the operation in the alert labels. "
                                "The previous verified recovery point remains eligible for recovery.",
                            },
                        },
                    ],
                },
                {"eval_time": "35h55m", "alertname": "ApplicationStateBackupStale", "exp_alerts": []},
                {
                    "eval_time": "36h",
                    "alertname": "ApplicationStateBackupStale",
                    "exp_alerts": [
                        {
                            "exp_labels": mirror_labels | {"severity": "critical"},
                            "exp_annotations": {
                                "summary": "Application state capture or protected recovery point is stale for fedora-media",
                                "description": "Confirm the source and independent destination are available and their backup jobs are running.",
                            },
                        }
                    ],
                },
            ],
        }
    ]
    fixture = tmp_path / "alerts.json"
    fixture.write_text(json.dumps({"rule_files": files, "evaluation_interval": "5m", "tests": tests}))
    result = subprocess.run([promtool, "test", "rules", fixture.name], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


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


def test_isolated_backup_stream_cannot_reuse_fedora_state_or_credentials(workflow):
    legacy_config, legacy_state, legacy_capture = workflow.CONFIG, workflow.STATE, workflow.CAPTURE
    (legacy_config / "config.json").write_text('{"stream":"fedora-media"}')
    (legacy_state / "mirror.json").write_text('{"recovery_point":123}')
    candidate = legacy_config / "rocky-apps"
    candidate.mkdir()
    (candidate / "config.json").write_text('{"stream":"different"}')

    with pytest.raises(ValueError, match="Invalid isolated backup stream"):
        workflow.select_stream("fedora-media")
    with pytest.raises(ValueError, match="differs"):
        workflow.select_stream("rocky-apps")
    assert (legacy_config, legacy_state, legacy_capture) == (workflow.CONFIG, workflow.STATE, workflow.CAPTURE)

    (candidate / "config.json").write_text('{"stream":"rocky-apps"}')
    workflow.select_stream("rocky-apps")
    assert candidate == workflow.CONFIG
    assert legacy_state / "rocky-apps" == workflow.STATE
    assert legacy_capture != workflow.CAPTURE
    assert any(f"{candidate}/known_hosts" in option for option in workflow.ssh_options())
    assert json.loads((legacy_state / "mirror.json").read_text())["recovery_point"] == 123


def test_rocky_capture_fails_before_snapshot_when_pool_root_is_missing_or_different(tmp_path, monkeypatch):
    adapter = load_backup_script(BACKUP.with_name("rocky-zfs-capture.py"))
    config = {"datasets": [{"name": "apps", "dataset": "firecuda", "mountpoint": "/mnt/firecuda", "paths": ["appdata/example"]}]}
    expected = {"source": "firecuda", "fstype": "zfs", "target": "/mnt/firecuda"}
    entries = adapter.dataset_entries(config["datasets"])
    assert entries == config["datasets"]
    assert [target.relative_to(tmp_path).as_posix() for _, target in adapter.selection(tmp_path, entries[0])] == [
        "zfs/apps/appdata/example"
    ]
    for invalid in (".", "appdata/../example", ".zfs/snapshot/other"):
        with pytest.raises(ValueError):
            adapter.dataset_entries([{**config["datasets"][0], "paths": [invalid]}])

    monkeypatch.setattr(adapter, "exact_directory", lambda _path: None)
    calls = []
    monkeypatch.setattr(adapter, "command", lambda *args, **_kw: calls.append(args))
    for mount in (None, {**expected, "source": "different"}, {**expected, "fstype": "xfs"}):
        monkeypatch.setattr(adapter, "mounted", lambda _path, current=mount: current)
        with pytest.raises(RuntimeError, match="exact configured ZFS dataset"):
            adapter.prepare(tmp_path, config, tmp_path / "record.json")
    monkeypatch.setattr(adapter, "mounted", lambda _path, *, exact=True: expected if exact else {**expected, "target": str(_path)})
    with pytest.raises(RuntimeError, match="crosses a dataset boundary"):
        adapter.prepare(tmp_path, config, tmp_path / "record.json")
    assert calls == []
    assert not (tmp_path / "record.json").exists()


def test_rocky_capture_requires_explicit_entries_for_mounts_below_selected_paths(tmp_path, monkeypatch):
    adapter = load_backup_script(BACKUP.with_name("rocky-zfs-capture.py"))
    root = "/mnt/firecuda"
    child = root + "/appdata/example/database"
    mount_rows = {
        target: {"target": target, "source": dataset, "fstype": "zfs"}
        for target, dataset in ((root, "firecuda"), (child, "firecuda/database"), (root + "/data", "firecuda/data"))
    }
    config = {"datasets": [{"name": "apps", "dataset": "firecuda", "mountpoint": root, "paths": ["appdata/example"]}]}
    monkeypatch.setattr(adapter, "exact_directory", lambda _path: None)
    monkeypatch.setattr(adapter, "mounted", lambda path, **_kwargs: mount_rows.get(str(path), mount_rows[root]))

    def mount_inventory(*args):
        assert args[:4] == ("findmnt", "--json", "--list", "--submounts")
        return json.dumps({"filesystems": list(mount_rows.values()) if args[5] == root else [mount_rows[child]]})

    monkeypatch.setattr(adapter, "command", mount_inventory)
    record = tmp_path / "record.json"
    with pytest.raises(RuntimeError, match="requires an explicit ZFS entry"):
        adapter.prepare(tmp_path, config, record)
    assert not record.exists()

    config["datasets"].append({"name": "database", "dataset": "firecuda/database", "mountpoint": child, "paths": ["main"]})
    monkeypatch.setattr(adapter, "mounted", lambda path, **_kwargs: mount_rows[child if str(path).startswith(child) else root])

    class PreflightPassed(Exception):
        pass

    def verified_record(_record, content):
        assert content["datasets"] == config["datasets"]
        raise PreflightPassed

    monkeypatch.setattr(adapter, "install_record", verified_record)
    with pytest.raises(PreflightPassed):
        adapter.prepare(tmp_path, config, record)


def test_rocky_capture_cleanup_uses_persisted_ownership_after_workspace_is_removed(tmp_path, monkeypatch):
    adapter = load_backup_script(BACKUP.with_name("rocky-zfs-capture.py"))
    snapshot = "skynet-restic-" + "a" * 32
    name = f"firecuda/appdata@{snapshot}"
    record = tmp_path / "record.json"
    entry = {"name": "apps", "dataset": "firecuda/appdata", "mountpoint": "/mnt/firecuda/appdata", "paths": ["example"]}
    record.write_text(json.dumps({"snapshot": snapshot, "datasets": [entry]}))
    workspace = tmp_path / "missing-run-directory" / "capture"
    destroyed = []
    property_source = "inherited from firecuda/appdata"

    def fake_zfs(*argv, **_kwargs):
        if argv[1] == "list":
            return f"firecuda/appdata\n{name}\nfirecuda/appdata@manual-cutover\n"
        if argv[1] == "get":
            assert argv[-1] == name
            return f"{snapshot}\t{property_source}\n"
        assert argv[1] == "destroy"
        destroyed.append(argv[-1])

    monkeypatch.setattr(adapter, "command", fake_zfs)
    with pytest.raises(RuntimeError, match="different ownership"):
        adapter.cleanup(workspace, record)
    assert record.exists() and not destroyed

    property_source = "local"
    adapter.cleanup(workspace, record)
    adapter.cleanup(workspace, record)
    assert destroyed == [name]
    assert not record.exists()


def test_rocky_restored_snapshot_requires_selected_paths_and_verified_exports(tmp_path):
    adapter = load_backup_script(BACKUP.with_name("rocky-zfs-capture.py"))
    selected = tmp_path / "zfs/apps/example"
    selected.mkdir(parents=True)
    export = tmp_path / "exports/database.dump"
    export.parent.mkdir()
    export.write_bytes(b"synthetic dump")
    (tmp_path / "receipt.json").write_text(
        json.dumps(
            {
                "zfs_paths": ["zfs/apps/example", "zfs/apps/another"],
                "exports": {"database.dump": hashlib.sha256(export.read_bytes()).hexdigest()},
            }
        )
    )
    adapter.validate_restore(tmp_path, full=False)
    with pytest.raises(RuntimeError, match="not restored"):
        adapter.validate_restore(tmp_path, full=True)
    (selected.parent / "another").mkdir()
    adapter.validate_restore(tmp_path, full=True)
    export.write_bytes(b"different dump")
    with pytest.raises(RuntimeError, match="checksum differs"):
        adapter.validate_restore(tmp_path, full=True)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("blocked_attempts", "resume_status", "isolate", "expected_attempts"),
    [(0, 0, False, 1), (1, 0, True, 2), (0, 1, True, 1), (2, 0, False, 2), ("hang", 0, False, 1)],
)
def test_wake_unit_retries_only_before_inhibited_work_starts(
    workflow, tmp_path, monkeypatch, capfd, blocked_attempts, resume_status, isolate, expected_attempts
):
    templates = BACKUP.parents[1] / "templates"
    environment = Environment(loader=FileSystemLoader(templates), trim_blocks=True, lstrip_blocks=True, undefined=StrictUndefined)
    unit = environment.get_template("app-state-backup.service.j2").render(
        ansible_managed="test",
        app_state_backup_operation="mirror",
        app_state_backup_mirror_wait_seconds=900,
        app_state_backup_wake_system=True,
        app_state_backup_stream="rocky-apps",
        app_state_backup_isolate_stream=isolate,
    )
    assert "ExecStartPre=" not in unit
    assert "After=systemd-logind.service" in unit
    assert "After=network-online.target" not in unit
    assert "ExecStopPost=/usr/local/sbin/app-state-backup record-unit-failure mirror" in unit
    stream = "rocky-apps" if isolate else None
    stream_args = ["--stream", stream] if stream else []
    arguments = shlex.split(next(line.removeprefix("ExecStart=") for line in unit.splitlines() if line.startswith("ExecStart=")))
    assert arguments == ["/usr/local/sbin/app-state-backup", "run-inhibited", "mirror", *stream_args]

    inhibitor = tmp_path / "inhibit"
    inhibitor.write_text(
        """#!/bin/sh
set -eu
test "$1" = --what=idle:sleep:handle-lid-switch
test "$2" = --mode=block
echo attempt >> "$ATTEMPT_FILE"
if [ "$BLOCKED_ATTEMPTS" = hang ]; then exec /bin/sleep 20; fi
count=$(wc -l < "$ATTEMPT_FILE")
if [ "$count" -le "$BLOCKED_ATTEMPTS" ]; then exit 1; fi
while [ "$1" != /bin/sh ]; do shift; done
touch "$HOLD_FILE"
trap 'rm -- "$HOLD_FILE"' EXIT
HOLD=active "$@"
"""
    )
    app = tmp_path / "backup"
    app.write_text(
        f"""import os
import sys
assert os.environ["HOLD"] == "active"
print(" ".join(sys.argv[1:]))
if sys.argv[1] == "wait-for-resume":
    sys.exit({resume_status})
"""
    )
    sleep = tmp_path / "sleep"
    sleep.write_text('#!/bin/sh\n[ "$HOLD" = active ] || exit 91\nprintf "scrape window\n"\n')
    for item in (inhibitor, sleep):
        item.chmod(0o700)
    held = tmp_path / "held"
    attempts = tmp_path / "attempts"
    (workflow.CONFIG / "config.json").write_text(json.dumps({"stream": "sample", "metrics_dir": str(workflow.STATE)}))
    previous = {"last_attempt": 115, "last_success": 110, "last_run_success": 0, "recovery_point": 105}
    state_file = workflow.STATE / "mirror.json"
    state_file.write_text(json.dumps(previous))

    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("HOLD_FILE", str(held))
    monkeypatch.setenv("ATTEMPT_FILE", str(attempts))
    monkeypatch.setenv("BLOCKED_ATTEMPTS", str(blocked_attempts))
    monkeypatch.setattr(workflow, "SYSTEMD_INHIBIT", str(inhibitor))
    monkeypatch.setattr(workflow, "INHIBITOR_START_WAIT_SECONDS", 2)
    monkeypatch.setattr(workflow, "__file__", str(app))
    monkeypatch.setattr(workflow.time, "time", lambda: 120)

    before = workflow.time.monotonic()
    result = workflow.run_inhibited("mirror", stream)
    elapsed = workflow.time.monotonic() - before
    assert attempts.read_text().splitlines() == ["attempt"] * expected_attempts
    stdout = capfd.readouterr().out
    if blocked_attempts in (2, "hang"):
        assert result == 1 and stdout == ""
        assert elapsed < 8
        state = json.loads(state_file.read_text())
        assert {key: state[key] for key in previous} == previous | {"last_attempt": 120}
        metrics = (workflow.STATE / "app_state_backup_sample_mirror.prom").read_text()
        assert 'app_state_backup_last_run_success{stream="sample",operation="mirror"} 0\n' in metrics
        assert 'app_state_backup_recovery_point{stream="sample",operation="mirror"} 105\n' in metrics
    else:
        operation = " ".join(["mirror", *stream_args])
        expected = [f"wait-for-resume {operation}"]
        if resume_status == 0:
            expected.append(operation)
        assert result == resume_status
        assert stdout.splitlines() == [*expected, "scrape window"]
    assert not held.exists()
