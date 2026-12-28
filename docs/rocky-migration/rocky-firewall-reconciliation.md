# Rocky firewall reconciliation

This runbook reconciles Rocky VM9100's transitional custom nftables guards into
the supported `service_firewall` mgt/local-identity architecture. The managed
policy equivalence and idempotency preflight is complete, and the live custom
units remain active until the operator separately approves the scoped retirement
below. No custom guard has been removed.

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
the managed policy already contains. They remain as defence in depth until the
managed policy audit, both-family probes and an idempotent second reconciliation
pass.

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
  already handles these flows; the custom units remain enabled/active as
  defence in depth only. No custom guard, managed endpoint or service was
  removed or restarted for these proofs.

The custom guard units are still enabled/active for NetBox, Infisical and
Traefik (`skynet-rocky-netbox-firewall.service`,
`skynet-rocky-infisical-firewall.service`,
`skynet-rocky-traefik-private.service`). The PostgreSQL custom unit remains
disabled/inactive with its captured policy artifacts under
`/etc/skynet-rocky-postgres/` and its accepted deferred marker retained. A
read-only refresh on 2026-12-28 at 21:46 AEDT confirmed `policy.py check` still
reports compliant for both families with `pending: []`, the three custom tables
are still loaded, and no guard removal was performed. These guards must not be
removed without the separate operator approval below.

## Exact scoped guard-retirement procedure for operator approval

Approval scope to request: disable, stop, remove the live nft table and archive
only the named custom unit/policy files for the active NetBox, Infisical and
Traefik guards, in that order. This procedure does not change the managed
`/etc/skynet-mgt-firewall` policy or helper, does not restart Traefik,
Infisical, NetBox, PostgreSQL/Patroni or any application, and does not touch
the retained PostgreSQL guard artifacts.

Before starting, open an independent SSH session as `rocky`, create a private
mode-0700 capture directory outside Git, and record:

```bash
sudo sha256sum /etc/skynet-mgt-firewall/policy.json /etc/skynet-mgt-firewall/policy.py
sudo sha256sum /etc/skynet-rocky-{netbox,infisical,traefik}/policy.nft
sudo sha256sum /etc/systemd/system/skynet-rocky-{netbox,infisical,traefik}-*.service
sudo cp -a /etc/skynet-rocky-{netbox,infisical,traefik} /etc/systemd/system/skynet-rocky-{netbox,infisical,traefik}-*.service CAPTURE_DIR/
sudo python3 /etc/skynet-mgt-firewall/policy.py check
```

Guard identities (use these exact values in the steps below):

| Order | Unit | nft family | nft table name | Policy file |
| --- | --- | --- | --- | --- |
| 1 NetBox | `skynet-rocky-netbox-firewall.service` | `inet` | `skynet_rocky_netbox` | `/etc/skynet-rocky-netbox/policy.nft` |
| 2 Infisical | `skynet-rocky-infisical-firewall.service` | `inet` | `skynet_rocky_infisical` | `/etc/skynet-rocky-infisical/policy.nft` |
| 3 Traefik | `skynet-rocky-traefik-private.service` | `inet` | `skynet_rocky_traefik_private` | `/etc/skynet-rocky-traefik/policy.nft` |

1. Re-run the managed check and confirm both-family rules still match the
   captured baseline. For NetBox verify 18000/15432/16380; for Infisical verify
   8066/16381; for Traefik verify 8443/18084 plus the `eth0`, `tailscale0` and
   `podman1`/`podman2` ingress rules.
2. Disable and stop only that unit (the unit is oneshot and has no `ExecStop`,
   so its table remains loaded after `stop`):
   `sudo systemctl disable --now "$UNIT"`.
3. Set `TABLE` to the bare table name from the table above (for example
   `TABLE=skynet_rocky_netbox`; the address family is already `inet`), then
   remove only that guard's named nft table:
   `sudo nft delete table inet "$TABLE"`.
   Do not include the family in `TABLE` and do not flush the whole ruleset or
   edit another table.
4. Verify the table is absent, `policy.py check` still reports compliant with
   `pending: []`, and the service listeners and unit states are unchanged.
5. Re-run the scoped allow/deny probes for that guard's endpoints, including
   both address families via the loopback managed-rule probes and external LAN/
   Tailscale denial probes where applicable. Require the managed allow counters
   to advance for allowed flows and managed deny counters to advance for denied
   flows. If any check fails, perform rollback immediately and stop.
6. Only after the probes pass and the operator confirms the next step, archive
   (then remove from `/etc`) only that guard's policy directory and unit file:
   `/etc/skynet-rocky-<netbox|infisical|traefik>/policy.nft` and the matching
   unit from the table above; run `systemctl daemon-reload`. Keep the captured
   copy outside Git until the retirement window completes.

Repeat the same process for the next guard. Do not retire the PostgreSQL guard
under this procedure; its existing service is disabled/inactive and its
artifacts stay as-is pending the separate provider transition decision.

Rollback for one guard: from the private capture, restore the original unit and
policy file with mode/ownership, run `systemctl daemon-reload`, verify with
`nft --check --file` then `nft --file`, and `systemctl enable --now` the unit.
Because the managed mangle rules remain in place and correctly enforce all
endpoints, rollback restores defence in depth without stopping an application
or rewriting the managed policy. Never overwrite the current managed policy
from an old snapshot.

## Repository validation boundary

Unit tests load the real catalogue and prove the exact declared caller set,
ingress sources, egress addresses, local-caller validation, both-family rule
semantics, lifecycle union ownership and egress-preservation/removal. They do not
prove the live kernel, firewalld coexistence, provider bridge egress behaviour or
custom-guard retirement; those remain staged live acceptance requirements.
