# Post-migration PlatformReady, NodePort suppression, and recovery bundle

Sanitized live evidence recorded on 2026-12-26 from the trusted control
machine, using the integration branch at
`alexandria-infra` `39ebc5aff02c45b4fc1ce6cde3c9076bb14c3611`.

## NodePort suppression apply

- `tofu fmt` was applied to the git-ignored
  `tofu/external/terraform.tfvars` without changing its declared values;
  `tofu fmt -check -recursive` exits 0 in both `tofu/` and `tofu/external/`.
- From `ansible/` under the heavy queue (`186/final-ops ansible-network`), ran
  `ansible-playbook -i inventory.yml playbooks/bootstrap-network.yml`. Play
  recap: `ok=34 changed=7 unreachable=0 failed=0 skipped=1 rescued=0 ignored=0`
  (exit 0).
- GatewayClass `cilium` has `parametersRef` to `cilium.io` /
  `CiliumGatewayClassConfig` `alexandria-gateway` in `kube-system`, and is
  `Accepted=True` (`reason=Accepted`).
- `CiliumGatewayClassConfig` `kube-system/alexandria-gateway` is
  `Accepted=True` and sets
  `spec.service.allocateLoadBalancerNodePorts: false`.
- Cilium and Cilium Envoy each have 3/3 ready Pods, and all three rollout status
  checks succeeded.
- Gateway `platform-gateway/shared` is `Accepted=True` and `Programmed=True`;
  listener `https` reports `ResolvedRefs=True`, `Accepted=True`, and
  `Programmed=True`, with attached route count 1.

## Legacy NodePort cleanup

- `platform-gateway/cilium-gateway-shared` was confirmed to have
  `allocateLoadBalancerNodePorts: false`, `type: LoadBalancer`, no `nodePort`
  on its port 443, `cilium.io/IPAMRequestSatisfied=True`, and load balancer
  address `192.168.0.240`.
- `platform-dns/private-dns` had legacy `nodePort` values on its UDP and TCP
  port 53 entries. A live JSON patch under the heavy queue
  (`186/final-ops private-dns-nodeport-patch`) removed both `nodePort` fields
  and succeeded (`service/private-dns patched`).
- After the patch, `platform-dns/private-dns` has
  `allocateLoadBalancerNodePorts: false`, `type: LoadBalancer`, no `nodePort`
  on either port, and `TailscaleIngressSvcConfigured=True`; the configured
  private DNS address still matches the live Service address and Tailscale
  split DNS mapping as checked by the `split-dns` gate.
- `platform-gateway/cilium-gateway-shared` likewise has
  `allocateLoadBalancerNodePorts: false`, no `nodePort`, and its
  `cilium.io/IPAMRequestSatisfied=True` status preserved.

## Readiness gates and PlatformReady report

After the changes, the individual gates all exited 0 with `PASS`:
`private-dns`, `gateway`, `gateway-route`, `split-dns`, `smoke-path`, and
`smoke-denials`.

`python3 scripts/verify_platform.py --verdict PlatformReady --context
k3s-ansible --report docs/evidence/platform/` exited 0 with all 11 gates
`PASS` and `PlatformReady: granted` (allowlist empty). The generated report is
`docs/evidence/platform/20261226T121925Z-PlatformReady.md`; it records the UTC
date, duration, source revisions, component pins (including chart versions and
image digests), every gate result, and the final verdict. The report was
checked with `scripts/validate_repository.py identifiers` and `secrets` (both
exit 0) and contains no live tailnet addresses, tailnet names, emails, or
secret material.

## Fresh recovery bundle

- Confirmed `/srv/alexandria-recovery` is mounted from
  `192.168.0.189:/volume1/alexandria-recovery` as `nfs4`.
- From the integration worktree, ran
  `RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery python3
  scripts/recovery_bundle.py create --source-root
  /home/justin/Code/alexandria-infra --passphrase-fd 3` with the passphrase
  supplied only through the protected file descriptor. It exited 0 and created
  and self-verified
  `/srv/alexandria-recovery/alexandria-recovery-20261226T121916Z.tar.gz.gpg`
  (10 files); the existing monthly copy
  `alexandria-recovery-monthly-202612.tar.gz.gpg` was left in place
  (`exists`).
- The explicit `verify --bundle
  /srv/alexandria-recovery/alexandria-recovery-20261226T121916Z.tar.gz.gpg
  --passphrase-fd 3` check exited 0 with
  `Verified: /srv/alexandria-recovery/alexandria-recovery-20261226T121916Z.tar.gz.gpg (10 files)`.
  The bundle covers both OpenTofu roots (`tofu/` and `tofu/external/`) and the
  required external tfvars inputs. No passphrase, secret value, state, or
  tfvars contents were printed or recorded.

No unexpected failures or rollback actions occurred. This file records the
post-migration results; the historical pre-cutover bundle details remain in
[`20261226T090627Z-private-dns.md`](20261226T090627Z-private-dns.md).
