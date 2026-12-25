# Platform repository index

Issue 52 created the private [alexandria-platform](https://github.com/justin-hayes/alexandria-platform)
Desired-state repository. Its `main` branch is protected and requires the
credential-free `validate` pull-request check before promotion.

It holds the projects, the child Applications, and Argo CD's route. Ansible in
this repository owns Argo CD's configuration, and the readiness command lives
here too ([ADR 0008](adr/0008-cilium-gateway-and-readiness-command.md) §3 and
§4). An Application joins the catalog when it is built (§6).

## Specs

The work is described by these specs:

- [#185: Rebuild the cluster on Cilium and hand it to Argo CD](https://github.com/justin-hayes/alexandria-infra/issues/185)
- [#186: Serve cluster apps over private HTTPS](https://github.com/justin-hayes/alexandria-infra/issues/186)
- [#187: Give the operator safe access to Argo CD and the cluster](https://github.com/justin-hayes/alexandria-infra/issues/187)
- [justin-hayes/mouseion#4422: Publish Mouseion as versioned images and a chart](https://github.com/justin-hayes/mouseion/issues/4422)
- [#188: Prepare the cluster to receive Mouseion](https://github.com/justin-hayes/alexandria-infra/issues/188)

## Platform tickets

The open tickets in `alexandria-platform` are:

- [1: Install cert-manager and the internal certificate for Bitwarden's SDK server](https://github.com/justin-hayes/alexandria-platform/issues/1)
- [2: Install External Secrets with the platform secret store](https://github.com/justin-hayes/alexandria-platform/issues/2)
- [3: Install the Tailscale Operator](https://github.com/justin-hayes/alexandria-platform/issues/3)
- [4: Serve private DNS for app names](https://github.com/justin-hayes/alexandria-platform/issues/4)
- [5: Prove the private path with platform-smoke](https://github.com/justin-hayes/alexandria-platform/issues/5)
- [6: Sign in to Argo CD with GitHub](https://github.com/justin-hayes/alexandria-platform/issues/6)
- [7: Create the Mouseion namespace and its limits](https://github.com/justin-hayes/alexandria-platform/issues/7)
- [8: Pin the Mouseion release and pass MouseionOnboardingReady](https://github.com/justin-hayes/alexandria-platform/issues/8)
- [10: Issue the wildcard certificate](https://github.com/justin-hayes/alexandria-platform/issues/10)
- [11: Add the Mouseion secret store](https://github.com/justin-hayes/alexandria-platform/issues/11)
- [12: Create the shared Gateway](https://github.com/justin-hayes/alexandria-platform/issues/12)
- [13: Route the Gateway address to the tailnet](https://github.com/justin-hayes/alexandria-platform/issues/13)
- [14: Create the read-only cluster role](https://github.com/justin-hayes/alexandria-platform/issues/14)
- [15: Allow only the connections Mouseion needs](https://github.com/justin-hayes/alexandria-platform/issues/15)
- [16: Provide Mouseion's storage and secrets](https://github.com/justin-hayes/alexandria-platform/issues/16)

GitHub's native parent and blocking links are authoritative, including those
that cross repositories. This index does not repeat them.
