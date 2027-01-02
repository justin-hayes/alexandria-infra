# control01 is the Control machine

**Status: accepted.**

dev01 does two jobs. It holds the authority to rebuild the homelab, and it is
where software is developed, much of it with coding agents. Those jobs need
opposite things. The **Control machine** should be small, quiet and hard to
reach. The development machine runs new code all day and should be easy to change
or replace.

The decisions below cover two specs.
[#393](https://github.com/justin-hayes/alexandria-infra/issues/393) builds
`control01` beside dev01 and proves it. It only adds.
[#392](https://github.com/justin-hayes/alexandria-infra/issues/392) then removes
dev01's access and replaces the credentials.

## Decision

### §1 `control01` is the Control machine

It is a new **Standalone VM** with no other job. `dev01` is a development machine
and, after [#392](https://github.com/justin-hayes/alexandria-infra/issues/392),
has no control role.

### §2 What runs on it

No coding agents or model credentials, no development toolchains, no container
runtime, no services for other machines, and no credential that can push to
GitHub.

### §3 Reaching it

It accepts no inbound connection from the LAN. The operator's access is defined
in the tailnet policy. A console password, kept by the operator, is the way back
when that access fails; SSH never accepts a password.

### §4 What `dev01` keeps

Only the `mouseion_readonly` login
([ADR 0013](0013-mouseion-runs-on-the-cluster.md) §5). It has no access to the
Talos API, the Kubernetes API, the Standalone VMs over SSH, the recovery share,
or `control01`, and no read-only cluster credential. `control01` is not a database
client.

### §5 Changes are written on one machine and applied from the other

Pull requests come from `dev01`. `control01` applies a clean checkout of `main`. A
live step is run by the operator, not by a coding agent.

### §6 Credentials are replaced, not moved

The table in [#392](https://github.com/justin-hayes/alexandria-infra/issues/392)
is the decision for each one. Replacements are created on `control01`. The table,
recorded here:

| Credential | Decision |
| --- | --- |
| Talos secrets, and with them every admin and read-only cluster credential | Replace, by rebuilding the cluster |
| Proxmox API token | Replace |
| SSH key for the Proxmox host and the Standalone VMs | Replace. The new key exists since #393; the old one is removed in #392 |
| Both Bitwarden machine-account tokens | Replace, with the existing runbook |
| Argo CD GitHub App private key | Replace, with the existing runbook |
| Tailscale and deSEC administration tokens | Revoke any that exist; create new ones when a runbook needs them |
| Ansible Vault passphrase and recovery bundle passphrase | Replace |
| Backup encryption keys and passphrases | Keep: existing backups cannot be read without them |
| Private CA key, server certificates and keys, Healthchecks.io addresses | Keep: renewed on their own schedule, and held only in the re-encrypted Vault |
| App runtime values in Bitwarden | Keep: the Control machine does not store them |
| `mouseion_readonly` password | Keep on `dev01` |

### §7 Recovery

The recovery bundle is the only backup of the Control machine's data. The VM is
rebuilt from code and has no backup.

### §8 The restore test runs in the cluster

The quarterly test that restores Mouseion's files and database together uses a
namespace, `mouseion-restore`, that exists only while the test runs. The operator
creates and deletes it from `control01` with the admin kubeconfig. It is not a
**Workload**, is not in the **Desired-state repository**, and has no exposure
through the Gateway. Its network policy admits no path to `db01`. The test needs a
working cluster; real recovery does not depend on it.

## Consequences

- Live steps are run by the operator (§5). A coding agent can prepare the code,
  tests and runbooks, but cannot apply them.
- The restore test needs a working cluster (§8), and production's **Nodes** carry
  it while it runs.
- Until #392 is done, dev01 still has its old access, as a way back. §4 and the
  replacements in §6 are complete only then.
- §1 to §3 add `ACCESS-10` to the platform specification and §4 adds `ACCESS-11`.
  §4 amends `DATA-08`, and §8 amends `WORKLOAD-01`.

## Considered Options

Which machine:

- **A new VM, `control01`**: chosen.
- **Rename `dev01`**: rejected. A control machine should start clean, and the
  control role is the smaller part to move.
- **Keep both jobs on one VM**: rejected. They need opposite things.
- **Run development or agent work in the cluster**: rejected. Every VM shares one
  Proxmox host, so it adds no capacity. The reasons in
  [ADR 0001](0001-ci-runner-on-standalone-vm.md) also still hold: arbitrary work
  with root-equivalent access must not share the cluster's blast radius. ADR 0001
  itself no longer stands; [ADR 0005](0005-no-self-hosted-ci-runner.md)
  superseded it.

Restore test:

- **In the cluster, in a temporary namespace**: chosen.
- **On `control01` with Docker**: rejected. It puts app containers and a copy of
  the data on the Control machine and doubles its size.
- **On `dev01`**: rejected. It puts a copy of the files and database on the
  development machine.
