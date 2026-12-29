# Rocky Gate E — final source cleanup and VM104 shutdown prerequisites

Status: **completed with acceptance checks passed on 29 December 2026.** The
operator approved Gate E after the plan was reviewed; the execution record at
the end records the scoped live results. The baseline and procedure below are
retained as the historical approved plan. Gate F (VM104 shutdown) and the final
Rocky reboot acceptance remain separate approvals; neither was executed here.

## Scope

Gate E removes the remaining active dependencies on source VM104 (`mgt`,
`192.168.80.48`) and the dormant legacy worker identity so VM104 can be shut
down safely under Gate F. It covers:

1. obsolete NetBox tags/roles and source inventory dependencies;
2. remaining monitoring targets, stale files and native monitoring agents on
   `mgt`;
3. the single Patroni HBA entry for `192.168.80.48/32`;
4. obsolete active repository naming/couplings and classification of retained
   Rocky compatibility names;
5. acceptance evidence required before Gate F.

It does not delete NetBox device/IP records, source VM definitions, disks,
snapshots, recovery repositories, Docker volumes/images, `/opt` source data,
or private rollback captures. Gate E does not execute Gate F.

## Current baseline (29 December 2026, after Gate D)

### NetBox and Inventory

The reviewed NetBox locals still contain these legacy source identities:

- `mgt` (`role_key = server`) has tags `skynet`, `docker`, `docker_install`,
  `podman`, `podman_install`, `haproxy`, `node_exporter`, `swarm`,
  `swarm_manager`, `dns` and `technitium`; its description still names it as a
  Docker Swarm manager, application host, HAProxy endpoint and Technitium DNS
  primary. Its device record, primary IP, custom fields and
  `host_private_values` entry are retained for source rollback/history.
- `unraid` (`role_key = storage`) has tags `skynet`, `docker`, `haproxy`,
  `opentofu_managed`, `swarm` and `swarm_worker`; `device_roles_storage` is the
  only storage-role identity and is also the legacy worker inventory group.
- `tags_haproxy` currently contains `mgt`, `plex`, `rocky` and `unraid`;
  `tags_node_exporter` contains `mgt`; `tags_swarm` contains `mgt`/`unraid`;
  `tags_swarm_manager` contains `mgt`; `tags_swarm_worker` contains `unraid`.
- `ansible/group_vars/all/docker.yml` still sets
  `docker_swarm_primary_manager: mgt`; `ansible/host_vars/mgt.yml` still
  carries legacy Docker/Swarm/Podman host variables. The active service
  catalogue still uses target name `mgt` for Rocky's current `haproxy` and
  `alloy-mgt` services (see naming below).

NetBox device records must be preserved when tags/roles are removed. Removing a
tag from a device is an in-place device update; deleting a NetBox tag/role
resource is a separate global cleanup only after no device references it.

### Monitoring

Live Prometheus (after Gate D acceptance) has 78 active targets: 77 up and the
expected sleeping `blacktop` target down. Source-mgt references are:

- `node-exporter` target `instance=mgt` at `192.168.80.48:9100`
  (`source=netbox`, generated from the `node_exporter` tag);
- `blackbox-icmp` target `monitor_id=ping.mgt`, `service=mgt`,
  `instance=192.168.80.48`, still present in the live Rocky
  `file_sd/blackbox-icmp.json` (dated 24 December) even though the current
  repository `prometheus_availability_icmp_hosts` list already omits `mgt`;
- a `blackbox-http` target `monitor_id=http.alloy-mgt-private`,
  `service=alloy-mgt`, targeting `https://alloy.int.nosugarmaxtaste.com:8443`.
  This monitors Rocky's active rootful Podman `alloy-mgt` service, not the
  source VM104 host; keep it during Gate E and treat its name as a naming-pass
  item, not a source-host target.

Prometheus rules contain no `mgt` or `192.168.80.48` references. On `mgt`,
native `alloy.service` (local listener `127.0.0.1:12345`, remote writes to
Rocky Loki/Prometheus on `:8443`) and `node_exporter.service` (`*:9100`) remain
active and enabled from Gate D; Rocky has active scrape/remote-write
connections to `192.168.80.48`. These are source-host monitoring dependencies
and must be withdrawn before Gate F.

### PostgreSQL / Patroni

- `pg96` is leader; `pg95` and `pg97` are streaming replicas with zero lag.
  `pg_stat_activity` has zero sessions from `192.168.80.48` on every node.
- Each node's `/etc/patroni/config.yml` and the live Patroni dynamic DCS
  `postgresql.pg_hba` list contain one generic source-mgt rule:
  `host all all 192.168.80.48/32 scram-sha-256`. Each live
  `/var/lib/postgresql/18/main/pg_hba.conf` contains the same line (line 17).
- The live rule uses `scram-sha-256`, not `trust`; the scoped change is to
  remove only that exact `.48/32` line. The `.46/32` application-specific HBA
  rules, the `.59/32` Plex rule and the `.20/32` legacy Unraid rule are outside
  the `.48` scope and must remain unchanged unless separately approved.
- The repository role renders generic HBA rules from
  `groups['tags_haproxy']`. `mgt` must leave that group so future renders do
  not recreate `.48`; do not run the full `postgres_admin_update_pg_hba` path
  blindly while live and repository HBA lists differ or it would also reconcile
  unrelated rules/restart Patroni.

### Remaining mgt naming and active compatibility names

Two distinct groups must not be conflated:

- **Obsolete source coupling:** `docker_swarm_primary_manager: mgt` in active
  `group_vars`, active `host_vars/mgt.yml`, source tags/roles and inventory
  entries for `mgt`/`unraid`, and stale live monitoring target/file_sd
  references. These are Gate E cleanup candidates after dependencies are gone.
- **Active Rocky compatibility names:** service target `haproxy:mgt` and
  `alloy:mgt` (on controller Rocky), tags `mgt-haproxy`/`mgt-collector`, ACLs
  `mgt_backends`/`mgt_receivers` and `services_mgt_*` readiness inputs,
  `service_firewall_profile: mgt`, CLI `mgt-firewall`/`MGT_FIREWALL_*`,
  installed `/etc/skynet-mgt-firewall` and
  `/usr/local/libexec/skynet-mgt-operator`, `skynet_pg_*` slices,
  `podman_shared_network_name: mgt-services` / `mgt-services-network.service`,
  Rocky's active rootful `alloy-mgt.service` and its guard entry in
  `host_vars/rocky.yml`. These live on Rocky and are not source-VM104 runtime
  dependencies. Do not mass-rename them during Gate E; handle them in a
  separate alias/equality-tested naming migration that does not recreate
  workloads or disrupt firewall ordering.

### Required changes before Gate F (VM104 shutdown)

| Dependency | Required Gate E outcome before Gate F |
| --- | --- |
| NetBox inventory/tags/roles | `mgt`/`unraid` device records preserved, but no active service tags/roles put them in managed application, DNS, Swarm, monitoring or worker groups; obsolete tag/role definitions removed only after references are gone. |
| Prometheus/monitoring | No active scrape/probe/alert target for `mgt`/`192.168.80.48`; stale `ping.mgt` file_sd removed; mgt native Alloy and Node Exporter stopped/disabled after targets are withdrawn; only active Rocky `http.alloy-mgt-private` naming remains for the later naming pass. |
| Patroni/PostgreSQL | Exact `host all all 192.168.80.48/32 scram-sha-256` rule removed from DCS, bootstrap config and live `pg_hba.conf` on all three nodes; `.46`/`.59`/`.20` rules preserved; zero `.48` sessions; no PostgreSQL/Patroni restart. |
| Repository provenance | Obsolete `docker_swarm_primary_manager: mgt` source coupling removed/migrated and legacy `host_vars/mgt.yml` archived/removed after no active playbook target remains; historical docs/rollback artifacts retained; active Rocky compatibility names classified for later naming work. |
| Backup/recovery and health | Fresh verified Rocky/Plex/PostgreSQL/DNS/VRRP/NFS/Forgejo/monitoring checks and protected recovery points remain healthy after cleanup; source VM104/VM100 disks, snapshots, recovery repositories and recovery captures retained. |

## Proposed Gate E execution (only after explicit approval)

Execute in this order; stop and roll back the current step on any unexpected
diff, target, connection, restart or health failure. Capture private pre/post
state, hashes and rollback copies outside Git; never print secret values.

### 1. Preflight and private capture

1. Confirm Gate D acceptance still holds and capture fresh read-only baseline:
   NetBox/OpenTofu state and private inputs, generated inventory groups,
   Terraform plan in a private copy, Rocky/Plex/dns03 DNS/VRRP health,
   PostgreSQL cluster/HBA/session state, monitoring targets/config/file_sd/
   rules/dashboards, Rocky/mgt systemd states, listeners and network
   connections, NFS and backup receipts/timers.
2. Require zero `.48` PostgreSQL sessions, no active `.48:5432`/`:18405`
   listeners, zero `mgt` containers/Swarm state, and healthy replacement
   services. Record established connections between Rocky and mgt, noting the
   expected monitoring flows (`mgt:9100` scrape and mgt Alloy remote write to
   Rocky `:8443`) to be withdrawn later in this gate.
3. Capture private copies/hashes of `/etc/patroni/config.yml` and live
   `pg_hba.conf` on `pg95`/`pg96`/`pg97`, leader dynamic `/config`, Prometheus
   config and all `file_sd` files, mgt native `alloy.service`/`node_exporter`
   unit/config/drop-in state, `/opt`/home sources and relevant firewall/systemd
   metadata. Preserve existing Gate D archives separately.

### 2. NetBox and source-inventory cleanup

1. Prepare the reviewed repository change and saved targeted NetBox plan in a
   private worktree/state copy first. Proposed device-level changes:
   - `mgt`: remove active service/management tags (`docker`, `docker_install`,
     `podman`, `podman_install`, `haproxy`, `node_exporter`, `swarm`,
     `swarm_manager`, `dns`, `technitium`; remove `skynet` at this step unless
     the operator explicitly retains a non-management retention grouping).
     Keep the device record, primary IP, hardware/config fields and private
     `host_private_values` entry needed to preserve the record; update its
     description to a retained/retired source note.
   - `unraid`: change legacy `role_key = storage` to a non-worker role
     (normally `server`), and remove obsolete worker/management tags
     (`docker`, `opentofu_managed`, `swarm`, `swarm_worker`; remove `skynet`
     if no active management is intended). Retain `haproxy` temporarily until
     the separate `.20` HBA decision in step 4, or include that decision only
     with separate explicit approval; preserve the device record.
   - Remove obsolete NetBox tag definitions (`swarm`, `swarm_manager`,
     `swarm_worker`) and `device_roles_storage` only after no device references
     remain. Keep shared tags still used by active hosts (`skynet`, `docker`,
     `podman`, `haproxy`, `node_exporter`, `dns`, `technitium`, etc.).
2. Verify the saved plan changes only the reviewed devices/tag/role resources:
   no unintended device/IP/prefix/custom-field changes, no replacement, and no
   changes to Rocky/Plex/dns03/PG/pve1/blacktop/molecule-controller. Stop if
   any unrelated resource or output changes. Apply only after approval;
   re-plan to a complete no-op and capture post-state.
3. Regenerate the private NetBox dynamic inventory and verify service groups:
   no `tags_swarm`/`tags_swarm_manager`/`tags_swarm_worker` hosts,
   `tags_haproxy` no longer contains `mgt` and `tags_haproxy` still contains
   the active/retained hosts required for `.59`/`.46` rules, `tags_node_exporter`
   excludes `mgt`, `tags_dns`/`tags_technitium` exclude `mgt`, no
   `device_roles_storage` worker group, and controller/application groups
   remain unchanged. Run repository static/inventory tests and offline syntax
   checks before any live role run.

### 3. Monitoring cleanup

1. With the NetBox `node_exporter` tag removed and inventory refreshed, render
   the Prometheus configuration/file_sd in a private check first. Expected diff:
   - remove the `mgt` node-exporter static target at `192.168.80.48:9100`;
   - remove stale `ping.mgt` (`192.168.80.48`) from live
     `blackbox-icmp.json` by reconciling to the current repository
     `prometheus_availability_icmp_hosts`;
   - keep `blackbox-http` `http.alloy-mgt-private` (Rocky service) and every
     other target/rule unchanged.
2. Apply only that approved Prometheus/file_sd configuration through the
   supported monitoring path, using an approved config-check/reload or
   maintenance window if required. Verify active targets decrease by exactly
   the two mgt host targets (78 -> 76 active; only expected sleeping blacktop
   remains down), no scrape errors for remaining targets, rules/alerts still
   evaluate, and the active Rocky `alloy-mgt` probe remains healthy. Preserve
   pre-change config/file_sd privately; stop on any unrelated target or
   dashboard/rule change.
3. Only after Prometheus no longer targets `.48`, stop and disable the native
   source-VM monitoring agents on `mgt`:
   `systemctl disable --now alloy.service node_exporter.service` (scoped to
   those named units). Verify both inactive/disabled, listeners
   `127.0.0.1:12345` and `*:9100` absent, no new Rocky/mgt established
   monitoring connections, and no failed units. Preserve unit drop-ins,
   `/etc/alloy` configuration/data and images/source data; do not remove
   packages, Docker engine, source accounts, `/opt`, or rollback captures. If
   Gate F is delayed, document the retained stopped units and re-enable
   procedure in private rollback evidence.

### 4. Scoped Patroni `.48` HBA withdrawal

1. Confirm zero `.48` database sessions and no source-mgt listener; capture
   exact dynamic DCS list, bootstrap files and live `pg_hba.conf` hashes on all
   three nodes. Confirm the only change is removal of
   `host all all 192.168.80.48/32 scram-sha-256`.
2. Update the reviewed inventory/repository desired state by keeping `mgt`
   outside `tags_haproxy` through the NetBox change (step 2), and verify a
   private HBA render no longer emits `.48`. Do not run the full repository
   HBA task while other live/repository differences exist (for example the
   active `.46` app-specific rules and `.20` legacy Unraid rule).
3. On the Patroni leader, use the supported REST `/config` PATCH with the
   complete current `postgresql.pg_hba` list minus only the exact `.48` line;
   do not replace the list with a stale template. Update the
   `bootstrap.dcs.postgresql.pg_hba` copy in `/etc/patroni/config.yml` on
   each node with validated scoped edits/backups so a future bootstrap does
   not recreate `.48`. Do not restart Patroni or PostgreSQL; if Patroni does
   not propagate the HBA change/reload automatically by its supported dynamic
   config path, stop and seek separate approval rather than restarting.
4. Verify on all three nodes: DCS config, bootstrap config and live
   `pg_hba.conf` omit `.48`; PostgreSQL `pg_hba_file_rules` omits `.48`; the
   `.46` app-specific rules, `.59` and `.20` rules remain byte-for-byte or
   semantically unchanged; leader `pg96` and streaming replicas `pg95`/`pg97`
   are healthy with zero lag; existing app connectivity and logical/remote
   backup timers pass; zero `.48` sessions. Preserve pre/post private captures
   and rollback list. Removal of `.20/32` or Unraid's `haproxy` tag is a
   separate decision, not part of this `.48` scope.

### 5. Repository naming and source coupling cleanup

1. After step 2 removes active swarm hosts, remove or migrate the obsolete
   `docker_swarm_primary_manager: mgt` setting in active group vars and remove
   legacy mgt host vars/docker-swarm labels from the active inventory once no
   playbook target/runbook requires them. Keep rollback instructions and
   captured copies in private/history; do not delete source records.
2. Update affected repository tests/fixtures and validation scripts so active
   inventory has no source mgt dependency while legacy rollback fixtures remain
   deliberate. Run focused tests, the repository unit suite, Ruff, Ansible
   lint/syntax checks, `git diff --check` and offline OpenTofu validation; do
   not run live provider plans outside an explicitly approved window.
3. Preserve and document active Rocky compatibility names (`haproxy:mgt`,
   `alloy:mgt`, `mgt-haproxy`/`mgt-collector`, `mgt_backends`/`mgt_receivers`,
   `mgt` firewall profile/CLI/installed paths, `mgt-services` network,
   `alloy-mgt.service`) for a later naming migration. Rename active docs to
   distinguish historical mgt from the controller without rewriting historical
   evidence/source rollback commands. Do not rename persistent runtime
   paths/units/network in Gate E.

### 6. Gate E acceptance and Gate F readiness

Gate E is complete only when all of the following are captured and pass:

- NetBox/OpenTofu post-apply plan is no-op for the reviewed scope; inventory
  has no active `mgt`/`unraid` worker, DNS, Swarm or `node_exporter` groups;
  source device/IP records and rollback copies are preserved.
- Prometheus has no target/config/rule reference to `mgt` or
  `192.168.80.48` (apart from the intentional active Rocky `alloy-mgt` service
  name), active targets/rules and dashboards are healthy except expected
  sleeping blacktop, and `mgt` native Alloy/Node Exporter are inactive/disabled
  with no `.48` monitoring connections/listeners.
- Patroni dynamic/bootstrap/live HBA files on all three nodes omit only the
  `.48` rule, `.46`/`.59`/`.20` rules remain, cluster streaming is healthy,
  zero `.48` sessions, no PostgreSQL/Patroni restart, and backup timers and
  protected restore evidence pass.
- Rocky/Plex/dns03 DNS and VRRP (`.53`/`.54`, TTL 300, SOA 148), nine HTTPS
  applications, Rocky firewall compliance, NFS read-only mount, Forgejo runner
  health and PostgreSQL logical/remote backups remain healthy.
- Repository validation passes for the cleanup change; only active Rocky
  compatibility naming remains, clearly classified for later work.
- Fresh protected/recovery copies of Rocky/Plex/PostgreSQL are captured/verified
  before Gate F; source VM100 remains stopped/preserved and VM104 remains
  untouched until separate Gate F approval.

## Rollback and stop conditions

- **Stop immediately** on any `.48` session/client, unexpected NetBox resource
  or inventory group, monitoring target/rule regression, unexpected service
  restart, Patroni/PostgreSQL restart requirement, HBA propagation failure,
  non-target HBA change, backup/NFS/application/DNS regression or any missing
  rollback capture.
- **NetBox:** restore the captured previous locals/state or apply the
  inverse device tag/role change from the saved plan; re-plan and verify
  generated inventory and all device/IP records unchanged.
- **Monitoring:** restore captured Prometheus config/file_sd, reload, verify
  previous targets/health; re-enable/start only the named mgt native units if
  rollback requires their previous state. Preserve the stopped-unit evidence.
- **Patroni HBA:** PATCH the captured exact previous `postgresql.pg_hba` list
  back through the leader REST API and restore captured
  `/etc/patroni/config.yml` files; verify `.48` restoration on all three live
  HBA files without restarting Patroni/PostgreSQL. If rollback cannot be
  proved reload-only, stop before any change.
- **Repository:** revert the focused cleanup commit; keep historical/source
  rollback records intact.

## Explicitly not part of Gate E execution

- No shutdown or deletion of VM104/VM100, no disk/snapshot/snapshot-metadata
  deletion, no Proxmox/OpenTofu replacement or state destruction, no NetBox
  device/IP record deletion, no source recovery repository or USB change.
- No PostgreSQL/Patroni restart, no production reboot, no Docker/Podman prune,
  no `mgt` Docker/Podman/service/data deletion, no `skynet`/`skynetz1` access.
- No Gate F VM shutdown and no Gate E live mutation from this document; each
  live step requires separate explicit approval after review of its saved
  plan/captures.

## Execution record (29 December 2026)

Gate E began only after the focused repository implementation PR #852 was
reviewed and merged as `fcf52542`. All live work was scoped to the approved
NetBox inventory, Rocky monitoring configuration, mgt monitoring agents and
PostgreSQL HBA procedure; no source VM, disk, snapshot, recovery repository or
rollback artifact was deleted and no source VM was shut down.

### 1. NetBox and source inventory

- A fresh saved plan from the merged `main` contained exactly four resource
  updates (`0 add, 4 change, 0 destroy`) and one expected output update:
  - `netbox_device.hosts["mgt"]` description changed to the retained-source
    note and all 11 active tags removed;
  - `netbox_device.hosts["unraid"]` description changed, role changed from
    `storage` to `server`, and tags reduced to the retained `haproxy`;
  - `netbox_ip_address.mgmt["mgt"]` and `["unraid"]` descriptions followed the
    preserved device records.
- The saved plan applied successfully; all global NetBox tag and device-role
  definitions were retained, and a post-apply full plan reported **No changes**.
  NetBox state SHA-256 after apply:
  `2e2220a6e139ed8b0e922a34903fc12e23c74e794c6db05a72ac03f8c228436f`.
- The refreshed private inventory confirms `tags_swarm`,
  `tags_swarm_manager`, `tags_swarm_worker` and `device_roles_storage` are
  empty; `tags_node_exporter` is `dns03`, `pg95`, `pg96`, `pg97`, `plex`,
  `rocky`; `tags_haproxy` is `plex`, `rocky`, `unraid`; `tags_skynet` excludes
  `mgt` and `unraid`; `mgt` and `unraid` device/IP records remain present for
  retention.

### 2. Monitoring targets and mgt agents

- Exact obsolete entries were removed from the live Rocky Prometheus files with
  private backup/hash capture: the `mgt` node-exporter target block for
  `192.168.80.48:9100` and the `ping.mgt`/`192.168.80.48` blackbox-ICMP file_sd
  entry. Ownership, mode and SELinux context were preserved; `promtool check
  config` passed with 6 rule files and all configured rules valid.
- Prometheus reloaded via `SIGHUP` with **PID 11607 and container ID/start time
  unchanged** (no container restart). Active targets changed from 78 to 76:
  75 up and only the expected sleeping `blacktop` target down. The active Rocky
  `http.alloy-mgt-private` probe remains present and up; no mgt host targets or
  mgt/`.48` rules/config references remain.
- Alertmanager is `ready` (version 0.34.2), target up and `/-/healthy` returned
  OK. All 66 Prometheus rules are healthy. Existing active alerts observed
  after acceptance are pre-existing `fedora-media` stale verification/mirror
  alerts and `HostSwapHigh` (with `HostDiskSpaceHigh` suppressed), not caused by
  Gate E; document them separately rather than treating them as new regressions.
- After targets were withdrawn, native `alloy.service` and
  `node_exporter.service` on mgt were disabled and stopped. Both are
  `disabled/inactive`; listeners `127.0.0.1:12345` and `*:9100` are absent;
  source unit/config hashes and `/opt` data sizes are unchanged. No mgt/Rocky
  monitoring connections remain.
- Operational note: `skynet check prometheus` stalled in pre-existing Ansible
  lazy-container deepcopy during template validation (`availability_http_file_sd`).
  The scoped live update therefore used exact template-derived file deltas with
  backups, `promtool` validation, atomic replacement and SIGHUP reload. The
  validation performance issue is an unrelated follow-up and no role code was
  changed for Gate E.

### 3. PostgreSQL HBA withdrawal

- Patroni dynamic DCS `postgresql.pg_hba` contained exactly one
  `host all all 192.168.80.48/32 scram-sha-256` rule. It was removed through the
  leader REST `PATCH /config` endpoint (HTTP 200, 43 -> 42 rules). The exact
  same rule was removed from `bootstrap.dcs.postgresql.pg_hba` in
  `/etc/patroni/config.yml` on `pg95`, `pg96` and `pg97`; all other lines were
  preserved byte-for-byte.
- Live `pg_hba.conf` propagated on all three nodes without a PostgreSQL or
  Patroni restart: Patroni MainPIDs/start timestamps and PostgreSQL main PIDs
  were unchanged on every node. All nodes have zero `.48` HBA entries, zero
  `pg_hba_file_rules` errors and zero `.48` sessions; `.20`/`.59` rules remain
  once each and all 26 `.46` app rules remain on every node. `pg96` remains
  leader with `pg95`/`pg97` streaming and zero lag.

### 4. Unraid `.20` HBA rule and retained `haproxy` tag assessment

- Confirmed zero PostgreSQL sessions from `192.168.80.20` on all three nodes,
  no Prometheus target for Unraid/`.20`, no reply to ping/no resolved neighbor
  from the workstation, and no established `.20` connections to Rocky or Plex;
  Unraid VM100 remains stopped/preserved and has no active inventory role.
- The exact `.20/32 scram-sha-256` HBA rule remains on all three nodes and the
  Unraid NetBox `haproxy` tag remains retained (Unraid role is `server`).
- **Scoped recommendation (not executed):** remove only the `.20/32` HBA rule
  through the same leader PATCH/bootstrap update/reload-only procedure and
  remove the Unraid `haproxy` tag in a separate reviewed NetBox plan, preserving
  the Unraid device/IP record. Verify `tags_haproxy` becomes `plex`/`rocky` and
  HBA rule counts before/after. Do not combine with `.48` or execute without
  separate approval.

### 5. Repository source coupling, naming and remaining VM104 dependencies

- Active source coupling was removed in PR #852: `host_vars/mgt.yml`,
  `host_vars/unraid.yml`, active source management tags and the hard-coded
  `docker_swarm_primary_manager: mgt` are gone; generic Swarm primary manager is
  derived from `tags_swarm_manager` (empty-safe, no Rocky redirect); empty
  legacy Swarm/storage groups are covered by tests; legacy Swarm label fixtures
  and historical docs are retained. `docs/container-runtimes.md` records the
  retired mgt manager and active-manager requirement for optional join tests.
- Remaining active dependencies on VM104 were audited: no active inventory
  groups/tags include mgt; no Prometheus mgt host target/rule; no mgt HBA rule
  or session; mgt has Docker inactive-Swarm with zero containers, native
  monitoring agents disabled/inactive, Keepalived disabled/inactive, no legacy
  listeners, and no remaining app/monitoring/database connections. Residual
  listeners are Tailscale and systemd's socket endpoint only. The retained
  NetBox device/IP record, private rollback captures and active Rocky
  compatibility names (`haproxy:mgt`, `alloy:mgt`/`alloy-mgt`,
  `mgt-firewall`/`/etc/skynet-mgt-firewall`, `mgt-services`, operator/slice
  paths) are not VM104 runtime dependencies; naming follow-up is prepared
  separately in
  [controller-neutral naming plan](rocky-controller-neutral-naming-plan.md).

### 6. Dependency, health and recovery acceptance

- **DNS/VRRP:** 45/45 records with TTL 300/SOA 148 through `.53`, `.54` and all
  three peers; Rocky `.53` active, Plex `.54` active, dns03 standby active.
- **Rocky health:** firewall check compliant/unchanged (`changed: false`,
  `families [4,6]`, `pending: []`); 18 sampled rootless application units
  active; rootful containers (`alloy-mgt`, `blackbox-exporter`, `qbittorrent`,
  `unifi`) active; native `dns`, `keepalived`, `nfs-server`, `alloy` and
  `node_exporter` active. Sixteen sampled HTTPS/application endpoints returned
  HTTP 200 (including NetBox, Forgejo, Adminer, Grafana, Prometheus, Infisical,
  Homepage, Vaultwarden, Gotify, Wallos, Autobrr, The Lounge, ZNC, Syncthing,
  UniFi and Plex identity); Forgejo runner active/healthy; NFS export mounted
  read-only and readable; controller Proxmox tooling imports
  `proxmoxer 2.3.0`/`requests 2.34.2`.
- **Protective backup refresh:** Rocky `rocky-apps` publish succeeded
  (`05:26:27–05:27:09 UTC`), Plex protected mirror verified a recovery point
  (`05:27:15–05:28:21 UTC`) and sampled restore validation succeeded
  (`05:28:26–05:28:39 UTC`); PostgreSQL logical backup succeeded
  (`05:28:54–05:29:20 UTC`), remote upload succeeded
  (`05:29:22–05:29:26 UTC`) and isolated restore validation succeeded on pg95
  (`05:29:32–05:31:34 UTC`). All timers remain active with successful results;
  recovery point IDs remain in private evidence only.
- **Gate F/reboot boundary:** Gate F shutdown procedure is prepared only in
  [Rocky Gate F VM104 shutdown procedure](rocky-gate-f-vm104-shutdown.md); final
  reboot acceptance is prepared only in
  [Rocky final post-Gate-E reboot acceptance](rocky-final-reboot-acceptance.md).
  No reboot or VM104 shutdown was executed.
