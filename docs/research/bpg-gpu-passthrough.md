# Research: GPU passthrough in the bpg/proxmox provider (v0.112.0)

Ticket: #86 "Research GPU passthrough support in the bpg/proxmox provider" (parent map #84).
Question: how does `bpg/proxmox` 0.112.0 (API-token auth) express a GPU passthrough VM, and what needs root?
Prior provider research: `docs/research/proxmox-provider.md`.

Scope: provider behaviour verified by reading the v0.112.0 source and docs; Proxmox VE behaviour verified by reading the PVE source and admin guide at the commits listed in Sources. **Nothing here was run against a live PVE host.** Items marked *unverified* need a live test.

---

## TL;DR

1. **Use `proxmox_hardware_mapping_pci` and `hostpci { mapping = ... }`.** A mapping is the only PCI form a token can use without root. Raw `hostpci { id = ... }` is root-only in PVE, and a token is never treated as root (see §3).
2. **The mapping resource is one function per `map` entry.** The provider's path validator rejects `;`-joined multi-function paths, so the RTX 3080's GPU and HDMI-audio functions need two mappings and two `hostpci` blocks.
3. **Root-only settings are not reachable with an API token:** CPU `affinity`, `memory.hugepages`/`keep_hugepages`, `kvm_arguments`, raw `hostpci.id`, `hostpci.rom_file`, `amd_sev`, `rng`. Affinity and hugepages are the two that matter for the "8 pinned P-cores" sizing target.
4. **Recommended VM shape:** `machine = "q35"`, `bios = "ovmf"` with an `efi_disk`, `cpu.type = "host"`, `memory.floating = 0` (ballooning off, which is also the default), `started = false` for on-demand, and `hostpci` blocks with `pcie = true` and `xvga = true` on the GPU function.
5. **Decision needed (affinity/hugepages):** keep the token-only auth and drop provider-managed pinning, pin from the host side outside the provider, or add a root@pam auth path for this one VM. See §6.

---

## 1. Sources

Provider (bpg/terraform-provider-proxmox, tag `v0.112.0`, commit `ed6cba4`, 2026-09-04):
- Resource docs, mapping: `docs/resources/hardware_mapping_pci.md` (current name) and `docs/resources/virtual_environment_hardware_mapping_pci.md` (deprecated alias)
- VM resource docs (hostpci, usb, cdrom, bios, efi_disk, cpu, memory, numa, kvm_arguments, root-only notes): `docs/resources/virtual_environment_vm.md`
- Example HCL (commented hostpci/usb): `example/resource_virtual_environment_vm.tf` ~L200–215
- Mapping path validator: `fwprovider/types/hardwaremapping/path.go:44`; schema use `fwprovider/cluster/hardwaremapping/resource_pci.go:240–247`
- VM schema/code: `proxmoxtf/resource/vm/vm.go` (hostpci schema ~L1047–1100, `vmGetHostPCIDeviceObjects` ~L3918, cdrom default `dvCDROMInterface = "ide3"` L67, CPU affinity L731 / update L6442, `cpu.architecture` root check L3003)
- CPU type validator: `proxmoxtf/resource/vm/validators.go:65` (no `hidden` field exists anywhere in the provider; `grep -i hidden` on `vm.go` returns 0)
- API body types (confirms field-to-PVE-key mapping, e.g. `KVMArguments` → `args`, `CPUAffinity` → `affinity`): `proxmox/nodes/vms/vms_types.go`
- Token auth: `proxmox/api/token_auth.go:29–35` (`IsRoot` returns true when the token's username is `root@pam`)

Proxmox VE (git.proxmox.com):
- `qemu-server` `afbc929` (2026-11-07): `src/PVE/API2/Qemu.pm` (permission checks, ~L811–1075, `check_hostpci_perm` ~L946, `check_vm_create_hostpci_perm` ~L968); `src/PVE/QemuServer/PCI.pm` (`hostpci` schema, mapping resolution ~L452–475, `x-vga`/`rombar`/`pcie` options); `src/PVE/QemuServer/CPUConfig.pm:313` (`hidden`), `src/PVE/QemuServer/Memory.pm`
- `pve-manager` `a5355c3`: `src/PVE/API2/Cluster/Mapping/PCI.pm` (mapping CRUD perms), `src/PVE/API2/Hardware/PCI.pm` (mdev/hardware listing perms)
- `pve-access-control` `bbc4ed6`: `src/PVE/AccessControl.pm` `verify_token` (~L476–505), `src/PVE/RPCEnvironment.pm` (~L180–200, token-user permission path)
- `pve-docs` `54d30e6`: `qm-pci-passthrough.adoc` (IOMMU, GPU/OVMF guidance L296–400, `x-vga`/`pcie`/`rombar`/`romfile` L345–356), `qm.adoc` (CPU affinity L434–450, NUMA L699, ballooning L764–770, CPU model/ACL L555–568, resource mappings L2240–2275), `pveum.adoc` (privileges L885–892)

Note: the provider's `docs/index.md` (example role at L181) lists `Mapping.Use`, `Mapping.Modify`, `Mapping.Audit`, `VM.Config.HWType` among others; it is an example, not a minimum (the doc says so at L184).

---

## 2. Resource mappings (PCI)

### 2.1 Resource name

- Current name: **`proxmox_hardware_mapping_pci`** (provider v0.112.0, `docs/resources/hardware_mapping_pci.md`).
- `proxmox_virtual_environment_hardware_mapping_pci` is a deprecated alias, removed in v1.0 (its doc page carries the deprecation note; `fwprovider/migration/migration.go:48`). Use the new name.
- USB equivalent: `proxmox_hardware_mapping_usb` (`docs/resources/hardware_mapping_usb.md`). Directory mappings: `proxmox_hardware_mapping_dir`.

### 2.2 Schema

```hcl
resource "proxmox_hardware_mapping_pci" "rtx3080" {
  name            = "rtx3080"                  # required
  comment         = "RTX 3080 over USB4 (DEG2)" # optional
  mediated_devices = false                     # optional; leave off for the 3080
  map = [{                                     # required, set
    node         = "pve"                       # required
    path         = "0000:05:00.0"              # required; one function
    id           = "10de:2206"                 # required; vendor:device
    subsystem_id = "10de:xxxx"                 # optional, but mapping is "incomplete" without it
    iommu_group  = 12                          # optional, but mapping is "incomplete" without it
    comment      = "GPU function"              # optional
  }]
}
```

Values above are placeholders; the real BDF, IDs and IOMMU group come from the host (`lspci -nnk`, `/sys/kernel/iommu_groups`).

Provider constraints found in source:
- **`path` regex** `^[a-f0-9]{4,}:[a-f0-9]{2}:[a-f0-9]{2}(\.[a-f0-9])?$` (`fwprovider/types/hardwaremapping/path.go:44`). This accepts one function per entry. PVE's own API accepts `;`-joined paths (the code splits on `;` at `qemu-server/.../PCI.pm:466`), but bpg rejects them. **So a GPU and its audio function are two `map` entries in two mappings, not one entry.**
- `iommu_group` and `subsystem_id` are optional in the API but the docs say omitting them leaves the mapping incomplete. Set them.
- Mappings are cluster-wide but each `map` entry is per node. A mapping applied to one node only is fine for a single host.

### 2.3 Permissions to create and read mappings

From PVE source:
- Create/update/delete a PCI mapping: `Mapping.Modify` on `/mapping/pci` (or on `/mapping/pci/<id>` for update) — `pve-manager` `PVE/API2/Cluster/Mapping/PCI.pm` L192, L231, L283.
- Read a mapping: any of `Mapping.Use`, `Mapping.Modify`, `Mapping.Audit` on `/mapping/pci/<id>` — same file L149–155.
- Listing raw PCI devices (`hardware_pci` data source) needs `Sys.Audit` or `Sys.Modify` on `/` — `PVE/API2/Hardware/PCI.pm` L24. Mapping mdev-type lookup has the same global-or-mapping rule (L180–187, L238–247).

---

## 3. Passing a device to a VM (`hostpci`)

### 3.1 Block shape

```hcl
hostpci {
  device  = "hostpci0"     # required; hostpci0..hostpci15 (see note)
  mapping = "rtx3080"      # use this OR id
  pcie    = true           # PCIe port; q35 only
  xvga    = true           # primary GPU; `vga` is ignored when set
  rombar  = true           # default true; set false only if the device needs it
  # id = "0000:05:00.0"    # raw BDF; root-only (see below)
  # rom_file = "x.rom"     # root-only
  # mdev   = "..."         # mediated devices; not used for RTX 3080
}
```

- `device`: docs say 0–15 (`virtual_environment_vm.md` L364–365). The code caps at 16 (`maxResourceVirtualEnvironmentVMHostPCIDevices = 16`, `vm.go:156`). **The schema description in `vm.go:1059` still says 0–3; it is stale.**
- `xvga`, `pcie`, `rombar`, `rom_file`, `mdev`: all map to the PVE `hostpciN` string options (`qm-pci-passthrough.adoc` L345–356).
- `pcie = true` requires `machine = "q35"` (PVE: "PCIe is only available for q35", `qm-pci-passthrough.adoc` L16–17, L348–350).

### 3.2 Mapping vs raw ID

| | `mapping = "name"` | `id = "BDF"` |
|---|---|---|
| Who can set it (PVE) | non-root with `Mapping.Use` on `/mapping/pci/<name>` **and** `VM.Config.HWType` on the VM (`API2/Qemu.pm` L954–956) | root@pam only (`API2/Qemu.pm` L953: "only root can set 'hostpciN' config for non-mapped devices") |
| Works with `api_token` | **yes** | no (provider doc `virtual_environment_vm.md` L366–368 says so; PVE enforces it) |
| If the device moved (TB re-enumeration) | PVE re-validates the mapping's IOMMU group / IDs when the VM starts (`PCI.pm` L462–467: "hardware probably changed") | none; PVE uses the BDF as-is |
| If the device is absent | VM start fails: `PCI device mapping not found` (`PCI.pm` L459) | VM start fails on the missing BDF |

Use `mapping`.

### 3.3 Why a token can't use raw IDs or other root-only settings

PVE gates these on the string `$authuser eq 'root@pam'`, for example `API2/Qemu.pm` L895, L913, L936, L949, L971, L1026, L1070. An API-token request's `authuser` is the **token ID** (`root@pam!<name>`):
- `verify_token` returns the token ID (`pve-access-control/src/PVE/AccessControl.pm` L476–505).
- The permission path for a token user is keyed on that token ID (`RPCEnvironment.pm` L180–200).

So `root@pam!<token>` is **not** `root@pam` for these checks, even though it may carry Administrator permissions through its role. bpg's own `tokenAuthenticator.IsRoot` returns true for a root token (`proxmox/api/token_auth.go:29–30`), so the provider does not stop these fields from being sent. PVE then rejects them with "only root can set '...' config". **Treat this as the working model until tested live.**

### 3.4 Other PCI-specific root items

- `romfile`: "only root\@pam can set 'romfile' option" (`API2/Qemu.pm` L962).
- `rom_file` in the provider: same root-only restriction.

---

## 4. Root-only settings (token cannot set)

Collected from the provider docs (`virtual_environment_vm.md`) and confirmed in PVE source where noted.

| Setting | Provider attribute | Provider docs | PVE source |
|---|---|---|---|
| CPU pinning | `cpu.affinity` | L274–275: "only allowed for `root@pam`" | not in any allowed-option hash, so falls to the `die "only root can set '$opt' config"` branch (`API2/Qemu.pm` ~L1070) |
| Hugepages | `memory.hugepages`, `memory.keep_hugepages` | L483: "only allowed for root@pam"; also requires `cpu.numa` | same fallthrough |
| Raw KVM args | `kvm_arguments` (maps to `args`) | not marked; body type `KVMArguments json:"args"` (`vms_types.go` L91) | `args` is not in an allowed list → root only |
| Raw PCI ID | `hostpci.id` | L366–368 | `API2/Qemu.pm` L953 |
| PCI ROM file | `hostpci.rom_file` | L377–378 | `API2/Qemu.pm` L962 |
| Raw USB host ID | `usb.host` (not `spice`) | L389 | `API2/Qemu.pm` L903 |
| CPU architecture | `cpu.architecture` | `vm.go` L3003–3009 (provider checks `IsRootTicket`) | — |
| AMD SEV | `amd_sev` | `virtual_environment_vm.md` L155, L715 | — |
| RNG | `rng` | L546: "can only be set by root@pam" | — |
| Cloud-init package upgrade | `initialization.upgrade` | L440 | — |

Not root-only and fine with a token: `cpu.type`, `cpu.cores`, `cpu.numa` (flag), `memory.dedicated`/`floating`, `machine`, `bios`, `efi_disk`, `cdrom`, `disk`, `hostpci.mapping`, `usb.mapping`, `started`, `vga`.

Note: `cpu.numa` and the `numa` block are under `VM.Config.CPU` (`API2/Qemu.pm` L1043–1045 `$cpuoptions`/`numa\d+`), so they are token-accessible.

---

## 5. VM shape for a GPU guest

### 5.1 Machine, firmware, GPU

- `machine = "q35"` (provider doc L468–470; PVE recommends it for GPUs, `qm-pci-passthrough.adoc` L300–302).
- `bios = "ovmf"` with an `efi_disk` block (required when `bios` is `ovmf`, `virtual_environment_vm.md` L342–343). PVE: OVMF needs a UEFI-capable GPU ROM; otherwise use SeaBIOS (`qm-pci-passthrough.adoc` L301–305). Whether this specific RTX 3080 has a UEFI-capable ROM is *unverified*; check on the card.
- `xvga = true` on the GPU function makes it the primary GPU; `vga` is then ignored (provider L379–380, PVE L345–347).
- PVE suggests `disable_vga=1` for vfio-pci on the host to skip legacy VGA arbitration (`qm-pci-passthrough.adoc` L308–316). That is a host modprobe change, not a provider setting; it belongs in Ansible on the host, not in the VM resource.

### 5.2 CPU

- `cpu.type = "host"`: accepted by the provider's validator and documented (`virtual_environment_vm.md` CPU type list; `validators.go` CPUTypeValidator). The existing module already uses it (`tofu/modules/vm/main.tf` L10–13).
- `cpu.cores = 8` gives 8 vCPUs. **The provider cannot pin them** without root (§4). The topology of P-cores vs E-cores on the 285HX is a host question: on a Linux host, the hybrid CPU ids can be read from `/sys/devices/cpu_core/cpus` and `/sys/devices/cpu_atom/cpus` (standard Intel hybrid sysfs; *unverified on this host*).
- `cpu.numa`: enables NUMA; required for hugepages (§4).
- **Hyper-V / NVIDIA Error 43 workaround (`hidden`) is not available.** PVE has a `hidden` CPU option (`qemu-server/src/PVE/QemuServer/CPUConfig.pm:313`), but the provider has no attribute for it and its `cpu.type` validator accepts only a type name or `custom-*`. The only pass-through is `kvm_arguments`, which is root-only. **For a Linux guest with the NVIDIA proprietary driver, this is not needed**; Error 43 is a Windows-driver symptom.

### 5.3 Memory

- `memory.dedicated = 32768` (MB) is the sizing target from the map.
- `memory.floating = 0` disables the balloon device (`virtual_environment_vm.md` L473–474). It is the default, so ballooning is off unless you set `floating` to the same value as `dedicated`.
- `memory.hugepages`: root-only (§4). Skip unless the root decision in §6 changes.
- NUMA `numa { device, cpus, memory, hostnodes, policy }` (provider L485–491): optional for a single-socket layout; not required for this VM without hugepages.

### 5.4 Start behaviour (on-demand)

- `started = false` and `on_boot = false` (provider L570 `started`; `on_boot` standard). The map says the VM is normally off.
- If the eGPU (USB4/TB) is not connected when the VM is started, the mapping lookup fails: `PCI device mapping not found` (`PCI.pm` L459). That fails the start; it does not fall back to anything. Starting a VM while the DEG2 is off is an error, not a silent no-GPU boot. (Provider-side start orchestration is out of scope for this research.)

---

## 6. Decision: how to get CPU pinning and hugepages with an API token

The 8-pinned-P-core target needs `cpu.affinity`. The token cannot set it (§3.3, §4). Options:

| Option | What it costs | Verified? |
|---|---|---|
| **A. Drop provider-managed pinning.** Use `cpu.cores = 8` with no affinity; let PVE/kernel schedule. Keep token-only auth. | Less deterministic latency under load; E-cores may be used. | Yes (source) |
| **B. Pin host-side outside the provider.** Ansible/systemd sets the affinity of the VM's `kvm` process after start (`taskset` or a cgroup `AllowedCPUs`). PVE's own `affinity` is set through `taskset` (`pve-docs/qm.adoc` L447). | Host-side scripting to maintain; the pinning is not in the VM resource. | *Unverified* |
| **C. Second provider alias authenticated as root@pam** (password/ticket) used only for this VM, with `affinity`/`hugepages` set there. | Breaks the token-only auth decision in the repo; root secret handling. | Yes (source) |

**Recommendation:** start with **A**. Measure whether scheduling jitter matters for streaming (Sunshine encode latency) before choosing B or C. Record the choice in `CONTEXT.md` or an ADR; this research does not decide it.

---

## 7. Disks, ISO, and NVMe

### 7.1 Creating from ISO (no template clone)

- Omit the `clone` block; the VM is created from scratch (provider `virtual_environment_vm.md`, `clone` is optional).
- `cdrom { file_id = "local:iso/<name>.iso" }` attaches the ISO.
- **Gotcha:** the cdrom default interface is `ide3` (`vm.go:67`). The provider doc says the q35 machine type supports only `ide0` and `ide2` of the IDE interfaces (`virtual_environment_vm.md` L177). **Set `interface = "ide2"` on q35.**
- Remove the cdrom (`file_id = "none"`) after install, or leave it empty.

### 7.2 Extra data disk on another datastore

```hcl
disk {
  datastore_id = "<other-datastore>"   # must exist on the node
  interface    = "scsi1"
  size         = 500                   # GB
  file_format  = "raw"                 # or qcow2 on a file-based datastore
  iothread     = true
  discard      = "on"
  ssd          = true
}
```

Needs `Datastore.AllocateSpace` (and `VM.Config.Disk`) on the target storage.

### 7.3 Whole-NVMe passthrough

- bpg has no disk-level passthrough. Passing a whole NVMe means a **PCI mapping of the NVMe controller** (`class 0108`) and `hostpci { mapping = ... }`, the same path as the GPU.
- Consequences: the host loses the drive while the VM owns it; the controller must be isolated in its own IOMMU group (`qm-pci-passthrough.adoc` L151–166); it must not be the drive holding the Proxmox root or any host-used pool. *Unverified* on this hardware.
- Alternative: a datastore on the NVMe (LVM-thin/ZFS/dir), then `disk { datastore_id = ... }`. No root or IOMMU needed, at some cost in raw performance. This is the simpler default unless measurement says otherwise.

---

## 8. USB devices

- `usb { mapping = "<name>" }` with `Mapping.Use` on `/mapping/usb/<name>` (PVE `API2/Qemu.pm` L924–925). Create the mapping with `proxmox_hardware_mapping_usb`.
- `usb { host = "vid:pid" }` is root-only for non-`spice` values (`API2/Qemu.pm` L903; provider L388–391).
- `usb3 = true` makes it a USB3 device (provider L391–392).
- Mapped USB devices are not needed for the GPU path; a USB4/TB device used by the DEG2 itself does not need VM passthrough.

---

## 9. Token privileges (summary)

Derived from the PVE checks above; a minimal set has not been tested live.

| Need | Privilege | Where |
|---|---|---|
| Create/update PCI mapping | `Mapping.Modify` | `/mapping/pci` |
| Use PCI mapping in VM | `Mapping.Use` | `/mapping/pci/<name>` |
| Set `hostpci` on the VM | `VM.Config.HWType` | VM (`API2/Qemu.pm` L956) |
| Set `cpu`, `numa` | `VM.Config.CPU` | VM |
| Set `memory` | `VM.Config.Memory` | VM |
| Set `cdrom`, `disk`, `efi_disk` storage | `VM.Config.CDROM`, `VM.Config.Disk`, `Datastore.AllocateSpace` | VM / storage |
| Set `bios`, `machine`, general options | `VM.Config.Options`, `VM.Config.HWType` | VM |
| Create/delete VM | `VM.Allocate` (plus `VM.Audit`) | pool/node |
| Read mappings | `Mapping.Audit` (or `Mapping.Use`/`Modify`) | `/mapping/pci/<name>` |
| Read raw PCI (data source) | `Sys.Audit` | `/` |

- Token privsep: the provider doc example uses `--privsep=0` (`docs/index.md` L196). With privsep=1, the ACL must be granted to the token itself.
- `index.md` L181 is an example role with many privileges; it is "likely too permissive" per its own note (L184).

---

## 10. Gaps and gotchas

1. **Stale schema description** `vm.go:1059` says `hostpci` 0–3; the code allows 0–15. Doc fix only.
2. **Mapping path is one function**; GPU audio is a second mapping. The Thunderbolt/USB4 path may change BDFs on reconnect (*unverified*); the mapping's `path` must be updated when that happens, and the provider will show drift.
3. **`cdrom` default interface is `ide3`**, invalid on q35 (§7.1).
4. **`hidden` / Error 43**: not exposed; not needed for a Linux guest.
5. **Root-only settings** silently need a root path (§4, §6).
6. **Mappings' `iommu_group` / `subsystem_id`** must be filled in, or the mapping is incomplete (§2.2).
7. **Provider deprecation**: old mapping resource name `proxmox_virtual_environment_hardware_mapping_pci` is removed in v1.0.
8. **`started` and `on_boot`** must be set explicitly for the on-demand model (§5.4).

---

## 11. Worked shape (for the build ticket; not applied)

```hcl
resource "proxmox_hardware_mapping_pci" "rtx3080_gpu" {
  name = "rtx3080-gpu"
  map = [{ node = "pve", path = "<GPU_BDF_FN0>", id = "10de:2206",
           subsystem_id = "<sub>", iommu_group = <N> }]
}

resource "proxmox_hardware_mapping_pci" "rtx3080_audio" {
  name = "rtx3080-audio"
  map = [{ node = "pve", path = "<GPU_BDF_FN1>", id = "10de:1aef",
           subsystem_id = "<sub>", iommu_group = <N> }]
}

resource "proxmox_virtual_environment_vm" "workstation" {
  name      = "workstation"
  node_name = "pve"
  vm_id     = <id>
  started   = false
  on_boot   = false

  machine = "q35"
  bios    = "ovmf"
  efi_disk { datastore_id = "local-lvm" }

  cpu {
    type  = "host"
    cores = 8
    # affinity: root-only; see §6
  }

  memory {
    dedicated = 32768
    floating  = 0
  }

  hostpci {
    device  = "hostpci0"
    mapping = proxmox_hardware_mapping_pci.rtx3080_gpu.name
    pcie    = true
    xvga    = true
  }
  hostpci {
    device  = "hostpci1"
    mapping = proxmox_hardware_mapping_pci.rtx3080_audio.name
    pcie    = true
  }

  cdrom {
    file_id   = "local:iso/cachyos-<ver>.iso"
    interface = "ide2"
  }

  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    size         = 120
  }

  network_device { bridge = "vmbr0" }
}
```

Placeholders in `<>` must come from the host. This is a shape check against the schema, not a tested config. The build ticket must run `tofu validate` and a plan against the live provider before applying.

---

## 12. Open questions for live testing

1. Does a `root@pam!<token>` (privsep=0) get "only root can set 'affinity'" in practice? (Expected yes, from §3.3.)
2. Does a mapping with the GPU's `path` and `iommu_group` pass PVE's start validation on the MS-02 host? (Requires the device connected.)
3. Are the GPU and its audio function in the same IOMMU group behind the TB tunnel? If not, a mapping-level ACS question arises. *Unverified.*
4. Does the RTX 3080 advertise UEFI (OVMF) ROM support on this card? (PVE guide L303–305.) *Unverified.*
5. After a TB disconnect/reconnect, does the BDF change? If so, does the mapping's `path` need reapplying (and does the provider's drift detection show it)? *Unverified.*

---

## 13. Impact on map #84

- Blocks #90 and #91 per the issue metadata: the VM shape (§5) and the root decision (§6) are the inputs.
- Answers the map's "exact CPU pinning and topology" item only partially: pinning is root-only; topology needs host-side confirmation.
