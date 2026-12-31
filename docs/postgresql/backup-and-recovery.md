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

Each run also writes `/var/lib/alexandria/metrics/health.prom` for Node
Exporter's textfile collector, so Prometheus records each signal. The file has
one `alexandria_health_check_ok{check="<name>"}` line, 1 or 0, for each signal
(`mounts`, `postgresql`, `archive`, `backup`, `logical_dump`, `capacity`,
`tls`) and an `alexandria_health_check_timestamp_seconds` line with the time it
last ran. The file is written beside its final name with mode `0644` and then
renamed, so a half-written file is never read. If writing it fails, the ping and
exit status do not change.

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
3. Row counts per table match expectations for the target time. Unlogged tables
   are always empty after a restore; Mouseion's `river_leader` is one.
4. Before any app uses the restored data, that app's own check passes. For
   Mouseion, the files must be restored to the same time, and `check-objects`
   runs on the restored pair before Mouseion starts
   ([K6, step 7](../garage/backup-and-recovery.md#restore-the-data)); sign-in, a
   book and a background job are tested after it starts.

### Move the restored data into live services

These steps only move data. Every app that uses what is being replaced must
already be stopped, and they start none. For Mouseion,
[Stop Mouseion](../garage/backup-and-recovery.md#stop-mouseion) first. When
done, return to the procedure that brought you here: it checks and starts the
apps. For Mouseion that is
[K6's real recovery](../garage/backup-and-recovery.md#real-recovery).

Choose the path that fits:

- **One app lost data:** copy its database from the scratch cluster to the live
  server under a temporary name. Other apps are unaffected. Exclude `amcheck`,
  which validation step 2 installed:

  ```bash
  set -o pipefail
  sudo -u postgres createdb -T template0 -O <login> <database>_restored
  sudo -u postgres pg_dump -p 5543 -Fc --exclude-extension=amcheck <database> |
    sudo -u postgres pg_restore -d <database>_restored --exit-on-error
  sudo -u postgres psql -d <database>_restored -c 'ANALYZE'
  ```

  Without `ANALYZE`, the app starts with no planner statistics and its first
  queries can be very slow.

  Swap the names:

  ```sql
  BEGIN;
  ALTER DATABASE <database> RENAME TO <database>_damaged;
  ALTER DATABASE <database>_restored RENAME TO <database>;
  COMMIT;
  ```

  Run `ansible/playbooks/database.yml`. `pg_dump` does not copy the database's
  own privileges, and the playbook restores them. Drop the damaged copy once the
  app is healthy.
- **The whole server is lost:**
  1. Rebuild `db01` through [provisioning](provisioning.md). With the retained
     backup repository, provisioning stops in its restore-ready state: the
     data disk and backup share are mounted, PostgreSQL 19 and pgBackRest are
     installed and configured for stanza `main`, and no `main` cluster is
     created or started. It does not create the stanza, run
     `pgbackrest check`, or archive fresh WAL into the retained repository.
  2. Restore into the scratch cluster with `--archive-mode=off` and validate it
     with the four checks above. `--archive-mode=off` keeps the promoted
     scratch cluster from writing WAL into the live repository, so the whole
     validation run leaves the repository unchanged. Record the validation
     result, then remove the scratch cluster as described below so two copies
     do not take `/srv/pgdata` past the 70 percent hard stop.
  3. Make the replacement `main` cluster serve the validated restore. Create
     an empty stopped cluster on the data disk and restore the same backup and
     target into it, this time with archiving enabled (omit
     `--archive-mode=off`):

     ```bash
     sudo pg_createcluster 19 main --datadir=/srv/pgdata/19/main \
       --locale=en_US.UTF-8
     sudo -u postgres pgbackrest --stanza=main --pg1-path=/srv/pgdata/19/main \
       --delta --type=time --target="<YYYY-MM-DD HH:MM:SS+00>" \
       --target-action=promote restore
     ```

     If the scratch validation restored the latest archived commit, omit
     `--type`, `--target`, and `--target-action` here too. Restoring from
     stanza `main` restores the original system identifier, so new WAL
     continues in the existing repository instead of contaminating it.
  4. Run [provisioning](provisioning.md) again through the database playbook:

     ```bash
     cd ansible
     ansible-playbook playbooks/database.yml
     ```

     It writes P5's `archive_mode = on` and
     `archive_command = 'pgbackrest --stanza=main archive-push %p'`, installs
     TLS, starts PostgreSQL on the restored data and promotes it, keeps the
     existing stanza and verifies it with `pgbackrest check`, and reapplies
     the current passwords from Bitwarden
     ([P7](provisioning.md#p7-passwords)).
  5. Confirm recovery is finished and the restored state matches the validated
     scratch result, then take a full backup and confirm the stanza is healthy:

     ```bash
     sudo -u postgres psql -Atqc 'select pg_is_in_recovery()'
     sudo -u postgres pgbackrest --stanza=main --type=full backup
     sudo -u postgres pgbackrest --stanza=main check
     ```

     `pg_is_in_recovery()` returns `f`; confirm the
     [P8](provisioning.md#p8-client-admission) check passes, and
     retain sanitized evidence under `docs/evidence/`.

Remove the scratch cluster with `pg_dropcluster --stop 19 scratch` afterwards.

Hard stop: the scratch cluster would take `/srv/pgdata` past 70 percent, or any
validation step fails.

Every recovery ends with a sanitized verifier report under
`docs/evidence/platform/` (`LIFE-03`, `LIFE-04`). When Mouseion's database was
restored, it is the `MouseionReady` report that
[K6's real recovery](../garage/backup-and-recovery.md#start-mouseion) takes
after Mouseion starts, from an admitted control machine.

## B5: recovery exercises

| Exercise | When | Passes when |
| --- | --- | --- |
| Scratch restore | Before the first cutover, then quarterly | `B4`'s validation passes |
| Replacement VM | Annually | A rebuilt VM serves a validated restore within 8 hours |

Both must also show no more than 15 minutes between the last commit and the
restored state (`DATA-02`). Record the date, backup used, target time, measured
loss and duration, and verdict under `docs/evidence/`.

[K6's](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together)
test restore meets both quarterly exercises, this one and
[K5's](../garage/backup-and-recovery.md#k5-recovery-exercises), when files and
database are restored together. It passes only if `check-objects` does.
