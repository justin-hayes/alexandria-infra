# Build spec (PROTO TYPE outline)

Runbook from an empty checkout to a working 3-node k3s cluster.

## 0. Prereqs on the control machine

- `tofu` (OpenTofu 1.6+) or `terraform` (1.5+)
- `ansible` (8.0+ / ansible-core 2.15+) + `netaddr` Python package
- Proxmox API token with VM-create/clone rights on the target node
- SSH key matching the cloud-init key (user `justin`)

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

Produces three VMs cloned from template `9000 debian-13-cloud` on `local-lvm`:

| name   | role   | ipv4           | cores | ram  | disk |
|--------|--------|----------------|-------|------|------|
| node01 | master | 192.168.0.10/24 | 4     | 8 GB | 32 G |
| node02 | worker | 192.168.0.11/24 | 4     | 8 GB | 32 G |
| node03 | worker | 192.168.0.12/24 | 4     | 8 GB | 32 G |

Cloud-init seeds hostname, user `justin`, SSH key, static IP, DNS. Serial device + qemu-guest-agent already present.

## 2. Install k3s (ansible)

```
cd ansible
ansible-galaxy collection install -r requirements.yml
ansible-playbook -i inventory.yml playbooks/site.yml
```

Master installs first (`k3s_server`), workers join (`k3s_agent`) over TCP 6443. kubeconfig is written to `~/.kube/config` (context `k3s-ansible`, server `https://192.168.0.10:6443`).

## 3. Verify

```
kubectl get nodes   # expect 3 Ready; node01 + node02 + node03
```

## Teardown / rollback

- VMs: `tofu destroy`
- Cluster: `ansible-playbook playbooks/reset.yml` (k3s-uninstall on all nodes)

## Open knobs to pin before this is a locked spec

- ~~k3s version pin (which `vX.Y.Z+k3s1`) and k3s-ansible collection tag/commit~~ — **pinned: `v1.36.4+k3s1`** (current stable) + a matching k3s-ansible release tag in `requirements.yml`.
- ~~Cluster token: auto-generate (simplest) vs vaulted `token` var (reproducible)~~ — **auto-generate**. Token omitted from the inventory; the first server generates it, k3s-ansible propagates it to workers, and it's recoverable at `/var/lib/rancher/k3s/server/token`.