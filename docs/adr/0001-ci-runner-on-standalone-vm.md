# CI runs on a standalone VM, not the k3s cluster

The homelab already runs a k3s cluster, so Actions Runner Controller is the obvious place to host GitHub self-hosted runners. We instead run CI on a dedicated `ci01` Standalone VM because arbitrary builds with root-equivalent Docker access must not share the blast radius of a single-control-plane, embedded-SQLite cluster. ARC's autoscaling complexity and cluster network access offer no benefit to the current outbound-only, single-concurrency workload, while this repo already provisions VMs from Template 9000.

## Considered Options

- **Actions Runner Controller on k3s** - rejected: control-plane blast radius, root-equivalent Docker access, and controller/webhook/CRD overhead for no scaling benefit.
- **Long-lived runner registration** - rejected in favour of single-job JIT registration (see ADR 0002). JIT registration limits registration lifetime but does not clean persistent VM state between jobs.
