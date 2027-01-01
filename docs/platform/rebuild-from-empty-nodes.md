# Rebuild from empty Nodes

This runbook rebuilds the three-Node Talos cluster from empty Nodes, a clean
checkout and the newest verified recovery bundle to `PlatformReady`. It covers
`BOOT-07`, `BOOT-08`, `LIFE-05`, `LIFE-06`, `LIFE-09`, and `LIFE-11`, and
reflects ADR 0008 §1 through §4: Cilium is the only edge, socket load balancing
stays out of Pods, Ansible owns all Argo CD configuration, and one readiness
command decides readiness.

Empty Nodes are three new Talos VMs: OpenTofu replaces the old ones with VMs
created from the pinned Talos image. Everything they held is lost, every
`local-path` volume included. The Standalone VMs `db01` (`192.168.0.15`) and
`obj01` (`192.168.0.16`) keep running and are never changed.

Run everything from the trusted control machine, from the root of the clean
checkout. The canonical trusted checkout is
`/home/justin/Code/alexandria-infra`.

## Prerequisites

- The trusted control machine (`192.168.0.100`) and a shell on the Proxmox host
  that does not go through the cluster. Use **one terminal** for the whole
  runbook: later steps use variables and functions set earlier. If it closes,
  delete `tofu/stopped_override.tf` if it exists, then repeat the blocks of step 5
  that set variables and define functions.
- `python3`, `kubectl`, `helm` 3.x (not 4), `ansible-playbook`, and the Ansible
  collections from `ansible/requirements.yml` on the trusted control machine.
- The Python packages `kubernetes==32.0.1` and `ansible-core==2.22.1`, installed
  with `uv tool install --python 3.13 --with kubernetes==32.0.1 --with-executables-from ansible-core ansible-core==2.22.1`
  so `ansible-playbook --version` reports 2.22.1. The control-machine check that
  step 1 runs and `site.yml` includes first checks for `kubectl`, Helm 3.x, the
  Python package `kubernetes`, `talosctl` at the pinned version, `argocd`, the
  presence of `tofu`, `jq`, `gpg`, and `tailscale`, and the required Ansible
  collections, and stops before it changes a Node.
- `talosctl` at the `talos_version` in `ansible/group_vars/all/vars.yml`,
  OpenTofu 1.13.13, `jq`, `gpg`, `tailscale` and `argocd`.
- The Proxmox API endpoint and token, for the `tofu` commands. The token's
  permissions are in the [build spec](../spec/build-spec.md). The Proxmox
  datacenter firewall is enabled.
- The Synology NFS export `192.168.0.189:/volume1/alexandria-recovery`
  mounted at `/srv/alexandria-recovery` (from `docs/platform/recovery-bundle.md`),
  with the share's Synology snapshot requirement for `LIFE-08` checked and
  recorded as required in that runbook, and writable only for this rebuild.
- A clean checkout of this repository, the recovery bundle passphrase, and the
  Ansible Vault passphrase outside the repository. Never put either passphrase
  or the Proxmox token on a command line or in a log.
- A Tailscale API access token and a deSEC administration token, in case split
  DNS or the device list must change (step 8).
- The operator's admin kubeconfig at `~/.kube/config` with context
  `alexandria-talos`; the site playbook writes this context.
- `api.github.com` reachable from the control machine. The `repository-scope`
  gate sends one read-only `GET` there; during a GitHub outage it is an
  evaluation error (exit 2) and no verdict is granted.
- `openssl`, and `api.certspotter.com` reachable from the control machine, for
  the certificate check in step 5. It needs no account. Only a lost cluster that
  is rebuilt at the certificate limit also needs
  [`cmctl`](https://cert-manager.io/docs/reference/cmctl/), in step 8.
- The readiness command runs without `--context` and uses the
  [read-only credential](readonly-credential.md), which step 8 issues for the
  new cluster.
- For step 9, the operator with their GitHub account and a web browser.
- `MouseionReady` applies only where the cluster runs Mouseion, and needs a
  control machine that `db01` and `obj01` admit: meet its
  [prerequisites](../validation/README.md#mouseionready-prerequisites) first, or
  stop.

## Authoritative inputs

- The newest verified bundle in `RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery`.
  Its contents are defined in
  [docs/platform/recovery-bundle.md](recovery-bundle.md): both Ansible Vault
  files, which hold the Talos secrets in `vault_talos_secrets`, every OpenTofu
  state and variable file from both `tofu/` and `tofu/external/`, the manifest,
  and `recovery/non-secret-inputs.json`.
- `tofu/main.tf`: the Talos VMs are `module.talos_vm[...]`, and the pinned Talos
  image is `proxmox_download_file.talos_image`. The committed configuration
  always runs the Talos VMs.
- `ansible/inventory.yml` and `ansible/group_vars/all/vars.yml`: the pinned
  substrate values (the Talos and Kubernetes pins, Cilium `1.20.6`, Gateway API
  `v1.6.3`, Argo CD chart `10.20.14` and `v3.6.7`, context `alexandria-talos`).
- `scripts/recovery_bundle.py`, `scripts/talos_config.py`,
  `scripts/certificate_limit.py`,
  `scripts/issue-readonly-credential.sh`, `scripts/verify_platform.py`,
  `scripts/validate_repository.py`, and the Bootstrap playbooks
  `ansible/playbooks/site.yml`, `ansible/playbooks/bootstrap-network.yml`,
  `ansible/playbooks/bootstrap-argocd.yml`,
  `ansible/playbooks/bootstrap-credentials.yml`, and
  `ansible/playbooks/storage-restart-check.yml` at the checkout's merged
  revision.
- `docs/validation/readiness-allowlist.json`, whose `BootstrapReady` section
  must be empty, and `docs/validation/ownership.json`.
- The non-secret Bitwarden recovery inputs in `docs/bitwarden/runtime-authority.md`.

## Commands

From step 3 on, the blocks use the scratch directory
`~/.cache/scratch/switch-to-talos`.

### 1. Check the control machine, start the clock and check the share

First check the control machine, before the clock starts. The check uses only
committed values, so it works before the bundle is restored, when the checkout
has no Vault file:

```bash
cd ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/control-machine-check.yml --limit localhost
cd ..
```

It must end with `failed=0`. Otherwise install what it names and run it again.

The output of `findmnt` must show `192.168.0.189:/volume1/alexandria-recovery`
at `/srv/alexandria-recovery`. Stop if it does not:

```bash
install -d -m 0700 ~/.cache/scratch/switch-to-talos
date -u +%FT%TZ | tee ~/.cache/scratch/switch-to-talos/start
findmnt -T /srv/alexandria-recovery -o TARGET,SOURCE,FSTYPE
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
```

### 2. Check what the rebuild destroys

If the cluster still answers, list its volumes and claims:

```bash
kubectl --context alexandria-talos get pv,pvc -A
```

Stop if a claim holds data that cannot be downloaded again: step 5 destroys it.
If the cluster does not answer, go on only if you know that no claim held such
data.

### 3. Restore the bundle

A retry after step 5 has applied anything continues in the same checkout, and
skips this step. If that checkout is gone, restore the newest bundle, never an
older one: only its state knows the new VMs.

After a lost host, the [build spec](../spec/build-spec.md) has already restored
the files and saved the new VMs' state in a new bundle: skip this step then too.

Verify the newest bundle on the share and restore it into the checkout:

```bash
python3 scripts/recovery_bundle.py verify
RESTORE_DIR="$(mktemp -d "${HOME}/.cache/scratch/alexandria-restore.XXXXXX")"
python3 scripts/recovery_bundle.py restore --to "$RESTORE_DIR"
install -d -m 0700 ansible/group_vars/all tofu tofu/external
install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/vault.yml" \
  ansible/group_vars/all/vault.yml
install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/bitwarden-vault.yml" \
  ansible/group_vars/all/bitwarden-vault.yml
find "$RESTORE_DIR/tofu" -maxdepth 1 -type f \
  \( -name '*.tfstate' -o -name '*.tfstate.backup' -o -name '*.tfvars' \) \
  -exec install -m 0600 {} tofu/ \;
find "$RESTORE_DIR/tofu/external" -maxdepth 1 -type f \
  \( -name '*.tfstate' -o -name '*.tfstate.backup' -o -name '*.tfvars' \) \
  -exec install -m 0600 {} tofu/external/ \;
rm -rf "$RESTORE_DIR"
git status --short
```

`git status --short` prints nothing: the restored files are ignored by Git.

### 4. Check the restored Talos secrets

Before any VM is replaced, check that the restored secrets give a valid
configuration. The block prints no secret and removes what it generates:

```bash
(
  umask 077
  set -o pipefail
  check="$(mktemp -d "$HOME/.cache/scratch/switch-to-talos/check.XXXXXX")" || exit
  trap 'rm -rf "$check"' EXIT
  ansible-vault view --ask-vault-pass ansible/group_vars/all/vault.yml |
    python3 -c 'import sys, yaml
try:
    sys.stdout.write(yaml.safe_load(sys.stdin)["vault_talos_secrets"])
except Exception:
    sys.exit("vault_talos_secrets is missing or unreadable")' |
    python3 scripts/talos_config.py --output "$check/config" >/dev/null &&
    for node in node01 node02 node03; do
      talosctl validate --mode cloud --config "$check/config/$node.yaml" \
        >/dev/null 2>&1 || exit 1
    done
) && echo "Talos secrets: valid" ||
  echo "STOP: the Talos secrets do not give a valid configuration"
```

It prints `Talos secrets: valid`. After `STOP`, change nothing. Before any apply,
restore an earlier bundle that passes this check.

### 5. Replace the three Talos VMs

Give OpenTofu its Proxmox settings:

```bash
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_INSECURE=true
```

Read the token with a hidden prompt, so that it stays out of the shell history.
Paste this line alone:

```bash
read -rsp 'Proxmox API token: ' PROXMOX_VE_API_TOKEN && export PROXMOX_VE_API_TOKEN; echo
```

Define `plan_changes`. It removes the old plan of that name, plans again into
owner-only scratch storage, and lists what the plan would change:

```bash
plan_changes() {
  (
    set -o pipefail
    plan="$HOME/.cache/scratch/switch-to-talos/$1.plan"
    shift
    rm -f "$plan" &&
      tofu plan "$@" -out="$plan" &&
      tofu show -json "$plan" | jq -er '
        def unknown($u; $p): $u == true or
          ($p != [] and ($u | type) != "boolean" and unknown($u[$p[0]]; $p[1:]));
        if .format_version == null then error("not a plan") else . end
        | [ .resource_changes[]?
            | select(.change.actions != ["no-op"])
            | .change as $c
            | [ [$c.before, $c.after | paths(type != "object" and type != "array")]
                | unique[] | . as $p
                | select(unknown($c.after_unknown; $p) | not)
                | select(($c.before | getpath($p)) != ($c.after | getpath($p)))
              ] as $changed
            | [ $c.after_unknown // {} | to_entries[]
                | select(any(.value | ..; . == true)) | .key ] as $computed
            | (if $c.actions == ["update"]
                  and $changed - [["started"], ["on_boot"]] == []
               then "" else "STOP " end)
              + "\($c.actions | join(",")) \(.address) changes:"
              + ([ $changed[]
                   | " " + (map(tostring) | join("."))
                     + (if . == ["started"] or . == ["on_boot"]
                        then "=\($c.after[.[0]])" else "" end)
                 ] | add // " none")
              + " computed: \($computed | join(" "))"
          ]
        | if . == [] then "no changes" else .[] end'
  ) || { echo "STOP: no plan to review"; false; }
}
```

Before any new plan, also on a retry, check that the state matches Proxmox.
On the control machine:

```bash
cd tofu
tofu init
tofu show -json | jq -er '
  if .format_version == null then error("no state") else . end
  | [ .values.root_module.child_modules[]?.resources[]?
      | select(.type == "proxmox_virtual_environment_vm")
      | "\(.values.vm_id):\(.values.name)" ]
  | "STATE_VMS=\u0027\(join(" "))\u0027"' || echo "STOP: the state cannot be read"
cd ..
```

On the Proxmox host, paste the `STATE_VMS=...` line that it printed, then:

```bash
qm list | awk -v state="$STATE_VMS" '
  BEGIN {
    n = split(state, list, " ")
    for (i = 1; i <= n; i++) {
      known[list[i]] = 1
      split(list[i], part, ":")
      ids[i] = part[1]; names[i] = part[2]
      count[part[1]]++
      if (!(part[1] in first)) { first[part[1]] = part[2]; first_at[part[1]] = i }
    }
  }
  NR > 1 {
    pve[$1] = $2
    if ($2 ~ /^(talos-)?node0[1-3]$/ && !(($1 ":" $2) in known)) {
      print "STOP: not in the state: VM " $1 " " $2; comparison_failed = 1
    }
  }
  END {
    if (NR < 2) { print "STOP: qm list shows no VM"; comparison_failed = 1 }
    for (i = 1; i <= n; i++) {
      id = ids[i]
      if (count[id] > 1 && i > first_at[id]) {
        message = "STOP: state entries " first[id] " and " names[i] " share VM ID " id
        if (id in pve) message = message " (Proxmox VM " pve[id] ")"
        print message; comparison_failed = 1
      }
      if (count[id] == 1 && (id in pve) && pve[id] != names[i]) {
        print "STOP: state entry " names[i] " has VM ID " id ", which belongs to Proxmox VM " pve[id]
        comparison_failed = 1
      }
    }
    if (!comparison_failed) print "the state matches Proxmox"
  }'
```

It prints `the state matches Proxmox`. After any `STOP`, do not plan: a plan
could create a second VM at that address.

If a state entry points at the wrong VM — `qm list` printed `STOP: state entries
... share VM ID ...` or `STOP: state entry ... has VM ID ..., which belongs to
Proxmox VM ...` — repair the state only and do not destroy any VM. The stale
entry is the one whose name differs from the VM's name in `qm list`. Only a Talos
Node entry can be repaired: if the stale entry is not `talos-node01`,
`talos-node02` or `talos-node03` (for example `db01` or `obj01`), stop and
change nothing. The state entry name `talos-node01` maps to the module index
`node01`, `talos-node02` to `node02`, and `talos-node03` to `node03`.

Remove that Node's module from the state on the control machine, from the
repository root, substituting the stale Node's module in the command below for
`module.talos_vm["node01"]`. Never remove the VM: it belongs to the other state
entry; do not destroy any VM for this repair. Then make and verify a new recovery
bundle with the commands that follow the replacement apply. The older bundle
holds the wrong state and must not be restored, even if it was the newest bundle
before this repair:

```bash
(
  set -euo pipefail
  cd tofu
  tofu state rm 'module.talos_vm["node01"]'
  cd ..
  RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py create --source-root "$(pwd)"
  RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py verify
)
```

Repeat the comparison with Proxmox above.

If `qm list` printed `STOP: not in the state: VM ...`, or the state could not be
read (`STOP: the state cannot be read`) or `qm list` showed no VM (`STOP: qm
list shows no VM`), restore the newest bundle if the checkout holds an older one.
A `talos-node` VM that an interrupted apply of this rebuild left behind, which no
state entry names, holds nothing: after confirming no state entry names it,
remove it with `qm destroy <vmid>`. Do not destroy any VM on any other `STOP`.

A new VM's firewall is set only after the VM exists, so the replacements are
created stopped. The committed configuration always starts the Nodes. Define
`stopped_nodes`, which runs one command in `tofu/` with a temporary override file
that stops them, and removes the file afterwards:

```bash
stopped_nodes() {
  (
    trap 'rm -f stopped_override.tf' EXIT
    printf 'module "talos_vm" {\n  started = false\n  on_boot = false\n}\n' \
      >stopped_override.tf || { echo "STOP: no override file, nothing was run"; exit 1; }
    "$@"
  )
}
```

If the terminal closes while it runs, delete `tofu/stopped_override.tf` before
any other plan; `git status --short` lists it.

The plan passes `-replace` for the VM and both firewall resources of each Node
because, without the firewall resources, OpenTofu updates them in place and the
check refuses the plan. The apply runs one change at a time with `-parallelism=1`
because, in parallel, Proxmox can give a new VM the ID that a deleted one just
freed, and the apply then hangs. Name the Nodes to replace:

```bash
NODES='node01 node02 node03'
TARGET=()
```

Define `plan_replacement`. It passes only a plan that replaces exactly the VMs
of those Nodes and their firewall resources, creates them stopped, and changes
nothing else but the Talos image. Any other plan it deletes:

```bash
plan_replacement() {
  (
    set -o pipefail
    plan="$HOME/.cache/scratch/switch-to-talos/rebuild.plan"
    resources='vm.vm firewall_options.vm firewall_rules.allowed_sources'
    replace=()
    for node; do
      for resource in $resources; do
        replace+=("-replace=module.talos_vm[\"$node\"].proxmox_virtual_environment_$resource")
      done
    done
    [ "$#" -gt 0 ] && install -d -m 0700 "${plan%/*}" && rm -f "$plan" &&
      stopped_nodes tofu plan "${replace[@]}" "${TARGET[@]}" -out="$plan" &&
      tofu show -json "$plan" | jq -er --arg resources "$resources" '
        if .format_version == null then error("not a plan") else . end
        | ["delete,create", "create,delete", "create"] as $new
        | [ .resource_changes[]? | select(.change.actions != ["no-op"])
            | {address, after: .change.after, how: (.change.actions | join(","))} ] as $changes
        | [ $ARGS.positional[]
            | . as $node
            | ($resources | split(" "))[]
            | "module.talos_vm[\"\($node)\"].proxmox_virtual_environment_\(.)" ] as $wanted
        | [ ( ($wanted - [ $changes[] | select(.how | IN($new[])) | .address ])[]
              | "STOP: not replaced: \(.)" ),
            ( $changes[]
              | select((.address | IN($wanted[], "proxmox_download_file.talos_image") | not)
                       or (.how | IN($new[]) | not))
              | "STOP: not expected: \(.how) \(.address)" ),
            ( $changes[]
              | select(.address | endswith("_vm.vm"))
              | select(.after.started != false or .after.on_boot != false)
              | "STOP: would not be stopped: \(.address)" )
          ] as $stops
        | ($changes[] | "\(.how) \(.address)"), $stops[],
          (if $stops == [] then "replaces exactly what was asked"
           else ("" | halt_error(1)) end)' --args "$@"
  ) || {
    rm -f "$HOME/.cache/scratch/switch-to-talos/rebuild.plan"
    echo "STOP: no replacement to apply"
    false
  }
}
```

Before all three Nodes are replaced, check that the limit of Let's Encrypt
leaves room for the wildcard certificate again. The certificate is not backed up
(`EDGE-08`), so each new cluster uses another one, and Let's Encrypt allows five
for the same names and restores one every 34 hours. Skip this check only in
these two cases:

- **The cluster is lost:** its Gateway no longer serves HTTPS, and it is being
  rebuilt for that reason. A retry after the old VMs were replaced counts as
  lost too, unless the new Gateway already serves HTTPS. Waiting protects
  nothing, so rebuild at once. At the limit, until the certificate is issued at
  most about 34 hours later, apps have no HTTPS, `PlatformReady` is withheld and
  the four-hour bound is missed. Step 8 says how to request the certificate
  again.
- **Only one Node is replaced:** the cluster keeps its certificate.

```bash
python3 scripts/certificate_limit.py || echo "STOP: exit $?, replace no VM"
```

Go on only if it exits 0, which prints how many certificates are available and
no `STOP`. Otherwise the old cluster keeps working, so destroy nothing:

- **Exit 1:** none is available. Wait until the printed UTC time and run the
  check again. When it passes, start again from step 1, which restarts the clock.
  Step 3 says whether to restore the bundle again.
- **Exit 2:** it cannot tell. Run the check again later: the free query limit of
  Cert Spotter is hourly. Never count by hand or go on without an answer.

Then plan the replacement:

```bash
cd tofu
plan_replacement $NODES
```

It ends with `replaces exactly what was asked`. Apply, and make a new recovery
bundle at once (`LIFE-08`), also when the apply failed part way: only this state
knows the new VMs. A retry starts again at the comparison with Proxmox.

```bash
tofu apply -parallelism=1 "$HOME/.cache/scratch/switch-to-talos/rebuild.plan"
cd ..
RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py create --source-root "$(pwd)" &&
  RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py verify
```

Before any VM starts, check each new one on the Proxmox host:

```bash
python3 - ${NODES:-node01 node02 node03} <<'PY'
import json, re, socket, subprocess, sys

SOURCES = {"192.168.0.10/32", "192.168.0.11/32", "192.168.0.12/32",
           "192.168.0.100/32", "10.42.0.0/16"}


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def firewall(vmid, part):
    path = f"/nodes/{socket.gethostname().split('.')[0]}/qemu/{vmid}/firewall/{part}"
    return json.loads(run("pvesh", "get", path, "--output-format", "json"))


for node in sys.argv[1:]:
    name = f"talos-{node}"
    try:
        [vmid] = [line.split()[0] for line in run("qm", "list").splitlines()
                  if line.split()[1:2] == [name]]
        options = firewall(vmid, "options")
        rules = [rule for rule in firewall(vmid, "rules") if rule.get("enable") == 1]
        wrong = [what for what, good in (
            ("not stopped", run("qm", "status", vmid).split() == ["status:", "stopped"]),
            ("net0 has no firewall=1", re.search(
                r"(?m)^net0: (.*,)?firewall=1(,|$)", run("qm", "config", vmid))),
            ("firewall not enabled", options.get("enable") == 1),
            ("input policy is not DROP", options.get("policy_in") == "DROP"),
            ("rules do not admit exactly the five sources",
             {rule.get("source") for rule in rules} == SOURCES
             and all((rule.get("type"), rule.get("action"), rule.get("iface"))
                     == ("in", "ACCEPT", "net0") for rule in rules)),
        ) if not good]
    except Exception as error:
        wrong = [f"cannot be read ({type(error).__name__})"]
    print(f"STOP: {name}: {', '.join(wrong)}" if wrong else f"{name}: stopped and firewalled")
PY
```

Each VM is `stopped and firewalled`. After `STOP`, start none. Then start them
with the committed configuration, without `stopped_nodes` and with no `-target`:

```bash
cd tofu
plan_changes talos
```

This plan may contain only the Talos VMs of those Nodes, each as `update` with
`on_boot=true started=true`. Stop otherwise. Apply, and make a new recovery bundle
at once (`LIFE-08`), also when the apply failed part way:

```bash
tofu apply "$HOME/.cache/scratch/switch-to-talos/talos.plan"
cd ..
RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py create --source-root "$(pwd)" &&
  RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py verify
```

### 6. Probe the firewall from db01

Do this **before any configuration is applied**. First wait until the control
machine, which the Proxmox firewall admits, reaches the Talos API of all three.
A probe of a Node that has not booted proves nothing:

```bash
for address in 192.168.0.10 192.168.0.11 192.168.0.12; do
  timeout 300 bash -c "until timeout 3 bash -c '</dev/tcp/$address/50000' 2>/dev/null; do sleep 5; done" \
    && echo "$address answers" || echo "STOP: $address does not answer"
done
```

All three print `answers`. Then probe the same port from `db01`, which the
firewall must refuse. Each command asks for the Vault passphrase:

```bash
cd ansible
ansible 192.168.0.15 -i inventory.yml --ask-vault-pass -m ansible.builtin.wait_for -a 'host=192.168.0.10 port=50000 timeout=30 state=started'
ansible 192.168.0.15 -i inventory.yml --ask-vault-pass -m ansible.builtin.wait_for -a 'host=192.168.0.11 port=50000 timeout=30 state=started'
ansible 192.168.0.15 -i inventory.yml --ask-vault-pass -m ansible.builtin.wait_for -a 'host=192.168.0.12 port=50000 timeout=30 state=started'
cd ..
```

All three must **fail** with `Timeout when waiting for` and the address. Any
other error, such as `db01` being unreachable, proves nothing: correct it and
probe again.

**If one answers, stop: the Proxmox firewall does not work.** Never configure a
Node that the LAN can reach. Stop the Talos VMs at once:

```bash
cd tofu
tofu init
stopped_nodes plan_changes none
```

After `STOP`, stop the three `talos-node` VMs on the Proxmox host instead, with
`qm stop <vmid>`. This plan may contain only the three Talos VMs, each as
`update` and each only to stop it:

```bash
tofu apply "$HOME/.cache/scratch/switch-to-talos/none.plan"
cd ..
RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py create --source-root "$(pwd)" &&
  RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3 scripts/recovery_bundle.py verify
```

The last commands make a new recovery bundle (`LIFE-08`), also when the apply
failed part way.

### 7. Configure the Nodes

Run the site playbook twice. `--limit localhost` keeps it off every other
machine; it reaches the Nodes through the Talos API:

```bash
cd ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
cd ..
```

Both end with `failed=0`. It writes the machine configuration and `talosconfig`
under `~/.config/alexandria/talos/`, starts etcd, and adds the context
`alexandria-talos` to `~/.kube/config` unless that context already works. In the
second run nothing changes on the Nodes.

`site.yml` imports `bootstrap-network.yml` (Gateway API CRDs and Cilium), then
`bootstrap-credentials.yml` (the `external-secrets` Namespace and the two
Bitwarden token Secrets), then `bootstrap-argocd.yml` (pinned Argo CD,
repository Secret, and staged root handoff). The token Secrets must exist before
Argo CD advances the root to the complete catalog, because the ESO stores and
canaries that must become Healthy depend on them.

`kubectl logs` and `kubectl top` fail until Argo CD has synced the approver of
the kubelet certificates. That is expected.

### 8. Catalog, credential, and addresses

Wait until every Application is Synced, and every one except `mouseion` and
`root` is Healthy. `root`'s health includes `mouseion`'s, and Mouseion is not
part of `PlatformReady` (see the handoff below). The list grows while Argo CD
works through the catalog, so repeat until the last listing shows no other state:

```bash
kubectl --context alexandria-talos -n argocd wait applications --all \
  --for=jsonpath='{.status.sync.status}'=Synced --timeout=20m
kubectl --context alexandria-talos -n argocd get applications -o name |
  grep -vxE 'application\.argoproj\.io/(root|mouseion)' |
  xargs kubectl --context alexandria-talos -n argocd wait \
    --for=jsonpath='{.status.health.status}'=Healthy --timeout=20m
kubectl --context alexandria-talos -n argocd get applications
kubectl --context alexandria-talos top nodes
```

**No certificate yet.** Only after a lost cluster was rebuilt at the certificate
limit, the Gateway waits for its certificate, and the wait above fails. Read why:

```bash
kubectl --context alexandria-talos -n platform-gateway get certificate wildcard-apps \
  -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
```

At the limit, the message of Let's Encrypt says `retry after` and a UTC time.
cert-manager tries again by itself, but at intervals that grow from 1 to 32
hours. So once that time has passed, make it try at once with
[`cmctl`](https://cert-manager.io/docs/reference/cmctl/#renew), then repeat the
wait above. An attempt before that time fails and lengthens the interval:

```bash
cmctl renew --context alexandria-talos -n platform-gateway wildcard-apps
```

**Data and Mouseion handoff.** The rebuild does not change `db01` or `obj01`, so
Mouseion's data is still there. Argo CD syncs Mouseion, which downloads its
models into new volumes; that and its health are outside the four-hour bound, so
do not wait for them here. If its data must be restored, that is a separate
recovery
([Garage backup and recovery](../garage/backup-and-recovery.md#k6-restore-mouseions-files-and-database-together)),
also outside the bound.

`top nodes` lists `node01`, `node02` and `node03`. Then issue the read-only
credential for the new cluster. It replaces the file left from the old one:

```bash
scripts/issue-readonly-credential.sh
python3 scripts/verify_platform.py --gate readonly-credential
```

Compare the addresses with what is configured. The private DNS Service address
is not committed; it must agree with `private_dns_address` in git-ignored
`tofu/external/terraform.tfvars`. Do not print or commit the rest of that file,
which also holds `desec_token_id`, `tailnet_operator_login`, and
`tailnet_shared_access`:

```bash
grep private_dns_address tofu/external/terraform.tfvars
kubectl --context alexandria-talos -n platform-dns get service private-dns \
  -o jsonpath='{.status.loadBalancer.ingress[0].ip}{"\n"}'
sed -n '/tailnet_hosts/,/}/p' tofu/external/terraform.tfvars
tailscale status
python3 scripts/verify_platform.py --gate split-dns
```

If the Service has no single IPv4 Tailscale address, stop before applying split
DNS.

- If the live private DNS address differs, follow
  [Rebuilt cluster or new private DNS address](private-dns-split.md#rebuilt-cluster-or-new-private-dns-address)
  in [docs/platform/private-dns-split.md](private-dns-split.md). Apply split DNS
  only after its comparison matches and the plan shows only
  `tailscale_dns_split_nameservers.apps`, with `TAILSCALE_API_KEY` and
  `DESEC_API_TOKEN` supplied only as environment credentials. Never edit split
  DNS directly in the Tailscale admin console.
- If a device in `tailnet_hosts` has another address in `tailscale status`,
  correct it in `tofu/external/terraform.tfvars` and run steps 1 to 5 of
  [the tailnet policy](tailnet-policy.md). The plan may change only
  `tailscale_acl.tailnet`.

### 9. Prove GitHub sign-in

Before relying on GitHub sign-in, the operator proves it on the rebuilt cluster.
The `argocd-sso` gate cannot sign in to GitHub. Sign in at
`https://argocd.apps.justinhayes.me` in a private browser window, then with the
CLI as in
[Sign in from the command line](argocd-oauth-app.md#sign-in-from-the-command-line).
Then evaluate the live policy for the operator's numeric ID and for another
user's, here `1`:

```bash
argocd admin settings rbac can 1644362 sync applications '*/*' \
  --namespace argocd --context alexandria-talos
argocd admin settings rbac can 1 get applications '*/*' \
  --namespace argocd --context alexandria-talos &&
  echo "STOP: user ID 1 is allowed"
```

The first answers `Yes`. The second answers `No` and exits 1. A warning that
`role:admin` is not in the policy is expected, because that role is built in.

### 10. Storage restart check

This restarts `node02` and proves that its `local-path` volumes keep their data:

```bash
cd ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/storage-restart-check.yml -e confirm_restart=node02
cd ..
```

It ends with `failed=0`, after comparing both checksums and removing its
namespace and volumes.

### 11. Verdicts, finish time, and a new bundle

```bash
python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/
date -u +%FT%TZ | tee ~/.cache/scratch/switch-to-talos/finish
```

It is `granted`, and the finish time ends the four-hour bound. The
`root-handoff` gate of `BootstrapReady` needs `root` Healthy, which includes
Mouseion's health. Where the cluster runs Mouseion, wait until Argo CD reports
Application `mouseion` Synced and Healthy first:

```bash
python3 scripts/verify_platform.py --verdict BootstrapReady --report docs/evidence/platform/
```

It is `granted`. Only where the cluster runs Mouseion, and the control machine
meets the
[`MouseionReady` prerequisites](../validation/README.md#mouseionready-prerequisites),
also request it; otherwise skip it, or stop if Mouseion must be proven:

```bash
python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
```

It is `granted`. The reports name the pinned Talos and Kubernetes versions, so record
what the three Nodes run:

```bash
TALOS_PIN="$(sed -n 's/^talos_version: //p' ansible/group_vars/all/vars.yml)"
KUBERNETES_PIN="$(sed -n 's/^kubernetes_version: //p' ansible/group_vars/all/vars.yml)"
kubectl --context alexandria-talos get nodes \
  -o jsonpath='{range .items[*]}{.metadata.name} {.status.nodeInfo.osImage} {.status.nodeInfo.kubeletVersion}{"\n"}{end}' |
  tee ~/.cache/scratch/switch-to-talos/versions |
  awk -v os="(v$TALOS_PIN)" -v kubelet="v$KUBERNETES_PIN" '
    { print } $2 != "Talos" || $3 != os || $4 != kubelet { other = 1 }
    END { if (NR != 3 || other) print "STOP: the Nodes do not run " os " and " kubelet }'
```

No line says `STOP`. Otherwise the reports do not match what ran: the rebuild
has not passed.

Confirm that OpenTofu has nothing left to do:

```bash
cd tofu
plan_changes after
cd ..
```

This plan may contain only `no-op` entries, so it prints `no changes`. Stop
otherwise. The replacement changed the OpenTofu state, so make and verify a new
recovery bundle (`LIFE-08`). If you used another clean checkout than the
canonical one, substitute its path:

```bash
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
python3 scripts/recovery_bundle.py verify
```

## Expected results

- The Synology snapshot check in `docs/platform/recovery-bundle.md` is recorded
  under `docs/evidence/platform/` and shows snapshots enabled and scheduled with
  `LIFE-08` retention covering ten transaction and twelve monthly versions.
- `recovery_bundle.py verify` exits 0 and reports the newest bundle path and
  file count; `restore` exits 0 and the temporary directory is removed.
  `git status --short` shows no restored file, and the Talos secrets are
  `valid`.
- The replacement plan passed `plan_replacement`: only the Talos VMs, their
  firewall resources and, at most, the Talos image, with no change to
  `module.standalone_vm["db01"]` or `module.standalone_vm["obj01"]`. Each new VM
  was stopped and firewalled before it started.
- The `db01` probes of port 50000 time out on all three Nodes.
- The first `site.yml` run installs the pinned substrate; the second run exits 0
  with `failed=0` and changes nothing on the Nodes.
- `kubectl get nodes` shows exactly `node01`, `node02`, and `node03`, all Ready
  on the pinned Talos and Kubernetes versions.
- The root Application and reconciled platform Applications are Synced and
  Healthy at `clusters/homelab` on `main`; the `platform-dns/private-dns`
  Service has one IPv4 address matching `private_dns_address`, `tailnet_hosts`
  matches current tailnet devices, and split DNS maps `apps.justinhayes.me` to
  that address.
- The operator's browser and CLI sign-in work, and the policy allows the
  operator's ID and refuses user ID `1`.
- The storage restart check passes.
- `PlatformReady` is granted within four hours of `start` (`LIFE-09`).
  `BootstrapReady` is granted with an empty allowlist, and `MouseionReady` too
  where the cluster runs Mouseion, once its Pods have their data and models; the
  four-hour bound includes neither Mouseion's health nor these two. The reports
  are written under `docs/evidence/platform/`.
- The new recovery bundle verifies.
- No Vault passphrase, bundle passphrase, secret value, private key, token,
  live private address in tracked Git, or decrypted bundle content appears in
  output or is left in a temporary directory.

## Hard stops

- A missing or wrong Synology share, missing Synology snapshots or retention not
  covering the ten transaction and twelve monthly bundle versions (`LIFE-08`), a
  bundle that fails `verify`, a wrong passphrase, a damaged or tampered bundle, a
  failed restore, or an existing restore target path. Stop; never delete or
  overwrite the newest good bundle.
- A claim that holds data that cannot be downloaded again; a missing Ansible
  Vault or OpenTofu state file in either `tofu/` or `tofu/external/`; Talos
  secrets that do not give a valid configuration; or a missing requirement in
  `docs/bitwarden/runtime-authority.md`.
- Never run OpenTofu before restoring the newest verified bundle and installing
  its OpenTofu state and variables; on an empty host, follow the
  [build spec](../spec/build-spec.md). Never restore an older bundle after an apply,
  and never plan while Proxmox lists a Node VM that the state does not know.
- A certificate check that does not exit 0, unless step 5 says to skip it. Never
  count certificates by hand, and never replace the VMs of a working cluster
  without an answer.
- Never apply a plan that its check refused or with an address or action that its
  step does not list, above all one that changes `db01` or `obj01`. Never start a
  new VM that the Proxmox check has not passed.
- A `db01` probe that answers. Never configure a Node that the LAN can reach.
- Never run `playbooks/site.yml` without `--limit localhost`.
- Any forbidden legacy datapath resource after the rebuild: Traefik, ServiceLB,
  Flannel, or kube-proxy. This is ambiguous datapath state (`BOOT-07`); replace
  the VMs again rather than editing the live datapath.
- A failed gate, playbook or check that remains after one source-level
  corrective attempt or 60 minutes of diagnosis, whichever comes first
  (`LIFE-05`); restore the prior declaration and follow
  [rollback or rebuild](rollback-or-rebuild.md) rather than improvising. Never
  repair a Node by hand.
- The rebuilt `platform-dns/private-dns` Service is missing or has no single
  IPv4 Tailscale address, or the required tfvars inputs (`desec_token_id`,
  `tailnet_hosts`, `tailnet_operator_login`, `tailnet_shared_access`,
  `private_dns_address`) are missing or invalid. Stop before applying split DNS.
- A failed sign-in in step 9, or a policy answer other than `Yes` for the
  operator and `No` for user ID `1`. Do not rely on GitHub sign-in; see
  [argocd-oauth-app.md](argocd-oauth-app.md).
- A `split-dns` gate failure after apply, or any plan outside
  `tailscale_dns_split_nameservers.apps`. Stop and follow
  [docs/platform/private-dns-split.md](private-dns-split.md).
- Never leave `$RESTORE_DIR` or decrypted bundle files behind, never print
  restored contents, never commit the recovered vault or OpenTofu files, and
  never pass a passphrase on a command line or in an environment variable.
- Never turn the built-in Argo CD administrator on during a rebuild: the
  playbook leaves it off with no `argocd-initial-admin-secret`, and sign-in is
  through GitHub. Recovery uses
  [break-glass access](break-glass-argocd-port-forward.md).

## Rollback or rebuild

- If `verify` or `restore` fails, keep the newest good bundle and follow
  [docs/platform/recovery-bundle.md](recovery-bundle.md); before any apply,
  restore the previous verified bundle.
- If `site.yml` fails before the network or Argo CD stage, correct the reported
  input at the source and run it again; if the failure is after a hard gate,
  restore the prior declaration and choose rollback or a clean rebuild as in
  [rollback or rebuild](rollback-or-rebuild.md).
- If the recreated network is ambiguous or a legacy datapath resource appears,
  replace the VMs again from step 5, in the same checkout (`BOOT-07`,
  `LIFE-06`). Step 5 says when its certificate check may be skipped.
- If Argo CD access is needed while Git, DNS, or sign-in is down, use
  [break-glass access](break-glass-argocd-port-forward.md), then
  [return to Git](return-to-git.md). Do not leave a temporary local login.
- If the cluster is needed but the prior declaration cannot reproduce its
  verdict, preserve the newest good bundle and rebuild again; never destroy the
  bundle as part of recovery.

## Retained evidence

Record under `docs/evidence/platform/` the UTC start and finish times, the
Synology snapshot check result (`LIFE-08`), the repository revision and
component pins, the observed versions of the Nodes (`versions`), the bundle path
and `verify` result, the result of the certificate check or why it was skipped,
the OpenTofu plan lines and apply result, the result of the
`db01` probes, both `site.yml` run summaries, the sanitized private DNS address
comparison and split-DNS verification result, the operator's browser and CLI
sign-in results, both policy answers, the storage restart check, the new bundle
`verify` result, and the `verify_platform.py` report paths with every verdict.
Record any failure and the rollback or rebuild action. Never record bundle
contents, passphrases, Vault values, OpenTofu state, secret values, tokens,
private keys, live private addresses in tracked Git, kubeconfig or `talosconfig`
contents, or raw Secret data.

After the evidence is committed, remove the private working files:

```bash
rm -rf ~/.cache/scratch/switch-to-talos
```
