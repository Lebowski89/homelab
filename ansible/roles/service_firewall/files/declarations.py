"""Value-free endpoint declarations shared by lifecycle planning and helpers."""

import ipaddress
import re
from collections.abc import Mapping
from copy import deepcopy

NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")
INTERFACE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def strict_bool(value, name):
    """Normalize the shared strict boolean contract without truthy strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in {0, 1}:
            return bool(value)
        raise ValueError(f"{name} must be a boolean or integer 0/1, got {value!r}")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "on", "1"}:
            return True
        if normalized in {"false", "no", "off", "0"}:
            return False
    raise ValueError(f"{name} must be a strict boolean value, got {value!r}")


def postgres_flags(postgres, name):
    """Validate PostgreSQL config shape and return normalized enable/client."""
    require(isinstance(postgres, Mapping), f"{name}: PostgreSQL declaration must be a mapping")
    enabled = strict_bool(postgres.get("enable", False), f"{name}: PostgreSQL enable")
    client = strict_bool(postgres.get("client", False), f"{name}: PostgreSQL client")
    return enabled, client


def postgres_destination_matches(postgres, controller, provider_host, provider_port, provider_ip):
    """Match a declared PostgreSQL destination to a concrete publication."""
    if provider_port != postgres.get("port", 5432):
        return False
    if "host" in postgres:
        return postgres["host"] == provider_ip
    return postgres.get("host_inventory", controller) == provider_host


def ingress_sources(value):
    ingress = value.get("ingress", [])
    require(isinstance(ingress, list), "publication ingress must be a list of interface/CIDR sources")
    result = []
    seen = set()
    for index, source in enumerate(ingress):
        require(
            isinstance(source, Mapping) and set(source) == {"interface", "cidr"},
            f"publication ingress[{index}] must contain exactly interface and cidr",
        )
        interface = source["interface"]
        require(isinstance(interface, str) and INTERFACE.fullmatch(interface), f"publication ingress[{index}].interface is invalid")
        cidr = source["cidr"]
        require(isinstance(cidr, str), f"publication ingress[{index}].cidr must be a normalized CIDR string")
        try:
            network = ipaddress.ip_network(cidr, strict=True)
        except ValueError:
            raise ValueError(f"publication ingress[{index}].cidr must be a normalized CIDR network") from None
        require(
            str(network) == cidr
            and network.prefixlen > 0
            and not network.is_unspecified
            and not network.is_loopback
            and not network.is_multicast,
            f"publication ingress[{index}].cidr must be a bounded unicast CIDR network",
        )
        key = (interface, str(network))
        require(key not in seen, "publication ingress sources must be unique")
        seen.add(key)
        result.append({"interface": interface, "cidr": str(network)})
    return result


def publication(value, *, allow_ingress_only=False):
    require(isinstance(value, dict), "publication must be a mapping")
    exposure = value.get("exposure")
    require(exposure in {"public", "private"}, "each publication needs exposure: public or private")
    callers = value.get("callers", [])
    require(
        isinstance(callers, list) and all(isinstance(v, str) and v for v in callers),
        "publication callers must be logical service identities",
    )
    require(len(callers) == len(set(callers)), "publication callers must be unique")
    ingress = ingress_sources(value)
    require(
        bool(callers or (allow_ingress_only and ingress)) if exposure == "private" else not callers,
        "private publications need callers; public publications cannot have callers",
    )
    require(exposure == "private" or not ingress, "publication ingress requires private exposure")
    for key in ["published", "target"]:
        require(
            isinstance(value.get(key), int) and not isinstance(value[key], bool) and 1 <= value[key] <= 65535,
            "publication needs explicit numeric host and container ports",
        )
    if exposure == "private":
        require(
            value.get("protocol", "tcp") == "tcp" or (value.get("protocol") == "udp" and allow_ingress_only and ingress and not callers),
            "private UDP publications require ingress-only access on a managed local rootful Podman bridge",
        )
        require(value.get("mode", "host") == "host", "private Swarm ingress/routing-mesh publications are unsupported; use host mode")
    return exposure, callers, ingress


def publication_bridge(cfg):
    """Select the single dedicated bridge for ingress-only publications."""
    networks = cfg.get("named_networks") or {}
    if len(networks) != 1:
        return None
    logical_name, definition = next(iter(networks.items()))
    if "bridge_interface" not in definition:
        return None
    execution = cfg.get("deploy", {}).get("execution", {}).get("mode", "rootful")
    name = definition.get("name", logical_name)
    interface = definition["bridge_interface"]
    require(
        cfg.get("runtime") == "podman"
        and execution == "rootful"
        and cfg.get("network_mode") is None
        and definition.get("driver", "bridge") == "bridge"
        and definition.get("external", False) is False,
        "ingress-only publications need a dedicated managed rootful Podman bridge",
    )
    require(isinstance(name, str) and NAME.fullmatch(name), "invalid publication bridge network name")
    require(isinstance(interface, str) and INTERFACE.fullmatch(interface) and interface != "lo", "invalid publication bridge interface")
    return {"name": name, "interface": interface}


def local_callers(hostvars, host):
    host_config = hostvars.get(host, {}) if isinstance(hostvars, Mapping) else {}
    require(isinstance(host_config, Mapping), f"hostvars[{host!r}] must be a mapping")
    declared = host_config.get("service_firewall_local_callers", {})
    require(isinstance(declared, Mapping), "service_firewall_local_callers must be a mapping")
    result = {}
    for name, raw in declared.items():
        require(isinstance(name, str) and NAME.fullmatch(name), "local firewall caller names must be valid identifiers")
        require(isinstance(raw, Mapping), f"local firewall caller {name} must be a mapping")
        allowed = {"kind", "phase", "account", "uid", "cgroup", "verified", "restart_verified"}
        require(not (set(raw) - allowed), f"local firewall caller {name} contains unsupported fields")
        require(
            raw.get("kind") == "local" and raw.get("phase") == "native", f"local firewall caller {name} must be a native local identity"
        )
        account = raw.get("account")
        require(isinstance(account, str) and NAME.fullmatch(account), f"local firewall caller {name}.account is invalid")
        uid = raw.get("uid")
        require(
            isinstance(uid, int) and not isinstance(uid, bool) and uid >= 0,
            f"local firewall caller {name}.uid must be a non-negative integer",
        )
        require(
            raw.get("verified") is True and raw.get("restart_verified") is True,
            f"local firewall caller {name} requires verified and restart_verified true",
        )
        binding = {"kind": "local", "phase": "native", "account": account, "uid": uid, "verified": True, "restart_verified": True}
        cgroup = raw.get("cgroup")
        if cgroup is not None:
            require(
                isinstance(cgroup, str) and cgroup.endswith(".slice") and all(NAME.fullmatch(part) for part in cgroup.split("/")),
                f"local firewall caller {name}.cgroup must be an explicit persistent slice path",
            )
            binding["cgroup"] = cgroup
        if not cgroup and (uid == 0 or not account.startswith("podman-")):
            raise ValueError(f"local firewall caller {name} requires an exclusive persistent cgroup slice")
        result[name] = binding
    return result


def egress_records(selected, cfg, service, hostvars, groups):
    firewall = cfg.get("firewall")
    if firewall is None:
        return []
    require(isinstance(firewall, Mapping), "firewall must be a mapping")
    require(not (set(firewall) - {"egress"}), "firewall contains unsupported fields")
    declarations = firewall.get("egress", [])
    require(isinstance(declarations, list), "firewall.egress must be a list")
    if not declarations:
        return []
    require(isinstance(groups, Mapping), "firewall egress planning requires inventory groups")
    result = []
    seen_ids = set()
    for index, declaration in enumerate(declarations):
        require(isinstance(declaration, Mapping), f"firewall.egress[{index}] must be a mapping")
        require(set(declaration) == {"name", "port", "group"}, f"firewall.egress[{index}] must contain exactly name, port and group")
        name = declaration["name"]
        require(isinstance(name, str) and NAME.fullmatch(name), f"firewall.egress[{index}].name is invalid")
        port = declaration["port"]
        require(isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535, f"firewall.egress[{index}].port is invalid")
        group = declaration["group"]
        require(isinstance(group, str) and NAME.fullmatch(group), f"firewall.egress[{index}].group is invalid")
        members = groups.get(group)
        require(
            isinstance(members, list) and members and all(isinstance(host, str) and host for host in members),
            f"firewall.egress[{index}].group has no inventory hosts",
        )
        addresses = []
        for host in sorted(members):
            require(
                host in hostvars and isinstance(hostvars[host], Mapping),
                f"firewall.egress[{index}].group references host {host} without hostvars",
            )
            address = hostvars[host].get("local_ip")
            require(isinstance(address, str), f"firewall.egress[{index}].group host {host} has no local_ip")
            parsed = ipaddress.ip_address(address)
            require(
                not parsed.is_unspecified and not parsed.is_multicast and not parsed.is_loopback,
                f"firewall.egress[{index}].group host {host} local_ip is invalid",
            )
            addresses.append(str(parsed))
        identity = f"{selected}/{name}"
        require(identity not in seen_ids, "firewall egress declaration aliases must be unique")
        seen_ids.add(identity)
        result.append(
            {
                "ids": [identity],
                "owner": selected,
                "service": service,
                "port": port,
                "protocol": "tcp",
                "addresses": sorted(set(addresses)),
                "callers": [service],
            }
        )
    return result


def identity(name, cfg, controller):
    hosts = cfg.get("deploy", {}).get("hosts", [controller])
    hosts = [hosts] if isinstance(hosts, str) else hosts
    require(isinstance(hosts, list) and hosts and all(isinstance(h, str) for h in hosts), f"{name}: explicit inventory placement required")
    runtime = cfg.get("runtime", "docker")
    execution = cfg.get("deploy", {}).get("execution", {})
    actual = cfg.get("name", name.replace(":", "-"))
    require(isinstance(actual, str) and NAME.fullmatch(actual), "invalid runtime service name")
    binding = {"kind": "service", "runtime": runtime, "phase": runtime, "selector": actual}
    if runtime == "podman":
        mode = execution.get("mode", "rootful")
        require(mode in {"rootful", "rootless"}, "unsupported Podman execution mode")
        binding["mode"] = mode
        if mode == "rootless":
            account = execution.get("host_user")
            require(
                isinstance(account, str) and account.startswith("podman-") and NAME.fullmatch(account),
                "rootless caller requires a dedicated Podman account",
            )
            binding["account"] = account
    else:
        require(runtime == "docker", "unsupported firewall caller runtime")
        stack = cfg.get("stack", actual)
        require(isinstance(stack, str) and NAME.fullmatch(stack), "invalid Docker project/stack")
        if cfg.get("deploy", {}).get("type", "swarm") == "container":
            require(len(hosts) == 1, "Compose requires exactly one deployment host")
            binding.pop("selector")
            binding["compose"] = {"project": stack + "-" + hosts[0], "service": actual}
        else:
            binding["selector"] = stack + "_" + actual
    return {
        "name": name,
        "service": actual,
        "hosts": hosts,
        "binding": binding,
        "image": cfg.get("image"),
        "health_required": cfg.get("_health_required", False),
        "all_publications": [
            (v["published"], v["target"], v.get("protocol", "tcp"))
            for v in (cfg.get("ports", {}).values() if isinstance(cfg.get("ports", {}), dict) else cfg.get("ports", []))
        ],
        "network_mode": cfg.get("network_mode"),
        "swarm_mode": cfg.get("deploy", {}).get("mode", "replicated"),
        "publications": [
            (v["published"], v["target"], v.get("protocol", "tcp"))
            for v in (cfg.get("ports", {}).values() if isinstance(cfg.get("ports", {}), dict) else cfg.get("ports", []))
            if runtime != "docker" or cfg.get("deploy", {}).get("type", "swarm") != "swarm" or v.get("mode", "ingress") == "host"
        ],
    }


def plan(
    selected, catalog, controller, workers, hostvars, legacy_endpoints=None, provider_endpoints=None, include_providers=True, groups=None
):
    """Resolve logical callers, placement and collisions without secret fields."""
    require(selected in catalog, "selected service is absent from the effective catalog")
    records = {name: identity(name, cfg, controller) for name, cfg in catalog.items() if cfg.get("enabled", True)}
    identity_hosts = {controller} | {
        host
        for record in records.values()
        for host in record["hosts"]
        if host in hostvars and hostvars[host].get("service_firewall_local_identity", False) is True
    }
    require(selected in records, "selected service is disabled")

    def postgres_publication(record, label, port):
        require(
            label == "postgres" and port.get("exposure") == "private" and record["hosts"] == [controller] and not port.get("ingress"),
            "postgres_clients requires a private controller postgres publication without remote ingress",
        )
        return [
            endpoint
            for endpoint in provider_endpoints or []
            if f"{record['service']}/postgres" in endpoint["ids"]
            and endpoint["service"] == record["service"]
            and endpoint["host"] == controller
            and endpoint["port"] == port.get("published")
            and endpoint["destination"] == port.get("target")
            and endpoint.get("purpose") == "declared PostgreSQL applications and recovery"
        ]

    aliases = {}
    for name, record in records.items():
        aliases.setdefault(record["service"], []).append(name)
    local_entries = {}
    if len(records[selected]["hosts"]) == 1:
        local_entries = local_callers(hostvars, records[selected]["hosts"][0])

    def resolve(name):
        if name in records:
            return name
        matches = aliases.get(name, [])
        if matches:
            require(len(matches) == 1, f"caller {name}: unknown or ambiguous; use service:target")
            return matches[0]
        require(name in local_entries, f"caller {name}: unknown or ambiguous; use service:target")
        return name

    def caller_service(name):
        return records[name]["service"] if name in records else name

    def resolve_known_caller(name):
        if name in records:
            return name
        matches = aliases.get(name, [])
        return matches[0] if len(matches) == 1 else None

    collisions = {}
    endpoints = []
    selected_record = records[selected]
    accounts = {}
    for record in records.values():
        account = record["binding"].get("account")
        if account:
            for host in record["hosts"]:
                previous = accounts.setdefault((host, account), record["service"])
                require(previous == record["service"], "a rootless account is shared by different services")
    cfg = catalog[selected]
    pg_config = cfg.get("postgres", {})
    pg_enabled, pg_client = postgres_flags(pg_config, selected)
    pg_declared = bool(pg_config)
    pg_controller_local = (
        pg_config.get("host") == hostvars[controller]["local_ip"]
        if "host" in pg_config
        else pg_config.get("host_inventory", controller) == controller
    )
    ports = cfg.get("ports", {})
    ports = dict(enumerate(ports)) if isinstance(ports, list) else ports
    managed = legacy_endpoints is not None or (bool(ports) and any("exposure" in p or "callers" in p for p in ports.values()))
    bridge = publication_bridge(cfg)
    if bridge:
        require(
            len(selected_record["hosts"]) == 1 and selected_record["hosts"][0] in identity_hosts,
            "ingress-only publications require a local identity profile",
        )
        selected_record["publication_bridge"] = bridge
    allow_ingress_only = bridge is not None
    egress = egress_records(selected, cfg, selected_record["service"], hostvars, groups)
    for name, entry in catalog.items():
        if name not in records:
            continue
        values = entry.get("ports", {})
        values = dict(enumerate(values)) if isinstance(values, list) else values
        for port in values.values():
            if not isinstance(port, dict) or not isinstance(port.get("published"), int) or isinstance(port["published"], bool):
                continue
            for host in records[name]["hosts"]:
                key = (host, port.get("protocol", "tcp"), port["published"])
                require(key not in collisions or collisions[key] == name, f"publication collision on {host}:{port['published']}")
                collisions[key] = name
    if (
        legacy_endpoints is None
        and managed
        and any(p.get("exposure") == "private" for p in ports.values())
        and cfg.get("runtime") == "podman"
    ):
        require(
            len(selected_record["hosts"]) == 1 and selected_record["hosts"][0] in identity_hosts,
            "automatic private Podman publications require an explicitly enabled local identity profile",
        )
    if managed and legacy_endpoints is None:
        require(isinstance(cfg.get("image"), str) and bool(cfg["image"].strip()), "selected service requires an explicit image")
        seen = {}
        for label, value in ports.items():
            if value.get("callers") == "postgres_clients":
                matches = postgres_publication(selected_record, label, value)
                require(len(matches) == 1, "postgres_clients requires the exact planned PostgreSQL provider")
                publication(value | {"callers": matches[0]["callers"]})
            else:
                exposure, callers, ingress = publication(value, allow_ingress_only=allow_ingress_only)
                if bridge:
                    require(
                        exposure == "private" and not callers and ingress,
                        "all publications on a dedicated ingress bridge must use private ingress without local callers",
                    )
            key = (value.get("protocol", "tcp"), value["published"])
            require(key not in seen, "duplicate publication aliases must be consolidated before automatic management")
            seen[key] = True
    for label, port in ports.items():
        if not managed or legacy_endpoints is not None:
            continue
        if port.get("callers") == "postgres_clients":
            endpoints.extend(deepcopy(postgres_publication(selected_record, label, port)))
            continue
        exposure, callers, ingress = publication(port, allow_ingress_only=allow_ingress_only)
        if exposure == "public":
            continue
        caller_keys = sorted(resolve(name) for name in callers)
        callers = [caller_service(name) for name in caller_keys]
        require(
            all(records[c]["network_mode"] != "host" for c in caller_keys if c in records),
            "new host-network callers require an explicit verified socket/cgroup binding; automatic shared host UID authorisation is unsupported",
        )
        for host in selected_record["hosts"]:
            require(host in identity_hosts or host in workers, f"{host}: unsupported private endpoint host")
            caller_host = host if host in identity_hosts else controller
            for caller in caller_keys:
                if caller in local_entries:
                    require(
                        host == selected_record["hosts"][0] and host in identity_hosts,
                        "local callers require a verified local identity host",
                    )
                    require(host in hostvars and controller in hostvars, "endpoint/controller inventory identity missing")
                    continue
                require(
                    records[caller]["hosts"] == [caller_host],
                    "private callers must have a verified local identity or use the existing mgt-to-worker boundary",
                )
                require(host in hostvars and controller in hostvars, "endpoint/controller inventory identity missing")
            if cfg.get("runtime", "docker") == "docker" and cfg.get("deploy", {}).get("type", "swarm") == "swarm":
                require(port.get("mode") == "host", "private Swarm publications require explicit host mode")
            endpoint = {
                "ids": [f"{selected}/{label}"],
                "service": selected_record["service"],
                "port": port["published"],
                "destination": port["target"],
                "callers": callers,
                "purpose": "declared private publication",
                "host": host,
            }
            if ingress:
                endpoint["ingress"] = deepcopy(ingress)
            if port.get("protocol") == "udp":
                endpoint["protocol"] = "udp"
            if bridge:
                endpoint["bridge"] = bridge["interface"]
            endpoints.append(endpoint)
    require(
        legacy_endpoints is not None or not managed or all("exposure" in port for port in ports.values()),
        "every publication must explicitly declare exposure",
    )
    if legacy_endpoints is not None:
        endpoints = deepcopy(legacy_endpoints)
        declared = {(v["published"], v["target"]) for v in ports.values()}
        require(
            all((e["port"], e["destination"]) in declared and e["host"] in selected_record["hosts"] for e in endpoints),
            "legacy protected endpoint differs from its effective publication",
        )
    if managed and cfg.get("runtime") == "docker":
        require(cfg.get("deploy", {}).get("type", "swarm") in {"swarm", "container"}, "unsupported Docker deployment type")
        if cfg.get("deploy", {}).get("type", "swarm") == "swarm":
            require(cfg.get("deploy", {}).get("mode", "replicated") in {"global", "replicated"}, "unsupported Swarm deployment mode")
            require(
                cfg.get("deploy", {}).get("mode", "replicated") == "global" or cfg.get("deploy", {}).get("replicas", 1) == 1,
                "automatic Swarm verification supports one replica or one global task per declared host",
            )
        stack = cfg.get("stack", selected_record["service"])
        peers = [
            n
            for n, c in catalog.items()
            if n != selected
            and n in records
            and c.get("runtime", "docker") == "docker"
            and c.get("stack", records.get(n, {}).get("service")) == stack
            and (cfg.get("deploy", {}).get("type", "swarm") == "swarm" or set(records[n]["hosts"]) & set(selected_record["hosts"]))
        ]
        require(
            not peers,
            "automatic protected operations on shared Docker projects/stacks are unsupported; split the project or use the scoped recovery workflow",
        )
    # Provider access is inverse publication ownership: only this selected
    # logical client is contributed, never the provider's entire desired ACL.
    providers = []
    if include_providers:
        for name, record in records.items():
            if name == selected:
                continue
            entry = catalog[name]
            values = entry.get("ports", {})
            values = list(values.values()) if isinstance(values, dict) else values
            explicit = any("exposure" in value or "callers" in value for value in values)
            if explicit:
                available = []
                provider_ports = entry.get("ports", {})
                provider_ports = dict(enumerate(provider_ports)) if isinstance(provider_ports, list) else provider_ports
                for label, value in provider_ports.items():
                    if not isinstance(value, Mapping) or ("exposure" not in value and "callers" not in value):
                        continue
                    if value.get("callers") == "postgres_clients":
                        available.extend(postgres_publication(record, label, value))
                        continue
                    if not isinstance(value.get("callers"), list) or not any(
                        selected == resolve_known_caller(caller) for caller in value["callers"]
                    ):
                        continue
                    exposure, declared_callers, ingress = publication(value)
                    if exposure != "private":
                        continue
                    if not any(
                        selected_record["service"] == caller
                        or (resolve_known_caller(caller) is not None and selected == resolve_known_caller(caller))
                        for caller in declared_callers
                    ):
                        continue
                    for host in record["hosts"]:
                        available.append(
                            {
                                "ids": [f"{name}/{label}"],
                                "service": record["service"],
                                "port": value["published"],
                                "destination": value["target"],
                                "callers": [selected_record["service"]],
                                "purpose": "declared private publication",
                                "host": host,
                            }
                        )
            else:
                available = [e for e in (provider_endpoints or []) if e["service"] == record["service"] and e["host"] in record["hosts"]]
            wanted = []
            for endpoint in available:
                if selected_record["service"] in endpoint["callers"]:
                    if (not explicit or endpoint.get("purpose") == "declared PostgreSQL applications and recovery") and any(
                        value.endswith("/postgres") for value in endpoint["ids"]
                    ):
                        if selected_record["hosts"] != [controller] or not (pg_enabled or pg_client):
                            continue  # Retain verified worker-local/elsewhere contracts.
                        provider_ip = hostvars[endpoint["host"]]["local_ip"] if "host" in pg_config else None
                        if not postgres_destination_matches(pg_config, controller, endpoint["host"], endpoint["port"], provider_ip):
                            continue
                    provider_host = endpoint["host"]
                    caller_host = provider_host if provider_host in identity_hosts else controller
                    require(selected_record["hosts"] == [caller_host], "automatic provider access requires a verified client identity")
                    require(
                        selected_record["network_mode"] != "host",
                        "automatic provider access cannot authorise shared host-network identities",
                    )
                    wanted.append(deepcopy(endpoint) | {"callers": [selected_record["service"]]})
            if wanted:
                providers.append({"runtime": record, "endpoints": wanted})
        if (pg_enabled or pg_client) and selected_record["hosts"] == [controller] and pg_controller_local:
            require(
                any(
                    e["port"] == pg_config.get("port", 5432) and any(i.endswith("/postgres") for i in e["ids"])
                    for p in providers
                    for e in p["endpoints"]
                ),
                "no declared protected PostgreSQL provider matches this client's host/port; declare and deploy the provider first",
            )
        managed = managed or bool(providers)
    managed = managed or bool(egress)
    # A disabled or removed access-only declaration must still reach provider
    # reconciliation so a previously contributed grant can be withdrawn.
    access_only = False
    if (
        not ports
        and not endpoints
        and not egress
        and not providers
        and pg_declared
        and pg_controller_local
        and selected_record["hosts"] == [controller]
    ):
        managed = True
        access_only = True
    access_hosts = {e["host"] for provider in providers for e in provider["endpoints"]}
    local_identity = len(selected_record["hosts"]) == 1 and selected_record["hosts"][0] in identity_hosts
    probe_host = selected_record["hosts"][0] if local_identity else controller
    if local_identity:
        access_hosts.add(probe_host)
    caller_names = sorted({n for e in endpoints for n in e["callers"]} | {n for e in egress for n in e["callers"]})

    def caller_record(name):
        found = next(
            (
                record
                for record in records.values()
                if record["service"] == name and record["hosts"] == [probe_host] and record["network_mode"] != "host"
            ),
            None,
        )
        if found is not None:
            return found
        if name in local_entries:
            return {"binding": deepcopy(local_entries[name]), "legacy": False, "name": name}
        return {"binding": None, "legacy": True, "name": name}

    result = {
        "providers": providers,
        "access_hosts": sorted(access_hosts),
        "managed": managed,
        "service": selected,
        "runtime": selected_record,
        "endpoints": endpoints,
        "egress": egress,
        "callers": {name: caller_record(name) for name in caller_names},
        "controller": controller,
        "probe_host": probe_host,
        "hosts": selected_record["hosts"],
        "inventory": {h: hostvars[h]["local_ip"] for h in set(selected_record["hosts"] + [controller]) | access_hosts},
        "profile": {h: "mgt" if h in identity_hosts else "workers" for h in set(selected_record["hosts"]) | access_hosts},
        "metadata": deepcopy(cfg),
    }
    if access_only:
        result["access_only"] = True
    return result
