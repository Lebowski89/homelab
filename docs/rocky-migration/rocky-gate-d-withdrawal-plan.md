# Rocky Gate D — dormant Swarm and legacy mgt service withdrawal plan

Status: **completed with acceptance checks passed on 29 December 2026.** The
operator approved this Gate D scope after the read-only preparation capture and
rollback prerequisites were reviewed. The preparation plan below is retained
as the historical approved procedure; the execution record at the end records
the completed withdrawal and acceptance evidence. It did not remove source
VM100/VM104, disks, snapshots, recovery repositories, volumes, images, source
appdata or rollback artifacts.

## Pre-execution read-only state on mgt (`192.168.80.48`)

The following was the pre-execution baseline captured on 29 December 2026 (the
withdrawal recorded below has since changed this state):

- Docker engine is active (`29.6.2`) and mgt is the sole ready Swarm manager:
  `LocalNodeState=active`, `ControlAvailable=true`, cluster ID
  `w7bcm4chn7ea2zuhage2qc0hb`, 4 nodes recorded (mgt Ready/Active/Leader; Plex,
  swarm and Unraid all Down/Drain or Down/Active). No Docker containers exist
  (`docker ps -aq` empty).
- 23 Swarm stacks / 26 services remain as dormant metadata. All are 0/0 except
  `blackbox-exporter_blackbox-exporter` (0/1), `technitium-secondary_technitium-secondary`
  (0/1), and `haproxy_haproxy` (global 0/0). Exact stack set:
  `alertmanager`, `authelia`, `autobrr`, `blackbox-exporter`, `gotify`, `grafana`,
  `haproxy`, `imagemaid`, `kometa`, `loki`, `netbox`, `prometheus`, `qbittorrent`,
  `scraparr`, `seerr`, `syncthing`, `tautulli`, `technitium-primary`,
  `technitium-secondary`, `traefik`, `vaultwarden`, `wallos`, `znc`.
- 12 legacy Swarm configs and the legacy Swarm secret definitions remain
  (secret names captured privately; no secret values were read). Docker volumes:
  8 local volumes including `alloy-state`, `media_nfs`, five hash-named volumes
  and one additional hash-named volume — **preserve all volumes unchanged**.
  Docker networks are only the default `bridge`, `docker_gwbridge`, `host`,
  `host`, `none`, `ingress` and `overlay` Swarm networks.
- Legacy rootless HAProxy is active on mgt as `podman-haproxy` UID/GID 1011
  user unit `haproxy.service` (plus `haproxy-network.service`), listening only on
  `192.168.80.48:5432` and `192.168.80.48:18405` via `rootlessport` PID 4410.
  Metadata: `/var/lib/podman-services/haproxy.yml`,
  `/var/lib/podman-services/accounts/podman-haproxy.yml`; generated quadlets:
  `/var/lib/podman-haproxy/.config/containers/systemd/{haproxy.container,haproxy.network}`;
  read-only config bind `/opt/haproxy`; home `/var/lib/podman-haproxy` (contains
  retained cutover backup directories).
- Rootful `alloy-mgt.service` is failed (`Result=exit-code`,
  `ExecMainStatus=137`); generated from `/etc/containers/systemd/alloy-mgt.container`
  and `/etc/containers/systemd/alloy-mgt.env` with drop-in
  `/etc/systemd/system/alloy-mgt.service.d/45-skynet-mgt-firewall.conf`; metadata
  `/var/lib/podman-services/alloy-mgt.yml`; `/opt/alloy` config/data exists.
  Rootful `podman ps -a` is empty.
- Related inactive rootful units `technitium-primary.service` and `unifi.service`
  are generated from retained source rollback files under `/etc/containers/systemd/`
  and are **not** part of this Gate D removal; preserve them with `/opt/technitium`,
  `/opt/haproxy`, `/opt/alloy` and all source appdata/rollback data.
- mgt `keepalived.service` is disabled/inactive (Gate C); native `alloy.service`
  and `node_exporter.service` remain active and are not in Gate D scope.

## Preflight and evidence capture (before any mutation)

1. Confirm Gate C is complete, both VIPs/DNS are healthy, and refresh private
   evidence: Rocky/Plex/dns03 DNS/VRRP health, PostgreSQL leader/replicas,
   Rocky managed firewall compliance, application HTTP checks, monitoring
   targets, backup timers and NFS. Require zero established clients on mgt
   HAProxy endpoints and zero `.48` database sessions:
   - on mgt: `ss -Htn state established '( sport = :5432 or sport = :18405 )'`
     must be empty; no Docker tasks/containers may exist;
   - on pg95/pg96/pg97: `SELECT count(*) FROM pg_stat_activity WHERE
     client_addr = '192.168.80.48'::inet;` must return 0 on every node;
   - confirm Rocky `haproxy:mgt` on `192.168.80.46` remains active/protected and
     `postgres` traffic is served by the Rocky provider.
2. Capture private rollback artifacts with hashes under a new Gate D capture
   directory (root-only where secrets may exist; never place values in Git):
   - full `/var/lib/docker/swarm` archive (contains Swarm metadata and secret
     encryption material — keep private and mode-0600), `/etc/docker`,
     `docker info`/`node ls`/`stack ls`/`service ls`/`config inspect` metadata/
     `secret ls`/`network ls`/`volume ls`/`docker ps -a`, and stack/service/
     config/secret name sets;
   - `/etc/containers/systemd/alloy-mgt.container`,
     `/etc/containers/systemd/alloy-mgt.env`,
     `/etc/systemd/system/alloy-mgt.service.d/45-skynet-mgt-firewall.conf`,
     `/var/lib/podman-services/alloy-mgt.yml`;
   - `/var/lib/podman-haproxy/.config/containers/systemd/haproxy.container`,
     `haproxy.network`, `/var/lib/podman-services/haproxy.yml`,
     `/var/lib/podman-services/accounts/podman-haproxy.yml`, user-unit state and
     `/var/lib/systemd/linger/podman-haproxy` state; preserve `/opt/haproxy`,
     `/opt/alloy`, `/var/lib/podman-haproxy` and all Docker volumes in place;
   - mgt systemd unit state and listener snapshot before change, plus a SHA-256
     manifest of captured artifacts. Record exact rollback order.
3. Stop on any nonzero active client count, unexpected Docker container/task,
   missing rollback capture, or failed Rocky/Plex/DNS/PostgreSQL health check.

## Ordered withdrawal steps (after explicit Gate D approval)

### A. Dormant Docker Swarm metadata/workloads

1. Reconfirm `docker ps -aq` is empty and all 26 services have zero running,
   active, or desired non-zero replicas (`docker service ls` shows only `0/0`,
   `0/1` for blackbox/technitium-secondary, or global `0/0` for haproxy).
2. Remove each of the 23 stacks using Docker's supported stack command, one at
   a time, for example:
   `docker stack rm alertmanager` … `docker stack rm znc` (use the exact sorted
   list above). After each command verify no container or task appears.
3. Verify `docker service ls -q` is empty and `docker ps -aq` remains empty.
   Remove only remaining stack-owned Swarm configs/secrets through Docker CLI
   (`docker config rm` for every remaining config ID; `docker secret rm` for
   every remaining secret ID); do not read or print secret values. Confirm no
   custom Docker network remains beyond defaults; do not remove volumes.
4. Back up/verify the private `/var/lib/docker/swarm` archive, then run
   `docker swarm leave --force` on mgt. Verify `docker info --format
   '{{.Swarm.LocalNodeState}}'` is `inactive`, no `docker service`/`node`
   manager state remains, and ports 2377/tcp, 7946/tcp+udp are no longer
   listening from Dockerd. Keep Docker engine itself running unless separately
   approved; preserve all 8 volumes, images and recovery data in place. Do not
   run `docker system prune`, `docker volume prune` or `docker image prune`.

### B. Legacy rootless HAProxy listeners on mgt

**Do not run `skynet remove haproxy`**: the current catalogue target
`haproxy:mgt` resolves to the active Rocky controller provider, not this legacy
mgt rootless unit. Perform the scoped legacy-unit cleanup instead.

1. Reverify no established connections to `.48:5432`/`.48:18405` and capture
   current user-unit/quadlet/metadata hashes.
2. As the locked `podman-haproxy` account (UID/GID 1011), disable and stop only
   `haproxy.service` and its generated network unit:
   `sudo -u podman-haproxy env XDG_RUNTIME_DIR=/run/user/1011
   DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1011/bus systemctl --user
   disable --now haproxy.service haproxy-network.service`.
   Verify no `haproxy`/`rootlessport` process remains and no listener on
   `192.168.80.48:5432` or `:18405`; verify no `haproxy` Podman container
   remains and remove the owned `haproxy` Podman network with
   `podman network rm haproxy` as that account if it still exists.
3. Retire only metadata-listed generated files
   `/var/lib/podman-haproxy/.config/containers/systemd/haproxy.container` and
   `haproxy.network`; remove `/var/lib/podman-services/haproxy.yml`;
   disable lingering for `podman-haproxy` if no other unit uses it. Preserve
   `/var/lib/podman-haproxy` home/cutover backups and `/opt/haproxy` unchanged.
   Keep the `podman-haproxy` account and captured account metadata/rollback
   archive; do not delete images or data.
4. Verify mgt listener list contains no `.48:5432`/`:18405`; verify existing
   mgt fail-closed firewall/reconcile guard remains active and no Rocky provider
   interruption occurred.

### C. Failed rootful `alloy-mgt.service`

1. Reconfirm `alloy-mgt.service` remains failed/inactive with no
   `alloy-mgt` container (`podman ps -a` empty), capture generated unit/source,
   drop-in, env file and `/opt/alloy` ownership/paths.
2. Run `systemctl stop alloy-mgt.service` (no-op or failed state), then
   `systemctl reset-failed alloy-mgt.service`; remove only the metadata-owned
   generated source files `/etc/containers/systemd/alloy-mgt.container` and
   `/etc/containers/systemd/alloy-mgt.env`, the unit drop-in directory
   `/etc/systemd/system/alloy-mgt.service.d/`, and
   `/var/lib/podman-services/alloy-mgt.yml`; run
   `systemctl daemon-reload`. Remove any
   rootful `mgt-services` Podman network only if no other unit or container
   uses it; preserve its definition in the private archive and preserve
   `/opt/alloy` config/data and all images/volumes.
3. Verify `alloy-mgt.service` is `not-found`/absent, no failed units remain, no
   `alloy-mgt` container exists, and no listener on 22345/tcp or old service
   sockets remains. Do not delete `/opt/alloy`, images or volumes.

### D. Explicitly preserved items (not Gate D execution)

- Keep native `alloy.service` and `node_exporter.service` on mgt active for now;
  their monitoring cleanup (including Prometheus mgt targets) is a separate
  approved monitoring cleanup gate.
- Keep dormant/inactive `technitium-primary.service`, `unifi.service`, their
  source Quadlets, `/opt/technitium`, `/opt/unifi`/source appdata and all source
  VM/disk/snapshot/recovery artifacts unchanged.
- Keep Patroni HBA `192.168.80.48/32` entries unchanged; remove only under a
  separate approved PostgreSQL HBA reload review.
- Keep `docker_swarm_primary_manager: mgt` in the repository as rollback-only
  until Gate D live verification passes; then propose its removal/migration in
  a separate reviewed repository change with tests. Do not point it at Rocky
  while legacy Swarm rollback metadata is still retained.
- Keep NetBox `mgt` device/tags and legacy source tags for Gate E; keep
  `keepalived` tag removed and `keepalived.service` disabled; do not alter
  VM104/VM100 or shut down source VMs.

## Verification after Gate D execution

- mgt: `docker info` Swarm `inactive`; `docker ps -aq` empty; `docker service ls`
  and `docker stack ls` empty; all 8 Docker volumes still present with same
  names/IDs; no `192.168.80.48:5432`/`:18405`/`:22345` listeners or rootlessport;
  no `alloy-mgt.service`/failed unit; `keepalived` disabled/inactive; preserved
  `/opt` data and rollback artifacts intact; no `.48` database sessions.
- Replacement path: Rocky `.46` HAProxy protection/liveness, PostgreSQL
  leader/replica health, Adminer/app connectivity, DNS/VRRP `.53`/`.54` answers,
  monitoring targets (including expected sleeping blacktop), backup timers and
  NFS remain healthy; no application/monitoring regression.
- If any check fails: stop, restore only the affected captured artifact in
  rollback order:
  1. rootless HAProxy: restore `haproxy.container/.network` and metadata/
     account file, re-enable lingering if disabled, start `haproxy.service`
     and verify `.48:5432/18405` restore;
  2. `alloy-mgt`: restore Quadlets/env/drop-in/metadata, `daemon-reload`,
     restore prior failed/inactive state without starting; preserve failed
     unit evidence;
  3. Swarm: restore private `/var/lib/docker/swarm` and `/etc/docker` with
     Docker stopped, restart Docker, verify original manager state/service
     metadata/volumes; do not start workloads or prune recovery data.
- Record all commands, hashes, Before/After state and rollback actions
  privately; update PR #827/Gate D evidence only after successful verified
  acceptance.

## Execution record (29 December 2026)

Gate D was executed only on `mgt` after a refreshed read-only dependency
preflight and rollback capture. All private evidence and rollback artifacts
remain in the operator-only Gate D capture, outside Git; no secret value or
secret-store lookup was written to the repository.

### Preflight and rollback prerequisites

- Refreshed DNS/VRRP, Rocky, Plex, PostgreSQL, monitoring, NFS and backup
  timers were healthy before mutation. DNS checks returned 45/45 records, TTL
  300 and SOA 148 through both VIPs and all three peers; Rocky `.53`, Plex `.54`
  and dns03 standby were active. PostgreSQL was leader `pg96` with streaming
  replicas `pg95`/`pg97`; `pg_stat_activity` found zero sessions from
  `192.168.80.48` on every node. Mgt had zero containers and zero established
  clients on legacy `.48:5432`/`:18405`.
- `blackbox-exporter_blackbox-exporter` (`0/1`) and
  `technitium-secondary_technitium-secondary` (`0/1`) were scaled to `0` before
  archive/removal; all 26 services then showed `0/0`, with no desired tasks or
  containers. The global `haproxy_haproxy` service remained `0/0` and its
  constraints continued to exclude `mgt` and require a down legacy worker.
- The pre-removal Swarm archive was captured with `docker.socket` and
  `docker.service` stopped and runtime-masked, with no `dockerd` process. The
  private mode-0600 archive contains `/var/lib/docker/swarm`,
  `/var/lib/docker/network` and `/etc/docker` (15 regular files including
  encrypted Raft snapshots/WAL, node certificates/keys and worker tasks
  database). Gzip/tar integrity passed and every archived regular-file SHA-256
  matched the source manifest before and after capture. `docker swarm
  unlock-key` reported `no unlock key is set` because `AutoLockManagers=false`;
  the encryption material is contained in the archived Swarm certificates and
  encrypted Raft data, and no separate unlock key exists. The private recovery
  prerequisites record the stopped-Docker restore order and preserved-volume
  boundary; the pre-removal archive is kept separate from later Gate D
  evidence. Docker was restarted, confirmed active with the original manager
  state, all 26 services still `0/0`, zero containers and zero tasks.
- A separate private rollback archive of the nine legacy service unit,
  metadata, account/network definition and drop-in files was created and
  SHA-256 verified before changing those services.

### Withdrawal results

- **Swarm:** all 23 stacks / 26 services were removed one at a time with
  Docker CLI. `docker service ls` and `docker stack ls` were empty, zero
  containers existed, 12 legacy configs and 102 legacy secret definitions were
  removed through `docker config rm`/`docker secret rm` without reading values,
  and no custom Swarm network remained. `docker swarm leave --force` completed
  on `mgt` only; `LocalNodeState=inactive`, `ControlAvailable=false`, no
  manager state remained and ports 2377/7946 had no Dockerd listeners. Docker
  service/socket remain active and enabled. All eight Docker volumes remained
  present with the same names; the Docker image list was empty before and
  after; no prune was run.
- **Legacy rootless HAProxy:** only the locked `podman-haproxy` user's
  `haproxy.service` and `haproxy-network.service` were stopped. Listeners on
  `.48:5432` and `.48:18405` dropped to zero, no container remained, the owned
  `haproxy` Podman network was removed, and only generated
  `haproxy.container`/`haproxy.network`, `/var/lib/podman-services/haproxy.yml`
  were retired. Linger was disabled; the `podman-haproxy` account and
  `/var/lib/podman-services/accounts/podman-haproxy.yml`, `/opt/haproxy` and
  the 87 MiB home/rollback data were preserved. `skynet remove haproxy` was
  not used because its current catalogue target is Rocky's active provider.
- **Failed `alloy-mgt.service`:** stop/reset-failed and removal of only
  `/etc/containers/systemd/alloy-mgt.{container,env}`,
  `/etc/containers/systemd/mgt-services.network`, the `alloy-mgt.service.d`
  drop-in directory and `/var/lib/podman-services/alloy-mgt.yml`, followed by
  `daemon-reload`, left the unit `not-found`, no failed units, zero rootful
  containers, no `mgt-services` network, no `:22345` listener and no old
  service socket. The unused `mgt-services` network-backed Podman volume entry
  was removed with that obsolete network; all three rootful Podman images and
  `/opt/alloy` (62 MiB) were retained. Inactive rollback units
  `technitium-primary.service` and `unifi.service` remain preserved.
- **Preserved active/rollback services:** native `alloy.service` and
  `node_exporter.service` remain active (`127.0.0.1:12345` and `*:9100`);
  `keepalived.service` remains disabled/inactive; `/opt/technitium`,
  `/opt/haproxy`, `/opt/alloy`, `/var/lib/podman-haproxy` and all images,
  Docker volumes and source rollback artifacts remain in place. No production
  reboot, PostgreSQL/Patroni restart, VM deletion, disk/snapshot removal, prune
  or `skynet`/`skynetz1` access occurred.

### Post-withdrawal acceptance (29 December 2026, 03:24 UTC)

- **mgt:** Swarm `inactive`/manager `false`, zero containers, Docker service and
  socket active, all eight Docker volumes present, no `.48:5432`, `.48:18405`,
  `:2377`, `:7946` or `:22345` listeners, no `alloy-mgt` unit or failed units,
  all preserved source paths and rootful/rootless accounts intact.
- **Replacement path:** Rocky primary `.53`, Plex `.54`, dns03 standby; all
  45 managed DNS records with TTL 300/SOA 148 through both VIPs and all three
  peers; PostgreSQL leader `pg96` with streaming replicas `pg95`/`pg97` and zero
  `.48` sessions; Rocky managed firewall check passed (`changed: false`,
  `compliant: true`, families `[4, 6]`); Rocky rootless application units
  (`netbox`, `netbox-postgres`, `haproxy`, `traefik`, `adminer`, `homepage`)
  and native `dns`, `keepalived`, `nfs-server` active.
- **Dependencies:** Prometheus 77/78 active targets up with only the expected
  sleeping `blacktop` target down (82/83 up series); all nine sampled HTTPS
  endpoints returned HTTP 200; Forgejo runner active and Forgejo health 200;
  NFS export mounted read-only by Plex and readable; Rocky `rocky-apps`
  publish and Plex mirror/restore service results successful; PostgreSQL
  logical and remote-backup timers active with successful service results.
- **Remaining scope:** native `alloy.service`/`node_exporter.service` and
  Prometheus mgt targets, Patroni `.48` HBA entry, legacy NetBox tags/source
  inventory and mgt naming remain for Gate E; Gate E is prepared only in
  [Rocky Gate E final cleanup plan](rocky-gate-e-final-cleanup-plan.md). No
  Gate E/F mutation, source shutdown or reboot was performed.
