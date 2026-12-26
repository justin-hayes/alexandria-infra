# Pull-request validation

`.github/workflows/validate.yml` is the credential-free gate for Infra pull
requests. It runs on GitHub-hosted infrastructure with `contents: read` only;
it does not use environment secrets, cluster access, LAN access, Proxmox
credentials, or deployment authorities.

The gate performs these checks:

- exact OpenTofu formatting, backend-free initialization, and configuration validation;
- installation of the pinned Ansible collections and syntax checks for the site, reset, database, and object-store playbooks;
- a full-history gitleaks scan of every commit reachable from the pull request, including merge-commit diffs and commit messages, with redacted output, allowing only exact known fixture values by value and never by path;
- repository policy checks for committed secrets, private identifiers, mutable component references, and ownership overlap;
- the Python test suite except the database and object-store playbook suites, including negative policy fixtures and the harness diagnostics, pre-baked image build, reuse, and cleanup tests in `tests/test_standalone_vm.py` (the validate job runs on every pull request, including docs-only changes).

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
gitleaks git . --log-opts="-m HEAD" --redact
git log --format='%B' HEAD | gitleaks stdin --redact
python3 scripts/validate_repository.py all
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/site.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/reset.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/database.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/object-store.yml
python3 -m unittest -v --durations 0 $(ls tests/test_*.py | grep -v '^tests/test_database_playbook\.py$' | grep -v '^tests/test_object_store_playbook\.py$')
(cd tofu && tofu fmt -check -recursive && tofu init -backend=false -input=false && tofu validate)
```

The two playbook suites are excluded from that fast gate check; run them with
the shard or parallel commands below.

The secret scan reads `.gitleaks.toml` at the repository root, which extends the
default gitleaks rules and allows only exact known fixture values and
placeholders by value; it never allows a path or a prefix. Allowlist entries use
`regexTarget = "secret"` with anchored, escaped exact values. Gitleaks' built-in
default rule allowlists are the pinned scanner policy, not repository
test-value allowances. The workflow installs gitleaks 8.30.1 from its GitHub
release after checking the archive's SHA-256, and runs
`gitleaks git . --log-opts="-m HEAD" --redact` over the full checkout
(`fetch-depth: 0`), so merge-commit diffs as well as ordinary commits are
scanned and a finding never prints a secret in the log. It also scans commit
messages with `git log --format='%B' HEAD | gitleaks stdin --redact`. To allow a
new test value, add its exact value, anchored and escaped for regex, to the
`regexes` list in `.gitleaks.toml`; do not add path allowlists, prefixes, or
broad patterns.

To run one object-store shard locally, select it with the same environment
variable the CI jobs use and keep verbose output so each test is named with its
duration:

```bash
OBJECT_STORE_TEST_SHARD=1/4 python3 -m unittest discover -s tests -p test_object_store_playbook.py -v --durations 0
```

Every documented test command passes `-v --durations 0`; on Python 3.13,
`--durations 0` prints every test's duration. Use those numbers to update
`TEST_SECONDS` in `tests/test_object_store_playbook.py` so the four shards stay
balanced. The same selector works for the database suite:
`DATABASE_TEST_SHARD=1/4 python3 -m unittest discover -s tests -p test_database_playbook.py -v --durations 0`.

For routine work, iterate on a single test with verbose output instead of
running a whole suite or shard:

```bash
python3 -m unittest discover -s tests -p test_database_playbook.py -k test_missing_certificate_vault_variables_are_named -v --durations 0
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
`database-1-of-4.log` and `object-store-1-of-4.log`). Work directories live on
disk under `/var/tmp/alexandria-validation-<UTC timestamp>/`, not in `/tmp`,
where the shards' loop-disk images would fill a tmpfs, and not in the repository,
where the certificate script refuses to write keys. The runner waits for every
shard, prints a concise pass/fail summary, removes each shard's work directory
and then the run's `/var/tmp` directory even after a failure, and exits non-zero
naming every failing shard and its log path when any shard fails. Logs are kept
for diagnosis, and the runner relies on the test harness cleanup to remove containers, networks,
volumes, and loop devices. CI keeps its own four-shard matrices and does not use
this local runner.

## Private identifier rule

`python3 scripts/validate_repository.py identifiers` scans every tracked file
(the same file list as the secret check) and also runs as part of `all`. Files
are decoded as UTF-8 with replacement characters so invalid bytes never hide an
identifier elsewhere in the file. It refuses these private identifiers:

- a generated tailnet name: `tail`, then at least four hexadecimal digits, then
  `.ts.net` (case-insensitive), including a host name under one. `example.ts.net`,
  names under `example.ts.net`, and the literal placeholder `<tailnet>.ts.net`
  are allowed.
- an IPv4 address in `100.64.0.0/10`, except the test range `100.64.0.0` through
  `100.64.0.255` and Tailscale's public DNS address `100.100.100.100`. Tokens are
  complete dotted/numeric values: sentence-ending punctuation such as a trailing
  period is allowed around an address, while an address embedded in a longer
  dotted or numeric string is not treated as a token.
- an IPv6 address beginning with the tailnet prefix formed by the three
  colon-separated groups `fd7a`, `115c`, and `a1e0`, evaluating the complete
  token including any dotted IPv4 tail. The only allowed form is the compressed
  prefix followed by exactly one hexadecimal group, case-insensitively (the test
  form).
- an email address, unless its domain is `justinhayes.me` or a subdomain,
  `example.com` or a subdomain, or ends in `.invalid`, or the address is exactly
  `git@github.com`. Other addresses at `github.com` or its subdomains are
  refused. Domain and TLD tokens accept punycode and hyphenated labels. The
  systemd unit `postgresql@19-main.service` is exempt through an explicit
  constant of known unit strings (matched case-sensitively); there is no
  suffix-wide exemption, so a new systemd unit string must be added explicitly
  to that constant.

A finding names the relative file path, line number, and kind (`tailnet name`,
`tailnet IPv4 address`, `tailnet IPv6 address`, or `email address`) and never
repeats the refused value. LAN addresses and Bitwarden organization or project
IDs are allowed. Refused examples in tests are constructed at runtime rather than
committed as literals; if known-bad identifier fixtures are added, they must be
listed by exact path in `KNOWN_BAD_IDENTIFIER_FIXTURES`.

## Event text check

`python3 scripts/validate_repository.py event-text <event.json>` checks a GitHub
event payload with the same secret and identifier rules. It is not part of
`all`, because there is no event file to read. The check derives the repository
owner login from `repository.owner.login`, falling back to
`GITHUB_REPOSITORY_OWNER`, and scans only objects authored by that owner.
Payloads without owner or author metadata are scanned. Only the causing object's
fields are checked: issue title and body for issues, pull request title and
body for pull requests, comment body for issue and review comments, and review
body for reviews. Parent and other-author text is not scanned. A finding names
the field path and rule kind and never repeats the value.

`.github/workflows/check-event-text.yml` runs the check after an issue, pull
request, issue comment, review, or review comment is created or edited when the
sender is the repository owner. It is a warning rather than a required check;
`AGENTS.md` holds the prevention instructions.

GitHub does not run `pull_request` workflows while a pull request has merge
conflicts, so an edit made then is not checked. The workflow also runs when
commits are pushed to a pull request, so pushing the fix for the conflict checks
its title and body. If the conflict clears because `main` changed, nothing runs
until the next edit or push. `pull_request_target` would close this gap but is
not used.

## Platform readiness command

`scripts/verify_platform.py` holds the readiness gates for the platform
verdicts (`docs/adr/0008-cilium-gateway-and-readiness-command.md` §4). It runs
on the trusted control machine against the operator's current admin kubeconfig
context (`~/.kube/config` by default, or `--kubeconfig`/`--context`). It only
reads the cluster with `GET` requests and never changes it.

```bash
python3 scripts/verify_platform.py --verdict BootstrapReady --report docs/evidence/platform/
python3 scripts/verify_platform.py --gate cilium-healthy
```

Use exactly one of `--verdict BootstrapReady|PlatformReady|MouseionOnboardingReady`
or one or more repeatable `--gate <id>`. `BootstrapReady` holds these gates:
`api-reachable`, `nodes-ready`, `gateway-crds`, `coredns-healthy`,
`cilium-healthy`, `kube-proxy-replaced`, `hubble-relay`,
`legacy-datapath-absent`, `cross-node-connectivity`, `argocd-healthy`,
`repository-scope`, `root-handoff`, and `ownership-disjoint`. `PlatformReady`
and `MouseionOnboardingReady` are accepted but have no gates yet, so they stay
withheld until their tickets add gates.

The command exits `0` when everything requested passes, `1` when a gate fails,
a passing gate is still allowlisted, or a verdict is withheld, and `2` when a
gate cannot be evaluated (including unreachable API, authorization failure, or
a malformed recorded answer). Error precedence is `2`, then `1`, then `0`.

Known failures live in `docs/validation/readiness-allowlist.json` as
`{"BootstrapReady": {"<gate-id>": "<GitHub issue URL>"}}`. Every entry must name
an existing gate and an issue URL. An allowlisted failure prints its ticket and
still withholds the verdict; a passing gate that is still allowlisted is itself
a failure in the console, report and exit status, so un-allowlist gates when
their tickets land.

With `--report <directory>` the command writes a sanitized Markdown report
named `<UTC compact timestamp>-<verdict or gates>.md` containing the date,
duration, source revisions, component pins read from the repository, each gate,
and the final verdicts. Source revisions include the Infra commit and the
reconciled `alexandria-platform` revision observed from the root Application
when available; otherwise the report says it was not observed. Reports never
contain Secret data, tokens, certificates, kubeconfig, or raw API objects.

Ownership declarations are parsed by the shared `scripts/ownership.py` helper
in both `scripts/validate_repository.py` and the live `ownership-disjoint`
gate, so claim element types, claim formats and overlap detection agree. The
Infra CI check validates the Infra declaration only; `alexandria-platform`
validates its own declaration, and the live gate checks that every declared
Infra bootstrap claim exists without Argo CD tracking metadata.

Without a cluster, the unit tests replay recorded Kubernetes answers from
`tests/fixtures/readiness/`:

```bash
python3 -m unittest discover -s tests -p test_verify_platform.py -v --durations 0
```

## Slow-test optimization (#176)

`tests/test_object_store_playbook.py` builds the Standalone VM baseline once
per test class into a reusable fixture image, then verifies the baseline state
(packages, firewall rules, automatic update configuration, and timer) in each
fresh container instead of rerunning `site.yml` per test. The fixture also
installs nginx, which the object-store playbook would otherwise install on
every first run; its harness-owned `ProvisionedImage` lifecycle clears SSH host
keys and the machine ID before commit so each container generates fresh
identity on first boot. The S3 client helper skips `apt-get` when boto3 is
already present. Every existing observable assertion and harness cleanup
assertion remains; no production playbook changed.

`test_existing_repository_is_reused` still checks the wrong-password refusal,
the in-place repaired-password playbook pass, and the blank-disk rebuild that
reuses the retained repository and keeps the original snapshot.
`test_retired_keys_cannot_remove_active_or_service_keys` still sends separate
management-key and backup-key retirement requests, each asserting the refusal
message and an unchanged key set.

To keep exact-snapshot scenarios deterministic, tests stop the backup timers
and stop and wait for the backup and backup-check services before setting up
their scenarios, and clear snapshots left by timer or setup activity before
asserting exact snapshot sets (keeping scenario snapshots where required).
`test_healthcheck_signals` also stops its healthcheck timer and service,
clears snapshots, creates a single 45-minute-old snapshot, and repeats the
stale-backup scenario twice before the fresh-snapshot baseline.

Post-fix per-test durations from targeted serial runs (`-v --durations 0`,
one test per case); the before column is from the #174 serial full-run log:

| Test | Before (s) | After (s) | Change |
| --- | ---: | ---: | ---: |
| `ObjectStorePlaybookTests.test_retention_is_per_app` | 160.4 | 114.8 | 28.4% faster |
| `ObjectStorePlaybookTests.test_restore_cleans_up` | 94.5 | 69.5 | 26.4% faster |
| `ObjectStorePlaybookTests.test_restore_uses_both_snapshots` | 82.1 | 61.0 | 25.7% faster |
| `ObjectStorePlaybookTests.test_restore_refuses_unsafe_choices` | 90.4 | 69.6 | 23.0% faster |
| `ObjectStorePlaybookTests.test_incomplete_copy_takes_no_snapshot` | 82.9 | 57.2 | 31.0% faster |
| `ObjectStorePlaybookTests.test_removed_app_keeps_its_snapshots` | 113.0 | 97.6 | 13.6% faster |
| `ObjectStorePlaybookTests.test_retired_keys_cannot_remove_active_or_service_keys` | 138.2 | 119.2 | 13.7% faster |
| `ObjectStorePlaybookTests.test_existing_repository_is_reused` | 159.2 | 139.1 | 12.6% faster |
| `ObjectStorePlaybookTests.test_healthcheck_signals` | 127.8 | 119.2 | 6.7% faster |

`test_retention_is_per_app` (28.4%) and `test_restore_refuses_unsafe_choices`
(23.0%) are the qualifying slowest tests (at least 20% faster with unchanged
observable assertions); the changed headline tests are 6.7-13.7% faster.
`test_existing_repository_is_reused` and
`test_retired_keys_cannot_remove_active_or_service_keys` again run their
restored assertion passes, and `test_healthcheck_signals` repeats its
deterministic stale-backup scenario. Other post-fix targeted serial durations:
`test_empty_bucket_is_backed_up` 55.8 s,
`test_emptied_bucket_fails_and_keeps_its_snapshot` 58.4 s,
`test_bucket_emptied_during_sync_fails_without_allow_empty` 59.0 s,
`test_failed_sync_takes_no_snapshot` 58.0 s,
`ObjectStoreBareImageTests.test_installs_packages_and_downloads_verified_garage_binary`
87.1 s, and `ObjectStoreBareImageTests.test_wrong_checksum_is_refused` 17.2 s.

The #176 full-suite measurement recorded 49 object-store tests in 4476.3 s
serially before optimization (per-test duration sum 4436.9 s); after
optimization, the four concurrent shards had a per-test duration sum of
4105.1 s and shard wall times of 1174.6 s, 1272.8 s, 1152.2 s, and 1140.6 s
(including class fixture setup). The full eight-shard #175 local validation
wall time was 1273.4 s (21.2 min), with database shards finishing in
554.8-651.1 s. `TEST_SECONDS` in `tests/test_object_store_playbook.py` was
rebalanced from those #176 concurrent durations (shard weight totals 1026,
1025, 1029, and 1025 seconds); because some tests restored assertions after
that measurement, a few changed tests now run above their current weights.
The final-revision full-suite timing and sharded-versus-unsharded pass
comparison will be recorded in the integration pull request.

At the #176 measurement, the remaining slowest unchanged object-store tests
were `test_expiry_rule_follows_configuration` (260.2 s), `test_key_rotation`
(168.7 s), `test_app_keys_reach_only_their_own_bucket` (140.5 s),
`test_certificate_change_reloads_nginx_only` (131.2 s),
`test_listed_client_uses_verified_tls` (121.6 s), and
`test_garage_restarts_unattended_and_needs_its_disk` (114.8 s), all from the
concurrent full run.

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
content to each policy check explicitly. Refused identifier examples are built at
runtime in the tests so no refused value needs to be committed.
