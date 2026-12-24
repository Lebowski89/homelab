# SELinux and application bind mounts

Storage labeling is explicit per canonical bind mount. Existing declarations
retain their labels and rendering when `selinux` is omitted. UID/GID ownership,
read-only access, rootless user namespaces and subordinate-ID allocations keep
their existing contracts. This feature does not disable SELinux, grant runtime
capabilities or change firewall policy.

```yaml
volumes:
  config:
    type: bind
    source: "{{ container_host_appdata_root }}/example"
    target: /config
    read_only: false
    selinux: shared
```

| `selinux` | Podman | Docker Compose (standalone) | Docker Swarm |
| --- | --- | --- | --- |
| `preserve` (default) | Leave the source's existing labels unchanged. | Leave the source's existing labels unchanged. | Leave operator-managed host labels unchanged. |
| `shared` | Use runtime `:z` sharing. On hosts that explicitly opt into `podman_services_persist_shared_selinux`, also persist `container_file_t:s0` on owned host paths and restore their policy labels. | Use runtime `:z` sharing only. | Persist `container_file_t:s0` on the declared host path and restore its policy labels. |
| `private` | Use runtime `:Z` relabeling for one container. | Use runtime `:Z` relabeling for one container. | Rejected: Swarm cannot apply private bind-mount relabeling. |

The behavior follows [Podman's volume labeling](https://docs.podman.io/en/latest/markdown/podman-run.1.html)
and [Docker's bind-mount restrictions](https://docs.docker.com/engine/storage/bind-mounts/#configure-the-selinux-label).
Shared labels permit sharing across containers; use them only for intended
shared access. Private sources must be exclusive to that container. Conflicting
private policies on overlapping mounts within a service fail validation. Paths
shared by independent services require a consistent explicit shared/preserved
policy; no service may privately relabel another service's data.

Automatic relabeling requires a matching owned `paths` entry or a managed
copy/template destination. Sources must be strictly below the target host's
existing inventory-derived application/data roots. Broad roots, system/runtime
paths, symlink sources, paths escaping their approved roots and special files
are rejected. Parent symlinks are resolved and checked against the resolved
inventory root. Existing read-only mount flags are preserved.

Choose `preserve` for externally managed storage, host sockets, system mounts,
shared data roots and filesystem-specific policies such as NFS. Arrange and
verify their access policy explicitly before migration. Declaring `preserve`
does not verify that the existing policy permits container access.

For Swarm and for opted-in Podman hosts
(`podman_services_persist_shared_selinux: true`, currently Rocky only), the
selected runtime adapter requests generic filesystem contexts from
`service_common` on every declared filesystem host, after publication protection
is staged. Podman performs read-only scope and symlink containment validation
before filesystem preparation, then applies policy and restores labels after
filesystem preparation; account-only preparation skips both. Only Fedora/Rocky
with known enabled SELinux state installs the RPM policy tools, updates the
exact `sefcontext` mapping and restores the owned path. First deployment creates
an absent owned bind source during filesystem preparation and then reconciles
its labels before the container starts; later runs also reconcile newly created
files. Restoration does not cross nested filesystems.
Podman hosts that do not opt in, including the existing Fedora Plex paths,
retain runtime-only `:z`/`:Z` relabeling and are not persistently relabeled.
Docker Compose standalone uses runtime `:z`/`:Z` only.

Policy mappings and labels are retained on application removal with the
persistent data; retiring them requires an explicit storage maintenance
decision. Before changing an owned bind from `shared` to `private`, retire only
its exact persistent mapping, confirm it is gone, and then deploy the exclusive
container so runtime `:Z` relabels it:

```bash
sudo semanage fcontext -d '/opt/appdata/example(/.*)?'
sudo semanage fcontext -l -C
```

The role fails closed if a persistent local context still covers a `private`
source or an existing local policy store cannot be inspected as a regular file,
because stale `container_file_t:s0` rules would compete with the container's
exclusive MCS categories. Never remove mappings owned by another service,
shared storage, or system policy while retiring one managed path.
Podman `private` binds and mixed shared/private declarations retain runtime-only
relabeling because a single host context cannot encode each container's
exclusive MCS categories. Shared media/NFS and externally managed roots remain
`preserve`.

Temporary preparation containers inherit shared labeling from their current
service's bind declarations. Private binds are rejected for shared preparation:
a temporary container must not steal the permanent container's private label.
No raw relabel/chown mount options are accepted in preparation requests.

Check mode validates scope and reports deferred policy work. It does not install
tools, write policy mappings, relabel paths or run containers. Missing paths and
unavailable SELinux bindings are reported without claiming label verification;
normal execution requires a known SELinux state. Disabled SELinux is preserved.

Wallos declares private labels for its exclusive database and uploaded-logo
directories. Its isolated rootless Rocky validation uses the catalog image,
user namespace and mounts, with a separate account/storage root and a loopback
listener; it does not move the production application or validate Traefik access.
Other applications retain their existing policies until their individual storage
review. Validate actual file access, persistence and second-run convergence on an
isolated enforcing host before moving each service. Firewall and shared-network
DNS policy remain separate acceptance requirements.
