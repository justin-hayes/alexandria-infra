# GitHub App for the Mouseion updater

This runbook covers the GitHub App that lets the Mouseion updater open and merge its own pull request in the Desired-state repository (`ACCESS-09`, [ADR 0017](../adr/0017-mouseion-deploys-itself.md) §2). It is separate from the App that lets Argo CD read that repository, which is in [docs/platform/github-app.md](github-app.md). It never records the App private key, an installation token, or another credential value.

## App and scope

| Field | Value |
| --- | --- |
| App slug | `alexandria-mouseion-updater` |
| Installed on | `justin-hayes/alexandria-platform` only |
| Repository selection | Selected repositories: exactly `justin-hayes/alexandria-platform` |
| Permissions | Metadata: read; Contents: read and write; Pull requests: read and write |

The App has no webhook, no user authorization and no fallback credential. It may not bypass branch protection: its pull request needs the same `validate` check as any other.

Where each input is kept, all in `justin-hayes/alexandria-platform`:

| Input | Kept in |
| --- | --- |
| Private key | Secret `MOUSEION_UPDATER_APP_PRIVATE_KEY` of the environment `mouseion-updater`. Nowhere else: not in Git, Ansible Vault, Bitwarden or the recovery bundle. A lost key is replaced, not restored. |
| App ID | Variable `MOUSEION_UPDATER_APP_ID` of the same environment. Not a secret. |

The environment also holds the secret `MOUSEION_UPDATER_HEALTHCHECKS_URL`, which is not part of this App: it is the ping URL of the [updater check](mouseion-starter-app.md#the-updater-check).

Only the branch `main` may use the environment `mouseion-updater`. The workflow `.github/workflows/update-mouseion.yml` requests a token for one run, limited to contents and pull request write, and the token is revoked when the job ends.

## Verify the boundary

The environment must allow only `main` and hold only the two secrets and the one variable:

```bash
gh api repos/justin-hayes/alexandria-platform/environments/mouseion-updater \
  --jq '.deployment_branch_policy'
gh api repos/justin-hayes/alexandria-platform/environments/mouseion-updater/deployment-branch-policies \
  --jq '[.branch_policies[] | {name, type}]'
gh secret list --repo justin-hayes/alexandria-platform --env mouseion-updater
gh variable list --repo justin-hayes/alexandria-platform --env mouseion-updater
```

Expected: `custom_branch_policies` is `true` and `protected_branches` is `false`; the only policy is the branch `main`; the secret list shows only `MOUSEION_UPDATER_APP_PRIVATE_KEY` and `MOUSEION_UPDATER_HEALTHCHECKS_URL`; the variable list shows only `MOUSEION_UPDATER_APP_ID`.

In the App settings at `https://github.com/settings/apps/alexandria-mouseion-updater`, confirm that **Permissions & events** shows only the permissions above, that the webhook is not active, and that **Install App** shows the App only on `justin-hayes/alexandria-platform`.

If any extra permission, repository, webhook, branch or user authorization appears, [revoke the key](#revoke-after-exposure-or-scope-change) before continuing.

## Rotate every 180 days

Rotate every 180 days, and also immediately after any exposure or scope change (`ACCESS-09`). An App can hold several private keys at once, so the replacement is proven before the old key is revoked.

The first rotation is due 180 days after the App's first key was created. The open issue labelled `ready-for-human` that names this App holds the due date.

You need the GitHub account that owns the App, and `gh` signed in as an administrator of `justin-hayes/alexandria-platform`.

1. In the App settings, under **Private keys**, generate a new private key. Keep the old key active for now. The browser downloads the new key as a `.pem` file.
2. Store the new key without printing it. The downloaded file is deleted only if that succeeds; if it fails, stop and repair the access before going on:
   ```bash
   gh secret set MOUSEION_UPDATER_APP_PRIVATE_KEY \
     --repo justin-hayes/alexandria-platform --env mouseion-updater \
     < <path-to-downloaded-key>.pem \
     && shred -u <path-to-downloaded-key>.pem
   ```
3. Prove the replacement. The updater requests a token only when a newer main build exists, so a run that finds none proves nothing. Start the updater after Mouseion publishes a main build, with `follow: main`, as in [Deploy now](pause-mouseion-updates.md#deploy-now), then confirm that the step `Create the updater App token` succeeded, not skipped:
   ```bash
   gh run view <run-id> --repo justin-hayes/alexandria-platform \
     --json jobs --jq '.jobs[].steps[] | "\(.name) \(.conclusion)"'
   ```
   Also confirm that the pull request from `automation/mouseion` merged with no manual step.
4. Only after step 3 succeeds, delete every key except the proven one under **Private keys** in the App settings.
5. [Verify the boundary](#verify-the-boundary), close the reminder issue with the date and result, and open the next one for 180 days later with the label `ready-for-human`.

If step 3 fails, keep the old key active in the App settings and repeat steps 1 and 2 with another new key. GitHub does not show a stored secret, so the old key cannot be read back. Until a key works, updates stop and Mouseion keeps running its current version.

## Revoke after exposure or scope change

The replacement is proven before the old key is revoked (`ACCESS-09`), and GitHub does not delete an App's only key. The App can write to the repository that declares the cluster, so suspending its installation contains an exposure at once. Suspension blocks the App but revokes no key.

1. Contain the exposure: open the App settings, **Install App**, the installation on `justin-hayes/alexandria-platform`, and suspend it. Updates stop, and Mouseion keeps running its current version. For a scope change without exposure, skip this step.
2. Check `alexandria-platform` for branches, pull requests and merges that the updater did not make, and revert any through a reviewed pull request. If the scope changed, remove every permission, installation or setting that [App and scope](#app-and-scope) does not list.
3. Generate a replacement key with [Rotate every 180 days](#rotate-every-180-days) step 1. After an exposure, prove that GitHub accepts it while the installation is still suspended: sign an App JWT with the downloaded file and request `GET /app`, which must return 200 with the slug `alexandria-mouseion-updater`. Never print the JWT or the key.
4. Store the replacement with rotation step 2. After an exposure, then delete every other key under **Private keys**, and only then lift the suspension. Never lift it while an exposed key is still active.
5. Prove the updater with rotation step 3. For a scope change without exposure, delete the old key only now, as in rotation step 4.
6. [Verify the boundary](#verify-the-boundary), update the reminder issue's due date, and record the date, reason and result in an infrastructure issue. Never record a key or a token.
