# Recovery bundle

This runbook covers the encrypted Synology recovery bundle for the Ansible Vault
and OpenTofu state (`LIFE-07`, `LIFE-08`). Run it from the trusted control
machine. The destination is the Synology NFS export
`192.168.0.189:/volume1/alexandria-recovery`, mounted at
`/srv/alexandria-recovery` and supplied at runtime in `RECOVERY_BUNDLE_DIR`.

## Prerequisites and authoritative inputs

- `gpg` (GnuPG) on the trusted control machine.
- The Synology NFS export `192.168.0.189:/volume1/alexandria-recovery`,
  exported only to the trusted control machine, mounted at
  `/srv/alexandria-recovery` and persisted in `/etc/fstab` with
  `_netdev,nofail`. Before writing any bundle, confirm the mount:

  ```bash
  findmnt -T /srv/alexandria-recovery -o TARGET,SOURCE,FSTYPE
  ```

  The output must show `/srv/alexandria-recovery` mounted from
  `192.168.0.189:/volume1/alexandria-recovery` as `nfs`/`nfs4`. Stop if it does
  not.
- The `alexandria-recovery` shared folder must have Synology snapshots enabled
  and scheduled (Snapshot Replication, or DSM **Control Panel > Shared Folder >
  Snapshots & Replication**), with a schedule and retention policy that keeps
  every one of the ten retained transaction bundles and twelve retained monthly
  bundles recoverable from snapshot history (`LIFE-08`). The live NFS directory
  retention of ten transaction and twelve monthly files in
  `RECOVERY_BUNDLE_DIR` does not satisfy `LIFE-08` by itself: it keeps only the
  live share's current copies and cannot recover a damaged or deleted bundle.
  No snapshot check is recorded in this repository yet; perform the verification
  below and record its result under `docs/evidence/platform/` before relying on
  this share for recovery.
- `RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery`.
- The canonical local trusted files in `/home/justin/Code/alexandria-infra`:
  - `ansible/group_vars/all/vault.yml`
  - `ansible/group_vars/all/bitwarden-vault.yml`
  - every `tofu/*.tfstate`, `tofu/*.tfstate.backup` and `tofu/*.tfvars`
  - every `tofu/external/*.tfstate`, `tofu/external/*.tfstate.backup` and
    `tofu/external/*.tfvars`
  - never `*.example` files or anything under `.terraform/`
- `tofu/external/terraform.tfvars`, git-ignored and non-secret, must define
  `desec_token_id`, `tailnet_hosts` (a non-empty map of device names to IP
  addresses), `private_dns_address` (one IPv4 address),
  `tailnet_operator_login`, and `tailnet_shared_access` (a list). `create`
  rejects a missing or invalid file before writing a bundle, and `verify` and
  `restore` validate the bundled copy with the same parser.
- `docs/bitwarden/runtime-authority.md`, whose seven documented non-secret
  recovery inputs (region, web vault, organization ID, API server URL,
  identity server URL, and the `alexandria-platform` and `mouseion` project
  IDs) are copied into `recovery/non-secret-inputs.json`.
- The bundle passphrase, supplied at a prompt or through `--passphrase-fd`.

Where each key is kept:

| Key | Kept in |
| --- | --- |
| Ansible Vault passphrase | Outside the repository and outside the recovery bundle and Synology snapshots, held by the operator (for example in a password manager). |
| Recovery bundle passphrase | Outside the repository, the bundle, and the Synology share, held by the operator; passed only through the prompt or a file descriptor. |
| Bitwarden runtime values | Bitwarden Secrets Manager only. The bundle holds the seven non-secret recovery inputs, never runtime values. |
| Synology credentials | The control machine's mount configuration only, never in the bundle. |
| Bitwarden machine-account tokens | `ansible/group_vars/all/bitwarden-vault.yml` (Ansible Vault), which is inside the bundle; never in Git or in output. |

The bundle contains both Ansible Vault files, every OpenTofu state and variable
file from both `tofu/` and `tofu/external/`, the generated
`recovery/non-secret-inputs.json`, and `manifest.sha256` with the SHA-256
checksum of every other archived file. It never contains `.terraform/`
directories or their contents, `*.example` files, Bitwarden runtime values,
certificates, application data, or any key listed above.

One of the Ansible Vault files holds `vault_talos_secrets`, the Talos secrets of
the cluster. Replacing it means rebuilding the cluster with
[rebuild from empty Nodes](rebuild-from-empty-nodes.md), after a new bundle.

Because this repository
uses both OpenTofu roots, `create` and `verify` require at least one `*.tfstate`
file in `tofu/` and at least one in `tofu/external/`, and require a valid
`tofu/external/terraform.tfvars` with all five required inputs above. Error
messages name missing or invalid variables only and never echo variable values.

## Commands

1. Verify the Synology snapshot requirement before writing or relying on a
   bundle. In DSM as an administrator on `192.168.0.189`, open **Snapshot
   Replication > Snapshots** for `alexandria-recovery` (or **Control Panel >
   Shared Folder > `alexandria-recovery` > Edit > Snapshots & Replication**) and
   confirm:

   - snapshots are enabled and scheduled for `alexandria-recovery`;
   - the retention policy keeps snapshots covering the ten newest transaction
     bundles and twelve newest monthly bundles (`LIFE-08`);
   - the snapshot list shows the retained snapshots, their count, and the
     oldest and newest snapshot times.

   Record in `docs/evidence/platform/` the checked UTC date, shared folder,
   schedule, retention policy, snapshot count, oldest and newest snapshot
   times, and confirmation that the ten transaction and twelve monthly bundle
   versions are covered. If snapshots are disabled, unscheduled, or their
   retention is shorter, stop and configure them in Snapshot Replication before
   relying on this share for recovery.

2. Set the destination to the mounted Synology recovery share:

```bash
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
```

Every accepted change to the Ansible Vault or to OpenTofu state is followed by
`create`. Do not create, edit, or delete bundles by hand.

Create and verify a new bundle from the canonical trusted checkout:

```bash
python3 scripts/recovery_bundle.py create \
  --source-root /home/justin/Code/alexandria-infra
```

To avoid a terminal prompt, keep the passphrase in a protected file outside the
repository (mode `0600`) and pass its file descriptor. Never pass the passphrase
as a command-line argument or environment variable:

```bash
python3 scripts/recovery_bundle.py create \
  --source-root /home/justin/Code/alexandria-infra \
  --passphrase-fd 3 3< <path-to-protected-passphrase-file>
```

`create` writes a temporary encrypted file in `RECOVERY_BUNDLE_DIR`, decrypts
and parses it, checks its manifest and checksums, then atomically renames it to:

- `alexandria-recovery-<YYYYMMDDTHHMMSSZ>.tar.gz.gpg` (UTC transaction name)
- `alexandria-recovery-monthly-<YYYYMM>.tar.gz.gpg` (installed atomically when
  no monthly copy exists for the current UTC month)

Any failure leaves the newest good bundle untouched. Decrypted working files
live only in a private mode `0700` temporary directory removed on every exit,
including errors and signals. Directory retention keeps the ten newest
transaction bundles and twelve newest monthly bundles, pruning only names
matching those patterns. That directory retention is not a substitute for the
Synology snapshots required above (`LIFE-08`).

### Synology snapshots

`recovery_bundle.py` enforces the ten and twelve bundle counts. Synology
snapshots protect those files from deletion, overwriting, or a pruning error
made through the read-write NFS mount. They do not protect against loss of the
NAS or its volume.

In DSM, the Snapshot Replication package holds these settings for the
`alexandria-recovery` shared folder:

| Setting | Value |
| --- | --- |
| Schedule | Daily at 03:00 (NAS local time) |
| Retention | All snapshots for 30 days |
| Immutable | 7 days |

Snapshots are not visible over NFS, so check them in the Snapshot Replication
snapshot list: the newest scheduled snapshot must be less than 25 hours old.

Verify the newest bundle in `RECOVERY_BUNDLE_DIR` without modifying anything:

```bash
python3 scripts/recovery_bundle.py verify
```

Verify a specific bundle:

```bash
python3 scripts/recovery_bundle.py verify --bundle <path-to-bundle>
```

Restore a verified bundle into a new or empty directory, preserving paths
(`ansible/group_vars/all/`, `tofu/`, `tofu/external/`, `recovery/`):

```bash
python3 scripts/recovery_bundle.py restore --to <restore-directory>
```

Add `--bundle <path-to-bundle>` to restore a specific bundle, and
`--passphrase-fd 3 3< <path-to-protected-passphrase-file>` when prompting is
not possible. `restore` verifies first, refuses absolute or traversal paths and
symlinks, and never overwrites a path outside or inside the target directory.

## Expected observations

- `create` prints only result paths, exits 0, and leaves both a transaction
  bundle and the current UTC monthly copy, mode `0600`.
- `verify` exits 0 and reports the bundle path and file count. It changes
  nothing in `RECOVERY_BUNDLE_DIR`.
- `restore` exits 0 and restores every bundled file, including
  `recovery/non-secret-inputs.json` and `manifest.sha256`, with the original
  contents.
- No secret value, passphrase, or decrypted file appears in output, in
  `RECOVERY_BUNDLE_DIR` (other than inside the encrypted bundles), or in the
  temporary directory after the command exits.
- Running `create` again succeeds with a new transaction timestamp; a failed
  `create` reports an error and leaves the previous newest good bundle intact.
- The Synology snapshot check is recorded under `docs/evidence/platform/`
  before the share is relied on for recovery, showing snapshots enabled and
  scheduled with retention covering the ten transaction and twelve monthly
  versions (`LIFE-08`).

## Hard stops

- A missing `RECOVERY_BUNDLE_DIR`, vault file, OpenTofu state file, external
  `tofu/external/terraform.tfvars`, or recovery input document; a
  non-directory destination; a `tofu` or `tofu/external` directory with no
  `*.tfstate` file; or an external tfvars missing `desec_token_id`,
  `tailnet_hosts`, `private_dns_address`, `tailnet_operator_login`, or
  `tailnet_shared_access`, with an invalid IPv4 `private_dns_address`, a
  non-map or non-IP `tailnet_hosts`, or malformed HCL.
- A `RECOVERY_BUNDLE_DIR` that is not the mounted NFS export
  `192.168.0.189:/volume1/alexandria-recovery` at `/srv/alexandria-recovery`
  (confirm with `findmnt -T /srv/alexandria-recovery`).
- Pointing `RECOVERY_BUNDLE_DIR` at `~/backups/alexandria-infra`, which holds the
  ad-hoc copy that must stay untouched; use the mounted Synology recovery
  share.
- A wrong passphrase, damaged or tampered bundle, malformed manifest, missing
  manifest entry, checksum mismatch, or unexpected file in the bundle, including
  a `.terraform/` path, a `*.example` file, a path nested deeper than a root's
  direct state/backup/tfvars files, or a bundle missing a state file for either
  OpenTofu root.
- A transaction name that already exists, a failed decrypt/parse check before
  rename, or an interrupted `create`.
- A restore path that is absolute, contains `..`, is a symlink, or already
  exists under the target directory.
- A Synology share without enabled, scheduled snapshots whose retention covers
  the ten transaction and twelve monthly bundle versions (`LIFE-08`), or a
  snapshot check with no result recorded under `docs/evidence/platform/`.
- Never delete or overwrite the newest good bundle to continue, never pass a
  passphrase on the command line, and never put Bitwarden runtime values,
  certificates, or application data in the bundle.

## Rollback or rebuild

A failed `create` or `restore` leaves the newest good bundle untouched; fix the
reported input or error and run the command again. If `verify` fails, preserve
the damaged bundle for diagnosis and restore the previous verified bundle that
covers both OpenTofu roots. A bundle created before `tofu/external/` was added
does not verify under the two-root rule; until a bundle covering both roots
exists, stop and rebuild the missing root's authority inputs by hand rather
than indexing on an unverifiable bundle. Restore
`ansible/group_vars/all/{vault.yml,bitwarden-vault.yml}` and the `tofu/` and
`tofu/external/` state and variable files from the newest verified bundle
before investigating. If no verified bundle exists, stop and rebuild the
Ansible Vault and OpenTofu authority inputs by hand before running `create`
again.

### Retained pre-cutover bundles

Bundles created before the external tfvars validation (for example the
December 2026 monthly copy made before `tofu/external/` existed, or a #53/#60
bundle whose `tofu/external/terraform.tfvars` lacks `private_dns_address`) fail
current `verify` and `restore`. Keep them untouched; never hand-edit a bundle
or overwrite the current month's monthly copy. Directory retention still keeps
the ten newest transaction and twelve newest monthly bundle names, and `create`
keeps installing a fresh transaction bundle and never replaces an existing
monthly copy. `verify` without `--bundle` selects the newest transaction bundle,
so a new valid bundle is used while an old monthly copy fails only when named
explicitly. To recover from a pre-cutover bundle, restore it with a checkout of
the repository at a source revision compatible with that bundle (the revision
recorded for that bundle's creation), or use the explicit migration procedure:
restore those files, install the missing non-secret git-ignored
`tofu/external/terraform.tfvars` inputs (`tailnet_hosts`, `private_dns_address`,
`desec_token_id`, `tailnet_operator_login`, `tailnet_shared_access`), then use
the current checkout's `scripts/recovery_bundle.py create` and `verify` to
produce and verify a new bundle. Restore from a current bundle only with
`restore --to` on a new empty directory.

The ad-hoc `~/backups/alexandria-infra/alexandria-recovery-20261224T213039Z.tar.gz.gpg`
copy is left untouched; #192 creates the first bundle under this command.

## Retained evidence

Record the Synology snapshot check (checked UTC date, schedule, retention
policy, snapshot count, oldest and newest snapshot times, and confirmation that
the ten transaction and twelve monthly bundle versions are covered), the command
run, UTC timestamp, bundle paths, file count, `verify` result, retention state
(kept and pruned bundle names), and any failure in the platform evidence record
under `docs/evidence/`. Never record bundle contents, passphrases, Vault values,
or OpenTofu state.

Relevant procedure checks:

```bash
python3 -m unittest discover -s tests -p test_recovery_bundle.py -v --durations 0
```
