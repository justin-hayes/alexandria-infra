# Mouseion move rehearsal, 2026-12-23

Issue: #126. Times are UTC. Run from dev01 against the live `db01`, at revision
`f5c73bb`. The live Mouseion stack kept running throughout.

**Verdict: pass, on a pre-release build.** The release that will be deployed did
not exist yet: justin-hayes/mouseion#4377 and justin-hayes/mouseion#4378 were
open. The rehearsal used Mouseion `main` at `aff1b418e` with the overlay copied
from the text of #4378, and without the connection pool cap.

## Outage estimate

| Step | Time |
| --- | --- |
| `pg_dump -Fc` from `mouseion-db-1` (73 MB file) | 5.0 s |
| `pg_restore` to `db01` over TLS | 20.3 s |
| `ANALYZE` | 0.9 s |
| Count rows in every table | 0.1 s |
| Start the stack until `web` is healthy | 14.0 s |
| **Total** | **about 40 s** |

This is command time only. It excludes stopping `web`, editing settings, and the
operator's checks. The start time includes Garage and NLP, which the real move
leaves running.

## Results

| Check | Result |
| --- | --- |
| Login | `mouseion`, TLS 1.3 with `verify-full`; not a superuser, no `CREATEDB`, `CREATEROLE`, or `BYPASSRLS` |
| Restore | `--no-owner --no-privileges --exit-on-error` as `mouseion`, no errors; `mouseion` owns all 96 tables |
| Row counts | All 96 tables, 3,139,088 rows, match a second restore of the same dump file in a disposable container |
| Migrations on `db01` | Ran at startup as `mouseion`. The data was already at version 174, so none were pending |
| Migrations from empty | All 174, and River's, applied to an empty database in the disposable container, as a login with the same limits |
| Sign-in | 204, with a new session row on `db01` |
| Book and cover | Both 200; the cover's SHA-256 matches its object key |
| Background jobs | 78 completed across 7 kinds, including the cleanup sweep; none failed |
| Connections | 7 from the application, all TLS |
| Garage | The copy and the live bucket each still held 22 objects |

Sign-in used a password set on the copied account, not the learner's own.

## Finding: run `ANALYZE` after the restore

`pg_restore` 17 left the tables without planner statistics. Mouseion runs
`study_day_rollover` at startup, before autovacuum had analyzed the largest table.

| Server | `ANALYZE` before start | `study_day_rollover` |
| --- | --- | --- |
| `db01` | No | 59.4 s |
| Disposable container | No | 58.8 s |
| `db01` | Yes | 0.3 s |

The real move should run `ANALYZE` as `mouseion` before starting `web`. B4's
one-app recovery now does the same.

## Removal

The rehearsal containers, network, images, and volumes are gone, as are the dump
and the local copy of the password. The `mouseion` database was dropped, and
`database.yml` recreated it empty with its owner and privileges. `pgbackrest
check` and the five-minute check pass. The live containers did not restart.

The rehearsal's changes were archived as WAL, so the backup repository holds
Mouseion's data, encrypted, until that WAL expires.

## Not covered

- The released build, its own overlay file, and `MOUSEION_DATABASE_MAX_CONNS`.
- Access through Tailscale. The rehearsal was reached on dev01's loopback.
- LLM features, which were disabled.
