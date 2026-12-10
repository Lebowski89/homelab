# Consolidated Rocky rehearsal and cutover

Rocky VM9100 replaces both mgt VM104 and Unraid VM100 in one maintenance
project. VM100 remains the production storage owner and VM104 continues
running its current infrastructure services during preparation. Rocky
rehearses against `phase1rocky/data`. See [storage preparation](rocky-storage-preparation.md) for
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

The existing identity profile can be selected on a dedicated host by setting
the inventory host flag `service_firewall_local_identity: true`. Its private
publications and scoped provider access require the declared caller and
provider on that same inventory host. The role uses the selected host for
qualified probes. On Rocky, the managed rootful fixture staged and activated
a private publication, audited both IP families, and registered allowed
counter increases in both. An unrelated Podman caller was denied over both
families. The scoped provider transaction and service recreation passed. An
early removal attempt correctly retained policy while the client was still
running. Cleanup subsequently proved absence, withdrew only the fixture
records and retired the rehearsal guard. The existing mgt-to-worker Docker
boundary remains in place until cutover. Traefik, HAProxy, Infisical, and
the migrated application backends will share Rocky, so the accepted
same-host caller and provider contracts cover their private publications.
Verify the remaining cross-host paths on their own merits:

| Path | Intended protection and cutover gate |
| --- | --- |
| Rocky HAProxy to pg95, pg96 and pg97 | Existing PostgreSQL and Patroni paths with the approved Rocky source, PostgreSQL authentication, and the current TLS policy. Verify routing to the actual leader and connection from an authorised application. |
| Physical Plex, Tautulli, Kometa and other retained integrations | Preserve their HTTPS routes and credentials. Where a client actually needs direct private access, prove caller-specific authorization and denial before enabling the route. A host-wide allowlist cannot distinguish workloads sharing a host. |
| Plex media clients | The Rocky native NFS service exports only the intended library subtree read-only to confirmed client addresses. Verify content access as the Plex application UID. |
| DNS, Prometheus, Alloy, backups, management and Molecule | Review listener addresses and the existing native-service, collector and backup ACLs per endpoint. Keep the independent DNS and Proxmox acceptance infrastructure. Update endpoints and trust through their owners. |

Identify the actual endpoints and effective callers from the private
inventory and live service configuration before declaring these paths
accepted. Keep required Swarm workers and the remaining physical Plex host
operational. The current Swarm census showed mgt as the sole manager,
Plex and Unraid as ready workers, and the old `swarm` node down. Replace
Plex's five running Swarm tasks before stopping VM104. Move or cleanly
withdraw Unraid's remaining workloads during the combined cutover.
Use the existing VM104 manager through acceptance when the management-only
option in the handoff checklist passes its gates. Otherwise complete all
Swarm operations before VM104 shuts down. Preserve the repository's Docker,
Compose and Swarm adapters.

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
UID 24103 with no privileged mode. The rootful adapter accepts the two reviewed network sysctls only on a managed rootful bridge and uses the same exact-dataset storage guard. The existing rootless capability restrictions stay in force.
An isolated rootful probe with SELinux enforcing had access to TUN and could
create a WireGuard interface with `NET_ADMIN` and the two namespace sysctls.

The disabled declaration is prepared separately on
`cutover/rocky-qbittorrent`. It retains the running Hotio image digest,
uses the existing Infisical references and reuses the integrated WireGuard
and PIA port forwarding configuration. Rocky's Quadlet generator validated
the candidate in dry-run mode. Use the live VPN checkpoint after the operator
stops the Unraid writer. Before that shutdown, record which torrents were
running or stopped, stop every torrent including seeds, verify that
transfers have ceased, and capture the final torrent and fast-resume state.
Keep all production torrents stopped and integrations quiesced through the
Rocky startup and tunnel-loss checks. Only controlled traffic is used for
acceptance. Restore the recorded selections after the VPN gate passes.

## Declaration preparation

Retain one canonical catalogue entry per service, including one entry per
existing instance. Keep currently deployed image identities pinned for
cutover. Live Unraid and the catalogue differed for several services,
including qBittorrent, Qui, Unpackerr, Prowlarr, Recyclarr, RomM, Stash,
Blackbox Exporter and worker Alloy. Capture each running image digest at the
final freeze and resolve these differences before rendering Rocky. Preserve
existing Infisical declarations, database names, DNS names, Traefik paths
and published port numbers. Replace Docker overlay aliases with explicit
managed Rocky endpoints only after proving their protected routes.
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
remain on their current placements. In the latest read-only census, all
named Unraid application rows above were present. Standalone cross-seed
remained absent. Keep its retained data available for recovery.

### mgt census and data handoff

The read-only census confirmed these live dedicated accounts. Preserve
these IDs where Rocky NSS and subordinate ranges allow. All sampled
accounts had their own primary group and no supplementary groups. Record
the exact live image digest, pinned declaration, bind roots, database
names, private endpoints, ACLs and secret **references** in the private
cutover receipt before preparing each service variant.

| Current role | Active dedicated accounts or services | Durable state and migration dependency |
| --- | --- | --- |
| Proxy, identity and secrets | HAProxy 1011, Traefik 1017, Authelia 1007 and Valkey 1006, Vaultwarden 1018, Infisical 1025 and Valkey 1024 | Retain certificates and ACME state, routing and policies, Vaultwarden attachments and database, and paired Infisical appdata and database recovery points. Prove pg95/96/97 and HAProxy first. |
| Inventory and source control | NetBox 1023, local PostgreSQL 1021 and Valkey 1022, Forgejo 1004 | Back up NetBox's local database independently, alongside its own media and config. Preserve Forgejo repositories, configuration, database and runner scopes. Recover inventory and runner connectivity after their dependencies. |
| Metrics, logs and notifications | Alertmanager 1005, Grafana 1010, Loki 1012, Prometheus 1013, Scraparr 1014, Gotify 1009, native Alloy, rootful alloy-mgt and Node Exporter | Quiesce and migrate coherent Loki and Prometheus state. Keep native journal and application-file collector responsibilities and checkpoints. Inspect duplicate worker collectors and availability probes by actual consumers. Retain working alert routes. |
| Media and utility apps | Seerr 1015, Homepage 1003, Adminer 1001, Wallos 1019, native UniFi | Transfer Seerr's anonymous `/config` volume explicitly. Back up separate application data and integration settings. Verify UniFi clients and adopted device connectivity before handing over its addresses. |
| Native network services | Technitium primary, Keepalived, Tailscale and the resolved/network stack | Export DNS state and record zone authority, cluster status and VIP ownership. Preserve trusted independent SSH and DNS paths until the replacement is accepted. |

Runtime ownership and data mapping still require a per-service review before
any placement changes. Compare live Swarm topology, services and desired
replicas with the census, including scheduled workloads and any stale or
retired definitions. Do not migrate inactive services merely because a
lingering account or a Swarm definition exists.

### Combined capacity and layout

The 24-hour Proxmox samples yielded p95 CPU of 1.15 cores for Unraid and
0.78 for mgt, with individual sampled peaks of 3.71 and 2.34 cores. The
in-guest available-memory sample was 9.82 GiB on Unraid and 2.59 GiB on
mgt. The combined instantaneous in-use estimate was approximately
18.1 GiB; Proxmox accounted for 31.1 GiB at the sum of the two guest p95s,
including guest caches. The three retained PostgreSQL guests accounted
for about 4.04 GiB each at p95. The Proxmox host reported 62.69 GiB RAM and
12.18 GiB available with both sources running, and the 337.12 GiB thin pool
showed 55.47% data use and 2.00% metadata use with 16 GiB VG reserve.

Keep preparation at 4 vCPU and 4 GiB. Plan for **8 vCPU, 32 GiB RAM and an
initial 6 GiB ARC ceiling** after VM100 and VM104's production workloads
are shut down. Include the cost of retaining VM104 as manager if selected. Check
physical CPU topology, remaining guests, real peak memory, swap, ARC
pressure and host reserve at the gate before allocation. Increase ARC
only after measuring production memory. Leave the 860 EVO and kernel pin
in place. Reserve the VM OS volume for its operating system and bounded
journal. Prefer private guarded FireCuda datasets for appdata, container
state and retained monitoring storage. Keep the large media and download
binds on the single `matrix/data` filesystem and separate OpenCloud,
personal and backup storage. Reconcile existing FireCuda data and
application mounts before allocating migration workspace. Avoid staging
large production data on the OS thin pool.

## Retire the physical Plex host's Swarm workloads first

The existing N100 host remains on Ubuntu. The live census found Plex
1.43.5 in standalone Compose, and Kometa 2.5.4, ImageMaid 1.2.2,
Tautulli 2.18.2, HAProxy 3.4-alpine and worker Alloy 1.19.2 in Swarm.
The separate Technitium 15.6.2 recovery container is host-networked and
serves the .54 DNS VIP. The old secondary Swarm task is 0/1. Protect the
running recovery deployment until the DNS-specific gate passes. Preserve
all live digests, including Tautulli and Alloy, which differ from the
catalogue tags. Record the exact live image references and existing
replicas in the private transition receipt.

The configured Ubuntu 24.04 package sources offer Podman 4.9.3. The
managed role requires 5.4.2 or newer. Confirm an approved package source
or an in-place supported Ubuntu release and validate the managed Podman
installation before stopping a workload. Keep the incumbent runtimes and
firewall active until then. The target transitions go directly from each
current runtime to Podman or a native service.

1. **Inventory and stage.** Use `docker node ls` and `docker service ls`
   on mgt and `docker ps --format '{{.Names}} {{.Image}}'` on Plex.
   Inspect only the image, mount, device, restart and port fields needed
   for each service. Verify the image digest in the target runtime before
   stopping the incumbent. Confirm all target account IDs are free and
   preflight each effective service declaration, its ingress policy,
   scheduled work and integration endpoints.
2. **Prepare the Plex data path.** Plex currently binds `/opt/plex` to
   `/config`, `/dev/shm` to `/transcode` and the external Docker volume
   `media_nfs` to `/data/media`. Keep the current Unraid NFS export
   `192.168.80.20:/mnt/user/data/media` and NFS 4.2. Stage a native mount
   for the Quadlet, guarded by an exact source and filesystem check.
   Require the mount and prove a representative file readable as the
   actual Plex UID before activation. Preserve the originals for rollback.
3. **Stage GPU and network access.** The current render node is
   `/dev/dri/renderD128`, owned by root with group 993 and mode 0660.
   Verify the actual render-device path and numeric IDs on each host.
   With the dedicated account, verify the application process still has
   the necessary access after LinuxServer privilege dropping. Treat
   `keep-groups` support and device mapping as prerequisites, then prove
   real decoding and encoding. Preserve the existing nine TCP/UDP
   publications and their IPv4/IPv6, LAN, remote and Tailscale semantics.
   Preserve multicast discovery where clients depend on it.
4. **Switch Plex with single-writer control.** Quiesce Kometa and
   ImageMaid and record their original replicas. Stop Plex through its
   managed Compose configuration and verify the old container is absent
   from the running list. Stream a stopped appdata archive with numeric
   IDs, ACLs, xattrs, symlinks and sparse data to a verified independent
   destination. Activate the prepared Quadlet only after checking the
   archive and the NFS mount. Verify the existing server and library
   identities, exact ports, integrations, transcode tmpfs, application UID
   access and a real transcoding session. Obtain Shield playback and
   off-LAN streaming evidence with the operator. Resume paused
   integrations by the receipt.
5. **Remove Plex's remaining Swarm dependencies in dependency order.**
   Preserve Tautulli's database and web route, the Kometa and ImageMaid
   config, and ImageMaid's existing write scope into Plex state. Switch each
   after its stopped-state backup and absence check. Replace the Plex
   worker Alloy task with a managed collector after reproducing the
   required Plex file sources, paths, privacy filters, labels and positions.
   Settle HAProxy's two published ports by observing actual consumers
   before moving or withdrawing the Plex task. Confirm the remaining
   Kometa, Tautulli and ImageMaid relationships use supported protected
   routes and have no Swarm network dependency.
6. **Keep rollback scoped.** Stop a failed replacement, prove absence and
   confirm the original mount, identities and firewall reachability
   before restarting that one incumbent. Preserve existing Docker
   definitions, volumes and replica counts until acceptance. Reconcile
   post-transition application-state changes before changing the active
   owner again. Only restore a backup where the current data requires it.

The DNS handoff is an independent acceptance gate. Live `.53` is on mgt
and `.54` is on Plex. Both answered TCP and UDP queries and validated the
external DNSSEC probe. The authoritative application zone held serial 103
and 50 records on mgt, Plex and dns03. The peer comparison found equal
resource records with an SOA serial-generation metadata difference.
Plex reported the primary unreachable, while dns03 reported it connected.
The TLSA association matched across all three DNS nodes, and a DANE-EE
probe verified the primary certificate from Plex. The Plex application
still logged heartbeat failures with certificate name and chain errors.
Resolve that management-plane validation asymmetry and prove failover
without touching the currently working DNS listeners. Preserve the
current zone contents and require verified cluster trust before changing
certificates or resynchronising a zone.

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
and 48 metadata differences. The latest allocation sample showed 63.7 GiB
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
| `matrix/data` and `firecuda/data` | No complete independent copy was verified. The full unverified inventory is about 28.9 TiB on Matrix plus up to 63.7 GiB on FireCuda before deduplication. Determine any verified replicas and subtract covered data. If the remaining gap cannot fit on available independent storage, obtain explicit acceptance for the quantified loss exposure. Same-pool snapshots protect against operating mistakes only. |
| `matrix/opencloud`, `firecuda/opencloud` | Roughly 5.2 GiB and 1.4 MiB referenced respectively. Verify which instance consumes each, and capture both with their paired app metadata in an independent, verified archive. Never merge them as share layers. |
| FireCuda application datasets and Docker volumes | Stop writers and capture complete appdata using numeric IDs, modes, ACLs, xattrs and symlinks. Include qBittorrent resume data, RomM's anonymous data and nested mounts, and the name-to-volume mapping and Alloy state. Verify sample restores off the source pool. |
| `skynet/skynetz1` personal files, backups and migration material | About 3.13 TiB referenced. Existing pve1 and SeedPool archives are on this pool and do not back up the pool itself. Verify independent personal-file coverage and recovery access before handoff. Retain every existing migration archive. |
| PostgreSQL | The local timer is enabled on all three nodes. No remote repository is configured, so upload and restore-validation timers are absent as designed. The leader-gated pg95 run produced seed `20261209T211351Z` on Blacktop. The encrypted archive was reread and all 42 dump checksums verified. A PostgreSQL 18 container with no network restored the Vaultwarden dump using `pg_restore --exit-on-error` and verified a representative table; the container and its storage were removed. Keep recurring Restic uploads, isolated validation and the final quiesced backup as separate gates. |
| VM104 and VM100 recovery | Both VM configurations and the Unraid boot USB configuration have encrypted copies on Blacktop. The USB seed was decrypted and all 536 regular members were checked, including disk and array metadata. Retain the private recovery receipt, repeat configuration capture at cutover, and verify independent trusted access, mgt appdata, native service configuration and certificate state. Test recovery while bypassing hosted DNS, inventory, authentication and reverse proxy. |
| mgt data and volumes | Pair application-consistent HA database backups with local appdata, Vaultwarden attachments, Forgejo repos, Infisical key/config inputs, NetBox PostgreSQL and Seerr's anonymous `/config`. Preserve coherent monitoring data and both Alloy instances' configuration and relevant state. Verify sample restores on independent storage. |

The latest inventory found zero ZFS snapshots. Before cutover measure
headroom, record topology and pool GUIDs, and create a named snapshot on each
affected writable dataset after quiescence. Retain these and the independent
backups through acceptance. Seed independent backups earlier where safe so
only the final verified delta runs during the outage.

Reserve a provisional **4–8 hour** combined outage after independently
seeding backups, resolving collisions and validating deployable declarations.
Plan foundational services first to reduce the DNS and authentication
interruption. At 50–100 MiB/s, the 63.7 GiB FireCuda copy alone takes
roughly 11–22 minutes before checksum verification, permission work, and
application startup. This estimate excludes initial independent seeding,
bulk-media backup and any unresolved metadata conflicts. Schedule against
measured final delta, appdata transfer, DNS handoff and restore times.

Require fresh independent database, application state, personal data and
host recovery receipts. Only a quantified bulk-media gap can proceed with
explicit acceptance. Verify the independent PostgreSQL repository identity,
encrypted access, retention and capacity. Follow the
[managed PostgreSQL backup procedure](postgresql-logical-backups.md) for
the remote setup, manual upload and isolated restore-validation operation.
Proceed only with a recent successful upload and independent sampled
restore, then refresh the backup with writers quiesced. Keep the original
Proxmox kernel pin, 840 EVO and both VM configurations and disks, and the
Unraid boot USB. No pool feature upgrade is part of this procedure.

## Operator cutover checklist

Run these steps in order during the approved window. Keep a private receipt
with the reviewed source and target revisions, command output, checksums
and acceptance decisions. A failed gate stops the handoff at its preceding
rollback checkpoint.

1. **Before the outage.** Confirm the exact Rocky, mgt and Unraid VM
   identities on pve1 with `qm config 9100`, `qm config 104` and `qm config 100`.
   Export the three configurations
   to independent storage. Record controllers and their PCI/USB mappings,
   pool GUIDs and expected vdev WWNs, approved service pins and volume
   identities. Record current Swarm replica counts, standalone container
   restart policies, mover and user-script schedules, DNS records and TTLs,
   rendered Traefik routes, and Plex's live remote export, mount contract
   and mount options. Require the completed physical Plex runtime migration
   and absence of every Plex Swarm dependency before stopping mgt. Confirm final deployable catalogue placements, pinned
   images, service identities and validated renderings. Resolve the DNS
   synchronisation discrepancy by comparing authoritative zones, serials
   and current VIP owners. The current read-only sample found mgt owning
   192.168.80.53 and both VIPs answering TCP and UDP from mgt and dns03.
   dns03 held neither VIP at that check. Identify the current .54 owner,
   confirm the expected independent DNS hosts and reconcile the secondary
   Swarm definition (0/1 at observation) with the actual active resolver.
   Confirm which retained resolver can serve the LAN during handover. Verify independent SSH with pinned keys, static
   addresses, private offline inventory and encrypted bootstrap inputs
   without relying on Infisical, NetBox or Traefik.
   Reserve and verify an independent encrypted backup destination for the
   application state, personal data and the approved portion of the bulk
   library. Verify restores before relying on those receipts. Account for
   any gap explicitly before setting the outage time.
2. **Freeze and take final backups.** Drain Forgejo and infrastructure
   jobs. Quiesce the download integrations, record the running and stopped
   torrent selections on Unraid, and stop every qBittorrent torrent, including
   seeds. Verify that all torrents are stopped and that upload and download
   transfers have ceased before stopping qBittorrent. Stop the remaining mgt
   and Unraid writers, mover, schedules and clients with write access.
   Record runtime state and confirm no remaining app, SMB or
   NFS writer has the affected datasets open. Start the existing
   `postgres-logical-backup.service` through the PostgreSQL owner workflow
   and identify the successful leader's newly completed tree. Verify
   `SUCCESS` and `sha256sum --strict -c SHA256SUMS` within it. Copy the
   completed tree to the approved independent encrypted destination and
   check it there. Export appdata with numeric IDs, ACLs, xattrs, sparse
   files and symlinks. Include the stopped qBittorrent configuration,
   `BT_backup` fast-resume state, WireGuard state and volume contents,
   and a consistent Vaultwarden
   database plus its separate attachments and configuration. Resolve RomM's
   anonymous `/romm` volume and all nested mounts from the actual container.
   Record Alloy's volume and component checkpoint paths. Include OpenCloud's
   two datasets and paired metadata, personal files and the Unraid boot USB
   configuration. Freeze and back up mgt database and appdata pairs and
   record checkpoints for monitoring stores. Verify the fresh copies and
   representative restores outside the source. Keep writers quiesced after
   this checkpoint.
3. **Snapshot and inventory.** Use `zfs list -o name,mountpoint,used,available`
   and `zpool status -gLP` to compare the mounted datasets and vdevs with the
   receipt. Create a named pre-cutover snapshot of every reviewed writable
   dataset. Record the snapshot GUIDs and the final FireCuda source and
   Matrix destination inventories. Include all links, types, hashes at
   collisions, numeric IDs, modes, ACLs and xattrs. Inventory again if the
   freeze fails. Resolve content or topology conflicts before promotion.
4. **Handoff.** Verify that independent DNS and trusted management work
   without the production services on VM104. While its existing Swarm
   manager is available, record the services, replica counts, placements,
   restart policies, network definitions and secure config and secret
   recovery references. Stop and disable every migrating standalone and
   native writer. Through the managed Swarm lifecycle, set migrating
   replicated services to zero and withdraw global placements. Verify zero
   eligible tasks and no running incumbent across the cluster, including
   on worker rejoin. Preserve the recorded deployment inputs for rollback.

   Prefer retaining VM104 in management-only mode through acceptance
   when the measured Proxmox reserve can accommodate it and the reviewed
   Rocky allocation. Keep VM104 as the only active manager with quorum
   and preserve trusted access on an independent management address.
   Verify management and Swarm reachability on that address, including
   any dependence on the address originally advertised by the manager,
   before transferring any production address. Disable VM104 application
   units, timers, VIP ownership and conflicting application listeners.
   Confirm the remaining connectivity serves management only and repeat
   the zero-task check before admitting Rocky writers.

   If reserve, quorum or address ownership makes that arrangement
   unsuitable, finish all managed Swarm withdrawals and cluster cleanup
   while VM104 is available. Verify the recorded definitions, network
   metadata and independent access to the original config and secret
   material can rebuild the original workloads for rollback. Confirm all
   retained nodes have left cleanly and no production task or consumer
   depends on Swarm. Then stop VM104. If returning to the source hosts
   after early cleanup, follow the [full combined rollback](#full-combined-rollback)
   to reconstruct the cluster before resuming its workloads.

   Stop file exports and shares cleanly. Export
   each reviewed pool by name with `zpool export POOL` while Unraid
   exclusively owns the controllers. Verify the
   exports completed without force and that the device lists match. Shut
   down VM100. On pve1, transfer only the reviewed controller mappings to
   the stopped VM9100. Keep VM100's configuration and boot USB for rollback.
   Recheck the host memory reserve after VM100 stops, accounting for VM104
   if it remains in management-only mode. Set
   the reviewed Rocky CPU and memory allocation, then confirm controller
   exclusivity and unchanged vdev WWNs before booting Rocky with the
   mappings. Discover pools using `zpool import -d /dev/disk/by-id`.
   Import each recorded GUID without mounting first, using
   `zpool import -N -d /dev/disk/by-id POOL_GUID`. Stop on a dirty export,
   ambiguous device, incompatible feature, or degraded pool. Perform no
   feature upgrades. Mount only the reviewed datasets and verify paths,
   ZFS identities, health and mounted mode before continuing.
5. **Consolidate and establish permissions.** Use the offline promotion
   procedure above. Leave FireCuda originals outside active application
   paths. Reconcile the OpenCloud datasets and application metadata
   separately, with explicit mounts for both sources. Apply the
   inode-aware ownership and ACL plan one reviewed subtree at a time.
   Compare each batch to the numeric manifest. Confirm the actual
   application identities, ACL masks, labels and ability to access the
   required directories. Keep the protected hardlink and SELinux settings.
6. **Bootstrap Rocky without the old controller.** After the writer and
   final backup gate, stop the original services that own the identities
   being moved, including Keepalived before any IP or VIP handover. Keep
   verified independent DNS and management running. Transfer a service
   address only after proving the old owner released it. Use the private
   inventory and verified certificates/SSH keys to establish storage guards
   and host firewall. Verify HAProxy can reach the current PostgreSQL HA
   leader with the intended authentication. Establish native DNS and
   Keepalived against the reviewed zone state, testing both VIPs without
   forcing synchronization. Restore Infisical's paired appdata and local
   Redis/bootstrap inputs using the
   [offline Infisical workflow](cheat_sheets/workstation-setup.md#infisical-recovery-when-netbox-is-unavailable). Verify
   authorised secret retrieval before allowing dependent deployments.
   Establish Traefik certificates and the approved routes, Authelia and
   NetBox. Verify equivalent identity and access through the normal HTTPS
   paths. Restore Forgejo once its dependencies and data are accepted.
   Keep parallel ingress addresses or VIP owners from conflicting.
7. **Native NFS and Plex.** Establish restricted read-only exports with
   exact dataset mount guards. With Plex stopped, stage a separate native
   mount using the reviewed Rocky export and verify it as the Plex
   application UID. Switch the reviewed source in the managed mount and
   preserve the container bind at `/data/media`. Confirm sample
   library contents before restarting, so Plex cannot scan an empty library.
   Retain the Unraid export configuration and old volume metadata for rollback.
8. **qBittorrent checkpoint.** With the Unraid instance stopped, start the
   rootful Hotio Quadlet with the verified stopped torrent state and
   existing PIA references. Keep dependent integrations stopped and
   automatic resumption disabled. Confirm every production torrent stays
   stopped. Use controlled non-production traffic to check the WireGuard
   handshake and egress and to verify that the renewed PIA forward belongs
   to this session and is externally reachable. Interrupt the tunnel and
   verify that IPv4, IPv6 and DNS traffic cannot leak outside it. Recover
   the tunnel and perform one managed restart. Verify forwarding returns,
   every production torrent remains stopped, and the resume data,
   non-root UID/GID and shared permissions are intact. After acceptance,
   deliberately restore only the previously running torrents from the
   receipt and leave previously stopped torrents stopped. If a probe fails,
   keep every production torrent stopped, stop the Rocky qBittorrent unit,
   and verify its writer and VPN forwarding state are gone. If returning
   to Unraid, complete the [full combined rollback](#full-combined-rollback)
   to return exclusive storage ownership and restore the original
   protected VPN route before resuming transfers.
9. **Application waves.** Start the downloaders first after the VPN gate,
   then the Arr applications, subtitle and post-processing tools, Qui and
   the other download integrations. Start OpenCloud, RomM and Stash only
   after checking each appdata/volume mapping and protected provider path.
   Verify each current data-backed app identity and health before promoting
   its DNS or Traefik route. Validate one real import and streaming path
   on production storage during acceptance. Confirm both IP families,
   active protection, database access, logs and metrics, and that scheduled
   jobs only run on their intended owner. Validate external integrations,
   monitoring delivery, alerting, backup timers and a fresh successful
   independent backup. Re-enable frozen writers and jobs by the receipt.
10. **Closeout or rollback.** Record pool and application health, backup
    locations and restoration receipts, timestamps, active export paths
    and remaining intentional gaps. Preserve the original VM100 and VM104
    configurations and disks, boot USB, FireCuda originals and snapshots
    through acceptance. If acceptance fails and the operator chooses to
    return to the source hosts, use the [full combined rollback](#full-combined-rollback).
    Once Rocky acceptance and independent recovery pass, use VM104's retained
    manager to confirm the final service, secret and network inventory
    and retire the cluster through its managed lifecycle, then shut down
    VM104. If Swarm was cleaned up before shutdown, verify the recorded
    closeout evidence and keep VM104 offline. Preserve both source VMs
    for rollback and keep zero migrating Swarm tasks until retirement.

### Full combined rollback

1. Keep all production torrents stopped and integrations quiesced.
   Stop all Rocky writers and verify they are absent. If Rocky accepted
   writes, record and reconcile database, application and filesystem
   changes for the original runtimes. Carry forward torrent state only
   after verifying its compatibility with the original image.
2. Reverse ownership, ACL and SELinux label changes using the saved
   inode receipts. Restore the intended application and DNS state,
   release Rocky's production addresses and VIPs, and cleanly export
   the ZFS pools. Stop VM9100 and return the exact exclusive controller
   mappings to VM100. Start the original hosts with application
   writers and schedules still disabled. Verify the original pool
   GUIDs, vdevs, mountpoints, permissions and application state before
   allowing either host to write.
3. Restore the original Swarm manager on VM104 and verify quorum and
   membership if the cluster was retained. If it was retired early,
   reconstruct it on VM104 through the managed `docker_swarm_init`
   operation. Rejoin the required workers with `docker_swarm_join`
   and restore the recorded node labels. Use `docker_swarm_network`
   and each network's existing managed declaration to recreate the
   recorded networks. Restore config and secret material from the
   verified private recovery references, then use the existing
   managed Docker/Swarm deploy operations with the recorded stack
   definitions. Stage replicated stacks at zero replicas and keep
   global placements withdrawn until their dependencies are ready.
4. Verify storage, database and provider dependencies, external
   routes, and caller-specific firewall access before activating
   workloads. Restore the recorded placements and replica counts
   in dependency order. Start Unraid qBittorrent with every torrent
   stopped. Verify the original protected VPN route, tunnel and
   forwarding before restoring only the previously running torrents
   from the receipt. Leave previously stopped torrents stopped.
   Resume dependent integrations and the recorded schedules after
   their dependencies pass acceptance. Keep one active owner of
   each production state, pool and IP address throughout rollback.
