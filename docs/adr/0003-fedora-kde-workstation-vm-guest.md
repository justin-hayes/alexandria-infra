# Fedora KDE guest for the Workstation VM

**Status:** withdrawn on 2026-12-22, never implemented. The Workstation VM was cancelled in favour of an operating system installed directly on a separate machine, so nothing in this repo should follow this decision. [ADR 0014](0014-the-workstation-is-a-physical-machine-that-sleeps.md) records the machine that replaced it. See [#84](https://github.com/justin-hayes/alexandria-infra/issues/84).

The Workstation VM runs Fedora KDE (Plasma 6 Wayland) instead of the Debian 13 Template that every other VM uses. It is built from the pinned Fedora Cloud Base qcow2, imported straight into the VM by OpenTofu with no second Template, and then configured by Ansible: the NVIDIA driver from RPM Fusion, the official Sunshine RPM, Steam and Blender. Fedora was the only candidate that met every requirement: an NVIDIA driver new enough for Blender OptiX (575 or later), Sunshine packaged by its upstream, a cloud image that fits the repo's cloud-init + Ansible pattern, and a Plasma 6 desktop that supports the KWin virtual-display path for headless streaming.

## Considered Options

- **Debian 13 + KDE**: it would reuse the Template, but trixie ships NVIDIA 550, below the OptiX floor, and the Debian archive has no Sunshine package. Fixing both means using outside repos, which removes most of Debian's stability advantage.
- **CachyOS**: the starting preference. It was dropped without a test build because its costs don't depend on whether it boots: there is no cloud image (rebuilds need Packer driving the ISO installer, a pipeline nothing else here uses), its wiki recommends against VM installs, and a rolling release can't be rolled back to a date. Its CPU-tuned packages gain little on a VM whose games are limited by the GPU.
- **Bazzite**: atomic rollback is attractive, but the image limits what Ansible can change, and the Sunshine flatpak can't use KMS capture, which is the HDR fallback. Rebuilding from this repo already covers last-resort rollback.

## Consequences

- The Fedora release is a variable in code (45 at decision time). The routine upgrade is `dnf system-upgrade` in place every other release, a few weeks after release day so RPM Fusion's NVIDIA packages can catch up, followed by bumping the variable. Rebuilding is the recovery path.
- Secure Boot is off: the OVMF firmware has no pre-loaded keys, so the locally built NVIDIA module loads without anyone enrolling a signing key at the console.
- Ansible for this VM uses `dnf` and Fedora conventions, separate from the Debian roles.
