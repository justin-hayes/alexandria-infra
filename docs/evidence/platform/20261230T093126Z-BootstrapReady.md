# Platform readiness report

- Date: 2026-12-30T09:31:26Z
- Duration: 60.77 s
- Source revisions: alexandria-infra fa3106d3682090f6d994d2c05ac807a359290c7f; alexandria-platform 512d6a114a8ad4a9fe7031f051d71e536019166a
- Component pin Talos: 1.15.0
- Component pin Kubernetes: 1.36.8
- Component pin Cilium: 1.20.6
- Component pin Gateway API: v1.6.3
- Component pin Argo CD chart: 10.20.14
- Component pin Argo CD: v3.6.7
- Component pin cert-manager chart: v1.22.0
- Component pin External Secrets chart: 3.0.0
- Component pin cert-manager-desec-webhook chart: 2.0.2
- Component pin Tailscale Operator chart: 1.106.6
- Component pin kube-prometheus-stack chart: 96.11.2
- Component pin CoreDNS image: registry.k8s.io/coredns/coredns:v1.15.0@sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26
- Component pin agnhost image: registry.k8s.io/e2e-test-images/agnhost:2.53@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85

## Gates

| Gate | Result | Ticket | Detail |
| --- | --- | --- | --- |
| api-reachable | PASS |  | /readyz returned ok |
| nodes-ready | PASS |  | 3/3 Nodes Ready |
| gateway-crds | PASS |  | 7 standard CRDs at v1.6.3; no others |
| coredns-healthy | PASS |  | deployment/kube-system/coredns available with 1 ready replica |
| cilium-healthy | PASS |  | Cilium, Envoy, operator and Hubble Relay ready; datapath and Gateway settings match; 3 Nodes covered |
| kube-proxy-replaced | PASS |  | cilium-config replaces kube-proxy and no kube-proxy DaemonSet exists |
| hubble-relay | PASS |  | hubble-relay ready; hubble-peer has 3/3 ready peers |
| legacy-datapath-absent | PASS |  | no Traefik, ServiceLB, Flannel or kube-proxy resources |
| cross-node-connectivity | PASS |  | cross-Node connectivity verified with Cilium 1.20.6 at 2026-12-28T14:25:35Z; current Cilium agent health and endpoints are ready |
| argocd-healthy | PASS |  | Argo CD CRDs, controllers and argocd-cm are present and ready |
| repository-scope | PASS |  | [admin context alexandria-talos] one repository Secret with only the declared GitHub App keys and IDs; GitHub accepts its key for the installation, limited to selected repositories with read access to contents and metadata; the root Appl... |
| root-handoff | PASS |  | root Application declared and observed sync match clusters/homelab on main; Synced and Healthy; platform and mouseion projects exist |
| ownership-disjoint | PASS |  | [admin context alexandria-talos] 10 bootstrap resource claims exist without Argo CD tracking metadata |
| node-firewall | PASS |  | 192.168.0.10 answers required 6443, 50000; 192.168.0.11 answers required 50000; 192.168.0.12 answers required 50000; forbidden ports did not answer |

## Final verdict

- BootstrapReady: granted
