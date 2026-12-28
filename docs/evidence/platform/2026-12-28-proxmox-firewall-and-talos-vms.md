# Proxmox firewall and the stopped Talos VMs

Live evidence for [#277](https://github.com/justin-hayes/alexandria-infra/issues/277)
(ADR 0010 §4, `LIFE-08`). All times are UTC, on 2026-12-28. Run from
`alexandria-infra` at `5d9989d1`, with OpenTofu 1.13.13 and Proxmox VE 9.2.10.

## Firewall

Before the change, `local-lvm` had 547 GiB free and `local` accepted Import. The
host and the VMs had no firewall rules, and no running VM had the firewall on its
network card.

Three options were set, in this order:

1. Host: `nf_conntrack_allow_invalid: 1`. The ticket did not plan this one.
2. Datacenter: input policy `ACCEPT`.
3. Datacenter: firewall on.

The first is needed because the datacenter firewall also passes the bridged
traffic of VMs without a firewall through connection tracking. A trace on the
Nodes showed that a Pod reaches another Node's own address outside the tunnel,
and the Nodes' routes send the replies back inside it. Proxmox sees one
direction only, and by default drops what it then considers `INVALID`. That the
default would break this traffic was concluded from the trace and the Proxmox
source, not tried.

Afterwards `pve-firewall status` reported `enabled/running`, and
`iptables -S PVEFW-FORWARD` listed no rule that drops `INVALID`.

`pvesh` 9.2.10 cannot open the datacenter firewall options
([Proxmox bug 7942](https://bugzilla.proxmox.com/show_bug.cgi?id=7942)), so
options 2 and 3 were set in the web interface.

## OpenTofu

The plan had 10 to add, 0 to change and 0 to destroy: the image, three VMs, and
their firewall options and rules. The apply did exactly that. A second plan
showed no changes.

`talos-node01` to `talos-node03` are stopped, with start at boot off, 64 GiB
disks, the firewall on for the VM and its network card, and input policy `DROP`.
The filtering itself is untested, because the VMs must stay off until #63.

## Checks

| Check | 11:13 before | 11:18 firewall on | 11:20 VMs created |
| --- | --- | --- | --- |
| Proxmox web interface and SSH | answers | answers | answers |
| `db01` on 5432, `obj01` on 443 | answers | answers | answers |
| Kubernetes API, three Nodes Ready | yes | yes | yes |
| Mouseion | answers | answers | answers |
| Pod to the kubelet port of every Node | answers | answers | answers |
| `BootstrapReady` | not run | granted | not run |
| `PlatformReady` | granted (11:10) | granted | granted |

## Recovery bundle

Made after the apply with `scripts/recovery_bundle.py create`, on the mounted
recovery share: `alexandria-recovery-20261228T115015Z.tar.gz.gpg`. `verify`
passed with 10 files. The monthly copy for 2026-12 already existed and was kept.
