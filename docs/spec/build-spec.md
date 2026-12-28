# Build spec

How to build the homelab's VMs on an empty Proxmox host (PVE 9.2.10, template
`9000 debian-13-cloud`, Debian 13). It is not for a host that already has Node
VMs: to move from k3s use [switch to Talos](../platform/switch-to-talos.md), and
to rebuild the cluster use
[rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md).

## 0. Prereqs on the control machine

- OpenTofu 1.13.13
- `ansible-core==2.19.2`, `netaddr==1.3.0` and `kubernetes==32.0.1` Python packages
- The other tools in the
  [rebuild prerequisites](../platform/rebuild-from-empty-nodes.md#prerequisites)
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

Go on only after `no Node VM exists`. Otherwise stop, and use the switch or the
rebuild runbook.

An empty host has lost its VMs. On the control machine, work in one terminal in a
clean clone, with the recovery share mounted as in
[recovery bundle](../platform/recovery-bundle.md). Restore the Vault and
variable files and the state of `tofu/external/` from the newest bundle. Leave
the state of `tofu/` out: it lists the lost host's VMs. Do not install it or
apply with it; it stays in the older bundles.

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

If the new host differs, correct the endpoint, node name and SSH key in
`tofu/terraform.tfvars`. Then:

```bash
cd tofu
export PROXMOX_VE_ENDPOINT=...
# PVE serves a self-signed cert; skip TLS verification for it (homelab):
export PROXMOX_VE_INSECURE=true
read -rsp 'Proxmox API token: ' PROXMOX_VE_API_TOKEN && export PROXMOX_VE_API_TOKEN; echo
tofu init
tofu apply -var running_nodes=none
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

`running_nodes=none` creates every Node VM stopped, so that no Node runs before
its firewall is set. The configuration declares the three Talos VMs that are the
cluster's Nodes, and the three k3s VMs below, cloned from template
`9000 debian-13-cloud` on `local-lvm`:

| name   | role   | ipv4           | cores | ram  | disk |
|--------|--------|----------------|-------|------|------|
| node01 | master | 192.168.0.10/24 | 4     | 8 GB | 32 G |
| node02 | worker | 192.168.0.11/24 | 4     | 8 GB | 32 G |
| node03 | worker | 192.168.0.12/24 | 4     | 8 GB | 32 G |

Cloud-init seeds hostname, user `justin`, SSH key, static IP, DNS. Serial device + qemu-guest-agent already present.

## 2. Install the cluster

The cluster runs Talos Linux on its own three VMs, at the same addresses as the
k3s VMs above, which stay stopped. How they are created from the pinned Talos
image, configured, and verified is in
[rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md). Follow it
from step 1, in the same checkout, and skip step 3. Its step 5 replaces the new,
empty Talos VMs.

`db01` and `obj01` are new and empty too. Restore their data with the
[PostgreSQL](../postgresql/backup-and-recovery.md) and
[object storage](../garage/backup-and-recovery.md) runbooks;
`MouseionOnboardingReady` needs both.

For any declared Standalone VM, `site.yml` applies the Standalone VM baseline:
LAN-only SSH, default-deny inbound traffic, allowed outbound traffic, and
unattended security updates.

## Rollback

[Rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md).
