# Move Mouseion to the cluster and back

This runbook moves live Mouseion from Compose on the Compose host (which is also
the trusted control machine) to the Kubernetes cluster at
`https://mouseion.apps.justinhayes.me`, and says how to go back. It is followed
once, during the move, from start to finish. It covers `LIFE-04`, `LIFE-05`, and
`LIFE-11`, and reflects ADR 0013 §3 and §4: Compose and the cluster never run
together, the way back is Compose while both use the same schema, and the outage
limit is 60 minutes.

The move is finished and accepted, and Compose there is retired (ADR 0013 §5), so
the way back below can no longer be used. After that, recover with
[K6](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together).

The Compose stack keeps serving readers until its `web` and `nlp` services stop.
Its `tailscale` sidecar stays in place. The cluster takes over after the prepared
pull request is merged. The outage runs from stopping Compose `web` and `nlp`
until the `mouseion-web` Pod is Ready and
`https://mouseion.apps.justinhayes.me` serves with a trusted certificate; model
download and Python NLP initialization do not extend the outage. NLP-dependent
checks run after service restoration with bounded deadlines. If a check fails
and one source-level corrective attempt or the 60-minute budget does not solve
it, go back; hard stops go to the Way back immediately.

## Prerequisites

- The trusted control machine, which is also the Compose host, with:
  - a clean `/home/justin/Code/alexandria-infra` checkout on `main`, `python3`
    with the `kubernetes==32.0.1` package that `verify_platform.py` needs,
    `kubectl`, `curl`, `git`, `gh` signed in, `docker` with the live Compose
    project, `psql`, `jq`, and `argocd` if the CLI is used;
  - the existing private git-ignored `tofu/external/terraform.tfvars` in the
    `alexandria-infra` checkout, which holds the non-secret `split-dns` inputs
    that `PlatformReady` reads; never print, log, or commit its contents;
  - the [read-only cluster credential](readonly-credential.md) issued and
    unexpired at `~/.kube/alexandria-readonly.config`, and the admin kubeconfig
    `~/.kube/config` with context `alexandria-talos`;
  - a clean `/home/justin/Code/alexandria-platform` checkout on `main`, for the
    way back;
  - the Mouseion checkout at `/home/justin/Code/mouseion`, with the live `.env`
    and built images, running Compose `web` and `nlp`;
  - the operator's SSH configuration for `db01` (`192.168.0.15`) and `obj01`
    (`192.168.0.16`), passwordless `sudo` on both, and the operator's SSH agent
    holding the passphrase-protected key from
    [build spec](../spec/build-spec.md), for the read-only database archive and
    object-store snapshot commands. The SSH commands below use the host name and
    the operator's SSH configuration, not a login in this runbook.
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
  becomes `active`; `MouseionReady` requires `PlatformReady` and the gates
  `mouseion-bindings`, `mouseion-inputs`, `mouseion-active`, `mouseion-deployed`
  and `mouseion-serving`; the old and new servers never run together; the way
  back is Compose while both use the same schema; no newer Mouseion release is
  deployed until the move is accepted; the outage limit is 60 minutes.
- The existing git-ignored `tofu/external/terraform.tfvars` on the trusted
  control machine, which supplies the non-secret `split-dns` inputs that the
  `PlatformReady` check reads (see
  [split DNS](private-dns-split.md)). It is kept in the recovery bundle; never
  print, log, or commit its contents.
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
  five-minute health checks). The restore point is the common UTC time `T` chosen
  before the outage from an object-store snapshot as the
  [joint recovery procedure](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together)
  describes, and both data services must be proven to cover `T` before the
  outage starts.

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

#### 3. Release comparison and pull request readiness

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

In the Mouseion checkout, compare the checkout commit with the tag of the pinned
`chart.version`, not a hard-coded tag:

```bash
cd /home/justin/Code/mouseion
PIN_TAG="v$(gh api 'repos/justin-hayes/alexandria-platform/contents/workloads/mouseion/release.yaml?ref=spec/4453-move-mouseion' -H 'Accept: application/vnd.github.raw' | sed -n 's/^[[:space:]]*version:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
git rev-parse HEAD
git rev-parse "${PIN_TAG}^{}"
git describe --tags --always HEAD
```

The first two print the same full commit hash; at writing both printed
`eec9059bf6d3955fdbc8c7592ce448b6ca6ab109`, and the third prints `v2.1.1`. If
they are equal, go on. If `HEAD` is newer than the pinned tag (`git merge-base
--is-ancestor "${PIN_TAG}^{}" HEAD` succeeds), tag a new Mouseion release from
`HEAD` with a SemVer tag `vX.Y.Z` and push it (`git tag vX.Y.Z && git push
origin vX.Y.Z`), wait for the Release workflow to publish the chart, images and
digests, and update every pin in the prepared platform pull request branch, not
in a `main` checkout:

```bash
cd /home/justin/Code/alexandria-platform
gh pr checkout 68 --repo justin-hayes/alexandria-platform
```

Update all of these declarations on that branch:

- `workloads/mouseion/release.yaml`: chart `version`, `chart.digest`,
  `web.digest` and `nlp.digest`;
- `workloads/mouseion/values.yaml`: `dictionary.version` and `dictionary.digest`
  when the dictionary changed;
- `tests/test_validate_repository.py`: `MOUSEION_RELEASE`;
- `clusters/homelab/applications/mouseion.yaml`: the chart source
  `targetRevision`;
- `validation/catalog.json`: the `mouseion` chart `version`.

Run the platform checks in that checkout, then commit and push the branch for
the pull request checks:

```bash
cd /home/justin/Code/alexandria-platform
python3 scripts/validate_repository.py all
```

Then repeat the comparison from the block above so the Mouseion checkout is
compared with the new pinned tag read from the pull request, not `v2.1.1`. If
the commits differ in any other way, stop.

Then, while Compose still serves readers, confirm the prepared pull request's
checks pass before marking it ready to merge:

```bash
cd /home/justin/Code/alexandria-infra
timeout 10m gh pr checks 68 --repo justin-hayes/alexandria-platform --watch
```

Only when every check has passed:

```bash
cd /home/justin/Code/alexandria-infra
gh pr ready 68 --repo justin-hayes/alexandria-platform
gh pr view 68 --repo justin-hayes/alexandria-platform --json state,isDraft,mergeable
```

The checks command exits 0 only when every check passes; a failed check or a
timeout stops the move before the outage, with Compose still serving and no
merge. `gh pr ready` takes the pull request out of draft, and the last command
must print `"state": "OPEN"`, `"isDraft": false` and
`"mergeable": "MERGEABLE"`. If any check fails, or the pull request cannot be
marked ready to merge, stop before stopping Compose; do not merge it.

#### 4. Last change, restore point, migration version and backups

Identify the last change to Mouseion from the database, before choosing the
restore point. The `.env` file is sourced without printing it; the first query
takes the newest timestamp that is not in the future in any Mouseion table. It
ignores future times, such as when a session expires, and the job queue's own
heartbeat tables, which change every few minutes. The result is after the last
object write because Mouseion writes an object before committing the database
reference to it ([Garage test restore](../garage/backup-and-recovery.md#test-restore)):

```bash
cd /home/justin/Code/mouseion
(
  set -a
  . ./.env
  set +a
  PGPASSWORD="$MOUSEION_DB_PASSWORD" PGTZ=UTC psql \
    "host=$MOUSEION_DB_HOST port=5432 dbname=mouseion user=mouseion sslmode=verify-full sslrootcert=$MOUSEION_DB_CA_FILE" \
    -Atqc "SELECT max((xpath('/row/m/text()', query_to_xml(
      format('SELECT max(%1\$I) FILTER (WHERE %1\$I <= now()) AS m FROM %2\$I.%3\$I',
        column_name, table_schema, table_name),
      false, true, '')))[1]::text::timestamptz)
      FROM information_schema.columns c
      JOIN information_schema.tables t USING (table_schema, table_name)
      WHERE c.table_schema = 'public'
        AND t.table_type = 'BASE TABLE'
        AND c.data_type = 'timestamp with time zone'
        AND c.column_name LIKE '%\_at'
        AND c.table_name NOT IN ('river_client', 'river_client_queue',
          'river_leader', 'river_queue')" \
    -c 'SELECT version, dirty FROM schema_migrations' \
    -c 'SELECT archived_count, last_archived_time, failed_count, last_failed_time FROM pg_stat_archiver'
)
```

The first line is the last change time in UTC; if it is empty or cannot be read,
stop. The second line is the migration version and dirty flag; at writing it
printed `174|f`. Record the version and require `f` (clean); a dirty version
stops the move. The third line is the archive counter and times; keep it for
the coverage check below.

On `obj01`, list the newest `mouseion` object-store snapshots (same SSH and
`sudo`):

```bash
set -o pipefail
ssh 192.168.0.16 "sudo restic --repo /srv/garage-backup/restic \
  --password-file /etc/alexandria/object-restic-password --no-lock \
  snapshots --host obj01 --tag bucket=mouseion --json" |
  jq -r 'sort_by(.time) | .[-12:][] | "\(.time)  \(.short_id)"'
```

Pick a snapshot to be the common restore point `T` as the joint recovery
procedure does ([Garage test restore](../garage/backup-and-recovery.md#test-restore),
[real recovery](../garage/backup-and-recovery.md#real-recovery)): its start
time must be at or after the last change, at least 30 minutes ago, and it must
have another snapshot less than 24 hours before it. The 30 minutes let `db01`
archive its WAL past `T`. Record `T` as the snapshot's start time in UTC, the
snapshot's short ID and the preceding snapshot's short ID in the private scratch
directory:

```bash
cd /home/justin/Code/alexandria-infra
install -d -m 0700 ~/.cache/scratch/move-mouseion
T=$(date -u -d "<snapshot start time>" +%FT%TZ)
PG_TARGET=$(date -u -d "$T" '+%Y-%m-%d %H:%M:%S+00')
echo "$T | $PG_TARGET | <snapshot short id> | <preceding snapshot short id> | <last change time>" |
  tee ~/.cache/scratch/move-mouseion/restore-point
```

The snapshot that starts at `T` includes every object written before `T` and
`--at T` restores the union of it and the preceding snapshot. If no snapshot
satisfies every condition, wait for the next snapshot and repeat, or stop before
the outage; do not proceed with an unproven restore point.

On `db01`, confirm the pgBackRest stanza and read its backups and archive (this
operator check needs the SSH agent and `sudo`):

```bash
ssh 192.168.0.15 "sudo -u postgres pgbackrest --stanza=main info"
```

It reports `status: ok` for stanza `main`, lists the backups with their start
and stop times, and gives the archived WAL range. Require a completed backup
(`status: ok`) whose stop time is before `T`. Require the archived WAL to cover
past `T`: the `pg_stat_archiver` query above is the archive check, and its
`last_archived_time` must be newer than `T` with `last_failed_time` older than
`last_archived_time` (a failure newer than the last success fails the check).
The newest snapshot must also be within 30 minutes. If any coverage check fails,
wait for the next backup or snapshot timer and repeat the check, or stop before
the outage.

### Move

#### 5. Stop Compose `web` and `nlp`

Record the outage start and its 60-minute deadline, then stop both Compose
services. The `tailscale` sidecar stays in place.

```bash
cd /home/justin/Code/mouseion
START=$(date -u +%s)
date -u -d "@$START" +%FT%TZ | tee ~/.cache/scratch/move-mouseion/start
date -u -d "@$((START + 3600))" +%FT%TZ | tee ~/.cache/scratch/move-mouseion/deadline
docker compose stop web nlp
docker compose ps --all --format '{{.Name}} {{.State}}' web nlp
```

`docker compose ps --all --format '{{.Name}} {{.State}}' web nlp` must show
`mouseion-web-1 exited` and `mouseion-nlp-1 exited`, not `running`. Hard stop:
never merge while either runs. If either still runs, do not go on. Every wait
below uses the remaining time to the deadline in
`~/.cache/scratch/move-mouseion/deadline`; do not wait past it. If a check fails
and one source-level corrective attempt or the deadline does not solve it, go to
the Way back.

#### 6. Merge the prepared pull request and wait for web

The prepared pull request is ready and its checks passed before Compose
stopped. Merge it:

```bash
cd /home/justin/Code/alexandria-infra
gh pr merge 68 --repo justin-hayes/alexandria-platform --squash
gh pr view 68 --repo justin-hayes/alexandria-platform --json state,mergeCommit --jq '{state, mergeCommit: .mergeCommit.oid}'
```

The last command shows `"state": "MERGED"` and the merge commit; record it. If
the merge fails, go to the Way back: the pull request was not merged, so Compose
can be started again after the Way back's guards.

Argo CD then reconciles the `mouseion` Application and creates the
`mouseion-web` Deployment; at first the Deployment may not exist yet. Poll
within the remaining deadline before watching the rollout:

```bash
REMAINING=$(( $(date -u -d "$(cat ~/.cache/scratch/move-mouseion/deadline)" +%s) - $(date -u +%s) ))
[ "$REMAINING" -gt 0 ]
timeout "$REMAINING" bash -c 'until kubectl --context alexandria-talos -n mouseion get deployment mouseion-web >/dev/null 2>&1; do sleep 5; done'
REMAINING=$(( $(date -u -d "$(cat ~/.cache/scratch/move-mouseion/deadline)" +%s) - $(date -u +%s) ))
[ "$REMAINING" -gt 0 ]
timeout "$REMAINING" kubectl --context alexandria-talos -n mouseion rollout status deployment/mouseion-web --timeout="${REMAINING}s"
kubectl --context alexandria-talos -n mouseion get pods -o wide
```

A missing Deployment before the deadline is not a failure; keep polling until
the deadline. The rollout ends with
`deployment "mouseion-web" successfully rolled out`, and the pod list shows a
`mouseion-web-...` Pod `Running` and `1/1` Ready. A `mouseion-nlp-...` Pod may
still run its `provision` init container, or be starting while it downloads
models: web is ready without NLP, and model download or Python NLP
initialization does not extend the outage. If the Deployment is not created,
the rollout does not finish, or no web Pod is Ready before the deadline, go to
the Way back.

Then confirm the new address serves before declaring the outage over:

```bash
REMAINING=$(( $(date -u -d "$(cat ~/.cache/scratch/move-mouseion/deadline)" +%s) - $(date -u +%s) ))
[ "$REMAINING" -gt 0 ]
curl --max-time "$REMAINING" -sS -o /dev/null -w '%{http_code} %{ssl_verify_result}\n' https://mouseion.apps.justinhayes.me/login &&
  date -u +%FT%TZ | tee ~/.cache/scratch/move-mouseion/restored
```

The curl line prints `200 0`: the sign-in page loads and the certificate
verification result is `0`. Do not test `/`, which answers a signed-out `curl`
with 401. `000`, a 5xx status, an untrusted certificate or a timeout before
the deadline goes to the Way back. The outage ends at the recorded `restored`
time, when the web Pod is Ready and the new address serves; the remaining checks
below run after service restoration and do not extend the outage. Record the
restored time.

#### 7. Check objects and the manual checks

These checks run after service restoration. Every wait is bounded by its stated
limit and by the remaining time to
`~/.cache/scratch/move-mouseion/deadline`. If a check fails, at most one
source-level corrective attempt is allowed within the remaining budget before
going to the Way back; hard stops go to the Way back immediately.

Run `check-objects` in the web Pod. It reads the database and object store and
changes nothing; the web image entrypoint is `/mouseion-server`:

```bash
kubectl --context alexandria-talos -n mouseion exec deployment/mouseion-web -- /mouseion-server check-objects
```

It prints `checked N objects: 0 missing, 0 damaged` and exits 0. Any missing or
damaged object is a hard stop: stop the move and go to the Way back.

Then check by hand, in this order:

1. Sign in at `https://mouseion.apps.justinhayes.me` with an existing account,
   and open a Book. The text loads and the certificate is trusted.
2. In Mouseion's **Devices & sync** page, reuse an existing Calibre library and
   its login where one exists. Only if none can be used, add a temporary
   library, record its login, and delete or revoke it on **Devices & sync**
   after the checks; temporary credentials do not replace testing an existing
   Device's queued reports. In Calibre, point the Mouseion plugin at
   `https://mouseion.apps.justinhayes.me`, choose **Test connection** (a
   connection check only), record the UTC time, and push a valid EPUB that
   Mouseion does not already hold and that is within the upload cap. The Book
   appears in Reading. Run `check-objects` again with the command above: it still
   reports `0 missing, 0 damaged`; do not require the object count to increase,
   because a repeat push may add no new objects.
3. Wait for that Book's fresh analysis to finish and for one fresh LLM job
   created after the recorded push time to finish; the Activity page shows it
   Done. Existing jobs before the push do not count. NLP may still be
   downloading models or initializing Python within those waits, and model
   download or Python NLP initialization does not extend the outage. Book
   analysis and the LLM job are required NLP-dependent checks performed after
   service restoration: wait at most 15 minutes for the analysis and at most 10
   minutes for the LLM job, never past the 60-minute deadline, checking the
   Activity page every 30 seconds. If either has not finished by its limit,
   treat it as a failed check: make at most one source-level corrective attempt
   within the remaining budget or go to the Way back.
4. Reuse an existing KOReader Device login on Mouseion's **Devices & sync** page
   where one exists; if a temporary Device is created only for this smoke check,
   record its login and delete or revoke it on **Devices & sync** after the
   check. Temporary credentials do not replace testing an existing Device's
   queued reports. In one KOReader Device, point the Mouseion plugin at
   `https://mouseion.apps.justinhayes.me` with that Device login and choose
   **Test connection**; it succeeds as a connection check only. **Test
   connection** alone is only a connection check and does not prove a queued
   report was delivered or a new sync succeeded; those are required in step 8.
5. Check that the web Service does not answer from another namespace. Run a
   temporary Pod in namespace `default`, bounded by the remaining budget:

   ```bash
   REMAINING=$(( $(date -u -d "$(cat ~/.cache/scratch/move-mouseion/deadline)" +%s) - $(date -u +%s) ))
   [ "$REMAINING" -gt 0 ]
   timeout "$REMAINING" kubectl --context alexandria-talos -n default run mouseion-refusal --rm -i --restart=Never \
     --pod-running-timeout="${REMAINING}s" \
     --image=registry.k8s.io/e2e-test-images/agnhost@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85 \
     --command -- /agnhost connect --timeout=5s mouseion-web.mouseion.svc.cluster.local:8080
   ```

   It must show `TIMEOUT` or `REFUSED` and exit non-zero; the web Service must
   not answer it, and no HTTP response is expected. If it connects, that is a
   hard stop: go to the Way back immediately. Confirm the Pod is gone (if it is
   still present, delete it):

   ```bash
   kubectl --context alexandria-talos -n default get pod mouseion-refusal
   kubectl --context alexandria-talos -n default delete pod mouseion-refusal --ignore-not-found
   ```

#### 8. Change addresses and sign in again

- In each KOReader Device, change the plugin server address, the progress sync
  custom server address and the OPDS catalog address to the new
  `https://mouseion.apps.justinhayes.me` addresses shown on the Devices page,
  keeping the existing Device credentials. For the existing Device with a known
  queued report (make a progress change while the Device is offline and note it
  if needed), confirm the queued report is sent and arrives on Mouseion — the
  Device card or Book progress updates. Then make a fresh progress change or run
  a progress sync and confirm that new report or sync succeeds on Mouseion.
  **Test connection** alone is only a connection check and does not prove either
  the queued report or a new sync succeeded.
- In each Calibre library's plugin settings, change the Mouseion address to
  `https://mouseion.apps.justinhayes.me`, keeping the existing library login,
  and choose **Test connection**. Delete or revoke any temporary Calibre
  library or KOReader Device created only for the smoke check after the existing
  Device queue and new sync checks pass.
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
  Device; the prepared pull request is open, not draft, mergeable and its checks
  pass before Compose stops, with its title suffix; the Compose checkout commit
  equals the pinned release tag `v2.1.1` (or the newer release tagged and pinned
  in the prepared pull request branch before the move); the last change time,
  restore point `T` chosen from an object-store snapshot at or after the last
  change, clean migration version, and archived WAL and pgBackRest backup
  covering `T` are recorded.
- At the start of the move: Compose `web` and `nlp` have exited, and the outage
  start time and 60-minute deadline are recorded. After the merge, the web Pod is
  Ready and `https://mouseion.apps.justinhayes.me` serves with a trusted
  certificate without waiting for NLP; that ends the outage, and NLP later
  finishes downloading models without extending it.
- `check-objects` reports `0 missing, 0 damaged`; a valid EPUB that Mouseion does
  not already hold and that is within the upload cap is pushed from Calibre, its
  fresh analysis finishes, a fresh LLM job created after the push finishes, a
  KOReader connection succeeds, and the temporary Pod in namespace `default` gets
  `TIMEOUT` or `REFUSED` instead of an answer from the web Service.
- After step 8, each existing KOReader Device's known queued report arrives and a
  fresh report or progress sync succeeds (`Test connection` alone is not
  evidence), each Calibre library is on the new address and connects, temporary
  credentials are revoked, and each browser is signed in again at the new
  address.
- The outage, from stopping Compose to the `mouseion-web` Pod being Ready and
  `https://mouseion.apps.justinhayes.me` serving, ends within 60 minutes; model
  download and Python NLP initialization do not extend it. All waits and checks
  stay within the 60-minute budget from stopping Compose; an unresolved failure
  after one source-level corrective attempt or the budget goes to the Way back.
  No newer Mouseion release is deployed and no schema change is made until the
  move is accepted.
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

- A precondition in the Before the outage phase fails, including a failed
  prepared pull request check or a pull request that cannot be marked ready to
  merge: do not stop Compose and do not start the outage.
- Never merge while Compose `web` or `nlp` runs. Confirm both exited first. Never
  run Compose `web` or `nlp` together with cluster Mouseion.
- After the merge, a rollout, `check-objects`, manual, NLP-dependent or refusal
  check fails: one source-level corrective attempt or the 60-minute budget from
  stopping Compose, whichever comes first, then go to the Way back (`LIFE-05`).
  A source-level corrective attempt changes only source declarations, validates
  them with the repository checks, and merges through a normal pull request
  within the remaining budget; never edit live cluster resources or data. Hard
  stops go to the Way back immediately without a corrective attempt: the web
  Service answers the temporary Pod, `check-objects` reports a missing or
  damaged object, or the schema version changed or is dirty. Never leave both
  servers running.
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
is made before acceptance. Go back if a check fails and one source-level
corrective attempt or the 60-minute budget from stopping Compose, whichever comes
first, does not solve it (`LIFE-05`).

If the activation pull request was never merged, skip steps 1 and 2 and
continue from step 3. On either path, do step 3 before starting Compose and do
step 5 before declaring recovery complete.

1. Revert the activation pull request in `alexandria-platform`:

   ```bash
   cd /home/justin/Code/alexandria-platform
   git switch main
   git pull --ff-only
   git switch -c revert-move-mouseion
   MERGE=$(gh pr view 68 --repo justin-hayes/alexandria-platform --json mergeCommit --jq .mergeCommit.oid)
   git revert --no-edit "$MERGE"
   python3 scripts/validate_repository.py all
   ```

   The revert removes the Application, route and namespace labels.
   `validate_repository.py all` must exit 0 before pushing. If `git revert`
   reports a conflict, resolve it in the revert pull request by restoring the
   declaration from before the activation while keeping later unrelated
   changes; never merge with conflict markers, and never edit live resources
   instead.

   Push, open the pull request, and wait for its checks:

   ```bash
   cd /home/justin/Code/alexandria-platform
   git push -u origin revert-move-mouseion
   gh pr create --base main --title "Go back to Compose Mouseion" --body "Reverts the Mouseion activation merged in #68."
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

   Wait for the Application to disappear:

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

5. On either path, rerun local validation and the applicable readiness gates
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
   `MouseionReady: withheld` and exits 1, with exactly three `FAIL` lines:
   `mouseion-active`, `mouseion-deployed` and `mouseion-serving`. Whether they
   carry an allowlist marker depends on when the move is undone:

   - before step 9 removed the three entries from
     `docs/validation/readiness-allowlist.json`, each line ends
     `[allowlisted: https://github.com/justin-hayes/alexandria-infra/issues/308]`;
   - after that removal, the same three lines have no allowlist marker. This is
     expected while Mouseion is on Compose: do not add the entries back.

   Either way `MouseionReady` stays withheld until Mouseion is deployed and
   serving on the cluster again, through the
   [retry](#retry-after-going-back) below. Any other result stops:
   fix the declaration and repeat this step before declaring recovery complete.
   The two `--report` outputs are the `LIFE-03` sanitized recovery reports;
   commit them and the failed-move evidence as described in the next section.

Record a failed move as evidence as in the next section; the move ticket stays
open.

### Retry after going back

`alexandria-platform#68` is merged and cannot be used again. Readiness returns
through a new reviewed activation pull request:

1. In `alexandria-platform`, branch from current `main` and revert the merge
   commit of the way back's revert pull request, which restores the Application,
   the route and the `mouseion-boundary` namespace changes:

   ```bash
   cd /home/justin/Code/alexandria-platform
   git switch main
   git pull --ff-only
   git switch -c retry-move-mouseion
   git revert --no-edit "$(gh pr view revert-move-mouseion --json mergeCommit --jq .mergeCommit.oid)"
   python3 scripts/validate_repository.py all
   ```

   Only when it exits 0, push and open the draft:

   ```bash
   cd /home/justin/Code/alexandria-platform
   git push -u origin retry-move-mouseion
   gh pr create --draft --base main --title "Activate Mouseion on the cluster (do not merge before the move)" --body "Retries the activation after going back to Compose."
   ```

2. Start the move again from step 1 with these differences:

   - Step 1 expects `PlatformReady: granted`, and `MouseionReady: withheld` with
     the three `FAIL` lines `mouseion-active`, `mouseion-deployed` and
     `mouseion-serving` not allowlisted: the allowlist is empty, so add no
     entries. If step 9 had not yet removed them, they are still allowlisted.
   - Wherever the runbook names pull request `68` or the branch
     `spec/4453-move-mouseion`, use the new pull request and
     `retry-move-mouseion`. Step 3's release comparison and repinning apply.
   - In step 9, the allowlist is already empty: change nothing and request
     `MouseionReady`. The seven days of acceptance start again from this verdict.

## Retained evidence

Commit, through a reviewed pull request, a dated file
`docs/evidence/platform/<UTC date>-move-mouseion.md` (`LIFE-04`). It records the
UTC date and times: the last change time, restore point `T` and snapshot IDs,
Compose stop and outage start and deadline, merge commit, web Pod ready and new
address serving (`restored`), each check (including any bounded wait and any
source-level corrective attempt), and finish; the outage length; revisions and
pins (`alexandria-infra` and `alexandria-platform` commits, Mouseion commit and
release tag, chart version and image digests, dictionary version and digest);
the database migration version before and after, the newest database archive
time, the newest object-store snapshot time and short ID; the `PlatformReady`
and `MouseionReady` results before the move; the smoke and operator-device
results; the rollout and `check-objects` summaries; every manual check, including
the fresh Book analysis and fresh LLM job result, the KOReader queued-report and
new-sync result with any temporary credential revoke, and the temporary-Pod
refusal; the address changes and browser sign-ins; the move-day removal of the
three allowlist entries and the `MouseionReady: granted` result with the empty
allowlist; every hard gate; and, for a failed move, the reason and the way-back
results, including the local validation, the recovered `PlatformReady: granted`
and `MouseionReady: withheld` results (the three failing gates
`mouseion-active`, `mouseion-deployed` and `mouseion-serving`, and whether each
was allowlisted), client-address restoration and the committed sanitized
recovery reports. The seven-day acceptance evidence in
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
