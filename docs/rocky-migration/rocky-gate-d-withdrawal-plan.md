# Rocky Gate D — dormant Swarm and legacy mgt service withdrawal plan

Status: **prepared, not executed.** Gate D requires separate explicit operator
approval. This plan uses a read-only capture made on 29 December 2026
(`03:06`–`03:07` UTC). It does not remove source VM100/VM104, disks, snapshots,
recovery repositories, volumes, images, source appdata or rollback artifacts.

## Read-only current state on mgt (`192.168.80.48`)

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
  acceptance. No Gate D mutation is authorized by this preparation record.
