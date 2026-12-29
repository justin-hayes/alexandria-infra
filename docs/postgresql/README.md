# PostgreSQL deployment and recovery contract

Status: `db01` was commissioned on 2026-12-23
([evidence](../evidence/postgresql/2026-12-23-db01-commissioning.md)). A scratch
restore and a one-app recovery passed the same day
([evidence](../evidence/postgresql/2026-12-23-db01-recovery-drill.md)).

The decisions are in [ADR 0004](../adr/0004-shared-postgresql-on-db01.md). These
procedures satisfy `DATA-01` through `DATA-12` and `READY-06` of the
[platform specification](../spec/k3s-platform.md).

## Contents

- [provisioning.md](provisioning.md): VM, data disk, PostgreSQL, TLS, roles,
  passwords, and client admission.
- [backup-and-recovery.md](backup-and-recovery.md): pgBackRest, weekly dumps,
  checks, restore, and recovery exercises.
- [operations.md](operations.md): capacity, rotation, upgrades, and failures.

## Scope

`db01` runs one PostgreSQL 19 primary shared by several apps, and nothing else.
It shares the Proxmox failure domain and makes no high-availability claim
(`DATA-01`). The objective is verified restoration within eight hours and no more
than 15 minutes of committed-data loss for up to 20 GiB of live data, while
Synology and the required hosted authorities remain available (`DATA-02`).

Mouseion runs on the cluster, so the three Nodes are the live clients of the
`mouseion` login (`DATA-04`, ADR 0013 §1). dev01 keeps its `mouseion` login
until the ADR 0013 §5 retirement of its stopped Compose deployment, and keeps
the read-only login afterwards. Garage and development or test databases are out
of scope.

Mouseion's database holds only references to its book files and covers. The files
live on `obj01`, which has its own backups: see [`docs/garage/`](../garage/README.md).
To restore both together, follow
[K6](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together).

## Ownership

Each authority owns exactly one surface. Overlap is a hard validation failure.

| Authority | Owns | Must not own |
| --- | --- | --- |
| OpenTofu (`alexandria-infra`) | `db01`, its deletion protection, and its 50 GiB data disk | Anything inside the guest |
| Ansible (`alexandria-infra`) | Filesystem, PostgreSQL 19, private CA and server certificate, roles, pgBackRest, host firewall, checks | The virtual disk, or password values |
| Bitwarden Secrets Manager | Database passwords, in each app's own project | The CA key, server key, or backup keys |
| Ansible Vault | CA key, server key, backup keys, Healthchecks.io ping URL | Database passwords |
| Synology | The dedicated backup share, 100 GiB quota | Live `PGDATA` or the backup keys |
| Client environment | Its mapping of `postgres.infra.justinhayes.me`, its copy of the public CA, and its connection settings | PostgreSQL configuration or roles |

## Topology

```text
dev01 192.168.0.100 (stopped Compose way back; mouseion login until ADR 0013 §5)
node01 192.168.0.10, node02 192.168.0.11, node03 192.168.0.12 (live Mouseion)
   |  postgres.infra.justinhayes.me:5432, sslmode=verify-full
   v
db01 192.168.0.15
   |-- /srv/pgdata      50 GiB local-lvm data disk (PGDATA, never NFS)
   `-- /srv/pgbackrest  Synology NFS share, 100 GiB quota (encrypted backups)
```

Admission is by exact address. The Nodes are clients of the `mouseion` login
only; Pod traffic leaves with the Node's address, which is why the Node
addresses are admitted. dev01's `mouseion` login is admitted until its Compose
deployment is retired, and dev01 keeps the read-only login (`DATA-04`,
ADR 0013 §1, §5). After the retirement, dev01 has only the read-only login.

## Requirement traceability

| Requirement | Procedure |
| --- | --- |
| `DATA-01` single non-HA primary | [P1](provisioning.md#p1-create-the-vm), [P3](provisioning.md#p3-install-postgresql-19) |
| `DATA-02` recovery objective | [B5](backup-and-recovery.md#b5-recovery-exercises) |
| `DATA-03` VM, disk, guarded init | [P1](provisioning.md#p1-create-the-vm), [P2](provisioning.md#p2-prepare-the-data-disk) |
| `DATA-04` listen, TLS, SCRAM, admission | [P5](provisioning.md#p5-server-configuration), [P8](provisioning.md#p8-client-admission) |
| `DATA-05` stable name | [P8](provisioning.md#p8-client-admission) |
| `DATA-06` private CA and certificate | [P4](provisioning.md#p4-pki), [certificate rotation](operations.md#certificate-rotation) |
| `DATA-07` least-privilege logins | [P6](provisioning.md#p6-app-databases-and-logins) |
| `DATA-08` password authority | [P7](provisioning.md#p7-passwords), [password rotation](operations.md#password-rotation) |
| `DATA-09` encrypted backups | [B1](backup-and-recovery.md#b1-pgbackrest), [B2](backup-and-recovery.md#b2-weekly-logical-dumps) |
| `DATA-10` scratch restore | [B4](backup-and-recovery.md#b4-restore) |
| `DATA-11` checks and capacity | [B3](backup-and-recovery.md#b3-five-minute-checks) |
| `DATA-12` separate deployment | [Scope](#scope) |
| `READY-06` onboarding prerequisites | [Onboarding checklist](#mouseiononboardingready-postgresql-checklist) |

## MouseionOnboardingReady PostgreSQL checklist

The PostgreSQL part of `READY-06`, for moving Mouseion onto the cluster:

- [ ] The Nodes are admitted to the `mouseion` database as the `mouseion`
      login, from their exact addresses, and not as the read-only login
      (`DATA-04`).
- [ ] The platform maps `postgres.infra.justinhayes.me` inside the cluster
      (`DATA-05`).
- [ ] The public CA and the Bitwarden password reach the `mouseion` namespace
      (`DATA-06`, `DATA-08`).
- [ ] Cluster policy permits only Mouseion's egress to `192.168.0.15:5432`.

## Rules for every procedure

- No password, private key, or backup key appears in Git, Ansible output, or
  OpenTofu state.
- Retain sanitized evidence of each result under `docs/evidence/`.
- Live `PGDATA` never uses NFS.
- When the state of a disk or cluster is ambiguous, stop. Rebuild and restore
  instead of repairing in place (`LIFE-06`).
