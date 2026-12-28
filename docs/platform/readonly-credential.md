# Runbook: the read-only cluster credential

This runbook issues, renews and revokes the `alexandria-readonly` client
certificate, and says when to use the admin kubeconfig instead (`ACCESS-07`,
`ACCESS-08`, `LIFE-11`). The credential reads resources and Pod logs. It cannot
read a Secret, change anything, or open a shell.

## Prerequisites

- A trusted control machine with this repository, `kubectl`, `openssl`, and the
  Python packages the readiness command needs.
- The admin kubeconfig at `~/.kube/config` with context `alexandria-talos`, to issue,
  renew, revoke and restore. Daily reading does not need it.
- The `alexandria-readonly` ClusterRole and ClusterRoleBinding, reconciled by
  the `readonly-access` Application from `alexandria-platform`.

## Authoritative inputs

- `scripts/issue-readonly-credential.sh`, which creates the private key on this
  machine, requests a 30-day certificate for `CN=alexandria-readonly` with no
  organisation, approves the request with the admin context, and writes the
  kubeconfig.
- `cluster_platform`, `kube_context_k3s` and `kube_context_talos` in
  `ansible/group_vars/all/vars.yml`, which select the admin context.
- `~/.kube/alexandria-readonly.config`, the credential, mode `0600`, with context
  and user `alexandria-readonly`. It holds the private key: never copy it into a
  repository, a recovery bundle, a ticket or a chat.
- `scripts/verify_platform.py`, whose `readonly-credential` gate tests the
  credential with real requests.

## Commands

Issue the credential, and renew it the same way before fewer than 7 days remain
or after the cluster is rebuilt:

```bash
scripts/issue-readonly-credential.sh
python3 scripts/verify_platform.py --gate readonly-credential
```

If the script reports that the output directory permissions are too open, close
the directory and run it again:

```bash
chmod 700 ~/.kube
```

Use it for daily reading:

```bash
kubectl --kubeconfig ~/.kube/alexandria-readonly.config get pods -A
python3 scripts/verify_platform.py --verdict PlatformReady
```

**When to use the admin file.** Use `~/.kube/config` only to issue, renew,
revoke or restore this credential, to read before it has been issued on a new
cluster, and for [break-glass access](break-glass-argocd-port-forward.md) or an
emergency change. The readiness command picks the admin context by itself for
the gates that read Secrets or need other admin rights, and marks their output
`[admin context alexandria-talos]`. Passing `--context alexandria-talos` runs every gate
except `readonly-credential` as the administrator. Git remains the normal way to
change the cluster.

**Revocation.** A client certificate cannot be revoked. Cut it off by deleting
the one binding, which ends access at once:

```bash
kubectl --context alexandria-talos delete clusterrolebinding alexandria-readonly
```

Argo CD does not restore it by itself: the `readonly-access` Application does not
self-heal. It does come back on a manual sync, on a commit to
`alexandria-platform` that changes `components/readonly-access`, and, going by
Argo CD's code, when the Application's source changes or Argo CD cannot compare
the commits. So next do one of these:

- Pause the Application (`skip-reconcile` is an alpha feature of Argo CD 3.6):

  ```bash
  kubectl --context alexandria-talos -n argocd annotate application readonly-access \
    argocd.argoproj.io/skip-reconcile=true
  ```

- To keep it revoked for good, remove the binding from `alexandria-platform`
  through a reviewed pull request, with whatever that repository's checks name
  as depending on it.

Then prove that the credential can read nothing:

```bash
python3 scripts/verify_platform.py --gate readonly-credential
for resource in $(kubectl --context alexandria-talos api-resources --verbs=list -o name); do
  answer=$(kubectl --kubeconfig ~/.kube/alexandria-readonly.config \
    auth can-i list "$resource" --all-namespaces)
  [ "$answer" = no ] || printf '%s %s\n' "$resource" "${answer:-no answer}"
done
kubectl --context alexandria-talos get rolebindings,clusterrolebindings --all-namespaces \
  -o custom-columns='KIND:.kind,NAMESPACE:.metadata.namespace,NAME:.metadata.name,SUBJECTS:.subjects[*].name' |
  grep -E '^KIND|alexandria-readonly'
```

The gate fails. The loop, which asks about every listable namespaced and cluster
resource, prints no resource; `kubectl` may warn that a resource is not namespace
scoped. Any other message means the question was not answered, so correct it and
run the loop again. The last command prints only its header: no binding in any
namespace names the user.

The API server still answers the discovery and self-review requests that every
signed-in user may make.

**Loss.** If the file or the machine holding it is lost or exposed, revoke as
above and remove the binding in Git, and keep it removed until the lost
certificate has expired, at most 30 days after it was issued. The binding names
the user, so restoring it sooner gives the lost copy its rights again, and a
newly issued certificate cannot work without the lost one working too. Read with
the admin file in the meantime. If only the file was deleted and no copy can
exist elsewhere, issue a new one.

**Restore.** If the binding was removed in Git, revert that change through a
reviewed pull request. If the Application was paused, remove the annotation. Then
ask for a sync, which needs no Argo CD sign-in, and wait for the binding:

```bash
kubectl --context alexandria-talos -n argocd annotate application readonly-access \
  argocd.argoproj.io/skip-reconcile-
kubectl --context alexandria-talos -n argocd patch application readonly-access \
  --type=merge -p '{"operation":{"sync":{}}}'
kubectl --context alexandria-talos wait --for=create \
  clusterrolebinding/alexandria-readonly --timeout=5m
python3 scripts/verify_platform.py --gate readonly-credential
```

## Expected results

- The script prints the kubeconfig path and the certificate expiry, 30 days
  ahead. It prints no key.
- `readonly-credential` passes: listing Pods and reading a log work; reading a
  Secret, creating or deleting a ConfigMap, exec, attach, port-forward, Node
  proxy, creating a ServiceAccount token, and listing ClusterRoles or
  certificate requests are refused.
- With the binding removed, the gate fails because listing Pods returns HTTP
  403, the loop names no resource, no binding names the user, and the binding
  stays absent. After the restore the gate passes again.

## Hard stops

- Never write the credential inside a repository, and never print, paste or log
  the file or its key.
- Stop if the script reports a certificate that does not last 30 days or does not
  match the key.
- Stop if `readonly-credential` reports a forbidden request as not refused:
  revoke as above, then find the extra right before using the credential again.
- Do not restore the binding while a lost copy is still within its 30 days.

## Rollback or rebuild

- If issuing fails, the earlier credential file is left unchanged and works until
  it expires. Correct the reported cause and run the script again; each run uses
  a new request name.
- A rebuild with the same `vault_talos_secrets` keeps the CA, so a credential
  that has not expired works again once Argo CD has restored its binding, and so
  does a lost copy: keep the binding removed in Git, not only paused, until that
  copy has expired. With new secrets the old file no longer works. In both cases
  pass `--context alexandria-talos` to the readiness command until the credential
  has been issued again, as in
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md).
- With no `--context` or `--kubeconfig`, a missing or expired file makes the
  readiness command exit 2 and name the script. It never switches to the admin
  file.

## Retained evidence

Record under `docs/evidence/platform/` the UTC time, the certificate expiry, the
`readonly-credential` result, and for a revocation the reason, the gate result
while revoked, the restore time and the gate result afterwards. Never record the
kubeconfig, the key, the certificate, a token, or Secret data.
