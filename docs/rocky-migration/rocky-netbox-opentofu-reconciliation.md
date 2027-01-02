# Rocky NetBox and OpenTofu reconciliation plan

This is a comparison, planning and completion record. Gate A custom firewall
retirement completed on 28 December 2026. Gate B preparation capture and
read-only plans completed on 28 December 2026 without changing NetBox, OpenTofu
state, Proxmox VM configuration, VM100/VM104, cloud-init media, snapshots or
DNS records. The separately approved Gate B provider output-only update and
workstation/Adminer operations completed on 29 December 2026; see the live
completion record below and [Rocky source infrastructure retirement](rocky-source-retirement.md).
Gate C completed on 29 December 2026 (see the Gate C completion record and
[Rocky DNS, Keepalived and Technitium reconciliation](rocky-dns-reconciliation.md));
Gates D through F remain unapproved. Apply any provider-side change only after
separate explicit authorization and a reviewed dry run (`tofu plan`) with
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
| Controller/Swarm tag ownership | Rocky has `service_controller`; the controller tag is removed from mgt. Legacy source tags remain pending cleanup | 29 December inventory has `tags_service_controller` only on Rocky; `tags_keepalived` on dns03, Plex and Rocky only (mgt `keepalived` removed by Gate C/PR #851); `tags_swarm` still on mgt and Unraid, manager on mgt and worker on Unraid; legacy haproxy/dns/swarm tags remain on source hosts | Preserve remaining legacy identities until later approved cleanup; review Swarm worker/manager and other legacy tag removal only in approved cleanup. |
| Legacy Technitium primary | The `technitium:technitium_primary` Podman target is disabled. Native DNS and the containerised secondary retain their existing placement. | Rocky provides native DNS; Fedora Plex runs the active containerised secondary. The legacy primary declaration/source state are retained for rollback. | Follow the explicit rollback configuration below; selecting or limiting a source host alone does not change placement or runtime configuration. |
| Fedora platform | NetBox declares `fedora-server-45` and assigns it to `plex`; the existing platform was adopted into state | Fedora Plex is active with the accepted read-only Rocky NFS mount and DNS/VRRP/monitoring/backup functions | Preserve the Fedora platform and Plex assignment; do not apply a plan that would create or replace it. |
| DNS records | `terraform/technitium/internal-dns` defaults target Rocky (`technitium_server_host = "rocky"`, `traefik_host = "rocky"`) | Rocky holds native DNS/listeners and accepted VIPs; 29 December verified all 45 managed application A records resolve to `.46` through both VIPs and all peers; Gate C reconciled authoritative state by `state rm` + import of the same 45 addresses from live `.46` records | Full-refresh plan is 46/46 no-op resources with no output changes; state lineage/serial and `Tofu`/cluster tokens preserved; no live DNS record mutation occurred. |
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

## Gate B preparation capture and read-only plan results (28 December 2026)

Synchronised against `origin/main` (`89c7f0f5`) and PR #827
(`e084cec2`) before capture. Unrelated branches, worktrees and uncommitted
changes were preserved. The authoritative local OpenTofu states and private
inputs were located in the operator workstation checkout on **Blacktop**
(`hostname=blacktop`); copies and hashes were captured privately outside Git
and the originals were verified unchanged after all read-only plans. No
OpenTofu state write, provider mutation, DNS change, reboot or source-VM
change was performed.

State ownership confirmation: Blacktop owns the local state files for these
roots (`terraform/netbox`, `terraform/proxmox/vms/rocky`,
`terraform/proxmox/containers/dns03`,
`terraform/proxmox/mappings/resources`, `terraform/proxmox/settings/pve1`,
`terraform/proxmox/vms/fedora`, `terraform/technitium/internal-dns`). The
`opentofu_primary_manager` variable is an Ansible delegation target for
Proxmox API account tasks, not the state store; repository preparation now
resolves it from `services_controller_host` while keeping the legacy variable
name as a compatibility alias. State ownership was not moved.

Live NetBox capture (4.7.5) confirmed 12 devices, the
`fedora-server-45` platform assigned only to Plex, 21 tags with
`service_controller` only on Rocky, one services config context and 10 device
custom fields; Rocky retains `/mnt/firecuda/appdata` and `/mnt/matrix/data`.
Live Proxmox capture confirmed one online node (`pve1`) with VM100 stopped,
VM104 running, LXC253 `dns03` running, templates 9003–9005, VM9100 `rocky`
running, pg95–pg97 running and VM9300 `molecule-controller` running; no Fedora
VM9101 exists.

### Read-only plan disposition

| Root | Read-only result | Disposition |
| --- | --- | --- |
| `terraform/netbox` | Original plan: zero resource changes and zero output changes. After the repository controller-output correction: zero resource changes, one output-only update (`dns_ips.dns01` follows the unique `service_controller` host instead of legacy `mgt`). | Proposed output-only provider/state update requires approval; no NetBox resource change. Rollback is the captured pre-change state plus reverting the output expression. |
| `terraform/proxmox/vms/rocky` | No changes. Live VM9100 matches accepted configuration: 8 cores, 28672 MiB, on-boot enabled, 64 GiB boot disk, 8 GiB `PHASE1ZFS9100` scratch disk, `UnRaid-Cache`/`UnRaid-HBA`/`UnRaid-NIC` PCI mappings and `vmbr1` preserved. Guest read-only verification confirmed 8 vCPU, ~27.1 GiB RAM, `zfs_arc_max` = 6442450944 bytes (6 GiB), both storage roots mounted and active boot/DNS/VRRP/NFS services. | No provider change. Preserve exactly. |
| `terraform/proxmox/mappings/resources` | No changes. `UnRaid-HBA`, `UnRaid-NIC`, `UnRaid-Cache` PCI mappings and `UnRaid-Boot` USB mapping match live Proxmox. | No provider change. Preserve. |
| `terraform/proxmox/containers/dns03` | Initial plan proposed destroy/recreate replacement because live root disk datastore is `local-lvm` while the repository default resolved to `local-zfs`. Replacement was stopped at plan review; no apply. Adding `container_storage = "local-lvm"` to the root's tracked tfvars aligns the repository with the accepted live container; re-plan is a complete no-op. | Repository-only correction committed; no provider replacement or provider change. Preserve dns03. |
| `terraform/proxmox/settings/pve1` | Two in-place updates, no replacement: node DNS currently uses Tailscale DNS/search (`100.100.100.100`, `fd7a:115c:a1e0::53`, `magpie-hexatonic.ts.net cluster.skynet`) rather than internal-zone VIP DNS (`.53`/`.54`, `int.nosugarmaxtaste.com`), and `/etc/hosts` uses `pve1.cluster.skynet` rather than `pve1.int.nosugarmaxtaste.com`. | Cosmetic/stale node settings drift, not required to remove mgt management dependency; do not apply in Gate B. Any later in-place update needs separate approval and captured `/nodes/pve1/dns` and `/nodes/pve1/hosts` rollback copies. |
| `terraform/proxmox/vms/fedora` | State contains zero resources; ignored placeholder tfvars points at VMID 9101/template 9005; plan proposes creating a snippet and a new VM. No VM9101 exists on pve1. | Do not apply. Preserve the existing Fedora Server 45 Plex platform assignment and active Plex/DNS/VRRP/monitoring/backup services; treat this root as an unapplied placeholder needing a separate design decision. |
| `terraform/proxmox/vms/unraid` | No local state exists; live VM100 is stopped with protection and accepted boot/USB/PCI layout. Repository tfvars differs from the live source VM. | No plan/apply/import/state write. Preserve VM100, source disks, snapshots and recovery material. |
| `terraform/technitium/internal-dns` | State still contains 45 A records at `192.168.80.48` and outputs `technitium_server`/`traefik_ipv4` at `.48`; repository targets Rocky `.46`. On 29 December direct LAN port 5380 remained refused; an authenticated read-only plan through a temporary loopback SSH tunnel succeeded, kept state unchanged, and showed zone no-op plus 45 record **creates** (not in-place updates), while live DNS serves all 45 records at `.46`. | No DNS change was applied. Do not apply the create-only plan; Gate C requires private state/provider reconciliation, fresh backup/restore proof and explicit approval. |

### Repository preparation completed

- `ansible/group_vars/all/opentofu.yml`, `ansible/roles/opentofu/defaults/main.yml`
  and `ansible/roles/opentofu/tasks/sub_tasks/pve_user.yml`: Proxmox API
  bootstrap delegation now follows inventory-discovered
  `services_controller_host` through canonical `opentofu_controller_host`,
  retaining `opentofu_primary_manager` as a compatibility alias/override.
- `ansible/inventory/netbox-bootstrap.yml.sample`, affected operator docs
  (`docs/cheat_sheets/workstation-setup.md`, `docs/cheat_sheets/skynet.md`,
  `docs/ansible/netbox.md`) and the Skynet wrapper template now describe and
  target the retained controller host (`rocky`) with the accepted controller
  UID/GID and `/mnt/firecuda/appdata` + `/mnt/matrix/data` roots. The private
  `ansible/inventory/netbox-bootstrap.yml` still targets legacy `mgt`; a
  prepared controller-targeted replacement was captured privately for
  operator approval, and refreshing the installed Skynet wrapper remains a
  separate approved workstation step.
- `ansible/netbox.yml.sample` default SSH user fallback is now `rocky`
  instead of legacy `mgt`.
- `ansible/roles/native_services/tasks/forgejo_runner_validate.yml` replaces
  the legacy hostname list with runtime-neutral controller/inventory-role
  guards (rejects the discovered service controller, workstation, hypervisor
  and application-role hosts) while retaining the dedicated runner host/tag
  requirement.
- `terraform/netbox/locals.tf` and `outputs.tf` derive `dns_ips.dns01` from
  the unique `service_controller`-tagged host rather than a hard-coded `mgt`
  key; the output-only plan is listed for approval above.
- `terraform/proxmox/containers/dns03/terraform.tfvars` pins the accepted
  `local-lvm` root disk datastore, eliminating the destructive replacement
  plan.
- `terraform/proxmox/vms/rocky/variables.tf` and
  `terraform/proxmox/vms/fedora/variables.tf` replace the single legacy
  `mgt` name guard with reserved managed-host collision lists (retaining the
  source host reservation and current managed hosts), with regression
  coverage; accepted Rocky/Fedora names remain valid.
- Naming reconciliation retained installed runtime identities and rollback
  boundaries unchanged: `/etc/skynet-mgt-firewall` and
  `skynet-mgt-firewall.service`, `mgt-services` network, `alloy-mgt`,
  `mgt` service targets/ACLs/profile names, `host_vars/mgt.yml`,
  `docker_swarm_primary_manager: mgt` (until Gate D), historical migration
  documents, source VM/rollback records and the retained `mgt` NetBox host
  entry (until Gate E).
- Focused validation passed: OpenTofu formatting, validation and read-only
  plans in private copies; focused NetBox bootstrap/inventory/host-contract,
  OpenTofu role and native runner tests; Ruff check/format; ansible-lint on
  changed Ansible paths; offline playbook syntax check. No state file in the
  operator checkout changed.

### Private configuration and provider endpoint findings

- Active NetBox endpoint resolves to Rocky `192.168.80.46`; Proxmox API
  endpoint is pve1 `192.168.80.80`. The existing Proxmox CA file validates the
  pve1 API certificate, so read-only plans for
  `vms/rocky`, `mappings/resources` and `settings/pve1` succeeded without
  disabling TLS verification. `containers/dns03` retains its tracked
  temporary `pm_tls_insecure = true` setting.
- The previous private static NetBox bootstrap inventory had host `mgt`, user
  `mgt`, Tailscale SSH address `100.70.162.91`, LAN `192.168.80.48`; it was
  captured before replacement. On 29 December 2026 the operator-approved
  controller-targeted replacement (`rocky`, Rocky's numeric addresses,
  accepted roots/IDs) was installed privately after backing up the old file;
  its parsed inventory was verified. The old file remains available for
  rollback until source-retirement gates complete.
- `mgt` remains in the retained NetBox inventory, `host_vars/mgt.yml`, SSH
  rollback access and historical records while VM104/source retention
  continues; removing those entries remains Gate E/F work, not a Gate B
  prerequisite.

### Gate B approved changes and live completion (29 December 2026)

The operator approved only the NetBox output-only update and the documented
workstation/Adminer provider steps after the 28 December preparation review.

1. **NetBox output-only update completed:** the fresh plan from the
   authoritative local state showed 114 `no-op` resource changes and only the
   `dns_ips.dns01` output `192.168.80.48 -> 192.168.80.46`. The saved plan
   applied with `0 added, 0 changed, 0 destroyed`; the post-apply plan reports
   no changes. Pre-change state/backups and hashes remain preserved privately.
   Rollback is the captured pre-change state and a reviewed output-expression
   revert; no NetBox resource was added, changed, replaced or destroyed.
2. **Private workstation updates completed:** the previous private
   `ansible/inventory/netbox-bootstrap.yml` was backed up and the Rocky-targeted
   inventory was installed and parsed. The installed Skynet wrapper was
   refreshed through the supported workstation role after backing up the prior
   wrapper. Both changes retain private rollback copies.
3. **Rocky delegated Proxmox tooling verified and repaired:** the pve-user run
   delegated from `pve1` to Rocky (`100.84.69.28`) and created the root-owned
   `/usr/local/libexec/skynet-proxmox-venv` (`proxmoxer 2.3.0`,
   `requests 2.34.2`). The run unexpectedly rotated the
   `terraform@pve!terraform-token` secret while stdin was non-interactive; the
   newly created token was captured directly without logging, replaced in all
   twelve private Proxmox `secrets.auto.tfvars` copies, and verified by read-only
   PVE API authentication HTTP 200. The prior private files are retained as
   private audit backups; the old token is invalid and not a usable rollback.
   No Proxmox VM, storage, PCI or mapping state was changed by this step.
4. **Adminer scoped provider access completed:** `skynet deploy adminer`
   contributed only the exact `podman-adminer` rootless identity to
   `haproxy/postgres` callers; all 53 endpoints and all existing callers and
   contracts are unchanged. The qualified handshake to protected
   `192.168.80.46:5432` passed with an owned allow-counter increase, and a
   repeat run kept the normalized policy unchanged apart from its fresh
   per-operation token UUID. No database credentials, authentication, HBA or
   privileges changed. Rollback is the reviewed declaration revert plus
   supported redeploy/access withdrawal, not a whole-policy snapshot restore.
5. **Gate B acceptance evidence:** managed firewall policy audit passed
   (`compliant: true`, families `[4, 6]`, `pending: []`,
   `rules_compliant: true`), Rocky had no failed system units, the ZFS pools and
   required services were active, sampled application routes returned HTTP 200,
   both DNS VIPs served matching answers, monitoring had only the expected
   sleeping-workstation target down, NFS was read-only/healthy, PostgreSQL was
   leader/streaming with zero lag, backup timers/results were healthy and a
   fresh protected-repository restore validation passed, and the Forgejo
   runner was active with HTTP 200 connectivity. No Gate C DNS/VRRP change,
   provider resource change or source shutdown was performed.

### Gate C completion findings (29 December 2026)

- Protected Technitium API connectivity was verified through loopback-only SSH
  tunnels (no firewall exposure). The installed provider `0.4.0` matches A
  records in `Read` by `domain` + `ip_address`; the old `.48` state identities
  no longer matched live `.46` records, producing 45 creates under normal
  refresh. Authoritative reconciliation removed only the 45 stale state
  instances and imported the same 45 addresses from the live `.46` records:
  lineage preserved, serial 34 → 80, 45 records/unchanged zone, derived `.46`
  outputs with no tunnel address, and a full-refresh 46/46 no-op resource plan
  with four no-op outputs. Live records/TTL/SOA remained unchanged and the
  temporary override/tunnel were removed.
- NetBox PR #851 merged as `436c873b`; the reviewed single-device provider
  update removed only `keepalived` from mgt, preserved all other tags, and
  generated inventory now has `tags_keepalived = dns03, plex, rocky`.
- Gate C DNS/VRRP withdrawal, firewalld cleanup, mgt Keepalived disable and
  final acceptance are recorded in
  [Rocky DNS, Keepalived and Technitium reconciliation](rocky-dns-reconciliation.md).
  The `HomePage` API token remains referenced by the migrated Homepage widget
  and was retained rather than revoked.

### Remaining acceptance requirements

- **Adminer authenticated database acceptance:** the scoped firewall/rootless
  caller path and qualified TCP handshake are applied and verified. An
  authenticated read-only query using operator-supplied database credentials
  remains a separate operator acceptance check; no database credentials or
  privileges were changed. Do not broaden firewall/database access.
- **Gate D dormant Swarm/legacy mgt withdrawal:** plan prepared but not
  executed; see [Rocky Gate D withdrawal plan](rocky-gate-d-withdrawal-plan.md).
- **Other accepted gates:** post-Gate-A reboot validation, authenticated IRC
  sessions, UniFi update-policy management, Gate E legacy inventory cleanup
  and Gate F VM104 shutdown remain pending separate approvals. Keep legacy mgt
  recovery access/records and recovery artifacts until those gates complete.

## Rollback and safety boundary

- Repository-only changes in the stacked reconciliation PRs are reversible by
  revert; they do not contact providers.
- A future NetBox tag/root update requires a captured pre-change snapshot and
  generated inventory comparison; DNS changes additionally require DNS
  backup/restore validation.
- A future OpenTofu plan/apply requires preserved state/plan artifacts and must
  not run destructive operations or alter source VMs, Proxmox storage mappings or
  backups without explicit approval.
