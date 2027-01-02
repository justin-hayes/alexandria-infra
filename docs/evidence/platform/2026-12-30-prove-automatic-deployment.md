# Automatic deployment proven live, except its timing

Live evidence for [justin-hayes/alexandria-infra#366](https://github.com/justin-hayes/alexandria-infra/issues/366)
(ADR 0017 §1 to §4). All times are UTC on 2026-12-30.

**Result:** four of the five proofs pass. Proof 1, a merge deployed within an hour
with no manual step, is open: nothing starts the updater in time
([#385](https://github.com/justin-hayes/alexandria-infra/issues/385)).

**Update, 2026-12-31:** proof 1 passed with the next published main build, as recorded in
[the evidence for #385](2026-12-31-prove-updater-start.md).

| Proof | Result |
| --- | --- |
| 1. One merge deployed with no manual step, within an hour | open on 2026-12-30 |
| 2. One documentation merge publishes nothing | pass, with a limit named below |
| 3. One web-only change leaves the NLP Pod running | pass |
| 4. One deliberate failure raises the alert, and a good state clears it | pass |
| 5. One return to earlier pins with `hold`, then a resume | pass |

**How it was run:** an agent prepared and ran the steps, with the operator's
approval for each merge to Mouseion and for the outage.

## Versions

| Chart | Mouseion commit | Web image | NLP image |
| --- | --- | --- | --- |
| 2.1.1 | release | `sha256:c5089625…` | `sha256:1fb119aa…` |
| 0.0.0-main.3.1 | `508c99df` | `sha256:73542f67…` | `sha256:1fb119aa…` |
| 0.0.0-main.4.1 | `1bdc29b7` | `sha256:432fece6…` | `sha256:1fb119aa…` |

Both main builds record `app-migrations` 174 and `river-version` v0.51.3.

## Proof 1: open

`follow: main` was merged at 14:11:33 (alexandria-platform#89). Three faults then
kept a merge from reaching the cluster by itself:

| Fault | State |
| --- | --- |
| The first main build with a new web image failed while publishing: GHCR gave the image another digest than the local registry | fixed in mouseion#4479 |
| The updater's pull request waited for approval of its checks | fixed by the updater's GitHub App, #386 |
| GitHub's schedule started the updater for the first time at 19:43:20, 7 h 26 min after the workflow reached `main` | open, #385 |

`0.0.0-main.3.1` was published at 16:44:18 and was not deployed within an hour.
`0.0.0-main.4.1` was published at 20:07:47 and deployed at 21:42:52. Its updater run
was started by hand, and automatic sync of `root` was off until about 21:41 for the
logging proof, #379. Its pull request, alexandria-platform#95, merged without
approval.

## Proof 2: a merge that publishes nothing

The main build for mouseion#4474
([run](https://github.com/justin-hayes/mouseion/actions/runs/52751086616), 12:35:06)
planned nothing to publish, and skipped its checks, `publish` and `verify`. That
merge changed documentation and publishing tools, but no input of an image or the
chart. It was not a documentation-only merge.

## Proof 3: the NLP Pod keeps running

At 21:41:41 the web Pod was replaced to go from 2.1.1 to 0.0.0-main.4.1. The NLP Pod
`mouseion-nlp-5dd68cfdb8-5mbr7`, created on 2026-12-29, kept its name and had no
restart, here and in every later step. The step covered three merges at once
(mouseion#4475, #4479 and #4473), none of which changed an NLP input.

## Proof 4: a failure raises the alert

`web.objectStore.bucket` named a bucket that does not exist.

| Time | Event |
| --- | --- |
| 22:03:42 | the failure is merged (alexandria-platform#99) |
| 22:06:59 | the web server stops at its bucket check; Mouseion is down |
| 22:17:00 | `ProgressDeadlineExceeded`; Argo CD shows `Degraded` |
| 22:17:00 | Argo CD sends `on-mouseion-failed` |
| 22:17:10 | the bucket name is restored (alexandria-platform#100) |
| 22:17:47 | the login page answers again |
| 22:17:49 | Argo CD sends `on-mouseion-deployed` |

The operator confirmed that the notifications arrived at 22:17, and afterwards that the
check is Up. This also proves what #364 could not: that a real
`Degraded` health fires the failure trigger.

## Proof 5: going back and resuming

| Time | Event |
| --- | --- |
| 21:46:42 | go-back merged with `follow: hold` (alexandria-platform#96, `60d8cc42`) |
| 21:48:52 | 0.0.0-main.3.1 `Synced` and `Healthy` on that commit, with the pinned digests |
| 21:49:08 | an updater run on `hold` succeeds and changes nothing, although 0.0.0-main.4.1 is newer |
| 21:52:46 | resume merged with `follow: main` (alexandria-platform#97) |
| 21:52:49 | updater started by hand |
| 21:56:36 | its pull request merges without approval (alexandria-platform#98) |
| 21:59:32 | 0.0.0-main.4.1 `Synced` and `Healthy` |

Before the go-back, the running digests and the synced revision matched the pins of
0.0.0-main.4.1, and both charts recorded the same migrations.

## Interruptions

The login page was requested about once a second.

| Step | Not answering |
| --- | --- |
| Go back to 0.0.0-main.3.1 | about 64 s |
| Resume 0.0.0-main.4.1, image already on the Node | 5 s |
| Deliberate failure | 10 min 48 s |

## Not proven

- Proof 1, and with it the time from publication to deployment under an hour.
- The final `MouseionReady` verdict, which follows proof 1.
