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

The database playbook tests run in four parallel jobs, and the object-store
playbook tests run in one job, each only when `ansible/`, `tests/`, `scripts/`,
or the workflow itself changes. `DATABASE_TEST_SHARD=1/4` selects one job's
share locally; without it, every database test runs. A new database test joins
a shard automatically; add its duration to `TEST_SECONDS` in
`tests/test_database_playbook.py` to keep the shards balanced. A new commit
cancels the pull request's older run.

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

The policy fixtures live in `tests/fixtures/policies/`. They are intentionally
excluded from the repository-wide secret scan so the tests can pass known-bad
content to each policy check explicitly.
