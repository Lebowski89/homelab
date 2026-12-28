# Rocky DNS, Keepalived and Technitium reconciliation

This runbook records the accepted native DNS state and the repository-only
reconciliation boundaries for Rocky VM9100. It does not change live DNS
synchronization, zones, certificates, VIP ownership, NetBox/OpenTofu state or
firewall rules. The source DNS hosts and fallback peers remain intact until a
separate retirement decision.

## Observed live state

Read-only checks on Rocky on 2026-12-24, refreshed on 2026-12-28, found:

- `dns.service` runs the native Technitium RPM portable application from
  `/opt/technitium/dns/DnsServerApp.dll /etc/dns` as `dns-server`, with the
  hardened unit matching `native_services/templates/technitium/dns.service.j2`.
- Technitium listens on UDP/TCP 53 (`0.0.0.0`, `[::]`, `192.168.80.46` and local
  addresses), HTTP 5380 on all interfaces and cluster HTTPS 53443 on all
  interfaces. The native owner record is `/var/lib/native_services/technitium.json`;
  `/etc/dns/logs` is owned by `dns-server` mode 0700.
- `keepalived.service` is active/enabled and renders
  `/etc/keepalived/keepalived.conf` with router ID `ROCKY`, interface `eth0`,
  priorities `keepalived_priority_dns_vip_a=150` and
  `keepalived_priority_dns_vip_b=110`, VRRP IDs 53/54, VIPs `.53/.54`, unicast
  peers dns03 (`.81`), mgt (`.48`) and Plex (`.59`). The peer addresses remain
  retained until source retirement is approved; blacktop is not a VRRP peer.
- `192.168.80.53` is owned on Rocky; `192.168.80.54` remains reachable with
  matching DNS answers; and sampled application A records resolve to Rocky
  `192.168.80.46`. Fedora Plex remains active with its Keepalived, DNS,
  monitoring and backup functions.
- The live firewalld rich rules include the explicit operator-managed Technitium
  access below. They are not owned by a native role or `service_firewall`:
  - TCP/UDP 53 from the inventory `services_lan_cidr` (private LAN CIDR);
  - TCP 53443 from dns03 `.81/32`, Plex `.59/32`, mgt `.48/32` and blacktop
    `.23/32`;
  - VRRP (IP protocol 112) from dns03 `.81/32`, mgt `.48/32` and Plex `.59/32`.
- `/var/lib/native_services/keepalived.json` records the six permanent/runtime
  VRRP peer rules as role-owned. The Technitium ownership record has no firewall
  rules entry.

## Repository reconciliation

- `ansible/host_vars/rocky.yml` opts Keepalived into managed firewalld peer
  reconciliation with `native_services_keepalived_manage_firewalld: true`. The
  role will reconcile only its recorded peer rules on a future approved native
  run; it does not create DNS client or cluster HTTPS rules.
- `terraform/netbox/locals.tf` declares the `technitium_native` tag on the Rocky
  host definition; the 28 December inventory includes both dns03 and Rocky under
  `tags_technitium_native`. Preserve that assignment through reviewed provider
  plans; no live provider change is authorized here.
- The accepted Patroni HBA reload-only additions for the Rocky controller
  (`192.168.80.46/32`) are declared in `ansible/group_vars/tags_postgres.yml`
  and covered by the PostgreSQL provider runbook. No Patroni or PostgreSQL
  restart is part of this reconciliation.
- The repository Technitium defaults already target Rocky
  (`technitium_server_host` and `traefik_host`). The local Technitium state still
  contains stale `.48` records; do not update them until the approved provider
  workflow, fresh DNS backup and rollback verification are complete. Gate B
  read-only capture on 28 December confirmed the `terraform/technitium/internal-dns`
  state still has 45 A records and `technitium_server`/`traefik_ipv4` outputs at
  `192.168.80.48`, while repository configuration targets Rocky
  `192.168.80.46`; live provider refresh from the workstation could not reach
  HTTP API port 5380 (`no route to host`, loopback/firewall boundary) and made
  no DNS change.

## Explicit operator-managed DNS/cluster firewall policy

The current native host-listener contract cannot verify a native process
caller/socket identity. Keep the following rules explicit and operator-managed
rather than silently adding them to a container firewall plan:

| Purpose | Source | Destination/port | Protocol |
| --- | --- | --- | --- |
| LAN DNS service | inventory `services_lan_cidr` (private LAN CIDR) | Rocky 53 | TCP and UDP |
| Cluster HTTPS / peer API | dns03 `192.168.80.81/32` | Rocky 53443 | TCP |
| Cluster HTTPS / peer API | Plex `192.168.80.59/32` | Rocky 53443 | TCP |
| Cluster HTTPS / peer API | mgt fallback `192.168.80.48/32` | Rocky 53443 | TCP |
| Cluster HTTPS / operator backup | blacktop `192.168.80.23/32` | Rocky 53443 | TCP |
| VRRP unicast peers | dns03 `.81`, mgt `.48`, Plex `.59` `/32` | Rocky VRRP (112) | IP protocol `vrrp` |

HTTP 5380 is deliberately not exposed through firewalld; use loopback or an
authenticated SSH tunnel. Retain the mgt `.48` and Plex `.59` fallback rules
until the ordered source-retirement gate approves their withdrawal; keep dns03
and blacktop operator/peer paths intact. Verify any future change with both
runtime and permanent firewalld queries; do not use firewalld Direct rules or
flowtables.

## Ordered withdrawal after approval

1. Capture and test a restorable DNS zone/certificate/configuration backup,
   including cluster identity, SPKI/TLSA material, Keepalived configuration and
   both-family firewalld state. Keep private material out of Git.
2. Reconcile stale `.48` provider/DNS state to Rocky through the approved
   OpenTofu/Technitium workflow. Verify authoritative zone serials, expected A
   records, certificate/SPKI/TLSA identity and both VIPs before continuing.
3. Only after VM104 is no longer serving any DNS/VRRP fallback dependency, remove
   mgt `.48` from the Technitium peer/cluster configuration, Keepalived unicast
   peer list and the two explicit firewalld rules (53443/tcp and VRRP 112).
   Retain dns03 `.81`, Plex `.59` and blacktop `.23` paths.
4. Verify `dns.service` and `keepalived.service` active/enabled, single VIP
   ownership, matching answers from independent clients, health-script success
   and absence of stale peer warnings. If any check fails, restore only the
   captured prior config/rule and stop before VM104 shutdown.

## Certificate, zone and recovery scope

- Preserve `/etc/dns` (including `zones`, `apps`, `blocklists`, `cluster.config`,
  `self-signed-cert.pfx`, `log.config`, `logs` and `stats`), `/opt/technitium`,
  `/etc/keepalived`, `/usr/local/sbin/check-technitium-dns.sh`,
  `/etc/systemd/system/dns.service`, `/etc/systemd/resolved.conf.d/technitium.conf`,
  `/etc/firewalld` and `/var/lib/native_services/*.json`.
- The Technitium cluster/web TLS material, SPKI/TLSA fingerprints and zone
  synchronization relationships were established out-of-band. Preserve the
  private certificate backup and verify SPKI/TLSA and authoritative answers
  before and after any restore; never print private key/password material.
- Confirm the current `rocky-apps` recovery stream/export has captured the native
  host paths above and restore-test a representative `/etc/dns` tree in an
  isolated destination before relying on it; see
  [Rocky Gate 0 backup and boot bootstrap](rocky-gate0-preparation.md) for the
  stream commissioning order and freshness prerequisites. Do not alter live DNS
  sync, force a zone transfer, overwrite production zones or transfer both VIPs
  together.
- Before any controlled reboot or DNS cutover, verify `dns.service` and
  `keepalived.service` active/enabled, both VIPs and peer VRRP state, authoritative
  zone answers, cert/SPKI/TLSA match, the explicit firewalld rules above, 53/53443
  listener reachability and the Keepalived health script under enforcing SELinux.
  A single-host check does not prove peer failover.
