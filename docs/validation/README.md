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
python3 -m unittest discover -s tests -p 'test_*.py' -v
(cd tofu && tofu fmt -check -recursive && tofu init -backend=false -input=false && tofu validate)
```

To run one object-store shard locally, select it with the same environment
variable the CI jobs use and keep verbose output so each test is named:

```bash
OBJECT_STORE_TEST_SHARD=1/4 python3 -m unittest discover -s tests -p test_object_store_playbook.py -v --durations 0
```

`--durations 0` prints every test's duration on Python 3.13; use those numbers
to update `TEST_SECONDS` in `tests/test_object_store_playbook.py` so the four
shards stay balanced. The same selector works for the database suite:
`DATABASE_TEST_SHARD=1/4 python3 -m unittest discover -s tests -p test_database_playbook.py -v`.

The policy fixtures live in `tests/fixtures/policies/`. They are intentionally
excluded from the repository-wide secret scan so the tests can pass known-bad
content to each policy check explicitly.
