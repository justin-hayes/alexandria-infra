# alexandria-infra

Infrastructure-as-code for the homelab: a Proxmox server + Synology NAS.

Currently provisions a 3-node k3s cluster (1 master + 2 workers) and two hardened Standalone VMs cloned from a Proxmox template. See [`docs/spec/build-spec.md`](docs/spec/build-spec.md) for the runbook.

## Layout

- `tofu/` — OpenTofu (bpg/proxmox): VMs cloned from template `9000`, cloud-init static IPs, sizing
- `ansible/` — hardens Standalone VMs and uses k3s-io/k3s-ansible to install the cluster
- `ansible/files/` — systemd-managed JIT controller, restricted SSH boundary, and one-job runner loop
- `scripts/setup-github-runner.sh` — rerunnable wizard for GitHub and Vault setup
- `scripts/setup-bitwarden-authority.sh` — rerunnable wizard for Bitwarden runtime authority setup
- `tests/` — process-boundary tests using a stubbed GitHub API
- `docs/spec/` — infrastructure build runbook and the k3s platform implementation specification
- `docs/platform-repository.md` — the private Desired-state repository and published platform ticket index
- `docs/postgresql/` — PostgreSQL deployment and recovery contract for `db01`
- `docs/runner-operations.md` — provisioning, verification, recovery, and teardown procedure
- `docs/validation/` — pull-request validation procedure and ownership policy
- `docs/research/` — research findings behind the chosen approach
- `CONTEXT.md` — domain vocabulary

## Status

- ✅ 3-node k3s cluster provisioned and verified (`kubectl get nodes` → 3 Ready)
- ⬜ Synology NAS integration (out of scope for the cluster effort)
- ⬜ GitHub App IDs, repository runner policy, and vault values (operator setup)

## GitHub runner setup

Run the operator wizard after the Standalone VMs exist. It creates or verifies
the restricted GitHub App for `justin-hayes/mouseion`, generates the revocable CI
SSH key, and stores the resulting values in an encrypted Ansible Vault:

```bash
./scripts/setup-github-runner.sh
```

Use `./scripts/setup-github-runner.sh --dry-run` to walk the prompts without
opening a browser, calling GitHub, generating keys, or writing files.

## Bitwarden runtime authority

After Bitwarden Secrets Manager is available, run the authority wizard from the
trusted control machine. It creates or verifies the two project boundaries and
machine accounts, then stores only their access tokens in a dedicated encrypted
Ansible Vault:

```bash
./scripts/setup-bitwarden-authority.sh
```

Use `./scripts/setup-bitwarden-authority.sh --dry-run` to walk the prompt flow
without opening a browser, calling Bitwarden, or writing files. The wizard uses
the official [machine account](https://bitwarden.com/help/machine-accounts/)
and [access token](https://bitwarden.com/help/access-tokens/) procedures.
Recovery inputs, boundary verification, 90-day rotation, and the recovery
exercise are in [docs/bitwarden/runtime-authority.md](docs/bitwarden/runtime-authority.md).
