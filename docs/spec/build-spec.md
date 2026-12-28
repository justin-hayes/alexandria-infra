# Build spec

Runbook from an empty checkout to the homelab's VMs (PVE 9.2.10, template `9000 debian-13-cloud`, Debian 13). The cluster itself is installed by [rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md).

## 0. Prereqs on the control machine

- `tofu` (OpenTofu 1.6+) or `terraform` (1.5+)
- `ansible` (8.0+ / ansible-core 2.15+) + `netaddr` and `kubernetes==32.0.1` Python packages
- `kubectl`
- `helm` (3.x)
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

```
cd tofu
cp terraform.tfvars.example terraform.tfvars   # fill endpoint, node, ssh key
export PROXMOX_VE_ENDPOINT=... PROXMOX_VE_API_TOKEN=...
# PVE serves a self-signed cert; skip TLS verification for it (homelab):
export PROXMOX_VE_INSECURE=true
tofu init
tofu plan
tofu apply
```

> **TLS note:** the bpg provider verifies the PVE TLS cert by default. For the homelab's self-signed cert, set `PROXMOX_VE_INSECURE=true` (skips verification) or point the provider at the PVE CA via `PROXMOX_VE_CA_FILE` if you prefer to trust rather than disable verification. This is intentionally an env var, not committed config.

The configuration also declares the three Talos VMs that are the cluster's Nodes,
and `tofu apply` creates and starts them (see
[Install the cluster](#2-install-the-cluster)). The three k3s VMs below, cloned
from template `9000 debian-13-cloud` on `local-lvm`, are declared too and stay
stopped:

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
[rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md).

For any declared Standalone VM, `site.yml` applies the Standalone VM baseline:
LAN-only SSH, default-deny inbound traffic, allowed outbound traffic, and
unattended security updates.

## Teardown / rollback

- VMs: `tofu destroy`
- Cluster rebuild:
  [rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md).
