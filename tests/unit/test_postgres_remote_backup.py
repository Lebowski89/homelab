from __future__ import annotations

import base64
import copy
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from ansible.plugins.test.core import version_compare
from jinja2 import Environment, StrictUndefined

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE_PATH = REPO_ROOT / "ansible/roles/postgres"
DEFAULTS_PATH = ROLE_PATH / "defaults/main.yml"
MAIN_TASKS_PATH = ROLE_PATH / "tasks/main.yml"
REMOTE_SETUP_TASKS_PATH = ROLE_PATH / "tasks/sub_tasks/backup_remote_setup.yml"
REMOTE_ACTION_TASKS_PATH = ROLE_PATH / "tasks/sub_tasks/backup_remote_action.yml"
REMOTE_SECRET_MANIFEST_TASKS_PATH = ROLE_PATH / "tasks/sub_tasks/backup_remote_secret_manifest_validate.yml"
REMOTE_CONFIGURATION_HELPER_PATH = ROLE_PATH / "files/apply_remote_configuration.py"
REMOTE_CONFIGURATION_PLAN_TEMPLATE_PATH = ROLE_PATH / "templates/postgres-logical-backup-remote-configuration-plan.json.j2"
LOCAL_RUNNER_TEMPLATE_PATH = ROLE_PATH / "templates/postgres-logical-backup.sh.j2"
REMOTE_RUNNER_TEMPLATE_PATH = ROLE_PATH / "templates/postgres-logical-backup-remote.sh.j2"
REMOTE_ENV_TEMPLATE_PATH = ROLE_PATH / "templates/postgres-logical-backup-remote.env.j2"
GROUP_VARS_PATH = REPO_ROOT / "ansible/group_vars/tags_postgres.yml"
PLAYBOOK_PATH = REPO_ROOT / "ansible/playbook.yml"
SKYNET_TEMPLATE_PATH = REPO_ROOT / "ansible/roles/workstation/templates/skynet.j2"
SYSTEMD_SERVICE_TEMPLATE = REPO_ROOT / "ansible/roles/systemd_jobs/templates/systemd-job.service.j2"
SYSTEMD_TIMER_TEMPLATE = REPO_ROOT / "ansible/roles/systemd_jobs/templates/systemd-job.timer.j2"
ANSIBLE_PLAYBOOK = shutil.which(
    "ansible-playbook",
    path=os.pathsep.join((str(Path(sys.executable).parent), os.environ.get("PATH", ""))),
)
try:
    pwd.getpwnam("postgres")
except KeyError:
    POSTGRES_USER_AVAILABLE = False
else:
    POSTGRES_USER_AVAILABLE = True

REPOSITORY_ID_A = "a" * 64
REPOSITORY_ID_B = "b" * 64


def flatten_tasks(tasks: list[dict]) -> list[dict]:
    flattened: list[dict] = []
    for task in tasks:
        flattened.append(task)
        for branch in ("block", "rescue", "always"):
            if branch in task:
                flattened.extend(flatten_tasks(task[branch]))
    return flattened


def task_named(tasks: list[dict], name: str) -> dict:
    return next(task for task in flatten_tasks(tasks) if task.get("name") == name)


def render_jinja(path: Path, **variables) -> str:
    environment = Environment(
        trim_blocks=True,
        lstrip_blocks=True,
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )
    environment.filters["quote"] = lambda value: shlex.quote(str(value))
    return environment.from_string(path.read_text()).render(**variables)


def render_value(value: str, **variables):
    environment = Environment(undefined=StrictUndefined)
    return yaml.safe_load(environment.from_string(value).render(**variables))


def restic_version_is_supported(output: str) -> bool:
    match = re.match(r"^restic ([0-9]+\.[0-9]+\.[0-9]+)(?:[-+~][^ ]+)?(?: |$)", output)
    return match is not None and version_compare(match.group(1), "0.17.1", ">=")


def render_remote_runner(
    tmp_path: Path,
    *,
    options: list[str] | None = None,
    retry_lock: str = "10m",
) -> Path:
    backup_root = tmp_path / "backups"
    state_dir = tmp_path / "state"
    config_dir = tmp_path / "config"
    metrics_file = tmp_path / "textfile" / "postgres_logical_backup_remote.prom"
    for directory in (backup_root, state_dir / "uploaded", config_dir, metrics_file.parent):
        directory.mkdir(parents=True, exist_ok=True)

    repository_file = config_dir / "repository"
    password_file = config_dir / "password"
    environment_file = config_dir / "backend.env"
    repository_file.write_text("local:test-repository\n")
    password_file.write_text("CHECK_MODE_TEST_PASSWORD\n")
    environment_file.write_text("")
    metrics_file.write_text("")

    fake_restic = tmp_path / "fake-restic"
    fake_restic.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf 'CALL' >> "$FAKE_RESTIC_LOG"
printf '\t%s' "$@" >> "$FAKE_RESTIC_LOG"
printf '\n' >> "$FAKE_RESTIC_LOG"

[[ -n "${RESTIC_REPOSITORY_FILE:-}" ]]
[[ -n "${RESTIC_PASSWORD_FILE:-}" ]]

command=''
previous_argument=''
for argument in "$@"; do
  if [[ "$previous_argument" == cat && "$argument" == config ]]; then
    command='cat-config'
    break
  fi
  case "$argument" in
    init|backup|forget) command="$argument"; break ;;
  esac
  previous_argument="$argument"
done

case "$command:${FAKE_RESTIC_MODE:-available}" in
  cat-config:missing|cat-config:missing-init-fail) exit 10 ;;
  cat-config:wrong-password) exit 12 ;;
  cat-config:backend-fail) exit 20 ;;
  cat-config:invalid-json) printf '{invalid json\n' ;;
  cat-config:missing-id) printf '{"version":2}\n' ;;
  cat-config:empty-id) printf '{"version":2,"id":""}\n' ;;
  cat-config:unsafe-id) printf '{"version":2,"id":"../../unsafe"}\n' ;;
  cat-config:*) printf '{"version":2,"id":"%s","chunker_polynomial":"3da3358b4dc173"}\n' "${FAKE_RESTIC_REPOSITORY_ID:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}" ;;
  init:missing-init-fail|init:init-fail) exit 21 ;;
  backup:backup-fail) exit 22 ;;
  backup:sleep) sleep 1 ;;
  forget:maintenance-fail) exit 23 ;;
  forget:sleep) sleep 2 ;;
esac
"""
    )
    fake_restic.chmod(0o755)

    script = render_jinja(
        REMOTE_RUNNER_TEMPLATE_PATH,
        postgres_backup_root=str(backup_root),
        postgres_backup_remote_state_dir=str(state_dir),
        postgres_backup_remote_metrics_file=str(metrics_file),
        postgres_backup_remote_restic_path=str(fake_restic),
        postgres_backup_remote_repository_file=str(repository_file),
        postgres_backup_remote_password_file=str(password_file),
        postgres_backup_remote_environment_file=str(environment_file),
        postgres_backup_remote_snapshot_host="pg-cluster",
        postgres_patroni_scope="pg-cluster",
        inventory_hostname="pg95",
        postgres_backup_remote_keep_daily=14,
        postgres_backup_remote_keep_weekly=8,
        postgres_backup_remote_keep_monthly=12,
        postgres_backup_remote_retry_lock=retry_lock,
        postgres_backup_remote_options=options or [],
    )
    script_path = tmp_path / "postgres-logical-backup-remote"
    script_path.write_text(script)
    script_path.chmod(0o755)
    return script_path


def make_completed_backup(
    tmp_path: Path,
    backup_id: str,
    *,
    success: bool = True,
    valid_checksum: bool = True,
) -> Path:
    backup = tmp_path / "backups" / backup_id
    backup.mkdir()
    payload = backup / "payload.txt"
    payload.write_text(f"payload for {backup_id}\n")
    digest = hashlib.sha256(payload.read_bytes()).hexdigest()
    (backup / "SHA256SUMS").write_text(f"{digest}  payload.txt\n")
    if not valid_checksum:
        payload.write_text("corrupted after checksum\n")
    if success:
        (backup / "SUCCESS").touch()
    return backup


def run_remote(
    script: Path,
    action: str,
    *,
    restic_mode: str = "available",
    repository_id: str = REPOSITORY_ID_A,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.update(
        {
            "FAKE_RESTIC_LOG": str(script.parent / "restic.log"),
            "FAKE_RESTIC_MODE": restic_mode,
            "FAKE_RESTIC_REPOSITORY_ID": repository_id,
        }
    )
    return subprocess.run(
        [str(script), action],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


def restic_log(tmp_path: Path) -> str:
    path = tmp_path / "restic.log"
    return path.read_text() if path.exists() else ""


def run_setup_check(
    tmp_path: Path,
    *,
    remote_manage: bool = False,
    remote_enabled: bool = False,
    repository: str = "",
    backend_environment: dict[str, str] | None = None,
    backend_secrets: list[dict[str, str]] | None = None,
    secret_files: list[dict] | None = None,
    config_dir: Path | None = None,
    extra_vars: dict | None = None,
) -> subprocess.CompletedProcess[str]:
    inventory = tmp_path / "inventory.yml"
    playbook = tmp_path / "remote-backup.yml"
    play_vars = {
        "services_controller_host": "localhost",
        "ansible_facts": {
            "distribution": "Ubuntu",
            "distribution_version": "26.04",
            "distribution_major_version": "26",
            "architecture": "x86_64",
            "pkg_mgr": "apt",
            "system": "Linux",
            "service_mgr": "systemd",
            "selinux": {"status": "disabled"},
        },
        "postgres_patroni_bin_dir": str(tmp_path / "absent-postgres-bin"),
        "postgres_backup_remote_manage": remote_manage,
        "postgres_backup_remote_enabled": remote_enabled,
        "postgres_backup_remote_repository": repository,
    }
    if config_dir is not None:
        play_vars.update(
            {
                "postgres_backup_remote_config_dir": str(config_dir),
                "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                "postgres_backup_remote_password_file": str(config_dir / "password"),
                "postgres_backup_remote_environment_file": str(config_dir / "backend.env"),
                "postgres_backup_remote_managed_secret_files_manifest": str(config_dir / ".managed-secret-files"),
            }
        )
    if extra_vars:
        play_vars.update(extra_vars)
    if repository:
        play_vars.update(
            {
                "postgres_backup_remote_backend_environment": (
                    {"SAFE_REGION": "example-region-1"} if backend_environment is None else backend_environment
                ),
                "postgres_backup_remote_backend_secrets": (
                    [{"env": "BACKEND_TOKEN", "path": "/Restic/Postgres", "name": "BACKEND_TOKEN"}]
                    if backend_secrets is None
                    else backend_secrets
                ),
                "postgres_backup_remote_secret_files": (
                    [
                        {
                            "path": str((config_dir or Path("/etc/restic/postgres-logical-backup")) / "backend-key"),
                            "infisical": {"path": "/Restic/Postgres", "name": "BACKEND_KEY"},
                            "mode": "0600",
                        }
                    ]
                    if secret_files is None
                    else secret_files
                ),
                "postgres_backup_remote_options": ["--option", "sftp.command=ssh -i /protected/key"],
            }
        )
    inventory.write_text(
        yaml.safe_dump(
            {
                "all": {
                    "children": {"tags_postgres": {"hosts": {"localhost": {}}}},
                    "hosts": {"localhost": {"ansible_connection": "local"}},
                }
            },
            sort_keys=False,
        )
    )
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "name": "Validate disabled PostgreSQL remote backup setup",
                    "hosts": "tags_postgres",
                    "gather_facts": False,
                    "vars": play_vars,
                    "roles": ["postgres"],
                }
            ],
            sort_keys=False,
        )
    )
    environment = os.environ.copy()
    environment.update(
        {
            "ANSIBLE_CONFIG": str(REPO_ROOT / "ansible/ansible.cfg"),
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
            "ANSIBLE_REMOTE_TEMP": str(tmp_path / "ansible-remote"),
        }
    )
    return subprocess.run(
        [
            ANSIBLE_PLAYBOOK,
            "-i",
            str(inventory),
            str(playbook),
            "--check",
            "--tags",
            "postgres_backup_remote_setup",
        ],
        cwd=REPO_ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def test_remote_capability_defaults_are_provider_neutral_and_disabled():
    defaults = yaml.safe_load(DEFAULTS_PATH.read_text())
    group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text())

    assert defaults["postgres_backup_remote_manage"] is False
    assert defaults["postgres_backup_remote_enabled"] is False
    assert defaults["postgres_backup_remote_repository"] == ""
    assert defaults["postgres_backup_remote_backend_environment"] == {}
    assert defaults["postgres_backup_remote_backend_secrets"] == []
    assert defaults["postgres_backup_remote_secret_files"] == []
    assert defaults["postgres_backup_remote_retry_lock"] == "10m"
    assert defaults["postgres_backup_remote_managed_secret_files_manifest"].endswith("/.managed-secret-files")
    assert defaults["postgres_backup_remote_keep_daily"] == 14
    assert defaults["postgres_backup_remote_keep_weekly"] == 8
    assert defaults["postgres_backup_remote_keep_monthly"] == 12
    assert group_vars["postgres_backup_remote_manage"] is True
    assert group_vars["postgres_backup_remote_enabled"] is True
    assert group_vars["postgres_backup_remote_repository"]
    assert all("infisical" in credential for credential in group_vars["postgres_backup_remote_secret_files"])


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_disabled_remote_management_does_not_require_a_provider(tmp_path: Path):
    result = run_setup_check(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Remote logical backup | Validate configuration" in result.stdout
    assert "Remote logical backup | Install Restic package" in result.stdout
    assert "skipping: [localhost]" in result.stdout


def test_enabled_scheduling_requires_management_and_repository():
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    validation = task_named(tasks, "Remote logical backup | Validate configuration")
    conditions = " ".join(validation["ansible.builtin.assert"]["that"])

    assert "not postgres_backup_remote_enabled or postgres_backup_remote_manage" in conditions
    assert "postgres_backup_remote_repository | trim | length > 0" in conditions


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_enabled_scheduling_without_repository_is_rejected_before_mutation(tmp_path: Path):
    result = run_setup_check(tmp_path, remote_manage=True, remote_enabled=True)

    assert result.returncode != 0
    assert "PostgreSQL remote logical backup configuration is invalid" in result.stdout
    assert "Remote logical backup | Install Restic package" not in result.stdout


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.skipif(not POSTGRES_USER_AVAILABLE, reason="postgres OS user is unavailable")
def test_configured_check_mode_uses_placeholders_without_live_restic_actions(tmp_path: Path):
    result = run_setup_check(tmp_path, remote_manage=True, repository="local:check-mode-repository")
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "Remote logical backup | Build deterministic check-mode credentials" in output
    assert "Remote logical backup | Resolve repository password through controller Infisical parameters" in output
    assert "Remote logical backup action | Invoke host-local runner" not in output
    assert "Systemd jobs | Render service units" in output


def test_restic_install_and_runner_are_scoped_to_managed_postgres_hosts():
    main_tasks = yaml.safe_load(MAIN_TASKS_PATH.read_text())
    setup_tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    include = task_named(main_tasks, "Configure PostgreSQL remote logical backups")
    install = task_named(setup_tasks, "Remote logical backup | Install Restic package")
    runner = task_named(setup_tasks, "Remote logical backup | Install host-local runner")

    assert include["when"] == "'tags_postgres' in group_names"
    assert "postgres" in include["tags"]
    assert "postgres_backup_remote_manage" in install["when"]
    assert "not ansible_check_mode" in install["when"]
    assert install["ansible.builtin.apt"] == {"name": "restic", "state": "present"}
    assert runner["when"] == "postgres_backup_remote_manage"
    assert runner["ansible.builtin.template"]["dest"] == "{{ postgres_backup_remote_script_path }}"
    assert "restic" not in LOCAL_RUNNER_TEMPLATE_PATH.read_text().lower()


@pytest.mark.parametrize(
    ("output", "supported"),
    [
        ("restic 0.16.5 compiled with go1.22", False),
        ("restic 0.17.0 compiled with go1.23", False),
        ("restic 0.17.1 compiled with go1.23", True),
        ("restic 0.17.1+ds compiled with go1.23", True),
        ("restic 0.18.2 compiled with go1.24", True),
        ("restic 1.0.0 compiled with go1.25", True),
    ],
)
def test_restic_minimum_version_contract(output: str, supported: bool):
    assert restic_version_is_supported(output) is supported


def test_restic_version_is_checked_after_install_and_before_configuration():
    tasks = flatten_tasks(yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text()))
    task_names = [task.get("name") for task in tasks]
    install_name = "Remote logical backup | Install Restic package"
    query_name = "Remote logical backup | Query installed Restic version"
    require_name = "Remote logical backup | Require supported Restic version"
    configure_name = "Remote logical backup | Create protected configuration directory"
    query = task_named(tasks, query_name)
    requirement = task_named(tasks, require_name)

    assert task_names.index(install_name) < task_names.index(query_name) < task_names.index(require_name)
    assert task_names.index(require_name) < task_names.index(configure_name)
    assert query["ansible.builtin.command"]["argv"] == ["{{ postgres_backup_remote_restic_path }}", "version"]
    assert query["changed_when"] is False
    assert query["when"] == ["postgres_backup_remote_manage", "not ansible_check_mode"]
    assert "version('0.17.1', '>=')" in " ".join(requirement["ansible.builtin.assert"]["that"])
    assert "Restic 0.17.1 or newer" in requirement["ansible.builtin.assert"]["fail_msg"]


def test_infisical_lookups_use_controller_contract_and_hide_secret_material():
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    lookup_names = (
        "Remote logical backup | Resolve repository password through controller Infisical parameters",
        "Remote logical backup | Resolve backend environment secrets through controller",
        "Remote logical backup | Resolve backend secret files through controller",
    )
    stage_names = (
        "Remote logical backup | Stage repository location",
        "Remote logical backup | Stage repository password",
        "Remote logical backup | Stage protected backend environment",
        "Remote logical backup | Stage protected backend secret files",
    )

    for name in lookup_names:
        task = task_named(tasks, name)
        source = str(task)
        assert task["delegate_to"] == "{{ services_controller_host }}"
        assert "hostvars[services_controller_host].infisical_lookup_default_params" in source
        assert "infisical.vault.read_secrets" in source
        assert "not ansible_check_mode" in task["when"]
        assert task["no_log"] is True
        assert task["diff"] is False

    for name in stage_names:
        task = task_named(tasks, name)
        assert task["no_log"] is True
        assert task["diff"] is False


def test_protected_config_state_and_secret_files_have_restrictive_permissions():
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    config_dir = task_named(tasks, "Remote logical backup | Create protected configuration directory")
    state_dirs = task_named(tasks, "Remote logical backup | Create protected state directories")

    assert config_dir["ansible.builtin.file"]["owner"] == "root"
    assert config_dir["ansible.builtin.file"]["group"] == "root"
    assert config_dir["ansible.builtin.file"]["mode"] == "0700"
    assert state_dirs["ansible.builtin.file"]["mode"] == "0700"
    for name in (
        "Remote logical backup | Stage repository location",
        "Remote logical backup | Stage repository password",
        "Remote logical backup | Stage protected backend environment",
        "Remote logical backup | Stage protected backend secret files",
    ):
        module = next(
            value for key, value in task_named(tasks, name).items() if key in {"ansible.builtin.copy", "ansible.builtin.template"}
        )
        assert module["owner"] == "root"
        assert module["group"] == "root"
        assert module["mode"] == "0600"
        assert "postgres_backup_remote_transition_staging_dir" in module["dest"]


@pytest.mark.parametrize("repository", ["local:replacement", ""])
def test_remote_configuration_plan_template_renders_valid_json_with_native_filter(repository: str):
    plan = json.loads(
        render_jinja(
            REMOTE_CONFIGURATION_PLAN_TEMPLATE_PATH,
            postgres_backup_remote_repository=repository,
            postgres_backup_remote_config_dir="/etc/restic/postgres-logical-backup",
            postgres_backup_remote_repository_file="/etc/restic/postgres-logical-backup/repository",
            postgres_backup_remote_password_file="/etc/restic/postgres-logical-backup/password",
            postgres_backup_remote_environment_file="/etc/restic/postgres-logical-backup/backend.env",
            postgres_backup_remote_resolved_secret_files=[
                {
                    "path": "/etc/restic/postgres-logical-backup/backend-key",
                    "value": "not-rendered",
                }
            ],
            postgres_backup_remote_managed_secret_files_manifest="/etc/restic/postgres-logical-backup/.managed-secret-files",
            postgres_backup_remote_configuration_removals=[
                "/etc/restic/postgres-logical-backup/obsolete-key",
            ],
        )
    )

    if repository:
        assert plan == {
            "writes": [
                {"source": "repository", "dest": "/etc/restic/postgres-logical-backup/repository"},
                {"source": "password", "dest": "/etc/restic/postgres-logical-backup/password"},
                {"source": "environment", "dest": "/etc/restic/postgres-logical-backup/backend.env"},
                {"source": "secret-0", "dest": "/etc/restic/postgres-logical-backup/backend-key"},
                {"source": "maintenance-state", "dest": "/etc/restic/postgres-logical-backup/.managed-maintenance-unit"},
            ],
            "manifest": {
                "source": "manifest",
                "dest": "/etc/restic/postgres-logical-backup/.managed-secret-files",
            },
            "removals": ["/etc/restic/postgres-logical-backup/obsolete-key"],
        }
    else:
        assert plan == {
            "writes": [
                {"source": "maintenance-state", "dest": "/etc/restic/postgres-logical-backup/.managed-maintenance-unit"},
            ],
            "manifest": {
                "source": "manifest",
                "dest": "/etc/restic/postgres-logical-backup/.managed-secret-files",
            },
            "removals": ["/etc/restic/postgres-logical-backup/obsolete-key"],
        }


@pytest.mark.integration
@pytest.mark.parametrize("locked", [False, True])
def test_remote_configuration_transition_serializes_with_runner_lock(tmp_path: Path, locked: bool):
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    staging_dir = config_dir / ".transition-lock-test"
    staging_dir.mkdir(mode=0o700)
    other_staging = config_dir / ".transition-other"
    other_staging.mkdir(mode=0o700)
    (other_staging / "active").write_text("other-invocation")

    repository = config_dir / "repository"
    password = config_dir / "password"
    environment = config_dir / "backend.env"
    backend_key = config_dir / "backend-key"
    obsolete_key = config_dir / "obsolete-key"
    manifest = config_dir / ".managed-secret-files"
    maintenance_state = config_dir / ".managed-maintenance-unit"
    unrelated = config_dir / "operator-notes"
    old_state = {"timer_name": "old-maintenance", "script_path": "/usr/local/sbin/old-runner"}
    new_state = {"timer_name": "new-maintenance", "script_path": "/usr/local/sbin/new-runner"}
    for path, value in (
        (repository, "local:old\n"),
        (password, "old-password"),
        (environment, "OLD='old'\n"),
        (backend_key, "old-key"),
        (obsolete_key, "obsolete"),
        (manifest, f"{obsolete_key}\n"),
        (maintenance_state, json.dumps(old_state) + "\n"),
        (unrelated, "operator"),
    ):
        path.write_text(value)
    runner = tmp_path / "postgres-logical-backup-remote"
    runner.write_text("#!/bin/sh\necho old\n")
    runner.chmod(0o755)
    staged_runner = tmp_path / "postgres-logical-backup-remote.transition-lock-test"
    staged_runner.write_text("#!/bin/sh\necho new\n")
    staged_runner.chmod(0o755)
    for name, value in (
        ("repository", "local:new\n"),
        ("password", "new-password"),
        ("environment", "NEW='new'\n"),
        ("secret-0", "new-key"),
        ("manifest", f"{backend_key}\n"),
        ("maintenance-state", json.dumps(new_state) + "\n"),
    ):
        (staging_dir / name).write_text(value)
    (staging_dir / "plan.json").write_text(
        json.dumps(
            {
                "writes": [
                    {"source": "repository", "dest": str(repository)},
                    {"source": "password", "dest": str(password)},
                    {"source": "environment", "dest": str(environment)},
                    {"source": "secret-0", "dest": str(backend_key)},
                    {"source": "maintenance-state", "dest": str(maintenance_state)},
                ],
                "manifest": {"source": "manifest", "dest": str(manifest)},
                "removals": [str(obsolete_key)],
            }
        )
    )
    lock_file = state_dir / "remote.lock"
    lock_file.write_text("")
    lock_inode = lock_file.stat().st_ino
    lock_handle = None
    if locked:
        lock_handle = lock_file.open("r+")
        fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        result = subprocess.run(
            [
                sys.executable,
                str(REMOTE_CONFIGURATION_HELPER_PATH),
                str(state_dir),
                str(config_dir),
                str(staging_dir),
                str(staged_runner),
                str(runner),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
    finally:
        if lock_handle is not None:
            lock_handle.close()

    assert lock_file.stat().st_ino == lock_inode
    assert not staging_dir.exists()
    assert not staged_runner.exists()
    assert (other_staging / "active").read_text() == "other-invocation"
    assert unrelated.read_text() == "operator"
    if locked:
        assert result.returncode != 0
        assert "runner lock is held by an active backup operation" in result.stderr
        assert repository.read_text() == "local:old\n"
        assert password.read_text() == "old-password"
        assert environment.read_text() == "OLD='old'\n"
        assert backend_key.read_text() == "old-key"
        assert obsolete_key.read_text() == "obsolete"
        assert manifest.read_text() == f"{obsolete_key}\n"
        assert json.loads(maintenance_state.read_text()) == old_state
        assert runner.read_text() == "#!/bin/sh\necho old\n"
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "POSTGRES_BACKUP_REMOTE_CONFIGURATION=APPLIED" in result.stdout
        assert repository.read_text() == "local:new\n"
        assert password.read_text() == "new-password"
        assert environment.read_text() == "NEW='new'\n"
        assert backend_key.read_text() == "new-key"
        assert not obsolete_key.exists()
        assert manifest.read_text() == f"{backend_key}\n"
        assert json.loads(maintenance_state.read_text()) == new_state
        assert runner.read_text() == "#!/bin/sh\necho new\n"
        for path in (repository, password, environment, backend_key, manifest, maintenance_state):
            assert path.stat().st_mode & 0o777 == 0o600


def _load_remote_configuration_helper():
    spec = importlib.util.spec_from_file_location("apply_remote_configuration", REMOTE_CONFIGURATION_HELPER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _prepare_configuration_transition(
    tmp_path: Path,
    *,
    tag: str,
    new_values: dict[str, str],
    existing_values: dict[str, str] | None = None,
    removals: list[Path] | None = None,
) -> tuple[Path, Path, Path, Path, Path]:
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    if not config_dir.exists():
        config_dir.mkdir(mode=0o700)
    if not state_dir.exists():
        state_dir.mkdir(mode=0o700)
    runner = tmp_path / "postgres-logical-backup-remote"
    if not runner.exists():
        runner.write_text("#!/bin/sh\necho old\n")
        runner.chmod(0o755)
    for name, value in (existing_values or {}).items():
        path = config_dir / name
        path.write_text(value)
        path.chmod(0o600)
    staging_dir = config_dir / f".transition-{tag}"
    staging_dir.mkdir(mode=0o700)
    staged_runner = tmp_path / f"postgres-logical-backup-remote.transition-{tag}"
    staged_runner.write_text("#!/bin/sh\necho new\n")
    staged_runner.chmod(0o755)
    for name, value in new_values.items():
        (staging_dir / name).write_text(value)
        (staging_dir / name).chmod(0o600)
    (staging_dir / "plan.json").write_text(
        json.dumps(
            {
                "writes": [
                    {"source": "repository", "dest": str(config_dir / "repo")},
                    {"source": "password", "dest": str(config_dir / "pw")},
                    {"source": "environment", "dest": str(config_dir / "backend.env")},
                    {"source": "secret-0", "dest": str(config_dir / "environment")},
                    {"source": "maintenance-state", "dest": str(config_dir / ".managed-maintenance-unit")},
                ],
                "manifest": {"source": "manifest", "dest": str(config_dir / ".managed-secret-files")},
                "removals": [str(path) for path in (removals or [])],
            }
        )
    )
    return config_dir, state_dir, staging_dir, staged_runner, runner


@pytest.mark.integration
def test_remote_configuration_helper_preserves_provider_secret_destinations_with_internal_basenames(tmp_path: Path):
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    secret_destinations = [
        config_dir / "environment",
        config_dir / "repository",
        config_dir / "password",
        config_dir / "manifest",
        config_dir / "plan.json",
    ]
    manifest = config_dir / ".managed-secret-files"
    maintenance_state = config_dir / ".managed-maintenance-unit"
    plan = json.loads(
        render_jinja(
            REMOTE_CONFIGURATION_PLAN_TEMPLATE_PATH,
            postgres_backup_remote_repository="local:replacement",
            postgres_backup_remote_config_dir=str(config_dir),
            postgres_backup_remote_repository_file=str(config_dir / "repo"),
            postgres_backup_remote_password_file=str(config_dir / "pw"),
            postgres_backup_remote_environment_file=str(config_dir / "backend.env"),
            postgres_backup_remote_resolved_secret_files=[{"path": str(path)} for path in secret_destinations],
            postgres_backup_remote_managed_secret_files_manifest=str(manifest),
            postgres_backup_remote_configuration_removals=[],
        )
    )
    writes = {entry["source"]: entry["dest"] for entry in plan["writes"]}
    assert writes["repository"] == str(config_dir / "repo")
    assert writes["password"] == str(config_dir / "pw")
    assert writes["environment"] == str(config_dir / "backend.env")
    assert [writes[f"secret-{index}"] for index in range(len(secret_destinations))] == [str(path) for path in secret_destinations]
    assert writes["maintenance-state"] == str(maintenance_state)
    assert plan["manifest"] == {"source": "manifest", "dest": str(manifest)}

    staging_dir = config_dir / ".transition-collision-test"
    staging_dir.mkdir(mode=0o700)
    staged_runner = tmp_path / "postgres-logical-backup-remote.transition-collision-test"
    staged_runner.write_text("#!/bin/sh\necho new\n")
    staged_runner.chmod(0o755)
    payloads = {
        "repository": "local:replacement\n",
        "password": "internal-password",
        "environment": "INTERNAL='preserved'\n",
        "secret-0": "provider-environment-secret",
        "secret-1": "provider-repository-secret",
        "secret-2": "provider-password-secret",
        "secret-3": "provider-manifest-secret",
        "secret-4": "provider-plan-secret",
        "maintenance-state": json.dumps({"timer_name": "maintenance", "script_path": "/usr/local/sbin/runner"}),
        "manifest": "",
    }
    for name, value in payloads.items():
        (staging_dir / name).write_text(value)
        (staging_dir / name).chmod(0o600)
    (staging_dir / "plan.json").write_text(json.dumps(plan))
    runner = tmp_path / "postgres-logical-backup-remote"
    result = subprocess.run(
        [
            sys.executable,
            str(REMOTE_CONFIGURATION_HELPER_PATH),
            str(state_dir),
            str(config_dir),
            str(staging_dir),
            str(staged_runner),
            str(runner),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (config_dir / "backend.env").read_text() == "INTERNAL='preserved'\n"
    expected = [
        "provider-environment-secret",
        "provider-repository-secret",
        "provider-password-secret",
        "provider-manifest-secret",
        "provider-plan-secret",
    ]
    for path, content in zip(secret_destinations, expected, strict=True):
        assert path.read_text() == content
    assert json.loads(maintenance_state.read_text())["timer_name"] == "maintenance"
    assert not staging_dir.exists()
    assert not staged_runner.exists()
    setup_source = REMOTE_SETUP_TASKS_PATH.read_text()
    assert "secret-{{ postgres_backup_remote_resolved_secret_file_index }}" in setup_source
    assert "index_var: postgres_backup_remote_resolved_secret_file_index" in setup_source
    assert "/.transition/" not in setup_source


@pytest.mark.integration
def test_remote_configuration_helper_rolls_back_configuration_and_keeps_manifest_on_removal_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    helper = _load_remote_configuration_helper()
    existing = {
        "repo": "local:old\n",
        "pw": "old-password",
        "backend.env": "OLD='old'\n",
        "environment": "old-provider-secret",
        "obsolete-key": "obsolete",
        ".managed-secret-files": "old-manifest\n",
        ".managed-maintenance-unit": json.dumps({"timer_name": "old", "script_path": "/old/runner"}),
    }
    new_values = {
        "repository": "local:new\n",
        "password": "new-password",
        "environment": "NEW='new'\n",
        "secret-0": "new-provider-secret",
        "maintenance-state": json.dumps({"timer_name": "new", "script_path": "/new/runner"}),
        "manifest": "new-manifest\n",
    }
    obsolete = tmp_path / "config" / "obsolete-key"
    config_dir, state_dir, staging_dir, staged_runner, runner = _prepare_configuration_transition(
        tmp_path,
        tag="rollback",
        new_values=new_values,
        existing_values=existing,
        removals=[obsolete],
    )
    manifest = config_dir / ".managed-secret-files"
    credential = config_dir / "pw"
    nondefault_gid = 65534 if os.geteuid() == 0 else next((gid for gid in os.getgroups() if gid != os.getegid()), os.getegid())
    os.chown(credential, 65534 if os.geteuid() == 0 else -1, nondefault_gid)
    credential.chmod(0o640)
    before = credential.stat()
    real_os = helper.os
    written: list[str] = []

    class OsProxy:
        def __getattr__(self, name):
            return getattr(real_os, name)

        def unlink(self, path, *args, **kwargs):
            if Path(path) == obsolete:
                raise OSError(errno.EACCES, "injected removal failure")
            return real_os.unlink(path, *args, **kwargs)

    original_atomic_write = helper.atomic_write

    def recording_atomic_write(directory, destination, contents):
        written.append(Path(destination).name)
        return original_atomic_write(directory, destination, contents)

    monkeypatch.setattr(helper, "os", OsProxy())
    monkeypatch.setattr(helper, "atomic_write", recording_atomic_write)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(REMOTE_CONFIGURATION_HELPER_PATH),
            str(state_dir),
            str(config_dir),
            str(staging_dir),
            str(staged_runner),
            str(runner),
        ],
    )
    old_umask = os.umask(0o022)
    try:
        with pytest.raises(SystemExit) as exited:
            helper.main()
    finally:
        os.umask(old_umask)

    assert exited.value.code == 1
    error = capsys.readouterr().err
    assert "injected removal failure" in error
    assert "rollback failed" not in error
    assert manifest.name not in written
    assert manifest.read_text() == "old-manifest\n"
    assert obsolete.exists()
    assert obsolete.read_text() == "obsolete"
    assert (config_dir / "repo").read_text() == "local:old\n"
    assert credential.read_text() == "old-password"
    after = credential.stat()
    assert (after.st_uid, after.st_gid, after.st_mode) == (before.st_uid, before.st_gid, before.st_mode)
    assert (config_dir / "backend.env").read_text() == "OLD='old'\n"
    assert (config_dir / "environment").read_text() == "old-provider-secret"
    assert json.loads((config_dir / ".managed-maintenance-unit").read_text())["timer_name"] == "old"
    assert runner.read_text() == "#!/bin/sh\necho old\n"
    assert not staging_dir.exists()
    assert not staged_runner.exists()


@pytest.mark.integration
def test_remote_configuration_helper_surfaces_rollback_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    helper = _load_remote_configuration_helper()
    existing = {
        "repo": "local:old\n",
        "pw": "old-password",
        "backend.env": "OLD='old'\n",
        "environment": "old-provider-secret",
        "obsolete-key": "obsolete",
        ".managed-secret-files": "old-manifest\n",
        ".managed-maintenance-unit": json.dumps({"timer_name": "old", "script_path": "/old/runner"}),
    }
    new_values = {
        "repository": "local:new\n",
        "password": "new-password",
        "environment": "NEW='new'\n",
        "secret-0": "new-provider-secret",
        "maintenance-state": json.dumps({"timer_name": "new", "script_path": "/new/runner"}),
        "manifest": "new-manifest\n",
    }
    obsolete = tmp_path / "config" / "obsolete-key"
    config_dir, state_dir, staging_dir, staged_runner, runner = _prepare_configuration_transition(
        tmp_path,
        tag="rollback-failure",
        new_values=new_values,
        existing_values=existing,
        removals=[obsolete],
    )
    real_os = helper.os

    class OsProxy:
        def __getattr__(self, name):
            return getattr(real_os, name)

        def unlink(self, path, *args, **kwargs):
            if Path(path) == obsolete:
                raise OSError(errno.EACCES, "injected removal failure")
            return real_os.unlink(path, *args, **kwargs)

    original_atomic_write = helper.atomic_write

    def failing_rollback_write(directory, destination, contents):
        if Path(destination) == config_dir / "pw" and contents.payload == b"old-password":
            raise OSError(errno.EIO, "injected rollback failure")
        return original_atomic_write(directory, destination, contents)

    monkeypatch.setattr(helper, "os", OsProxy())
    monkeypatch.setattr(helper, "atomic_write", failing_rollback_write)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(REMOTE_CONFIGURATION_HELPER_PATH),
            str(state_dir),
            str(config_dir),
            str(staging_dir),
            str(staged_runner),
            str(runner),
        ],
    )
    old_umask = os.umask(0o022)
    try:
        with pytest.raises(SystemExit) as exited:
            helper.main()
    finally:
        os.umask(old_umask)

    assert exited.value.code == 1
    error = capsys.readouterr().err
    assert "rollback failed" in error
    assert "pw: injected rollback failure" in error
    assert (config_dir / "repo").read_text() == "local:old\n"
    assert obsolete.read_text() == "obsolete"
    assert not staging_dir.exists()
    assert not staged_runner.exists()


@pytest.mark.integration
@pytest.mark.parametrize("ownership_drift", [False, True], ids=["correct-ownership", "ownership-drift"])
def test_remote_configuration_helper_reconciles_ownership_and_then_converges(tmp_path: Path, ownership_drift: bool):
    existing = {
        "repo": "local:new\n",
        "pw": "new-password",
        "backend.env": "NEW='new'\n",
        "environment": "new-provider-secret",
        ".managed-secret-files": "managed\n",
        ".managed-maintenance-unit": json.dumps({"timer_name": "new", "script_path": "/new/runner"}),
    }
    new_values = {
        "repository": "local:new\n",
        "password": "new-password",
        "environment": "NEW='new'\n",
        "secret-0": "new-provider-secret",
        "maintenance-state": json.dumps({"timer_name": "new", "script_path": "/new/runner"}),
        "manifest": "managed\n",
    }
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    for name, value in existing.items():
        path = config_dir / name
        path.write_text(value)
        path.chmod(0o600)
    runner = tmp_path / "postgres-logical-backup-remote"
    runner.write_text("#!/bin/sh\necho new\n")
    runner.chmod(0o755)
    tracked = [*config_dir.iterdir(), runner]
    if ownership_drift:
        if os.geteuid() == 0:
            os.chown(config_dir / "pw", 65534, -1)
            os.chown(config_dir / ".managed-secret-files", -1, 65534)
        else:
            other_gid = next((gid for gid in os.getgroups() if gid != os.getegid()), None)
            if other_gid is None:
                pytest.skip("real ownership drift needs root or a supplementary group")
            for name in ("pw", ".managed-secret-files"):
                os.chown(config_dir / name, -1, other_gid)
    before = {path.name: path.stat().st_mtime_ns for path in tracked}
    for index in range(2):
        _, _, staging_dir, staged_runner, _ = _prepare_configuration_transition(
            tmp_path,
            tag=f"noop-{index}",
            new_values=new_values,
            existing_values={},
        )
        result = subprocess.run(
            [
                sys.executable,
                str(REMOTE_CONFIGURATION_HELPER_PATH),
                str(state_dir),
                str(config_dir),
                str(staging_dir),
                str(staged_runner),
                str(runner),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        expected_result = "APPLIED" if ownership_drift and index == 0 else "UNCHANGED"
        assert f"POSTGRES_BACKUP_REMOTE_CONFIGURATION={expected_result}" in result.stdout
        assert not staging_dir.exists()
        assert not staged_runner.exists()
        for path in tracked:
            expected_content = "#!/bin/sh\necho new\n" if path == runner else existing[path.name]
            assert path.read_text() == expected_content
            info = path.stat()
            assert (info.st_uid, info.st_gid) == (os.geteuid(), os.getegid())
            assert info.st_mode & 0o777 == (0o755 if path == runner else 0o600)
            if expected_result == "UNCHANGED" or path.name not in {"pw", ".managed-secret-files"}:
                assert info.st_mtime_ns == before[path.name]
            before[path.name] = info.st_mtime_ns
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    for name in (
        "Remote logical backup | Prepare locked configuration transition staging",
        "Remote logical backup | Stage repository location",
        "Remote logical backup | Stage repository password",
        "Remote logical backup | Stage protected backend environment",
        "Remote logical backup | Stage protected backend secret files",
        "Remote logical backup | Stage managed-file manifest",
        "Remote logical backup | Stage managed maintenance unit identity",
        "Remote logical backup | Stage host-local runner for locked configuration",
        "Remote logical backup | Build locked configuration transition plan",
        "Remote logical backup | Remove invocation-owned transition staging",
    ):
        assert task_named(tasks, name).get("changed_when") is False
    apply_task = task_named(tasks, "Remote logical backup | Apply staged configuration under remote runner lock")
    assert "POSTGRES_BACKUP_REMOTE_CONFIGURATION=APPLIED" in apply_task["changed_when"]


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_repeated_configuration_transition_reports_no_managed_changes(tmp_path: Path):
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    runner = tmp_path / "postgres-logical-backup-remote"
    runner.write_text("#!/bin/sh\necho old\n")
    runner.chmod(0o755)
    for name, value in (
        ("repository", "local:old\n"),
        ("password", "old-password"),
        ("backend.env", "OLD='old'\n"),
        (".managed-secret-files", ""),
        (".managed-maintenance-unit", "{}"),
    ):
        path = config_dir / name
        path.write_text(value)
        path.chmod(0o600)
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    task_names = [
        "Remote logical backup | Prepare locked configuration transition staging",
        "Remote logical backup | Record private transition staging paths",
        "Remote logical backup | Stage repository location",
        "Remote logical backup | Stage repository password",
        "Remote logical backup | Stage protected backend environment",
        "Remote logical backup | Stage protected backend secret files",
        "Remote logical backup | Stage managed-file manifest",
        "Remote logical backup | Stage managed maintenance unit identity",
        "Remote logical backup | Stage host-local runner for locked configuration",
        "Remote logical backup | Build locked configuration transition plan",
        "Remote logical backup | Apply staged configuration under remote runner lock",
    ]
    selected = [copy.deepcopy(task_named(tasks, name)) for name in task_names]
    for task in selected:
        module = next((key for key in task if key.startswith("ansible.builtin.")), None)
        if module in {"ansible.builtin.copy", "ansible.builtin.template"}:
            task[module].pop("owner", None)
            task[module].pop("group", None)
        if module == "ansible.builtin.template":
            task[module]["src"] = str(ROLE_PATH / "templates" / task[module]["src"])
    staged_runner_task = task_named(selected, "Remote logical backup | Stage host-local runner for locked configuration")
    staged_runner_task.pop("ansible.builtin.template")
    staged_runner_task["ansible.builtin.copy"] = {
        "content": "#!/bin/sh\necho new\n",
        "dest": "{{ postgres_backup_remote_transition_staged_runner }}",
        "mode": "0755",
    }
    playbook = tmp_path / "noop-convergence.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "role_path": str(ROLE_PATH),
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_repository": "",
                        "postgres_backup_remote_maintenance_timer_name": "test-maintenance",
                        "postgres_backup_remote_script_path": str(runner),
                        "postgres_backup_remote_state_dir": str(state_dir),
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                        "postgres_backup_remote_password_file": str(config_dir / "password"),
                        "postgres_backup_remote_environment_file": str(config_dir / "backend.env"),
                        "postgres_backup_remote_managed_secret_files_manifest": str(config_dir / ".managed-secret-files"),
                        "postgres_backup_remote_secret_files": [],
                        "postgres_backup_remote_resolved_secret_files": [],
                        "postgres_backup_remote_desired_secret_file_paths": [],
                        "postgres_backup_remote_previous_secret_file_paths": [],
                    },
                    "tasks": selected,
                }
            ]
        )
    )
    first = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert "changed=1" in first.stdout
    assert not (config_dir / "repository").exists()
    assert runner.read_text() == "#!/bin/sh\necho new\n"
    second = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert "changed=0" in second.stdout
    assert not list(config_dir.glob(".transition-*"))


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_actual_ansible_stages_multiple_provider_secret_files_by_zero_based_index(tmp_path: Path):
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    runner = tmp_path / "postgres-logical-backup-remote"
    provider_paths = [
        config_dir / "environment",
        config_dir / "repository",
        config_dir / "plan.json",
    ]
    resolved_secret_files = [{"path": str(path), "value": f"provider-secret-{index}"} for index, path in enumerate(provider_paths)]
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    task_names = [
        "Remote logical backup | Prepare locked configuration transition staging",
        "Remote logical backup | Record private transition staging paths",
        "Remote logical backup | Stage repository location",
        "Remote logical backup | Stage repository password",
        "Remote logical backup | Stage protected backend environment",
        "Remote logical backup | Stage protected backend secret files",
        "Remote logical backup | Stage managed-file manifest",
        "Remote logical backup | Stage managed maintenance unit identity",
        "Remote logical backup | Stage host-local runner for locked configuration",
        "Remote logical backup | Build locked configuration transition plan",
        "Remote logical backup | Apply staged configuration under remote runner lock",
    ]
    selected = [copy.deepcopy(task_named(tasks, name)) for name in task_names]
    for task in selected:
        module = next((key for key in task if key.startswith("ansible.builtin.")), None)
        if module in {"ansible.builtin.copy", "ansible.builtin.template"}:
            task[module].pop("owner", None)
            task[module].pop("group", None)
        if module == "ansible.builtin.template":
            task[module]["src"] = str(ROLE_PATH / "templates" / task[module]["src"])
    staged_runner_task = task_named(selected, "Remote logical backup | Stage host-local runner for locked configuration")
    staged_runner_task.pop("ansible.builtin.template")
    staged_runner_task["ansible.builtin.copy"] = {
        "content": "#!/bin/sh\necho new\n",
        "dest": "{{ postgres_backup_remote_transition_staged_runner }}",
        "mode": "0755",
    }
    playbook = tmp_path / "multiple-secrets.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "role_path": str(ROLE_PATH),
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_repository": "local:replacement",
                        "postgres_backup_remote_resolved_password": "replacement-password",
                        "postgres_backup_remote_resolved_backend_environment": {},
                        "postgres_backup_remote_maintenance_timer_name": "test-maintenance",
                        "postgres_backup_remote_script_path": str(runner),
                        "postgres_backup_remote_state_dir": str(state_dir),
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repo"),
                        "postgres_backup_remote_password_file": str(config_dir / "pw"),
                        "postgres_backup_remote_environment_file": str(config_dir / "backend.env"),
                        "postgres_backup_remote_managed_secret_files_manifest": str(config_dir / ".managed-secret-files"),
                        "postgres_backup_remote_secret_files": [{"path": str(path)} for path in provider_paths],
                        "postgres_backup_remote_resolved_secret_files": resolved_secret_files,
                        "postgres_backup_remote_desired_secret_file_paths": sorted(str(path) for path in provider_paths),
                        "postgres_backup_remote_previous_secret_file_paths": [],
                    },
                    "tasks": selected,
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "changed=1" in result.stdout
    assert not list(config_dir.glob(".transition-*"))
    assert (config_dir / "repo").read_text() == "local:replacement\n"
    assert (config_dir / "pw").read_text() == "replacement-password"
    assert (config_dir / "backend.env").read_text() == ""
    for path, expected in zip(provider_paths, ("provider-secret-0", "provider-secret-1", "provider-secret-2"), strict=True):
        assert path.read_text() == expected
        assert path.stat().st_mode & 0o777 == 0o600
    manifest_lines = (config_dir / ".managed-secret-files").read_text().splitlines()
    assert manifest_lines == sorted(str(path) for path in provider_paths)
    assert runner.read_text() == "#!/bin/sh\necho new\n"


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize(
    "overlap_case",
    ["config-dir-equals-lock", "config-dir-beneath-lock", "runner-path-equals-lock"],
)
def test_configuration_paths_overlapping_setup_exclusion_are_rejected_before_mutation(tmp_path: Path, overlap_case: str):
    state_dir = tmp_path / "state"
    lock_path = state_dir / "configuration-setup.lock"
    config_dir = tmp_path / "config"
    extra_vars = {
        "postgres_backup_remote_state_dir": str(state_dir),
    }
    if overlap_case == "config-dir-equals-lock":
        config_dir = lock_path
    elif overlap_case == "config-dir-beneath-lock":
        config_dir = lock_path / "config"
    else:
        extra_vars["postgres_backup_remote_script_path"] = str(lock_path)
    result = run_setup_check(
        tmp_path,
        remote_manage=True,
        repository="local:check-mode-repository",
        config_dir=config_dir,
        extra_vars=extra_vars,
    )
    assert result.returncode != 0
    assert "must not overlap the setup exclusion directory" in result.stdout
    assert not lock_path.exists()
    assert not state_dir.exists()
    if overlap_case != "runner-path-equals-lock":
        assert not config_dir.exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize(
    ("setting", "suffix"),
    [
        ("state_dir", "/state/"),
        ("state_dir", "//state"),
        ("state_dir", "/./state"),
        ("script_path", "/state/../state/configuration-setup.lock"),
        ("metrics_file", "/state//configuration-setup.lock"),
    ],
)
def test_noncanonical_paths_are_rejected_before_setup_preparation(tmp_path: Path, setting: str, suffix: str):
    state_dir = tmp_path / "state"
    config_dir = state_dir / "configuration-setup.lock" if setting == "state_dir" else tmp_path / "config"
    result = run_setup_check(
        tmp_path,
        remote_manage=True,
        repository="local:check-mode-repository",
        config_dir=config_dir,
        extra_vars={"postgres_backup_remote_state_dir": str(state_dir), f"postgres_backup_remote_{setting}": f"{tmp_path}{suffix}"},
    )
    assert result.returncode != 0
    assert ("configuration is invalid" if setting == "state_dir" else "canonical absolute paths") in result.stdout
    assert "Create protected state directories" not in result.stdout
    assert not state_dir.exists()
    assert not config_dir.exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_configuration_setup_exclusion_guard_fails_closed_and_releases_on_failure(tmp_path: Path):
    tasks = flatten_tasks(yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text()))
    guard_block = copy.deepcopy(task_named(tasks, "Remote logical backup | Serialize configuration setup per host"))
    guard_block["block"] = guard_block["block"][:1]
    guard_block["block"].append(
        {
            "name": "Fixture failure after lock acquisition",
            "ansible.builtin.command": {"argv": ["/bin/false"]},
            "changed_when": False,
        }
    )
    outer_task = task_named(tasks, "Remote logical backup | Serialize configuration setup per host")
    block_names = [task["name"] for task in flatten_tasks(outer_task["block"])]
    assert block_names[0] == "Remote logical backup | Acquire configuration setup exclusion"
    assert "Remote logical backup | Validate existing managed secret manifest" in block_names
    assert "Remote logical backup | Apply staged configuration under remote runner lock" in block_names
    assert "Remote logical backup | Manage maintenance systemd job" in block_names
    assert (
        block_names.index("Remote logical backup | Validate existing managed secret manifest")
        < block_names.index("Remote logical backup | Apply staged configuration under remote runner lock")
        < block_names.index("Remote logical backup | Manage maintenance systemd job")
    )
    always_names = [task["name"] for task in outer_task["always"]]
    assert always_names == ["Remote logical backup | Release configuration setup exclusion"]
    release = outer_task["always"][0]
    assert release["ansible.builtin.command"]["argv"] == [
        "rmdir",
        "--",
        "{{ postgres_backup_remote_state_dir }}/configuration-setup.lock",
    ]
    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    lock_dir = state_dir / "configuration-setup.lock"
    playbook = tmp_path / "setup-guard.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_state_dir": str(state_dir),
                    },
                    "tasks": [guard_block],
                }
            ]
        )
    )
    failed = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert failed.returncode != 0
    assert not lock_dir.exists()
    lock_dir.mkdir(mode=0o700)
    (lock_dir / "owner").write_text("active-setup")
    rejected = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert lock_dir.exists()
    assert (lock_dir / "owner").read_text() == "active-setup"


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_configuration_setup_release_uses_non_recursive_rmdir_semantics(tmp_path: Path):
    tasks = flatten_tasks(yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text()))
    guard_block = copy.deepcopy(task_named(tasks, "Remote logical backup | Serialize configuration setup per host"))
    guard_block["block"] = guard_block["block"][:1]
    guard_block["block"].append(
        {
            "name": "Fixture unexpected content in exclusion lock",
            "ansible.builtin.copy": {
                "content": "unexpected",
                "dest": "{{ postgres_backup_remote_state_dir }}/configuration-setup.lock/unexpected",
            },
            "changed_when": False,
        }
    )
    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    lock_dir = state_dir / "configuration-setup.lock"
    playbook = tmp_path / "setup-guard-rmdir.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_state_dir": str(state_dir),
                    },
                    "tasks": [guard_block],
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Release configuration setup exclusion" in result.stdout
    assert lock_dir.exists()
    assert (lock_dir / "unexpected").read_text() == "unexpected"


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_staging_task_failure_removes_only_invocation_owned_staging(tmp_path: Path):
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    config_dir.chmod(0o700)
    state_dir.mkdir(mode=0o700)
    runner = tmp_path / "postgres-logical-backup-remote"
    runner.write_text("#!/bin/sh\necho old\n")
    runner.chmod(0o755)
    other_staging = config_dir / ".transition-other-invocation"
    other_staging.mkdir(mode=0o700)
    (other_staging / "credential").write_text("other-invocation-secret")
    provider_path = config_dir / "provider-key"
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    staging_block = copy.deepcopy(task_named(tasks, "Remote logical backup | Stage and apply configuration transaction"))
    for task in flatten_tasks(staging_block["block"]):
        module = next((key for key in task if key.startswith("ansible.builtin.")), None)
        if module in {"ansible.builtin.copy", "ansible.builtin.template"}:
            task[module].pop("owner", None)
            task[module].pop("group", None)
        if module == "ansible.builtin.template":
            task[module]["src"] = str(ROLE_PATH / "templates" / task[module]["src"])
    staged_runner_task = task_named(staging_block["block"], "Remote logical backup | Stage host-local runner for locked configuration")
    staged_runner_task.pop("ansible.builtin.template")
    staged_runner_task["ansible.builtin.copy"] = {
        "content": "#!/bin/sh\necho new\n",
        "dest": "{{ postgres_backup_remote_transition_staged_runner }}",
        "mode": "0755",
    }
    failing = task_named(staging_block["block"], "Remote logical backup | Stage managed-file manifest")
    failing.pop("ansible.builtin.copy")
    failing["ansible.builtin.command"] = {"argv": ["/bin/false"]}
    failing["changed_when"] = False
    playbook = tmp_path / "staging-failure.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "role_path": str(ROLE_PATH),
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_repository": "local:replacement",
                        "postgres_backup_remote_resolved_password": "staged-secret",
                        "postgres_backup_remote_resolved_backend_environment": {},
                        "postgres_backup_remote_maintenance_timer_name": "test-maintenance",
                        "postgres_backup_remote_script_path": str(runner),
                        "postgres_backup_remote_state_dir": str(state_dir),
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repo"),
                        "postgres_backup_remote_password_file": str(config_dir / "pw"),
                        "postgres_backup_remote_environment_file": str(config_dir / "backend.env"),
                        "postgres_backup_remote_managed_secret_files_manifest": str(config_dir / ".managed-secret-files"),
                        "postgres_backup_remote_secret_files": [{"path": str(provider_path)}],
                        "postgres_backup_remote_resolved_secret_files": [{"path": str(provider_path), "value": "provider-secret"}],
                        "postgres_backup_remote_desired_secret_file_paths": [str(provider_path)],
                        "postgres_backup_remote_previous_secret_file_paths": [],
                    },
                    "tasks": [staging_block],
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert [path.name for path in config_dir.glob(".transition-*")] == [other_staging.name], result.stdout + result.stderr
    assert (other_staging / "credential").read_text() == "other-invocation-secret"
    assert not list(tmp_path.glob("postgres-logical-backup-remote.transition-*"))
    assert not (config_dir / "repo").exists()
    assert runner.read_text() == "#!/bin/sh\necho old\n"


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_remote_configuration_cleanup_mode_removes_only_owned_paths(tmp_path: Path):
    config_dir = tmp_path / "config"
    config_dir.mkdir(mode=0o700)
    runner = tmp_path / "postgres-logical-backup-remote"
    runner.write_text("#!/bin/sh\necho installed\n")
    runner.chmod(0o755)
    staging_dir = config_dir / ".transition-cleanup-test"
    staging_dir.mkdir(mode=0o700)
    (staging_dir / "password").write_text("staged")
    staged_runner = tmp_path / "postgres-logical-backup-remote.transition-cleanup-test"
    staged_runner.write_text("#!/bin/sh\necho staged\n")
    staged_runner.chmod(0o755)
    cleaned = subprocess.run(
        [
            sys.executable,
            str(REMOTE_CONFIGURATION_HELPER_PATH),
            "--cleanup",
            str(config_dir),
            str(staging_dir),
            str(runner),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert cleaned.returncode == 0, cleaned.stdout + cleaned.stderr
    assert "POSTGRES_BACKUP_REMOTE_CONFIGURATION_STAGING=CLEANED" in cleaned.stdout
    assert not staging_dir.exists()
    assert not staged_runner.exists()
    assert runner.read_text() == "#!/bin/sh\necho installed\n"
    wrong_staging = config_dir / "not-invocation-owned"
    wrong_staging.mkdir(mode=0o700)
    (wrong_staging / "secret").write_text("keep")
    rejected = subprocess.run(
        [
            sys.executable,
            str(REMOTE_CONFIGURATION_HELPER_PATH),
            "--cleanup",
            str(config_dir),
            str(wrong_staging),
            str(runner),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert "invocation-owned" in rejected.stderr
    assert (wrong_staging / "secret").read_text() == "keep"
    link_target = tmp_path / "link-target"
    link_target.mkdir()
    (link_target / "secret").write_text("keep")
    staging_link = config_dir / ".transition-symlink"
    staging_link.symlink_to(link_target)
    rejected_link = subprocess.run(
        [
            sys.executable,
            str(REMOTE_CONFIGURATION_HELPER_PATH),
            "--cleanup",
            str(config_dir),
            str(staging_link),
            str(runner),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected_link.returncode != 0
    assert staging_link.is_symlink()
    assert (link_target / "secret").read_text() == "keep"


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_disabling_repository_deduplicates_complete_removal_list(tmp_path: Path):
    config_dir = tmp_path / "config"
    staging_dir = config_dir / ".transition-dedup-test"
    config_dir.mkdir(mode=0o700)
    staging_dir.mkdir(mode=0o700)
    key = config_dir / "backend-key"
    key.write_text("")
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    build_plan = copy.deepcopy(task_named(tasks, "Remote logical backup | Build locked configuration transition plan"))
    build_plan["ansible.builtin.template"]["src"] = str(REMOTE_CONFIGURATION_PLAN_TEMPLATE_PATH)
    build_plan["ansible.builtin.template"].pop("owner", None)
    build_plan["ansible.builtin.template"].pop("group", None)
    playbook = tmp_path / "dedup.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_transition_staging_dir": str(staging_dir),
                        "postgres_backup_remote_repository": "",
                        "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                        "postgres_backup_remote_password_file": str(config_dir / "password"),
                        "postgres_backup_remote_environment_file": str(config_dir / "backend.env"),
                        "postgres_backup_remote_secret_files": [{"path": str(key)}],
                        "postgres_backup_remote_previous_secret_file_paths": [str(key)],
                        "postgres_backup_remote_desired_secret_file_paths": [],
                        "postgres_backup_remote_resolved_secret_files": [],
                        "postgres_backup_remote_managed_secret_files_manifest": str(config_dir / ".managed-secret-files"),
                    },
                    "tasks": [build_plan],
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    plan = json.loads((staging_dir / "plan.json").read_text())
    expected = [
        str(config_dir / "repository"),
        str(config_dir / "password"),
        str(config_dir / "backend.env"),
        str(key),
    ]
    assert plan["removals"] == expected
    assert len(plan["removals"]) == len(set(plan["removals"]))


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.skipif(not POSTGRES_USER_AVAILABLE, reason="postgres OS user is unavailable")
def test_secret_reconciliation_check_mode_plans_without_mutating_files(tmp_path: Path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    old_key = config_dir / "old-key"
    unrelated = config_dir / "operator-notes"
    manifest = config_dir / ".managed-secret-files"
    old_key.write_text("old")
    unrelated.write_text("operator")
    manifest.write_text(f"{old_key}\n")

    result = run_setup_check(
        tmp_path,
        remote_manage=True,
        repository="local:check-mode-repository",
        backend_environment={},
        backend_secrets=[],
        secret_files=[],
        config_dir=config_dir,
    )
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "Report deferred locked configuration transition" in output
    assert "Check mode - would serialize repository credentials" in output
    assert old_key.read_text() == "old"
    assert unrelated.read_text() == "operator"
    assert manifest.read_text() == f"{old_key}\n"

    manifest.write_text(f"{old_key}\n\n")
    rejected = run_setup_check(tmp_path, remote_manage=True, repository="local:replacement", secret_files=[], config_dir=config_dir)
    assert rejected.returncode != 0
    assert "Validate raw manifest line endings" in rejected.stdout
    assert "Install Restic package" not in rejected.stdout
    assert "Stage repository location" not in rejected.stdout
    assert old_key.read_text() == "old"


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_managed_secret_manifest_repairs_exact_legacy_content_and_converges(tmp_path: Path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    staging_dir = config_dir / ".transition"
    staging_dir.mkdir()
    paths = [config_dir / "backend-key", config_dir / "known-hosts"]
    for path in paths:
        path.touch()
    manifest = config_dir / ".managed-secret-files"
    manifest.write_text("".join(f"{path}\\n" for path in paths))
    setup_tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    tasks = yaml.safe_load(REMOTE_SECRET_MANIFEST_TASKS_PATH.read_text()) + [
        copy.deepcopy(task_named(setup_tasks, "Remote logical backup | Stage managed-file manifest"))
    ]
    # Keep the real manifest staging on a non-root test runner.
    stage = task_named(tasks, "Remote logical backup | Stage managed-file manifest")
    stage["ansible.builtin.copy"].pop("owner")
    stage["ansible.builtin.copy"].pop("group")
    playbook = tmp_path / "reconcile.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                        "postgres_backup_remote_password_file": str(config_dir / "password"),
                        "postgres_backup_remote_environment_file": str(config_dir / "backend.env"),
                        "postgres_backup_remote_managed_secret_files_manifest": str(manifest),
                        "postgres_backup_remote_transition_staging_dir": str(staging_dir),
                        "postgres_backup_remote_desired_secret_file_paths": [str(path) for path in paths],
                    },
                    "tasks": tasks,
                }
            ]
        )
    )

    def run_reconciliation():
        return subprocess.run(
            [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
            check=False,
            capture_output=True,
            text=True,
        )

    repaired = run_reconciliation()
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    staged_manifest = staging_dir / "manifest"
    assert staged_manifest.read_text() == "".join(f"{path}\n" for path in paths)
    manifest.write_text(staged_manifest.read_text())
    repeated = run_reconciliation()
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert "changed=0" in repeated.stdout

    unrelated = config_dir / "unexpected"
    unrelated.touch()
    for malformed in (f"{unrelated}\\n", f"{unrelated}\n\n", f"{unrelated}\r\n"):
        manifest.write_bytes(malformed.encode())
        rejected = run_reconciliation()
        assert rejected.returncode != 0
        assert "Validate raw manifest line endings" in rejected.stdout
        assert manifest.read_bytes() == malformed.encode()
        assert unrelated.is_file()
        assert all(path.exists() for path in paths)


def test_backend_schema_is_shell_safe_and_secret_files_stay_under_config_dir():
    source = REMOTE_SETUP_TASKS_PATH.read_text()
    environment_template = REMOTE_ENV_TEMPLATE_PATH.read_text()

    assert "^[A-Za-z_][A-Za-z0-9_]*$" in source
    assert "dirname == postgres_backup_remote_config_dir" in source
    assert "postgres_backup_remote_secret_file.mode | default('0600') == '0600'" in source
    assert "RESTIC_PASSWORD_FILE" in source
    assert "RESTIC_REPOSITORY_FILE" in source
    assert "| replace" in environment_template


def test_reserved_backend_environment_names_cover_shell_startup_and_loader_controls():
    source = REMOTE_SETUP_TASKS_PATH.read_text()
    for name in (
        "IFS",
        "BASH_ENV",
        "ENV",
        "PATH",
        "SHELLOPTS",
        "BASHOPTS",
        "BASH_XTRACEFD",
        "POSIXLY_CORRECT",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
    ):
        assert source.count(f"- {name}") == 2


@pytest.mark.integration
@pytest.mark.parametrize(
    ("backend_environment", "backend_secrets"),
    [
        ({"IFS": "unsafe"}, []),
        ({}, [{"env": "BASH_XTRACEFD", "path": "/Restic/Postgres", "name": "TRACE_FD"}]),
        ({"POSIXLY_CORRECT": "1"}, []),
    ],
)
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_reserved_backend_environment_names_are_rejected(
    tmp_path: Path,
    backend_environment: dict[str, str],
    backend_secrets: list[dict[str, str]],
):
    result = run_setup_check(
        tmp_path,
        remote_manage=True,
        repository="local:check-mode-repository",
        backend_environment=backend_environment,
        backend_secrets=backend_secrets,
        secret_files=[],
    )

    assert result.returncode != 0
    assert "must be safe string assignments" in result.stdout or "declarations are invalid" in result.stdout


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.skipif(not POSTGRES_USER_AVAILABLE, reason="postgres OS user is unavailable")
def test_normal_provider_environment_names_remain_allowed(tmp_path: Path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    result = run_setup_check(
        tmp_path,
        remote_manage=True,
        repository="local:check-mode-repository",
        backend_environment={
            "AWS_DEFAULT_REGION": "example-region-1",
            "B2_ACCOUNT_ID": "example-account",
            "RESTIC_FEATURES": "example-feature",
        },
        backend_secrets=[
            {"env": "AWS_ACCESS_KEY_ID", "path": "/Restic/Postgres", "name": "ACCESS_KEY"},
            {"env": "AWS_SECRET_ACCESS_KEY", "path": "/Restic/Postgres", "name": "SECRET_KEY"},
            {"env": "B2_ACCOUNT_KEY", "path": "/Restic/Postgres", "name": "ACCOUNT_KEY"},
        ],
        secret_files=[],
        config_dir=config_dir,
    )

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.integration
@pytest.mark.parametrize("unsafe_name", [".", "..", "sub/../escaped", "sub//escaped", "key\n"])
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_unsafe_secret_file_paths_are_rejected(tmp_path: Path, unsafe_name: str):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    result = run_setup_check(
        tmp_path,
        remote_manage=True,
        repository="local:check-mode-repository",
        backend_environment={},
        backend_secrets=[],
        secret_files=[
            {
                "path": f"{config_dir}/{unsafe_name}",
                "infisical": {"path": "/Restic/Postgres", "name": "UNSAFE"},
                "mode": "0600",
            }
        ],
        config_dir=config_dir,
    )

    assert result.returncode != 0
    assert "secret-file declarations are invalid" in result.stdout


@pytest.mark.integration
def test_backend_environment_template_quotes_values_as_literal_assignments(tmp_path: Path):
    marker = tmp_path / "must-not-exist"
    rendered = render_jinja(
        REMOTE_ENV_TEMPLATE_PATH,
        postgres_backup_remote_resolved_backend_environment={
            "LITERAL_VALUE": f"$(touch {marker})",
            "SAFE_SETTING": "value with spaces",
        },
    )
    environment_file = tmp_path / "backend.env"
    environment_file.write_text(rendered)

    result = subprocess.run(
        [
            "bash",
            "-c",
            'set -a; source "$1"; printf "%s\\n%s\\n" "$SAFE_SETTING" "$LITERAL_VALUE"',
            "--",
            str(environment_file),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == ["value with spaces", f"$(touch {marker})"]
    assert not marker.exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize(
    "maintenance_state",
    ["active", "queued", "probe-load", "probe-activity", "probe-jobs", "timer-fail", "inactive"],
)
def test_repository_configuration_waits_for_maintenance_to_finish(tmp_path: Path, maintenance_state: str):
    tasks = flatten_tasks(yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text()))
    identity_names = [
        "Remote logical backup | Inspect managed maintenance state",
        "Remote logical backup | Validate managed maintenance state type",
        "Remote logical backup | Read managed maintenance state",
        "Remote logical backup | Decode managed maintenance state",
        "Remote logical backup | Validate managed maintenance state",
        "Remote logical backup | Reject simultaneous maintenance unit identity changes",
        "Remote logical backup | Inspect existing repository configuration",
        "Remote logical backup | Inspect existing maintenance service unit",
        "Remote logical backup | Require known maintenance unit identity before changing credentials",
        "Remote logical backup | Select maintenance timers to pause",
    ]
    pause_names = [
        "Remote logical backup | Identify existing maintenance timers",
        "Remote logical backup | Stop and disable existing maintenance timers",
        "Remote logical backup | Read maintenance timer and service activity",
        "Remote logical backup | Read pending maintenance unit jobs",
        "Remote logical backup | Require maintenance timers to be idle",
        "Remote logical backup | Require maintenance unit jobs to be idle",
    ]
    pause_tasks = [copy.deepcopy(task_named(tasks, name)) for name in [*identity_names, *pause_names]]
    transition_names = [
        "Remote logical backup | Prepare locked configuration transition staging",
        "Remote logical backup | Record private transition staging paths",
        "Remote logical backup | Stage repository location",
        "Remote logical backup | Stage repository password",
        "Remote logical backup | Stage protected backend environment",
        "Remote logical backup | Stage managed-file manifest",
        "Remote logical backup | Stage managed maintenance unit identity",
        "Remote logical backup | Stage host-local runner for locked configuration",
        "Remote logical backup | Build locked configuration transition plan",
        "Remote logical backup | Apply staged configuration under remote runner lock",
    ]
    transition_tasks = [copy.deepcopy(task_named(tasks, name)) for name in transition_names]
    assert max(tasks.index(task_named(tasks, name)) for name in [*identity_names, *pause_names]) < min(
        tasks.index(task_named(tasks, name)) for name in transition_names
    )
    assert all(task_named(pause_tasks, name).get("any_errors_fatal") is True for name in pause_names)
    timer_stop = task_named(pause_tasks, "Remote logical backup | Stop and disable existing maintenance timers")
    assert timer_stop["ansible.builtin.systemd_service"] == {
        "name": "{{ postgres_backup_remote_maintenance_timer_result.postgres_backup_remote_maintenance_timer_name_item }}.timer",
        "enabled": False,
        "state": "stopped",
    }
    marker = tmp_path / "timer-stopped"
    if maintenance_state == "timer-fail":
        timer_stop.pop("ansible.builtin.systemd_service")
        timer_stop["ansible.builtin.command"] = {"argv": ["/bin/false"]}
        timer_stop["changed_when"] = False
    else:
        timer_stop.pop("ansible.builtin.systemd_service")
        timer_stop["ansible.builtin.command"] = {"argv": ["touch", str(marker)]}
        timer_stop["changed_when"] = True
    for name in (
        "Remote logical backup | Stage repository location",
        "Remote logical backup | Stage repository password",
        "Remote logical backup | Stage protected backend environment",
        "Remote logical backup | Stage managed-file manifest",
        "Remote logical backup | Stage managed maintenance unit identity",
        "Remote logical backup | Stage host-local runner for locked configuration",
        "Remote logical backup | Build locked configuration transition plan",
    ):
        task = task_named(transition_tasks, name)
        module = next(key for key in task if key.startswith("ansible.builtin."))
        task[module].pop("owner", None)
        task[module].pop("group", None)
        if module == "ansible.builtin.template":
            task[module]["src"] = str(ROLE_PATH / "templates" / task[module]["src"])
    staged_runner_task = task_named(transition_tasks, "Remote logical backup | Stage host-local runner for locked configuration")
    staged_runner_task.pop("ansible.builtin.template")
    staged_runner_task["ansible.builtin.copy"] = {
        "content": "#!/bin/sh\necho new\n",
        "dest": "{{ postgres_backup_remote_transition_staged_runner }}",
        "mode": "0755",
    }
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(
        f'#!/bin/sh\nstate={shlex.quote(maintenance_state)}\ncase "$1:$2" in\n'
        f' show:--property=LoadState) test "$state" != probe-load || exit 1; echo loaded ;;\n'
        f' show:--property=ActiveState) test -f {shlex.quote(str(marker))} || exit 1; test "$state" != probe-activity || exit 1; '
        "if test \"$state\" = active; then printf 'inactive\\n\\nactive\\n'; else printf 'inactive\\n\\ninactive\\n'; fi ;;\n"
        f' list-jobs:*) test -f {shlex.quote(str(marker))} || exit 1; test "$state" != probe-jobs || exit 1; '
        "if test \"$state\" = queued; then printf '4242 test-maintenance.service start waiting\\n'; fi ;;\n"
        " *) exit 1 ;;\nesac\n"
    )
    systemctl.chmod(0o700)
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    destination = config_dir / "repository"
    destination.write_text("local:original\n")
    password = config_dir / "password"
    password.write_text("original-password")
    environment = config_dir / "backend.env"
    environment.write_text("OLD='old'\n")
    manifest = config_dir / ".managed-secret-files"
    manifest.write_text("")
    runner = tmp_path / "postgres-logical-backup-remote"
    runner.write_text("#!/bin/sh\necho old\n")
    runner.chmod(0o755)
    maintenance_state_file = config_dir / ".managed-maintenance-unit"
    maintenance_state_file.write_text(json.dumps({"timer_name": "test-maintenance", "script_path": str(runner)}) + "\n")
    playbook = tmp_path / "maintenance.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "environment": {"PATH": f"{tmp_path}:{os.environ['PATH']}"},
                    "vars": {
                        "role_path": str(ROLE_PATH),
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_maintenance_enabled": False,
                        "postgres_backup_remote_maintenance_timer_name": "test-maintenance",
                        "postgres_backup_remote_script_path": str(runner),
                        "postgres_backup_remote_state_dir": str(state_dir),
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(destination),
                        "postgres_backup_remote_password_file": str(password),
                        "postgres_backup_remote_environment_file": str(environment),
                        "postgres_backup_remote_managed_secret_files_manifest": str(manifest),
                        "postgres_backup_remote_managed_secret_files_manifest_stat": {"stat": {"exists": True}},
                        "postgres_backup_remote_repository": "local:replacement",
                        "postgres_backup_remote_resolved_password": "replacement-password",
                        "postgres_backup_remote_resolved_backend_environment": {},
                        "postgres_backup_remote_resolved_secret_files": [],
                        "postgres_backup_remote_secret_files": [],
                        "postgres_backup_remote_desired_secret_file_paths": [],
                        "postgres_backup_remote_previous_secret_file_paths": [],
                    },
                    "tasks": [*pause_tasks, *transition_tasks],
                }
            ]
        )
    )
    result = subprocess.run([ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)], check=False, capture_output=True, text=True)
    if maintenance_state == "inactive":
        assert result.returncode == 0, result.stdout + result.stderr
        assert marker.exists()
        assert destination.read_text() == "local:replacement\n"
        assert password.read_text() == "replacement-password"
        assert environment.read_text() == ""
        assert manifest.read_text() == ""
        assert runner.read_text() == "#!/bin/sh\necho new\n"
        assert not list(config_dir.glob(".transition-*"))
    else:
        assert result.returncode != 0, result.stdout
        assert destination.read_text() == "local:original\n"
        assert password.read_text() == "original-password"
        assert environment.read_text() == "OLD='old'\n"
        assert runner.read_text() == "#!/bin/sh\necho old\n"
        assert not list(config_dir.glob(".transition-*"))
        if maintenance_state == "active":
            assert marker.exists()
            assert "any running maintenance service must finish" in result.stdout
        elif maintenance_state == "queued":
            assert marker.exists()
            assert "any queued maintenance start must finish" in result.stdout
        elif maintenance_state == "probe-load":
            assert not marker.exists()
            assert "Identify existing maintenance timers" in result.stdout
        elif maintenance_state == "probe-activity":
            assert marker.exists()
            assert "Read maintenance timer and service activity" in result.stdout
        elif maintenance_state == "probe-jobs":
            assert marker.exists()
            assert "Read pending maintenance unit jobs" in result.stdout
        elif maintenance_state == "timer-fail":
            assert not marker.exists()
            assert "Stop and disable existing maintenance timers" in result.stdout


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("matching", [False, True])
def test_unrecorded_maintenance_identity_requires_matching_runner_path_before_changes(tmp_path: Path, matching: bool):
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    guard = copy.deepcopy(task_named(tasks, "Remote logical backup | Require known maintenance unit identity before changing credentials"))
    script_path = str(tmp_path / "new-runner")
    service_unit = f"[Service]\nExecStart={script_path if matching else str(tmp_path / 'old-runner')} maintenance\n"
    config_dir = tmp_path / "config"
    playbook = tmp_path / "legacy-identity.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_script_path": script_path,
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                        "postgres_backup_remote_managed_secret_files_manifest": str(config_dir / ".managed-secret-files"),
                        "postgres_backup_remote_managed_maintenance_state_stat": {"stat": {"exists": False}},
                        "postgres_backup_remote_existing_repository_file": {"stat": {"exists": True}},
                        "postgres_backup_remote_managed_secret_files_manifest_stat": {"stat": {"exists": False}},
                        "postgres_backup_remote_existing_maintenance_service_unit": {"stat": {"exists": True, "isreg": True}},
                        "postgres_backup_remote_existing_maintenance_service_unit_content": {
                            "content": base64.b64encode(service_unit.encode()).decode()
                        },
                    },
                    "tasks": [guard],
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    if matching:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0
        assert "matching this runner path" in result.stdout
        assert "reinstall that prior unit file" in result.stdout
        assert "manually" not in result.stdout


@pytest.mark.integration
def test_remote_configuration_transition_waits_for_direct_maintenance_runner_lock(tmp_path: Path):
    script = render_remote_runner(tmp_path)
    repository_file = tmp_path / "config/repository"
    password_file = tmp_path / "config/password"
    repository_before = repository_file.read_text()
    password_before = password_file.read_text()
    environment = os.environ.copy()
    environment.update(
        {
            "FAKE_RESTIC_LOG": str(tmp_path / "restic.log"),
            "FAKE_RESTIC_MODE": "sleep",
            "FAKE_RESTIC_REPOSITORY_ID": REPOSITORY_ID_A,
        }
    )
    runner_process = subprocess.Popen(
        [str(script), "maintenance"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    staging_dir = tmp_path / "config/.transition-direct-lock"
    staging_dir.mkdir(mode=0o700)
    staged_runner = tmp_path / "runner.transition-direct-lock"
    staged_runner.write_text("#!/bin/sh\necho replacement\n")
    staged_runner.chmod(0o755)
    try:
        for _ in range(200):
            if "\tforget\t" in restic_log(tmp_path):
                break
            assert runner_process.poll() is None
            time.sleep(0.02)
        else:
            raise AssertionError("maintenance runner did not reach forget")
        result = subprocess.run(
            [
                sys.executable,
                str(REMOTE_CONFIGURATION_HELPER_PATH),
                str(tmp_path / "state"),
                str(tmp_path / "config"),
                str(staging_dir),
                str(staged_runner),
                str(tmp_path / "runner"),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        stdout, stderr = runner_process.communicate(timeout=15)
    finally:
        if runner_process.poll() is None:
            runner_process.terminate()
            runner_process.wait(timeout=5)

    assert runner_process.returncode == 0, stdout + stderr
    assert result.returncode != 0
    assert "runner lock is held by an active backup operation" in result.stderr
    assert repository_file.read_text() == repository_before
    assert password_file.read_text() == password_before
    assert not staging_dir.exists()
    assert not staged_runner.exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("timer_state", ["active", "queued", "inactive"])
def test_previous_maintenance_timer_is_drained_before_retirement(tmp_path: Path, timer_state: str):
    tasks = flatten_tasks(yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text()))
    identity_names = [
        "Remote logical backup | Inspect managed maintenance state",
        "Remote logical backup | Validate managed maintenance state type",
        "Remote logical backup | Read managed maintenance state",
        "Remote logical backup | Decode managed maintenance state",
        "Remote logical backup | Validate managed maintenance state",
        "Remote logical backup | Reject simultaneous maintenance unit identity changes",
        "Remote logical backup | Inspect existing repository configuration",
        "Remote logical backup | Inspect existing maintenance service unit",
        "Remote logical backup | Require known maintenance unit identity before changing credentials",
        "Remote logical backup | Select maintenance timers to pause",
    ]
    verification_names = [
        "Remote logical backup | Inspect managed maintenance timer unit files",
        "Remote logical backup | Inspect managed maintenance service unit files",
        "Remote logical backup | Read managed maintenance timer unit files",
        "Remote logical backup | Read managed maintenance service unit files",
        "Remote logical backup | Verify managed maintenance unit ownership",
    ]
    pause_names = [
        "Remote logical backup | Identify existing maintenance timers",
        *verification_names,
        "Remote logical backup | Stop and disable existing maintenance timers",
        "Remote logical backup | Read maintenance timer and service activity",
        "Remote logical backup | Read pending maintenance unit jobs",
        "Remote logical backup | Require maintenance timers to be idle",
        "Remote logical backup | Require maintenance unit jobs to be idle",
    ]
    retirement_names = [
        "Remote logical backup | Retire previous managed maintenance timer units",
        "Remote logical backup | Retire previous managed maintenance service units",
        "Remote logical backup | Reload systemd after retiring previous maintenance units",
    ]
    names = [*identity_names, *pause_names, *retirement_names]
    assert max(tasks.index(task_named(tasks, name)) for name in identity_names) < min(
        tasks.index(task_named(tasks, name)) for name in pause_names
    )
    assert max(tasks.index(task_named(tasks, name)) for name in pause_names) < min(
        tasks.index(task_named(tasks, name)) for name in retirement_names
    )
    assert max(tasks.index(task_named(tasks, name)) for name in retirement_names) < tasks.index(
        task_named(tasks, "Remote logical backup | Prepare locked configuration transition staging")
    )
    assert tasks.index(task_named(tasks, retirement_names[-1])) < tasks.index(
        task_named(tasks, "Remote logical backup | Manage maintenance systemd job")
    )
    selected = [copy.deepcopy(task_named(tasks, name)) for name in names]
    unit_dir = tmp_path / "systemd"
    unit_dir.mkdir()
    script_path = str(tmp_path / "postgres-logical-backup-remote")
    old_service = unit_dir / "old-maintenance.service"
    old_timer = unit_dir / "old-maintenance.timer"
    unrelated = unit_dir / "operator.service"
    old_service.write_text(f"[Service]\nExecStart={script_path} maintenance\n")
    old_timer.write_text(
        "[Unit]\nDescription=Maintain PostgreSQL logical backup Restic snapshots\n\n[Timer]\nOnCalendar=Sun *-*-* 05:00:00\n"
    )
    unrelated.write_text("[Service]\nExecStart=/usr/bin/true maintenance\n")
    marker = tmp_path / "timer-stopped"
    timer_stop = task_named(selected, "Remote logical backup | Stop and disable existing maintenance timers")
    timer_stop.pop("ansible.builtin.systemd_service")
    timer_stop["ansible.builtin.command"] = {"argv": ["touch", str(marker)]}
    timer_stop["changed_when"] = True
    for name in verification_names[:2]:
        task = task_named(selected, name)
        task["ansible.builtin.stat"]["path"] = task["ansible.builtin.stat"]["path"].replace("/etc/systemd/system", str(unit_dir))
    for name in retirement_names[:2]:
        task = task_named(selected, name)
        task["ansible.builtin.file"]["path"] = task["ansible.builtin.file"]["path"].replace("/etc/systemd/system", str(unit_dir))
    reload_marker = tmp_path / "daemon-reload"
    reload_task = task_named(selected, retirement_names[2])
    reload_task.pop("ansible.builtin.systemd_service")
    reload_task["ansible.builtin.command"] = {"argv": ["touch", str(reload_marker)]}
    reload_task["changed_when"] = True
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(
        f'#!/bin/sh\nstate={shlex.quote(timer_state)}\ncase "$1:$2" in\n'
        ' show:--property=LoadState) if test "$4" = new-maintenance.timer; then echo not-found; else echo loaded; fi ;;\n'
        f" show:--property=ActiveState) test -f {shlex.quote(str(marker))} || exit 1; "
        "printf 'inactive\\n\\n'; if test \"$state\" = active; then echo active; else echo inactive; fi ;;\n"
        f" list-jobs:*) test -f {shlex.quote(str(marker))} || exit 1; "
        "if test \"$state\" = queued; then printf '4242 old-maintenance.service start waiting\\n'; fi ;;\n"
        " *) exit 1 ;;\nesac\n"
    )
    systemctl.chmod(0o700)
    config_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    config_dir.mkdir(mode=0o700)
    state_dir.mkdir(mode=0o700)
    state_file = config_dir / ".managed-maintenance-unit"
    state_file.write_text(json.dumps({"timer_name": "old-maintenance", "script_path": script_path}) + "\n")
    playbook = tmp_path / "maintenance-rename.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "environment": {"PATH": f"{tmp_path}:{os.environ['PATH']}"},
                    "vars": {
                        "ansible_facts": {"effective_user_id": os.geteuid()},
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_maintenance_enabled": True,
                        "postgres_backup_remote_maintenance_timer_name": "new-maintenance",
                        "postgres_backup_remote_script_path": script_path,
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                    },
                    "tasks": selected,
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert marker.exists(), result.stdout + result.stderr
    if timer_state == "inactive":
        assert result.returncode == 0, result.stdout + result.stderr
        assert reload_marker.exists()
        assert not old_service.exists()
        assert not old_timer.exists()
        assert unrelated.exists()
    else:
        assert result.returncode != 0
        expected = "any running maintenance service must finish" if timer_state == "active" else "any queued maintenance start must finish"
        assert expected in result.stdout
        assert old_service.exists()
        assert old_timer.exists()
        assert not reload_marker.exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("replacement", ["service", "timer"])
def test_unexpected_maintenance_unit_replacement_is_refused_before_stop_or_delete(tmp_path: Path, replacement: str):
    tasks = flatten_tasks(yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text()))
    identity_names = [
        "Remote logical backup | Inspect managed maintenance state",
        "Remote logical backup | Validate managed maintenance state type",
        "Remote logical backup | Read managed maintenance state",
        "Remote logical backup | Decode managed maintenance state",
        "Remote logical backup | Validate managed maintenance state",
        "Remote logical backup | Reject simultaneous maintenance unit identity changes",
        "Remote logical backup | Inspect existing repository configuration",
        "Remote logical backup | Inspect existing maintenance service unit",
        "Remote logical backup | Require known maintenance unit identity before changing credentials",
        "Remote logical backup | Select maintenance timers to pause",
    ]
    verification_names = [
        "Remote logical backup | Inspect managed maintenance timer unit files",
        "Remote logical backup | Inspect managed maintenance service unit files",
        "Remote logical backup | Read managed maintenance timer unit files",
        "Remote logical backup | Read managed maintenance service unit files",
        "Remote logical backup | Verify managed maintenance unit ownership",
    ]
    execution_names = [
        "Remote logical backup | Identify existing maintenance timers",
        *verification_names,
        "Remote logical backup | Stop and disable existing maintenance timers",
        "Remote logical backup | Retire previous managed maintenance timer units",
        "Remote logical backup | Retire previous managed maintenance service units",
        "Remote logical backup | Reload systemd after retiring previous maintenance units",
    ]
    selected = [copy.deepcopy(task_named(tasks, name)) for name in [*identity_names, *execution_names]]
    unit_dir = tmp_path / "systemd"
    unit_dir.mkdir()
    script_path = str(tmp_path / "postgres-logical-backup-remote")
    old_service = unit_dir / "old-maintenance.service"
    old_timer = unit_dir / "old-maintenance.timer"
    exec_start = "/usr/bin/other-job" if replacement == "service" else script_path
    timer_description = "Other host job" if replacement == "timer" else "Maintain PostgreSQL logical backup Restic snapshots"
    old_service.write_text(f"[Service]\nExecStart={exec_start} maintenance\n")
    old_timer.write_text(f"[Unit]\nDescription={timer_description}\n\n[Timer]\nOnCalendar=Sun *-*-* 05:00:00\n")
    marker = tmp_path / "timer-stopped"
    reload_marker = tmp_path / "daemon-reload"
    timer_stop = task_named(selected, "Remote logical backup | Stop and disable existing maintenance timers")
    timer_stop.pop("ansible.builtin.systemd_service")
    timer_stop["ansible.builtin.command"] = {"argv": ["touch", str(marker)]}
    timer_stop["changed_when"] = True
    for name in verification_names[:2]:
        task = task_named(selected, name)
        task["ansible.builtin.stat"]["path"] = task["ansible.builtin.stat"]["path"].replace("/etc/systemd/system", str(unit_dir))
    for name in (
        "Remote logical backup | Retire previous managed maintenance timer units",
        "Remote logical backup | Retire previous managed maintenance service units",
    ):
        task = task_named(selected, name)
        task["ansible.builtin.file"]["path"] = task["ansible.builtin.file"]["path"].replace("/etc/systemd/system", str(unit_dir))
    reload_task = task_named(selected, "Remote logical backup | Reload systemd after retiring previous maintenance units")
    reload_task.pop("ansible.builtin.systemd_service")
    reload_task["ansible.builtin.command"] = {"argv": ["touch", str(reload_marker)]}
    reload_task["changed_when"] = True
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(
        '#!/bin/sh\ncase "$1:$2" in\n'
        ' show:--property=LoadState) if test "$4" = new-maintenance.timer; then echo not-found; else echo loaded; fi ;;\n'
        " *) exit 1 ;;\nesac\n"
    )
    systemctl.chmod(0o700)
    config_dir = tmp_path / "config"
    config_dir.mkdir(mode=0o700)
    (config_dir / ".managed-maintenance-unit").write_text(json.dumps({"timer_name": "old-maintenance", "script_path": script_path}) + "\n")
    playbook = tmp_path / "maintenance-replacement.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "environment": {"PATH": f"{tmp_path}:{os.environ['PATH']}"},
                    "vars": {
                        "ansible_facts": {"effective_user_id": os.geteuid()},
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_maintenance_enabled": True,
                        "postgres_backup_remote_maintenance_timer_name": "new-maintenance",
                        "postgres_backup_remote_script_path": script_path,
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                    },
                    "tasks": selected,
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Refusing to stop or retire maintenance units" in result.stdout
    assert not marker.exists()
    assert not reload_marker.exists()
    assert old_service.exists()
    assert old_timer.exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_simultaneous_maintenance_timer_and_runner_path_changes_are_rejected(tmp_path: Path):
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    selected_names = [
        "Remote logical backup | Inspect managed maintenance state",
        "Remote logical backup | Validate managed maintenance state type",
        "Remote logical backup | Read managed maintenance state",
        "Remote logical backup | Decode managed maintenance state",
        "Remote logical backup | Validate managed maintenance state",
        "Remote logical backup | Reject simultaneous maintenance unit identity changes",
        "Remote logical backup | Inspect existing repository configuration",
        "Remote logical backup | Inspect existing maintenance service unit",
        "Remote logical backup | Require known maintenance unit identity before changing credentials",
        "Remote logical backup | Select maintenance timers to pause",
        "Remote logical backup | Identify existing maintenance timers",
        "Remote logical backup | Stop and disable existing maintenance timers",
    ]
    selected = [copy.deepcopy(task_named(tasks, name)) for name in selected_names]
    stop_marker = tmp_path / "timer-stopped"
    timer_stop = task_named(selected, selected_names[-1])
    timer_stop.pop("ansible.builtin.systemd_service")
    timer_stop["ansible.builtin.command"] = {"argv": ["touch", str(stop_marker)]}
    timer_stop["changed_when"] = True
    config_dir = tmp_path / "config"
    config_dir.mkdir(mode=0o700)
    old_script = str(tmp_path / "old-runner")
    new_script = str(tmp_path / "new-runner")
    (config_dir / ".managed-maintenance-unit").write_text(json.dumps({"timer_name": "old-maintenance", "script_path": old_script}) + "\n")
    playbook = tmp_path / "simultaneous.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "postgres_backup_remote_manage": True,
                        "postgres_backup_remote_maintenance_enabled": True,
                        "postgres_backup_remote_maintenance_timer_name": "new-maintenance",
                        "postgres_backup_remote_script_path": new_script,
                        "postgres_backup_remote_config_dir": str(config_dir),
                        "postgres_backup_remote_repository_file": str(config_dir / "repository"),
                    },
                    "tasks": selected,
                }
            ]
        )
    )
    result = subprocess.run(
        [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Change the maintenance timer name and runner path in separate setup" in result.stdout
    assert not stop_marker.exists()


def test_systemd_jobs_converge_lifecycle_and_maintenance_host_transitions():
    tasks = yaml.safe_load(REMOTE_SETUP_TASKS_PATH.read_text())
    uploader = task_named(tasks, "Remote logical backup | Manage uploader systemd job")
    maintenance = task_named(tasks, "Remote logical backup | Manage maintenance systemd job")
    uploader_job = uploader["vars"]["systemd_jobs"][0]
    maintenance_job = maintenance["vars"]["systemd_jobs"][0]

    assert uploader["ansible.builtin.include_role"]["name"] == "systemd_jobs"
    assert "when" not in uploader
    assert uploader_job["service"]["exec_start"] == "{{ postgres_backup_remote_script_path }} upload"
    assert uploader_job["service"]["user"] == "root"
    assert uploader_job["service"]["group"] == "root"
    assert uploader_job["service"]["wants"] == ["network-online.target"]
    assert uploader_job["service"]["after"] == ["network-online.target"]
    assert (
        render_value(
            uploader_job["enabled"],
            postgres_backup_remote_manage=True,
            postgres_backup_remote_enabled=True,
        )
        is True
    )
    assert (
        render_value(
            uploader_job["enabled"],
            postgres_backup_remote_manage=False,
            postgres_backup_remote_enabled=False,
        )
        is False
    )
    assert maintenance_job["service"]["exec_start"] == "{{ postgres_backup_remote_script_path }} maintenance"
    assert "when" not in maintenance
    assert maintenance_job["service"]["wants"] == ["network-online.target"]
    assert maintenance_job["service"]["after"] == ["network-online.target"]
    first_designation = {
        host: render_value(
            maintenance_job["enabled"],
            postgres_backup_remote_manage=True,
            postgres_backup_remote_enabled=True,
            postgres_backup_remote_maintenance_enabled=True,
            inventory_hostname=host,
            postgres_backup_remote_maintenance_host="pg95",
        )
        for host in ("pg95", "pg96")
    }
    migrated_designation = {
        host: render_value(
            maintenance_job["enabled"],
            postgres_backup_remote_manage=True,
            postgres_backup_remote_enabled=True,
            postgres_backup_remote_maintenance_enabled=True,
            inventory_hostname=host,
            postgres_backup_remote_maintenance_host="pg96",
        )
        for host in ("pg95", "pg96")
    }
    assert first_designation == {"pg95": True, "pg96": False}
    assert migrated_designation == {"pg95": False, "pg96": True}
    assert (
        render_value(
            maintenance_job["enabled"],
            postgres_backup_remote_manage=True,
            postgres_backup_remote_enabled=True,
            postgres_backup_remote_maintenance_enabled=False,
            inventory_hostname="pg95",
            postgres_backup_remote_maintenance_host="pg95",
        )
        is False
    )
    assert (
        render_value(
            maintenance_job["enabled"],
            postgres_backup_remote_manage=False,
            postgres_backup_remote_enabled=False,
            inventory_hostname="pg95",
            postgres_backup_remote_maintenance_host="pg95",
        )
        is False
    )
    assert "repository" not in str(uploader_job).lower()
    assert "password" not in str(uploader_job).lower()
    assert "secret" not in str(uploader_job).lower()

    for job in (uploader_job, maintenance_job):
        rendered = render_jinja(SYSTEMD_SERVICE_TEMPLATE, systemd_jobs_job=job)
        assert "Wants=network-online.target" in rendered
        assert "After=network-online.target" in rendered


def test_manual_actions_and_check_mode_plans_preserve_operation_boundaries():
    tasks = yaml.safe_load(MAIN_TASKS_PATH.read_text())
    init = task_named(tasks, "Initialize PostgreSQL remote backup repository explicitly")
    upload = task_named(tasks, "Run PostgreSQL remote backup uploader manually")
    maintenance = task_named(tasks, "Run PostgreSQL remote backup maintenance manually")
    check_upload = task_named(tasks, "Report PostgreSQL remote backup upload check-mode plan")
    source = MAIN_TASKS_PATH.read_text()

    assert "postgres_backup_remote_init" in " ".join(init["when"])
    assert "inventory_hostname == postgres_backup_remote_maintenance_host" in init["when"]
    assert "postgres_backup_remote_run" in " ".join(upload["when"])
    assert "inventory_hostname == postgres_backup_remote_maintenance_host" not in upload["when"]
    assert "inventory_hostname == postgres_backup_remote_maintenance_host" in maintenance["when"]
    assert "not ansible_check_mode" in init["when"]
    assert "not ansible_check_mode" in upload["when"]
    assert "not ansible_check_mode" in maintenance["when"]
    assert "ansible_check_mode" in check_upload["when"]
    assert "would upload eligible completed PostgreSQL logical backups" in check_upload["ansible.builtin.debug"]["msg"]
    assert "ansible.builtin.command" not in source


def test_remote_tags_are_wired_through_playbook_and_skynet():
    playbook = PLAYBOOK_PATH.read_text()
    skynet = SKYNET_TEMPLATE_PATH.read_text()

    for action in ("setup", "init", "run", "maintenance"):
        tag = f"postgres_backup_remote_{action}"
        command = f"backup-remote-{action}"
        assert tag in playbook
        assert tag in skynet
        assert command in skynet


@pytest.mark.integration
def test_only_completed_verified_backups_are_uploaded_with_stable_metadata(tmp_path: Path):
    script = render_remote_runner(tmp_path)
    eligible = make_completed_backup(tmp_path, "20260811T030412Z")
    make_completed_backup(tmp_path, ".staging-20260811T030412Z-123")
    make_completed_backup(tmp_path, "invalid-name")
    make_completed_backup(tmp_path, "20260812T030412Z", success=False)

    result = run_remote(script, "upload")
    log = restic_log(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / f"state/uploaded/{REPOSITORY_ID_A}/20260811T030412Z").is_file()
    assert "backup\t--host\tpg-cluster\t--group-by\thost" in log
    assert "--tag\tpostgres-logical-backup" in log
    assert "--tag\tcluster=pg-cluster" in log
    assert "--tag\tbackup-id=20260811T030412Z" in log
    assert "--tag\tsource-member=pg95" in log
    assert str(eligible) in log
    assert ".staging-" not in next(line for line in log.splitlines() if "\tbackup\t" in line)
    assert "invalid-name" not in log
    metrics = (tmp_path / "textfile/postgres_logical_backup_remote.prom").read_text()
    assert "postgres_backup_remote_last_run_success 1" in metrics
    assert "postgres_backup_remote_last_uploaded_count 1" in metrics
    assert "postgres_backup_remote_pending_count 0" in metrics
    assert not list((tmp_path / "textfile").glob("*.tmp.*"))


@pytest.mark.integration
def test_checksum_failure_prevents_upload_marker_and_emits_failure_metrics(tmp_path: Path):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z", valid_checksum=False)

    result = run_remote(script, "upload")

    assert result.returncode != 0
    assert "Checksum verification failed for backup 20260811T030412Z" in result.stderr
    assert "\tbackup\t" not in restic_log(tmp_path)
    assert not (tmp_path / f"state/uploaded/{REPOSITORY_ID_A}/20260811T030412Z").exists()
    metrics = (tmp_path / "textfile/postgres_logical_backup_remote.prom").read_text()
    assert "postgres_backup_remote_last_run_success 0" in metrics
    assert "postgres_backup_remote_pending_count 1" in metrics


@pytest.mark.integration
def test_failed_upload_remains_pending_and_retries_successfully(tmp_path: Path):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")
    marker = tmp_path / f"state/uploaded/{REPOSITORY_ID_A}/20260811T030412Z"

    failed = run_remote(script, "upload", restic_mode="backup-fail")
    assert failed.returncode != 0
    assert not marker.exists()

    retried = run_remote(script, "upload")
    assert retried.returncode == 0, retried.stdout + retried.stderr
    assert marker.is_file()
    assert restic_log(tmp_path).count("\tbackup\t") == 2


@pytest.mark.integration
def test_uploaded_marker_skips_backup_and_preserves_last_upload_timestamp(tmp_path: Path):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")
    marker = tmp_path / f"state/uploaded/{REPOSITORY_ID_A}/20260811T030412Z"
    marker.parent.mkdir()
    marker.touch()
    metrics_file = tmp_path / "textfile/postgres_logical_backup_remote.prom"
    metrics_file.write_text("postgres_backup_remote_last_success_timestamp_seconds 123\n")

    result = run_remote(script, "upload")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "\tbackup\t" not in restic_log(tmp_path)
    metrics = metrics_file.read_text()
    assert "postgres_backup_remote_last_success_timestamp_seconds 123" in metrics
    assert "postgres_backup_remote_last_uploaded_count 0" in metrics
    assert "postgres_backup_remote_pending_count 0" in metrics


@pytest.mark.integration
def test_same_restic_repository_marker_prevents_duplicate_upload(tmp_path: Path):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")
    marker = tmp_path / f"state/uploaded/{REPOSITORY_ID_A}/20260811T030412Z"

    first = run_remote(script, "upload", repository_id=REPOSITORY_ID_A)
    second = run_remote(script, "upload", repository_id=REPOSITORY_ID_A)

    assert first.returncode == 0, first.stdout + first.stderr
    assert second.returncode == 0, second.stdout + second.stderr
    assert marker.is_file()
    assert marker.parent.stat().st_mode & 0o777 == 0o700
    assert restic_log(tmp_path).count("\tcat\tconfig") == 2
    assert restic_log(tmp_path).count("\tbackup\t") == 1


@pytest.mark.integration
def test_changing_restic_repository_id_reuploads_retained_local_backup_at_same_url(
    tmp_path: Path,
):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")
    repository_file = tmp_path / "config/repository"
    repository_value = repository_file.read_text()
    marker_a = tmp_path / f"state/uploaded/{REPOSITORY_ID_A}/20260811T030412Z"
    marker_b = tmp_path / f"state/uploaded/{REPOSITORY_ID_B}/20260811T030412Z"

    first = run_remote(script, "upload", repository_id=REPOSITORY_ID_A)
    second = run_remote(script, "upload", repository_id=REPOSITORY_ID_B)

    assert first.returncode == 0, first.stdout + first.stderr
    assert second.returncode == 0, second.stdout + second.stderr
    assert repository_file.read_text() == repository_value
    assert marker_a.is_file()
    assert marker_b.is_file()
    assert restic_log(tmp_path).count("\tcat\tconfig") == 2
    assert restic_log(tmp_path).count("\tbackup\t") == 2


@pytest.mark.integration
def test_failed_upload_to_new_repository_preserves_only_old_repository_marker(
    tmp_path: Path,
):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")
    marker_a = tmp_path / f"state/uploaded/{REPOSITORY_ID_A}/20260811T030412Z"
    marker_b = tmp_path / f"state/uploaded/{REPOSITORY_ID_B}/20260811T030412Z"

    first = run_remote(script, "upload", repository_id=REPOSITORY_ID_A)
    failed = run_remote(
        script,
        "upload",
        restic_mode="backup-fail",
        repository_id=REPOSITORY_ID_B,
    )

    assert first.returncode == 0, first.stdout + first.stderr
    assert failed.returncode != 0
    assert marker_a.is_file()
    assert not marker_b.exists()
    assert restic_log(tmp_path).count("\tbackup\t") == 2


@pytest.mark.integration
@pytest.mark.parametrize(
    "restic_mode",
    ["invalid-json", "missing-id", "empty-id", "unsafe-id"],
)
def test_invalid_restic_repository_identity_fails_before_backup(
    tmp_path: Path,
    restic_mode: str,
):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")

    result = run_remote(script, "upload", restic_mode=restic_mode)

    assert result.returncode != 0
    assert "Restic repository config" in result.stderr
    assert "\tbackup\t" not in restic_log(tmp_path)
    assert not list((tmp_path / "state/uploaded").iterdir())


@pytest.mark.integration
def test_overlap_lock_skips_cleanly_without_overwriting_metrics(tmp_path: Path):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")
    metrics_file = tmp_path / "textfile/postgres_logical_backup_remote.prom"
    environment = os.environ.copy()
    environment.update(
        {
            "FAKE_RESTIC_LOG": str(tmp_path / "restic.log"),
            "FAKE_RESTIC_MODE": "sleep",
        }
    )
    first = subprocess.Popen(
        [str(script), "upload"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    try:
        for _ in range(100):
            if "\tbackup\t" in restic_log(tmp_path):
                break
            if first.poll() is not None:
                break
            time.sleep(0.02)
        metrics_before_overlap = metrics_file.read_text()
        overlap = run_remote(script, "upload")
        metrics_after_overlap = metrics_file.read_text()
        first_stdout, first_stderr = first.communicate(timeout=10)
    finally:
        if first.poll() is None:
            first.terminate()
            first.wait(timeout=5)

    assert first.returncode == 0, first_stdout + first_stderr
    assert overlap.returncode == 0, overlap.stdout + overlap.stderr
    assert "POSTGRES_BACKUP_REMOTE_RESULT=SKIPPED_OVERLAP" in overlap.stdout
    assert metrics_after_overlap == metrics_before_overlap
    assert restic_log(tmp_path).count("\tbackup\t") == 1


@pytest.mark.integration
@pytest.mark.parametrize(
    ("restic_mode", "expected_message"),
    [
        ("missing", "is not initialized; run the explicit init action"),
        ("wrong-password", "rejected its password"),
        ("backend-fail", "repository/backend access failed with exit code 20"),
    ],
)
def test_upload_probe_failures_never_initialize_or_upload(
    tmp_path: Path,
    restic_mode: str,
    expected_message: str,
):
    script = render_remote_runner(tmp_path)
    make_completed_backup(tmp_path, "20260811T030412Z")

    result = run_remote(script, "upload", restic_mode=restic_mode)
    log = restic_log(tmp_path)

    assert result.returncode != 0
    assert expected_message in result.stderr
    assert "\tcat\tconfig" in log
    assert "\tinit" not in log
    assert "\tbackup" not in log


@pytest.mark.integration
def test_repository_initialization_only_initializes_precisely_missing_repository(tmp_path: Path):
    script = render_remote_runner(tmp_path)

    initialized = run_remote(script, "init", restic_mode="missing")
    assert initialized.returncode == 0, initialized.stdout + initialized.stderr
    assert "POSTGRES_BACKUP_REMOTE_RESULT=INITIALIZED" in initialized.stdout
    assert "\tcat\tconfig" in restic_log(tmp_path)
    assert "\tinit" in restic_log(tmp_path)

    (tmp_path / "restic.log").write_text("")
    existing = run_remote(script, "init")
    assert existing.returncode == 0, existing.stdout + existing.stderr
    assert "POSTGRES_BACKUP_REMOTE_RESULT=ALREADY_INITIALIZED" in existing.stdout
    assert "\tcat\tconfig" in restic_log(tmp_path)
    assert "\tinit" not in restic_log(tmp_path)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("restic_mode", "expected_message"),
    [
        ("wrong-password", "rejected its password; refusing initialization"),
        ("backend-fail", "repository/backend access failed with exit code 20; refusing initialization"),
    ],
)
def test_explicit_init_refuses_wrong_password_and_backend_failures(
    tmp_path: Path,
    restic_mode: str,
    expected_message: str,
):
    script = render_remote_runner(tmp_path)

    result = run_remote(script, "init", restic_mode=restic_mode)
    log = restic_log(tmp_path)

    assert result.returncode != 0
    assert expected_message in result.stderr
    assert "\tcat\tconfig" in log
    assert "\tinit" not in log


@pytest.mark.integration
def test_explicit_init_failure_is_loud_after_missing_repository_probe(tmp_path: Path):
    script = render_remote_runner(tmp_path)

    result = run_remote(script, "init", restic_mode="missing-init-fail")
    log = restic_log(tmp_path)

    assert result.returncode != 0
    assert "\tcat\tconfig" in log
    assert "\tinit" in log


@pytest.mark.integration
@pytest.mark.parametrize(
    ("restic_mode", "expected_message"),
    [
        ("missing", "is not initialized; run the explicit init action"),
        ("wrong-password", "rejected its password"),
        ("backend-fail", "repository/backend access failed with exit code 20"),
    ],
)
def test_maintenance_probe_failures_never_initialize_or_forget(
    tmp_path: Path,
    restic_mode: str,
    expected_message: str,
):
    script = render_remote_runner(tmp_path)

    result = run_remote(script, "maintenance", restic_mode=restic_mode)
    log = restic_log(tmp_path)

    assert result.returncode != 0
    assert expected_message in result.stderr
    assert "\tcat\tconfig" in log
    assert "\tinit" not in log
    assert "\tforget" not in log


@pytest.mark.integration
def test_maintenance_is_scoped_and_uses_configured_retention_without_upload(tmp_path: Path):
    script = render_remote_runner(tmp_path)

    result = run_remote(script, "maintenance")
    log = restic_log(tmp_path)
    forget = next(line for line in log.splitlines() if "\tforget\t" in line)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "--prune" in forget
    assert "--host\tpg-cluster" in forget
    assert "--tag\tpostgres-logical-backup,cluster=pg-cluster" in forget
    assert "--group-by\thost" in forget
    assert "--keep-daily\t14" in forget
    assert "--keep-weekly\t8" in forget
    assert "--keep-monthly\t12" in forget
    assert "\tbackup\t" not in log
    assert "\tinit" not in log


@pytest.mark.integration
def test_maintenance_failure_is_loud(tmp_path: Path):
    script = render_remote_runner(tmp_path)

    result = run_remote(script, "maintenance", restic_mode="maintenance-fail")

    assert result.returncode != 0
    assert "maintenance operation failed" in result.stderr


@pytest.mark.integration
def test_additional_restic_options_are_rendered_as_array_arguments(tmp_path: Path):
    script = render_remote_runner(tmp_path, options=["--option", "sftp.command=ssh -i /protected/key"])

    result = run_remote(script, "init")
    first_call = restic_log(tmp_path).splitlines()[0]

    assert result.returncode == 0, result.stdout + result.stderr
    assert "--option\tsftp.command=ssh -i /protected/key\t--retry-lock\t10m\tcat\tconfig" in first_call
    assert "eval" not in script.read_text()


@pytest.mark.integration
def test_retry_lock_reaches_probe_backup_and_maintenance(tmp_path: Path):
    script = render_remote_runner(tmp_path, retry_lock="10m")
    make_completed_backup(tmp_path, "20260811T030412Z")

    upload = run_remote(script, "upload")
    assert upload.returncode == 0, upload.stdout + upload.stderr
    upload_calls = restic_log(tmp_path).splitlines()
    assert any("--retry-lock\t10m\tcat\tconfig" in call for call in upload_calls)
    assert any("--retry-lock\t10m\tbackup" in call for call in upload_calls)

    (tmp_path / "restic.log").write_text("")
    maintenance = run_remote(script, "maintenance")
    assert maintenance.returncode == 0, maintenance.stdout + maintenance.stderr
    maintenance_calls = restic_log(tmp_path).splitlines()
    assert any("--retry-lock\t10m\tcat\tconfig" in call for call in maintenance_calls)
    assert any("--retry-lock\t10m\tforget" in call for call in maintenance_calls)


def test_remote_runner_uses_atomic_metrics_and_state_without_touching_local_backups():
    source = REMOTE_RUNNER_TEMPLATE_PATH.read_text()
    upload_function = source.split("upload_backups()", maxsplit=1)[1].split("maintain_repository()", maxsplit=1)[0]

    assert 'mktemp "${METRICS_FILE}.tmp.XXXXXX"' in source
    assert 'mv -f -- "$metrics_tmp" "$METRICS_FILE"' in source
    assert 'mktemp "$REPOSITORY_UPLOADED_DIR/.${backup_id}.XXXXXX"' in source
    assert 'mv -f -- "$MARKER_TMP" "$marker"' in source
    assert "rm -rf" not in source
    assert "run_restic init" not in upload_function


@pytest.mark.integration
def test_remote_systemd_units_pass_systemd_analyze_verify(tmp_path: Path):
    if shutil.which("systemd-analyze") is None:
        pytest.skip("systemd-analyze is unavailable")
    runner = tmp_path / "postgres-logical-backup-remote"
    runner.write_text("#!/bin/sh\nexit 0\n")
    runner.chmod(0o755)
    job = {
        "name": "postgres-logical-backup-remote",
        "description": "Upload completed PostgreSQL logical backups to Restic",
        "service": {
            "type": "oneshot",
            "exec_start": f"{runner} upload",
            "user": "root",
            "group": "root",
            "working_directory": str(tmp_path),
            "wants": ["network-online.target"],
            "after": ["network-online.target"],
            "nice": 10,
            "io_scheduling_class": "best-effort",
            "io_scheduling_priority": 7,
        },
        "timer": {
            "on_calendar": "*-*-* 04:00:00",
            "randomized_delay_sec": "30m",
            "persistent": True,
        },
        "enabled": False,
    }
    service_path = tmp_path / "postgres-logical-backup-remote.service"
    timer_path = tmp_path / "postgres-logical-backup-remote.timer"
    service_path.write_text(render_jinja(SYSTEMD_SERVICE_TEMPLATE, systemd_jobs_job=job))
    timer_path.write_text(render_jinja(SYSTEMD_TIMER_TEMPLATE, systemd_jobs_job=job))

    result = subprocess.run(
        ["systemd-analyze", "verify", str(service_path), str(timer_path)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Wants=network-online.target" in service_path.read_text()
    assert "After=network-online.target" in service_path.read_text()


@pytest.mark.integration
def test_rendered_remote_runner_passes_bash_syntax(tmp_path: Path):
    script = render_remote_runner(tmp_path)

    result = subprocess.run(["bash", "-n", str(script)], check=False, capture_output=True, text=True)

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is unavailable")
def test_rendered_remote_runner_passes_shellcheck(tmp_path: Path):
    script = render_remote_runner(tmp_path)

    result = subprocess.run(["shellcheck", str(script)], check=False, capture_output=True, text=True)

    assert result.returncode == 0, result.stdout + result.stderr
