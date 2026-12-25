# Restic application-state backups

The backup play runs only on explicitly selected hosts. One source produces
one named recovery stream. A separate destination host copies verified points,
maintains both repositories and restores data for validation. PostgreSQL
continues to use its [logical backup workflow](postgresql-logical-backups.md).
Use an independently scoped repository and credentials for each future Rocky
stream. For the end-to-end Rocky ordering of fresh recovery points, the
isolated `rocky-apps` stream, the FireCuda protected receiver and storage-boot
verification, see [Rocky Gate 0 backup and boot bootstrap](rocky-migration/rocky-gate0-preparation.md).

## Prepare the destinations

Use dedicated new directories for the Blacktop primary and the protected
receiver repository inside the previously verified backup datasets. Keep the
existing archives and private receipts. Verify the target filesystem and
available space before explicitly initialising a new repository. Keep working
space for the first seed, retention maintenance and a complete restore. The
historical Unraid receiver procedure is not current and must not be reused.

Use a dedicated key and an SFTP-only account for each repository. On each
SSH receiver restrict the account to public-key authentication and its own
root-owned chroot. Set `ForceCommand internal-sftp -d /repo`,
`DisableForwarding yes` and `PermitTTY no` for the account. Make only
`/repo` writable by that account. Keep authorised keys outside its write
scope and limit the listener or firewall permission to the intended sender.
Validate sshd configuration and verify host-key fingerprints through trusted
management before first use. Keep existing SSH access and unrelated accounts
intact. An SFTP start directory by itself provides no filesystem confinement.

The current Fedora-media protected receiver is the dedicated Rocky FireCuda
`/mnt/firecuda/fedora-media-protected` dataset. Use a root-owned chroot with
only `/repo` writable by the dedicated account and leave the underlying
mountpoint unwritable if the dataset is absent. Verify that the chroot,
mount and dedicated account survive a normal host boot before enabling
unattended copies. The historical Unraid receiver and its dataset are not
reused or accessed.

Blacktop accesses its primary repository directly for copying and maintenance.
Its protected-receiver key and password stay on Blacktop. Fedora receives no
access to the protected copy. Restricted SFTP still lets the Fedora credential
modify or delete its own primary repository. Restic's `copy` reads selected
snapshot objects through the repository protocol. It is safe alongside the
primary uploader's shared repository lock and does not mirror mutable
repository files.

Keep two mode-0700 offline bundles on the control workstation, one for Fedora
and one for Blacktop. Each contains the following files. The password, SSH
private key and recovery material must remain available independently of
Infisical, NetBox and hosted DNS. Store a verified encrypted emergency copy
of the recovery material outside the source and destination hosts.

| File | Fedora bundle | Blacktop bundle |
| --- | --- | --- |
| `primary` | `sftp:fedora-primary:/repo` | Local absolute repository path |
| `primary.password` | Primary Restic password | Same primary Restic password |
| `secondary` and `secondary.password` | Absent | `sftp:fedora-secondary:/repo` and independent Restic password |
| `ssh-backup` | Dedicated Blacktop SFTP private key | Dedicated protected-receiver SFTP private key (Rocky FireCuda) |
| `ssh_config`, `known_hosts` | Exact Blacktop alias and host key | Exact protected-receiver alias and host key |

In each SSH alias use a numeric host address, dedicated user and
`IdentityFile /etc/app-state-backup/ssh-backup`. Set
`UserKnownHostsFile /etc/app-state-backup/known_hosts`,
`StrictHostKeyChecking yes`, `IdentitiesOnly yes`, `BatchMode yes` and a
bounded `ConnectTimeout`. Use host key entries for the actual address and
port. The role copies these files with mode 0600 and suppresses task logs and
diffs. It leaves unrelated credentials and existing backups in place.

Initialise each new repository explicitly using its repository and password
files. Copy and restore commands must run under the destination's backup
identity. Authorise the transport before enabling any timer. For example, on
Blacktop after staging its bundle with the play:

```bash
sudo restic --repository-file /etc/app-state-backup/primary \
  --password-file /etc/app-state-backup/primary.password init
# For a new protected receiver repository only; never re-initialise an existing one.
sudo restic --repository-file /etc/app-state-backup/secondary \
  --password-file /etc/app-state-backup/secondary.password \
  -o 'sftp.args=-F /etc/app-state-backup/ssh_config' init
```

## Configure and commission a stream

Create a private static inventory alongside the bundles with an
`app_state_backup_hosts` group containing the trusted Fedora and Blacktop
hosts. Declare `ansible_host`, the authorised SSH account and the following
variables. The same play can be run against an explicitly selected inventory
group using `app_state_backup_hosts`. Start with
`app_state_backup_schedule_enabled: false`.

| Variable | Fedora | Blacktop |
| --- | --- | --- |
| `app_state_backup_stream` | `fedora-media` | `fedora-media` |
| `app_state_backup_side` | `source` | `destination` |
| `app_state_backup_profile` | `fedora-media` | `fedora-media` |
| `app_state_backup_private_dir` | Absolute path to source bundle on controller | Absolute path to destination bundle on controller |
| `app_state_backup_capacity_path` | Empty | Directory on the primary repository filesystem |
| `app_state_backup_secondary_sftp_host` | Empty | `fedora-secondary` |
| `app_state_backup_metrics_dir` | Existing Node Exporter textfile directory | Existing Node Exporter textfile directory on a scraped destination |

```bash
export ANSIBLE_CONFIG="$PWD/ansible/ansible.cfg"
ansible-playbook -i "$backup_inventory" ansible/app-state-backup.yml --list-hosts
ansible-playbook -i "$backup_inventory" ansible/app-state-backup.yml --check
ansible-playbook -i "$backup_inventory" ansible/app-state-backup.yml
```

Check mode skips private file access and runtime jobs. Use the distribution
Restic package (at least 0.17.1 per the repository's scripting convention).
Ensure the Fedora source has LVM2, XFS tools and the installed Podman
deployment. On Blacktop install Podman and make the exact captured Plex
image available locally for isolated SQLite checks. The validation job
never pulls an image.

Run `sudo systemctl start app-state-backup-publish.service` on Fedora.
Run `sudo systemctl start app-state-backup-mirror.service` and then
`sudo systemctl start app-state-backup-restore-full.service` on Blacktop.
Run the sampled restore and repository verification units once as well.
Record capture and restore durations, encrypted repository sizes, restored
ownership, ACLs and xattrs, exact snapshot IDs, and the results of the
application checks below. Validate the already retained Tautulli archive and
history independently. Use the permanent timers only after the first
protected copy and isolated recovery pass.

Default timers use the host's local time. Confirm the 04:40 Fedora start
skips the actual Plex maintenance and integration job windows, including any
custom schedules. Daily replication at 07:10, weekly integrity and retention
on Sunday at 09:10, and sampled restore on the first of the month at 11:10
start with up to ten minutes of jitter. Keep Blacktop reachable during the
source window. An offline Blacktop causes the source job to fail before
staging and preserves the previous recovery points. After Blacktop returns,
start the source unit and the mirror unit in order if the next nightly slot
would exceed the recovery objective. Persistent timers catch up missed
destination jobs. A local lock and Restic's repository locks serialize the
operations. Jobs that catch up together can wait up to three hours for the
local lock. The six-hour service timeout leaves at least three hours for
work after the wait. If the lock wait is exhausted, systemd records a failed
unit and the journal identifies the contention.

### Destinations that normally suspend

Blacktop can use the existing replication timer as its RTC alarm. Set these
values in the private inventory after proving an actual suspend and wake on
the workstation. Keep both hosts on the same calendar timezone.

| Host | Setting | Blacktop deployment |
| --- | --- | --- |
| Fedora | `app_state_backup_primary_ready_wait_seconds` | `900` |
| Blacktop | `app_state_backup_wake_system` | `true` |
| Blacktop | `app_state_backup_mirror_wait_seconds` | `7200` |
| Blacktop | `app_state_backup_schedules.mirror` | `*-*-* 06:15:00 Australia/Melbourne` |

The 06:15 timer wakes Blacktop ahead of Fedora's 06:30 upload. It has no
jitter. The destination retries sleep inhibitor acquisition for up to 30
seconds while logind is finishing the suspend operation. It then waits up
to 60 seconds for resume and up to 120 seconds
for the protected repository to respond over pinned SFTP. Repository
operations begin only after both checks pass. A failed check records
the failed attempt while preserving the last verified recovery point.
If acquisition exhausts its retry window, the job records a fresh failure
without touching either repository. systemd's stop-post hook covers service
startup failures. Once the inhibited job has started, its result is final
for that invocation.

For the isolated `rocky-apps` stream, keep the Fedora-media wake and capture
schedule unchanged. Schedule Rocky's source publication around 05:40
Australia/Melbourne (an explicit timezone in `OnCalendar` because Rocky's
clock remains UTC), so its 10-minute jitter completes before the 06:15
Blacktop wake. Schedule the Fedora destination's Rocky protected replication
around 06:50 Australia/Melbourne, after the 06:30 Fedora-media capture
window. The `rocky-apps` source and destination locks live in separate
`/var/lib/app-state-backup/rocky-apps` state directories, and its isolated
units use their own runtime and cache directories; a slow Fedora-media
capture cannot block the Rocky copy, and the separate protected repositories
do not share Restic locks. Keep Rocky's maintenance and sampled restore on
their later staggered Sunday/monthly windows so they do not compete with
either daily backup window. On Blacktop, verify the actual `NextElapseUSecRealtime`,
the 10-minute jitter, the 06:15 `WakeSystem=true` timer, the Cinnamon/lid/suspend
policy and the `systemd-inhibit` ownership during the first unattended cycle.
After a successful replacement receiver endpoint is verified and commissioned,
remove only the obsolete protected-receiver silence; do not declare recurring
commissioning complete until the first unattended cycle succeeds. Retain
capacity and accepted-warning silences until their own review.

Each destination job holds a logind inhibitor during work and for another
65 seconds so the 30-second scrape can collect its result. The existing
maintenance and restore timers can wake the workstation separately if it
suspends between jobs. The last exiting job releases its inhibitor. The jobs
leave sleep timing to the desktop and never request suspension.

In the private monitoring inventory set `prometheus_expected_sleep_hosts`
to include `blacktop` and `app_state_backup_sleeping_streams` to include
`fedora-media`. The opt-in excludes that host's exporter from generic
availability alerts. Backup alerts use the existing samples retained in
Prometheus during sleep. They evaluate actual failed runs and raise a stale
point alert when the protected recovery point reaches 36 hours or its
evidence has been missing that long. Keep Prometheus retention beyond that
lookback. The always-on Fedora source reports an unsuccessful readiness
probe even when Blacktop never wakes.

Blacktop resumed from deep suspend on a two-minute RTC alarm with the lid
open, rejoined Wi-Fi and accepted the pinned Fedora SFTP connection.
Powered-off wake requires separate firmware and NIC acceptance. Blacktop's
wired NIC advertises magic-packet wake but had no link and Wake-on-LAN was
disabled. Its connected Wi-Fi driver advertises WoWLAN but that device's
wake and WoWLAN were also disabled. Neither mode is an established fallback.
Test only with the operator's approval, a saved desktop session and a way
to wake the machine physically if its RTC alarm fails.

Enable the schedule with the same play and
`app_state_backup_schedule_enabled: true` on both hosts. Add
`fedora-media` to `app_state_backup_alert_streams` in the managed Prometheus
configuration only after both Node Exporter targets expose the job metrics.
Reload the managed rules and verify them through the existing Alertmanager
route. Confirm a missing or older-than-36-hours protected point is visible,
even if the source timer stops or Blacktop powers off. The same rules cover
operation failures, weekly verification, sampled restores and primary free
space. The copy job reads secondary free space via SFTP. Include it in ongoing
capacity checks. Capacity gauges report `NaN` when a probe fails or
capacity is unspecified. Probe errors leave the backup operation result and
previous verified point intact. Review retention after measuring seed size, typical
incremental growth and maintenance space. Retention keeps 14 daily, 8 weekly
and 12 monthly verified snapshots. Weekly pruning is destination-only and
requires a protected copy of the current primary point captured that day.
The weekly job checks each repository's structure and reads a random 5% of
its data packs before pruning verified history. It checks both structures again
after pruning. A successful primary check also permits cleanup of exact
unverified candidate IDs for this stream that are over seven days old.
Verified points, extra tags and more recent candidates are excluded. Any
unreferenced packs are reclaimed at the next successful prune.

## Fedora capture and isolated restore

The N100 uses an XFS root filesystem on a conventional 64 GiB LVM volume.
The capture requires the verified origin, at least 24 GiB of VG reserve and a
16 GiB temporary copy-on-write LV. It checks capacity and snapshot ownership
and verifies the LV before publishing. If systemd removed the workspace
after an interruption, the next source invocation checks LVM metadata
before contacting the repository. Under the writer lock, it removes only
the exact tagged snapshot of the expected origin after verifying the device
is closed. If it cannot verify ownership or an old workspace still exists,
inspect the source unit and the affected mount before retrying.

The point-in-time XFS view captures Plex Preferences and metadata, the
local scheduled Plex backups, Kometa, ImageMaid, the full Technitium
configuration/tree, Keepalived, HAProxy, Alloy positions, Tailscale state
and relevant native recovery configuration. The mounted NFS library and
transcode storage are outside the allowlist. Technitium's snapshot includes
its cluster and authentication files, zones, PFX and other files in its
active directory. This approach avoids granting an unattended Settings
Delete API token. Before acceptance verify the complete certificate/key and
trust inventory, including any additional paths outside that directory.

The two Plex primary databases are copied online via the running image's
bundled SQLite binary as `abc`. The runner validates each copy and records
its capture time and checksum. A root-only host receipt records the exact
container ID and staging nonce before copying. A retry can reclaim the
recorded private directory after checking its ownership and acquiring the
container-side lock used by the copy and validation processes. It removes
only the known staged files. It excludes exactly the substituted live
databases and their WAL, SHM and rollback journal sidecars, while including the original image
references and all other persistent Plex metadata. The XFS snapshot and the
two database captures have separate timestamps. This is not a coordinated
stopped application-state capture. Retain the verified stopped archives
for that recovery boundary and obtain approval before a new stopped capture.

Select a verified snapshot by ID and restore its capture subtree into an
empty mode-0700 scratch directory. For example on Blacktop:

```bash
sudo restic --repository-file /etc/app-state-backup/secondary \
  --password-file /etc/app-state-backup/secondary.password \
  -o 'sftp.args=-F /etc/app-state-backup/ssh_config' restore \
  "${snapshot_id}:/run/app-state-backup/capture" --verify --target "$scratch"
```

The restore contains `root/`, `databases/` and `receipt.json`. Verify the
receipt and move the validated database copies into the matching Plex
`Plug-in Support/Databases` directory inside the staged tree. Preserve the
restored owners, modes, ACLs and xattrs. Reapply current service-specific
SELinux policy and regenerate normal managed units instead of overlaying
`/etc`. Use [the Fedora recovery guide](fedora-media-server.md#restore-state-and-deploy)
for application start order and trusted access.

The validator uses the recorded Plex image with networking disabled and
runs only its SQLite executable. For initial acceptance verify Plex identity
and representative metadata, then check Technitium in an isolated network
with no route to the live cluster. Compare authorised zone answers, DNSSEC
and trust material, and prove that the member identity is complete without
joining production. Keep recovered Tailscale, SSH and DNS identities away
from live services. Never substitute the whole recovery tree over a running
host.

Future Rocky sources can supply a capture adapter with `prepare`,
`verify` and `cleanup` operations. The adapter exposes allowlisted stable
paths and validated artifacts under the capture workspace and returns its
manifest. Use guarded ZFS snapshots where appropriate and retain
application-specific exports for database consistency. Keep recovery
repositories and credentials independent of the workload's own pools.

## Additional streams and Rocky ZFS capture

Set `app_state_backup_isolate_stream: true` on both ends of a new stream.
The installed Fedora stream retains its current units, configuration,
working directories, repository paths and schedule. For a stream named
`rocky-apps`, the role uses:

| Resource | Rocky example |
| --- | --- |
| Credential and job configuration | `/etc/app-state-backup/rocky-apps` |
| Writer lock, receipts and restore workspaces | `/var/lib/app-state-backup/rocky-apps` |
| Temporary capture and cache | `/run/app-state-backup-rocky-apps/capture` and `/var/cache/app-state-backup-rocky-apps` |
| Units | `app-state-backup@rocky-apps-publish.service`, `app-state-backup@rocky-apps-mirror.service`, and the corresponding maintenance, restore and timer units |
| Metrics | Stream label `rocky-apps` with separate textfiles per operation |

Use separate SFTP identities, host-key pins and repository passwords for
each stream. Set the SSH alias's `IdentityFile` to its own scoped credential
file. The source receives no protected-copy credentials. Place both Rocky
repositories on independent storage outside all Rocky production pools.
The protected Fedora repository remains a distinct repository from the
primary. Confirm its current repository ID, snapshot history, mount identity
and restricted access before pointing Blacktop at the endpoint; the historical
Unraid-to-Rocky handover is superseded by the independent FireCuda receiver
procedure below.

Use `app_state_backup_profile: rocky-zfs` with explicit dataset and directory
selections in the private source inventory. For example, the following
selects one reviewed application directory. Replace the example with the
validated inventory and keep the timers disabled through initial acceptance.

```yaml
app_state_backup_stream: rocky-apps
app_state_backup_isolate_stream: true
app_state_backup_profile: rocky-zfs
app_state_backup_schedule_enabled: false
app_state_backup_zfs_datasets:
  - name: apps
    dataset: firecuda
    mountpoint: /mnt/firecuda
    paths: [appdata/example]
  - name: opencloud-matrix
    dataset: matrix/opencloud
    mountpoint: /mnt/matrix/opencloud
    paths: [data]
  - name: opencloud-firecuda
    dataset: firecuda/opencloud
    mountpoint: /mnt/firecuda/opencloud
    paths: [data]
```

Selections are canonical directories relative to the exact mountpoint.
A pool-root dataset requires explicit subdirectory selections. A child
dataset may use `.` when its entire filesystem is in scope. Define
separate selections for datasets mounted below a selected directory. The
preflight rejects an unlisted child mount instead of silently capturing the
parent's underlying directory. Narrow the selection if a mounted subtree is
outside the backup scope. Declare only reviewed application-state
paths. For the combined migration exclude Matrix media, skynetz1, container images and reviewed runtime caches.
The 20 December mount inventory showed no separate mount under FireCuda
appdata. FireCuda's `opencloud` and `data` are sibling datasets. Capture
both OpenCloud datasets explicitly while both are recovery sources and leave
`firecuda/data` outside the application-state stream.

The source verifies the mounted filesystem and snapshots only the declared
datasets. The role runs in a private mount namespace. Restic reads the
selected paths from read-only snapshot binds. A private persistent record
and a local ownership property identify the snapshots belonging to that
stream. The runner reconciles those exact snapshots under the stream lock
after an interruption, including after systemd removes the runtime
directory. A missing or conflicting mount, unexpected snapshot owner or
unclean workspace fails the operation and preserves the previous verified
recovery point. [OpenZFS snapshot command](https://openzfs.github.io/openzfs-docs/man/master/8/zfs-snapshot.8.html)

For databases requiring an application-native export, or for reviewed
host-native configuration that lives outside the selected ZFS datasets,
configure `app_state_backup_zfs_export_command` to an audited, root-owned
executable under `/usr/local/sbin`. It receives a private empty export
directory. Declare the required relative artifact names in
`app_state_backup_zfs_required_exports`. The adapter verifies the files and
records their SHA-256 hashes in the receipt. The export hook must enforce
its own application consistency and health checks. The independently
timed exports and per-dataset snapshots have separate consistency points.
Where an application needs an atomic recovery set, validate a coordinated
capture or take a quiesced final backup before storage ownership changes.
PostgreSQL on the independent HA cluster continues using its logical
backup role. The role can install the reviewed
`/usr/local/sbin/rocky-native-config-export` hook when it is declared as the
source export command; that hook captures reviewed Rocky native configuration
and rootless generated configuration trees without the reproducible container
image stores. The reviewed export includes storage-boot configuration and
helper files, managed nfsd/export configuration, firewalld configuration,
SELinux local fcontext/equivalence policy, the restricted receiver ownership
marker, and the receiver's host key and SSH configuration. Because that archive contains private host-key
material, it is written only into the private encrypted Restic repositories;
never print, log, or copy its contents into repository files. Keep recovery
credentials and an encrypted emergency copy of private keys in separately
verified offline escrow. Keep timers disabled until initial capture, protected
replication, isolated restore validation and monitoring acceptance pass.

On the destination list `receipt.json`, selected `zfs/<label>/<directory>`
paths and every required `exports/<artifact>` in
`app_state_backup_restore_sample`. Initial commissioning uses the scoped
`publish`, `mirror`, `restore-full`, `restore` and `maintain` units. The
Rocky validator checks the restored paths and export hashes. Independently
restore and validate the applications and databases in an isolated
environment before enabling timers. Record bytes, growth, durations,
snapshot IDs and restore evidence. Schedule Rocky operations around the
already commissioned Fedora window if both use Blacktop. Register the
new stream with the existing freshness and failure alerts when its timer
is enabled. Keep the 36-hour recovery threshold and 14 daily, 8 weekly,
12 monthly retention through commissioning.


### Rocky recovery destinations

Use a dedicated filesystem on Fedora for the Rocky primary repository,
with a scoped SFTP account and a capture identity that can write only
that repository. Run the Rocky stream's destination operations on Fedora
using its local repository path and a separate restricted SFTP endpoint
on Blacktop for the protected copy. Keep both Rocky Restic credentials and
both paths distinct from the Fedora stream. Keep the Rocky private
inventory explicit and timers disabled until both repositories and an
isolated restore pass acceptance.

The dedicated Fedora filesystems reserve 100 GiB for the Rocky primary
repository, 64 GiB for restores and 20 GiB for PostgreSQL. Verify their
mounts before each operation. The allocations left 226.35 GiB free in the
VG for Fedora's existing capture snapshots and reserve. Keep the workspace
on its own logical volume. The 38.1 GiB application-state estimate still
needs to account for all retained named and anonymous volumes, native
state and growth.

The protected Rocky repository uses a 64 GiB capacity budget on Blacktop.
The first scoped copies occupied 9.4 GiB and left about 90.4 GiB free on
Blacktop's filesystem. Measure growth and confirm the complete recovery
scope before enabling Rocky retention. The PostgreSQL repository keeps its
own credentials and storage accounting.


Prove Blacktop availability for the Rocky mirror and restore jobs.
Start with the existing RTC wake window and stagger the Rocky copy to
avoid peak I/O with Fedora's capture. If the measured window cannot cover
both streams, choose a verified additional wake window or another
approved destination. Keep Fedora's existing RTC timers, credentials,
snapshot history and monitoring intact. Record copied snapshot identity,
restore proof and alert visibility before unattended operation.

### Independent Fedora protected mirror on Rocky FireCuda

The old Unraid protected receiver is historical and must not be reused or
accessed. Serve the Fedora-media protected copy from a new independent
repository on Rocky's approved `firecuda/fedora-media-protected` child
dataset instead. Keep its `64 GiB` budget, separate from the active service
bind roots, and include it in `firecuda` boot ordering as a read-write
mount. The existing `rocky-apps` capture selection must never include this
dataset.

Use a dedicated system account and primary group (the receiver's
`restic-...` namespace), a dedicated Ed25519 client key, a separately generated
receiver host key, a separate Restic password and a new empty repository ID. The Rocky `system` role renders the restricted
sshd configuration and unit: public-key-only authentication, no root login,
no TTY, forwarding or user RC, `ChrootDirectory` at the approved dataset
mountpoint, `ForceCommand internal-sftp -d /repo`, the exact
`skynet-require-zfs` mount guard in `ExecStartPre`, `Requires`/`After` the
managed storage boot unit, systemd address allowlisting and firewalld
allowance limited to Blacktop's exact source address only. The chroot
parent, chroot root and writable `/repo` are root-owned or account-owned
as required; persistent SELinux fcontext labels and the scoped
`skynet_recovery_repo_t` module allow only the sshd session domain to
operate in the repository. Do not store the client private key or
repository password in tracked configuration.

Protect the source identity boundary: the Fedora source stream's SFTP
identity, key and password remain scoped to the primary endpoint and cannot
authenticate to or modify the new protected repository. Seed the new empty
repository from Blacktop's existing primary with a separate copy run, then
verify repository ID, complete snapshot set (times, runs, tags and tree
identities), `restic check`, and a full isolated restore with the existing
Fedora media validator before switching Blacktop's protected endpoint.
Preserve the old endpoint bundle privately and leave the old Unraid
repository and all history untouched. Change only Blacktop's protected
alias/key pin/password files after acceptance, then run the normal mirror
through the switched endpoint and confirm a successful cycle. After the
replacement receiver endpoint is verified and commissioned, remove only the
obsolete protected-receiver alert silence; do not declare recurring recovery
commissioning complete until the first unattended cycle succeeds.

During this rollout the FireCuda protected receiver requires the single
complete `skynet-storage-boot.service`, which imports and mounts both FireCuda
and Matrix. A Matrix device or mount failure therefore also blocks access to
the FireCuda protected repository even when FireCuda data is intact. This
fail-closed availability coupling is accepted for this rollout; a more
elaborate independent storage dependency design is deferred.

If the receiver is unavailable or a mirror readiness deadline expires, preserve
the last verified recovery point and both repositories: do not prune, delete,
re-initialise, bypass the mount guard or fall back to the historical receiver.
Check the storage-boot unit and mount, receiver ordering, pinned host key and
alias, exact sender allowlist, capacity/free space and source/protected
identity separation before retrying. Keep the schedule and receiver silence
safe until the corrected receiver completes a successful cycle; see the
[Rocky Gate 0 backup and boot bootstrap runbook](rocky-migration/rocky-gate0-preparation.md).
