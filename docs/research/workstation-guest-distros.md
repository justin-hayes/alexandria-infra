# Research: Fedora KDE, Debian 13 + KDE, and Bazzite as Workstation VM guests

Ticket: #93 — "Research Fedora KDE, Debian 13, and Bazzite as Workstation VM guests" (child of map #84, Workstation VM; blocks #94).
Date: 2026-11-08
Branch: `research/workstation-guest-distros` (not for merge; findings only)
Scope: the same criteria as the CachyOS research (#88 provisioning, #87 headless Sunshine), compared against the prior CachyOS findings. Each claim cites a primary source. Items I could not load or confirm are marked **unverified**.

Method notes:
- Fetched directly: LizardByte Sunshine README and latest release asset list (GitHub API), NVIDIA open-kernel-module README, Debian trixie package indexes (`deb.debian.org`, `Packages.xz`), the Debian krfb `.deb` contents, Fedora 45 `Everything` repodata (primary and filelists), RPM Fusion F45 nonfree repodata, Fedora and Debian cloud image listings, Bazzite source (`ublue-os/bazzite`), Bazzite docs source (`KyleGospo/docs.bazzite.gg`), and the Blender 5.2 LTS manual.
- Blocked: Anubis protection on `docs.fedoraproject.org`, `rpmfusion.org` pages, and `wiki.debian.org`; `docs.lizardbyte.dev` returned 404 to the fetch tool. Claims that depend only on those pages are marked **unverified**.

---

## Recommendation (TL;DR)

1. **Fedora 45 KDE Plasma is the best fit for this VM's needs.** It has official Sunshine RPMs for Fedora 45, NVIDIA driver 615.78.08 in RPM Fusion (new enough for Blender's OptiX requirement of 575+), Plasma 6.8 with a `krfb-virtualmonitor` package, and Blender 5.2.2 as an RPM. Build it from the **Fedora Cloud Base qcow2** (cloud-init, same Proxmox flow as the existing VMID 9000 template) and let Ansible install KDE, the NVIDIA driver, Sunshine, Steam, and Blender with `dnf`. This avoids an unattended installer altogether. Cost: a new template, since the current one is Debian 13.
2. **Debian 13 + KDE is the cleanest match to the existing Debian 13 template and Ansible, but it fails on Blender.** Trixie's NVIDIA driver is 550.163.01 in both stable and backports, which is below Blender 5.2 LTS's OptiX minimum of 575. Sunshine has no Debian archive package, so each release is a manual `.deb` install. Plasma is 6.3.6. Use Debian only if OptiX can be dropped or the driver is installed outside apt.
3. **Bazzite is the strongest out-of-the-box gaming/streaming image, but it is a poor fit for an Ansible-managed VM.** It ships a tested KWin virtual-monitor script for Sunshine. However, Sunshine has been removed from the base image, the Sunshine flatpak does not do KMS capture, and the image is updated atomically, so Ansible can only manage kargs, flatpaks, and user units, not packages. Choose it only if the team accepts an image-based model and a smaller Ansible scope.
4. **Across all three, the headless path is the same:** run KDE Plasma on Wayland with autologin, create the output with `krfb-virtualmonitor`, and capture with Sunshine's `capture = kwin`. Bazzite's shipped script is a working reference for this (see section 3).
5. **Correction to prior research:** the Sunshine latest release now includes an Arch package (`sunshine-2026.914.233613-1-x86_64.pkg.tar.zst`). The CachyOS note that Sunshine is "AUR-only" may be out of date. Whether a CachyOS repo carries it is still unverified.

---

## 1. Comparison table

CachyOS column: prior research (`research/cachyos-provisioning`, `research/headless-sunshine-cachyos`), not re-verified here.

| Criterion | Fedora 45 KDE | Debian 13 + KDE | Bazzite (F45, KDE, nvidia-open) | CachyOS (prior) |
|---|---|---|---|---|
| Base / desktop version | Fedora 45 in `releases/`; Plasma 6.8.1, KWin 6.8.1 (verified, F45 `Everything` repodata) | Trixie 13; Plasma 6.3.6 (verified, trixie `main` index) | Atomic Fedora (kinoite base); `FEDORA_VERSION` defaults to 45 (verified, `Containerfile`) | Rolling Arch |
| Cloud image (cloud-init) | `Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2` exists (verified listing). No KDE in it. | `debian-13-genericcloud-amd64.qcow2` exists (verified listing, `latest/`). No KDE in it. | None found in what I checked. Installs are ISO-based (`download.bazzite.gg`, verified README). | None (ISO only, prior) |
| Unattended install | Cloud Base + Ansible (`dnf` for KDE group, unverified group name). Kickstart from the KDE live ISO is possible but **unverified** here. | Cloud-init on genericcloud (matches the VMID 9000 pattern). Preseed **unverified** here. | ISO install; unattended path **unverified** (no bootc/`ostreecontainer` doc found) | CLI installer (`cachyos-installer --config`) or archinstall (prior, unverified) |
| Sunshine: official package | Official RPMs for `fc43`–`fc46` on the latest GitHub release (verified asset list); COPR `lizardbyte/stable` (per Bazzite docs) | No Debian archive package (verified: absent from trixie `main`, `contrib`, `non-free`, `non-free-firmware`). Release ships `sunshine_*+debiantrixie_amd64.deb` (verified asset). | Removed from base image on F45 switch; installed via Bazzite Portal as the **flatpak** (verified docs). Flatpak does **not** support KMS capture (verified docs). | Not in official repos per prior research; release also has an Arch `pkg.tar.zst` (new finding, see TL;DR 5). |
| Sunshine: supported OS | README: "Linux/Fedora: 43+" and "Linux/Debian: 13+ (trixie)" (verified) | Same (verified) | Not stated (flatpak; see row above) | Not stated in README |
| Sunshine: update path | `dnf` from COPR or pinned GitHub RPM (Ansible-friendly) | Manual `.deb` download per release (Ansible-possible; no apt repo found in the release assets or LizardByte docs I could reach) | `flatpak update` via Bazzite Portal/Flathub | pacman / AUR (prior) |
| NVIDIA driver in distro repo | RPM Fusion F45 nonfree: `xorg-x11-drv-nvidia` 615.78.08 (verified, releases/45 nonfree primary metadata) | Trixie stable `nvidia-driver` 550.163.01-2; `trixie-backports` 550.163.01-4~bpo13+1 (both verified) | ublue akmods nvidia-open flavour (verified `NVIDIA_FLAVOR` default `nvidia-open`); exact driver version **unverified** | `linux-cachyos-nvidia-open` 615.78.08 (prior) |
| Open vs proprietary module, RTX 3080 (Ampere) | NVIDIA open modules support Turing and newer, and the table lists RTX 3080 IDs `2206`, `220A`, `2216` (verified NVIDIA README). RPM Fusion's module flavour (`akmod-nvidia` / `kmod-nvidia` vs open) **unverified**; the open variant was not in the index I read. | `nvidia-open-kernel-dkms` 550.163.01-2 in `contrib` (verified) depends on `dkms` and `firmware-nvidia-gsp` (verified). Proprietary `nvidia-kernel-dkms` also available. | `nvidia-open` (verified) | `nvidia-open` prebuilt (prior) |
| Behaviour across kernel updates | Kernel-specific modules are rebuilt per kernel by RPM Fusion's akmods (standard, **unverified** in this pass) | DKMS rebuilds on kernel install (verified by `dkms` dependency) | Modules are prebuilt per kernel in the akmods image and built into the update (verified `FROM ghcr.io/ublue-os/akmods-nvidia-open` in Containerfile) | Kernel and module ship together as a pair (prior) |
| Headless: KWin virtual output | `krfb` 26.08.2 with `/usr/bin/krfb-virtualmonitor` and `kscreen-doctor` (verified filelist) | `krfb` 4:25.04.2 with `/usr/bin/krfb-virtualmonitor` (verified `.deb` contents). Works on Plasma 6.3.6: **unverified**. | Shipped `sunshine-start-vmon` script uses `krfb-virtualmonitor` + `kscreen-doctor` (verified source). Sunshine Flatpak must reach host via `flatpak-spawn --host`. | `krfb-virtualmonitor` + `capture = kwin` (prior, unverified on NVIDIA) |
| Sunshine capture: KWin | README lists "KWin Screencast" capture on Linux and "KWin Screencast → NVENC" compatible (verified) | Same (verified) | Same backend used by the vmon script (verified script) | Same (prior) |
| Steam | RPM Fusion `steam` package (verified in nonfree index) | `steam-installer` 1:1.0.0.83~ds-3 in `non-free` (verified). Installs Valve's client. | Steam preinstalled on the image (verified docs homepage: "Bazzite comes bundled with Steam and Lutris") | Not covered in prior research |
| Proton | Through Steam (no distro-specific work found) | Through Steam | Through Steam | Not covered |
| Blender | Fedora RPM `blender` 5.2.2-6.fc45 (verified). OptiX needs driver ≥575 (verified Blender 5.2 LTS manual); RPM Fusion's 615.78.08 satisfies it. Whether Fedora's build enables CUDA/OptiX: **unverified**. | `blender` 4.3.2+dfsg-2 in trixie (verified). This is 4.3, not 5.2. OptiX on the 550 driver is **blocked** by the 575 requirement (verified). | Not in the image. Flatpak install path **unverified** in this pass. | Not covered in prior research |
| Update model | `dnf upgrade` in place. Rollback is kernel selection in GRUB and `dnf history undo` (standard dnf behaviour, **unverified** here). | `apt upgrade` in place. Rollback means pinning to a dated `snapshot.debian.org` archive (reachable, verified). | Atomic `rpm-ostree` deployments: `rpm-ostree rollback` plus the GRUB entry; rebase to builds up to 90 days old (verified docs) | Rolling; Btrfs snapshots plus the pacman cache (prior). No full-system rollback by date (prior). |
| Ansible fit | `ansible.builtin.dnf`; packages layer normally | `ansible.builtin.apt`; packages layer normally | Packages should not be layered ("advised to avoid", verified docs). Ansible would manage kargs, flatpaks, user units, `ujust` | `community.general.pacman` (prior) |
| VM / GPU passthrough guidance from the distro | None found in the distro docs I checked. Bazzite FAQ/install guide grep for "virtual"/"vm" returned nothing (not conclusive). | None found. | None found (see above). | CachyOS wiki: installing on a VM is "not recommended" (prior, verified in prior research). This is the only VM warning found across the four. |

---

## 2. Provisioning

### 2a. Fedora 45 KDE

- **Template path (recommended):** use `Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2` (verified listing) as the base. It is a cloud-init image, so it can use the same Proxmox cloud-init template flow as VMID 9000. Ansible then installs the KDE Plasma group (the exact group id is **unverified**), NVIDIA, Sunshine, Steam, and Blender. This avoids an unattended installer.
- **Alternative:** a kickstart install from the KDE live ISO. The file `Fedora-KDE-Desktop-Live-45-1.4.x86_64.iso` exists under `releases/45/KDE/` (HEAD 200, verified). Kickstart syntax and the `%packages` handling are **unverified** here (Fedora docs were blocked).
- **Cost:** a new template. The current template is Debian 13. This is a decision for the map, not a blocker.

### 2b. Debian 13 + KDE

- **Template path:** `debian-13-genericcloud-amd64.qcow2` exists in `cloud.debian.org/images/cloud/trixie/latest/` (verified). This matches the existing Debian 13 cloud-init template (VMID 9000) most directly. KDE is then installed by Ansible (`task-kde-desktop`, **unverified** package name).
- **Preseed:** not evaluated (wiki blocked). Not needed if cloud-init is used.

### 2c. Bazzite

- No cloud image was found. Installs are from ISOs (verified README: "ISOs can be downloaded from our website").
- Unattended installation was **not verified**. The Bazzite install guide returned no matches for ISO/cloud/bootc/kickstart terms in my grep, which is inconclusive.
- Day-2 provisioning is through the image, not packages. Layering is "advised to avoid" (verified docs). That leaves Ansible managing kernel arguments, flatpaks, and `ujust` steps.

---

## 3. Sunshine and headless display

### 3a. Shared facts (verified)

- Sunshine's README lists "KWin Screencast" as a Linux capture method, and lists it as compatible with NVENC. It also lists "Linux/Fedora: 43+" and "Linux/Debian: 13+ (trixie)" as supported OS targets.
- The latest Sunshine release is `v2026.914.233613` (2026-09-15). Its assets include Fedora 43–46 RPMs, a Debian trixie `.deb`, an Arch `pkg.tar.zst`, and a flatpak.
- As the prior research already noted, Sunshine does not create a virtual display. A compositor output is still required.

### 3b. Bazzite's shipped virtual-monitor script (verified)

`system_files/desktop/kinoite/usr/libexec/sunshine-start-vmon` does the following. It is a working reference for path 2a of the prior headless research:

1. Reads `SUNSHINE_CLIENT_WIDTH/HEIGHT/FPS` from the environment.
2. Starts `krfb-virtualmonitor --resolution WxH --name sunshine-vmon ... &`.
3. Adds a custom mode with `kscreen-doctor output.Virtual-sunshine-vmon.addCustomMode.W.H.FPS_MHZ.full`.
4. Disables every other output with `kscreen-doctor --json` and `kscreen-doctor output.<name>.disable`.
5. Writes `output_name = Virtual-sunshine-vmon` into the Sunshine config.

The matching `sunshine-stop-vmon` re-enables the physical outputs and kills the virtual monitor. It is wired to Sunshine app `prep-cmd` in `82-bazzite-sunshine.just`. Note that the script sets `output_name` but does not state a capture backend. Bazzite's docs say the flatpak lacks KMS, so the backend is probably `kwin`, but this is **unverified**.

### 3c. Per-distro notes

- **Fedora 45:** `krfb` 26.08.2 ships `krfb-virtualmonitor` and `kscreen-doctor` (verified). Sunshine RPM is `Sunshine-2026.914.233613-1.fc45.x86_64.rpm` (verified asset). Plasma 6.8.1 is the only version I checked that has a verified `krfb-virtualmonitor`.
- **Debian 13:** `krfb` 25.04.2 ships `krfb-virtualmonitor` (verified). Plasma 6.3.6 is older than the Fedora 45 version, and the combination is **unverified** on NVIDIA. Sunshine must be installed from the GitHub `.deb`.
- **Bazzite:** the flatpak Sunshine reaches the host through `flatpak-spawn --host` (verified script). The Sunshine doc says the flatpak lacks KMS capture (verified). The `kwin` path is the one that works, but this is **unverified** on this VM.

### 3d. EDID fallback

The EDID fallback in the prior research (`video=<conn>:e` plus `drm.edid_firmware=`) applies to all three equally and is **unverified** in this VM. It is not distro-specific, but the kernel-argument mechanism differs: `grubby` on Fedora, GRUB defaults on Debian, `rpm-ostree kargs` on Bazzite (the last is standard tooling, **unverified** here).

---

## 4. NVIDIA

- **RTX 3080 support:** the NVIDIA open kernel modules support Turing and newer, and the README table lists the RTX 3080 PCI IDs (`2206`, `220A`, `2216`). Verified in `NVIDIA/open-gpu-kernel-modules` README (620.70.06). The driver version in that README is current upstream; distro packages lag behind it.
- **Blender OptiX:** Blender 5.2 LTS requires driver 575 or newer for OptiX on Linux (verified in the Blender manual). This decides between distros:
  - Fedora 45 RPM Fusion: 615.78.08 (verified). **Meets the requirement.**
  - Debian 13 trixie stable and backports: 550.163.01 (verified). **Does not meet the requirement.** Using Blender OptiX would need a manual driver install outside apt, which is a supportability cost for the Ansible design.
  - Bazzite: driver version unverified; its nvidia-open akmods are a current build, so it probably meets the requirement, but this is **unverified**.
- **Module flavour:** Debian ships both `nvidia-open-kernel-dkms` (contrib) and the proprietary `nvidia-kernel-dkms` (verified). Bazzite ships nvidia-open (verified). For Fedora, RPM Fusion's open-module packaging is **unverified** here.
- **Kernel updates:** Debian rebuilds with DKMS (verified dependency). Bazzite prebuilds modules per kernel into the image (verified). Fedora's RPM Fusion akmods rebuild per kernel (standard, **unverified** here). A failed rebuild leaves the GPU without a driver on the new kernel. Keep the previous kernel in GRUB as the fallback in every case.

---

## 5. Steam, Proton, Blender

- **Steam:** Fedora via RPM Fusion `steam` (verified). Debian via `steam-installer` (verified, non-free, installs Valve's client). Bazzite has Steam preinstalled (verified docs).
- **Proton:** installed through Steam. Nothing distro-specific was found.
- **Blender:** Fedora 45 has 5.2.2 as an RPM (verified). Debian trixie has 4.3.2 (verified), well behind the 5.2 LTS manual this document uses for requirements. Bazzite has no image Blender. Flatpak is the usual path, but **unverified** here.
- **Blender Linux GPU requirement:** Blender's requirements page lists NVIDIA GeForce 900 and newer for Linux (verified). The OptiX driver floor is in section 4.

---

## 6. Update model and rollback

| Distro | Mechanism | Rollback story | Notes |
|---|---|---|---|
| Fedora 45 KDE | `dnf upgrade` in place | Kernel selection in GRUB; `dnf history undo` (**unverified** here) | Mutable system. Ansible can converge `dnf` state. |
| Debian 13 | `apt upgrade` in place | Dated `snapshot.debian.org` pin (verified reachable; the pinning procedure is standard but not re-verified) | No snapshot tooling by default. |
| Bazzite | Atomic deployments via `rpm-ostree` | `rpm-ostree rollback`, GRUB entry; rebase to builds within 90 days (verified docs) | Ansible scope is small. Layering is discouraged. |
| CachyOS (prior) | Rolling `pacman -Syu` | Btrfs snapshot before upgrade, `linux-cachyos-lts` fallback (prior) | No full-system rollback by date (prior). |

---

## 7. Recommendation rationale

- **Fedora 45 KDE:** the only option where all three hard requirements are met from distro repos (Sunshine RPM, NVIDIA 575+ for OptiX, KWin virtual monitor). It also keeps the Ansible model the repo already uses (the Debian 13 cloud-init template pattern, with `dnf` in place of `apt`). The main cost is a new template and no KDE cloud image.
- **Debian 13 KDE:** the lowest-friction fit with the current template, but the NVIDIA driver is too old for Blender OptiX and Plasma is older. Only choose it if OptiX is dropped from the requirements.
- **Bazzite:** best out-of-box gaming and streaming, and the vmon script is a ready-made headless path. However, Sunshine is no longer in the image, the flatpak does not do KMS capture, and the atomic model limits what Ansible can own. Choose it only if the team accepts that trade-off.

---

## 8. Unverified items (must be checked before #94)

1. Fedora Kickstart syntax and the KDE group id for `dnf` (Fedora docs blocked).
2. Whether RPM Fusion's NVIDIA packages on F45 use the proprietary or open module flavour, and whether `akmods` rebuilds on each kernel update.
3. Whether Fedora's `blender` RPM is built with CUDA and OptiX.
4. Whether `krfb-virtualmonitor` works on Plasma 6.3.6 (Debian) with NVIDIA.
5. Bazzite: exact driver version, unattended install method, and Blender's flatpak GPU support.
6. Which capture backend the Bazzite vmon script pairs with `output_name` (likely `kwin`).
7. Whether any CachyOS repo carries the Sunshine Arch package that is now on the GitHub release.
8. Whether VM passthrough has distro-specific guidance (none found in distro docs I could reach).

---

## Sources

Primary (fetched in this research session):
- LizardByte Sunshine README (master) — https://raw.githubusercontent.com/LizardByte/Sunshine/master/README.md — OS support, capture-method and encoder compatibility tables.
- LizardByte Sunshine latest release, v2026.914.233613 — https://api.github.com/repos/LizardByte/Sunshine/releases/latest — asset list (Fedora 43–46 RPMs, Debian trixie `.deb`, Arch `pkg.tar.zst`, flatpak).
- NVIDIA open GPU kernel modules README (620.70.06) — https://raw.githubusercontent.com/NVIDIA/open-gpu-kernel-modules/main/README.md — Turing+ support and RTX 3080 PCI IDs.
- Blender 5.2 LTS manual, GPU Rendering — https://docs.blender.org/manual/en/latest/render/cycles/gpu_rendering.html — OptiX driver ≥575 on Linux.
- Blender System Requirements — https://www.blender.org/download/requirements/ — NVIDIA GeForce 900 and newer for Linux.
- Fedora 45 `Everything` repodata (primary and filelists) — https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Everything/x86_64/os/ — Plasma 6.8.1, KWin 6.8.1, krfb 26.08.2 with `krfb-virtualmonitor`, Blender 5.2.2, SDDM 0.21.0.
- Fedora cloud images, release 45 — https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/ — `Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2`.
- Fedora KDE Desktop Live, release 45 — https://dl.fedoraproject.org/pub/fedora/linux/releases/45/KDE/x86_64/iso/ — `Fedora-KDE-Desktop-Live-45-1.4.x86_64.iso` (HTTP 200).
- RPM Fusion nonfree, Fedora 45 Everything repodata — https://download1.rpmfusion.org/nonfree/fedora/releases/45/Everything/x86_64/os/repodata/ — `xorg-x11-drv-nvidia` 615.78.08, `akmod-nvidia`, `kmod-nvidia`, `steam`.
- Debian trixie package indexes — https://deb.debian.org/debian/dists/trixie/{main,contrib,non-free,non-free-firmware}/binary-amd64/Packages.xz — `nvidia-driver` 550.163.01-2, `nvidia-open-kernel-dkms` (contrib), `krfb` 4:25.04.2-1, `steam-installer`, `blender` 4.3.2+dfsg-2, `plasma-desktop` 4:6.3.6-1. No `sunshine` package.
- Debian trixie-backports non-free index — https://deb.debian.org/debian/dists/trixie-backports/non-free/binary-amd64/Packages.xz — `nvidia-driver` 550.163.01-4~bpo13+1.
- Debian `krfb` `.deb` contents — `usr/bin/krfb-virtualmonitor` present.
- Debian cloud images, trixie — https://cloud.debian.org/images/cloud/trixie/latest/ — `debian-13-genericcloud-amd64.qcow2`.
- Debian snapshot archive — https://snapshot.debian.org/archive/debian/ — reachable (HTTP 200).
- Bazzite source, `ublue-os/bazzite` (main) — https://github.com/ublue-os/bazzite — `Containerfile` (`FEDORA_VERSION` 45, `NVIDIA_FLAVOR` `nvidia-open`); `build_files/bazzite-nvidia/02-install-nvidia-driver.sh`; `build_files/bazzite/07-install-packages.sh`; `system_files/desktop/kinoite/usr/libexec/sunshine-start-vmon` and `sunshine-stop-vmon`; `system_files/desktop/shared/usr/share/ublue-os/just/82-bazzite-sunshine.just`; `system_files/desktop/shared/usr/share/ublue-os/announcements/sunshine-brew.msg.json`.
- Bazzite docs (source repo `KyleGospo/docs.bazzite.gg`) — https://docs.bazzite.gg/ — homepage (Steam bundled), rollbacks (https://docs.bazzite.gg/Installing_and_Managing_Software/Updates_Rollbacks_and_Rebasing/rolling_back_system_updates/), Sunshine setup (https://docs.bazzite.gg/Advanced/sunshine/ — Sunshine removed from base image, flatpak lacks KMS, COPR layering risks).

Prior research (from branches, not re-verified):
- `origin/research/cachyos-provisioning:docs/research/cachyos-provisioning.md`
- `origin/research/headless-sunshine-cachyos:docs/research/headless-sunshine-cachyos.md`
