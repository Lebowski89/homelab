# Rocky PostgreSQL provider reconciliation

Rocky VM9100 hosts the accepted rootless HAProxy PostgreSQL provider and the
local application database clients. The transitional custom provider
(`skynet-rocky-postgres-proxy`) and its custom nft guard remain in place until
the managed equivalent passes staged equivalence and idempotency checks. The
supported backend egress declaration and custom-guard retirement procedure are
covered by [Rocky firewall reconciliation](rocky-firewall-reconciliation.md).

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

## Staged equivalence and idempotency before production replacement

Perform these checks against an isolated fixture or check mode before touching
the running provider:

1. Render the managed `haproxy:mgt` service and its Quadlet/config in check mode
   or an isolated host. Confirm the image digest, account UID 1001, user 99:99,
   read-only/capability settings, published ports, HAProxy frontend/backend
   settings and Patroni primary-check semantics match the captured live
   `skynet-rocky-postgres-proxy` configuration.
2. Render the managed mgt/local-identity firewall policy for the provider and
   declared clients. Confirm the protected endpoint is exactly
   `192.168.80.46:5432` and the caller UID set matches every enabled database
   client (including Infisical), with the controller/recovery paths preserved.
   The existing custom `skynet_rocky_postgres` nft table and
   `skynet-rocky-postgres-firewall.service` remain until this proof and the
   corresponding probes pass.
3. Apply the rendered managed configuration twice on the isolated fixture and
   confirm the second run is changed-free. Repeat the PostgreSQL declaration
   normalization for every database-backed service.
4. In the separately approved maintenance window, stop the custom provider,
   preserve its captured config, retire only the transitional
   `podman-rocky-haproxy`/custom unit and activate the managed `podman-haproxy`
   account with UID 1001. Probe authenticated application access through the
   managed provider, confirm unrelated local UID and direct-backend bypass
   denials, and only then remove the custom nft guard. Keep VM9100 automatic
   startup disabled until the
   [Rocky Gate 0 backup and boot bootstrap](rocky-gate0-preparation.md)
   prerequisites and [reboot acceptance](rocky-reboot-acceptance.md) pass.
