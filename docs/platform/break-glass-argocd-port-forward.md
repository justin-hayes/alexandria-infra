# Break-glass Argo CD access through kubectl port-forward

This runbook reaches Argo CD when Git, DNS, or sign-in is down, using only
Kubernetes access and a temporary `kubectl port-forward` to the `argocd-server`
Service. It covers `ACCESS-06`, `LIFE-11`, and ADR 0008 §3 and §4.

Run everything from the trusted control machine.

## Prerequisites

- The admin kubeconfig at `~/.kube/config` with context `k3s-ansible` (the
  Ansible-held admin kubeconfig remains break-glass authority, `ACCESS-08`).
  Never share or copy it into the repository or evidence.
- `kubectl` and `curl`, and a web browser if the UI is needed. Port `8080` on
  the control machine must be free.
- Argo CD's controllers running in namespace `argocd`, in particular
  `deployment/argocd-server` and the `ClusterIP` Service `svc/argocd-server` on
  port 80. Argo CD runs with `server.insecure: "true"` from
  `ansible/playbooks/bootstrap-argocd.yml`; TLS ends at the Gateway and local
  port-forward uses plain HTTP.
- No read-only identity is required; this is the documented break-glass path.

## Authoritative inputs

- Context `k3s-ansible`, namespace `argocd`, and Service `argocd-server` port
  80 as pinned in `ansible/group_vars/all/vars.yml` and installed by
  `ansible/playbooks/bootstrap-argocd.yml` (Ansible owns Argo CD configuration,
  ADR 0008 §3).
- The namespace's existing Secrets, including
  `argocd-initial-admin-secret`, and the repository Secret
  `argocd-repository-alexandria-platform`.
- `docs/validation/readiness-allowlist.json`, whose `BootstrapReady` section
  must be empty (`{}`), and `scripts/verify_platform.py` at the current revision.
- Policy for this path: the built-in Argo administrator exists until #197; this
  runbook must not delete `argocd-initial-admin-secret`. #197 updates this
  runbook after exact-subject SSO validation and removes the built-in
  administrator and that Secret. Any temporary local login this runbook
  creates is removed before finishing, and the built-in administrator password
  is never displayed, printed, saved, or recorded.

## Commands

The readiness command is given `--context k3s-ansible` here, so that recovery
does not depend on the [read-only credential](readonly-credential.md) having
been issued or being unexpired.

1. Confirm the Argo CD server and its ClusterIP Service are present:

   ```bash
   kubectl --context k3s-ansible -n argocd get deployment argocd-server
   kubectl --context k3s-ansible -n argocd get svc argocd-server
   ```

2. In its own terminal, start the port-forward and leave it in the foreground:

   ```bash
   kubectl --context k3s-ansible -n argocd port-forward svc/argocd-server 8080:80
   ```

   Expected output includes `Forwarding from 127.0.0.1:8080 -> 8080` and the
   IPv6 loopback equivalent. If run in the background with a recorded PID,
   terminate that PID before finishing.

3. In a second terminal, verify the Argo CD login page and API version through
   the forward. No sign-in or local account is needed for this reachability
   check:

   ```bash
   curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
   curl -sS http://127.0.0.1:8080/ | grep -F '<title>Argo CD</title>'
   curl -sS http://127.0.0.1:8080/api/version
   ```

4. If sign-in is required while SSO is down, use the built-in administrator
   through a password-manager or browser prompt without echoing or persisting
   the password. Do not print, copy to a file, or record the value of
   `argocd-initial-admin-secret`. Do not create a local account merely to test
   reachability. If recovery truly needs a temporary local account, use a
   unique name for this session, record only the account name in the incident
   record, and remove it in step 6. Never change `admin.enabled`, enable
   anonymous access, or permanently patch `argocd-cm`, `argocd-cmd-params-cm`,
   or `argocd-rbac-cm`; Ansible owns them (ADR 0008 §3).

5. Stop the port-forward with `Ctrl-C` in its terminal (or terminate the
   recorded background PID), then confirm no process or listener remains:

   ```bash
   ps -C kubectl -o pid=,args= | grep -F 'port-forward svc/argocd-server' \
     || echo 'no port-forward process'
   ss -ltn 'sport = :8080'
   ```

6. Remove every temporary local login created for this session. If no temporary
   account was created, skip the two patch commands and run only the checks
   below; they must print nothing for `accounts.*`. If one was created, first
   remove its configuration and password hash:

   ```bash
   kubectl --context k3s-ansible -n argocd patch configmap argocd-cm --type=merge \
     -p '{"data":{"accounts.<temp-account>":null}}'
   kubectl --context k3s-ansible -n argocd patch secret argocd-secret --type=merge \
     -p '{"data":{"accounts.<temp-account>.passwordHash":null,"accounts.<temp-account>.passwordMtime":null}}'
   ```

   Then run the confirmation checks, log out any `argocd` CLI session, and
   delete any temporary Secret you created (never `argocd-initial-admin-secret`):

   ```bash
   kubectl --context k3s-ansible -n argocd get configmap argocd-cm -o json \
     | jq -r '.data | keys[] | select(startswith("accounts."))'
   kubectl --context k3s-ansible -n argocd get secret argocd-secret -o json \
     | jq -r '.data | keys[] | select(startswith("accounts."))'
   kubectl --context k3s-ansible -n argocd get secrets
   ```

   The two `jq` checks print nothing for `accounts.*` keys. If an `argocd` CLI
   login was used, run `argocd logout 127.0.0.1:8080` (when installed) and
   remove any transient CLI config or token file you created. If `argocd-cm`
   was patched for a temporary account, restore the Ansible-owned configuration
   from `ansible/`:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-argocd.yml
   cd ..
   ```

7. Confirm the built-in administrator Secret is still present and do not read
   or print its data. It remains in place until #197:

   ```bash
   kubectl --context k3s-ansible -n argocd get secret argocd-initial-admin-secret
   ```

8. Confirm `BootstrapReady` still passes with the empty allowlist:

   ```bash
   python3 scripts/verify_platform.py --verdict BootstrapReady --context k3s-ansible
   ```

## Expected results

- The port-forward listens only on loopback (`127.0.0.1:8080` and `::1:8080`).
- `GET /` returns HTTP 200 with the `<title>Argo CD</title>` login page, and
  `GET /api/version` returns JSON naming the pinned `v3.6.7` version.
- No Service type, Ingress, Gateway, DNS record, or Argo CD ConfigMap was
  changed for ordinary port-forward use; no anonymous or loose RBAC setting was
  enabled.
- No temporary local account, password hash, CLI login, or extra Secret
  remains; both `accounts.*` checks are empty.
- `argocd-initial-admin-secret` still exists, is Opaque with one data key, and
  its value was never displayed or stored.
- No port-forward process or listener remains on port 8080.
- `verify_platform.py --verdict BootstrapReady --context k3s-ansible` exits 0
  with `BootstrapReady: granted` and the empty allowlist.

## Hard stops

- Never delete `argocd-initial-admin-secret`, change `admin.enabled`, disable
  authentication, or retain the built-in administrator as a new recovery
  secret; it remains until #197 updates this runbook after SSO validation.
- Never display, echo, write, copy to a file, or record the built-in
  administrator password, a temporary account password, a session token, or
  Secret data. Do not place any of them in chat, notes, logs, or evidence.
- Never change `argocd-server` to a `NodePort` or `LoadBalancer` Service, and
  never create an Ingress, Gateway route, or DNS name for this recovery path.
- Never permanently patch `argocd-cm`, `argocd-cmd-params-cm`, or
  `argocd-rbac-cm`; Ansible owns them. Any temporary local account must be
  removed completely before finishing.
- Never leave a temporary local account, CLI login, temporary Secret, or
  `kubectl port-forward` process behind. If a cleanup command fails, stop and
  repeat it; do not report completion with temporary login material present.
- If `argocd-server` is not running or the port-forward is refused, stop and
  restore the pinned Argo CD release; do not loosen RBAC or disable auth.
- If `verify_platform.py` fails or the allowlist is not empty, stop and record
  the failure rather than granting `BootstrapReady`.

## Rollback or rebuild

- If `argocd-server` or its Service is missing or unhealthy, restore the pinned
  Argo CD release from the canonical trusted checkout, then retry this runbook:

  ```bash
  cd ansible
  ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-argocd.yml
  cd ..
  ```

- If a temporary local account or login cannot be removed, repeat its cleanup
  commands in step 6, re-run `playbooks/bootstrap-argocd.yml` to restore the
  Ansible-owned configuration and root handoff, and confirm the `accounts.*`
  checks and `BootstrapReady` pass. Do not delete
  `argocd-initial-admin-secret` as a cleanup shortcut.
- If Git, DNS, or sign-in remains down after restoring access, apply only the
  minimum emergency change and then follow
  [return to Git](return-to-git.md).
- If Argo CD, the network, or ownership state is ambiguous, stop emergency
  repairs and follow [rollback or rebuild](rollback-or-rebuild.md), or
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md) when a rebuild is
  required.

## Retained evidence

Record under `docs/evidence/platform/` the UTC date and time, kubectl context
`k3s-ansible`, the port-forward command and its termination, the HTTP status,
`<title>Argo CD</title>` match, `/api/version` result, confirmation that no
temporary local login, account key, or extra Secret remains, confirmation that
`argocd-initial-admin-secret` is still present without its value, and the
`verify_platform.py --verdict BootstrapReady --context k3s-ansible` result and
report path. Never record the admin password, any token or session, kubeconfig
contents, or raw Secret data.
