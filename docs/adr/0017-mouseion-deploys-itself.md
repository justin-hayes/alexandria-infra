# Mouseion deploys itself

**Status: accepted.**

A merged Mouseion change reaches learners only after the operator tags a release,
copies its digests into the **Desired-state repository** and merges that by hand.
Mouseion merges about eight changes a day, so the running version falls behind.
The platform forbids the obvious fix: nothing may merge or upgrade by itself.

This ADR makes one narrow exception, for the spec
[justin-hayes/mouseion#4454](https://github.com/justin-hayes/mouseion/issues/4454).
Mouseion publishes a main build for every merge to its `main` branch that changes
what runs. The Desired-state repository, `alexandria-platform`, pins each new main
build in a pull request that merges when its checks pass, and Argo CD applies it.

## Decision

### §1 The exception

Mouseion's web, NLP and chart pins may change and merge without a person. Every
other platform package stays manual, and so does Mouseion's dictionary, which
keeps its own version.

The pins stay exact versions and digests in Git. A main build may keep an earlier
web or NLP image: its chart then points to that image by digest. A main build
that keeps an earlier web or NLP image leaves that Pod unchanged, so it is not
restarted. Keeping an image digest alone does not prevent a restart: if the
chart changes the Pod template, the Pod is replaced and restarted with the same
image digest.

A routine Mouseion update needs no readiness report.

### §2 The updater and its limits

The updater is a workflow in `alexandria-platform`. It pulls: it reads Mouseion's
public chart without credentials, every 10 minutes and when started by hand.
Mouseion's repository gets no access to `alexandria-platform`.

It may change only the pin values, in three files:

| File | Values |
| --- | --- |
| `clusters/homelab/applications/mouseion.yaml` | the chart source's `targetRevision` |
| `validation/catalog.json` | Mouseion's `chart.version` |
| `workloads/mouseion/release.yaml` | `chart.version`, `chart.digest`, `web.digest`, `nlp.digest` |

A repository check fails if a pull request from the updater changes anything
else, including `follow` (§3) and the dictionary pin.

The updater writes as the GitHub App `alexandria-mouseion-updater`, installed
only on `alexandria-platform`, with contents and pull request write. It pushes
its branch and opens, edits and auto-merges its pull request with a short-lived
installation token, so `validate` starts from the `pull_request` event. The same
required `validate` check applies as for a manual change, and none is skipped or
bypassed. When `main` moves, it rebuilds its branch from `main`, and that push
starts `validate` again.

The App's key is stored only in `alexandria-platform`, as the secret
`MOUSEION_UPDATER_APP_PRIVATE_KEY` of the environment `mouseion-updater`, which
only the branch `main` may use. The workflow's own `GITHUB_TOKEN` can only read
contents.

The updater first used only `GITHUB_TOKEN` and started `validate` by dispatch.
That could not merge without a person: GitHub does not count a check from a
`workflow_dispatch` run towards a required check, and the `pull_request` runs of
a pull request opened with `GITHUB_TOKEN` wait for approval. The App is the only
permitted replacement; a personal access token or a weaker branch protection is
not.

### §3 Pause and going back

`workloads/mouseion/release.yaml` has a field `follow`, either `main` or `hold`.
It starts as `hold`. On `hold` the updater does nothing, and a pull request it
left open falls behind `main` and cannot merge. Setting `main` again resumes with
the newest main build.

Going back is one pull request that restores earlier pins and sets `hold`.

Going back is unsafe across a migration, because an older server does not know
the newer schema. Each main build's chart records two annotations:
`io.github.justin-hayes.mouseion/app-migrations`, the number of Mouseion's own
migrations, and `io.github.justin-hayes.mouseion/river-version`, the version of
River, which brings its own. The updater's pull request compares them with the
pinned chart's:

| Comparison | The pull request says |
| --- | --- |
| `app-migrations` differs | adds migrations |
| only `river-version` differs | may add migrations |
| both are equal | no migrations |
| a chart lacks them, as releases do | unknown |

Go back only if no migration was added between the two versions. After a
migration, the normal repair is a new fix. Restoring the database to the time
before the deployment is the last resort, because it loses later learner data.

### §4 The failure alert

Argo CD Notifications reports Mouseion's deployments to its own Healthchecks.io
check. Mouseion becoming `Degraded`, or a failed sync, signals failure. `Synced`
and `Healthy` signals success, which also clears an earlier failure. The check
has the longest allowed period, because a week without a deployment is normal.

Ansible owns the notification settings. The check's address is a secret,
`argocd.notifications.healthchecks_url` in Bitwarden's platform project.

`MouseionReady` gains the gate `mouseion-alert`, which proves that the alert's
secret and trigger are in place.

## Consequences

- §1 and §2 amend `GITOPS-04`, `LIFE-03` and `LIFE-10`, and §1 amends
  `GITOPS-05`, for Mouseion only. §4 amends `READY-06`, which changes together
  with the gate. `GITOPS-06` does not change: a main build is published under the
  same rules as a release.
- The merge to Mouseion's `main` is the last human decision before learners see a
  change.
- An update that changes the web image interrupts Mouseion briefly, because the
  web server is replaced, not overlapped. This cost is accepted.
- GitHub can delay scheduled runs. The target is deployment within an hour of
  publication, not an exact time.
- The App's key is one more credential to rotate every 180 days (`ACCESS-09`), as
  its [runbook](../platform/mouseion-updater-app.md) describes. If the key stops
  working, updates stop until it is replaced.
- A later good main build repairs a bad one without extra steps. Nothing goes
  back to an earlier version by itself.
- `mouseion-alert` checks that the alert is set up, not that it arrives. A gate
  that sent a failure would raise a false alarm.
- If Argo CD itself stops, it signals nothing, and the check's long period hides
  the silence. The alert covers failed deployments, not a failed Argo CD.
- Failed workflow runs do not reach this check. GitHub's own notifications report
  them.

## Considered Options

Who changes the pins:

- **The Desired-state repository pulls**: chosen. A break-in at Mouseion's
  repository cannot rewrite the cluster's declarations, and every deployed
  version is recorded in Git.
- **Mouseion's repository pushes the pins**: rejected. It would hold a credential
  for the platform.
- **An image updater or a version range in Argo CD**: rejected. The running
  version would no longer be recorded in Git and checked
  before it is deployed.

How a bad deployment is repaired:

- **A new fix, or a pull request to earlier pins**: chosen.
- **Automatic return to an earlier version**: rejected. It could start an old
  server on a newer schema.
