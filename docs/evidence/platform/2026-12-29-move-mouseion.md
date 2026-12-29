# Mouseion moved to the cluster

Live evidence for [justin-hayes/alexandria-infra#308](https://github.com/justin-hayes/alexandria-infra/issues/308)
(`WORKLOAD-03`, `READY-06`, `LIFE-03`, `LIFE-04`, `LIFE-05`, ADR 0013 §3 and §4),
following [Move Mouseion to the cluster and back](../../platform/move-mouseion.md).
All times are UTC on 2026-12-29.

**Result:** the move succeeded on the first attempt. The outage was 4 min 16 s of
the 60 minutes allowed. No corrective attempt and no way back was needed.

## Revisions

| Item | Revision |
| --- | --- |
| `alexandria-infra`, before the move | `5eb2bdf` |
| `alexandria-infra`, for the granted verdict | `849781c1fbc56b20a17e56b5f15c8f7b5cd8d2b0` (branch of this evidence) |
| `alexandria-platform`, before the move | `4ca89c3095ce57c561ac71c888f17263fe077544` |
| `alexandria-platform`, activation merge ([#68](https://github.com/justin-hayes/alexandria-platform/pull/68)) | `6b592c78aad2011eb62ee575776762d2855fa918` |
| Mouseion commit that Compose ran, equal to tag `v2.1.1` | `eec9059bf6d3955fdbc8c7592ce448b6ca6ab109` |
| Chart `2.1.1` | `sha256:b0a847f0d9cee60cab485d455f2c63b2585cf92117456877ee3e1276c84de4b2` |
| Web image | `sha256:c5089625c041b0ccbcb49b5681ec964d4016d65541f6ae8af3cf630d57163b28` |
| NLP image | `sha256:1fb119aafc639e9cfe3c8252e32b220f2083cf17d2ebf63c3007e8b729f4fe5e` |
| Dictionaries `14-2026-10-30` | `sha256:0e80d9c7d2a07834f3121dbadd3ba275e7261938bab36723aca3925167dfc21f` |

## Before the outage

| Check | Result |
| --- | --- |
| `PlatformReady` | granted, 17 gates PASS; repeated by 07:26:48 |
| `MouseionReady` | withheld by exactly `mouseion-active`, `mouseion-deployed` and `mouseion-serving`, all allowlisted; 19 gates PASS |
| Smoke address from the control machine | 404, certificate verified |
| Smoke address on the operator's computer, phone and reading Devices | 404, reported by the operator |
| Health checks of `db01` and `obj01` | green, reported by the operator |
| Pull request #68 | all checks passed; marked ready while Compose served |
| Database migration version | `174`, clean |
| Last change to Mouseion | 06:17:23, read again just before the stop |
| Restore point `T` | 06:45:01, snapshot `541ed24c`, preceded by `e072a45e` |
| Newest object-store snapshot | 07:15:01, `c0099c9e` |
| pgBackRest | `status: ok`; newest backup finished at 02:00:14 |
| Newest archived WAL | 07:25:18, after `T`; last failure on 2026-12-23 |
| `check-objects` in Compose | 31 objects, 0 missing, 0 damaged |

## Move

| Time | Event |
| --- | --- |
| 07:27:30 | Outage start; Compose `web` and `nlp` stopped. Deadline 08:27:30 |
| by 07:27:35 | Both confirmed exited, then #68 merged |
| by 07:31:38 | Argo CD created the Deployments |
| 07:31:46 | Web Pod Ready, and the new address answered with a verified certificate: outage end |
| by 07:34:30 | NLP Pod Ready, with models for German, Italian, Greek and French |
| 07:41:36 | EPUB arrived from Calibre |
| 07:44:26 | Analysis of that Book finished |
| 07:49:21 | `MouseionReady` run started; granted |

At 07:31:46 the address was tested at `/`, which answers a signed-out `curl` with
401. The sign-in page was first requested about two minutes later and returned
200. Web had logged that it was listening at 07:31:42.

## Checks after the move

| Check | Result |
| --- | --- |
| `check-objects` in the web Pod, before the push | 31 objects, 0 missing, 0 damaged |
| `check-objects` in the web Pod, after the push and at the end | 34 objects, 0 missing, 0 damaged |
| Sign in and open a Book | PASS, by the operator |
| Calibre: **Test connection** and push of an EPUB | PASS, by the operator; acquisition job completed |
| Fresh Book analysis | PASS in 2 min 50 s (limit 15 minutes) |
| Fresh LLM job | PASS: 5 study items prepared by 07:44:56, from jobs created after the push (limit 10 minutes) |
| Activity page shows the jobs Done | PASS, by the operator |
| KOReader: addresses changed and **Test connection** | PASS, by the operator |
| KOReader: queued report arrived, and a new sync succeeded | PASS, by the operator |
| Calibre libraries changed and browsers signed in again | PASS, by the operator |
| Temporary credentials | none left, confirmed by the operator |
| Web Service from a temporary Pod in namespace `default` | `TIMEOUT`, exit 1; Pod removed |
| Database migration version | `174`, clean: unchanged |

## Final state

- `MouseionReady` was granted with all 22 gates PASS and an empty allowlist:
  [`20261229T074921Z-MouseionReady.md`](20261229T074921Z-MouseionReady.md).
- No Compose `web` or `nlp` container runs. Compose stays in place, stopped, as the
  way back. No newer Mouseion release is deployed until the move is accepted.
- This is move-day success, not acceptance. Acceptance needs a second granted
  verdict at least seven days later, in
  [justin-hayes/alexandria-infra#311](https://github.com/justin-hayes/alexandria-infra/issues/311).

## Corrections to the runbook

- The last-change query counted future session expiry times and job-queue
  heartbeats, so no snapshot could qualify as the restore point. It now ignores both.
- The address check expected 2xx or 3xx at `/`. It now requests `/login` and
  expects 200.
- The prerequisites now name the `kubernetes` Python package.
