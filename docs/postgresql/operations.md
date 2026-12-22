# PostgreSQL operations procedures

## Monitoring and capacity

The [five-minute check](backup-and-recovery.md#b3-five-minute-checks) is the
authoritative health signal (`DATA-11`). It alerts at 70 percent full; expand
before 80 percent, and never free space by deleting WAL or backups.

- Data disk: raise its size in OpenTofu, apply, then run `resize2fs` on the
  device.
- Backup share: raise its quota in DSM.

## Reboots

`db01` never reboots itself. Debian security updates install automatically;
reboot at a quiet time when `/var/run/reboot-required` exists. Every app loses its
database for the duration. Finish with
[P9](provisioning.md#p9-unattended-start).

## Certificate rotation

The check alerts 30 days before expiry (`DATA-06`). Keep the CA directory
outside the repository; the CA private key is stored in Ansible Vault as
`vault_postgresql_ca_key` and never reaches `db01`.

1. Issue a new server certificate from the existing CA through
   [P4](provisioning.md#p4-pki):

   ```bash
   scripts/issue-postgresql-certificate.sh issue \
     --ca-dir /path/to/postgresql-ca --out /path/to/postgresql-server
   ```

   Use `--name` or `--address` only if the Subject Alternative Names change.
2. Store the new `server.crt` and `server.key` in Ansible Vault as
   `vault_postgresql_server_cert` and `vault_postgresql_server_key`.
3. Install it with Ansible and run `SELECT pg_reload_conf();`.
4. Verify from dev01:

   ```bash
   openssl s_client -connect 192.168.0.15:5432 -starttls postgres \
     -CAfile postgresql-ca.crt -verify_hostname postgres.infra.justinhayes.me \
     -verify_return_error </dev/null
   ```

Clients trust the CA, so they need no change. Replacing the CA itself requires
running `init-ca`, committing the new public `ca.crt` at
`ansible/files/postgresql-ca.crt`, storing the new `ca.key` in Ansible Vault as
`vault_postgresql_ca_key`, and giving every client a bundle with both CAs
first.

## Password rotation

Rotate every 180 days and after suspected exposure (`DATA-08`). For Mouseion:

1. Stop `web` on dev01.
2. Replace the value in Bitwarden.
3. Run `ansible/playbooks/database.yml`.
4. Update `MOUSEION_DB_PASSWORD` in dev01's `.env`.
5. Start `web` and confirm it is healthy.

## Minor upgrade

Apply within 30 days of release, after reading the release notes.

1. Confirm `pgbackrest check` passes and a backup exists from the last 24 hours.
2. Tell app users, then run
   `apt-get install --only-upgrade postgresql-19 postgresql-client-19 pgbackrest`.
3. Confirm `SELECT version()`, `pgbackrest check`, and each app's health.

Rollback: install the previous package version.

## Major upgrade

A major upgrade moves every App database at once. Confirm that every app and
pgBackRest support the new version first.

1. Rehearse on a scratch cluster restored through
   [B4](backup-and-recovery.md#b4-restore).
2. Take a full backup and stop every app.
3. Run `pg_upgrade` in copy mode, which leaves the old cluster intact.
4. Run `pgbackrest stanza-upgrade` and take a full backup.
5. Validate and start the apps. Drop the old cluster after two weeks.

Rollback: before any app writes, start the old cluster.

## Failure procedures

- **PostgreSQL is down:** read `journalctl -u postgresql@19-main`. Restart once
  if the cause is clear. If crash recovery repeats, restore.
- **The data disk is missing or damaged:** do not format it. Restore to a rebuilt
  VM.
- **Archiving is failing:** PostgreSQL keeps serving while WAL accumulates on
  `/srv/pgdata`. Restore access to the Synology before the disk passes 80 percent.
  Never delete WAL or recreate the stanza to clear the alert.
- **TLS verification is failing:** renew the certificate. Never lower `sslmode`.
- **`db01` is lost:** follow the whole-server path in
  [B4](backup-and-recovery.md#b4-restore).
