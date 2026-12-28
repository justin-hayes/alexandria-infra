# Route the Gateway address to the tailnet

This runbook operates and verifies the Tailscale Connector that advertises only
the shared Gateway address `192.168.0.240/32` to the tailnet. It covers
`EDGE-01`, `EDGE-02`, `EDGE-03`, `NET-08`, and `LIFE-11`.

Run live checks from the trusted control machine. The canonical checkout is
`/home/justin/Code/alexandria-infra`. The Connector itself is desired state in
`alexandria-platform` and is reconciled by Argo CD; no live edit is
authoritative. Tailscale grants network reachability only. Traffic follows `tailnet client -> Tailscale Connector -> 192.168.0.240 ->
Cilium Envoy -> HTTPRoute backend`; Tailscale L7 ingress is not in this path
(`EDGE-01`). The Connector keeps Tailscale's default subnet-router SNAT, so
source addresses and Envoy forwarding headers observed at Cilium/Envoy are
addresses after SNAT, not the original client address; they are diagnostic data
only and are never interpreted as tailnet user identity (`NET-08`).

## Prerequisites

- The Tailscale Operator chart `1.106.6` is reconciled in the `tailscale`
  namespace, with `tag:k8s-operator` as the operator tag, proxies defaulting to
  `tag:alexandria-platform`, and its connector CRDs installed. The operator owns
  the `tag:alexandria-platform` tag.
- The tailnet policy from `docs/platform/tailnet-policy.md` is applied: its
  `autoApprovers.routes` grants `192.168.0.240/32` only to
  `tag:alexandria-platform`, and its grants allow `group:alexandria-users` to
  reach `192.168.0.240` on TCP 443 only.
- The shared Gateway `platform-gateway/shared` from #12 is Accepted,
  Programmed, and ResolvedRefs at `192.168.0.240`, and its wildcard certificate
  `platform-gateway/wildcard-apps-tls` is Ready for `*.apps.justinhayes.me`.
- The Ansible-installed Cilium GatewayClass `cilium` uses the
  `CiliumGatewayClassConfig` `kube-system/alexandria-gateway` with
  `allocateLoadBalancerNodePorts: false`, so the generated shared Gateway
  Service has no LAN-reachable NodePort entry path.
- The `alexandria-platform` `main` branch includes the `tailnet-route`
  Application and `components/tailnet-route`, and the `platform` AppProject
  allows the cluster-scoped `Connector` and `ProxyClass` kinds.
- The `tailscale/operator-oauth` Secret exists from #3 with `client_id` and
  `client_secret` from the Bitwarden keys
  `tailscale.operator-oauth.client_id` and
  `tailscale.operator-oauth.client_secret`, for the readiness gate's read-only
  Tailscale API query.
- `kubectl` with the admin context `alexandria-talos`, `curl`, `jq`, and `ip` on
  the control machine.
- Owner or Admin access to the [Tailscale admin console](https://console.tailscale.com/admin)
  and a short-lived Tailscale API access token, supplied only as
  `TAILSCALE_API_KEY` in the shell, for read-only route inspection.
- Linux tailnet clients that need the route, including the trusted control
  machine, require the one-time client-local preference
  `tailscale set --accept-routes` (documented by ticket #13; it makes no
  cluster or per-application configuration change). Mobile and desktop
  Tailscale clients accept advertised subnet routes according to their own
  client UI/settings behavior; open the Tailscale client on the device and
  confirm the Gateway route is accepted.
- A session on the trusted control machine that does not depend on Tailscale,
  such as SSH to `192.168.0.100`, while changing the route. Pod deletion
  resilience checks are live cluster mutations and are queued with the change
  window.
- The recovery share and bundle passphrase, as in
  `docs/platform/recovery-bundle.md`, for the retained evidence record.
- The [read-only credential](readonly-credential.md), issued and unexpired: the
  readiness commands here run without `--context`.

## Authoritative inputs

- `alexandria-platform` `components/tailnet-route/connector.yaml`: the
  cluster-scoped Tailscale `Connector` `gateway-route`. It sets `replicas: 2`,
  `hostnamePrefix: gateway-route`, `tags: [tag:alexandria-platform]`,
  `proxyClass: gateway-route`, and `subnetRouter.advertiseRoutes:
  [192.168.0.240/32]`. It does not disable source NAT: subnet routers keep
  Tailscale's default SNAT, and no ProxyClass or operator setting changes it.
- `alexandria-platform` `components/tailnet-route/proxyclass.yaml`: the
  cluster-scoped `ProxyClass` `gateway-route`. Its required pod anti-affinity
  matches the Connector's `tailscale.com/parent-resource: gateway-route` and
  `tailscale.com/parent-resource-type: connector` Pod labels on
  `kubernetes.io/hostname`, so the two replicas run on different Nodes.
- `alexandria-platform` `clusters/homelab/applications/tailnet-route.yaml`:
  the `tailnet-route` Application in the `platform` project,
  `Prune=confirm`, sync wave `6`, destination namespace `tailscale`. Tailscale
  Operator 1.106.6 declares `Connector` and `ProxyClass` cluster-scoped, so the
  manifests have no `metadata.namespace`; the Application destination remains
  `tailscale`, where the operator creates the Connector StatefulSet and Pods.
- `tofu/external/tailnet.tf`: the tailnet policy from #60, including the
  `autoApprovers.routes` entry for `tag:alexandria-platform` only
  `192.168.0.240/32` and the `group:alexandria-users` TCP 443 grant. Platform
  manifests never change this policy; #61 owns split DNS and #60 owns the
  grants.
- `platform-gateway/shared` Gateway spec and `platform-gateway/wildcard-apps`
  Certificate status from #12 and #10: one HTTPS listener on 443 for
  `*.apps.justinhayes.me` and no port 80 listener.
- One-time Linux client route-acceptance preference:
  `tailscale set --accept-routes` (stored as `RouteAll: true` in tailscaled
  preferences). Without it, a Linux client still sees the tailnet route as
  advertised and approved but does not install `192.168.0.240/32`. Mobile and
  desktop clients use their own Tailscale client UI/settings for advertised
  subnet routes; confirm acceptance on the device rather than assuming a
  preference.
- The `scripts/verify_platform.py` `gateway-route` gate constants: HTTPS GET
  `https://x.apps.justinhayes.me/` to `192.168.0.240:443` with system trust and
  hostname verification, expected HTTP 404; TCP connect to `192.168.0.240:80`
  expected not to accept connections (a refused, timed-out, host-unreachable,
  or network-unreachable attempt passes); Tailscale API devices query
  requiring at least one `gateway-route` Connector device (tagged
  `tag:alexandria-platform` with hostname prefix `gateway-route-`) to advertise
  exactly `192.168.0.240/32` and no cluster device to advertise or enable any
  other route.

## Commands

1. Inspect the reconciled platform objects and Pod placement without changing
   anything:

   ```bash
   cd /home/justin/Code/alexandria-infra
   kubectl --context alexandria-talos -n argocd get application tailnet-route
   kubectl --context alexandria-talos get connector gateway-route \
     -o jsonpath='{.spec}{"\n"}{.status.conditions}{"\n"}'
   kubectl --context alexandria-talos get proxyclass gateway-route \
     -o jsonpath='{.spec.statefulSet.pod.affinity}{"\n"}'
   kubectl --context alexandria-talos -n tailscale get pods \
     -l tailscale.com/parent-resource=gateway-route -o wide
   ```

2. Read the cluster devices and their routes from the Tailscale API. Never
   print, log, or commit the administration token:

   ```bash
   read -rsp "Tailscale API access token: " TAILSCALE_API_KEY; echo
   export TAILSCALE_API_KEY
   ts() {
     local path="$1"; shift
     curl -sS -K - "$@" "https://api.tailscale.com/api/v2/${path}" \
       <<<"header = \"Authorization: Bearer ${TAILSCALE_API_KEY}\""
   }
   ts 'tailnet/-/devices?fields=all' |
     jq -c '.devices[]
       | select((.tags // []) | index("tag:alexandria-platform")
         or index("tag:k8s-operator"))
       | {hostname, tags, advertisedRoutes, enabledRoutes}'
   ```

3. On every Linux client that must reach the Gateway, including the trusted
   control machine, accept subnet routes and verify the preference and
   installed route:

   ```bash
   tailscale set --accept-routes
   tailscale debug prefs | jq -r '.RouteAll'
   ip -4 route show table 52 | grep '192.168.0.240'
   ```

   For mobile and desktop clients, open the device's Tailscale client and
   confirm the advertised route is accepted; no Linux preference command
   applies.

4. From a client with the route accepted, check the Gateway directly and then
   through the Gate:

   ```bash
   curl --resolve x.apps.justinhayes.me:443:192.168.0.240 \
     -sS -o /dev/null -w '%{http_code}\n' https://x.apps.justinhayes.me/
   curl --resolve x.apps.justinhayes.me:80:192.168.0.240 \
     -sS -o /dev/null http://x.apps.justinhayes.me/
   python3 scripts/verify_platform.py --gate gateway-route
   ```

   The HTTPS request has no `-k`; it must verify the public wildcard
   certificate and return `404`. The HTTP request on port 80 must fail to
   connect. The readiness gate must print `PASS gateway-route` and exit `0`.
   On the trusted control machine, `tailscale status` must also list the
   `gateway-route-0` and `gateway-route-1` peers on the tailnet:

   ```bash
   tailscale status
   tailscale status | grep -E 'gateway-route-[01]'
   ```

5. Prove the gate still passes while a Connector replica/Pod is actually
   absent, not only after a replacement becomes Ready. First make the second
   replica durably absent by scaling the Connector StatefulSet to one replica,
   confirm `gateway-route-1` is gone, and run the gate while only one replica
   exists:

   ```bash
   set -euo pipefail
   kubectl --context alexandria-talos -n tailscale scale statefulset gateway-route --replicas=1
   kubectl --context alexandria-talos -n tailscale wait --for=delete pod/gateway-route-1 --timeout=180s
   if kubectl --context alexandria-talos -n tailscale get pod gateway-route-1 >/dev/null 2>&1; then
     echo "gateway-route-1 is still present"
     exit 1
   fi
   kubectl --context alexandria-talos -n tailscale get pods \
     -l tailscale.com/parent-resource=gateway-route
   python3 scripts/verify_platform.py --gate gateway-route
   kubectl --context alexandria-talos -n tailscale scale statefulset gateway-route --replicas=2
   kubectl --context alexandria-talos -n tailscale wait \
     --for=condition=Ready pod \
     -l tailscale.com/parent-resource=gateway-route --timeout=300s
   python3 scripts/verify_platform.py --gate gateway-route
   ```

   Then, for each Connector Pod, delete it and run the gate while that Pod is
   actually absent, before waiting for its replacement to become Ready. If a
   replacement already exists before the gate starts, stop and repeat that
   iteration so the passing gate output is recorded with the tested Pod
   absent:

   ```bash
   set -euo pipefail
   for pod in gateway-route-0 gateway-route-1; do
     kubectl --context alexandria-talos -n tailscale delete pod "$pod" --wait=true
     if kubectl --context alexandria-talos -n tailscale get pod "$pod" >/dev/null 2>&1; then
       echo "STOP: replacement for $pod exists before the gate; repeat this iteration"
       exit 1
     fi
     python3 scripts/verify_platform.py --gate gateway-route
     kubectl --context alexandria-talos -n tailscale wait \
       --for=condition=Ready pod \
       -l tailscale.com/parent-resource=gateway-route --timeout=300s
     python3 scripts/verify_platform.py --gate gateway-route
   done
   ```

   These scale and Pod deletions mutate the cluster; run them only in the live
   verification window and record the Pod list showing the tested replica/Pod
   absent alongside the `PASS gateway-route` output before recovery. The
   operator recreates the Pod and the StatefulSet keeps the two declared
   replicas scheduled on different Nodes; ensure it is back at two replicas.

6. End the credential shell and record sanitized evidence as described below:

   ```bash
   unset TAILSCALE_API_KEY
   ```

### Troubleshooting

- The Connector does not report `ConnectorReady: True`: run
  `kubectl --context alexandria-talos describe connector gateway-route` and
  `kubectl --context alexandria-talos -n tailscale logs deploy/operator --tail=200`.
  Check that its `ProxyClass` is present and Ready and that the operator has
  the `tag:alexandria-platform` tag owner permission.
- Devices appear with no advertised route or the wrong tag: inspect
  `kubectl --context alexandria-talos get connector gateway-route -o yaml` against
  `components/tailnet-route/connector.yaml`. Connector device tags are immutable
  once created; remove and reapply the Connector through Git rather than editing
  the device in the admin console. Confirm the `Connector` advertises only
  `192.168.0.240/32`.
- The route is advertised but not enabled: check the #60 policy's
  `autoApprovers.routes` for `tag:alexandria-platform` and
  `192.168.0.240/32` using `docs/platform/tailnet-policy.md`. Never approve the
  route manually; fix the policy in OpenTofu.
- The route is enabled on the tailnet but a Linux client cannot reach
  `192.168.0.240`: on that client run `tailscale set --accept-routes`,
  `tailscale debug prefs | jq -r '.RouteAll'`, and
  `ip -4 route show table 52`. Check the client's login is in
  `group:alexandria-users` and the grant covers TCP 443 to `192.168.0.240`.
- The two Connector Pods land on the same Node: check that
  `Connector.spec.proxyClass` names `gateway-route` and that the
  `ProxyClass` anti-affinity selector matches the Pod labels
  `tailscale.com/parent-resource=gateway-route` and
  `tailscale.com/parent-resource-type=connector`. Scheduling may wait for a
  third Node to be free rather than co-locating the replicas.
- The HTTPS request fails verification or returns a status other than 404:
  fix the shared Gateway, wildcard Certificate, or route configuration from
  #12/#10 before checking this Connector; do not add `-k` or bypass
  certificate verification. If port 80 connects, stop and remove any listener
  on port 80 from the Gateway.
- `python3 scripts/verify_platform.py --gate gateway-route` exits `2`: the
  HTTPS probe or another unexpected probe failed, or the Tailscale API failed.
  Check connectivity to `192.168.0.240:443` and the `tailscale/operator-oauth`
  Secret and OAuth scopes; never print the Secret values or access token in
  logs or evidence.

## Expected results

- The `tailnet-route` Application is Synced and Healthy at platform `main`.
- `Connector gateway-route` reports `ConnectorReady: True` with
  `subnetRouter.advertiseRoutes: [192.168.0.240/32]`; the rendered platform
  output contains no Tailscale `Ingress`, and repository checks reject any
  Connector advertising another route.
- `ProxyClass gateway-route` has the required pod anti-affinity, and the
  `tailscale` namespace shows exactly two Ready `gateway-route-0` and
  `gateway-route-1` Pods on two different Nodes.
- The Tailscale API shows the Connector devices tagged
  `tag:alexandria-platform` advertising (and, through the policy's
  auto-approver, enabling) only `192.168.0.240/32`; no cluster device
  advertises any other route, and the operator device still has only
  `tag:k8s-operator` with no routes.
- `tailscale set --accept-routes` gives `RouteAll` `true` on the trusted control
  machine and other Linux clients, and they install `192.168.0.240` in the
  Tailscale route table.
- The HTTPS GET returns `404` with a verified certificate for
  `x.apps.justinhayes.me` via `192.168.0.240`; port 80 does not accept
  connections; and `python3 scripts/verify_platform.py --gate gateway-route`
  prints `PASS gateway-route` and exits `0`.
- After scaling to one replica and confirming `gateway-route-1` is absent,
  `python3 scripts/verify_platform.py --gate gateway-route` still prints
  `PASS gateway-route` and exits `0`. After restoring two replicas it still
  passes.
- While either tested Connector Pod is absent after deletion, the gate still
  prints `PASS gateway-route`; after the replacement becomes Ready the gate
  passes again.

## Hard stops

- The #60 policy lacks the `tag:alexandria-platform` auto-approver for
  `192.168.0.240/32`, or its grant for `group:alexandria-users` is missing or
  wider. Stop and fix the policy through
  `docs/platform/tailnet-policy.md`; never add a manual route approval in the
  admin console.
- The Tailscale Operator is not available, its CRDs do not define cluster-scoped
  `Connector` and `ProxyClass` resources, or it has not joined with only
  `tag:k8s-operator`. Stop before applying the Connector.
- The shared Gateway or wildcard certificate is missing, unready, or has a port
  80 listener. Stop and fix #12 or #10 first.
- Any Connector manifest advertises a route other than exactly
  `192.168.0.240/32`, adds a Tailscale `Ingress`, adds an extra route, or
  disables source NAT. Stop; revert the manifest.
- The two Connector Pods are not on different Nodes, or only one replica is
  configured in Git. Stop and fix the `replicas` or anti-affinity before
  recording acceptance. (Scaling to one replica only as the live absence test
  in step 5 is temporary and must be restored to two.)
- HTTPS verification fails, returns anything other than 404, or port 80 accepts
  a connection. Stop and fix the Gateway or certificate path.
- The Tailscale API shows a missing route, an extra route, or a route from a
  non-cluster device that was changed as part of this work. Stop, inspect the
  device and policy, and roll back rather than approving it manually.
- A token, client secret, raw certificate private key, or other secret appears
  in output, logs, evidence, or Git.

## Rollback or rebuild

- Git rollback is authoritative: revert the `tailnet-route` commit in
  `alexandria-platform` (or remove `clusters/homelab/applications/tailnet-route.yaml`,
  the `components/tailnet-route` entries, and the catalog/ownership/project
  clauses) through a reviewed pull request. Argo CD syncs the removal and, with
  `Prune=confirm`, waits for explicit prune confirmation before deleting the
  `Connector` and `ProxyClass`.
- The Tailscale Operator cleans up the Connector StatefulSet, Pods, and tailnet
  devices when the `Connector` is removed. Confirm the cluster device no longer
  advertises a route in the Tailscale API and in the device list. Do not remove
  the `tag:alexandria-platform` tag or its `svc:private-dns` auto-approver:
  private DNS still uses that tag. If routing is being withdrawn permanently,
  remove only the `192.168.0.240/32` route auto-approver and grant from the #60
  policy in a reviewed OpenTofu change; keep the private DNS policy.
- Emergency live deletion of `connector/gateway-route` or
  `proxyclass/gateway-route` stops routing immediately but is not durable;
  Argo CD recreates them from Git until the source rollback merges. Record any
  emergency action and follow `docs/platform/return-to-git.md`.
- If a rebuilt cluster loses the Connector, apply the platform `main` revision
  containing `components/tailnet-route`; the operator creates new devices and
  the #60 policy auto-approves only `192.168.0.240/32`. Linux clients keep their
  `--accept-routes` preference, and the route must be rechecked after the new
  devices join.
- If the Tailscale policy or OAuth client is lost, recover it with
  `docs/platform/tailnet-policy.md` before restoring the Connector.

## Retained evidence

Record a sanitized file at
`docs/evidence/platform/<UTC timestamp>-tailnet-routing.md` after live
verification. Never record tokens, OAuth client ID or secret, kubeconfig, or
raw Secret data. Include the UTC date and source revisions; the rendered
Connector and ProxyClass route, replicas, tags, and anti-affinity; the
`ConnectorReady` condition; the two Pod names and Node names; the Tailscale
device hostnames with tags and `advertisedRoutes`/`enabledRoutes`; the command
and output from `tailscale set --accept-routes`, `tailscale debug prefs`, and
`ip route`; the verified HTTPS status `404` and port 80 non-connection output; the
`PASS gateway-route` gate output while the tested replica/Pod is absent and
after recovery for each test; the repository validation result; and any failure
or rollback action.
