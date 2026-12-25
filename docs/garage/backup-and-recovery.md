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
write to the bucket while the copy runs and receives refusals. If the command is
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
  its cleanup would delete live files.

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
