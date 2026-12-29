# The Node disks grown to 96 GiB

Live evidence for [justin-hayes/alexandria-infra#348](https://github.com/justin-hayes/alexandria-infra/issues/348)
(ADR 0015 §3, `LIFE-08`). All times are UTC on 2026-12-29, from 19:37:25 to
20:04:55. The repository revision was
`af69814017724e7a79bd1ae0b0410c2c793c1d28`.

**Result:** all three Nodes have a 96 GiB disk and a 48 GiB `local-path` volume.
No VM was replaced and Mouseion's two claims kept their volumes.
All three verdicts are granted afterwards.

**Deviations:**

- An agent ran the runbook's commands through scripts, with the operator's
  approval. The scripts refused any plan other than the one expected change.
- The first attempt at the temporary admission to `obj01` failed at the SSH login,
  before any change there. The second one succeeded.

## Checks before the change

| Check | Result |
| --- | --- |
| Free space on `local-lvm` | 559 GiB, above the 150 GiB limit |
| Last partition on each Node's disk | `u-local-path-provisioner`, partition 5 |
| `local-path` volume on each Node | `ready`, 17179869184 bytes |
| `/srv/alexandria-recovery` | mounted from the Synology export as `nfs4` |
| `BootstrapReady` | granted, no report kept |

## Steps

Each plan was `0 to add, 1 to change, 0 to destroy`, and changed only that VM's
`disk.0.size` from 64 to 96, in place. Each bundle was made after that Node's
apply, and `verify` passed for the same bundle.

| Node | Recovery bundle | Site playbook | Restart | `BootstrapReady` granted |
| --- | --- | --- | --- | --- |
| `node03` | `alexandria-recovery-20261229T193936Z.tar.gz.gpg` | 7 changed, 0 failed | 19:41:20 | 19:45:25 |
| `node02` | `alexandria-recovery-20261229T194537Z.tar.gz.gpg` | 5 changed, 0 failed | 19:47:14 | 19:50:47 |
| `node01` | `alexandria-recovery-20261229T195058Z.tar.gz.gpg` | 5 changed, 0 failed | 19:52:38 | 19:56:43 |

After each restart, `BootstrapReady` was withheld at first and granted on a later
request, before the next Node started. For `node03` the failed gates were
`cilium-healthy`, `hubble-relay`, `cross-node-connectivity` and `root-handoff`,
while Cilium was still starting. No way back was needed.

After `node03` had grown, the volumes of `node02` and `node01` were still
17179869184 bytes.

## Checks after the change

| Check | Result |
| --- | --- |
| `volumestatus u-local-path-provisioner` on `node03`, `node02`, `node01` | `ready`, 51539607552 bytes on each |
| Final `tofu plan` | no changes |
| `BootstrapReady` | [granted, 14 gates PASS](20261229T195653Z-BootstrapReady.md) |
| `PlatformReady` | [granted, 17 gates PASS](20261229T195745Z-PlatformReady.md) |
| `MouseionReady` | [granted, 22 gates PASS](20261229T200455Z-MouseionReady.md) |
| `object-store.yml`, admission and removal | 1 changed and 0 failed, each time |
| Port 443 of `obj01` from the control machine, afterwards | closed |

| Claim | Before | After |
| --- | --- | --- |
| `mouseion-huggingface` | `Bound`, `pvc-db9f8d5d-3ef2-45a9-b5c1-4a127526dba7` | the same |
| `mouseion-stanza` | `Bound`, `pvc-c5d882f9-2d04-498f-b43d-928d9555edf9` | the same |
