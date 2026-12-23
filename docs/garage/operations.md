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
   `/usr/local/bin/garage`, and restarts Garage only after the checksum matches.
4. Check health on `obj01`:

   ```bash
   garage --version
   systemctl is-active garage.service
   garage health
   ```

   Expected observation: the version is the target version, the service is
   active, `garage health` exits 0, and the next playbook run reports
   `changed=0`.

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

   Use `--name` or `--address` only if the Subject Alternative Names change.
   Never reuse an earlier output directory: the script refuses existing
   `server.key` or `server.crt` and never overwrites files.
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
4. Verify from dev01, using the public CA committed at
   `ansible/files/postgresql-ca.crt` or the client's copy of it:

   ```bash
   openssl s_client -connect s3.infra.justinhayes.me:443 \
     -CAfile postgresql-ca.crt -verify_hostname s3.infra.justinhayes.me \
     -verify_return_error </dev/null
   ```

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
