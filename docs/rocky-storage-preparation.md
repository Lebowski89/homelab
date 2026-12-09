# Rocky storage preparation

Phase 1 prepares VM9100 while VM100 continues to own the production pools and
workloads. The Rocky OS disk remains independent of ZFS. The only ZFS pool on
Rocky during the rehearsal is `phase1rocky`, created on the disposable 8 GiB
virtual disk with serial `PHASE1ZFS9100`. Guest power state and the scratch disk
are temporary Proxmox changes outside the VM's OpenTofu configuration.

## OpenZFS and NFS

Enable `system_storage_zfs_enabled` and select the `system_storage` tag on the
Rocky storage host. The role verifies the official OpenZFS RPM signing key,
uses the signed version-specific EL kmod repository, and checks that the
running kernel module matches the utilities. Verify the module resolves for
the intended guest kernel before reboot or an EL minor release upgrade. The
scratch ARC limit is 512 MiB. Set `system_storage_zfs_arc_max_mib` for the final
guest allocation after measuring memory pressure.

The role never selects disks or creates, imports or upgrades pools. Enable
the vendor cache-based import and mount units only after an explicitly scoped
pool import. Record pool GUIDs and compare all enabled and active features
against the target version before giving the guest the controllers. Keep the
old Proxmox kernel pin and the Samsung 840 EVO recovery disk.

Use persistent device identifiers for import and cache creation. The rehearsal
reproduced a boot failure when the cached scratch vdev referred to a
`/dev/sdX` name that was assigned to another disk on the next boot. The
scratch pool was re-imported by its verified GUID through the VM's stable
virtual SCSI path, which then appeared in the cache. Use physical disk
identities such as WWNs for production, and check the populated cache before
reboot.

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

The scratch rootless Quadlet used direct pasta. The existing Rocky
iptables-compatibility bridge failed its Netavark MASQUERADE setup. Validate
the final protected traffic path before onboarding production containers.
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
ACLs granted the required rights. Full Arr import queues, native Qui
cross-seeding, and SABnzbd/Unpackerr extraction and cleanup remain
application-level acceptance items.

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
