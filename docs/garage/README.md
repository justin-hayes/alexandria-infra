# Garage object storage and recovery contract

Status: `obj01` was commissioned on 2026-12-24
([evidence](../evidence/garage/2026-12-24-obj01-commissioning.md)), and its
recovery was proven on 2026-12-25
([evidence](../evidence/garage/2026-12-25-obj01-recovery-drill.md)). Moving
Mouseion's files there was rehearsed the same day
([evidence](../evidence/garage/2026-12-25-mouseion-move-rehearsal.md)), and live
Mouseion moved to `obj01` later that day
([evidence](../evidence/garage/2026-12-25-mouseion-move.md)). Its old
store on dev01 was then removed
([evidence](../evidence/garage/2026-12-25-old-garage-removal.md)).

The decisions are in [ADR 0007](../adr/0007-garage-on-obj01.md). These
procedures will satisfy `OBJ-01` through `OBJ-12` of the
[platform specification](../spec/k3s-platform.md).

## Contents

- `provisioning.md`: VM, data disk, Garage, TLS, app buckets, keys, and expiry.
- `backup-and-recovery.md`: snapshots, retention, weekly check, health check,
  restore, and recovery exercises.
- `operations.md`: Garage upgrades, certificate renewal, key rotation, and
  failure actions.

## Scope

`obj01` runs one Garage server and its backup, TLS, and monitoring tools, and
nothing else. It shares the Proxmox failure domain with every other VM and makes
no high-availability claim (`OBJ-01`). It holds every **App bucket** on a 50 GiB
local data disk, with encrypted snapshots in a repository on Synology. The
objective is verified restoration within eight hours and no more than 15
minutes of lost files (`OBJ-02`).

Mouseion is the first app: one `mouseion` bucket limited to 15 GiB, with no
expiry rule and the default backup retention. Mouseion runs on the cluster, so
the three Nodes are its live clients, by exact address (ADR 0013 §1). dev01
stays an admitted client, for the stopped Compose way back, until the ADR 0013
§5 retirement. Afterwards dev01 is not a client, except while K6's test restore
or a TLS check admits it under
[K6's guard](backup-and-recovery.md#test-restore), which removes the admission
also after a failure and confirms that port 443 is closed again.

## Ownership

Each authority owns exactly one surface. Overlap is a hard validation failure.

| Authority | Owns | Must not own |
| --- | --- | --- |
| OpenTofu (`alexandria-infra`) | `obj01`, its deletion protection, and its 50 GiB data disk | Anything inside the guest |
| Ansible (`alexandria-infra`) | Filesystem, Garage, nginx and TLS termination, server certificate, app buckets and keys, backups, host firewall, checks | The virtual disk, or secret values |
| Bitwarden Secrets Manager | App key IDs and secrets, in each app's own project | The CA key, server key, restic password, or Healthchecks.io ping URL |
| Ansible Vault | CA key, server key, restic password, Healthchecks.io ping URL | App keys |
| Synology | The dedicated backup share, 100 GiB quota, and the object storage backup repository | Live Garage data or the backup keys |
| Client environment | Its mapping of `s3.infra.justinhayes.me`, its copy of the public CA, and its connection settings | Garage configuration or keys |

## Topology

Clients of the `mouseion` bucket by exact address. Pod traffic leaves the
cluster with the Node's address, so the Nodes are the clients (ADR 0013 §1).

```text
node01 192.168.0.10 (Node, live Mouseion)
node02 192.168.0.11 (Node, live Mouseion)
node03 192.168.0.12 (Node, live Mouseion)
dev01 192.168.0.100 (stopped Compose way back, until ADR 0013 §5)
   |  https://s3.infra.justinhayes.me:443, verified TLS
   v
obj01 192.168.0.16
   |  nginx 192.168.0.16:443 -> Garage 127.0.0.1:3900
   |-- /srv/garage        50 GiB local-lvm data disk (metadata, data, mirror)
   `-- /srv/garage-backup Synology NFS share, 100 GiB quota (encrypted restic snapshots)
```

## Requirement traceability

| Requirement | Procedure |
| --- | --- |
| `OBJ-01` single non-HA Garage server on `obj01` | [G1](provisioning.md#g1-create-the-vm) |
| `OBJ-02` verified restore within eight hours and 15 minutes of lost files | [K4](backup-and-recovery.md#k4-restore), [K5](backup-and-recovery.md#k5-recovery-exercises) |
| `OBJ-03` VM ownership, deletion protection, and guarded data disk | [G1](provisioning.md#g1-create-the-vm), [G2](provisioning.md#g2-prepare-the-data-disk) |
| `OBJ-04` pinned Garage version, replication factor 1, and flushed writes | [G3](provisioning.md#g3-install-garage) |
| `OBJ-05` verified TLS name and exact client addresses | [G4](provisioning.md#g4-tls), [G5](provisioning.md#g5-client-admission) |
| `OBJ-06` one bucket, key, and size limit per app, with Bitwarden as key authority | [G6](provisioning.md#g6-app-buckets-and-keys), [key rotation](operations.md#key-rotation) |
| `OBJ-07` optional per-app expiry that the app's key cannot change | [G7](provisioning.md#g7-expire-files-by-age) |
| `OBJ-08` encrypted snapshots of every bucket every 15 minutes | [K1](backup-and-recovery.md#k1-backups) |
| `OBJ-09` per-app retention and weekly read-back of all backup data | [K2](backup-and-recovery.md#k2-retention-and-weekly-check) |
| `OBJ-10` restore to a scratch bucket first, using the two-snapshot rule | [K4](backup-and-recovery.md#k4-restore) |
| `OBJ-11` one five-minute health check covering every signal | [K3](backup-and-recovery.md#k3-five-minute-health-check) |
| `OBJ-12` recovery proven before any app moves, then exercised regularly | [K4](backup-and-recovery.md#k4-restore), [K5](backup-and-recovery.md#k5-recovery-exercises) |

## Rules for every procedure

- No password, private key, app key, or backup credential appears in Git,
  Ansible output, or OpenTofu state.
- Retain sanitized evidence of each result under `docs/evidence/`.
- Live Garage data never uses NFS; only encrypted backups leave `obj01`.
- When the state of a disk, bucket, or repository is ambiguous, stop. Rebuild
  and restore instead of repairing in place (`LIFE-06`).
