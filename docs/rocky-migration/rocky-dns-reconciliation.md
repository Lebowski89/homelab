# Rocky DNS, Keepalived and Technitium reconciliation

This runbook records the accepted native DNS state, the 29 December 2026
Gate C preparation evidence and the exact proposed Gate C withdrawal/rollback
plan for Rocky VM9100. It does not change live DNS synchronization, zones,
certificates, VIP ownership, NetBox/OpenTofu state or firewall rules. No Gate C
mutation has been executed; the source DNS hosts and fallback artifacts remain
intact until separate approval.

## Observed live state

Read-only checks on Rocky on 2026-12-24, refreshed on 2026-12-28, and extended
across all three DNS peers for Gate C preparation on 2026-12-29, found:

- `dns.service` runs the native Technitium RPM portable application from
  `/opt/technitium/dns/DnsServerApp.dll /etc/dns` as `dns-server`, with the
  hardened unit matching `native_services/templates/technitium/dns.service.j2`.
- Technitium listens on UDP/TCP 53 (`0.0.0.0`, `[::]`, `192.168.80.46` and local
  addresses), HTTP 5380 on all interfaces and cluster HTTPS 53443 on all
  interfaces. The native owner record is `/var/lib/native_services/technitium.json`;
  `/etc/dns/logs` is owned by `dns-server` mode 0700. Direct LAN access to
  HTTP 5380 is refused/blocked from the workstation; authenticated provider
  access works through a loopback-only SSH tunnel.
- `keepalived.service` is active/enabled on Rocky, dns03 and Plex. Rocky renders
  `/etc/keepalived/keepalived.conf` with router ID `ROCKY`, interface `eth0`,
  priorities `keepalived_priority_dns_vip_a=150` and
  `keepalived_priority_dns_vip_b=110`, VRRP IDs 53/54, VIPs `.53/.54`, unicast
  peers dns03 (`.81`), mgt (`.48`) and Plex (`.59`). dns03 and Plex similarly
  retain `.48` in both VRRP peer lists. `.53` is owned on Rocky and `.54` on
  Plex; dns03 is an active standby with no VIP. On mgt, `keepalived.service` is
  enabled but inactive, `dns.service`/`technitium.service` are absent and TCP/UDP
  53 refuses connections; mgt's retained Keepalived file still contains VIPs and
  peers `.81`/`.59`. There is therefore no active mgt DNS fallback service even
  though the source VM/config retains fallback material.
- All 45 managed internal-zone application A records resolve to
  `192.168.80.46` through both VIPs (`.53` and `.54`), through Rocky directly,
  and via the `dns01.skynet` health query. The three Technitium cluster configs
  contain packed `.46/.59/.81` addresses and no `.48`. The binary zone files
  contain packed `.48` byte patterns, and `/etc/dns/auth.config` contains one
  packed `.48` pattern on each of the three peers; these are not served answers
  and require Technitium API/admin verification rather than hand-editing.
  Cluster TLS subjects/SPKI hashes are distinct per peer and were captured
  privately as rollback verification baselines.
- The live firewalld/policy state contains explicit `.48` entries:
  - Rocky runtime and permanent rich rules allow source `192.168.80.48/32` to
    TCP 53443 and VRRP protocol 112. The VRRP rules are recorded as owned in
    `/var/lib/native_services/keepalived.json`; the 53443 rules are explicit
    operator-managed Technitium rules.
  - Plex runtime and permanent rich rules allow source `192.168.80.48/32` to
    TCP 9100 and VRRP protocol 112. Plex's active host-listener policy
    `skn-host-dc36070e` also describes and permits source `.48/32` on TCP 53443;
    the repository Technitium secondary declaration already omits mgt, so a
    supported service reconciliation should withdraw that policy entry.
  - dns03 has no `firewall-cmd`; its `nft`/`ufw` rules contain no `.48`, leaving
    only its Keepalived peer entries.
- `/var/lib/native_services/keepalived.json` on Rocky and Plex records the
  permanent/runtime VRRP peer rules (including `.48`) as role-owned. Plex's
  Node Exporter metadata records no owned firewalld rule for the stale `.48`
  port 9100 allowance. dns03 has no native Keepalived ownership record; its
  Keepalived configuration must be preserved/updated through a scoped approved
  procedure. The Technitium ownership record has no firewall rules entry.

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
  contains 45 stale `.48` A records plus `.48` outputs, but the 29 December
  authenticated read-only plan through a temporary loopback-only SSH tunnel
  (`127.0.0.1:15380 -> 127.0.0.1:5380`) showed the zone no-op and **45 record
  creates**, not in-place updates, because the state lacks matching live record
  identities. No DNS change was made and the state file hash was unchanged.
  Do not apply that create-only plan; first reconcile provider/state
  representation in an isolated approved workflow while preserving the live
  `.46` answers and backups. The explicit tunnel URL also appeared in the
  plan's derived output; future Gate C planning must avoid treating that
  tunnel URL as a production output value.

### Gate C preparation evidence (29 December 2026; no Gate C mutation)

- **Backup and recovery proof refreshed:** the protected `rocky-apps` recovery
  point (captured 2026-12-28 03:13 UTC) was sampled-restored successfully on
  Plex at 2026-12-29 04:28 AEDT using the protected Restic repository. A direct
  isolated restore of `exports/rocky-native-config.tar` from that recovery point
  produced 1486 tar entries, 159 `etc/dns/*` entries, 2 `etc/keepalived/*`
  entries, 152 DNS config files and 7 zone files; `dns.config`, `auth.config`,
  `cluster.config`, `self-signed-cert.pfx` and `keepalived.conf` were present
  and non-empty. The scratch directory was removed after verification; no live
  path was overwritten. Private rollback captures of Rocky, dns03, Plex and mgt
  DNS/Keepalived/firewalld configuration and runtime policy were also taken.
- **Provider connectivity resolved without exposure:** port 5380 remains
  unexposed over LAN. A temporary loopback-only SSH tunnel returned HTTP 200 and
  allowed an authenticated read-only OpenTofu provider refresh/plan; the tunnel
  was closed after the check.
- **Remaining `.48` consumers/trust paths:** the sibling
  [Rocky source retirement checklist](rocky-source-retirement.md) records the
  complete inventory: the three active-peer Keepalived configs and inactive
  mgt config; Rocky/Plex firewalld `.48` VRRP and TCP rules (Rocky 53443, Plex
  9100/53443 policy); NetBox `mgt` device/inventory tags; Prometheus `mgt`
  node-exporter/blackbox targets; Patroni `192.168.80.48/32` HBA entries;
  legacy mgt rootless HAProxy listeners 5432/18405; dormant Swarm manager
  configuration; and stale local Technitium state. Database HBA and legacy
  Swarm/source cleanup remain outside Gate C.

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

## Exact proposed Gate C withdrawal and rollback plan (not executed)

No step below has been executed. Gate C requires separate explicit approval.
Never transfer both VIPs together, restart PostgreSQL/Patroni, edit binary
Technitium config files by hand, overwrite live zones, print private key
material, shut down VM104/VM100, or remove source disks/snapshots/recovery
points. Use the private pre-Gate-C captures (`rollback-captures`) and fresh
backup/recovery evidence recorded above.

### 1. Preflight and rollback baseline

- Re-confirm the Gate B backups and fresh restore evidence are still valid;
  capture a new private config tarball and runtime policy snapshot if any
  preflight value changed. Record current VIP ownership, `dns.service` and
  `keepalived.service` states, `keepalived.conf` on Rocky/dns03/Plex/mgt,
  firewalld runtime/permanent rules and Plex policy `skn-host-dc36070e`,
  Technitium cluster configs, and cluster TLS SPKI hashes. Verify dns03 has no
  `.48` firewall rule.
- Verify the current safe state: Rocky owns `.53`, Plex owns `.54`, dns03 has no
  VIP, and mgt Keepalived is inactive with port 53 refused. Confirm both VIPs
  resolve all 45 managed records to `.46`; confirm mgt has no active DNS/VRRP
  listener. If any precondition differs, stop and review before continuing.
- Keep `mgt` VM104, source disks/snapshots/recovery points, and legacy HAProxy
  listeners untouched. Do not remove `mgt` from NetBox entirely, do not alter
  Patroni HBA/PostgreSQL auth, and do not retire Swarm/source artifacts in
  Gate C.

### 2. Technitium DNS/state reconciliation

- Resolve the OpenTofu state/provider mismatch in an isolated private copy
  first. The current plan is create-only (45 records) because local state lacks
  matching live record identities; do not apply it. Use a reviewed state/import
  reconciliation against the existing live `.46` records and require either a
  no-op or exact in-place change plan that creates no duplicates.
- Do not change live A-record data unless the reviewed plan proves the exact
  intended record operation; all 45 live records already answer `.46`. If a
  provider record operation is later approved, keep the captured local state,
  backups, and rollback copy, and stop on any create/replace/destroy of
  unrelated records.
- Through the authenticated Technitium admin/API (loopback-only tunnel if
  needed), verify the cluster node list contains only dns01/`.46`,
  dns02/`.59`, dns03/`.81`; if mgt/.48 appears as a peer or stale API/auth entry,
  remove only that entry through the supported API/admin workflow. Inspect the
  packed `.48` bytes in `/etc/dns/auth.config` via the API; never hand-edit
  binary config. Preserve `/etc/dns` backups.
- Reconcile the Plex Technitium secondary host-listener declaration using the
  supported service path after reviewing `skynet check technitium`: the
  declaration already omits mgt, and the approved deploy should remove the
  stale `.48 -> 53443/tcp` rule from active policy `skn-host-dc36070e` without
  removing `.53`/`.54` DNS or `.46` cluster access. Rollback restores the captured
  policy/configuration and reloads firewalld if required.

### 3. NetBox peer membership and Keepalived withdrawal

- In a reviewed NetBox provider change, remove only the `keepalived` tag from
  the retained `mgt` device (keep the device, VM104 fallback record, other
  legacy tags and closed source history). Capture the pre-change device state.
  Regenerate inventory and confirm `tags_keepalived` contains dns03, Plex and
  Rocky only. Rollback re-adds the tag.
- Update the three active peers one host at a time, verifying both VIPs and
  authoritative answers after each: remove `192.168.80.48` from both
  `DNS_VIP_A` and `DNS_VIP_B` `unicast_peer` blocks on Rocky, Plex and dns03.
  Prefer supported native-role reconciliation for Rocky and Plex (which also
  retires their owned `.48` VRRP firewalld rules); validate syntax with
  `keepalived -t` before reload/restart. Since dns03 has no native state record,
  use a captured, syntax-validated scoped Keepalived config change with the
  same peer list minus `.48`.
- On mgt, capture the Keepalived configuration and disable/stop the already
  inactive `keepalived.service` so it cannot participate at boot; preserve its
  configuration privately for rollback. Do not start mgt DNS or modify VM104
  disks/snapshots. Verify mgt has no VIP and no port 53 listener afterward.

### 4. Firewalld withdrawal

- On Rocky, remove the two explicit operator-managed rules for source
  `192.168.80.48/32`: TCP 53443 accept and VRRP protocol 112 accept, in both
  runtime and permanent configurations (or via the supported Keepalived
  ownership reconciliation for the VRRP rule plus scoped removal for 53443).
  Retain dns03, Plex and blacktop Technitium rules.
- On Plex, retire the owned `.48` VRRP rule through Keepalived reconciliation;
  remove the unowned stale `.48 -> 9100/tcp` rule in both runtime and permanent
  firewalld with a captured rollback copy. Reconcile the active
  `skn-host-dc36070e` policy to remove `.48 -> 53443/tcp` as above. Retain the
  `.46` Node Exporter and DNS/VIP policies.
- On dns03, verify no `.48` nft/ufw rule exists (no firewall command change
  expected). Preserve all runtime/permanent lists and policy XML privately.

### 5. Gate C verification

- Verify Rocky still owns `.53` and Plex `.54`, dns03 remains standby, no peer
  config still contains `.48`, mgt has no VIP/port 53/Keepalived active state,
  and `dns.service`/`keepalived.service` are active/enabled on all three
  intended peers.
- Query all 45 managed A records and `dns01.skynet` through both VIPs and
  directly against each intended peer; require matching `.46` answers and
  expected SOA serials. Recheck PTR/negative `.48` answer, cluster TLS
  subject/SPKI/TLSA baselines, health scripts, 53/53443 listeners, and allowed
  both-family peer reachability.
- Verify `firewall-cmd --list-rich-rules` and `--permanent --list-rich-rules` on
  Rocky/Plex contain no `.48` entries, Plex `--info-policy=skn-host-dc36070e`
  contains no `.48` rule, and `policy.py check` on Rocky remains compliant.
  Verify monitoring targets (except intentionally retained/expected targets) and
  application health remain healthy. Record results privately.
- Do not treat the retained mgt monitoring target, Patroni HBA `.48` trust,
  legacy HAProxy listeners, Swarm metadata or NetBox tags as Gate C failures;
  they are inventoried for later approved gates.

### 6. Scoped rollback on failure

- Stop at the first failed check and do not proceed to VM104 shutdown. Restore
  only the affected scoped artifact from the private pre-Gate-C capture:
  Keepalived config/firewalld rich rules/policy XML on Rocky, dns03 or Plex;
  reverse the NetBox `keepalived` tag change if required; restore mgt's captured
  Keepalived config and prior service enable/active state only if it is safe and
  does not create duplicate VIP ownership. Reload/restart Keepalived one peer
  at a time and re-verify both VIPs, authoritative `.46` answers, health scripts
  and firewall compliance before continuing or stopping.
- If a Technitium/provider change was approved and applied, restore the
  captured local state/backup and the captured `/etc/dns` tree only through the
  approved provider/backup workflow; never overwrite live zones blindly. Keep
  source VM104, mgt legacy service listeners and all recovery points intact
  until the ordered later gates authorize cleanup.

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
