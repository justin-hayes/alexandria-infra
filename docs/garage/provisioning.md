# Garage provisioning procedures

Run everything from the trusted control machine.

## G1: create the VM

Prerequisites:

- Proxmox has at least 2 GiB of RAM and 82 GiB of `local-lvm` space to spare,
  bringing assigned VM memory from 56 to 58 of 62 GiB.
- `192.168.0.16` is unused and outside the router's DHCP range.

Hard stop: any item is false. Do not create the VM first and resolve it later.

OpenTofu owns `obj01` (`OBJ-01`, ADR 0007 §1): the **Object store VM**
(`obj01`) with 1 vCPU, 2 GiB RAM, a 32 GiB system disk on `scsi0`, a 50 GiB
`local-lvm` data disk on `scsi1`, `192.168.0.16/24`, start on boot, and the
provider's `protection = true`, which makes Proxmox refuse to remove the VM or
its disks. The VM module needs no change: the bpg/proxmox provider defaults
`on_boot = true`, so start on boot is satisfied without a setting in the module.
Its guarded data disk comes in G2.

Expected observation: `tofu plan` adds only `obj01` and changes no other VM.

Hard stop: the plan replaces, changes, or destroys any existing VM.

Then apply the Standalone VM baseline to it:

```bash
cd ansible
ansible-playbook playbooks/site.yml --limit 192.168.0.16
```
