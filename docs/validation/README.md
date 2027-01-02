# Pull-request validation

`.github/workflows/validate.yml` is the credential-free gate for Infra pull
requests. It runs on GitHub-hosted infrastructure with `contents: read` only;
it does not use environment secrets, cluster access, LAN access, Proxmox
credentials, or deployment authorities.

The gate performs these checks:

- exact OpenTofu formatting, backend-free initialization, and configuration validation for the `tofu` and `tofu/external` roots and the `tofu/modules/talos-vm` module, and `tofu test` with a mocked provider in the `tofu` root (which set of Node VMs runs);
- installation of the pinned Ansible collections and syntax checks for the site, control-machine, control-machine-check, database, object-store, talos, and storage-restart-check playbooks;
- installation of the pinned `talosctl` from its GitHub release after checking the Linux amd64 SHA-256, for the Talos configuration tests;
- a check that every dependency of those collections is itself pinned in `ansible/requirements.yml`, at a compatible version, so that no install needs Ansible Galaxy (locally, a collection left over from an earlier install can hide a missing pin; CI starts clean);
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

Each of these jobs also runs four tests at a time with
`scripts/run_parallel_tests.py`. It builds each class's fixture images once, then
runs every test in its own process, longest first by `TEST_SECONDS`, and prints
each test's output when that test ends. One test spends most of its time waiting
for Ansible, so four fit on a four-CPU runner. A job cannot finish sooner than
its longest test.

The test harness runs the playbooks over SSH, as production does, with a
throwaway key per test. It needs the OpenSSH client and ignores your own SSH
configuration and keys. SSH is also faster than `docker exec`, because Ansible
reuses one connection for all tasks of a run.

Run the local equivalent from the repository root:

```bash
python3 -m pip install kubernetes==32.0.1 ansible-core==2.19.2
ansible-galaxy collection install --no-deps --requirements-file ansible/requirements.yml
python3 scripts/check_collection_dependencies.py
gitleaks git . --log-opts="-m HEAD" --redact
git log --format='%B' HEAD | gitleaks stdin --redact
python3 scripts/validate_repository.py all
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/site.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/control-machine.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/control-machine-check.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/database.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/object-store.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/talos.yml
ansible-playbook --syntax-check -i ansible/inventory.yml ansible/playbooks/storage-restart-check.yml
python3 -m unittest -v --durations 0 $(ls tests/test_*.py | grep -v '^tests/test_database_playbook\.py$' | grep -v '^tests/test_object_store_playbook\.py$')
(cd tofu && tofu fmt -check -recursive && tofu init -backend=false -input=false && tofu validate && tofu test)
(cd tofu/external && tofu fmt -check -recursive && tofu init -backend=false -input=false && tofu validate)
(cd tofu/modules/talos-vm && tofu fmt -check -recursive && tofu init -backend=false -input=false && tofu validate)
```

The `validate` job installs the pinned `talosctl` from the Talos release after
checking its Linux amd64 SHA-256. The version, download address, and checksum are
in the "Install pinned talosctl" step of
[`validate.yml`](../../.github/workflows/validate.yml). To install the tool on
the trusted control machine, download from that address, check that checksum with
`sha256sum -c`, and install the file as `/usr/local/bin/talosctl` with mode 0755.
`scripts/talos_config.py` refuses any `talosctl` version other than
`talos_version` in `ansible/group_vars/all/vars.yml`.

All three OpenTofu checks are credential-free: `tofu/external` initializes and
validates without `DESEC_API_TOKEN` or `TAILSCALE_API_KEY` because provider
authentication is only read from the environment at plan or apply time, `tofu`
initializes and validates without Proxmox credentials for the same reason, and
the `tofu/modules/talos-vm` module has no provider block or credentials. The
tailnet policy's own tests run at Tailscale during a plan, so this check does
not run them.

Both roots require one exact OpenTofu version, set in their `versions.tofu`
files, and `tofu` refuses to run with any other. On the trusted control machine,
hold the package so that `apt upgrade` does not move it. After merging an
OpenTofu update, install that version:

```bash
sudo apt-mark unhold tofu
sudo apt-get install tofu=<version>
sudo apt-mark hold tofu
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

To run one object-store shard locally as CI does, select it with the same
environment variable:

```bash
OBJECT_STORE_TEST_SHARD=1/4 python3 scripts/run_parallel_tests.py test_object_store_playbook --jobs 4
```

It ends with every test's duration. The `unittest` commands print them too, with
`-v --durations 0` on Python 3.13. Use the durations from CI to update
`TEST_SECONDS` in `tests/test_object_store_playbook.py` so the four shards stay
balanced. The same works for the database suite:
`DATABASE_TEST_SHARD=1/4 python3 scripts/run_parallel_tests.py test_database_playbook --jobs 4`.

For routine work, iterate on a single test with verbose output instead of
running a whole suite or shard:

```bash
python3 -m unittest discover -s tests -p test_database_playbook.py -k test_missing_certificate_vault_variables_are_named -v --durations 0
```

Use sharded runs for a subset of a suite while working on it:

```bash
DATABASE_TEST_SHARD=2/4 python3 scripts/run_parallel_tests.py test_database_playbook
OBJECT_STORE_TEST_SHARD=3/4 python3 scripts/run_parallel_tests.py test_object_store_playbook
```

For full local validation, run all four database shards and all four
object-store shards concurrently:

```bash
python3 scripts/run_validation.py
```

Each shard runs in its own process with its own `TMPDIR` work directory. Shards
run one test at a time here, because all eight share one machine. Every server container uses about 10 inotify instances, and Linux
allows root 128 by default (`fs.inotify.max_user_instances`) across all
containers. Beyond that, services in new containers fail to start with `Too many
open files`. Each shard writes a verbose log with test durations under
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
on the trusted control machine with the
[read-only credential](../platform/readonly-credential.md)
(`~/.kube/alexandria-readonly.config`). The gates `repository-scope`,
`ownership-disjoint`, `tailscale-operator`, `gateway-route`, `hubble-relay`,
`readonly-role`,
`argocd-local-access`, `mouseion-active` and `mouseion-bindings` need more, so
they use the admin context declared by `kube_context` in
`ansible/group_vars/all/vars.yml` from `~/.kube/config`, and mark their output
`[admin context <name>]`. With
`--kubeconfig` or `--context`, every gate uses that instead, except
`readonly-credential`, which always uses the read-only file. With neither flag, a missing or expired read-only file exits `2` and names
`scripts/issue-readonly-credential.sh`; the command never falls back to the
admin file.

The command reads the cluster with `GET` requests and `SubjectAccessReview`
creations (which store nothing) and sends the refusal probes of
`readonly-credential` and the server-side Pod dry runs of `mouseion-active`. The
`hubble-relay` gate also runs one fixed command in a `cilium-agent` Pod
([ADR 0019](../adr/0019-hubble-relay-gate-runs-one-command.md)). The Kubernetes
adapter refuses any other request: any other exec, a refusal probe or dry-run
Pod without its server-side dry run or with another body, and any other Pod
creation or deletion. It also reads one file of the public
`alexandria-platform` repository without a credential and
sends one `GET` to the GitHub API about the repository credential, queries the Tailscale API for the tailnet
device list using the Operator's OAuth client read from the
`tailscale/operator-oauth` Secret, sends read-only UDP and TCP DNS queries
with recursion desired (`RD=1`) to the private DNS Tailscale Service address
recorded in its Kubernetes `Service` status, queries the control machine's
normal system resolver for the split DNS hosts, reads the control machine's
effective Tailscale split DNS mapping with the read-only
`tailscale dns status` command, checks that the local route to the Gateway
address uses a `tailscale` interface, runs read-only HTTPS/TLS and TCP
connection probes against the Gateway address `192.168.0.240` including the
smoke `/dial` requests, makes the two TLS handshakes of `mouseion-bindings`,
and sends one read-only gRPC-web POST to Argo CD.
It never changes the cluster,
and it never changes the tailnet, either service, or port state; keys,
OAuth credentials and tokens are never printed or written to reports.
`--kubeconfig` and `--context` must not be empty.

The command checks the Talos Nodes. It expects 3 Nodes and Cilium `kubernetes`
IPAM, and reports the Talos and Kubernetes pins (`talos_version` and
`kubernetes_version`) with the substrate pins.

The `hubble-relay` gate passes when the `hubble-relay` Deployment is ready, the
`hubble-peer` Service has a ready endpoint per Node, and Relay reports every Node
that the Kubernetes API lists as `NODE_CONNECTED`. It asks Relay with
`hubble list nodes` at the ClusterIP of the `hubble-relay` Service, from a
running `cilium-agent` Pod. A Node in another state or missing from the answer
fails the gate by name, and so does no answer from Relay. A refused exec or
output that is not the expected JSON is an evaluation error.

The `node-firewall` gate is part of `BootstrapReady`. It probes from the trusted
control machine, so run it there: the answer it gets is the one that machine is
allowed, and another host may get a different one. It opens TCP connections with
a three-second timeout and sends no bytes:

| Node | Must answer | Must not answer |
| --- | --- | --- |
| `192.168.0.10` | `6443`, `50000` | `2379`, `4240`, `4244`, `9100`, `9965`, `10250`, `50001` |
| `192.168.0.11`, `.12` | `50000` | `2379`, `4240`, `4244`, `6443`, `9100`, `9965`, `10250`, `50001` |

Refused and timed-out connections both count as no answer. Every answering
forbidden port is a failure naming the Node and port, as is every silent required
port of a Node that answers something. A Node that answers none of its probed
ports is an evaluation error naming the Node, unless another finding already
fails the gate, which then names it too. UDP `8472` is not probed.

```bash
python3 scripts/verify_platform.py --verdict BootstrapReady --report docs/evidence/platform/
python3 scripts/verify_platform.py --gate cilium-healthy
python3 scripts/verify_platform.py --gate nodes-ready --gate cilium-healthy
```

Use exactly one of
`--verdict BootstrapReady|PlatformReady|MouseionReady` or
one or more repeatable `--gate <id>`. `BootstrapReady` holds these gates:
`api-reachable`, `nodes-ready`, `gateway-crds`, `coredns-healthy`,
`cilium-healthy`, `kube-proxy-replaced`, `hubble-relay`,
`legacy-datapath-absent`, `cross-node-connectivity`, `argocd-healthy`,
`repository-scope`, `root-handoff`, `ownership-disjoint`, and
`node-firewall`. `PlatformReady`
holds `certificates-internal`, `store-platform`, `store-mouseion`,
`wildcard-certificate`, `tailscale-operator`, `private-dns`, `gateway`,
`gateway-route`, `split-dns`, `smoke-path`, `smoke-denials`, `readonly-role`,
`argocd-sso`, `argocd-local-access`, `readonly-credential`, `metrics`,
`storage`, and `grafana-access`. All eighteen are implemented:
`certificates-internal` passes when the
cert-manager controller, cainjector, and webhook deployments are
available and the `external-secrets/bitwarden-tls-certs` Certificate reports
`Ready`; `store-platform` passes when the
`external-secrets/bitwarden-sdk-server` Deployment reports the `Available`
condition with ready and available replicas meeting `spec.replicas` (at least
one), the `bitwarden-platform` `ClusterSecretStore` reports `Ready`, and the
`external-secrets/platform-canary` `ExternalSecret` reports `Ready` with a
successful `refreshTime` within the last two hours; `store-mouseion` passes
under the same SDK-server, store, and canary checks for `bitwarden-mouseion` and
`external-secrets/mouseion-canary`; `wildcard-certificate` reads the
`platform-gateway/wildcard-apps` Certificate and its namespaced
`letsencrypt-production` Issuer, and passes when the Certificate reports
`Ready`, `spec.dnsNames` covers `*.apps.justinhayes.me`, `status.notAfter` is
at least 21 days away, and the Issuer uses the Let's Encrypt production ACME
server `https://acme-v02.api.letsencrypt.org/directory`;
`tailscale-operator` passes when the
`tailscale/operator` Deployment reports the `Available` condition with ready and
available replicas meeting `spec.replicas`, its `operator-oauth` Secret provides
`client_id`/`client_secret` for the Tailscale API, the `tailscale-operator`
device is authorized and carries only `tag:k8s-operator`, when several
devices have that name exactly one of them is connected (those the Tailscale API
reports as `connectedToControl: false` are not counted, so the device of a
stopped cluster may stay; a missing or malformed field counts as connected, and
the tag, authorization and route checks still apply to every one), and no cluster
device
tagged `tag:k8s-operator` or `tag:alexandria-platform` advertises or has enabled
routes other than the Gateway route `192.168.0.240/32` (which only a
`tag:alexandria-platform` device may carry); `private-dns` reads the
Tailscale address from the `platform-dns/private-dns` Service status and queries
it over both UDP and TCP with `RD=1`: each response must echo the query
question with `IN` class, come from the queried server address, and use `IN`
class answers. `x.apps.justinhayes.me` A must answer authoritatively
`192.168.0.240` with TTL 300 and no recursion, AAAA must return NODATA, and
`example.com` must be `REFUSED`; `gateway` reads the
`platform-gateway/shared` Gateway and passes when its Gateway-level `Accepted`
and `Programmed` conditions are `True` with `observedGeneration` matching
`metadata.generation`, every current listener reports `ResolvedRefs` `True`
and current-generation conditions, the spec has the single `https` HTTPS 443
listener for `*.apps.justinhayes.me`, `status.listeners` matches the spec
listener count/names (and any reported ports), any present Gateway-level
`ResolvedRefs` is `True` and current, and `192.168.0.240` is its only address
in both the requested spec and the controller-reported status;
`gateway-route` requires the local route to `192.168.0.240` to use a
`tailscale` interface, sends an HTTPS GET for
`https://x.apps.justinhayes.me/` to `192.168.0.240` (equivalent to
`curl --resolve x.apps.justinhayes.me:443:192.168.0.240`), validates the
certificate chain and hostname, requires HTTP 404, requires that port 80 on
`192.168.0.240` does not accept connections (a refused, timed-out,
host-unreachable, or network-unreachable connection attempt passes; an
established connection fails), and then uses the Tailscale API to require at
least one authorized `gateway-route` Connector device (tagged
`tag:alexandria-platform` with hostname prefix `gateway-route-`) whose
`advertisedRoutes` are exactly `192.168.0.240/32` and whose `enabledRoutes`
contain it, with one replica allowed to be absent while any remaining
Connector device stays valid and no cluster device advertises or enables any
other route; certificate verification failure, a wrong status, an accepted
port 80 connection, a non-tailnet route, missing routes, extra or wrong
routes, disabled/unauthorized/stale devices, or a missing OAuth Secret are
failures, while HTTPS probe errors, unexpected TCP probe errors, route lookup
errors, and Tailscale API errors are evaluation errors; `split-dns` reads the
configured `private_dns_address` from the git-ignored
`tofu/external/terraform.tfvars` on the trusted control machine (ignoring
comments and requiring exactly one IPv4 assignment), compares it with the live
`platform-dns/private-dns` Service address and the effective live Tailscale
split DNS mapping from `tailscale dns status` (the `apps.justinhayes.me`
mapping must map only to the configured/live address), and queries the
control machine's normal system resolver: `x.apps.justinhayes.me` A must
return `192.168.0.240`, while `justinhayes.me` and `example.com` must resolve
to public non-app addresses (their exact public address sets are not pinned,
so unrelated public DNS changes do not fail; a missing or malformed
configured address or split DNS probe is an evaluation error, and an address
or mapping mismatch or wrong answer is a failure).
`smoke-path` resolves `smoke.apps.justinhayes.me` through the control machine's
normal system resolver to `192.168.0.240`; reads the `platform-smoke` Pods to
require one Running and Ready `front` Pod and one Running and Ready `back` Pod
on different Nodes; and sends an HTTPS GET to
`https://smoke.apps.justinhayes.me/dial?host=back&port=8080&request=hostname`
via `192.168.0.240` with certificate verification, requiring HTTP 200 and an
agnhost JSON `responses` array containing exactly the back Pod's hostname.
`smoke-denials` resolves the same name to `192.168.0.240`, reads the back Pod's
IP, requires the same allowed front-to-back `/dial` positive control to
succeed, then sends verified-certificate HTTPS `/dial` requests through the
front Pod to `1.1.1.1:443` and to the back Pod's undeclared UDP port `8081`;
both denials must return no `responses` and an agnhost `errors` entry whose
semantics show a network-layer policy denial (timeout, refused, or unreachable),
not an unsupported protocol or HTTP/TLS protocol error, and an HTTP error
status from the route is a failure, not a denial. It also requires port 80 on
`192.168.0.240` not to accept connections (refused, timed-out,
host-unreachable, or network-unreachable connection attempts pass; an
established connection fails).
`readonly-role` sends `SubjectAccessReview` requests with the admin context for
user `alexandria-readonly` with group `system:authenticated`, and passes when
every read the platform's read-only `ClusterRole` grants (get, list and watch on
the named resources, and get on Pod logs) is allowed and every excluded action
is refused: changes to those resources, Secrets, ServiceAccount tokens, RBAC,
certificate requests, exec, attach, port-forward, and the Pod, Service and Node
proxies. A grant in one namespace or on one name would escape those reviews, so
it also lists every binding: only the `alexandria-readonly`
`ClusterRoleBinding` may name the user, and no `RoleBinding` may name
`system:authenticated` or `system:unauthenticated`.
`argocd-sso` resolves `argocd.apps.justinhayes.me` to `192.168.0.240`
and sends three HTTPS requests with certificate verification and no credential:
a GET of `/api/v1/settings` must answer 200 and report a Dex connector of type
`github`, a GET of `/api/v1/applications` must be refused with 401, and a
gRPC-web POST to `/cluster.SettingsService/Get`, the read-only method the
`argocd` CLI calls first, must return the settings, with the declared URL, and
gRPC status 0. The Gateway must also negotiate HTTP/2 by ALPN, which the CLI
needs. Through the Kubernetes API it reads two ConfigMaps and compares them with
what `ansible/playbooks/bootstrap-argocd.yml` declares: `argocd-rbac-cm` must
hold exactly that policy, default role and scopes, and `argocd-cm` that Dex
expiry and connector grant types, which end a GitHub session 8 hours after
sign-in. The gate cannot sign in to GitHub. So it proves that sign-in is set up
as declared and that anonymous requests are refused; the operator proves the
rest of READY-04, that their own account signs in and has its rights, and that
another subject has none.
`argocd-local-access` uses the admin context because it reads Secrets. At the
same address an anonymous `/api/v1/applications` must be refused with 401, and
`/api/v1/settings` must report `userLoginsDisabled` true, which Argo CD computes
from its live accounts, and no `execEnabled` (Argo CD leaves out a false value).
It tries no login, because Argo CD counts failed logins and that could delay a
recovery login. In the cluster it requires no `accounts.` key in `argocd-cm` or
`argocd-secret`, no administrator password hash, time or token, no
`argocd-initial-admin-secret`, and no AppProject role or recorded project
token. It fails while the break-glass administrator is on.
`readonly-credential` uses the read-only file for real requests, and passes when
its certificate has at least 7 days left, listing Pods and reading a Pod log
work (a 401, a server error or no answer is an evaluation error), and these are refused with HTTP 403: reading a Secret, creating or
deleting a ConfigMap, exec, attach, port-forward, Node proxy, creating a
ServiceAccount token, and listing ClusterRoles or certificate requests. The
requests that would change something are server-side dry runs or name an object
that does not exist, with a new random suffix on every run, so nothing changes
whatever the answer. A 401 or server error on one of them is an evaluation
error.
`metrics` reads the `v1beta1.metrics.k8s.io` APIService, the Node list, and the
Node metrics API with the read-only credential, and passes when the APIService
reports `Available` `True` and points to Service `metrics-server` in namespace
`metrics-server`, and the Node metrics API returns non-empty CPU and memory
figures for every Node the Kubernetes API lists; it fails without asking the
metrics API when the APIService is missing, not available, or points to another
Service. Both gates use the read-only credential. `storage` reads the
`local-path-storage/local-path-provisioner` Deployment and the StorageClasses,
and passes when the Deployment reports the `Available` condition with at least
one ready replica and at least one available replica, and exactly one
StorageClass is marked as the default by either
`storageclass.kubernetes.io/is-default-class: "true"` or
`storageclass.beta.kubernetes.io/is-default-class: "true"`, named `local-path`,
with provisioner `rancher.io/local-path`; other non-default StorageClasses are
allowed. An authorization or server error is an evaluation error.
`grafana-access` resolves `grafana.apps.justinhayes.me` to `192.168.0.240`
and sends two HTTPS GET requests with certificate verification and no
credential through the Gateway: `/api/health` must answer 200 and an anonymous
`/api/search` must answer 401. It reads nothing from the Kubernetes API.
In `BootstrapReady`, `repository-scope` passes when `argocd` holds exactly one
repository Secret with only the declared GitHub App fields and no credential
template; GitHub confirms the credential; and the root Application proves the
connection: reconciled in the last 15 minutes (and not more than 2 minutes in
the future), synchronized to a commit revision, with no condition other than a
warning. To confirm the credential, the command signs a short-lived App JWT in
memory with the Secret's private key and sends one `GET` for the declared
installation to `api.github.com`, creating no installation token. The
installation must belong to the declared App, not be suspended, cover selected
repositories only, and permit exactly `contents:read` and `metadata:read`. HTTP
401, 403 or 404 fails the gate; a network or server error is an evaluation
error.
`MouseionReady` holds every `PlatformReady` gate, `mouseion-bindings`,
`mouseion-inputs`, `mouseion-active`, `mouseion-deployed`, `mouseion-serving`
and `mouseion-alert`. `MouseionOnboardingReady` was removed after the move; use
`MouseionReady`.
`mouseion-active` uses the admin context for access reviews and dry runs, which
store nothing. Application `argocd/mouseion-boundary` must exist in project
`platform` with path `components/mouseion-boundary` of the platform repository,
and the Namespace, `ResourceQuota`, `LimitRange`, ServiceAccount and
`default-deny` policy must each carry its `argocd.argoproj.io/tracking-id`. The
gate reads the `mouseion` Namespace and passes only when its tenancy, identity
and `active` lifecycle labels and its `restricted` `v1.36` Pod Security labels
are as declared, it carries `alexandria.io/gateway-access: "true"`, it holds
exactly the declared `ResourceQuota` and `LimitRange`, ServiceAccount `mouseion`
turns token automount off and names no image pull Secret, and the `default-deny`
`CiliumNetworkPolicy` denies all ingress and egress. It submits three Pods as
server-side dry runs: Pod Security must refuse a privileged Pod, the
`LimitRange` per-container CPU maximum must refuse a container asking for 5
CPUs, and a `restricted` Pod that names no resources must be admitted with its
`securityContext` unchanged and the `LimitRange` defaults applied. A refusal by
another check (quota or validation, for example) fails the gate, and a 403 that
no admission check explains is an evaluation error. Reports name the check, never
quote it. `SubjectAccessReview` requests for the ServiceAccount must refuse every
reviewed read and change in the namespace and cluster-wide; a review that
refuses with an `evaluationError` is an evaluation error. No `RoleBinding` or
`ClusterRoleBinding` may name it or its namespace's ServiceAccount group, nor
`system:serviceaccounts` or `system:authenticated`, except the API server's own
`ClusterRoleBinding`s `system:basic-user`, `system:discovery`,
`system:public-info-viewer` and `system:service-account-issuer-discovery`, and
those only while their `ClusterRole`s grant no more than the self-subject reviews
and the health, version, API discovery and issuer discovery URLs.
`mouseion-deployed` uses the read-only credential. Application
`argocd/mouseion` must exist in project `mouseion` and report `Synced` and
`Healthy`; claims `mouseion-stanza` and `mouseion-huggingface` must be `Bound`.
It reads `workloads/mouseion/release.yaml` from the public `alexandria-platform`
repository at the root Application's revision, which it takes only while that
Application is `Synced`, and requires a `sha256` digest for the chart and the
web, NLP and dictionary images and a version for the chart and the dictionary.
A missing file (HTTP 404) fails the gate, while an unavailable or non-200 source
other than 404 is an evaluation error. It requires at least one Running `web` Pod and one
Running NLP Pod labelled `app.kubernetes.io/name: mouseion` in `mouseion`. Every
container and initContainer image in those Pods must equal the corresponding
pinned image, and each must have a matching `.status.containerStatuses` (or, for
an init container, `.status.initContainerStatuses`) entry whose observed
`imageID` identifies the same pinned digest. Regular containers must show a
`running` state; init containers must show a successful completed state
(`terminated.exitCode` 0) or `running`. The web Pod's image volume(s) must all
use the pinned dictionary image, and the web container must mount each read-only
with a mount path. A missing Application, claim, Pod, image, status or image
digest, a non-running or failed container state, an unmounted or read-write
dictionary mount, a missing release file (HTTP 404), or any image mismatch fails
the gate; an unavailable release source other than 404 is an evaluation error.
`mouseion-serving` makes no Kubernetes read and uses the connection method of
`smoke-path`: it resolves `mouseion.apps.justinhayes.me` through the control
machine's normal system resolver to `192.168.0.240` and sends a
verified-certificate HTTPS GET for `/login` to `192.168.0.240` on port 443,
requiring HTTP 200. A resolver mismatch, certificate verification failure,
failed connection, or any status other than 200 fails the gate.
`mouseion-bindings` uses the admin context because it lists cluster-wide
policies. `mouseion` must hold exactly these `CiliumNetworkPolicy` objects, each
allowing exactly this: `default-deny`, which denies all;
`allow-gateway-to-web`, the Gateway to web on 8080; `allow-web-egress-to-nlp`
and `allow-nlp-ingress-from-web`, web to NLP on 50051;
`allow-web-egress-to-data-services`, web to `192.168.0.15:5432` and
`192.168.0.16:443`; `allow-web-egress-to-classical-hosts`, web to
`raw.githubusercontent.com`, `zenodo.org` and `api.openai.com` on 443;
`allow-nlp-egress-to-model-hosts`, NLP to `raw.githubusercontent.com`,
`huggingface.co`, `cas-server.xethub.hf.co` and `us.aws.cdn.hf.co` on 443; and
`allow-web-dns-egress` and `allow-nlp-dns-egress`, that component to kube-dns on
53 with DNS rules that are exactly a `matchName` for each of its hosts above and
`matchPattern: "**.cluster.local"` for Service names and search paths. It fails
on any `CiliumClusterwideNetworkPolicy` and on any `NetworkPolicy` in the
namespace. ConfigMap `alexandria-ca` must hold, under `ca.crt`, only the
certificate authority in `ansible/files/postgresql-ca.crt`. From the control
machine it then makes a TLS handshake that trusts only that authority and checks
the name, with `postgres.infra.justinhayes.me:5432` and
`s3.infra.justinhayes.me:443`. The control machine must therefore be a client
that `db01` and `obj01` admit, and must map both names to them. No SQL or S3
request is sent; PostgreSQL does receive the `SSLRequest` that starts TLS. A
failed verification or a refusal of TLS fails the gate, and a connection error or
a CA that cannot be loaded is an evaluation error. It does not show that a Pod
can connect: a control-machine handshake does not prove Pod connectivity from a
Node address, through Node DNS, or under the network policy; Node admission
changes happen through the admission runbooks.
`mouseion-inputs` uses the read-only credential. ExternalSecrets
`mouseion-database`, `mouseion-object-store` and `mouseion-llm` in `mouseion`
must report `Ready` and a refresh within the last two hours; the gate reads
their status, never a Secret. Claims `mouseion-stanza` (10Gi) and
`mouseion-huggingface` (5Gi) must exist with class `local-path` and access mode
`ReadWriteOnce`, and neither may be `Lost` or being deleted. A claim stays
`Pending` until a Pod uses it, so `Pending` passes.
`mouseion-alert` uses the read-only credential, reads no Secret and sends
nothing. ExternalSecret `argocd/argocd-notifications-healthchecks` must report
`Ready` with a refresh within the last two hours, target
`argocd-notifications-healthchecks` from ClusterSecretStore
`bitwarden-platform`, and map `healthchecks-url` from
`argocd.notifications.healthchecks_url`; ConfigMap
`argocd-notifications-cm` must hold the `service.webhook.healthchecks` service
with url `$healthchecks-url` only, the `on-mouseion-failed` and
`on-mouseion-deployed` triggers declaring the Mouseion-only failure
(Degraded or operation Error/Failed, taking precedence) and Synced+Healthy
success (with no failed operation) conditions, the templates they send (both
method POST; the failed template posting to `/fail` and the deployed template to
the service address itself), and one global subscription to both triggers with
no `oncePer`; and the rolled-out, available Deployment
`argocd-notifications-controller` must run its `notifications-controller`
container with `--secret-name=argocd-notifications-healthchecks`.
No readiness gate proves an anonymous clean pull (`READY-05`), and only part of
it has evidence:

- **Chart:** Mouseion's release verification job, `Verify the published chart`,
  pulls the chart version without registry credentials and checks that its
  defaults render the released web and NLP digests. The platform repository's
  render also pulls the pinned chart anonymously and checks its digests.
- **No registry credential:** `repository-scope`, and a read-only check from the
  trusted control machine that the Nodes have none configured (for example, no
  `auths` in the `RegistryConfigs` resource on Talos).
- **Images:** an anonymous OCI manifest request for each digest shows only that
  its manifest can be read without credentials, and the release job does not
  pull the images. An anonymous pull of the exact image digests into an empty
  image cache is **not proven** by any check or recorded evidence.

Record what was checked, and what was not, in the evidence summary under
`docs/evidence/platform/`.

The command exits `0` when everything requested passes, `1` when a gate fails,
a passing gate is still allowlisted, or a verdict is withheld, and `2` when a
gate cannot be evaluated (including unreachable API, authorization failure, or
a malformed recorded answer). Error precedence is `2`, then `1`, then `0`.

Known failures live in `docs/validation/readiness-allowlist.json` as
`{"BootstrapReady": {"<gate-id>": "<GitHub issue URL>"}}`; empty verdict maps,
as in
`{"BootstrapReady": {}, "PlatformReady": {}, "MouseionReady": {}}`,
are valid. Every entry must name
an existing gate and an issue URL. An allowlisted failure prints its ticket and
still withholds the verdict; a passing gate that is still allowlisted is itself
a failure in the console, report and exit status, so un-allowlist gates when
their tickets land. The tracked allowlist is currently empty.
`MouseionReady` also applies `PlatformReady`'s entries to the gates it holds
from that verdict.

With `--report <directory>` the command writes a sanitized Markdown report
named `<UTC compact timestamp>-<verdict or gates>.md` containing the date,
duration, source revisions, component pins, each gate, and the final verdicts.
When `mouseion-deployed` read the release pins,
the report also names the `alexandria-platform` revision it read and the chart,
image and dictionary versions and digests it took from that revision.
Source revisions include the Infra commit and the reconciled
`alexandria-platform` revision observed from the root Application when
available; otherwise the report says it was not observed. Component pins
include the substrate versions read from the repository plus platform
pins observed read-only from Argo CD Applications (cert-manager, External
Secrets, cert-manager-desec-webhook, Tailscale Operator, and
kube-prometheus-stack (`monitoring`) chart targetRevisions) and Deployments
(CoreDNS and agnhost image digests); any pin
not observed is reported as `not observed`. Reports never contain Secret
data, tokens, certificates, kubeconfig, tailnet addresses or names, raw
backend response text, or raw API objects; passing and failing reports redact
private identifiers by construction.

Ownership declarations are parsed by the shared `scripts/ownership.py` helper
in both `scripts/validate_repository.py` and the live `ownership-disjoint`
gate, so claim element types, claim formats and overlap detection agree. The
Infra CI check validates the Infra declaration only; `alexandria-platform`
validates its own declaration, and the live gate checks that every declared
Infra bootstrap claim exists without Argo CD tracking metadata.

Without a cluster, tailnet, or system-resolver access, the unit tests replay
recorded Kubernetes, Tailscale API, private DNS, normal-resolver, and
HTTP/TLS and TCP port probe answers for passing and failing cases from
`tests/fixtures/readiness/`:

```bash
python3 -m unittest discover -s tests -p test_verify_platform.py -v --durations 0
```

### `MouseionReady` prerequisites

`MouseionReady` needs Mouseion deployed and serving: web and NLP Pods Running
with their data and models, and a 200 from the login page. It applies only where
the cluster runs Mouseion. Its `mouseion-bindings` gate makes TLS handshakes
from the control machine, so the machine must be a client that `db01` and
`obj01` admit. Only the trusted control machine, `192.168.0.100`, is admitted
temporarily here; from any other machine that is not admitted, stop.

It stays a client of `db01` through the read-only login. It is a declared client
of `obj01` until the [ADR 0013 §5](../adr/0013-mouseion-runs-on-the-cluster.md)
retirement, so before that request the verdict as usual. After it, admit the
machine for this request only, from the root of this repository. The block
passes the changed client list as an extra-vars file outside the repository,
removes the admission when it exits, also after a failure, and never edits the
tracked `group_vars`. The playbook asks for the Vault passphrase twice:

```bash
(
  set -euo pipefail
  ADMIT_VARS=$HOME/.cache/mouseion-ready-admission.json
  mkdir -p "$HOME/.cache"
  python3 - "$ADMIT_VARS" <<'EOF'
import json, sys, yaml
with open("ansible/group_vars/object_store.yml") as handle:
    apps = yaml.safe_load(handle)["object_store_apps"]
app = next(app for app in apps if app["name"] == "mouseion")
if any(c["address"].split("/")[0] == "192.168.0.100" for c in app["clients"]):
    sys.exit("STOP: the machine is a declared client; request the verdict as usual")
app["clients"].append({"name": "control", "address": "192.168.0.100"})
with open(sys.argv[1], "w") as handle:
    json.dump({"object_store_apps": apps}, handle)
EOF
  object_store() {
    (cd ansible && ansible-playbook -i inventory.yml --ask-vault-pass \
      playbooks/object-store.yml --limit 192.168.0.16 "$@")
  }
  remove_admission() {
    object_store && rm -f -- "$ADMIT_VARS" ||
      echo "STOP: the temporary admission may remain; run the removal below"
  }
  trap remove_admission EXIT
  object_store -e "@$ADMIT_VARS"
  python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/
)
```

Then prove the removal. Port 443 of `obj01` must no longer answer this machine:

```bash
if timeout 10 bash -c '</dev/tcp/192.168.0.16/443' 2>/dev/null; then
  echo "STOP: port 443 is still open"
else
  echo "port 443 is closed"
fi
```

After `STOP`, run
`ansible-playbook -i inventory.yml --ask-vault-pass playbooks/object-store.yml --limit 192.168.0.16`
from `ansible/`, with no extra-vars file, delete
`~/.cache/mouseion-ready-admission.json`, and check again.

## Boundary command

`scripts/verify_boundary.py` checks the boundary in ADR 0020 §4 and `ACCESS-11`. It is read-only, runs on the machine it checks, and changes nothing. It takes `--machine dev01` or `--machine control01`, `--proxmox-host HOST`, `--control-tailnet-address ADDR` (required for `dev01`; optional and ignored for `control01`), and optionally `--report DIRECTORY`.

| Check | `dev01` passes when | `control01` passes when |
| --- | --- | --- |
| `talos-api` | TCP 50000 on all three Nodes is refused | it answers |
| `kubernetes-api` | TCP 6443 on `node01` is refused | it answers |
| `standalone-ssh` | TCP 22 on `db01` and `obj01` is refused | an SSH login as `justin` works |
| `control-ssh` | TCP 22 on both `control01` addresses is refused | not run |
| `proxmox-ssh` | an SSH login as `root` to the Proxmox host is refused | an SSH login as `root` works |
| `recovery-share` | nothing is mounted at `/srv/alexandria-recovery` | the recovery export `192.168.0.189:/volume1/alexandria-recovery` is mounted there with filesystem `nfs` or `nfs4` |
| `credential-files` | none of the listed credential files exists under `~/.kube`, `~/.talos`, `~/.config/alexandria/talos`, `~/Code` or `~/backups` | not run |
| `database-port` | TCP 5432 of `db01` answers | not run |

The SSH probes use `-F /dev/null`, `BatchMode=yes`, a three-second connect timeout, `UpdateHostKeys=no`, `StrictHostKeyChecking=yes`, and no `ControlMaster` or `ControlPath` multiplexing. They read the operator account's `~/.ssh/known_hosts` and never add or update entries. Before running, establish trusted Host keys for `db01`, `obj01` and the Proxmox host in `~/.ssh/known_hosts` from fingerprints verified out of band, such as on the Proxmox/DSM console or an existing trusted record; for example, inspect the key presented by an interactive `ssh` session and compare its `ssh-keygen -lf` fingerprint before accepting it. A missing or wrong Host key exits `2` instead of counting as refusal. Only a real connection refusal, a three-second timeout, or an SSH login permission denial counts as refused; a local key or file permission error, an unresolved name and any other SSH failure exit `2`.

`--control-tailnet-address` must be a valid IPv4 address and must not be in the LAN `192.168.0.0/24` (including `control01`'s LAN address and the other probed LAN targets); an invalid, LAN or duplicate target exits `2`. On `dev01`, `standalone-ssh` probes TCP port 22 so an open port fails even when SSH rejects authentication; on `control01` it requires a working login. `recovery-share` uses `findmnt` at the exact mountpoint and requires the documented export source and filesystem; a containing `/` or a different filesystem fails the check, and a `findmnt` error exits `2` instead of counting as nothing mounted.

`credential-files` looks for `config*` and `*.config` in `~/.kube` and `~/.talos`, for `talosconfig` and `config*` in the canonical `~/.config/alexandria/talos` location, and for `vault.yml`, `bitwarden-vault.yml`, `*.tfstate*`, `*.tfvars` and `alexandria-recovery-*.gpg` in `~/Code` and `~/backups`; it ignores `*.example` and `.terraform/`, opens no file, and prints every matching path without truncation. Each endpoint in a grouped check is evaluated even when another endpoint returns an evaluation error, so one error does not hide another open path.

```bash
python3 scripts/verify_boundary.py --machine dev01 \
  --proxmox-host HOST --control-tailnet-address ADDR --report docs/evidence/platform/
python3 scripts/verify_boundary.py --machine control01 \
  --proxmox-host HOST --report docs/evidence/platform/
```

The command prints one `PASS`, `FAIL`, or `ERROR` line per check it runs. It exits `0` when every check passes, `1` when a check fails, and `2` when a check cannot be evaluated (a missing or invalid argument, an unresolved name, a missing tool, a Host-key failure, or an unexpected probe error). Error precedence is `2`, then `1`, then `0`. On `control01` a refused required path fails its check. Neither `--proxmox-host` nor `--control-tailnet-address` is ever printed or written to the report, and the report directory path is not printed; diagnostics use fixed categories rather than raw SSH output. With `--report` the command writes a dated sanitized report named `<UTC compact timestamp>-boundary-<machine>.md`.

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
