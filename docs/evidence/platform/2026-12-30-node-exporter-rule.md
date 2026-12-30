# The Node Exporter rule applied

Live evidence for [justin-hayes/alexandria-infra#352](https://github.com/justin-hayes/alexandria-infra/issues/352)
(ADR 0016 §7). All times are UTC on 2026-12-30. The repository revision was
`18744e40f381b1969866d65a7b0ce459c45ed5c5`.

**Result:** all three Nodes admit TCP 9100 from the Pod range only. No Node
restarted. `BootstrapReady` is still **withheld**: `node-firewall` passes, but
`root-handoff` fails for a cause outside this rule (see below).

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
| `node-firewall` | PASS; the control machine gets no answer on 9100 |

No connection from a Pod to 9100 was tried, because Node Exporter does not run
yet.

## Why BootstrapReady is withheld

`root-handoff` reported `root Application is not Healthy`, before the change too.
The `monitoring` Application is Degraded because its `ExternalSecret`s
`alertmanager-config` and `grafana-github` cannot read their Bitwarden keys.
Creating those keys is the work of #353 and #354, which are open.
