"""Normalize canonical service declarations for Podman Quadlet tasks.

The Podman role uses these filters to validate portable Docker-shaped service
fields, render safe environment values, evaluate image drift and secret
replacement, and produce the internal structure consumed by Quadlet templates.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import posixpath
import re
import shlex
from collections.abc import Iterable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from ansible.errors import AnsibleFilterError

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESOURCE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SHM_SIZE_RE = re.compile(r"^[1-9][0-9]*(?:b|[kmgtpe](?:i?b)?)?$", re.IGNORECASE)
_USER_RE = re.compile(r"^[0-9]+:[0-9]+$")
_HOST_USER_RE = re.compile(r"^podman-[a-z0-9](?:[a-z0-9_-]{0,23}[a-z0-9])?\Z")
_VALID_NETWORK_DRIVERS = {"bridge", "ipvlan", "macvlan"}
_VALID_PROTOCOLS = {"tcp", "udp"}
_VALID_SECRET_UPDATE_POLICIES = {"preserve", "reconcile"}
_VALID_VOLUME_TYPES = {"bind", "tmpfs", "volume"}
_VALID_LOG_DRIVERS = {"journald"}

# Effective service fields accepted by the Podman adapter are grouped by the
# component that owns their behavior. Keep this boundary explicit: accepting a
# field here means a production path consumes or validates it.
_CATALOG_METADATA_FIELDS = frozenset({"enabled", "runtime", "tags"})
_PODMAN_SERVICE_FIELDS = frozenset(
    {
        "cap_add",
        "cap_drop",
        "command",
        "cgroup",
        "deploy",
        "description",
        "devices",
        "env_file",
        "healthcheck",
        "host_listeners",
        "hostname",
        "image",
        "log_driver",
        "name",
        "named_networks",
        "network_mode",
        "no_new_privileges",
        "pids_limit",
        "ports",
        "read_only",
        "runtime_options",
        "secrets",
        "shm_size",
        "systemd",
        "sysctls",
        "tmpfs",
        "notify_healthy",
        "user",
        "volumes",
    }
)
_SERVICE_COMMON_FIELDS = frozenset(
    {"copies", "environment", "firewall", "infisical", "operational_requirements", "paths", "postgres", "templates", "traefik"}
)
_SERVICE_PREPARE_FIELDS = frozenset({"application_prepare", "paths_vault", "prep", "settings"})
_SUPPORTED_TOP_LEVEL_FIELDS = _CATALOG_METADATA_FIELDS | _PODMAN_SERVICE_FIELDS | _SERVICE_COMMON_FIELDS | _SERVICE_PREPARE_FIELDS


_SERVICE_COMMON_SPEC = importlib.util.spec_from_file_location(
    "podman_services_service_common",
    Path(__file__).resolve().parents[2] / "service_common/filter_plugins/service_common.py",
)
assert _SERVICE_COMMON_SPEC is not None and _SERVICE_COMMON_SPEC.loader is not None
_SERVICE_COMMON = importlib.util.module_from_spec(_SERVICE_COMMON_SPEC)
_SERVICE_COMMON_SPEC.loader.exec_module(_SERVICE_COMMON)


def podman_postgres_startup_target(
    postgres: Any,
    controller_host: Any,
    inventory_hosts: Any,
    execution_mode: str = "rootful",
) -> dict[str, Any]:
    """Resolve the service-owned PostgreSQL startup target for Podman units.

    Independent bootstrap role paths load the Podman role before the common
    role; bridging the common filter keeps PostgreSQL declaration validation in
    its canonical owner while remaining available during Podman normalization.
    Implicit startup readiness applies only to rootless Podman execution; a
    rootful service can still request an explicit target for validation, which
    the adapter rejects as unsupported.
    """
    if execution_mode not in {"rootful", "rootless"}:
        raise AnsibleFilterError("podman_postgres_startup_target execution_mode must be rootful or rootless")
    return _SERVICE_COMMON.service_common_postgres_startup_target(
        postgres,
        controller_host,
        inventory_hosts,
        implicit_startup_readiness=execution_mode == "rootless",
    )


def podman_env_file_key(value: Any) -> str:
    """Validate and return one Podman environment-file key.

    Args:
        value: Candidate key.

    Returns:
        The unchanged key when it matches shell-style environment identifier
        syntax.

    Raises:
        AnsibleFilterError: If the value is not a string or contains invalid
            identifier characters.
    """
    if not isinstance(value, str) or not _ENV_KEY_RE.fullmatch(value):
        raise AnsibleFilterError(f"Podman env-file key must match {_ENV_KEY_RE.pattern}; got {value!r}")
    return value


def podman_quadlet_argv(value: Any) -> str:
    """Serialize literal argv through Quadlet parsing and systemd ExecStart.

    Quadlet unquotes C escapes then re-quotes the generated ExecStart; systemd
    still expands dollars and specifiers there. Escape those exactly once.
    Shell evaluation is possible only through an explicitly declared shell.
    """
    if not isinstance(value, list) or not value or any(not isinstance(arg, str) for arg in value):
        raise AnsibleFilterError("command must be a non-empty argv list of strings; declare sh, -c explicitly for shell execution")
    if any(not arg or any(ord(char) < 32 or ord(char) == 127 for char in arg) for arg in value):
        raise AnsibleFilterError("command argv must have a non-empty executable and no control characters")
    return " ".join(json.dumps(arg.replace("$", "$$").replace("%", "%%"), ensure_ascii=False) for arg in value)


def podman_dotenv(value: Any) -> dict[str, str]:
    """Parse the repository's single-line dotenv subset without evaluation.

    Values are literal: dollars, percent signs and shell substitutions are never
    expanded. Delimiter quotes are removed, escaped quotes/backslashes are
    decoded in quoted values, and whitespace-delimited inline comments are
    stripped. Unsupported export, unset, multiline and escape forms fail closed.
    Error messages contain line numbers only, never the input or its values.
    """
    if not isinstance(value, str) or "\0" in value:
        raise AnsibleFilterError("dotenv must be NUL-free text")
    result = {}
    for number, raw in enumerate(value.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
        if match is None:
            raise AnsibleFilterError(f"Unsupported dotenv assignment on line {number}")
        key, text = match.groups()
        if text.startswith(("'", '"')):
            quote = text[0]
            chars = []
            index = 1
            while index < len(text) and text[index] != quote:
                char = text[index]
                if char == "\\":
                    index += 1
                    if index >= len(text) or text[index] not in (quote, "\\", "$"):
                        raise AnsibleFilterError(f"Unsupported dotenv escape on line {number}")
                    char = text[index]
                chars.append(char)
                index += 1
            if index >= len(text) or (text[index + 1 :].strip() and not text[index + 1 :].lstrip().startswith("#")):
                raise AnsibleFilterError(f"Unsupported dotenv quoting on line {number}")
            text = "".join(chars)
        else:
            text = re.split(r"\s+#", text, maxsplit=1)[0].rstrip()
            if text.endswith("\\"):
                raise AnsibleFilterError(f"Unsupported dotenv continuation on line {number}")
        result[key] = podman_env_file_value(text)
    return result


def _env_files(value: Any, *, name: str) -> list[str]:
    if not isinstance(value, list):
        raise AnsibleFilterError(f"{name} must be an ordered list of absolute file paths")
    for path in value:
        if not isinstance(path, str) or not path.startswith("/") or posixpath.normpath(path) != path or any(c in path for c in "\r\n\0"):
            raise AnsibleFilterError(f"{name} must contain normalized absolute file paths")
    return list(value)


def _standalone_tmpfs(value: Any, *, name: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise AnsibleFilterError(f"{name} must be a list")
    result = []
    for declaration in value:
        if not isinstance(declaration, str):
            raise AnsibleFilterError(f"{name} declarations must be strings")
        target, _, options = declaration.partition(":")
        if not re.fullmatch(r"/[A-Za-z0-9_./-]+", target) or posixpath.normpath(target) != target:
            raise AnsibleFilterError(f"{name} targets must be normalized absolute paths")
        option_list = options.split(",") if options else []
        for option in option_list:
            if option in {"exec", "noexec", "nosuid", "nodev", "rw", "ro"}:
                continue
            if re.fullmatch(r"size=[1-9][0-9]*[kKmMgG]?", option) or re.fullmatch(r"mode=0?[0-7]{3,4}", option):
                continue
            raise AnsibleFilterError(f"{name} contains an unsupported tmpfs option")
        result.append({"target": target, "options": option_list})
    return result


def podman_env_file_value(value: Any) -> str:
    """Serialize one scalar for a Podman environment file.

    Args:
        value: String, integer, boolean, or ``None``. ``None`` intentionally
            represents an empty value.

    Returns:
        Text suitable for the value portion of an environment-file assignment;
        booleans use lowercase ``true`` or ``false``.

    Raises:
        AnsibleFilterError: If the value is structured or a string contains a
            carriage return, line feed, or NUL byte.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if not isinstance(value, str):
        raise AnsibleFilterError(
            "Podman env-file values must be strings, integers, booleans, or null; serialize structured values explicitly in YAML"
        )
    if any(character in value for character in ("\r", "\n", "\0")):
        raise AnsibleFilterError("Podman env-file values must not contain carriage returns, line feeds, or NUL bytes")
    return value


def _secret_update_policy(secret: Mapping[str, Any], *, name: str) -> str:
    update_policy = secret.get("update_policy", "preserve")
    if not isinstance(update_policy, str) or update_policy not in _VALID_SECRET_UPDATE_POLICIES:
        raise AnsibleFilterError(f'{name}.update_policy must be exactly "preserve" or "reconcile"')
    return update_policy


def podman_secret_policy(secret: Mapping[str, Any], state: str) -> dict[str, bool]:
    """Derive Podman secret module flags for the requested service action.

    Args:
        secret: Normalized declaration containing the canonical
            ``update_policy`` field.
        state: Service action. Reconciliation is active only for ``update``
            and ``recreate``; other actions preserve an existing secret.

    Returns:
        A mapping with complementary ``force`` and ``skip_existing`` flags.

    Raises:
        AnsibleFilterError: If ``secret`` is not a mapping, the update policy is
            invalid, or the action is unsupported.

    Note:
        The declaration is not mutated.
    """
    if not isinstance(secret, Mapping):
        raise AnsibleFilterError("secret must be a mapping")
    update_policy = _secret_update_policy(secret, name="secret")
    if state not in {"deploy", "bootstrap", "update", "recreate", "remove"}:
        raise AnsibleFilterError("state must be deploy, bootstrap, update, recreate, or remove")
    reconcile = update_policy == "reconcile" and state in {"update", "recreate"}
    return {"force": reconcile, "skip_existing": not reconcile}


def podman_secret_declarations(value: Any) -> list[dict[str, Any]]:
    """Normalize runtime-neutral secret declarations for Podman materialization.

    Args:
        value: ``None``, a list of declarations, or a named mapping whose values
            are declarations.

    Returns:
        Copied declaration dictionaries containing validated ``name``, ``var``,
        absolute ``target``, and canonical ``update_policy`` values, plus
        optional numeric UID/GID strings and a quoted four-digit octal mode.

    Raises:
        AnsibleFilterError: If collection/declaration shapes, names, variables,
            targets, update policies, IDs, modes, or fields are invalid.

    Note:
        The input declarations are not mutated.
    """
    declarations = _as_items(value, name="podman secret declarations")
    result: list[dict[str, Any]] = []
    for index, declaration_value in enumerate(declarations):
        item_name = f"podman secret declarations[{index}]"
        declaration = _as_mapping(declaration_value, name=item_name)
        if "runtime_options" in declaration:
            raise AnsibleFilterError(f"{item_name}.runtime_options is deprecated; use secret.update_policy")
        unsupported = set(declaration) - {"name", "var", "target", "uid", "gid", "mode", "update_policy", "origins"}
        if unsupported:
            raise AnsibleFilterError(f"{item_name} contains unsupported fields: {', '.join(sorted(unsupported))}")
        secret = {
            "name": _resource_name(declaration.get("name"), name=f"{item_name}.name"),
            "var": _nonempty_string(declaration.get("var"), name=f"{item_name}.var"),
            "target": _nonempty_string(declaration.get("target"), name=f"{item_name}.target"),
        }
        if not posixpath.isabs(secret["target"]):
            raise AnsibleFilterError(f"{item_name}.target must be an absolute path")
        secret["update_policy"] = _secret_update_policy(declaration, name=item_name)
        for field in ("uid", "gid"):
            if field in declaration:
                secret[field] = _numeric_id(declaration[field], name=f"{item_name}.{field}")
        if "mode" in declaration:
            mode = declaration["mode"]
            if not isinstance(mode, str) or not re.fullmatch(r"0[0-7]{3}", mode):
                raise AnsibleFilterError(f'{item_name}.mode must be a quoted four-digit octal mode such as "0400"')
            secret["mode"] = mode
        result.append(secret)
    return result


def podman_image_reference_drift(current: Mapping[str, Any], desired: str) -> dict[str, Any]:
    """Compare inspected and desired Podman image references.

    Args:
        current: Command-style result mapping containing ``rc`` and ``stdout``.
        desired: Exact image reference expected by the Quadlet.

    Returns:
        A mapping with ``drift``, ``missing``, and a human-readable ``message``.
        A nonzero inspection return code is classified as missing; unequal
        stdout is drift but not missing.

    Raises:
        AttributeError: If ``current`` does not provide mapping-style ``get``.
        TypeError: If ``current.rc`` has an incompatible type.
        ValueError: If ``current.rc`` cannot be converted to an integer.

    Note:
        The command result is not mutated.
    """
    rc = int(current.get("rc", 1))
    stdout = str(current.get("stdout", "")).strip()
    if rc != 0:
        return {"drift": True, "missing": True, "message": f"Podman image reference drift: inspect failed; desired={desired}"}
    if stdout != desired:
        return {"drift": True, "missing": False, "message": f"Podman image reference drift: desired={desired}, current={stdout}"}
    return {"drift": False, "missing": False, "message": f"No Podman image reference drift detected; desired={desired}"}


def _as_mapping(value: Any, *, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise AnsibleFilterError(f"{name} must be a mapping")
    return deepcopy(dict(value))


def _as_items(value: Any, *, name: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        raise AnsibleFilterError(f"{name} must be a list or mapping, not a string")
    if isinstance(value, Mapping):
        return list(value.values())
    if isinstance(value, Iterable):
        return list(value)
    raise AnsibleFilterError(f"{name} must be a list or mapping")


def _as_bool(value: Any, *, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in {0, 1}:
            return bool(value)
        raise AnsibleFilterError(f"{name} must be boolean-like true/false or integer 0/1, got {value!r}")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "on", "1"}:
            return True
        if normalized in {"false", "no", "off", "0"}:
            return False
    raise AnsibleFilterError(f"{name} must be boolean-like true/false or integer 0/1, got {value!r}")


def _integer(value: Any, *, name: str) -> int:
    if isinstance(value, bool):
        raise AnsibleFilterError(f"{name} must be an integer, not a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value.strip())
    raise AnsibleFilterError(f"{name} must be an integer, got {value!r}")


def _nonempty_string(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnsibleFilterError(f"{name} must be a non-empty string")
    return value.strip()


def _resource_name(value: Any, *, name: str) -> str:
    result = _nonempty_string(value, name=name)
    if not _RESOURCE_NAME_RE.fullmatch(result):
        raise AnsibleFilterError(f"{name} must be a valid Quadlet resource name matching {_RESOURCE_NAME_RE.pattern}; got {value!r}")
    return result


def _numeric_id(value: Any, *, name: str) -> str:
    text = str(value).strip()
    if not text.isdigit():
        raise AnsibleFilterError(f"{name} must be a numeric, non-negative container ID")
    return text


def _canonical_user(value: Any, *, name: str) -> tuple[str, str]:
    if not isinstance(value, str) or not _USER_RE.fullmatch(value):
        raise AnsibleFilterError(f"{name} must contain exactly two numeric, non-negative IDs separated by a colon")
    uid, gid = value.split(":")
    return uid, gid


def _validate_top_level_fields(value: Mapping[Any, Any], *, name: str) -> None:
    unsupported = sorted(str(field) for field in value if field not in _SUPPORTED_TOP_LEVEL_FIELDS)
    if unsupported:
        raise AnsibleFilterError(f"{name} contains unsupported top-level fields for Podman: {', '.join(unsupported)}")


def _image(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnsibleFilterError(f"{name} must be an exact, non-latest image tag")
    image = value.strip()
    final_component = image.rsplit("/", 1)[-1]
    if ":" not in final_component:
        raise AnsibleFilterError(f"{name} must be an exact, non-latest image tag")
    repository, tag = final_component.rsplit(":", 1)
    if not repository or not tag or tag == "latest":
        raise AnsibleFilterError(f"{name} must be an exact, non-latest image tag")
    return image


def _log_driver(value: Any, *, name: str) -> str:
    driver = _nonempty_string(value, name=name).lower()
    if driver not in _VALID_LOG_DRIVERS:
        raise AnsibleFilterError(f"{name} must be one of {sorted(_VALID_LOG_DRIVERS)}")
    return driver


def _environment(value: Any, *, name: str) -> dict[str, Any]:
    environment = _as_mapping(value, name=name)
    for key, item in environment.items():
        try:
            podman_env_file_key(key)
            if not isinstance(item, Mapping):
                podman_env_file_value(item)
        except AnsibleFilterError as error:
            raise AnsibleFilterError(f"{name}.{key}: {error}") from error
    return environment


def _ports(value: Any, *, name: str) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for index, port in enumerate(_as_items(value, name=name)):
        item_name = f"{name}[{index}]"
        if not isinstance(port, Mapping):
            raise AnsibleFilterError(f"{item_name} must be a mapping")
        supported_fields = {"published", "target", "protocol", "host_ip", "exposure", "callers", "ingress"}
        for field in port:
            if field not in supported_fields:
                raise AnsibleFilterError(f"{item_name}.{field} is not supported by Podman Quadlets in this phase")
        if "published" not in port or "target" not in port:
            raise AnsibleFilterError(f"{item_name} must include both 'published' and 'target'")
        host_port = _integer(port["published"], name=f"{item_name}.published")
        container_port = _integer(port["target"], name=f"{item_name}.target")
        if not 1 <= host_port <= 65535:
            raise AnsibleFilterError(f"{item_name}.published must be between 1 and 65535")
        if not 1 <= container_port <= 65535:
            raise AnsibleFilterError(f"{item_name}.target must be between 1 and 65535")
        protocol = str(port.get("protocol", "tcp")).strip().lower()
        if protocol not in _VALID_PROTOCOLS:
            raise AnsibleFilterError(f"{item_name}.protocol must be one of {sorted(_VALID_PROTOCOLS)}")
        result: dict[str, Any] = {"host": host_port, "container": container_port, "protocol": protocol}
        if "host_ip" in port:
            host_ip = _nonempty_string(port["host_ip"], name=f"{item_name}.host_ip")
            try:
                address = ipaddress.ip_address(host_ip)
            except ValueError as error:
                raise AnsibleFilterError(f"{item_name}.host_ip must be a valid IPv4 address") from error
            if address.version != 4:
                raise AnsibleFilterError(f"{item_name}.host_ip must be IPv4 for this compatibility phase")
            result["host_ip"] = str(address)
        # Semantic aliases (for example receiver/backend) share one binding.
        if result not in normalized:
            normalized.append(result)
    return normalized


def _paths(value: Any, *, name: str, guarded_appdata: str) -> list[dict[str, Any]]:
    if isinstance(value, (str, Mapping)) or not isinstance(value, Iterable):
        raise AnsibleFilterError(f"{name} must be a list of path mappings")
    normalized: list[dict[str, Any]] = []
    for index, path in enumerate(value):
        item_name = f"{name}[{index}]"
        if not isinstance(path, Mapping):
            raise AnsibleFilterError(f"{item_name} must be a mapping")
        result = deepcopy(dict(path))
        raw_path = _nonempty_string(result.get("path"), name=f"{item_name}.path")
        host_path = posixpath.normpath(raw_path)
        if guarded_appdata and _below(raw_path, guarded_appdata):
            host_path = raw_path
        elif host_path != "/opt" and not host_path.startswith(("/opt/", "/var/log/")):
            raise AnsibleFilterError(f"{item_name}.path must normalize to an absolute path within /opt or /var/log; got {raw_path!r}")
        result["path"] = host_path
        normalized.append(result)
    return normalized


def _capabilities(value: Any, *, name: str) -> list[str]:
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise AnsibleFilterError(f"{name} must be a list")
    result: list[str] = []
    for index, capability in enumerate(value):
        result.append(_nonempty_string(capability, name=f"{name}[{index}]"))
    return result


def _device_path(value: Any, *, name: str) -> str:
    path = _nonempty_string(value, name=name)
    if path != value or not posixpath.isabs(path) or posixpath.normpath(path) != path or not path.startswith("/dev/"):
        raise AnsibleFilterError(f"{name} must be a normalized absolute path below /dev; got {value!r}")
    return path


def _devices(value: Any, *, name: str) -> list[str]:
    if isinstance(value, str) or not isinstance(value, Iterable):
        raise AnsibleFilterError(f"{name} must be a list of Podman device mappings")
    result: list[str] = []
    for index, declaration in enumerate(value):
        item_name = f"{name}[{index}]"
        text = _nonempty_string(declaration, name=item_name)
        if text != declaration:
            raise AnsibleFilterError(f"{item_name} must not contain surrounding whitespace")
        parts = text.split(":")
        if len(parts) not in {1, 2, 3}:
            raise AnsibleFilterError(f"{item_name} must use HOST_DEVICE[:CONTAINER_DEVICE[:PERMISSIONS]] syntax")
        host_path = _device_path(parts[0], name=f"{item_name}.host")
        rendered = [host_path]
        if len(parts) >= 2:
            rendered.append(_device_path(parts[1], name=f"{item_name}.container"))
        if len(parts) == 3:
            permissions = parts[2]
            if not re.fullmatch(r"[rwm]+", permissions) or len(set(permissions)) != len(permissions):
                raise AnsibleFilterError(f"{item_name}.permissions must contain each of r, w, and m at most once")
            rendered.append(permissions)
        result.append(":".join(rendered))
    return result


def _container_network_mode(value: Any, *, name: str) -> str:
    text = _nonempty_string(value, name=name)
    if text in {"host", "pasta"}:
        return text
    match = re.fullmatch(r"container:([A-Za-z0-9][A-Za-z0-9_.-]*)", text)
    if match is None:
        raise AnsibleFilterError(f'{name} must use the constrained "container:<managed-container-name>" form')
    container_name = _resource_name(match.group(1), name=f"{name} container reference")
    return f"{container_name}.container"


def _shm_size(value: Any, *, name: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise AnsibleFilterError(f"{name} must be a positive number with an optional byte-size unit")
    text = str(value).strip()
    if not _SHM_SIZE_RE.fullmatch(text):
        raise AnsibleFilterError(f"{name} must be a positive number with an optional byte-size unit")
    return text.lower()


def _pids_limit(value: Any, *, name: str) -> int:
    result = _integer(value, name=name)
    if result <= 0:
        raise AnsibleFilterError(f"{name} must be a positive integer")
    return result


def _health_command(test: Any, *, name: str) -> str:
    if isinstance(test, str):
        return _nonempty_string(test, name=f"{name}.test")
    if isinstance(test, Iterable) and not isinstance(test, Mapping):
        parts = list(test)
        if not parts or any(not isinstance(part, str) or not part.strip() for part in parts):
            raise AnsibleFilterError(f"{name}.test list must contain only non-empty strings")
        kind = parts[0].strip().upper()
        arguments = [part.strip() for part in parts[1:]]
        if kind in {"CMD", "CMD-SHELL"} and not arguments:
            raise AnsibleFilterError(f"{name}.test {kind} form must include a command")
        if kind == "NONE":
            return "none"
        if kind == "CMD-SHELL":
            return " ".join(arguments)
        if kind == "CMD":
            return shlex.join(arguments)
        return shlex.join([part.strip() for part in parts])
    raise AnsibleFilterError(f"{name}.test must be a non-empty string or list of non-empty strings")


def _healthcheck(value: Any, *, name: str) -> dict[str, Any]:
    healthcheck = _as_mapping(value, name=name)
    if "test" not in healthcheck:
        raise AnsibleFilterError(f"{name}.test is required")
    result = {"command": _health_command(healthcheck["test"], name=name)}
    for field in ("interval", "timeout", "retries", "start_period"):
        if field in healthcheck:
            result[field] = healthcheck[field]
    return result


def _tmpfs_options(value: Any, *, name: str) -> list[str]:
    options = _as_mapping(value or {}, name=name)
    if set(options) - {"size", "mode"}:
        raise AnsibleFilterError(f"{name} contains unsupported fields")
    rendered: list[str] = []
    if "size" in options:
        size = _integer(options["size"], name=f"{name}.size")
        if size < 0:
            raise AnsibleFilterError(f"{name}.size must be >= 0")
        rendered.append(f"size={size}")
    if "mode" in options:
        if not re.fullmatch(r"0?[0-7]{3,4}", str(options["mode"])):
            raise AnsibleFilterError(f"{name}.mode must be an octal mode")
        rendered.append(f"mode={options['mode']}")
    return rendered


def _canonical_volumes(value: Any, *, name: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    mounts: list[dict[str, Any]] = []
    volumes: list[dict[str, Any]] = []
    tmpfs_mounts: list[dict[str, Any]] = []
    for index, volume in enumerate(_as_items(value, name=name)):
        item_name = f"{name}[{index}]"
        if not isinstance(volume, Mapping):
            raise AnsibleFilterError(f"{item_name} must be a mapping")
        volume_type = str(volume.get("type", "bind")).strip()
        if volume_type not in _VALID_VOLUME_TYPES:
            raise AnsibleFilterError(f"{item_name}.type must be one of {sorted(_VALID_VOLUME_TYPES)}")
        if "selinux" in volume and (
            volume_type != "bind" or not isinstance(volume["selinux"], str) or volume["selinux"] not in {"preserve", "shared", "private"}
        ):
            raise AnsibleFilterError("Bind selinux must be preserve, shared or private; other volume types cannot declare it")
        target = _nonempty_string(volume.get("target"), name=f"{item_name}.target")
        if volume_type == "tmpfs":
            tmpfs_mounts.append({"target": target, "options": _tmpfs_options(volume.get("tmpfs", {}), name=f"{item_name}.tmpfs")})
            continue
        source = _nonempty_string(volume.get("source"), name=f"{item_name}.source")
        read_only = _as_bool(volume.get("read_only", False), name=f"{item_name}.read_only")
        if volume_type == "bind":
            mounts.append(
                {
                    "source": source,
                    "target": target,
                    "read_only": read_only,
                    **({"selinux": volume["selinux"]} if "selinux" in volume else {}),
                }
            )
        else:
            volumes.append(
                {
                    "name": _resource_name(source, name=f"{item_name}.source"),
                    "target": target,
                    "read_only": read_only,
                }
            )
    return mounts, volumes, tmpfs_mounts


def _execution_userns(value: Any, *, name: str) -> dict[str, str]:
    userns = _as_mapping(value, name=name)
    unsupported = sorted(set(userns) - {"mode", "uid", "gid"})
    if unsupported:
        raise AnsibleFilterError(f"{name} contains unsupported fields: {', '.join(unsupported)}")
    if userns.get("mode") != "keep-id":
        raise AnsibleFilterError(f'{name}.mode must be exactly "keep-id"')
    missing = [field for field in ("uid", "gid") if field not in userns]
    if missing:
        raise AnsibleFilterError(f"{name} requires both uid and gid")
    uid = _numeric_id(userns["uid"], name=f"{name}.uid")
    gid = _numeric_id(userns["gid"], name=f"{name}.gid")
    if int(uid) > 65535 or int(gid) > 65535:
        raise AnsibleFilterError(f"{name}.uid and {name}.gid must be between 0 and 65535")
    return {"mode": "keep-id", "uid": uid, "gid": gid}


def _execution(value: Any, *, name: str) -> dict[str, Any]:
    execution = _as_mapping(value, name=name)
    rootless_options = {"host_user", "userns", "host_id", "storage_groups"}
    unsupported = sorted(set(execution) - ({"mode", "storage_mount"} | rootless_options))
    if unsupported:
        raise AnsibleFilterError(f"{name} contains unsupported fields: {', '.join(unsupported)}")
    if "mode" not in execution:
        raise AnsibleFilterError(f'{name}.mode must be exactly "rootful" or "rootless"')
    mode = _nonempty_string(execution["mode"], name=f"{name}.mode")
    if mode not in {"rootful", "rootless"}:
        raise AnsibleFilterError(f'{name}.mode must be exactly "rootful" or "rootless"; got {mode!r}')
    result: dict[str, Any] = {"mode": mode}
    if "storage_mount" in execution:
        result["storage_mount"] = _storage_mount(execution["storage_mount"], name=f"{name}.storage_mount")
        if mode != "rootful" and "nfs_export" in result["storage_mount"]:
            raise AnsibleFilterError(f"{name}.storage_mount.nfs_export requires a system Quadlet with a native mount dependency")
    if mode == "rootful":
        for field in sorted(set(execution) & rootless_options):
            raise AnsibleFilterError(f"{name}.{field} is only valid when mode is rootless")
        return result
    if "host_user" not in execution:
        raise AnsibleFilterError(f"{name}.host_user is required when mode is rootless")
    host_user = _nonempty_string(execution["host_user"], name=f"{name}.host_user")
    if not _HOST_USER_RE.fullmatch(host_user):
        raise AnsibleFilterError(
            f"{name}.host_user must be a dedicated account name using the reserved podman- prefix and matching "
            f"{_HOST_USER_RE.pattern}; got {host_user!r}"
        )
    result["host_user"] = host_user
    if "userns" in execution:
        result["userns"] = _execution_userns(execution["userns"], name=f"{name}.userns")
    if "host_id" in execution:
        host_id = int(_numeric_id(execution["host_id"], name=f"{name}.host_id"))
        if not 1000 <= host_id <= 60000:
            raise AnsibleFilterError(f"{name}.host_id must be an unprivileged UID/GID from 1000 to 60000")
        result["host_id"] = host_id
    if "storage_groups" in execution:
        groups = _as_items(execution["storage_groups"], name=f"{name}.storage_groups")
        if any(not isinstance(group, str) or not re.fullmatch(r"skynet-storage-[a-z0-9-]{1,17}", group) for group in groups):
            raise AnsibleFilterError(f"{name}.storage_groups must name explicitly provisioned skynet-storage-* groups")
        if len(groups) != len(set(groups)):
            raise AnsibleFilterError(f"{name}.storage_groups must not contain duplicates")
        result["storage_groups"] = sorted(groups)
    return result


def _storage_mount(value: Any, *, name: str) -> dict[str, str]:
    storage = _as_mapping(value, name=name)
    keys = set(storage)
    if keys not in ({"dataset", "mountpoint"}, {"nfs_export", "mountpoint"}):
        raise AnsibleFilterError(f"{name} requires mountpoint and exactly one of dataset or nfs_export")
    mountpoint = _nonempty_string(storage["mountpoint"], name=f"{name}.mountpoint")
    if not re.fullmatch(r"/mnt(/[A-Za-z0-9_-]+)+", mountpoint):
        raise AnsibleFilterError(f"{name}.mountpoint must be a literal path below /mnt")
    if "nfs_export" in storage:
        export = _nonempty_string(storage["nfs_export"], name=f"{name}.nfs_export")
        host, separator, path = export.partition(":")
        try:
            address = ipaddress.IPv4Address(host)
        except ValueError as error:
            raise AnsibleFilterError(f"{name}.nfs_export must use a literal IPv4 server address") from error
        if (
            not separator
            or address.is_multicast
            or address.is_unspecified
            or address.is_loopback
            or not re.fullmatch(r"(/[A-Za-z0-9_.-]+)+", path)
            or posixpath.normpath(path) != path
        ):
            raise AnsibleFilterError(f"{name}.nfs_export must identify a canonical remote NFS export")
        return {"nfs_export": export, "mountpoint": mountpoint}
    dataset = _nonempty_string(storage["dataset"], name=f"{name}.dataset")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*(/[A-Za-z0-9_.-]+)+", dataset):
        raise AnsibleFilterError(f"{name}.dataset must be a ZFS child dataset")
    return {"dataset": dataset, "mountpoint": mountpoint}


def podman_host_zfs_paths(value: Any) -> list[dict[str, str]]:
    """Validate host-owned dataset checks used before preparation and Quadlet startup."""
    field = "podman_services_host_zfs_paths"
    if not isinstance(value, list):
        raise AnsibleFilterError(f"{field} must be a list")
    result = []
    for index, entry in enumerate(value):
        name = f"{field}[{index}]"
        record = _as_mapping(entry, name=name)
        if set(record) != {"dataset", "mountpoint", "path"}:
            raise AnsibleFilterError(f"{name} requires dataset, mountpoint and path")
        dataset, mountpoint, path = (record[key] for key in ("dataset", "mountpoint", "path"))
        if (
            not isinstance(dataset, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*(/[A-Za-z0-9_.-]+)*", dataset)
            or {".", ".."}.intersection(dataset.split("/"))
        ):
            raise AnsibleFilterError(f"{name}.dataset must be a ZFS filesystem name")
        for key, target in (("mountpoint", mountpoint), ("path", path)):
            if not _canonical_absolute_path(target) or not re.fullmatch(r"(/[A-Za-z0-9_.-]+)+", target):
                raise AnsibleFilterError(f"{name}.{key} must be a literal canonical absolute path")
        if path != mountpoint and not path.startswith(mountpoint + "/"):
            raise AnsibleFilterError(f"{name}.path must be within its declared mountpoint")
        result.append(dict(record))
    return result


def podman_subid_range(value: Any, account: Any, minimum_count: Any = 65536) -> dict[str, int]:
    """Validate one account's exact subordinate-ID range declaration.

    Args:
        value: Complete text from ``/etc/subuid`` or ``/etc/subgid``.
        account: Dedicated rootless account whose entry is required.
        minimum_count: Smallest acceptable range size. The role uses 65,536,
            which is the normal rootless Podman allocation.

    Returns:
        A mapping containing integer ``start`` and ``count`` values.

    Raises:
        AnsibleFilterError: If inputs are malformed, the selected account has
            zero or multiple entries, or its range is too small.

    The input text is only parsed; it is never modified.
    """
    if not isinstance(value, str):
        raise AnsibleFilterError("Subordinate-ID data must be text")
    account_name = _nonempty_string(account, name="Subordinate-ID account")
    count = _integer(minimum_count, name="Subordinate-ID minimum count")
    if count < 1:
        raise AnsibleFilterError("Subordinate-ID minimum count must be positive")

    matches: list[tuple[int, int]] = []
    for line_number, raw_line in enumerate(value.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split(":")
        if fields[0] != account_name:
            continue
        if len(fields) != 3 or not fields[1].isdigit() or not fields[2].isdigit():
            raise AnsibleFilterError(f"Malformed subordinate-ID entry for {account_name} on line {line_number}")
        start, range_count = int(fields[1]), int(fields[2])
        if start < 1 or range_count < 1:
            raise AnsibleFilterError(f"Subordinate-ID entry for {account_name} must use positive integers")
        matches.append((start, range_count))

    if len(matches) != 1:
        raise AnsibleFilterError(f"Expected exactly one subordinate-ID entry for {account_name}; found {len(matches)}")
    start, range_count = matches[0]
    if range_count < count:
        raise AnsibleFilterError(f"Subordinate-ID entry for {account_name} provides {range_count} IDs; at least {count} are required")
    return {"start": start, "count": range_count}


def podman_rootless_pasta_config(
    subnet: Any, gateway: Any, dns_forward: Any, ipv6_address: Any = None, ipv6_gateway: Any = None
) -> dict[str, Any]:
    """Render private IPv4 defaults, or explicit dual-stack direct-pasta ingress."""
    if not all(isinstance(value, str) and value == value.strip() and value for value in (subnet, gateway, dns_forward)):
        raise AnsibleFilterError("Rootless pasta subnet, gateway, and DNS forwarder must be non-empty trimmed strings")
    try:
        network = ipaddress.ip_network(subnet, strict=True)
        gateway_address = ipaddress.ip_address(gateway)
        dns_address = ipaddress.ip_address(dns_forward)
    except ValueError as error:
        raise AnsibleFilterError(f"Invalid rootless pasta IPv4 configuration: {error}") from error
    if not isinstance(network, ipaddress.IPv4Network):
        raise AnsibleFilterError("Rootless pasta subnet must be IPv4")
    private_ranges = tuple(ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    if not any(network.subnet_of(private_range) for private_range in private_ranges):
        raise AnsibleFilterError("Rootless pasta subnet must be within an RFC 1918 private IPv4 range")
    if network.prefixlen > 30:
        raise AnsibleFilterError("Rootless pasta subnet must provide usable gateway and DNS-forward addresses")
    for label, address in (("gateway", gateway_address), ("DNS forwarder", dns_address)):
        if not isinstance(address, ipaddress.IPv4Address):
            raise AnsibleFilterError(f"Rootless pasta {label} must be IPv4")
        if address not in network or address in {network.network_address, network.broadcast_address}:
            raise AnsibleFilterError(f"Rootless pasta {label} must be a usable address inside {network}")
    if gateway_address == dns_address:
        raise AnsibleFilterError("Rootless pasta gateway and DNS forwarder must be distinct")

    options = [
        "--ipv4-only",
        "-a",
        str(network.network_address),
        "-n",
        str(network.prefixlen),
        "-g",
        str(gateway_address),
        "--dns-forward",
        str(dns_address),
        "--no-ndp",
        "--no-dhcpv6",
        "--no-dhcp",
    ]
    result = {
        "subnet": str(network),
        "address": str(network.network_address),
        "prefix_length": network.prefixlen,
        "gateway": str(gateway_address),
        "dns_forward": str(dns_address),
        "options": options,
    }
    if ipv6_address is not None or ipv6_gateway is not None:
        if not all(isinstance(value, str) and value and value == value.strip() for value in (ipv6_address, ipv6_gateway)):
            raise AnsibleFilterError("Direct pasta IPv6 address and gateway must both be non-empty trimmed strings")
        try:
            interface = ipaddress.ip_interface(ipv6_address)
            gateway6 = ipaddress.ip_address(ipv6_gateway)
        except ValueError as error:
            raise AnsibleFilterError("Invalid direct pasta IPv6 address/gateway") from error
        if (
            not isinstance(interface, ipaddress.IPv6Interface)
            or interface.network.prefixlen != 64
            or not interface.network.subnet_of(ipaddress.ip_network("fd00::/8"))
        ):
            raise AnsibleFilterError("Direct pasta IPv6 address must use a private ULA /64")
        if (
            not isinstance(gateway6, ipaddress.IPv6Address)
            or gateway6 not in interface.network
            or gateway6 in {interface.ip, interface.network.network_address}
            or interface.ip == interface.network.network_address
        ):
            raise AnsibleFilterError("Direct pasta IPv6 address/gateway must be distinct usable addresses in the same subnet")
        # Neighbour discovery is needed for guest replies via the private IPv6
        # gateway. Suppress RA/DHCP instead of disabling NDP as IPv4-only does.
        result["options"] = [option for option in options if option not in {"--ipv4-only", "--no-ndp"}] + [
            "-a",
            str(interface.ip),
            "-g",
            str(gateway6),
            "--no-ra",
        ]
        result.update(ipv6_subnet=str(interface.network), ipv6_address=str(interface.ip), ipv6_gateway=str(gateway6))
    return result


def podman_rootless_pasta_route_overlaps(value: Any, subnet: Any) -> list[str]:
    """Return non-default same-family host routes that overlap the pasta subnet."""
    if isinstance(value, (str, Mapping)) or not isinstance(value, Iterable):
        raise AnsibleFilterError("Host routes must be a list of mappings")
    try:
        network = ipaddress.ip_network(subnet, strict=True)
    except ValueError as error:
        raise AnsibleFilterError(f"Invalid rootless pasta subnet for route comparison: {error}") from error

    overlaps: set[str] = set()
    for index, route in enumerate(value):
        if not isinstance(route, Mapping):
            raise AnsibleFilterError(f"Host route[{index}] must be a mapping")
        destination = route.get("dst")
        if destination in (None, "default", "0.0.0.0/0", "::/0"):
            continue
        if not isinstance(destination, str):
            raise AnsibleFilterError(f"Host route[{index}].dst must be a string")
        try:
            route_network = ipaddress.ip_network(destination, strict=False)
        except ValueError as error:
            raise AnsibleFilterError(f"Host route[{index}].dst is invalid: {destination!r}") from error
        if route_network.version == network.version and network.overlaps(route_network):
            overlaps.add(str(route_network))
    return sorted(overlaps)


def podman_rootless_account_contract(value: Any) -> dict[str, bool]:
    """Decide whether a dedicated rootless account may be created or reused.

    Args:
        value: Mapping containing the expected service/account identity plus
            inspected passwd, group, home, password-lock, marker, and persisted
            execution-state values.

    Returns:
        ``{"create": True}`` only when the account, primary group, home, and
        marker are all absent. An exact previously managed account returns
        ``{"create": False}``.

    Raises:
        AnsibleFilterError: If the declaration does not use the reserved
            account prefix, UID/GID zero is observed, an existing object is
            incompatible, or neither the account marker nor the service's
            persisted execution state proves ownership.

    The supplied inspection mapping and nested values are never modified.
    """
    context = _as_mapping(value, name="Rootless account contract")
    host_user = _nonempty_string(context.get("host_user"), name="Rootless account host_user")
    if not _HOST_USER_RE.fullmatch(host_user):
        raise AnsibleFilterError("Rootless Podman accounts must use the reserved podman- prefix")
    service = _nonempty_string(context.get("service"), name="Rootless account service")
    expected_comment = _nonempty_string(context.get("comment"), name="Rootless account comment")
    expected_home = _nonempty_string(context.get("home"), name="Rootless account home")
    expected_shell = _nonempty_string(context.get("shell"), name="Rootless account shell")
    account = context.get("account")
    group = context.get("group")
    marker = context.get("marker") or {}
    persisted = context.get("persisted") or {}
    home_exists = context.get("home_exists") is True

    if account is None:
        if home_exists or group is not None or marker:
            raise AnsibleFilterError(
                f"Refusing to create {host_user}: an unmanaged home, primary group, or ownership marker already exists"
            )
        return {"create": True}

    if not isinstance(account, list) or len(account) < 6:
        raise AnsibleFilterError(f"Existing account data for {host_user} is malformed")
    if not isinstance(group, list) or len(group) < 2:
        raise AnsibleFilterError(f"Existing account {host_user} lacks its dedicated primary group")
    try:
        uid = int(account[1])
        gid = int(account[2])
        group_gid = int(group[1])
    except (TypeError, ValueError) as error:
        raise AnsibleFilterError(f"Existing account IDs for {host_user} are malformed") from error
    if uid == 0 or gid == 0:
        raise AnsibleFilterError(f"Rootless account {host_user} must not use UID or GID 0")
    marker_proves_owner = (
        isinstance(marker, Mapping)
        and marker.get("managed_by") == "podman_services"
        and marker.get("service") == service
        and marker.get("host_user") == host_user
        and marker.get("home") == expected_home
        and str(marker.get("uid", "")) == str(uid)
        and str(marker.get("gid", "")) == str(gid)
    )
    group_names = context.get("group_names")
    expected_groups = {host_user, *context.get("storage_groups", [])}
    if context.get("recover_storage_groups") is True and marker_proves_owner:
        recorded_groups = marker.get("storage_groups", [])
        if not isinstance(recorded_groups, list) or any(
            not isinstance(name, str) or not re.fullmatch(r"skynet-storage-[a-z0-9-]{1,17}", name) for name in recorded_groups
        ):
            raise AnsibleFilterError(f"Invalid storage groups in the managed account marker for {host_user}")
        expected_groups.update(recorded_groups)
    expected_id = context.get("host_id")
    locked = context.get("password_locked") is True
    exact_contract = (
        account[3] == expected_comment
        and account[4] == expected_home
        and account[5] == expected_shell
        and group_gid == gid
        and (expected_id is None or uid == gid == expected_id)
        and isinstance(group_names, list)
        and host_user in group_names
        and set(group_names) <= expected_groups
        and locked
        and home_exists
    )
    if not exact_contract:
        raise AnsibleFilterError(f"Existing account {host_user} does not match the dedicated managed contract")

    state_proves_owner = (
        isinstance(persisted, Mapping)
        and persisted.get("managed_by") == "podman_services"
        and persisted.get("service") == service
        and persisted.get("mode") == "rootless"
        and persisted.get("host_user") == host_user
        and str(persisted.get("uid", "")) == str(uid)
        and str(persisted.get("gid", "")) == str(gid)
    )
    if not marker_proves_owner and not state_proves_owner:
        raise AnsibleFilterError(
            f"Existing account {host_user} is not proven to belong to service {service}; cross-service reuse is forbidden"
        )
    return {"create": False}


def _deploy(value: Any, *, name: str) -> dict[str, Any]:
    deploy = _as_mapping(value, name=name)
    unsupported = sorted(set(deploy) - {"execution", "hosts", "mode", "replicas", "type"})
    if unsupported:
        raise AnsibleFilterError(f"{name} contains unsupported fields for Podman: {', '.join(unsupported)}")
    deploy["execution"] = _execution(deploy["execution"], name=f"{name}.execution") if "execution" in deploy else {"mode": "rootful"}
    if "type" in deploy:
        deploy_type = _nonempty_string(deploy["type"], name=f"{name}.type")
        if deploy_type != "container":
            raise AnsibleFilterError(f'{name}.type must be exactly "container" for Podman; got {deploy_type!r}')
        deploy["type"] = deploy_type
    if "mode" in deploy:
        mode = _nonempty_string(deploy["mode"], name=f"{name}.mode")
        if mode != "replicated":
            raise AnsibleFilterError(f"{name}.mode {mode!r} is not supported; only single-instance replicated mode is accepted")
        deploy["mode"] = mode
    if "replicas" in deploy:
        replicas = _integer(deploy["replicas"], name=f"{name}.replicas")
        if replicas != 1:
            raise AnsibleFilterError(f"{name}.replicas={replicas} is not supported; Podman Quadlets run one instance")
        deploy["replicas"] = replicas
    if "hosts" in deploy:
        hosts = [deploy["hosts"]] if isinstance(deploy["hosts"], str) else deploy["hosts"]
        if not isinstance(hosts, list) or len(hosts) != 1:
            raise AnsibleFilterError(f"{name}.hosts requires exactly one resolved host")
        deploy["hosts"] = [_nonempty_string(hosts[0], name=f"{name}.hosts")]
    return deploy


def _canonical_absolute_path(value: Any) -> bool:
    return (
        isinstance(value, str)
        and posixpath.isabs(value)
        and not value.startswith("//")
        and posixpath.normpath(value) == value
        and value.strip() == value
        and not any(char in value for char in "\r\n\0")
    )


def _below(value: str, root: str) -> bool:
    return bool(root) and value.startswith(root + "/")


def _appdata_guard(appdata_root: str, host_zfs_paths: list[dict[str, str]] | None) -> dict[str, str]:
    if not isinstance(appdata_root, str):
        raise AnsibleFilterError("The Podman appdata root must be a string")
    if appdata_root != "/mnt" and not _below(appdata_root, "/mnt"):
        return {}
    if _canonical_absolute_path(appdata_root) and appdata_root != "/mnt":
        matches = [guard for guard in podman_host_zfs_paths(host_zfs_paths or []) if guard["path"] == appdata_root]
        if len(matches) == 1:
            return matches[0]
    raise AnsibleFilterError("A Podman appdata root under /mnt requires one exact host ZFS guard")


def _proper_descendant(value: Any, roots: Iterable[str], *, name: str, root_description: str) -> str:
    if not _canonical_absolute_path(value):
        raise AnsibleFilterError(f"{name} must be a normalized absolute proper descendant of {root_description}; got {value!r}")
    for root in roots:
        try:
            if value != root and posixpath.commonpath((root, value)) == root:
                return value
        except (TypeError, ValueError):
            continue
    raise AnsibleFilterError(f"{name} must be a normalized absolute proper descendant of {root_description}; got {value!r}")


def _validate_rootless_managed_files(cfg: Mapping[str, Any], *, name: str, bind_sources: list[str]) -> None:
    for field in ("copies", "templates"):
        declarations = cfg.get(field, [])
        if not declarations:
            continue
        if isinstance(declarations, (str, Mapping)) or not isinstance(declarations, Iterable):
            raise AnsibleFilterError(f"{name}.{field} must be a list of mappings")
        for index, declaration in enumerate(declarations):
            item_name = f"{name}.{field}[{index}]"
            if not isinstance(declaration, Mapping):
                raise AnsibleFilterError(f"{item_name} must be a mapping")
            if cfg.get("name") == "traefik" and declaration.get("dest") in {
                "/etc/logrotate.d/skynet-traefik",
                "/etc/skynet-traefik-logrotate.conf",
                "/usr/local/sbin/skynet-traefik-reopen-logs",
                "/etc/systemd/system/skynet-traefik-reopen-logs.service",
            }:
                if str(declaration.get("owner")) != "0" or str(declaration.get("group")) != "0":
                    raise AnsibleFilterError(f"{item_name} host logrotate integration must remain root-owned")
                if declaration["dest"].endswith(".service") and (
                    field != "templates"
                    or declaration.get("src") != "configs/proxy/traefik/reopen-logs.service.j2"
                    or declaration.get("mode") != "0644"
                ):
                    raise AnsibleFilterError(f"{item_name} must use the fixed Traefik log reopen unit template")
                continue
            _proper_descendant(
                declaration.get("dest"),
                bind_sources,
                name=f"{item_name}.dest",
                root_description="a declared rootless bind source",
            )
            if "owner" in declaration or "group" in declaration:
                raise AnsibleFilterError(f"{item_name} must omit owner and group; the dedicated execution account owns generated files")


def _guarded_storage_binds(storage: Mapping[str, str] | None, mounts: list[dict[str, Any]], *, name: str, guarded_appdata: str) -> set[str]:
    if storage is None:
        return set()
    prefix = storage["mountpoint"]
    sources = set()
    for mount in mounts:
        source = mount["source"]
        if not _canonical_absolute_path(source):
            raise AnsibleFilterError(f"{name}.volumes bind sources must be canonical absolute paths for guarded storage")
        if "nfs_export" in storage and source.startswith("/mnt/") and not _below(source, guarded_appdata):
            if source != prefix or mount.get("selinux", "preserve") != "preserve":
                raise AnsibleFilterError(f"{name}.volumes must bind the exact native NFS mountpoint without relabelling")
            sources.add(source)
        elif source == prefix or source.startswith(prefix + "/"):
            if not re.fullmatch(r"/mnt(/[A-Za-z0-9_-]+)+", source) or mount.get("selinux", "preserve") != "preserve":
                raise AnsibleFilterError(f"{name}.volumes must use a literal pre-labelled ZFS bind source")
            sources.add(source)
        elif source.startswith("/mnt/") and not _below(source, guarded_appdata):
            raise AnsibleFilterError(f"{name}.volumes contains a /mnt bind outside the declared ZFS mount")
    if not sources:
        raise AnsibleFilterError(f"{name}.deploy.execution.storage_mount must protect at least one bind")
    return sources


def _wireguard_sysctls(value: Any, *, name: str, execution: Mapping[str, Any], network: Mapping[str, Any] | None) -> dict[str, str]:
    settings = _as_mapping(value, name=f"{name}.sysctls")
    if not settings:
        return {}
    if execution["mode"] != "rootful" or network is None or network.get("external") or network.get("driver", "bridge") != "bridge":
        raise AnsibleFilterError(f"{name}.sysctls require a managed rootful bridge")
    allowed = {"net.ipv4.conf.all.src_valid_mark", "net.ipv6.conf.all.disable_ipv6"}
    if settings.keys() - allowed or any(
        not isinstance(setting, (str, int)) or isinstance(setting, bool) or str(setting) != "1" for setting in settings.values()
    ):
        raise AnsibleFilterError(f"{name}.sysctls supports only the reviewed WireGuard and IPv6 confinement settings with value 1")
    return dict.fromkeys(settings, "1")


def _validate_rootless_subset(
    cfg: Mapping[str, Any],
    *,
    name: str,
    image: str,
    deploy: Mapping[str, Any],
    container: Mapping[str, Any],
    network: Mapping[str, Any] | None,
    volumes: list[dict[str, Any]],
    host_paths: list[dict[str, Any]],
    storage_binds: set[str],
    guarded_appdata: str,
) -> None:
    if deploy["execution"]["mode"] != "rootless":
        return
    registry = image.split("/", 1)[0] if "/" in image else ""
    if not registry or not (registry == "localhost" or "." in registry or ":" in registry):
        raise AnsibleFilterError(f"{name}.image must be fully qualified for rootless Podman; got {image!r}")
    if deploy.get("type") != "container":
        raise AnsibleFilterError(f"{name}.deploy.type must be exactly container for rootless Podman")
    if container.get("network_mode") not in {None, "pasta"}:
        raise AnsibleFilterError(f"{name}.network_mode is not supported for rootless Podman in this phase")
    if container.get("network_mode") != "pasta" and (
        network is None or network.get("external") or network.get("driver", "bridge") != "bridge"
    ):
        raise AnsibleFilterError(f"{name}.named_networks must declare one managed bridge for rootless Podman")
    for index, port in enumerate(container.get("ports", [])):
        if port["host"] < 1024:
            raise AnsibleFilterError(
                f"{name}.ports[{index}].published uses privileged port {port['host']}; rootless Podman requires 1024 or higher"
            )
        if port["protocol"] != "tcp":
            raise AnsibleFilterError(f"{name}.ports[{index}].protocol must be tcp for rootless Podman in this phase")
    mounts = container.get("mounts", [])
    if volumes:
        raise AnsibleFilterError(f"{name}.volumes supports only bind mounts for rootless Podman in this phase")
    bind_sources: list[str] = []
    private_roots = ["/opt"]
    if cfg.get("name") == "traefik":
        private_roots.append("/var/log/skynet")
    if guarded_appdata:
        private_roots.append(guarded_appdata)
    if host_paths or mounts or cfg.get("copies") or cfg.get("templates"):
        if "userns" not in deploy["execution"]:
            raise AnsibleFilterError(f"{name}.deploy.execution.userns keep-id mapping is required for rootless bind mounts")
        for index, mount in enumerate(mounts):
            source = mount["source"]
            if source in storage_binds:
                continue
            bind_sources.append(
                _proper_descendant(
                    mount["source"],
                    private_roots,
                    name=f"{name}.volumes[{index}].source",
                    root_description="/opt or an explicitly guarded appdata root for rootless Podman",
                )
            )

        bind_path_counts = dict.fromkeys(bind_sources, 0)
        raw_paths = cfg.get("paths", [])
        for index, path in enumerate(host_paths):
            if cfg.get("name") == "traefik" and path["path"] == "/var/log/skynet":
                if str(path.get("owner")) != "0" or str(path.get("group")) != "0" or path.get("state") != "directory":
                    raise AnsibleFilterError("Traefik's shared log parent must remain a root-owned directory")
                continue
            candidate = _proper_descendant(
                raw_paths[index].get("path") if isinstance(raw_paths[index], Mapping) else None,
                private_roots,
                name=f"{name}.paths[{index}].path",
                root_description="/opt or an explicitly guarded appdata root for rootless Podman",
            )
            if candidate in bind_path_counts:
                bind_path_counts[candidate] += 1
                if path.get("state", "directory") != "directory":
                    raise AnsibleFilterError(f"{name}.paths[{index}] matching a rootless bind source must use state directory")
                if "owner" in path or "group" in path:
                    raise AnsibleFilterError(
                        f"{name}.paths[{index}] matching a rootless bind source must omit owner and group; "
                        "the dedicated execution account owns it"
                    )
                continue
            # Permit managed subdirectories/files and the minimal parent layout,
            # without allowing unrelated host paths or a file as a bind source.
            if path.get("state", "directory") == "directory" and any(source.startswith(candidate + "/") for source in bind_sources):
                if "owner" in path or "group" in path:
                    raise AnsibleFilterError(f"{name}.paths[{index}] must omit owner and group")
                continue
            if path.get("state", "directory") not in {"directory", "file", "touch", "absent"}:
                raise AnsibleFilterError(f"{name}.paths[{index}] has an unsupported rootless filesystem state")
            _proper_descendant(
                candidate,
                bind_sources,
                name=f"{name}.paths[{index}].path",
                root_description="a declared rootless bind source",
            )
            if "owner" in path or "group" in path:
                raise AnsibleFilterError(f"{name}.paths[{index}] state absent cleanup must omit owner and group")

        if any(count != 1 for count in bind_path_counts.values()):
            raise AnsibleFilterError(
                f"{name}.paths must declare each rootless bind-mount source exactly once so ownership can be reconciled safely"
            )
        _validate_rootless_managed_files(cfg, name=name, bind_sources=bind_sources)
    if container.get("cap_add"):
        raise AnsibleFilterError(f"{name}.cap_add is not supported for rootless Podman in this phase")
    if container.get("devices"):
        raise AnsibleFilterError(f"{name}.devices is not supported for rootless Podman in this phase")
    if container.get("shm_size"):
        raise AnsibleFilterError(f"{name}.shm_size is not supported for rootless Podman in this phase")
    if container.get("pids_limit"):
        raise AnsibleFilterError(f"{name}.pids_limit is not supported for rootless Podman in this phase")
    handler = _as_mapping(cfg.get("application_prepare", {}), name=f"{name}.application_prepare").get("handler", "")
    if handler not in {"", "haproxy", "authelia", "vaultwarden", "bazarr", "nzbhydra2", "romm"}:
        raise AnsibleFilterError(f"{name}.application_prepare has no supported rootless handler")
    if cfg.get("prep"):
        prep = _as_mapping(cfg["prep"], name=f"{name}.prep")
        if handler != "bazarr" or set(prep) != {"postgres"}:
            raise AnsibleFilterError(f"{name}.prep has no supported rootless preparation contract")
        postgres = _as_mapping(prep["postgres"], name=f"{name}.prep.postgres")
        if set(postgres) != {"host", "port"}:
            raise AnsibleFilterError(f"{name}.prep.postgres must declare exactly host and port")
    if cfg.get("paths_vault"):
        if handler != "vaultwarden":
            raise AnsibleFilterError(f"{name}.paths_vault requires the vaultwarden handler")
        for field in ("vault_dir", "vault_token_file", "vault_pass_file"):
            path = cfg["paths_vault"].get(field)
            if field == "vault_dir" and path in bind_sources:
                continue
            _proper_descendant(path, bind_sources, name=f"{name}.paths_vault.{field}", root_description="a declared rootless bind source")


def _postgres_startup_host(value: Any, *, name: str) -> str:
    host = _nonempty_string(value, name=f"{name}.postgres_startup.host")
    if len(host) > 253 or host.startswith("-") or any(ord(char) < 33 or ord(char) == 127 or char in "%$" for char in host):
        raise AnsibleFilterError(
            f"{name}.postgres_startup.host must be a literal IP address or DNS hostname "
            "without systemd specifiers, variable expansion, or whitespace"
        )
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = host.split(".")
    if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) for label in labels):
        raise AnsibleFilterError(
            f"{name}.postgres_startup.host must be a literal IP address or DNS hostname "
            "without systemd specifiers, variable expansion, or whitespace"
        )
    return host


def _postgres_startup(value: Any, *, name: str, execution_mode: str) -> dict[str, Any]:
    if value is None or (isinstance(value, Mapping) and not value):
        return {}
    startup = _as_mapping(value, name=f"{name}.postgres_startup")
    if set(startup) != {"host", "port"}:
        raise AnsibleFilterError(f"{name}.postgres_startup must contain exactly host and port")
    host = _postgres_startup_host(startup["host"], name=name)
    port = _integer(startup["port"], name=f"{name}.postgres_startup.port")
    if not 1 <= port <= 65535:
        raise AnsibleFilterError(f"{name}.postgres_startup.port must be an integer from 1 through 65535")
    if execution_mode != "rootless":
        raise AnsibleFilterError(f"{name}.postgres_startup requires rootless Podman execution")
    return {"host": host, "port": port}


def _systemd(value: Any, *, name: str) -> dict[str, Any]:
    systemd = _as_mapping(value, name=name)
    unsupported = set(systemd) - {"after", "requires", "wants", "restart", "restart_sec", "timeout_start_sec", "manual_start"}
    if unsupported:
        raise AnsibleFilterError(f"{name} contains unsupported fields: {', '.join(sorted(unsupported))}")
    if "manual_start" in systemd and not isinstance(systemd["manual_start"], bool):
        raise AnsibleFilterError(f"{name}.manual_start must be a boolean")
    for dependency in ("after", "requires", "wants"):
        if dependency not in systemd:
            continue
        after = systemd[dependency]
        if not isinstance(after, list):
            raise AnsibleFilterError(f"{name}.after must be a list of non-empty unit names")
        after = [_nonempty_string(unit, name=f"{name}.{dependency}") for unit in after]
        if any(not isinstance(unit, str) or not re.fullmatch(r"[A-Za-z0-9_.@-]+\.(service|target)", unit) for unit in after):
            raise AnsibleFilterError(f"{name}.{dependency} must contain valid service or target unit names")
        systemd[dependency] = list(after)
    for field in ("restart", "restart_sec", "timeout_start_sec"):
        if field in systemd:
            systemd[field] = _nonempty_string(systemd[field], name=f"{name}.{field}")
            if any(ord(char) < 32 or ord(char) == 127 for char in systemd[field]):
                raise AnsibleFilterError(f"{name}.{field} must be a single-line unit value")
    return systemd


def _validate_service_runtime_options(
    value: Any,
    *,
    name: str,
    has_named_networks: bool,
    has_systemd: bool,
) -> None:
    options = _as_mapping(value, name=name)
    unsupported_runtimes = set(options) - {"podman", "docker"}
    if unsupported_runtimes:
        raise AnsibleFilterError(f"{name} contains unsupported runtimes: {', '.join(sorted(unsupported_runtimes))}")
    podman = _as_mapping(options.get("podman", {}), name=f"{name}.podman")
    docker = _as_mapping(options.get("docker", {}), name=f"{name}.docker")
    if docker:
        raise AnsibleFilterError(f"{name}.docker contains unsupported fields for Podman: {', '.join(sorted(docker))}")
    if "network" in podman and has_named_networks:
        raise AnsibleFilterError(
            f"{name}.podman.network and top-level named_networks cannot both be declared; "
            "remove the retired runtime_options.podman.network form"
        )
    if "systemd" in podman and has_systemd:
        raise AnsibleFilterError(
            f"{name}.podman.systemd and top-level systemd cannot both be declared; remove the retired runtime_options.podman.systemd form"
        )
    retired = set(podman) & {"network", "systemd"}
    if retired:
        replacements = []
        if "network" in retired:
            replacements.append("move network to top-level named_networks")
        if "systemd" in retired:
            replacements.append("move systemd to top-level systemd")
        raise AnsibleFilterError(
            f"{name}.podman uses retired service-level fields: {', '.join(sorted(retired))}; " + "; ".join(replacements)
        )
    unsupported = set(podman)
    if unsupported:
        raise AnsibleFilterError(f"{name}.podman contains unsupported fields: {', '.join(sorted(unsupported))}")


def _named_networks(value: Any, *, name: str) -> dict[str, Any] | None:
    networks = _as_mapping(value, name=name)
    if len(networks) > 1:
        raise AnsibleFilterError(f"{name} supports exactly one attached network for Podman; got {len(networks)}")
    if not networks:
        return None

    declared_name, raw_options = next(iter(networks.items()))
    item_name = f"{name}.{declared_name}"
    logical_name = _resource_name(declared_name, name=f"{name} key")
    options = _as_mapping(raw_options, name=item_name)
    unsupported = set(options) - {"driver", "external", "name", "enable_ipv6", "bridge_interface"}
    if unsupported:
        raise AnsibleFilterError(f"{item_name} contains unsupported fields: {', '.join(sorted(unsupported))}")

    external = _as_bool(options.get("external", False), name=f"{item_name}.external")
    network_name = _resource_name(options.get("name", logical_name), name=f"{item_name}.name")
    result: dict[str, Any] = {"name": network_name, "external": external}
    if "driver" in options:
        driver = _nonempty_string(options["driver"], name=f"{item_name}.driver").lower()
        if driver not in _VALID_NETWORK_DRIVERS:
            raise AnsibleFilterError(f"{item_name}.driver must be one of {sorted(_VALID_NETWORK_DRIVERS)}")
        if external:
            raise AnsibleFilterError(f"{item_name}.driver cannot be set when external is true; the external owner controls its driver")
        result["driver"] = driver
    if "enable_ipv6" in options:
        if type(options["enable_ipv6"]) is not bool:
            raise AnsibleFilterError(f"{item_name}.enable_ipv6 must be a strict boolean")
        if external or result.get("driver", "bridge") != "bridge":
            raise AnsibleFilterError(f"{item_name}.enable_ipv6 requires a managed bridge network")
        result["enable_ipv6"] = options["enable_ipv6"]
    if "bridge_interface" in options:
        interface = options["bridge_interface"]
        if external or result.get("driver", "bridge") != "bridge":
            raise AnsibleFilterError(f"{item_name}.bridge_interface requires a managed bridge network")
        if not isinstance(interface, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}", interface) or interface == "lo":
            raise AnsibleFilterError(f"{item_name}.bridge_interface must be a non-loopback Linux interface name")
        result["bridge_interface"] = interface
    return result


def podman_service_normalize(
    cfg: Mapping[str, Any],
    name: str,
    appdata_root: str = "",
    host_zfs_paths: list[dict[str, str]] | None = None,
    postgres_startup: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize one effective service into the Podman Quadlet model.

    Portable top-level fields are translated to the role's internal container,
    environment, host-path, named-network, named-volume, integration, and
    systemd mappings. Exact non-latest image tags, ``UID:GID`` users, port
    ranges/protocols, paths below ``/opt``, volume schemas, security values,
    health checks, single-instance deployment, and dedicated managed networks
    are validated. Value-free secret attachment names are de-duplicated in
    declaration order; secret values are not handled.

    Args:
        cfg: Effective canonical service mapping whose runtime must be
            ``podman``.
        name: Catalog or base-target role prefix used when ``cfg.name`` is
            omitted.
        appdata_root: Managed inventory appdata root on the destination host.
        host_zfs_paths: Host-owned exact mount guards for that destination.
        postgres_startup: Resolved PostgreSQL startup readiness target for
            rootless execution, or an empty mapping when readiness is disabled.

    Returns:
        A newly allocated mapping consumed by Podman preparation and Quadlet
        templates. It contains normalized ``container`` and ``env`` data,
        ``host_paths``, named ``volumes``, ``secret_attachments``, a Podman
        network, and copied PostgreSQL/Traefik integration mappings.

    Raises:
        AnsibleFilterError: If the service has unsupported top-level fields, a
            supported field has an invalid value or shape, or a current Podman
            limitation is violated.

    Note:
        ``cfg`` and its nested values are not mutated.
    """
    if not isinstance(cfg, Mapping):
        raise AnsibleFilterError(f"{name} must be a mapping")
    if cfg.get("runtime") != "podman":
        raise AnsibleFilterError(f"{name}.runtime must be podman for podman_services")
    _validate_top_level_fields(cfg, name=name)
    service_name = _resource_name(cfg.get("name", name), name=f"{name}.name")

    _validate_service_runtime_options(
        cfg.get("runtime_options", {}),
        name=f"{name}.runtime_options",
        has_named_networks="named_networks" in cfg,
        has_systemd="systemd" in cfg,
    )

    deploy = _deploy(cfg["deploy"], name=f"{name}.deploy") if "deploy" in cfg else {"execution": {"mode": "rootful"}}
    container: dict[str, Any] = {}
    unit_name = service_name
    description = (
        _nonempty_string(cfg["description"], name=f"{name}.description") if "description" in cfg else f"{service_name} Podman service"
    )

    if "image" not in cfg:
        raise AnsibleFilterError(f"{name}.image must be an exact, non-latest image tag")
    image = _image(cfg["image"], name=f"{name}.image")
    container["image"] = image
    if "hostname" in cfg:
        hostname = _nonempty_string(cfg["hostname"], name=f"{name}.hostname")
        if len(hostname) > 253 or any(
            not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) for label in hostname.split(".")
        ):
            raise AnsibleFilterError(f"{name}.hostname must be a DNS hostname")
        container["hostname"] = hostname
    container["log_driver"] = _log_driver(cfg.get("log_driver", "journald"), name=f"{name}.log_driver")
    if "command" in cfg:
        container["exec"] = podman_quadlet_argv(cfg["command"])
    env_files = _env_files(cfg.get("env_file", []), name=f"{name}.env_file")
    if "cgroup" in cfg:
        if cfg["cgroup"] != "host" or deploy["execution"]["mode"] != "rootful":
            raise AnsibleFilterError(f"{name}.cgroup supports only host with rootful execution")
        container["cgroup"] = "host"
    if "notify_healthy" in cfg:
        if not isinstance(cfg["notify_healthy"], bool) or (cfg["notify_healthy"] and not cfg.get("healthcheck")):
            raise AnsibleFilterError(f"{name}.notify_healthy requires a boolean and a healthcheck when true")
        container["notify_healthy"] = cfg["notify_healthy"]

    if "user" in cfg:
        container["uid"], container["gid"] = _canonical_user(cfg["user"], name=f"{name}.user")

    environment = _environment(cfg["environment"], name=f"{name}.environment") if "environment" in cfg else {}

    if "hosts" in deploy:
        container["host"] = deploy["hosts"][0]

    if "ports" in cfg:
        container["ports"] = _ports(cfg["ports"], name=f"{name}.ports")

    if "devices" in cfg:
        container["devices"] = _devices(cfg["devices"], name=f"{name}.devices")

    if "network_mode" in cfg:
        container["network_mode"] = _container_network_mode(cfg["network_mode"], name=f"{name}.network_mode")
        if container["network_mode"] == "pasta" and deploy["execution"]["mode"] != "rootless":
            raise AnsibleFilterError(f"{name}.network_mode pasta requires rootless execution")
        if container["network_mode"] == "host" and cfg.get("ports"):
            raise AnsibleFilterError(f"{name}.host networking cannot publish ports")

    if "host_listeners" in cfg:
        if (
            container.get("network_mode") != "host"
            or deploy["execution"]["mode"] != "rootful"
            or not isinstance(cfg["host_listeners"], Mapping)
            or not cfg["host_listeners"]
        ):
            raise AnsibleFilterError(f"{name}.host_listeners requires a nonempty mapping on rootful host networking")
        container["host_listeners"] = True

    if "pids_limit" in cfg:
        container["pids_limit"] = _pids_limit(cfg["pids_limit"], name=f"{name}.pids_limit")

    if "shm_size" in cfg:
        container["shm_size"] = _shm_size(cfg["shm_size"], name=f"{name}.shm_size")

    storage = deploy["execution"].get("storage_mount")
    appdata_guard = _appdata_guard(appdata_root, host_zfs_paths)
    guarded_appdata = appdata_guard.get("path", "")
    appdata_paths = set()
    appdata_files = set()
    appdata_directories = set()
    appdata_copy_sources = []
    if storage or appdata_guard:
        mountpoint = storage["mountpoint"] if storage else ""
        for field, key in (("paths", "path"), ("copies", "dest"), ("templates", "dest")):
            for index, item in enumerate(_as_items(cfg.get(field, []), name=f"{name}.{field}")):
                entry_name = f"{name}.{field}[{index}]"
                declaration = _as_mapping(item, name=entry_name)
                destination = declaration.get(key)
                if not _canonical_absolute_path(destination):
                    raise AnsibleFilterError(f"{entry_name}.{key} must be a canonical absolute path for guarded storage")
                if destination == mountpoint or _below(destination, mountpoint):
                    raise AnsibleFilterError(f"{name} must leave guarded storage outside managed filesystem preparation")
                if appdata_guard and (destination == "/mnt" or _below(destination, "/mnt")):
                    if not _below(destination, guarded_appdata):
                        raise AnsibleFilterError(f"{entry_name}.{key} must be below the guarded appdata root")
                    state = (declaration.get("state") or "directory") if field == "paths" else "file"
                    if state in {"hard", "link"}:
                        raise AnsibleFilterError(f"{entry_name} cannot create links below guarded appdata")
                    if state == "directory":
                        appdata_directories.add(destination)
                    else:
                        appdata_files.add(destination)
                    if field == "copies":
                        appdata_copy_sources.append(_nonempty_string(declaration.get("src"), name=f"{entry_name}.src"))
                    appdata_paths.add(destination)
        if any(
            destination in appdata_directories or any(_below(other, destination) for other in appdata_paths)
            for destination in appdata_files
        ):
            raise AnsibleFilterError(f"{name} must not prepare a guarded file as a directory or parent path")
    host_paths = _paths(cfg["paths"], name=f"{name}.paths", guarded_appdata=guarded_appdata) if "paths" in cfg else []

    volumes: list[dict[str, Any]] = []
    if "volumes" in cfg:
        mounts, volumes, tmpfs_mounts = _canonical_volumes(cfg["volumes"], name=f"{name}.volumes")
        container["mounts"] = mounts
        container["tmpfs"] = tmpfs_mounts
    if "tmpfs" in cfg:
        container["tmpfs"] = container.get("tmpfs", []) + _standalone_tmpfs(cfg["tmpfs"], name=f"{name}.tmpfs")

    for field, converter in (
        ("cap_add", _capabilities),
        ("cap_drop", _capabilities),
        ("no_new_privileges", _as_bool),
        ("read_only", _as_bool),
    ):
        if field in cfg:
            container[field] = converter(cfg[field], name=f"{name}.{field}")

    if "healthcheck" in cfg:
        container["healthcheck"] = _healthcheck(cfg["healthcheck"], name=f"{name}.healthcheck")
        if container.get("notify_healthy") and container["healthcheck"]["command"] == "none":
            raise AnsibleFilterError(f"{name}.notify_healthy cannot use a disabled healthcheck")

    if "systemd" in cfg:
        container["systemd"] = _systemd(cfg["systemd"], name=f"{name}.systemd")
        if container["systemd"].get("manual_start") and deploy["execution"]["mode"] != "rootless":
            raise AnsibleFilterError(f"{name}.systemd.manual_start is only supported for rootless services")
    if "settings" in cfg:
        _as_mapping(cfg["settings"], name=f"{name}.settings")
        prepare = _as_mapping(cfg.get("application_prepare", {}), name=f"{name}.application_prepare")
        if prepare.get("handler") != "haproxy":
            raise AnsibleFilterError(f"{name}.settings requires the haproxy application preparation handler")

    secret_attachments: list[str] = []
    if cfg.get("secrets"):
        attachments = cfg["secrets"]
        if isinstance(attachments, str) or not isinstance(attachments, Iterable):
            raise AnsibleFilterError(f"{name}.secrets must be a list of value-free secret-name strings")
        for index, attachment in enumerate(attachments):
            if not isinstance(attachment, str) or not attachment.strip():
                raise AnsibleFilterError(f"{name}.secrets[{index}] is not supported by Podman; use a value-free secret-name string")
            if attachment.strip() not in secret_attachments:
                secret_attachments.append(attachment.strip())

    network = _named_networks(cfg["named_networks"], name=f"{name}.named_networks") if "named_networks" in cfg else None
    if network is not None and "network_mode" in container:
        raise AnsibleFilterError(f"{name}.named_networks cannot be combined with {name}.network_mode")
    if "sysctls" in cfg:
        container["sysctls"] = _wireguard_sysctls(cfg["sysctls"], name=name, execution=deploy["execution"], network=network)
    storage_binds = _guarded_storage_binds(storage, container.get("mounts", []), name=name, guarded_appdata=guarded_appdata)
    appdata_binds = []
    if appdata_guard:
        for mount in container.get("mounts", []):
            source = mount["source"]
            if not _canonical_absolute_path(source):
                raise AnsibleFilterError(f"{name}.volumes bind sources must be canonical absolute paths for guarded appdata")
            if _below(source, guarded_appdata):
                if not re.fullmatch(r"(/[A-Za-z0-9_.-]+)+", source):
                    raise AnsibleFilterError(f"{name}.volumes must use literal bind paths under the guarded appdata root")
                appdata_binds.append(source)
            elif (source == "/mnt" or _below(source, "/mnt")) and source not in storage_binds:
                raise AnsibleFilterError(f"{name}.volumes contains a /mnt bind outside guarded storage")
        appdata_paths.update(appdata_binds)
        appdata_paths.update(path for path in env_files if _below(path, guarded_appdata))
    postgres = _as_mapping(cfg["postgres"], name=f"{name}.postgres") if "postgres" in cfg else {}
    normalized_postgres_startup = _postgres_startup(
        postgres_startup,
        name=name,
        execution_mode=deploy["execution"]["mode"],
    )
    traefik = _as_mapping(cfg["traefik"], name=f"{name}.traefik") if "traefik" in cfg else {}

    _validate_rootless_subset(
        cfg,
        name=name,
        image=image,
        deploy=deploy,
        container=container,
        network=network,
        volumes=volumes,
        host_paths=host_paths,
        storage_binds=storage_binds,
        guarded_appdata=guarded_appdata,
    )

    return {
        "name": service_name,
        "unit_name": unit_name,
        "description": description,
        "image": image,
        "execution": deploy["execution"],
        "container": container,
        "env": environment,
        "env_files": env_files,
        "secrets": [],
        "secret_attachments": secret_attachments,
        "host_paths": host_paths,
        "appdata_zfs_preparation": [
            {**appdata_guard, "path": path, "mode": "--prepare-file" if path in appdata_files else "--prepare"}
            for path in sorted(appdata_paths)
        ],
        "appdata_zfs_copy_sources": appdata_copy_sources,
        "appdata_zfs_binds": [{**appdata_guard, "path": path} for path in sorted(set(appdata_binds))],
        "network": network,
        "volumes": volumes,
        "postgres": postgres,
        "postgres_startup": normalized_postgres_startup,
        "traefik": traefik,
    }


class FilterModule:
    """Register Podman normalization and policy filters with Ansible."""

    def filters(self) -> dict[str, Any]:
        """Return all Jinja filters exposed by this plugin.

        Returns:
            A mapping exposing ``podman_service_normalize``,
            ``podman_env_file_key``, ``podman_env_file_value``,
            ``podman_image_reference_drift``, ``podman_secret_policy``,
            ``podman_secret_declarations``, ``podman_subid_range``, and
            ``podman_rootless_account_contract``,
            ``podman_rootless_pasta_config``, and
            ``podman_rootless_pasta_route_overlaps``.
        """
        return {
            "podman_service_normalize": podman_service_normalize,
            "podman_postgres_startup_target": podman_postgres_startup_target,
            "podman_env_file_key": podman_env_file_key,
            "podman_env_file_value": podman_env_file_value,
            "podman_quadlet_argv": podman_quadlet_argv,
            "podman_dotenv": podman_dotenv,
            "podman_image_reference_drift": podman_image_reference_drift,
            "podman_secret_policy": podman_secret_policy,
            "podman_secret_declarations": podman_secret_declarations,
            "podman_host_zfs_paths": podman_host_zfs_paths,
            "podman_subid_range": podman_subid_range,
            "podman_rootless_account_contract": podman_rootless_account_contract,
            "podman_rootless_pasta_config": podman_rootless_pasta_config,
            "podman_rootless_pasta_route_overlaps": podman_rootless_pasta_route_overlaps,
        }
