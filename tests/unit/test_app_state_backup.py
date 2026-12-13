"""Check that the backup workflow promotes and copies only complete captures."""

import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[2] / "ansible/roles/app_state_backup/files/app-state-backup.py"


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
    assert calls == ["cat", "prepare", "backup", "cleanup"]
    assert not workflow.CAPTURE.exists()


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
