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
