# Build spec

How to build the homelab's VMs on an empty Proxmox host (PVE 9.2.10, template
`9000 debian-13-cloud`, Debian 13). It is not for a host that already has Node
VMs: to rebuild the cluster use
[rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md).

## 0. Prereqs on the control machine

- OpenTofu 1.13.13
- `ansible-core==2.19.2` and `kubernetes==32.0.1` Python packages
- The other tools in the
  [rebuild prerequisites](../platform/rebuild-from-empty-nodes.md#prerequisites)
- The Control machine built as in
  [the Control machine runbook](../platform/control-machine.md)
- Proxmox API token with the permissions below
- SSH key matching the cloud-init key (user `justin`)

### Proxmox API token permissions

Create the token with privilege separation (`pveum token add justin@pam!terraform --privsep 1`), then grant it (to the **token**, not the user):

```bash
pveum aclmod / --token 'justin@pam!terraform' --role PVEVMAdmin
pveum aclmod /storage/local-lvm --token 'justin@pam!terraform' --role PVEDatastoreUser
pveum aclmod /sdn/zones/localnetwork --token 'justin@pam!terraform' --role PVENetworkUser
```

- `PVEVMAdmin` — VM.Clone, VM.Config.*, VM.PowerMgmt, VM.Audit
- `PVEDatastoreUser` — Datastore.AllocateSpace + Audit (VM disks + cloud-init drive on `local-lvm`)
- `PVENetworkUser` — SDN.Use (attach VMs to `vmbr0`)

### SSH agent (passphrase-protected keys)

Ansible runs non-interactively, so a passphrase key must be in the agent:

```bash
eval "$(ssh-agent -s)"
ssh-add ~/.ssh/id_ed25519     # enter passphrase once
```

## 1. Create the VMs (tofu)

First, on the Proxmox host, check that it holds no Node VM:

```bash
if VMS="$(qm list)"; then
  awk '$2 ~ /^(talos-)?node0[1-3]$/ { print "STOP: Node VM " $1 " " $2 " exists"; found = 1 }
    END { if (!found) print "no Node VM exists" }' <<<"$VMS"
else
  echo "STOP: qm list failed"
fi
```

Go on only after `no Node VM exists`. Otherwise stop, and use the rebuild
runbook.

An empty host has lost its VMs. After the loss of the whole host, start with the
[Control machine runbook](../platform/control-machine.md) and then continue with
the steps below. On the control machine, work in one terminal in a
clean clone, with the recovery share mounted as in
[recovery bundle](../platform/recovery-bundle.md). Restore the Vault and
variable files and the state of `tofu/external/` from the newest bundle. Before
`control01` is rebuilt, leave the state of `tofu/` out: it lists the lost
host's VMs. Do not install it or apply with it; it stays in the older bundles.
After the Control machine runbook has rebuilt `control01`, keep the `tofu/`
state from the newest bundle it made: that state lists only `control01`, not
the lost host's VMs, and the steps below continue from it.

```bash
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
mkdir -p "$HOME/.cache/scratch"
python3 scripts/recovery_bundle.py verify
RESTORE_DIR="$(mktemp -d "$HOME/.cache/scratch/alexandria-restore.XXXXXX")"
python3 scripts/recovery_bundle.py restore --to "$RESTORE_DIR"
install -d -m 0700 ansible/group_vars/all tofu tofu/external
install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/vault.yml" \
  ansible/group_vars/all/vault.yml
install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/bitwarden-vault.yml" \
  ansible/group_vars/all/bitwarden-vault.yml
find "$RESTORE_DIR/tofu" -maxdepth 1 -type f -name '*.tfvars' \
  -exec install -m 0600 {} tofu/ \;
find "$RESTORE_DIR/tofu/external" -maxdepth 1 -type f \
  \( -name '*.tfstate' -o -name '*.tfstate.backup' -o -name '*.tfvars' \) \
  -exec install -m 0600 {} tofu/external/ \;
rm -rf "$RESTORE_DIR"
```

The apply creates every Node VM stopped, so that no Node runs before its firewall
is set. The committed configuration always starts them, so `stopped_nodes` runs
one command with a temporary override file that stops them. If the terminal closes
while it runs, delete `tofu/stopped_override.tf` before any other plan.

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

If the new host differs, correct the endpoint, node name and SSH keys
(`ssh_public_key`, `control_ssh_public_key`) in `tofu/terraform.tfvars`. Then:

```bash
cd tofu
export PROXMOX_VE_ENDPOINT=...
# PVE serves a self-signed cert; skip TLS verification for it (homelab):
export PROXMOX_VE_INSECURE=true
read -rsp 'Proxmox API token: ' PROXMOX_VE_API_TOKEN && export PROXMOX_VE_API_TOKEN; echo
tofu init
stopped_nodes tofu apply
cd ..
```

> **TLS note:** the bpg provider verifies the PVE TLS cert by default. For the homelab's self-signed cert, set `PROXMOX_VE_INSECURE=true` (skips verification) or point the provider at the PVE CA via `PROXMOX_VE_CA_FILE` if you prefer to trust rather than disable verification. This is intentionally an env var, not committed config.

Make and verify a new bundle at once (`LIFE-08`), also when the apply failed
part way: only this state knows the new VMs.

```bash
export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
python3 scripts/recovery_bundle.py create --source-root "$(pwd)" &&
  python3 scripts/recovery_bundle.py verify
```

If `create` finds no state file and the `qm list` check above still prints
`no Node VM exists`, only repeat the apply. After any other failed apply, compare the Node VMs with the state as in step 5 of
[rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md), then repeat
the apply and the bundle in the same checkout.

The configuration declares the three Talos VMs that are the cluster's Nodes, and
the Standalone VMs `db01`, `obj01` and `control01`, cloned from template
`9000 debian-13-cloud` on `local-lvm`. Cloud-init seeds the hostname, user
`justin`, SSH key, static IP and DNS of the Standalone VMs. The
`control_ssh_public_key` variable seeds `control01`; `ssh_public_key` seeds the
other Standalone VMs.

## 2. Install the cluster

The cluster runs Talos Linux on its own three VMs. How they are created from the
pinned Talos image, configured, and verified is in
[rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md). Follow it
from step 1, in the same checkout, and skip step 3. Its step 5 replaces the new,
empty Talos VMs.

`db01` and `obj01` are new and empty too. Restore their data with the
[PostgreSQL](../postgresql/backup-and-recovery.md) and
[object storage](../garage/backup-and-recovery.md) runbooks;
`MouseionReady` needs both.

For the Standalone VMs `db01` and `obj01`, `site.yml` applies the Standalone VM
baseline: LAN-only SSH, default-deny inbound traffic, allowed outbound traffic,
and unattended security updates.

## Rollback

[Rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md).
