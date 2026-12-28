# Split DNS for cluster apps

This runbook adds tailnet split DNS through the `tofu/external` OpenTofu root so
that only `apps.justinhayes.me` resolves through the private DNS Tailscale
Service. It covers `EDGE-04`, `EDGE-05`, `LIFE-02`, and `LIFE-11`.

Run everything from the trusted control machine, where the canonical checkout
is `/home/justin/Code/alexandria-infra` and holds the OpenTofu state. The
readiness gate queries the control machine's normal system resolver, so run it
on the trusted control machine. One apply changes one external configuration
surface, split DNS for `apps.justinhayes.me` (`LIFE-02`), and no other DNS
setting, search path, tailnet grant, or deSEC record. Never print, log, or
commit an API access token, state contents, or tfvars contents.

## Prerequisites

- Owner or Admin access to the [Tailscale admin console](https://console.tailscale.com/admin)
  and a Tailscale API access token, created under **Settings > Keys** with a
  1-day expiry, supplied only as `TAILSCALE_API_KEY` in the environment.
- A deSEC administration token, supplied only as `DESEC_API_TOKEN` in the
  environment, because the same `tofu/external` root holds the token policies
  described in [docs/platform/desec-token.md](desec-token.md).
- The non-secret `tofu/external/terraform.tfvars` values for this root
  (`desec_token_id`, `tailnet_hosts`, `tailnet_operator_login`,
  `tailnet_shared_access`, and `private_dns_address`), as described in
  [docs/platform/tailnet-policy.md](tailnet-policy.md),
  [docs/platform/desec-token.md](desec-token.md), and
  [Authoritative inputs](#authoritative-inputs). This file is git-ignored and
  kept in the recovery bundle; never commit it.
- `tofu` 1.13.13, `kubectl`, `curl`, `jq`, and `dig` or `getent`.
- The live `platform-dns/private-dns` Service from the private DNS ticket
  (`alexandria-platform#4`) with a single IPv4 Tailscale Service address. Its
  non-secret configured address is `private_dns_address` in git-ignored
  `tofu/external/terraform.tfvars` (sanitized evidence placeholder:
  `100.64.0.207` at `private-dns.example.ts.net`); the live address is never
  committed.
- Admin kubeconfig context `alexandria-talos` on the control machine.
- The recovery share and bundle passphrase, as in
  [docs/platform/recovery-bundle.md](recovery-bundle.md), to create a new
  recovery bundle after the apply (`LIFE-08`).
- A session on the trusted control machine that does not depend on Tailscale,
  such as SSH to `192.168.0.100`, while you apply, and the change window for
  this external configuration mutation.
- The [read-only credential](readonly-credential.md), issued and unexpired: the
  readiness commands here run without `--context`.

## Authoritative inputs

- `tofu/external/split-dns.tf`: commits one
  `tailscale_dns_split_nameservers.apps` resource with
  `domain = "apps.justinhayes.me"` and
  `nameservers = [var.private_dns_address]`. It contains no address.
- `tofu/external/terraform.tfvars`: the git-ignored non-secret input on the
  trusted control machine that sets `private_dns_address` to the single IPv4
  address of `svc:private-dns` (for example `100.64.0.207`). This is the only
  configured source for the address; `scripts/verify_platform.py` reads this
  file on the trusted control machine, ignores comments, and requires exactly
  one IPv4 `private_dns_address = "..."` assignment.
- The live Service address read from
  `kubectl --context alexandria-talos -n platform-dns get service private-dns`
  (`status.loadBalancer.ingress[*].ip`). It must be one IPv4 address equal to
  the configured value in `tofu/external/terraform.tfvars` before any apply.
- The control machine's normal system resolver answers, which
  `scripts/verify_platform.py --gate split-dns` compares with its recorded
  `SPLIT_DNS_*` baselines:
  - `x.apps.justinhayes.me` A: `192.168.0.240`.
  - `justinhayes.me` A: `185.199.108.153`, `185.199.109.153`,
    `185.199.110.153`, `185.199.111.153`.
  - `example.com` A: `104.20.23.154`, `172.66.147.243`.
- `tofu/external/tailnet.tf`: the tailnet policy, grants, route approvals, and
  `svc:private-dns` already applied by #60. This change must not alter it.
- Public DNS baseline: `apps.justinhayes.me` and `x.apps.justinhayes.me` are
  NXDOMAIN publicly; split DNS affects only tailnet clients, never the public
  zone or site/mail records.
- Environment-only provider credentials `TAILSCALE_API_KEY` and
  `DESEC_API_TOKEN`; they are never stored in HCL, variables, tfvars, state,
  or Git.

## Commands

1. From the root of the checkout that holds the state, load the administration
   credentials without echo. Keep the same shell for the remaining steps:

   ```bash
   read -rsp "Tailscale API access token: " TAILSCALE_API_KEY; echo
   read -rsp "deSEC administration token: " DESEC_API_TOKEN; echo
   export TAILSCALE_API_KEY DESEC_API_TOKEN
   ts() {
     local path="$1"; shift
     curl -sS -K - "$@" "https://api.tailscale.com/api/v2/${path}" \
       <<<"header = \"Authorization: Bearer ${TAILSCALE_API_KEY}\""
   }
   ```

2. Compare the live Service address with the configured address before
   applying, and save the current split DNS setting as the rollback copy. The
   command stops without continuing if the Service does not have exactly one
   IPv4 ingress address or if it differs from `private_dns_address` in
   git-ignored `tofu/external/terraform.tfvars`; the tfvars file is read with
   the same comment stripping, single-assignment, and IPv4 interpretation that
   the plan and readiness verifier use:

   ```bash
   set -euo pipefail
   install -d -m 0700 ~/.cache/scratch/private-dns-split
   kubectl --context alexandria-talos -n platform-dns \
     get service private-dns -o json \
     > ~/.cache/scratch/private-dns-split/service-before.json
   python3 - <<'PY'
import ipaddress
import json
import re
import sys
from pathlib import Path

service = json.loads(
    (Path.home() / ".cache/scratch/private-dns-split/service-before.json").read_text(
        encoding="utf-8"
    )
)
ingress = (
    ((service.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
)
if (
    len(ingress) != 1
    or not isinstance(ingress[0], dict)
    or set(ingress[0]) != {"ip"}
):
    sys.exit(
        "STOP: platform-dns/private-dns must have exactly one IPv4 "
        "LoadBalancer ingress address"
    )
try:
    live = ipaddress.IPv4Address(ingress[0]["ip"])
except (KeyError, TypeError, ValueError):
    sys.exit("STOP: platform-dns/private-dns ingress is not one IPv4 address")

text = Path("tofu/external/terraform.tfvars").read_text(encoding="utf-8")
result = []
index = 0
in_string = False
escaped = False
while index < len(text):
    char = text[index]
    if in_string:
        result.append(char)
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            in_string = False
        index += 1
        continue
    if char == '"':
        in_string = True
        result.append(char)
        index += 1
        continue
    if char == "#":
        newline = text.find("\n", index)
        if newline == -1:
            break
        result.append("\n")
        index = newline + 1
        continue
    if text.startswith("//", index):
        newline = text.find("\n", index)
        if newline == -1:
            break
        result.append("\n")
        index = newline + 1
        continue
    if text.startswith("/*", index):
        closing = text.find("*/", index + 2)
        if closing == -1:
            sys.exit("STOP: unterminated comment in tofu/external/terraform.tfvars")
        result.append("\n" * text.count("\n", index, closing + 2))
        index = closing + 2
        continue
    result.append(char)
    index += 1
if in_string:
    sys.exit("STOP: unterminated string in tofu/external/terraform.tfvars")
pattern = re.compile(
    r'(?m)^[ \t]*private_dns_address[ \t]*=[ \t]*"([^"]*)"[ \t]*$'
)
values = pattern.findall("".join(result))
if len(values) != 1:
    sys.exit(
        "STOP: tofu/external/terraform.tfvars must set private_dns_address "
        "exactly once"
    )
try:
    configured = ipaddress.ip_address(values[0].strip())
except ValueError:
    sys.exit(
        "STOP: tofu/external/terraform.tfvars private_dns_address is not an IP "
        "address"
    )
if configured.version != 4:
    sys.exit(
        "STOP: tofu/external/terraform.tfvars private_dns_address must be an "
        "IPv4 address"
    )
if str(configured) != str(live):
    sys.exit(
        "STOP: live private DNS Service address does not match configured "
        "private_dns_address; update git-ignored tofu/external/terraform.tfvars "
        "and repeat this comparison before plan and apply"
    )
print("Live and configured private_dns_address match")
PY
ts tailnet/-/dns/split-dns > ~/.cache/scratch/private-dns-split/before.json
jq . ~/.cache/scratch/private-dns-split/before.json
```

   If this stops, do not run step 3. Follow
   [Rebuilt cluster or new private DNS address](#rebuilt-cluster-or-new-private-dns-address)
   to update the git-ignored value and repeat this comparison. The saved copy
   should show `{}` before the first apply (or the existing
   `apps.justinhayes.me` setting on a reapply).

3. Initialize and create a saved plan. Review it before applying:

   ```bash
   tofu -chdir=tofu/external init -input=false
   tofu -chdir=tofu/external plan -out=external-split-dns.plan
   tofu -chdir=tofu/external show external-split-dns.plan
   ```

4. Review the saved plan. It must create or update only
   `tailscale_dns_split_nameservers.apps` and change nothing else. If it
   changes `tailscale_acl.tailnet`, a `desec_token_policy`, another domain,
   search path, or global nameserver, stop without applying and correct or roll
   back. Never apply in the same command block as the plan review.

5. Apply the reviewed saved plan, confirm the next plan reports no changes, and
   confirm the shared-root state list contains only the expected resources:

   ```bash
   set -euo pipefail
   test -f tofu/external/external-split-dns.plan
   tofu -chdir=tofu/external apply external-split-dns.plan
   rm -f tofu/external/external-split-dns.plan
   tofu -chdir=tofu/external plan
   tofu -chdir=tofu/external state list
   ```

6. Verify Tailscale, the normal resolver on the trusted control machine, and
   the readiness gate. `justinhayes.me` and `example.com` must still return
   their public answers:

   ```bash
   ts tailnet/-/dns/split-dns | jq .
   dig +short A x.apps.justinhayes.me
   getent ahostsv4 x.apps.justinhayes.me
   dig +short A justinhayes.me
   getent ahostsv4 justinhayes.me
   dig +short A example.com
   getent ahostsv4 example.com
   python3 scripts/verify_platform.py --gate split-dns
   ```

7. Demonstrate removal and reapply, and record both results for the evidence.
   Save the file, remove only the `tailscale_dns_split_nameservers.apps`
   resource block from `tofu/external/split-dns.tf` (leave its comments; the
   git-ignored `tofu/external/terraform.tfvars` is unchanged), then plan,
   review that only the split DNS resource is destroyed, apply, and inspect the
   unset state:

   ```bash
   cp tofu/external/split-dns.tf ~/.cache/scratch/private-dns-split/split-dns.tf
   ```

   After the temporary edit:

   ```bash
   set -euo pipefail
   tofu -chdir=tofu/external plan -out=external-split-dns-removal.plan
   tofu -chdir=tofu/external show external-split-dns-removal.plan
   ```

   Only after confirming the plan destroys only
   `tailscale_dns_split_nameservers.apps` and changes nothing else:

   ```bash
   set -euo pipefail
   tofu -chdir=tofu/external apply external-split-dns-removal.plan
   rm -f tofu/external/external-split-dns-removal.plan
   ts tailnet/-/dns/split-dns | jq .
   dig +short A x.apps.justinhayes.me
   ```

   The removal apply must destroy only
   `tailscale_dns_split_nameservers.apps`; the API returns `{}` and the normal
   resolver no longer returns `192.168.0.240` for `x.apps.justinhayes.me`.
   If the old answer is still cached, wait for its 300-second TTL or flush the
   local resolver cache before recording the result. Restore the file, plan and
   review the restore, then apply:

   ```bash
   cp ~/.cache/scratch/private-dns-split/split-dns.tf tofu/external/split-dns.tf
   set -euo pipefail
   tofu -chdir=tofu/external plan -out=external-split-dns-restore.plan
   tofu -chdir=tofu/external show external-split-dns-restore.plan
   ```

   After confirming the restore plan creates only
   `tailscale_dns_split_nameservers.apps`:

   ```bash
   set -euo pipefail
   tofu -chdir=tofu/external apply external-split-dns-restore.plan
   rm -f tofu/external/external-split-dns-restore.plan
   tofu -chdir=tofu/external plan
   dig +short A x.apps.justinhayes.me
   python3 scripts/verify_platform.py --gate split-dns
   ```

8. Create and verify a recovery bundle for the accepted state change, then end
   the shell's credentials:

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   python3 scripts/recovery_bundle.py create --source-root "$(pwd)"
   python3 scripts/recovery_bundle.py verify
   unset TAILSCALE_API_KEY DESEC_API_TOKEN
   ```

### Rebuilt cluster or new private DNS address

A rebuilt cluster can get a new Tailscale Service address for
`svc:private-dns`. The switch and rebuild runbooks send you here. Start a shell
of its own in the checkout you are working in, so that step 2's `set -e` and the
tokens end with it and leave your runbook's shell as it was:

```bash
bash
```

In it, run step 1, then step 2. When the live Service address differs from
`private_dns_address` in git-ignored `tofu/external/terraform.tfvars` (or the
Service is not ready yet), step 2 stops before applying, which also ends that
shell. Once the Service has one stable IPv4 address, update
`private_dns_address` in `tofu/external/terraform.tfvars` on the trusted control
machine (never in a tracked file) to that address, start the shell again, and
repeat step 1 and step 2's comparison (it must print that the live and
configured addresses match). Create and review a new plan in steps 3–4, apply
the reviewed plan in step 5, run step 6 to verify the mapping and gate, and step
8 to create a new recovery bundle containing the updated `tofu/external` state
and tfvars. Then `exit` back to your runbook. Never skip the repeated comparison
after changing the tfvars value. Do not edit the address in the Tailscale admin
console directly; OpenTofu owns it and would remove the edit on the next apply.
If the state was lost, restore the newest verified recovery bundle first, then
check the live Service address as above.

## Expected results

- The plan before apply creates or updates only
  `tailscale_dns_split_nameservers.apps`; the next plan reports no changes.
  `tofu/external state list` includes it beside the existing
  `tailscale_acl.tailnet` and two `desec_token_policy` resources.
- Tailscale's split DNS API returns only `apps.justinhayes.me` mapped to the
  configured and live address (sanitized evidence placeholder: `100.64.0.207`;
  the configured value is in git-ignored `tofu/external/terraform.tfvars`);
  no other domain, global nameserver, search path, or grant changes.
- The trusted control machine's normal resolver returns `192.168.0.240` for
  `x.apps.justinhayes.me`. `justinhayes.me` and `example.com` return their
  unchanged public addresses, and `python3 scripts/verify_platform.py --gate
  split-dns` passes.
- Removing the resource and applying destroys only the split DNS setting:
  Tailscale returns `{}` and the trusted control machine no longer returns
  `192.168.0.240` for `x.apps.justinhayes.me`. Restoring the file and applying
  restores both the setting and the passing gate.
- The recovery bundle is created and passes `verify`.

## Hard stops

- The live `platform-dns/private-dns` Service is missing, has no single IPv4
  Tailscale address, or its address differs from the configured
  `private_dns_address` in git-ignored `tofu/external/terraform.tfvars`. Stop;
  use the update procedure above.
- `private_dns_address` is missing, duplicated, commented out, or not one IPv4
  address in `tofu/external/terraform.tfvars`. Stop and correct the non-secret
  variable before applying.
- The Tailscale admin credential or deSEC administration credential is
  unavailable, or is requested in HCL, tfvars, state, output, or Git. Stop and
  report the missing input; never invent a value.
- The plan or apply would change `tailscale_acl.tailnet`, a
  `desec_token_policy`, a tailnet search path or global nameserver, another
  split DNS domain, or any deSEC record. Stop and do not apply.
- A gate failure after apply, a normal-resolver answer other than
  `192.168.0.240` for `x.apps.justinhayes.me`, or changed `justinhayes.me` or
  `example.com` answers. Stop, inspect the split DNS response for unintended
  domains, and roll back.
- The removal or reapply apply changes anything other than
  `tailscale_dns_split_nameservers.apps`.
- A recovery bundle fails `verify` or contains `.terraform/`, `*.example`, or
  unexpected material; stop and keep the previous verified bundle.
- Any token, credential, state, or tfvars content appears in output, logs,
  evidence, or Git.

## Rollback or rebuild

- To roll back the setting, revert `tofu/external/split-dns.tf` to the previous
  committed version (or the saved copy from step 7) and run
  `tofu -chdir=tofu/external plan` and `apply` so the plan changes only
  `tailscale_dns_split_nameservers.apps`. Confirm with `ts tailnet/-/dns/split-dns`
  that the response matches `before.json`. If only `private_dns_address`
  changed, restore its previous value in git-ignored
  `tofu/external/terraform.tfvars`, repeat step 2's comparison, and apply a
  reviewed plan. In an emergency, the Tailscale admin
  console's **DNS > Nameservers > Split DNS** page can remove
  `apps.justinhayes.me`; then revert Git and plan until no changes remain.
- If the state is lost, restore the newest verified recovery bundle as in
  [docs/platform/rebuild-from-empty-nodes.md](rebuild-from-empty-nodes.md). If
  the resource exists live but is missing from restored state, import it with
  `tofu -chdir=tofu/external import tailscale_dns_split_nameservers.apps apps.justinhayes.me`
  and confirm the next plan reports no changes.
- If a rebuilt cluster gets a new `svc:private-dns` address, follow
  [Rebuilt cluster or new private DNS address](#rebuilt-cluster-or-new-private-dns-address):
  update the configured value in `tofu/external/terraform.tfvars`, apply,
  verify the gate, and create a new recovery bundle. Never point split DNS at a
  guessed or stale address.
- If public site or mail answers were changed by mistake, restore them from
  [docs/platform/desec-token.md](desec-token.md)'s zone records outside
  OpenTofu; this root must never manage the zone.

## Retained evidence

Record a sanitized file at
`docs/evidence/platform/<UTC timestamp>-private-dns.md` (append a split DNS
section to the existing file if it already records #4), and never record
tokens, state, raw tfvars contents, real private tailnet identifiers, or raw
Kubernetes Secret data. Include: the UTC date and source revisions; the live
Service address and hostname as sanitized placeholders; the configured address
read from git-ignored `tofu/external/terraform.tfvars` on the trusted control
machine; the initial, removal, restore, and next `tofu plan`/`apply` summaries
and state list; the Tailscale split DNS response; the trusted control machine's
normal-resolver answers for `x.apps.justinhayes.me`, `justinhayes.me`, and
`example.com`; the `verify_platform.py --gate split-dns` result; the recovery
bundle name and `verify` result; and any failure or rollback action.
