# Rocky final post-Gate-E reboot acceptance

Status: **executed 29 December 2026; FAILED — NO-GO for Gate F.** The single
approved guest reboot was performed; storage/boot, firewall ordering,
PostgreSQL/HBA, DNS/VRRP, NFS, monitoring, UniFi, Forgejo and source-boundary
checks passed, but nine retained rootless applications were not healthy and
paused backup timers were not restored. This remains the controlled procedure
for a future separately approved repeat after remediation. Do not execute Gate F
or reboot Rocky again from this record.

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
  manually.
- `radarr-4k` and `whisparr` failed application database initialization at
  05:59:33/05:59:35 UTC, returning HTTP 502 and firing `BlackboxProbeFailed`.
  Their containers started before rootless `haproxy.service` finished starting
  (05:59:30 UTC) and before the PostgreSQL backend was marked UP (05:59:35 UTC);
  both applications entered non-recoverable startup failure while their
  containers still report healthy. They were not manually restarted.
- Pre-existing rootless `podman.service` failures and the legacy
  `phase1-mount-check.service` failure in `podman-p1-guard` were observed and
  not cleared.

Preflight investigation resolved the `fedora-media` stale/verification alerts:
Blacktop `prometheus-node-exporter.service` had failed on 26 December with
`bind: cannot assign requested address`; after reset-failed/start, metrics
resumed and the three alert rules became inactive. Backup jobs had succeeded and
no recovery point was altered. Backup/mirror/restore/PostgreSQL timers were
paused for the window and remain disabled/inactive because acceptance failed;
restoration is deferred until a separately approved remediation and passing
repeat acceptance. Full private evidence is retained outside Git. Gate F was not
executed; VM104 remains running.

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
7. **Source boundary:** VM100 stays stopped/preserved and VM104 remains running
   until separate Gate F approval; source disks, snapshots, recovery repos,
   artifacts and NetBox device/IP records remain preserved. Restore any paused
   maintenance timers only after acceptance and record the next-run receipt.

## Stop and rollback

If any post-reboot check fails, do not proceed to Gate F. Capture logs and
state privately, preserve failed boot evidence, and use only the scoped rollback
in the baseline reboot procedure. Do not delete pools, datasets, snapshots,
source VMs or recovery material. Gate F remains a separate explicit approval.
