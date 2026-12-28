# Switch to Talos

Report for [#63](https://github.com/justin-hayes/alexandria-infra/issues/63)
(`LIFE-04` to `LIFE-09`, ADR 0010 §4). All times are UTC, on 2026-12-28. This
proves recovery from empty Nodes. It does not prove high availability: the
cluster has one control plane on one Proxmox host.

**Result: the cluster runs on Talos and all three verdicts are granted.** Two
attempts failed first, and the cluster went back to k3s once in between. The k3s
VMs are stopped, not deleted.

| | |
| --- | --- |
| Start | 12:41:37 |
| `PlatformReady` first granted on Talos | 14:51:44, after 2 h 10 min, with both failed attempts included |
| The attempt that succeeded | 14:20:05 to 14:51:44, 32 min |
| Finish, with reports written | 14:54:52 |
| Source revisions | `alexandria-infra` `3d96daa5`, `alexandria-platform` `5746cffc` |
| Observed on all three Nodes | Talos v1.15.0, Kubernetes v1.36.8 |

The component pins and every gate are in the three reports:
[`BootstrapReady`](20261228T145243Z-BootstrapReady.md),
[`PlatformReady`](20261228T145335Z-PlatformReady.md) and
[`MouseionOnboardingReady`](20261228T145408Z-MouseionOnboardingReady.md).

## Attempts

| Attempt | From | Ended | Reason |
| --- | --- | --- | --- |
| 1 | 12:41 | 13:05, site playbook failed | etcd was never bootstrapped, and the `local-path` volume did not fit |
| 2 | 13:35 | 14:00, site playbook failed | the catalog could not start on an empty cluster |
| Back to k3s | 14:00 | 14:14, all three verdicts granted on k3s | |
| 3 | 14:20 | 14:51, `PlatformReady` granted | the Gateway did not answer until its firewall rule was added |

Five faults appeared only on empty Nodes or only on Talos:

| Fault | Fix |
| --- | --- |
| On Talos 1.15, `talosctl etcd members` hangs until etcd is bootstrapped, and the playbook waited for it first | [#290](https://github.com/justin-hayes/alexandria-infra/pull/290) |
| Talos's own partitions left the 16 GiB `local-path` volume 9 MiB short, so `EPHEMERAL` is now 43 GiB | #290 |
| The Tailscale operator waited for a Secret that was synced only after the operator was healthy | [alexandria-platform#62](https://github.com/justin-hayes/alexandria-platform/pull/62) |
| The playbook gave the catalog 5 minutes, too few for empty Nodes | [#292](https://github.com/justin-hayes/alexandria-infra/pull/292) |
| The Talos firewall dropped connections from Pods to the Gateway's address | [#293](https://github.com/justin-hayes/alexandria-infra/pull/293) |

## Where this left the runbook

- **`LIFE-05` was exceeded.** After the one corrective attempt failed, the cluster
  went back to k3s. The operator then decided to fix the catalog and try again.
- **The Talos VMs were replaced twice**, because the disk split is fixed at
  installation. The steps came from the rebuild runbook.
- **The OpenTofu state was corrected by hand in attempt 2.** Deletes and creates
  ran together, and Proxmox gave the new `talos-node02` the VM ID that the old
  `talos-node01` had just freed. OpenTofu then waited for that ID to disappear. It
  was stopped, the stale `talos-node01` entry was removed from the state, and the
  VM was created with a new plan. In attempt 3, `-parallelism=1` avoided this.
- **The replacement plan named the firewall resources too.** Without that,
  OpenTofu would have updated them in place, and the runbook's check refused it.
- **The firewall rule of #293 was applied to the running Nodes** by the site
  playbook. The Nodes were not rebuilt again after it.
- **Going back was shortened.** The revert (#291) was not merged, and the site
  playbook did not run on k3s. The verdicts were granted there without it.
- **The certificate count did not come from `crt.sh`**, which returned nothing
  even for the current certificate. The cluster's own requests were counted.

The bundle `alexandria-recovery-20261228T134810Z` was made while the state held
the stale entry. It passes `verify`, but must not be restored.

## Checks

| Check | Result |
| --- | --- |
| Three verdicts on k3s before the start, and again before attempt 3 | granted |
| OpenTofu plans | only the two Node sets and their firewall resources; `db01` and `obj01` never changed |
| Port 50000 from `db01` before configuration, in every attempt | timed out on all three Nodes |
| Site playbook, last run | `failed=0`; no machine configuration applied, no bootstrap |
| `kubectl top nodes`, with certificate verification | lists all three Nodes |
| Storage restart check on `node02` | passed; both checksums unchanged |
| Private DNS address and device list | unchanged |
| Access policy | the operator may sync, another account may not read |
| Final OpenTofu plan | no changes |
| Recovery bundle `alexandria-recovery-20261228T145456Z`, made afterwards | `verify` passed, 10 files |
| Mouseion, `db01` and `obj01`, every 15 seconds from 12:41 to 15:08 | answered all 586 checks |
| Wildcard certificates in seven days | at least 3 issued, at most 5; the limit is 5 |
| GitHub sign-in, browser and command line | passed |
| Mouseion from a phone, and the health checks of `db01` and `obj01` | opens; green |

The availability checks ran from the control machine: HTTP for Mouseion, and an
open port for `db01` and `obj01`.

## Observations

- Restarting `node02` left 97 failed `cilium-operator` Pods. Kubernetes kept
  assigning the operator to the Node while it shut down. The running Pod is
  healthy.
- Two runs of the site playbook within seconds of each other can fail, because
  the namespace of the connectivity check is still being removed. A later run
  passed.

## Reminders

Two scheduled reminders exist in OpenChamber: the monthly readiness report, on
the first of each month, and the yearly rebuild, on 14 December.
