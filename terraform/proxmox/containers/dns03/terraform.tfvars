container_vmid     = 253
container_hostname = "dns03"

container_cores     = 1
container_memory    = 512
container_swap      = 512
container_disk_size = 8
container_storage   = "local-lvm"

container_protection = false

# Temporary compatibility for an untrusted/self-signed Proxmox certificate.
# Prefer trusting the Proxmox CA and setting this to false.
pm_tls_insecure = true

ssh_public_key_path = "~/.ssh/proxmox_terraform.pub"
