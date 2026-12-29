import importlib.util
import socket
import struct
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
import yaml
from ansible.errors import AnsibleFilterError
from jinja2 import Environment, FileSystemLoader, StrictUndefined

REPO_ROOT = Path(__file__).resolve().parents[2]
HELPER = REPO_ROOT / "ansible/roles/podman_services/files/skynet-require-postgres"
PODMAN_FILTER_PATH = REPO_ROOT / "ansible/roles/podman_services/filter_plugins/podman_services.py"
COMMON_FILTER_PATH = REPO_ROOT / "ansible/roles/service_common/filter_plugins/service_common.py"
TEMPLATE_DIR = REPO_ROOT / "ansible/roles/podman_services/templates"

podman_spec = importlib.util.spec_from_file_location("postgres_readiness_podman", PODMAN_FILTER_PATH)
PODMAN = importlib.util.module_from_spec(podman_spec)
podman_spec.loader.exec_module(PODMAN)
common_spec = importlib.util.spec_from_file_location("postgres_readiness_common", COMMON_FILTER_PATH)
COMMON = importlib.util.module_from_spec(common_spec)
common_spec.loader.exec_module(COMMON)

PG_AUTH_OK = b"R" + struct.pack("!II", 8, 0)


def pg_error(sqlstate, message="probe"):
    payload = b"SFATAL\x00C" + sqlstate.encode("ascii") + b"\x00M" + message.encode("utf-8") + b"\x00\x00"
    return b"E" + struct.pack("!I", 4 + len(payload)) + payload


PG_ERROR = pg_error("28000")


def render_quadlet(service):
    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(PODMAN.FilterModule().filters())
    return env.get_template("container.container.j2").render(
        podman_service=service,
        podman_services_quadlet_dir="/etc/containers/systemd",
    )


def rootless_service():
    return {
        "runtime": "podman",
        "image": "ghcr.io/example/readiness:1.0",
        "deploy": {
            "type": "container",
            "hosts": "rocky",
            "execution": {
                "mode": "rootless",
                "host_user": "podman-readiness",
                "host_id": 24001,
                "userns": {"mode": "keep-id", "uid": "1000", "gid": "1000"},
            },
        },
        "named_networks": {"readiness": {"driver": "bridge", "external": False}},
    }


def test_rootless_postgres_readiness_guard_follows_storage_guards():
    cfg = rootless_service()
    cfg["volumes"] = {
        "data": {
            "type": "bind",
            "source": "/mnt/matrix/data/readiness",
            "target": "/data",
        }
    }
    cfg["deploy"]["execution"]["storage_mount"] = {
        "dataset": "matrix/data",
        "mountpoint": "/mnt/matrix/data",
    }
    startup = {"host": "192.0.2.46", "port": 5432}
    normalized = PODMAN.podman_service_normalize(
        cfg,
        "readiness",
        "/opt",
        [{"dataset": "matrix/data", "mountpoint": "/mnt/matrix/data", "path": "/mnt/matrix/data/readiness"}],
        startup,
    )
    rendered = render_quadlet(normalized)
    assert normalized["postgres_startup"] == startup
    storage_line = "ExecStartPre=/usr/local/bin/skynet-require-zfs matrix/data /mnt/matrix/data /mnt/matrix/data/readiness --bind"
    readiness_line = "ExecStartPre=/usr/local/bin/skynet-require-postgres 192.0.2.46 5432"
    assert storage_line in rendered
    assert readiness_line in rendered
    assert rendered.index(storage_line) < rendered.index(readiness_line)


def test_non_postgres_quadlet_has_no_readiness_guard():
    normalized = PODMAN.podman_service_normalize(rootless_service(), "readiness", "/opt", [], {})
    assert normalized["postgres_startup"] == {}
    assert "skynet-require-postgres" not in render_quadlet(normalized)


@pytest.mark.parametrize(
    ("startup", "message"),
    [
        ({"host": "", "port": 5432}, "host must be a non-empty string"),
        ({"host": "192.0.2.46", "port": 0}, "port must be an integer from 1 through 65535"),
        ({"host": "192.0.2.46", "port": True}, "port must be an integer"),
        ({"host": "192.0.2.46"}, "must contain exactly host and port"),
        ({"host": "192.0.2.46", "port": 5432, "extra": True}, "must contain exactly host and port"),
    ],
)
def test_postgres_readiness_target_is_validated(startup, message):
    with pytest.raises(AnsibleFilterError, match=message):
        PODMAN.podman_service_normalize(rootless_service(), "readiness", "/opt", [], startup)


def test_postgres_readiness_target_requires_rootless_execution():
    cfg = rootless_service()
    cfg["deploy"]["execution"] = {"mode": "rootful"}
    with pytest.raises(AnsibleFilterError, match="requires rootless Podman execution"):
        PODMAN.podman_service_normalize(cfg, "readiness", "/opt", [], {"host": "192.0.2.46", "port": 5432})


def test_implicit_readiness_is_restricted_to_rootless_podman():
    postgres = {"enable": True, "databases": ["app"], "host": "192.0.2.46"}
    assert PODMAN.podman_postgres_startup_target(postgres, None, None, "rootful") == {}
    assert PODMAN.podman_postgres_startup_target(postgres, None, None, "rootless") == {"host": "192.0.2.46", "port": 5432}
    cfg = {
        "runtime": "podman",
        "image": "ghcr.io/example/readiness:1.0",
        "deploy": {"type": "container", "hosts": "rocky", "execution": {"mode": "rootful"}},
    }
    rootful_target = PODMAN.podman_postgres_startup_target(postgres, None, None, "rootful")
    normalized = PODMAN.podman_service_normalize(cfg, "readiness", "/opt", [], rootful_target)
    assert normalized["postgres_startup"] == {}
    assert "skynet-require-postgres" not in render_quadlet(normalized)

    explicit_postgres = postgres | {"startup_readiness": True}
    explicit_target = PODMAN.podman_postgres_startup_target(explicit_postgres, None, None, "rootful")
    assert explicit_target == {"host": "192.0.2.46", "port": 5432}
    with pytest.raises(AnsibleFilterError, match="requires rootless Podman execution"):
        PODMAN.podman_service_normalize(cfg, "readiness", "/opt", [], explicit_target)


@pytest.mark.parametrize(
    "host",
    ["db.example.test", "192.0.2.46", "2001:db8::46", "db"],
)
def test_postgres_readiness_host_accepts_ip_and_dns_names(host):
    normalized = PODMAN.podman_service_normalize(rootless_service(), "readiness", "/opt", [], {"host": host, "port": 5432})
    assert normalized["postgres_startup"] == {"host": host, "port": 5432}
    assert f"ExecStartPre=/usr/local/bin/skynet-require-postgres {host} 5432" in render_quadlet(normalized)


@pytest.mark.parametrize(
    "host",
    ["db%h", "db$HOME", "${HOST}", "db host", "db\nhost", "-db", "db;rm", 'db"x', "db`id`"],
)
def test_postgres_readiness_host_rejects_systemd_and_expansion_unsafe_values(host):
    with pytest.raises(AnsibleFilterError, match="literal IP address or DNS hostname"):
        PODMAN.podman_service_normalize(rootless_service(), "readiness", "/opt", [], {"host": host, "port": 5432})


def test_postgres_readiness_template_escapes_specifier_and_variable_markers():
    normalized = PODMAN.podman_service_normalize(
        rootless_service(),
        "readiness",
        "/opt",
        [],
        {"host": "192.0.2.46", "port": 5432},
    )
    normalized["postgres_startup"] = {"host": "db%h$HOME", "port": 5432}
    rendered = render_quadlet(normalized)
    assert "ExecStartPre=/usr/local/bin/skynet-require-postgres db%%h$$HOME 5432" in rendered


def test_postgres_readiness_helper_install_runs_during_drift():
    from ansible_task_cases import walk_tasks

    tasks = yaml.safe_load((REPO_ROOT / "ansible/roles/podman_services/tasks/main.yml").read_text())
    install = next(
        task for task in walk_tasks(tasks) if task["name"] == "Podman services | Install the bounded PostgreSQL startup readiness verifier"
    )
    assert "podman_services_common_action in ['deploy', 'update', 'recreate', 'drift', 'bootstrap']" in install["when"]
    assert {"deploy", "update", "recreate", "drift", "bootstrap"} <= set(install["tags"])


def test_infisical_declares_readiness_through_the_managed_postgres_provider():
    defaults = yaml.safe_load((REPO_ROOT / "ansible/roles/infisical/defaults/main.yml").read_text())
    service = next(item for item in defaults["infisical_podman_services"] if item["name"] == "{{ infisical_name }}")
    postgres = service["postgres"]
    assert postgres["enable"] is False
    assert postgres["startup_readiness"] is True
    assert "infisical_postgres_host" in postgres["host"]
    assert "infisical_postgres_port" in postgres["port"]
    target = PODMAN.podman_postgres_startup_target(
        {"enable": False, "startup_readiness": True, "host": "192.0.2.46", "port": 5432},
        None,
        None,
        "rootless",
    )
    normalized = PODMAN.podman_service_normalize(
        {
            "runtime": "podman",
            "image": "docker.io/infisical/infisical:test",
            "named_networks": {"infisical": {"driver": "bridge", "external": False}},
            "deploy": {
                "type": "container",
                "hosts": "rocky",
                "execution": {"mode": "rootless", "host_user": "podman-infisical"},
            },
        },
        "infisical",
        "/opt",
        [],
        target,
    )
    assert "ExecStartPre=/usr/local/bin/skynet-require-postgres 192.0.2.46 5432" in render_quadlet(normalized)


@contextmanager
def tcp_server(handler, *, delay=0.0, prelistener=None):
    listener = prelistener or socket.socket()
    if prelistener is None:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
    listener.settimeout(0.1)
    stop = threading.Event()

    def serve():
        if delay:
            time.sleep(delay)
        listener.listen(8)
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with connection, suppress(OSError):
                handler(connection)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        thread.join(2)
        listener.close()


def run_guard(port, timeout):
    return subprocess.run(
        [sys.executable, str(HELPER), "127.0.0.1", str(port), str(timeout)],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def read_startup_and_reply(response=None, *, close_without_reply=False):
    def handler(connection):
        connection.settimeout(1)
        connection.recv(4096)
        if close_without_reply:
            return
        if response:
            connection.sendall(response)

    return handler


@pytest.mark.integration
def test_postgres_guard_accepts_normal_provider_startup():
    with tcp_server(read_startup_and_reply(PG_AUTH_OK)) as port:
        result = run_guard(port, 2)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


@pytest.mark.integration
def test_postgres_guard_accepts_actual_postgresql_error_response():
    with tcp_server(read_startup_and_reply(PG_ERROR)) as port:
        result = run_guard(port, 2)
    assert result.returncode == 0, result.stderr


@pytest.mark.integration
@pytest.mark.parametrize(
    "sqlstate",
    ["57P03", "57P01", "57P02", "53300", "53100", "53200", "08006", "58000"],
)
def test_postgres_guard_rejects_not_ready_backend_error_responses(sqlstate):
    with tcp_server(read_startup_and_reply(pg_error(sqlstate, "the database system is not accepting connections"))) as port:
        result = run_guard(port, 0.6)
    assert result.returncode == 1
    assert f"SQLSTATE {sqlstate}" in result.stderr


@pytest.mark.integration
def test_postgres_guard_waits_through_57p03_until_backend_is_ready():
    attempts = {"count": 0}

    def handler(connection):
        connection.settimeout(1)
        connection.recv(4096)
        attempts["count"] += 1
        if attempts["count"] <= 2:
            connection.sendall(pg_error("57P03", "the database system is starting up"))
            return
        connection.sendall(PG_ERROR)

    with tcp_server(handler) as port:
        started = time.monotonic()
        result = run_guard(port, 3)
        elapsed = time.monotonic() - started
    assert result.returncode == 0, result.stderr
    assert attempts["count"] == 3
    assert elapsed >= 0.2


@pytest.mark.integration
def test_postgres_guard_rejects_error_response_without_valid_sqlstate():
    payload = b"SFATAL\x00Mprobe\x00\x00"
    response = b"E" + struct.pack("!I", 4 + len(payload)) + payload
    with tcp_server(read_startup_and_reply(response)) as port:
        result = run_guard(port, 0.6)
    assert result.returncode == 1
    assert "did not contain a valid SQLSTATE" in result.stderr


@pytest.mark.integration
def test_postgres_guard_rejects_tcp_listener_without_a_postgresql_response():
    with tcp_server(read_startup_and_reply(close_without_reply=True)) as port:
        result = run_guard(port, 0.6)
    assert result.returncode == 1
    assert "did not become ready" in result.stderr


@pytest.mark.integration
def test_postgres_guard_rejects_non_postgresql_protocol_response():
    with tcp_server(read_startup_and_reply(b"HTTP/1.1 200 OK\r\n\r\n")) as port:
        result = run_guard(port, 0.6)
    assert result.returncode == 1
    assert "did not become ready" in result.stderr


@pytest.mark.integration
def test_postgres_guard_enforces_absolute_deadline_on_trickling_response():
    def handler(connection):
        connection.settimeout(1)
        connection.recv(4096)
        for byte in PG_AUTH_OK:
            connection.sendall(bytes([byte]))
            time.sleep(0.15)

    with tcp_server(handler) as port:
        started = time.monotonic()
        result = run_guard(port, 0.6)
        elapsed = time.monotonic() - started
    assert result.returncode == 1
    assert "did not become ready" in result.stderr
    assert 0.5 <= elapsed < 2.5


@pytest.mark.integration
def test_postgres_guard_waits_for_delayed_provider_startup():
    delayed = socket.socket()
    delayed.bind(("127.0.0.1", 0))
    with tcp_server(read_startup_and_reply(PG_AUTH_OK), delay=0.4, prelistener=delayed) as port:
        started = time.monotonic()
        result = run_guard(port, 3)
        elapsed = time.monotonic() - started
    assert result.returncode == 0, result.stderr
    assert elapsed >= 0.35


@pytest.mark.integration
def test_postgres_guard_recovers_after_early_non_postgresql_attempts():
    attempts = {"count": 0}

    def handler(connection):
        connection.settimeout(1)
        connection.recv(4096)
        attempts["count"] += 1
        if attempts["count"] <= 2:
            return
        connection.sendall(PG_AUTH_OK)

    with tcp_server(handler) as port:
        result = run_guard(port, 3)
    assert result.returncode == 0, result.stderr
    assert attempts["count"] == 3


@pytest.mark.integration
def test_postgres_guard_bounds_unavailable_provider_retry():
    unavailable = socket.socket()
    unavailable.bind(("127.0.0.1", 0))
    port = unavailable.getsockname()[1]
    unavailable.close()
    started = time.monotonic()
    result = run_guard(port, 0.5)
    elapsed = time.monotonic() - started
    assert result.returncode == 1
    assert 0.4 <= elapsed < 3
    assert f"127.0.0.1:{port}" in result.stderr
    assert "did not become ready" in result.stderr
