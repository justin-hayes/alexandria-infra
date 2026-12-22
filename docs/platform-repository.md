# Platform repository index

Issue 52 created the private [alexandria-platform](https://github.com/justin-hayes/alexandria-platform)
Desired-state repository. Its `main` branch is protected and requires the
credential-free `validate` pull-request check before promotion.

The nine implementation tickets published there are:

- [16: Reconcile the certificate foundation](https://github.com/justin-hayes/alexandria-platform/issues/1)
- [17: Reconcile External Secrets and Bitwarden stores](https://github.com/justin-hayes/alexandria-platform/issues/2)
- [18: Reconcile the Tailscale Operator](https://github.com/justin-hayes/alexandria-platform/issues/3)
- [19: Serve private application DNS and route the Gateway VIP](https://github.com/justin-hayes/alexandria-platform/issues/4)
- [21: Prove the shared Gateway path with platform-smoke](https://github.com/justin-hayes/alexandria-platform/issues/5)
- [22: Establish Argo CD SSO and platform operator authorization](https://github.com/justin-hayes/alexandria-platform/issues/6)
- [24: Admit the Mouseion Workload boundary without deployment](https://github.com/justin-hayes/alexandria-platform/issues/7)
- [25: Implement the safe platform readiness verifier](https://github.com/justin-hayes/alexandria-platform/issues/8)
- [27: Issue the public wildcard certificate](https://github.com/justin-hayes/alexandria-platform/issues/10)

Same-repository blocking edges are native GitHub issue dependencies. Blockers
that cross `alexandria-infra`, `mouseion`, or the future platform state are
named in the ticket bodies until GitHub can represent both endpoints.
