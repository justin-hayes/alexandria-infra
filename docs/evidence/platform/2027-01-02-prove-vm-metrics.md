# The metrics of db01 and obj01 proven live

Live evidence for [justin-hayes/alexandria-infra#430](https://github.com/justin-hayes/alexandria-infra/issues/430)
([ADR 0021](../../adr/0021-metrics-from-db01-and-obj01.md) §3, §7 and §8; dashboard: spec
[#421](https://github.com/justin-hayes/alexandria-infra/issues/421) §9). All times are
UTC on 2027-01-02. This repository was at revision `d9bdf8e`, and the Desired-state
repository at `123097b8`.

**Result:** pass, with the day of waiting in step 6
[waived](#memory-and-storage-the-day-of-waiting-waived). Prometheus collects metrics
from both VMs, a failed check reaches Telegram with its name, and collection
survives a restart of `db01`.

**How it was run:** an agent wrote a script for the steps and read its results. The
operator ran it on `dev01`, and confirmed what Grafana, Telegram and Mouseion showed.

## Targets and dashboards, at 14:12

| Check | Result |
| --- | --- |
| `up{service=~"db01\|obj01"}` | four series, all 1: `node-exporter` for both, `postgresql` for `db01`, `garage` for `obj01` |
| All targets of Prometheus | 30 of 30 up |
| The 14 queries of "Data services" | all return data |
| "Data services" in Grafana | every panel has data, except errors that did not occur; confirmed by the operator |
| The chart's Node Exporter dashboard | shows `db01` and `obj01`, confirmed by the operator |
| `warning` or `critical` alerts | none |

Argo CD refused the first sync of `monitoring`, because the AppProject did not allow
`ScrapeConfig` yet. Its automatic retry succeeded within three minutes.

## A failed check

Only `alexandria-object-store-healthcheck.timer` was stopped on `obj01`. No real check
failed.

| Time | Event |
| --- | --- |
| 14:15:06 | timer stopped, `alexandria_health_check_ok{check="capacity"}` set to 0 by hand |
| 14:25:38 | `VMHealthCheckFailing` is seen firing, with `check="capacity"` and `service="obj01"` |
| 14:26:28 | Alertmanager has sent it to Telegram; the timer is started again |
| 14:26:48 | Prometheus reads the true value, 1 |
| 14:31:29 | Alertmanager has sent the recovery |

Alertmanager counted two messages to Telegram and no failure. The operator received the
alert, naming `capacity` and `obj01`, and its recovery. `VMHealthCheckNotRunning` did not
fire. Afterwards all seven checks were 1 and no systemd service had failed.

## Restart of db01

| Time | Event |
| --- | --- |
| 14:31:38 | restart requested |
| 14:31:46 | `db01` boots; the boot ID changes from `70d1acfb`… to `9a6909c3`… |
| 14:32:20 | both exporters have answered since the boot, without help; `pg_up` is 1 |
| 14:35:20 | a health check has run since the boot, and all seven checks are 1 |
| 14:37:20 | all targets are up, and no `warning` or `critical` alert is pending or firing |

`NodeClockNotSynchronising` was pending for `db01` shortly after the boot and did not
fire. No systemd service had failed. Mouseion opened a Book afterwards, confirmed by the
operator.

## Access

From `dev01`, `curl --max-time 5` timed out (exit 28) on all four addresses: ports 9100
and 9187 of `db01`, and ports 9100 and 3903 of `obj01`.

## Memory and storage: the day of waiting, waived

The operator waived the wait of a day. The values were read at 14:44, about 45 minutes
after the first collection, and compared with the history Prometheus already had.

| Memory of Prometheus | Value |
| --- | --- |
| Now | 484 MiB |
| Highest in the last 30 minutes | 500 MiB |
| Highest in the 48 hours before the VMs were added | 536 MiB |
| Limit of this check | 1.5 GiB |

The VMs raised the number of series from 84,118 to 89,500, by 6 percent.

| Storage of Prometheus | Value |
| --- | --- |
| Blocks on disk | 1.02 GB for 75.1 hours, or 9.8 GB for 30 days |
| Samples per second, before and with the VMs | 3,129 and 3,324, 6 percent more |
| Blocks for 30 days at the new rate | 10.4 GB |
| Write-ahead log and newest samples | 0.3 GB |
| **Estimate for 30 days** | **10.7 GB** of 16 GB |

The VMs add 4,400 samples to each collection. The spec expected about 2,800, but its
test ran without the systemd metrics.

**Not proven:** the highest memory use over a full day with the VMs. The storage for 30
days is an estimate: it assumes that the VMs' samples take as much space as the others.
