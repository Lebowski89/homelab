# Rocky Gate F — final VM104 shutdown procedure

Status: **prepared only; Gate F is not executed — NO-GO after failed final
reboot acceptance.** VM104 (`mgt`, `192.168.80.48`) remains running and VM100
remains stopped/preserved. The final post-Gate-E reboot acceptance executed on
29 December 2026 failed (seven rootless apps failed storage-guard ordering and
`radarr-4k`/`whisparr` failed database startup ordering). Operational recovery
restored all nine applications and every previously enabled timer with fresh
recovery evidence; focused fixes PR #853/#854 were merged as `7c28290b`,
deployed through managed paths and verified with fresh protected recovery
cycles. The failed reboot has not been repeated, so Gate F prerequisite 1 is
still not satisfied; one controlled repeat reboot requires separate explicit
approval after the narrow identity-only preflight compatibility correction is
published. Gate F requires that repeat acceptance to pass and then separate
explicit operator approval; this procedure does not authorize deletion of any
VM, disk, snapshot, recovery repository, USB device or source record.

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
   [Rocky final post-Gate-E reboot acceptance](rocky-final-reboot-acceptance.md)
   with no unresolved failure, and no migration/OpenTofu operation/backup job
   is running. Operational recovery and the 29–30 December pre-reboot managed
   deployment/verification do not satisfy this precondition; one separately
   approved controlled repeat reboot must pass first. Publish the narrow
   identity-only preflight correction in a follow-up PR before relying on a
   fresh checkout of `main` for another deployment.
2. Reconfirm immediately before shutdown:
   - all accepted applications, PostgreSQL, DNS/VRRP (`.53`/`.54`, 45 records
     TTL 300/SOA 148), NFS, Forgejo runner, monitoring (76 targets, 75 up with
     only expected sleeping `blacktop` down), Alertmanager route and controller
     tooling are healthy;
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

## Post-shutdown acceptance

Verify and capture privately that:

- replacement services remain healthy without VM104: Rocky/Plex PostgreSQL,
  DNS/VRRP and VIPs, all retained applications, NFS read-only mount, Forgejo
  runner, controller tooling and firewall compliance;
- monitoring remains 76 active targets with 75 up and only expected sleeping
  `blacktop` down; Alertmanager remains ready and the active Rocky
  `alloy-mgt` probe stays up; no new alerts are attributable to VM104 loss;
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
