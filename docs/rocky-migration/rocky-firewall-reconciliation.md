# Rocky firewall reconciliation

This runbook reconciles Rocky VM9100's transitional custom nftables guards into
the supported `service_firewall` mgt/local-identity architecture. The managed
policy equivalence and idempotency preflight is complete, and on 28 December
2026 the operator-approved Gate A retirement completed for the NetBox,
Infisical and Traefik custom guards in that order. Their units, legacy
`60-skynet-*.conf` drop-ins, policy files and tables are archived outside Git
and absent from `/etc` and nftables; the managed policy remains active. The
PostgreSQL custom unit remains disabled/inactive with its captured artifacts
preserved, and no application or rootless container restarted during Gate A.
A post-Gate-A reboot validation remains deferred to separate approval.

## Observed transitional guards

Read-only inspection of Rocky on 2026-12-24 found one managed policy and four
transitional custom guards:

| Guard | Live protection | Supported owner after reconciliation |
| --- | --- | --- |
| `/etc/skynet-mgt-firewall/policy.json` | Managed mgt endpoints, caller bindings, boot guard and reconcile timer | `service_firewall` mgt profile |
| `/etc/skynet-rocky-postgres/policy.nft` | Local PostgreSQL callers by UID; provider UID 1001 to pg95–97 on 5432 | `haproxy.yml` target `mgt`: protected `postgres` publication plus `firewall.egress` |
| `/etc/skynet-rocky-traefik/policy.nft` | Traefik 8443 LAN/Tailscale ingress; exact local UIDs; rootful container bridge sources; metrics 18084 | `traefik.yml` private `web_secure_private` and `metrics` declarations plus Rocky local callers |
| `/etc/skynet-rocky-infisical/policy.nft` | Infisical 8066 operator/Traefik and 16381 Redis UID protection | `service_firewall` bootstrap-derived endpoints already in the managed policy |
| `/etc/skynet-rocky-netbox/policy.nft` | NetBox 18000, 15432 and 16380 protection | `service_firewall` bootstrap-derived endpoints already in the managed policy |

The Infisical and NetBox custom guards duplicate endpoints and caller sets that
the managed policy already contains. They were retained as defence in depth
until the managed policy audit, both-family probes and an idempotent second
reconciliation pass; Gate A retired them on 28 December 2026 after those checks
passed.

## Declarative coverage

### Traefik HTTPS ingress and local callers

`ansible/group_vars/all/services/traefik.yml` declares both publications:

- `web_secure_private` (8443/tcp) is `private` with the exact live local caller
  set: `controller`, native `alloy-native`, and the rootless application and
  monitoring services that call internal HTTPS routes.
- `metrics` (18084/tcp) is `private` with caller `prometheus`.
- `web_secure_private.ingress` allows only `eth0` from the inventory LAN CIDR and
  `tailscale0` from the configured Tailscale IPv4 CIDR. It does not add a blanket interface or
  subnet allow.

Rootful Podman services in the caller set (`alloy-mgt` and `blackbox-exporter`)
resolve to exact bridge/veth/IP/MAC container identities; rootless services
resolve to their dedicated account UIDs. `host_vars/rocky.yml` pins the two
native local identities that are not catalogue containers:

```yaml
service_firewall_local_callers:
  controller: {account: rocky, uid: 1000, cgroup: user.slice/user-1000.slice, ...}
  alloy-native: {account: alloy, uid: 993, cgroup: system.slice, ...}
```

The planner requires both confirmation fields to be true and the lifecycle
re-resolves the account UID and persistent slice on every reconciliation. Root
and every unlisted local UID are denied by the endpoint owner guard. Additional
unrelated remote traffic is denied by the managed endpoint drop.

### PostgreSQL provider local and backend egress guards

`ansible/group_vars/all/services/haproxy.yml` target `mgt` declares:

```yaml
firewall:
  egress:
    - name: postgres_backends
      port: 5432
      group: tags_postgres
```

The planner resolves `tags_postgres` to the exact pg95–pg97 `local_ip` values and
authorises only the `haproxy` provider's rootless local identity for those
destination tuples. The managed endpoint for `haproxy/postgres` already derives
the database client caller set from enabled `postgres` declarations, bootstrap
Infisical and controller/recovery paths. Root and unrelated UIDs remain denied.

The historical live custom provider used `Network=host`, while the canonical
rootless Podman provider uses its managed bridge and published ports. That
provider transition and its allowed/denied probes are complete; the custom
PostgreSQL unit is disabled/inactive with its captured policy artifacts and
accepted deferred marker retained. It is not part of the NetBox/Infisical/Traefik
retirement procedure below.

### Infisical and NetBox

Their bootstrap metadata already produces the managed endpoints on ports 8066,
16381, 18000, 15432 and 16380 with controller/recovery/Traefik/application
callers. No separate custom declaration is added; the retirement step only proves
the managed policy equivalent and removes the duplicate custom units.

## Staged equivalence and idempotency plan

Do not run these steps as part of repository validation. Use a separately
approved maintenance window and keep private configuration and recovery copies
outside Git.

1. **Capture and render.** Preserve the current `/etc/skynet-mgt-firewall` policy
   and helper, each `/etc/skynet-rocky-*` policy and custom unit, and both
   firewall families' rule snapshots. Render the canonical `traefik` and
   `haproxy:mgt` plans in check mode and compare endpoint ports, caller identities,
   ingress interface/CIDR entries, egress group-resolved addresses and protocol.
2. **Preflight managed policy.** Apply the provider/policy changes through the
   normal scoped lifecycle path, not by writing `/etc/skynet-mgt-firewall` by
   hand. Confirm `policy.py validate`/read-only check, owned persistence hashes,
   guard-unit ordering and that both IPv4 and IPv6 restore tests pass before
   kernel writes.
3. **Exercise exact allow and deny paths.** In both address families where the
   live stack exposes a path, verify:
   - Traefik 8443 returns for the listed local UIDs and approved `eth0`/`tailscale0`
     sources, while root, an unrelated local UID, another source interface,
     non-LAN source and unrelated ports drop or remain unaffected as declared.
   - Traefik 18084 returns only for Prometheus UID 1013 and denies root/unrelated
     UIDs and remote ingress.
   - PostgreSQL 5432 returns for the declared application UIDs, Infisical and
     authorised controller/recovery paths; root and unrelated UIDs drop. Only
     UID 1001 reaches pg95–97:5432, while root, other UIDs and direct backend
     attempts drop.
   - Infisical 8066/16381 and NetBox 18000/15432/16380 allow only their exact
     declared callers and deny root/unrelated local UIDs plus non-loopback
     ingress.
   Confirm owned allow counters increase for allowed flows and no packet traverses
   a custom guard that would mask a missing managed rule.
4. **Converge twice.** Re-run the managed reconciliation and require no rule,
   policy or persistence change on the second run. Restart a representative
   caller and confirm dynamic rootful container identity and rootless account UID
   bindings refresh without allowing an absent or replaced caller.
5. **Retire custom guards in order.** Retire the duplicate NetBox and Infisical
   custom guards after their managed probes pass; retire the Traefik custom guard
   after its managed ingress/local caller probes pass; retire the PostgreSQL custom
   local/backend guard only after both the local protected publication and
   provider backend egress are proven equivalent under the corrected provider.
   Remove only the named custom unit/policy files after disabling them and verify
   the managed policy still audits compliant.
6. **Rollback.** Stop only the affected application or provider, restore the
   recorded custom unit/policy files from the private capture, enable them and
   confirm their tables load before withdrawing the new managed endpoint through
   the supported remove/rollback path. Never overwrite a current policy union with
   an old snapshot, and retain VM104/Plex rollback evidence until source
   retirement is separately approved.

## Live acceptance status (28 December 2026)

The managed Traefik and provider ownership transitions were completed on Rocky
through reviewed `service_firewall_lifecycle` `stage`/`finish` operations. The
installed policy (`policy.json` SHA-256
`3fdbd24841aff546614700d1b4da88f52dde2a4736b14c9665ec357df09c5ee9`, helper
`policy.py` SHA-256
`b69c0c2ca32bb78e4b81a196e11cbfc91960fcb5b45cfac9f4b5485a206fc23d`) contains:

- Traefik `web_secure_private` on `8443/tcp` with the 24 declared local callers
  and ingress restricted to `eth0` from the inventory LAN CIDR and `tailscale0`
  from the configured Tailscale IPv4 CIDR, plus `traefik/metrics` on
  `18084/tcp` for `prometheus`;
- Infisical `8066/tcp` for `controller`, `recovery`, `traefik` and `16381/tcp`
  for `infisical`;
- NetBox `18000/tcp` for `controller`, `recovery`, `traefik`, `15432/tcp` for
  `netbox`/`recovery` and `16380/tcp` for `netbox`.

`policy.py check` reports `{"compliant": true, "families": [4, 6],
"pending": [], "rules_compliant": true}`. Two consecutive
`policy.py apply --allow-pending` runs returned `changed: false`; normalized
IPv4 and IPv6 iptables rule hashes, policy/helper hashes and owned drop-in files
were identical before and after. The timer remains active and runs the same
reconcile with `--quiet-unchanged`.

Live equivalence probes captured on 28 December:

- 24 live IPv4 listener probes covered each endpoint's allowed UIDs and root or
  unrelated denied UIDs. Every allowed probe connected and hit the managed
  allow rule; every denied probe timed out and hit the managed deny rule.
- 48 IPv4 and IPv6 loopback probes exercised the managed rules directly (the
  custom guards only match the controller's IPv4 address); allowed UIDs received
  connection refusal after the managed `RETURN` counter advanced and denied UIDs
  were dropped by the managed `DROP` counter. No managed IPv6 listener is
  published; the IPv6 allow/deny rules were still exercised through kernel
  loopback hooks.
- External probes from the workstation (LAN and Tailscale addresses)
  confirmed LAN and Tailscale IPv4 allowance for Traefik 8443 (the existing
  Forgejo route returned HTTP 200), denial of 18084/8066/16381/15432/16380/18000
  from LAN and Tailscale, and denial of all seven ports over Tailscale IPv6.
  Managed mangle-drop counters advanced for the denied flows; the running
  custom-guard drop counters did not change during the probes.
- `iptables-nft` mangle hooks use priority `mangle` (`-150`), before the custom
  filter hooks (`-22`, `-21`, `-23`). The managed allow/deny path therefore
  already handles these flows; at preflight the custom units remained
  enabled/active as defence in depth only. No custom guard, managed endpoint or
  service was removed or restarted for these proofs.

At the 21:46 AEDT preflight the custom guard units were still enabled/active for
NetBox, Infisical and Traefik, the PostgreSQL custom unit remained
disabled/inactive with its captured policy artifacts under
`/etc/skynet-rocky-postgres/`, and `policy.py check` reported compliant for both
families with `pending: []`. The operator then approved Gate A, including the
corrected legacy drop-in procedure below.

The three remaining custom guards were retired on 28 December 2026 between
22:18 and 22:28 AEDT in NetBox, Infisical, Traefik order. Final read-only
verification confirmed:

- NetBox, Infisical and Traefik custom units, policy directories and nftables
  tables are absent; all six legacy `60-skynet-*.conf` drop-ins are absent.
- Managed policy/helper hashes and all six
  `45-skynet-mgt-firewall.conf` drop-ins match baseline. `policy.py check`
  returned `compliant: true`, families `[4, 6]`, `pending: []`,
  `rules_compliant: true`; `policy.py apply --allow-pending` returned
  `changed: false`.
- All six applications and all six `user@1021..1026` managers remained active
  with identical baseline invocation IDs, PIDs and container IDs; no service,
  manager or container restarted.
- All seven listeners remained on `192.168.80.46`; all 72 local/loopback probes
  (30 NetBox, 21 Infisical, 21 Traefik), including both address families and
  managed allow/deny counters, and all 38 external LAN/Tailscale checks,
  including HTTPS Forgejo HTTP 200, passed.
- The PostgreSQL guard unit/policy remain unchanged and disabled/inactive with
  `/etc/skynet-rocky-postgres/` artifacts preserved. PostgreSQL/Patroni was not
  restarted.
- Persistent boot-ordering acceptance: all six managers retain effective
  `Requires=` and `After=` for `skynet-mgt-firewall.service`;
  `skynet-mgt-firewall.service` retains `Before=` for all six; no custom guard
  reference remains in any user-manager dependency graph; systemd reports no
  failed units and system state `running`. Actual boot-time convergence still
  requires a separately approved Rocky reboot; no reboot was performed.

## 28 December 2026 legacy drop-in incident and corrected procedure

The first Gate A attempt on 28 December 2026 at 22:00 AEDT stopped
`skynet-rocky-netbox-firewall.service` after `systemctl disable --now`, and
systemd then stopped the rootless user managers `user@1021.service`,
`user@1022.service` and `user@1023.service`. Their NetBox containers
(`netbox`, `netbox-postgres`, `netbox-redis`) stopped as a result. The stage
health check failed immediately; rollback restored the NetBox guard unit,
policy and nft table and verified the guard active before the user managers
were restarted. All NetBox containers returned active by 22:02 AEDT, and a
full post-rollback verification confirmed baseline managed policy hashes,
compliant `policy.py check`/`apply` (`changed: false`), unchanged listeners and
application units, and all local/external probes passing. No guard was removed
and no application data was intentionally changed.

The root cause was six legacy systemd drop-ins created on 22 December 2026
that were not present in the repository or in the original retirement
procedure:

- `/etc/systemd/system/user@1021..1023.service.d/60-skynet-netbox.conf` require
  `skynet-rocky-netbox-firewall.service`;
- `/etc/systemd/system/user@1024..1025.service.d/60-skynet-infisical.conf`
  require `skynet-rocky-infisical-firewall.service`;
- `/etc/systemd/system/user@1026.service.d/60-skynet-traefik.conf` require
  `skynet-rocky-traefik-private.service`.

Stopping a required unit stops units that require it, so the obsolete drop-ins
must be archived and removed before stopping the corresponding guard. Before
any removal, verify every affected `user@1021..1026` manager still has the
repository-managed `/etc/systemd/system/user@<uid>.service.d/45-skynet-mgt-firewall.conf`
with `Requires=skynet-mgt-firewall.service` and
`After=skynet-mgt-firewall.service`, and that the managed unit has the matching
`Before=` ordering. If any managed dependency is missing, stop and present the
supported reconciliation approach instead of removing the legacy drop-in.

The corrected procedure was approved after that preflight confirmed all six
managers retain the managed `Requires=`/`After=` relationship and the managed
firewall retains `Before=user@1021..1026`. It preserves fail-closed startup
ordering: the six user managers can no longer start before
`skynet-mgt-firewall.service`, while the retired custom guards are removed from
their effective dependency graph.

During the first amended retry verification, after the legacy drop-ins were
removed, effective `Requires=` no longer referenced the custom guard, but
`After=` still showed an ordering-only relation induced by the still-loaded
custom unit's own `Before=user@...`. The stage rolled back immediately in the
required order: guard unit/policy/table protection was restored and validated
before legacy drop-ins were restored; no manager or container had stopped. This
temporary ordering-only `After=` is distinct from the removed hard `Requires=`
stop dependency: it is accepted only while the custom unit is still loaded,
must match that unit's `Before=` property, disappears after stop/disable, and
must be absent from final verification after unit-file removal. The subsequent
retry completed all three guards with the final dependency graph showing only
the managed firewall relationships.

## Exact scoped guard-retirement procedure (approved and executed 28 December 2026)

Approval scope: disable, stop, remove the live nft table and archive only the
named custom unit/policy files plus the corresponding legacy
`60-skynet-*.conf` drop-ins for the active NetBox, Infisical and Traefik guards,
in that order. This procedure does not change the managed
`/etc/skynet-mgt-firewall` policy or helper, does not restart Traefik,
Infisical, NetBox, PostgreSQL/Patroni or any application, and does not touch
the retained PostgreSQL guard artifacts.

Before starting, open an independent SSH session as `rocky`, create a private
mode-0700 capture directory outside Git, and record the managed policy/helper,
each custom guard unit/policy, both-family rules, the six legacy
`60-skynet-*.conf` drop-ins, their `45-skynet-mgt-firewall.conf` managed
counterparts, and the current user-manager/container identities (unit
invocation IDs, PIDs, active enter timestamps and rootless container IDs):

```bash
sudo sha256sum /etc/skynet-mgt-firewall/policy.json /etc/skynet-mgt-firewall/policy.py
sudo sha256sum /etc/skynet-rocky-{netbox,infisical,traefik}/policy.nft
sudo sha256sum /etc/systemd/system/skynet-rocky-{netbox,infisical,traefik}-*.service
sudo sha256sum /etc/systemd/system/user@102{1,2,3}.service.d/60-skynet-netbox.conf \
  /etc/systemd/system/user@102{4,5}.service.d/60-skynet-infisical.conf \
  /etc/systemd/system/user@1026.service.d/60-skynet-traefik.conf
sudo cp -a /etc/skynet-rocky-{netbox,infisical,traefik} \
  /etc/systemd/system/skynet-rocky-{netbox,infisical,traefik}-*.service \
  /etc/systemd/system/user@102{1,2,3}.service.d/60-skynet-netbox.conf \
  /etc/systemd/system/user@102{4,5}.service.d/60-skynet-infisical.conf \
  /etc/systemd/system/user@1026.service.d/60-skynet-traefik.conf CAPTURE_DIR/
sudo python3 /etc/skynet-mgt-firewall/policy.py check
for u in user@1021.service user@1022.service user@1023.service user@1024.service user@1025.service user@1026.service; do
  systemctl show "$u" -p Id -p MainPID -p InvocationID -p ActiveEnterTimestamp -p DropInPaths -p Requires -p After
done
```

Before removing any legacy drop-in, confirm for each affected user manager
that `/etc/systemd/system/user@<uid>.service.d/45-skynet-mgt-firewall.conf`
exists and the effective `Requires=` and `After=` properties include
`skynet-mgt-firewall.service`, and that
`systemctl show skynet-mgt-firewall.service -p Before` includes every affected
`user@<uid>.service`. If any managed dependency is missing, stop and present the
supported reconciliation approach before proceeding.

Guard identities (use these exact values in the steps below):

| Order | Unit | nft family | nft table name | Policy file |
| --- | --- | --- | --- | --- |
| 1 NetBox | `skynet-rocky-netbox-firewall.service` | `inet` | `skynet_rocky_netbox` | `/etc/skynet-rocky-netbox/policy.nft` |
| 2 Infisical | `skynet-rocky-infisical-firewall.service` | `inet` | `skynet_rocky_infisical` | `/etc/skynet-rocky-infisical/policy.nft` |
| 3 Traefik | `skynet-rocky-traefik-private.service` | `inet` | `skynet_rocky_traefik_private` | `/etc/skynet-rocky-traefik/policy.nft` |

1. Re-run the managed check and confirm both-family rules still match the
   captured baseline. For NetBox verify 18000/15432/16380; for Infisical verify
   8066/16381; for Traefik verify 8443/18084 plus the `eth0`, `tailscale0` and
   `podman1`/`podman2` ingress rules. Capture the guard unit/table, the
   associated `60-skynet-*.conf` drop-ins, the `45-skynet-mgt-firewall.conf`
   managed drop-ins, and the affected user-manager and container identities.
2. Archive, then remove from `/etc/systemd/system`, only that guard's legacy
   `60-skynet-*.conf` drop-ins (for NetBox: `user@1021..1023`; Infisical:
   `user@1024..1025`; Traefik: `user@1026`) and run
   `sudo systemctl daemon-reload`. Verify the hard custom-guard `Requires=`
   dependency is absent from each affected manager, the managed
   `Requires=skynet-mgt-firewall.service` and
   `After=skynet-mgt-firewall.service` remain intact, the guard unit is still
   enabled/active with its table loaded, and no user manager or application
   container restarted (same invocation IDs/PIDs/active timestamps). A
   temporary ordering-only `After=` entry induced by the still-loaded custom
   unit's own `Before=` is expected until the unit is stopped and removed; it
   must disappear by final verification.
3. Disable and stop only that unit (the unit is oneshot and has no `ExecStop`,
   so its table remains loaded after `stop`):
   `sudo systemctl disable --now "$UNIT"`. Re-check that the affected user
   managers and containers remain active and did not restart.
4. Set `TABLE` to the bare table name from the table above (for example
   `TABLE=skynet_rocky_netbox`; the address family is already `inet`), then
   remove only that guard's named nft table:
   `sudo nft delete table inet "$TABLE"`.
   Do not include the family in `TABLE` and do not flush the whole ruleset or
   edit another table.
5. Verify the table is absent; `policy.py check` still reports compliant with
   `pending: []`; `policy.py apply --allow-pending` returns `changed: false`;
   service listeners, unit states, managed/helper hashes and all guard,
   user-manager and container identities are unchanged with no restart. Re-run
   the scoped allow/deny probes for that guard's endpoints, including both
   address families via the loopback managed-rule probes and external
   LAN/Tailscale denial probes. Require managed allow counters to advance for
   allowed flows and managed deny counters to advance for denied flows. If any
   check fails, roll back in the order below and stop.
6. Only after the probes pass, archive (then remove from `/etc`) only that
   guard's policy directory and unit file:
   `/etc/skynet-rocky-<netbox|infisical|traefik>/policy.nft` and the matching
   unit from the table above; run `systemctl daemon-reload`. Verify the unit is
   absent, the table and legacy drop-ins remain absent, the managed
   `45-skynet-mgt-firewall.conf` dependencies remain intact for all six
   managers, and final policy check, health, hashes and non-restart identities
   still pass. Keep the captured copies outside Git until the retirement
   window completes.

Repeat the same process for the next guard. Do not retire the PostgreSQL guard
under this procedure; its existing service is disabled/inactive and its
artifacts stay as-is pending the separate provider transition decision.

After all three guards are retired, record persistent boot-ordering acceptance:
each of the six managers must still show `Requires=` and `After=` for
`skynet-mgt-firewall.service`, `skynet-mgt-firewall.service` must still show
`Before=` for all six, no custom guard unit/drop-in/table may remain under
`/etc/systemd/system` or nftables, and the PostgreSQL guard artifacts must be
unchanged. A later separately approved Rocky reboot is required to validate
actual boot-time convergence; do not reboot as part of this procedure.

Rollback for one guard: before restoring dependent startup configuration or
restarting any manager, restore the original guard unit and policy file from
the private capture with mode/ownership, run `systemctl daemon-reload`, verify
the policy with `nft --check --file`, restore the named nft table if absent
(for example with `nft --file`), and `systemctl enable --now` the guard unit.
Validate guard protection (enabled/active unit, table loaded, compliant
`policy.py check`, and scoped local probes passing). Only after that validation
succeeds, restore the archived `60-skynet-*.conf` drop-ins and run
`systemctl daemon-reload`; if an affected user manager stopped, restart it and
wait for its containers to return active. Never overwrite the current managed
policy from an old snapshot; the managed rules remain active throughout.

## Repository validation boundary

Unit tests load the real catalogue and prove the exact declared caller set,
ingress sources, egress addresses, local-caller validation, both-family rule
semantics, lifecycle union ownership and egress-preservation/removal. They do not
prove the live kernel, firewalld coexistence, provider bridge egress behaviour or
custom-guard retirement; those remain staged live acceptance requirements.
