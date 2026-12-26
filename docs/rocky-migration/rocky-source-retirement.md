# Rocky source infrastructure retirement

This checklist starts from the 26 December 2026 production acceptance. VM100
was stopped and VM104 was running. Rocky was the sole NetBox service controller.
The operator retained all eight legacy applications for managed Podman migration.
Preserve source data and keep every live dependency in service until its Rocky
replacement is accepted.

## Application moves

The mgt Podman application definitions already follow the controller. That
selects Rocky even when its runtime store and appdata are empty. The Unraid
Swarm declarations still place tasks on the storage role and dispatch from the
controller. Rocky has no active deployment of the eight applications below.

| Instance | Source and observed state | Rocky cutover and acceptance |
| --- | --- | --- |
| Adminer | mgt has the dedicated rootless identity and its store has the 5.5.1 image. The backend port was not listening during the read. | Confirm the source Quadlet's exact image before deployment. The existing Podman declaration passed a Rocky check preview. Prove private Traefik authentication and the approved database connection paths. The canonical service has no persistent bind mount. |
| Homepage | mgt has the dedicated identity and its bind was captured in the final source receipt. The backend port was not listening. | Preserve image assets, local Dashboard configuration and secret-backed widgets. Review Docker socket, legacy host, and integration references. Verify the rendered dashboard and each retained widget. |
| Wallos | mgt has the dedicated identity and captured source bind. The old Swarm stack has zero desired replicas. | Copy the SQLite database and logos consistently. Preserve authentication, notification settings and history. Check that exactly one instance writes the database or sends notifications. |
| Autobrr | mgt has the dedicated identity. The old Swarm stack has zero desired replicas. | Preserve the settings bind, session secret, PostgreSQL database and credentials. Verify the provider route and application API, then prove that a single instance can reach its integrations. |
| The Lounge | mgt has the dedicated identity. The backend port was not listening. | Preserve the full `/config` bind, users and connection settings. Verify existing users, retained message history and IRC connectivity. |
| ZNC | mgt has the dedicated identity. The old Swarm stack has zero desired replicas. | Preserve the `/config` bind, users, buffers and certificates. Verify the private web route and the IRC listener with an existing client. |
| UniFi | mgt’s managed Podman unit was inactive. Its source binds were captured. Validate any controller outside that unit before moving devices. | Preserve UniFi OS configuration, database, identity and certificates. Verify required listener ownership, inform/device adoption, device visibility and management from the approved network. Avoid running competing controllers for the same devices. |
| Syncthing | VM100 was stopped, its Swarm worker was down and drained, and its stack had zero desired replicas. The final Unraid bind receipt includes Syncthing. The existing Rocky configuration has no configured folders. | Recover the production configuration from the verified Unraid recovery point before deploying a managed rootless Quadlet. Preserve device identity, keys, config, index, folder identifiers and peer topology. Map only the verified share paths, preserve the in-container paths, and use exact ZFS and ACL guards. Confirm peer and folder state before allowing writes or propagation. |

For each stateful move, identify the authoritative source, verify the primary
and protected recovery points, and prove the source image digest. Quiesce the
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
   live DNS API and ingress addresses against the `mgt` defaults in
   `terraform/technitium/internal-dns`. Review the internal service A records,
   DNS cluster membership and secondary reachability before changing provider
   inputs. Move and verify every remaining mgt backend through Traefik.
3. **Withdraw obsolete Swarm placements.** Rocky native Alloy is running.
   The `alloy:workers` and `haproxy:workers` Swarm stacks have no running tasks.
   The legacy storage HAProxy scrape still derives its address from the
   storage host. Switch or retire the scrape only after proving replacement
   metrics and alerts. Remove only the approved stacks through the managed
   Docker lifecycle with inventory explicitly selecting the actual Swarm
   manager. That removal takes away stack metadata and networks. Keep a
   rollback copy first and confirm no shared consumers remain. The Syncthing
   stack must stay recoverable until its Podman migration passes. Repeat the
   host-limited catalogue selection on Rocky and require that no Unraid
   worker stack is selected for deployment.
4. **Prove there are no active Swarm consumers.** mgt was the sole ready
   manager, with no active Swarm replicas observed. The old Blackbox Exporter
   stack wanted a task and its task was pending. The old secondary DNS stack
   also reported an unsatisfied replica. Account for both replacements, check
   actual client routing and inspect every stack, overlay, shared config and
   ingress dependency before decommissioning the manager. VM100's stopped
   state is evidence about workers at the time of the check.
5. **Check recovery and CI independently.** Confirm PostgreSQL logical,
   remote and restore evidence. Confirm the Rocky and Fedora application
   primary and protected backups and include every migrated application in
   the appropriate recovery stream before retiring its source. Forgejo runs
   on Rocky and the managed Molecule runner targets `molecule-controller`.
   Verify runner registrations and the actual job placement in Forgejo before
   removing mgt registrations, access or old CI credentials.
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
