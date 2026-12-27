# Local storage move from k3s to Argo CD

Live evidence for [#259](https://github.com/justin-hayes/alexandria-infra/issues/259)
(`BOOT-03`, `WORKLOAD-07`, ADR 0010 §6). All times are UTC on 2026-12-27.

## Revisions

| Repository | Revision | Change |
| --- | --- | --- |
| `alexandria-infra` | `040c178d6fbaa08dcb657ed1c3d237818b287d1e` (#262) | k3s runs with `--disable=local-storage` |
| `alexandria-platform` | `a7d753c6ece30af27f80d556b14d532d4e9b16e0` (justin-hayes/alexandria-platform#57) | Application `local-path-storage`, sync wave 12 |

Provisioner `v0.0.39`, Argo CD `v3.6.7`, k3s `v1.36.8+k3s1`.

## Times

| Time | Event |
| --- | --- |
| Before 21:30 | No volume and no claim existed; checked again right before the platform merge |
| 21:30:53 | Infra change merged |
| 21:52:45 to 21:55:35 | The accepted playbook run |
| 21:55:57 | Platform change merged, after k3s's Deployment and StorageClass were confirmed gone |
| 22:01:12 | Argo CD synced the package |
| 22:01:35 to 22:01:56 | Data test |
| 22:02:05 to 22:02:39 | Gates |

The cluster had no storage class from the first playbook run, before 21:33:25,
until 22:01:12. Nothing used one.

## Playbook

`site.yml` with `--limit k3s_cluster,localhost --forks=1`, final recap:

| Host | ok | changed | unreachable | failed |
| --- | --- | --- | --- | --- |
| `192.168.0.10` | 47 | 2 | 0 | 0 |
| `192.168.0.11` | 31 | 3 | 0 | 0 |
| `192.168.0.12` | 31 | 3 | 0 | 0 |
| `localhost` | 83 | 4 | 0 | 0 |

Earlier runs stopped because of the control machine, not the cluster:

- No Helm 3 was selected.
- The Python `kubernetes` package was missing.
- The Vault password was not accepted.
- No accepted SSH key was offered.
- The `ansible.utils` collection was missing. The pinned k3s collection uses it,
  but `ansible/requirements.yml` does not list it.

The recap of one more run, which restarted k3s at 21:40, was not kept.

## Data test

A temporary namespace held a 1 GiB claim and a Pod with the pinned `agnhost`
image that `platform-smoke` uses. The Pod wrote a 16 MiB random file, was
deleted, and was created again on the same claim. Both Pods ran on `node03`.

| Pod | SHA-256 of the file |
| --- | --- |
| First | `ee98abf974d7a90950da3e01815c7e8063a8823d3c79c7d4fea4ddc2f4d44043` |
| Second | `ee98abf974d7a90950da3e01815c7e8063a8823d3c79c7d4fea4ddc2f4d44043` |

The checksums match. After the namespace was deleted, no volume, claim or
temporary namespace was left.

## Final state

- `kube-system/local-path-provisioner`: NotFound.
- StorageClasses: only `local-path`, the default, from `rancher.io/local-path`.
- Application `local-path-storage`: Synced and Healthy.

## Gates

| Gate or verdict | Result |
| --- | --- |
| `storage` | PASS |
| `BootstrapReady` | granted, all 13 gates PASS |
| `PlatformReady` | withheld: `metrics` FAIL, allowlisted to [#260](https://github.com/justin-hayes/alexandria-infra/issues/260) |

`split-dns` could not be evaluated in the `PlatformReady` run, because that
checkout had no OpenTofu variables file. Run on its own from the main checkout
afterwards: PASS. Every other `PlatformReady` gate passed.
