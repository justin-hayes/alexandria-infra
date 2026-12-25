# Mouseion move rehearsal, 2026-12-25

Issue: #168. Procedure:
[K6](../../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together),
test restore. Times are UTC. Run from dev01 at revision `1842f95`.

**Verdict: pass.** The files and database restored from backups work together, and
live Mouseion now runs the rehearsed image, still on its old store.

## Build

| Item | Value |
| --- | --- |
| Mouseion commit | `34688f5bad26f5bbaf3a637aedda7bde32c72a8b`, the tip of `main`; includes `compose.external-s3.yaml` and `check-objects` |
| `web` image | `sha256:53c8bb11f856fb1745b5d442bf8fd2a902781de434b0d6b268c7fe3e32c63970`, tagged `mouseion-web:34688f5ba-clean` on dev01. Built once from a clean worktree |
| `nlp` and `nlp-init` images | Live Mouseion's, not rebuilt |
| `rclone` image | `rclone/rclone:1.76.1@sha256:62dae32d3bf7a5d665b6bdb184ae8a154f94a4ef3481de0172d9f25768166134` |

## Results

| Check | Result |
| --- | --- |
| `TestS3ContractExternalStore` against the empty `mouseion` bucket | 7 of 7 subtests passed; 0 objects left behind |
| `rclone sync`, old Garage to `obj01` | 28 objects, 17,044,404 bytes |
| `rclone check --download` | 28 matching, 0 differences |
| Snapshots | `110b29d5` (10:15:01) and `ac313748` (10:30:01), 28 files each |
| `T` | 2026-12-25T10:30:01Z |
| Database recovery | Stopped at a last transaction of 10:29:59.94; `pg_amcheck` reported no error |
| `check-objects` before `web` started | 28 checked, 0 missing, 0 damaged |
| Sign-in | The usual account and password worked |
| Books | All 9 book pages and their analysis text loaded |
| Covers | All 9 served as JPEG images |
| Upload | A generated German EPUB was pushed through a new Calibre library. `check-objects` then checked 30: 0 missing, 0 damaged |
| Background jobs | `sweep_unreferenced_objects`, `study_day_rollover`, and the upload's `analyze_corpus` completed; none discarded |
| Removal | Scratch stack, volumes, network, database container, cluster, bucket, and key gone |
| Live bucket, before, after, and after the deployment | 28 objects, 17,044,404 bytes, with the same names, sizes, and modification times |
| Live deployment | 11:06:31. `web` healthy on the rehearsed image and `http://garage:3900`; `check-objects` checked 28: 0 missing, 0 damaged |

The app was tested with scripted HTTP requests to the scratch stack, not by eye in
a browser. After the live deployment, only the sign-in page and `check-objects`
were tested.

## Timings

| Step | Time |
| --- | --- |
| Copy: `rclone sync` | 0.6 s |
| Copy: `rclone check --download` | 0.5 s |
| K6 step 2: restore files to the scratch bucket | 5.0 s |
| K6 step 3: create the cluster, restore, start | 9.8 s |
| K6 step 3: recovery up to `T`, after start | about 7 s |
| K6 step 3: `pg_amcheck` | 1.7 s |
| K6 step 4: copy the database to the container | 31.7 s |
| K6 step 5: prepare the stack | 0.4 s |
| K6 step 6: `check-objects` | 0.5 s |
| K6 step 6: start the stack, including model downloads | 111.6 s |
| K6 step 6: language service ready, after that | 30.4 s |
| K6 step 7: remove everything | 4.9 s |
| Live: replace `web` and wait until healthy | 11.8 s |

From the start of step 2 to the end of step 7 took 6 min 23 s, including the tests.
Before that, K6 needs two snapshots of the bucket and a `T` 30 minutes old: here,
52 minutes after the copy.

## Outage estimate

The commands that must run while `web` is stopped add up to about 15 seconds: sync,
check, `check-objects`, and starting `web`, as timed above. Stopping `web`, changing
the settings, and reading each result come on top and were not timed. **Plan for
10 minutes**, almost all of it for the operator.

## Findings

- K6 appeared twice in `backup-and-recovery.md`: a truncated earlier draft came
  before the full text. The draft is removed.
- The previous live image came from the same commit, but was built in a checkout
  holding Python caches. They were embedded in the server binary, so the image
  differed from a clean build. The Calibre plugin download leaves them out, so
  users were not affected. K6 now says to build from a clean worktree.
- `check-objects` over TLS prints an SDK `DEBUG` line about checksums for each
  object. They are harmless, and K6 now says so.
- The `mouseion` bucket on `obj01` keeps the copy. The cutover syncs it again.
