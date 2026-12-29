# Switch the Nodes to Talos

**Finished: do not follow this runbook.** The k3s VMs and the `running_nodes`
variable that it selects them with were removed after the switch
([#284](https://github.com/justin-hayes/alexandria-infra/issues/284)), so there
is no going back to k3s. To replace the cluster, use
[rebuild from empty Nodes](rebuild-from-empty-nodes.md).

This runbook replaces the three k3s Nodes with three Talos Nodes, and says how
to go back. It is followed once, for the planned rebuild on Talos, from start to
finish. It covers `LIFE-04`, `LIFE-05`, `LIFE-08`, and `LIFE-11`, and reflects
ADR 0010 §4: the k3s VMs are stopped, not deleted, and the two sets of VMs never
run together.

The cluster is down from step 3 until the site playbook has run and the catalog
is healthy. Mouseion and the Standalone VMs `db01` (`192.168.0.15`) and `obj01`
(`192.168.0.16`) keep running and are never changed.

## Prerequisites

- The trusted control machine (`192.168.0.100`), with the checkout
  `/home/justin/Code/alexandria-infra`, and a shell on the Proxmox host that
  does not go through the cluster. Use **one terminal** on the control machine
  for the whole runbook: later steps use variables and functions set earlier.
  If it closes, run the Proxmox blocks and define `plan_changes` of step 1
  again.
- The tools of
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md#prerequisites), plus
  `talosctl` 1.15.0, OpenTofu 1.13.13, `jq`, `curl`, `gpg`, `tailscale`, `argocd`,
  and `gh` signed in (`gh auth status`, then `gh auth setup-git`), so that a
  clean clone can push.
- The Proxmox API endpoint and token, the Ansible Vault passphrase, and the
  recovery bundle passphrase. Never put them in a file in the repository, on a
  command line, or in a log.
- A Tailscale API access token and a deSEC administration token, in case split
  DNS or the device list must change (step 7).
- A web browser and the operator's GitHub account.
- The admin kubeconfig `~/.kube/config` with context `k3s-ansible`, and the
  [read-only credential](readonly-credential.md), issued and unexpired.
- `api.github.com` reachable from the control machine, for the
  `repository-scope` gate of `BootstrapReady`.
- `MouseionReady` applies only where the cluster runs Mouseion, and needs a
  control machine that `db01` and `obj01` admit: meet its
  [prerequisites](../validation/README.md#mouseionready-prerequisites) first, or
  stop.
- Time: a free half day, early enough that going back is still possible.

## Authoritative inputs

- [docs/adr/0010-move-nodes-to-talos.md](../adr/0010-move-nodes-to-talos.md) §4.
- The preparation pull request, from the branch `switch/talos-current`. It sets
  `cluster_platform` and the default of `running_nodes` to `talos`.
- `tofu/main.tf`: the k3s VMs are `module.vm[...]`, the Talos VMs are
  `module.talos_vm[...]`. `running_nodes` selects `k3s`, `none` or `talos`.
- `ansible/group_vars/all/vars.yml`, `ansible/inventory.yml`,
  `ansible/playbooks/site.yml`, `ansible/playbooks/storage-restart-check.yml`,
  `scripts/issue-readonly-credential.sh`, `scripts/verify_platform.py`, and
  `scripts/recovery_bundle.py` at the revision in the checkout.
- The newest verified recovery bundle
  ([docs/platform/recovery-bundle.md](recovery-bundle.md)), which holds the
  Talos secrets in Ansible Vault and the OpenTofu state (`LIFE-08`).

How each command gets its kubeconfig context:

| Command | Context |
| --- | --- |
| `kubectl` and `argocd admin` | Named on the command line: `k3s-ansible` before the merge and after going back, `alexandria-talos` in between |
| `site.yml`, `storage-restart-check.yml` | `kube_context_talos` or `kube_context_k3s`, chosen by `cluster_platform` in the checkout |
| `issue-readonly-credential.sh` | The same, as the admin context in `~/.kube/config` |
| `verify_platform.py` | The read-only credential, and for the gates that need the admin context, the one `cluster_platform` chooses |
| `tofu`, `recovery_bundle.py`, `ssh`, `qm` | None |

## Commands

### 1. Preconditions

Nothing changes in this step. If a check fails, do not go on.

Start from a clean, current `main`, which still names k3s:

```bash
cd /home/justin/Code/alexandria-infra
git switch main
git pull --ff-only
git status --short
grep -n '^cluster_platform' ansible/group_vars/all/vars.yml
install -d -m 0700 ~/.cache/scratch/switch-to-talos
```

`git status --short` prints nothing and the platform is `k3s`. Every verdict
that applies must be granted on k3s:

```bash
python3 scripts/verify_platform.py --verdict BootstrapReady
python3 scripts/verify_platform.py --verdict PlatformReady
```

Only where k3s runs Mouseion, and the control machine meets the
[`MouseionReady` prerequisites](../validation/README.md#mouseionready-prerequisites):

```bash
python3 scripts/verify_platform.py --verdict MouseionReady
```

Each ends with `granted`. `withheld` or an exit status other than 0 stops the
switch.

The Talos Nodes run `kubernetes_version`, so k3s must run the same Kubernetes
version now:

```bash
PIN="$(sed -n 's/^kubernetes_version: //p' ansible/group_vars/all/vars.yml)"
kubectl --context k3s-ansible get nodes \
  -o jsonpath='{range .items[*]}{.status.nodeInfo.kubeletVersion}{"\n"}{end}' |
  awk -v pin="v$PIN" '
    { print; sub(/[+]k3s[0-9]+$/, ""); if ($0 != pin) other = 1 }
    END { if (NR != 3 || other) print "STOP: not three Nodes at " pin }'
```

It lists three versions and no `STOP`. Otherwise do not go on.

Make a new recovery bundle, so that it is less than a day old, and verify it
(`LIFE-08`). The mount must show
`192.168.0.189:/volume1/alexandria-recovery`:

```bash
findmnt -T /srv/alexandria-recovery -o TARGET,SOURCE,FSTYPE
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
python3 scripts/recovery_bundle.py verify
```

On the Proxmox host shell, check the VMs, the firewall, memory and storage:

```bash
qm list
qm list | awk '$3 == "running" { sum += $4 } END { print sum " MiB assigned to running VMs" }'
free -g
pvesm status
pve-firewall status
iptables -S PVEFW-FORWARD
```

All of these must hold:

- `talos-node01`, `talos-node02` and `talos-node03` exist and are `stopped`.
  For each of their VM IDs, `qm config <vmid>` shows a `net0` with `firewall=1`
  and a 64 GiB `scsi0`, and no `onboot: 1`.
- `pve-firewall status` reports `enabled/running`.
- `iptables -S PVEFW-FORWARD` lists no rule that drops `INVALID`. The host
  firewall option `nf_conntrack_allow_invalid: 1` removes it. With that rule,
  Proxmox would likely drop traffic from a Pod to another Node's own address,
  because the replies return inside the Cilium tunnel.
- At most 61440 MiB (60 GiB) is assigned to running VMs, and `free -g` shows at
  least 8 GiB `available`. The Talos VMs take exactly the memory the k3s VMs
  give back.
- `pvesm status` shows at least 201326592 KiB (192 GiB) available on
  `local-lvm`, the full size of the three Talos disks. The disks are thin, so
  they take this space only as they fill.

Back on the control machine, in the same checkout, which holds the current
OpenTofu state, give OpenTofu its Proxmox settings:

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

In every plan of this runbook, `changes:` may name only `started` and `on_boot`.
`computed:` names the values that the provider fills in during the apply.
`STOP` marks any other change or action: do not apply such a plan.

```bash
cd tofu
tofu init
plan_changes before
cd ..
```

This plan may contain only `no-op` entries, so it prints `no changes`. Stop
otherwise.

Rehearse the plan of the switch, so that a `STOP` caused by how the Proxmox
provider reports its values shows up before the clock starts. This plan changes
both sets at once and is never applied, so the block deletes its file at once:

```bash
cd tofu
plan_changes rehearsal -var running_nodes=talos
rm -f "$HOME/.cache/scratch/switch-to-talos/rehearsal.plan"
cd ..
```

It prints exactly six lines, each an `update` without `STOP`. These three have
`on_boot=false started=false`:
`module.vm["node01"].proxmox_virtual_environment_vm.vm`,
`module.vm["node02"].proxmox_virtual_environment_vm.vm`,
`module.vm["node03"].proxmox_virtual_environment_vm.vm`. These three have
`on_boot=true started=true`:
`module.talos_vm["node01"].proxmox_virtual_environment_vm.vm`,
`module.talos_vm["node02"].proxmox_virtual_environment_vm.vm`,
`module.talos_vm["node03"].proxmox_virtual_environment_vm.vm`. After any `STOP`,
do not go on: the attributes it names must be understood first, and nothing has
changed yet.

Each new cluster requests the public wildcard certificate
`*.apps.justinhayes.me` again, and Let's Encrypt issues at most five identical
certificates in a week. Count those of the last seven days in the certificate
transparency logs:

```bash
curl -fsS 'https://crt.sh/?q=%2A.apps.justinhayes.me&output=json' |
  jq --arg since "$(date -u -d '7 days ago' +%Y-%m-%dT%H:%M:%S)" '
    [ .[]
      | select(.issuer_name | test("Let.s Encrypt"))
      | select(.not_before >= $since)
      | select((.name_value | split("\n") | unique) == ["*.apps.justinhayes.me"])
    ] | unique_by(.serial_number) | length'
```

It must print 4 or less. At 5 or more the new cluster gets no certificate, so
wait until the oldest is seven days old. If `crt.sh` does not answer, run it
again; do not start without a number.

Bring the preparation pull request up to date with `main`, wait for its checks,
and repeat the context sweep:

```bash
gh pr update-branch switch/talos-current
gh pr checks switch/talos-current --watch
git fetch origin
git grep -n 'context k3s-ansible' origin/switch/talos-current -- docs/platform
```

If `update-branch` reports that the branch is already up to date, go on. If
`gh pr checks` shows no checks yet, run it again. All checks pass. The sweep
may match only this runbook and the two sections "Give local storage back to
k3s" and "Give Metrics Server back to k3s" of
[rollback or rebuild](rollback-or-rebuild.md). Any other match is a command that
would reach the wrong cluster: fix it in the pull request and start step 1
again.

Record the private DNS address and the device list, in a private copy that never
goes into Git:

```bash
install -m 0600 tofu/external/terraform.tfvars ~/.cache/scratch/switch-to-talos/terraform.tfvars.before
kubectl --context k3s-ansible -n platform-dns get service private-dns \
  -o jsonpath='{.status.loadBalancer.ingress[0].ip}{"\n"}'
```

The address printed equals `private_dns_address` in that file.

### 2. Start the clock, merge, and restore into a clean clone

Record the start time, mark the pull request ready, and merge it. This is the
only time it may be merged:

```bash
date -u +%FT%TZ | tee ~/.cache/scratch/switch-to-talos/start
gh pr ready switch/talos-current
gh pr merge switch/talos-current --squash
gh pr view switch/talos-current --json mergeCommit --jq .mergeCommit.oid |
  tee ~/.cache/scratch/switch-to-talos/merge-commit
```

Move the old checkout aside and clone at the canonical path. Never run anything
in the old checkout again: its OpenTofu state is stale from step 3 on. Keep it
until the k3s VMs are deleted.

```bash
cd /home/justin/Code
mv alexandria-infra alexandria-infra.before-switch
chmod 700 alexandria-infra.before-switch
git clone https://github.com/justin-hayes/alexandria-infra.git alexandria-infra
cd /home/justin/Code/alexandria-infra
git log -1 --format=%H
grep -n '^cluster_platform' ansible/group_vars/all/vars.yml
```

The revision is the merge commit and the platform is `talos`. Restore the bundle
from step 1 into the clone:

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

Before any VM stops, check that the restored Talos secrets give a valid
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

It prints `Talos secrets: valid`. After `STOP`, stop no VM: k3s is still
running, so revert the merge with step 3 of [Going back](#going-back).

### 3. Stop the k3s VMs

```bash
cd tofu
tofu init
plan_changes none -var running_nodes=none
```

This plan may contain only these addresses, each as `update`:
`module.vm["node01"].proxmox_virtual_environment_vm.vm`,
`module.vm["node02"].proxmox_virtual_environment_vm.vm`,
`module.vm["node03"].proxmox_virtual_environment_vm.vm`. Stop otherwise, and
above all on any `create`, `delete` or `replace`.

```bash
tofu apply "$HOME/.cache/scratch/switch-to-talos/none.plan"
cd ..
```

On the Proxmox host, `qm list` shows all six Node VMs `stopped`. On the control
machine, clear the three addresses from the ARP cache and confirm that they are
silent:

```bash
for address in 192.168.0.10 192.168.0.11 192.168.0.12; do
  sudo ip neigh flush to "$address"
  if ping -c 3 -W 1 "$address" >/dev/null; then echo "STOP: $address answers"; fi
  if ip neigh show to "$address" | grep lladdr; then echo "STOP: $address has a lladdr"; fi
done
```

No line says `STOP`. An address that answers, or that has a `lladdr`, belongs to
another machine or to a running VM: find it before going on.

### 4. Start the Talos VMs

Apply the committed value, `talos`, with no `-var`:

```bash
cd tofu
plan_changes talos
```

This plan may contain only these addresses, each as `update`:
`module.talos_vm["node01"].proxmox_virtual_environment_vm.vm`,
`module.talos_vm["node02"].proxmox_virtual_environment_vm.vm`,
`module.talos_vm["node03"].proxmox_virtual_environment_vm.vm`. Stop otherwise.

```bash
tofu apply "$HOME/.cache/scratch/switch-to-talos/talos.plan"
cd ..
```

### 5. Probe the firewall from db01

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

**If one answers, stop: the Proxmox firewall does not work.** The switch is over,
with no corrective attempt. Select `none` at once with step 1 of
[Going back](#going-back), then do its other steps to restore k3s. Never
configure a Node that the LAN can reach.

### 6. Configure the Nodes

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
`alexandria-talos` to `~/.kube/config`. That also makes it the current context.
In the second run, both `Apply the machine configuration` tasks and
`Bootstrap etcd on the control plane once` show `skipping` or no change: nothing
changes on the Nodes.

`kubectl logs` and `kubectl top` fail until Argo CD has synced the approver of
the kubelet certificates. That is expected.

### 7. Catalog, credential, addresses, and sign-in

Wait until every Application is Synced and Healthy. The list grows while Argo CD
works through the catalog, so repeat until the last command shows no other
state:

```bash
kubectl --context alexandria-talos -n argocd wait applications --all \
  --for=jsonpath='{.status.health.status}'=Healthy --timeout=20m
kubectl --context alexandria-talos -n argocd wait applications --all \
  --for=jsonpath='{.status.sync.status}'=Synced --timeout=20m
kubectl --context alexandria-talos -n argocd get applications
kubectl --context alexandria-talos top nodes
```

`top nodes` lists `node01`, `node02` and `node03`. Then issue the read-only
credential for the new cluster:

```bash
scripts/issue-readonly-credential.sh
python3 scripts/verify_platform.py --gate readonly-credential
```

Compare the addresses with what is configured:

```bash
grep private_dns_address tofu/external/terraform.tfvars
kubectl --context alexandria-talos -n platform-dns get service private-dns \
  -o jsonpath='{.status.loadBalancer.ingress[0].ip}{"\n"}'
sed -n '/tailnet_hosts/,/}/p' tofu/external/terraform.tfvars
tailscale status
python3 scripts/verify_platform.py --gate split-dns
```

- If the live private DNS address differs, follow
  [Rebuilt cluster or new private DNS address](private-dns-split.md#rebuilt-cluster-or-new-private-dns-address).
- If a device in `tailnet_hosts` has another address in `tailscale status`,
  correct it in `tofu/external/terraform.tfvars` and run steps 1 to 5 of
  [the tailnet policy](tailnet-policy.md). The plan may change only
  `tailscale_acl.tailnet`.

Then prove GitHub sign-in. Sign in at `https://argocd.apps.justinhayes.me` in a
private browser window, and with the CLI as in
[Sign in from the command line](argocd-oauth-app.md#sign-in-from-the-command-line).
Check the live policy:

```bash
argocd admin settings rbac can 1644362 sync applications '*/*' \
  --namespace argocd --context alexandria-talos
argocd admin settings rbac can 1 get applications '*/*' \
  --namespace argocd --context alexandria-talos &&
  echo "STOP: user ID 1 is allowed"
```

The first answers `Yes`. The second answers `No` and exits 1.

### 8. Storage restart check

This restarts `node02` and proves that its `local-path` volumes keep their data:

```bash
cd ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/storage-restart-check.yml -e confirm_restart=node02
cd ..
```

It ends with `failed=0`, after comparing both checksums and removing its
namespace and volumes.

### 9. Verdicts, finish time, and a new bundle

```bash
python3 scripts/verify_platform.py --verdict BootstrapReady --report docs/evidence/platform/
python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/
date -u +%FT%TZ | tee ~/.cache/scratch/switch-to-talos/finish
```

Only where the cluster runs Mouseion, and the control machine meets the
[`MouseionReady` prerequisites](../validation/README.md#mouseionready-prerequisites), once Argo CD reports
Application `mouseion` Synced and Healthy:

```bash
python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
```

Each verdict requested is `granted`. The finish time comes before
`MouseionReady`. The reports name the pinned Talos and Kubernetes
versions, so record what the three Nodes run:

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

No line says `STOP`. Otherwise the reports do not match what ran: the switch has
not passed.

The operator device of the stopped k3s cluster stays in the tailnet beside the
new one. The `tailscale-operator` gate ignores it only while it is offline, and
fails if both are connected. Do not remove it before the k3s VMs are deleted:
the old cluster needs it to connect after going back.

Confirm that OpenTofu has nothing left to do:

```bash
cd tofu
plan_changes after
cd ..
```

This plan may contain only `no-op` entries, so it prints `no changes`. Stop
otherwise. Then make and verify a new recovery bundle (`LIFE-08`):

```bash
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
python3 scripts/recovery_bundle.py verify
```

## Expected results

- Every verdict that applies is granted on k3s before the start and on Talos
  after it.
- Mouseion opens at its tailnet address from a phone during the whole switch, and
  the Healthchecks checks of `db01` and `obj01` stay green.
- No OpenTofu plan of this runbook names anything but the Node VMs, apart from
  the split DNS and tailnet policy changes of step 7.
- The `db01` probes of port 50000 time out on all three Nodes.
- The second site playbook run changes nothing on the Nodes.
- The storage restart check passes and the new recovery bundle verifies.
- The time from `start` to the granted `PlatformReady` is under four hours.
- The k3s VMs remain, stopped.

## Hard stops

- A precondition in step 1 that does not hold: do not start the clock.
- A plan with an address or action that its step does not list: do not apply it.
- An address that still answers after `none`: two machines would claim it.
- A `db01` probe that answers: go back.
- A failed gate, playbook or check after step 3 starts the limit in `LIFE-05`:
  one corrective attempt at the source, through a reviewed pull request and
  `git pull --ff-only`, or 60 minutes of diagnosis, whichever comes first. Then
  [go back](#going-back). Never repair a Node by hand.
- A second set of Node VMs running: never select both, and never start a Node VM
  in the Proxmox interface.
- A bundle that fails `verify`, or a secret, Vault value, token, `talosconfig`,
  kubeconfig or machine configuration in output that would be kept or in Git.

## Rollback or rebuild

### Going back

Go back after a failed hard gate, when one corrective attempt has failed or 60
minutes of diagnosis have passed, whichever comes first (`LIFE-05`). Before the
merge in step 2 there is nothing to undo. Work in the clean clone. The catalog
is not touched.

**1. Stop the Talos VMs.**

```bash
cd /home/justin/Code/alexandria-infra
cd tofu
tofu init
plan_changes back-none -var running_nodes=none
```

A switch or a `none` step that stopped part way can leave VMs of either set
running. This plan may contain only these six addresses, each as `update` and
each only to stop it (`started=false`, `on_boot=false`), or print `no changes`:
`module.vm["node01"].proxmox_virtual_environment_vm.vm`,
`module.vm["node02"].proxmox_virtual_environment_vm.vm`,
`module.vm["node03"].proxmox_virtual_environment_vm.vm`,
`module.talos_vm["node01"].proxmox_virtual_environment_vm.vm`,
`module.talos_vm["node02"].proxmox_virtual_environment_vm.vm`,
`module.talos_vm["node03"].proxmox_virtual_environment_vm.vm`. Stop otherwise.

```bash
tofu apply "$HOME/.cache/scratch/switch-to-talos/back-none.plan"
cd ..
```

On the Proxmox host, `qm list` shows all six Node VMs `stopped`. On the control
machine:

```bash
for address in 192.168.0.10 192.168.0.11 192.168.0.12; do
  sudo ip neigh flush to "$address"
  if ping -c 3 -W 1 "$address" >/dev/null; then echo "STOP: $address answers"; fi
  if ip neigh show to "$address" | grep lladdr; then echo "STOP: $address has a lladdr"; fi
done
```

No line says `STOP`. Do not start the k3s VMs until both checks hold.

**2. Start the k3s VMs.**

```bash
cd tofu
plan_changes back-k3s -var running_nodes=k3s
```

This plan may contain only these addresses, each as `update`:
`module.vm["node01"].proxmox_virtual_environment_vm.vm`,
`module.vm["node02"].proxmox_virtual_environment_vm.vm`,
`module.vm["node03"].proxmox_virtual_environment_vm.vm`. Stop otherwise.

```bash
tofu apply "$HOME/.cache/scratch/switch-to-talos/back-k3s.plan"
cd ..
```

**3. Revert the preparation pull request.** It was squash-merged, so this reverts
one commit. Then set the current context back, because the site playbook on
Talos changed it:

```bash
git pull --ff-only
git switch -c revert-switch-to-talos
git revert --no-edit "$(cat ~/.cache/scratch/switch-to-talos/merge-commit)"
git push -u origin revert-switch-to-talos
gh pr create --base main --title "Go back to k3s" \
  --body "Reverts the change that made Talos current (#63)."
gh pr checks --watch
gh pr merge --squash
git switch main
git pull --ff-only
grep -n '^cluster_platform' ansible/group_vars/all/vars.yml
kubectl config use-context k3s-ansible
```

The platform is `k3s` again. If `gh pr checks` shows no checks yet, run it
again. Now the committed value selects the running VMs:

```bash
cd tofu
plan_changes back-check
cd ..
```

This plan may contain only `no-op` entries, so it prints `no changes`. Stop
otherwise.

**4. Run the site playbook** so that rotated credentials are delivered. The first
command waits for SSH on the Nodes:

```bash
cd ansible
ansible k3s_cluster -i inventory.yml --ask-vault-pass -m ansible.builtin.wait_for_connection -a 'timeout=300'
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit k3s_cluster,localhost --forks=1
cd ..
```

It ends with `failed=0`.

**5. Issue the read-only credential, check split DNS, and request the verdicts.**

```bash
scripts/issue-readonly-credential.sh
grep private_dns_address ~/.cache/scratch/switch-to-talos/terraform.tfvars.before
kubectl --context k3s-ansible -n platform-dns get service private-dns \
  -o jsonpath='{.status.loadBalancer.ingress[0].ip}{"\n"}'
python3 scripts/verify_platform.py --gate split-dns
```

The live address equals the recorded one. If step 7 changed split DNS or the
tailnet policy, or the address differs, put the right values in
`tofu/external/terraform.tfvars` (the recorded copy holds the old ones) and
follow
[Rebuilt cluster or new private DNS address](private-dns-split.md#rebuilt-cluster-or-new-private-dns-address)
in a shell of its own (`bash` first, `exit` after), or
[the tailnet policy](tailnet-policy.md). Then:

```bash
python3 scripts/verify_platform.py --verdict BootstrapReady --report docs/evidence/platform/
python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/
date -u +%FT%TZ | tee ~/.cache/scratch/switch-to-talos/finish
```

Only where the cluster runs Mouseion, and the control machine meets the
[`MouseionReady` prerequisites](../validation/README.md#mouseionready-prerequisites):

```bash
python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
```

Then make and verify a new recovery bundle:

```bash
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
python3 scripts/recovery_bundle.py verify
```

The tailnet devices of the stopped Talos cluster, its operator device among
them, stay too: remove none of them before its VMs are deleted. The
`tailscale-operator` gate ignores that operator device only while it is offline,
and fails if both are connected. If the k3s VMs cannot reproduce their verdicts, follow
[rebuild from empty Nodes](rebuild-from-empty-nodes.md) (`LIFE-06`).

A failed attempt gets a report too, and the planned rebuild stays open.

## Retained evidence

Commit, through a pull request, the reports under `docs/evidence/platform/` and a
dated `docs/evidence/platform/<UTC date>-talos-switch.md` (`LIFE-04`), for a
success and for a failed attempt. It holds: start and finish time and duration,
source revisions of both repositories, component pins, the observed versions of
the Nodes (`versions`), every gate and verdict,
the certificate count, the result of the `db01` probes, the storage restart
check, the sign-in proof, the bundle `verify` result, and after a failure its
reason and the steps taken to go back. Say that it proves recovery, not high
availability.

Never record a token, a passphrase, a tailnet name or address, contents of
`terraform.tfvars`, a kubeconfig, `talosconfig`, machine configuration, or
another person's login.

After the evidence is committed, remove the private working files:

```bash
rm -rf ~/.cache/scratch/switch-to-talos
```
