# GitHub OAuth App for Argo CD sign-in

This runbook covers the GitHub OAuth App that lets the operator sign in to Argo CD through Dex (`ACCESS-02`, `ACCESS-05`, `ACCESS-09`). It is separate from the GitHub App that reads the Desired-state repository, which is in [docs/platform/github-app.md](github-app.md). It never records the client secret or a user token.

Creating the App does not turn sign-in on. That is justin-hayes/alexandria-platform#6.

## App and operator

| Field | Value |
| --- | --- |
| Application name | `alexandria-argo-cd-sign-in` |
| Owner | `justin-hayes` |
| Homepage URL | `https://argocd.apps.justinhayes.me` |
| Authorization callback URL | `https://argocd.apps.justinhayes.me/api/dex/callback`, and no other |
| Wildcard callback matching | Off |
| Device flow | Off |
| Expire user access tokens | On |
| Operator's numeric GitHub user ID | `1644362` |

The GitHub account must have a verified primary email address. Dex refuses the sign-in without one, even though Argo CD's permissions do not use the address.

The user ID is plain configuration, not a secret. Argo CD's permissions match on it, never on the login name, because a login can be changed and then taken by someone else. Check it with:

```bash
gh api users/justin-hayes --jq .id
```

Where each credential is kept:

| Input | Kept in |
| --- | --- |
| Client ID | Bitwarden project `alexandria-platform`, key `argocd.dex-github.client_id` |
| Client secret | Bitwarden project `alexandria-platform`, key `argocd.dex-github.client_secret`. Never in Git, Ansible Vault, the recovery bundle, or logs. |

## Create the App

1. Open **Settings > Developer settings > OAuth apps > New OAuth app** at `https://github.com/settings/applications/new`. Enter the values from [App and operator](#app-and-operator) and register the App.
2. On the App's page, select **Generate a new client secret**. GitHub shows the secret once.
3. In the Bitwarden web vault, `https://vault.bitwarden.eu`, add the client ID and the client secret to the project `alexandria-platform` under the two names above. The machine account can only read, so this step needs the operator's own login.
4. Run [Verify the stored credentials](#verify-the-stored-credentials).

## Verify the stored credentials

Run this in `bash` from the canonical trusted checkout, `/home/justin/Code/alexandria-infra`. First define `bws_as` as in [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md#verify-the-boundary).

List the names only. Each must appear exactly once, because Bitwarden accepts two secrets with the same name:

```bash
bws_as platform secret list -o json | jq -r '.[].key' | grep '^argocd\.dex-github\.'
```

Then ask GitHub whether it accepts the stored pair. The request checks a made-up user token, so it needs no sign-in and changes nothing. Both values reach `curl` on standard input and are never printed:

```bash
bws_as platform secret list -o json |
  jq -r 'map({(.key): .value}) | add
    | .["argocd.dex-github.client_id"] as $id
    | .["argocd.dex-github.client_secret"] as $secret
    | "url = \"https://api.github.com/applications/\($id)/token\"",
      "user = \("\($id):\($secret)" | @json)"' |
  curl -sS -o /dev/null -w '%{http_code}\n' -K - \
    -H 'Accept: application/vnd.github+json' \
    --data '{"access_token":"not-a-real-token"}'
```

- `404`: GitHub accepted the client ID and secret, and did not find the made-up token. This is the expected result.
- `401`: the client ID or the secret is wrong, or was pasted with a space or line break at the end. Fix the Bitwarden values before continuing.

## Sign in from the command line

The `argocd` CLI uses the same address and the same GitHub sign-in as the browser (`ACCESS-01`). On Linux, first accept the tailnet route to the Gateway once, otherwise the address does not answer:

```bash
tailscale set --accept-routes
```

Then sign in. The command opens the browser and receives the answer on `localhost:8085`, so run it on the machine that has the browser:

```bash
argocd login argocd.apps.justinhayes.me --sso --grpc-web
argocd account can-i sync applications '*/*'
```

If the browser is on another machine, forward the port from there and open the link that the second command prints. Forward to `127.0.0.1`, not `localhost`: the CLI listens on IPv4 only, and `localhost` can mean `::1`.

```bash
ssh -L 8085:127.0.0.1:8085 justin@192.168.0.100
argocd login argocd.apps.justinhayes.me --sso --grpc-web --sso-launch-browser=false
```

`argocd account can-i` must answer `yes`. Keep the pattern `*/*`: Argo CD names an application `<project>/<name>`, so it answers `no` to a plain `*` even for an administrator.

A session ends 8 hours after sign-in, in the browser and in the CLI; no refresh
token is issued, so sign in again. Restarting `argocd-dex-server` signs everyone
out, because Dex keeps its signing keys in memory. Going by Argo CD's code,
`argocd-server` accepts the old keys until it next meets a new one, so restart it
too when sessions must end at once.

If the first command fails, run `python3 scripts/verify_platform.py --gate cilium-healthy --gate argocd-sso`, which needs the [read-only credential](readonly-credential.md):

- `server is not configured with TLS`: the Gateway does not negotiate HTTP/2. Cilium's value `gatewayAPI.enableAlpn` must be true.
- `failed with status code 404`: the Gateway translates gRPC-web to gRPC, which `argocd-server` refuses over HTTP/1.1. The `CiliumGatewayClassConfig` `kube-system/alexandria-gateway` must set `httpOptions.grpcWebTranslation.enabled` to false.

Both settings are in `ansible/playbooks/bootstrap-network.yml`. Do not work around them with `--plaintext`, `--insecure` or `--skip-test-tls`.

## Rotate every 180 days

Rotate every 180 days, and also immediately after any exposure or scope change (`ACCESS-09`). An OAuth App can hold two client secrets at once, so the replacement is proven before the old one is revoked. The client ID does not change.

- Last rotation: 2026-12-27 (UTC), after the secret was exposed in a local tool
  output. GitHub refuses the old secret.
- Next rotation due: 2027-06-25 (UTC)
- Reminder: https://github.com/justin-hayes/alexandria-infra/issues/225

1. Open the App under **Settings > Developer settings > OAuth apps** and select **Generate a new client secret**. Keep the old secret.
2. In the Bitwarden web vault, replace the value of `argocd.dex-github.client_secret`. Edit the existing entry; do not add a second one.
3. Run [Verify the stored credentials](#verify-the-stored-credentials). Continue only on `404`.
4. Once sign-in is on, wait for the `ExternalSecret` that creates `argocd/argocd-dex-github` to refresh. Then restart Dex, so that it cannot still hold the old secret, and sign in to `https://argocd.apps.justinhayes.me` in a private browser window:

   ```bash
   kubectl --context alexandria-talos -n argocd rollout restart deployment/argocd-dex-server
   kubectl --context alexandria-talos -n argocd rollout status deployment/argocd-dex-server
   ```

5. Only after steps 3 and 4 succeed, delete the old client secret on the App's page. Then repeat them, to prove that nothing depends on the deleted secret.
6. Update the dates above, close the reminder issue, and open the next one with the label `ready-for-human`.

If step 3 or 4 fails, do not delete the old secret. GitHub does not show it again, so restore it from the entry's version history in Bitwarden if that is available; otherwise generate another secret and start again from step 2.

## Revoke after exposure or scope change

1. If only the client secret was exposed, follow [Rotate every 180 days](#rotate-every-180-days) at once and finish by deleting the exposed secret.
2. If user tokens may also be exposed, select **Revoke all user tokens** on the App's page. The operator must then authorize the App again at the next sign-in.
3. If the App itself cannot be trusted, for example because its callback URL was changed, delete it on its **Advanced** page. GitHub sign-in to Argo CD stops at once. Create a new App as in [Create the App](#create-the-app), replace both Bitwarden values, and continue from step 3 of the rotation.
4. Argo CD sessions end at most eight hours after sign-in (`ACCESS-03`). To end them at once, restart `argocd-dex-server` and then `argocd-server`, which signs everyone out.
5. Run `python3 scripts/validate_repository.py all`, and record the date, the reason and the result in an issue in this repository. Never record the client secret or a user token.

While GitHub sign-in is unavailable, use [docs/platform/break-glass-argocd-port-forward.md](break-glass-argocd-port-forward.md).
