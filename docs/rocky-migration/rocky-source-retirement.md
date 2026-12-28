# Rocky source infrastructure retirement

This checklist starts from the 26 December 2026 production acceptance. VM100
was stopped and VM104 was running. Rocky was the sole NetBox service controller.
The operator retained all eight legacy applications for managed Podman migration.
Preserve source data and keep every live dependency in service until its Rocky
replacement is accepted. VM9100's approved on-boot change was applied and
verified against the existing state. VM100 and VM104 retained their original
configuration and power state throughout the 28 December closeout; no source VM,
disk, snapshot, NetBox or OpenTofu state, DNS/VRRP record, or custom-firewall
guard was removed. Live changes in this closeout were limited to the documented
managed firewall transitions, accepted UniFi/controller evidence and removal of
the abandoned reservation; live approvals still pending are listed below.

**28 December closeout status: NO-GO for retiring VM104/VM100 yet.** The
reproducibility/firewall/Molecule evidence is complete, the stale managed
reservation is cleared and Traefik 8443/18084 is reconciled into the supported
policy. Prepared repository changes are in PR #848 (accepted pins, UniFi policy,
firewall proofs) and PR #849 (legacy source decoupling) for review, but live
custom guard removal, NetBox role/tag updates, OpenTofu state/plan reconciliation,
DNS/VRRP/firewalld withdrawal and source VM retirement still require separate
operator approval and the ordered checks below.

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
| UniFi | The old mgt controller is inactive. All seven source binds were restored from the verified archive to the canonical FireCuda appdata path with matching manifests and private SELinux labels. The accepted legacy image is `ghcr.io/lemker/unifi-os-server:v1.7.0@sha256:a5922924d7408413ebb3312adbbd650a6eef646e22b626899c092970b72322bb`. | The managed rootful `unifi` service runs on dedicated `unifi`/`unifi-br0` (10.89.3.0/24) with only the four LAN-private publications 11443/tcp, 8080/tcp, 3478/udp and 10003/udp, private bind labels and exact accepted image. The helper correction accepting verified ingress-only forwarding (#846) and the rootful `pids_limit: 65536` fix for the inner systemd 307-task limit (#847) are merged and verified on live Rocky. Live acceptance passed: UniFi OS 200 over trusted-LAN HTTPS, inform HTTP listener, valid STUN binding response, both existing adopted U6+ APs reconnected after updating their inform URL to `192.168.80.46` without reset/re-adoption, and denial from outside-LAN/unrelated interfaces, local root and direct bridge. Package state is clean at accepted Network version `10.6.109-36013-1`; automatic application updates were disabled in `firmware.yaml` (`includeApplications: false`) and the downloaded 10.6.111 package was quarantined outside backup paths to preserve the accepted version. The pre-existing cloud association remains enabled/connected and remote access is reported separately rather than treated as removed. Matching primary/protected receipts include `appdata/unifi-os`. Retain the staged copy and source archive. |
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
   without separate operator approval. On 28 December the abandoned `prometheus`
   service/access reservation (interrupted 23 December update) was cancelled
   only through the supported `service_firewall_lifecycle` `access_cancel` then
   `cancel` path; historical failed markers remain, no completed ownership
   record was cleared, and the policy now has no pending reservations. Reviewed
   ownership/identity transitions for Recyclarr, Authelia and legacy/alias
   Alloy-Loki-Prometheus endpoints were completed through lifecycle
   `stage`/`finish` plans. Traefik `web_secure_private` (8443) and `metrics`
   (18084) were then reconciled through a reviewed stage/finish with only a
   minimal listener gap and automatic restoration. `policy.py check` is
   compliant for both families (`pending: []`) and two consecutive applies
   returned `changed: false` with identical normalized IPv4/IPv6 rule hashes.
   Live proofs covered 72 local/loopback probes and 18 external LAN/Tailscale
   probes: allowed local Traefik/Infisical/NetBox calls connected only from
   declared UIDs (LAN Traefik returned the Forgejo route HTTP 200; the Tailscale
   ingress allow rule returned and its counter advanced, while the listener is
   bound to `.46` rather than the tunnel IP), denied local/root/unrelated callers
   and non-loopback ingress timed out with managed drop counters advancing, and
   both IPv4 and IPv6 rules were exercised. Managed `iptables-nft` mangle hooks
   (priority `mangle`, -150) run before the custom filter hooks (-22/-21/-23), so
   the managed rules already enforce these paths; custom drop counter deltas
   were zero during the probes.
   The custom NetBox, Infisical and Traefik nft guards remain enabled/active as
   defence in depth, and the PostgreSQL custom service remains disabled/inactive
   with its artifacts under `/etc/skynet-rocky-postgres/` and accepted deferred
   marker retained. No guard was removed; the exact scoped order/procedure
   (NetBox, Infisical, Traefik; no managed policy rewrite, service restart or
   PostgreSQL artifact change) is recorded in
   `docs/rocky-migration/rocky-firewall-reconciliation.md` and requires explicit
   operator approval. `mgt` still has a separate rootless HAProxy listener on
   `192.168.80.48:5432` and `:18405`, with no established 5432 sessions or
   `.48` clients on pg96; do not interrupt it or remove transitional protection
   without separate approval.
2. **Confirm DNS and application ingress.** Rocky provides native Technitium
   and Keepalived. Preserve the disabled legacy primary for rollback. Fresh
   read-only checks on 28 December found `dns.service` and `keepalived.service`
   active with peers `.81`, `.48` and `.59`; `192.168.80.53` is owned on Rocky,
   `192.168.80.54` remains reachable with matching DNS answers, and sampled
   application A records resolve to Rocky `192.168.80.46`. Firewalld rich rules
   still allow `.48` cluster HTTPS/VRRP, and VRRP/monitoring references retain
   dns03, mgt, Plex and blacktop terms pending retirement. DNS/VRRP/firewalld
   withdrawal requires separate approval; no DNS or VRRP mutation was
   performed. Check live DNS API and ingress addresses against
   `terraform/technitium/internal-dns` before any provider apply; local
   Technitium state still contains stale `.48` records.
3. **Withdraw obsolete Swarm placements.** Managed removal retired the old
   Alloy stack while Rocky native Alloy stayed active. Fresh read-only mgt
   inspection on 28 December found 26 Swarm services, no running containers, and
   zero running replicas. Legacy `blackbox-exporter_blackbox-exporter` and
   `technitium-secondary_technitium-secondary` remain desired 0/1 with no
   suitable available worker; dormant `haproxy_haproxy` is global 0/0 with
   legacy constraints, so the managed removal guard still stops before
   mutation. Preserve that guard and the legacy listeners. mgt also retains a
   rootless HAProxy process on `192.168.80.48:5432`/`:18405`, active native
   Alloy and node-exporter, and stale Swarm config/volume/network artifacts. A
   metadata-only evaluation against current NetBox found 40 Podman and four
   native selections on Rocky and zero Docker selections when combining the
   proposed worker withdrawals, native DNS placement and Syncthing Podman move.
   Verify the merged catalogue before authorising a broad update; no Swarm
   mutation was performed.
4. **Prove there are no active Swarm consumers.** mgt is the sole ready
   manager; Plex, Unraid and the old swarm node are Down. No running Swarm
   containers were observed. Actual database inspection shows pg96 accepts only
   `.46` client connections and none from `.48`; the sole source-side service
   listeners are the legacy HAProxy ports `.48:5432`/`:18405` and native Alloy/
   node-exporter. Account for the old Blackbox Exporter and secondary DNS
   replacements, check actual client routing and inspect every stack, overlay,
   shared config and ingress dependency before decommissioning the manager.
   Keep the active Fedora Plex server at `.59` (DNS/VRRP/monitoring/backup
   functions and read-only NFS mount from Rocky `.46`) distinct from obsolete
   Swarm Plex worker references; do not remove those Fedora functions with
   dormant Swarm cleanup. VM100's stopped state remains evidence about workers
   at the time of the check.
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
   active on Rocky. On 28 December the Molecule controller SSH host key was
   verified independently against the pve1 provisioning snippet and a live
   keyscan, and strict pinned SSH succeeded
   (`SHA256:FNHljJCCXumdcH0mtUrLIwU6tmd8TRbF9yfJctdpFWQ`); no host-key
   verification was disabled. After refreshing the controller's locked offline
   collection installation, Forgejo run 26/id58 (`node_exporter` on `rocky102`,
   source `6505afaa`) succeeded in 201 seconds, provisioned and tested
   disposable VM 980001 under allocation `approved-pve1-molecule-980000-980001`
   with Molecule `actions=10 successful=10 failed=0`, then retired it
   (`retired.json` recorded three destroyed resources; no unretired run remains
   under the allocation). Runner id 1 (`molecule-pve1-rocky`,
   v13.2.0) is online/idle; evidence is retained and temporary Forgejo API
   tokens were deleted. Earlier failed dispatches remain retained as history.
   No source VM or CI credential was retired.
6. **Withdraw live inventory and management references.** Fresh inventory
   still assigns `device_roles_storage` only to Unraid, retains tags such as
   `tags_haproxy` on mgt, Plex, Rocky and Unraid, `tags_swarm` on mgt and
   Unraid, `tags_postgres` on pg95–97, and `tags_service_controller` only on
   Rocky. Pull request #849 points the
   compatibility `services_storage_inventory_group` input at
   `tags_service_controller`, so the active host contract follows Rocky and no
   longer requires the retired Unraid storage role. Plex's managed `host_vars`
   export now records the verified Rocky read-only export
   `192.168.80.46:/mnt/matrix/data/media` (matching the live Fedora mount), and
   `mgt` is removed from Prometheus availability ICMP targets; active Fedora
   Plex monitoring remains. These repository changes are not live NetBox or
   deployment mutations.

   Live NetBox still requires operator-approved removal/migration of the
   Unraid storage role and legacy tags/roles only after every caller is moved;
   do not remove them merely because the repository contract no longer needs
   them. Local OpenTofu/state audit found VM104 is unmanaged by repository/state,
   no local state exists for `terraform/proxmox/vms/unraid` and live VM100
   configuration drifts from its tfvars, UnRaid mappings in
   `terraform/proxmox/mappings`/`resources` are still used by Rocky and must be
   preserved, dns03 LXC 253 is an active OpenTofu/NetBox peer, and local
   Technitium state contains stale `.48` records. No OpenTofu state/plan/apply,
   NetBox or DNS/provider mutation was performed; capture a rollback inventory
   and review plans with the operator before any apply. Keep management access
   for the retained recovery VMs.

## Ordered retirement and rollback plan (approval required)

Execute only in this order after the listed approval and validation gates; stop
and roll back the current phase on any failed check. Never bypass a guard,
restart PostgreSQL/Patroni, overwrite the current managed firewall union with an
old snapshot, or delete source recovery material.

1. **Repository and CI gate (no live source mutation).** Merge the reviewed
   reproducibility/UniFi policy change (#848) and the legacy source preparation
   change (#849) after CI is green; confirm the merged catalogue still loads Rocky with the
   accepted image pins, UniFi targeted auto-update preparation, duplicate
   publication check, storage-host contract, Plex export and monitoring changes.
   Keep `VM104`/`VM100` untouched while this is done.
2. **Managed firewall guard retirement (separate operator approval).** Capture
   the managed policy/helper, custom units/policies and both-family rules
   privately; run `policy.py check`, then retire only NetBox, Infisical and
   Traefik custom units/tables in that order using the exact procedure in
   `docs/rocky-migration/rocky-firewall-reconciliation.md`. Verify allowed and
   denied probes in both families, managed counters and idempotent apply after
   each step. Keep PostgreSQL custom guard artifacts untouched and roll back by
   restoring only the captured unit/table while the managed mangle policy stays
   active.
3. **NetBox, inventory and OpenTofu reconciliation (separate approval).**
   Capture rollback inventory/state; migrate or remove Unraid storage role and
   legacy tags/roles only after all callers and mappings are accounted for;
   preserve Rocky-used UnRaid mappings. Review OpenTofu plans for VM100/VM104,
   dns03 and stale Technitium `.48` records before any state/apply action. Do
   not apply provider changes or delete stateful resources without explicit
   operator approval.
4. **Dormant legacy service and monitoring withdrawal (separate approval).**
   Remove dormant Swarm service/config/volume/network constraints and stale
   monitoring/Alloy references only after confirming zero running/desired
   replicas and no actual clients; retire the legacy mgt HAProxy listeners only
   after database/listener evidence stays clean and with rollback ready. Keep
   the Fedora Plex server at `.59`, its DNS/VRRP/monitoring/backup functions and
   its Rocky NFS export active.
5. **Source VM withdrawal (final separate approval).** Confirm replacement
   backups/protected copies still pass, all applications and provider clients
   are accounted for, and no scheduled/runtime dependency remains on VM104 or
   VM100. Preserve VM100/VM104 definitions, source disks, all five pre-cutover
   snapshots, recovery archives, Unraid boot USB and held rollback data for the
   operator-recorded retention period. Physical deletion, disk disposal,
   snapshot removal or USB retirement requires yet another explicit decision.
   If any phase fails, restore only the scoped prior artifact/config, verify
   both-family policy and service health, and keep source VMs and recovery
   copies in place.

**Final GO/NO-GO:** GO to merge the prepared repository changes after CI and to
use this ordered plan for operator review; **NO-GO to retire VM104/VM100 or to
withdraw live NetBox/OpenTofu/DNS/VRRP/firewalld/custom-guard protection now.**
The remaining live mutations require the separate approvals named above and
must not be interpreted as completed by repository validation.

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
