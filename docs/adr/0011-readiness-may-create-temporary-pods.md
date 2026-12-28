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
- gives each Pod a new random `alexandria-readiness-absent-<hex>` name. A name
  does not prove ownership: a Pod is its own only when the answer to creating it
  gave that name and a UID, and a creation that answers "already exists" fails
  the gate without deleting anything;
- runs the Pod with a `restricted` security context, no pull secret, and no
  Secret access, and credits it only while the cluster's copy still matches what
  was submitted;
- deletes each Pod it created on every outcome, by name with a UID precondition,
  and confirms by name that it is gone; a failed or unconfirmed removal fails the
  gate. The shared `alexandria.io/probe` label of a run only finds its Pods.

`mouseion-release` proves that each Node can pull the exact image digests with
`pullPolicy: Always` for a Pod that names no pull secret, under a ServiceAccount
that names none. It does not clear a Node's image cache or inspect its
containerd configuration.

The command's Kubernetes adapter creates only the Pod it generates and deletes
only a Pod with such a name under a UID precondition. Everything else ADR 0008
§4 says still holds.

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
