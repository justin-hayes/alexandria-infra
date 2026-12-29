# Tailnet policy and the Operator's identity

This runbook changes the tailnet policy through the `tofu/external` OpenTofu
root and manages the OAuth client that the Tailscale Kubernetes Operator uses.
It covers `EDGE-01` to `EDGE-05`, `EDGE-09`, and `LIFE-11`.

Run everything from the trusted control machine. The canonical trusted checkout
is `/home/justin/Code/alexandria-infra`, which holds the OpenTofu state. Never
print, log, or commit an API access token or the client secret.

## Prerequisites

- Owner or Admin access to the [Tailscale admin console](https://console.tailscale.com/admin).
- A Tailscale API access token, created under **Settings > Keys** with a 1-day
  expiry, supplied only as `TAILSCALE_API_KEY`.
- A deSEC administration token, supplied only as `DESEC_API_TOKEN`. A plan of
  this root also reads the token policies in
  [docs/platform/desec-token.md](desec-token.md).
- Write access to the `alexandria-platform` project in the Bitwarden web vault.
- `tofu` 1.13.13, `curl`, and `jq`.
- The recovery share and the bundle passphrase, as in
  [docs/platform/recovery-bundle.md](recovery-bundle.md).
- A session on the trusted control machine that does not use Tailscale, such as
  SSH to `192.168.0.100`, while you apply. A wrong policy can cut off tailnet
  SSH.

## Authoritative inputs

- `tofu/external/tailnet.tf`: the whole policy, including its tests. The next
  apply removes any edit made in the admin console.
- `tofu/external/terraform.tfvars`, git-ignored and kept in the recovery bundle:
  - `desec_token_id`: the non-secret ID of the limited deSEC token managed by
    [docs/platform/desec-token.md](desec-token.md).
  - `tailnet_operator_login`: the only member of `group:alexandria-users`.
  - `tailnet_shared_access`: the login, device and TCP ports for each person
    outside the tailnet with whom a device is shared.
  - `tailnet_hosts`: map of device addresses. A device that joins the tailnet
    again can get a new address; update it here.
  - `private_dns_address`: the non-secret IPv4 address of `svc:private-dns`,
    updated for a rebuilt cluster as in
    [docs/platform/private-dns-split.md](private-dns-split.md).
  The recovery bundle validator requires all five variables to be present and
  valid in this file.
- The OAuth client `alexandria-k8s-operator`, created outside OpenTofu
  (`EDGE-09`). Its ID and secret exist only in the Bitwarden project
  `alexandria-platform`, as `tailscale.operator-oauth.client_id` and
  `tailscale.operator-oauth.client_secret`.

What the policy allows:

| Source | Destination | Ports |
| --- | --- | --- |
| `group:alexandria-users` | The user's own devices | All |
| `group:alexandria-users` | `192.168.0.240/32` | TCP 443 |
| `group:alexandria-users` | `svc:private-dns` | TCP and UDP 53 |
| Each login in `tailnet_shared_access` | The device shared with it | The listed TCP ports |

Devices tagged `tag:alexandria-platform` get automatic approval for the route
`192.168.0.240/32` and the Service `svc:private-dns`, and for nothing else.
`tag:k8s-operator` owns that tag. Being a member of the tailnet grants nothing.

## Commands

1. Read the two administration tokens without echo:

   ```bash
   cd /home/justin/Code/alexandria-infra
   read -rsp "Tailscale API access token: " TAILSCALE_API_KEY; echo
   read -rsp "deSEC administration token: " DESEC_API_TOKEN; echo
   export TAILSCALE_API_KEY DESEC_API_TOKEN
   ts() {
     local path="$1"; shift
     curl -sS -K - "$@" "https://api.tailscale.com/api/v2/${path}" \
       <<<"header = \"Authorization: Bearer ${TAILSCALE_API_KEY}\""
   }
   ```

2. Save the live policy before every change. This copy is the rollback:

   ```bash
   install -d -m 0700 ~/.cache/scratch/tailnet-policy
   ts tailnet/-/acl -H 'Accept: application/hujson' \
     -o ~/.cache/scratch/tailnet-policy/before.hujson
   ```

3. Initialize the root. If `state list` does not show `tailscale_acl.tailnet`,
   import the live policy; the provider refuses to overwrite a policy that was
   not imported:

   ```bash
   tofu -chdir=tofu/external init -input=false
   tofu -chdir=tofu/external state list
   tofu -chdir=tofu/external import tailscale_acl.tailnet acl
   ```

   With the final root after #61, `state list` contains
   `tailscale_acl.tailnet`, `tailscale_dns_split_nameservers.apps`, and the two
   `desec_token_policy` resources; none of them is unexpected.

4. Plan, review and apply. Tailscale runs the policy's tests during the plan:

   ```bash
   tofu -chdir=tofu/external plan -out=external.plan
   tofu -chdir=tofu/external apply external.plan
   rm -f tofu/external/external.plan
   tofu -chdir=tofu/external plan
   ```

   The tests cannot see every mistake. They do not catch a grant whose source is
   `autogroup:shared`, or one whose source is `autogroup:member` while you are
   the only member. Check by eye that no grant has `*` or an autogroup as its
   source.

5. Check the live tailnet:

   ```bash
   ts tailnet/-/acl -H 'Accept: application/json' | jq '{grants, autoApprovers}'
   ts 'tailnet/-/devices?fields=all' |
     jq -c '.devices[] | {hostname, tags, advertisedRoutes, enabledRoutes}'
   ts tailnet/-/dns/split-dns
   ```

   Then, from a phone on mobile data and from a computer, both on the tailnet,
   open an SSH session to the trusted control machine and open Mouseion at
   `https://mouseion.apps.justinhayes.me`.

6. Create the Operator's OAuth client. The policy must be applied first, or the
   tag does not exist. In the admin console, open
   [**Trust credentials**](https://console.tailscale.com/admin/settings/trust-credentials),
   select **+ Credential**, then **OAuth**, and enter:

   | Field | Value |
   | --- | --- |
   | Description | `alexandria-k8s-operator` |
   | **General > Services** | Read and Write |
   | **Devices > Core** | Read and Write, tag `tag:k8s-operator` |
   | **Keys > Auth Keys** | Read and Write, tag `tag:k8s-operator` |

   These are the scopes in Tailscale's
   [Operator documentation](https://tailscale.com/docs/kubernetes-operator/quickstart).
   Select no other scope and no other tag. Tailscale shows the secret once.
   Paste the ID and the secret directly into the Bitwarden web vault, project
   `alexandria-platform`, under the two names in
   [Authoritative inputs](#authoritative-inputs). Check that each name exists
   once: Bitwarden accepts two secrets with the same name.

7. Prove the stored client works and is limited. Read both values from Bitwarden
   without echo; the last request must be refused:

   ```bash
   read -rsp "Client ID: " OPERATOR_ID; echo
   read -rsp "Client secret: " OPERATOR_SECRET; echo
   operator_token="$(curl -sS -K - https://api.tailscale.com/api/v2/oauth/token \
     <<<"data = \"client_id=${OPERATOR_ID}&client_secret=${OPERATOR_SECRET}\"" |
     tee >(jq -r '.scope' >&2) | jq -r '.access_token')"
   for path in devices services acl; do
     printf '%s ' "$path"
     curl -sS -o /dev/null -w '%{http_code}\n' -K - \
       "https://api.tailscale.com/api/v2/tailnet/-/${path}" \
       <<<"header = \"Authorization: Bearer ${operator_token}\""
   done
   unset OPERATOR_ID OPERATOR_SECRET operator_token
   ```

8. Create and verify a recovery bundle (`LIFE-08`), then end the session's
   access. Revoke the API access token under **Settings > Keys**:

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   python3 scripts/recovery_bundle.py create \
     --source-root /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py verify
   unset TAILSCALE_API_KEY DESEC_API_TOKEN
   ```

### Rotate the Operator's client

The client does not expire. Rotate it after a suspected leak or when someone who
could read it loses access.

1. Create a second client as in step 6, with the month in its description, and
   replace both Bitwarden values.
2. Run step 7.
3. Once the Operator is installed, wait for its `ExternalSecret` to refresh,
   restart the Operator, and confirm that it is connected.
4. Revoke the old client under **Trust credentials**.

### Revoke the Operator's client

After a confirmed leak, revoke the client under **Trust credentials** first and
rotate afterwards. The Operator cannot change the tailnet until it has a new
client. Also check for devices tagged `tag:k8s-operator` or
`tag:alexandria-platform` that you do not recognize, and remove them.

### Share a device or stop sharing it

Sharing a device in the admin console grants nothing by itself. Add or remove
the entry in `tailnet_shared_access`, then run steps 1 to 5 and 8. To stop
sharing, also remove the share in the admin console.

## Expected results

- The plan before the first apply updates `tailscale_acl.tailnet` in place and
  destroys nothing. The plan after an apply reports no changes.
- `tofu -chdir=tofu/external state list` shows
  `tailscale_acl.tailnet`, `tailscale_dns_split_nameservers.apps`, and the two
  `desec_token_policy` resources.
- No grant has `*` or an autogroup as its source. The only automatically
  approved route is `192.168.0.240/32`, and no device has any other route
  enabled.
- `split-dns` returns `{}` before #61; after #61 it maps only
  `apps.justinhayes.me` to the configured `private_dns_address` in git-ignored
  `tofu/external/terraform.tfvars` (placeholder `100.64.0.207` only in tracked
  docs). Only #61 changes that setting.
- SSH to the trusted control machine and Mouseion work from a phone and a
  computer.
- With the Operator's client, `devices` and `services` return 200. `acl` returns
  404, which is how Tailscale refuses it: the same request with the
  administration token returns 200.

## Hard stops

- The live policy was not saved, or was not imported before the first apply.
- The plan replaces or destroys `tailscale_acl.tailnet`, or changes a
  `desec_token_policy`.
- Tailscale rejects a policy test. Fix the policy; do not remove the test.
- A change needs `*`, `autogroup:member` or `autogroup:shared` as a source, or a
  wider automatically approved route.
- The plan shows a change you did not make. Someone edited the policy in the
  admin console; find out why before you overwrite it.
- The Operator's client has another scope or tag, or can read the policy.
- A token or client secret appears in output, HCL, tfvars, state or Git.

## Rollback or rebuild

If you lose access after an apply, open **Access controls** in the admin
console, which does not depend on the policy. Paste in `before.hujson` and save.
From the control machine, the same rollback is:

```bash
ts tailnet/-/acl -X POST -H 'Content-Type: application/hujson' \
  --data-binary @"${HOME}/.cache/scratch/tailnet-policy/before.hujson"
```

Then revert the change in Git and run the plan until it reports no changes. The
policy that existed before #60 allowed every connection. Do not go back to it
once the Gateway is routed, because it would open the Gateway to every member
and to everyone with a shared device.

`prevent_destroy` stops OpenTofu from destroying the policy. To stop managing it
with OpenTofu, use `state rm tailscale_acl.tailnet`; the live policy stays.

If the state is lost, restore the newest recovery bundle or import the policy
again as in step 3. If the OAuth client is lost, rotate it.

## Retained evidence

Record a sanitized file at
`docs/evidence/platform/<UTC timestamp>-tailnet-policy.md` after the live steps:
the plan and apply summaries, the policy's grants with logins outside the tailnet
left out, the approved routes, the split DNS result, the phone and computer
checks, the client's description, scopes and tag, the HTTP status codes from
step 7, and the recovery bundle's name and `verify` result. Never record tokens,
the client ID or secret, state, or tfvars contents.
