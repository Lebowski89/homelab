# Rocky VM9100 reboot acceptance test

This is the operator-run acceptance test for the accepted Rocky Linux VM9100
configuration after the storage, backup receiver and SELinux handover changes.
It is prepared now so that VM9100 automatic startup (`vm_on_boot` / Proxmox
`onboot`) can be enabled only after a real reboot passes every check.

The test was prepared on 24 December 2026 and is intentionally read-only until
the reboot window; it has not yet been executed. The current OpenTofu default
and live Proxmox setting remain `vm_on_boot = false` / `onboot=0`. Do not enable
automatic startup as part of preparation.

## Prerequisites

Complete [Rocky Gate 0 backup and boot bootstrap](rocky-gate0-preparation.md)
before this test. Confirm:

- fresh PostgreSQL logical backup, remote upload and isolated restore
  validation succeeded;
- the isolated application-state stream and the Fedora-media protected mirror
  have verified recovery points and successful restore validation;
- the storage-boot configuration, installed unit and isolated rehearsal passed;
- the protected-mirror receiver ordering, fail-closed mount guard and
  system-role ownership marker `/etc/skynet-storage-sftp-receivers.json` are
  verified; a missing marker with an active receiver is convergence drift to
  reconcile through an approved role run;
- no unexpected failed systemd units remain; any stale isolated DNS rehearsal
  transient unit is confirmed and cleared using the read-only check and
  approved cleanup in the Gate 0 runbook;
- recurring backup timers may already be enabled from approved stream
  acceptance; confirm current successful recovery points rather than inferring
  backup health from an enabled timer, and record the maintenance-window
  exclusion below;
- accepted runtime image pins are unchanged and no Renovate update has been
  rolled out in bulk.

Do not start this test while any prerequisite is failing or deferred.

## Scope and guardrails

- Run only in an explicitly authorised maintenance window. The reboot causes a
  brief outage of Rocky-hosted services.
- Preserve VM100, VM104, VM9100's Proxmox configuration, the Unraid boot USB,
  existing backup streams and every recovery point.
- Never access or import `skynet` or `skynetz1`, never run `zpool import -a`,
  and never export or destroy a production pool during acceptance.
- Keep the upstream ZFS import, mount and share units plus the mount generator
  masked. The managed `skynet-storage-boot.service` remains the only reviewed
  boot import/mount path.
- Verify a fresh successful backup cycle and recovery point before the reboot;
  do not delete or prune snapshots, archives or held inode classes.
- Use the read-only checks below before and after the reboot. Record the result
  in the operations receipt, including any failed check.

## Pre-reboot checks

1. **Change record and safety state**
   - Confirm the maintenance window, rollback contacts and current recovery
     deadlines.
   - Confirm VM100 and VM104 are preserved and VM9100 still has
     `onboot=0` and the accepted resource/PCI/scratch-disk layout.
   - Confirm no unrelated deployment or OpenTofu operation is in progress.
   - Record privately the latest successful Rocky, Fedora and Postgres backup
     timestamps and protected recovery evidence, and confirm the fresh Gate 0
     restore validation is current.
   - Identify the enabled/active state and next elapse time of every backup
     timer, including Blacktop's maintenance timer units. Before entering the
     window, either exclude scheduled and catch-up maintenance jobs for the
     entire window or, with approval, pause/disable those timers and prevent
     catch-up from starting them; record the exact restoration steps. Do not
     alter retention, repository contents, snapshots or locks.

2. **Managed Rocky configuration**
   - On Rocky, verify the host variables and rendered files/admin state match
     the accepted storage configuration:
     - approved pool names `firecuda`, `matrix`, exact decimal GUIDs and
       `/dev/disk/by-id` device lists;
     - the complete mount list including `firecuda/fedora-media-protected`, its
       exact read-only/read-write modes;
     - `skynet-storage-boot.service`, `skynet-storage-boot` helper and
       `/etc/skynet-storage-boot.json`;
     - masked upstream ZFS units and an empty `/etc/zfs/zpool.cache`;
     - NFS settings in `/etc/nfs.conf.d/90-skynet-plex.conf`, no misplaced
       `[nfsd]` systemd drop-in, and the NFS unit's ordering against the
       managed storage boot unit;
     - `/etc/skynet-storage-sftp-receivers.json` (written by the system role
       before provisioning; missing marker means convergence drift), the
       restricted receiver unit/config/account, `/mnt` and `/mnt/firecuda`
       root ownership/modes, and exact SELinux contexts for the chroot and
       repository tree;
     - persistent Podman shared-bind fcontext policy only for the explicitly
       opted-in owned paths, with shared media/NFS remaining `preserve`.
   - Run read-only validation such as
     `systemd-analyze verify skynet-storage-boot.service nfs-server.service
     fedora-protected-sftp.service` and capture any warnings. Confirm the
     installed files match the managed role output.

3. **Service readiness**
   - Record currently active/enabled containers, native services
     (`technitium`/`dns.service`, `keepalived`, `node_exporter`, Alloy),
     NFS exports, PostgreSQL provider reachability, Traefik/Authelia private
     routes and monitoring target health.
   - Confirm all application bind guards are present and no running unit
     references an unapproved mount.
   - Record the current next-run times for Rocky
     publish/mirror/maintain/restore, Fedora publish, Blacktop mirror wake,
     protected-mirror receiver/mirror and PostgreSQL
     logical backup/upload/restore-validation, and confirm the approved Blacktop
     maintenance-job exclusion or timer pause is active for the full window,
     including catch-up executions. Confirm current successful cycle evidence
     separately; enabled timer state alone does not satisfy the fresh-recovery
     prerequisite.

4. **Storage and data preservation**
   - Verify both production pools are healthy and imported with
     `cachefile=none`; record exact GUIDs, devices, health and read-only state.
   - Verify the exact approved dataset mounts and `findmnt` sources/options.
   - Confirm the protected FireCuda repository and existing backup/recovery
     points remain intact. Do not mount or inspect `skynet/skynetz1`.

## Reboot window

- Announce the window and confirm no migration, OpenTofu apply, backup job or
  image rollout is running. Confirm the approved Blacktop maintenance-job
  exclusion or timer pause remains effective for the entire window, including
  catch-up, and that every recovery point remains preserved.
- Reboot Rocky once through the normal guest command
  (`sudo systemctl reboot`). Do not power-cycle the Proxmox host and do not
  change VM9100's `onboot` setting during the test.
- Allow the managed boot sequence and ordered services time to complete; do not
  manually force-import pools or force-mount datasets while systemd is still
  sequencing them.

## Post-reboot acceptance checks

Every check must pass before automatic startup is considered:

1. **Host and boot sequence**
   - SSH/Tailscale management access is available without relying on hosted
     DNS, NetBox, Infisical or Traefik.
   - `systemctl is-system-running` reports `running` (or only documented
     non-critical degraded reasons) and `systemctl --failed` has no unexpected
     failed unit.
   - `skynet-storage-boot.service` completed successfully and
     `journalctl -u skynet-storage-boot.service -b` shows no fallback/import of
     an unapproved pool or failed device validation.
   - Upstream ZFS import/mount/share units remain masked and
     `/etc/zfs/zpool.cache` remains empty.

2. **Storage and mounts**
   - Only approved pools are imported with exact names/GUIDs and healthy state;
     `skynet` and `phase1rocky` are not imported or mounted.
   - Every declared mount is present with the exact ZFS source and expected
     read-only/read-write option, including the FireCuda protected dataset.
   - All application storage guards pass and no container starts against an
     empty or mismatched mount.
   - NFS server is active, exports the approved read-only path, and has no
     `[nfsd]` warning or masked `zfs-mount.service` dependency.

3. **Services and integrations**
   - Rootful and rootless Podman services return to their accepted active set
     (including rootless user managers/linger and exact UID identities), with
     expected health checks passing.
   - Native DNS/Technitium, Keepalived VIPs, Node Exporter and Alloy are active;
     Traefik private ingress and Authelia authentication answer normally.
   - PostgreSQL HAProxy provider listens on the approved port, application
     database connections succeed without manual intervention, and no secret
     material appears in logs.
   - The restricted FireCuda receiver starts after the complete storage boot
     unit; its exact account/key/source/chroot restrictions are unchanged and
     no collision with the protected repository occurs.
   - Monitoring targets are healthy for the accepted active service set. The
     intentionally stopped source Unraid VM and retired worker HAProxy relay
     are not expected probes; do not start them to satisfy acceptance.
     Alerting and silence state matches expectations.
   - Held-class data, protected repository contents, snapshots and existing
     recovery points are unchanged and accessible read-only after boot.

4. **Post-boot operability**
   - Verify one read-only backup/recovery check. Restore any paused or
     excluded maintenance timers only after all acceptance checks pass, verify
     their next elapse times, and confirm no missed catch-up maintenance pruned
     existing recovery points. Do not start an unapproved prune/restore or
     production pool operation.
   - Confirm the next unattended backup can proceed after the reboot window and
     that no temporary silence was added merely to pass reboot acceptance.

## Enabling automatic startup

Only after this acceptance test passes and the operator records the evidence:
review and apply the separate OpenTofu change to set `vm_on_boot = true`
(`onboot=1`) for VM9100. That change is not part of this acceptance test and
must not be applied while any check above is failing or pending.

## Failure handling

- If any hard check fails, keep `onboot=0`; preserve VM100/VM104 and all backup
  streams/recovery points; capture journal/systemd/storage/mount evidence and
  stop before any destructive recovery action.
- Do not export, force-import, relabel shared media, delete snapshots, or
  retire source hosts to work around a boot failure. Follow the documented
  full-combined-rollback or operator escalation path instead.
