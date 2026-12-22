# Ephemeral JIT runners with controller-mediated credentials

**Status: superseded by [ADR 0005](0005-no-self-hosted-ci-runner.md).** CI no longer uses a self-hosted runner. The rest of this record describes the retired design.

`ci01` executes untrusted build code, so each self-hosted runner uses a just-in-time (JIT) configuration, executes exactly one job, and exits; this limits registration lifetime but does not clean persistent VM state between jobs. No durable GitHub App private key or long-lived GitHub credential is stored on `ci01`: a bare systemd controller on `services01` holds an Ansible Vault-provisioned App private key and returns short-lived JIT configurations through an SSH forced command, with PTY and forwarding disabled for `ci01`'s authorized key. The v1 runner is scoped to the private repository `justin-hayes/mouseion`; the App is installed on the personal account with repository **Administration: write** and no contents permission.

## Consequences

- `services01` must be up for `ci01` to bootstrap; the runner retries with backoff until the controller answers.
- The controller is a required dependency and must be provisioned before `ci01` can register.
- `ci01` must be re-cloned to remove persistent changes left by a job.
- `ci01`'s restricted SSH key remains revocable and must be rotated after a suspected compromise.
