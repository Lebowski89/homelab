import runpy
from pathlib import Path

import pytest

CODE = Path(__file__).resolve().parents[2] / "ansible/roles/service_firewall/files/host_listeners.py"
HOST = runpy.run_path(str(CODE))


def test_scoped_dns_policy_and_vip_redirect():
    listener = {"protocol": "udp", "port": 53, "sources": ["192.0.2.0/24"], "bind": ["192.0.2.42"], "virtual_ips": ["192.0.2.53"]}
    listeners = HOST["normalize"]({"runtime": "podman", "network_mode": "host", "host_listeners": {"dns": listener}})
    root = HOST["policy"]("resolver", listeners)
    assert HOST["bindings"](root) == {("udp", 53): {"192.0.2.42"}}
    allow = next(rule for rule in root.findall("rule") if rule.find("accept") is not None)
    deny = next(rule for rule in root.findall("rule") if rule.find("drop") is not None)
    assert int(allow.get("priority")) < int(deny.get("priority")) and deny.find("source") is None
    assert {rule.find("destination").get("address") for rule in root.findall("rule")} == {"192.0.2.42", "192.0.2.53"}
    redirect = next(rule for rule in root.findall("rule") if rule.find("forward-port") is not None)
    assert redirect.find("source").get("address") == allow.find("source").get("address")
    assert redirect.find("destination").get("address") == "192.0.2.53"
    assert redirect.find("forward-port").get("to-addr") is None


@pytest.mark.parametrize("override", [{"runtime": "docker"}, {"ports": [53]}, {"deploy": {"execution": {"mode": "rootless"}}}])
def test_host_listener_rejects_other_runtime_contracts(override):
    cfg = {
        "runtime": "podman",
        "network_mode": "host",
        "host_listeners": {"dns": {"port": 53, "protocol": "tcp", "sources": ["192.0.2.0/24"]}},
    }
    with pytest.raises(ValueError, match="rootful Podman host networking"):
        HOST["normalize"](cfg | override)


def test_only_disjoint_specific_binds_can_share_a_port(monkeypatch):
    check = HOST["require_ports_free"]
    addresses = ["10.89.0.1"]
    monkeypatch.setitem(check.__globals__, "sockets", lambda: [(("udp", 53), address, []) for address in addresses])
    check({("udp", 53): {"192.0.2.42"}})
    addresses.append("0.0.0.0")
    with pytest.raises(ValueError, match="already occupied"):
        check({("udp", 53): {"192.0.2.42"}})


def test_failed_firewalld_reload_cleans_new_policy(tmp_path, monkeypatch):
    apply = HOST["apply"]
    monkeypatch.setitem(apply.__globals__, "POLICIES", tmp_path)
    monkeypatch.setitem(apply.__globals__, "sockets", lambda: [])
    calls = []

    def firewalld(*args):
        calls.append(args[-1])
        if calls == ["--check-config", "--reload"]:
            raise ValueError("reload failed")
        return ""

    monkeypatch.setitem(apply.__globals__, "run", firewalld)
    path = tmp_path / "skn-host-test.xml"
    with pytest.raises(ValueError, match="reload failed"):
        apply(path, "resolver", [{"port": 53, "protocol": "tcp", "sources": ["192.0.2.0/24"]}])
    assert not path.exists() and calls == ["--check-config", "--reload", "--reload", "--all"]
