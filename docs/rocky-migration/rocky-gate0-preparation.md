# Rocky Gate 0 backup and boot bootstrap

This runbook records the prerequisite order for Rocky VM9100 before the
[Rocky VM9100 reboot acceptance test](rocky-reboot-acceptance.md) or any
managed reconciliation rollout. It is repository preparation only: do not
reboot the host, export or destroy a production pool, apply OpenTofu changes or
roll out images while following the preparation stages.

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
  current receiver endpoint.
- Record the latest successful evidence privately. Do not copy repository IDs,
  snapshot IDs or recovery point identifiers into repository files.

## 2. Commission the isolated `rocky-apps` application-state stream

Use the [Restic application-state backup guide](../application-state-backups.md)
for the stream contract and private bundle layout.

- Use new independent primary and protected repositories with dedicated
  credentials, SFTP identities, keys and host-key pins, separate from the
  migration archives and the Fedora-media stream. Keep the schedule disabled,
  `app_state_backup_isolate_stream: true`, and the Rocky ZFS capture profile
  until initial acceptance passes.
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
- Register the stream's metrics and freshness/failure alerts. Enable recurring
  timers only after initial validation and schedule/wake approval, and retain
  the maintenance exclusion required by the reboot acceptance procedure.

## 3. Protected-mirror receiver and failure handling

The historical receiver and its repository are not reused or accessed. Keep
the [Rocky storage preparation](rocky-storage-preparation.md) receiver design:
a dedicated protected dataset outside active service binds, ordered after the
complete managed storage-boot unit, with a restricted SFTP account, dedicated
client key, receiver host key, Restic password and a fail-closed mount guard.
The source stream identity must not reach the protected repository. Never
store keys, passwords or repository identifiers in tracked files.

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
  read-only/read-write modes;
- ordering before rootful Podman units, rootless queued user managers, NFS
  service and the restricted protected-mirror receiver;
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
  remain fail-closed.
- Use read-only checks to confirm only approved pools are imported healthy and
  only the declared mounts exist with their approved source and mode.
  Validate the generated unit and effective ordering with
  `systemd-analyze verify` and `systemctl show`; keep all command output with
  private identifiers out of the repository.
- Before any production reboot, complete an isolated disposable or synthetic
  cold-boot rehearsal plus the fake-tool failure matrix: wrong GUID, missing
  device, degraded or dirty pool, already-imported pool with a
  GUID/name/health/readonly/cachefile mismatch and partial mount must fail
  closed. A matching already-imported pool and complete declared mount set must
  succeed idempotently without import or mount commands on the second run;
  forbidden pools must not be imported and snapshots must remain intact. Do not
  reboot production or export a production pool to test the sequence.

## 5. Reboot-window ordering

Perform the reboot acceptance only after sections 1-4 pass:

1. Confirm the fresh recovery points and protected-mirror cycle are verified.
2. Confirm the storage-boot configuration, installed unit and isolated
   rehearsal are accepted.
3. Exclude or record an approved pause of backup maintenance timers for the
   full reboot window, including catch-up executions, and record the exact
   restoration steps.
4. Run the [Rocky VM9100 reboot acceptance test](rocky-reboot-acceptance.md)
   in the approved maintenance window.

Verify the first unattended backup cycle after the reboot acceptance checks
pass, and only then declare recurring commissioning complete. That cycle runs
after the reboot window; it is not a prerequisite for entering reboot
acceptance.

Keep VM9100 `onboot=0` during preparation. Enabling automatic startup remains a
separate, explicitly authorised OpenTofu change only after the reboot
acceptance passes. If a gate fails, keep `onboot=0`, preserve all recovery
points and rollback evidence, and follow the failure handling in the reboot
acceptance document.
