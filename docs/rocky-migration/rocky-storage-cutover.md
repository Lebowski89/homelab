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
operational. The 16 December census showed mgt as the sole manager and
Unraid as the active worker. The retired Plex node was down and drained,
and the old `swarm` node was down. Plex runs on Fedora through its native
read-only NFS mount. Move or cleanly withdraw Unraid's remaining workloads
during the combined cutover.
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
UID 24133 with no privileged mode. The rootful adapter accepts the two reviewed network sysctls only on a managed rootful bridge and uses the same exact-dataset storage guard. The existing rootless capability restrictions stay in force.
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

### Authenticated route acceptance

After each provider starts on Rocky, establish health and current backend
ownership before admitting its declared callers. Record the effective
placements and use managed access checks from the actual workload
identities. For PostgreSQL, prove a TLS connection via Rocky HAProxy
using each service's existing credential reference and expected database,
and run a read-only identity query. For Traefik, require the correct TLS
name, intended authentication and expected backend from an authenticated
client. Verify anonymous access and an unrelated service remain denied
where required. Include both IP families for policies that publish both.
For Upbrr, verify the TCP peer reported behind the restored Rocky
Traefik route and test header handling with the authoritative backend.
Keep the legacy proxy allowlist until that peer is measured. Configure
only the verified peer or dedicated proxy subnet and verify the provider
firewall still denies unrelated sources.
Use the accepted provider and firewall mechanisms, keeping origins,
schema and assets in place. Supply credentials by the existing managed
secret files or authenticated clients. Keep connection strings, response
bodies carrying sensitive data, and token values out of the receipt.

## Declaration preparation

Retain one canonical catalogue entry per service, including one entry per
existing instance. Keep currently deployed image identities pinned for
cutover; the accepted live pins are recorded in
[Rocky runtime images](rocky-runtime-images.md). Live Unraid and the catalogue differed for several services,
including qBittorrent, Qui, Unpackerr, Prowlarr, Recyclarr, RomM, Stash,
Blackbox Exporter and worker Alloy. Capture each running image digest at the
final freeze and resolve these differences before rendering Rocky. Preserve
existing Infisical declarations, database names, DNS names, Traefik paths
and published port numbers. Replace Docker overlay aliases with explicit
managed Rocky endpoints only after proving their protected routes.
See [Rocky PostgreSQL provider reconciliation](rocky-postgresql-provider.md)
for the managed provider and caller declarations, and
[Rocky firewall reconciliation](rocky-firewall-reconciliation.md) for the
supported Traefik ingress, PostgreSQL backend egress, bootstrap guard
equivalence and staged custom-guard retirement plan. See
[Rocky DNS reconciliation](rocky-dns-reconciliation.md) for native
Technitium/Keepalived alignment, operator-managed DNS/cluster firewalld policy,
certificate preservation and recovery checks. See
[Rocky NetBox and OpenTofu reconciliation plan](rocky-netbox-opentofu-reconciliation.md)
for the read-only provider drift comparison and required authorization boundary.

The accepted Rocky application declarations are now canonical under
`ansible/group_vars/all/services/`; the former
`ansible/cutover/rocky/services/` staging copies are retired. The promotion
replaced the 18 Docker/Swarm declarations with their accepted Rocky Podman
definitions while preserving live image digests, identities, UID/GID
assignments, data paths, secrets, database names, published port numbers
and private endpoint restrictions. Retain the original Git revision for
rollback. From the repository root, use the workstation Ansible environment
to inspect a canonical definition with the same catalogue filter as the
playbook. This preview reads metadata locally and performs no dispatch.

```bash
python - ansible/group_vars/all/services/qui.yml <<'PYTHON'
import json
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path("ansible/filter_plugins").resolve()))
from service_catalog import service_catalog_effective

candidate = yaml.safe_load(Path(sys.argv[1]).read_text())
for entry in service_catalog_effective(candidate, "rocky", {"all": ["rocky"]}):
    assert entry["enabled"] is True
    assert entry["runtime"] == "podman"
    assert entry["resolved_hosts"] == ["rocky"]
    print(json.dumps({key: entry.get(key) for key in ("name", "target", "enabled", "runtime", "resolved_hosts")}))
PYTHON
```

Keep NetBox as the source for target identity and addresses. Active
application storage placement follows the Rocky controller through
`services_storage_host`; keep the retained legacy worker identity
(`services_legacy_worker_host`) separate for supported legacy HAProxy and
firewall rollback/removal operations until source retirement.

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
| Radarr, Sonarr | 24131, 24132 | Rootless. Preserve respective Arr DBs, writable download and library subtrees, and protected web endpoints. |
| qBittorrent | 24133 | Scoped rootful. Keep `/data/torrents`, resume and torrent files, Web UI integration, and VPN controls. |
| SABnzbd, Qui, Unpackerr | 24134, 24135, 24136 | Rootless. Keep existing usenet, torrent and link paths and preserve exact write rights needed by post-processing. |
| Radarr 4K, Sonarr 4K | 24111, 24112 | Rootless. Separate config, database and library paths from the standard instances. |
| Bazarr, Lidarr, Prowlarr, Sportarr, Whisparr | 24113–24117 | Rootless. Reconcile real read/write consumers for subtitles, media and downloads rather than applying full media access to all five. |
| NZBHydra2, Recyclarr, Upbrr | 24118–24120 | Rootless. Keep config private and grant only required Arr, indexer and download integrations. |
| OpenCloud, RomM, Stash | 24121–24123 | Rootless. Reconcile OpenCloud datasets separately, export RomM's anonymous `/romm` Docker volume, preserve its named submounts, and confirm Stash's private storage and existing routes. |
| HAProxy worker, Blackbox Exporter, Alloy worker | Separate review | Verify dependent clients before replacing the worker HAProxy or probe target. Prefer native Alloy for journals, preserve explicit application sources, and export the existing Docker Alloy named state volume with the corresponding component IDs and paths. Reuse existing node monitoring. |

The 18 December NSS check found the scratch accounts still occupying
24101–24106 and the scratch HAProxy account occupying 1001. The production
download and Arr declarations now use the free 24131–24136 UID/GID block.
Keep the scratch accounts isolated. For the first Adminer restore record
the assigned managed account IDs and restrict any resulting ownership
change to its reviewed private path. The existing media group remains
GID 24000. The sampled Rocky subordinate UID and GID ranges were paired,
nonoverlapping 65,536-ID allocations through 1,179,647. Have the normal
Podman account allocator issue and verify future ranges. Recheck NSS
and subordinate ranges before provisioning and apply production ACLs
from the final ID receipt, keeping the rehearsal receipts historical.

This is a target inventory for review. The live catalogue remains on the
current placements. Arrs, Qui and OpenCloud were removed ahead of the
completed Mover pass. The 17 December scoped retries cleared the retained
Qui and OpenCloud firewall ownership without changing their appdata.
Keep these workloads offline through preparation. The Unraid qBittorrent
task remains running with torrents stopped until its cutover checkpoint.
The 17 December follow-up `docker ps` additionally listed only Blackbox
Exporter, worker HAProxy and worker Alloy. Keep other withdrawn
applications offline. Obtain the approved activation list and compare it
with the freeze receipt before bringing their Rocky replacements online.
Standalone cross-seed remains absent. Keep its retained data available
for recovery.

The 18 accepted Rocky application instances are promoted in the canonical
catalogue with their accepted Rocky placements and live image pins. Keep
the source VMs and their private recovery copies through rollback approval.
Reuse the mgt catalogue definitions on Rocky by changing the controller
inventory placement only during the approved handoff. Preserve target
names, service accounts, native service state and the existing endpoints.
Confirm each digest against the freeze receipt before activation.

At cutover, set Rocky's NetBox `container_host_data_root` to
`/mnt/matrix/data` and `container_host_appdata_root` to
`/mnt/firecuda/appdata`. Keep downloads, cross-seeds and the library on
`matrix/data`. The December 19 inventory found `appdata` directly under
the `firecuda` dataset mounted at `/mnt/firecuda`. Keep this layout and
restore each application's private appdata there. The catalogue derives
host-side paths from inventory, so container-side mount destinations stay
the same. Review any remaining literal host paths before activation.

After import, confirm `findmnt -rn -T /mnt/firecuda/appdata -o TARGET,SOURCE,FSTYPE`
returns `/mnt/firecuda firecuda zfs`. Reconcile a different result before
preparing any application directories. Configure the private Rocky
cutover inventory with the verified backing mount for the application
directory and both Podman stores.

```yaml
podman_services_rootless_home_root: /mnt/firecuda/appdata/podman/users
podman_services_host_zfs_paths:
  - {dataset: firecuda, mountpoint: /mnt/firecuda, path: /mnt/firecuda/appdata}
  - {dataset: firecuda, mountpoint: /mnt/firecuda, path: /mnt/firecuda/appdata/podman/rootful}
  - {dataset: firecuda, mountpoint: /mnt/firecuda, path: /mnt/firecuda/appdata/podman/users}
```

Use the base Quadlet guards and the pool-root support from
[PR #777](https://github.com/Lebowski89/homelab/pull/777). Verify that
the same inventory root is guarded during preparation and runtime.
Check a missing or incorrect mount before starting any Rocky production
workload. Check for symlinks or nested mounts at application bind and
managed file paths before preparing them.

Set the rootful Podman graphroot to the reviewed FireCuda path. After
the exact dataset is mounted and the updated guard is present, check each
store path with `skynet-require-zfs firecuda /mnt/firecuda PATH --prepare`
before creating it. Prepare only the reviewed rootful graphroot and shared
parent of the dedicated rootless homes. The startup guard requires those
directories to exist on FireCuda. Preserve existing account homes where
already provisioned by moving and binding their exact directories if
necessary. Never relabel unrelated FireCuda or personal storage. The Podman role checks the declared paths before
preparing files, accounts or container state, and the generated system
and user units repeat the check before startup, including before Quadlet
network and volume creation can open Podman storage. The Matrix and OpenCloud
guards still check their service-specific mounts. Confirm actual Podman
graphroots for both stores and verify a missing-mount refusal before
activating workloads.

Blackbox Exporter preserves the ICMP probe capability using a rootful
Quadlet with an unprivileged container user and a protected Prometheus
publication. Qualify the actual ICMP and HTTP/DNS probes during cutover.
Retire the worker HAProxy and Alloy services only after their consumers
use the accepted replacement endpoint and collector, and identified
retained volume state is recovered. Introduce no new worker placements.

Bazarr, NZBHydra2 and RomM use the existing application preparation
handlers in the selected rootless account. Test the first managed update
against restored appdata before enabling their production integrations.
For RomM retain the anonymous `/romm` metadata and preserve its nested
mounts. When no container record identifies the original, use the private
recovery receipt. Read-only inspection found nine matching detached
volumes. They contain the same four empty mount directories with identical
numeric metadata. Both independent repositories preserve all nine.
Reconfirm the directory-only layout while the source is frozen. Use the
verified layout for the private bind and restore appdata and nested mounts
separately. Preserve the original volumes for rollback. Verify the retained
`/mnt/matrix/data/games/romm/igir-romm.sh` against the managed
`files/romm/igir-romm.sh` source. Deliver it separately through the
storage owner if necessary, outside the rootless configuration scope.

OpenCloud uses its pinned image's server command and retains its existing
authentication, secret references and config and app paths. The former
Unraid source was the share path `/mnt/user/opencloud/data`. The
`matrix/opencloud` and `firecuda/opencloud` datasets both have a populated
`data` directory. Record the original mount mapping and the recovered
configuration's data-root mapping using saved deployment metadata.
Capture both dataset trees with their paired app configuration and
verify in an isolated restore which underlying source or combination
reproduces the former view. Verify representative file opens through the
restored application. Stop if paths overlap or the verified combined view
fails to account for the old view. Preserve both original datasets. The
accepted canonical declaration records the verified `matrix/opencloud`
dataset and `/mnt/matrix/opencloud` mountpoint explicitly. Keep OpenCloud
disabled until the restored application can open files.
The isolated December 19 restore found files unique to each dataset and
no overlapping file paths. It reproduced the combined view under the
dedicated Fedora restore workspace. Use Matrix as the candidate backing
dataset, with a reviewed one-time copy of the FireCuda-only entries
after the final stopped-state comparison. Retain the original FireCuda
dataset and record every promoted path for rollback. Check application
identity and data access in isolation before finalising the placement.
[OpenCloud 7.5.0 Dockerfile](https://github.com/opencloud-eu/opencloud/blob/v7.5.0/Dockerfile)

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

VM9100's operating system, EFI and cloud-init disks already reside on
`local-lvm` on the ext4-backed Samsung 860 EVO installation. The Phase 2
input matches that storage. The 17 December refresh-only and normal
OpenTofu plans reported the saved stopped state versus the running guest.
The normal plan proposed no infrastructure changes. The read-only plans
used a private copy of the authoritative state and the verified Proxmox
CA. Keep the 8 GiB rehearsal disk attached through preparation.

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

## Prepare the physical Plex hosts on Fedora

Use conventional Fedora Server on both the current Intel N100 and the future
Ryzen 5600 / Arc B570 Plex and Frigate host. Rocky Linux 10 remains the
consolidated VM9100 platform. Finish the [N100 Fedora handover](../plex-fedora-cutover.md)
before retiring VM104 and VM100. Keep the current Swarm manager and storage
worker until the combined cutover has passed its acceptance gates.

## Inode-aware permissions change

Use one mounted `matrix/data` tree and the shared GID 24000 for general
storage collaboration. Keep appdata, personal files and backups in separate
trees with their own ownership and access policies. Enforce SELinux, use the
reviewed shared container context on the required subtrees, and preserve
`fs.protected_hardlinks=1`. Setgid directories and a cooperative umask aid
new writes. Named ACLs on required file owners and writers remain essential
when an application drops supplementary groups or rewrites its file modes.

1. Quiesce workers and verify independent recovery for the scoped application
   state. For the approved Matrix permission changes, take and retain a
   named local snapshot of `matrix/data` and a private numeric metadata
   manifest of the reviewed media paths. Comprehensive media backup is
   deferred. Record the exact mount and key the manifest by dataset and
   `(st_dev, st_ino)`. Record every pathname in each affected hardlink class,
   link count, UID, GID, mode, numeric ACL and xattrs. Keep a verified copy
   of the manifest off the pool. Traverse only reviewed paths without
   following symlinks, and stop on unseen link members. Exclude skynetz1
   from snapshots, metadata collection and permission changes.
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

## FireCuda residual verification

After Mover completed on 17 December, FireCuda showed 17.58 GB of dataset
usage. The `firecuda/data` dataset referenced 4.47 MB, down from 604.8 GiB
before the move. `matrix/data` referenced 29.45 TiB with 6.74 TiB
available. All sampled torrent, usenet and media roots on Matrix shared
one filesystem. Six torrent-to-library pairs in movies, TV and music
matched device and inode, with link counts of two or four. This is a
representative sample. It leaves full namespace, collision and link-class
verification for the final freeze.

Both production datasets report `acltype=posix` and `xattr=sa`. The
accepted scratch copy with POSIX ACLs preserved full hardlink classes,
bytes, numeric IDs, modes, ACLs, xattrs and symlinks. Recheck properties
and exact mount identities before copying any residual paths.

1. Stop write-producing services, mover and schedules. Recheck mount
   identities. Enumerate the residual FireCuda paths and complete link
   classes and check only their corresponding Matrix destinations.
   Account for every source link. Stop on unexplained links or unresolved
   content, type, ownership, ACL or xattr conflicts. Keep OpenCloud
   outside this operation.
2. Stop serving the merged Unraid user shares before making the staging copy
   visible. If the final manifests identify residual paths requiring
   promotion, stage approved groups on `matrix/data` in one pass using
   `rsync -aHAX --numeric-ids` without deletion. Verify content, allocated
   capacity, types, numeric metadata and complete hardlink equivalence.
   Skip the copy when the reviewed manifests show no remaining data to promote.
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
| `matrix/data` and `firecuda/data` | Independent media coverage is incomplete and comprehensive backup is deferred. Verify the FireCuda residual and Matrix hardlink topology before switching the consumers. |
| `matrix/opencloud`, `firecuda/opencloud` | Roughly 5.2 GiB and 1.4 MiB referenced respectively. Capture both with the application configuration in an independent, verified archive. Use the approved one-time promotion to Matrix to recover the combined former view. |
| FireCuda application datasets and Docker volumes | Stop writers and capture complete appdata using numeric IDs, modes, ACLs, xattrs and symlinks. Include qBittorrent resume data, RomM's anonymous data and nested mounts, and the name-to-volume mapping and Alloy state. Verify sample restores off the source pool. |
| `skynet/skynetz1` and existing archives | Keep the data and its metadata intact. Permit only pool ownership transfer and restoring existing access. Exclude the dataset from file-level inventory, backup seeding, ownership changes, relabelling and cleanup. Comprehensive independent personal-data coverage is deferred. |
| PostgreSQL | Preserve the local timers. The managed remote uploader is commissioned against Fedora's separate repository, with scheduled validation and maintenance on pg95. The isolated managed validator restored all 42 databases from a fresh pg95 snapshot. An independently encrypted Blacktop copy and standalone Vaultwarden restore provide additional recovery evidence. Refresh and verify the final logical backup after freezing the source writers. |
| VM104 and VM100 recovery | Both VM configurations and the Unraid boot USB configuration have encrypted copies on Blacktop. The USB seed was decrypted and all 536 regular members were checked, including disk and array metadata. Retain the private recovery receipt, repeat configuration capture at cutover, and verify independent trusted access, mgt appdata, native service configuration and certificate state. Test recovery while bypassing hosted DNS, inventory, authentication and reverse proxy. |
| mgt data and volumes | Pair application-consistent HA database backups with local appdata, Vaultwarden attachments, Forgejo repos, Infisical key/config inputs, NetBox PostgreSQL and Seerr's anonymous `/config`. Preserve coherent monitoring data and both Alloy instances' configuration and relevant state. Verify sample restores on independent storage. |

### Independent application recovery capacity

The observed application and OpenCloud planning baseline is about 38.1 GiB
before separately enumerated native configuration, actual named and
anonymous volumes, growth and repository overhead. Exclude reproducible
images, the Docker image store and explicitly reviewed runtime caches.
The existing PostgreSQL complete dump set measured 332 MB. Allow about
11.3 GB across 34 slots before deduplication, overhead and growth.

Fedora has a 100 GiB Rocky primary filesystem at
`/srv/restic-rocky-primary`, a separate 64 GiB restore filesystem at
`/var/lib/app-state-backup/rocky-apps`, and a 20 GiB PostgreSQL filesystem
at `/srv/restic-postgres`. Each is backed by its own XFS logical volume.
The allocations left 226.35 GiB free in the VG for Fedora's capture
snapshots and reserve. Verify exact mount identities before writing to
the repositories or opening a restore workspace.

Budget 64 GiB for the protected Rocky repository on Blacktop. Check its
available filesystem space alongside the existing Fedora backup stream
and normal operating reserve. Measure the complete source seeds and
retained change rate before enabling retention. Keep the existing
14 daily, 8 weekly and 12 monthly retention and 36-hour freshness target.
See [Restic commissioning and endpoint handover](../application-state-backups.md)
and the [Rocky Gate 0 backup and boot bootstrap runbook](rocky-gate0-preparation.md)
for commissioning order, receiver failure handling and boot-readiness checks.

Require remote PostgreSQL upload and isolated restore validation, and
independent restores of representative application and native state.
Refresh those recovery points after freezing application writers. Keep
all existing archives. Take named cutover snapshots of reviewed
affected application datasets and `matrix/data` for reviewed media
permission changes. Record pool GUIDs and topology for all
pools and use only dataset-level metadata for the protected personal
storage.

Retain a provisional **4–8 hour** combined outage after independently
seeding backups and validating deployable declarations. The 4.47 MB measured
in `firecuda/data` takes under one second of payload transfer at 50–100 MiB/s.
Allow for inventory, metadata checks and any residual promotion. The remaining
window covers final backup verification, controller handover, inode-aware
permissions, DNS and appdata restoration, application acceptance and rollback
reserve. It excludes initial independent seeding and bulk-media backup.
Schedule against measured final deltas and restore times.

Require fresh independent database, application state and host recovery
receipts. Comprehensive Matrix media and skynetz1 personal-data backups
are deferred under the operator's accepted scope. Verify PostgreSQL
repository identity, encrypted access, retention and capacity. Follow
the [managed PostgreSQL backup procedure](../postgresql-logical-backups.md)
for remote upload and isolated restore validation. Verify a recent
successful independent restore, then refresh the backup with writers
quiesced. Keep the original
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
   and current VIP owners. On 16 December, mgt owned 192.168.80.53 and
   Fedora owned 192.168.80.54. Rocky received TCP and UDP answers from
   both and from dns03. Verify live ownership and fallback again.
   Patroni identified pg95 as primary and both other nodes as replicas.
   Prove Rocky HAProxy routing, TLS and an authenticated application path
   before admitting dependent workloads. Verify independent SSH with pinned
   keys, static addresses, private offline inventory and encrypted bootstrap
   inputs without relying on Infisical, NetBox or Traefik.
   Reserve and verify an independent encrypted backup destination for the
   scoped application, database and host state. Verify restores before
   relying on those receipts. Keep Matrix media and protected skynetz1
   out of the independent backup scope for this outage.
2. **Freeze and take final backups.** Drain Forgejo and infrastructure
   jobs. Confirm Arrs, Qui and OpenCloud are still stopped. Quiesce the
   remaining download integrations and preserve the pre-freeze running and
   stopped torrent selection receipt. If the earlier selection was not
   recorded, keep all torrents stopped and agree the intended resume list
   before activating transfers. Confirm every qBittorrent torrent, including
   seeds, remains stopped and both transfer directions have ceased.
   Stop the qBittorrent task only at this checkpoint. Stop the remaining mgt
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
   database plus its separate attachments and configuration. Check RomM's
   anonymous `/romm` layout against the verified volume receipt. Confirm all
   separate nested mounts and refresh the recovery copies after the freeze.
   Record Alloy's volume and component checkpoint paths. Include OpenCloud's
   two datasets and paired metadata, and the Unraid boot USB
   configuration. Freeze and back up mgt database and appdata pairs and
   record checkpoints for monitoring stores. Verify the fresh copies and
   representative restores outside the source. Keep writers quiesced after
   this checkpoint.
3. **Snapshot and inventory.** Use `zfs list -o name,mountpoint,used,available`
   and `zpool status -gLP` to compare the mounted datasets and vdevs with the
   receipt. Create named pre-cutover snapshots of the reviewed application
   datasets and `matrix/data` if Matrix permission changes are planned.
   Verify the scoped Matrix numeric metadata manifest alongside its
   snapshot. Leave skynetz1 unchanged. Record the snapshot GUIDs and the
   final FireCuda source and Matrix destination inventories. Include all links, types, hashes at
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
5. **Verify the residual and establish permissions.** Use the offline promotion
   procedure above. Leave FireCuda originals outside active application
   paths. Verify both OpenCloud sources against the fresh backup receipt.
   Use Matrix as OpenCloud's backing dataset after copying the reviewed
   FireCuda-only entries and verifying the combined view. Keep the
   original FireCuda dataset and its metadata. Apply the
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
   [offline Infisical workflow](../cheat_sheets/workstation-setup.md#infisical-recovery-when-netbox-is-unavailable). Verify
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
    After Rocky acceptance, independent recovery and explicit retirement
    approval, use VM104's retained manager to confirm the final service, secret and network inventory
    and retire the cluster through its managed lifecycle, then shut down
    VM104. If Swarm was cleaned up before shutdown, verify the recorded
    closeout evidence and keep VM104 offline. Preserve both source VMs
    for rollback and keep zero migrating Swarm tasks until retirement.

### Full combined rollback

1. Before starting the rollback handoff, establish an operator-approved
   startup hold for VM9100: set and verify Proxmox `onboot=0` and retain the
   corresponding `vm_on_boot=false` override in the authoritative private
   OpenTofu inputs. The accepted production declaration enables automatic
   startup; stopping the guest alone does not hold it across a pve1 restart.
   Do not run a general infrastructure apply to establish this hold.
   Keep all production torrents stopped and integrations quiesced.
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
   If the handoff is interrupted or pve1 restarts, stop and freshly verify
   VM9100's startup hold, actual guest power states, controller assignments,
   pool holders and production address/VIP ownership before resuming.
   Do not start VM100 until Rocky is stopped and has released the controllers.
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
   workloads. Before restoring the disabled HAProxy worker target, explicitly
   re-enable it in the reviewed rollback inputs and install/audit the derived
   worker firewall with TCP 22623, exact observed source addresses and both IP
   families. A fresh policy built while that target is disabled omits its
   metrics publication; passing that audit is not clearance to resume the relay.
   Keep its Swarm placement withdrawn until the
   [worker firewall rollback requirements](../worker-backend-firewall.md#scope-and-ownership)
   pass. Restore the recorded placements and replica counts
   in dependency order. Start Unraid qBittorrent with every torrent
   stopped. Verify the original protected VPN route, tunnel and
   forwarding before restoring only the previously running torrents
   from the receipt. Leave previously stopped torrents stopped.
   Resume dependent integrations and the recorded schedules after
   their dependencies pass acceptance. Keep one active owner of
   each production state, pool and IP address throughout rollback.
5. Restore Fedora Plex's native NFS mount and Quadlet storage guard to the
   verified Unraid export from the rollback receipt while keeping Plex stopped
   throughout the mount transition:
   - Persist the verified Unraid export as `plex_media_nfs_export` in the
     reviewed rollback inputs and retain that override for every subsequent
     Plex mount, deployment and recovery operation until the Rocky cutover is
     reapplied. Do not rely on a one-shot command-line value.
   - On Fedora, stop Plex and confirm it is inactive, then stop the current
     Rocky mount unit and unmount `/mnt/plex-media`; do not start Plex against
     a partially switched mount:
     ```bash
     sudo systemctl stop plex.service
     systemctl is-active plex.service # must report inactive
     mount_unit=$(systemd-escape --path --suffix=mount /mnt/plex-media)
     sudo systemctl stop "$mount_unit"
     ```
   - On the workstation, set `plex_media_nfs_export` in that shell to the
     verified Unraid export from the rollback receipt and apply the managed
     mount tasks with the reviewed rollback override while Plex remains stopped:
     ```bash
     export plex_media_nfs_export='<verified-unraid-export-from-rollback-receipt>'
     export ANSIBLE_CONFIG="$PWD/ansible/ansible.cfg"
     ansible-playbook -i ansible/netbox.yml ansible/plex-media.yml --limit plex \
       -e "plex_media_nfs_export=$plex_media_nfs_export" \
       --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
       --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
     ```
   - On Fedora, set `plex_media_nfs_export` in that shell to the same verified
     value and prove the switched mount is the exact read-only source with a
     bounded real library read as the Plex application UID:
     ```bash
     export plex_media_nfs_export='<verified-unraid-export-from-rollback-receipt>'
     sudo /usr/local/bin/skynet-require-nfs "$plex_media_nfs_export" /mnt/plex-media
     findmnt -rn -o SOURCE,FSTYPE,OPTIONS --mountpoint /mnt/plex-media
     sudo -u <plex-application-user> head -c 1 -- \
       /mnt/plex-media/<sample-library-file> >/dev/null
     ```
     Require the exact Unraid source, `nfs`/`nfs4`, `ro` without `rw`, and exit
     status 0 from the one-byte read of a non-empty sample library file. These
     checks prove the live mount before deployment; they do not inspect the
     rendered Quadlet.
   - On the workstation, deploy Plex with the same reviewed rollback inputs
     and persisted `plex_media_nfs_export` override. The managed deployment
     writes the Quadlet with
     `ExecStartPre=/usr/local/bin/skynet-require-nfs <unraid-export> /mnt/plex-media`
     and starts Plex; it does not pause for manual inspection of the rendered
     guard. At every start, that `ExecStartPre` command rechecks the exact
     export and mount type and refuses to start Plex on a mismatched or absent
     mount. If the deployment fails, keep Plex stopped and reconcile the mount
     or rolled-back override before retrying.
6. Re-render and restart Prometheus from the restored rollback configuration
   with `prometheus_haproxy_worker_scrape_enabled=true` so the `haproxy` job
   includes the restored worker target (`haproxy:8405` for Docker Swarm, or
   `prometheus_worker_metrics_address` with `instance: haproxy:8405` for
   Podman). Confirm the rendered job contains both the controller target and
   the restored worker target before starting Prometheus, so
   `HAProxyBackendDown` can report restored worker backend failures.
