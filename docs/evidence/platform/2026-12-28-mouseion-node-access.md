# Mouseion's database and files opened to the Nodes

Live evidence for [justin-hayes/alexandria-infra#305](https://github.com/justin-hayes/alexandria-infra/issues/305)
(`DATA-04`, `DATA-05`, `DATA-06`, `OBJ-05`, ADR 0013 §1). All times are UTC on
2026-12-28. The Mouseion web server was not started in any Pod.

## Revisions

| Item | Revision |
| --- | --- |
| `alexandria-infra`, trusted checkout on `main` | `beb5f057c37995a7d2cefd83ba96578b7e3253f2` |
| `alexandria-platform`, `main` | `4ca89c3095ce57c561ac71c888f17263fe077544` |
| Mouseion web image, release `2.1.0` | `sha256:e42e3c84eaf77805736e32350f6a421cbe70aef10d9c75e79bba9436da357707` |
| `postgres:19`, as pulled by the Nodes | `sha256:a3b48114862b375a73475637947e96ac529f8833eb805f85e9b3c7257e5f03e8` |

## Playbooks

| Time | Playbook | Run | Result |
| --- | --- | --- | --- |
| 18:35:40 to 18:36:10 | `database.yml` | first | `changed=3 failed=0` |
| 18:36:10 to 18:36:41 | `object-store.yml` | first | `changed=1 failed=0` |
| 18:36:41 to 18:37:10 | `database.yml` | second | `changed=0 failed=0` |
| 18:37:10 to 18:37:37 | `object-store.yml` | second | `changed=0 failed=0` |

The first runs changed only client admission: the `pg_hba.conf` lines and firewall
rules for the three Nodes on `db01`, the PostgreSQL reload, and the firewall rules
for the three Nodes on `obj01`. PostgreSQL, Garage and nginx kept their process IDs
and start times, so none of them restarted.

## Checks from each Node

Each check was a temporary Pod in namespace `mouseion`, pinned to the Node, with
the chart's web labels, ServiceAccount `mouseion`, the restricted security
settings, the host aliases from the chart values, and the CA and Secrets of the
boundary. They ran from 18:37:42 to 18:38:37.

| Check | Expected | `node01` | `node02` | `node03` |
| --- | --- | --- | --- | --- |
| `select 1` as `mouseion`, `sslmode=verify-full` | prints `1`, exit 0 | PASS | PASS | PASS |
| Web image with `wait-s3` | exit 0 | PASS | PASS | PASS |
| `mouseion_readonly` login | no `pg_hba.conf` entry | PASS | PASS | PASS |
| `mouseion` with `sslmode=disable` | no `pg_hba.conf` entry | PASS | PASS | PASS |

The last two rows are the refusals that
[P8](../../postgresql/provisioning.md#p8-client-admission) expects.

## Live Mouseion and health checks

- The sign-in page and `/readyz`, which pings the database, were requested from the
  Compose web container about every two seconds from 18:12:53 to 18:42:58. All 889
  polls returned HTTP 200 for both. The container did not restart.
- The five-minute health checks of `db01` and `obj01` succeeded at 18:35, before
  the change, and at 18:40, after it. Each succeeds only when every signal passes
  and Healthchecks.io accepts the ping.

## Final state

- `kubectl -n mouseion get pods` lists no Pod.
- `MouseionOnboardingReady` was granted at 18:42:42 with all 21 gates PASS:
  [`20261228T184158Z-MouseionOnboardingReady.md`](20261228T184158Z-MouseionOnboardingReady.md).
