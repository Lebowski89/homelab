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
SEED_PATH = REPO_ROOT / "ansible/roles/service_common/files/romm/config.yml"
DOCKER_PREP_PATH = REPO_ROOT / "ansible/roles/docker_services/tasks/sub_tasks/prepare.yml"
DOCKER_MAIN_PATH = REPO_ROOT / "ansible/roles/docker_services/tasks/main.yml"
PODMAN_MAIN_PATH = REPO_ROOT / "ansible/roles/podman_services/tasks/main.yml"
STRUCTURE = {"default": "roms/{platform}/{game}", "firmware": "bios/{platform}"}
CUSTOM_CONFIG = (
    "# Keep my settings\n"
    "scan:\n"
    "  priority:\n"
    "    metadata: [igdb, hasheous]\n"
    "filesystem:\n"
    "  custom_setting: keep\n"
    "  structure:\n"
    "    default: custom/{platform}/{game}\n"
    "    firmware: custom/bios/{platform}\n"
    '    ps3: "roms/{platform}/{category}/{game}"\n'
)


def iter_tasks(tasks):
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        yield task
        for section in ("block", "rescue", "always"):
            yield from iter_tasks(task.get(section))


def task_named(tasks, name):
    return next(task for task in iter_tasks(tasks) if task.get("name") == name)


def test_romm_configuration_wiring_preserves_seed_and_validates_before_cleanup():
    assert not (ROLE / "tasks/applications/romm/configure.yml").exists()

    configuration_tasks = yaml.safe_load((ROLE / "tasks/configure.yml").read_text()) or []
    includes = [
        task.get("ansible.builtin.include_tasks", {}).get("file", "")
        for task in configuration_tasks
        if isinstance(task.get("ansible.builtin.include_tasks"), dict)
    ]
    assert all("romm" not in str(path) for path in includes)

    seed = yaml.safe_load(SEED_PATH.read_text())
    assert seed["filesystem"]["structure"] == STRUCTURE

    service = yaml.safe_load(SERVICE_PATH.read_text())["romm"]
    assert service["application_prepare"]["handler"] == "romm"
    seed_copy = next(copy for copy in service["copies"] if copy["src"] == "files/romm/config.yml")
    assert seed_copy["force"] is False
    assert seed_copy["mode"] == "0644"
    assert seed_copy["wait"] is True
    assert seed_copy["wait_timeout"] == 30

    docker_prepare = yaml.safe_load(DOCKER_PREP_PATH.read_text())
    docker_prepare_names = [task["name"] for task in docker_prepare]
    assert docker_prepare_names.index("Prepare | Validate application settings") < docker_prepare_names.index(
        "Cleanup | Remove existing deployment"
    )
    assert docker_prepare_names.index("Prepare | Prepare shared files and integrations") < docker_prepare_names.index(
        "Prepare | Apply application configuration"
    )
    docker_main = yaml.safe_load(DOCKER_MAIN_PATH.read_text())
    docker_main_names = [task["name"] for task in iter_tasks(docker_main)]
    assert docker_main_names.index("Docker services | Prepare service") < docker_main_names.index(
        "Docker services | Build Compose configuration"
    )

    podman_main = yaml.safe_load(PODMAN_MAIN_PATH.read_text())
    podman_names = [task["name"] for task in iter_tasks(podman_main)]
    validation = podman_names.index("Podman services | Validate application settings")
    assert validation < podman_names.index("Podman services | Prepare execution environment")
    assert validation < podman_names.index("Podman services | Write Quadlet files")
    assert validation < podman_names.index("Podman services | Configure application")

    romm_validate = yaml.safe_load((ROLE / "tasks/applications/romm/validate.yml").read_text())
    validate_existing = next(
        task
        for task in iter_tasks(romm_validate)
        if isinstance(task.get("ansible.builtin.include_tasks"), dict)
        and task["ansible.builtin.include_tasks"]["file"] == "applications/romm/validate_existing.yml"
    )
    expected_tags = {"deploy", "update", "recreate", "bootstrap"}
    assert expected_tags <= set(validate_existing["tags"])
    assert expected_tags <= set(validate_existing["ansible.builtin.include_tasks"]["apply"]["tags"])

    existing_tasks = yaml.safe_load((ROLE / "tasks/applications/romm/validate_existing.yml").read_text())
    for task_name in (
        "RomM prepare | Read existing configuration content",
        "RomM prepare | Parse existing configuration",
        "RomM prepare | Derive value-free compatibility checks",
    ):
        task = task_named(existing_tasks, task_name)
        assert task["no_log"] is True
        assert task["diff"] is False


@pytest.fixture
def local_romm_execution(tmp_path, request):
    """Execute real RomM validation, cleanup boundary, copies, and configure tasks locally."""
    callspec = getattr(request.node, "callspec", None)
    runtime = callspec.params.get("runtime", "podman") if callspec else "podman"
    appdata = tmp_path / "appdata"
    config = appdata / "romm/config/config.yml"
    config.parent.mkdir(parents=True, exist_ok=True)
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

    if runtime == "docker":
        prepare = yaml.safe_load(DOCKER_PREP_PATH.read_text())
        preflight_index = next(
            index
            for index, task in enumerate(prepare)
            if task["name"] == "Prepare | Complete prerequisites before interrupting the service"
        )
        cleanup_index = next(index for index, task in enumerate(prepare) if task["name"] == "Cleanup | Remove existing deployment")
        cleanup = deepcopy(prepare[cleanup_index])
        del cleanup["ansible.builtin.include_tasks"]
        cleanup["ansible.builtin.copy"] = {
            "dest": str(cleanup_marker),
            "content": "SYNTHETIC_CLEANUP_REACHED",
            "mode": "0600",
        }
        prefix = prepare[:preflight_index] + prepare[preflight_index + 1 : cleanup_index] + [cleanup]
        context_var = "docker_services_application_context"
        copies_var = "{{ docker_services_svc.copies }}"
    else:
        podman_tasks = list(iter_tasks(yaml.safe_load(PODMAN_MAIN_PATH.read_text())))
        build_context = deepcopy(task_named(podman_tasks, "Podman services | Build application preparation context"))
        validate_settings = deepcopy(task_named(podman_tasks, "Podman services | Validate application settings"))
        cleanup = {
            "name": "RomM fixture | Podman cleanup boundary marker",
            "when": [
                "not ansible_check_mode",
                "podman_services_common_action == 'recreate'",
            ],
            "ansible.builtin.copy": {
                "dest": str(cleanup_marker),
                "content": "SYNTHETIC_CLEANUP_REACHED",
                "mode": "0600",
            },
            "tags": ["recreate"],
        }
        prefix = [build_context, validate_settings, cleanup]
        context_var = "podman_services_application_context"
        copies_var = "{{ podman_services_service_cfg.copies }}"

    tasks = prefix + [
        {
            "ansible.builtin.include_role": {
                "name": "service_common",
                "tasks_from": "copies",
                "apply": {"tags": ["deploy", "update", "recreate", "bootstrap"]},
            },
            "vars": {
                "service_common_target_host": "localhost",
                "service_common_copies": copies_var,
                "service_common_host_defaults": {},
                "service_common_default_owner": str(os.getuid()),
                "service_common_default_group": str(os.getgid()),
            },
        },
        {
            "ansible.builtin.include_role": {"name": "service_prepare", "tasks_from": "configure"},
            "vars": {"service_prepare_context": f"{{{{ {context_var} }}}}"},
        },
        {
            "name": "RomM fixture | Deployment boundary",
            "ansible.builtin.debug": {"msg": "SYNTHETIC_DEPLOYMENT_REACHED"},
        },
    ]
    all_operation_tags = ["deploy", "update", "recreate", "bootstrap"]
    for task in tasks:
        task.setdefault("tags", all_operation_tags)

    playbook = tmp_path / "romm.yml"
    ansible_config = tmp_path / "ansible.cfg"
    ansible_config.write_text(
        f"[defaults]\nroles_path = {REPO_ROOT / 'ansible/roles'}\n"
        f"filter_plugins = {REPO_ROOT / 'ansible/roles/docker_services/filter_plugins'}"
        f"{os.pathsep}{REPO_ROOT / 'ansible/roles/service_common/filter_plugins'}\n"
        "stdout_callback = default\n"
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
                            "podman_services_service_name": "romm",
                            "podman_services_common_action": operation,
                            "podman_services_service_cfg": current_service,
                            "podman_services_service": {
                                "name": current_service["name"],
                                "execution": current_service["deploy"]["execution"],
                                "copies": current_service["copies"],
                            },
                            "podman_services_resolved_environment": {},
                            "podman_services_common_values": {},
                            "podman_services_secret_declarations": [],
                            "podman_services_controller_host": "localhost",
                            "podman_services_common_host_defaults": {},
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
@pytest.mark.parametrize("runtime", ["podman", "docker"])
def test_fresh_romm_deployment_seeds_canonical_config_and_converges(local_romm_execution, runtime):
    config, run, cleanup_marker = local_romm_execution
    assert not config.exists()
    rc, output = run("--tags", "deploy")
    assert rc == 0, output
    assert "SYNTHETIC_DEPLOYMENT_REACHED" in output
    assert config.read_bytes() == SEED_PATH.read_bytes()
    seeded = yaml.safe_load(config.read_text())
    assert seeded["filesystem"]["structure"] == STRUCTURE
    assert config.stat().st_mode & 0o777 == 0o644
    assert not cleanup_marker.exists()

    converged = config.read_bytes()
    modified = config.stat().st_mtime_ns
    rc, output = run("--tags", "update")
    assert rc == 0, output
    assert "changed=0" in output
    assert config.read_bytes() == converged
    assert config.stat().st_mtime_ns == modified
    assert "Set explicit library structure" not in output
    assert "Include RomM configuration" not in output


@pytest.mark.integration
@pytest.mark.parametrize("runtime", ["podman", "docker"])
def test_existing_romm_config_is_preserved_without_overwrite(local_romm_execution, runtime):
    config, run, cleanup_marker = local_romm_execution
    config.write_text(CUSTOM_CONFIG)
    config.chmod(0o640)
    before = config.stat()
    original = config.read_bytes()

    rc, output = run("--tags", "update")
    assert rc == 0, output
    assert "changed=0" in output
    assert "SYNTHETIC_DEPLOYMENT_REACHED" in output
    assert not cleanup_marker.exists()
    restored = config.stat()
    assert config.read_bytes() == original
    assert restored.st_mtime_ns == before.st_mtime_ns
    assert (restored.st_uid, restored.st_gid, restored.st_mode & 0o777) == (
        before.st_uid,
        before.st_gid,
        0o640,
    )

    rc, output = run("--tags", "recreate")
    assert rc == 0, output
    assert "SYNTHETIC_DEPLOYMENT_REACHED" in output
    assert cleanup_marker.exists()
    restored = config.stat()
    assert config.read_bytes() == original
    assert restored.st_mtime_ns == before.st_mtime_ns
    assert (restored.st_uid, restored.st_gid, restored.st_mode & 0o777) == (
        before.st_uid,
        before.st_gid,
        0o640,
    )
    assert "Set explicit library structure" not in output
    assert "Include RomM configuration" not in output


@pytest.mark.integration
def test_check_mode_validates_without_seeding_or_mutating_config(local_romm_execution):
    config, run, cleanup_marker = local_romm_execution
    rc, output = run("--check", "--tags", "update")
    assert rc == 0, output
    assert not config.exists()
    assert not cleanup_marker.exists()

    config.write_text(CUSTOM_CONFIG)
    config.chmod(0o640)
    before = config.stat()
    original = config.read_bytes()
    rc, output = run("--check", "--tags", "recreate")
    assert rc == 0, output
    assert not cleanup_marker.exists()
    assert config.read_bytes() == original
    assert config.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.integration
@pytest.mark.parametrize(
    ("original", "error", "check_mode"),
    [
        ("scan:\n  token: SYNTHETIC_CONFIG_CANARY: invalid\n", "cannot be read or parsed as YAML", False),
        ("scan:\n  token: SYNTHETIC_CONFIG_CANARY: invalid\n", "cannot be read or parsed as YAML", True),
        ("---\n# Previous repository seed was empty.\n", "must be a YAML mapping", False),
        ("[]\n", "must be a YAML mapping", False),
        ("filesystem: []\n", "must be a YAML mapping", False),
        ("filesystem: {structure: []}\n", "must be a YAML mapping", False),
        ("filesystem: {roms_folder: roms}\n", "no longer automatically migrated", False),
        ("filesystem: {roms_folder: null}\n", "no longer automatically migrated", False),
        ("filesystem: {firmware_folder: bios}\n", "no longer automatically migrated", False),
    ],
)
def test_invalid_or_legacy_romm_config_fails_before_cleanup(local_romm_execution, original, error, check_mode):
    config, run, cleanup_marker = local_romm_execution
    config.write_text(original)
    permissions = config.stat()
    rc, output = run("--tags", "recreate", *(["--check"] if check_mode else []))
    assert rc != 0, output
    assert error in output
    assert config.read_text() == original
    assert not cleanup_marker.exists()
    assert "SYNTHETIC_DEPLOYMENT_REACHED" not in output
    assert "SYNTHETIC_CONFIG_CANARY" not in output
    assert "Set explicit library structure" not in output
    restored = config.stat()
    assert (restored.st_uid, restored.st_gid, restored.st_mode) == (
        permissions.st_uid,
        permissions.st_gid,
        permissions.st_mode,
    )
    assert restored.st_mtime_ns == permissions.st_mtime_ns


@pytest.mark.integration
@pytest.mark.parametrize("destination", [{}, {"dest": ""}, {"dest": " \t\n"}])
def test_missing_or_blank_seed_destination_fails_preflight(local_romm_execution, destination):
    config, run, cleanup_marker = local_romm_execution
    rc, output = run("--tags", "recreate", copies=[{"src": "files/romm/config.yml", **destination}])
    assert rc != 0, output
    assert "defined, non-empty destination string" in output
    assert not cleanup_marker.exists()
    assert not config.exists()
    assert "SYNTHETIC_DEPLOYMENT_REACHED" not in output
