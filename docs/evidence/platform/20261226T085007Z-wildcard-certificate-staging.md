# Wildcard certificate staging evidence

Staging phase of platform ticket #10 (`EDGE-06` to `EDGE-08`), recorded on
2026-12-26 before merging the production Issuer change.

## Staging delivery

- Platform pull request #23 merged (squash `b95d61f`) on 2026-12-25; the
  required `validate` check passed (run `51865712798`).
- Certificate `platform-gateway/wildcard-apps` observed `Ready=True` at
  `2026-12-26T08:50:07Z`.
- Issuer: `letsencrypt-staging`
  (`https://acme-staging-v02.api.letsencrypt.org/directory`), namespaced in
  `platform-gateway`.
- `spec.dnsNames`: `*.apps.justinhayes.me`; Secret target:
  `wildcard-apps-tls`; `status.notAfter`: `2027-02-28T07:51:29Z`.
- Order: valid; ExternalSecret `platform-gateway/desec-token`: Ready;
  webhook Deployment: 1/1 ready replicas.
- No `ClusterIssuer` exists; the only ACME solver is the deSEC DNS-01
  webhook solver.

## Webhook Secret access

Verified read-only as ServiceAccount
`desec-webhook-cert-manager-desec-webhook` in namespace `cert-manager`:

| Secret in `platform-gateway` | `get` allowed |
| --- | --- |
| `desec-io-token` | yes |
| `other-secret` | no |
| `letsencrypt-staging-account-key` | no |
| `wildcard-apps-tls` | no |

## Next step

The production Issuer switch and the `wildcard-certificate` readiness gate
follow in the second pull request. Production issuance, the production
Certificate Ready record, and secret-deletion reissue verification remain
pending that merge.
