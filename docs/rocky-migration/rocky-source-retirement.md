# Rocky source infrastructure retirement

This checklist starts from the 26 December 2026 production acceptance. VM100
was stopped and VM104 was running. Rocky was the sole NetBox service controller.
The operator retained all eight legacy applications for managed Podman migration.
Preserve source data and keep every live dependency in service until its Rocky
replacement is accepted. VM9100's approved on-boot change was applied and
verified against the existing state. VM100 and VM104 retained their original
configuration and power state during that apply.

## Application moves

The mgt Podman application definitions already follow the controller. That
selects Rocky even when its runtime store and appdata are empty. The remaining
legacy Unraid Swarm worker declarations preserve placement against the storage
role for recovery and managed removal. The source dependencies and Rocky
deployments are recorded below.

| Instance | Source and observed state | Rocky cutover and acceptance |
| --- | --- | --- |
| Adminer | The Rocky rootless unit runs the verified 5.5.1 source digest. Traefik serves the same database sign-in form as mgt and direct access to the backend was rejected. | Confirm the database servers operators use before retiring mgt. Point-in-time tests from both Adminer identities failed to reach their local PostgreSQL proxy. The existing proxy caller policy stays in place. |
| Homepage | mgt has the dedicated stopped identity, a verified source digest and a captured bind. Five source-only dashboard links failed resolution on Rocky. | Preserve the dashboard differences, bookmarks, image assets and secret-backed widgets before force-rendering the managed templates. Validate the intended addresses for the old links. |
| Wallos | Rocky runs the verified source digest with the restored source SQLite database and logos. The private route responded. The old mgt writer remains stopped and its Swarm stack has zero desired replicas. | Confirm the next Rocky publication and its protected mirror contain Wallos. The source backup and configuration remain available for rollback. |
| Autobrr | Rocky has the restored config and prepared rootless account. PostgreSQL has the original database and no client sessions were observed. The transitional proxy denied a TCP probe from the new account. | Keep Autobrr stopped until the provider handover proves caller access. Then verify its session, API and ZNC integration. |
| The Lounge | Rocky serves the restored config on the preserved image. The private route returned HTTP 200 and direct backend access was blocked. The old mgt backend was inactive. | Maintain the dedicated private SELinux label and verify the next publish and protected mirror. Validate user-facing IRC connectivity with an existing client. |
| ZNC | Rocky runs the preserved source image and config. The private web route returned HTTP 200. An IRC TCP handshake from the trusted LAN passed and an unrelated local identity was denied. The old Swarm stack has zero desired replicas. | Keep the scoped firewalld allowance and service policy. Verify an authenticated IRC client and Autobrr once its database dependency is ready. Confirm the next app-state publish and mirror. |
| UniFi | mgt’s Podman controller is inactive. All seven source binds are in a verified private recovery archive. The operator approved the trusted LAN for device and management access. | Establish private protection for the bridge-published UDP ports before starting the controller. Verify device discovery, adoption and management from the LAN with the original controller identity. |
| Syncthing | Rocky runs the recovered source identity and pinned image. The UI redirects to Authelia and direct backend access was blocked. The old Unraid stack has zero desired replicas. | The operator approved sharing to stay inactive. Keep the separate FireCuda appdata path and the absence of configured folders, remote peers, share mounts and peer publications. Verify the next app-state publication and protected mirror. |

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

1. **Close the PostgreSQL handover.** Rocky currently serves PostgreSQL through
   the transitional proxy, while `haproxy:mgt` resolves to Rocky and mgt also
   has a listener on 5432. No established mgt sessions were observed in the
   point-in-time check. Establish which callers still reach mgt, verify the
   managed rootless provider's UID and backend egress policy, and complete the
   [provider handover](rocky-postgresql-provider.md). Use the
   [firewall reconciliation](rocky-firewall-reconciliation.md) to replace each
   transitional table after the corresponding managed protection passes its
   positive and negative checks. Keep the current protection until then.
2. **Confirm DNS and application ingress.** Rocky provides native Technitium
   and Keepalived. Preserve the disabled legacy primary for rollback. Check
   live DNS API and ingress addresses against `terraform/technitium/internal-dns`.
   The native resolver returned Rocky for all eight application A records and
   for HAProxy and Traefik. Review the proposed Rocky address defaults, DNS
   cluster membership and secondary reachability before changing provider
   inputs. Move and verify every remaining mgt backend through Traefik.
3. **Withdraw obsolete Swarm placements.** Managed removal retired the old
   Alloy stack while Rocky native Alloy stayed active. Prometheus had no
   active scrape pointing at Unraid. The dormant HAProxy stack remains because
   its installed constraints differ from the current declaration and the
   managed removal guard stopped before mutation. Preserve that guard and
   both PostgreSQL listeners. A metadata-only evaluation against current
   NetBox found 40 Podman and four native selections on Rocky and zero Docker
   selections when combining the proposed worker withdrawals, native DNS
   placement and Syncthing Podman move. Verify the merged catalogue before
   authorising a broad update.
4. **Prove there are no active Swarm consumers.** mgt was the sole ready
   manager. The 27 December read-only check found 26 services and zero running
   replicas. Only the old Blackbox Exporter and secondary DNS stacks still
   wanted a replica. Account for both replacements, check
   actual client routing and inspect every stack, overlay, shared config and
   ingress dependency before decommissioning the manager. VM100's stopped
   state is evidence about workers at the time of the check.
5. **Check recovery and CI independently.** Confirm PostgreSQL logical,
   remote and restore evidence. Confirm the Rocky and Fedora application
   primary and protected backups and include every migrated application in
   the appropriate recovery stream before retiring its source. Forgejo runs
   on Rocky and the managed Molecule runner targets `molecule-controller`.
   Neither native runner unit was installed on mgt. Verify current registration
   and actual job placement in Forgejo before removing legacy access or CI
   credentials. The Molecule controller SSH host key still needs verification.

   On 26 December pg96 completed the logical backup of 42 databases at 14:22
   AEDT and uploaded it at 15:01 with zero pending uploads. The latest full
   restore validation covered 42 databases on 23 December. The original
   commissioning bundle authenticated the exact Syncthing snapshot in the
   distinct legacy primary and protected repositories. The Rocky backup role
   now includes Wallos, Syncthing, The Lounge and ZNC appdata and the reviewed
   native export hook. Confirm all four captures in the next publication and
   protected mirror. The 26 December Rocky and Fedora publication metrics
   matched their corresponding protected mirror recovery points.
6. **Withdraw live inventory and management references.** The Ansible host
   contract requires exactly one `device_roles_storage` member. Review its
   remaining callers and move or remove that requirement in a tested change
   before withdrawing Unraid's active role. Review NetBox tags and device
   roles, DNS, monitoring, app backups, access ACLs and saved management
   paths. Capture a rollback inventory, then review the NetBox plan with the
   operator. Keep management access for the retained recovery VMs.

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
