# Platform readiness report

- Date: 2026-12-25T15:59:48Z
- Duration: 0.23 s
- Source revisions: alexandria-infra 4f954d5916d0450cc2aa20ca38630a5a89fba012
- Component pin K3s: v1.36.8+k3s1
- Component pin Cilium: 1.20.6
- Component pin Gateway API: v1.6.3
- Component pin Argo CD chart: 10.20.14
- Component pin Argo CD: v3.6.7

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
| argocd-healthy | PASS |  | Argo CD CRDs, controllers and argocd-cm are present and ready |
| repository-scope | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/193 | expected exactly one repository Secret, found 0 |
| root-handoff | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/59 | expected exactly one Application in the default project, found 0; AppProject platform missing; AppProject mouseion missing |
| ownership-disjoint | PASS |  | 3 bootstrap resource claims exist without Argo CD tracking metadata |

## Final verdict

- BootstrapReady: withheld
