# Recovery bundle

This runbook covers the encrypted Synology recovery bundle for the Ansible Vault
and OpenTofu state (`LIFE-07`, `LIFE-08`). Run it from the trusted control
machine. The destination is the Synology NFS export
`192.168.0.189:/volume1/alexandria-recovery`, mounted at
`/srv/alexandria-recovery` and supplied at runtime in `RECOVERY_BUNDLE_DIR`.

## Prerequisites and authoritative inputs

- `gpg` (GnuPG) on the trusted control machine.
- The Synology NFS export `192.168.0.189:/volume1/alexandria-recovery`,
  exported only to the trusted control machine (dev01), mounted at
  `/srv/alexandria-recovery` and persisted in `/etc/fstab` with
  `_netdev,nofail`. Before writing any bundle, confirm the mount:

  ```bash
  findmnt -T /srv/alexandria-recovery -o TARGET,SOURCE,FSTYPE
  ```

  The output must show `/srv/alexandria-recovery` mounted from
  `192.168.0.189:/volume1/alexandria-recovery` as `nfs`/`nfs4`. Stop if it does
  not.
- `RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery`.
- The canonical local trusted files in `/home/justin/Code/alexandria-infra`:
  - `ansible/group_vars/all/vault.yml`
  - `ansible/group_vars/all/bitwarden-vault.yml`
  - every `tofu/*.tfstate`, `tofu/*.tfstate.backup` and `tofu/*.tfvars`
    (never `*.tfvars.example`)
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
file, the generated `recovery/non-secret-inputs.json`, and `manifest.sha256`
with the SHA-256 checksum of every other archived file. It never contains
Bitwarden runtime values, certificates, application data, or any key listed
above.

## Commands

Set the destination to the mounted Synology recovery share:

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
including errors and signals. Retention keeps the ten newest transaction
bundles and twelve newest monthly bundles, pruning only names matching those
patterns.

Verify the newest bundle in `RECOVERY_BUNDLE_DIR` without modifying anything:

```bash
python3 scripts/recovery_bundle.py verify
```

Verify a specific bundle:

```bash
python3 scripts/recovery_bundle.py verify --bundle <path-to-bundle>
```

Restore a verified bundle into a new or empty directory, preserving paths
(`ansible/group_vars/all/`, `tofu/`, `recovery/`):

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

## Hard stops

- A missing `RECOVERY_BUNDLE_DIR`, vault file, OpenTofu state file, or recovery
  input document; a non-directory destination; or a `tofu` directory with no
  `*.tfstate` file.
- A `RECOVERY_BUNDLE_DIR` that is not the mounted NFS export
  `192.168.0.189:/volume1/alexandria-recovery` at `/srv/alexandria-recovery`
  (confirm with `findmnt -T /srv/alexandria-recovery`).
- Pointing `RECOVERY_BUNDLE_DIR` at `~/backups/alexandria-infra`, which holds the
  ad-hoc copy that must stay untouched; use the mounted Synology recovery
  share.
- A wrong passphrase, damaged or tampered bundle, malformed manifest, missing
  manifest entry, checksum mismatch, or unexpected file in the bundle.
- A transaction name that already exists, a failed decrypt/parse check before
  rename, or an interrupted `create`.
- A restore path that is absolute, contains `..`, is a symlink, or already
  exists under the target directory.
- Never delete or overwrite the newest good bundle to continue, never pass a
  passphrase on the command line, and never put Bitwarden runtime values,
  certificates, or application data in the bundle.

## Rollback or rebuild

A failed `create` or `restore` leaves the newest good bundle untouched; fix the
reported input or error and run the command again. If `verify` fails, preserve
the damaged bundle for diagnosis and restore the previous verified bundle.
Restore `ansible/group_vars/all/{vault.yml,bitwarden-vault.yml}` and the
`tofu/` state and variable files from the newest verified bundle before
investigating. If no verified bundle exists, stop and rebuild the Ansible Vault
and OpenTofu authority inputs by hand before running `create` again.

The ad-hoc `~/backups/alexandria-infra/alexandria-recovery-20261224T213039Z.tar.gz.gpg`
copy is left untouched; #192 creates the first bundle under this command.

## Retained evidence

Record the command run, UTC timestamp, bundle paths, file count, `verify`
result, retention state (kept and pruned bundle names), and any failure in the
platform evidence record under `docs/evidence/`. Never record bundle contents,
passphrases, Vault values, or OpenTofu state.

Relevant procedure checks:

```bash
python3 -m unittest discover -s tests -p test_recovery_bundle.py -v --durations 0
```
