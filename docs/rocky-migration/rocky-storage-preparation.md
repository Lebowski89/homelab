# Rocky storage preparation

Phase 1 prepares VM9100 while VM100 continues to own the production pools and
workloads. The Rocky OS disk remains independent of ZFS. The only ZFS pool on
Rocky during the rehearsal is `phase1rocky`, created on the disposable 8 GiB
virtual disk with serial `PHASE1ZFS9100`. Guest power state and the scratch disk
are temporary Proxmox changes outside the VM's OpenTofu configuration.
See [Rocky Gate 0 backup and boot bootstrap](rocky-gate0-preparation.md) for
the prerequisite ordering, validation gates and failure handling before the
[Rocky VM9100 reboot acceptance](rocky-reboot-acceptance.md) test. See
[application rehearsal and cutover](rocky-storage-cutover.md) for the later
bridge repair, application acceptance and production gates. The reboot test
must pass before enabling automatic VM startup.

## OpenZFS and NFS

Enable `system_storage_zfs_enabled` and select the `system_storage` tag on the
Rocky storage host. The role verifies the official OpenZFS RPM signing key,
uses the signed version-specific EL kmod repository, and checks that the
running kernel module matches the utilities. Verify the module resolves for
the intended guest kernel before reboot or an EL minor release upgrade. The
scratch ARC limit is 512 MiB. Set `system_storage_zfs_arc_max_mib` for the final
guest allocation after measuring memory pressure.

The role never selects disks, creates pools or changes pool feature flags.
`system_storage_boot_enabled` installs a separate exact-GUID boot sequencer
whose declared `system_storage_boot_pools` identify each reviewed pool by its
decimal GUID and stable `/dev/disk/by-id` devices. It runs
`zpool import -N -o cachefile=none -d <device> ... <GUID>` with repeated
explicit `-d` arguments for only the declared devices, never uses
`zpool import -a` or `-f`, and rejects `skynet` and the `phase1rocky` rehearsal
pool. The core sequencer keeps `skynet` excluded; optional daily-use `skynet`
commissioning is governed separately by
[Rocky optional daily-use storage boot](../rocky-storage-daily-use.md) and
`phase1rocky` remains unconditionally forbidden. The sequencer mounts only the declared `system_storage_boot_mounts`,
verifies each dataset mountpoint, read-only/read-write mode and ZFS source,
and fails closed on an absent device, wrong GUID, degraded pool or mismatched
mount. `read_only: true` requests `zfs mount -o ro`; the helper verifies the
effective VFS mode and does not rewrite the ZFS `readonly` property. A
read-write declaration never overrides `readonly=on`. An existing mount
with the wrong source or mode fails verification without remounting. Because
`read_only: true` does not set the persistent `readonly` property, reinstalling
the previous helper in place can reject a correctly mounted read-only dataset
whose property is `off`. An in-place rollback therefore requires an explicit
compatibility step or retaining the compatible helper until the approved
rollback path is complete; the separate full rollback to the original hosts is
unaffected. Guarded
rootful containers, networks and volumes order against the sequencer directly.
Rocky's boot unit orders the rootless managers before they can start their
own guarded Quadlets. NFS and the receiver retain their exact mount guards.

Keep the upstream `zfs-import-cache`, `zfs-import-scan`, `zfs-mount`,
`zfs-mount@`, `zfs-share` units and the ZFS mount generator masked on the
accepted Rocky host. The managed boot unit does not replace those units'
automatic behavior; it is the only reviewed boot import/mount path. Record
pool GUIDs and compare all enabled and active features against the target
version before giving the guest the controllers. Keep the old Proxmox kernel
pin and the Samsung 840 EVO recovery disk. Never reboot or exercise a
production pool export merely to validate the sequence; use offline tests and
an isolated synthetic rehearsal, then validate the generated unit and
effective ordering with `systemd-analyze verify` and `systemctl show`.

Use persistent `/dev/disk/by-id` device identifiers. The earlier rehearsal
reproduced a boot failure when a cached scratch vdev referred to a `/dev/sdX`
name assigned to another disk on the next boot. The accepted production pools
use `cachefile=none`; do not reintroduce a mutable device-name cache. Use
physical disk identities such as WWNs for production and verify them before
every reboot acceptance window.

The approved `firecuda/fedora-media-protected` child dataset is a separate
`64 GiB`-quota protected-mirror store mounted read-write at
`/mnt/firecuda/fedora-media-protected` and included in
`system_storage_boot_mounts`. The managed restricted backup SFTP receiver
(`system_storage_sftp_receivers`) accepts only its dedicated account and
source addresses, pins its own host key, validates the exact dataset mount
with `/usr/local/bin/skynet-require-zfs` before starting, and is ordered
after the storage boot unit. Keep every parent component of a chroot path
root-owned and closed to group/other writes: OpenSSH rejects a chroot below
a writable parent such as the legacy `0777` FireCuda root. Receiver chroot
layouts are intentionally restricted to `/mnt/<pool>/<receiver>` so `/mnt`
must be a root-owned, non-group/world-writable ancestor and the immediate
`/mnt/<pool>` parent is managed `root:root 0755`; do not use deeper layouts
without revisiting ancestor validation. The receiver role records validated
declarations before provisioning listeners, credentials or firewall rules for
safe interrupted-setup and retirement recovery, reconciles obsolete firewall
tuples while preserving allowances used by another receiver, verifies no active
or queued listener remains before treating a missing unit as retired, and
reconciles the running listener against installed configuration on retry.
Because this receiver unit requires the complete storage-boot unit, a Matrix
bootstrap failure also blocks FireCuda receiver activation; that fail-closed
coupling is accepted for this rollout pending any reviewed dependency redesign.
Persist the `var_t` and `skynet_recovery_repo_t` SELinux contexts and the scoped CIL
allowance through the role rather than manual `chcon`. A missing dataset
leaves the receiver unit failed and `/repo` unwritable. The legacy Unraid
repository and `skynet`/`skynetz1` remain untouched and excluded from the core
`skynet-storage-boot.service` sequencer and are never auto-imported or mounted
by it. Optional daily-use `skynet` boot commissioning is governed separately by
[Rocky optional daily-use storage boot](../rocky-storage-daily-use.md);
`phase1rocky` remains forbidden in every boot scope.

The nfsd settings `host`, `tcp`, `udp`, `vers3` and `vers4` belong in
`/etc/nfs.conf.d/90-skynet-plex.conf`, not in a systemd
`nfs-server.service.d` drop-in. The system role writes the supported NFS
configuration, removes the misplaced drop-in and reloads only systemd so
the `Unknown section 'nfsd'` warning disappears. It does not restart the
active NFS server; the nfsd transport/version settings become effective on
the next accepted NFS service restart or reboot.

`system_storage_nfs_exports` declares exact dataset, mountpoint, export path
and client IPv4 addresses. Exports are synchronous, read-only and root-squashed.
The unit verifies all declared paths before loading export rules, including on
reload. Permit TCP 2049 only from approved client addresses in the host
firewall. The isolated Plex test used a separate Docker local NFS volume and
the live application's effective UID/GID. For cutover, prepare a named volume
against the new server and export, validate it, then change the declared Plex
volume through its managed deployment. Preserve `/data/media` in Plex and record
the original volume configuration for rollback. Confirm whether Plex media
deletion is in use before switching the currently writable volume to read-only.

## Rootless storage

Keep a dedicated account and private primary group per service. The opt-in
`deploy.execution.host_id` pins both host IDs for a new managed account.
`storage_groups` selects `skynet-storage-*` supplementary groups provisioned
by the host's `system_storage_groups` name-to-GID mapping. The adapter rejects
unrelated group memberships, forwards the
supplementary groups with `GroupAdd=keep-groups`, and refreshes the dedicated
user manager when its inherited groups differ from the account's groups.

Declare `deploy.execution.storage_mount` with the exact ZFS `dataset` and
`mountpoint`. Binds under that mount are externally managed. Omit them from
the service's managed `paths` and use `selinux: preserve`. The adapter checks
the mounts before file preparation and again at unit startup. It continues
to own private application configuration under `/opt`.

Reserve GID 24000 for `skynet-storage-media` and keep a reviewed allocation
table for the service UIDs and primary GIDs. The scratch accounts use
24101–24107 for Radarr, Sonarr, qBittorrent, SABnzbd, Qui, Unpackerr and the
LinuxServer Syncthing identity probe. Allocate distinct IDs for the 4K variants
when preparing their declarations. Use setgid directories, group-writable
files where linking is required and a compatible umask. Verify numeric IDs and
groups on the application process after it drops privileges. The tested Hotio
and LinuxServer processes discarded the inherited storage group. Use scoped
named UID ACLs, including inheritable ACLs on the required writer trees, for
those images. Qui and Unpackerr retained the group in the scratch probes.
An ACL granting only read access does not permit a non-owner to link an
ordinary file under Linux's protected-hardlink rule. Preserve that rule and
SELinux enforcing.

The Phase 1 scratch rootless Quadlet used direct pasta after the Rocky
iptables-compatibility bridge failed its Netavark MASQUERADE setup.
Assess qBittorrent separately. The existing rootless adapter rejects TUN and
`CAP_NET_ADMIN` declarations. Prefer a scoped rootful Quadlet if an isolated
trial cannot demonstrate PIA WireGuard, automatic port forwarding, DNS
confinement and fail-closed behavior without widening the general rootless
contract. The rootful declaration still needs a reviewed way to supply the
required network namespace sysctls. A disconnected storage test does not
validate the VPN.

The scratch download used qBittorrent's real webseed path on loopback inside
its private network namespace. The resulting file belonged to UID 24103 and
inherited GID 24000. Filesystem probes in the Radarr, Sonarr and Qui images
linked it under their effective identities. It retained one inode across
four names, then three after removing the Qui link. Representative legacy
`99:100` files with `0644` and `0664` both rejected non-owner links until scoped
ACLs granted the required rights. Later application-level results are
recorded in the cutover guide.

## FireCuda consolidation

Keep `matrix/data` as the long-term shared `/data` filesystem and FireCuda for
fast appdata. Keep both OpenCloud datasets outside this merge, and preserve
`skynet/skynetz1` and its backup paths. Inventory data beneath the real dataset
mounts, with source and destination device IDs as guards. Compare every
relative collision by object type, bytes, mode, owner, ACL and xattrs. Count
each hardlink class by source device and inode and compare its in-scope entry
count to `st_nlink`. A missing member blocks that class until accounted for.
Re-run the inventory with the mover and relevant writers quiesced.

Copy the approved source tree in one pass into a new staging tree on the
matrix filesystem, using `rsync -aHAX --numeric-ids`. Verify complete link
classes, file contents, ownership, ACLs and xattrs. Compare each staged class
with any existing matrix paths before promotion, and resolve conflicting
directory metadata explicitly. Preserve rollback manifests and every source
until acceptance. A cross-dataset copy keeps link relationships but gives the
destination files new inode numbers. Stage on `matrix/data` after the Unraid
merged share is offline. A hidden directory inside that dataset can still be
visible through the merged share while Unraid serves it. Keep writers stopped
through final promotion. Do not let mover independently copy the two halves
of a link class.

## Independent recovery coverage

Preserve the existing pve1 recovery manifests and archive set, including the
stopped PostgreSQL guest backups, and retain the verified Vaultwarden and Plex
recovery artifacts. They do not establish current recovery coverage for all
Unraid application state or bulk data. Before cutover, verify off-host
restores or independent replicas for personal files, OpenCloud, media and
application data. Include PostgreSQL logical backups and representative
restores, qBittorrent resume data, RomM's anonymous volume, Alloy's named
state volume, and the Unraid boot/configuration and scheduled jobs.

For production, propose hourly snapshots for 24 hours and daily snapshots
for 14 days on writable datasets, adjusted after measuring change rates and
confirming free space. Snapshots on the same disks support local rollback.
Independent copies support recovery after pool or host loss. Immediately
before shutdown, quiesce writers and scheduled jobs, capture final verified
independent recovery points and export from the current owner. Keep the
Unraid VM definition and boot USB. After Rocky starts accepting writes, carry
those writes forward or reconcile them explicitly before returning the pools
to Unraid. Apply bulk ownership changes separately with a reversible numeric
ownership, mode and ACL manifest.
