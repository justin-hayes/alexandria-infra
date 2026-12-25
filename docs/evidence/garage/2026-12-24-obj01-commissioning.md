# obj01 commissioning, 2026-12-24

Issue: #165. Procedures: [provisioning.md](../../garage/provisioning.md) and
[backup-and-recovery.md](../../garage/backup-and-recovery.md). Times are UTC.
Run from dev01 with OpenTofu 1.12.6. The base revision was `cf73241`, plus the
backup share settings and the check-mode fix below, both in the change that adds
this file.

| Step | Result |
| --- | --- |
| db01 check | `database.yml --check --diff` reported `ok=115 changed=0 failed=0`, after the fix below |
| G1 | Capacity and address were confirmed in #154. Plan: 1 to add (`obj01`), 0 to change, 0 to destroy; applied. A second plan showed no changes |
| G1 to G7 | Both playbooks passed; a second `object-store.yml` run reported `changed=0` |
| G4 | From dev01, the name verifies against the committed CA over TLS 1.3. Certificate serial `270CB97E97D8935B161002739E2EEC70BAB80C2C`, expires 2027-12-24 |
| G4, G6 | With the `mouseion` key, a 20 MiB upload and download through the name were byte-identical. Without the CA the client refused the server; an unsigned request got 403. The test object was deleted between two backups |
| G5 | From node02, port 443 is closed while port 22 is open. Ports 80, 3900, and 3901 are closed from both node02 and dev01 |
| G7 | The shipped app has no expiry rule, so a rule expressed in days was not checked |
| K1 | First snapshot `3c660ff2` at 21:58:25 is on the Synology, of an empty bucket |
| K2 | First weekly check succeeded at 21:58:30 |
| K3 | The health check passed at 21:58:31 |
| Reboot | Passed; see below |
| K3 alert | Timer stopped at 22:16:10; the operator received the Healthchecks.io down notification. Timer restarted at 22:33:11 and the check passes |

## Check mode fix

The first `--check` run against `db01` stopped at the Bitwarden lookup. Ansible
skips commands in check mode, so later tasks had no output to read. The read-only
commands in `database.yml` and the shared tasks now set `check_mode: false`.
Commands that change something are still skipped, and so is `pgbackrest check`,
which makes PostgreSQL switch WAL files.

## Reboot

The reboot command was sent at 22:01:42 and nobody logged in until 22:16:03.

- The name answered at 22:01:52, 10 seconds later.
- The health check succeeded at 22:05:02, 22:10:02, and 22:15:02.
- The scheduled backup finished at 22:15:05 with snapshot `c9994e9c`.

## Memory

`obj01` has 1974 MiB usable and no swap. "Job" is the peak systemd recorded for
the unit, including its file cache. "Whole VM" is the highest total minus
available memory during the run.

| Run | Job | Whole VM |
| --- | --- | --- |
| Backup, by hand | 50.5 MiB | 364 MiB |
| Backup, first after the reboot | 91.2 MiB | Not measured |
| Weekly check | 47.4 MiB | 355 MiB |
| Health check | 78.9 to 111.4 MiB | 392 MiB |

Garage itself peaked at 33 MiB. The bucket was empty, so these are minimum
figures: they do not show that 1 GiB is enough. Measure again with real data
before deciding.

## Not covered

No restore was exercised. #166 covers that, and no app moves before it passes.
