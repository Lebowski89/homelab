"""Run only the firewall-owned part of a normal service operation."""

import base64
import importlib.util
import json
import zlib
from pathlib import Path

from ansible.errors import AnsibleActionFail
from ansible.plugins.action import ActionBase
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1] / "roles/service_firewall"


def source_module(source, name):
    return (
        "import types\n"
        + name
        + " = types.ModuleType("
        + repr(name)
        + ")\n"
        + "exec(compile("
        + repr(source)
        + ", "
        + repr(name)
        + ", 'exec'), "
        + name
        + ".__dict__)\n"
    )


def remote_source(profile):
    spec = importlib.util.spec_from_file_location("lifecycle_bundle", ROOT / "files/bundle.py")
    bundle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle)
    installed_helper = bundle.bundled_helper(profile)
    helper = installed_helper
    # The helper is bundled exactly as at its persistent destination. Defining
    # __file__ keeps legacy imports and diagnostics working without a temp file.
    helper = (
        "__file__ = '/etc/skynet-lifecycle-inline.py'\n" + helper
        if "from __future__" not in helper
        else helper.replace(
            "from __future__ import annotations", "from __future__ import annotations\n__file__ = '/etc/skynet-lifecycle-inline.py'", 1
        )
    )
    source = source_module(helper, "helper")
    source += source_module((ROOT / "files/lifecycle.py").read_text(), "engine")
    source += source_module((ROOT / "files/lifecycle_remote.py").read_text(), "remote")
    source += "remote.policy_engine = engine\n"
    source += """
import json, sys
try:
    print(json.dumps(remote.run_lifecycle(engine, helper, json.load(sys.stdin)), sort_keys=True))
except remote.RuntimeImageMismatch as error:
    print(json.dumps({'failed': True, 'changed': False, 'runtime_retryable': False, 'msg': str(error)}))
except remote.ProbeError as error:
    print(json.dumps({'failed': True, 'changed': False, 'probe_retryable': error.retryable, 'msg': str(error)}))
except (engine.ReservationConflict, remote.PolicyAuditError) as error:
    print(json.dumps({'failed': True, 'changed': False, 'firewall_failure': str(error), 'msg': str(error)}))
except (OSError, ValueError, RuntimeError, KeyError, TypeError, remote.subprocess.SubprocessError) as error:
    print('Service firewall: ' + str(error), file=sys.stderr)
    sys.exit(1)
"""
    return installed_helper, source


class ActionModule(ActionBase):
    _VALID_ARGS = frozenset({"plan", "phase", "inventory_host", "policy", "profile", "rollback", "inventory_address"})
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        variables = task_vars or {}
        result = super().run(tmp, variables)
        args = self._task.args
        phase = args.get("phase")
        if phase == "rollback_binding":
            if set(args) != {"phase", "inventory_host", "inventory_address", "rollback"} or not isinstance(args["rollback"], dict):
                raise AnsibleActionFail("Docker rollback binding changes require the controller identity and one explicit request")
            host = args["inventory_host"]
            plan = {
                "managed": True,
                "profile": {host: "mgt"},
                "service": "swarm-rollback-binding",
                "runtime": {},
                "action": phase,
                "endpoints": [],
                "callers": {},
                "inventory": {host: args["inventory_address"]},
                "token": phase,
            }
        elif phase == "install":
            if (
                set(args) != {"phase", "profile", "policy", "inventory_host"}
                or args.get("profile") not in {"mgt", "workers"}
                or not isinstance(args.get("policy"), dict)
            ):
                raise AnsibleActionFail("Install requires one profile/policy, without a service plan")
            policy = args["policy"]
            host = args["inventory_host"]
            plan = {
                "managed": True,
                "profile": {host: args["profile"]},
                "service": "administrative-install",
                "runtime": {},
                "action": "install",
                "endpoints": policy.get("endpoints", []),
                "callers": {},
                "inventory": {host: policy["inventory_address"]},
                "controller": host,
                "token": "administrative-install",
            }
        else:
            if (
                {"policy", "rollback", "inventory_address"} & args.keys()
                or "profile" in args
                or phase
                not in {
                    "inspect",
                    "check_dependents",
                    "stage",
                    "prepare_remove",
                    "finish",
                    "remove",
                    "probe",
                    "counters",
                    "abort",
                    "addresses",
                    "cancel",
                    "activate",
                    "access_inspect",
                    "access_stage",
                    "access_activate",
                    "access_finish",
                    "access_remove",
                    "access_cancel",
                    "access_abort",
                }
            ):
                raise AnsibleActionFail("Choose one supported service lifecycle phase and plan")
            plan = args["plan"]
        dependency_check = phase == "check_dependents"
        if dependency_check and "host_listeners" not in plan:
            raise AnsibleActionFail("A host listener removal plan is required to check dependents")
        if (not dependency_check and not plan["managed"]) or self._task.check_mode:
            return dict(result, changed=False, skipped=True)
        host = self._task.args["inventory_host"]
        try:
            profile = "mgt" if phase in {"probe", "addresses", "check_dependents"} else plan["profile"][host]
            unraid = False
            if profile == "workers":
                marker = self._execute_module(
                    module_name="ansible.builtin.stat",
                    module_args={"path": "/etc/unraid-version", "follow": False, "get_checksum": False},
                    task_vars=variables,
                )
                if marker.get("failed") or marker.get("unreachable") or "stat" not in marker:
                    raise ValueError("cannot inspect the worker platform marker before selecting policy storage")
                unraid = marker["stat"].get("exists", False)
                legacy_worker = variables["services_legacy_worker_host"]
                if unraid and host != legacy_worker:
                    raise ValueError("Unraid firewall persistence is restricted to the canonical legacy worker host")
            if dependency_check:
                request = {"host": host, "dependents": plan["dependents"]}
            else:
                request = {
                    "service": plan["service"],
                    "runtime": plan["runtime"],
                    "action": plan["action"],
                    "host": host,
                    "address": plan["inventory"][host],
                    "profile": profile,
                    "endpoints": [{k: v for k, v in e.items() if k != "host"} for e in plan["endpoints"] if e.get("host", host) == host],
                    "callers": plan["callers"],
                    "dependents": plan.get("dependents", []),
                    "providers": [
                        {**p, "endpoints": [{k: v for k, v in e.items() if k != "host"} for e in p["endpoints"] if e["host"] == host]}
                        for p in plan.get("providers", [])
                        if any(e["host"] == host for e in p["endpoints"])
                    ],
                    "sources": plan.get("sources"),
                    "source_addresses": plan.get("source_addresses", []),
                    "root": (
                        "/etc/skynet-mgt-firewall"
                        if profile == "mgt"
                        else "/boot/config/skynet-worker-backend-firewall"
                        if unraid
                        else "/etc/skynet-worker-backend-firewall"
                    ),
                }
                if plan.get("egress"):
                    request["egress"] = plan["egress"]
                if phase == "abort" and "containment_verified" in plan:
                    request["containment_verified"] = plan["containment_verified"]
                if phase == "probe":
                    request["endpoints"] = [{**e, "address": plan["inventory"][e["host"]]} for e in plan["endpoints"]]
            helper, source = remote_source(profile)
            # On 4 KiB-page Linux each exec argument is limited to 128 KiB.
            # The manager bundle exceeds that even though overall argv fits.
            # Keep policy input on stdin and compress only repository code.
            encoded_source = base64.b64encode(zlib.compress(source.encode())).decode("ascii")
            bootstrap = (
                "import base64,zlib;exec(compile(zlib.decompress(base64.b64decode("
                + repr(encoded_source)
                + ")), '<service-firewall>', 'exec'))"
            )
            facts = variables["hostvars"][host].get("ansible_facts", {})
            configured = variables["hostvars"][host].get("ansible_python_interpreter", "")
            interpreter = facts.get("python", {}).get("executable") or (
                configured if configured.startswith("/") else facts.get("discovered_interpreter_python", "/usr/bin/python3")
            )
            if (
                not isinstance(interpreter, str)
                or not interpreter.startswith("/")
                or any(character.isspace() or character in "%'\"\\" for character in interpreter)
            ):
                raise ValueError("firewall interpreter must be an absolute executable path without systemd specifiers or quoting")

            def execute_remote(remote_phase):
                units = {}
                if profile == "mgt" and remote_phase not in {"rollback_binding", "check_dependents", "ownership"}:
                    environment = Environment(undefined=StrictUndefined)
                    context = {
                        "mgt_firewall_root": request["root"],
                        "mgt_firewall_plan": {"endpoints": request["endpoints"]},
                        "mgt_firewall_python": interpreter,
                    }
                    for name in [
                        "skynet-mgt-firewall.service",
                        "skynet-mgt-firewall-reconcile.service",
                        "skynet-mgt-firewall-reconcile.timer",
                        "docker-ordering.conf",
                    ]:
                        destination = "/etc/systemd/system/" + (
                            "docker.service.d/45-skynet-mgt-firewall.conf" if name == "docker-ordering.conf" else name
                        )
                        units[destination] = (
                            environment.from_string((ROOT / ("templates/mgt/" + name + ".j2")).read_text()).render(**context) + "\n"
                        )
                payload_args = {
                    "argv": [
                        interpreter,
                        "-c",
                        bootstrap,
                    ],
                    "stdin": json.dumps(
                        {
                            "request": request,
                            "phase": remote_phase,
                            "token": plan.get("token") if dependency_check else plan["token"],
                            "helper": helper,
                            "units": units,
                            "policy": args.get("policy"),
                            "rollback": args.get("rollback"),
                        }
                    ),
                    "expand_argument_vars": False,
                }
                observed = self._execute_module(module_name="ansible.builtin.command", module_args=payload_args, task_vars=variables)
                if observed.get("rc") != 0 or observed.get("failed") or observed.get("unreachable"):
                    # Never return the command module's invocation/embedded source.
                    message = observed.get("stderr", "remote firewall transaction failed").strip().splitlines()
                    raise ValueError(message[-1][:600] if message else "remote firewall transaction failed")
                payload = json.loads(observed["stdout"])
                if payload.get("failed"):
                    context = f"{plan['service']} on {host}, phase {remote_phase}"
                    if "firewall_failure" in payload:
                        payload["firewall_failure"] = f"{context}: {payload['firewall_failure']}"
                    payload["msg"] = f"{context}: {payload['msg']}. Protection and the selected reservation are retained."
                return payload

            if not dependency_check and plan.get("access_only") and not phase.startswith("access_"):
                ownership = execute_remote("ownership")
                if ownership.get("failed"):
                    return dict(result, **ownership)
                if not ownership.get("owned_publications"):
                    return dict(result, changed=False)
            payload = execute_remote(phase)
            return dict(result, **payload)
        except (ValueError, KeyError, TypeError, OSError) as error:
            # A failed result participates in the task's bounded retry loop.
            # Raising an action exception would bypass health/removal polling.
            return dict(
                result,
                changed=False,
                failed=True,
                msg=f"{plan['service']} on {host}, phase {phase}: {error}. Protection is retained; inspect the selected service operation before retrying.",
            )
