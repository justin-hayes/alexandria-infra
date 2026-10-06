# Runner operations

This is the operating procedure for `ci01` and `services01`. It deliberately
keeps the GitHub App private key on `services01`; `ci01` receives only a
short-lived JIT runner configuration over its restricted SSH key.

## Provisioning

1. Create `ci01` and `services01` before configuring either machine. From the
   repository root, run `tofu fmt -check -recursive`, `tofu init`, `tofu plan`,
   and `tofu apply` in `tofu/`. Inspect the plan: it must contain only the
   existing `node01`-`node03` Nodes plus `ci01` (`192.168.0.13`, 4 vCPU, 8 GB,
   60 GB) and `services01` (`192.168.0.14`, 4 vCPU, 8 GB, 60 GB).
2. Run `./scripts/setup-github-runner.sh` and complete the GitHub App,
   installation on the `justin-hayes` account for `mouseion`, and dedicated CI
   SSH-key prompts. The App must have repository `Administration: write` and no
   contents permission. The repository default runner group (`1`) is used.
3. Put the generated values in an encrypted
   `ansible/group_vars/all/vault.yml`. Verify that the CI private key and
   `services01` host key are present, but never put the App private key on
   `ci01`.
4. Install the collection requirements and configure `services01` first:

   ```bash
   cd ansible
   ansible-galaxy collection install -r requirements.yml
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit services
   ```

5. Configure `ci01` after the controller is healthy:

   ```bash
   ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit ci
   ```

6. Apply the complete playbook once both Standalone VMs are reachable. Run it
   a second time and retain both outputs. The second run should report no
   changes except an explicitly time-varying JIT request if one is made during
   verification.

## Verification

Run the repository checks before touching the VMs:

```bash
cd tofu
tofu fmt -check -recursive
tofu init -backend=false
tofu validate
cd ../ansible
ansible-playbook -i inventory.yml --syntax-check playbooks/site.yml
ansible-playbook -i inventory.yml --syntax-check playbooks/verify-runner.yml
```

Run the host-bound checks after deployment:

```bash
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/verify-runner.yml
sudo -u runner docker buildx version
sudo -u runner git --version
```

The CI Ansible play installs the Debian 13 system libraries required to launch
Playwright Chromium and WebKit. If updating or independently checking WebKit's
requirements, use the Playwright version pinned by Mouseion from its checkout;
this command installs the OS dependencies and requires administrator privileges:

```bash
cd e2e
npx playwright install-deps webkit
```

The workflow should continue installing browser binaries with its existing
`npx playwright install chromium webkit` step. Do not add privileged dependency
installation to the job itself.

The verification playbook checks the active firewall and unattended-upgrade
timer on both VMs, the forced-command restrictions on `services01`, the active
one-job service and Docker access on `ci01`, and the absence of the App private
key on `ci01`. The runner listener must be connected. The running one-job
service owns JIT configuration requests; do not make a second direct request
while it is active.

From the control machine, test the restricted identity with its dedicated key
and pinned host key. A shell or command other than `request-jit` must fail;
PTY, agent forwarding, port forwarding, and X11 forwarding must also be
rejected. Do not use the management key for these tests.

Dispatch a smoke workflow from `justin-hayes/mouseion` twice, waiting for the
first run to finish before dispatching the second. The workflow must select
`self-hosted`, `linux`, `x64`, and `docker`, exercise Docker on `ci01`, and
perform a small build using a context committed to `mouseion`. The workflow is
repository-local because this runner cannot accept jobs from this infrastructure
repository. During each run, `ci01` must show one runner process and no more
than one active job. After each run, the old JIT registration must disappear
and a replacement runner must become available.

Record the date, commit, first and second Ansible summaries, workflow run IDs,
and any observed recovery timings alongside the deployment change. A live
workflow result is required for the infrastructure to be considered validated;
local syntax and unit tests do not replace it.

## Recovery

### `services01` unavailable

Stop only the controller to exercise this path:

```bash
sudo systemctl stop alexandria-jit-controller.service
sudo journalctl -u alexandria-runner.service -f
sudo systemctl start alexandria-jit-controller.service
```

`ci01` must remain in its single runner loop, retry the request, and recover
without editing runner state. The SSH request retries three times, then the
runner loop backs off exponentially from 10 seconds to a maximum of five
minutes. Confirm the next workflow job runs after the controller returns.

### Rotate credentials

To rotate the CI boundary, generate a new dedicated key pair, replace both
vault values, and reapply the playbook. Confirm the new key works and the old
key fails before removing the old private key from the control machine.

To rotate the GitHub App key, replace only `vault_github_app_private_key` and
reapply the `services` configuration. The App ID, installation, repository
target, CI key, and `ci01` do not change. The App key is never copied to
`ci01`.

For immediate CI-key revocation, remove the matching public-key line from
`/var/lib/alexandria-jit/.ssh/authorized_keys` on `services01` and restart SSH.
This does not require rotating the GitHub App key.

### Re-clone `ci01`

JIT registration is not host cleanup. Re-clone after a suspicious job or any
uncertain persistent change:

```bash
cd tofu
tofu apply -replace='module.standalone_vm["ci01"].proxmox_virtual_environment_vm.vm'
cd ../ansible
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml --limit ci
ansible-playbook -i inventory.yml --ask-vault-pass playbooks/verify-runner.yml --limit ci
```

This replaces only `ci01`; `services01`, its App key, repository registration,
and the CI SSH key remain unchanged. The second command rebuilds the runner host from
the Template and returns it to the service.

## Teardown

Stop the runner before removing the VMs, then destroy the OpenTofu-managed
resources after confirming the target plan:

```bash
ssh justin@192.168.0.13 'sudo systemctl stop alexandria-runner.service'
cd tofu
tofu plan -destroy
tofu destroy
```

The k3s Nodes are independent of the runner service. Use the k3s reset
playbook only when intentionally tearing down the cluster as well.
