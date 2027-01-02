# Rocky optional daily-use storage boot

This document defines the isolated boot policy for optional daily-use ZFS
storage on Rocky. It is separate from the core
`skynet-storage-boot.service` sequencer and from the Phase 1 rehearsal pool.

## Confirmed pool and dataset architecture

The optional daily-use storage pool is named `skynet`. Its approved daily-use
dataset is `skynet/skynetz1`, mounted at an explicitly declared path below `/mnt`
such as `/mnt/skynet/skynetz1`. Only datasets declared in the reviewed optional
boot configuration are mounted. The helper never imports or mounts a pool or
dataset merely because it exists on disk.

The core sequencer continues to reject `skynet` and `phase1rocky`. The optional
sequencer accepts `skynet` only in an explicit configuration with
`"scope": "optional"`; `phase1rocky` remains unconditionally forbidden in every
scope. Core and optional declarations must be disjoint in pool names, GUIDs,
devices, datasets, mountpoints and startup-ordering units.

Both scopes use the same reviewed helper and configuration contract:

- Pools are identified by exact decimal GUID and explicit stable
  `/dev/disk/by-id/...` devices.
- Discovery and import pass repeated explicit `-d <device>` arguments for the
  declared devices only. The helper never scans `/dev/disk/by-id` broadly, never
  uses `-a` or `-f`, never exports pools and never calls `zfs set`.
- Discovery records the pool state and every reported vdev and leaf state.
  Import proceeds only when the pool and every reported vdev and leaf are
  `ONLINE`, the discovered devices resolve to the approved block-device
  identities, and no unexpected pool or GUID appears on those devices.
- Duplicate block-device identities across all declared pools are rejected
  before any `zpool` command runs.
- Pools import with `cachefile=none`.

## Timer-isolated optional boot sequencer

An optional pool must never delay or fail core Rocky boot. The optional
sequencer therefore does not use `WantedBy=multi-user.target` and has no
`[Install]` section:

- `skynet-storage-optional-boot.service` is a `oneshot` service with
  `DefaultDependencies=no`, ordered after the core storage-boot unit and the
  local filesystem, module-load and udev units.
- `skynet-storage-optional-boot.timer` is enabled under `timers.target` and
  triggers the service after boot (`OnBootSec`, default `15s`).
- `Before=` is rendered only for explicitly declared optional consumer units.
  The template never orders against `multi-user.target`, `timers.target` or the
  core storage-boot unit.

Because `timers.target` waits for the timer to arm rather than for the
asynchronous oneshot service to succeed, a missing, failed, degraded or
read-only optional pool cannot block the core storage-boot unit, core targets
or any core Rocky service.

Destination collision validation across the managed helper, core and optional
configuration paths, and systemd unit/timer destinations is conservatively
case-insensitive, so distinct paths differing only by letter case are rejected.

### Asynchronous optional consumer activation

Optional consumers MUST NOT be enabled under `multi-user.target`
(`WantedBy=multi-user.target`) while depending on
`skynet-storage-optional-boot.service`: systemd would pull the optional boot
service synchronously into core boot, defeating the timer-isolated failure
domain.

Use one of these two supported asynchronous activation patterns instead.
Both retain the `/usr/local/bin/skynet-require-zfs` pre-start mount guard for
the exact dataset and mountpoint. The guard verifies the exact ZFS source and
effective mount before the consumer starts and prevents a service from starting
against an empty mountpoint when the optional pool is absent.

**Long-running optional consumer:** declare `Requires=` and `After=` on the
optional boot service, and install it under
`WantedBy=skynet-storage-optional-boot.service` — never
`WantedBy=multi-user.target`. It is activated asynchronously only when the boot
timer triggers `skynet-storage-optional-boot.service` and fails closed if
optional storage fails.

```ini
[Unit]
Description=Example long-running optional storage consumer
Requires=skynet-storage-optional-boot.service
After=skynet-storage-optional-boot.service

[Service]
Type=simple
ExecStartPre=/usr/local/bin/skynet-require-zfs <dataset> <mountpoint> <path>
ExecStart=/usr/local/bin/<optional-consumer-command>

[Install]
WantedBy=skynet-storage-optional-boot.service
```

**Timer-triggered optional consumer (for example, off-site backup):** install
only the `.timer` under `WantedBy=timers.target`. Its static `.service` unit has
no `[Install]` section and declares `Requires=`, `After=` and the mount guard.

```ini
[Unit]
Description=Example optional off-site backup timer

[Timer]
OnBootSec=<delay>
Unit=example-optional-backup.service

[Install]
WantedBy=timers.target
```

```ini
[Unit]
Description=Example optional off-site backup
Requires=skynet-storage-optional-boot.service
After=skynet-storage-optional-boot.service

[Service]
Type=oneshot
ExecStartPre=/usr/local/bin/skynet-require-zfs <dataset> <mountpoint> <path>
ExecStart=/usr/local/bin/<optional-backup-command>
```

Example synthetic optional declaration (placeholders only; no production
identities are recorded in the repository):

```yaml
system_storage_optional_boot_enabled: true
system_storage_optional_boot_pools:
  - name: skynet
    guid: "<decimal-guid>"
    read_only: true
    devices:
      - /dev/disk/by-id/<stable-partition-id>
system_storage_optional_boot_mounts:
  - dataset: skynet/skynetz1
    mountpoint: /mnt/skynet/skynetz1
    read_only: true
system_storage_optional_boot_before_units:
  - <optional-consumer>.service
```

## Mandatory rehearsal before commissioning

Before production commissioning of optional daily-use storage, perform a
separately authorised rehearsal on a disposable OpenZFS 2.4 guest or
disposable disks. Do not exercise pool import, read-only/writable transitions,
export or mount changes on production pools for rehearsal.

The rehearsal must demonstrate with synthetic pool names, synthetic GUIDs and
disposable device identities:

1. timer-triggered import and mount after the core storage-boot unit, without
   blocking `multi-user.target` or core services;
2. failure isolation when the optional device is absent, degraded or not
   `ONLINE`, and when a declared mount does not match the approved dataset;
3. rejection of `phase1rocky`, duplicate device identities, unexpected
   discovered pools and unrecognised configuration keys;
4. read-only pool import and read-only mount verification, including rejection
   of an already-imported pool whose effective read-only state differs from the
   declaration;
5. explicit consumer ordering and the `skynet-require-zfs` mount guard on
   synthetic paths;
6. repeated explicit `-d /dev/disk/by-id/<device>` discovery and import succeed
   on OpenZFS 2.4 and preserve canonical `/dev/disk/by-id/...` vdev paths in
   `zpool status`, with no broad `/dev/disk/by-id` scan;
7. an actual synthetic asynchronous optional consumer unit
   (`WantedBy=skynet-storage-optional-boot.service`, with `Requires=`, `After=`
   and `skynet-require-zfs`), verified with `systemd-analyze verify` and
   `systemctl list-dependencies multi-user.target` so neither
   `skynet-storage-optional-boot.service` nor the optional consumer enters
   `multi-user.target`; prove core boot succeeds when the optional pool is
   absent or degraded while the optional consumer fails closed;
8. fail-closed retirement with `system_storage_optional_boot_enabled: false`,
   proving the optional timer, service and configuration file are removed
   without unmounting or exporting pools;
9. child-first nested mount declarations within the same scope (declaring a
   child dataset mount before its parent dataset mount) and final mount
   visibility verification of every declared dataset and mountpoint after
   `ensure_mounts` completes, confirming no parent overlay hides a mounted
   child dataset.

Record the rehearsal evidence and keep the production optional boot disabled
until the operator authorises production commissioning.

No real production GUIDs, serials, WWNs, device lists or mount contents belong
in this repository or in commissioning documentation.

## Commissioning paths: offline vs already operational pool (`C1` -> `C4`)

The safe commissioning path depends on the live starting state of `skynet`.
The helper never automatically transitions an already-imported pool between
read-only and read-write; if the live pool state differs from the declaration,
verification fails closed.

### Already operational read-write `skynet` pool

Do not export or remount an already-imported, actively used read-write `skynet`
pool read-only solely to commission off-site backup access.

- Verify the exact GUID, health and declared mounts using read-only inspection
  only.
- Inspect the live pool `cachefile` property read-only with
  `zpool get -H -o value cachefile skynet` during commissioning preflight: the
  helper requires `cachefile=none` on an already-imported pool and fails closed
  otherwise. Do not modify live pool properties during read-only preflight
  inspection; if `cachefile` differs from `none`, changing it (for example
  `zpool set cachefile=none skynet`, which prevents cachefile-based auto-import
  at boot) requires separate explicit operator approval and should be performed
  only as part of enabling this optional boot path.
- Keep normal daily use available by declaring `read_only: false` on the pool
  and matching the live pool/dataset state so the optional boot verifier stays
  idempotent.
- Enforce read-only backup access exclusively through the dedicated off-site
  backup account, filesystem permissions/ACLs, and the backup service's mount
  namespace. Do not rely on a temporary pool-level or dataset-level read-only
  transition for that isolation.

### Offline `skynet` pool

When `skynet` is offline, commission in controlled read-only mode (`C1`) first:

- Declare `read_only: true` on the `skynet` pool entry and `read_only: true` on
  every declared mount belonging to that pool. Validation rejects a writable
  mount on a read-only pool before any command runs.
- The helper imports the pool with `-o readonly=on` (never `-f`), verifies that
  the imported pool reports `readonly=on`, and verifies each declared mount is
  mounted read-only.
- Complete the first verified off-site backup recovery point (`C3`) before
  proceeding.

Move from `C1` to writable daily use (`C4`) only as a separate, explicitly
authorised maintenance transition after the rehearsal, after the verified
recovery point, and after verifying every consumer that must become writable:

1. Quiesce, stop, and disable all optional-storage consumers, including units
   installed under `WantedBy=skynet-storage-optional-boot.service` and any
   independent consumer timers/triggers, before changing declarations or
   storage state; preserve snapshots and backups. Disabling prevents starting
   or restarting `skynet-storage-optional-boot.service` from prematurely
   reactivating stopped consumers.
2. Change the reviewed declaration deliberately: set the pool `read_only: false`
   and set only the intended writable mount(s) to `read_only: false`. Validation
   still requires every mount on a read-only pool to be read-only.
3. Reconcile the pool's effective read-only state as an explicit operator step
   in the authorised window; the helper does not run `zpool export`, `zfs set`
   or a read-only/read-write transition itself. While the pool state and the
   declaration differ, verification fails closed rather than changing state.
4. Start the optional boot unit or timer check and complete operator
   verification of the exact pool readonly state, dataset mountpoints,
   effective mount options and consumer guards first. Only after successful
   operator verification, re-enable and start the disabled optional-storage
   consumers and independent consumer timers.

## Non-destructive rollback

Rollback preserves data and avoids destructive pool operations:

- Stopping or disabling only `skynet-storage-optional-boot.timer` leaves the
  static `.service` unit and `/etc/skynet-storage-optional-boot.json` on disk,
  where a stale consumer `Wants=`/`Requires=` dependency could reactivate
  optional pool import. Use the fail-closed disable/rollback procedure instead:
  set `system_storage_optional_boot_enabled: false` in the reviewed role
  declaration (the role validates safe destinations), or perform those exact
  steps manually. Automated retirement verifies root-owned regular files and
  role-owned content markers, confirms the optional helper is neither executing
  nor queued via `systemctl show`, disables and stops only the timer, removes
  only verified role-owned regular files non-recursively (never deleting
  directories, symlinks, or unrelated files), and reloads systemd without stopping `skynet-storage-optional-boot.service`.
  It does so without exporting or unmounting datasets, changing ZFS properties, or disrupting active consumers unless explicitly approved by the operator.
- Before running optional storage retirement and throughout unlinking and
  `systemctl daemon-reload`, the operator must quiesce and disable any
  independent consumer triggers (such as independent consumer timers or manual
  starts of units declaring `Requires=`/`Wants=skynet-storage-optional-boot.service`)
  so they cannot reactivate `skynet-storage-optional-boot.service` during
  retirement. Automated retirement does not automatically stop or disable
  production consumers.
- To return from `C4` to `C1`, first stop all optional-storage writers, then
  declare `read_only: true` on the pool and on every mount for that pool. The
  helper fails closed if the already-imported pool is still writable, so
  complete any required read-only transition explicitly only within a
  separately authorised maintenance window, then restart the optional check and
  verify read-only mounts.
- If optional storage is unhealthy or degraded, leave it unmounted or
  read-only, keep the core boot path unaffected, preserve the pools and
  snapshots, and escalate rather than forcing import, export or property
  changes.
- Reverting to the core boot policy means keeping `skynet` absent from
  `system_storage_boot_*` and disabling the optional boot flag; the core
  sequencer always rejects `skynet` and `phase1rocky`.
