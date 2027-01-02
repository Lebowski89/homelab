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

Package A uses a selection-only staging architecture. The operator prepares a
read-only staged snapshot view containing only the material approved for the
requested scope, provides distinct published mount paths for `pilot` and
`complete`, and records a root-owned approval for each scope. The original
snapshot, live writable dataset, aliases, and unrelated host mounts are never
exposed to the backup worker. Production staging location, capacity,
preparation mechanism, and retention remain operator-owned and are deliberately
not assumed by the role; both staging view paths default to empty and setup
validation fails closed until the operator supplies distinct canonical values.

The source dataset must be declared explicitly by the operator with its pool
name, decimal pool GUID, dataset name, canonical logical backup mountpoint,
`view_mode: snapshot_view` (the only accepted mode; `live_dataset` is rejected
for managed and direct-controller backups), distinct `staging_views.pilot` and
`staging_views.complete` paths, and snapshot view policy. `phase1rocky` and any
dataset within it are unconditionally forbidden in both Ansible validation and
the installed controller, including when a policy file is hand-edited.

Before walking any selection entry or contacting the backup repository, a
managed backup requires the root-owned approval file for its scope under the
root-owned approval directory. Publication is serialized on the host
`operation.lock` through the controller command:

```bash
sudo /usr/local/sbin/offsite-backup \
  --config /etc/offsite-backup/current/policy.json \
  publish-approval --scope complete \
  --original-snapshot-name <approved-source-snapshot-name> \
  --original-snapshot-guid <decimal-original-snapshot-guid> \
  --staging-dataset <staging-dataset> \
  --staging-snapshot-name <staging-snapshot-name> \
  --staging-snapshot-guid <decimal-staging-snapshot-guid> \
  --staging-live-mountpoint <canonical-staging-dataset-mountpoint>
```

The publisher opens the operator-published read-only staging view with a root
descriptor, verifies its ZFS snapshot mount topology and exact selection-only
layout, and brackets a descriptor-based `fstatfs` comparison against the
staging dataset's `.zfs/snapshot/<name>` reference with scoped, read-only ZFS
GUID queries. The reference is opened with `O_PATH` to avoid triggering a
snapshot automount. The original snapshot GUID is also verified before
publication. The publisher records the approved view's filesystem ID, device,
and root inode and atomically writes a root-owned `0640` approval
bound to the active policy generation, original snapshot GUID, staging snapshot
GUID, selection SHA-256 digest, staging view path, and issue/expiry timestamps.
An approval is stale after its expiry, after a policy generation change, or if
its bound filesystem/selection/snapshot identity no longer matches; stale or
malformed approvals fail closed. Snapshot lifecycle, deletion, retention, and
republication remain operator-owned.

The worker pins the approved source root through an open directory descriptor
before any traversal, verifies the descriptor-derived filesystem identity and
root device/inode against the approval, and verifies the descriptor's
namespace-local mount ID from `/proc/self/fdinfo` against the unique read-only
ZFS mount entry at the logical backup mountpoint in `/proc/self/mountinfo`.
It also rejects nested mounts, unrelated ZFS mounts, and any original dataset
or live-mount source in the effective mount topology. The original and staging
snapshot GUIDs and creation times are refreshed through the confined metadata
probe before traversal, at the mandatory bounded `capacity_check_interval_seconds`
(default `900`, non-zero, bounded `1..86400`) interval during upload, and
immediately before promotion. The active Restic timeout and watchdog observation
deadline fit within the earlier approval or retention deadline, including the
existing graceful stop allowance. The upload supervisor starts that shutdown
even if a watchdog observation is still blocked in filesystem I/O. The
controller validates the selection layout against the pinned staged view and
rejects entries outside the approved selection.
Selecting a directory approves that entire recursive directory contents and
metadata; selecting a file approves that file; selection metadata and
directory contents are included in the staged view exactly as published.

The inclusion allowlists are private `selection.json` files owned by `root`
and the dedicated backup group, mode `0640`, and are published as immutable
inputs inside the active configuration generation. Complete backups use
`selection_file` and pilot backups use a distinct `pilot_selection_file`. Each
file contains only a schema version, an optional `scope` (`"pilot"` or
`"complete"`), and a non-empty list of relative entries:

```json
{
  "version": 1,
  "scope": "complete",
  "entries": ["approved_directory", "approved_file.txt"]
}
```

`backup --mode complete` selects the complete generation selection and rejects
a file declaring `"scope": "pilot"`; `backup --mode pilot` selects the pilot
selection and rejects `"scope": "complete"`. A shared complete/pilot selection
path is rejected by both Ansible validation and controller policy validation.
For `host_file` selection sources the operator-managed source file is read at
setup time and copied into the immutable generation; changing it requires a
new setup/apply and approval publication.

The controller rejects an empty or missing allowlist, empty or whitespace
entries, `.`, `./`, `/`, `..`, absolute paths, trailing `/`, `//`, any `.` or
`..` path component, glob metacharacters (`*`, `?`, `[`, `]`), newlines,
carriage returns, NUL bytes, duplicate entries, and overlapping
ancestor/descendant entries such as `photos` together with `photos/2025`.
Selection errors identify only a 1-based entry number, never the private path.

Every selected path is resolved from the pinned logical mountpoint with
`lstat`. Missing components, symlink components, mount-boundary crossings,
special files, and escaping paths fail closed. Selected directories are walked
with `followlinks=False`; each directory and file must remain on the same
device as the pinned staged mount, which rejects nested mounts. Absolute
symlinks inside a selected directory are rejected, as are relative or dangling
symlinks whose resolved target escapes the selected entry or source
mountpoint. Only regular files and directories on the verified filesystem are
uploaded. The approved logical backup path remains the Restic archive path:
Restic continues to store and restore the mountpoint-relative tree at the
existing logical mountpoint, preserving existing recovery points and restore
selectors.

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

- `host_file` (default): operator-managed source file; setup reads it into the
  immutable generation without silently overwriting the operator's source.
- `local_file`: an operator-supplied controller-local file copied atomically
  into the generation with `no_log` and `diff: false`.
- `infisical`: a value-free Infisical declaration supplying the selection JSON;
  check mode uses a deterministic non-sensitive stand-in and never contacts
  Infisical.

## Least-privilege execution model

The role creates distinct dedicated system groups and non-login accounts:

- `offsite-backup` / `offsite-backup`: unprivileged worker (Restic, rclone,
  controller).
- `offsite-backup-probe` / `offsite-backup-probe`: distinct-UID metadata probe
  with supplementary read access only to the immutable configuration group and
  no ZFS delegation.

Privileged names such as `root`, `wheel`, `sudo`, `disk`, `adm`,
`systemd-journal`, `docker`, `podman`, `storage`, `tape`, `cdrom`, and
`floppy` are rejected by validation for both accounts. The probe and worker
accounts and groups must be distinct.

The ownership and permission matrix is intentional:

| Path | Owner:Group | Mode | Purpose |
| --- | --- | --- | --- |
| `/etc/offsite-backup` | `root:root` | `0755` | Immutable configuration root |
| `/etc/offsite-backup/generations/<id>/` | `root:root` | `0755` | Traversable generation directory with separately protected contents |
| `generation.json` within the generation | `root:offsite-backup` | `0640` | Worker manifest, including digests of private inputs |
| `probe.json` and `probe-manifest.json` within the generation | `root:offsite-backup-probe` | `0640` | Metadata-only probe inputs and manifest |
| `/etc/offsite-backup/current` | `root:root` | symlink | Atomically switched active generation pointer |
| `/etc/offsite-backup/approvals/<scope>.json` | root-owned | `0640` | Scope-bound staging approval published under operation lock |
| `/var/lib/offsite-backup-lock` | `root:offsite-backup` | `0750` | Root-owned lock directory; worker cannot create or replace lock files |
| `/var/lib/offsite-backup-lock/operation.lock` | `root:offsite-backup` | `0660` | Single host operation lock file; pre-created by setup, never created by worker |
| `/var/lib/offsite-backup` | `offsite-backup:offsite-backup` | `0700` | Writable state root |
| `/var/lib/offsite-backup/state` | `offsite-backup:offsite-backup` | `0700` | Recovery state, identity receipt, receipts directory |
| `/var/lib/offsite-backup/state/receipts` | `offsite-backup:offsite-backup` | `0700` | Private recovery receipts |
| `/var/lib/offsite-backup/rclone/rclone.conf` | `offsite-backup:offsite-backup` | `0600` | Refreshable OAuth token state (existing location preserved) |
| `/var/cache/offsite-backup` | `offsite-backup:offsite-backup` | `0700` | Restic cache |
| `/var/lib/node_exporter/textfile_collector_offsite_backup` | `offsite-backup:offsite-backup` | `0755` | Dedicated metrics directory |
| `/var/lib/node_exporter/textfile_collector_offsite_backup/offsite_backup.prom` | `offsite-backup:offsite-backup` | `0644` | Atomically published metrics |
| `/usr/local/sbin/offsite-backup` | managed by root | symlink | Operator entry point to the active controller |
| `/usr/local/sbin/offsite-backup.apply-config` | `root:root` | `0700` | Lock-coordinated privileged configuration applier helper |
| `/usr/local/sbin/offsite-backup-probe` | managed by root | symlink | Active probe executable link |
| `bin/offsite_backup_security.py` within the generation | `root:root` | `0644` | Shared strict approval and probe protocol contracts |
| `/run/offsite-backup-probe` | `root:offsite-backup` | `0750` | Pre-created root-owned worker-traversable socket directory |
| `/run/offsite-backup-probe/probe.sock` | `root:offsite-backup` | `0660` | Protected probe listener created by systemd socket activation |
| `/var/lib/offsite-backup-root` | `root:root` | `0755` | Minimal worker root skeleton for `RootDirectory=` |

The controller verifies at runtime that `rclone.conf` is a regular non-symlink
file with no group/world permission bits, and that password and selection files
are regular non-symlink files with no group write or world permissions. A
looser mode fails closed. Approval files must additionally be root-owned,
regular, non-hardlinked, `0640`, in a root-owned non-group/world-writable
approval directory.

### Configuration generation and admission

Setup refuses a pre-Package A installation before changing host state if it finds
the legacy flat `policy.json` or a controller path that does not point through
the managed generation. Before apply, setup also checks the role-owned worker,
probe, socket and timer names under the configured unit prefix. It inspects their
unit files in systemd's lookup directories and checks the manager's loaded launch
properties separately. This catches legacy launches that used different controller
and configuration paths, and dependencies that remain loaded after a unit file or
link is changed. The guard rejects aliases of role-owned units by unit name
across lookup directories, including dangling links, alias chains, and names
still cached by the manager. It checks activation and lifecycle relationships,
including dependency directories and drop-ins. It accepts the role's probe and
timer relationships, normal enablement links, and the systemd
defaults generated for the units' slices, mount paths and shutdown. Setup also
accepts the distribution's service-wide shutdown-timeout default. Check mode
defers the systemd inspection.

An interrupted Package A publication can resume when the on-disk and loaded
services independently identify valid immutable generations under the same
configuration root. The generations can differ while a daemon reload is pending.
Use a clean host for Package A setup over a legacy installation. Preserve the
legacy repository, credentials and recovery evidence for a separately reviewed
recovery or migration.

The configuration applier stages and validates every immutable input
(`policy.json`, repository endpoint, repository password, complete selection,
pilot selection, the generated controller/probe/security binaries, and the
metadata-only probe view) in a private staging directory, writes a per-file
SHA-256 `generation.json` plus a probe-only `probe-manifest.json`, renames the
complete directory into `generations/<id>`, and atomically switches the
root-owned `current` symlink while holding `operation.lock`. The generation ID
is an opaque random 64-hex identifier (reused only when the complete content is
unchanged); it is not derived from credentials or policy content. Publication
always writes a root-owned `.publication-incomplete` marker before applying the
coordinated refreshable rclone OAuth configuration and `current` pointer. The
marker stays in place while setup installs and labels the executable links and
units. Only finalization under `operation.lock` clears it, after verifying the
loaded service properties against the active generation and restarting the
probe socket. A setup interruption leaves operations blocked until a successful
rerun. Operator links under `/usr/local/sbin` target `current/bin/*` and are
verified against the active generation. System services execute the concrete
generation's binaries. The refreshable rclone OAuth
configuration remains at `/var/lib/offsite-backup/rclone/rclone.conf` (a
deliberate compatibility path preserving refreshed tokens across routine setup
reruns unless an explicit reseed is requested) and its updates are covered by
the same publication marker.

Each service/transient unit receives
`Environment=OFFSITE_BACKUP_POLICY_GENERATION=<generation>`. Admission checks
that this loaded-unit environment value matches the active policy generation
and that the `current` pointer resolves to that generation's verified manifest.
Finalization checks `LoadState`, `NeedDaemonReload`, the executable path and the
generation environment on the installed workers and a probe template instance.
The controller verifies the expected effective UID and the operation's named
system service in `/proc/self/cgroup` using the root-owned configuration at
`/etc/offsite-backup/current/policy.json`. This admission check requires only
the worker's own proc entry and works with `ProtectProc=invisible`. Backup
also requires the matching root-owned staging approval.
Each operation resolves repository/password/selection paths to the concrete
immutable `generations/<id>/` directory after loading, so a later `current`
switch cannot redirect an in-progress operation. Check, init, restore, and
restore verification require only policy/repository/password inputs and remain
selection-independent; backup and approval publication require the selection
inputs. Existing restore and restore-verify continue to address Restic snapshots
by ID and mountpoint-relative selector.

### Worker minimal filesystem view and SELinux confinement

Backup, pilot-backup, and `check` units and manual `init`, resumed-backup, and
`restore-verify` transient units run in distinct, enforcing SELinux domains
(`offsite_backup_worker_t` and `offsite_backup_probe_t`) and use a shared
minimal-view policy:

- `User=offsite-backup`, `Group=offsite-backup`, `UMask=0077`,
  `NoNewPrivileges=yes`, empty capability bounding/ambient sets;
- `PrivateTmp=yes`, `PrivateMounts=yes`, **`MountFlags=private`** in the actual
  `ExecStart` namespace, `PrivateDevices=yes`, and
  `DevicePolicy=closed` with **no `DeviceAllow=/dev/zfs`** on any worker unit;
- `RootDirectory=/var/lib/offsite-backup-root`, `MountAPIVFS=yes`,
  `ProtectProc=invisible`, `ProcSubset=pid`, and `ProtectSystem=strict`,
  `ProtectHome=yes`, kernel/control-group protections, `RestrictSUIDSGID=yes`,
  `LockPersonality=yes`, `RestrictNamespaces=yes`, `RestrictRealtime=yes`;
- explicit nonrecursive (`:norbind`) read-only binds of `/usr`,
  `/etc/offsite-backup`, the probe socket directory, minimal resolver/CA/locale
  runtime files, and **only the selected staged view** bound read-only at the
  existing logical backup mountpoint (`BindReadOnlyPaths=<scope-staging-view>:<logical-source-mountpoint>:norbind`);
- explicit nonrecursive writable binds only for the single pre-created lock
  file, state, cache, metrics, and runtime directories; restore and restore
  verification bind the isolated private target **parent** directory
  nonrecursively read-write (so the target path exists under its private parent
  inside the minimal root), and restore verification additionally binds its
  owner-only manifest file read-only with `:norbind`;
- prior backup credential locations remain explicitly inaccessible.

Installed worker units and all manual transient units (`init`, resumed backup,
`restore`, and `restore-verify`) use this same mount and process-visibility
policy from shared role defaults/expressions. `restore` is a confined role
action as well as a controller operation, so recovery uses the same minimal
root and SELinux domain as backup/check instead of an unsandboxed
`become_user` command.

The repository CIL policy (`offsite_backup.cil`) uses Rocky targeted-policy
`security_t` for `/sys/fs/selinux`, with minimal directory
`search`/`getattr` access and read-only file `read`/`getattr`/`open` access so
the worker and probe can read `/sys/fs/selinux/enforce` and fail closed unless
SELinux is enforcing. Both `offsite_backup_worker_t` and
`offsite_backup_probe_t` are associated with the `system_r` role to match the
`SELinuxContext=system_u:system_r:<domain>:s0` unit and transient-action
contexts. Offline CIL compilation against a minimal access-vector model and
structural type-inventory checks do not substitute for real `semodule -i`
linking against the target Rocky policy and enforcing-mode acceptance on a
disposable Rocky target.

Thus the original snapshot mount, live writable dataset, aliases, unrelated
mounts, and `/dev/zfs` are absent from the worker's private filesystem view.
The worker cannot access or upload excluded paths even if a path is passed
incorrectly because the mount namespace does not contain them and the approved
selection layout is validated against the pinned staged view. Host unmount
success, container/unit stop, or namespace teardown does **not** prove that the
operator may release the snapshot retention hold; operator retention lifecycle
must separately verify worker termination and repository outcome.

Manual execution uses the **same sandbox** rather than an unsandboxed
`become_user` command:

- `backup` (`complete`) runs
  `systemctl start --wait offsite-backup-backup.service`;
- `backup` (`pilot`) runs
  `systemctl start --wait offsite-backup-pilot-backup.service`;
- `check` runs `systemctl start --wait offsite-backup-check.service`;
- `init`, `restore`, `restore-verify`, and explicitly resumed manual backups
  run through `systemd-run --wait --collect --pipe --quiet` with the same user,
  capability, minimal-root, private mount propagation, minimal `/proc`, device,
  SELinux domain, `:norbind` binds, environment-generation, timeout, and
  `InaccessiblePaths` properties. The resumed backup transient unit additionally
  binds the staging view for the selected `pilot` or `complete` scope at the
  logical backup mountpoint and never inherits resumption flags in scheduled
  units. `restore` and `restore-verify` bind the isolated private target parent
  read-write and `restore-verify` binds its owner-only manifest read-only.

### Confined metadata probe

All direct `zpool` and `zfs` invocations have been removed from the worker.
Metadata is obtained only through the local socket-activated probe, which runs
under the distinct `offsite-backup-probe` UID with no capabilities, no ZFS
delegation, an enforcing `offsite_backup_probe_t` SELinux domain,
`DevicePolicy=closed` allowing only `/dev/zfs`, and fixed binaries/arguments:

- `zpool list -H -p -o name,guid,health,cap,free <configured-pool>`
- `zfs get -H -p -o property,value type,guid,creation <approved-dataset>@<approved-snapshot>`

The probe applies an inherited seccomp ioctl allowlist derived from the
OpenZFS 2.4.5 ioctl registration for the fixed getters (pool configs, pool
stats, objset stats, pool get-props, and received properties); mutating,
send/receive, clone, destroy, scrub, pool-sync, property-setting, and delegation
ioctls are denied. The filter is installed before any getter or peer/request
processing, explicitly rejects unsupported architectures and x32 syscall
numbers (killing the process), and survives `execve` into the getter; the unit
also sets `SystemCallArchitectures=native`. The probe has no ambient file
descriptors and uses a clean environment. Worker requests are strict,
size-capped JSON frames carrying a fresh 64-hex nonce, operation, scope, policy
generation, and approved target; probe replies are strict single frames bound
to every request field. End-of-frame (EOF after the single trailing newline) is
confirmed under the same deadline, so duplicate, unknown, oversized, malformed,
replayed, late, generation-mismatched, or truncated frames are rejected. One
monotonic observation deadline covers listener validation, connect, request,
query, and reply; source verification also carries one observation deadline
across approval, probe, retention, and final promotion validity checks.

The probe runs under its own numeric non-root UID/GID (verified distinct from
the worker ID at setup and admission), loads only the separate metadata-only
`probe.json`/`probe-manifest.json` view, and never opens password, repository,
selection, or `policy.json` files. Those worker files are mode `0640` with the
worker group, while the probe account has no worker or other supplementary
group membership; SELinux additionally labels probe metadata
`offsite_backup_probe_config_t` and denies probe reads of
`offsite_backup_config_t` (`neverallow`). The probe authenticates the connecting
worker UID and socket-bound SELinux context via `SO_PEERCRED` and `SO_PEERSEC`;
the worker verifies the protected socket path/ownership/mode and the **actual
listener** peer identity via `SO_PEERCRED` and `SO_PEERSEC` before trusting any
reply. Systemd socket activation reports the manager UID `0` on
`SO_PEERCRED`, while the socket's `SO_PEERSEC` context is the socket-bound
`offsite_backup_probe_t` domain created under the probe template's
`SELinuxContext` via `setsockcreatecon`; the listener domain must never be the
worker domain. Unit startup fails
closed when SELinux is not enforcing, the expected domain is not active,
required binaries are not root-owned/non-writable, or the probe is not
socket-activated. The socket unit uses bounded `Accept=yes` activation with
backlog/connection limits sized for the multi-request verification sequence,
`MaxConnectionsPerSource`, trigger limits sized above the request burst,
failed-instance collection (`CollectMode=inactive-or-failed`), task/memory
limits, and timeout.

### Approved-source boundary and truthful TOCTOU assessment

The worker does not rely on post-upload verification to prevent data
disclosure. It first validates the root-owned approval, probes and matches the
original and staging snapshot identities and pool capacity/health, verifies the
pinned root descriptor's OpenZFS-derived filesystem identity and namespace-local
mount ID, rejects original/live/unrelated mounts from the effective topology,
and validates the staged selection-only layout before writing paths or
contacting the repository. During upload, a mandatory bounded metadata refresh
freshly checks pool health/capacity, both snapshot GUIDs/creation times, pinned
filesystem identity/mount ID, approval expiry, and retention. Retention expiry,
probe loss, or identity change stops the active upload gracefully and blocks
promotion. The controller verifies the candidate snapshot tags/exact paths and
performs an immediate final fresh source/probe/retention check before the
promotion tag operation; that check, approval expiry, and snapshot retention
share one validity deadline that also bounds the promotion tag operation. A
post-backup full selection identity comparison continues to detect
selected-path changes during the run.

**Fixed selection-only staged snapshot source view:** production configuration
uses operator-published, operator-managed, read-only staging views instead of
giving the worker the original snapshot or live dataset. The approval binds the
original snapshot GUID, staging snapshot GUID, selection digest, policy
generation, staging mount path, and descriptor-derived filesystem identity.
Snapshot/staging preparation, publication, rotation, and destruction remain
operator-managed and separately authorised. Same-snapshot resumption still
relaxes **only** the start-age limit; approval expiry, retention, read-only
mount, snapshot identity, selection digest, repository, and policy-generation
checks remain strict.

### Snapshot view limits, bounded observation, and lifecycle exclusion

Three configurable limits govern staged-snapshot backups:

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
  start-age check. The three approval values are deliberately never written to
  `policy.json` and never appear in the installed service template or
  scheduled units, so scheduled backups can never inherit a freshness override.
  Private receipts record `resumed_snapshot_continuation`,
  `resumed_snapshot_guid`, and the staging approval/generation identities.
- `offsite_backup_source_capacity_check_interval_seconds` (default `900`,
  bounded `1..86400`; zero is rejected) is the mandatory bounded metadata
  refresh interval while Restic is active. Each sample refreshes the confined
  probe pool/health/capacity/free-space and both snapshot identities, verifies
  pinned filesystem/mount identity and approval/retention validity, and
  gracefully stops the active Restic child (then bounded process-group kill if
  needed) on breach. A failure stops the operation and preserves prior recovery
  points. There is no daemon, no automatic snapshot deletion, and no cached
  success substitution when the probe is unavailable.
- `offsite_backup_backup_timeout_seconds` (default `21600`, configurable up to
  `1209600` / 14 days) bounds the operation duration itself. There is no
  arbitrary 24-hour completion deadline; long-running initial seeding can
  complete while the approved staged snapshot remains pinned and immutable.
- `offsite_backup_source_snapshot_max_retention_age_seconds` (default `604800`,
  bounded `300..7776000`, must be at least the start-age limit) is the
  permissible original snapshot retention age. Exceeding it at backup start,
  during a periodic sample, or at any final pre-promotion check fails closed
  with `snapshot_stale`, `snapshot_retention_exceeded`, or `approval_stale`,
  sets the `offsite_backup_source_snapshot_retention_exceeded` gauge to `1`
  when recorded, and prevents promotion. Post-backup verification records
  updated age/retention but a retention breach blocks promotion.

Pool safety guards `offsite_backup_source_max_pool_capacity_percent` (default
`80`, bounded `1..95`) and `offsite_backup_source_min_pool_free_bytes` (default
`0`, meaning no explicit byte floor beyond the capacity percentage) are
enforced at pre-backup, every mandatory periodic sample, and final
pre-promotion verification; a breach fails closed without candidate promotion.

**Lifecycle exclusion contract:** operator snapshot/staging lifecycle workflows
MUST coordinate on `/var/lib/offsite-backup-lock/operation.lock`, verify that no
off-site backup unit is active, and wait for the worker's private namespace and
processes to terminate before unmounting, replacing, republishing, or destroying
a staging view or original snapshot. Host `umount` success alone is not proof
that the worker stopped reading; retention release must verify worker/repository
outcome separately. This role performs zero automatic ZFS lifecycle mutations
(no creation, destruction, rotation, mounting, unmounting, import, or export).

## Optional storage isolation

The off-site backup service is static and has no `[Install]` section; only its
timer is enabled under `timers.target`. It declares
`Wants=network-online.target` and `After=network-online.target` only.

The service deliberately does **not** declare `Requires=` or `Wants=` on
`skynet-storage-optional-boot.service` or on any ZFS import or mount unit.
Starting or failing an optional storage boot unit must not pull in the off-site
backup service, and enabling the backup timer must not alter optional storage
boot ordering.

If the approved staging view is not mounted at the exact logical backup
mountpoint inside the worker's private namespace, or if its descriptor-derived
filesystem identity/namespace-local mount ID does not match the root-owned
approval, the controller fails closed. It does not create an empty mountpoint
fallback, does not import a pool, does not mount or unmount a dataset, and does
not create, republish, or remove snapshots or staging views. Mount failure,
non-read-only snapshot mounts, disallowed or changed snapshot GUIDs, pool
health other than `ONLINE`, capacity/free-space threshold violations, unexpected
nested or original/live mounts, approval expiry/generation mismatch, probe loss,
or changed filesystem/mount/snapshot identity before, during, or after backup
all abort the operation without promoting a candidate snapshot.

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
(`0.18.0+`), installs the distinct metadata-probe account and SELinux text
policy, and verifies `restic restore --help` advertises `--exclude-xattr`.
It creates directories, the pre-created root-owned probe socket directory and
tmpfiles entry, the minimal worker root skeleton, and immutable configuration
generations, installs the controller, probe, shared security contract and
lock-coordinated apply helper, pre-initialises the metrics file only when
absent, renders static units (`backup`, `pilot-backup`, `check`), probe
socket/service units, and timer units only for `backup` and `check`, and
applies the explicit scheduling choice. Setup never initialises a repository
or prepares/rotates snapshots.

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
   `offsite_backup_backup_mode: pilot` or `complete`. `pilot` uses the
   generation's pilot selection and the pilot published view; `complete` uses
   the complete selection and complete published view. The controller requires
   the matching root-owned approval, pins the staged view root descriptor,
   validates its filesystem identity and namespace-local mount ID against the
   approval and effective mount topology, probes fresh pool and original/
   staging snapshot identities, validates the selection-only staged layout and
   digest, and only then contacts the expected repository ID. It writes
   `candidate` snapshot tags including mode/run/selection digest and
   `zfs-snap-guid:<original_snapshot_guid>`. During upload it performs the
   mandatory bounded metadata refresh and gracefully stops Restic on pool
   capacity/free/health, probe loss, approval expiry, snapshot identity change,
   or retention breach. After upload it verifies full source identity again,
   checks the candidate exists with all required tags and exact selection
   `paths`, performs a final fresh pre-promotion source/probe/retention check
   immediately before promotion, promotes to `state:pilot` or `state:complete`,
   re-queries the promoted ID and verifies its tags and exact `paths`, and
   writes a private receipt containing `selection_scope`, `view_mode`,
   original and staging snapshot GUIDs/creation, policy generation, approval
   scope, filesystem identity, `resumed_snapshot_continuation`, and
   `resumed_snapshot_guid`. `pilot` never advances the complete recovery point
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

All installed worker units (`backup`, `pilot-backup`, `check`) and all
transient `systemd-run` worker units (`init`, resumed `backup`,
`restore-verify`, `restore`) use `KillMode=mixed` and an explicit bounded
`TimeoutStopSec=<offsite_backup_stop_timeout_seconds>s`
(`offsite_backup_stop_timeout_seconds`, default 60, strictly bounded to
45-300 seconds and strictly greater than the controller's 30-second graceful
Restic stop plus 5-second descendant sweep window). Their `TimeoutStartSec`
explicitly leaves headroom above the configured operation timeout plus the stop
timeout and a 300-second outer margin so the controller always initiates its
own bounded graceful shutdown before systemd terminates the unit.

Commands start in a new session so Restic and its rclone child share an
isolated process group. On a command timeout or `SIGTERM`, the controller sends
`SIGTERM` to the active Restic child process only (leaving rclone alive so
Restic can flush and release its repository lock cleanly), waits up to 30
seconds for Restic (`GRACEFUL_STOP_TIMEOUT_SECONDS`), then sends `SIGKILL` to
the child process group and sweeps remaining descendants within five seconds
(`DESCENDANT_STOP_TIMEOUT_SECONDS`), closing inherited pipe descriptors so
descendant transports cannot hang the controller. If Restic exits cleanly but
a descendant remains, the controller applies the same bounded descendant
sweep. The same graceful stop is triggered when the bounded mid-backup
pool-capacity/retention watchdog aborts an active backup.

`SIGTERM` handling is re-entrancy-safe. The first signal during active work
raises `TerminationRequested` and aborts the active command or loop. Repeated
signals arriving during graceful child stop, ephemeral file unlink,
active-operation lease removal, or final recovery-state/metrics persistence are
recorded without raising a second interrupting exception, so cleanup cannot be
aborted and `in_progress` cannot remain set. The timeout, watchdog, and
`SIGTERM` paths traverse the same failure/finally persistence logic: they
record `operation_failed=1` and `last_run_success=0`, clear `in_progress=0`,
remove private ephemeral `paths-*` or `include-*` files, remove the active
operation lease, release the host lock, and preserve all previously verified
recovery points while leaving the candidate unpromoted.

Every locked operation (`init`, `backup`, `check`, `restore`,
`restore_verify`) also has an explicit whole-operation monotonic deadline
derived from the configured operation timeout. Child processes supervised by
that operation receive a `not_after` deadline with
`GRACEFUL_STOP_TIMEOUT_SECONDS + DESCENDANT_STOP_TIMEOUT_SECONDS` reserved for
bounded shutdown before the whole-operation deadline can expire. The Package A
source validity/retention deadline (`min(approval_expires_at,
retention_expires)`) remains enforced alongside the operation deadline, with the
same reserved shutdown window before source validity ends.

### Package B cgroup cleanup, state reconciliation, and promotion recovery

Before admitting any locked operation, the controller verifies under the
host-local operation lock that no lingering same-UID process belongs to the
current worker unit cgroup, to a previously recorded `active_operation.json`
cgroup path, to any managed `<unit_prefix>-*.service` worker unit cgroup, or to
the prior recorded `(pid, proc_starttime)` pair. This verification intentionally
uses `/proc` entries visible to the worker and its own `/proc/self/cgroup`,
`/proc/self/stat`, `/proc/<pid>/cgroup`, and `/proc/<pid>/stat` files under the
existing `ProtectProc=invisible`, `ProcSubset=pid`, and
`ProtectControlGroups=yes` constraints. It never requires `/sys/fs/cgroup` or
`/proc/sys` (the boot ID is recorded only when readable and is never fatal when
`ProcSubset=pid` hides `/proc/sys`). Any lingering process fails admission
closed with `lingering_cgroup_processes` before state mutation or repository
contact, including after controller death where Restic/rclone descendants
survived in a worker cgroup.

At the start of every locked operation the controller durably writes a private
`0600` `state/active_operation.json` lease containing schema version, operation,
run ID, controller PID and start time, normalized cgroup path, unit name,
start timestamp, and optional readable boot ID; it removes the lease with a
directory `fsync` on normal, failure, or graceful exit. After cgroup cleanup
verification passes and only under the operation lock, stale `in_progress`
entries and stale active-operation leases are reconciled: affected tracked
operations are cleared to `in_progress=0`, marked `operation_failed=1` and
`last_run_success=0`, while every prior verified backup/integrity/restore
timestamp, verified snapshot record, and existing receipt is preserved. The
same reconciliation removes orphaned controller-owned private temporary files
strictly non-recursively and without following symlinks: `paths-*` and
`include-*` in the runtime and state directories, hidden atomic temporary files
for persistent state files, hidden receipt atomic temporary files, and hidden
metric-file atomic temporary files. It never removes symlinks, directories,
canonical state files, receipts, or metric files. Reconciled state and metrics
are persisted atomically before the successor operation proceeds.

After candidate verification and the final pre-promotion source/probe/approval
check succeed, the controller durably writes a private `0600`
`state/pending_promotion.json` record (with `fsync` and directory `fsync`)
strictly before invoking `restic tag`. It contains the verified candidate,
repository identity, mode/run/selection/source identity metadata, resolved
paths, snapshot identifiers/creation data, resumption bindings, and promotion
deadline. Only after promotion is confirmed by querying the promoted snapshot,
the `0600` receipt is written atomically, and the recovery state is persisted
does the controller unlink `pending_promotion.json` with a directory `fsync`.
If `restic tag` or its acknowledgement fails, times out, or is interrupted by
`SIGTERM`/crash/reboot, `pending_promotion.json` remains durably on disk.

Before admitting a successor backup/check/restore/restore-verify operation, an
existing `pending_promotion.json` must pass strict structure validation and
repository-ID matching. A malformed/mismatched record or an unreachable or
ambiguous remote repository fails closed with `promotion_recovery_failed`
without deleting `pending_promotion.json` or altering prior verified recovery
points. Otherwise the controller queries only `run:<run_id>` snapshots:

- If exactly one promoted snapshot matches the expected mode/state/run/selection/
  GUID tags, exact resolved paths, and (when present) `original == candidate_id`,
  the controller deterministically finalizes local recovery by writing the
  `0600` receipt, applying backup success for that mode, persisting state and
  metrics, and removing `pending_promotion.json`. Other mode and verification
  records are preserved.
- If no promoted snapshot exists and only the unpromoted candidate (or no
  snapshot) exists, the controller **never auto-promotes**. It clears the
  pending record, records backup failure and `last_run_success=0`, sets
  `partial_backup_detected=1` for complete runs or when an unpromoted candidate
  exists, preserves all verified recovery points and receipts, and persists the
  reconciled state and metrics.
- Ambiguous remote state fails closed without mutating local state or removing
  the pending record.

Explicit `init` also refuses fail-closed when `pending_promotion.json` exists.
An explicit operator-only lock recovery remains required after any abnormal
transport failure: the controller never runs `restic unlock` automatically in
any operation, reconciliation, signal-handler, or promotion-recovery path.
Before running any manual `restic unlock`, verify on every host sharing the
repository that no backup, check, tag, or restore operation is running
(`systemctl status` for the offsite backup units and confirm
`/var/lib/offsite-backup-lock/operation.lock` is not held and no lingering
worker cgroup process remains), then run `restic unlock` manually with the
recovery credentials. The controller never runs `restic unlock`, `forget`, or
`prune` automatically.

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
not overlap managed paths, and does not mutate recovery state or metrics. On a
managed host invoke it through `offsite-backup.yml` so it runs in the confined
hardened transient unit (never an unsandboxed `become_user` command):

```bash
ansible-playbook -i <inventory> ansible/offsite-backup.yml \
  -e offsite_backup_manage=true \
  -e offsite_backup_action=restore \
  -e offsite_backup_restore_snapshot_id=<64-hex-promoted-snapshot-id> \
  -e offsite_backup_restore_target_dir=<existing-empty-0700-owned-directory>
```

Create the worker-owned private target parent beneath a root-owned directory
with no group or world write permission. Before starting the transient unit,
the role validates the host paths, checks the parent for aliases and overlaps
with the staged views and managed paths, and confirms the target is private and
empty. The unit then binds the isolated parent nonrecursively (`:norbind`) and
checks the target again. The existing Restic subfolder selector is preserved.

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
`systemd-run` unit with `:norbind` parent-directory and read-only manifest
binds plus `InaccessiblePaths` hiding the source mountpoint) rather than an
unsandboxed `sudo -u offsite-backup` command:

```bash
ansible-playbook -i <inventory> ansible/offsite-backup.yml \
  -e offsite_backup_manage=true \
  -e offsite_backup_action=restore-verify \
  -e offsite_backup_restore_snapshot_id=<64-hex-promoted-snapshot-id> \
  -e offsite_backup_restore_target_dir=<fresh-empty-0700-owned-directory> \
  -e offsite_backup_restore_expected_manifest=<owner-only-reference-manifest-file> \
  -e offsite_backup_restore_representative=true
```

`--expected-manifest` is required. Place the single-link regular file outside
managed and staged paths, under a root-owned parent with no group or world write
permission. The host preflight rejects symlinks in the file path and checks the
file's inode, ownership, and permissions before systemd binds it. A worker-owned
`0600` file in that parent lets the worker read the manifest. Inline JSON is
rejected so private filenames never appear in `/proc/<pid>/cmdline` or process
listings.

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

### 1. Completed offline Package A validation (not live acceptance)

Repository-only Package A validation covers synthetic unit and integration tests
for approval binding, selection-only staged-view layout rejection, descriptor
filesystem/mount-ID pinning, confined metadata-probe protocol/auth framing and
ioctl seccomp allowlist, CIL compilation against a minimal Linux access-vector
policy, atomic configuration generation publication and generation admission,
minimal-root systemd templates, fail-closed missing
confinement/generation/probe paths, real local Restic 0.18.0 against a
simulated local backend, and local Ansible check-mode validation. These prove
repository logic only; they do not prove live OpenZFS descriptor filesystem IDs,
real SELinux policy compilation/enforcement, systemd namespace behavior,
Google Drive OAuth/quota behavior, or production recovery.

Package B (bounded shutdown, cgroup/state reconciliation, and promotion
recovery) is implemented and covered by repository-only offline tests, but it
has **not** received live or disposable Rocky target acceptance
until separately authorised rehearsal runs execute those controls. Package C
(conservative durable upload byte accounting, upload rate limiting, cooldown,
and provider error classification) and the `skynet` wrapper remain deliberately
deferred. P2 commissioning and schedules remain disabled.

### 2. Outstanding separately authorised disposable rehearsal plan

The following rehearsal is **not authorised by repository implementation** and
must run only against a disposable non-production VM/pool/storage target after
explicit operator authorisation. Record concrete command output, exit codes,
unit properties, and fail-closed evidence for each criterion.

Run the following gates in order before the first end-to-end backup. Use two
synthetic selection scopes, an excluded canary and a dedicated disposable pool.
Record the Rocky, OpenZFS, systemd and SELinux policy package versions. Keep both
timers disabled throughout.

1. Run role setup with synthetic credentials and schedule activation disabled.
   Capture the target CIL install result and confirm SELinux is enforcing. Run
   `systemd-analyze verify` on the installed worker, probe socket and probe
   service template. Check `LoadState`, `NeedDaemonReload`, `Environment` and
   `ExecStart` with `systemctl show` for the workers, a concrete probe instance
   and the socket. Confirm the worker and probe transition to their respective
   SELinux domains on first launch. Check effective access from those domains
   using synthetic canaries inside the actual units. The worker must be denied
   `/dev/zfs` and the original source. The probe must be denied the worker
   manifest, repository password, OAuth configuration and selection contents.
2. Prepare separately approved original and staging snapshots. Trace
   `openat` and `fstatfs` during `publish-approval` and compare the `.zfs`
   mounts before and after publication. Require matching descriptor filesystem
   IDs for the staged view and the named staging snapshot, a stable staging
   GUID around the comparison, and zero new snapshot mounts. Repeat with a
   wrong original GUID, a replacement staging snapshot with the same name, and
   a staged bind from a different snapshot. Each must refuse publication.
3. With backend traffic disabled, launch the installed pilot and the official
   transient paths using a lab Restic shim in the disposable runtime. Let it
   pass through local version/help queries and record the first repository
   operation before returning a fixed failure. For the approved pilot require
   that the shim reaches the repository gate only after source and probe
   validation. Repeat with a direct invocation carrying the generation
   environment, a wrong systemd unit, the invalid source cases below, and a
   restore target reached through an alias or writable parent. Require no
   repository operation in any denied case. Record the worker cgroup, effective
   proc mount options, the probe peer credentials and SELinux identities in
   both directions, and an ioctl trace from both metadata getters. Use the
   failure cases below to verify framing, seccomp inheritance and deadlines.
4. On a synthetic credential and configuration change, interrupt setup after
   it switches `current` and before it finalizes the systemd reload. Attempt a
   worker launch and a socket activation while the marker remains. Require both
   to refuse admission, then rerun setup and verify that the marker disappears
   only after the exact generation is loaded and that the refreshed synthetic
   OAuth token survives without reseeding. Repeat with setup and a worker
   contending for `operation.lock` and with an expiring approval during an
   instrumented repository command. Require no promotion on interrupted or
   expired runs. Proceed to the real disposable Restic round-trip only after
   these gates and the corresponding negative cases below pass.

- **Selection-only staging and source privacy**: on disposable Rocky/OpenZFS,
  prepare separate read-only pilot/complete staged snapshots and publish
  root-owned approvals under `operation.lock`; exercise replacement before
  startup, during namespace setup, and during upload including lazy unmount,
  overmount, ancestor rename, same-device binds, whole-root binds, live aliases,
  and `.zfs`; prove excluded files cannot be opened by the worker, worker sees
  only the approved view, excluded canaries never appear in backend writes or
  complete pack/tree objects, and host unmount success is not treated as
  retention release. Verify descriptor-derived OpenZFS filesystem ID and
  namespace-local mount ID binding on the target build.
- **Approval, scope, and source identity negatives**: wrong original/staging
  GUID, same-name replacement, wrong scope/digest/policy generation, stale
  approval, unapproved whole-root/subtree binds, descriptor mismatch, and
  direct CLI entry without handoff/approval must produce zero source payload
  reads and zero backend writes. Verify valid pilot/complete and bound resume
  archive paths are preserved and an existing recovery point restores.
- **Confined metadata probe and SELinux enforcement**: compile the real CIL
  policy with the target distribution policy tools (`secilc`/`semodule`),
  resolving any target-policy symbol or class differences, and install enforcing
  worker/probe domains; prove worker has no `/dev/zfs` or original-source
  access, probe has only the reviewed fixed binaries/arguments and `/dev/zfs`
  device access while denied out-of-scope ioctls/devices, and missing
  confinement or a denied/unsupported ioctl path fails closed. Confirm
  `SO_PEERCRED` reports the systemd manager UID `0` on the activated probe
  socket while `SO_PEERSEC` reports systemd's socket-bound
  `offsite_backup_probe_t` context created via `setsockcreatecon`, and
  `SO_PEERCRED`/`SO_PEERSEC` return the worker domain to the probe on the
  target systemd build, confirm DAC
  and SELinux deny probe access to password/selection/config files, and confirm
  the seccomp ABI/x32 rejection and exec-surviving getter filter. Trace both
  getters on the exact supported OpenZFS build and reconcile the ioctl allowlist
  from that trace before any relaxation. This target SELinux compilation and
  enforcement proof is currently blocked and must be performed only in a
  separately authorised disposable rehearsal.
- **Atomic generation and fresh probe replies**: inject interruption during
  generation publication and unit reload and prove coherent admission or
  refusal; verify the `.publication-incomplete` marker blocks both controller
  and probe admission across crash/concurrent-start and is cleared only by a
  complete rerun; prove resolved generation paths remain pinned after a
  `current` switch and selection-independent check/restore admission; test
  unauthorized peer UID/domain (including listener-vs-probe identity), malformed/
  oversized/duplicate/unknown/extra frames, end-of-frame stall, replay/late
  replies, generation mismatch, probe loss, snapshot identity change, retention
  expiry after the last watchdog sample, and a single observation/approval/
  retention deadline spanning the final promotion window; confirm each stops the
  run and blocks promotion.
- **Optional storage isolation and unit execution**: verify optional storage boot
  isolation/child-first mount ordering; render/start installed and transient
  units only in the reviewed minimal root; confirm `:norbind` bind semantics,
  `ProtectProc=invisible`/`ProcSubset=pid`, all bind mounts, socket activation
  limits/per-source bounds/failed-instance collection, isolated restore parent
  and readable manifest binds, and consistent installed/transient policy on the
  target systemd build; confirm no automatic snapshot
  creation/mount/import/export/destruction; verify `KillMode=mixed`,
  `TimeoutStopSec`, `TimeoutStartSec` headroom, bounded whole-operation
  deadlines, repeated-`SIGTERM` cleanup, `/proc`-based cgroup cleanup
  verification under `ProtectProc=invisible`/`ProcSubset=pid`/`ProtectControlGroups=yes`,
  stale-state/temp reconciliation, `pending_promotion.json` crash recovery, and
  operator-only lock recovery for Package B. Package C upload-budget acceptance
  remains deferred with that package.
- **Real Restic >= 0.18.0 through real `rclone serve restic --stdio`**:
  against disposable non-production storage, verify `rclone lsf --max-depth 1`
  empty-target gating, explicit `init --confirm-empty-target`, pilot and
  complete backups against distinct selection/view paths, candidate tag/path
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
  and confined metadata-probe behaviour, Node Exporter wildcard collection, and
  existing backup isolation without mutating live pools, services, or secrets.
- **C1 (controlled read-only optional storage commissioning)**: commission
  optional storage (`skynet`) in controlled read-only mode when offline, or
  verify an already-operational read-write pool read-only without exporting or
  remounting it (see
  [Rocky optional daily-use storage boot](rocky-storage-daily-use.md)). Keep
  all off-site backup schedules disabled.
- **C2 (off-site backup setup, gated init, and pilot verification)**: configure
  operator-owned Google OAuth (`drive.file`), value-free Infisical declarations,
  private complete/pilot selection sources, and separately prepared/published
  pilot and complete staging views (production location/capacity/preparation/
  retention remain operator decisions); publish scope approvals under
  `operation.lock`; run `offsite-backup.yml` setup with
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

Offline limitations: repository tests prove controller logic, approval/
generation binding, probe protocol/ioctl-filter logic, encryption integration
against real Restic, staged selection-only layout rejection, representative
`--include-file` pattern escaping, watchdog termination, metrics shape, and
Ansible rendering/check-mode behavior on synthetic fixtures and a disposal/
local simulated backend. They do not prove live OpenZFS descriptor-derived
filesystem IDs, compiled SELinux policy enforcement on the target Rocky host,
real systemd minimal-root/mount-namespace behavior, live Google Drive OAuth
refresh or quota semantics, Infisical availability, Proxmox/NetBox inventory,
real optional ZFS boot timing, or production recovery. Package B shutdown/
cgroup reconciliation/promotion recovery is covered only by repository-only
tests here and still requires separately authorised disposable target
acceptance; Package C durable upload accounting and the `skynet` wrapper remain
deferred. Treat those as live or disposable commissioning evidence requiring
explicit authorisation and recorded operator acceptance.
