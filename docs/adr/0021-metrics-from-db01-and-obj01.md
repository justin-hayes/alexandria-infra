# Prometheus also collects metrics from `db01` and `obj01`

**Status: accepted.**

`db01` and `obj01` hold everything Mouseion cannot rebuild, but the operator sees
only one pass or fail for each, in Healthchecks.io. A failure does not say which
check failed. There is no history, so nobody can see a disk filling up,
connections running out or a slow server. When an **App bucket** reaches its size
limit, writes are refused without a warning.

Prometheus will also collect metrics from both **Standalone VMs**: the machine,
PostgreSQL, Garage, and the result of each health check. Grafana shows them beside
the cluster's, and Telegram messages name the machine and the check that failed.
Healthchecks.io stays as it is, because it still works when the cluster does not.

This ADR records the decisions of the spec
[#421](https://github.com/justin-hayes/alexandria-infra/issues/421), with the same
section numbers.

## Decision

### §1 Record

The decisions are §2 to §8, with the dashboard in §9 and the order of work in §10.
They add to [ADR 0016](0016-prometheus-monitoring.md) and change one sentence of
[ADR 0007](0007-garage-on-obj01.md) §2: Garage's administration API is now
enabled, for metrics only.

### §2 Exporters

The two playbooks install the exporters from Debian 13's own packages, so
automatic security updates cover them:

| VM | Source | Port |
| --- | --- | --- |
| both | `prometheus-node-exporter` | 9100 |
| `db01` | `prometheus-postgres-exporter` | 9187 |
| `obj01` | Garage itself | 3903 |

Each listens on the VM's own address only.

The services of both Debian exporters do not wait for the network. Because they
listen on the VM's own address, the playbooks add a systemd drop-in to each, with
`Wants=network-online.target` and `After=network-online.target`.

### §3 Access

The firewall admits exactly `192.168.0.12` (`node03`) to these ports. Prometheus is
bound to `node03` by its storage, and Cilium gives its traffic that Node's address.
A changed address replaces the old rule, as for clients today. If Prometheus ever
moves to another Node, its new address must be admitted first.

The metrics are plain HTTP without a sign-in, like Node Exporter on the Nodes. Any
Pod on `node03` whose egress is not restricted can also read them. This is
accepted: they hold names, sizes and counts, no content and no secrets.

### §4 PostgreSQL rights

The exporter runs as the system user `prometheus` and signs in over the local
socket as a role of the same name, so there is no password. The role is a member of
`pg_monitor` only, owns nothing, and has at most 3 connections. It connects to the
database `postgres`, not to an **App database**. No remote login is added.

### §5 Garage

No administration token is set, so every administration call is refused and only
metrics and the health status answer. The playbook keeps using the local command
line. The S3 and internal ports stay on loopback.

### §6 Health checks

After its checks, each health check also writes a file that Node Exporter reads:

| Metric | Meaning |
| --- | --- |
| `alexandria_health_check_ok{check}` | 1 or 0 for each check |
| `alexandria_health_check_timestamp_seconds` | when it last ran |
| `alexandria_bucket_bytes{bucket}` | size of each App bucket (`obj01` only) |
| `alexandria_bucket_quota_bytes{bucket}` | its size limit (`obj01` only) |

The checks are:

- on `db01`: `mounts`, `postgresql`, `archive`, `backup`, `logical_dump`,
  `capacity`, `tls`;
- on `obj01`: `mounts`, `garage`, `s3`, `backup`, `backup_check`, `capacity`,
  `tls`.

The file is replaced in one step, so a half-written file is never read. A failure
to write it, or to read a bucket's size, changes neither the ping nor the exit
status. The pings still carry no detail.

### §7 Collection

The VMs are fixed targets, as `ScrapeConfig` objects in the namespace `monitoring`.
The AppProject must allow that kind, and Prometheus must select it without the
chart's label, as it already does for the other kinds. Each target has `instance`
and `service` set to `db01` or `obj01`, so that the chart's `TargetDown` names the
machine. The jobs are `node-exporter`, `postgresql` and `garage`.

With the job name `node-exporter`, all of the chart's rules and dashboards for
machines also cover the VMs, including full disks and failed systemd services. One
side effect is accepted: the memory total in the dashboard "Kubernetes / Compute
Resources / Cluster" includes the two VMs.

### §8 Alerts

The chart's rules stay unchanged. Five of our own are added:

| Alert | Fires when | For | Severity |
| --- | --- | --- | --- |
| `VMHealthCheckFailing` | a check is 0 | 10 min | `warning` |
| `VMHealthCheckNotRunning` | the last run is older than 15 minutes, or a VM that answers has no result at all | 5 min | `warning` |
| `PostgreSQLDown` | the exporter answers but PostgreSQL does not | 5 min | `critical` |
| `PostgreSQLConnectionsHigh` | over 80 percent of the server's connections are in use | 10 min | `warning` |
| `BucketAlmostFull` | a bucket is over 80 percent of its limit | 15 min | `warning` |

Node Exporter leaves out the two health check services from its systemd metrics.
Their timers start them every five minutes, which would reset the chart's
five-minute wait for a failed service again and again. The first alert replaces it.

One fault can cause a message from both Healthchecks.io and Telegram. This is
accepted.

### §9 Dashboard

One dashboard of our own, "Data services", is kept in the **Desired-state
repository**. It shows:

- the state of each check;
- PostgreSQL's connections, transactions, database sizes and WAL archiving;
- bucket sizes against their limits;
- Garage's requests, errors and blocks.

The chart's Node Exporter dashboard shows the machines.

### §10 Order

Both VMs are configured first. The platform change is merged after that, or
`TargetDown` fires at once.

## Consequences

- Hubble metrics, the logs of `db01` and `obj01`, statistics of single queries
  (`pg_stat_statements`), and metrics from Proxmox, the Synology, `dev01` and
  `control01` are not part of this decision.
- What the health checks test, and their Healthchecks.io checks, do not change.
