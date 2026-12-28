"""Scoped policy union transactions for service operations.

The reservation lives in the existing policy, not in an acceptance registry.
It prevents two operations on one service from crossing their stop/start windows.
Every transaction rereads the latest union while holding the helper writer lock.
"""

import hashlib
import json
import re
from copy import deepcopy


class ReservationConflict(ValueError):
    """An unfinished operation must be inspected before another can start."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def endpoint_key(endpoint):
    return endpoint["port"]


def merge(current, request, phase, token, baseline_ports=None):
    """Pure union planning. Never restore a previously read whole-policy snapshot."""
    require(phase in {"stage", "prepare_remove", "finish", "remove"}, "unsupported lifecycle phase")
    profile, service = request["profile"], request["service"]
    policy = deepcopy(current)
    records = policy.setdefault("managed_services", {})
    saved = records.get(service, {})
    existing_egress = deepcopy(policy.get("egress", []))
    desired_egress = deepcopy(request.get("egress", []))
    other_egress = [entry for entry in existing_egress if entry.get("owner") != service]
    if saved.get("runtime"):
        require(
            saved["runtime"]["hosts"] == request["runtime"]["hosts"] and saved["runtime"]["binding"] == request["runtime"]["binding"],
            "provider placement/runtime identity changed; use a reviewed ownership/placement transition before ordinary maintenance",
        )
    contract = fingerprint({k: v for k, v in request.items() if k != "source_addresses"})
    if phase in {"stage", "prepare_remove"}:
        matching_removal = request.get("action") == "remove" and saved.get("declaration") == fingerprint(
            {k: v for k, v in request.items() if k not in {"action", "source_addresses"}}
        )
        if saved.get("pending") and saved.get("token") != token and not matching_removal:
            raise ReservationConflict(
                "service has an unfinished operation; inspect its runtime and retry with the recorded operation token"
            )
    else:
        require(
            saved.get("token") == token and saved.get("contract") == contract, "service operation no longer matches its staged declaration"
        )
    if phase == "prepare_remove":
        # Reserve only installed ownership. Removal must never create endpoint
        # guards, accounts or persistence merely to inspect an absent writer.
        owned = saved.get("ports")
        if owned is None:
            owned = (
                [e["port"] for e in policy["endpoints"] if e["service"] == request["runtime"]["service"]]
                if profile == "mgt"
                else sorted(set(baseline_ports or []) & set(policy["ports"]))
            )
        records[service] = {
            **saved,
            "contract": contract,
            "token": token,
            "pending": True,
            "removing": True,
            "declaration": fingerprint({k: v for k, v in request.items() if k not in {"action", "source_addresses"}}),
            "ports": sorted(owned),
            "staged_ports": saved.get("staged_ports", []),
            "runtime": deepcopy(request["runtime"]),
        }
        return policy
    desired = deepcopy(request["endpoints"])
    if profile == "mgt":
        previous = [e for e in policy["endpoints"] if e["service"] == request["runtime"]["service"]]
        # Exact runtime names are unique on this host. Previously manual entries
        # are adopted only for this provider, preserving their legacy IDs.
        owned = sorted(set(saved.get("ports", [e["port"] for e in previous])) | set(saved.get("staged_ports", [])))
        if phase == "stage":
            for endpoint in desired:
                matches = [e for e in policy["endpoints"] if e["port"] == endpoint["port"]]
                require(len(matches) <= 1, "duplicate installed publication")
                if matches:
                    old = matches[0]
                    require(old["service"] == endpoint["service"], "publication is owned by another service")
                    require(old.get("protocol", "tcp") == endpoint.get("protocol", "tcp"), "remove the old protocol before changing it")
                    require(old.get("bridge") == endpoint.get("bridge"), "remove the old bridge publication before changing its interface")
                    old["callers"] = sorted(set(old["callers"]) | set(endpoint["callers"]))
                    old["ids"] = sorted(set(old["ids"]) | set(endpoint["ids"]))
                    if "ingress" in endpoint:
                        old["ingress"] = deepcopy(endpoint["ingress"])
                else:
                    policy["endpoints"].append(endpoint)
            updates = deepcopy(request["callers"])
            selected_record = request["runtime"]
            if selected_record["hosts"] == [request["host"]] and selected_record.get("network_mode") != "host":
                for name in {service, selected_record["service"]} & policy["callers"].keys():
                    updates[name] = selected_record
            for name, record in updates.items():
                binding = record["binding"]
                if binding is None:
                    require(bool(policy["callers"].get(name)), "legacy native/remote caller has no verified installed binding: " + name)
                    continue
                bindings = policy["callers"].setdefault(name, [])
                # Preserve accepted and rollback bindings. Add only the exact
                # canonical runtime identity, never a shared subnet or root UID.
                if binding not in bindings:
                    bindings.append(deepcopy(binding))
            stage_egress = other_egress + [entry for entry in existing_egress if entry.get("owner") == service]
            for entry in desired_egress:
                stage_egress = [old for old in stage_egress if old.get("ids") != entry.get("ids")]
                stage_egress.append(deepcopy(entry))
            if stage_egress:
                policy["egress"] = stage_egress
            else:
                policy.pop("egress", None)
            record = request["runtime"]
            principal = policy.setdefault("principals", {}).setdefault(record["service"], {})
            principal.update(
                inventory_hosts=request["host"],
                future_runtime=record["binding"]["runtime"],
                future_account=record["binding"].get("account"),
            )
        else:
            keep = [e for e in policy["endpoints"] if e["port"] not in owned + saved.get("staged_ports", [])]
            if phase == "finish":
                for endpoint in desired:
                    old = next((e for e in previous if e["port"] == endpoint["port"]), None)
                    if old:
                        endpoint["ids"] = sorted(set(old["ids"]) | set(endpoint["ids"]))
                    # A provider's explicit caller declaration can adopt an
                    # earlier client contribution as shared provider ownership.
                    if endpoint.get("purpose") == "declared private publication":
                        for value in records.values():
                            access = value.get("access", {})
                            if value.get("runtime", {}).get("service") in endpoint["callers"]:
                                access["ports"] = [port for port in access.get("ports", []) if port != endpoint["port"]]
                    contributions = {
                        value["runtime"]["service"]
                        for value in records.values()
                        if endpoint["port"] in value.get("access", {}).get("ports", [])
                    }
                    endpoint["callers"] = sorted(set(endpoint["callers"]) | contributions)
                    keep.append(endpoint)
            policy["endpoints"] = keep
            final_egress = other_egress + desired_egress if phase == "finish" else other_egress
            if final_egress:
                policy["egress"] = final_egress
            else:
                policy.pop("egress", None)
            referenced = {name for e in keep for name in e["callers"]} | {
                name for entry in policy.get("egress", []) for name in entry["callers"]
            }
            # Only mechanically added bindings are eligible for pruning. Never
            # discard retained acceptance, operator or rollback evidence.
            for name in list(policy["callers"]):
                if name not in referenced:
                    policy["callers"][name] = [b for b in policy["callers"][name] if b.get("kind") != "service"]
                    if not policy["callers"][name]:
                        del policy["callers"][name]
        policy["endpoints"].sort(key=endpoint_key)
    else:
        require(policy.get("sources_verified") is True, "worker source path has not been verified")
        require(
            request.get("sources") is None or set(policy["sources"]) == set(request["sources"]),
            "worker source declaration changed; verify the actual caller source before applying protection",
        )
        ports = set(policy["ports"])
        owned = sorted(set(saved.get("ports", [])) | set(saved.get("staged_ports", [])))
        # Existing manual worker ports have no provider ownership. Adopt only
        # the desired ports; never infer ownership of other accepted entries.
        if not saved:
            owned = sorted(set(baseline_ports or []) & ports)
        if phase == "stage":
            for name, record in records.items():
                if name != service:
                    require(
                        not set(e["port"] for e in desired) & set(record.get("staged_ports", record.get("ports", []))),
                        "worker publication is owned by another service",
                    )
            ports.update(e["port"] for e in desired)
        else:
            ports.difference_update(owned + saved.get("staged_ports", []))
            if phase == "finish":
                ports.update(e["port"] for e in desired)
        policy["ports"] = sorted(ports)
    policy["lifecycle"] = True
    if phase == "remove":
        records[service] = {
            **({"access": saved["access"]} if "access" in saved else {}),
            "contract": contract,
            "token": token,
            "pending": True,
            "removing": True,
            "declaration": fingerprint({k: v for k, v in request.items() if k not in {"action", "source_addresses"}}),
            "ports": owned,
            "staged_ports": saved.get("staged_ports", []),
            "runtime": deepcopy(request["runtime"]),
        }
    else:
        records[service] = {
            **({"access": saved["access"]} if "access" in saved else {}),
            "contract": contract,
            "declaration": fingerprint({k: v for k, v in request.items() if k not in {"action", "source_addresses"}}),
            "token": token,
            "pending": phase == "stage",
            "ports": owned if phase == "stage" else sorted(e["port"] for e in desired),
            "staged_ports": sorted(e["port"] for e in desired),
            "runtime": deepcopy(request["runtime"]),
        }
    return policy


def transact(store, request, phase, token, runtime):
    """All current-state validation and policy writes share the reconciler lock.

    store methods implement the existing profile's kernel and persistence
    contract. A failed apply deliberately leaves staged protection and its
    reservation for scoped recovery; no stale snapshot is written back.
    """
    with store.lock():
        current = store.read()
        store.validate(current)
        require(
            current["inventory_host"] == request["host"] and current["inventory_address"] == request["address"],
            "installed policy belongs to a different inventory host/address",
        )
        if phase == "activate":
            saved = current.get("managed_services", {}).get(request["service"], {})
            require(saved.get("token") == token, "activation does not belong to this operation")
            store.test(current, request, "activate")
            return store.apply(current, request, "stage") or {"changed": False, "families": [4, 6]}
        if phase == "cancel":
            saved = current.get("managed_services", {}).get(request["service"], {})
            require(saved.get("token") == token, "cannot cancel another operation's reservation")
            if saved.get("containment_failed") or saved.get("manager_containment_failed"):
                raise ReservationConflict("cannot cancel while containment remains unproved; use scoped recovery")
            if not saved.get("pending"):
                return {"changed": False, "families": [4, 6], "protection_retained": True}
            saved.update(pending=False, failed=True, failed_stage=True)
            store.write(current)
            return {"changed": False, "families": [4, 6], "protection_retained": True}
        if phase == "abort":
            saved = current.get("managed_services", {}).get(request["service"], {})
            require(saved.get("token") == token, "cannot release another operation's reservation")
            if request.get("containment_verified") is False:
                saved.update(pending=True, failed=True, containment_failed=True, manager_containment_failed=True)
                store.write(current)
                raise ValueError("manager task containment was not proved; reservation/protection retained; use scoped remove/recovery")
            try:
                runtime("absent")
            except (OSError, ValueError, RuntimeError):
                saved.update(pending=True, failed=True, containment_failed=True)
                store.write(current)
                raise
            current["managed_services"][request["service"]].update(
                pending=False, failed=True, containment_failed=False, manager_containment_failed=False
            )
            store.test(current, request, "abort")
            store.write(current)
            store.apply(current, request, "stage")
            return {"changed": False, "families": [4, 6], "protection_retained": True}
        # Reject a competing reservation before inspecting a potentially
        # half-applied stage. Only its own exact operation may resume that stage.
        baseline = runtime("dependencies") if phase in {"stage", "prepare_remove"} else {}
        saved = current.get("managed_services", {}).get(request["service"], {})
        require(
            phase != "stage" or not saved.get("manager_containment_failed"),
            "manager containment remains unproved; use scoped remove/recovery before redeployment",
        )
        if phase == "stage" and saved.get("containment_failed"):
            require(
                saved.get("declaration") == fingerprint({k: v for k, v in request.items() if k not in {"action", "source_addresses"}}),
                "failed containment declaration changed; use scoped remove/recovery before redeployment",
            )
            runtime("absent")
            saved["pending"] = False
        candidate = merge(current, request, phase, token, (baseline or {}).get("baseline_ports", []))
        if phase == "prepare_remove":
            saved = current.get("managed_services", {}).get(request["service"], {})
            store.audit(current, recovering=bool(saved.get("removing")))
            store.write(candidate)
            return {"changed": False, "families": [4, 6], "protection_retained": True}
        if phase == "stage":
            saved = current.get("managed_services", {}).get(request["service"], {})
            store.audit(current, recovering=saved.get("pending") and (saved.get("token") == token or request.get("action") == "remove"))
        elif phase == "remove":
            runtime("absent")
            saved = current.get("managed_services", {}).get(request["service"], {})
            retired = sorted(set(saved.get("ports", []) + saved.get("staged_ports", [])))
            if retired:
                runtime(("obsolete_absent", retired))
        elif phase == "finish":
            runtime("healthy")
            saved = current.get("managed_services", {}).get(request["service"], {})
            obsolete = sorted(
                set(saved.get("ports", []))
                - {
                    p[0]
                    for p in request["runtime"].get("all_publications", request["runtime"].get("publications", []))
                    if p[2] == "tcp" or (request["profile"] == "mgt" and p[2] == "udp")
                }
            )
            if obsolete:
                runtime(("obsolete_absent", obsolete))
        store.validate(candidate)
        # Both families are tested before any file or kernel writes.
        store.test(candidate, request, phase)
        if phase != "remove" and candidate == current and not (phase == "stage" and saved.get("pending")):
            store.audit(current)
            return {"changed": False, "families": [4, 6]}
        try:
            store.prepare(candidate)
            store.write(candidate)
            applied = store.apply(candidate, request, phase) or {}
        except (OSError, ValueError, RuntimeError):
            # A stage error is returned before the adapter can start/change a
            # writer. Release only this reservation, retaining every deny guard
            # and reading the latest union again rather than restoring a snapshot.
            if phase == "stage":
                try:
                    retained = store.read()
                    saved = retained.get("managed_services", {}).get(request["service"], {})
                    if saved.get("token") == token:
                        saved.update(pending=False, failed=True, failed_stage=True)
                        store.write(retained)
                except (OSError, ValueError, RuntimeError):
                    pass  # Keep the original error; an incomplete reservation remains visible.
            raise
        if phase != "stage":
            store.audit(candidate)
        if phase == "remove":
            referenced = any(request["runtime"]["service"] in e.get("callers", []) for e in candidate.get("endpoints", []))
            if referenced:
                # Keep the exact logical client's retirement proof while its
                # bindings remain referenced. Missing identities produce no
                # allow rules; reappearing identities must resolve normally.
                candidate["managed_services"][request["service"]].update(
                    pending=False, removing=False, removed=True, ports=[], staged_ports=[]
                )
            else:
                if not candidate["managed_services"][request["service"]].get("access"):
                    candidate["managed_services"].pop(request["service"], None)
            store.write(candidate)
        return {
            "changed": {k: v for k, v in candidate.items() if k != "managed_services"}
            != {k: v for k, v in current.items() if k != "managed_services"}
            or applied.get("changed", False),
            "families": [4, 6],
        }


def access_transact(store, request, phase, token, runtime):
    """Contribute only one client's declared access to already running providers.

    Each host commits independently under its existing writer lock. Failed or
    interrupted operations retain their scoped contributions and record failure;
    retries reread the union. No provider runtime is changed and no old snapshot
    can erase another operation's update.
    """
    require(
        phase in {"access_inspect", "access_stage", "access_activate", "access_finish", "access_remove", "access_abort", "access_cancel"},
        "unsupported provider-access phase",
    )
    with store.lock():
        current = store.read()
        store.validate(current)
        require(
            current["inventory_host"] == request["host"] and current["inventory_address"] == request["address"],
            "provider policy inventory identity differs",
        )
        if not request["providers"] and not current.get("managed_services", {}).get(request["service"], {}).get("access"):
            return {"changed": False, "families": [4, 6]}
        saved_access = current.get("managed_services", {}).get(request["service"], {}).get("access", {})
        if phase == "access_cancel":
            # Preflight cancellation releases only its token. It neither needs
            # a healthy provider nor repairs rules: writers and protection stay.
            if not saved_access:
                return {"changed": False, "families": [4, 6]}
            require(
                saved_access.get("token") == token and saved_access.get("declaration") == fingerprint(request["providers"]),
                "client access no longer belongs to this operation",
            )
            if saved_access.get("pending") is not True:
                return {"changed": False, "families": [4, 6], "protection_retained": True}
            saved_access.update(pending=False, failed=True)
            store.write(current)
            return {"changed": True, "families": [4, 6], "protection_retained": True}
        store.audit(
            current,
            recovering=bool(
                saved_access.get("failed")
                and (
                    saved_access.get("token") == token
                    or (phase == "access_stage" and saved_access.get("declaration") == fingerprint(request["providers"]))
                    or (phase == "access_remove" and saved_access.get("withdrawing"))
                )
            ),
        )
        principal = current.get("principals", {}).get(request["runtime"]["service"], {})
        binding = request["runtime"]["binding"]
        require(
            not principal.get("future_account") or principal["future_account"] == binding.get("account"),
            "client account changed; use a reviewed identity transition",
        )
        require(
            not principal.get("future_runtime") or principal["future_runtime"] == binding.get("runtime"),
            "client runtime changed; use a reviewed identity transition",
        )
        for provider in request["providers"]:
            for owned in current.get("managed_services", {}).values():
                identity = owned.get("runtime", {})
                if identity.get("service") == provider["runtime"]["service"]:
                    require(
                        identity["binding"] == provider["runtime"]["binding"] and identity["hosts"] == provider["runtime"]["hosts"],
                        "provider runtime ownership/placement differs",
                    )
            if phase != "access_remove" and not (phase == "access_inspect" and request.get("action") == "remove"):
                runtime(("provider", provider["runtime"]))
            for endpoint in provider["endpoints"]:
                if request["profile"] == "workers":
                    require(endpoint["port"] in current["ports"], "provider publication is not protected; deploy the provider first")
                else:
                    installed = [e for e in current["endpoints"] if e["port"] == endpoint["port"]]
                    require(
                        len(installed) == 1 and all(installed[0][k] == endpoint[k] for k in ["service", "destination"]),
                        "provider publication missing or changed; deploy the provider first",
                    )
                    require(set(endpoint["ids"]) <= set(installed[0]["ids"]), "provider endpoint ownership differs")
                    owner = next(
                        (
                            v
                            for v in current.get("managed_services", {}).values()
                            if v.get("runtime", {}).get("service") == endpoint["service"] and v.get("pending")
                        ),
                        None,
                    )
                    require(owner is None, "provider operation is unfinished; retry after it completes")
        if request["profile"] == "workers":
            require(
                request.get("sources") is None or set(request["sources"]) == set(current["sources"]),
                "worker source declaration changed; repeat scoped source verification",
            )
        if phase == "access_inspect" or request["profile"] == "workers":
            # Worker protection is a verified remote-source boundary. A local
            # UID binding cannot be exported to another machine.
            return {"changed": False, "families": [4, 6]}
        candidate = deepcopy(current)
        candidate["lifecycle"] = True
        records = candidate.setdefault("managed_services", {})
        if phase in {"access_remove", "access_cancel", "access_abort"} and not records.get(request["service"], {}).get("access"):
            return {"changed": False, "families": [4, 6]}
        record = records.setdefault(request["service"], {"runtime": deepcopy(request["runtime"])})
        require(
            record.get("runtime", {}).get("binding") == request["runtime"]["binding"]
            and record["runtime"]["hosts"] == request["runtime"]["hosts"],
            "client runtime identity/placement changed",
        )
        access = record.setdefault("access", {"ports": [], "bindings": []})
        declaration = fingerprint(request["providers"])
        if phase == "access_stage":
            require(
                (not access.get("pending") or access.get("token") == token) and (not record.get("pending") or record.get("token") == token),
                "client has an unfinished provider/service operation; inspect it or use scoped remove before retry",
            )
            access.update(token=token, declaration=declaration, pending=True)
            for provider in request["providers"]:
                for endpoint in provider["endpoints"]:
                    installed = next(e for e in candidate["endpoints"] if e["port"] == endpoint["port"])
                    caller = request["runtime"]["service"]
                    if caller not in installed["callers"]:
                        installed["callers"].append(caller)
                        installed["callers"].sort()
                        access["ports"] = sorted(set(access["ports"]) | {endpoint["port"]})
            caller = request["runtime"]["service"]
            bindings = candidate["callers"].setdefault(caller, [])
            binding = request["runtime"]["binding"]
            if binding not in bindings:
                bindings.append(deepcopy(binding))
                if binding not in access["bindings"]:
                    access["bindings"].append(deepcopy(binding))
        elif phase in {"access_activate", "access_abort"}:
            require(
                access.get("token") == token and access.get("declaration") == declaration,
                "client access no longer belongs to this operation",
            )
            if phase == "access_abort":
                runtime("absent")
                access.update(pending=False, failed=True)
                # Retained permission has no fabricated bridge identity. Keep
                # existing rollback bindings and deny absent dynamic clients.
        elif phase in {"access_finish", "access_remove"}:
            if phase == "access_finish":
                require(
                    access.get("token") == token and access.get("declaration") == declaration,
                    "client access no longer belongs to this operation",
                )
                runtime("healthy")
                access.update(pending=False, failed=False)
            else:
                runtime("absent")
                access["token"] = token
            desired_ports = {e["port"] for p in request["providers"] for e in p["endpoints"]} if phase == "access_finish" else set()
            obsolete = set(access.get("ports", [])) - desired_ports
            caller = request["runtime"]["service"]
            owned = access.get("bindings", [])
            retained = [b for b in candidate["callers"].get(caller, []) if b not in owned]
            # Identity retention does not confer permission ownership. Only
            # contributed ports are withdrawn; baseline/provider-owned grants
            # have never been added to this list (or were explicitly adopted).
            for endpoint in candidate["endpoints"]:
                if endpoint["port"] in obsolete:
                    endpoint["callers"] = [c for c in endpoint["callers"] if c != caller]
                    require(endpoint["callers"], "removing this caller would leave an invalid provider ACL; update its declaration first")
            # A baseline/shared reference keeps its mechanical identity too.
            referenced = any(caller in e["callers"] for e in candidate["endpoints"]) or any(
                caller in e["callers"] for e in candidate.get("egress", [])
            )
            if not referenced:
                if retained:
                    candidate["callers"][caller] = retained
                else:
                    candidate["callers"].pop(caller, None)
            # Keep ownership through kernel application and audit. A partial
            # write/apply failure must leave enough evidence for a later retry.
            if obsolete:
                access["withdrawing"] = sorted(obsolete)
            else:
                access.pop("withdrawing", None)
        store.validate(candidate)
        test_phase = "finish" if phase == "access_finish" else "activate"
        store.test(candidate, request, test_phase)
        if candidate == current and phase not in {"access_stage", "access_activate", "access_remove"} and not access.get("withdrawing"):
            return {"changed": False, "families": [4, 6]}
        try:
            store.prepare(candidate)
            store.write(candidate)
            applied = store.apply(candidate, request, "finish" if phase == "access_finish" else "stage") or {}
            store.audit(candidate)
            if phase in {"access_finish", "access_remove"}:
                access["ports"] = sorted(set(access.get("ports", [])) - set(access.pop("withdrawing", [])))
                if phase == "access_remove":
                    record.pop("access", None)
                    if not record.get("ports") and not record.get("staged_ports") and not referenced:
                        records.pop(request["service"], None)
                store.write(candidate)
        except (OSError, ValueError, RuntimeError):
            retained = store.read()
            saved = retained.get("managed_services", {}).get(request["service"], {}).get("access", {})
            if saved.get("token") == token:
                saved.update(pending=False, failed=True)
                store.write(retained)
            raise
        return {
            "changed": candidate != current or applied.get("changed", False),
            "families": [4, 6],
            "pending_activation": phase == "access_stage",
        }


def install_union(current, proposed, profile):
    """Administrative installation may extend/repair, never drop live ownership.

    It cannot overwrite declaration-backed endpoints or an in-flight service
    operation. Ordinary service changes must use their adapter lifecycle.
    """
    require(
        current["inventory_host"] == proposed["inventory_host"]
        and current["inventory_address"] == proposed["inventory_address"]
        and current["backend"] == proposed["backend"],
        "installed policy inventory/backend differs",
    )
    require(
        not any(v.get("pending") or v.get("access", {}).get("pending") for v in current.get("managed_services", {}).values()),
        "a service operation is unfinished; do not overwrite its policy",
    )
    result = deepcopy(current)
    if profile == "mgt":
        for endpoint in proposed["endpoints"]:
            matches = [e for e in result["endpoints"] if e["port"] == endpoint["port"]]
            if matches:
                require(matches == [endpoint], "existing endpoint differs; use its normal service operation to reconcile it")
            else:
                result["endpoints"].append(deepcopy(endpoint))
        for name, bindings in proposed["callers"].items():
            for binding in bindings:
                target = result["callers"].setdefault(name, [])
                if binding not in target:
                    target.append(deepcopy(binding))
        for name, principal in proposed.get("principals", {}).items():
            require(
                name not in result.get("principals", {}) or result["principals"][name] == principal,
                "installed caller/provider declaration differs; reconcile through the service lifecycle",
            )
            result.setdefault("principals", {})[name] = deepcopy(principal)
        result["endpoints"].sort(key=endpoint_key)
        validate_rollback_retirements(result)
    else:
        require(set(result["sources"]) == set(proposed["sources"]), "worker source changes require explicit source re-verification")
        result["ports"] = sorted(set(result["ports"]) | set(proposed["ports"]))
    return result


SWARM_RECEIPTS = "retired_swarm_bindings"
COMPOSE_RECEIPTS = "retired_compose_bindings"
ROLLBACK_RECEIPT_FIELDS = (SWARM_RECEIPTS, COMPOSE_RECEIPTS)
INFISICAL_COMPOSE = {"project": "infisical", "service": "infisical"}


def docker_rollback_identity(binding):
    if binding.get("runtime") != "docker":
        return None
    compose = binding.get("compose")
    if isinstance(compose, dict) and set(compose) == {"project", "service"} and all(isinstance(v, str) for v in compose.values()):
        return COMPOSE_RECEIPTS, f"{compose['project']}/{compose['service']}"
    if "compose" not in binding and isinstance(selector := binding.get("selector"), str):
        return SWARM_RECEIPTS, selector
    return None


def removed_compose_id(binding, service):
    retirement = binding.get("retirement")
    if (
        service == "infisical"
        and binding.get("compose") == INFISICAL_COMPOSE
        and "selector" not in binding
        and isinstance(retirement, dict)
        and set(retirement) == {"removal_verified", "container_id"}
        and retirement["removal_verified"] is True
        and isinstance(container_id := retirement["container_id"], str)
        and re.fullmatch(r"[a-f0-9]{64}", container_id)
    ):
        return container_id
    return None


def validate_rollback_retirements(policy):
    """Bind receipts to Docker selectors even under another caller or container ID."""
    records = {}
    for field in ROLLBACK_RECEIPT_FIELDS:
        entries = policy.get(field, {})
        require(isinstance(entries, dict), "invalid Docker rollback retirement records")
        for selector, record in entries.items():
            require(
                isinstance(record, dict)
                and {"service", "binding", "approval", "recovery"} <= record.keys()
                and not record.keys() - {"service", "binding", "approval", "recovery", "reenrollment_approval"}
                and isinstance(record["binding"], dict),
                "invalid Docker rollback retirement receipt",
            )
            binding = record["binding"]
            require(
                docker_rollback_identity(binding) == (field, selector)
                and binding.get("kind") == "container"
                and binding.get("phase") == "docker"
                and (field == SWARM_RECEIPTS or removed_compose_id(binding, record["service"]) is not None),
                "invalid retained Docker rollback binding",
            )
            records[field, selector] = record
    if not records:
        return
    for service, bindings in policy["callers"].items():
        for binding in bindings:
            identity = docker_rollback_identity(binding)
            if identity not in records:
                continue
            record = records[identity]
            require(
                record.get("reenrollment_approval") and record["service"] == service and record["binding"] == binding,
                "retired Docker rollback binding requires explicit re-enrollment: " + identity[1],
            )


def docker_rollback_transact(store, operation, verify):
    """Publish one policy whose exact withdrawals and receipts commit together."""
    require(isinstance(operation, dict) and set(operation) == {"action", "approval", "bindings"}, "invalid Docker rollback binding request")
    action, approval, bindings = operation["action"], operation["approval"], operation["bindings"]

    def reference(value):
        return isinstance(value, str) and 0 < len(value) <= 300 and value.isprintable() and value == value.strip()

    require(
        action in ("retire", "reenroll") and reference(approval) and isinstance(bindings, dict) and bool(bindings),
        "select retire or reenroll with an operator approval reference and exact Docker bindings",
    )
    identities = {}
    for service, item in bindings.items():
        require(
            isinstance(service, str)
            and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", service)
            and isinstance(item, dict)
            and isinstance(item.get("sha256"), str)
            and re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
            and reference(item.get("recovery")),
            "each request needs the exact Docker identity, binding SHA-256 and recovery reference",
        )
        if set(item) == {"selector", "sha256", "recovery"}:
            selector = item["selector"]
            require(isinstance(selector, str) and re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", selector), "invalid Swarm rollback selector")
            identities[service] = (SWARM_RECEIPTS, selector)
        else:
            require(
                set(item) == {"compose", "container_id", "sha256", "recovery"}
                and service == "infisical"
                and item["compose"] == INFISICAL_COMPOSE
                and isinstance(item["container_id"], str)
                and re.fullmatch(r"[a-f0-9]{64}", item["container_id"]),
                "Compose rollback requires the exact infisical/infisical pair and recorded full container ID",
            )
            identities[service] = (COMPOSE_RECEIPTS, "infisical/infisical")
    require(len(set(identities.values())) == len(bindings), "duplicate Docker rollback selector")

    with store.lock():
        require(store.policy_path.is_file(), "Docker rollback changes require an installed mgt firewall policy")
        current = store.read()
        require(
            current["inventory_host"] == store.request["host"] and current["inventory_address"] == store.request["address"],
            "installed policy inventory differs from the approved controller",
        )
        store.validate(current)
        require(
            not any(
                v.get("pending") or v.get("removing") or v.get("access", {}).get("pending")
                for v in current.get("managed_services", {}).values()
            ),
            "a service operation is unfinished; retry after it is reconciled",
        )
        candidate = deepcopy(current)
        proofs = {}
        for service, item in bindings.items():
            field, selector = identities[service]
            records = candidate.setdefault(field, {})
            require(
                any(service in e["callers"] for e in current["endpoints"])
                and not any(
                    v.get("runtime", {}).get("service") == service and v.get("removed")
                    for v in current.get("managed_services", {}).values()
                ),
                "Docker rollback requires an active logical caller: " + service,
            )
            record = records.get(selector)
            installed = candidate["callers"].get(service, [])
            matching = [b for b in installed if docker_rollback_identity(b) == (field, selector)]
            if matching:
                require(len(matching) == 1, "ambiguous retained Docker rollback binding: " + selector)
                binding = matching[0]
            else:
                require(record is not None, "missing retained Docker rollback binding: " + selector)
                binding = record["binding"]
            if field == COMPOSE_RECEIPTS:
                require(
                    removed_compose_id(binding, service) == item["container_id"],
                    "Compose rollback requires the recorded full container ID and removal_verified: true",
                )
            require(
                binding.get("kind") == "container"
                and binding.get("phase") == "docker"
                and binding.get("runtime") == "docker"
                and binding.get("verified") is True
                and binding.get("restart_verified") is True
                and fingerprint(binding) == item["sha256"],
                "installed Docker rollback binding differs from the approved, verified binding: " + selector,
            )
            if record is not None:
                require(
                    record["service"] == service and record["binding"] == binding and record["recovery"] == item["recovery"],
                    "Docker rollback request differs from the retained retirement receipt: " + selector,
                )
            if action == "retire":
                if matching:
                    require(not record or record["approval"] != approval, "re-retirement requires a fresh approval reference")
                    installed.remove(binding)
                    records[selector] = {"service": service, "binding": binding, "approval": approval, "recovery": item["recovery"]}
                else:
                    require(
                        not record.get("reenrollment_approval") and record["approval"] == approval,
                        "retirement retry differs from the recorded approval: " + selector,
                    )
            else:
                require(record is not None and approval != record["approval"], "re-enrollment requires its own approval reference")
                if matching:
                    require(record.get("reenrollment_approval") == approval, "re-enrollment approval differs from the receipt")
                else:
                    require("reenrollment_approval" not in record, "re-enrolled Docker rollback binding is unexpectedly absent")
                    installed.append(binding)
                    record["reenrollment_approval"] = approval
            proofs[service] = binding
        store.validate(candidate)
        store.audit(current, unchanged=True)
        store.audit(candidate, unchanged=True)
        for service, binding in proofs.items():
            verify(current, service, binding)
        if candidate != current:
            # Rules and unit files already match. The existing atomic policy
            # writer leaves either the old or the new complete state on retry.
            store.write(candidate)
        installed = store.read()
        require(installed == candidate, "installed Docker rollback policy differs from the validated candidate")
        store.audit(installed, unchanged=True)
        return {"changed": candidate != current, "families": [4, 6], "action": action, "services": sorted(bindings)}


def future_caller(policy, name):
    """A new declaration can authorise an absent client without inventing its PID.

    Once its service has been managed, or a legacy accepted binding exists,
    disappearance is an error rather than a fresh-client bootstrap exception.
    """
    if any(value.get("runtime", {}).get("service") == name for value in policy.get("managed_services", {}).values()):
        return False
    bindings = policy.get("callers", {}).get(name, [])
    return bool(bindings) and all(binding.get("kind") == "service" for binding in bindings)


def deferred_caller(policy, message):
    name, _, reason = message.partition(": ")
    return reason.startswith(("no local running caller for docker:", "no local running caller for podman:")) and future_caller(policy, name)
