# Rocky application rehearsal and cutover

VM9100 rehearses against `phase1rocky/data`. VM100 remains the production
storage owner. See [storage preparation](rocky-storage-preparation.md) for
guest resources, exact-dataset startup guards, NFS and OpenZFS acceptance.

## Network and application gates

On Rocky 10.3, Podman 5.8.2 and Netavark 1.17.2 used iptables-nft with firewalld
2.4.3 active. The minimal running kernel lacked `nft_compat` and
`xt_MASQUERADE`. The signed supplement for the exact running kernel restored
bridge creation. The Podman role applies this only under the explicit Rocky
Docker-compatibility opt-in. It loads the modules and records them for boot
without changing provider versions, firewalld policy or kernel selection.

The existing worker helper protected a temporary rootless Podman HTTP
publication on the Rocky bridge. An approved source returned the expected HTTP
body in each IP family. An unrelated source was blocked and the worker drop
counters rose by two in each family. The worker audit passed for IPv4 and
IPv6. The test removed the temporary rules, bridge, container and peers.

This establishes packet filtering on the repaired bridge. The catalogue
currently refuses private Podman publications outside the mgt identity
profile, and the worker authorization model has no verified binding for
Rocky-based private callers. Production requires a managed stage/confirm
rehearsal with the actual mgt proxy and Rocky application-to-application
flows. Keep the current publications protected while preparing that change.
A host-wide source allowlist, public backend ports or container DNS alone
would bypass the current caller restrictions.

| Workflow | Isolated result |
| --- | --- |
| qBittorrent | Hotio 5.2.4 completed two loopback-webseed downloads with no default route. Both files were UID 24103, GID 24000, mode 0664. This tested storage without a VPN. |
| Radarr | Hotio 7.0.1 completed the native Manual Import into the disposable library. Download and library file shared inode 259 and link count 2. |
| Sonarr | Hotio 5.0.0 completed the native episode import into the disposable library. Download and library file shared inode 387 and link count 2. |
| Qui | 1.33.1 ran a manual cross-seed and qBittorrent recheck. Inode 259 reached three links. Native Qui deletion removed only its own torrent and link, returning the count to two. |
| SABnzbd | Hotio 5.1.3 completed a real NZB job using a loopback synthetic NNTP server. The extracted bytes matched and the archive was removed. The resulting file was UID/GID 24104, mode 0664, with effective UID 24106 access of `rw-`. |
| Unpackerr | 1.0.0 extracted a ZIP placed in its active watched directory and removed the archive via configured cleanup. The extracted file belonged to UID 24106. Start watching before presenting the delivery. |
| LinuxServer process | Syncthing indexed the synthetic file owned by UID 24103 using an inherited UID ACL. Its effective UID, GID and only group were 24107. |

The existing qBittorrent contract requires `/dev/net/tun`, `NET_ADMIN`,
`net.ipv4.conf.all.src_valid_mark=1`, and deliberate IPv6 handling. Prepare
one rootful Quadlet for this service with an isolated network namespace and
the minimum capabilities and device access. Keep the application running as
UID 24103 with no privileged mode. The current rootful adapter needs scoped
support for the required namespace sysctls and the exact-dataset startup
guard. The existing rootless capability restrictions stay in force.
An isolated rootful probe with SELinux enforcing had access to TUN and could
create a WireGuard interface with `NET_ADMIN` and the two namespace sysctls.

Before adopting that runtime, obtain an independent PIA rehearsal session.
Do not reuse the live forward lease or import the live download queue. Prove
handshake, VPN egress, port bind and renewal, reachability to the forwarded
port, and blocked application egress and DNS on tunnel failure. Test both IP
families and confirm state and permissions survive a managed restart. Verify
Web UI and integration access via separately protected routes. No live PIA
acceptance was performed during the storage trial.

## Declaration preparation

Retain one canonical catalogue entry per service, including one entry per
existing instance. Keep currently deployed image identities pinned for
cutover. Live Unraid and the catalogue differed for several services,
including qBittorrent, Qui, Unpackerr, Prowlarr, Recyclarr, RomM, Stash,
Blackbox Exporter and worker Alloy. Capture each running image digest at the
final freeze and resolve these differences before rendering Rocky. Preserve
existing Infisical declarations, database names, DNS names, Traefik paths
and published port numbers. Replace Docker overlay aliases with explicit
managed Rocky or mgt endpoints only after proving their protected routes.
Keep NetBox as the source for target identity and addresses. Do not change
the shared `services_storage_host` while Unraid still owns the catalogue
deployments.

Use the following target allocations for declaration review. These are
proposed reservations. Check for UID, GID and subordinate-ID collisions on
Rocky before creating the accounts. Every service has its own primary GID
equal to its UID. Keep container `PUID/PGID` at the tested internal mapping
for rootless Hotio/LSIO images and set both corresponding host IDs through
`deploy.execution.host_id` and the supported `keep-id` mapping. Use
`storage_groups: [skynet-storage-media]` only for a service that needs the
media group. Omit shared binds from managed `paths`, set
`selinux: preserve` and guard the exact dataset from `storage_mount`.
Keep configuration and `/config` paths private per application.

| Targets | Proposed host IDs | Preparation |
| --- | --- | --- |
| Radarr, Sonarr | 24101, 24102 | Rootless. Preserve respective Arr DBs, writable download and library subtrees, and protected web endpoints. |
| qBittorrent | 24103 | Scoped rootful. Keep `/data/torrents`, resume and torrent files, Web UI integration, and VPN controls. |
| SABnzbd, Qui, Unpackerr | 24104, 24105, 24106 | Rootless. Keep existing usenet, torrent and link paths and preserve exact write rights needed by post-processing. |
| Radarr 4K, Sonarr 4K | 24111, 24112 | Rootless. Separate config, database and library paths from the standard instances. |
| Bazarr, Lidarr, Prowlarr, Sportarr, Whisparr | 24113–24117 | Rootless. Reconcile real read/write consumers for subtitles, media and downloads rather than applying full media access to all five. |
| NZBHydra2, Recyclarr, Upbrr | 24118–24120 | Rootless. Keep config private and grant only required Arr, indexer and download integrations. |
| OpenCloud, RomM, Stash | 24121–24123 | Rootless candidates. Reconcile OpenCloud datasets separately, export RomM's anonymous `/romm` Docker volume, preserve its named submounts, and confirm Stash's private storage and existing routes. |
| HAProxy worker, Blackbox Exporter, Alloy worker | Separate review | Verify dependent clients before replacing the worker HAProxy or probe target. Prefer native Alloy for journals, preserve explicit application sources, and export the existing Docker Alloy named state volume with the corresponding component IDs and paths. Reuse existing node monitoring. |

This is a target inventory for review. Canonical deployment declarations
remain on their current placements until the protected application paths
above are supported. The absence of active standalone cross-seed is
intentional. Keep its retained data available for recovery.

## Inode-aware permissions change

Use one mounted `matrix/data` tree and the shared GID 24000 for general
storage collaboration. Keep appdata, personal files and backups in separate
trees with their own ownership and access policies. Enforce SELinux, use the
reviewed shared container context on the required subtrees, and preserve
`fs.protected_hardlinks=1`. Setgid directories and a cooperative umask aid
new writes. Named ACLs on required file owners and writers remain essential
when an application drops supplementary groups or rewrites its file modes.

1. Before changing permissions, quiesce workers and take verified backups and
   a dataset snapshot. Record exact mounts and build a private manifest keyed
   by dataset and `(st_dev, st_ino)`. Record every pathname in each hardlink
   class, link count, UID, GID, mode, numeric ACL and xattrs. Walk each dataset
   without following symlinks and flag unseen link members before any change.
2. Work through bounded subtrees. Establish setgid directory and default ACL
   policy for the writer paths. Change shared files from 99:100 to their
   actual service owner and media group once per inode. Apply only necessary
   named UID ACLs. Compare effective file rights after the ACL mask and verify
   both traversal and parent-directory deletion rights. Keep original
   metadata for files outside the reviewed classes.
3. Verify real application processes after startup. A later `chmod 0644` by
   the owner removed effective write permission in the scratch ACL mask and
   made the link fail again. Prefer application permission settings that
   preserve group-class write where imports need it. SABnzbd demonstrated
   that setgid on a parent does not guarantee the final file GID. Validate
   the actual ACL on extracted files and every required rename path.
4. For rollback, stop writers and verify mounts and original inode identity
   before applying the numeric ACL manifest. Use physical path traversal and
   checked non-symlink paths with `setfacl -P --restore`. Reconcile new and
   renamed paths from the delta journal. In the scratch rehearsal both
   legacy 0644 and 0664 ownership/mode/ACLs were restored without losing the
   original inode, second hardlink or test xattr. Restore labels separately
   from the manifest if a reviewed context change was applied. Returning to
   Unraid after new production writes requires data reconciliation as well
   as restoration of its effective access.

## FireCuda offline promotion

Initial comparison found 57.1 GiB, 26 hardlink groups, 69 overlapping paths,
and 48 metadata differences. The later allocation sample showed 61.6 GiB
referenced on `firecuda/data`, so remeasure after quiescence. Matrix had
about 7.28 TiB of headroom at the later sample. Both production datasets
reported `acltype=posix` and `xattr=sa`. Verify both before copying. A
scratch destination with ACLs disabled rejected `rsync -A`. With POSIX ACLs
enabled, the copy preserved the full hardlink class, bytes, numeric IDs,
mode, ACL, xattr and symlink across two scratch datasets.

1. Stop write-producing services, mover and schedules. Recheck mount identities
   and repeat the collision and complete-link-class inventory from the real
   datasets. Capture source and destination manifests. Stop on unresolved
   bytes, type, ownership, ACL or xattr conflicts, and account for links
   outside the intended scope. Keep OpenCloud outside this operation.
2. Stop serving the merged Unraid user shares before making the staging copy
   visible. Stage approved groups on `matrix/data` in one pass using
   `rsync -aHAX --numeric-ids` without deletion. Verify content, allocated
   capacity, types, numeric metadata and complete hardlink equivalence.
3. For a class with an identical matrix file, select one canonical existing
   inode and add the missing names as links to it. If identical names already
   refer to several separate matrix inodes, resolve the desired topology
   explicitly. For new classes, promote all staged names inside the same
   filesystem. Never use a per-path skip or overwrite policy to resolve a
   hardlink class. Retain FireCuda originals out of app-visible binds until
   production acceptance and explicit cleanup.
4. Recheck namespace visibility, inode counts and hashes before starting
   writers. Point all consumers at the one matrix mount with their existing
   container paths. Resume the same application set on one storage owner.

## Backup and handoff gates

| Scope | Current evidence and required cutover backup |
| --- | --- |
| `matrix/data` and `firecuda/data` | No complete independent copy was verified. The full unverified inventory is about 28.9 TiB on Matrix plus up to 61.6 GiB on FireCuda before deduplication. Determine any verified replicas and subtract covered data. If the remaining gap cannot fit on available independent storage, obtain explicit acceptance for the quantified loss exposure. Same-pool snapshots protect against operating mistakes only. |
| `matrix/opencloud`, `firecuda/opencloud` | Roughly 5.2 GiB and 1.4 MiB referenced respectively. Verify which instance consumes each, and capture both with their paired app metadata in an independent, verified archive. Never merge them as share layers. |
| FireCuda application datasets and Docker volumes | Stop writers and capture complete appdata using numeric IDs, modes, ACLs, xattrs and symlinks. Include qBittorrent resume data, RomM's anonymous data and nested mounts, and the name-to-volume mapping and Alloy state. Verify sample restores off the source pool. |
| `skynet/skynetz1` personal files, backups and migration material | About 3.13 TiB referenced. Existing pve1 and SeedPool archives are on this pool and do not back up the pool itself. Verify independent personal-file coverage and recovery access before handoff. Retain every existing migration archive. |
| PostgreSQL | Existing stopped guest backups cover the earlier migration. Take fresh verified logical backups of the affected DBs on the leader and transfer the completed trees to independent encrypted storage. The configured local backup timer alone does not prove remote coverage. Review application DB consistency with the file archive timestamp. |
| Unraid configuration | Independently archive the boot USB configuration, VM definition, PCI mappings, network and share configuration, external Docker volumes and scheduled jobs. Verify access works without services hosted on the system being moved. |

The latest inventory found zero ZFS snapshots. Before cutover measure
headroom, record topology and pool GUIDs, and create a named snapshot on each
affected writable dataset after quiescence. Retain these and the independent
backups through acceptance. Seed independent backups earlier where safe so
only the final verified delta runs during the outage.

Reserve a provisional **2–4 hour** outage after independent backup seeding
and collision resolution. At a sustained 50–100 MiB/s, the FireCuda copy
alone is roughly 10–22 minutes for 57–62 GiB before checksum verification,
permission work, imports and application waves. This is a planning estimate
and excludes an initial bulk-media backup. Use the final quiesced inventory
and measured transfer times to schedule the window.

Require fresh independent backup receipts for databases, application state,
personal files and host recovery. Only a quantified bulk media backup gap
may proceed with explicit operator acceptance. Require a quiet and verified
handoff, exclusive passthrough, clean Unraid pool
exports, feature-compatible Rocky imports, checked mount identities, and
finished protected application and VPN rehearsals. Do not upgrade pool
features. Establish exports first, then enable downloaders and applications
in dependency order, verifying endpoints and shared inode behavior. Keep
the old Proxmox kernel pin and both the Unraid VM configuration and boot USB
available for rollback. If Rocky has accepted production writes, quiesce
again and account for the new data before returning ownership to Unraid.
