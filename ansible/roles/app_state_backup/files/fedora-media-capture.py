#!/usr/bin/python3
"""Capture the Fedora media server without stopping application writers."""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

ORIGIN = Path("/dev/fedora/root")
SNAPSHOT = Path("/dev/fedora/homelab_appstate_plex")
OWNER_TAG = "homelab_appstate_plex"
STAGING_RECORD = Path("/var/lib/app-state-backup/plex-staging.json")
STAGING_PREFIX = "/tmp/.homelab-plex-backup-"
CONTAINER_ID = re.compile(r"[a-f0-9]{64}")
SQLITE = "/usr/lib/plexmediaserver/Plex SQLite"
DATABASES = ("com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db")
DB_DIR = Path("opt/plex/Library/Application Support/Plex Media Server/Plug-in Support/Databases")
REQUIRED = (
    "opt/plex",
    "opt/kometa",
    "opt/imagemaid",
    "opt/technitium-recovery",
    "opt/haproxy",
    "etc/keepalived",
    "etc/alloy",
    "var/lib/alloy",
    "var/lib/tailscale",
)
HOST_STATE = (
    "etc/NetworkManager",
    "etc/systemd/resolved.conf",
    "etc/systemd/resolved.conf.d",
    "etc/ssh",
    "etc/cron.d",
    "etc/crontab",
    "var/spool/cron",
    "var/lib/native_services/keepalived.json",
    "var/lib/native_services/node-exporter.json",
    "var/lib/service-firewall",
)


class DatabaseValidationError(RuntimeError):
    """The capture cannot provide a validated Plex database."""


def command(*args, timeout=60):
    completed = subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(f"{Path(args[0]).name} exited with status {completed.returncode}")
    return completed.stdout.decode().strip()


def lvs(name):
    report = json.loads(command("lvs", "--reportformat", "json", "-o", "vg_name,lv_name,origin,lv_attr,lv_tags,data_percent", name))
    return report["report"][0]["lv"][0]


def owned_snapshot(snapshot):
    if (
        snapshot["vg_name"] != "fedora"
        or snapshot["lv_name"] != SNAPSHOT.name
        or snapshot["origin"] != "root"
        or OWNER_TAG not in snapshot["lv_tags"].split(",")
        or not snapshot["lv_attr"].startswith("s")
    ):
        raise RuntimeError("Refusing to use or remove an unowned snapshot")
    return snapshot


def begin_snapshot(root):
    source = command("findmnt", "-n", "-o", "SOURCE,FSTYPE", "--target", "/opt/plex").split()
    if len(source) != 2 or Path(source[0]).resolve() != ORIGIN.resolve() or source[1] != "xfs":
        raise RuntimeError("Plex storage differs from the verified Fedora XFS volume")
    if not lvs("fedora/root")["lv_attr"].startswith("-"):
        raise RuntimeError("Expected a conventional LVM origin")
    free = int(float(command("vgs", "--noheadings", "--units", "b", "--nosuffix", "-o", "vg_free", "fedora")))
    if free < 24 * 1024**3:
        raise RuntimeError("Insufficient VG reserve for a 16 GiB backup snapshot")
    if SNAPSHOT.exists():
        raise RuntimeError("Previous backup snapshot requires guarded cleanup")
    command("lvcreate", "--snapshot", "--size", "16G", "--name", SNAPSHOT.name, "--addtag", OWNER_TAG, str(ORIGIN))
    owned_snapshot(lvs("fedora/" + SNAPSHOT.name))
    root.mkdir()
    command("mount", "-t", "xfs", "-o", "ro,nouuid,nodev,nosuid,noexec", str(SNAPSHOT), str(root))


def verify(workspace):
    snapshot = owned_snapshot(lvs("fedora/" + SNAPSHOT.name))
    if snapshot["lv_attr"][4] != "a" or float(snapshot["data_percent"]) >= 90:
        raise RuntimeError("Backup snapshot is inactive or its copy-on-write reserve is exhausted")
    source = command("findmnt", "-n", "-o", "SOURCE", "--mountpoint", str(workspace / "root"))
    if Path(source).resolve() != SNAPSHOT.resolve():
        raise RuntimeError("Backup mount no longer references the owned LVM snapshot")


def cleanup(workspace):
    cleanup_snapshot(workspace)
    cleanup_plex_staging()


def cleanup_snapshot(workspace):
    root = workspace / "root"
    # Look up the LV in metadata even when systemd removed the workspace or
    # the LV is inactive and has no device node.
    report = json.loads(command("lvs", "--reportformat", "json", "-o", "vg_name,lv_name,origin,lv_attr,lv_tags", "fedora"))
    snapshots = [lv for lv in report["report"][0]["lv"] if lv["lv_name"] == SNAPSHOT.name]
    if not snapshots:
        if root.is_mount():
            raise RuntimeError("Refusing to unmount a filesystem without the owned snapshot")
        return
    if len(snapshots) != 1:
        raise RuntimeError("Snapshot lookup did not identify a unique LV")
    snapshot = owned_snapshot(snapshots[0])
    if root.is_mount():
        verify_mount = command("findmnt", "-n", "-o", "SOURCE", "--mountpoint", str(root))
        if Path(verify_mount).resolve() != SNAPSHOT.resolve():
            raise RuntimeError("Refusing to unmount an unrelated filesystem")
        command("umount", str(root))
        snapshot = owned_snapshot(lvs("fedora/" + SNAPSHOT.name))
    if snapshot["lv_attr"][5:6] != "-":
        raise RuntimeError("Refusing to remove a backup snapshot whose closed state could not be verified")
    command("lvremove", "--yes", "fedora/" + SNAPSHOT.name)


def record_plex_staging(container, nonce):
    if STAGING_RECORD.exists() or STAGING_RECORD.is_symlink():
        raise RuntimeError("Previous Plex staging requires guarded cleanup")
    with tempfile.NamedTemporaryFile(mode="w", dir=STAGING_RECORD.parent, delete=False) as record:
        temporary = Path(record.name)
        try:
            json.dump({"container": container, "nonce": nonce}, record)
            record.flush()
            os.fsync(record.fileno())
            temporary.replace(STAGING_RECORD)
            directory_fd = os.open(STAGING_RECORD.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)


def cleanup_plex_staging():
    if not STAGING_RECORD.exists() and not STAGING_RECORD.is_symlink():
        return
    if STAGING_RECORD.is_symlink() or not STAGING_RECORD.is_file():
        raise RuntimeError("Invalid Plex staging record")
    record = json.loads(STAGING_RECORD.read_text())
    container, nonce = record["container"], record["nonce"]
    if not CONTAINER_ID.fullmatch(container) or not re.fullmatch(r"[a-f0-9]{32}", nonce):
        raise RuntimeError("Invalid Plex staging identity")
    present = command("podman", "ps", "--all", "--no-trunc", "--filter", f"id={container}", "--format", "{{.ID}}")
    if present:
        if present != container:
            raise RuntimeError("Plex staging container identity could not be verified")
        # The host writer lock prevents another capture from starting. The
        # container lock also covers SQLite processes that outlive podman exec.
        command(
            "podman",
            "exec",
            "--user",
            "abc",
            container,
            "sh",
            "-ec",
            """
stage=$1
if [ ! -e "$stage" ] && [ ! -L "$stage" ]; then exit 0; fi
test ! -L /tmp
test ! -L "$stage"
test -d "$stage"
test "$(stat -c '%u:%a' -- "$stage")" = "$(id -u):700"
lock=$stage/.lock
test ! -L "$lock"
if [ -e "$lock" ]; then test -f "$lock"; fi
exec flock --no-fork --nonblock "$lock" sh -ec '
    stage=$1
    shift
    for db in "$@"; do
        rm -f -- "$stage/$db" "$stage/$db-wal" "$stage/$db-shm" "$stage/$db-journal"
    done
    rm -- "$stage/.lock"
    rmdir -- "$stage"
' sh "$@"
""",
            "sh",
            STAGING_PREFIX + nonce,
            *DATABASES,
        )
    # An absent container has no writable layer to clean. Never target its replacement.
    STAGING_RECORD.unlink()


def recovery_metadata(path):
    metadata = path.stat()
    return {
        "uid": metadata.st_uid,
        "gid": metadata.st_gid,
        "mode": metadata.st_mode,
        "xattrs": {key: hashlib.sha256(os.getxattr(path, key)).hexdigest() for key in os.listxattr(path) if key != "security.selinux"},
    }


def plex_databases(workspace):
    container_dir = "/config/" + str(DB_DIR.relative_to("opt/plex"))

    database_bytes = sum((workspace / "root" / DB_DIR / name).stat().st_size for name in DATABASES)
    if shutil.disk_usage(workspace).free < 2 * database_bytes + 256 * 1024**2:
        raise RuntimeError("Insufficient workspace for verified Plex database copies")

    container = command("podman", "inspect", "--type", "container", "--format", "{{.Id}}", "plex")
    if not CONTAINER_ID.fullmatch(container):
        raise RuntimeError("Could not identify the Plex container")
    nonce = uuid.uuid4().hex
    staging = STAGING_PREFIX + nonce
    record_plex_staging(container, nonce)

    def plex_exec(*args, timeout=60):
        return command(
            "podman",
            "exec",
            "--user",
            "abc",
            container,
            "flock",
            "--no-fork",
            "--nonblock",
            f"{staging}/.lock",
            *args,
            timeout=timeout,
        )

    result = {}
    try:
        command("podman", "exec", "--user", "abc", container, "mkdir", "-m", "700", "--", staging)
        for name in DATABASES:
            source, temporary = f"{container_dir}/{name}", f"{staging}/{name}"
            plex_exec(
                "timeout",
                "90",
                SQLITE,
                "-readonly",
                "-batch",
                "-bail",
                "-cmd",
                ".timeout 10000",
                source,
                ".backup " + shlex.quote(temporary),
                timeout=100,
            )
            completed = time.time_ns()
            if (
                plex_exec("timeout", "150", SQLITE, "-readonly", "-batch", "-bail", temporary, "PRAGMA integrity_check;", timeout=160)
                != "ok"
            ):
                raise RuntimeError("Plex database integrity check failed")
            saved = workspace / "databases" / name
            command("podman", "cp", f"{container}:{temporary}", str(saved), timeout=120)
            original = workspace / "root" / DB_DIR / name
            with saved.open("rb") as copy:
                if copy.read(16) != b"SQLite format 3\x00":
                    raise RuntimeError("Captured Plex database is missing or invalid")
                copy.seek(0)
                checksum = hashlib.file_digest(copy, "sha256").hexdigest()
            metadata = original.stat()
            os.chown(saved, metadata.st_uid, metadata.st_gid)
            shutil.copystat(original, saved)
            if {key: os.getxattr(original, key) for key in os.listxattr(original)} != {
                key: os.getxattr(saved, key) for key in os.listxattr(saved)
            }:
                raise RuntimeError("Could not preserve Plex database security metadata")
            result[name] = {"captured_at_ns": completed, "bytes": saved.stat().st_size, "sha256": checksum}
    finally:
        cleanup_plex_staging()
    return result


def prepare(workspace):
    root = workspace / "root"
    begin_snapshot(root)
    for name in REQUIRED:
        if not (root / name).is_dir():
            raise RuntimeError("Required application directory missing from the filesystem snapshot")

    dns = root / "opt/technitium-recovery"
    for name in ("cluster.config", "auth.config", "webservice.config", "dns.config"):
        if not (dns / name).is_file() or (dns / name).stat().st_size == 0:
            raise RuntimeError("Required Technitium identity or configuration is missing")
    if not any(dns.rglob("*.pfx")) or not any(dns.rglob("*.zone")):
        raise RuntimeError("Technitium snapshot is missing TLS material or authoritative zone files")

    (workspace / "databases").mkdir(mode=0o700)
    try:
        databases = plex_databases(workspace)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        raise DatabaseValidationError("Plex database capture or validation failed") from error
    exclusions = [str(Path("root") / DB_DIR / (db + suffix)) for db in DATABASES for suffix in ("", "-wal", "-shm", "-journal")]
    # Plex scheduled database backups and all persistent metadata remain included.
    paths = ["databases", *(f"root/{name}" for name in (*REQUIRED, *HOST_STATE) if (root / name).exists())]
    images = {name: command("podman", "inspect", "--format", "{{.ImageName}}", name) for name in ("plex", "technitium-secondary")}
    if not all(re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[a-f0-9]{64}", value) for value in images.values()):
        raise RuntimeError("Could not pin recovery tooling to the installed images")
    metadata_paths = [
        *(f"databases/{name}" for name in DATABASES),
        str(Path("root") / DB_DIR.parent.parent / "Preferences.xml"),
        "root/opt/technitium-recovery/cluster.config",
        "root/etc/keepalived/keepalived.conf",
    ]
    preferences = ET.parse(root / DB_DIR.parent.parent / "Preferences.xml").getroot()
    identity = [preferences.attrib[key] for key in ("MachineIdentifier", "ProcessedMachineIdentifier")]
    if not all(identity):
        raise RuntimeError("Plex server identity is missing from its preferences")
    evidence = {
        "databases": databases,
        "images": images,
        "metadata": {path: recovery_metadata(workspace / path) for path in metadata_paths},
        "plex_identity_sha256": hashlib.sha256(json.dumps(identity).encode()).hexdigest(),
        "consistency": "xfs-snapshot-with-online-plex-db-copies",
    }
    (workspace / "manifest.json").write_text(json.dumps({"paths": paths, "excludes": exclusions, "evidence": evidence}))


if __name__ == "__main__":
    try:
        {"prepare": prepare, "verify": verify, "cleanup": cleanup}[sys.argv[1]](Path(sys.argv[2]))
    except DatabaseValidationError as error:
        print(error, file=sys.stderr)
        sys.exit(20)
    except (ValueError, OSError, RuntimeError, KeyError, ET.ParseError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error) if isinstance(error, RuntimeError) else f"Fedora capture failed ({type(error).__name__})")
