# Rocky Gate 0 backup and boot bootstrap

This runbook records the prerequisite order for Rocky VM9100 before the
[Rocky VM9100 reboot acceptance test](rocky-reboot-acceptance.md) or any
managed reconciliation rollout. It is repository preparation only: do not
reboot the host, export or destroy a production pool, apply OpenTofu changes or
roll out images while following the preparation stages. If a live preflight
fails, prepare and approve the next actions using the
[Rocky Gate 0 live remediation sequence](rocky-gate0-live-remediation.md).

## Guardrails

- Preserve VM100, VM104, VM9100's Proxmox configuration, the Unraid boot USB,
  existing recovery repositories, snapshots and every recovery point.
- Never access or import `skynet` or `skynetz1`, never run `zpool import -a`,
  and never export or destroy a production pool during preparation.
- Keep the accepted live references in
  [Rocky runtime images](rocky-runtime-images.md). Merged Renovate updates are
  not permission to roll out newer images in bulk.
- Keep private repository identifiers, snapshot identifiers, credentials,
  account allocations, addresses and host-specific configuration outside Git
  and pull request descriptions.
- Run production-affecting steps only in an approved window with the private
  inventory and rollback evidence available. A failed check stops the stage.

## 1. Verify fresh recovery points

Before any storage-boot change or reboot acceptance, confirm that the
recovery baseline reflects post-cutover writes rather than only the migration
archives.

- Preserve the existing migration archives, pre-cutover snapshots and offline
  bundles. Do not prune, overwrite or re-initialise them.
- Through the owning PostgreSQL workflow, run or confirm a fresh logical
  backup, remote upload and isolated restore validation. Require a successful
  result before continuing.
- Confirm the isolated application-state backup stream has a current successful
  publication, protected copy and isolated restore validation, and that the
  Fedora-media protected mirror has completed a successful cycle through the
  current receiver endpoint. An enabled or active timer is not evidence that the
  current cycle succeeded; verify the latest successful attempt and recovery
  point directly.
- Record the latest successful evidence privately. Do not copy repository IDs,
  snapshot IDs or recovery point identifiers into repository files.

Triage a failed cycle read-only before any approved retry:

- Compare the failed unit's `systemctl show` result, exit status and exit time
  with the stream metrics (`app_state_backup_last_attempt`,
  `app_state_backup_last_success`, `app_state_backup_last_run_success` and
  `app_state_backup_recovery_point`). A current failed attempt with an older
  successful timestamp identifies the last recorded recovery point, but it
  does not by itself prove that point still exists: a maintenance failure can
  remove an older point during retention before a later check fails. Confirm
  with a separate read-only repository inspection that the recorded recovery
  point is still present before concluding it was preserved, and still treat
  the fresh-recovery prerequisite as failed until a new successful cycle and
  restore evidence exist.
- Distinguish a primary-readiness or capture-deadline failure from a protected
  receiver failure, capacity probe failure or restic exit status. Check for an
  active or queued backup unit and conflicting inhibitors before proposing an
  approved rerun; use the sleep-inhibitor/resume guidance in
  [Destinations that normally suspend](../application-state-backups.md#destinations-that-normally-suspend)
  when the failure occurred while waking or resuming.
- If the failure involves the protected endpoint, check the receiver ordering,
  mount guard, exact sender allowlist, pinned host key and alias, and available
  capacity. Do not automatically retry, prune, reset, delete or re-initialise
  repositories; require a new successful cycle and restore evidence before
  Gate 0 can return GO.

## 2. Commission the isolated `rocky-apps` application-state stream

Use the [Restic application-state backup guide](../application-state-backups.md)
for the stream contract and private bundle layout.

- Use new independent primary and protected repositories with dedicated
  credentials, SFTP identities, keys and host-key pins, separate from the
  migration archives and the Fedora-media stream. During initial commissioning,
  keep the schedule disabled with `app_state_backup_isolate_stream: true` and
  the Rocky ZFS capture profile until initial capture, protected copy, isolated
  restore and maintain acceptance pass.
- Select only reviewed application appdata and both OpenCloud datasets.
  Exclude bulk Matrix media, the forbidden pools, container image stores and
  reviewed runtime caches. Do not include the protected-mirror dataset in this
  stream.
- Install the audited root-owned native-configuration export hook and declare
  its required export names and hashes. Treat the exported archive as private
  recovery material; never print, log or copy its contents into the repository.
- With timers disabled, run the scoped initial `publish`, `mirror`,
  `restore-full`, sampled `restore` and `maintain` units. Verify restored paths,
  ownership, modes, symlinks, xattrs/labels and export hashes. Record timings,
  sizes and outcomes privately.
- Treat per-dataset snapshots and the native export as separate consistency
  points. For state requiring an atomic recovery set, validate a coordinated
  or quiesced capture separately before a storage-ownership change.
- Register the stream's metrics and freshness/failure alerts. After initial
  stream acceptance and separate schedule/wake approval, recurring timers may
  be enabled for normal operation; they do not have to wait for reboot
  acceptance. Record their enabled state and next elapse times, and retain the
  maintenance exclusion required by the reboot acceptance procedure.

## 3. Protected-mirror receiver and failure handling

The historical receiver and its repository are not reused or accessed. Keep
the [Rocky storage preparation](rocky-storage-preparation.md) receiver design:
a dedicated protected dataset outside active service binds, ordered after the
complete managed storage-boot unit, with a restricted SFTP account, dedicated
client key, receiver host key, Restic password and a fail-closed mount guard.
The source stream identity must not reach the protected repository. Never
store keys, passwords or repository identifiers in tracked files.

The managed `system` role writes the validated receiver ownership marker
`/etc/skynet-storage-sftp-receivers.json` unconditionally before provisioning
when `system_storage_sftp_receivers` is non-empty and updates it during receiver
retirement. If the managed receiver unit is installed, active and guarded but
that marker is missing, treat the host as not converged with the current role
rather than assuming the receiver is unmanaged or optionally configured.
Reconcile it through an approved system-role convergence and verify the marker
is root-owned mode `0600` before reboot acceptance.

Before switching the destination endpoint:

- Initialise a new empty repository, seed it from the current primary with a
  controlled copy run, and verify the repository identity, complete snapshot
  set, `restic check` and a full isolated restore with the media validator.
  Preserve the previous destination bundle privately.
- Change only the destination alias, host-key pin, client key and password
  after acceptance, then run the normal mirror through the replacement
  endpoint and confirm a successful cycle. Remove the obsolete
  protected-receiver silence only after the replacement cycle is verified;
  do not declare recurring commissioning complete until the first unattended
  cycle succeeds.

If the receiver is unavailable or a mirror readiness deadline expires:

- Preserve the previous verified recovery point and both repositories. Do not
  prune, delete, re-initialise or fall back to the historical receiver.
- Verify that the storage-boot unit is enabled and active, the protected
  dataset mount is present with the declared mode, the receiver unit is
  ordered after it and its mount guard is effective, the pinned host key and
  alias match, the sender allowlist is exact, capacity and free space are
  available, and source and protected identities remain separate.
- Keep timers and alert silences safe until the cause is corrected. Retry only
  after the fail-closed checks pass and record the result privately.

## 4. Storage-boot bootstrap prerequisites and validation

The [Rocky storage preparation](rocky-storage-preparation.md) role owns the
exact-GUID boot sequencer. Confirm the private host declaration provides:

- reviewed pools identified by exact decimal GUID and stable `/dev/disk/by-id`
  devices, with forbidden rehearsal pools rejected;
- the complete approved dataset mount list, exact mountpoints and
  effective read-only/read-write modes (`read_only` describes the mount);
- ordering before guarded rootful containers and their managed network units,
  the actual rootless user managers, NFS and the restricted protected-mirror
  receiver;
- no mutable device cache, no automatic import of unapproved pools and no
  upstream ZFS auto-import/mount behaviour.

Validate before reboot acceptance:

- Run the repository checks for the boot sequencer and application-state backup
  role:
  `python -m pytest tests/unit/test_storage_boot.py tests/unit/test_app_state_backup.py -q`.
- Confirm the managed boot unit, helper and configuration exist with root
  ownership and match the reviewed declaration. Confirm the NFS settings live
  in `/etc/nfs.conf.d/90-skynet-plex.conf`, the misplaced systemd drop-in is
  absent, and NFS/receiver ordering includes the boot unit.
- Confirm the upstream ZFS import/mount/share units and mount generator remain
  masked, `/etc/zfs/zpool.cache` is empty, and service/receiver mount guards
  remain fail-closed. Rule out separate fstab, generated and native mount
  units with the [read-only boot checks](rocky-reboot-acceptance.md#read-only-boot-checks).
- Use read-only checks to confirm only approved pools are imported healthy and
  only the declared mounts exist with their approved source and mode.
  Validate the generated unit and effective ordering with
  `systemd-analyze verify` and `systemctl show`; keep all command output with
  private identifiers out of the repository.
- Before any production reboot, complete an isolated disposable or synthetic
  cold-boot rehearsal plus the fake-tool failure matrix: wrong GUID, missing
  device, degraded or dirty pool, already-imported pool with a
  GUID/name/health/readonly/cachefile mismatch and a wrong existing mount source
  or mode must fail closed. Rehearse a cold read-only mount with an on-disk
  `readonly=off`: it must still mount `ro` with no property change. A matching
  already-imported pool and complete declared mount set must succeed idempotently
  without import or mount commands on the second run;
  forbidden pools must not be imported and snapshots must remain intact. Do not
  reboot production or export a production pool to test the sequence.
- Confirm `systemctl --failed` has no unexpected failed unit. If the legacy
  isolated DNS rehearsal transient unit `skynet-phase3-dns-isolated.service`
  appears, confirm it read-only before clearing it in an approved cleanup:
  `systemctl show skynet-phase3-dns-isolated.service -p LoadState,ActiveState,SubState,Result,FragmentPath,Description`
  and `systemctl list-units --all 'skynet-phase3-dns-isolated*'`. Require a
  failed transient fragment under `/run/systemd/transient/` whose description
  identifies the phase-3 isolated DNS rehearsal path, and confirm production
  `dns.service` is active and unaffected. Then clear only that stale failed
  state with an approved `systemctl reset-failed skynet-phase3-dns-isolated.service`
  and recheck `systemctl --failed --no-pager --plain`. If the unit is active or
  not transient, stop and escalate rather than clearing it. Never restart or
  reset production DNS as part of this cleanup.

## 5. Reboot-window ordering

Perform the reboot acceptance only after sections 1-4 pass:

1. Confirm the fresh recovery points and protected-mirror cycle are verified.
2. Confirm the storage-boot configuration, installed unit and isolated
   rehearsal are accepted. Verify boot-persistent linger, generated
   default-target membership (including Sportarr and Unpackerr), and the accepted
   service placement before scheduling the reboot.
3. Exclude or record an approved pause of backup maintenance timers for the
   full reboot window, including catch-up executions, and record the exact
   restoration steps.
4. Run the [Rocky VM9100 reboot acceptance test](rocky-reboot-acceptance.md)
   in the approved maintenance window.

Confirm whether the first unattended backup cycle has already succeeded before
the reboot window or will run after it. Verify the first successful unattended
cycle before declaring recurring commissioning complete; it is not a
prerequisite for entering reboot acceptance. Recurring timers may already be
enabled from approved stream acceptance, but only a current successful cycle
satisfies section 1. During the reboot window, exclude or pause maintenance
timers as described above and restore only after acceptance checks pass.

Keep VM9100 `onboot=0` during preparation. Enabling automatic startup remains a
separate, explicitly authorised OpenTofu change only after the reboot
acceptance passes. If a gate fails, keep `onboot=0`, preserve all recovery
points and rollback evidence, and follow the failure handling in the reboot
acceptance document.
