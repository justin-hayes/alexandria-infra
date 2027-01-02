# Prometheus also collects Hubble's metrics

**Status: accepted.**

The operator cannot see how the apps answer. When Mouseion returns errors or
becomes slow, no number and no message shows it. When a network policy blocks a
connection that an app needs, finding the cause takes a command in a Cilium Pod.
Hubble knows all of this, but forgets it within minutes.

Prometheus will also collect Hubble's metrics. Grafana shows requests, errors and
response times of each app behind the Gateway, and which connections are denied.
Telegram reports an app that keeps returning server errors, and a connection that
keeps being denied.

This ADR records the decisions of the spec
[#436](https://github.com/justin-hayes/alexandria-infra/issues/436), with the same
section numbers.

## Decision

### §1 Record

The decisions are §2 to §8, and §9 gives the order of the work. They add to
[ADR 0016](0016-prometheus-monitoring.md). In the
[platform specification](../spec/k3s-platform.md), `NET-03` no longer excludes
Hubble's metrics. Hubble UI and stored flows stay excluded.

### §2 Metrics

Cilium's chart, which `alexandria-infra` owns, enables three groups:

| Group | Labels besides the metric's own |
| --- | --- |
| `httpV2` | namespace of both sides |
| `drop` | namespace and workload of both sides, or Cilium's reserved name such as `reserved:world`; direction |
| `dns` | namespace of both sides |

As values (`drop` is tested; the other two are shortened from what was tested to
load):

```yaml
- "httpV2:labelsContext=source_namespace,destination_namespace"
- "drop:sourceContext=workload-name|reserved-identity;destinationContext=workload-name|reserved-identity;labelsContext=source_namespace,destination_namespace,traffic_direction"
- "dns:labelsContext=source_namespace,destination_namespace"
```

No label holds a Pod name, IP address, URL, host name or looked-up name, with one
exception. `workload-name` gives the name of the Pod's controller, such as its
Deployment. For a bare Pod, which has no controller, Cilium gives the Pod's own name
instead. No group asks for Pod names, and the apps' Pods have controllers, so their
Pod names do not appear.

For requests the namespace is enough: each namespace has one app behind the Gateway.
The workload is not used there, because Hubble did not know it for Mouseion in the
live check of 2027-01-02.

### §3 Restarts

The metrics open a port on the Cilium agent, so all three agents restart once. The
chart is also set to restart the agents whenever their configuration changes, as it
already does for Envoy and the operator. Otherwise a later change to the list of
metrics would have no effect until the next restart.

### §4 Node port

Talos opens TCP 9965 to the Pod range and the three Nodes, as for Node Exporter
([ADR 0016](0016-prometheus-monitoring.md) §7). It is plain HTTP without a sign-in.
Any Pod whose egress is not restricted can read it. This is accepted: it holds names
and counts.

### §5 Collection

The chart creates the Service for the metrics. The `ServiceMonitor` is in the
**Desired-state repository**, because its kind does not exist yet when Cilium is
installed in a new cluster. Each target has the label `node`.

Only metrics whose name starts with `hubble_` are kept: each agent also offers about
215 series about its own gRPC server, which nobody needs. The chart's `TargetDown`
covers a Node that does not answer.

### §6 Alerts

Two rules of our own are added, both `warning`:

| Alert | Fires when | For |
| --- | --- | --- |
| `AppServerErrors` | within 10 minutes, an app returned at least 5 server errors (5xx), and they are over 5 percent of its requests | 5 min |
| `TrafficDenied` | a policy denied packets between the same two sides in every 5 minutes | 15 min |

`TrafficDenied` counts only the reason `POLICY_DENIED`. Other reasons, such as IPv6
packets that Cilium does not handle, are normal here. It ignores the namespace
`platform-smoke`, whose tests are denied on purpose.

```yaml
# AppServerErrors
sum by (destination_namespace) (increase(hubble_http_requests_total{status=~"5.."}[10m])) >= 5
and
sum by (destination_namespace) (increase(hubble_http_requests_total{status=~"5.."}[10m]))
  / sum by (destination_namespace) (increase(hubble_http_requests_total[10m])) > 0.05
# TrafficDenied
sum by (source_namespace, source, destination_namespace, destination, traffic_direction) (
  increase(hubble_drop_total{reason="POLICY_DENIED", source_namespace!="platform-smoke", destination_namespace!="platform-smoke"}[5m])
) > 0
```

### §7 Dashboard

There is one dashboard of our own, "Network". It shows:

- requests, share of server errors, and response times (median and 95th percentile)
  by app;
- denied packets by both sides;
- other drops by reason;
- DNS answers by result;
- lost events.

Cilium's own dashboards are not used: they expect labels that §2 leaves out.

### §8 Limits

- Hubble sees HTTP only where Cilium's proxy handles it, which here is the Gateway.
  Requests from Mouseion's `web` to `nlp` are not measured.
- DNS is seen only where a policy filters it, which today is Mouseion.
- A Cilium agent knows the workload of Pods on its own Node only. In a denied
  connection between two Nodes, the far side may have a namespace but no workload.
  The live check of 2027-01-02 showed this.

### §9 Order

First the Node port, then Cilium, then the platform change. Otherwise `TargetDown`
fires. The operator does the first two at a quiet time, and checks the platform and
Mouseion before and after.

## Consequences

- The `ServiceMonitor`, the two rules and the dashboard belong to the monitoring
  stack, which `alexandria-platform` already owns (ADR 0016).
- Metrics of the Cilium agent, its operator and Envoy, HTTP metrics between
  Mouseion's own Pods, tracing, and alerts on response times are not part of this
  decision.
- Network policies do not change.
