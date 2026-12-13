#!/usr/bin/python3
"""Validate a private restore without starting Plex or joining the DNS cluster."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

SQLITE = "/usr/lib/plexmediaserver/Plex SQLite"


def validate(tree, full):
    receipt = json.loads((tree / "receipt.json").read_text())
    if receipt["consistency"] != "xfs-snapshot-with-online-plex-db-copies":
        raise ValueError("Unexpected Fedora capture format")
    image = receipt["images"]["plex"]
    if not re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[a-f0-9]{64}", image):
        raise ValueError("Invalid Plex recovery image identity")
    for name, expected in receipt["metadata"].items():
        path = tree / name
        if not path.exists() and not full:
            continue
        metadata = path.stat()
        xattrs = {key: hashlib.sha256(os.getxattr(path, key)).hexdigest() for key in os.listxattr(path) if key != "security.selinux"}
        if (metadata.st_uid, metadata.st_gid, metadata.st_mode) != (
            expected["uid"],
            expected["gid"],
            expected["mode"],
        ) or xattrs != expected["xattrs"]:
            raise ValueError("Restored storage metadata did not match the capture receipt")
    names = ("com.plexapp.plugins.library.db", "com.plexapp.plugins.library.blobs.db")
    with tempfile.TemporaryDirectory(prefix="plex-sqlite-", dir=tree.parent) as directory:
        for name in names:
            database = tree / "databases" / name
            with database.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest != receipt["databases"][name]["sha256"]:
                raise ValueError("Restored Plex database does not match the capture")
            shutil.copyfile(database, Path(directory) / name)
            result = subprocess.run(
                [
                    "podman",
                    "run",
                    "--rm",
                    "--pull=never",
                    "--network=none",
                    "--read-only",
                    "--cap-drop=all",
                    "--security-opt=no-new-privileges",
                    "-v",
                    f"{directory}:/verify:ro,Z",
                    "--entrypoint",
                    SQLITE,
                    image,
                    "-readonly",
                    "-batch",
                    "-bail",
                    f"file:/verify/{name}?immutable=1",
                    "PRAGMA integrity_check;",
                ],
                capture_output=True,
                check=True,
                timeout=180,
            )
            if result.stdout.strip() != b"ok":
                raise ValueError("Restored Plex database failed SQLite integrity check")
    plex = tree / "root/opt/plex/Library/Application Support/Plex Media Server"
    preferences = ET.parse(plex / "Preferences.xml").getroot()
    identity = [preferences.attrib[key] for key in ("MachineIdentifier", "ProcessedMachineIdentifier")]
    if not all(identity) or hashlib.sha256(json.dumps(identity).encode()).hexdigest() != receipt["plex_identity_sha256"]:
        raise ValueError("Plex identity does not match the capture receipt")
    if full and not (plex / "Metadata").is_dir():
        raise ValueError("Plex library metadata missing")
    dns = tree / "root/opt/technitium-recovery"
    for name in ("cluster.config", "auth.config", "webservice.config", "dns.config"):
        if not (dns / name).is_file() or not (dns / name).stat().st_size:
            raise ValueError("Technitium identity or configuration missing")
    if not any(dns.rglob("*.pfx")) or not any(dns.rglob("*.zone")):
        raise ValueError("Technitium TLS material or authoritative zones missing")


if __name__ == "__main__":
    try:
        validate(Path(sys.argv[1]), sys.argv[2] == "full")
    except (ValueError, KeyError, OSError, ET.ParseError, subprocess.SubprocessError) as error:
        sys.exit(f"Fedora restore validation failed ({type(error).__name__})")
