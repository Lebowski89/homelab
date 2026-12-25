# Rocky Gate 0 live remediation sequence

This is the dependency order for addressing a failed read-only
[Rocky Gate 0 backup and boot bootstrap](rocky-gate0-preparation.md) preflight.
No step in this document is executed by repository validation or CI. Every live
action requires separate explicit approval, must preserve VM100, VM104, VM9100,
the Unraid boot USB, existing recovery repositories, snapshots and every
recovery point, and must not use `skynet` or `skynetz1`.

Keep VM9100 `onboot=0` throughout remediation. Do not roll out merged image
updates during remediation.

1. **Investigate backup availability and primary readiness read-only.**
   Confirm the failed unit results, exit times and journal errors; check the
   backup metrics for last attempt, last success and current recovery point;
   inspect active backup units, locks, sleep inhibitors and resume state; and
   check storage-boot/mount ordering, protected receiver units, capacity and
   pinned endpoint configuration. Use the wake/suspend guidance in the
   [Restic application-state backup guide](../application-state-backups.md#destinations-that-normally-suspend)
   and the triage steps in the Gate 0 runbook. Do not start, stop, reset,
   prune, re-initialise or retry anything during investigation.

2. **Rerun the failed backup units after approval and root-cause correction.**
   In an approved maintenance window, run the failed Fedora-media publish,
   `rocky-apps` protected mirror and Fedora-media mirror operations through
   their existing units/runbook. Verify a fresh successful publication,
   protected copy and restore-validation evidence for the affected streams.
   Do not prune, delete, reset or re-initialise existing repositories, and do
   not clear previous verified recovery points.

3. **Reconcile the receiver ownership marker.**
   The managed `system` role writes
   `/etc/skynet-storage-sftp-receivers.json` before provisioning when
   `system_storage_sftp_receivers` is non-empty. If the active, guarded receiver
   unit exists without that marker, reconcile it through approved system-role
   convergence rather than fabricating the file or treating the receiver as
   unmanaged. Verify the marker remains root-owned mode `0600` and the receiver
   remains ordered after storage boot with its mount guard effective.

4. **Clear the stale rehearsal transient unit only if present.**
   Check whether the legacy `skynet-phase3-dns-isolated.service` unit is
   present. If it is absent, record it as absent and continue to the
   `systemctl --failed` check without running a reset. If it is present,
   confirm it is the failed transient phase-3 isolated DNS rehearsal unit using
   the read-only checks in the Gate 0 runbook. Only if it is confirmed as that
   rehearsal unit and the production DNS service is active and unaffected,
   clear its stale failed state with approved
   `systemctl reset-failed skynet-phase3-dns-isolated.service` cleanup and
   confirm `systemctl --failed` is clean. Never restart, stop or reset
   production DNS for this cleanup.

5. **Measure and decide on swap/ARC pressure.**
   Read-only inspect memory, swap activity, ARC statistics and top container
   memory consumers. Record the evidence and obtain an explicit operator
   decision on whether memory/swap/ARC tuning is required or the measured state
   is accepted for the reboot window. Do not change memory, swap, ARC or
   container configuration until that decision is approved.

6. **Repeat preflight and request the reboot window.**
   Only after steps 1-5 pass, rerun the read-only Gate 0 preflight and require
   a GO result. Then request separate approval for the maintenance window and
   run the [Rocky VM9100 reboot acceptance test](rocky-reboot-acceptance.md).
   Enabling `vm_on_boot` remains a separate OpenTofu change only after reboot
   acceptance passes.
