# Rocky NetBox and OpenTofu reconciliation plan

This is a read-only comparison and planning record. Gate A custom firewall
retirement completed on 28 December 2026; Gate B has not started and this plan
does not change NetBox, OpenTofu state, Proxmox VM configuration, VM100/VM104,
cloud-init media, snapshots or DNS records. Apply any provider-side change only
after separate explicit authorization and a reviewed dry run (`tofu plan`) with
preserved rollback material.

## Observed drift

28 December read-only refresh: the accepted Rocky runtime roots, Fedora Plex
assignment, controller tag, boot allocation and legacy source identities remain
unchanged. This plan records provider state for review only; it does not contact
Proxmox, NetBox or provider APIs.

| Area | Repository input/state | Accepted live Rocky state | Required treatment |
| --- | --- | --- | --- |
| Proxmox VM9100 CPU | `terraform/proxmox/vms/rocky/terraform.tfvars`: `vm_cpu_cores = 8` | 8 cores | No active drift. Preserve; any later plan must prove in-place-only behavior with no replacement/disk/PCI side effects. |
| Proxmox VM9100 memory | `vm_memory_mb = 28672` | 28672 MiB | No active drift. Preserve; any later plan must prove no replacement or unrelated changes. |
| VM9100 boot/power | `vm_started = true`, `vm_on_boot = true`, `vm_protection = false` | Running, `onboot=1`, protection 0 | The 26 December controlled reboot acceptance passed and a separately approved saved plan changed only `onboot`. Preserve; do not rerun or change protection without new approval. |
| PCI passthrough | No PCI mapping variables/resources in the Rocky root/module | Three live mappings: `UnRaid-Cache`, `UnRaid-HBA`, `UnRaid-NIC` | Preserve as Rocky-used mappings. Do not synthesize/import/remove mappings or apply without a separate reviewed hardware transition preserving exclusive ownership and console access. |
| Scratch disk | No `scsi1` declaration in the module | 8 GiB `local-lvm:vm-9100-disk-2`, serial `PHASE1ZFS9100` | Retain as an explicit disposition decision; never remove it as cleanup or detach it without backup/approval. |
| Rocky NetBox `container_host_appdata_root` | Repository private input sample and accepted NetBox/private state use `/mnt/firecuda/appdata` | Accepted runtime and 28 December generated inventory return `/mnt/firecuda/appdata` | Preserve the accepted value and revalidate generated inventory before any future provider plan. |
| Rocky NetBox `container_host_data_root` | Repository private input sample and accepted state use `/mnt/matrix/data` | Accepted runtime and 28 December generated inventory return `/mnt/matrix/data` | Preserve the accepted value together with the appdata root. |
| Rocky native tags | `terraform/netbox/locals.tf` declares `technitium_native` in addition to keepalived, DNS and container tags | 28 December inventory has `tags_technitium_native` on dns03 and Rocky | Preserve Rocky's native tag assignment; reconcile any provider drift only through a reviewed plan and verify `skynet limit rocky check technitium-native` selects it. |
| Controller/Swarm tag ownership | Rocky has `service_controller`; the controller tag is removed from mgt. Legacy source tags remain pending cleanup | 28 December inventory has `tags_service_controller` only on Rocky; `tags_swarm` on mgt and Unraid, manager on mgt and worker on Unraid; legacy haproxy/dns/keepalived tags remain on source/peer hosts | Preserve legacy identities until their managed cleanup is complete; review Swarm worker/manager and other legacy tag removal only in the later approved cleanup. |
| Legacy Technitium primary | The `technitium:technitium_primary` Podman target is disabled. Native DNS and the containerised secondary retain their existing placement. | Rocky provides native DNS; Fedora Plex runs the active containerised secondary. The legacy primary declaration/source state are retained for rollback. | Follow the explicit rollback configuration below; selecting or limiting a source host alone does not change placement or runtime configuration. |
| Fedora platform | NetBox declares `fedora-server-45` and assigns it to `plex`; the existing platform was adopted into state | Fedora Plex is active with the accepted read-only Rocky NFS mount and DNS/VRRP/monitoring/backup functions | Preserve the Fedora platform and Plex assignment; do not apply a plan that would create or replace it. |
| DNS records | `terraform/technitium/internal-dns` defaults target Rocky (`technitium_server_host = "rocky"`, `traefik_host = "rocky"`) | Rocky holds native DNS/listeners and accepted VIPs; 28 December sampled application A records resolve to `.46`; local Technitium state still contains stale `.48` records | Reconcile stale `.48` records to Rocky only through a reviewed provider workflow after fresh DNS backup/restore proof and explicit approval. |
| NetBox remote state | `enable_netbox_remote_state = false` in the recorded private Proxmox context | No live provider contact during reconciliation | Re-enable only for an authorised read-only plan with an approved snapshot path and no state writes. |

### Legacy DNS rollback configuration

Native Technitium remains the selected Rocky DNS implementation through
`tags_technitium_native`. Keep the legacy primary disabled during normal
operation; its retained declaration is not a second production DNS instance.

In the current catalogue, the primary's `deploy.hosts` is
`services_controller_host`, not `services_plex_host`. With Rocky as controller,
its Podman dispatch host is Rocky, and its `PUID`, `PGID`, directory path and
`/etc/dns` config bind source also resolve from Rocky's controller hostvars.
`services_plex_host` selects the containerised **secondary** and supplies that
target's identity and paths. Neither a host limit nor naming the disabled
primary re-enables it or rewrites these values.

An approved rollback must explicitly re-enable
`technitium:technitium_primary`, set its `deploy.hosts` to the intended source
host, and override its environment `PUID`/`PGID`, `paths` and
`volumes.config.source` with that host's reviewed identity and preserved
appdata. Alternatively, a separately reviewed controller rollback can restore
`services_controller_host` to the source, but this also redirects other
controller-bound services and is not a DNS-only change. Do not change
`services_plex_host` to move the primary.

Before any approved deployment, preview the effective base-plus-target
configuration and verify both dispatch placement and all rendered runtime
values against the source. Dispatch/controller validation does not establish
that a bind contains the intended recovery state. Coordinate withdrawal of
the native primary/listeners and VIP ownership so only one primary serves
production DNS, while retaining independent DNS and management access.

The live VM facts above were recorded in the private migration checkpoint
(`rocky-pve-config-private.txt`) and the reconciled operations receipt. This
document intentionally does not contact Proxmox, NetBox or provider APIs.

## Planned offline/read-only validation before any provider change

1. Confirm the accepted Rocky runtime roots appear in generated inventory and
   service catalogue previews using `/mnt/firecuda/appdata` and
   `/mnt/matrix/data`, without mutating NetBox.
2. Verify the committed NetBox locals render the intended host tags, including
   `technitium_native` and retained source-host tags. No `tofu apply` belongs in
   this phase.
3. For the Proxmox root, inspect the current module/state and private inputs and
   prepare an explicit dry-run plan only under separate authorization. The
   accepted `terraform.tfvars` already matches the live Rocky allocation; the plan
   should be empty except for explicitly reviewed drift. Call out any
   replacement, PCI mapping change, scratch-disk change or cloud-init media
   change and stop if a replacement is proposed.
4. Preserve the completed 26 December [Rocky VM9100 reboot acceptance](rocky-reboot-acceptance.md)
   result and the separately approved `onboot=1` state. Do not rerun the accepted
   reboot or alter `vm_on_boot`, protection, PCI mappings or scratch disk without
   new evidence and explicit approval. Keep VM100 and VM104 configuration and
   power state unchanged until the ordered retirement gates approve each step.
5. Preserve both source VMs, VM100/VM104 disks and snapshots, all five
   pre-cutover snapshots, original Unraid USB, recovery repositories and 52 held
   legacy inode classes throughout. Keep `device_roles_storage`, legacy tags and
   source management records until their managed cleanup completes. No source
   retirement is authorized here.

## Rollback and safety boundary

- Repository-only changes in the stacked reconciliation PRs are reversible by
  revert; they do not contact providers.
- A future NetBox tag/root update requires a captured pre-change snapshot and
  generated inventory comparison; DNS changes additionally require DNS
  backup/restore validation.
- A future OpenTofu plan/apply requires preserved state/plan artifacts and must
  not run destructive operations or alter source VMs, Proxmox storage mappings or
  backups without explicit approval.
