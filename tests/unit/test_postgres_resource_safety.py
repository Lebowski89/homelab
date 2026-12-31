import re
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_RULES_PATH = REPO_ROOT / "ansible/roles/service_common/templates/configs/prometheus/rules/node-exporter.yml.j2"
HAPROXY_TEMPLATE_PATH = REPO_ROOT / "ansible/roles/service_common/templates/configs/haproxy.cfg.j2"
POSTGRES_VM_ROOTS = REPO_ROOT / "terraform/proxmox/vms"


def test_node_memory_pressure_and_kernel_oom_alerts_are_host_wide_and_actionable():
    # Inventory expectations are scrape target labels. Rule files render independently.
    rendered = Environment(undefined=StrictUndefined).from_string(NODE_RULES_PATH.read_text()).render()
    rules = {rule["alert"]: rule for rule in yaml.safe_load(rendered)["groups"][0]["rules"]}

    warning = rules["HostMemoryHigh"]
    critical = rules["HostMemoryCritical"]
    oom = rules["HostKernelOomKill"]

    for rule in (warning, critical):
        assert 'node_memory_MemAvailable_bytes{job="node-exporter"}' in rule["expr"]
        assert 'node_memory_MemTotal_bytes{job="node-exporter"}' in rule["expr"]
        assert "MemFree" not in rule["expr"]

    assert warning["labels"]["severity"] == "warning"
    assert warning["for"] == "15m"
    assert "< 20" in warning["expr"]
    assert critical["labels"]["severity"] == "critical"
    assert critical["for"] == "5m"
    assert "< 10" in critical["expr"]
    assert oom["expr"] == 'increase(node_vmstat_oom_kill{job="node-exporter"}[5m]) > 0'
    assert oom["labels"]["severity"] == "critical"
    annotations = oom["annotations"]
    assert annotations["summary"].strip()
    assert annotations["description"].strip()
    assert "$labels.instance" in annotations["summary"]
    assert "$labels.instance" in annotations["description"]
    assert "oom" in annotations["description"].lower()
    assert int(annotations["priority"]) >= 9


def test_haproxy_postgres_backends_start_fully_down_until_primary_checks_pass():
    rendered = (
        Environment(undefined=StrictUndefined)
        .from_string(HAPROXY_TEMPLATE_PATH.read_text())
        .render(
            service_common_service={"settings": {}},
            postgres_patroni_restapi_port=8008,
            postgres_patroni_postgres_port=5432,
            groups={"tags_postgres": ["pg95", "pg96", "pg97"]},
            hostvars={
                "pg95": {"local_ip": "192.0.2.95"},
                "pg96": {"local_ip": "192.0.2.96"},
                "pg97": {"local_ip": "192.0.2.97"},
            },
        )
    )
    backend = rendered.split("backend pg_primary", maxsplit=1)[1]

    assert "GET /primary HTTP/1.1" in backend
    assert "tcp-check expect rstring ^HTTP/1\\.[01][[:space:]]+200" in backend
    assert "default-server inter 2s fall 3 rise 2 init-state fully-down on-marked-down shutdown-sessions" in backend
    assert backend.index("init-state fully-down") < backend.index("server pg95")


def test_postgres_proxmox_vm_definitions_use_four_gib_each():
    for root in ("pg01", "pg02", "pg03"):
        tfvars = (POSTGRES_VM_ROOTS / root / "private.auto.tfvars.sample").read_text()
        memory = re.search(r"^  memory\s*=\s*(\d+)\b", tfvars, flags=re.MULTILINE)
        assert memory is not None
        assert int(memory.group(1)) == 4096
