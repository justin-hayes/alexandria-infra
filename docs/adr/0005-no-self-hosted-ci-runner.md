# CI no longer uses a self-hosted runner

**Status: partly superseded by [ADR 0006](0006-retire-services01.md) §1.** `services01` is no longer retained. The rest of this record stands.

CI ran on a self-hosted GitHub Actions runner on the `ci01` Standalone VM ([ADR 0001](0001-ci-runner-on-standalone-vm.md)), fed just-in-time configurations by a controller on `services01` ([ADR 0002](0002-ephemeral-jit-runners-controller-mediated.md)). We retire both: CI no longer uses a self-hosted runner, and this repository no longer declares `ci01` or the controller. This supersedes ADR 0001 and ADR 0002.

`services01` is retained as a Standalone VM with the Standalone VM baseline.

## Consequences

- Workflows must not target self-hosted labels. CI jobs run on GitHub-hosted runners.
- The GitHub App, its private key, and the restricted CI SSH key are no longer needed.
- Removing the declarations does not remove what is already running. The live decommission is [#75](https://github.com/justin-hayes/alexandria-infra/issues/75).
