# Update the Talos Nodes

This runbook applies a Talos or Kubernetes patch release to the three Nodes, and
renews the admin credentials once a year. It covers `LIFE-02`, `LIFE-05`,
`LIFE-10`, `LIFE-11`, and ADR 0010 §7. Security and patch updates are reviewed
monthly: known-exploited or critical fixes apply within seven days, other
security and patch releases within 30 days, and nothing upgrades by itself
(`LIFE-10`).

One update changes either Talos or Kubernetes, never both (`LIFE-02`).

Run everything from the trusted control machine. The canonical trusted checkout
is `/home/justin/Code/alexandria-infra`; every command block starts there.

## Prerequisites

- The three Nodes are Ready, and `BootstrapReady` is granted before you start.
- The tools and Python packages of
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md#prerequisites), and
  `talosctl`.
- `~/.config/alexandria/talos/talosconfig` and the context `alexandria-talos` in
  `~/.kube/config`. The site playbook makes both.
- The Ansible Vault passphrase.
- The [read-only credential](readonly-credential.md), which the readiness command
  uses, and `api.github.com` reachable from the control machine.
- For `PlatformReady`, the git-ignored `tofu/external/terraform.tfvars`.
- `MouseionReady` applies only where the cluster runs Mouseion, and needs a
  control machine that `db01` and `obj01` admit: meet its
  [prerequisites](../validation/README.md#mouseionready-prerequisites) first, or
  stop.

Give OpenTofu its Proxmox settings:

```bash
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_INSECURE=true
```

Read the token with a hidden prompt. Paste this line alone:

```bash
read -rsp 'Proxmox API token: ' PROXMOX_VE_API_TOKEN && export PROXMOX_VE_API_TOKEN; echo
```

## Authoritative inputs

- `ansible/group_vars/all/vars.yml`: `talos_version`, `kubernetes_version` and
  `talos_nodes`.
- `ansible/files/talos/common.yaml` (installer image), `tofu/main.tf` (disk image
  and its SHA-256) and `.github/workflows/validate.yml` (`talosctl` and its
  SHA-256). They change together with `talos_version`.
- The Talos 1.15 documentation:
  [upgrading Talos](https://docs.siderolabs.com/talos/v1.15/configure-your-talos-cluster/lifecycle-management/upgrading-talos),
  [upgrading Kubernetes](https://docs.siderolabs.com/kubernetes-guides/advanced-guides/upgrading-kubernetes),
  and
  [certificate lifetimes](https://docs.siderolabs.com/talos/v1.15/security/cert-management).
- `scripts/verify_platform.py`, `scripts/recovery_bundle.py`,
  `ansible/playbooks/site.yml` and
  `ansible/playbooks/storage-restart-check.yml` at the merged revision.

## Commands

Do the Talos patch or the Kubernetes patch, then
[after either update](#after-either-update).

### Talos patch

1. In the pull request that changes the pin, add both SHA-256 checksums, which
   Renovate cannot update. `talosctl` goes in `.github/workflows/validate.yml`,
   the disk image in `tofu/main.tf`:

   ```bash
   set -o pipefail
   NEW=1.15.x   # the new patch release, without "v"
   curl -fsSL "https://github.com/siderolabs/talos/releases/download/v$NEW/sha256sum.txt" |
     grep ' talosctl-linux-amd64$'
   curl -fsSL "https://factory.talos.dev/image/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/v$NEW/nocloud-amd64.qcow2" |
     sha256sum
   ```

   Some tests repeat the version, among them
   `tofu/nodes.tftest.hcl`, `tests/test_talos_config.py` and the fake
   tools in `tests/test_talos_playbook.py`. List every place with the old version
   and change them in the same pull request:

   ```bash
   git grep -n -F "$(sed -n 's/^talos_version: //p' ansible/group_vars/all/vars.yml)"
   ```

2. Merge once the checks pass. Update the trusted checkout and install the
   matching `talosctl`, checked against the committed SHA-256:

   ```bash
   git switch main && git pull --ff-only
   TALOS_VERSION="$(sed -n 's/^talos_version: //p' ansible/group_vars/all/vars.yml)"
   DOWNLOAD="$(mktemp -d "$HOME/.cache/scratch/talosctl.XXXXXX")"
   curl -fsSLo "$DOWNLOAD/talosctl" \
     "https://github.com/siderolabs/talos/releases/download/v$TALOS_VERSION/talosctl-linux-amd64"
   SHA256="$(sed -n 's/.*echo "\([0-9a-f]\{64\}\)  \$RUNNER_TEMP\/talosctl".*/\1/p' .github/workflows/validate.yml)"
   echo "$SHA256  $DOWNLOAD/talosctl" | sha256sum -c - &&
     sudo install -m 0755 "$DOWNLOAD/talosctl" /usr/local/bin/talosctl
   rm -rf "$DOWNLOAD"
   talosctl version --client
   ```

3. [Upgrade](https://docs.siderolabs.com/talos/v1.15/configure-your-talos-cluster/lifecycle-management/upgrading-talos#talosctl-upgrade)
   one Node at a time with the pinned installer image: the Workers `node02` and
   `node03` first, the Master `node01` last. Run one block, and start the next
   only when its Node is Ready and `BootstrapReady` is granted.

   ```bash
   TALOS_VERSION="$(sed -n 's/^talos_version: //p' ansible/group_vars/all/vars.yml)"
   INSTALLER="factory.talos.dev/nocloud-installer/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba:v$TALOS_VERSION"
   TALOSCONFIG_FILE="$HOME/.config/alexandria/talos/talosconfig"
   ```

   `node02`:

   ```bash
   talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes 192.168.0.11 upgrade --image "$INSTALLER"
   kubectl --context alexandria-talos wait --for=condition=Ready node/node02 --timeout=10m
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

   `node03`:

   ```bash
   talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes 192.168.0.12 upgrade --image "$INSTALLER"
   kubectl --context alexandria-talos wait --for=condition=Ready node/node03 --timeout=10m
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

   `node01`. The Kubernetes API is away while it restarts:

   ```bash
   talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes 192.168.0.10 upgrade --image "$INSTALLER"
   kubectl --context alexandria-talos wait --for=condition=Ready node/node01 --timeout=10m
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

### Kubernetes patch

1. Change `kubernetes_version` in a pull request, with the tests that repeat it
   (`git grep -n -F` with the old version lists them). Merge once the checks
   pass, and update the trusted checkout. Do not run the site playbook yet (see
   [Hard stops](#hard-stops)):

   ```bash
   git switch main && git pull --ff-only
   ```

2. [Upgrade Kubernetes](https://docs.siderolabs.com/kubernetes-guides/advanced-guides/upgrading-kubernetes#automated-kubernetes-upgrade).
   The command is sent to the Master and upgrades every Node, the control plane
   first, because a kubelet must not be newer than the API server, and one
   `BootstrapReady` verdict follows. Read the dry run before the upgrade:

   ```bash
   KUBERNETES_VERSION="$(sed -n 's/^kubernetes_version: //p' ansible/group_vars/all/vars.yml)"
   TALOSCONFIG_FILE="$HOME/.config/alexandria/talos/talosconfig"
   talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes 192.168.0.10 upgrade-k8s --to "$KUBERNETES_VERSION" --dry-run
   ```

   ```bash
   talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes 192.168.0.10 upgrade-k8s --to "$KUBERNETES_VERSION"
   kubectl --context alexandria-talos wait --for=condition=Ready node --all --timeout=10m
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

### After either update

1. Run the site playbook twice:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
   cd ..
   ```

2. Run the storage restart check. It restarts `node02`:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/storage-restart-check.yml -e confirm_restart=node02
   cd ..
   ```

3. Request the verdicts with a report:

   ```bash
   python3 scripts/verify_platform.py --verdict BootstrapReady --report docs/evidence/platform/
   python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/
   kubectl --context alexandria-talos get nodes -o wide
   ```

   Only where the cluster runs Mouseion, and the control machine meets the
   [`MouseionReady` prerequisites](../validation/README.md#mouseionready-prerequisites),
   also request it; otherwise leave it out, or stop if Mouseion must be proven:

   ```bash
   python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
   ```

4. If Ansible Vault or OpenTofu state changed, create and verify a new
   [recovery bundle](recovery-bundle.md) (`LIFE-08`):

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   python3 scripts/recovery_bundle.py create --source-root "$(pwd)"
   python3 scripts/recovery_bundle.py verify
   ```

### Once a year

The client certificates of the admin kubeconfig entry and of `talosconfig`
[expire after a year](https://docs.siderolabs.com/talos/v1.15/security/cert-management).
Read both dates. Neither command prints a key:

```bash
kubectl --kubeconfig "$HOME/.kube/config" --context alexandria-talos config view --minify --raw \
  -o jsonpath='{.users[0].user.client-certificate-data}' | base64 -d | openssl x509 -noout -enddate
talosctl --talosconfig "$HOME/.config/alexandria/talos/talosconfig" config info
```

To renew them before they expire, delete the old ones. The kubeconfig entry is
the context and its user:

```bash
ADMIN_USER="$(kubectl --kubeconfig "$HOME/.kube/config" config view \
  -o jsonpath='{.contexts[?(@.name=="alexandria-talos")].context.user}')"
kubectl --kubeconfig "$HOME/.kube/config" config delete-context alexandria-talos
kubectl --kubeconfig "$HOME/.kube/config" config delete-user "$ADMIN_USER"
rm "$HOME/.config/alexandria/talos/talosconfig"
```

Then run the site playbook, which makes both again for the same cluster, and
read the dates again:

```bash
cd ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
cd ..
```

Every kubelet also has to restart at least once a year to renew its
certificates. Any Talos or Kubernetes update does that.

### Grow the Node disks

This grows the disk of each Node from 64 to 96 GiB and its
`local-path-provisioner` volume from 16 to 48 GiB in place, keeping the existing
volumes and Mouseion's data (ADR 0015 §§1–3). The Nodes are grown one at a time
in the order `node03`, `node02`, `node01`; the next Node starts only after
`BootstrapReady` passes.

1. On the Proxmox host, read the free space on `local-lvm`. Stop below 150 GiB:

   ```bash
   pvesm status --storage local-lvm
   ```

2. Read the partitions of each Node. Stop if anything follows
   `u-local-path-provisioner` in the list:

   ```bash
   TALOSCONFIG_FILE="$HOME/.config/alexandria/talos/talosconfig"
   for address in 192.168.0.12 192.168.0.11 192.168.0.10; do
     echo "$address"
     talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes "$address" get discoveredvolumes
   done
   ```

3. For `node03`, then `node02`, then `node01`, resize its VM, apply the Talos
   configuration, and restart the Node. The next Node starts only after
   `BootstrapReady` passes. Restarting `node02` interrupts Mouseion. Restarting
   `node01` interrupts the Kubernetes API.

   `ansible/playbooks/site.yml --limit localhost` reaches the Nodes through the
   Talos API, and its `talos.yml` loops over `talos_nodes`: it applies the
   generated machine configuration to all three Nodes in one run, and is
   idempotent after the first run. It is run in each Node's block below. The
   one-at-a-time operations are the disk resize, the restart, and the
   `BootstrapReady` gate.

   Before the first plan, make the scratch directory for the plan files:

   ```bash
   install -d -m 0700 "$HOME/.cache/scratch/grow-node-disks"
   ```

   **`node03`:** Plan its VM. Stop unless the plan updates that one VM in place
   and destroys or replaces nothing:

   ```bash
   cd tofu
   tofu plan -target='module.talos_vm["node03"]' \
     -out="$HOME/.cache/scratch/grow-node-disks/node03.plan"
   cd ..
   ```

   Apply the reviewed plan:

   ```bash
   cd tofu
   tofu apply "$HOME/.cache/scratch/grow-node-disks/node03.plan"
   cd ..
   ```

   Apply the Talos configuration:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
   cd ..
   ```

   Restart `node03` and request `BootstrapReady`:

   ```bash
   talosctl --talosconfig "$HOME/.config/alexandria/talos/talosconfig" --nodes 192.168.0.12 reboot --wait
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

   **`node02`:** Plan its VM. Stop unless the plan updates that one VM in place
   and destroys or replaces nothing:

   ```bash
   cd tofu
   tofu plan -target='module.talos_vm["node02"]' \
     -out="$HOME/.cache/scratch/grow-node-disks/node02.plan"
   cd ..
   ```

   Apply the reviewed plan:

   ```bash
   cd tofu
   tofu apply "$HOME/.cache/scratch/grow-node-disks/node02.plan"
   cd ..
   ```

   Apply the Talos configuration:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
   cd ..
   ```

   Restart `node02`, which interrupts Mouseion, and request `BootstrapReady`:

   ```bash
   talosctl --talosconfig "$HOME/.config/alexandria/talos/talosconfig" --nodes 192.168.0.11 reboot --wait
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

   **`node01`:** Plan its VM. Stop unless the plan updates that one VM in place
   and destroys or replaces nothing:

   ```bash
   cd tofu
   tofu plan -target='module.talos_vm["node01"]' \
     -out="$HOME/.cache/scratch/grow-node-disks/node01.plan"
   cd ..
   ```

   Apply the reviewed plan:

   ```bash
   cd tofu
   tofu apply "$HOME/.cache/scratch/grow-node-disks/node01.plan"
   cd ..
   ```

   Apply the Talos configuration:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost
   cd ..
   ```

   Restart `node01`, which interrupts the Kubernetes API, and request
   `BootstrapReady`:

   ```bash
   talosctl --talosconfig "$HOME/.config/alexandria/talos/talosconfig" --nodes 192.168.0.10 reboot --wait
   python3 scripts/verify_platform.py --verdict BootstrapReady
   ```

4. After all three Nodes are grown, create and verify a new
   [recovery bundle](recovery-bundle.md) (`LIFE-08`):

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   python3 scripts/recovery_bundle.py create --source-root "$(pwd)"
   python3 scripts/recovery_bundle.py verify
   ```

**Expected results.** On each Node,
`talosctl get volumestatus u-local-path-provisioner` must be `ready` at
`48 GiB`:

```bash
TALOSCONFIG_FILE="$HOME/.config/alexandria/talos/talosconfig"
for address in 192.168.0.12 192.168.0.11 192.168.0.10; do
  echo "$address"
  talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes "$address" get volumestatus u-local-path-provisioner
done
```

Mouseion's two claims (`mouseion-stanza` and `mouseion-huggingface`) must still
be bound to the same volumes:

```bash
kubectl --context alexandria-talos -n mouseion get persistentvolumeclaims \
  -o custom-columns=NAME:.metadata.name,STATUS:.status.phase,VOLUME:.spec.volumeName
```

Confirm that OpenTofu has nothing left to do. The plan must show no changes:

```bash
cd tofu
tofu plan
cd ..
```

Request the verdicts with dated reports:

```bash
python3 scripts/verify_platform.py --verdict BootstrapReady --report docs/evidence/platform/
python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/
```

Only where the cluster runs Mouseion, and the control machine meets the
[`MouseionReady` prerequisites](../validation/README.md#mouseionready-prerequisites),
also request it; otherwise leave it out, or stop if Mouseion must be proven:

```bash
python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
```

If a Node does not grow, its volume is unchanged and it keeps running at
16 GiB. A disk cannot shrink, so there is no way back to 64 GiB in place. If
a Node does not start, rebuild it with
[Rollback or rebuild](#rollback-or-rebuild); its `local-path` data is lost.

Record under `docs/evidence/platform/` the UTC start and end times, the
repository revision, the order of the Nodes, each plan review and result, the
site playbook summaries, the volume status on each Node, the check of Mouseion's
claims, the recovery bundle `verify` result, the final plan result, the three
verdict report paths, and any failure with the way back taken. Never record
Vault values, kubeconfig or `talosconfig` contents, keys, tokens, or OpenTofu
state.

## Expected results

- `talosctl version --client` names the pinned version.
- After a Talos patch, `kubectl get nodes -o wide` shows all three Nodes Ready
  with the new Talos version. After a Kubernetes patch, it shows all three Ready
  on the new Kubernetes version.
- `BootstrapReady` is granted after each Node of a Talos patch, and after
  `upgrade-k8s`.
- The first site playbook run after an update may rewrite configuration. The
  second changes nothing on the Nodes.
- The storage restart check passes: both files keep their checksums.
- Every verdict that applies is granted, and its report is written under
  `docs/evidence/platform/`.
- After the yearly renewal, both certificates expire about a year from today.

## Hard stops

- After merging a new Kubernetes pin, do not run `ansible/playbooks/site.yml`
  until `talosctl upgrade-k8s` has finished. The generated configuration would
  change every Node at once.
- Never upgrade two Nodes in one command, and never start the next Node while
  one is not Ready or, except when going back, `BootstrapReady` is not granted.
- Never change Talos and Kubernetes in one update.
- A new minor version of Talos or Kubernetes is not a patch update. It needs a
  new trial first (ADR 0010 §7).
- A SHA-256 that does not match. Do not install or merge it.
- An `upgrade-k8s` dry run that names another target version, or that would add
  kube-proxy or Flannel.
- A hard gate that still fails after one source-level corrective attempt or 60
  minutes of diagnosis, whichever comes first (`LIFE-05`). Go back.

## Rollback or rebuild

Going back is bounded by `LIFE-05`. Revert the pin in a pull request, merge it,
and update the trusted checkout.

- **Talos:** install the previous `talosctl` as in step 2 of the
  [Talos patch](#talos-patch) and set the variables of step 3. Then run the
  first two lines of the step 3 block of each upgraded Node, one at a time,
  which install the previous image. A Node still on the new image may block the
  gates, so only when every upgraded Node is back, request `BootstrapReady`.
- **Kubernetes:** run step 2 of the [Kubernetes patch](#kubernetes-patch) again,
  which upgrades to the previous version. The hard stop on the site playbook
  applies until it has finished. If the upgrade path is refused, rebuild with
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md#commands).

Then run [after either update](#after-either-update) and restore the previous
verdicts.

A Node whose new Talos image fails to boot returns to the previous one by
itself. If a Node does not return, rebuild it: replace its VM with OpenTofu. Its
`local-path` data is lost. Give OpenTofu the Proxmox settings and hidden token
prompt from [Prerequisites](#prerequisites).

Then replace the VM as in
[step 5 of the rebuild runbook](rebuild-from-empty-nodes.md#5-replace-the-three-talos-vms),
from the definition of `plan_changes` on. In place of its `NODES` block, name the
one Node, here the Worker `node02`, and set `NODES=node02` on the Proxmox host
too. The target keeps `stopped_nodes` off the other Nodes:

```bash
NODES=node02
TARGET=(-target='module.talos_vm["node02"]')
```

Then run the site playbook, which configures the empty VM:

```bash
(cd ansible && ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit localhost)
```

The Master holds the only copy of etcd. If `node01` does not return, the cluster
is rebuilt: follow [rebuild from empty Nodes](rebuild-from-empty-nodes.md#commands)
(`LIFE-06`).

## Retained evidence

Record under `docs/evidence/platform/` the UTC start and end times, the old and
new version, the repository revision, the order of the Nodes, the live versions
from `kubectl get nodes -o wide`, both site playbook summaries, the storage
restart check result, the three verdict report paths, the recovery bundle
`verify` result if one was made, and any failure with the way back taken. For
the yearly renewal, record the two new expiry dates. Never record Vault values,
kubeconfig or `talosconfig` contents, keys, tokens, or OpenTofu state.
