# Pause Mouseion updates and go back

This runbook pauses automatic Mouseion deployment, goes back to an earlier
build, restores the database as a last resort, resumes updates, and says where
to look when an alert arrives or nothing does. It covers `LIFE-05` and `LIFE-11`
and follows [ADR 0017](../adr/0017-mouseion-deploys-itself.md) §3: `follow:
hold` stops the updater, going back is one pull request that restores earlier
pins and sets `hold`, and going back is unsafe across a migration.

Run everything from the trusted control machine in a clean
`alexandria-platform` checkout on `main`.

## Prerequisites

- The trusted control machine with a clean
  `/home/justin/Code/alexandria-platform` checkout on `main`, `git`, `gh` signed
  in, and `helm`. No registry credential is needed: chart reads use an empty
  `DOCKER_CONFIG` and are anonymous.
- A signed-in Argo CD session at `https://argocd.apps.justinhayes.me` with the
  operator's GitHub account, and `kubectl` with the admin kubeconfig
  `~/.kube/config` and context `alexandria-talos`. For the CLI, sign in as in
  [Sign in from the command line](argocd-oauth-app.md#sign-in-from-the-command-line).
- Access to `alexandria-platform` to open, close and merge pull requests, and
  to start `update-mouseion.yml` by hand. Every change still passes the normal
  `validate` check and branch protection.
- Access to Healthchecks.io to read the Mouseion check, and GitHub
  notifications for failed workflow runs.
- For going back, the earlier pin values in `alexandria-platform` Git history
  and both chart versions to compare. For the last resort, the prerequisites of
  [Garage backup and recovery](../garage/backup-and-recovery.md) and
  [PostgreSQL backup and recovery](../postgresql/backup-and-recovery.md).

## Authoritative inputs

- [ADR 0017](../adr/0017-mouseion-deploys-itself.md) §3: `follow` is `main` or
  `hold` and starts as `hold`; on `hold` the updater does nothing and its open
  pull request falls behind `main` and cannot merge; going back restores earlier
  pins and sets `hold`; the chart annotations and what their comparison means;
  the last-resort warning. Its §1 amends `GITOPS-05`, and its §1 and §2 amend
  `GITOPS-04`, `LIFE-03` and `LIFE-10`, for Mouseion only.
- [The platform specification](../spec/k3s-platform.md): `LIFE-05` gives the
  one-corrective-attempt or 60-minute rule, and `LIFE-11` gives the required
  runbook sections.
- `alexandria-platform` `main`:
  - `workloads/mouseion/release.yaml`: `follow`, and the pins `chart.version`,
    `chart.digest`, `web.digest` and `nlp.digest`; the `dictionary` pin stays
    manual.
  - `clusters/homelab/applications/mouseion.yaml`: the chart source
    `targetRevision`.
  - `validation/catalog.json`: Mouseion's `chart.version`.

  The updater may change only the pin values in these three files, six value
  occurrences in all: the chart source `targetRevision`, the catalog's Mouseion
  `chart.version`, and `release.yaml`'s `chart.version`, `chart.digest`,
  `web.digest` and `nlp.digest`. It never changes `follow` or `dictionary`.
- `alexandria-platform` `.github/workflows/update-mouseion.yml`, scheduled every
  10 minutes and startable by hand on `main`: on `follow: hold` it does nothing;
  on `follow: main` it pins the newest Mouseion main build in one pull request
  from `automation/mouseion`, starts `validate.yml` on that branch and enables
  auto-merge. A newer build replaces an open pull request's content.
- Mouseion's `.github/workflows/main-build.yml` publishes each main build as
  `0.0.0-main.<run>.<attempt>`. Main-build charts carry the annotations
  `io.github.justin-hayes.mouseion/commit`,
  `io.github.justin-hayes.mouseion/app-migrations` and
  `io.github.justin-hayes.mouseion/river-version`; release charts carry none
  (ADR 0214 §1).
- The data-service procedures:
  [Garage backup and recovery](../garage/backup-and-recovery.md), including
  [K6: restore Mouseion's files and database together](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together),
  and [PostgreSQL backup and recovery](../postgresql/backup-and-recovery.md),
  including [B4: restore](../postgresql/backup-and-recovery.md#b4-restore).

## Commands

### Pause automatic updates

One pull request sets `follow: hold` in `workloads/mouseion/release.yaml` and
changes nothing else. Start from current `main`:

```bash
cd /home/justin/Code/alexandria-platform
git switch main
git pull --ff-only
git switch -c pause-mouseion-updates
```

Edit `workloads/mouseion/release.yaml` so that `follow: hold`. Leave every pin
and the `dictionary` entry unchanged. Then validate, commit and open the pull
request:

```bash
cd /home/justin/Code/alexandria-platform
python3 scripts/validate_repository.py all
git add workloads/mouseion/release.yaml
git commit -m "build(mouseion): hold automatic updates"
git push -u origin pause-mouseion-updates
gh pr create --base main --title "Hold automatic Mouseion updates" \
  --body "Sets follow: hold so the Mouseion updater does nothing."
gh pr checks pause-mouseion-updates --watch
```

Only when every check has passed:

```bash
cd /home/justin/Code/alexandria-platform
gh pr merge pause-mouseion-updates --squash
git switch main
git pull --ff-only
grep '^follow:' workloads/mouseion/release.yaml
```

It prints `follow: hold`. The updater now does nothing on each run. Any open
updater pull request from `automation/mouseion` falls behind `main` and cannot
merge; close it:

```bash
cd /home/justin/Code/alexandria-platform
pr="$(gh pr list --repo justin-hayes/alexandria-platform \
  --head automation/mouseion --state open --json number --jq '.[0].number // empty')"
if [ -n "$pr" ]; then
  gh pr close "$pr" --repo justin-hayes/alexandria-platform
fi
```

### Go back to an earlier build

Going back is one pull request that restores earlier pins from Git history and
sets `follow: hold`. Before opening it, compare the migration annotations of the
running chart and the target chart. Read the earlier pin values from Git
history first:

```bash
cd /home/justin/Code/alexandria-platform
git log --oneline -- workloads/mouseion/release.yaml \
  clusters/homelab/applications/mouseion.yaml validation/catalog.json
git show <earlier-commit>:workloads/mouseion/release.yaml
git show <earlier-commit>:clusters/homelab/applications/mouseion.yaml
git show <earlier-commit>:validation/catalog.json
```

Set the two chart versions and show each chart's metadata anonymously with an
empty `DOCKER_CONFIG`: `RUNNING_VERSION` is the chart version currently pinned
on `main`, and `TARGET_VERSION` is the earlier chart version whose pins will be
restored. At writing, published releases `2.1.1` and `2.1.0` have no annotations,
so the hard stop below applies today.

```bash
cd /home/justin/Code/alexandria-platform
RUNNING_VERSION=2.1.1
TARGET_VERSION=2.1.0
export DOCKER_CONFIG="$(mktemp -d)"
for version in "$RUNNING_VERSION" "$TARGET_VERSION"; do
  echo "== $version =="
  helm show chart oci://ghcr.io/justin-hayes/mouseion/chart --version "$version"
done
rm -rf "$DOCKER_CONFIG"
```

Read `io.github.justin-hayes.mouseion/app-migrations` and
`io.github.justin-hayes.mouseion/river-version` under `annotations:`, if
present, in both outputs. Main-build charts carry both; release charts carry
none. Decide only as ADR 0017 §3 describes:

- both charts have both annotations and both values are equal: no migrations
  were added, so going back is safe;
- `app-migrations` differs: the running build added migrations; do not go back;
  fix forward;
- only `river-version` differs: may add migrations; do not go back; fix
  forward;
- either chart lacks either annotation (`unknown`, as releases do): do not go
  back; fix forward.

Only when the comparison shows no migrations were added, restore exactly these
pins in the three files from the earlier commit, keep `dictionary` unchanged,
and set `follow: hold`:

- `clusters/homelab/applications/mouseion.yaml`: the chart source
  `targetRevision`;
- `validation/catalog.json`: Mouseion's `chart.version`;
- `workloads/mouseion/release.yaml`: `chart.version`, `chart.digest`,
  `web.digest` and `nlp.digest`, together with `follow: hold`.

Validate, commit and open the pull request:

```bash
cd /home/justin/Code/alexandria-platform
python3 scripts/validate_repository.py all
git add workloads/mouseion/release.yaml \
  clusters/homelab/applications/mouseion.yaml validation/catalog.json
git commit -m "build(mouseion): go back to <target-chart-version> and hold updates"
git push -u origin go-back-mouseion
gh pr create --base main --title "Go back to Mouseion <target-chart-version> and hold updates" \
  --body "Restores the earlier Mouseion pins and sets follow: hold."
gh pr checks go-back-mouseion --watch
```

Only when every check has passed:

```bash
cd /home/justin/Code/alexandria-platform
gh pr merge go-back-mouseion --squash
git switch main
git pull --ff-only
kubectl --context alexandria-talos -n argocd get application mouseion \
  -o jsonpath='{.status.sync.status}{"/"}{.status.health.status}{"\n"}'
kubectl --context alexandria-talos -n mouseion get pods
```

Argo CD reconciles the earlier pins. The Application must print
`Synced/Healthy`, with Mouseion's Pods Running and Ready.

### Last resort: restore the database

Restoring the database is the last resort, used only after a migration has run
or when a failure cannot be fixed forward. It returns the database and
Mouseion's files to a time before the deployment, and every learner change
written after that restore point is lost. First ensure updates are on hold with
the Pause procedure above, then follow
[K6: restore Mouseion's files and database together](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together).
It stops Mouseion through Git and Argo CD, restores PostgreSQL with
[B4](../postgresql/backup-and-recovery.md#b4-restore) and Garage from one common
restore point, checks that both halves match, and starts Mouseion again. Follow
that procedure's prerequisites and hard stops.

### Resume automatic updates

One pull request sets `follow: main` in `workloads/mouseion/release.yaml` and
changes nothing else:

```bash
cd /home/justin/Code/alexandria-platform
git switch main
git pull --ff-only
git switch -c resume-mouseion-updates
```

Edit `workloads/mouseion/release.yaml` so that `follow: main`. Then:

```bash
cd /home/justin/Code/alexandria-platform
python3 scripts/validate_repository.py all
git add workloads/mouseion/release.yaml
git commit -m "build(mouseion): resume automatic updates"
git push -u origin resume-mouseion-updates
gh pr create --base main --title "Resume automatic Mouseion updates" \
  --body "Sets follow: main so the updater deploys the newest Mouseion main build."
gh pr checks resume-mouseion-updates --watch
```

Only when every check has passed:

```bash
cd /home/justin/Code/alexandria-platform
gh pr merge resume-mouseion-updates --squash
git switch main
git pull --ff-only
```

The next updater run resumes with the newest main build. It opens or updates
one pin pull request, which still passes `validate` and branch protection.

### Deploy now

To start the updater by hand instead of waiting for its 10-minute schedule
(only with `follow: main`; on `follow: hold` it exits without changing
anything):

```bash
cd /home/justin/Code/alexandria-platform
gh workflow run update-mouseion.yml --repo justin-hayes/alexandria-platform --ref main
gh run list --repo justin-hayes/alexandria-platform \
  --workflow update-mouseion.yml --limit 5
```

The run compares the published main builds with the pins. If a newer build
exists, it pushes `automation/mouseion`, opens or updates one pull request,
starts `validate.yml` on that branch and enables auto-merge. Passing that pull
request is still required; nothing bypasses the check.

### When the alert arrives

A failure alert comes from the Mouseion check in Healthchecks.io, which Argo CD
Notifications reports when Mouseion becomes `Degraded` or a sync fails (ADR 0017
§4). Look first at Argo CD at `https://argocd.apps.justinhayes.me`, Application
`mouseion`:

- its sync status and last operation: a failed sync or an operation phase
  `Error` or `Failed`;
- its health status: `Degraded`, and which resource is unhealthy.

Then inspect the cluster state:

```bash
kubectl --context alexandria-talos -n argocd get application mouseion -o wide
kubectl --context alexandria-talos -n mouseion get pods
kubectl --context alexandria-talos -n mouseion get events --sort-by=.lastTimestamp
```

Read the chart annotations for the failed build and compare them as in Go back
before considering a return. Do not go back when the comparison is unknown or
shows added or possible migrations; fix forward. While `follow: main`, a later
good main build is published and pinned and repairs the failure with no extra
steps. When Argo CD reports `Synced` and `Healthy`, its success report clears
the Healthchecks alert. If updates are on hold, resume only once the fix is
ready.

### When nothing arrives

A merge to Mouseion's `main` may not reach the cluster. Check the workflow runs
in both repositories before changing anything; failed workflow runs do not reach
the Healthchecks check, and GitHub's own notifications report them:

```bash
gh run list --repo justin-hayes/mouseion --workflow main-build.yml --limit 10
gh run list --repo justin-hayes/alexandria-platform \
  --workflow update-mouseion.yml --limit 10
gh workflow list --repo justin-hayes/mouseion
gh workflow list --repo justin-hayes/alexandria-platform
```

- A failed or disabled `main-build.yml` in `justin-hayes/mouseion` means
  nothing was published. A documentation-only merge that changed neither image
  nor chart publishes nothing; its run succeeds with only the plan job and the
  later jobs are skipped (ADR 0214 §2). Read a failed run with
  `gh run view <run-id> --log-failed`.
- A failed or disabled `update-mouseion.yml` in `justin-hayes/alexandria-platform`
  means the pins were not updated. Scheduled runs can be delayed by GitHub; the
  target is deployment within an hour of publication. Check `follow` on `main`
  is `main`, and that the repository setting allowing GitHub Actions to create
  pull requests is on. Start the updater by hand with Deploy now after fixing a
  failure.

## Expected results

- Pause: `follow: hold` is merged on `main`, any open `automation/mouseion`
  pull request is closed, and updater runs do nothing and create no commit or
  pull request.
- Go back: the annotation command prints both charts' metadata with an empty
  `DOCKER_CONFIG`; only when both charts have both annotations and both values
  are equal are the six pin values in the three files restored alongside
  `follow: hold`; `validate_repository.py all` and the `validate` check pass;
  after the merge Argo CD shows Application `mouseion` `Synced/Healthy` on the
  target chart. Today releases `2.1.0` and `2.1.1` carry no annotations, so the
  comparison is unknown and the hard stop applies.
- Last resort: PostgreSQL and Garage are restored from one common restore point
  before the deployment, `check-objects` and the data checks pass, and learner
  data written after that point is gone; updates stay on hold until resumed.
- Resume: `follow: main` is merged, and the next scheduled or hand-started
  updater run pins the newest main build in one pull request with passing
  checks.
- Deploy now: the `update-mouseion.yml` run starts; on `hold` it does nothing,
  and on `main` it opens or updates the updater pull request only when a newer
  main build exists.
- Alert: Argo CD shows the failed sync or `Degraded` resource first, and a
  later good build leaves Application `mouseion` `Synced/Healthy` and clears
  the Healthchecks alert.
- Nothing arrives: the run lists show whether a run failed, was disabled, was
  delayed or was not needed, with no unvalidated change made to the pins.

## Hard stops

- Do not go back unless both charts print both migration annotations and both
  values are equal. If `app-migrations` differs, if only `river-version`
  differs, or if either chart lacks the annotations (`unknown`, as releases
  do), never restore earlier pins; fix forward.
- Never run an older Mouseion against a newer schema, and never use the
  database restore as a first response. The last resort loses later learner
  data; follow K6 and its hard stops.
- Every pause, go back and resume is a reviewed pull request through
  `alexandria-platform` `main` with `validate` passing and branch protection
  intact. Never edit live cluster resources or push pins or `follow` directly
  to `main`. Never let anything change `follow` or the dictionary pin
  automatically.
- Never use registry credentials for the chart reads. Keep `DOCKER_CONFIG`
  empty and remove the temporary directory; never put credentials in a file or
  a command.
- Never commit tokens, kubeconfigs, Secret values, Vault values or learner data
  to Git, logs or evidence.

## Rollback or rebuild

- If a pause pull request is merged by mistake while a build is deploying, open
  another pause pull request at once; `hold` stops future updater changes, and
  the already merged pins are undone only by a Go back that passes the
  annotation hard stop.
- If a resume pull request is merged while `hold` is still needed, open a pause
  pull request again and close any updater pull request.
- If the go-back deployment is unhealthy, fix forward with a new Mouseion main
  build. Use the database last resort only when the schema has moved or the
  failure cannot be fixed forward; if the cluster itself needs rebuilding,
  follow [rollback or rebuild](rollback-or-rebuild.md).
- If the updater workflow keeps failing, fix it through a reviewed platform
  pull request. Do not bypass `validate` or edit pins by hand outside a normal
  pull request.

## Retained evidence

Record in a dated file under `docs/evidence/platform/` committed through a
reviewed pull request: the UTC times and reason, the pull request numbers and
merge commits for pause, go back, resume, and each closed updater pull request;
the running and target chart versions, their `app-migrations` and
`river-version` annotation values (or that they were absent, so `unknown`), and
the decision; the `validate_repository.py all` and `validate` results; Argo CD's
sync and health results and Pod readiness; for an alert, when it arrived, what
Argo CD showed first, the failing version or commit, and the later good build
that cleared it; for missing updates, the failed or disabled workflow runs and
their cause; and, if used, the restore point `T`, snapshot IDs, the B4 path,
the schema version before and after, and the measured data loss. Never record
tokens, kubeconfigs, Secret values, Vault values or learner data.
