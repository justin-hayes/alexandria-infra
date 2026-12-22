# Alexandria Infra

Infrastructure-as-code definitions for the homelab: a Proxmox server and a Synology NAS. This repo defines how VMs are created and how a k3s cluster is bootstrapped on them.

## Language

**Node**:
A VM that belongs to the k3s cluster. All nodes share one configuration (4 cores / 8 GB RAM / 32 GB disk) and a static IP from the cluster range (`192.168.0.10`–`.12`).
_Avoid_: machine, host

**Master**:
The node running the k3s server (single control plane, embedded SQLite). One per cluster. The Master may also run workloads; **Worker** refers specifically to Nodes running the k3s agent.
_Avoid_: control plane (reserve for the concept), server

**Worker**:
A node running the k3s agent. Two per cluster.

**Standalone VM**:
A VM managed independently from the k3s cluster. Standalone VMs are usually cloned from the Template, and none join the k3s inventory or cluster. Not a Node.
_Examples_: `ci01`, `services01`, `db01`
_Avoid_: node, host, server

**Database VM**:
The **Standalone VM** `db01`, which runs the shared PostgreSQL server and nothing else. It holds every **App database**.
_Avoid_: database server, Postgres host

**App database**:
One app's database on the **Database VM**, owned by a login that can reach no other app's database. Development and test databases are not App databases.
_Avoid_: tenant, instance

**Workstation VM**:
A Standalone VM that exclusively owns a passed-through GPU and is used interactively over a game-streaming protocol, for both gaming and GPU-accelerated desktop work. Not a Node.
_Avoid_: gaming VM, streaming machine, remote desktop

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

**Image store**:
`local` on the Proxmox host — the file-based storage where pinned guest images are staged for import into a VM. It never holds VM disks.
_Avoid_: ISO storage, template storage

**Bootstrap substrate**:
The minimum infrastructure capabilities required before in-cluster reconciliation can operate. Its recovery authority remains outside the cluster so it can be restored when cluster applications are unavailable.

**Reconciled platform**:
Cluster resources managed by in-cluster declarative reconciliation after the Bootstrap substrate passes its handoff checks.

**Desired-state repository**:
The Git repository that declares the Reconciled platform. Its live revision is the source Argo CD continuously compares with cluster state; Bootstrap substrate resources remain outside its authority.

**Tailnet exposure**:
Network reachability restricted by Tailscale policy to authorized tailnet principals. It provides network authorization, not application identity or application-level authorization.

**BootstrapReady**:
A pass/fail verdict that the Bootstrap substrate can safely hand control to the Reconciled platform.

**PlatformReady**:
A pass/fail verdict that the complete Reconciled platform is healthy and its declared access, security, and recovery boundaries have passed validation.

**MouseionOnboardingReady**:
A pass/fail verdict that the PlatformReady environment and its declared workload contracts are sufficient to begin deploying Mouseion to the cluster. It does not mean that Mouseion already runs there.

**Workload**:
An application deployed onto the Reconciled platform as one independently admitted, operated, and decommissioned unit.

**Workload namespace**:
The dedicated Kubernetes namespace that forms one Workload's tenancy and lifecycle boundary. Platform-owned guardrails define the boundary; the Workload owns only its admitted application resources inside it.

**Workload admission**:
The staged process that grants a Workload bounded platform authority, validates it under live conditions, and either accepts it for operation or withdraws that authority. Admission is reversible and does not transfer ownership of platform guardrails to the Workload.

**Break-glass access**:
Exceptional direct mutation authority used only to recover or diagnose the platform when its normal declarative control path is insufficient. Normal Workload changes flow through the Desired-state repository.
