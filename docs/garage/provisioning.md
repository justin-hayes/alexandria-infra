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

## G2: prepare the data disk

The data disk is ext4, labelled `garage`, mounted at `/srv/garage` by UUID with
`defaults,nodev,nosuid,nofail` (`OBJ-03`). It is not encrypted (ADR 0007 §1,
ADR 0004 §6).

Ansible formats the disk only when all of these hold: it is the `scsi1` device,
it is exactly 50 GiB, `wipefs` finds no signature, and it is not mounted. If it
already carries the `garage` label, Ansible mounts it and never formats it.
Anything else is a hard stop.

The guard `/usr/local/sbin/alexandria-garage-disk-check` verifies the mount,
filesystem, device, label, and UUID. Garage's systemd drop-in requires the
mount, waits for the network, and runs the guard as root before starting, so a
missing disk keeps Garage stopped instead of letting it create an empty store.

## G3: install Garage

`ansible/playbooks/object-store.yml` installs pinned Garage v2.6.0 from the
upstream static binary, verifies its SHA-256, runs it as the `garage` system
user under `garage.service` with `garage server --single-node`, and creates the
single-node layout (`OBJ-04`). Run it from the control machine:

```bash
cd ansible
ansible-playbook playbooks/object-store.yml --limit 192.168.0.16
```

`/etc/garage.toml` sets metadata in `/srv/garage/meta`, data in
`/srv/garage/data`, SQLite metadata, replication factor 1, metadata and data
flushing on, a six-hour metadata snapshot interval, region `garage`, S3 on
`127.0.0.1:3900`, and RPC on `127.0.0.1:3901`. No admin HTTP API is enabled.
The RPC secret is generated once on `obj01` and readable only by `garage` and
root. The unit requires the data disk mount, waits for the network, and runs
`/usr/local/sbin/alexandria-garage-disk-check` as root before starting.

Expected observation: `systemctl is-active garage.service` is `active`,
`garage health` exits 0, and a second run of the playbook reports `changed=0`.
No Garage port answers from another host.

Hard stops: a checksum mismatch, an absent or unrecognized data disk, or a
failed guard. Do not start Garage against a different disk. If the checksum does
not match, stop and verify the release before retrying.

Upgrading is in [operations.md](operations.md#upgrading-garage).
