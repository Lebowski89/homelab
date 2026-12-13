"""Check that the backup workflow promotes and copies only complete captures."""

import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[2] / "ansible/roles/app_state_backup/files/app-state-backup.py"
FEDORA_CAPTURE = BACKUP.with_name("fedora-media-capture.py")


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("app_state_backup", BACKUP)
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    monkeypatch.setattr(backup, "CAPTURE", tmp_path / "capture")
    monkeypatch.setattr(backup, "CONFIG", tmp_path / "config")
    backup.CONFIG.mkdir()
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
    spec = importlib.util.spec_from_file_location("fedora_media_capture", FEDORA_CAPTURE)
    capture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(capture)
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
