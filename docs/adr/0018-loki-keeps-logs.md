# Loki keeps the cluster's logs

**Status: accepted.**

Alerts say what is broken, but not why. A container's log is on its **Node** only,
and goes when its Pod is deleted. Mouseion is about to deploy itself several times
a day ([ADR 0017](0017-mouseion-deploys-itself.md)), so the log of a failed version
can be gone before anyone looks. Kubernetes keeps its events for a short time only.

A collector on each Node will send every container's log, except its own, to Loki,
which keeps it for 30 days. Kubernetes events go there too. The operator searches
both in Grafana, beside the metrics. A Telegram message says when logs stop
arriving.

This ADR records the decisions of the spec
[#377](https://github.com/justin-hayes/alexandria-infra/issues/377), with the same
section numbers.

## Decision

### §1 Charts

Two Applications, each a chart plus a local component in the **Desired-state
repository**:

| Application | Wave | Chart | Namespace |
| --- | --- | --- | --- |
| `loki` | 17 | `loki` `22.8.1` from `https://grafana-community.github.io/helm-charts` | `monitoring` |
| `log-collector` | 18 | `opentelemetry-collector` `0.185.0` from `https://open-telemetry.github.io/opentelemetry-helm-charts` | `monitoring-node` |

The collector uses the smaller `k8s` image. Both images are pinned by digest.

### §2 Loki

One instance, with its files on disk. It has no caches, no gateway and no canary.
Usage reports to Grafana Labs are off.

### §3 Storage

Loki runs on `node03`, with a 10 GiB `local-path` claim, and keeps logs for
30 days.

Logs are disposable, like metrics ([ADR 0016](0016-prometheus-monitoring.md) §3):
they are not backed up, and are lost with the Node.

`local-path` does not enforce the size of a claim, and Loki has no size limit. The
30 days and the Node's disk alerts are the protection.

### §4 What is collected

Collected are the logs of all containers except the collector's own, and
Kubernetes events.

Not collected are the logs of Talos itself, the API server's audit log, and the
logs of `db01` and `obj01`.

Before a line is queued or sent, the collector replaces the path of every
`hc-ping.com` address in it with `[redacted]`, in the logs of all containers. The
path is a secret, and Argo CD writes it to its Pod log
([#381](https://github.com/justin-hayes/alexandria-infra/issues/381)). If the
replacement fails, the lines are dropped, not sent.

### §5 Outages

Each collector keeps its position and its unsent logs on its Node's disk, and
retries without a time limit.

### §6 Rights

The collector reads `/var/log/pods` as root, so it runs in the namespace
`monitoring-node`, which is `privileged`. This amends
[ADR 0016](0016-prometheus-monitoring.md) §2: Node Exporter no longer runs alone
in `monitoring-node`; the log collector joins it there. Its cluster-wide rights
are to read Pods, Namespaces, ReplicaSets and events.

One collector at a time collects events. It holds a lease through a Role in
`monitoring-node` only. The chart's own preset would let every Node's collector
change every lease in the cluster, those of the control plane included, so it is
not used.

### §7 Network

Loki has no sign-in and gets no route. It accepts connections from `monitoring`,
and from the collectors on TCP 3100. The collectors accept only Prometheus, on
TCP 8888.

This amends [ADR 0016](0016-prometheus-monitoring.md) §8: its default-deny
allowlist gains these two ingress allowances, the collectors to Loki on TCP 3100
and Prometheus to the collectors on TCP 8888. The default deny and the existing
allowances stay.

The collector's mandatory health check listens for kubelet probes on the local
host on TCP 13133. It is not exposed by the network policy, which allows only
Prometheus on TCP 8888.

### §8 Learners' content

Mouseion must not log what a learner reads or writes. The logs may hold IDs of
learners and Books.

Mouseion's NLP service attaches sentences to some warnings as extra fields, which
its present log format does not print. Giving it a format that prints extra fields
must remove those first.

### §9 Alerts

One own rule, `LogsNotArriving` (`warning`): no collector on a Node has sent
anything for 2 hours. It starts from the list of Nodes, so it also fires when the
collector is gone and has no metrics.

The chart's `TargetDown` covers a Loki or collector that is down. There is no
readiness gate, as for Prometheus.

## Consequences

- `alexandria-platform` owns Loki and the log collector.
- The `k8sobjects` watch and lease configuration keeps no persisted event cursor
  across a leader handover. An event in the handover gap may be missed, and
  repeated Event updates may produce more than one record. The tested
  configuration is kept; live proof (#379) covers normal collection and once-only
  storage, while this limitation is documented.
- Loki refuses a line that is more than 24 hours older than the newest line of its
  stream, and the collector drops it. After a longer outage, logs can be lost
  although the collector retries without a time limit (§5).
- Metrics from `db01` and `obj01`, Hubble metrics, Tempo, alerts on the content of
  logs, and structured logs in Mouseion are not part of this decision.
