# Alexandria Infra

Infrastructure-as-code definitions for the homelab: a Proxmox server and a Synology NAS. This repo defines how VMs are created and how a k3s cluster is bootstrapped on them.

## Language

**Node**:
A VM that belongs to the k3s cluster. All nodes share one configuration (4 cores / 8 GB RAM / 32 GB disk) and a static IP from the cluster range (`192.168.0.10`–`.12`).
_Avoid_: machine, host

**Master**:
The node running the k3s server (single control plane, embedded SQLite). One per cluster.
_Avoid_: control plane (reserve for the concept), server

**Worker**:
A node running the k3s agent. Two per cluster.

**Standalone VM**:
A VM managed independently from the k3s cluster. Standalone VMs use the same Template but do not join the k3s inventory or cluster. Not a Node.
_Examples_: `ci01`, `services01`
_Avoid_: node, host, server

**Self-hosted runner**:
An application registered with GitHub Actions to execute jobs on a VM or other machine.
_Avoid_: private runner, agent, worker

**Template**:
The default Proxmox VM template (`debian-13-cloud`, VMID 9000) used for VMs in this repo. Cloud-init wired, Debian 13 (trixie).
_Avoid_: base image, golden image

**Cloud-init**:
The mechanism Proxmox uses to seed a cloned VM with hostname, SSH keys, and network config at first boot.

**Datastore**:
`local-lvm` on the Proxmox host — the thin-pool storage where VM disks and cloud-init drives live.
