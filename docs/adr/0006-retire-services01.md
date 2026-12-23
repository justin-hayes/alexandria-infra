# Retire `services01` and leave Garage's host open

**Status: partly superseded by [ADR 0007](0007-garage-on-obj01.md) §1.** Garage is no longer undecided; the rest of this record stands.

`services01` is a Standalone VM with nothing left to do. Its only service was the JIT controller for `ci01`, and both are retired ([ADR 0005](0005-no-self-hosted-ci-runner.md)). ADR 0005 retained it with the Standalone VM baseline, and [ADR 0004](0004-shared-postgresql-on-db01.md) named it as Garage's intended home, but Garage has not moved there. We retire the VM and choose Garage's host separately.

## Decision

### §1 `services01` is retired

The repository no longer declares `services01`, and the VM is destroyed. This supersedes ADR 0005's statement that it is retained. The rest of ADR 0005 stands.

### §2 The Standalone VM baseline stays

The baseline applies to every Standalone VM, starting with `db01`. Having no Standalone VM declared is a valid state.

### §3 Garage's host is undecided

Garage stays on dev01 until [#121](https://github.com/justin-hayes/alexandria-infra/issues/121) chooses a host. This supersedes ADR 0004's statement that `services01` is its intended home. Garage still may not run on `db01` (ADR 0004 §1).

## Considered Options

- **Keeping `services01` for Garage**: rejected. The VM would sit idle until #121 is planned, and its size was never chosen for Garage.
