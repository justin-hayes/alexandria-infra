# Research: Reproducible CachyOS provisioning on Proxmox

Ticket: #88 — "Research reproducible CachyOS provisioning on Proxmox" (child of map #84, Workstation VM).
Date: 2026-11-08
Branch: `research/cachyos-provisioning` (not for merge; findings only)
Scope: Workstation VM guest OS — CachyOS, built reproducibly, then configured by Ansible. Checked against primary sources: CachyOS wiki (`CachyOS/wiki`, branch `next`), CachyOS repo databases, New-Cli-Installer source, archinstall source, Proxmox docs, Intel ARK. Items I could not verify are marked **unverified**.

## Recommendation (TL;DR)

1. **Do not clone CachyOS from a cloud image.** CachyOS publishes no cloud image, and its wiki says installing on a VM is "not recommended". Build the template from the **CachyOS ISO with Packer `proxmox-iso`**, using an unattended install. Cloud-init is not needed for the template; Ansible does per-host configuration.
2. **Use the CachyOS CLI installer (`cachyos-installer --config`, New-Cli-Installer) for the unattended install.** It has a documented headless JSON config and ships on the CachyOS ISO. It runs `post_install` on the live host after the target is unmounted, not in a chroot. A post-install step that changes the target must mount it again itself.
3. **Fallback if the CLI installer proves unreliable: archinstall** (`--config` + `--creds` + `--silent`). It is Arch-only, so CachyOS repos and kernel must be added in a `custom_commands` step. The CachyOS ISO does not ship archinstall; it must be installed from Arch `extra` on the live system (untested).
4. **Minimum first-boot contract for Ansible:** a sudo user, `sshd` running, Python 3 present, DHCP networking, and an SSH authorized key. The desktop installer path does not install authorized keys, so the template build (Packer provisioner) must add the key. Everything else is Ansible's job.
5. **Set the VM CPU type to `x86-64-v3` explicitly in the template.** The installer picks the CachyOS repo from CPU flags seen by the guest. Proxmox's default `kvm64` has no AVX, so the guest falls back to the base `cachyos` repo. `host` gives the v3 repo but breaks live migration. (See section 4.)
6. **Sunshine is in the CachyOS base repo** (`sunshine-2026.1103.235308-1`). It is not AUR-only. No AUR exception is needed for the Workstation VM.
7. **Ansible manages pacman through `community.general.pacman`**, not an AUR helper. Keep the Workstation VM to official and CachyOS repo packages.
8. **Updates: pin the kernel, snapshot before upgrades.** Use `linux-cachyos-lts` as a fallback kernel and `IgnorePkg` in `/etc/pacman.d/offline.conf` to hold a kernel. The CachyOS archive is a per-package store, not dated repo snapshots, so a full rollback to a date is not supported.

---

## 1. Does CachyOS support cloud-init?

### 1a. CachyOS: no cloud image, no cloud-init path

- CachyOS distributes ISOs only. The CachyOS wiki's "Preparation steps" page says: **"It is not recommended to install CachyOS on a virtual machine."** Minimum RAM is 3 GB, recommended 8 GB; x86-64-v3 CPU recommended.
  - Source: `https://github.com/CachyOS/wiki/blob/next/src/content/docs/installation/installation_prepare.mdx` (line 14).
- I found no CachyOS-published cloud image and no cloud-init package in the CachyOS repos. **Absence not exhaustively verified**: I checked the CachyOS repo databases listed in section 4, not every package file.

### 1b. Arch cloud image converted to CachyOS: viable but a hybrid

- Arch publishes a cloud image: `https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2` (with `.SHA256` and `.sig`). The "latest" build during research was dated 2026-11-01. A `-basic` variant also exists. Verify checksum and signature before use.
- ArchWiki Cloud-init page: install the `cloud-init` package; the default config creates user `arch`, grants sudo NOPASSWD, locks the password, and takes SSH keys from the datasource.
  - Source: https://wiki.archlinux.org/title/Cloud-init
- Converting this to CachyOS means adding the CachyOS repos and swapping the kernel. That is a post-install step, so the result is "Arch + CachyOS overlay", not a CachyOS install. CachyOS's tooling assumes its installer laid out the system (Btrfs layout, Snapper, Limine), so the conversion is **not a supported path** and should not be the template source.

### 1c. Proxmox side

- Proxmox Cloud-Init Support wiki: attach the cloud-init drive (`qm set <id> --ide2 local-lvm:cloudinit`), set serial console (`--serial0 socket --vga serial0`), then `qm template <id>`.
  - Source: https://pve.proxmox.com/wiki/Cloud-Init_Support

**Conclusion for 1:** cloud-init is possible only with the Arch cloud image, which makes the guest "Arch with CachyOS overlaid". The clean route is an ISO-built template with no cloud-init dependency.

---

## 2. Unattended install paths

Four paths were evaluated. Ranking is by fit for a reproducible template.

| Path | Unattended | Official CachyOS support | Repo fit | Verdict |
|---|---|---|---|---|
| A. CachyOS CLI installer (`cachyos-installer --config`, New-Cli-Installer) | Yes, JSON with `headless_mode` | Yes (CachyOS project) | High | **Primary** |
| B. archinstall (`--config --creds --silent`) | Yes | Arch-only; no CachyOS repos | Medium | **Fallback** |
| C. Packer `proxmox-iso` with ISO + answer file | Yes (drives the installer via boot command) | Depends on A or B | High | **Template builder** (wraps A) |
| D. Hand-built template (manual install, then `qm template`) | No | — | Low (not reproducible) | Reject |

### 2a. A: CachyOS CLI installer (New-Cli-Installer)

- The ISO ships it: `cachyos-cli-installer-new` is in CachyOS-Live-ISO `archiso/packages_desktop.x86_64` and CachyOS-CLI-ISO `archiso/packages.x86_64`. Binary: `cachyos-installer`. Must run as root with network.
  - Source: https://github.com/CachyOS/CachyOS-Live-ISO and https://github.com/CachyOS/CachyOS-CLI-ISO (package lists).
- Invocation: `sudo cachyos-installer --config settings.json`. A config with `"headless_mode": true` installs unattended.
- **Headless required keys** (all others have defaults): `device`, `fs_name`, `partitions` (or `allow_auto_partition`), `user_name`, `user_pass`, `root_pass`. A desktop install also needs `desktop` (for example `kde`, `gnome`, `xfce`). Defaults: `hostname` `cachyos`, `locale` `en_US.UTF-8`, `timezone` `UTC`, `kernel` `linux-cachyos`, `bootloader` `grub`.
- Unknown keys are **rejected** with an error, and enumerated values are validated. A typo fails the run.
- `allow_auto_partition` erases the target device. Treat as destructive; the template build should be the only consumer.
- `post_install` (path to a script) runs **only on success**, on the live host, after the target is unmounted. The script must mount the target itself to change it.
- Extra packages on desktop installs: `netinstall_groups` (names from `net-profiles.toml`, such as "Gaming Support", "Multimedia & Codecs", "Office Suite"), and `net_profiles_path` (a URL or `file://` overlay). `server_extra_packages` applies only to server profiles.
- SSH and base packages: `sshd` is enabled for all installs via `net-profiles.toml` `[services]`. The base list includes `openssh` and `python`. `qemu-guest-agent` is **not** in the base list. `ssh_authorized_keys` is only honored for server profiles, so desktop installs get no authorized key.
- Sources:
  - https://github.com/CachyOS/New-Cli-Installer `docs/config.md` (keys and headless defaults)
  - `installer-lib/src/run_from_config.cpp:45-50` (post_install timing)
  - `installer-lib/src/cleanup.cpp:30` (unmount before post_install)
  - `net-profiles.toml` (services and package groups)
- **Open:** whether a headless desktop install boots on Proxmox OVMF q35 (needs a test build). Whether `chwd -a` does anything useful inside a VM is unverified.

### 2b. B: archinstall

- Invocation: `archinstall --config x.json --creds y.json --silent`. Flags verified in `archinstall/lib/args.py`: `--config`, `--config-url`, `--creds`, `--creds-url`, `--creds-decryption-key`, `--silent`, `--dry-run`, `--script`, `--offline`, `--no-pkg-lookups`.
- Config keys: `disk_config`, `bootloader_config`, `kernels`, `packages`, `custom_commands` (run via arch-chroot), `hostname`, `timezone`, `mirror_config` (`optional_repositories`, `custom_repositories`). The hyphenated `additional-repositories` is only a legacy key.
- Creds file: `users` and `root_enc_password`.
- Limits: archinstall installs Arch packages only. CachyOS repos, the `linux-cachyos` kernel, and CachyOS repo keys must be added in `custom_commands`.
- Availability: Arch `extra` has `archinstall` 4.5-1. The CachyOS base repo does not, and the CachyOS desktop and CLI ISO package lists do not include it. Using it on the live ISO needs an Arch repo for `pacman -S archinstall`. **Unverified** whether the live ISO can reach Arch repos.
- Sources: https://github.com/archlinux/archinstall (`archinstall/lib/args.py`, `docs/cli_parameters/config/config_options.csv`), latest release tag 4.5.

### 2c. C: Packer `proxmox-iso` (template builder)

- The `proxmox-iso` builder creates a VM from an ISO and converts it to a template.
- Relevant options: `boot_iso`, `boot_command` (drives the installer's boot menu), `http_directory` or `http_content` (serve the answer file), `cd_files` with `cd_label = "cidata"`, `qemu_agent`, `efi_config`, `pci_devices` (passthrough supported), `cloud_init` (optional). The Packer `cpu_type` default is **unverified**; set it explicitly (section 4).
- Packer provisioners run the steps the installer cannot: install the authorized key, `qemu-guest-agent`, and anything else. The provisioner can connect over the `sshd` that the install enables, using the temporary user password, then remove password auth.
- Source: https://developer.hashicorp.com/packer/integrations/hashicorp/proxmox/latest/components/builder/iso (cited from research session).
- **Note:** the Workstation VM needs GPU passthrough. Packer builds the template without the GPU; the GPU is attached to the clone by the Proxmox provider layer. Keep the template free of passthrough config.

### 2d. D: hand-built template

Rejected. It is not reproducible from the repo, which violates #84's requirement that the Workstation VM is rebuildable from the repo.

---

## 3. Minimum first-boot state for Ansible

| Item | Required at first boot | How it's provided |
|---|---|---|
| Network | DHCP on the primary NIC, DNS working | Installer default with `carry_network`; **unverified** on a VM |
| Sudo user | One user in `wheel` with sudo | Installer `user_name` / archinstall `users` |
| SSH | `sshd` enabled | Already enabled for all installs (`net-profiles.toml`). Verified. |
| SSH key | Ansible control key works | **Not provided on the desktop path.** Packer provisioner adds the key to the user's `authorized_keys`. |
| Python 3 | Present for Ansible modules | Already in the installer base package list. Verified. |
| qemu-guest-agent | Installed and enabled | **Not in the base list.** Add via Packer provisioner or `netinstall_groups`. Arch Extra lists 11.1.3-1. Needed so Proxmox can report IP and shut down cleanly. |
| Hostname | Set per clone, not in template | Ansible, using `hostname` as a default of `cachyos` until then |

- `qemu-guest-agent` source: Arch Extra package page (11.1.3-1), read in research session.
- Proxmox `qemu_agent` defaults to on in Packer; enable the agent in the VM options too.
- **Hostname and SSH keys per clone:** without cloud-init, Ansible sets these over the bootstrap SSH key. This is acceptable for a single Workstation VM.

---

## 4. Repo selection, VM CPU type, and Sunshine

### 4a. How the installer picks CachyOS repos

- New-Cli-Installer `gucc/src/repos.cpp:78-104` (`apply_cachyos_repos`): base `cachyos` first. Then `cachyos-znver4` if detected; else `cachyos-v4` if the CPU has `x86_64_v4`; else `cachyos-v3` if it has `x86_64_v3`. Skipped when `systemd-detect-virt` returns `oracle`.
- Called from `create_target_pacman_config` (`repos.cpp:161-165`), which writes the target `/etc/pacman.conf` before pacstrap. The check runs **in the guest, during install**, so the VM CPU type decides the repo.
- `gucc/src/cpu.cpp:181-220` uses CPUID flags. v3 needs SSSE3, SSE4.1, SSE4.2, AVX, and AVX2. v4 needs AVX-512 F/VL/BW/CD/DQ.
- `cachyos-repo-add-script` (`cachyos-repo.sh:106-177`) uses the `ld-linux-x86-64.so.2 --help` ISA check and `-march=native` for znver4. Order is znver4, v4, v3.

### 4b. Proxmox CPU types

- Proxmox docs (pve-docs 9.2.13, `chapter-qm.html`): `host` exposes the exact host flags, which breaks live migration between different hosts. Default `cputype` is `kvm64`, which has no AVX. `x86-64-v3` adds avx, avx2, bmi1, bmi2, f16c, fma, movbe, xsave.
- Intel ARK (product 242297): Core Ultra 9 285HX has SSE4.1, SSE4.2, and AVX2, with no AVX-512. So the installer selects **v3**, never v4.
- **Result:** `kvm64` (default) → base `cachyos` repo. `x86-64-v3` → `cachyos-v3`. `host` → `cachyos-v3` but no migration. **Set `x86-64-v3` explicitly** in the Packer template, which gives the v3 repo and keeps migration working.

### 4c. Sunshine

- Sunshine is in the CachyOS **base** repo: `sunshine-2026.1103.235308-1`, packaged by CachyOS. Source: `https://mirror.cachyos.org/repo/x86_64/cachyos/cachyos.db`, upstream `https://app.lizardbyte.dev/Sunshine`.
- Not in `cachyos-v3`, `cachyos-v4`, `cachyos-znver4`, or Arch `core`/`extra`/`multilib`.
- LizardByte upstream release `v2026.914.233613` (2026-09-15) attaches `sunshine-2026.914.233613-1-x86_64.pkg.tar.zst`. AUR has `sunshine`, `sunshine-bin`, and `sunshine-git`, maintained by LizardByte or others.
- The earlier "AUR-only" claim was wrong. The CachyOS package is newer than the LizardByte release above, so the Workstation VM can use it directly.

### 4d. Ansible and pacman

- **Module:** `community.general.pacman`. Options: `update_cache`, `upgrade`, `state` (`present`, `latest`, `absent`), `executable`.
  - Source: https://docs.ansible.com/ansible/latest/collections/community/general/pacman_module.html (community.general v13.5.1).
- **AUR:** the module can drive an AUR helper, but its docs say helpers are not recommended. Keep AUR out of the default path. Sunshine does not need it.

---

## 5. CachyOS rolling updates: pin and rollback

- **Rolling:** CachyOS follows Arch's rolling model. Update with `pacman -Syu`.
- **Kernel choice:**
  - `linux-cachyos` — default (Clang/ThinLTO, AutoFDO).
  - `linux-cachyos-lts` — minimally patched, BORE scheduler. Use as the fallback kernel. `linux-cachyos-lts` 6.18.60-1 is in the CachyOS base repo.
- **Kernel/package hold:** `IgnorePkg` lines in `/etc/pacman.d/offline.conf`, which `pacman.conf` includes. The offline-prepare timer is `pacman-offline-prepare.timer`.
  - Source: https://github.com/CachyOS/wiki/blob/next/src/content/docs/configuration/post_install_setup.mdx (lines 116-234).
- **Snapshot tooling:** `snap-pac` is in the CachyOS base repo (verified in `cachyos.db`), so pacman transactions can create snapshots.
- **Archive:** `archive.cachyos.org/archive/{cachyos,cachyos-v3,cachyos-v4}/` holds versioned `.pkg.tar.zst` files with `.sig`. It is a version-keyed package store, not dated repo snapshots. The wiki does not document it. `archive.archlinux.org/repos/` is Arch's own dated archive, not CachyOS's. Full-system rollback to a date is not supported by CachyOS.
- **Rollback:** the practical path is a Btrfs snapshot (Snapper) before each upgrade, plus the package cache and archive for re-installing a prior version.
- **Recommended policy for the Workstation VM:**
  1. Ansible runs `pacman -Syu` only in a maintenance task, not on every converge.
  2. Snapshot the root subvolume before the upgrade task.
  3. Hold the kernel only if a regression is found; record the held version in the repo.

---

## 6. VM caveat: CachyOS on a VM

- The CachyOS wiki says installing on a VM is "not recommended" (quote verified, section 1a). The Workstation VM is a passthrough guest (RTX 3080 via USB4/Thunderbolt DEG2 on MS-02 Ultra), closer to bare metal than a typical VM, but still a VM under Proxmox.
- **Risks to check in a test build before committing the design:** (a) the installer's Btrfs and bootloader choices on a Proxmox q35/OVMF VM; (b) `linux-cachyos` with passthrough and the NVIDIA driver; (c) the repo selection with the chosen CPU type (section 4).
- The "not recommended" line is a wiki warning, not a hard block. Document the decision and the test result rather than assuming it works.

---

## 7. Open questions (need a test build)

1. Does `cachyos-installer --config` with `headless_mode: true` produce a bootable guest on Proxmox OVMF q35? This decides between path A and path B.
2. Does a `post_install` script that re-mounts the target and runs `qemu-guest-agent` install work? (`post_install` timing is verified; the behavior is not.)
3. Does the `x86-64-v3` CPU type give `cachyos-v3` in the installed `/etc/pacman.conf`? (Logic verified; not run.)
4. Can `cachyos-installer` be driven from Packer `boot_command` without interactive prompts?
5. Does the live ISO reach Arch repos, so `pacman -S archinstall` works for path B?

## Sources summary

Verified against primary sources:
- CachyOS wiki (`CachyOS/wiki`, branch `next`): `installation/installation_prepare.mdx`, `features/optimized_repos.mdx`, `configuration/post_install_setup.mdx`
- CachyOS/New-Cli-Installer (branch `master`): `docs/config.md`, `installer-lib/src/run_from_config.cpp`, `installer-lib/src/cleanup.cpp`, `gucc/src/repos.cpp`, `gucc/src/cpu.cpp`, `net-profiles.toml`
- CachyOS/cachyos-repo-add-script (branch `develop`): `cachyos-repo.sh`
- CachyOS-Live-ISO and CachyOS-CLI-ISO package lists
- CachyOS repo databases: `mirror.cachyos.org/repo/x86_64/{cachyos,cachyos-v3,cachyos-v4,cachyos-znver4}/`, Arch `core`, `extra`, `multilib`
- archive.cachyos.org directory listings
- archlinux/archinstall (branch `master`): `archinstall/lib/args.py`, `docs/cli_parameters/config/config_options.csv`
- Proxmox VE docs 9.2.13, `chapter-qm.html` (CPU types)
- Intel ARK, Core Ultra 9 285HX — https://www.intel.com/content/www/us/en/products/sku/242297/intel-core-ultra-9-processor-285hx-36m-cache-up-to-5-50-ghz/specifications.html

Cited from earlier research (not re-checked this session):
- ArchWiki, Cloud-init — https://wiki.archlinux.org/title/Cloud-init
- Arch Linux cloud image mirror — https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2
- Proxmox VE wiki, Cloud-Init Support — https://pve.proxmox.com/wiki/Cloud-Init_Support
- HashiCorp Packer, proxmox-iso builder — https://developer.hashicorp.com/packer/integrations/hashicorp/proxmox/latest/components/builder/iso
- Ansible community.general.pacman (v13.5.1) — https://docs.ansible.com/ansible/latest/collections/community/general/pacman_module.html
- Arch Extra, qemu-guest-agent 11.1.3-1 (package metadata; direct URL not recorded)

Still unverified:
- Packer `proxmox-iso` `cpu_type` default
- Whether the CachyOS ISO's live environment reaches Arch repos
- Whether a headless desktop install boots on Proxmox OVMF q35
- The earlier "CachyOS forum" claim about limited CLI installer documentation (not re-checked)
