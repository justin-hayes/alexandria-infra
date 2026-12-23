# db01 recovery drill, 2026-12-23

Issue: #118. Procedure: [B4 and B5](../../postgresql/backup-and-recovery.md#b4-restore).
Times are UTC. Run from dev01 against the live `db01` and its Synology
repository, at revision `8e86d74`. No app used `db01` yet.

**Verdict: pass** for the scratch restore and the one-app recovery.

| Measure | Result | Objective |
| --- | --- | --- |
| Data loss | 4 min 54 s | 15 minutes |
| Restore to a promoted scratch cluster | 14 s | 8 hours |
| Restore and `pg_amcheck` | 15 s | 8 hours |
| One-app recovery on the live server | 26 s | 8 hours |

Data loss is the time from the last commit (16:52:06) until the WAL segment that
held it was archived (16:57:00), with no forced WAL switch. A failure in that
window would have lost the commit. The times cover commands only, for about 1 GB
of data, not detection, decisions, or rebuilding a VM.

## Steps

| Step | Result |
| --- | --- |
| Load | `mouseion-db-1` dumped while Mouseion ran, restored to `recovery_drill` in 22 s. All 96 tables matched the dump's snapshot: 3,139,088 rows, 1039 MB |
| Backup | Full backup `20261223-165013F`, 16:50:13 to 16:51:59, 160.2 MB in the repository |
| First markers | Both databases, 16:52:00 |
| Target time | `2026-12-23 16:52:03+00` |
| Second markers | Both databases, 16:52:06 |
| Scratch restore | Started 16:57:18. `pg_is_in_recovery()` is false and `archive_mode` is off |
| Scratch markers | Both databases have the first marker and not the second |
| `pg_amcheck` | No errors in 1,859 relations, 135,898 pages |
| Scratch row counts | Match the source, except the unlogged table described below |
| Live repository | The same 3,878 files, sizes, and modification times before and after, including after a forced WAL switch on the scratch cluster |
| One-app recovery | `recovery_drill` has only the first marker; `recovery_other` still has both. Row counts match the scratch cluster |
| Removal | Three drill databases and the scratch cluster removed; `pgbackrest check` and the five-minute check pass |

## Findings

B4 now covers all three:

- `pg_amcheck --install-missing` adds the `amcheck` extension to the scratch
  databases, so a plain `pg_dump` would carry it to the live server. The drill
  used `--exclude-extension=amcheck`.
- PostgreSQL empties unlogged tables during recovery. Mouseion's `river_leader`
  had one row in the source and none after the restore.
- `pg_dump` without `--create` does not copy the database's own privileges. A
  recovered App database needs `database.yml` run again to restore them. The
  drill database had no such privileges, so this step was not exercised.

## Not covered

- Mouseion's own check (B4 validation step 4). No app connected to the restored
  data.
- Rebuilding the VM. That is the annual replacement-VM exercise.

The full backup counts towards the four retained, and it contains the drill's
copy of Mouseion's data, encrypted, until it expires.
