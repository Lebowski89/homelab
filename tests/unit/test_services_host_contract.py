from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined, meta
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_DIR = REPO_ROOT / "ansible/group_vars/all/services"
SERVICE_HOST_VARS = REPO_ROOT / "ansible/group_vars/all/services.yml"
HOST_CONTRACT_TASKS = REPO_ROOT / "ansible/tasks/services_host_contract.yml"
FILTER_PLUGINS_PATH = REPO_ROOT / "ansible/filter_plugins"
PLAYBOOK_PATH = REPO_ROOT / "ansible/playbook.yml"
DOCKER_DISPATCH_PATH = REPO_ROOT / "ansible/tasks/service_catalog_dispatch_docker.yml"
PODMAN_DISPATCH_PATH = REPO_ROOT / "ansible/tasks/service_catalog_dispatch_podman.yml"
CATALOG_FILTER_PATH = REPO_ROOT / "ansible/filter_plugins/service_catalog.py"
DOCKER_INIT_PATH = REPO_ROOT / "ansible/roles/docker_services/tasks/sub_tasks/init.yml"
COMMON_VALIDATE_PATH = REPO_ROOT / "ansible/roles/service_common/tasks/validate.yml"
POSTGRES_ROLE_PATH = REPO_ROOT / "ansible/roles/postgres"

LEGACY_SERVICE_HOST_VARIABLES = {
    "docker_services_primary_manager",
    "docker_services_plex_host",
    "docker_services_unraid_host",
    "docker_services_log_root",
}
SWARM_HOST_CONSTRAINTS = {
    "node.labels.docker_services_host == docker_services_primary_manager",
    "node.labels.docker_services_host == docker_services_plex_host",
    "node.labels.docker_services_host == docker_services_unraid_host",
}
DOCKER_SERVICES_VARIABLE_PATTERN = re.compile(r"\bdocker_services_[a-z0-9_]+\b")


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SERVICE_CATALOG = load_module(CATALOG_FILTER_PATH, "services_host_contract_catalog")


def load_services():
    services = {}
    for path in sorted((*SERVICES_DIR.glob("*.yml"), *SERVICES_DIR.glob("*.yaml"))):
        services.update(yaml.safe_load(path.read_text()) or {})
    return services


def task_named(tasks, name: str):
    return next(task for task in tasks if task.get("name") == name)


def scalar_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from scalar_strings(key)
            yield from scalar_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from scalar_strings(item)


def render(value, **variables):
    return NativeEnvironment(undefined=StrictUndefined).from_string(value).render(**variables)


def write_inventory(
    path: Path,
    *,
    controllers: list[str],
    storage_hosts: list[str],
    topology: dict[str, object] | None = None,
    include_legacy_storage_group: bool = True,
):
    all_hosts = [*controllers, *storage_hosts, "plex"]
    if topology is None:
        topology = {
            "services_public_zone": "public.example",
            "services_internal_zone": "private.example.internal",
            "services_lan_cidr": "192.0.2.0/24",
            "services_private_https_port": 9443,
        }
    children = {
        "tags_service_controller": {"hosts": {host: {} for host in controllers}},
    }
    if include_legacy_storage_group:
        children["device_roles_storage"] = {"hosts": {host: {} for host in storage_hosts}}
    inventory = {
        "all": {
            "vars": topology,
            "children": children,
            "hosts": {host: {} for host in all_hosts},
        }
    }
    path.write_text(yaml.safe_dump(inventory, sort_keys=False))


def run_host_contract(
    tmp_path: Path,
    *,
    controllers: list[str],
    storage_hosts: list[str],
    plex_host: str = "plex",
    play_hosts: str = "all",
    topology: dict[str, object] | None = None,
    include_legacy_storage_group: bool = True,
):
    inventory = tmp_path / "inventory.yml"
    playbook = tmp_path / "host-contract.yml"
    write_inventory(
        inventory,
        controllers=controllers,
        storage_hosts=storage_hosts,
        topology=topology,
        include_legacy_storage_group=include_legacy_storage_group,
    )
    expected_legacy = storage_hosts[0] if len(storage_hosts) == 1 else ""
    playbook.write_text(
        f"""---
- name: Exercise runtime-neutral service host contract
  hosts: {play_hosts}
  connection: local
  gather_facts: false
  vars:
    services_controller_inventory_group: tags_service_controller
    services_storage_inventory_group: tags_service_controller
    services_legacy_worker_inventory_group: device_roles_storage
    services_plex_host: {plex_host}
    services_log_root: /var/log/skynet
  tasks:
    - name: Validate service host contract
      ansible.builtin.include_tasks:
        file: {HOST_CONTRACT_TASKS}

    - name: Confirm canonical and compatibility values
      ansible.builtin.assert:
        that:
          - services_controller_host == 'controller'
          - services_storage_host == 'controller'
          - services_legacy_worker_host == {expected_legacy!r}
          - docker_services_primary_manager == services_controller_host
"""
    )
    environment = os.environ.copy()
    environment.update(
        {
            "ANSIBLE_CONFIG": str(REPO_ROOT / "ansible/ansible.cfg"),
            "ANSIBLE_FILTER_PLUGINS": str(FILTER_PLUGINS_PATH),
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
        }
    )
    return subprocess.run(
        [str(Path(sys.executable).with_name("ansible-playbook")), "-i", str(inventory), str(playbook), "--check"],
        cwd=REPO_ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def test_repository_service_host_contract_uses_real_netbox_groups_and_explicit_plex_limit():
    variables = yaml.safe_load(SERVICE_HOST_VARS.read_text())
    inventory = yaml.safe_load((REPO_ROOT / "ansible/netbox.yml.sample").read_text())
    netbox_locals = (REPO_ROOT / "terraform/netbox/locals.tf").read_text()

    group_expression = variables.pop("services_controller_inventory_group")
    for groups, expected in (
        ({"tags_ansible_manager": ["mgt"], "tags_workstation": ["blacktop", "second"]}, "tags_service_controller"),
        ({"tags_service_controller": ["mgt"], "tags_workstation": ["blacktop", "second"]}, "tags_service_controller"),
        ({"tags_service_controller": [], "tags_ansible_manager": ["mgt"]}, "tags_service_controller"),
    ):
        assert NativeEnvironment().from_string(group_expression).render(groups=groups) == expected
    host_contract = {
        "services_storage_inventory_group": "tags_service_controller",
        "services_legacy_worker_inventory_group": "device_roles_storage",
        "services_plex_host": "plex",
        "services_log_root": "/var/log/skynet",
        "podman_shared_network_name": "mgt-services",
    }
    assert {name: variables[name] for name in host_contract} == host_contract
    assert set(inventory["group_by"]) >= {"device_roles", "tags"}
    assert 'slug        = "service_controller"' in netbox_locals
    assert 'slug      = "storage"' in netbox_locals
    assert "services_plex_host: plex" in SERVICE_HOST_VARS.read_text()

    assert inventory["config_context"] is True
    assert not inventory.get("flatten_config_context", False)
    assert (
        inventory["compose"]
        | {
            "services_public_zone": "config_context['services']['public_zone']",
            "services_internal_zone": "config_context['services']['internal_zone']",
            "services_lan_cidr": "config_context['services']['lan_cidr']",
            "services_private_https_port": "config_context['services']['private_https_port']",
        }
        == inventory["compose"]
    )


@pytest.mark.integration
def test_limited_update_preflight_resolves_application_timezone_without_controller_facts(tmp_path):
    source = REPO_ROOT / "ansible"
    play = next(play for play in yaml.safe_load((source / "playbook.yml").read_text()) if play.get("name") == "Deploy homelab services")
    (tmp_path / "tasks").symlink_to(source / "tasks", target_is_directory=True)
    group_vars = tmp_path / "group_vars/all"
    catalog = group_vars / "services"
    catalog.mkdir(parents=True)
    for name in ("services.yml", "timezone.yml"):
        (group_vars / name).symlink_to(source / "group_vars/all" / name)
    service = yaml.safe_load((source / "group_vars/all/services/qbittorrent.yml").read_text())
    (catalog / "qbittorrent.yml").write_text(yaml.safe_dump(service))
    control_service = {
        "runtime": "podman",
        "image": "registry.example.invalid/control:1",
        "deploy": {"hosts": "controller"},
    }
    (catalog / "control.yml").write_text(yaml.safe_dump({"control_service": control_service}))
    inventory = tmp_path / "inventory.yml"
    write_inventory(inventory, controllers=["controller"], storage_hosts=["rocky"])
    recipe = tmp_path / "preflight.yml"
    first = next(i for i, task in enumerate(play["tasks"]) if task["name"] == "Resolve runtime-neutral service controller host")
    last = next(i for i, task in enumerate(play["tasks"]) if task["name"] == "Assert selected service processing list was built")
    play.update(
        hosts="all",
        connection="local",
        become=False,
        vars={"docker_services_run_all": True},
        tasks=play["tasks"][first : last + 1]
        + [
            {
                "ansible.builtin.assert": {
                    "that": [
                        "ansible_play_hosts_all == ['rocky']",
                        "services_controller_host == 'controller'",
                        "service_catalog_controller_host == 'controller'",
                        "service_catalog_selected | map(attribute='name') | list == ['qbittorrent']",
                        "hostvars['controller'].ansible_facts | length == 0",
                        "svcfiles.qbittorrent.environment.TZ == 'Australia/Melbourne'",
                    ]
                },
                "tags": ["update"],
            }
        ],
    )
    recipe.write_text(yaml.safe_dump([play]))
    env = {
        **os.environ,
        "ANSIBLE_CONFIG": str(source / "ansible.cfg"),
        "ANSIBLE_FILTER_PLUGINS": str(FILTER_PLUGINS_PATH),
        "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
    }
    result = subprocess.run(
        [
            str(Path(sys.executable).with_name("ansible-playbook")),
            "-i",
            str(inventory),
            str(recipe),
            "--check",
            "--limit",
            "rocky",
            "--tags",
            "update",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("controller", ["rocky", "controller", "manager"])
def test_opentofu_primary_manager_follows_discovered_controller(controller):
    group_vars = yaml.safe_load((REPO_ROOT / "ansible/group_vars/all/opentofu.yml").read_text())
    role_defaults = yaml.safe_load((REPO_ROOT / "ansible/roles/opentofu/defaults/main.yml").read_text())
    environment = NativeEnvironment(undefined=StrictUndefined)
    manager = environment.from_string(group_vars["opentofu_primary_manager"]).render(services_controller_host=controller)
    canonical = environment.from_string(role_defaults["opentofu_controller_host"]).render(
        opentofu_primary_manager=manager, services_controller_host=controller
    )
    assert manager == controller
    assert canonical == controller
    assert group_vars["opentofu_pve_host"] == "pve1"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("run_tags", "expected_controller"),
    [
        ("node_exporter,opentofu_pve_user", "controller"),
        ("node_exporter", None),
    ],
)
def test_mixed_native_and_opentofu_selection_resolves_canonical_controller(tmp_path, run_tags, expected_controller):
    source = REPO_ROOT / "ansible"
    play = next(play for play in yaml.safe_load((source / "playbook.yml").read_text()) if play.get("name") == "Deploy homelab services")
    defaults_task = next(
        index
        for index, task in enumerate(play["pre_tasks"])
        if task.get("name") == "Include runtime-neutral container host default normalization"
    )
    pre_tasks = play["pre_tasks"][: defaults_task + 1]
    group_vars = tmp_path / "group_vars/all"
    group_vars.mkdir(parents=True)
    for source_path in (
        source / "group_vars/all/services",
        source / "group_vars/all/services.yml",
        source / "group_vars/all/timezone.yml",
        source / "group_vars/all/opentofu.yml",
    ):
        (group_vars / source_path.name).symlink_to(source_path, target_is_directory=source_path.is_dir())
    (tmp_path / "tasks").symlink_to(source / "tasks", target_is_directory=True)
    inventory_vars = {
        "ansible_connection": "local",
        "ansible_python_interpreter": sys.executable,
    }
    if expected_controller is not None:
        inventory_vars.update(
            {
                "services_public_zone": "public.example",
                "services_internal_zone": "private.example.internal",
                "services_lan_cidr": "192.0.2.0/24",
                "services_private_https_port": 9443,
            }
        )
    inventory = {
        "all": {
            "vars": inventory_vars,
            "children": {
                "tags_service_controller": {"hosts": {"controller": {"local_ip": "192.0.2.40"}}},
                "device_roles_storage": {"hosts": {"storage": {"local_ip": "192.0.2.41"}}},
            },
            "hosts": {"plex": {"local_ip": "192.0.2.42"}},
        }
    }
    inventory_path = tmp_path / "inventory.yml"
    inventory_path.write_text(yaml.safe_dump(inventory))
    assertion = (
        "services_controller_host == 'controller' and opentofu_primary_manager == 'controller'"
        if expected_controller
        else "services_controller_host is undefined"
    )
    recipe = tmp_path / "recipe.yml"
    recipe.write_text(
        yaml.safe_dump(
            [
                {
                    "name": "Exercise selection preflight",
                    "hosts": "all",
                    "become": False,
                    "gather_facts": False,
                    "pre_tasks": pre_tasks,
                    "tasks": [
                        {
                            "name": "Assert controller resolution behavior",
                            "tags": "always",
                            "ansible.builtin.assert": {"that": [assertion]},
                        }
                    ],
                }
            ],
            sort_keys=False,
        )
    )
    environment = {
        **os.environ,
        "ANSIBLE_CONFIG": str(source / "ansible.cfg"),
        "ANSIBLE_FILTER_PLUGINS": str(FILTER_PLUGINS_PATH),
        "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
    }
    result = subprocess.run(
        [
            str(Path(sys.executable).with_name("ansible-playbook")),
            "-i",
            str(inventory_path),
            str(recipe),
            "--check",
            "--tags",
            run_tags,
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_opentofu_pve_user_assertions_accept_canonical_controller_without_legacy_alias():
    tasks = yaml.safe_load((REPO_ROOT / "ansible/roles/opentofu/tasks/sub_tasks/pve_user.yml").read_text())
    assertion = next(task for task in tasks if task.get("name") == "Assert required OpenTofu Proxmox user vars are defined")
    expressions = assertion["ansible.builtin.assert"]["that"]
    assert "opentofu_primary_manager is defined" not in expressions
    context = {
        "opentofu_controller_host": "rocky",
        "opentofu_pve_host": "pve1",
        "hostvars": {
            "pve1": {
                "opentofu_api_user": "terraform@pve",
                "opentofu_api_token_name": "terraform-token",
                "proxmox_api_bootstrap_user": "root@pam",
                "proxmox_api_bootstrap_password": "fixture-only-password",
            }
        },
    }
    environment = NativeEnvironment(undefined=StrictUndefined)
    assert all(environment.compile_expression(expression)(**context) is True for expression in expressions)


def test_opentofu_role_provisions_managed_proxmox_dependencies_for_delegated_python():
    role = REPO_ROOT / "ansible/roles/opentofu"
    defaults = yaml.safe_load((role / "defaults/main.yml").read_text())
    pve_tasks = yaml.safe_load((role / "tasks/sub_tasks/pve_user.yml").read_text())
    tasks = yaml.safe_load((role / "tasks/sub_tasks/proxmox_python.yml").read_text())
    pve_names = [task["name"] for task in pve_tasks]
    general_include = next(
        task for task in pve_tasks if task["name"] == "Prepare managed Proxmox Python environment for Proxmox API access"
    )
    molecule_dependency_include = next(
        task for task in pve_tasks if task["name"] == "Prepare managed Proxmox Python environment for Molecule permissions"
    )
    molecule_include = next(task for task in pve_tasks if task["name"] == "Reconcile declared permissions for existing Molecule tokens")
    manage = next(task for task in pve_tasks if task["name"] == "Manage Proxmox OpenTofu API objects")
    assert general_include["ansible.builtin.include_tasks"]["file"] == "proxmox_python.yml"
    assert general_include["tags"] == ["opentofu", "opentofu_pve_user"]
    assert general_include["ansible.builtin.include_tasks"]["apply"]["tags"] == ["opentofu", "opentofu_pve_user"]
    assert molecule_dependency_include["ansible.builtin.include_tasks"]["file"] == "proxmox_python.yml"
    assert molecule_dependency_include["tags"] == ["opentofu_molecule_permissions"]
    assert molecule_dependency_include["ansible.builtin.include_tasks"]["apply"]["tags"] == ["opentofu_molecule_permissions"]
    assert molecule_dependency_include["when"] == [
        "opentofu_pve_molecule_permissions_enabled | default(false)",
        "opentofu_proxmox_python is not defined",
    ]
    assert (
        pve_names.index(general_include["name"])
        < pve_names.index(molecule_dependency_include["name"])
        < pve_names.index(molecule_include["name"])
    )
    assert not any("proxmox_python" in str(task.get("ansible.builtin.command", "")) for task in pve_tasks)
    assert molecule_include["vars"]["ansible_python_interpreter"] == "{{ opentofu_proxmox_python }}"
    assert manage["vars"]["ansible_python_interpreter"] == "{{ opentofu_proxmox_python }}"

    names = [task["name"] for task in tasks]
    probe_name = "Detect Proxmox Python dependencies in the controller interpreter"
    managed_probe_name = "Detect Proxmox Python dependencies in the managed virtualenv"
    create_name = "Create managed Proxmox client virtualenv"
    pip_name = "Install pinned Proxmox client dependencies into managed virtualenv"
    verify_name = "Verify managed Proxmox client dependencies import"
    select_name = "Select the Proxmox module controller interpreter"
    assert names.index(probe_name) < names.index(managed_probe_name) < names.index(create_name) < names.index(pip_name)
    assert names.index(pip_name) < names.index(verify_name) < names.index(select_name)
    probe = next(task for task in tasks if task["name"] == probe_name)
    assert probe["delegate_to"] == "{{ opentofu_controller_host }}"
    assert probe["check_mode"] is False and probe["changed_when"] is False and probe["failed_when"] is False
    assert probe["ansible.builtin.command"]["argv"] == [
        "{{ hostvars[opentofu_controller_host].ansible_python_interpreter | default('/usr/bin/python3') }}",
        "-c",
        "import proxmoxer, requests",
    ]
    managed_probe = next(task for task in tasks if task["name"] == managed_probe_name)
    assert managed_probe["when"] == [
        "not (opentofu_proxmox_system_healthy | bool)",
        "opentofu_proxmox_managed_stat.stat.exists | default(false)",
    ]
    assert managed_probe["check_mode"] is False and managed_probe["failed_when"] is False and managed_probe["changed_when"] is False
    assert managed_probe["ansible.builtin.command"]["argv"] == [
        "{{ opentofu_proxmox_venv_python }}",
        "-c",
        "import proxmoxer, requests",
    ]
    check_guard = next(task for task in tasks if task["name"] == "Reject missing Proxmox Python dependencies in check mode")
    assert check_guard["when"] == [
        "opentofu_proxmox_needs_provisioning | bool",
        "ansible_check_mode | bool",
    ]
    assert "ansible.builtin.fail" in check_guard
    assert "managed virtualenv interpreter" in check_guard["ansible.builtin.fail"]["msg"]
    create = next(task for task in tasks if task["name"] == create_name)
    assert create["ansible.builtin.command"]["argv"] == [
        "{{ hostvars[opentofu_controller_host].ansible_python_interpreter | default('/usr/bin/python3') }}",
        "-m",
        "venv",
        "{{ opentofu_proxmox_venv_path }}",
    ]
    assert create["ansible.builtin.command"]["creates"] == "{{ opentofu_proxmox_venv_python }}"
    assert create["when"] == ["opentofu_proxmox_needs_provisioning | bool", "not (ansible_check_mode | bool)"]
    pip_task = next(task for task in tasks if task["name"] == pip_name)
    assert pip_task["ansible.builtin.pip"] == {
        "name": "{{ opentofu_proxmox_python_packages }}",
        "state": "present",
        "virtualenv": "{{ opentofu_proxmox_venv_path }}",
    }
    assert pip_task["when"] == ["opentofu_proxmox_needs_provisioning | bool", "not (ansible_check_mode | bool)"]
    verify = next(task for task in tasks if task["name"] == verify_name)
    assert verify["ansible.builtin.command"]["argv"] == [
        "{{ opentofu_proxmox_venv_python }}",
        "-c",
        "import proxmoxer, requests",
    ]
    assert verify["changed_when"] is False
    assert verify["when"] == ["opentofu_proxmox_needs_provisioning | bool", "not (ansible_check_mode | bool)"]
    select = next(task for task in tasks if task["name"] == select_name)
    interpreter_expression = select["ansible.builtin.set_fact"]["opentofu_proxmox_python"]
    environment = NativeEnvironment(undefined=StrictUndefined)
    environment.filters["bool"] = lambda value: (
        value if isinstance(value, bool) else str(value).strip().lower() in {"true", "yes", "on", "1"}
    )
    base = {
        "hostvars": {"rocky": {"ansible_python_interpreter": "/usr/bin/python3"}},
        "opentofu_controller_host": "rocky",
        "opentofu_proxmox_venv_python": defaults["opentofu_proxmox_venv_path"] + "/bin/python",
    }
    assert environment.from_string(interpreter_expression).render(**base, opentofu_proxmox_system_healthy=True) == "/usr/bin/python3"
    assert (
        environment.from_string(interpreter_expression).render(**base, opentofu_proxmox_system_healthy=False)
        == defaults["opentofu_proxmox_venv_path"] + "/bin/python"
    )
    health = next(task for task in tasks if task["name"] == "Determine whether managed Proxmox dependency provisioning is required")
    managed_healthy_expression = health["ansible.builtin.set_fact"]["opentofu_proxmox_managed_healthy"]
    needs_expression = health["ansible.builtin.set_fact"]["opentofu_proxmox_needs_provisioning"]
    for system_healthy, managed_probe, expected_healthy, expected_needs in [
        (True, None, False, False),
        (False, {"rc": 0}, True, False),
        (False, {"rc": 1}, False, True),
        (False, None, False, True),
    ]:
        context = {
            "opentofu_proxmox_system_healthy": system_healthy,
            "opentofu_proxmox_managed_probe": managed_probe,
        }
        rendered_healthy = environment.from_string(managed_healthy_expression).render(**context)
        rendered_needs = environment.from_string(needs_expression).render(**context)
        assert (rendered_healthy | bool if isinstance(rendered_healthy, str) else rendered_healthy) is expected_healthy
        assert (rendered_needs | bool if isinstance(rendered_needs, str) else rendered_needs) is expected_needs
    requirements = (REPO_ROOT / "ansible/requirements.txt").read_text().splitlines()
    for package in defaults["opentofu_proxmox_python_packages"]:
        assert package in requirements


def test_netbox_terraform_config_context_matches_inventory_topology_contract():
    main = (REPO_ROOT / "terraform/netbox/main.tf").read_text()
    locals_source = (REPO_ROOT / "terraform/netbox/locals.tf").read_text()
    private_sample = (REPO_ROOT / "terraform/netbox/private.auto.tfvars.sample").read_text()
    variables = (REPO_ROOT / "terraform/netbox/variables.tf").read_text()
    outputs = (REPO_ROOT / "terraform/netbox/outputs.tf").read_text()

    assert 'resource "netbox_config_context" "services"' in main
    for key in ("public_zone", "internal_zone", "lan_cidr", "private_https_port"):
        assert f"{key}" in main
    assert re.search(r"lan_cidr\s+=\s+local\.lan_cidr", main)
    assert "private_https_port = local.private_https_port" in main
    assert 'variable "lan_cidr"' in variables
    lan_cidr_block = variables.split('variable "lan_cidr"', 1)[1].split('variable "private_https_port"', 1)[0]
    assert "default" not in lan_cidr_block
    assert "can(cidrnetmask(trimspace(var.lan_cidr)))" in lan_cidr_block
    assert re.search(r"lan_cidr\s+=\s+trimspace\(var\.lan_cidr\)", locals_source)
    assert "prefix      = local.lan_cidr" in locals_source
    assert re.search(r'^lan_cidr\s*=\s*"[^"]+"$', private_sample, re.MULTILINE)
    assert "192.168." + "80.0/24" not in private_sample
    assert 'variable "private_https_port"' in variables
    assert 'output "private_https_port"' in outputs


def test_lan_cidr_consumers_use_the_inventory_topology_variable():
    gluetun = (SERVICES_DIR / "gluetun.yml").read_text()
    qbittorrent_environment = (REPO_ROOT / "ansible/roles/service_common/templates/configs/qbittorrent/qBittorrent.env.j2").read_text()

    assert 'FIREWALL_OUTBOUND_SUBNETS: "{{ services_lan_cidr }}"' in gluetun
    assert "VPN_LAN_NETWORK={{ services_lan_cidr }}" in qbittorrent_environment


@pytest.mark.integration
def test_tracked_repository_does_not_contain_private_lan_cidr():
    private_lan_cidr = "192.168." + "80.0/24"
    result = subprocess.run(
        ["git", "grep", "-n", "-F", private_lan_cidr],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1, result.stdout
    assert result.stdout == ""


def test_existing_netbox_state_consumers_prefer_explicit_private_port_then_canonical_output():
    for root in ("seerr",):
        locals_source = (REPO_ROOT / f"terraform/{root}/locals.tf").read_text()
        variables_source = (REPO_ROOT / f"terraform/{root}/variables.tf").read_text()

        assert "outputs.private_https_port" in locals_source
        assert "coalesce(var.private_https_port, local.netbox_private_https_port, 8443)" in locals_source
        private_port_block = variables_source.split('variable "private_https_port"', 1)[1].split("variable ", 1)[0]
        assert "default     = null" in private_port_block


def test_all_real_services_use_neutral_host_variables():
    offenders = {}
    for path in sorted((*SERVICES_DIR.glob("*.yml"), *SERVICES_DIR.glob("*.yaml"))):
        source_without_swarm_label_values = path.read_text()
        for constraint in SWARM_HOST_CONSTRAINTS:
            source_without_swarm_label_values = source_without_swarm_label_values.replace(constraint, "")
        matches = sorted(variable for variable in LEGACY_SERVICE_HOST_VARIABLES if variable in source_without_swarm_label_values)
        if matches:
            offenders[path.name] = matches

    assert offenders == {}


def test_real_service_hosts_paths_and_base_target_inheritance_are_preserved():
    services = load_services()
    hostvars = {
        "mgt": {
            "local_ip": "192.0.2.10",
            "container_host_appdata_root": "/opt/appdata",
        },
        "plex": {
            "local_ip": "192.0.2.20",
            "container_host_appdata_root": "/opt/plex-appdata",
        },
        "unraid": {
            "local_ip": "192.0.2.30",
            "container_host_appdata_root": "/mnt/user/appdata",
            "container_host_data_root": "/mnt/user/data",
        },
        "rocky": {
            "local_ip": "192.0.2.40",
            "container_host_appdata_root": "/mnt/firecuda/appdata",
            "container_host_data_root": "/mnt/matrix/data",
        },
    }
    variables = {
        "services_controller_host": "mgt",
        "services_plex_host": "plex",
        "services_storage_host": "mgt",
        "services_legacy_worker_host": "unraid",
        "services_log_root": "/var/log/skynet",
        "hostvars": hostvars,
    }

    grafana = SERVICE_CATALOG.service_catalog_merge_target(services["grafana"])
    plex = SERVICE_CATALOG.service_catalog_merge_target(services["plex"])

    assert render(grafana["deploy"]["hosts"], **variables) == "mgt"
    assert render(grafana["paths"][0]["path"], **variables) == "/opt/appdata/grafana"
    assert render(plex["deploy"]["hosts"], **variables) == "plex"
    assert render(plex["paths"][0]["path"], **variables) == "/opt/plex-appdata/plex"
    storage = plex["deploy"]["execution"]["storage_mount"]
    assert render(storage["nfs_export"], **variables, plex_media_nfs_export="192.0.2.30:/mnt/user/data/media") == (
        "192.0.2.30:/mnt/user/data/media"
    )
    assert plex["volumes"]["media"]["source"] == storage["mountpoint"]

    for service_name, target_name, api_var, path_suffix in (
        ("radarr", "radarr", "radarr_api", "/radarr"),
        ("radarr", "radarr_4k", "radarr_4k_api", "/radarr-4k"),
        ("sonarr", "sonarr", "sonarr_api", "/sonarr"),
        ("sonarr", "sonarr_4k", "sonarr_4k_api", "/sonarr-4k"),
    ):
        effective = SERVICE_CATALOG.service_catalog_merge_target(services[service_name], target_name)
        declarations = [entry["var"] for entry in effective["infisical"]["secrets_map"]]

        assert effective["runtime"] == "podman"
        assert render(effective["deploy"]["hosts"], **variables) == "rocky"
        assert any(render(path["path"], **variables).endswith(path_suffix) for path in effective["paths"])
        assert declarations.count("postgres_user") == 1
        assert declarations.count("postgres_pass") == 1
        assert declarations.count(api_var) == 1


def test_adapter_aliases_flow_only_from_canonical_values_and_podman_has_no_docker_coupling():
    contract = yaml.safe_load(HOST_CONTRACT_TASKS.read_text())
    aliases = task_named(contract, "Service host contract | Publish Docker adapter compatibility alias")["ansible.builtin.set_fact"]
    docker_vars = task_named(
        yaml.safe_load(DOCKER_DISPATCH_PATH.read_text()),
        "Service catalog dispatch | Include Docker service role",
    )["vars"]
    podman_vars = task_named(
        yaml.safe_load(PODMAN_DISPATCH_PATH.read_text()),
        "Service catalog dispatch | Include Podman service role",
    )["vars"]

    assert aliases == {
        "docker_services_primary_manager": "{{ services_controller_host }}",
    }
    assert {key: docker_vars[key] for key in aliases} == aliases
    assert podman_vars["podman_services_controller_host"] == "{{ services_controller_host }}"
    assert "docker_services_primary_manager" not in (REPO_ROOT / "ansible/roles/podman_services/defaults/main.yml").read_text()
    assert not any(legacy in SERVICE_HOST_VARS.read_text() for legacy in LEGACY_SERVICE_HOST_VARIABLES)

    neutral_orchestration_paths = [
        PLAYBOOK_PATH,
        REPO_ROOT / "ansible/tasks/drift_notification_preflight.yml",
        REPO_ROOT / "ansible/tasks/service_catalog_common_preflight.yml",
        REPO_ROOT / "ansible/group_vars/all/prometheus.yml",
        REPO_ROOT / "ansible/roles/hugo/defaults/main.yml",
        REPO_ROOT / "ansible/roles/podman_services/defaults/main.yml",
    ]
    assert all(legacy not in path.read_text() for path in neutral_orchestration_paths for legacy in LEGACY_SERVICE_HOST_VARIABLES)


def test_postgres_role_has_no_docker_services_variable_dependencies():
    offenders = {}
    for path in sorted(POSTGRES_ROLE_PATH.rglob("*")):
        if path.suffix in {".yaml", ".yml"}:
            document = yaml.safe_load(path.read_text())
            dependencies = {
                match.group(0) for scalar in scalar_strings(document) for match in DOCKER_SERVICES_VARIABLE_PATTERN.finditer(scalar)
            }
        elif path.suffix == ".j2":
            parsed_template = Environment().parse(path.read_text())
            dependencies = {
                variable
                for variable in meta.find_undeclared_variables(parsed_template)
                if DOCKER_SERVICES_VARIABLE_PATTERN.fullmatch(variable)
            }
        else:
            continue

        if dependencies:
            offenders[str(path.relative_to(POSTGRES_ROLE_PATH))] = sorted(dependencies)

    assert offenders == {}


def test_host_contract_precedes_other_preparation_and_linear_dispatch_remains_explicit():
    playbook = yaml.safe_load(PLAYBOOK_PATH.read_text())
    play = next(item for item in playbook if item.get("name") == "Deploy homelab services")

    assert play["strategy"] == "linear"
    guard = play["pre_tasks"][0]
    contract = next(
        task
        for task in play["pre_tasks"]
        if task.get("ansible.builtin.include_tasks", {}).get("file") == "tasks/services_host_contract.yml"
    )
    assert guard["ansible.builtin.meta"] == "end_play"
    assert guard["tags"] == "always"
    assert "service_catalog_native_only" in contract["when"]
    assert contract["tags"] == "always"
    assert contract["ansible.builtin.include_tasks"]["apply"]["tags"] == "always"


def test_filesystem_hosts_are_validated_before_adapter_or_common_mutation():
    docker_init = yaml.safe_load(DOCKER_INIT_PATH.read_text())
    docker_validate = task_named(docker_init, "Initialize | Validate filesystem hosts")
    docker_defaults = task_named(docker_init, "Initialize | Build container host defaults")
    common_validate = task_named(
        yaml.safe_load(COMMON_VALIDATE_PATH.read_text()),
        "Service common | Validate target hosts",
    )

    assert docker_init.index(docker_validate) < docker_init.index(docker_defaults)
    assert docker_validate["loop_control"]["loop_var"] == "docker_services_fs_host"
    assert "docker_services_fs_host in hostvars" in docker_validate["ansible.builtin.assert"]["that"]
    assert "docker_services_fs_host in ansible_play_hosts_all" in docker_validate["ansible.builtin.assert"]["that"]
    assert "service_common_target_host in hostvars" in common_validate["ansible.builtin.assert"]["that"]
    assert "service_common_target_host in ansible_play_hosts_all" in common_validate["ansible.builtin.assert"]["that"]


@pytest.mark.integration
def test_singleton_group_resolution_and_aliases_succeed_with_one_host(tmp_path: Path):
    result = run_host_contract(
        tmp_path,
        controllers=["controller"],
        storage_hosts=["storage"],
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Confirm canonical and compatibility values" in result.stdout


@pytest.mark.integration
def test_canonical_inventory_hosts_need_not_be_active_play_hosts(tmp_path: Path):
    contract = yaml.safe_load(HOST_CONTRACT_TASKS.read_text())
    validation = task_named(contract, "Service host contract | Validate canonical host values")
    conditions = validation["ansible.builtin.assert"]["that"]

    for variable in ("services_controller_host", "services_storage_host", "services_plex_host"):
        assert f"{variable} in hostvars" in conditions
        assert f"{variable} in ansible_play_hosts_all" not in conditions

    result = run_host_contract(
        tmp_path,
        controllers=["controller"],
        storage_hosts=["storage"],
        play_hosts="localhost",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Confirm canonical and compatibility values" in result.stdout


@pytest.mark.integration
@pytest.mark.parametrize(
    ("controllers", "storage_hosts"),
    [
        ([], ["storage"]),
        (["controller", "controller-two"], ["storage"]),
        (["controller"], ["storage", "storage-two"]),
    ],
)
def test_singleton_group_validation_rejects_zero_or_multiple_matches(
    tmp_path: Path,
    controllers: list[str],
    storage_hosts: list[str],
):
    result = run_host_contract(tmp_path, controllers=controllers, storage_hosts=storage_hosts)
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert "require exactly one host" in output
    assert "Publish Docker adapter compatibility alias" not in output


@pytest.mark.integration
def test_active_service_storage_contract_does_not_require_retained_legacy_worker(tmp_path: Path):
    result = run_host_contract(tmp_path, controllers=["controller"], storage_hosts=[])

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Confirm canonical and compatibility values" in result.stdout


@pytest.mark.integration
def test_absent_legacy_storage_group_is_supported(tmp_path: Path):
    result = run_host_contract(
        tmp_path,
        controllers=["controller"],
        storage_hosts=[],
        include_legacy_storage_group=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Confirm canonical and compatibility values" in result.stdout


@pytest.mark.integration
def test_legacy_worker_identity_must_be_distinct_from_controller_and_plex(tmp_path: Path):
    for storage_hosts in (["controller"], ["plex"]):
        result = run_host_contract(tmp_path, controllers=["controller"], storage_hosts=storage_hosts)
        output = result.stdout + result.stderr
        assert result.returncode != 0
        assert "optional retained legacy worker host must be distinct" in output


@pytest.mark.integration
def test_canonical_host_validation_rejects_unknown_explicit_plex_before_aliases(tmp_path: Path):
    result = run_host_contract(
        tmp_path,
        controllers=["controller"],
        storage_hosts=["storage"],
        plex_host="missing-plex",
    )
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert "must be non-empty inventory hosts" in output
    assert "Publish Docker adapter compatibility alias" not in output


@pytest.mark.integration
def test_service_topology_validation_rejects_missing_or_malformed_values(tmp_path: Path):
    invalid_topologies = [
        {},
        {
            "services_public_zone": "https://public.example",
            "services_internal_zone": "private.example.internal",
            "services_lan_cidr": "192.0.2.0/24",
            "services_private_https_port": 9443,
        },
        {
            "services_public_zone": "public.example",
            "services_internal_zone": "private.example.internal/",
            "services_lan_cidr": "192.0.2.0/24",
            "services_private_https_port": 9443,
        },
        {
            "services_public_zone": "public.example",
            "services_internal_zone": "private.example.internal",
            "services_lan_cidr": "192.0.2.0/24",
            "services_private_https_port": 65536,
        },
        {
            "services_public_zone": "public.example",
            "services_internal_zone": "private.example.internal",
            "services_lan_cidr": " ",
            "services_private_https_port": 9443,
        },
    ]

    for index, topology in enumerate(invalid_topologies):
        case_path = tmp_path / f"case-{index}"
        case_path.mkdir()
        result = run_host_contract(
            case_path,
            controllers=["controller"],
            storage_hosts=["storage"],
            topology=topology,
        )
        output = result.stdout + result.stderr
        assert result.returncode != 0
        assert "Validate canonical service topology" in output
        assert "Publish Docker adapter compatibility alias" not in output


@pytest.mark.integration
@pytest.mark.parametrize("cidr", ["192.168." + "80.0/24", "10.0.0.0/8"])
def test_service_topology_validation_accepts_ipv4_cidrs(tmp_path: Path, cidr: str):
    topology = {
        "services_public_zone": "public.example",
        "services_internal_zone": "private.example.internal",
        "services_lan_cidr": cidr,
        "services_private_https_port": 9443,
    }

    result = run_host_contract(
        tmp_path,
        controllers=["controller"],
        storage_hosts=["storage"],
        topology=topology,
    )

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.integration
@pytest.mark.parametrize(
    "cidr",
    [
        "not-a-cidr",
        "192.168.1.0",
        "192.168.1.31/24",
        "999.1.1.1/24",
        "192.168.1.0/33",
        "2001:db8::/32",
    ],
)
def test_service_topology_validation_rejects_invalid_or_non_ipv4_cidrs(tmp_path: Path, cidr: str):
    topology = {
        "services_public_zone": "public.example",
        "services_internal_zone": "private.example.internal",
        "services_lan_cidr": cidr,
        "services_private_https_port": 9443,
    }

    result = run_host_contract(
        tmp_path,
        controllers=["controller"],
        storage_hosts=["storage"],
        topology=topology,
    )
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert "Validate canonical service topology" in output
    assert "Publish Docker adapter compatibility alias" not in output


def test_drift_notification_collection_tasks_are_loaded_only_on_demand():
    play = next(play for play in yaml.safe_load(PLAYBOOK_PATH.read_text()) if play["name"] == "Deploy homelab services")
    task = next(
        task for task in play["tasks"] if task.get("ansible.builtin.include_tasks", {}).get("file", "").endswith("/drift/notify_email.yml")
    )
    assert "drift" in task["tags"]
    assert set(task["tags"]) <= set(task["ansible.builtin.include_tasks"]["apply"]["tags"])


def test_plex_media_export_flows_to_volume_mount_and_start_guard():
    from jinja2 import FileSystemLoader

    host_vars = yaml.safe_load((REPO_ROOT / "ansible/host_vars/plex.yml").read_text())
    export = host_vars["plex_media_nfs_export"]
    plex = SERVICE_CATALOG.service_catalog_merge_target(load_services()["plex"])
    context = {
        "plex_media_nfs_export": export,
        "plex_render_device": host_vars["plex_render_device"],
        "services_plex_host": "plex",
        "services_internal_zone": "private.example.internal",
        "timezone": "Etc/UTC",
        "hostvars": {
            "plex": {
                "container_host_puid": "1000",
                "container_host_pgid": "1000",
                "container_host_appdata_root": "/opt/plex-appdata",
                "local_ip": "192.0.2.59",
            }
        },
    }

    def render_value(value):
        if isinstance(value, dict):
            return {key: render_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [render_value(item) for item in value]
        if isinstance(value, str) and ("{{" in value or "{%" in value):
            return NativeEnvironment(undefined=StrictUndefined).from_string(value).render(**context)
        return value

    rendered = render_value(plex)
    podman_filters = load_module(
        REPO_ROOT / "ansible/roles/podman_services/filter_plugins/podman_services.py",
        "services_host_contract_podman",
    )
    normalized = podman_filters.podman_service_normalize(rendered, "plex")
    assert normalized["execution"]["storage_mount"] == {
        "nfs_export": export,
        "mountpoint": "/mnt/plex-media",
    }
    media_mount = next(mount for mount in normalized["container"]["mounts"] if mount["target"] == "/data/media")
    assert media_mount["source"] == "/mnt/plex-media"
    assert media_mount["read_only"] is True

    environment = Environment(
        loader=FileSystemLoader(REPO_ROOT / "ansible/roles/podman_services/templates"),
        trim_blocks=True,
        lstrip_blocks=True,
        undefined=StrictUndefined,
    )
    environment.filters["podman_env_file_key"] = podman_filters.podman_env_file_key
    environment.filters["podman_env_file_value"] = podman_filters.podman_env_file_value
    quadlet = environment.get_template("container.container.j2").render(
        podman_service=normalized,
        podman_services_quadlet_dir="/etc/containers/systemd",
    )
    assert "RequiresMountsFor=/mnt/plex-media\n" in quadlet
    assert f"ExecStartPre=/usr/local/bin/skynet-require-nfs {export} /mnt/plex-media\n" in quadlet
    assert "Volume=/mnt/plex-media:/data/media:ro\n" in quadlet
