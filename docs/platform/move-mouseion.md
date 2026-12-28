# Move Mouseion to the cluster and back

This runbook moves live Mouseion from Compose on the Compose host (which is also
the trusted control machine) to the Kubernetes cluster at
`https://mouseion.apps.justinhayes.me`, and says how to go back. It is followed
once, during the move, from start to finish. It covers `LIFE-04`, `LIFE-05`, and
`LIFE-11`, and reflects ADR 0013 §3 and §4: Compose and the cluster never run
together, the way back is Compose while both use the same schema, and the outage
limit is 60 minutes.

The Compose stack keeps serving readers until its `web` and `nlp` services stop.
Its `tailscale` sidecar stays in place. The cluster takes over after the prepared
pull request is merged, and NLP may finish downloading models after the web
server is ready. If a check fails and one fix or 60 minutes does not solve it, go
back.

## Prerequisites

- The trusted control machine, which is also the Compose host, with:
  - a clean `/home/justin/Code/alexandria-infra` checkout on `main`, `python3`,
    `kubectl`, `curl`, `git`, `gh` signed in, `docker` with the live Compose
    project, and `argocd` if the CLI is used;
  - the [read-only cluster credential](readonly-credential.md) issued and
    unexpired at `~/.kube/alexandria-readonly.config`, and the admin kubeconfig
    `~/.kube/config` with context `alexandria-talos`;
  - a clean `/home/justin/Code/alexandria-platform` checkout on `main`, for the
    way back;
  - the Mouseion checkout at `/home/justin/Code/mouseion`, with the live `.env`
    and built images, running Compose `web` and `nlp`;
  - SSH access to `db01` (`192.168.0.15`) and `obj01` (`192.168.0.16`) with
    passwordless `sudo`, and the passphrase-protected SSH key loaded in the
    agent as in [build spec](../spec/build-spec.md), for the database archive and
    object-store snapshot commands.
- A signed-in Argo CD session at `https://argocd.apps.justinhayes.me` with the
  operator's GitHub account. For the CLI, sign in as in
  [Sign in from the command line](argocd-oauth-app.md#sign-in-from-the-command-line).
- The operator's computer, phone and each reading Device, to open the smoke
  address and to test the new Mouseion address.
- Access to Healthchecks.io to read the five-minute checks of `db01` and `obj01`.
- A UTC clock and a private scratch directory under `~/.cache/scratch/`
  outside Git. The outage limit is 60 minutes from stopping Compose (`LIFE-05`).

## Authoritative inputs

- [ADR 0013](../adr/0013-mouseion-runs-on-the-cluster.md) §3 and §4: Mouseion
  becomes `active`; `MouseionReady` requires `mouseion-active`,
  `mouseion-deployed` and `mouseion-serving` beside the `PlatformReady` gates;
  the old and new servers never run together; the way back is Compose while both
  use the same schema; no newer Mouseion release is deployed until the move is
  accepted; the outage limit is 60 minutes.
- The prepared draft pull request
  [alexandria-platform#68](https://github.com/justin-hayes/alexandria-platform/pull/68),
  titled `Activate Mouseion on the cluster (do not merge before the move)`, from
  platform ticket
  [alexandria-platform#66](https://github.com/justin-hayes/alexandria-platform/issues/66).
  It is opened against `main` from `spec/4453-move-mouseion`, stays a draft and
  unmerged until this move, and its title ends with
  `(do not merge before the move)`. It carries:
  - `clusters/homelab/applications/mouseion.yaml`: Application `mouseion` in
    project `mouseion`, namespace `mouseion`, sync wave `15`, with
    `Prune=confirm` and the `resources-finalizer.argocd.argoproj.io` finalizer;
  - `workloads/mouseion/route.yaml`: the `HTTPRoute` `mouseion` for
    `mouseion.apps.justinhayes.me` to Service `mouseion-web` port `8080`;
  - `components/mouseion-boundary/namespace.yaml`: lifecycle `active` and
    `alexandria.io/gateway-access: "true"`;
  - `workloads/mouseion/release.yaml` and `workloads/mouseion/values.yaml`: the
    exact chart version, digests and the one values copy. At writing the release
    pin is chart `2.1.1` (tag `v2.1.1`), with the dictionaries version
    `14-2026-10-30`; `tests/test_validate_repository.py` mirrors the pin as
    `MOUSEION_RELEASE`.
- `/home/justin/Code/mouseion` at the commit live Compose runs; `v2.1.1` was
  built from `eec9059bf6d3955fdbc8c7592ce448b6ca6ab109` at writing. The
  Compose stack uses `compose.yaml`, `compose.external-db.yaml`,
  `compose.external-s3.yaml` and the temporary `compose.override.yaml`; `.env`
  selects them with `COMPOSE_FILE` and holds `MOUSEION_PUBLIC_URL`, the external
  database and object-store settings. `.env` and `compose.override.yaml` never
  enter Git, and the request-timing override is not carried over.
- `docs/validation/readiness-allowlist.json` in `alexandria-infra`:
  `PlatformReady` has no entries; until move day `MouseionReady` allows only
  `mouseion-active`, `mouseion-deployed` and `mouseion-serving`, each naming
  [alexandria-infra#308](https://github.com/justin-hayes/alexandria-infra/issues/308).
  After the move checks pass on move day, those three entries are removed so
  `MouseionReady` has an empty allowlist and is granted (`alexandria-infra#308`).
- `scripts/verify_platform.py` at the current `alexandria-infra` revision, run
  from `/home/justin/Code/alexandria-infra` with the
  [read-only credential](readonly-credential.md). `LIFE-05` in
  [the platform specification](../spec/k3s-platform.md) gives the one-fix or
  60-minute rule.
- The data-service procedures:
  [PostgreSQL backup and recovery](../postgresql/backup-and-recovery.md)
  (pgBackRest on `db01`) and
  [Garage backup and recovery](../garage/backup-and-recovery.md) (restic on
  `obj01`, a snapshot every 15 minutes with UTC snapshot times, and the
  five-minute health checks). The restore point is the UTC time recorded before
  the outage.

## Commands

### Before the outage

Nothing changes in this phase. If a check fails, stop.

#### 1. Readiness

From the trusted control machine, in the `alexandria-infra` checkout:

```bash
cd /home/justin/Code/alexandria-infra
git switch main
git pull --ff-only
git status --short
python3 scripts/verify_platform.py --verdict PlatformReady
python3 scripts/verify_platform.py --verdict MouseionReady
```

`git status --short` prints nothing. `PlatformReady` ends with
`PlatformReady: granted` and exits 0. `MouseionReady` ends with
`MouseionReady: withheld` and exits 1, with exactly three `FAIL` lines:
`mouseion-active`, `mouseion-deployed` and `mouseion-serving`, each ending
`[allowlisted: https://github.com/justin-hayes/alexandria-infra/issues/308]`.
Every other gate is `PASS`. Any other failure, an error, or an allowlisted gate
that passes stops the move; do not edit the allowlist during the outage.

#### 2. Smoke address, health checks, and operator devices

Check the cluster's smoke address from the trusted control machine:

```bash
curl -sS -o /dev/null -w '%{http_code} %{ssl_verify_result}\n' https://smoke.apps.justinhayes.me/
```

It prints `404 0`: HTTP 404 and certificate verification result 0. Then open
`https://smoke.apps.justinhayes.me` in a browser on the operator's computer, on
the operator's phone and on each reading Device. Each must show the 404 with a
trusted certificate and no warning.

In Healthchecks.io, both five-minute checks, for `db01` and `obj01`, are green.
Stop if either check is failing, late, or cannot be read.

#### 3. Release comparison

Read the prepared pull request and the release pin it carries:

```bash
cd /home/justin/Code/alexandria-infra
gh pr view 68 --repo justin-hayes/alexandria-platform --json number,title,state,isDraft,baseRefName,headRefName
gh api 'repos/justin-hayes/alexandria-platform/contents/workloads/mouseion/release.yaml?ref=spec/4453-move-mouseion' -H 'Accept: application/vnd.github.raw'
```

The first prints `"number": 68`, `"state": "OPEN"`, `"isDraft": true`,
`"baseRefName": "main"`, `"headRefName": "spec/4453-move-mouseion"` and the
title `Activate Mouseion on the cluster (do not merge before the move)`. The
second prints `release.yaml`; its `chart.version` is the release to compare. At
writing it is `2.1.1`, so the tag is `v2.1.1`.

In the Mouseion checkout, compare the checkout commit with that pinned tag:

```bash
cd /home/justin/Code/mouseion
git rev-parse HEAD
git rev-parse 'v2.1.1^{}'
git describe --tags --always HEAD
```

The first two print the same full commit hash; at writing both printed
`eec9059bf6d3955fdbc8c7592ce448b6ca6ab109`, and the third prints `v2.1.1`. If
they are equal, go on. If `HEAD` is newer than the tag (`git merge-base
--is-ancestor 'v2.1.1^{}' HEAD` succeeds), tag a new Mouseion release from
`HEAD` with a SemVer tag `vX.Y.Z` and push it (`git tag vX.Y.Z && git push
origin vX.Y.Z`), wait for the Release workflow to publish the chart, images and
digests, and update the pins in the prepared pull request:
`workloads/mouseion/release.yaml`, `workloads/mouseion/values.yaml` for the
dictionary, and `tests/test_validate_repository.py` `MOUSEION_RELEASE`. Run the
platform repository's own `python3 scripts/validate_repository.py all` in its
checkout, push, and repeat this comparison. If the commits differ in any other
way, stop.

#### 4. Restore point, migration version, database archive and object store snapshot

Record the restore-point time in a private scratch directory outside Git:

```bash
cd /home/justin/Code/alexandria-infra
install -d -m 0700 ~/.cache/scratch/move-mouseion
date -u +%FT%TZ | tee ~/.cache/scratch/move-mouseion/restore-point
```

Read the live database migration version and WAL archive state. The `.env` file
is sourced without printing it:

```bash
cd /home/justin/Code/mouseion
(
  set -a
  . ./.env
  set +a
  PGPASSWORD="$MOUSEION_DB_PASSWORD" psql \
    "host=$MOUSEION_DB_HOST port=5432 dbname=mouseion user=mouseion sslmode=verify-full sslrootcert=$MOUSEION_DB_CA_FILE" \
    -Atqc 'SELECT version, dirty FROM schema_migrations' \
    -c 'SELECT archived_count, last_archived_time, failed_count, last_failed_time FROM pg_stat_archiver'
)
```

The first line is the migration version and dirty flag; at writing it printed
`174|f`. Record the version and require `f` (clean); a dirty version stops the
move. The second line is the archive counter and last archived time; the last
archived time must be newer than the last change to Mouseion (an idle database
can show an older time), and `last_failed_time` must be older than
`last_archived_time` (at writing the last failure was on 2026-12-23, before the
last success). If either condition fails, stop and clear it before the outage.

On `db01`, confirm the pgBackRest stanza and read its newest backup and archive
(this operator check needs the SSH agent and `sudo`):

```bash
ssh justin@192.168.0.15 "sudo -u postgres pgbackrest --stanza=main info"
```

It reports `status: ok` for stanza `main`, lists the newest backup, and gives
the archived WAL range. Record the newest backup time and require the database
archive to be newer than the last change to Mouseion.

On `obj01`, list the newest `mouseion` object-store snapshots (same SSH and
`sudo`):

```bash
ssh justin@192.168.0.16 "sudo restic --repo /srv/garage-backup/restic \
  --password-file /etc/alexandria/object-restic-password --no-lock \
  snapshots --host obj01 --tag bucket=mouseion --json" |
  jq -r 'sort_by(.time) | .[-5:][] | "\(.time)  \(.short_id)"'
```

It prints the five newest snapshot times and short IDs. The newest is within 30
minutes, and the snapshot to rely on must be newer than the last change to
Mouseion. Record its UTC time and short ID with the restore point. If the
archive or snapshot is not newer than the last change, wait for the next timer
or stop before the outage.

### Move

#### 5. Stop Compose `web` and `nlp`

Record the outage start, then stop both Compose services. The `tailscale` sidecar
stays in place.

```bash
cd /home/justin/Code/mouseion
date -u +%FT%TZ | tee ~/.cache/scratch/move-mouseion/start
docker compose stop web nlp
docker compose ps --all --format '{{.Name}} {{.State}}' web nlp
```

`docker compose ps --all --format '{{.Name}} {{.State}}' web nlp` must show
`mouseion-web-1 exited` and `mouseion-nlp-1 exited`, not `running`. Hard stop:
never merge while either runs. If either still runs, do not go on.

#### 6. Merge the prepared pull request and wait for web

First check that all checks on the prepared pull request pass:

```bash
cd /home/justin/Code/alexandria-infra
gh pr checks 68 --repo justin-hayes/alexandria-platform --watch
```

Wait until every check passes. If any check fails, stop: do not mark the pull
request ready or merge it, and go to the Way back. Only when every check has
passed:

```bash
cd /home/justin/Code/alexandria-infra
gh pr ready 68 --repo justin-hayes/alexandria-platform
gh pr merge 68 --repo justin-hayes/alexandria-platform --squash
gh pr view 68 --repo justin-hayes/alexandria-platform --json state,mergeCommit --jq '{state, mergeCommit: .mergeCommit.oid}'
```

The last command shows `"state": "MERGED"` and the merge commit; record it.

Now wait for the web Pod to be ready:

```bash
kubectl --context alexandria-talos -n mouseion rollout status deployment/mouseion-web --timeout=15m
kubectl --context alexandria-talos -n mouseion get pods -o wide
```

The rollout ends with `deployment "mouseion-web" successfully rolled out`, and
the pod list shows a `mouseion-web-...` Pod `Running` and `1/1` Ready. A
`mouseion-nlp-...` Pod may still run its `provision` init container, or be
starting while it downloads models: web is ready without NLP. If the rollout
does not finish or no web Pod is Ready, go to the Way back.

#### 7. Check objects and the manual checks

Run `check-objects` in the web Pod. It reads the database and object store and
changes nothing; the web image entrypoint is `/mouseion-server`:

```bash
kubectl --context alexandria-talos -n mouseion exec deployment/mouseion-web -- /mouseion-server check-objects
```

It prints `checked N objects: 0 missing, 0 damaged` and exits 0. Any missing or
damaged object stops the move; go to the Way back.

Then check by hand, in this order:

1. Sign in at `https://mouseion.apps.justinhayes.me` with an existing account,
   and open a Book. The text loads and the certificate is trusted.
2. In Mouseion's **Devices & sync** page, add a Calibre library and note its
   login. In Calibre, point the Mouseion plugin at
   `https://mouseion.apps.justinhayes.me`, choose **Test connection**, and push a
   large EPUB from Calibre. The Book appears in Reading. Run `check-objects`
   again with the command above: it still reports `0 missing, 0 damaged`, and N
   has increased.
3. Wait for that Book's analysis to finish and for one LLM job to finish; the
   Activity page shows it Done. NLP may still be downloading its models.
4. In one KOReader Device, add an e-reader Device on Mouseion's **Devices &
   sync** page. In KOReader, point the Mouseion plugin at
   `https://mouseion.apps.justinhayes.me` with that Device login and choose
   **Test connection**; it succeeds.
5. Check that the web Service does not answer from another namespace. Run a
   temporary Pod in namespace `default`:

   ```bash
   kubectl --context alexandria-talos -n default run mouseion-refusal --rm -i --restart=Never \
     --image=registry.k8s.io/e2e-test-images/agnhost@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85 \
     --command -- /agnhost connect --timeout=5s mouseion-web.mouseion.svc.cluster.local:8080
   ```

   It must show `TIMEOUT` or `REFUSED` and exit non-zero; the web Service must
   not answer it, and no HTTP response is expected. If it connects, stop and go
   back. Confirm the Pod is gone (if it is still present, delete it):

   ```bash
   kubectl --context alexandria-talos -n default get pod mouseion-refusal
   kubectl --context alexandria-talos -n default delete pod mouseion-refusal --ignore-not-found
   ```

#### 8. Change addresses and sign in again

- In each KOReader Device, change the plugin server address, the progress sync
  custom server address and the OPDS catalog address to the new
  `https://mouseion.apps.justinhayes.me` addresses shown on the Devices page,
  keeping the Device credentials. A Device that was offline queues its reports;
  once its address is fixed, confirm the queued reports are sent, its Device card
  updates, and a new sync (for example **Test connection** or a progress sync)
  succeeds.
- In each Calibre library's plugin settings, change the Mouseion address to
  `https://mouseion.apps.justinhayes.me`, keeping the library login, and choose
  **Test connection**.
- Sign in again at `https://mouseion.apps.justinhayes.me` in each browser.

#### 9. Move-day success: empty the allowlist and prove `MouseionReady`

After steps 7 and 8 pass, the move has succeeded on the day of the move. In the
`alexandria-infra` checkout on `main`, remove `mouseion-active`,
`mouseion-deployed` and `mouseion-serving` from
`docs/validation/readiness-allowlist.json`, leaving `"MouseionReady": {}` (an
empty allowlist), and update the tests that still list those entries (in
particular `tests/test_verify_platform.py`). Run the repository checks on the
change:

```bash
cd /home/justin/Code/alexandria-infra
python3 scripts/validate_repository.py all
python3 -m unittest tests.test_verify_platform tests.test_platform_runbooks
```

Both exit 0. Commit the change through a reviewed pull request for
`alexandria-infra#308` and merge it. Then on `main`:

```bash
cd /home/justin/Code/alexandria-infra
git switch main
git pull --ff-only
python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
```

It ends with `MouseionReady: granted` and exits 0, with no allowlisted failure
and an empty allowlist. Record its UTC time and result as the move-day success
evidence for `alexandria-infra#308`. The move is not yet accepted: acceptance
requires a second `MouseionReady: granted` verdict at least seven days later,
which is recorded for acceptance in
[alexandria-infra#311](https://github.com/justin-hayes/alexandria-infra/issues/311).

## Expected results

- Before the outage: `PlatformReady: granted`; `MouseionReady: withheld` with only
  the three allowlisted gates; both data services' health checks are green;
  `https://smoke.apps.justinhayes.me` returns 404 with a trusted certificate from
  the control machine and on the operator's computer, phone and each reading
  Device; the prepared pull request is open, draft and not merged, with its title
  suffix; the Compose checkout commit equals the pinned release tag `v2.1.1` (or
  the newer release tagged and pinned before the move); the restore point, clean
  migration version, database archive and object store snapshot newer than the
  last change are recorded.
- At the start of the move: Compose `web` and `nlp` have exited, and the outage
  start time is recorded. After the merge, the web Pod is Ready without waiting
  for NLP; NLP later finishes downloading models.
- `check-objects` reports `0 missing, 0 damaged`; a large EPUB pushed through
  `https://mouseion.apps.justinhayes.me` is analyzed, one LLM job finishes, a
  KOReader connection succeeds, and the temporary Pod in namespace `default`
  gets `TIMEOUT` or `REFUSED` instead of an answer from the web Service.
- After step 8, each KOReader Device's queued reports are sent and a new sync
  succeeds, each Calibre library is on the new address and connects, and each
  browser is signed in again at the new address.
- The time from stopping Compose to the last check is under 60 minutes; if not,
  the Way back is used. No newer Mouseion release is deployed and no schema
  change is made until the move is accepted.
- On move day, after the move checks pass, the three `mouseion-active`,
  `mouseion-deployed` and `mouseion-serving` entries are removed from
  `docs/validation/readiness-allowlist.json` so `MouseionReady` has an empty
  allowlist, and `MouseionReady` ends with `MouseionReady: granted` (exit 0).
  That granted verdict is move-day success evidence, not acceptance.
- The move is accepted only after seven days with `MouseionReady` granted on the
  first (move) day and again at least seven days later. The second
  `MouseionReady: granted` verdict is recorded for acceptance in
  [alexandria-infra#311](https://github.com/justin-hayes/alexandria-infra/issues/311).

## Hard stops

- A precondition in the Before the outage phase fails: do not stop Compose and do
  not start the outage.
- Never merge while Compose `web` or `nlp` runs. Confirm both exited first. Never
  run Compose `web` or `nlp` together with cluster Mouseion.
- The rollout, `check-objects`, any manual check, or the refusal check fails
  after the merge: one fix or 60 minutes of outage, whichever comes first, then
  go to the Way back (`LIFE-05`). Never leave both servers running.
- After reverting, do not start Compose before Application `mouseion` is
  deleted, its deletion has been confirmed in Argo CD, and namespace `mouseion`
  has no Pod. Never remove the Argo CD finalizer or delete its resources by hand
  to skip prune confirmation.
- The way back checks the database migration version and dirty flag before
  starting Compose on either path. If the version has changed since the start or
  the flag is dirty, Compose may not run on it: never start Compose; fix forward,
  or restore both data services to the restore point. Never point Compose at a
  newer schema.
- Never deploy a newer Mouseion release and never change the schema until the
  move is accepted. Never commit
  `.env`, secret values, tokens, kubeconfigs, `talosconfig`, Vault values, the
  recovery bundle passphrase, tailnet names or addresses, or personal data to
  Git, logs or evidence.

## Rollback or rebuild

### Way back

The way back is Compose, on the same database and object store. It works while
both use the same schema, and no newer release is deployed and no schema change
is made before acceptance. Go back if a check fails and one fix or 60 minutes of
the outage, whichever comes first, does not solve it (`LIFE-05`).

If the activation pull request was never merged, skip steps 1, 2 and 5 and
continue from step 3. On either path, do step 3 before starting Compose and do
step 6 before declaring recovery complete.

1. Revert the activation pull request in `alexandria-platform`, but keep the
   `mouseion` AppProject source permission while Application `mouseion` is still
   live. Argo CD validates the Application against its project when it confirms
   the Application's deletion, so removing the project's
   `ghcr.io/justin-hayes/mouseion` source first would make the confirmation
   fail, as in [the Metrics Server rollback](rollback-or-rebuild.md#give-metrics-server-back-to-k3s).

   ```bash
   cd /home/justin/Code/alexandria-platform
   git switch main
   git pull --ff-only
   git switch -c revert-move-mouseion
   MERGE=$(gh pr view 68 --repo justin-hayes/alexandria-platform --json mergeCommit --jq .mergeCommit.oid)
   git revert --no-edit "$MERGE"
   git checkout "$MERGE" -- clusters/homelab/bootstrap/projects.yaml
   git commit --amend --no-edit
   python3 scripts/validate_repository.py all
   ```

   The checkout and amend revert the Application, route and namespace labels
   while leaving the `mouseion` project's `sourceRepos` entry
   `ghcr.io/justin-hayes/mouseion` in place. `validate_repository.py all` must
   exit 0 before pushing. If `git revert` reports a conflict, resolve it in the
   revert pull request by restoring the declaration from before the activation
   while keeping that project source permission and later unrelated changes;
   never merge with conflict markers, and never edit live resources instead.

   Push, open the pull request, and wait for its checks:

   ```bash
   cd /home/justin/Code/alexandria-platform
   git push -u origin revert-move-mouseion
   gh pr create --base main --title "Go back to Compose Mouseion" --body "Reverts the Mouseion activation merged in #68 except the mouseion project source permission, which stays until Application mouseion deletion is confirmed."
   gh pr checks revert-move-mouseion --watch
   ```

   All checks pass before merging; if a check fails, stop and fix it. Only then:

   ```bash
   cd /home/justin/Code/alexandria-platform
   gh pr merge revert-move-mouseion --squash
   git switch main
   git pull --ff-only
   ```

2. Confirm the deletion of Application `mouseion` in Argo CD. Deletion waits for
   that confirmation, so the revert alone does not stop Mouseion. In Argo CD at
   `https://argocd.apps.justinhayes.me`, open the `root` Application; the sync
   waits in Syncing with **Confirm Pruning**. Confirm it, then open the `mouseion`
   Application and confirm its deletion too. With the CLI signed in, the same
   confirmations are:

   ```bash
   argocd app confirm-deletion root
   argocd app confirm-deletion mouseion
   ```

   The `mouseion` project source kept in step 1 lets the second confirmation
   pass. Wait for the Application to disappear:

   ```bash
   cd /home/justin/Code/alexandria-infra
   kubectl --context alexandria-talos -n argocd get application mouseion
   ```

   It prints `Error from server (NotFound)`.

3. Before starting Compose on either path, confirm that namespace `mouseion` has
   no Pod and that the database schema is still clean and unchanged:

   ```bash
   cd /home/justin/Code/alexandria-infra
   kubectl --context alexandria-talos -n mouseion get pods
   ```

   It prints `No resources found in mouseion namespace.` Hard stop: do not start
   Compose before that. If any Pod remains, wait and repeat. Then read the
   migration version:

   ```bash
   cd /home/justin/Code/mouseion
   (
     set -a
     . ./.env
     set +a
     PGPASSWORD="$MOUSEION_DB_PASSWORD" psql \
       "host=$MOUSEION_DB_HOST port=5432 dbname=mouseion user=mouseion sslmode=verify-full sslrootcert=$MOUSEION_DB_CA_FILE" \
       -Atqc 'SELECT version, dirty FROM schema_migrations'
   )
   ```

   It prints `<version>|f`, with the same version recorded before the move and
   dirty flag `f` (clean). Hard stop: if the version has changed or the flag is
   `t`, do not start Compose. If it has changed, fix forward, or restore both
   data services to the restore point using
   [PostgreSQL backup and recovery](../postgresql/backup-and-recovery.md) and
   [Garage backup and recovery](../garage/backup-and-recovery.md).

4. Start Compose `web` and `nlp`, and check `check-objects` and sign-in:

   ```bash
   cd /home/justin/Code/mouseion
   docker compose up -d web nlp
   docker compose ps web nlp
   docker compose run --rm --no-deps web check-objects
   ```

   `docker compose ps web nlp` shows both services Up (web healthy);
   `check-objects` prints `checked N objects: 0 missing, 0 damaged`. Sign in at
   the old address in `.env` (`MOUSEION_PUBLIC_URL`), and open a Book.

   If step 8 had already changed client addresses, point every client back to
   the Compose address in `MOUSEION_PUBLIC_URL`: in each KOReader Device restore
   the plugin server address, progress sync custom server address and OPDS
   catalog address; in each Calibre library's plugin settings restore the
   Mouseion address; then sign in at that address in each browser. Signing in on
   the Compose server alone is not enough while a client still points at
   `https://mouseion.apps.justinhayes.me`; change every client back before
   declaring recovery complete.

5. Only if step 1 ran, remove the temporary `mouseion` project source permission
   in a follow-up `alexandria-platform` pull request now that the Application is
   gone. In `clusters/homelab/bootstrap/projects.yaml`, change the `mouseion`
   project's `sourceRepos` entry `ghcr.io/justin-hayes/mouseion` back to
   `oci://ghcr.io/justin-hayes/mouseion/chart` and restore its pre-activation
   description:

   ```bash
   cd /home/justin/Code/alexandria-platform
   git switch main
   git pull --ff-only
   git switch -c revert-mouseion-project
   ```

   Edit that file, then validate in the same checkout:

   ```bash
   cd /home/justin/Code/alexandria-platform
   python3 scripts/validate_repository.py all
   ```

   `validate_repository.py all` must exit 0 before pushing. Push, open the
   follow-up pull request, wait for its checks, and merge it:

   ```bash
   cd /home/justin/Code/alexandria-platform
   git push -u origin revert-mouseion-project
   gh pr create --base main --title "Restore the mouseion AppProject source" --body "Removes the temporary mouseion project source permission kept for the Application deletion confirmation."
   gh pr checks revert-mouseion-project --watch
   ```

   All checks pass before merging; if a check fails, stop and fix it. Only then:

   ```bash
   cd /home/justin/Code/alexandria-platform
   gh pr merge revert-mouseion-project --squash
   git switch main
   git pull --ff-only
   ```

6. On either path, rerun local validation and the applicable readiness gates
   before declaring recovery complete:

   ```bash
   cd /home/justin/Code/alexandria-infra
   git switch main
   git pull --ff-only
   python3 scripts/validate_repository.py all
   python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/
   python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
   ```

   `validate_repository.py all` exits 0; `PlatformReady` ends with
   `PlatformReady: granted` and exits 0; `MouseionReady` ends with
   `MouseionReady: withheld` and exits 1, with exactly the three allowlisted
   `FAIL` lines `mouseion-active`, `mouseion-deployed` and `mouseion-serving`.
   Any other result stops: fix the declaration and repeat this step before
   declaring recovery complete. The two `--report` outputs are the `LIFE-03`
   sanitized recovery reports; commit them and the failed-move evidence as
   described in the next section.

Record a failed move as evidence as in the next section; the move ticket stays
open.

## Retained evidence

Commit, through a reviewed pull request, a dated file
`docs/evidence/platform/<UTC date>-move-mouseion.md` (`LIFE-04`). It records the
UTC date and times: the restore point, Compose stop and outage start, merge
commit, web Pod ready, each check, and finish; the outage length; revisions and
pins (`alexandria-infra` and `alexandria-platform` commits, Mouseion commit and
release tag, chart version and image digests, dictionary version and digest);
the database migration version before and after, the newest database archive
time, the newest object-store snapshot time and short ID; the `PlatformReady`
and `MouseionReady` results before the move; the smoke and operator-device
results; the rollout and `check-objects` summaries; every manual check, including
the KOReader queued-report and new-sync result and the temporary-Pod refusal; the
address changes and browser sign-ins; the move-day removal of the three
allowlist entries and the `MouseionReady: granted` result with the empty
allowlist; every hard gate; and, for a failed move, the reason and the way-back
results, including the local validation, the recovered `PlatformReady: granted`
and `MouseionReady: withheld` results (`mouseion-active`, `mouseion-deployed`
and `mouseion-serving` allowlisted), client-address restoration and the
committed sanitized recovery reports. The seven-day acceptance evidence in
`alexandria-infra#311` records both the move-day `MouseionReady: granted` verdict
and the second `MouseionReady: granted` verdict at least seven days later. If a
generated verifier report is committed,
commit only the sanitized report written by `verify_platform.py --report` under
`docs/evidence/platform/`.

Never record secret values, tokens, kubeconfig or `talosconfig` contents, `.env`
contents, Vault values, the recovery bundle passphrase, tailnet names or
addresses, or names of people or devices. After the evidence is committed,
remove the private working files:

```bash
rm -rf ~/.cache/scratch/move-mouseion
```
