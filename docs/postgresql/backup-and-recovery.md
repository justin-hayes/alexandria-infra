# PostgreSQL backup and recovery procedures

These procedures implement encrypted backup to Synology, the five-minute
checks, and isolated restore for the deferred PostgreSQL service. They are **not
yet applied** (`DATA-12`).

## B1: pgBackRest geometry and retention

Ansible owns the pgBackRest configuration; Synology owns the export (`DATA-09`).
The export is a dedicated 300 GiB encrypted NFS volume. `PGDATA` is never on
NFS.

```bash
apt-get install -y pgbackrest nfs-common
install -d -m 0750 /srv/pgbackrest
```

Mount the export at `/srv/pgbackrest` in `/etc/fstab` with the exact server and
path fixed at provisioning time and recorded as evidence, not guessed here:

```conf
<synology-nfs-server>:/<pgbackrest-export>  /srv/pgbackrest  nfs  vers=4.1,_netdev,hard,noatime  0  0
```

`/etc/pgbackrest/pgbackrest.conf` — the repository cipher key comes from Ansible
Vault and is never committed:

```conf
[global]
repo1-type=posix
repo1-path=/srv/pgbackrest/mouseion
repo1-cipher-type=aes-256-cbc
repo1-cipher-pass=<from Ansible Vault; never committed>
repo1-retention-full=4
repo1-retention-full-type=count
repo1-retention-archive-type=full
repo1-retention-archive=4
compress-type=zst
process-max=2
start-fast=y
log-level-console=info

[mouseion]
pg1-path=/srv/pgdata/17/main
pg1-port=5432
pg1-user=postgres
```

Initialise the stanza once, then schedule. Weekly full and daily differential
backups run from systemd timers. `repo1-retention-full=4` with archive retention
keyed to fulls keeps **four complete chains**.

```bash
pgbackrest --stanza=mouseion stanza-create
pgbackrest --stanza=mouseion check
systemctl enable --now pgbackrest-full.timer pgbackrest-diff.timer
```

- Full: Sunday 02:00.
- Differential: Monday-Saturday 02:00.
- Archive timeout: five minutes, set as `archive_timeout = 300` in `P5`.
  Because `archive_command` ships each completed WAL segment immediately, the
  committed-data window is bounded by `archive_timeout` plus the not-yet-
  archived segment, comfortably inside the 15-minute objective.

Eight weekly encrypted logical dumps with globals are retained alongside the
repository. Encrypt before the file leaves `services01` using a key held in
Ansible Vault, and record a sha256 manifest for each dump:

```bash
sudo -u postgres pg_dumpall --globals-only | <encrypt> > weekly-globals-<date>.sql.enc
sudo -u postgres pg_dump -Fc mouseion | <encrypt> > weekly-mouseion-<date>.dump.enc
sha256sum weekly-*.enc >> weekly-manifest-<date>.sha256
```

Expected observation: `pgbackrest --stanza=mouseion info` lists four full chains,
the most recent full and differential within their windows, and archive
continuity; the export holds at most eight weekly dump pairs.

Hard stop: repository ciphering is off, retention is not count-based, the export
is used for live data, or `pgbackrest check` fails. Never delete WAL or a chain
by hand.

Retained evidence: `pgbackrest info` output, the retention listing, and the
weekly dump manifest.

## B2: backup verification

Weekly, before relying on a chain:

```bash
pgbackrest --stanza=mouseion check
pgbackrest --stanza=mouseion verify
pgbackrest --stanza=mouseion info --output=json
```

`verify` reads repository checksums and exercises restore paths without touching
live data. A failed `check` or `verify` is a hard stop for accepting new backups
until corrected.

Retained evidence: the weekly `info` and `verify` summaries.

## B3: five-minute checks

Ansible installs a systemd timer that runs every five minutes and reports the
service state to Healthchecks.io (`DATA-11`). The Healthchecks.io ping URL is an
operational credential held in Ansible Vault and never committed.

Reported signals:

| Signal | Check |
| --- | --- |
| Disk | LUKS device present and `/srv/pgdata` usage |
| Mount | `/srv/pgdata` mounted from the LUKS mapper, not NFS |
| PostgreSQL | `pg_isready` on loopback succeeds |
| Archive | Age of the newest archived WAL is under the five-minute window |
| Backup | Most recent full and differential are inside their windows |
| Repository | Synology export reachable and `pgbackrest check` passes |
| Capacity | Live-data and repository usage against thresholds |
| TLS | Days until `server.crt` `notAfter` |

Thresholds: disk and repository alert at 70 percent and **must be expanded
before 80 percent**. The check emits one sanitized line per signal and pings
Healthchecks.io with the aggregate result.

```bash
systemctl enable --now postgresql-check.timer
systemctl list-timers postgresql-check.timer
journalctl -u postgresql-check.service -n 50
```

Expected observation: the timer fires every five minutes, the service exits
zero, and the Healthchecks.io history shows a ping at the five-minute interval.

Hard stop: a missing ping, a failed signal, or disk or repository usage at or
above 80 percent. Expand capacity before accepting new writes.

Retained evidence: the Healthchecks.io history and a sanitized sample of the
check log.

## B4: isolated restore and PITR

Restore always targets isolated encrypted storage and switches the EndpointSlice
only after validation (`DATA-10`). Never restore over live `PGDATA`.

### Provision isolated storage

Create or attach a separate encrypted target. On the same VM for a drill, use a
second LUKS volume mounted at `/srv/pgrestore`; for a replacement-VM exercise,
build the encrypted replacement VM first per
[provisioning](provisioning.md#p2-guarded-luks2-initialization).

```bash
cryptsetup open --key-file /run/luks.key /dev/disk/by-id/<restore-device> pgrestore
mkfs.ext4 -L pgrestore /dev/mapper/pgrestore
install -d -o postgres -g postgres -m 0700 /srv/pgrestore
mount /dev/mapper/pgrestore /srv/pgrestore
```

### Point-in-time restore

Choose the target as the latest transaction before the failure. `--type=time`
with `--target-action=promote` restores to an isolated path:

```bash
pgbackrest --stanza=mouseion --type=time \
  --target="<YYYY-MM-DD HH:MM:SS+00>" --target-action=promote \
  --pg1-path=/srv/pgrestore/17/main restore
```

Start the restored cluster on an isolated, loopback-only port and keep it
read-only until validated:

```bash
pg_ctl -D /srv/pgrestore/17/main -o "-p 5543 -c listen_addresses=localhost -c hot_standby=on" start
psql -p 5543 -d mouseion -c "select pg_is_in_recovery();"
```

Validation gates (all required before any cutover):

1. `pg_is_in_recovery()` and the target time are consistent.
2. `pgbackrest verify` passes against the restored path.
3. The `P2` sha256 canary, if present, matches.
4. Row and table counts and a known application query match expectations.
5. `pg_controldata` reports a consistent state with no unexpected shutdown
   ambiguity.

### Credential reconciliation

A restored cluster carries the password hash from the backup. Reapply the
**current** Bitwarden value so Mouseion's ESO-delivered secret matches
(`DATA-08`). Fetch the value transiently into a mode-`0600` file and remove it
after use:

```bash
# Write the current Bitwarden value into /run/pg-pw via the Ansible path used in
# provisioning P7. The value never reaches shell history or Ansible output.
psql -p 5543 -v pw="$(cat /run/pg-pw)" -c "ALTER ROLE mouseion PASSWORD :'pw';"
shred -u /run/pg-pw
```

### EndpointSlice cutover

Cut over only after every validation gate passes. Snapshot the current endpoint,
then replace the single address in the `postgres` EndpointSlice with the
validated restore target.

```bash
kubectl -n mouseion get endpointslice postgres-1 -o yaml > endpointslice.before.yaml
kubectl -n mouseion patch endpointslice postgres-1 --type=json \
  -p='[{"op":"replace","path":"/endpoints/0/addresses/0","value":"192.168.0.14"}]'
kubectl -n mouseion get endpointslice postgres-1 \
  -o jsonpath='{.endpoints[*].addresses}'; echo
```

For an in-place rebuild the address stays `192.168.0.14`. For a replacement-VM
drill, either re-IP the replacement to `192.168.0.14` or cut the slice to the
replacement's temporary address and record it. A live patch like this is
emergency repair only: immediately record the new address in the
`alexandria-platform` desired state, reconcile, and confirm the live object
matches Git (system invariant). Confirm name resolution and a verified TLS
connection before declaring success:

```bash
getent hosts postgres.mouseion.svc.cluster.local
psql "host=postgres.mouseion.svc.cluster.local dbname=mouseion sslmode=verify-full" -c 'select 1'
```

Rollback: restore the previous EndpointSlice from `endpointslice.before.yaml`.

Hard stop: the target path collides with live `PGDATA`; the slice would hold more
than one address; any validation gate fails; the restored cluster is still in
recovery; or the password was not reconciled. Ambiguous datastore state triggers
rebuild, not repair (`LIFE-06`). Give a failed attempt one source-level
correction or 60 minutes, whichever comes first, then restore the previous
declaration (`LIFE-05`).

Retained evidence: the restore log, the validation query output, the redacted
credential reconciliation, and the EndpointSlice before-and-after diff.

## B5: RPO and RTO exercises

The objective is verified restoration within eight hours and no more than 15
minutes of committed-data loss for up to 20 GiB of live data (`DATA-02`).

- **Quarterly PITR drill**: restore to a chosen point in time in isolated
  storage, validate, and record the measured data-loss interval and restore
  duration.
- **Annual replacement-VM exercise**: rebuild a clean replacement VM, restore
  from Synology, validate, and time the full path to a served endpoint.

Measure and retain:

| Measurement | Definition | Target |
| --- | --- | --- |
| RPO | Last committed transaction time to restored target | <= 15 minutes |
| RTO | Failure declaration to validated, served restore | <= 8 hours |

Each report records date, source revisions, backup chain used, target time,
validation results, measured RPO and RTO, and the final verdict. Reviewed
reports live under `docs/evidence/platform/` per `LIFE-04`; secrets, private
data, and unreviewed raw logs never enter Git.

Hard stop: a measured RPO above 15 minutes, an RTO above eight hours, or any
failed validation gate. Correct the cause before the next scheduled exercise.
