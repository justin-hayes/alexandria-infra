# db01 commissioning, 2026-12-23

Issue: #117. Procedures: [provisioning.md](../../postgresql/provisioning.md) and
[backup-and-recovery.md](../../postgresql/backup-and-recovery.md). Times are UTC.
Run from dev01 with OpenTofu 1.12.6. The base revision was `a17bfd5`; the boot
guard fix below was deployed from the change that adds this file.

| Step | Result |
| --- | --- |
| P0 | 608 GiB free on `local-lvm`; the operator confirmed spare RAM and that the address is outside DHCP |
| P1 | Plan: 1 to add (`db01`), 0 to change, 0 to destroy; applied |
| P2 to P7 | Both playbooks passed; a second `database.yml` run reported `changed=0` |
| P8 | From dev01, `verify-full` connects over TLS 1.3 as both logins; `sslmode=disable` is refused |
| P8 | From node02, port 5432 is closed while port 22 is open |
| B1 | `pgbackrest check` passes; full backup `20261223-154908F` is on the Synology |
| B2 | Dump set `20261223T155000Z` is on the Synology and matches its SHA-256 manifest |
| P9 | First attempt failed; passed after the fix below |
| B3 | Timer stopped at 16:05:36; the operator received the Healthchecks.io down notification. Timer restarted afterwards and the check passes |

## P9 failure and fix

After the first reboot PostgreSQL did not start:

```text
alexandria-pgdata-check: filesystem at /srv/pgdata is not mounted from the configured data device
```

The guard had recorded the data disk as `/dev/sdb`. The kernel swapped the two
disk names on that boot, so the correctly mounted disk was `/dev/sda`. The guard
now uses the configured `/dev/disk/by-id` path. No data was affected.

With the fix, PostgreSQL started on that same boot, with the names still swapped.
Four later reboots also passed, each with the disk at `/dev/sdb`. In the last one,
P8 passed 15 seconds after the reboot command, and the health check succeeded at
16:05:00, before the first login at 16:05:36.

## Not covered

No restore was exercised. [B5](../../postgresql/backup-and-recovery.md#b5-recovery-exercises)
covers that.
