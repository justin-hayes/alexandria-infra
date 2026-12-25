# Old Garage removal, 2026-12-25

Issue: #170. Procedure:
[K6](../../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together),
test restore. Times are UTC. Run from dev01 at revision `55a3e96`.

**Verdict: pass.** A backup taken after the
[move](2026-12-25-mouseion-move.md) restores Mouseion's files and database
together. The old Garage store is gone from dev01, and live Mouseion works
without it.

**Deviations:** #170 asks for two weeks since the move, and for seven days of a
green `obj01` health check. The operator waived both. The store was removed
43 minutes after the move. `obj01` was a day old, and its health check had failed
twice that day, at 08:50 and 11:15. It had not failed since the move.

## Test restore

This counts as the quarterly exercise of
[K5](../../garage/backup-and-recovery.md#k5-recovery-exercises) and
[B5](../../postgresql/backup-and-recovery.md#b5-recovery-exercises).

| Check | Result |
| --- | --- |
| Mouseion commit | `34688f5bad26f5bbaf3a637aedda7bde32c72a8b`, with live Mouseion's images |
| Snapshots | `6de42046` (11:15:01) and `5cfc5d96` (11:30:01) |
| `T` | 2026-12-25T11:30:01Z |
| Database recovery | Newest job from 11:26:48.75, the same as live Mouseion's newest job before `T`; `pg_amcheck` reported no error |
| `check-objects` before `web` started | 31 checked, 0 missing, 0 damaged |
| Sign-in | The usual account and password worked |
| Books and covers | All 10 book pages, their analysis text, and their covers loaded |
| Upload | A generated German EPUB was pushed through a new Calibre library. `check-objects` then checked 33: 0 missing, 0 damaged |
| Background jobs | `sweep_unreferenced_objects`, `study_day_rollover`, and the upload's `epub_acquisition` and `analyze_corpus` completed; none discarded |
| Measured loss | None at `T`. Snapshots were 15 minutes apart |
| Duration | About 4 minutes, from 12:00:05, including the tests and removal |
| Removal | Scratch stack, volumes, network, database container, cluster, bucket, and key gone |
| Live Mouseion during the test | Containers not restarted |

The app was tested with scripted HTTP requests, not by eye in a browser.

| Step | Time |
| --- | --- |
| 2: restore files to the scratch bucket | 4.8 s |
| 3: create the cluster, restore, start | 7.2 s |
| 3: recovery up to `T`, after start | 7.0 s |
| 3: validate, including `pg_amcheck` | 2.0 s |
| 4: copy the database to the container | 32.9 s |
| 5: prepare the stack | 0.5 s |
| 6: `check-objects` | 0.7 s |
| 6: start the stack, including model downloads | 113.2 s |
| 6: language service ready, after that | 30.4 s |
| 7: remove everything | 5.5 s |

## Removal

| Check | Result |
| --- | --- |
| `check-objects` on live Mouseion, just before | 31 checked, 0 missing, 0 damaged |
| Newest snapshot, just before | `f17ed3b4`, started 12:00:01 |
| Health checks, last run before | `db01` and `obj01` green |
| Removed at 12:04:19 | Container `mouseion-garage-1`; volumes `mouseion_garage-data` and `mouseion_garage-meta` |
| Saved settings deleted | `env.old-store`, `env.obj01`, and `move-169/` in `~/.config/mouseion` |
| `docker volume inspect` | `no such volume` for both |
| Live Mouseion afterwards | Not restarted, healthy; sign-in, all 10 books, and all 10 covers worked |
| `check-objects` on live Mouseion, afterwards | 31 checked, 0 missing, 0 damaged |
| `mouseion-test-garage-2.6` | Untouched, still running |

There is no way back to the old store. Mouseion's files now exist only on
`obj01` and in its backups on Synology.

The exited one-shot container `mouseion-garage-init-1` remains, because #170 does
not name it. It holds no data.
