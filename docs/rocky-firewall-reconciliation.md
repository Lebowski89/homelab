# Rocky firewall reconciliation

This runbook reconciles Rocky VM9100's transitional custom nftables guards into
the supported `service_firewall` mgt/local-identity architecture. The changes are
repository declarations and lifecycle rules only; the live custom units and
policy files remain active until the staged equivalence checks below are
performed in an approved maintenance window.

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
  `tailscale0` from `100.64.0.0/10`. It does not add a blanket interface or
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

The live custom provider uses `Network=host`, while the canonical rootless
Podman provider uses its managed bridge and published ports. Staged acceptance
must prove that the canonical provider's actual backend traffic matches the
provider identity egress rule (or record an explicitly reviewed adapter
transition) before the custom backend guard is retired.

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

## Repository validation boundary

Unit tests load the real catalogue and prove the exact declared caller set,
ingress sources, egress addresses, local-caller validation, both-family rule
semantics, lifecycle union ownership and egress-preservation/removal. They do not
prove the live kernel, firewalld coexistence, provider bridge egress behaviour or
custom-guard retirement; those remain staged live acceptance requirements.
