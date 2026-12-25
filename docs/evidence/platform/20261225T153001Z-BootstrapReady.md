# Platform readiness report

- Date: 2026-12-25T15:30:01Z
- Duration: 0.20 s
- Source revisions: alexandria-infra 36248b35b0ef29b0aa5cb1eb4802e99227242bd4
- Component pin K3s: v1.36.8+k3s1
- Component pin Cilium: 1.20.6
- Component pin Gateway API: v1.6.3
- Component pin Argo CD chart: not declared yet
- Component pin Argo CD: not declared yet

## Gates

| Gate | Result | Ticket | Detail |
| --- | --- | --- | --- |
| api-reachable | PASS |  | /readyz returned ok |
| nodes-ready | PASS |  | 3/3 Nodes Ready |
| gateway-crds | PASS |  | 7 standard CRDs at v1.6.3; no others |
| coredns-healthy | PASS |  | deployment/kube-system/coredns available with 1 ready replica |
| cilium-healthy | PASS |  | Cilium, Envoy, operator and Hubble Relay ready; datapath settings match; 3 Nodes covered |
| kube-proxy-replaced | PASS |  | cilium-config replaces kube-proxy and no kube-proxy DaemonSet exists |
| hubble-relay | PASS |  | hubble-relay ready; hubble-peer has 3/3 ready peers |
| legacy-datapath-absent | PASS |  | no Traefik, ServiceLB, Flannel or kube-proxy resources |
| cross-node-connectivity | PASS |  | cross-Node connectivity verified with Cilium 1.20.6 at 2026-12-25T15:26:45Z |
| argocd-healthy | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/62 | Argo CD CRDs missing: applications.argoproj.io, appprojects.argoproj.io |
| repository-scope | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/193 | expected exactly one repository Secret, found 0 |
| root-handoff | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/59 | Argo CD Applications not found |
| ownership-disjoint | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/62 | bootstrap claim v1/ConfigMap/argocd/argocd-cm is missing; bootstrap claim v1/ConfigMap/argocd/argocd-cmd-params-cm is missing; bootstrap claim v1/ConfigMap/argocd/argocd-rbac-cm is missing |

## Final verdict

- BootstrapReady: withheld
