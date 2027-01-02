# Fedora media server provisioning and recovery

Use conventional, headless Fedora Server with SELinux enforcing and
firewalld active. The N100 cutover used Fedora 45. Future media hosts
use the same supported Podman and DNF5 capabilities and their own
verified device paths. The [N100 cutover record](plex-fedora-cutover.md)
contains the original backup receipts and acceptance history.

## Base provisioning

1. Install Fedora Server using UEFI and the planned XFS layout. Set up
   the static NetworkManager connection and authorised management account
   at the console. Use the independent resolver while the host's VIP is
   offline. For the current N100 use `plex`, `192.168.80.59/24`,
   gateway `192.168.80.1` and resolver `192.168.80.53`.
2. Verify the SSH host-key fingerprint from the console before updating
   trust on the workstation. Use the LAN address to bootstrap until
   Tailscale is restored. Remove any temporary LAN inventory override
   once strict SSH through the normal NetBox Tailscale address works.
3. Use the NetBox OpenTofu root and its authoritative state on Blacktop.
   Preserve the device, primary IP, SSH fields, service account IDs,
   storage roots and VRRP priorities. The Plex declaration uses the
   `fedora-server-45` platform and Podman, DNS and monitoring tags.
   For the existing platform, inspect it in NetBox and import its
   numeric ID into `netbox_platform.this["fedora-server-45"]` if the
   object already exists and is absent from state. Back up state first.
   Review the refreshed plan before applying. A fresh NetBox can create
   the platform directly. The managed Plex device keeps its resource
   address. The [pinned provider](https://registry.terraform.io/providers/e-breuninger/netbox/5.8.0/docs/resources/platform)
   documents platform imports.
4. Verify the export and record its numeric server address and path as
   `plex_media_nfs_export` in the media host's managed variables. Record
   the render device as `plex_render_device` after checking its PCI mapping
   in `/dev/dri/by-path`. N100 currently uses the accepted Rocky export
   `192.168.80.46:/mnt/matrix/data/media` and `/dev/dri/renderD128`.
   The NFS client, filesystem guard and Quadlet use the same export.
   Keep it read-only. Recover a timed-out mount using the exact-source
   [retry procedure](plex-fedora-cutover.md#recover-plex-after-an-nfs-timeout-at-boot).
5. On the configured workstation, check that the host selection resolves
   to the new media host. Run the normal package, resolver, Podman and mount
   tasks. `system_plex_media` only applies on the selected Plex inventory
   host with a declared export. The standalone `ansible/plex-media.yml`
   uses the same tasks.

   ```bash
   export ANSIBLE_CONFIG="$PWD/ansible/ansible.cfg"
   ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
     --tags system_packages,system_resolved,podman_install,system_plex_media \
     --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
     --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
   ```

The Fedora DNS host runs systemd-resolved without its port-53 stub.
Technitium binds explicit addresses so the Podman bridge resolvers can
continue using port 53. Restore `/var/lib/tailscale` while tailscaled
is stopped and the old identity is offline, then restore the Fedora
SELinux labels and run `sudo systemctl enable --now tailscaled`.
A new host can enrol its own Tailscale identity instead. No installation
step needs an external GPU driver package on the accepted N100. Verify
the actual kernel driver and render node for each host.

## Restore state and deploy

Keep the old writers off. Restore only the selected appdata and native
state from a verified backup. Preserve numeric ownership, modes, ACLs
and useful xattrs. Restore archived secrets and certificate keys through
private recovery storage. Reapply the managed SELinux behaviour for this
host rather than copying stale private labels. Do not overlay an old
`/etc` or restore a former container runtime's units.

- Restore Technitium's `/opt/technitium-recovery`, including the cluster
  identity and certificates. Confirm TCP/UDP 53 binds on the host's LAN
  address and loopback, the protected HTTPS and admin listeners, and
  inactive DHCP scopes before deployment. Older archives with wildcard
  listeners require the isolated preparation recorded in the cutover
  runbook. Deploy the secondary and verify direct DNS and cluster trust,
  then deploy Keepalived after verifying the VIP has a single owner.
  Keep .53 and dns03 available during this work.
- Restore Plex's complete `/opt/plex` tree and verify the exact mounted
  export plus a readable real library file before deployment. The
  Quadlet guards every start. Check the original server identity, RAM
  transcode path and hardware decoding and encoding after a rebuild.
- Restore Kometa and ImageMaid before starting their jobs. Their
  templates generate the Plex LAN URL for new files and preserve
  restored custom files. For old Swarm backups, change only obsolete
  `http://plex:32400` references to the managed Plex LAN address.
  ImageMaid shares the scoped Plex subtree in the common SELinux label.
  Preserve and verify Kometa's `keep-id` storage mapping. A new or changed
  existing-data mapping requires the
  [first-start ownership acknowledgement](podman-services.md) after
  verification. Ordinary maintenance uses the installed ownership proof.
- Deploy the private media HAProxy Quadlet and the native Alloy and Node
  Exporter entries. HAProxy's template recreates its Patroni backend
  settings. Alloy restores native positions from `/var/lib/alloy`
  when the file identities still match and reads the journal and scoped
  application log paths. Retain old Docker checkpoints separately.
  Node Exporter manages the exact IPv4 Prometheus source allowance on
  Fedora. If that source moves, reconcile its old rich rule when
  changing monitoring ownership.
- Keep Tautulli disabled. Retain its complete archive and SQLite history
  separately from the active Fedora trees until its protected route is
  ready.

Use exact selectors with the normal Skynet lifecycle. The examples include
Rocky as the active controller; Podman catalogue selection can also run with only
the dispatch host in the limit while retaining controller-side delegation.

```bash
skynet limit rocky,plex deploy technitium-secondary
skynet limit plex deploy keepalived  # after direct DNS and trust checks
skynet limit rocky,plex deploy plex_server
skynet limit rocky,plex deploy kometa imagemaid  # after restore and permission checks
skynet limit rocky,plex deploy haproxy-media
skynet limit plex deploy alloy-native
skynet limit plex deploy node-exporter
```

For existing services, use `check`, `update`, `recreate` or `remove`
with those same selectors. Recreate and remove intentionally interrupt
the selected workload. Keepalived's native role now owns the exact
recorded VRRP rules. The N100's original six runtime and permanent entries for
dns03, the former source mgt and Rocky were enrolled using the original
deployment receipt; the retired source entries are preserved only as history.

## Independent backups and restore checks

The verified N100 stopped-state archive is on Blacktop and Unraid.
Keep the private archive key, ciphertext digests and receipts
independently accessible. The migration archive includes the complete
Tautulli history and pre-Fedora state. It does not cover newer Fedora
changes. The [Restic application-state backup guide](application-state-backups.md)
describes the recurring capture, protected copy and isolated restore.
Keep the stopped-state archives until the recurring stream has passed its
initial recovery checks.

Use the existing encrypted archive and second-copy procedure for a new
coordinated stopped-state recovery point. Coordinate a maintenance window before capturing
the writable trees. Pause both Plex integrations, stop the selected
writers, and verify the fallback DNS path before quiescing Technitium.
Keep writers stopped through capture. Record `/opt/plex`,
`/opt/kometa`, `/opt/imagemaid`, `/opt/technitium-recovery`,
`/opt/haproxy`, `/etc/keepalived`, `/etc/alloy`, `/var/lib/alloy`,
`/var/lib/tailscale`, and the relevant NetworkManager, systemd-resolved,
firewalld, SSH and scheduled-job configuration. Carry forward the
verified Tautulli archive and verify that it remains independently
available. The NFS media tree is outside this application archive.

On Blacktop, use a new mode-0700 backup directory and the independent
encryption key. Stream the approved path manifest through trusted SSH
and GNU tar with `--numeric-owner --acls --xattrs --selinux --sparse`.
Use GPG symmetric encryption as in the migration. Any tar or encryption
error invalidates the copy. Verify the ciphertext digest and a complete
decrypted tar read on Blacktop and again after copying to a newly named
private Unraid directory. Stage restores in private scratch storage.
Verify files, ownership and ACL/xattr metadata, and run SQLite
`PRAGMA integrity_check` on the extracted Plex library and blobs and
the retained Tautulli database before accepting the recovery point.
The [stopped-state backup procedure](plex-fedora-cutover.md#final-application-state-backups-and-shutdown)
includes the source verification and independent readback requirements.

For a staged restore, set `archive` to the selected encrypted file and
`verified_sha256` to its ciphertext checksum from the private receipt.
Keep scratch storage off the live application paths. Use the independent
GPG key or passphrase.

```bash
set -euo pipefail
: "${archive:?select the encrypted application archive}"
: "${verified_sha256:?use the ciphertext checksum from the verified receipt}"
printf '%s  %s\n' "$verified_sha256" "$archive" | sha256sum --check
scratch=$(mktemp -d)
gpg --decrypt "$archive" | sudo tar --extract --file=- \
  --directory="$scratch" --numeric-owner --same-owner --same-permissions \
  --acls --xattrs --selinux
```

Before restoring over any newer state, preserve it separately. Restore
only the needed paths and use inventory and the catalogue to regenerate
units and managed settings. Run the targeted DNS, Plex, monitoring and
integration checks for the state actually restored.
