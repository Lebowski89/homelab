# NetBox Dynamic Inventory

This homelab uses NetBox as the infrastructure source of truth for Ansible inventory.

NetBox itself is the bootstrap exception: `skynet run netbox deploy` and
`skynet run netbox recreate` use static SSH inventory targeting the retained
controller host (Rocky), including when its API is unavailable. See the
[bootstrap commands](../cheat_sheets/workstation-setup.md#deploy-or-recover-netbox).

Traditional Ansible inventory management via `hosts.ini` has been replaced with a dynamic inventory powered by the `netbox.netbox.nb_inventory` plugin.

---

## Why NetBox?

Using NetBox eliminates duplicated infrastructure data across:

- `hosts.ini`
- `group_vars`
- Terraform/OpenTofu
- DNS records
- documentation

Instead, inventory metadata is centrally managed and dynamically exposed to Ansible.

# Migration steps - `hosts.ini` to NetBox

Here are the actual steps I took to replace my `hosts.ini` driven inventory with NetBox.

---

## Inventory groups to NetBox tags

Most former `hosts.ini` groups were replaced with NetBox tags.

Tags are created in NetBox under:

```text
Customization → Tags
```

Child groups from `hosts.ini` were replaced with broader parent-style tags. For example, instead of recreating this directly:

```ini
[swarm:children]
swarm_managers
swarm_workers
```

I created a broad `swarm` tag and also kept the more specific `swarm_manager` and `swarm_worker` tags.

---

## Original `hosts.ini` (historical)

The following excerpt records the original source layout. The retired `mgt`
and `unraid` entries are retained NetBox records only and have no active
service tags.

```ini
[skynet]
mgt ansible_connection=local ansible_user= ansible_python_interpreter=
unraid ansible_host= ansible_user=
plex ansible_host= ansible_user=
pve1 ansible_host= ansible_user=
pg95 ansible_host= ansible_user=
pg96 ansible_host= ansible_user=
pg97 ansible_host= ansible_user=

[opentofu_pve_user]
pve1

[opentofu_managed]
pg95
pg96
pg97

[opentofu:children]
opentofu_pve_user

[service_controller]
mgt

[docker_install]
mgt
plex

[swarm_managers]
mgt

[swarm_workers]
unraid
plex

[swarm:children]
swarm_managers
swarm_workers

[docker:children]
docker_install
swarm_managers
swarm_workers

[postgres]
pg95
pg96
pg97

[haproxy]
mgt
plex
unraid
```

---

## NetBox tags

The replacement NetBox tags are:

- `skynet`
- `workstation`
- `service_controller`
- `docker`
- `docker_install`
- `swarm`
- `swarm_manager`
- `swarm_worker`
- `haproxy`
- `postgres`
- `opentofu`
- `opentofu_managed`
- `opentofu_pve_user`

These tags are assigned to the relevant hosts/devices within NetBox.

---

## Tags to Ansible groups

The NetBox inventory plugin creates Ansible groups from NetBox tags by prefixing them with `tags_`.

| NetBox tag | Ansible group |
|---|---|
| `skynet` | `tags_skynet` |
| `workstation` | `tags_workstation` |
| `service_controller` | `tags_service_controller` |
| `docker` | `tags_docker` |
| `docker_install` | `tags_docker_install` |
| `swarm` | `tags_swarm` |
| `swarm_manager` | `tags_swarm_manager` |
| `swarm_worker` | `tags_swarm_worker` |
| `haproxy` | `tags_haproxy` |
| `postgres` | `tags_postgres` |
| `opentofu` | `tags_opentofu` |
| `opentofu_managed` | `tags_opentofu_managed` |
| `opentofu_pve_user` | `tags_opentofu_pve_user` |

---

## Pointing playbooks and tasks to new NetBox tags

The main playbook changed from:

```yaml
hosts: skynet
```

to:

```yaml
hosts: tags_skynet
```

Host group conditionals changed from static inventory group lookups:

```yaml
inventory_hostname in groups['docker']
```

to checking the current host's dynamic group membership:

```yaml
"'tags_docker' in group_names"
```

`group_names` is an Ansible magic variable. It contains the list of groups the current host belongs to during play execution.

For example, a Postgres host may have:

```yaml
group_names:
  - device_roles_server
  - tags_opentofu
  - tags_opentofu_managed
  - tags_postgres
  - tags_skynet
```

Direct group lookups still work, but the group name now includes the `tags_` prefix.

For example, this old lookup:

```yaml
"http://{{ hostvars[groups['postgres'][0]].local_ip }}:{{ postgres_patroni_restapi_port }}/cluster"
```

became:

```yaml
"http://{{ hostvars[groups['tags_postgres'][0]].local_ip }}:{{ postgres_patroni_restapi_port }}/cluster"
```

For the most part, the migration was about replacing old static group names with the new NetBox-generated `tags_*` group names.

---

## NetBox inventory file

The real `netbox.yml` file is not committed because it contains my private NetBox endpoint and API token.

Instead, the repo includes:

```text
netbox.yml.sample
```

To use the repo, copy the sample:

```bash
cp netbox.yml.sample netbox.yml
```

Then update the real local file:

```yaml
api_endpoint: https://your-netbox-url.example.com
token: your-netbox-api-token
```

The real `netbox.yml` is ignored by Git.

The inventory enables Config Context retrieval and composes the global
`services` context into the canonical application topology interface:

- `services_public_zone`
- `services_internal_zone`
- `services_lan_cidr`
- `services_private_https_port`

The public zone is retained for the externally hosted Hugo site. Homelab
application routes consume the internal zone and private HTTPS port. The raw
`config_context` shape is an inventory-plugin detail and must not be used by
roles or templates. The internal and public zones are independent values, and
Infisical is reserved for secret material rather than DNS topology.

The primary LAN CIDR follows the same global topology path. Its actual value is
set only in the uncommitted `terraform/netbox/private.auto.tfvars`, published as
`services.lan_cidr` by the NetBox `services` Config Context, and composed into
Ansible inventory as `services_lan_cidr`. Service definitions and templates
must consume this variable rather than hard-code the LAN CIDR. It is global
topology and is not a device custom field.

---

## Required NetBox custom fields

The following custom fields are expected on NetBox devices:

| Name | Type | Purpose |
|---|---|---|
| `tailscale_ip` | Text | Primary Ansible connection address |
| `ansible_user` | Text | SSH username |
| `ssh_port` | Text | SSH port |
| `container_host_puid` | Text | Runtime-neutral default container process UID |
| `container_host_pgid` | Text | Runtime-neutral default container process GID |
| `container_host_appdata_root` | Text | Absolute root for persistent application configuration |
| `container_host_data_root` | Text | Absolute root for shared or bulk service data |

These are used by the dynamic inventory `compose` block to build standard Ansible connection variables:

```yaml
compose:
  ansible_host: custom_fields['tailscale_ip'] | default(primary_ip4.address | regex_replace('/.*', ''), true)
  ansible_user: custom_fields['ansible_user'] | default('rocky', true)
  ansible_port: custom_fields['ssh_port'] | default('22', true)
```

The OpenTofu module under `terraform/netbox` owns these custom-field definitions and their per-host values. NetBox is the source of truth, and the dynamic inventory is the consumer. The canonical fields preserve the former working Text representation under runtime-neutral names and may remain empty for devices where a default does not apply.

The runtime-neutral migration is complete: inventory reads the four canonical custom fields directly, and the superseded Docker-named fields are no longer defined or exported. Runtime selection remains in service definitions, and service-specific storage remains application configuration.

## Workstation addressing

Workstations retain their static LAN IPv4 address as the NetBox management
interface and primary IPv4. The inventory exposes that primary address as
`local_ip` for LAN-aware configuration:

```text
Static LAN IPv4 → NetBox primary IPv4 → local_ip
```

The workstation's Tailscale IPv4 remains in the `tailscale_ip` device custom
field. The existing inventory composition prefers it for `ansible_host`:

```text
Tailscale IPv4 → custom_fields.tailscale_ip → ansible_host
```

This keeps LAN-aware configuration anchored to a stable local address while
the execution workstation uses Tailscale for SSH, including when a workstation is
away from the home LAN. `blacktop` is tagged with `skynet`, `workstation`,
`podman`, and `podman_install`, so it appears naturally in the corresponding
`tags_*` groups and its `device_roles_workstation` group without
workstation-specific inventory code.

The singleton `service_controller` tag identifies the application host.
Workstations keep the `workstation` tag; neither tag forces local transport.
See [workstation setup](../cheat_sheets/workstation-setup.md) for local bootstrap.

---

## Updating Skynet to use NetBox

The Skynet wrapper script was updated to use the NetBox inventory file by default.

The default is:

```bash
INVENTORY="${INVENTORY:-$REPO_ROOT/ansible/netbox.yml}"
```

The wrapper also gained an inventory helper command:

```bash
skynet inventory
```

and:

```bash
skynet inventory --list
```

This makes it easier to inspect the generated NetBox inventory without manually calling `ansible-inventory`.

---

## Validating the migration

After the dynamic inventory was configured, I validated it with:

```bash
ansible-inventory -i netbox.yml --graph
```

Then tested connectivity:

```bash
ansible tags_skynet -i netbox.yml -m ping
```

And checked the Skynet wrapper:

```bash
skynet doctor --ping
```

Useful additional checks:

```bash
ansible tags_postgres -i netbox.yml -m debug -a "var=group_names"
ansible tags_swarm -i netbox.yml -m debug -a "var=group_names"
ansible tags_service_controller -i netbox.yml -m debug -a "var=ansible_connection"
```

---

## Removing `hosts.ini`

After the dynamic inventory was tested successfully, `hosts.ini` was no longer required for normal operation.

It can be removed or kept only as a temporary fallback during the migration.

NetBox is now the source of truth for:

- Host inventory
- Host grouping
- Tailscale IP addresses
- SSH users
- Infrastructure metadata
- Role/group membership
