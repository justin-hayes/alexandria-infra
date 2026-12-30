# Monitoring proven live

Live evidence for [justin-hayes/alexandria-infra#356](https://github.com/justin-hayes/alexandria-infra/issues/356)
(ADR 0016 §3, §9 and §10). All times are UTC on 2026-12-30 unless a date is given.
The repository revision was `fa3106d3682090f6d994d2c05ac807a359290c7f`; the
report was requested one commit later, without the `grafana-access` allowlist entry.

**Result:** monitoring survives a restart of `node03` with its history, both alert
paths deliver, and `PlatformReady` is granted.
The 24-hour watch was [waived](#the-24-hour-watch-waived).

**Deviations:**

- An agent ran the steps. The operator confirmed what Telegram and Healthchecks.io
  showed.
- The 97 failed Pods were already gone, so nothing was deleted.
- "Only `Watchdog` fires" is read as "no `warning` or `critical` alert fires",
  by the operator's decision. See [Alerts that keep firing](#alerts-that-keep-firing).

## Restart of node03

`talosctl reboot --drain --wait` ran from 09:42:23 to 09:43:00.

| Check | Before | After |
| --- | --- | --- |
| Boot ID of `node03` | `d25324f4`… | `d90388b6`… |
| Volumes of Prometheus and Alertmanager | `Bound` | `Bound`, the same volumes |
| Series that Prometheus returns for 09:30:00 | 77241 | 77241 |
| Targets that are up | 22 of 22 | 22 of 22 |
| Failed Pods in the cluster | 0 | 0 |

While the old `back` Pod in `platform-smoke` was stopping, it still counted
against the quota, so Kubernetes refused its replacement several times. It created
the replacement when the old Pod was gone.

## Alert delivery

| Path | Proof |
| --- | --- |
| Telegram | `TargetDown` (`warning`) for `node-exporter` fired until 09:27, when #352 was corrected. Alertmanager sent two messages without a failure, and the operator received the alert and its recovery. |
| Healthchecks.io | The alarm test below. |

The alarm test is the one of justin-hayes/alexandria-platform#75:

| Time | Event |
| --- | --- |
| 09:49:40 | automatic sync of `root` and `monitoring` off, Alertmanager set to 0 replicas |
| 09:49:45 | the Alertmanager Pod is gone |
| 10:05 | the operator sees the check Down, about 15 minutes later; the limit is 20 |
| 10:08:46 | automatic sync of `root` on; nothing else was restored by hand |
| 10:09:01 | Argo CD has restored the sync of `monitoring` and Alertmanager |
| 10:09 | the operator sees the check Up |

Both Applications are Synced and Healthy afterwards. The test made
`PrometheusNotConnectedToAlertmanagers` (`warning`) fire from 10:05 to 10:09.

## Verdicts after the restart

| Verdict | Result |
| --- | --- |
| `PlatformReady` | [granted, 18 gates PASS](20261230T094741Z-PlatformReady.md), `grafana-access` included |
| `BootstrapReady` | granted, no report kept |

## Alerts that keep firing

| Alert | Severity | Why |
| --- | --- | --- |
| `Watchdog` | `none` | always fires, by design |
| `KubeQuotaFullyUsed`, 2 in `mouseion` | `info` | the quota allows exactly the two claims and 15Gi in use |
| `KubeQuotaFullyUsed`, 5 in `platform-smoke` | `info` | the quota allows exactly the CPU, memory and Services in use |
| `InfoInhibitor`, 2 | `none` | fires beside an `info` alert, to mute it |

The quotas are deliberate limits. ADR 0016 §9 sends `info` and `InfoInhibitor`
nowhere and keeps the chart's rules unchanged. Updates in `platform-smoke` are
not blocked: its Deployments use the strategy `Recreate`.

## The 24-hour watch, waived

The operator waived the 24-hour criterion of #356. The watch ran for 18 minutes,
from 10:16:34 to 10:35:09, after the alerts of the alarm test had cleared. No
`warning` or `critical` alert fired and none was pending at the end.

**Not proven:** that the alerts stay quiet for a full day. An alert that depends on
a daily event, or on hours of data, may still turn out to be noisy.
