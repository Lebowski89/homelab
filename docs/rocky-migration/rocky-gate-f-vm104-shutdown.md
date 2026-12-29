# Rocky Gate F — final VM104 shutdown procedure

Status: **executed 30 December 2026 AEDT (29 December 2026 14:01 UTC) —
PASSED; Gate F complete.** VM104 (`mgt`, `192.168.80.48`) was cleanly
guest-shut down through the approved Proxmox path and is stopped/preserved;
VM100 remains stopped/preserved. The approved controlled repeat reboot of 30
December 2026 AEDT passed all prerequisite checks before the separately
approved Gate F shutdown. All documented pre-shutdown, shutdown and
post-shutdown checks passed: replacement services, PostgreSQL, DNS/VRRP, NFS,
Forgejo runner, monitoring, edge connectivity, firewall compliance and fresh
recovery evidence remained healthy without VM104. `onboot=0` was confirmed
before and after shutdown without changing VM104 configuration; VM104/VM100
configuration hashes, snapshot metadata, storage inventory, PCI/USB mappings,
source recovery captures and NetBox records were preserved. Rollback retention
started at shutdown and remains operator-defined; this record does not
authorize deletion of any VM, disk, snapshot, recovery repository, USB device
or source record, nor Unraid `.20`/`haproxy` cleanup or the naming migration.

## Current Gate E readiness basis

Gate E completed on 29 December 2026 with:

- mgt and Unraid NetBox device/IP records preserved without active service
  management tags; `mgt` tags are empty, `unraid` retains only `haproxy` for
  separate assessment, and `tags_swarm*`/`device_roles_storage` are empty.
- Prometheus has no mgt host targets or `.48` references; the two obsolete mgt
  targets were removed while preserving the active Rocky
  `http.alloy-mgt-private` probe. Mgt native Alloy and Node Exporter are
  disabled/inactive.
- Patroni DCS, bootstrap and live `pg_hba.conf` files on all three members omit
  only the exact `192.168.80.48/32 scram-sha-256` rule; `.20`, `.59` and all
  `.46` app rules remain; no Patroni/PostgreSQL restart occurred.
- Fresh protected recovery evidence: Rocky application publish, protected
  mirror and sampled restore validation passed; PostgreSQL logical backup,
  remote upload and isolated restore validation passed.
- All retained applications, monitoring targets/rules/Alertmanager, PostgreSQL
  streaming, DNS/VRRP, NFS, Forgejo runner, controller tooling and firewall
  compliance passed Gate E acceptance. Remaining mgt network listeners are only
  Tailscale and the systemd socket endpoint; no production application,
  monitoring or database dependency remains.
- The Unraid `.20/32` HBA rule and `haproxy` tag remain unchanged; the separate
  recommendation is to remove both in a later scoped cleanup after explicit
  approval. This is independent of VM104 shutdown and must not be bundled here.

## Preconditions for Gate F approval

1. Final post-Gate-E Rocky reboot acceptance passed under
   [Rocky final post-Gate-E reboot acceptance](rocky-final-reboot-acceptance.md):
   the approved controlled repeat reboot of 30 December 2026 AEDT passed all
   checks with no unresolved application failure, and no migration/OpenTofu
   operation/backup job is running. The identity-only preflight compatibility
   correction is published as PR #855 and should be merged before another
   fresh-checkout deployment.
2. Reconfirm immediately before shutdown:
   - all accepted applications, PostgreSQL, DNS/VRRP (`.53`/`.54`, 45 records
     TTL 300/SOA 148), NFS, Forgejo runner, monitoring (76 active targets, all
     healthy; only expected sleeping `blacktop` may be down, and was awake at
     76/76 UP during execution), Alertmanager route and controller tooling are
     healthy;
   - Prometheus has no mgt host targets, rules have no mgt/`.48` reference, mgt
     native agents remain disabled/inactive, and no Rocky/Plex/mgt monitoring
     connections exist;
   - PostgreSQL has zero `.48`/`.20` sessions, `.48` remains absent and
     `.20`/`.59`/`.46` rules are unchanged on all three members;
   - mgt has no Docker containers, Swarm inactive, legacy listeners/HAProxy
     stopped and only residual management listeners present;
   - fresh protected recovery points and restore-validation evidence exist
     within the accepted freshness window; timers and maintenance are excluded
     or paused for the shutdown window; no maintenance/restore/prune is active;
   - VM104 is still running, VM100 is stopped and preserved, and all source
     disks, snapshots, recovery repositories, USB media and private rollback
     captures are accounted for.
3. Capture a fresh private Gate F pre-shutdown record: Proxmox VM104
   configuration/power state, source disk/snapshot inventory, replacement
   service/backup evidence, mgt listener/unit state and network connections.
   Do not print or commit secret values or repository credentials.
4. Obtain explicit Gate F approval for the maintenance window and confirm the
   rollback contact/retention period. Physical deletion, disk disposal,
   snapshot removal and USB retirement are separately forbidden without another
   explicit decision.

## Authorized shutdown scope after approval

1. Cleanly shut down only VM104 through the approved Proxmox guest shutdown
   path (normal ACPI/guest shutdown). Do not power-cycle the Proxmox host, do
   not use a forced stop unless separately approved, and do not change VM104's
   definition, disks, snapshots or configuration.
2. Wait for VM104 to reach stopped state and confirm no VM104 process/listener
   remains. Keep VM100 stopped and preserved. Do not remove either source VM or
   any source storage/recovery material.
3. Do not re-enable Swarm, legacy HAProxy, mgt native Alloy/Node Exporter,
   Keepalived or deleted/stale service units to test shutdown. Do not run
   OpenTofu provider apply, snapshot removal, prune, or `skynet`/`skynetz1`
   access.

## Execution record — 30 December 2026 AEDT (PASSED)

### Pre-shutdown reconfirmation

Before the approved shutdown window, private evidence captured at
2026-12-29 14:00 UTC confirmed:

- **Replacement services and edge:** the 19 core private/Plex endpoints returned
  HTTP 200, including qBittorrent and UniFi; Plex mounted Rocky's read-only NFS
  export at `/mnt/plex-media` and read retained content. Firewall policy reported
  `compliant: true`, `rules_compliant: true`, no pending entries. Forgejo
  runner/agent and controller tooling were healthy. The 43 managed rootless and
  four rootful container states, qBittorrent VPN and additional retained routes
  were explicitly enumerated again in the post-shutdown capture below.
- **DNS/VRRP and PostgreSQL:** all 45 records returned `.46` with TTL 300/SOA 148
  through both VIPs and all three peers; Rocky held `.53` and Plex held `.54`.
  `pg96` remained leader with `pg95`/`pg97` streaming and zero lag; `.48` was
  absent from bootstrap, live and dynamic HBA, `.20`/`.59` remained once and
  `.46` 26 times on each node, HBA errors were zero, and `.48`/`.20` sessions
  were zero.
- **Monitoring and mgt boundary:** Prometheus had 76 active targets, all 76 UP
  (Blacktop awake; no expected sleeping target was down), 66 healthy rules, no
  mgt host targets and no mgt/`.48` references in rules or configuration; the
  active Rocky `http.alloy-mgt-private` probe was up; Alertmanager was ready
  with only the two pre-existing suppressed `HostDiskSpaceHigh` warnings. mgt
  had no Docker containers, Swarm was inactive/false, native Alloy/Node
  Exporter/Keepalived were disabled/inactive, legacy listeners were zero, only
  Tailscale and Cockpit socket listeners remained, and no Rocky/Plex/PostgreSQL
  connections to `.48` existed.
- **Recovery and source inventory:** previously enabled backup timers were
  enabled/active/waiting with next elapse at least 4h49m away, no
  backup/restore/maintenance/prune unit was active, fresh recovery metrics were
  approximately 26–34 minutes old (within the 36-hour target), PostgreSQL
  restore validation reported success for 42 databases and pending uploads were
  zero. VM104 was running with `onboot=0`; VM100 was stopped with `onboot=0`,
  `protection=1`; no Proxmox task was running; source disk/snapshot/USB/PCI
  mappings and recovery repositories were accounted for.

### Graceful shutdown

The approved Proxmox guest shutdown path (`status/shutdown`, normal ACPI/guest
shutdown; no forced stop and no Proxmox host power-cycle) was issued at
2026-12-29 14:01:21 UTC and returned HTTP 200 with a `qmshutdown` task that
finished `OK`. VM104 reached `status=stopped`, `qmpstatus=stopped` at 14:01:27
UTC with no PID; no running Proxmox tasks remained. Probes from the workstation
showed SSH timeout, `192.168.80.48` ports `22/9090/5432/18405/9100/12345/2377/7946`
unreachable and no ping response. `onboot` stayed `0`; VM104 configuration hash
was unchanged; VM100 remained stopped/preserved.

### Post-shutdown acceptance

- **Replacement services:** Rocky `systemctl is-system-running=running` with no
  failed system units; firewall remained compliant; all 43 managed rootless
  managers were active and 43/43 managed rootless containers were running and
  healthy where health checks are configured (same accepted images); all four
  rootful containers remained running with unchanged images. The 19 core
  private/Plex endpoints returned HTTP 200; additional retained routes including
  Radarr-4K, Whisparr, Radarr, Sonarr, Lidarr, Bazarr, Prowlarr, Seerr, Sportarr,
  Qui, upbrr, NZBHydra2, SABnzbd, OpenCloud and Stash returned HTTP 200.
  qBittorrent retained `wg0` default route, fresh handshake and working web
  endpoint; UniFi HTTPS returned 200. Plex read-only NFS mount remained readable;
  Keepalived/VIPs `.53`/`.54` remained active; Forgejo runner/agent and
  controller tooling remained healthy.
- **DNS/PostgreSQL:** all 45 records passed through both VIPs and all three peers
  with TTL 300/SOA 148. `pg96` remained leader with `pg95`/`pg97` streaming and
  zero lag; `.48` remained absent from bootstrap/live/dynamic HBA and live
  views, `.20`/`.59`=1 and `.46`=26 on each node, HBA errors zero, `.48`/`.20`
  sessions zero.
- **Monitoring and alerts:** Prometheus remained 76 active targets, 76 UP (no
  non-UP; Blacktop awake), 66 healthy rules, no mgt host targets and no
  mgt/`.48` references in rules/configuration; the active Rocky
  `http.alloy-mgt-private` probe remained UP; Alertmanager remained ready with
  only the two pre-existing suppressed `HostDiskSpaceHigh` warnings. No alert
  was attributable to VM104 loss.
- **Backup timers and recovery freshness:** all previously enabled relevant
  timers remained enabled/active/waiting with future next-elapse; no
  backup/maintenance/restore service was active or catching up and no
  maintenance/prune ran. Fresh recovery metrics remained successful and within
  the 36-hour target (Rocky publish/mirror/restore, Fedora-media
  publish/mirror/restore, pg96 backup/upload and pg95 restore validation with 42
  databases and zero pending uploads).
- **Preservation:** before/after Proxmox comparison confirmed unchanged VM104
  and VM100 configuration hashes, unchanged snapshot metadata (VM104 'current'
  only changed its running flag from 1 to 0), unchanged storage content and
  canonical PCI/USB mappings; VM100 stayed `onboot=0`/`protection=1` and VM104
  stayed `onboot=0`. The five Rocky pre-cutover ZFS snapshots remained present.
  The primary/protected application, PostgreSQL and Fedora recovery repository
  sizes, config identities and snapshot sets were intact; source VM/USB encrypted
  recovery artifacts retained their original mtimes and unchanged checksums.
  NetBox `mgt`/`unraid` device and IP records remained present and unchanged.
  No source VM, disk, snapshot, repository, USB mapping or record was deleted or
  modified.

### Retention

- **Retention start:** 2026-12-29 14:01:27 UTC (30 December 2026 01:01:27 AEDT),
  when VM104 stopped for Gate F.
- **Retention period:** open-ended/operator-defined; Gate F sets no expiry date.
- **Exit criteria:** sustained post-shutdown replacement health and fresh
  successful backup/restore validation, no rollback need, and separate explicit
  operator approval for any physical deletion, disk disposal, snapshot removal,
  recovery-repository deletion or USB retirement. Unraid `.20`/`haproxy` cleanup
  and the controller-neutral naming migration remain separately approved work.

## Post-shutdown acceptance

Verify and capture privately that:

- replacement services remain healthy without VM104: Rocky/Plex PostgreSQL,
  DNS/VRRP and VIPs, all retained applications, NFS read-only mount, Forgejo
  runner, controller tooling and firewall compliance;
- monitoring remains 76 active targets with all healthy targets up and only
  expected sleeping `blacktop` possibly down (76/76 UP during execution);
  Alertmanager remains ready and the active Rocky `alloy-mgt` probe stays up;
  no new alerts are attributable to VM104 loss;
- PostgreSQL remains leader `pg96` with streaming replicas and zero lag;
  `.48` HBA remains absent and the other rules are intact; no mgt source
  sessions;
- fresh backup/restore timers remain active and no missed catch-up maintenance
  pruned recovery points;
- VM104 is stopped/preserved, VM100 remains stopped/preserved, and source
  disks/snapshots/recovery repositories/USB/NetBox device records and private
  captures are intact; record the retention-period start and exit criteria.

## Rollback / failure handling

If replacement health, monitoring, PostgreSQL, DNS/VRRP, NFS, backup or
controller checks fail after shutdown, stop new writers and restore only the
scoped prior state/procedure. If source rollback requires VM104, start VM104
cleanly through the approved Proxmox path and verify source state/recovery
access; keep VM100 stopped/preserved. Do not delete or overwrite source disks,
snapshots, recovery points or evidence. Do not re-enable removed legacy
services or Swarm merely to pass rollback without separate approval.

## Explicitly outside Gate F

- No VM deletion, disk disposal, snapshot removal, recovery-repository deletion,
  USB retirement or physical media destruction.
- No `.20`/Unraid cleanup, repository naming migration, monitoring redesign,
  Patroni restart, production reboot or unrelated refactor.
- No `skynet` or `skynetz1` access/import.
