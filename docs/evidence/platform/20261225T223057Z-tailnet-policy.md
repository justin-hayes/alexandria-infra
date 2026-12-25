# Tailnet policy and the Operator's identity

Live steps for #60 (`EDGE-01` to `EDGE-05`, `EDGE-09`), run from dev01 on
2026-12-25. The policy was applied at 22:30:57Z. The procedure is in
`docs/platform/tailnet-policy.md`. OpenTofu 1.12.6, `tailscale/tailscale` 0.30.0.

## Before

- The policy was Tailscale's default: one grant from `*` to `*` on all ports.
- The tailnet had one member and 10 devices, with no tags, advertised routes,
  Services or split DNS.
- Four devices were shared with two logins outside the tailnet: dev01, mouseion
  and pve with one, alexandria with the other. The default grant opened every
  port on them.

## OpenTofu

- `tailscale_acl.tailnet` was imported before any change.
- Apply: 0 added, 1 changed, 0 destroyed. The next plan showed no changes.
- `state list`: `desec_token_policy.apps_acme_challenge_txt`,
  `desec_token_policy.default` and `tailscale_acl.tailnet`.
- The Tailscale and deSEC administration tokens and the Operator's client secret
  are not in the state file.

## Policy read back from Tailscale

| Source | Destination | Ports |
| --- | --- | --- |
| `group:alexandria-users` | `autogroup:self` | All |
| `group:alexandria-users` | `192.168.0.240/32` | TCP 443 |
| `group:alexandria-users` | `svc:private-dns` | TCP and UDP 53 |
| First login outside the tailnet | dev01 | TCP 22, 3000 |
| First login outside the tailnet | mouseion | TCP 443 |
| First login outside the tailnet | pve | TCP 443, 8006 |
| Second login outside the tailnet | alexandria | TCP 443, 8096 |

- No grant has `*` or an autogroup as its source.
- Automatic approval for `tag:alexandria-platform` covers only
  `192.168.0.240/32` and `svc:private-dns`. No device advertises or has any
  route enabled yet.
- Split DNS is still unset (`{}`).

Tailscale accepted the policy's tests. As a control, its validator rejected a
copy with the old allow-all grant added, and a copy that opened private DNS to
tagged devices. It accepted a copy that opened the Gateway to
`autogroup:shared`, so the tests do not catch that mistake; the runbook says to
check for it by eye.

## Access after the change

- The operator confirmed that SSH to dev01 and Mouseion work over Tailscale from
  a computer and from a phone.
- From dev01, the ports open on alexandria, mouseion and pve were the same before
  and after, out of 22 checked.

## Operator's client

| Item | Value |
| --- | --- |
| Description | `alexandria-k8s-operator` |
| Scopes | `services`, `devices:core`, `auth_keys` |
| Tag | `tag:k8s-operator` |
| Stored in | Bitwarden project `alexandria-platform`, keys `tailscale.operator-oauth.client_id` and `tailscale.operator-oauth.client_secret` |

The stored values were read with the platform machine account and exchanged for a
token. That token got 200 for devices and Services, and 404 for the policy and
DNS nameservers. The administration token gets 200 for all four.

The first check found two Bitwarden secrets named
`tailscale.operator-oauth.client_id`. The operator removed one, and the check
then passed.

## Recovery bundle

`/srv/alexandria-recovery/alexandria-recovery-20261225T224536Z.tar.gz.gpg` was
created and verified, with 10 files. The December monthly copy still predates
`tofu/external/`.

## Not yet proven

- Reaching the Gateway or private DNS over the tailnet, and automatic approval.
  Neither exists yet (alexandria-platform#4, alexandria-platform#13).
- That the logins outside the tailnet are limited to their ports, beyond the
  policy tests.
- Rotating or revoking the Operator's client.
