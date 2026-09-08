# Research: k3s bootstrapping via Ansible

**Ticket:** wayfinding research #3 — "How should a 3-node k3s cluster (1 master, 2 workers) be bootstrapped with Ansible, so we can pin a reproducible path?"
**Date:** 2026-09-07
**Branch:** `research/k3s-ansible`

## Recommendation (TL;DR)

Use the **`k3s-io/k3s-ansible`** Ansible collection as the bootstrap path. It is the canonical, first-party-adjacent role for exactly this topology: an inventory with one host in the `server` group and two in the `agent` group yields a 1-master/2-worker k3s cluster with a single control plane, embedded SQLite datastore, and bundled Flannel. Version is pinned via the `k3s_version` variable; upgrades and rollback are declarative re-runs of the same playbooks. The built-in Flannel networking is fine for the homelab milestone.

Prerequisite contract for the cloud-init-provisioned VMs: passwordless SSH, a sudo/root-capable user, unique hostnames, and disabled or pre-opened firewalls. Everything else (sysctls, module loading, `br_netfilter`, kubeconfig fetch) the roles handle themselves.

---

## 1. The k3s-io/k3s-ansible role

**Source:** `k3s-io/k3s-ansible` README and playbook/role source (primary).

### What it is
- An Ansible **collection** (`k3s.orchestration`) installable via `ansible-galaxy collection install git+https://github.com/k3s-io/k3s-ansible.git`, or by pinning the collection in a `requirements.yml` with a `version` (branch / tag / commit-ish). Pinning by commit or tag is the reproducible option.
- Uses the official K3s install script (`https://get.k3s.io`) on each node — it is a thin declarative wrapper over the canonical installer, not a bespoke install method.

### Inventory shape (determines topology)
```yaml
k3s_cluster:
  children:
    server:
      hosts:
        192.16.35.11:
    agent:
      hosts:
        192.16.35.12:
        192.16.35.13:
  vars:
    ansible_user: debian
    k3s_version: v1.31.12+k3s1
    token: "changeme!"            # or omit to auto-generate
    api_endpoint: "{{ hostvars[groups['server'][0]]['ansible_host'] | default(groups['server'][0]) }}"
```
- **One host in `server` → single control plane** with embedded SQLite. **Multiple hosts in `server` → HA with embedded etcd** (an odd number 3/5/7 is required). So the 1-master/2-worker topology is the *default* result of a single-server inventory; it needs no special flags.
- Control node must run **Ansible 8.0+ (ansible-core 2.15+)** and the Python `netaddr` library (for the `ansible.utils.ipwrap` filter).

### How it installs the master and joins workers
The `site.yml` playbook runs three plays:
1. **`prereq` / `airgap` / `raspberrypi`** roles on all `k3s_cluster` hosts.
2. **`k3s_server`** role on the `server` group.
3. **`k3s_agent`** role on the `agent` group.

Server role (`roles/k3s_server/tasks/main.yml`) key steps:
- Builds `/etc/rancher/k3s/config.yaml`: writes the `token` (provided or auto-generated and read back from `/var/lib/rancher/k3s/server/token`), adds `tls-san: <api_endpoint>` when the endpoint differs from the hostname, and on a single-server setup nothing else is required.
- Runs the install script with `INSTALL_K3S_VERSION={{ k3s_version }}`, `INSTALL_K3S_SKIP_START=true`, and `INSTALL_K3S_EXEC="{{ extra_server_args }}"`, then starts the `k3s` systemd service.
- Copies `/etc/rancher/k3s/k3s.yaml` to the control node, rewrites the `server:` field to `https://{{ api_endpoint }}:{{ api_port }}`, and merges it into `~/.kube/config` under the `k3s-ansible` context (or a custom `cluster_context`).

Agent role (`roles/k3s_agent/tasks/main.yml`) key steps:
- Runs the install script with `INSTALL_K3S_EXEC="agent --server https://{{ api_endpoint }}:{{ api_port }} {{ extra_agent_args }}"`.
- Reads the token from the first server's `random_token` fact if none was supplied, writes `K3S_TOKEN=<token>` into the `k3s-agent.service.env`, and starts the `k3s-agent` service. Agents register over a websocket to the server on `6443` (see §2).

### What it needs from the host VMs
From the README + `prereq` role:
- **Passwordless SSH** access.
- **Root access (or a user with equivalent permissions)** — the roles run with `become: true`.
- The `prereq` role enables `net.ipv4.ip_forward` (and IPv6 forwarding when IPv6 is present) via sysctl on every node.
- On RHEL/Arch it loads `br_netfilter` and sets bridge-nf-call-iptables; on Ubuntu it installs `policycoreutils`; the install script generally needs these sysctls in place.
- Firewall handling is **optional** (`manage_firewall: true` by default): if `ufw`/`firewalld` is active it opens the required ports; the official K3s docs *recommend disabling* firewalls on the nodes instead.
- The `prereq` role does **not** provision a user, set hostnames, or write `/etc/hosts` — those must come from the VM image / cloud-init (see §5).

---

## 2. Single control-plane topology (1 master / 2 workers)

**Source:** K3s Architecture + Requirements + Configuration docs, k3s-ansible role source.

### What a single-server cluster runs
- The server node runs `k3s server` with an **embedded SQLite** datastore (the default when no datastore config and no etcd files are present). K3s docs: *"SQLite is the default datastore, and will be used if no other datastore configuration is present."*
- Each agent runs `k3s agent`. Both servers and agents run the kubelet, container runtime, and CNI.
- The master serves the Kubernetes API on **TCP 6443** (the K3s supervisor + kube-apiserver).

### Server token
- The join token lives at `/var/lib/rancher/k3s/server/token` (the agent-facing value is also in `/var/lib/rancher/k3s/server/node-token`).
- `k3s-ansible` either takes it from the `token` inventory var or auto-generates one and propagates it to the agents via a host fact. Agents register with the token **plus a per-node random password**; the cluster stores a hash as a `<node-name>.node-password.k3s` secret (K3s architecture docs).

### Node registration & stable IP handling
- Agents establish a **websocket connection** to the server (initiated outbound), kept alive by a client-side load balancer seeded from the `--server` address; this is why **only TCP 6443 needs to be reachable from agents to servers** and kubelet traffic rides the tunnel (K3s architecture).
- **Unique hostnames are mandatory**: *"Two nodes cannot have the same hostname."* If hostnames could collide/reuse, use `--with-node-id` or set `--node-name` / `K3S_NODE_NAME`.
- **Stable IP / `--node-ip`:** For a homelab where VMs get DHCP addresses, set `--node-ip` (server and agent) to the desired stable address so kubelet/Flannel advertise a predictable node IP rather than whatever interface default is picked. This can be passed via `extra_server_args` / `extra_agent_args`, or in `server_config_yaml` / `agent_config_yaml` (written to `/etc/rancher/k3s/config.yaml`). Note the "critical configuration value mismatch" caveat: flags like `--node-ip` must be consistent across nodes where K3s validates them.
- Hosts should be addressed by stable identity in the inventory (either static IPs or resolvable hostnames). `k3s-ansible` uses the inventory `ansible_host` as the default `api_endpoint`.

### API address for kubeconfig
- The admin kubeconfig is `/etc/rancher/k3s/k3s.yaml` (user `system:admin`, group `system:masters`).
- To access from outside, copy it and replace the `server:` field with the IP/name of the server. K3s regenerates the embedded certs on each start, so copies must be refreshed.
- `k3s-ansible` does this rewrite automatically using the `api_endpoint` variable and adds `tls-san: <api_endpoint>` to the server config so the API cert is valid for that address. `tls-san` is essential when the API is reached via an IP/name other than the node's default hostname.

---

## 3. Version pinning, upgrade & rollback strategy

**Source:** K3s Manual Upgrades + Rollback docs, k3s-ansible `k3s_upgrade` role.

### Pinning
- Pin an exact version in the inventory: `k3s_version: v1.36.4+k3s1` (current `stable` channel, as of 2026-09-07). Pin the **collection** too (tag/commit in `requirements.yml`) for full reproducibility.
- Release channels (`stable`, `latest`, or per-minor e.g. `v1.36`) are exposed via `https://update.k3s.io/v1-release/channels`. For a homelab, pin a concrete `vX.Y.Z+k3s1` rather than a channel so state is deterministic.

### Upgrade
- Two equivalent paths (both declarative, both driven by bumping `k3s_version`):
  1. Re-run `site.yml` — the roles detect the installed version is older and re-run the install script, then restart the service.
  2. Run the dedicated `playbooks/upgrade.yml` (`k3s_upgrade` role) which stops the service, stages the new binary, preserves the existing token, and restarts.
- **Order matters:** *"upgrade server nodes first one at a time, then any agent nodes."* For a multi-server (HA) cluster run with `--forks=1` so servers restart serially and etcd quorum is never lost. For the 1-master topology this still applies: server first, then agents.
- Kubernetes version **skew policy** applies — do not skip intermediate minor versions.
- The install script does **not** drain/cordon; for workloads sensitive to brief API-server outages, drain + cordon before upgrade and uncordon after.

### Rollback
- Rolling back across a **minor** version requires a datastore snapshot taken on the old minor (you cannot roll back a minor without it).
- Backup the server token (`/var/lib/rancher/k3s/server/token`) alongside the datastore — the token encrypts data inside the store, so restore with the same token.
- For SQLite (our single-master case): copy `/var/lib/rancher/k3s/server/db/` for backup; to roll back, replace the `.db` file, roll the k3s binary back with `INSTALL_K3S_VERSION=<old> INSTALL_K3S_SKIP_START=true`, then start the service.
- `k3s-ansible` provides a `reset.yml` playbook to tear the cluster down (runs `k3s-uninstall.sh` / `k3s-agent-uninstall.sh`) — the clean "roll back to scratch" path for a homelab, plus a `reboot.yml`.

---

## 4. Default CNI / networking (bundled Flannel)

**Source:** K3s Networking docs (Basic Network Options).

- k3s ships **Flannel** as its CNI with the **VXLAN** backend by default; no install step is required.
- Default CIDRs: pods `10.42.0.0/16`, services `10.43.0.0/16`.
- Port requirements for the default setup: **TCP 6443** (agents→servers, API/supervisor) and **UDP 8472** (Flannel VXLAN, all nodes↔nodes). **TCP 10250** (kubelet metrics/API) must be open if the metrics server is used; note K3s tunnels most kubelet traffic over the agent websocket by default.
- Firewall guidance: K3s recommends *disabling* `firewalld`/`ufw` on nodes; the 8472 VXLAN port should not be exposed to the world.
- **Is default Flannel fine for the homelab milestone?** Yes. A 1-master/2-worker cluster on flat L2 (Proxmox VM network) with VXLAN Flannel is the well-trodden default and needs no CNI decision. A decision is *not* required now; the escape hatch is documented — `--flannel-backend=none` + a custom CNI (Cilium/Calico/Canal) if the milestone later needs e.g. network policy beyond k3s's bundled controller or richer encryption (WireGuard-native Flannel is available without leaving Flannel).
- Caveat: Flannel options can only be set on server nodes and must be **identical across servers**; VXLAN traffic assumes all nodes can reach each other on 8472.

---

## 5. Prerequisites the cloud-init VMs must satisfy

**Source:** K3s Requirements docs + k3s-ansible `prereq` role.

Things the VMs must have before the playbooks run (roles do **not** create these):

| Prerequisite | Detail | Source |
|---|---|---|
| **Passwordless SSH** | Ansible control → each node; required by k3s-ansible README. | k3s-ansible README |
| **Sudo / root-capable user** | All roles run `become: true`; README: "Root access (or a user with equivalent permissions)". | k3s-ansible README |
| **Unique hostnames** | "Two nodes cannot have the same hostname." | K3s Requirements |
| **Resolvable/stable addressing** | Hosts reachable by stable IP or name; sets the `api_endpoint` and node identity. `--node-ip` if DHCP. | K3s Requirements/Configuration |
| **Firewall off or ports open** | Recommended to disable `firewalld`/`ufw`; else open 6443/tcp, 8472/udp, 10250/tcp (+ 2379/2380 only for HA). | K3s Requirements |

The `prereq` role *adds* on top of the base image: enables IPv4/IPv6 forwarding (sysctl), loads `br_netfilter` + bridge-nf-call on RHEL/Arch, installs Ubuntu `policycoreutils`, and optionally manages `ufw`/`firewalld` exceptions when `manage_firewall: true`.

What the roles do **not** do — must come from cloud-init / the VM template:
- Create the unprivileged user and grant sudo, and set up the SSH key for passwordless access.
- Set a unique, correct `hostname` (k3s-ansible does not manage hostnames; `/etc/hosts` with node entries is a homelab nicety to avoid DNS surprises, though not strictly required if IPs are used).
- Assign stable IPs / DHCP reservations so node IPs don't change (relevant to `--node-ip`).
- The **control node** must have Ansible 8.0+ / ansible-core 2.15+ and `pip install netaddr`.

---

## Open decisions for the build spec

1. **Token handling:** commit a generated token (encrypted with `ansible-vault`) vs. let the first server auto-generate one. Auto-generation is simpler; a vaulted `token` var is more reproducible/pinned.
2. **Stable node IPs:** reserve DHCP or set `--node-ip` per node, and decide the `api_endpoint` (server IP or a dedicated hostname) up front — it feeds `tls-san` and the kubeconfig `server:` field.
3. **Version pinning policy:** pin a concrete `k3s_version` and a pinned collection tag/commit in `requirements.yml`; decide how aggressively to bump (minor vs. patch) given the skew policy.
4. **Collection install method:** `ansible-galaxy` with a pinned `version` vs. vendoring the collection into the repo. Pinning in `requirements.yml` is the recommended reproducible route.
5. **Default Flannel:** accept for the milestone (recommended); revisit only if network policy or cross-node isolation needs grow.
