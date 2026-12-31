# A merge deploys itself within the hour

Live evidence for [justin-hayes/alexandria-infra#366](https://github.com/justin-hayes/alexandria-infra/issues/366)
(ADR 0017 §1 to §4). It completes
[the proofs of 2026-12-30](2026-12-30-prove-automatic-deployment.md), which left
proof 1 open. All times are UTC on 2026-12-31.

**Result:** proof 1 passes. A merge to Mouseion's `main` was live 7 min 15 s after
its publication and 30 min 24 s after the merge, with no manual step in between.

**How it was run:** an agent merged mouseion#4481 with the operator's approval once
its checks had passed, and from then on only read the state.

## Proof 1

| Time | Event | By |
| --- | --- | --- |
| 11:27:49 | mouseion#4481 is merged (`6e6ce089`) | the agent, for the operator |
| 11:50:58 | `0.0.0-main.6.1` is published ([run](https://github.com/justin-hayes/mouseion/actions/runs/52956351051)) | main build |
| 11:51:16 | the start signal goes to the updater check | main build |
| 11:51:18 | the updater is started | `alexandria-mouseion-starter` |
| 11:51:36 | alexandria-platform#102 is opened | `alexandria-mouseion-updater` |
| 11:53:56 | it merges, with `validate` passed and no approval | `alexandria-mouseion-updater` |
| 11:54:24 | the updater finds the pins current and signals success | updater, on push |
| 11:58:01 | Argo CD applies the version and the web Pod is replaced | Argo CD |
| 11:58:13 | `Synced` and `Healthy`; Argo CD reports the deployment | Argo CD |

The new web Pod was Ready 11 s after it was created.

## Proof 3 again, with one merge

mouseion#4481 changed only the web image. The NLP Pod
`mouseion-nlp-5dd68cfdb8-5mbr7`, created on 2026-12-29, kept its name and had no
restart.

| Chart | Mouseion commit | Web image | NLP image |
| --- | --- | --- | --- |
| 0.0.0-main.4.1 | `1bdc29b7` | `sha256:432fece6…` | `sha256:1fb119aa…` |
| 0.0.0-main.6.1 | `6e6ce089` | `sha256:9b054759…` | `sha256:1fb119aa…` |

## What changed since 2026-12-30

Mouseion's main build now starts the updater, and the updater also runs on every push
to the platform's `main`
([#385](https://github.com/justin-hayes/alexandria-infra/issues/385)). GitHub's
schedule stays as a backup only: its first three runs came 5 to 7 hours apart.

## The verdict

`MouseionReady` is [granted, 24 gates PASS](20261231T162043Z-MouseionReady.md), with
`follow: main` and 0.0.0-main.6.1 running.

Port 443 of `obj01` admitted the control machine only for this request, as
`docs/validation/README.md` describes. The admission was removed afterwards, and the
port was confirmed closed. The name `s3.infra.justinhayes.me` was mapped to `obj01`
inside the verdict's own process, not in `/etc/hosts`. The check itself was unchanged.
