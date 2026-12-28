# Return to Git

This runbook returns the cluster to its Git-declared state after an emergency
change made through [break-glass access](break-glass-argocd-port-forward.md).
It covers `BOOT-08`, `LIFE-05`, `LIFE-06`, `LIFE-11`, `GITOPS-01`, and ADR 0008
§1, §3, §4, and §6: Cilium is the only edge, Ansible owns all Argo CD
configuration, one readiness command decides readiness, and the complete
catalog contains only built Applications.

Run everything from the trusted control machine.

## Prerequisites

- Git and remote access restored for `alexandria-infra` and the
  `alexandria-platform` repository, with a clean checkout of each. Use a
  scratch checkout under `~/.cache/scratch/` for the platform repository,
  never inside the infrastructure repository.
- The canonical trusted checkout `/home/justin/Code/alexandria-infra` with its
  git-ignored Ansible Vault and OpenTofu files present when a Bootstrap change
  will be applied.
- The admin kubeconfig at `~/.kube/config` with context `alexandria-talos`, plus
  `kubectl`, `python3`, and `ansible-playbook` with the pinned collections. The
  [read-only credential](readonly-credential.md) is not needed, because every
  readiness command here names the admin context.
- `api.github.com` reachable from the control machine. `repository-scope`, which
  `BootstrapReady` includes, sends one read-only `GET` there; during a GitHub
  outage it is an evaluation error (exit 2) and the verdict is withheld.
- The incident record of every emergency live change (object, field, old and
  new declaration, time, and operator), with no secret values, and confirmation
  that no temporary local login or port-forward remains.
- If credentials were rotated during the incident, the procedure in
  [rotate Bootstrap credentials](rotate-bootstrap-credentials.md) is complete.
- If a recovery bundle must be created or restored, the Synology recovery share
  at `/srv/alexandria-recovery` has its Synology snapshot requirement for
  `LIFE-08` checked and recorded as required in
  [docs/platform/recovery-bundle.md](recovery-bundle.md).

## Authoritative inputs

- `alexandria-platform` protected `main` (`GITOPS-01`), rooted at
  `clusters/homelab/bootstrap` and `clusters/homelab`, with the `platform` and
  `mouseion` AppProjects and the sole `root` Application in project `default`.
- `alexandria-infra` `main`: `ansible/inventory.yml`,
  `ansible/group_vars/all/vars.yml`, `ansible/playbooks/site.yml`,
  `ansible/playbooks/bootstrap-network.yml`,
  `ansible/playbooks/bootstrap-argocd.yml`, and
  `ansible/playbooks/bootstrap-credentials.yml`.
- The ownership boundary in `docs/validation/ownership.json` and ADR 0008 §3:
  Ansible owns the Bootstrap substrate and `argocd-cm`, `argocd-cmd-params-cm`,
  and `argocd-rbac-cm`; `alexandria-platform` owns the projects, child
  Applications, and Argo CD's route.
- `docs/validation/readiness-allowlist.json`, whose `BootstrapReady` section
  must be empty, and `scripts/verify_platform.py`.
- The incident record from
  [break-glass access](break-glass-argocd-port-forward.md) and the previous
  sanitized report under `docs/evidence/platform/`.
- The newest verified recovery bundle on `/srv/alexandria-recovery` when
  encrypted Vault or OpenTofu state must be restored, as in
  [docs/platform/recovery-bundle.md](recovery-bundle.md).

## Commands

The readiness command is given `--context alexandria-talos` here, so that recovery
does not depend on the [read-only credential](readonly-credential.md) having
been issued or being unexpired.

1. Read the current state and compare it with the declared source:

   ```bash
   python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos
   kubectl --context alexandria-talos -n argocd get applications -o wide
   kubectl --context alexandria-talos -n argocd get appprojects
   kubectl --context alexandria-talos -n argocd get application root \
     -o jsonpath='{.spec.source.repoURL}{"\n"}{.spec.source.targetRevision}{"\n"}{.spec.source.path}{"\n"}{.status.sync.status}{"/"}{.status.health.status}{"\n"}'
   ```

   The root Application must name
   `https://github.com/justin-hayes/alexandria-platform.git`, `main`,
   `clusters/homelab`, and `Synced/Healthy`. Do not change it to a test branch
   (`GITOPS-01`).

2. Classify each emergency change by its owner in ADR 0008 §3.

   - **Bootstrap substrate or Ansible-owned Argo CD configuration** (pins,
     playbooks, `argocd-cm`, `argocd-cmd-params-cm`, `argocd-rbac-cm`, the
     repository Secret, the token Secrets, or the root Application): put the
     change in a reviewed `alexandria-infra` pull request against `main`, or
     revert it if the emergency change was not wanted. Run
     `python3 scripts/validate_repository.py all`, merge, then apply from the
     canonical trusted checkout:

     ```bash
     cd ansible
     ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml \
       --limit k3s_cluster,localhost --forks=1
     cd ..
     ```

     If the emergency change was a live patch, the playbook restores the
     declared source values; confirm they match. Never leave the Argo CD
     configuration in `alexandria-platform` instead of Ansible.

   - **Reconciled platform** (AppProjects, child Applications, Gateway, routes,
     certificates, Workload boundaries, or other resources below the root):
     open a pull request against `alexandria-platform` `main` containing the
     emergency declaration, or a revert of it if it was not wanted. Run the
     platform repository's own credential-free
     `python3 scripts/validate_repository.py all` from its checkout, wait for
     the protected-branch `validate` check, merge, and let Argo CD reconcile.
     Revert unwanted live patches to Argo-managed resources instead of editing
     Git branch protection or Argo CD tracking.

3. Confirm Git access and the handoff are healthy:

   ```bash
   python3 scripts/verify_platform.py --gate repository-scope --context alexandria-talos
   python3 scripts/verify_platform.py --gate root-handoff --context alexandria-talos
   kubectl --context alexandria-talos -n argocd get applications -o wide
   ```

   `root` must be the only Application in project `default`, Synced and
   Healthy at `clusters/homelab`, with `platform` and `mouseion` AppProjects
   present.

4. Confirm nothing is left of the incident. If the built-in administrator was
   turned on and is still on, first turn it off as in
   [break-glass access](break-glass-argocd-port-forward.md). A `site.yml` run in
   step 2 has already done so:

   ```bash
   ps -C kubectl -o pid=,args= | grep -F 'port-forward svc/argocd-server' \
     || echo 'no port-forward process'
   python3 scripts/verify_platform.py --gate argocd-local-access --context alexandria-talos
   ```

   No port-forward process may remain. `argocd-local-access` passes only when
   the administrator is off and no local account, password hash, administrator
   or project token, project role or `argocd-initial-admin-secret` exists.

5. Run the local and end-to-end gates and write the sanitized report:

   ```bash
   python3 scripts/validate_repository.py all
   python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos
   python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos \
     --report docs/evidence/platform/
   git status --short
   ```

   The report must grant `BootstrapReady` with the empty allowlist, and
   `git status --short` must not include Vault, OpenTofu state, or secret
   files.

6. Commit the sanitized report (and the reviewed runbook or source changes)
   through the normal pull-request flow. If the emergency change altered the
   Ansible Vault or OpenTofu state as an accepted change, create and verify a
   new recovery bundle as in
   [docs/platform/recovery-bundle.md](recovery-bundle.md):

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   cd /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py create --source-root /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py verify
   ```

## Expected results

- Every emergency change is either captured in a reviewed source declaration on
  `alexandria-platform` `main` or `alexandria-infra` `main`, or reverted to the
  previous declaration; no live-only change remains.
- A re-run of the Bootstrap playbook reports `failed=0` and leaves the declared
  Cilium, Argo CD, repository, and token state; the second run does not drift.
- The root Application remains on protected `main` at `clusters/homelab`,
  Synced and Healthy, as the only Application in project `default`; both
  AppProjects exist; `repository-scope` and `root-handoff` pass.
- No temporary local account, password hash, CLI login, extra Secret, or
  port-forward remains, and `argocd-initial-admin-secret` is absent.
- `python3 scripts/validate_repository.py all` exits 0, no secret material is
  committed, and the new report under `docs/evidence/platform/` grants
  `BootstrapReady` with the empty allowlist.
- If the Vault or OpenTofu state changed, a new bundle is created and verified
  on Synology; the newest good bundle was never overwritten by hand.

## Hard stops

- Never move the root Application off protected `main` or point it at a test
  branch; never set `targetRevision` to anything other than `main` (`GITOPS-01`).
- Never merge directly to `alexandria-platform` `main`, bypass its protected
  `validate` check, disable branch protection, or commit unvalidated
  declarations (`GITOPS-10`).
- Never leave a live-only change, a temporary local login or the built-in
  administrator in place, and never record an admin password, token, private
  key, or Secret data.
- Never run `playbooks/site.yml` without `--limit k3s_cluster,localhost`; do not
  touch the Standalone VMs `db01` or `obj01`.
- Never commit Vault files, OpenTofu state, private keys, or tokens; keep the
  trusted files in the canonical git-ignored locations.
- When ownership overlaps, live state is ambiguous, or source cannot reproduce
  the previous verdict, stop trying to return to Git by hand and follow
  [rollback or rebuild](rollback-or-rebuild.md) or
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md) (`LIFE-06`).
- If a hard gate fails after the return, `LIFE-05` allows one source-level
  corrective attempt or 60 minutes of diagnosis, whichever comes first, then
  restore the previous declaration and rerun local and end-to-end gates.

## Rollback or rebuild

- If the return fails or drift persists while the datapath and ownership are
  still clear, revert the latest source change through its pull request and
  reapply the prior declaration with the Bootstrap playbook.
- If the cluster reports a forbidden legacy datapath, ambiguous datastore or
  datapath state, or an ownership overlap, stop and follow
  [rollback or rebuild](rollback-or-rebuild.md); when a rebuild is required, use
  [rebuild from empty Nodes](rebuild-from-empty-nodes.md).
- If Git, DNS, or sign-in is unavailable again during the return, use
  [break-glass access](break-glass-argocd-port-forward.md), apply the minimum
  emergency change, and repeat this runbook.
- If Vault or OpenTofu state must be restored, take the newest verified bundle
  as in [docs/platform/recovery-bundle.md](recovery-bundle.md), then investigate
  without deleting the newest good bundle.

## Retained evidence

Record under `docs/evidence/platform/` the UTC date and time, the incident
summary and which emergency changes were captured or reverted (without secret
values), the `alexandria-infra` and `alexandria-platform` pull request and
commit references, the commands run, the `site.yml` and second-run results, the
`repository-scope` and `root-handoff` results, confirmation that no temporary
local login, extra Secret, or port-forward remains, the `argocd-local-access`
result, the
`validate_repository.py all` result, and the `verify_platform.py` report path
with the final `BootstrapReady` verdict. Never record admin passwords, tokens,
private keys, passphrases, Vault values, OpenTofu state, kubeconfig contents,
or raw Secret data.
