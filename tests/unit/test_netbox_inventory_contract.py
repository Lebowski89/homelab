from __future__ import annotations

import re
from ast import literal_eval
from pathlib import Path

import pytest
import yaml
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
NETBOX_LOCALS_PATH = REPO_ROOT / "terraform/netbox/locals.tf"
NETBOX_MAIN_PATH = REPO_ROOT / "terraform/netbox/main.tf"
NETBOX_OUTPUTS_PATH = REPO_ROOT / "terraform/netbox/outputs.tf"
NETBOX_INVENTORY_SAMPLE_PATH = REPO_ROOT / "ansible/netbox.yml.sample"
WORKSTATION_HOST = "blacktop"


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
    return literal_eval(match.group(1).strip())


def hcl_list(block: str, name: str) -> list[str]:
    match = re.search(rf"(?ms)^\s*{re.escape(name)}\s*=\s*(\[\]|\[.*?^\s*\])", block)
    assert match is not None, name
    return literal_eval(match.group(1))


def render_inventory_expression(expression: str, **variables):
    environment = NativeEnvironment(undefined=StrictUndefined)
    environment.filters["regex_replace"] = lambda value, pattern, replacement: re.sub(pattern, replacement, value)
    return environment.from_string("{{ " + expression + " }}").render(**variables)


def test_netbox_workstation_host_uses_workstation_and_podman_infrastructure_tags():
    base_hosts = hcl_block(NETBOX_LOCALS_PATH.read_text(), "base_hosts")
    workstation = hcl_block(base_hosts, WORKSTATION_HOST)

    assert hcl_scalar(workstation, "role_key") == "workstation"
    assert hcl_scalar(workstation, "device_type_key") == "generic_laptop"
    assert hcl_list(workstation, "tags") == ["skynet", "workstation", "podman", "podman_install"]
    assert len(re.findall(r'(?m)^\s*role_key\s*=\s*"workstation"\s*$', base_hosts)) == 1
    assert len(re.findall(r'(?m)^\s*device_type_key\s*=\s*"generic_laptop"\s*$', base_hosts)) == 1


def test_netbox_inventory_keeps_lan_primary_ip_and_prefers_tailscale_for_ansible():
    inventory = yaml.safe_load(NETBOX_INVENTORY_SAMPLE_PATH.read_text())
    compose = inventory["compose"]
    primary_ip4 = {"address": "192.0.2.25/24"}
    custom_fields = {
        "ansible_user": "workstation-user",
        "ssh_port": "22",
        "tailscale_ip": "100.64.0.25",
    }

    assert render_inventory_expression(compose["ansible_host"], custom_fields=custom_fields, primary_ip4=primary_ip4) == "100.64.0.25"
    assert render_inventory_expression(compose["ansible_host"], custom_fields={}, primary_ip4=primary_ip4) == "192.0.2.25"
    assert render_inventory_expression(compose["ansible_user"], custom_fields=custom_fields) == "workstation-user"
    assert str(render_inventory_expression(compose["ansible_port"], custom_fields=custom_fields)) == "22"
    assert render_inventory_expression(compose["local_ip"], primary_ip4=primary_ip4) == "192.0.2.25"
    assert inventory["query_filters"] == [{"has_primary_ip": "true"}]
    assert inventory["group_by"] == ["device_roles", "tags"]


def test_workstation_uses_shared_netbox_primary_ip_resource_chain():
    locals_source = NETBOX_LOCALS_PATH.read_text()
    main_source = NETBOX_MAIN_PATH.read_text()

    assert "mgmt_ip = var.host_private_values[host_key].mgmt_ip" in locals_source
    assert 'resource "netbox_device_interface" "mgmt"' in main_source
    assert 'resource "netbox_ip_address" "mgmt"' in main_source
    assert "ip_address          = each.value.mgmt_ip" in main_source
    assert 'resource "netbox_device_primary_ip" "hosts"' in main_source
    assert "ip_address_id      = netbox_ip_address.mgmt[each.key].id" in main_source


def test_netbox_dns_primary_output_tracks_controller_tag_not_legacy_host():
    locals_source = NETBOX_LOCALS_PATH.read_text()
    outputs_source = NETBOX_OUTPUTS_PATH.read_text()

    assert 'contains(try(host.tags, []), "service_controller")' in locals_source
    assert "one([" in locals_source
    assert "netbox_ip_address.mgmt[local.controller_host].ip_address" in outputs_source
    assert 'netbox_ip_address.mgmt["mgt"]' not in outputs_source


@pytest.mark.parametrize(
    ("path", "accepted_name", "required_reserved"),
    [
        ("terraform/proxmox/vms/rocky/variables.tf", "rocky", {"mgt", "pve1", "blacktop"}),
        ("terraform/proxmox/vms/fedora/variables.tf", "fedora", {"mgt", "rocky", "pve1", "blacktop"}),
    ],
)
def test_proxmox_vm_name_guards_reserve_managed_hosts_without_legacy_production_wording(path, accepted_name, required_reserved):
    source = (REPO_ROOT / path).read_text()
    block = re.search(r'variable "vm_name".*?\n}', source, re.DOTALL)
    assert block is not None
    validation = block.group(0).split("validation {", 1)[1]
    reserved = set(literal_eval(re.search(r"!contains\((\[[^\]]+\])", validation).group(1)))
    assert accepted_name not in reserved
    assert required_reserved <= reserved
    assert "production mgt" not in validation.lower()


def test_retired_source_hosts_keep_records_without_active_management_tags():
    source = NETBOX_LOCALS_PATH.read_text()
    base_hosts = hcl_block(source, "base_hosts")
    mgt = hcl_block(base_hosts, "mgt")
    unraid = hcl_block(base_hosts, "unraid")

    assert hcl_scalar(mgt, "role_key") == "server"
    assert hcl_list(mgt, "tags") == []
    mgt_description = hcl_scalar(mgt, "description").strip()
    assert mgt_description and "retained" in mgt_description.lower()
    assert hcl_scalar(unraid, "role_key") == "server"
    assert hcl_list(unraid, "tags") == ["haproxy"]
    unraid_description = hcl_scalar(unraid, "description").strip()
    assert unraid_description and "retained" in unraid_description.lower()
    for host_block in (mgt, unraid):
        assert not set(hcl_list(host_block, "tags")) & {"service_controller", "skynet", "podman", "docker", "swarm"}
    # Generic tag/role definitions remain available for rollback and future use.
    netbox_tags = hcl_block(source, "netbox_tags")
    for key in ("swarm", "swarm_manager", "swarm_worker", "haproxy", "node_exporter"):
        assert re.search(rf"(?m)^\s*{re.escape(key)}\s*=\s*\{{", netbox_tags), key
    device_roles = hcl_block(source, "device_roles")
    assert re.search(r"(?m)^\s*storage\s*=\s*\{", device_roles)
