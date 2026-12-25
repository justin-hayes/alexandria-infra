# Platform readiness report

- Date: 2026-12-25T18:08:15Z
- Duration: 0.58 s
- Source revisions: alexandria-infra f12a0a7c5bf1b0e42ec52c0f4446282d374a46ef; alexandria-platform 93ea104cd3d0822211ce684bd0d913f62076842b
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
| cross-node-connectivity | PASS |  | cross-Node connectivity verified with Cilium 1.20.6 at 2026-12-25T15:26:45Z; current Cilium agent health and endpoints are ready |
| argocd-healthy | PASS |  | Argo CD CRDs, controllers and argocd-cm are present and ready |
| repository-scope | PASS |  | one repository Secret with only the declared GitHub App keys and IDs; connection state Successful |
| root-handoff | PASS |  | root Application declared and observed sync match clusters/homelab on main; Synced and Healthy; platform and mouseion projects exist |
| ownership-disjoint | PASS |  | 9 bootstrap resource claims exist without Argo CD tracking metadata |

## Final verdict

- BootstrapReady: granted
