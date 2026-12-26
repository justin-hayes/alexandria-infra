# GitHub App for Argo CD repository access

This runbook covers the GitHub App that lets Argo CD read the Desired-state repository (`ACCESS-04`, `ACCESS-05`, `ACCESS-09`). It never records the App private key, an installation token, or another credential value.

## App and scope

| Field | Value |
| --- | --- |
| App slug | `alexandria-argo-cd-repository` |
| App ID | `6392746` (committed as `argocd_repository_app_id`) |
| Installation ID | `197377577` (committed as `argocd_repository_app_installation_id`) |
| Installed on | `justin-hayes/alexandria-platform` only |
| Repository selection | Selected repositories: exactly `justin-hayes/alexandria-platform` |
| Permissions | Metadata: read; Contents: read |

The App has no webhooks, no user authorization, no owner-wide repository template, no personal access token, no deploy key, and no fallback credential. It is not installed on `alexandria-infra`, `mouseion`, or any other repository; Mouseion's artifacts are public.

Where each input is kept:

| Input | Kept in |
| --- | --- |
| Private key (`vault_argocd_repository_app_private_key`) | `ansible/group_vars/all/vault.yml` in the canonical local trusted checkout `/home/justin/Code/alexandria-infra` (Ansible Vault, mode `0600`, git-ignored, included in the recovery bundle). Never in Git or logs. |
| Placeholder | `ansible/vault.yml.example` (`replace-with-github-app-private-key` only). |
| App ID and installation ID | Plain variables `argocd_repository_app_id` and `argocd_repository_app_installation_id` in `ansible/group_vars/all/vars.yml`. Not secrets. |

## Verify the boundary

Use an App JWT to request an installation token, and never print the JWT, installation token, or private key. The repository installation endpoint must list only `metadata: read` and `contents: read`:

```bash
gh api /repos/justin-hayes/alexandria-platform/installation \
  --jq '{permissions: .permissions, app_id: .app_id, repository_selection: .repository_selection}'
```

Expected: `app_id` is `6392746`, `repository_selection` is `selected`, and `permissions` contains only `contents: "read"` and `metadata: "read"`.

Using an installation token, check the repositories the installation can reach and check that a private repository outside the installation is refused. Do not record the name of the private repository used for the refused read. Expected results:

- `GET /repos/justin-hayes/alexandria-platform` returns 200.
- `GET /installation/repositories` lists only `justin-hayes/alexandria-platform`.
- A read of any private repository outside the installation returns 404 (for example, `GET /repos/<owner>/<private-repository-outside-installation>` returns 404); do not record its name.

If any extra permission, repository, webhook, or user authorization appears, revoke the installation and key before continuing.

## Rotate every 180 days

Rotate every 180 days, and also immediately after any exposure or scope change (`ACCESS-09`). Replacement is proven before the old key is revoked.

- Last rotation: 2026-12-25 (UTC)
- Next rotation due: 2027-06-23 (UTC)
- Reminder: https://github.com/justin-hayes/alexandria-infra/issues/200

1. In the GitHub App settings at `https://github.com/settings/apps/alexandria-argo-cd-repository`, under **Private keys**, generate a new private key. Keep the old key active for now.
2. Store the new key in the canonical Ansible Vault file as `vault_argocd_repository_app_private_key` without printing the value:
   ```bash
   export ANSIBLE_VAULT_PASSWORD_FILE=<path-to-protected-vault-passphrase-file>
   ansible-vault edit \
     /home/justin/Code/alexandria-infra/ansible/group_vars/all/vault.yml
   ```
   Keep the vault file mode `0600`, and never commit it. Record the new rotation date here and schedule the next reminder (issue #200 is the current one; create a replacement issue titled for the new next rotation date with label `ready-for-human` when it closes).
3. Update the Argo CD repository Secret from Ansible with the same variables (the Ansible play owned by ticket #193 that creates the single repository Secret in `argocd`). For the rotation, re-run that play so the Secret holds the new key; in the meantime, do not place the key in Git, a Kubernetes manifest, or shell output.
4. Prove the replacement before revocation: request a fresh installation token from the App using the new private key, confirm the repository installation permissions are still only Metadata read and Contents read, confirm `GET /installation/repositories` lists only `justin-hayes/alexandria-platform`, confirm reading `justin-hayes/alexandria-platform` succeeds and reading any private repository outside the installation returns 404 (do not record its name), and confirm Argo CD (installed by ticket #62) reconciles `justin-hayes/alexandria-platform` with the replacement (repository connection healthy, root Application Synced and Healthy) and logs show no authentication error for the repository.
5. Only after step 4 succeeds, revoke the old private key: GitHub App settings, **Private keys**, delete the old key. Re-run step 4 once more to prove nothing still depends on the revoked key.
6. Re-run `python3 scripts/validate_repository.py all` in the infrastructure repository and confirm no key material is committed.

If verification fails after updating the Vault or the repository Secret, restore the previous encrypted `vault.yml` from the recovery bundle (`docs/platform/recovery-bundle.md`) and the previous repository Secret, then investigate. Do not revoke the old key.

## Revoke after exposure or scope change

GitHub supports overlapping active App private keys, so replacement is proven before revocation (`ACCESS-09`). Never delete the only working key before its replacement is verified.

1. Open the GitHub App settings at `https://github.com/settings/apps/alexandria-argo-cd-repository`. If the App itself is compromised, suspend the App or remove its installation from `justin-hayes/alexandria-platform` (Settings, Applications, Installed GitHub Apps) first.
2. Create the replacement key and follow [Rotate every 180 days](#rotate-every-180-days) steps 2 to 4 with it, keeping the old key active while the replacement is stored, rolled out, and proven against the repository and Argo CD. If the old key was exposed, finish this proof promptly; do not accept an unproven replacement.
3. After the replacement proof succeeds, delete every old or exposed private key under **Private keys**. If scope changed, also remove any permission, installation, or App configuration that is no longer allowed, then confirm the verification boundary again (Metadata read and Contents read only, installed only on `justin-hayes/alexandria-platform`).
4. Record the date, reason, and verification result in the infrastructure issue, and update **Last rotation** above. Never record the key, token, GitHub API responses containing them, or the name of the private repository used for the refused read.
