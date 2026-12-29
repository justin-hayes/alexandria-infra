# The Workstation is a physical machine that sleeps

**Status: accepted.**

A desktop machine with an RTX 3080 does nothing for the homelab. It is to be used
without a monitor, over the wired network, as a remote desktop and a game
streaming host. It should not be powered on all the time, and its configuration
must be repeatable.

[ADR 0003](0003-fedora-kde-workstation-vm-guest.md) planned a **Workstation** as a
VM on the Proxmox host and was withdrawn. This ADR replaces it as the record for
the Workstation, which is now the physical machine `workstation01`.

The decisions below come from
[#326](https://github.com/justin-hayes/alexandria-infra/issues/326), which installs
the Workstation and proves that it wakes, streams and sleeps reliably.

## Decision

### §1 A physical Workstation, not a Node

The Workstation is a physical machine and never joins the cluster. Talos would
need the whole machine. The readiness command also requires every **Node** to be
`Ready`, so a sleeping Node would fail `BootstrapReady`.

### §2 Fedora, Kickstart and Ansible

The Workstation runs Fedora KDE. Kickstart installs it from the Everything network
installer, and Ansible configures it. Bazzite DX was the alternative: it includes
the driver and whole-image rollback, but it has no Sunshine RPM and fits this
repository's Ansible less well. The cost accepted is that we own mismatches between
the kernel and the NVIDIA driver.

### §3 The boundary

Kickstart does only what Ansible needs to connect. Ansible owns the rest. Logins,
pairings, games and preferences are user state; a rebuild loses them.

### §4 Power

The Workstation suspends when idle and is woken by Wake-on-LAN. No always-on
service may depend on it.

### §5 Trust

The Workstation holds no homelab credentials. The trusted control machine manages
it, never the reverse. Its disk is not encrypted, because it must start with
nobody present.

## Consequences

- ADR 0003 stays withdrawn. Nothing should follow it.
- Because of §1 and §4, the site playbook never contacts the Workstation, so a
  sleeping machine cannot fail work on the cluster or the **Standalone VMs**. Its
  check does not feed `BootstrapReady`, `PlatformReady` or `MouseionReady`.
- An update restarts the Workstation only if an NVIDIA module exists for the newest
  installed kernel, and older kernels are kept to go back to. This limits the cost
  accepted in §2.
- Because of §3, nothing on the Workstation may be the only copy. It has no
  backups.
- Suspend with the NVIDIA driver is not proven yet. If it fails its test, the idle
  action becomes shutdown, and §4 is amended with the reason.
- Because of §5, anyone with physical access to the machine can read its disk.

## Considered Options

Operating system:

- **Fedora KDE, with Kickstart and Ansible**: chosen. Sunshine publishes an RPM for
  it, and it fits this repository's Ansible.
- **Bazzite DX**: rejected, for the reasons in §2. It has no Sunshine RPM and fits
  this repository's Ansible less well.
- **A custom Bazzite image**: rejected. It would combine rollback with version
  control, but adds an image pipeline for one machine.

Place:

- **A physical machine outside the cluster**: chosen. It can sleep without failing
  anything else.
- **Joining the cluster**: rejected, for the reasons in §1.
- **A VM on the Proxmox host**: withdrawn. This was the plan in ADR 0003. It was
  [cancelled on 2026-12-22](https://github.com/justin-hayes/alexandria-infra/issues/84#issuecomment-7944132681)
  in favour of an operating system installed directly on a separate machine.
