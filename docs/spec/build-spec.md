# Build spec

Runbook from an empty checkout to a working 3-node k3s cluster. **Validated** — executed end-to-end against the homelab (PVE 9.2.10, template `9000 debian-13-cloud`, Debian 13).

## 0. Prereqs on the control machine

- `tofu` (OpenTofu 1.6+) or `terraform` (1.5+)
- `ansible` (8.0+ / ansible-core 2.15+) + `netaddr` Python package
- `kubectl`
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

Produces five VMs cloned from template `9000 debian-13-cloud` on `local-lvm`:

| name   | role   | ipv4           | cores | ram  | disk |
|--------|--------|----------------|-------|------|------|
| node01 | master | 192.168.0.10/24 | 4     | 8 GB | 32 G |
| node02 | worker | 192.168.0.11/24 | 4     | 8 GB | 32 G |
| node03 | worker | 192.168.0.12/24 | 4     | 8 GB | 32 G |
| ci01 | standalone | 192.168.0.13/24 | 4     | 8 GB | 60 G |
| services01 | standalone | 192.168.0.14/24 | 4     | 8 GB | 60 G |

Cloud-init seeds hostname, user `justin`, SSH key, static IP, DNS. Serial device + qemu-guest-agent already present.

## 2. Install k3s (ansible)

```
cd ansible
ansible-galaxy collection install -r requirements.yml
ansible-playbook -i inventory.yml playbooks/site.yml
```

The playbook first applies the Standalone VM baseline: LAN-only SSH, default-deny inbound traffic, allowed outbound traffic, and unattended security updates. Standalone VMs are not included in the k3s inventory groups.

Master installs first (`k3s_server`), workers join (`k3s_agent`) over TCP 6443. kubeconfig is written to `~/.kube/config` (context `k3s-ansible`, server `https://192.168.0.10:6443`).

## 3. Verify

```
kubectl get nodes   # expect 3 Ready; node01 + node02 + node03
kubectl get pods -A # kube-system Running
```

## Teardown / rollback

- VMs: `tofu destroy`
- Cluster: `ansible-playbook playbooks/reset.yml` (k3s-uninstall on all nodes)

## Pinned parameters (decided)

- k3s version: `v1.36.4+k3s1`; k3s-ansible collection pinned to `1.2.2` in `requirements.yml`.
- Cluster token: **auto-generated** by the first server, propagated by k3s-ansible, recoverable at `/var/lib/rancher/k3s/server/token` on the master.
- Networking: static IPs via cloud-init; api_endpoint = raw master IP `192.168.0.10`; router config stays out of this repo.
- Sizing: Nodes use 4 cores / 8 GB RAM / 32 GB disk; Standalone VMs use 4 cores / 8 GB RAM / 60 GB disk.
