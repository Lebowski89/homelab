# PostgreSQL logical backups

The PostgreSQL role installs the same host-resident logical-backup runner and
systemd job on every host in `tags_postgres`. Each invocation queries the
local Patroni REST endpoint at `127.0.0.1`: the node holding the leader lock
continues, a healthy replica logs a skip and exits successfully, and an
unavailable or unexpected Patroni response fails the job. Timers therefore do
not move during failover.

Patroni replicas provide high availability, not backups.

The [host platform guide](postgresql-platforms.md) covers Fedora/Rocky package and
SELinux prerequisites. ACL and optional Restic dependencies use the host package
manager; runners retain the selected `postgres_patroni_bin_dir`, existing paths,
disabled-by-default remote scheduling and credential handling.

The optional remote layer copies only completed, checksum-verified backup trees
to a provider-neutral encrypted Restic repository. It is intentionally
disabled until a repository and its backend are selected. An optional restore
validation capability restores recent snapshots into an isolated throwaway
PostgreSQL cluster. WAL archiving, point-in-time recovery, and physical base
backups are deliberately deferred.

These local logical backups only become off-host protection when the separate
uploader copies them into the configured encrypted off-host backup repository.

## Configuration

The role defaults are:

| Variable | Default | Purpose |
| --- | --- | --- |
| `postgres_backup_root` | `/var/backups/postgresql` | Protected local backup root |
| `postgres_backup_script_path` | `/usr/local/sbin/postgres-logical-backup` | Installed runner |
| `postgres_backup_manage_timer` | `false` | Enable the timer lifecycle |
| `postgres_backup_timer_name` | `postgres-logical-backup` | Service and timer basename |
| `postgres_backup_timer_on_calendar` | `*-*-* 03:00:00` | systemd calendar |
| `postgres_backup_timer_randomized_delay_sec` | `30m` | Per-node scheduling jitter |
| `postgres_backup_local_retention_days` | `7` | Completed-backup retention |
| `postgres_backup_failed_retention_days` | `2` | Abandoned-staging retention |
| `postgres_backup_metrics_file` | `/var/lib/node_exporter/textfile_collector_postgres/postgres_logical_backup.prom` | Node Exporter metrics file |

The safe role default leaves scheduling disabled. This repository explicitly
sets `postgres_backup_manage_timer: true` in
`ansible/group_vars/tags_postgres.yml`, so all PostgreSQL inventory nodes
receive the enabled timer.

The setup creates the backup root as `postgres:postgres` with mode `0750`,
installs the runner as `root:root` with mode `0755`, and runs the oneshot
service as OS user and group `postgres`. The PostgreSQL Ubuntu package profile
also installs the host ACL utilities Ansible needs to become the unprivileged
OS user `postgres` safely during a manual run. PostgreSQL commands omit `-h`,
use the local Unix socket with peer authentication, and point libpq at a
managed empty protected password file. No PostgreSQL password is stored.

## Provider-neutral encrypted remote backups

Local production and remote transfer are separate operations:

```text
local verified logical backup
          |
          v
completed backup + SUCCESS
          |
          v
checksum verification
          |
          v
Restic encrypted remote snapshot
          |
          v
remote retention
```

`postgres-logical-backup` remains PostgreSQL-specific and performs no network
operations. When remote management is enabled, the role installs Restic and a
separate root-run `postgres-logical-backup-remote` runner on every
`tags_postgres` host. Every node needs the uploader because a completed local
backup stays on whichever Patroni member was leader when it was created.

The remote capability is intentionally disabled until a repository/provider is
configured. Its main variables are:

| Variable | Default | Purpose |
| --- | --- | --- |
| `postgres_backup_remote_manage` | `false` | Install and configure the capability |
| `postgres_backup_remote_enabled` | `false` | Enable upload and maintenance timers |
| `postgres_backup_remote_maintenance_enabled` | `true` | Permit the maintenance timer when remote scheduling is enabled |
| `postgres_backup_remote_repository` | empty | Provider-neutral Restic repository URL |
| `postgres_backup_remote_password_secret` | `/Restic/Postgres` / `PASSWORD` | Infisical repository-password declaration |
| `postgres_backup_remote_backend_environment` | `{}` | Non-secret backend environment |
| `postgres_backup_remote_backend_secrets` | `[]` | Infisical-backed environment declarations |
| `postgres_backup_remote_secret_files` | `[]` | Root-only Infisical-backed files |
| `postgres_backup_remote_options` | `[]` | Additional non-secret Restic argv elements |
| `postgres_backup_remote_retry_lock` | `10m` | Restic repository-lock retry duration |
| `postgres_backup_remote_maintenance_host` | first sorted PostgreSQL host | Sole maintenance scheduler |
| `postgres_backup_remote_snapshot_host` | `postgres_patroni_scope` | Cluster-stable snapshot host identity |
| `postgres_backup_remote_keep_daily` | `14` | Daily snapshots retained remotely |
| `postgres_backup_remote_keep_weekly` | `8` | Weekly snapshots retained remotely |
| `postgres_backup_remote_keep_monthly` | `12` | Monthly snapshots retained remotely |

`manage` controls package, configuration, runner, state, and unit management.
`enabled` controls scheduled network activity. A repository is not required
while both remain false, and this repository does not enable either variable in
`tags_postgres.yml`.

The role writes `/etc/restic/postgres-logical-backup` as `root:root 0700`.
The repository, password, backend environment, and optional backend secret
files are `root:root 0600`. The repository password and backend secrets are
looked up through
`hostvars[services_controller_host].infisical_lookup_default_params` on the
controller. They are never placed in the runner, a systemd unit, or command
arguments. The runner exports `RESTIC_REPOSITORY_FILE` and
`RESTIC_PASSWORD_FILE` and safely sources the protected backend environment.

Backend environment keys must be shell identifiers. Secret files must be
direct children of the protected Restic config directory and use mode `0600`.
Additional Restic options are individual array arguments, never a shell command
and never evaluated with `eval`; keep credentials in Infisical-backed
environment or files instead. Do not embed provider credentials in the
repository URL.

The role records only its declared provider secret-file paths in the root-only
`.managed-secret-files` manifest. When a provider configuration changes, files
that were previously recorded but are no longer declared are removed. Other
administrator-created files in the protected configuration directory are not
scanned or deleted.

### Upload eligibility and snapshot identity

The uploader considers only direct children of `postgres_backup_root` whose
names exactly match `YYYYMMDDTHHMMSSZ` and contain `SUCCESS`. It ignores
staging directories, lock/retention files, arbitrary names, and incomplete
backups. Before upload it runs `sha256sum --check SHA256SUMS` inside the
candidate. A checksum or Restic failure leaves the local backup untouched and
does not create an uploaded-state marker.

Each successful `restic backup` creates one snapshot and then atomically writes
a root-only marker under
`/var/lib/postgres-logical-backup-remote/uploaded/<repository-id>/<backup-id>`.
The namespace is Restic's unique repository ID from `restic cat config`, so
switching providers or recreating a repository at the same URL automatically
makes locally retained backups eligible for the new repository. Marker
directories for prior repositories are preserved. Missing markers retry on
later runs; existing markers skip duplicates for that repository. A separate
local flock prevents overlapping upload processes without changing metrics on
a clean overlap skip. Restic operations also use
`postgres_backup_remote_retry_lock: 10m` by default so short-lived shared
repository lock contention is retried by Restic itself.

Snapshots use the Patroni scope as their stable Restic host and carry these
tags:

- `postgres-logical-backup`
- `cluster=<patroni-scope>`
- `backup-id=<timestamp>`
- `source-member=<inventory-host>`

The source member is diagnostic only. Retention requires the stable host and
both the `postgres-logical-backup` and `cluster=<patroni-scope>` tags. It groups
by host so changing source paths and leaders remain one logical cluster stream.

Upload timers are rendered on all PostgreSQL nodes. A separate Sunday
maintenance timer is rendered only on
`postgres_backup_remote_maintenance_host`; it applies 14 daily, 8 weekly, and
12 monthly retention by default and performs the repository prune. Upload runs
never call `forget` or `prune`.

### Activation workflow

The future administrator must provide the repository URL/server, create a
strong random Restic repository password in Infisical, add any provider
credentials to Infisical, and provide any safe provider options. Then:

1. Set `postgres_backup_remote_repository`.
2. Configure `postgres_backup_remote_backend_environment`, secret environment
   declarations, secret files, or non-secret options required by the backend.
3. Set `postgres_backup_remote_manage: true`.
4. Run `skynet run postgres backup-remote-setup`.
5. After independently confirming the destination, explicitly run
   `skynet run postgres backup-remote-init` once.
6. Run `skynet run postgres backup-remote-run` and inspect snapshots and
   metrics.
7. Verify a restore and a separate copy outside the source writer's access.
   Set `postgres_backup_remote_enabled: true`, rerun setup, and verify the
   timers. On a repository replacement, keep
   `postgres_backup_remote_maintenance_enabled: false` on the full PostgreSQL
   inventory until the new recovery and protected copy are verified. Setup
   records the managed maintenance timer name and runner path in
   `<postgres_backup_remote_config_dir>/.managed-maintenance-unit` as part of
   the locked configuration transaction. Before changing credentials, setup
   stops and disables the configured maintenance timer when maintenance is
   disabled or the recorded identity changes. The pause refuses to proceed
   while maintenance is active or queued in systemd. Let existing maintenance
   finish and retry. Retiring a recorded timer also removes its managed unit
   files and reloads systemd before credential publication. Credential and
   runner replacement holds the existing `remote.lock` and refuses publication
   while a direct upload or maintenance invocation holds that lock.
   Configuration updates stage into invocation-private `.transition-*`
   directories. Obsolete provider files are removed before the managed-secret
   manifest is published. A failed apply rolls back configuration, manifest
   and runner changes. Keep the timer name and runner path unchanged for this
   rollout. A future authorised move must change one identity at a time so an
   old timer cannot prune a replacement repository. Keep existing recovery
   points throughout.

### Upgrading without a recorded maintenance identity

Earlier remote-backup installations can have a live maintenance service unit
and managed credential files without `.managed-maintenance-unit`. Do not remove
the old unit first. The supported bootstrap and recovery procedure is:

1. Keep or restore the previously installed
   `<postgres_backup_remote_maintenance_timer_name>.service` unit file whose
   `ExecStart` matches the configured runner path and `maintenance` argument.
2. Run `skynet run postgres backup-remote-setup` once with the old maintenance
   timer name and runner path unchanged so setup records
   `.managed-maintenance-unit` in the locked configuration transaction.
3. Only after that run succeeds, change the maintenance timer name in one
   setup run and change the runner path in a separate later setup run.

If the unit was already removed, restore that service unit from the prior
deployment or backup before step 2. Setup intentionally refuses to replace
credentials while maintenance authority is unrecorded; manual retirement is
not a substitute for recording identity.

### Configuration setup exclusion and abandoned staging

Remote configuration setup acquires a host-local atomic exclusion directory at
`<postgres_backup_remote_state_dir>/configuration-setup.lock` before reading
the managed-secret manifest and holds it through credential publication, runner
installation, and systemd timer convergence. A concurrent configuration setup
fails closed before manifest inspection. Configuration paths that equal, sit
beneath, or contain the setup exclusion directory are rejected during
validation before mutation. Normal failures release only the lock that this
invocation acquired using non-recursive `rmdir` semantics, so unexpected
contents in the lock directory are never recursively removed.

Before stopping, disabling, or retiring a recorded maintenance timer/service
pair, setup verifies that the installed unit files are regular, root-owned
files matching the recorded managed timer description and runner
`ExecStart`. An unexpected replacement unit fails closed and is left untouched.

Failures during staging or application remove this invocation's
`.transition-*` staging directory and matching staged runner. After an abrupt
interruption such as a killed controller process or host crash, first confirm
no setup, helper, or backup operation is active. Then inspect the stale lock
and abandoned root-owned staging paths (the defaults shown require adjustment
when the path variables are overridden):

```sh
find /etc/restic/postgres-logical-backup -mindepth 1 -maxdepth 1 -type d -name '.transition-*' -print
find /usr/local/sbin -mindepth 1 -maxdepth 1 -type f -name 'postgres-logical-backup-remote.transition-*' -print
rmdir /var/lib/postgres-logical-backup-remote/configuration-setup.lock
```

Remove only the listed abandoned `.transition-*` directory and matching staged
runner after verifying ownership and that no setup is active. Never remove the
live repository, password, backend environment, managed-secret manifest,
`.managed-maintenance-unit`, or another active invocation's staging.

### Rollout constraints and verified limitations

For this rollout, retain the existing repository destination, state directory,
credential paths, runner paths, and all three timer names. Do not run PostgreSQL
configuration setup concurrently with another configuration setup or with
restore-validation reconciliation. The setup exclusion lock serializes remote
backup configuration setup only; restore-validation setup and its failed-idle
guard timer restoration assume exclusive operator reconciliation, so serialize
these runs manually.

These limitations remain intentionally out of scope for this rollout:

- Changing `postgres_backup_remote_state_dir` is not supported in this
  rollout. The installed runner holds `remote.lock` in its rendered state
  directory, while configuration setup locks only the configured state
  directory. Retain the existing state directory. If a future migration is
  authorised, first drain and disable all uploader, maintenance, and
  restore-validation timers, verify no process holds the old `remote.lock`,
  and only then apply a staged state-directory migration.
- An interrupted maintenance runner-path or timer-name change can leave the
  recorded identity out of sync with the installed units, or leave the old
  units only partially retired. A normal setup retry can refuse to proceed.
  Keep scheduling paused and recover the last verified matching identity and
  unit files before retrying. Keep runner paths and timer names unchanged for
  this rollout.
- `.managed-maintenance-unit` is reserved for the managed maintenance identity
  record. If an earlier installation used that filename for a managed provider
  credential, changing declarations alone is not enough because setup rejects
  the old path in the existing managed-secret manifest. Pause scheduled
  operations, move that credential to a non-reserved destination, update its
  backend reference and declaration, remove the old path from the on-disk
  managed-secret manifest, and remove the old credential file only after
  confirming no process uses it. Then run setup with unchanged maintenance
  timer/runner identity to record `.managed-maintenance-unit` and reconcile the
  moved credential.

### Recovery from interrupted credential publication

Credential publication rolls back handled failures, but an abrupt interruption
such as `SIGKILL` or host loss can leave a mixed repository/password/backend or
manifest/runner state and abandoned staging. Recover before allowing scheduled
operations to run:

1. Record the intended scheduler settings and timer states. Stop and disable
   the uploader, maintenance, and restore-validation timers on every host where
   they are installed. Keep these three scheduling flags false on the full
   PostgreSQL inventory throughout reconciliation and manual verification:

   ```yaml
   postgres_backup_remote_enabled: false
   postgres_backup_remote_maintenance_enabled: false
   postgres_backup_restore_validation_enabled: false
   ```

   Keep `postgres_backup_remote_manage` and
   `postgres_backup_restore_validation_manage` true so the role can reconcile
   the runners and disabled units. Set the scheduling flags in the effective
   inventory or save the YAML block as a local `postgres-scheduling-paused.yml`
   for the `--extra-vars` commands below.
2. Before publishing credentials, use `systemctl show` and
   `systemctl list-jobs` to verify all three timer and service pairs are inactive
   or failed and have no queued jobs on their respective hosts. Let active or
   queued services finish. Confirm manually invoked upload, maintenance, and
   validation runners and any other setup or configuration helper have exited.
   Recover an empty stale setup exclusion directory with `rmdir` and remove
   only verified abandoned `.transition-*` staging as described above.
3. Rerun `skynet run postgres backup-remote-setup` with the retained repository,
   state directory, credential paths, runner paths, and timer names. Verify the
   intended repository identity and access, managed manifests and runner
   configuration, and the existence of the protected recovery point. Handle
   credential files privately.

   ```bash
   skynet raw --tags postgres_backup_remote_setup --extra-vars @postgres-scheduling-paused.yml
   ```

4. Run `skynet run postgres backup-restore-validation-run` with the same false
   scheduling flags. This command reconciles both sets of timer units before
   explicitly invoking the validator on its designated host. The false flags
   keep those timers disabled and allow the manual run. Confirm that the restore
   succeeds and all three timers remain disabled. A failed verification leaves
   the schedules paused.

   ```bash
   skynet raw --tags postgres_backup_restore_validation_run --extra-vars @postgres-scheduling-paused.yml
   ```

5. After verification succeeds, restore the recorded scheduling flags and run
   `skynet run postgres backup-restore-validation-setup` to reconcile the remote
   and validation timers. Confirm their intended enabled and active states.

Normal role execution and setup never initialize, upload, forget, or prune.
All remote actions first probe `restic cat config`. Explicit initialization
runs `restic init` only when that probe returns the precise missing-repository
exit code `10`. An existing repository returns success; wrong-password exit
`12` and every connectivity/backend failure fail without initialization.
Minimum supported Restic version is 0.17.1 because these workflows rely on
the differentiated repository and password failure exit codes.
Upload and maintenance use the same probe but never initialize. Check-mode
variants render and validate configuration, substitute deterministic secret
stand-ins, and print the planned action without contacting Infisical or Restic.

### Automated restore validation

Restore validation is a separate, opt-in capability. It runs only on
`postgres_backup_restore_validation_host`, which defaults to the single Restic
maintenance host, and reuses the protected repository, password, backend
environment, provider files, Restic options, and retry-lock configuration.
Both `postgres_backup_restore_validation_manage` and
`postgres_backup_restore_validation_enabled` default to `false`; the latter
controls a Sunday 07:00 timer with up to 30 minutes of randomized delay, after
the normal Sunday 05:00 maintenance window without a hard dependency.

Each run uses `restic snapshots --json` and selects the newest timestamped
snapshot whose host is the stable Patroni scope, whose tags identify the
PostgreSQL logical-backup stream and cluster, and whose single
`backup-id=<timestamp>` matches its path beneath `postgres_backup_root`.
The snapshot must be no older than
`postgres_backup_restore_validation_max_snapshot_age_hours` (48 by default).
The validator restores that exact snapshot subdirectory beneath a unique,
root-bounded workspace only after checking the configured free-space floor.

The restored `SUCCESS`, `SHA256SUMS`, manifest, non-empty `globals.sql`,
and every declared custom-format dump are revalidated. The manifest must
exactly match the dump files; missing, duplicate, unsafe, or unexpected dumps
fail before PostgreSQL starts.

The throwaway PostgreSQL 18 cluster and its PostgreSQL clients run as the
dedicated non-login OS user `postgres-restore`. Each invocation uses a fresh
network namespace and an environment without repository credentials. The
cluster uses a private filesystem socket, its own PGDATA, a non-production port,
and configurable deterministic `UTF8` / `C.UTF-8` encoding and locale defaults.
These defaults do not claim to reproduce the source cluster locale. Before any
database is created, the validator queries
`data_directory`, `listen_addresses`, `unix_socket_directories`, and
`port` through explicit socket, port, and user arguments and requires exact
agreement with the temporary configuration. Every dump is then restored
sequentially into one clean `template0`-based validation database using
`--exit-on-error --no-owner --no-acl --no-tablespaces`, followed by generic
connectivity and catalog queries. The database is dropped before the next
dump, bounding active expanded storage to one source database.

`globals.sql` remains checksummed, required, remotely protected, and available
for deliberate disaster recovery, but the automated validator never executes
it. Cluster-global SQL can contain roles and tablespace paths with host-level
effects, so automated validation intentionally proves database archive
restorability independently from production ownership, ACL, and tablespace
state.

The validation root is `root:postgres-restore` mode `0710`. The run workspace
stays private through manifest and hash verification. The runner makes the
verified dump files and their parent directories root-owned before granting
read access and starting PostgreSQL. The validator stops the temporary cluster
and removes only its strictly named run workspace. Before stopping PostgreSQL recorded in an old
workspace, cleanup proves through `/proc` that the process belongs to
`postgres-restore` and uses that exact validation PGDATA. Ambiguous or reused
PIDs fail closed. An overlap exits successfully without overwriting health
metrics.

When changing the validation identity or work root, setup stops and disables
the validation timer before changing workspace ownership. It refuses to
continue while an active validation service or queued systemd start exists and
never terminates an active validation; let it finish and retry. When that
pre-mutation idle guard fails, setup restores a persistently enabled validation
timer with persistent enablement and a runtime-only `enabled-runtime` timer
with `systemctl enable --runtime --now`, but only if no transition marker
exists and the installed runner and workspace are still a consistent pair;
otherwise it leaves the timer stopped and fails the run. Because that rescue
uses observations taken earlier in the play, do not run concurrent
restore-validation reconciliation or another configuration setup; it is not
serialized by the workspace transition lock. A failed recovery preserves any
inherited transition marker, and the rescue handler always re-fails the play
after restoring timer state. The workspace
transition takes the runner's existing `validation.lock` without replacing its
inode and holds that lock across the pending-run inspection, runner replacement
and workspace ownership change. It also refuses when any process already has
the installed runner open, closing the delayed manual-invocation window while
checking again around replacement. This serializes manual invocations as well
as scheduled jobs: a concurrent validator skips as overlapping and no old
runner can execute against a partially migrated workspace. A persistent
`.validation-transition` marker covers the transition until both runner and
workspace ownership are consistent; the updated runner refuses to validate
while that marker exists, and the next setup detects either the marker or an
older runner independently of the workspace group and completes recovery.
Inspect the previous work root for direct `run-*` children, and reconcile any
interrupted run with its original validator before installing the new
configuration. Verify the old work root has no live validation process or
pending run before re-enabling the timer. An ownership change refuses an
existing pending run while holding the lock. Keep production's local sockets on
peer authentication and keep the validation identity out of production groups.
Real attempts atomically publish:

- `postgres_backup_restore_validation_last_attempt_timestamp_seconds`
- `postgres_backup_restore_validation_last_success_timestamp_seconds`
- `postgres_backup_restore_validation_last_run_success`
- `postgres_backup_restore_validation_last_duration_seconds`
- `postgres_backup_restore_validation_last_database_count`
- `postgres_backup_restore_validation_last_snapshot_timestamp_seconds`

The success timestamp, database count, and snapshot timestamp describe the
latest fully successful validation and are preserved on failure. Metrics have
no database, snapshot, repository, provider, or host labels.

### Conceptual backend examples

These examples use placeholders and do not recommend a provider.

Unconfigured safe state:

```yaml
postgres_backup_remote_manage: false
postgres_backup_remote_enabled: false
postgres_backup_remote_repository: ""
```

Conceptual SFTP state:

```yaml
postgres_backup_remote_repository: sftp:backup@example.invalid:/srv/restic/postgres
postgres_backup_remote_secret_files:
  - path: /etc/restic/postgres-logical-backup/backend-key
    infisical:
      path: /Restic/Postgres
      name: SFTP_PRIVATE_KEY
    mode: "0600"
postgres_backup_remote_options:
  - --option
  - sftp.command=ssh -i /etc/restic/postgres-logical-backup/backend-key
```

Before using SFTP, independently verify the server host key and install it in a
root-readable known-hosts file. Do not disable strict host-key checking and do
not automatically trust the first presented key.

Conceptual S3-compatible state:

```yaml
postgres_backup_remote_repository: s3:https://objects.example.invalid/backups/postgres
postgres_backup_remote_backend_environment:
  AWS_DEFAULT_REGION: example-region-1
postgres_backup_remote_backend_secrets:
  - env: AWS_ACCESS_KEY_ID
    path: /Restic/Postgres
    name: S3_ACCESS_KEY_ID
  - env: AWS_SECRET_ACCESS_KEY
    path: /Restic/Postgres
    name: S3_SECRET_ACCESS_KEY
```

No provider URL, account, credentials, or SSH host key is committed by this
phase.

## Backup contents and completion contract

At runtime, the leader queries `pg_database` and includes every database that
is connectable and is not a template. The retired Ansible
`postgres_backup_dbs` allowlist no longer controls either scheduled or manual
backups. Discovered names must match the runner's safe filename convention
(`A-Z`, `a-z`, digits, underscore, period, and hyphen); an unsafe name fails
the whole run rather than being interpolated into a path.

A completed backup has this layout:

```text
/var/backups/postgresql/
└── 20260811T013000Z/
    ├── databases/
    │   ├── gotify.dump
    │   └── postgres.dump
    ├── globals.sql
    ├── manifest.txt
    ├── SHA256SUMS
    └── SUCCESS
```

Each database is written with `pg_dump --format=custom` and immediately
checked with `pg_restore --list`. `pg_dumpall --globals-only` captures roles
and other cluster globals; treat `globals.sql` as sensitive because it can
contain password hashes. The manifest records timestamps, host/member,
PostgreSQL version, format, discovered database mapping, globals status, and
verification status. `SHA256SUMS` deterministically covers all dumps,
`globals.sql`, and `manifest.txt`.

Work remains in `.staging-<UTC timestamp>-<pid>` until every dump,
verification, globals capture, manifest, and checksum succeeds. Only then is
`SUCCESS` created and the directory renamed to its final UTC timestamp. A
failure exits non-zero and leaves identifiable staging data. The runner uses a
local `flock` file to prevent overlaps.

Only after promotion does retention consider direct children of
`postgres_backup_root` whose names exactly match the completed or staging
formats. Completed and abandoned staging directories use their separate
retention periods, so a failed pre-promotion backup cannot remove an older
completed backup.

## Metrics

Ansible creates a dedicated sibling metrics directory as
`postgres:postgres 0755` and pre-creates the configured file as
`postgres:postgres 0644`. The shared Node Exporter collector directory remains
owned by Node Exporter and is not made writable by `postgres`; Node Exporter
reads both directories through the configured textfile-directory glob. The
runner writes a complete temporary file in its dedicated directory and then
atomically renames it over the `.prom` file. It publishes these gauges:

- `postgres_backup_last_attempt_timestamp_seconds`: last leader attempt, also
  updated when the local Patroni endpoint fails.
- `postgres_backup_last_success_timestamp_seconds`: last fully promoted,
  verified backup.
- `postgres_backup_last_run_success`: `1` for the last completed leader
  attempt, `0` for a failed/in-progress leader attempt.
- `postgres_backup_last_duration_seconds`: duration of the latest leader
  attempt.
- `postgres_backup_last_size_bytes`: size of the latest successful backup.
- `postgres_backup_last_database_count`: database count in the latest
  successful backup.

A normal replica skip and a local overlap skip do not overwrite genuine backup
health. A failed metrics write is visible as a failed systemd invocation; it
cannot turn a failed database backup into a success.

The remote uploader atomically publishes a separate metrics file containing:

- `postgres_backup_remote_last_attempt_timestamp_seconds`: the latest
  non-overlap upload attempt.
- `postgres_backup_remote_last_success_timestamp_seconds`: the latest actual
  successful upload; a successful no-work run preserves it.
- `postgres_backup_remote_last_run_success`: whether the whole uploader run
  completed, including successful no-work runs.
- `postgres_backup_remote_last_duration_seconds`: duration of the latest run.
- `postgres_backup_remote_last_uploaded_count`: backups uploaded by that run.
- `postgres_backup_remote_pending_count`: eligible unmarked backups remaining
  after discovery at completion or failure. It is `0` if a preflight failure
  occurs before local eligibility can be counted.

Repository URLs, hostnames, backup IDs, and credentials are not metric labels.

## Setup, manual runs, and inspection

A normal full play configures the runner and timer but does not run an
immediate backup. The operation tags are:

- `postgres_backup_setup`: configure only.
- `postgres_backup_run`: configure, find the current Patroni leader, invoke
  its installed runner, wait, and report `POSTGRES_BACKUP_RESULT`.
- `postgres_backup`: compatibility alias for configure and run.

Equivalent wrapper commands are:

```bash
skynet run postgres backup-setup
skynet run postgres backup-run
skynet run postgres backup
```

Remote Restic operations use distinct tags and commands:

```bash
skynet run postgres backup-remote-setup
skynet run postgres backup-remote-init
skynet run postgres backup-remote-run
skynet run postgres backup-remote-maintenance
skynet run postgres backup-restore-validation-setup
skynet run postgres backup-restore-validation-run
```

The corresponding raw tags are `postgres_backup_remote_setup`,
`postgres_backup_remote_init`, `postgres_backup_remote_run`, and
`postgres_backup_remote_maintenance`. Manual upload runs on all PostgreSQL
nodes; init and maintenance run only on the deterministic maintenance host.
Restore-validation setup and manual execution use
`postgres_backup_restore_validation_setup` and
`postgres_backup_restore_validation_run`, and run only on the designated
validation host.

In check mode, `skynet check postgres backup-run` configures and validates the
backup resources, then reports that it would discover the leader and invoke
the runner. It does not query Patroni or run a backup.
`skynet check postgres backup-restore-validation-run` reports the isolated
restore plan without contacting Restic, restoring data, starting PostgreSQL, or
cleaning real workspaces.

The runner repeats the local leader check even after Ansible selected a leader,
so a failover between discovery and execution cannot produce a backup on a
replica. It also enters its protected backup root before doing any work, so a
direct invocation does not depend on whether the caller's working directory is
accessible to OS user `postgres`.

Inspect the schedule and logs on a PostgreSQL node with:

```bash
systemctl status postgres-logical-backup.timer
systemctl status postgres-logical-backup.service
journalctl -u postgres-logical-backup.service
```

The existing restore workflow accepts custom-format archives. For example, a
specific generated archive can be supplied as an absolute path:

```yaml
postgres_restore_dbs_map:
  - db: gotify
    file: /var/backups/postgresql/20260811T013000Z/databases/gotify.dump
```

Inspect restore-validation scheduling and logs on its designated host with:

```bash
systemctl status postgres-logical-backup-restore-validation.timer
systemctl status postgres-logical-backup-restore-validation.service
journalctl -u postgres-logical-backup-restore-validation.service
```

WAL/PITR, physical backups, automatic execution of cluster globals, and
application-specific semantic queries remain separate recovery decisions.

## Rocky migration prerequisite

Keep the current PostgreSQL logical backup timers in service. Confirm recent
successful remote uploads and isolated restore validation before the combined
Rocky cutover. The encrypted Blacktop archive and isolated Vaultwarden restore
are independent evidence alongside the managed Fedora repository and its
42-database restore. Refresh both recovery paths after freezing writers.

The 16 December complete backup measured 332,419,072 bytes. At that size,
34 daily, weekly and monthly retention slots would use up to about 11.3 GB
before deduplication, repository overhead and growth. Reserve at least
20 GiB on an independent destination as an initial planning allowance,
then measure actual retention, prune and restore requirements. Verify the
restore host's workspace against the configured free-space floor and the
size of the largest restored database. Keep the PostgreSQL repository
separate from Fedora and Rocky application repositories.

Use the existing activation workflow and keep all three scheduling flags from
the interrupted-publication procedure false for the first manual runs. For SFTP,
use a dedicated repository account, a root-only Infisical-backed key and a pinned
host key for the checked address. The existing `postgres_backup_remote_options`
supports `sftp.args=-F /etc/restic/postgres-logical-backup/ssh_config`. Place the
root-owned SSH configuration and known-hosts file on each uploading member
and the designated restore host using trusted fingerprints. Set
`StrictHostKeyChecking yes`, `IdentitiesOnly yes` and a dedicated key. Keep
offline recovery access independent of those PostgreSQL members and Infisical.
A restricted SFTP writer can still remove data it owns. Manifests and hashes
detect inconsistent backup artifacts. Repository writers can supply both the
data and the hashes, so use trusted repository writers and retain a verified
copy under destination-controlled credentials outside their write scope.

On the commissioning inventory, select the dedicated repository, set
`postgres_backup_remote_manage: true`,
`postgres_backup_restore_validation_manage: true`,
`postgres_backup_restore_validation_max_snapshot_age_hours: 36` and
`postgres_backup_restore_validation_work_root: /var/lib/pg-restic-verify`.
The validator places its Unix socket under a unique run directory. A short
workspace path keeps the full socket name within Linux's path limit. Run
`skynet check postgres backup-remote-setup` and
`skynet check postgres backup-restore-validation-run` before applying setup.
Initialize only the confirmed empty new repository through the explicit
init operation. Run the manual upload and
`skynet run postgres backup-restore-validation-run`. Verify the snapshot age,
expected database roster, isolated PostgreSQL restore and alerts. Independently
verify when the selected dump was captured using its `backup-id` and the
checksummed manifest's `completion_utc`, against the 36-hour recovery objective.
The validator measures Restic snapshot age, so a recent upload can contain an
older dump. Measuring capture age automatically is a separate follow-up.
Enable managed timers only after the independent copy and isolated
restore are verified. Use an always-on destination or a proven wake
window that covers the upload and retry schedule. Preserve the existing
retention defaults. Refresh and verify the recovery points after
quiescing cutover writers.
