# Rocky source infrastructure retirement

This checklist starts from the 26 December 2026 production acceptance. VM100
was stopped and VM104 was running. Rocky was the sole NetBox service controller.
The operator retained all eight legacy applications for managed Podman migration.
Preserve source data and keep every live dependency in service until its Rocky
replacement is accepted. VM9100's controlled reboot acceptance passed on
26 December and the separately approved saved plan enabled automatic startup
(`onboot=1`). VM100 and VM104 retained their original configuration and power
state throughout the closeout; no source VM, disk, snapshot, NetBox or OpenTofu
state, DNS/VRRP record, recovery repository or active custom firewall guard was
removed. Live changes were limited to the documented managed firewall
transitions, accepted UniFi/controller evidence, clearing the abandoned
reservation and the approved Gate B output-only/workstation/Adminer operations
recorded below.

**29 December closeout status: NO-GO for retiring VM104/VM100 yet; Gate A,
Gate B, Gate C and Gate D complete; Gate E plan prepared but not executed.**
PR #848 (accepted pins, deferred UniFi update-policy handling and managed
firewall proofs) merged as `a8dc8066`; PR #849 (legacy worker decoupling and
source preparation) merged as `89c7f0f5`; PR #850 (Rocky controller and
Adminer provider preparation) merged as `8e7a6c52`; PR #851 (mgt `keepalived`
tag removal) merged as `436c873b`. Draft PR #827 carries this retirement
runbook and carries Gate B/C/D completion and the Gate E final cleanup plan. A read-only
refresh at **2026-12-28 21:46 AEDT** confirmed the accepted boot, backup,
firewall, Molecule and application states below remained in place. The approved
**Gate A** retirement completed on **28 December 2026 at 22:28 AEDT**: the
redundant NetBox, Infisical and Traefik custom firewall guards and their six
legacy `60-skynet-*.conf` drop-ins were archived and retired in order, managed
firewall protection and fail-closed startup ordering were preserved, no
application or user manager restarted, and the PostgreSQL guard artifacts
remain preserved and disabled/inactive. **Gate B preparation** captured NetBox,
Proxmox, OpenTofu state/private inputs and read-only plans; repository-only
changes removed remaining mgt delegation/static-inventory dependencies and
aligned dns03 storage to eliminate a replacement plan.

**Gate B approved operations completed on 29 December 2026:** the fresh
NetBox plan showed 114 no-op resources and only the `dns_ips.dns01` output
`.48 -> .46`; that output-only state update applied with zero resource changes
and a no-change follow-up plan. The prepared Rocky-targeted private NetBox
bootstrap inventory was installed after backing up the mgt inventory, and the
installed Skynet wrapper was refreshed through the workstation role with a
rollback copy. Rocky's root-owned managed Proxmox client tooling
(`/usr/local/libexec/skynet-proxmox-venv`, `proxmoxer 2.3.0`,
`requests 2.34.2`) was provisioned through delegated execution. The pve-user
run unexpectedly rotated the `terraform@pve!terraform-token` secret; the new
token was captured without logging, updated in all twelve private Proxmox
secret inputs, and verified by read-only API authentication HTTP 200; the old
token is invalid and the prior private files remain as audit backups. Adminer's
exact `podman-adminer` rootless caller was added to the protected Rocky HAProxy
PostgreSQL publication only, with qualified handshake/counter verification and
unchanged DB auth/privileges. Gate B acceptance checks passed for firewall
compliance, application health, DNS/VRRP answers, monitoring (only the expected
sleeping-workstation target down), NFS, PostgreSQL streaming, backup timers and
fresh restore validation, Forgejo runner connectivity and firewall regression.
**Gate C completed on 29 December 2026:** authoritative Technitium state was
reconciled by removing only the 45 stale record instances and importing the
same 45 addresses from the live `.46` records (lineage preserved, serial 34 →
80, full-refresh 46/46 no-op resources/four no-op outputs, no live DNS change);
PR #851 merged as `436c873b` and the reviewed NetBox update removed only the
mgt `keepalived` tag, leaving `tags_keepalived` on dns03/Plex/Rocky; Rocky,
Plex and dns03 Keepalived configs/VRRP rules and obsolete `.48` firewall
allowances were withdrawn one peer at a time with VIP/DNS verification after
each change (Rocky `.53`, Plex `.54`, dns03 standby); mgt Keepalived was
disabled with config preserved; the migrated Homepage widget still references
the `HomePage` API token so it was retained rather than revoked; final
acceptance passed for all 45 records/TTL 300/SOA 148 through both VIPs and all
three peers, unchanged certificate/SPKI baselines, VRRP/health scripts,
firewall compliance, monitoring and nine HTTPS application endpoints. Gate C
made no source-VM shutdown, disk/snapshot removal, reboot, Patroni HBA, Swarm
or monitoring cleanup mutation. **Gate D completed on 29 December 2026:** the
approved mgt-only withdrawal captured and verified a stopped-Docker private
pre-removal Swarm archive (AutoLockManagers=false; no separate unlock key
exists), confirmed zero active clients/database sessions, scaled the two
remaining desired tasks to zero, removed all 23 stacks/26 services plus 12
configs/102 secret definitions through Docker CLI, preserved all eight Docker
volumes and no-prune image/source boundaries, and left Swarm inactive via
`docker swarm leave --force`. Scoped mgt-only removal retired rootless
`podman-haproxy` listeners `.48:5432`/`:18405` and failed `alloy-mgt.service`
with private rollback archives, while preserving active native Alloy/Node
Exporter, inactive rollback units, source accounts/configuration/data and
Docker/Podman images. Gate D acceptance passed for Rocky/Plex PostgreSQL DNS
and VRRP (45/45, TTL 300, SOA 148), Rocky firewall compliance, active app
units, monitoring (77/78 up, expected sleeping blacktop), nine HTTPS endpoints,
Forgejo runner, NFS and backup/restore results; full record is
[Rocky Gate D withdrawal plan](rocky-gate-d-withdrawal-plan.md). Gate E plan
is prepared only in
[Rocky Gate E final cleanup plan](rocky-gate-e-final-cleanup-plan.md) and is
not executed; remaining live mutations still require separate explicit
approvals: Gate E (final inventory, monitoring, HBA `.48` and naming cleanup),
Gate F (final VM104 shutdown), and any post-Gate-A reboot validation.

## Application moves

The mgt Podman application definitions already follow the controller. That
selects Rocky even when its runtime store and appdata are empty. The remaining
legacy Unraid Swarm worker declarations preserve placement against the storage
role for recovery and managed removal. The source dependencies and Rocky
acceptance are recorded below.

| Instance | Source and observed state | Rocky cutover and acceptance |
| --- | --- | --- |
| Adminer | Rocky rootless unit runs the verified 5.5.1 source digest. Traefik serves the same database sign-in form as mgt and direct backend access was rejected. | **Gate B scoped access complete:** Rocky's exact `podman-adminer` rootless identity was added as a PostgreSQL publication caller for the protected Rocky HAProxy endpoint `192.168.80.46:5432`; qualified handshake/counter probes passed and repeat reconciliation kept normalized policy unchanged. No DB credentials or privileges changed. Authenticated read-only query with operator-supplied database credentials remains a separate operator check; do not broaden firewall/database access. |
| Homepage | Rocky runs the preserved source image with the original image asset and restored appdata. Managed templates retain the consolidated Qui and qBittorrent links. Obsidian and MariaDB were retired before the migration. | Private route returned HTTP 200 and direct backend access was blocked. Matching Rocky primary and protected recovery receipts include `appdata/homepage`. Keep the original source capture. |
| Wallos | Rocky runs the verified source digest with restored SQLite database and logos. Private route responded; old mgt writer is stopped with zero desired Swarm replicas. | Matching Rocky primary and protected recovery receipts include `appdata/wallos`. Source backup and configuration remain available for rollback. |
| Autobrr | Rocky runs the restored config and database on the preserved source digest under its dedicated rootless account. Reload-only Patroni HBA entries cover the restored database; managed proxy authentication, ZNC TCP reachability and denial of unlisted database/wrong-role paths were verified. | Managed private HTTPS route returned HTTP/2 200 and direct backend access was denied. Scheduled backup captures `appdata/autobrr`; matching primary and protected receipts include it. Autobrr was active during the 21:46 AEDT refresh. Preserve source appdata and configuration for rollback. |
| The Lounge | Rocky serves restored config on the preserved image. Private route returned HTTP 200 and direct backend access was blocked; old mgt backend is inactive. | Matching primary and protected receipts include `appdata/thelounge`; unit is active with linger. **Unresolved user acceptance gate:** an authenticated user-facing IRC session with an existing client has not been demonstrated. HTTP/UI acceptance is distinct. Preserve config, users and the dedicated private SELinux label and verify after operator supplies an existing client. |
| ZNC | Rocky runs the preserved source image and config; private web route returned HTTP 200. Trusted-LAN TCP 16502 handshake passed and an unrelated local identity was denied. Old Swarm stack has zero desired replicas. | Matching primary and protected receipts include `appdata/znc`; unit is active with linger and listeners remain on `192.168.80.46:16501`/`:16502`. Keep the scoped LAN/autobrr firewalld policy. **Unresolved user acceptance gate:** authenticated IRC network/client login and the Autobrr-to-ZNC end-to-end session have not been validated with existing credentials. |
| UniFi | Old mgt controller is inactive. All seven source binds were restored from the verified archive to canonical FireCuda appdata with matching manifests and private SELinux labels. Accepted legacy image is `ghcr.io/lemker/unifi-os-server:v1.7.0@sha256:a5922924d7408413ebb3312adbbd650a6eef646e22b626899c092970b72322bb`. | Managed rootful `unifi` runs on dedicated `unifi`/`unifi-br0` (`10.89.3.0/24`) with only LAN-private publications 11443/tcp, 8080/tcp, 3478/udp and 10003/udp, private bind labels and accepted image. PR #846 ingress-forward fix and PR #847 rootful `pids_limit: 65536` support are merged and live-verified. Trusted-LAN HTTPS 200, inform HTTP listener, STUN response, both adopted U6+ APs reconnecting to `192.168.80.46` without reset/re-adoption, and outside-LAN/root/direct-bridge denial passed. Network version is accepted `10.6.109-36013-1`; the downloaded 10.6.111 package remains quarantined outside backup paths and the pre-existing cloud association remains enabled/connected. **Automated UniFi application-update policy management was deferred:** the repository does not reproduce the application-owned `firmware.yaml` mutation. The accepted live policy `autoUpdate.includeApplications: false` remains intact and was confirmed again during the 21:46 AEDT refresh. Preserve that policy and firmware state separately and follow [Rocky runtime images](rocky-runtime-images.md). Matching primary/protected receipts include `appdata/unifi-os`; retain staged copy and source archive. |
| Syncthing | Rocky runs recovered source identity and pinned image. UI redirects to Authelia and direct backend access was blocked. Old Unraid stack has zero desired replicas. | Operator approved sharing staying inactive. Preserve separate FireCuda appdata path and absence of configured folders, remote peers, share mounts and peer publications. Matching primary/protected receipts include `appdata/syncthing-production`. |

For each stateful move, identify the authoritative source, verify primary and
protected recovery points, and prove the source image digest. The cached mgt
manifests for Autobrr, The Lounge and ZNC match their historical repository pins;
the captured ZNC configuration also records the matching application version.
Quiesce source writers, restore into each dedicated Rocky identity with scoped
permissions and persistent SELinux policy, preview only the selected host, and
keep the source recoverable while functional and recovery checks pass. If
acceptance fails after transferring writes, reconcile that state before starting
the old writer.

On 26 December the live inventory returned `/opt` for both Rocky storage roots.
The approved NetBox reconciliation set `/mnt/firecuda/appdata` and
`/mnt/matrix/data` through `host_private_values.rocky.custom_fields` in the
state-owning root, and the existing Fedora platform was adopted first to preserve
the Plex assignment. The 28 December inventory confirmed both accepted roots.
Preserve the legacy fallback configuration for rollback.

## Verified closeout evidence (28 December 2026)

- **Boot and VM state.** The 26 December controlled VM9100 reboot acceptance
  passed: `skynet-storage-boot.service` completed `active`/`exited` with
  `Result=success` and `ExecMainStatus=0`; `systemctl is-system-running` reported
  `running` with no failed units; only `firecuda` and `matrix` were imported and
  both were `ONLINE`; all five pre-cutover snapshots remained intact; all
  accepted services were present and Sportarr/Unpackerr automatic startup was
  accepted. The separate approved saved plan changed only VM9100 `onboot` to `1`
  (8 vCPU, 28 GiB, guest ARC limit 6 GiB); VM100 and VM104 configuration and
  power state compared equal before and after. The 21:46 AEDT refresh again
  found Rocky `running` with zero failed units, both pools `ONLINE`, and the five
  snapshots present. `skynet`/`skynetz1` were not accessed and `skynet`/
  `phase1rocky` remained unimported.
- **Recovery and backup evidence.** The 28 December scoped `rocky-apps` publish
  completed at 14:14 AEDT and its protected mirror at 14:16 AEDT with matching
  receipts covering all seven captured paths (`wallos`, `syncthing-production`,
  `thelounge`, `znc`, `homepage`, `autobrr`, `unifi-os`); no pruning or retention
  action ran. The `rocky-apps` full restore and sampled restore passed on
  23 December and maintenance passed on 27 December. The 21:46 AEDT refresh
  confirmed successful publish/mirror metrics, active timers and no failed units
  on Rocky or Fedora Plex; Fedora-media also published successfully on 28
  December at 06:36 AEDT. On pg96 the 28 December logical backup completed at
  14:17 AEDT with 42 databases, the remote upload completed at 15:06 AEDT with
  zero pending uploads, and the backup/upload timers remain active. On pg95 the
  full restore validation passed on 27 December at 18:12 AEDT with 42 databases.
  Keep repository identifiers and recovery point IDs in private evidence only.
- **Managed PostgreSQL provider.** Rocky runs the accepted rootless
  `haproxy:mgt` provider under `podman-haproxy` UID 1001 with the accepted digest,
  read-only config/image, private `192.168.80.46:5432` and `:18405`
  publications, and managed egress limited to UID 1001 for pg95–pg97. The
  superseded custom PostgreSQL nft table is absent; its unit remains
  disabled/inactive with captured artifacts under `/etc/skynet-rocky-postgres/`,
  the deferred transition marker is `accepted`, and the rollback timer is
  inactive. Reload-only HBA entries cover the restored Autobrr database and the
  exact `postgres` maintenance database; no PostgreSQL/Patroni restart occurred.
  Legacy mgt listeners on `192.168.80.48:5432`/`:18405` remain available for
  rollback and must not be interrupted without the separate approval below.
- **Firewall equivalence.** At 21:46 AEDT `policy.py check` still reported
  `compliant: true`, families `[4, 6]`, `pending: []`, `rules_compliant: true`.
  Two consecutive managed applies returned `changed: false` with identical
  normalized IPv4/IPv6 rule hashes and identical policy/helper hashes. The 72
  local/loopback and 18 external LAN/Tailscale probes passed: managed allow
  counters advanced for allowed flows, managed deny counters advanced for denied
  flows, and custom-guard drop counter deltas were zero. `iptables-nft` mangle
  hooks (`-150`) run before the custom filter hooks (`-22/-21/-23`), so the
  managed rules already enforce these paths. NetBox, Infisical and Traefik custom
  units remain enabled/active with their tables loaded; the PostgreSQL custom
  unit remains disabled/inactive. No guard was removed in that preflight. Exact
  procedure and preflight detail are in
  [Rocky firewall reconciliation](rocky-firewall-reconciliation.md).
- **Gate A custom-guard retirement (28 December 2026, 22:18–22:28 AEDT).** The
  first NetBox attempt at 22:00 AEDT stopped the guard and, through six legacy
  `60-skynet-{netbox,infisical,traefik}.conf` drop-ins absent from the original
  procedure, stopped the NetBox rootless managers and containers. The stage
  health check failed; rollback restored and validated guard protection before
  user managers were restarted, and baseline health/policy/probes were
  restored. After recording the incident and corrected procedure in PR #827,
  the operator-approved amended retry confirmed the repository-managed
  `45-skynet-mgt-firewall.conf` `Requires=`/`After=` dependency on
  `skynet-mgt-firewall.service` for all six managers, archived/removed the
  legacy drop-ins, and retired NetBox, Infisical and Traefik in order. Final
  verification found all three custom units/policies/tables and all six legacy
  drop-ins absent; managed policy/helper hashes and all managed drop-ins
  unchanged; `policy.py check` compliant with `pending: []` and apply
  `changed: false`; all applications, listeners, user-manager PIDs/invocation
  IDs and container IDs unchanged from baseline with zero restarts; local
  probes 72/72 and external probes 38/38 with managed counters passing; no
  failed systemd units; system state `running`. PostgreSQL/Patroni was not
  restarted and the PostgreSQL guard unit/policy remain unchanged and
  disabled/inactive with `/etc/skynet-rocky-postgres/` preserved. Persistent
  boot ordering is accepted statically: all six managers require/order after
  `skynet-mgt-firewall.service`, the managed unit orders before all six, and
  no custom guard references remain. Actual boot-time acceptance still
  requires a separately approved Rocky reboot; no reboot was performed.
- **Molecule and CI.** The Molecule controller SSH host key was verified
  independently against the pve1 provisioning snippet and live keyscan
  (`SHA256:FNHljJCCXumdcH0mtUrLIwU6tmd8TRbF9yfJctdpFWQ`); strict pinned SSH
  succeeded with no host-key bypass. After refreshing the locked offline
  collection installation, Forgejo run 26/id58 (`node_exporter` on `rocky102`,
  source `6505afaa`) succeeded in 201 seconds, provisioned and tested disposable
  VM 980001 under allocation `approved-pve1-molecule-980000-980001`
  (`actions=10 successful=10 failed=0`), and retired it with three destroyed
  resources. Runner id 1 (`molecule-pve1-rocky`, v13.2.0) is online/idle; earlier
  failed dispatches remain as history. Temporary Forgejo API tokens were
  deleted, both runner units are inactive on mgt, and no source VM or CI
  credential was retired.
- **Application and host dependency refresh.** Rocky has all eight retained
  applications active: Adminer, Homepage, Wallos, Autobrr, The Lounge, ZNC and
  Syncthing under rootless accounts with `Linger=yes`, and UniFi as the accepted
  rootful service (`pids_limit=65536`, accepted pinned image, running). Native
  `dns.service`, `keepalived.service` and `nfs-server.service` are active.
  Fedora Plex is active with the exact read-only mount
  `192.168.80.46:/mnt/matrix/data/media` (`nfs4`, `ro`), plus active Keepalived,
  Node Exporter, Alloy and Technitium secondary functions; its
  `rocky-apps` mirror timer is active. `mgt` is reachable with no running
  containers, 26 dormant Swarm services, and only the legacy HAProxy ports,
  native Alloy/Node Exporter listeners and dormant manager ports exposed; the
  legacy `alloy-mgt.service` remains failed from 22 December and is not an
  active dependency.

## Unresolved acceptance and deferred work

- **Adminer authenticated SQL acceptance:** Gate B applied and verified the
  exact scoped `podman-adminer` firewall caller to the protected Rocky HAProxy
  PostgreSQL listener `192.168.80.46:5432`, with a counter-backed TCP handshake
  and no database credential/privilege change. An authenticated read-only query
  using operator-supplied credentials remains a separate operator acceptance
  check; do not grant unrestricted database access or broaden firewall rules.
- **Authenticated IRC client access:** The Lounge and ZNC HTTP/UI and backup
  acceptance are complete, and ZNC's TCP 16502 and trusted-LAN path are
  reachable, but authenticated user IRC sessions and the Autobrr-to-ZNC workflow
  still require validation with existing client credentials. Keep the scoped
  firewall rules and private configuration in place until that passes.
- **UniFi application-update policy management:** accepted live
  `autoUpdate.includeApplications: false` remains intact and is recorded as
  deferred repository follow-up in
  [Rocky runtime images](rocky-runtime-images.md). Do not run production image
  upgrades or replace the accepted pinned UniFi image while completing
  retirement.
- **Gate E source cleanup (prepared only):** Gate D removed the dormant Swarm
  metadata/workloads, failed `alloy-mgt.service` and legacy rootless HAProxy
  listeners. Remaining source dependencies are NetBox mgt/Unraid tags/roles
  and source inventory, Prometheus mgt node-exporter/blackbox-icmp targets and
  stale file_sd, native mgt Alloy/Node Exporter, the exact Patroni
  `.48/32 scram-sha-256` HBA rule, obsolete `docker_swarm_primary_manager: mgt`
  coupling and remaining mgt naming. They are not changed yet; follow the
  approved-only sequence in
  [Rocky Gate E final cleanup plan](rocky-gate-e-final-cleanup-plan.md).
- **Post-Gate-A reboot validation:** persistent systemd dependency and ordering
  checks now show all six `user@1021..1026` managers retain only the
  repository-managed `Requires=`/`After=` relationship to
  `skynet-mgt-firewall.service`, the managed unit retains `Before=` for all six,
  and no custom guard unit, legacy drop-in or table remains. Actual boot-time
  convergence must be confirmed in a separately approved Rocky reboot following
  [Rocky VM9100 reboot acceptance](rocky-reboot-acceptance.md); do not reboot as
  part of Gate A or without separate approval.

## Provider and inventory reconciliation plan (no live mutation)

### Retain legacy inventory identities until managed cleanup completes

The 28 December inventory snapshot still has `device_roles_storage` only on
Unraid; `tags_service_controller` only on Rocky; `tags_swarm` on mgt and Unraid
with manager on mgt and worker on Unraid; `tags_haproxy` on mgt, Plex, Rocky and
Unraid; `tags_dns`/`tags_keepalived` on dns03, mgt, Plex and Rocky; and
`tags_technitium_native` on dns03 and Rocky. Keep these identities and every
source tag/role until the corresponding managed worker, firewall, DNS/VRRP and
service cleanup is complete and verified. PR #849 merged the repository's
active-storage contract (`services_storage_inventory_group` on
`tags_service_controller`) while retaining the optional legacy worker group
(`device_roles_storage`) for supported rollback/removal operations; that is not
permission to remove live NetBox identities early.

### NetBox and OpenTofu

- Preserve the accepted Rocky roots `/mnt/firecuda/appdata` and
  `/mnt/matrix/data`. PR #827 corrects the repository sample
  `terraform/netbox/private.auto.tfvars.sample` to the accepted appdata root;
  the 28 December inventory already renders both accepted roots. Revalidate the
  generated inventory before any future provider plan.
- The Fedora platform `fedora-server-45` remains assigned to Plex; preserve its
  active Plex, DNS, VRRP, monitoring and backup functions. Keep dns03 LXC 253 as
  an active peer.
- `terraform/proxmox/vms/rocky/terraform.tfvars` now matches the accepted live
  VM9100 allocation: 8 vCPU, 28672 MiB, `vm_on_boot = true`,
  `vm_protection = false`. Do not apply a plan merely to normalize module
  defaults or rerun the completed `onboot` change. Any future plan must prove no
  VM replacement, disk change, cloud-init media change or PCI change.
- Preserve the three live Rocky PCI mappings `UnRaid-Cache`, `UnRaid-HBA` and
  `UnRaid-NIC` and their mapping resources under `terraform/proxmox/mappings`;
  Rocky uses them and they are not removal candidates. Keep the 8 GiB
  `PHASE1ZFS9100` rehearsal disk as an explicit retention decision until a
  separate approved disposition.
- Record the existing repository/state findings as rollback inputs: VM104 is
  unmanaged by repository/state, no local state exists for
  `terraform/proxmox/vms/unraid`, and VM100 configuration differs from its
  tfvars. Do not delete or rewrite state for source VMs. Re-enable
  `enable_netbox_remote_state` only for an authorised read-only plan with an
  approved snapshot path. Apply provider changes only after explicit approval
  and after capturing NetBox/OpenTofu state, private inputs and generated
  inventory; stop on any replacement or destructive plan and roll back from
  the captured state.
- **Gate B preparation (28 December 2026; no provider mutation):** captured
  current NetBox, Proxmox, OpenTofu state and private inputs privately and
  confirmed **Blacktop** is the authoritative local state owner for the
  NetBox/Proxmox/Technitium roots; originals were hash-verified unchanged.
  Full capture and read-only plan evidence is recorded in
  [Rocky NetBox and OpenTofu reconciliation](rocky-netbox-opentofu-reconciliation.md).
  Read-only results: NetBox had zero resource drift and now has only a proposed
  output-only `dns_ips.dns01` correction following the unique
  `service_controller` host; `vms/rocky` and `mappings/resources` are no-change
  and preserve 8 vCPU, 28672 MiB, 6 GiB ARC, boot/scratch disks, on-boot and
  the three UnRaid PCI mappings; `dns03` initially proposed replacement because
  the repository default used `local-zfs` while the accepted live root disk is
  `local-lvm`; pinning `container_storage = "local-lvm"` in tracked tfvars made
  the plan a no-op with no provider change; `settings/pve1` showed two
  in-place cosmetic DNS/hosts edits (not required, left unapplied);
  `vms/fedora` has empty state/placeholder tfvars and proposed creation (not
  applied; preserve existing Fedora Server 45 Plex assignment/services);
  `vms/unraid` has no local state and was left untouched; stale Technitium
  internal-DNS state still points at `.48` and port 5380 was unreachable from
  the workstation, leaving that drift for Gate C with fresh DNS backup/restore
  proof.
- **Gate B live completion (29 December 2026):** applied only the approved
  NetBox output-only plan (`dns_ips.dns01 -> .46`, zero resource changes; no
  change on re-plan); backed up and installed the Rocky private bootstrap
  inventory; refreshed the Skynet wrapper via workstation role; provisioned
  Rocky's managed Proxmox tooling through delegated execution and recovered the
  unexpectedly rotated Proxmox token into all private secret inputs without
  logging; and applied/verified Adminer's scoped protected PostgreSQL firewall
  caller with unchanged DB auth/privileges. Full acceptance evidence and
  rollback artifacts are captured privately and summarized in
  [Rocky NetBox and OpenTofu reconciliation](rocky-netbox-opentofu-reconciliation.md).
  **Gate C completed on 29 December 2026:** authoritative Technitium state
  reconciliation removed only the 45 stale record instances and imported the
  same 45 resource addresses from the existing live `.46` records (lineage
  preserved, serial 34 → 80, 45 records/TTL 300/zone preserved, no tunnel
  address in state, full-refresh 46/46 no-op resources and four no-op outputs,
  live SOA 148 and all 45 answers unchanged). PR #851 merged as `436c873b`;
  the reviewed NetBox plan changed only `netbox_device.hosts["mgt"]`, removing
  only `keepalived` and preserving all other tags; generated inventory
  confirmed `tags_keepalived` is dns03, Plex and Rocky only. Rocky, Plex and
  dns03 were withdrawn from mgt `.48` one peer at a time with configuration
  validation and verified VIP/authoritative DNS continuity; Rocky owns `.53`,
  Plex owns `.54`, dns03 remains standby. Obsolete `.48` firewall allowances
  were removed from Rocky (VRRP + 53443), Plex (VRRP + 9100 + active
  `skn-host-dc36070e` 53443 policy) and confirmed absent on dns03; managed
  Rocky firewall policy/helper remain unchanged and compliant. Inactive mgt
  Keepalived was disabled while its configuration was preserved. The migrated
  Homepage Technitium widget still references the `HomePage` API token at
  `192.168.80.46:5380`, so that token was retained and documented for later
  reconciliation (not revoked); `Tofu` and cluster `skynet` tokens remain
  intact. Final acceptance passed for all 45 records through both VIPs and all
  three peers (TTL 300, SOA 148), unchanged TLS fingerprint/SPKI baselines,
  VRRP/health scripts, firewall compliance, monitoring (77/78 up, only expected
  sleeping blacktop) and all nine sampled HTTPS application endpoints HTTP
  200. The complete record is in
  [Rocky DNS, Keepalived and Technitium reconciliation](rocky-dns-reconciliation.md).
  **Gate D completed on 29 December 2026**; execution, rollback and acceptance
  evidence is recorded in
  [Rocky Gate D withdrawal plan](rocky-gate-d-withdrawal-plan.md).
- **Repository management-dependency cleanup:** `opentofu_primary_manager`
  now resolves from inventory-discovered `services_controller_host` and the role
  uses canonical `opentofu_controller_host` with legacy override compatibility;
  the static NetBox bootstrap sample/docs/Skynet template target the retained
  controller (`rocky`) and preserve accepted controller roots, and a private
  controller-targeted inventory replacement was prepared for approval without
  overwriting the existing private file; `ansible/netbox.yml.sample` fallback
  user is `rocky`; the Forgejo runner host guard uses controller/inventory roles
  instead of a legacy hostname list; `terraform/netbox/outputs.tf` derives the
  primary DNS node from the `service_controller` tag. Installed runtime
  identities, compatibility names and rollback artifacts were preserved.
  Gate D is now complete, so the remaining `docker_swarm_primary_manager: mgt`
  coupling and `host_vars/mgt.yml`/NetBox mgt inventory/SSH records are Gate E
  cleanup candidates under
  [Rocky Gate E final cleanup plan](rocky-gate-e-final-cleanup-plan.md).

### DNS, VIPs and VRRP

- Gate C completed on 29 December 2026: Rocky owns `.53`, Plex owns `.54`,
  dns03 is enabled/active standby with no VIP, and mgt Keepalived is
  disabled/inactive with no VIP or port 53. Rocky/Plex/dns03 Keepalived configs
  contain no `.48` peer; Rocky/Plex/dns03 health scripts pass. All 45 managed
  application A records resolve to `192.168.80.46` with TTL 300 and SOA serial
  148 through both VIPs and directly through Rocky `.46`, Plex `.59` and dns03
  `.81` (45/45 each). Cert fingerprints/SPKI hashes match pre-change baseline.
- Authoritative Technitium state reconciliation removed only the 45 stale
  `.48` record instances and imported the same 45 addresses from live `.46`
  records: lineage preserved, serial 34 → 80, 45 records/TTL 300/zone preserved,
  derived `.46` outputs, no tunnel address in state/outputs, and full-refresh
  46/46 resource no-op plan with four output no-ops. Live DNS remained unchanged;
  temporary tunnel/provider override were removed. No pre-reconciliation create
  or update plan was applied.
- Gate C backup/recovery proof: latest protected `rocky-apps` recovery point
  (`2026-12-28T18:40:39Z`) was sampled-restored successfully at
  `2026-12-29T02:39:40Z`; isolated native-config export restore verified 174
  `etc/dns/*`, 2 `etc/keepalived/*`, 167 DNS config files, 7 zone files and
  key files non-empty. Private scoped rollback captures for Rocky, dns03, Plex
  and mgt match preserved Keepalived files; mgt config hash preserved.
- Technitium supported API reports only `dns01.skynet` `.46` (Primary),
  `dns02.skynet` `.59` (Secondary) and `dns03.skynet` `.81` (Secondary), all
  connected; no mgt/.48 node. Sessions show `Tofu`, cluster `skynet`, and the
  `HomePage` API token. The migrated Homepage Technitium widget still references
  the `HomePage` token at `http://192.168.80.46:5380`, so it was retained (not
  revoked) and documented for later reconciliation; `Tofu`/`skynet` intact.
- PR #851 merged (`436c873b`); reviewed NetBox apply changed only
  `netbox_device.hosts["mgt"]` removing only `keepalived` (`0 add, 1 change,
  0 destroy`) and generated inventory has `tags_keepalived` = dns03, Plex,
  Rocky. Obsolete `.48` firewall allowances removed from Rocky (VRRP + 53443)
  and Plex (VRRP + 9100 + active `skn-host-dc36070e` 53443 policy); dns03 has
  none; managed Rocky firewall policy/helper unchanged and compliant.
- Remaining `.48`/legacy consumers outside Gate C are NetBox mgt device/tags,
  Prometheus mgt targets, Patroni `.48/32` HBA trust, mgt legacy rootless
  HAProxy listeners 5432/18405, dormant Swarm manager config, and retained
  HomePage API token; replacement Proxmox token verified API 200 without
  rotation. Full Gate C evidence is in
  [Rocky DNS, Keepalived and Technitium reconciliation](rocky-dns-reconciliation.md).

### Gate D dormant Swarm and legacy mgt service withdrawal (complete)

- **Gate D completed on 29 December 2026** as recorded in
  [Rocky Gate D withdrawal plan](rocky-gate-d-withdrawal-plan.md). Before
  mutation, zero active containers/clients and zero `.48` PostgreSQL sessions
  were confirmed; the two desired `0/1` services were scaled to zero so all 26
  services were `0/0`; and a stopped-Docker, socket-masked private pre-removal
  archive of `/var/lib/docker/swarm`, `/var/lib/docker/network` and
  `/etc/docker` passed gzip/tar and source-manifest SHA-256 verification.
  `docker swarm unlock-key` reported no unlock key is set because
  `AutoLockManagers=false`; the private archive and recovery prerequisites keep
  the encryption material and stopped-Docker restore order. All 23 stacks/26
  services, 12 configs/102 secret definitions and custom Swarm networks were
  withdrawn through Docker CLI; `docker swarm leave --force` left mgt inactive
  with no manager/task/container or 2377/7946 listener. All eight Docker volumes
  were preserved unchanged, Docker images were empty before/after, and no
  prune occurred.
- Scoped mgt-only removal stopped only `podman-haproxy`'s rootless
  `haproxy.service`/`haproxy-network.service` and removed its generated quadlets,
  metadata, owned network and linger after listeners `.48:5432`/`:18405`
  dropped to zero; the account, account metadata, `/opt/haproxy` and 87 MiB
  home/rollback data remain. Rootful `alloy-mgt.service` was reset/removed with
  its metadata, generated unit/env, drop-in and obsolete `mgt-services` network
  after confirming no containers/listeners; its unused network-backed Podman
  volume entry was removed with that network, while `/opt/alloy`, all three
  rootful Podman images, inactive rollback units `technitium-primary.service`
  and `unifi.service`, and native `alloy.service`/`node_exporter.service`
  remain preserved. No `skynet remove haproxy` was used.
- Gate D post-withdrawal acceptance passed at 03:24 UTC: mgt Swarm inactive,
  Docker service/socket active, zero legacy listeners/containers/failed units,
  preserved source paths intact; Rocky `.53`/Plex `.54`/dns03 standby, all 45
  DNS records TTL 300/SOA 148, PostgreSQL leader `pg96` with streaming
  replicas and zero `.48` sessions, Rocky firewall compliant unchanged, active
  Rocky rootless/native services, monitoring 77/78 up (only expected blacktop),
  nine HTTPS endpoints 200, Forgejo runner active/health 200, NFS read-only
  mount readable, and Rocky/Plex/PostgreSQL backup/restore results successful.
- Remaining Gate E source dependencies are recorded in the prepared-only
  [Rocky Gate E final cleanup plan](rocky-gate-e-final-cleanup-plan.md):
  obsolete NetBox mgt/Unraid tags/roles and source inventory, Prometheus
  node-exporter/blackbox-icmp `mgt` targets and stale file_sd, native mgt
  Alloy/Node Exporter, the single Patroni `.48/32` HBA entry (actual auth
  `scram-sha-256`, not `trust`), obsolete `docker_swarm_primary_manager: mgt`
  source coupling, and active Rocky compatibility naming that must not be
  renamed without alias/equality tests. Gate E is not executed.

## Redundant custom firewall guard retirement — Gate A complete (28 December 2026)

The managed-policy equivalence preflight for the three redundant custom guards
is complete, and the approved amended Gate A retirement completed on
28 December 2026 at 22:28 AEDT. On the first attempt at 22:00 AEDT stopping
`skynet-rocky-netbox-firewall.service` also stopped the rootless user managers
`user@1021..1023` and NetBox containers through six legacy
`60-skynet-{netbox,infisical,traefik}.conf` drop-ins that were missing from the
original procedure. The stage health check failed and rollback restored the
NetBox guard immediately; the user managers were then restarted and full
post-rollback health, policy, hash and probe checks passed. No guard was
removed on that attempt. The operator approved an amended Gate A retry after
confirming that all six affected user managers retain the repository-managed
`45-skynet-mgt-firewall.conf` `Requires=`/`After=` dependency on
`skynet-mgt-firewall.service` and that the managed unit retains `Before=`
ordering for them. The incident, intermediate ordering-only rollback and
corrected step order are recorded in
[Rocky firewall reconciliation](rocky-firewall-reconciliation.md).

Approval scope: in the order NetBox, Infisical, Traefik, archive and remove
only the corresponding legacy `60-skynet-*.conf` drop-ins and reload systemd;
verify managed dependencies remain intact and no user manager or container
restarted; disable and stop the named unit; delete only its named nft table;
verify managed compliance, convergence, hashes, listeners, identities,
allowed/denied probes and service health; then archive and remove only its
policy directory and unit file. This does not modify
`/etc/skynet-mgt-firewall/policy.json` or `policy.py`, does not restart Traefik,
Infisical, NetBox, PostgreSQL/Patroni or any application, and does not touch the
retained PostgreSQL custom artifacts. Failure rollback restores and validates
guard protection before restoring dependent startup configuration or
restarting any affected manager.

| Order | Unit | nft family/table | Policy file |
| --- | --- | --- | --- |
| 1 NetBox | `skynet-rocky-netbox-firewall.service` | `inet` / `skynet_rocky_netbox` | `/etc/skynet-rocky-netbox/policy.nft` |
| 2 Infisical | `skynet-rocky-infisical-firewall.service` | `inet` / `skynet_rocky_infisical` | `/etc/skynet-rocky-infisical/policy.nft` |
| 3 Traefik | `skynet-rocky-traefik-private.service` | `inet` / `skynet_rocky_traefik_private` | `/etc/skynet-rocky-traefik/policy.nft` |

Preflight results captured before retirement:

- `policy.py check` returned `compliant: true`, families `[4, 6]`,
  `pending: []`, `rules_compliant: true`; two consecutive applies returned
  `changed: false` with unchanged normalized IPv4/IPv6 rule hashes and unchanged
  policy/helper hashes.
- 72 local/loopback probes and 18 external LAN/Tailscale probes passed:
  allowed flows hit managed allow rules; denied flows hit managed deny rules;
  custom-guard drop deltas were zero; managed mangle priority `-150` precedes
  custom filter priorities `-22/-21/-23`.
- At 21:46 AEDT all three custom units were enabled/active and all three custom
  tables were present. The PostgreSQL custom unit remained disabled/inactive
  with its artifacts retained. Managed policy covers NetBox 18000/15432/16380,
  Infisical 8066/16381, Traefik 8443/18084 plus `eth0`/`tailscale0` and
  container ingress sources.
- Per-guard rollback: restore and validate the captured guard unit/policy and
  nft table protection first, then restore the archived legacy drop-ins, reload
  systemd and restart any affected manager only if it stopped; retain the
  managed policy unchanged. Stop immediately and roll back if any check fails.
  Use the exact commands and guard identities in
  [Rocky firewall reconciliation](rocky-firewall-reconciliation.md).

Gate A completion results (NetBox, Infisical, Traefik, in that order):

- Custom guard units, `/etc/skynet-rocky-{netbox,infisical,traefik}/` policy
  directories and their `inet` tables are absent; all six legacy
  `60-skynet-*.conf` drop-ins are absent.
- Managed policy/helper hashes, all six `45-skynet-mgt-firewall.conf` drop-ins
  and the PostgreSQL guard artifacts match baseline. Managed policy remains
  compliant for families `[4, 6]` with `pending: []` and `rules_compliant: true`;
  managed apply returned `changed: false`.
- All six applications and all six user managers stayed active with baseline
  invocation IDs, PIDs and container IDs (zero restarts); all seven listeners
  remained bound on `192.168.80.46`.
- Local/loopback probes passed 72/72 (30 NetBox, 21 Infisical, 21 Traefik) in
  both address families with managed allow/deny counters; external LAN and
  Tailscale checks passed 38/38 with HTTPS Forgejo HTTP 200.
- PostgreSQL/Patroni was not restarted; the PostgreSQL custom unit remains
  disabled/inactive and `/etc/skynet-rocky-postgres/` artifacts are preserved.
- Persistent boot ordering is accepted via effective systemd dependencies:
  all six managers require/order after `skynet-mgt-firewall.service`, the
  managed unit orders before all six, and no custom guard references remain.
  `systemctl --failed` is empty and system state is `running`. A separately
  approved reboot is still required for live boot-time acceptance; no reboot
  was performed.

## Ordered live operations, rollback and approval gates

Execute only in this order after the named explicit approval; stop and roll
back the current gate on any failed check. Never restart PostgreSQL/Patroni,
overwrite the current managed firewall union with an old snapshot, remove a
source VM/disk/snapshot/recovery point, or start Unraid/VM104 as a duplicate
controller/writer.

1. **Repository gate (complete; no live mutation).** PR #848 (`a8dc8066`) and PR
   #849 (`89c7f0f5`) are merged into `main`; PR #827 carries this closeout
   runbook. Confirm the merged catalogue and repository checks; keep VM100,
   VM104 and all source/recovery material untouched.
2. **Approval Gate A — redundant custom firewall guard retirement (complete,
   28 December 2026 22:18–22:28 AEDT).** The operator-approved amended scope
   archived/removed the legacy drop-ins after confirming every affected manager
   retains the repository-managed `45-skynet-mgt-firewall.conf` dependency on
   `skynet-mgt-firewall.service`; retired NetBox, Infisical and Traefik in
   order with no manager/container restarts, managed compliance, both-family
   probes and changed-free convergence verified after each guard. Guard
   rollback restored protection before dependent startup configuration, and
   PostgreSQL artifacts remain untouched with the managed policy active.
   Persistent boot-ordering acceptance is recorded above; actual reboot
   validation remains deferred to separate approval.
3. **Approval Gate B — NetBox and OpenTofu reconciliation (complete,
   29 December 2026).** Fresh plan showed zero resource changes and only the
   `dns_ips.dns01` output `.48 -> .46`; the saved output-only plan applied with
   zero resource additions/changes/destroys and the post-apply plan was a
   complete no-op. The prepared Rocky-targeted private bootstrap inventory and
   installed Skynet wrapper were backed up and refreshed via supported paths.
   Rocky's delegated managed Proxmox tooling was verified/provisioned and the
   unexpectedly rotated Proxmox token was recovered safely into private inputs;
   Adminer's exact scoped protected PostgreSQL firewall caller was applied and
   verified with no DB auth/privilege change. Full evidence, rollback artifacts,
   acceptance checks and the Gate C completion evidence are recorded in
   [Rocky NetBox and OpenTofu reconciliation](rocky-netbox-opentofu-reconciliation.md)
   and [Rocky DNS, Keepalived and Technitium reconciliation](rocky-dns-reconciliation.md).
   No provider resource apply, replacement, destruct, VM recreation, disk/PCI
   change, DNS change, Fedora creation or source-VM change occurred. Keep legacy
   inventory identities until cleanup.
4. **Approval Gate C — DNS, VRRP and mgt peer withdrawal (complete,
   29 December 2026).** Authoritative Technitium state reconciliation completed
   via `state rm` + import of the same 45 record addresses from live `.46`
   records: lineage preserved, serial 34 → 80, 45 records/TTL 300/zone unchanged,
   derived `.46` outputs, no tunnel address in state, final full-refresh plan
   46/46 resource no-ops and four no-op outputs; live SOA 148 and all 45 answers
   unchanged; override/tunnel removed. PR #851 merged (`436c873b`) and its
   reviewed single-device NetBox plan removed only `keepalived` from mgt;
   generated inventory confirmed `tags_keepalived` = dns03/Plex/Rocky. Rocky,
   Plex and dns03 Keepalived configs were updated one peer at a time to remove
   `.48`; obsolete `.48` firewall rules were removed from Rocky and Plex (and
   confirmed absent on dns03); Plex `skn-host-dc36070e` active policy was
   reconciled to remove `.48 -> 53443/tcp`; mgt Keepalived was disabled and its
   configuration preserved. The migrated Homepage widget still references the
   `HomePage` API token, so it was retained rather than revoked. Final acceptance
   passed: Rocky `.53`/Plex `.54`, dns03 standby; all 45 `.46` TTL 300/SOA 148
   through both VIPs and all three peers; certificate/SPKI baselines unchanged;
   health scripts pass; managed firewall compliant and unchanged; monitoring
   77/78 up (only expected sleeping blacktop); nine sampled HTTPS app endpoints
   HTTP 200; `Tofu`/`skynet`/`HomePage` sessions preserved. Full record:
   [Rocky DNS, Keepalived and Technitium reconciliation](rocky-dns-reconciliation.md).
5. **Approval Gate D — dormant Swarm and legacy mgt service withdrawal
   (complete, 29 December 2026).** Executed only on mgt as recorded in
   [Rocky Gate D withdrawal plan](rocky-gate-d-withdrawal-plan.md): verified
   private stopped-Docker Swarm archive/recovery prerequisites (no separate
   unlock key because AutoLockManagers=false), scaled remaining desired tasks
   to zero, removed all 23 stacks/26 services, 12 configs/102 secret
   definitions and custom Swarm networks through Docker CLI, preserved all
   eight Docker volumes/no-prune images, left Swarm inactive, retired only
   scoped legacy rootless `podman-haproxy` listeners and failed `alloy-mgt`
   unit with private rollback captures, and passed all replacement-path
   acceptance checks (Rocky/Plex PostgreSQL DNS/VRRP, firewall, apps,
   monitoring, Forgejo, NFS, backups). Native `alloy.service`/
   `node_exporter.service`, monitoring targets, Patroni `.48` HBA, legacy
   NetBox inventory/naming and VM104 shutdown remain separate later approvals.
6. **Approval Gate E — final source cleanup (plan prepared only; not
   executed).** The exact proposed sequence is in
   [Rocky Gate E final cleanup plan](rocky-gate-e-final-cleanup-plan.md):
   remove obsolete mgt/Unraid NetBox tags/roles and source inventory through a
   reviewed plan while preserving device/IP records; withdraw Prometheus
   `mgt` node-exporter/blackbox-icmp targets and stale file_sd, then disable
   mgt native Alloy/Node Exporter; remove only the exact Patroni
   `.48/32 scram-sha-256` HBA entry from DCS/bootstrap/live files without a
   Patroni/PostgreSQL restart; clean obsolete source naming/coupling while
   preserving active Rocky compatibility aliases; and prove all Gate F
   prerequisites. Requires separate explicit approval and its own captured
   rollback plan; no Gate E mutation has been executed.
7. **Approval Gate F — final VM104 shutdown.** Obtain separate explicit approval
   after confirming all accepted applications, DNS/VRRP, monitoring, backups and
   CI/Molecule are independent of VM104, all replacement recovery points and
   protected copies are fresh and verified, and no scheduled/runtime or
   management dependency remains. Stop VM104 cleanly (do not delete it), keep
   VM100 stopped and preserved, and verify replacement services and backups
   remain healthy. VM100/VM104 definitions, source disks, all five pre-cutover
   snapshots, Unraid boot USB, recovery repositories and original application
   data remain preserved for the operator-recorded retention period. If
   shutdown validation fails, stop new writers and restore only the scoped prior
   state/procedure; physical deletion, disk disposal, snapshot removal or USB
   retirement requires yet another explicit decision.

**Final GO/NO-GO:** Gate A, Gate B, Gate C and Gate D are complete; Gate E
plan is prepared for operator review only. **NO-GO to execute Gate E source
cleanup (NetBox tags/roles/inventory, mgt monitoring targets/agents, Patroni
`.48` HBA or naming cleanup) or shut down VM104/VM100 now.** All remaining live
mutations require the explicit approvals named above and must not be
interpreted as completed by repository validation or preparation evidence.

## Final mgt-to-Rocky naming reconciliation (managed post-shutdown cleanup)

A repository-wide audit of `mgt`, `mgt-` and `_mgt` found legacy naming across
active runtime configuration, active operator interfaces, documentation and
rollback fixtures. No naming reset is performed in this closeout: the source VM,
installed firewall/operator state and rollback commands still depend on the
current names. Classify and handle them in the following groups:

| Class | Representative references | Treatment |
| --- | --- | --- |
| Active source host identity and provider records | `terraform/netbox/locals.tf`, `terraform/netbox/outputs.tf`, `terraform/netbox/private.auto.tfvars.sample`, `ansible/host_vars/mgt.yml`, `ansible/inventory/netbox-bootstrap.yml.sample`, `ansible/netbox.yml.sample`; `terraform/proxmox/vms/{rocky,fedora,molecule-controller}/variables.tf` name guards | Preserve VM104/source records while rollback is retained. Gate B updated the static NetBox bootstrap sample/docs/Skynet template to the retained controller, `ansible/netbox.yml.sample` fallback, and `outputs.tf` DNS primary lookup to follow the `service_controller` tag; proxmox name guards now use host-collision lists covering the retained source and current managed hosts. The private bootstrap inventory was installed after backup during Gate B completion; after VM104 shutdown and retention, remove active mgt host/tag/role entries through reviewed provider state migrations and keep source configuration/records archived. |
| Active runtime-neutral interfaces now executed on Rocky | Service targets `haproxy:mgt`/`alloy:mgt`; tags `mgt-haproxy`/`mgt-collector`; ACLs `mgt_backends`/`mgt_receivers` and `services_mgt_*` readiness inputs; `service_firewall_profile: mgt`; `mgt_firewall_*` variables/tags; `skynet` CLI `mgt-firewall`/`MGT_FIREWALL_*`; `opentofu_primary_manager`; `docker_swarm_primary_manager`; `ansible/roles/native_services/tasks/forgejo_runner_validate.yml` literal host check | Prefer `controller` terminology for new role/target/profile/ACL names and docs, accepting legacy `mgt` names as compatibility aliases during migration. `opentofu_primary_manager` now resolves from inventory-discovered `services_controller_host` through canonical `opentofu_controller_host` (legacy override alias retained). Gate D is complete; remove or migrate the obsolete `docker_swarm_primary_manager: mgt` active coupling under Gate E. The forgejo runner host guard is runtime-neutral (controller/inventory roles); state ownership remains Blacktop. Do not rename service deployment container names for terminology alone. |
| Installed Rocky state and runtime resource names | `/etc/skynet-mgt-firewall` (`policy.json`, `policy.py`), `/run/skynet-mgt-firewall`, `skynet-mgt-firewall.service`, `skynet-mgt-firewall-reconcile.service/.timer`, `45-skynet-mgt-firewall.conf` drop-ins, `skynet-mgt-endpoints`/`skynet-mgt-retired` markers, `mgt-firewall.py`; `/usr/local/libexec/skynet-mgt-operator` (`mgt-operator.py`, `postgres-python`), `skynet_pg_prepare.slice`/`skynet_pg_recovery.slice`; `podman_shared_network_name: mgt-services`/`mgt-services-network.service`; rootful `alloy-mgt.service`/`alloy-mgt.alloy.j2` and `host_vars/rocky.yml` guard list | Keep installed firewall/network/container/unit names and paths as retained compatibility names in the first pass to avoid service recreation or firewall ordering disruption. Rename source/template/role variables and documentation where no runtime state changes; add alias mappings and equality tests. A later approved rename of persistent paths/units requires explicit state migration (new helper/policy/slice/unit installed alongside old, ownership/mode/hash/symlink checks, drop-in/ordering rewrite, idempotent second run, old path retained as rollback alias for the retention period, no application/PostgreSQL restart). Keep `mgt-services` and `alloy-mgt` runtime names unless a separately approved maintenance plan proves migration without unnecessary workload recreation. |
| Active operator/code helpers and tests | `ansible/operator/{mgt-operator.py,prepare-native-operator.sh,utility-preparation.py,haproxy-*}`; `ansible/roles/service_firewall/files/{mgt-firewall.py,lifecycle.py,lifecycle_remote.py,declarations.py,bundle.py}`, `tasks/mgt/`, `templates/mgt/`; `tests/unit/test_mgt_*.py`, `test_service_firewall_*`, `test_haproxy_*`, `test_utility_preparation.py`, `test_netbox_bootstrap.py`; `tests/fixtures/haproxy_operator/*`; `molecule/protected_network/*` | Rename active interfaces with compatibility aliases and add behavioral coverage for fresh install, alias equivalence, state migration/idempotence, old-name rollback, conflict rejection and no-changed replay. Preserve legacy host/port/fixture cases that prove rollback and source-firewall compatibility. One-time cutover scripts (`haproxy-cutover*`, `haproxy-address-snapshot*`, `haproxy-policy-rollback.sh`, migration guides) remain historical/rollback tooling and must not be mass-renamed while rollback evidence is retained. |
| Active operational docs vs historical records | Active operator docs: `docs/mgt-firewall.md`, `docs/mgt-native-operator.md`, `docs/service-firewall.md`, `docs/worker-backend-firewall.md`, `docs/central-logging.md`, `docs/podman-services.md`, `docs/ansible/netbox.md`, relevant `docs/cheat_sheets/*`, `docs/fedora-media-server.md`. Historical/rollback records: `docs/rocky-migration/*` history and rollback sections, `docs/plex-fedora-cutover.md` records, closed-PR references, source hostname/IP/rollback commands, evidence logs and migration archives | Update active operational docs to distinguish the current Rocky/controller from historical mgt, prefer runtime-neutral controller wording, and mark retained legacy installed names explicitly. Do not rewrite historical evidence, source rollback commands, old IP/host records, snapshots, receipts or logs. |

### Managed rename sequence and regression coverage

1. **Baseline and compatibility map.** Capture the installed unit/policy/helper,
   network/container names, NetBox/OpenTofu state and test baseline privately.
   Publish an old-to-new name map with `mgt` accepted as a deprecated input alias
   and `controller` as the runtime-neutral canonical name. Do not rename live
   resources during this repository-only closeout.
2. **No-state rename pass.** Rename comments/docs/active role variables and test
   descriptions where practical; add dual-read aliases for service target/ACL/
   profile names and CLI/playbook tags. Keep container/service/network names and
   installed unit/path names pinned unless a state migration is explicitly
   approved. Add regression tests proving old and new names produce identical
   normalized catalog plans, firewall policy hashes, rendered templates and
   changed-free behavior, and that conflicting alias values fail closed.
3. **Managed state-migration pass (separate approval).** For helper paths and
   slice metadata, install the new controller-named files alongside the old
   names, validate owner/mode/hash and symlinks, update references to accept both,
   verify an idempotent replay and keep the old paths working for rollback; do
   not restart PostgreSQL/Patroni or application services. For firewall
   unit/path or shared-network renames, require a separately reviewed maintenance
   plan with explicit old/new unit ordering, state copy, rollback aliases and
   Molecule/regression rehearsal before any production mutation; retain legacy
   names by default to avoid unnecessary service recreation.
4. **Regression coverage.** At minimum cover fresh install, migration from the
   current installed state, repeated-run idempotence, legacy alias/rollback
   acceptance, rejection of ambiguous or partially migrated names, unchanged
   rendered policy/config bytes and no application/container restart. Re-run
   focused firewall/operator/NetBox/workstation tests plus the repository-wide
   non-integration suite and offline syntax/lint checks before any rename is
   proposed for live rollout.
5. **Historical and rollback retention.** Keep `mgt` host/address/port references
   in historical and rollback runbooks, migration evidence and old recovery
   scripts until the operator ends source retention. Do not globally find/replace
   `mgt` with `rocky` or `controller`: source identity, service/network names and
   historical evidence must remain distinguishable from the active controller.

## Recovery infrastructure retention

Keep VM100 and VM104 definitions, source disks, their snapshots, the Unraid
boot USB, both recovery repositories, all five stipulated pre-cutover snapshots
(`firecuda`, `firecuda/data`, `firecuda/opencloud`, `matrix/data`,
`matrix/opencloud`), the held legacy hardlink classes and inaccessible paused
torrents, and original application data. Keep the Unraid-named cache, HBA and
NIC mappings because Rocky uses them. VM9100's 8 GiB rehearsal disk is a
separate retention decision. Keep source VM configuration and hardware ownership
records with protected recovery material when withdrawing active inventory or
runtime roles.

After the operator approves shutdown and retention, confirm replacement backups
and protected copies still pass and that all applications, provider clients and
monitoring are accounted for. Record the rollback retention period and exit
criteria. Physical deletion, disk disposal, snapshot removal or USB retirement
requires a separate explicit operator decision.
