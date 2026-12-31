# Pause Mouseion updates and go back

This runbook pauses automatic Mouseion deployment, goes back to an earlier
build, restores the database as a last resort, resumes updates, and says where
to look when an alert arrives or nothing does. It covers `LIFE-05` and `LIFE-11`
and follows [ADR 0017](../adr/0017-mouseion-deploys-itself.md) §3: `follow:
hold` stops the updater, going back is one pull request that restores earlier
pins and sets `hold`, and going back is unsafe across a migration.

Run the platform steps from the trusted control machine in a clean
`alexandria-platform` checkout on `main`. The end-to-end readiness gate runs in
a clean `alexandria-infra` checkout on `main`.

## Prerequisites

- The trusted control machine with a clean
  `/home/justin/Code/alexandria-platform` checkout on `main`, `git`, `gh` signed
  in, and `helm`. No registry credential is needed: chart reads use an empty
  `DOCKER_CONFIG` and are anonymous.
- A clean `/home/justin/Code/alexandria-infra` checkout on `main` for the
  end-to-end `MouseionReady` gate, with its
  [prerequisites](../validation/README.md#mouseionready-prerequisites) and the
  [read-only cluster credential](readonly-credential.md).
- A signed-in Argo CD session at `https://argocd.apps.justinhayes.me` with the
  operator's GitHub account, and `kubectl` with the admin kubeconfig
  `~/.kube/config` and context `alexandria-talos`. For the CLI, sign in as in
  [Sign in from the command line](argocd-oauth-app.md#sign-in-from-the-command-line).
- Access to `alexandria-platform` to open, close and merge pull requests, and
  to start `update-mouseion.yml` by hand. Every change still passes the normal
  `validate` check and branch protection.
- Access to Healthchecks.io to read the Mouseion check and the updater check,
  and to GitHub to read workflow runs.
- For going back, the earlier pin values in `alexandria-platform` Git history,
  the Argo CD application state and running Pod image digests, and both chart
  versions to compare. For the last resort, the prerequisites of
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
  `web.digest` and `nlp.digest`. It never changes `follow` or `dictionary`. A
  comment-only change in these files alters no pin value and deploys nothing;
  any other change in them is refused.
- `alexandria-platform` `.github/workflows/update-mouseion.yml`, started by
  dispatch from Mouseion's main build, by every push to `main`, every 10 minutes
  as a backup, and by hand: on `follow: hold` it changes nothing;
  on `follow: main` it pins the newest Mouseion main build in one pull request
  from `automation/mouseion` and enables auto-merge. It writes with a
  [GitHub App](mouseion-updater-app.md), so `validate` starts from the pull
  request by itself. A newer build replaces an open pull request's content, and
  each run reconciles that pull request and auto-merge when a newer build
  exists. A run that finds the pins current, or `follow: hold`, sends success to
  the [updater check](mouseion-starter-app.md#the-updater-check).
- Mouseion's `.github/workflows/main-build.yml` publishes each main build as
  `0.0.0-main.<run>.<attempt>`. Main-build charts carry the annotations
  `io.github.justin-hayes.mouseion/commit`,
  `io.github.justin-hayes.mouseion/app-migrations` and
  `io.github.justin-hayes.mouseion/river-version`; release charts carry none
  (ADR 0214 §1). After `verify` succeeds, its job `start-update` sends the
  updater check a start signal and dispatches the updater, with the
  [starter App](mouseion-starter-app.md).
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

It prints `follow: hold`. The updater now changes nothing on each run. Any open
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
sets `follow: hold`. Start from fresh `main`: a stale checkout or Argo CD
reconcile lag can hide a newer running build. Before choosing any pins,
identify what Argo CD actually applied or attempted and what images are
running:

```bash
cd /home/justin/Code/alexandria-platform
git switch main
git pull --ff-only
git fetch origin
git rev-parse origin/main
kubectl --context alexandria-talos -n argocd get application mouseion \
  -o jsonpath='{.status.sync.status}{" rev="}{.status.sync.revision}{" health="}{.status.health.status}{" operation="}{.status.operationState.phase}{"\n"}'
kubectl --context alexandria-talos -n mouseion get pods \
  -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.phase}{" "}{range .spec.containers[*]}{.name}{"="}{.image}{" "}{end}{"\n"}{end}'
kubectl --context alexandria-talos -n mouseion get events --sort-by=.lastTimestamp
```

Read the Application's sync status, sync revision and last operation (including
`Error` or `Failed`), and each Pod's name, phase and container image digests.
Compare the sync revision with `git rev-parse origin/main`; if they differ,
Argo CD may be behind or may have attempted a newer revision. A failed or
CrashLooping web Pod may already have run migrations before failing, so a
failed Pod does not prove the schema is unchanged. Match the applied or
attempted revision and the running web and NLP image digests against the pin
values in Git history. If they do not identify one unambiguous pin set, if a
Pod is missing, or if a sync or rollout is still in progress, provenance is
uncertain: hard stop and fix forward. Never take the chart version merely
pinned on local `main` as the running version without this check.

Read the pin values from Git history, current `origin/main` and the earlier
commit:

```bash
cd /home/justin/Code/alexandria-platform
git log --oneline -- workloads/mouseion/release.yaml \
  clusters/homelab/applications/mouseion.yaml validation/catalog.json
git show origin/main:workloads/mouseion/release.yaml
git show origin/main:clusters/homelab/applications/mouseion.yaml
git show origin/main:validation/catalog.json
git show <earlier-commit>:workloads/mouseion/release.yaml
git show <earlier-commit>:clusters/homelab/applications/mouseion.yaml
git show <earlier-commit>:validation/catalog.json
```

Set `RUNNING_VERSION` to the chart version whose applied or attempted build you
identified above, and `TARGET_VERSION` to the earlier chart version whose pins
will be restored. Show each chart's metadata anonymously with an empty
`DOCKER_CONFIG`. At writing, published releases `2.1.1` and `2.1.0` have no
annotations, so the hard stop below applies today.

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

- provenance is uncertain, or either chart lacks either annotation (`unknown`,
  as releases do): do not go back; fix forward;
- both charts have both annotations and both values are equal: no migrations
  were added, so going back is safe;
- `app-migrations` differs: the applied or attempted build added migrations; do
  not go back; fix forward;
- only `river-version` differs: may add migrations; do not go back; fix
  forward.

Only when provenance is certain and the comparison shows no migrations were
added, start from fresh `main`, create `go-back-mouseion`, restore exactly these
pins in the three files from the earlier commit, keep `dictionary` unchanged,
and set `follow: hold`:

- `clusters/homelab/applications/mouseion.yaml`: the chart source
  `targetRevision`;
- `validation/catalog.json`: Mouseion's `chart.version`;
- `workloads/mouseion/release.yaml`: `chart.version`, `chart.digest`,
  `web.digest` and `nlp.digest`, together with `follow: hold`.

These are all six value occurrences in the three files. Validate, commit and
open the pull request:

```bash
cd /home/justin/Code/alexandria-platform
git switch main
git fetch origin
git switch -c go-back-mouseion origin/main
# edit the six pin values in the three files and set follow: hold
python3 scripts/validate_repository.py all
git add workloads/mouseion/release.yaml \
  clusters/homelab/applications/mouseion.yaml validation/catalog.json
git commit -m "build(mouseion): go back to <target-chart-version> and hold updates"
git push -u origin HEAD
gh pr create --base main --head go-back-mouseion --title "Go back to Mouseion <target-chart-version> and hold updates" \
  --body "Restores the earlier Mouseion pins and sets follow: hold."
gh pr checks go-back-mouseion --watch
```

Right before merging, recheck what Argo CD applied or attempted and repeat the
Application, Pod and chart annotation comparison against fresh `origin/main`.
If the applied or attempted revision, running digests or comparison has changed,
or provenance is no longer certain, do not merge; fix forward. Only when every
check has passed and the recheck still allows the rollback:

```bash
cd /home/justin/Code/alexandria-platform
gh pr merge go-back-mouseion --squash
git switch main
git pull --ff-only
git rev-parse HEAD
grep 'targetRevision:' clusters/homelab/applications/mouseion.yaml
```

Wait for Argo CD to reconcile that merge revision. A one-off earlier
`Synced/Healthy` from the old revision does not prove the rollback took effect:
check that the Application's sync revision is the merge commit, health is
`Healthy`, and the running web and NLP image digests match the target pins.

```bash
cd /home/justin/Code/alexandria-platform
grep -E '^  (version|digest):' workloads/mouseion/release.yaml
kubectl --context alexandria-talos -n argocd get application mouseion \
  -o jsonpath='{.status.sync.status}{" rev="}{.status.sync.revision}{" health="}{.status.health.status}{"\n"}'
kubectl --context alexandria-talos -n mouseion get pods \
  -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.phase}{" "}{range .spec.containers[*]}{.name}{"="}{.image}{" "}{end}{"\n"}{end}'
```

The Application must print `Synced` and `Healthy` with revision equal to the
go-back merge commit, that commit's `targetRevision` must be the target chart
version, and Mouseion's web and NLP Pods must be Running and Ready with images
matching the target digests. If they do not, do not call the rollback safe; fix
forward or use the last resort when its hard stops allow.

### Last resort: restore the database

Restoring the database is the last resort, used only after a migration has run
or when a failure cannot be fixed forward. It returns the database and
Mouseion's files to a time before the deployment, and every learner change
written after that restore point is lost. It is never the first response. The
order below keeps the failed build from starting, tears nothing down by hand,
and starts only a validated earlier version after the restored pair passes
`check-objects`. Follow the hard stops here and in
[K6: restore Mouseion's files and database together](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together)
and [PostgreSQL backup and recovery](../postgresql/backup-and-recovery.md).

1. **Identify the applied or attempted build** and its running web and NLP
   digests as in Go back, and record the schema version with K6 step 1 if
   `db01` can still be read.

2. **Select and validate the earlier pins before restoring.** From Git history
   choose the pin set deployed before the failing build, the one that produced
   the restore point, and read all six pin values as in Go back. Show both
   charts' annotations as in Go back. Both charts must have both annotations.
   If `app-migrations` or only `river-version` differs, a migration may have
   run and a plain Go back is unsafe; restoring the database to before the
   deployment is then the only safe return. If both values are equal, no
   migration lies between them; use Go back unless data must also be restored.
   If either chart lacks either annotation (`unknown`), or the applied or
   attempted chart, the restore point or the target pin set cannot be matched
   without doubt, hard stop: do not restore or start an earlier version; fix
   forward. Confirm the earlier chart is compatible with the restored schema:
   K6 step 6 must print `<version>|f`, no newer than the schema recorded before
   the deployment, and the target chart must not require a migration older than
   that schema. A dirty flag, a newer schema, or a mismatch is a hard stop:
   leave Mouseion stopped and fix forward.

3. **Keep the failed build from starting.** First follow Pause automatic updates
   (`follow: hold`) and close any open `automation/mouseion` pull request. Then
   follow K6's
   [Stop Mouseion](../garage/backup-and-recovery.md#stop-mouseion): open,
   validate and merge the pull request that removes Application `mouseion`,
   confirm the deletion in Argo CD, and wait until the Application prints
   `Error from server (NotFound)` and namespace `mouseion` prints
   `No resources found in mouseion namespace.`. The failed build can no longer
   start or restart. Do not make earlier pins deployable before the restore:
   while the Application is absent, set the earlier `chart.version`,
   `chart.digest`, `web.digest` and `nlp.digest` in
   `workloads/mouseion/release.yaml`, keep `follow: hold` and `dictionary`
   unchanged, validate and merge that pull request. Leave the Application and
   its catalog entry absent until the start step.

   ```bash
   cd /home/justin/Code/alexandria-platform
   git switch main
   git fetch origin
   git switch -c restore-mouseion-pins origin/main
   # set follow: hold and the earlier chart, web and nlp pins in release.yaml
   python3 scripts/validate_repository.py all
   git add workloads/mouseion/release.yaml
   git commit -m "build(mouseion): pin earlier Mouseion before restore"
   git push -u origin HEAD
   gh pr create --base main --title "Pin earlier Mouseion before restore" \
     --body "Pins the earlier Mouseion release before restoring the database."
   gh pr checks restore-mouseion-pins --watch
   ```

   Only when every check has passed:

   ```bash
   cd /home/justin/Code/alexandria-platform
   gh pr merge restore-mouseion-pins --squash
   ```

4. **Restore the data with Mouseion stopped.** Follow K6 steps 4 to 7: restore
   PostgreSQL with
   [B4: restore](../postgresql/backup-and-recovery.md#b4-restore) and its
   matching data path, restore Garage files to the same restore point `T`,
   check the schema with K6 step 6, and run `check-objects` with K6 step 7. K6
   step 7 reads the web digest from `workloads/mouseion/release.yaml`, which now
   pins the earlier target. Every hard stop in K6 and B4 applies; if the schema
   is dirty or newer, or `check-objects` fails, leave Mouseion stopped and fix
   forward.

5. **Start the compatible version.** Open a reviewed `start-mouseion` pull
   request that reverts the Stop Mouseion pull request as K6
   [Start Mouseion](../garage/backup-and-recovery.md#start-mouseion) describes,
   resolving conflicts by restoring the removed declarations while keeping
   later changes. It must restore Application `mouseion` and its catalog entry
   with the target chart version: set the chart source `targetRevision` in
   `clusters/homelab/applications/mouseion.yaml` and Mouseion's `chart.version`
   in `validation/catalog.json` to the earlier target, and keep the earlier
   pins and `follow: hold` in `workloads/mouseion/release.yaml` unchanged.
   Validate, merge, then wait for Argo CD to reconcile and verify as in Go back
   that the Application is `Synced/Healthy` on that merge revision and the
   running chart version and web and NLP digests match the earlier target pins.
   Then run K6 step 9 and the readiness report in step 10.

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

The merge itself starts an updater run, which resumes with the newest main
build. It opens or updates one pin pull request, which still passes `validate`
and branch protection.

### Deploy now

Mouseion's main build starts the updater by itself. To start it by hand (only
with `follow: main`; on `follow: hold` it exits without changing anything):

```bash
cd /home/justin/Code/alexandria-platform
gh workflow run update-mouseion.yml --repo justin-hayes/alexandria-platform --ref main
gh run list --repo justin-hayes/alexandria-platform \
  --workflow update-mouseion.yml --limit 5
```

The run compares the published main builds with the pins. If a newer build
exists, it rebuilds `automation/mouseion` from current `main`, pushes only when
needed, opens or updates one pull request and enables auto-merge. The pull
request starts `validate`, which must still pass; nothing bypasses the check.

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

Identify the applied or attempted build and its chart annotations as in Go back
and compare them before considering a return. A failed web Pod may already have
run migrations before failing. Do not go back when the comparison is unknown,
provenance is uncertain, or the comparison shows added or possible migrations;
fix forward. While `follow: main`, a later good main build is published and
pinned and repairs the failure with no extra steps. When Argo CD reports
`Synced` and `Healthy`, its success report clears the Healthchecks alert. If
updates are on hold, resume only once the fix is ready.

### When the updater check alerts

An alert from the updater check means that Mouseion published a main build and
no updater run within an hour found it pinned on the platform's `main`. The
Mouseion check can stay green. Find the step that stopped, as in When nothing
arrives:

1. the job `start-update` of that main-build run: it sends the start signal and
   dispatches the updater, so a failure there may mean the updater never
   started;
2. the updater runs since then, in `alexandria-platform`;
3. the `automation/mouseion` pull request: its `validate` run and whether it
   merged.

Fix the cause, then use Deploy now. The alert clears by itself on the next
updater run that finds the pins current or `follow: hold`, including the run
that the pin pull request's merge starts. If the pins are current and the check
still alerts, start the updater by hand once.

### When nothing arrives

A merge to Mouseion's `main` may not reach the cluster. Check the workflow runs
in both repositories before changing anything. A failed updater run usually
notifies nobody; the updater check reports only a build not pinned within an
hour:

```bash
gh workflow list --all --repo justin-hayes/mouseion
gh workflow list --all --repo justin-hayes/alexandria-platform
gh run list --repo justin-hayes/mouseion --workflow main-build.yml --limit 10
gh run list --repo justin-hayes/alexandria-platform \
  --workflow update-mouseion.yml --limit 10
gh pr list --repo justin-hayes/alexandria-platform \
  --head automation/mouseion --state open
```

`gh workflow list --all` includes disabled workflows; without `--all` a
disabled workflow is hidden. Scope every run read to its repository. Read a
failed run's jobs and log with:

```bash
gh run view <run-id> --repo justin-hayes/mouseion \
  --json jobs --jq '.jobs[] | "\(.name) \(.conclusion)"'
gh run view <run-id> --repo justin-hayes/mouseion --log-failed
```

Use `--repo justin-hayes/alexandria-platform` and
`--workflow update-mouseion.yml` for the updater run.

- A failed or disabled `main-build.yml` in `justin-hayes/mouseion` does not
  always mean nothing was published: `verify` runs after `publish`, so a failed
  `verify` job leaves the images and chart published. Check the run's `plan`,
  check, `publish` and `verify` job results and the `publish` log before
  concluding. Only when `publish` did not push anything, or `plan` reported
  nothing to publish, is nothing published. A documentation-only merge that
  changed neither image nor chart publishes nothing; its run succeeds with only
  the plan job and the later jobs are skipped (ADR 0214 §2).
- A failed or disabled `update-mouseion.yml` in
  `justin-hayes/alexandria-platform` means that run did not update the pins.
  Check `follow` on `main` is `main`, that the updater opened or updated the
  `automation/mouseion` pull request, and that the `validate.yml` run of that
  pull request exists and passed before concluding:

  ```bash
  gh run list --repo justin-hayes/alexandria-platform \
    --workflow validate.yml --event pull_request \
    --branch automation/mouseion --limit 5
  ```

  Scheduled runs can be many hours late, so they are only a backup; the target
  is deployment within an hour of publication. If `start-update` failed, check
  the starter App's key and installation as in
  [GitHub App that starts the Mouseion updater](mouseion-starter-app.md). If the
  step `Create the updater App token` failed, check the App's key and
  installation as in
  [GitHub App for the Mouseion updater](mouseion-updater-app.md). Start the
  updater by hand with Deploy now after fixing a failure.

## Expected results

- Pause: `follow: hold` is merged on `main`, any open `automation/mouseion`
  pull request is closed, and updater runs do nothing and create no commit or
  pull request.
- Go back: the annotation command prints both charts' metadata with an empty
  `DOCKER_CONFIG`; Argo CD's applied or attempted revision and the running web
  and NLP digests identify one unambiguous pin set; only when both charts have
  both annotations and both values are equal are the six pin values in the three
  files restored alongside `follow: hold`; `validate_repository.py all` and the
  `validate` check pass; the pre-merge recheck still allows it; after the merge
  Argo CD shows Application `mouseion` `Synced/Healthy` on the go-back merge
  revision with the running chart version and web and NLP digests matching the
  target pins. Today releases `2.1.0` and `2.1.1` carry no annotations, so the
  comparison is unknown and the hard stop applies.
- Last resort: the applied or attempted build and the target earlier pins are
  identified and their annotations validated; updates are on hold; Application
  `mouseion` is deleted and no Mouseion Pod runs before the restore; PostgreSQL
  and Garage are restored from one common restore point before the deployment;
  the K6 schema and `check-objects` checks pass with the earlier pins; Mouseion
  then starts on the earlier target with `Synced/Healthy`, and learner data
  written after that point is gone; updates stay on hold until resumed.
- Resume: `follow: main` is merged, and the updater run that the merge starts
  pins the newest main build in one pull request with passing checks.
- Deploy now: the `update-mouseion.yml` run starts; on `hold` it does nothing,
  and on `main` it opens or updates the updater pull request only when a newer
  main build exists.
- Alert: Argo CD shows the failed sync or `Degraded` resource first, and a
  later good build leaves Application `mouseion` `Synced/Healthy` and clears
  the Healthchecks alert.
- Updater check: the stopped step is found, and the next run that finds the
  pins current clears the alert.
- Nothing arrives: `gh workflow list --all` shows disabled workflows, and the
  scoped run lists and job results show whether a run failed, was disabled, was
  delayed or was not needed, including whether `publish` ran before a failed
  `verify` and whether the updater pull request and its `validate` run
  exist, with no unvalidated change made to the pins.

## Hard stops

- Provenance must be certain before any go back: Argo CD's applied or attempted
  revision and the running web and NLP image digests must match one unambiguous
  pin set in Git history. If they do not, or a sync, rollout or failed Pod leaves
  the applied build unclear, do not go back; fix forward.
- Do not go back unless both charts print both migration annotations and both
  values are equal. If `app-migrations` differs, if only `river-version`
  differs, if either chart lacks the annotations (`unknown`, as releases do), or
  if provenance is uncertain, never restore earlier pins; fix forward. Repeat
  the check right before merging and after the merge; if the running build or
  comparison changes, stop and never call the rollback safe.
- Never run an older Mouseion against a newer schema, and never use the
  database restore as a first response. The last resort loses later learner
  data; follow K6 and its hard stops. Before restoring, select and validate
  earlier pins and keep the failed build from starting; after restoring, start
  only the validated earlier pins. If the annotations are unknown, the restored
  schema is dirty or newer than recorded, or `check-objects` fails, leave
  Mouseion stopped; fix forward.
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

After a hard-gate failure of a planned Mouseion change, `LIFE-05` allows one
source-level corrective attempt or 60 minutes of diagnosis, whichever comes
first. Then restore the safe declaration: keep or set `follow: hold`, and
restore the previous pins only when the migration comparison in Go back allows;
after a migration the hard stop remains, so fix forward or use the last resort.
Rerun the local gates (`python3 scripts/validate_repository.py all` in
`alexandria-platform`, and the repository checks in `alexandria-infra` when its
declarations changed) and the end-to-end gates (in a clean `alexandria-infra`
checkout on `main`, `python3 scripts/verify_platform.py --verdict MouseionReady`
with its [prerequisites](../validation/README.md#mouseionready-prerequisites)
and the [read-only credential](readonly-credential.md)) before trying again.

- If a pause pull request is merged by mistake (for example while a build is
  deploying), undo it with the Resume procedure (`follow: main`); never open
  another pause pull request. The already merged pins are undone only by a Go
  back that passes the annotation hard stop.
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
for go back, the Argo CD sync revision, operation state and Pod names and image
digests that proved the applied or attempted build, the pre-merge recheck, and
the post-merge sync revision and running digests that proved the rollback; the
running and target chart versions, their `app-migrations` and `river-version`
annotation values (or that they were absent, so `unknown`), and the decision;
the `validate_repository.py all` and `validate` results; Argo CD's sync and
health results and Pod readiness; for an alert, when it arrived, what Argo CD
showed first, the failing version or commit, and the later good build that
cleared it; for missing updates, the `--all` workflow lists, the scoped run and
job results including `publish` versus `verify`, and the updater pull request
and its `validate` run; and, if used, the earlier target pin
selection and annotation decision, the stop, pin and start pull requests, the
restore point `T`, snapshot IDs, the B4 path, the schema version before and
after, the `check-objects` result, and the measured data loss. Never record
tokens, kubeconfigs, Secret values, Vault values or learner data.
