# alexandria-infra

Infrastructure-as-code for the homelab: a Proxmox server + Synology NAS.

Currently provisions a 3-node k3s cluster (1 master + 2 workers) cloned from a Proxmox template. See [`docs/spec/build-spec.md`](docs/spec/build-spec.md) for the runbook from empty checkout to a working cluster.

## Layout

- `tofu/` — OpenTofu (bpg/proxmox): VMs cloned from template `9000`, cloud-init static IPs, sizing
- `ansible/` — k3s-io/k3s-ansible: installs the master + joins workers
- `docs/spec/` — build runbook (validated end-to-end)
- `docs/research/` — research findings behind the chosen approach
- `CONTEXT.md` — domain vocabulary

## Status

- ✅ 3-node k3s cluster provisioned and verified (`kubectl get nodes` → 3 Ready)
- ⬜ Synology NAS integration (out of scope for the cluster effort)
