import importlib.util
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE_DIR = REPO_ROOT / "ansible/roles/service_common"
FILTER_PATH = ROLE_DIR / "filter_plugins/service_common.py"
spec = importlib.util.spec_from_file_location("service_common", FILTER_PATH)
service_common = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service_common)


def render(
    service,
    name="example",
    target_hosts=None,
    hostvars=None,
    internal_zone="private.example.internal",
):
    context = service_common.service_common_traefik_context(
        service,
        name,
        target_hosts or ["manager"],
        internal_zone,
        hostvars or {"manager": {"local_ip": "192.0.2.10"}},
    )
    env = Environment(loader=FileSystemLoader(ROLE_DIR / "templates"), trim_blocks=True, lstrip_blocks=True)
    text = env.get_template("traefik/dynamic.yml.j2").render(service_common_traefik=context)
    return text, yaml.safe_load(text)


def test_default_route_renders_private_middleware_and_tls_behaviour():
    service = {
        "traefik": {
            "enable": True,
            "port": 8080,
            "sso": "authelia",
            "themepark": {"app": "sonarr", "theme": "hotline"},
        }
    }

    text, document = render(service, name="sonarr")

    router = document["http"]["routers"]["sonarr"]
    assert router["entryPoints"] == ["https_private"]
    assert router["rule"] == "Host(`sonarr.private.example.internal`)"
    assert document["http"]["middlewares"]["sonarr-private-ui-chain"]["chain"]["middlewares"][0] == "authelia@file"
    assert router["tls"] == {"options": "securetls@file", "certResolver": "dns-cloudflare"}
    assert document["http"]["services"]["sonarr-svc"]["loadBalancer"]["servers"] == [{"url": "http://sonarr:8080"}]
    assert "authelia@file" in text
    assert "secure-headers@file" in text
    assert "robots-noindex@file" in text
    assert "hsts@file" in text
    assert "gzip@file" in text
    assert "themepark-sonarr@file" in text


def test_private_route_uses_private_entrypoint():
    _, document = render({"traefik": {"enable": True, "exposure": "private", "port": 3000}}, name="grafana")

    router = document["http"]["routers"]["grafana"]
    assert router["entryPoints"] == ["https_private"]
    assert router["rule"] == "Host(`grafana.private.example.internal`)"
    assert router["middlewares"] == ["grafana-private-ui-chain"]


def test_explicit_backend_host_does_not_evaluate_missing_inventory_host():
    service = {
        "traefik": {
            "enable": True,
            "exposure": "private",
            "port": 5678,
            "backend_mode": "host",
            "backend_host": "192.0.2.55",
            "backend_host_inventory": "missing-host",
        }
    }

    _, document = render(service, name="app", hostvars={})

    assert document["http"]["services"]["app-svc"]["loadBalancer"]["servers"][0]["url"] == "http://192.0.2.55:5678"


def test_inventory_host_backend_resolves_app_vm_address_and_port():
    service = {
        "traefik": {
            "enable": True,
            "exposure": "private",
            "port": 5678,
            "backend_mode": "host",
            "backend_host_inventory": "app",
        }
    }

    _, document = render(service, name="app", target_hosts=["app"], hostvars={"app": {"local_ip": "192.0.2.98"}})

    assert document["http"]["services"]["app-svc"]["loadBalancer"]["servers"][0]["url"] == "http://192.0.2.98:5678"


def test_backend_url_scheme_and_middleware_overrides_are_preserved():
    service = {
        "traefik": {
            "enable": True,
            "exposure": "private",
            "port": 443,
            "backend_scheme": "https",
            "backend_url": "https://upstream.example.test:9443/base",
            "middleware_chain": "custom-chain@file",
            "headers_middleware": "custom-headers@file",
        }
    }

    text, document = render(service)

    router = document["http"]["routers"]["example"]
    assert router["middlewares"] == ["custom-chain@file"]
    assert "custom-headers@file" in text
    assert document["http"]["services"]["example-svc"]["loadBalancer"]["servers"][0]["url"] == ("https://upstream.example.test:9443/base")


def test_explicit_zone_override_wins_over_internal_zone():
    _, document = render(
        {"traefik": {"enable": True, "exposure": "private", "zone": "override.example", "port": 8080}},
        name="app",
        internal_zone="",
    )

    assert document["http"]["routers"]["app"]["rule"] == "Host(`app.override.example`)"


@pytest.mark.parametrize("zone", [".", "  .  ", ".."])
def test_dot_only_zone_override_is_rejected(zone):
    with pytest.raises(service_common.AnsibleFilterError, match="dot-only"):
        render(
            {"traefik": {"enable": True, "exposure": "private", "zone": zone, "port": 8080}},
            name="app",
            internal_zone="internal.example",
        )


def test_explicit_zone_trailing_dot_uses_the_same_host_as_availability_discovery():
    _, document = render(
        {"traefik": {"enable": True, "exposure": "private", "zone": "override.example.", "port": 8080}},
        name="app",
    )
    assert document["http"]["routers"]["app"]["rule"] == "Host(`app.override.example`)"


def test_private_route_requires_internal_zone_without_override():
    with pytest.raises(service_common.AnsibleFilterError, match="service_common_traefik_internal_zone"):
        render(
            {"traefik": {"enable": True, "port": 8080}},
            internal_zone="",
        )


@pytest.mark.parametrize(
    ("traefik", "message"),
    [
        ({"enable": True, "exposure": "public", "port": 8080}, "traefik.exposure must be private"),
        ({"enable": True, "entrypoint": "https", "port": 8080}, "traefik.entrypoint must be https_private"),
        ({"enable": True, "internal_api": True, "port": 8080}, "traefik.internal_api"),
        ({"enable": True, "internal_api_rules": [], "port": 8080}, "traefik.internal_api"),
    ],
)
def test_removed_public_and_legacy_entrypoint_contracts_are_rejected(traefik, message):
    with pytest.raises(service_common.AnsibleFilterError, match=message):
        render({"traefik": traefik})


def test_equivalent_docker_and_podman_inputs_render_identically():
    traefik = {
        "enable": True,
        "exposure": "private",
        "port": 5678,
        "backend_mode": "host",
        "backend_host_inventory": "app",
    }
    docker_input = {"image": "example/app:1", "environment": {}, "traefik": traefik}
    podman_input = {"container": {"image": "example/app:1"}, "env": {}, "traefik": traefik}
    kwargs = {"name": "app", "target_hosts": ["app"], "hostvars": {"app": {"local_ip": "192.0.2.98"}}}

    assert render(docker_input, **kwargs)[0] == render(podman_input, **kwargs)[0]
