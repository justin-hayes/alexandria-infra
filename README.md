# alexandria-infra

Infrastructure-as-code for the homelab: a Proxmox server + Synology NAS.

Currently provisions a 3-node k3s cluster (1 master + 2 workers) and two hardened Standalone VMs cloned from a Proxmox template. See [`docs/spec/build-spec.md`](docs/spec/build-spec.md) for the runbook.

## Layout

- `tofu/` — OpenTofu (bpg/proxmox): VMs cloned from template `9000`, cloud-init static IPs, sizing
- `ansible/` — hardens Standalone VMs and uses k3s-io/k3s-ansible to install the cluster
- `ansible/files/` — systemd-managed JIT controller and restricted SSH boundary
- `tests/` — process-boundary tests using a stubbed GitHub API
- `docs/spec/` — build runbook (validated end-to-end)
- `docs/research/` — research findings behind the chosen approach
- `CONTEXT.md` — domain vocabulary

## Status

- ✅ 3-node k3s cluster provisioned and verified (`kubectl get nodes` → 3 Ready)
- ⬜ Synology NAS integration (out of scope for the cluster effort)
- ⬜ GitHub App IDs, runner-group policy, and vault values (operator setup)
