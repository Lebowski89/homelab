"""Offline Ansible collection lock, bundle, CI and refresh contracts."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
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


LINE_ENDINGS = {
    "ansible.posix": (
        "2.2.2",
        "https://github.com/ansible-collections/ansible.posix",
        "2.2.2",
        "e98d9a0756458be1ac710988498000973889075c",
        "none",
    ),
    "community.docker": (
        "5.4.2",
        "https://github.com/ansible-collections/community.docker",
        "5.4.2",
        "ade613b433b4511d918141ad926b88b5c623a207",
        "none",
    ),
    "community.general": (
        "14.1.0",
        "https://github.com/ansible-collections/community.general",
        "14.1.0",
        "cc761228a823927e5e9e85a6d8b0683aa0269ddd",
        "none",
    ),
    "community.library_inventory_filtering_v1": (
        "1.1.5",
        "https://github.com/ansible-collections/community.library_inventory_filtering",
        "1.1.5",
        "5f70dd8678885157cb186e8b64382a30cab3e12f",
        "none",
    ),
    "community.postgresql": (
        "5.1.5",
        "https://github.com/ansible-collections/community.postgresql",
        "5.1.5",
        "b71ac53bb95a8d04686c103b02be80b358e6fd9b",
        "none",
    ),
    "community.proxmox": (
        "2.1.0",
        "https://github.com/ansible-collections/community.proxmox",
        "2.1.0",
        "db51fb20d0188635f8a411e28acbdf87d08d0def",
        "none",
    ),
    "containers.podman": (
        "1.21.2",
        "https://github.com/containers/ansible-podman-collections",
        "1.21.2",
        "ce4ffb26664ff016927abe6e1afa2f7aa1957d2d",
        "none",
    ),
    "infisical.vault": (
        "1.2.3",
        "https://github.com/Infisical/ansible-collection",
        "1.2.3",
        "4345fc4346fdb522d39b92337044f6274b6450f6",
        "galaxy-yml-version-from-tag",
    ),
    "netbox.netbox": (
        "3.24.0",
        "https://github.com/netbox-community/ansible_modules",
        "v3.24.0",
        "8b58fa01f5871c64708c6ceb11a0b22f8f08b85f",
        "none",
    ),
}


def test_repository_lock_matches_requirements_sources_and_source_provenance():
    requirements = yaml.safe_load((ROOT / "ansible/requirements.yml").read_text(encoding="utf-8"))
    sources = yaml.safe_load((ROOT / "ansible/collection-sources.yml").read_text(encoding="utf-8"))["collections"]
    lock = yaml.safe_load((ROOT / "ansible/requirements.lock.yml").read_text(encoding="utf-8"))
    pinned = {entry["name"]: entry["version"] for entry in requirements["collections"]}
    assert set(pinned) == set(LINE_ENDINGS) == set(lock["collections"])
    assert lock["requirements_sha256"] == hashlib.sha256((ROOT / "ansible/requirements.yml").read_bytes()).hexdigest()
    assert lock["schema_version"] == 1
    assert lock["build_tool"]["name"] == "ansible-core"
    assert lock["bundle"]["asset"] == f"homelab-ansible-collections-{lock['bundle']['sha256'][:16]}.tar.gz"
    assert lock["bundle"]["release_tag"] == f"ansible-collections-{lock['bundle']['sha256'][:16]}"
    for name, (version, repository, tag, commit, preparation) in LINE_ENDINGS.items():
        entry = lock["collections"][name]
        source = sources[name]
        assert pinned[name] == version
        assert entry["version"] == version
        assert entry["direct"] is True
        assert entry["origin"] == "upstream-source-build"
        assert entry["source_repository"] == source["repository"] == repository
        assert entry["release_tag"] == source["tag"].format(version=version) == tag
        assert entry["release_commit"] == commit
        assert entry["preparation"] == source["release_preparation"] == preparation
        assert entry["artifact"] == f"collections/{name.replace('.', '-')}-{version}.tar.gz"
        assert len(entry["artifact_sha256"]) == 64
        assert entry["artifact_size"] > 0
        assert entry["license_files"]
        expected_dependencies = (
            {"community.library_inventory_filtering_v1": ">=1.0.0"} if name in {"community.docker", "community.general"} else {}
        )
        assert entry["dependencies"] == expected_dependencies
    assert lock["collections"]["community.library_inventory_filtering_v1"]["direct"] is True
    assert lock["collections"]["infisical.vault"]["license_file"] == ""


def test_version_range_parser_handles_repository_specifiers():
    assert COLLECTIONS.version_satisfies("1.1.5", ">=1.0.0")
    assert COLLECTIONS.version_satisfies("1.1.5", ">=1.0.0,<2.0.0")
    assert not COLLECTIONS.version_satisfies("2.0.0", ">=1.0.0,<2.0.0")
    assert not COLLECTIONS.version_satisfies("1.0.0", "!=1.0.0")
    assert COLLECTIONS.version_satisfies("1.2.3", "*")
    with pytest.raises(COLLECTIONS.BundleError, match="Unsupported dependency version specifier"):
        COLLECTIONS.version_satisfies("1.2.3", "^1.0.0")


def test_ci_workflows_use_verified_offline_bundles_without_galaxy_or_untrusted_publishing():
    lint = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text(encoding="utf-8"))
    assert "ansible-galaxy" not in (ROOT / ".github/workflows/lint.yml").read_text(encoding="utf-8")
    for job in ("quality", "tests"):
        steps = lint["jobs"][job]["steps"]
        action = [step for step in steps if step.get("uses") == "./.github/actions/install-ansible-collections"]
        assert len(action) == 1
        assert action[0]["if"] == "${{ !fromJSON(steps.classify.outputs.renovate_docker_tag_only) }}"
        assert action[0]["with"]["save-cache"] == "${{ github.event_name != 'pull_request' }}"
    lint_text = (ROOT / ".github/workflows/lint.yml").read_text(encoding="utf-8")
    assert "ansible-lint --offline --format=pep8 ansible" in lint_text
    assert "ansible-lint --offline --format=pep8 molecule" in lint_text
    assert "continue-on-error" not in lint_text
    assert lint["jobs"]["lint"]["if"] == "always()" and set(lint["jobs"]["lint"]["needs"]) == {"quality", "tests"}

    action = yaml.safe_load((ROOT / ".github/actions/install-ansible-collections/action.yml").read_text(encoding="utf-8"))
    uses = [step.get("uses") for step in action["runs"]["steps"]]
    assert "actions/cache/restore@v6.0.0" in uses
    assert "actions/cache/save@v6.0.0" in uses
    action_text = (ROOT / ".github/actions/install-ansible-collections/action.yml").read_text(encoding="utf-8")
    assert (
        "ansible-collections-${{ runner.os }}-${{ steps.metadata.outputs.lock_sha256 }}-${{ steps.metadata.outputs.bundle_sha256 }}"
        in action_text
    )
    assert "releases/download/${BUNDLE_RELEASE_TAG}/${BUNDLE_ASSET}" in action_text
    assert "bundle-metadata" in action_text and "verify-installed" in action_text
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
    assert "trusted/scripts/ansible_collections.py" in refresh_text or (
        "$GITHUB_WORKSPACE/candidate/ansible/requirements.yml" in refresh_text
        and "python scripts/ansible_collections.py refresh" in refresh_text
    )
    assert "candidate/scripts" not in refresh_text
    assert "gh release create" in refresh_text and "sha256sum --check --strict" in refresh_text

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
    installed = run_script(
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
        env=offline_env,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "collection-install: changed" in installed.stdout
    manifest = json.loads((destination / "ansible_collections/fixture/alpha/MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["collection_info"]["version"] == "1.0.0"
    verified = run_script(
        "verify-installed",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
        "--destination",
        str(destination),
    )
    assert verified.returncode == 0, verified.stdout + verified.stderr
    unchanged = run_script(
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
        env=offline_env,
    )
    assert unchanged.returncode == 0 and "collection-install: unchanged" in unchanged.stdout
    installed_readme = destination / "ansible_collections/fixture/alpha/README.md"
    installed_readme.write_text("tampered\n", encoding="utf-8")
    rejected = run_script(
        "verify-installed",
        "--requirements",
        str(fixture["requirements"]),
        "--lock",
        str(fixture["lock"]),
        "--destination",
        str(destination),
    )
    assert rejected.returncode != 0 and "failed integrity check" in rejected.stderr
    repaired = run_script(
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
        env=offline_env,
    )
    assert repaired.returncode == 0 and "collection-install: changed" in repaired.stdout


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
