# Prometheus collects metrics, and alerts go to Telegram

**Status: accepted.**

`db01` and `obj01` report their health to Healthchecks.io, but the cluster reports
nothing. The operator learns about a full volume, a crashing Pod or a dead **Node**
by looking, or when Mouseion stops. The
[platform specification](../spec/k3s-platform.md) excluded a Prometheus stack,
which was right until the platform was finished.

Prometheus now collects metrics from the Nodes and Kubernetes. Alertmanager sends
alerts to Telegram. Healthchecks.io raises the alarm when the cluster itself goes
silent. Grafana shows the history on the tailnet, behind GitHub sign-in.

## Decision

### §1 Chart

One Application, `monitoring`, in sync wave 16, installs the chart
`kube-prometheus-stack` `96.11.2` from
`https://prometheus-community.github.io/helm-charts`, plus `components/monitoring`
in the **Desired-state repository**.

It needs `ServerSideApply=true`: at least four CRDs are larger than the 256 KiB
that a client-side apply can record.

### §2 Namespaces

The namespace `monitoring` is `restricted`. Node Exporter needs the host's network
and processes, so it runs alone in the namespace `monitoring-node`, which is
`privileged`.

### §3 Storage

Everything with a volume runs on `node03`:

| Part | Claim | Kept |
| --- | --- | --- |
| Prometheus | 20 GiB | 30 days, `retentionSize` 16GB |
| Alertmanager | 1 GiB | |
| Grafana | none | |

Metrics are disposable: they are not backed up, and are lost with the Node.

### §4 Secrets

The chart creates no credential. Alertmanager's configuration and Grafana's OAuth
credentials are `ExternalSecret`s from `bitwarden-platform`.

### §5 Rights

Grafana's role is namespaced and its sidecars read only ConfigMaps.
kube-state-metrics does not collect Secrets.

The Prometheus operator keeps the cluster-wide Secret access that its chart gives
it. This is accepted.

### §6 TLS

Prometheus verifies the kubelets' certificates. cert-manager issues the operator's
webhook certificate, so the chart needs no hook Jobs.

### §7 Node port

Talos opens TCP 9100 to the Pod range and the three Nodes. Cilium masquerades Pod
traffic to another Node, so Prometheus arrives there from the address of its own
Node. With the Pod range alone it reached only that one
([#352](https://github.com/justin-hayes/alexandria-infra/issues/352)). The control
machine stays refused.

Metrics of etcd, the scheduler and the controller manager are off, together with
their rules.

### §8 Network

Both namespaces refuse ingress by default. Allowed are:

- traffic inside `monitoring`;
- the Gateway to Grafana;
- the API server to the operator's webhook.

Egress is not restricted.

### §9 Alerts

| Alert | Goes to |
| --- | --- |
| `warning` and `critical`, and the recovery of each | Telegram |
| `info` and `InfoInhibitor` | nowhere |
| `Watchdog` | only Healthchecks.io, every 5 minutes, with 10 minutes' grace |

The chart's default rules are used unchanged.

### §10 Sign-in

Grafana has a GitHub OAuth App of its own. The role is matched on the numeric user
ID, as in Argo CD (`ACCESS-02`), never on the login. `role_attribute_strict`
refuses everyone else. The login form, anonymous access and the built-in
administrator are off.

### §11 Exposure

Only Grafana has a route, `grafana.apps.justinhayes.me`. Prometheus and
Alertmanager have no sign-in and are reached by port-forward.

## Consequences

- The platform specification no longer lists a Prometheus-based stack as a
  non-goal, and `alexandria-platform` owns the monitoring stack.
- Hubble metrics, logs, and metrics from `db01` and `obj01` are not part of this
  decision. [ADR 0021](0021-metrics-from-db01-and-obj01.md) adds the metrics from
  `db01` and `obj01`. [ADR 0022](0022-hubble-metrics.md) adds Hubble metrics and
  changes `NET-03`.
