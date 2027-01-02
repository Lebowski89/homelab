# Skynet cheat sheet

Run Skynet from your configured workstation. Services use the Docker, Podman or native
runtime declared in `ansible/group_vars/all/services/`.

## Find a command or target

```bash
skynet help       # Syntax, aliases and environment overrides
skynet tags       # Available Ansible tags
skynet targets    # Supported role/action targets
```

## Services

| Command | Use |
| --- | --- |
| `skynet check <service>` | Preview deployment changes with check mode and diff |
| `skynet deploy <service>` | Deploy the declared configuration |
| `skynet update <service>` | Apply the service's update operation |
| `skynet recreate <service>` | Run its recreate operation |
| `skynet remove <service>` | Run its removal operation |
| `skynet drift <service>` | Run its drift checks |

Native names: `alloy-native`, `node-exporter`, `keepalived`, `technitium-native`.
They use the same five lifecycle commands; recreate restarts, and remove retains
data/install artifacts. See [native services](../ansible/native-services.md) for
update policies, resolver recovery and the protected-native endpoint limitation.
Image drift is a container operation.

Pass multiple service tags, or use `all` for the catalog services in scope.
Rootless services with manual-start policy require an exact name for
operations that can start them.

```bash
skynet check grafana prometheus
skynet update all
```

Check mode is a preview, not proof that deployment will succeed. Ordinary
service lifecycle commands also manage the service's declared firewall
protection; use [firewall operations](../service-firewall.md) for policy-only work.

## Limit to a host or group

Put `limit <host-or-group>` before the command:

```bash
skynet limit mgt check homepage
skynet limit unraid update radarr
```

Bulk selection respects the limit for catalogue dispatch. The limit does not
change the canonical controller or existing task delegation. Include the
controller when selecting Docker services.

## Roles and host configuration

Use `skynet targets` to find supported targets and actions:

```bash
skynet check <target> [action]
skynet run <target> [action]
skynet limit pve1 run opentofu pve-user
skynet limit <host> run system packages
skynet limit <host> run system updates
skynet limit <host> run system sysctl
skynet limit <host> run system limits
skynet limit plex run system plex-media
```

The default action is `deploy`. Only actions listed by the wrapper are supported.
System baseline runs do not upgrade or remove packages; `system updates` is
explicit maintenance. See [system baseline and static bootstrap](../system-baseline.md)
for supported platforms, feature flags and operation without NetBox.
The old Ubuntu network/netplan commands are retired. Explicit NIC workarounds
use `skynet limit <host> run system nic`; see the guide before selecting ports.

## Bootstrap and recovery

```bash
skynet run workstation credentials  # Set up missing local credential files
skynet run netbox deploy             # Deploy using static bootstrap inventory
skynet run netbox recreate           # Recreate using static bootstrap inventory
skynet limit pve1 bootstrap tailscale
```

NetBox operations use the static retained-controller inventory
`ansible/inventory/netbox-bootstrap.yml` and the existing encrypted NetBox Vault
file without requiring its API. See
[workstation setup](workstation-setup.md#deploy-or-recover-netbox) for prerequisites.

Tailscale bootstrap uses the selected guest mapping in `ansible/host_vars/pve1.yml`.
It does not support check mode.
For a fresh VM, inspect `sudo cloud-init status --long` through the Proxmox console
and allow first-boot setup to finish. A running VM alone does not establish SSH
readiness. SSH transport uses the workstation's identities, strict host-key
checking and passwordless `sudo -n` for the configured guest user. An installation
probe failure reports the transport exit status and error before any Tailscale
authentication; use that error to distinguish readiness, trust, key and sudo issues.

Fedora's CA prerequisite check uses its extracted PEM trust bundle, retaining
curl's default TLS verification. Fedora 44 removed the legacy CA-bundle aliases;
see [Fedora's trust-store change](https://fedoraproject.org/wiki/Changes/droppingOfCertPemFile).
The bootstrap does not recreate those aliases or bypass certificate verification.

## Troubleshooting and local checks

| Command | Use |
| --- | --- |
| `skynet versions` | Show active paths, log location and tool versions |
| `skynet doctor` | Check operator setup and inventory access |
| `skynet doctor --ping` | Also test the configured ping target |
| `skynet inventory` | Show the inventory graph |
| `skynet syntax` | Check playbook syntax |
| `skynet lint` | Run repository linting |
| `skynet ci` | Run lint, configured pytest suite and doctor checks |

For test selection and costs, see [testing](../testing.md).

## Raw Ansible arguments and overrides

```bash
skynet raw --check --diff --tags <tag> -e @/path/to/private-inputs.yml
```

Use `VAULT_PASS_FILE` and `BECOME_PASS_FILE` to override credential-file paths.
Use `PLAYBOOK`, `INVENTORY` and `ANSIBLE_CONFIG` to override execution settings.
See `skynet help` for the complete list; `skynet versions` shows the active paths.

For adding or changing services, see [service definitions](../service-definition-style.md).
