#!/usr/bin/python3
"""Capture explicitly selected ZFS paths from privately mounted, owned snapshots."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

OWNER = "org.skynet:restic-capture"
DATASET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)*")
LABEL = re.compile(r"[a-z][a-z0-9_-]*")
SNAPSHOT = re.compile(r"skynet-restic-[0-9a-f]{32}")


def command(*args, allow_absent=False, timeout=60):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    if allow_absent and result.returncode == 1 and not result.stdout and not result.stderr:
        return ""
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed with status {result.returncode}")
    return result.stdout


def path(value, *, absolute=False):
    if not isinstance(value, str):
        raise ValueError("Backup paths must be strings")
    result = Path(value)
    if value != str(result) or result.is_absolute() != absolute or ".." in result.parts or any(ord(c) < 32 for c in value):
        raise ValueError("Backup paths must be canonical")
    return result


def exact_directory(value):
    if value.resolve(strict=True) != value or not value.is_dir():
        raise RuntimeError("Backup directory changed or contains a symbolic link")


def check_namespace():
    if Path("/proc/self/ns/mnt").stat().st_ino == Path("/proc/1/ns/mnt").stat().st_ino:
        raise RuntimeError("ZFS capture requires the managed service's private mount namespace")


def mounted(target, *, exact=True):
    lookup = "--mountpoint" if exact else "--target"
    output = command("findmnt", "--json", lookup, str(target), "--output", "TARGET,SOURCE,FSTYPE,OPTIONS", allow_absent=True)
    if not output:
        return None
    rows = json.loads(output)["filesystems"]
    if len(rows) != 1 or (exact and rows[0]["target"] != str(target)):
        raise RuntimeError("Ambiguous mount at a backup path")
    return rows[0]


def verify_selected_submounts(mountpoint, selected_paths, configured_mounts):
    # A dataset snapshot never includes files from a separately mounted child.
    output = command("findmnt", "--json", "--list", "--submounts", "--mountpoint", str(mountpoint), "--output", "TARGET,SOURCE,FSTYPE")
    rows = json.loads(output)["filesystems"]
    if not any(row["target"] == str(mountpoint) for row in rows):
        raise RuntimeError("The configured ZFS mount disappeared during capture preflight")
    for row in rows:
        child = Path(row["target"])
        if (
            child != mountpoint
            and any(child.is_relative_to(selected) for selected in selected_paths)
            and (row["fstype"] != "zfs" or configured_mounts.get(child) != row["source"])
        ):
            raise RuntimeError(f"Separately mounted capture path requires an explicit ZFS entry: {child}")


def dataset_entries(raw):
    if not isinstance(raw, list):
        raise ValueError("Backup datasets must be a list")
    result = []
    for item in raw:
        if not LABEL.fullmatch(item["name"]) or not DATASET.fullmatch(item["dataset"]):
            raise ValueError("Invalid backup label or ZFS dataset")
        mountpoint = path(item["mountpoint"], absolute=True)
        if not mountpoint.is_relative_to("/mnt") or mountpoint == Path("/mnt"):
            raise ValueError("ZFS capture mountpoints must be below /mnt")
        if not isinstance(item["paths"], list):
            raise ValueError("Backup path selections must be a list")
        paths = sorted({path(v) for v in item["paths"]})
        if "/" not in item["dataset"] and Path(".") in paths:
            raise ValueError("Select explicit application paths within a ZFS pool root")
        if not paths or any(".zfs" in selected.parts for selected in paths) or any(a in b.parents for a in paths for b in paths if a != b):
            raise ValueError("Select nonoverlapping paths for each dataset")
        result.append({"name": item["name"], "dataset": item["dataset"], "mountpoint": str(mountpoint), "paths": [str(p) for p in paths]})
    if not result or any(len({entry[key] for entry in result}) != len(result) for key in ("name", "dataset", "mountpoint")):
        raise ValueError("Configure unique names, datasets and mountpoints")
    return result


def install_record(record_path, entry):
    with tempfile.NamedTemporaryFile(dir=record_path.parent, mode="w", delete=False) as output:
        scratch = Path(output.name)
        try:
            json.dump(entry, output)
            output.flush()
            os.fsync(output.fileno())
            # Never overwrite evidence from an unfinished capture.
            os.link(scratch, record_path)
            fd = os.open(record_path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            scratch.unlink(missing_ok=True)


def selection(workspace, entry):
    for relative in entry["paths"]:
        yield workspace / ".snapshots" / entry["name"] / relative, workspace / "zfs" / entry["name"] / relative


def owned_snapshot(dataset, snapshot):
    name = f"{dataset}@{snapshot}"
    names = command("zfs", "list", "-H", "-t", "filesystem,snapshot", "-o", "name", "-d", "1", dataset).splitlines()
    if name not in names:
        return None
    if command("zfs", "get", "-H", "-o", "value,source", OWNER, name).strip() != f"{snapshot}\tlocal":
        raise RuntimeError("Existing ZFS snapshot has different ownership")
    return name


def verify_snapshot_mount(dest, name):
    exact_directory(dest)
    mount = mounted(dest)
    if mount is None or mount["fstype"] != "zfs" or mount["source"].split("[", 1)[0] != name or "ro" not in mount["options"].split(","):
        raise RuntimeError("Capture mount does not match its read-only ZFS snapshot")


def verify_mount(src, dest, name):
    exact_directory(src)
    verify_snapshot_mount(dest, name)
    if not src.samefile(dest):
        raise RuntimeError("Capture bind does not match its selected ZFS path")


def file_hash(file):
    if file.resolve(strict=True) != file or not file.is_file():
        raise RuntimeError("Expected a regular database export inside the capture")
    with file.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def prepare(workspace, config, record_path):
    entries = dataset_entries(config["datasets"])
    configured_mounts = {Path(entry["mountpoint"]): entry["dataset"] for entry in entries}
    for entry in entries:
        mountpoint = Path(entry["mountpoint"])
        exact_directory(mountpoint)
        mount = mounted(mountpoint)
        if mount is None or mount["source"] != entry["dataset"] or mount["fstype"] != "zfs":
            raise RuntimeError("Capture requires the exact configured ZFS dataset")
        selected_paths = [mountpoint / relative for relative in entry["paths"]]
        for selected in selected_paths:
            exact_directory(selected)
            covering = mounted(selected, exact=False)
            if covering is None or any(covering[key] != mount[key] for key in ("target", "source", "fstype")):
                raise RuntimeError("Capture path crosses a dataset boundary")
        verify_selected_submounts(mountpoint, selected_paths, configured_mounts)
    exports = {}
    export_command = config.get("export_command")
    required_exports = [path(v) for v in config.get("required_exports", [])]
    if bool(export_command) != bool(required_exports) or Path(".") in required_exports:
        raise ValueError("Configure the export command and its required artifacts together")
    if export_command:
        tool = path(export_command, absolute=True)
        if (
            tool.parent != Path("/usr/local/sbin")
            or tool.resolve(strict=True) != tool
            or not tool.is_file()
            or any(p.stat().st_uid or p.stat().st_mode & 0o022 for p in [tool, *tool.parents])
        ):
            raise RuntimeError("Database export command must be root-owned under /usr/local/sbin")
        destination = workspace / "exports"
        destination.mkdir(mode=0o700)
        command(str(tool), str(destination), timeout=1200)
        exports = {str(relative): file_hash(destination / relative) for relative in required_exports}
    snapshot = f"skynet-restic-{uuid.uuid4().hex}"
    install_record(record_path, {"snapshot": snapshot, "datasets": entries})
    roots = []
    for entry in entries:
        name = f"{entry['dataset']}@{snapshot}"
        command("zfs", "snapshot", "-o", f"{OWNER}={snapshot}", name)
        if owned_snapshot(entry["dataset"], snapshot) != name:
            raise RuntimeError("New ZFS snapshot ownership could not be confirmed")
        snapshot_root = workspace / ".snapshots" / entry["name"]
        snapshot_root.mkdir(mode=0o700, parents=True)
        exact_directory(snapshot_root)
        # Explicitly mount in this namespace. ZFS control-directory automounts
        # can propagate elsewhere and prevent bounded snapshot cleanup.
        command("mount", "-t", "zfs", "-o", "ro", "--", name, str(snapshot_root))
        verify_snapshot_mount(snapshot_root, name)
        for src, dest in selection(workspace, entry):
            exact_directory(src)
            dest.mkdir(mode=0o700, parents=True)
            exact_directory(dest)
            command("mount", "-o", "bind,ro", "--", str(src), str(dest))
            verify_mount(src, dest, name)
            roots.append(str(dest.relative_to(workspace)))
    files = [f"exports/{rel}" for rel in exports]
    (workspace / "manifest.json").write_text(json.dumps({"paths": roots + files, "evidence": {"zfs_paths": roots, "exports": exports}}))


def load_record(record_path):
    record = json.loads(record_path.read_text())
    snapshot = record["snapshot"]
    if not SNAPSHOT.fullmatch(snapshot):
        raise ValueError("Invalid snapshot ownership record")
    return snapshot, dataset_entries(record["datasets"])


def verify(workspace, record_path):
    snapshot, entries = load_record(record_path)
    for entry in entries:
        name = owned_snapshot(entry["dataset"], snapshot)
        if not name:
            raise RuntimeError("A captured ZFS snapshot disappeared")
        verify_snapshot_mount(workspace / ".snapshots" / entry["name"], name)
        for src, dest in selection(workspace, entry):
            verify_mount(src, dest, name)
    manifest = json.loads((workspace / "manifest.json").read_text())
    for relative, digest in manifest["evidence"]["exports"].items():
        if file_hash(workspace / "exports" / path(relative)) != digest:
            raise RuntimeError("Database export changed during backup")


def cleanup(workspace, record_path):
    if not record_path.exists():
        return
    snapshot, entries = load_record(record_path)
    for entry in entries:
        name = owned_snapshot(entry["dataset"], snapshot)
        for src, dest in selection(workspace, entry):
            if dest.is_symlink():
                raise RuntimeError("Unexpected link in backup workspace")
            if dest.exists() and mounted(dest):
                verify_mount(src, dest, name)
                command("umount", "--", str(dest))
        snapshot_root = workspace / ".snapshots" / entry["name"]
        if snapshot_root.is_symlink():
            raise RuntimeError("Unexpected link in backup snapshot workspace")
        if snapshot_root.exists() and mounted(snapshot_root):
            verify_snapshot_mount(snapshot_root, name)
            command("umount", "--", str(snapshot_root))
        if name:
            command("zfs", "destroy", name)
    record_path.unlink()


def validate_restore(tree, full):
    exact_directory(tree)
    receipt = json.loads((tree / "receipt.json").read_text())
    roots = [path(item) for item in receipt["zfs_paths"]]
    if not roots or any(not root.is_relative_to("zfs") or root == Path("zfs") for root in roots):
        raise ValueError("Invalid restored ZFS path manifest")
    present = [root for root in roots if (tree / root).exists()]
    if not present or (full and len(present) != len(roots)):
        raise RuntimeError("Expected ZFS paths were not restored")
    for root in present:
        exact_directory(tree / root)
    for relative, digest in receipt["exports"].items():
        if file_hash(tree / "exports" / path(relative)) != digest:
            raise RuntimeError("Restored database export checksum differs")


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "validate" and sys.argv[3] in ("sample", "full"):
        validate_restore(path(sys.argv[2], absolute=True), sys.argv[3] == "full")
        return
    if len(sys.argv) != 5:
        raise ValueError("Specify a Rocky ZFS capture operation and its paths")
    operation, raw_workspace, config_file, state = sys.argv[1:]
    workspace = path(raw_workspace, absolute=True)
    if workspace.name != "capture" or workspace.resolve() != workspace:
        raise ValueError("Unexpected capture workspace")
    os.umask(0o077)
    check_namespace()
    state_directory = path(state, absolute=True)
    exact_directory(state_directory)
    record = state_directory / "zfs-capture.json"
    if record.is_symlink() or (record.exists() and (not record.is_file() or record.stat().st_uid != 0 or record.stat().st_mode & 0o077)):
        raise RuntimeError("Backup snapshot record is not a private regular file")
    if operation == "prepare":
        config = json.loads(Path(config_file).read_text())
        prepare(workspace, config, record)
    elif operation == "verify":
        verify(workspace, record)
    elif operation == "cleanup":
        cleanup(workspace, record)
    else:
        raise ValueError("Unknown capture operation")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"Rocky ZFS capture failed ({type(error).__name__})", file=sys.stderr)
        if type(error) in (RuntimeError, ValueError):
            print(error, file=sys.stderr)
        sys.exit(1)
