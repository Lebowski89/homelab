# Controller-neutral naming migration follow-up

Status: **prepared only; not executed.** This is a post-retirement follow-up
separate from Gate E. Gate E removed obsolete active source-host couplings and
management tags while preserving historical/rollback records and active Rocky
runtime compatibility names. Do not rename installed runtime paths/units,
recreate containers or alter firewall/slice ordering merely for terminology
without a separately approved maintenance plan.

## Current classification

| Group | Current names/examples | Gate E treatment |
| --- | --- | --- |
| Active Rocky runtime compatibility names | service targets `haproxy:mgt` and `alloy:mgt`; active rootful `alloy-mgt.service`; `mgt-haproxy`/`mgt-collector` tags; ACLs `mgt_backends`/`mgt_receivers` and `services_mgt_*` readiness; `service_firewall_profile: mgt`; CLI `mgt-firewall`/`MGT_FIREWALL_*`; installed `/etc/skynet-mgt-firewall` and `/usr/local/libexec/skynet-mgt-operator`; slices `skynet_pg_*`; `podman_shared_network_name: mgt-services` / `mgt-services-network.service`; `host_vars/rocky.yml` `alloy-mgt.service` guard entry | Retain unchanged now. These execute on Rocky and are not source-VM dependencies. Keep compatibility aliases and existing service/firewall state until the approved naming migration. |
| Retired source configuration | active `host_vars/mgt.yml` and `host_vars/unraid.yml`; hard-coded `docker_swarm_primary_manager: mgt`; mgt/Unraid active service tags; mgt native monitoring agents | Removed/retired under Gate E. NetBox device/IP/hardware records and historical/rollback documentation remain preserved. Generic Swarm support remains inventory-derived from `tags_swarm_manager`; no implicit Rocky redirect. |
| Historical and rollback records | `docs/rocky-migration/*` history, old source IP/hostname/port records, private recovery captures, old operator cutover scripts, source VM/snapshot/NetBox records | Preserve; do not globally find/replace or rewrite historical evidence. |
| Unraid `.20` compatibility residue | Unraid NetBox `haproxy` tag and exact `.20/32` HBA rule on the three PostgreSQL nodes | Outside this naming pass; separately recommend removing both in a scoped approved cleanup after active-dependency confirmation. |

## Staged migration proposal (separate approval required)

1. **Baseline and alias map.** Capture installed unit/policy/helper/network
   names, firewall policy hashes, container identities and NetBox/OpenTofu state
   privately. Publish an old-to-new map with `mgt` accepted as a deprecated
   input alias and `controller`/`rocky` as runtime-neutral canonical names.
2. **No-state code/docs pass.** Rename active comments, non-runtime variables
   and docs where safe; add dual-read aliases for target/ACL/profile/CLI names;
   keep container/network/unit/path names pinned unless separately approved.
   Add regression tests proving old and new aliases normalize to identical
   service catalog plans, rendered config/firewall policy hashes and
   changed-free results; reject conflicting aliases.
3. **Separate managed state migration (only if approved).** For helper paths or
   slice metadata, install new controller-named files alongside old names with
   ownership/mode/hash checks, idempotent replay and old-name rollback aliases;
   do not restart PostgreSQL/Patroni or application services. For firewall
   unit/path or shared-network renames, require a maintenance plan with explicit
   old/new ordering, state copy, rollback aliases and Molecule regression
   rehearsal; retain legacy names by default to avoid unnecessary workload
   recreation.
4. **Validation and retention.** Run focused firewall/operator/catalog/NetBox
   tests plus repository unit/lint/syntax checks and offline OpenTofu validation
   before requesting live rollout. Retain old names and historical records for
   the approved retention period; no runtime rename is part of Gate E or Gate F.
