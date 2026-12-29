# The Node disks grow to 96 GiB in place

**Status: accepted.**

[ADR 0012](0012-talos-node-disks.md) gives each **Node** a 64 GiB disk with 16 GiB
for `local-path` volumes. Mouseion's two claims request 15 GiB of that on
`node02`. Metrics and logs need space too, and a `local-path` claim cannot be
enlarged after it is made.

ADR 0012 also says that changing the split means reinstalling the Node. That is no
longer the only way: Talos can grow a user volume into free space directly after
it, and the `local-path` volume is the last partition on the disk.

## Decision

### §1 Each Node has a 96 GiB disk, with 48 GiB for `local-path`

This supersedes the sizes in ADR 0012 §1 and §2. On all three Nodes:

| Part | Before | Now |
| --- | --- | --- |
| Disk | 64 GiB | 96 GiB |
| `local-path` volume | 16 GiB | 48 GiB |
| `EPHEMERAL`, at most | 43 GiB | 43 GiB |

`EPHEMERAL` stays at the 43 GiB already configured, where ADR 0012 §2 allowed up to
44 GiB. With 4.01 GiB for Talos's system partitions, the parts take
4.01 + 43 + 48 = 95.01 GiB. Each Node keeps 4 cores and 8 GiB of memory.

### §2 The `local-path` volume grows in place

The `UserVolumeConfig` for `local-path` sets `grow: true` and `maxSize: 48GiB`.
Once the disk is larger, Talos grows the volume at the next boot, up to `maxSize`.
The Node is not reinstalled and the data on the volume is kept, so Mouseion does
not download its models again.

`minSize` stays 16 GiB, so the same configuration is valid on a Node that has not
grown yet.

A plan that would replace or destroy a VM is not applied, because that would lose
its disk.

### §3 The Nodes grow one at a time, and a disk does not shrink

The order is `node03`, then `node02`, then `node01`. The next Node starts only
after `BootstrapReady` passes.

Each Node's disk resize, Talos configuration application and restart happen
before the next Node starts. The configuration is applied only to the current
Node with `-e talos_configure_node=<node>` on the site playbook, so a later Node
keeps the old configuration and its 16 GiB volume until its turn.

Each Node restarts once its disk is larger. Restarting `node02` interrupts
Mouseion. Restarting `node01` interrupts the Kubernetes API.

A disk cannot shrink, so there is no way back to 64 GiB in place:

- If a Node does not grow, its volume is unchanged and it keeps running at 16 GiB.
- If a Worker does not start, replace that Node with the targeted replacement in
  the [existing runbook](../platform/update-talos-nodes.md#rollback-or-rebuild)
  and start only it, so later un-grown Nodes are untouched. Its `local-path`
  data is lost.
- If the Master (`node01`) does not start, it holds the only copy of etcd, so
  the cluster is rebuilt from empty Nodes with
  [rebuild from empty Nodes](../platform/rebuild-from-empty-nodes.md). Its
  `local-path` data is lost.

All three Nodes, grown or rebuilt, are declared with the same disk size and volume
configuration, so that they stay alike.

## Consequences

- This supersedes the consequence in ADR 0012 that changing the split later means
  reinstalling the Node. The `local-path` volume can grow without a reinstall.
  Making a disk smaller still means rebuilding the Node.
- `local-path` volumes are still not backed up.
- `CONTEXT.md` gives the disk size of a Node. That entry changes when the Nodes
  have grown.

## Considered Options

- **Grow the disk and the `local-path` volume in place**: chosen. It makes room
  for metrics and logs beside Mouseion and keeps the existing volumes.
- **Reinstall each Node with the new split**: rejected. It loses the Node's
  `local-path` data, and growing in place gives the same sizes.
- **Keep 16 GiB for `local-path`**: rejected. Mouseion's claims leave 1 GiB of it
  on `node02`, which is too little for metrics and logs.
- **A second disk for `local-path`**: rejected, for the reason in ADR 0012.
