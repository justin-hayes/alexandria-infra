# Deferred PostgreSQL deployment and recovery contract

Status: implementation-ready procedures. **Nothing in this directory has been
applied.** No disk, package, process, database, role, backup repository, or live
in-cluster binding exists yet (`DATA-12`).

These procedures satisfy `DATA-01` through `DATA-12` and `READY-06` of the
[k3s platform specification](../spec/k3s-platform.md). They specify the single
primary PostgreSQL 17 service on `services01` that the platform will admit
without deploying. A dry review can trace every procedure back to a requirement
through the table below.

## Contents

- [provisioning.md](provisioning.md) — storage, LUKS2, PostgreSQL, TLS, roles,
  Bitwarden reconciliation, network boundary, EndpointSlice contract.
- [backup-and-recovery.md](backup-and-recovery.md) — pgBackRest geometry,
  retention, monitoring, PITR, isolated restore, EndpointSlice cutover, RPO/RTO
  exercises.
- [operations.md](operations.md) — monitoring and capacity, certificate and
  password rotation, minor and major upgrades, and failure procedures.

## Scope

`services01` runs one directly managed PostgreSQL 17 primary. It shares the
Proxmox failure domain and makes no high-availability claim (`DATA-01`). The
service objective is verified restoration within eight hours and no more than 15
minutes of committed-data loss for up to 20 GiB of live data, while Synology and
the required hosted authorities remain available (`DATA-02`).

## Non-goals

This effort does not provision the disk, Synology export, PostgreSQL process,
database, role, or backup repository. It does not deploy Mouseion and does not
bind a live workload to the database. Those actions belong to a later approved
change and are gated by the procedures here.

## Ownership

Each authority owns exactly one surface. No two authorities own the same
resource; overlap is a hard validation failure.

| Authority | Owns | Must not own |
| --- | --- | --- |
| OpenTofu (`alexandria-infra`) | The separate destroy-protected 50 GiB `local-lvm` disk attached to `services01` | LUKS2, filesystems, PostgreSQL, pgBackRest, TLS, firewall, checks, or any cluster resource |
| Ansible (`alexandria-infra`) | Guarded LUKS2 initialization, filesystem, PostgreSQL 17, the private CA and one-year server certificate, roles, pgBackRest, host firewall, checks, and recovery | The virtual disk device, the Bitwarden password value, or the in-cluster Service and EndpointSlice |
| Reconciled platform (`alexandria-platform`) | The selectorless `postgres` Service, its EndpointSlice, the cluster network policy that permits Mouseion egress, and delivery of the public CA to the `mouseion` namespace | PostgreSQL configuration, roles, the database password value, or the private CA key |
| Bitwarden Secrets Manager | The authoritative database password value in the `mouseion` project | The private CA, server key, backup repository key, or any Bootstrap credential |
| Synology | The dedicated 300 GiB encrypted pgBackRest NFS export | Live `PGDATA`, the backup repository cipher key, or a second password authority |
| Operator | Invoking every procedure here from the trusted control machine and retaining sanitized evidence | Any divergent live mutation outside the procedures |

## Topology

```text
trusted control machine  --(Ansible over SSH)-->  services01 192.168.0.14
                                                   |
                          LUKS2 50 GiB local-lvm ---+-- /srv/pgdata (PGDATA, never NFS)
                          Synology NFS 300 GiB -----+-- /srv/pgbackrest (pgBackRest repo)
                                                   |
node01 .10 / node02 .11 / node03 .12 --TCP 5432----+  postgres.mouseion.svc.cluster.local
                                                       |
                                      mouseion web --+  EndpointSlice -> 192.168.0.14:5432
```

## Requirement traceability

| Requirement | Procedure | Owner | Retained evidence |
| --- | --- | --- | --- |
| `DATA-01` single non-HA primary | [Topology](#topology); [provisioning P0](provisioning.md#p0-prerequisites) | Ansible | Ansible summary with `pg_lsclusters` and VM identity |
| `DATA-02` 8 h RTO / 15 min RPO | [backup-and-recovery B5](backup-and-recovery.md#b5-rpo-and-rto-exercises) | Operator | Timestamped exercise report |
| `DATA-03` disk, LUKS2, guarded init | [provisioning P1](provisioning.md#p1-provision-the-opentofu-disk) / [P2](provisioning.md#p2-guarded-luks2-initialization) | OpenTofu / Ansible | `tofu plan`, `luksDump`, `blkid`, checksum canary |
| `DATA-04` listen, TLS, SCRAM, connectivity | [provisioning P4](provisioning.md#p4-pki) / [P5](provisioning.md#p5-server-configuration) / [P8](provisioning.md#p8-network-boundary) | Ansible | `pg_hba.conf`, `SHOW ssl`, scanner result, firewall dump |
| `DATA-05` stable in-cluster endpoint | [provisioning P9](provisioning.md#p9-endpointslice-contract) | Platform | Rendered Service and EndpointSlice |
| `DATA-06` private CA and one-year certificate | [provisioning P4](provisioning.md#p4-pki); [operations certificate](operations.md#certificate-rotation) | Ansible | `openssl x509` SAN and `notAfter` |
| `DATA-07` least-privilege role | [provisioning P6](provisioning.md#p6-roles-and-migrations) | Ansible | `\du`, ownership, `CONNECTION LIMIT` output |
| `DATA-08` Bitwarden password authority | [provisioning P7](provisioning.md#p7-bitwarden-reconciliation); [operations password](operations.md#password-rotation) | Bitwarden / Ansible | Redacted apply output and login test |
| `DATA-09` encrypted pgBackRest backups | [backup-and-recovery B1](backup-and-recovery.md#b1-pgbackrest-geometry-and-retention) | Ansible | `pgbackrest info` and retention listing |
| `DATA-10` isolated restore and cutover | [backup-and-recovery B4](backup-and-recovery.md#b4-isolated-restore-and-pitr) | Operator | Restore log, validation rows, cutover diff |
| `DATA-11` checks and capacity | [backup-and-recovery B3](backup-and-recovery.md#b3-five-minute-checks) | Ansible | Healthchecks.io history and check log |
| `DATA-12` no deployment by this effort | [Scope](#scope) and every hard stop | Operator | Absence check: no cluster, disk, or export change |
| `READY-06` onboarding prerequisites | [Onboarding checklist](#mouseiononboardingready-postgresql-checklist) | Operator | The completed checklist below |

## MouseionOnboardingReady PostgreSQL checklist

`MouseionOnboardingReady` is a pass/fail verdict (`READY-06`, `READY-07`). The
PostgreSQL portion of it, once the platform reaches `PlatformReady`, is:

- [ ] `PlatformReady` is recorded by the platform verifier; this directory does
      not produce that verdict.
- [ ] The Mouseion boundary is admitted with no Mouseion Application
      (`WORKLOAD-03`).
- [ ] Exact release metadata is present: chart version and both image digests
      (`GITOPS-05`).
- [ ] Values and secret references resolve: the `ExternalSecret` maps the
      Bitwarden password into `mouseion`, and the public CA is delivered as the
      client `sslrootcert` input (`DATA-08`, `SECRET-05`).
- [ ] The PostgreSQL endpoint binding exists: the selectorless `postgres`
      Service and its single-address EndpointSlice target `192.168.0.14:5432`
      (`DATA-05`).
- [ ] Public trust is bound: only the public CA is committed, and the server SAN
      matches `postgres.mouseion.svc.cluster.local` for `sslmode=verify-full`
      (`DATA-06`).
- [ ] Policy is declared: Cilium permits Mouseion egress to `192.168.0.14:5432`
      only (`DATA-04`, `WORKLOAD-09`).
- [ ] Exposure is declared: no public application exposure and no live database
      binding beyond the admitted declaration (`DATA-12`).
- [ ] These procedures are implementation-ready and traced to `DATA-01` through
      `DATA-12`.

## Hard stops and evidence

Every procedure below ends with the same three obligations, per `LIFE-11`:

- **Prerequisites** it assumes are already true.
- **Hard stops** that forbid continuing on a failed observation.
- **Retained evidence**: sanitized results written alongside the change, never
  secret values, private keys, or raw logs. Reviewed reports follow `LIFE-04`.

The cross-cutting hard stops are:

- No live secret, private key, CA private key, or backup cipher key appears in
  Git, this directory, Ansible output, or OpenTofu state.
- No procedure adopts a resource another authority owns. Ownership overlap
  fails the change.
- Live `PGDATA` never uses NFS.
- An ambiguous datastore or datapath state triggers rebuild, not improvised
  repair (`LIFE-06`).
