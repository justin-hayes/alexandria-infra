# The k3s VMs deleted

Live evidence for [justin-hayes/alexandria-infra#284](https://github.com/justin-hayes/alexandria-infra/issues/284)
(`LIFE-08`, ADR 0010 §4). All times are UTC on 2026-12-29.

**Result:** the three k3s VMs and their tailnet devices are gone. The Talos VMs
are the only Nodes, and there is no way back to k3s. All three verdicts are
granted afterwards.

**Deviations:**

- #284 first asked for `MouseionOnboardingReady`, which #316 had removed. The
  operator accepted `MouseionReady` in its place, and the issue was changed.
- Before the deletion, the operator accepted that morning's `MouseionReady` report
  instead of a new one. A new request without the temporary admission to `obj01`
  passed 21 gates; `mouseion-bindings` could not connect.
- The recovery bundle was made ten minutes after the apply, not at once.

## Verdicts

| Verdict | When | Result |
| --- | --- | --- |
| `BootstrapReady`, `PlatformReady` | Before the deletion | granted, no report kept |
| `MouseionReady` | Before the deletion, 10:40:11 | [granted, 22 gates PASS](20261229T104011Z-MouseionReady.md) |
| `BootstrapReady` | After the tailnet cleanup | granted, 14 gates PASS, no report kept |
| `PlatformReady` | After the tailnet cleanup | granted, 17 gates PASS, no report kept |
| `MouseionReady` | After the tailnet cleanup, 12:58:23 | [granted, 22 gates PASS](20261229T125823Z-MouseionReady.md) |

## Steps

The change is [#318](https://github.com/justin-hayes/alexandria-infra/pull/318),
merged as `c4240d592f679bd7ac1c034f9d0f0b8dea96fe6e`.

| Time | Event |
| --- | --- |
| Before the merge | The operator reviewed the plan from the branch of #318 |
| 12:43:14 | #318 merged |
| 12:44:24 | OpenTofu state last written by the apply |
| After the apply | The operator removed the k3s cluster's offline tailnet devices, after a comparison with the devices that the Talos cluster reports |
| 12:54:52 | Recovery bundle `alexandria-recovery-20261229T125452Z.tar.gz.gpg` created |
| 12:58:23 | `MouseionReady` requested, with the control machine admitted to `obj01` temporarily |
| After the verdict | Temporary admission removed |

## Checks

| Check | Result |
| --- | --- |
| Second `tofu plan` | no changes, reported by the operator |
| `qm list` on the Proxmox host, run by the operator | no k3s Node VM; the three Talos VMs, `db01` and `obj01` run, and the Template remains |
| VMs in the OpenTofu state | three Talos VMs, `db01` and `obj01` |
| Tagged platform devices visible from the control machine | four, all online, all reported by the Talos cluster |
| `recovery_bundle.py verify` | passed, reported by the operator |
| `object-store.yml`, admission and removal | 1 changed and 0 failed, each time |
| Port 443 of `obj01` from the control machine, afterwards | closed |
