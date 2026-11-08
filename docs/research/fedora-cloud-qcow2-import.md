# Research: importing a Fedora Cloud Base qcow2 into a VM with bpg/proxmox under API-token auth

Ticket: #99 "Research importing a Fedora Cloud Base qcow2 into a VM with bpg/proxmox under API-token auth" (child of map #84).
Question: can OpenTofu with `bpg/proxmox` 0.112.0, using the repo's API token (not root), download a pinned Fedora Cloud Base qcow2 to the Proxmox host and use it as a VM boot disk, on q35 + OVMF with no pre-enrolled Secure Boot keys and a cloud-init drive? Which token privileges and datastore content types are needed, and what breaks? If not, what is the hand-built template fallback?
Related: `docs/adr/0003-fedora-kde-workstation-vm-guest.md` (Fedora KDE guest, image imported directly, no second Template, Secure Boot off), `docs/research/bpg-gpu-passthrough.md` (q35/OVMF/efi_disk shape, PCI mappings), `docs/research/proxmox-provider.md`, `docs/spec/build-spec.md` (token ACLs).

Scope: provider behaviour read from the v0.112.0 source and docs; Proxmox VE behaviour read from the PVE source at the commits in §1. The Fedora image was downloaded and inspected offline (`qemu-img`, `sgdisk`, `blkid`). **Nothing here was run against a live PVE host or applied with OpenTofu.** Anything marked *unverified* needs the live checks in §9.

---

## TL;DR

1. **Yes, the API-token path works in principle.** The chain is `proxmox_download_file` (content `import`, pinned URL + sha256, PVE verifies the checksum) → `disk { import_from = "<storage>:import/<file>" }` on a q35 + OVMF VM with `efi_disk` (`pre_enrolled_keys = false`) and `initialization` (cloud-init drive on `ide2`). None of these steps needs `root@pam`, SSH, or snippets. **Unverified live.**
2. **The repo's token cannot do it today.** `docs/spec/build-spec.md` grants `PVEVMAdmin` on `/`, `PVEDatastoreUser` on `/storage/local-lvm`, and `PVENetworkUser` on the SDN zone. Missing: `Datastore.AllocateTemplate` on the image storage, `Sys.AccessNetwork` on the node (or `Sys.Audit` + `Sys.Modify` on `/`), and `Datastore.Audit` on the image storage. `Datastore.AllocateTemplate` is only in `PVEDatastoreAdmin` (too broad, since it also grants `Datastore.Allocate`). `Sys.AccessNetwork` and `Sys.Modify` are Administrator-only, so a custom role is needed.
3. **`local-lvm` cannot stage the image.** `download-url` only writes to file-based storage. The image needs a directory-type storage (Proxmox's default `local` is one, unverified on this host) with `import` added to its content types. The VM disk itself can still live on `local-lvm`.
4. **Token privileges needed (minimum, from source):** a custom role containing `Datastore.AllocateTemplate`, `Datastore.Audit`, `Sys.AccessNetwork`, applied to `/storage/<image-storage>` and `/nodes/<node>`. Plus the existing `PVEVMAdmin` and `PVEDatastoreUser`. See §4.
5. **Fedora image checked:** `Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2`, sha256 `50bdc5e70f6a24f540932d15411c1c6ae9fcfa40fb990d876d83c5cc823b2ad0`. It is GPT with a 100 MiB EFI System Partition, a BIOS boot partition, and a btrfs root of 4.9 GiB. Virtual size is 5 GiB, there is no backing file, and it is not file-compressed (only qcow2's internal zlib cluster compression, which QEMU handles transparently). The disk must be at least 5 GiB.
6. **What breaks** (§7): the token gets permission errors, `local-lvm` rejects the download, raw `import_from` paths are root-only, `decompression_algorithm` is refused for `import`, and PVE before 8.4 rejects `import`. The root partition is not grown by PVE; growth happens in the guest on first boot (*unverified*).
7. **Fallback** (§8): a one-time hand-built template on the host (`qm importdisk` + `qm template`), then clone with the existing module pattern. It needs no new privileges, but it adds a second Template, which ADR 0003 rejects. It is the fallback, not the recommendation, unless the privilege or storage change is refused.
8. **Decisions this doc does not make** are listed in §10 (which storage stages images, the role shape, Secure Boot EFI variable type, fallback yes/no).

---

## 1. Sources

Provider: `bpg/terraform-provider-proxmox` tag `v0.112.0`, commit `ed6cba4`.
- Download resource docs: https://github.com/bpg/terraform-provider-proxmox/blob/v0.112.0/docs/resources/download_file.md (permissions note L14–16, `import` content note L18–19, `file_name` `.qcow2` note, `overwrite` semantics)
- Download resource code: https://github.com/bpg/terraform-provider-proxmox/blob/v0.112.0/fwprovider/nodes/resource_download_file.go (ID is `<storage>:<content>/<file>`, ~L480; `import` version gate ~L470)
- Download API client: https://github.com/bpg/terraform-provider-proxmox/blob/v0.112.0/proxmox/nodes/storage/download_url.go (POST `download-url`, the only call, so no SSH)
- Version gate: https://github.com/bpg/terraform-provider-proxmox/blob/v0.112.0/proxmox/version/capabilities.go L18–20 (`import` content requires PVE ≥ 8.4.0)
- VM resource docs (disk `import_from` L311–314, `file_id` L305–310, `efi_disk` L342–356, `initialization` L393–400, `cdrom` default/q35 note L169–177): https://github.com/bpg/terraform-provider-proxmox/blob/v0.112.0/docs/resources/virtual_environment_vm.md
- Disk create string and `import-from`: https://github.com/bpg/terraform-provider-proxmox/blob/v0.112.0/proxmox/nodes/vms/custom_storage_device.go L209–231; `ImportFrom` excluded from diff, L405–415 (issue #2813)
- Create path: resize after import, `vmGetDiskDeviceObjects`/create, `proxmoxtf/resource/vm/vm.go` ~L3455–3475
- EFI disk: `proxmox/nodes/vms/custom_efi_disk.go` L40–44; default `pre_enrolled_keys = false`, `proxmoxtf/resource/vm/vm.go` L90
- cdrom default (`ide3`, `enabled = false`), `vm.go` L65–67

Proxmox VE (GitHub mirrors of git.proxmox.com, commits as listed):
- `pve-storage` `cdeec1e`: `src/PVE/API2/Storage/Status.pm`: `download_url` (registered ~L734), permission block ~L740–752 (`Datastore.AllocateTemplate` on storage AND (`Sys.Audit`+`Sys.Modify` on `/` OR `Sys.AccessNetwork` on `/nodes/{node}`)), content/extension check ~L844–857 (`import` allows `ova|qcow2|raw|vmdk`), decompression refused for non-`iso` ~L896–897, checksum passed as `${alg}sum` + `hash_required` ~L866–878, untrusted-image check of the downloaded file `assert_file_validity` ~L880–890. `src/PVE/Storage.pm`: `get_import_dir` L559, `IMPORT_EXT_RE_1` L123, `check_volume_access` L620–660 (`import` vtype needs `Datastore.AllocateSpace` or `Datastore.Audit`; raw paths: "Only root can pass arbitrary filesystem paths", L659–660). `src/PVE/Storage/Plugin.pm` ~L845 (`import/` volume parse).
- `pve-common` `1cd7093`: `src/PVE/Tools.pm` ~L1492–1530 (`hash_required`; checksum mismatch aborts), `src/PVE/RESTEnvironment.pm` L347–358 (`check`: every listed privilege must be present, so an array in a `perm` spec is all-of).
- `qemu-server` `afbc929`: `src/PVE/API2/Qemu.pm`: `$check_drive_param` L115–146 (`import-from` syntax `<storage>:0,import-from=`), `$check_storage_access` L168–290 (`import-from` source check L207–246: volid sources need `check_volume_access`; `VM.Clone` only when the source is another VM), `$import_from_volid` L351–380, create-time import L541–640 (`needs_extraction` only for OVA, `untrusted` file-size check for `import` L553–590). `src/PVE/QemuServer/Helpers.pm` L337–340 (`needs_extraction` = OVA only).
- `pve-access-control` `bbc4ed6`: `src/PVE/AccessControl.pm` `$privgroups` ~L1101–1200: `Datastore.AllocateTemplate` in the `Datastore` admin group (→ `PVEDatastoreAdmin`, `PVEAdmin`); `Sys.Modify` and `Sys.AccessNetwork` in the `Sys` **root** group (→ Administrator only); `Sys.Audit` in the audit group (→ `PVEAuditor`, `PVEAdmin`); `VM.*` admin/user/audit groups → `PVEVMAdmin`; `create_roles` L1227–1248 (`PVEAdmin` is built from admin+user+audit groups, `Mapping.Modify` removed). `Sys.AccessNetwork` was added in libpve-access-control 8.1.2 (changelog).

Fedora (checked 2026-11-08):
- Signed checksum file: https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-45-1.4-x86_64-CHECKSUM (PGP-signed; the copy I fetched came from the `ftp.uni-stuttgart.de` mirror; **PGP signature not verified here**)
- Image: https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2 (606,732,288 bytes)
- Release metadata: https://fedoraproject.org/releases.json (lists the same sha256 for the Cloud_Base Generic qcow2; it also has "45 Beta" rows for the same files, so confirm GA status at pin time)
- `dl.fedoraproject.org` sits behind an Anubis proof-of-work challenge for scripted clients; a browser or `curl` with the mirror URL works.

Not read (blocked for scripted clients): Fedora kickstarts (`gitlab.com/fedora/cloud/kickstarts`, Cloudflare challenge). Kernel command line, serial console, and the guest-agent package in the image are therefore *unverified*.

---

## 2. Requirement-by-requirement verdict

| Requirement | Works with API token? | Basis |
|---|---|---|
| Download pinned qcow2 to host | Yes, with privileges in §4 | `proxmox_download_file` → `POST /storage/{s}/download-url` (download_url.go; Status.pm perm block) |
| Checksum pinning | Yes; mismatch aborts | `checksum` + `checksum_algorithm` → `sha256sum`, `hash_required` (Status.pm ~L866–878; Tools.pm ~L1520–1530) |
| Stored as `import` content | Yes on a dir/NFS storage with `import` enabled; PVE ≥ 8.4 | Status.pm ~L844–857; capabilities.go L18–20; Storage.pm L559 |
| Use as boot disk via `import_from` | Yes, with the volid form `local:import/<file>` | Qemu.pm L124–133, L207–246; Storage.pm L620–660 |
| Raw filesystem path for `import_from` | **No.** Root only | Storage.pm L659–660 |
| q35 + OVMF | Yes | `bios = "ovmf"` + `efi_disk` required (virtual_environment_vm.md L342–343) |
| No pre-enrolled Secure Boot keys | Yes: `pre_enrolled_keys = false` (the provider default), sent as `pre-enrolled-keys=0` | custom_efi_disk.go L40–44; vm.go L90 |
| Cloud-init drive on q35 | Yes, on `ide2` (the provider default when `initialization` is set) | virtual_environment_vm.md L177 (q35 supports `ide0`/`ide2`), L396–399 |
| No SSH / no snippets needed | Yes. Inline `user_account` only | download is API-only (download_url.go L24); snippets would need SFTP |
| Disk grows to the requested size | Yes, via a provider resize after import (only if `size` is ≥ image size) | vm.go ~L3455–3475 |
| Root filesystem grows to fill the disk | **Unverified.** Expected from cloud-init `growpart`/btrfs resize on first boot | §9 |

---

## 3. What the repo has today

- Token: `justin@pam!terraform`, privilege-separated (`--privsep 1`), so ACLs must go on the token. Granted in `docs/spec/build-spec.md` L20–29:
  - `pveum aclmod / --token 'justin@pam!terraform' --role PVEVMAdmin`
  - `pveum aclmod /storage/local-lvm --token 'justin@pam!terraform' --role PVEDatastoreUser`
  - `pveum aclmod /sdn/zones/localnetwork --token 'justin@pam!terraform' --role PVENetworkUser`
- Datastore in `CONTEXT.md` L38–39: `local-lvm` ("where VM disks and cloud-init drives live"). No file-based storage is mentioned anywhere in the repo.
- `tofu/modules/vm/main.tf` clones template 9000 (`debian-13-cloud`) with `full = true`. It sets no `machine`/`bios`, so it stays on the i440fx/SeaBIOS default. The Workstation will not be an instance of that module (its shape is set by the GPU doc and ADR 0003).
- `tofu/versions.tf`: `bpg/proxmox = 0.112.0`, OpenTofu/Terraform `1.12.6`.

---

## 4. Required token privileges

Check per call, from the PVE source:

| Operation | Privilege | Path | Built-in role that has it | In repo token today |
|---|---|---|---|---|
| `download-url` (the download) | `Datastore.AllocateTemplate` | `/storage/<image-storage>` | `PVEDatastoreAdmin` (also `PVEAdmin`) | **No** |
| `download-url` (host-network probe guard) | `Sys.AccessNetwork` | `/nodes/<node>` | **Administrator only** (root group) | **No** |
| …alternative to the above | `Sys.Audit` **and** `Sys.Modify` | `/` | `Sys.Modify` is Administrator only | No |
| `import-from` source read | `Datastore.Audit` (or `Datastore.AllocateSpace`) | `/storage/<image-storage>` | `PVEDatastoreUser`, `PVEAuditor`, admin roles | **No** (not on the image storage) |
| Target disk + cloud-init drive + EFI disk | `Datastore.AllocateSpace` (+ `Datastore.Audit`) | `/storage/local-lvm` | `PVEDatastoreUser` | Yes |
| Create VM, config, disks, cloud-init, EFI, start | `VM.Allocate`, `VM.Config.{Disk,CPU,Memory,Network,Options,HWType,Cloudinit}`, `VM.PowerMgmt`, `VM.Audit` | `/` | `PVEVMAdmin` | Yes |
| NIC on `vmbr0` | `SDN.Use` | `/sdn/zones/localnetwork` | `PVENetworkUser` | Yes |
| Clone from a template (fallback only) | `VM.Clone` on the source VM | `/vms/<id>` | `PVEVMAdmin` | Yes |

Notes:
- `Sys.AccessNetwork` is in the root group in `pve-access-control` (AccessControl.pm ~L1137), so `PVEAdmin` does not include it. A custom role must include it explicitly. The PVE docs say it exists "for, e.g., downloading ISOs from any URL", so it grants the token the ability to make the host fetch arbitrary URLs. The narrow upstream `download-url` guard is that privilege, not `Sys.Modify` on `/`.
- `Datastore.AllocateTemplate` is in `PVEDatastoreAdmin`, but that role also grants `Datastore.Allocate` on the storage (storage config and content control). Prefer a custom role.
- `check` in `RESTEnvironment.pm` L352–358 requires every privilege in the list, so the `Sys.Audit`+`Sys.Modify` alternative on `/` means both.

Recommended role (not applied; a decision for the user, §10):

```bash
pveum role add ImageImport -privs "Datastore.AllocateTemplate Datastore.Audit Sys.AccessNetwork"
pveum aclmod /storage/local --token 'justin@pam!terraform' --role ImageImport
pveum aclmod /nodes/pve     --token 'justin@pam!terraform' --role ImageImport
```

The role's `Sys.AccessNetwork` is a no-op on `/storage/local` and `Datastore.AllocateTemplate` is a no-op on `/nodes/pve`. That is harmless. If the live test (§9) shows `Sys.AccessNetwork` is not enough, the fallback guard is `Sys.Audit` + `Sys.Modify` on `/`; both are Administrator-level, so that is a larger change.

---

## 5. Datastore content types

| Storage | Type | Needed content | What it does here |
|---|---|---|---|
| `local` (assumed directory type; **unverified on this host**) | `dir` | add **`import`** (Datacenter → Storage → Content). Path `/var/lib/vz/import/` (Storage.pm L559). | Holds the staged qcow2. bpg says `import` is not enabled by default (download_file.md L18–19). |
| `local-lvm` | `lvmthin` | `images` (already), `rootdir` | Holds the VM disk and cloud-init drive. **Cannot hold `import` or `iso`:** download-url requires `$scfg->{path}`, so it fails with "not a file based storage" (Status.pm ~L817–820). |

Extensions: `.qcow2` is allowed for `import` on PVE ≥ 8.4 (Storage.pm L123, Status.pm ~L844–857). The bpg note about `.qcow2` being rejected applies to `iso` content on older PVE, not to `import`. The repo targets PVE 9.x, so this is fine.

---

## 6. Example HCL sketch (not applied; unverified)

```hcl
# Pinned Fedora Cloud Base image, staged to the host's file-based storage.
resource "proxmox_download_file" "fedora_cloud_base" {
  content_type       = "import"
  datastore_id       = var.image_datastore_id # e.g. "local"; must be file-based with "import" content
  node_name          = var.proxmox_node
  file_name          = "Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2"
  url                = "https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2"
  checksum           = "50bdc5e70f6a24f540932d15411c1c6ae9fcfa40fb990d876d83c5cc823b2ad0"
  checksum_algorithm = "sha256"
  upload_timeout     = 1800 # default 600 s; the image is 606 MB
  overwrite          = false # pinned: never silently replace
}

resource "proxmox_virtual_environment_vm" "workstation" {
  name      = var.workstation_name
  node_name = var.proxmox_node
  machine   = "q35"
  bios      = "ovmf"

  cpu {
    cores = var.cores
    type  = "host"
  }

  memory {
    dedicated = var.memory
  }

  efi_disk {
    datastore_id      = var.datastore_id
    file_format       = "raw"
    type              = "4m"   # see §10: 4m is required for Secure Boot later; SB stays off per ADR 0003
    pre_enrolled_keys = false
  }

  disk {
    datastore_id = var.datastore_id       # local-lvm
    interface    = "scsi0"
    size         = var.disk_size_gb       # must be >= 5 (image virtual size)
    import_from  = proxmox_download_file.fedora_cloud_base.id # "<image-storage>:import/<file>"
    discard      = "on"
    ssd          = true
  }

  network_device {
    bridge = "vmbr0"
  }

  serial_device {
    device = "socket" # *unverified* need for Fedora; kept as in tofu/modules/vm
  }

  initialization {
    datastore_id = var.datastore_id
    interface    = "ide2"                 # q35-safe; provider default
    ip_config {
      ipv4 {
        address = "${var.ipv4}/${var.subnet}"
        gateway = var.gateway
      }
    }
    dns {
      servers = var.dns_servers
    }
    user_account {
      username = var.ci_user
      keys     = [var.ssh_key]
    }
  }
}
```

Notes:
- The download resource ID is `<storage>:<content>/<file>` (resource_download_file.go ~L480), so `import_from = proxmox_download_file.fedora_cloud_base.id` gives the volid form that PVE accepts. It must not be a filesystem path.
- No `decompression_algorithm`: the image is uncompressed and PVE refuses decompression for non-`iso` content (Status.pm ~L896–897).
- `ImportFrom` is not in the provider's diff (custom_storage_device.go L405–415), so a second `plan` should not show the disk as changed. Verify live.
- GPU passthrough (`hostpci`, `vga`), `started`, and the `agent` block are out of scope here; see `docs/research/bpg-gpu-passthrough.md`.

---

## 7. What breaks

1. **Token permission errors on the download.** Without `Datastore.AllocateTemplate` on the image storage, and `Sys.AccessNetwork` (or `Sys.Audit`+`Sys.Modify`) on `/`/node, `download-url` is refused before the download starts (Status.pm L740–752). Fixed by the role in §4.
2. **`local-lvm` is rejected as the staging storage.** It is not file-based (Status.pm ~L817–820). Fixed by staging to a dir storage with `import` content.
3. **`import` content not enabled on the storage.** `download-url` checks `$scfg->{content}->{$content}` (Status.pm ~L817–825). Fixed in the storage config (§5).
4. **Raw `import_from` path is root-only.** Storage.pm L659–660. Using the volid form avoids it.
5. **Compressed images cannot use `decompression_algorithm` for `import`.** Status.pm ~L896–897. A `.qcow2.xz` would need the `iso` route, which bpg says uses `file_id`, not `import_from` (virtual_environment_vm.md L305–314). The Fedora qcow2 is uncompressed, so this does not bite.
6. **PVE before 8.4 rejects `import`.** The provider refuses (capabilities.go L18–20). Repo targets 9.x.
7. **Disk smaller than 5 GiB fails.** Virtual size is 5 GiB; the root partition is 4.9 GiB (§1 image check). The provider resizes after import (vm.go ~L3455–3475), so `size` must be ≥ 5. The default is 8.
8. **PVE does not grow the guest root filesystem.** The btrfs root stays at ~4.9 GiB until the guest grows it. Expected: cloud-init `growpart` + btrfs resize on first boot. *Unverified.*
9. **Download time vs default timeout.** 606 MB with provider default `upload_timeout` 600 s. The example sets 1800 s. Slow links may need more.
10. **Upstream re-publishing the same filename.** Pinned file name plus sha256: PVE aborts on mismatch (Tools.pm ~L1520–1530). With `overwrite = false` the provider never replaces it. Bumping Fedora means changing three values (name, URL, checksum), matching ADR 0003's "rebuild on release" approach.
11. **Secure Boot cannot be turned on later without recreating the EFI disk** if `type = "2m"`. The provider says `4m` is required for Secure Boot (virtual_environment_vm.md L347–348). ADR 0003 keeps SB off now.
12. **Guest console and agent (*unverified*).** I could not read the Fedora kernel command line (`console=`) or whether `qemu-guest-agent` is in the image (kickstart blocked; `btrfs` tools not installed). Do not set `agent { enabled = true }` until confirmed. Keep `serial_device`, as the repo's existing module does, until then.
13. **Clone-vs-import semantics (inferred, unverified).** `import_from` is handled on the create path (vm.go ~L3455), and the provider excludes it from the diff (custom_storage_device.go L405–415). So changing the image name later should not re-import into an existing disk. Treat the image as create-only and check in §9.

What does *not* break (checked):
- No `root@pam`-only settings in this VM's shape. `cpu.affinity`, `hugepages`, and raw `hostpci.id` are not used here (see the GPU research for those).
- No SSH is needed for the image download or the import. (Snippets would need SSH, and this design uses none.)

---

## 8. Fallback: hand-built template

Use this only if the privilege change in §4 or the storage change in §5 is refused. It is a one-time root action on the host, the kind of step that suits the `wizard` skill.

Trade-off: it needs no new privileges and no `import` content, but it adds a second Template that ADR 0003 rejects ("no second Template"). It also has to be rebuilt by hand on every Fedora bump.

Host commands (as root on the PVE node; volume names are examples, read the output of `qm importdisk`):

```bash
# 1. Stage the image in a file-based storage with import content (or wget into /var/lib/vz/import/)
wget -O /var/lib/vz/import/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2 \
  https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2
echo '50bdc5e70f6a24f540932d15411c1c6ae9fcfa40fb990d876d83c5cc823b2ad0  /var/lib/vz/import/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2' | sha256sum -c -

# 2. Create the shell VM (VMID 9001 is an example)
qm create 9001 --name fedora-45-cloud --machine q35 --bios ovmf \
  --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=0 \
  --cpu host --cores 2 --memory 4096 \
  --net0 virtio,bridge=vmbr0 --scsihw virtio-scsi-single \
  --serial0 socket

# 3. Import the disk (qm importdisk converts to raw on local-lvm)
qm importdisk 9001 local:import/Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2 local-lvm --format raw
qm set 9001 --scsi0 local-lvm:vm-9001-disk-1,discard=on,ssd=1 --boot order=scsi0

# 4. Cloud-init drive (ide2 on q35), then size, then template
qm set 9001 --ide2 local-lvm:cloudinit
qm resize 9001 scsi0 32G
qm template 9001
```

Then the Workstation clones 9001 in OpenTofu (`clone { vm_id = 9001, full = true }`, the same pattern as `tofu/modules/vm`). That requires `VM.Clone` on `/vms/9001` (already in `PVEVMAdmin`) and `Datastore.AllocateSpace` on `local-lvm` (already in `PVEDatastoreUser`), so no new privileges are needed.

*Unverified:* `qm importdisk` naming and `efi` creation for a template clone with bpg (the clone copies `efidisk0`, which needs a live check).

---

## 9. Live-test checklist

Run on the PVE host or in a scratch VM before the Workstation spec is finalised.

1. **Versions and storage:** `pveversion` (expect 9.x). `pvesm status` and `cat /etc/pve/storage.cfg`: confirm `local` is `dir` with `path /var/lib/vz`, and that `local-lvm` is `lvmthin`.
2. **Enable `import`** on the chosen image storage (Datacenter → Storage → Content). Confirm `pvesm list <storage> --content import` shows nothing unexpected.
3. **Current token rejected (negative):** `tofu apply` with only `proxmox_download_file` and the current ACLs. Expect a permission error. Confirms the gap in §3.
4. **Role works (positive):** after the `ImageImport` role in §4, the same apply succeeds. Check the task log shows "checksum verified" (Tools.pm / Status.pm print).
5. **Narrow privilege test:** confirm `Sys.AccessNetwork` on `/nodes/pve` alone is enough (no `Sys.Audit`/`Sys.Modify` on `/`). If it fails, record the exact message.
6. **Checksum enforcement:** temporarily use a wrong `checksum` on a scratch name. Expect "checksum mismatch … aborting". Confirms the abort path.
7. **Create with `import_from`:** `qm config <vmid>` after apply shows `scsi0` on `local-lvm` with no leftover `import-from`. Disk size equals `disk.size`.
8. **Boot:** UEFI boot reaches GRUB and the kernel. `/sys/firmware/efi` exists in the guest.
9. **Secure Boot off:** `mokutil --sb-state` (or `od -An -tu1 /sys/firmware/efi/efivars/SecureBoot-*`) reports disabled.
10. **Cloud-init ran:** `cloud-init status --long`, user `justin` exists with the SSH key, and the cloud-init drive is on `ide2` (`qm config <vmid>`).
11. **Root filesystem grown:** `lsblk`, `btrfs filesystem usage /` (or `df -h /`). Expect the root to fill the disk. If not, the guest needs the grow step (*unverified*).
12. **Guest facts:** `cat /proc/cmdline` (serial console args), `rpm -q qemu-guest-agent`. Decide the `agent` and `serial_device` settings from this.
13. **Idempotence:** a second `tofu plan` shows no change for the disk or the download. Confirms the `ImportFrom` diff exclusion.
14. **Token negatives (expected to fail, which confirms the model in §3 and §7):** set a raw `import_from = "/var/lib/vz/import/..."` path, and set `cpu.affinity`. Expect "Only root can pass arbitrary filesystem paths" and "only root can set …".
15. **Image integrity (optional, done offline already):** `sha256sum` on the host file matches §1.

---

## 10. Decisions not made here

1. **Which storage stages the image.** Recommended: the existing `local` directory storage with `import` added, so no new storage is needed. Alternative: a new directory storage on the NVMe (the GPU doc's §7.2 option). Choose one.
2. **Token shape.** Recommended: the custom `ImageImport` role in §4. Rejected alternatives: `PVEDatastoreAdmin` on the image storage (broader; grants `Datastore.Allocate`), `Sys.Audit`+`Sys.Modify` on `/` (Administrator-level), root@pam (breaks the token decision).
3. **Fallback yes/no.** The hand-built template (§8) is only needed if (1) or (2) is refused. It conflicts with ADR 0003's no-second-Template choice, so accepting it means amending the ADR.
4. **EFI variable template: `2m` or `4m`.** The provider default is `2m`. This doc recommends `4m` with `pre_enrolled_keys = false`, because `4m` is what Secure Boot needs and changing it later means recreating the EFI disk (§7 item 11). ADR 0003 keeps Secure Boot off now. The choice is still the user's.
5. **Fedora image variant.** This doc pins the standard `Cloud-Base-Generic` qcow2 (BIOS + ESP). Fedora also publishes `Cloud-Base-UEFI-UKI-45-1.4.x86_64.qcow2` (sha256 `b8da44c0c57fa3e98cf2e4c85b6ca8b93365e1ed9e05ddd996bbc9a3a116a491`). Its layout was not examined here; it may matter for Secure Boot later.
6. **Disk size, guest agent, serial console, VGA.** These belong to the Workstation spec and the GPU doc; this doc only sets the constraint (≥ 5 GiB).
7. **Pin update policy.** This doc pins `45-1.4`. Whether the pin moves with Fedora's `dnf system-upgrade` cadence (ADR 0003) or with each new Cloud Base release is still open.

---

## 11. Verification status

- **Verified from source (v0.112.0 provider; PVE commits in §1):** the download and import API paths, the privilege checks, the checksum behaviour, the content and extension rules, root-only paths, the EFI and cloud-init defaults.
- **Verified from the image (offline):** qcow2 virtual size 5 GiB; no backing file; GPT with `EF02` BIOS boot (2 MiB), `EF00` EFI System Partition (100 MiB), and a root partition type `8304` (4.9 GiB); root filesystem btrfs (`blkid`); sha256 matches the signed checksum file's entry (PGP signature not checked).
- **Not verified:** anything that needs a boot, a host, or the Fedora kickstarts. This includes the live checks in §9, the kernel command line, the guest-agent package, root-partition auto-growth, `qm importdisk` naming, and whether `local` is a directory storage on this host.
