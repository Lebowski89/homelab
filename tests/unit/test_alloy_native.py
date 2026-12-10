import json
import runpy
import subprocess
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from ansible.errors import AnsibleFilterError
from jinja2 import Environment, StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE_DIR = REPO_ROOT / "ansible/roles/native_services"
PLAYBOOK_PATH = REPO_ROOT / "ansible/playbook.yml"
SKYNET_TEMPLATE_PATH = REPO_ROOT / "ansible/roles/workstation/templates/skynet.j2"


def task_using(tasks, module):
    return next(task for task in tasks if module in task)


def test_native_alloy_configuration_and_service_permissions_are_safe():
    tasks = yaml.safe_load((ROLE_DIR / "tasks/alloy.yml").read_text())
    handlers = yaml.safe_load((ROLE_DIR / "handlers/alloy.yml").read_text())
    render = task_using(tasks, "ansible.builtin.template")
    service = task_using(tasks, "ansible.builtin.systemd_service")

    assert render["ansible.builtin.template"] == {
        "src": "alloy/config.alloy.j2",
        "dest": "{{ alloy_native_config_path }}",
        "owner": "root",
        "group": "{{ alloy_native_group }}",
        "mode": "0640",
        "validate": "/usr/bin/alloy validate %s",
    }
    assert service["ansible.builtin.systemd_service"]["enabled"] is True
    assert service["ansible.builtin.systemd_service"]["state"] == "started"
    assert task_using(handlers, "ansible.builtin.systemd_service")["ansible.builtin.systemd_service"] == {
        "name": "{{ alloy_native_service_name }}",
        "state": "restarted",
    }


def test_independent_journal_probe_observes_other_units_and_keeps_last_good_sample(tmp_path, monkeypatch):
    probe_path = REPO_ROOT / "ansible/roles/system/files/skynet-alloy-journal-probe.py"
    main = runpy.run_path(probe_path)["main"]
    output = tmp_path / "alloy_journal_probe.prom"
    unit = "skynet-alloy-journal-probe.service"
    monkeypatch.setitem(main.__globals__, "OUTPUT", output)
    excluded = [
        {"UNIT": unit, "MESSAGE": "probe service started"},
        {"_SYSTEMD_UNIT": unit, "MESSAGE": "probe service output"},
        {"OBJECT_SYSTEMD_UNIT": "skynet-alloy-journal-probe.timer", "MESSAGE": "probe timer started"},
        {"CONTAINER_NAME": "jdownloader2", "MESSAGE": "filtered container log"},
        {"CONTAINER_NAME": "mullvad-browser", "MESSAGE": "filtered container log"},
        {"_SYSTEMD_UNIT": "example.service"},
    ]
    activity = []
    status = 0
    suffix = b""
    errors = [{"MESSAGE": "failed to read journal entry"}, {"MESSAGE": "unrelated notice"}]
    journal = MagicMock()
    journal.__enter__.return_value = journal
    journal.wait.side_effect = lambda: status

    def start_journal(command, *, stdout):
        assert {"--since=-5min", "--reverse", "--no-tail"} <= set(command)
        assert stdout == subprocess.PIPE
        data = b"".join(json.dumps(entry).encode() + b"\n" for entry in activity) + suffix
        journal.stdout = BytesIO(data)
        journal.poll.side_effect = lambda: None if journal.stdout.tell() < len(data) else status
        return journal

    def query(*args):
        assert "--unit=alloy.service" in args
        return [json.dumps(entry) for entry in errors]

    monkeypatch.setattr(subprocess, "Popen", start_journal)
    monkeypatch.setitem(main.__globals__, "query", query)
    main()
    assert "skynet_alloy_journal_recent_activity 0\n" in output.read_text()

    activity[:] = excluded
    main()
    assert "skynet_alloy_journal_recent_activity 0\n" in output.read_text()

    activity[:] = excluded * 12
    activity.append({"_SYSTEMD_UNIT": "example.service", "MESSAGE": "forwardable journal entry"})
    suffix = b"intentionally unread data"
    main()
    valid_sample = output.read_text()
    assert "skynet_alloy_journal_recent_activity 1\n" in valid_sample
    assert "skynet_alloy_journal_recent_read_errors 1\n" in valid_sample
    assert not any(message in valid_sample for message in ("failed to read", "unrelated notice", "forwardable journal entry"))
    journal.kill.assert_called_once()

    activity[:] = excluded
    suffix = b""
    status = -9
    with pytest.raises(subprocess.CalledProcessError) as failure:
        main()
    assert failure.value.returncode == -9
    assert output.read_text() == valid_sample

    status = 0
    suffix = b'{"MESSAGE":'
    with pytest.raises(RuntimeError, match="Incomplete journal activity record"):
        main()
    assert output.read_text() == valid_sample


@pytest.mark.integration  # The Ansible templating import runs a system library lookup.
def test_native_alloy_optional_prometheus_url_keeps_other_validation():
    normalize = runpy.run_path(ROLE_DIR / "filter_plugins/native_services.py")["native_services_normalize"]
    alloy = yaml.safe_load((REPO_ROOT / "ansible/group_vars/all/services/alloy.yml").read_text())
    native = alloy["alloy"]["targets"]["native"]["native"]
    config = native["config"]

    config.pop("prometheus_url")
    config.pop("application_logs")
    assert "prometheus_url" not in normalize(native)
    for endpoint in ("", "https://prometheus.example.test/api/v1/write"):
        config["prometheus_url"] = endpoint
        assert normalize(native)["prometheus_url"] == endpoint
    for endpoint in (
        None,
        False,
        "http://prometheus.example.test/api/v1/write",
        "https://@prometheus.example.test/api/v1/write",
        "https://prometheus.example.test/api/v1/write?source=fixture",
        "https://prometheus.example.test/api/v1/write#fragment",
    ):
        config["prometheus_url"] = endpoint
        with pytest.raises(AnsibleFilterError, match=r"native.config.prometheus_url"):
            normalize(native)
    config.update(prometheus_url="", service_name="")
    with pytest.raises(AnsibleFilterError, match=r"native.config.service_name"):
        normalize(native)

    config["service_name"] = "alloy"
    config["application_logs"] = {
        "plex": "/opt/plex/Library/Application Support/Plex Media Server/Logs/Plex Media Server.log",
        "technitium": "/opt/technitium-recovery/logs/*.log",
    }
    assert normalize(native)["application_logs"] == config["application_logs"]
    for logs in ({"plex": "/opt/plex/*.log"}, {"plex": "/opt/plex/../other.log"}, {"mullvad-browser": "/opt/browser/output.log"}):
        config["application_logs"] = logs
        with pytest.raises(AnsibleFilterError, match=r"native.config.application_logs"):
            normalize(native)


def test_native_alloy_collects_journal_without_podman_socket_or_root_service_override():
    config = (ROLE_DIR / "templates/alloy/config.alloy.j2").read_text()
    defaults = {
        "alloy_native_" + key: value
        for key, value in yaml.safe_load((REPO_ROOT / "ansible/group_vars/all/services/alloy.yml").read_text())["alloy"]["targets"][
            "native"
        ]["native"]["config"].items()
    }

    assert 'loki.source.journal "system"' in config
    assert 'max_age       = "24h"' in config
    assert "host   = constants.hostname" in config
    assert 'source = "journal"' in config
    assert 'runtime = "podman"' not in config
    assert 'discovery.relabel "journal" {' in config
    assert "targets = []" in config
    for source, target in (
        ("__journal__systemd_unit", "unit"),
        ("__journal__systemd_user_unit", "user_unit"),
        ("__journal_syslog_identifier", "syslog_identifier"),
        ("__journal_priority_keyword", "priority"),
        ("__journal_container_name", "container"),
    ):
        assert f'source_labels = ["{source}"]\n    target_label  = "{target}"' in config
    assert defaults["alloy_native_loki_url"].endswith("/loki/api/v1/push")
    assert "loki.{{ services_internal_zone }}:{{ services_private_https_port }}" in defaults["alloy_native_loki_url"]
    assert "podman.sock" not in config
    assert "/run/user/" not in config
    assert "User=root" not in (ROLE_DIR / "tasks/alloy.yml").read_text()


def test_native_alloy_keeps_privacy_stack_visibility_to_systemd_lifecycle():
    tasks_text = (ROLE_DIR / "tasks/alloy.yml").read_text()
    defaults = {
        "alloy_native_" + key: value
        for key, value in yaml.safe_load((REPO_ROOT / "ansible/group_vars/all/services/alloy.yml").read_text())["alloy"]["targets"][
            "native"
        ]["native"]["config"].items()
    }
    config = (ROLE_DIR / "templates/alloy/config.alloy.j2").read_text()
    services_dir = REPO_ROOT / "ansible/group_vars/all/services"
    privacy_services = {}
    for path in services_dir.glob("*.yml"):
        for key, service in yaml.safe_load(path.read_text()).items():
            if "gluetun_stack" in service.get("tags", []):
                privacy_services[key] = service

    assert set(privacy_services) == {"gluetun", "jdownloader2", "mullvad_browser"}
    assert {service["name"] for service in privacy_services.values()} == {
        "gluetun",
        "jdownloader2",
        "mullvad-browser",
    }
    assert defaults["alloy_native_packages"] == ["alloy"]
    assert not any(key.startswith("alloy_native_jdownloader") for key in defaults)
    assert "JDownloader" not in tasks_text
    assert "ansible.posix.acl" not in tasks_text
    assert 'loki.source.journal "system"' in config
    assert "forward_to    = [loki.write.default.receiver]" in config
    assert 'source_labels = ["__journal_container_name"]' in config
    assert 'regex         = "jdownloader2|mullvad-browser"' in config
    assert 'action        = "drop"' in config
    template = Environment(undefined=StrictUndefined).from_string(config)
    log_paths = NativeEnvironment(undefined=StrictUndefined).from_string(defaults["alloy_native_application_logs"])
    journal_only = template.render(
        alloy_native_loki_url="https://loki.example.test/loki/api/v1/push",
        alloy_native_application_logs=log_paths.render(inventory_hostname="mgt", services_plex_host="plex"),
    )
    assert "prometheus." not in journal_only
    assert "loki.process" not in journal_only
    assert "local.file_match" not in journal_only
    assert "loki.source.file" not in journal_only
    monitored = template.render(
        alloy_native_loki_url="https://loki.example.test/loki/api/v1/push",
        alloy_native_prometheus_url="https://prometheus.example.test/api/v1/write",
        inventory_hostname="edge-inventory",
        ansible_facts={"hostname": "edge-os"},
    )
    assert 'prometheus.scrape "native_metrics"' in monitored
    assert '"127.0.0.1:12345"' in monitored
    assert 'instance    = "edge-inventory",' in monitored
    assert "host   = constants.hostname" in monitored
    assert "https://prometheus.example.test/api/v1/write" in monitored
    assert "insecure_skip_verify" not in monitored
    assert "output.log" not in config
    media = template.render(
        alloy_native_loki_url="https://loki.example.test/loki/api/v1/push",
        alloy_native_application_logs=log_paths.render(
            inventory_hostname="plex", services_plex_host="plex", container_host_appdata_root="/opt"
        ),
        inventory_hostname="plex",
    )
    assert 'loki.source.file "applications"' in media
    assert '"/opt/plex/Library/Application Support/Plex Media Server/Logs/Plex Media Server.log"' in media
    assert 'host     = "plex"' in media
    assert 'service  = "plex"' in media
    assert 'source   = "file"' in media
    assert "tail_from_end           = true" in media

    forbidden_observability_keys = {
        "alloy",
        "loki",
        "metrics",
        "prometheus",
        "telemetry",
        "traefik",
    }
    for service in privacy_services.values():
        assert forbidden_observability_keys.isdisjoint(service)

    jdownloader = privacy_services["jdownloader2"]
    assert jdownloader["volumes"]["config"] == {
        "type": "bind",
        "source": "{{ hostvars['blacktop'].container_host_appdata_root }}/jdownloader-2",
        "target": "/config",
        "read_only": False,
    }


def test_skynet_exposes_explicit_alloy_native_target_without_global_rollout():
    wrapper = SKYNET_TEMPLATE_PATH.read_text()

    for action in ("deploy", "install", "run", "update", "remove", "recreate"):
        assert f"alloy-native:{action}" in wrapper
    assert 'echo "deploy,alloy_native"' in wrapper
    assert "  alloy-native:" in wrapper
    assert "skynet check alloy-native" in wrapper
