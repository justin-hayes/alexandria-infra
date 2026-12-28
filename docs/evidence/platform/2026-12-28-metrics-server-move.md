# Metrics Server move from k3s to Argo CD

Live evidence for [#260](https://github.com/justin-hayes/alexandria-infra/issues/260)
(`BOOT-03`, `LIFE-02`, `LIFE-05`, ADR 0010 §6). All times are UTC.

## Revisions

| Repository | Revision | Change |
| --- | --- | --- |
| `alexandria-infra` | `2e218883958529bdb6d6ea19f971817c8f8f665d` (#264) | k3s runs with `--disable=metrics-server` |
| `alexandria-platform` | `e1cde90512d239817e84677558455c83c4bc940a` (justin-hayes/alexandria-platform#58) | Application `metrics-server`, sync wave 13 |

Metrics Server `v0.9.2`, Argo CD `v3.6.7`, k3s `v1.36.8+k3s1`.

## Times

| Time | Event |
| --- | --- |
| 2026-12-27 23:13:39 | Infra change merged |
| Between 2026-12-27 23:13:39 and 2026-12-28 05:54:02 | The playbook run. The operator reports that it took at most three minutes; the exact start was not recorded |
| 2026-12-28 05:54:02 | k3s's copy confirmed gone |
| 2026-12-28 05:58:00 | Platform change merged |
| 2026-12-28 05:59:38 | Argo CD synced the package |
| 2026-12-28 06:00:02 | Application seen Synced and Healthy |
| 2026-12-28 06:00:16 to 06:00:50 | Gates |

`kubectl top` did not work from the playbook run until the package was ready.
Nothing else uses metrics.

## Playbook

`site.yml` with `--limit k3s_cluster,localhost --forks=1`, recap:

| Host | ok | changed | unreachable | failed |
| --- | --- | --- | --- | --- |
| `192.168.0.10` | 47 | 2 | 0 | 0 |
| `192.168.0.11` | 31 | 3 | 0 | 0 |
| `192.168.0.12` | 31 | 3 | 0 | 0 |
| `localhost` | 85 | 4 | 0 | 0 |

## Before the platform merge

These answered NotFound:

- in `kube-system`: the Deployment, Service and ServiceAccount `metrics-server`,
  and the RoleBinding `metrics-server-auth-reader`;
- the `APIService` `v1beta1.metrics.k8s.io`;
- the ClusterRoles `system:aggregated-metrics-reader` and
  `system:metrics-server`;
- the ClusterRoleBindings `metrics-server:system:auth-delegator` and
  `system:metrics-server`.

## Final state

- `kube-system/metrics-server`: NotFound.
- Application `metrics-server`: Synced and Healthy.
- `APIService` `v1beta1.metrics.k8s.io`: Available, from
  `metrics-server/metrics-server`.
- `kubectl top nodes` with the read-only credential lists `node01`, `node02` and
  `node03`.
- The container arguments do not contain `kubelet-insecure-tls`, so Metrics
  Server verifies kubelet certificates.

## Gates

Run with the empty allowlist of the change that adds this file.

| Gate or verdict | Result |
| --- | --- |
| `metrics` | PASS |
| `BootstrapReady` | granted, all 13 gates PASS |
| `PlatformReady` | granted, all 17 gates PASS |
