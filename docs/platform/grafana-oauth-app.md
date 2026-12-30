# GitHub OAuth App for Grafana sign-in

This runbook covers the GitHub OAuth App that lets the operator sign in to Grafana (`ACCESS-09`, [ADR 0016](../adr/0016-prometheus-monitoring.md) §4 and §10). It is separate from the App for Argo CD, which is in [docs/platform/argocd-oauth-app.md](argocd-oauth-app.md). It never records the client secret or a user token.

## App and operator

| Field | Value |
| --- | --- |
| Application name | `alexandria-grafana-sign-in` |
| Owner | `justin-hayes` |
| Homepage URL | `https://grafana.apps.justinhayes.me` |
| Authorization callback URL | `https://grafana.apps.justinhayes.me/login/github`, and no other |
| Wildcard callback matching | Off |
| Device flow | Off |
| Expire user access tokens | On |
| Operator's numeric GitHub user ID | `1644362` |

Token expiry does not shorten a Grafana session. Going by the code of Grafana 13.4.1, it skips the token check while `use_refresh_token` is `false`, which is its default for GitHub.

The user ID is plain configuration, not a secret. Grafana gives the administrator role to this ID only and refuses everyone else. The setting is `role_attribute_path` in `clusters/homelab/applications/monitoring.yaml` in `alexandria-platform`.

Where each credential is kept:

| Input | Kept in |
| --- | --- |
| Client ID | Bitwarden project `alexandria-platform`, key `monitoring.grafana-github.client_id` |
| Client secret | Bitwarden project `alexandria-platform`, key `monitoring.grafana-github.client_secret`. Never in Git, Ansible Vault, the recovery bundle, or logs. |

The `ExternalSecret` `monitoring/grafana-github` copies both into the Secret of the same name. Grafana reads that Secret as environment variables, so it sees a new value only after a restart.

## Create the App

1. Open **Settings > Developer settings > OAuth apps > New OAuth app** at `https://github.com/settings/applications/new`. Enter the values from [App and operator](#app-and-operator) and register the App.
2. On the App's page, select **Generate a new client secret**. GitHub shows the secret once.
3. In the Bitwarden web vault, `https://vault.bitwarden.eu`, add the client ID and the client secret to the project `alexandria-platform` under the two names above. The machine account can only read, so this step needs the operator's own login.
4. Run [Verify the stored credentials](#verify-the-stored-credentials).

## Verify the stored credentials

Run this in `bash` from the canonical trusted checkout, `/home/justin/Code/alexandria-infra`. First define `bws_as` as in [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md#verify-the-boundary).

List the names only. Each must appear exactly once, because Bitwarden accepts two secrets with the same name:

```bash
bws_as platform secret list -o json | jq -r '.[].key' | grep '^monitoring\.grafana-github\.'
```

Then ask GitHub whether it accepts the stored pair. The request checks a made-up user token, so it needs no sign-in and changes nothing. Both values reach `curl` on standard input and are never printed:

```bash
bws_as platform secret list -o json |
  jq -r 'map({(.key): .value}) | add
    | .["monitoring.grafana-github.client_id"] as $id
    | .["monitoring.grafana-github.client_secret"] as $secret
    | "url = \"https://api.github.com/applications/\($id)/token\"",
      "user = \("\($id):\($secret)" | @json)"' |
  curl -sS -o /dev/null -w '%{http_code}\n' -K - \
    -H 'Accept: application/vnd.github+json' \
    --data '{"access_token":"not-a-real-token"}'
```

- `404`: GitHub accepted the client ID and secret, and did not find the made-up token. This is the expected result.
- `401`: the client ID or the secret is wrong, or was pasted with a space or line break at the end. Fix the Bitwarden values before continuing.

## Rotate every 180 days

Rotate every 180 days, and also immediately after any exposure or scope change (`ACCESS-09`). An OAuth App can hold two client secrets at once, so the replacement is proven before the old one is revoked. The client ID does not change.

- Created: 2026-12-30 (UTC)
- Next rotation due: 2027-06-28 (UTC)
- Reminder: https://github.com/justin-hayes/alexandria-infra/issues/369

1. Open the App under **Settings > Developer settings > OAuth apps** and select **Generate a new client secret**. Keep the old secret.
2. In the Bitwarden web vault, replace the value of `monitoring.grafana-github.client_secret`. Edit the existing entry; do not add a second one.
3. Run [Verify the stored credentials](#verify-the-stored-credentials). Continue only on `404`.
4. The `ExternalSecret` refreshes every hour. Wait until its refresh time is later than step 2:

   ```bash
   kubectl --context alexandria-talos -n monitoring get externalsecret grafana-github \
     -o jsonpath='{.status.refreshTime}{"\n"}'
   ```

   Then restart Grafana and sign in to `https://grafana.apps.justinhayes.me` in a private browser window:

   ```bash
   kubectl --context alexandria-talos -n monitoring rollout restart deployment/monitoring-grafana
   kubectl --context alexandria-talos -n monitoring rollout status deployment/monitoring-grafana
   ```

5. Only after steps 3 and 4 succeed, delete the old client secret on the App's page. Then run step 3 and sign in again, to prove that nothing depends on the deleted secret.
6. Update the dates above, close the reminder issue, and open the next one with the label `ready-for-human`.

If step 3 or 4 fails, do not delete the old secret. GitHub does not show it again, so restore it from the entry's version history in Bitwarden if that is available; otherwise generate another secret and start again from step 2.

## Revoke after exposure or scope change

1. If only the client secret was exposed, follow [Rotate every 180 days](#rotate-every-180-days) at once and finish by deleting the exposed secret.
2. If user tokens may also be exposed, select **Revoke all user tokens** on the App's page. The operator must then authorize the App again at the next sign-in.
3. If the App itself cannot be trusted, for example because its callback URL was changed, delete it on its **Advanced** page. GitHub sign-in to Grafana stops at once. Create a new App as in [Create the App](#create-the-app), replace both Bitwarden values, and continue from step 3 of the rotation.
4. To end every Grafana session at once, restart Grafana as in step 4 of the rotation. Its sessions are in a database without a volume, so they do not survive the Pod.
5. Run `python3 scripts/validate_repository.py all`, and record the date, the reason and the result in an issue in this repository. Never record the client secret or a user token.

There is no other way to sign in to Grafana: the login form and the built-in administrator are off. While GitHub sign-in is unavailable, reach Prometheus and Alertmanager by port-forward (ADR 0016 §11).
