# N100 Fedora Server handover

Use conventional Fedora Server 45 on the physical N100. Use conventional
Fedora Server on the replacement Ryzen 5600 and Arc B570 host as well.
The consolidated [Rocky VM9100 cutover](rocky-storage-cutover.md) and the
independent PostgreSQL nodes keep their existing platform decisions.

## Before the installation window

The N100 is still running Ubuntu on the 512 GB SSD with serial
`MP28B87215118`, WWN `0x53a5a27872092f0f` and root partition
`/dev/sda2`. The operator selected reuse of this SSD after a verified
offline image. The verified Unraid backup path currently resolves to the
`skynet/skynetz1` ZFS dataset and has about 4.41 TB available. Use a new
private migration directory there with capacity for the full
512,110,190,592 bytes plus verification workspace. Protect this image
through the later Unraid cutover.

An encrypted N100 seed on Blacktop contains 58,648 files, including the
Plex and Tautulli SQLite snapshots, appdata, Alloy state, Technitium and
Keepalived state, network and SSH configuration and Tailscale state.
It was read back successfully after encryption. Encrypted sidecar
archives contain the actual rendered HAProxy and Alloy configurations,
separately verified from their running tasks. Preserve the private
receipts and recovery key independently of the N100. Refresh it with
writers stopped. The complete disk image and the final stopped archives
are separate acceptance gates.

| Current workload | State and activation gate |
| --- | --- |
| Plex 1.43.5 | Preserve the exact digest, `/opt/plex`, SQLite library and blobs, preferences, registration, metadata, nine port mappings and media directories. Record the actual Intel render node after boot. |
| Kometa 2.5.4 and ImageMaid 1.2.2 | Preserve pinned images, config and schedules. ImageMaid legitimately writes a subtree of Plex state. Bind only that subtree and prove its effective UID access before activation. |
| Tautulli 2.18.2 | Preserve the complete config and SQLite history. Activate on Fedora after caller-specific cross-host access is accepted. A temporary outage requires the operator decision below. |
| Worker Alloy 1.19.2 | Retain the encrypted `alloy-state` archive. Native Alloy reads native and Podman journals, the active media app log files and the existing Technitium operational log directory. |
| Worker HAProxy 3.4-alpine | Retain the running image digest and managed Patroni primary checks in the dedicated `haproxy:media` Quadlet. Verify legacy consumers before removing the old listener. |
| Technitium 15.6.2 and Keepalived | Preserve the active recovery config, certificates, cluster identity, records and VIP settings. Keep the stopped legacy definition as recovery metadata. |
| Native node and host services | Keep Node Exporter, Tailscale, trusted SSH, and required schedules. Inventory timers and retain only the relevant Fedora equivalents. |

DNS VIP .53 is on mgt and .54 is on the N100. An isolated libc client
timed out against a silent first resolver, then resolved internal and
external names through .53. The .53 VIP and independent dns03
(`192.168.80.81`) passed TCP and UDP queries with DNSSEC validation.
All three Technitium members held serial 103 for the application zone;
Plex and mgt had the same served records apart from an SOA
serial-generation option. The Plex heartbeat still reports certificate
name and chain errors, although an explicit DANE-EE probe validated the
primary certificate from Plex using matching TLSA data. Keep .53 and
dns03 healthy before withdrawing .54, and prove representative clients
can use the remaining resolver. Preserve mgt as the observed zone
primary and avoid overwriting records or rebuilding the cluster to fix a
heartbeat. Restore .54 only after the new instance passes direct DNS and
VIP acceptance.

The pinned heartbeat client uses the member addresses saved in cluster
state and resolves TLSA with DNSSEC and its local authoritative trust
anchors. Before restoring .54, compare the recorded address list and the
local trust chain for the primary, including which address and family
serve its cluster listener. An external DANE test with a supplied TLSA
record tests the certificate match and leaves those heartbeat inputs
unverified. Keep the existing certificates and records while establishing
which input fails.
[Technitium 15.6.2 internal cluster DNS client](https://github.com/TechnitiumSoftware/DnsServer/blob/v15.6.2/DnsServerCore/Cluster/InternalDnsClient.cs)

## Final backup and disk image

1. Record the exact declarations and image IDs, Swarm replicas, scheduled
   jobs, mount/export options, ports and network identity in the private
   receipt. Capture the HAProxy and Alloy rendered configurations as
   well as their deployment metadata. Confirm the independent backup
   destination and trusted network access from the rescue environment.
2. Quiesce Kometa and ImageMaid, then stop the other application writers
   and their timers. Preserve the existing start intent and verify the
   old writers are absent. Stream final application backups off the host,
   including numeric owners, mode bits, ACLs, extended attributes, sparse
   files, symlinks and the actual volume data. Capture dotenv files,
   access material and certificates only in encrypted recovery archives.
3. At the approved outage, confirm .53 and dns03 again. Withdraw .54
   from its incumbent and shut the N100 down. Boot the trusted live USB
   and complete the capture below. The live session may use DHCP and
   must leave .54 unassigned.
4. Install Fedora only after the final application and offline disk
   receipts pass. If a gate fails before installation, boot the original
   disk and restore the recorded service and DNS intent.

### Read-only full disk capture

Use two verified x86_64 USB images. The
[Fedora Workstation Live image](https://fedoraproject.org/workstation/download/)
provides a live imaging session. The Fedora Server 45 DVD provides the
installer. In the live session select **Try Fedora** and leave the
Ubuntu volumes unmounted. Establish wired LAN access and temporarily
allow Blacktop's SSH public key for the live account. Install
`openssh-server` from signed Fedora packages in the live environment
if necessary. Start `sshd` and allow SSH only from the intended
management path. Read the live SSH host fingerprint locally using
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. Pin that key in a
separate Blacktop known-hosts file after comparing fingerprints.

From the live console, run these checks. The source must show
`512GB SSD`, serial `MP28B87215118`, WWN `0x53a5a27872092f0f`, and
**512,110,190,592 bytes**. Verify that the disk and every child partition
have empty mountpoints and none is active swap.

```bash
source_disk=/dev/disk/by-id/wwn-0x53a5a27872092f0f
lsblk -b -o PATH,TYPE,SIZE,MODEL,SERIAL,WWN,FSTYPE,MOUNTPOINTS "$source_disk"
swapon --show
sudo blockdev --getsize64 "$source_disk"
sudo fdisk --list "$source_disk"
sudo blockdev --setro "$source_disk"
test "$(sudo blockdev --getro "$source_disk")" = 1
```

Retain the partition listing in the private receipt. The pipeline below
reads the whole block device, including both GPT tables, EFI, every
partition and unused sectors. Blacktop relays the stream. The live USB
needs LAN access to Blacktop only. Blacktop needs pinned SSH access to
both the live session and `root@100.93.76.1` on Unraid. The archive on
Unraid contains ciphertext only.

Set `rescue_ip`, `rescue_user` and `rescue_known_hosts` to the verified
live-session values before running from Blacktop. Confirm that the
variable for the rescue address differs from the Unraid destination.

```bash
set -euo pipefail
umask 077
: "${rescue_ip:?verified live session address}"
: "${rescue_user:?verified live account}"
: "${rescue_known_hosts:?separate pinned known-hosts file}"
test "$rescue_ip" != 100.93.76.1

rescue_ssh=(ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes
  -o "UserKnownHostsFile=$rescue_known_hosts" "$rescue_user@$rescue_ip")
vault_ssh=(ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes root@100.93.76.1)
disk=/dev/disk/by-id/wwn-0x53a5a27872092f0f
disk_bytes=512110190592
parent=/mnt/skynet/skynetz1/_DOCKER/appdatabackups
receipt=$(mktemp -d "$HOME/.config/homelab/consolidated-recovery/n100-image.XXXXXXXX")
openssl rand -hex 32 > "$receipt/archive-key"

remote_dir=$("${vault_ssh[@]}" "set -e
  test \"\$(findmnt -n -o SOURCE,FSTYPE -T '$parent')\" = 'skynet/skynetz1 zfs'
  test \"\$(df -B1 --output=avail '$parent' | tail -1)\" -ge 550000000000
  umask 077
  mktemp -d '$parent/n100-offline.XXXXXXXX'")
[[ "$remote_dir" =~ ^/mnt/skynet/skynetz1/_DOCKER/appdatabackups/n100-offline\.[a-zA-Z0-9]+$ ]]
printf '%s\n' "$remote_dir" > "$receipt/unraid-directory"
"${rescue_ssh[@]}" "set -e
  test \"\$(lsblk -dn -o SERIAL '$disk' | xargs)\" = MP28B87215118
  test \"\$(sudo -n blockdev --getsize64 '$disk')\" = $disk_bytes
  test -z \"\$(lsblk -nr -o MOUNTPOINTS '$disk' | tr -d '[:space:]')\"
  test \"\$(sudo -n blockdev --getro '$disk')\" = 1
  lsblk -b -o PATH,TYPE,SIZE,MODEL,SERIAL,WWN,FSTYPE,MOUNTPOINTS '$disk'" > "$receipt/disk-inventory"

measure_image() {
  python3 -c 'import hashlib,sys
h=hashlib.sha256()
n=0
for b in iter(lambda:sys.stdin.buffer.read(1024*1024), b""):
    h.update(b)
    n+=len(b)
print(n,h.hexdigest())'
}

gpg_opts=(--batch --no-options --pinentry-mode loopback
  --passphrase-file "$receipt/archive-key")
mkfifo "$receipt/digest.pipe"
measure_image < "$receipt/digest.pipe" > "$receipt/source-digest" &
digest_pid=$!
"${rescue_ssh[@]}" "sudo -n dd if='$disk' bs=16M iflag=fullblock status=progress" \
  | tee "$receipt/digest.pipe" \
  | gpg "${gpg_opts[@]}" --cipher-algo AES256 --compress-algo none --symmetric \
  | "${vault_ssh[@]}" "umask 077; set -C; cat > '$remote_dir/n100.raw.gpg'"
wait "$digest_pid"
test "$(cut -d' ' -f1 "$receipt/source-digest")" = "$disk_bytes"

"${vault_ssh[@]}" "cat '$remote_dir/n100.raw.gpg'" \
  | gpg "${gpg_opts[@]}" --decrypt \
  | measure_image > "$receipt/readback-digest"
cmp "$receipt/source-digest" "$receipt/readback-digest"
printf 'Verified %s bytes, archive %s\n' "$disk_bytes" "$remote_dir/n100.raw.gpg" \
  | tee "$receipt/VERIFIED"
```

The separate authenticated decrypt must consume the entire archive and
match both its byte count and SHA-256. Preserve the encrypted archive,
private key file, verified digest and destination receipt. Any failed
command leaves the installation gate closed. Retain incomplete artifacts
separately and use a fresh directory if another capture is necessary.

Allow **4–8 hours** provisionally for the full N100 outage at 60–100
MiB/s effective throughput. The capture and readback alone take about
2¾–4½ hours at those speeds. The earlier Tailscale appdata seed averaged
25 MiB/s including online database copies and directory traversal. If
the raw capture and readback also run at 25 MiB/s, those two passes
take nearly 11 hours. Measure the raw transfer early in the approved
window before relying on the provisional estimate.

### Restore the original disk only during an approved rollback

Boot the same type of verified live USB. Freeze Fedora writers and
preserve any newer appdata or DNS state. Reverify the destination image,
both digests and the independently accessible key, then verify the
exact physical target serial, WWN, capacity, no mounts and no swap.
Only after approval, change that block device to read-write with
`sudo blockdev --setrw "$disk"`. Keep the rescue and Unraid SSH aliases
separate. In a fresh shell, recreate the two pinned SSH arrays, disk
identifier, size and `measure_image` function from the capture example.
Set `receipt` to the original verified receipt directory, set
`remote_dir=$(cat "$receipt/unraid-directory")`, reapply the archive
directory pattern check, and recreate `gpg_opts` from that receipt.
The ciphertext comes from Unraid and only the N100 disk is the write
target.

```bash
set -euo pipefail
test -f "$receipt/VERIFIED"
cmp "$receipt/source-digest" "$receipt/readback-digest"
"${vault_ssh[@]}" "cat '$remote_dir/n100.raw.gpg'" \
  | gpg "${gpg_opts[@]}" --decrypt \
  | measure_image > "$receipt/rollback-input-digest"
cmp "$receipt/source-digest" "$receipt/rollback-input-digest"
"${rescue_ssh[@]}" "set -e
  test \"\$(lsblk -dn -o SERIAL '$disk' | xargs)\" = MP28B87215118
  test \"\$(sudo -n blockdev --getsize64 '$disk')\" = $disk_bytes
  test -z \"\$(lsblk -nr -o MOUNTPOINTS '$disk' | tr -d '[:space:]')\"
  test \"\$(sudo -n blockdev --getro '$disk')\" = 0"
"${vault_ssh[@]}" "cat '$remote_dir/n100.raw.gpg'" \
  | gpg "${gpg_opts[@]}" --decrypt \
  | "${rescue_ssh[@]}" "sudo -n dd of='$disk' bs=16M iflag=fullblock conv=fsync status=progress"
"${rescue_ssh[@]}" "sudo -n dd if='$disk' bs=16M iflag=fullblock status=progress" \
  | measure_image > "$receipt/restored-disk-digest"
cmp "$receipt/source-digest" "$receipt/restored-disk-digest"
```

The restore has its own destructive approval boundary. Never use it
as a verification test. Boot Ubuntu and accept its previous identity
only after reconciling changes made after the image was taken. Check
DNS and firewall ownership before resuming stopped tasks.

## Operator installer settings

Download the official [Fedora Server 45 x86_64 DVD ISO](https://fedoraproject.org/server/download/)
and verify it using the signed Fedora checksum. Write it to a separate
USB. Use the Fedora Server software selection with no desktop or added
application roles.

| Setting | Value |
| --- | --- |
| Firmware | UEFI. Preserve Secure Boot if already enabled. |
| Target | The previously verified 512 GB SSD, serial `MP28B87215118`. Disconnect the backup destination and any other writable media during installation. |
| Partitions | GPT, 1 GiB FAT32 EFI at `/boot/efi`, 2 GiB ext4 at `/boot`, remaining space in one XFS root at `/`. Use Fedora's default zram handling. |
| Hostname | `plex`. |
| Management account | `plex` with sudo via `wheel` and the existing approved SSH public key. Keep direct root login disabled. Keep console access available until trusted SSH succeeds. |
| LAN | Existing wired NIC, `192.168.80.59/24`, gateway `192.168.80.1`. Use .53 for initial DNS while .54 is offline. |
| Security | SELinux enforcing and firewalld. Allow SSH on the management path. Leave the DNS VIP and application ports for managed bootstrap. |

At the console record the new fingerprint using
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. Confirm the matching
fingerprint over the independent console channel before editing trusted
workstation SSH records. Preserve the old fingerprint in the private
rollback receipt. Do not restore the entire Ubuntu `/etc` onto Fedora.

## Managed bootstrap and acceptance

The Fedora catalogue stages Plex, Kometa, ImageMaid
and the secondary Technitium against this host. Tautulli's declaration
stays disabled until the remote Traefik caller is proven. Use the
reviewed cutover revision only after the old writers have been
quiesced and the operator has confirmed the Fedora installation.
Keepalived and Node Exporter retain their existing native catalogue
owners. Use the native Alloy catalogue target and the dedicated HAProxy
Quadlet on both the N100 and its Fedora successor.

Stage the NetBox platform change as Fedora 45 for the existing Plex
device. Preserve its primary address and role, and update SSH access and
managed tags only after trusted login works. Select `podman_install`
for initial runtime setup. Enable the broader Podman and native Alloy
placements at the Fedora handover. Keep the existing Node Exporter and
Keepalived inventory tags.
Do not enable a Docker
install or Swarm join on Fedora. Do not activate duplicate application
writers. The following invocations use the normal NetBox inventory and
existing become and Vault password files. Confirm the host list first.

```bash
export ANSIBLE_CONFIG="$PWD/ansible/ansible.cfg"
ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
  --tags system_packages,podman_install --list-hosts
ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
  --tags system_packages,podman_install \
  --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
  --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
ansible-playbook -i ansible/netbox.yml ansible/plex-media.yml --limit plex \
  -e plex_media_nfs_export=192.168.80.20:/mnt/user/data/media \
  --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
  --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
```

The Fedora packages installed in the disposable package check included
DNF5, Podman 6.2.1, Netavark and Aardvark DNS 2.1.0, systemd, firewalld,
container-selinux, crun and the native NFS client. Fedora 45 is already
accepted by the repository's platform validation. Netavark 2.1 is outside
the existing explicit Docker-iptables compatibility profile. Leave
that profile off on Fedora and prove the managed packet path and denial
with the actual native provider in both address families before any
private publication. Package installation and the Quadlet generator
cannot establish that packet behaviour.

Fedora's installed Podman 6.2.1 generator accepted the disabled Plex
candidate with the live image pin, all nine publications, one GPU render
node, a RAM-backed transcode mount and the exact native NFS guard.
The hardware, firewall and application acceptance gates remain open.
Tautulli's private publication needs a remote Traefik identity. Managed
Podman rules identify local accounts and runtime network endpoints. On a
different host, the incoming connection can share the same source
address with unrelated processes. The Docker worker profile verifies a
legacy worker boundary and cannot provide Podman identity on Fedora.

Use mutually authenticated TLS for the permanent cross-host HTTP design.
Central Traefik's private router and authentication remain the user
entry point. A dedicated `ServersTransport` presents Traefik's client
certificate and verifies the Fedora endpoint's DNS identity and
dedicated server trust chain. A receiving proxy on Fedora requires that
client identity with service-scoped trust. Its upstream reaches the app
over the local protected path. Publish only the TLS listener, over both
required IP families. The underlying application HTTP port stays
unpublished to remote clients.

Implement and separately review the restricted credential delivery,
renewal and recovery steps before activation. Keep the Traefik client
key in the existing secret-management path, accessible only to
Traefik. Keep the same logical client identity when Traefik moves from
mgt to VM9100. Acceptance covers the authorised client, a client
without the credential, a client with an unrelated certificate, an
incorrect server identity, IPv4 and IPv6, raw-port bypass, and
recreation and removal of the receiving service.
[Traefik ServersTransport](https://doc.traefik.io/traefik/reference/routing-configuration/http/load-balancing/serverstransport/)

### Optional installation with Tautulli offline

The operator accepted this option for the N100 rebuild on 2026-12-10.
Keep the running Ubuntu Tautulli service in place until the separately
approved installation window. During final quiescence, record its
Swarm placement and replica intent, stop the writer through the managed
runtime, and verify no Tautulli task can start on another host. Include
the entire stopped appdata directory in the encrypted, verified final
backup, including the SQLite files, configuration and database
sidecars. Retain that copy and the existing Blacktop seed.

Leave the Fedora Tautulli declaration disabled and reserve its existing
private URL and authentication. Keep TCP 22619 closed on Fedora. Plex
playback, transcoding and DNS can be accepted without Tautulli. The
Tautulli dashboard and notifications are unavailable while it is
offline, and Plex activity during that interval is missing from
Tautulli's history. Existing history is preserved. Plan for the gap to
last from final quiescence until the protected route and restored
Tautulli instance pass acceptance.

After the permanent path passes acceptance, restore Tautulli to its
original placement on the Fedora media server using the verified
appdata backup, re-enable its declaration, and verify history, Plex
integration, central authentication and the private URL.

### HAProxy and Alloy handover

The N100 reached the three Patroni health endpoints directly. pg95
answered HTTP 200 on `/primary` and HTTP 503 on `/replica`. pg96
and pg97 showed the reverse. Use the current values when validating.
The Swarm listeners on 5432 and 22623 had zero established connections
in the spot check. The provisioned worker-metrics scrape uses the
storage host. Confirm the final consumer census when stopping the
incumbent. On Fedora the `haproxy:media` target uses the existing
Patroni configuration on its dedicated rootless network. Verify its
backend selection from inside that network and verify that IPv4 and
IPv6 clients on the LAN cannot reach either listener. Add a host
publication when a declared PostgreSQL client can be granted scoped
access through the managed firewall.

Use the same inventory, password files and host limit as the bootstrap
commands above. After restoring application state and verifying the
inventory tags, deploy the exact catalogue targets.

```bash
ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
  --tags deploy,haproxy-media,alloy_native,node_exporter \
  --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
  --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
```

The native Alloy service reads the system journal and uses the previous
file-stream `host`, `service`, `source` and `log_type` labels for
Plex, Kometa, ImageMaid, Tautulli and Technitium. Verify that the package's
unprivileged Alloy account can read the allowlisted log files after
restoration and rotation. Verify log delivery and the independent
native collector metrics after the old worker task stops.

Keep the old worker Alloy state for historical recovery. The existing
file positions refer to container-visible `/host/rootfs` paths and carry
different target labels. Start the native file reader at the end. This
can leave an uncollected tail from the handover interval. The new
journal reader may also replay entries up to 24 hours old that the old
collector captured through Docker. Existing Loki history stays
queryable. Keep both readers from collecting the same live application
file during the switch.

### Application acceptance

1. Verify SELinux enforcing, official packages and trusted SSH. Restore
   Tailscale state through the existing provisioning with the prior
   client stopped. Verify the restored identity from a distinct client.
2. Install the scoped firewall policy, establish trusted network routes
   and service accounts, and confirm the NFS client mount maps exactly
   to the Unraid export. The transcode path stays RAM-backed. Check a
   representative library file as the Plex application user before
   starting a writer. The Podman storage contract requires the exact
   native NFS source before filesystem preparation and every start.
   The native mount is nonfatal to host boot, so DNS and SSH can remain
   available if media storage is offline.
3. Detect the Intel PCI device, the bound driver and its render node
   using `lspci -nnk`, `ls -l /dev/dri/by-path` and
   `stat -c '%n %a %u:%g' /dev/dri/renderD*`. Obtain the explicit
   mapping from the actual host. Supply it as `plex_render_device` for
   Plex deployment, along with the same verified `plex_media_nfs_export`
   used by the mount playbook. Do not copy N100 driver, group or
   device choices to Arc. The current adapter's rootless subset
   prohibits devices, UDP publications and privileged ports. A scoped
   system Quadlet can preserve these Plex requirements with Plex
   itself still running as its non-root application user. Rootless GPU
   work requires separate device, group-after-privilege-drop and
   SELinux validation before changing this contract.
4. Restore the pinned appdata with numeric ownership and reviewed
   SELinux contexts. Bring up DNS redundancy separately after verifying
   authority, HTTPS cluster trust, direct resolution and independent
   resolver availability. Verify .54 has exactly one owner.
5. Start Plex against its restored data and verify server ID, library,
   authentication, LAN and Tailscale access, advertised remote
   endpoint and device access by the actual Plex process. Play media
   that requires hardware decode and encode and verify both in Plex
   session data. Check Nvidia Shield playback, discovery and off-LAN
   streaming with the operator. Resume Kometa and ImageMaid after
   accepting their integrations. Resume Tautulli after accepting its
   protected route and restored state. Migrate monitoring and HAProxy
   consumers using their managed paths.
6. Confirm the Fedora host has no remaining Swarm task or network
   dependencies. Preserve mgt's Swarm manager and Unraid's worker
   until their separate coordinated cutover passes acceptance.

For rollback after Fedora starts writing, stop its services, verify
absence, and preserve newer appdata, DNS and client identity changes.
Restore the verified image only in the approved recovery window after
reconciling those deltas. Confirm the Fedora host no longer owns its
addresses or Tailscale identity before resuming the original instance.
