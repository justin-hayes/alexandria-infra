# Research: OpenTofu Proxmox provider for cloning a template into cloud-init VMs

Ticket: wayfinding research #4 — "Which OpenTofu/Terraform Proxmox provider and resource shape should we use to clone the template into three cloud-init VMs?"
Scope: Proxmox + Synology NAS homelab. Investigated against primary sources (provider GitHub repos + Terraform/OpenTofu registry docs, Proxmox VE official wiki + admin guide, provider example code).

## Recommendation (TL;DR)

Use the **`bpg/proxmox`** provider (source `registry.terraform.io/bpg/proxmox` / `search.opentofu.org/provider/bpg/proxmox`), with a **`proxmox_virtual_environment_vm`** resource that has a **`clone { ... }` block** (defaults to a **full clone**) and an **`initialization` block** for cloud-init (hostname, SSH keys, static/dhcp IP, DNS). Drive a **template** (`template = true`, or a VM pre-made with `qm template`) with **one cloud-init VM resource per node**, parametrised by `for_each`/variables.

Telmate is effectively unmaintained for new work and its v3 rewrite is still in release-candidate; bpg is the current de-facto standard, works identically under OpenTofu and Terraform, and has first-class cloud-init + clone support. See `docs/adr/` for the formal decision if one is recorded; none exists yet (repo is greenfield).

---

## 1. Provider choice: bpg/proxmox vs telmate/proxmox

### Maintenance state and feature support

| | bpg/proxmox | telmate/proxmox |
|---|---|---|
| Repo | github.com/bpg/terraform-provider-proxmox | github.com/Telmate/terraform-provider-proxmox |
| Stars | ~2.2k | ~3.0k |
| Latest release | `v0.112.0` (2026-09-04) | `v3.0.2-rc10` (2026-08-30) — still a **release candidate** |
| Cadence | active, roughly monthly releases | sporadic; long-open issues historically |
| PVE target | PVE **9.x** (9.2) supported & tested; 8.x partially; 7.x unsupported | v3 targets PVE 9; older v2 legacy |
| Framework | SDKv2 (legacy), migration to Plugin Framework in progress toward 1.0 | v3 rewrite on Plugin Framework |
| OpenTofu | **explicitly supported**, published to both registries | usable, but v3 still pre-stable |
| Cloud-init | first-class `initialization` block, `cicustom`/snippet support, per-NIC IP | bolt-on `ciuser`/`ipconfig0`/`sshkeys` args, `cicustom` |
| Clone | `clone` block with full/linked control + retries | `clone`/`clone_id` + `full_clone` bool; known clone-timing bugs historically |

Sources:
- bpg README (compatibility promise: "compatible with Proxmox VE 9.x (currently 9.2)", "8.x supported but… not a priority", "7.x is NOT supported", works with "Terraform 1.5+ or OpenTofu 1.6+"; "You can find the latest release in the Terraform Registry or OpenTofu Registry"): https://github.com/bpg/terraform-provider-proxmox
- bpg releases API (v0.112.0, 2026-09-04): https://github.com/bpg/terraform-provider-proxmox/releases
- Telmate releases API (v3.0.2-rc10 latest, all recent tags are `-rc`): https://github.com/Telmate/terraform-provider-proxmox/releases
- Telmate README (known limitations: `disk.size` UI mismatch, updates produce failed tasks in UI, etc.): https://github.com/Telmate/terraform-provider-proxmox

### Why bpg for this task

bpg's VM resource models cloud-init and clone in native HCL blocks rather than as opaque string args (`ipconfig0`, `sshkeys`). That is exactly the "clone template → three VMs with hostname + SSH keys + network" shape this build spec needs, and it is the maintained, PVE-9-current provider. Multiple independent 2025–2026 write-ups converge on the same recommendation (bpg for new work, telmate unmaintained/only for legacy), but the decision here rests on the primary sources above.

---

## 2. Cloning a template into a VM + attaching cloud-init

### Full vs linked clone

- **Full clone** (`full = true`, the **default**): copies the whole disk to a new independent disk. Required if you want the clone to be writable/independent of the base and unaffected by later template edits. This is the correct default for three production VMs.
- **Linked clone** (`full = false`): a fast copy-on-write overlay referencing the base template's disk. Cheapest/fastest to roll out many, but the clone depends on the template disk remaining intact (so the template must stay as a template). Proxmox's own cloud-init docs note "deployment from VM templates is much faster than creating a full clone" — i.e. linked clones — but for a small fixed set of VMs a full clone is simpler and safer.

bpg clone block (from `docs/resources/virtual_environment_vm.md`):
```
clone {
  vm_id        = <source VM/template id>   # required
  datastore_id = <target datastore>        # optional
  node_name    = <source node>             # optional, defaults to target node
  retries      = <n>                        # optional; helps with clone timeouts when cloning many at once
  full         = true                       # optional; full or linked clone, defaults to true
}
```

Telmate equivalent (for contrast): `clone = "name"` or `clone_id = <id>` plus `full_clone = true|false` (default true).

### Attaching a cloud-init drive

Cloud-init VMs **must** have a dedicated cloud-init drive (a CD-ROM/`ide2` cloudinit volume on which Proxmox generates an ISO with the config data) — see Proxmox Cloud-Init Support. bpg models this as the `initialization` block (which implicitly creates and attaches the cloud-init disk on the datastore/interface you name):

```
initialization {
  datastore_id = "local-lvm"   # optional, default local-lvm
  interface    = "scsi4"       # optional; ide0-3 / sata0-5 / scsi0-30, default ide2
  dns {
    servers = ["1.1.1.1", "8.8.8.8"]
  }
  ip_config {
    ipv4 {
      address = "192.168.2.2/24"   # static, or "dhcp"
      gateway = "192.168.2.1"      # omit when using dhcp
    }
  }
  user_account {
    username = "ubuntu"
    keys     = [var.ssh_public_key]   # SSH keys (also password, optional)
  }
}
```

That seeds exactly what the ticket asks for: **hostname** (top-level `name` on the VM + cloud-init applies it), **SSH keys** (`user_account.keys`), and **network** (`ip_config`). Note bpg does not expose a dedicated "hostname" field; the VM `name` is used as the cloud-init hostname by Proxmox's generated metadata. For non-built-in config you can supply custom `user_data_file_id` / `network_data_file_id` / `vendor_data_file_id` / `meta_data_file_id` (these conflict with the inline `user_account`/`ip_config` shortcuts).

### Worked shape: one template, three VMs

```
resource "proxmox_virtual_environment_vm" "template" {   # built once, or pre-made with qm template
  name     = "debian-13-template"
  vm_id    = 9000
  template = true                                          # converts VM -> template
  # …disk, cpu, memory, cloud-init disk…
}

locals { nodes = ["node-a", "node-b", "node-c"] }

resource "proxmox_virtual_environment_vm" "node" {
  for_each = toset(locals.nodes)

  name     = each.key
  node_name = var.proxmox_node
  vm_id    = <per-node id, e.g. from a map>

  clone {
    vm_id = proxmox_virtual_environment_vm.template.vm_id
    full  = true
  }

  cpu    { cores = 2 }
  memory { dedicated = 2048 }

  disk { datastore_id = "local-lvm", interface = "scsi0" }   # boot disk inherited from clone

  initialization {
    datastore_id = "local-lvm"
    ip_config {
      ipv4 { address = "192.168.1.${index(locals.nodes, each.key) + 10}/24", gateway = "192.168.1.1" }
    }
    user_account { username = "deploy", keys = [var.ssh_public_key] }
  }
}
```

(Exact HCL for the three nodes is the build spec's job; the above is the validated shape the provider supports.)

---

## 3. How the VM resource expresses disks, CPU, RAM, and cloud-init network

bpg `proxmox_virtual_environment_vm` relevant arguments (from `docs/resources/virtual_environment_vm.md`):

- **CPU** — `cpu { cores, sockets, type (e.g. x86-64-v2-AES), flags, numa, hotplugged, limit }`.
- **RAM** — `memory { dedicated = <MB> (default 512), floating = <MB> (0 disables ballooning; set = dedicated to enable ballooning), shared, hugepages }`.
- **Disks** — one or more `disk { interface = "scsi0"|"virtio0"|"sata0"|"ide0", size = <GB> (default 8), datastore_id, file_format, cache, discard, ssd, aio, iothread, import_from / file_id }`.
- **Cloud-init network** — `initialization.ip_config` with up to 32 blocks, each `ipv4 { address = <CIDR>|"dhcp", gateway }` and `ipv6 { address = <CIDR>|"dhcp"|"auto", gateway }`. **Static IP is fully supported** (address in CIDR + gateway). Also `initialization.dns { servers = [...], domain }`, and `initialization.user_account { username, keys, password }`.
- **Networking (virtual NICs)** — `network_device { bridge (default vmbr0), model (default virtio), vlan_id, mac_address, mtu, trunks, firewall }`. The cloud-init IP config maps to the NICs in order.
- **Template** — `template = true|false` (converts a VM to a template in place; not reversible).
- **Other** — `agent { enabled, wait_for_ip { ipv4 } }`, `boot_order`, `serial_device`, `started`, `on_boot`, `startup`, `tags`, `node_name` (required), `vm_id`.

For comparison, Telmate `proxmox_vm_qemu` uses: `memory = <MB>`, `cpu { cores }`, `disks { scsi { scsi0 { disk { size, storage } } } }` (or flat `disk` block), `os_type = "cloud-init"`, `ciuser`, `sshkeys`, `ipconfig0 = "ip=10.0.0.1/24,gw=10.0.0.254"`, `nameserver`, `searchdomain`, `cicustom`. It works but is string-based and less maintainable than bpg's typed blocks.

---

## 4. Credentials (env vars) and local state

### bpg provider auth + env vars

Recommended auth for production/CI is an **API token**; also supported are auth ticket and username/password. All provider args can come from environment variables (from `docs/index.md`):

| Arg | Env var | Notes |
|---|---|---|
| `endpoint` | `PROXMOX_VE_ENDPOINT` | required, e.g. `https://pve:8006/` (no `/api2/json`) |
| `api_token` | `PROXMOX_VE_API_TOKEN` | recommended; format `user@realm!tokenid=secret` |
| `username` | `PROXMOX_VE_USERNAME` | e.g. `root@pam` |
| `password` | `PROXMOX_VE_PASSWORD` | for username/password auth |
| `auth_ticket` | `PROXMOX_VE_AUTH_TICKET` | pre-auth session ticket |
| `csrf_prevention_token` | `PROXMOX_VE_CSRF_PREVENTION_TOKEN` | with auth ticket |
| `insecure` | `PROXMOX_VE_INSECURE` | skip TLS verify (self-signed) |
| SSH (only if needed) | `PROXMOX_VE_SSH_USERNAME/_PASSWORD/_PRIVATE_KEY/_AGENT` | required only for snippet/file uploads |

Provider block can stay minimal and let env vars fill credentials:
```
provider "proxmox" {
  endpoint = "https://pve.example.com:8006/"
}
```
> **Gotcha:** SSH is NOT required for creating/cloning VMs or for `import_from` disk imports, but IS required to upload cloud-init **snippets** (`proxmox_virtual_environment_file`) — those go over SFTP. For the three-cloud-init-VM task using inline `initialization` args, no snippets are needed and no SSH config is required. If you later use `user_data_file_id` snippets, you'll need an SSH block (and a PAM user with sudo).

### State storage

- OpenTofu/Terraform store state **locally by default** in `terraform.tfstate` (plus a lock via `terraform.tfstate.lock.info` if backend is configured). For a homelab, the common patterns are: local file (simplest), or a **remote backend** such as an S3-compatible bucket (e.g. on the Synology NAS / MinIO) or a Git-based backend for the team/portability. This ticket's "state stored locally" question is answered by: default is local `terraform.tfstate`; commit `.terraform.lock.hcl` for provider version pinning but NOT the `tfstate`.
- Credentials should come from env vars or a `.tfvars` file added to `.gitignore`; never commit them.

### Provider block, pinned

```
terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.112.0"   # pin; provider moves fast
    }
  }
}
```
Source mirrors bpg's own `example/versions.tf` (`source = "bpg/proxmox"`), which resolves to `registry.terraform.io/bpg/proxmox` under Terraform and the equivalent OpenTofu registry entry under OpenTofu.

---

## 5. Known gotchas — cloud-init + bpg provider

1. **Clone inherits disk/agent settings; redeclare diffs carefully.** When cloning, the resource inherits the source's disks/config. If you modify an existing disk's attributes in the clone you must also restate every other attribute that differs from schema defaults, or schema defaults override the source values (bpg docs "Cloning" note). Cloud images usually have no qemu-guest-agent; if you set `agent { enabled = true }` to read `ipv4_addresses` outputs, install+start `qemu-guest-agent` via cloud-init, otherwise creates/refreshes block for up to 15 min.
2. **Serial device required for Debian 12 / Ubuntu resizes.** Adding/using a cloud image boot disk can panic on resize without a serial device — add `serial_device { device = "socket" }` (bpg README Known Issues #1639/#1770).
3. **`local-lvm` is the default datastore** for `initialization` (and `tpm_state`). If your storage layout differs (e.g. NAS-backed NFS for the cloud-init disk), set `initialization.datastore_id` explicitly.
4. **Snippets need SSH + PAM + sudo** — not needed for inline cloud-init, only for `*_data_file_id` custom files; and non-PAM/API-token users cannot upload snippets (PVE API limitation).
5. **Hostname is the VM `name`.** There's no separate cloud-init hostname field in bpg; the generated metadata uses the VM name. If you need hostname ≠ VM name, supply custom `meta_data_file_id`/`user_data_file_id`.
6. **Static IP + gateway**: when setting a static `ipv4.address`, provide the matching `gateway`; omit gateway when using `dhcp` (bpg docs). IPv6 `auto` requires cloud-init ≥19.4 (Proxmox docs).
7. **DHCP is the fallback**: if cloud-init is enabled and neither IPv4 nor IPv6 address is set, Proxmox defaults to IPv4 DHCP (Proxmox Cloud-Init Support). If you want a static IP you must set it explicitly.
8. **Clone timeouts with many parallel clones**: creating multiple clones at once can hit PVE lock errors / timeouts; use `clone.retries` or create sequentially (`parallelism=1`) (bpg README Known Issues #1929/#995).
9. **PVE 9.x vs 8.x**: bpg is developed/tested against PVE 9.2; 8.x works but is not a priority, 7.x unsupported. Confirm the homelab's PVE major version before pinning.
10. **Provider version drift**: bpg releases frequently and has changed `initialization` defaults across minor versions — pin the version and commit `.terraform.lock.hcl` (bigiron guide note; corroborated by fast release cadence).

---

## Sources (primary)

- bpg provider repo + README (compatibility, requirements, known issues, SSH requirements): https://github.com/bpg/terraform-provider-proxmox
- bpg `proxmox_virtual_environment_vm` resource docs (clone block, disks, cpu, memory, initialization/cloud-init): https://github.com/bpg/terraform-provider-proxmox/blob/main/docs/resources/virtual_environment_vm.md
- bpg provider index docs (auth methods, env vars, API token, SSH, temp dir, ID assignment): https://github.com/bpg/terraform-provider-proxmox/blob/main/docs/index.md
- bpg worked example (template + cloud-init + clone): https://github.com/bpg/terraform-provider-proxmox/blob/main/example/resource_virtual_environment_vm.tf and `example/versions.tf`, `example/main.tf`
- bpg releases: https://github.com/bpg/terraform-provider-proxmox/releases
- Telmate provider repo/README (known limitations) + releases (v3 still RC): https://github.com/Telmate/terraform-provider-proxmox
- Telmate `vm_qemu` docs (clone/full_clone, cloud-init args): https://github.com/Telmate/terraform-provider-proxmox/blob/master/docs/resources/vm_qemu.md
- Proxmox Cloud-Init Support (template + cloud-init drive, sshkeys, ipconfig, cicustom, serial console): https://pve.proxmox.com/wiki/Cloud-Init_Support
- Proxmox QEMU/KVM admin guide — copy & clone (full vs linked), disk/CPU/memory settings, virtio: https://pve.proxmox.com/pve-docs/chapter-qm.html
- OpenTofu registry entry for bpg/proxmox: https://search.opentofu.org/provider/bpg/proxmox/latest
