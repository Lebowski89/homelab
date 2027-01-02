"""Run scoped policy transactions against the real two-family rule planner."""

import importlib.util
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENGINE = load("ansible/roles/service_firewall/files/lifecycle.py", "lifecycle_engine_test")
DECL = load("ansible/roles/service_firewall/files/declarations.py", "lifecycle_declarations_test")
REMOTE = load("ansible/roles/service_firewall/files/lifecycle_remote.py", "lifecycle_remote_test")
REMOTE.policy_engine = ENGINE
MGT = load("tests/unit/test_mgt_firewall.py", "lifecycle_mgt_test")
REAL = load("tests/unit/test_controller_podman_contract.py", "lifecycle_real_test")
ACTION = load("ansible/action_plugins/service_firewall_lifecycle.py", "lifecycle_action_test")
MGT_PLAN = load("ansible/action_plugins/mgt_firewall_plan.py", "lifecycle_mgt_plan_test")
CONTAIN = load("ansible/roles/docker_services/files/contain.py", "docker_containment_test")
CONTAIN_ACTION = load("ansible/action_plugins/docker_services_contain.py", "docker_containment_action_test")


def identity(name):
    return {
        "service": name,
        "hosts": ["manager"],
        "binding": {
            "kind": "service",
            "runtime": "podman",
            "phase": "podman",
            "mode": "rootless",
            "account": "podman-" + name,
            "selector": name,
        },
        "network_mode": None,
        "image": "registry.invalid/nonproduction:1",
        "publications": [],
    }


def request(name="utility", port=18010):
    return {
        "profile": "mgt",
        "host": "manager",
        "address": "192.0.2.48",
        "service": name,
        "runtime": identity(name),
        "action": "deploy",
        "endpoints": [
            {
                "ids": [name + "/backend"],
                "service": name,
                "port": port,
                "destination": 8080,
                "callers": ["proxy"],
                "purpose": "test backend",
            }
        ],
        "callers": {"proxy": identity("proxy")},
    }


class Store:
    def __init__(self, path, monkeypatch):
        self.path = path
        self.kernel = MGT.Kernel()
        self.mutex = RLock()
        self.events = []
        self.fail = None
        self.current = {
            "schema": 1,
            "backend": "nf_tables",
            "lifecycle": True,
            "inputs_verified": False,
            "inventory_host": "manager",
            "inventory_address": "192.0.2.48",
            "endpoints": [],
            "callers": {},
        }
        monkeypatch.setattr(MGT.FW, "SYSTEMD", path.parent / "systemd")

    @contextmanager
    def lock(self):
        with self.mutex:
            yield

    def read(self):
        return deepcopy(self.current)

    def validate(self, policy):
        MGT.FW.validate_policy(policy)

    def audit(self, policy, recovering=False):
        if policy["endpoints"] and not recovering and not any(v.get("failed_stage") for v in policy.get("managed_services", {}).values()):
            assert MGT.FW.reconcile(policy, "check", run=self.kernel.run, account_lookup=lambda _: SimpleNamespace(pw_uid=2222))[
                "compliant"
            ]
        self.events.append("audit")

    def test(self, policy, request, phase):
        self.events.append("both-family-test")
        MGT.FW.reconcile(policy, dry_run=True, run=self.kernel.run, account_lookup=lambda _: SimpleNamespace(pw_uid=2222))
        if self.fail == "test":
            raise RuntimeError("test failure")

    def prepare(self, policy):
        self.events.append("persistence")

    def write(self, policy):
        self.current = deepcopy(policy)
        REMOTE.atomic(self.path, json.dumps(policy), 0o600)
        self.events.append("write")

    def apply(self, policy, request, phase):
        if self.fail == "apply":
            raise RuntimeError("apply failure")
        MGT.FW.reconcile(policy, run=self.kernel.run, account_lookup=lambda _: SimpleNamespace(pw_uid=2222))
        self.events.append("apply")


def test_fresh_unchanged_changed_and_remove_preserve_union_and_both_families(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    first, other = request(), request("other", 18020)
    for desired in [first, other]:
        ENGINE.transact(store, desired, "stage", desired["service"], lambda phase: store.events.append(phase))
        ENGINE.transact(store, desired, "finish", desired["service"], lambda phase: store.events.append(phase))
    unrelated = deepcopy(store.current["endpoints"][1])
    for desired in [first, first | {"endpoints": [first["endpoints"][0] | {"port": 18011}]}]:
        staged = ENGINE.transact(store, desired, "stage", "next", lambda _: None)
        ENGINE.transact(store, desired, "finish", "next", lambda _: None)
        if desired == first:
            assert not staged["changed"]
    assert {e["port"] for e in store.current["endpoints"]} == {18011, 18020}
    assert unrelated in store.current["endpoints"]
    removed = request() | {"action": "remove"}
    ENGINE.transact(store, removed, "prepare_remove", "remove", lambda _: None)
    with pytest.raises(RuntimeError, match="writer remains"):
        ENGINE.transact(store, removed, "remove", "remove", lambda _: (_ for _ in ()).throw(RuntimeError("writer remains")))
    assert len(store.current["endpoints"]) >= 2
    ENGINE.transact(store, removed, "remove", "remove", lambda phase: store.events.append(phase))
    assert store.current["endpoints"] == [unrelated]
    assert store.events.index("both-family-test") < store.events.index("write") < store.events.index("apply")
    assert "healthy" in store.events and "absent" in store.events
    assert {c[0][0] for c in store.kernel.calls if "--test" in c[0]} == {"iptables-restore", "ip6tables-restore"}


def test_failures_before_and_after_writes_do_not_restore_an_old_union(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    store.fail = "test"
    with pytest.raises(RuntimeError, match="test failure"):
        ENGINE.transact(store, request(), "stage", "a", lambda _: None)
    assert not store.path.exists()
    store.fail = "apply"
    with pytest.raises(RuntimeError, match="apply failure"):
        ENGINE.transact(store, request(), "stage", "a", lambda _: None)
    assert store.path.exists() and store.current["managed_services"]["utility"]["failed_stage"]
    assert store.current["endpoints"][0]["port"] == 18010
    # The failed pre-start stage retained protection and released its token.
    # Reconciliation always rereads the latest union, never an old snapshot.
    store.fail = None
    ENGINE.transact(store, request(), "stage", "a", lambda _: None)
    ENGINE.transact(store, request(), "finish", "a", lambda _: None)


def test_concurrent_services_merge_current_policy_under_one_lock(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)

    def deploy(index):
        desired = request("service" + str(index), 18100 + index)
        ENGINE.transact(store, desired, "stage", str(index), lambda _: None)
        ENGINE.transact(store, desired, "finish", str(index), lambda _: None)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(deploy, range(3)))
    assert {e["port"] for e in json.loads(store.path.read_text())["endpoints"]} == {18100, 18101, 18102}


@pytest.mark.parametrize(
    "service,host,controller",
    [("wallos", "mgt", "mgt"), ("whisparr", "rocky", "rocky"), ("qbittorrent", "rocky", "rocky"), ("qui", "rocky", "rocky")],
)
def test_real_canonical_endpoint_declarations_resolve_without_migration_flags(service, host, controller):
    context = REAL.context()
    context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    context["services_controller_host"] = controller
    context["local_ip"] = context["hostvars"][controller]["local_ip"]
    catalog = REAL.catalog()
    values = REAL.effective_firewall_catalog(context, controller)
    mgt_planner = load("ansible/action_plugins/mgt_firewall_plan.py", "lifecycle_provider_plan_test")
    provider_plan = mgt_planner.build_plan(
        catalog,
        controller,
        lambda value, defaults: REAL.resolve(value, context),
        [],
        context["groups"],
        hostvars=context["hostvars"],
    )
    provider_endpoints = [entry | {"host": controller} for entry in provider_plan["endpoints"]]
    plan = DECL.plan(
        service,
        values,
        controller,
        ["unraid", "plex"],
        context["hostvars"],
        provider_endpoints=provider_endpoints,
        groups=context["groups"],
    )
    assert plan["managed"] and plan["endpoints"][0]["host"] == host
    assert plan["endpoints"][0]["callers"] == ["traefik"]
    assert plan["callers"]["traefik"]["binding"]["account"] == "podman-traefik"


def test_target_callers_collisions_and_unsupported_exposure_fail_before_a_transaction():
    values = {
        "utility": {
            "runtime": "podman",
            "image": "nonproduction:1",
            "deploy": {"hosts": "manager", "execution": {"mode": "rootless", "host_user": "podman-utility"}},
            "ports": {"web": {"exposure": "private", "callers": ["proxy:mgt"], "published": 18010, "target": 8080}},
        },
        "proxy:mgt": {
            "name": "proxy",
            "runtime": "podman",
            "deploy": {"hosts": "manager", "execution": {"mode": "rootless", "host_user": "podman-proxy"}},
        },
    }
    hosts = {"manager": {"local_ip": "192.0.2.48"}}
    assert DECL.plan("utility", values, "manager", [], hosts)["callers"]["proxy"]["binding"]["account"] == "podman-proxy"
    for change in [{"callers": []}, {"exposure": "unknown"}, {"protocol": "udp"}, {"mode": "ingress"}]:
        candidate = deepcopy(values)
        candidate["utility"]["ports"]["web"].update(change)
        with pytest.raises(ValueError):
            DECL.plan("utility", candidate, "manager", [], hosts)
    values["conflict"] = deepcopy(values["utility"])
    values["conflict"]["deploy"]["execution"]["host_user"] = "podman-conflict"
    with pytest.raises(ValueError, match="collision"):
        DECL.plan("utility", values, "manager", [], hosts)


def test_unifi_lan_publications_use_the_same_bridge_in_both_planners():
    context = REAL.context()
    context.update(services_controller_host="rocky", local_ip=context["hostvars"]["rocky"]["local_ip"])
    context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    catalog = REAL.effective_firewall_catalog(context, "rocky")
    plan = DECL.plan("unifi", catalog, "rocky", [], context["hostvars"], include_providers=False)
    mgt = load("ansible/action_plugins/mgt_firewall_plan.py", "unifi_firewall_plan_test")
    manual = mgt.build_plan(
        REAL.catalog(), "rocky", lambda value, defaults: REAL.resolve(value, context), [], context["groups"], context["hostvars"]
    )
    endpoints = [endpoint for endpoint in manual["endpoints"] if endpoint["service"] == "unifi"]
    bridge = plan["runtime"]["publication_bridge"]["interface"]
    effective = REAL.resolve(REAL.catalog()["unifi"], context)
    normalized = REAL.PODMAN.podman_service_normalize(effective, "unifi")
    network = REAL.renderer().get_template("network.network.j2").render(podman_service=normalized)
    assert f"Options=com.docker.network.bridge.name={bridge}" in network.splitlines()
    assert sorted(endpoints, key=ENGINE.endpoint_key) == sorted(
        [{k: v for k, v in endpoint.items() if k != "host"} for endpoint in plan["endpoints"]], key=ENGINE.endpoint_key
    )
    assert not plan["callers"] and len(endpoints) == len(catalog["unifi"]["ports"])
    assert all(endpoint["bridge"] == bridge and endpoint["ingress"] and not endpoint["callers"] for endpoint in endpoints)
    assert {endpoint["port"] for endpoint in endpoints if endpoint.get("protocol") == "udp"} == {
        port["published"] for port in catalog["unifi"]["ports"].values() if port.get("protocol") == "udp"
    }

    for change in (
        {"deploy": {"hosts": ["rocky"], "execution": {"mode": "rootless", "host_user": "podman-unifi"}}},
        {"named_networks": {}},
        {"network_mode": "host"},
    ):
        unsupported = {**catalog, "unifi": {**catalog["unifi"], **change}}
        with pytest.raises(ValueError):
            DECL.plan("unifi", unsupported, "rocky", [], context["hostvars"], include_providers=False)


@pytest.mark.parametrize("runtime,mode", [("docker", None), ("podman", "rootful"), ("podman", "rootless")])
def test_supported_identity_models_use_exact_selectors(runtime, mode):
    cfg = {"name": "utility", "runtime": runtime, "deploy": {"hosts": "manager", "type": "container"}}
    if mode:
        cfg["deploy"]["execution"] = {"mode": mode, "host_user": "podman-utility"}
    binding = DECL.identity("utility", cfg, "manager")["binding"]
    if runtime == "docker":
        assert binding["compose"] == {"project": "utility-manager", "service": "utility"}
    else:
        assert binding["mode"] == mode
    cfg["deploy"]["type"] = "swarm"
    if runtime == "docker":
        assert DECL.identity("utility", cfg, "manager")["binding"]["selector"] == "utility_utility"


def test_bundled_remote_entrypoint_imports_without_accessing_the_host(monkeypatch, capsys):
    import io
    import sys

    for profile in ["mgt", "workers"]:
        _, source = ACTION.remote_source(profile)
        definitions = source[: source.index("\nimport json, sys\ntry:")]
        namespace = {}
        exec(compile(definitions, "<isolated-bundle>", "exec"), namespace)
        assert callable(namespace["helper"].reconcile)
        assert callable(namespace["engine"].transact)

        def refused(*args, namespace=namespace):
            raise namespace["remote"].ProbeError("TCP connect: connection refused (ECONNREFUSED)", retryable=True)

        namespace["remote"].run_lifecycle = refused
        monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
        exec(compile(source[len(definitions) :], "<isolated-entrypoint>", "exec"), namespace)
        output = capsys.readouterr()
        result = json.loads(output.out)
        assert result["failed"] and result["probe_retryable"] and not result["changed"]
        assert result["msg"] == "TCP connect: connection refused (ECONNREFUSED)" and not output.err


@pytest.mark.integration
@pytest.mark.parametrize("phase", ["install", "rollback_binding"])
def test_large_inline_transaction_crosses_exec_boundary_without_policy_in_argv(monkeypatch, phase):
    import subprocess
    import sys

    from ansible.plugins.action import ActionBase

    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    # Larger than a Linux exec argument; its only operation is reading stdin.
    source = "# fixture padding\n" * 10000 + 'import json,sys\nprint(json.dumps({"changed": False, "observed": json.load(sys.stdin)}))'
    monkeypatch.setattr(ACTION, "remote_source", lambda profile: ("fixture-helper", source))
    action = object.__new__(ACTION.ActionModule)
    extras = (
        {"profile": "mgt", "policy": {"schema": 1, "inventory_address": "192.0.2.48"}}
        if phase == "install"
        else {"inventory_address": "192.0.2.48", "rollback": {"action": "retire", "approval": "approved"}}
    )
    action._task = SimpleNamespace(args={"phase": phase, "inventory_host": "manager", **extras}, check_mode=False)
    observed = []

    def execute(**kwargs):
        arguments = kwargs["module_args"]
        observed.append(arguments)
        result = subprocess.run(arguments["argv"], input=arguments["stdin"], text=True, capture_output=True, check=False)
        return {"rc": result.returncode, "stdout": result.stdout, "stderr": result.stderr}

    action._execute_module = execute
    result = action.run(task_vars={"hostvars": {"manager": {"ansible_python_interpreter": sys.executable}}})
    payload = result["observed"]
    assert payload["phase"] == phase and payload["request"]["address"] == "192.0.2.48" and not result["changed"]
    if phase == "rollback_binding":
        assert payload["rollback"] == extras["rollback"] and not payload["units"]
    else:
        assert payload["policy"] == extras["policy"]
    assert len(observed) == 1
    assert "192.0.2.48" not in str(observed[0]["argv"])
    action._task.check_mode = True
    assert action.run()["skipped"] and len(observed) == 1


def test_cleanup_failure_can_be_retried_after_the_runtime_is_already_absent(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    desired = request()
    ENGINE.transact(store, desired, "stage", "a", lambda _: None)
    ENGINE.transact(store, desired, "finish", "a", lambda _: None)
    removing = desired | {"action": "remove"}
    ENGINE.transact(store, removing, "prepare_remove", "remove-a", lambda _: None)
    store.fail = "apply"
    with pytest.raises(RuntimeError):
        ENGINE.transact(store, removing, "remove", "remove-a", lambda phase: None)
    assert store.current["managed_services"]["utility"]["removing"]
    assert store.current["endpoints"] == []
    store.fail = None
    ENGINE.transact(store, removing, "prepare_remove", "remove-b", lambda _: None)
    ENGINE.transact(store, removing, "remove", "remove-b", lambda _: None)
    assert store.current["managed_services"] == {} and store.current["endpoints"] == []


def test_failed_start_retains_protection_and_releases_only_a_stopped_writer(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    desired = request()
    ENGINE.transact(store, desired, "stage", "start", lambda _: None)
    before = deepcopy(store.current["endpoints"])
    with pytest.raises(RuntimeError, match="still running"):
        ENGINE.transact(store, desired, "abort", "start", lambda _: (_ for _ in ()).throw(RuntimeError("still running")))
    assert store.current["managed_services"]["utility"]["pending"]
    ENGINE.transact(store, desired, "abort", "start", lambda _: None)
    assert store.current["endpoints"] == before
    assert not store.current["managed_services"]["utility"]["pending"]
    ENGINE.transact(store, desired, "stage", "new-attempt", lambda _: None)
    ENGINE.transact(store, desired, "finish", "new-attempt", lambda _: None)


@pytest.mark.parametrize("legacy_pending", [True, False])
def test_cancellation_cannot_bypass_runtime_absence_after_failed_containment(tmp_path, monkeypatch, legacy_pending):
    store = Store(tmp_path / "policy.json", monkeypatch)
    desired = request()
    ENGINE.transact(store, desired, "stage", "original", lambda _: None)

    def writer_present(phase):
        if phase == "absent":
            raise RuntimeError("writer still running")

    with pytest.raises(RuntimeError, match="writer still running"):
        ENGINE.transact(store, desired, "abort", "original", writer_present)
    store.current["managed_services"]["utility"]["pending"] = legacy_pending
    original = deepcopy(store.current)
    with pytest.raises(ValueError, match="another operation"):
        ENGINE.transact(store, desired, "cancel", "foreign", pytest.fail)
    with pytest.raises(ValueError, match="cannot cancel while containment remains unproved"):
        ENGINE.transact(store, desired, "cancel", "original", pytest.fail)
    with pytest.raises(RuntimeError, match="writer still running"):
        ENGINE.transact(store, desired, "stage", "retry", writer_present)
    assert store.current == original

    observed = []
    ENGINE.transact(store, desired, "stage", "retry", observed.append)
    assert observed == ["dependencies", "absent"]
    assert store.current["managed_services"]["utility"]["token"] == "retry"


def test_administrative_installs_preserve_unrelated_entries_and_reject_stale_overwrites(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    first = request()
    ENGINE.transact(store, first, "stage", "first", lambda _: None)
    with pytest.raises(ValueError, match="unfinished"):
        ENGINE.install_union(store.current, store.current, "mgt")
    ENGINE.transact(store, first, "finish", "first", lambda _: None)
    stale = deepcopy(store.current)
    stale["endpoints"] = []
    stale["callers"] = {}
    assert ENGINE.install_union(store.current, stale, "mgt") == store.current
    stale = deepcopy(store.current)
    stale["endpoints"][0]["callers"] = ["unexpected"]
    with pytest.raises(ValueError, match="existing endpoint differs"):
        ENGINE.install_union(store.current, stale, "mgt")


@pytest.fixture
def retained_docker_policy(tmp_path, monkeypatch, request):
    fw = MGT.FW
    kernel = MGT.Kernel()
    systemd = tmp_path / "units"
    systemd.mkdir()
    monkeypatch.setattr(fw, "SYSTEMD", systemd)
    units = {}
    for filename in fw.persistence_paths({}):
        unit = Path(filename)
        unit.parent.mkdir(exist_ok=True)
        unit.write_text(fw.DROPIN_MARKER + "[Unit]\n" if unit.suffix == ".conf" else "owned unit\n")
        units[filename] = REMOTE.hashlib.sha256(unit.read_bytes()).hexdigest()
    binding = MGT.container() | {"selector": "gotify_gotify"}
    service = "infisical" if getattr(request, "param", "swarm") == "compose" else "gotify"
    compose = service == "infisical"
    retired_id = "b" * 64
    if compose:
        binding.pop("selector")
        binding.update(compose={"project": service, "service": service}, retirement={"container_id": retired_id, "removal_verified": True})
    selection = {"compose": binding["compose"], "container_id": retired_id} if compose else {"selector": binding["selector"]}
    account = f"podman-{service}"
    podman = MGT.local(1009, account)
    baseline = MGT.policy(
        endpoints=[{"port": 18000, "callers": [service, "other"]}],
        callers={service: [binding, podman], "other": [MGT.local(), MGT.container()]},
        principals={service: {"future_account": account, "future_runtime": "podman", "inventory_hosts": "manager"}},
        managed_services={"unrelated": {"ports": [18001], "access": {"pending": False}}},
        persistence=units,
    )
    if compose:
        baseline["lifecycle"] = True
        baseline["retired_swarm_bindings"] = {
            "retired_app": {
                "service": "retired-app",
                "binding": MGT.container() | {"selector": "retired_app"},
                "approval": "prior-approval",
                "recovery": "prior-recovery",
            }
        }
    data = {
        "phase": "rollback_binding",
        "request": {
            "host": "manager",
            "address": "192.0.2.48",
            "profile": "mgt",
            "root": "/etc/skynet-mgt-firewall",
            "action": "rollback_binding",
            "service": "swarm-rollback-binding",
        },
        "rollback": {
            "action": "retire",
            "approval": "operator-retirement-receipt",
            "bindings": {service: selection | {"sha256": ENGINE.fingerprint(binding), "recovery": "paired-baseline"}},
        },
        "helper": "",
        "units": {},
    }
    store = REMOTE.Store(fw, data["request"], data["helper"], data["units"])
    store.policy_path = tmp_path / "policy.json"
    monkeypatch.setattr(store, "trusted", lambda *args: True)
    monkeypatch.setattr(REMOTE, "Store", lambda *args: store)
    monkeypatch.setattr(fw.OWNED, "RUN", tmp_path / "run")
    monkeypatch.setattr(fw.OWNED, "read_os_release", lambda: {"ID": "ubuntu", "VERSION_ID": "26.04"})
    state = {"replicas": 0, "running": True, "pid_race": False, "id_present": False, "labels_present": False, "queries": []}

    def read_account(name):
        return SimpleNamespace(pw_uid=1009 if name == account else 2200, pw_dir=f"/var/lib/{name}")

    cid = "a" * 64

    def run(argv, payload=None):
        if argv[:5] == ["docker", "--host", "unix:///var/run/docker.sock", "service", "inspect"]:
            assert argv[-1] == "gotify_gotify"
            return json.dumps({"name": "gotify_gotify", "mode": {"Replicated": {"Replicas": state["replicas"]}}, "version": 1})
        if "label=com.docker.swarm.service.name=gotify_gotify" in argv:
            return ""
        if f"id={retired_id}" in argv:
            assert compose and "-a" in argv and "--no-trunc" in argv
            state["queries"].append("id")
            return retired_id if state["id_present"] else ""
        if "label=com.docker.compose.project=infisical" in argv:
            assert compose and "label=com.docker.compose.service=infisical" in argv
            if "-a" in argv:
                assert "--no-trunc" in argv
                state["queries"].append("labels")
                return "c" * 64 if state["labels_present"] else ""
            return ""
        if argv[0] == "runuser":
            assert argv[2] == account
            container = {"id": cid, "name": service, "running": state["running"], "pid": 80}
            if "/usr/bin/python3" in argv:
                return json.dumps({"ids": [cid], "container": container})
            return json.dumps(container | {"pid": 81 if state["pid_race"] else 80})
        if argv == ["cat", "/proc/80/stat"]:
            return "80 (gotify) " + " ".join(["1"] * 20)
        if argv == ["cat", "/proc/80/cgroup"]:
            return "0::/user.slice/user-1009.slice/user@1009.service/libpod.scope\n"
        if argv[0] == "systemctl" and argv[-1].startswith("skynet-mgt-"):
            assert argv[1] in {"is-active", "is-enabled"}
            return "active"
        return kernel.run(argv, payload)

    reconcile = fw.reconcile
    audit_persistence = fw.audit_persistence
    monkeypatch.setattr(fw, "reconcile", lambda *args, **kwargs: reconcile(*args, run=run, account_lookup=read_account, **kwargs))
    monkeypatch.setattr(fw, "audit_persistence", lambda policy: audit_persistence(policy, run=run))
    monkeypatch.setattr(fw.OWNED, "execute", run)
    monkeypatch.setattr(REMOTE, "command", run)
    monkeypatch.setattr(REMOTE.pwd, "getpwnam", read_account)
    store.write(baseline)
    fw.reconcile(baseline)
    kernel.calls.clear()
    return store, data, binding, podman, kernel, state


@pytest.mark.parametrize("retained_docker_policy", ["swarm", "compose"], indirect=True)
def test_docker_rollback_binding_withdrawal_and_explicit_reenrollment(retained_docker_policy, monkeypatch):
    store, data, old, podman, kernel, state = retained_docker_policy
    service = next(iter(data["rollback"]["bindings"]))
    field, selector = (
        ("retired_compose_bindings", "infisical/infisical") if service == "infisical" else ("retired_swarm_bindings", old["selector"])
    )
    current = store.read()
    original_rules = deepcopy(kernel.state)
    write = store.write

    def interrupt_after_replacement(policy):
        write(policy)
        raise RuntimeError("interrupted after policy publication")

    monkeypatch.setattr(store, "write", interrupt_after_replacement)
    with pytest.raises(RuntimeError, match="interrupted"):
        REMOTE.run_lifecycle(ENGINE, MGT.FW, data)
    retired = store.read()
    receipt = retired.pop(field)[selector]
    assert receipt == {"service": service, "binding": old, "approval": "operator-retirement-receipt", "recovery": "paired-baseline"}
    assert retired == current | {"callers": current["callers"] | {service: [podman]}}
    if service == "infisical":
        assert state["queries"][-4:] == ["labels", "id", "labels", "id"]

    # Another writer updated the union after the interrupted receipt commit.
    installed = store.read()
    installed["managed_services"]["unrelated"]["access"]["ports"] = [18002]
    write(installed)
    assert not REMOTE.run_lifecycle(ENGINE, MGT.FW, data)["changed"]
    assert store.read() == installed
    stale = old | {"physdev_verified": False}
    if service == "infisical":
        stale = old | {"retirement": old["retirement"] | {"container_id": "c" * 64}}
    for alias, binding in [(service, old), (service, stale), ("other", stale)]:
        proposed = current | {"callers": {alias: [binding]}}
        with pytest.raises(ValueError, match="requires explicit re-enrollment"):
            ENGINE.install_union(installed, proposed, "mgt")
    if service == "infisical":
        auto = {"kind": "service", "runtime": "docker", "phase": "docker", "compose": old["compose"]}
        with pytest.raises(ValueError, match="requires explicit re-enrollment"):
            store.validate(installed | {"callers": installed["callers"] | {"other": [auto]}})

    monkeypatch.setattr(store, "write", write)
    data["rollback"].update(action="reenroll", approval="operator-recovery-receipt")
    assert REMOTE.run_lifecycle(ENGINE, MGT.FW, data)["changed"]
    assert not REMOTE.run_lifecycle(ENGINE, MGT.FW, data)["changed"]
    enrolled = store.read()
    assert enrolled["callers"][service] == [podman, old]
    record = enrolled.pop(field)[selector]
    assert record == receipt | {"reenrollment_approval": "operator-recovery-receipt"}
    assert enrolled["managed_services"] == installed["managed_services"]
    if service == "infisical":
        assert enrolled["retired_swarm_bindings"] == current["retired_swarm_bindings"]
    assert kernel.state == original_rules
    assert not any("-restore" in argv[0] for argv, _ in kernel.calls)


@pytest.mark.parametrize(
    "failure, message",
    [
        ("legacy-active", "both firewall families unchanged"),
        ("binding-changed", "differs from the approved"),
        ("batch-mismatch", "differs from the approved"),
        ("unverified", "restart_verified must be boolean true"),
        ("replacement-unavailable", "both firewall families unchanged"),
        ("replacement-race", "both firewall families unchanged"),
        ("unfinished", "service operation is unfinished"),
        ("ipv6-drift", "both firewall families unchanged"),
    ],
)
def test_swarm_rollback_binding_change_fails_before_publication(retained_docker_policy, failure, message):
    store, data, _, _, kernel, state = retained_docker_policy
    before = store.read()
    if failure == "legacy-active":
        state["replicas"] = 1
    elif failure == "binding-changed":
        data["rollback"]["bindings"]["gotify"]["sha256"] = "0" * 64
    elif failure == "batch-mismatch":
        data["rollback"]["bindings"]["other"] = {"selector": "proxy_traefik", "sha256": "0" * 64, "recovery": "other-baseline"}
    elif failure == "unverified":
        before["callers"]["gotify"][0]["restart_verified"] = False
    elif failure == "replacement-unavailable":
        state["running"] = False
    elif failure == "replacement-race":
        state["pid_race"] = True
    elif failure == "unfinished":
        before["managed_services"]["unrelated"]["access"]["pending"] = True
    else:
        kernel.state[6]["filter"]["OUTPUT"].clear()
    store.write(before)
    original_rules = deepcopy(kernel.state)
    with pytest.raises(ValueError, match=message):
        REMOTE.run_lifecycle(ENGINE, MGT.FW, data)
    assert store.read() == before and kernel.state == original_rules
    assert not any("-restore" in argv[0] for argv, _ in kernel.calls)


@pytest.mark.parametrize("retained_docker_policy", ["compose"], indirect=True)
@pytest.mark.parametrize(
    "failure,message",
    [
        ("wrong-project", "requires the exact infisical/infisical pair"),
        ("short-id", "requires the exact infisical/infisical pair"),
        ("wrong-id", "requires the recorded full container ID"),
        ("unconfirmed-removal", "requires the recorded full container ID"),
        ("id-present", "both firewall families unchanged"),
        ("labels-present", "both firewall families unchanged"),
    ],
)
def test_compose_retirement_rejects_changed_or_present_binding(retained_docker_policy, failure, message):
    store, data, _, _, kernel, state = retained_docker_policy
    entry = data["rollback"]["bindings"]["infisical"]
    before = store.read()
    if failure == "wrong-project":
        entry["compose"] = {"project": "other", "service": "infisical"}
    elif failure in {"short-id", "wrong-id"}:
        entry["container_id"] = "c" * (12 if failure == "short-id" else 64)
    elif failure == "unconfirmed-removal":
        before["callers"]["infisical"][0]["retirement"].pop("removal_verified")
    else:
        state["id_present" if failure == "id-present" else "labels_present"] = True
    store.write(before)
    original_rules = deepcopy(kernel.state)
    with pytest.raises(ValueError, match=message):
        REMOTE.run_lifecycle(ENGINE, MGT.FW, data)
    assert store.read() == before and kernel.state == original_rules
    assert not any("-restore" in argv[0] for argv, _ in kernel.calls)


def test_current_container_replacement_reconciles_veth_and_rejects_old_identity(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    desired = request()
    desired["callers"]["proxy"]["binding"] = {"kind": "service", "runtime": "docker", "phase": "docker", "selector": "proxy_proxy"}
    ENGINE.transact(store, desired, "stage", "a", lambda _: None)
    old_peer = store.kernel.peer
    store.kernel.peer = "vethreplacement"
    ENGINE.transact(store, desired, "finish", "a", lambda _: None)
    for family, source in [(4, store.kernel.source), (6, "2001:db8:1::2")]:
        packet = MGT.packet(**{"--dport": "18010", "-s": source, "-i": "docker0", "--physdev-in": store.kernel.peer})
        assert MGT.verdict(store.kernel.state[family]["mangle"], "PREROUTING", packet, store.kernel.addresses) == "ACCEPT"
        assert (
            MGT.verdict(store.kernel.state[family]["mangle"], "PREROUTING", packet | {"--physdev-in": old_peer}, store.kernel.addresses)
            == "DROP"
        )


def test_remote_runtime_status_uses_correct_template_and_dedicated_home(monkeypatch):
    record = identity("utility")
    record["publications"] = [(18010, 8080, "tcp")]
    monkeypatch.setattr(
        REMOTE.pwd,
        "getpwnam",
        lambda _: SimpleNamespace(pw_name="podman-utility", pw_uid=2222, pw_dir="/nonproduction/home", pw_shell="/usr/sbin/nologin"),
    )
    calls = []

    def run(argv):
        calls.append(argv)
        assert "HOME=/nonproduction/home" in argv
        assert 'cd "$HOME" || exit; exec "$@"' in argv
        if "ps" in argv:
            return "a" * 64
        template = argv[argv.index("--format") + 1]
        assert ".ID" in template and ".Id" not in template
        assert argv[argv.index("/usr/bin/podman") + 2 :][:2] == ["container", "inspect"]
        return json.dumps(
            {
                "id": "a" * 64,
                "running": True,
                "pid": 321,
                "image": record["image"],
                "state": {"Health": {"Status": "healthy"}},
                "ports": {"8080/tcp": [{"HostPort": "18010"}]},
            }
        )

    REMOTE.runtime_check(record, "healthy", run)
    assert len(calls) == 3
    with pytest.raises(ValueError, match="running writer"):
        REMOTE.runtime_check(record, "absent", run)


@pytest.mark.parametrize(
    "runtime,declared,observed,accepted",
    [
        ("docker", "docker.io/library/demo@sha256:aaa", "demo@sha256:aaa", True),
        ("docker", "docker.io/team/demo:one", "team/demo:one@sha256:aaa", True),
        ("docker", "registry.invalid/library/demo@sha256:aaa", "demo@sha256:aaa", False),
        ("docker", "docker.io/library/demo@sha256:aaa", "demo@sha256:bbb", False),
        ("docker", "docker.io/library/demo:one", "demo:two@sha256:aaa", False),
        ("docker", "docker.io/registry.invalid/demo:one", "registry.invalid/demo:one", False),
        ("docker", "docker.io/localhost/demo:one", "localhost/demo:one", False),
        ("docker", "docker.io/library/sha256:aaa", "sha256:aaa", False),
        ("podman", "docker.io/library/demo@sha256:aaa", "demo@sha256:aaa", False),
    ],
)
def test_runtime_image_check_accepts_only_equivalent_docker_hub_references(runtime, declared, observed, accepted):
    record = identity("image-probe")
    record["image"] = declared
    record["binding"].update(runtime=runtime, mode="rootful")

    def run(argv):
        if "ps" in argv:
            return "a" * 64
        return json.dumps({"id": "a" * 64, "running": True, "pid": 321, "image": observed, "state": {}, "ports": {}})

    if accepted:
        REMOTE.runtime_check(record, "healthy", run)
    else:
        with pytest.raises(ValueError, match="image differs") as error:
            REMOTE.runtime_check(record, "healthy", run)
        if runtime == "docker":
            assert not isinstance(error.value, REMOTE.RuntimeImageMismatch)


@pytest.mark.parametrize("failure", [None, "wrong-reference", "wrong-store-digest", "tag-only"])
def test_podman_pinned_image_requires_the_digest_on_the_running_image_id(failure):
    repo = "registry.invalid:5000/team/demo"
    digest = "sha256:" + "b" * 64
    different = "sha256:" + "c" * 64
    tagless = f"{repo}@{digest}"
    record = identity("image-probe") | {"image": f"{repo}:1.37.5@{digest}"}
    record["binding"]["mode"] = "rootful"
    image_id = "d" * 64
    container_id = "a" * 64
    metadata = {"id": image_id, "repo_digests": [f"{repo}@{different}", tagless]}
    observed = {"id": container_id, "running": True, "pid": 321, "image": tagless, "image_id": image_id, "state": {}, "ports": {}}
    if failure == "wrong-reference":
        observed["image"] = f"{repo}@{different}"
    elif failure == "wrong-store-digest":
        metadata["repo_digests"].remove(tagless)
    elif failure == "tag-only":
        observed["image"] = f"{repo}:1.37.5"

    def run(argv):
        if "ps" in argv:
            return container_id
        if "image" in argv:
            assert argv[-1] == image_id
            return json.dumps(metadata)
        assert argv[-1] == container_id and '"image_id"' in argv[-2]
        return json.dumps(observed)

    if failure:
        with pytest.raises(REMOTE.RuntimeImageMismatch, match="image differs"):
            REMOTE.runtime_check(record, "healthy", run)
    else:
        assert REMOTE.runtime_check(record, "healthy", run)["image_id"] == image_id


def test_qualified_probe_rejects_namespace_or_pid_replacement(monkeypatch):
    record = identity("proxy")
    record["binding"] = {"kind": "service", "runtime": "docker", "phase": "docker", "selector": "proxy_proxy"}
    req = request()
    req["callers"] = {"proxy": record}
    req["endpoints"][0]["address"] = "192.0.2.48"
    snapshots = iter(["net:[1]", "user:[1]", "net:[2]", "user:[1]"])

    def run(argv, **kwargs):
        if "ps" in argv:
            assert "label=com.docker.swarm.service.name=proxy_proxy" in argv
            return "a" * 64
        if "inspect" in argv:
            return "1234"
        if argv[0] == "cat":
            return "1234 (nonproduction) " + " ".join(["0"] * 20)
        if argv[0] == "readlink":
            return next(snapshots)
        raise AssertionError(argv)

    monkeypatch.setattr(REMOTE, "command", run)
    monkeypatch.setattr(
        REMOTE,
        "namespace_probe",
        lambda argv: {
            "connected": False,
            "error": "connection refused",
            "errno": "ECONNREFUSED",
            "net_namespace": "net:[1]",
            "user_namespace": "user:[1]",
        },
    )
    with pytest.raises(ValueError, match="replaced during"):
        REMOTE.qualified_probes(req)


@pytest.mark.integration
@pytest.mark.parametrize(
    "failure",
    [
        None,
        "test",
        "startup",
        "apply",
        "post-start-test",
        "check-mode",
        "remove-delayed",
        "provider",
        "provider-startup",
        "provider-partial",
    ],
)
def test_actual_role_lifecycle_uses_real_rule_transactions_and_keeps_failure_status(tmp_path, failure):
    """Execute the role's stage/probe/finish/abort tasks with isolated kernel I/O."""
    import os
    import subprocess
    import sys

    import yaml

    action_dir = tmp_path / "action_plugins"
    action_dir.mkdir()
    fixture_module = Path(__file__).resolve()
    # Override the transport boundary only. Production action serialization,
    # transaction planning and the production rule helper still execute.
    (action_dir / "service_firewall_lifecycle.py").write_text(f"""
import importlib.util, json
from pathlib import Path
from types import SimpleNamespace
spec = importlib.util.spec_from_file_location('isolated_firewall_fixture', {str(fixture_module)!r})
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)

class ActionModule(fixture.ACTION.ActionModule):
    def _execute_module(self, module_name, module_args, task_vars):
        assert module_name == 'ansible.builtin.command'
        data = json.loads(module_args['stdin'])
        request, phase = data['request'], data['phase']
        root = Path(task_vars['fixture_root'])
        monkeypatch = SimpleNamespace(setattr=lambda obj, name, value: setattr(obj, name, value))
        store = fixture.Store(root / 'policy.json', monkeypatch)
        if store.path.exists():
            store.current = json.loads(store.path.read_text())
        state = root / 'kernel.json'
        if state.exists():
            store.kernel.state = {{int(k): v for k, v in json.loads(state.read_text()).items()}}
        counter_file = root / 'counters.json'
        counts = json.loads(counter_file.read_text()) if counter_file.exists() else {{}}
        with (root / 'events').open('a') as output:
            output.write(phase + '\\n')
        def runtime(expected):
            if expected == 'healthy':
                assert (root / 'writer').exists(), 'verification ran before startup'
            if expected == 'absent':
                if phase == 'remove' and task_vars.get('fixture_failure') == 'remove-delayed':
                    marker = root / 'delayed-exit'
                    if not marker.exists():
                        marker.touch()
                        assert store.current['endpoints'], 'protection disappeared before writer exit'
                        raise RuntimeError('selected runtime is still exiting')
                assert not (root / 'writer').exists(), 'cleanup ran before writer removal'
        try:
            if phase == 'counters':
                for endpoint in request['endpoints']:
                    counts.setdefault('4:' + str(endpoint['port']), 0)
                result = {{'changed': False, 'counters': counts}}
            elif phase == 'probe':
                assert (root / 'writer').exists()
                for endpoint in request['endpoints']:
                    for caller in endpoint['callers']:
                        packet = fixture.MGT.packet(**{{'--dport': str(endpoint['port']), '--uid-owner': '2222'}})
                        assert fixture.MGT.verdict(store.kernel.state[4]['mangle'], 'OUTPUT', packet, store.kernel.addresses) == 'ACCEPT'
                        assert fixture.MGT.verdict(store.kernel.state[4]['mangle'], 'OUTPUT', packet | {{'--uid-owner': '0'}}, store.kernel.addresses) == 'DROP'
                        key = '4:' + str(endpoint['port'])
                        counts[key] = counts.get(key, 0) + 1
                result = {{'changed': False, 'handshakes': [{{'connected': True, 'port': request['endpoints'][0]['port']}}]}}
            elif phase.startswith('access_'):
                result = fixture.ENGINE.access_transact(store, request, phase, data['token'], runtime)
            else:
                selected_failure = task_vars.get('fixture_failure')
                store.fail = ('test' if (selected_failure == 'test' and phase == 'stage') or (selected_failure == 'post-start-test' and phase == 'finish') else
                              'apply' if selected_failure == 'apply' and phase == 'finish' else None)
                result = fixture.ENGINE.transact(store, request, phase, data['token'], runtime)
            return {{'rc': 0, 'stdout': json.dumps(result)}}
        except (AssertionError, RuntimeError, ValueError) as error:
            return {{'rc': 1, 'stderr': str(error)}}
        finally:
            state.write_text(json.dumps(store.kernel.state))
            counter_file.write_text(json.dumps(counts))
""")
    desired = request()
    plan = {
        "managed": True,
        "service": desired["service"],
        "runtime": desired["runtime"],
        "action": "deploy",
        "endpoints": [e | {"host": "manager"} for e in desired["endpoints"]],
        "callers": desired["callers"],
        "hosts": ["manager"],
        "controller": "manager",
        "inventory": {"manager": "192.0.2.48"},
        "profile": {"manager": "mgt"},
        "token": "isolated-operation",
    }

    if failure in {"provider", "provider-startup", "provider-partial"}:
        store = Store(tmp_path / "policy.json", SimpleNamespace(setattr=lambda obj, name, value: setattr(obj, name, value)))
        client = provider_request(store, "utility")
        (tmp_path / "kernel.json").write_text(json.dumps(store.kernel.state))
        plan["providers"] = [p | {"endpoints": [e | {"host": "manager"} for e in p["endpoints"]]} for p in client["providers"]]
        plan["access_hosts"] = ["manager"]
        if failure == "provider-partial":
            plan["access_hosts"].append("worker")
            plan["profile"]["worker"] = "workers"
            plan["inventory"]["worker"] = "192.0.2.20"

    def role(phase):
        selected_plan = plan | {"action": "remove", "token": "isolated-remove"} if phase in {"prepare_remove", "remove"} else plan
        return {
            "ansible.builtin.include_role": {"name": "service_firewall", "tasks_from": "lifecycle", "apply": {"tags": ["deploy"]}},
            "vars": {"service_firewall_adapter_plan": selected_plan, "service_firewall_lifecycle_phase": phase},
        }

    stop = {"ansible.builtin.file": {"path": str(tmp_path / "writer"), "state": "absent"}}
    tail = [role("stage"), {"ansible.builtin.copy": {"dest": str(tmp_path / "writer"), "content": "NONPRODUCTION writer", "mode": "0600"}}]
    if failure in {"provider", "provider-startup", "provider-partial"}:
        tail.insert(
            0,
            {
                "ansible.builtin.include_role": {"name": "service_firewall", "tasks_from": "access"},
                "vars": {"service_firewall_access_plan": plan, "service_firewall_access_phase": "access_stage"},
            },
        )
    if failure in {"startup", "provider-startup"}:
        tail.append({"ansible.builtin.fail": {"msg": "NONPRODUCTION startup failed"}})
    tail.append(role("finish"))
    if failure == "remove-delayed":
        tail.extend([role("prepare_remove"), stop, role("remove")])
    tasks = [
        {
            "block": tail,
            "rescue": [
                stop,
                {
                    "ansible.builtin.include_role": {
                        "name": "service_firewall",
                        "tasks_from": "lifecycle",
                        "apply": {"ignore_errors": True},
                    },
                    "vars": {"service_firewall_adapter_plan": plan, "service_firewall_lifecycle_phase": "abort"},
                },
                {"ansible.builtin.fail": {"msg": "NONPRODUCTION original failure retained"}},
            ],
        }
    ]
    playbook = tmp_path / "lifecycle.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "manager",
                    "connection": "local",
                    "gather_facts": False,
                    "become": False,
                    "vars": {
                        "fixture_root": str(tmp_path),
                        "fixture_failure": failure,
                        "services_storage_host": "storage",
                        "services_legacy_worker_host": "storage",
                    },
                    "tasks": tasks,
                }
            ],
            sort_keys=False,
        )
    )
    config = tmp_path / "ansible.cfg"
    config.write_text(
        f"[defaults]\nroles_path={ROOT / 'ansible/roles'}\naction_plugins={action_dir}\nstdout_callback=default\nvars_plugins_enabled=\n[inventory]\nenable_plugins=host_list\n"
    )
    argv = [sys.executable, str(ROOT / "tests/fixtures/ansible/retry_playbook.py"), "-i", "manager,", str(playbook)]
    if failure == "check-mode":
        argv.append("--check")
    result = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=110 if failure == "post-start-test" else 45,
        env={
            **os.environ,
            "ANSIBLE_CONFIG": str(config),
            "ANSIBLE_LOG_PATH": str(tmp_path / "ansible.log"),
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "local"),
            "ANSIBLE_TEST_RETRY_LOG": str(tmp_path / "retry-sleeps.jsonl"),
        },
    )
    output = result.stdout + result.stderr
    assert "SUBPROCESS_TEST_SECRET" not in output
    if failure == "check-mode":
        assert result.returncode == 0, output
        assert not (tmp_path / "events").exists() and not (tmp_path / "writer").exists()
    elif failure == "apply":
        # The first apply fails after writing an already-converged policy.
        # A retry may succeed only after a fresh healthy runtime/kernel audit.
        assert result.returncode == 0, output
        assert (tmp_path / "events").read_text().splitlines().count("finish") == 2
        assert (tmp_path / "writer").exists()
        assert not json.loads((tmp_path / "policy.json").read_text())["managed_services"]["utility"]["pending"]
    elif failure == "remove-delayed":
        assert result.returncode == 0, output
        assert (tmp_path / "events").read_text().splitlines().count("remove") == 2
        assert not (tmp_path / "writer").exists()
        policy = json.loads((tmp_path / "policy.json").read_text())
        assert not policy["endpoints"] and not policy["managed_services"]
    elif failure == "provider-partial":
        assert result.returncode != 0 and "original failure retained" in output, output
        policy = json.loads((tmp_path / "policy.json").read_text())
        assert "utility" in policy["endpoints"][0]["callers"]
        assert policy["managed_services"]["utility"]["access"]["failed"]
        assert not policy["managed_services"]["utility"]["access"]["pending"]
        assert not (tmp_path / "writer").exists()
    elif failure == "provider":
        assert result.returncode == 0, output
        policy = json.loads((tmp_path / "policy.json").read_text())
        assert "utility" in next(e for e in policy["endpoints"] if e["port"] == 5432)["callers"]
        assert not policy["managed_services"]["utility"]["access"]["pending"]
        events = (tmp_path / "events").read_text().splitlines()
        assert (
            events.index("access_stage")
            < events.index("stage")
            < events.index("access_activate")
            < events.index("finish")
            < events.index("access_finish")
        )
    elif failure:
        assert result.returncode != 0 and "original failure retained" in output, output
        assert not (tmp_path / "writer").exists()
        if failure != "test":
            policy = json.loads((tmp_path / "policy.json").read_text())
            assert policy["endpoints"] and policy["managed_services"]["utility"]["failed"]
    else:
        assert result.returncode == 0, output
        events = (tmp_path / "events").read_text().splitlines()
        assert events == ["stage", "activate", "counters", "probe", "counters", "finish"]
        assert not json.loads((tmp_path / "policy.json").read_text())["managed_services"]["utility"]["pending"]

    if failure in {"apply", "remove-delayed", "post-start-test"}:
        sleeps = [json.loads(line) for line in (tmp_path / "retry-sleeps.jsonl").read_text().splitlines()]
        events = (tmp_path / "events").read_text().splitlines()
        phase = "remove" if failure == "remove-delayed" else "finish"
        assert len(sleeps) == events.count(phase) - 1
        assert all(seconds > 0 for seconds in sleeps)


def test_publication_ports_reject_booleans_and_numeric_strings():
    publication = REAL.catalog()["bazarr"]["ports"]["web_backend"]
    for invalid in [True, "22601"]:
        with pytest.raises(ValueError, match="numeric host and container ports"):
            DECL.publication({**publication, "published": invalid})


def test_real_mgt_and_arr_targets_plan_without_templating_environments(monkeypatch):
    from ansible.plugins.action import ActionBase

    planner = load("ansible/action_plugins/service_firewall_plan.py", "lifecycle_catalog_test")
    catalog, context = REAL.catalog(), REAL.context()
    context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    context["services_controller_host"] = "rocky"
    context["plex_media_nfs_export"] = "192.0.2.20:/media"
    for service in catalog.values():
        if service["runtime"] == "native":
            config = service["native"]["config"]
            config[next(iter(config))] = "{{ lookup('must_never_run') }}"
            continue
        service["environment"] = {"NEVER_EVALUATE": "{{ lookup('must_not_run') }}"}
        if service.get("runtime") == "podman" and not any(t.get("runtime") == "docker" for t in service.get("targets", {}).values()):
            service.setdefault("systemd", {})["service_add"] = ["{{ lookup('must_not_run') }}"]
    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    catalog["newapp"] = {
        "enabled": True,
        "runtime": "podman",
        "image": "registry.invalid/nonproduction:1",
        "named_networks": {"newapp": {"driver": "bridge", "external": False}},
        "postgres": {"enable": True},
        "deploy": {"type": "container", "hosts": "rocky", "execution": {"mode": "rootless", "host_user": "podman-newapp"}},
    }
    planned = []
    adminer_plan = None
    entries = REAL.mgt_entries(catalog) + [
        entry
        for entry in REAL.catalog_items(catalog)
        if "arrs" in entry["tags"] or entry["name"] in {"newapp", "qbittorrent", "qui", "plex"}
    ]
    for entry in entries:
        raw = REAL.CATALOG.service_catalog_merge_target(catalog[entry["name"]], entry.get("target"))
        actual = raw.get("name", entry["name"] + ("-" + entry["target"] if entry.get("target") else ""))
        cfg = REAL.resolve(REAL.COMMON.service_common_requirements_metadata(raw, actual), context)
        action = object.__new__(planner.ActionModule)
        action._task = SimpleNamespace(args={"entry": entry | {"config": cfg}, "action": "deploy"})

        class Templar:
            def __init__(self, scope):
                self.scope = scope

            def template(self, value, **kwargs):
                for _ in range(8):
                    resolved = REAL.resolve(value, self.scope)
                    if resolved == value:
                        return resolved
                    value = resolved
                return value

            def copy_with_new_env(self, available_variables):
                return Templar(available_variables)

        host_context = context | {"inventory_hostname": "plex"} if entry["name"] == "plex" else context
        action._templar = Templar(host_context)
        import yaml

        action._loader = SimpleNamespace(load_from_file=lambda path, **kwargs: yaml.safe_load(Path(path).read_text()))
        plan = action.run(task_vars=host_context | {"svcfiles": catalog})["ansible_facts"]["service_firewall_lifecycle_plan"]
        assert "must_not_run" not in json.dumps(plan)
        if "arrs" in entry["tags"] or entry["name"] in {"qbittorrent", "qui"}:
            assert not plan.get("legacy_publications", False)
            if cfg.get("ports"):
                assert plan["managed"] and plan["endpoints"]
                assert all(endpoint["callers"] for endpoint in plan["endpoints"])
            else:
                assert not plan["endpoints"]
                assert plan["managed"] == bool(plan["providers"])
        for caller in plan.get("callers", {}).values():
            if "metadata" in caller:
                REAL.PODMAN.podman_service_normalize(caller["metadata"], caller["service"])
        planned.append(plan)
        if entry["name"] == "adminer":
            adminer_plan = plan
    assert len(planned) == len(entries)
    assert adminer_plan is not None
    assert [
        (p["runtime"]["service"], [(e["ids"], e["port"], e["callers"]) for e in p["endpoints"]]) for p in adminer_plan["providers"]
    ] == [("haproxy", [(["haproxy/postgres"], 5432, ["adminer"])])]
    assert adminer_plan["callers"]["adminer"]["binding"]["account"] == "podman-adminer"
    pg = next(plan for plan in planned if plan.get("service") == "haproxy:mgt")
    assert "infisical" in next(e for e in pg["endpoints"] if e["port"] == 5432)["callers"]
    assert any(plan.get("legacy_publications") and plan["managed"] for plan in planned)
    fresh = next(plan for plan in planned if plan.get("service") == "newapp")
    assert not fresh["legacy_publications"]
    assert fresh["managed"] and fresh["callers"]["newapp"]["binding"]["account"] == "podman-newapp"
    assert any(p["runtime"]["name"] == "haproxy:mgt" and p["endpoints"][0]["port"] == 5432 for p in fresh["providers"])


def test_host_listener_removal_uses_runtime_dependent_guard(monkeypatch):
    from ansible.plugins.action import ActionBase

    planner = load("ansible/action_plugins/service_firewall_plan.py", "host_listener_removal_plan")
    listener = {
        "runtime": "podman",
        "name": "dns-secondary",
        "network_mode": "host",
        "deploy": {"hosts": ["plex"]},
        "host_listeners": {"dns": {"port": 53, "protocol": "udp", "sources": ["192.0.2.0/24"]}},
    }
    app = {"runtime": "podman", "systemd": {"requires": ["dns-secondary.service"]}, "deploy": {"hosts": ["plex"]}}
    scope = {
        "services_controller_host": "mgt",
        "groups": {"all": ["mgt", "plex"]},
        "svcfiles": {"dns": listener, "app": app, "disabled": app | {"enabled": False}},
    }
    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    monkeypatch.setattr(planner.MGT, "bootstrap_metadata", lambda *_: [])
    action = object.__new__(planner.ActionModule)
    action._task = SimpleNamespace(args={"entry": {"name": "dns", "runtime": "podman", "config": listener}, "action": "remove"})
    action._templar = SimpleNamespace(template=lambda value, **_: value)
    action._loader = SimpleNamespace(load_from_file=lambda path, **_: {Path(path).parts[-3] + "_podman_services": []})
    plan = action.run(task_vars=scope)["ansible_facts"]["service_firewall_lifecycle_plan"]
    assert [dependent["service"] for dependent in plan["dependents"]] == ["app"]

    monkeypatch.setattr(REMOTE, "runtime_check", lambda dependent, expected: {"running": dependent["service"] == "app"})
    request = {"host": "plex", "dependents": plan["dependents"]}
    with pytest.raises(ValueError, match="active dependent must be retired explicitly first: app"):
        REMOTE.run_lifecycle(None, None, {"request": request, "phase": "check_dependents"})
    monkeypatch.setattr(REMOTE, "runtime_check", lambda *_: {"running": False})
    assert REMOTE.run_lifecycle(None, None, {"request": request, "phase": "check_dependents"}) == {"changed": False}


def test_future_clients_do_not_create_a_provider_startup_cycle():
    policy = {"callers": {"future": [{"kind": "service", "runtime": "docker"}]}, "managed_services": {}}
    message = "future: no local running caller for docker:future_future"
    assert ENGINE.deferred_caller(policy, message)
    assert not ENGINE.deferred_caller(policy, "future: docker inspect failed (1)")
    policy["managed_services"]["future:mgt"] = {"runtime": {"service": "future"}}
    assert not ENGINE.deferred_caller(policy, message)
    policy["managed_services"] = {}
    policy["callers"]["future"].append({"kind": "container", "verified": True})
    assert not ENGINE.deferred_caller(policy, message)


def test_cancelled_preparation_keeps_an_existing_writer_and_all_protection(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    desired = request()
    ENGINE.transact(store, desired, "stage", "stage", lambda _: None)
    protected = deepcopy(store.current["endpoints"])

    def must_not_stop_or_test_absence(phase):
        raise AssertionError("preparation cancellation must not stop an old writer")

    ENGINE.transact(store, desired, "cancel", "stage", must_not_stop_or_test_absence)
    assert store.current["endpoints"] == protected
    assert store.current["managed_services"]["utility"]["failed_stage"]
    ENGINE.transact(store, desired, "stage", "retry", lambda _: None)


@pytest.mark.parametrize("backend", ["legacy", "nf_tables"])
def test_worker_transactions_adopt_only_the_selected_ports_and_preserve_sources(tmp_path, monkeypatch, backend):
    workers = load("tests/unit/test_worker_backend_firewall.py", "lifecycle_worker_fixture")
    helper = workers.HELPER if hasattr(workers, "HELPER") else workers.FW

    class WorkerStore(Store):
        def __init__(self):
            super().__init__(tmp_path / "policy.json", monkeypatch)
            self.kernel = workers.Kernel(backend)
            self.current = {
                "schema": 1,
                "backend": backend,
                "inventory_host": "storage",
                "inventory_address": "192.0.2.20",
                "sources": ["192.0.2.48"],
                "sources_verified": True,
                "ports": [22601, 22602],
            }
            helper.reconcile(self.current, run=self.kernel.run)

        def validate(self, policy):
            helper.validate_policy(policy)

        def audit(self, policy, recovering=False):
            assert helper.reconcile(policy, "check", run=self.kernel.run)["compliant"]

        def test(self, policy, request, phase):
            helper.reconcile(policy, "validate", run=self.kernel.run)

        def apply(self, policy, request, phase):
            return helper.reconcile(policy, run=self.kernel.run)

    store = WorkerStore()
    desired = request() | {"profile": "workers", "host": "storage", "address": "192.0.2.20", "sources": None}
    desired["endpoints"][0]["port"] = 22601

    def baseline(phase):
        return {"baseline_ports": [22601]} if phase == "dependencies" else None

    ENGINE.transact(store, desired, "stage", "one", baseline)
    ENGINE.transact(store, desired, "finish", "one", baseline)
    changed = deepcopy(desired)
    changed["endpoints"][0]["port"] = 18510
    ENGINE.transact(store, changed, "stage", "two", baseline)
    assert store.current["ports"] == [18510, 22601, 22602]
    ENGINE.transact(store, changed, "finish", "two", baseline)
    assert store.current["ports"] == [18510, 22602]
    assert store.current["sources"] == ["192.0.2.48"] and store.current["sources_verified"] is True
    invalid = deepcopy(changed) | {"sources": ["192.0.2.99"]}
    before = store.path.read_bytes()
    with pytest.raises(ValueError, match="source declaration changed"):
        ENGINE.transact(store, invalid, "stage", "bad", baseline)
    assert store.path.read_bytes() == before


def test_worker_probe_counters_follow_generated_allow_rules_and_port_ranges(monkeypatch):
    import shlex

    worker = load("tests/unit/test_worker_backend_firewall.py", "counter_worker_fixture").FW
    policy = {"sources": ["192.0.2.48", "2001:db8::48"], "inventory_address": "192.0.2.20", "ports": [22601, 22602]}
    rules = {family: worker.desired_rules(policy, family, {"192.0.2.20", "2001:db8::20"}) for family in [4, 6]}
    observed = {"packets": 3}

    def saved(argv):
        assert argv[:2] in [["iptables-save", "-c"], ["ip6tables-save", "-c"]]
        family = 6 if argv[0].startswith("ip6") else 4
        chains = worker.CHAINS[argv[-1]]
        return "\n".join(
            f"[{observed['packets'] if family == 4 and chain == 'SKY-WBACK-FWD' and rule[-1] == 'ACCEPT' else 0}:60] "
            + shlex.join(["-A", chain, *rule])
            for chain in chains
            for rule in rules[family][chain]
        )

    monkeypatch.setattr(REMOTE, "command", saved)
    before = REMOTE.counters(worker, "workers", {22601, 22603})
    observed["packets"] += 1
    after = REMOTE.counters(worker, "workers", {22601, 22603})
    assert after["4:22601"] > before["4:22601"]
    assert after["6:22601"] == before["6:22601"] == 0
    assert "4:22603" not in after and "6:22603" not in after


def test_nat_collision_projection_is_read_only_and_rejects_opaque_rules():
    calls = []
    native = {
        "nftables": [
            {"table": {"family": "ip", "name": "nat"}},
            {
                "rule": {
                    "table": "netavark",
                    "expr": [
                        {"match": {"op": "==", "left": {"payload": {"protocol": "tcp", "field": "dport"}}, "right": 18500}},
                        {"dnat": {"addr": "198.51.100.2", "port": 8080}},
                    ],
                }
            },
        ]
    }

    def read(argv):
        calls.append(argv)
        return (
            "-A DOCKER -p tcp --dport 18501 -j DNAT --to-destination 198.51.100.3:80\n"
            "-A NETAVARK-HOSTPORT-DNAT -p udp --dport 18502 -j DNAT --to-destination 198.51.100.3:53\n"
        )

    assert REMOTE.nat_publications(native, read) == {18500, 18501}
    assert calls == [["iptables-save", "-t", "nat"]]  # No absent ip6 table initialization.
    assert REMOTE.nat_publications(native, read, include_udp=True) == {18500, 18501, 18502}
    native["nftables"][1]["rule"]["expr"][0]["match"]["right"] = "@opaque-map"
    with pytest.raises(ValueError, match="native DNAT map"):
        REMOTE.nat_publications(native, read)


def test_removal_reserves_existing_ports_without_adding_changed_declarations(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    original = request()
    ENGINE.transact(store, original, "stage", "first", lambda _: None)
    ENGINE.transact(store, original, "finish", "first", lambda _: None)
    protected = deepcopy(store.current["endpoints"])
    events = len(store.events)
    changed = request(port=18099) | {"action": "remove"}
    ENGINE.transact(store, changed, "prepare_remove", "remove", lambda _: None)
    assert store.current["endpoints"] == protected
    assert store.events[events:] == ["audit", "write"]
    observed = []
    ENGINE.transact(store, changed, "remove", "remove", observed.append)
    assert ("obsolete_absent", [18010]) in observed
    assert store.current["endpoints"] == []


def test_removing_client_preserves_provider_and_retained_binding_without_allowing_missing_identity(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = request("client", 18030)
    client["runtime"]["binding"] = {"kind": "service", "runtime": "docker", "phase": "docker", "selector": "client_client"}
    provider = request("provider", 18040)
    provider["endpoints"][0]["callers"] = ["client"]
    provider["callers"] = {"client": client["runtime"]}
    for desired in [client, provider]:
        ENGINE.transact(store, desired, "stage", desired["service"], lambda _: None)
        ENGINE.transact(store, desired, "finish", desired["service"], lambda _: None)
    preserved = deepcopy(next(e for e in store.current["endpoints"] if e["service"] == "provider"))
    removing = client | {"action": "remove"}
    ENGINE.transact(store, removing, "prepare_remove", "remove", lambda _: None)
    ENGINE.transact(store, removing, "remove", "remove", lambda _: None)
    assert store.current["endpoints"] == [preserved]
    assert store.current["callers"]["client"] == [client["runtime"]["binding"]]
    assert store.current["managed_services"]["client"]["removed"]
    original_resolver = MGT.FW.container_identities

    def missing(binding, run):
        raise MGT.FW.MissingRuntimeCaller("no local running caller for docker:client_client")

    monkeypatch.setattr(MGT.FW, "container_identities", missing)
    resolved, pending = MGT.FW.resolve_callers(store.current, store.kernel.run, account_lookup=lambda _: SimpleNamespace(pw_uid=2222))
    assert not resolved["client"] and not pending

    def failed(binding, run):
        raise RuntimeError("inspect failed")

    monkeypatch.setattr(MGT.FW, "container_identities", failed)
    with pytest.raises(ValueError, match="inspect failed"):
        MGT.FW.resolve_callers(store.current, store.kernel.run, account_lookup=lambda _: SimpleNamespace(pw_uid=2222))
    monkeypatch.setattr(MGT.FW, "container_identities", original_resolver)


def test_remove_runtime_dependency_guard_uses_declared_dependencies_not_acl_callers(tmp_path, monkeypatch):
    desired = request() | {"action": "remove", "root": str(tmp_path)}
    policy_path = tmp_path / "policy.json"
    policy_path.write_text("NONPRODUCTION")
    store = SimpleNamespace(root=tmp_path, policy_path=policy_path, profile="mgt", flash=False)
    monkeypatch.setattr(REMOTE, "Store", lambda *args: store)

    def transaction(store, request, phase, token, runtime):
        runtime("dependencies")
        return {"changed": False}

    engine = SimpleNamespace(transact=transaction)
    calls = []

    def inspect(record, expected):
        calls.append(record["service"])
        return {"running": True, "ports": {}}

    monkeypatch.setattr(REMOTE, "runtime_check", inspect)
    data = {"request": desired, "phase": "prepare_remove", "token": "remove", "helper": "", "units": {}}
    REMOTE.run_lifecycle(engine, None, data)
    assert calls == []  # proxy is an allowed caller, not a runtime dependent
    desired["dependents"] = [identity("dependent")]
    with pytest.raises(ValueError, match="active dependent.*dependent"):
        REMOTE.run_lifecycle(engine, None, data)
    monkeypatch.setattr(REMOTE, "runtime_check", lambda *args: {"ports": {}})
    REMOTE.run_lifecycle(engine, None, data)
    desired["dependents"][0]["hosts"] = ["another-host"]
    with pytest.raises(ValueError, match="another host"):
        REMOTE.run_lifecycle(engine, None, data)


@pytest.mark.parametrize("storage,matched,ready", [("bind", 0, True), ("bind", 1, False), ("volume", 0, False)])
def test_only_inspected_empty_bind_storage_avoids_an_existing_data_transition(monkeypatch, storage, matched, ready):
    from ansible.plugins.action import ActionBase

    check = load("ansible/action_plugins/service_operational_check.py", "lifecycle_storage_test")
    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    action = object.__new__(check.ActionModule)
    metadata = {"name": "new-service", "volumes": {"data": {"type": storage, "source": "/nonproduction/data"}}}
    action._task = SimpleNamespace(check_mode=False, args={"phase": "ownership", "metadata": metadata})
    action.runtime = lambda *args: {"managed": False}
    calls = []

    def module(name, args):
        calls.append(name)
        return {"stat": {"exists": True, "isdir": True}, "matched": matched, "skipped_paths": {}}

    action.module = module
    result = action.run(task_vars={})
    assert result["ownership_transition"] is ready
    if storage == "volume":
        assert not calls


@pytest.mark.parametrize("exists,matched", [(False, 0), (True, 0), (True, 1)])
def test_restored_data_never_uses_an_empty_or_missing_bind_as_a_fresh_store(monkeypatch, exists, matched):
    from ansible.plugins.action import ActionBase

    check = load("ansible/action_plugins/service_operational_check.py", "lifecycle_restored_storage_test")
    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    action = object.__new__(check.ActionModule)
    metadata = {
        "name": "syncthing",
        "operational_requirements": {"acl": [], "ownership_transition": True, "restored_data": True},
        "volumes": {"config": {"type": "bind", "source": "/nonproduction/restored", "read_only": False}},
    }
    action._task = SimpleNamespace(check_mode=False, args={"phase": "ownership", "metadata": metadata})
    action.runtime = lambda *args: {"managed": False}
    action.module = lambda name, args: {
        "stat": {"exists": exists, "isdir": True},
        "matched": matched,
        "skipped_paths": {},
    }
    result = action.run(task_vars={})
    assert result["ownership_transition"] is False


def test_new_rootful_podman_caller_can_wait_without_inventing_a_container_identity():
    binding = {"kind": "service", "runtime": "podman", "phase": "podman", "mode": "rootful", "selector": "future"}
    with pytest.raises(MGT.FW.MissingRuntimeCaller):
        MGT.FW.container_identities(binding, lambda argv: "" if "ps" in argv else (_ for _ in ()).throw(AssertionError("unexpected read")))
    policy = {"callers": {"future": [binding]}, "managed_services": {}}
    assert ENGINE.deferred_caller(policy, "future: no local running caller for podman:future")
    policy["managed_services"]["future"] = {"runtime": {"service": "future"}}
    assert not ENGINE.deferred_caller(policy, "future: no local running caller for podman:future")


@pytest.mark.parametrize("standalone", [False, True])
def test_unlisted_docker_project_members_are_rejected_before_lifecycle_mutation(monkeypatch, standalone):
    from ansible.errors import AnsibleActionFail
    from ansible.plugins.action import ActionBase

    check = load("ansible/action_plugins/service_operational_check.py", "lifecycle_membership_test")
    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    action = object.__new__(check.ActionModule)
    metadata = {
        "name": "utility",
        "runtime": "docker",
        "deploy": {"hosts": "manager", "type": "container" if standalone else "swarm", "constraints": []},
    }
    action._task = SimpleNamespace(check_mode=False, args={"phase": "placement", "metadata": metadata})
    calls = []

    def unexpected_runtime(*args):
        calls.append("runtime")
        return {"managed": False}

    action.runtime = unexpected_runtime
    action.command = lambda argv: "unlisted-id\tother-service" if standalone else "utility_other-service"
    with pytest.raises(AnsibleActionFail, match="other"):
        action.run(task_vars={"groups": {"all": ["manager"]}})
    assert calls == []
    action.command = lambda argv: "selected-id\tutility" if standalone else "utility_utility"
    assert action.run(task_vars={"groups": {"all": ["manager"]}})["managed"] is False
    assert calls == ["runtime"]


def test_changed_retry_retires_ports_from_a_failed_prior_stage(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    original, changed = request(port=18010), request(port=18011)
    store.fail = "apply"
    with pytest.raises(RuntimeError, match="apply failure"):
        ENGINE.transact(store, original, "stage", "failed", lambda _: None)
    store.fail = None
    ENGINE.transact(store, changed, "stage", "retry", lambda _: None)
    observed = []
    ENGINE.transact(store, changed, "finish", "retry", observed.append)
    assert ("obsolete_absent", [18010]) in observed
    assert [e["port"] for e in store.current["endpoints"]] == [18011]
    worker = {"sources_verified": True, "sources": ["192.0.2.48"], "ports": []}
    original["profile"] = changed["profile"] = "workers"
    stage = ENGINE.merge(worker, original, "stage", "failed")
    stage["managed_services"]["utility"]["pending"] = False
    retried = ENGINE.merge(stage, changed, "stage", "retry")
    final = ENGINE.merge(retried, changed, "finish", "retry")
    assert final["ports"] == [18011]


def test_qualified_probe_requires_the_exact_verified_native_binding(monkeypatch):
    binding = REAL.context()["hostvars"]["rocky"]["service_firewall_local_callers"]["controller"]
    desired = request("haproxy:mgt", 5432)
    desired["callers"] = {"controller": {"binding": binding}}
    desired["endpoints"][0]["callers"] = ["controller"]

    def no_runtime_query(argv):
        raise AssertionError("a native caller must never be passed to a container inspection")

    monkeypatch.setattr(REMOTE, "command", no_runtime_query)
    policy = {"callers": {"controller": [binding]}}
    (audit,) = REMOTE.qualified_probes(desired, policy)["handshakes"]
    assert audit["caller"] == "controller" and "not_probed" in audit and "connected" not in audit

    for rejected in ({}, {"callers": {"controller": [binding | {"uid": binding["uid"] + 1}]}}):
        with pytest.raises(ValueError, match="missing its verified installed binding"):
            REMOTE.qualified_probes(desired, rejected)


def test_new_rootless_client_without_a_manager_does_not_block_its_provider(monkeypatch):
    desired = request()
    policy = {"callers": {"proxy": [desired["callers"]["proxy"]["binding"]]}, "managed_services": {}}
    monkeypatch.setattr(REMOTE.pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=2147483000))
    original_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda path: False if str(path) == "/run/user/2147483000" else original_is_dir(path))

    def no_runtime_query(argv):
        raise AssertionError("inactive future caller must not activate/query a runtime")

    monkeypatch.setattr(REMOTE, "command", no_runtime_query)
    result = REMOTE.qualified_probes(desired, policy)
    assert result["handshakes"][0]["pending_activation"] is True
    assert "connected" not in result["handshakes"][0]
    assert not ENGINE.future_caller({}, "unknown")


def provider_request(store, name="newapp"):
    provider = request("database", 5432)
    provider["endpoints"][0]["ids"] = ["database/postgres"]
    provider["endpoints"][0]["destination"] = 5432
    provider["endpoints"][0]["callers"] = ["oldapp"]
    provider["callers"] = {"oldapp": identity("oldapp")}
    if not store.current["endpoints"]:
        ENGINE.transact(store, provider, "stage", "provider", lambda _: None)
        ENGINE.transact(store, provider, "finish", "provider", lambda _: None)
    client = request(name)
    client["endpoints"] = []
    client["providers"] = [{"runtime": provider["runtime"], "endpoints": [provider["endpoints"][0] | {"callers": [name]}]}]
    return client


def test_client_access_uses_existing_provider_and_cleans_only_owned_contributions(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = provider_request(store)
    original = deepcopy(store.current)
    events = []
    ENGINE.access_transact(store, client, "access_stage", "new", events.append)
    endpoint = store.current["endpoints"][0]
    assert endpoint["callers"] == ["newapp", "oldapp"]
    assert store.current["callers"]["newapp"] == [client["runtime"]["binding"]]
    assert events == [("provider", client["providers"][0]["runtime"])]
    assert store.current["managed_services"]["newapp"]["access"]["pending"]
    with pytest.raises(ValueError, match="unfinished provider/service operation"):
        ENGINE.access_transact(store, client, "access_stage", "competing-operation", lambda _: None)
    assert store.current["managed_services"]["newapp"]["access"]["token"] == "new"
    ENGINE.transact(store, client, "stage", "new", lambda _: None)
    ENGINE.access_transact(store, client, "access_activate", "new", lambda _: None)
    ENGINE.transact(store, client, "finish", "new", lambda _: None)
    ENGINE.access_transact(store, client, "access_finish", "new", lambda _: None)
    # Recreate reuses the same ownership rather than claiming the baseline ACL.
    ENGINE.access_transact(store, client, "access_stage", "recreate", lambda _: None)
    ENGINE.access_transact(store, client, "access_finish", "recreate", lambda _: None)
    ENGINE.access_transact(store, client | {"providers": []}, "access_remove", "remove", events.append)
    assert store.current["endpoints"] == original["endpoints"]
    assert store.current["callers"] == original["callers"]
    assert events[-1] == "absent"


def test_failed_client_access_and_concurrent_provider_changes_retain_current_union(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    a, b = provider_request(store), provider_request(store, "second")

    def stage(client):
        ENGINE.access_transact(store, client, "access_stage", client["service"], lambda _: None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(stage, [a, b]))
    store.fail = "apply"
    with pytest.raises(RuntimeError, match="apply failure"):
        ENGINE.access_transact(store, a, "access_activate", a["service"], lambda _: None)
    assert store.current["managed_services"][a["service"]]["access"]["failed"]
    assert set(store.current["endpoints"][0]["callers"]) == {"oldapp", "newapp", "second"}
    store.fail = None
    # A concurrent provider deployment cannot erase a client's contribution.
    provider = request("database", 5432)
    provider["endpoints"][0].update(ids=["database/postgres"], destination=5432, callers=["oldapp"])
    provider["callers"] = {"oldapp": identity("oldapp")}
    ENGINE.transact(store, provider, "stage", "provider-update", lambda _: None)
    ENGINE.transact(store, provider, "finish", "provider-update", lambda _: None)
    assert set(store.current["endpoints"][0]["callers"]) == {"oldapp", "newapp", "second"}
    ENGINE.access_transact(store, a, "access_abort", a["service"], lambda _: None)
    ENGINE.access_transact(store, a, "access_stage", "retry", lambda _: None)
    ENGINE.access_transact(store, a, "access_finish", "retry", lambda _: None)
    ENGINE.access_transact(store, a, "access_remove", "remove", lambda _: None)
    assert set(store.current["endpoints"][0]["callers"]) == {"oldapp", "second"}


def test_provider_access_rejects_changed_or_missing_provider_and_preserves_rollback_bindings(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = provider_request(store)
    old = deepcopy(store.current)
    changed = deepcopy(client)
    changed["providers"][0]["endpoints"][0]["destination"] = 5433
    with pytest.raises(ValueError, match="missing or changed"):
        ENGINE.access_transact(store, changed, "access_stage", "x", lambda _: None)
    with pytest.raises(RuntimeError, match="provider unavailable"):
        ENGINE.access_transact(store, client, "access_stage", "x", lambda _: (_ for _ in ()).throw(RuntimeError("provider unavailable")))
    assert store.current == old
    # An accepted baseline binding must survive removal of a new contribution.
    baseline = {"kind": "local", "phase": "podman", "account": "podman-newapp", "uid": 2222, "verified": True, "restart_verified": True}
    store.current["callers"]["newapp"] = [baseline]
    ENGINE.access_transact(store, client, "access_stage", "x", lambda _: None)
    ENGINE.access_transact(store, client, "access_remove", "remove", lambda _: None)
    assert baseline in store.current["callers"]["newapp"]
    assert "newapp" not in store.current["endpoints"][0]["callers"]


@pytest.mark.parametrize("drift", ["image", "health", "missing"])
def test_client_removal_does_not_need_a_canonical_healthy_provider(tmp_path, monkeypatch, drift):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = provider_request(store)
    provider_policy = deepcopy(store.current)
    ENGINE.access_transact(store, client, "access_stage", "deploy", lambda _: None)
    ENGINE.access_transact(store, client, "access_finish", "deploy", lambda _: None)
    installed = deepcopy(store.current)
    store.root, store.policy_path = tmp_path, store.path
    monkeypatch.setattr(REMOTE, "Store", lambda *args: store)
    monkeypatch.setattr(REMOTE, "runtime_command", lambda record: (["fixture-runtime", record["service"]], []))
    running, calls = {"newapp": True}, []

    def run(argv):
        service = argv[1]
        calls.append(service)
        if argv[2] == "ps":
            return "a" * 64 if running.get(service, drift != "missing") else ""
        return json.dumps(
            {
                "id": "a" * 64,
                "running": True,
                "pid": 321,
                "image": "registry.invalid/nonproduction:old" if drift == "image" else client["providers"][0]["runtime"]["image"],
                "state": {"Health": {"Status": "unhealthy" if drift == "health" else "healthy"}},
                "ports": {},
            }
        )

    runtime_check = REMOTE.runtime_check
    monkeypatch.setattr(REMOTE, "runtime_check", lambda record, expected: runtime_check(record, expected, run))

    def execute(request, phase):
        return REMOTE.run_lifecycle(ENGINE, None, {"request": request, "phase": phase, "token": "operation", "helper": "", "units": {}})

    reason = {"image": "image differs", "health": "not become healthy", "missing": "missing or ambiguous"}[drift]
    failures = []
    for phase in ["access_inspect", "access_stage"]:
        with pytest.raises(ValueError, match=reason) as failure:
            execute(client, phase)
        failures.append(str(failure.value))
        assert store.current == installed

    removal = client | {"action": "remove"}
    calls.clear()
    assert not execute(removal, "access_inspect")["changed"]
    assert not calls and store.current == installed
    # Cleanup must still fail closed until the selected client has stopped.
    with pytest.raises(ValueError, match="running writer"):
        execute(removal, "access_remove")
    assert store.current == installed
    running["newapp"] = False
    assert execute(removal, "access_remove")["changed"]
    assert store.current == provider_policy
    assert not execute(removal, "access_remove")["changed"]
    assert set(calls) == {"newapp"}  # No provider CLI or application lifecycle operation.
    assert all(message.startswith("provider database:") for message in failures)


@pytest.mark.parametrize("phase", ["access_inspect", "access_remove"])
@pytest.mark.parametrize("change", ["placement", "publication"])
def test_removal_keeps_provider_ownership_and_publication_checks(tmp_path, monkeypatch, phase, change):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = provider_request(store)
    ENGINE.access_transact(store, client, "access_stage", "deploy", lambda _: None)
    ENGINE.access_transact(store, client, "access_finish", "deploy", lambda _: None)
    installed = deepcopy(store.current)
    client["action"] = "remove"
    if change == "placement":
        client["providers"][0]["runtime"]["hosts"] = ["another-host"]
    else:
        client["providers"][0]["endpoints"][0]["destination"] = 5433
    with pytest.raises(ValueError, match="ownership/placement differs|publication missing or changed"):
        ENGINE.access_transact(store, client, phase, "remove", lambda _: None)
    assert store.current == installed


def test_inverse_provider_planner_selects_only_declared_client_access():
    catalog = {
        name: {
            "name": name,
            "runtime": "podman",
            "image": "nonproduction:1",
            "deploy": {"hosts": "manager", "execution": {"mode": "rootless", "host_user": "podman-" + name}},
        }
        for name in ["database", "oldapp", "newapp", "irc"]
    }
    catalog["database"]["ports"] = {"postgres": {"published": 5432, "target": 5432}}
    catalog["newapp"]["postgres"] = {"enable": True}
    catalog["irc"]["ports"] = {"irc": {"published": 16502, "target": 6502, "exposure": "private", "callers": ["newapp"]}}
    planner = load("ansible/action_plugins/mgt_firewall_plan.py", "provider_postgres_planner")
    for cfg in catalog.values():
        cfg["operational_requirements"] = {"acl": ["mgt_backends"]}
    legacy = planner.build_plan(catalog, "manager", lambda value, _: value, [], {"all": ["manager"]})
    plan = DECL.plan(
        "newapp",
        catalog,
        "manager",
        [],
        {"manager": {"local_ip": "192.0.2.48"}},
        [],
        [e | {"host": "manager"} for e in legacy["endpoints"]],
    )
    assert {p["runtime"]["service"] for p in plan["providers"]} == {"database", "irc"}
    assert all(e["callers"] == ["newapp"] for p in plan["providers"] for e in p["endpoints"])


def swarm_evidence_fixture(mode="replicated", failure=None):
    record = identity("selected") | {"binding": {"runtime": "docker", "selector": "selected_selected"}, "swarm_mode": mode}
    inventory = {"manager": {"ansible_host": "manager", "docker_services_host": "fixture"}}
    state, calls = {"stopped": False, "removed": False, "constraint": None}, []

    def run(argv):
        calls.append(argv)
        cmd = argv[3:]
        if cmd[:2] == ["service", "inspect"]:
            if state["removed"]:
                return None
            return json.dumps(
                {
                    "id": "replacement" if state.get("replaced") else "immutable-id",
                    "name": "selected_selected",
                    "version": 2 if state["stopped"] else 1,
                    "labels": {"com.docker.stack.namespace": "selected"},
                    "constraints": [state["constraint"]] if state["constraint"] else [],
                    "mode": {"Global": {}} if mode == "global" else {"Replicated": {"Replicas": 0 if state["stopped"] else 1}},
                }
            )
        if cmd[:2] == ["service", "ps"]:
            return "exact-task"
        if cmd[:3] == ["inspect", "--type", "task"]:
            if failure == "history" and state["stopped"]:
                return None
            return json.dumps(
                {
                    "id": "exact-task",
                    "service_id": "immutable-id",
                    "node_id": "actual-node-id",
                    "state": "running" if failure == "wait" or not state["stopped"] else "shutdown",
                }
            )
        if cmd[:2] == ["node", "ls"]:
            assert cmd == ["node", "ls", "-q"]
            return "actual-node-id"
        if cmd[:2] == ["node", "inspect"]:
            return json.dumps({"id": "actual-node-id", "host": "manager", "label": "fixture"})
        if cmd[:2] in [["service", "update"], ["service", "scale"]]:
            if failure == "stop":
                raise RuntimeError("contained command failed")
            state["stopped"] = True
            if "--constraint-add" in cmd:
                state["constraint"] = cmd[cmd.index("--constraint-add") + 1]
            return ""
        if cmd[:2] == ["service", "rm"]:
            state["removed"] = True
            return ""
        if cmd[0] == "info":
            return json.dumps("actual-node-id")
        if cmd[0] == "ps":
            return "writer" if state.get("writer_remains") else ""
        raise AssertionError(argv)

    return record, inventory, state, calls, run


@pytest.mark.parametrize(
    "mode,failure", [("global", None), ("global", "stop"), ("global", "wait"), ("replicated", None), ("replicated", "history")]
)
def test_swarm_failure_containment_is_mode_aware_scoped_and_retryable(mode, failure):
    record, inventory, state, calls, run = swarm_evidence_fixture(mode, failure)
    if failure in {"stop", "wait"}:
        with pytest.raises((ValueError, RuntimeError), match="did not quiesce|command failed"):
            CONTAIN.quiesce_swarm(record, inventory, run, sleep=lambda _: None)
        return
    staged = CONTAIN.quiesce_swarm(record, inventory, run, sleep=lambda _: None)
    assert not staged["contained"]
    snapshot = staged["snapshot"]
    observed = [CONTAIN.observe_node(snapshot, node, run)["observation"] for node in snapshot["nodes"]]
    assert CONTAIN.verify_swarm(snapshot, observed, inventory, run)["contained"]
    mutations = [a for a in calls if a[3:5] in [["service", "rm"], ["service", "scale"]]]
    assert all(a[-1] == ("immutable-id" if mode == "global" else "immutable-id=0") for a in mutations)
    assert bool(state["removed"]) is (mode == "global")


def test_swarm_missing_or_conflicting_node_evidence_cannot_authorize_absence():
    record, inventory, state, calls, run = swarm_evidence_fixture(failure="history")
    snapshot = CONTAIN.quiesce_swarm(record, inventory, run, sleep=lambda _: None)["snapshot"]
    with pytest.raises(ValueError, match="evidence unavailable"):
        CONTAIN.verify_swarm(snapshot, [], inventory, run)
    state["writer_remains"] = True
    observation = CONTAIN.observe_node(snapshot, snapshot["nodes"][0], run)["observation"]
    with pytest.raises(ValueError, match="writer remains"):
        CONTAIN.verify_swarm(snapshot, [observation], inventory, run)
    state["writer_remains"] = False
    observation = CONTAIN.observe_node(snapshot, snapshot["nodes"][0], run)["observation"]
    state["replaced"] = True
    with pytest.raises(ValueError, match="identity/spec replaced"):
        CONTAIN.verify_swarm(snapshot, [observation], inventory, run)


@pytest.mark.integration
@pytest.mark.parametrize("mode,stop_fails", [("global", False), ("global", True), ("global", "after-stop"), ("replicated", False)])
def test_production_stack_rescue_contains_exact_service_and_retains_original_failure(tmp_path, mode, stop_fails):
    import os
    import shutil
    import subprocess
    import sys

    import yaml
    from ansible_task_cases import walk_tasks

    plugins = tmp_path / "actions"
    plugins.mkdir()
    # Resolve the unselected Compose module without installed collections. Any
    # accidental execution fails instead of contacting a runtime.
    module = tmp_path / "collections/ansible_collections/community/docker/plugins/modules/docker_compose_v2.py"
    module.parent.mkdir(parents=True)
    module.write_text("raise AssertionError('unselected Compose runtime is inaccessible')\n")
    (plugins / "service_firewall_lifecycle.py").write_text(f"""
import importlib.util, json
from pathlib import Path
from types import SimpleNamespace
spec = importlib.util.spec_from_file_location('fixture', {str(Path(__file__).resolve())!r})
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)
class ActionModule(f.ACTION.ActionModule):
    def _execute_module(self, module_name, module_args, task_vars):
        data = json.loads(module_args['stdin'])
        root = Path(task_vars['fixture_root'])
        with (root / 'events').open('a') as log:
            log.write((data['phase'] + '-' + data['request']['phase'] if data['phase']=='contain' else data['phase']) + '\\n')
        try:
            if data['phase'] == 'contain':
                evidence = data['request']
                def run(argv):
                    cmd = argv[3:]
                    if cmd[:2] == ['service', 'inspect']:
                        if (root / 'removed').exists(): return None
                        mode = {{}} if task_vars['fixture_mode']=='Global' else {{'Replicas':0 if not (root/'writer').exists() else 1}}
                        return json.dumps({{'id':'exact-service-id','name':'utility_utility','version':1,
                                           'labels':{{'com.docker.stack.namespace':'utility'}},
                                           'constraints':[(root/'constraint').read_text()] if (root/'constraint').exists() else [],
                                           'mode':{{task_vars['fixture_mode']:mode}}}})
                    if cmd[:2] == ['service', 'ps']: return 'exact-task-id'
                    if cmd[:2] == ['node', 'ls']: return 'inventory-node-id'
                    if cmd[:2] == ['node', 'inspect']: return json.dumps({{'id':'inventory-node-id','host':'manager','label':'fixture'}})
                    if cmd[0]=='info': return json.dumps('inventory-node-id')
                    if cmd[0]=='ps': return 'writer' if (root/'writer').exists() else ''
                    if cmd[:2] in [['service', 'scale'], ['service', 'update'], ['service', 'rm']]:
                        if task_vars['fixture_stop_fails']:
                            if task_vars['fixture_stop_fails'] == 'after-stop': (root / 'writer').unlink(missing_ok=True)
                            raise RuntimeError('NONPRODUCTION scoped stop failed')
                        (root / 'writer').unlink(missing_ok=True)
                        if '--constraint-add' in cmd: (root/'constraint').write_text(cmd[cmd.index('--constraint-add')+1])
                        if cmd[1]=='rm': (root/'removed').touch()
                        return ''
                    if cmd[:3] == ['inspect', '--type', 'task']:
                        return json.dumps({{'id':'exact-task-id','service_id':'exact-service-id','node_id':'inventory-node-id',
                                           'state':'running' if (root/'writer').exists() else 'shutdown'}})
                    raise AssertionError(argv)
                if evidence['phase']=='quiesce': result=f.CONTAIN.quiesce_swarm(evidence['runtime'],evidence['inventory'],run,sleep=lambda _:None)
                elif evidence['phase']=='observe': result=f.CONTAIN.observe_node(evidence['snapshot'],evidence['node'],run)
                else: result=f.CONTAIN.verify_swarm(evidence['snapshot'],evidence['observations'],evidence['inventory'],run)

            else:
                store = f.Store(root / 'policy.json', SimpleNamespace(setattr=lambda obj, name, value: setattr(obj, name, value)))
                store.current = json.loads(store.path.read_text())
                store.kernel.state = {{int(k): v for k, v in json.loads((root / 'kernel.json').read_text()).items()}}
                def runtime(expected):
                    if expected == 'absent' and (root / 'writer').exists(): raise RuntimeError('selected writer remains')
                result = f.ENGINE.transact(store, data['request'], data['phase'], data['token'], runtime)
                (root / 'kernel.json').write_text(json.dumps(store.kernel.state))
            return {{'rc': 0, 'stdout': json.dumps(result)}}
        except (RuntimeError, ValueError) as error:
            return {{'rc': 1, 'stderr': str(error)}}
""")
    (plugins / "docker_services_contain.py").write_text(f"""
import importlib.util, json
from pathlib import Path
spec = importlib.util.spec_from_file_location('transport', {str(plugins / "service_firewall_lifecycle.py")!r})
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
class ActionModule(transport.f.CONTAIN_ACTION.ActionModule):
    def _execute_module(self, module_name, module_args, task_vars):
        data = json.loads(module_args['stdin'])
        module_args = {{**module_args, 'stdin': json.dumps({{'phase': 'contain', 'request': data}})}}
        return transport.ActionModule._execute_module(self, module_name, module_args, task_vars)
""")
    store = Store(tmp_path / "policy.json", SimpleNamespace(setattr=lambda obj, name, value: setattr(obj, name, value)))
    desired = request()
    # Keep caller rules independent of the selected writer's runtime.
    desired["runtime"]["binding"] = {"kind": "service", "runtime": "docker", "phase": "docker", "selector": "utility_utility"}
    desired["runtime"]["swarm_mode"] = mode
    ENGINE.transact(store, desired, "stage", "failed-operation", lambda _: None)
    later = request("later", 18011)
    if mode != "replicated":
        ENGINE.transact(store, later, "stage", "later-operation", lambda _: None)
    (tmp_path / "kernel.json").write_text(json.dumps(store.kernel.state))
    (tmp_path / "writer").touch()
    plan = {
        **desired,
        "managed": True,
        "controller": "manager",
        "hosts": ["manager"],
        "inventory": {"manager": "192.0.2.48"},
        "profile": {"manager": "mgt"},
        "token": "failed-operation",
        "providers": [],
        "access_hosts": [],
    }
    # Execute the production deploy/rescue block, replacing only the failing
    # application deployment boundary. No file/stack/runtime socket is reachable.
    stack_tasks = yaml.safe_load((ROOT / "ansible/roles/docker_services/tasks/sub_tasks/deploy/stack.yml").read_text())
    task = next(
        entry
        for entry in walk_tasks(stack_tasks)
        if any(
            child.get("ansible.builtin.include_tasks", {}).get("file", "").endswith("/contain.yml")
            for child in walk_tasks(entry.get("rescue", []))
        )
    )
    task["block"] = [{"name": "NONPRODUCTION deployment failure", "ansible.builtin.fail": {"msg": "original deployment failure"}}]
    # Exercise the final-batch helper outside the role and with role context.
    # Do not rewrite paths: doing so previously hid a deploy-only failure.
    tasks = tmp_path / "roles/docker_services/tasks/sub_tasks"
    (tasks / "deploy").mkdir(parents=True)
    shutil.copy(ROOT / "ansible/roles/docker_services/tasks/sub_tasks/deploy/all.yml", tasks / "deploy/all.yml")
    shutil.copy(ROOT / "ansible/roles/docker_services/tasks/sub_tasks/deploy/cancel_prepared.yml", tasks / "deploy/cancel_prepared.yml")
    shutil.copy(ROOT / "ansible/roles/docker_services/tasks/sub_tasks/contain.yml", tasks / "contain.yml")
    handoff = next(entry for entry in stack_tasks if "docker_services_unstarted_stacks" in entry.get("ansible.builtin.set_fact", {}))
    (tasks / "deploy/stack.yml").write_text(yaml.safe_dump([handoff, task]))

    playbook = tmp_path / "rescue.yml"
    variables = {
        "fixture_root": str(tmp_path),
        "fixture_mode": "Global" if mode == "global" else "Replicated",
        "fixture_stop_fails": stop_fails,
        "services_storage_host": "storage",
        "services_legacy_worker_host": "storage",
        "docker_services_deploy_stack_type": "swarm",
        "docker_services_deploy_stack_host_effective": "manager",
        "docker_services_deploy_stack_name": "utility",
        "docker_services_primary_manager": "manager",
        "docker_services_compose_stacks": {"utility": {"type": "swarm", "firewall_plans": {"utility": plan}}},
    }
    if mode != "replicated":
        later_plan = (plan | later) | {"profile": plan["profile"], "token": "later-operation"}
        variables["docker_services_compose_stacks"]["later"] = {"type": "swarm", "firewall_plans": {"later": later_plan}}
    selected_tasks = [
        {"ansible.builtin.set_fact": {"docker_services_compose_stacks": "{{ docker_services_compose_stacks }}"}},
        {
            "ansible.builtin.include_role": {"name": "docker_services", "tasks_from": "sub_tasks/deploy/stack"},
            "vars": {"_stack_def": "{{ docker_services_compose_stacks.utility }}"},
        }
        if mode == "replicated"
        else {"ansible.builtin.include_tasks": {"file": str(tasks / "deploy/all.yml")}},
    ]
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "manager",
                    "connection": "local",
                    "gather_facts": False,
                    "become": False,
                    "vars": variables,
                    "tasks": selected_tasks,
                }
            ],
            sort_keys=False,
        )
    )
    config = tmp_path / "ansible.cfg"
    config.write_text(
        f"[defaults]\ncollections_path={tmp_path / 'collections'}\nroles_path={tmp_path / 'roles'}:{ROOT / 'ansible/roles'}\naction_plugins={plugins}\nvars_plugins_enabled=\ninject_facts_as_vars=false\nstdout_callback=default\n[inventory]\nenable_plugins=yaml\n"
    )
    inventory = tmp_path / "inventory.yml"
    inventory.write_text(
        yaml.safe_dump(
            {
                "all": {
                    "hosts": {
                        "manager": {
                            "ansible_connection": "local",
                            "docker_swarm_node_labels": {"ansible_host": "manager", "docker_services_host": "fixture"},
                        }
                    }
                }
            }
        )
    )
    argv = [str(Path(sys.executable).parent / "ansible-playbook"), "-i", str(inventory), str(playbook)]

    def execute():
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=35,
            env={**os.environ, "ANSIBLE_CONFIG": str(config), "ANSIBLE_LOCAL_TEMP": str(tmp_path / "local")},
        )

    result = execute()
    assert result.returncode != 0 and "NONPRODUCTION deployment failure" in result.stdout, result.stdout + result.stderr
    policy = json.loads(store.path.read_text())
    saved = policy["managed_services"]["utility"]
    assert saved["pending"] is bool(stop_fails), result.stdout + result.stderr
    assert (tmp_path / "writer").exists() is (stop_fails is True)
    expected = ["contain-quiesce"] + ([] if stop_fails else ["contain-observe", "contain-verify"]) + ["abort"]
    if mode != "replicated":
        expected.append("cancel")
        assert not policy["managed_services"]["later"]["pending"]
        assert later["endpoints"][0] in policy["endpoints"]
    assert (tmp_path / "events").read_text().splitlines() == expected
    if stop_fails:
        assert saved["containment_failed"] and "Containment is inconclusive" in result.stdout
        # The same supported containment path succeeds after a transient stop
        # failure; no stale snapshot, node drain or daemon operation is needed.
        variables["fixture_stop_fails"] = False
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "manager",
                        "connection": "local",
                        "gather_facts": False,
                        "become": False,
                        "vars": variables,
                        "tasks": selected_tasks,
                    }
                ],
                sort_keys=False,
            )
        )
        retry = execute()
        assert retry.returncode != 0 and "original deployment failure" in retry.stdout
        assert not json.loads(store.path.read_text())["managed_services"]["utility"]["pending"]
        assert not (tmp_path / "writer").exists()


def test_access_withdrawal_and_shared_provider_declarations_keep_their_ownership(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = provider_request(store)
    ENGINE.access_transact(store, client, "access_stage", "first", lambda _: None)
    ENGINE.access_transact(store, client, "access_finish", "first", lambda _: None)
    # Withdrawing the relationship reconciles only the owned contribution.
    withdrawn = client | {"providers": []}
    ENGINE.access_transact(store, withdrawn, "access_stage", "withdraw", lambda _: None)
    ENGINE.access_transact(store, withdrawn, "access_finish", "withdraw", lambda _: None)
    assert store.current["endpoints"][0]["callers"] == ["oldapp"]
    ENGINE.access_transact(store, client, "access_stage", "second", lambda _: None)
    changed = deepcopy(client)
    changed["runtime"]["binding"]["account"] = "podman-other"
    with pytest.raises(ValueError, match="identity/placement changed"):
        ENGINE.access_transact(store, changed, "access_stage", "changed", lambda _: None)
    # A later explicit provider deployment may adopt the shared permission.
    provider = request("database", 5432)
    provider["endpoints"][0].update(
        ids=["database/postgres"], destination=5432, callers=["oldapp", "newapp"], purpose="declared private publication"
    )
    provider["callers"] = {name: identity(name) for name in ["oldapp", "newapp"]}
    ENGINE.transact(store, provider, "stage", "shared", lambda _: None)
    ENGINE.transact(store, provider, "finish", "shared", lambda _: None)
    ENGINE.access_transact(store, client, "access_remove", "remove", lambda _: None)
    assert store.current["endpoints"][0]["callers"] == ["newapp", "oldapp"]
    assert store.current["callers"]["newapp"] == [client["runtime"]["binding"]]


@pytest.mark.parametrize("target", ["manager", "rocky"])
def test_explicit_provider_relationship_is_discovered_without_a_legacy_catalog(target):
    catalog = {
        name: {
            "runtime": "podman",
            "image": "registry.invalid/nonproduction:1",
            "deploy": {"hosts": target, "execution": {"mode": "rootless", "host_user": "podman-" + name}},
        }
        for name in ["provider", "client", "unrelated"]
    }
    catalog["provider"]["ports"] = {"api": {"exposure": "private", "callers": ["client", "unrelated"], "published": 18030, "target": 8080}}
    hosts = {
        "manager": {"local_ip": "192.0.2.48"},
        "rocky": {"local_ip": "192.0.2.49", "service_firewall_local_identity": True},
    }
    result = DECL.plan("client", catalog, "manager", [], hosts)
    assert result["managed"] and result["providers"][0]["endpoints"][0]["callers"] == ["client"]
    assert not result["endpoints"]
    provider = DECL.plan("provider", catalog, "manager", [], hosts)
    assert provider["probe_host"] == target
    assert result["profile"][target] == "mgt"
    assert result["access_hosts"] == [target]
    assert provider["callers"]["client"]["binding"]["account"] == "podman-client"
    if target == "rocky":
        hosts["rocky"]["service_firewall_local_identity"] = False
        with pytest.raises(ValueError, match="explicitly enabled local identity"):
            DECL.plan("provider", catalog, "manager", [], hosts)
        hosts["rocky"]["service_firewall_local_identity"] = True
        catalog["client"]["deploy"]["hosts"] = "manager"
        with pytest.raises(ValueError, match="verified local identity"):
            DECL.plan("provider", catalog, "manager", [], hosts)


def test_docker_containment_action_check_mode_and_transport_errors_are_safe(monkeypatch):
    from ansible.plugins.action import ActionBase

    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    action = object.__new__(CONTAIN_ACTION.ActionModule)
    record = identity("utility") | {"binding": {"runtime": "docker", "selector": "utility_utility"}, "swarm_mode": "global"}
    action._task = SimpleNamespace(args={"phase": "quiesce", "runtime": record, "inventory_host": "manager"}, check_mode=True)
    calls = []

    def execute(**kwargs):
        calls.append(kwargs)
        assert json.loads(kwargs["module_args"]["stdin"])["runtime"] == record
        return {"rc": 1, "stderr": "NONPRODUCTION containment failed", "invocation": {"must_not_escape": True}}

    action._execute_module = execute
    assert action.run()["skipped"] and not calls
    action._task.check_mode = False
    result = action.run(task_vars={"hostvars": {"manager": {}}})
    assert result["failed"] and not result["contained"] and "evidence unavailable" in result["msg"]
    assert "invocation" not in result and "cmd" not in result
    assert len(calls) == 1


@pytest.mark.parametrize("phase", ["access_finish", "access_remove"])
@pytest.mark.parametrize("failure", ["test", "apply", "audit", "finalize"])
def test_permission_withdrawal_retains_identity_other_grants_and_retry_ownership(tmp_path, monkeypatch, failure, phase):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = provider_request(store)
    baseline = {"kind": "local", "phase": "podman", "account": "podman-newapp", "uid": 2222, "verified": True, "restart_verified": True}
    store.current["callers"]["newapp"] = [baseline]
    provider_a = {
        "ids": ["existing/api"],
        "service": "existing",
        "port": 18030,
        "destination": 8080,
        "callers": ["newapp"],
        "purpose": "retained provider-owned permission",
    }
    store.current["endpoints"].append(provider_a)
    store.apply(store.current, client, "stage")
    ENGINE.access_transact(store, client, "access_stage", "first", lambda _: None)
    ENGINE.access_transact(store, client, "access_finish", "first", lambda _: None)
    original_a = deepcopy(provider_a)
    if phase == "access_finish":
        client = deepcopy(client)
        client["providers"] = []
        ENGINE.access_transact(store, client, "access_stage", "remove", lambda _: None)
    audit, write = store.audit, store.write
    if failure in {"test", "apply"}:
        store.fail = failure
    elif failure == "audit":

        def fail_audit(policy, recovering=False):
            if policy["managed_services"]["newapp"].get("access", {}).get("withdrawing"):
                raise RuntimeError("audit failure")
            audit(policy, recovering)

        monkeypatch.setattr(store, "audit", fail_audit)
    else:

        def fail_finalize(policy):
            receipt = policy.get("managed_services", {}).get("newapp", {}).get("access", {})
            if not receipt.get("ports") and not receipt.get("withdrawing"):
                raise RuntimeError("finalize failure")
            write(policy)

        monkeypatch.setattr(store, "write", fail_finalize)
    with pytest.raises(RuntimeError, match=failure + " failure"):
        ENGINE.access_transact(store, client, phase, "remove", lambda _: None)
    assert store.current["managed_services"]["newapp"]["access"]["ports"] == [5432]
    assert original_a in store.current["endpoints"] and baseline in store.current["callers"]["newapp"]
    store.fail = None
    monkeypatch.setattr(store, "audit", audit)
    monkeypatch.setattr(store, "write", write)
    retry_token = "remove" if phase == "access_finish" else "retry"
    ENGINE.access_transact(store, client, phase, retry_token, lambda _: None)
    assert "newapp" not in next(e for e in store.current["endpoints"] if e["port"] == 5432)["callers"]
    assert original_a in store.current["endpoints"] and baseline in store.current["callers"]["newapp"]
    saved, events = deepcopy(store.current), list(store.events)
    assert not ENGINE.access_transact(store, client, phase, retry_token, lambda _: None)["changed"]
    assert store.current == saved and store.events.count("write") == events.count("write")


def test_cancel_releases_only_its_token_without_testing_or_stopping_providers(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    client = provider_request(store)
    ENGINE.access_transact(store, client, "access_stage", "completed", lambda _: None)
    ENGINE.access_transact(store, client, "access_finish", "completed", lambda _: None)
    finished, events = deepcopy(store.current), list(store.events)
    assert not ENGINE.access_transact(store, client, "access_cancel", "completed", pytest.fail)["changed"]
    assert store.current == finished and store.events == events

    ENGINE.access_transact(store, client, "access_stage", "owner", lambda _: None)
    current = deepcopy(store.current)
    with pytest.raises(ValueError, match="no longer belongs"):
        ENGINE.access_transact(store, client, "access_cancel", "competitor", lambda _: None)
    assert store.current == current

    def forbidden(*args, **kwargs):
        raise AssertionError("cancellation must not audit/stop/change running applications or protection")

    monkeypatch.setattr(store, "audit", forbidden)
    monkeypatch.setattr(store, "test", forbidden)
    monkeypatch.setattr(store, "prepare", forbidden)
    monkeypatch.setattr(store, "apply", forbidden)
    assert ENGINE.access_transact(store, client, "access_cancel", "owner", forbidden)["changed"]
    assert store.current["endpoints"] == current["endpoints"] and store.current["callers"] == current["callers"]
    events = list(store.events)
    assert not ENGINE.access_transact(store, client, "access_cancel", "owner", forbidden)["changed"]
    assert store.events == events


@pytest.mark.integration
def test_tcp_refusal_is_reported_as_tcp_with_rootless_context_and_continuity(monkeypatch):
    import os
    import socket
    import sys

    desired = request()
    name = next(iter(desired["callers"]))
    desired["callers"][name]["binding"] = {"runtime": "podman", "mode": "rootless", "account": "fixture", "selector": "fixture"}
    net, user = (os.readlink("/proc/self/ns/" + ns) for ns in ["net", "user"])
    # Reserve a local port without listening; no external service is contacted.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        desired["endpoints"][0].update(address="127.0.0.1", port=reserved.getsockname()[1])

        def command(argv, **kwargs):
            if "ps" in argv:
                return "fixture-container"
            if "inspect" in argv:
                return "1234"
            if argv[0] == "cat":
                return "1234 (fixture) " + " ".join(["0"] * 20)
            return net if argv[-1].endswith("/net") else user

        actual = REMOTE.namespace_probe

        def probe(argv):
            assert argv[:6] == ["nsenter", "--target", "1234", "--user", "--net", "--"]
            # Execute the production Python TCP body locally. Namespace entry
            # itself was separately observed on mgt and is not simulated as proof.
            return actual([sys.executable, "-c", argv[-2], argv[-1]])

        monkeypatch.setattr(REMOTE, "command", command)
        monkeypatch.setattr(REMOTE, "runtime_command", lambda record: (["fixture-runtime"], []))
        monkeypatch.setattr(REMOTE, "namespace_probe", probe)
        monkeypatch.setattr(ENGINE, "future_caller", lambda *args: False)
        with pytest.raises(REMOTE.ProbeError, match="TCP connect: connection refused.*ECONNREFUSED") as error:
            REMOTE.qualified_probes(desired)
        assert error.value.retryable
        assert name in str(error.value) and "127.0.0.1" in str(error.value)


def test_probe_startup_errors_are_distinct_sanitized_and_not_readiness_retries(monkeypatch):
    import subprocess

    for stderr, stage in [
        ("nsenter: reassociate to namespace failed: Operation not permitted SECRET_SENTINEL", "namespace entry"),
        ("nsenter: failed to execute /usr/bin/python3: No such file or directory SECRET_SENTINEL", "interpreter startup"),
    ]:
        monkeypatch.setattr(
            REMOTE.subprocess, "run", lambda *args, diagnostic=stderr, **kwargs: subprocess.CompletedProcess([], 1, "", diagnostic)
        )
        with pytest.raises(REMOTE.ProbeError, match=stage) as error:
            REMOTE.namespace_probe(["nsenter"])
        assert not error.value.retryable and "SECRET_SENTINEL" not in str(error.value)


def test_inconclusive_abort_reestablishes_reservation_even_after_a_premature_finish(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    desired = request()
    ENGINE.transact(store, desired, "stage", "operation", lambda _: None)
    ENGINE.transact(store, desired, "finish", "operation", lambda _: None)
    assert not store.current["managed_services"]["utility"]["pending"]
    with pytest.raises(ValueError, match="containment was not proved"):
        ENGINE.transact(store, desired | {"containment_verified": False}, "abort", "operation", lambda _: None)
    saved = store.current["managed_services"]["utility"]
    assert saved["pending"] and saved["manager_containment_failed"]
    with pytest.raises(ValueError, match="cannot cancel while containment remains unproved"):
        ENGINE.transact(store, desired, "cancel", "operation", pytest.fail)
    assert store.current["managed_services"]["utility"]["pending"]
    # Old buggy records could have pending=false despite a failed manager proof.
    saved["pending"] = False
    store.write(store.current)
    with pytest.raises(ValueError, match="manager containment remains unproved"):
        ENGINE.transact(store, desired, "stage", "another-operation", lambda _: None)
    removal = desired | {"action": "remove"}
    ENGINE.transact(store, removal, "prepare_remove", "scoped-removal", lambda _: None)
    assert store.current["managed_services"]["utility"]["removing"]


@pytest.mark.integration
def test_production_probe_retry_keeps_reservation_until_success(tmp_path):
    import os
    import shutil
    import subprocess
    import sys

    import yaml

    roles, actions = tmp_path / "roles", tmp_path / "actions"
    shutil.copytree(ROOT / "ansible/roles/service_firewall", roles / "service_firewall")
    tasks = roles / "service_firewall/tasks/lifecycle_probes.yml"
    body = yaml.safe_load(tasks.read_text())
    for task in body:
        if task.get("register") == "service_firewall_qualified_access":
            task.update(retries=1, delay=0)
    tasks.write_text(yaml.safe_dump(body))
    actions.mkdir()
    store = Store(tmp_path / "policy.json", SimpleNamespace(setattr=lambda obj, name, value: setattr(obj, name, value)))
    desired = request() | {"dependents": [], "providers": [], "sources": None, "source_addresses": [], "root": "/etc/skynet-mgt-firewall"}
    ENGINE.transact(store, desired, "stage", "operation", lambda _: None)
    (tmp_path / "kernel.json").write_text(json.dumps(store.kernel.state))
    (tmp_path / "mode").write_text("fail")
    (tmp_path / "count").write_text("0")
    (actions / "service_firewall_lifecycle.py").write_text(f"""
import importlib.util,json
from pathlib import Path
from types import SimpleNamespace
spec=importlib.util.spec_from_file_location('fixture',{str(Path(__file__).resolve())!r})
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
class ActionModule(f.ACTION.ActionModule):
    def _execute_module(self,module_name,module_args,task_vars):
        root=Path({str(tmp_path)!r});data=json.loads(module_args['stdin']);phase=data['phase']
        store=f.Store(root/'policy.json',SimpleNamespace(setattr=lambda obj,name,value:setattr(obj,name,value)))
        store.current=json.loads(store.path.read_text())
        store.kernel.state={{int(k):v for k,v in json.loads((root/'kernel.json').read_text()).items()}}
        with (root/'events').open('a') as out:out.write(phase+'\\n')
        if phase=='probe':
            assert store.current['managed_services']['utility']['pending'], 'reservation committed before probe'
            count=int((root/'count').read_text())+1;(root/'count').write_text(str(count))
            if (root/'mode').read_text()=='fail' or count==1:
                result={{'changed':False,'failed':True,'probe_retryable':True,'msg':'caller proxy -> 192.0.2.48:18010: TCP connect: connection refused (ECONNREFUSED)'}}
            else:
                result={{'changed':False,'handshakes':[{{'caller':'proxy','port':18010,'connected':True,'namespace_source':'192.0.2.48'}}]}}
        elif phase=='counters':
            counts={{}} if (root/'mode').read_text()=='missing-counter' else {{'4:18010':int((root/'count').read_text())}}
            result={{'changed':False,'counters':counts}}
        else:
            result=f.ENGINE.transact(store,data['request'],phase,data['token'],lambda _:None)
            (root/'kernel.json').write_text(json.dumps(store.kernel.state))
        return {{'rc':0,'stdout':json.dumps(result),'invocation':{{'source':'SECRET_SOURCE_MUST_NOT_ESCAPE'}}}}
""")
    plan = desired | {
        "managed": True,
        "controller": "manager",
        "hosts": ["manager"],
        "inventory": {"manager": "192.0.2.48"},
        "profile": {"manager": "mgt"},
        "token": "operation",
        "providers": [],
        "access_hosts": [],
    }
    plan["endpoints"] = [{**endpoint, "host": "manager"} for endpoint in desired["endpoints"]]
    play = tmp_path / "play.yml"
    play.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "manager",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "service_firewall_adapter_plan": plan,
                        "service_firewall_lifecycle_phase": "finish",
                        "services_storage_host": "storage",
                        "services_legacy_worker_host": "storage",
                    },
                    "tasks": [
                        {
                            "ansible.builtin.include_role": {
                                "name": "service_firewall",
                                "tasks_from": "lifecycle",
                                "apply": {"tags": ["recreate"]},
                            },
                            "tags": ["recreate"],
                        }
                    ],
                }
            ]
        )
    )
    config = tmp_path / "ansible.cfg"
    config.write_text(
        f"[defaults]\nroles_path={roles}\naction_plugins={actions}\nvars_plugins_enabled=\ninject_facts_as_vars=false\nstdout_callback=default\n[inventory]\nenable_plugins=host_list\n"
    )

    def execute():
        return subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "manager,", str(play), "--tags", "recreate"],
            env={**os.environ, "ANSIBLE_CONFIG": str(config)},
            capture_output=True,
            text=True,
        )

    failed = execute()
    output = failed.stdout + failed.stderr
    assert failed.returncode != 0 and "TCP connect: connection refused" in output, output
    assert "SECRET_SOURCE_MUST_NOT_ESCAPE" not in output
    assert json.loads(store.path.read_text())["managed_services"]["utility"]["pending"]
    assert "finish" not in (tmp_path / "events").read_text().splitlines()
    (tmp_path / "mode").write_text("missing-counter")
    (tmp_path / "count").write_text("0")
    missing = execute()
    assert missing.returncode != 0 and "missing -> missing" in missing.stdout, missing.stdout + missing.stderr
    assert "SECRET_SOURCE_MUST_NOT_ESCAPE" not in missing.stdout + missing.stderr
    assert json.loads(store.path.read_text())["managed_services"]["utility"]["pending"]
    assert "finish" not in (tmp_path / "events").read_text().splitlines()
    (tmp_path / "mode").write_text("ready")
    (tmp_path / "count").write_text("0")
    succeeded = execute()
    assert succeeded.returncode == 0, succeeded.stdout + succeeded.stderr
    assert (tmp_path / "count").read_text() == "2"
    assert not json.loads(store.path.read_text())["managed_services"]["utility"]["pending"]
    assert (tmp_path / "events").read_text().splitlines()[-1] == "finish"


def test_missing_task_is_not_confused_with_an_unavailable_daemon(monkeypatch):
    import subprocess

    argv = CONTAIN.BASE + ["inspect", "--type", "task", "--format", CONTAIN.TASK, "task-id"]
    monkeypatch.setattr(CONTAIN.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(argv, 1, "", "task task-id not found"))
    assert CONTAIN.command(argv) is None
    monkeypatch.setattr(
        CONTAIN.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(argv, 1, "", "Cannot connect: SECRET_SENTINEL")
    )
    with pytest.raises(RuntimeError, match="required evidence unavailable") as error:
        CONTAIN.command(argv)
    assert "SECRET_SENTINEL" not in str(error.value)


def test_missing_initial_task_location_never_becomes_empty_list_exit_proof():
    record, inventory, state, calls, run = swarm_evidence_fixture()

    def missing(argv):
        if argv[3:6] == ["inspect", "--type", "task"]:
            return None
        return run(argv)

    with pytest.raises(ValueError, match="task-to-node evidence unavailable"):
        CONTAIN.quiesce_swarm(record, inventory, missing)
    assert not state["stopped"] and not state["removed"]


def test_real_rocky_postgres_provider_protects_all_declared_database_clients():
    catalog, context = REAL.catalog(), REAL.context()
    context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    context["services_controller_host"] = "rocky"
    context["local_ip"] = context["hostvars"]["rocky"]["local_ip"]
    mgt_planner = load("ansible/action_plugins/mgt_firewall_plan.py", "lifecycle_real_rocky_provider")
    provider_plan = mgt_planner.build_plan(
        catalog,
        "rocky",
        lambda value, defaults: REAL.resolve(value, context),
        [],
        context["groups"],
        hostvars=context["hostvars"],
    )
    endpoint = next(entry for entry in provider_plan["endpoints"] if "haproxy/postgres" in entry["ids"])
    assert endpoint["port"] == 5432
    expected_callers = {"controller", "recovery"}
    client_keys = []
    for item in REAL.catalog_items(catalog):
        effective = REAL.CATALOG.service_catalog_merge_target(catalog[item["name"]], item.get("target"))
        if (effective.get("postgres") or {}).get("enable") is True:
            expected_callers.add(effective.get("name", item["name"]))
            client_keys.append(item)
    assert expected_callers <= set(endpoint["callers"])
    assert client_keys

    provider_endpoints = [endpoint | {"host": "rocky"} for endpoint in provider_plan["endpoints"]]
    values = REAL.effective_firewall_catalog(context, "rocky")
    provider = DECL.plan(
        "haproxy:mgt",
        values,
        "rocky",
        ["unraid", "plex"],
        context["hostvars"],
        provider_endpoints=provider_endpoints,
        groups=context["groups"],
    )
    explicit_endpoints = {endpoint["port"]: endpoint for endpoint in provider["endpoints"]}
    assert explicit_endpoints[5432]["callers"] == endpoint["callers"]
    assert explicit_endpoints[18405]["callers"] == ["prometheus"]
    assert provider["callers"]["controller"]["binding"]["kind"] == "local"
    assert provider["callers"]["recovery"]["binding"] is None
    with pytest.raises(ValueError, match="exact planned PostgreSQL provider"):
        DECL.plan("haproxy:mgt", values, "rocky", ["unraid", "plex"], context["hostvars"], groups=context["groups"])

    checked = []
    for item in client_keys:
        selected_key = item["name"] + (":" + item["target"] if item.get("target") else "")
        client_plan = DECL.plan(
            selected_key,
            values,
            "rocky",
            ["unraid", "plex"],
            context["hostvars"],
            provider_endpoints=provider_endpoints,
            groups=context["groups"],
        )
        assert client_plan["managed"] is True, selected_key
        assert any(
            provider["runtime"]["service"] == "haproxy"
            and any("haproxy/postgres" in e["ids"] and e["port"] == 5432 for e in provider["endpoints"])
            for provider in client_plan["providers"]
        ), selected_key
        checked.append(selected_key)
    assert {"bazarr", "qui", "seerr", "authelia:main", "vaultwarden"}.issubset(checked)


def test_real_rocky_adminer_access_only_client_contributes_exact_provider_access():
    catalog, context = REAL.catalog(), REAL.context()
    context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    context["services_controller_host"] = "rocky"
    context["local_ip"] = context["hostvars"]["rocky"]["local_ip"]
    mgt_planner = load("ansible/action_plugins/mgt_firewall_plan.py", "lifecycle_real_rocky_adminer")
    provider_plan = mgt_planner.build_plan(
        catalog,
        "rocky",
        lambda value, defaults: REAL.resolve(value, context),
        [],
        context["groups"],
        hostvars=context["hostvars"],
    )
    endpoint = next(entry for entry in provider_plan["endpoints"] if "haproxy/postgres" in entry["ids"])
    assert "adminer" in endpoint["callers"]
    provider_endpoints = [endpoint | {"host": "rocky"} for endpoint in provider_plan["endpoints"]]
    values = REAL.effective_firewall_catalog(context, "rocky")
    client_plan = DECL.plan(
        "adminer",
        values,
        "rocky",
        ["unraid", "plex"],
        context["hostvars"],
        provider_endpoints=provider_endpoints,
        groups=context["groups"],
    )

    assert client_plan["managed"] is True
    assert len(client_plan["providers"]) == 1
    assert client_plan["providers"][0]["runtime"]["service"] == "haproxy"
    assert [(e["ids"], e["port"], e["callers"]) for e in client_plan["providers"][0]["endpoints"]] == [
        (["haproxy/postgres"], 5432, ["adminer"])
    ]
    assert client_plan["runtime"]["binding"] == {
        "kind": "service",
        "runtime": "podman",
        "phase": "podman",
        "mode": "rootless",
        "account": "podman-adminer",
        "selector": "adminer",
    }
    assert client_plan["metadata"]["postgres"] == {"enable": False, "client": True}


def test_real_rocky_postgres_provider_keeps_non_client_services_out():
    catalog, context = REAL.catalog(), REAL.context()
    context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    context["services_controller_host"] = "rocky"
    context["local_ip"] = context["hostvars"]["rocky"]["local_ip"]
    mgt_planner = load("ansible/action_plugins/mgt_firewall_plan.py", "lifecycle_real_rocky_unrelated")
    provider_plan = mgt_planner.build_plan(
        catalog,
        "rocky",
        lambda value, defaults: REAL.resolve(value, context),
        [],
        context["groups"],
        hostvars=context["hostvars"],
    )
    endpoint = next(entry for entry in provider_plan["endpoints"] if "haproxy/postgres" in entry["ids"])
    assert "homepage" not in endpoint["callers"]
    provider_endpoints = [endpoint | {"host": "rocky"} for endpoint in provider_plan["endpoints"]]
    values = REAL.effective_firewall_catalog(context, "rocky")
    unrelated = DECL.plan(
        "homepage",
        values,
        "rocky",
        ["unraid", "plex"],
        context["hostvars"],
        provider_endpoints=provider_endpoints,
        groups=context["groups"],
    )
    assert unrelated["providers"] == []

    provider_cfg = REAL.resolve(REAL.CATALOG.service_catalog_merge_target(catalog["haproxy"], "mgt"), context)
    normalized = REAL.PODMAN.podman_service_normalize(provider_cfg, provider_cfg["name"])
    assert normalized["execution"]["host_id"] == 1001
    assert normalized["execution"]["host_user"] == "podman-haproxy"
    assert (
        normalized["image"]
        == "docker.io/library/haproxy:3.4-alpine@sha256:7af8255207ee9964ccb4eec8ce4b7a40b777769665e3ae83897fb01b24d8a43a"
    )
    quadlet = REAL.render_container(normalized)
    assert "ReadOnly=true" in quadlet and "DropCapability=ALL" in quadlet
    assert "NoNewPrivileges=true" in quadlet
    assert "PublishPort=192.0.2.13:5432:5432/tcp" in quadlet
    assert "PublishPort=192.0.2.13:18405:8405/tcp" in quadlet


def test_real_rocky_traefik_and_custom_guard_declarations_match_supported_policy():
    import yaml

    context = REAL.context()
    context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    context["services_controller_host"] = "rocky"
    context["local_ip"] = context["hostvars"]["rocky"]["local_ip"]
    catalog = REAL.effective_firewall_catalog(context, "rocky")

    plan = DECL.plan(
        "traefik",
        catalog,
        "rocky",
        ["unraid", "plex"],
        context["hostvars"],
        groups=context["groups"],
    )
    assert plan["managed"]
    endpoints = {endpoint["port"]: endpoint for endpoint in plan["endpoints"]}
    assert set(endpoints) == {8443, 18084}
    live_callers = {
        "controller",
        "alloy-native",
        "alertmanager",
        "alloy-mgt",
        "bazarr",
        "blackbox-exporter",
        "grafana",
        "lidarr",
        "loki",
        "nzbhydra2",
        "prometheus",
        "prowlarr",
        "qui",
        "radarr",
        "radarr-4k",
        "recyclarr",
        "scraparr",
        "seerr",
        "sonarr",
        "sonarr-4k",
        "sportarr",
        "unpackerr",
        "upbrr",
        "whisparr",
    }
    assert set(endpoints[8443]["callers"]) == live_callers
    assert endpoints[8443]["ingress"] == [
        {"interface": "eth0", "cidr": "192.0.2.0/24"},
        {"interface": "tailscale0", "cidr": "100.64.0.0/10"},
    ]
    assert endpoints[18084]["callers"] == ["prometheus"]
    assert plan["callers"]["controller"]["binding"]["uid"] == 1000
    assert plan["callers"]["controller"]["binding"]["account"] == "rocky"
    assert plan["callers"]["alloy-native"]["binding"]["uid"] == 993
    assert plan["callers"]["alloy-mgt"]["binding"]["mode"] == "rootful"
    assert plan["callers"]["blackbox-exporter"]["binding"]["mode"] == "rootful"
    for name in live_callers - {"controller", "alloy-native", "alloy-mgt", "blackbox-exporter"}:
        binding = plan["callers"][name]["binding"]
        assert binding["runtime"] == "podman" and binding["mode"] == "rootless", name
        assert binding["account"] == "podman-" + name, name

    raw_catalog = REAL.catalog()
    raw_context = REAL.context()
    raw_context["hostvars"]["rocky"]["service_firewall_local_identity"] = True
    raw_context["services_controller_host"] = "rocky"
    raw_context["inventory_hostname"] = "rocky"
    raw_context["local_ip"] = raw_context["hostvars"]["rocky"]["local_ip"]
    mgt_planner = load("ansible/action_plugins/mgt_firewall_plan.py", "gate4_provider_and_guard_plan")

    def template(value, defaults):
        return REAL.resolve(value, raw_context | defaults)

    bootstrap = []
    for role in ["netbox", "infisical"]:
        defaults = yaml.safe_load((ROOT / f"ansible/roles/{role}/defaults/main.yml").read_text())
        bootstrap.extend(mgt_planner.bootstrap_metadata(role, defaults, template, raw_context["groups"]))
    provider_plan = mgt_planner.build_plan(
        raw_catalog,
        "rocky",
        template,
        bootstrap,
        raw_context["groups"],
        hostvars=raw_context["hostvars"],
    )
    by_port = {endpoint["port"]: endpoint for endpoint in provider_plan["endpoints"]}
    assert by_port[8066]["callers"] == ["controller", "recovery", "traefik"]
    assert by_port[16381]["callers"] == ["infisical"]
    assert by_port[18000]["callers"] == ["controller", "recovery", "traefik"]
    assert by_port[15432]["callers"] == ["netbox", "recovery"]
    assert by_port[16380]["callers"] == ["netbox"]
    assert "infisical" in by_port[5432]["callers"]
    assert provider_plan["egress"] == [
        {
            "ids": ["haproxy:mgt/postgres_backends"],
            "owner": "haproxy:mgt",
            "service": "haproxy",
            "port": 5432,
            "protocol": "tcp",
            "addresses": ["192.0.2.95", "192.0.2.96", "192.0.2.97"],
            "callers": ["haproxy"],
        }
    ]

    provider_endpoints = [endpoint | {"host": "rocky"} for endpoint in provider_plan["endpoints"]]
    haproxy_plan = DECL.plan(
        "haproxy:mgt",
        catalog,
        "rocky",
        ["unraid", "plex"],
        context["hostvars"],
        provider_endpoints=provider_endpoints,
        groups=context["groups"],
    )
    assert haproxy_plan["egress"] == provider_plan["egress"]
    assert haproxy_plan["callers"]["haproxy"]["binding"]["runtime"] == "podman"
    assert haproxy_plan["callers"]["haproxy"]["binding"]["mode"] == "rootless"


def test_access_only_firewall_plan_skips_main_transaction_when_no_publications_are_owned(monkeypatch):
    from ansible.plugins.action import ActionBase

    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    action = object.__new__(ACTION.ActionModule)
    plan = {
        "managed": True,
        "access_only": True,
        "profile": {"manager": "mgt"},
        "service": "newapp",
        "runtime": identity("newapp"),
        "action": "deploy",
        "endpoints": [],
        "callers": {},
        "inventory": {"manager": "192.0.2.48"},
        "token": "access-only",
    }
    calls = []

    def execute(**kwargs):
        data = json.loads(kwargs["module_args"]["stdin"])
        calls.append((data["phase"], data["units"]))
        if data["phase"] == "ownership":
            return {"rc": 0, "stdout": json.dumps({"changed": False, "owned_publications": False})}
        raise AssertionError("main transaction must not run without installed ownership")

    action._execute_module = execute
    task_vars = {"hostvars": {"manager": {"ansible_python_interpreter": sys.executable}}}
    for phase in ("inspect", "stage", "activate", "finish", "remove", "abort", "cancel"):
        action._task = SimpleNamespace(args={"phase": phase, "plan": plan, "inventory_host": "manager"}, check_mode=False)
        result = action.run(task_vars=task_vars)
        assert result == {"changed": False}
    assert [phase for phase, _ in calls] == ["ownership"] * 7
    assert all(units == {} for _, units in calls)

    calls.clear()

    def access_execute(**kwargs):
        data = json.loads(kwargs["module_args"]["stdin"])
        calls.append(data["phase"])
        return {"rc": 0, "stdout": json.dumps({"changed": False})}

    action._execute_module = access_execute
    action._task = SimpleNamespace(args={"phase": "access_remove", "plan": plan, "inventory_host": "manager"}, check_mode=False)
    result = action.run(task_vars=task_vars)
    assert result["changed"] is False and calls == ["access_remove"]


def test_access_only_firewall_plan_runs_main_transaction_when_publications_are_owned(monkeypatch):
    from ansible.plugins.action import ActionBase

    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    action = object.__new__(ACTION.ActionModule)
    plan = {
        "managed": True,
        "access_only": True,
        "profile": {"manager": "mgt"},
        "service": "newapp",
        "runtime": identity("newapp"),
        "action": "deploy",
        "endpoints": [],
        "callers": {},
        "inventory": {"manager": "192.0.2.48"},
        "token": "access-only",
    }
    calls = []

    def execute(**kwargs):
        data = json.loads(kwargs["module_args"]["stdin"])
        calls.append((data["phase"], data["units"]))
        if data["phase"] == "ownership":
            return {"rc": 0, "stdout": json.dumps({"changed": False, "owned_publications": True})}
        assert data["phase"] == "finish"
        return {"rc": 0, "stdout": json.dumps({"changed": True, "families": [4, 6]})}

    action._execute_module = execute
    action._task = SimpleNamespace(args={"phase": "finish", "plan": plan, "inventory_host": "manager"}, check_mode=False)
    result = action.run(task_vars={"hostvars": {"manager": {"ansible_python_interpreter": sys.executable}}})
    assert result["changed"] is True
    assert [phase for phase, _ in calls] == ["ownership", "finish"]
    assert calls[0][1] == {} and calls[1][1]


def test_ownership_inspection_detects_installed_owned_staged_and_manual_publications(tmp_path, monkeypatch):
    class OwnershipStore:
        def __init__(self, policy_path, policy):
            self.policy_path = policy_path
            self.policy = policy

        @contextmanager
        def lock(self):
            yield

        def read(self):
            return deepcopy(self.policy)

    request = {
        "host": "manager",
        "address": "192.0.2.48",
        "service": "newapp",
        "runtime": identity("newapp"),
        "action": "deploy",
        "profile": "mgt",
        "root": "/etc/skynet-mgt-firewall",
    }
    data = {"request": request, "phase": "ownership", "token": "op", "helper": "", "units": {}}
    policy_path = tmp_path / "policy.json"
    base = {
        "schema": 1,
        "inventory_host": "manager",
        "inventory_address": "192.0.2.48",
        "endpoints": [],
        "callers": {},
        "managed_services": {},
    }

    def inspect(policy, exists=True):
        if exists:
            policy_path.write_text(json.dumps(policy))
        store = OwnershipStore(policy_path if exists else tmp_path / "missing.json", policy)
        monkeypatch.setattr(REMOTE, "Store", lambda *args: store)
        return REMOTE.run_lifecycle(ENGINE, None, data)

    assert inspect(base, exists=False)["owned_publications"] is False
    assert inspect({**base, "managed_services": {"newapp": {"ports": [18010]}}})["owned_publications"] is True
    assert inspect({**base, "managed_services": {"newapp": {"ports": [], "staged_ports": [18010]}}})["owned_publications"] is True
    assert inspect({**base, "endpoints": [{"port": 18010, "service": "newapp"}]})["owned_publications"] is True
    assert inspect({**base, "egress": [{"owner": "newapp", "ids": ["newapp/egress"]}]})["owned_publications"] is True
    assert (
        inspect({**base, "managed_services": {"unrelated": {"ports": [18010]}}, "endpoints": [{"port": 18010, "service": "unrelated"}]})[
            "owned_publications"
        ]
        is False
    )


def test_access_only_transition_withdraws_existing_publications_and_recovers_after_failure(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    initial = request("utility", 18010)
    unrelated = request("other", 18020)
    for desired in (initial, unrelated):
        ENGINE.transact(store, desired, "stage", desired["service"], lambda _: None)
        ENGINE.transact(store, desired, "finish", desired["service"], lambda _: None)
    unrelated_endpoint = deepcopy(next(entry for entry in store.current["endpoints"] if entry["port"] == 18020))
    transition = {**initial, "endpoints": [], "callers": {}, "providers": [], "action": "deploy"}
    ENGINE.transact(store, transition, "stage", "transition", lambda _: None)
    assert any(entry["port"] == 18010 for entry in store.current["endpoints"])
    assert store.current["managed_services"]["utility"]["ports"] == [18010]

    def listener_remains(phase):
        if isinstance(phase, tuple) and phase[0] == "obsolete_absent":
            raise RuntimeError("obsolete publication still has a listener; protection retained")

    with pytest.raises(RuntimeError, match="still has a listener"):
        ENGINE.transact(store, transition, "finish", "transition", listener_remains)
    assert any(entry["port"] == 18010 for entry in store.current["endpoints"])
    assert store.current["managed_services"]["utility"]["pending"] is True
    assert unrelated_endpoint in store.current["endpoints"]

    observed = []
    ENGINE.transact(store, transition, "finish", "transition", observed.append)
    assert ("obsolete_absent", [18010]) in observed
    assert not any(entry["port"] == 18010 for entry in store.current["endpoints"])
    assert unrelated_endpoint in store.current["endpoints"]
    assert store.current["callers"]["proxy"] == [unrelated["callers"]["proxy"]["binding"]]
    assert "utility" not in store.current["managed_services"] or not store.current["managed_services"]["utility"].get("pending")


def _synthetic_postgres_firewall_catalog(client_flag):
    provider = {
        "name": "database",
        "runtime": "podman",
        "image": "registry.invalid/nonproduction:1",
        "deploy": {"hosts": "manager", "execution": {"mode": "rootless", "host_user": "podman-database"}},
        "ports": {"postgres": {"exposure": "private", "callers": "postgres_clients", "published": 5432, "target": 5432}},
    }
    client = {
        "name": "newapp",
        "runtime": "podman",
        "image": "registry.invalid/nonproduction:1",
        "deploy": {"hosts": "manager", "execution": {"mode": "rootless", "host_user": "podman-newapp"}},
        "postgres": {"enable": False, "client": client_flag},
    }
    return {"database": provider, "newapp": client}


def _firewall_action_plan(monkeypatch, catalog, selected, action_name="deploy"):
    import yaml
    from ansible.plugins.action import ActionBase

    planner = load("ansible/action_plugins/service_firewall_plan.py", "synthetic_firewall_plan")
    monkeypatch.setattr(ActionBase, "run", lambda *args: {})
    context = REAL.context()
    context["services_controller_host"] = "manager"
    context["services_storage_host"] = "manager"
    context["services_legacy_worker_host"] = "unraid"
    context["services_plex_host"] = "plex"
    context["local_ip"] = "192.0.2.48"
    context["hostvars"] = {**context["hostvars"], "manager": {"local_ip": "192.0.2.48"}}
    context["groups"] = {**context["groups"], "all": sorted(set(context["groups"].get("all", [])) | {"manager"})}
    concrete = REAL.resolve(catalog[selected], context)
    entry = {"name": selected, "runtime": concrete["runtime"], "config": concrete}
    action = object.__new__(planner.ActionModule)
    action._task = SimpleNamespace(args={"entry": entry, "action": action_name})

    class Templar:
        def __init__(self, scope):
            self.scope = scope

        def template(self, value, **kwargs):
            for _ in range(8):
                resolved = REAL.resolve(value, self.scope)
                if resolved == value:
                    return resolved
                value = resolved
            return value

        def copy_with_new_env(self, available_variables):
            return Templar(available_variables)

    action._templar = Templar({**context, "svcfiles": catalog})
    action._loader = SimpleNamespace(load_from_file=lambda path, **kwargs: yaml.safe_load(Path(path).read_text()))
    result = action.run(task_vars={**context, "svcfiles": catalog, "inventory_hostname": "manager"})
    return result["ansible_facts"]["service_firewall_lifecycle_plan"]


def _plan_access_request(plan, action_name="deploy"):
    return {
        "profile": "mgt",
        "host": "manager",
        "address": "192.0.2.48",
        "service": plan["service"],
        "runtime": plan["runtime"],
        "action": action_name,
        "endpoints": [],
        "callers": {},
        "providers": [
            {**provider, "endpoints": [{k: v for k, v in endpoint.items() if k != "host"} for endpoint in provider["endpoints"]]}
            for provider in plan.get("providers", [])
        ],
    }


@pytest.mark.parametrize("client_flag,enabled", [(True, True), ("true", True), (1, True), (False, False), ("false", False), (0, False)])
def test_postgres_client_boolean_normalization_and_disabled_no_publication_cleanup_plan(tmp_path, monkeypatch, client_flag, enabled):
    catalog = _synthetic_postgres_firewall_catalog(client_flag)
    plan = _firewall_action_plan(monkeypatch, catalog, "newapp")
    assert plan["service"] == "newapp"
    if enabled:
        assert plan["managed"] is True and not plan.get("access_only")
        assert len(plan["providers"]) == 1
        endpoint = plan["providers"][0]["endpoints"][0]
        assert endpoint["port"] == 5432 and endpoint["callers"] == ["newapp"]
    else:
        # A disabled client without publications must still be planned so the
        # previously contributed provider grant can be withdrawn.
        assert plan["managed"] is True and plan.get("access_only") is True
        assert plan["providers"] == [] and plan["endpoints"] == []
        assert plan["access_hosts"] == ["manager"]


def test_disabled_postgres_client_redeployment_and_removal_withdraw_only_owned_permissions(tmp_path, monkeypatch):
    catalog = _synthetic_postgres_firewall_catalog(True)
    enabled_plan = _firewall_action_plan(monkeypatch, catalog, "newapp")
    disabled_plan = _firewall_action_plan(monkeypatch, _synthetic_postgres_firewall_catalog(False), "newapp")
    store = Store(tmp_path / "policy.json", monkeypatch)
    provider_request(store, "newapp")
    unrelated = request("unrelated", 18040)
    ENGINE.transact(store, unrelated, "stage", "unrelated", lambda _: None)
    ENGINE.transact(store, unrelated, "finish", "unrelated", lambda _: None)
    enabled_request = _plan_access_request(enabled_plan)
    ENGINE.access_transact(store, enabled_request, "access_stage", "deploy", lambda _: None)
    ENGINE.access_transact(store, enabled_request, "access_finish", "deploy", lambda _: None)
    provider_endpoint = next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)
    assert "newapp" in provider_endpoint["callers"] and "oldapp" in provider_endpoint["callers"]

    disabled_request = _plan_access_request(disabled_plan)
    assert disabled_request["providers"] == []
    ENGINE.access_transact(store, disabled_request, "access_stage", "disable", lambda _: None)
    ENGINE.access_transact(store, disabled_request, "access_finish", "disable", lambda _: None)
    assert next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)["callers"] == ["oldapp"]
    assert "newapp" not in store.current["callers"]
    assert any(entry["port"] == 18040 for entry in store.current["endpoints"])

    # Recreate the contribution and remove the disabled client without
    # changing the declaration; only its owned grant is withdrawn.
    ENGINE.access_transact(store, enabled_request, "access_stage", "again", lambda _: None)
    ENGINE.access_transact(store, enabled_request, "access_finish", "again", lambda _: None)
    assert "newapp" in next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)["callers"]
    removal_request = _plan_access_request(disabled_plan, "remove")
    ENGINE.access_transact(store, removal_request, "access_remove", "remove", lambda _: None)
    assert next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)["callers"] == ["oldapp"]
    assert "newapp" not in store.current.get("managed_services", {})
    assert any(entry["port"] == 18040 for entry in store.current["endpoints"])


def test_removed_postgres_declaration_without_publications_still_withdraws_owned_grant(tmp_path, monkeypatch):
    enabled_catalog = _synthetic_postgres_firewall_catalog(True)
    removed_catalog = _synthetic_postgres_firewall_catalog(True)
    del removed_catalog["newapp"]["postgres"]
    enabled_plan = _firewall_action_plan(monkeypatch, enabled_catalog, "newapp")
    removed_plan = _firewall_action_plan(monkeypatch, removed_catalog, "newapp")
    removal_plan = _firewall_action_plan(monkeypatch, removed_catalog, "newapp", action_name="remove")
    for plan in (removed_plan, removal_plan):
        assert plan["managed"] is True and plan.get("access_only") is True
        assert plan["providers"] == [] and plan["endpoints"] == []
        assert plan["access_hosts"] == ["manager"]

    store = Store(tmp_path / "policy.json", monkeypatch)
    provider_request(store, "newapp")
    enabled_request = _plan_access_request(enabled_plan)
    ENGINE.access_transact(store, enabled_request, "access_stage", "deploy", lambda _: None)
    ENGINE.access_transact(store, enabled_request, "access_finish", "deploy", lambda _: None)
    assert "newapp" in next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)["callers"]

    withdrawn_request = _plan_access_request(removed_plan)
    ENGINE.access_transact(store, withdrawn_request, "access_stage", "declaration-removed", lambda _: None)
    ENGINE.access_transact(store, withdrawn_request, "access_finish", "declaration-removed", lambda _: None)
    assert next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)["callers"] == ["oldapp"]
    assert "newapp" not in store.current["callers"]

    ENGINE.access_transact(store, enabled_request, "access_stage", "again", lambda _: None)
    ENGINE.access_transact(store, enabled_request, "access_finish", "again", lambda _: None)
    removal_request = _plan_access_request(removal_plan, "remove")
    ENGINE.access_transact(store, removal_request, "access_remove", "remove", lambda _: None)
    assert next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)["callers"] == ["oldapp"]
    assert "newapp" not in store.current.get("managed_services", {})


def test_disabled_postgres_client_preserves_shared_provider_owned_grant(tmp_path, monkeypatch):
    catalog = _synthetic_postgres_firewall_catalog(True)
    enabled_plan = _firewall_action_plan(monkeypatch, catalog, "newapp")
    disabled_plan = _firewall_action_plan(monkeypatch, _synthetic_postgres_firewall_catalog(False), "newapp")
    store = Store(tmp_path / "policy.json", monkeypatch)
    provider = request("database", 5432)
    provider["endpoints"][0].update(ids=["database/postgres"], destination=5432, callers=["oldapp", "newapp"])
    provider["callers"] = {"oldapp": identity("oldapp"), "newapp": identity("newapp")}
    ENGINE.transact(store, provider, "stage", "provider", lambda _: None)
    ENGINE.transact(store, provider, "finish", "provider", lambda _: None)
    enabled_request = _plan_access_request(enabled_plan)
    ENGINE.access_transact(store, enabled_request, "access_stage", "deploy", lambda _: None)
    ENGINE.access_transact(store, enabled_request, "access_finish", "deploy", lambda _: None)
    disabled_request = _plan_access_request(disabled_plan)
    ENGINE.access_transact(store, disabled_request, "access_stage", "disable", lambda _: None)
    ENGINE.access_transact(store, disabled_request, "access_finish", "disable", lambda _: None)
    endpoint = next(entry for entry in store.current["endpoints"] if entry["port"] == 5432)
    assert endpoint["callers"] == ["newapp", "oldapp"]
    assert "newapp" in store.current["callers"]


def test_postgres_access_only_client_requires_matching_controller_local_provider():
    def service(name, **extra):
        return {
            "name": name,
            "runtime": "podman",
            "image": "registry.invalid/nonproduction:1",
            "deploy": {"hosts": ["manager"], "execution": {"mode": "rootless", "host_user": "podman-" + name}},
            **extra,
        }

    hosts = {"manager": {"local_ip": "192.0.2.48"}}
    groups = {"all": ["manager"]}

    def plan_client(client_postgres, provider_enabled=True):
        catalog = {
            "database": service(
                "database",
                enabled=provider_enabled,
                ports={
                    "postgres": {
                        "exposure": "private",
                        "callers": "postgres_clients",
                        "published": 5432,
                        "target": 5432,
                    }
                },
            ),
            "newapp": service("newapp", postgres=client_postgres),
        }
        provider_plan = MGT_PLAN.build_plan(catalog, "manager", lambda value, _: value, [], groups, hostvars=hosts)
        provider_endpoints = [endpoint | {"host": "manager"} for endpoint in provider_plan["endpoints"]]
        return provider_plan, DECL.plan(
            "newapp",
            catalog,
            "manager",
            [],
            hosts,
            provider_endpoints=provider_endpoints,
            groups=groups,
        )

    for postgres in (
        {"enable": False, "client": True},
        {"enable": False, "client": "true"},
        {"enable": True},
        {"enable": False, "client": True, "host": "192.0.2.48"},
        {"enable": False, "client": True, "host_inventory": "manager"},
    ):
        provider_plan, client_plan = plan_client(postgres)
        provider_endpoint = next(entry for entry in provider_plan["endpoints"] if "database/postgres" in entry["ids"])
        assert "newapp" in provider_endpoint["callers"]
        assert client_plan["managed"] is True and not client_plan.get("access_only")
        assert len(client_plan["providers"]) == 1
        assert client_plan["providers"][0]["endpoints"][0]["port"] == 5432
        assert client_plan["providers"][0]["endpoints"][0]["callers"] == ["newapp"]

    for postgres in (
        {"enable": False, "client": True, "port": 5433},
        {"enable": False, "client": True, "host_inventory": "rocky"},
        {"enable": False, "client": True, "host": "192.0.2.99"},
    ):
        catalog = {
            "database": service(
                "database",
                ports={
                    "postgres": {
                        "exposure": "private",
                        "callers": "postgres_clients",
                        "published": 5432,
                        "target": 5432,
                    }
                },
            ),
            "newapp": service("newapp", postgres=postgres),
        }
        provider_plan = MGT_PLAN.build_plan(catalog, "manager", lambda value, _: value, [], groups, hostvars=hosts)
        provider_endpoint = next(entry for entry in provider_plan["endpoints"] if "database/postgres" in entry["ids"])
        assert "newapp" not in provider_endpoint["callers"]
        if postgres.get("port") == 5433:
            with pytest.raises(ValueError, match="no declared protected PostgreSQL provider matches"):
                plan_client(postgres)
        else:
            # External destinations retain their database-preparation contract,
            # but the controller-local service still reconciles any previously
            # owned provider grant.
            _, client_plan = plan_client(postgres)
            assert client_plan["providers"] == [] and client_plan.get("access_only") is True

    with pytest.raises(ValueError, match="no declared protected PostgreSQL provider matches"):
        plan_client({"enable": False, "client": True}, provider_enabled=False)


def test_firewall_planners_reject_malformed_postgres_boolean_values(tmp_path, monkeypatch):
    from ansible.errors import AnsibleActionFail

    for invalid in (None, 2, -1, "", "sometimes", [], {}):
        catalog = _synthetic_postgres_firewall_catalog(invalid)
        with pytest.raises((ValueError, AnsibleActionFail), match="PostgreSQL client"):
            MGT_PLAN.build_plan(
                catalog, "manager", lambda value, _: value, [], {"all": ["manager"]}, hostvars={"manager": {"local_ip": "192.0.2.48"}}
            )
        with pytest.raises((ValueError, AnsibleActionFail), match="PostgreSQL client"):
            _firewall_action_plan(monkeypatch, catalog, "newapp")


def test_local_firewall_caller_declarations_require_verified_exact_slice_identities():
    service = {
        "provider": {
            "name": "provider",
            "runtime": "podman",
            "image": "registry.invalid/nonproduction:1",
            "deploy": {"hosts": "rocky", "execution": {"mode": "rootless", "host_user": "podman-provider"}},
            "ports": {
                "api": {
                    "exposure": "private",
                    "callers": ["controller", "client"],
                    "published": 18443,
                    "target": 8443,
                }
            },
        },
        "client": {
            "name": "client",
            "runtime": "podman",
            "image": "registry.invalid/nonproduction:1",
            "deploy": {"hosts": "rocky", "execution": {"mode": "rootless", "host_user": "podman-client"}},
        },
    }
    hosts = {
        "rocky": {
            "local_ip": "192.0.2.46",
            "service_firewall_local_identity": True,
            "service_firewall_local_callers": {
                "controller": {
                    "kind": "local",
                    "phase": "native",
                    "account": "rocky",
                    "uid": 1000,
                    "cgroup": "user.slice/user-1000.slice",
                    "verified": True,
                    "restart_verified": True,
                }
            },
        }
    }
    plan = DECL.plan("provider", service, "rocky", [], hosts, groups={})
    assert plan["callers"]["controller"]["binding"]["uid"] == 1000
    assert plan["callers"]["client"]["binding"]["account"] == "podman-client"
    for change in [
        {"verified": False},
        {"restart_verified": False},
        {"cgroup": None},
        {"uid": True},
    ]:
        invalid = deepcopy(hosts)
        invalid["rocky"]["service_firewall_local_callers"]["controller"].update(change)
        with pytest.raises(ValueError):
            DECL.plan("provider", service, "rocky", [], invalid, groups={})


def test_provider_egress_lifecycle_union_preserves_other_services_and_removes_only_owner(tmp_path, monkeypatch):
    store = Store(tmp_path / "policy.json", monkeypatch)
    provider = request("database", 5432)
    provider["endpoints"][0].update(ids=["database/postgres"], destination=5432, callers=["oldapp"])
    provider["callers"] = {"oldapp": identity("oldapp"), "database": provider["runtime"]}
    provider["egress"] = [
        {
            "ids": ["database/postgres_backends"],
            "owner": "database",
            "service": "database",
            "port": 5432,
            "protocol": "tcp",
            "addresses": ["192.0.2.95", "192.0.2.96", "192.0.2.97"],
            "callers": ["database"],
        }
    ]
    ENGINE.transact(store, provider, "stage", "provider", lambda _: None)
    ENGINE.transact(store, provider, "finish", "provider", lambda _: None)
    assert store.current["egress"] == provider["egress"]
    other = request("utility", 18010)
    ENGINE.transact(store, other, "stage", "other", lambda _: None)
    ENGINE.transact(store, other, "finish", "other", lambda _: None)
    assert store.current["egress"] == provider["egress"]
    updated = deepcopy(provider)
    updated["egress"][0]["addresses"] = ["192.0.2.96"]
    ENGINE.transact(store, updated, "stage", "update", lambda _: None)
    ENGINE.transact(store, updated, "finish", "update", lambda _: None)
    assert store.current["egress"] == updated["egress"]
    removal = updated | {"action": "remove"}
    ENGINE.transact(store, removal, "prepare_remove", "remove", lambda _: None)
    assert store.current["egress"] == updated["egress"]
    ENGINE.transact(store, removal, "remove", "remove", lambda _: None)
    assert "egress" not in store.current
