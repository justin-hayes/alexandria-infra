# Research: Thunderbolt eGPU passthrough on the MS-02 Ultra

**Ticket:** wayfinding research #85 "Research Thunderbolt eGPU passthrough on the MS-02 Ultra" (parent map #84, blocks #90)
**Date:** 2026-11-08
**Branch:** `research/tb-egpu-passthrough`

## Recommendation (TL;DR)

**Conditional go for Thunderbolt as the attachment, gated by a hardware spike. Not yet a go for building the Workstation VM spec on the assumption that it works.**

- The MS-02 Ultra has no OCuLink port, so the USB4 v2 (80 Gbps) front ports are the only realistic route for a 3080 in a DEG2. Nothing found rules that path out. The host controller on those ports is an Intel JHL9580 (Barlow Ridge), which supports PCIe tunneling [S8]. The DEG2's Thunderbolt 5 mode uses a JHL9480 [S7].
- Reported results are mixed. An MS-02 Ultra measurement puts the tunnelled link at about 5.06 GB/s, against roughly 7.9 GB/s for native PCIe 4.0 x4 [S19][S3]. Hot-plug works in Linux with a different card [S23]. Thunderbolt eGPU passthrough on Proxmox has been reported working, and also reported crashing the host through PCIe/AER errors [S12][S13][S10].
- The MS-02 Ultra specifically shows AER error storms on the Thunderbolt-side PCH root port `0000:80:1b.4`, and a report of "can't recover" on the Thunderbolt NHI [S10]. A second owner reports an AER storm on the same class of port [S11]. Those are the first things the spike must check.
- Ampere reset behaviour is the largest unknown. The only Ampere-specific evidence is a 3060 Ti that did not reset after VM shutdown [S14][S15]. No 3080 report was found. Blackwell reports are worse [S16][S17].

**Spike gate (must pass before the map commits to TB):** see section 8.

---

## 1. Thunderbolt authorization on a headless Proxmox host

**Sources:** Linux kernel USB4/Thunderbolt doc [S2]; PVE forum UM790 tutorial [S13]; PVE forum "my experience" [S12].

- The kernel's software connection manager advertises security level `user`, which **disables PCIe tunneling by default**. Until a device is authorized, the PCIe devices behind it do not appear [S2].
- Security levels are `none`, `user` (BIOS "Unique ID"), `secure` ("One time saved key"), `dponly`, `usbonly`, and `nopcie` (BIOS option on some USB4 systems). The security level is readable at `/sys/bus/thunderbolt/devices/domainX/security` [S2].
- **If the MS-02 Ultra BIOS is at `user` or `secure`**, the GPU needs an authorization step on every connect. Two routes:
  - **Userspace (`bolt`/`boltctl`):** `boltctl list -a`, then `boltctl enroll <uuid>`. Enrolment stores a policy of `auto`, so a re-plugged device reconnects without a prompt [S13]. The forum UM790 user needed `polkit` running for `boltctl` to work [S13]. A separate forum user reported that `boltctl` saw nothing until nothing else on the host claimed the device [S12].
  - **Kernel udev rule:** the kernel doc gives `ACTION=="add", SUBSYSTEM=="thunderbolt", ATTR{authorized}=="0", ATTR{authorized}="1"`, and says it is acceptable when `iommu_dma_protection` reads `1` [S2]. That is the most headless-friendly route if DMA protection is active.
- **Not verified:** the MS-02 Ultra BIOS Thunderbolt security option name and default. Minisforum's pages returned HTTP 429 during research. Check the BIOS on the box and read `security` and `iommu_dma_protection` from sysfs.
- Install `bolt` on the host (`apt install bolt`), and `policykit-1` if `boltctl` reports `ServiceUnknown` [S13].

## 2. IOMMU groups, ACS, and interrupt remapping

**Sources:** Proxmox PCI passthrough wiki [S1]; PVE forum Thunderbolt IOMMU group thread [S18]; Level1Techs MS-02 Ultra thread [S10].

- Passthrough needs a dedicated IOMMU group. Every device in the group goes to the same guest, or stays with the host [S1][S18]. PCI bridges in the group can normally be ignored [S18].
- Interrupt remapping is required. Without it, PVE says assignment fails with "Interrupt Remapping hardware not found" [S1]. Check with `dmesg | grep remapping`.
- ACS: the wiki says the CPU and BIOS need ACS for separate groups, and `pcie_acs_override=downstream` is a last resort with real risk [S1]. A forum discussion of the same issue notes the override "does not guarantee that passthrough will work" [S18]. This quote was not re-checked against the page; verify before relying on it.
- **MS-02 Ultra specific:** a field report shows `ACSViol` on Thunderbolt-side root port `0000:80:1b.4`, with `thunderbolt 0000:84:00.0` and `xhci_hcd 0000:97:00.0` reported as "can't recover (no error_detected callback)" [S10]. An MS-02 Ultra owner says the same port floods the log with about 20,000 AER lines. That owner masks error reporting on that port at boot, which they say silences the log but does not fix the firmware [S11].
- **Not verified:** the eGPU's actual IOMMU group on this box. Run the wiki's `pvesh get /nodes/<node>/hardware/pci --pci-class-blacklist ""` [S1] with the dock attached, then confirm whether the 3080's audio function sits in the same group.

## 3. Required host configuration (candidate, to validate in the spike)

**Sources:** Proxmox wiki [S1]; Arch External GPU [S3]; eGPU.io [S4]; LKML hp window patch [S5]; Super User [S6]; forum reports [S10][S12][S13].

**BIOS**
- VT-d on, Above 4G decoding on, Resizable BAR on (optional; see §3.4).
- Thunderbolt security level: set to `none` or `user` and enroll with `boltctl`, or `user` plus the udev rule (§1). Record the choice.
- Thunderbolt PCIe tunneling on. Some reports say disabling it drops dock devices [S12].
- Set the DEG2's physical switch to **TB5, not OCuLink** [S7][S19].

**Kernel command line (candidate)**
```
intel_iommu=on iommu=pt pcie_ports=native pcie_aspm=off pcie_port_pm=off \
  pci=assign-busses,realloc,hpbussize=0x33,hpmmiosize=128M,hpmmioprefsize=16G
```
- `pcie_ports=native` and the hotplug window parameters are the eGPU.io and Arch combination [S3][S4]. `hpmmiosize`/`hpmmioprefsize` have existed since kernel 5.5 [S5][S6]. The eGPU.io sample uses `hpmmioprefsize=512M` [S4], and the Arch sample uses `16G` [S3]. Pick a value from the spike, not from either source.
- `pcie_aspm=off` is in several reports that fixed AER storms on Intel and AMD hosts [S12][S13][S10]. It costs power. Turn it off only if needed.
- `pci=realloc` broke a NIC on another Intel host until it was adjusted [S12]. Check the 10 GbE and 25 GbE ports after each change.
- Some reports suggest `thunderbolt.host_reset=0` to keep the BIOS tunnel [S24]. That source is an Ubuntu 26.04 write-up, not Proxmox. Treat it as an option to test, not a default.

**Driver binding**
- Blacklist `nouveau` and `nvidia*` on the host [S1].
- Bind the GPU early to `vfio-pci` by device ID, with `softdep` on the Thunderbolt and xHCI drivers so they do not claim the device first [S12][S13]. The forum example is `options vfio-pci ids=<gpu>,<audio>`.
- Confirm after reboot with `lspci -k` that `vfio-pci` is the driver for the GPU and its audio function [S1].
- Confirm the link: `lspci -vv` `LnkSta` should show x4 at 16 GT/s (Gen4). The Arch wiki's `dmesg` line `limited by 2.5 GT/s PCIe x4 link` is the diagnostic for a degraded link [S3].

**VM**
- q35 + OVMF, `hostpci` with `pcie=1`, all functions. The wiki's MMIO-window issue applies to GPUs with 24 GB or more VRAM [S1], so the 3080's 10 GB should not need the enlarged window. Keep `x-vga` off for a headless guest.
- Set `onboot=0`. Passthrough prevents migration [S1].

**Resizable BAR**
- Over a Thunderbolt hotplug path, the kernel allocator sizes the BAR window at a 256 MB default and does not consult the ReBAR capability [S25]. Expect 256 MB BAR1 on the tunnelled device unless a sizing hint works. Impact on a 3080 has not been measured here.

## 4. Failure behaviour and recovery

**Sources:** Level1Techs MS-02 Ultra thread [S10]; PVE forum "my experience" [S12]; PVE 3060 Ti thread [S14]; vendor-reset #76 [S15]; Level1Techs 5090 thread [S16]; riftstack [S17]; Unraid 5090 thread [S27].

**Dock power loss or unplug while the VM runs (this is the likely worst case)**
- Reported result: a fatal DLP error on the Thunderbolt-side port, `PCIe link lost`, `pcieport ... not ready after bus reset`, a soft lockup in PM runtime, and QEMU's "Unrecoverable error detected... kill the guest" [S12]. A similar sequence appears on an MS-02 Ultra with AER on `80:1b.4` [S10].
- Recovery: `qm stop` if the host responds. If not, reboot the host. No source offers an in-place recovery for this case.
- Procedure: stop the VM before you power off or unplug the dock.

**VM stop and start (Ampere reset)**
- The only Ampere evidence is a 3060 Ti. Its owner reports the GPU does not reset after VM shutdown. `vendor-reset` only supports AMD [S14][S15]. A workaround on that thread: set `d3cold_allowed=0` and `power/control=on` on every function in the group [S15]. Another user reports disabling ROM BAR and "All functions" fixed the problem for them [S14]. A third reports `qm suspend`/`qm resume` once recovered it [S14]. These are single-user reports.
- Blackwell reports are worse: the card becomes unrecoverable without a host reboot [S16][S17]. A Unraid owner reports the HDMI audio function failing FLR and killing the slot, and that removing that function fixed it [S27]. Pass the audio function with the GPU or test its reset separately.
- An MS-02 Ultra owner says PVE puts GPUs into D3cold on this platform, which causes wake problems, and they keep the GPU out of D3cold [S11]. Apply the same setting on the 3080 and test it.
- Procedure: test 20 or more consecutive start/stop cycles before accepting. If the GPU is stuck, the fallback is a host reboot.

**Host reboot with the dock already attached**
- The consistent message is that the dock should be powered and attached at cold boot. Hot-plug after boot is described as unreliable [S4][S24]. For a headless host that means the dock is on before the host.

**Dock power-off with the VM stopped**
- A UM790 user says the eGPU must be authorized after each power cycle unless the policy is `auto` [S13]. If `boltctl` shows the device as `authorized` with policy `auto`, reconnect should be automatic. This is a headless-relevant test (§8).

## 5. Bandwidth

**Sources:** PC Watch DEG2 review [S19]; Intel ARK [S9]; Tom's Hardware [S20]; XDA [S21]; eGPU link tables from third parties [S3] (secondary).

- **Theoretical:** PCIe 4.0 x4 is about 7.88 GB/s of payload, and USB4 v2 / TB5 carries up to 64 Gbps of PCIe [S3]. USB4 40 Gbps tunnels about PCIe 3.0 x4 [S3].
- **Measured (3DMark bandwidth, RTX 3090 in DEG2, TB5 mode):** about 5.06 GB/s on the USB4 v2 port, and about 2.92 GB/s on the USB4 40G port. The PC Watch article reports these for MS-02 Ultra; I read the second result block as MS-02 Ultra, which should be checked [S19].
- **Native OCuLink (same test, different host and card setup):** 6.70 GB/s [S21]. Do not compute a like-for-like ratio from this: the host, card and test conditions differ. The MS-02 Ultra number is the only one that matters for this decision, and it is itself from a secondary source.
- **Gaming:** one OCuLink vs TB5 comparison (RTX 5070 Ti, different host and enclosure) shows TB5 up to 14% slower on average [S20]. That is a direction, not a number for this host.
- **Blender:** the GPU reads the scene once at load, then renders on-card. Expect a small effect on load time. Not measured here.
- **Sunshine / Moonlight:** encoding happens on the GPU's NVENC inside the guest [not verified for this setup]. The stream traffic goes over the LAN or Tailnet, not Thunderbolt. Thunderbolt bandwidth is not the streaming constraint.

## 6. Power and hardware prerequisites

- **DEG2 needs its own ATX or SFX PSU.** It is not bus-powered [S7][S19]. The host's front USB-C ports are not a power source for a 3080. Their PD budget was not verified; treat the host as supplying no card power.
- **RTX 3080 power:** 320 W board power, 750 W recommended system PSU, 2× 8-pin [S22]. Size the dock's PSU for the card.
- **Dock:** Minisforum lists Thunderbolt 5 downstream at 30 W and upstream at 140 W [S7]. The dock PSU and the card's 8-pins are separate from the host's power budget.
- **Host BIOS:** the MS-02 Ultra reduces CPU limits to 90/110 W when a discrete GPU is installed [S8]. Account for this in the CPU pinning spec.
- **M.2 slot on DEG2:** unused per the map. Not researched.

## 7. Field reports

| Setup | Result | Source |
|---|---|---|
| MS-02 Ultra, Proxmox 9.2.10, TB-side root port AER storm | Reboots, PCIe errors on `80:1b.4`, `thunderbolt` and `xhci` "can't recover" | [S10] |
| MS-02 Ultra, AER storm masked at boot | Log quiet; firmware issue not fixed | [S11] |
| MS-02 Ultra, DEG2 with RTX PRO cards, TB5 mode | Not a passthrough report. The owner used the 10 GbE slot and two in-chassis GPUs, not a dock | [S11] |
| DEG2 TB5 mode with RX 6600 on MS-02 Ultra, Linux and Windows | Hot-swap works as expected | [S23] |
| GMKtec/Thinkpad TB4 eGPU, PVE 8.4.1, AMD RX 7600M XT | Passthrough works. Crashed host through PCIe errors until `pcie_aspm=off` and NHI-only passthrough | [S12] |
| UM790 Pro, AOOSTAR eGPU, PVE | Working after `boltctl enroll` and `vfio-pci` bind | [S13] |
| RTX 3060 Ti, PVE | GPU does not reset after VM shutdown | [S14] |

Reports are mostly AMD on other Intel hosts. Nothing found pairs a 3080 with an MS-02 Ultra and passthrough.

## 8. Go / no-go and spike gate

**Go for Thunderbolt as the attachment, conditional on the spike.** Nothing else reaches the 3080 from this host. Reject the approach if the spike fails, and then reconsider the card or host rather than this attachment.

**Spike pass criteria** (run on the actual MS-02 Ultra with the DEG2 and 3080):

1. **Cold boot:** dock powered before host boot. The GPU and audio function appear in `lspci`, bound to `vfio-pci`, with `LnkSta` at x4 16 GT/s, and no `hpbussize`/`realloc` error in `dmesg`.
2. **NIC and other devices unchanged** after the kernel command line changes.
3. **Authorization:** record the BIOS security level and `iommu_dma_protection`. Verify that a re-plug authorizes without manual steps, under the chosen method.
4. **Start/stop:** 20 consecutive VM start/stop cycles. Each guest start shows the GPU via `nvidia-smi`. No AER fatal in the host log.
5. **Host reboot with VM start:** the GPU works without intervention.
6. **Dock power-off with VM stopped:** host stays up. Power the dock back on and confirm the GPU returns without a host reboot.
7. **Load:** a 1-hour Blender render and a 1-hour Sunshine session, with no AER entries on `80:1b.4` or the Thunderbolt NHI beyond the boot-time baseline.
8. **Failure path:** a dock power-off while the VM runs. Record the outcome. A host reboot is an accepted recovery; the outcome must be recorded, not assumed.

## 9. Open questions (to verify on the box)

- MS-02 Ultra BIOS Thunderbolt security level and PCIe tunneling option names and defaults.
- The eGPU's IOMMU group, the group's ACS capability, and whether the 3080's audio function is in it.
- Whether `thunderbolt.host_reset=0` is needed on PVE 9's kernel.
- DEG2 firmware version, and whether the dock's "Follow Start UP" switch behaves as expected on the host.
- Whether NVIDIA's driver reset behaviour on a 3080 behind this path matches the 3060 Ti reports.
- Forum quotes from S18 and the "does not guarantee" line in §2 have not been re-checked against the pages.
- Source gap: Minisforum's official MS-02 Ultra and DEG2 pages returned HTTP 429. Specs here come from search excerpts and third-party reviews. Confirm port labels and the TB5/OCuLink switch position on the hardware.

## Sources

- [S1] Proxmox VE wiki, PCI Passthrough: https://pve.proxmox.com/wiki/PCI_Passthrough
- [S2] Linux kernel docs, USB4 and Thunderbolt: https://docs.kernel.org/admin-guide/thunderbolt.html
- [S3] Arch Wiki, External GPU: https://wiki.archlinux.org/title/External_GPU
- [S4] eGPU.io, State of eGPU Hot-Plug for NVIDIA: https://egpu.io/forums/thunderbolt-linux-setup/state-of-egpu-hot-plug-for-nvidia
- [S5] LKML, PCI: Add hp_mmio_size and hp_mmio_pref_size parameters: https://lkml.iu.edu/hypermail/linux/kernel/1907.0/00488.html
- [S6] Super User, hotplug bridge prefetchable memory: https://superuser.com/questions/1054657/how-can-i-reserve-hotplug-bridges-memory-only-for-prefetchable-memory-using-the
- [S7] Minisforum DEG2 product page: https://store.minisforum.com/products/minisforum-deg2-oculink-egpu-dock (search excerpt)
- [S8] ServeTheHome, MS-02 Ultra review: https://www.servethehome.com/minisforum-ms-02-ultra-review-intel-new-home-lab-king
- [S9] Intel ARK, Core Ultra 9 285HX: https://www.intel.com/content/www/us/en/products/sku/242297/intel-core-ultra-9-processor-285hx-36m-cache-up-to-5-50-ghz/specifications.html
- [S10] Level1Techs, Proxmox, MS-02 Ultra, and PCIe/Thunderbolt errors: https://forum.level1techs.com/t/proxmox-ms-02-ultra-and-pcie-thunderbolt-errors/254660
- [S11] illofspeed, minisforum-ms02-ultra-dual-gpu README: https://github.com/illofspeed/minisforum-ms02-ultra-dual-gpu/blob/main/README.md
- [S12] PVE forum, my experience with proxmox + thunderbolt eGPU: https://forum.proxmox.com/threads/my-experience-with-proxmox-thunderbolt-egpu.166476/
- [S13] PVE forum, eGPU Thunderbolt passthrough tutorial, Minisforum UM790 Pro: https://forum.proxmox.com/threads/easy-tutorial-for-egpu-thunderbolt-passthrough-on-a-minisforum-um790-pro.173236/
- [S14] PVE forum, Help resetting a 3060 Ti after VM shutdown: https://forum.proxmox.com/threads/help-resetting-a-3060-ti-after-vm-shutdown.140173/
- [S15] gnif/vendor-reset issue 76: https://github.com/gnif/vendor-reset/issues/76
- [S16] Level1Techs, RTX 5090 reset bug in VM passthrough: https://forum.level1techs.com/t/do-your-rtx-5090-or-general-rtx-50-series-has-reset-bug-in-vm-passthrough/228549?page=2
- [S17] riftstack, NVIDIA reset bug: https://riftstack.ai/research/bug-bounty-nvidia-reset-bug
- [S18] PVE forum, Possible to passthrough Thunderbolt controller if not in isolated IOMMU group: https://forum.proxmox.com/threads/possible-to-passthrough-thunderbolt-controller-to-vm-if-not-in-isolated-ioomu-grouop.120690/
- [S19] PC Watch, DEG2 review (Japanese): https://pc.watch.impress.co.jp/docs/column/yajiuma-mini-review/2078571.html
- [S20] Tom's Hardware, OCuLink vs Thunderbolt 5 on RTX 5070 Ti: https://www.tomshardware.com/pc-components/gpus/oculink-outpaces-thunderbolt-5-in-nvidia-rtx-5070-ti-tests-latter-up-to-14-percent-slower-on-average-in-gaming-benchmarks
- [S21] XDA, OCuLink vs USB4 hands-on: https://www.xda-developers.com/oculink-egpu-hands-on
- [S22] NVIDIA, GeForce RTX 3080: https://www.nvidia.com/en-us/geforce/graphics-cards/30-series/rtx-3080
- [S23] Reddit r/MiniPCs, MS-02 Ultra review: https://www.reddit.com/r/MiniPCs/comments/1q6a23e/minisforum_ms02_ultra_review
- [S24] LLMS-Explorer, Thunderbolt eGPU on Linux for local LLM inference: https://llms-explorer.com/tree/thunderbolt-egpu-linux/ (secondary)
- [S25] Linux Foundation forum, Make the Linux kernel ReBAR-over-Thunderbolt friendly: https://forum.linuxfoundation.org/discussion/870568/make-the-linux-kernel-rebar-over-thunderbolt-friendly
- [S27] Unraid forum, RTX 5090 passthrough and HDMI audio function: https://forums.unraid.net/topic/195807-rtx-5090-gb202-passthrough-stable-gpu-no-audio-reset-bug-isolated/

Primary sources (S1, S2, S3, S5, S9, S22) are the basis for the mechanisms. Field reports (S10–S17, S23–S25, S27) are used for failure modes and are single-user accounts unless noted. Spec figures for the MS-02 Ultra and DEG2 come from search excerpts because the Minisforum pages were unavailable.
