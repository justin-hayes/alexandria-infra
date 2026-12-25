# GitHub App for Argo CD repository access

This runbook covers the GitHub App that lets Argo CD read the private Desired-state repository (`ACCESS-04`, `ACCESS-05`, `ACCESS-09`). It never records the App private key, an installation token, or another credential value.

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

With an installation token, reading `justin-hayes/alexandria-platform` must succeed and reading `justin-hayes/alexandria-infra` must return HTTP 404. Expected results:

- `GET /repos/justin-hayes/alexandria-platform` returns 200.
- `GET /repos/justin-hayes/alexandria-infra` returns 404.
- `GET /installation/repositories` lists only `justin-hayes/alexandria-platform`.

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
3. Update the Argo CD repository Secret from Ansible with the same variables (the Ansible play that owns the repository Secret in `argocd`). For the rotation, re-run that play so the Secret holds the new key; in the meantime, do not place the key in Git, a Kubernetes manifest, or shell output.
4. Prove the replacement before revocation: request a fresh installation token from the App using the new private key, confirm the repository installation permissions are still only Metadata read and Contents read, confirm reading `justin-hayes/alexandria-platform` succeeds and reading `justin-hayes/alexandria-infra` returns 404, and confirm Argo CD reconciles `justin-hayes/alexandria-platform` with the replacement (repository connection healthy, root Application Synced and Healthy) and logs show no authentication error for the repository.
5. Only after step 4 succeeds, revoke the old private key: GitHub App settings, **Private keys**, delete the old key. Re-run step 4 once more to prove nothing still depends on the revoked key.
6. Re-run `python3 scripts/validate_repository.py all` in the infrastructure repository and confirm no key material is committed.

If verification fails after updating the Vault or the repository Secret, restore the previous encrypted `vault.yml` from the recovery bundle (`docs/platform/recovery-bundle.md`) and the previous repository Secret, then investigate. Do not revoke the old key.

## Revoke after exposure or scope change

1. Immediately open the GitHub App settings at `https://github.com/settings/apps/alexandria-argo-cd-repository` and delete every exposed or unnecessary private key under **Private keys**. If the App itself is compromised, also suspend or delete the App and remove its installation from `justin-hayes/alexandria-platform` (Settings, Applications, Installed GitHub Apps).
2. If access must continue, follow [Rotate every 180 days](#rotate-every-180-days) steps 1 to 4 with a newly generated key first, then delete all old keys. For an exposed key, create and prove the replacement before deleting the exposed key only if the exposure is not active; otherwise delete the exposed key first and accept a short outage before proving the replacement.
3. Record the date, reason, and verification result in the infrastructure issue, and update **Last rotation** above. Never record the key, token, or GitHub API responses containing them.
