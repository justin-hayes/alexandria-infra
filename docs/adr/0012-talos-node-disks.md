# Talos Nodes get 64 GiB disks

**Status: partly superseded by [ADR 0015](0015-grow-node-disks.md).** It replaces the sizes in §1 and §2, and the consequence that changing the split later means reinstalling the Node. The rest of this record stands.

[ADR 0010](0010-move-nodes-to-talos.md) §4 gives the Talos **Nodes** the sizes of
the k3s Nodes: 4 cores, 8 GiB of memory, and a 32 GiB disk. On Talos that disk is
split into volumes, and 32 GiB does not leave enough room for Mouseion's images
and temporary files. The split is fixed when a Node is installed, so the size is
settled before the switch.

## Decision

### §1 Each Talos Node has a 64 GiB disk

This supersedes the sizes in ADR 0010 §4. Each Node keeps 4 cores and 8 GiB of
memory. The rest of ADR 0010 stands.

### §2 The disk is split between `local-path` and Talos

- 16 GiB is the `local-path` volume.
- At most 44 GiB is `EPHEMERAL`, Talos's own volume for images, logs, and
  temporary files.
- The rest is for Talos's system partitions.

A 32 GiB disk leaves 11 GiB for `EPHEMERAL`. The k3s Nodes already hold about
3 GiB of images each without Mouseion, and one Mouseion container may use 10 GiB
of temporary storage (`WORKLOAD-06`). Together they do not fit in 11 GiB, and a
Node that runs out of space evicts Pods.

## Consequences

- Changing the split later means reinstalling the Node.
- `CONTEXT.md` gives the disk size of a **Node**. That entry changes at the
  switch, with the others that ADR 0010 lists.

## Considered Options

- **One 64 GiB disk**: chosen. It keeps the single-disk layout that the trial
  proved, with room for Mouseion.
- **Keep 32 GiB**: rejected. It leaves 11 GiB for `EPHEMERAL`, which is too little
  for the reasons in §2.
- **A second disk for `local-path`**: rejected. It adds a disk to declare and
  select on every Node, and one larger disk gives the same space.
