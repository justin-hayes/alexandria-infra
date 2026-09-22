# PostgreSQL operations procedures

Lifecycle procedures for the deferred PostgreSQL service. Every procedure states
prerequisites, authoritative inputs, commands, expected observations, hard
stops, rollback or rebuild, and retained evidence (`LIFE-11`). None of these is
applied by this effort (`DATA-12`).

## Monitoring and capacity

The five-minute check in
[backup-and-recovery B3](backup-and-recovery.md#b3-five-minute-checks) is the
authoritative signal for disk, mount, PostgreSQL, archive, backup, repository,
capacity, and TLS state (`DATA-11`).

- Disk and repository alert at 70 percent and must be expanded before 80
  percent.
- Expand the Synology export or the encrypted data volume before 80 percent,
  never by deleting archive or live data.
- To grow the data volume: grow the OpenTofu disk, then `cryptsetup resize
  pgdata` and `resize2fs /dev/mapper/pgdata`.

Hard stop: usage at or above 80 percent, or any failed signal. Retained
evidence: the sanitized check log and capacity history.

## Certificate rotation

Ansible owns the private CA and one-year server certificate (`DATA-06`). Renew
before it expires; only the public CA is committed.

1. Confirm current validity: `openssl x509 -in server.crt -noout -enddate`.
2. Generate a new key and CSR with the same SAN set as
   [provisioning P4](provisioning.md#p4-pki).
3. Sign the one-year server certificate with the CA.
4. Install the new key and certificate, `chown postgres:postgres` and
   `chmod 600 server.key`, then reload: `SELECT pg_reload_conf();`.
5. Verify the served chain and hostname:
   `openssl s_client -connect 192.168.0.14:5432 -verify_hostname postgres.mouseion.svc.cluster.local -starttls postgres`.

Expected observation: the served certificate matches the new SAN set, the
hostname verifies, and existing `sslmode=verify-full` clients keep connecting.

Hard stop: fewer than 14 days remaining, a SAN mismatch, or a failed
verification. Rollback: restore the previous certificate and key and reload;
keep both until the new one is proven.

Retained evidence: the new `notAfter`, SAN output, and verification result.

## Password rotation

Bitwarden is authoritative for the database password (`DATA-08`). There is no
second authority, and PostgreSQL holds one password per role, so rotate inside a
maintenance window.

1. Stop Mouseion (platform action) so no client holds the old password.
2. Write the new generated value to the Bitwarden `mouseion` project under the
   mapped secret key.
3. Ansible fetches it transiently and `ALTER ROLE mouseion PASSWORD :'pw'`.
4. Force ESO to reconcile so the `mouseion` namespace Secret matches.
5. Start Mouseion and verify a `sslmode=verify-full` login and a healthy
   readiness check.

Expected observation: the old password no longer authenticates, the new one
does, ESO reports the Secret synced, and Mouseion becomes ready.

Hard stop: Mouseion still running, the new value absent from Bitwarden, or the
old value retained anywhere. Never stage a divergent local password.

Retained evidence: the redacted rotation summary and the successful login and
readiness results.

## Minor upgrade

A minor upgrade stays within PostgreSQL 17 and changes nothing structural.

1. Prerequisites: `pgbackrest check` passes and a full backup within 24 hours.
2. Announce the window and stop Mouseion.
3. Install the new `postgresql-17` packages.
4. Restart the cluster, then verify `pg_lsclusters`, `select version()`, TLS, and
   archive continuity with `pgbackrest info`.
5. Start Mouseion and verify readiness.

Expected observation: the version advances within 17.x, the cluster is online,
an archive is pushed after restart, and Mouseion is ready.

Hard stop: no verified backup, a version outside 17.x, a downgrade, or a failed
archive after restart. Rollback: reinstall the previous package version and
restore from the full backup if the data directory is affected.

Retained evidence: before-and-after version output, the backup reference, and
the archive check.

## Major upgrade

A major upgrade, for example PostgreSQL 17 to 18, requires a tested restore and
a maintenance window. Run it with a fresh full backup and a known-good restore
available.

1. Prerequisites: full backup within 24 hours, a successful isolated restore
   from the previous drill, and `pg_upgrade --check` passing on a staging copy.
2. Stop Mouseion and PostgreSQL.
3. Preferred path: `pg_upgrade` into the new encrypted major-version directory.
   Use `--copy` when an independent rollback copy is required, or `--link` when
   the pre-upgrade full backup plus a verified isolated restore is the rollback
   path. `--link` shares data files with the old cluster and is **not** itself an
   independent rollback copy.
4. Fallback path: restore the latest logical dump into the new cluster, then
   reapply the current Bitwarden password and rerun Mouseion migrations.
5. Validate with `pgbackrest check`, `pgbackrest verify`, row counts, and a
   known application query before starting Mouseion.

Expected observation: the new major version is online, checks and verifications
pass, and Mouseion is ready.

Hard stop: `pg_upgrade --check` reports an incompatible extension, no
known-good restore or `--copy` rollback copy exists, or validation fails.
Rebuild and restore rather than repair (`LIFE-06`).

Retained evidence: `pg_upgrade` output, the pre-upgrade backup reference, and
the validation results.

## Failure procedures

### Disk or mount failure

Hard stop: do not accept writes and do not force-open an unrecognized device.

1. Confirm the LUKS device and filesystem state with `cryptsetup status` and
   `lsblk`.
2. If the device is ambiguous or corrupt, rebuild from the most recent chain per
   [backup and recovery B4](backup-and-recovery.md#b4-isolated-restore-and-pitr).
3. Reconcile the current Bitwarden password and cut over the EndpointSlice only
   after validation.

Evidence: device state and the restore report.

### PostgreSQL process failure

1. Inspect `pg_isready`, `pg_ctlcluster 17 main status`, and the PostgreSQL log.
2. Restart once when the cause is clear; watch crash recovery to completion.
3. If crash recovery repeats, data corruption is suspected, or the cause is
   ambiguous, rebuild and restore.

Hard stop: repeated crash recovery or suspected corruption. Evidence: log
excerpts and, if restored, the restore report.

### Archive failure

`archive-push` failures grow `pg_wal`. Restore repository reachability; never
delete WAL by hand.

1. Confirm the Synology export is mounted and `pgbackrest check` passes.
2. Re-run `pgbackrest --stanza=mouseion archive-push` for the pending segment.
3. If `pg_wal` grows or disk passes 80 percent, stop and expand capacity first.

Hard stop: manual WAL deletion or accepting writes above 80 percent. Evidence:
the archive backlog and the resolved error.

### Backup repository unreachable

1. Confirm the export and `pgbackrest check`; existing chains remain valid.
2. PostgreSQL keeps serving while archives queue; alert and monitor capacity.
3. Resume backups when the export returns; never reset the stanza to clear an
   error.

Hard stop: deleting or reinitialising the repository to silence an alert.
Evidence: the outage window and the resumed `pgbackrest info`.

### TLS failure

Clients using `sslmode=verify-full` fail closed. Renew the certificate per the
certificate rotation procedure; if the CA or key is lost, stop clients, rebuild
the CA and certificate, distribute the public CA, and restart clients.

Hard stop: attempting to bypass verification or disable TLS. Evidence: the new
certificate's SAN and `notAfter`.

### Total `services01` loss

1. Rebuild the VM from the Template and re-run
   [provisioning](provisioning.md).
2. Restore from the Synology repository per
   [backup and recovery B4](backup-and-recovery.md#b4-isolated-restore-and-pitr),
   either onto the rebuilt VM or a replacement VM.
3. Reconcile the current Bitwarden password, validate, and cut over the
   EndpointSlice.

This path is timed by the annual replacement-VM exercise in
[backup and recovery B5](backup-and-recovery.md#b5-rpo-and-rto-exercises) and
must meet the eight-hour RTO.

Hard stop: ambiguous ownership or datastore state. Rebuild from source rather
than repair (`LIFE-06`). Evidence: the full timestamped rebuild and restore
report.
