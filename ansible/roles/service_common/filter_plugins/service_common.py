"""Validate and normalize runtime-neutral service data for Ansible roles.

The ``service_common`` role uses these filters to prepare environment values,
Infisical lookup declarations and check-mode stand-ins, PostgreSQL connection
metadata, and Traefik rendering context before Docker or Podman adapters perform
runtime-specific materialization. Secret values are never included in errors.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from ansible.errors import AnsibleFilterError

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESOURCE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MODE_RE = re.compile(r"^0[0-7]{3}$")


def _mapping(value: Any, *, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise AnsibleFilterError(f"{name} must be a mapping")
    return value


def _text(value: Any) -> str:
    return str(value or "").strip()


def _strict_bool(value: Any, *, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in {0, 1}:
            return bool(value)
        raise AnsibleFilterError(f"{name} must be a boolean or integer 0/1, got {value!r}")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "on", "1"}:
            return True
        if normalized in {"false", "no", "off", "0"}:
            return False
    raise AnsibleFilterError(f"{name} must be a strict boolean value, got {value!r}")


def _nonempty_text(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnsibleFilterError(f"{name} must be a non-empty string")
    return value.strip()


def _resource_name(value: Any, *, name: str) -> str:
    result = _nonempty_text(value, name=name)
    if not _RESOURCE_NAME_RE.fullmatch(result):
        raise AnsibleFilterError(f"{name} must be a valid runtime resource name matching {_RESOURCE_NAME_RE.pattern}")
    return result


def _numeric_id(value: Any, *, name: str) -> str:
    # Native Ansible templating may return inventory UID/GID values as integers.
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return str(value)
    if not isinstance(value, str) or not value.strip().isdigit():
        raise AnsibleFilterError(f"{name} must be a numeric string or non-negative integer")
    return value.strip()


def _mode(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not _MODE_RE.fullmatch(value):
        raise AnsibleFilterError(f'{name} must be a quoted four-digit octal mode such as "0400"')
    return value


def _absolute_target(value: Any, *, name: str, default: str) -> str:
    target = default if value is None else _nonempty_text(value, name=name)
    if not posixpath.isabs(target):
        raise AnsibleFilterError(f"{name} must be an absolute path")
    return target


def _secret_update_policy(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or value not in {"preserve", "reconcile"}:
        raise AnsibleFilterError(f'{name} must be exactly "preserve" or "reconcile"')
    return value


def _canonical_secret(value: Any, *, var: str, name: str) -> dict[str, Any]:
    secret = _mapping(value, name=name)
    if "runtime_options" in secret:
        raise AnsibleFilterError(f"{name}.runtime_options is deprecated; use {name}.update_policy")
    unsupported = set(secret) - {"name", "target", "uid", "gid", "mode", "update_policy"}
    if unsupported:
        raise AnsibleFilterError(f"{name} contains unsupported fields: {', '.join(sorted(unsupported))}")
    resource_name = _resource_name(secret.get("name"), name=f"{name}.name")
    result: dict[str, Any] = {
        "name": resource_name,
        "var": var,
        "target": _absolute_target(
            secret.get("target"),
            name=f"{name}.target",
            default=f"/run/secrets/{resource_name}",
        ),
        "update_policy": _secret_update_policy(
            secret.get("update_policy", "preserve"),
            name=f"{name}.update_policy",
        ),
        "origins": ["canonical"],
    }
    for field, converter in (("uid", _numeric_id), ("gid", _numeric_id), ("mode", _mode)):
        if field in secret:
            result[field] = converter(secret[field], name=f"{name}.{field}")
    return result


def _identifier(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnsibleFilterError(f"{name} must be a non-empty identifier")
    result = value.strip()
    if not _IDENTIFIER_RE.fullmatch(result):
        raise AnsibleFilterError(f"{name} must match {_IDENTIFIER_RE.pattern}")
    return result


def _environment_key(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not _ENV_KEY_RE.fullmatch(value):
        raise AnsibleFilterError(f"{name} must match {_ENV_KEY_RE.pattern}")
    return value


def _environment_scalar(value: Any, *, name: str) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if not isinstance(value, str):
        raise AnsibleFilterError(f"{name} must be a string, integer, boolean, null, or a supported typed mapping")
    if any(character in value for character in ("\r", "\n", "\0")):
        raise AnsibleFilterError(f"{name} must not contain carriage returns, line feeds, or NUL bytes")
    return value


def _declared_infisical_vars(config: Any) -> set[str]:
    config_mapping = _mapping(config, name="service_common_infisical_config")
    secrets_map = config_mapping.get("secrets_map", [])
    if not isinstance(secrets_map, list):
        raise AnsibleFilterError("service_common_infisical_config.secrets_map must be a list")
    declared: set[str] = set()
    for index, entry in enumerate(secrets_map):
        item_name = f"service_common_infisical_config.secrets_map[{index}]"
        entry_mapping = _mapping(entry, name=item_name)
        var = _identifier(entry_mapping.get("var"), name=f"{item_name}.var")
        if var in declared:
            raise AnsibleFilterError(f"duplicate Infisical var {var!r}")
        declared.add(var)
    return declared


def _template_parts(value: Any, *, name: str) -> list[tuple[str, str]]:
    if not isinstance(value, str):
        raise AnsibleFilterError(f"{name} must be a string")
    parts: list[tuple[str, str]] = []
    literal: list[str] = []
    index = 0
    while index < len(value):
        character = value[index]
        if character != "$":
            literal.append(character)
            index += 1
            continue
        if index + 1 < len(value) and value[index + 1] == "$":
            literal.append("$")
            index += 2
            continue
        if index + 1 >= len(value) or value[index + 1] != "{":
            raise AnsibleFilterError(f"{name} contains an unescaped dollar sign; use $$ for a literal dollar")
        closing = value.find("}", index + 2)
        if closing < 0:
            raise AnsibleFilterError(f"{name} contains a malformed ${{...}} reference")
        reference = value[index + 2 : closing]
        reference = _identifier(reference, name=f"{name} reference")
        if literal:
            parts.append(("literal", "".join(literal)))
            literal = []
        parts.append(("reference", reference))
        index = closing + 1
    if literal:
        parts.append(("literal", "".join(literal)))
    return parts


def _referenced_value(var: str, values: Mapping[str, Any], config: Mapping[str, Any], *, name: str) -> Any:
    if var not in values:
        raise AnsibleFilterError(f"{name} references declared Infisical var {var!r}, but no fetched value is available")
    value = values[var]
    _environment_scalar(value, name=f"{name} resolved value")
    if config.get("fail_on_empty", True) and not str(value if value is not None else "").strip():
        raise AnsibleFilterError(f"{name} resolved to an empty value while fail_on_empty is enabled")
    return value


def service_common_environment_normalize(environment: Any, config: Any) -> dict[str, Any]:
    """Validate canonical environment declarations without resolving secrets.

    Scalar values may be strings, integers, booleans, or null. Typed mappings
    must contain exactly one ``value_from.infisical`` reference or one
    ``value_template`` string using ``${var}`` references; ``$$`` escapes a
    literal dollar. Every referenced variable must be declared by the supplied
    Infisical configuration.

    Args:
        environment: Mapping of environment keys to scalar or typed values.
        config: Infisical configuration containing a ``secrets_map`` list.

    Returns:
        A new validated environment mapping retaining typed declarations for a
        later resolution pass.

    Raises:
        AnsibleFilterError: If mappings, keys, scalar values, typed declaration
            shapes, template syntax, declarations, or references are invalid.

    Note:
        Inputs are not mutated and no external lookup is performed.
    """
    environment_mapping = _mapping(environment, name="service_common_environment")
    declared = _declared_infisical_vars(config)
    result: dict[str, Any] = {}
    for raw_key, raw_value in environment_mapping.items():
        key = _environment_key(raw_key, name="service_common_environment key")
        item_name = f"service_common_environment.{key}"
        if not isinstance(raw_value, Mapping):
            result[key] = _environment_scalar(raw_value, name=item_name)
            continue
        fields = set(raw_value)
        if fields == {"value_from"}:
            value_from = _mapping(raw_value["value_from"], name=f"{item_name}.value_from")
            if set(value_from) != {"infisical"}:
                unsupported = sorted(set(value_from) - {"infisical"})
                if unsupported:
                    raise AnsibleFilterError(f"{item_name}.value_from contains unsupported sources: {unsupported}")
                raise AnsibleFilterError(f"{item_name}.value_from must contain exactly one infisical source")
            var = _identifier(value_from["infisical"], name=f"{item_name}.value_from.infisical")
            if var not in declared:
                raise AnsibleFilterError(f"{item_name} references undeclared Infisical var {var!r}")
            result[key] = {"value_from": {"infisical": var}}
            continue
        if fields == {"value_template"}:
            template = raw_value["value_template"]
            parts = _template_parts(template, name=f"{item_name}.value_template")
            references = [content for kind, content in parts if kind == "reference"]
            if not references:
                raise AnsibleFilterError(f"{item_name}.value_template must contain at least one ${{variable_name}} reference")
            undeclared = [var for var in references if var not in declared]
            if undeclared:
                raise AnsibleFilterError(f"{item_name} references undeclared Infisical var {undeclared[0]!r}")
            result[key] = {"value_template": template}
            continue
        if "value_from" in fields and "value_template" in fields:
            raise AnsibleFilterError(f"{item_name} cannot contain both value_from and value_template")
        allowed = {"value_from", "value_template"}
        unsupported = sorted(fields - allowed)
        if unsupported:
            raise AnsibleFilterError(f"{item_name} contains unsupported fields: {unsupported}")
        raise AnsibleFilterError(f"{item_name} must contain exactly one of value_from or value_template")
    return result


def service_common_environment_resolve(environment: Any, values: Any, config: Any) -> dict[str, Any]:
    """Resolve validated environment references from fetched Infisical values.

    Direct ``value_from`` entries retain the referenced scalar type. Template
    references are rendered to text: null becomes empty text, booleans become
    lowercase ``true``/``false``, and other scalar values use ``str``.

    Args:
        environment: Canonical environment declaration mapping.
        values: Mapping of declared Infisical variable names to fetched values.
        config: Infisical configuration controlling declarations and
            ``fail_on_empty``.

    Returns:
        A new environment mapping containing only resolved scalar values.

    Raises:
        AnsibleFilterError: If normalization fails, value/config inputs are not
            mappings, a referenced value is unavailable or invalid, or an empty
            value is forbidden.

    Note:
        Inputs are not mutated and the filter performs no external lookup.
    """
    config_mapping = _mapping(config, name="service_common_infisical_config")
    values_mapping = _mapping(values, name="service_common_infisical_values")
    normalized = service_common_environment_normalize(environment, config_mapping)
    result: dict[str, Any] = {}
    for key, entry in normalized.items():
        item_name = f"service_common_environment.{key}"
        if not isinstance(entry, Mapping):
            result[key] = deepcopy(entry)
            continue
        if "value_from" in entry:
            var = entry["value_from"]["infisical"]
            result[key] = deepcopy(_referenced_value(var, values_mapping, config_mapping, name=item_name))
            continue
        rendered: list[str] = []
        for kind, content in _template_parts(entry["value_template"], name=f"{item_name}.value_template"):
            if kind == "literal":
                rendered.append(content)
                continue
            value = _referenced_value(content, values_mapping, config_mapping, name=item_name)
            if value is None:
                rendered.append("")
            elif isinstance(value, bool):
                rendered.append("true" if value else "false")
            else:
                rendered.append(str(value))
        result[key] = "".join(rendered)
    return result


def service_common_infisical_check_values(config: Any) -> dict[str, str]:
    """Build deterministic, non-sensitive Infisical values for check mode.

    Args:
        config: Normalized Infisical configuration with a ``secrets_map`` list.

    Returns:
        A variable-name-sorted mapping. Declarations with ``check_mode_value``
        use that non-empty stand-in; others use
        ``__CHECK_MODE_REDACTED_INFISICAL_<var>__``.

    Raises:
        AnsibleFilterError: If configuration/declaration shapes, variable names,
            explicit stand-ins, or uniqueness are invalid.

    Note:
        No lookup is performed and ``config`` is not mutated.
    """
    config_mapping = _mapping(config, name="service_common_infisical_config")
    secrets_map = config_mapping.get("secrets_map", [])
    if not isinstance(secrets_map, list):
        raise AnsibleFilterError("service_common_infisical_config.secrets_map must be a list")

    values: dict[str, str] = {}
    for index, entry in enumerate(secrets_map):
        item_name = f"service_common_infisical_config.secrets_map[{index}]"
        entry_mapping = _mapping(entry, name=item_name)
        var = _identifier(entry_mapping.get("var"), name=f"{item_name}.var")
        if var in values:
            raise AnsibleFilterError(f"duplicate Infisical var {var!r}")
        values[var] = (
            _nonempty_text(entry_mapping["check_mode_value"], name=f"{item_name}.check_mode_value")
            if "check_mode_value" in entry_mapping
            else f"__CHECK_MODE_REDACTED_INFISICAL_{var}__"
        )
    return {var: values[var] for var in sorted(values)}


def service_common_postgres_operator_interpreter(enabled: Any, current: Any) -> str:
    """Opt only the delegated database module into the prepared native context."""
    if type(enabled) is not bool:
        raise AnsibleFilterError("service_common_postgres_operator_context must be a strict boolean")
    return (
        "/usr/local/libexec/skynet-mgt-operator/postgres-python"
        if enabled
        else _nonempty_text(current, name="controller ansible_python_interpreter")
    )


def _postgres_config_base(
    postgres: Any,
    controller_host: Any,
    inventory_hosts: Any,
    *,
    implicit_startup_readiness: bool = False,
) -> dict[str, Any]:
    """Validate shared PostgreSQL declaration fields and resolve its target."""
    config = _mapping(postgres, name="service_common_service.postgres")
    unsupported = set(config) - {
        "enable",
        "client",
        "databases",
        "port",
        "user_var",
        "password_var",
        "host",
        "host_inventory",
        "startup_readiness",
    }
    if unsupported:
        raise AnsibleFilterError(f"service_common_service.postgres contains unsupported fields: {', '.join(sorted(unsupported))}")

    enabled = _strict_bool(config.get("enable", False), name="service_common_service.postgres.enable")
    client = _strict_bool(config.get("client", False), name="service_common_service.postgres.client")
    if "startup_readiness" in config:
        startup_readiness = _strict_bool(
            config["startup_readiness"],
            name="service_common_service.postgres.startup_readiness",
        )
    elif implicit_startup_readiness:
        startup_readiness = enabled
    else:
        startup_readiness = False
    raw_databases = config.get("databases", [])
    if isinstance(raw_databases, str):
        databases = [_nonempty_text(raw_databases, name="service_common_service.postgres.databases")]
    elif isinstance(raw_databases, Sequence):
        databases = [
            _nonempty_text(database, name=f"service_common_service.postgres.databases[{index}]")
            for index, database in enumerate(raw_databases)
        ]
    else:
        raise AnsibleFilterError("service_common_service.postgres.databases must be a non-empty string or list")
    if enabled and not databases:
        raise AnsibleFilterError("service_common_service.postgres.databases must be non-empty when enabled")

    port = config.get("port", 5432)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise AnsibleFilterError("service_common_service.postgres.port must be an integer from 1 through 65535")

    user_var = _identifier(config.get("user_var", "postgres_user"), name="service_common_service.postgres.user_var")
    password_var = _identifier(
        config.get("password_var", "postgres_pass"),
        name="service_common_service.postgres.password_var",
    )

    if "host" in config and "host_inventory" in config:
        raise AnsibleFilterError("service_common_service.postgres.host and host_inventory are mutually exclusive")

    result: dict[str, Any] = {
        "enable": enabled,
        "client": client,
        "startup_readiness": startup_readiness,
        "databases": databases,
        "port": port,
        "user_var": user_var,
        "password_var": password_var,
    }
    if "host" in config:
        result["host"] = _nonempty_text(config["host"], name="service_common_service.postgres.host")
    else:
        host_inventory = _nonempty_text(
            config.get("host_inventory", controller_host),
            name="service_common_service.postgres.host_inventory",
        )
        result["host_inventory"] = host_inventory
        if enabled or startup_readiness:
            hosts = _mapping(inventory_hosts, name="hostvars")
            if host_inventory not in hosts:
                raise AnsibleFilterError(f"PostgreSQL inventory host {host_inventory!r} is not in hostvars")
            host_config = _mapping(hosts[host_inventory], name=f"hostvars[{host_inventory!r}]")
            result["host"] = _nonempty_text(
                host_config.get("local_ip"),
                name=f"hostvars[{host_inventory!r}].local_ip",
            )
    return result


def service_common_postgres_startup_target(
    postgres: Any,
    controller_host: Any,
    inventory_hosts: Any,
    *,
    implicit_startup_readiness: bool = False,
) -> dict[str, Any]:
    """Resolve the bounded rootless startup readiness target for PostgreSQL.

    ``implicit_startup_readiness`` opts into the default ``enable`` behaviour
    for runtimes that support the startup guard (rootless Podman). Callers for
    other runtime modes leave it false unless the declaration explicitly sets
    ``startup_readiness: true``.

    Returns an empty mapping when startup readiness is disabled. Otherwise
    the resolved provider address and port are returned for the runtime adapter
    to render into its startup guard.
    """
    if type(implicit_startup_readiness) is not bool:
        raise AnsibleFilterError("service_common_postgres_startup_target implicit_startup_readiness must be boolean")
    normalized = _postgres_config_base(
        postgres,
        controller_host,
        inventory_hosts,
        implicit_startup_readiness=implicit_startup_readiness,
    )
    if not normalized["startup_readiness"]:
        return {}
    return {"host": normalized["host"], "port": normalized["port"]}


def service_common_postgres_normalize(
    postgres: Any,
    controller_host: Any,
    inventory_hosts: Any,
    infisical_values: Any,
    check_mode: Any = False,
) -> dict[str, Any]:
    """Validate PostgreSQL preparation settings and resolve connection metadata.

    Explicit ``host`` is mutually exclusive with ``host_inventory``. Without an
    explicit host, enabled configurations resolve ``local_ip`` from the
    requested inventory host, which defaults to ``controller_host``. Credential
    variable names default to ``postgres_user`` and ``postgres_pass`` and must
    exist in current-service Infisical values; live mode additionally requires
    non-empty values. Credential values are not returned.

    Args:
        postgres: PostgreSQL service declaration mapping.
        controller_host: Default inventory hostname for PostgreSQL resolution.
        inventory_hosts: Host-variable mapping used to resolve ``local_ip``.
        infisical_values: Current-service mapping used only to validate required
            credential variable presence and, outside check mode, content.
        check_mode: Strict boolean-like flag allowing stand-in credential values.

    Returns:
        A normalized mapping containing enabled state, databases, port,
        credential variable names, startup readiness, and explicit or resolved
        host metadata.

    Raises:
        AnsibleFilterError: If unsupported fields, booleans, databases, port,
            credential identifiers, host selection, inventory data, or required
            credential references are invalid.

    Note:
        Inputs are not mutated, and no database or secret service is contacted.
    """
    result = _postgres_config_base(postgres, controller_host, inventory_hosts)
    is_check_mode = _strict_bool(check_mode, name="ansible_check_mode")
    if result["enable"]:
        values = _mapping(infisical_values, name="service_common_infisical_values")
        for field, var in (("user_var", result["user_var"]), ("password_var", result["password_var"])):
            if var not in values:
                raise AnsibleFilterError(f"service_common_service.postgres.{field} references undeclared Infisical value {var!r}")
            if not is_check_mode and not str(values[var] if values[var] is not None else "").strip():
                raise AnsibleFilterError(f"service_common_service.postgres.{field} references empty Infisical value {var!r}")

    return result


def service_common_infisical_normalize(
    secrets_map: Any,
    fail_on_empty: Any = True,
) -> dict[str, Any]:
    """Normalize Infisical lookups and runtime-neutral secret declarations.

    Args:
        secrets_map: List of lookup mappings containing ``var``, ``path``, and
            ``name``, with optional ``check_mode_value`` and canonical ``secret``.
        fail_on_empty: Strict boolean-like policy for required fetched values.

    Returns:
        A mapping containing normalized value-free ``secrets_map`` entries, a
        list of ``secret_declarations`` unique by runtime resource name, and
        normalized ``fail_on_empty``. Secret declarations include their source
        variable, absolute target, optional numeric UID/GID and quoted mode,
        update policy and canonical origin metadata.

    Raises:
        AnsibleFilterError: If lookup or secret fields have invalid shapes,
            unsupported keys, empty/duplicate variables, invalid targets or
            metadata, conflicting resource declarations, or invalid policy.

    Note:
        Inputs are not mutated, secret values are not accepted, and no external
        lookup is performed.
    """
    if not isinstance(secrets_map, list):
        raise AnsibleFilterError("service_common_infisical_secrets_map must be a list")

    normalized: list[dict[str, str]] = []
    declarations: dict[str, dict[str, Any]] = {}
    seen_vars: set[str] = set()
    for index, entry in enumerate(secrets_map):
        item_name = f"service_common_infisical_secrets_map[{index}]"
        if not isinstance(entry, Mapping):
            raise AnsibleFilterError(f"{item_name} must be a mapping")
        item: dict[str, str] = {}
        unsupported_entry = set(entry) - {"var", "path", "name", "check_mode_value", "secret"}
        if unsupported_entry:
            raise AnsibleFilterError(f"{item_name} contains unsupported fields: {', '.join(sorted(unsupported_entry))}")
        for field in ("var", "path", "name"):
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                raise AnsibleFilterError(f"{item_name}.{field} must be a non-empty string")
            item[field] = value.strip()
        if "check_mode_value" in entry:
            item["check_mode_value"] = _nonempty_text(
                entry["check_mode_value"],
                name=f"{item_name}.check_mode_value",
            )
        item["var"] = _identifier(item["var"], name=f"{item_name}.var")
        if item["var"] in seen_vars:
            raise AnsibleFilterError(f"duplicate Infisical var {item['var']!r}")
        seen_vars.add(item["var"])
        normalized.append(item)

        declaration = None
        if "secret" in entry:
            declaration = _canonical_secret(entry["secret"], var=item["var"], name=f"{item_name}.secret")
        if declaration is not None:
            existing = declarations.get(declaration["name"])
            if existing is not None and existing != declaration:
                raise AnsibleFilterError(f"conflicting secret declaration for {declaration['name']!r}")
            declarations[declaration["name"]] = declaration

    return {
        "secrets_map": normalized,
        "secret_declarations": list(declarations.values()),
        "fail_on_empty": _strict_bool(
            fail_on_empty,
            name="service_common_infisical_fail_on_empty",
        ),
    }


def service_common_infisical_finalize(values: Any, config: Any) -> dict[str, Any]:
    """Restrict fetched values to declarations and enforce empty-value policy.

    Args:
        values: Mapping of fetched values keyed by declaration variable.
        config: Infisical configuration revalidated by the normalization filter.

    Returns:
        A mapping in declaration order containing one entry per declared
        variable. Missing values become empty strings when ``fail_on_empty`` is
        false; extra fetched values are omitted.

    Raises:
        AnsibleFilterError: If inputs or declarations are invalid, declarations
            conflict, or required variables are missing or empty. Failure text
            lists variable names only, never values.

    Note:
        Input mappings are not mutated; returned value objects are not deep-copied.
    """
    values = _mapping(values, name="service_common_infisical_values")
    config = _mapping(config, name="service_common_infisical_config")
    normalized = service_common_infisical_normalize(
        config.get("secrets_map"),
        config.get("fail_on_empty"),
    )
    result: dict[str, Any] = {}
    invalid_vars: list[str] = []
    for entry in normalized["secrets_map"]:
        value = values.get(entry["var"], "")
        if normalized["fail_on_empty"] and not str(value if value is not None else "").strip():
            invalid_vars.append(entry["var"])
        result[entry["var"]] = value
    if invalid_vars:
        raise AnsibleFilterError(f"Infisical returned missing or empty values for declaration vars: {', '.join(invalid_vars)}")
    return result


def _target_hosts(value: Any) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise AnsibleFilterError("service_common_target_hosts must be a list")
    return [_text(item) for item in value if _text(item)]


def service_common_traefik_context(
    service: Mapping[str, Any],
    name: str,
    target_hosts: Sequence[str],
    internal_zone: str,
    inventory_hosts: Mapping[str, Any],
) -> dict[str, Any]:
    """Build runtime-neutral values for a Traefik dynamic-config template.

    Routes use the explicit internal zone and private HTTPS entrypoint. Backend
    URLs may be supplied directly; otherwise service mode addresses the service
    name and host mode resolves an explicit host, inventory host, or first
    common target host. Optional Authelia, middleware, header, and Theme Park
    settings are normalized into template fields.

    Args:
        service: Effective service mapping containing a ``traefik`` section.
        name: Required effective service name.
        target_hosts: Ordered common target hosts used as a host-backend fallback.
        internal_zone: Default private DNS zone.
        inventory_hosts: Host-variable mapping used to resolve backend
            inventory ``local_ip`` values.

    Returns:
        A new mapping consumed by the common Traefik dynamic-file template.

    Raises:
        AnsibleFilterError: If mappings, name, exposure, zone, port, backend
            mode/host resolution, target hosts, or Theme Park data are invalid.

    Note:
        Inputs are not mutated and no DNS, inventory API, or backend is contacted.
    """
    service = _mapping(service, name="service_common_service")
    traefik = _mapping(service.get("traefik", {}), name="service_common_service.traefik")
    inventory_hosts = _mapping(inventory_hosts, name="hostvars")
    name = _text(name)
    if not name:
        raise AnsibleFilterError("service_common_name must be non-empty")

    exposure = _text(traefik.get("exposure", "private")) or "private"
    if exposure != "private":
        raise AnsibleFilterError("traefik.exposure must be private")

    entrypoint = _text(traefik.get("entrypoint")) or "https_private"
    if entrypoint != "https_private":
        raise AnsibleFilterError("traefik.entrypoint must be https_private")

    if "internal_api" in traefik or "internal_api_rules" in traefik:
        raise AnsibleFilterError("traefik.internal_api and traefik.internal_api_rules are no longer supported")

    configured_zone_raw = _text(traefik.get("zone"))
    if configured_zone_raw and not configured_zone_raw.strip("."):
        raise AnsibleFilterError("service_common_service.traefik.zone must not be dot-only")
    configured_zone = configured_zone_raw.rstrip(".")
    internal_zone = _text(internal_zone).rstrip(".")
    if not configured_zone and not internal_zone:
        raise AnsibleFilterError("service_common_traefik_internal_zone or traefik.zone is required")
    zone = configured_zone or internal_zone
    address = f"{_text(traefik.get('subdomain')) or name}.{zone}"

    try:
        port = int(traefik.get("port"))
    except (TypeError, ValueError):
        raise AnsibleFilterError("traefik.port must be a positive integer") from None
    if port < 1:
        raise AnsibleFilterError("traefik.port must be a positive integer")

    backend_mode = _text(traefik.get("backend_mode", "service")) or "service"
    if backend_mode not in {"host", "service"}:
        raise AnsibleFilterError("traefik.backend_mode must be host or service")
    backend_url = _text(traefik.get("backend_url"))
    backend_host = ""

    if not backend_url:
        if backend_mode == "host":
            backend_host = _text(traefik.get("backend_host"))
            if not backend_host:
                hosts = _target_hosts(target_hosts)
                backend_inventory = _text(traefik.get("backend_host_inventory"))
                if not backend_inventory and hosts:
                    backend_inventory = hosts[0]
                if not backend_inventory:
                    raise AnsibleFilterError(
                        "host backend requires traefik.backend_host, traefik.backend_host_inventory, or a common target host"
                    )
                if backend_inventory not in inventory_hosts:
                    raise AnsibleFilterError(f"Traefik backend inventory host {backend_inventory!r} is not in hostvars")
                backend_host_vars = _mapping(
                    inventory_hosts[backend_inventory],
                    name=f"hostvars[{backend_inventory!r}]",
                )
                backend_host = _text(backend_host_vars.get("local_ip"))
                if not backend_host:
                    raise AnsibleFilterError(f"hostvars[{backend_inventory!r}].local_ip is required for a host backend")
        else:
            backend_host = name
        backend_scheme = _text(traefik.get("backend_scheme", "http")) or "http"
        backend_url = f"{backend_scheme}://{backend_host}:{port}"

    themepark = traefik.get("themepark", {}) or {}
    themepark = _mapping(themepark, name="service_common_service.traefik.themepark")
    theme_app = _text(themepark.get("app"))
    theme = _text(themepark.get("theme"))
    theme_enabled = bool(theme_app and theme)
    return {
        "name": name,
        "entrypoint": entrypoint,
        "address": address,
        "authelia_enabled": _text(traefik.get("sso")) == "authelia",
        "middleware_chain": _text(traefik.get("middleware_chain")) or f"{name}-private-ui-chain",
        "headers_middleware": _text(traefik.get("headers_middleware")) or "secure-headers@file",
        "theme_enabled": theme_enabled,
        "theme_app": theme_app,
        "theme": theme,
        "backend_url": backend_url,
    }


def service_common_files_changed(results: Any, loop_var: str, declaration_key: str | None = None) -> bool:
    """Return whether a managed application file requiring restart changed.

    Metadata tasks loop over earlier stat results; declaration_key unwraps the
    original declaration rather than treating a route-only update as a restart.
    """
    for result in results.get("results", []):
        declaration = result.get(loop_var, {})
        if declaration_key is not None:
            declaration = declaration.get(declaration_key, {})
        if result.get("changed", False) and declaration.get("restart", True):
            return True
    return False


def service_common_file_policy(service: Any) -> bool:
    """Validate restart policy before filesystem preparation."""
    service = _mapping(service, name="service_common_service")
    for field in ("copies", "templates"):
        declarations = service.get(field, [])
        if not isinstance(declarations, list):
            raise AnsibleFilterError(f"{field} must be a list of managed file declarations")
        for declaration in declarations:
            if not isinstance(declaration, Mapping) or not isinstance(declaration.get("restart", True), bool):
                raise AnsibleFilterError(f"{field} declarations must be mappings with boolean restart policy")
    return True


_OPERATIONAL_ACL_INPUTS = {
    "mgt_receivers": "services_mgt_receiver_acl_ready",
    "mgt_backends": "services_mgt_backend_acl_ready",
    "worker_backends": "services_worker_backend_acl_ready",
    "bootstrap": "services_bootstrap_acl_ready",
}


def service_common_requirements_normalize(value: Any) -> dict[str, Any]:
    """Validate value-free operational requirements independently of selectors."""
    requirements = _mapping(value, name="operational_requirements")
    if set(requirements) - {"acl", "ownership_transition", "restored_data"}:
        raise AnsibleFilterError("operational_requirements contains unsupported fields")
    acl = requirements.get("acl", [])
    if not isinstance(acl, list) or any(not isinstance(scope, str) or scope not in _OPERATIONAL_ACL_INPUTS for scope in acl):
        raise AnsibleFilterError("operational_requirements.acl must be a list of supported ACL scopes")
    ownership = requirements.get("ownership_transition", False)
    if not isinstance(ownership, bool):
        raise AnsibleFilterError("operational_requirements.ownership_transition must be a boolean")
    restored = requirements.get("restored_data", False)
    if not isinstance(restored, bool):
        raise AnsibleFilterError("operational_requirements.restored_data must be a boolean")
    if restored and not ownership:
        raise AnsibleFilterError("operational_requirements.restored_data requires ownership_transition: true")
    return {"acl": list(dict.fromkeys(acl)), "ownership_transition": ownership, "restored_data": restored}


def service_common_firewall_normalize(value: Any) -> dict[str, Any]:
    """Validate runtime-neutral firewall egress metadata before planning."""
    firewall = _mapping(value, name="firewall")
    unsupported = set(firewall) - {"egress"}
    if unsupported:
        raise AnsibleFilterError(f"firewall contains unsupported fields: {', '.join(sorted(unsupported))}")
    egress = firewall.get("egress", [])
    if not isinstance(egress, list):
        raise AnsibleFilterError("firewall.egress must be a list")
    normalized = []
    seen = set()
    for index, item in enumerate(egress):
        item_name = f"firewall.egress[{index}]"
        declaration = _mapping(item, name=item_name)
        if set(declaration) != {"name", "port", "group"}:
            raise AnsibleFilterError(f"{item_name} must contain exactly name, port and group")
        name = _resource_name(declaration["name"], name=f"{item_name}.name")
        port = declaration["port"]
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise AnsibleFilterError(f"{item_name}.port must be an integer from 1 through 65535")
        group = _nonempty_text(declaration["group"], name=f"{item_name}.group")
        if not _RESOURCE_NAME_RE.fullmatch(group):
            raise AnsibleFilterError(f"{item_name}.group must be a valid inventory group name")
        key = (name, port, group)
        if key in seen:
            raise AnsibleFilterError(f"{item_name} duplicates an earlier egress declaration")
        seen.add(key)
        normalized.append({"name": name, "port": port, "group": group})
    return {"egress": normalized}


def service_common_requirements_metadata(service: Any, name: str) -> dict[str, Any]:
    """Project only value-free runtime/endpoint and ownership declarations."""
    service = _mapping(service, name="service_common_service")
    result = {
        key: service[key]
        for key in ("runtime", "image", "stack", "user", "ports", "volumes", "named_networks", "network_mode")
        if key in service
    }
    if "firewall" in service:
        result["firewall"] = service_common_firewall_normalize(service["firewall"])
    if "paths" in service:
        result["paths"] = [
            {key: path[key] for key in ("path", "state", "owner", "group", "mode") if key in path} for path in service["paths"]
        ]
    if "runtime" not in result and service.get("deploy", {}).get("execution"):
        result["runtime"] = "podman"
    if "host_listeners" in service:
        result["host_listeners"] = service["host_listeners"]
    result["name"] = service.get("name", name)
    result["operational_requirements"] = service_common_requirements_normalize(service.get("operational_requirements", {}))
    for section, keys in {
        "deploy": ("type", "mode", "hosts", "constraints", "execution"),
        "traefik": ("port", "backend_mode", "backend_host_inventory"),
        "postgres": ("enable", "client"),
        "application_prepare": ("handler",),
    }.items():
        value = _mapping(service.get(section, {}), name=section)
        result[section] = {key: value[key] for key in keys if key in value}
    return result


def service_common_requirements_proof(service: Any, name: str, proof: Any) -> bool:
    """Match this operation's saved prerequisite checks to the selected service.

    The proof is an in-memory result, not a durable acceptance record. Matching
    value-free service metadata allows recreate to reuse it after the old
    runtime stops, while rejecting reuse for another service or changed target.
    """
    return (
        isinstance(proof, Mapping)
        and isinstance(proof.get("acl"), list)
        and all(scope in _OPERATIONAL_ACL_INPUTS for scope in proof["acl"])
        and isinstance(proof.get("ownership_transition"), bool)
        and proof.get("metadata") == service_common_requirements_metadata(service, name)
    )


def service_common_requirements_validate(
    service: Any,
    name: str,
    action: str,
    acknowledgements: Any,
    check_mode: bool = False,
    execution_only: bool = False,
    proof: Any = None,
) -> bool:
    """Fail before mutation when an effective service's required inputs are absent.

    Check mode and read-only/removal operations validate declarations without
    requiring deployment acknowledgements. Explicit account preparation does
    likewise, and remains restricted to deploy/update/bootstrap operations.
    Errors contain input names only, never acknowledgement values.
    """
    service = _mapping(service, name="service_common_service")
    requirements = service_common_requirements_normalize(service.get("operational_requirements", {}))
    name = _nonempty_text(name, name="service_common_name")
    if action not in {"deploy", "update", "recreate", "bootstrap", "remove", "drift"}:
        raise AnsibleFilterError("operational requirements need a supported service action")
    if not isinstance(check_mode, bool) or not isinstance(execution_only, bool):
        raise AnsibleFilterError("operational requirement planning options must be booleans")
    if execution_only and action not in {"deploy", "update", "bootstrap"}:
        raise AnsibleFilterError("account-only preparation requires deploy, update or bootstrap")
    if check_mode or execution_only or action in {"remove", "drift"}:
        return True
    inputs = _mapping(acknowledgements, name="operational acknowledgements")
    evidence = proof if service_common_requirements_proof(service, name, proof) else {}
    for scope in requirements["acl"]:
        variable = _OPERATIONAL_ACL_INPUTS[scope]
        if inputs.get(variable) is not None and not isinstance(inputs[variable], bool):
            raise AnsibleFilterError(f"{variable} must be a strict boolean when supplied")
        if scope in evidence.get("acl", []):
            continue
        if inputs.get(variable) is not True:
            raise AnsibleFilterError(f"{name} requires {variable}: true (a strict boolean) before live mutation")
    if requirements["ownership_transition"] and "services_rootless_data_ready" in inputs:
        readiness = inputs["services_rootless_data_ready"]
        if not isinstance(readiness, Mapping) or (name in readiness and not isinstance(readiness[name], bool)):
            raise AnsibleFilterError("services_rootless_data_ready must map actual service names to strict booleans")
    if requirements["ownership_transition"] and evidence.get("ownership_transition") is not True:
        readiness = inputs.get("services_rootless_data_ready", {})
        if not isinstance(readiness, Mapping) or readiness.get(name) is not True:
            raise AnsibleFilterError(
                f"{name} requires services_rootless_data_ready[{name}]: true (a strict boolean) after its ownership transition"
            )
    return True


_FILE_CONTEXT_PROTECTED = (
    "/etc",
    "/usr",
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/var/run",
    "/var/log",
    "/var/lib/docker",
    "/var/lib/containers",
)
_FILE_CONTEXT_BROAD = {"/", "/opt", "/srv", "/mnt", "/var", "/var/lib", "/home", "/root"}


def _file_context_path(value):
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value != posixpath.normpath(value)
        or any(c in value for c in "\n\r\x00:")
    ):
        raise AnsibleFilterError("File-context paths must be normalized absolute paths")
    if value in _FILE_CONTEXT_BROAD or any(value == root or value.startswith(root + "/") for root in _FILE_CONTEXT_PROTECTED):
        raise AnsibleFilterError(
            "Automatic file-context changes cannot target broad roots or system/runtime paths; preserve an operator policy"
        )
    return value


def service_common_file_contexts(contexts, roots, resolved=None):
    """Validate generic filesystem label requests and their resolved containment."""
    if not isinstance(contexts, list) or not isinstance(roots, list):
        raise AnsibleFilterError("File contexts and their approved inventory roots must be lists")
    # An inventory root may be /opt, but it must never resolve to a system root.
    approved = []
    for root in roots:
        if not root:
            continue
        if (
            not isinstance(root, str)
            or not root.startswith("/")
            or root != posixpath.normpath(root)
            or root == "/"
            or ".." in root.split("/")
        ):
            raise AnsibleFilterError("File-context inventory roots must be normalized absolute directories")
        if any(c in root for c in "\n\r\x00:"):
            raise AnsibleFilterError("Inventory roots cannot contain control characters or mount delimiters")
        approved.append(root)
    if resolved is not None and (not isinstance(resolved, Mapping) or any(not isinstance(path, str) for path in resolved.values())):
        raise AnsibleFilterError("Resolved filesystem paths must be a mapping of strings")
    if not approved and contexts:
        raise AnsibleFilterError("Automatic file contexts require approved application/data roots from inventory")
    result = []
    for context in contexts:
        if not isinstance(context, Mapping) or set(context) != {"path", "setype", "selevel", "recurse"}:
            raise AnsibleFilterError("File contexts require path, setype, selevel and recurse only")
        path = _file_context_path(context["path"])
        if not isinstance(context["setype"], str) or not re.fullmatch(r"[A-Za-z0-9_]+_t", context["setype"]):
            raise AnsibleFilterError("File-context type must be a SELinux type name")
        if context["selevel"] != "s0" or type(context["recurse"]) is not bool:
            raise AnsibleFilterError("Shared file contexts require s0 and a strict recursive boolean")
        parents = [root for root in approved if path.startswith(root.rstrip("/") + "/")]
        if not parents:
            raise AnsibleFilterError(
                "Automatic labeling must stay strictly below an approved inventory root; preserve broad shared storage"
            )
        if resolved is not None:
            if any(key not in resolved for key in [path, *parents]):
                raise AnsibleFilterError("Every source and approved parent needs a fresh realpath result")
            actual = _file_context_path(resolved[path])
            if not any(actual.startswith(resolved[root].rstrip("/") + "/") for root in parents if resolved[root] != "/"):
                raise AnsibleFilterError("Resolved file-context source escapes its approved inventory root")
            for root in parents:
                canonical_root = resolved[root]
                if canonical_root == "/" or any(
                    canonical_root == protected or canonical_root.startswith(protected + "/") for protected in _FILE_CONTEXT_PROTECTED
                ):
                    raise AnsibleFilterError("Inventory root resolves into a protected system/runtime directory")
            path = actual
        result.append({**context, "path": path})
    return result


def service_common_file_context_local_conflicts(contexts, content):
    """Return local persistent fcontext mappings that overlap runtime-private paths.

    Private runtime relabeling uses exclusive MCS categories. A stale persistent
    local mapping for the same path, a descendant, or a recursive ancestor would
    silently compete with that isolation, so callers fail before mutating hosts.
    """
    if not isinstance(contexts, list):
        raise AnsibleFilterError("Private file contexts must be a list")
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise AnsibleFilterError("Local SELinux file-context content must be text")
    local_targets = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) >= 2:
            target = fields[0]
            normalized = target[:-5] if target.endswith("(/.*)?") else target
            normalized = re.sub(r"\\(.)", r"\1", normalized)
            local_targets[target] = normalized if normalized.startswith("/") else None
    conflicts = []
    for context in contexts:
        if not isinstance(context, Mapping) or "path" not in context:
            raise AnsibleFilterError("Private file contexts require a path")
        path = _file_context_path(context["path"])
        parts = [part for part in path.split("/") if part]
        patterns = {
            path,
            path + "(/.*)?",
            re.escape(path),
            re.escape(path) + "(/.*)?",
        }
        for index in range(1, len(parts)):
            prefix = "/" + "/".join(parts[:index])
            patterns.add(prefix + "(/.*)?")
            patterns.add(re.escape(prefix) + "(/.*)?")
        recurse = context.get("recurse") is True
        matches = set(local_targets) & patterns
        if recurse:
            descendant_prefix = path.rstrip("/") + "/"
            matches.update(
                target
                for target, normalized in local_targets.items()
                if normalized is not None and normalized.startswith(descendant_prefix)
            )
        for target in sorted(matches):
            conflicts.append({"path": path, "target": target})
    return conflicts


class FilterModule:
    """Register runtime-neutral service preparation filters with Ansible."""

    def filters(self) -> dict[str, Any]:
        """Return all Jinja filters exposed by this plugin.

        Returns:
            A mapping exposing ``service_common_environment_normalize``,
            ``service_common_environment_resolve``,
            ``service_common_infisical_check_values``,
            ``service_common_infisical_finalize``,
            ``service_common_infisical_normalize``,
            ``service_common_postgres_normalize``, and
            ``service_common_traefik_context``.
        """
        return {
            "service_common_file_contexts": service_common_file_contexts,
            "service_common_file_context_local_conflicts": service_common_file_context_local_conflicts,
            "service_common_firewall_normalize": service_common_firewall_normalize,
            "service_common_requirements_normalize": service_common_requirements_normalize,
            "service_common_requirements_validate": service_common_requirements_validate,
            "service_common_requirements_metadata": service_common_requirements_metadata,
            "service_common_requirements_proof": service_common_requirements_proof,
            "service_common_files_changed": service_common_files_changed,
            "service_common_file_policy": service_common_file_policy,
            "service_common_environment_normalize": service_common_environment_normalize,
            "service_common_environment_resolve": service_common_environment_resolve,
            "service_common_infisical_check_values": service_common_infisical_check_values,
            "service_common_infisical_finalize": service_common_infisical_finalize,
            "service_common_infisical_normalize": service_common_infisical_normalize,
            "service_common_postgres_normalize": service_common_postgres_normalize,
            "service_common_postgres_startup_target": service_common_postgres_startup_target,
            "service_common_postgres_operator_interpreter": service_common_postgres_operator_interpreter,
            "service_common_traefik_context": service_common_traefik_context,
        }
