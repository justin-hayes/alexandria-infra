# Garage backup and recovery procedures

Run everything from the trusted control machine unless a step names `obj01`.

## K1: backups

Every 15 minutes, `alexandria-object-backup.timer` runs
`/usr/local/sbin/alexandria-object-backup` as root to take encrypted snapshots
of every **App bucket** (`OBJ-08`, ADR 0007 §5). Each run takes the lock
`/run/lock/alexandria-object-backup.lock`, so a restore can pause backups, then
checks the share at `/srv/garage-backup` with
`/usr/local/sbin/alexandria-object-share-ready`. The share is the dedicated
100 GiB Synology NFS export, mounted at `/srv/garage-backup` with
`vers=4.1,_netdev,hard,noatime,nofail`; an empty mountpoint stays `root:root`
mode `0000`. If the share is absent or mounted from an unexpected source, the
run fails and writes nothing to the system disk.

For each bucket in `object_store_apps`, the run:

1. Records the UTC start time, then lists every object and its size through S3
   using the read-only Garage key `alexandria-backup`. The key's secret is read
   from Garage at run time and passed to rclone only in its environment.
2. If the bucket is empty and its newest snapshot contains files, fails that
   bucket and takes no snapshot. `--allow-empty <bucket>` allows one run. If
   the bucket becomes empty during sync and the mirror ends empty, the same
   check fails the bucket the same way.
3. Runs `rclone sync --use-server-modtime` into
   `/srv/garage/mirror/<bucket>/objects/`. A non-zero sync fails the bucket and
   takes no snapshot.
4. Checks that every listed object is in the mirror at its listed size. A
   missing or different object is tolerated only when a fresh bucket listing
   shows that it was deleted or replaced; otherwise it takes no snapshot. This
   catches names ending in `/` that rclone skips.
5. Runs `restic backup .` from `/srv/garage/mirror/<bucket>` with host `obj01`,
   tag `bucket=<bucket>`, `--time` set to the recorded start time, and
   `--retry-lock 5m`. The snapshot includes the `objects` directory, so a bucket
   that has always been empty is backed up normally. If restic exits non-zero,
   including exit 3 after saving a partial snapshot, the run removes that
   partial snapshot and fails the bucket with no snapshot left.

A failure in one bucket takes no snapshot for that bucket, does not stop the
other buckets, and makes the run exit non-zero. Apps removed from
`object_store_apps` are no longer backed up, and their snapshots stay.

The restic repository is `/srv/garage-backup/restic`. The playbook creates it
only when that directory is absent or empty; an existing repository is opened
and the playbook stops if the password in
`/etc/alexandria/object-restic-password` is wrong. Ambiguous non-empty contents
stop the playbook without modification. The password comes from
`vault_object_store_restic_password` in Ansible Vault and the recovery bundle.
Without it the backups are unreadable.

Snapshot times are UTC. A snapshot's recorded time is when its sync started,
so every object written before that time and not since deleted is in it. S3
metadata such as content type is not preserved; Mouseion stores none, and an
app that needs S3 metadata must raise that before it is admitted.

Prerequisites and authoritative inputs:

- `obj01` commissioned through [G1](provisioning.md#g1-create-the-vm) through
  [G6](provisioning.md#g6-app-buckets-and-keys).
- The Synology share and its server and path in
  `object_store_backup_share_server` and `object_store_backup_share_path`.
- `vault_object_store_restic_password` in Ansible Vault and the recovery bundle.

Apply the playbook as in [G4](provisioning.md#g4-tls).

Expected observation: the timer is active with a 15-minute schedule;
`/etc/alexandria/object-restic-password` is `root:root` mode `0600`; the
backup key has only read permission on each app bucket; the first run creates
snapshots and the second run reports `changed=0`; no backup secret appears in
playbook output or process arguments; and a restic snapshot restores the files
byte-identically. A missing share or an emptied bucket fails the run and takes
no snapshot, and a failed sync or partial restic run leaves no snapshot.

Hard stops: a missing or empty share server or path, an ambiguous repository
directory, a repository that cannot be opened with the configured password, a
missing restic password, an incomplete mirror copy, or a bucket emptied since
its newest snapshot without `--allow-empty`. Never delete or overwrite a
repository or snapshot to continue.

Rollback: restore the previous `vault_object_store_restic_password` if the
password was recorded incorrectly and rerun the playbook only when the
repository opens with it. If the repository is damaged or its password is lost,
stop and rebuild it by hand only after preserving the old share contents; do
not reuse the directory.

Retained evidence: record the run result, bucket names, snapshot IDs and times,
and any `--allow-empty` use under `docs/evidence/`; never include the restic
password, backup key secret, or snapshot data.

## K2: retention and weekly check

Each app entry in `object_store_apps` may set `backup_retention_days`, a whole
number of at least 3; the default is 63 days (`OBJ-09`, ADR 0007 §5). For its
own snapshots tagged `bucket=<bucket>`, retention keeps every snapshot from
the last 2 days, then one per hour inside its own period, and removes snapshots
older than that period. The default matches the longest-lived database copies,
the eight weekly logical dumps (about 56 days). A shorter period limits which
database restores the app's files can match to restores inside that period.
Deleted data survives in backups for the expiry period plus the retention
period; an app with a 30-day expiry and the default retention can keep deleted
data for about 93 days. Removed apps' snapshots are left untouched.

Every Sunday at 03:00, `alexandria-object-backup-check.timer` runs
`/usr/local/sbin/alexandria-object-backup-check` as root. It does not take the
backup lock, so backups continue while it verifies every repository pack file.
It:

1. For each configured app, runs `restic forget --tag bucket=<bucket>
   --group-by host,tags --keep-within 2d --keep-within-hourly <days>d
   --retry-lock 15m`.
2. Runs `restic prune --retry-lock 15m`.
3. Runs `restic check --read-data --no-lock`.
4. Only when all three succeed, writes the UTC time as
   `YYYY-MM-DDTHH:MM:SSZ` to `/var/lib/alexandria/object-store-check-success`.
   The directory `/var/lib/alexandria` is `root:root` mode `0755`.

Prerequisites and authoritative inputs:

- `obj01` and its repository from [K1](#k1-backups).
- The desired `object_store_apps` entries in
  `ansible/group_vars/object_store.yml`.
- The control machine with this repository and access to apply
  `ansible/playbooks/object-store.yml`.

Apply the playbook as in [G4](provisioning.md#g4-tls).

Expected observation: the timer is active with `OnCalendar=Sun 03:00` and
`Persistent=true`; a second playbook run reports `changed=0`; the check job
reads back the whole repository and updates
`/var/lib/alexandria/object-store-check-success` only on success; each app's
older snapshots are thinned by its own retention without affecting another
app's; and a removed app's snapshots remain untouched. A corrupted repository
file makes the job exit non-zero and leaves the recorded success time unchanged.

Hard stops: a `backup_retention_days` below 3, fractional, or not a whole
number stops the playbook. A failed `forget`, `prune`, or `check` makes the
weekly job fail without updating the success file. Never delete repository
contents or snapshots by hand to clear a failure; preserve the share and
restore or rebuild instead.

Rollback: revert the changed `backup_retention_days` value and apply the
playbook; already-pruned snapshots cannot be recovered, so restore from the
remaining snapshots or rebuild from the live bucket. If the repository is
damaged, stop and rebuild it by hand only after preserving the old share
contents; do not reuse the directory.

Retained evidence: record the timer result, each app's retention setting,
snapshot counts and times removed and kept, and any failure under
`docs/evidence/`; never include the restic password, backup key secret, or
snapshot data.

## K3: five-minute health check

Every five minutes, `alexandria-object-store-healthcheck.timer` runs
`/usr/local/sbin/alexandria-object-store-healthcheck` as root and reports to
one Healthchecks.io check (`OBJ-11`). It pings success only when every signal
passes, and `/fail` otherwise, with an empty body. The ping URL is
`vault_object_store_healthchecks_url` in Ansible Vault, stored at
`/etc/alexandria/object-healthchecks-url` as `root:root` mode `0600`.

| Signal | Fails when |
| --- | --- |
| Mounts | `/srv/garage` is not ext4 mounted from the data device, or `/srv/garage-backup` is not NFS mounted from the configured server and path |
| Garage | `GetClusterHealth` is not `healthy`, or `ListBlockErrors` is not empty |
| S3 | A signed request through `https://s3.infra.justinhayes.me` with the `alexandria-backup` key fails: it lists every app bucket, or makes a signed `list_buckets` request when no app buckets are configured |
| Backup | Any app bucket's newest snapshot started more than 30 minutes ago |
| Backup check | `/var/lib/alexandria/object-store-check-success` is missing or older than 8 days |
| Capacity | `/`, `/srv/garage`, or `/srv/garage-backup` is at least 70 percent full |
| TLS | The served certificate does not verify against the committed CA or expires within 30 days |

`obj01` maps `s3.infra.justinhayes.me` to its listen address in `/etc/hosts`
through `alexandria-object-store-hosts.service`, which the playbook enables to
restore the mapping at boot if `/etc/hosts` is regenerated or the line is
missing. The check verifies TLS with the committed public CA installed at
`/usr/local/share/ca-certificates/alexandria-ca.crt`. The mount signal requires
`/srv/garage` on the ext4 data device and `/srv/garage-backup` on the configured
NFS server and path. An app bucket that was never used passes when its recent
snapshot exists. A newly added app fails the backup signal until its first
backup, so run `alexandria-object-backup.service` after adding one. Failure
details go only to the journal, without secrets, and
pings carry no detail. Every signal, including S3 calls and their retries, is
bounded by one shared 45-second deadline and the ping is sent before 60 seconds
pass, so the check reports failure within 60 seconds while the Synology is
unreachable.

After its checks and before the ping, the health check writes
`/var/lib/alexandria/metrics/health.prom` for Node Exporter's textfile
collector. The file contains one `alexandria_health_check_ok{check="<name>"}`
line, `1` or `0`, for each check (`mounts`, `garage`, `s3`, `backup`,
`backup_check`, `capacity`, `tls`), followed by one
`alexandria_health_check_timestamp_seconds` line with the integer Unix time of
the run, then for each **App bucket** in configured order one
`alexandria_bucket_bytes{bucket="<name>"}` line with its stored size in bytes
and one `alexandria_bucket_quota_bytes{bucket="<name>"}` line with its size
limit in bytes, read with `garage json-api GetBucketInfo` within the check's
time limit. If a bucket's size or limit cannot be read, both of its lines are
left out and the rest of the file is still written; this is not a health
signal, so it changes neither a check result, the ping nor the exit status. It
is written to a temporary file beside the final name, mode `0644`, which is
then renamed into place, so Node Exporter never reads half a file. If writing
the file fails, the ping, its empty body and the exit status are the same as
without it.

Prerequisites and authoritative inputs:

- `obj01`, its buckets, and keys from
  [G6](provisioning.md#g6-app-buckets-and-keys).
- Backups from [K1](#k1-backups) and the weekly check from
  [K2](#k2-retention-and-weekly-check).
- `vault_object_store_healthchecks_url` in Ansible Vault.
- The control machine with this repository and access to apply
  `ansible/playbooks/object-store.yml`.

Apply the playbook as in [G4](provisioning.md#g4-tls). Set the Healthchecks.io
check to a five-minute period and a ten-minute grace time. Test the alert by
stopping `alexandria-object-store-healthcheck.timer`.

Expected observation: the timer is active and enabled with `OnCalendar=*:0/5`,
`AccuracySec=1s`, and `Persistent=false`; a second playbook run reports
`changed=0`; `/etc/alexandria/object-healthchecks-url` is `root:root` mode
`0600`; an empty app bucket with a recent snapshot passes; healthy signals ping
the base URL with an empty body; any failing signal pings `/fail` with an empty
body, exits 1, and writes safe detail only to the journal; an invalid URL or
configuration exits 2 without pinging; a missing or unexpected `/srv/garage` or
`/srv/garage-backup` mount fails the mounts signal; a signed S3 request runs
even when no app buckets are configured; and with the Synology unreachable the
check reports failure in under 60 seconds.

Hard stops: never write or edit the recorded success file to silence a failing
backup check, and never disable a signal or bypass TLS verification. Stop and
repair the failing signal through
[operations](operations.md#health-check-failures). Never place the ping URL or
any key secret in a ping body, log line, or command argument.

Rollback: revert an invalid or unwanted URL or configuration change in Ansible
Vault or `ansible/group_vars/object_store.yml` and rerun the playbook. If a
signal fails because of a broader change, follow its action in
[operations](operations.md#health-check-failures); the check itself keeps
reporting to Healthchecks.io.

Retained evidence: record timer state, check results, and any failing
signal's sanitized detail under `docs/evidence/`; never include the ping URL,
key secret, restic password, or snapshot data.

## K4: restore

Restore to a scratch bucket first, then move only missing objects to the live
bucket (`OBJ-02`, `OBJ-10`; ADR 0007 §6 and §7). Run as root on `obj01`.

`/usr/local/sbin/alexandria-object-restore` holds the backup lock
`/run/lock/alexandria-object-backup.lock` for the whole restore, including
cleanup and `remove-scratch`, so a backup that starts exits successfully without
recording a half-restored bucket. It unpacks snapshots under `/srv/garage/restore`
and removes that directory afterwards, including on failure. It refuses first if
unpacking the chosen snapshots and copying their objects would take
`/srv/garage` to 70 percent or more used, or if `/srv/garage` is not mounted from
the expected ext4 data device.

Choose snapshots with `--at <YYYY-MM-DDTHH:MM:SSZ>` (UTC). It takes the union of
the last snapshot started before that time and the first started at or after it.
It refuses if either is missing, if they are 24 hours or more apart, or if they
hold different content under one name, naming the reason and conflicting names.
Without `--at`, it uses the newest snapshot alone. It prints the chosen snapshots
before copying. The rule matches an app that writes an object before committing
a reference to it, never replaces an object's content, and deletes an object only
after it was last written more than 24 hours ago; extra restored objects are
harmless because the app's cleanup removes them.

Always restore to a scratch bucket first, then copy only missing objects to live:

```bash
sudo /usr/local/sbin/alexandria-object-restore scratch --app <app> [--at <time>]
sudo /usr/local/sbin/alexandria-object-restore live --app <app> [--at <time>]
sudo /usr/local/sbin/alexandria-object-restore remove-scratch --app <app>
```

`scratch` creates `<bucket>-restore` with its own read and write key, fills it
from the chosen snapshots, verifies every object byte-identically with
`rclone check --download --one-way`, and prints the path of a root-only file
(`/root/.alexandria-object-restore-<app>.key`, mode `0600`) containing the key,
bucket, endpoint, and hostname for checking. It refuses if the bucket exists.
Check the scratch copy through S3 before continuing, for example listing and
reading the expected objects from a client with that key.

`live` copies only objects missing from the live bucket with a temporary key,
never overwrites or deletes, verifies with `rclone check --download --one-way`,
and deletes the temporary key afterwards, including on failure. Because Garage
2.6.0 ignores conditional writes, `live` first revokes write and owner
permission on that bucket from every other key for the duration of the copy and
restores each key's original grants on success or failure; `If-None-Match: *`
remains as a second guard. Stop the app before running `live`: its key cannot
write to the bucket while the copy runs and receives refusals. For Mouseion,
[Stop Mouseion](#stop-mouseion) first. If the command is
killed before restoring grants, rerun `ansible/playbooks/object-store.yml` to
re-reconcile every app key's permissions. Pre-existing live objects that differ
are reported and fail the command unchanged. Other apps' buckets are not
touched.

Then choose the path that fits:

- **One bucket:** `scratch`, check the scratch bucket through S3, `live`, verify
  the live bucket, then `remove-scratch`. `remove-scratch` deletes the scratch
  objects, bucket, key, and key file, and succeeds if they are already absent.
- **Whole server:** run the object-store playbook on a blank data disk through
  [G2](provisioning.md#g2-prepare-the-data-disk) with the Synology backup share
  retained, then for each app run `scratch --app <app>`, check the scratch
  bucket through S3, run `live --app <app>`, verify its objects, run
  `remove-scratch --app <app>`, and take the next backup.
  The playbook starts the backup timer, so backups fail and take no snapshot of
  each empty bucket until it is restored. Never use `--allow-empty` here.
- **Files and database together:** choose a time `T` no later than the start of
  the newest snapshot. Restore the objects before starting the app on the
  restored database. Never point a test copy of an app at the live bucket:
  its cleanup would delete live files. For Mouseion, follow
  [K6](#k6-restore-mouseions-files-and-database-together).

Expected observation: the chosen snapshots are printed; the scratch bucket
matches the restored objects byte-for-byte; the live bucket gains missing
objects and keeps any newer ones; the live bucket's other key grants are
suspended during the copy and restored afterwards; no differing pre-existing
object changes; `/srv/garage/restore` and live's temporary key are gone
afterwards; backups were blocked from taking a snapshot during the restore.

Hard stops: either chosen snapshot is missing, the gap is 24 hours or more,
one name has different content (list those names), the scratch bucket already
exists, `/srv/garage` would reach 70 percent used, verification fails, or a
differing live object is reported. Never delete or overwrite live objects to
continue.

Rollback: remove a failed scratch attempt with `remove-scratch --app <app>`;
live objects that were already present are unchanged, and newly added missing
objects are harmless extras for an app following the matching rules. Retain the
chosen snapshot IDs and times, verification result, and any differing names
under `docs/evidence/`; never include key secrets.

## K5: recovery exercises

| Exercise | When | Passes when |
| --- | --- | --- |
| Scratch restore | Before the first cutover, then quarterly | K4's scratch restore and verification pass for every app bucket |
| Replacement VM | Annually | Rebuilding `obj01` through G1–G6 and restoring each bucket with K4 returns every object within 8 hours |

Both must also show no more than 15 minutes between the last write and the
restored state (`OBJ-12`, ADR 0007 §7). Record the date, snapshots used, target
times, measured loss and duration, and verdict under `docs/evidence/`.

[K6's](#k6-restore-mouseions-files-and-database-together) test restore meets both
quarterly exercises, this one and
[B5's](../postgresql/backup-and-recovery.md#b5-recovery-exercises), when files and
database are restored together. It passes only if `check-objects` does. K6 covers
only the `mouseion` bucket, so restore any other app's bucket with K4.

## K6: restore Mouseion's files and database together

Mouseion's database holds references to its files, so a restore is good only if
both halves come from the same time and match (`OBJ-10`, `OBJ-12`, `DATA-10`).
Mouseion's `check-objects` command proves it: it reads every file the database
references and compares its SHA-256 with its name.

Live Mouseion runs on the cluster. [Test restore](#test-restore) works on
copies on dev01 and never touches it. [Real recovery](#real-recovery) replaces
live data, with Mouseion stopped and started through Argo CD.

### Test restore

Prerequisites and authoritative inputs:

- The `mouseion` bucket on `obj01` holds Mouseion's files, with at least two
  snapshots, and both health checks are green.
- `ssh` from dev01 to `db01` (`192.168.0.15`) and `obj01` (`192.168.0.16`) as
  configured in the operator's SSH config, with `sudo` that asks for no
  password.
- `docker`, `jq`, `openssl`, `python3` with PyYAML, `ansible-playbook` with
  the pinned collections and the Vault passphrase, and `kubectl` with the admin
  context `alexandria-talos` on dev01.
- A Mouseion checkout on dev01 that has the release tag being tested, which must
  include `check-objects` and `compose.external-s3.yaml`. The images are pulled
  by digest from the release.
- An `alexandria-platform` checkout that can fetch, for the release pins of the
  revision Argo CD has reconciled.

**Hard stops.** Mouseion's cleanup and queued jobs run as soon as `web` starts,
so a wrong setting can change live data. Never start `web` if:

- the bucket setting names `mouseion` instead of `mouseion-restore`; or
- the database address is `db01`'s, `192.168.0.15`.

`restore_check` in step 5 tests both. Also stop if K4 or B4 reports one of its
own hard stops, or `check-objects` fails.

Run every step on dev01, from the root of this repository, in one `bash` shell.
Stop at the first command that fails. If you stop at any point after step 0, run
`remove_dev01`: it is the one command that removes a temporary admission, and it
does nothing when there is none. If the shell is lost, set the variables again,
redefine the functions of steps 0, 5 and 6, and run `remove_dev01`.

**0. Define the admission guard.** Step 6 needs port 443 of `obj01`. Before the
[ADR 0013 §5](../adr/0013-mouseion-runs-on-the-cluster.md) retirement, dev01 is
already a client of the `mouseion` bucket, for the way back: the guard verifies
that and leaves it as it is. After the retirement, dev01 is not a client, so the
guard adds it for one command only. The playbook gets the changed list from an
extra-vars file outside the repository, and asks for the Vault passphrase. Never
edit the tracked `group_vars`.

`with_dev01_admitted <command>` runs the command in its own subshell and removes
a temporary admission when that subshell ends, also after a failure or `Ctrl-C`.
It deletes the extra-vars file only once port 443 is closed again:

```bash
ADMIT_VARS=$HOME/.cache/mouseion-restore-admission.json

object_store() {
  (cd ansible && ansible-playbook -i inventory.yml --ask-vault-pass \
    playbooks/object-store.yml --limit 192.168.0.16 "$@")
}

port_443() {
  timeout 10 bash -c '</dev/tcp/192.168.0.16/443' 2>/dev/null
}

remove_dev01() {
  [ -f "$ADMIT_VARS" ] || return 0
  if ! object_store; then
    echo "STOP: the removal failed; run remove_dev01 again"
    return 1
  fi
  if port_443; then
    echo "STOP: port 443 is still open; run remove_dev01 again"
    return 1
  fi
  rm -f -- "$ADMIT_VARS"
  echo "temporary admission removed; port 443 is closed"
}

with_dev01_admitted() (
  set -euo pipefail
  if [ -f "$ADMIT_VARS" ]; then
    echo "STOP: an earlier admission may remain; run remove_dev01 first"
    exit 1
  fi
  mkdir -p "$HOME/.cache"
  trap remove_dev01 EXIT
  trap 'exit 130' INT TERM
  python3 - "$ADMIT_VARS" <<'EOF'
import json, sys, yaml
with open("ansible/group_vars/object_store.yml") as handle:
    apps = yaml.safe_load(handle)["object_store_apps"]
app = next(app for app in apps if app["name"] == "mouseion")
if any(c["address"].split("/")[0] == "192.168.0.100" for c in app["clients"]):
    print("dev01 is a declared client; leave the admission as it is")
else:
    app["clients"].append({"name": "dev01", "address": "192.168.0.100"})
    with open(sys.argv[1], "w") as handle:
        json.dump({"object_store_apps": apps}, handle)
    print("dev01 is admitted for this command only")
EOF
  if [ -f "$ADMIT_VARS" ]; then
    object_store -e "@$ADMIT_VARS"
  fi
  if ! port_443; then
    echo "STOP: port 443 of obj01 does not answer"
    exit 1
  fi
  "$@"
)
```

If it stops because port 443 does not answer before the retirement, repair the
declared admission as in [G5](provisioning.md#g5-client-admission).

**1. Choose the time `T`.** List the newest snapshots:

```bash
set -o pipefail
ssh 192.168.0.16 "sudo restic --repo /srv/garage-backup/restic \
  --password-file /etc/alexandria/object-restic-password --no-lock \
  snapshots --host obj01 --tag bucket=mouseion --json" |
  jq -r 'sort_by(.time) | .[-12:][] | "\(.time)  \(.short_id)"'
```

Pick one that started at least 30 minutes ago, with another less than 24 hours
before it. The 30 minutes let `db01` archive its WAL past `T`. Use the
snapshot's start time as `T`, in UTC:

```bash
T=$(date -u -d "<snapshot start time>" +%Y-%m-%dT%H:%M:%SZ)
PG_TARGET=$(date -u -d "$T" '+%Y-%m-%d %H:%M:%S+00')
echo "$T | $PG_TARGET"
```

**2. Restore the files** to the scratch bucket `mouseion-restore`
([K4](#k4-restore)):

```bash
ssh 192.168.0.16 \
  "sudo /usr/local/sbin/alexandria-object-restore scratch --app mouseion --at $T"
```

It prints the two chosen snapshots and the path of the scratch key,
`/root/.alexandria-object-restore-mouseion.key`. Step 5 reads the key from there.

**3. Restore the database** to a scratch cluster on `db01`, following
[B4](../postgresql/backup-and-recovery.md#b4-restore). First confirm that a
second copy of the data keeps `/srv/pgdata` below 70 percent:

```bash
ssh 192.168.0.15 "df -h /srv/pgdata && sudo du -sh /srv/pgdata/19/main"
```

```bash
ssh 192.168.0.15 "sudo pg_createcluster 19 scratch \
  --datadir=/srv/pgdata/19/scratch --port=5543"
ssh 192.168.0.15 "sudo -u postgres pgbackrest --stanza=main \
  --pg1-path=/srv/pgdata/19/scratch --delta --archive-mode=off --type=time \
  --target='$PG_TARGET' --target-action=promote restore"
ssh 192.168.0.15 "sudo pg_ctlcluster 19 scratch start"
```

Validate it. The first command must print `f`; repeat it while recovery is still
running, and do not run the others until it does. The second must print a time no
later than `T`, and the third must report no error:

```bash
ssh 192.168.0.15 "sudo -u postgres psql -p 5543 -d mouseion -Atqc \
  'SELECT pg_is_in_recovery()'"
ssh 192.168.0.15 "sudo -u postgres psql -p 5543 -d mouseion -Atqc \
  'SELECT max(created_at) FROM river_job'"
ssh 192.168.0.15 "sudo -u postgres /usr/lib/postgresql/19/bin/pg_amcheck \
  --port=5543 --all --install-missing"
```

**4. Copy the scratch database to a disposable container on dev01.** Mouseion
cannot use the scratch cluster directly: the firewall does not admit port 5543,
and Mouseion's external database overlay always uses 5432.

The container has its own name, address, throwaway CA, and throwaway password, so
settings meant for it cannot connect to `db01`:

```bash
RESTORE_DIR=$HOME/.cache/mouseion-restore
RESTORE_DB_HOST=postgres.mouseion-restore.test
RESTORE_DB_ADDRESS=10.167.0.10
(umask 077 && mkdir -p "$HOME/.cache" && mkdir "$RESTORE_DIR")
RESTORE_DB_PASSWORD=$(openssl rand -hex 24)
(umask 077 && printf 'POSTGRES_PASSWORD=%s\n' "$RESTORE_DB_PASSWORD" \
  > "$RESTORE_DIR/db.env")

scripts/issue-postgresql-certificate.sh init-ca --out "$RESTORE_DIR/ca"
scripts/issue-postgresql-certificate.sh issue --ca-dir "$RESTORE_DIR/ca" \
  --out "$RESTORE_DIR/tls" --name "$RESTORE_DB_HOST" \
  --address "$RESTORE_DB_ADDRESS"

docker network create --subnet 10.167.0.0/24 mouseion-restore
docker run -d --name mouseion-restore-db --network mouseion-restore \
  --ip "$RESTORE_DB_ADDRESS" --shm-size 1g --env-file "$RESTORE_DIR/db.env" \
  --mount "type=bind,src=$RESTORE_DIR/tls,dst=/tls,readonly" \
  --entrypoint bash postgres:19 -c '
    install -o postgres -g postgres -m 0600 /tls/server.crt /tls/server.key \
      /var/lib/postgresql/ &&
    exec docker-entrypoint.sh postgres -c ssl=on \
      -c ssl_cert_file=/var/lib/postgresql/server.crt \
      -c ssl_key_file=/var/lib/postgresql/server.key'
until docker exec mouseion-restore-db pg_isready -q -h "$RESTORE_DB_ADDRESS"; do
  sleep 1
done
```

Create the login with the same limits as on `db01`, copy the database, and run
`ANALYZE` as `mouseion`. Without `ANALYZE`, startup jobs can take a minute. Its
`permission denied to analyze "pg_..."` warnings are expected:

```bash
docker exec -i mouseion-restore-db psql -q -U postgres -v ON_ERROR_STOP=1 <<SQL
CREATE ROLE mouseion LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  NOBYPASSRLS CONNECTION LIMIT 20 PASSWORD '$RESTORE_DB_PASSWORD';
CREATE DATABASE mouseion OWNER mouseion TEMPLATE template0;
SQL

ssh 192.168.0.15 "sudo -u postgres pg_dump -p 5543 -Fc \
  --exclude-extension=amcheck mouseion" |
  docker exec -i mouseion-restore-db pg_restore -U mouseion -d mouseion \
    --no-owner --no-privileges --exit-on-error
docker exec mouseion-restore-db psql -U mouseion -d mouseion -c 'ANALYZE'
```

**5. Prepare a separate Mouseion stack.** Use a new worktree. By default this
tests what live Mouseion runs. Take the release pins from the platform revision
that the Application `mouseion` has reconciled, not from the current `main`, and
check that the running Pods use them. To test another build instead, set
`RESTORE_COMMIT` and the images to that build.

The reconciled revision is the second source's. These commands only read:

```bash
MOUSEION_DIR=$HOME/Code/mouseion
PLATFORM_DIR=$HOME/Code/alexandria-platform
git -C "$PLATFORM_DIR" fetch origin
APPLICATION=$(kubectl --context alexandria-talos -n argocd get application \
  mouseion -o json)
PLATFORM_REV=$(jq -er '
  select(.status.sync.status == "Synced" and .status.health.status == "Healthy"
    and .spec.sources[1].repoURL
      == "https://github.com/justin-hayes/alexandria-platform.git")
  | .status.sync.revisions[1]' <<<"$APPLICATION") &&
  git -C "$PLATFORM_DIR" cat-file -e "$PLATFORM_REV^{commit}" &&
  echo "reconciled $PLATFORM_REV"
pin() {
  git -C "$PLATFORM_DIR" show "$PLATFORM_REV:workloads/mouseion/$1" |
    python3 -c 'import functools, sys, yaml
value = yaml.safe_load(sys.stdin)
print(functools.reduce(dict.__getitem__, sys.argv[1].split("."), value))' "$2"
}
REGISTRY=ghcr.io/justin-hayes/mouseion
RESTORE_WEB_IMAGE=$REGISTRY/web@$(pin release.yaml web.digest)
RESTORE_NLP_IMAGE=$REGISTRY/nlp@$(pin release.yaml nlp.digest)
DICTIONARY_IMAGE=$REGISTRY/dictionary@$(pin values.yaml dictionary.image.digest)

kubectl --context alexandria-talos -n mouseion get pods \
  -l app.kubernetes.io/name=mouseion -o json |
  python3 -c '
import json, sys
web, nlp, dictionary = sys.argv[1:]
pods = [p for p in json.load(sys.stdin)["items"]
        if not p["metadata"].get("deletionTimestamp")]
for component, image in (("web", web), ("nlp", nlp)):
    found = [p for p in pods
             if p["metadata"]["labels"]["app.kubernetes.io/component"] == component]
    assert found, "STOP: no running " + component + " Pod"
    for pod in found:
        spec, status = pod["spec"], pod["status"]
        assert status["phase"] == "Running", "STOP: " + component + " is not Running"
        containers = spec.get("initContainers", []) + spec["containers"]
        assert all(c["image"] == image for c in containers), \
            "STOP: " + component + " declares another image"
        states = (status.get("initContainerStatuses", [])
                  + status.get("containerStatuses", []))
        assert len(states) == len(containers) and all(
            s["imageID"].endswith(image.split("@")[1]) for s in states), \
            "STOP: " + component + " runs another digest"
        if component == "web":
            volumes = [v["image"]["reference"] for v in spec["volumes"] if "image" in v]
            assert volumes == [dictionary], "STOP: web mounts another dictionary"
print("live Pods match the pins")' \
  "$RESTORE_WEB_IMAGE" "$RESTORE_NLP_IMAGE" "$DICTIONARY_IMAGE"
```

Both checks must succeed: the first prints `reconciled <commit>`, the second
`live Pods match the pins`. Anything else is a hard stop: an unsynced,
unhealthy, or mismatched release is not what live Mouseion runs. Then prepare
the copy:

```bash
git -C "$MOUSEION_DIR" fetch --tags
RESTORE_COMMIT=$(git -C "$MOUSEION_DIR" rev-parse \
  "v$(pin release.yaml chart.version)^{commit}")

docker pull "$RESTORE_WEB_IMAGE"
docker pull "$RESTORE_NLP_IMAGE"
docker pull "$DICTIONARY_IMAGE"
mkdir "$RESTORE_DIR/dictionary"
DICTIONARY_CONTAINER=$(docker create "$DICTIONARY_IMAGE" none)
docker cp "$DICTIONARY_CONTAINER:/dictionary-index.sqlite" "$RESTORE_DIR/dictionary/"
docker rm "$DICTIONARY_CONTAINER"
chmod 755 "$RESTORE_DIR/dictionary"
chmod 644 "$RESTORE_DIR/dictionary/dictionary-index.sqlite"

git -C "$MOUSEION_DIR" worktree add --detach "$RESTORE_DIR/mouseion" \
  "$RESTORE_COMMIT"
cp ansible/files/postgresql-ca.crt "$RESTORE_DIR/s3-ca.crt"
chmod 644 "$RESTORE_DIR/s3-ca.crt"
```

Write the settings. The last command adds the scratch key without printing it.
`unused` fills settings that Compose requires but the overlays remove:

```bash
(umask 077 && cat > "$RESTORE_DIR/restore.env" <<EOF
RESTORE_WEB_IMAGE=$RESTORE_WEB_IMAGE
RESTORE_NLP_IMAGE=$RESTORE_NLP_IMAGE
MOUSEION_DB_HOST=$RESTORE_DB_HOST
MOUSEION_DB_ADDRESS=$RESTORE_DB_ADDRESS
MOUSEION_DB_PASSWORD=$RESTORE_DB_PASSWORD
MOUSEION_DB_CA_FILE=$RESTORE_DIR/ca/ca.crt
MOUSEION_DATABASE_MAX_CONNS=10
MOUSEION_S3_HOST=s3.infra.justinhayes.me
MOUSEION_S3_ADDRESS=192.168.0.16
MOUSEION_S3_CA_FILE=$RESTORE_DIR/s3-ca.crt
MOUSEION_S3_BUCKET=mouseion-restore
MOUSEION_S3_REGION=garage
MOUSEION_DICTIONARY_HOST_DIR=$RESTORE_DIR/dictionary
MOUSEION_LLM_ENABLED=false
MOUSEION_PUBLIC_URL=
TS_AUTHKEY=unused
GARAGE_RPC_SECRET=unused
GARAGE_ADMIN_TOKEN=unused
EOF
)
ssh 192.168.0.16 \
  "sudo cat /root/.alexandria-object-restore-mouseion.key" |
  jq -r '"MOUSEION_S3_ACCESS_KEY_ID=\(.access_key_id)",
    "MOUSEION_S3_SECRET_ACCESS_KEY=\(.secret_access_key)"' \
  >> "$RESTORE_DIR/restore.env"
```

Add a third overlay that uses the chosen images, removes `tailscale`, and
publishes `web` on dev01's loopback only:

```bash
cat > "$RESTORE_DIR/compose.restore.yaml" <<'EOF'
services:
  tailscale: !reset null
  nlp-init:
    build: !reset null
    image: ${RESTORE_NLP_IMAGE:?}
    pull_policy: never
  nlp:
    build: !reset null
    image: ${RESTORE_NLP_IMAGE:?}
    pull_policy: never
    restart: "no"
  web:
    build: !reset null
    image: ${RESTORE_WEB_IMAGE:?}
    pull_policy: never
    restart: "no"
    ports:
      - "127.0.0.1:18080:8080"
volumes:
  tailscale-state: !reset null
networks:
  default:
    name: mouseion-restore
    external: true
EOF
```

Define the two functions. `restore_compose` always names the project and all four
files, with the database overlay before the object store overlay. The other
order brings `garage-init` back, and Compose refuses the project.
`restore_check` prints the settings that matter and fails on either hard stop:

```bash
restore_compose() {
  docker compose --project-name mouseion-restore \
    --project-directory "$RESTORE_DIR/mouseion" \
    --env-file "$RESTORE_DIR/restore.env" \
    -f "$RESTORE_DIR/mouseion/compose.yaml" \
    -f "$RESTORE_DIR/mouseion/compose.external-db.yaml" \
    -f "$RESTORE_DIR/mouseion/compose.external-s3.yaml" \
    -f "$RESTORE_DIR/compose.restore.yaml" "$@"
}

restore_check() {
  restore_compose config --format json | jq -e '
    { project: .name,
      services: (.services | keys),
      bucket: .services.web.environment.MOUSEION_S3_BUCKET,
      database: (.services.web.environment.MOUSEION_DATABASE_URL
        | sub("^.*@"; "") | sub("/.*$"; "")),
      hosts: (.services.web.extra_hosts | sort),
      llm: .services.web.environment.MOUSEION_LLM_ENABLED }
    | ., (. == {
        project: "mouseion-restore",
        services: ["nlp", "nlp-init", "web"],
        bucket: "mouseion-restore",
        database: "postgres.mouseion-restore.test:5432",
        hosts: ["postgres.mouseion-restore.test=10.167.0.10",
          "s3.infra.justinhayes.me=192.168.0.16"],
        llm: "false" })'
}

restore_check
```

The last line must be `true`. Anything else is a hard stop: correct the settings
and run it again.

**6. Check the pair, then test Mouseion.** The whole step runs under step 0's
guard, so dev01 holds a temporary admission only while it runs. `check-objects`
runs before `web` starts. Starting the stack downloads about 5 GB of language
models. `web` is healthy before the language service is ready, and an upload
fails until then, so the function waits for both.

`web` answers on `http://127.0.0.1:18080`. To use it from another machine,
forward the port first, in another terminal:

```bash
ssh -L 18080:127.0.0.1:18080 <user>@192.168.0.100
```

When the function asks, test each of these, and stop with `Ctrl-C` if one fails:

1. **Sign-in:** the usual account and password work.
2. **A book:** one opens from the library and its text loads.
3. **A cover:** a book's cover image is shown.
4. **An upload:** on **Devices & sync**, add a Calibre library named `restore`.
   Give the function the path of an EPUB that Mouseion does not already hold,
   its language, and the login that the page shows once. The upload prints a
   `book_id`, and the second `check-objects` must count at least one more
   object.
5. **A background job:** `sweep_unreferenced_objects` and `study_day_rollover`
   run at startup. Jobs since `T` can only be this stack's. At least one must be
   `completed`, and none `discarded`.

```bash
restore_test() {
  restore_check
  restore_compose run --rm --no-deps web check-objects
  restore_check
  restore_compose up -d --wait web
  until restore_compose logs nlp | grep 'server listening' > /dev/null; do
    sleep 5
  done

  read -rp 'Press Enter after tests 1 to 3 pass (Ctrl-C to stop) ' _
  read -rp 'EPUB file: ' EPUB
  read -rp 'ISO 639-2 language code, such as deu: ' LANG_CODE
  printf '{"uuid":"%s","title":"Restore test","authors":["Restore test"],"languages":["%s"],"main_text_confirmed":true}' \
    "$(cat /proc/sys/kernel/random/uuid)" "$LANG_CODE" > "$RESTORE_DIR/upload.json"
  read -rp 'Username: ' CALIBRE_USER
  read -rsp 'Password: ' CALIBRE_PASSWORD; echo
  printf 'X-Auth-User: %s\nX-Auth-Key: %s\n' "$CALIBRE_USER" "$CALIBRE_PASSWORD" |
    curl --fail-with-body --header @- \
    --form "metadata=<$RESTORE_DIR/upload.json" --form "epub=@$EPUB" \
    http://127.0.0.1:18080/calibre/v1/books
  restore_check
  restore_compose run --rm --no-deps web check-objects

  docker exec mouseion-restore-db psql -U mouseion -d mouseion -c \
    "SELECT kind, state, count(*) FROM river_job
     WHERE attempted_at > '$T' GROUP BY kind, state ORDER BY kind, state"
  read -rp 'Press Enter if test 5 passes (Ctrl-C to stop) ' _
}

with_dev01_admitted restore_test
```

Each `check-objects` must exit zero and end with `0 missing, 0 damaged`; `DEBUG`
lines saying `Response has no supported checksum` are expected. If the first one
fails, `web` is never started: the exercise has failed. Keep the output as
evidence and go to step 7.

**7. Remove everything,** whether or not the test passed. Remove the stack before
its bucket and database:

```bash
restore_compose down --volumes
docker rm --force --volumes mouseion-restore-db
docker network rm mouseion-restore
git -C "$MOUSEION_DIR" worktree remove --force "$RESTORE_DIR/mouseion"
rm -rf -- "${RESTORE_DIR:?}"
ssh 192.168.0.15 "sudo pg_dropcluster --stop 19 scratch"
ssh 192.168.0.16 \
  "sudo /usr/local/sbin/alexandria-object-restore remove-scratch --app mouseion"
remove_dev01
```

`remove_dev01` prints nothing unless a temporary admission was left. After the
retirement, also confirm that port 443 is closed to dev01:

```bash
if port_443; then echo "port 443 is open"; else echo "port 443 is closed"; fi
```

It must print `closed` after the retirement, and `open` before it, when dev01
stays a declared client. An unexpected `open` is a hard stop: run the playbook
with no extra-vars file as `object_store` in step 0 does, and check again.

Confirm that nothing is left. The first two commands print nothing, the third
lists only `main`, and the fourth lists no `mouseion-restore`:

```bash
docker ps -a --filter name=mouseion-restore --format '{{.Names}}'
docker volume ls --filter name=mouseion-restore --format '{{.Name}}'
ssh 192.168.0.15 "pg_lsclusters"
ssh 192.168.0.16 "sudo garage bucket list"
```

Expected observation: `restore_check` prints `true`; `check-objects` passes before
`web` starts and again after the upload; all five tests in step 6 pass; and live
Mouseion runs throughout, with its Pods not restarted
(`kubectl --context alexandria-talos -n mouseion get pods` shows the same
restart counts before and after).

Rollback: step 7 is safe at any point. Live Mouseion, its database, and its bucket
are never written to. A temporary admission is removed by the guard, or by
`remove_dev01`.

Retained evidence: record `T`, the snapshot IDs, the Mouseion commit, the image
digests, whether dev01 was admitted temporarily and then removed, both
`check-objects` summaries, each test's result, the time each step took, and the
removal under `docs/evidence/`. Never include the scratch key, either password, or
`restore.env`.

### Real recovery

This replaces live data. Mouseion runs on the cluster, so it is stopped and
started through Git and Argo CD, never by editing live resources. The Compose
`web` and `nlp` services on dev01 stay stopped: never start them while cluster
Mouseion can run.

The order is: steps 1 and 2, [Stop Mouseion](#stop-mouseion), steps 4 to 7, then
[Start Mouseion](#start-mouseion). Steps 4 to 7 only restore and check data;
they neither stop nor start anything. [B4](../postgresql/backup-and-recovery.md#b4-restore)
and the [way back to Compose](#way-back-to-compose) use the same steps.

Prerequisites and authoritative inputs:

- The `mouseion` snapshots and database backups of [K1](#k1-backups) and
  [B1](../postgresql/backup-and-recovery.md#b1-pgbackrest).
- A clean `alexandria-platform` checkout on current `main`, `gh`, and the
  `argocd` CLI signed in
  (`argocd login argocd.apps.justinhayes.me --sso --grpc-web`).
- `kubectl` with the admin context `alexandria-talos`, and `ssh` from dev01 to
  `db01` and `obj01` as in the [test restore](#test-restore).

**1. Record the schema version**, if `db01` can still be read; otherwise use the
last recorded one:

```bash
ssh 192.168.0.15 "sudo -u postgres psql -d mouseion -Atqc \
  'SELECT version, dirty FROM schema_migrations'"
```

**2. Choose one `T`** for both halves, as in step 1 of the
[test restore](#test-restore). To lose the least, use the newest snapshot from
before the damage that both K4 and B4 accept. If `obj01` is lost, rebuild it
first. A lost `db01` is rebuilt in step 4.

#### Stop Mouseion

**3. Stop Mouseion through Git.** Open a pull request in `alexandria-platform`
that removes Application `mouseion` from the desired state. It keeps the
`mouseion-boundary` Application, the namespace, the `mouseion` AppProject, and
`workloads/mouseion/` (values, release pins, and route), so that reverting it
starts the same Mouseion. Make exactly these edits:

1. Delete `clusters/homelab/applications/mouseion.yaml`.
2. Remove `applications/mouseion.yaml` from
   `clusters/homelab/kustomization.yaml`.
3. In `validation/catalog.json`, remove the `mouseion` entry of `applications`.
4. In `validation/ownership.json`, remove `mouseion` from `reconciled`, and the
   claims `argoproj.io/v1alpha1/Application/argocd/mouseion` and
   `gateway.networking.k8s.io/v1/HTTPRoute/mouseion/mouseion` from
   `resource_claims.reconciled`.
5. In `README.md`, remove the `mouseion` row of the Packages table.
6. In `tests/test_validate_repository.py`, remove `"mouseion": 15,` from the
   expected sync waves, and put
   `@unittest.skip("Mouseion is stopped for a restore")` on
   `test_mouseion_activation_declares_application_route_and_catalog` and
   `test_mouseion_activation_policy_rejects_route_version_project_and_values_file`.

The platform's prose in `README.md` and `docs/packages.md` still describes the
Application while it is stopped. Leave it: the revert makes it true again.

```bash
cd "$HOME/Code/alexandria-platform"
git switch main && git pull --ff-only
git switch -c stop-mouseion
# make the edits above
python3 scripts/validate_repository.py all
python3 -m unittest discover -s tests
git add -A && git commit -m "Stop Mouseion for a restore"
git push -u origin stop-mouseion
gh pr create --base main --title "Stop Mouseion for a restore" \
  --body "Removes Application mouseion so that Argo CD stops Mouseion. Revert to start it."
gh pr checks stop-mouseion --watch
```

All checks must pass. Stop and fix the pull request if one fails; if the
platform has changed since this list was written, the failing check names what
else must change. Only then:

```bash
gh pr merge stop-mouseion --squash
```

Deletion waits for confirmation in Argo CD, so the merge alone does not stop
Mouseion. Wait until the `root` sync shows **Confirm Pruning**, confirm it, and
then confirm the deletion of the `mouseion` Application, at
`https://argocd.apps.justinhayes.me` or with the CLI:

```bash
argocd app confirm-deletion root
argocd app confirm-deletion mouseion
kubectl --context alexandria-talos -n argocd get application mouseion
kubectl --context alexandria-talos -n mouseion get pods
```

Continue only when the Application prints `Error from server (NotFound)` and
the namespace prints `No resources found in mouseion namespace.` Wait and repeat
until both do. Never remove an Argo CD finalizer or delete resources by hand.

#### Restore the data

**4. Restore the database** to `T`, with Mouseion stopped: restore and validate
a scratch cluster as [B4](../postgresql/backup-and-recovery.md#b4-restore)
describes, then follow its matching
[data path](../postgresql/backup-and-recovery.md#move-the-restored-data-into-live-services):
one app lost data, or the whole server is lost. Include its `database.yml` run.

**5. Restore the files** to the same `T` on `obj01`. Check the scratch bucket as
[K4](#k4-restore) describes before running `live`:

```bash
sudo /usr/local/sbin/alexandria-object-restore scratch --app mouseion --at <T>
sudo /usr/local/sbin/alexandria-object-restore live --app mouseion --at <T>
sudo /usr/local/sbin/alexandria-object-restore remove-scratch --app mouseion
```

`live` adds only missing files. Files written after `T` stay in the bucket, and
Mouseion's cleanup removes them later.

**6. Check the schema** with the command of step 1. It must print
`<version>|f`, no newer than the version recorded there. Hard stop: a dirty flag
`t` or a newer version.

**7. Check the pair before Mouseion starts.** Run `check-objects` in a
short-lived Pod with the web labels, the pinned web image, and the settings and
Secrets the web Deployment uses. It never starts the web server and runs no
migrations. Each attempt creates a new Pod with a generated name, and reads only
that Pod:

```bash
(
  set -euo pipefail
  PLATFORM=$HOME/Code/alexandria-platform
  git -C "$PLATFORM" switch main && git -C "$PLATFORM" pull --ff-only
  WEB_DIGEST=$(python3 -c \
    'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["web"]["digest"])' \
    "$PLATFORM/workloads/mouseion/release.yaml")
  ACCESS_KEY_ID=$(python3 -c \
    'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["web"]["objectStore"]["accessKeyId"])' \
    "$PLATFORM/workloads/mouseion/values.yaml")
  k() { kubectl --context alexandria-talos -n mouseion "$@"; }
  POD=$(k create -o name -f - <<EOF
apiVersion: v1
kind: Pod
metadata:
  generateName: restore-check-
  namespace: mouseion
  labels:
    app.kubernetes.io/name: mouseion
    app.kubernetes.io/component: web
spec:
  restartPolicy: Never
  serviceAccountName: mouseion
  automountServiceAccountToken: false
  hostAliases:
    - ip: "192.168.0.15"
      hostnames:
        - postgres.infra.justinhayes.me
    - ip: "192.168.0.16"
      hostnames:
        - s3.infra.justinhayes.me
  securityContext:
    runAsNonRoot: true
    runAsUser: 65532
    runAsGroup: 65532
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: check-objects
      image: "ghcr.io/justin-hayes/mouseion/web@$WEB_DIGEST"
      imagePullPolicy: IfNotPresent
      args: ["check-objects"]
      env:
        - name: MOUSEION_DB_PASSWORD
          valueFrom:
            secretKeyRef:
              name: mouseion-database
              key: password
        - name: MOUSEION_DATABASE_URL
          value: "postgres://mouseion:\$(MOUSEION_DB_PASSWORD)@postgres.infra.justinhayes.me:5432/mouseion?sslmode=verify-full&sslrootcert=/etc/mouseion/ca/ca.crt"
        - name: MOUSEION_S3_ENDPOINT
          value: "https://s3.infra.justinhayes.me"
        - name: MOUSEION_S3_BUCKET
          value: "mouseion"
        - name: MOUSEION_S3_REGION
          value: "garage"
        - name: MOUSEION_S3_ACCESS_KEY_ID
          value: "$ACCESS_KEY_ID"
        - name: MOUSEION_S3_SECRET_ACCESS_KEY
          valueFrom:
            secretKeyRef:
              name: mouseion-object-store
              key: secret-access-key
        - name: MOUSEION_LLM_API_KEY
          valueFrom:
            secretKeyRef:
              name: mouseion-llm
              key: api-key
        - name: AWS_CA_BUNDLE
          value: "/etc/mouseion/ca/ca.crt"
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      volumeMounts:
        - name: ca
          mountPath: /etc/mouseion/ca
          readOnly: true
        - name: tmp
          mountPath: /tmp
  volumes:
    - name: ca
      configMap:
        name: alexandria-ca
        items:
          - key: ca.crt
            path: ca.crt
    - name: tmp
      emptyDir: {}
EOF
  )
  trap 'k delete "$POD"' EXIT
  k get "$POD" -o jsonpath='{.metadata.name} {.metadata.uid} {.metadata.creationTimestamp}{"\n"}'
  DEADLINE=$((SECONDS + 3600))
  until PHASE=$(k get "$POD" -o jsonpath='{.status.phase}') &&
    [[ "$PHASE" == Succeeded || "$PHASE" == Failed ]]; do
    if ((SECONDS >= DEADLINE)); then
      k describe "$POD"
      exit 1
    fi
    sleep 10
  done
  LOGS=$(k logs "$POD")
  printf '%s\n' "$LOGS"
  [[ "$PHASE" == Succeeded ]]
  grep -Eq '(^|[^0-9])0 missing, 0 damaged' <<<"$LOGS"
  echo "restore check passed"
)
```

It prints the Pod's name, UID and creation time, its log, and
`restore check passed`, and deletes the Pod. Anything else is a hard stop: do
not start Mouseion. If the Pod cannot be created, stop. Record the name, UID and
creation time with the log.

#### Start Mouseion

**8. Start Mouseion by reverting the stop pull request.** Only after step 7
passed:

```bash
cd "$HOME/Code/alexandria-platform"
git switch main && git pull --ff-only
git switch -c start-mouseion
git revert --no-edit \
  "$(gh pr view stop-mouseion --json mergeCommit --jq .mergeCommit.oid)"
python3 scripts/validate_repository.py all
python3 -m unittest discover -s tests
git push -u origin start-mouseion
gh pr create --base main --title "Start Mouseion after the restore" \
  --body "Reverts the pull request that stopped Mouseion."
gh pr checks start-mouseion --watch
```

If the revert conflicts, resolve it in this pull request by restoring the
removed declarations and keeping later changes. All checks must pass. Only then:

```bash
gh pr merge start-mouseion --squash
kubectl --context alexandria-talos -n mouseion rollout status \
  deployment/mouseion-web --timeout=10m
```

A missing Deployment means Argo CD has not synced yet; repeat the command.

**9. Test** sign-in, a book, a cover, an upload, and a background job. Then
confirm that both health checks are green and that a new snapshot of the bucket
has succeeded.

**10. Report readiness** (`LIFE-03`, `LIFE-04`). Every recovery ends with a
sanitized verifier report. From the trusted control machine, in the
`alexandria-infra` checkout on current `main`:

```bash
python3 scripts/verify_platform.py --verdict MouseionReady \
  --report docs/evidence/platform/
git status --short
```

It must end with `MouseionReady: granted` and exit 0. The control machine must
be a client that `db01` and `obj01` admit: after the
[ADR 0013 §5](../adr/0013-mouseion-runs-on-the-cluster.md) retirement, request
the verdict with the temporary admission in the
[`MouseionReady` prerequisites](../validation/README.md#mouseionready-prerequisites),
and on any other machine that is not admitted, stop. Keep the report, check that
it holds no secret, and commit it through a pull request.

#### Way back to Compose

A [way back to Compose](../platform/move-mouseion.md#way-back) that finds a
changed schema restores the data with this runbook. It has already removed the
Application `mouseion`, so skip [Stop Mouseion](#stop-mouseion) and never run
[Start Mouseion](#start-mouseion). Run steps 1, 2 and 4 to 6, with the version
recorded before the move as the version of step 6. Then, immediately before
going back to the way back's Compose start, check again:

```bash
kubectl --context alexandria-talos -n argocd get application mouseion
kubectl --context alexandria-talos -n mouseion get pods
ssh 192.168.0.15 "sudo -u postgres psql -d mouseion -Atqc \
  'SELECT version, dirty FROM schema_migrations'"
```

The first prints `Error from server (NotFound)`, the second
`No resources found in mouseion namespace.`, and the third the original
`<version>|f`. Hard stop: anything else; do not start Compose. The way back runs
`check-objects` in Compose itself.

Expected observation: Argo CD deletes Mouseion only after confirmation, no
Mouseion Pod runs during the restore, the schema and `check-objects` checks pass
before the revert, the reverted Application brings Mouseion back, and the report
grants `MouseionReady`.

Hard stop: `check-objects` reports a missing or damaged file. Leave Mouseion
stopped and keep the output. Its startup jobs would run against a pair that does
not match.

Rollback: before the database swap or `live` of steps 4 and 5,
[Start Mouseion](#start-mouseion) starts it on the unchanged data. After them,
start Mouseion only when steps 6 and 7 pass; keep the damaged database copy and
the scratch evidence until then.

Retained evidence: record `T`, the snapshot IDs, the B4 path used, the schema
version before and after, the check Pod's name, UID, creation time and
`check-objects` summary, the stop and start pull requests, the readiness report,
and the measured loss and duration under `docs/evidence/`.

### Emergency: turn off automated sync

In an emergency, turn off Argo CD's automated sync so that it does not undo or
act on the change being made. This stops nothing that is already running. Sign
in as above; if GitHub sign-in is unavailable, use
[break-glass access](../platform/break-glass-argocd-port-forward.md). Turn off
`root` first, because its self-heal would restore the `mouseion` Application's
policy. `mouseion` has two sources, so the Argo CD CLI requires
`--source-position` for it, even though the policy belongs to the whole
Application:

```bash
argocd app set root --sync-policy none
kubectl --context alexandria-talos -n argocd get application root \
  -o jsonpath='{.spec.syncPolicy}{"\n"}'
argocd app set mouseion --source-position 1 --sync-policy none
kubectl --context alexandria-talos -n argocd get application mouseion \
  -o jsonpath='{.spec.syncPolicy}{"\n"}'
```

Each printed policy must have no `automated` field; it keeps
`{"syncOptions":["Prune=confirm"]}`. If `automated` is still there, the sync is
not off: repeat the command and check again. In the web UI, the same is
**Disable Auto-Sync** in each Application's details, `root` first. Record the
time and what changed, as for any emergency change.

To return to Git, put the reverted or fixed declaration on `main` first. Then
restore `root` with exactly its declared settings; the Argo CD playbook refuses
a `root` whose policy differs:

```bash
argocd app set root --sync-policy automated --auto-prune --self-heal \
  --allow-empty=false
kubectl --context alexandria-talos -n argocd get application root \
  -o jsonpath='{.spec.syncPolicy}{"\n"}'
```

It must show `automated` with `allowEmpty` false and `prune` and `selfHeal`
true, and keep `Prune=confirm`. `root` then restores the `mouseion` Application
from Git, including its policy. Check it the same way:

```bash
kubectl --context alexandria-talos -n argocd get application mouseion \
  -o jsonpath='{.spec.syncPolicy}{"\n"}'
```

If it does not show the same `automated` settings once `root` is Synced, and Git
still declares `mouseion`, set them:

```bash
argocd app set mouseion --source-position 1 --sync-policy automated \
  --auto-prune --self-heal --allow-empty=false
```

Then follow [return to Git](../platform/return-to-git.md) and confirm that both
Applications are Synced and Healthy.
