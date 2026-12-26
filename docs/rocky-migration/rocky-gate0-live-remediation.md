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

6. **Reconcile the failed boot path and service policy.**
   Confirm the origin of any configured `mnt-firecuda.mount` with the
   [read-only boot checks](rocky-reboot-acceptance.md#read-only-boot-checks).
   If it has a competing fstab entry, native unit, or generator input, retire
   that exact configuration at its owner under separate approval. A
   kernel-observed `.mount` with no independent fragment does not require
   removal. Preserve the live mount while investigating. Confirm the installed
   sequencer uses effective mount modes, and reconcile the guarded rootful
   Quadlet network units and the NFS/receiver dependencies. Verify that the
   protected dataset is writable and that Matrix's root is not mounted.

   Reconcile linger via the normal Podman role for the accepted accounts and
   check actual UIDs against boot ordering. The transitional PostgreSQL proxy
   follows its provider runbook until handover; an application role run does
   not manage its account. Sportarr and Unpackerr started after the accepted
   production reboot on 26 December 2026. Their intended managed policy is
   automatic startup. In a scoped preview, check the rootless Quadlets declare
   `WantedBy=default.target`, the dedicated accounts linger, and the storage
   guards precede both applications. Verify the installed Quadlets as well as
   the effective target dependencies; a preview does not install the policy.
   If either installed file is stale, reconcile it only through separately
   approved, scoped maintenance before reboot acceptance.

   Both applications also participate in matching shared-tag and run-all
   deploy, update, recreate and bootstrap operations without an explicit
   service name. Review the selected services before approving bulk
   maintenance; the automatic-start policy is not authorisation to run it.

   Correlate transient Podman health errors with the owning container and
   boot, including any legacy rehearsal store. Leave health checks enabled.
   Resolve repeated failures and confirm qBittorrent readiness through its
   Traefik route before treating Radarr's initial 502 as resolved.

7. **Confirm controller identity and the scoped preview.**
   From the Ansible directory, an operator can run
   `ansible-inventory -i netbox.yml --graph tags_service_controller`. Expect
   exactly one member. The intended controller is Blacktop after its approved
   handover; the tracked NetBox model still assigns the tag to mgt and the
   Rocky migration used a private inventory with Rocky as controller.
   Do not assume either of those is the current live membership.
   If moving the tag, review the provider declaration and live NetBox together:
   remove it from the previous controller, assign it to Blacktop, and refresh
   inventory. Review controller-bound `deploy.hosts`, configuration paths,
   integrations and network/firewall ownership first. For example, `alloy-mgt`
   and Traefik otherwise follow the controller. Pin or deliberately migrate
   their placement in a separate change before moving the tag; compare the
   Rocky service census with the accepted baseline. Moving the tag is not
   required to resolve timezone. Limited bulk selection uses in-play dispatch
   hosts; canonical controller and existing delegated dependencies are retained.
   Use an approved scoped preview to verify the resulting service selection
   and rendered timezone before any convergence. A successful bulk preview
   is not authorization to apply it: the legacy Technitium container and
   UniFi OS also follow the controller, and the catalog may contain image
   updates beyond the Rocky acceptance pins. Select only the approved changes
   for remediation.

8. **Repeat preflight and request the reboot window.**
   Only after steps 1-7 pass, rerun the read-only Gate 0 preflight and require
   a GO result. Then request separate approval for the maintenance window and
   run the [Rocky VM9100 reboot acceptance test](rocky-reboot-acceptance.md).
   Enabling `vm_on_boot` remains a separate OpenTofu change only after reboot
   acceptance passes.
