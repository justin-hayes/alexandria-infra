# Platform readiness report

- Date: 2026-12-25T13:30:59Z
- Duration: 0.55 s
- Source revisions: alexandria-infra e30b1a3edc75f7680d322b843d279ad926899de7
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
| gateway-crds | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/192 | unexpected listenersets; bundle version is not v1.6.3 for backendtlspolicies, gatewayclasses, gateways, grpcroutes, httproutes, referencegrants (and 1 more) |
| coredns-healthy | PASS |  | deployment/kube-system/coredns available with 1 ready replica |
| cilium-healthy | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/192 | daemonset/kube-system/cilium missing; daemonset/kube-system/cilium-envoy missing; deployment/kube-system/cilium-operator missing; deployment/kube-system/hubble-relay missing; configmap/kube-system/cilium-config missing |
| kube-proxy-replaced | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/192 | configmap/kube-system/cilium-config missing |
| hubble-relay | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/192 | deployment/kube-system/hubble-relay missing; hubble-peer has 0/3 ready peers |
| legacy-datapath-absent | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/192 | 27 forbidden resources remain: crd/accesscontrolpolicies.hub.traefik.io, crd/aiservices.hub.traefik.io, crd/apiauths.hub.traefik.io, crd/apibundles.hub.traefik.io, crd/apicatalogitems.hub.traefik.io, crd/apiplans.hub.traefik.io (and 21 m... |
| cross-node-connectivity | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/192 | configmap/kube-system/alexandria-bootstrap-verified missing |
| argocd-healthy | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/62 | Argo CD CRDs missing: applications.argoproj.io, appprojects.argoproj.io |
| repository-scope | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/193 | expected exactly one repository Secret, found 0 |
| root-handoff | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/59 | Argo CD Applications not found |
| ownership-disjoint | FAIL | https://github.com/justin-hayes/alexandria-infra/issues/62 | bootstrap claim v1/ConfigMap/argocd/argocd-cm is missing; bootstrap claim v1/ConfigMap/argocd/argocd-cmd-params-cm is missing; bootstrap claim v1/ConfigMap/argocd/argocd-rbac-cm is missing |

## Final verdict

- BootstrapReady: withheld
