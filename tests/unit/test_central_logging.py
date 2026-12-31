import importlib.util
import json
import re
import shlex
from pathlib import Path, PurePosixPath

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_DIR = REPO_ROOT / "ansible/group_vars/all/services"
DOCKER_ALLOY_PATH = REPO_ROOT / "ansible/roles/docker_services/templates/alloy_config.alloy.j2"

SERVICE_CATALOG_PATH = REPO_ROOT / "ansible/filter_plugins/service_catalog.py"
SERVICE_COMMON_ROLE_DIR = REPO_ROOT / "ansible/roles/service_common"


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


CATALOG_FILTERS = load_module(SERVICE_CATALOG_PATH, "service_catalog_central_logging")
SERVICE_COMMON_FILTERS = load_module(
    SERVICE_COMMON_ROLE_DIR / "filter_plugins/service_common.py",
    "service_common_central_logging",
)
TEST_HOST_CONTEXT = {
    "services_controller_host": "mgt",
    "services_storage_host": "rocky",
    "services_legacy_worker_host": "unraid",
    "services_plex_host": "plex",
    "services_log_root": "/var/log/skynet",
    "hostvars": {
        "mgt": {"container_host_appdata_root": "/srv/apps"},
        "unraid": {"container_host_appdata_root": "/mnt/user/appdata"},
        "rocky": {
            "container_host_appdata_root": "/mnt/firecuda/appdata",
            "container_host_data_root": "/mnt/matrix/data",
        },
        "plex": {"container_host_appdata_root": "/mnt/plex-apps"},
    },
}

# Current topology deliberately has no active Unraid or legacy controller host.
ROCKY_HOST_CONTEXT = {
    "services_controller_host": "rocky",
    "services_storage_host": "rocky",
    "services_plex_host": "plex",
    "services_log_root": "/var/log/skynet",
    "hostvars": {
        "rocky": {
            "container_host_appdata_root": "/mnt/firecuda/appdata",
            "container_host_data_root": "/mnt/matrix/data",
            "local_ip": "192.0.2.13",
        },
        "plex": {
            "container_host_appdata_root": "/mnt/plex-apps",
            "local_ip": "192.0.2.11",
        },
    },
}


def load_service(name: str):
    document = yaml.safe_load((SERVICES_DIR / f"{name}.yml").read_text())
    if name in document:
        return document[name]
    assert len(document) == 1
    return next(iter(document.values()))


def persisted_container_path(
    catalog_name: str,
    target_name: str | None,
    volume_name: str,
    container_path: str,
    *,
    storage_root: str | None = None,
) -> str:
    service = CATALOG_FILTERS.service_catalog_merge_target(load_service(catalog_name), target_name)
    volume = service["volumes"][volume_name]
    mount_target = PurePosixPath(volume["target"])
    relative_path = PurePosixPath(container_path).relative_to(mount_target)
    host_root = NativeEnvironment(undefined=StrictUndefined).from_string(volume["source"]).render(**TEST_HOST_CONTEXT)
    if storage_root is not None:
        active_storage_root = TEST_HOST_CONTEXT["hostvars"][TEST_HOST_CONTEXT["services_storage_host"]]["container_host_appdata_root"]
        if host_root == active_storage_root or host_root.startswith(active_storage_root + "/"):
            host_root = storage_root + host_root[len(active_storage_root) :]
    return f"/host/rootfs{str(host_root).rstrip('/')}/{relative_path}"


def render_docker_alloy(*, shared_appdata_root: bool = False, native_on_plex: bool = False, scrape_groups: list[str] | None = None) -> str:
    controller_root = "/srv/apps" if not shared_appdata_root else "/opt"
    plex_root = "/mnt/plex-apps" if not shared_appdata_root else "/opt"
    groups = {
        "tags_node_exporter": ["mgt", "plex"] if native_on_plex else ["mgt"],
        "controller_exporters": ["mgt"],
        "worker_exporters": ["plex"],
    }
    catalog = {"node_exporter": load_service("node_exporter")}
    return (
        Environment(undefined=StrictUndefined)
        .from_string(DOCKER_ALLOY_PATH.read_text())
        .render(
            services_controller_host="mgt",
            services_storage_host="rocky",
            services_legacy_worker_host="unraid",
            services_plex_host="plex",
            services_log_root="/var/log/skynet",
            services_internal_zone="private.example.internal",
            services_private_https_port=9443,
            hostvars={
                "mgt": {"container_host_appdata_root": controller_root, "local_ip": "192.0.2.10"},
                "rocky": {"container_host_appdata_root": "/opt" if shared_appdata_root else "/mnt/firecuda/appdata"},
                "unraid": {"container_host_appdata_root": "/opt" if shared_appdata_root else "/mnt/user/appdata"},
                "plex": {"container_host_appdata_root": plex_root, "local_ip": "192.0.2.11"},
            },
            groups=groups,
            service_catalog_effective=CATALOG_FILTERS.service_catalog_effective(catalog, "mgt", groups, True),
            **({"prometheus_node_exporter_inventory_groups": scrape_groups} if scrape_groups is not None else {}),
        )
    )


def render_controller_alloy(*, host_context=ROCKY_HOST_CONTEXT, shared_appdata_root=False):
    context = dict(host_context)
    context["hostvars"] = {host: dict(properties) for host, properties in host_context["hostvars"].items()}
    if shared_appdata_root:
        for properties in context["hostvars"].values():
            properties["container_host_appdata_root"] = "/opt"
    return (
        Environment(loader=FileSystemLoader(SERVICE_COMMON_ROLE_DIR / "templates"), undefined=StrictUndefined)
        .get_template("configs/alloy-mgt.alloy.j2")
        .render(
            **context,
            services_internal_zone="private.example.internal",
            services_private_https_port=9443,
        )
    )


def test_docker_alloy_is_global_with_stable_node_identity_and_local_state():
    service = CATALOG_FILTERS.service_catalog_merge_target(load_service("alloy"), "workers")

    assert service["deploy"]["mode"] == "global"
    assert "replicas" not in service["deploy"]
    assert "node.platform.os == linux" in service["deploy"]["constraints"]
    assert "node.labels.ansible_host != {{ services_controller_host }}" in service["deploy"]["constraints"]
    assert not any("primary_manager" in constraint for constraint in service["deploy"]["constraints"])
    assert Environment(undefined=StrictUndefined).from_string(service["environment"]["ALLOY_HOST"]).render() == "{{.Node.Hostname}}"
    assert service["swarm_configs"] == [{"name": "alloy_config", "src": "alloy_config.alloy.j2", "data_is_template": True}]
    assert service["named_volumes"]["state"] == {
        "external": False,
        "name": "alloy-state",
        "driver": "local",
    }
    assert service["volumes"]["data"] == {
        "type": "volume",
        "source": "state",
        "target": "/etc/alloy/data",
        "read_only": False,
    }
    assert service["volumes"]["docker_sock"]["read_only"] is True
    assert service["volumes"]["host_rootfs"]["read_only"] is True
    assert "paths" not in service


def test_swarm_node_template_survives_the_actual_compose_renderer():
    service = CATALOG_FILTERS.service_catalog_merge_target(load_service("alloy"), "workers")
    node_hostname = Environment(undefined=StrictUndefined).from_string(service["environment"]["ALLOY_HOST"]).render()
    environment = Environment(
        loader=FileSystemLoader(REPO_ROOT / "ansible/roles/docker_services/templates"),
        undefined=StrictUndefined,
    )
    environment.filters["bool"] = bool
    environment.filters["to_json"] = json.dumps
    environment.globals["lookup"] = lambda *args, **kwargs: ""
    rendered = environment.get_template("compose.yml.j2").render(
        deploy_stack_type="swarm",
        stack_networks={},
        stack_volumes={},
        docker_services_compose_services={
            "alloy": {
                "image": service["image"],
                "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
                "environment": {"ALLOY_HOST": node_hostname},
                "deploy": {"mode": "global"},
            }
        },
    )

    compose = yaml.safe_load(rendered)
    assert compose["services"]["alloy"]["environment"]["ALLOY_HOST"] == "{{.Node.Hostname}}"
    assert compose["services"]["alloy"]["deploy"]["mode"] == "global"


def test_docker_alloy_labels_are_stable_and_metrics_keep_node_identity():
    config = render_docker_alloy()

    for label in ("host", "runtime", "source"):
        assert re.search(rf"\b{label}\s+=", config)
    assert 'target_label  = "container"' in config
    assert 'sys.env("ALLOY_HOST")' in config
    assert "__meta_docker_container_label_com_docker_swarm_service_name" in config
    assert config.count('regex         = "^[^_]+_(.+)"') == 2
    assert config.count('replacement   = "$1"') == 2
    assert "container_id" not in config
    assert "task_id" not in config
    assert "image_digest" not in config
    assert "prometheus.exporter.unix" in config
    assert "prometheus.exporter.cadvisor" in config
    assert config.count('target_label = "instance"') == 2
    assert "alloy-unix" in config
    assert "alloy-cadvisor" in config

    covered_config = render_docker_alloy(native_on_plex=True, scrape_groups=["controller_exporters", "worker_exporters"])
    collector_selection = next(line for line in covered_config.splitlines() if "set_collectors" in line)
    encoded_map = collector_selection.split("json_path(", 1)[1].split(', "[', 1)[0]
    assert json.loads(json.loads(encoded_map)) == {"plex": ["meminfo", "rapl", "uname"]}
    assert "set_collectors" not in config
    for scrape_groups in (None, [], ["controller_exporters", "missing_group"]):
        assert render_docker_alloy(native_on_plex=True, scrape_groups=scrape_groups) == config
    assert render_docker_alloy(scrape_groups=["worker_exporters"]) == config
    assert config.split('prometheus.exporter.unix "host"', 1)[0] == covered_config.split('prometheus.exporter.unix "host"', 1)[0]
    assert config.split('prometheus.scrape "host"', 1)[1] == covered_config.split('prometheus.scrape "host"', 1)[1]


def test_docker_file_collection_is_an_explicit_active_file_allowlist():
    config = render_docker_alloy()
    paths = set(re.findall(r'__path__\s*=\s*"([^"]+)"', config))

    # Each application path is derived from its real persisted container bind,
    # then combined with an independently stated in-container log contract.
    contracts = [
        ("traefik", None, "logs", "/etc/traefik/logs/access.log"),
        ("qbittorrent", None, "config", "/config/log/qbittorrent.log"),
        ("sabnzbd", None, "config", "/config/logs/sabnzbd.log"),
        ("radarr", "radarr", "config", "/config/logs/radarr.txt"),
        ("radarr", "radarr_4k", "config", "/config/logs/radarr.txt"),
        ("sonarr", "sonarr", "config", "/config/logs/sonarr.txt"),
        ("sonarr", "sonarr_4k", "config", "/config/logs/sonarr.txt"),
        ("lidarr", None, "config", "/config/logs/lidarr.txt"),
        ("prowlarr", None, "config", "/config/logs/prowlarr.txt"),
        ("whisparr", None, "config", "/config/logs/whisparr.txt"),
        ("bazarr", None, "config", "/config/log/bazarr.log"),
        ("recyclarr", None, "config", "/config/logs/debug.log"),
        ("nzbhydra2", None, "config", "/config/app/logs/nzbhydra2.log"),
        ("nzbhydra2", None, "config", "/config/app/logs/wrapper.log"),
        (
            "plex",
            None,
            "config",
            "/config/Library/Application Support/Plex Media Server/Logs/Plex Media Server.log",
        ),
        ("tautulli", None, "config", "/config/logs/tautulli.log"),
        ("kometa", None, "config", "/config/logs/meta.log"),
        ("imagemaid", None, "config", "/config/logs/imagemaid.log"),
        ("seerr", None, "config", "/app/config/logs/seerr.log"),
        ("unifi-os", None, "var_log", "/var/log/unifi/server.log"),
        ("technitium", "technitium_primary", "config", "/etc/dns/logs/*.log"),
        ("technitium", "technitium_secondary", "config", "/etc/dns/logs/*.log"),
    ]
    expected_paths = {
        persisted_container_path(
            catalog,
            target,
            volume,
            container_path,
            storage_root=TEST_HOST_CONTEXT["hostvars"][TEST_HOST_CONTEXT["services_legacy_worker_host"]]["container_host_appdata_root"],
        )
        for catalog, target, volume, container_path in contracts
    }

    assert paths == expected_paths
    assert all("/mnt/firecuda/appdata" not in path for path in paths)
    assert all("**" not in path for path in paths)
    assert all("*" not in path or path.endswith(("/technitium/logs/*.log", "/technitium-recovery/logs/*.log")) for path in paths)
    assert all(not path.endswith((".gz", ".zip", ".bak")) for path in paths)
    assert not any("QUERY" in key.upper() and "LOG" in key.upper() for key in load_service("technitium")["environment"])
    assert 'ignore_older_than = "24h"' in config
    assert config.count("tail_from_end") == 2
    assert config.count('on_positions_file_error = "restart_from_end"') == 2


def test_technitium_sources_keep_distinct_owners_when_nodes_share_appdata_root():
    config = render_docker_alloy(shared_appdata_root=True)
    technitium_targets = [(path, owner) for path, owner, service in owned_file_targets(config) if service == "technitium"]

    assert technitium_targets == [
        ("/host/rootfs/opt/technitium/logs/*.log", "mgt"),
        ("/host/rootfs/opt/technitium-recovery/logs/*.log", "plex"),
    ]


def test_traefik_access_stream_remains_json_and_uses_only_bounded_labels():
    traefik_config = (REPO_ROOT / "ansible/roles/service_common/templates/configs/proxy/traefik/config.yml.j2").read_text()
    alloy_config = render_docker_alloy()

    assert "filePath: /etc/traefik/logs/access.log" in traefik_config
    assert "format: json" in traefik_config
    assert 'loki.process "traefik_access"' in alloy_config
    assert "entryPointName" in alloy_config
    assert "RouterName" in alloy_config
    assert "ServiceName" in alloy_config
    for forbidden in ("ClientHost", "RequestPath", "RequestAddr", "User-Agent", "request_id"):
        assert forbidden not in alloy_config


def test_traefik_access_log_has_bounded_reopen_safe_rotation():
    service = load_service("traefik")
    log_root = NativeEnvironment(undefined=StrictUndefined).from_string(service["volumes"]["logs"]["source"]).render(**TEST_HOST_CONTEXT)
    template_context = {
        "name": service["name"],
        "stack": "traefik",
        "volumes": {"logs": {"source": log_root}},
    }
    environment = Environment(
        loader=FileSystemLoader(REPO_ROOT / "ansible/roles/service_common/templates"),
        undefined=StrictUndefined,
    )
    policy = environment.get_template("configs/proxy/traefik/logrotate.j2").render(service_common_service=template_context)
    reopen = environment.get_template("configs/proxy/traefik/reopen-logs.sh.j2").render(
        service_common_service=template_context, service_common_runtime="docker"
    )
    podman_reopen = environment.get_template("configs/proxy/traefik/reopen-logs.sh.j2").render(
        service_common_service=template_context, service_common_runtime="podman"
    )
    assert "/usr/bin/podman kill --signal USR1 traefik" in podman_reopen
    assert "docker" not in podman_reopen
    rootless_template = environment.get_template("configs/proxy/traefik/logrotate-rootless.j2")
    assert not rootless_template.render(service_common_service=template_context, service_common_runtime="podman").strip()
    assert not rootless_template.render(service_common_service=template_context, service_common_runtime="docker").strip()
    rootful_policy = environment.get_template("configs/proxy/traefik/logrotate.j2").render(
        service_common_service=template_context, service_common_runtime="podman"
    )
    assert rootful_policy == policy
    declarations = {item["src"]: item for item in service["templates"]}
    alloy_config = render_docker_alloy()

    assert "/var/log/skynet/traefik/access.log {" in policy
    for directive in ("daily", "maxsize 25M", "rotate 7", "maxage 7", "compress", "delaycompress"):
        assert directive in policy
    assert "create 0640 root root" in policy
    assert "/usr/local/sbin/skynet-traefik-reopen-logs" in policy
    assert "copytruncate" not in policy

    assert 'service_name="traefik_traefik"' in reopen
    assert "label=com.docker.swarm.service.name=${service_name}" in reopen
    assert '--filter "status=running"' in reopen
    assert "set -- ${container_ids}" in reopen
    assert 'if [ "$#" -ne 1 ]' in reopen
    assert '/usr/bin/docker kill --signal USR1 "$1"' in reopen
    assert '--filter "name=' not in reopen

    assert declarations["configs/proxy/traefik/logrotate.j2"] == {
        "src": "configs/proxy/traefik/logrotate.j2",
        "dest": "/etc/logrotate.d/skynet-traefik",
        "owner": "0",
        "group": "0",
        "mode": "0644",
        "force": True,
        "restart": False,
    }
    assert declarations["configs/proxy/traefik/reopen-logs.sh.j2"] == {
        "src": "configs/proxy/traefik/reopen-logs.sh.j2",
        "dest": "/usr/local/sbin/skynet-traefik-reopen-logs",
        "owner": "0",
        "group": "0",
        "mode": "0755",
        "force": True,
        "restart": False,
    }
    assert service["deploy"]["type"] == "container"
    assert service["deploy"]["hosts"] == "{{ services_controller_host }}"
    assert alloy_config.count("/host/rootfs/var/log/skynet/traefik/access.log") == 1
    assert "access.log*" not in alloy_config


def test_file_sources_deliberately_drop_the_automatic_filename_label():
    docker_config = render_docker_alloy()
    assert "forward_to              = [loki.process.application_files.receiver]" in docker_config
    assert "forward_to              = [loki.process.traefik_access.receiver]" in docker_config
    assert docker_config.count('values = ["filename"]') == 2


def test_loki_private_ingest_route_and_clients_render_end_to_end():
    service = load_service("loki")
    loki_config = (REPO_ROOT / "ansible/roles/service_common/templates/configs/loki-config.yaml.j2").read_text()
    dns = (REPO_ROOT / "terraform/technitium/internal-dns/main.tf").read_text()
    static_traefik = (REPO_ROOT / "ansible/roles/service_common/templates/configs/proxy/traefik/config.yml.j2").read_text()
    native_defaults = yaml.safe_load((SERVICES_DIR / "alloy.yml").read_text())["alloy"]["targets"]["native"]["native"]["config"]
    native_url = (
        Environment(undefined=StrictUndefined)
        .from_string(native_defaults["loki_url"])
        .render(
            services_internal_zone="private.example.internal",
            services_private_https_port=9443,
        )
    )
    service["traefik"]["backend_host_inventory"] = "mgt"
    context = SERVICE_COMMON_FILTERS.service_common_traefik_context(
        service,
        "loki",
        ["mgt"],
        "private.example.internal",
        {"mgt": {"local_ip": "192.0.2.10"}},
    )
    environment = Environment(
        loader=FileSystemLoader(SERVICE_COMMON_ROLE_DIR / "templates"),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    route_text = environment.get_template("traefik/dynamic.yml.j2").render(service_common_traefik=context)
    route = yaml.safe_load(route_text)
    router = route["http"]["routers"]["loki"]
    middleware = route["http"]["middlewares"]["loki-private-ui-chain"]["chain"]["middlewares"]

    assert service["traefik"]["enable"] is True
    assert context["backend_url"] == "http://192.0.2.10:3100"
    assert router["entryPoints"] == ["https_private"]
    assert router["rule"] == "Host(`loki.private.example.internal`)"
    assert router["middlewares"] == ["loki-private-ui-chain"]
    assert middleware == ["secure-headers@file", "robots-noindex@file", "hsts@file", "gzip@file"]
    assert "authelia@file" not in route_text
    assert 'address: ":{{ services_private_https_port }}"' in static_traefik
    assert "{{ services_internal_zone }}" in static_traefik
    assert native_url == "https://loki.private.example.internal:9443/loki/api/v1/push"
    assert 'url = "https://loki.private.example.internal:9443/loki/api/v1/push"' in render_docker_alloy()
    assert re.search(r"^\s+\"loki\",$", dns, flags=re.MULTILINE)
    assert "retention_period: 168h" in loki_config
    assert "replication_factor: 1" in loki_config
    assert "object_store: filesystem" in loki_config
    assert "schema: v13" in loki_config


def test_rootful_alloy_mgt_collects_native_technitium_logs_from_its_owner():
    config = (
        Environment(loader=FileSystemLoader(SERVICE_COMMON_ROLE_DIR / "templates"), undefined=StrictUndefined)
        .get_template("configs/alloy-mgt.alloy.j2")
        .render(
            **TEST_HOST_CONTEXT,
            services_internal_zone="private.example.internal",
            services_private_https_port=9443,
        )
    )
    targets = owned_file_targets(config)
    assert ("/host/rootfs/etc/dns/logs/*.log", "mgt", "technitium") in targets
    assert ("/host/rootfs/mnt/firecuda/appdata/qbittorrent/log/qbittorrent.log", "rocky", "qbittorrent") in targets


def test_runtime_only_apps_do_not_gain_duplicate_file_logging():
    authelia_service = load_service("authelia")
    authelia_config = (REPO_ROOT / "ansible/roles/service_common/templates/configs/proxy/authelia/config.yml.j2").read_text()
    homepage = load_service("homepage")
    unpackerr = load_service("unpackerr")
    alloy_config = render_docker_alloy()

    assert "file_path" not in authelia_config
    assert "keep_stdout" not in authelia_config
    assert all(volume.get("target") != "/config/logs" for volume in authelia_service.get("volumes", {}).values())
    assert "authelia.log" not in alloy_config
    old_log_name = "authelia" + ".log"
    old_log_path = "/config/logs/" + old_log_name
    for path in (REPO_ROOT / "ansible").rglob("*"):
        if path.is_file() and path.suffix in {".yml", ".j2", ".py"}:
            text = path.read_text()
            assert old_log_name not in text
            assert old_log_path not in text
    assert homepage["environment"]["LOG_TARGETS"] == "stdout"
    assert "UN_LOG_FILE" not in unpackerr["environment"]
    assert "unpackerr" not in alloy_config


def test_native_application_rotation_is_bounded():
    qbittorrent = (REPO_ROOT / "ansible/roles/service_common/templates/configs/qbittorrent/qBittorrent.conf.j2").read_text()
    sabnzbd = (REPO_ROOT / "ansible/roles/service_common/templates/configs/sabnzbd.ini.j2").read_text()

    assert r"FileLogger\MaxSizeBytes=5242880" in qbittorrent
    assert r"FileLogger\Backup=true" in qbittorrent
    assert r"FileLogger\DeleteOld=true" in qbittorrent
    assert r"FileLogger\Age=1" in qbittorrent
    assert r"FileLogger\AgeType=1" in qbittorrent
    assert "max_log_size = 5242880" in sabnzbd
    assert "log_backups = 5" in sabnzbd


def test_current_rocky_controller_and_storage_collect_combined_log_targets():
    config = render_controller_alloy()
    targets = owned_file_targets(config)
    storage_root = "/host/rootfs/mnt/firecuda/appdata"
    rocky_targets = [(path, service) for path, owner, service in targets if owner == "rocky"]

    assert len(rocky_targets) == 18
    assert set(rocky_targets) == {
        (f"{storage_root}/qbittorrent/log/qbittorrent.log", "qbittorrent"),
        (f"{storage_root}/sabnzbd/logs/sabnzbd.log", "sabnzbd"),
        (f"{storage_root}/radarr/logs/radarr.txt", "radarr"),
        (f"{storage_root}/radarr-4k/logs/radarr.txt", "radarr-4k"),
        (f"{storage_root}/sonarr/logs/sonarr.txt", "sonarr"),
        (f"{storage_root}/sonarr-4k/logs/sonarr.txt", "sonarr-4k"),
        (f"{storage_root}/lidarr/logs/lidarr.txt", "lidarr"),
        (f"{storage_root}/prowlarr/logs/prowlarr.txt", "prowlarr"),
        (f"{storage_root}/whisparr/logs/whisparr.txt", "whisparr"),
        (f"{storage_root}/bazarr/log/bazarr.log", "bazarr"),
        (f"{storage_root}/recyclarr/logs/debug.log", "recyclarr"),
        (f"{storage_root}/nzbhydra2/app/logs/nzbhydra2.log", "nzbhydra2"),
        (f"{storage_root}/nzbhydra2/app/logs/wrapper.log", "nzbhydra2"),
        (f"{storage_root}/seerr/logs/seerr.log", "seerr"),
        (f"{storage_root}/unifi-os/var-log/unifi/server.log", "unifi"),
        (f"{storage_root}/technitium/logs/*.log", "technitium"),
        ("/host/rootfs/etc/dns/logs/*.log", "technitium"),
        ("/host/rootfs/var/log/skynet/traefik/access.log", "traefik"),
    }
    assert len(targets) == 23
    assert len({(path, owner) for path, owner, _ in targets}) == len(targets)
    assert {service for _, owner, service in targets if owner == "plex"} == {
        "plex",
        "tautulli",
        "kometa",
        "imagemaid",
        "technitium",
    }
    assert "unraid" not in config
    assert "/mnt/user/appdata" not in config


def test_plex_targets_remain_independently_owned_and_native_matches_only_plex():
    config = render_controller_alloy()
    targets = owned_file_targets(config)
    plex_targets = [(path, owner, service) for path, owner, service in targets if owner == "plex"]
    assert len(plex_targets) == 5
    assert {service for _, _, service in plex_targets} == {"plex", "tautulli", "kometa", "imagemaid", "technitium"}
    assert all(path.startswith("/host/rootfs/mnt/plex-apps/") for path, _, _ in plex_targets)
    assert not any(owner == "rocky" and path.startswith("/host/rootfs/mnt/plex-apps/") for path, owner, _ in targets)

    expression = load_service("alloy")["targets"]["native"]["native"]["config"]["application_logs"]
    environment = NativeEnvironment(undefined=StrictUndefined)
    rocky_logs = environment.from_string(expression).render(
        container_host_appdata_root=ROCKY_HOST_CONTEXT["hostvars"]["rocky"]["container_host_appdata_root"],
        inventory_hostname="rocky",
        services_plex_host="plex",
    )
    assert rocky_logs == {}
    plex_logs = environment.from_string(expression).render(
        container_host_appdata_root=ROCKY_HOST_CONTEXT["hostvars"]["plex"]["container_host_appdata_root"],
        inventory_hostname="plex",
        services_plex_host="plex",
    )
    assert plex_logs == {
        "plex": "/mnt/plex-apps/plex/Library/Application Support/Plex Media Server/Logs/Plex Media Server.log",
        "tautulli": "/mnt/plex-apps/tautulli/logs/tautulli.log",
        "kometa": "/mnt/plex-apps/kometa/logs/meta.log",
        "imagemaid": "/mnt/plex-apps/imagemaid/logs/imagemaid.log",
        "technitium": "/mnt/plex-apps/technitium-recovery/logs/*.log",
    }


def test_technitium_owners_and_alloy_host_gate_remain_isolation_boundaries():
    config = render_controller_alloy(shared_appdata_root=True)
    technitium = [(path, owner) for path, owner, service in owned_file_targets(config) if service == "technitium"]
    assert technitium == [
        ("/host/rootfs/opt/technitium/logs/*.log", "rocky"),
        ("/host/rootfs/etc/dns/logs/*.log", "rocky"),
        ("/host/rootfs/opt/technitium/logs/*.log", "plex"),
    ]
    assert_owned_file_match_gates(config)


def test_rocky_controller_alloy_drops_filename_and_bounds_traefik_labels():
    config = render_controller_alloy()
    application_process = config.split('loki.process "application_files" {', 1)[1].split(
        'discovery.relabel "traefik_access_path_owned" {', 1
    )[0]
    traefik_process = config.split('loki.process "traefik_access" {', 1)[1].split('prometheus.remote_write "prometheus" {', 1)[0]
    assert 'values = ["filename"]' in application_process
    assert 'values = ["filename"]' in traefik_process
    assert config.count('values = ["filename"]') == 2
    for label in ("entrypoint", "router", "upstream_service"):
        assert label in traefik_process
    for forbidden in ("ClientHost", "RequestPath", "RequestAddr", "User-Agent", "request_id"):
        assert forbidden not in config
    assert 'ignore_older_than = "24h"' in config
    assert len(re.findall(r"tail_from_end\s*=\s*true", config)) == 2
    assert config.count('on_positions_file_error = "restart_from_end"') == 2


def test_loki_private_ingest_route_renders_for_rocky_and_legacy_mgt():
    service = load_service("loki")
    environment = Environment(
        loader=FileSystemLoader(SERVICE_COMMON_ROLE_DIR / "templates"),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    for backend_host, backend_ip in [("rocky", "192.0.2.13"), ("mgt", "192.0.2.10")]:
        service["traefik"]["backend_host_inventory"] = backend_host
        context = SERVICE_COMMON_FILTERS.service_common_traefik_context(
            service,
            "loki",
            [backend_host],
            "private.example.internal",
            {backend_host: {"local_ip": backend_ip}},
        )
        route_text = environment.get_template("traefik/dynamic.yml.j2").render(service_common_traefik=context)
        route = yaml.safe_load(route_text)
        router = route["http"]["routers"]["loki"]
        assert context["backend_url"] == f"http://{backend_ip}:3100"
        assert router["entryPoints"] == ["https_private"]
        assert router["rule"] == "Host(`loki.private.example.internal`)"
        assert router["middlewares"] == ["loki-private-ui-chain"]
        assert "authelia@file" not in route_text


def test_traefik_logrotate_and_reopen_templates_render_with_current_rocky_context():
    service = load_service("traefik")
    log_root = NativeEnvironment(undefined=StrictUndefined).from_string(service["volumes"]["logs"]["source"]).render(**ROCKY_HOST_CONTEXT)
    assert log_root == "/var/log/skynet/traefik"
    template_context = {
        "name": service["name"],
        "stack": "traefik",
        "volumes": {"logs": {"source": log_root}},
        "deploy": service["deploy"],
    }
    environment = Environment(loader=FileSystemLoader(SERVICE_COMMON_ROLE_DIR / "templates"), undefined=StrictUndefined)
    environment.filters["quote"] = shlex.quote
    policy = environment.get_template("configs/proxy/traefik/logrotate.j2").render(service_common_service=template_context)
    podman_policy = environment.get_template("configs/proxy/traefik/logrotate.j2").render(
        service_common_service=template_context, service_common_runtime="podman"
    )
    rootless_policy = environment.get_template("configs/proxy/traefik/logrotate-rootless.j2").render(
        service_common_service=template_context, service_common_runtime="podman"
    )
    docker_reopen = environment.get_template("configs/proxy/traefik/reopen-logs.sh.j2").render(
        service_common_service=template_context, service_common_runtime="docker"
    )
    podman_reopen = environment.get_template("configs/proxy/traefik/reopen-logs.sh.j2").render(
        service_common_service=template_context, service_common_runtime="podman"
    )
    assert "/var/log/skynet/traefik/access.log {" in policy
    assert "create 0640 podman-traefik podman-traefik" in policy
    assert "# Managed independently by skynet-traefik-logrotate.service." in podman_policy
    assert "/var/log/skynet/traefik/access.log {" in rootless_policy
    assert "create 0640 podman-traefik podman-traefik" in rootless_policy
    assert "skynet-traefik-reopen-logs.service" in rootless_policy
    assert 'service_name="traefik_traefik"' in docker_reopen
    assert "/usr/bin/docker kill --signal USR1" in docker_reopen
    assert "/usr/sbin/runuser -u podman-traefik" in podman_reopen
    assert "podman_as_traefik kill --signal USR1" in podman_reopen


def extract_alloy_block(config: str, header: str) -> str:
    match = re.search(rf"(?m)^\s*{re.escape(header)}\s*\{{", config)
    assert match is not None, f"missing Alloy block: {header}"
    opening = match.end() - 1
    depth = 0
    for index in range(opening, len(config)):
        if config[index] == "{":
            depth += 1
        elif config[index] == "}":
            depth -= 1
            if depth == 0:
                return config[opening + 1 : index]
    raise AssertionError(f"unclosed Alloy block: {header}")


def assert_owned_file_match_gates(config: str) -> None:
    for relabel, file_match in [
        ("application_paths_owned", "applications"),
        ("traefik_access_path_owned", "traefik_access"),
    ]:
        relabel_block = extract_alloy_block(config, f'discovery.relabel "{relabel}"')
        for pattern in [
            r'action\s*=\s*"keepequal"',
            r'source_labels\s*=\s*\[\s*"__tmp_owner_host"\s*\]',
            r'replacement\s*=\s*sys\.env\(\s*"ALLOY_HOST"\s*\)',
        ]:
            assert len(re.findall(pattern, relabel_block)) == 1, (relabel, pattern)
        file_match_block = extract_alloy_block(config, f'local.file_match "{file_match}"')
        targets = [value.strip() for value in re.findall(r"(?m)^\s*path_targets\s*=\s*([^\n]+)$", file_match_block)]
        assert targets == [f"discovery.relabel.{relabel}.output"], (file_match, targets)
    assert "constants.hostname" not in config


def replace_file_match_path_targets(config: str, file_match: str, path_targets: str) -> str:
    header = f'local.file_match "{file_match}"'
    block = extract_alloy_block(config, header)
    updated = re.sub(r"(?m)^\s*path_targets\s*=\s*[^\n]+$", f"  path_targets = {path_targets}", block, count=1)
    assert updated != block
    return config.replace(block, updated, 1)


def mutate_unwired_applications(config: str) -> str:
    config = replace_file_match_path_targets(config, "applications", '[{__path__ = "/host/rootfs"}]')
    return config + "\n# path_targets = discovery.relabel.application_paths_owned.output\n"


def mutate_unwired_traefik_access(config: str) -> str:
    config = replace_file_match_path_targets(config, "traefik_access", '[{__path__ = "/host/rootfs"}]')
    return config + "\n# path_targets = discovery.relabel.traefik_access_path_owned.output\n"


def mutate_swapped_file_match_gates(config: str) -> str:
    config = replace_file_match_path_targets(config, "applications", "discovery.relabel.traefik_access_path_owned.output")
    return replace_file_match_path_targets(config, "traefik_access", "discovery.relabel.application_paths_owned.output")


def owned_file_targets(config: str) -> list[tuple[str, str, str]]:
    return re.findall(
        r"""\{\s+__path__\s*=\s*"([^"]+)",\s+
        __tmp_owner_host\s*=\s*"([^"]+)",[^}]*?\bservice\s+=\s+"([^"]+)",[^}]*?\}""",
        config,
        flags=re.VERBOSE,
    )


def test_docker_file_targets_are_filtered_to_their_inventory_owner_before_discovery():
    config = render_docker_alloy()
    targets = owned_file_targets(config)

    storage_services = {
        "qbittorrent",
        "sabnzbd",
        "radarr",
        "radarr-4k",
        "sonarr",
        "sonarr-4k",
        "lidarr",
        "prowlarr",
        "whisparr",
        "bazarr",
        "recyclarr",
        "nzbhydra2",
    }
    plex_services = {"plex", "tautulli", "kometa", "imagemaid", "technitium"}
    controller_services = {"seerr", "unifi", "technitium", "traefik"}

    assert TEST_HOST_CONTEXT["services_storage_host"] == "rocky"
    assert TEST_HOST_CONTEXT["services_legacy_worker_host"] == "unraid"
    assert TEST_HOST_CONTEXT["hostvars"]["rocky"]["container_host_appdata_root"] == "/mnt/firecuda/appdata"
    assert TEST_HOST_CONTEXT["hostvars"]["unraid"]["container_host_appdata_root"] == "/mnt/user/appdata"
    assert len(targets) == 22
    assert {service for _, owner, service in targets if owner == "unraid"} == storage_services
    assert {service for _, owner, service in targets if owner == "plex"} == plex_services
    assert {service for _, owner, service in targets if owner == "mgt"} == controller_services
    assert all(path.startswith("/host/rootfs/mnt/user/appdata/") for path, owner, _ in targets if owner == "unraid")
    assert all("/mnt/firecuda/appdata" not in path for path, _, _ in targets)
    assert_owned_file_match_gates(config)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(mutate_unwired_applications, id="unwired-applications"),
        pytest.param(mutate_unwired_traefik_access, id="unwired-traefik-access"),
        pytest.param(mutate_swapped_file_match_gates, id="swapped-gated-outputs"),
    ],
)
def test_alloy_host_gate_assertion_rejects_unwired_or_misplaced_file_matchers(mutate):
    config = render_controller_alloy(shared_appdata_root=True)
    assert_owned_file_match_gates(config)
    mutated = mutate(config)
    assert mutated != config
    with pytest.raises(AssertionError):
        assert_owned_file_match_gates(mutated)
