# obj01 recovery drill, 2026-12-25

Issue: #166. Procedures: [K4 and K5](../../garage/backup-and-recovery.md#k4-restore)
and [G7](../../garage/provisioning.md#g7-expire-files-by-age). Times are UTC.
Run from dev01 against the live `obj01` and its Synology repository, at revision
`ecd02f3`. No app used `obj01` yet.

**Verdict: pass** for the expiry rule, the one-bucket restore, and the
whole-server restore.

| Measure | Result | Objective |
| --- | --- | --- |
| Data loss | 14 min 20 s | 15 minutes |
| One bucket: `scratch`, then `live` | 12 s, then 8 s | 8 hours |
| Whole server: wipe to last verified file | 57 s | 8 hours |

Data loss is the time from the start of the last scheduled snapshot (09:00:01)
to the simulated failure (09:14:21), just before the next run. Two files written
in that window, at 09:00:37 and 09:14:21, were lost as expected. The times cover
commands only, for about 650 MB, not detection, decisions, or rebuilding the VM.

## Steps

The restores ran before the expiry check, not after it as #166 lists them.

| Step | Result |
| --- | --- |
| Test files | 228 random files in each bucket, 1 byte to 60 MiB, 324 MB in `mouseion` and 326 MB in `drill`, including nested, spaced, and non-ASCII names |
| `drill` app | Added with a temporary override, not committed. A second playbook run reported `changed=0`. The rule read back through S3 is `alexandria-expiry`, 1 day |
| One bucket: first backup | `a2fe71fc`, 08:50:09 |
| One bucket: chosen time | 08:50:19. Then `medium/07.bin` was deleted and `added-after-T.bin` was added |
| One bucket: next backup | `3e070070`, 08:50:24 |
| One bucket: `scratch --at` | Chose both snapshots. Through S3, 229 of 229 files had the right SHA-256 |
| One bucket: `live --at` | The deleted file came back and the added one stayed: 229 of 229 right |
| One bucket: `mouseion` | Same names, modification times, and SHA-256 sums before and after |
| One bucket: `remove-scratch` | Scratch bucket, key, and key file gone |
| Expiry | See below |
| Whole server: snapshots | `b08a29e0` (`mouseion`, 228 files) and `180488e5` (`drill`, 229 files), both from the 09:00 scheduled run |
| Whole server: wipe | `wipefs` on `scsi1` at 09:18:34; no signature left |
| Whole server: playbook | Formatted the disk and rebuilt Garage, buckets, and keys in 31 s |
| Whole server: `live` per app | `mouseion` 228 of 228 and `drill` 229 of 229 right, with nothing extra |
| Afterwards | Second playbook run `changed=0`; backup and health check pass |
| Removal | `drill` bucket, key, mirror, and its 4 snapshots removed. `mouseion` emptied and backed up once with `--allow-empty mouseion` (`8a5ae7bd`); the next plain backup passed |
| Final state | Weekly check (which reads back all backup data) and health check pass; playbook `changed=0` |

SHA-256 sums were recorded on dev01 before upload and compared with full
downloads through `https://s3.infra.justinhayes.me`.

## Expiry with a moved clock

The two midnights were not waited for. After the simulated failure, and before
the wipe, `obj01`'s timers and time sync were stopped, the backup share was
unmounted, and its clock was moved forward. Garage was restarted after each move.

| `obj01` clock | Real time | `drill` files |
| --- | --- | --- |
| 2026-12-25 23:59:21 | 2026-12-25 09:14:24 | 229 |
| 2026-12-26 00:01:00 | 2026-12-25 09:16:03 | 229 |
| 2026-12-26 23:58:51 | 2026-12-25 09:16:05 | 230, after adding one |
| 2026-12-27 00:01:00 | 2026-12-25 09:18:14 | 1, the file added on the 26th |

Garage logged `Lifecycle worker finished for 2026-12-27, objects expired: 229` at
00:00:00 on `obj01`'s clock. The clock was then corrected and synchronized, and
the disk holding the future-dated data was wiped. No snapshot was taken while the
clock was wrong.

## Findings

- A newly added app makes the health check fail until its first backup. It
  failed once at 08:50:04 with `no snapshot exists for bucket drill`.
- The playbook starts the backup timer, so a backup ran at 09:18:59, before the
  restores. It refused both empty buckets and took no snapshot, as K1 intends.
- A snapshot counts only once it finishes, about 8 seconds after it starts here.
  A failure in those seconds would lose slightly more than 15 minutes. Longer
  backups widen that gap.
- Peak memory, including file cache, was 740 MiB for the first backup of new
  files and 351 MiB for the weekly check. `obj01` has 1974 MiB usable.

## Not covered

- Rebuilding the VM and its system disk. That is the annual replacement-VM
  exercise.
- An app connected to restored files.
- `scratch` during the whole-server restore. #166 asks for `live` alone there.

The `mouseion` snapshots taken during the drill keep its random test files,
encrypted, until retention removes them.
