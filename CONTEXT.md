# Alexandria Infra

Infrastructure-as-code definitions for the homelab: a Proxmox server and a Synology NAS. This repo defines how VMs are created and how a Kubernetes cluster on Talos Linux is bootstrapped on them.

## Language

**Node**:
A VM that runs Talos Linux and belongs to the Kubernetes cluster. All nodes share one configuration (4 cores / 8 GiB RAM / 64 GiB disk) and a static IP from the cluster range (`192.168.0.10`–`.12`).
_Avoid_: machine, host

**Master**:
The Node running the Kubernetes control plane (single control plane, etcd). One per cluster. The Master may also run workloads; **Worker** refers specifically to Nodes without the control plane.
_Avoid_: control plane (reserve for the concept), server

**Worker**:
A Node that runs no control plane. Two per cluster.

**Standalone VM**:
A VM managed independently from the Kubernetes cluster. Standalone VMs are cloned from the Template and configured over SSH, and do not join the cluster. Not a Node.
_Examples_: `db01`, `obj01`
_Avoid_: node, host, server

**Database VM**:
The **Standalone VM** `db01`, which runs the shared PostgreSQL server and nothing else. It holds every **App database**.
_Avoid_: database server, Postgres host

**App database**:
One app's database on the **Database VM**, owned by a login that can reach no other app's database. Development and test databases are not App databases.
_Avoid_: tenant, instance

**Object store VM**:
The **Standalone VM** `obj01`, which runs the shared Garage object store and nothing else. It holds every **App bucket**.
_Avoid_: storage server, S3 host, Garage host

**App bucket**:
One app's bucket on the **Object store VM**, reachable only with that app's key.
_Avoid_: tenant bucket, S3 bucket, bucket store

**Template**:
The default Proxmox VM template (`debian-13-cloud`, VMID 9000) used for the Standalone VMs. Cloud-init wired, Debian 13 (trixie). Nodes are not cloned from it: they start from the Talos image.
_Avoid_: base image, golden image

**Cloud-init**:
The mechanism Proxmox uses to seed a cloned VM with hostname, SSH keys, and network config at first boot.

**Datastore**:
`local-lvm` on the Proxmox host — the thin-pool storage where VM disks and cloud-init drives live.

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

**MouseionReady**:
A pass/fail verdict that Mouseion is deployed on the Reconciled platform with lifecycle active and serving through the Gateway.

**Workload**:
An application deployed onto the Reconciled platform as one independently admitted, operated, and decommissioned unit.

**Workload namespace**:
The dedicated Kubernetes namespace that forms one Workload's tenancy and lifecycle boundary. Platform-owned guardrails define the boundary; the Workload owns only its admitted application resources inside it.

**Workload admission**:
The staged process that grants a Workload bounded platform authority, validates it under live conditions, and either accepts it for operation or withdraws that authority. Admission is reversible and does not transfer ownership of platform guardrails to the Workload.

**Break-glass access**:
Exceptional direct mutation authority used only to recover or diagnose the platform when its normal declarative control path is insufficient. Normal Workload changes flow through the Desired-state repository.
