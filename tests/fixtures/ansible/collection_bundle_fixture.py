"""Synthetic upstream collection repositories and offline bundles for unit tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/ansible_collections.py"


def _run(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def create_collection_repo(
    path: Path,
    namespace: str,
    name: str,
    versions: list[str],
    *,
    dependencies: dict[str, dict[str, str]] | None = None,
    action_plugin: bool = False,
    repository: str | None = None,
) -> str:
    path.mkdir(parents=True)
    repository = repository or path.resolve().as_uri()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.test",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    completed = _run(["git", "init", "--quiet", "--initial-branch=main", str(path)], cwd=path.parent, env=env)
    if completed.returncode != 0:
        raise AssertionError(completed.stderr)
    (path / "README.md").write_text(f"# {namespace}.{name}\n", encoding="utf-8")
    (path / "COPYING").write_text("Synthetic fixture license notice.\n", encoding="utf-8")
    modules = path / "plugins/modules"
    modules.mkdir(parents=True)
    (modules / "probe.py").write_text(
        '"""Synthetic fixture module content."""\ndef main():\n    return {\'changed\': False}\n',
        encoding="utf-8",
    )
    if action_plugin:
        actions = path / "plugins/action"
        actions.mkdir(parents=True)
        (actions / "probe.py").write_text(
            "from ansible.plugins.action import ActionBase\n"
            "class ActionModule(ActionBase):\n"
            "    def run(self, tmp=None, task_vars=None):\n"
            "        return {'changed': False, 'resolved': True}\n",
            encoding="utf-8",
        )
    for index, version in enumerate(versions):
        metadata = {
            "namespace": namespace,
            "name": name,
            "version": version,
            "readme": "README.md",
            "authors": ["Nonproduction fixture"],
            "description": "Synthetic offline collection fixture.",
            "license_file": "COPYING",
            "dependencies": (dependencies or {}).get(version, {}),
            "repository": repository,
        }
        (path / "galaxy.yml").write_text(yaml.safe_dump(metadata, sort_keys=False), encoding="utf-8")
        stages = ["git", "add", "--all"]
        add = _run(stages, cwd=path, env=env)
        if add.returncode != 0:
            raise AssertionError(add.stderr)
        message = f"Release {version}" if index else f"Initial {version}"
        commit = _run(
            ["git", "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", message],
            cwd=path,
            env=env,
        )
        if commit.returncode != 0:
            raise AssertionError(commit.stderr)
        tag = _run(["git", "tag", version], cwd=path, env=env)
        if tag.returncode != 0:
            raise AssertionError(tag.stderr)
    return repository


def build_fixture_bundle(
    tmp_path: Path,
    *,
    pins: dict[str, str],
    repos: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    workspace = tmp_path / "fixture-bundle"
    workspace.mkdir()
    source_entries: dict[str, dict[str, Any]] = {}
    for collection, config in repos.items():
        namespace, name = collection.split(".")
        repository = create_collection_repo(
            tmp_path / "upstream" / collection,
            namespace,
            name,
            config["versions"],
            dependencies=config.get("dependencies"),
            action_plugin=config.get("action_plugin", False),
        )
        source_entries[collection] = {
            "repository": repository,
            "tag": config.get("tag", "{version}"),
            "release_preparation": "none",
        }
    requirements = workspace / "requirements.yml"
    requirements.write_text(
        yaml.safe_dump(
            {"collections": [{"name": name, "version": version} for name, version in pins.items()]},
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    sources = workspace / "collection-sources.yml"
    sources.write_text(yaml.safe_dump({"version": 1, "collections": source_entries}), encoding="utf-8")
    lock = workspace / "requirements.lock.yml"
    output = workspace / "bundle"
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "refresh",
            "--requirements",
            str(requirements),
            "--sources",
            str(sources),
            "--lock",
            str(lock),
            "--output-dir",
            str(output),
            "--ansible-galaxy",
            str(Path(sys.executable).with_name("ansible-galaxy")),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stdout + completed.stderr)
    lock_document = yaml.safe_load(lock.read_text(encoding="utf-8"))
    bundle_path = output / lock_document["bundle"]["asset"]
    return {
        "workspace": workspace,
        "requirements": requirements,
        "sources": sources,
        "lock": lock,
        "lock_document": lock_document,
        "bundle_dir": output,
        "bundle": bundle_path,
    }
