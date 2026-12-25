# Mouseion move to obj01, 2026-12-25

Issue: #169. Rehearsal: [#168](2026-12-25-mouseion-move-rehearsal.md). Times are
UTC. Run from dev01 at revision `8b26f91`.

**Verdict: pass.** Live Mouseion keeps its files on `obj01`. The outage was
14 seconds, from 11:20:55 to 11:21:09.

**Deviation:** #169 asks for the rehearsed image to run on the old store for at
least a day first. It had run for 14 minutes. The operator waived the wait.

## Results

| Check | Result |
| --- | --- |
| `web` image | The rehearsed `sha256:53c8bb11f856fb1745b5d442bf8fd2a902781de434b0d6b268c7fe3e32c63970`, before and after |
| Health checks before the move | `db01` and `obj01` green |
| `rclone sync`, then `rclone check --download` | 28 matching, 0 differences |
| `check-objects` against `obj01`, before `web` started | 28 checked, 0 missing, 0 damaged |
| Old Garage stopped | 11:20:58 |
| `web` healthy on `https://s3.infra.justinhayes.me` | 11:21:09 |
| Sign-in | A new sign-in from a private window worked |
| Book | A book page loaded |
| Covers | Served in full (status 200) in the private window |
| Upload | A book pushed from Calibre added 3 files to `mouseion` on `obj01`: a source, a library file, and a cover |
| `check-objects` after the upload | 31 checked, 0 missing, 0 damaged |
| Background jobs | The upload's `epub_acquisition` and `analyze_corpus`, and the startup jobs, completed; none discarded |
| Snapshot after the move | `5cfc5d96`, started 11:30:01; holds the 3 new files |
| Health checks after that snapshot | `db01` and `obj01` green |

## Fallback

- Container `mouseion-garage-1` is stopped. Volumes `mouseion_garage-data` and
  `mouseion_garage-meta` still exist.
- The old settings are on dev01 in `~/.config/mouseion/env.old-store`. Beside
  them, `move-169/move.sh rollback` follows the rollback in #169. Its order was
  tested with stand-in commands only, not against live Mouseion.
- Until the old store is removed (#170), do not run Compose with
  `--remove-orphans` or `down -v`. Compose now suggests `--remove-orphans` in a
  warning.

## Finding

`obj01`'s health check failed once, at 11:15, before the move. The 11:00 backup
was skipped because the backup lock was held, while the rehearsal was restoring
files. The newest snapshot was then just over 30 minutes old when the check ran,
at the same moment as the next backup. The 11:20 check passed. One skipped backup
is enough to cause this alert.
