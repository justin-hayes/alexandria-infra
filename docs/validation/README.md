# Pull-request validation

`.github/workflows/validate.yml` is the credential-free gate for Infra pull
requests. It runs on GitHub-hosted infrastructure with `contents: read` only;
it does not use environment secrets, cluster access, LAN access, Proxmox
credentials, or deployment authorities.

The gate performs these checks:

- exact OpenTofu formatting, backend-free initialization, and configuration validation;
- installation of the pinned Ansible collections and syntax checks for the site, reset, database, and object-store playbooks;
- repository policy checks for committed secrets, mutable component references, and ownership overlap;
- the Python test suite except the database and object-store playbook suites, including negative policy fixtures.

The database and object-store playbook tests each run in four parallel jobs,
only when `ansible/`, `tests/`, `scripts/`, or the workflow itself changes.
`DATABASE_TEST_SHARD=1/4` and `OBJECT_STORE_TEST_SHARD=1/4` select one job's
share locally; without a selector, every test in that suite runs. A new test
joins a shard automatically; add its duration to `TEST_SECONDS` in
`tests/test_database_playbook.py` or `tests/test_object_store_playbook.py` to
keep the shards balanced. A new commit cancels the pull request's older run.

Run the local equivalent from the repository root:

```bash
python3 -m pip install kubernetes==32.0.1 ansible-core==2.19.2
ansible-galaxy collection install --requirements-file ansible/requirements.yml
python3 scripts/validate_repository.py all
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/site.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/reset.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/database.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/object-store.yml
python3 -m unittest -v $(ls tests/test_*.py | grep -v '^tests/test_database_playbook\.py$' | grep -v '^tests/test_object_store_playbook\.py$')
(cd tofu && tofu fmt -check -recursive && tofu init -backend=false -input=false && tofu validate)
```

The two playbook suites are excluded from that fast gate check; run them with
the shard or parallel commands below.

To run one object-store shard locally, select it with the same environment
variable the CI jobs use and keep verbose output so each test is named:

```bash
OBJECT_STORE_TEST_SHARD=1/4 python3 -m unittest discover -s tests -p test_object_store_playbook.py -v --durations 0
```

`--durations 0` prints every test's duration on Python 3.13; use those numbers
to update `TEST_SECONDS` in `tests/test_object_store_playbook.py` so the four
shards stay balanced. The same selector works for the database suite:
`DATABASE_TEST_SHARD=1/4 python3 -m unittest discover -s tests -p test_database_playbook.py -v --durations 0`.

For routine work, iterate on a single test with verbose output instead of
running a whole suite or shard:

```bash
python3 -m unittest discover -s tests -p test_database_playbook.py -k test_missing_certificate_vault_variables_are_named -v
```

Use sharded runs for a subset of a suite while working on it:

```bash
DATABASE_TEST_SHARD=2/4 python3 -m unittest discover -s tests -p test_database_playbook.py -v --durations 0
OBJECT_STORE_TEST_SHARD=3/4 python3 -m unittest discover -s tests -p test_object_store_playbook.py -v --durations 0
```

For full local validation, run all four database shards and all four
object-store shards concurrently:

```bash
python3 scripts/run_validation.py
```

Each shard runs in its own process with its own `TMPDIR` work directory and
writes a verbose (`-v --durations 0`) log under
`.validation-logs/<UTC timestamp>/`, named after the shard (for example
`database-1-of-4.log` and `object-store-1-of-4.log`). The runner waits for every
shard, prints a concise pass/fail summary, removes each shard's temporary work
directory even after a failure, and exits non-zero naming every failing shard
and its log path when any shard fails. Logs are kept for diagnosis, and the
runner relies on the test harness cleanup to remove containers, networks,
volumes, and loop devices. CI keeps its own four-shard matrices and does not use
this local runner.

## Slow-test optimization (#176)

`tests/test_object_store_playbook.py` builds the Standalone VM baseline once
per test class into a reusable fixture image, then verifies the baseline state
(packages, firewall rules, automatic update configuration, and timer) in each
fresh container instead of rerunning `site.yml` per test. The fixture also
installs nginx, which the object-store playbook would otherwise install on
every first run. The S3 client helper skips `apt-get` when boto3 is already
present. `test_existing_repository_is_reused` no longer runs a separate
restored-password playbook pass; the following blank-disk rebuild uses the
correct password and reuses the retained repository. The two identical
"cannot retire a Garage service key" cases (management and backup keys) share
one playbook run, which still asserts that both keys are refused and no key is
deleted. Every existing observable assertion and harness cleanup assertion
remains; no production playbook changed.

Per-test durations from targeted serial runs (`-v --durations 0`, one test per
case); the before column is from the #174 serial full-run log and after from
ticket #176:

| Test | Before (s) | After (s) | Change |
| --- | ---: | ---: | ---: |
| `ObjectStorePlaybookTests.test_existing_repository_is_reused` | 159.2 | 106.2 | 33% faster |
| `ObjectStorePlaybookTests.test_retired_keys_cannot_remove_active_or_service_keys` | 138.2 | 103.7 | 25% faster |
| `ObjectStorePlaybookTests.test_certificate_change_reloads_nginx_only` | 129.3 | 115.2 | 11% faster |
| `ObjectStorePlaybookTests.test_app_keys_reach_only_their_own_bucket` | 142.0 | 123.5 | 13% faster |
| `ObjectStorePlaybookTests.test_whole_server_restore` | 116.4 | 97.4 | 16% faster |

Full object-store suite totals: before, 49 tests in 4476.3 s serially (4476.3 s
includes class setup; per-test duration sum 4436.9 s); after, 49 tests across
the four concurrent shards with per-test duration sum 4105.1 s. The four
object-store shard runs took 1174.6 s, 1272.8 s, 1152.2 s, and 1140.6 s
(including class fixture setup); the full eight-shard local validation wall
time was 1273.4 s (21.2 min), with the database shards finishing in 554.8-651.1 s.
`TEST_SECONDS` in `tests/test_object_store_playbook.py` was rebalanced from
these after durations (shard weight totals 1026, 1025, 1029, and 1025 seconds).

Per-test before/after durations from the full parallel run (the before column
comes from the #174 full-run log; after durations are measured while all eight
shards run concurrently, so CPU and network contention inflates some tests).
The rebalanced `TEST_SECONDS` uses these concurrent durations; on isolated CI
runners the bare-image tests are faster than their weights, so those weights
are conservative upper bounds:

| Test | Before (s) | After (s) | Change |
| --- | ---: | ---: | ---: |
| `ObjectStorePlaybookTests.test_expiry_rule_follows_configuration` | 266.8 | 260.2 | 2% faster |
| `ObjectStorePlaybookTests.test_key_rotation` | 169.8 | 168.7 | 1% faster |
| `ObjectStorePlaybookTests.test_retention_is_per_app` | 160.4 | 113.2 | 29% faster |
| `ObjectStorePlaybookTests.test_existing_repository_is_reused` | 159.2 | 106.1 | 33% faster |
| `ObjectStorePlaybookTests.test_app_keys_reach_only_their_own_bucket` | 142.0 | 140.5 | 1% faster |
| `ObjectStorePlaybookTests.test_listed_client_uses_verified_tls` | 142.0 | 121.6 | 14% faster |
| `ObjectStorePlaybookTests.test_retired_keys_cannot_remove_active_or_service_keys` | 138.2 | 104.0 | 25% faster |
| `ObjectStorePlaybookTests.test_garage_restarts_unattended_and_needs_its_disk` | 134.8 | 114.8 | 15% faster |
| `ObjectStorePlaybookTests.test_certificate_change_reloads_nginx_only` | 129.3 | 131.2 | 1% slower |
| `ObjectStorePlaybookTests.test_healthcheck_signals` | 127.8 | 112.9 | 12% faster |
| `ObjectStorePlaybookTests.test_whole_server_restore` | 116.4 | 97.3 | 16% faster |
| `ObjectStorePlaybookTests.test_removed_app_keeps_its_snapshots` | 113.0 | 93.9 | 17% faster |
| `ObjectStorePlaybookTests.test_garage_runs_on_loopback_and_is_idempotent` | 111.4 | 100.4 | 10% faster |
| `ObjectStorePlaybookTests.test_absent_share_fails_safely` | 109.1 | 101.6 | 7% faster |
| `ObjectStorePlaybookTests.test_unlisted_client_is_refused` | 108.0 | 90.1 | 17% faster |
| `ObjectStorePlaybookTests.test_snapshots_are_complete_and_encrypted` | 107.7 | 90.4 | 16% faster |
| `ObjectStorePlaybookTests.test_bucket_limit_refuses_writes` | 105.1 | 101.4 | 4% faster |
| `ObjectStorePlaybookTests.test_app_key_cannot_change_expiry` | 104.9 | 99.4 | 5% faster |
| `ObjectStorePlaybookTests.test_removed_app_keeps_its_bucket` | 104.4 | 87.2 | 16% faster |
| `ObjectStorePlaybookTests.test_restore_cleans_up` | 94.5 | 71.5 | 24% faster |
| `ObjectStorePlaybookTests.test_restore_refuses_unsafe_choices` | 90.4 | 66.2 | 27% faster |
| `ObjectStorePlaybookTests.test_app_secrets_are_required_and_hidden` | 84.9 | 102.1 | 20% slower |
| `ObjectStorePlaybookTests.test_duplicate_resolved_bucket_ids_are_refused` | 84.3 | 95.9 | 14% slower |
| `ObjectStorePlaybookTests.test_live_restore_locks_bucket_writers` | 83.5 | 66.2 | 21% faster |
| `ObjectStorePlaybookTests.test_incomplete_copy_takes_no_snapshot` | 82.9 | 56.7 | 32% faster |
| `ObjectStorePlaybookTests.test_restore_uses_both_snapshots` | 82.1 | 63.7 | 22% faster |
| `ObjectStorePlaybookTests.test_failed_sync_takes_no_snapshot` | 82.0 | 67.8 | 17% faster |
| `ObjectStorePlaybookTests.test_healthcheck_finishes_when_the_share_is_unreachable` | 79.2 | 83.3 | 5% slower |
| `ObjectStorePlaybookTests.test_disk_guard_refuses_unrecognized_disks` | 78.6 | 71.9 | 9% faster |
| `ObjectStorePlaybookTests.test_expired_objects_are_deleted` | 77.7 | 53.9 | 31% faster |
| `ObjectStorePlaybookTests.test_live_restore_only_adds` | 77.4 | 60.4 | 22% faster |
| `ObjectStoreBareImageTests.test_installs_packages_and_downloads_verified_garage_binary` | 77.1 | 188.8 | 145% slower |
| `ObjectStorePlaybookTests.test_bucket_emptied_during_sync_fails_without_allow_empty` | 77.0 | 99.0 | 29% slower |
| `ObjectStorePlaybookTests.test_emptied_bucket_fails_and_keeps_its_snapshot` | 76.6 | 78.6 | 3% slower |
| `ObjectStorePlaybookTests.test_backup_waits_for_restore` | 74.4 | 69.7 | 6% faster |
| `ObjectStorePlaybookTests.test_healthcheck_pings_carry_no_detail` | 73.8 | 55.2 | 25% faster |
| `ObjectStorePlaybookTests.test_weekly_check_finds_corruption` | 73.4 | 58.7 | 20% faster |
| `ObjectStorePlaybookTests.test_restore_refuses_when_capacity_would_reach_70_percent` | 73.1 | 56.8 | 22% faster |
| `ObjectStorePlaybookTests.test_healthcheck_accepts_empty_bucket` | 72.5 | 70.5 | 3% faster |
| `ObjectStorePlaybookTests.test_empty_bucket_is_backed_up` | 72.5 | 57.9 | 20% faster |
| `ObjectStorePlaybookTests.test_backup_runs_during_check` | 71.7 | 76.6 | 7% slower |
| `ObjectStorePlaybookTests.test_healthcheck_zero_app_buckets_still_probes_s3` | 67.8 | 49.6 | 27% faster |
| `ObjectStoreBareImageTests.test_wrong_checksum_is_refused` | 17.1 | 70.4 | 312% slower |
| `ObjectStorePlaybookTests.test_non_exact_client_addresses_are_refused` | 16.5 | 18.7 | 14% slower |
| `ObjectStorePlaybookTests.test_invalid_app_configuration_is_refused` | 16.4 | 20.7 | 26% slower |
| `ObjectStorePlaybookTests.test_invalid_retention_is_refused` | 12.8 | 18.5 | 44% slower |
| `ObjectStorePlaybookTests.test_invalid_expiry_is_refused` | 7.5 | 10.1 | 35% slower |
| `ObjectStorePlaybookTests.test_missing_certificate_variables_are_named` | 4.7 | 4.5 | 4% faster |
| `ObjectStorePlaybookTests.test_duplicate_resolved_key_ids_are_refused` | 4.6 | 6.3 | 38% slower |

Remaining slowest tests after the change (full parallel run, concurrently with
all other shards): object-store `test_expiry_rule_follows_configuration`
(260.2 s), `test_installs_packages_and_downloads_verified_garage_binary`
(188.8 s), `test_key_rotation` (168.7 s), `test_app_keys_reach_only_their_own_bucket`
(140.5 s), `test_certificate_change_reloads_nginx_only` (131.2 s),
`test_listed_client_uses_verified_tls` (121.6 s), and
`test_garage_restarts_unattended_and_needs_its_disk` (114.8 s).
The database suite context is unchanged: 12 tests, 2272.2 s cumulative across
four concurrent shards (554.8-651.1 s wall each); slowest are
`test_server_tls_admission_restart_and_idempotence` (407.7 s),
`test_mouseion_app_database_logins_and_passwords` (368.6 s),
`test_healthcheck_signals_pings_and_timer` (346.9 s),
`test_pgbackrest_backup_encryption_point_in_time_restore_and_share_boot`
(289.7 s), `test_weekly_encrypted_logical_dumps_retention_and_failure`
(206.8 s), and `test_labelled_pgdata_disk_is_mounted_without_formatting`
(204.2 s). Their repeated playbook runs each assert a distinct admission, TLS,
role, backup, restore, or healthcheck transition; no redundant full-playbook
run was removed there.

The policy fixtures live in `tests/fixtures/policies/`. They are intentionally
excluded from the repository-wide secret scan so the tests can pass known-bad
content to each policy check explicitly.
