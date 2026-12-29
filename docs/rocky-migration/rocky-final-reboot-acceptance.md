# Rocky final post-Gate-E reboot acceptance

Status: **initial acceptance executed 29 December 2026 FAILED; approved
controlled repeat executed 30 December 2026 AEDT (29 December 2026 13:40 UTC)
PASSED — Gate F prerequisite satisfied; Gate F subsequently executed and PASSED
on 30 December 2026 AEDT (29 December 2026 14:01 UTC).** The initial reboot and
recovery remain recorded below. Focused storage-ordering and PostgreSQL-readiness
fixes (PRs #853 and #854, merged as `7c28290b`) were deployed through managed
paths, verified with fresh protected recovery cycles, and followed by one
approved repeat reboot on 30 December 2026 AEDT. The repeat passed
storage/SELinux, firewall, DNS/VRRP, PostgreSQL, qBittorrent VPN, UniFi, NFS,
application and monitoring checks; backup scheduling was restored safely
afterwards. The compatibility fix for identity-only preflight is published
separately as PR #855. Gate F cleanly stopped and preserved VM104 with VM100
stopped/preserved and passed all post-shutdown acceptance checks; see
[Rocky Gate F VM104 shutdown procedure](rocky-gate-f-vm104-shutdown.md). Do not
start VM104 or delete source artifacts from this record alone.

## Execution result — 29 December 2026 (FAILED)

The approved maintenance window executed one `sudo systemctl reboot` of Rocky
VM9100 at 16:56:28 AEDT (05:56:28 UTC); the host returned with a new boot id and
`systemctl is-system-running=running` without manual service starts. VM100 stayed
stopped/preserved and VM104 stayed running. Managed storage boot completed
`active`/`exited` with `Result=success`; only `firecuda` and `matrix` imported,
all approved mounts/modes and five pre-cutover snapshots were present, masked
upstream ZFS units stayed masked and `/etc/zfs/zpool.cache` stayed empty.
Firewall policy check was compliant/unchanged, all six `user@1021..1026`
managers retained the managed firewall dependency, retired guard units/drop-ins/
tables stayed absent, PostgreSQL/Patroni PIDs were unchanged with `.48` absent
and `.20`/`.59`/`.46` preserved, DNS/VRRP returned 45/45 TTL 300/SOA 148 with
Rocky `.53` and Plex `.54`, NFS was readable, Prometheus had 76 active targets
all up (Blacktop awake with its recovered exporter), 66 healthy rules and
Alertmanager ready, UniFi listeners and both adopted U6+ APs reconnected,
Forgejo runner and controller tooling were usable, and VM100/VM104/NetBox
records were unchanged.

Final acceptance failed on retained rootless application availability:

- `adminer`, `autobrr`, `homepage`, `syncthing`, `thelounge`, `wallos` and `znc`
  did not start. Their `<app>-network.service` guard failed closed at 05:59:16
  UTC with `/mnt/firecuda/appdata must be on ZFS dataset firecuda mounted at
  /mnt/firecuda` before `skynet-storage-boot.service` completed at 05:59:23 UTC.
  The seven `user@24137..24143.service` managers are absent from
  `system_storage_boot_before_units` in `ansible/host_vars/rocky.yml` and thus
  from `skynet-storage-boot.service` `Before=`. The guard succeeds now that the
  mount is present; no failed unit was cleared and no service was started
  manually during acceptance capture.
- `radarr-4k` and `whisparr` failed application database initialization at
  05:59:33/05:59:35 UTC, returning HTTP 502 and firing `BlackboxProbeFailed`.
  Their containers started before rootless `haproxy.service` finished starting
  (05:59:30 UTC) and before the PostgreSQL backend was marked UP (05:59:35 UTC);
  both applications entered non-recoverable startup failure while their
  containers still report healthy. They were not manually restarted during
  acceptance capture; operational recovery restarted them later through their
  existing managed units.
- Pre-existing rootless `podman.service` failures and the legacy
  `phase1-mount-check.service` failure in `podman-p1-guard` were observed and
  not cleared.

Preflight investigation resolved the `fedora-media` stale/verification alerts:
Blacktop `prometheus-node-exporter.service` had failed on 26 December with
`bind: cannot assign requested address`; after reset-failed/start, metrics
resumed and the three alert rules became inactive. Backup jobs had succeeded and
no recovery point was altered. Backup/mirror/restore/PostgreSQL timers were
paused for the window and left disabled when acceptance failed. Operational
recovery later restored every previously enabled timer after fresh recovery
evidence was verified (below); no timer remains paused. Full private evidence
is retained outside Git. Gate F was subsequently executed and passed; VM104 is
stopped/preserved under
[Rocky Gate F VM104 shutdown procedure](rocky-gate-f-vm104-shutdown.md).

## Operational recovery — 29 December 2026

Recovery was performed only after preserving the failed boot evidence. It used
existing managed user units and existing containers/images; no image was
changed, no container was unnecessarily recreated, no pre-existing unrelated
failed unit was cleared, and no source, storage, snapshot or recovery artifact
was mutated. Full evidence remains private outside Git.

- **Applications:** `skynet-storage-boot.service` was verified
  `active`/`exited` with `Result=success` and `ExecMainStatus=0`; both mount
  guards returned success and firewall policy was compliant with no pending
  entries. After that completed, the seven existing user-manager app units
  (`adminer`, `autobrr`, `homepage`, `syncthing`, `thelounge`, `wallos`, `znc`)
  started successfully with their existing data and images and returned
  HTTP 200, or a redirect to Authelia followed by 200. Rootless `haproxy` was
  active/running on `192.168.80.46:5432` and `:18405`, backend
  `pg_primary`/server `pg96` was UP and Patroni leader `pg96` was healthy.
  `radarr-4k` and `whisparr` were restarted through their existing managed
  units after the provider was healthy; both completed database startup,
  listened, answered HTTP 200 and reported healthy. All nine applications were
  recovered with their existing data.
- **Fresh recovery evidence and timers:** Non-destructive publish, mirror,
  upload and restore-validation timers were restored first, producing fresh
  successful Rocky applications publish -> Plex mirror -> sampled restore
  validation, Fedora-media Plex publish -> Blacktop mirror -> restore
  validation, pg96 logical backup -> remote upload, and pg95 isolated restore
  validation covering 42 databases. After that evidence passed, the three
  destructive maintenance timers (`app-state-backup@rocky-apps-maintain.timer`,
  `app-state-backup-maintain.timer` and
  `postgres-logical-backup-remote-maintenance.timer`) were restored. Every
  previously enabled timer is enabled, active and waiting with a future
  next-elapse; no maintenance catch-up service ran. Recovery point identifiers
  remain in private evidence only.
- **Post-recovery verification:** No `BlackboxProbeFailed` or other
  reboot-related alert remained; only the pre-existing suppressed
  `HostDiskSpaceHigh` warnings for `rocky` and `plex` were present. The
  pre-existing rootless `podman.service` and legacy `phase1-mount-check.service`
  failures remain outside this recovery. No production reboot was repeated and
  no live Ansible deployment was performed.
- **Remediation status:** Focused repository fixes and regression coverage for
  rootless storage-boot ordering and PostgreSQL startup readiness were
  subsequently merged, deployed through managed paths and verified; the
  approved repeat reboot passed as recorded below.

## Pre-reboot remediation deployment — 29–30 December 2026

After synchronizing `main` to `origin/main` `7c28290b` (PRs #853 and #854),
scoped check-mode previews were run before managed deployment. Preview exposed a
pre-existing compatibility gap in the merged readiness validation: service
firewall identity-only caller preparation passes partial PostgreSQL metadata
(`enable` only) to `podman_services`, which the new readiness resolver treated
as a full declaration. A narrow worktree fix in
`ansible/roles/podman_services/tasks/sub_tasks/init.yml` skips readiness-target
resolution for `podman_services_prepare_execution_only`; its regression case
and the complete non-integration unit suite passed (`2619 passed, 6 skipped`).
This additional correction was applied from the protected worktree for the
deployment and is published separately as PR #855 (commit `ebb31293`); merge it
before relying on a fresh checkout of `main` for another deployment.

- **Storage boot ordering:** `system_storage_boot` was previewed and deployed
  through the managed system role. `skynet-storage-boot.service` remains
  `active`/`exited` with `Result=success` and `ExecMainStatus=0`; its installed
  `Before=` now adds `user@24137..24143.service`. Every managed Rocky rootless
  account (43 entries, including the role-owned Infisical and NetBox accounts)
  is present in `Before=`, its `user@<uid>.service` manager reports
  `After=skynet-storage-boot.service`, and the persistent
  `user@1021..1026.service` firewall dependencies remain governed by the
  existing `45-skynet-mgt-firewall.conf` drop-ins. Pre-existing legacy
  `podman-p1-*`/`podman-rocky-haproxy` accounts remain outside this managed
  set, as before.
- **PostgreSQL startup readiness:** managed deployment updated the generated
  Quadlets for all 17 rootless catalog PostgreSQL services and Infisical (18
  units total), installing `/usr/local/bin/skynet-require-postgres` with the
  repository SHA-256. Every guarded unit has the readiness `ExecStartPre` after
  its existing ZFS guards and retains `WantedBy=default.target`; no other
  rootless unit gained the readiness guard. Credential-free readiness probes
  succeeded for every guarded catalog account and the Infisical account.
- **Image preservation and generated state:** all 44 managed rootless Quadlet
  `Image=` references are unchanged from the pre-deployment capture. Managed
  deployment added the current repository ZFS rootful guard where missing and
  refreshed only the expected service Quadlets/Traefik configuration; no image
  pull/update task changed an image.
- **Health and protection:** all managed rootless containers remain running
  (healthy where health checks exist), the three rootful containers remain
  active, all 76 Prometheus targets are UP, and firewall policy remains
  `compliant: true` with no pending entries. Private HTTP checks returned 200
  for Adminer, Autobrr, Homepage, Syncthing, The Lounge, Wallos, ZNC,
  Radarr-4K and Whisparr. The only active Alertmanager alert is the pre-existing
  `HostSwapHigh` warning for Rocky that began at 07:49 UTC before this work;
  the two suppressed `HostDiskSpaceHigh` warnings remain.
- **Fresh protected recovery cycles:** managed units completed successfully at
  13:27:04–13:34:27 UTC on 29 December 2026: Rocky applications publish
  (13:27:04–13:27:31), Plex protected mirror (13:27:31–13:28:18), sampled
  restore validation (13:28:18–13:28:30), Plex Fedora-media publish
  (13:28:31–13:28:50), Blacktop mirror (13:28:50–13:30:12), Blacktop restore
  validation (13:30:12–13:31:49), pg96 logical backup (13:31:49–13:32:21),
  remote upload (13:32:22–13:32:26), and pg95 isolated restore validation
  (13:32:27–13:34:27, `VALIDATED`, 42 databases). All backup, replication,
  restore-validation and maintenance timers remain enabled/active/waiting with
  future next-elapse; no catch-up maintenance ran. Private evidence is retained
  outside Git.

## Controlled repeat reboot acceptance — 30 December 2026 AEDT (PASSED)

The separately approved repeat used the same controlled procedure and one guest
reboot of Rocky VM9100, issued at 00:40:47 AEDT (29 December 2026 13:40:47 UTC)
and returning with new boot ID `ddbc0f87-8644-4277-a8c3-42908ffe9ef8` at
13:44:16 UTC. All backup timers were paused from 13:39:11–13:39:16 UTC with no
active backup jobs during the window. No manual application start or failed-unit
clearing was performed during acceptance.

- **Host, storage and SELinux:** `systemctl is-system-running` returned
  `running` with no failed system units. `skynet-storage-boot.service` completed
  `active`/`exited`, `Result=success`, `ExecMainStatus=0` (started 13:44:10,
  exited 13:44:23 UTC) with only its normal start/finish journal entries and no
  fallback import. Both approved pools (`firecuda`, `matrix`) imported ONLINE
  with their exact GUIDs; all six approved mounts returned the exact ZFS
  source/VFS options (`firecuda/data` and `firecuda/opencloud` `ro`); the five
  pre-cutover snapshots were present; upstream ZFS units stayed masked,
  `/etc/zfs/zpool.cache` remained empty and no managed fstab entry was present.
  SELinux stayed `Enforcing` with no AVC denials since boot; the restricted
  receiver repository remained `skynet_recovery_repo_t`.
- **Firewall and persistent ordering:** policy check reported
  `compliant: true`, `rules_compliant: true`, no pending entries and the same
  policy-sha256; `skynet-mgt-firewall.service` remained active and its reconcile
  timer enabled. All six `user@1021..1026` managers retained the managed
  firewall drop-in, every one of the 43 managed rootless managers reported both
  `Before=user@<uid>.service` on `skynet-storage-boot.service` and
  `After=skynet-storage-boot.service`, and all 18 PostgreSQL/Infisical readiness
  helper probes passed after boot.
- **Applications and PostgreSQL:** all 43 managed rootless containers returned
  running/healthy (including all 17 guarded catalog PostgreSQL services and
  Infisical, plus Sportarr/Unpackerr), and all four rootful containers returned
  running. No manual intervention was used. PostgreSQL remained `pg96` leader
  with `pg95`/`pg97` streaming and zero lag; `.48` stayed absent from Patroni and
  every `pg_hba.conf`, `.20`/`.59` remained once and `.46` 26 times on each node,
  and `.48`/`.20` sessions were zero. Private HTTPS endpoints for Adminer,
  Autobrr, Homepage, Syncthing, The Lounge, Wallos, ZNC, Radarr-4K, Whisparr,
  NetBox and Infisical returned HTTP 200.
- **qBittorrent VPN and UniFi:** `qbittorrent` returned healthy with the accepted
  image, `wg0` carried the default IPv4 route with a recent WireGuard handshake
  and no IPv6 route, and its local web endpoint returned success. UniFi
  remained active with listeners 11443/tcp, 8080/tcp, 3478/udp and 10003/udp;
  its HTTPS GUI returned 200 from the workstation; both adopted U6+ APs
  (`192.168.80.50`/`.51`) remained adopted and REACHABLE.
- **DNS/VRRP, NFS and monitoring:** both VIPs, Rocky, Plex and dns03 answered
  45/45 internal records with TTL 300 and SOA serial 148; Rocky held `.53` and
  Plex held `.54` with Keepalived active (dns03 `.81` answered as resolver).
  Plex mounted Rocky's read-only NFS export at `/mnt/plex-media` and listed the
  retained library contents. Prometheus reported 76/76 targets UP, 66 rules,
  Alertmanager ready; the only active alerts are the two pre-existing suppressed
  `HostDiskSpaceHigh` warnings. Pre-existing rootless `podman.service` and
  legacy `phase1-mount-check.service` failures remain outside acceptance.
- **Backup restoration and freshness:** all paused timers were restored
  enabled/active/waiting at 13:49:44–13:49:48 UTC with future next-elapse and no
  catch-up backup or maintenance service active. Fresh recovery metrics from the
  pre-reboot cycles remained successful (Rocky publish/mirror/restore, Fedora
  publish/mirror/restore, PostgreSQL backup/upload/restore-validation with 42
  databases and zero pending uploads).

This repeat satisfied Gate F prerequisite 1. Gate F was subsequently executed
under separate explicit approval and passed; VM104 is stopped/preserved under
[Rocky Gate F VM104 shutdown procedure](rocky-gate-f-vm104-shutdown.md). No
source VM, disk, snapshot or recovery artifact was changed.

The storage, boot-unit, pool and snapshot checks in
[Rocky VM9100 reboot acceptance](rocky-reboot-acceptance.md) remain the detailed
baseline procedure; this addendum records the final post-Gate-E acceptance
requirements and current expected state. Preserve VM100, VM104, all source
disks, snapshots, recovery repositories, USB media and private rollback
artifacts throughout.

## Preconditions

1. Confirm Gate E is complete and accepted: mgt and Unraid NetBox device/IP
   records are preserved without active service tags (Unraid retains only the
   separately assessed `haproxy` tag); `tags_skynet` excludes mgt and Unraid;
   `tags_node_exporter` excludes mgt; `tags_swarm*` and `device_roles_storage`
   are empty; `tags_haproxy` is Plex, Rocky and Unraid.
2. Confirm the exact Patroni `.48/32 scram-sha-256` HBA rule is absent from DCS,
   bootstrap files and all three live `pg_hba.conf` files, with `.20`, `.59` and
   `.46` rules preserved. The Unraid `.20/32` rule and `haproxy` tag remain a
   separate recommendation and are not changed by this reboot test.
3. Confirm mgt native `alloy.service` and `node_exporter.service` remain
   disabled/inactive, mgt has no legacy listeners or Docker containers, Swarm is
   inactive, and Prometheus has no mgt host targets. The active Rocky
   `http.alloy-mgt-private` probe remains expected and healthy.
4. Refresh/verify recovery evidence: the most recent Rocky application publish
   and protected mirror completed successfully, the sampled restore validation
   passed, PostgreSQL logical backup and remote upload succeeded, and the
   PostgreSQL isolated restore validation passed. Identify backup timers and
   pause/exclude scheduled maintenance for the full window using the approved
   procedure in the baseline reboot guide; do not prune recovery points.
5. Confirm all active applications, PostgreSQL, DNS/VRRP VIPs, NFS, Forgejo
   runner, firewall policy and monitoring targets are healthy immediately before
   reboot. Confirm no migration, OpenTofu apply, backup job or image rollout is
   running.
6. Capture private pre-reboot evidence: mount/pool state, container/unit state,
   firewall check and hashes, Prometheus targets/rules, PostgreSQL cluster/HBA,
   DNS/VIP answers, backup receipts and timers. Never access or import `skynet`
   or `skynetz1`.
7. The focused fixes were merged as `7c28290b`, deployed and verified, and the
   approved repeat reboot executed on 30 December 2026 AEDT passed all checks
   recorded above. The identity-only preflight compatibility fix is published as
   PR #855 and should be merged before another fresh-checkout deployment.
   Gate F was subsequently executed under separate explicit approval and
   passed; VM104 is stopped/preserved.

## Reboot window

- Use a separately approved maintenance window. Reboot Rocky VM9100 once through
  the guest command (`sudo systemctl reboot`). Do not power-cycle the Proxmox
  host and do not change VM9100 `onboot`, storage, PCI mappings or scratch disk.
- Do not manually force-import pools or force-mount datasets while the managed
  storage boot sequence is running. Do not manually start failed user managers
  or services to make acceptance pass; retain the failure and roll back or
  investigate under the baseline procedure.

## Post-reboot acceptance checks

Every check must pass before Gate F is considered eligible:

1. **Host and storage:** management access returns; `systemctl
   is-system-running` is `running` with no unexpected failed units;
   `skynet-storage-boot.service` reports `active`/`exited`, `Result=success`,
   `ExecMainStatus=0`; only `firecuda` and `matrix` are imported and healthy;
   all approved mounts and read-only flags match; upstream ZFS units remain
   masked and `/etc/zfs/zpool.cache` is empty; all five pre-cutover snapshots
   remain present.
2. **Firewall and boot ordering:** `/usr/bin/python3
   /etc/skynet-mgt-firewall/policy.py check` reports `compliant: true`,
   `pending: []`, `rules_compliant: true`; `skynet-mgt-firewall.service` and its
   reconcile timer are enabled/active; all six `user@1021..1026` managers show
   the managed `Requires=/After=skynet-mgt-firewall.service` relationship and no
   legacy custom guard unit, drop-in or nft table returns.
3. **Services and containers:** rootful Podman containers return active
   (`alloy-mgt`, `blackbox-exporter`, `qbittorrent`, `unifi`); all expected
   rootless application units return active with linger and UID identities;
   native `dns`, `keepalived`, `nfs-server`, `alloy` and `node_exporter` are
   active; the PostgreSQL HAProxy provider listens on `.46:5432`/`:18405`;
   Traefik/Authelia and the retained applications answer normally; UniFi
   listeners and adopted access points remain healthy; Plex and Forgejo runner
   remain reachable.
4. **PostgreSQL and HBA:** `pg96` remains leader with `pg95`/`pg97` streaming and
   zero lag; zero `.48` and `.20` sessions; `.48` remains absent from dynamic,
   bootstrap and live HBA on all nodes; `.20`/`.59` are present once and `.46`
   app rules remain intact (26 per node at Gate E acceptance); no unexpected
   HBA errors; no PostgreSQL/Patroni restart was performed by this test.
5. **Monitoring and alerts:** Prometheus targets are 76 active with 75 up and
   only the expected sleeping `blacktop` target down; the active Rocky
   `http.alloy-mgt-private` probe is up; there are no mgt host targets and no
   mgt/`.48` rule references; 66 rules are healthy; Alertmanager is `ready` and
   reachable; mgt native agents remain disabled/inactive and no mgt/Rocky
   monitoring connections reappear. Record any pre-existing unrelated alerts
   (for example fedora-media backup staleness or host swap/disk warnings) and do
   not attribute them to this reboot without evidence.
6. **DNS/VRRP, NFS, backups and dependencies:** Rocky owns `.53`, Plex owns
   `.54`, dns03 is standby; all 45 records return `.46` with TTL 300/SOA 148
   through both VIPs and all three peers; Plex mounts Rocky's read-only NFS
   export; backup timers return active and no missed catch-up maintenance prunes
   recovery points; Forgejo runner is active/healthy; controller tooling
   (Rocky Proxmox client environment and workstation Skynet wrapper) remains
   usable.
7. **Source boundary:** VM100 stays stopped/preserved; VM104 remained running
   only until Gate F approval and is now stopped/preserved under the completed
   Gate F record. Source disks, snapshots, recovery repos, artifacts and NetBox
   device/IP records remain preserved. Restore any paused maintenance timers
   only after acceptance and record the next-run receipt.

## Stop and rollback

If any post-reboot check fails, do not proceed to Gate F. Capture logs and
state privately, preserve failed boot evidence, and use only the scoped rollback
in the baseline reboot procedure. Do not delete pools, datasets, snapshots,
source VMs or recovery material. Gate F was separately approved and completed
after the passing repeat; see
[Rocky Gate F VM104 shutdown procedure](rocky-gate-f-vm104-shutdown.md).
