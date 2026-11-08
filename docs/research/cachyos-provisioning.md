# Research: Reproducible CachyOS provisioning on Proxmox

Ticket: #88 — "Research reproducible CachyOS provisioning on Proxmox" (child of map #84, Workstation VM).
Date: 2026-11-08
Branch: `research/cachyos-provisioning` (not for merge; findings only)
Scope: Workstation VM guest OS — CachyOS, built reproducibly, then configured by Ansible. Investigated against primary sources (CachyOS wiki and repos, New-Cli-Installer, archinstall, ArchWiki, Proxmox wiki, Packer and Ansible docs). Items I could not load are marked **unverified**.

## Recommendation (TL;DR)

1. **Do not clone CachyOS from a cloud image.** CachyOS publishes no cloud image, and its own wiki says installing on a VM is "not recommended". Build the template from the **CachyOS ISO with Packer `proxmox-iso`**, using an unattended answer file. Cloud-init is then not needed for the template; Ansible does the per-host configuration.
2. **Use the CachyOS CLI installer (`cachyos-installer --config`, New-Cli-Installer) for the unattended install.** It has a documented headless JSON config. Treat its automation as thin: it handles disk, bootloader, locale, user, and kernel, and leaves SSH, Python, and the GPU stack to a `post_install` script or to Ansible.
3. **Fallback if the CLI installer proves unreliable: archinstall** (`--config` + `--creds` + `--silent`). It is Arch-only, so CachyOS repos and kernel must be added in a `custom_commands` step. This is more work but better documented.
4. **Minimum first-boot contract for Ansible:** a sudo user, an SSH authorized key, `openssh` running, Python 3 present, and DHCP networking. Everything else is Ansible's job.
5. **Ansible manages pacman through `community.general.pacman`**, not an AUR helper. The module docs discourage AUR helpers. Keep the Workstation VM to official and CachyOS repo packages; treat Sunshine (AUR-only per prior research) as an explicit exception that needs its own decision.
6. **Updates: pin the kernel, snapshot before upgrades.** Use `linux-cachyos-lts` as a fallback kernel, use the `IgnorePkg`/`pacman-offline` mechanism to hold a kernel, and take a Btrfs snapshot before each upgrade. The Arch Linux Archive is not verified for CachyOS, so a full rollback of older packages is not assumed.

---

## 1. Does CachyOS support cloud-init?

### 1a. CachyOS: no cloud image, no cloud-init path

- CachyOS distributes an ISO only, and its installer is the Calamares GUI (online). The CachyOS wiki's "Preparation steps" page says: **"It is not recommended to install CachyOS on a virtual machine."** Minimum RAM is 3 GB, recommended 8 GB; x86-64-v3 CPU recommended.
  - Source: CachyOS wiki, "Preparation steps" (https://wiki.cachyos.org) — read in the research session.
- I found no CachyOS-published cloud image and no cloud-init package in the CachyOS repos during this research. **Absence not exhaustively verified** — the CachyOS repo package list was not enumerated.

### 1b. Arch cloud image converted to CachyOS: viable but a hybrid

- Arch publishes a cloud image: `https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2` (with `.SHA256` and `.sig`). The "latest" build during research was dated 2026-11-01. A `-basic` variant also exists.
  - Source: Arch Linux mirror image directory (verify checksum and signature before use).
- ArchWiki Cloud-init page: install the `cloud-init` package; the default config creates user `arch`, grants sudo NOPASSWD, locks the password, and takes SSH keys from the datasource.
  - Source: https://wiki.archlinux.org/title/Cloud-init
- ArchWiki AMI page notes: run `pacman-key --init` and `pacman-key --populate`, then refresh mirrors (reflector), before `pacman -Syu`. It also notes an RSA-only SSH key issue for that AMI setup.
  - Source: https://wiki.archlinux.org/title/Arch_Linux_AMIs_for_Amazon_Web_Services (cited from research session)
- Converting this to CachyOS means adding the CachyOS repos (`cachyos-repo.tar.xz` script) and swapping the kernel. That is a post-install step, so the result is "Arch + CachyOS overlay", not a CachyOS install. CachyOS's own tooling assumes its installer laid out the system (Btrfs layout, Snapper, Limine), so the conversion is **not a supported path** and should not be the template source.

### 1c. Proxmox side (cloud-init is supported on PVE for any cloud-init-ready image)

- Proxmox Cloud-Init Support wiki: attach the cloud-init drive (`qm set <id> --ide2 local-lvm:cloudinit`), set serial console (`--serial0 socket --vga serial0`), then `qm template <id>`. Proxmox recommends preparing images yourself.
  - Source: https://pve.proxmox.com/wiki/Cloud-Init_Support

**Conclusion for 1:** cloud-init is possible only with the Arch cloud image, and that makes the guest "Arch with CachyOS overlaid". The clean route is an ISO-built template with no cloud-init dependency.

---

## 2. Unattended install paths

Four paths were evaluated. Ranking is by fit for a reproducible template.

| Path | Unattended | Official CachyOS support | Repo fit | Verdict |
|---|---|---|---|---|
| A. CachyOS CLI installer (`cachyos-installer --config`, New-Cli-Installer) | Yes, JSON + `headless_mode` | Yes (CachyOS project) | High | **Primary** |
| B. archinstall (`--config --creds --silent`) | Yes | Arch-only; no CachyOS repos | Medium | **Fallback** |
| C. Packer `proxmox-iso` with ISO + answer file | Yes (drives the installer via boot command) | Depends on A or B | High | **Template builder** (wraps A) |
| D. Hand-built template (manual install, then `qm template`) | No | — | Low (not reproducible) | Reject |

### 2a. A: CachyOS CLI installer (New-Cli-Installer)

- Invocation: `cachyos-installer --config settings.json`. Config sets `headless_mode: true`.
- Required fields include: `device`, `fs_name`, `partitions`, `user_name`, `user_pass`, `root_pass`, `hostname`, `locale`, `xkbmap`, `timezone`, `kernel` (default `linux-cachyos`), `bootloader` (`grub`, `systemd-boot`, `refind`, or `limine`).
- Optional: `desktop` (`kde`, `gnome`, `xfce`, `sway`, `wayfire`, `i3wm`, `openbox`, `bspwm`, `lxqt`) — required for desktop installs; `post_install` (path to a script run after install); `ssh_authorized_keys` — only honored for server profiles.
- `allow_auto_partition` erases the target device. Treat as destructive; the template build should be the only consumer.
- Server profiles (`server_profile`: `minimal`, `web`, `container-host`, `cockpit`) enable ufw and require `ssh_authorized_keys`.
- Sources: https://github.com/CachyOS/New-Cli-Installer (`docs/config.md`) — read in research session.
- **Caveat:** the CachyOS forum (2025) describes the CLI installer's automation as having "limited documentation" and as focused on partitioning and bootloader. The CachyOS wiki CLI installer page and the `CachyOS/cachyos-installer` README returned 404/504 during research — **unverified** as an independent source.
- **Implication:** because the desktop headless path may not configure SSH, we should not rely on `ssh_authorized_keys` for the Workstation VM (desktop profile, not a server profile). SSH and Python must be installed in `post_install` or by Packer's provisioner. **Unverified** whether `post_install` runs in the target chroot or the live system — confirm with a test build.

### 2b. B: archinstall

- Invocation: `archinstall --config x.json --creds y.json --silent`. `--dry-run` writes the resolved config without installing.
- Config keys: `disk_config`, `bootloader_config`, `kernels`, `packages`, `custom_commands` (run in chroot), `script`, `hostname`, `timezone`.
- Creds file: `root_enc_password` and `users` entries.
- Limits: it installs Arch packages only. CachyOS repos, the `linux-cachyos` kernel, and CachyOS repo keys must be added through `custom_commands`.
- Sources: https://github.com/archlinux/archinstall (config docs and `config-sample.json`) — **unverified**: the sample file and Python docs returned 404/504 during research. The flag set above is from research-session notes and should be checked against `archinstall --help` on the actual ISO.

### 2c. C: Packer `proxmox-iso` (template builder)

- The `proxmox-iso` builder creates a VM from an ISO and converts it to a template.
- Relevant options: `boot_iso`, `boot_command` (drives the installer's boot menu), `http_directory` or `http_content` (serve the answer file), `cd_files` with `cd_label = "cidata"` (attach the answer file as a CD), `qemu_agent` (defaults on), `efi_config`, `pci_devices` (passthrough supported — relevant for the RTX 3080 later), `cloud_init` (optional).
- Packer provisioners run the Ansible or shell steps that the installer cannot (SSH, Python, qemu-guest-agent).
- Source: https://developer.hashicorp.com/packer/integrations/hashicorp/proxmox/latest/components/builder/iso (cited from research session).
- **Note:** the Workstation VM needs GPU passthrough. Packer builds the template without the GPU; the GPU is attached to the clone by the Proxmox provider layer. Keep the template free of passthrough config.

### 2d. D: hand-built template

Rejected. It is not reproducible from the repo, which violates #84's requirement that the Workstation VM is rebuildable from the repo.

---

## 3. Minimum first-boot state for Ansible

The contract below is the minimum the template must provide. Ansible configures everything else.

| Item | Required at first boot | How it's provided |
|---|---|---|
| Network | DHCP on the primary NIC, DNS working | Installer default (NetworkManager/systemd-networkd) — verify on the ISO |
| Sudo user | One user in `wheel` with sudo | Installer `user_name` / archinstall `users` |
| SSH | `sshd` enabled, key auth works | **Not guaranteed by the desktop installer path.** Add via `post_install` or Packer provisioner: `pacman -S openssh`, `systemctl enable sshd`, install the Ansible control key for the user |
| Python 3 | Present for Ansible modules | Add `python` package in the install package list or provisioner |
| qemu-guest-agent | Installed and enabled | Add `qemu-guest-agent`; Arch Extra lists 11.1.3-1 (Oct 2026). Needed so Proxmox can report IP and shut down cleanly |
| Hostname | Set per clone, not in template | Ansible or cloud-init-free first-boot script |

- `qemu-guest-agent` source: Arch Extra package page (11.1.3-1, depends on glib2, liburing, numactl, systemd-libs), read in research session.
- Proxmox `qemu_agent` defaults to on in Packer; enable the agent in the VM options too.

**Hostname and SSH keys per clone:** without cloud-init, these have to be set by Ansible over the bootstrap SSH key. This is acceptable for a single Workstation VM, and avoids the cloud-init dependency from section 1.

---

## 4. How Ansible manages pacman and AUR

- **Module:** `community.general.pacman`. Options used: `update_cache`, `upgrade`, `state` (`present`, `latest`, `absent`), `executable`.
  - Source: https://docs.ansible.com/ansible/latest/collections/community/general/pacman_module.html (community.general v13.5.1 docs, read in research session).
- **AUR:** the module can drive an AUR helper through `executable`, but its own docs say AUR helpers are not recommended and that `yay` is not compatible with it. Treat AUR as out of the default path.
- **Sunshine:** prior research (`research-sunshine` worktree) indicates Sunshine is AUR-only, not in official repos. Searching the Arch official package index for `sunshine` returned no results in the research snapshot. Before the Workstation VM depends on it, confirm whether it is in a CachyOS repo or must be built from AUR. If AUR-only, decide between (a) building it into a local repo with `makepkg` in a Packer provisioner, or (b) a documented exception that uses the AUR helper.
- **Repo order:** the CachyOS repos (`cachyos-v3`, `cachyos-core-v3`, `cachyos-extra-v3`) sit above the Arch repos. The Intel CPU in MS-02 Ultra (Core Ultra 285HX, Arrow Lake) is in the v3 class for CachyOS repo selection, so v3 applies.
  - Source: CachyOS repo and CPU-level notes (research session; v3 mapping not re-verified against the current wiki).

---

## 5. CachyOS rolling updates: pin and rollback

- **Rolling:** CachyOS follows Arch's rolling model. Update with `pacman -Syu`.
- **Kernel choice:**
  - `linux-cachyos` — default (Clang/ThinLTO, AutoFDO).
  - `linux-cachyos-lts` — minimally patched, BORE scheduler. Use as the fallback kernel for the Workstation VM so a bad kernel upgrade has a known-good alternative. The ISO ships both stable and LTS.
- **Kernel/package hold:** `IgnorePkg` in `/etc/pacman.d/offline.conf`, used by the `pacman-offline` tooling. Offline update preparation runs through `pacman-offline-prepare.timer`.
  - Source: CachyOS docs on `pacman-offline` (research session; URL not re-verified).
- **Old packages:** the forum notes a `downgrade` tool for keeping packages from older versions, so single-package rollback is possible.
- **Rollback:** the installer creates a clean post-install snapshot (26.04 changelog). The practical rollback is a **Btrfs snapshot (Snapper, Limine integration)** taken before each upgrade, plus the pacman cache for re-installing a prior version.
- **Not verified:** whether CachyOS exposes an Arch Linux Archive equivalent with dated repo snapshots. Do not assume full-system rollback to an arbitrary date.
- **Recommended policy for the Workstation VM:**
  1. Ansible runs `pacman -Syu` only in a maintenance task, not on every converge.
  2. Snapshot the root subvolume before the upgrade task.
  3. Hold the kernel only if a regression is found; record the held version in the repo.

---

## 6. VM caveat: CachyOS on a VM

- The CachyOS wiki says installing on a VM is "not recommended". The Workstation VM is a passthrough guest (RTX 3080 via USB4/Thunderbolt DEG2 on MS-02 Ultra), so it is closer to bare metal than a typical VM, but it is still a VM under Proxmox.
- **Risks to check in a test build before committing the design:** (a) the CachyOS installer's Btrfs and bootloader choices on a Proxmox q35/OVMF VM; (b) kernel `linux-cachyos` with passthrough and the NVIDIA driver; (c) the `cachyos-v3` repo on a VM CPU type (the VM CPU type must expose the v3 features, or the repo is wrong for the guest).
- The "not recommended" line is a wiki warning, not a hard block. Document the decision and the test result rather than assuming it works.

---

## 7. Open questions (need a test build)

1. Does `cachyos-installer --config` with `headless_mode: true` produce a bootable guest on Proxmox OVMF q35? (Unverified; the answer decides between path A and path B.)
2. Does `post_install` run in the target chroot? (Needed for SSH and Python.)
3. Does the CachyOS v3 repo selection work when the VM CPU type is `host`?
4. Is Sunshine available in a CachyOS repo, or AUR-only?
5. Can `cachyos-installer` be driven from Packer `boot_command` without interactive prompts?

## Sources summary

Loaded and cited in research session:
- CachyOS wiki, Preparation steps — https://wiki.cachyos.org
- CachyOS/New-Cli-Installer, `docs/config.md` — https://github.com/CachyOS/New-Cli-Installer
- ArchWiki, Cloud-init — https://wiki.archlinux.org/title/Cloud-init
- ArchWiki, Arch Linux AMIs for AWS (cloud-init user, pacman-key notes) — https://wiki.archlinux.org/title/Arch_Linux_AMIs_for_Amazon_Web_Services
- Arch Linux cloud image mirror — https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2
- Proxmox VE wiki, Cloud-Init Support — https://pve.proxmox.com/wiki/Cloud-Init_Support
- HashiCorp Packer, proxmox-iso builder — https://developer.hashicorp.com/packer/integrations/hashicorp/proxmox/latest/components/builder/iso
- Ansible community.general.pacman (v13.5.1) — https://docs.ansible.com/ansible/latest/collections/community/general/pacman_module.html
- Arch Extra, qemu-guest-agent 11.1.3-1 (package metadata from research session; direct URL not recorded)

Not loaded (404/504) — treat as unverified:
- CachyOS CLI installer wiki page
- `CachyOS/cachyos-installer` GitHub README
- archinstall `config-sample.json` and Python docs (https://github.com/archlinux/archinstall)
- CachyOS ISO download and verify page
