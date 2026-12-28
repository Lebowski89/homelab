# Rocky source infrastructure retirement

This checklist starts from the 26 December 2026 production acceptance. VM100
was stopped and VM104 was running. Rocky was the sole NetBox service controller.
The operator retained all eight legacy applications for managed Podman migration.
Preserve source data and keep every live dependency in service until its Rocky
replacement is accepted. VM9100's approved on-boot change was applied and
verified against the existing state. VM100 and VM104 retained their original
configuration and power state during that apply; the fresh 28 December read-only
audit still found VM100 stopped and VM104 running.

## Application moves

The mgt Podman application definitions already follow the controller. That
selects Rocky even when its runtime store and appdata are empty. The remaining
legacy Unraid Swarm worker declarations preserve placement against the storage
role for recovery and managed removal. The source dependencies and Rocky
deployments are recorded below.

| Instance | Source and observed state | Rocky cutover and acceptance |
| --- | --- | --- |
| Adminer | The Rocky rootless unit runs the verified 5.5.1 source digest. Traefik serves the same database sign-in form as mgt and direct access to the backend was rejected. | Confirm the database servers operators use before retiring mgt. Point-in-time tests from both Adminer identities failed to reach their local PostgreSQL proxy. The existing proxy caller policy stays in place. |
| Homepage | Rocky runs the preserved source image with the original image asset and restored appdata. The managed templates retain the consolidated Qui and qBittorrent links. Obsidian and MariaDB were retired before the migration. | The private route returned HTTP 200 and direct backend access was blocked. Matching Rocky primary and protected recovery receipts captured on 28 December include `appdata/homepage`. Keep the original source capture. |
| Wallos | Rocky runs the verified source digest with the restored source SQLite database and logos. The private route responded. The old mgt writer remains stopped and its Swarm stack has zero desired replicas. | Matching Rocky primary and protected recovery receipts include `appdata/wallos`. The source backup and configuration remain available for rollback. |
| Autobrr | Rocky runs the restored config and database on the preserved source digest under its dedicated rootless account. The exact source-role/database HBA routes are live with reload-only Patroni convergence; authentication through the managed proxy, ZNC TCP reachability and denial of unlisted database/wrong-role paths were verified. | The managed private HTTPS route returned HTTP/2 200 and direct backend access was denied. The live scheduled capture config includes `appdata/autobrr`; the verified 28 December primary and protected receipts include it. Preserve source appdata and configuration for rollback. |
| The Lounge | Rocky serves the restored config on the preserved image. The private route returned HTTP 200 and direct backend access was blocked. The old mgt backend was inactive. | Matching Rocky primary and protected recovery receipts include `appdata/thelounge`. Maintain the dedicated private SELinux label and validate user-facing IRC connectivity with an existing client. |
| ZNC | Rocky runs the preserved source image and config. The private web route returned HTTP 200. An IRC TCP handshake from the trusted LAN passed and an unrelated local identity was denied. The old Swarm stack has zero desired replicas. | Matching Rocky primary and protected recovery receipts include `appdata/znc`. Keep the scoped firewalld allowance and service policy and verify an authenticated IRC client. |
| UniFi | The old mgt controller is inactive. All seven source binds were restored from the verified archive to the canonical FireCuda appdata path with matching manifests and private SELinux labels. The accepted legacy image is `ghcr.io/lemker/unifi-os-server:v1.7.0@sha256:a5922924d7408413ebb3312adbbd650a6eef646e22b626899c092970b72322bb`. | The managed rootful `unifi` service runs on dedicated `unifi`/`unifi-br0` (10.89.3.0/24) with only the four LAN-private publications 11443/tcp, 8080/tcp, 3478/udp and 10003/udp, private bind labels and exact accepted image. The helper correction accepting verified ingress-only forwarding is PR #846 (pending CI/merge); the rootful `pids_limit: 65536` fix for the inner systemd 307-task limit is PR #847 (pending CI/merge). Live acceptance passed: UniFi OS 200 over trusted-LAN HTTPS, inform HTTP listener, valid STUN binding response, both existing adopted U6+ APs reconnected after updating their inform URL to `192.168.80.46` without reset/re-adoption, and denial from outside-LAN/unrelated interfaces, local root and direct bridge. Package state is clean at accepted Network version `10.6.109-36013-1`; automatic application updates were disabled in `firmware.yaml` (`includeApplications: false`) and the downloaded 10.6.111 package was quarantined outside backup paths to preserve the accepted version. The pre-existing cloud association remains enabled/connected and remote access is reported separately rather than treated as removed. Matching primary/protected receipts include `appdata/unifi-os`. Retain the staged copy and source archive. |
| Syncthing | Rocky runs the recovered source identity and pinned image. The UI redirects to Authelia and direct backend access was blocked. The old Unraid stack has zero desired replicas. | The operator approved sharing to stay inactive. Keep the separate FireCuda appdata path and the absence of configured folders, remote peers, share mounts and peer publications. Matching primary/protected recovery receipts include `appdata/syncthing-production`. |

For each stateful move, identify the authoritative source, verify the primary
and protected recovery points, and prove the source image digest. The cached
mgt manifests for Autobrr, The Lounge and ZNC match their historical repository
pins. The captured ZNC configuration also records the matching application
version. Quiesce the
source writer and verify backup consistency before transferring files. Restore
into the application's dedicated Rocky identity using scoped permissions and
persistent SELinux policy. Run a host-limited check preview, verify the expected
firewall and route changes, and deploy only the selected application. Keep the
source recoverable until functional and backup checks pass. If acceptance
fails after transferring writes, reconcile that state before starting the old
writer again.

On 26 December the live inventory returned `/opt` for both Rocky storage
roots. The approved NetBox reconciliation set `/mnt/firecuda/appdata` and
`/mnt/matrix/data` through `host_private_values.rocky.custom_fields` in the
state-owning root. The existing Fedora platform was adopted into state first,
preserving the Plex assignment. Confirm both roots in dynamic inventory before
each cutover preview. Existing controller-bound declarations, including the
Traefik integration for stateless applications, consume these values.

## Provider and inventory gates

1. **Verify remaining PostgreSQL callers.** Rocky serves PostgreSQL through
   the managed `haproxy:mgt` Podman unit using UID 1001. Fresh read-only
   inspection on 28 December confirmed the accepted HAProxy digest, rootless
   `podman-haproxy` account, read-only image/config, private publications
   `192.168.80.46:5432` and `:18405`, and managed egress rules limited to UID
   1001 for the three Patroni hosts `192.168.80.95`–`97`. The managed policy
   `check` is compliant for both families. The scoped handover confirmed
   PostgreSQL responses from Authelia and Forgejo and denial from an unrelated
   local identity. The superseded Rocky PostgreSQL custom nft table is absent;
   its service is disabled/inactive, captured artifacts remain under
   `/etc/skynet-rocky-postgres/`, the deferred transition marker is
   `accepted`, and the rollback timer is inactive. Scoped reload-only Patroni
   HBA entries were added for the restored Autobrr database and the exact
   `postgres` maintenance database, preserving all existing rules and
   converging all three members without restart; unlisted database and
   wrong-role paths were denied. mgt still has a separate rootless HAProxy
   listener on `192.168.80.48:5432` and `:18405` with no established 5432
   sessions observed; do not interrupt it or remove transitional protection
   without separate operator approval. The managed policy retains a stale
   pending `prometheus` service/access reservation and the Traefik 8443
   transitional guard; generic `mgt_firewall_install` therefore refuses to
   overwrite the policy. The 28 December UniFi firewall-helper correction was
   applied by updating the owned helper and running the managed reconcile
   service without changing policy content; resolve the stale reservation and
   provider reconciliation separately before future administrative installs.
   Transitional custom Infisical and NetBox nft guards remain enabled/active,
   and the custom `skynet_rocky_traefik_private` table remains active for
   8443/18084; reconcile only after equivalent positive/negative proofs and
   separate operator approval. Confirm the caller inventory and actual routing
   before withdrawing the mgt endpoint.
2. **Confirm DNS and application ingress.** Rocky provides native Technitium
   and Keepalived. Preserve the disabled legacy primary for rollback. Fresh
   read-only checks found `dns.service` and `keepalived.service` active,
   `192.168.80.53` owned on Rocky and `192.168.80.54` reachable with matching
   DNS answers; sampled application A records resolve to Rocky
   `192.168.80.46`. VRRP peers, cluster HTTPS and the explicit firewalld
   allow rules still retain dns03, mgt, Plex and blacktop terms pending the
   retirement decision. No DNS or VRRP mutation was performed. Check live DNS
   API and ingress addresses against `terraform/technitium/internal-dns`
   before any provider apply.
3. **Withdraw obsolete Swarm placements.** Managed removal retired the old
   Alloy stack while Rocky native Alloy stayed active. Fresh mgt inspection
   found 26 Swarm services, no running containers, and zero running replicas.
   Only legacy `blackbox-exporter_blackbox-exporter` and
   `technitium-secondary_technitium-secondary` remain at desired 0/1 with no
   suitable available worker; the dormant HAProxy stack remains because its
   installed constraints differ from the current declaration and the managed
   removal guard stopped before mutation. Preserve that guard and both
   PostgreSQL listeners. mgt also retains a rootless HAProxy process on
   `192.168.80.48:5432`/`:18405`, active native Alloy and node exporter, and
   stale Swarm config/volume/network artifacts. A metadata-only evaluation
   against current NetBox found 40 Podman and four native selections on Rocky
   and zero Docker selections when combining the proposed worker withdrawals,
   native DNS placement and Syncthing Podman move. Verify the merged catalogue
   before authorising a broad update.
4. **Prove there are no active Swarm consumers.** mgt was the sole ready
   manager; Plex, Unraid and the old swarm node are Down. No running Swarm
   containers were observed. Account for the old Blackbox Exporter and
   secondary DNS replacements, check actual client routing and inspect every
   stack, overlay, shared config and ingress dependency before decommissioning
   the manager. VM100's stopped state remains evidence about workers at the
   time of the check.
5. **Check recovery and CI independently.** Confirm PostgreSQL logical,
   remote and restore evidence. Confirm the Rocky and Fedora application
   primary and protected backups and include every migrated application in
   the appropriate recovery stream before retiring its source. Forgejo runs
   on Rocky and the managed Molecule runner targets `molecule-controller`.
   Neither native runner unit was installed on mgt. Verify current registration
   and actual job placement in Forgejo before removing legacy access or CI
   credentials. The Molecule controller SSH host key still needs verification.

   On 27 December pg96 completed the logical backup of 42 databases at 14:11
   AEDT and uploaded it at 15:18 with zero pending uploads. Full restore
   validation on pg95 covered 42 databases at 18:12 AEDT. A fresh 28 December
   observation recorded a completed pg96 logical backup at 14:17 AEDT with
   zero pending remote uploads; no PostgreSQL or Patroni restart occurred. The
   original commissioning bundle authenticated the exact Syncthing snapshot in
   the distinct legacy primary and protected repositories. The Rocky backup
   role captures Wallos, Syncthing, The Lounge and ZNC appdata. Read-only
   Restic checks verified all four paths in matching Rocky primary and
   protected receipts at 05:43 AEDT on 27 December. The Fedora publication and
   protected mirror also reported the same successful recovery point at 06:39
   AEDT. On 27 December the Rocky scheduled capture path selection was updated
   to add `appdata/homepage` and `appdata/autobrr`; on 28 December it was
   extended with `appdata/unifi-os`. A scoped publish at 14:13 AEDT on 28
   December and its protected mirror completed successfully, and matching
   primary/protected receipt verification confirmed all seven appdata paths
   (`wallos`, `syncthing-production`, `thelounge`, `znc`, `homepage`,
   `autobrr`, `unifi-os`). No pruning or retention action was run. Forgejo is
   active on Rocky; the last stored workflow logs predate the cutover and
   the Molecule controller's SSH host key remains an independent verification
   gate.
6. **Withdraw live inventory and management references.** The Ansible host
   contract requires exactly one `device_roles_storage` member. Fresh
   inventory still assigns that role only to Unraid, retains tags such as
   `tags_haproxy` on mgt, Plex, Rocky and Unraid, `tags_swarm` on mgt and
   Unraid, `tags_postgres` on pg95–97, and `tags_service_controller` only on
   Rocky. Review its remaining callers and move or remove that requirement in
   a tested change before withdrawing Unraid's active role. Review NetBox tags
   and device roles, DNS, monitoring, app backups, access ACLs and saved
   management paths. Capture a rollback inventory, then review the NetBox plan
   with the operator. Keep management access for the retained recovery VMs.

## Recovery infrastructure retention

Keep VM100 and VM104 definitions, source disks, their snapshots, the Unraid
boot USB, both recovery trees and the original OpenCloud datasets. Preserve
all five stipulated pre-cutover snapshots, the held legacy hardlink classes
and inaccessible paused torrents. Keep the Unraid-named cache, HBA and NIC
mappings because Rocky uses them. VM9100's rehearsal disk is a separate
retention decision. Keep the source VM configuration and hardware ownership
records with the protected recovery material when withdrawing active
inventory or runtime roles.

After the operator approves retirement, confirm the replacement backups and
protected copies still pass and that all applications, provider clients and
monitoring are accounted for. Record the rollback retention period and exit
criteria. Physical deletion, disk disposal, removal of snapshots or USB
retirement requires a separate explicit operator decision.
