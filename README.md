# alexandria-infra

## Introduction

Alexandria is a homelab on one Proxmox server and a Synology NAS. It runs a
three-Node Kubernetes cluster on Talos Linux, a shared PostgreSQL Database VM
(`db01`), a Garage Object store VM (`obj01`), and Mouseion. The infrastructure is defined in code
with OpenTofu and Ansible so the Bootstrap substrate and Standalone VMs can be
rebuilt from Git and backups.

## Architecture

```mermaid
flowchart TB
  subgraph Proxmox["Proxmox server"]
    subgraph Cluster["Talos cluster: one Master and two Workers"]
      node01["node01 (Master)"]
      node02["node02 (Worker)"]
      node03["node03 (Worker)"]
      ArgoCD["Argo CD"]
      Bootstrap["Bootstrap substrate: Talos, Kubernetes, Cilium, Gateway API, Argo CD"]
      Reconciled["Reconciled platform"]
    end
    db01["db01: Database VM, PostgreSQL 19"]
    obj01["obj01: Object store VM, Garage"]
  end

  Workstation["workstation01: Workstation (physical machine, sleeps when idle)"]
  Synology["Synology NAS: backups and recovery bundles"]
  Bitwarden["Bitwarden Secrets Manager: runtime secrets"]
  PlatformRepo["alexandria-platform Desired-state repository"]
  dev01["dev01: trusted control machine"]
  Mouseion["Mouseion on the cluster"]

  dev01 -->|"Ansible over SSH"| Workstation
  PlatformRepo -->|"desired state"| ArgoCD
  ArgoCD -->|"reconciles"| Reconciled
  Bootstrap -->|"installs and configures"| ArgoCD
  ArgoCD -->|"reconciles"| Mouseion
  Mouseion -->|"App database"| db01
  Mouseion -->|"App bucket"| obj01
  db01 -->|"encrypted backups"| Synology
  obj01 -->|"encrypted backups"| Synology
  Bitwarden -.->|"runtime secrets"| Reconciled
  Bitwarden -.->|"runtime secrets"| Mouseion
```

This repository owns the Bootstrap substrate, the Standalone VMs `db01` and
`obj01`, and the physical Workstation `workstation01`, which `dev01` manages over
SSH and which is neither a Node nor a Standalone VM. `alexandria-platform`, the
Desired-state repository, owns the Reconciled platform that Argo CD reconciles.

## Highlights

- Recovery drills: [PostgreSQL on db01](docs/evidence/postgresql/2026-12-23-db01-recovery-drill.md)
  and [Garage on obj01](docs/evidence/garage/2026-12-25-obj01-recovery-drill.md),
  with their procedures in [PostgreSQL backup and recovery](docs/postgresql/backup-and-recovery.md)
  and [Garage backup and recovery](docs/garage/backup-and-recovery.md).
- [Rebuild from empty Nodes](docs/platform/rebuild-from-empty-nodes.md).
- [Platform readiness command](docs/validation/README.md#platform-readiness-command)
  (`scripts/verify_platform.py`).
- [Credential-free pull-request validation](docs/validation/README.md).
- [Decision records](docs/adr/).

## Status

Working now:

- The three-Node cluster's Bootstrap substrate is Talos Linux, Kubernetes,
  Cilium, Gateway API CRDs, and Argo CD. `BootstrapReady` is granted on Talos;
  the [dated report](docs/evidence/platform/20261228T145243Z-BootstrapReady.md)
  records the switch from the [earlier platform](docs/spec/k3s-platform.md).
- The Database VM `db01` runs PostgreSQL 19 with encrypted pgBackRest backups
  to the Synology NAS; its recovery drill passed.
- The Object store VM `obj01` runs Garage with encrypted restic snapshots to
  the Synology NAS; its recovery drill passed.
- Mouseion runs on the cluster against its App database on `db01` and its App
  bucket on `obj01`. Compose on `dev01` is retired; `dev01` keeps only the
  read-only database login (ADR 0013 §5).
- Bitwarden Secrets Manager is the runtime secret authority; see the
  [Bitwarden runtime authority runbook](docs/bitwarden/runtime-authority.md).

In progress:

- Private HTTPS for cluster applications: [#186](https://github.com/justin-hayes/alexandria-infra/issues/186).
- Safe operator access to Argo CD and the cluster: [#187](https://github.com/justin-hayes/alexandria-infra/issues/187).

## Repositories

- [`alexandria-infra`](https://github.com/justin-hayes/alexandria-infra) — this repository; OpenTofu and Ansible for the Bootstrap substrate and Standalone VMs.
- [`alexandria-platform`](https://github.com/justin-hayes/alexandria-platform) — the Desired-state repository for the Reconciled platform.
- [`mouseion`](https://github.com/justin-hayes/mouseion) — Mouseion's application source, images, and Helm chart (AGPL-3.0).

## Finding your way around

- `tofu/` — OpenTofu (bpg/proxmox): three Nodes from the pinned Talos image,
  and Standalone VMs `db01` and `obj01`, cloned from Template `9000` with
  Cloud-init static IPs and sizing.
- `ansible/` — Ansible: Standalone VM baseline, Bootstrap substrate (Talos,
  Gateway API CRDs, Cilium/Hubble, Argo CD), the `db01` and `obj01` playbooks,
  and the Workstation playbooks (`workstation-kickstart.yml`,
  `workstation-wake.yml`, `workstation.yml`, `workstation-check.yml`, and
  `workstation-update.yml`).
- `scripts/` — readiness command, Bitwarden authority wizard, recovery bundle,
  certificate issuance, certificate limit check, repository policy checks and ownership helper, CI
  result check, and validation runner.
- `tests/` — credential-free policy, procedure, and playbook tests.
- `docs/adr/` — accepted decision records.
- `docs/spec/` — infrastructure build runbook and the platform
  implementation specification.
- `docs/platform/` — rebuild, recovery-bundle, credential, and Argo CD operator
  runbooks.
- `docs/platform-repository.md` — the Desired-state repository and its ticket
  index.
- `docs/postgresql/` — PostgreSQL deployment and recovery contract for `db01`.
- `docs/garage/` — Garage object storage contract for `obj01`.
- `docs/workstation/` — [Workstation runbook](docs/workstation/README.md):
  firmware, rebuild, pairing, wake and sleep, update, recovery.
- `docs/bitwarden/` — Bitwarden runtime secret authority runbook.
- `docs/validation/` — pull-request validation procedure, readiness command, and
  ownership policy.
- `docs/evidence/` — recovery drill and validation evidence.
- `docs/research/` — research findings behind the chosen approach.
- `CONTEXT.md` — domain vocabulary.

## Licence

This repository is licensed under the [Apache License 2.0](LICENSE). Report
security problems privately through the [security policy](SECURITY.md).
