import importlib.util
import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from ansible.errors import AnsibleFilterError
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = REPO_ROOT / "ansible" / "roles" / "podman_services" / "templates"
FILTER_PATH = REPO_ROOT / "ansible" / "roles" / "podman_services" / "filter_plugins" / "podman_services.py"
COMMON_FILTER_PATH = REPO_ROOT / "ansible" / "roles" / "service_common" / "filter_plugins" / "service_common.py"
filter_spec = importlib.util.spec_from_file_location("podman_services", FILTER_PATH)
podman_services_filters = importlib.util.module_from_spec(filter_spec)
filter_spec.loader.exec_module(podman_services_filters)
common_filter_spec = importlib.util.spec_from_file_location("service_common", COMMON_FILTER_PATH)
service_common_filters = importlib.util.module_from_spec(common_filter_spec)
common_filter_spec.loader.exec_module(service_common_filters)


def render(name, service, quadlet_dir="/etc/containers/systemd", **variables):
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), trim_blocks=True, lstrip_blocks=True)
    env.filters["podman_env_file_key"] = podman_services_filters.podman_env_file_key
    env.filters["podman_env_file_value"] = podman_services_filters.podman_env_file_value
    return env.get_template(name).render(
        podman_service=service,
        podman_services_quadlet_dir=quadlet_dir,
        **variables,
    )


def render_structure(value, variables):
    if isinstance(value, dict):
        return {key: render_structure(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [render_structure(item, variables) for item in value]
    if isinstance(value, str) and ("{{" in value or "{%" in value):
        return NativeEnvironment(undefined=StrictUndefined).from_string(value).render(**variables)
    return value


def service():
    return {
        "name": "demo",
        "unit_name": "demo",
        "description": "demo",
        "execution": {"mode": "rootful"},
        "image": "registry.example.invalid/demo:1.2.3",
        "network": {"name": "demo", "driver": "bridge", "external": False},
        "volumes": [{"name": "demo-data", "target": "/home/node/.demo"}],
        "env": {
            "DB_TYPE": "postgresdb",
            "DEMO_ENCRYPTION_KEY_FILE": "/run/secrets/demo_encryption_key_secret",
            "NODES_EXCLUDE": '["demo-nodes-base.executeCommand","demo-nodes-base.readWriteFile"]',
        },
        "secrets": [
            {
                "name": "postgres_pass_secret",
                "uid": "1000",
                "gid": "1000",
                "mode": "0400",
                "value": "super-secret-value",
            },
            {"name": "demo_encryption_key_secret", "uid": "1000", "gid": "1000", "mode": "0400"},
        ],
        "container": {
            "uid": "1000",
            "gid": "1000",
            "ports": [{"host_ip": "192.0.2.98", "host": 5678, "container": 5678, "protocol": "tcp"}],
            "mounts": [{"source": "/opt/demo", "target": "/home/node/.demo"}],
            "tmpfs": [{"target": "/tmp", "options": ["size=1048576", "mode=1777"]}],
            "cap_add": ["NET_BIND_SERVICE"],
            "cap_drop": ["all"],
            "no_new_privileges": True,
            "healthcheck": {"command": "node -e ok"},
            "systemd": {"after": ["custom-online.target"]},
        },
    }


def canonical_service():
    return {
        "runtime": "podman",
        "description": "Canonical portable service",
        "image": "ghcr.io/example/portable:1.2.3",
        "user": "1001:1002",
        "environment": {"APP_ENV": "production"},
        "deploy": {"type": "container", "mode": "replicated", "replicas": 1, "hosts": "podman01"},
        "ports": {
            "web": {
                "published": 8443,
                "target": 8080,
                "protocol": "tcp",
                "host_ip": "192.0.2.10",
            }
        },
        "volumes": {
            "config": {
                "type": "bind",
                "source": "/opt/portable/config",
                "target": "/config",
                "read_only": True,
            },
            "data": {
                "type": "volume",
                "source": "portable-data",
                "target": "/data",
                "read_only": False,
            },
            "scratch": {
                "type": "tmpfs",
                "target": "/tmp",
                "tmpfs": {"size": 1048576, "mode": 1777},
            },
        },
        "paths": [{"path": "/opt/portable/config"}],
        "cap_add": ["NET_BIND_SERVICE"],
        "cap_drop": ["ALL"],
        "no_new_privileges": True,
        "read_only": True,
        "healthcheck": {
            "test": ["CMD-SHELL", "curl -fsS http://127.0.0.1:8080/health"],
            "interval": "20s",
            "timeout": "5s",
            "retries": 4,
            "start_period": "30s",
        },
        "named_networks": {"portable": {"driver": "bridge", "external": False}},
        "systemd": {
            "after": ["network-online.target"],
            "restart": "always",
            "restart_sec": "20s",
            "timeout_start_sec": "900s",
        },
    }


def test_container_quadlet_is_deterministic_and_secret_safe():
    source = service()
    first = render("container.container.j2", source)
    second = render("container.container.j2", source)
    assert first == second
    assert "# Generated by Ansible" in first
    assert f"Image={source['image']}" in first
    assert "LogDriver=journald" in first
    assert "Secret=demo_encryption_key_secret,target=/run/secrets/demo_encryption_key_secret,uid=1000,gid=1000,mode=0400" in first
    assert "super-secret-value" not in first
    assert "User=1000" in first
    assert "Group=1000" in first
    assert "User=1000:1000" not in first
    assert "NoNewPrivileges=true" in first
    assert "PodmanArgs=--security-opt=no-new-privileges" not in first
    assert "AddCapability=NET_BIND_SERVICE" in first
    assert "DropCapability=all" in first
    assert "Tmpfs=/tmp:size=1048576,mode=1777" in first
    assert "Volume=demo-data.volume:/home/node/.demo" in first
    assert "PublishPort=192.0.2.98:5678:5678/tcp" in first
    assert "After=custom-online.target" in first
    assert "TimeoutStartSec=" not in first
    assert "WantedBy=multi-user.target" in first


def test_canonical_normalization_reaches_container_quadlet():
    normalized = podman_services_filters.podman_service_normalize(canonical_service(), "portable")
    rendered = render("container.container.j2", normalized)

    assert f"Image={normalized['image']}" in rendered
    assert "LogDriver=journald" in rendered
    assert "User=1001" in rendered
    assert "Group=1002" in rendered
    assert "EnvironmentFile=/etc/containers/systemd/portable.env" in rendered
    assert "Network=portable.network" in rendered
    assert "PublishPort=192.0.2.10:8443:8080/tcp" in rendered
    assert "Volume=portable-data.volume:/data" in rendered
    assert "Volume=/opt/portable/config:/config:ro" in rendered
    assert "Tmpfs=/tmp:size=1048576,mode=1777" in rendered
    assert "AddCapability=NET_BIND_SERVICE" in rendered
    assert "DropCapability=ALL" in rendered
    assert "NoNewPrivileges=true" in rendered
    assert "ReadOnly=true" in rendered
    assert 'HealthCmd=["/bin/sh", "-c", "curl -fsS http://127.0.0.1:8080/health"]' in rendered
    assert "HealthInterval=20s" in rendered
    assert "HealthTimeout=5s" in rendered
    assert "HealthRetries=4" in rendered
    assert "HealthStartPeriod=30s" in rendered
    assert "After=network-online.target" in rendered
    assert "Restart=always" in rendered
    assert "RestartSec=20s" in rendered
    assert "TimeoutStartSec=900s" in rendered
    expected_lines = {
        f"Image={normalized['image']}",
        "User=1001",
        "Group=1002",
        "EnvironmentFile=/etc/containers/systemd/portable.env",
        "Network=portable.network",
        "PublishPort=192.0.2.10:8443:8080/tcp",
        "Volume=portable-data.volume:/data",
        "Volume=/opt/portable/config:/config:ro",
        "Tmpfs=/tmp:size=1048576,mode=1777",
        "AddCapability=NET_BIND_SERVICE",
        "DropCapability=ALL",
        "NoNewPrivileges=true",
        "ReadOnly=true",
        'HealthCmd=["/bin/sh", "-c", "curl -fsS http://127.0.0.1:8080/health"]',
        "HealthInterval=20s",
        "HealthTimeout=5s",
        "HealthRetries=4",
        "HealthStartPeriod=30s",
    }
    assert expected_lines <= set(rendered.splitlines())


def test_rootful_native_device_container_namespace_and_shm_size_reach_quadlet():
    cfg = {
        "runtime": "podman",
        "image": "ghcr.io/example/portable:1.2.3",
        "devices": ["/dev/net/tun:/dev/net/tun"],
        "network_mode": "container:gluetun",
        "pids_limit": 65536,
        "shm_size": "1gb",
        "deploy": {"type": "container", "hosts": "podman01", "execution": {"mode": "rootful"}},
    }

    normalized = podman_services_filters.podman_service_normalize(cfg, "portable")
    rendered = render("container.container.j2", normalized)

    assert "AddDevice=/dev/net/tun:/dev/net/tun" in rendered
    assert "LogDriver=journald" in rendered
    assert "Network=gluetun.container" in rendered
    assert "PidsLimit=65536" in rendered
    assert "ShmSize=1gb" in rendered
    assert "PodmanArgs=" not in rendered


def test_no_new_privileges_false_is_not_rendered():
    svc = service()
    svc["container"]["no_new_privileges"] = False

    rendered = render("container.container.j2", svc)

    assert "NoNewPrivileges=true" not in rendered


def test_network_quadlet_is_deterministic():
    rendered = render("network.network.j2", service())
    assert rendered == render("network.network.j2", service())
    assert "NetworkName=demo" in rendered
    assert "Driver=bridge" in rendered
    assert "NetworkDeleteOnStop" not in rendered


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('["node-a","node-b"]', '["node-a","node-b"]'),
        ("value with spaces", "value with spaces"),
        ("left=right=again", "left=right=again"),
        (True, "true"),
        (False, "false"),
        (42, "42"),
        ("", ""),
        ("single'quote", "single'quote"),
        ('double"quote', 'double"quote'),
        (None, ""),
    ],
)
def test_env_file_value_serializes_supported_scalars_without_shell_quotes(value, expected):
    assert podman_services_filters.podman_env_file_value(value) == expected


@pytest.mark.parametrize("value", ["line\nbreak", "carriage\rreturn", "nul\0byte"])
def test_env_file_value_rejects_line_injection(value):
    with pytest.raises(AnsibleFilterError, match="must not contain"):
        podman_services_filters.podman_env_file_value(value)


@pytest.mark.parametrize("value", [{"nested": "mapping"}, ["a", "list"], 1.5])
def test_env_file_value_rejects_complex_or_unsupported_values(value):
    with pytest.raises(AnsibleFilterError, match="serialize structured"):
        podman_services_filters.podman_env_file_value(value)


@pytest.mark.parametrize("key", ["1INVALID", "HAS-DASH", "HAS.DOT", "", 42])
def test_env_file_key_rejects_invalid_names(key):
    with pytest.raises(AnsibleFilterError, match="env-file key"):
        podman_services_filters.podman_env_file_key(key)


def test_env_file_renders_json_and_literal_content_without_shell_quotes():
    svc = service()
    quote_value = 'single\' and "double"'
    svc["env"].update(
        {
            "SPACE": "two words",
            "EQUALS": "left=right",
            "BOOL": False,
            "INTEGER": 7,
            "EMPTY": "",
            "QUOTES": quote_value,
            "NULL_VALUE": None,
        }
    )

    rendered = render("env.env.j2", svc)

    assert 'NODES_EXCLUDE=["demo-nodes-base.executeCommand","demo-nodes-base.readWriteFile"]' in rendered
    assert "SPACE=two words" in rendered
    assert "EQUALS=left=right" in rendered
    assert "BOOL=false" in rendered
    assert "INTEGER=7" in rendered
    assert "EMPTY=\n" in rendered
    assert f"QUOTES={quote_value}" in rendered
    assert "NULL_VALUE=\n" in rendered
    assert "DEMO_ENCRYPTION_KEY_FILE=/run/secrets/demo_encryption_key_secret" in rendered
    assert "super-secret-value" not in rendered


def test_volume_quadlet_is_deterministic():
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), trim_blocks=True, lstrip_blocks=True)
    template = env.get_template("volume.volume.j2")
    volume = {"name": "demo-data"}
    rendered = template.render(volume=volume)
    assert rendered == template.render(volume=volume)
    assert "VolumeName=demo-data" in rendered


def test_container_quadlet_default_port_binding():
    svc = service()
    del svc["container"]["ports"][0]["host_ip"]
    rendered = render("container.container.j2", svc)
    assert "PublishPort=5678:5678/tcp" in rendered
    assert "PublishPort=192.0.2.98:5678:5678/tcp" not in rendered


def test_external_network_is_referenced_directly():
    svc = service()
    svc["network"] = {"name": "shared", "external": True}

    rendered = render("container.container.j2", svc)

    assert "Network=shared\n" in rendered
    assert "LogDriver=journald" in rendered
    assert "Network=shared.network" not in rendered


def test_container_quadlet_has_no_manual_default_network_dependency():
    svc = service()
    del svc["container"]["systemd"]
    rendered = render("container.container.j2", svc)
    assert "After=network-online.target" not in rendered
    assert "Wants=network-online.target" not in rendered
    assert "Restart=on-failure" in rendered
    assert "RestartSec=15s" in rendered


def test_container_quadlet_renders_explicit_custom_after_dependencies():
    svc = service()
    svc["container"]["systemd"]["after"] = ["postgresql.service", "custom-online.target"]

    rendered = render("container.container.j2", svc)

    assert "After=postgresql.service" in rendered
    assert "After=custom-online.target" in rendered


@pytest.mark.parametrize("execution_mode", ["rootful", "rootless"])
def test_canonical_secret_normalization_reaches_quadlet_without_value(execution_mode):
    cfg = canonical_service()
    if execution_mode == "rootless":
        cfg["deploy"] = {"type": "container", "execution": {"mode": "rootless", "host_user": "podman-portable"}}
        cfg.pop("volumes")
        cfg.pop("paths")
        cfg.pop("cap_add")
    cfg["environment"]["ENV_VALUE"] = {"value_from": {"infisical": "env_value"}}
    cfg["environment"]["FILE_VALUE_URI"] = "file:/run/secrets/app_secret"
    cfg["infisical"] = {
        "secrets_map": [
            {
                "var": "app_secret_value",
                "path": "/Portable",
                "name": "VALUE",
                "secret": {
                    "name": "app_secret",
                    "target": "/run/secrets/app_secret",
                    "uid": "1001",
                    "gid": "1002",
                    "mode": "0400",
                    "update_policy": "preserve",
                },
            },
            {"var": "env_value", "path": "/Portable", "name": "ENV_VALUE"},
        ]
    }

    normalized = podman_services_filters.podman_service_normalize(cfg, "portable")
    common = service_common_filters.service_common_infisical_normalize(cfg["infisical"]["secrets_map"])
    normalized["secrets"] = podman_services_filters.podman_secret_declarations(common["secret_declarations"])
    normalized["env"] = service_common_filters.service_common_environment_resolve(
        service_common_filters.service_common_environment_normalize(cfg["environment"], common),
        {"app_secret_value": "NONPRODUCTION_FILE_SENTINEL", "env_value": "NONPRODUCTION_ENV_SENTINEL"},
        common,
    )
    rendered = render("container.container.j2", normalized)
    environment = render("env.env.j2", normalized)

    assert "Secret=app_secret,target=/run/secrets/app_secret,uid=1001,gid=1002,mode=0400" in rendered
    assert "app_secret_value" not in rendered
    assert "NONPRODUCTION_FILE_SENTINEL" not in rendered + environment
    assert "NONPRODUCTION_ENV_SENTINEL" not in rendered
    assert "ENV_VALUE=NONPRODUCTION_ENV_SENTINEL" in environment
    assert "FILE_VALUE_URI=file:/run/secrets/app_secret" in environment


def test_explicit_canonical_name_controls_container_and_environment_artifacts():
    cfg = canonical_service()
    cfg["name"] = "portable-custom"
    normalized = podman_services_filters.podman_service_normalize(cfg, "portable-target")
    rendered = render("container.container.j2", normalized)

    assert normalized["name"] == "portable-custom"
    assert normalized["unit_name"] == "portable-custom"
    assert "ContainerName=portable-custom" in rendered
    assert "EnvironmentFile=/etc/containers/systemd/portable-custom.env" in rendered
    assert "portable-target.env" not in rendered


def test_rootless_quadlet_uses_normalized_service_environment_without_task_environment_leakage():
    cfg = {
        "runtime": "podman",
        "image": "registry.example.invalid/adminer:1.2.3",
        "environment": {
            "HOME": "/application/home",
            "APP_MODE": "synthetic",
        },
        "named_networks": {"adminer": {"driver": "bridge", "external": False}},
        "ports": [{"published": 18080, "target": 8080, "protocol": "tcp"}],
        "no_new_privileges": True,
        "deploy": {
            "type": "container",
            "hosts": "podman01",
            "execution": {"mode": "rootless", "host_user": "podman-adminer"},
        },
    }
    svc = podman_services_filters.podman_service_normalize(cfg, "adminer")
    quadlet_dir = "/var/lib/podman-adminer/.config/containers/systemd"

    container = render("container.container.j2", svc, quadlet_dir)
    environment = render("env.env.j2", svc, quadlet_dir)

    assert f"EnvironmentFile={quadlet_dir}/adminer.env" in container
    assert "LogDriver=journald" in container
    assert "WantedBy=default.target" in container
    assert "WantedBy=multi-user.target" not in container
    assert "NoNewPrivileges=true" in container
    assert "HOME=/application/home" in environment
    assert "APP_MODE=synthetic" in environment
    assert "XDG_RUNTIME_DIR" not in environment
    assert "DBUS_SESSION_BUS_ADDRESS" not in environment


def test_blacktop_vpn_namespace_services_normalize_and_render_as_one_privileged_gateway():
    service_names = ("gluetun", "jdownloader2", "mullvad_browser")
    variables = {
        "hostvars": {
            "blacktop": {
                "container_host_appdata_root": "/opt/appdata",
                "container_host_data_root": "/opt/data",
                "container_host_puid": 1000,
                "container_host_pgid": 1000,
            }
        },
        "local_ip": "192.0.2.40",
        "services_lan_cidr": "192.0.2.0/24",
        "timezone": "Etc/UTC",
    }
    configs = {}
    normalized = {}
    quadlets = {}

    for service_name in service_names:
        service_path = REPO_ROOT / "ansible" / "group_vars" / "all" / "services" / f"{service_name.replace('_', '-')}.yml"
        source = yaml.safe_load(service_path.read_text())
        config = render_structure(source[service_name], variables)
        configs[service_name] = config
        normalized[service_name] = podman_services_filters.podman_service_normalize(config, service_name)
        quadlets[service_name] = render("container.container.j2", normalized[service_name])

        assert config["runtime"] == "podman"
        assert config["deploy"] == {
            "type": "container",
            "hosts": "blacktop",
            "execution": {"mode": "rootful"},
        }

    gluetun = normalized["gluetun"]
    assert gluetun["container"]["cap_add"] == ["NET_ADMIN"]
    assert gluetun["container"]["devices"] == ["/dev/net/tun:/dev/net/tun"]
    assert gluetun["container"]["ports"] == [
        {"host_ip": "192.0.2.40", "host": 5800, "container": 5800, "protocol": "tcp"},
        {"host_ip": "192.0.2.40", "host": 3009, "container": 3001, "protocol": "tcp"},
    ]
    assert "AddDevice=/dev/net/tun:/dev/net/tun" in quadlets["gluetun"]
    assert "AddCapability=NET_ADMIN" in quadlets["gluetun"]

    for child_name in ("jdownloader2", "mullvad_browser"):
        child = normalized[child_name]
        assert child["network"] is None
        assert child["container"]["network_mode"] == "gluetun.container"
        assert "ports" not in child["container"]
        assert "cap_add" not in child["container"]
        assert "Network=gluetun.container" in quadlets[child_name]

    assert "devices" not in normalized["jdownloader2"]["container"]

    mullvad = normalized["mullvad_browser"]
    mullvad_quadlet = quadlets["mullvad_browser"]
    mullvad_environment_file = render("env.env.j2", mullvad)
    assert mullvad["container"]["devices"] == [
        "/dev/dri/card1:/dev/dri/card1",
        "/dev/dri/renderD129:/dev/dri/renderD129",
    ]
    assert "AddDevice=/dev/dri/card1:/dev/dri/card1" in mullvad_quadlet
    assert "AddDevice=/dev/dri/renderD129:/dev/dri/renderD129" in mullvad_quadlet
    assert "/dev/dri/card0" not in mullvad_quadlet
    assert "/dev/dri/renderD128" not in mullvad_quadlet
    assert mullvad["container"]["shm_size"] == "1gb"
    assert "ShmSize=1gb" in mullvad_quadlet
    assert "EnvironmentFile=/etc/containers/systemd/mullvad-browser.env" in mullvad_quadlet

    mullvad_environment = configs["mullvad_browser"]["environment"]
    assert mullvad_environment["AUTO_GPU"] == "false"
    assert mullvad_environment["DRINODE"] == "/dev/dri/renderD129"
    assert mullvad_environment["DRI_NODE"] == "/dev/dri/renderD129"
    assert mullvad_environment["PIXELFLUX_WAYLAND"] == "true"
    assert "AUTO_GPU=false" in mullvad_environment_file
    assert "DRINODE=/dev/dri/renderD129" in mullvad_environment_file
    assert "DRI_NODE=/dev/dri/renderD129" in mullvad_environment_file
    assert "PIXELFLUX_WAYLAND=true" in mullvad_environment_file

    gluetun_environment = configs["gluetun"]["environment"]
    assert gluetun_environment["OPENVPN_USER"] == {"value_from": {"infisical": "gluetun_pia_user"}}
    assert gluetun_environment["OPENVPN_PASSWORD"] == {"value_from": {"infisical": "gluetun_pia_password"}}
    assert gluetun_environment["VPN_SERVICE_PROVIDER"] == "private internet access"
    assert gluetun_environment["VPN_TYPE"] == "openvpn"
    assert gluetun_environment["SERVER_REGIONS"] == "New Zealand"
    assert gluetun_environment["FIREWALL_OUTBOUND_SUBNETS"] == "192.0.2.0/24"
    assert not (
        {
            "WIREGUARD_ADDRESSES",
            "WIREGUARD_PRIVATE_KEY",
            "PORT_FORWARD_ONLY",
            "VPN_PORT_FORWARDING",
            "FIREWALL_INPUT_PORTS",
        }
        & set(gluetun_environment)
    )

    combined_source = "\n".join(
        (REPO_ROOT / "ansible" / "group_vars" / "all" / "services" / f"{name.replace('_', '-')}.yml").read_text() for name in service_names
    )
    assert "6881" not in combined_source
    assert "docker_host_" not in combined_source
    assert "docker_services_unraid_host" not in combined_source
    assert "seccomp:unconfined" not in combined_source
    assert "LOCAL_NET" not in combined_source


def test_vaultwarden_nonroot_listener_and_generated_publication_agree():
    # Regression: UID 1000 cannot bind the image's default port 80. Exercise
    # actual catalog normalization, literal-file overrides and both renderers.
    source = yaml.safe_load((REPO_ROOT / "ansible/group_vars/all/services/vaultwarden.yml").read_text())["vaultwarden"]
    cfg = render_structure(
        source,
        {
            "services_controller_host": "manager",
            "local_ip": "192.0.2.10",
            "timezone": "Etc/UTC",
            "hostvars": {"manager": {"container_host_appdata_root": "/opt", "container_host_puid": 1000, "container_host_pgid": 1000}},
        },
    )
    normalized = podman_services_filters.podman_service_normalize(cfg, "vaultwarden")
    normalized["env"] = {
        **podman_services_filters.podman_dotenv("ROCKET_PORT=80\nFIXTURE_SETTING=preserved\n"),
        **service_common_filters.service_common_environment_resolve(normalized["env"], {}, {}),
    }
    container = render("container.container.j2", normalized, "/var/lib/podman-vaultwarden/.config/containers/systemd")
    environment = render("env.env.j2", normalized)
    listener = int(normalized["env"]["ROCKET_PORT"])
    assert listener == 8080 and listener >= 1024
    assert normalized["container"]["ports"][0]["container"] == listener
    assert "PublishPort=192.0.2.10:18082:8080/tcp" in container
    assert "ROCKET_PORT=8080\n" in environment and "FIXTURE_SETTING=preserved\n" in environment
    assert "User=1000\nGroup=1000\n" in container
    assert "UserNS=keep-id:uid=1000,gid=1000" in container
    assert "AddCapability=NET_BIND_SERVICE" not in container
    assert all(":80/" not in line for line in container.splitlines() if line.startswith(("PublishPort=", "HealthCmd=")))


def test_rootful_vpn_quadlet_guards_storage_and_applies_only_namespaced_sysctls():
    cfg = {
        "runtime": "podman",
        "image": "registry.example.invalid/qbittorrent:1",
        "hostname": "qbittorrent.internal",
        "deploy": {
            "type": "container",
            "execution": {"mode": "rootful", "storage_mount": {"dataset": "matrix/data", "mountpoint": "/mnt/matrix/data"}},
        },
        "named_networks": {"qbit": {"driver": "bridge", "enable_ipv6": False}},
        "devices": ["/dev/net/tun:/dev/net/tun"],
        "cap_add": ["NET_ADMIN"],
        "sysctls": {"net.ipv4.conf.all.src_valid_mark": "1", "net.ipv6.conf.all.disable_ipv6": "1"},
        "volumes": {"media": {"type": "bind", "source": "/mnt/matrix/data/torrents", "target": "/data/torrents"}},
    }
    normalized = podman_services_filters.podman_service_normalize(cfg, "qbittorrent")
    quadlet = render("container.container.j2", normalized)
    assert "HostName=qbittorrent.internal" in quadlet
    assert "Sysctl=net.ipv4.conf.all.src_valid_mark=1" in quadlet
    assert "Sysctl=net.ipv6.conf.all.disable_ipv6=1" in quadlet
    assert "ExecStartPre=/usr/local/bin/skynet-require-zfs matrix/data /mnt/matrix/data /mnt/matrix/data/torrents --bind" in quadlet
    assert "Volume=/mnt/matrix/data/torrents:/data/torrents\n" in quadlet

    implicit_bridge = dict(cfg, named_networks={"qbit": {"enable_ipv6": False}})
    implicit = podman_services_filters.podman_service_normalize(implicit_bridge, "qbittorrent")
    assert implicit["container"]["sysctls"] == normalized["container"]["sysctls"]
    for options in ({"external": True}, {"driver": "macvlan"}):
        invalid_network = dict(cfg, named_networks={"qbit": options})
        with pytest.raises(AnsibleFilterError, match="managed rootful bridge"):
            podman_services_filters.podman_service_normalize(invalid_network, "qbittorrent")

    class TaggedStr(str):
        pass

    class TaggedInt(int):
        pass

    tagged_scalars = dict(cfg, sysctls={"net.ipv4.conf.all.src_valid_mark": TaggedStr("1"), "net.ipv6.conf.all.disable_ipv6": TaggedInt(1)})
    assert (
        podman_services_filters.podman_service_normalize(tagged_scalars, "qbittorrent")["container"]["sysctls"]
        == normalized["container"]["sysctls"]
    )
    widening = dict(cfg, sysctls={"net.ipv6.conf.all.disable_ipv6": "0"})
    with pytest.raises(AnsibleFilterError, match="reviewed WireGuard and IPv6 confinement"):
        podman_services_filters.podman_service_normalize(widening, "qbittorrent")
    wrong_scope = dict(cfg, templates=[{"src": "file.j2", "dest": "/mnt/matrix/data/torrents/generated"}])
    with pytest.raises(AnsibleFilterError, match="outside managed filesystem preparation"):
        podman_services_filters.podman_service_normalize(wrong_scope, "qbittorrent")


def test_nfs_bind_requires_the_exact_native_mount_before_start():
    cfg = {
        "runtime": "podman",
        "image": "registry.example.invalid/media:1",
        "deploy": {
            "type": "container",
            "execution": {
                "mode": "rootful",
                "storage_mount": {"nfs_export": "192.0.2.20:/data/media", "mountpoint": "/mnt/library"},
            },
        },
        "volumes": {"media": {"type": "bind", "source": "/mnt/library", "target": "/data/media", "read_only": True}},
    }
    normalized = podman_services_filters.podman_service_normalize(cfg, "media")
    quadlet = render("container.container.j2", normalized)
    assert "RequiresMountsFor=/mnt/library\n" in quadlet
    assert "ExecStartPre=/usr/local/bin/skynet-require-nfs 192.0.2.20:/data/media /mnt/library\n" in quadlet
    assert "Volume=/mnt/library:/data/media:ro\n" in quadlet

    volume = cfg["volumes"]["media"]
    volume["source"] = "/mnt/library/subdirectory"
    with pytest.raises(AnsibleFilterError, match="exact native NFS mountpoint"):
        podman_services_filters.podman_service_normalize(cfg, "media")
    volume["source"] = "/mnt/library"
    volume["selinux"] = "private"
    with pytest.raises(AnsibleFilterError, match="without relabelling"):
        podman_services_filters.podman_service_normalize(cfg, "media")
    volume.pop("selinux")
    storage = cfg["deploy"]["execution"]["storage_mount"]
    storage["nfs_export"] = "192.0.2.20:/data/../other"
    with pytest.raises(AnsibleFilterError, match="canonical remote NFS export"):
        podman_services_filters.podman_service_normalize(cfg, "media")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mount_record", "accepted"),
    [
        ("192.0.2.20:/data/media nfs4", True),
        ("192.0.2.21:/data/media nfs4", False),
        ("192.0.2.20:/data/media ext4", False),
        ("192.0.2.20:/data/media nfs4\n/dev/loop0 ext4", False),
        ("", False),
    ],
)
def test_native_nfs_guard_rejects_missing_wrong_or_overmounted_exports(tmp_path, monkeypatch, mount_record, accepted):
    path = tmp_path / "library"
    path.mkdir()
    fake_findmnt = tmp_path / "findmnt"
    fake_findmnt.write_text('#!/bin/sh\n[ -n "$MOUNT_RECORD" ] && printf "%s\n" "$MOUNT_RECORD"\n')
    fake_findmnt.chmod(0o700)
    monkeypatch.setenv("MOUNT_RECORD", mount_record)
    monkeypatch.setenv("PATH", str(tmp_path) + ":" + os.environ["PATH"])
    helper = REPO_ROOT / "ansible/roles/podman_services/files/skynet-require-nfs"
    result = subprocess.run(
        ["/bin/sh", str(helper), "192.0.2.20:/data/media", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == accepted, result.stderr


@pytest.mark.parametrize("service_name", ["bazarr", "nzbhydra2", "romm"])
def test_rocky_rootless_config_preparation_uses_the_real_service_contract(service_name):
    catalog = REPO_ROOT / "ansible/group_vars/all/services"
    raw = yaml.safe_load((catalog / f"{service_name}.yml").read_text())[service_name]
    service = render_structure(
        raw,
        {
            "timezone": "UTC",
            "hostvars": {
                "rocky": {
                    "container_host_appdata_root": "/opt",
                    "container_host_data_root": "/mnt/matrix/data",
                    "local_ip": "192.0.2.46",
                },
            },
        },
    )
    normalized = podman_services_filters.podman_service_normalize(service, service_name)
    assert normalized["execution"]["mode"] == "rootless"
    assert "UserNS=keep-id" in render("container.container.j2", normalized)
    service["prep"] = {"unreviewed": {"path": "/opt/other-application"}}
    with pytest.raises(AnsibleFilterError, match="no supported rootless preparation contract"):
        podman_services_filters.podman_service_normalize(service, service_name)


def test_host_zfs_paths_guard_appdata_and_container_store_for_both_executions():
    paths = [
        {"dataset": "firecuda/appdata", "mountpoint": "/opt", "path": "/opt"},
        {"dataset": "firecuda/appdata", "mountpoint": "/mnt/firecuda/appdata", "path": "/mnt/firecuda/appdata/podman/users"},
    ]
    normalized = podman_services_filters.podman_host_zfs_paths(paths)
    value = service()
    for mode in ("rootless", "rootful"):
        value["execution"] = {"mode": mode}
        rendered = render("container.container.j2", value, podman_services_host_zfs_paths_effective=normalized)
        assert "ExecStartPre=/usr/local/bin/skynet-require-zfs firecuda/appdata /opt /opt" in rendered
        assert (
            "ExecStartPre=/usr/local/bin/skynet-require-zfs firecuda/appdata /mnt/firecuda/appdata /mnt/firecuda/appdata/podman/users"
            in rendered
        )
        assert ("RequiresMountsFor=/opt" in rendered) == (mode == "rootful")
    source = "/mnt/firecuda/appdata/demo/config.yaml"
    definition = {
        "runtime": "podman",
        "image": "registry.example.invalid/demo:1",
        "volumes": {"config": {"type": "bind", "source": source, "target": "/config/config.yaml"}},
    }
    appdata_guard = {"dataset": "firecuda", "mountpoint": "/mnt/firecuda", "path": "/mnt/firecuda/appdata"}
    value = podman_services_filters.podman_service_normalize(definition, "demo", appdata_guard["path"], [appdata_guard])
    quadlet = render("container.container.j2", value)
    assert f"ExecStartPre=/usr/local/bin/skynet-require-zfs firecuda /mnt/firecuda {source} --bind\n" in quadlet
    with pytest.raises(AnsibleFilterError, match="literal canonical"):
        podman_services_filters.podman_host_zfs_paths([{**paths[0], "path": "/opt/../var/lib"}])
    with pytest.raises(AnsibleFilterError, match="within its declared mountpoint"):
        podman_services_filters.podman_host_zfs_paths([{**paths[0], "path": "/opt-backup"}])


@pytest.mark.integration
def test_manual_rootless_quadlet_is_generated_without_a_default_target_link(tmp_path):
    generator = Path("/usr/lib/systemd/user-generators/podman-user-generator")
    if not generator.is_file():
        pytest.skip("Local isolated Quadlet generator unavailable")
    source = tmp_path / "source"
    output = tmp_path / "output"
    source.mkdir()
    output.mkdir()
    value = service()
    value.update(execution={"mode": "rootless"}, network=None, volumes=[], secrets=[], env={})
    value["container"] = {}
    (source / "demo.container").write_text(render("container.container.j2", value))
    value["unit_name"] = "manual"
    value["container"]["systemd"] = {"manual_start": True}
    (source / "manual.container").write_text(render("container.container.j2", value))
    result = subprocess.run(
        [str(generator), str(output), str(output), str(output)],
        env={**os.environ, "QUADLET_UNIT_DIRS": str(source)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (output / "manual.service").is_file()
    assert (output / "default.target.wants/demo.service").is_symlink()
    assert not (output / "default.target.wants/manual.service").is_symlink()


@pytest.mark.parametrize(
    "value, error",
    [("true", "manual_start must be a boolean"), (True, "manual_start is only supported for rootless services")],
)
def test_manual_start_rejects_untyped_or_unsupported_policy(value, error):
    cfg = canonical_service()
    cfg["systemd"] = {"manual_start": value}
    with pytest.raises(AnsibleFilterError, match=error):
        podman_services_filters.podman_service_normalize(cfg, "portable")


@pytest.mark.parametrize("template", ["network.network.j2", "volume.volume.j2"])
@pytest.mark.integration
def test_quadlet_dependencies_guard_storage_before_creation(tmp_path, template):
    fallback = tmp_path / "unmounted-store"
    fallback.mkdir()
    mount_check = {"dataset": "firecuda/appdata", "mountpoint": str(fallback), "path": str(fallback)}
    normalized = podman_services_filters.podman_host_zfs_paths([mount_check])
    quadlet = render(template, service(), volume={"name": "data"}, podman_services_host_zfs_paths_effective=normalized)
    check = next(line.removeprefix("ExecStartPre=") for line in quadlet.splitlines() if line.startswith("ExecStartPre="))
    argv = shlex.split(check)
    assert argv[0] == "/usr/local/bin/skynet-require-zfs"
    assert f"RequiresMountsFor={fallback}" in quadlet
    argv = ["/bin/sh", str(REPO_ROOT / "ansible/roles/system/files/skynet-require-zfs"), *argv[1:]]

    findmnt = tmp_path / "findmnt"
    findmnt.write_text('#!/bin/sh\nprintf "%s\n" "$MOCK_MOUNT"\n')
    findmnt.chmod(0o700)
    marker = fallback / "podman-storage-created"

    # Run the real guard before the synthetic storage operation, with the
    # same success requirement systemd applies to the generated ExecStartPre.
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "MOCK_MOUNT": "/dev/mapper/os ext4"}
    run = ["/bin/sh", "-c", 'marker="$1"; shift; "$@" && touch -- "$marker"', "sh", str(marker), *argv]
    result = subprocess.run(run, env=env, capture_output=True, text=True)
    assert result.returncode == 1
    assert not marker.exists()

    findmnt.write_text(f'#!/bin/sh\ncase "$4" in --mountpoint) echo "firecuda/appdata zfs";; *) echo "{fallback}";; esac\n')
    result = subprocess.run(run, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert marker.is_file()


@pytest.mark.parametrize("name", ["romm", "lidarr", "sportarr"])
def test_rocky_file_credentials_render_with_mapped_owner_and_private_mode(name):
    path = REPO_ROOT / f"ansible/group_vars/all/services/{name}.yml"
    cfg = render_structure(
        yaml.safe_load(path.read_text())[name],
        {
            "timezone": "UTC",
            "hostvars": {
                "rocky": {
                    "container_host_appdata_root": "/opt",
                    "container_host_data_root": "/mnt/matrix/data",
                    "local_ip": "192.0.2.46",
                },
            },
        },
    )
    normalized = podman_services_filters.podman_service_normalize(cfg, name)
    common = service_common_filters.service_common_infisical_normalize(cfg["infisical"]["secrets_map"])
    normalized["secrets"] = podman_services_filters.podman_secret_declarations(common["secret_declarations"])
    quadlet = render("container.container.j2", normalized)
    mounted = {line.split(",")[1].removeprefix("target="): line for line in quadlet.splitlines() if line.startswith("Secret=")}
    files = {item for item in cfg["environment"].values() if isinstance(item, str) and item.startswith("/run/secrets/")}
    assert files
    assert files == mounted.keys()
    assert all(line.endswith(",uid=1000,gid=1000,mode=0400") for line in mounted.values())
