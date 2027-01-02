"""Native catalogue boundaries using the real application declarations."""

import importlib.util
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from ansible.errors import AnsibleFilterError
from jinja2.nativetypes import NativeEnvironment

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = {"all": ["controller", "storage", "plex", "blacktop"]}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CATALOG = load("ansible/filter_plugins/service_catalog.py", "native_catalog")
NATIVE = load("ansible/roles/native_services/filter_plugins/native_services.py", "native_inputs")


def services():
    result = {}
    for path in (ROOT / "ansible/group_vars/all/services").glob("*.yml"):
        result.update(yaml.safe_load(path.read_text()))
    variables = {
        "services_controller_host": "controller",
        "services_storage_host": "controller",
        "services_legacy_worker_host": "storage",
        "services_plex_host": "plex",
    }
    for service in result.values():
        for cfg in [service, *service.get("targets", {}).values()]:
            hosts = cfg.get("deploy", {}).get("hosts")
            if isinstance(hosts, str) and "{{" in hosts:
                cfg["deploy"]["hosts"] = NativeEnvironment().from_string(hosts).render(**variables)
            elif isinstance(hosts, list):
                cfg["deploy"]["hosts"] = [NativeEnvironment().from_string(h).render(**variables) for h in hosts]
    return result


def test_real_native_targets_isolate_container_installation_and_selection():
    source = services()
    original = deepcopy(source)
    groups = {
        "all": ["one", "two", "dns1", "dns2", "molecule-controller"],
        "tags_podman": ["one", "two"],
        "tags_node_exporter": ["one", "two"],
        "tags_keepalived": ["dns1", "dns2"],
        "tags_technitium_native": ["dns1", "dns2"],
    }
    index = CATALOG.service_catalog_effective(source, "", resolve_hosts=False)
    selected = CATALOG.service_catalog_select(index, ["alloy_native"])["selected"]
    assert [(entry["name"], entry["runtime"]) for entry in selected] == [("alloy", "native")]
    native = CATALOG.service_catalog_effective(source, "one", groups, runtimes=["native"])
    assert {entry["name"] for entry in native} == {"alloy", "node_exporter", "keepalived", "technitium", "forgejo_runner"}
    for entry in native:
        cfg = CATALOG.service_catalog_merge_target(source[entry["name"]], entry.get("target"))
        assert "image" not in cfg and "infisical" not in cfg and "environment" not in cfg
        assert "ports" not in cfg and "volumes" not in cfg and "systemd" not in cfg
        assert (
            entry["resolved_hosts"] == ["molecule-controller"] if entry["name"] == "forgejo_runner" else len(entry["resolved_hosts"]) == 2
        )
    assert source == original


def test_native_effective_config_replaces_empty_values_and_rejects_unsupported_inputs():
    base = services()["node_exporter"]
    base["targets"] = {"minimal": {"native": {"config": {"enabled_collectors": [], "extra_args": []}}}}
    cfg = CATALOG.service_catalog_merge_target(base, "minimal")
    assert cfg["native"]["config"]["enabled_collectors"] == []
    base["targets"]["minimal"]["image"] = "unused:latest"
    with pytest.raises(AnsibleFilterError, match="unsupported"):
        CATALOG.service_catalog_merge_target(base, "minimal")
    cfg["native"]["config"]["arbitrary_command"] = "unsupported"
    with pytest.raises(AnsibleFilterError, match="unsupported"):
        NATIVE.native_services_inputs(cfg["native"], {})


def test_defined_host_overrides_preserve_values_without_conversion():
    tech = services()["technitium"]["targets"]["native"]["native"]
    values = NATIVE.native_services_inputs(
        tech,
        {
            "technitium_native_disable_resolved_stub": False,
            "technitium_native_resolved_dns_servers": [],
            "technitium_native_web_port": 12345,
        },
    )
    normalized = NATIVE.native_services_normalize({**tech, "config": values})
    assert normalized["disable_resolved_stub"] is False
    assert normalized["resolved_dns_servers"] == []
    assert normalized["web_port"] == 12345 and isinstance(normalized["web_port"], int)
    keepalived = services()["keepalived"]["native"]
    keepalived_values = NATIVE.native_services_inputs(keepalived, {"keepalived_script_weight": 0})
    assert NATIVE.native_services_normalize({**keepalived, "config": keepalived_values})["script_weight"] == 0
    normalized["web_port"] = False
    with pytest.raises(AnsibleFilterError, match="integer"):
        NATIVE.native_services_normalize({**tech, "config": normalized})


def test_native_protection_requirements_fail_closed_without_a_host_identity_adapter():
    base = services()["node_exporter"]
    base["operational_requirements"] = {"acl": ["mgt_backends"]}
    with pytest.raises(AnsibleFilterError, match="host-listener"):
        CATALOG.service_catalog_merge_target(base)


def test_native_firewall_planning_needs_no_container_context_and_rejects_protected_callers(monkeypatch):
    from types import SimpleNamespace

    from ansible.errors import AnsibleActionFail

    firewall = load("ansible/action_plugins/service_firewall_plan.py", "native_firewall")
    monkeypatch.setattr(firewall.ActionBase, "run", lambda *args, **kwargs: {})
    action = object.__new__(firewall.ActionModule)
    source = services()
    cfg = CATALOG.service_catalog_merge_target(source["node_exporter"])
    entry = {"name": "node_exporter", "runtime": "native", "config": cfg}
    action._task = SimpleNamespace(args={"entry": entry, "action": "deploy"})
    result = action.run(task_vars={"svcfiles": source})
    assert result["ansible_facts"]["service_firewall_lifecycle_plan"]["managed"] is False
    source["protected_provider"] = {
        "runtime": "podman",
        "ports": {"api": {"exposure": "private", "callers": ["node_exporter"], "published": 1234, "target": 1234}},
    }
    with pytest.raises(AnsibleActionFail, match="host-listener/identity"):
        action.run(task_vars={"svcfiles": source})


def test_selected_placement_errors_are_distinct_from_disabled_and_unselected_services():
    source = services()
    for groups in ({}, {"tags_node_exporter": []}):
        effective = CATALOG.service_catalog_effective(source, "controller", INVENTORY | groups)
        node = next(item for item in effective if item["name"] == "node_exporter")
        assert node["enabled"] is True
        with pytest.raises(AnsibleFilterError, match="node_exporter.*deploy.hosts.*tags_node_exporter"):
            CATALOG.service_catalog_select(effective, ["node_exporter"])
        # Other optional native inventory groups are also absent. A container
        # operation must not need them merely because they share a catalogue.
        selected = CATALOG.service_catalog_select(effective, ["grafana"])["selected"]
        assert selected and all(item["name"] == "grafana" for item in selected)
    source["node_exporter"]["enabled"] = False
    disabled = CATALOG.service_catalog_select(CATALOG.service_catalog_effective(source, "controller", INVENTORY), ["node_exporter"])
    assert disabled["disabled_only"] is True and disabled["selected"] == []
    with pytest.raises(AnsibleFilterError, match="node_exporter.*does not support drift"):
        CATALOG.service_catalog_select(
            CATALOG.service_catalog_effective(source, "controller", INVENTORY), ["node_exporter"], action="drift"
        )
    source["node_exporter"]["enabled"] = True
    source["node_exporter"]["deploy"] = {"hosts": []}
    with pytest.raises(AnsibleFilterError, match="node_exporter.*deploy.hosts"):
        CATALOG.service_catalog_select(CATALOG.service_catalog_effective(source, "controller", INVENTORY), ["node_exporter"])


@pytest.mark.parametrize("worker_enabled", [False, True])
def test_container_only_actions_preserve_mixed_targets_and_reject_explicit_native_selectors(worker_enabled):
    source = services()
    # Cover the retired production target and deliberate rollback enablement.
    source["alloy"]["targets"]["workers"]["enabled"] = worker_enabled
    # No native groups exist. Action filtering must happen before placement
    # validation, both on the identity index and on resolved metadata.
    for effective in (
        CATALOG.service_catalog_effective(source, "", resolve_hosts=False),
        CATALOG.service_catalog_effective(source, "controller", INVENTORY),
    ):
        for action in ("drift", "bootstrap"):
            selected = CATALOG.service_catalog_select(effective, [action, "alloy"], action=action)["selected"]
            expected = {("mgt", "podman")}
            if worker_enabled:
                expected.add(("workers", "docker"))
            assert {(item["target"], item["runtime"]) for item in selected} == expected
            with pytest.raises(AnsibleFilterError, match=f"alloy:native.*does not support {action}"):
                CATALOG.service_catalog_select(effective, [action, "alloy_native", "grafana"], action=action)


@pytest.mark.parametrize(
    "key,value",
    [
        ("user", "root"),
        ("group", "wheel"),
        ("server_url", "http://forgejo.example.test"),
        ("server_url", "https://user:password@forgejo.example.test"),
        ("repository", "account-wide"),
        ("label", "docker:docker://image"),
        ("data_dir", "/etc"),
        ("arbitrary_command", "unsupported"),
    ],
)
def test_runner_rejects_privileged_or_ambiguous_execution_contracts(key, value):
    native = deepcopy(services()["forgejo_runner"]["native"])
    native["config"]["server_url"] = "https://forgejo.example.test"
    native["config"][key] = value
    with pytest.raises(AnsibleFilterError):
        NATIVE.native_services_normalize(native)
