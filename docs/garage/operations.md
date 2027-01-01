# Garage operations procedures

Run everything from the trusted control machine.

## Upgrading Garage

Prerequisites and authoritative inputs:

- Read the upstream Garage release notes for the target version and confirm it
  can read the existing metadata. If a downgrade is unsupported after a metadata
  migration, treat the upgrade as a rebuild and restore.
- The target version's upstream static binary URL and its SHA-256 checksum,
  matching the `dxflrs/garage:<version>` image.
- The control machine with this repository, Ansible Vault access, and access to
  apply `ansible/playbooks/object-store.yml`.

1. Read the release notes for the target version. Note any irreversible metadata
   migration and confirm the rollback path. Take a fresh backup before upgrading
   when the release notes require it.
2. Update `object_store_garage_version`, `object_store_garage_download_url`, and
   `object_store_garage_sha256` in `ansible/group_vars/object_store.yml`.
3. Apply the playbook:

   ```bash
   cd ansible
   ansible-playbook playbooks/object-store.yml --limit 192.168.0.16
   ```

   The playbook downloads the new binary, verifies the SHA-256 before replacing
   `/usr/local/bin/garage`, and restarts Garage when the binary changes. A
   checksum mismatch stops the run before the binary is replaced or Garage
   restarts.
4. Check the running service on `obj01` after the restart, not only the binary
   on disk:

   ```bash
   systemctl is-active garage.service
   systemctl show -p MainPID --value garage.service
   garage health
   ```

   Expected observation: the service is active, its `MainPID` was assigned by
   the restart (not the process from before the upgrade), `garage health` exits
   0, and the next playbook run reports `changed=0`. `garage --version` reports
   only the binary on disk; confirm the running server is healthy after the
   restart.

Hard stops: a checksum mismatch or a failed download stops the playbook before
the binary is replaced or Garage restarts. If health does not pass after the
restart, stop serving apps and follow the recovery procedure instead of
downgrading across an unsupported metadata migration.

Rollback: restore the previous version, URL, and checksum and rerun the
playbook only when the release notes confirm the metadata can still be read.
Otherwise rebuild `obj01` and restore each bucket through S3.

Record the versions, command results, and rollback decision under
`docs/evidence/`; never include secret material.

## Certificate renewal

The five-minute check alerts 30 days before expiry (`OBJ-05`). Renew with the
same script and CA as commissioning ([G4](provisioning.md#g4-tls)); the CA
private key is stored in Ansible Vault as `vault_postgresql_ca_key` and never
reaches `obj01`. Certificate changes apply with an nginx reload, not a Garage
restart.

Prerequisites and authoritative inputs:

- The CA directory outside the repository holding `ca.key`, `ca.crt`, and
  `ca.srl`, matching the CA private key stored in Ansible Vault as
  `vault_postgresql_ca_key`; the committed public CA is
  `ansible/files/postgresql-ca.crt`.
- The current `vault_object_store_server_cert` and
  `vault_object_store_server_key` values in Ansible Vault, so rollback can
  restore them.
- The control machine with this repository, `openssl`, Ansible Vault access,
  and access to run `ansible/playbooks/object-store.yml`.

1. Issue the renewed certificate from the existing CA into a fresh, empty
   temporary output directory outside the repository:

   ```bash
   NEW_CERT_DIR=$(mktemp -d)
   scripts/issue-postgresql-certificate.sh issue \
     --ca-dir /path/to/postgresql-ca --out "$NEW_CERT_DIR" \
     --name s3.infra.justinhayes.me --address 192.168.0.16
   ```

   Always pass `--name s3.infra.justinhayes.me --address 192.168.0.16`;
   omitting them selects the script's PostgreSQL defaults. Never reuse an
   earlier output directory: the script refuses existing `server.key` or
   `server.crt` and never overwrites files.
2. Store `$NEW_CERT_DIR/server.crt` and `$NEW_CERT_DIR/server.key` in Ansible
   Vault as `vault_object_store_server_cert` and
   `vault_object_store_server_key` (for example with `ansible-vault edit`).
   Never print, commit, or log the private key, and remove the temporary
   directory after storing both values.
3. Install and reload with the object store playbook:

   ```bash
   cd ansible
   ansible-playbook playbooks/object-store.yml --limit 192.168.0.16
   ```

   The playbook installs the certificate and mode-`0600` key and reloads nginx;
   Garage's process ID does not change.
4. Verify from dev01, from the root of this repository, with the public CA
   committed at `ansible/files/postgresql-ca.crt`. Define the functions in step
   0 of [K6's test restore](backup-and-recovery.md#test-restore), then:

   ```bash
   tls_check() {
     openssl s_client -connect s3.infra.justinhayes.me:443 \
       -CAfile ansible/files/postgresql-ca.crt \
       -verify_hostname s3.infra.justinhayes.me \
       -verify_return_error </dev/null
   }
   with_dev01_admitted tls_check
   ```

   dev01 is admitted until the
   [ADR 0013 §5](../adr/0013-mouseion-runs-on-the-cluster.md) retirement, and the
   guard leaves that admission as it is. After it, the guard admits dev01 for
   the check only, and removes it when the check ends, also when it fails. It
   must then print that port 443 is closed; after any `STOP`, run
   `remove_dev01` until it does.

   Expected observation: the handshake succeeds, the chain verifies to the
   committed CA (`Verify return code: 0 (ok)`), the hostname matches, and the
   served certificate has the expected serial and expiry more than 30 days out.

Clients trust the CA, so they need no change.

Hard stops: the script refuses an output or CA directory inside the repository,
existing files or symlinks, or unusable CA state; stop and issue into a new
empty directory rather than moving or deleting existing key material. Stop if
`vault_object_store_server_cert` or `vault_object_store_server_key` is missing,
the certificate and key do not match, or verification in step 4 fails; never
disable verification or lower TLS below 1.2.

Rollback: restore the previous `vault_object_store_server_cert` and
`vault_object_store_server_key` values in Ansible Vault, rerun
`ansible/playbooks/object-store.yml`, and repeat the step 4 verification.

Rebuild: replacing the CA itself requires running `init-ca` to a new directory
outside the repository, committing the new public `ca.crt` at
`ansible/files/postgresql-ca.crt`, storing the new `ca.key` in Ansible Vault as
`vault_postgresql_ca_key`, issuing the server certificates for both
`postgres.infra.justinhayes.me` and `s3.infra.justinhayes.me` through
[P4](../postgresql/provisioning.md#p4-pki), and giving every PostgreSQL and
object store client a bundle with both CAs first. If the CA directory state is
missing, ambiguous, or corrupt, stop and rebuild it through
[P4](../postgresql/provisioning.md#p4-pki) instead of repairing it in place
(`LIFE-06`).

Retained evidence: record the date, certificate serial and expiry, commands run,
verification result, and rollback decision under `docs/evidence/`; never include
private keys or Ansible Vault values.

## Key rotation

Rotate an app's key when needed or after suspected exposure (`OBJ-06`). Garage
cannot change the secret of an existing key ID, so rotation adds a new pair,
moves the app, and then retires the old ID.

Prerequisites and authoritative inputs:

- The app's entry in `ansible/group_vars/object_store.yml`, its token variable
  in Ansible Vault, and its current key ID and secret in Bitwarden Secrets
  Manager.
- The control machine with this repository, Ansible Vault access, Bitwarden
  access, the app's client environment, and access to apply
  `ansible/playbooks/object-store.yml`.

1. Choose a new access key ID and secret and store them in Bitwarden Secrets
   Manager under the app's configured `access_key_id_key` and
   `secret_access_key_key` names, replacing the old values. Garage accepts an
   imported key ID of at least 8 ASCII letters, digits, `-`, `_`, or `.`
   characters, and a secret of at least 16 graphic ASCII characters; for
   example, generate them with `openssl rand -hex 12` prefixed with `GK` and
   `openssl rand -hex 32`. Never print, commit, or log the secret values. Keep
   the old pair recoverable until the app has moved and works.
2. Apply the playbook:

   ```bash
   cd ansible
   ansible-playbook playbooks/object-store.yml --limit 192.168.0.16
   ```

   It imports the new key and grants it read and write on the app's bucket
   only. The old key stays valid until it is retired.
3. Move the app to the new key ID and secret and confirm it reads and writes
   its bucket. Do not retire the old key yet. For Mouseion:

   1. Refresh the `ExternalSecret` that carries the secret key, and confirm it
      synced after step 1 (`True` and a later time):

      ```bash
      kubectl --context alexandria-talos -n mouseion annotate externalsecret \
        mouseion-object-store force-sync="$(date +%s)" --overwrite
      kubectl --context alexandria-talos -n mouseion get externalsecret \
        mouseion-object-store \
        -o jsonpath='{.status.conditions[?(@.type=="Ready")].status} {.status.refreshTime}{"\n"}'
      ```

   2. At once, merge a reviewed `alexandria-platform` pull request that changes
      `web.objectStore.accessKeyId` in `workloads/mouseion/values.yaml`. The
      running Pod keeps the old pair until it restarts, and must not restart
      with the new secret and the old ID. Argo CD syncs the change, which
      restarts web.
   3. When the Deployment names the new ID, confirm the rollout, sign in, and
      open a book and its cover:

      ```bash
      kubectl --context alexandria-talos -n mouseion get deployment mouseion-web \
        -o yaml | grep -A1 'name: MOUSEION_S3_ACCESS_KEY_ID'
      kubectl --context alexandria-talos -n mouseion rollout status \
        deployment/mouseion-web --timeout=10m
      ```

   Until the [ADR 0013 §5](../adr/0013-mouseion-runs-on-the-cluster.md)
   retirement, the stopped Compose deployment is the way back and holds its own
   copy of the pair. Update that host's runtime settings too, or defer the
   rotation until after the retirement.
4. Add the old key ID to the app's `retired_access_key_ids` in
   `ansible/group_vars/object_store.yml` and apply the playbook again:

   ```bash
   cd ansible
   ansible-playbook playbooks/object-store.yml --limit 192.168.0.16
   ```

   The playbook deletes the old key ID. Removing a key that is already absent
   is a no-op, so a later run still reports `changed=0`.
5. Verify that the new key works, the old key receives 403, and a second
   playbook run reports `changed=0`.

Hard stops: if an existing key ID has a different secret, the playbook fails
and names the app; do not overwrite or reuse an existing key ID. Do not add the
old ID to `retired_access_key_ids` until every client uses the new pair, or the
app loses access. Never delete a bucket or object to complete a rotation.

Rollback: before the old ID is retired, it remains valid in Garage. Put the app
back on the old key ID and the old secret together; never one without the other.
For Mouseion:

1. Restore both the old key ID and the old secret in Bitwarden Secrets Manager,
   under the names of step 1.
2. Refresh the `ExternalSecret` as in step 3 and confirm it synced after the
   restore.
3. If the platform change of step 3 was merged, merge a reviewed
   `alexandria-platform` pull request that puts the old
   `web.objectStore.accessKeyId` back in `workloads/mouseion/values.yaml`, at
   once; Argo CD syncs it, which restarts web. If it was not merged, restart web
   with `kubectl --context alexandria-talos -n mouseion rollout restart
   deployment/mouseion-web`. Do not restart web before steps 1 and 2.
4. Confirm the rollout, sign in, and open a book and its cover.
5. Rerun the playbook. To remove the unused new pair, add its key ID to
   `retired_access_key_ids` and apply the playbook again. Before the
   [ADR 0013 §5](../adr/0013-mouseion-runs-on-the-cluster.md) retirement, set the
   way-back host's copy of the pair back too.

After the old key is deleted, its secret cannot be restored in
Garage; start another rotation with a fresh pair. If an app's data is in doubt,
restore its bucket through the recovery procedure instead of repairing it in
place.

Retained evidence: record the app, key ID, commands run, new key
verification, old key rejection, and rollback decision under `docs/evidence/`;
never include secret values or Ansible Vault values.

## Health check failures

The five-minute health check reports one pass or fail to Healthchecks.io
(`OBJ-11`). A failed check pings `/fail` and writes the failing signals to
`journalctl -u alexandria-object-store-healthcheck`. Act on each failing
signal:

- **Mounts:** if `/srv/garage` is missing or not the ext4 data device, do not
  format or recreate it; stop Garage and restore or rebuild as in
  [K3](backup-and-recovery.md#k3-five-minute-health-check). If
  `/srv/garage-backup` is absent, mounted from an unexpected source, or the
  Synology is unreachable, apply the playbook to restore the guarded mount and
  restore reachability to the share. Never mount another filesystem at either
  path or write backups to the system disk.
- **Garage:** inspect `journalctl -u garage.service`, `garage health`, and
  `garage block list-errors` on `obj01`. Stop apps writing new files until the
  status is `healthy` and no block errors remain. Never delete metadata, data
  blocks, or blocks' erasure entries by hand; if Garage cannot recover, rebuild
  `obj01` and restore each bucket from the newest good snapshots.
- **S3:** if listing an app bucket through the verified TLS name fails while
  Garage is healthy, inspect `systemctl status nginx`, `journalctl -u nginx`,
  the certificate expiry, the firewall rules, and the app bucket's key
  permissions. Reapply the playbook to reconcile keys and TLS. Never bypass TLS
  verification or expose Garage's S3 port directly.
- **Backup:** if an app bucket's newest snapshot is older than 30 minutes,
  inspect `systemctl status alexandria-object-backup.timer` and
  `journalctl -u alexandria-object-backup`. Fix the share or mirror failure and
  run the backup again. An empty bucket with a newer snapshot containing files
  fails until confirmed intentional; allow it once with `--allow-empty <bucket>`
  only as described in [K1](backup-and-recovery.md#k1-backups). Never delete
  snapshots or the repository to clear the alert; if the repository is damaged,
  preserve the share and rebuild instead.
- **Backup check:** if `/var/lib/alexandria/object-store-check-success` is
  missing or older than 8 days, run `alexandria-object-backup-check.service`
  and inspect `journalctl -u alexandria-object-backup-check`. Restore any
  damaged repository or share before rerunning; never write the success file by
  hand.
- **Capacity:** when `/`, `/srv/garage`, or `/srv/garage-backup` is at least 70
  percent full, stop new writes, find the growth (including the mirror under
  `/srv/garage/mirror`), and expand the disk or share or remove objects through
  the app's own deletion path. Never delete backup snapshots or repository
  contents to free the share.
- **TLS:** when the served certificate does not verify or expires within 30
  days, follow [Certificate renewal](#certificate-renewal). Never disable
  verification or lower TLS below 1.2.

Hard stops: if a failing signal cannot be cleared without deleting snapshots,
metadata, or a bucket, or without bypassing TLS or the guarded disk checks,
stop and restore from backups instead.

Rollback: after fixing the cause, rerun the playbook and wait for the next
five-minute run to ping the base URL with an empty body. Keep the evidence of
the failing and passing runs under `docs/evidence/`; never include the ping URL,
key secrets, restic password, or snapshot data.

## Monitoring and capacity

Prometheus on `node03` collects `obj01` machine metrics from Debian's
`prometheus-node-exporter` on TCP 9100. It listens on `obj01`'s own address only
and reads extra metrics from `/var/lib/alexandria/metrics`, which the playbook
creates owned by `root` with mode `0755`. The firewall admits only
`metrics_client_address` (`192.168.0.12` by default, set in
`ansible/group_vars/all/vars.yml`); the playbook refuses a value that is not one
exact IPv4 address, and changing the address replaces the old firewall rule on
the next run.

Garage itself serves its metrics on TCP 3903 at `/metrics` on `obj01`'s own
address only. The playbook enables Garage's administration API for metrics only,
without an administration token or a metrics token: every administration call
under `/v2/` is refused, and only metrics and the health status answer. Garage's
S3 and internal ports, 3900 and 3901, stay on loopback, and the playbook keeps
using the local `garage` command line. The firewall admits only
`metrics_client_address` to port 3903 as well as port 9100.
