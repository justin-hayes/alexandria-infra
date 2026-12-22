# PostgreSQL backup and recovery procedures

## B1: pgBackRest

Backups go to a dedicated Synology NFS share with a 100 GiB quota, exported only
to `192.168.0.15` (`DATA-09`). Create the share in DSM, and record its server and
path in Ansible variables. Mount it at `/srv/pgbackrest` with
`vers=4.1,_netdev,hard,noatime,nofail`, so PostgreSQL still starts when the
Synology is down.

Before the first mount, make the empty mountpoint `root:root` with mode `0000`.
Otherwise an absent share would let backups fill the system disk unnoticed.

`/etc/pgbackrest/pgbackrest.conf`, with the cipher key from Ansible Vault:

```conf
[global]
repo1-path=/srv/pgbackrest/pgbackrest
repo1-cipher-type=aes-256-cbc
repo1-cipher-pass=<from Ansible Vault>
repo1-retention-full=4
compress-type=zst
process-max=2
start-fast=y

[main]
pg1-path=/srv/pgdata/19/main
```

Systemd timers run a full backup on Sunday at 02:00 and a differential on every
other day at 02:00, as `postgres`. Four complete chains give about four weeks of
point-in-time recovery.

```bash
sudo -u postgres pgbackrest --stanza=main stanza-create
sudo -u postgres pgbackrest --stanza=main check
sudo -u postgres pgbackrest --stanza=main --type=full backup
sudo -u postgres pgbackrest --stanza=main info
```

`archive_timeout = 300` closes a WAL segment at least every five minutes while
there is write activity, which keeps loss inside the 15-minute objective.

Keep the cipher key in the recovery bundle as well as in Ansible Vault. Without
it the backups are unreadable.

Hard stop: `check` fails. Never delete WAL or a backup chain by hand.

## B2: weekly logical dumps

These cover portability, major upgrades, and recovering one app. On Sunday at
04:00, dump globals and then every App database. Encrypt before writing to
`/srv/pgbackrest/logical/`, and keep the newest eight sets:

```bash
pg_dumpall --globals-only | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 \
  -pass file:/etc/alexandria/logical-dump.key -out globals-<date>.sql.enc
pg_dump -Fc <database> | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 \
  -pass file:/etc/alexandria/logical-dump.key -out <database>-<date>.dump.enc
```

Run with `pipefail` and write to a temporary name first, so a failed dump never
replaces a good one. Add each file's SHA-256 to the set's manifest.

## B3: five-minute checks

A systemd timer runs every five minutes and reports to one Healthchecks.io check
(`DATA-11`). It pings success only when every signal passes, and `/fail`
otherwise. The ping body is empty. The ping URL is in Ansible Vault.

| Signal | Fails when |
| --- | --- |
| Mounts | `/srv/pgdata` or `/srv/pgbackrest` is not mounted from its expected source |
| PostgreSQL | `pg_isready` fails on `192.168.0.15` |
| Archive | A `.ready` file in `pg_wal/archive_status` is older than 15 minutes |
| Backup | The last successful backup is older than 26 hours, or the last full older than 8 days |
| Logical dump | The newest set is older than 8 days |
| Capacity | `/`, `/srv/pgdata`, or `/srv/pgbackrest` is at least 70 percent full |
| TLS | The served certificate expires within 30 days |

The archive signal measures waiting WAL, not the age of the last archived
segment: an idle database archives nothing and is still healthy. Bound each NFS
access with `timeout`, because a hard mount blocks while the Synology is down.

Set Healthchecks.io to a five-minute period and a ten-minute grace time. Test the
alert by stopping the timer.

## B4: restore

Always restore to a scratch cluster first, never over live data (`DATA-10`).

```bash
sudo pg_createcluster 19 scratch --datadir=/srv/pgdata/19/scratch --port=5543
sudo -u postgres pgbackrest --stanza=main --pg1-path=/srv/pgdata/19/scratch \
  --delta --archive-mode=off --type=time --target="<YYYY-MM-DD HH:MM:SS+00>" \
  --target-action=promote restore
sudo pg_ctlcluster 19 scratch start
```

`--archive-mode=off` is essential: without it, the promoted scratch cluster would
write its own WAL into the live repository. To restore to the latest archived
commit, omit `--type`, `--target`, and `--target-action`.

Validate before using the result:

1. `pg_is_in_recovery()` is false, and the newest expected row is present.
2. `sudo -u postgres /usr/lib/postgresql/19/bin/pg_amcheck --port=5543 --all
   --install-missing` reports no error.
3. Row counts per table match expectations for the target time.
4. Before any app uses the restored data, that app's own check passes. For
   Mouseion, that is a sign-in, opening a book, and a completed background job.

Then choose the path that fits:

- **One app lost data:** `pg_dump` its database from the scratch cluster, restore
  it on the live server under a temporary name, stop the app, and rename. Other
  apps are unaffected.
- **The whole server is lost:** rebuild `db01` through
  [provisioning](provisioning.md), restore into the empty `main` cluster with
  archiving left on, reapply the current passwords
  ([P7](provisioning.md#p7-passwords)), and take a full backup.

Remove the scratch cluster with `pg_dropcluster --stop 19 scratch` afterwards.

Hard stop: the scratch cluster would take `/srv/pgdata` past 70 percent, or any
validation step fails.

## B5: recovery exercises

| Exercise | When | Passes when |
| --- | --- | --- |
| Scratch restore | Before the first cutover, then quarterly | `B4`'s validation passes |
| Replacement VM | Annually | A rebuilt VM serves a validated restore within 8 hours |

Both must also show no more than 15 minutes between the last commit and the
restored state (`DATA-02`). Record the date, backup used, target time, measured
loss and duration, and verdict under `docs/evidence/`.
