from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from ast import literal_eval
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from ansible.errors import AnsibleFilterError
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
FILTER_PATH = REPO_ROOT / "ansible/filter_plugins/container_host.py"
CATALOG_PATH = REPO_ROOT / "ansible/filter_plugins/service_catalog.py"
NETBOX_INVENTORY_SAMPLE = REPO_ROOT / "ansible/netbox.yml.sample"
NETBOX_MAIN_PATH = REPO_ROOT / "terraform/netbox/main.tf"
NETBOX_LOCALS_PATH = REPO_ROOT / "terraform/netbox/locals.tf"
PLAYBOOK_PATH = REPO_ROOT / "ansible/playbook.yml"
NORMALIZE_TASKS_PATH = REPO_ROOT / "ansible/tasks/container_host_defaults.yml"
SERVICES_DIR = REPO_ROOT / "ansible/group_vars/all/services"
SERVICE_COMMON_DIR = REPO_ROOT / "ansible/roles/service_common"
SERVICE_COMMON_PATHS = REPO_ROOT / "ansible/roles/service_common/tasks/paths.yml"

REMOVED_FIELD_NAMES = {f"{'docker'}_{'host'}_{suffix}" for suffix in ("puid", "pgid", "appdata_root", "data_root")}


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


CONTAINER_HOST = load_module(FILTER_PATH, "container_host_defaults_test")
SERVICE_CATALOG = load_module(CATALOG_PATH, "container_host_catalog_test")


def render_expression(expression, **variables):
    environment = NativeEnvironment(undefined=StrictUndefined)
    return environment.from_string("{{ " + expression + " }}").render(**variables)


def render_structure(value, variables):
    if isinstance(value, dict):
        return {key: render_structure(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [render_structure(item, variables) for item in value]
    if isinstance(value, str) and ("{{" in value or "{%" in value):
        return NativeEnvironment(undefined=StrictUndefined).from_string(value).render(**variables)
    return deepcopy(value)


def hcl_block(source: str, name: str) -> str:
    match = re.search(rf"(?m)^\s*{re.escape(name)}\s*=\s*\{{", source)
    assert match is not None, name
    start = match.end() - 1
    depth = 0
    for index in range(start, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start + 1 : index]
    raise AssertionError(f"Unclosed HCL block: {name}")


def hcl_scalar(block: str, name: str):
    match = re.search(rf"(?m)^\s*{re.escape(name)}\s*=\s*([^\n]+)$", block)
    assert match is not None, name
    value = match.group(1).strip()
    if value == "null":
        return None
    return literal_eval(value)


def test_netbox_defines_canonical_container_host_fields_with_device_scope_and_validation():
    locals_source = NETBOX_LOCALS_PATH.read_text()
    main_source = NETBOX_MAIN_PATH.read_text()
    field_names = ("container_host_puid", "container_host_pgid", "container_host_appdata_root", "container_host_data_root")

    resource = main_source.split('resource "netbox_custom_field" "device" {', maxsplit=1)[1].split("\n}", maxsplit=1)[0]
    assert 'content_types = ["dcim.device"]' in resource
    for field_name in field_names:
        field = hcl_block(locals_source, field_name)
        assert hcl_scalar(field, "name") == field_name
        assert hcl_scalar(field, "type") == "text"
        if field_name in {"container_host_appdata_root", "container_host_data_root"}:
            assert hcl_scalar(field, "validation_regex") == "^/.*"


def test_netbox_container_host_defaults_allow_empty_values():
    defaults = hcl_block(NETBOX_LOCALS_PATH.read_text(), "device_custom_field_defaults")

    assert hcl_scalar(defaults, "container_host_puid") == ""
    assert hcl_scalar(defaults, "container_host_pgid") == ""
    assert hcl_scalar(defaults, "container_host_appdata_root") == ""
    assert hcl_scalar(defaults, "container_host_data_root") == ""


def test_container_host_defaults_extracts_canonical_values_without_mutating_input():
    host_variables = {
        "container_host_puid": "2000",
        "container_host_pgid": "2001",
        "container_host_appdata_root": "/srv/apps",
        "container_host_data_root": "/srv/data",
    }
    original = deepcopy(host_variables)

    assert CONTAINER_HOST.container_host_defaults(host_variables) == {
        "puid": "2000",
        "pgid": "2001",
        "appdata_root": "/srv/apps",
        "data_root": "/srv/data",
    }
    assert host_variables == original


@pytest.mark.parametrize("empty_value", [None, "", "   "])
def test_container_host_defaults_omits_missing_or_empty_canonical_values(empty_value):
    assert (
        CONTAINER_HOST.container_host_defaults(
            {
                "container_host_puid": empty_value,
                "container_host_pgid": empty_value,
                "container_host_appdata_root": empty_value,
                "container_host_data_root": empty_value,
            }
        )
        == {}
    )


def test_container_host_defaults_retains_zero_ids():
    assert CONTAINER_HOST.container_host_defaults({"container_host_puid": 0, "container_host_pgid": 0}) == {
        "puid": 0,
        "pgid": 0,
    }


def test_container_host_defaults_omits_absent_values_and_rejects_non_mapping_input():
    assert CONTAINER_HOST.container_host_defaults({}) == {}
    with pytest.raises(AnsibleFilterError, match="host variables to be a mapping"):
        CONTAINER_HOST.container_host_defaults([])


@pytest.mark.parametrize(
    ("field", "canonical"),
    [
        ("container_host_puid", "2000"),
        ("container_host_pgid", "2001"),
        ("container_host_appdata_root", "/srv/apps"),
        ("container_host_data_root", "/srv/data"),
    ],
)
def test_netbox_inventory_composition_exports_canonical_values_and_omits_absent(field, canonical):
    compose = yaml.safe_load(NETBOX_INVENTORY_SAMPLE.read_text())["compose"]
    expression = compose[field]
    omitted = object()

    canonical_result = render_expression(expression, custom_fields={field: canonical}, omit=omitted)
    assert str(canonical_result) == canonical
    assert render_expression(expression, custom_fields={field: ""}, omit=omitted) is omitted
    assert render_expression(expression, custom_fields={}, omit=omitted) is omitted
    assert expression == f"custom_fields['{field}'] | default(omit, true)"


def test_netbox_inventory_preserves_unrelated_connection_grouping_and_priority_contracts():
    inventory = yaml.safe_load(NETBOX_INVENTORY_SAMPLE.read_text())
    compose = inventory["compose"]

    assert compose["ansible_host"] == ("custom_fields['tailscale_ip'] | default(primary_ip4.address | regex_replace('/.*', ''), true)")
    assert compose["ansible_user"] == "custom_fields['ansible_user'] | default('rocky', true)"
    assert render_expression(compose["ansible_user"], custom_fields={}) == "rocky"
    assert render_expression(compose["ansible_user"], custom_fields={"ansible_user": "workstation-user"}) == "workstation-user"
    assert compose["ansible_port"] == "custom_fields['ssh_port'] | default('22', true)"
    assert compose["local_ip"] == "primary_ip4.address | regex_replace('/.*', '')"
    assert compose["keepalived_priority_dns_vip_a"] == ("custom_fields['keepalived_priority_dns_vip_a'] | default(omit, true)")
    assert compose["keepalived_priority_dns_vip_b"] == ("custom_fields['keepalived_priority_dns_vip_b'] | default(omit, true)")
    assert inventory["group_by"] == ["device_roles", "tags"]
    assert inventory["query_filters"] == [{"has_primary_ip": "true"}]
    assert inventory["interfaces"] is True
    assert inventory["virtual_chassis"] is False


def test_playbook_normalizes_host_defaults_before_materializing_container_services():
    playbook = yaml.safe_load(PLAYBOOK_PATH.read_text())
    play = next(item for item in playbook if item["name"] == "Deploy homelab services")
    host_contract = next(task for task in play["pre_tasks"] if task["name"] == "Include runtime-neutral service host contract validation")
    include = next(task for task in play["pre_tasks"] if task["name"] == "Include runtime-neutral container host default normalization")
    load_services = next(task for task in play["pre_tasks"] if "ansible.builtin.include_vars" in task)

    assert include["ansible.builtin.include_tasks"]["file"] == "tasks/container_host_defaults.yml"
    assert include["ansible.builtin.include_tasks"]["apply"]["tags"] == "always"
    assert include["tags"] == "always"
    assert play["pre_tasks"][0]["ansible.builtin.meta"] == "end_play"
    assert play["pre_tasks"].index(host_contract) < play["pre_tasks"].index(include)
    assert play["pre_tasks"].index(include) == play["pre_tasks"].index(host_contract) + 1
    assert play["pre_tasks"].index(load_services) < play["pre_tasks"].index(host_contract)
    assert include["when"] == "not (service_catalog_native_only | default(false))"
    assert host_contract["when"].startswith(include["when"])
    assert "opentofu_pve_user" in host_contract["when"]
    assert "service_catalog_native_only" in include["when"]


@pytest.mark.integration
def test_synthetic_inventory_normalizes_canonical_values_and_keeps_adapter_facts_host_local(tmp_path):
    inventory = tmp_path / "inventory.yml"
    inventory.write_text(
        """---
all:
  hosts:
    manager:
      ansible_connection: local
      container_host_puid: "2000"
      container_host_pgid: "2001"
      container_host_appdata_root: /srv/apps
      container_host_data_root: /srv/data
    storage:
      ansible_connection: local
      docker_swarm_node_labels:
        docker_services_host: fixture-storage-identity
      container_host_puid: "99"
      container_host_pgid: "100"
      container_host_appdata_root: /mnt/user/appdata
      container_host_data_root: /mnt/user/data
    storage_two:
      ansible_connection: local
      container_host_puid: "3000"
      container_host_pgid: "3001"
      container_host_appdata_root: /srv/other-apps
      container_host_data_root: /srv/other-data
"""
    )
    playbook = tmp_path / "container-host-defaults.yml"
    playbook.write_text(
        f"""---
- name: Exercise runtime-neutral container host defaults
  hosts: all
  gather_facts: false
  strategy: linear
  tasks:
    - name: Normalize each inventory host
      ansible.builtin.include_tasks: {NORMALIZE_TASKS_PATH}

    - name: Verify canonical publication and omission
      ansible.builtin.assert:
        that:
          - container_host_defaults is mapping
          - inventory_hostname != 'storage' or container_host_puid == '99'
          - inventory_hostname != 'storage' or container_host_appdata_root == '/mnt/user/appdata'
          - inventory_hostname != 'manager' or container_host_puid == '2000'
          - inventory_hostname != 'manager' or container_host_data_root == '/srv/data'

    - name: Resolve Docker defaults for the filesystem host
      when: inventory_hostname == 'manager'
      ansible.builtin.include_role:
        name: docker_services
        tasks_from: sub_tasks/init
      vars:
        docker_services_service_cfg:
          enabled: true
          image: example.invalid/app:1.0.0
          deploy:
            type: swarm
            hosts: storage
        docker_services_service_cfg_found: true
        docker_services_service_target: base
        docker_services_role_prefix: synthetic
        docker_services_common_context:
          service_name: synthetic
          runtime: docker
          dispatch_host: manager
          controller_host: manager
          lookup_values: {{}}
          resolved_environment: {{}}
          secret_declarations: []
        docker_services_primary_manager: manager
        docker_services_validate: false
        service_cfg: {{}}
        service_target: base
        role_prefix: synthetic
        service_cfg_found: true

    - name: Verify Docker used the filesystem host values
      when: inventory_hostname == 'manager'
      ansible.builtin.assert:
        that:
          - docker_services_common_host_defaults.keys() | list == ['storage']
          - docker_services_common_host_defaults.storage.puid == '99'
          - docker_services_common_host_defaults.storage.appdata_root == '/mnt/user/appdata'
          - docker_services_controller_host == 'manager'

    - name: Resolve Docker defaults for the next service
      when: inventory_hostname == 'manager'
      ansible.builtin.include_role:
        name: docker_services
        tasks_from: sub_tasks/init
      vars:
        docker_services_service_cfg:
          enabled: true
          image: example.invalid/other:1.0.0
          deploy:
            type: container
            hosts: storage_two
        docker_services_service_cfg_found: true
        docker_services_service_target: base
        docker_services_role_prefix: synthetic-other
        docker_services_common_context:
          service_name: synthetic-other
          runtime: docker
          dispatch_host: manager
          controller_host: manager
          lookup_values: {{}}
          resolved_environment: {{}}
          secret_declarations: []
        docker_services_primary_manager: manager
        docker_services_validate: false
        service_cfg: {{}}
        service_target: base
        role_prefix: synthetic-other
        service_cfg_found: true

    - name: Verify Docker reset service-specific defaults
      when: inventory_hostname == 'manager'
      ansible.builtin.assert:
        that:
          - docker_services_common_host_defaults.keys() | list == ['storage_two']
          - docker_services_common_host_defaults.storage_two.puid == '3000'
          - docker_services_stack_deploy_type == 'container'
          - docker_services_controller_host == 'manager'

    - name: Resolve Podman defaults for the same host
      when: inventory_hostname == 'storage'
      ansible.builtin.include_role:
        name: podman_services
        tasks_from: sub_tasks/init
      vars:
        podman_services_execution_state_dir: /var/lib/podman-services
        podman_services_rootless_home_root: /var/lib
        podman_services_host_zfs_paths:
          - dataset: fixture
            mountpoint: /mnt/user
            path: /mnt/user/appdata
        podman_services_system_quadlet_dir: /etc/containers/systemd
        podman_services_service_cfg:
          enabled: true
          runtime: podman
          image: example.invalid/app:1.0.0
          deploy:
            type: container
            hosts: storage
        podman_services_role_prefix: synthetic
        podman_services_common_context:
          service_name: synthetic
          runtime: podman
          dispatch_host: storage
          controller_host: manager
          lookup_values: {{}}
          resolved_environment: {{}}
          secret_declarations: []
        podman_services_state: check

    - name: Verify Podman and Docker derive equivalent canonical defaults
      when: inventory_hostname == 'storage'
      ansible.builtin.assert:
        that:
          - podman_services_common_host_defaults.storage == container_host_defaults
          - podman_services_common_host_defaults.storage.puid == '99'
          - podman_services_common_host_defaults.storage.data_root == '/mnt/user/data'
          - podman_services_controller_host == 'manager'
"""
    )
    environment = os.environ.copy()
    environment.update(
        {
            "ANSIBLE_CONFIG": str(REPO_ROOT / "ansible/ansible.cfg"),
            "ANSIBLE_FILTER_PLUGINS": os.pathsep.join(
                (
                    str(REPO_ROOT / "ansible/filter_plugins"),
                    str(REPO_ROOT / "ansible/roles/docker_services/filter_plugins"),
                    str(REPO_ROOT / "ansible/roles/podman_services/filter_plugins"),
                )
            ),
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
        }
    )

    result = subprocess.run(
        [str(Path(sys.executable).with_name("ansible-playbook")), "-i", str(inventory), str(playbook), "--check"],
        cwd=REPO_ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_explicit_service_and_target_values_override_inventory_defaults_before_adapter_dispatch():
    services = {
        "portable": {
            "runtime": "podman",
            "user": "1100:1101",
            "paths": [{"path": "/opt/portable", "owner": "1100", "group": "1101"}],
            "targets": {
                "alternate": {
                    "user": "2200:2201",
                    "paths": [{"path": "/opt/alternate", "owner": "2200", "group": "2201"}],
                }
            },
        }
    }
    defaults = CONTAINER_HOST.container_host_defaults({"container_host_puid": "3300", "container_host_pgid": "3301"})
    base = SERVICE_CATALOG.service_catalog_merge_target(services["portable"])
    target = SERVICE_CATALOG.service_catalog_merge_target(services["portable"], "alternate")
    path_task = next(
        task
        for task in yaml.safe_load(SERVICE_COMMON_PATHS.read_text())
        if task["name"] == "Service common paths | Apply filesystem state on target host"
    )
    owner_expression = path_task["ansible.builtin.file"]["owner"].removeprefix("{{ ").removesuffix(" }}")
    group_expression = path_task["ansible.builtin.file"]["group"].removeprefix("{{ ").removesuffix(" }}")

    assert base["user"] == "1100:1101"
    assert target["user"] == "2200:2201"
    assert target["paths"][-1]["owner"] == "2200"
    assert target["paths"][-1]["group"] == "2201"
    assert defaults == {"puid": "3300", "pgid": "3301"}
    assert (
        render_expression(
            owner_expression,
            service_common_path_item=target["paths"][-1],
            service_common_path_default_owner=defaults["puid"],
        )
        == 2200
    )
    assert (
        render_expression(
            group_expression,
            service_common_path_item=target["paths"][-1],
            service_common_path_default_group=defaults["pgid"],
        )
        == 2201
    )


@pytest.mark.parametrize(
    ("service_name", "target_name", "api_var", "path_suffix"),
    [
        ("radarr", "radarr", "radarr_api", "/radarr"),
        ("radarr", "radarr_4k", "radarr_4k_api", "/radarr-4k"),
        ("sonarr", "sonarr", "sonarr_api", "/sonarr"),
        ("sonarr", "sonarr_4k", "sonarr_4k_api", "/sonarr-4k"),
    ],
)
def test_real_arr_targets_use_canonical_host_values_and_preserve_inheritance(service_name, target_name, api_var, path_suffix):
    services = yaml.safe_load((SERVICES_DIR / f"{service_name}.yml").read_text())
    service = SERVICE_CATALOG.service_catalog_merge_target(services[service_name], target_name)
    common_variables = {
        "services_storage_host": "storage",
        "services_controller_host": "manager",
        "timezone": "Australia/Melbourne",
    }
    rendered = render_structure(
        service,
        {
            **common_variables,
            "hostvars": {
                "storage": {
                    "container_host_puid": "99",
                    "container_host_pgid": "100",
                    "container_host_appdata_root": "/mnt/user/appdata",
                    "container_host_data_root": "/mnt/user/data",
                },
                "rocky": {
                    "container_host_puid": "1000",
                    "container_host_pgid": "1000",
                    "container_host_appdata_root": "/mnt/firecuda/appdata",
                    "container_host_data_root": "/mnt/matrix/data",
                    "local_ip": "192.0.2.46",
                },
                "manager": {"local_ip": "192.0.2.10"},
            },
        },
    )
    declarations = [entry["var"] for entry in rendered["infisical"]["secrets_map"]]

    assert rendered["environment"]["PUID"] == "1000"
    assert rendered["environment"]["PGID"] == "1000"
    assert any(path["path"] == f"/mnt/firecuda/appdata{path_suffix}" for path in rendered["paths"])
    assert rendered["postgres"]["enable"] is True
    assert declarations.count("postgres_user") == 1
    assert declarations.count("postgres_pass") == 1
    assert declarations.count(api_var) == 1


@pytest.mark.integration
def test_removed_container_host_field_names_are_absent_from_tracked_repository():
    tracked = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    references = {
        path
        for path in tracked
        if (REPO_ROOT / path).is_file() and any(name in (REPO_ROOT / path).read_text(errors="ignore") for name in REMOVED_FIELD_NAMES)
    }

    assert references == set()


def test_service_common_operational_code_has_no_runtime_or_legacy_host_variables():
    operational_files = [
        path for path in SERVICE_COMMON_DIR.rglob("*") if path.is_file() and path.name != "README.md" and "__pycache__" not in path.parts
    ]
    source = "\n".join(path.read_text(errors="ignore") for path in operational_files)

    assert "docker_" + "host_" not in source
    assert "docker_services_" not in source
    assert "podman_services_" not in source


def test_podman_operational_code_has_no_legacy_container_host_dependency():
    podman_root = REPO_ROOT / "ansible/roles/podman_services"
    operational_files = [
        path for path in podman_root.rglob("*") if path.is_file() and path.name != "README.md" and "__pycache__" not in path.parts
    ]

    assert all("docker_" + "host_" not in path.read_text(errors="ignore") for path in operational_files)


@pytest.mark.integration
def test_opencloud_specific_host_custom_fields_are_not_reintroduced():
    forbidden = ("docker_" + "host_" + "opencloud_", "container_host_" + "opencloud_")
    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    offenders = []

    for relative_path in tracked:
        path = REPO_ROOT / relative_path
        if not path.is_file():
            continue
        source = path.read_text(errors="ignore")
        if any(marker in source for marker in forbidden):
            offenders.append(relative_path)

    assert offenders == []
