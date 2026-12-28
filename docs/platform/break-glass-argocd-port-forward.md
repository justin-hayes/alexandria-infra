# Break-glass Argo CD access through kubectl port-forward

This runbook reads or reaches Argo CD when Git, DNS, the Gateway or sign-in is
down, using only Kubernetes access. It covers `ACCESS-03`, `ACCESS-06`,
`LIFE-11`, and ADR 0008 §3 and §4.

GitHub sign-in is the only way into Argo CD. The built-in administrator,
anonymous access, the web terminal and local accounts are off. There are two
recovery paths, and the first changes nothing:

1. Read Argo CD's state with `kubectl`. This works whenever the Kubernetes API
   answers, including when GitHub is down.
2. Turn the built-in administrator on for a short time with the Bootstrap
   playbook, use it through `kubectl port-forward`, and turn it off again. The
   playbook fetches the Argo CD chart from GitHub Pages, so this path does not
   work when GitHub is down. Use the `kubectl` path then.

If the administrator is on and the playbook cannot turn it off, use the
[offline shutdown](#turn-the-administrator-off-without-the-playbook).

Run everything from the trusted control machine, from the canonical checkout of
this repository on `main`.

## Prerequisites

- The admin kubeconfig at `~/.kube/config` with context `alexandria-talos` (the
  Ansible-held admin kubeconfig remains break-glass authority, `ACCESS-08`).
  Never share or copy it into the repository or evidence. Its certificate lasts a
  year; to renew the entry, or to make it again, follow
  [once a year](update-talos-nodes.md#once-a-year).
- `talosconfig`, the other break-glass credential: it controls the Nodes
  themselves through the Talos API, which has no SSH beside it. The site
  playbook keeps it at `~/.config/alexandria/talos/talosconfig`, mode `0600`.
  Never share or copy it either. If it is gone,
  [make it again](#make-talosconfig-again).
- `kubectl` and `curl`. For the second path also `helm`, `ansible-playbook`, the
  Ansible Vault passphrase, a web browser or the `argocd` CLI, and a free port
  `8080` on the control machine.
- Argo CD's controllers running in namespace `argocd`, in particular
  `deployment/argocd-server` and the `ClusterIP` Service `svc/argocd-server` on
  port 80. Argo CD runs with `server.insecure: "true"` from
  `ansible/playbooks/bootstrap-argocd.yml`; TLS ends at the Gateway and local
  port-forward uses plain HTTP.
- For the gates in step 9, the [read-only credential](readonly-credential.md) is
  not needed, because every command here names the admin context. The
  `BootstrapReady` verdict also needs `api.github.com`: `repository-scope` sends
  one read-only `GET` there. While GitHub is down that gate is an evaluation
  error (exit 2) and the verdict is withheld. Record that and run it again when
  GitHub answers.

## Authoritative inputs

- Context `alexandria-talos`, namespace `argocd`, and Service `argocd-server` port
  80 as pinned in `ansible/group_vars/all/vars.yml` and installed by
  `ansible/playbooks/bootstrap-argocd.yml` (Ansible owns Argo CD configuration,
  ADR 0008 §3).
- The playbook switch `argocd_break_glass_admin`. It is `false` in the playbook,
  is given only on the command line, and no committed value can change it.
- `docs/validation/readiness-allowlist.json`, whose `BootstrapReady` section
  must be empty (`{}`), and `scripts/verify_platform.py` at the current revision.

## Commands

The `BootstrapReady` check is given `--context alexandria-talos` here, so that
recovery does not depend on the [read-only credential](readonly-credential.md)
having been issued or being unexpired.

### Read Argo CD's state with kubectl

1. Read the Applications, projects, Pods and controller logs:

   ```bash
   kubectl --context alexandria-talos -n argocd get applications -o wide
   kubectl --context alexandria-talos -n argocd describe application root
   kubectl --context alexandria-talos -n argocd get appprojects
   kubectl --context alexandria-talos -n argocd get pods
   kubectl --context alexandria-talos -n argocd logs deployment/argocd-server --tail=100
   kubectl --context alexandria-talos -n argocd logs statefulset/argocd-application-controller --tail=100
   ```

   If this answers the question, stop here.

### Turn the administrator on

2. Run the playbook with the switch, given as JSON so that it is a boolean.
   `-e argocd_break_glass_admin=true` is a string and is refused:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-argocd.yml \
     -e '{"argocd_break_glass_admin": true}'
   cd ..
   ```

   Argo CD restarts its server and generates a new initial password. If an
   earlier run left the administrator on, its password stays and step 5 reads
   the same one. The gate `argocd-local-access` fails until step 7.

3. In its own terminal, start the port-forward and leave it in the foreground:

   ```bash
   kubectl --context alexandria-talos -n argocd port-forward svc/argocd-server 8080:80
   ```

   Expected output includes `Forwarding from 127.0.0.1:8080 -> 8080` and the
   IPv6 loopback equivalent. If run in the background with a recorded PID,
   terminate that PID before finishing.

4. In a second terminal, check the login page and API version through the
   forward:

   ```bash
   curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
   curl -sS http://127.0.0.1:8080/ | grep -F '<title>Argo CD</title>'
   curl -sS http://127.0.0.1:8080/api/version
   ```

5. Read the initial password in your own terminal, only to type or paste it
   into the sign-in prompt, then clear the terminal. Sign in as `admin` in the
   browser at `http://127.0.0.1:8080/`, or with the CLI, which prompts for it:

   ```bash
   kubectl --context alexandria-talos -n argocd get secret argocd-initial-admin-secret \
     -o go-template='{{.data.password | base64decode}}{{"\n"}}'
   argocd login 127.0.0.1:8080 --plaintext --skip-test-tls --username admin
   ```

   `--skip-test-tls` is needed: the CLI's TLS test resets the connection, which
   ends the port-forward. While the administrator is on, the normal address
   `https://argocd.apps.justinhayes.me` also accepts its login if the Gateway
   works.

   Do not change the password, and create no local account or token. Do only
   what the recovery needs.

6. Sign out (`argocd logout 127.0.0.1:8080`, or in the browser), stop the
   port-forward with `Ctrl-C` in its terminal (or terminate the recorded
   background PID), then confirm no process or listener remains.
   `argocd logout` removes the token the CLI stored. It may warn that it could
   not reach the server, because its TLS test can end the port-forward too. The
   token is refused anyway once the administrator is off.

   ```bash
   ps -C kubectl -o pid=,args= | grep -F 'port-forward svc/argocd-server' \
     || echo 'no port-forward process'
   ss -ltn 'sport = :8080'
   ```

### Turn the administrator off

7. Run the playbook again without the switch. It turns the administrator off,
   restores `argocd-cm` and `argocd-rbac-cm`, removes
   `argocd-initial-admin-secret`, and clears the password hash, the
   administrator's tokens and every local account from `argocd-secret`, before
   it waits on anything:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-argocd.yml
   cd ..
   ```

8. Confirm that nothing is left. These commands print key names only:

   ```bash
   kubectl --context alexandria-talos -n argocd get secret argocd-initial-admin-secret
   kubectl --context alexandria-talos -n argocd get secret argocd-secret \
     -o go-template='{{range $key, $value := .data}}{{$key}}{{"\n"}}{{end}}'
   kubectl --context alexandria-talos -n argocd get configmap argocd-cm \
     -o go-template='{{range $key, $value := .data}}{{$key}}{{"\n"}}{{end}}'
   ```

   The first reports `NotFound`. The second lists no `admin.password`,
   `admin.passwordMtime`, `admin.tokens` or `accounts.` key, and the third no
   `accounts.` key.

9. Confirm the gates. `argocd-local-access` asks the real address, so it needs
   the Gateway and split DNS to be working again:

   ```bash
   python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos
   python3 scripts/verify_platform.py --gate argocd-local-access --context alexandria-talos
   ```

### Turn the administrator off without the playbook

Use this only when the playbook cannot run, for example because Helm fails or
GitHub is down. Turn the administrator off first: Argo CD then refuses its login
and its sessions at once, without a restart, and a restart no longer generates a
password. Then remove what is left:

```bash
kubectl --context alexandria-talos -n argocd patch configmap argocd-cm --type=merge \
  -p '{"data":{"admin.enabled":"false"}}'
kubectl --context alexandria-talos -n argocd delete secret argocd-initial-admin-secret \
  --ignore-not-found
kubectl --context alexandria-talos -n argocd patch secret argocd-secret --type=merge \
  -p '{"data":{"admin.password":null,"admin.passwordMtime":null,"admin.tokens":null}}'
```

Check the result with the commands in step 8. Run step 7 as soon as the playbook
works again, then step 9.

### Drill with the Gateway route removed

To prove this runbook, remove Argo CD's route first. Stop Argo CD restoring it,
then delete it (`skip-reconcile` is an alpha feature of Argo CD 3.6):

```bash
kubectl --context alexandria-talos -n argocd annotate application access \
  argocd.argoproj.io/skip-reconcile=true
kubectl --context alexandria-talos -n argocd delete httproute argocd-server
curl -sS -o /dev/null -w '%{http_code}\n' https://argocd.apps.justinhayes.me/
```

The last command reports `404`. Perform steps 1 to 8, then let Argo CD restore
the route, and run step 9:

```bash
kubectl --context alexandria-talos -n argocd annotate application access \
  argocd.argoproj.io/skip-reconcile-
kubectl --context alexandria-talos -n argocd annotate application access \
  argocd.argoproj.io/refresh=normal --overwrite
kubectl --context alexandria-talos -n argocd wait httproute/argocd-server \
  --for=create --timeout=5m
kubectl --context alexandria-talos -n argocd wait httproute/argocd-server \
  --for=jsonpath='{.status.parents[0].conditions[?(@.type=="Accepted")].status}'=True \
  --timeout=5m
```

### Make talosconfig again

`talosconfig` is generated from `vault_talos_secrets` in Ansible Vault, so it
can be made again without the cluster. This needs `talosctl` at the
`talos_version` in `ansible/group_vars/all/vars.yml`. An existing file for the
same cluster is kept, so delete a damaged or expired one first. The command also
writes the machine configuration of each Node beside it; both hold secrets. It
asks for the Vault passphrase and prints no secret:

```bash
(
  umask 077
  set -o pipefail
  ansible-vault view --ask-vault-pass ansible/group_vars/all/vault.yml |
    python3 -c 'import sys, yaml
try:
    sys.stdout.write(yaml.safe_load(sys.stdin)["vault_talos_secrets"])
except Exception:
    sys.exit("vault_talos_secrets is missing or unreadable")' |
    python3 scripts/talos_config.py --output "$HOME/.config/alexandria/talos"
) || echo "STOP: talosconfig was not made"
```

## Expected results

- The `kubectl` path changes nothing.
- While the administrator is on, the port-forward listens only on loopback
  (`127.0.0.1:8080` and `::1:8080`), `GET /` returns HTTP 200 with the
  `<title>Argo CD</title>` page, and `GET /api/version` names the pinned
  `v3.6.7` version.
- No Service type, Ingress, Gateway or DNS record was changed, and anonymous
  access and the web terminal stayed off.
- Afterwards `argocd-initial-admin-secret` is absent, no password hash,
  administrator token, local account, temporary local login or port-forward
  remains, and the password was never saved or recorded.
- `verify_platform.py --verdict BootstrapReady --context alexandria-talos` exits 0
  with `BootstrapReady: granted`, and `--gate argocd-local-access` passes.

## Hard stops

- Never leave the administrator on: finish with step 7, even when the recovery
  failed. It is not a standing recovery login (`ACCESS-06`).
- Never turn the administrator on by patching `argocd-cm` or `argocd-secret`
  (the offline shutdown only turns it off), and never commit a value for
  `argocd_break_glass_admin`; Ansible owns Argo CD configuration (ADR 0008 §3).
- Never write the administrator password, a session token or Secret data to a
  file, chat, notes, logs or evidence.
- Never enable anonymous access or the web terminal, or create a local account.
- Never change `argocd-server` to a `NodePort` or `LoadBalancer` Service, and
  never create an Ingress, Gateway route, or DNS name for this recovery path.
- Never leave a CLI login or a `kubectl port-forward` process behind. If a
  cleanup command fails, stop and repeat it; do not report completion with
  temporary login material present.
- If `argocd-server` is not running or the port-forward is refused, stop and
  restore the pinned Argo CD release; do not loosen RBAC or disable auth.
- If `verify_platform.py` fails or the allowlist is not empty, stop and record
  the failure rather than granting `BootstrapReady`.

## Rollback or rebuild

- If a playbook run fails, correct the reported input and run it again. Running
  it without the switch is always the way back to normal.
- If `argocd-server` or its Service is missing or unhealthy, restore the pinned
  Argo CD release from the canonical trusted checkout, then retry this runbook:

  ```bash
  cd ansible
  ansible-playbook -i inventory.yml --ask-vault-pass playbooks/bootstrap-argocd.yml
  cd ..
  ```

- If `argocd-local-access` reports a local account or an administrator token,
  run the playbook without the switch, as in step 7, then repeat step 9. It
  restores `argocd-cm` and removes those keys from `argocd-secret`.

- If Git, DNS, or sign-in remains down after restoring access, apply only the
  minimum emergency change and then follow
  [return to Git](return-to-git.md).
- If Argo CD, the network, or ownership state is ambiguous, stop emergency
  repairs and follow [rollback or rebuild](rollback-or-rebuild.md), or
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md) when a rebuild is
  required.

## Retained evidence

Record under `docs/evidence/platform/` the UTC date and time, kubectl context
`alexandria-talos`, which path was used, both playbook results when the
administrator was turned on, the port-forward command and its termination, the
HTTP status, `<title>Argo CD</title>` match and `/api/version` result, that
`argocd-initial-admin-secret` and any temporary local login are gone, and the
results of `verify_platform.py --verdict BootstrapReady --context alexandria-talos`
and `--gate argocd-local-access`. Never record the password, any token or
session, kubeconfig or `talosconfig` contents, or raw Secret data.
