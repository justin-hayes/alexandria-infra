# The Node Exporter rule applied

Live evidence for [justin-hayes/alexandria-infra#352](https://github.com/justin-hayes/alexandria-infra/issues/352)
(ADR 0016 §7). All times are UTC on 2026-12-30. The repository revision was
`18744e40f381b1969866d65a7b0ce459c45ed5c5`.

**Result:** Prometheus reaches Node Exporter, and Hubble Relay reaches Hubble, on
all three Nodes. The control machine stays refused on both ports. No Node
restarted, and `BootstrapReady` is granted. The first version of the rule, which
admitted only the Pod range, reached one Node of three and was corrected
([#372](https://github.com/justin-hayes/alexandria-infra/pull/372)).

**Deviations:**

- An agent prepared the commands and made the checks. The operator started the
  script that ran the site playbook twice and typed the Vault passphrase.
- The playbook ran from a Git worktree at the revision above. It read the two
  Vault files of the trusted checkout as extra variables.

## Steps

| Step | Result |
| --- | --- |
| `apply-config --dry-run` with the rule, on each Node | only `ingress-node-exporter` added, without a reboot |
| Site playbook, first run, 08:18:59 to 08:20:47 | 6 changed, 0 failed; configuration applied to the three Nodes |
| Site playbook, second run, 08:20:47 to 08:22:24 | 4 changed, 0 failed; no Node changed |

The 4 changes of the second run create and remove the playbook's own LB-IPAM
probe and Cilium connectivity namespace. Its task that applies the machine
configuration was skipped for every Node.

## Checks after the change

| Check | Result |
| --- | --- |
| Live configuration of each Node against the generated file | no changes |
| Boot ID of each Node, before and after | the same |
| `BootstrapReady`, requested at 08:22:34 | withheld: 13 gates PASS, `root-handoff` FAIL |
| `BootstrapReady`, requested at 09:09:45 | [granted, 14 gates PASS](20261230T090945Z-BootstrapReady.md) |
| `node-firewall` | PASS; the control machine gets no answer on 9100 |

## Why BootstrapReady was withheld at first

`root-handoff` reported `root Application is not Healthy`, before the change too.
The `monitoring` Application was Degraded because its two `ExternalSecret`s could
not read their Bitwarden keys. After the operator created the keys (#353, #354),
`monitoring` and `root` became Healthy.

## Pod traffic to another Node

Prometheus runs on `node03`. Its `up` metric for the job `node-exporter`:

| Node | `up` |
| --- | --- |
| `node03`, its own | 1 |
| `node02` | 0 |
| `node01` | 0 |

Cilium masquerades Pod traffic to the address of another Node. Its NAT table on
`node03` translates the Prometheus Pod's address to `192.168.0.12` for port 9100
of `node01` and `node02`. The traffic therefore does not come from `10.42.0.0/16`,
and the Talos firewall drops it. Hubble shows only repeated `SYN` packets.

`BootstrapReady` does not notice this: `node-firewall` checks only that the
control machine is refused.

`ingress-hubble-peer` (TCP 4244) has the same form and the same fault. Hubble Relay
runs on `node02`; `hubble list nodes` through it gives `Connected` for `node02` and
`Error` for `node01` and `node03`. The `hubble-relay` gate passes because it counts
ready peers and opens no connection.

The correction (#372) admits the three Nodes in both rules.

## The correction applied

The site playbook ran from `main` at `fa3106d3682090f6d994d2c05ac807a359290c7f`.

| Step or check | Result |
| --- | --- |
| Site playbook, first run, 09:27:43 to 09:29:21 | 6 changed, 0 failed; configuration applied to the three Nodes |
| Site playbook, second run, 09:29:21 to 09:30:58 | 4 changed, 0 failed; no Node changed |
| Boot ID of each Node, before and after | the same |
| `up` of the job `node-exporter` | 1 for `node01`, `node02` and `node03` |
| `hubble list nodes` through Relay | `Connected` for `node01`, `node02` and `node03` |
| Ports 9100 and 4244 of each Node from the control machine | no connection |
| `BootstrapReady`, requested at 09:31:26 | [granted, 14 gates PASS](20261230T093126Z-BootstrapReady.md) |

That the `hubble-relay` gate did not notice the fault is
[#373](https://github.com/justin-hayes/alexandria-infra/issues/373).
