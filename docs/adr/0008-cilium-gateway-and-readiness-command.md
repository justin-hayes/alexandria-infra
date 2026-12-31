# Cilium Gateway is the cluster edge, and one command decides readiness

**Status: accepted.**

The platform specification described a cluster that did not exist. A ticket was
closed when its playbook merged, but the live run never happened, so the cluster
kept Traefik, ServiceLB, and Flannel. The specification also left the gateway
choice open to being argued again and gave two owners a claim on Argo CD's
configuration. This ADR fixes the cluster edge, gives each Argo CD resource one
owner, and makes one command, not a closed ticket, the evidence that the
platform works. The [platform specification](../spec/k3s-platform.md) holds the
resulting requirements.

## Decision

### §1 Cilium Gateway is the only cluster edge

Cilium's Gateway API implementation is the only way into the cluster for
application traffic. K3s's bundled Traefik stays disabled. The cluster needs
Cilium for networking anyway, so its gateway adds no second component to pin,
patch, and debug, and Workload admission already depends on `HTTPRoute`.

Reconsider only if an app needs something `HTTPRoute` cannot express.

### §2 Socket load balancing stays out of Pods

Cilium sets `socketLB.hostNamespaceOnly` to true. Tailscale requires this when
Cilium replaces kube-proxy and a Service is exposed through its proxies.

Socket load balancing translates a Service address when a program opens a
connection. A proxy that forwards another client's packets opens no connection,
so its packets would keep the Service address and never arrive. With this
setting, Cilium translates Pod traffic packet by packet instead. Processes on
the Node itself still use socket load balancing.

### §3 Ansible owns all Argo CD configuration

Ansible owns everything Argo CD's own install creates, including the
`argocd-cm`, `argocd-cmd-params-cm`, and `argocd-rbac-cm` ConfigMaps. If the
**Desired-state repository** declared them too, Ansible and Argo CD would each
undo the other's changes.

The Desired-state repository keeps the projects, the child Applications, and
Argo CD's route. Changing an Argo CD setting therefore means running a playbook,
and recovering Argo CD never depends on Argo CD.

### §4 One readiness command, in the infrastructure repository

One command in `alexandria-infra` holds every gate for `BootstrapReady`,
`PlatformReady`, and `MouseionOnboardingReady`. It runs on the trusted control
machine, so it still gives an answer when the cluster or Argo CD is down. It
never changes the cluster, except as
[ADR 0011](0011-readiness-may-create-temporary-pods.md) allows. One gate also
runs a fixed, read-only command in an existing Pod, as
[ADR 0019](0019-hubble-relay-gate-runs-one-command.md) records.

A gate tests what the platform does from outside, such as an answered or a
refused request, not that a resource exists. Failures known today are on an
allowlist, each with the ticket that fixes it. An allowlisted failure still
withholds the verdict, and a passing gate that is still allowlisted is itself a
failure, so the list cannot go stale.

### §5 The dictionary index is its own public image

Mouseion's dictionary index is published as a separate public image and mounted
read-only. It has its own version because it changes separately from Mouseion's
code. It holds only sources that Mouseion's licence review has cleared for
republication.

### §6 Applications join the catalog when they are built

The complete catalog starts with only the projects. Each Application is added by
the ticket that builds it. The placeholder Applications and ConfigMaps are
removed, because they could report healthy while deploying nothing.

## Considered Options

Cluster edge:

- **Cilium Gateway**: chosen, for the reasons in §1.
- **Traefik**: bundled with K3s and running on the original cluster. Keeping it
  would leave a second component handling traffic into the cluster beside
  Cilium, which is needed either way.
- **Caddy**: rejected as a cluster gateway. Its Gateway API controller describes
  itself as a work in progress and last released v0.1.0 in May 2024. Its Ingress
  controller does not use the `HTTPRoute` model that Workload admission depends
  on.

Argo CD configuration:

- **In the Desired-state repository**: the earlier plan. The install creates the
  same ConfigMaps, so they would have two owners.

Readiness command:

- **In the Desired-state repository**: the earlier plan, as a verifier built
  near the end. `BootstrapReady` must be decided before that repository is in
  use, and the gates would have been split across two repositories.

Dictionary index:

- **As part of each Mouseion release**: the earlier plan. It would republish a
  633 MB file whenever the code changed.
