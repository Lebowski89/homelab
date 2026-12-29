# Service-definition option reference

This is the authoritative author-facing reference for
`ansible/group_vars/all/services/*.yml`. It documents the schema implemented by
`service_catalog`, `service_common`, `service_prepare`, `docker_services`,
`podman_services`, and `native_services`. Generic Docker Compose or Podman
options are not supported unless they appear here.

The [style guide](../../../../docs/service-definition-style.md) defines the
preferred key order. Ordering is for readability; it does not change behavior.

> [!IMPORTANT]
> Every base service must declare `runtime: docker`, `runtime: podman` or
> `runtime: native`. There is no implicit Docker default. Container destinations must already provide
> their chosen runtime. Podman validates the complete effective declaration: changing only
> `runtime` is invalid while Docker-only or otherwise unsupported fields remain.

Native applications use a separate typed section within this same catalogue:

```yaml
node_exporter:
  enabled: true
  runtime: native
  tags: [node-exporter, monitoring]
  native:
    application: node_exporter
    config: # Complete application settings live in node_exporter.yml
      version: "1.10.1"
      # ... remaining declared settings
    update_policy: pinned
  deploy:
    hosts: tags_node_exporter
```

Supported applications are `alloy`, `node_exporter`, `keepalived` and `technitium`.
`native.config` accepts only that application's existing settings with its old
variable prefix removed (for example `alloy_native_loki_url` becomes `loki_url`).
All settings are required except Node Exporter's derived download/archive/checksum
fields. Existing prefixed host/extra-var overrides take precedence before default
templating; defined empty/false/numeric values never trigger fallback. Native
config target overrides replace each whole setting, including lists/maps.
`deploy.hosts` accepts an inventory hostname, group name, or a list mixing both.
The shared catalogue resolver expands groups and deduplicates concrete hostnames
in first-seen order. Selected enabled entries require valid non-empty placement;
unselected optional groups need not exist. Retired `deploy.host` and `deploy.group`
fields are rejected, including combinations with `deploy.hosts`. Native-only dispatch does not
require the container host/controller/Infisical contracts.

A native target of a container application inherits selection metadata and
operational requirements, discarding container-specific inputs; explicit container
fields are rejected. Existing container targets retain their normal merge rules.
No image, container secrets or container process commands are required or accepted.
Native protected listeners/callers currently require a missing host-listener
identity verifier and are rejected before mutation. See the
[native lifecycle guide](../../../../docs/ansible/native-services.md) for update
policies, removal ownership, resolver recovery, retained artifacts and OS limits.
The container options below apply to Docker/Podman targets.

## Contents

- [Service topology](#service-topology)
- [Schema fundamentals](#schema-fundamentals)
- [Defaults at a glance](#defaults-at-a-glance)
- [Identity and process](#identity-and-process)
- [Environment](#environment)
- [Infisical and native secrets](#infisical-and-native-secrets)
- [Connectivity](#connectivity)
- [Filesystem and storage](#filesystem-and-storage)
- [Devices and security](#devices-and-security)
- [Health checks](#health-checks)
- [Traefik](#traefik)
- [PostgreSQL](#postgresql)
- [Deployment and placement](#deployment-and-placement)
- [Podman systemd](#podman-systemd)
- [Application preparation](#application-preparation)
- [Actions and lifecycle](#actions-and-lifecycle)
- [Runtime compatibility](#runtime-compatibility)
- [Examples](#examples)
- [Removed and unsupported fields](#removed-and-unsupported-fields)

## Service topology

NetBox global Config Context is exposed by dynamic-inventory compose as four
canonical variables:

- `services_public_zone`: public website DNS zone used by Hugo.
- `services_internal_zone`: private application DNS zone.
- `services_lan_cidr`: primary private LAN CIDR used by service networking.
- `services_private_https_port`: client-facing private Traefik HTTPS port.

Service definitions, templates, and preparation handlers consume these normal
inventory variables. They must not read raw `config_context`, fetch DNS zones
from Infisical, or derive the internal zone as `int.` plus the public zone.
Infisical remains the source for credentials and other secret material. Direct
infrastructure, monitoring/control-plane, and self-healthcheck connections may
continue to use runtime-local addressing.

The actual LAN CIDR is supplied through the uncommitted
`terraform/netbox/private.auto.tfvars`, published through NetBox's global
`services` Config Context, and composed into inventory as `services_lan_cidr`.
Service definitions and templates must consume that variable instead of
hard-coding the LAN CIDR.

## Schema fundamentals

Each file is a YAML mapping. Its top-level key is the catalog name and its value
is the base declaration. A service with `targets` produces one selectable entry
per target; the base is not separately dispatched.

### Catalog and identity options

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `enabled` | Boolean-like | No | `true` | N/A | `service_catalog` | Includes or excludes the base. On a target, both base and target must be enabled. |
| `runtime` | String enum | Yes | None | N/A | `service_catalog` | Exactly `docker` or `podman`. A target inherits it and may override it. |
| `tags` | String or list of strings | No | `[]` | N/A | `service_catalog` | Adds selection tags. The catalog name is always added; a target also gains its target name. Duplicates are removed in first-seen order. |
| `name` | Non-empty resource-name string | No | Base catalog name or base-target role prefix | Both | `docker_services` / `podman_services` | Runtime service/container name. For Podman it consistently names `ContainerName=`, `.container`, `.env`, and the derived `.service`; it does not change catalog selection. |
| `description` | Non-empty string | No | `<name> Podman service` | Podman | `podman_services` | Text rendered as the Quadlet unit description. |
| `stack` | String | No | Effective service name | Docker | `docker_services` | Compose/Swarm project name. Standalone Docker adds its deploy host to the internal stack key. |
| `targets` | Mapping of target names to mappings | No | Absent | N/A | `service_catalog` | Named variants. Target order is selection order; nested `targets` are rejected. |
| `targets.<name>.enabled` | Boolean-like | No | `true` | N/A | `service_catalog` | Enables the target only when the base is also enabled. |
| `targets.<name>.runtime` | String enum | No | Base `runtime` | N/A | `service_catalog` | Changes the adapter for this target. Other fields use the same tables as a base service. |

Catalog booleans accept booleans, `0`/`1`, and case-insensitive
`true`/`false`, `yes`/`no`, and `on`/`off` strings. Prefer YAML booleans.

### Base-plus-target merge

`service_catalog_merge_target` is the only merger used by both adapters.

| Value | Merge behavior |
| ----- | -------------- |
| Mappings | Merge recursively; target leaves override base leaves. |
| Ordinary lists | Append-rp: base entries also present in the target are removed, then target entries are appended. Exact duplicates remain once. |
| Scalars or unlike types | Target replaces base. |
| `command` and `entrypoint` | Target replaces base, including list forms. |
| `healthcheck.test` | Target replaces the inherited test; other health fields merge. |
| `runtime` | Inherited unless explicitly overridden. |
| `targets` | Removed before dispatch. Nested targets are invalid. |

Selection uses lightweight metadata. The chosen configuration is materialized
once on its dispatch host immediately before common preflight and adapter
dispatch, so inventory-derived values resolve in the correct host context.
Managed Podman namespace planning adds only compact container-name, provider,
execution-mode, and host metadata to that selection; it never materializes the
full catalog on the controller.

### Host roles

| Host role | Derivation | Purpose |
| --------- | ---------- | ------- |
| Dispatch host | Docker Swarm: controller/primary manager. Docker standalone/Podman: the single host resolved from `deploy.hosts`. Native: each resolved host. | Owns current-service facts and runs common normalization plus adapter work. |
| Controller host | Orchestration-provided `service_common_controller_host`. | Runs the narrowly delegated Infisical lookup, PostgreSQL calls, Traefik rendering, and manager work without taking ownership of per-service facts. |
| Filesystem hosts | Docker: full resolved `deploy.hosts`; standalone requires one host. Podman: dispatch host. Native: each selected host. | Receive paths, copies, and templates. Defaults come from canonical `container_host_*` inventory values. |

## Defaults at a glance

| Omitted value | Kind | Effective behavior |
| ------------- | ---- | ------------------ |
| `enabled` | Schema default | `true`. |
| Target `runtime` | Derived | Required base runtime. |
| `name` | Derived | Catalog/role service name. |
| `infisical.fail_on_empty` | Schema default | `true`; missing/blank live values fail before runtime cleanup. |
| `infisical.secrets_map[].check_mode_value` | Derived | `__CHECK_MODE_REDACTED_INFISICAL_<var>__`. |
| `infisical.secrets_map[].secret.target` | Derived | `/run/secrets/<secret.name>`. |
| `infisical.secrets_map[].secret.update_policy` | Schema default | `preserve`. |
| `postgres.port` | Schema default | `5432`. |
| `postgres.user_var` / `password_var` | Schema default | `postgres_user` / `postgres_pass`. |
| PostgreSQL address | Derived | `host_inventory` becomes the controller and `host` becomes that host's `local_ip`. |
| `deploy.type` | Docker role default | `swarm`. Podman always runs one local Quadlet instance. |
| `deploy.execution.mode` | Podman default | `rootful`. Existing Podman services keep system Quadlets unless they opt into rootless execution. |
| `deploy.mode` / `replicas` | Role default | Docker: `replicated` / `1`; Podman accepts only those explicit values. |
| `deploy.profile` | Docker role default | `none`. Non-`none` profiles are Swarm-only. |
| `paths[].state` | Common default | `directory`. |
| `paths[].owner` / `group` | Derived | Target-host PUID/PGID, then `1000`/`1000`. |
| `paths[].mode` | Adapter default | Docker `0755`; Podman `0750`. |
| `copies[].force` | Common default | `false`. |
| `templates[].mode` / `force` / `no_log` | Common default | `0664` / `true` / `false`. |
| `volumes[].type` / `read_only` | Schema default | `bind` / `false`. |
| `ports[].protocol` | Schema default | `tcp`. Docker Swarm `mode` defaults to `ingress`. |
| Health timings | Adapter default | Docker: `1m`, `15s`, `3`, `30s`; Podman: `30s`, `10s`, `3`, `60s`. |
| Podman `no_new_privileges` | Quadlet default | `true` even when omitted. |
| `systemd.restart` / `restart_sec` / `timeout_start_sec` | Podman default | `on-failure` / `15s` / omitted. |
| `cleanup.enable` / `force` | Docker default | `true` / `false`. |

## Identity and process

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `image` | Non-empty string | Yes | None | Both | `docker_services` / `podman_services` | Image reference. Podman requires an explicit non-`latest` tag. Repository definitions should always pin an exact tag. |
| `user` | String | No | Image default | Both | `docker_services` / `podman_services` | Docker passes a Compose user string. Podman requires exactly `UID:GID` with two non-negative numeric IDs and renders separate `User=` and `Group=`. |
| `hostname` | String | No | Runtime-native | Docker | `docker_services` | Compose hostname; empty values are omitted. |
| `container_name` | String | No | Compose-generated name | Docker | `docker_services` | Forces a literal name only for `deploy.type: container`. Usually unnecessary because Compose derives project/service/index names. |
| `pid` | Non-empty string | No | Runtime-native | Docker | `docker_services` | Compose PID namespace value; no repository enum is enforced. |
| `cgroup` | String enum | No | Runtime-native | Both | Runtime adapter | Docker accepts `host`/`private`; rootful Podman accepts only `host`, rendering fixed cgroup/systemd arguments and `Delegate=yes`. |
| `entrypoint` | Non-empty string or list | No | Image default | Docker | `docker_services` | Replaces the image entrypoint and is replace-only during target merge. |
| `command` | Non-empty string (Docker) or argv list | No | Image default | Both | Runtime adapter | Replace-only target merge. Podman requires nonempty literal argv strings without control characters; shell execution requires explicit `sh`, `-c`. |

No service fields currently exist for working directory, init, stop signal,
stop timeout, or pull policy. Podman pulling is controlled by the role default
`podman_services_pull_images: true`, not a service key.

## Environment

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `environment` | Mapping | No | `{}` | Both | `service_common` | Environment names mapped to direct scalars or one typed form. Common normalization runs before adapter rendering. |
| `environment.<NAME>` | String, integer, Boolean, null, or typed mapping | No | None | Both | `service_common` | Names match `[A-Za-z_][A-Za-z0-9_]*`. Floats, lists, arbitrary mappings, line breaks, and NUL bytes are rejected. |
| `environment.<NAME>.value_from` | Mapping | Conditional | None | Both | `service_common` | Must be the only key in the value. |
| `environment.<NAME>.value_from.infisical` | Identifier string | Conditional | None | Both | `service_common` | References a `var` declared by this service. The resolved scalar retains its type. |
| `environment.<NAME>.value_template` | String | Conditional | None | Both | `service_common` | Must be the only key and contain at least one `${var}` reference. |
| `env_file` | String (Docker) or ordered list of absolute paths | No | Omitted | Both | Runtime adapter | Podman parses literal single-line dotenv after common templates; later files override earlier ones and explicit resolved environment wins last. Check mode skips reads. See [Podman semantics](../../../../docs/podman-services.md#process-environment-and-dependencies). |

Template substitution is single-pass. `${var}` inserts a fetched scalar; null
becomes empty text, booleans become lowercase text, and `$$` produces one
literal dollar. Bare dollar signs, unknown variables, and mixed typed shapes
are invalid. With `fail_on_empty: false`, an absent reference resolves empty.

```yaml
environment:
  LOG_LEVEL: info
  WORKERS: 2
  FEATURE_ENABLED: false
  OPTIONAL_VALUE: null
  API_VALUE:
    value_from:
      infisical: api_value
  PUBLIC_URL:
    value_template: "https://demo.${example_zone}/price/$$5"
```

## Infisical and native secrets

### Lookup declaration

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `infisical` | Mapping | No | `{}` | Both | `service_common` | Runtime-neutral lookup configuration; outputs are reset between services. |
| `infisical.secrets_map` | List of mappings | No | `[]` | Both | `service_common` | Ordered declarations. Duplicate vars and conflicting native-secret names are rejected. |
| `infisical.fail_on_empty` | Strict Boolean-like | No | `true` | Both | `service_common` | Missing or blank live values fail. Use false only when every consumer accepts empty. |
| `infisical.secrets_map[].var` | Identifier string | Yes | None | Both | `service_common` | Local key used by environment, PostgreSQL, templates, and preparation handlers. |
| `infisical.secrets_map[].path` | Non-empty string | Yes | None | Both | `service_common` | Lookup path. |
| `infisical.secrets_map[].name` | Non-empty string | Yes | None | Both | `service_common` | Lookup secret name. |
| `infisical.secrets_map[].check_mode_value` | Non-empty string | No | `__CHECK_MODE_REDACTED_INFISICAL_<var>__` | Both | `service_common` | Optional synthetic shape used only in check mode; never sent to Infisical. |
| `infisical.secrets_map[].secret` | Mapping | No | Lookup-only | Both | `service_common` | Adds a value-free runtime-native secret declaration. |

Check mode validates and builds stand-ins without a lookup. Live lookup may be
controller-delegated, but inputs and resulting facts remain dispatch-host owned.
Value-bearing tasks use `no_log: true` and `diff: false`; errors list variable
names, never values.

### Native-secret declaration

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `infisical.secrets_map[].secret.name` | Resource-name string | Yes | None | Both | `service_common` | Matches `[A-Za-z0-9][A-Za-z0-9_.-]*`. |
| `infisical.secrets_map[].secret.target` | Absolute path | No | `/run/secrets/<name>` | Both | `service_common` | Docker Swarm requires a path directly beneath `/run/secrets`. |
| `infisical.secrets_map[].secret.uid` | Numeric string or non-negative integer | No | Runtime/container user | Both | `docker_services` / `podman_services` | Owner ID inside the container; native inventory integers normalize to strings. |
| `infisical.secrets_map[].secret.gid` | Numeric string or non-negative integer | No | Runtime/container group | Both | `docker_services` / `podman_services` | Group ID inside the container; booleans and floats are rejected. |
| `infisical.secrets_map[].secret.mode` | Quoted octal string | No | Podman `0400`; runtime-specific otherwise | Both | `docker_services` / `podman_services` | Exactly four digits beginning with `0`. |
| `infisical.secrets_map[].secret.update_policy` | String enum | No | `preserve` | Both | `docker_services` / `podman_services` | Exactly `preserve` or `reconcile`. |
| `secrets` | Docker: string/list of strings or mappings; Podman: list of names | No | `[]` | Both | `docker_services` / `podman_services` | Attaches declared, generated, or externally managed native secrets. Podman accepts value-free names only. |
| `secrets[].source` | Resource name | Conditional | None | Docker | `docker_services` | Required for a Docker long-syntax mapping attachment. |
| `secrets[].target` | String | Conditional | None | Docker | `docker_services` | Required for a Docker long-syntax mapping attachment. |

| Policy/action | Missing | Existing |
| ------------- | ------- | -------- |
| `preserve`, all materializing actions | Create | Keep unchanged. |
| `reconcile`, deploy/bootstrap | Create | Keep unchanged. |
| `reconcile`, update/recreate | Create | Docker content-aware replacement or protected-file overwrite; Podman compares content and replaces changed secrets. |
| remove | Adapter-owned | Docker removes service attachments; Podman intentionally preserves native secrets. |

Docker Swarm objects are immutable, so in-use replacement can fail safely.
Standalone Docker uses protected files. Podman renders `Secret=` metadata.
The same Podman declaration supports rootful and rootless accounts, using each
account's own secret store. Changed secrets trigger replacement/restart of the
selected service; unchanged reconciled secrets alone do not.
Check mode creates nothing.

## Connectivity

### Ports

`ports` accepts a named mapping or a list. Mapping names are for readability.

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `ports` | Mapping or list of mappings | No | `[]` | Both | `docker_services` / `podman_services` | Publishes container ports. |
| `ports[].exposure` | String enum | New publications | None | Both | `service_firewall` | `public` leaves existing host policy; `private` stages protected TCP access before startup. |
| `ports[].callers` | List of logical service/target names | Private publications | `[]` | Both | `service_firewall` | Exact authorised callers; targets use `service:target`. No caller list on public ports. |
| `ports[].ingress` | List of `{interface, cidr}` mappings | No | `[]` | Both | `service_firewall` | Private-only explicit remote ingress allowlist; exact interface and bounded unicast CIDR sources return only for that protected TCP tuple. |
| `ports[].published` | Integer-like | Yes | None | Both | `docker_services` / `podman_services` | Host port. Podman enforces `1..65535`; Docker requires integer conversion. |
| `ports[].target` | Integer-like | Yes | None | Both | `docker_services` / `podman_services` | Container port. Podman enforces `1..65535`. |
| `ports[].protocol` | String enum | No | `tcp` | Both | `docker_services` / `podman_services` | Exactly `tcp` or `udp`. |
| `ports[].host_ip` | IPv4 string | No | All interfaces | Both | `docker_services` / `podman_services` | Binds a host address. Docker Swarm rejects it; IPv6 is not supported. |
| `ports[].mode` | String | No | `ingress` | Docker | `docker_services` | Swarm publish mode. Omitted for standalone and rejected by Podman. |

### Firewall egress

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `firewall` | Mapping | No | Omitted | Both | `service_firewall` | Runtime-neutral firewall metadata; currently accepts only `egress`. |
| `firewall.egress` | List of mappings | No | `[]` | Both | `service_firewall` | Protected remote provider backend declarations. |
| `firewall.egress[].name` | Resource name | Yes | None | Both | `service_firewall` | Unique egress declaration alias within the service. |
| `firewall.egress[].port` | Integer `1..65535` | Yes | None | Both | `service_firewall` | Exact remote TCP destination port. |
| `firewall.egress[].group` | Inventory group name | Yes | None | Both | `service_firewall` | Group whose host `local_ip` values become exact destinations; only the selected provider's local/rootless identity can reach them. |

### Networks and dependencies

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `named_networks` | Mapping | No | `{}` | Both | `docker_services` / `podman_services` | Docker supports multiple entries; Podman supports zero or one mapping entry. |
| `named_networks.<key>.name` | Resource-name string | No | Mapping key | Both | `docker_services` / `podman_services` | Runtime-visible name. |
| `named_networks.<key>.external` | Strict Boolean-like | No | Docker `true`; Podman `false` | Both | `docker_services` / `podman_services` | External resources are attached but not owned. Live Podman deploy/update/recreate/bootstrap first requires the exact network in the Podman network store. |
| `named_networks.<key>.driver` | String | No | Runtime-native | Both | `docker_services` / `podman_services` | Docker passes it to Compose. Podman accepts `bridge`, `ipvlan`, or `macvlan` and rejects it on an external network. |
| `named_networks.<key>.enable_ipv6` | Strict Boolean | No | Runtime default | Podman | `podman_services` | Renders Quadlet `IPv6=true/false` only for a managed bridge. External networks/non-bridge drivers are rejected. Docker rejects this currently Podman-only option instead of silently dropping it. |
| `named_networks.<key>.bridge_interface` | Interface-name string | No | Podman default | Podman | `podman_services` / `service_firewall` | Fixes a managed rootful bridge's Linux interface name (up to 15 non-loopback name characters) through Quadlet `Options=com.docker.network.bridge.name=...`. External and non-bridge networks are rejected. Required for dedicated ingress-only private TCP/UDP publications, with collision/ownership checks before lifecycle changes. Docker rejects this Podman-only option. |
| `networks` | List | No | Keys of `named_networks`, else `[docker_network]` | Docker | `docker_services` | Legacy direct Compose attachment list. Prefer `named_networks`. |
| `network_mode` | String | No | Omitted | Both | `docker_services` / `podman_services` | Docker Compose network mode. Rootful Podman accepts `host` (without published ports) or `container:<managed-container-name>` and renders `Network=<name>.container`; it cannot be combined with `named_networks`. A same-host managed Podman match creates a catalog lifecycle dependency. Rootless Podman also accepts explicit direct `pasta`; it rejects `host` and `container:<name>`. Explicit `network_mode` cannot be combined with `named_networks`. |
| `depends_on` | String or list | No | `[]` | Docker | `docker_services` | Compose start ordering, not a health guarantee. |

Docker named resources default to external. Non-external definitions are
Compose-owned with the stack. Podman generates one managed `.network` Quadlet
when `external: false`, preserves it on update/recreate, and removes it only on
explicit remove. External Podman networks are never rendered or deleted. They must already exist in
the destination host Podman network store; a Docker network with the same name is
a separate resource and does not satisfy the live preflight. Managed Podman
networks remain the preferred default for isolated services. Cross-runtime
communication requires published host endpoints or another deliberately designed
network path.

For managed rootful Podman container-namespace relationships, the catalog uses
the effective container name rather than the YAML key. It rejects self, cyclic,
and cross-host managed dependencies. Startup and ordinary processing are
provider-first. A provider recreate or restart-required update temporarily stops
active transitive consumers in reverse dependency order, verifies the provider,
then restores only those consumers in forward order. A consumer-only operation
does not bounce its provider. Removing a provider requires the complete managed
dependent closure in the selection and processes that closure consumer-first.
References without a managed Podman match remain external and are not
orchestrated.

There are no service keys for `expose`, DNS servers, or extra hosts.

## Filesystem and storage

Common filesystem work runs on resolved filesystem hosts during
deploy/update/recreate/bootstrap, not drift or remove.

### Paths

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `paths` | List of mappings | No | `[]` | Both | `service_common` | Ensures host filesystem objects. Podman paths must normalize within `/opt`; rootless directories/files are confined to bind trees and minimal parents. Traefik has a narrow log-tree/host-helper allowlist. |
| `paths[].path` | Non-empty path string | Yes | None | Both | `service_common` | Destination on every filesystem host. |
| `paths[].state` | String enum | No | `directory` | Both | `service_common` | `absent`, `directory`, `file`, `hard`, `link`, or `touch`. |
| `paths[].src` | Non-empty string | Conditional | None | Both | `service_common` | Required for `hard` and `link`. |
| `paths[].owner` | User/ID or null | No | Host PUID, then `1000` | Both | `service_common` | Filesystem owner. Explicit `null` preserves an existing owner for a rootful path. Omit it for a rootless Podman bind source; the adapter assigns its dedicated execution account. |
| `paths[].group` | Group/ID or null | No | Host PGID, then `1000` | Both | `service_common` | Filesystem group. Explicit `null` preserves an existing group for a rootful path. Omit it for a rootless Podman bind source; the adapter assigns its dedicated execution account. |
| `paths[].mode` | Octal-looking string | No | Docker `0755`; Podman `0750` | Both | `service_common` | Docker validation accepts three or four octal digits. |
| `paths[].force` | Boolean-like | No | `false` | Both | `service_common` | Passed to `ansible.builtin.file`, mainly for link replacement. |
| `paths[].access_time` / `modification_time` | File-module timestamp option | No | Module default | Both | `service_common` | `preserve` keeps ACME touch idempotent without replacing its content. |

There is no author-facing recursive option. List parents before children;
ordinary directory trees are not recursively re-owned or re-moded. Every
rootless bind source must have exactly one matching directory `paths` entry
without explicit owner/group. Confined subdirectories and files and minimal
parent layouts are supported, also without ownership overrides. Rootless
states are `directory`, `file`, `touch`, or `absent`; links remain unsupported.
Existing descendant ownership requires a deliberate operator transition using
the image's actual UID/GID mapping. See [the ownership procedure](../../../../migrator/guides/ownership.md).

### Copies and templates

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `copies` | List of mappings | No | `[]` | Both | `service_common` | Copies static role files to each filesystem host. |
| `copies[].src` | Non-empty string | Yes | None | Both | `service_common` | Path relative to the common role, commonly under `files/`. |
| `copies[].dest` | Non-empty string | Yes | None | Both | `service_common` | Destination path. |
| `copies[].owner` | User or ID | No | Effective filesystem owner | Both | `service_common` | Destination owner. Forbidden for rootless Podman managed files, which inherit the dedicated execution account. |
| `copies[].group` | Group or ID | No | Effective filesystem group | Both | `service_common` | Destination group. Forbidden for rootless Podman managed files, which inherit the dedicated execution account. |
| `copies[].mode` | Mode string | No | Module default | Both | `service_common` | Explicit destination mode. |
| `copies[].force` | Boolean-like | No | `false` | Both | `service_common` | Replaces differing existing content when true. |
| `copies[].wait` | Boolean-like | No | `false` | Both | `service_common` | Waits for `dest` after copying. |
| `copies[].wait_timeout` | Integer-like seconds | No | `30` | Both | `service_common` | Wait limit when `wait` is true. |
| `templates` | List of mappings | No | `[]` | Both | `service_common` | Renders from `service_common/templates` to every filesystem host. |
| `templates[].src` | Non-empty string | Yes | None | Both | `service_common` | Common-template-relative source. |
| `templates[].dest` | Non-empty string | Yes | None | Both | `service_common` | Destination path. |
| `templates[].owner` | User or ID | No | Effective filesystem owner | Both | `service_common` | Destination owner. Forbidden for rootless Podman managed files, which inherit the dedicated execution account. |
| `templates[].group` | Group or ID | No | Effective filesystem group | Both | `service_common` | Destination group. Forbidden for rootless Podman managed files, which inherit the dedicated execution account. |
| `templates[].mode` | Mode string | No | `0664` | Both | `service_common` | Docker validation accepts three or four octal digits. |
| `templates[].force` | Boolean-like | No | `true` | Both | `service_common` | Replaces changed destination content. |
| `templates[].no_log` | Boolean-like | No | `false` | Both | `service_common` | Hides secret-bearing rendering and disables diff; such templates are skipped in check mode. |
| `swarm_env_templates` | List of template mappings | No | `[]` | Docker | `docker_services` + `service_common` | Same nested fields as `templates`, rendered on the controller for Compose `env_file` use. |

For rootless Podman, every `copies[].dest` and `templates[].dest` must be a
normalized absolute proper descendant of a declared bind source. This narrow
contract supports service-managed content inside an existing bind tree; it does
not permit arbitrary rootless host-file management.

### Mounts and named volumes

`volumes` accepts a named mapping or list. Mapping names are descriptive only.

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `volumes` | Mapping or list of mappings | No | `[]` | Both | `docker_services` / `podman_services` | Bind, named-volume, or tmpfs mounts. |
| `volumes[].type` | String enum | No | `bind` | Both | `docker_services` / `podman_services` | `bind`, `volume`, or `tmpfs`. |
| `volumes[].source` | Non-empty string | Conditional | None | Both | `docker_services` / `podman_services` | Required for bind and named volumes; omitted for tmpfs. |
| `volumes[].target` | Non-empty string | Yes | None | Both | `docker_services` / `podman_services` | Container path. |
| `volumes[].read_only` | Boolean-like | No | `false` | Both | `docker_services` / `podman_services` | Mounts read-only. |
| `volumes[].tmpfs` | Mapping | No | `{}` | Both | `docker_services` / `podman_services` | Tmpfs options. |
| `volumes[].tmpfs.size` | Non-negative integer | No | Runtime-native | Both | `docker_services` / `podman_services` | Passed to Compose or rendered as Quadlet `size=`. |
| `volumes[].tmpfs.mode` | Octal string or integer mode | No | Runtime-native | Podman | `podman_services` | Validates an octal mode before rendering `mode=`. |
| `named_volumes` | Mapping | No | `{}` | Docker | `docker_services` | Stack-level Compose volumes, defaulting to external. Podman creates Quadlets from `volumes[].type: volume`. |
| `named_volumes.<key>.name` | String | No | Compose default | Docker | `docker_services` | Explicit runtime name. |
| `named_volumes.<key>.external` | Boolean-like | No | `true` | Docker | `docker_services` | Expects a volume owned outside the stack. |
| `named_volumes.<key>.driver` | String | No | Runtime-native | Docker | `docker_services` | Compose volume driver. |
| `named_volumes.<key>.driver_opts` | Mapping | No | `{}` | Docker | `docker_services` | Compose driver options. |
| `tmpfs` | String (Docker) or list | No | `[]` | Both | Runtime adapter | Standalone Podman, rootful or rootless, accepts normalized absolute paths with allowlisted exec/noexec/nosuid/nodev/rw/ro, numeric size and octal mode options. |

Podman removes generated volume Quadlet files on explicit remove but preserves
application data. Bind source existence should be declared through `paths`.

### Docker Swarm configs

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `swarm_configs` | List of mappings | No | `[]` | Docker | `docker_services` | Creates versioned Docker config objects before rendering. |
| `swarm_configs[].name` | Non-empty string | Yes | None | Docker | `docker_services` | Stable logical name referenced by `configs[].source`. |
| `swarm_configs[].state` | String enum | No | `present` | Docker | `docker_services` | `present` or `absent`. |
| `swarm_configs[].data` | String | Conditional | None | Docker | `docker_services` | Inline content; present items require `data` or `src`. |
| `swarm_configs[].src` | Non-empty path | Conditional | None | Docker | `docker_services` | Controller-side file/template lookup source; `.j2` is templated. |
| `swarm_configs[].data_is_template` | Boolean-like | No | `false` | Docker | `docker_services` | Forces `src` through Jinja template lookup. |
| `swarm_configs[].labels` | Mapping | No | Omitted | Docker | `docker_services` | Labels on the versioned config object. |
| `configs` | Non-empty list of mappings | No | `[]` | Docker | `docker_services` | Attaches configs after logical names become versioned names. |
| `configs[].source` | String | Yes | None | Docker | `docker_services` | Logical or external config name. |
| `configs[].target` | String | No | Compose default | Docker | `docker_services` | Container target passed through to Compose. |
| `configs[].mode` | Mode value | No | Compose default | Docker | `docker_services` | Compose config mode metadata. |

## Devices and security

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `devices` | List of device mappings | No | `[]` | Both | `docker_services` / `podman_services` | Docker Compose device mappings. Rootful Podman validates `/dev` paths in `HOST[:CONTAINER[:PERMISSIONS]]` form and renders one `AddDevice=` per entry; rootless Podman rejects devices. |
| `cap_add` | List of non-empty strings | No | `[]` | Both | `docker_services` / `podman_services` | Adds Linux capabilities. |
| `cap_drop` | List of non-empty strings | No | `[]` | Both | `docker_services` / `podman_services` | Drops Linux capabilities. |
| `security_opt` | String or list | No | `[]` | Docker | `docker_services` | Compose security options. |
| `no_new_privileges` | Strict Boolean-like | No | Docker omitted/false; Podman `true` | Both | `docker_services` / `podman_services` | Docker accepts true only for standalone; Podman defaults to `NoNewPrivileges=true`. |
| `read_only` | Strict Boolean-like | No | `false` | Podman | `podman_services` | Read-only container root filesystem. |
| `sysctls` | Mapping | No | `{}` | Docker | `docker_services` | Compose sysctl mapping. |
| `pids_limit` | Positive integer | No | Runtime default | Podman | `podman_services` | Rootful Podman renders `PidsLimit=` to bound the container task/thread count; rootless Podman rejects it. |
| `shm_size` | Positive size | No | Runtime-native | Both | `docker_services` / `podman_services` | Docker Compose `/dev/shm` size. Rootful Podman renders `ShmSize=`; rootless Podman rejects it. |
| `shm_tmpfs_size` | Positive integer bytes | No | Omitted | Docker | `docker_services` | Adds a sized `/dev/shm` tmpfs volume. |

There are no options for a separate process group, device cgroup rules,
privileged mode, ulimits, or IPC namespace. The adapters do not pass arbitrary
runtime security keys through.

## Health checks

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `healthcheck` | Mapping | No | Omitted | Both | `docker_services` / `podman_services` | Enables runtime health checking. |
| `healthcheck.test` | Non-empty string or list of non-empty strings | Conditional | None | Both | `docker_services` / `podman_services` | String becomes Docker `CMD-SHELL`. Lists may begin `CMD`, `CMD-SHELL`, or `NONE`; Podman maps `NONE` to `none`. Target value replaces base. |
| `healthcheck.interval` | Runtime duration | No | Docker `1m`; Podman `30s` | Both | `docker_services` / `podman_services` | Time between checks. |
| `healthcheck.timeout` | Runtime duration | No | Docker `15s`; Podman `10s` | Both | `docker_services` / `podman_services` | Maximum check duration. |
| `healthcheck.retries` | Integer-like | No | `3` | Both | `docker_services` / `podman_services` | Failures before unhealthy. |
| `healthcheck.start_period` | Runtime duration | No | Docker `30s`; Podman `60s` | Both | `docker_services` / `podman_services` | Initial grace period. |

`NONE` is the supported disable form; there is no
`healthcheck.disable` option.

`notify_healthy` is a strict boolean Podman option, default false. True requires
a healthcheck and waits for container health during systemd startup.

## Traefik

`service_common` renders controller-owned
`<service-name>-dynamic.yml` for either runtime and removes it on explicit
service removal. Service mode normally targets a Docker service name; host mode
targets an inventory-derived or explicit host address.

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `traefik` | Mapping | No | `{}` | Both | `service_common` | Runtime-neutral route declaration. |
| `traefik.enable` | Boolean-like | No | `false` | Both | `service_common` | Creates/removes the dynamic route on relevant actions. |
| `traefik.exposure` | String enum | No | `private` | Both | `service_common` | Only `private` is supported; public homelab application routing has been removed. |
| `traefik.zone` | Non-empty string | No | Internal inventory zone | Both | `service_common` | Explicit frontend-zone override; when omitted, uses the internal inventory zone. |
| `traefik.subdomain` | String | No | Effective service name | Both | `service_common` | Frontend label in `<subdomain>.<zone>`. |
| `traefik.port` | Positive integer-like | Conditional | None | Both | `service_common` | Backend port. |
| `traefik.backend_mode` | String enum | No | `service` | Both | `service_common` | `service` targets effective service name; `host` resolves a host address. |
| `traefik.backend_url` | Non-empty string | No | Derived | Both | `service_common` | Complete URL; bypasses host/scheme construction, although `port` is still validated. |
| `traefik.backend_host` | Non-empty string | Conditional | None | Both | `service_common` | Direct address for host mode. |
| `traefik.backend_host_inventory` | Inventory hostname | Conditional | First filesystem host | Both | `service_common` | Resolves that host's `local_ip` in host mode. |
| `traefik.backend_scheme` | Non-empty string | No | `http` | Both | `service_common` | Scheme used to construct a backend URL. |
| `traefik.entrypoint` | String enum | No | `https_private` | Both | `service_common` | Must be `https_private`. |
| `traefik.sso` | String | No | Disabled | Both | `service_common` | Exactly `authelia` enables Authelia middleware. |
| `traefik.middleware_chain` | Non-empty string | No | `<name>-private-ui-chain` | Both | `service_common` | Middleware chain reference. |
| `traefik.headers_middleware` | Non-empty string | No | `secure-headers@file` | Both | `service_common` | Headers middleware reference. |
| `traefik.themepark` | Mapping | No | `{}` | Both | `service_common` | Enabled only when both nested values are non-empty. |
| `traefik.themepark.app` | String | Conditional | None | Both | `service_common` | Theme Park application identifier. |
| `traefik.themepark.theme` | String | Conditional | None | Both | `service_common` | Theme name. |

## PostgreSQL

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `postgres` | Mapping | No | `{}` | Both | `service_common` | Runtime-neutral database preparation and protected provider access; unknown nested fields are rejected. |
| `postgres.enable` | Strict Boolean-like | No | `false` | Both | `service_common` | Enables database reconciliation (and protected provider client access). |
| `postgres.client` | Strict Boolean-like | No | `false` | Both | `service_common` | Enables protected PostgreSQL provider client access without database or credential preparation. |
| `postgres.databases` | Non-empty string or list of strings | Conditional | `[]` | Both | `service_common` | Required when enabled; every database is ensured present. |
| `postgres.port` | Integer | No | `5432` | Both | `service_common` | `1..65535`; booleans and numeric strings are rejected. |
| `postgres.user_var` | Identifier string | No | `postgres_user` | Both | `service_common` | Current-service Infisical login-user variable. |
| `postgres.password_var` | Identifier string | No | `postgres_pass` | Both | `service_common` | Current-service Infisical login-password variable. |
| `postgres.host` | Non-empty string | No | None | Both | `service_common` | Explicit address; mutually exclusive with `host_inventory`. |
| `postgres.host_inventory` | Inventory hostname | No | Controller host | Both | `service_common` | Resolves `local_ip` from exactly this host; mutually exclusive with `host`. |
| `postgres.startup_readiness` | Strict Boolean-like | No | `false` (`postgres.enable` implicitly for rootless Podman) | Both | `service_common` | Adds the bounded rootless Podman startup protocol guard for the resolved provider endpoint; supported by the Podman adapter only. Rootful Podman and Docker declarations keep their existing behavior. |

Enabled definitions must declare both credential variables in their effective
`infisical.secrets_map`. Live deploy/update/recreate/bootstrap ensures databases
on the controller with hidden credentials. Check mode validates the complete
plan without lookup or database connection. Access-only inspection clients may
set `client: true` with `enable: false`; this contributes only their exact
protected provider caller identity and does not require database credentials,
create databases or grant PostgreSQL privileges. Disabling or removing that
client declaration withdraws only its previously owned provider caller entry on
the next managed reconciliation; provider-owned shared grants are preserved.
Removing the entire `postgres` mapping from a controller-local service keeps
the same controller access-cleanup plan, including when no firewall publication
remains. Services outside the controller boundary or using external PostgreSQL
destinations keep their explicit database lifecycle and do not acquire
automatic protected controller provider grants; deleting the service entry
itself is not an automatic withdrawal path.

Rootless Podman services with startup readiness enabled (explicitly, or
implicitly from `postgres.enable: true` for rootless execution only) render a
bounded `/usr/local/bin/skynet-require-postgres <host> <port>` `ExecStartPre`
guard after their existing storage guards. Rootful Podman and Docker behavior
is unchanged. The resolved host must be a literal IP address or DNS hostname;
systemd specifiers and variable-expansion characters are rejected and escaped
in the rendered unit. It runs inside each service's own
rootless user manager and waits for an actual PostgreSQL protocol response
through the managed provider, not merely an open TCP port. The guard uses a
60-second deadline with exponential backoff and no initial fixed delay; an
unavailable provider fails closed and systemd's restart policy retries the
unit. It sends a credential-free PostgreSQL startup probe and does not change
provider firewall identities, HBA rules, or application credentials. Backend
ErrorResponse SQLSTATE classes 08, 53, 57 (including 57P03
`cannot_connect_now`) and 58 are treated as temporary not-ready responses and
retried until the deadline. Explicit `startup_readiness: true` supports
provider-backed bootstrap declarations such as Infisical that keep database
reconciliation disabled.

## Deployment and placement

### Common deployment metadata

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `deploy` | Mapping | Yes | None | All | `docker_services` / `podman_services` | Placement and lifecycle metadata. |
| `deploy.type` | String enum | No | Docker `swarm`; Podman single instance | Both | `docker_services` / `podman_services` | Docker accepts `swarm`/`container`. When supplied for Podman it must be exactly `container`; `swarm` is rejected. |
| `deploy.hosts` | Inventory hostname/group or list of selections | Yes | None | All | `service_catalog` | Resolved full inventory placement. Docker standalone/Podman require exactly one concrete host; native and Swarm support multiple. Swarm dispatch stays on the manager; scheduling uses explicit constraints or the single-host label default below. |
| `deploy.execution.mode` | String enum | No | `rootful` | Podman | `podman_services` | Selects `rootful` system Quadlets or `rootless` user Quadlets for container deployments. Docker rejects this Podman-owned declaration. |
| `deploy.execution.host_user` | Host account name | Conditional | None | Podman | `podman_services` | Required when `mode` is `rootless` and must use the reserved `podman-` prefix. This dedicated locked, non-interactive host account owns Podman storage and its user systemd manager; it is separate from top-level container `user`. Existing accounts are reused only when persisted service ownership and the complete account contract match. |
| `deploy.execution.userns` | Mapping | Conditional | None | Podman | `podman_services` | Required for rootless bind mounts. Selects the validated `keep-id` mapping that makes the dedicated host account appear as the application UID/GID inside the container. |
| `deploy.execution.userns.mode` | String enum | Conditional | None | Podman | `podman_services` | Exactly `keep-id`. |
| `deploy.execution.userns.uid` | Numeric ID | Conditional | None | Podman | `podman_services` | Required with `userns` and must be between `0` and `65535`. Quadlet renders it in `UserNS=keep-id:uid=...`. |
| `deploy.execution.userns.gid` | Numeric ID | Conditional | None | Podman | `podman_services` | Required with `userns` and must be between `0` and `65535`. Quadlet renders it in `UserNS=keep-id:...,gid=...`. |
| `deploy.mode` | String enum | No | `replicated` | Both | `docker_services` / `podman_services` | Docker accepts `replicated`/`global`; Podman only `replicated`. |
| `deploy.replicas` | Non-negative integer-like | No | `1` | Both | `docker_services` / `podman_services` | Docker replica count; Podman accepts only `1`. |
| `deploy.profile` | Non-empty string | No | `none` | Docker | `docker_services` | `none`, `standard`, `careful`, or `stateless_ha`. Non-`none` is invalid for standalone; Podman rejects the field. |
| `deploy.constraints` | String or list of strings | No | Single-host node-label constraint | Docker | `docker_services` | Explicit Swarm constraints own scheduling completely, including an explicit empty list. When omitted, derive the selected single host's existing `docker_services_host` node-label identity. Podman rejects the field. |

Placement resolves against Ansible's full inventory groups, independently of
`--limit`. Native execution intersects that placement with the active play;
Swarm eligibility is never reduced by the command's limit. Docker retains its
existing requirement that all filesystem preparation hosts be in the active
play, so include those hosts and the manager when limiting a Swarm operation.
A scalar target placement replaces the base; list-to-list target placement
retains the ordinary append-rp merge rule. Use a scalar group to replace a base
list with a different group.

For a single-host Swarm declaration with **omitted** `constraints`, the Docker
adapter derives `node.labels.docker_services_host == <value>` from that host's
existing `docker_swarm_node_labels.docker_services_host`. Missing identity data
fails before deployment. This uses the same managed label as the former literal
constraints; it does not assume inventory aliases are Docker node names or
modify node labels. Materialization and runtime inspection share this resolver,
so installed-service checks compare the same constraints that Compose renders.

Explicit `constraints` (including `[]`) remain authoritative. Retain the complete
predicate when preparation and scheduling differ, including architecture,
hardware and node-role requirements. Multi-host placement requires explicit
constraints; no host-equality list is generated because Swarm combines it with
AND. Alloy retains Linux/controller-label exclusion, HAProxy retains its HAProxy
label/controller-label exclusion, and Technitium retains its hostname predicate.
These cannot be replaced by the single-host label default without changing the
identity contract or the set of potentially eligible nodes.

The repository also declares `rocky` as a Swarm manager but supplies no node-label
mapping for it in tracked `host_vars`. Alloy's inequality excludes only the controller label, not every manager:
a Linux node without that label can qualify outside its preparation host list.
Keep that behavior pending an explicit scheduling decision; inventory declarations
and label-management intent do not establish live node labels or availability.

Rootless pasta addressing is role-level infrastructure, not service schema.
Every dedicated `podman-*` account receives only the role-owned
`~/.config/containers/containers.conf.d/20-podman-services-network.conf`
drop-in. It uses a validated private IPv4 namespace range so canonical internal
FQDNs that resolve to the container host's LAN address remain reachable; the
role neither rewrites DNS/application URLs nor replaces an operator-managed
`containers.conf`. Rootful Podman is unaffected. A changed drop-in requires an
explicit recreate of the selected service, and normal remove preserves the
drop-in with the retained account/home until deliberate account retirement.

### Docker Swarm deploy mappings

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `deploy.restart_policy` | Mapping | No | Selected profile | Docker | `docker_services` | Recursive profile override passed to Compose. Common keys: `condition`, `delay`, `max_attempts`, `window`. |
| `deploy.update_config` | Mapping | No | Selected profile | Docker | `docker_services` | Recursive profile override. Profiles use `parallelism`, `delay`, `failure_action`, `order`. |
| `deploy.rollback_config` | Mapping | No | Selected profile | Docker | `docker_services` | Recursive profile override. Profiles use `parallelism`, `delay`, `order`. |
| `deploy.resources` | Mapping | No | Selected profile/omitted | Docker | `docker_services` | Compose limits/reservations mapping. Nested fields are passed through, not repository-whitelisted. |

| Profile | Restart | Update | Rollback |
| ------- | ------- | ------ | -------- |
| `none` | None | None | None |
| `standard` | on-failure, 10s delay, 5 attempts, 2m window | one at a time, 10s delay, rollback, stop-first | one at a time, 10s delay, stop-first |
| `careful` | Same as standard | one at a time, 30s delay, rollback, stop-first | one at a time, 30s delay, stop-first |
| `stateless_ha` | on-failure, 5s delay, 5 attempts, 2m window | one at a time, 5s delay, rollback, start-first | one at a time, 5s delay, start-first |

### Other Docker-only runtime fields

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `labels` | Mapping or list | No | `[]` | Docker | `docker_services` | Compose labels; appended with new mapping values winning. |
| `cleanup` | Mapping | No | `{enable: true, force: false}` | Docker | `docker_services` | Controls stack/container cleanup for remove/recreate. |
| `cleanup.enable` | Boolean-like | No | `true` | Docker | `docker_services` | Allows cleanup. |
| `cleanup.force` | Boolean-like | No | `false` | Docker | `docker_services` | Allows repeated cleanup of the same stack in one run. |
| `settings` | Mapping | No | Template-specific | Both | `service_prepare` | HAProxy handler validates maxconn/retries/Prometheus port integers and positive typed timeout durations; one common template serves both adapters. Not container environment. |

## Podman systemd

Top-level `systemd` is valid only for an effective Podman service. Docker
catalog validation rejects it.

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `systemd` | Mapping | No | `{}` | Podman | `podman_services` | Quadlet dependency/restart settings; unknown fields are rejected. |
| `systemd.after` | List of non-empty unit names | No | `[]` | Podman | `podman_services` | Renders one `After=` line per entry. |
| `systemd.requires` | List of valid service/target units | No | `[]` | Podman | `podman_services` | Renders Requires and After. Use for the central shared bridge. |
| `systemd.wants` | List of valid service/target units | No | `[]` | Podman | `podman_services` | Renders Wants and After; selected managed providers are dispatched first. Consumers can retry through provider updates. |
| `systemd.restart` | Non-empty string | No | `on-failure` | Podman | `podman_services` | Passed to `Restart=`; no repository enum is maintained. |
| `systemd.restart_sec` | Non-empty string | No | `15s` | Podman | `podman_services` | Passed to `RestartSec=`. |
| `systemd.timeout_start_sec` | Non-empty string | No | Omitted | Podman | `podman_services` | Passed to `TimeoutStartSec=`; bounds how long systemd waits for startup and does not delay a successful start. |

## Application preparation

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `application_prepare` | Mapping | No | `{}` | Both | `service_prepare` | Selects one registered handler. |
| `application_prepare.handler` | String enum | No | Empty/no handler | Both | `service_prepare` | `authelia`, `qbittorrent`, `plex`, `bazarr`, `nzbhydra2`, `vaultwarden`, or `romm`. |
| `application_prepare.bootstrap` | Mapping | Conditional | `{}` | Docker | `service_prepare` | Plex bootstrap settings only. |
| `application_prepare.bootstrap.enabled` | Strict YAML Boolean | Conditional | None | Docker | `service_prepare` | Allows Plex API/token/claim work only with explicit bootstrap action. |
| `prep` | Mapping | Conditional | `{}` | Both | `service_prepare` | Handler-specific non-secret preparation input. Bazarr uses it for its PostgreSQL connection. |
| `paths_vault` | Mapping | Conditional | None | Both | `service_prepare` | Persistent Vaultwarden token paths; not a general path list. |

### Handler-specific fields

| Option | Type | Required | Default | Runtime | Owner | Description |
| ------ | ---- | -------- | ------- | ------- | ----- | ----------- |
| `prep.postgres.host` | Non-empty string | Conditional | None | Both | `service_prepare` | Application-side database address, separate from common reconciliation addressing. |
| `prep.postgres.port` | Non-empty value | Conditional | None | Both | `service_prepare` | Application-side database port. |
| `paths_vault.vault_dir` | Non-empty path | Conditional | None | Both | `service_prepare` | Persistent directory, created mode `0700`. |
| `paths_vault.vault_token_file` | Non-empty path | Conditional | None | Both | `service_prepare` | Argon2 PHC token file. |
| `paths_vault.vault_pass_file` | Non-empty path | Conditional | None | Both | `service_prepare` | Generated source-password file. |
| `paths_vault.vault_secret_name` | Non-empty resource name | Conditional | None | Both | `service_prepare` | Generated preserve-policy native-secret name. |

| Handler | Behavior/actions | Contract |
| ------- | ---------------- | -------- |
| Authelia | Generates session/JWT values and derives a password hash on deploy/update/recreate/bootstrap. | Needs declared `authelia_pass` and `authelia_storage_key`. Uses a selected-runtime temporary container outside check mode. No extra fields beyond handler. |
| qBittorrent | Derives PBKDF2 template value on deploy/update/recreate/bootstrap. | Name must be `qbittorrent` with a current-service `qbittorrent_pass` declaration. No extra fields. |
| Plex | Runs only under explicit bootstrap, never check mode. | Docker-only; requires strict bootstrap flag and managed `named_volumes.media_nfs` with Docker local-driver options. |
| Bazarr | Creates initial config only when absent, then updates it on deploy/update/recreate. | Derives private Radarr/Sonarr endpoints from the canonical inventory topology; requires PostgreSQL `prep` fields and declared API values; optional subtitle credentials must be paired. |
| NZBHydra2 | Creates initial YAML only when absent, then manages auth/downloader/indexers on deploy/update/recreate. | Derives the private SABnzbd endpoint from the canonical inventory topology; required values and every optional provider user/API pair must be complete. |
| RomM | Merges required filesystem structure on deploy/update/recreate/bootstrap; skips edits in check mode. | Requires filesystem hosts and one `files/romm/config.yml` seed copy. Preserves unrelated YAML settings and file permissions. |
| Conditional | Reads or creates a persistent Argon2 token on deploy/update/recreate/bootstrap. | Requires all `paths_vault` fields; partial files are removed after failure. |

Validation occurs before destructive runtime cleanup. Outputs reset per service.
Preparation containers use the selected runtime, never enter deployed state,
never start in check mode, and are removed after success or failure.

RomM 5.3 requires explicit `filesystem.structure`. The existing library mount at
`/romm/library` uses structure A: `default: "roms/{platform}/{game}"` and
`firmware: "bios/{platform}"`. The `force: false` copy seeds fresh installations;
the RomM handler updates those two leaves in the existing `/romm/config/config.yml`
before deployment and removes obsolete `filesystem.roms_folder` and
`filesystem.firmware_folder` keys if present. Other settings, including platform
structure overrides, remain intact. Repeated runs do not rewrite converged YAML.
No manual config replacement is needed: include this migration with the 5.3.1
image update and use the normal RomM deployment/update flow. Repository validation
does not confirm live startup or database migrations. Emulator streaming is not
configured by this service and is not migrated here.

## Actions and lifecycle

| Action | Common/preparation | Docker | Podman |
| ------ | ------------------ | ------ | ------ |
| deploy | Lookup/environment preflight; handler work; PostgreSQL, files, Traefik. | Build/deploy Compose or Swarm; create missing secrets/configs. | Render Quadlets/env; pull per role default; create missing secrets; start. |
| update | Same common preparation. | Re-render/redeploy; reconcile secrets may rotate. | Re-render and replace/restart as needed, including changed reconciled secrets. Replacing a namespace provider stops managed consumers, removes their exact stale container objects, and restores only those previously active. |
| recreate | Lookup and validation finish before cleanup. | Remove existing stack/container once, then rebuild. | Stop unit, remove its exact stale container object, reconcile, render, start; preserve network. Namespace providers clean consumers before replacement and restore previously active consumers after verification. |
| bootstrap | Common preparation plus bootstrap-tagged handlers. | Normal deploy path; optional explicit Plex bootstrap. | Normal path; Plex is rejected. |
| remove | No lookup/application mutation; remove common Traefik route. | Remove runtime artifacts when cleanup enabled. | Process managed namespace consumers before providers; reject an incomplete provider closure. Stop service; remove generated files and owned network; preserve data/secrets. |
| drift | Common declaration/environment preflight and non-mutating handler interface validation. | Compare declared image with live Swarm/Compose reference. | Compare exact desired image reference with Podman inspect. |
| check mode | Validate catalog, graph, preparation contracts, database intent, files, route, and render plan. | “Changed” results are predictions; no lookup, connection, secret/config/image/runtime lifecycle, cleanup, or deploy. | Same boundary; no lookup, secret, image, systemd, network, or container mutation. |

Drift compares the deployed image reference. It does not query a registry for a
newer digest, and there is no service-level `drift` mapping.

## Runtime compatibility

Podman rejects every top-level field outside its catalog, adapter, common, and
application-preparation contracts. A runtime-only edit is therefore not a valid
migration when Docker-only fields such as `entrypoint`, Swarm configs,
Swarm profiles, or constraints remain. Add behavior deliberately to
the adapter before migrating a service that needs it.

| Section | Docker | Podman | Classification |
| ------- | ------ | ------ | -------------- |
| Environment | Common resolution; Compose and optional `env_file` | Common resolution; protected env file | Portable with rendering differences |
| Infisical | Common-owned | Common-owned | Runtime-neutral |
| Native secrets | Swarm objects/protected files | Podman secrets/Quadlet metadata | Supported with lifecycle limits |
| Ports | Swarm/standalone long syntax | `PublishPort=` | Portable except `mode`/`host_ip` split |
| Named networks | Multiple; default external | Zero/one; managed by default, external preflight required | Supported with separate runtime stores |
| Volumes | Bind, named, tmpfs | Bind, volume Quadlets, tmpfs | Portable core; ownership differs |
| Devices/security | Devices/sysctls/standalone options plus capabilities | Rootful devices and shared-memory sizing; capabilities, read-only root, no-new-privileges | Supported with limitations; rootless rejects devices and `shm_size` |
| Health | Compose defaults | Quadlet defaults | Portable with different defaults |
| Traefik | Common dynamic file | Common dynamic file | Runtime-neutral preparation |
| PostgreSQL | Common reconciliation | Common reconciliation | Runtime-neutral preparation |
| Deployment | Swarm or standalone | One local Quadlet; explicit type must be `container` | Runtime-specific |
| Systemd | Rejected | Supported top-level mapping | Podman-only |
| Application preparation | All; Plex bootstrap Docker-only | All except Plex | Supported with handler limits |
| Drift | Swarm/Compose inspection | Podman inspection | Runtime-specific |

Tests establish schema/render contracts, not live parity for every service.

## Examples

These are synthetic and are not deployed definitions.

### Minimal Docker service

```yaml
example_docker:
  enabled: true
  runtime: docker
  tags: [examples]
  stack: example-docker

  image: registry.example.invalid/demo/app:1.2.3

  deploy:
    type: swarm
    profile: standard
```

### Minimal Podman service

```yaml
example_podman:
  enabled: true
  runtime: podman
  tags: [examples]
  description: Synthetic Podman example

  image: registry.example.invalid/demo/app:1.2.3
  user: "1000:1000"

  deploy:
    type: container
    hosts: example_podman
```

### Infisical lookup-only environment

```yaml
example_lookup:
  enabled: true
  runtime: docker
  tags: [examples]

  image: registry.example.invalid/demo/app:1.2.3

  environment:
    API_VALUE:
      value_from:
        infisical: api_value
    PUBLIC_URL:
      value_template: "https://demo.${example_zone}"
  infisical:
    secrets_map:
      - var: api_value
        path: /Synthetic
        name: API_VALUE
      - var: example_zone
        path: /Synthetic
        name: EXAMPLE_ZONE
        check_mode_value: example.invalid

  deploy:
    type: container
    hosts: example_host
```

### Native secret with default preserve policy

```yaml
example_preserve:
  enabled: true
  runtime: podman
  tags: [examples]

  image: registry.example.invalid/demo/app:1.2.3
  user: "1000:1000"

  infisical:
    secrets_map:
      - var: application_key
        path: /Synthetic
        name: APPLICATION_KEY
        secret:
          name: example_application_key
          uid: "1000"
          gid: "1000"
          mode: "0400"
  secrets: [example_application_key]

  deploy:
    type: container
    hosts: example_preserve
```

### Native secret with reconcile policy

```yaml
example_reconcile:
  enabled: true
  runtime: docker
  tags: [examples]

  image: registry.example.invalid/demo/app:1.2.3

  infisical:
    secrets_map:
      - var: rotating_key
        path: /Synthetic
        name: ROTATING_KEY
        secret:
          name: example_rotating_key
          target: /run/secrets/example_rotating_key
          update_policy: reconcile
  secrets: [example_rotating_key]

  deploy:
    type: swarm
```

### Inheriting target

```yaml
example_family:
  enabled: true
  runtime: docker
  tags: [examples]

  image: registry.example.invalid/demo/app:1.2.3

  environment:
    LOG_LEVEL: info
  infisical:
    secrets_map:
      - var: database_user
        path: /Synthetic
        name: DATABASE_USER

  deploy:
    type: swarm

  targets:
    secondary:
      name: example-secondary

      environment:
        INSTANCE: secondary
      infisical:
        secrets_map:
          - var: secondary_api
            path: /Synthetic
            name: SECONDARY_API
```

### Podman network and systemd policy

```yaml
example_quadlet:
  enabled: true
  runtime: podman
  tags: [examples]

  image: registry.example.invalid/demo/app:1.2.3
  user: "1000:1000"

  named_networks:
    example-net:
      name: example-net
      driver: bridge
      external: false

  ports:
    web:
      published: 8080
      target: 8080
      protocol: tcp

  deploy:
    type: container
    hosts: example_quadlet
  systemd:
    after: [network-online.target]
    restart: on-failure
    restart_sec: 15s
    timeout_start_sec: 900s
```

For complete Podman examples, see `adminer.yml` and `homepage.yml`. For
base-plus-target inheritance, see `radarr.yml` and `sonarr.yml`. Their values are
environment-specific; this reference defines the schema.

## Removed and unsupported fields

These are not supported option-table entries:

- `infisical.secrets_map[].docker_secret`,
  `infisical.secrets_map[].podman_secret`, and old Podman lookup metadata;
- exact `__INFISICAL__:var` environment placeholders;
- secret `immutable`, `replace`, and secret-level `runtime_options` (use
  `secret.update_policy`);
- legacy Podman `container`, `env`, `host_paths`, singular `network`,
  `runtime_options.podman.network`, and `runtime_options.podman.systemd`;
- top-level `themepark` (use `traefik.themepark`);
- generic Compose keys with no repository consumer: `group`, `working_dir`,
  `init`, `stop_signal`, `stop_grace_period`, `pull_policy`,
  `device_cgroup_rules`, `privileged`, `ulimits`, `expose`, `extra_hosts`, and
  `dns`;
- service-level `drift` options.

Strict normalizers reject many retired fields. Older Docker paths without a
top-level whitelist may ignore others; that does not make them supported.
Introduce a field deliberately in its owner, behavioral tests, this reference,
and the ordering guide.

## Author checklist

- Start with `---` and use one catalog key.
- Declare `enabled` intentionally and `runtime` explicitly.
- Follow the style guide; keep `targets` last.
- Pin the image tag.
- Never store secret values; declare lookup paths and value-free metadata.
- Put shared values in the base and target-only differences under `targets`.
- Use canonical `container_host_*` inventory values instead of duplicating host
  identity/storage facts.
- Check runtime limitations before changing `runtime`.
- Run repository validation and a safe check-mode plan before live deployment.

### Private endpoint policies

The [Podman operations guide](../../../../docs/podman-services.md) describes protected
host backend/receiver ports and explicit bootstrap recovery. The shared rootful
bridge is owned by the `podman` role and declared external by its consumers;
a service may instead own a dedicated bridge. Rootless apps keep separate stores. Common `copies[].restart` and `templates[].restart` are strict
booleans, default true; false opts watched route files out of config-only Podman
restarts. Docker does not gain new lifecycle behavior from this flag.

### Operational requirements

Selection tags never activate safeguards. Both adapters check the effective
`operational_requirements` mapping before live deploy/update/recreate/bootstrap
mutation; catalog dispatch checks it before common secret lookup. Independent
NetBox/Infisical roles check every definition before stopping the first consumer.

```yaml
operational_requirements:
  acl: [mgt_backends]
  ownership_transition: true
  restored_data: true
```

Only `acl` (a list of supported scope names), `ownership_transition` (a strict
boolean, default false) and `restored_data` (a strict boolean, default false) are
accepted. `restored_data` requires `ownership_transition: true`. Requirements inherit through the ordinary
recursive base-plus-target merge: ACL lists append without exact duplicates;
an empty target list does not clear inherited scopes. Put requirements on the
effective mgt/worker target when their callers differ. Acknowledgements are
operator inputs, never service defaults or secret values.

| ACL scope | Required strict boolean input | Covered callers/endpoints |
| --- | --- | --- |
| `mgt_receivers` | `services_mgt_receiver_acl_ready` | Loki/Prometheus receivers and their allowed ingress/write paths |
| `mgt_backends` | `services_mgt_backend_acl_ready` | Changed mgt HTTP, metrics, cache and PostgreSQL publications; includes Traefik metrics 18084→8082 |
| `worker_backends` | `services_worker_backend_acl_ready` | Worker 22601–22623 publications and Alloy worker reachability/write paths |
| `bootstrap` | `services_bootstrap_acl_ready` | NetBox/Infisical application, database and cache publications |

`ownership_transition: true` requires
`services_rootless_data_ready[<actual effective service name>]: true` for a
first cutover or an unproved/changed ownership mapping or bind contract, after
consistent backups, old-writer shutdown and verified per-path UID/GID/ACL
translation. Managed, unchanged stores reuse the adapter's owned execution and
account metadata plus the matching generated Quadlet contract.

`restored_data: true` declares that a migrated service carries restored data or
identity. It prevents an absent or empty writable bind root from satisfying
ownership evidence as a genuinely fresh store; the per-service acknowledgement
remains required until managed, unchanged execution is recorded. It does not
claim that the restored files or application identity have been validated.

Routine operations on managed services audit the selected endpoint against the
current installed policy, declared placement/ports/callers, both kernel families
and persistence. Successful audits replace repeated historical ACL inputs for
that operation only. Missing/stale policy and failed audits stop before mutation,
even if an old acknowledgement is supplied. Existing managed declarations are adopted through their established planners and runtime checks. Explicit publications use the automatic locked policy-union lifecycle in [service firewall](../../../../docs/service-firewall.md); no historical ACL flag is required. New unclassified publications fail before mutation. A boolean,
running unit or existing path alone does not establish these prerequisites, and
these checks do not infer completed application acceptance.

First-cutover acknowledgements remain strict booleans. Missing, false, numeric
or string values fail when explicit prerequisites are needed; supplied malformed
values are never coerced. A changed ownership contract still requires the actual
service-name key. Check mode validates declarations and reports a plan without
live audits. `drift`/`remove` retain recovery behavior. Explicit
`podman_services_prepare_execution_only: true` allows deploy/update/bootstrap
account preparation and returns before application files, images, secrets and
listeners; it is invalid with recreate/remove/drift. Acknowledgements never
configure policy or prove its existence. See [maintenance lifecycle details](../../../../docs/podman-services.md).

### Selection tags and cutover batches

- Ordinary service selectors (`traefik`, `loki`, `prometheus`, `haproxy`, `alloy`,
  etc.) and established category selectors remain. A base name selects its
  enabled targets; use an exact target selector for scoped maintenance.
- `haproxy-workers`, `alloy-workers`, `docker-workers`, `mgt-haproxy` and
  `mgt-collector` distinguish worker/mgt targets. The Alloy and HAProxy worker
  targets are disabled in production, so their worker selectors are not
  routine deploy/update instructions. Retained declarations and placement
  exclusions support deliberate rollback enablement only. Explicit `remove`
  with `alloy:workers` or `haproxy:workers` remains supported without enabling
  them, using the retained source Swarm manager's reviewed inventory/controller
  context. Before a rollback starts HAProxy workers, restore and verify their
  metrics firewall coverage as described in
  [worker backend policy](../../../../docs/worker-backend-firewall.md#scope-and-ownership).
- The completed mgt migration retired `mgt-migration`, `mgt-apps`,
  `mgt-monitoring`, `mgt-auth`, `mgt-ingress`, `mgt-dns`, `mgt-unifi`,
  `mgt-receivers`, `mgt-web-utilities` and `worker-backends`. They no longer
  select services. Use ordinary service/target selectors for future changes;
  historical cutover commands are not current deployment instructions.
  Explicit ACL/data requirements and the installed worker policy remain in
  force. The Traefik Theme Park plugin remains independent of its retired
  self-hosted asset server.
- Bootstrap uses independent `netbox_*` / `infisical_*` operation tags, without
  catalog or dynamic inventory dependencies. Retain those recovery interfaces.

The former safeguard-only `mgt-backends` and `mgt-rootless-data` tags are removed.
No safety check reads service tags. Removing or renaming any selector leaves
explicit operational requirements in effect for individual service deployments.
