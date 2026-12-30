# Rocky VM9100 reboot acceptance test

This is the operator-run acceptance test for the accepted Rocky Linux VM9100
configuration after the storage, backup receiver and SELinux handover changes.
It remains the controlled procedure for any future reboot-affecting change.

The 25 December 2026 controlled reboot failed; remediation followed and the
**26 December 2026 controlled reboot PASSED** with
`skynet-storage-boot.service` successful, no failed units, only the approved
pools mounted, all five pre-cutover snapshots intact and the accepted services
including Sportarr/Unpackerr present. A separately approved saved plan then set
VM9100 `onboot=1` (`vm_on_boot = true` in `terraform/proxmox/vms/rocky/terraform.tfvars`)
while VM100 and VM104 configuration and power state remained unchanged. Do not
rerun the accepted reboot or change `onboot`, protection, PCI mappings or the
scratch disk without new evidence and explicit approval.

On 28 December 2026 the approved Gate A retirement removed the NetBox,
Infisical and Traefik custom firewall units, policies, tables and legacy
`60-skynet-*.conf` drop-ins, while preserving the repository-managed
`Requires=`/`After=` dependency on `skynet-mgt-firewall.service` for all six
affected rootless user managers (`user@1021..1026`) and the managed firewall's
`Before=` ordering for all six. No reboot followed that change. A future
separately approved reboot should additionally confirm those six user managers
start only after `skynet-mgt-firewall.service`, no retired custom guard unit or
drop-in reappears, and all accepted services return active. Do not reboot Rocky
without explicit approval.

## Prerequisites

Complete [Rocky Gate 0 backup and boot bootstrap](rocky-gate0-preparation.md)
before this test. Confirm:

- fresh PostgreSQL logical backup, remote upload and isolated restore
  validation succeeded;
- the isolated application-state stream and the Fedora-media protected mirror
  have verified recovery points and successful restore validation;
- the storage-boot configuration, installed unit and isolated rehearsal passed;
- the sole mount path, guarded Quadlet ordering, linger and automatic-start
  policy pass the [read-only boot checks](#read-only-boot-checks);
- a limited catalogue preview resolves application timezone without
  controller facts and selects only the intended dispatch hosts; controller
  membership and controller-bound service placement have been verified;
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
- Within this core acceptance, never access or import `skynet` or `skynetz1`,
  never run `zpool import -a`, and never export or destroy a production pool.
  Optional daily-use `skynet` commissioning is governed separately by
  [Rocky optional daily-use storage boot](../rocky-storage-daily-use.md) and is
  not part of this core acceptance; `phase1rocky` remains forbidden everywhere.
- Keep the upstream ZFS import, mount and share units plus the mount generator
  masked. The managed core `skynet-storage-boot.service` remains the only
  reviewed core boot import/mount path and keeps `skynet` excluded.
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
      - the complete mount list and exact effective modes, including the
        read-write FireCuda protected dataset, and the intentionally unmounted
        Matrix root;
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
   - Confirm accepted rootless accounts linger and their intended units are in
     their user manager's `default.target`. Include Sportarr and Unpackerr
     in the expected boot set. Record the transitional PostgreSQL proxy
     separately under its actual runtime owner until its handover is accepted.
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
   - Only approved core pools are imported with exact names/GUIDs and healthy
     state; the core sequencer does not import or mount `skynet`, and
     `phase1rocky` is never imported or mounted. Optional daily-use `skynet`
     commissioning is governed separately by
     [Rocky optional daily-use storage boot](../rocky-storage-daily-use.md).
   - Every declared mount is present with the exact ZFS source and expected
     read-only/read-write VFS option, including the writable FireCuda protected
     dataset. `firecuda/data` and `firecuda/opencloud` must be `ro`.
   - All application storage guards pass and no container starts against an
     empty or mismatched mount.
   - NFS server is active, exports the approved read-only path, and has no
     `[nfsd]` warning or masked `zfs-mount.service` dependency.

3. **Services and integrations**
   - Rootful and rootless Podman services return to their accepted active set
     (3 rootful and 34 rootless in the acceptance record, with the transitional
     PostgreSQL proxy reconciled against that record separately). Verify manager
     linger, UID identities and current health, including Sportarr and Unpackerr.
     A manual login, starting a user manager or target, or restarting
     a failed service to reach this state invalidates the attempt.
   - Native DNS/Technitium, Keepalived VIPs, Node Exporter and Alloy are active;
     Traefik private ingress and Authelia authentication answer normally.
   - PostgreSQL HAProxy provider listens on the approved port, application
     database connections succeed without manual intervention, and no secret
     material appears in logs.
   - Verify Radarr can reach qBittorrent through the intended Traefik route
     after all three are ready. An early 502 may be a startup transient; a
     sustained 502 or repeated failed health check fails acceptance.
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

This acceptance test does not itself change `vm_on_boot`/`onboot`. For VM9100
the test passed on 26 December and the separate approved OpenTofu change already
set `vm_on_boot = true` (`onboot=1`). Any future change to automatic startup or
protection requires a fresh acceptance result and separate explicit approval.

## Read-only boot checks

Run these as operator diagnostics before the window and again after boot.
Keep raw inventory, journal and mount evidence private.

```sh
systemctl show skynet-storage-boot.service -p ActiveState -p SubState -p Result -p ExecMainStatus -p Before
systemctl show blackbox-exporter-network.service qbittorrent-network.service -p After -p ActiveState -p Result
systemctl show nfs-server.service fedora-protected-sftp.service -p After -p ActiveState -p Result
findmnt -rn -o SOURCE,FSTYPE,VFS-OPTIONS --mountpoint /mnt/firecuda/data
findmnt -rn -o SOURCE,FSTYPE,VFS-OPTIONS --mountpoint /mnt/firecuda/opencloud
findmnt -rn -o SOURCE,FSTYPE,VFS-OPTIONS --mountpoint /mnt/firecuda/fedora-media-protected
```

Expect the sequencer to be `active`/`exited` with `Result=success` and
`ExecMainStatus=0`, and the guarded units to be active and ordered after it.
Expect the exact ZFS dataset on each path; the first two mounts must be `ro`
and the receiver mount `rw`. Repeat `findmnt` for the FireCuda root and both
declared Matrix children (`rw`); an exact lookup of `/mnt/matrix` has no mount.
To separate an on-disk property from a temporary mount override, inspect
`zfs get -o name,property,value,source readonly firecuda/data firecuda/opencloud firecuda/fedora-media-protected`.

```sh
systemctl cat mnt-firecuda.mount
systemctl show mnt-firecuda.mount mnt-firecuda.automount -p FragmentPath -p SourcePath -p UnitFileState
systemctl list-unit-files 'mnt-firecuda*'
grep -nE '(^[^#].*[[:space:]]zfs[[:space:]]|^[^#].*[[:space:]]/mnt/firecuda(/[^[:space:]]*)?[[:space:]])' /etc/fstab
ls -la /etc/zfs/zfs-list.cache
```

Expect no independent `.mount` or `.automount` fragment or fstab entry for any
managed dataset. Systemd can display a `.mount` for a mount it observed in the
kernel even when no file defines it. Empty `FragmentPath` and `SourcePath`
are consistent with a mount made by the helper. A fragment under a generator
directory with an fstab source, a native unit file, or an automount is a
different path. Check the generator mask and cache together; an empty
`zpool.cache` alone cannot rule out fstab, a generated dataset mount or
another unit that invoked a mount. Repeat the unit inspection for the other
paths using `systemd-escape --path --suffix=mount "$mountpoint"` and its
`.automount` counterpart.

Using the reviewed account and unit for each rootless service:

```sh
uid=$(id -u "$account")
loginctl show-user "$account" -p Linger -p State
systemctl is-active "user@$uid.service"
systemctl show "user@$uid.service" -p After
(cd / && sudo -H -u "$account" env XDG_RUNTIME_DIR="/run/user/$uid" \
  systemctl --user show default.target -p Wants -p Requires)
(cd / && sudo -H -u "$account" env XDG_RUNTIME_DIR="/run/user/$uid" \
  systemctl --user show "$unit" -p LoadState -p ActiveState -p Result -p SourcePath)
(cd / && sudo -H -u "$account" env XDG_RUNTIME_DIR="/run/user/$uid" \
  systemctl --user --failed --no-pager)
```

Expect `Linger=yes`, an active manager ordered after storage, and successful
active application units wanted by `default.target`, including Sportarr and
Unpackerr. Inspect each installed Quadlet at its reported source path and
confirm its `[Install]` section declares `WantedBy=default.target`; an
administrator-created dependency alone does not prove the managed boot policy
has been reconciled. Preserve and verify the pre-start storage guards. Compare the actual
UIDs, including accounts without a catalogue-pinned UID, against the sequencer's
`Before=`. Examine the system and user journals from the current boot for any
failed transient health unit and its owning container. Record legacy rehearsal
units separately after identifying the owner. A transient failure during a
failed boot is plausible; it is not evidence that the current container is
healthy. Inspect an exact rootless transient with
`journalctl -b "_UID=$uid" "_SYSTEMD_USER_UNIT=$health_unit"` and the current
health of its container with
`(cd / && sudo -H -u "$account" env XDG_RUNTIME_DIR="/run/user/$uid" podman inspect --format '{{.State.Health.Status}}' "$container")`.
For the system manager, use `systemctl --failed`, `journalctl -b -u "$health_unit"`
and the same inspect query in the rootful store. Expect `healthy` where a
health check is configured. Do not clear failures to pass the test.

## Failure handling

- If any hard check fails during a future approved test, preserve VM100/VM104
  and all backup streams/recovery points, capture journal/systemd/storage/mount
  evidence, and stop before any destructive recovery action or startup-policy
  change.
- Do not export, force-import, relabel shared media, delete snapshots, or
  retire source hosts to work around a boot failure. Follow the documented
  full-combined-rollback or operator escalation path instead.
