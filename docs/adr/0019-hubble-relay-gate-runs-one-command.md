# The hubble-relay gate runs one command in a Cilium agent Pod

**Status: accepted.**

The `hubble-relay` gate passed while Relay could not reach the **Nodes**: it read
that the Deployment was ready and that `hubble-peer` had an endpoint per Node,
and neither uses a connection from Relay to a Node. Only Relay can say which
Nodes it reaches, and it says so on its gRPC port inside the cluster.

[ADR 0008](0008-cilium-gateway-and-readiness-command.md) §4 says the readiness
command never changes the cluster, and
[ADR 0011](0011-readiness-may-create-temporary-pods.md) makes the only
exception. This gate changes nothing and creates no object, but it starts a
process in an existing Pod, which the command otherwise refuses to do.

## Decision

The `hubble-relay` gate may run one fixed, read-only command in an existing Pod:

```
hubble list nodes --server <ClusterIP of the hubble-relay Service>:80 -o json
```

It runs in the container `cilium-agent` of a running `k8s-app=cilium` Pod in
`kube-system`, with no stdin and no TTY, under a time limit, and it uses the
admin context. The command's Kubernetes adapter refuses every other exec. Only
the Pod name and the address vary: the gate takes them from the Pod list and
the Service, and the adapter requires the form of a Cilium agent Pod name and of
an IPv4 address.

## Consequences

- The gate needs the admin kubeconfig. The read-only credential gets no new
  right and is still refused `pods/exec`.
- The `cilium-agent` container is privileged, so the request guard, not the
  Pod, is what keeps the command to this one.

## Considered Options

- **Exec `hubble` in a Cilium agent Pod**: chosen. The Pod and the binary are
  already there.
- **Create a temporary probe Pod that asks Relay** (ADR 0011): rejected. It
  changes the cluster, and needs an image and network policy, to answer what an
  existing Pod already can.
- **Check it in `ansible/playbooks/bootstrap-network.yml` and record it**, as
  `cross-node-connectivity` does: rejected. The record proves only the moment of
  the last playbook run.
