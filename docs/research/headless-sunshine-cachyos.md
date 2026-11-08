# Research: Headless Sunshine on CachyOS with NVIDIA

**Ticket:** #87 — "Research headless Sunshine on CachyOS with NVIDIA" (child of map #84, Workstation VM)
**Date:** 2026-11-08
**Branch:** `research/headless-sunshine-cachyos`

## Recommendation (TL;DR)

Sunshine does **not** create virtual displays on any platform. Its maintainer said so directly on Jun 7, 2026 (Sunshine issue #5266). A headless CachyOS guest with an RTX 3080 therefore needs a display that the compositor or the kernel provides. Two paths are credible, and they trade off differently:

1. **KWin virtual output (recommended first spike).** Run KDE Plasma 6 on Wayland in an autologin session. Create a compositor-level virtual monitor with `krfb-virtualmonitor`, one per client resolution, and capture it with Sunshine's `capture = kwin` backend. This avoids the NVIDIA EDID/connector uncertainty entirely and does not require `cap_sys_admin`. Per-client resolution switching is handled by `kscreen-doctor` in `global_prep_cmd`. Its main limit is that HDR and NVENC zero-copy need KMS capture, which this path does not provide.
2. **Kernel forced EDID plus KMS capture (fallback, needed for HDR).** Force an EDID onto an unused NVIDIA connector with `video=<connector>:e` and `drm.edid_firmware=<connector>:<file>`, then capture with `capture = kms`. Several field reports on CachyOS and KDE 6 use this, but the reports conflict on whether `video=...:e` is required on top of `drm.edid_firmware` on NVIDIA proprietary. **Unverified in this VM.** It also needs `cap_sys_admin` on the Sunshine binary.

Gamescope headless is **not** a display sink. It is useful only for capture and Steam Remote Play, and it has an open field report of cursor-only frames (gamescope issue #1984). Do not build the design on it without a spike.

Driver: use the prebuilt `linux-cachyos-nvidia-open` package (the RTX 3080 is Ampere, which `nvidia-open` supports). Keep `nvidia-open-dkms` as the fallback. Proxmox VM setup: q35 + OVMF, `x-vga=on`, and `pcie=on`. The noVNC console will not show the passed-through GPU's framebuffer, so validation must go through Sunshine or an in-guest remote desktop. Thunderbolt eGPU reset behavior is **not yet researched**.

Open for the implementation ticket: per-client Blender sessions over Moonlight (not researched here, see section 9).

---

## 1. Sunshine does not create a virtual display

**Source:** Sunshine issue #5266 comment by ReenigneArcher (maintainer), Jun 7, 2026 (field-level primary, from the maintainer). Sunshine docs (docs.lizardbyte.dev) describe capture backends and prep commands only.

- Sunshine captures whatever output the OS exposes. If nothing is connected or forced, there is nothing to stream.
- The "virtual display" in every working setup is provided by one of: a compositor virtual output (KWin/krfb), a kernel-forced EDID connector (KMS), an EVDI/vkms module, or a physical dummy plug.
- Sunshine's job is to switch resolution and swap displays around the stream via prep commands (section 4).

## 2. Virtual display options that work with NVIDIA proprietary

### 2a. KWin virtual output via `krfb-virtualmonitor` (recommended first spike)

**Sources:** field reports jhonsnake/sunshine-kde-virtual-display, Dregu/wizrdbyte gist, ImStillBlue/sunshine-virtual-display ("Sunveil", CachyOS, KDE 6, NVIDIA). Sunshine docs for `capture = kwin`.

- `krfb-virtualmonitor` (from KDE's `krfb`) creates a virtual output inside KWin. It is independent of the NVIDIA connector and does not touch the kernel EDID path.
- Sunshine's `capture = kwin` backend captures that output. Field reports report this working on NVIDIA proprietary under KDE 6.
- Enable and disable the output with `kscreen-doctor` (e.g. `kscreen-doctor output.<name>.enable` / `disable`). The field reports use `kscreen-doctor` in prep commands.
- **Limits:** no HDR (HDR on Linux needs KMS capture per Sunshine docs). NVENC still works via CUDA but without zero-copy KMS. The virtual output needs a running KWin session, so session setup (section 3) is mandatory.

### 2b. Forced EDID on an unused NVIDIA connector (KMS)

**Sources:** Arch wiki "Kernel mode setting" (`drm.edid_firmware`, `video=` syntax, EDID embedding in initramfs); Arch wiki NVIDIA (`nvidia_drm.modeset`); field reports mdj2812/sunshine-vdisplay (CachyOS, RTX 2070 SUPER, KDE 6), DevL0rd/Sunshine-Virtual-Display (CachyOS, KDE 6, NVIDIA), gist HarryAnkers (RTX 5080, driver 595.58), ianepreston/nixos issue #32 (May 2026, GNOME + RTX 5080).

Steps the field reports share:
1. Make a DisplayID-capable EDID binary (the reports embed it in the initramfs).
2. Set kernel parameters for the unused connector, e.g. `video=DP-2:e drm.edid_firmware=DP-2:edid/virtual.bin`.
3. Put the EDID into the initramfs (mkinitcpio `FILES`, booster `extra_files`, or dracut `install_items`, per Arch wiki).
4. Use Sunshine `capture = kms`. KMS needs the process to hold `cap_sys_admin`.
5. Use `global_prep_cmd` to make the virtual connector the active output and turn the rest off.

**Conflicting evidence:**
- ramos-adrian/VirtualMonitorForSunshineWayland README says the NVIDIA proprietary driver ignores `drm.edid_firmware`, and recommends a free connector on an amdgpu/i915/xe/nouveau GPU or an HDMI/DP dummy plug on NVIDIA.
- Sunshine issue #5266, EnriqueWood comment: on NVIDIA proprietary, `drm.edid_firmware` alone is ignored; `video=<conn>:e` is also needed.
- gist HarryAnkers: `drm.edid_firmware` alone does not work; `video=` plus EDID does.
- ianepreston/nixos #32: the kernel-param approach needed `video=DP-2:e` plus `drm.edid_firmware=DP-2:...`, and the dummy plug path still failed on GNOME.

**Assessment:** the weight of field evidence says `video=<conn>:e` plus `drm.edid_firmware=<conn>:...` is the working combination on NVIDIA proprietary. **Unverified here.** Test before committing to it. The eGPU's ports must also be wired so that the chosen connector is actually routed to the GPU (see section 8).

### 2c. Physical dummy plug

The most reliable option per ramos-adrian and ianepreston's failure report. It needs a physical plug on an NVIDIA output, which conflicts with the "no monitor or dummy plug" premise of #84 and is the fallback if 2a and 2b both fail.

### 2d. Other options considered and rejected

- **`vkms`** (datapush3r gist, KDE): virtual DRM device with no real EDID or HDR. It is a software scanout that does not use the NVIDIA GPU as the output, so it cannot serve as the encoder path. Rejected for this GPU.
- **EVDI**: not researched further. It is a DKMS module. Reports for it with Sunshine on NVIDIA were not found in this pass.
- **gamescope headless** (section 6).
- **Sunshine on X11 with NvFBC**: NvFBC is X11-only per Sunshine docs. Rejected because the ticket asks for Wayland-era KDE, and X11 with NVIDIA needs `nvidia-settings -a CurrentMetaMode` for mode switches (documented in Sunshine's example prep commands). Kept as a fallback only.

## 3. Session setup

### 3a. Autologin

**Sources:** field reports ImStillBlue (`sddm.conf.d` with `Session=plasma.desktop`, `Relogin=false`), HarryAnkers (`/etc/sddm.conf.d/autologin.conf`).

- SDDM autologin into the Plasma Wayland session, with `Relogin=false` so that a Sunshine restart does not drop the session. Without autologin, a headless guest has no compositor and no virtual output to capture.
- **Unverified:** whether autologin into Plasma Wayland (not X11) is needed for the KWin path. Field reports use Wayland.

### 3b. Wayland vs X11

- KWin virtual output (2a) requires Wayland (`capture = kwin`).
- KMS (2b) works on either, but NVIDIA proprietary needs `nvidia_drm.modeset=1` for Wayland (Arch wiki NVIDIA). Since nvidia-utils 560.35.03-5 it is enabled by default. Check with `/sys/module/nvidia_drm/parameters/modeset`.
- Recommendation: Wayland, to match 2a.

### 3c. KMS vs portal capture

Sunshine's capture table (docs.lizardbyte.dev):

| Backend | Requirement | Notes |
|---|---|---|
| `kms` | `cap_sys_admin` | Kernel-level. Needed for HDR and NVENC zero-copy on Linux. Not supported by AppImage or Flatpak builds (Sunshine docs). |
| `kwin` | KWin session | Captures KWin virtual outputs. No HDR. |
| XDG portal | portal + user prompt | Requires a human to approve the screen share. Not suitable for headless. |
| `nvfbc` | X11 | Not usable on Wayland. |
| `wlroots` | wlroots compositor | Not KDE. |
| `x11` | X11 | Fallback only. |

Pick `capture = kwin` for path 2a and `capture = kms` for path 2b. Do not use the portal path: it would block headless streaming on a prompt.

### 3d. Capabilities and the Sunshine user service

- Sunshine docs: KMS needs `cap_sys_admin`. A field report uses `sudo setcap cap_sys_admin+p $(readlink -f $(which sunshine))`. **Verify this command against the current Sunshine docs before use**; the docs were not re-fetched for the exact invocation.
- Run Sunshine as a systemd **user** service: `systemctl --user enable --now app-dev.lizardbyte.app.Sunshine` (Sunshine docs, Linux service name).
- The user must be in the `input` group for virtual input devices (Sunshine docs).
- The CachyOS pacman-repo prebuilt Sunshine is CUDA-enabled (LizardByte docs). Use it, not Flatpak, if KMS is needed.

## 4. Per-client resolution switching via prep and undo commands

**Source:** Sunshine docs for `global_prep_cmd` and app `prep-cmd`; example commands in Sunshine docs (KDE `kscreen-doctor`, NVIDIA `nvidia-settings`).

Semantics (Sunshine docs):
- A failed `do` command aborts the launch.
- `undo` commands run when the session ends.
- `global_prep_cmd` applies to every app; per-app `prep-cmd` applies to one app.
- Starting a new app terminates the running one (Sunshine docs). Plan the prep commands accordingly.

Shape for the KWin path (2a). **Illustrative only:** the `krfb-virtualmonitor` flags and the `kscreen-doctor` output names are not verified against the krfb man page or a running system.

```
do:   krfb-virtualmonitor --name sunshine --resolution WxH@FPS &   (or pre-start, see note)
      kscreen-doctor output.<virtual>.mode.WxH@FPS
      kscreen-doctor output.<physical>.disable
undo: kscreen-doctor output.<physical>.enable
      kill krfb-virtualmonitor
```

Notes:
- `kscreen-doctor` output names are discovered at runtime (`kscreen-doctor -o`), so they cannot be hardcoded across hardware changes. **Unverified:** whether the virtual output name is stable across restarts with krfb.
- The Sunshine client resolution is passed to prep via environment variables. **Unverified:** the exact variable names. Check Sunshine docs before scripting against them.
- The Dregu/wizrdbyte gist wraps krfb in tmux. That is a workaround for process lifetime and is not required if the prep command backgrounds krfb cleanly.

Shape for the KMS path (2b): the same prep structure, but with `kscreen-doctor` or `nvidia-settings` switching the forced connector's mode, and disabling the physical connector.

## 5. One Sunshine install: Steam Big Picture vs desktop

**Source:** Sunshine docs (applications.json, Steam Big Picture example, Desktop app).

- Sunshine's app list can hold multiple entries in one install. A "Desktop" entry streams the current desktop. A "Steam Big Picture" entry runs the Big Picture UI.
- Steam Big Picture launch (Sunshine docs): `setsid steam steam://open/bigpicture`, undo `steam://close/bigpicture`.
- Individual game launch: `steam://rungameid/<id>` (Sunshine docs).
- Because starting a new app terminates the running one, a Desktop session and a Big Picture session cannot run at the same time. That fits the single-user VM model in #84.
- **Caveat:** Steam Big Picture running on the same KWin session as the desktop is the expected path. The gamescope variant (section 6) is not needed for this.

## 6. Gamescope

**Sources:** Arch wiki Gamescope; gamescope README (ValveSoftware/gamescope, master); `src/main.cpp` `--backend` options; ValveSoftware/gamescope issue #1984; bwc9876.dev Steam Remote Play headless blog (field report).

- Gamescope spoofs a virtual screen resolution for the game with `-W/-H` (output) and `-w/-h` (game). Steam launch: `gamescope -W <w> -H <h> -r <fps> -- %command%` (Arch wiki).
- NVIDIA requires proprietary driver 515.43.04+ and `nvidia_drm.modeset=1`.
- `--expose-wayland` exposes gamescope as a Wayland server; `--hdr-enabled` enables HDR output.
- **Headless backend**: `--backend headless` means "no window, no DRM output" (gamescope `src/main.cpp`). It has no display sink, so it is only useful for capture and Steam Remote Play.
- **Field report**: gamescope issue #1984 (Oct 2025) reports headless gamescope showing only the cursor when Steam is streamed, unresolved in that thread. The bwc9876.dev post reports headless Remote Play working for them. These conflict.

**Assessment:** gamescope is a per-game scaler, not a desktop. For this VM the KWin path (sections 2a and 5) is simpler. Use gamescope only if a specific title needs it, and spike it first.

## 7. Blender over Moonlight

**Not researched in this pass.** The ticket asks for it; the sources gathered here did not cover it. Known constraints from the other sections:
- Blender is a desktop app, so it needs the Desktop Sunshine entry (section 5), not Big Picture.
- Blender's GPU rendering needs the same NVIDIA driver and CUDA/OptiX stack, which is an implementation concern for #84's guest.
- Moonlight stream quality and latency for interactive 3D work are untested here. Measure before committing.

Recommend a separate research ticket for Blender-over-Moonlight and the Synology mount, or fold it into the implementation spike.

## 8. CachyOS driver packages and kernel

**Sources:** CachyOS wiki home (no driver specifics); CachyOS package pages (`linux-cachyos-nvidia-open`, `nvidia-open-dkms`, `nvidia-dkms`); CachyOS forum threads; Arch wiki NVIDIA.

- **Preferred:** `linux-cachyos-nvidia-open` (prebuilt kernel plus module). It is tied to both the kernel and the `nvidia-utils` version. Package pages show 615.78.08 in the cachyos-v3 repo and 615.71.09 / 610.57.04 in others.
- **Fallback:** `nvidia-open-dkms` (or `nvidia-dkms`) on the default CachyOS kernel. DKMS rebuilds on kernel updates.
- **Do not mix:** the CachyOS forum reports that `linux-cachyos-nvidia` (closed) conflicts with `linux-cachyos-nvidia-open`.
- **Mirror pitfall:** a Nov 2026 forum thread reports `linux-cachyos-nvidia-open` unresolvable after a mirror sync, fixed with `cachyos-rate-mirrors`. Run that before updates.
- **Driver support:** RTX 3080 (Ampere) is supported by `nvidia-open` (Arch wiki NVIDIA). Pascal, Maxwell, and Volta would need `nvidia-580xx-dkms` (AUR); not relevant here.
- **Kernel choice:** the prebuilt `-nvidia-open` kernel is the least-friction path. Its kernel version is fixed by the package, so updates pull both together. This matters because the EDID initramfs step (2b) must be rebuilt on each kernel update.

## 9. Proxmox passthrough and VM pitfalls

**Source:** Proxmox VE wiki, "PCI(e) Passthrough" (primary).

- Use **q35 + OVMF** (UEFI). Add `pcie=on` and `x-vga=on` for the GPU device.
- `rombar` and `romfile` control the ROM. Use `romfile` only if the card's ROM cannot be read from the host.
- The Proxmox noVNC/SPICE console **does not show the passed-through GPU's framebuffer**. Validate through Sunshine or an in-guest remote desktop. This is the most important validation constraint for this ticket.
- Check IOMMU groups with `pvesh get /nodes/{nodename}/hardware/pci`. The GPU and its HDMI audio function should be in a group that can be passed through together.
- Bind with `vfio-pci` IDs on the host. Use `disable_vga=1` only if needed (Proxmox wiki).

### eGPU over Thunderbolt (USB4)

- **Not researched in this pass.** The sources gathered did not cover Thunderbolt-attached GPU passthrough and host-side reset behavior. Known risks to test: the GPU may not reset cleanly between VM starts; Thunderbolt hotplug may need PCIe hotplug handling on the host; the eGPU must stay connected while the VM runs.
- Confirm on the Minisforum DEG2 with the actual eGPU before the implementation ticket.

## 10. Unverified items (must be tested)

1. Whether `video=<conn>:e` plus `drm.edid_firmware=<conn>:...` produces a usable KMS output on the RTX 3080 in a Proxmox passthrough VM (section 2b).
2. Whether `krfb-virtualmonitor` with `capture = kwin` streams cleanly at the client's resolution on NVIDIA proprietary (section 2a).
3. Exact `setcap` invocation and whether `cap_sys_admin` survives a package update (section 3d).
4. Environment variable names Sunshine passes to prep commands for client resolution (section 4).
5. Whether the virtual output name is stable across restarts with krfb (section 4).
6. Gamescope headless streaming with NVIDIA (section 6). The field reports conflict.
7. Blender over Moonlight, including Blender's NVIDIA/CUDA setup (section 7).
8. eGPU over Thunderbolt: GPU reset and hotplug behavior in a passthrough VM (section 9).
9. Whether `github.com/mdj2812/sunshine-vdisplay` and `ImStillBlue/sunshine-virtual-display` contents can be fetched directly. GitHub returned 504 during fetch attempts, so their details here come from search snippets only.

## 11. Suggested spike order

1. Get the guest booting with the GPU passed through, driver loaded, and KDE Plasma Wayland autologin working. Validate through Sunshine's `capture = kwin` path, not the Proxmox console.
2. Run the KWin virtual output path (2a) with one client resolution and the Steam Big Picture entry. This is the cheapest test of the design.
3. Only if HDR or NVENC zero-copy is required, run the EDID path (2b) and test the `video=`/`drm.edid_firmware` combination.
4. Test gamescope headless (section 6) only for a title that needs it.
5. Research Blender-over-Moonlight and the eGPU reset issue as separate tickets.

## Sources

Primary:
- Sunshine docs, docs.lizardbyte.dev (capture methods, `capture`, `output_name`, `global_prep_cmd`, `stream_audio`, `system_tray`, `origin_web_ui_allowed`, HDR on Linux, KMS with NVENC, pacman prebuilt, Linux service name, `input` group, prep examples for KDE/NVIDIA/Steam, applications.json, sunshine.conf keys `encoder`, `nvenc_preset`, `adapter_name`).
- Sunshine issue #5266 (maintainer comment by ReenigneArcher, Jun 7, 2026).
- Sunshine issue #1320 (dual GPU; KMS needs the output-owning card).
- Arch wiki, "Kernel mode setting" (`drm.edid_firmware`, `video=` syntax, initramfs embedding for mkinitcpio, booster, dracut).
- Arch wiki, "NVIDIA" (modeset default since nvidia-utils 560.35.03-5; `nvidia-open` support; Pascal/Maxwell/Volta via `nvidia-580xx-dkms`).
- Arch wiki, "Gamescope" (NVIDIA 515.43.04+, `nvidia_drm.modeset=1`, `--expose-wayland`, `--hdr-enabled`, Steam launch).
- gamescope README (ValveSoftware/gamescope, master) and `src/main.cpp` `--backend` options.
- CachyOS wiki home page and CachyOS package pages (`linux-cachyos-nvidia-open`, `nvidia-open-dkms`, `nvidia-dkms`).
- Proxmox VE wiki, "PCI(e) Passthrough".

Field reports (non-primary, labeled as such in the text):
- mdj2812/sunshine-vdisplay (CachyOS, RTX 2070 SUPER, KDE 6).
- DevL0rd/Sunshine-Virtual-Display (CachyOS, KDE 6, NVIDIA).
- gist HarryAnkers (RTX 5080, driver 595.58).
- ianepreston/nixos issue #32 (May 2026, GNOME + RTX 5080).
- ramos-adrian/VirtualMonitorForSunshineWayland README.
- jhonsnake/sunshine-kde-virtual-display.
- Dregu/wizrdbyte gist.
- ImStillBlue/sunshine-virtual-display ("Sunveil", CachyOS, KDE 6, NVIDIA).
- cttech-io/sunshine-display-swap (GNOME, AMD).
- datapush3r gist (vkms, KDE).
- gamescope issue #1984 (headless cursor-only report, Oct 2025).
- bwc9876.dev, Steam Remote Play headless (gamescope).
- CachyOS forum threads on `linux-cachyos-nvidia` vs `-open` conflict and the Nov 2026 mirror sync issue.
