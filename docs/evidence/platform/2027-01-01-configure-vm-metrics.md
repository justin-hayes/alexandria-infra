# Both VMs serve metrics

Live evidence for [justin-hayes/alexandria-infra#429](https://github.com/justin-hayes/alexandria-infra/issues/429)
([ADR 0021](../../adr/0021-metrics-from-db01-and-obj01.md); order of work: spec
[#421](https://github.com/justin-hayes/alexandria-infra/issues/421) §10). All times are
UTC on 2027-01-01. Run from the control machine at revision `36b6509`.

**Result:** `db01` and `obj01` serve their metrics, and the control machine is refused.
Two observations are still open: the state shown by Healthchecks.io, and Mouseion
opening a Book.

**How it was run:** an agent applied the playbooks and read the results. The operator
unlocked the SSH key and Ansible Vault for the run.

## Playbooks

| Playbook | Run | Finished | Result |
| --- | --- | --- | --- |
| `database.yml` | 1 | 15:50:34 | `changed=21 failed=0` |
| `database.yml` | 2 | 15:51:10 | `changed=0 failed=0` |
| `object-store.yml` | 1 | 15:51:48 | `changed=11 failed=0` |
| `object-store.yml` | 2 | 15:52:21 | `changed=0 failed=0` |

PostgreSQL did not restart. Garage restarted once, at 15:51:33, as expected.

## Metrics, read on each VM at 15:55

| VM | Port | Observation |
| --- | --- | --- |
| `db01` | 9100 | `mounts`, `postgresql`, `archive`, `backup`, `logical_dump`, `capacity` and `tls` are 1 |
| `db01` | 9187 | `pg_up 1`, `pg_exporter_last_scrape_error 0` |
| `obj01` | 9100 | `mounts`, `garage`, `s3`, `backup`, `backup_check`, `capacity` and `tls` are 1 |
| `obj01` | 9100 | bucket `mouseion`: 18,139,725 bytes of 16,106,127,360 (15 GiB) |
| `obj01` | 3903 | `cluster_healthy 1`, `cluster_available 1` |

`pg_stat_archiver_failed_count` is 34. All of these failures are from the commissioning
of `db01`; the last was on 2026-12-23 at 16:00:44. Archiving has worked since.

## Access

- From the control machine, `curl --max-time 5` timed out (exit 28) on all four
  endpoints.
- `ufw status` on both VMs shows `192.168.0.12` (`node03`) as the only source for 9100,
  9187 and 3903.
- Garage's ports 3900 and 3901 listen on loopback only.
- On `db01`, the Debian PostgreSQL exporter listens on `127.0.0.1:19187`, and
  `alexandria-postgres-metrics-proxy` serves port 9187 on the VM's own address. This
  differs from ADR 0021 §2, which has the exporter itself listen on that address. The
  proxy forwards only `/metrics`, as
  [operations.md](../../postgresql/operations.md) describes.

## After 10 minutes

| Check | Result |
| --- | --- |
| Health check services on both VMs, runs at 15:55 and 16:00 | success |
| Object backup at 16:00, after the Garage restart | success |
| Failed systemd services on either VM | none |
| Both Healthchecks.io checks are green | **open**, for the operator |
| Mouseion opens a Book | **open**, for the operator |
