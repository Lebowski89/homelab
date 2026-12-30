"""Offline Ansible collection lock, bundle, CI and refresh contracts."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ansible_collections.py"
GALAXY = str(Path(sys.executable).with_name("ansible-galaxy"))


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


FIXTURE = load_module(ROOT / "tests/fixtures/ansible/collection_bundle_fixture.py", "collection_bundle_fixture")
COLLECTIONS = load_module(SCRIPT, "ansible_collections_script")


def run_script(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def install_fixture(fixture, destination: Path, *, env=None):
    return run_script(
        "install",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
        "--bundle-dir",
        str(fixture["bundle_dir"]),
        "--destination",
        str(destination),
        "--ansible-galaxy",
        GALAXY,
        env=env,
    )


def verify_installed_fixture(fixture, destination: Path):
    return run_script(
        "verify-installed",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
        "--bundle-dir",
        str(fixture["bundle_dir"]),
        "--destination",
        str(destination),
    )


def test_repository_lock_matches_requirements_sources_and_source_provenance():
    requirements = yaml.safe_load((ROOT / "ansible/requirements.yml").read_text(encoding="utf-8"))
    sources = yaml.safe_load((ROOT / "ansible/collection-sources.yml").read_text(encoding="utf-8"))["collections"]
    lock = yaml.safe_load((ROOT / "ansible/requirements.lock.yml").read_text(encoding="utf-8"))
    pinned = {entry["name"]: entry["version"] for entry in requirements["collections"]}
    assert lock["requirements_sha256"] == hashlib.sha256((ROOT / "ansible/requirements.yml").read_bytes()).hexdigest()
    assert lock["schema_version"] == 1
    assert lock["build_tool"]["name"] == "ansible-core" and lock["build_tool"]["version"]
    assert lock["bundle"]["asset"] == f"homelab-ansible-collections-{lock['bundle']['sha256'][:16]}.tar.gz"
    assert lock["bundle"]["release_tag"] == f"ansible-collections-{lock['bundle']['sha256'][:16]}"
    collections = lock["collections"]
    assert set(collections) >= set(pinned)
    assert {name for name, entry in collections.items() if entry["direct"]} == set(pinned)
    for name, version in pinned.items():
        entry = collections[name]
        assert entry["version"] == version
        assert entry["direct"] is True
    for name, entry in collections.items():
        assert name in sources, f"{name} is missing from collection-sources.yml"
        source = sources[name]
        COLLECTIONS.parse_semver(entry["version"])
        assert entry["origin"] == "upstream-source-build"
        assert entry["source_repository"] == source["repository"]
        assert entry["source_repository"].startswith("https://github.com/")
        assert entry["release_tag"] == source["tag"].format(version=entry["version"])
        assert re.fullmatch(r"[0-9a-f]{40}", entry["release_commit"])
        assert entry["preparation"] == source["release_preparation"]
        assert entry["artifact"] == f"collections/{name.replace('.', '-')}-{entry['version']}.tar.gz"
        assert re.fullmatch(r"[0-9a-f]{64}", entry["artifact_sha256"])
        assert isinstance(entry["artifact_size"], int) and entry["artifact_size"] > 0
        assert entry["license_files"]
        assert entry["license_spdx"] or entry["license_file"]
        assert isinstance(entry["dependencies"], dict)
        for dependency, specifier in entry["dependencies"].items():
            assert dependency in collections
            assert COLLECTIONS.version_satisfies(collections[dependency]["version"], specifier)


def test_version_range_parser_handles_repository_specifiers():
    assert COLLECTIONS.version_satisfies("4.5.6", ">=4.0.0")
    assert COLLECTIONS.version_satisfies("4.5.6", ">=4.0.0,<5.0.0")
    assert not COLLECTIONS.version_satisfies("5.0.0", ">=4.0.0,<5.0.0")
    assert not COLLECTIONS.version_satisfies("4.0.0", "!=4.0.0")
    assert COLLECTIONS.version_satisfies("4.5.6", "*")
    with pytest.raises(COLLECTIONS.BundleError, match="Unsupported dependency version specifier"):
        COLLECTIONS.version_satisfies("4.5.6", "^4.0.0")


def test_ci_workflows_use_verified_offline_bundles_without_galaxy_or_untrusted_publishing():
    lint = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text(encoding="utf-8"))
    assert "ansible-galaxy" not in (ROOT / ".github/workflows/lint.yml").read_text(encoding="utf-8")
    assert lint["jobs"]["quality"]["needs"] == ["plan"]
    assert lint["jobs"]["tests"]["needs"] == ["plan"]
    for job, expected_if in (
        ("quality", "needs.plan.outputs.quality_needs_ansible == 'true'"),
        ("tests", "matrix.needs_ansible"),
    ):
        steps = lint["jobs"][job]["steps"]
        action = [step for step in steps if step.get("uses") == "./.github/actions/install-ansible-collections"]
        assert len(action) == 1
        assert action[0]["if"] == expected_if
        assert action[0]["with"]["save-cache"] == "${{ github.event_name == 'push' && github.ref == 'refs/heads/main' }}"
    lint_text = (ROOT / ".github/workflows/lint.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in lint_text
    assert "ansible-lint --offline --format=pep8 ansible" in lint_text
    assert "ansible-lint --offline --format=pep8 molecule" in lint_text
    assert "continue-on-error" not in lint_text
    assert lint["jobs"]["lint"]["if"] == "always()" and set(lint["jobs"]["lint"]["needs"]) == {"plan", "quality", "tests"}

    action = yaml.safe_load((ROOT / ".github/actions/install-ansible-collections/action.yml").read_text(encoding="utf-8"))
    uses = [step.get("uses") for step in action["runs"]["steps"]]
    assert "actions/cache/restore@v6.0.0" in uses
    assert "actions/cache/save@v6.0.0" in uses
    action_text = (ROOT / ".github/actions/install-ansible-collections/action.yml").read_text(encoding="utf-8")
    assert (
        "ansible-collection-bundle-${{ runner.os }}-${{ steps.metadata.outputs.lock_sha256 }}-${{ steps.metadata.outputs.bundle_sha256 }}"
        in action_text
    )
    assert "path: .ansible/collection-bundles" in action_text
    assert "releases/download/${BUNDLE_RELEASE_TAG}/${BUNDLE_ASSET}" in action_text
    assert "bundle-metadata" in action_text and '--bundle ".ansible/collection-bundles/$BUNDLE_ASSET"' in action_text
    assert "verify-installed" not in action_text
    assert "ansible-galaxy" not in action_text and "secrets." not in action_text

    refresh = yaml.load(
        (ROOT / ".github/workflows/ansible-collections-refresh.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert set(refresh["on"]) == {"workflow_dispatch"}
    assert refresh["permissions"] == {"contents": "write"}
    assert refresh["jobs"]["refresh"]["if"].replace("\n", " ").find("github.ref == 'refs/heads/main'") >= 0
    refresh_text = (ROOT / ".github/workflows/ansible-collections-refresh.yml").read_text(encoding="utf-8")
    assert "pull_request" not in refresh_text
    assert "secrets." not in refresh_text
    assert "immutable" not in refresh_text.lower()
    assert "trusted/scripts/ansible_collections.py" in refresh_text or (
        "$GITHUB_WORKSPACE/candidate/ansible/requirements.yml" in refresh_text
        and "python scripts/ansible_collections.py refresh" in refresh_text
    )
    assert "candidate/scripts" not in refresh_text
    assert "gh release create" in refresh_text and "sha256sum --check --strict" in refresh_text
    assert "gh pr list" in refresh_text and "Open a pull request from branch" in refresh_text
    assert "--json isDraft" in refresh_text and "--draft=false" in refresh_text
    assert "Matching release ${RELEASE_TAG} is still a draft and could not be safely published" in refresh_text
    assert "Refusing to push a generated lock directly to main" in refresh_text
    assert "gh auth git-credential" in refresh_text
    assert "x-access-token" not in refresh_text
    assert "GH_TOKEN}@" not in refresh_text
    assert 'git remote set-url origin "https://github.com/${GITHUB_REPOSITORY}.git"' in refresh_text
    assert refresh_text.index("git add ansible/requirements.lock.yml") < refresh_text.index("git diff --cached --quiet")
    assert "git diff --quiet -- ansible/requirements.lock.yml" not in refresh_text

    documentation = (ROOT / "docs/ansible/collection-bundles.md").read_text(encoding="utf-8")
    assert "immutable" not in documentation.lower()
    assert "Exact locked-bundle recovery" in documentation
    assert "new dependency refresh" in documentation.lower()
    assert "gh workflow run lint.yml --ref" in documentation
    assert "waiting for maintainer approval" in documentation
    assert "Approve and run workflows" in documentation
    requirements_doc = (ROOT / "docs/ansible/requirements.md").read_text(encoding="utf-8")
    assert "python -m pip install -r ansible/requirements.txt" in requirements_doc
    assert "offline collection bundles" in requirements_doc
    assert "immutable" not in (ROOT / ".github/workflows/README.md").read_text(encoding="utf-8").lower()

    vm_tests_text = (ROOT / ".github/workflows/vm-tests.yml").read_text(encoding="utf-8")
    assert "./.github/actions/install-ansible-collections" in vm_tests_text
    assert "ansible-galaxy" not in vm_tests_text
    assert "continue-on-error" not in vm_tests_text

    forgejo_text = (ROOT / "scripts/testing/forgejo.py").read_text(encoding="utf-8")
    assert "ansible_collections.py" in forgejo_text and "--bundle-dir" in forgejo_text
    assert '"collection",\n                "install"' not in forgejo_text
    workstation = (ROOT / "ansible/roles/workstation/tasks/tools/ansible_collections.yml").read_text(encoding="utf-8")
    assert "scripts/ansible_collections.py" in workstation and "--bundle-dir" in workstation
    assert "collection\n      - install" not in workstation


@pytest.mark.integration
def test_refresh_resolves_transitive_dependency_and_is_reproducible(tmp_path):
    fixture = FIXTURE.build_fixture_bundle(
        tmp_path,
        pins={"fixture.beta": "2.0.0"},
        repos={
            "fixture.alpha": {
                "versions": ["1.0.0", "1.1.0", "2.0.0"],
                "dependencies": {"1.0.0": {}, "1.1.0": {}, "2.0.0": {}},
            },
            "fixture.beta": {
                "versions": ["2.0.0"],
                "dependencies": {"2.0.0": {"fixture.alpha": ">=1.0.0,<2.0.0"}},
            },
        },
    )
    lock = fixture["lock_document"]
    assert set(lock["collections"]) == {"fixture.alpha", "fixture.beta"}
    assert lock["collections"]["fixture.beta"]["direct"] is True
    assert lock["collections"]["fixture.alpha"]["direct"] is False
    assert lock["collections"]["fixture.alpha"]["version"] == "1.1.0"
    assert lock["collections"]["fixture.beta"]["dependencies"] == {"fixture.alpha": ">=1.0.0,<2.0.0"}
    assert lock["build_tool"]["name"] == "ansible-core" and lock["build_tool"]["version"]
    assert fixture["bundle"].stat().st_size == lock["bundle"]["size"]
    assert hashlib.sha256(fixture["bundle"].read_bytes()).hexdigest() == lock["bundle"]["sha256"]

    with tarfile.open(fixture["bundle"], mode="r:gz") as archive:
        names = set(archive.getnames())
    assert "manifest.json" in names
    assert "collections/fixture-beta-2.0.0.tar.gz" in names
    assert "collections/fixture-alpha-1.1.0.tar.gz" in names
    assert "licenses/fixture.alpha/COPYING" in names
    assert "licenses/fixture.beta/COPYING" in names

    first_lock = fixture["lock"].read_bytes()
    first_bundle = fixture["bundle"].read_bytes()
    second_workspace = tmp_path / "second"
    second_workspace.mkdir()
    shutil.copyfile(fixture["requirements"], second_workspace / "requirements.yml")
    shutil.copyfile(fixture["sources"], second_workspace / "collection-sources.yml")
    second = run_script(
        "refresh",
        "--requirements",
        str(second_workspace / "requirements.yml"),
        "--sources",
        str(second_workspace / "collection-sources.yml"),
        "--lock",
        str(second_workspace / "requirements.lock.yml"),
        "--output-dir",
        str(second_workspace / "bundle"),
        "--ansible-galaxy",
        GALAXY,
    )
    assert second.returncode == 0, second.stdout + second.stderr
    second_lock = yaml.safe_load((second_workspace / "requirements.lock.yml").read_text(encoding="utf-8"))
    second_bundle = second_workspace / "bundle" / second_lock["bundle"]["asset"]
    assert first_lock == (second_workspace / "requirements.lock.yml").read_bytes()
    assert first_bundle == second_bundle.read_bytes()

    metadata = run_script(
        "bundle-metadata",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
    )
    assert metadata.returncode == 0, metadata.stdout + metadata.stderr
    values = dict(line.split("=", 1) for line in metadata.stdout.splitlines())
    assert values["asset"] == lock["bundle"]["asset"]
    assert values["release_tag"] == lock["bundle"]["release_tag"]
    assert values["bundle_sha256"] == lock["bundle"]["sha256"]
    assert values["lock_sha256"] == hashlib.sha256(fixture["lock"].read_bytes()).hexdigest()

    changed_requirements = fixture["requirements"].read_text(encoding="utf-8") + "\n# metadata edit only\n"
    fixture["requirements"].write_text(changed_requirements, encoding="utf-8")
    mismatch = run_script(
        "bundle-metadata",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
    )
    assert mismatch.returncode != 0
    assert "explicit collection refresh" in mismatch.stderr


@pytest.mark.integration
def test_install_verifies_and_installs_exact_collection_set_offline(tmp_path):
    fixture = FIXTURE.build_fixture_bundle(
        tmp_path,
        pins={"fixture.alpha": "1.0.0"},
        repos={"fixture.alpha": {"versions": ["1.0.0"]}},
    )
    destination = tmp_path / "installed-collections"
    offline_env = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "ALL_PROXY": "http://127.0.0.1:9",
        "NO_PROXY": "",
    }
    installed = install_fixture(fixture, destination, env=offline_env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "collection-install: changed" in installed.stdout
    manifest = json.loads((destination / "ansible_collections/fixture/alpha/MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["collection_info"]["version"] == "1.0.0"
    verified = verify_installed_fixture(fixture, destination)
    assert verified.returncode == 0, verified.stdout + verified.stderr
    unchanged = install_fixture(fixture, destination, env=offline_env)
    assert unchanged.returncode == 0 and "collection-install: unchanged" in unchanged.stdout


@pytest.mark.integration
def test_installed_content_verification_rejects_tampering_and_repairs(tmp_path):
    fixture = FIXTURE.build_fixture_bundle(
        tmp_path,
        pins={"fixture.alpha": "1.0.0"},
        repos={"fixture.alpha": {"versions": ["1.0.0"]}},
    )
    destination = tmp_path / "installed-collections"
    collection_root = destination / "ansible_collections/fixture/alpha"
    offline_env = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "ALL_PROXY": "http://127.0.0.1:9",
        "NO_PROXY": "",
    }
    installed = install_fixture(fixture, destination, env=offline_env)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    plugin_path = collection_root / "plugins/modules/probe.py"
    original_plugin = plugin_path.read_bytes()
    files_path = collection_root / "FILES.json"
    manifest_path = collection_root / "MANIFEST.json"

    # Changed plugin content plus a manipulated FILES.json that tries to hide it.
    plugin_path.write_text("malicious = True\n", encoding="utf-8")
    files_path.write_text('{"files": []}\n', encoding="utf-8")
    tampered_files = verify_installed_fixture(fixture, destination)
    assert tampered_files.returncode != 0
    assert "ERROR:" in tampered_files.stderr and "Traceback" not in tampered_files.stderr
    assert "integrity check" in tampered_files.stderr or "manifest" in tampered_files.stderr
    repaired = install_fixture(fixture, destination, env=offline_env)
    assert repaired.returncode == 0 and "collection-install: changed" in repaired.stdout
    assert plugin_path.read_bytes() == original_plugin
    assert json.loads(files_path.read_text(encoding="utf-8"))["files"]

    # Malformed JSON / invalid metadata shapes must be controlled errors and repairable.
    manifest_path.write_text("{", encoding="utf-8")
    files_path.write_text("[]\n", encoding="utf-8")
    malformed = verify_installed_fixture(fixture, destination)
    assert malformed.returncode != 0
    assert "ERROR:" in malformed.stderr and "Traceback" not in malformed.stderr
    assert "integrity check" in malformed.stderr or "manifest" in malformed.stderr
    repaired = install_fixture(fixture, destination, env=offline_env)
    assert repaired.returncode == 0 and "collection-install: changed" in repaired.stdout
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["collection_info"]["version"] == "1.0.0"

    # Unexpected executable file and an unsafe escaping symlink are rejected and repaired.
    unexpected = collection_root / "plugins/modules/unexpected.py"
    unexpected.write_text("print('unexpected')\n", encoding="utf-8")
    unexpected.chmod(0o755)
    unexpected_check = verify_installed_fixture(fixture, destination)
    assert unexpected_check.returncode != 0
    assert "unexpected executable file(s)" in unexpected_check.stderr
    repaired = install_fixture(fixture, destination, env=offline_env)
    assert repaired.returncode == 0 and not unexpected.exists()

    unsafe_link = collection_root / "plugins/modules/unsafe-link"
    unsafe_link.symlink_to("../../../../../etc/passwd")
    symlink_check = verify_installed_fixture(fixture, destination)
    assert symlink_check.returncode != 0
    assert "symlink" in symlink_check.stderr.lower()
    repaired = install_fixture(fixture, destination, env=offline_env)
    assert repaired.returncode == 0 and not unsafe_link.is_symlink()
    final_verified = verify_installed_fixture(fixture, destination)
    assert final_verified.returncode == 0, final_verified.stdout + final_verified.stderr


def _tree_snapshot(root: Path):
    snapshot = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            snapshot[relative] = ("symlink", os.readlink(path))
        elif path.is_file():
            snapshot[relative] = ("file", path.stat().st_mode & 0o777, path.read_bytes())
        elif path.is_dir():
            snapshot[relative] = ("dir",)
    return snapshot


@pytest.mark.integration
@pytest.mark.parametrize("restore_succeeds", [True, False])
def test_interrupted_collection_replacement_keeps_rollback_tree(tmp_path, monkeypatch, restore_succeeds):
    fixture = FIXTURE.build_fixture_bundle(
        tmp_path,
        pins={"fixture.alpha": "1.0.0"},
        repos={"fixture.alpha": {"versions": ["1.0.0"]}},
    )
    destination = tmp_path / "installed-collections"
    installed = install_fixture(fixture, destination)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    before = _tree_snapshot(destination / "ansible_collections")
    backup = destination.parent / f".{destination.name}.ansible-collections-rollback"
    real_replace = COLLECTIONS.os.replace
    calls = {"count": 0}

    def interrupted_replace(source, target):
        calls["count"] += 1
        if calls["count"] == 2 or (not restore_succeeds and calls["count"] == 3):
            raise OSError("simulated interruption")
        return real_replace(source, target)

    monkeypatch.setattr(COLLECTIONS.os, "replace", interrupted_replace)
    with pytest.raises(COLLECTIONS.BundleError) as error:
        COLLECTIONS.install_verified_bundle(
            bundle_path=fixture["bundle"],
            lock=fixture["lock_document"],
            requirements_sha256=COLLECTIONS.sha256_file(fixture["requirements"]),
            destination=destination,
            galaxy_bin=GALAXY,
            force_reinstall=True,
        )
    if restore_succeeds:
        assert "previous collection tree restored" in str(error.value)
        assert destination.joinpath("ansible_collections/fixture/alpha").exists()
        assert _tree_snapshot(destination / "ansible_collections") == before
        assert not backup.exists()
    else:
        assert "retained at" in str(error.value)
        assert str(backup) in str(error.value)
        assert (backup / "fixture/alpha/MANIFEST.json").is_file()
        assert _tree_snapshot(backup) == before
        assert not (destination / "ansible_collections").exists()


@pytest.mark.integration
def test_missing_and_corrupt_bundle_fail_closed_with_actionable_diagnostic(tmp_path):
    fixture = FIXTURE.build_fixture_bundle(
        tmp_path,
        pins={"fixture.alpha": "1.0.0"},
        repos={"fixture.alpha": {"versions": ["1.0.0"]}},
    )
    destination = tmp_path / "destination"
    empty_bundle_dir = tmp_path / "empty-bundles"
    empty_bundle_dir.mkdir()
    missing = run_script(
        "install",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
        "--bundle-dir",
        str(empty_bundle_dir),
        "--destination",
        str(destination),
        "--ansible-galaxy",
        GALAXY,
    )
    assert missing.returncode != 0
    assert fixture["lock_document"]["bundle"]["asset"] in missing.stderr
    assert "refresh/recovery procedure" in missing.stderr or "refresh" in missing.stderr
    assert not (destination / "ansible_collections").exists()

    corrupt_dir = tmp_path / "corrupt-bundles"
    corrupt_dir.mkdir()
    corrupt_bundle = corrupt_dir / fixture["lock_document"]["bundle"]["asset"]
    data = bytearray(fixture["bundle"].read_bytes())
    data[len(data) // 2] ^= 0xFF
    corrupt_bundle.write_bytes(bytes(data))
    corrupt = run_script(
        "install",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
        "--bundle-dir",
        str(corrupt_dir),
        "--destination",
        str(destination),
        "--ansible-galaxy",
        GALAXY,
    )
    assert corrupt.returncode != 0
    assert "SHA-256 mismatch" in corrupt.stderr or "size mismatch" in corrupt.stderr
    assert "Refusing to install" in corrupt.stderr
    assert not (destination / "ansible_collections").exists()


@pytest.mark.integration
def test_source_metadata_mismatch_and_unresolvable_transitive_dependency_are_rejected(tmp_path):
    alpha_repo = FIXTURE.create_collection_repo(
        tmp_path / "upstream" / "fixture.alpha",
        "fixture",
        "alpha",
        ["1.0.0"],
    )
    beta_repo = FIXTURE.create_collection_repo(
        tmp_path / "upstream" / "fixture.beta",
        "fixture",
        "beta",
        ["2.0.0"],
        dependencies={"2.0.0": {"fixture.alpha": ">=2.0.0"}},
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    requirements = workspace / "requirements.yml"
    requirements.write_text(
        yaml.safe_dump({"collections": [{"name": "fixture.beta", "version": "2.0.0"}]}, sort_keys=False),
        encoding="utf-8",
    )
    sources = workspace / "collection-sources.yml"
    documents = {
        "version": 1,
        "collections": {
            "fixture.alpha": {"repository": alpha_repo, "tag": "{version}", "release_preparation": "none"},
            "fixture.beta": {"repository": beta_repo, "tag": "{version}", "release_preparation": "none"},
        },
    }
    sources.write_text(yaml.safe_dump(documents), encoding="utf-8")
    arguments = [
        "refresh",
        "--requirements",
        str(requirements),
        "--sources",
        str(sources),
        "--lock",
        str(workspace / "locked.yml"),
        "--output-dir",
        str(workspace / "built"),
        "--ansible-galaxy",
        GALAXY,
    ]
    resolution = run_script(*arguments)
    assert resolution.returncode != 0
    assert "satisfies '>=2.0.0'" in resolution.stderr

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.test",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run(["git", "-C", str(tmp_path / "upstream" / "fixture.alpha"), "tag", "2.0.0"], env=git_env, check=True)
    documents["collections"]["fixture.alpha"]["release_preparation"] = "none"
    sources.write_text(yaml.safe_dump(documents), encoding="utf-8")
    version_mismatch = run_script(*arguments)
    assert version_mismatch.returncode != 0
    assert "does not match pinned release" in version_mismatch.stderr

    documents["collections"]["fixture.alpha"]["release_preparation"] = "galaxy-yml-version-from-tag"
    sources.write_text(yaml.safe_dump(documents), encoding="utf-8")
    injected = run_script(*arguments)
    assert injected.returncode == 0, injected.stdout + injected.stderr
    locked = yaml.safe_load((workspace / "locked.yml").read_text(encoding="utf-8"))
    assert locked["collections"]["fixture.alpha"]["version"] == "2.0.0"
    assert locked["collections"]["fixture.alpha"]["preparation"] == "galaxy-yml-version-from-tag"
