#!/usr/bin/env python3
"""Build, verify and install locked offline Ansible collection bundles.

``ansible/requirements.yml`` remains the direct-dependency source of truth. An
explicit refresh resolves official upstream release tags and commits, builds
collection artifacts with ``ansible-galaxy collection build`` from clean source
archives, verifies licences and transitive dependencies, and writes the
integrity lock and versioned bundle. Routine CI and workstation/Forgejo runs
only verify and install an existing lock and bundle; they never contact Galaxy.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import gzip
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

import yaml

SCHEMA_VERSION = 1
BUNDLE_KIND = "homelab-ansible-collection-bundle"
SOURCE_ORIGIN = "upstream-source-build"
NAME_RE = re.compile(r"^[a-z0-9_]+[.][a-z0-9_]+$")
SEMVER_RE = re.compile(r"^[vV]?(?P<major>\d+)[.](?P<minor>\d+)[.](?P<patch>\d+)$")
DEFAULT_LICENSE_TEXT_DIR = Path(__file__).resolve().parents[1] / "ansible/collection-license-texts"
FORBIDDEN_MEMBER_RE = re.compile(
    r"(^|/)(vault\.yml|netbox\.yml|hosts\.ini|private\.auto\.tfvars|secrets\.auto\.tfvars|"
    r"terraform\.tfstate(\..*)?|crash(\..*)?\.log|\.ansible_become_pass|\.ansible_vault_pass|"
    r"netbox_api_dump\.json|id_rsa|id_ed25519)$"
)
LICENSE_NAME_RE = re.compile(r"^(COPYING|LICENSE|PSF-license|simplified_bsd|NOTICE)", re.IGNORECASE)


class BundleError(RuntimeError):
    """A deterministic, user-actionable bundle failure."""


class IndentedYamlDumper(yaml.SafeDumper):
    """Indent block sequences below their mapping keys for ansible-lint/yamllint."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> Any:
        return super().increase_indent(flow, False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_relative_path(raw: str) -> str:
    path = Path(raw)
    if not raw or path.is_absolute() or ".." in path.parts:
        raise BundleError(f"Unsafe relative path in archive: {raw!r}")
    return path.as_posix()


def parse_semver(version: str) -> tuple[int, int, int]:
    match = SEMVER_RE.fullmatch(version)
    if match is None:
        raise BundleError(f"Version is not a supported stable semantic version: {version!r}")
    return int(match["major"]), int(match["minor"]), int(match["patch"])


def parse_requirements(path: Path) -> tuple[dict[str, str], str]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise BundleError(f"Unable to read requirements file {path}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("collections"), list) or not data["collections"]:
        raise BundleError(f"{path} must contain a non-empty 'collections' list")
    unexpected = set(data) - {"collections"}
    if unexpected:
        raise BundleError(f"{path} contains unsupported top-level keys: {sorted(unexpected)}")
    requirements: dict[str, str] = {}
    for item in data["collections"]:
        if not isinstance(item, dict) or set(item) != {"name", "version"}:
            raise BundleError(f"{path} collection entries must contain only name and version: {item!r}")
        name, version = item["name"], item["version"]
        if not isinstance(name, str) or NAME_RE.fullmatch(name) is None:
            raise BundleError(f"Invalid collection name in {path}: {name!r}")
        if not isinstance(version, str):
            raise BundleError(f"Collection version must be an exact string pin: {name}")
        parse_semver(version)
        if name in requirements:
            raise BundleError(f"Duplicate collection pin in {path}: {name}")
        requirements[name] = version
    return requirements, sha256_bytes(path.read_bytes())


def load_sources(path: Path) -> dict[str, dict[str, Any]]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise BundleError(f"Unable to read collection sources file {path}: {error}") from error
    if not isinstance(data, dict) or data.get("version") != SCHEMA_VERSION or not isinstance(data.get("collections"), dict):
        raise BundleError(f"{path} must contain version: {SCHEMA_VERSION} and a collections mapping")
    sources: dict[str, dict[str, Any]] = {}
    for name, entry in sorted(data["collections"].items()):
        if not isinstance(name, str) or NAME_RE.fullmatch(name) is None or not isinstance(entry, dict):
            raise BundleError(f"Invalid collection source entry in {path}: {name!r}")
        repository = entry.get("repository")
        tag = entry.get("tag")
        preparation = entry.get("release_preparation", "none")
        if not isinstance(repository, str) or not repository.strip() or repository != repository.strip():
            raise BundleError(f"Collection source {name} requires a non-empty repository URL")
        if not isinstance(tag, str) or "{version}" not in tag or tag != tag.strip():
            raise BundleError(f"Collection source {name} requires a tag pattern containing {{version}}")
        if preparation not in {"none", "galaxy-yml-version-from-tag"}:
            raise BundleError(f"Collection source {name} has unsupported release_preparation: {preparation!r}")
        sources[name] = {"repository": repository, "tag": tag, "release_preparation": preparation}
    return sources


def load_yaml_file(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise BundleError(f"Unable to read {path}: {error}") from error
    if not isinstance(data, dict):
        raise BundleError(f"{path} must contain a YAML mapping")
    return data


def validate_lock_document(lock: dict[str, Any]) -> None:
    if lock.get("schema_version") != SCHEMA_VERSION:
        raise BundleError(f"Unsupported dependency lock schema version: {lock.get('schema_version')!r}")
    if not isinstance(lock.get("requirements_sha256"), str) or re.fullmatch(r"[0-9a-f]{64}", lock["requirements_sha256"]) is None:
        raise BundleError("Dependency lock has an invalid requirements_sha256")
    build_tool = lock.get("build_tool")
    if not isinstance(build_tool, dict) or not isinstance(build_tool.get("name"), str) or not isinstance(build_tool.get("version"), str):
        raise BundleError("Dependency lock is missing build_tool name/version")
    bundle = lock.get("bundle")
    if not isinstance(bundle, dict):
        raise BundleError("Dependency lock is missing bundle metadata")
    for key in ("asset", "release_tag", "sha256"):
        if not isinstance(bundle.get(key), str) or not bundle[key]:
            raise BundleError(f"Dependency lock bundle.{key} is missing")
    if re.fullmatch(r"[0-9a-f]{64}", bundle["sha256"]) is None:
        raise BundleError("Dependency lock bundle.sha256 is invalid")
    if not isinstance(bundle.get("size"), int) or bundle["size"] < 0:
        raise BundleError("Dependency lock bundle.size is invalid")
    if safe_relative_path(bundle["asset"]) != bundle["asset"] or "/" in bundle["asset"]:
        raise BundleError("Dependency lock bundle.asset must be a plain filename")
    collections = lock.get("collections")
    if not isinstance(collections, dict) or not collections:
        raise BundleError("Dependency lock collections mapping is missing or empty")
    for name, entry in collections.items():
        if not isinstance(name, str) or NAME_RE.fullmatch(name) is None or not isinstance(entry, dict):
            raise BundleError(f"Dependency lock has invalid collection entry: {name!r}")
        if entry.get("origin") != SOURCE_ORIGIN:
            raise BundleError(f"{name}: unsupported artifact origin {entry.get('origin')!r}")
        if not isinstance(entry.get("version"), str):
            raise BundleError(f"{name}: collection version is missing")
        parse_semver(entry["version"])
        if not isinstance(entry.get("direct"), bool):
            raise BundleError(f"{name}: direct flag is missing")
        for key in ("source_repository", "release_tag", "release_commit", "artifact", "artifact_sha256"):
            if not isinstance(entry.get(key), str) or not entry[key]:
                raise BundleError(f"{name}: lock field {key} is missing")
        if re.fullmatch(r"[0-9a-f]{40}", entry["release_commit"]) is None:
            raise BundleError(f"{name}: release_commit must be an exact 40-character Git SHA")
        if re.fullmatch(r"[0-9a-f]{64}", entry["artifact_sha256"]) is None:
            raise BundleError(f"{name}: artifact_sha256 is invalid")
        safe_relative_path(entry["artifact"])
        if not isinstance(entry.get("artifact_size"), int) or entry["artifact_size"] < 0:
            raise BundleError(f"{name}: artifact_size is invalid")
        if not isinstance(entry.get("dependencies"), dict):
            raise BundleError(f"{name}: dependencies must be a mapping")
        for dependency, specifier in entry["dependencies"].items():
            if not isinstance(dependency, str) or NAME_RE.fullmatch(dependency) is None or not isinstance(specifier, str):
                raise BundleError(f"{name}: invalid dependency declaration {dependency!r}: {specifier!r}")
        if not isinstance(entry.get("license_spdx"), list) or not all(isinstance(item, str) for item in entry["license_spdx"]):
            raise BundleError(f"{name}: license_spdx must be a list of strings")
        if entry.get("license_file") is not None and not isinstance(entry.get("license_file"), str):
            raise BundleError(f"{name}: license_file must be a string or null")
        if not isinstance(entry.get("license_files"), list) or not all(isinstance(item, str) for item in entry["license_files"]):
            raise BundleError(f"{name}: license_files must be a list of paths")


def check_requirements_match_lock(requirements_path: Path, lock: dict[str, Any]) -> tuple[dict[str, str], str]:
    requirements, requirements_sha = parse_requirements(requirements_path)
    if requirements_sha != lock["requirements_sha256"]:
        raise BundleError(
            "ansible/requirements.yml differs from ansible/requirements.lock.yml. "
            "Run the explicit collection refresh workflow to build/publish the locked bundle; "
            "routine CI must not contact Galaxy or rewrite the lock."
        )
    direct = {name for name, entry in lock["collections"].items() if entry.get("direct")}
    if direct != set(requirements):
        raise BundleError(
            "Dependency lock direct collection set does not match ansible/requirements.yml; run the explicit collection refresh workflow."
        )
    for name, version in requirements.items():
        if lock["collections"][name]["version"] != version:
            raise BundleError(f"{name}: requirements.yml pins {version} but lock pins {lock['collections'][name]['version']}")
    return requirements, requirements_sha


def run_checked(argv: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, error_prefix: str = "") -> str:
    try:
        completed = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    except OSError as error:
        raise BundleError(f"{error_prefix}{error}") from error
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise BundleError(f"{error_prefix or 'Command failed'}: {detail}")
    return completed.stdout


def ansible_galaxy_version(galaxy_bin: str) -> dict[str, str]:
    output = run_checked([galaxy_bin, "--version"], error_prefix=f"Unable to run ansible-galaxy ({galaxy_bin})")
    match = re.search(r"\[core ([^\]]+)\]", output)
    if match is None:
        raise BundleError(f"Unable to determine ansible-core version from ansible-galaxy --version: {output!r}")
    return {"name": "ansible-core", "version": match.group(1), "ansible_galaxy_version": " ".join(output.splitlines()[:1])}


def resolve_remote_tag(repository: str, tag: str) -> str:
    output = run_checked(
        ["git", "ls-remote", "--tags", repository],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        error_prefix=f"Unable to resolve official upstream tags from {repository}",
    )
    direct: str | None = None
    dereferenced: str | None = None
    for line in output.splitlines():
        commit, _, reference = line.partition("\t")
        if reference == f"refs/tags/{tag}":
            direct = commit
        elif reference == f"refs/tags/{tag}^{{}}":
            dereferenced = commit
    commit = dereferenced or direct
    if commit is None or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
        raise BundleError(f"Release tag {tag!r} was not found in {repository}")
    return commit


def list_remote_version_tags(repository: str, tag_pattern: str) -> list[tuple[tuple[int, int, int], str, str]]:
    output = run_checked(
        ["git", "ls-remote", "--tags", repository],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        error_prefix=f"Unable to list official upstream tags from {repository}",
    )
    prefix, _, suffix = tag_pattern.partition("{version}")
    candidates: dict[str, tuple[tuple[int, int, int], str]] = {}
    for line in output.splitlines():
        commit, _, reference = line.partition("\t")
        if not reference.startswith("refs/tags/") or reference.endswith("^{}"):
            continue
        tag = reference.removeprefix("refs/tags/")
        if not tag.startswith(prefix) or not tag.endswith(suffix):
            continue
        raw_version = tag[len(prefix) : len(tag) - len(suffix) if suffix else None]
        try:
            version_tuple = parse_semver(raw_version)
        except BundleError:
            continue
        if raw_version in candidates:
            continue
        candidates[raw_version] = (version_tuple, commit)
    return sorted(((version_tuple, version, commit) for version, (version_tuple, commit) in candidates.items()), reverse=True)


def version_satisfies(version: str, specifier: str) -> bool:
    parsed = parse_semver(version)
    clauses = [clause.strip() for clause in specifier.split(",") if clause.strip()]
    if not clauses or clauses == ["*"]:
        return True
    for clause in clauses:
        if clause == "*":
            continue
        match = re.fullmatch(r"(>=|<=|==|!=|=|>|<)?\s*([vV]?\d+[.]\d+[.]\d+)", clause)
        if match is None:
            raise BundleError(f"Unsupported dependency version specifier: {specifier!r}")
        operator = match.group(1) or "=="
        target = parse_semver(match.group(2))
        ok = {
            ">=": parsed >= target,
            "<=": parsed <= target,
            ">": parsed > target,
            "<": parsed < target,
            "==": parsed == target,
            "=": parsed == target,
            "!=": parsed != target,
        }[operator]
        if not ok:
            return False
    return True


def normalize_metadata(value: Any) -> str:
    return value.strip().rstrip("/").removesuffix(".git") if isinstance(value, str) else ""


def prepare_and_validate_source(staging: Path, name: str, version: str, source: dict[str, Any], epoch: int) -> dict[str, Any]:
    galaxy_path = staging / "galaxy.yml"
    if not galaxy_path.is_file():
        raise BundleError(f"{name}: official source archive does not contain galaxy.yml")
    original_text = galaxy_path.read_text(encoding="utf-8")
    preparation = source["release_preparation"]
    if preparation == "galaxy-yml-version-from-tag":
        updated, count = re.subn(r"(?m)^version:\s*.*$", f"version: {version}", original_text, count=1)
        if count != 1:
            raise BundleError(f"{name}: cannot inject release tag version into galaxy.yml")
        galaxy_path.write_text(updated, encoding="utf-8")
    elif "version:" not in original_text:
        raise BundleError(f"{name}: galaxy.yml has no version field")
    metadata = yaml.safe_load(galaxy_path.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise BundleError(f"{name}: galaxy.yml is not a mapping")
    if metadata.get("namespace") != name.split(".")[0] or metadata.get("name") != name.split(".")[1]:
        raise BundleError(f"{name}: galaxy.yml declares {metadata.get('namespace')}.{metadata.get('name')} instead of {name}")
    if str(metadata.get("version")) != version:
        raise BundleError(f"{name}: galaxy.yml version {metadata.get('version')!r} does not match pinned release {version!r}")
    if normalize_metadata(metadata.get("repository")) != normalize_metadata(source["repository"]):
        raise BundleError(
            f"{name}: galaxy.yml repository {metadata.get('repository')!r} does not match configured official source "
            f"{source['repository']!r}"
        )
    for path in [staging, *staging.rglob("*")]:
        with contextlib.suppress(OSError):
            os.utime(path, (epoch, epoch), follow_symlinks=False)
    return metadata


def extract_git_archive(clone: Path, commit: str, destination: Path) -> None:
    completed = subprocess.run(
        ["git", "-C", str(clone), "archive", "--format=tar", commit],
        capture_output=True,
        check=False,
    )
    if completed.returncode != 0:
        raise BundleError(f"git archive failed for {commit}: {completed.stderr.decode('utf-8', 'replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(completed.stdout), mode="r:") as archive:
        for member in archive.getmembers():
            safe_relative_path(member.name)
        archive.extractall(destination, filter="tar")


def clone_exact_tag(repository: str, tag: str, commit: str, destination: Path) -> None:
    run_checked(
        ["git", "clone", "--quiet", "--depth", "1", "--branch", tag, repository, str(destination)],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        error_prefix=f"Unable to clone {repository} tag {tag}",
    )
    actual = run_checked(
        ["git", "-C", str(destination), "rev-parse", "HEAD"], error_prefix=f"Unable to read clone HEAD for {repository}"
    ).strip()
    if actual != commit:
        raise BundleError(f"{repository} tag {tag} resolved to {actual}, expected verified commit {commit}")
    if run_checked(["git", "-C", str(destination), "status", "--porcelain"]).strip():
        raise BundleError(f"Fresh clone of {repository} tag {tag} is unexpectedly dirty")


def normalize_collection_artifact(source: Path, destination: Path, epoch: int) -> None:
    decompressed = gzip.decompress(source.read_bytes())
    with tarfile.open(fileobj=io.BytesIO(decompressed), mode="r:") as incoming:
        entries: list[tuple[tarfile.TarInfo, bytes | None]] = []
        for member in incoming.getmembers():
            data = incoming.extractfile(member).read() if member.isfile() else None
            entries.append((copy.copy(member), data))
        archive_format = incoming.format
    output_tar = io.BytesIO()
    with tarfile.open(fileobj=output_tar, mode="w", format=archive_format) as outgoing:
        for member, data in entries:
            member.mtime = epoch
            member.uid = 0
            member.gid = 0
            member.uname = ""
            member.gname = ""
            if data is not None:
                member.size = len(data)
                outgoing.addfile(member, io.BytesIO(data))
            else:
                outgoing.addfile(member)
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, compresslevel=9, mtime=0) as stream:
        stream.write(output_tar.getvalue())
    destination.write_bytes(compressed.getvalue())


def validate_symlink_target(member_name: str, linkname: str) -> str:
    if not isinstance(linkname, str) or not linkname.strip() or Path(linkname).is_absolute():
        raise BundleError(f"Unsafe absolute or empty symlink target for {member_name!r}: {linkname!r}")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(member_name), linkname))
    if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"):
        raise BundleError(f"Unsafe symlink escapes its collection root: {member_name!r} -> {linkname!r}")
    return linkname


def trusted_collection_tree(artifact_path: Path, name: str) -> dict[str, Any]:
    """Read trusted file metadata from a lock-verified collection artifact."""
    files: dict[str, dict[str, Any]] = {}
    directories: set[str] = set()
    try:
        with tarfile.open(artifact_path, mode="r:gz") as archive:
            seen: set[str] = set()
            for member in archive.getmembers():
                relative = safe_relative_path(member.name)
                if relative in seen:
                    raise BundleError(f"{name}: collection artifact contains duplicate member {relative!r}")
                seen.add(relative)
                if member.isdir():
                    directories.add(relative)
                elif member.isfile():
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise BundleError(f"{name}: unable to read artifact member {relative!r}")
                    content = stream.read()
                    files[relative] = {
                        "kind": "file",
                        "sha256": sha256_bytes(content),
                        "size": len(content),
                        "executable": bool(member.mode & 0o111),
                    }
                elif member.issym():
                    files[relative] = {"kind": "symlink", "target": validate_symlink_target(relative, member.linkname)}
                else:
                    raise BundleError(f"{name}: collection artifact contains unsupported member {relative!r}")
    except BundleError:
        raise
    except (tarfile.TarError, OSError, KeyError, UnicodeError) as error:
        raise BundleError(f"{name}: invalid collection artifact {artifact_path.name}: {error}") from error
    for required in ("MANIFEST.json", "FILES.json"):
        if required not in files or files[required]["kind"] != "file":
            raise BundleError(f"{name}: collection artifact is missing {required}")
    all_directories = set(directories)
    for relative in files:
        parent = posixpath.dirname(relative)
        while parent:
            all_directories.add(parent)
            parent = posixpath.dirname(parent)
    return {"files": files, "dirs": all_directories}


def inspect_collection_artifact(path: Path, name: str, version: str) -> dict[str, Any]:
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            names = [member.name for member in archive.getmembers()]
            for member in archive.getmembers():
                safe_relative_path(member.name)
                if FORBIDDEN_MEMBER_RE.search(member.name):
                    raise BundleError(f"{name}: artifact contains forbidden private configuration path {member.name!r}")
            if len(names) != len(set(names)):
                raise BundleError(f"{name}: artifact contains duplicate member names")
            manifest = json.load(archive.extractfile("MANIFEST.json"))
    except BundleError:
        raise
    except (tarfile.TarError, KeyError, json.JSONDecodeError, OSError, TypeError, ValueError, UnicodeError) as error:
        raise BundleError(f"{name}: invalid collection artifact {path.name}: {error}") from error
    if not isinstance(manifest, dict):
        raise BundleError(f"{name}: artifact MANIFEST.json must be a JSON object")
    info = manifest.get("collection_info")
    if not isinstance(info, dict):
        raise BundleError(f"{name}: artifact MANIFEST.json has no collection_info")
    actual_name = f"{info.get('namespace')}.{info.get('name')}"
    if actual_name != name or str(info.get("version")) != version:
        raise BundleError(f"{name}: built artifact declares {actual_name} {info.get('version')!r}, expected {name} {version}")
    dependencies = info.get("dependencies", {})
    if not isinstance(dependencies, dict):
        raise BundleError(f"{name}: artifact dependencies metadata is invalid")
    normalized_dependencies: dict[str, str] = {}
    for dependency, specifier in sorted(dependencies.items()):
        if not isinstance(dependency, str) or NAME_RE.fullmatch(dependency) is None or not isinstance(specifier, str):
            raise BundleError(f"{name}: invalid dependency metadata {dependency!r}: {specifier!r}")
        normalized_dependencies[dependency] = specifier
    return {"dependencies": normalized_dependencies}


def collect_license_files(staging: Path, name: str, metadata: dict[str, Any], license_text_dir: Path) -> tuple[list[str], dict[str, bytes]]:
    raw_license = metadata.get("license") or []
    if isinstance(raw_license, str):
        license_spdx = [raw_license]
    elif isinstance(raw_license, list):
        license_spdx = [str(item) for item in raw_license]
    else:
        raise BundleError(f"{name}: galaxy.yml license metadata is invalid")
    license_file = metadata.get("license_file")
    declared_license_path: Path | None = None
    if license_file:
        declared_license_path = staging / str(license_file)
        if not declared_license_path.exists():
            raise BundleError(f"{name}: galaxy.yml license_file {license_file!r} is missing from the source archive")
    if not license_spdx and not license_file:
        raise BundleError(f"{name}: galaxy.yml has no redistribution licence metadata")

    collected: dict[str, bytes] = {}
    candidates: list[Path] = []
    for path in sorted(staging.iterdir()):
        if path.is_file() and LICENSE_NAME_RE.match(path.name):
            candidates.append(path)
    if declared_license_path is not None and declared_license_path not in candidates:
        candidates.append(declared_license_path)
    license_dir = staging / "LICENSES"
    if license_dir.is_dir():
        candidates.extend(sorted(path for path in license_dir.rglob("*") if path.is_file() or path.is_symlink()))
    for candidate in candidates:
        if not candidate.exists():
            raise BundleError(f"{name}: licence symlink {candidate.relative_to(staging)} does not resolve")
        relative = candidate.relative_to(staging).as_posix()
        collected[relative] = candidate.read_bytes()
    if not collected:
        for spdx in sorted(license_spdx):
            safe_spdx = re.sub(r"[^A-Za-z0-9.+-]", "_", spdx)
            fallback = license_text_dir / f"{safe_spdx}.txt"
            if fallback.is_file():
                collected[fallback.name] = fallback.read_bytes()
    if not collected:
        raise BundleError(f"{name}: no redistribution licence text found and no canonical fallback for {license_spdx!r}")
    return license_spdx, collected


def build_collection_record(
    *,
    name: str,
    version: str,
    direct: bool,
    source: dict[str, Any],
    tag: str,
    commit: str,
    work_dir: Path,
    galaxy_bin: str,
    license_text_dir: Path,
) -> tuple[dict[str, Any], bytes, dict[str, bytes]]:
    clone = work_dir / "clones" / name
    staging = work_dir / "staging" / name
    build_output = work_dir / "artifacts" / name
    for directory in (clone.parent, staging.parent, build_output.parent):
        directory.mkdir(parents=True, exist_ok=True)
    clone_exact_tag(source["repository"], tag, commit, clone)
    epoch = int(
        run_checked(
            ["git", "-C", str(clone), "show", "-s", "--format=%ct", commit], error_prefix=f"Unable to read commit timestamp for {name}"
        ).strip()
    )
    staging.mkdir()
    extract_git_archive(clone, commit, staging)
    metadata = prepare_and_validate_source(staging, name, version, source, epoch)
    build_output.mkdir()
    run_checked(
        [galaxy_bin, "collection", "build", "--force", "--output-path", str(build_output), str(staging)],
        error_prefix=f"ansible-galaxy collection build failed for {name} {version}",
    )
    namespace, collection_name = name.split(".", 1)
    raw_artifact = build_output / f"{namespace}-{collection_name}-{version}.tar.gz"
    if not raw_artifact.is_file():
        candidates = list(build_output.glob("*.tar.gz"))
        if len(candidates) != 1:
            raise BundleError(f"{name}: expected one built collection artifact, found {[path.name for path in candidates]}")
        raw_artifact = candidates[0]
    artifact = work_dir / "normalized" / f"{namespace}-{collection_name}-{version}.tar.gz"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    normalize_collection_artifact(raw_artifact, artifact, epoch)
    artifact_bytes = artifact.read_bytes()
    descriptor = inspect_collection_artifact(artifact, name, version)
    license_spdx, license_files = collect_license_files(staging, name, metadata, license_text_dir)
    record = {
        "name": name,
        "version": version,
        "direct": direct,
        "origin": SOURCE_ORIGIN,
        "source_repository": source["repository"],
        "release_tag": tag,
        "release_commit": commit,
        "preparation": source["release_preparation"],
        "artifact": f"collections/{artifact.name}",
        "artifact_sha256": sha256_bytes(artifact_bytes),
        "artifact_size": len(artifact_bytes),
        "dependencies": descriptor["dependencies"],
        "license_spdx": license_spdx,
        "license_file": metadata.get("license_file"),
        "license_files": [],
    }
    return record, artifact_bytes, license_files


def build_bundle_bytes(
    *,
    requirements_sha256: str,
    build_tool: dict[str, str],
    records: dict[str, dict[str, Any]],
    artifacts: dict[str, bytes],
    license_contents: dict[str, dict[str, bytes]],
) -> tuple[bytes, dict[str, Any]]:
    files: dict[str, bytes] = {}
    license_manifest: list[dict[str, Any]] = []
    for name in sorted(records):
        record = records[name]
        artifact_path = record["artifact"]
        files[artifact_path] = artifacts[name]
        license_paths: list[str] = []
        for relative, content in sorted(license_contents[name].items()):
            bundle_path = f"licenses/{name}/{relative}"
            files[bundle_path] = content
            license_paths.append(bundle_path)
            license_manifest.append(
                {
                    "collection": name,
                    "path": bundle_path,
                    "sha256": sha256_bytes(content),
                    "size": len(content),
                }
            )
        record["license_files"] = license_paths
    manifest = {
        "format": SCHEMA_VERSION,
        "kind": BUNDLE_KIND,
        "requirements_sha256": requirements_sha256,
        "build_tool": build_tool,
        "collections": {name: records[name] for name in sorted(records)},
        "licenses": license_manifest,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    files["manifest.json"] = manifest_bytes

    tar_bytes = io.BytesIO()
    with tarfile.open(fileobj=tar_bytes, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(files):
            content = files[path]
            info = tarfile.TarInfo(path)
            info.size = len(content)
            info.mode = 0o644
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            archive.addfile(info, io.BytesIO(content))
    bundle_bytes = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=bundle_bytes, compresslevel=9, mtime=0) as stream:
        stream.write(tar_bytes.getvalue())
    payload = bundle_bytes.getvalue()
    return payload, manifest


def write_lock(
    path: Path,
    *,
    requirements_sha256: str,
    build_tool: dict[str, str],
    records: dict[str, dict[str, Any]],
    asset: str,
    digest: str,
    size: int,
) -> None:
    document = {
        "schema_version": SCHEMA_VERSION,
        "requirements_sha256": requirements_sha256,
        "build_tool": build_tool,
        "bundle": {
            "asset": asset,
            "release_tag": f"ansible-collections-{digest[:16]}",
            "sha256": digest,
            "size": size,
        },
        "collections": {name: records[name] for name in sorted(records)},
    }
    text = "# Generated by scripts/ansible_collections.py refresh. Do not edit manually.\n---\n"
    text += yaml.dump(document, Dumper=IndentedYamlDumper, sort_keys=True, width=140, default_flow_style=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def extract_bundle_safely(bundle_path: Path, destination: Path) -> None:
    try:
        with tarfile.open(bundle_path, mode="r:gz") as archive:
            seen: set[str] = set()
            for member in archive.getmembers():
                relative = safe_relative_path(member.name)
                if relative in seen:
                    raise BundleError(f"Bundle contains duplicate member {relative!r}")
                seen.add(relative)
                if member.isdir():
                    (destination / relative).mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise BundleError(f"Bundle contains unsupported non-regular member {relative!r}")
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise BundleError(f"Unable to read bundle member {relative!r}")
                target.write_bytes(source.read())
                target.chmod(0o644)
    except (tarfile.TarError, OSError) as error:
        raise BundleError(f"Unable to read collection bundle {bundle_path}: {error}") from error


def verify_bundle(
    bundle_path: Path,
    lock: dict[str, Any],
    requirements_sha256: str,
    *,
    extraction_dir: Path | None = None,
) -> tuple[dict[str, Any], Path]:
    validate_lock_document(lock)
    if requirements_sha256 != lock["requirements_sha256"]:
        raise BundleError("requirements.yml and requirements.lock.yml are out of sync; run the explicit collection refresh")
    if not bundle_path.is_file():
        raise BundleError(
            f"Collection bundle is missing: {bundle_path}. Expected release asset {lock['bundle']['asset']} "
            f"(tag {lock['bundle']['release_tag']}, sha256 {lock['bundle']['sha256']}). "
            "Publish or restore the verified bundle using the collection refresh/recovery procedure."
        )
    actual_size = bundle_path.stat().st_size
    if actual_size != lock["bundle"]["size"]:
        raise BundleError(
            f"Collection bundle size mismatch: expected {lock['bundle']['size']} bytes from lock, got {actual_size}. "
            "The retained or downloaded bundle is corrupt or incomplete."
        )
    actual_sha = sha256_file(bundle_path)
    if actual_sha != lock["bundle"]["sha256"]:
        raise BundleError(
            f"Collection bundle SHA-256 mismatch: expected {lock['bundle']['sha256']}, got {actual_sha}. "
            "Refusing to install an unverified bundle."
        )
    tmp_context = None
    if extraction_dir is None:
        tmp_context = tempfile.TemporaryDirectory(prefix="ansible-collections-verify-")
        extraction_dir = Path(tmp_context.name)
    try:
        extraction_dir.mkdir(parents=True, exist_ok=True)
        extract_bundle_safely(bundle_path, extraction_dir)
        manifest_path = extraction_dir / "manifest.json"
        if not manifest_path.is_file():
            raise BundleError("Collection bundle is missing manifest.json")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise BundleError(f"Collection bundle manifest.json is invalid: {error}") from error
        if not isinstance(manifest, dict) or manifest.get("format") != SCHEMA_VERSION or manifest.get("kind") != BUNDLE_KIND:
            raise BundleError("Collection bundle manifest has an unsupported format or kind")
        if manifest.get("requirements_sha256") != lock["requirements_sha256"]:
            raise BundleError("Collection bundle manifest requirements_sha256 does not match the dependency lock")
        if manifest.get("build_tool") != lock["build_tool"]:
            raise BundleError("Collection bundle build tool metadata does not match the dependency lock")
        if manifest.get("collections") != lock["collections"]:
            raise BundleError("Collection bundle manifest collections do not exactly match the dependency lock")
        licenses = manifest.get("licenses")
        if not isinstance(licenses, list):
            raise BundleError("Collection bundle manifest licenses metadata is invalid")
        expected_files = {"manifest.json"}
        for name, entry in lock["collections"].items():
            artifact_rel = entry["artifact"]
            if artifact_rel in expected_files or safe_relative_path(artifact_rel) != artifact_rel:
                raise BundleError(f"{name}: invalid or duplicate artifact path {artifact_rel!r}")
            expected_files.add(artifact_rel)
            artifact_path = extraction_dir / artifact_rel
            if not artifact_path.is_file():
                raise BundleError(f"{name}: bundle is missing collection artifact {artifact_rel}")
            if artifact_path.stat().st_size != entry["artifact_size"]:
                raise BundleError(f"{name}: collection artifact size does not match the dependency lock")
            if sha256_file(artifact_path) != entry["artifact_sha256"]:
                raise BundleError(f"{name}: collection artifact SHA-256 does not match the dependency lock")
            descriptor = inspect_collection_artifact(artifact_path, name, entry["version"])
            if descriptor["dependencies"] != entry["dependencies"]:
                raise BundleError(f"{name}: artifact dependencies do not match the dependency lock")
            trusted_collection_tree(artifact_path, name)
        expected_license_paths = set()
        for license_entry in licenses:
            if not isinstance(license_entry, dict) or not isinstance(license_entry.get("path"), str):
                raise BundleError("Collection bundle manifest contains an invalid license record")
            relative = safe_relative_path(license_entry["path"])
            if relative in expected_files:
                raise BundleError(f"Duplicate bundle path {relative!r}")
            expected_files.add(relative)
            expected_license_paths.add(relative)
            license_path = extraction_dir / relative
            if not license_path.is_file():
                raise BundleError(f"Collection bundle is missing license notice {relative}")
            if sha256_file(license_path) != license_entry.get("sha256") or license_path.stat().st_size != license_entry.get("size"):
                raise BundleError(f"Collection bundle license notice {relative} failed integrity verification")
        for name, entry in lock["collections"].items():
            for license_path in entry["license_files"]:
                if license_path not in expected_license_paths:
                    raise BundleError(f"{name}: declared license file {license_path} is absent from manifest licenses")
        actual_files = {path.relative_to(extraction_dir).as_posix() for path in extraction_dir.rglob("*") if path.is_file()}
        unexpected = sorted(actual_files - expected_files)
        missing = sorted(expected_files - actual_files)
        if unexpected or missing:
            raise BundleError(f"Collection bundle file set mismatch: unexpected={unexpected}, missing={missing}")
        for record in lock["collections"].values():
            for dependency, specifier in record["dependencies"].items():
                if dependency not in lock["collections"]:
                    raise BundleError(f"{record['name']}: missing transitive dependency {dependency}")
                if not version_satisfies(lock["collections"][dependency]["version"], specifier):
                    raise BundleError(
                        f"{record['name']}: locked dependency {dependency} {lock['collections'][dependency]['version']} "
                        f"does not satisfy {specifier!r}"
                    )
        return manifest, extraction_dir
    except Exception:
        if tmp_context is not None:
            tmp_context.cleanup()
        raise
    finally:
        if tmp_context is not None and sys.exc_info()[0] is None:
            # The caller only needs the verified manifest when no extraction dir was requested.
            tmp_context.cleanup()


def extract_verified_bundle_trees(extracted: Path, lock: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {name: trusted_collection_tree(extracted / entry["artifact"], name) for name, entry in sorted(lock["collections"].items())}


def verify_installed_collections(
    destination: Path,
    lock: dict[str, Any],
    trusted_trees: dict[str, dict[str, Any]],
) -> None:
    validate_lock_document(lock)
    expected_names = set(lock["collections"])
    if set(trusted_trees) != expected_names:
        raise BundleError("Trusted artifact metadata does not match the dependency lock collection set")
    root = destination / "ansible_collections"
    if root.is_symlink() or not root.is_dir():
        raise BundleError(f"Installed collection directory is missing or unsafe: {root}")
    expected_namespaces = {name.split(".", 1)[0] for name in expected_names}
    allowed_info_dirs = {f"{name}-{entry['version']}.info" for name, entry in lock["collections"].items()}
    found: dict[str, Path] = {}
    try:
        for namespace_dir in sorted(root.iterdir()):
            if namespace_dir.is_symlink():
                raise BundleError(f"Unexpected symlink in installed collection directory: {namespace_dir.name}")
            if not namespace_dir.is_dir():
                raise BundleError(f"Unexpected entry in installed collection directory: {namespace_dir.name}")
            if namespace_dir.name in allowed_info_dirs:
                continue
            if namespace_dir.name not in expected_namespaces:
                raise BundleError(f"Unexpected namespace directory in installed collections: {namespace_dir.name}")
            for collection_dir in sorted(namespace_dir.iterdir()):
                if collection_dir.is_symlink() or not collection_dir.is_dir():
                    raise BundleError(f"Unexpected collection entry: {collection_dir}")
                found[f"{namespace_dir.name}.{collection_dir.name}"] = collection_dir
    except OSError as error:
        raise BundleError(f"Unable to inspect installed collection directory {root}: {error}") from error
    if set(found) != expected_names:
        missing = sorted(expected_names - set(found))
        unexpected = sorted(set(found) - expected_names)
        raise BundleError(f"Installed collection set mismatch: missing={missing}, unexpected={unexpected}")
    for name in sorted(expected_names):
        root_dir = found[name]
        tree = trusted_trees[name]
        expected_files = tree["files"]
        expected_dirs = tree["dirs"]
        expected_regular = {path: metadata for path, metadata in expected_files.items() if metadata["kind"] == "file"}
        expected_links = {path: metadata["target"] for path, metadata in expected_files.items() if metadata["kind"] == "symlink"}
        actual_files: dict[str, dict[str, Any]] = {}
        actual_links: dict[str, str] = {}
        actual_dirs: set[str] = set()
        try:
            for dirpath, dirnames, filenames in os.walk(root_dir, topdown=True, followlinks=False):
                current = Path(dirpath)
                kept_dirs: list[str] = []
                for dirname in sorted(dirnames):
                    path = current / dirname
                    relative = path.relative_to(root_dir).as_posix()
                    if path.is_symlink():
                        target = os.readlink(path)
                        validate_symlink_target(relative, target)
                        actual_links[relative] = target
                    else:
                        actual_dirs.add(relative)
                        kept_dirs.append(dirname)
                dirnames[:] = kept_dirs
                for filename in sorted(filenames):
                    path = current / filename
                    relative = path.relative_to(root_dir).as_posix()
                    if path.is_symlink():
                        target = os.readlink(path)
                        validate_symlink_target(relative, target)
                        actual_links[relative] = target
                    elif path.is_file():
                        stat = path.stat()
                        actual_files[relative] = {
                            "sha256": sha256_file(path),
                            "size": stat.st_size,
                            "executable": bool(stat.st_mode & 0o111),
                        }
                    else:
                        raise BundleError(f"{name}: unsupported installed entry: {relative}")
        except BundleError:
            raise
        except (OSError, UnicodeError, ValueError) as error:
            raise BundleError(f"{name}: unable to inspect installed collection: {error}") from error
        actual_paths = set(actual_files) | set(actual_links)
        missing_files = sorted(set(expected_files) - actual_paths)
        if missing_files:
            raise BundleError(f"{name}: installed collection is incomplete; missing={missing_files}")
        unexpected_paths = sorted(actual_paths - set(expected_files))
        unexpected_executables = sorted(path for path in unexpected_paths if path in actual_files and actual_files[path]["executable"])
        if unexpected_executables:
            raise BundleError(f"{name}: unexpected executable file(s) installed: {unexpected_executables}")
        if unexpected_paths:
            raise BundleError(f"{name}: unexpected installed file(s): {unexpected_paths}")
        unexpected_dirs = sorted(actual_dirs - expected_dirs)
        if unexpected_dirs:
            raise BundleError(f"{name}: unexpected installed directory(ies): {unexpected_dirs}")
        missing_dirs = sorted(expected_dirs - actual_dirs)
        if missing_dirs:
            raise BundleError(f"{name}: installed collection is incomplete; missing directory(ies)={missing_dirs}")
        for relative, expected in expected_regular.items():
            if relative in actual_links:
                raise BundleError(f"{name}: installed file is replaced by a symlink: {relative}")
            actual = actual_files[relative]
            if actual["sha256"] != expected["sha256"] or actual["size"] != expected["size"]:
                label = "manifest" if relative in {"MANIFEST.json", "FILES.json"} else "file"
                raise BundleError(f"{name}: installed {label} failed integrity check: {relative}")
            if actual["executable"] != expected["executable"]:
                raise BundleError(f"{name}: installed file has unexpected executable permissions: {relative}")
        for relative, expected_target in expected_links.items():
            if relative in actual_files:
                raise BundleError(f"{name}: installed symlink is replaced by a regular file: {relative}")
            if actual_links[relative] != expected_target:
                raise BundleError(f"{name}: installed symlink target mismatch: {relative}")
    for record in lock["collections"].values():
        for dependency, specifier in record["dependencies"].items():
            if dependency not in lock["collections"]:
                raise BundleError(f"{record['name']}: missing transitive dependency {dependency}")
            if not version_satisfies(lock["collections"][dependency]["version"], specifier):
                raise BundleError(f"{record['name']}: installed dependency {dependency} does not satisfy {specifier!r}")


def replace_collection_tree(destination: Path, staged_collections: Path, backup: Path, verify) -> None:
    target = destination / "ansible_collections"
    if backup.exists() or backup.is_symlink():
        raise BundleError(f"Previous collection rollback tree exists at {backup}; inspect or restore it before retrying installation")
    moved_old = False
    moved_new = False
    try:
        if target.exists() or target.is_symlink():
            os.replace(target, backup)
            moved_old = True
        os.replace(staged_collections, target)
        moved_new = True
        verify()
    except Exception as error:
        rollback_error: OSError | None = None
        if moved_new and (target.exists() or target.is_symlink()):
            try:
                if target.is_symlink() or target.is_file():
                    target.unlink()
                else:
                    shutil.rmtree(target)
            except OSError as cleanup_error:
                rollback_error = cleanup_error
        if moved_old:
            try:
                os.replace(backup, target)
            except OSError as restore_error:
                rollback_error = rollback_error or restore_error
        if rollback_error is None and isinstance(error, BundleError):
            state = "previous collection tree restored" if moved_old else "no previous collection tree existed"
            raise BundleError(f"{error}; {state}") from error
        state = (
            f"previous collection tree restored from {backup}"
            if moved_old and rollback_error is None
            else f"previous collection tree retained at {backup}"
            if moved_old
            else "no previous collection tree existed"
        )
        detail = rollback_error or error
        raise BundleError(f"Collection tree replacement failed ({detail}); {state}") from error
    else:
        if moved_old:
            try:
                if backup.is_symlink() or backup.is_file():
                    backup.unlink()
                else:
                    shutil.rmtree(backup)
            except OSError as error:
                raise BundleError(f"Installed collections verified but rollback backup remains at {backup}: {error}") from error


def install_verified_bundle(
    *,
    bundle_path: Path,
    lock: dict[str, Any],
    requirements_sha256: str,
    destination: Path,
    galaxy_bin: str,
    force_reinstall: bool = False,
) -> bool:
    with tempfile.TemporaryDirectory(prefix="ansible-collections-bundle-") as verify_temp:
        _manifest, extracted = verify_bundle(bundle_path, lock, requirements_sha256, extraction_dir=Path(verify_temp))
        trusted_trees = extract_verified_bundle_trees(extracted, lock)
        if not force_reinstall:
            try:
                verify_installed_collections(destination, lock, trusted_trees)
            except BundleError:
                pass
            else:
                return False
        if destination.exists() and (destination.is_symlink() or not destination.is_dir()):
            raise BundleError(f"Collection destination must be a real directory: {destination}")
        destination.mkdir(parents=True, exist_ok=True)
        backup = destination.parent / f".{destination.name}.ansible-collections-rollback"
        if backup.exists() or backup.is_symlink():
            raise BundleError(f"Previous collection rollback tree exists at {backup}; inspect or restore it before retrying installation")
        stage_parent = Path(tempfile.mkdtemp(prefix=".ansible-collections-install-", dir=destination.parent))
        try:
            stage_root = stage_parent / "stage"
            stage_root.mkdir()
            config_path = stage_root / "ansible.cfg"
            config_path.write_text("[defaults]\n", encoding="utf-8")
            environment = {
                **os.environ,
                "ANSIBLE_CONFIG": str(config_path),
                "ANSIBLE_HOME": str(stage_root / "home"),
                "ANSIBLE_LOCAL_TEMP": str(stage_root / "local"),
                "ANSIBLE_REMOTE_TEMP": str(stage_root / "remote"),
                "ANSIBLE_COLLECTIONS_PATH": str(stage_root),
            }
            artifact_paths = [str(extracted / entry["artifact"]) for _, entry in sorted(lock["collections"].items())]
            run_checked(
                [galaxy_bin, "collection", "install", *artifact_paths, "-p", str(stage_root), "--offline", "--force"],
                env=environment,
                error_prefix="Offline ansible-galaxy collection install failed",
            )
            verify_installed_collections(stage_root, lock, trusted_trees)
            replace_collection_tree(
                destination,
                stage_root / "ansible_collections",
                backup,
                lambda: verify_installed_collections(destination, lock, trusted_trees),
            )
        finally:
            shutil.rmtree(stage_parent, ignore_errors=True)
        return True


def command_bundle_metadata(args: argparse.Namespace) -> int:
    lock_path = Path(args.lock)
    requirements_path = Path(args.requirements) if args.requirements else lock_path.with_name("requirements.yml")
    lock = load_yaml_file(lock_path)
    validate_lock_document(lock)
    check_requirements_match_lock(requirements_path, lock)
    values = {
        "asset": lock["bundle"]["asset"],
        "release_tag": lock["bundle"]["release_tag"],
        "bundle_sha256": lock["bundle"]["sha256"],
        "bundle_size": str(lock["bundle"]["size"]),
        "lock_sha256": sha256_file(lock_path),
        "requirements_sha256": lock["requirements_sha256"],
    }
    for key, value in values.items():
        print(f"{key}={value}")
    if args.github_output:
        with Path(args.github_output).open("a", encoding="utf-8") as stream:
            for key, value in values.items():
                stream.write(f"{key}={value}\n")
    return 0


def command_refresh(args: argparse.Namespace) -> int:
    requirements_path = Path(args.requirements)
    sources_path = Path(args.sources)
    lock_path = Path(args.lock)
    output_dir = Path(args.output_dir)
    license_text_dir = Path(args.license_text_dir) if args.license_text_dir else DEFAULT_LICENSE_TEXT_DIR
    galaxy_bin = args.ansible_galaxy
    direct_requirements, requirements_sha = parse_requirements(requirements_path)
    sources = load_sources(sources_path)
    build_tool = ansible_galaxy_version(galaxy_bin)

    versions: dict[str, str] = dict(direct_requirements)
    pending: list[str] = sorted(direct_requirements)
    built: set[str] = set()
    records: dict[str, dict[str, Any]] = {}
    artifacts: dict[str, bytes] = {}
    license_contents: dict[str, dict[str, bytes]] = {}

    def resolve_missing_transitive(dependency: str, specifier: str) -> str:
        if dependency not in sources:
            raise BundleError(
                f"Transitive dependency {dependency} ({specifier}) has no official source mapping. "
                "Add it to ansible/collection-sources.yml and pin or refresh it explicitly."
            )
        source = sources[dependency]
        for _version_tuple, version, _commit in list_remote_version_tags(source["repository"], source["tag"]):
            if version_satisfies(version, specifier):
                return version
        raise BundleError(f"No official release tag of {dependency} in {source['repository']} satisfies {specifier!r}")

    with tempfile.TemporaryDirectory(prefix="ansible-collections-refresh-") as temp:
        work_dir = Path(temp)
        while pending:
            name = pending.pop(0)
            if name in built:
                continue
            version = versions[name]
            source = sources.get(name)
            if source is None:
                raise BundleError(f"{name}: no official source mapping in {sources_path}")
            tag = source["tag"].format(version=version)
            commit = resolve_remote_tag(source["repository"], tag)
            record, artifact_bytes, license_files = build_collection_record(
                name=name,
                version=version,
                direct=name in direct_requirements,
                source=source,
                tag=tag,
                commit=commit,
                work_dir=work_dir,
                galaxy_bin=galaxy_bin,
                license_text_dir=license_text_dir,
            )
            records[name] = record
            built.add(name)
            artifacts[name] = artifact_bytes
            license_contents[name] = license_files
            for dependency, specifier in sorted(record["dependencies"].items()):
                if dependency in versions:
                    if dependency not in built and dependency not in pending:
                        pending.append(dependency)
                    continue
                versions[dependency] = resolve_missing_transitive(dependency, specifier)
                pending.append(dependency)

    for name, record in sorted(records.items()):
        for dependency, specifier in sorted(record["dependencies"].items()):
            if dependency not in records:
                raise BundleError(f"{name}: unresolved dependency {dependency}")
            if not version_satisfies(records[dependency]["version"], specifier):
                raise BundleError(f"{name}: dependency {dependency} {records[dependency]['version']} does not satisfy {specifier!r}")

    bundle_bytes, manifest = build_bundle_bytes(
        requirements_sha256=requirements_sha,
        build_tool=build_tool,
        records=records,
        artifacts=artifacts,
        license_contents=license_contents,
    )
    digest = sha256_bytes(bundle_bytes)
    asset = f"homelab-ansible-collections-{digest[:16]}.tar.gz"
    release_tag = f"ansible-collections-{digest[:16]}"
    output_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = output_dir / asset
    bundle_path.write_bytes(bundle_bytes)
    write_lock(
        lock_path,
        requirements_sha256=requirements_sha,
        build_tool=build_tool,
        records=manifest["collections"],
        asset=asset,
        digest=digest,
        size=len(bundle_bytes),
    )
    print(f"bundle={bundle_path}")
    print(f"asset={asset}")
    print(f"release_tag={release_tag}")
    print(f"sha256={digest}")
    print(f"collections={len(records)}")
    return 0


def command_verify_bundle(args: argparse.Namespace) -> int:
    lock_path = Path(args.lock)
    requirements_path = Path(args.requirements) if args.requirements else lock_path.with_name("requirements.yml")
    lock = load_yaml_file(lock_path)
    validate_lock_document(lock)
    _, requirements_sha = check_requirements_match_lock(requirements_path, lock)
    bundle_path = Path(args.bundle)
    manifest, _ = verify_bundle(bundle_path, lock, requirements_sha)
    print(f"verified bundle {bundle_path} ({len(manifest['collections'])} collections, sha256 {lock['bundle']['sha256']})")
    return 0


def resolve_bundle_path(args: argparse.Namespace, lock: dict[str, Any]) -> Path:
    if args.bundle and args.bundle_dir:
        raise BundleError("Use either --bundle or --bundle-dir, not both")
    if args.bundle:
        return Path(args.bundle)
    if args.bundle_dir:
        return Path(args.bundle_dir) / lock["bundle"]["asset"]
    raise BundleError("A verified --bundle or --bundle-dir is required")


def command_install(args: argparse.Namespace) -> int:
    lock_path = Path(args.lock)
    requirements_path = Path(args.requirements) if args.requirements else lock_path.with_name("requirements.yml")
    lock = load_yaml_file(lock_path)
    validate_lock_document(lock)
    _, requirements_sha = check_requirements_match_lock(requirements_path, lock)
    bundle_path = resolve_bundle_path(args, lock)
    galaxy_bin = args.ansible_galaxy
    if not shutil.which(galaxy_bin) and not Path(galaxy_bin).is_file():
        raise BundleError(f"ansible-galaxy executable not found: {galaxy_bin}")
    changed = install_verified_bundle(
        bundle_path=bundle_path,
        lock=lock,
        requirements_sha256=requirements_sha,
        destination=Path(args.destination),
        galaxy_bin=galaxy_bin,
        force_reinstall=args.force_reinstall,
    )
    print(f"collection-install: {'changed' if changed else 'unchanged'}")
    return 0


def command_verify_installed(args: argparse.Namespace) -> int:
    lock_path = Path(args.lock)
    requirements_path = Path(args.requirements) if args.requirements else lock_path.with_name("requirements.yml")
    lock = load_yaml_file(lock_path)
    validate_lock_document(lock)
    _, requirements_sha = check_requirements_match_lock(requirements_path, lock)
    bundle_path = resolve_bundle_path(args, lock)
    with tempfile.TemporaryDirectory(prefix="ansible-collections-verify-installed-") as verify_temp:
        _manifest, extracted = verify_bundle(
            bundle_path,
            lock,
            requirements_sha,
            extraction_dir=Path(verify_temp),
        )
        trusted_trees = extract_verified_bundle_trees(extracted, lock)
        verify_installed_collections(Path(args.destination), lock, trusted_trees)
    print(f"verified installed collections in {Path(args.destination) / 'ansible_collections'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)

    refresh = sub.add_parser("refresh", help="Resolve, build, bundle and write the dependency lock (contacts GitHub upstream only)")
    refresh.add_argument("--requirements", required=True)
    refresh.add_argument("--sources", required=True)
    refresh.add_argument("--lock", required=True)
    refresh.add_argument("--output-dir", required=True)
    refresh.add_argument("--ansible-galaxy", default="ansible-galaxy")
    refresh.add_argument("--license-text-dir")
    refresh.set_defaults(func=command_refresh)

    metadata = sub.add_parser("bundle-metadata", help="Emit verified bundle identifiers for CI cache/download steps")
    metadata.add_argument("--requirements")
    metadata.add_argument("--lock", required=True)
    metadata.add_argument("--github-output")
    metadata.set_defaults(func=command_bundle_metadata)

    verify_bundle_parser = sub.add_parser("verify-bundle", help="Verify a retained/downloaded bundle against the lock")
    verify_bundle_parser.add_argument("--requirements")
    verify_bundle_parser.add_argument("--lock", required=True)
    verify_bundle_parser.add_argument("--bundle", required=True)
    verify_bundle_parser.set_defaults(func=command_verify_bundle)

    install = sub.add_parser("install", help="Verify a bundle and install its complete collection set offline")
    install.add_argument("--requirements")
    install.add_argument("--lock", required=True)
    install.add_argument("--bundle")
    install.add_argument("--bundle-dir")
    install.add_argument("--destination", required=True)
    install.add_argument("--ansible-galaxy", default="ansible-galaxy")
    install.add_argument("--force-reinstall", action="store_true")
    install.set_defaults(func=command_install)

    verify_installed = sub.add_parser("verify-installed", help="Verify an installed collection directory against the locked bundle")
    verify_installed.add_argument("--requirements")
    verify_installed.add_argument("--lock", required=True)
    verify_installed.add_argument("--bundle")
    verify_installed.add_argument("--bundle-dir")
    verify_installed.add_argument("--destination", required=True)
    verify_installed.set_defaults(func=command_verify_installed)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except BundleError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
