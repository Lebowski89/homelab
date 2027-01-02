# Rocky PostgreSQL provider reconciliation

Rocky VM9100 hosts the accepted rootless HAProxy PostgreSQL provider and the
local application database clients. The managed provider transition and
both-family firewall equivalence checks are complete. The superseded custom
PostgreSQL nft table is absent; `skynet-rocky-postgres-firewall.service` is
disabled/inactive with its captured artifacts under `/etc/skynet-rocky-postgres/`
and the accepted deferred marker retained. The remaining
[Rocky firewall reconciliation](rocky-firewall-reconciliation.md) procedure
covers only the redundant NetBox, Infisical and Traefik custom guards and
explicitly excludes the retained PostgreSQL artifacts.

## Managed declaration

`ansible/group_vars/all/services/haproxy.yml` target `mgt` declares the
supported rootless provider:

- account `podman-haproxy`, host UID/GID `1001`, container user `99:99` with
  `keep-id` mapping;
- accepted image pin
  `docker.io/library/haproxy:3.4-alpine@sha256:7af8255207ee9964ccb4eec8ce4b7a40b777769665e3ae83897fb01b24d8a43a`;
- read-only root filesystem, `cap_drop: [ALL]` and `no_new_privileges`;
- PostgreSQL publication `192.168.80.46:5432` and Prometheus metrics
  publication `192.168.80.46:18405` mapped to the managed configuration;
- managed configuration template rendered into the owned FireCuda appdata path
  with private SELinux relabeling and the same HAProxy timeouts, backend
  health check and Patroni leader checks;
- the existing `service_firewall` mgt/local-identity architecture protects the
  private publications and derives the declared PostgreSQL clients from their
  enabled `postgres` declarations.

Every database-backed canonical service declares `postgres.enable: true`.
Rocky uses its system `/usr/bin/python3` interpreter (which includes
`psycopg2`) with `service_common_postgres_operator_context: false` and
`service_common_postgres_become: false`. The delegated database module runs as
the SSH controller account in the user slice admitted by the managed firewall.
Exact per-database Patroni HBA rules for the Rocky controller source are
declared through `postgres_patroni_pg_hba_extra`: the existing Infisical client,
the restored Autobrr database, and the exact `postgres` maintenance database
used by the delegated `community.postgresql.postgresql_db` check. These narrow
rules keep the existing `sslmode=disable` acceptance and do not add a broad
`all` database grant for Rocky.

The Bazarr handler continues to use the documented `prep.postgres` contract and
now converges `postgresql.enabled`, host, port, database and credentials from
the supported declaration without a manual post-deploy edit. TLS remains
deferred as previously accepted (`sslmode=disable`); this work does not change
database credentials, schemas, migrations or PostgreSQL versions.

## Rootless startup readiness

Every rootless Podman service with `postgres.enable: true` resolves its
declared provider address and renders a bounded
`ExecStartPre=/usr/local/bin/skynet-require-postgres <host> <port>` guard after
any existing ZFS or NFS startup guards. Implicit readiness applies only to
rootless Podman execution, including bootstrap definition validation; rootful
Podman and Docker declarations keep their existing behavior. The readiness
host is validated as a literal IP address or DNS hostname, rejecting systemd
specifier and variable-expansion characters and escaping those markers in the
rendered unit. Infisical declares the same guard with
`postgres.enable: false` and `postgres.startup_readiness: true` so it can keep
its existing bootstrap database lifecycle while waiting for the same managed
provider. Client-only declarations such as Adminer do not wait for the
provider before starting.

Each guard runs inside that service's own rootless user systemd manager. It
does not depend on ordering between separate `user@<uid>.service` managers.
The verifier retries until a bounded 60-second deadline with exponential
backoff (no initial fixed sleep): it sends a credential-free PostgreSQL v3
startup probe to the managed HAProxy publication and accepts only a framed
PostgreSQL authentication request or a non-transient PostgreSQL error response
from the backend. ErrorResponse SQLSTATE classes 08 (connection exception), 53
(insufficient resources), 57 (operator intervention, including 57P03
`cannot_connect_now` during startup/shutdown) and 58 (system error) are treated
as not ready and retried. An open TCP listener, an HTTP response, a malformed
error response, or a connection closed before a PostgreSQL message is not
accepted. HAProxy admits only a healthy Patroni primary, and the protocol
response proves the actual PostgreSQL backend is serving. Firewall
caller identities, provider endpoints, HBA rules, application credentials and
container images remain unchanged. An unavailable provider fails closed; the
service unit's existing restart policy retries startup after the bounded wait.

## Accepted transition and retained rollback boundary

The managed provider is live on Rocky under `podman-haproxy` UID/GID 1001 with
the accepted HAProxy digest, read-only config/image, private
`192.168.80.46:5432` and `:18405` publications, and managed egress limited to UID
1001 for pg95–pg97. The live checks confirmed PostgreSQL protocol responses for
the accepted application callers, denial for unrelated local/root identities and
direct backend attempts, and a compliant both-family managed policy. Reload-only
Patroni HBA entries preserve existing rules; no PostgreSQL or Patroni restart is
part of this reconciliation.

The accepted [Rocky VM9100 reboot acceptance](rocky-reboot-acceptance.md) passed
on 26 December and the separately approved saved plan enabled automatic startup.
Preserve the disabled custom unit, policy artifacts, `/etc/skynet-rocky-postgres/`
recovery files and deferred marker for rollback. Do not remove them under the
NetBox/Infisical/Traefik guard procedure or overwrite the current managed policy
union with an old snapshot. If a future approved change revisits the provider,
render and check it in isolation, require a changed-free second run, re-probe
allowed and denied local UID and direct-backend paths in both families, and
retain the captured rollback artifacts until the operator ends source retention.
