#!/usr/bin/python3
"""Own a firewalld INPUT policy for one rootful host-network Quadlet."""

import fcntl
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

POLICIES = Path("/etc/firewalld/policies")
LOCK = Path("/run/skynet-service-firewall/writer.lock")
PRIORITY = "-32768"
OWNER = "Skynet host-network listeners for "


def require(condition, message):
    if not condition:
        raise ValueError(message)


def normalize(config):
    listeners = config["host_listeners"]
    require(
        config.get("runtime") == "podman"
        and config.get("network_mode") == "host"
        and config.get("deploy", {}).get("execution", {}).get("mode", "rootful") == "rootful"
        and not config.get("ports"),
        "host_listeners requires rootful Podman host networking without publications",
    )
    require(isinstance(listeners, dict) and listeners, "host_listeners must be a nonempty mapping")
    pairs = set()
    result = []
    for listener in listeners.values():
        require(
            isinstance(listener, dict)
            and {"port", "protocol", "sources"} <= set(listener) <= {"port", "protocol", "sources", "bind", "virtual_ips"},
            "invalid host listener fields",
        )
        port, protocol, sources = listener["port"], listener["protocol"], listener["sources"]
        require(
            isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 and protocol in ("tcp", "udp"),
            "invalid host listener port/protocol",
        )
        require((protocol, port) not in pairs, "duplicate host listener port/protocol")
        pairs.add((protocol, port))
        require(isinstance(sources, list) and sources and all(isinstance(s, str) for s in sources), "host listener needs source CIDRs")
        networks = [ipaddress.ip_network(s) for s in sources]
        require(
            all(n.prefixlen and str(n) == s for n, s in zip(networks, sources, strict=True)),
            "host listener source must be a canonical restricted CIDR",
        )
        require(len(set(networks)) == len(networks), "duplicate host listener source")
        entry = {"protocol": protocol, "port": port, "sources": sorted(sources)}
        for key in ("bind", "virtual_ips"):
            addresses = listener.get(key, [])
            require(isinstance(addresses, list) and all(isinstance(a, str) for a in addresses), "invalid host listener addresses")
            parsed = [ipaddress.ip_address(address) for address in addresses]
            require(
                all(str(a) == s and not a.is_unspecified for a, s in zip(parsed, addresses, strict=True)),
                "use exact canonical bind/VIP addresses",
            )
            require(len(set(parsed)) == len(parsed), "duplicate host listener address")
            if parsed:
                entry[key] = sorted(addresses)
        if "virtual_ips" in entry:
            require(
                any(a.version == 4 and not a.is_loopback for a in map(ipaddress.ip_address, entry.get("bind", [])))
                and all(a.version == 4 and not a.is_loopback for a in map(ipaddress.ip_address, entry["virtual_ips"]))
                and not set(entry["virtual_ips"]) & set(entry["bind"]),
                "VIP redirects require distinct IPv4 VIPs and an explicit non-loopback IPv4 bind",
            )
        result.append(entry)
    return sorted(result, key=lambda listener: (listener["port"], listener["protocol"]))


def policy_name(service):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", service), "invalid Quadlet name")
    return "skn-host-" + hashlib.sha256(service.encode()).hexdigest()[:8]


def run(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=45)
    require(result.returncode == 0, f"{args[0]} {args[1]} failed: {result.stderr.strip()}")
    return result.stdout


def policy(service, listeners):
    root = ET.Element("policy", target="CONTINUE", priority=PRIORITY)
    ET.SubElement(root, "description").text = OWNER + service + "\n" + json.dumps(listeners, sort_keys=True)
    ET.SubElement(root, "ingress-zone", name="ANY")
    ET.SubElement(root, "egress-zone", name="HOST")
    for listener in listeners:
        vips = listener.get("virtual_ips", [])
        destinations = [*listener.get("bind", []), *vips] or [None]
        for destination in destinations:
            for source in [*listener["sources"], None]:
                family = ipaddress.ip_address(destination).version if destination else None
                if source:
                    source_family = ipaddress.ip_network(source).version
                    if family and family != source_family:
                        continue
                    family = source_family
                attrs = {"priority": "-100" if source else "-90"}
                if family:
                    attrs["family"] = f"ipv{family}"
                rule = ET.SubElement(root, "rule", attrs)
                if source:
                    ET.SubElement(rule, "source", address=source)
                if destination:
                    ET.SubElement(rule, "destination", address=destination)
                ET.SubElement(rule, "port", port=str(listener["port"]), protocol=listener["protocol"])
                ET.SubElement(rule, "accept" if source else "drop")
                if source and destination in vips:
                    redirect = ET.SubElement(root, "rule", priority="-100", family="ipv4")
                    ET.SubElement(redirect, "source", address=source)
                    ET.SubElement(redirect, "destination", address=destination)
                    ET.SubElement(
                        redirect,
                        "forward-port",
                        port=str(listener["port"]),
                        protocol=listener["protocol"],
                        **{"to-port": str(listener["port"])},
                    )
    ET.indent(root)
    return root


def pairs(root):
    return {(p.get("protocol"), int(p.get("port"))) for p in root.findall("rule/port")}


def policy_rules(root):
    for rule in root.findall("rule"):
        attrs = " ".join(f'{key}="{value}"' for key, value in rule.attrib.items())
        source = rule.find("source")
        source_clause = f' source address="{source.get("address")}"' if source is not None else ""
        destination = rule.find("destination")
        destination_clause = f' destination address="{destination.get("address")}"' if destination is not None else ""
        forward = rule.find("forward-port")
        if forward is not None:
            clause = " ".join(f'{key}="{value}"' for key, value in forward.attrib.items())
            yield f"rule {attrs}{source_clause}{destination_clause} forward-port {clause}"
            continue
        port = rule.find("port")
        action = "accept" if rule.find("accept") is not None else "drop"
        yield f'rule {attrs}{source_clause}{destination_clause} port port="{port.get("port")}" protocol="{port.get("protocol")}" {action}'


def read_owned(path, service):
    require(not path.is_symlink() and path.stat().st_uid == 0, "host listener policy has invalid ownership")
    root = ET.parse(path).getroot()
    require(root.findtext("description", "").partition("\n")[0] == OWNER + service, "host listener policy has a different owner")
    return root


def active(name, root):
    if name not in run("firewall-cmd", "--get-policies").split():
        return False
    info = run("firewall-cmd", f"--info-policy={name}")
    head, _, rules = info.partition("\n  rich rules:")
    lines = [line.strip() for line in head.splitlines()]
    return (
        lines[0] == f"{name} (active)"
        and {f"priority: {PRIORITY}", "target: CONTINUE", "ingress-zones: ANY", "egress-zones: HOST"} <= set(lines)
        and all(
            line.partition(":")[2].strip() in ("", "no")
            for line in lines[1:]
            if line.partition(":")[0] not in {"priority", "target", "ingress-zones", "egress-zones"}
        )
        and {line.strip() for line in rules.splitlines() if line.strip()} == set(policy_rules(root))
    )


def sockets():
    for line in run("ss", "-H", "-lntup").splitlines():
        fields = line.split(None, 6)
        protocol = fields[0]
        if protocol in ("tcp", "udp"):
            host, port = fields[4].rsplit(":", 1)
            yield (protocol, int(port)), host.strip("[]"), re.findall(r"pid=(\d+)", fields[-1])


def listener_addresses(root, field):
    description = root.findtext("description", "")
    return {(e["protocol"], e["port"]): set(e.get(field, [])) for e in json.loads(description.partition("\n")[2])}


def bindings(root):
    return listener_addresses(root, "bind")


def require_container_absent(service, message):
    result = subprocess.run(["podman", "container", "exists", service], capture_output=True, timeout=20)
    require(result.returncode == 1, message)


def require_ports_free(expected):
    for pair, address, _ in sockets():
        if pair in expected:
            bind = expected[pair]
            require(
                bind and address not in bind and address not in ("*", "::", "0.0.0.0"),
                "a required host listener address is already occupied",
            )


def verify_runtime(service, expected):
    for _ in range(25):
        pid = run("podman", "inspect", "--format", "{{.State.Pid}}", service).strip()
        cgroup = Path(f"/proc/{pid}/cgroup").read_text()
        observed = {}
        for pair, address, pids in sockets():
            for member in pids:
                path = Path(f"/proc/{member}/cgroup")
                try:
                    if path.read_text() == cgroup:
                        observed.setdefault(pair, set()).add(address)
                except FileNotFoundError:
                    continue
        if expected.keys() == observed.keys() and all(not bind or observed[pair] == bind for pair, bind in expected.items()):
            return
        require(not observed.keys() - expected.keys(), "host-network service opened an undeclared listener")
        time.sleep(1)
    raise ValueError("host-network service did not open all declared listeners")


def write_policy(path, content):
    with tempfile.NamedTemporaryFile(dir=POLICIES, prefix=".skynet-host-", delete=False) as file:
        candidate = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            candidate.chmod(0o640)
            candidate.replace(path)
        finally:
            candidate.unlink(missing_ok=True)


def reload_firewalld():
    run("firewall-cmd", "--reload")
    # Netavark's runtime zone memberships disappear on a firewalld reload.
    run("podman", "network", "reload", "--all")


def apply(path, service, listeners):
    desired = policy(service, listeners)
    previous = None
    if path.exists() or path.is_symlink():
        current = read_owned(path, service)
        require(pairs(current) == pairs(desired), "remove the stopped service's old policy before changing its listener ports")
        if any(listener_addresses(current, field) != listener_addresses(desired, field) for field in ("bind", "virtual_ips")):
            message = "stop the Quadlet and verify its container is absent before changing listener bind or VIP addresses"
            state = run("systemctl", "show", "--property=ActiveState", "--value", f"{service}.service").strip()
            require(state in ("inactive", "failed"), message)
            require_container_absent(service, message)
            require_ports_free(bindings(desired))
        previous = path.read_bytes()
    else:
        require_ports_free(bindings(desired))
    for other in POLICIES.glob("skn-host-*.xml"):
        if other != path:
            require(not pairs(ET.parse(other).getroot()) & pairs(desired), "listener belongs to another host-network service")
    content = ET.tostring(desired, encoding="utf-8", xml_declaration=True) + b"\n"
    name = path.stem
    if previous == content and active(name, desired):
        return False
    write_policy(path, content)
    reload_attempted = False
    try:
        run("firewall-cmd", "--check-config")
        reload_attempted = True
        reload_firewalld()
        require(active(name, desired), "host listener policy is not active after reload")
    except (ValueError, OSError, subprocess.TimeoutExpired):
        if previous is None:
            path.unlink()
        else:
            write_policy(path, previous)
        if reload_attempted:
            reload_firewalld()
        raise
    return True


def main(action, service):
    require(action in ("apply", "start", "finish", "remove"), "invalid host-listener operation")
    name = policy_name(service)
    path = POLICIES / f"{name}.xml"
    LOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "apply":
            request = json.load(sys.stdin)
            listeners = normalize({"runtime": "podman", "network_mode": "host", "host_listeners": dict(enumerate(request))})
            print("changed" if apply(path, service, listeners) else "unchanged")
        elif action == "remove":
            permanent = path.exists() or path.is_symlink()
            loaded = False
            if shutil.which("firewall-cmd"):
                state = subprocess.run(["firewall-cmd", "--state"], capture_output=True, timeout=20)
                require(state.returncode in (0, 252), "cannot verify firewalld state before withdrawing protection")
                loaded = state.returncode == 0 and name in run("firewall-cmd", "--get-policies").split()
            if permanent or loaded:
                require_container_absent(service, "cannot withdraw protection until the container is absent")
            if permanent:
                read_owned(path, service)
                path.unlink()
            if loaded:
                reload_firewalld()
                require(name not in run("firewall-cmd", "--get-policies").split(), "removed policy is still loaded")
            print("changed" if permanent or loaded else "unchanged")
        else:
            root = read_owned(path, service)
            require(active(name, root), "required host listener policy is missing or has changed")
            expected = bindings(root)
            if action == "start":
                require_ports_free(expected)
    if action == "finish":
        verify_runtime(service, expected)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (ValueError, OSError, ET.ParseError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
