# Platform readiness report

- Date: 2026-12-31T16:20:43Z
- Duration: 34.41 s
- Source revisions: alexandria-infra 126c7dc6c83750b4e334e05d1ca0cafd93eed0da; alexandria-platform 6ca8fdc06d24fe7171e2245056c447598972d1a8
- Mouseion release probed: alexandria-platform 6ca8fdc06d24fe7171e2245056c447598972d1a8; chart 0.0.0-main.6.1 sha256:f947adeba6a25739e7b0325d56e64e3c51328640e2436370716835b04e9a853c; web sha256:9b05475964f7aa3ce28259480738e5d8aa7167b60848581f6066c9dbcb07cd17; nlp sha256:1fb119aafc639e9cfe3c8252e32b220f2083cf17d2ebf63c3007e8b729f4fe5e; dictionary 14-2026-10-30 sha256:0e80d9c7d2a07834f3121dbadd3ba275e7261938bab36723aca3925167dfc21f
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
| certificates-internal | PASS |  | cert-manager is available and certificate external-secrets/bitwarden-tls-certs is Ready |
| store-platform | PASS |  | deployment/external-secrets/bitwarden-sdk-server is available; ClusterSecretStore bitwarden-platform is Ready and ExternalSecret external-secrets/platform-canary synced within the last two hours |
| store-mouseion | PASS |  | deployment/external-secrets/bitwarden-sdk-server is available; ClusterSecretStore bitwarden-mouseion is Ready and ExternalSecret external-secrets/mouseion-canary synced within the last two hours |
| wildcard-certificate | PASS |  | Certificate platform-gateway/wildcard-apps is Ready, covers *.apps.justinhayes.me, has at least 21 days remaining, and uses production Issuer letsencrypt-production |
| tailscale-operator | PASS |  | [admin context alexandria-talos] deployment/tailscale/operator is available; tailnet device tailscale-operator joined with only tag:k8s-operator and no advertised or enabled routes |
| private-dns | PASS |  | platform-dns/private-dns answers x.apps.justinhayes.me A 192.168.0.240 TTL 300 authoritative over UDP and TCP; AAAA NODATA; example.com REFUSED |
| gateway | PASS |  | Gateway platform-gateway/shared is Accepted and Programmed for the current generation; every current listener has ResolvedRefs; only address 192.168.0.240 |
| gateway-route | PASS |  | [admin context alexandria-talos] HTTPS x.apps.justinhayes.me via 192.168.0.240:443 returned 404 with a verified certificate; port 80 does not accept connections; route uses tailscale0; cluster advertises and enables only 192.168.0.240/32 |
| split-dns | PASS |  | configured private DNS address matches live Service address and the effective Tailscale split DNS mapping for apps.justinhayes.me; system resolver returns 192.168.0.240 for x.apps.justinhayes.me; justinhayes.me and example.com resolve to... |
| smoke-path | PASS |  | system resolver smoke.apps.justinhayes.me returned 192.168.0.240; HTTPS with a verified certificate reached back Pod back-8554c498b-d7tzn on Node node01 from front Pod front-5cdb4bbbb-7rxmq on Node node02 |
| smoke-denials | PASS |  | system resolver smoke.apps.justinhayes.me returned 192.168.0.240; allowed /dial reached back Pod back-8554c498b-d7tzn; denials to 1.1.1.1:443 and back port 8081 failed at network layer; port 80 on 192.168.0.240 does not accept connections |
| readonly-role | PASS |  | [admin context alexandria-talos] user alexandria-readonly is allowed all 133 read actions and refused all 290 excluded actions; only ClusterRoleBinding alexandria-readonly names it, and no RoleBinding names every user |
| argocd-sso | PASS |  | HTTPS argocd.apps.justinhayes.me with a verified certificate negotiates HTTP/2, serves Argo CD with the Dex GitHub connector, answers the CLI's gRPC-web call and refuses an anonymous API call with 401; the live policy and Dex session lim... |
| argocd-local-access | PASS |  | [admin context alexandria-talos] anonymous API request refused; web terminal and local logins off; no local account, administrator password or token, initial password Secret, project role or project token |
| readonly-credential | PASS |  | listed Pods and read a log; all 10 forbidden requests refused; certificate expires 2027-01-27T14:27:10Z |
| metrics | PASS |  | metrics API Available with CPU and memory for 3 Nodes |
| storage | PASS |  | deployment/local-path-storage/local-path-provisioner available with 1 ready and available replica; local-path is the only default StorageClass with provisioner rancher.io/local-path |
| grafana-access | PASS |  | system resolver grafana.apps.justinhayes.me returned 192.168.0.240; HTTPS grafana.apps.justinhayes.me with a verified certificate answers /api/health with 200 and refuses anonymous /api/search with 401 |
| mouseion-bindings | PASS |  | [admin context alexandria-talos] the 9 declared Cilium policies in mouseion allow exactly the declared 16 connections and no cluster-wide policy exists; ConfigMap alexandria-ca holds the repository CA, which verifies postgres.infra.justi... |
| mouseion-inputs | PASS |  | ExternalSecrets mouseion-database and mouseion-object-store and mouseion-llm synced within the last two hours; claims mouseion-stanza (10Gi) and mouseion-huggingface (5Gi) exist with class local-path |
| mouseion-active | PASS |  | [admin context alexandria-talos] Application mouseion-boundary owns Namespace mouseion, active with Gateway access, with the declared labels, quota, container limits, tokenless ServiceAccount and default deny; dry runs were refused by Po... |
| mouseion-deployed | PASS |  | Application mouseion in project mouseion is Synced and Healthy; claims mouseion-stanza and mouseion-huggingface Bound; Running web and NLP Pods run pinned images at matching observed digests; web mounts the pinned dictionary image read-only |
| mouseion-serving | PASS |  | system resolver mouseion.apps.justinhayes.me returned 192.168.0.240; HTTPS mouseion.apps.justinhayes.me/login via 192.168.0.240:443 returned 200 with a verified certificate |
| mouseion-alert | PASS |  | ExternalSecret argocd/argocd-notifications-healthchecks is Ready; configmap/argocd-notifications-cm holds the healthchecks webhook, both Mouseion triggers, their templates and one global subscription; deployment/argocd/argocd-notificatio... |

## Final verdict

- MouseionReady: granted
