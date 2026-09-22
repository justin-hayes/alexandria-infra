# Build spec

Runbook from an empty checkout to a working 3-node k3s cluster. **Validated** — executed end-to-end against the homelab (PVE 9.2.10, template `9000 debian-13-cloud`, Debian 13).

The complete Standalone VM operating procedure, including runner verification,
failure recovery, credential rotation, re-cloning, and teardown, is in
[`docs/runner-operations.md`](../runner-operations.md).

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

The cluster portion produces three VMs cloned from template `9000 debian-13-cloud` on `local-lvm`:

| name   | role   | ipv4           | cores | ram  | disk |
|--------|--------|----------------|-------|------|------|
| node01 | master | 192.168.0.10/24 | 4     | 8 GB | 32 G |
| node02 | worker | 192.168.0.11/24 | 4     | 8 GB | 32 G |
| node03 | worker | 192.168.0.12/24 | 4     | 8 GB | 32 G |

The same configuration also creates `ci01` (`192.168.0.13/24`) and `services01` (`192.168.0.14/24`) as 4-core, 8 GB, 60 GB Standalone VMs. They are managed separately from the k3s inventory.

Cloud-init seeds hostname, user `justin`, SSH key, static IP, DNS. Serial device + qemu-guest-agent already present.

## 2. Configure the JIT credential boundary

Run `./scripts/setup-github-runner.sh` from the repository root. The wizard
guides creation or verification of a GitHub App, installs it on the
`justin-hayes` account with access only to the private `mouseion` repository,
and grants it repository `Administration: write` without contents access. The
repository's default runner group (ID `1`) is used. The wizard captures the App
installation ID, generates the independently revocable CI SSH key, and writes
all values to an encrypted Ansible Vault without committing plaintext secrets.

Use `./scripts/setup-github-runner.sh --dry-run` to verify the prompt flow
without browser, GitHub, key-generation, or filesystem side effects. If the
wizard is interrupted, rerun it: resource reconciliation is idempotent and an
existing encrypted vault is not replaced until the new one encrypts
successfully.

The equivalent manual recovery procedure is:

```
cp ansible/vault.yml.example ansible/group_vars/all/vault.yml
$EDITOR ansible/group_vars/all/vault.yml
ansible-vault encrypt ansible/group_vars/all/vault.yml
```

The App private key is installed as mode `0600` for the `alexandria-jit`
service identity. `services01` runs the bare controller under systemd and
keeps its Unix socket private. The CI public key is installed as one forced
SSH command with PTY, agent forwarding, port forwarding, and X11 forwarding
disabled. Removing that one line from `authorized_keys` revokes CI access
without rotating the GitHub App key.

## 3. Install k3s (ansible)

```
cd ansible
ansible-galaxy collection install -r requirements.yml
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --forks=1
```

The playbook applies the Standalone VM baseline first: LAN-only SSH, default-deny inbound traffic, allowed outbound traffic, and unattended security updates. It then enables the JIT controller on `services01` and installs the CI host on `ci01`: rootful Docker, buildx, git, the pinned Actions runner application, and `/usr/local/bin/request-jit-config` for the runner account. The runner application is owned and executed by the non-root `runner` user, which belongs to the `docker` group. Docker group membership is intentionally root-equivalent because jobs can control the rootful daemon; the VM is the security boundary and must not host unrelated workloads.

`alexandria-runner.service` runs a single synchronous loop as `runner`. Each iteration requests one JIT configuration through the forced SSH command, configures the runner with `--jitconfig`, runs exactly one job with `--once`, removes the local registration files, and requests a replacement. Controller or GitHub failures use bounded exponential backoff, capped at five minutes. The service has one process and does not start a second runner while a job is active.

Master installs first (`k3s_server`), workers join (`k3s_agent`) over TCP 6443. The final localhost play installs the selected Gateway API CRDs and Cilium/Hubble, then verifies the datapath and the restricted LB-IPAM pool. kubeconfig is written to `~/.kube/config` (context `k3s-ansible`, server `https://192.168.0.10:6443`).

## 4. Verify

```
kubectl get nodes   # expect 3 Ready; node01 + node02 + node03
kubectl get pods -A # kube-system Running
```

The site playbook also verifies three Ready Nodes, CoreDNS, Cilium, the Cilium
operator, Hubble Relay, the exact seven standard Gateway API CRDs, absence of
kube-proxy/Flannel/Traefik/ServiceLB resources, Node-only UDP 8472 ingress, and that an unlabelled
LoadBalancer Service remains without an allocated address. A shared Gateway
Service must be named `cilium-gateway-shared`, carry the generated
`io.cilium.gateway/owning-gateway: shared` identity, and live in
`platform-gateway` to consume the pool. The pinned Cilium connectivity checks
also prove cross-Node routing and service translation before they are removed.

Request a configuration as the `runner` user and verify that only the
short-lived encoded value is returned:

```
sudo -u runner /usr/local/bin/request-jit-config
```

The SSH key must not open a shell or permit forwarding. A normal shell request
and each forwarding mode should be rejected by `services01`. The controller
logs only status and generic failure messages; it never logs the App key,
installation token, or encoded runner configuration. The CI request command
retries unavailable `services01` with bounded backoff and then fails.

The optional smoke workflow in `justin-hayes/mouseion` should demonstrate the
expected private-repository contract: it selects the `self-hosted`, `linux`,
`x64`, and `docker` labels, runs inside a per-job Python container, installs
only the Docker CLI in that container, and builds a small context committed to
`mouseion` through the rootful host daemon. Repository-scoped runners only
receive jobs from their registered repository, so this workflow must live in
`mouseion`, not in this infrastructure repository.

To rotate the independently revocable CI key, install a new private/public
pair in the vault and reapply the playbook. To revoke it immediately, remove
the public key from `services01`'s
`/var/lib/alexandria-jit/.ssh/authorized_keys`; the GitHub App credential is not
affected. Rotate the App key by replacing the vault value and reapplying.

## Teardown / rollback

- VMs: `tofu destroy`
- Cluster rebuild: `ansible-playbook -i inventory.yml playbooks/reset.yml` then
  `ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --forks=1`
  (workers are removed before the server, residual CNI/Cilium state is deleted,
  Nodes reboot to clear kernel datapath state, and the full pinned datapath is
  recreated). A forbidden legacy resource is a hard stop: reset and rebuild
  rather than repairing the live datapath in place.

## Pinned parameters (decided)

- k3s version: `v1.36.4+k3s1`; k3s-ansible collection pinned to `1.2.2` in `requirements.yml`.
- Cluster token: **auto-generated** by the first server, propagated by k3s-ansible, recoverable at `/var/lib/rancher/k3s/server/token` on the master.
- Networking: static IPs via cloud-init; api_endpoint = raw master IP `192.168.0.10`; router config stays out of this repo.
- Sizing: 4 cores / 8 GB RAM / 32 GB disk, identical on all three nodes.
- Gateway API: standard CRDs `v1.6.1`, only `GatewayClass`, `Gateway`, `HTTPRoute`,
  `GRPCRoute`, `BackendTLSPolicy`, `ReferenceGrant`, and `TLSRoute`.
- Cilium: `1.20.2`, kube-proxy replacement, VXLAN, cluster-pool IPAM, one
  standalone Envoy per Node, one operator, and one Hubble Relay.
- LB-IPAM: `192.168.0.240` through `192.168.0.247`, selected only by the
  `platform-gateway` namespace and generated `shared` Gateway identity; BGP and
  L2 announcements are disabled.
