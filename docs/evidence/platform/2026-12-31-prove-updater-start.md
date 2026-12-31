# Mouseion's main build starts the updater, proven live with its alert

Live evidence for [justin-hayes/alexandria-infra#385](https://github.com/justin-hayes/alexandria-infra/issues/385)
(ADR 0017 §2 and §4). All times are UTC on 2026-12-31.

**Result:** the first published main build after the change reached the platform's
`main` 3 minutes after publication, and was `Healthy` in the cluster about 4 minutes
later, with no manual step. This is also proof 1 of
[justin-hayes/alexandria-infra#366](https://github.com/justin-hayes/alexandria-infra/issues/366),
which was open in the [earlier evidence](2026-12-30-prove-automatic-deployment.md).

| Proof | Result |
| --- | --- |
| A publishing merge starts the updater by dispatch, and its pins reach `main` within an hour | pass |
| The updater check gets the start signal, then success | pass |
| A start signal with no success raises the alert, and a later run clears it | pass |

**How it was run:** the merge was an ordinary Mouseion change. An agent read the
results afterwards from GitHub and, with the read-only credential, from the cluster.
For the alert, the agent sent the start signal by hand, and the operator read the check
in Healthchecks.io.

## One merge, deployed by itself

[mouseion#4481](https://github.com/justin-hayes/mouseion/pull/4481) (`6e6ce089`)
published `0.0.0-main.6.1`, which replaced `0.0.0-main.4.1`.

| Time | Event |
| --- | --- |
| 11:27:49 | mouseion#4481 is merged |
| 11:50:55 | the image and chart are published ([run](https://github.com/justin-hayes/mouseion/actions/runs/52956351051)) |
| 11:51:16 | `start-update` sends the start signal, and Healthchecks.io accepts it |
| 11:51:18 | the App `alexandria-mouseion-starter` dispatches the updater ([run](https://github.com/justin-hayes/alexandria-platform/actions/runs/52959520034)) |
| 11:51:36 | the updater opens its pull request (alexandria-platform#102); it sends no success signal |
| 11:53:51 | `validate` passes |
| 11:53:56 | the pull request merges by itself (`6ca8fdc0`) |
| 11:53:58 | the merge starts the updater again, by push ([run](https://github.com/justin-hayes/alexandria-platform/actions/runs/52959871409)) |
| 11:54:24 | that run finds the pins current and sends success, and Healthchecks.io accepts it |
| 11:58:01 | Argo CD syncs Application `mouseion` automatically and replaces the web Pod |
| 11:58:12 | the new web Pod is Ready |
| 11:58:13 | Application `mouseion` is `Synced` and `Healthy` |

| From publication to | Duration |
| --- | --- |
| pins on `main` | 3 min 1 s |
| `Healthy` in the cluster | 7 min 18 s |

Afterwards the web Pod ran the pinned digest `sha256:9b054759…`. The NLP pin did not
change, and the Pod `mouseion-nlp-5dd68cfdb8-5mbr7`, created on 2026-12-29, kept
running without a restart. Both Pods were Ready.

The workflows count a signal as accepted only when Healthchecks.io answers `OK`,
because it also answers 200 to a signal that it ignores. The operator looked at the
check afterwards and confirmed it for this build.

## A build that publishes nothing

The main build for mouseion#4480
([run](https://github.com/justin-hayes/mouseion/actions/runs/52950531140), 10:45:47)
published nothing. `start-update` was skipped, so it sent no start signal and started
no updater.

## The alert

| Time | Event |
| --- | --- |
| 12:51:38 | a start signal is sent by hand, and Healthchecks.io accepts it |
| 13:51 | the check goes down, after its grace time of 1 hour |
| 15:37:11 | GitHub's schedule starts the updater ([run](https://github.com/justin-hayes/alexandria-platform/actions/runs/52992028686)) |
| 15:37:25 | that run finds the pins current and sends success, and Healthchecks.io accepts it |
| 15:37 | the check is up again |

No updater run and no Mouseion main build started between the start signal and the
alert. The operator reported both changes of the check. The updater was not started by
hand to clear the alert, because the scheduled run came first.

## Not proven

- The final `MouseionReady` verdict, which belongs to #366.
