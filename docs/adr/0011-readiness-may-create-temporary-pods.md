# The readiness command may create temporary probe Pods

**Status: accepted.**

[ADR 0008](0008-cilium-gateway-and-readiness-command.md) §4 says the readiness
command never changes the cluster. `MouseionOnboardingReady` must prove that
every **Node** can pull Mouseion's images by digest with no pull secret, and only
a kubelet pulling them proves that. A server-side dry run pulls nothing, reading
objects shows only what was declared, and fetching from the registry on the
control machine says nothing about the Nodes. This ADR makes one narrow
exception to ADR 0008 §4.

## Decision

A gate may create temporary probe **Pods** only when what it must prove cannot be
observed read-only. Today that is one gate, `mouseion-release`. Such a gate:

- uses the admin context;
- gives each Pod a new `alexandria-readiness-absent-<hex>` name, so that it
  cannot collide with anything;
- runs the Pod with a `restricted` security context, no pull secret, and no
  Secret access;
- deletes its Pods on every outcome and confirms that they are gone; a removal it
  cannot confirm fails the gate.

The command's Kubernetes adapter creates only the Pod it generates and deletes
only Pods with such a name. Everything else ADR 0008 §4 says still holds.

## Consequences

- A run changes the cluster for a few minutes: the Pods count against the
  namespace's quota, and the images stay in each Node's cache.
- A run that is killed outright can leave Pods behind. They carry the
  `alexandria.io/probe` label.

## Considered Options

- **Temporary probe Pods**: chosen, for the reason above.
- **Keep the command read-only and check the pull by hand**: the verdict would no
  longer cover it, and ADR 0008 makes the command, not a manual step, the
  evidence that the platform works.
