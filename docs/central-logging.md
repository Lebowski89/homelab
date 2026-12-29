# Central logging

> The retired source VM `mgt` is not an active logging host. References below to
> `mgt` describe historical migration observations or retained Rocky
> compatibility names (`alloy-mgt`, `mgt` firewall/operator profile).

Grafana is the user-facing log search interface and Loki is the private,
single-node log store. Loki uses TSDB v13 with filesystem storage and retains
seven days. Grafana reaches Loki at its verified-TLS internal HTTPS route; native agents
write through the private `loki.<internal-zone>` Traefik endpoint. The rendered
Loki router uses only the private HTTPS entrypoint and the normal security,
no-index, HSTS, and compression middleware; it has no public route or Authelia
middleware.

## Collection topology

The retained legacy Docker Swarm definition runs Alloy as a global Linux
service. Each task reads only its local read-only Docker socket, labels events
with the Swarm node hostname from `{{.Node.Hostname}}`, and sends them to
`https://loki.{{ services_internal_zone }}:{{ services_private_https_port }}/loki/api/v1/push`.
Remote write uses the corresponding Prometheus internal HTTPS route and `/api/v1/write`. The legacy global service excludes the
controller node and retains its `alloy` stack name. Docker keeps its
existing daemon-wide `json-file` policy. The collector also reads an explicit
allowlist of useful local application files through the read-only host-root
mount. Its positions and other state use a local Docker volume on each node.

Every global task receives the same declared file-target list, but Alloy filters
it before `local.file_match` by comparing each target’s inventory-derived owner
with `sys.env("ALLOY_HOST")`. Legacy Docker worker application paths are owned
by `services_legacy_worker_host`, Rocky active storage application paths by
`services_storage_host`, Plex-side paths by `services_plex_host`, and controller
application and Traefik paths by `services_controller_host`. Primary and
secondary Technitium paths retain their respective controller and Plex owners.
A task therefore scans only paths owned by its physical node, while one rendered
configuration remains usable by the global service.

Worker Docker collectors continue publishing cAdvisor metrics as `alloy-cadvisor`.
Unraid retains the full `alloy-unix` host scrape. On Plex, native Node Exporter
is the primary host metrics source. The global Alloy configuration limits only
the Plex task to memory, RAPL and uname collectors when the enabled native
catalogue entry selects Plex, Plex has a scrape address and one of the groups in
`prometheus_node_exporter_inventory_groups` includes Plex. An unset or empty
group list leaves the full Alloy Unix scrape in place. Alloy retains zswap and
power metrics that the native scrape does not supply there. The dashboard uses
the uname series for its host dropdowns. Worker metrics keep their existing job
and instance labels.

Podman hosts run the package-managed native Alloy service. All managed rootful
and rootless Quadlets explicitly use `LogDriver=journald`. Native Alloy reads
the journal as the unprivileged `alloy` account through the available `adm` and
`systemd-journal` groups. Native installation supports APT hosts and conventional
Fedora/Rocky RPM hosts; see [native service platform limits](ansible/native-services.md#protection-and-platform-limits).
It never opens Podman sockets or user runtime directories. This journal also includes useful non-container host
services, so journal streams deliberately do not receive a blanket
`runtime="podman"` label.

On Rocky (and formerly on the retired source mgt), these journal duties belong
to the native package-managed Alloy agent. The separate rootful `alloy-mgt`
Quadlet on Rocky reads the declared application files and Traefik access log
using `alloy-mgt.alloy.j2`, including Technitium `/etc/dns/logs/*.log` on the
controller host. Native Node Exporter supplies primary host metrics. The Quadlet
retains the Unix memory and uname collectors so the Node Exporter Full dashboard
can select the active controller host and query zswap under
`job="alloy-unix"`. Legacy worker Docker Alloy retains its local Docker
stdout/file/exporter responsibilities and excludes the controller host. Keep
both native/rootful collectors and their separate state/configuration; their
names alone do not make either redundant.

Services in the Gluetun stack are treated as privacy-sensitive. JDownloader2
and Mullvad Browser continue writing their normal container output to the local
system journal, and native Alloy continues reading that journal. Before Loki,
Alloy drops container payloads for those two workloads; systemd unit lifecycle
records remain available for startup, shutdown, restart, and crash diagnosis.
Gluetun operational journal output remains available in Loki for VPN and
connectivity troubleshooting.
No application file sources, per-container metrics, request/traffic telemetry,
or activity-specific labels are configured for the stack.

JDownloader's `/config/logs/output.log` remains local and unchanged for manual
troubleshooting. Loki intentionally does not receive this file or every Java
application message, preventing download names, filenames, URLs, and equivalent
activity details from becoming centralized telemetry.

## Labels

Docker stdout uses `host`, `container`, `service`, `runtime="docker"`,
`source="docker"`, and `job="docker"`. Swarm service metadata replaces the
per-task container name where available, keeping the indexed identity stable.

Journal streams use `host` and `source="journal"`. Alloy maps the documented
journal metadata `_SYSTEMD_UNIT`, `_SYSTEMD_USER_UNIT`, `SYSLOG_IDENTIFIER`, and
`PRIORITY` keyword to `unit`, `user_unit`, `syslog_identifier`, and `priority`.
Podman's journald driver supplies `CONTAINER_NAME`, which Alloy exposes as
`__journal_container_name` and maps to `container`. The rootless lookup remains
based on `user_unit`.

File streams use `host`, `service`, `source="file"`, and `log_type`. Traefik
access JSON additionally promotes only the bounded router, upstream service,
and entrypoint fields. URLs, client addresses, headers, IDs, PIDs, and message
contents remain in the payload rather than the Loki index. Alloy automatically
adds a path-derived `filename` label to file targets; Worker Docker and mgt file pipelines
deliberately drop it before Loki. The service label already identifies fixed
files, while dropping it prevents daily Technitium filenames from creating an
avoidable label series.

## Application file allowlist

Container paths below are resolved to their current host-backed service paths
and viewed inside Alloy beneath `/host/rootfs`. Exact active filenames avoid
compressed, backup, debug, trace, and unrelated log trees.

| Service | Container path | Host-side path or pattern | Format | Rotation owner |
| --- | --- | --- | --- | --- |
| Traefik access | `/etc/traefik/logs/access.log` | `/var/log/skynet/traefik/access.log` | JSON | host logrotate: daily or 25 MiB, seven rotations/seven days |
| qBittorrent | `/config/log/qbittorrent.log` | `<storage-appdata>/qbittorrent/log/qbittorrent.log` | text | qBittorrent: 5 MiB active file, backups older than one month removed |
| SABnzbd | `/config/logs/sabnzbd.log` | `<storage-appdata>/sabnzbd/logs/sabnzbd.log` | text | SABnzbd native, five 5 MiB backups |
| Radarr | `/config/logs/radarr.txt` | `<storage-appdata>/radarr/logs/radarr.txt` | text | Servarr native rolling logs |
| Radarr 4K | `/config/logs/radarr.txt` | `<storage-appdata>/radarr-4k/logs/radarr.txt` | text | Servarr native rolling logs |
| Sonarr | `/config/logs/sonarr.txt` | `<storage-appdata>/sonarr/logs/sonarr.txt` | text | Servarr native rolling logs |
| Sonarr 4K | `/config/logs/sonarr.txt` | `<storage-appdata>/sonarr-4k/logs/sonarr.txt` | text | Servarr native rolling logs |
| Lidarr | `/config/logs/lidarr.txt` | `<storage-appdata>/lidarr/logs/lidarr.txt` | text | Servarr native rolling logs |
| Prowlarr | `/config/logs/prowlarr.txt` | `<storage-appdata>/prowlarr/logs/prowlarr.txt` | text | Servarr native rolling logs |
| Whisparr | `/config/logs/whisparr.txt` | `<storage-appdata>/whisparr/logs/whisparr.txt` | text | Servarr native rolling logs |
| Bazarr | `/config/log/bazarr.log` | `<storage-appdata>/bazarr/log/bazarr.log` | text | Bazarr native rolling logs |
| Recyclarr | `/config/logs/debug.log` | `<storage-appdata>/recyclarr/logs/debug.log` | text | Recyclarr native rolling logs |
| NZBHydra2 | `/config/app/logs/nzbhydra2.log` | `<storage-appdata>/nzbhydra2/app/logs/nzbhydra2.log` | text | pinned Hotio/application rolling log |
| NZBHydra2 wrapper | `/config/app/logs/wrapper.log` | `<storage-appdata>/nzbhydra2/app/logs/wrapper.log` | text | pinned Hotio wrapper rolling log |
| Plex | `/config/Library/Application Support/Plex Media Server/Logs/Plex Media Server.log` | `<plex-appdata>/plex/Library/Application Support/Plex Media Server/Logs/Plex Media Server.log` | text | Plex native rolling logs |
| Tautulli | `/config/logs/tautulli.log` | `<plex-appdata>/tautulli/logs/tautulli.log` | text | Tautulli native rolling logs |
| Kometa | `/config/logs/meta.log` | `<plex-appdata>/kometa/logs/meta.log` | text | Kometa run-based history |
| ImageMaid | `/config/logs/imagemaid.log` | `<plex-appdata>/imagemaid/logs/imagemaid.log` | text | ImageMaid v1.2.0 logger |
| Seerr | `/app/config/logs/seerr.log` | `<controller-appdata>/seerr/logs/seerr.log` | text | stable active symlink to Seerr dated log; archives excluded |
| UniFi | `/var/log/unifi/server.log` | `<controller-appdata>/unifi-os/var-log/unifi/server.log` | text | selected active Network Server operational log |
| Technitium | `/etc/dns/logs/*.log` | `/etc/dns/logs/*.log` for native service; `<local-appdata>/technitium/logs/*.log` for container service | text | daily operational logs, seven-day managed retention |

The less-obvious selections were checked against the versions pinned by the
catalog: NZBHydra2 Hotio `release-v8.9.0` uses its `/config/app` data folder,
ImageMaid v1.2.0 creates `logs/imagemaid.log`, Seerr v3.4.1 maintains the
`seerr.log` active symlink, UniFi OS Server v1.7.0 persists `/var/log` with the
Network application at `unifi/server.log`. For Technitium, the `*.log` pattern
collects daily operational logs and excludes compressed archives. Alloy ignores
files older than 24 hours when first discovered.

Traefik uses rename/create rotation rather than `copytruncate`. The policy
recreates the active file as mode `0640`, keeps at most seven rotations/seven
days and compresses older rotations. File ownership follows the selected runtime:
the dedicated execution account owns rootless Traefik logs; rootful/Docker
execution retains root ownership. The reopen helper uses the same resolved
account, home and runtime directory for rootless Podman and signals only the
managed Traefik container with `SIGUSR1`. Rootful Podman uses its system runtime.
The retained Docker path selects exactly one local running container by
`com.docker.swarm.service.name=traefik_traefik` and rejects zero/multiple matches.
On the controller, `skynet-traefik-logrotate.timer` schedules the rootless Traefik policy
separately from the distribution's `logrotate.timer`. The Traefik rotation
unit waits for `skynet-traefik-reopen-logs.service`, which runs the helper in its
own execution context. Systemd serializes timer and manual starts of the
Traefik rotation unit. A marker under `/run` blocks further Traefik rotation
and retention until the helper confirms the process opened the new inode
and released the old one. Pending recovery runs before checking the active
file size, even if the active log is empty. After correcting a reopen failure,
run `sudo systemctl start skynet-traefik-logrotate.service` to retry immediately.
Inspect `journalctl -u skynet-traefik-logrotate.service -u skynet-traefik-reopen-logs.service`.
The distribution logrotate service keeps its namespace restrictions and
checks unrelated policies independently.
The signal reopens logs without restarting Traefik. Alloy matches only
`access.log`, never rotated or compressed names.

The `system_logging` tag selects these logging tasks.
`system_log_capacity_enabled: true` enables them where a managed host opts in.
The tasks enable both persistent quarter-hour timers and cap the persistent
journal at 1 GiB with `SystemKeepFree=5G`, compress entries, and set a
128 MiB runtime journal limit. The normal journal severity and sync interval
stay in effect. Retention limits govern journal files and cannot reserve space
against other writers or immediately shrink active files. The role flushes
volatile journal entries after applying the settings. Deploy the updated
Traefik artifacts alongside the system logging tasks to move its policy outside
`/etc/logrotate.d` and retire the old blocking hook.
Traefik still rotates daily or when its file exceeds 25 MiB at a check.
On Ubuntu the role removes the duplicate cloud-init rule only when dpkg
identifies it as obsolete and both definitions match the package checksum.
Prometheus warns at 80% filesystem use, alerts critically at 90%, and reports
failed logrotate and Traefik reopen units through Node Exporter.

### Journald-first hosts and native Alloy

Set `system_journal_only_enabled: true` only after checking local file
consumers, remote syslog listeners and forwarding, security agents and backups.
Hosts configured with this opt-in (including the controller inventory setting)
use journald first. The system role activates persistent journald before stopping,
disabling and masking rsyslog. It saves its legacy logrotate policy outside the
include directory so it cannot rotate historical files or signal a stopped
service. The package and log files remain in place. Use
`journalctl -u ssh.service`, `journalctl -t sudo`, and
`journalctl -k` for authentication and kernel records. The opt-in does not
change the audit subsystem. To restore rsyslog, remove the opt-in, reapply
journald settings, restore `/etc/rsyslog.logrotate.skynet-retired` to
`/etc/logrotate.d/rsyslog` if no file already exists there, then unmask
and enable/start rsyslog.

Native Alloy keeps the existing journal position, privacy filters and verified
Loki HTTPS endpoint. Deploy and reconciliation keep installed packages;
`skynet update alloy-native` is the explicit package upgrade. The package
unit permits 30 messages per 30 seconds before journald's disk-space multiplier.
Rate limiting can drop messages during a burst. Check the journal for
suppression notices, inspect the first Alloy error with
`journalctl -u alloy.service`, and check the files with `journalctl --verify`.
Retain journal files and Alloy positions for diagnosis.

Alloy scrapes its existing loopback endpoint and remote-writes only journal
and Loki delivery counters and scrape availability over the existing internal
Prometheus HTTPS route. Set `alloy_native_prometheus_url: ""` in a host's
inventory variables to opt out of metrics delivery. A nonempty endpoint must
use verified HTTPS. The Prometheus instance label uses the inventory hostname
to match Node Exporter. Loki journal streams keep their operating-system
hostname label. Prometheus uses the native Alloy catalogue placement and
per-host settings to distinguish a service that should run from a host that
should also send metrics.

`system_alloy_journal_probe_enabled` adds an independent
observation using the standard native Node Exporter account and textfile
collector. The probe publishes only counts, activity and freshness. It detects
journal read failures that the Alloy parsing counter does not cover. A stalled
reader alert requires recent forwardable activity. The probe excludes private
container logs, empty messages and its own timer and service. It searches the
five-minute window newest first and stops on the first eligible entry. An
incomplete search leaves the last successful sample in place so Prometheus
can detect it becoming stale. A stalled delivery alert requires lines read
without entries sent. A quiet host does not fire
either. Use the `collector=alloy-native` alerts and inspect
`alloy.service` and `skynet-alloy-journal-probe.service` locally. The
alloy-mgt container keeps its separate file collection and supplemental memory metrics.

### Container and application log sources

On the retired source mgt, Podman 5.7.0 supported health events but lacked
`healthcheck_events_on_change`. Blacktop's packaged 5.4.2 also predates the
option. Keep existing health check schedules, local health result history
(five entries of up to 500 characters by default), and lifecycle and health
events on these releases.
Once a supported package ships transition-only events, verify rootful and
rootless configuration precedence and healthy/unhealthy/recovery events before
enabling the two engine options. No health events are disabled to approximate
that behavior.

Retain Traefik's full existing access-log coverage. A sample of 2,108 requests
contained only 18 on common probe paths, so a global status or latency filter
would discard useful traffic for little demonstrated benefit. If a specific
probe becomes a significant source, evaluate a dedicated probe route before
reducing access-log coverage.

### Technitium DNS telemetry

Use the `technitium_logging` operation in `ansible/operations.yml` to enforce
seven days of operational files and 30 days of disk-backed dashboard
statistics. It keeps built-in per-query logging and in-memory statistics
disabled. In-memory mode is optional upstream and offers only the last hour
of dashboard data. DNS apps with independent query logging and retention
require separate review.

Run `ansible-playbook ansible/operations.yml -i <inventory> --tags technitium_logging
--limit <dns-host>` for one member at a time. Use a scoped API token with
Settings View and Modify from Infisical `/Technitium/LOGGING_API_TOKEN` or supply
it through the operator's private `TECHNITIUM_LOGGING_API_TOKEN` environment.
Check mode previews policy without a token and compares live settings when an
explicit token is available. Reconciliation uses the node's loopback settings
API on port 5380 by default, reads the four settings, and posts only drift.
Each node needs its own reconciliation. Fresh container environment defaults
are bootstrap-only, so use the same API operation for new installs.

Keep file logging for operational errors, audit records, and the web console's
file listing and viewing. The existing container file sources preserve Loki's
`service="technitium", source="file"` streams. Console-only output could go
through journald or Docker Alloy, but new records would leave the web console's
file history and require different Loki queries. Avoid enabling both sinks for
ordinary operational messages.

The server expires date-named `.log`, `.stat`, and `.dstat` files on its
own timers using UTC date cutoffs. In 15.6.2, setting either retention period
schedules its first cleanup after about one minute and repeats it hourly.
Check storage after cleanup and preserve unrelated files. Retention reclaims
older data. New operational entries and dashboard statistics continue at the
normal write cadence. Review DNS, VIPs, and cluster health before proceeding
from one member to the next.

Loki keeps its 168-hour retention, compaction, and WAL. Check compaction with
`loki_compactor_apply_retention_last_successful_run_timestamp_seconds` and
compare ingestion counters over the same interval before tuning log producers.

Historical mgt samples on 27 November 2026 showed 115,027 bytes of
growth across active syslog, auth and kernel files before retirement and zero
after. Journal traffic was 532 and 594 entries respectively. Alloy had no drops,
retries or deleted journal descriptors in either window. The windows capture
different workload, so this measures elimination of the duplicate file writes
and does not establish a reduction in total I/O or long-term stability.

All file discovery starts at the current end and ignores files older than 24
hours on first discovery. Once a target has a saved position, persistent Alloy
state resumes from it after restart. If a positions file is corrupt, Alloy uses
`restart_from_end`, avoiding a large replay at the cost of potentially skipping
unread content. During rename/create rotation Alloy can finish the renamed file
and discover the new active filename; archives are not configured as targets.

qBittorrent retains its native bounded policy: the active file rotates at 5 MiB,
backup logging and old-file deletion remain enabled, and month-based age `1`
removes backups older than one month.

Authelia is stdout-only because the repository has no remaining consumer of its
former duplicate file and no CrowdSec service. Rootless Authelia stdout is
collected once through journald; retained Docker instances use their Docker
stdout collector. Homepage is stdout-only, and Unpackerr, Autobrr, Syncthing, Vaultwarden,
Grafana, OpenCloud, Qui, Stash, and the
other ordinary services remain on their runtime stdout or journal paths to
avoid duplicate events.

Forgejo is stdout-only inside its rootless Podman container. Its managed user
Quadlet uses journald, and native Alloy collects it under
`{source="journal", user_unit="forgejo.service"}` without a dedicated file
target or Docker collector integration.

## LogQL examples

```logql
{runtime="docker"}
{runtime="docker", host="unraid"}
{container="traefik"}
{source="journal", host="blacktop"}
{source="journal", user_unit="thelounge.service"}
{source="journal"} |= "error"
{service="traefik", source="file", log_type="access"}
{service="qbittorrent", source="file"}
```

## Post-deployment acceptance

Run these checks only after an operator-approved deployment:

1. In Grafana Explore, run the queries above and confirm the expected physical
   `host` label.
2. Inspect the global task placement with `docker service ps alloy_alloy` and
   confirm one running task on each intended Linux Swarm node.
3. On a Podman host, confirm native Alloy runs as its package account and has no
   journal permission or Loki push errors. Verify both a rootless `user_unit`
   and a rootful systemd `unit` label, without opening a Podman socket. Confirm
   JDownloader2 and Mullvad Browser container payloads are absent from Loki
   while their unit lifecycle events and Gluetun VPN-connectivity events remain.
4. Generate one normal request through Traefik and confirm it appears in the
   access file stream separately from Traefik's Docker stream. Force a test
   rotation in a maintenance window; confirm exactly one Traefik task receives
   `SIGUSR1`, the new `access.log` is populated, and Alloy follows it without
   ingesting rotated or compressed files.
5. Generate or observe qBittorrent, one Servarr, Plex, Recyclarr, ImageMaid,
   Seerr, UniFi, and Technitium entries. Confirm each appears under the
   documented file labels and that no `filename` label reaches Loki.
6. Confirm Technitium query logging remains disabled and its persisted
   `maxLogFileDays` is bounded as expected. Confirm the privacy stack has no
   workload-specific file ingestion, metrics, traffic telemetry, or activity
   labels.
7. Restart one collector and verify saved positions resume without replaying old
   file contents. Observe a normal native log rotation and verify Alloy follows
   the new active file without ingesting compressed archives.
8. After seven days, inspect Loki storage growth and confirm expected data ages
   out.

## Controller file and host collector (`alloy-mgt` compatibility name)

The rootful `alloy-mgt.service` Quadlet on Rocky has a bind-backed checkpoint tree at
`<controller-appdata>/alloy/data`. It preserves owner-filtered file collection,
redaction and labels. The host-root bind serves the file targets and the procfs
bind serves memory collection. The distinct native `alloy.service` keeps journal
ownership and filtering. Recheck the supplemental metrics before removing their
scrapes after a Node Exporter upgrade.
The collector's private UI route remains `alloy.<internal-zone>` while its
container/unit name is `alloy-mgt`. Its clients use the same internal HTTPS URLs as worker/native agents.
The existing private machine routes have no interactive SSO middleware;
certificate verification and the ingress access policy remain enabled. For a checkpoint transfer, stop the selected collector first and use its
observed mountpoint and a consistent preserved copy, following the
[ownership procedure](../migrator/guides/ownership.md). Keep component names and
storage paths stable where supported; verify ingestion because runtime changes
can replay files or introduce a metric discontinuity.
Traefik logrotate addresses only the exact `traefik` Podman container; the
legacy Docker helper still selects one exact Swarm service task.
