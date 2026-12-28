# Platform readiness report

- Date: 2026-12-28T09:17:05Z
- Duration: 43.11 s
- Source revisions: alexandria-infra 03c70cf39425eb3275113d4516bf2a8f0f30a36a; alexandria-platform a4534a68b1f3ef22dffcef0e7727f839200f99ab
- Mouseion release probed: alexandria-platform a4534a68b1f3ef22dffcef0e7727f839200f99ab; chart 2.1.0 sha256:bc3ed4ed4a6d1d6d5bd43086531ff0eebd60943b03d9b7362d5dcad4712fc0a5; web sha256:e42e3c84eaf77805736e32350f6a421cbe70aef10d9c75e79bba9436da357707; nlp sha256:0382d16617adef9c0bb5118a48d1997923ee39d0e5b94b403e1b69c34d261952; dictionary 14-2026-10-30 sha256:0e80d9c7d2a07834f3121dbadd3ba275e7261938bab36723aca3925167dfc21f
- Component pin K3s: v1.36.8+k3s1
- Component pin Cilium: 1.20.6
- Component pin Gateway API: v1.6.3
- Component pin Argo CD chart: 10.20.14
- Component pin Argo CD: v3.6.7
- Component pin cert-manager chart: v1.22.0
- Component pin External Secrets chart: 3.0.0
- Component pin cert-manager-desec-webhook chart: 2.0.2
- Component pin Tailscale Operator chart: 1.106.6
- Component pin CoreDNS image: registry.k8s.io/coredns/coredns:v1.15.0@sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26
- Component pin agnhost image: registry.k8s.io/e2e-test-images/agnhost:2.53@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85

## Gates

| Gate | Result | Ticket | Detail |
| --- | --- | --- | --- |
| certificates-internal | PASS |  | cert-manager is available and certificate external-secrets/bitwarden-tls-certs is Ready |
| store-platform | PASS |  | deployment/external-secrets/bitwarden-sdk-server is available; ClusterSecretStore bitwarden-platform is Ready and ExternalSecret external-secrets/platform-canary synced within the last two hours |
| store-mouseion | PASS |  | deployment/external-secrets/bitwarden-sdk-server is available; ClusterSecretStore bitwarden-mouseion is Ready and ExternalSecret external-secrets/mouseion-canary synced within the last two hours |
| wildcard-certificate | PASS |  | Certificate platform-gateway/wildcard-apps is Ready, covers *.apps.justinhayes.me, has at least 21 days remaining, and uses production Issuer letsencrypt-production |
| tailscale-operator | PASS |  | [admin context k3s-ansible] deployment/tailscale/operator is available; tailnet device tailscale-operator joined with only tag:k8s-operator and no advertised or enabled routes |
| private-dns | PASS |  | platform-dns/private-dns answers x.apps.justinhayes.me A 192.168.0.240 TTL 300 authoritative over UDP and TCP; AAAA NODATA; example.com REFUSED |
| gateway | PASS |  | Gateway platform-gateway/shared is Accepted and Programmed for the current generation; every current listener has ResolvedRefs; only address 192.168.0.240 |
| gateway-route | PASS |  | [admin context k3s-ansible] HTTPS x.apps.justinhayes.me via 192.168.0.240:443 returned 404 with a verified certificate; port 80 does not accept connections; route uses tailscale0; cluster advertises and enables only 192.168.0.240/32 |
| split-dns | PASS |  | configured private DNS address matches live Service address and the effective Tailscale split DNS mapping for apps.justinhayes.me; system resolver returns 192.168.0.240 for x.apps.justinhayes.me; justinhayes.me and example.com resolve to... |
| smoke-path | PASS |  | system resolver smoke.apps.justinhayes.me returned 192.168.0.240; HTTPS with a verified certificate reached back Pod back-8554c498b-t6jjc on Node node02 from front Pod front-5cdb4bbbb-jm9t8 on Node node03 |
| smoke-denials | PASS |  | system resolver smoke.apps.justinhayes.me returned 192.168.0.240; allowed /dial reached back Pod back-8554c498b-t6jjc; denials to 1.1.1.1:443 and back port 8081 failed at network layer; port 80 on 192.168.0.240 does not accept connections |
| readonly-role | PASS |  | [admin context k3s-ansible] user alexandria-readonly is allowed all 133 read actions and refused all 290 excluded actions; only ClusterRoleBinding alexandria-readonly names it, and no RoleBinding names every user |
| argocd-sso | PASS |  | HTTPS argocd.apps.justinhayes.me with a verified certificate negotiates HTTP/2, serves Argo CD with the Dex GitHub connector, answers the CLI's gRPC-web call and refuses an anonymous API call with 401; the live policy and Dex session lim... |
| argocd-local-access | PASS |  | [admin context k3s-ansible] anonymous API request refused; web terminal and local logins off; no local account, administrator password or token, initial password Secret, project role or project token |
| readonly-credential | PASS |  | listed Pods and read a log; all 10 forbidden requests refused; certificate expires 2027-01-26T09:24:50Z |
| metrics | PASS |  | metrics API Available with CPU and memory for 3 Nodes |
| storage | PASS |  | deployment/local-path-storage/local-path-provisioner available with 1 ready and available replica; local-path is the only default StorageClass with provisioner rancher.io/local-path |
| mouseion-boundary | PASS |  | [admin context k3s-ansible] Application mouseion-boundary owns Namespace mouseion, admitted without Gateway access, with the declared labels, quota, container limits, tokenless ServiceAccount and default deny; dry runs were refused by Po... |
| mouseion-bindings | PASS |  | [admin context k3s-ansible] the 9 declared Cilium policies in mouseion allow exactly the declared 15 connections and no cluster-wide policy exists; ConfigMap alexandria-ca holds the repository CA, which verifies postgres.infra.justinhaye... |
| mouseion-inputs | PASS |  | ExternalSecrets mouseion-database and mouseion-object-store synced within the last two hours; claims mouseion-stanza (10Gi) and mouseion-huggingface (5Gi) exist with class local-path |
| mouseion-release | PASS |  | [admin context k3s-ansible] each of 3 Nodes pulled the web, NLP and dictionary images by digest with no pull secret; the probe Pods are gone; no Application uses the mouseion project and mouseion has no Deployment |

## Final verdict

- MouseionOnboardingReady: granted
