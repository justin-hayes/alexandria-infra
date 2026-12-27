# Talos trial runbook

This runbook runs the two-VM Talos trial beside the live k3s cluster, proves the
five conditions in ADR 0010 §3, rebuilds the trial from a recovery bundle, and
removes it. It satisfies `LIFE-11`, records a reviewed sanitized report under
`docs/evidence/platform/` per `LIFE-04`, and uses the `LIFE-07` and `LIFE-08`
recovery bundle. The trial stops before the root `Application` and has no Argo
CD, tailnet identity, Bitwarden token, public certificate, or connection to
`db01` or `obj01` other than the firewall probe in step 5.

Run everything from the trusted control machine unless a step names the Proxmox
host, the router, or `db01`. The canonical trusted checkout is
`/home/justin/Code/alexandria-infra`. Never print, record, or commit a secret,
passphrase, token, the `vault_talos_trial_secrets` value, generated machine
configuration, `talosconfig`, or kubeconfig.

## Prerequisites

- The Proxmox host, router, and trusted control machine, with the trial addresses
  `192.168.0.17` (`trial01`, control plane) and `192.168.0.18` (`trial02`,
  worker), the trial pool address `192.168.0.248`, and the trusted control
  machine at `192.168.0.100`. The trial addresses and pool are outside the
  router's DHCP range, have no DHCP reservation or ARP entry, and answer neither
  ping nor ARP before the VMs exist.
- The Proxmox storage named by #239 accepting content type **Import**. At the
  merged commit it is `local`; `local-lvm` holds the trial VM disks and has at
  least 64 GiB free. The OpenTofu API token may download the image to that
  storage and create a VM from it.
- The #239 pre-flight checks recorded on issue #239 with their date and the
  import storage name. The memory check in step 1 is repeated before the first
  start and before every later start of the trial VMs.
- `python3`, `kubectl`, `helm` 3.x, `ansible-playbook` with the collections from
  `ansible/requirements.yml`, OpenTofu 1.13.13, `jq`, `git`, `gpg`, and SSH
  access to `db01` (`192.168.0.15`, user `justin`) as configured in
  `ansible/inventory.yml`. Helm 4 removed `helm list --all`, which the pinned
  `kubernetes.core` 5.1.0 Helm module calls on a fresh release install, so a
  rebuild must use Helm 3.x. `talosctl` 1.15.0 is installed in step 2.
- The Proxmox API environment variables `PROXMOX_VE_ENDPOINT`,
  `PROXMOX_VE_API_TOKEN`, and optional `PROXMOX_VE_INSECURE=true`. Never record
  the token value in a file, issue, log, or report.
- The git-ignored `ansible/group_vars/all/vault.yml` and
  `ansible/group_vars/all/bitwarden-vault.yml` (mode `0600`) in the canonical
  trusted checkout, with the Ansible Vault passphrase available through a
  protected file (`ANSIBLE_VAULT_PASSWORD_FILE`, mode `0600`, outside the
  repository) or an interactive prompt. Never pass the passphrase on a command
  line or in an environment variable.
- The Synology NFS export `192.168.0.189:/volume1/alexandria-recovery` mounted
  at `/srv/alexandria-recovery`, its Synology snapshots enabled, scheduled, and
  recorded for `LIFE-08` as required in
  [docs/platform/recovery-bundle.md](recovery-bundle.md), and the recovery
  bundle passphrase supplied only at a prompt or through `--passphrase-fd`.
- The live admin kubeconfig at `~/.kube/config` with context `k3s-ansible`, used
  only to prove the live cluster stays healthy. Never pass `k3s-ansible` to a
  trial command and never merge the trial kubeconfig into `~/.kube/config`.

## Authoritative inputs

- [docs/adr/0010-move-nodes-to-talos.md](../adr/0010-move-nodes-to-talos.md) §3,
  §5, and §7; [docs/adr/0008-cilium-gateway-and-readiness-command.md](../adr/0008-cilium-gateway-and-readiness-command.md)
  §4; and the platform specification `LIFE-04`, `LIFE-05`, `LIFE-07`, `LIFE-08`,
  `LIFE-11`, `READY-01`, and `WORKLOAD-07` in
  [docs/spec/k3s-platform.md](../spec/k3s-platform.md).
- Committed trial code at the checkout's merged revision:
  - `tofu/trial/main.tf`, `tofu/trial/variables.tf`, and
    `tofu/trial/versions.tofu`: the historical trial root and its own state.
    #251 removed `tofu/trial` from the repository after the 2026-12-27 trial.
    The VM module `tofu/modules/talos-vm` is reused for the switch.
  - `ansible/playbooks/talos-trial.yml`: generates the machine configuration
    with `scripts/talos_config.py`, applies it, bootstraps etcd once, fetches the
    trial kubeconfig, and imports `ansible/playbooks/bootstrap-network.yml` with
    the trial inputs and trial checks.
  - `ansible/playbooks/talos-trial-storage.yml`: applies
    `components/local-path-storage` from `https://github.com/justin-hayes/alexandria-platform.git`
    at commit `0c8ba7661f9a09dab11e89f9587019b19ddf5feb`, proves the 10 GiB and
    5 GiB claims survive restarting `trial02`, and removes the namespace and both
    volumes.
  - `ansible/files/talos/common.yaml`, `ansible/files/talos/controlplane.yaml`,
    and `ansible/files/talos/worker.yaml`: the committed Talos patches.
  - `scripts/talos_config.py`, `scripts/verify_platform.py`,
    `scripts/recovery_bundle.py`, and `scripts/validate_repository.py`.
  - `ansible/group_vars/all/vars.yml`, `ansible/vault.yml.example`, and
    `ansible/playbooks/bootstrap-network.yml`.
- Pins and fixed values:

  | Item | Value |
  | --- | --- |
  | Talos | `1.15.0` |
  | Kubernetes | `1.36.8` |
  | `talosctl` | `1.15.0`, Linux amd64 SHA-256 `609de34d0484df86edd70c75b6718e5de7260f11ca7b55cd68bc629d8fccd8da` |
  | Talos image | `https://factory.talos.dev/image/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/v1.15.0/nocloud-amd64.qcow2`, SHA-256 `20b23aedc2f89b16011c378bcc0fdb3841d588d18a6b5eda933023bc76a38482` |
  | Talos installer image | `factory.talos.dev/nocloud-installer/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba:v1.15.0` |
  | Cilium | `1.20.6` |
  | Gateway API | `v1.6.3` |
  | local-path component | `components/local-path-storage` at `0c8ba7661f9a09dab11e89f9587019b19ddf5feb` |
  | agnhost test image | `registry.k8s.io/e2e-test-images/agnhost:2.53@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85` |
  | Pod / Service CIDRs | `10.42.0.0/16` / `10.43.0.0/16` |
  | Trial LB-IPAM pool | `192.168.0.248` only |
  | Trial addresses | control plane `trial01` `192.168.0.17`; worker `trial02` `192.168.0.18`; 2 cores, 3072 MiB, 32 GiB `scsi0` |
  | Trial configuration directory | `~/.config/alexandria/talos-trial/` (mode `0700`), files mode `0600`: `trial01.yaml`, `trial02.yaml`, `talosconfig`, `kubeconfig` |
  | Trial API and kubeconfig context | `https://192.168.0.17:6443`, context `admin@talos-trial` |

- Trial gates: The ten trial gates are `api-reachable`, `nodes-ready`,
  `gateway-crds`, `coredns-healthy`, `cilium-healthy`, `kube-proxy-replaced`,
  `hubble-relay`, `legacy-datapath-absent`, `cross-node-connectivity`, and the
  trial-only `node-firewall` (the nine #243 gates plus `node-firewall`). The
  `node-firewall` gate joins no verdict. No verdict can be requested for
  `--cluster trial`.
- Recovery bundle: [docs/platform/recovery-bundle.md](recovery-bundle.md)
  covers both Ansible Vault files (including `vault_talos_trial_secrets` in
  `ansible/group_vars/all/vault.yml`), every OpenTofu state and variable file
  from `tofu/` and `tofu/external/`, and the non-secret recovery inputs. Trial
  OpenTofu state in `tofu/trial` is ephemeral and is not part of the recovery
  bundle: `scripts/recovery_bundle.py` keeps `TOFU_ROOTS = ("tofu",
  "tofu/external")`. Destroy the trial with its live state before a rebuild, then
  rebuild from a clean clone with empty trial state.

## Commands

Run every command from the trusted control machine. Run every command that
invokes `scripts/...` from the repository root `/home/justin/Code/alexandria-infra`.
After any command that changes directory, return to the repository root before
the next step. Do not perform any step by hand on a Node.

### 1. Memory check before every start

On the Proxmox host, the router, and the trusted control machine, repeat the
#239 pre-flight check before creating the VMs and before every later start:

```bash
pvesh get /cluster/resources --type vm
pvesh get /nodes/<proxmox-node>/status
pvesm status
ping -c 1 -W 1 192.168.0.17
ping -c 1 -W 1 192.168.0.18
ping -c 1 -W 1 192.168.0.248
```

The check passes only when all of these hold; record the date and values:

- Assigned memory of all running VMs plus the trial's 6 GiB is at most 60 of 62
  GiB, and the host reports at least 8 GiB available.
- `local-lvm` has at least 64 GiB free.
- `192.168.0.17`, `192.168.0.18`, and `192.168.0.248` have no DHCP reservation,
  are outside the router's DHCP range, and answer neither ping nor ARP.
- The storage named in #239 (`local`) accepts content type **Import**, and the
  OpenTofu API token may download the image there and create a VM.

If the memory does not fit, stop: the trial does not start, and #63 goes ahead
on k3s. Repeat this check before the start in step 6.

### 2. Install talosctl, create secrets once, store them in Vault, and make a bundle

Install the pinned `talosctl` after checking its SHA-256:

```bash
curl -fsSLo /tmp/talosctl-linux-amd64 https://github.com/siderolabs/talos/releases/download/v1.15.0/talosctl-linux-amd64
echo "609de34d0484df86edd70c75b6718e5de7260f11ca7b55cd68bc629d8fccd8da  /tmp/talosctl-linux-amd64" | sha256sum -c -
sudo install -m 0755 /tmp/talosctl-linux-amd64 /usr/local/bin/talosctl
talosctl version --client
```

`talosctl version --client` must report `v1.15.0`; `scripts/talos_config.py`
refuses any other version. `talosctl gen secrets` refuses an existing output
path, so put the file in a fresh mode-0700 temporary directory. Create the Trial
secrets once and never regenerate them for a rebuild:

```bash
umask 077
install -d -m 0700 "${HOME}/.cache/scratch"
TALOS_SECRETS_DIR="$(mktemp -d "${HOME}/.cache/scratch/talos-trial-secrets.XXXXXX")"
chmod 700 "$TALOS_SECRETS_DIR"
TALOS_SECRETS_FILE="${TALOS_SECRETS_DIR}/secrets.yaml"
talosctl gen secrets -o "$TALOS_SECRETS_FILE"
chmod 600 "$TALOS_SECRETS_FILE"
```

In the encrypted Vault file, set `vault_talos_trial_secrets` to the exact
contents of `$TALOS_SECRETS_FILE` as a block scalar, without printing the value.
Then delete the plain file:

```bash
export ANSIBLE_VAULT_PASSWORD_FILE=<path-to-protected-vault-passphrase-file>
ansible-vault edit /home/justin/Code/alexandria-infra/ansible/group_vars/all/vault.yml
rm -rf "$TALOS_SECRETS_DIR"
unset TALOS_SECRETS_FILE TALOS_SECRETS_DIR
```

This trial ran on 2026-12-27. #251 removed `tofu/trial` from the repository
after the trial; steps 3, 6, 7's destroy block, and 8 below are retained as
historical 2026-12-27 trial commands. The module, playbooks, patches, readiness
option, and this runbook remain for the switch. Never recreate `tofu/trial` or
run an OpenTofu command in the live root to follow them.

Keep `ansible/group_vars/all/vault.yml` mode `0600` and git-ignored; never commit
or log it. Because the Vault changed, create and verify a new recovery bundle
(`LIFE-08`) from the canonical trusted checkout. Confirm the Synology mount and
its recorded snapshot retention first:

```bash
findmnt -T /srv/alexandria-recovery -o TARGET,SOURCE,FSTYPE
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
cd /home/justin/Code/alexandria-infra
python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
python3 scripts/recovery_bundle.py verify
```

The bundle contains the Ansible Vault file with `vault_talos_trial_secrets`.
It excludes the ephemeral `tofu/trial` state and never contains Bitwarden
runtime values, passphrases, or generated machine configuration.

### 3. Create the VMs and review the plan

Historical 2026-12-27 trial commands. #251 removed `tofu/trial` from the
repository after the trial. Every OpenTofu block below guards the trial root and
uses `set -euo pipefail`, so it stops before any OpenTofu command if the root is
absent and never falls back to the live root.

From the historical trial OpenTofu root, initialize and create a saved plan. The non-no-op
`resource_changes` addresses in practice are
`proxmox_download_file.talos_image`,
`module.talos_vm["trial01"].proxmox_virtual_environment_vm.vm`, and
`module.talos_vm["trial02"].proxmox_virtual_environment_vm.vm`; stop on any
other address.

```bash
set -euo pipefail
test -d /home/justin/Code/alexandria-infra/tofu/trial && cd /home/justin/Code/alexandria-infra/tofu/trial || { echo "tofu/trial is absent; #251 removed it" >&2; exit 1; }
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_API_TOKEN=...
export PROXMOX_VE_INSECURE=true
export TF_VAR_proxmox_endpoint=https://pve:8006/
tofu init
tofu plan -out=trial-plan
tofu show -json trial-plan | jq -r '
  .resource_changes[]?
  | select(.change.actions != ["no-op"])
  | "\(.change.actions | join(",")) \(.address)"'
```

Review the plan before applying it. Stop without applying if any non-no-op
address is not one of those three addresses. Only after that review, apply the
saved plan and return to the repository root:

```bash
set -euo pipefail
test -d /home/justin/Code/alexandria-infra/tofu/trial && cd /home/justin/Code/alexandria-infra/tofu/trial || { echo "tofu/trial is absent; #251 removed it" >&2; exit 1; }
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_API_TOKEN=...
export PROXMOX_VE_INSECURE=true
export TF_VAR_proxmox_endpoint=https://pve:8006/
tofu apply trial-plan
rm -f trial-plan
cd /home/justin/Code/alexandria-infra
```

The trial root has its own state and never touches the live root. Each VM gets
its static address from the Proxmox cloud-init drive; no machine configuration
is placed on that drive.

### 4. Run both playbooks and the ten trial gates

Run the startup playbook twice with the same input, then the storage playbook,
then all ten trial gates. The first run of `talos-trial.yml` generates the
machine configuration from the Vault value, applies it, bootstraps etcd once,
fetches the trial kubeconfig, installs Cilium and Gateway API CRDs, and runs
the trial checks. The second run must report `failed=0`, apply no Talos change,
and not bootstrap again. `talos-trial-storage.yml` must report `failed=0`:

```bash
cd /home/justin/Code/alexandria-infra
ansible-playbook -i ansible/inventory.yml --ask-vault-pass ansible/playbooks/talos-trial.yml
ansible-playbook -i ansible/inventory.yml --ask-vault-pass ansible/playbooks/talos-trial.yml
ansible-playbook -i ansible/inventory.yml --ask-vault-pass ansible/playbooks/talos-trial-storage.yml
```

Neither playbook imports the credentials or Argo CD playbooks and neither
contacts the live Nodes or merges the trial kubeconfig into `~/.kube/config`.
Run the ten trial gates with `--cluster trial`:

```bash
cd /home/justin/Code/alexandria-infra
python3 scripts/verify_platform.py --cluster trial \
  --gate api-reachable --gate nodes-ready --gate gateway-crds \
  --gate coredns-healthy --gate cilium-healthy --gate kube-proxy-replaced \
  --gate hubble-relay --gate legacy-datapath-absent \
  --gate cross-node-connectivity --gate node-firewall \
  --report docs/evidence/platform/
```

The `--report` option writes the sanitized gate report under
`docs/evidence/platform/`. Never use `--verdict` with `--cluster trial`; the
trial stops before the root `Application`. Confirm the live cluster is still
healthy:

```bash
cd /home/justin/Code/alexandria-infra
python3 scripts/verify_platform.py --verdict PlatformReady --context k3s-ansible
```

Record the space images use on each Node (`G24`), summarizing each Node's image
size for the report. `talosctl usage` and `talosctl diskfree` may confirm `/var`
usage:

```bash
cd /home/justin/Code/alexandria-infra
talosctl --talosconfig ~/.config/alexandria/talos-trial/talosconfig --nodes 192.168.0.17 image list
talosctl --talosconfig ~/.config/alexandria/talos-trial/talosconfig --nodes 192.168.0.18 image list
```

### 5. Probe from db01

Run `ansible.builtin.wait_for` on `db01` (`192.168.0.15`) against TCP port
`6443` and TCP port `50000` of both trial Nodes with a five-second limit. Each
command must time out; any answered connection is a failure:

```bash
cd /home/justin/Code/alexandria-infra/ansible
ansible 192.168.0.15 -i inventory.yml -m ansible.builtin.wait_for -a 'host=192.168.0.17 port=6443 timeout=5 state=started'
ansible 192.168.0.15 -i inventory.yml -m ansible.builtin.wait_for -a 'host=192.168.0.17 port=50000 timeout=5 state=started'
ansible 192.168.0.15 -i inventory.yml -m ansible.builtin.wait_for -a 'host=192.168.0.18 port=6443 timeout=5 state=started'
ansible 192.168.0.15 -i inventory.yml -m ansible.builtin.wait_for -a 'host=192.168.0.18 port=50000 timeout=5 state=started'
cd /home/justin/Code/alexandria-infra
```

Each command must fail after five seconds with a timeout waiting for that
address and port. `db01` is contacted only for these firewall probes.

### 6. Stop and start the VMs

Historical 2026-12-27 trial commands. #251 removed `tofu/trial`; each block
guards the removed trial root before OpenTofu and exits if it is absent, so it
never runs in the live root.

Stop the trial VMs when not in use so they use memory only while working on
them:

```bash
set -euo pipefail
test -d /home/justin/Code/alexandria-infra/tofu/trial && cd /home/justin/Code/alexandria-infra/tofu/trial || { echo "tofu/trial is absent; #251 removed it" >&2; exit 1; }
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_API_TOKEN=...
export PROXMOX_VE_INSECURE=true
export TF_VAR_proxmox_endpoint=https://pve:8006/
tofu apply -var='started=false'
cd /home/justin/Code/alexandria-infra
```

Before every start, repeat the memory check in step 1. Only after it passes,
start the VMs again:

```bash
set -euo pipefail
test -d /home/justin/Code/alexandria-infra/tofu/trial && cd /home/justin/Code/alexandria-infra/tofu/trial || { echo "tofu/trial is absent; #251 removed it" >&2; exit 1; }
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_API_TOKEN=...
export PROXMOX_VE_INSECURE=true
export TF_VAR_proxmox_endpoint=https://pve:8006/
tofu apply -var='started=true'
cd /home/justin/Code/alexandria-infra
```

Stopping and starting the VMs keeps their configuration and state. When work
continues on a started cluster, confirm the Nodes and re-run the ten trial gates
from step 4.

### 7. Rebuild from a clean clone with a restored bundle

This is the rebuild for #250. Historical 2026-12-27 trial commands: #251 removed
`tofu/trial`, so the destroy block below guards the trial root and exits if it
is absent, and never runs in the live root. First keep a protected copy of the
original kubeconfig and `talosconfig` outside Git so the rebuilt cluster can be
checked against them; keep this copy under the trial configuration directory so
removal deletes it with the directory. Then destroy both trial VMs with OpenTofu
from the existing historical trial root and state:

```bash
set -euo pipefail
install -d -m 0700 ~/.config/alexandria/talos-trial/original
install -m 0600 ~/.config/alexandria/talos-trial/kubeconfig ~/.config/alexandria/talos-trial/original/kubeconfig
install -m 0600 ~/.config/alexandria/talos-trial/talosconfig ~/.config/alexandria/talos-trial/original/talosconfig
test -d /home/justin/Code/alexandria-infra/tofu/trial && cd /home/justin/Code/alexandria-infra/tofu/trial || { echo "tofu/trial is absent; #251 removed it" >&2; exit 1; }
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_API_TOKEN=...
export PROXMOX_VE_INSECURE=true
export TF_VAR_proxmox_endpoint=https://pve:8006/
tofu destroy
cd /home/justin/Code/alexandria-infra
```

Commit or push any local work first: this replaces
`/home/justin/Code/alexandria-infra` with a clean clone. Create a clean clone at
the canonical path from the merged revision, then restore the newest verified
recovery bundle into a new empty mode `0700` directory and install its
persistent files into the clean clone. Do not install any trial OpenTofu state;
the trial state stays empty:

```bash
cd /home/justin/Code
rm -rf /home/justin/Code/alexandria-infra
git clone https://github.com/justin-hayes/alexandria-infra.git /home/justin/Code/alexandria-infra
cd /home/justin/Code/alexandria-infra
git checkout <merged-commit>
findmnt -T /srv/alexandria-recovery -o TARGET,SOURCE,FSTYPE
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
python3 scripts/recovery_bundle.py verify
RESTORE_DIR="$(mktemp -d "${HOME}/.cache/scratch/alexandria-restore.XXXXXX")"
chmod 700 "$RESTORE_DIR"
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
git check-ignore ansible/group_vars/all/vault.yml ansible/group_vars/all/bitwarden-vault.yml tofu/terraform.tfstate tofu/external/terraform.tfstate
git status --short
```

Now repeat steps 1, 3, and 4 from the clean clone using the restored
`vault_talos_trial_secrets`; do not create new secrets. The plan from the empty
trial state must list only `trial01`, `trial02`, and the image, and the ten
trial gates must pass again. Then prove the old kubeconfig and `talosconfig`
still authenticate to the rebuilt cluster, which works only because the
restored secrets are the original ones:

```bash
kubectl --kubeconfig ~/.config/alexandria/talos-trial/original/kubeconfig --context admin@talos-trial get nodes
talosctl --talosconfig ~/.config/alexandria/talos-trial/original/talosconfig --nodes 192.168.0.17 version
talosctl --talosconfig ~/.config/alexandria/talos-trial/original/talosconfig --nodes 192.168.0.18 version
```

`kubectl get nodes` must list two Ready Nodes (`trial01` and `trial02`), and
`talosctl version` must answer from both Nodes.

### 8. Removal for #251

Historical 2026-12-27 trial removal commands. #251 removed `tofu/trial` from the
repository and its workflow step; the removal steps below are the record of that
completed trial teardown and must not be run in the live root. Remove what only
the trial needed. The block guards the trial root and uses `set -euo pipefail`,
so `tofu destroy` runs only inside the trial root and the state files are
deleted only after it exits 0:

```bash
set -euo pipefail
test -d /home/justin/Code/alexandria-infra/tofu/trial && cd /home/justin/Code/alexandria-infra/tofu/trial || { echo "tofu/trial is absent; #251 removed it" >&2; exit 1; }
export PROXMOX_VE_ENDPOINT=...
export PROXMOX_VE_API_TOKEN=...
export PROXMOX_VE_INSECURE=true
export TF_VAR_proxmox_endpoint=https://pve:8006/
tofu destroy
cd /home/justin/Code/alexandria-infra
rm -f tofu/trial/terraform.tfstate tofu/trial/terraform.tfstate.backup
```

The historical #251 pull request deleted `tofu/trial` and its workflow step from
`.github/workflows/validate.yml` (and its validation references in
`docs/validation/README.md`), waited for the checks, and merged. Keep
`tofu/modules/talos-vm`, `ansible/files/talos/`, the trial playbooks,
`scripts/talos_config.py`, the readiness option, and this runbook for the
switch.

Delete `vault_talos_trial_secrets` from the Ansible Vault without printing the
file, keep its placeholder in `ansible/vault.yml.example`, and delete the trial
configuration directory including the original copy made for #250:

```bash
export ANSIBLE_VAULT_PASSWORD_FILE=<path-to-protected-vault-passphrase-file>
ansible-vault edit /home/justin/Code/alexandria-infra/ansible/group_vars/all/vault.yml
rm -rf ~/.config/alexandria/talos-trial/
```

Because the Vault changed, create and verify a new recovery bundle (`LIFE-08`).
Older bundles still hold the trial secrets until they expire, which is harmless
once the cluster is gone; do not destroy older bundles:

```bash
cd /home/justin/Code/alexandria-infra
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
python3 scripts/recovery_bundle.py verify
```

Confirm no trial VM remains on Proxmox, `192.168.0.17` and `192.168.0.18` do
not answer, and the live cluster is still healthy:

```bash
ping -c 1 -W 1 192.168.0.17
ping -c 1 -W 1 192.168.0.18
cd /home/justin/Code/alexandria-infra
python3 scripts/validate_repository.py all
python3 scripts/verify_platform.py --verdict PlatformReady --context k3s-ansible
```

If a condition had failed, the same removal would have applied once the report
was written and reviewed, and #63 would go ahead on k3s as written.

### 9. When a condition fails

If any condition in ADR 0010 §3 fails, stop. Record in the report which
condition failed and why, write and review the report under
`docs/evidence/platform/`, then perform the removal in step 8 and leave #63 to
go ahead on k3s as written. Do not fix anything by hand on a Node. The `LIFE-05`
limit applies to any diagnosis or corrective attempt: one source-level
corrective attempt or 60 minutes of diagnosis, whichever comes first. A failed
condition ends the trial; trying again, including a source-level corrective
attempt, requires a new decision. If the memory check fails at any start, stop:
the trial does not start and #63 goes ahead on k3s.

## Expected results

- The memory check in step 1 passes before the first start and before every
  start in step 6: assigned memory including the trial's 6 GiB is at most 60 of
  62 GiB, at least 8 GiB is available on the host, `local-lvm` has at least
  64 GiB free, the trial addresses and pool are free, the import storage is
  `local`, and the token can download the image and create a VM.
- `talosctl version --client` reports `v1.15.0` after the SHA-256 check;
  `vault_talos_trial_secrets` is stored in Ansible Vault, the plain secrets file
  is deleted, and a new recovery bundle containing the Vault file is created and
  verified on `/srv/alexandria-recovery`.
- The trial plan lists only `trial01`, `trial02`, and the image; `tofu apply`
  creates `trial01` at `192.168.0.17` and `trial02` at `192.168.0.18`.
- The first `ansible/playbooks/talos-trial.yml` run installs the trial cluster
  and trial network checks; the second exits 0 with `failed=0`, applies no Talos
  change, and does not bootstrap again; `ansible/playbooks/talos-trial-storage.yml`
  exits 0 with `failed=0`, both file checksums match after `trial02` restarts,
  and the namespace and both PersistentVolumes are gone.
- The ten trial gates with `--cluster trial` exit 0: the nine named gates and
  `node-firewall`. No trial verdict is requested. The live cluster still passes
  `python3 scripts/verify_platform.py --verdict PlatformReady --context k3s-ansible`.
  Image space on `trial01` and `trial02` is recorded from `talosctl image list`.
- All four `ansible.builtin.wait_for` probes from `db01` time out after five
  seconds; none answers on `6443` or `50000`.
- `tofu apply -var='started=false'` stops both VMs and frees their memory;
  after the repeated memory check, `-var='started=true'` starts them with the
  same configuration and state.
- The clean-clone rebuild verifies and restores the newest bundle, creates both
  VMs from empty trial state, runs both playbooks and all ten gates, and the old
  kubeconfig lists two Ready Nodes while the old `talosconfig` answers from both
  Nodes. The report for the five conditions is merged under
  `docs/evidence/platform/`.
- Removal leaves no `trial01` or `trial02` VM, `192.168.0.17` and
  `192.168.0.18` do not answer, `tofu/trial` and its workflow step are removed
  and merged, `vault_talos_trial_secrets` and
  `~/.config/alexandria/talos-trial/` (including the #250 copy) are gone, a new
  recovery bundle verifies, and live `PlatformReady` is granted.
- No secret, passphrase, token, Vault value, generated machine configuration,
  `talosconfig`, or kubeconfig content appears in Git, output, or logs.

## Hard stops

- If the memory check fails at any start, `local-lvm` has less than 64 GiB free,
  a trial address or pool is reserved, inside the DHCP range, or answers ping or
  ARP, or the import storage or token permission is missing, stop. The trial
  does not start and #63 goes ahead on k3s.
- A `talosctl` download or version other than `1.15.0`, checksum mismatch, a
  missing or blank `vault_talos_trial_secrets`, or a failed config generation
  stops the trial. Never create a placeholder secret or print the secret value.
- Any plan that changes anything other than `trial01`, `trial02`, and the trial
  image stops before apply. Never run `tofu/trial` against the live root or
  touch the live VMs.
- A missing or wrong Synology mount (`192.168.0.189:/volume1/alexandria-recovery`
  at `/srv/alexandria-recovery`), missing or unrecorded snapshots, a bundle that
  fails `verify`, a wrong passphrase, or failed restore stops; never delete or
  overwrite the newest good bundle, and never put Bitwarden runtime values in
  the bundle.
- Any playbook failure, a second `talos-trial.yml` run that changes Talos or
  bootstraps again, a storage checksum mismatch, a missing cleanup, any failing
  trial gate, or a failing live `PlatformReady` check stops. Never fix a Node by
  hand. If a condition fails, follow step 9: write and review the report,
  perform removal, and leave #63 on k3s as written; any retry needs a new
  decision and is bounded by the `LIFE-05` limit of one source-level corrective
  attempt or 60 minutes of diagnosis, whichever comes first.
- Any `db01` probe that answers `6443` or `50000` stops: condition 4 fails.
- Never request `--verdict` for `--cluster trial`; never pass `k3s-ansible` to
  a trial command; never contact the live Nodes from the trial; never merge the
  trial kubeconfig into `~/.kube/config`.
- Never commit `vault.yml`, `bitwarden-vault.yml`, generated machine
  configuration, `talosconfig`, or a kubeconfig, and never pass a passphrase on
  a command line or in an environment variable. Never leave the plain secrets
  file behind.
- If a condition fails, do not continue the trial or start another attempt
  without a new decision; write and review the report, run removal, and leave
  #63 on k3s as written.

## Rollback or rebuild

- If a playbook or a trial gate fails, stop and never patch a Node by hand. If
  an ADR 0010 §3 condition fails, follow step 9: write and review the report,
  run the removal in step 8, and leave #63 on k3s as written. Any retry needs a
  new decision and stays within the `LIFE-05` limit of one source-level
  corrective attempt or 60 minutes of diagnosis, whichever comes first.
- If the trial VMs need to be recreated from empty, follow step 7 for the
  rebuild from a clean clone with the restored recovery bundle; use it again for
  #250. If a condition fails, follow step 9: write and review the report and
  perform the removal in step 8, then leave #63 on k3s as written.
- If bundle `verify` or `restore` fails, keep the newest good bundle and follow
  [docs/platform/recovery-bundle.md](recovery-bundle.md). Never destroy a bundle
  during recovery.
- If removal fails partway, stop and rerun the failing removal step; keep the
  live k3s cluster untouched and confirm live `PlatformReady` with
  `python3 scripts/verify_platform.py --verdict PlatformReady --context k3s-ansible`.
- Stop the trial VMs when not actively working on them so memory is released;
  repeat the step 1 memory check before any later start.

## Retained evidence

Write the trial report under `docs/evidence/platform/` and have it reviewed
before removal. It must contain the fields below, the individual trial gate
results, and the result and reason for each of the five ADR 0010 §3 conditions.
Never record secrets, Vault values, passphrases, tokens, kubeconfig or
`talosconfig` contents, raw logs, private identifiers, or unreviewed raw API
data. Say trusted control machine, not a private control-machine name.

### Trial report template

- Date: `<UTC start and end, ISO 8601>`
- Duration: `<total elapsed time from step 1 to the last gate>`
- Source revisions: `alexandria-infra <40-character commit>`;
  `alexandria-platform <40-character commit>`
- Component pin Talos: `1.15.0`
- Component pin Kubernetes: `1.36.8`
- Component pin `talosctl`: `1.15.0` (Linux amd64 SHA-256 `609de34d0484df86edd70c75b6718e5de7260f11ca7b55cd68bc629d8fccd8da`)
- Component pin Talos image: `https://factory.talos.dev/image/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/v1.15.0/nocloud-amd64.qcow2`
  (SHA-256 `20b23aedc2f89b16011c378bcc0fdb3841d588d18a6b5eda933023bc76a38482`)
- Component pin Cilium: `1.20.6`
- Component pin Gateway API: `v1.6.3`
- Component pin local-path component: `0c8ba7661f9a09dab11e89f9587019b19ddf5feb`
  (`components/local-path-storage`)
- Component pin agnhost image:
  `registry.k8s.io/e2e-test-images/agnhost:2.53@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85`
- Largest host memory use: `<largest assigned GiB of 62 GiB and smallest available GiB observed, with date and result of each step 1 memory check>`
- Image space on `trial01`: `<summarized image space from talosctl image list, with optional /var usage>`
- Image space on `trial02`: `<summarized image space from talosctl image list, with optional /var usage>`
- Memory check results before each start: `<thresholds and result>`
- Recovery bundle used for rebuild: `<bundle path and verify result>`
- Removal: `<UTC date, Proxmox VM absence result, address silence result, Vault removal, new bundle verify result>`
- Limitations: `<any deviation or live-verification limitation to record>`

**Conditions (ADR 0010 §3)**

| Condition | Result | Reason or evidence |
| --- | --- | --- |
| 1. Both VMs rebuilt from empty using only committed code, declared secrets, and documented commands | PASS or FAIL | `<evidence>` |
| 2. Cilium passes traffic between the two Nodes; cluster DNS answers; a denied connection is refused; a Gateway serves an `HTTPRoute` | PASS or FAIL | `<evidence>` |
| 3. A `local-path` StorageClass binds a 10 GiB and a 5 GiB claim and their data survives a Node restart | PASS or FAIL | `<evidence>` |
| 4. The Node firewall refuses what `ufw` refuses and the Talos API answers only the Nodes and trusted control machine; `db01` probes time out | PASS or FAIL | `<evidence>` |
| 5. A Node is rebuilt with Talos secrets restored from a recovery bundle and the old kubeconfig and `talosconfig` work | PASS or FAIL | `<evidence>` |

**Trial gates**

| Gate | Result | Detail |
| --- | --- | --- |
| api-reachable | PASS or FAIL | `<detail>` |
| nodes-ready | PASS or FAIL | `<detail>` |
| gateway-crds | PASS or FAIL | `<detail>` |
| coredns-healthy | PASS or FAIL | `<detail>` |
| cilium-healthy | PASS or FAIL | `<detail>` |
| kube-proxy-replaced | PASS or FAIL | `<detail>` |
| hubble-relay | PASS or FAIL | `<detail>` |
| legacy-datapath-absent | PASS or FAIL | `<detail>` |
| cross-node-connectivity | PASS or FAIL | `<detail>` |
| node-firewall | PASS or FAIL | `<detail>` |

**Final verdicts and basis**

- Trial result: `<PASS or FAIL, with the failing condition and why if any>`
- #63 basis: `<Talos if all five conditions passed; k3s as written otherwise>`
- Review: `<reviewer and UTC review date before removal>`
- Live cluster: `PlatformReady` `<granted or reason>` on context `k3s-ansible`
