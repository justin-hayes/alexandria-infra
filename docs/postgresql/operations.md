# PostgreSQL operations procedures

## Monitoring and capacity

The [five-minute check](backup-and-recovery.md#b3-five-minute-checks) is the
authoritative health signal (`DATA-11`). It alerts at 70 percent full; expand
before 80 percent, and never free space by deleting WAL or backups.

- Data disk: raise its size in OpenTofu, apply, then run `resize2fs` on the
  device.
- Backup share: raise its quota in DSM.

Prometheus on `node03` collects `db01` machine metrics from Debian's
`prometheus-node-exporter` on TCP 9100. It listens on `db01`'s own address only
and reads extra metrics from `/var/lib/alexandria/metrics`, which the playbook
creates owned by `postgres` with mode `0755`. The firewall admits only
`metrics_client_address` (`192.168.0.12` by default, set in
`ansible/group_vars/all/vars.yml`); the playbook refuses a value that is not one
exact IPv4 address, and changing the address replaces the old firewall rule on
the next run.

Prometheus also collects PostgreSQL metrics from Debian's
`prometheus-postgres-exporter` on TCP 9187. The Debian exporter listens on
loopback only (`127.0.0.1:19187`) and waits for `network-online.target` through
a systemd drop-in. The playbook writes `/etc/default/prometheus-postgres-exporter`
owned by `prometheus:prometheus` with mode `0640`, setting
`DATA_SOURCE_NAME='host=/run/postgresql user=prometheus dbname=postgres'` and
`ARGS="--web.listen-address=127.0.0.1:19187"`. On `postgresql_listen_address`
(set in `ansible/group_vars/database.yml`), port 9187 is served by the
`alexandria-postgres-metrics-proxy` service, which forwards only `/metrics` to
the Debian exporter and returns 404 for other paths such as `/probe`. TCP 9187
uses the same `metrics_client_address` admission as port 9100.

The exporter signs in over the local socket as the role `prometheus`, matching
the system user through the existing `local all all peer` rule in
`pg_hba.conf`, so no password or remote login is added. The playbook keeps the
role at `LOGIN` with no other attribute, `CONNECTION LIMIT 3`, no password,
membership in `pg_monitor` only, and ownership of nothing. It connects to the
`postgres` database, not to an App database, and reports `pg_up`, WAL archiver
failures in `pg_stat_archiver_failed_count`, and `pg_database_size_bytes` for
each database, including App databases the role cannot connect to.

## Reboots

`db01` never reboots itself. Debian security updates install automatically;
reboot at a quiet time when `/var/run/reboot-required` exists. Every app loses its
database for the duration. Finish with
[P9](provisioning.md#p9-unattended-start).

## Certificate rotation

The check alerts 30 days before expiry (`DATA-06`). Renew with the same script
and CA as commissioning ([P4](provisioning.md#p4-pki)); the CA private key is
stored in Ansible Vault as `vault_postgresql_ca_key` and never reaches `db01`.
Certificate changes apply with a reload, not a PostgreSQL restart. The same CA
also signs the object store certificate for `s3.infra.justinhayes.me`; renewing
or replacing it follows [G4](../garage/provisioning.md#g4-tls) and
[Garage certificate renewal](../garage/operations.md#certificate-renewal).

Prerequisites and authoritative inputs:

- The CA directory outside the repository holding `ca.key`, `ca.crt`, and
  `ca.srl`, matching the CA private key stored in Ansible Vault as
  `vault_postgresql_ca_key`; the committed public CA is
  `ansible/files/postgresql-ca.crt`.
- The current `vault_postgresql_server_cert` and
  `vault_postgresql_server_key` values in Ansible Vault, so rollback can
  restore them.
- The control machine with this repository, `openssl`, Ansible Vault access,
  and access to run `ansible/playbooks/database.yml`.

1. Issue the renewed certificate from the existing CA into a fresh, empty
   temporary output directory outside the repository:

   ```bash
   NEW_CERT_DIR=$(mktemp -d)
   scripts/issue-postgresql-certificate.sh issue \
     --ca-dir /path/to/postgresql-ca --out "$NEW_CERT_DIR"
   ```

   Use `--name` or `--address` only if the Subject Alternative Names change.
   Never reuse an earlier output directory: the script refuses existing
   `server.key` or `server.crt` and never overwrites files.
2. Store `$NEW_CERT_DIR/server.crt` and `$NEW_CERT_DIR/server.key` in Ansible
   Vault as `vault_postgresql_server_cert` and `vault_postgresql_server_key`
   (for example with `ansible-vault edit`). Never print, commit, or log the
   private key, and remove the temporary directory after storing both values.
3. Install and reload with the database playbook:

   ```bash
   cd ansible
   ansible-playbook playbooks/database.yml
   ```

   The playbook installs the certificate and mode-`0600` key and reloads
   PostgreSQL; no PostgreSQL restart is needed. If reloading directly, run
   `SELECT pg_reload_conf();` or `pg_ctlcluster 19 main reload`.
4. Verify from dev01:

   ```bash
   openssl s_client -connect 192.168.0.15:5432 -starttls postgres \
     -CAfile postgresql-ca.crt -verify_hostname postgres.infra.justinhayes.me \
     -verify_return_error </dev/null
   ```

   Expected observation: the handshake succeeds, the chain verifies to the
   committed CA (`Verify return code: 0 (ok)`), the hostname matches, and the
   served certificate has the expected serial and expiry more than 30 days
   out.

Clients trust the CA, so they need no change.

Hard stops: the script refuses an output or CA directory inside the repository,
existing files or symlinks, or unusable CA state; stop and issue into a new
empty directory rather than moving or deleting existing key material. Stop if
`vault_postgresql_server_cert` or `vault_postgresql_server_key` is missing, the
certificate and key do not match, or verification in step 4 fails; never lower
`sslmode` or disable verification.

Rollback: restore the previous `vault_postgresql_server_cert` and
`vault_postgresql_server_key` values in Ansible Vault, rerun
`ansible/playbooks/database.yml`, and repeat the step 4 verification.

Rebuild: replacing the CA itself requires running `init-ca` to a new directory
outside the repository, committing the new public `ca.crt` at
`ansible/files/postgresql-ca.crt`, storing the new `ca.key` in Ansible Vault as
`vault_postgresql_ca_key`, issuing the server certificates for both
`postgres.infra.justinhayes.me` and `s3.infra.justinhayes.me` through this
procedure and [G4](../garage/provisioning.md#g4-tls), and giving every
PostgreSQL and object store client a bundle with both CAs first. If the CA
directory state is missing, ambiguous, or corrupt, stop and rebuild it through
[P4](provisioning.md#p4-pki) instead of repairing it in place (`LIFE-06`).

Retained evidence: record the date, certificate serial and expiry, commands run,
verification result, and rollback decision under `docs/evidence/`; never include
private keys or Ansible Vault values.

## Password rotation

Rotate every 180 days and after suspected exposure (`DATA-08`). For Mouseion:

1. Replace `mouseion.database.password` in Bitwarden (project `mouseion`).
2. Refresh the `ExternalSecret` and confirm that it synced after step 1:

   ```bash
   kubectl --context alexandria-talos -n mouseion annotate externalsecret \
     mouseion-database force-sync="$(date +%s)" --overwrite
   kubectl --context alexandria-talos -n mouseion get externalsecret \
     mouseion-database \
     -o jsonpath='{.status.conditions[?(@.type=="Ready")].status} {.status.refreshTime}{"\n"}'
   ```

   It prints `True` and a time after step 1; repeat until it does.
3. At once, run `ansible/playbooks/database.yml`, which sets the role
   password. The running Pod keeps the old one, so its new connections fail
   until step 4; a Pod that restarts already reads the new Secret.
4. Restart the web Deployment and confirm it is healthy:

   ```bash
   kubectl --context alexandria-talos -n mouseion rollout restart \
     deployment/mouseion-web
   kubectl --context alexandria-talos -n mouseion rollout status \
     deployment/mouseion-web --timeout=10m
   ```

   Sign in to confirm that Mouseion works.

Until the [ADR 0013 §5](../adr/0013-mouseion-runs-on-the-cluster.md)
retirement, the stopped Compose deployment is the way back and holds its own copy
of the password. Update that host's runtime settings with the new value too, or
defer the rotation until after the retirement. Afterwards only the cluster path
applies.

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
