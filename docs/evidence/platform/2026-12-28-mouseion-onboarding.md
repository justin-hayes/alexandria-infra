# Mouseion onboarding readiness

Live evidence for [justin-hayes/alexandria-infra#188](https://github.com/justin-hayes/alexandria-infra/issues/188)
and its platform tickets (#7, #15, #16, #8). All times are UTC on 2026-12-28.

## Revisions

| Repository | Revision | Change |
| --- | --- | --- |
| `alexandria-platform` | `a4534a68b1f3ef22dffcef0e7727f839200f99ab` (PR #61) | Mouseion boundary, policies, CA ConfigMap, claims, ExternalSecrets, release metadata and values |
| `alexandria-infra` | `03c70cf39425eb3275113d4516bf2a8f0f30a36a` | Mouseion readiness gates plus final-review fixes |

Mouseion release `2.1.0`: chart `sha256:bc3ed4ed4a6d1d6d5bd43086531ff0eebd60943b03d9b7362d5dcad4712fc0a5`,
web `sha256:e42e3c84eaf77805736e32350f6a421cbe70aef10d9c75e79bba9436da357707`,
nlp `sha256:0382d16617adef9c0bb5118a48d1997923ee39d0e5b94b403e1b69c34d261952`,
dictionary `14-2026-10-30` `sha256:0e80d9c7d2a07834f3121dbadd3ba275e7261938bab36723aca3925167dfc21f`.

## Times

| Time | Event |
| --- | --- |
| 09:12:19 | Platform PR #61 merged (`a4534a68`) |
| 09:15:18 | Argo CD root Synced at `a4534a68`; `mouseion-boundary` Synced and Healthy |
| 09:15:36 to 09:16:27 | `mouseion-release` gate: probe Pods pulled all three images by digest on all three Nodes |
| 09:16:32 to 09:17:05 | `PlatformReady` verdict and report |
| 09:17:05 to 09:17:48 | `MouseionOnboardingReady` verdict and report |
| 09:18 to 09:21 | `mouseion-bindings` live Hubble probes |
| 09:21 to 09:22 | Temporary probe Pods deleted and removal confirmed |

## Gates and verdicts

| Gate or verdict | Result |
| --- | --- |
| `mouseion-boundary` | PASS |
| `mouseion-bindings` | PASS |
| `mouseion-inputs` | PASS |
| `mouseion-release` | PASS |
| `PlatformReady` | granted, all 17 gates PASS |
| `MouseionOnboardingReady` | granted, all 21 gates PASS |

Generated reports:

- [`20261228T091632Z-PlatformReady.md`](20261228T091632Z-PlatformReady.md)
- [`20261228T091705Z-MouseionOnboardingReady.md`](20261228T091705Z-MouseionOnboardingReady.md)

## Live checks by ticket

### #7 — Mouseion namespace and limits

- `mouseion-boundary` passed: Application `mouseion-boundary` owns the Namespace,
  which is `admitted` with no Gateway label, the declared labels, quota, container
  limits and tokenless ServiceAccount; the default-deny policy is present.
- Server-side dry runs were refused for a privileged Pod (Pod Security) and a
  5-CPU container (container limit); a compliant restricted Pod with defaults was
  admitted, and the ServiceAccount access reviews were denied except defaults.
- `kubectl auth can-i --list --as=system:serviceaccount:mouseion:mouseion -n mouseion`
  listed only the default self-subject review creates and non-resource discovery
  URLs; no resource permission was listed.

### #15 — Allowed connections and trust

Temporary Pods with the chart's `web` and `nlp` labels, and one with neither
label, ran on `node02` in namespace `mouseion`. Hubble observed:

| Source | Destination | Hubble verdict |
| --- | --- | --- |
| web Pod | `192.168.0.15:5432` | `policy-verdict L3-L4 EGRESS ALLOWED`, `to-network FORWARDED` |
| web Pod | `192.168.0.15:22` | `EGRESS DENIED`, `Policy denied DROPPED` |
| web Pod | `192.168.0.1:443` | `EGRESS DENIED`, `Policy denied DROPPED` |
| web Pod | `1.1.1.1:443` | `EGRESS DENIED`, `Policy denied DROPPED` |
| unlabelled Pod | `1.1.1.1:443`, `192.168.0.16:443` | `EGRESS DENIED`, `Policy denied DROPPED` |
| nlp Pod | `huggingface.co:443`, `raw.githubusercontent.com:443` | `EGRESS ALLOWED`, `to-network FORWARDED` |
| nlp Pod | `1.1.1.1:443` | `EGRESS DENIED`, `Policy denied DROPPED` |

- The web Pod's connection to `192.168.0.15:5432` timed out at the `db01` firewall
  as expected (the Nodes are not yet admitted, per `DATA-04`); Cilium forwarded it
  by policy.
- The web Pod's lookup of `huggingface.co` was refused; its allowed hostname
  `raw.githubusercontent.com` connected.
- The nlp Pod downloaded one file from `huggingface.co` (HTTP 200, 64 bytes read);
  its TCP connection to `raw.githubusercontent.com:443` succeeded.
- `mouseion-bindings` passed: the exact named policy set allows the declared
  connections with no cluster-wide policy; ConfigMap `alexandria-ca` holds the
  repository public CA, which verifies the TLS chain and name served at
  `postgres.infra.justinhayes.me:5432` and `s3.infra.justinhayes.me:443`.
- All temporary Pods were deleted; none remain. `validate_repository.py all` passed.

### #16 — Storage and secrets

- `mouseion-inputs` passed: ExternalSecrets `mouseion-database` and
  `mouseion-object-store` are Ready (`SecretSynced`, refreshed 09:15:07Z) and
  claims `mouseion-stanza` (10Gi) and `mouseion-huggingface` (5Gi) exist with
  class `local-path`, `ReadWriteOnce`, and the disposable label.
- Both claims are `Pending` as expected; Application `mouseion-boundary` is
  Synced and Healthy while they are pending.

### #8 — Pinned release and onboarding readiness

- `mouseion-release` passed: each of the three Nodes pulled the web, nlp and
  dictionary images by digest with no pull secret; the probe Pods were removed
  and confirmed gone; no Application uses the `mouseion` project and namespace
  `mouseion` has no Deployment.
- Anonymous OCI manifest `HEAD` requests from the control machine returned HTTP
  200 with matching digests for the chart, web, nlp and dictionary pins.
- No registry credential path was present: rendered platform checks reject
  `imagePullSecrets` and registry Secret documents; the ServiceAccount and probe
  Pods carry no `imagePullSecrets`; the Argo repository scope check passed.
- `PlatformReady` and `MouseionOnboardingReady` were granted with empty allowlist
  sections and the reports above were generated directly by the readiness command.

## Final state

- Namespace `mouseion`: `admitted`, no Gateway label, no Mouseion Application, no
  Workload Deployment; two Pending cache claims and two synced ExternalSecrets.
- Readiness allowlist: empty objects for `BootstrapReady`, `PlatformReady` and
  `MouseionOnboardingReady`.
- No temporary probe Pods or namespaces remain.
