# GitHub App that starts the Mouseion updater

This runbook covers the GitHub App that lets Mouseion's main build start the Mouseion updater in the Desired-state repository (`ACCESS-09`, [ADR 0017](../adr/0017-mouseion-deploys-itself.md) §2). It is separate from the App that lets the updater open and merge its pull request, which is in [docs/platform/mouseion-updater-app.md](mouseion-updater-app.md). It never records the App private key, an installation token, a check's ping URL or another credential value.

## App and scope

| Field | Value |
| --- | --- |
| App slug | `alexandria-mouseion-starter` |
| Installed on | `justin-hayes/alexandria-platform` only |
| Repository selection | Selected repositories: exactly `justin-hayes/alexandria-platform` |
| Permissions | Metadata: read; Actions: read and write |

The App has no webhook, no user authorization and no fallback credential.

A holder of its key can start, re-run, cancel and delete workflow runs, disable or enable workflows, and delete logs, caches and artifacts in `alexandria-platform`. It cannot push code, open or merge a pull request, or change pins. The updater still pulls the public chart and chooses the build itself.

Where each input is kept, all in `justin-hayes/mouseion`:

| Input | Kept in |
| --- | --- |
| Private key | Secret `PLATFORM_STARTER_APP_PRIVATE_KEY` of the environment `platform-start`. Nowhere else: not in Git, Ansible Vault, Bitwarden or the recovery bundle. A lost key is replaced, not restored. |
| App ID | Variable `PLATFORM_STARTER_APP_ID` of the same environment. Not a secret. |
| Ping URL of the updater check | Secret `PLATFORM_UPDATE_HEALTHCHECKS_URL` of the same environment. |

Only the branch `main` may use the environment `platform-start`, and only the job `start-update` of `.github/workflows/main-build.yml` uses it. The job checks out no code, has no `GITHUB_TOKEN` permissions and requests a token for one run, limited to `alexandria-platform` and Actions write.

## The updater check

One Healthchecks.io check raises the alert for a main build that is not pinned within an hour. Its period is the longest allowed and its grace time is 1 hour. `start-update` sends its start signal; the updater sends success when the pins on `main` are the newest main build, or `follow` is `hold`. The same ping URL is also the secret `MOUSEION_UPDATER_HEALTHCHECKS_URL` of the environment `mouseion-updater` in `alexandria-platform`.

To replace the URL, create a new check with the same settings and notification integration, store it in both secrets with `gh secret set`, pasting it at the prompt, and run [rotation step 3](#rotate-every-180-days). Delete the old check only after the new one shows the start signal and then success.

## Verify the boundary

The environment must allow only `main` and hold only the two secrets and the one variable:

```bash
gh api repos/justin-hayes/mouseion/environments/platform-start \
  --jq '.deployment_branch_policy'
gh api repos/justin-hayes/mouseion/environments/platform-start/deployment-branch-policies \
  --jq '[.branch_policies[] | {name, type}]'
gh secret list --repo justin-hayes/mouseion --env platform-start
gh variable list --repo justin-hayes/mouseion --env platform-start
```

Expected: `custom_branch_policies` is `true` and `protected_branches` is `false`; the only policy is the branch `main`; the secret list shows only `PLATFORM_STARTER_APP_PRIVATE_KEY` and `PLATFORM_UPDATE_HEALTHCHECKS_URL`; the variable list shows only `PLATFORM_STARTER_APP_ID`.

In the App settings at `https://github.com/settings/apps/alexandria-mouseion-starter`, confirm that **Permissions & events** shows only the permissions above, that the webhook is not active, and that **Install App** shows the App only on `justin-hayes/alexandria-platform`.

If any extra permission, repository, webhook, branch or user authorization appears, [revoke the key](#revoke-after-exposure-or-scope-change) before continuing.

## Rotate every 180 days

Rotate every 180 days, and also immediately after any exposure or scope change (`ACCESS-09`). An App can hold several private keys at once, so the replacement is proven before the old key is revoked.

The first rotation is due 180 days after the App's first key was created. The open issue labelled `ready-for-human` that names this App holds the due date.

You need the GitHub account that owns the App, and `gh` signed in as an administrator of `justin-hayes/mouseion`.

1. In the App settings, under **Private keys**, generate a new private key. Keep the old key active for now. The browser downloads the new key as a `.pem` file.
2. Store the new key without printing it. The downloaded file is deleted only if that succeeds; if it fails, stop and repair the access before going on:
   ```bash
   gh secret set PLATFORM_STARTER_APP_PRIVATE_KEY \
     --repo justin-hayes/mouseion --env platform-start \
     < <path-to-downloaded-key>.pem \
     && shred -u <path-to-downloaded-key>.pem
   ```
3. Prove the replacement by running `start-update` again. Take the newest main-build run in which that job ran, and re-run only that job; it starts the updater, which changes nothing when the pins are current:
   ```bash
   gh run view <run-id> --repo justin-hayes/mouseion \
     --json jobs --jq '.jobs[] | "\(.databaseId) \(.name) \(.conclusion)"'
   gh run rerun <run-id> --repo justin-hayes/mouseion --job <job-id>
   gh run view <run-id> --repo justin-hayes/mouseion \
     --json jobs --jq '.jobs[].steps[] | "\(.name) \(.conclusion)"'
   ```
   The steps `Create the starter App token` and `Start the updater` must succeed, and a new `workflow_dispatch` run of `update-mouseion.yml` must appear in `alexandria-platform`. GitHub re-runs only recent runs. If it refuses, wait for the next merge that publishes a main build.
4. Only after step 3 succeeds, delete every key except the proven one under **Private keys** in the App settings.
5. [Verify the boundary](#verify-the-boundary), close the reminder issue with the date and result, and open the next one for 180 days later with the label `ready-for-human`.

If step 3 fails, keep the old key active in the App settings and repeat steps 1 and 2 with another new key. Until a key works, the updater starts only on a push to the platform's `main`, on GitHub's schedule or by hand.

## Revoke after exposure or scope change

The replacement is proven before the old key is revoked (`ACCESS-09`), and GitHub does not delete an App's only key. Suspending the installation contains an exposure at once. Suspension blocks the App but revokes no key.

1. Contain the exposure: open the App settings, **Install App**, the installation on `justin-hayes/alexandria-platform`, and suspend it. For a scope change without exposure, skip this step.
2. Check `alexandria-platform` for workflow runs that nobody expected, and that `validate` and `update-mouseion` are still enabled (`gh workflow list --all --repo justin-hayes/alexandria-platform`). If the scope changed, remove every permission, installation or setting that [App and scope](#app-and-scope) does not list.
3. Generate a replacement key with [Rotate every 180 days](#rotate-every-180-days) step 1. After an exposure, prove that GitHub accepts it while the installation is still suspended: sign an App JWT with the downloaded file and request `GET /app`, which must return 200 with the slug `alexandria-mouseion-starter`. Never print the JWT or the key.
4. Store the replacement with rotation step 2. After an exposure, then delete every other key under **Private keys**, and only then lift the suspension. Never lift it while an exposed key is still active.
5. Prove the App with rotation step 3. For a scope change without exposure, delete the old key only now, as in rotation step 4.
6. [Verify the boundary](#verify-the-boundary), update the reminder issue's due date, and record the date, reason and result in an infrastructure issue. Never record a key or a token.
