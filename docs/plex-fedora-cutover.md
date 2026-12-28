# N100 Fedora Server handover

Use conventional Fedora Server 45 on the physical N100. Use conventional
Fedora Server on the replacement Ryzen 5600 and Arc B570 host as well.
The consolidated [Rocky VM9100 cutover](rocky-migration/rocky-storage-cutover.md) and the
independent PostgreSQL nodes keep their existing platform decisions.

This runbook records the Ubuntu-to-Fedora cutover. For repeatable Fedora
provisioning, ordinary maintenance and backup recovery, use the
[Fedora media server guide](fedora-media-server.md).

## Before the installation window

The N100 is still running Ubuntu on the 512 GB SSD with serial
`MP28B87215118`, WWN `0x53a5a27872092f0f` and root partition
`/dev/sda2`. The operator chose a clean installation on this SSD.
Recovery uses two independently verified encrypted application-state
copies and a compatible operating system rebuild.

An encrypted N100 seed on Blacktop contains 58,648 files, including the
Plex and Tautulli SQLite snapshots, appdata, Alloy state, Technitium and
Keepalived state, network and SSH configuration and Tailscale state.
It was read back successfully after encryption. Encrypted sidecar
archives contain the actual rendered HAProxy and Alloy configurations,
separately verified from their running tasks. Preserve the private
receipts and recovery key independently of the N100. Refresh the seed
with writers stopped and verify both final copies before authorising
the wipe.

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

The pinned heartbeat client validates TLSA using local DNSSEC data. The
restored Fedora secondary held the correct DNSKEY records and a DNSKEY
signature that had expired on December 9. A resync of only its secondary
`skynet` zone from `dns01.skynet` refreshed the signature and restored both
outgoing heartbeats. The cluster identity and certificates were preserved.
For future recovery, compare the DNSKEY signature as well as the TLSA
signature before returning a VIP to a restored member.
[Technitium 15.6.2 internal cluster DNS client](https://github.com/TechnitiumSoftware/DnsServer/blob/v15.6.2/DnsServerCore/Cluster/InternalDnsClient.cs)

## Final application-state backups and shutdown

Begin only after the cutover PR merges and the operator approves the
installation window. Keep mgt and Unraid online. Before stopping the
secondary Technitium instance, verify internal, external and direct
TCP and UDP resolution through .53 and dns03.

1. Record the incumbent service and volume declarations, exact running
   image digests, Swarm placements and replicas, schedules, numeric
   identities, mount definitions, exports, published ports, routes and
   restoration prerequisites in the private receipt. Record the
   original host and Tailscale identities, network settings and SSH
   trust. Identify every persistent bind and named volume before stopping
   the workloads.
2. Quiesce all application writers and scheduled jobs. Stop Kometa and
   ImageMaid before Plex, and stop the remaining applications and their
   timers. Record the existing start intent and verify that no incumbent
   task can write or reschedule. Take the final backup of the stopped
   state.
3. Create a new encrypted application-state archive on Blacktop. Include
   every required data location and verify the source manifest against
   the archive. Preserve numeric owners, modes, ACLs, extended
   attributes, sparse files and symlinks. Include separately mounted
   appdata and named volumes. Keep secrets, certificate private keys
   and bootstrap material in encrypted recovery storage.
4. Store a second complete encrypted copy in a new private directory
   under `/mnt/skynet/skynetz1/_DOCKER/appdatabackups` on Unraid.
   Verify the destination dataset and available space before writing.
   Record the archive digest and backup manifests. Verify both
   ciphertext digests, then decrypt and read each archive through to
   the end, including a readback from Unraid. Compare the archived
   paths, file contents and metadata against the stopped-source
   manifest. Restore representative data into isolated scratch
   storage, verify numeric ownership, modes, ACLs, xattrs and
   symlinks, and check consistency of the recovered Plex and Tautulli
   SQLite databases. Keep both archives usable from Blacktop with the
   N100 offline. Verify independent access to decryption keys,
   bootstrap credentials and trusted management access.
5. Once both backup receipts pass, recheck .53 and dns03 and verify
   representative clients can use the remaining DNS path. Withdraw .54
   from the N100 and verify it has released the VIP. Shut down the N100
   cleanly. Give the operator explicit clearance to wipe the verified
   target SSD only after these gates pass.

The final archive must cover the complete Plex application tree,
including databases and sidecars, library metadata, preferences and
server identity. Include Kometa, ImageMaid and the complete Tautulli
configuration and historical database. Capture the active secondary
Technitium configuration and authoritative zones, cluster identity,
certificates, private keys and trust material, paired with the
Keepalived configuration. Preserve Tailscale state, the rendered
HAProxy and Alloy configurations, Alloy positions and checkpoints,
and relevant host, network, SSH and scheduled-job configuration. Use
the stopped Technitium backup to restore the existing member identity
and zone state. A fresh cluster join alone cannot replace this backup.

### Recovery after a failed installation or cutover

Before a wipe, return to Ubuntu using the recorded service and DNS
intent. After the wipe, rollback requires rebuilding a compatible
Ubuntu installation and restoring the original application state
from a verified encrypted copy. Keep Fedora and its writers stopped
before reassigning the host address, Tailscale identity or VIP.
Preserve and reconcile any newer application or DNS state before
restoring the paired backups. On the rebuilt host, restore trusted
management access, the recorded mounts, supported runtime and
network/firewall requirements, then restore the saved application
data with its original metadata. Redeploy the recorded service
definitions and exact images in dependency order. Verify Plex's
identity and media, application permissions and protected routes.
Verify Technitium's heartbeat, direct resolver responses and single
VIP ownership before reinstating .54. Resume schedules after their
services pass acceptance.

## Operator installer settings

Download the official [Fedora Server 45 x86_64 DVD ISO](https://fedoraproject.org/server/download/)
and verify it using the signed Fedora checksum. Write it to one USB and
use that USB for installation. Use the Fedora Server software selection with no desktop or added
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
Set `plex_media_nfs_export` to the verified NFS export from the current
recovery receipt. The accepted live value is the Rocky export recorded in
`ansible/host_vars/plex.yml`; the earlier Unraid export is retained only for
the separate source rollback.

```bash
export ANSIBLE_CONFIG="$PWD/ansible/ansible.cfg"
ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
  --tags system_packages,podman_install --list-hosts
ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
  --tags system_packages,podman_install \
  --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
  --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
: "${plex_media_nfs_export:?set from the verified NFS export receipt}"
ansible-playbook -i ansible/netbox.yml ansible/plex-media.yml --limit plex \
  -e "plex_media_nfs_export=$plex_media_nfs_export" \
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

Use the same inventory and password files as the bootstrap commands
above. After restoring application state and verifying the inventory
tags, deploy the exact catalogue targets. The container deployment
uses mgt for catalogue planning and dispatches HAProxy to Plex. The
separate native operation limits both collector deployments to Plex.

```bash
ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit mgt,plex \
  --tags deploy,haproxy-media \
  --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
  --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
  --tags deploy,alloy_native,node_exporter \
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

### Application restoration and acceptance

1. Verify SELinux enforcing, official packages and trusted SSH. Restore
   Tailscale state through the existing provisioning with the prior
   client stopped. Verify the restored identity from a distinct client.
2. Install the scoped firewall policy, establish trusted network routes
   and service accounts, and confirm the NFS client mount maps exactly
   to the configured verified export. The transcode path stays RAM-backed. Check a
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
4. Restore the stopped Plex and secondary Technitium backups to the
   verified bind and volume locations with numeric ownership and
   reviewed SELinux contexts. Deploy only `technitium-secondary`.
   Leave Keepalived stopped.
   On Blacktop, define the shared invocation for container catalogue
   operations. The `mgt` host supplies catalogue planning and each
   selected application deploys to `plex`.

   Before starting this Quadlet, use the restored Technitium settings to
   bind DNS to `127.0.0.1:53`, `[::1]:53` and the Plex LAN address on
   port 53. Wildcard DNS binds conflict with Podman's Aardvark listeners.
   Validate and set the addresses in an isolated copy of restored appdata
   before installing the updated `dns.config`. Preserve any restored DHCP
   scopes and keep them inactive for this DNS-only deployment. The N100
   restored one enabled DHCP scope, which was retained with allocation
   disabled before the live start. This kept UDP 67 closed on the N100.

   ```bash
   media_deploy=(ansible-playbook -i ansible/netbox.yml ansible/playbook.yml
     --limit mgt,plex
     --become-password-file "$HOME/.config/homelab/.ansible_become_pass"
     --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass")
   "${media_deploy[@]}" --tags deploy,technitium-secondary
   ```

   The host-listener declaration permits LAN TCP and UDP 53 and redirects
   authorised IPv4 VIP traffic to the LAN bind. Cluster HTTPS on 53443 is
   restricted to the two cluster peers and Blacktop. HTTP administration
   on 5380 is available through local loopback or a trusted SSH tunnel.
   The Quadlet verifies the policy and sockets on startup. See
   [host listener protection](service-firewall.md#rootful-podman-host-listeners).

   Verify direct internal and external DNS over TCP and UDP, healthy
   cluster heartbeat and trust, and continued availability of .53 and
   dns03. Verify dns03 is the sole .54 failover owner before applying the
   native Keepalived role to Plex. The role admits unicast VRRP on
   Fedora only from the declared peers.
   The role records and removes only allowances it owns. If upgrading
   an installation that added allowances before ownership was recorded,
   use its deployment receipt to identify the exact legacy zone rules
   before reconciling them, and preserve independently managed rules.
   Verify a single owner and test resolution through .54 after startup.
   Test withdrawal and return of the Fedora Keepalived service while
   leaving the other resolvers running. During the Fedora migration,
   dns03 took over .54 and Fedora reclaimed it on return. Internal,
   external and DNSSEC queries passed over TCP and UDP at both owners.
   mgt kept .53 throughout. The three Technitium members reported
   connected peers at activation and identical authoritative zone serials.
   Subsequent checks observed an intermittent dns03-to-mgt heartbeat
   warning. Fedora's peer connections, zone serials and DNS service
   continued to pass.

   ```bash
   ansible-playbook -i ansible/netbox.yml ansible/playbook.yml --limit plex \
     --tags deploy,keepalived \
     --become-password-file "$HOME/.config/homelab/.ansible_become_pass" \
     --vault-password-file "$HOME/.config/homelab/.ansible_vault_pass"
   ```

5. With Plex appdata restored and the exact verified export mounted,
   supply the selected render device and the same export used by the
   mount playbook. The deployment starts the managed Plex unit. Its
   startup guard checks the mounted export before the container runs.

   ```bash
   : "${plex_render_device:?set to the verified render-device path}"
   : "${plex_media_nfs_export:?set from the verified NFS export receipt}"
   "${media_deploy[@]}" --tags deploy,plex_server \
     -e "plex_render_device=$plex_render_device" \
     -e "plex_media_nfs_export=$plex_media_nfs_export"
   ```

   Verify Plex against its restored data, including server ID, library,
   authentication, LAN and Tailscale access, advertised remote
   endpoint and device access by the actual Plex process. Play media
   that requires hardware decode and encode and verify both in Plex
   session data. Check Nvidia Shield playback, discovery and off-LAN
   streaming with the operator.

   The operator accepted real-world playback on the Nvidia Shield and
   Chromecast Ultra after the Fedora restore on 2026-12-12. Both clients
   played multiple shows. Off-LAN streaming is a separate operator check.
6. Restore the independent Kometa and ImageMaid appdata and keep
   their jobs paused until Plex and their shared-state permissions
   pass acceptance. Prepare Kometa's dedicated account with the
   documented execution-only operation if required. Verify access
   under its effective `keep-id` mapping before acknowledging
   ownership readiness. Check ImageMaid's actual application UID and
   SELinux access to its declared Plex subtree. Keep any jobs that
   require Tautulli paused. These commands start the selected services.

   ```bash
   "${media_deploy[@]}" --tags deploy,kometa \
     -e '{"services_rootless_data_ready":{"kometa":true}}'
   "${media_deploy[@]}" --tags deploy,imagemaid
   ```

   Verify both integrations before restoring schedules. Keep
   Tautulli disabled through the accepted outage. Migrate monitoring
   and HAProxy consumers using their managed paths.
7. Confirm the Fedora host has no remaining Swarm task or network
   dependencies. Preserve mgt's Swarm manager and Unraid's worker
   until their separate coordinated cutover passes acceptance.

### Recover Plex after an NFS timeout at boot

The mount has a 30-second startup timeout. When it fails during boot,
the dependency failure leaves Plex stopped. After the server named by the
configured `plex_media_nfs_export` (currently Rocky) is serving the library
again, run on Fedora with `plex_media_nfs_export` set to the same verified
value used for deployment. The command chain restarts the managed Plex
service only after the mount and the exact export check succeed.

```bash
: "${plex_media_nfs_export:?set from the verified NFS export receipt}"
mount_unit=$(systemd-escape --path --suffix=mount /mnt/plex-media)
sudo systemctl reset-failed "$mount_unit" plex.service &&
  sudo systemctl start "$mount_unit" &&
  sudo /usr/local/bin/skynet-require-nfs "$plex_media_nfs_export" /mnt/plex-media &&
  sudo systemctl restart plex.service
```

If the verifier rejects the mount, keep Plex stopped and reconcile the
mount with the approved export. Check `systemctl is-active plex.service`,
Plex's library identity and a sample media read after recovery.
