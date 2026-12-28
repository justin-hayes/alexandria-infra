# Rebuild from empty Nodes

This runbook rebuilds the three-Node cluster from empty Nodes and the newest
verified recovery bundle to `BootstrapReady`. It covers `BOOT-07`, `BOOT-08`,
`LIFE-05`, `LIFE-06`, and `LIFE-11`, and reflects ADR 0008 §1 through §4:
Cilium is the only edge, socket load balancing stays out of Pods, Ansible owns
all Argo CD configuration, and one readiness command decides readiness.

Run everything from the trusted control machine unless a step names a Node.
The canonical trusted checkout is `/home/justin/Code/alexandria-infra`.

## Prerequisites

- Three empty Nodes `node01` (`192.168.0.10`, Master), `node02`
  (`192.168.0.11`, Worker), and `node03` (`192.168.0.12`, Worker) reachable by
  SSH as configured in `ansible/inventory.yml`. If a cluster Node VM was
  removed, do not run OpenTofu yet: restore and verify the recovery bundle and
  install its OpenTofu state and variables first (steps 3 and 4), then use only
  a saved plan that changes the three cluster Nodes and nothing on the
  Standalone VMs `db01` or `obj01` (step 5).
- `python3`, `kubectl`, `helm` 3.x (not 4), `ansible-playbook`, and the Ansible
  collections from `ansible/requirements.yml` on the trusted control machine.
- The Python packages `kubernetes==32.0.1`, `ansible-core==2.19.2`, and
  `netaddr==1.3.0`, all in the Python that runs `ansible-playbook`. The first
  play of `site.yml` checks for the tools, `kubernetes`, and `netaddr`, and
  stops before it changes a Node.
- If a cluster Node VM is missing, the `tofu` CLI and the Proxmox API token
  environment variables from `docs/spec/build-spec.md`, used only in step 5
  after the recovered OpenTofu state and variables are installed.
- The Synology NFS export `192.168.0.189:/volume1/alexandria-recovery`
  mounted at `/srv/alexandria-recovery` (from `docs/platform/recovery-bundle.md`),
  with the share's Synology snapshot requirement for `LIFE-08` checked and
  recorded as required in that runbook, and writable only for this rebuild.
- A clean checkout of this repository, the recovery bundle passphrase, and the
  Ansible Vault passphrase outside the repository. Never put either passphrase
  on a command line or in a log.
- The operator's admin kubeconfig at `~/.kube/config` with context
  `alexandria-talos`; the site playbook writes this context.
- `api.github.com` reachable from the control machine. The `repository-scope`
  gate sends one read-only `GET` there; during a GitHub outage it is an
  evaluation error (exit 2) and no verdict is granted.
- From step 9 on, the readiness command runs without `--context` and uses the
  [read-only credential](readonly-credential.md), which step 8 issues.
- For step 10, the operator with their GitHub account, a web browser and the
  `argocd` CLI.

## Authoritative inputs

- The newest verified bundle in `RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery`.
  Its contents are defined in
  [docs/platform/recovery-bundle.md](recovery-bundle.md): both Ansible Vault
  files, every OpenTofu state and variable file from both `tofu/` and
  `tofu/external/`, the manifest, and `recovery/non-secret-inputs.json`.
- `ansible/inventory.yml` and `ansible/group_vars/all/vars.yml`: the pinned
  substrate values (the Talos and Kubernetes pins, Cilium `1.20.6`, Gateway API `v1.6.3`,
  Argo CD chart `10.20.14` and `v3.6.7`, context `alexandria-talos`).
- `scripts/recovery_bundle.py`, `scripts/verify_platform.py`,
  `scripts/validate_repository.py`, and the Bootstrap playbooks
  `ansible/playbooks/reset.yml`, `ansible/playbooks/site.yml`,
  `ansible/playbooks/bootstrap-network.yml`,
  `ansible/playbooks/bootstrap-argocd.yml`, and
  `ansible/playbooks/bootstrap-credentials.yml` at the checkout's merged
  revision.
- `docs/validation/readiness-allowlist.json`, whose `BootstrapReady` section
  must be empty, and `docs/validation/ownership.json`.
- The non-secret Bitwarden recovery inputs in `docs/bitwarden/runtime-authority.md`.

## Commands

1. Confirm the Synology share is mounted from the declared export. Stop if the
   output does not show `192.168.0.189:/volume1/alexandria-recovery` at
   `/srv/alexandria-recovery`:

   ```bash
   findmnt -T /srv/alexandria-recovery -o TARGET,SOURCE,FSTYPE
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   ```

2. If a cluster still answers, confirm it holds no application, Ingress, PVC,
   or PV outside `kube-system`:

   ```bash
   kubectl --context alexandria-talos get ingress,pvc,pv -A
   kubectl --context alexandria-talos get pods -A
   ```

3. Verify the newest bundle on the share and restore it into a new empty,
   mode `0700` directory:

   ```bash
   python3 scripts/recovery_bundle.py verify
   RESTORE_DIR="$(mktemp -d "${HOME}/.cache/scratch/alexandria-restore.XXXXXX")"
   chmod 700 "$RESTORE_DIR"
   python3 scripts/recovery_bundle.py restore --to "$RESTORE_DIR"
   ```

4. From the repository root of the clean checkout, install the restored trusted
   files into their git-ignored locations without printing them, then remove the
   temporary restore directory:

   ```bash
   install -d -m 0700 ansible/group_vars/all tofu tofu/external
   install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/vault.yml" \
     ansible/group_vars/all/vault.yml
   install -m 0600 "$RESTORE_DIR/ansible/group_vars/all/bitwarden-vault.yml" \
     ansible/group_vars/all/bitwarden-vault.yml
   find "$RESTORE_DIR/tofu" -maxdepth 1 -type f \
     \( -name '*.tfstate' -o -name '*.tfstate.backup' -o -name '*.tfvars' \) \
     -exec install -m 0600 {} tofu/ \;
   find "$RESTORE_DIR/tofu/external" -maxdepth 1 -type f \
     \( -name '*.tfstate' -o -name '*.tfstate.backup' -o -name '*.tfvars' \) \
     -exec install -m 0600 {} tofu/external/ \;
   rm -rf "$RESTORE_DIR"
   git check-ignore ansible/group_vars/all/vault.yml \
     ansible/group_vars/all/bitwarden-vault.yml tofu/terraform.tfstate \
     tofu/terraform.tfvars tofu/external/terraform.tfstate \
     tofu/external/terraform.tfvars
   git status --short
   ```

   `git status --short` must be clean apart from your known checkout changes;
   the restored vault, state, and variable files stay untracked and git-ignored.

5. Only if a cluster Node VM (`node01`, `node02`, or `node03`) is missing and
   must be recreated, run OpenTofu now, after the recovered OpenTofu state and
   variables are installed. From the repository root, initialize with the
   homelab Proxmox endpoint, token, and TLS settings (never record the token
   value) and create a saved plan:

   ```bash
   cd tofu
   export PROXMOX_VE_ENDPOINT=... PROXMOX_VE_API_TOKEN=...
   export PROXMOX_VE_INSECURE=true
   tofu init
   tofu plan -out=recovery-node-plan
   tofu show -json recovery-node-plan | jq -r '
     .resource_changes[]?
     | select(.change.actions != ["no-op"])
     | "\(.change.actions | join(",")) \(.address)"'
   ```

   Every non-no-op address in the output must start with one of the three
   cluster Node addresses `module.vm["node01"]`, `module.vm["node02"]`, or
   `module.vm["node03"]`. Stop without applying if the plan shows any change to
   `module.standalone_vm["db01"]`, `module.standalone_vm["obj01"]`, or any
   resource outside the three cluster Nodes. Only after confirming the plan
   excludes the Standalone VMs, apply the saved plan and return to the
   repository root:

   ```bash
   tofu apply recovery-node-plan
   rm -f recovery-node-plan
   cd ..
   ```

   The plan must not attempt to recreate existing infrastructure; use only the
   recovered state installed in step 4.

6. From `ansible/`, run the destructive reset once and the full pinned site
   playbook twice with the same limit, then return to the repository root. The
   limit keeps changes off the Standalone VMs `db01` and `obj01`:

   ```bash
   cd ansible
   ansible-playbook -i inventory.yml playbooks/reset.yml
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit k3s_cluster,localhost --forks=1
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit k3s_cluster,localhost --forks=1
   cd ..
   ```

   `site.yml` imports `bootstrap-network.yml` (Gateway API CRDs and Cilium),
   then `bootstrap-credentials.yml` (the `external-secrets` Namespace and the
   two Bitwarden token Secrets), then `bootstrap-argocd.yml` (pinned Argo CD,
   repository Secret, and staged root handoff). The token Secrets must exist
   before Argo CD advances the root to the complete catalog, because the ESO
   stores and canaries that must become Healthy depend on them.

7. From the repository root, run the credential-free and end-to-end gates. The
   rebuilt cluster has no
   [read-only credential](readonly-credential.md) yet, so name the admin context
   until step 8 has issued it:

   ```bash
   python3 scripts/validate_repository.py all
   python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos
   python3 scripts/verify_platform.py --verdict BootstrapReady --context alexandria-talos --report docs/evidence/platform/
   kubectl --context alexandria-talos get nodes
   kubectl --context alexandria-talos -n argocd get applications
   ```

8. After the handoff, issue the read-only credential. It replaces the file left
   from the old cluster, and the readiness command uses it from here on without
   `--context`:

   ```bash
   scripts/issue-readonly-credential.sh
   ```

9. Continue on the same clean checkout to `PlatformReady`. Wait for the root
   Application and its reconciled platform Applications to be Synced and
   Healthy at the complete catalog, then verify the rebuilt private DNS
   Service address and the external git-ignored inputs. The private DNS Service
   address is not committed; it must agree with `private_dns_address` in
   git-ignored `tofu/external/terraform.tfvars`. Also verify `tailnet_hosts`
   matches the current tailnet devices and that `desec_token_id`,
   `tailnet_operator_login`, and `tailnet_shared_access` are present there. Do
   not print or commit the tfvars contents:

   ```bash
   kubectl --context alexandria-talos -n argocd get application root
   kubectl --context alexandria-talos -n argocd get applications
   kubectl --context alexandria-talos -n platform-dns get service private-dns \
     -o jsonpath='{range .status.loadBalancer.ingress[*]}{.ip}{"\n"}{end}'
   ```

   If the Service has no single IPv4 Tailscale address, or its address differs
   from `private_dns_address`, stop before applying split DNS. Once the
   Service has one stable IPv4 address, update git-ignored
   `tofu/external/terraform.tfvars` on the trusted control machine (never a
   tracked file) with `private_dns_address` and any changed `tailnet_hosts`
   device addresses, repeating the pre-apply comparison and reviewed plan from
   [docs/platform/private-dns-split.md](private-dns-split.md). Apply split DNS
   only after that comparison matches and the plan shows only
   `tailscale_dns_split_nameservers.apps`:

   ```bash
   python3 scripts/verify_platform.py --gate split-dns
   python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/
   ```

   If split DNS is already applied for the rebuilt Service address, verify the
   Tailscale mapping and the `split-dns` gate; if the mapping is absent or
   points at an old address, reapply it through `tofu -chdir=tofu/external`
   with `TAILSCALE_API_KEY` and `DESEC_API_TOKEN` supplied only as environment
   credentials as documented in
   [docs/platform/private-dns-split.md](private-dns-split.md). Never edit split
   DNS directly in the Tailscale admin console.

10. Before relying on GitHub sign-in, the operator proves it on the rebuilt
    cluster. The `argocd-sso` gate cannot sign in to GitHub. Sign in at
    `https://argocd.apps.justinhayes.me` in a private browser window, then with
    the CLI as in
    [Sign in from the command line](argocd-oauth-app.md#sign-in-from-the-command-line).
    Then evaluate the live policy for the operator's numeric ID and for another
    user's, here `1`:

    ```bash
    argocd admin settings rbac can 1644362 sync applications '*/*' \
      --namespace argocd --context alexandria-talos
    argocd admin settings rbac can 1 get applications '*/*' \
      --namespace argocd --context alexandria-talos
    ```

    The first answers `Yes`. The second answers `No` and exits 1. A warning
    that `role:admin` is not in the policy is expected, because that role is
    built in.

11. If rebuild diagnosis changed the Ansible Vault or OpenTofu state as an
   accepted change, or step 9 changed git-ignored `tofu/external/terraform.tfvars`,
   create and verify a new bundle from the same checkout used for this rebuild
   (the canonical trusted checkout below; substitute its path with the checkout
   root if you used another clean checkout) as in
   [docs/platform/recovery-bundle.md](recovery-bundle.md):

   ```bash
   export RECOVERY_BUNDLE_DIR=/srv/alexandria-recovery
   cd /home/justin/Code/alexandria-infra
   python3 scripts/recovery_bundle.py create --source-root "$(pwd)"
   python3 scripts/recovery_bundle.py verify
   ```

## Expected results

- The Synology snapshot check in `docs/platform/recovery-bundle.md` is recorded
  under `docs/evidence/platform/` and shows snapshots enabled and scheduled with
  `LIFE-08` retention covering ten transaction and twelve monthly versions.
- `recovery_bundle.py verify` exits 0 and reports the newest bundle path and
  file count; `restore` exits 0 and the temporary directory is removed.
- `git check-ignore` matches all restored vault and OpenTofu files; nothing
  secret is committed.
- If OpenTofu ran, the saved plan listed only cluster Node addresses under
  `module.vm["node01"]`, `module.vm["node02"]`, and `module.vm["node03"]`, with
  no change to `module.standalone_vm["db01"]` or `module.standalone_vm["obj01"]`.
- `reset.yml` exits 0 with `failed=0`, removes the previous cluster state, and
  reboots all three Nodes. The first `site.yml` run installs the pinned
  substrate; the second run exits 0 with `failed=0` and leaves the same
  persistent state.
- `kubectl get nodes` shows exactly `node01`, `node02`, and `node03`, all
  Ready on the pinned `kubernetes_version`.
- `verify_platform.py --verdict BootstrapReady --context alexandria-talos` exits 0
  with `BootstrapReady: granted` and an empty allowlist; the report is written
  under `docs/evidence/platform/`.
- The complete-catalog root Application and reconciled platform Applications
  are Synced and Healthy at `clusters/homelab` on `main`; the rebuilt
  `platform-dns/private-dns` Service has one IPv4 address matching git-ignored
  `private_dns_address` in `tofu/external/terraform.tfvars`, and `tailnet_hosts`
  matches current tailnet devices. Split DNS maps `apps.justinhayes.me` to that
  address and `verify_platform.py --gate split-dns` exits
  0.
- `verify_platform.py --verdict PlatformReady --report
  docs/evidence/platform/` exits 0 with `PlatformReady: granted`; all
  PlatformReady gates pass and the report is written under
  `docs/evidence/platform/`.
- The operator's browser and CLI sign-in work, and the policy allows the
  operator's ID and refuses user ID `1`.
- No Vault passphrase, bundle passphrase, secret value, private key, token,
  live private address in tracked Git, or decrypted bundle content appears in
  output or is left in a temporary directory.

## Hard stops

- A missing or wrong Synology share, missing Synology snapshots or retention not
  covering the ten transaction and twelve monthly bundle versions (`LIFE-08`), a
  bundle that fails `verify`, a wrong passphrase, a damaged or tampered bundle, a
  failed restore, or an existing restore target path. Stop; never delete or
  overwrite the newest good bundle.
- Any application, Ingress, PVC, or PV outside `kube-system` on a cluster that
  still answers; a missing Ansible Vault or OpenTofu state file in either
  `tofu/` or `tofu/external/`; or a missing requirement in
  `docs/bitwarden/runtime-authority.md`.
- Any forbidden legacy datapath resource after the rebuild: Traefik, ServiceLB,
  Flannel, or kube-proxy. This is ambiguous datapath state (`BOOT-07`); reset
  and rebuild again rather than editing the live datapath.
- A failed network or Argo CD hard gate that remains after one source-level
  corrective attempt or 60 minutes of diagnosis (`LIFE-05`); restore the prior
  declaration and follow
  [rollback or rebuild](rollback-or-rebuild.md) rather than improvising.
- The rebuilt `platform-dns/private-dns` Service is missing, has no single IPv4
  Tailscale address, or its address differs from git-ignored
  `private_dns_address` in `tofu/external/terraform.tfvars`, or the required
  tfvars inputs (`desec_token_id`, `tailnet_hosts`, `tailnet_operator_login`,
  `tailnet_shared_access`, `private_dns_address`) are missing or invalid. Stop
  before applying split DNS; correct the git-ignored inputs and repeat the
  pre-apply comparison and reviewed plan in
  [docs/platform/private-dns-split.md](private-dns-split.md).
- A failed sign-in in step 10, or a policy answer other than `Yes` for the
  operator and `No` for user ID `1`. Do not rely on GitHub sign-in; see
  [argocd-oauth-app.md](argocd-oauth-app.md).
- A `split-dns` gate failure after apply, or any plan outside
  `tailscale_dns_split_nameservers.apps`. Stop and follow
  [docs/platform/private-dns-split.md](private-dns-split.md).
- Never run OpenTofu before restoring the newest verified bundle and installing
  its OpenTofu state and variables; never apply a plan that changes `db01`,
  `obj01`, or any resource outside the three cluster Nodes. Stop on any such
  plan.
- Never run `playbooks/site.yml` without `--limit k3s_cluster,localhost`; never
  run `playbooks/reset.yml` when `db01` or `obj01` would be targeted.
- Never leave `$RESTORE_DIR` or decrypted bundle files behind, never print
  restored contents, never commit the recovered vault or OpenTofu files, and
  never pass a passphrase on a command line or in an environment variable.
- Never turn the built-in Argo CD administrator on during a rebuild: the
  playbook leaves it off with no `argocd-initial-admin-secret`, and sign-in is
  through GitHub. Recovery uses
  [break-glass access](break-glass-argocd-port-forward.md).

## Rollback or rebuild

- If `verify` or `restore` fails, keep the newest good bundle and follow
  [docs/platform/recovery-bundle.md](recovery-bundle.md); restore the previous
  verified bundle before diagnosing.
- If `reset.yml` or `site.yml` fails before the network or Argo CD stage,
  correct the reported input and rerun from the failing step; if the failure is
  after a hard gate, restore the prior declaration and choose rollback or a
  clean rebuild as in [rollback or rebuild](rollback-or-rebuild.md).
- If the recreated network is ambiguous or a legacy datapath resource appears,
  run `playbooks/reset.yml` and this runbook again from empty Nodes (`BOOT-07`,
  `LIFE-06`).
- If Argo CD access is needed while Git, DNS, or sign-in is down, use
  [break-glass access](break-glass-argocd-port-forward.md), then
  [return to Git](return-to-git.md). Do not leave a temporary local login.
- If the cluster is needed but the prior declaration cannot reproduce its
  verdict, preserve the newest good bundle and rebuild again; never destroy the
  bundle as part of recovery.

## Retained evidence

Record under `docs/evidence/platform/` the UTC start and end times, the
Synology snapshot check result (`LIFE-08`), the repository revision and
component pins, the bundle path and `verify` result, any OpenTofu plan address
list and apply result, the `reset.yml` and both `site.yml` run summaries, the
`git check-ignore` and `git status` results, the sanitized private DNS address
comparison and split-DNS reapply/verification result, the operator's browser and
CLI sign-in results, both policy answers, and the
`verify_platform.py` report path with the final `BootstrapReady` and
`PlatformReady` verdicts. Record any failure and the rollback or rebuild
action. Never record bundle contents, passphrases, Vault values, OpenTofu
state, secret values, tokens, private keys, live private addresses in tracked
Git, kubeconfig contents, or raw Secret data.
