from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "ansible/roles/service_common/templates"


def render_haproxy_job(runtime, **overrides):
    env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined)
    context = {
        "service_common_service": {"runtime": runtime},
        "prometheus_worker_metrics_address": "192.0.2.20:22623",
        "services_controller_host": "manager",
        "hostvars": {"manager": {"local_ip": "192.0.2.48"}},
        **overrides,
    }
    rendered = env.get_template("configs/prometheus/haproxy-scrape.yml.j2").render(**context)
    return yaml.safe_load(rendered)[0]


@pytest.mark.parametrize("runtime", ["docker", "podman"])
def test_shared_haproxy_job_retires_worker_relay_for_managed_configuration(runtime):
    job = render_haproxy_job(runtime)
    targets = [target for record in job["static_configs"] for target in record["targets"]]
    assert targets == ["192.0.2.48:18405"]
    assert job["job_name"] == "haproxy" and job["metrics_path"] == "/metrics"
    instances = [record.get("labels", {}).get("instance", record["targets"][0]) for record in job["static_configs"]]
    assert instances == ["192.0.2.48:18405"]


@pytest.mark.parametrize(
    ("runtime", "expected_worker"),
    [
        ("docker", {"targets": ["haproxy:8405"]}),
        ("podman", {"targets": ["192.0.2.20:22623"], "labels": {"instance": "haproxy:8405"}}),
    ],
)
def test_rollback_render_restores_worker_haproxy_target_for_both_runtimes(runtime, expected_worker):
    job = render_haproxy_job(runtime, prometheus_haproxy_worker_scrape_enabled=True)
    assert job["static_configs"] == [{"targets": ["192.0.2.48:18405"]}, expected_worker]


@pytest.mark.parametrize("missing_address", ["", "   "])
def test_rollback_render_omits_empty_podman_worker_target_without_legacy_worker(missing_address):
    job = render_haproxy_job(
        "podman",
        prometheus_haproxy_worker_scrape_enabled=True,
        prometheus_worker_metrics_address=missing_address,
    )
    assert job["static_configs"] == [{"targets": ["192.0.2.48:18405"]}]


def test_rollback_render_preserves_docker_worker_target_without_legacy_worker():
    job = render_haproxy_job(
        "docker",
        prometheus_haproxy_worker_scrape_enabled=True,
        prometheus_worker_metrics_address="",
    )
    assert job["static_configs"] == [{"targets": ["192.0.2.48:18405"]}, {"targets": ["haproxy:8405"]}]
