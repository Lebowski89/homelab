# Service firewall and manual operations

Normal service operations use `skynet deploy <service>`, `skynet update <service>`,
`skynet recreate <service>` and `skynet remove <service>`. New publications declare
`exposure: public` or `exposure: private` beside their port numbers. Private
publications also list logical `callers`; targets use `service:target`.

A LAN-only rootful Podman service can instead declare `ingress` sources on a
single dedicated managed bridge with a named `bridge_interface`. Every port on
that bridge must have private exposure and an interface/CIDR allowlist. This
supports TCP and UDP such as UniFi inform, management, STUN and adoption. The
mgt profile checks original destination tuples after DNAT and drops direct
routing and host-local connections to the bridge. It checks that the running
container uses only that network. Device communication and UDP discovery still
require positive checks from the trusted LAN and a denial check from outside it.

For declaration-backed services, the dispatcher checks inventory, collisions,
current protection and storage before secret preflight. The runtime adapter
prepares its account, asks this role to stage the current policy union, then
changes its application. After startup it reconciles identities before waiting for application health, verifies the image, running process and publications, and performs bounded
TCP handshakes from current caller network namespaces with owned allow-counter
increases: mgt uses pre-DNAT RETURN rules; workers use the existing port-scoped
filter ACCEPT rules, including original destination ports after DNAT. Adjacent
worker ports share range counters, so their increase corroborates the handshake
and audited protection rather than uniquely attributing a packet to one service.
Both kernel families are audited. No browser, SQL, notification,
external-denial or application acceptance is inferred, and no historical
acknowledgement is promoted.

Docker image checks recognize the equivalent default `docker.io` registry and
`library` namespace forms that Swarm shortens, following
[Docker's image-reference rules](https://docs.docker.com/reference/cli/docker/image/tag/).
Tags and digests must still match; other registries and Podman references retain
their existing comparison. Removal still checks ownership and absence without
requiring the currently declared image version.

Rootless callers are probed in both their user and network namespaces. Diagnostics
separate namespace entry, interpreter startup and TCP errors without returning
requests, interpreter source or arbitrary stderr. Only connection refusal/timeouts
receive bounded readiness retries; caller replacement invalidates the observation.
Publication and provider reservations remain pending until probes and counters
succeed, rather than being committed before those checks.

Protecting a Docker backend can invoke `podman_services` identity-only preparation
for its rootless Traefik caller on mgt. That entry validates/prepares the caller's
account and stops before manager activation; it does not deploy the Docker
application through Podman or redeploy Traefik.

Existing managed declarations without exposure metadata are adopted through the existing value-free planners, after verifying their exact runtime/publication contract. Fresh or changed unclassified publications are rejected. Wallos and Whisparr exercise explicit declarations in the real catalog. Retained native/remote caller bindings are audited unchanged; they are not reprobed as ordinary root. Independent bootstrap/recovery gates remain separate.

Renaming a service creates a new runtime identity, so its published ports need
explicit exposure metadata and, for private ports, callers before redeployment.
qBittorrent and qui declare
their `web_backend` ports private with Traefik as the caller. The separate
`traefik.exposure` setting describes the HTTPS route, not its backend publication.

Arr HTTP backend publications declare private exposure with Traefik as their
logical caller. This protects their direct worker ports independently of HTTPS
frontend exposure. Recyclarr has no publication. Complete declarations can create
an absent service through ordinary deploy/recreate, including a retry after a
previous interruption; foreign runtime identities and installed protection/data
checks still fail closed. Legacy declarations still require their exact existing
runtime and are not a recovery authorization for a missing service.
Existing-data ownership changes still need consistent backups, stopped writers,
proved translations and the actual service-name ownership acknowledgement.
Absent/empty writable roots can be prepared automatically after a complete
read-only storage inspection.

`ansible/roles/service_firewall` is the only firewall implementation owner. It
has two explicit profiles, not interchangeable identity models:

| Profile | Protection | Supported operations |
| --- | --- | --- |
| `mgt` | Exact local account/cgroup and container identities; authorised controller/recovery contexts | install, check, observe, remove |
| `workers` | Verified exact remote controller sources, protecting declared worker publications | install, check, remove |

The `mgt` profile name is a retained Rocky compatibility name for the current
controller firewall; it does not identify the retired source VM. These profiles
belong on separate inventory hosts. Each reconciler owns
first-position hooks; installing both on one host does not converge. Single-VM
acceptance tests install and remove the profiles in sequence.

`service_firewall_profile` and `service_firewall_operation` select direct role
use. Unknown profiles/operations, worker observe, conflicting operation tags and
cross-profile tags fail before mutation. Existing `mgt_firewall_*` and
`worker_backend_firewall_*` inputs remain the public compatibility API. Profile
facts retain those namespaces deliberately, including their narrow naming-lint
annotations. Do not set readiness/verification inputs simply because a plan ran.

Task output uses `Service firewall | Mgt | …` or `Service firewall | Workers | …` to
identify the profile. A **reconciler** periodically checks and reapplies managed rules;
the mgt profile also resolves current caller identities. A read-only **audit** reports
compliance without repairing anything.

The role layout is:

- `tasks/mgt/`, `templates/mgt/` and `files/mgt-firewall.py`: mgt identity,
  lifecycle ordering, policy audit and scoped removal.
- `tasks/workers/`, `templates/workers/` and `files/worker-backend-firewall.py`:
  worker sources, Plex systemd and Unraid boot/restart reconciliation.
- `tasks/operations/`: inventory contracts and manual profile orchestration.
- `files/transactions.py`: shared save parser, owned jumps, no-flush table
  transactions and writer locking. Each profile binds its own chains/marker/lock;
  mgt never imports an implementation owned by the worker role.
- `files/bundle.py`: embeds those primitives in each installed helper. Deployed
  helpers remain self-contained, including worker removal and watcher startup.

There is no new endpoint catalog. Existing effective service/inventory and
bootstrap declarations drive the existing planners. Policy unions, strict
confirmations, both-family dry tests, collision checks, sparse nft compatibility,
pre/post-DNAT guards and recovery behavior remain in their existing algorithms.

## Adding and operating a service

This example assumes an image whose application uses UID/GID 1000 and port 8080.
Choose an actual pinned image and an unused host port. Host account IDs are
allocated by the existing adapter, never copied from this example.

```yaml
example:
  enabled: true
  runtime: podman
  tags: [example]
  name: example
  image: registry.example.invalid/example:1.0.0
  user: "1000:1000"
  named_networks:
    example:
      driver: bridge
      external: false
  ports:
    backend:
      exposure: private
      callers: [traefik]
      host_ip: "{{ local_ip }}"
      published: 18500
      target: 8080
  deploy:
    type: container
    hosts: "{{ services_controller_host }}"
    execution:
      mode: rootless
      host_user: podman-example
      userns:
        mode: keep-id
        uid: "1000"
        gid: "1000"
```

Run `skynet check example` for a side-effect-free plan, then `skynet deploy example`.
No private policy JSON or separate firewall installation is needed on a supported
prepared host. Add the usual Traefik/filesystem declarations when the application
needs routing or persistence. Public exposure leaves traffic to existing host
policy; it never installs a broad ACCEPT rule. Publication metadata is not passed
to Compose or Quadlets.

A private publication may also declare `ingress` with exact `{interface, cidr}`
sources when an edge listener intentionally accepts approved remote clients.
Those sources return only for that protected TCP tuple; unrelated remote
interface/source traffic and every unauthorised local UID, including root, remain
denied. Ingress is never a blanket LAN or interface allow. A service may declare
provider backend egress under the top-level `firewall` mapping:

```yaml
firewall:
  egress:
    - name: postgres_backends
      port: 5432
      group: tags_postgres
```

The planner resolves the referenced inventory group to exact host `local_ip`
destinations. Only the provider's own exact local/rootless-Podman identity may
reach those TCP destinations; both address families drop every other local UID
and forwarded default path remains subject to existing host policy. Native or
operator identities that are not declarative catalogue services can be pinned in
the destination host's `service_firewall_local_callers` with exact account, UID,
persistent slice and explicit verification fields. The lifecycle still resolves
the account UID/slice at every reconciliation.

Declared rootless caller accounts are allocated/validated without starting user managers or applications. New clients may remain inactive while their provider starts: their traffic stays denied until an exact runtime identity appears. An absent previously managed or legacy accepted Docker caller remains a failed guard. Pending activation is reported, not accepted.

Each policy update rereads the installed union under the same writer lock as the
periodic reconciler. It reserves only the selected service, retains old ports
through recreation, and withdraws obsolete entries only after runtime verification.
Administrative installs also merge the current union and reject conflicting/stale
entries instead of overwriting them. They cannot overwrite an unfinished service
operation. Saved whole-policy snapshots are never rollback inputs to this path.

Docker recreation completes each service's credential lookup, application/input
validation, controller PostgreSQL reconciliation, template rendering and Compose
assembly before removing that service. Active application files and runtime
secrets are applied only after interruption. Failures in the first phase retain
the old writer; failures during configuration application or deployment retain
data and protection for an ordinary retry. Recreate completes each prepared stack
through the existing deploy/verify helper before preparing the next service;
deploy/update keep their batch path. If batch preparation or deployment fails,
only the matching reservations for stacks that never began deployment are
cancelled. The failed stack keeps its existing containment and recovery rules.
Stage reservation conflicts fail immediately and name the affected service.
Check mode previews declarations and
explicitly defers live
ownership, protection, storage and database readiness checks.

Owned counter reads hold the firewall writer lock through the rules audit and
sampling. On Unraid, Docker can move an owned jump down in a parent chain.
If every owned rule and jump is still present and only jump order differs,
the counter read allows one reconciler cycle to restore the order. The repair
moves the jumps without resetting the owned allow counters. Missing jumps,
rule changes and unresolved ownership still fail the audit immediately.

Remove checks declared runtime dependencies, reserves only installed ownership, verifies the selected runtime has stopped and its listeners/NAT publications are absent,
then removes only its endpoints and unreferenced automatically added bindings. Authorised ACL callers are not treated as shared-state dependencies. Active same-host dependents must be retired explicitly first; configured dependents on other hosts require an explicit retirement before removal. Missing installed protection fails with a repair instruction before runtime removal; removal never creates missing policy infrastructure.
Accepted operator/rollback bindings, data, shared hooks and other services remain.
Removal polls for asynchronous writer/listener/NAT withdrawal before cleanup.
A cleanup failure leaves a durable operation record and safe protection; a matching
remove retry can finish without recreating the application. Failed starts attempt
only adapter-owned replacement stops, retain staged protection and the original
failure, and release their reservation only after proving writer absence. Inspect
an interrupted operation before recovery; never replace the union with an old file.

Swarm containment captures task-to-node identities before quiescing the immutable
service ID. It then requires quiescent scheduler state and matching node-local
observations with no running containers for that service ID. Disappearing task
history alone proves neither presence nor absence. Missing node identity, an
unreachable required node or a replaced service retains protection and a pending
reservation. A matching scoped `skynet remove <service>` can retire that failed
operation through the existing ownership/removal checks before a fresh deployment;
do not delete its policy record or manually clear containment flags.

### Client access to protected providers

The same operation also reconciles the selected client's access to existing
providers. PostgreSQL clients use the existing `postgres.enable`, host/inventory
and port contract; its default is the controller's protected PostgreSQL
publication. Access-only inspection clients (such as Adminer) may declare
`postgres: {enable: false, client: true}` to contribute only their exact
protected provider caller identity without database preparation, credentials or
additional PostgreSQL privileges. Disabling `client`, removing the entire
`postgres` declaration, or changing its destination keeps a managed cleanup
plan on the next redeploy or removal, so previously owned caller entries are
withdrawn even for clients without their own publications. This applies to
ordinary container services placed on the controller; the controller-local
access-only reconciliation also runs when no firewall publication remains, and
changing a controller-local service's PostgreSQL destination still cleans up a
previously owned controller-local grant. Services outside the controller
boundary or using external PostgreSQL destinations do not acquire automatic
protected controller provider access under this contract; they retain their
explicit database lifecycle. Automatic withdrawal requires the service identity
to remain discoverable in the catalogue and on the controller through
deploy/update/recreate/remove; deleting the entire service entry or moving it
off the controller is an explicit lifecycle change, not an automatic withdrawal
path. Other integrations use the provider
publication's logical `callers` list, including `service:target` for split
targets. Only the selected client is added, even if the provider declares other
clients. The private controller PostgreSQL publication declares
`callers: postgres_clients` to use the same catalogue-derived database clients
(including access-only clients) and established controller and recovery
identities. No permission is inferred from a successful connection or from
application environment values.

Before application preparation can connect, the role prepares the client's
stable dedicated account, audits the existing provider policy and verifies the
provider's current runtime/image/publications. It contributes the exact client
binding under the existing writer lock. The provider is neither deployed nor
restarted. A missing provider, changed publication/placement or incompatible
installed identity fails before application mutation. A new Docker client stays
pending and denied until its current container identity resolves; pending access
is not successful access. Startup reconciliation precedes health checks, then
qualified handshakes require owned RETURN-counter increases.

Contribution ownership lives under the client's existing `managed_services`
record, alongside its publication ownership. Each affected host commits under
its own policy lock. Partial failures retain protection/contributions, report the
failed host, and record the completed contribution as failed for a guarded retry;
there is no cross-host snapshot rollback. Ordinary retries read the current union.
Dispatch owns provider-access cancellation from staging through the first runtime
adapter task, including secret lookup, environment resolution and context
validation. It records attempted and successfully staged hosts for the selected
token. A handled failure cancels only that token's reservations under each policy
lock; existing writers, staged protection and concurrent updates remain intact.
Cancellation is a metadata operation and does not require a provider to be
healthy. The adapter accepts cleanup responsibility in its first task, including
initialization failures before its own publication transaction. Only one boundary
owns cleanup at a time. Fixing a transient preflight error permits an ordinary
retry with a new token without removing the healthy application.

A cleanup failure is reported separately from the original error, naming the
host, service and retained token. Repair that host/write failure and retry the
existing `service_firewall_lifecycle` action with `phase: access_cancel`, the same
value-free operation plan/token and exact inventory host, then rerun skynet.
Cancellation rejects another token or changed provider declaration. Process kills
and other unhandled interruptions may still require this guarded recovery;
pending reservations are never presumed abandoned or replaced automatically.

On client removal, stopped-writer proof permits removal of only its contributed
caller entries and mechanical bindings. Pre-existing/shared permissions, accepted
operator and rollback bindings survive. A retained identity does not own every
endpoint permission: an obsolete client-contributed grant is withdrawn even when
that identity remains necessary for another provider. Explicit provider adoption
can transfer permission ownership. Withdrawal keeps its owned-port receipt until
rule application and audit succeed; a partial failure retains that receipt for a
scoped retry. Repeated completed withdrawals/removals make no further changes.
Provider maintenance preserves active client contributions. A worker endpoint retains its verified remote-source model;
a local account UID is never exported as a worker identity. Established
worker-local PostgreSQL/elsewhere contracts are left intact.

For example, add the usual PostgreSQL/Infisical declarations to a new application
with `postgres: {enable: true, databases: [example]}`. With the declared provider
already running and protected, `skynet deploy example` prepares its identity,
adds its provider access, prepares the database through the normal credential
contract, stages its own endpoints and starts/verifies the application.
`skynet recreate example` follows the same checks before stopping its old runtime.
`skynet remove example` proves writer/listener withdrawal and removes its owned
publications and contributed access. No provider deployment or policy JSON step
is required. Explicit destinations outside the protected controller boundary
retain their existing database preparation contract.

### Swarm failure containment

Replicated services retain selected-service scale-to-zero containment. Global
services cannot be scaled: the Docker adapter containment helper verifies the exact immutable service ID
and declared mode, adds a service-only constraint against a verified nonexistent
node ID, and polls both saved and newly observed tasks for terminal states.
Only after that proof does it remove the selected global service. Native configs,
networks, data and other services remain. The next ordinary deployment recreates
it from the canonical declaration. No node is drained and no daemon is stopped.

Containment failure is reported separately from the original deployment failure.
The operation reservation is released only after per-host writer absence is also
proved. A failed stop leaves protection and a failed-containment record. Once
manager containment and local absence are proved, a matching ordinary deployment
can retry. An inconclusive manager result requires scoped remove/recovery even
when local containers have exited. If the writer is
still present, use the supported scoped `skynet remove <service>` recovery before
`skynet deploy <service>`; removal preserves persistent application data. Do not
manually remove a reservation or restore an old policy snapshot. An unexpected
mode/identity is a failed guard, not permission to affect another service.

### Supported boundaries

- The mgt profile retains Ubuntu 26.04; workers retain Ubuntu 24.04/Plex and
  Unraid/storage. Both profiles also accept conventional Debian 12/13, Fedora 43–45 and Rocky
  10 under the RPM prerequisites below. Inventory controller/storage/Plex
  roles still determine placement; installing a runtime on another manager does
  not move applications or firewall ownership. One-service Docker standalone projects
  (exact project AND service) and Swarm stacks with private host-mode TCP
  publications, and rootful/rootless Podman on mgt use their existing adapters. Swarm supports one replica or one global task per declared host.
- Rootless caller rules use the dedicated account; bridged Docker/rootful Podman
  callers resolve current PID/namespace/bridge/IP/MAC/veth identities. They never
  authorise a shared subnet or root UID. Host-network/native operator callers
  still require their existing explicit, verified cgroup/socket contracts; new
  automatic host-network callers are rejected.
- Private UDP, duplicate publication aliases, Swarm private routing-mesh ingress, cross-worker application
  identities and automatic changes to shared Docker projects/stacks are rejected before
  mutation. Existing opaque NAT maps or port ranges cannot be classified automatically and require a reviewed port-ownership transition. A changed placement outside the current supported profile requires
  an explicit transition; no firewall backend or host networking is changed.
- Workers reuse the installed, verified exact mgt source set and existing startup
  mechanism. An unprovisioned worker, a verified source no longer assigned to mgt, an explicitly changed source set or an absent reconciler is a
  preflight failure: establish the source/persistence boundary before onboarding services. A source change needs its own reviewed transition; normal deploy does not assert new source verification. A namespace handshake plus an audited source
  guard proves access through the existing allow set; it does not identify a new
  translated source or set `sources_verified` automatically.
- The automatic path does not restore databases/files or reverse image upgrades.
  Genuine data migrations retain the existing reviewed paired-backup/ownership
  procedure and scoped recovery. Application acceptance remains a separate human
  observation.

### Fedora and Rocky prerequisites

Debian 12/13 also support both profiles with systemd, Python 3.10+ and the same
IPv4/IPv6 nf_tables tools and namespace utilities. Firewalld is optional there:
an absent service must have no orphaned native firewalld table. If firewalld is
installed, the coexistence checks below apply, including version 2.0+.
[Debian 13 provides firewalld 2.3](https://packages.debian.org/trixie/firewalld);
[Debian 12's stock 1.3 package](https://packages.debian.org/bookworm/firewalld)
does not satisfy that requirement and is rejected. No package is removed,
daemon disabled, alternative switched or supplemental repository enabled to
make Debian pass. Ubuntu's existing manager/worker boundaries remain unchanged.

RPM hosts require Linux, systemd, DNF/DNF5, an existing Python 3.10+ interpreter
and firewalld 2.0+. Manager hooks use the gathered interpreter; retained direct
check/observe/remove imports keep their existing default when facts are absent.
Atomic/OSTree and other derivatives are rejected. Rocky 9 remains unsupported:
[firewalld 1.x flushes all shared compatibility tables](https://github.com/firewalld/firewalld/blob/v1.3.4/src/firewall/core/fw.py#L863-L875),
whereas [2.0 skips that flush without Direct configuration](https://github.com/firewalld/firewalld/blob/v2.0.0/src/firewall/core/fw.py#L875-L909).
The role does not replace it or enable another repository. This is firewall
compatibility, not application migration acceptance.

The installed version is read with the non-mutating
[`firewall-offline-cmd --version`](https://firewalld.org/documentation/man-pages/firewall-offline-cmd.html),
which exits without activating or configuring the daemon; `firewalld --version`
is not a supported daemon option. When firewalld is active, its D-Bus version
must also be 2.0+ and its state must be `RUNNING`. Upgrading the installed package
does not replace an older running
daemon or prove reload safety. Arrange a separate maintenance transition for an
old or unready daemon; preflight does not restart it. An inactive daemon remains
inactive and does not require a D-Bus query.

Boot guards wait for an enabled `firewalld.service` to finish starting before
checking its D-Bus API. This is ordering only: it does not enable or start an
otherwise disabled native firewall. The manager's existing boot unit receives
only this additional dependency after its installed manifest hash is verified;
existing endpoint ordering and other unit contents are preserved. Worker units
carry the same ordering through their ordinary role-owned templates. Unreviewed
unit edits are rejected before the migration.
Rocky's packaged `Type=simple` unit can report active before registering D-Bus.
Live rule application retries registration and `RUNNING` within a 30-second
readiness budget, using two-second D-Bus query timeouts, then reads the
initialized native ruleset. Queries explicitly disable D-Bus
activation. Inspection and installation preflight still reject an unready daemon
immediately; missing/incompatible versions and failed initialization remain
failures, with no rules applied by that invocation.

Keep the distribution's `iptables-nft` compatibility tools, `nftables`, `iproute`
and `util-linux` namespace tools available; the role installs no dependencies and
never changes alternatives. Fedora's [package catalog](https://packages.fedoraproject.org/pkgs/iptables/iptables-nft/)
and Rocky's [BaseOS catalog](https://dl.rockylinux.org/pub/rocky/10/BaseOS/x86_64/os/Packages/i/)
still supply the compatibility package. IPv4/IPv6 command, save and restore tools
must all report `nf_tables`. Both families' restore tests must pass before either
family is applied, including the required kernel matches. A missing match needs
explicit maintenance of packages for the running kernel, not a backend switch.
Workers on this backend now inspect the native nftables snapshot before using
iptables-save, so audit/removal cannot initialise absent compatibility tables.
This read-only snapshot also requires `nft` on Ubuntu workers; Unraid retains its
existing legacy path.

Firewalld keeps its native nftables backend and all zones, policies, labels and
port restrictions. RPM preflight rejects active or configured flowtables, mixed compatibility
tools and nonempty runtime or permanent Direct configuration. Firewalld's
[Direct path uses xtables](https://firewalld.org/documentation/man-pages/firewalld.conf.html),
and its [reload implementation](https://github.com/firewalld/firewalld/blob/main/src/firewall/core/fw.py)
can flush shared compatibility tables when Direct configuration is present.
Resolve ownership and migrate that configuration in a separately reviewed change;
this role neither deletes another owner's rules nor disables firewalld. An
inactive daemon is inspected without activating it. Scoped removal remains
available independently of these activation checks.

An allow in this role cannot override a later firewalld deny. Existing base policy
must permit the exact intended path; `StrictForwardPorts`, SELinux enforcing and
firewalld permissions remain unchanged. Qualified caller handshakes and counters
must still succeed before application lifecycle completion. Native listener ACLs,
host-network principals remain unsupported as callers.

On Rocky, `ansible/znc-lan-firewall.yml` reconciles the base firewalld
allowance for the ZNC IRC listener. It uses the same trusted LAN source as
the ZNC catalogue. The service lifecycle manages the Traefik and Autobrr
caller identities and protects the listener on other network paths.

### Rootful Podman host listeners

Use `host_listeners` for a rootful `network_mode: host` Quadlet on a
firewalld host. Declare every TCP or UDP listener with its numeric `port`,
`protocol`, and explicit `sources` in CIDR notation. Omitted address
families have no remote allowance. Local loopback remains available.
This operates on host input and does not create Podman port publications
or establish a container caller identity.

`bind` can require exact local socket addresses. Use it when a service
shares a port with a different address, such as a Podman bridge resolver.
`virtual_ips` can redirect authorised IPv4 VIP traffic to the same port on
the receiving interface's primary address. Only list VIPs managed on that
host. The application's local bind must include that primary address.

Deployment installs a per-Quadlet firewalld policy before unit activation.
The unit verifies active protection and address availability at startup,
then checks that its processes own the declared listeners. Source-only ACL
changes can be applied live. Stop the Quadlet and verify its container is
absent before changing the bind addresses or VIPs, then deploy the new
configuration through the catalogue. Changes reload
firewalld and restore Netavark's runtime networks without restarting the
containers. A failed start leaves protection in place. Remove the service
through its catalogue lifecycle before dropping the declaration or changing
its port set. See the [firewalld rich rule documentation](https://firewalld.org/documentation/man-pages/firewalld.richlanguage.html)
and [Podman network reload documentation](https://docs.podman.io/en/stable/markdown/podman-network-reload.1.html).
Do not make concurrent external firewall changes during policy transitions.
Subsequent external Direct/backend/offload changes invalidate this prerequisite;
periodic reconciliation cannot make an unsafe external reload atomic.

Check mode validates metadata and plans policy without invoking runtime/kernel
or firewalld probes; it explicitly leaves those checks unverified. Repository
fixtures do not prove enforcement on a real RPM kernel. Before migrating services,
validate dual-stack caller/denial paths, enforcing SELinux, ordinary firewalld
reload, runtime restart, reboot persistence and a converged second run on an
isolated host. A default-deny base policy may require a separate, narrowly scoped
policy decision; do not add a broad allow to make this validation pass.

## Supported operator commands

Use the current reviewed playbook/config explicitly when working in a worktree.
Changing directory does not change the installed `skynet` default. The existing
commands and `MGT_FIREWALL_PLAYBOOK`/`WORKER_BACKEND_FIREWALL_PLAYBOOK`, `PLAYBOOK`,
`INVENTORY`, `ANSIBLE_CONFIG`, `MGT_FIREWALL_VARS_FILE`,
`WORKER_BACKEND_FIREWALL_VARS_FILE` and tooling overrides are preserved.

```bash
MGT_FIREWALL_VARS_FILE=/private/reviewed-policy-inputs.json skynet check mgt-firewall
MGT_FIREWALL_VARS_FILE=/private/reviewed-policy-inputs.json skynet run mgt-firewall observe
MGT_FIREWALL_VARS_FILE=/private/reviewed-policy-inputs.json skynet install mgt-firewall
MGT_FIREWALL_VARS_FILE=/private/reviewed-policy-inputs.json skynet run mgt-firewall check
skynet remove mgt-firewall
WORKER_BACKEND_FIREWALL_VARS_FILE=/private/reviewed-worker-inputs.json skynet check worker-backend-firewall
WORKER_BACKEND_FIREWALL_VARS_FILE=/private/reviewed-worker-inputs.json skynet install worker-backend-firewall
WORKER_BACKEND_FIREWALL_VARS_FILE=/private/reviewed-worker-inputs.json skynet run worker-backend-firewall check
skynet remove worker-backend-firewall
```

These are live operator operations, not offline validation commands. Normal role
commands accept private inputs through the environment overrides above, not
arbitrary `-e` arguments. `skynet check mgt-firewall` and
`skynet check worker-backend-firewall` select **Ansible check-mode installation
planning**, without policy writes or runtime discovery; they do not audit the
installed protection. `skynet run mgt-firewall check` and
`skynet run worker-backend-firewall check` perform the **read-only installed
policy/kernel/persistence audit**, without Ansible check mode or repairs.
Mgt observe resolves identity metadata without promoting confirmations.
Administrative install requires reviewed inputs and merges the current union; conflicting existing entries must be reconciled through their service lifecycle. Existing manual confirmations remain strict; remove touches owned chains/jumps/hooks only. Keep consistent
private rollback inputs.

Routine worker maintenance retains strict root ownership and POSIX permissions
on Ubuntu/Plex. Unraid's two fixed policy/helper files instead require the
root-owned VFAT block-device filesystem mounted at `/boot`, matching device
identities and non-symlink directories, with no shadow mounts on those paths.
Its synthetic mount-defined write bits are not independently configurable file
permissions. Other paths and files retain strict POSIX checks; no mount or file
permissions are changed by validation.

Detailed boundaries: [mgt](mgt-firewall.md), [workers](worker-backend-firewall.md).

## Manual workflows and compatibility

`ansible/tasks/` contains main-playbook host contracts/defaults, catalog selection,
preflight and runtime dispatch. Standalone manual lists live under
`ansible/operations/`, selected explicitly through `ansible/operations.yml`;
none run by default or with `--tags all`. See its [operation list](../ansible/operations/README.md).
`bootstrap.yml` remains independent provider recovery. Executable support tools
stay in `operator/`; neither directory is another deployment engine.

Compatibility remains intentionally narrow:

- `roles/mgt_firewall` and `roles/worker_backend_firewall` task entries forward
  to the canonical role for retained role/tasks_from imports. Old helper and
  template paths are relative symlinks to their canonical source for saved
  rollback/import callers; no second implementation is kept.
- The four old `tasks/` manual entry paths forward to `operations/` for retained
  task imports. Root `mgt-firewall.yml`/`worker-backend-firewall.yml` remain for
  already installed skynet wrappers. New calls use operations.yml.
- Installed `/etc/skynet-mgt-firewall`, worker `/etc/` or `/boot/config/` policy
  directories, `policy.py` destinations, chain/comment names, drop-ins and systemd
  units are unchanged. Reorganisation alone needs no reinstall or migration replay.
- Completed Swarm-only Loki ruler and Prometheus Alertmanager/HAProxy/Scraparr
  configuration-patching workflows are retired. Their old tags still fail
  explicitly; direct task imports and the old patch filters/reload handler are
  no longer supported. The existing private review archive under
  `/opt/ansible/migration/mgt-completed-20261019-kibomgve/firewall-layout.2e7sqdij`
  and all private rollback material remain untouched. No retained repository
  caller or rollback import depends on these retired implementations.

Saved self-contained installed helpers and accepted rollback snapshots remain
untouched. Very old external scripts that build helpers by concatenating raw
source instead of using the bundler may need review; path aliases preserve
imports, not an undocumented source-concatenation interface. No live cleanup is
implied. Docsible owns generated role READMEs; this guide is human-maintained.

Retired Docker role paths:

- `tasks/sub_tasks/loki_alertmanager_route.yml`
- `tasks/sub_tasks/prometheus_alertmanager_routes.yml` (also handled Scraparr)
- `tasks/sub_tasks/prometheus_haproxy_scrape.yml` and its
  `prometheus_haproxy_identity.yml` include
- `filter_plugins/docker_services_alertmanager_routes.py`
- `files/prometheus_scrape_restore.py`
- The sole obsolete Swarm Prometheus SIGHUP handler in `handlers/main.yml`

For supported changes, edit canonical templates under
`roles/service_common/templates/configs/` and use `skynet update prometheus` or
`skynet update loki` through the selected runtime adapter. Preserve both HAProxy
scrape instances and their labels. The shared scrape fragments and normal
Docker/Swarm deployment remain supported; there is no separate live-file
patch/reload operation. Recovery uses the matching retained batch backup and
scoped rollback, not these removed configuration-patching tasks.
