# deSEC certificate token and policies

This runbook creates and operates the limited deSEC API token
`alexandria-cert-manager`, stores its secret only in Bitwarden, and manages only
its token policies from the `tofu/external` OpenTofu root. It covers `EDGE-07`,
`EDGE-08`, `EDGE-09`, and `LIFE-11`.

Run everything from the trusted control machine and the repository root unless
a step names another place. The canonical trusted checkout is
`/home/justin/Code/alexandria-infra`. Never print, paste into a log, or commit
the deSEC administration credential or the limited token secret.

## Prerequisites

- deSEC account administration access for `justinhayes.me` to create the token
  `alexandria-cert-manager` and to inspect or restore the zone's records. The
  administration credential is supplied only through the environment
  (`DESEC_API_TOKEN`); it is never stored in HCL, variables, state, or Git.
- Bitwarden Secrets Manager write access to the `alexandria-platform` project
  to store the limited token secret as `platform-gateway.desec.token`. Use the
  component scope permitted by the parent spec; do not create a new project.
- The limited token's non-secret ID, supplied through `TF_VAR_desec_token_id`
  or a git-ignored `tofu/external/terraform.tfvars`; the variable has no
  default in Git.
- `tofu` 1.12.6, `curl`, `jq`, and a DNS resolver tool such as `dig`.
- The Synology recovery share mounted at `/srv/alexandria-recovery` and the
  recovery bundle passphrase when a new bundle is required, as documented in
  [docs/platform/recovery-bundle.md](recovery-bundle.md).
- The operator's change window for the live deSEC record write/delete probes;
  serialize those mutations with other external/Tofu mutations.

Manual registrar and nameserver check (`EDGE-09`): Hover remains the registrar
for `justinhayes.me` and must keep the domain delegated to deSEC's nameservers
`ns1.desec.io` and `ns2.desec.org`. Hover must not host the DNS records themselves.

## Authoritative inputs

- The limited deSEC token `alexandria-cert-manager`, created outside OpenTofu
  without domain-management or token-management permission. Its secret exists
  only in Bitwarden Secrets Manager under project `alexandria-platform`, key
  `platform-gateway.desec.token`.
- The token's non-secret ID as `var.desec_token_id` in `tofu/external`.
- `tofu/external/versions.tf` and `tofu/external/main.tf`: `Valodim/desec`
  pinned to `= 0.6.1`; one default `desec_token_policy` with
  `perm_write = false`, and one write policy for domain `justinhayes.me`,
  subname `_acme-challenge.apps`, type `TXT`, depending on the default policy.
  The root declares no zone, domain, or site/mail record and must never import
  them.
- The environment-only deSEC administration credential `DESEC_API_TOKEN` used
  by `tofu/external` to manage token policies. It is removed from the shell
  after the commands.
- The Hover registrar delegation to `ns1.desec.io` and `ns2.desec.org`.
- The zone's records in [Zone records](#zone-records), for comparison and for
  restoring them. There are no public `apps.justinhayes.me` records.

## Commands

deSEC treats a token with no policies as unrestricted: it can write every
record in every zone of the account. Never remove the two policies from a token
that still exists. Delete the token instead; deSEC then deletes its policies.
For the same reason, never run `tofu -chdir=tofu/external destroy` while the
token exists.

1. Confirm the manual registrar delegation. In Hover's domain settings for
   `justinhayes.me`, confirm that nameservers are `ns1.desec.io` and
   `ns2.desec.org` (Hover remains registrar; no DNS records are managed at
   Hover). From the trusted machine confirm the public delegation:

   ```bash
   dig +short NS justinhayes.me @1.1.1.1
   ```

   If the nameservers are not deSEC's two nameservers, stop and fix the
   delegation in Hover before continuing (`EDGE-09`).

2. In deSEC, create the token named `alexandria-cert-manager` for the account.
   Give it no domain-management permission and no token-management permission.
   Do not create or edit the token policy rules in the deSEC console; OpenTofu
   owns only the two policies for this token ID.

3. Store the limited token secret in Bitwarden Secrets Manager in project
   `alexandria-platform` as key `platform-gateway.desec.token`, using the
   Bitwarden web vault or `bws`. Supply the value from protected input and
   never pass it on the command line, in a file in this repository, or in
   shell history. Confirm only that the key exists, never print its value.

4. Provide the non-secret token ID and administration credential in the
   current shell. The administration credential is read without echo and is
   never written to any file:

   ```bash
   read -rsp "deSEC administration token: " DESEC_API_TOKEN
   export DESEC_API_TOKEN
   export TF_VAR_desec_token_id="<alexandria-cert-manager token ID>"
   ```

   Alternatively put `desec_token_id = "<alexandria-cert-manager token ID>"` in
   the git-ignored `tofu/external/terraform.tfvars`. Never put
   `DESEC_API_TOKEN` or its value in a `.tf` or `.tfvars` file.

   The same root holds the tailnet policy, so every plan here also needs
   `TAILSCALE_API_KEY` and the `tailnet_*` variables. Set them as in
   [docs/platform/tailnet-policy.md](tailnet-policy.md).

5. Plan and apply the token policies from the repository root. Review that
   the plan creates only the two `desec_token_policy` resources and changes no
   domain, zone, or site/mail record:

   ```bash
   tofu -chdir=tofu/external init -backend=false -input=false
   tofu -chdir=tofu/external plan -out=external-token-policies.plan
   tofu -chdir=tofu/external apply external-token-policies.plan
   rm -f tofu/external/external-token-policies.plan
   tofu -chdir=tofu/external plan
   tofu -chdir=tofu/external state list
   unset DESEC_API_TOKEN
   ```

   `tofu -chdir=tofu/external state list` must list only the two
   `desec_token_policy` addresses and `tailscale_acl.tailnet`, so a destroy
   cannot remove the zone.

6. Verify the limited token's allowed and refused actions. Retrieve the limited
   token secret from Bitwarden into the shell environment without printing it,
   for example by reading it from the web vault into `DESEC_LIMITED_TOKEN`
   without echo. Then use the limited token, never the administration token:

   ```bash
   deSEC=https://desec.io/api/v1
   domain=justinhayes.me

   # Allowed: write and delete a TXT record at _acme-challenge.apps.
   # Run only while no _acme-challenge.apps TXT RRset exists; otherwise deSEC
   # rejects the POST as an existing RRset (patch it instead).
   curl -sS -o /dev/null -w '%{http_code}\n' \
     -X POST "${deSEC}/domains/${domain}/rrsets/" \
     -H "Authorization: Token ${DESEC_LIMITED_TOKEN}" \
     -H "Content-Type: application/json" \
     --data '{"subname":"_acme-challenge.apps","type":"TXT","ttl":3600,"records":["\"alexandria-token-probe\""]}'
   curl -sS -o /dev/null -w '%{http_code}\n' \
     -X DELETE "${deSEC}/domains/${domain}/rrsets/_acme-challenge.apps/TXT/" \
     -H "Authorization: Token ${DESEC_LIMITED_TOKEN}"

   # Refused: TXT at _acme-challenge and A at _acme-challenge.apps.
   curl -sS -o /dev/null -w '%{http_code}\n' \
     -X POST "${deSEC}/domains/${domain}/rrsets/" \
     -H "Authorization: Token ${DESEC_LIMITED_TOKEN}" \
     -H "Content-Type: application/json" \
     --data '{"subname":"_acme-challenge","type":"TXT","ttl":3600,"records":["\"alexandria-token-probe\""]}'
   curl -sS -o /dev/null -w '%{http_code}\n' \
     -X POST "${deSEC}/domains/${domain}/rrsets/" \
     -H "Authorization: Token ${DESEC_LIMITED_TOKEN}" \
     -H "Content-Type: application/json" \
     --data '{"subname":"_acme-challenge.apps","type":"A","ttl":3600,"records":["192.0.2.1"]}'

   # Refused: listing tokens (no token-management permission).
   curl -sS -o /dev/null -w '%{http_code}\n' \
     "${deSEC}/auth/tokens/" \
     -H "Authorization: Token ${DESEC_LIMITED_TOKEN}"

   # Public resolvers still return the same site and mail records.
   dig +short NS justinhayes.me @1.1.1.1
   dig +short A justinhayes.me @1.1.1.1
   dig +short MX justinhayes.me @1.1.1.1
   dig +short TXT justinhayes.me @1.1.1.1
   dig +short A apps.justinhayes.me @1.1.1.1
   ```

   The allowed write and delete return 2xx (or 204 on delete); the two writes
   outside the policy, the token listing, and the `A` write are refused with
   HTTP 403. The answers match [Zone records](#zone-records) and
   no public `apps.justinhayes.me` A record appears.

7. After the accepted `tofu/external` state change, create and verify a new
   recovery bundle from the canonical trusted checkout (`LIFE-08`). The bundle
   includes both `tofu/` and `tofu/external/` state, backup, and tfvars files;
   it never includes `.terraform/`, `*.example`, or any Bitwarden secret:

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   python3 scripts/recovery_bundle.py create \
     --source-root /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py verify
   ```

   Restore with `python3 scripts/recovery_bundle.py restore --to <new-empty-directory>`
   as documented in [docs/platform/recovery-bundle.md](recovery-bundle.md) and
   [docs/platform/rebuild-from-empty-nodes.md](rebuild-from-empty-nodes.md).
   The recovery bundle restores the token-policy state and non-secret token ID,
   never the token secret; re-create or read the secret from Bitwarden on a
   clean rebuild.

8. To rotate the token, keep the old token's policies in place until the old
   token is deleted. Changing `desec_token_id` without the `state rm` below
   would remove them first and leave the old token unrestricted.

   1. Create a replacement `alexandria-cert-manager` token as in step 2. Do not
      store its secret in Bitwarden yet: it is unrestricted until its policies
      exist.
   2. Make OpenTofu forget the old policies without deleting them, set the
      replacement token's ID in `tofu/external/terraform.tfvars`, and apply:

      ```bash
      tofu -chdir=tofu/external state rm \
        desec_token_policy.apps_acme_challenge_txt desec_token_policy.default
      tofu -chdir=tofu/external plan -out=external-token-policies.plan
      tofu -chdir=tofu/external apply external-token-policies.plan
      rm -f tofu/external/external-token-policies.plan
      ```

      The plan must create two policies and destroy nothing.
   3. Run step 6 with the replacement token.
   4. Store the replacement secret in Bitwarden as
      `platform-gateway.desec.token` and wait for the platform ExternalSecret
      to refresh.
   5. Delete the old token in deSEC, by its ID.
   6. Create and verify a recovery bundle as in step 7.

9. To remove the token, for example after a leak, delete it in deSEC first. That
   revokes it at once and deletes its policies. Then make OpenTofu forget them;
   `destroy` and `plan` fail once the token is gone, because the provider cannot
   read its policies:

   ```bash
   tofu -chdir=tofu/external state rm \
     desec_token_policy.apps_acme_challenge_txt desec_token_policy.default
   ```

   Remove the Bitwarden key `platform-gateway.desec.token` and the platform
   ExternalSecret and certificate resources that use it, or continue with
   step 8 from its first item to issue a replacement. Create and verify a
   recovery bundle.

10. To restore the zone's records after a mistake, use deSEC's web interface or
    API with the administration credential, outside OpenTofu, and set the
    records listed in [Zone records](#zone-records). Compare the result with
    public resolvers. Never add the zone to OpenTofu or import it into
    `tofu/external`.

    If the zone itself was deleted, create `justinhayes.me` again in deSEC and
    add the records. deSEC generates new DNSSEC keys, so replace the DS record
    at Hover with the one deSEC shows; until then validating resolvers reject
    the zone.

### Zone records

Exported from deSEC on 2026-12-25. Every record has a TTL of 3600. Update this
table when you change a site or mail record.

| Name | Type | Value |
| --- | --- | --- |
| `@` | A | `185.199.108.153`<br>`185.199.109.153`<br>`185.199.110.153`<br>`185.199.111.153` |
| `@` | MX | `10 mxext1.mailbox.org.`<br>`10 mxext2.mailbox.org.`<br>`10 mxext3.mailbox.org.`<br>`10 mxext4.mailbox.org.` |
| `@` | NS | `ns1.desec.io.`<br>`ns2.desec.org.` |
| `@` | TXT | `"v=spf1 include:mailbox.org ~all"` |
| `_dmarc` | TXT | `"v=DMARC1; p=none; rua=mailto:postmaster@justinhayes.me"` |
| `_github-pages-challenge-justin-hayes` | TXT | `"ec518da59d5b323f524d6b633d0829"` |
| `d9863c6555b497cee88806bb1a1371c54e9d82a6` | TXT | `"d1960b7f36eabfbbaea27b042b7e55f0f59ebff1"` |
| `mail` | CNAME | `mail.hover.com.cust.hostedemail.com.` |
| `mbo0001._domainkey` | CNAME | `mbo0001._domainkey.mailbox.org.` |
| `mbo0002._domainkey` | CNAME | `mbo0002._domainkey.mailbox.org.` |
| `mbo0003._domainkey` | CNAME | `mbo0003._domainkey.mailbox.org.` |
| `mbo0004._domainkey` | CNAME | `mbo0004._domainkey.mailbox.org.` |
| `www` | CNAME | `justin-hayes.github.io.` |
## Expected results

- The deSEC token `alexandria-cert-manager` exists with no domain-management or
  token-management permission.
- The secret is stored only in Bitwarden as `platform-gateway.desec.token` in
  project `alexandria-platform`; no secret is in HCL, tfvars, state, Git, output,
  or the recovery bundle.
- The first `tofu -chdir=tofu/external apply` creates only the two token
  policies (default `perm_write = false`, and `justinhayes.me` /
  `_acme-challenge.apps` / `TXT` with `perm_write = true`), and a following
  `plan` reports no changes.
- `tofu -chdir=tofu/external state list` lists only the two
  `desec_token_policy` resources and `tailscale_acl.tailnet`; the zone and its site/mail records are not managed by OpenTofu.
- With the limited token, writing and deleting a TXT record at
  `_acme-challenge.apps` succeeds; writing `_acme-challenge` TXT, writing
  `_acme-challenge.apps` A, and listing tokens fail.
- Public resolvers return the same NS, A, MX, TXT, and application-record
  answers as before.
- The recovery bundle includes `tofu/external` state/backup/tfvars, validates
  with one state per root, and contains no `.terraform/`, `*.example`, or secret
  material.

## Hard stops

- Missing deSEC administration access, missing `DESEC_API_TOKEN`,
  missing token ID, or Bitwarden write access unavailable. Report the missing
  input and stop; never invent a token ID or credential.
- Hover is not the registrar or `justinhayes.me` is not delegated to
  `ns1.desec.io` and `ns2.desec.org`; fix the delegation manually in Hover first
  (`EDGE-09`).
- The limited token has, or is asked to have, domain-management or
  token-management permission, or any write access outside the
  `_acme-challenge.apps` TXT RRset. Never widen the token; stop and recreate it
  with only the intended scope.
- A plan would destroy or replace a policy of a token that still exists. That
  leaves the token unrestricted; follow step 8 or 9.
- `tofu -chdir=tofu/external plan` proposes managing a zone, domain, or
  site/mail record, or `state list` shows anything other than the two token
  policies and `tailscale_acl.tailnet`; stop and do not apply or import the zone.
- Any secret, administration token, limited token secret, Authorization header,
  state content, or tfvars content appears in output, logs, Git, or the recovery
  bundle.
- The limited token can write outside `_acme-challenge.apps` TXT, list tokens,
  or manage domains; stop, do not issue certificates, and remove or recreate the
  token.
- A recovery bundle fails `verify`, lacks a state file in either OpenTofu root,
  or contains `.terraform/`, `*.example`, or an unexpected path; stop and keep
  the previous verified bundle.

## Rollback or rebuild

- If a plan for the token touches anything but its two policies, do not apply it;
  correct `tofu/external` and rerun `plan`.
- To roll back, delete the token in deSEC as in step 9. Do not destroy the
  policies of a token that still exists: that leaves it unrestricted.
- If a token secret or administration credential was exposed, remove or rotate
  the token in deSEC (steps 8 and 9), update Bitwarden, reconcile the platform
  ExternalSecret, and create a new recovery bundle; never widen the
  replacement token.
- If DNS records were changed by mistake, restore them manually in deSEC from
  [Zone records](#zone-records) and verify with public resolvers.
- If the trusted machine or cluster is rebuilt, restore the newest verified
  recovery bundle, then read or recreate the limited token secret in Bitwarden
  and reapply `tofu/external` policies with the administration credential as
  part of [docs/platform/rebuild-from-empty-nodes.md](rebuild-from-empty-nodes.md).

## Retained evidence

Record in a sanitized file under `docs/evidence/platform/<UTC timestamp>-desec-token.md`
only after the live steps are actually run: the UTC date, deSEC token name and
non-secret ID/policy addresses, the `tofu plan`/`apply`/`state list` summaries,
the public DNS query results before and after, the HTTP status codes for the
allowed TXT write/delete and the refused writes and token listing, the Hover
registrar/nameserver check result, the recovery bundle path and `verify` result,
and any failure or rollback action. Never record secret values, administration
or limited token secrets, Authorization headers, OpenTofu state contents,
tfvars contents, or recovery bundle contents.
