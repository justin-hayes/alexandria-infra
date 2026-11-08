# Research: Blender over Moonlight and Sunshine

**Ticket:** alexandria-infra#97 "Research Blender over Moonlight on a headless Sunshine guest"
**Date:** 2026-11-08
**Branch:** `research/blender-moonlight-sunshine`
**Related:** `docs/research/headless-sunshine-cachyos.md` (display path, driver, and VM setup; this note does not repeat it)

## Recommendation (TL;DR)

Blender is usable over Moonlight for modeling and lookdev, but only if the input path is set up on purpose. Four things matter most:

1. **Mouse navigation depends on relative motion.** Blender's viewport orbit, pan, and zoom need relative mouse deltas and a pointer that stays inside the window. Use Moonlight's relative mouse mode (toggle with `Ctrl+Alt+Shift+M`) and capture the pointer (`Ctrl+Alt+Shift+Z`). Absolute mode will make the orbit jump at the screen edges.
2. **Pen input is Linux-client-specific.** A pen reaches Blender only when the Moonlight client sees a real pen device and the Sunshine host has pen events enabled. On other clients it is probably touch emulation. Verify this on each client before you rely on pressure.
3. **Start with 4:2:0 HEVC.** The host can send 4:4:4 (Sunshine added Linux NVIDIA hardware 4:4:4 in v2026.914.233613), and the RTX 3080 NVDEC/NVENC matrix lists 4:4:4 as supported. Text-heavy Blender UI does look better in 4:4:4. Make it a spike, not the default, because it costs bandwidth and needs a client decoder that supports it.
4. **NVENC and Cycles share one GPU.** Rendering with Cycles on the same card will stall the stream. Stream while modeling in the viewport. Stop or move renders when you stream, or accept lower frame rates.

Blender on Fedora: use the official tarball from blender.org, not the Fedora RPM (secondary sources say the Fedora RPM is built without OptiX). Driver floor is 575 for Blender OptiX, 590.48.01 for Sunshine's prebuilt CUDA packages. Fedora 45 RPM Fusion 615 satisfies both (see section 7).

---

## 1. Mouse, scroll, and side buttons

**Source:** Moonlight-qt `app/streaming/input/mouse.cpp` (master). Sunshine config reference (`docs.lizardbyte.dev` configuration page, `mouse`, `high_resolution_scrolling`).

- Moonlight has two mouse modes. Absolute sends the client's pointer position (`LiSendMousePositionEvent`). Relative sends deltas (`LiSendMouseMoveEvent`). Moonlight 6.2.0 (released about one month before this note) stopped capturing the cursor in windowed mode by default. Click or `Ctrl+Alt+Shift+Z` to capture it.
- Blender's view navigation is relative by nature. Absolute mode works for clicking menus and nodes but produces jumps during orbit. Pick relative mode for modeling sessions.
- Scroll: Moonlight sends high-resolution scroll (`LiSendHighResScrollEvent`, 120 units per notch) and legacy scroll. Sunshine passes high-resolution scroll through when `high_resolution_scrolling = enabled`, which is the default. If Blender zooms too fast, set it to `disabled` and compare.
- Side buttons (back/forward): **not verified.** I did not find Moonlight source that maps extra mouse buttons to Sunshine. Test on the client. Blender uses them rarely, so the impact is low.

## 2. Keyboard shortcuts and Moonlight interception

**Source:** Moonlight-qt `app/streaming/input/keyboard.cpp` (master); Moonlight 6.2.0 release notes (Flathub); Sunshine `keybindings` config reference.

Moonlight intercepts a set of combos only when **Ctrl+Alt+Shift** are all held:

| Combo | Action |
|---|---|
| `Ctrl+Alt+Shift+Q` | Quit stream |
| `Ctrl+Alt+Shift+Z` | Toggle pointer capture |
| `Ctrl+Alt+Shift+X` | Toggle fullscreen |
| `Ctrl+Alt+Shift+S` | Toggle stats overlay |
| `Ctrl+Alt+Shift+M` | Toggle absolute/relative mouse mode |
| `Ctrl+Alt+Shift+N` | Show cursor (remote desktop mode only) |
| `Ctrl+Alt+Shift+L` | Pointer region lock |
| `Ctrl+Alt+Shift+D` | Minimize |
| `Ctrl+Alt+Shift+V` | Paste clipboard as text |
| `Ctrl+Alt+Shift+K` | Toggle system keyboard grab (6.2.0) |

- Blender does not use these combos in default keymaps as far as I found, so collisions are unlikely. Check any custom keymap that uses Ctrl+Alt+Shift.
- The Windows/Super key is forwarded only while system key capture is active (`Ctrl+Alt+Shift+K`). Without that, the client OS may take it.
- **Remapping:** Moonlight has no GUI for remapping keys. Moonlight issue #1126 ("Allow customization of hotkeys") is open. Sunshine's `keybindings` setting maps Windows virtual-key codes on the host (the default maps Shift, Ctrl, Alt to the left-side variants). Its docs say it exists because Wayland blocks some clients from sending the Win key. If you need a remap, do it in Blender's keymap or the host compositor, not in Moonlight.
- `key_rightalt_to_key_win` exists in Sunshine, but the docs scope it to Windows hosts. Not relevant for the KWin Linux host.

## 3. Pen and tablet, per client

**Sources:** Moonlight-qt `app/streaming/input/abstouch.cpp` (master); Moonlight-qt `session.cpp`; Sunshine `native_pen_touch` config reference; libvirtualhid `docs/platform-support.md`; Sunshine `src/platform/linux/input/virtualhid.cpp`.

**Host (Sunshine on Linux):**
- Sunshine's `native_pen_touch` is enabled by default. It is wired through `pen_update`.
- On Linux, pen and touch come from the `libvirtualhid` uinput backend. libvirtualhid docs say Linux uinput supports pen tablet and touchscreen. It needs read/write on `/dev/uinput` and membership in the `input` group. Membership takes effect only after a new login (Sunshine config docs).
- The pen device is created on the host, so KWin must map it to the captured output. **Not verified:** whether KWin maps a uinput pen to the virtual `krfb` output or to the whole layout. Test this in the spike (section 9).

**Client, Linux (moonlight-qt):**
- Pen is sent only when SDL reports the touch device's name as `pen` **and** the host advertises `LI_FF_PEN_TOUCH_EVENTS`. Otherwise Moonlight falls back to touch emulation.
- Pressure is forwarded. Tilt is sent as `LI_TILT_UNKNOWN`, rotation is unknown, and pen buttons are sent as 0. Blender's tilt-sensitive brushes will not get tilt. Barrel buttons do not reach Blender through Moonlight.
- No `pen.cpp` exists in the repo. Pen logic is in `abstouch.cpp`.

**Client, Windows, macOS, iPad:** **Not researched in this pass.** I did not verify pen pass-through on Moonlight for Windows, macOS, or iPadOS. The secondary note from earlier research is that Moonlight iOS pen input is touch-based unless verified otherwise. Treat all non-Linux pen behavior as unverified until tested.

## 4. Pointer capture vs absolute mode vs Blender continuous grab

- **Moonlight pointer capture** (`Ctrl+Alt+Shift+Z`) controls whether the local cursor is locked to the stream window. Without it, the local cursor can leave the window and send no input.
- **Absolute vs relative** (`Ctrl+Alt+Shift+M`) controls what kind of mouse event Moonlight sends (section 1).
- **Blender continuous grab** is a Blender preference for drag fields. It warps the cursor so drag values do not stop at the screen edge. Warping is done by Blender through the compositor. On KWin Wayland, Blender's warp requests go through the Wayland pointer-constraints path. **Not verified** whether this works through the Sunshine virtual input device. Test it: drag a number field across the full stream width, then check whether the value stops at the edge.
- Recommendation: relative mode, pointer capture on, Blender continuous grab on. If field drags misbehave, disable continuous grab first.

## 5. Codec, bitrate, and 4:4:4

**Sources:** Moonlight-qt `session.cpp`; Sunshine `hevc_mode`, `av1_mode`, `max_bitrate`, `minimum_fps_target` config reference; NVIDIA Video Encode/Decode GPU Support Matrix (developer.nvidia.com); Sunshine v2026.914.233613 changelog (`raw.githubusercontent.com/LizardByte/Sunshine/changelog/CHANGELOG.md`).

- **Codec.** The RTX 3080 (Ampere, NVENC 7th gen) encodes H.264 4:2:0, H.264 4:4:4, HEVC 4:2:0 and 4:4:4, HEVC 10-bit. It does **not** encode AV1 (matrix: AV1 encode NO). Use HEVC for the stream. AV1 is not an option on this card.
- **Decode (client).** The NVIDIA NVDEC matrix lists HEVC 4:4:4 8/10/12-bit as supported on the RTX 3080 row. The column alignment came from my reading of the table and should be rechecked against the page. The client decoder matters more than the host: Moonlight's Linux client decodes through VAAPI, VDPAU, or Vulkan Video, so the client GPU must support 4:4:4 HEVC decode. If not, Moonlight falls back to software decode with a warning.
- **4:4:4 gating.** Moonlight advertises 4:4:4 formats (`H264_HIGH8_444`, `H265_REXT8_444`, `H265_REXT10_444`, `AV1_HIGH8_444`) only when the user enables `enableYUV444`. It warns if the host lacks `SCM_MASK_YUV444`. Sunshine added hardware 4:4:4 for Linux NVIDIA in v2026.914.233613 (PRs #4965 and #5315 merged June 2026). Before that, 4:4:4 was Windows-only (since v2025.118.151840).
- **Bitrate.** Sunshine `max_bitrate` caps the encode bitrate in Kbps (0 means use the client's request). Start with the client request and cap only if the link saturates. `minimum_fps_target` controls duplicate frames on static content. Leave it at 0 (half the stream FPS) for Blender, where the viewport is static while you think.
- **Color range.** Moonlight 6.2.0 defaults to full-range color. Blender's viewport is sRGB/full range; a limited-range mismatch shows as washed-out blacks. Check this in the spike.

## 6. Network latency: LAN and Tailscale

**Sources:** Sunshine `packetsize`, `fec_percentage`, `lan_encryption_mode`, `wan_encryption_mode` config reference; Tailscale DERP routing troubleshooting (`tailscale.com/docs/reference/troubleshooting/network-configuration/derp-routing`, validated Mar 16, 2026).

- **LAN.** Keep the stream on the wired LAN. Use `lan_encryption_mode = 0` for LAN testing to see the latency floor, then compare with encryption on. Encryption costs CPU on both ends.
- **Tailscale direct vs relay.** Run `tailscale status` on the client during a stream. A `relay "code"` line means traffic goes through DERP (relay) and will add latency and jitter. A direct address means the stream is peer-to-peer. `tailscale ping` shows the path per ping. If the stream is on DERP, fix NAT/direct path first. Tuning comes after.
- **`packetsize`.** Sunshine's docs say to limit packet size on low-MTU links to avoid fragmentation. The docs give a formula: max UDP size = MTU − 28, and `packetsize` = max UDP size − 16. The docs' OpenVPN example ends at 1346 bytes for the payload. Use `ping -M do` to find the largest unfragmented payload on the Tailscale path, then set `packetsize`. **The Tailscale interface MTU is not verified here.** Do not copy a number from this note; measure it.
- **FEC.** `fec_percentage` defaults to 20 (percentage of error-correction packets per data packet). Raising it corrects more loss at more bandwidth. On a clean LAN, keep 20. On a lossy Tailscale path, test 20 then 30 and watch for retransmit-like stutter. Do not set above what the link can carry.
- **Client packetsize.** Moonlight for Android/iOS cannot set `packetsize`, so the host-side setting is the only control there.

## 7. Blender GPU setup on Fedora

**Sources:** `blender.org/download/requirements` (lists NVIDIA GeForce 900+ with driver for Linux); Blender manual GPU Rendering (5.2 LTS); Blender 5.3 release notes (planned 2026-11-10, secondary source only); Fedora discussion and a YouTube guide on Blender packaging (secondary).

- **Compute capability.** CUDA needs compute 5.0+. OptiX needs compute 5.0+ and driver ≥ 575 (Blender manual, 5.2 LTS). OIDN GPU denoise needs compute 7.0+. The RTX 3080 (compute 8.6) meets all three.
- **Driver floor.** Blender OptiX: 575. Sunshine prebuilt CUDA packages: 590.48.01 (CUDA 13.1.1). Fedora 45 RPM Fusion 615 meets both (from the earlier driver research in `headless-sunshine-cachyos.md`).
- **Packaging.**
  - **Tarball (recommended).** Download from blender.org. It bundles its own Python and Cycles. Preserves OptiX support. Use this for production work.
  - **Fedora RPM.** Secondary sources say the Fedora RPM is built without OptiX. Use CUDA only if you use it at all. **Not verified** against Fedora's package.
  - **Flatpak (Flathub).** Needs the matching NVIDIA GL/CUDA runtime extension for the host driver version. **Not verified** for this driver branch. Common failure mode: the Flatpak runtime version and host driver version drift apart.
- **Blender 5.3.** Secondary notes say Vulkan becomes the default Linux GPU backend in 5.3 (planned 2026-11-10, not yet released as of this note), and a DLSS viewport denoiser needs driver 620+. **Unverified** against blender.org. Recheck once 5.3 ships.

## 8. NVENC vs Cycles GPU contention

**Status:** design inference. No measurement was done in this pass.

- NVENC is a separate fixed-function engine on Ampere, but it shares the card's VRAM, memory bandwidth, and PCIe path with CUDA/OptiX compute. Sunshine's NVENC path and Cycles compete mostly on memory bandwidth and the GPU scheduler.
- **Expected symptoms:** frame drops, encoder latency spikes, and Blender viewport lag while a render is running.
- **Mitigations to try, in order:**
  1. Do not render while streaming. Use viewport modes that are light: Solid or Material Preview with EEVEE, not Rendered view with Cycles.
  2. If you must render while streaming, lower Cycles samples or use a smaller render region. Use `nvidia-smi dmon` on the host to see whether the encoder or compute is saturated.
  3. Try `encoder = software` (x264/x265) as a diagnostic. If the stutter goes away, NVENC contention is the cause. Software encoding costs guest CPU.
  4. Keep the stream bitrate modest during renders. A lower `max_bitrate` reduces encode work.
- **Not verified:** the actual frame-time impact on RTX 3080 with Blender 5.x Cycles. Test before designing a render workflow around streaming.

## 9. Recommended starting config

**Host, Sunshine (`~/.config/sunshine/sunshine.conf`)**

```ini
capture = kwin
encoder = nvenc
nvenc_preset = <check reference table; pick the balanced/low-latency value>
hevc_mode = <allow HEVC; check table for value>
av1_mode = disabled            # RTX 3080 cannot encode AV1
keyboard = enabled
mouse = enabled
high_resolution_scrolling = enabled
native_pen_touch = enabled
max_bitrate = 0                # use client request; cap only if the link saturates
minimum_fps_target = 0
fec_percentage = 20
packetsize = <measured; see section 6, default not confirmed>
lan_encryption_mode = 0        # LAN baseline; test 1 for comparison
wan_encryption_mode = 1        # keep encryption on the Tailscale path
```

**Client, Moonlight (Linux, moonlight-qt 6.2.0 or later)**

- Resolution: 1920x1080 (the 6.2.0 default; match your Blender viewport).
- Codec: HEVC.
- Color: 4:2:0 for baseline. Turn on `enableYUV444` only for the 4:4:4 spike.
- Mouse mode: relative. Pointer capture on.
- Keep the default `Ctrl+Alt+Shift` combos.

**Host, Blender**

- Preferences > Input: continuous grab on for drag fields (test; disable if it fights the stream cursor).
- Viewport: Solid or Material Preview for streaming sessions.

## 10. Spike checklist

Run these in order on the real stack. Record results in this note or a follow-up.

1. Confirm `capture = kwin` shows the Blender window at 1080p and the pointer is embedded in frames.
2. Relative mode: orbit, pan, and zoom in Blender's viewport for 2 minutes. Look for edge jumps.
3. Scroll: zoom with the wheel and compare `high_resolution_scrolling` on and off.
4. Drag a number field past the stream edge with continuous grab on. Check whether the value stops at the edge.
5. Pen: on a Linux client, confirm SDL reports `pen` (check moonlight-qt logs). Draw a sculpt stroke and check pressure. Check tilt (expected unknown).
6. Pen mapping: confirm the uinput pen maps to the captured output, not the full layout.
7. 4:2:0 vs 4:4:4: compare Blender UI text at 1080p. Check the client decoder stays hardware-accelerated.
8. Color range: compare a known gray swatch in Blender against the client display.
9. Tailscale path: `tailscale status` should show `direct` during the stream. If it shows `relay`, record the DERP region and retest.
10. MTU: `ping -M do` to find the largest unfragmented payload on the Tailscale path. Set `packetsize` from it.
11. FEC: compare 20 vs 30 on the Tailscale path with a motion-heavy Blender scene.
12. Contention: run a Cycles render while streaming. Note stutter. Repeat with `encoder = software` and compare.
13. Blender GPU: confirm Cycles shows the RTX 3080 under OptiX (tarball build) and check the driver version it reports.

## 11. Unverified and open items

- Side mouse buttons (back/forward) pass-through to Blender.
- Pen behavior on Moonlight for Windows, macOS, and iPadOS (not researched).
- Whether KWin maps a uinput pen to the `krfb` virtual output.
- Whether Blender's continuous grab works through the Sunshine virtual input device on KWin Wayland.
- The Tailscale interface MTU and the `packetsize` default in the Sunshine build you run.
- The NVDEC column alignment for HEVC 4:4:4 on the RTX 3080 row (read the NVIDIA page directly).
- Blender Fedora RPM OptiX support (secondary sources only).
- Blender Flatpak runtime and driver compatibility for driver 615.
- Blender 5.3 Vulkan default on Linux and DLSS denoiser driver floor (planned release 2026-11-10; secondary sources only).
- NVENC vs Cycles frame-time impact on RTX 3080 (no measurement in this pass).
- The exact `nvenc_preset` and `hevc_mode` values to use (the reference table was not fully read in this pass).
- Any claim about the Sunshine 4:4:4 Linux path working on KWin capture specifically (the release notes cover NVIDIA hardware YUV 4:4:4 but not the capture backend).

## Sources

- Sunshine configuration reference: `docs.lizardbyte.dev` (configuration page)
- Sunshine changelog: `raw.githubusercontent.com/LizardByte/Sunshine/changelog/CHANGELOG.md`
- Sunshine Linux input: `src/platform/linux/input/virtualhid.cpp`; libvirtualhid `docs/platform-support.md`
- Moonlight-qt: `app/streaming/input/keyboard.cpp`, `mouse.cpp`, `abstouch.cpp`, `app/streaming/session.cpp`
- Moonlight 6.2.0 release notes (Flathub)
- NVIDIA Video Encode and Decode GPU Support Matrix: developer.nvidia.com
- Blender requirements: `blender.org/download/requirements`
- Blender manual, GPU Rendering (5.2 LTS)
- Tailscale DERP routing troubleshooting: `tailscale.com/docs/reference/troubleshooting/network-configuration/derp-routing`
- Secondary (not verified against primary): Fedora discussion and YouTube guide on Blender packaging; Blender 5.3 planning notes
