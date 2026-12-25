# Recovery share snapshots

Snapshots of `192.168.0.189:/volume1/alexandria-recovery` for `LIFE-08`, set up
on 2026-12-25. The procedure is in `docs/platform/recovery-bundle.md`.

## Confirmed by the operator in DSM

These are not visible over NFS and were not checked from dev01.

| Item | Value |
| --- | --- |
| Tool | Synology Snapshot Replication |
| Schedule | Daily at 03:00 (NAS local time) |
| Retention | All snapshots for 30 days |
| Immutable | 7 days |
| First snapshot | Taken manually; reported before 2026-12-25T18:15:07Z, exact time not recorded |

## Observed from dev01 at 2026-12-25T18:15:07Z

The share was mounted at `/srv/alexandria-recovery` and held:

- `alexandria-recovery-20261225T151731Z.tar.gz.gpg`
- `alexandria-recovery-monthly-202612.tar.gz.gpg`

## Not yet proven

- The first scheduled snapshot, due at the next 03:00 run.
- Restoring a bundle from a snapshot.
