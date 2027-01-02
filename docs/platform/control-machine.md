# The Control machine

This runbook builds `control01` as the **Control machine** and rebuilds it after
a loss. It covers `ACCESS-10`, `ACCESS-11`, and `LIFE-11`, and ADR 0020 §1, §3,
§5, and §7. The Control machine holds the authority to build and recover the
homelab; it has no other job.

Run every command that names `scripts/...` from the root of the canonical
checkout, `/home/justin/Code/alexandria-infra`. The build and rebuild are
operator live steps: a coding agent prepares this runbook and the code, but the
operator runs these commands.

## Prerequisites

- Proxmox access: the Proxmox API token with the permissions in the
  [build spec](../spec/build-spec.md), and operator access to Proxmox by hand.
  Give OpenTofu `PROXMOX_VE_ENDPOINT`, `PROXMOX_VE_INSECURE=true`, and
  `PROXMOX_VE_API_TOKEN` read with a hidden prompt; never put the token on
  disk, in argv, or in shell history.
- The operator's own device SSH key, seeded into `control01` as
  `control_ssh_public_key` in `tofu/terraform.tfvars`. OpenTofu creates the VM
  from `module.standalone_vm["control01"]` in `tofu/main.tf` at
  `192.168.0.17`.
- A console password for `justin`, kept in the password manager, and access to
  the Tailscale admin console and a device on the tailnet.
- The Ansible Vault passphrase and the recovery bundle passphrase, kept by the
  operator and entered at prompts. Never store the Vault or bundle passphrase
  on disk.
- A clean checkout of `main` at `/home/justin/Code/alexandria-infra`.
  `control01` applies only a clean checkout of `main` (ADR 0020 §5). This
  change must merge to `main` before the live procedure runs; never apply a
  draft or feature branch from the new Control machine.
- The Synology recovery share export `192.168.0.189:/volume1/alexandria-recovery`
  mounted at `/srv/alexandria-recovery` with filesystem type `nfs` or `nfs4`,
  with its snapshot requirement for `LIFE-08` checked as in
  [recovery bundle](recovery-bundle.md), writable for this build or rebuild.
  Before writing or restoring any bundle, confirm the exact mountpoint with
  `findmnt --mountpoint /srv/alexandria-recovery --noheadings --output SOURCE,FSTYPE`;
  stop if the source, type, or mountpoint differs.
- The operator's own trusted device (or the Proxmox and DSM consoles) to
  authorize the new SSH public key in Build step 5; never authorize it from the
  old applying machine after the handover bundle.
- An `ssh-agent`, and trusted host keys for the Proxmox host, `db01`, `obj01`,
  and `control01` in the operator account's `~/.ssh/known_hosts`, verified out
  of band. The boundary command reads that file with `-F /dev/null`,
  `BatchMode=yes`, and `StrictHostKeyChecking=yes`; a missing or wrong host key
  exits 2. Establish each host key from a fingerprint verified on the
  Proxmox/DSM console or an existing trusted record before accepting it.
- Access to `db01` (`192.168.0.15`), `obj01` (`192.168.0.16`), and the Proxmox
  host as an administrator.
- For rebuild, DSM administrator access to admit and later remove
  `192.168.0.18` on the `alexandria-recovery` export, and a `ping` client.
- The [read-only credential](readonly-credential.md) runbook for Build step 7,
  and the [build spec](../spec/build-spec.md) for Proxmox API token
  permissions and producing the Proxmox API token.

## Authoritative inputs

- ADR 0020 §1, §3, §5, and §7, and
  [docs/spec/k3s-platform.md](../spec/k3s-platform.md) requirements `ACCESS-10`,
  `ACCESS-11`, and `LIFE-11`.
- `tofu/main.tf` and `tofu/variables.tf`: `module.standalone_vm["control01"]`,
  its address `192.168.0.17`, deletion protection, and the
  `control_ssh_public_key` seed.
- `ansible/playbooks/control-machine.yml` and `ansible/group_vars/control.yml`:
  the tool install, permanent Ansible environment, tailnet check, firewall,
  SSH hardening, and automatic security updates.
- `ansible/playbooks/talos.yml`: the commands mirrored for `talosconfig` and
  admin kubeconfig generation.
- `scripts/talos_config.py`, `scripts/recovery_bundle.py`,
  `scripts/issue-readonly-credential.sh`, `scripts/verify_platform.py`, and
  `scripts/verify_boundary.py`.
- `tofu/terraform.tfvars` (git-ignored): `control_ssh_public_key` for
  `control01`; never commit or print it.
- `docs/platform/recovery-bundle.md` and
  `docs/platform/readonly-credential.md`.
- For rebuild, the Proxmox Template `9000 debian-13-cloud` and the DSM
  `alexandria-recovery` shared folder export.
- For the boundary command, [docs/validation/README.md](../validation/README.md#boundary-command)
  and the trusted `~/.ssh/known_hosts` entries above.

## Commands

The Build steps below create or rebuild `control01`. Keep one operator session
open until the second session works. Run `scripts/...` commands from
`/home/justin/Code/alexandria-infra`.

### Build

#### 1. Create the VM, admit it, and log in

Before the Control machine uses the playbook or the recovery bundle, the
handover admits it and creates the VM. The last changes made from the machine
that owns OpenTofu state today create `control01` from the declared
configuration as in the [build spec](../spec/build-spec.md), seeded with the
operator-device public key (`control_ssh_public_key`). `192.168.0.17` is added
beside existing admissions to the Talos ingress rules, the Proxmox firewall
rules for the Nodes, and the DSM `alexandria-recovery` recovery-share export;
nothing is removed. The apply uses `PROXMOX_VE_ENDPOINT`,
`PROXMOX_VE_INSECURE=true`, and a hidden-prompt `PROXMOX_VE_API_TOKEN`, never on
disk, in argv, or in shell history. Make and verify a new recovery bundle on
that applying machine after the create and admission applies. From that bundle
on, `control01` owns the state and no OpenTofu or Ansible state is applied from
the applying machine. The way back is a new bundle made on `control01` and
restored on the machine that still holds old access; never restore the older
handover bundle after `control01` has changed state. Log in over the LAN with
the key from the operator's own device:

```bash
ssh justin@192.168.0.17
```

#### 2. Set a console password

```bash
sudo passwd justin
```

Store the console password in the password manager, not on disk. SSH never
accepts a password; this console password is the way back when tailnet access
fails (ADR 0020 §3).

#### 3. Install prerequisites, clone, and run the playbook

Install `git` and Ansible's prerequisites, clone `main` over HTTPS to
`/home/justin/Code/alexandria-infra`, verify the checkout is clean `main` at a
commit that includes this spec, and run the playbook with a temporary virtual
environment. The temporary environment is separate from the permanent
`~/.local/share/alexandria-ansible` environment the playbook creates.

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip
mkdir -p /home/justin/Code
git clone --branch main https://github.com/justin-hayes/alexandria-infra.git \
  /home/justin/Code/alexandria-infra
cd /home/justin/Code/alexandria-infra
git fetch origin main
git switch main
git merge --ff-only origin/main
if [ "$(git rev-parse --abbrev-ref HEAD)" != main ] ||
   [ -n "$(git status --porcelain)" ] ||
   ! git merge-base --is-ancestor origin/main HEAD; then
  echo "STOP: checkout is not clean main including this spec"
  exit 1
fi
git ls-files --error-unmatch ansible/playbooks/control-machine.yml >/dev/null
git log -1 --format='%H %s'
python3 -m venv ~/.cache/scratch/control-machine-ansible
~/.cache/scratch/control-machine-ansible/bin/pip install \
  ansible-core==2.19.2 kubernetes==32.0.1
cd /home/justin/Code/alexandria-infra/ansible
~/.cache/scratch/control-machine-ansible/bin/ansible-galaxy collection install \
  --no-deps -r requirements.yml \
  -p ~/.cache/scratch/control-machine-ansible/collections
export ANSIBLE_COLLECTIONS_PATH="$HOME/.cache/scratch/control-machine-ansible/collections:/usr/share/ansible/collections"
~/.cache/scratch/control-machine-ansible/bin/ansible-playbook \
  -i inventory.yml playbooks/control-machine.yml
cd /home/justin/Code/alexandria-infra
```

The checkout must be on branch `main`, `git status --porcelain` must print
nothing, and HEAD must be the merged `main` commit that includes this spec
(`ansible/playbooks/control-machine.yml` tracked). This change must merge to
`main` before the live procedure runs; do not apply a draft or feature branch
from the new Control machine.

The run stops at the tailnet check with `Tailscale is not running ... Join the
tailnet and run this playbook again. The firewall has not been changed.` The
LAN session stays open and the firewall is unchanged. If it fails earlier,
correct the reported package or tool and run it again.

#### 4. Join the tailnet and prove the session through it

```bash
sudo tailscale up
```

Approve `control01` as a device under the existing tailnet policy in the
Tailscale admin console. Do not edit OpenTofu-managed tailnet tags, groups,
grants, route approval, or split DNS; policy changes require a separately
reviewed change (#406) and must not alter the external plan. Then open a second
session through the tailnet (using its tailnet address; never record the
address in Git) and prove it reaches `control01`:

```bash
ssh justin@<control01-tailnet-address>
hostname
```

From that second session, run the playbook again with the same temporary
environment:

```bash
export ANSIBLE_COLLECTIONS_PATH="$HOME/.cache/scratch/control-machine-ansible/collections:/usr/share/ansible/collections"
cd /home/justin/Code/alexandria-infra/ansible
~/.cache/scratch/control-machine-ansible/bin/ansible-playbook \
  -i inventory.yml playbooks/control-machine.yml
cd /home/justin/Code/alexandria-infra
```

The second run must come from that tailnet SSH session. The playbook refuses to
close the LAN unless the tailscale daemon is running and the invocation reached
the machine over the tailnet (`SSH_CONNECTION` peer matches a local tailscale
address); otherwise it prints `Refusing to close the LAN: this playbook must be
run from an SSH session that reached this machine over the tailnet ... The
firewall has not been changed.` and stops. This run ends with `failed=0`,
removes stale UFW rules, sets default deny incoming and allow outgoing, admits
only TCP 22 on `tailscale0`, disables Tailscale's own netfilter rules with
`tailscale set --netfilter-mode=off`, installs SSH key-only configuration, and
closes LAN SSH. Run it once more and confirm `changed=0` before relying on it.
Close the first session only when the second works: after the playbook finishes
and a fresh command in the second session still answers. If the second session
does not work, leave the first LAN session open and stop.

#### 5. Create and authorize the new SSH key

Create a new passphrase-protected SSH key on `control01` at
`~/.ssh/id_ed25519`:

```bash
install -d -m 0700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -C "control01"
```

Enter a passphrase from the password manager at the prompt. Never pass the
passphrase with `-N`, on a command line, in an environment variable, or on
disk; never print or copy the private key. Copy only
`~/.ssh/id_ed25519.pub` to the operator's own trusted device. Authorize it from
that trusted device or from the Proxmox and DSM consoles (before or after as
applicable), never from the old applying machine after the handover bundle.
Authorize the public key for `root` on the Proxmox host and for `justin` on
`db01` (`192.168.0.15`) and `obj01` (`192.168.0.16`):

```bash
# On the operator's own trusted device, with the public key copied as
# control01-id_ed25519.pub (or enter the same line from the Proxmox/DSM console):
ssh root@<proxmox-host> 'cat >> /root/.ssh/authorized_keys' < control01-id_ed25519.pub
ssh justin@192.168.0.15 'cat >> ~/.ssh/authorized_keys' < control01-id_ed25519.pub
ssh justin@192.168.0.16 'cat >> ~/.ssh/authorized_keys' < control01-id_ed25519.pub
```

Load the passphrase-protected key into `ssh-agent` on `control01` and confirm
non-interactive access works; enter the passphrase at the prompt only:

```bash
eval "$(ssh-agent -s)"
ssh-add ~/.ssh/id_ed25519
ssh-add -L
```

Derive the public key from the private key when it is missing (for example
after recovery) with `ssh-keygen -y -f ~/.ssh/id_ed25519 >
~/.ssh/id_ed25519.pub` or `ssh-add -L`, and never print the private key.
Establish trusted host keys in `~/.ssh/known_hosts` for the Proxmox host,
`db01`, `obj01`, and `control01` from fingerprints verified out of band (the
Proxmox/DSM console or an existing trusted record) before running the boundary
command. The boundary command uses `-F /dev/null`, `BatchMode=yes`, and
`StrictHostKeyChecking=yes`, so an unverified or missing host key exits 2.

Store the passphrase-protected private key encrypted in the Ansible Vault under
`vault_control_ssh_private_key`, which the recovery bundle backs up, in step 6
after the Vault is restored. Then create and verify a new recovery bundle after
that Vault update. Never store the private key in plaintext or the passphrase
on disk, and never commit either. On a rebuild, recover the key from the
restored Vault and bundle instead of recreating this step.

#### 6. Restore the newest recovery bundle

Confirm the exact NFS export mount, select one bundle path, verify that same
bundle, and restore that same bundle; stop if any command fails, before
installing files or cleaning up. Install its files at their paths with mode
`0600`, and remove the temporary restore directory only after the installs
succeed. On a whole-host loss, set `WHOLE_HOST_LOST=1` before this block so the
old `tofu/` state is left out:

```bash
cd /home/justin/Code/alexandria-infra
(
  set -euo pipefail
  mount_info="$(findmnt --mountpoint /srv/alexandria-recovery --noheadings --output SOURCE,FSTYPE)" || {
    echo "STOP: cannot read the recovery mount"
    exit 1
  }
  read -r mount_source mount_fstype mount_extra <<<"$mount_info"
  if [ -n "${mount_extra:-}" ] ||
     [ "$mount_source" != "192.168.0.189:/volume1/alexandria-recovery" ] ||
     { [ "$mount_fstype" != "nfs" ] && [ "$mount_fstype" != "nfs4" ]; }; then
    echo "STOP: /srv/alexandria-recovery is not the expected NFS export"
    exit 1
  fi
  export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
  bundle="$(find "$RECOVERY_BUNDLE_DIR" -maxdepth 1 -type f \
    -name 'alexandria-recovery-20*.tar.gz.gpg' -printf '%f\n' |
    LC_ALL=C sort | tail -n 1)"
  if [ -z "$bundle" ]; then
    bundle="$(find "$RECOVERY_BUNDLE_DIR" -maxdepth 1 -type f \
      -name 'alexandria-recovery-monthly-*.tar.gz.gpg' -printf '%f\n' |
      LC_ALL=C sort | tail -n 1)"
  fi
  [ -n "$bundle" ] || { echo "STOP: no recovery bundle found"; exit 1; }
  BUNDLE="$RECOVERY_BUNDLE_DIR/$bundle"
  python3 scripts/recovery_bundle.py verify --bundle "$BUNDLE"
  install -d -m 0700 "$HOME/.cache/scratch"
  RESTORE_DIR="$(mktemp -d "$HOME/.cache/scratch/alexandria-restore.XXXXXX")"
  python3 scripts/recovery_bundle.py restore --to "$RESTORE_DIR" --bundle "$BUNDLE"
  install -d -m 0700 ansible/group_vars/all tofu tofu/external
  install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/vault.yml" \
    ansible/group_vars/all/vault.yml
  install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/bitwarden-vault.yml" \
    ansible/group_vars/all/bitwarden-vault.yml
  if [ "${WHOLE_HOST_LOST:-0}" = 1 ]; then
    find "$RESTORE_DIR/tofu" -maxdepth 1 -type f -name '*.tfvars' \
      -exec install -m 0600 {} tofu/ \;
  else
    find "$RESTORE_DIR/tofu" -maxdepth 1 -type f \
      \( -name '*.tfstate' -o -name '*.tfstate.backup' -o -name '*.tfvars' \) \
      -exec install -m 0600 {} tofu/ \;
  fi
  find "$RESTORE_DIR/tofu/external" -maxdepth 1 -type f \
    \( -name '*.tfstate' -o -name '*.tfstate.backup' -o -name '*.tfvars' \) \
    -exec install -m 0600 {} tofu/external/ \;
  rm -rf "$RESTORE_DIR"
  git status --short
)
```

On a first build, after restoring the Vault, store the step 5
passphrase-protected private key encrypted in
`ansible/group_vars/all/vault.yml` under `vault_control_ssh_private_key: |` as
the full key block (for example with `ansible-vault edit
ansible/group_vars/all/vault.yml`) without printing it, and create and verify a
new recovery bundle immediately (`LIFE-08`). Confirm the exact mount again,
stop if `create` fails before verifying, and verify the new bundle path only
after `create` succeeds:

```bash
cd /home/justin/Code/alexandria-infra
(
  set -euo pipefail
  mount_info="$(findmnt --mountpoint /srv/alexandria-recovery --noheadings --output SOURCE,FSTYPE)" || {
    echo "STOP: cannot read the recovery mount"
    exit 1
  }
  read -r mount_source mount_fstype mount_extra <<<"$mount_info"
  if [ -n "${mount_extra:-}" ] ||
     [ "$mount_source" != "192.168.0.189:/volume1/alexandria-recovery" ] ||
     { [ "$mount_fstype" != "nfs" ] && [ "$mount_fstype" != "nfs4" ]; }; then
    echo "STOP: /srv/alexandria-recovery is not the expected NFS export"
    exit 1
  fi
  export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
  created="$(python3 scripts/recovery_bundle.py create \
    --source-root /home/justin/Code/alexandria-infra)"
  printf '%s\n' "$created"
  new_bundle="$(printf '%s\n' "$created" | sed -n 's/^Created: //p')"
  [ -n "$new_bundle" ] && [ -f "$new_bundle" ] || {
    echo "STOP: create did not report a new bundle"
    exit 1
  }
  python3 scripts/recovery_bundle.py verify --bundle "$new_bundle"
)
```

On a rebuild the newest bundle already holds the key; recover the private key
from the restored Vault to `~/.ssh/id_ed25519` (mode `0600`, still protected by
its passphrase) without printing it, derive its public key, and load it into
`ssh-agent`; do not recreate step 5:

```bash
cd /home/justin/Code/alexandria-infra
(
  set -euo pipefail
  umask 077
  install -d -m 0700 ~/.ssh
  ansible-vault view --ask-vault-pass ansible/group_vars/all/vault.yml |
    python3 -c 'import sys, yaml
sys.stdout.write(yaml.safe_load(sys.stdin)["vault_control_ssh_private_key"])' \
      > ~/.ssh/id_ed25519
  chmod 600 ~/.ssh/id_ed25519
)
eval "$(ssh-agent -s)"
ssh-add ~/.ssh/id_ed25519
ssh-keygen -y -f ~/.ssh/id_ed25519 > ~/.ssh/id_ed25519.pub
chmod 600 ~/.ssh/id_ed25519.pub
ssh-add -L
```

#### 7. Generate Talos credentials and issue the read-only credential

This step requires the cluster to exist. On a whole-host loss the cluster is
created by the [build spec](../spec/build-spec.md); skip this step during
Rebuild after a loss until the build spec has created the cluster, then return
here on `control01`.

From the restored Vault's Talos secrets, generate `talosconfig` and the admin
kubeconfig on `control01`, mirroring `ansible/playbooks/talos.yml`, with mode
`0600` and no secret output. Then issue the read-only cluster credential with
`scripts/issue-readonly-credential.sh`; do not run `site.yml` against the Nodes
from this runbook.

`scripts/verify_platform.py` needs the Python package `kubernetes`, which the
playbook installs only in `~/.local/share/alexandria-ansible`. Put that
environment first on `PATH` in every session that runs the readiness command:

```bash
cd /home/justin/Code/alexandria-infra
export PATH="$HOME/.local/share/alexandria-ansible/bin:$PATH"
install -d -m 0700 "$HOME/.config/alexandria/talos" "$HOME/.kube"
(
  set -euo pipefail
  ansible-vault view --ask-vault-pass ansible/group_vars/all/vault.yml |
    python3 -c 'import sys, yaml
sys.stdout.write(yaml.safe_load(sys.stdin)["vault_talos_secrets"])' |
    python3 scripts/talos_config.py --output "$HOME/.config/alexandria/talos" >/dev/null
)
[ -f "$HOME/.kube/config" ] || printf 'apiVersion: v1\nkind: Config\nclusters: []\ncontexts: []\nusers: []\n' > "$HOME/.kube/config"
chmod 600 "$HOME/.kube/config"
talosctl --talosconfig "$HOME/.config/alexandria/talos/talosconfig" \
  --nodes 192.168.0.10 kubeconfig "$HOME/.kube/config" \
  --merge --force --force-context-name alexandria-talos >/dev/null
chmod 600 "$HOME/.kube/config"
scripts/issue-readonly-credential.sh
python3 scripts/verify_platform.py --gate readonly-credential
python3 scripts/verify_boundary.py --machine control01 --proxmox-host <proxmox-host>
```

Follow [readonly-credential.md](readonly-credential.md) for the credential and
its expiry. The admin kubeconfig and `talosconfig` are mode `0600`; never print
their contents. The boundary command needs the trusted `~/.ssh/known_hosts`
entries from Build step 5; it exits 0 only when every required path works and
exits 2 on an evaluation error such as a missing or wrong host key. Never print
or record the Proxmox host value.

### Rebuild after a loss

`control01` has no backup; the recovery bundle is the only backup of the data it
restores (ADR 0020 §7). Rebuild it through a temporary VM, then build the final
`control01` normally, recovering the SSH key from the restored bundle. On an
ordinary loss the cluster still exists: run Build step 7 after step 6. After the
loss of the whole host (all its VMs), the cluster does not exist: this runbook
stops after the final `control01` owns the restored state and is reachable
(through Build steps 2, 3, 4, and 6, skipping step 7) and hands off to the
[build spec](../spec/build-spec.md) before any live kubeconfig generation or
read-only credential issuance. Do not run Build step 7 until the build spec has
created the cluster; after the build spec has created the cluster, return to
Build step 7 on `control01`. When the new Proxmox host, `db01`, and `obj01`
exist after a whole-host loss, authorize the recovered public key
`~/.ssh/id_ed25519.pub` from the operator's own trusted device or the
Proxmox/DSM console for `root` on the new Proxmox host and `justin` on the new
`db01` and `obj01`; never authorize it from the old applying machine after the
handover bundle. This is the live authorization from Build step 5 without
creating a new key.

1. Check that `192.168.0.18` does not answer ping and is outside the router's
   DHCP range, as for `192.168.0.17`, before creating the temporary VM:

   ```bash
   if ping -c 1 -W 1 192.168.0.18 >/dev/null 2>&1; then
     echo "STOP: 192.168.0.18 answers ping"
   else
     echo "192.168.0.18 does not answer ping"
   fi
   ```

   Stop if it answers or is inside DHCP.

2. By hand in Proxmox, clone the Template (`9000 debian-13-cloud`) to a
   temporary VM named `control01-temp` at `192.168.0.18`, hostname
   `control01-temp`, user `justin`, with the operator-device SSH key.

3. In DSM as an administrator, admit `192.168.0.18` to the
   `alexandria-recovery` share's NFS export (the recovery share export), without
   removing existing admissions. Confirm `192.168.0.17` is admitted too.

4. On `control01-temp`, skip the OpenTofu creation and the `192.168.0.17` login
   in Build step 1; log in over the LAN at `192.168.0.18` with the
   operator-device key. Do Build steps 2, 3, 4, and 6, skipping steps 5 and 7.
   In step 4, open the second session through `control01-temp`'s tailnet
   address and prove it before closing the LAN session. Step 6 verifies and
   restores the newest recovery bundle on the temporary VM. Do not create a new
   SSH key or issue the read-only credential on `control01-temp`. If the whole
   host was lost, set `WHOLE_HOST_LOST=1` before the step 6 restore block to
   leave the old `tofu/` state out because it lists the lost host's VMs:
   install only the Vault, `tofu/*.tfvars`, and `tofu/external/` state and
   variables.

5. On `control01-temp`, with the bundle restored, check and correct
   `tofu/terraform.tfvars` for the new host before the first plan:
   `proxmox_endpoint`, `proxmox_node`, `template_vm_id` (`9000`),
   `datastore_id` (`local-lvm`), and `control_ssh_public_key` (and
   `ssh_public_key` if present) must name the new Proxmox host, its template and
   datastore, and the operator device's public key for the new `control01`.
   `tofu/versions.tofu` sets the provider endpoint from `var.proxmox_endpoint`,
   so exporting the environment does not change the restored endpoint.

   ```bash
   cd /home/justin/Code/alexandria-infra
   sed -n -E '/^(proxmox_endpoint|proxmox_node|template_vm_id|datastore_id) *=/p' tofu/terraform.tfvars
   grep -q '^control_ssh_public_key *=' tofu/terraform.tfvars && echo "control_ssh_public_key is set"
   ```

   Set the Proxmox API environment for OpenTofu and read the token with a
   hidden prompt; never put it on disk, in argv, or in history:

   ```bash
   export PROXMOX_VE_ENDPOINT=...
   export PROXMOX_VE_INSECURE=true
   ```

   ```bash
   read -rsp 'Proxmox API token: ' PROXMOX_VE_API_TOKEN && export PROXMOX_VE_API_TOKEN; echo
   ```

   Let OpenTofu create `control01`. On an ordinary loss, stop if the plan
   touches any other VM or resource. On a whole-host loss, leave the old
   `tofu/` state out as step 4 says and plan only `control01` with
   `-target='module.standalone_vm["control01"]'`; the build spec creates the
   other VMs after this runbook:

   ```bash
   cd /home/justin/Code/alexandria-infra/tofu
   tofu init
   # On a whole-host loss, add: -target='module.standalone_vm["control01"]'
   tofu plan -out="$HOME/.cache/scratch/control01-create.plan"
   tofu show -json "$HOME/.cache/scratch/control01-create.plan" | jq -r '
     .resource_changes[]? | select(.change.actions != ["no-op"])
     | "\(.change.actions | join(",")) \(.address)"'
   ```

   The plan may only create `control01`. On a whole-host loss, the targeted plan
   creates only `control01`, and the new bundle's `tofu/` state lists only
   `control01`. Apply, and make and verify a new recovery bundle at once, also
   when the apply failed part way. Confirm the exact mount, stop if `create`
   fails before verifying, and verify the new bundle path only after `create`
   succeeds:

   ```bash
   cd /home/justin/Code/alexandria-infra/tofu
   tofu apply "$HOME/.cache/scratch/control01-create.plan"
   apply_status=$?
   cd /home/justin/Code/alexandria-infra
   (
     set -euo pipefail
     mount_info="$(findmnt --mountpoint /srv/alexandria-recovery --noheadings --output SOURCE,FSTYPE)" || {
    echo "STOP: cannot read the recovery mount"
    exit 1
  }
     read -r mount_source mount_fstype mount_extra <<<"$mount_info"
     if [ -n "${mount_extra:-}" ] ||
        [ "$mount_source" != "192.168.0.189:/volume1/alexandria-recovery" ] ||
        { [ "$mount_fstype" != "nfs" ] && [ "$mount_fstype" != "nfs4" ]; }; then
       echo "STOP: /srv/alexandria-recovery is not the expected NFS export"
       exit 1
     fi
     export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
     created="$(python3 scripts/recovery_bundle.py create \
       --source-root /home/justin/Code/alexandria-infra)"
     printf '%s\n' "$created"
     new_bundle="$(printf '%s\n' "$created" | sed -n 's/^Created: //p')"
     [ -n "$new_bundle" ] && [ -f "$new_bundle" ] || {
       echo "STOP: create did not report a new bundle"
       exit 1
     }
     python3 scripts/recovery_bundle.py verify --bundle "$new_bundle"
   )
   bundle_status=$?
   if [ "$apply_status" -ne 0 ] || [ "$bundle_status" -ne 0 ]; then
     echo "STOP: apply or new bundle failed; do not continue"
     exit 1
   fi
   ```

6. Build the final `control01` normally, recovering the SSH key from the
   restored bundle instead of recreating step 5. Start at the `192.168.0.17`
   login in Build step 1 (skip the OpenTofu creation, which ran on
   `control01-temp`), then do Build steps 2, 3, 4, and 6. On an ordinary loss
   the cluster still exists: also do Build step 7. On a whole-host loss the
   cluster does not exist: skip Build step 7 for now, confirm final `control01`
   owns the restored state and is reachable, and hand off to the
   [build spec](../spec/build-spec.md); return to Build step 7 on `control01`
   only after the build spec has created the cluster. Step 6 restores the
   newest bundle (the one just made) and its Vault key; on a whole-host loss it
   also restores the new `tofu/` state listing only `control01` (do not set
   `WHOLE_HOST_LOST=1` on the final `control01`). Step 7 generates
   `talosconfig` and the admin kubeconfig and issues the read-only credential.
   Confirm `control01` works through its tailnet session before cleanup.

7. Delete the temporary VM and its DSM recovery-share admission last, after the
   final `control01` build is proven. In Proxmox stop and delete the
   `control01-temp` VM, then in DSM remove `192.168.0.18` from the
   `alexandria-recovery` export admission. Keep `192.168.0.17` admitted.

## Expected results

- Build: `control01` is created from OpenTofu at `192.168.0.17` and the
  operator logs in over the LAN with the operator-device key. SSH never accepts
  the console password, which is kept in the password manager.
- Build: the checkout is a clean `main` checkout whose HEAD includes this
  spec's code; no draft or feature branch is applied from `control01`.
- Build: the first playbook run stops at the tailnet check with the LAN session
  open and the firewall unchanged. After `control01` is enrolled as a device
  under the existing tailnet policy (no OpenTofu-managed tailnet policy edit),
  the second session through the tailnet works before the first LAN session is
  closed, the playbook completes with `failed=0` from that tailnet SSH session,
  it leaves only TCP 22 on `tailscale0` admitted with Tailscale's own netfilter
  rules disabled, and a further run reports `changed=0`.
- Build: the new passphrase-protected SSH key is created on `control01` at
  `~/.ssh/id_ed25519`, its public key is authorized for `root` on the Proxmox
  host and `justin` on `db01` and `obj01` from the operator's own trusted
  device or the Proxmox/DSM console, it is loaded in `ssh-agent` for
  non-interactive `BatchMode=yes` and Ansible, and its private key is stored
  encrypted in the Ansible Vault and a verified new recovery bundle.
- Build: the exact NFS export is mounted at `/srv/alexandria-recovery`; the
  selected bundle path is verified with `scripts/recovery_bundle.py verify
  --bundle` before `scripts/recovery_bundle.py restore --to ... --bundle`; the
  restored files are installed at their paths with mode `0600`; a failed
  mount, verify, restore, install, create, or verify stops subsequent commands;
  and the temporary restore directory is removed.
- Build: `talosconfig` and the admin kubeconfig are generated from restored
  Vault Talos secrets with mode `0600` and no secret output; the read-only
  credential is issued and `readonly-credential` passes; the boundary command
  from `control01` exits 0 with trusted host keys. On a whole-host loss this
  step waits until the build spec has created the cluster.
- Rebuild: `192.168.0.18` does not answer ping and is outside DHCP;
  `control01-temp` is built without steps 5 and 7; the bundle is verified and
  restored on it; `tofu/terraform.tfvars` is checked and corrected for the new
  host before the first plan; OpenTofu creates only `control01` (unless the
  whole host was lost); a new bundle is created and verified; the final
  `control01` is built normally with its SSH key recovered from the bundle;
  after an ordinary loss step 7 runs, while after a whole-host loss this
  runbook hands off to the build spec before step 7 and step 7 runs only after
  the build spec has created the cluster; the temporary VM and its DSM
  admission are removed last, after the final build is proven.
- Protection: the Vault passphrase, recovery bundle passphrase, and SSH key
  passphrase stay off disk and are entered at prompts; the passphrase-protected
  SSH private key is stored encrypted in the Ansible Vault. Restored OpenTofu
  state, `tofu/*.tfvars`, the Vault files, the admin kubeconfig, and
  `talosconfig` are readable by the operator account with mode `0600` (and
  their directories `0700`); they are not encrypted at rest, and disk
  encryption is out of scope for the Control machine. No secret value,
  passphrase, private key, token, Vault value, bundle content, kubeconfig
  content, or `talosconfig` content is printed or recorded.

## Hard stops

- Never close the LAN session before the other session works: keep the first
  LAN session open until the session through the tailnet answers after the
  playbook closes LAN SSH.
- Never apply from two machines. OpenTofu and Ansible state belongs to the one
  machine that restored the newest recovery bundle; never run OpenTofu or
  Ansible state applies from another machine.
- Never apply a draft or feature branch from `control01`; apply only a clean
  checkout of `main` whose HEAD includes this spec's code.
- Never authorize the new SSH public key from the old applying machine after
  the handover bundle; use the operator's own trusted device or the Proxmox/DSM
  console.
- Never edit OpenTofu-managed tailnet policy for `control01`; enroll and
  approve the device under the existing policy. Policy changes need a
  separately reviewed change (#406) and must not alter the external plan.
- Never run Build step 7 on a whole-host rebuild before the build spec has
  created the cluster; hand off to the build spec once final `control01` owns
  the restored state and is reachable.
- Never store the Vault passphrase or recovery bundle passphrase on disk.
  Enter them at prompts; never pass them in argv, in an environment variable, or
  in logs, and never print or record any secret value.
- Never store the new SSH private key in plaintext on disk or commit it, and
  never store its passphrase on disk or in Git. Never install a coding agent,
  development toolchain, container runtime, model credential, or a GitHub
  credential that can push to GitHub on `control01` (`ACCESS-10`, ADR 0020 §1,
  §2).
- Never skip `scripts/recovery_bundle.py verify --bundle` before restoring,
  restore an older bundle after an apply, or delete or overwrite the newest good
  bundle. Stop on a wrong mount, failed verify, wrong passphrase, or failed
  restore.
- Never apply an OpenTofu plan that touches any VM or resource other than
  `control01`, unless the whole host was lost. Never restore an older bundle
  after an apply; make and verify a new bundle at once after any state change,
  also when the apply failed part way (`LIFE-08`).
- Never delete the temporary VM or remove its DSM recovery-share admission
  before the final `control01` is built and proven (including Build step 7 when
  the cluster exists, or after the whole-host handoff and Build step 7 once the
  build spec has created the cluster). Remove the VM first and its DSM
  admission last.
- Never run `site.yml` against the Nodes from this runbook. Do not put a
  private key, token, passphrase, kubeconfig, `talosconfig`, or Vault content in
  a repository, a ticket, a chat, or a log.

## Rollback or rebuild

- If the build stops at the tailnet check or before the tailnet session works,
  leave the LAN session open, join the tailnet, and repeat the playbook run.
  If the tailnet still does not work, stop with the LAN session open and use
  the console password as the way back (ADR 0020 §3).
- If the Vault has been changed and later verification fails, restore the
  previous verified bundle as in
  [docs/platform/recovery-bundle.md](recovery-bundle.md), do not commit or keep
  the failed mutation, and retry from a verified bundle.
- If OpenTofu creation of `control01` fails part way, make and verify a new
  recovery bundle at once, compare the VMs with the state as the
  [build spec](../spec/build-spec.md) and
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md) describe, and retry.
  On an ordinary loss, stop if the plan touches any other VM; on a whole-host
  loss, use the targeted plan so only `control01` is created here.
- If `control01` is lost, follow the Rebuild after a loss steps above and keep
  the temporary VM and its DSM admission until the final `control01` is proven.
  If the whole host was lost, this runbook hands off to the
  [build spec](../spec/build-spec.md) once final `control01` owns the restored
  state and is reachable, before Build step 7; the build spec creates the
  cluster and then Build step 7 runs on `control01`.
- After one source-level corrective attempt or 60 minutes of diagnosis on a
  hard-gate failure, whichever comes first (`LIFE-05`), restore the previous
  declaration and use this rebuild path rather than improvising on the Control
  machine.

## Retained evidence

Record under `docs/evidence/platform/` only sanitized gate names and results
(and the report's UTC date): the OpenTofu plan/apply result (never the API
token), the `control-machine.yml` run summaries including the first tailnet
check refusal and the second-run `changed=0` result, the recovery bundle
`verify` result, the restore result and file modes, the `readonly-credential`
gate result, the `192.168.0.18` ping and DHCP check result, the temporary VM
deletion result, and the final `control01` gate results. Do not record live
tailnet session details, tailnet addresses, DSM admission add or remove times,
key material, or secret values.

Never record passphrases, private keys, Vault values, bundle contents, OpenTofu
state, secret values, tokens, kubeconfig or `talosconfig` contents, raw Secret
data, or a live tailnet address in tracked Git or logs.
