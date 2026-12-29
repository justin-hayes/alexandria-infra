# Rollback or rebuild

This runbook decides whether a failed change to the Bootstrap substrate or the
Reconciled platform is rolled back source-first or followed by a rebuild. It
covers `BOOT-07`, `BOOT-08`, `LIFE-05`, `LIFE-06`, and `LIFE-11`, and reflects
ADR 0008 §1 (Cilium Gateway is the only cluster edge), §3 (Ansible owns all Argo
CD configuration), and §4 (one readiness command decides readiness).

Run everything from the trusted control machine.

## Prerequisites

- A checkout of `alexandria-infra` and access to the
  `alexandria-platform` repository.
- The admin kubeconfig at `~/.kube/config` with context `alexandria-talos`, plus
  `kubectl`, `python3`, and `ansible-playbook` with the collections pinned in
  `ansible/requirements.yml`. `site.yml` also needs the tools and Python
  packages in the
  [rebuild prerequisites](rebuild-from-empty-nodes.md#prerequisites).
- `talosctl` and `~/.config/alexandria/talos/talosconfig`, to inspect a Node.
  If the file is gone, make it again as in
  [break-glass access](break-glass-argocd-port-forward.md#make-talosconfig-again).
- The Ansible Vault passphrase in a protected file or prompt when a Bootstrap
  playbook will run; never on a command line or in logs.
- The Synology recovery share at `/srv/alexandria-recovery`, with the Synology
  snapshot requirement for `LIFE-08` checked and recorded as required in
  [docs/platform/recovery-bundle.md](recovery-bundle.md), when Vault or OpenTofu
  state must be restored.
- The recent sanitized platform reports under `docs/evidence/platform/` and the
  source revision or pull request of the change being evaluated.
- A UTC start time. After a hard-gate failure, `LIFE-05` allows one source-level
  corrective attempt or 60 minutes of diagnosis, whichever comes first.
- `api.github.com` reachable from the control machine. `repository-scope`, which
  `BootstrapReady` includes, sends one read-only `GET` there; during a GitHub
  outage it is an evaluation error (exit 2) and the verdict is withheld.

## Authoritative inputs

- The current readiness result from `scripts/verify_platform.py` and the hard
  gate that failed. `docs/validation/readiness-allowlist.json` has no
  `BootstrapReady` entries; an allowlisted failure does not grant a verdict.
- Source declarations: `alexandria-infra` history, `ansible/inventory.yml`,
  `ansible/group_vars/all/vars.yml`, and the Bootstrap playbooks; the protected
  `main` branch of `alexandria-platform` (`GITOPS-01`), rooted at
  `clusters/homelab/bootstrap` and `clusters/homelab`.
- The ownership boundary in `docs/validation/ownership.json` and ADR 0008 §3:
  Ansible owns the substrate and Argo CD configuration; Argo CD owns only
  resources declared on `alexandria-platform` `main`.
- The newest verified recovery bundle on the Synology NFS export
  `/srv/alexandria-recovery` (`docs/platform/recovery-bundle.md`) when Vault or
  OpenTofu state must be restored.
- Read-only Kubernetes API answers only for the live state; do not infer state
  from a closed ticket.

## Commands

Record the start time and read the hard gates. These commands name the admin
context so that they also work on a rebuilt cluster where the
[read-only credential](readonly-credential.md) has not been issued yet:

```bash
date -u +%FT%TZ
python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos
python3 scripts/verify_platform.py \
  --gate cilium-healthy \
  --gate argocd-healthy \
  --gate legacy-datapath-absent \
  --gate ownership-disjoint \
  --context alexandria-talos
```

If a gate result is unclear, inspect only with read-only queries:

```bash
kubectl --context alexandria-talos get nodes
kubectl --context alexandria-talos -n kube-system get daemonset,deployment
kubectl --context alexandria-talos -n argocd get applications
```

A Node has no SSH. Inspect it with `talosctl`, which also changes nothing.
`health` asks the Master `192.168.0.10` about the whole cluster; give the other
commands the address of the Node in question, here `node02`:

```bash
TALOSCONFIG_FILE="$HOME/.config/alexandria/talos/talosconfig"
NODE=192.168.0.11
talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes 192.168.0.10 health
talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes "$NODE" services
talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes "$NODE" logs kubelet --tail 100
talosctl --talosconfig "$TALOSCONFIG_FILE" --nodes "$NODE" dmesg
```

Choose the action from these observations:

| Observation | Action |
| --- | --- |
| A Reconciled platform sync failed, while `cilium-healthy` and `argocd-healthy` still pass | Roll back the platform change in `alexandria-platform`; leave immediate networking and Argo CD in place (`BOOT-07`). |
| One Bootstrap substrate declaration changed, the prior declaration is known, ownership is disjoint, and the datapath and datastore state is clear | Roll back source-first in `alexandria-infra`, restore the prior declaration, and rerun local and end-to-end gates (`BOOT-08`, `LIFE-05`). |
| A forbidden legacy datapath resource (Traefik, ServiceLB, Flannel, or kube-proxy) is present, the datapath or datastore state is ambiguous, ownership overlaps, or the prior declaration cannot reproduce its previous verdict | Rebuild from empty Nodes; do not repair the live datapath in place (`BOOT-07`, `LIFE-06`, ADR 0008 §1). |
| Git, DNS, or sign-in is unavailable and access to Argo CD is needed to diagnose or make an emergency change | Use [break-glass access](break-glass-argocd-port-forward.md) (`ACCESS-06`), then return to Git. |

For the Mouseion move from Compose to the cluster and its
[way back](move-mouseion.md#way-back), follow
[Move Mouseion](move-mouseion.md). That is separate from going back from Talos
in [Going back](switch-to-talos.md#going-back), which ended when the old
VMs were deleted.

Roll back a Reconciled platform change in `alexandria-platform` by opening a
pull request against `main` that reverts the offending commit, running the
platform repository's own credential-free `python3 scripts/validate_repository.py all`,
waiting for the protected-branch check, and merging it. Let the root Application
reconcile the reverted declaration; do not touch the Bootstrap substrate for an
application-only failure.

Roll back a Bootstrap change source-first in `alexandria-infra`: revert the
commit on a branch, open a reviewed pull request against `main`, run
`python3 scripts/validate_repository.py all`, merge it, then apply the prior
declaration from the canonical trusted checkout:

```bash
cd ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml \
  --limit localhost
cd ..
```

`--limit localhost` avoids changes to the Standalone VMs; the playbook reaches
the Nodes through the Talos API. If the
failed change was made live rather than in source, treat it as an emergency
change and follow [return to Git](return-to-git.md); never keep the live value
as the new declaration without a reviewed source change.

### Check the result

Rerun the local and end-to-end gates after the rollback:

```bash
python3 scripts/validate_repository.py all
python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos
python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos \
  --report docs/evidence/platform/
```

If the hard gate persists after one source-level corrective attempt or 60
minutes of diagnosis, restore the previous declaration and rerun both gates.
If the prior declaration still cannot reproduce the previous verdict, stop
rolling back and use [rebuild from empty Nodes](rebuild-from-empty-nodes.md).

### Give local storage back to k3s

This is #255's own rollback, on k3s. It is not part of going back from Talos,
which is [Going back](switch-to-talos.md#going-back). It needs a checkout whose
`cluster_platform` is `k3s` in `ansible/group_vars/all/vars.yml`; stop otherwise.

Argo CD supplies the `local-path` StorageClass, and k3s runs with
`--disable=local-storage` (`BOOT-03`, `WORKLOAD-07`, ADR 0010 §6). Going back
takes the Argo CD package out before k3s puts its own copy back, so that two
provisioners never own one class.

1. Confirm that no volume exists and that every claim is `Pending`. Stop if this
   shows more: k3s keeps its data in another directory, so existing volumes need
   their own plan.

   ```bash
   kubectl --context k3s-ansible get pv,pvc -A
   ```

2. In `alexandria-platform`, revert the commit that added the
   `local-path-storage` Application, but keep its two entries in the `platform`
   project in `clusters/homelab/bootstrap/projects.yaml`: the destination
   `local-path-storage` and the kind `StorageClass`. Argo CD does not delete a
   resource that the project no longer permits, so a full revert would leave the
   StorageClass behind. Merge the pull request.
3. In Argo CD, confirm the pruning on the `root` Application. Then open the
   `local-path-storage` Application and confirm its deletion too. `Prune=confirm`
   asks once for each. Wait until all three answers are `NotFound`:

   ```bash
   kubectl --context k3s-ansible -n argocd get application local-path-storage
   kubectl --context k3s-ansible get namespace local-path-storage
   kubectl --context k3s-ansible get storageclass local-path
   ```

4. Remove the two project entries in a second `alexandria-platform` pull request.
5. In this repository, revert the commit that added `--disable=local-storage`.
   If `storage` has left `docs/validation/readiness-allowlist.json`, put it back
   with an open issue, because that gate looks for the Argo CD package. Merge,
   then run the playbook as above, but with `--limit k3s_cluster,localhost --forks=1`.
6. Confirm that `local-path` is back, as the only default:

   ```bash
   kubectl --context k3s-ansible get storageclass
   kubectl --context k3s-ansible -n kube-system get deployment local-path-provisioner
   ```

7. Run the local and end-to-end gates:

   ```bash
   python3 scripts/validate_repository.py all
   python3 scripts/verify_platform.py --verdict BootstrapReady --context k3s-ansible \
     --report docs/evidence/platform/
   ```

### Give Metrics Server back to k3s

This is #255's own rollback, on k3s. It is not part of going back from Talos,
which is [Going back](switch-to-talos.md#going-back). It needs a checkout whose
`cluster_platform` is `k3s` in `ansible/group_vars/all/vars.yml`; stop otherwise.

Argo CD supplies Metrics Server, and k3s runs with `--disable=metrics-server`
(`BOOT-03`, ADR 0010 §6). Both copies use the same `APIService` and
ClusterRoles, so going back takes the Argo CD package out before k3s puts its own
copy back. `kubectl top` does not work in between; nothing else uses metrics.

1. In `alexandria-platform`, revert the commit that added the `metrics-server`
   Application, but keep the destination `metrics-server` of the `platform`
   project in `clusters/homelab/bootstrap/projects.yaml`. Argo CD refuses the
   confirmation in step 2 when the project no longer permits the Application's
   destination. Merge the pull request.
2. In Argo CD, confirm the pruning on the `root` Application. Then open the
   `metrics-server` Application and confirm its deletion too. `Prune=confirm`
   asks once for each. Wait until all three answers are `NotFound`:

   ```bash
   kubectl --context k3s-ansible -n argocd get application metrics-server
   kubectl --context k3s-ansible get namespace metrics-server
   kubectl --context k3s-ansible get apiservice v1beta1.metrics.k8s.io
   ```

3. Remove the project destination in a second `alexandria-platform` pull request.
4. In this repository, revert the commit that added `--disable=metrics-server`.
   If `metrics` has left `docs/validation/readiness-allowlist.json`, put it back
   with an open issue, because that gate looks for the Argo CD package. Merge,
   then run the playbook as above, but with `--limit k3s_cluster,localhost --forks=1`.
5. Confirm that the bundled copy is back:

   ```bash
   kubectl --context k3s-ansible -n kube-system get deployment metrics-server
   kubectl --context k3s-ansible top nodes
   ```

6. Run the local and end-to-end gates:

   ```bash
   python3 scripts/validate_repository.py all
   python3 scripts/verify_platform.py --verdict BootstrapReady --context k3s-ansible \
     --report docs/evidence/platform/
   ```

## Expected results

- The chosen action matches the observed hard gates and ownership boundary.
- A Reconciled platform rollback leaves `cilium-healthy` and `argocd-healthy`
  passing while the application returns to its prior declared state.
- A Bootstrap rollback leaves the cluster matching the merged source revision;
  the `site.yml` run reports `failed=0`, and no persistent change remains on a
  second run.
- The report under `docs/evidence/platform/` shows `BootstrapReady: granted`
  with an empty allowlist, and `python3 scripts/validate_repository.py all`
  exits 0.
- No live-only change, temporary local login, or secret appears in Git or in
  the retained report.

## Hard stops

- Never repair an ambiguous datapath or datastore, a mixed CNI datapath, or an
  ownership overlap in place; rebuild instead (`BOOT-07`, `LIFE-06`).
- Never delete or modify a cluster resource by hand to make a gate pass, and
  never remove Argo CD tracking metadata to hide an ownership claim.
- Never roll back by editing live resources without a matching source change;
  Bootstrap changes are source-first and change one pin at a time unless the
  transition is inseparable (`BOOT-08`).
- Never run `site.yml` without `--limit localhost`, except where a step above
  names another limit; `db01` and `obj01` are out of scope.
- Never leave the built-in Argo CD administrator on; turn it on only as in
  [break-glass access](break-glass-argocd-port-forward.md), and off again.
- Never pass the Vault passphrase on a command line, print a secret, or leave a
  temporary local account or port-forward behind.
- Never delete or overwrite the newest good recovery bundle while restoring
  Vault or OpenTofu state, and never treat NFS directory retention alone as the
  `LIFE-08` Synology snapshot retention required by
  [docs/platform/recovery-bundle.md](recovery-bundle.md).

## Rollback or rebuild

- If a rollback cannot restore the previous verdict, or live state is ambiguous
  or overlapping, stop rolling back and follow
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md).
- If Git, DNS, or sign-in prevents access to Argo CD, use
  [break-glass access](break-glass-argocd-port-forward.md) and then
  [return to Git](return-to-git.md).
- If the Ansible Vault or OpenTofu state is damaged, confirm the Synology
  snapshot check required by [docs/platform/recovery-bundle.md](recovery-bundle.md)
  is recorded and restore the newest verified bundle as described there; never
  delete the newest good bundle or pass its passphrase on a command line.
- If a forbidden legacy datapath resource is present, treat the network state
  as ambiguous and follow
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md), which replaces the
  three Talos VMs.

## Retained evidence

Record under `docs/evidence/platform/` the UTC start and end times, failed hard
gates, source revisions evaluated, whether rollback or rebuild was chosen and
why, commands run, the resulting `verify_platform.py` report path, and the final
verdict. Record rollback results and any second-run summary. Never record secret
values, tokens, private keys, the Vault passphrase, the recovery bundle
passphrase, kubeconfig contents, or raw Secret data.
