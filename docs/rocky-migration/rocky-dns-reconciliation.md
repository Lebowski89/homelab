# Rocky DNS, Keepalived and Technitium reconciliation

This runbook records the accepted native DNS state, the Gate C preparation
evidence, the exact withdrawal procedure and the **Gate C completion record
(29 December 2026)** for Rocky VM9100. Gate C is complete: authoritative
Technitium state was reconciled without DNS record mutation, the obsolete mgt
`keepalived` tag was removed through reviewed NetBox management after PR #851
merged, active peers were withdrawn from mgt one at a time with verification,
the obsolete `.48` firewall allowances were removed, and inactive mgt
Keepalived was disabled with rollback data preserved. Gate D remains
unexecuted.

## Observed live state

Read-only checks on Rocky on 2026-12-24, refreshed on 2026-12-28, and extended
across all three DNS peers for Gate C preparation on 2026-12-29, found the
following pre-withdrawal state (the final post-Gate-C verified state is in the
completion record below):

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

### Technitium OpenTofu state investigation and isolated reconciliation (29 December 2026)

**Root cause of the 45 proposed creates.** The installed
`kevynb/technitium` provider is `0.4.0`. Its `technitium_record.Read`
implementation looks for a live record matching the state via `SameKey`, which
for A records compares `type`, `domain` **and** `ip_address`. The authoritative
state still contains the 45 A records from the old `.48` primary, while the live
records already have the same names and TTL 300 at `.46`. Normal refresh cannot
match the old `.48` key, removes each record from state, and the plan then
proposes 45 **creates**. `tofu plan -refresh=false` showed the 45 in-place
`ip_address` updates instead, confirming no live record change is required.

**Isolated-copy reconciliation result.** In a private copy of the Technitium
root and NetBox state, using a temporary private-only provider URL override to
a loopback SSH tunnel (provider endpoint override does not change
`local.technitium_server` or state outputs), the stale 45 record instances were
removed from the copy state with `tofu state rm` and re-imported into the same
`technitium_record.service_a["<name>"]` addresses using the provider's supported
import format `int.nosugarmaxtaste.com:<name>:A:192.168.80.46`. Import performs
read-only provider reads. Result:

- 45 records before and after, same resource addresses, domains, types, TTL
  300, zone and all non-IP fields; only state IP identity corrected to the
  existing live `.46` value. `technitium_zone.internal` remained equal.
- Outputs became `technitium_server=http://192.168.80.46:5380`,
  `traefik_ipv4=192.168.80.46`, `zone_name=int.nosugarmaxtaste.com`.
- No temporary tunnel address exists in the candidate state or outputs.
- A full-refresh plan through the tunnel returned `No changes. Your
  infrastructure matches the configuration.` with 46/46 no-op resources and
  four no-op outputs.
- Live DNS remained unchanged: SOA serial 148 and all 45 records `.46`, TTL 300.

**Exact authoritative-state reconciliation procedure for approval (not
executed).** After explicit approval and with backup/restore freshness
reconfirmed: back up and hash the authoritative
`terraform/technitium/internal-dns/terraform.tfstate` plus `.backup`; start a
temporary loopback-only SSH tunnel `127.0.0.1:15380 -> 127.0.0.1:5380`; in the
authoritative root create a temporary untracked mode-0600 provider URL override
using only `http://127.0.0.1:15380` and `var.technitium_api_token` (never commit
it, never expose port 5380 on LAN); verify `tofu state list`; remove only the 45
stale record instances with `tofu state rm`; import the same 45 addresses with
`tofu import 'technitium_record.service_a["<name>"]'
'int.nosugarmaxtaste.com:<name>:A:192.168.80.46'`; verify state JSON has 45
records/unchanged zone/no `127.0.0.1` string and derived `.46` outputs; require
a full-refresh `tofu plan` with all 46 resources and all outputs no-op; verify
SOA serial/45 answers/TTL unchanged; remove the override, close the tunnel and
retain hashes/evidence. On any failure restore the captured authoritative state,
remove the override/tunnel and do not proceed. Never apply either the
pre-reconciliation 45-create or 45-update plan.

### Technitium API membership, stale authentication and baseline refresh

- **Cluster membership through supported API:** `/api/admin/cluster/state`
  queried through loopback tunnels on Rocky, Plex and dns03 reports the same
  three nodes: `dns01.skynet` (`192.168.80.46`, Primary/Self on Rocky),
  `dns02.skynet` (`192.168.80.59`, Secondary/Self on Plex), and `dns03.skynet`
  (`192.168.80.81`, Secondary/Self on dns03), all Connected to their peers. No
  `mgt` or `.48` node exists in the cluster.
- **Stale authentication entry:** `/api/admin/sessions/list` on all three nodes
  shows the current `Tofu` API token, the active `skynet` cluster API token,
  and a stale `HomePage` API token whose lastSeenRemoteAddress is
  `192.168.80.48` (last seen October 2026; same partial token across cluster).
  Gate C execution should delete only that stale `HomePage` token through the
  supported `/api/admin/sessions/delete?partialToken=...` endpoint using the
  partial token returned by the API (never hand-edit `auth.config`), then
  verify on all three nodes that only the valid `Tofu` and `skynet` tokens
  remain. Keep `Tofu` and cluster tokens intact.
- **Reviewed NetBox keepalived-tag plan (not applied):** an isolated netbox root
  copy with only the `mgt` `base_hosts` tag `"keepalived"` removed produces a
  plan with `0 to add, 1 to change, 0 to destroy`: only
  `netbox_device.hosts["mgt"]` updates, removing only `keepalived` while
  retaining all 11 other tags, and `hosts_by_tag.keepalived` loses `mgt` while
  retaining dns03/Plex/Rocky. NetBox state hash was unchanged by the plan.
  Authoritative execution requires the reviewed tracked `locals.tf` one-line
  removal plus the separately approved provider plan/apply; do not touch other
  mgt tags/device attributes in Gate C. Rollback re-adds the tag from the
  captured baseline.
- **Pre-execution acceptance baseline (29 December 2026 02:38–02:41 UTC):**
  Rocky owns VIP `.53`, Plex owns VIP `.54`, dns03 is active standby with no
  VIP; mgt Keepalived is inactive with no VIP and no port 53. All 45 managed A
  records resolve to `.46` with TTL 300 and SOA serial 148 through both VIPs and
  directly through Rocky `.46`, Plex `.59` and dns03 `.81` (45/45 each). The
  latest protected recovery point is `2026-12-28T18:40:39Z`, mirrored
  successfully; the sampled restore validation was re-run successfully at
  `2026-12-29T02:39:40Z`, and isolated restore of its native-config export
  verified 174 `etc/dns/*` entries, 2 Keepalived entries, 167 DNS config files,
  7 zone files and all key DNS/certificate/Keepalived files non-empty. The
  replacement Proxmox token authenticates read-only API HTTP 200 without
  rotation. Rollback Keepalived-config captures still match current Rocky,
  dns03, Plex and mgt files hash-for-hash.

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

## Gate C withdrawal procedure and completion record

The procedure below was executed under explicit Gate C approval on 29 December
2026; the completion record follows the steps. Gate D remains unexecuted and
requires separate approval. Never transfer both VIPs together, restart
PostgreSQL/Patroni, edit binary Technitium config files by hand, overwrite live
zones, print private key material, shut down VM104/VM100, or remove source
disks/snapshots/recovery points. Use the private pre-Gate-C captures
(`rollback-captures`) and fresh backup/recovery evidence recorded above.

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

- Executing the authoritative Technitium state reconciliation requires explicit
  approval; follow the exact procedure in
  [Technitium OpenTofu state investigation and isolated reconciliation](#technitium-opentofu-state-investigation-and-isolated-reconciliation-29-december-2026):
  back up/hash authoritative state, use a temporary loopback-only tunnel and
  untracked private provider URL override, `tofu state rm` only the 45 stale
  record instances, `tofu import` the same 45 resource addresses from the live
  `.46` records using `int.nosugarmaxtaste.com:<name>:A:192.168.80.46`, validate
  state contents/outputs/no tunnel address, require a full-refresh no-op plan
  with 46/46 no-op resources and all outputs no-op, and verify live SOA/answers
  unchanged. Do not apply the pre-reconciliation create-only or update plan.
- Do not create, modify or delete any live DNS record in Gate C; all 45 live A
  records already answer `.46`. Preserve authoritative state/backup and rollback
  copies until verification completes.
- Through the authenticated Technitium admin/API (loopback-only tunnels), the
  cluster state is confirmed as only dns01/`.46` (Primary), dns02/`.59`
  (Secondary) and dns03/`.81` (Secondary). The `HomePage` API token was
  investigated before any revocation: the migrated Homepage Technitium widget
  (`services.yaml` lines 203–204) still references the `HomePage` token key
  against `http://192.168.80.46:5380` (the current key value matches the
  `HomePage` partial token and not the `Tofu`/`skynet` token matches). It is
  **retained** as still referenced and documented for later reconciliation;
  the valid `Tofu` and cluster `skynet` tokens and `/etc/dns/auth.config` were
  not modified.
- Reconcile the Plex Technitium secondary host-listener declaration using the
  supported service path after reviewing `skynet check technitium`: the
  declaration already omits mgt, and the approved deploy should remove the
  stale `.48 -> 53443/tcp` rule from active policy `skn-host-dc36070e` without
  removing `.53`/`.54` DNS or `.46` cluster access. Rollback restores the captured
  policy/configuration and reloads firewalld if required.

### 3. NetBox peer membership and Keepalived withdrawal

- In the reviewed NetBox management change for approval, remove only the
  `keepalived` entry from the `mgt` tag list in `terraform/netbox/locals.tf`
  and run the reviewed `terraform/netbox` plan/apply. The prepared isolated
  plan changes only `netbox_device.hosts["mgt"]` (`0 to add, 1 to change,
  0 to destroy`) and `hosts_by_tag.keepalived` loses only `mgt`; all other 11
  mgt tags, device attributes and records remain unchanged. Regenerate
  inventory and confirm `tags_keepalived` contains dns03, Plex and Rocky only.
  Rollback re-adds the tag from the captured baseline. Do not change other mgt
  tags, device description or inventory records in Gate C.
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
  runtime and permanent configurations. Prefer supported Keepalived ownership
  reconciliation for the VRRP rule; remove the 53443 rule with the exact rich
  rule `rule family="ipv4" source address="192.168.80.48/32" port port="53443"
  protocol="tcp" accept` using both `firewall-cmd --remove-rich-rule=...` and
  `firewall-cmd --permanent --remove-rich-rule=...`, then verify both
  `--list-rich-rules` and `--permanent --list-rich-rules`. Retain dns03, Plex
  and blacktop Technitium rules.
- On Plex, retire the owned `.48` VRRP rule through Keepalived reconciliation;
  remove the unowned stale `.48 -> 9100/tcp` rule with exact rich rule
  `rule family="ipv4" source address="192.168.80.48/32" port port="9100"
  protocol="tcp" accept` in both runtime and permanent firewalld with a
  captured rollback copy. Reconcile the active `skn-host-dc36070e` policy to
  remove `.48 -> 53443/tcp` through the approved Technitium secondary service
  path as above. Retain the `.46` Node Exporter and DNS/VIP policies.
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

### Gate C completion record (29 December 2026)

- **Authoritative Technitium state reconciliation completed:** exclusive state
  locking and private pre-change state/backup copies were captured; lineage
  remained `c0ccfae7-1c38-ee13-6efa-6220d2bda455` and serial advanced 34 → 80.
  The 45 stale record instances were removed and the same 45 resource
  addresses were imported from the live `.46` records using a temporary
  loopback-only tunnel and private untracked provider override. Validation
  confirmed 45 records with identical domains/types/TTL 300/zone/non-IP
  fields, unchanged zone, derived `.46` outputs, no tunnel address in state,
  and a full-refresh plan with 46/46 resource no-ops and four no-op outputs.
  Live records/TTL/SOA serial 148 were unchanged; override and tunnel were
  removed and the authoritative state remains no-op.
- **NetBox membership completed:** PR #851 merged as `436c873b`; the reviewed
  plan changed only `netbox_device.hosts["mgt"]` (`0 add, 1 change, 0 destroy`),
  removing only `keepalived` while retaining the other 11 tags; post-apply plan
  was a no-op. Generated inventory confirmed `tags_keepalived` contains only
  `dns03`, `plex`, and `rocky`.
- **Keepalived/VRRP withdrawal completed peer-by-peer:**
  - Rocky: supported native `skynet limit rocky deploy keepalived` updated the
    config, retired `.48` runtime/permanent owned VRRP rules, updated ownership
    metadata and restarted Keepalived; managed firewall policy/helper hashes
    stayed equal to pre-capture.
  - Plex: because the host's Python 3.15 is incompatible with the current
    Ansible module runtime, the equivalent scoped change was applied with
    config validation (`keepalived --config-test --use-file`), captured
    rollback, removal of `.48` from both peer lists, removal of the owned `.48`
    VRRP runtime/permanent rules and the unowned stale `.48 -> 9100/tcp` rule,
    metadata update retaining the four valid peer rules, and Keepalived
    restart. The installed `skynet-host-listeners` supported helper applied the
    desired `technitium-secondary` listener plan and removed `.48 -> 53443/tcp`
    from active `skn-host-dc36070e` without restarting the service.
  - dns03: validated scoped Keepalived config change removed `.48` from both
    peer lists and restarted Keepalived; no `.48` nft/ufw rule exists.
  - Rocky's explicit `.48 -> 53443/tcp` rich rule was removed in runtime and
    permanent firewalld; no `.48` rich rules remain on Rocky or Plex.
  - Each restart briefly moved a VIP to the surviving peer and converged back
    to Rocky `.53` / Plex `.54`; both VIPs and all 45 authoritative answers
    remained served throughout.
- **mgt fallback:** `keepalived.service` was disabled (`enabled -> disabled`,
  already inactive) with its configuration preserved hash-for-hash; no DNS VIP,
  no port 53 listener, and rollback capture retained.
- **Homepage token decision:** the migrated Homepage Technitium widget still
  references the `HomePage` API token at `http://192.168.80.46:5380`; the key
  matches the `HomePage` partial token. It is therefore retained and
  documented for later reconciliation, not revoked; `Tofu` and cluster `skynet`
  tokens remain intact.
- **Final acceptance:** all 45 `.46` records with TTL 300 and SOA serial 148
  resolved through both VIPs and all three peers (45/45 each); cluster TLS
  certificate fingerprints and SPKI hashes matched the pre-Gate-C baseline for
  all three peers; Keepalived remained enabled/active on Rocky/Plex/dns03,
  health scripts passed on all three, mgt remained disabled/inactive; managed
  firewall check returned `compliant: true`, families `[4, 6]`, `pending: []`,
  `rules_compliant: true`; monitoring showed 78 active targets/77 up with only
  the expected sleeping blacktop target down; all nine sampled HTTPS
  application endpoints returned HTTP 200; supported Technitium API still
  reported only dns01/dns02/dns03 connected with `Tofu`, `skynet` and retained
  `HomePage` sessions. No rollback was required; all private backup/rollback
  artifacts remain preserved.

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
