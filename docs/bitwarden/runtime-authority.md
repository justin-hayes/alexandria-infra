# Bitwarden runtime secret authority

Status: established 2026-10-29 by `scripts/setup-bitwarden-authority.sh`.

Hosted Bitwarden Secrets Manager is the sole runtime secret authority
(`SECRET-01`). This runbook records the non-secret recovery inputs, how to
verify the boundary, the 90-day token rotation (`SECRET-07`), and the recovery
exercise. It never records a token or a runtime value.

## Setup wizard

After Bitwarden Secrets Manager is available, run the authority wizard from the
trusted control machine. It creates or verifies the two project boundaries and
machine accounts, then stores only their access tokens in a dedicated encrypted
Ansible Vault:

```bash
./scripts/setup-bitwarden-authority.sh
```

Use `./scripts/setup-bitwarden-authority.sh --dry-run` to walk the prompt flow
without opening a browser, calling Bitwarden, or writing files. The wizard uses
the official [machine account](https://bitwarden.com/help/machine-accounts/)
and [access token](https://bitwarden.com/help/access-tokens/) procedures.
Recovery inputs, boundary verification, 90-day rotation, and the recovery
exercise are below.

## Recovery inputs

These identifiers are not secrets. They belong in the encrypted recovery bundle
as non-secret recovery inputs (`LIFE-07`).

| Input | Value |
| --- | --- |
| Region | EU |
| Web vault | `https://vault.bitwarden.eu` |
| Organization ID | `ec7302c3-8c90-4f85-9167-b4e800fc3206` |
| API server URL | `https://vault.bitwarden.eu/api` |
| Identity server URL | `https://vault.bitwarden.eu/identity` |
| `alexandria-platform` project ID | `809297cc-559a-41bb-be0e-b4f201360555` |
| `mouseion` project ID | `e15e2d44-2708-4305-abb4-b4f2013616d0` |
| Platform canary | `external-secrets/platform-canary` |
| Mouseion canary | `external-secrets/mouseion-canary` |

## Boundary

| Project | Machine account | Access | Token name | Canary |
| --- | --- | --- | --- | --- |
| `alexandria-platform` | `alexandria-platform` | Can read, this project only | `alexandria-platform-bootstrap` | `platform.canary.value` |
| `mouseion` | `mouseion` | Can read, this project only | `mouseion-runtime` | `mouseion.canary.value` |

Tokens exist only in `ansible/group_vars/all/bitwarden-vault.yml`, a
git-ignored Ansible Vault holding `vault_bitwarden_platform_machine_account_token`
and `vault_bitwarden_mouseion_machine_account_token` (`SECRET-02`). Its
passphrase stays outside the repository and outside the recovery bundle.
Canary values are harmless and are never copied out of Bitwarden. The platform
canary is `ExternalSecret external-secrets/platform-canary`, backed by
`ClusterSecretStore bitwarden-platform`; it materializes Secret
`external-secrets/platform-canary` key `value` from `platform.canary.value`.
The mouseion canary is `ExternalSecret external-secrets/mouseion-canary`,
backed by `ClusterSecretStore bitwarden-mouseion`; it materializes Secret
`external-secrets/mouseion-canary` key `value` from `mouseion.canary.value`.

The `alexandria-platform` project also holds `platform-gateway.desec.token`,
the limited deSEC API token `alexandria-cert-manager` used by the cert-manager
deSEC webhook (`EDGE-07`, `EDGE-08`). The scope is the component name allowed
by the parent spec, not a namespace. The token is created in deSEC outside
OpenTofu and never widens to domain or token management. Its secret exists only
in Bitwarden; it is never written to OpenTofu HCL, variables, state, or the
recovery bundle. Only its non-secret token ID enters the `tofu/external`
variables. See [docs/platform/desec-token.md](../platform/desec-token.md) for
creation, rotation, and removal.

It also holds `tailscale.operator-oauth.client_id` and
`tailscale.operator-oauth.client_secret`, the OAuth client that the Tailscale
Operator uses, limited to `tag:k8s-operator`. The client is created in the
Tailscale admin console outside OpenTofu (`EDGE-09`), and neither value enters
HCL, variables, state, or the recovery bundle. See
[docs/platform/tailnet-policy.md](../platform/tailnet-policy.md) for creation,
rotation, and revocation.

It also holds `argocd.dex-github.client_id` and
`argocd.dex-github.client_secret`, the GitHub OAuth App behind Argo CD sign-in
(`ACCESS-02`, `ACCESS-05`). Neither value enters Git, Ansible Vault, or the
recovery bundle. See
[docs/platform/argocd-oauth-app.md](../platform/argocd-oauth-app.md) for
creation, 180-day rotation, and revocation.

It also holds `monitoring.alertmanager-config.telegram_bot_token`,
`monitoring.alertmanager-config.telegram_chat_id`, and
`monitoring.alertmanager-config.healthchecks_ping_url`, the cluster-only
Telegram bot, alert chat, and Healthchecks.io dead-man check used by Alertmanager
(`SECRET-05`, ADR 0016 §4 and §9). None of the three enters Git, Ansible Vault,
or the recovery bundle. See
[docs/platform/alerting.md](../platform/alerting.md) for creation, verification,
rotation, and removal.

It also holds `argocd.notifications.healthchecks_url`, the ping address of the
Healthchecks.io check `mouseion-deployments`, to which Argo CD Notifications
reports Mouseion's deployments
([ADR 0017](../adr/0017-mouseion-deploys-itself.md) §4). It never enters Git,
Ansible Vault, or the recovery bundle. See
[docs/platform/alerting.md](../platform/alerting.md#the-mouseion-deployment-check)
for its settings and replacement.

It also holds `monitoring.grafana-github.client_id` and
`monitoring.grafana-github.client_secret`, the GitHub OAuth App behind Grafana
sign-in ([ADR 0016](../adr/0016-prometheus-monitoring.md) §4, §10). Neither value
enters Git, Ansible Vault, or the recovery bundle. See
[docs/platform/grafana-oauth-app.md](../platform/grafana-oauth-app.md) for
creation, 180-day rotation, and revocation.

The current tokens were created on 2026-10-29 with a 90-day expiry, so they
expire around 2027-01-27. Rotate them before that date.

## Verify the boundary

Install the official [Secrets Manager CLI](https://bitwarden.com/help/secrets-manager-cli/)
(`bws`) and `jq`. From the repository root, define a helper that reads a token
from the vault without placing it in shell history:

```bash
bws_as() {
  local account="$1"; shift
  BWS_ACCESS_TOKEN="$(ansible-vault view ansible/group_vars/all/bitwarden-vault.yml \
    | sed -n "/^vault_bitwarden_${account}_machine_account_token:/{n;s/^  //p;}")" \
    bws --server-url https://vault.bitwarden.eu "$@"
}
```

List what each machine account can see. The `jq` filters print only IDs and
names, never secret values:

```bash
bws_as platform project list -o json | jq -r '.[] | "\(.id) \(.name)"'
bws_as platform secret list -o json | jq -r '.[].key'
bws_as mouseion project list -o json | jq -r '.[] | "\(.id) \(.name)"'
bws_as mouseion secret list -o json | jq -r '.[].key'
```

Expected:

- `platform` sees only `809297cc-559a-41bb-be0e-b4f201360555 alexandria-platform`
  and only the keys `platform.canary.value`, `platform-gateway.desec.token`,
  `tailscale.operator-oauth.client_id`,
  `tailscale.operator-oauth.client_secret`, `argocd.dex-github.client_id`,
  `argocd.dex-github.client_secret`, `argocd.notifications.healthchecks_url`,
  `monitoring.grafana-github.client_id`,
  `monitoring.grafana-github.client_secret`,
  `monitoring.alertmanager-config.telegram_bot_token`,
  `monitoring.alertmanager-config.telegram_chat_id`, and
  `monitoring.alertmanager-config.healthchecks_ping_url`.
- `mouseion` sees only `e15e2d44-2708-4305-abb4-b4f2013616d0 mouseion` and only
  the keys `mouseion.canary.value`, `mouseion.database.password`,
  `mouseion.database-readonly.password`
  ([P7](../postgresql/provisioning.md#p7-passwords)),
  `mouseion.object-store.access-key-id`,
  `mouseion.object-store.secret-access-key`
  ([G6](../garage/provisioning.md#g6-app-buckets-and-keys)), and
  `mouseion.llm.api-key`.

Any additional project or key is a cross-project grant. Remove it in Bitwarden
before continuing.

## Rotate machine tokens (every 90 days)

Replacement is verified before the old token is revoked (`SECRET-07`). Both
tokens share an expiry, so rotate them together.

1. In each machine account's **Access tokens** tab, create a new token with a
   90-day expiry. Suffix the name with the month, for example
   `alexandria-platform-bootstrap-2027-01`, so it is distinguishable from the
   token it replaces. Keep the old token active.
2. Run `./scripts/setup-bitwarden-authority.sh`, skip through stage 2, paste the
   new tokens in stages 3 and 4, and confirm the vault replacement in stage 5.
3. Run [Verify the boundary](#verify-the-boundary). Both accounts must list
   their expected project and canary using the new tokens.
4. Reconcile every consumer of the tokens. Run the credentials playbook to
   update the two token Secrets in `external-secrets`:
   `ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-credentials.yml`
   (from `ansible/`; `site.yml` includes it). Until the platform reconciles
   External Secrets, there are no other consumers. After that, confirm that both
   `ClusterSecretStore` resources and both canaries report healthy in Argo CD
   (`SECRET-06`).
5. Revoke the old tokens in each machine account's **Access tokens** tab.
6. Re-run step 3 to prove the vault does not depend on a revoked token, then
   update the expiry date in [Boundary](#boundary).

If verification fails at step 3 or 4, do not revoke the old tokens. Restore the
previous vault file from the recovery bundle, then investigate.

## Recovery exercise

This exercise proves that an operator can restore the authority inputs from
retained material alone, without creating a second export of runtime values
(`SECRET-08`).

Inputs: a fresh clone of this repository, the encrypted
`bitwarden-vault.yml`, the vault passphrase, and the
[recovery inputs](#recovery-inputs) above. Until the recovery bundle exists
(#57), take the vault file from the current checkout. After that, take it from
the bundle.

1. Clone the repository into a scratch directory, for example
   `~/.cache/scratch/bitwarden-recovery/`.
2. Copy the encrypted `bitwarden-vault.yml` into
   `ansible/group_vars/all/` of the fresh clone. Confirm that its first line
   starts with `$ANSIBLE_VAULT;` and that `git check-ignore` matches it.
3. From the fresh clone, run [Verify the boundary](#verify-the-boundary). Enter
   the passphrase when prompted. Both accounts must list exactly their expected
   project ID, name, and canary key.
4. Confirm that no file other than the encrypted vault was written, and that no
   secret value was printed.
5. Delete the scratch clone.
6. Record the result below.

## Evidence

| Date | Check | Result |
| --- | --- | --- |
| 2026-10-29 | Wizard run; vault starts with `$ANSIBLE_VAULT;1.1;AES256`, mode `0600`, git-ignored | Pass |
| 2026-10-29 | Boundary verification; each account sees only its project ID and canary key | Pass |
| 2026-10-29 | Recovery exercise from a fresh clone of the PR branch; boundary re-verified, worktree clean, clone deleted | Pass |
