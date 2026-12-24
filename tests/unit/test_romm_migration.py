from __future__ import annotations

import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "ansible/roles/service_prepare"
SERVICE_PATH = REPO_ROOT / "ansible/group_vars/all/services/romm.yml"
STRUCTURE = {"default": "roms/{platform}/{game}", "firmware": "bios/{platform}"}


def test_romm_migration_is_tagged_and_runs_after_copies_before_deployment():
    tasks = yaml.safe_load((ROLE / "tasks/configure.yml").read_text())
    include = next(task for task in tasks if task["ansible.builtin.include_tasks"]["file"] == "applications/romm/configure.yml")
    for tags in (include["tags"], include["ansible.builtin.include_tasks"]["apply"]["tags"]):
        assert {"deploy", "update", "recreate", "bootstrap"} <= set(tags)
    assert "not ansible_check_mode" in include["when"]
    assert include["loop"] == "{{ service_prepare_context.filesystem_hosts }}"

    docker = yaml.safe_load((REPO_ROOT / "ansible/roles/docker_services/tasks/sub_tasks/prepare.yml").read_text())
    names = [task["name"] for task in docker]
    assert names.index("Prepare | Validate application settings") < names.index("Cleanup | Remove existing deployment")
    assert names.index("Prepare | Prepare shared files and integrations") < names.index("Prepare | Apply application configuration")
    grouped = yaml.safe_load((REPO_ROOT / "ansible/roles/docker_services/tasks/main.yml").read_text())
    main = [task for parent in grouped for task in parent.get("block", [parent])]
    names = [task["name"] for task in main]
    assert names.index("Docker services | Prepare service") < names.index("Docker services | Build Compose configuration")


@pytest.fixture
def local_deployment(tmp_path):
    """Execute real application validation/copy tasks with a cleanup boundary marker."""
    appdata = tmp_path / "appdata"
    config = appdata / "romm/config/config.yml"
    config.parent.mkdir(parents=True)
    renderer = NativeEnvironment(undefined=StrictUndefined)
    variables = {
        "hostvars": {
            "localhost": {
                "container_host_appdata_root": str(appdata),
                "container_host_data_root": str(tmp_path / "data"),
            },
            "rocky": {
                "container_host_appdata_root": str(appdata),
                "container_host_data_root": str(tmp_path / "data"),
                "local_ip": "192.0.2.46",
            },
        },
        "services_storage_host": "localhost",
        "timezone": "Etc/UTC",
    }
    service = yaml.safe_load(renderer.from_string(SERVICE_PATH.read_text()).render(variables))["romm"]
    seed_copy = next(copy for copy in service["copies"] if copy["src"] == "files/romm/config.yml").copy()
    cleanup_marker = tmp_path / "cleanup-reached"
    playbook = tmp_path / "migration.yml"
    prepare = yaml.safe_load((REPO_ROOT / "ansible/roles/docker_services/tasks/sub_tasks/prepare.yml").read_text())
    # This fixture tests application validation/migration around the cleanup
    # boundary. Shared database/Compose preflight is exercised through the real
    # adapter by test_service_firewall_preflight, with its remote boundaries
    # supplied there. Do not accidentally import those external operations into
    # this local file-migration fixture as the prepare pipeline grows.
    preflight_index = next(
        index for index, task in enumerate(prepare) if task["name"] == "Prepare | Complete prerequisites before interrupting the service"
    )
    cleanup_index = next(index for index, task in enumerate(prepare) if task["name"] == "Cleanup | Remove existing deployment")
    cleanup = deepcopy(prepare[cleanup_index])
    del cleanup["ansible.builtin.include_tasks"]
    cleanup["ansible.builtin.copy"] = {"dest": str(cleanup_marker), "content": "SYNTHETIC_CLEANUP_REACHED", "mode": "0600"}
    tasks = (
        prepare[:preflight_index]
        + prepare[preflight_index + 1 : cleanup_index]
        + [
            cleanup,
            {
                "ansible.builtin.include_role": {
                    "name": "service_common",
                    "tasks_from": "copies",
                    "apply": {"tags": ["deploy", "update", "recreate", "bootstrap"]},
                },
                "vars": {
                    "service_common_target_host": "localhost",
                    "service_common_copies": "{{ docker_services_svc.copies }}",
                    "service_common_host_defaults": {},
                    "service_common_default_owner": str(os.getuid()),
                    "service_common_default_group": str(os.getgid()),
                },
            },
            {
                "ansible.builtin.include_role": {"name": "service_prepare", "tasks_from": "configure"},
                "vars": {"service_prepare_context": "{{ docker_services_application_context }}"},
            },
            {
                "name": "RomM fixture | Deployment boundary",
                "ansible.builtin.debug": {"msg": "SYNTHETIC_DEPLOYMENT_REACHED"},
            },
        ]
    )
    for task in tasks:
        task.setdefault("tags", ["deploy", "update", "recreate", "bootstrap"])
    ansible_config = tmp_path / "ansible.cfg"
    # These tasks normally run inside docker_services, which registers its
    # role-local filters. Restore that discovery for this extracted task slice.
    ansible_config.write_text(
        f"[defaults]\nroles_path = {REPO_ROOT / 'ansible/roles'}\n"
        f"filter_plugins = {REPO_ROOT / 'ansible/roles/docker_services/filter_plugins'}\nstdout_callback = default\n"
    )
    environment = os.environ.copy()
    environment.update(
        {
            "ANSIBLE_CONFIG": str(ansible_config),
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
            "ANSIBLE_REMOTE_TEMP": str(tmp_path / "ansible-remote"),
        }
    )

    def run(*args, copies=None):
        operation = args[args.index("--tags") + 1] if "--tags" in args else "update"
        current_service = deepcopy(service)
        current_service["copies"] = [seed_copy] if copies is None else copies
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "vars": {
                            "ansible_python_interpreter": sys.executable,
                            "docker_services_service_name": "romm",
                            "docker_services_common_action": operation,
                            "docker_services_svc": current_service,
                            "docker_services_resolved_environment": {},
                            "docker_services_common_values": {},
                            "docker_services_secret_declarations": [],
                            "docker_services_controller_host": "localhost",
                            "docker_services_fs_hosts_effective": ["localhost"],
                            "docker_services_common_host_defaults": {},
                            "docker_services_is_deploy_host": True,
                            "docker_services_stack_name_effective": "romm",
                            "docker_services_stack_deploy_type": current_service["deploy"]["type"],
                        },
                        "tasks": tasks,
                    }
                ]
            )
        )
        result = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(playbook), *args],
            cwd=tmp_path,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return result.returncode, result.stdout + result.stderr

    return config, run, cleanup_marker


@pytest.mark.integration
@pytest.mark.parametrize(
    ("initial", "tags"),
    [
        (None, "deploy"),
        ("---\n# Previous repository seed was empty.\n", "update"),
        (
            "# Keep my settings\nscan:\n  priority:\n    metadata: [igdb, hasheous]\n"
            "filesystem:\n  custom_setting: keep\n  structure:\n    default: wrong\n    firmware: wrong\n"
            '    ps3: "roms/{platform}/{category}/{game}"\n',
            "recreate",
        ),
        (
            "filesystem:\n  roms_folder: roms\n  firmware_folder: bios\n  platform_binding: {custom: snes}\n",
            "bootstrap",
        ),
        ("filesystem:\n  roms_folder: null\n  firmware_folder: null\n", "update"),
    ],
)
def test_actual_deployment_migrates_existing_configs_and_converges(local_deployment, initial, tags):
    config, run, cleanup_marker = local_deployment
    before = (yaml.safe_load(initial) or {}) if initial is not None else {}
    if initial is not None:
        config.write_text(initial)
        # Prove retention of an existing non-default mode independently of the
        # controller's umask; a fresh seed still uses its declared 0644 mode.
        config.chmod(0o640)
    rc, output = run("--tags", tags)
    assert rc == 0, output
    assert "SYNTHETIC_DEPLOYMENT_REACHED" in output
    assert cleanup_marker.exists() is (tags == "recreate")
    deployed = yaml.safe_load(config.read_text())
    assert deployed["filesystem"]["structure"]["default"] == STRUCTURE["default"]
    assert deployed["filesystem"]["structure"]["firmware"] == STRUCTURE["firmware"]
    assert not {"roms_folder", "firmware_folder"} & deployed["filesystem"].keys()
    for key, value in before.items():
        if key != "filesystem":
            assert deployed[key] == value
    for key, value in before.get("filesystem", {}).items():
        if key not in {"structure", "roms_folder", "firmware_folder"}:
            assert deployed["filesystem"][key] == value
    for key, value in before.get("filesystem", {}).get("structure", {}).items():
        if key not in STRUCTURE:
            assert deployed["filesystem"]["structure"][key] == value
    # YAML values must survive; comment preservation depends on the YAML backend.
    assert config.stat().st_uid == os.getuid()
    assert config.stat().st_gid == os.getgid()
    assert config.stat().st_mode & 0o777 == (0o640 if initial is not None else 0o644)

    converged = config.read_bytes()
    modified = config.stat().st_mtime_ns
    rc, output = run("--tags", tags)
    assert rc == 0, output
    assert "changed=0" in output
    assert config.read_bytes() == converged
    assert config.stat().st_mtime_ns == modified


@pytest.mark.integration
def test_check_mode_does_not_edit_config(local_deployment):
    config, run, cleanup_marker = local_deployment
    original = "scan: {custom: keep}\n"
    config.write_text(original)
    rc, output = run("--check", "--tags", "update")
    assert rc == 0, output
    assert config.read_text() == original
    assert "RomM prepare | Set explicit library structure" not in output
    assert not cleanup_marker.exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("original", "error", "check_mode"),
    [
        ("scan:\n  token: SYNTHETIC_CONFIG_CANARY: invalid\n", "cannot be read or parsed as YAML", False),
        ("filesystem: [invalid\n", "cannot be read or parsed as YAML", True),
        ("[]\n", "must be a YAML mapping", False),
        ("false\n", "must be a YAML mapping", False),
        ("filesystem: []\n", "must be a YAML mapping", False),
        ("filesystem: {structure: []}\n", "must be a YAML mapping", False),
        ("filesystem: {roms_folder: my_roms}\n", "non-canonical legacy", False),
        ("filesystem: {firmware_folder: firmware}\n", "non-canonical legacy", False),
    ],
)
def test_incompatible_existing_config_fails_before_recreate_cleanup(local_deployment, original, error, check_mode):
    config, run, cleanup_marker = local_deployment
    config.write_text(original)
    permissions = config.stat()
    rc, output = run("--tags", "recreate", *(["--check"] if check_mode else []))
    assert rc != 0, output
    assert error in output
    assert config.read_text() == original
    assert not cleanup_marker.exists()
    assert "RomM prepare | Set explicit library structure" not in output
    assert "SYNTHETIC_DEPLOYMENT_REACHED" not in output
    assert "SYNTHETIC_CONFIG_CANARY" not in output
    restored = config.stat()
    assert (restored.st_uid, restored.st_gid, restored.st_mode) == (permissions.st_uid, permissions.st_gid, permissions.st_mode)
    assert restored.st_mtime_ns == permissions.st_mtime_ns


@pytest.mark.integration
@pytest.mark.parametrize("destination", [{}, {"dest": None}, {"dest": ""}, {"dest": " \t\n"}])
def test_missing_or_blank_seed_destination_fails_preflight(local_deployment, destination):
    config, run, cleanup_marker = local_deployment
    rc, output = run("--tags", "recreate", copies=[{"src": "files/romm/config.yml", **destination}])
    assert rc != 0, output
    assert "defined, non-empty destination string" in output
    assert not cleanup_marker.exists()
    assert not config.exists()
    assert "SYNTHETIC_DEPLOYMENT_REACHED" not in output
