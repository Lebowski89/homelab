# Rocky NetBox and OpenTofu reconciliation plan

This is a read-only comparison and planning record. It does not change NetBox,
OpenTofu state, Proxmox VM configuration, VM100/VM104, cloud-init media,
snapshots or DNS records. Apply any provider-side change only after separate
explicit authorization and a reviewed dry run (`tofu plan`) with preserved
rollback material.

## Observed drift

| Area | Repository input/state | Accepted live Rocky state | Required treatment |
| --- | --- | --- | --- |
| Proxmox VM9100 CPU | `terraform/proxmox/vms/rocky/terraform.tfvars`: `vm_cpu_cores = 4` | 8 cores | Change only in a reviewed Proxmox reconciliation with a plan proving no replacement/disk/PCI side effects. |
| Proxmox VM9100 memory | `vm_memory_mb = 4096` | 28672 MiB | Same; memory change is not a storage migration and must be applied with explicit authorization. |
| VM9100 boot/power | `vm_started = true`, `vm_on_boot = false`, `vm_protection = false` | Running, `onboot=0`, protection 0 | `onboot` remains false until controlled Rocky reboot acceptance passes. |
| PCI passthrough | No PCI mapping variables/resources in the Rocky root/module | Three live mappings: `UnRaid-Cache`, `UnRaid-HBA`, `UnRaid-NIC` | Do not synthesize mappings or apply; model/import would be a separate reviewed hardware transition preserving exclusive ownership and console access. |
| Scratch disk | No `scsi1` declaration in the module | 8 GiB `local-lvm:vm-9100-disk-2`, serial `PHASE1ZFS9100` | Decide explicit retention/detach disposition before any plan/apply; never remove it as cleanup without backup/approval. |
| Rocky NetBox `container_host_appdata_root` | Repository private input sample sets `/opt`; recorded runtime/private NetBox drift is `/opt` | Accepted runtime `/mnt/firecuda/appdata` | Set through the approved NetBox provider workflow; verify generated inventory renders `/mnt/firecuda/appdata`. |
| Rocky NetBox `container_host_data_root` | Repository private input sample sets `/mnt/matrix/data`; recorded runtime/private NetBox drift is `/opt` | Accepted runtime `/mnt/matrix/data` | Set through the approved NetBox provider workflow together with the appdata root. |
| Rocky native tags | `terraform/netbox/locals.tf` now declares `technitium_native` in addition to `keepalived`, DNS and container tags | Live host belongs to native Technitium/Keepalived roles; NetBox provider snapshot lacks the tag until applied | Apply repository tag change under provider authorization, then verify `tags_technitium_native` includes Rocky and generated `skynet limit rocky check technitium-native` selects it. |
| Controller/Swarm tag ownership | Rocky has `service_controller` and `technitium_native`; the controller tag is removed from mgt | NetBox returned Rocky as the sole `service_controller` on 26 December 2026 | Review Swarm worker and manager placement separately before source retirement. |
| Legacy Technitium primary | The `technitium:technitium_primary` Podman target is disabled. Native DNS and the containerised secondary retain their existing placement. | Rocky provides native DNS. The legacy declaration and source state are retained for rollback. | Follow the explicit rollback configuration below; selecting or limiting to a source host alone does not change placement or runtime configuration. |
| Fedora platform | NetBox declares `fedora-server-45` and assigns it to `plex` | NetBox already has the platform and its `plex` assignment. The existing local state has the device assignment but no managed platform resource. | Follow the [Fedora platform adoption procedure](../fedora-media-server.md) before applying a NetBox plan that would otherwise create the existing platform. |
| DNS records | Terraform/NetBox DNS records still reference the pre-cutover primary | Rocky holds DNS native service/listeners and accepted VIPs; DNS sync/records remain under source-retirement decision | Reconcile `.48 -> .46` only through a reviewed provider workflow after fresh DNS backup/restore proof and explicit approval. |
| NetBox remote state | `enable_netbox_remote_state = false` in the recorded private Proxmox context | No live provider contact during reconciliation | Re-enable only for an authorized read-only plan with approved snapshot path and no state writes. |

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

Read-only Gate B verification of Rocky's actual delegated interpreter
(`/usr/bin/python3`, Python 3.12) found `requests` present and `proxmoxer`
missing. The OpenTofu role now provisions a root-owned managed virtualenv on the
delegated controller from the pinned controller dependencies before running
`community.proxmox` modules; no package was installed during repository-only
validation.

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
   prepare an explicit dry-run plan only under separate authorization. The plan
   must show exact in-place CPU/memory changes and explicitly call out any
   replacement, PCI mapping change, scratch-disk change or cloud-init media
   change; stop and review if replacement is proposed.
4. Confirm VM9100 `onboot` remains disabled until a controlled reboot passes
   the [Rocky VM9100 reboot acceptance test](rocky-reboot-acceptance.md) after
   the [Gate 0 backup and boot bootstrap](rocky-gate0-preparation.md)
    prerequisites. The 25 December attempt failed; rerun the full acceptance
    after remediation. Any change to `vm_on_boot`, `onboot`, protection or
    scratch disk needs its own approval.
5. Preserve both source VMs, VM100/VM104 snapshots, original Unraid USB,
   recovery repositories and 52 held legacy inode classes throughout. No source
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
