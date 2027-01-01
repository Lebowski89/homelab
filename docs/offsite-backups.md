# Encrypted off-site backups

The off-site backup role installs an explicitly selected, encrypted Restic
workflow for a private source allowlist. It is disabled by default and never
runs merely because the role or playbook is present. Restic encrypts every
snapshot client-side before data leaves the host. The backend is reached only
through `rclone serve restic --stdio`; the controller never uses `rclone sync`
or `rclone copy` as a backup primitive.

This workflow is separate from
[application-state backups](application-state-backups.md) and
[PostgreSQL logical backups](postgresql-logical-backups.md). It does not
replace their recovery points, credentials, retention, or validation jobs.
Those existing backup directories are made inaccessible to the off-site backup
service.

## Design goals and scope

The implementation favors a small, fail-closed operating surface:

- Disabled by default: `offsite_backup_manage: false` and
  `offsite_backup_schedule_enabled: false`.
- One explicit source dataset and one explicit private inclusion allowlist.
- No source mutation, pool import, pool export, mount, unmount, snapshot, or
  property change from the backup path.
- Fixed read-only ZFS snapshot source view by default (`snapshot_view`), with
  explicit live-dataset mode flattening prohibited and no automatic fallback to
  the writable live dataset.
- Strict source identity verification against the expected pool GUID and
  capacity/free-space thresholds, read-only snapshot mount
  (`mountinfo` field 4 `mount_root == "/"`), immutable snapshot GUID/creation
  identity, and per-component inode/device/file-type identities before and
  after every backup while the mountpoint is pinned.
- Client-side Restic encryption over an rclone `serve restic --stdio`
  transport, with no plaintext repository copy operation.
- A dedicated unprivileged account and systemd sandboxing.
- Explicit, separately gated repository initialisation.
- Separated pilot and complete selection files and recovery points, explicit
  integrity checks, local restore verification, and separately authorised C3
  independent recovery acceptance.
- Bounded labels in metrics and no private paths, filenames, snapshot IDs, or
  credentials in Prometheus output or journal logs.

## Privacy and explicit source-selection policy

The source dataset must be declared explicitly by the operator with its pool
name, decimal pool GUID, dataset name, canonical read-only snapshot mountpoint,
and snapshot view policy (`view_mode`, default and production mode
`snapshot_view`; `live_dataset` is an explicit non-default compatibility mode
that is never selected automatically). `phase1rocky` and any dataset within it
are unconditionally forbidden in both Ansible validation and the installed
controller, including when a policy file is hand-edited. Pool identity is
always checked against the expected GUID and `ONLINE` health with
`zpool list -H -p -o name,guid,health,cap,free`; pre-backup, bounded periodic
mid-backup samples (when enabled), and post-backup verification all enforce
`ONLINE` health, `max_pool_capacity_percent`, and optional
`min_pool_free_bytes`. A missing `zpool`/`zfs` executable, malformed
identity/capacity output, or a permission failure fails closed rather than
skipping verification.

In `snapshot_view` mode the mount entry must be read-only in both mount and
superblock options, must be mounted from `dataset@snapshot` (never the plain
live dataset), and the snapshot name must match the anchored
`snapshot_name_pattern`. `zfs get -H -p -o property,value type,guid,creation`
must confirm a real snapshot with a valid GUID and positive creation epoch.
Future timestamps fail closed; pre-backup enforces the configured start-age and
retention limits unless an explicit manual same-snapshot resumption approval
matches the verified repository, snapshot GUID, and selection digest, while
post-backup records the updated snapshot age and retention flag without
imposing a fixed completion deadline on multi-day initial seeding. The optional
canonical `live_mountpoint` is never read by the controller; it is used only
for overlap validation and to hide the online writable dataset from the worker
sandbox.

`skynet` and `skynet/skynetz1` are protected persistent data. The off-site
role never assumes access to them, never selects them by default, and must not
be configured to back up `skynet/skynetz1` in full. An operator who needs
specific files from a separately approved path must provide a narrow private
allowlist and a separately reviewed source declaration. Do not use this role
as a broad whole-pool or whole-dataset copy mechanism. **`skynet` remains
online and writable for normal daily use.** A locally created ZFS snapshot of
the declared dataset is only a local read-only point-in-time source view; only
the privately selected allowlist subset (`selection.json` /
`pilot-selection.json`) is encrypted by Restic and uploaded to Google Drive.
The controller does not treat `skynet` as permanently offline or read-only and
does not upload unselected dataset content.

The inclusion allowlists are private `selection.json` files owned by `root`
and the dedicated backup group, mode `0640`, and kept outside Git. Complete
backups use `selection_file` (default `/etc/offsite-backup/selection.json`);
pilot backups use a distinct `pilot_selection_file` (default
`/etc/offsite-backup/pilot-selection.json`). Each file contains only a schema
version, an optional `scope` (`"pilot"` or `"complete"`), and a non-empty list
of relative entries:

```json
{
  "version": 1,
  "scope": "complete",
  "entries": ["approved_directory", "approved_file.txt"]
}
```

`backup --mode complete` selects `selection_file` and rejects a file declaring
`"scope": "pilot"`; `backup --mode pilot` selects `pilot_selection_file` and
rejects a file declaring `"scope": "complete"`. A shared complete/pilot file
path is rejected by both Ansible validation and controller policy validation.

The controller rejects an empty or missing allowlist, empty or whitespace
entries, `.`, `./`, `/`, `..`, absolute paths, trailing `/`, `//`, any `.` or
`..` path component, glob metacharacters (`*`, `?`, `[`, `]`), newlines,
carriage returns, NUL bytes, duplicate entries, and overlapping
ancestor/descendant entries such as `photos` together with `photos/2025`.
Overlap checks use an ancestor-prefix check scaled to the selection depth
rather than a quadratic pair scan. Selection errors identify only a 1-based
entry number, never the private path.

Every selected path is resolved from the declared mountpoint with `lstat`.
Missing components, symlink components, mount-boundary crossings, special
files, and escaping paths fail closed. Selected directories are walked with
`followlinks=False`; each directory and file must remain on the same device as
the mountpoint, which rejects nested mounts. Absolute symlinks inside a
selected directory are rejected, as are relative or dangling symlinks whose
resolved target escapes the selected entry or source mountpoint. Only regular
files and directories on the verified filesystem are uploaded. The declared
source mount entry in `/proc/self/mountinfo` must have mount root `/`
(`mountinfo` field 4); bind-mounted subtrees, nested mounts, or a non-ZFS
source are rejected.

A selection SHA-256 digest is recorded in private receipts and included as a
non-sensitive `selection:<sha256[:16]>` snapshot tag. Raw selection paths and
filenames are never emitted to logs, metrics, exception messages, or receipts.
The selected paths are written to a private ephemeral `--files-from-verbatim`
file in the runtime or controller state directory and removed in a `finally`
block, including on timeout and `SIGTERM`.

Before a candidate snapshot is promoted, and again when the promoted snapshot
is queried, the controller verifies the snapshot ID, all required non-sensitive
tags (`offsite-backup`, `mode:<mode>`, `run:<run_id>`, selection digest, and
candidate/promoted state tags), and that the snapshot `paths` exactly match the
validated selection path set. This closes the Restic 0.17.1–0.18.1 gap where a
skipped top-level root could still exit 0; a missing or extra path fails closed
without promotion.

The selection source can be configured independently for complete and pilot
selection files (`offsite_backup_selection_source` and
`offsite_backup_pilot_selection_source`):

- `host_file` (default): operator-managed file; setup never overwrites it and
  checks that an existing file is a regular non-symlink file.
- `local_file`: an operator-supplied controller-local file copied atomically
  into place with `no_log` and `diff: false`.
- `infisical`: a value-free Infisical declaration supplying the selection JSON;
  check mode uses a deterministic non-sensitive stand-in and never contacts
  Infisical.

## Least-privilege execution model

The role creates the dedicated system group and non-login system account
`offsite-backup` (shell `/sbin/nologin`, no home directory, no supplementary
group memberships). Privileged names such as `root`, `wheel`, `sudo`, `disk`,
`adm`, `systemd-journal`, `docker`, `podman`, `storage`, `tape`, `cdrom`, and
`floppy` are rejected by validation.

The ownership and permission matrix is intentional:

| Path | Owner:Group | Mode | Purpose |
| --- | --- | --- | --- |
| `/etc/offsite-backup` | `root:offsite-backup` | `0750` | Immutable configuration directory; worker cannot modify it |
| `/etc/offsite-backup/repository` | `root:offsite-backup` | `0640` | Repository endpoint (`rclone:<remote>:<repo-dir>`) |
| `/etc/offsite-backup/repository.password` | `root:offsite-backup` | `0640` | Private Restic repository password |
| `/etc/offsite-backup/policy.json` | `root:offsite-backup` | `0640` | Non-secret controller policy and bounded limits |
| `/etc/offsite-backup/selection.json` | `root:offsite-backup` | `0640` | Private complete-mode inclusion allowlist |
| `/etc/offsite-backup/pilot-selection.json` | `root:offsite-backup` | `0640` | Private pilot-mode inclusion allowlist |
| `/var/lib/offsite-backup-lock` | `root:offsite-backup` | `0750` | Root-owned lock directory; worker cannot create or replace lock files |
| `/var/lib/offsite-backup-lock/operation.lock` | `root:offsite-backup` | `0660` | Single host operation lock file; pre-created by setup, never created by worker |
| `/var/lib/offsite-backup` | `offsite-backup:offsite-backup` | `0700` | Writable state root |
| `/var/lib/offsite-backup/state` | `offsite-backup:offsite-backup` | `0700` | Recovery state, identity receipt, receipts directory |
| `/var/lib/offsite-backup/state/receipts` | `offsite-backup:offsite-backup` | `0700` | Private recovery receipts |
| `/var/lib/offsite-backup/rclone/rclone.conf` | `offsite-backup:offsite-backup` | `0600` | Refreshable OAuth token state |
| `/var/cache/offsite-backup` | `offsite-backup:offsite-backup` | `0700` | Restic cache |
| `/var/lib/node_exporter/textfile_collector_offsite_backup` | `offsite-backup:offsite-backup` | `0755` | Dedicated metrics directory |
| `/var/lib/node_exporter/textfile_collector_offsite_backup/offsite_backup.prom` | `offsite-backup:offsite-backup` | `0644` | Atomically published metrics |
| `/usr/local/sbin/offsite-backup` | `root:root` | `0755` | Installed controller |
| `/usr/local/sbin/offsite-backup.apply-config` | `root:root` | `0700` | Lock-coordinated privileged configuration applier helper |

The controller also verifies at runtime that `rclone.conf` is a regular
non-symlink file with no group/world permission bits, and that the password
and selection files are regular non-symlink files with no group write or
world permissions. A looser mode fails closed.

The service runs as `User=offsite-backup` and `Group=offsite-backup` with
`UMask=0077`, `NoNewPrivileges=yes`, an empty capability bounding set and
ambient capability set, `ProtectSystem=strict`, `ProtectHome=yes`,
`PrivateTmp=yes`, `PrivateMounts=yes`, kernel/control-group protections,
`RestrictSUIDSGID=yes`, and `LockPersonality=yes`. `RuntimeDirectory=offsite-backup`
and `CacheDirectory=offsite-backup` are created with explicit
`RuntimeDirectoryMode=0700` and `CacheDirectoryMode=0700`.
`DevicePolicy=closed` with `DeviceAllow=/dev/zfs r` restricts device access
to read-only `/dev/zfs` for the required pool identity check without granting
general block-device access or elevating the worker. The `check` unit uses
`DevicePolicy=closed` without even read-only `/dev/zfs`; backup and pilot-backup
units retain `DeviceAllow=/dev/zfs r` unchanged. All units receive the single
lock file through `ReadWritePaths=` (never the root-owned lock directory).
When `offsite_backup_source_live_mountpoint` is configured, it is added to
`InaccessiblePaths=`. The `backup`/`pilot-backup` units expose the snapshot
mountpoint read-only, while the `check` unit makes the snapshot mountpoint
inaccessible as well. Manual `init`/`restore-verify` transient units hide both
the snapshot and live mountpoints and expose the lock file; they also carry
bounded `TimeoutStartSec` margins.

Manual execution uses the **same systemd sandbox** rather than an unsandboxed
`become_user` command:

- `backup` (`complete`) runs
  `systemctl start --wait offsite-backup-backup.service`;
- `backup` (`pilot`) runs
  `systemctl start --wait offsite-backup-pilot-backup.service`;
- `check` runs `systemctl start --wait offsite-backup-check.service`;
- `init`, `restore-verify`, and explicitly resumed manual backups run through
  `systemd-run --wait --collect --pipe --quiet` with the equivalent `User`,
  `Group`, `UMask`, capability, mount, kernel, device, `RuntimeDirectoryMode`,
  `CacheDirectoryMode`, `ReadOnlyPaths`, `ReadWritePaths`, `Nice`/I/O priority,
  `TimeoutStartSec`, and `InaccessiblePaths` sandbox properties. The resumed
  backup transient unit uses the same read-only snapshot view, `/dev/zfs`
  read-only device allow-list, read-only configuration, and lock-file-only
  write path as the installed backup service. `restore-verify` additionally
  exposes only the owner-only manifest as read-only and the isolated `0700`
  target as writable.

Setup validation rejects any `.`/`..` path component in configured paths,
rejects controller script destinations inside or overlapping the source
mountpoint or managed directories, validates the snapshot pattern, capacity,
freshness, lock, live-mountpoint, and restore-target boundaries, and rejects
pairwise overlapping managed roots. Setup refuses to modify configuration
while an off-site backup unit is `active` or `activating`. Root creates only
top-level directories plus the root-owned lock directory and pre-created lock
file with `follow: false`; state subdirectories and the metrics pre-initialise
file are created as the unprivileged worker account with `follow: false`.
Repository/password/policy/selection/rclone/controller updates apply
atomically through the lock-coordinated privileged helper while holding the
root-owned lock file. Policy and repository validation happens inside that
lock. The helper rejects symlinks and hardlinked targets along every
ancestor/target, rejects unsafe group/world-writable non-sticky ancestors and
foreign-owned privileged paths, refuses to chown pre-existing foreign
worker-owned files, preserves refreshed `rclone.conf` contents unless reseed
is explicitly true, and emits only a sanitized JSON changed-count summary.

**Outstanding OpenZFS `/dev/zfs` device-access compatibility question:**
`libzfs` (invoked by `zpool list -H -o name,guid,health <pool>`) may attempt to
open `/dev/zfs` with `O_RDWR` even for read-only queries, which cgroups v2
`DeviceAllow=/dev/zfs r` or Rocky SELinux enforcement may reject. P2
deliberately does **not** weaken the sandbox (`DeviceAllow=/dev/zfs rw`),
disable SELinux, or elevate the backup worker to `root` speculatively. The
controller fails closed if `zpool list` cannot verify the pool GUID and health;
the separately authorised disposable OpenZFS 2.4/systemd rehearsal must confirm
actual `libzfs` and SELinux behaviour, and if `O_RDWR` is required, the
boundary must be resolved deliberately (for example via a narrow read-only
pool-identity probe) rather than broadening the worker sandbox.

Only the configuration directory, source mountpoint, writable state/cache/
metrics directories are exposed to the unit. Existing backup credential and
state locations (`/etc/app-state-backup`, `/etc/restic`, `/var/backups`,
`/var/lib/app-state-backup`, `/var/lib/postgres-logical-backup-remote`) are
listed as inaccessible paths. The `node_exporter` service continues to read
the dedicated metrics directory through its existing wildcard textfile
collector configuration.

### Approved-source boundary and truthful TOCTOU assessment

The controller parses `/proc/self/mountinfo` including field 4 (`root`) and
requires `mount_root == "/"` for the declared source mountpoint. It records
the mount ID/root, mountpoint inode and device, and per-component
`(st_dev, st_ino, file_type)` identities for every intermediate component and
final target of every selected entry in a frozen source-identity snapshot. The
same identity is recomputed after `restic backup`; any change fails closed with
`source_changed` and the candidate is not promoted.

**Fixed read-only snapshot source view:** production configuration uses an
operator-created, operator-mounted, read-only ZFS snapshot view instead of a
live writable dataset. During each backup the controller opens and holds a
read-only directory descriptor on the mountpoint before the pre-backup check
and through the post-backup check, compares `fstat` identity with fresh
`lstat` identities, and requires immutable mount ID, snapshot name, GUID,
creation timestamp, mount root, device/inode and selection identities to match
while allowing snapshot age to increase for long-running initial seeding.
This blocks ordinary unmounts and detects remounts/mount-over during backup.
P2 still performs **no** automatic snapshot creation, destruction, mounting,
unmounting, import, export, or other ZFS mutation; snapshot lifecycle remains
operator-managed and separately authorised. `live_dataset` mode remains an
explicit operator override for compatibility only and cannot be selected by
fallback or by omitting the snapshot view fields.

### Snapshot view limits, bounded observation, and lifecycle exclusion

Three independent configurable limits govern snapshot-view backups so that a
multi-day initial seed is not conflated with snapshot staleness or an arbitrary
24-hour completion deadline:

- `offsite_backup_source_snapshot_max_start_age_seconds` (default `86400`,
  bounded `60..2592000`) is checked at backup commencement only. A snapshot
  older than this limit fails closed with `snapshot_stale` before backup starts
  unless the operator supplies an explicit manual same-snapshot resumption
  approval bound to all three verified identifiers:
  `offsite_backup_resume_snapshot_guid`,
  `offsite_backup_resume_repository_id`, and
  `offsite_backup_resume_selection_sha256`. All three variables must be empty
  or all three non-empty and valid, are accepted only for a managed
  `offsite_backup_action: backup` in `snapshot_view` mode with a repository ID
  matching `offsite_backup_expected_repository_id`, and are executed through
  the hardened transient `systemd-run` unit. Resumption relaxes **only** the
  start-age check: read-only mount, anchored snapshot pattern, pool
  health/capacity/free-space, future-clock, and retention-age checks remain
  strict. The three approval values are deliberately never written to
  `policy.json` and never appear in the installed service template or
  scheduled units, so scheduled backups can never inherit a freshness override.
  Private `0600` backup receipts record `resumed_snapshot_continuation` and
  `resumed_snapshot_guid`.
- `offsite_backup_source_capacity_check_interval_seconds` (default `900`,
  bounded `0..86400`; `0` disables mid-run polling) bounds an in-process
  watchdog that periodically checks pool health/capacity/free-space thresholds
  and, in `snapshot_view` mode, current snapshot retention age while Restic is
  active. A mid-backup breach stops the active Restic child gracefully with
  `SIGTERM` (then bounded process-group kill if needed), fails closed with
  `pool_capacity_exceeded`, `source_identity_mismatch`, or
  `snapshot_retention_exceeded`, updates the snapshot retention metrics, clears
  `in_progress`, removes ephemeral files, releases the lock, and preserves all
  prior recovery points. This requires no additional daemon or service and
  performs no automatic snapshot deletion.
- `offsite_backup_backup_timeout_seconds` (default `21600`, configurable up to
  `1209600` / 14 days) bounds the operation duration itself. There is no
  arbitrary 24-hour completion deadline; long-running initial seeding can
  complete while the pre-verified snapshot remains pinned and immutable.
- `offsite_backup_source_snapshot_max_retention_age_seconds` (default `604800`,
  bounded `300..7776000`, must be at least the start-age limit) is the
  permissible snapshot retention age. Exceeding it at backup start or during a
  mid-backup watchdog sample fails closed with `snapshot_stale` or
  `snapshot_retention_exceeded` and sets the
  `offsite_backup_source_snapshot_retention_exceeded` gauge to `1`. Post-backup
  verification records the updated age and retention flag after an uninterrupted
  backup; it does not block completion solely because retention was crossed
  during an already-running long seed.

Pool safety guards `offsite_backup_source_max_pool_capacity_percent` (default
`80`, bounded `1..95`) and `offsite_backup_source_min_pool_free_bytes` (default
`0`, meaning no explicit byte floor beyond the capacity percentage) are
enforced at pre-backup, mid-backup watchdog, and post-backup checks, and a
post-backup breach fails closed without candidate promotion.

**Lifecycle exclusion contract:** any future separately authorised snapshot
creation, mount, rotation, or destruction workflow MUST coordinate on
`/var/lib/offsite-backup-lock/operation.lock` and verify that no off-site
backup service unit is active before unmounting, replacing, or destroying the
mounted snapshot view. P2 itself performs zero automatic ZFS lifecycle
mutations (no creation, destruction, rotation, mounting, unmounting, import,
or export).

## Optional storage isolation

The off-site backup service is static and has no `[Install]` section; only its
timer is enabled under `timers.target`. It declares
`Wants=network-online.target` and `After=network-online.target` only.

The service deliberately does **not** declare `Requires=` or `Wants=` on
`skynet-storage-optional-boot.service` or on any ZFS import or mount unit.
Starting or failing an optional storage boot unit must not pull in the off-site
backup service, and enabling the backup timer must not alter optional storage
boot ordering.

If the declared source view is not mounted at the exact mountpoint, the
controller verifies that the mount table contains the exact expected
`dataset@snapshot` read-only source (or the explicitly configured
`live_dataset` source) and fails closed. It does not create an empty
mountpoint fallback, does not import a pool, does not mount or unmount a
dataset, and does not create or remove snapshots. Mount failure, non-read-only
snapshot mounts, disallowed snapshot names, pool health other than `ONLINE`,
GUID mismatch, future/stale snapshot identity, capacity/free-space threshold
violations, unexpected nested mounts, or changed mount/snapshot identity
before or after backup all abort the operation without promoting a candidate
snapshot.

## OAuth, Infisical, and rclone token preservation

Google Drive access is operator-owned OAuth, not a service-account shortcut.
Prefer the `drive.file` scope (`offsite_backup_rclone_drive_scope: drive.file`),
which limits access to files created or explicitly opened by the application.
`drive.appfolder` and `drive` are accepted only when explicitly selected by
the operator. Keep the OAuth client identifiers, client secret, refresh token,
and repository password in Infisical under the configured paths. The role
declarations are value-free mappings with exactly `path` and `name` keys:

- `offsite_backup_password_secret`: repository password.
- `offsite_backup_rclone_client_id_secret`: Google OAuth client identifier.
- `offsite_backup_rclone_client_secret_secret`: Google OAuth client secret.
- `offsite_backup_rclone_token_secret`: JSON OAuth token state.
- `offsite_backup_selection_secret`: optional selection JSON when
  `selection_source: infisical`.

Secret lookup happens only on the controller through
`hostvars[services_controller_host].infisical_lookup_default_params` and is
delegated to that host. Every task that resolves, validates, or writes secret
material uses `no_log: true` and `diff: false`. Check mode uses deterministic,
non-sensitive `CHECK_MODE_*` stand-ins and never contacts Infisical.

The rclone configuration is intentionally the only writable OAuth token state
owned by the backup account, so rclone can refresh tokens. Routine setup runs
default to `offsite_backup_rclone_reseed_config: false`: when the file already
exists, setup does not render or overwrite its contents and only enforces
ownership and mode `0600`. Refreshed OAuth tokens therefore survive reruns.
Set `offsite_backup_rclone_reseed_config: true` only for an explicitly
authorised operator reseed from Infisical; set it back to `false` afterwards.
Reseeding replaces the token state and requires a fresh verified backup.

## Operations and state

Setup installs Restic and rclone with package state `present` (no automated
package upgrade), requires Restic `>= 0.18.0` for both differentiated
repository/password exit codes (`0.17.1+`) and `restore --exclude-xattr`
(`0.18.0+`), and verifies `restic restore --help` advertises
`--exclude-xattr`. It creates directories and immutable configuration, installs
the controller and lock-coordinated apply helper, pre-initialises the metrics
file only when absent, renders the static service units (`backup`,
`pilot-backup`, `check`) and timer units only for `backup` and `check`, and
applies the explicit scheduling choice. Setup never initialises a repository.

Operations are separate:

1. **Setup**: `offsite-backup.yml` with `offsite_backup_manage: true` and an
   empty `offsite_backup_action`. This validates all inputs before any host
   mutation and converges packages, account, directories, secrets, controller,
   units and timers. Keep `offsite_backup_schedule_enabled: false` until
   acceptance completes.
2. **Explicit gated `init`**: requires `offsite_backup_action: init` and the
   separate `offsite_backup_confirm_init: true` gate, which passes
   `--confirm-empty-target` to the controller. The controller probes the
   repository without retries:
   - exit 0: verifies any configured expected repository ID and returns
     `ALREADY_INITIALIZED` without re-initialising or overwriting state;
   - exit 12: fails closed because the password was rejected;
   - any other exit: fails closed because the repository/backend is unhealthy;
   - exit 10: refuses initialization when `expected_repository_id` is pinned
     (`pinned_repository_missing`), when `state/repository_identity.json`
     already exists (`existing_repository_identity_present`), or when
     `state/recovery_state.json` exists with prior backup/check/restore records
     or is corrupt/unreadable (`existing_recovery_state_present`). Otherwise it
     requires `rclone lsf --max-depth 1` to succeed and produce empty stdout
     before running `restic init`, then confirms a 64-hex repository ID and
     writes a private `0600` repository identity receipt.
3. **Backup**: `offsite_backup_action: backup` with
   `offsite_backup_backup_mode: pilot` or `complete`. `pilot` uses
   `pilot_selection_file` and `complete` uses `selection_file`. The controller
   verifies the expected repository ID, pins the source mountpoint, verifies
   source identity, writes `candidate` snapshot tags including the
   mode/run/selection digest and (in `snapshot_view` mode)
   `zfs-snap-guid:<snapshot_guid>`, verifies source identity (including
   immutable mount/snapshot and per-component inode/type identities) again
   while still pinned, checks the candidate exists with all required tags and
   exact selection `paths`, promotes it to `state:pilot` or `state:complete`,
   re-queries the promoted ID and verifies its tags and exact `paths`, and
   writes a private receipt containing `selection_scope`, `view_mode`,
   `snapshot_guid`, `snapshot_creation`, `resumed_snapshot_continuation`, and
   `resumed_snapshot_guid`. During a long backup, the bounded in-process
   watchdog may stop Restic gracefully if pool capacity/free space, pool
   health, or snapshot retention limits are breached; such an abort fails
   closed without promotion. `pilot` never advances the complete recovery point
   or complete metrics; only `complete` resets partial backup detection. There
   is no `pilot-backup` timer; pilot runs are manual only.
4. **Integrity check**: `offsite_backup_action: check` runs `restic check` with the
   configured bounded `--read-data-subset` (default `1%`). Success advances the
   integrity timestamp; failure preserves the prior success timestamp.
5. **Restore verification**: `offsite_backup_action: restore-verify` with a
   64-hex promoted snapshot ID, an existing empty non-symlink target directory
   owned by the effective user with strict `0700` permissions beneath a
   separate non-symlink `0700` parent owned by the effective user (direct
   placement under `/tmp`, `/var/tmp`, or group/world-accessible directories
   fails with `restore_parent_not_private`) and disjoint from the snapshot and
   live source mountpoints, lock paths, and all managed
   configuration/state/cache/runtime/rclone/metrics roots, and a **required
   non-empty** owner-only (`0600`) expected SHA-256 manifest file. Manifest
   paths with leading or trailing whitespace or any control character are
   rejected, matching the selection rule because Restic's `--include-file`
   trims whitespace per line. Optional `--representative`
   (`offsite_backup_restore_representative: true`) restores only the
   manifest-listed files by writing a private ephemeral `0600` `include-*` file
   with literal glob escaping (`\`, `*`, `?`, `[`, `]` prefixed with `\` and
   each pattern anchored with a leading `/`, so filenames such as `#hash.txt`
   or `!bang.txt` never sit in column 0) and passing `--include-file`; manifest
   filenames never appear on the Restic command line. The ephemeral include
   file is unlinked in `finally:` on success, error, timeout, and `SIGTERM`
   while every manifest file must still restore with matching SHA-256 and no
   unexpected files are tolerated, and `representative_subset` is recorded in
   the receipt.
   Unpromoted `candidate` or missing/wrong-tag snapshots are rejected. Complete and pilot restore verification timestamps
   remain separate. `restore-verify` passes `--no-cache` to Restic so it always
   fetches and decrypts fresh packs rather than relying on a warm local cache,
   and records `verification_scope: local_host_restore_verify` and
   `fresh_cache_used: true` in the private receipt. Restore operations extract
   the mountpoint-relative subfolder
   `<snapshot_id>:<source_mountpoint>` and omit `security.selinux` xattrs with
   `--exclude-xattr security.selinux` so unprivileged restore verification does
   not attempt host parent-directory ownership changes.

`backup`, `check`, `init`, `restore`, and `restore-verify` share the
root-owned, non-worker-writable host-local lock file
`/var/lib/offsite-backup-lock/operation.lock` using `fcntl.flock` with bounded
wait. The controller refuses to create the lock file, rejects hardlinks and
unsafe lock-directory permissions, and checks policy/repository validity only
after acquiring the lock. Contention fails closed before changing recovery
state or metrics. Restic
operations also pass `--retry-lock` for repository-lock contention. Restic
repository/lock commands such as unlock/forget/prune are never invoked
automatically by this controller; only read/check/backup/tag/init/restore
operations needed for this workflow are used. Integrity checks never perform
retention or pruning.

### Graceful timeout shutdown and manual repository lock recovery

Commands start in a new session so Restic and its rclone child share an
isolated process group. On a command timeout or `SIGTERM`, the controller sends
`SIGTERM` to the active Restic child process only (leaving rclone alive for
clean repository lock release), waits up to 30 seconds for Restic
(`GRACEFUL_STOP_TIMEOUT_SECONDS`, strictly below the 300-second systemd
`TimeoutStartSec` margin), then uses process-group `SIGKILL` if needed and
bounds descendant cleanup to five seconds (`DESCENDANT_STOP_TIMEOUT_SECONDS`),
closing inherited pipe descriptors so descendant transports cannot hang the
controller. The same graceful stop is triggered when the bounded mid-backup
pool-capacity/retention watchdog aborts an active backup. The timeout,
watchdog, and `SIGTERM` paths traverse the same failure/finally persistence
logic: they record `operation_failed=1` and `last_run_success=0`, clear
`in_progress=0`, remove private ephemeral `paths-*` or `include-*` files, and
release the host lock while preserving prior recovery success state.

If a repository lock is left stale after an abnormal transport failure, lock
recovery is **operator-only**. Before running any manual `restic unlock`,
verify on every host sharing the repository that no backup, check, tag, or
restore operation is running (`systemctl status` for the offsite backup units
and confirm `/var/lib/offsite-backup-lock/operation.lock` is not held), then run `restic unlock`
manually with the recovery credentials. The controller never runs
`restic unlock`, `forget`, or `prune` automatically.

Restic backup exit code 3 (partial backup) is treated as failure: the
controller records `partial_backup_detected=1`, does not promote the candidate,
and preserves every prior complete, pilot, integrity, and restore-verification
success field. Malformed JSON, missing summary, invalid snapshot IDs, corrupt
recovery state, or an interrupted operation likewise fail closed without
advancing prior success state.

Private receipts live under `<state_dir>/state/receipts` with mode `0600`.
Backup receipts contain the promoted snapshot ID, run ID, repository ID,
selection SHA-256 digest, timestamps, byte counters, view mode, non-sensitive
snapshot GUID/creation metadata, resumption continuation flags, and non-secret
source identity metadata. They do not contain raw selection paths, filenames,
passwords, or OAuth tokens. Restore receipts contain snapshot and verification
counters.

## Independent recovery

Use a promoted snapshot ID from a private receipt or recovery state. `restore`
requires the expected repository identity, a promoted non-candidate snapshot
with matching `state:<state>` and `mode:<state>` tags, coordinates with the
other operations through the root-owned operation lock, requires a `0700`
target owned by the effective user beneath a private `0700` parent that does
not overlap managed paths, and
does not mutate recovery state or metrics:

```bash
sudo -u offsite-backup /usr/local/sbin/offsite-backup \
  --config /etc/offsite-backup/policy.json \
  restore --snapshot-id <64-hex-promoted-snapshot-id> \
  --target <existing-empty-0700-owned-directory>
```

Both restore operations use Restic subfolder restoration
(`<snapshot-id>:<source-mountpoint>`) and pass `--exclude-xattr security.selinux`.
That extracts only the approved mountpoint-relative tree directly under the
target directory instead of recreating host parent directories such as `/mnt`
or `/tmp`, and avoids SELinux xattr ownership failures during unprivileged
verification.

**Local host `restore-verify`** is a separate operation that requires a fresh
empty `0700` target owned by the effective user beneath a dedicated private
`0700` parent, a non-empty owner-only SHA-256 reference manifest file mapping
mountpoint-relative restored paths to digests, and passes `--no-cache` to fetch
and decrypt fresh repository packs. `--representative` limits the restore to
the manifest-listed paths using a private ephemeral `0600` `--include-file`
with literal glob escaping and leading-`/` anchoring, while retaining full
SHA-256 and unexpected-file verification; the ephemeral file is always removed
in `finally:`.
Count-only restores are rejected (`manifest_required`) and never advance the
restore verification success timestamp. On a managed production host, invoke
`restore-verify` through `offsite-backup.yml` with
`offsite_backup_action: restore-verify` (the role runs it in the hardened
`systemd-run` unit with `InaccessiblePaths` hiding the source mountpoint)
rather than an unsandboxed `sudo -u offsite-backup` command:

```bash
sudo -u offsite-backup /usr/local/sbin/offsite-backup \
  --config /etc/offsite-backup/policy.json \
  restore-verify --snapshot-id <64-hex-promoted-snapshot-id> \
  --target <fresh-empty-0700-owned-directory> \
  --expected-manifest <owner-only-reference-manifest-file>
```

`--expected-manifest` is required and accepts only a canonical regular
non-symlink file path owned with no group write or world access (mode `0600`
recommended). Inline JSON is rejected so private filenames never appear in
`/proc/<pid>/cmdline` or process listings.

**C3 independent recovery acceptance** is distinct from local host
`restore-verify`. C3 must identify the exact intended `state:complete` snapshot
of the complete operator-approved selection (never an unpromoted `candidate` or
a pilot snapshot), use separately available emergency credentials rather than
relying solely on the source host's Infisical access, use a fresh empty cache
or `--no-cache`, restore into an isolated `0700` target outside the source
mountpoint, and verify byte-for-byte SHA-256 against an operator-held reference
manifest. Count-only restore verification is never acceptable for C3. For
large multi-terabyte selections, operators can verify full approved-selection
coverage (`restic ls` plus `restic check`) and independently restore
representative files (`--representative`, or manual `restic restore
--include-file` with literal escaped patterns) with separate emergency
credentials and `--no-cache` against operator-held SHA-256 checksums without
requiring a second multi-terabyte disk allocation. Google Drive's 750 GB/day
upload ceiling is treated as a conservative planning assumption only pending
operator-controlled validation against the configured account; offline and
disposable non-Google backend tests prove controller, Restic, and
`rclone serve restic` error-handling paths, not live Google Drive OAuth or
Google-specific quota semantics.

For recovery on a clean host without Ansible, install Restic and rclone from
the distribution, restore the password and OAuth client material to private
root-only or recovery-account-only files, create a private rclone config with
the operator's OAuth parameters and scope, and point Restic at the same
`rclone:<remote>:<repo-dir>` endpoint. Use `rclone serve restic --stdio` as the
Restic rclone program and never use `rclone sync` or `rclone copy`. For
example, with a local recovery-only configuration path:

```bash
restic --repository-file <owner-only-repository-file> \
  --password-file <owner-only-password-file> \
  -o rclone.program=/usr/bin/rclone \
  -o 'rclone.args=serve restic --stdio --config <owner-only-rclone.conf> --timeout 60s --contimeout 30s' \
  snapshots --json
```

Restore from a promoted complete snapshot into a fresh empty directory using
the same repository and subfolder syntax:

```bash
restic --repository-file <owner-only-repository-file> \
  --password-file <owner-only-password-file> \
  -o rclone.program=/usr/bin/rclone \
  -o 'rclone.args=serve restic --stdio --config <owner-only-rclone.conf> --timeout 60s --contimeout 30s' \
  restore <64-hex-promoted-snapshot-id>:<mountpoint> \
  --target <fresh-empty-directory> --verify \
  --exclude-xattr security.selinux
```

Choose only a snapshot carrying `state:complete` when a complete recovery point
is required; never promote or restore an unpromoted `candidate` for production
recovery. Restore into an empty directory outside the source mountpoint,
verify restored content and ownership independently, and keep the source
dataset and existing remote repository untouched until acceptance. Keep an
independent encrypted emergency copy of repository credentials and OAuth
recovery material outside the source host and outside Infisical.

## Metrics contract and P3 alerting semantics

The role uses a dedicated sibling directory,
`/var/lib/node_exporter/textfile_collector_offsite_backup`, which matches the
existing Node Exporter wildcard `--collector.textfile.directory=...*`. It is
owned by `offsite-backup` mode `0755`, while the metrics file is mode `0644`
and published atomically with a temporary file, `fsync`, and `rename`. The
metrics file contains no private labels, paths, filenames, server IDs, or
credentials.

The controller publishes the following gauge families with `# HELP` and
`# TYPE` lines. Operation-labelled families emit one series for each of
`backup`, `check`, and `restore_verify`.

| Metric | Labels | Meaning |
| --- | --- | --- |
| `offsite_backup_in_progress` | `operation` | `1` while an operation is running, `0` otherwise |
| `offsite_backup_last_attempt_timestamp_seconds` | `operation` | Unix time of the last attempt |
| `offsite_backup_operation_failed` | `operation` | `1` if the last attempt failed |
| `offsite_backup_last_run_success` | `operation` | `1` if the last attempt succeeded |
| `offsite_backup_last_duration_seconds` | `operation` | Duration of the last attempt |
| `offsite_backup_last_complete_success_timestamp_seconds` | none | Last successful complete backup timestamp |
| `offsite_backup_last_pilot_success_timestamp_seconds` | none | Last successful pilot backup timestamp |
| `offsite_backup_last_processed_bytes` | none | Processed bytes from the last complete backup |
| `offsite_backup_last_added_bytes` | none | Added bytes from the last complete backup |
| `offsite_backup_last_integrity_check_success_timestamp_seconds` | none | Last successful `restic check` timestamp |
| `offsite_backup_last_restore_verify_success_timestamp_seconds` | none | Last successful complete restore verification |
| `offsite_backup_last_pilot_restore_verify_success_timestamp_seconds` | none | Last successful pilot restore verification |
| `offsite_backup_partial_backup_detected` | none | `1` when a partial backup (Restic exit 3) was detected |
| `offsite_backup_source_snapshot_age_seconds` | none | Age in seconds of the verified read-only source snapshot at backup completion |
| `offsite_backup_source_snapshot_retention_exceeded` | none | `1` when the verified source snapshot exceeded the configured retention age limit |
| `offsite_backup_metrics_generated_timestamp_seconds` | none | Timestamp of the latest atomic metrics publication |

P3 alerting should use bounded labels only and fail closed on missing evidence:

- **Stale complete recovery point**: alert when
  `offsite_backup_last_complete_success_timestamp_seconds` is older than the
  agreed recovery objective (for example 36 hours) or remains zero after
  commissioning.
- **Missing collection**: alert when `offsite_backup_metrics_generated_timestamp_seconds`
  is stale or the metrics file disappears, so a dead timer or node is not
  mistaken for a healthy backup.
- **Operation failure**: alert when
  `offsite_backup_operation_failed{operation=...} == 1` or
  `offsite_backup_last_run_success{operation=...} == 0` with a recent
  `last_attempt_timestamp_seconds`.
- **Partial backup**: alert immediately when
  `offsite_backup_partial_backup_detected == 1`, even though prior complete
  success state is preserved.
- **In-progress hang**: alert when `offsite_backup_in_progress{operation=...} == 1`
  exceeds the bounded service timeout plus margin, indicating a hung or
  orphaned operation.
- **Integrity and restore-verify freshness**: alert when integrity or complete
  restore verification timestamps are missing or older than their scheduled
  cadence, and keep pilot verification visibly separate from complete
  verification.
- **Snapshot view freshness/retention**: monitor
  `offsite_backup_source_snapshot_age_seconds` and alert when
  `offsite_backup_source_snapshot_retention_exceeded == 1`.

Do not alert on raw snapshot IDs or any private selection identifier; those
belong only in private receipts and operator tickets.

## Reconciled acceptance sequence, rehearsal plan, and live authorisation

### 1. Completed offline P2 validation (not live acceptance)

Repository-only P2 validation has completed synthetic unit coverage for the
controller, lock-coordinated configuration applier, negative security/privacy/
recovery-integrity regressions, local Ansible check-mode validation, Jinja
template rendering, and documentation/lint checks. Offline integration tests
also exercise a real local Restic 0.18.0 installation with a synthetic local
repository backend, synthetic `rclone`/`zpool` shims, and local helper/lock/
process-boundary scenarios. These results prove repository logic only; they do
not prove live Google Drive OAuth refresh, Infisical availability, live
OpenZFS/SELinux/systemd behavior, Node Exporter scraping, or production
recovery.

### 2. Outstanding separately authorised disposable rehearsal plan

The following rehearsal is **not authorised by repository implementation** and
must run only against a disposable non-production VM/pool/storage target after
explicit operator authorisation. Record concrete command output, exit codes,
unit properties, and fail-closed evidence for each criterion.

- **OpenZFS 2.4 and mount semantics**: boot/mount a disposable pool, run the
  real `zpool list -H -p -o name,guid,health,cap,free <pool>` and
  `zfs get -H -p -o property,value type,guid,creation
  <dataset>@<snapshot>` probes, and verify the direct read-only OpenZFS
  snapshot mount syntax
  `mount -t zfs -o ro <dataset>@<snapshot> <view_mountpoint>` plus its exact
  `/proc/self/mountinfo` representation (`fstype=zfs`, `mount_root=/`,
  `mount_source=<dataset>@<snapshot>`, with `ro` in both VFS and superblock
  options). This direct `mount -t zfs -o ro` syntax and exact mountinfo shape
  are **not yet empirically proven offline** and are a mandatory disposable
  rehearsal criterion. Also verify optional storage boot isolation and
  child-first mount ordering; pass only when the backup service is not pulled
  in by optional boot, child mounts complete before parent visibility,
  bind-mounted subtrees are rejected, and no automatic ZFS
  snapshot/mount/import/export mutation occurs.
- **Mountpoint pinning and host mount propagation**: under the hardened unit
  (`PrivateMounts=yes`), hold the controller's `O_DIRECTORY` mountpoint pin
  descriptor during a synthetic backup, exercise a host-side lazy unmount,
  remount/mount-over, and concurrent propagation/remount attempt, and pass only
  when non-lazy unmounts fail with `EBUSY`, post-backup `fstat`/fresh `lstat`
  and mount/snapshot identity checks detect replacement or snapshot GUID
  changes, and no candidate is promoted.
- **Systemd sandboxing and manual execution**: verify installed units expose
  `RuntimeDirectoryMode=0700`, `CacheDirectoryMode=0700`,
  `ProtectSystem=strict`, read-only configuration/source paths, writable
  state/cache/metrics paths, and inaccessible prior backup locations. Exercise
  manual `systemctl start --wait` for `backup`/`pilot-backup`/`check`,
  `systemd-run` sandboxing for `init`/`restore-verify`, and the explicit
  same-snapshot resumed-backup transient unit with identical backup sandbox
  properties; confirm no unsandboxed `become_user` path exists and scheduled
  units cannot inherit resumption flags. Exercise both `SIGTERM` and a
  mid-backup synthetic pool-capacity watchdog breach during an active synthetic
  backup: pass only when the child receives graceful termination, state
  records failure with `in_progress=0`, ephemeral `paths-*` and `include-*`
  files are removed, the host lock is released, no automatic snapshot deletion
  occurs, and no orphan process remains after the 30-second grace window.
- **SELinux enforcing and `/dev/zfs` `O_RDWR` compatibility**: on a
  SELinux-enforcing disposable host under `DevicePolicy=closed` and
  `DeviceAllow=/dev/zfs r`, run **both** the sandboxed
  `zpool list -H -p -o name,guid,health,cap,free <pool>` identity/capacity
  query and the sandboxed
  `zfs get -H -p -o property,value type,guid,creation <dataset>@<snapshot>`
  query, and capture AVC denials plus `strace` open-mode evidence for
  `/dev/zfs`. Pass only if read-only device access succeeds for both tools
  without weakening `DevicePolicy=closed`/`DeviceAllow=/dev/zfs r`, disabling
  SELinux, or elevating the worker. If `libzfs` requires `O_RDWR` or SELinux
  denies access, stop and resolve deliberately through a narrow read-only
  pool-identity probe with separate review; do not broaden the worker sandbox
  speculatively.
- **Real Restic >= 0.18.0 through real `rclone serve restic --stdio`**:
  against disposable non-production storage, verify `rclone lsf --max-depth 1`
  empty-target gating, explicit `init --confirm-empty-target`, pilot and
  complete backups against distinct selection files, candidate tag/path
  verification, promotion to `state:pilot`/`state:complete`, `restic check`
  with bounded `--read-data-subset` reads, subfolder `restore --exclude-xattr
  security.selinux`, `--no-cache` restore verification, and refreshed OAuth
  token preservation across routine setup without reseed. Pass only when all
  operations succeed with the expected evidence and no partial snapshot is
  promoted or restored.

### 3. Original C0-C6 production commissioning gates

Each gate below requires **separate operator authorisation**; completion of an
earlier gate, repository merge, or offline validation does not authorise the
next.

- **C0 (read-only preflight and repository-only review)**: complete code,
  role, controller, template, test, and documentation review with synthetic
  offline validation; where separately authorised, perform read-only preflight
  verification of host identity, pool health/GUID, package versions, SELinux
  and `/dev/zfs` behaviour, Node Exporter wildcard collection, and existing
  backup isolation without mutating live pools, services, or secrets.
- **C1 (controlled read-only optional storage commissioning)**: commission
  optional storage (`skynet`) in controlled read-only mode when offline, or
  verify an already-operational read-write pool read-only without exporting or
  remounting it (see
  [Rocky optional daily-use storage boot](rocky-storage-daily-use.md)). Keep
  all off-site backup schedules disabled.
- **C2 (off-site backup setup, gated init, and pilot verification)**: configure
  operator-owned Google OAuth (`drive.file`), value-free Infisical declarations,
  and private `selection.json` plus distinct `pilot-selection.json` outside
  Git; run `offsite-backup.yml` setup with
  `offsite_backup_schedule_enabled: false`; run explicitly gated
  `init --confirm-empty-target` on a confirmed empty Google Drive target and
  pin `offsite_backup_expected_repository_id`; run a `pilot` backup and local
  restore verification with a non-empty `0600` reference manifest.
- **C3 (first complete encrypted off-site recovery point and independent
  recovery acceptance)**: complete the first `complete` backup of the entire
  operator-approved selection (never the full `skynet/skynetz1` dataset), run
  an integrity `check`, and complete C3 independent recovery acceptance as
  defined above: identify the exact intended `state:complete` snapshot, use
  separately available emergency credentials, use a fresh empty cache or
  `--no-cache`, restore into an isolated `0700` target, and verify byte-for-byte
  SHA-256 against an operator-held reference manifest (for large multi-terabyte
  selections, full-selection coverage via `restic ls`/`restic check` plus
  representative file restoration with `--include-file` and literal escaped
  patterns against operator-held SHA-256 checksums is acceptable without a
  second multi-terabyte disk allocation; Google Drive's 750 GB/day ceiling
  remains a conservative planning assumption pending operator account
  validation). Count-only verification is not acceptable. C3 is a hard
  prerequisite before writable daily-use storage transitions or extended disk
  stress testing.
- **C4 (writable daily-use storage transition)**: only after the disposable
  rehearsal prerequisites and the C3 independently restore-verified recovery
  point, transition `skynet` from `C1` read-only to writable daily use where
  applicable, following
  [Rocky optional daily-use storage boot](rocky-storage-daily-use.md).
- **C5 (monitoring, alerting, and scheduled automation enablement)**: deploy
  P3 Prometheus alert rules and dashboards consuming the bounded metrics
  contract, verify live scraping, and only then enable
  `offsite_backup_schedule_enabled: true` for scheduled backup and integrity
  checks.
- **C6 (extended disk stress testing and steady-state operational acceptance)**:
  only after C3 verified recovery and C5 monitoring/alerting are active,
  conduct any separately authorised extended disk stress testing or storage
  qualification and record final operational acceptance.

Until the separately authorised disposable OpenZFS 2.4/systemd rehearsal and
explicit gate authorisations exist, live host, OpenZFS, SELinux, OAuth, and
systemd behaviours remain unproven by this repository.

## Rollback and offline limitations

Rollback is non-destructive:

- Set `offsite_backup_schedule_enabled: false` and rerun setup to disable and
  stop both timers while leaving the installed units and configuration in
  place for inspection.
- To retire a host's managed artifacts, stop timers first, preserve private
  receipts and repository credentials, and remove only the role-owned account,
  configuration, state, cache, metrics file, and unit files after operator
  confirmation. Never delete remote repositories, snapshots, or protected
  source data as part of a rollback.
- If an OAuth refresh token is lost or a reseed was begun, restore the prior
  private credential material from the approved emergency copy or perform a
  separately authorised Infisical reseed and verified backup. Do not modify
  `/var/lib/offsite-backup/rclone/rclone.conf` manually during a rollback.
- Keep prior recovery snapshots and receipts until a replacement recovery path
  is independently verified.

Offline limitations: repository tests prove controller logic, encryption
integration against real Restic, allowlist exclusion, representative
`--include-file` pattern escaping, watchdog termination, metrics shape, and
Ansible rendering/check-mode behavior on synthetic fixtures and a disposable
non-Google/local simulated backend. They do not prove live Google Drive OAuth
refresh, Google Drive-specific 750 GB/day quota/rclone error semantics,
Infisical availability, whether OpenZFS 2.4 `libzfs` can perform read-only
`zpool list` queries under `DeviceAllow=/dev/zfs r` without `O_RDWR`, SELinux
policy on a managed Rocky host, Proxmox/NetBox inventory, real optional ZFS
boot timing, or production systemd/device access. Treat those as live or
disposable commissioning evidence requiring explicit authorisation and recorded
operator acceptance.
