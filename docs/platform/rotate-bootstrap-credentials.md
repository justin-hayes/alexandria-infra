# Rotate Bootstrap credentials

This runbook rotates each Bootstrap credential: the Argo CD repository GitHub
App private key every 180 days (`ACCESS-09`) and the two Bitwarden
machine-account tokens every 90 days (`SECRET-07`). Replacement is proven
before old material is revoked, and every accepted Ansible Vault mutation is
followed by a new recovery bundle (`LIFE-08`). It covers `LIFE-11` and ADR 0008
§3 (Ansible owns all Argo CD configuration and repository Secrets) and §4.

Run everything from the trusted control machine, using the canonical trusted
checkout `/home/justin/Code/alexandria-infra` for the git-ignored Ansible Vault
files. Never print or record a key, token, passphrase, or Secret value.

## Prerequisites

- The canonical trusted checkout with the git-ignored files
  `ansible/group_vars/all/vault.yml` and
  `ansible/group_vars/all/bitwarden-vault.yml` (mode `0600`), and
  `ansible/group_vars/all/vars.yml`. Never copy these into Git.
- `ansible-vault` and `ansible-playbook` with the collections pinned in
  `ansible/requirements.yml`, plus `gh`, `bws` (Bitwarden Secrets Manager CLI),
  and `jq`.
- The Ansible Vault passphrase obtainable through a protected file
  (`ANSIBLE_VAULT_PASSWORD_FILE`, mode `0600`, outside the repository) or an
  interactive prompt. Never pass it on a command line or in a log.
- Owner access to the GitHub App settings at
  `https://github.com/settings/apps/alexandria-argo-cd-repository`, and admin
  access to both Bitwarden machine accounts.
- The Synology NFS export mounted at `/srv/alexandria-recovery`, with its
  Synology snapshot requirement for `LIFE-08` checked and recorded as required
  in [docs/platform/recovery-bundle.md](recovery-bundle.md), and its recovery
  bundle passphrase, for the post-mutation bundle step.
- The admin kubeconfig at `~/.kube/config` with context `alexandria-talos`, plus
  `kubectl` and `python3`.
- The [read-only credential](readonly-credential.md), issued and unexpired: the
  readiness commands here run without `--context`.
- `api.github.com` reachable from the control machine. `repository-scope` sends
  one read-only `GET` there with the stored key; during a GitHub outage it is an
  evaluation error (exit 2) and `BootstrapReady` is withheld.

## Authoritative inputs

- [docs/platform/github-app.md](github-app.md): the GitHub App contract (App
  ID `6392746`, installation ID `197377577`, only Metadata read and Contents
  read, installed only on `justin-hayes/alexandria-platform`), the 180-day
  rotation and revocation procedure, and the last/next rotation dates and
  reminder issue.
- [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md): the
  two machine accounts, their only `alexandria-platform` and `mouseion`
  projects, the 90-day rotation procedure, boundary verification, and current
  expiry.
- `ansible/group_vars/all/vars.yml`: plain `argocd_repository_app_id` and
  `argocd_repository_app_installation_id`.
- `ansible/group_vars/all/vault.yml`: `vault_argocd_repository_app_private_key`
  (Ansible Vault). `ansible/vault.yml.example` holds only the placeholder.
- `vault_talos_secrets`, also in `ansible/group_vars/all/vault.yml`: the Talos
  secrets of the cluster. They are not rotated here. Replacing it means
  rebuilding the cluster with
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md), after a new recovery
  bundle, from which the rebuild restores the Vault.
- `ansible/group_vars/all/bitwarden-vault.yml` (Ansible Vault):
  `vault_bitwarden_platform_machine_account_token` and
  `vault_bitwarden_mouseion_machine_account_token`.
- `ansible/playbooks/bootstrap-argocd.yml`: owns the Argo CD repository Secret
  `argocd-repository-alexandria-platform` in namespace `argocd` and its GitHub
  App keys.
- `ansible/playbooks/bootstrap-credentials.yml`: delivers the two tokens to
  `external-secrets/bitwarden-platform-token` and
  `external-secrets/bitwarden-mouseion-token`, key `token`.
- [docs/platform/recovery-bundle.md](recovery-bundle.md): creating, verifying,
  and restoring the encrypted bundle.

## Commands

Run every command that invokes `scripts/...` from the `alexandria-infra`
repository root. After any `ansible-playbook` run from `ansible/`, return to the
repository root before the next verification command.

### Rotate the GitHub App private key

1. Follow the detailed steps in
   [docs/platform/github-app.md](github-app.md). In the GitHub App settings,
   under **Private keys**, generate a new private key and keep the old key
   active.

2. Update the canonical encrypted Vault file without printing its contents:

   ```bash
   export ANSIBLE_VAULT_PASSWORD_FILE=<path-to-protected-vault-passphrase-file>
   ansible-vault edit /home/justin/Code/alexandria-infra/ansible/group_vars/all/vault.yml
   ```

   Replace `vault_argocd_repository_app_private_key` with the new private key,
   keep the file mode `0600`, and never commit or log it.

3. Update the Argo CD repository Secret from Ansible, then return to the
   repository root:

   ```bash
   cd /home/justin/Code/alexandria-infra/ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-argocd.yml
   cd /home/justin/Code/alexandria-infra
   ```

4. From the repository root, prove the replacement before revoking the old key:

   ```bash
   cd /home/justin/Code/alexandria-infra
   python3 scripts/verify_platform.py --gate repository-scope
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

   Follow the installation-token checks in
   [docs/platform/github-app.md](github-app.md) and confirm:

   - the installation still has only Metadata read and Contents read;
   - `GET /installation/repositories` lists only
     `justin-hayes/alexandria-platform`;
   - reading `justin-hayes/alexandria-platform` succeeds;
   - reading any private repository outside the installation returns 404 (do
     not record its name).

   Confirm Argo CD's repository connection is healthy and `root` remains
   Synced and Healthy.

5. Before revoking the old key, create and verify a new recovery bundle from the
   canonical trusted checkout so the newest verified bundle contains the new
   `vault.yml` with the replacement key (`LIFE-08`) as in
   [docs/platform/recovery-bundle.md](recovery-bundle.md):

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   cd /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py verify
   ```

   Do not revoke the old key until both `create` and `verify` exit 0.

6. Only after steps 4 and 5 prove the new key and bundle, delete the old private
   key in GitHub App settings and repeat the proof in step 4. Record the new
   rotation date and next date, and schedule the replacement reminder issue as
   described in [docs/platform/github-app.md](github-app.md).

### Rotate both Bitwarden machine-account tokens

1. Follow [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md)
   sections **Rotate machine tokens (every 90 days)**. In each machine
   account's **Access tokens** tab, create a new token with a 90-day expiry and
   a month-suffixed name; keep the old token active.

2. From the canonical trusted checkout, run the authority wizard, skip stage 2,
   paste the new tokens in stages 3 and 4, and confirm the Vault replacement in
   stage 5:

   ```bash
   cd /home/justin/Code/alexandria-infra
   ./scripts/setup-bitwarden-authority.sh
   ```

3. Run the boundary verification from
   [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md).
   Confirm each account sees only its expected project and keys.

4. Reconcile the Kubernetes Secrets with the exact credentials playbook
   command from `ansible/`, then return to the repository root:

   ```bash
   cd /home/justin/Code/alexandria-infra/ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-credentials.yml
   cd /home/justin/Code/alexandria-infra
   ```

   Run it a second time and expect no drift reported. Check only the Secret
   names and status, never their data:

   ```bash
   kubectl --context alexandria-talos -n external-secrets get secret \
     bitwarden-platform-token bitwarden-mouseion-token
   ```

5. Prove the new tokens work as in
   [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md)
   before revoking either old token.

6. Before revoking either old token, create and verify a new recovery bundle
   from the canonical trusted checkout so the newest verified bundle contains
   `bitwarden-vault.yml` with the replacement tokens (`LIFE-08`) as in
   [docs/platform/recovery-bundle.md](recovery-bundle.md):

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   cd /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py verify
   ```

   Do not revoke either old token until both `create` and `verify` exit 0.

7. Only after steps 5 and 6 prove the new tokens and bundle, revoke the old
   tokens in each machine account's **Access tokens** tab, rerun the boundary
   verification to prove the Vault does not depend on a revoked token, and
   update the expiry date in
   [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md).

### Validate after any accepted Vault mutation

8. From the repository root, prove no credential material is committed and
   readiness still passes:

   ```bash
   cd /home/justin/Code/alexandria-infra
   python3 scripts/validate_repository.py all
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

## Expected results

- The GitHub App replacement key authenticates Argo CD: `repository-scope`
  passes, `root` is Synced and Healthy, the App still has only Metadata read
  and Contents read on `justin-hayes/alexandria-platform`, a new bundle holding
  the replacement `vault.yml` is created and verified, and the old key is
  revoked only after that proof and bundle. The rotation date, next date, and
  reminder issue are updated in [docs/platform/github-app.md](github-app.md).
- Each Bitwarden machine account sees only its expected project and keys, and
  the two token Secrets in `external-secrets` hold the new tokens. The
  credentials playbook is idempotent on its second run, a new bundle holding
  `bitwarden-vault.yml` with the replacement tokens is created and verified,
  old tokens are revoked only after that proof and bundle, and the boundary and
  expiry are updated in
  [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md).
- A new bundle is created and verified on `/srv/alexandria-recovery` before any
  old credential is revoked; the newest good bundle is untouched on failure.
  The old bundle remains until retention and Synology snapshots prune it.
- `python3 scripts/validate_repository.py all` exits 0 and no private key,
  token, passphrase, or Vault content appears in Git, output, or logs.

## Hard stops

- Never revoke an old GitHub App key or Bitwarden token before the replacement
  is stored, rolled out, and proven and a new recovery bundle containing the
  replacement state has been created and verified (`ACCESS-09`, `SECRET-07`,
  `LIFE-08`). If proof or bundle creation fails, do not revoke old material.
- Never print, echo, copy into a file, or record the private key, installation
  token, Bitwarden token, Vault passphrase, bundle passphrase, or Secret data.
  Never run a command that displays Vault contents; never pass a passphrase on
  a command line or in logs.
- Never commit `vault.yml`, `bitwarden-vault.yml`, a private key, or a token.
  The Vault files stay mode `0600` and git-ignored.
- A missing Vault variable must stop the playbook naming the missing variable;
  fix the Vault before changing any Secret. Do not create placeholder or fake
  credential values.
- If the GitHub App shows any extra permission, repository, webhook, or user
  authorization, revoke the installation and key before continuing.
- If the recovery share is not the mounted `192.168.0.189:/volume1/alexandria-recovery`
  export at `/srv/alexandria-recovery`, its Synology snapshots are not enabled,
  scheduled, and recorded for `LIFE-08`, or `recovery_bundle.py verify` fails,
  or the bundle passphrase is wrong, stop. Never delete or overwrite the newest
  good bundle and never put Bitwarden runtime values in the bundle.
- Never leave the old key or old tokens active after the replacement proof and
  bundle verification succeed, and never delete the only working credential
  before proof and bundle verification.

## Rollback or rebuild

- If verification fails after updating `vault.yml` or the Argo CD repository
  Secret, restore the previous encrypted `vault.yml` from the newest verified
  recovery bundle as in [docs/platform/recovery-bundle.md](recovery-bundle.md),
  re-run `playbooks/bootstrap-argocd.yml` to restore the previous repository
  Secret, and investigate. Do not revoke the old key.
- If verification fails after updating `bitwarden-vault.yml` or the token
  Secrets, restore the previous encrypted `bitwarden-vault.yml` from the newest
  verified recovery bundle, re-run `playbooks/bootstrap-credentials.yml` to
  restore the previous token Secrets, and investigate. Do not revoke the old
  tokens.
- If a bundle or restore fails, keep the newest good bundle and repeat the
  recovery-bundle commands; if no verified bundle exists, stop and rebuild the
  authority inputs by hand before creating a bundle.
- If a failed credential change leaves the cluster unable to reach or reconcile
  from Git, use [break-glass access](break-glass-argocd-port-forward.md) and
  then follow [rollback or rebuild](rollback-or-rebuild.md) or
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md) as required.

## Retained evidence

Record under `docs/evidence/platform/`, and update the rotation dates and
boundary tables in [docs/platform/github-app.md](github-app.md) and
[docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md):
the UTC date and time, which credential was rotated (never its value), the new
GitHub App rotation and next-rotation dates and reminder issue URL, token names
and expiry dates, the commands run, boundary verification results,
`verify_platform.py` results, `validate_repository.py all` result, the
Synology snapshot check result (`LIFE-08`), and the new bundle path and
`verify` result. Never record secret values, private keys,
tokens, installation tokens, passphrases, Vault values, bundle contents, raw
GitHub API responses containing credentials, the name of a private repository
used for the refused read, or raw Secret data.
