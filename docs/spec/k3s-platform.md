# Platform implementation specification

Status: decision-complete implementation handoff

## Destination

Evolve the existing three-Node cluster into a recoverable Bootstrap substrate
and a Git-reconciled platform based on Cilium/Hubble, Argo CD, Gateway API,
cert-manager, External Secrets, and Tailscale. The resulting platform runs
Mouseion and must reach `MouseionReady`. PostgreSQL stays outside the cluster, on
`db01`.

This document is the normative cross-repository specification. Linked decision
issues preserve rationale; implementation tickets and acceptance evidence refer
to the stable requirement IDs defined here.

## Scope

- Rebuild the cluster onto the decided Cilium datapath.
- Establish the permanent Ansible/Argo CD ownership boundary.
- Create and reconcile the `alexandria-platform` Desired-state repository.
- Provide tailnet-only HTTPS exposure, private DNS, public certificate trust,
  secret delivery, operator access, Workload admission, and recovery procedures.
- Prepare Mouseion's artifacts and declared Workload boundary, and run
  Mouseion on the cluster
  ([ADR 0013](../adr/0013-mouseion-runs-on-the-cluster.md)).
- Specify the PostgreSQL infrastructure and recovery contract. Its deployment
  is separate work under [ADR 0004](../adr/0004-shared-postgresql-on-db01.md).
- Prove `BootstrapReady`, `PlatformReady`, and `MouseionReady` with timestamped
  evidence.

## Non-goals

- Deploying PostgreSQL to the cluster.
- Public application exposure, router changes, or public application A/AAAA
  records.
- A highly available Kubernetes control plane, database, or site.
- General Synology integration unrelated to recovery state or PostgreSQL
  backups.
- Treating replicas, cached images, snapshots, or recovery copies as an HA
  claim.

## System invariants

- The cluster remains one Master and two Workers on one Proxmox host.
- The trusted control machine is the recovery authority and can rebuild the
  Bootstrap substrate without the cluster or Argo CD.
- Ansible and Argo CD never own the same Kubernetes resource. Ownership overlap
  is a hard validation failure.
- Git is authoritative for durable desired state. Emergency live repair is
  temporary and must be followed by source correction and reconciliation.
- Bitwarden Secrets Manager Cloud is the sole authority for runtime platform
  and Mouseion values. Ansible Vault retains only Bootstrap, infrastructure,
  and recovery credentials.
- Tailscale grants network reachability, not application identity or
  authorization.
- Mouseion runs on the cluster, managed by Argo CD. PostgreSQL on `db01` has its
  own lifecycle.

## Repository ownership

| Repository or authority | Owns | Must not own |
| --- | --- | --- |
| `alexandria-infra` | OpenTofu infrastructure, Talos machine configuration and Standalone VM configuration, Kubernetes on Talos, Gateway API CRDs, Cilium/Hubble, Argo CD controllers and configuration (including `argocd-cm`, `argocd-cmd-params-cm`, and `argocd-rbac-cm`), the root Application, pre-ESO credentials, recovery bundle, the readiness command (the live verifier for all three verdicts), PostgreSQL procedures | Reconciled platform resources or Mouseion application releases |
| `alexandria-platform` | Projects, platform child Applications, Argo CD's route, cert-manager, ESO, Tailscale Operator resources, private DNS, Gateway and routes, the local storage provisioner and its `local-path` StorageClass, Metrics Server and its `APIService`, the monitoring stack ([ADR 0016](../adr/0016-prometheus-monitoring.md)), Loki and the log collector ([ADR 0018](../adr/0018-loki-keeps-logs.md)), Workload boundaries | Talos, Kubernetes, Cilium/Hubble, Gateway API CRDs, Argo CD controllers or configuration, root Application, pre-ESO credentials |
| `mouseion` | Application source, two runtime images, versioned OCI Helm chart, separately versioned dictionary index image, release metadata, runtime health behavior | Homelab-specific values, namespace guardrails, platform credentials, PostgreSQL deployment |
| Bitwarden Secrets Manager | Runtime platform and Mouseion secret values | Bootstrap-only credentials or a second recovery export |
| Synology | Encrypted infrastructure recovery bundles, the PostgreSQL backup repository, and the object storage backup repository | Live PostgreSQL data or a second runtime-secret authority |

## Normative requirements

### Bootstrap substrate

- **BOOT-01:** Ansible exclusively owns the Talos machine configuration,
  including host networking and the Node firewall, applied through the Talos API
  from `talosctl` patch files, the Kubernetes installation and Node membership
  that it brings, the Talos secrets, Gateway API CRDs, Cilium/Hubble, Argo CD namespaces/CRDs/controllers, all Argo CD configuration
  including `argocd-cm`, `argocd-cmd-params-cm`, and `argocd-rbac-cm`, one root
  `Application`, and every credential required before ESO is healthy
  ([ADR 0008](../adr/0008-cilium-gateway-and-readiness-command.md) §3).
- **BOOT-02:** Bootstrap is operator-invoked from the trusted control machine,
  reconciles complete pinned state on every run, and leaves Argo-owned resources
  untouched.
- **BOOT-03:** Talos and its Kubernetes version are pinned by `talos_version`
  and `kubernetes_version` in `ansible/group_vars/all/vars.yml`. The cluster
  uses IPv4 Pod CIDR `10.42.0.0/16` and Service CIDR `10.43.0.0/16`, and
  disables Flannel, kube-proxy, and the forwarding of cluster DNS to the host
  while retaining CoreDNS. Talos bundles no local storage provisioner or Metrics
  Server: Argo CD supplies local storage (`WORKLOAD-07`) and Metrics Server
  (ADR 0010 §6).
- **BOOT-04:** Ansible installs standard Gateway API `v1.6.3` CRDs for
  `GatewayClass`, `Gateway`, `HTTPRoute`, `GRPCRoute`, `TLSRoute`,
  `BackendTLSPolicy`, and `ReferenceGrant`; it installs no experimental CRDs,
  `TCPRoute`, `UDPRoute`, or `ListenerSet` without a later concrete need.
- **BOOT-05:** Ansible installs pinned Cilium `1.20.6` and validates it before
  installing pinned Argo CD `v3.6.7` from the `argo-cd` chart `10.20.14`.
- **BOOT-06:** The root Application first targets
  `clusters/homelab/bootstrap`, waits for the projects to be active, and then
  advances to the complete `clusters/homelab` catalog. The complete catalog
  lists only Applications that have been built, so it starts with only the
  projects (ADR 0008 §6). The root remains the only Application permitted to use
  Argo CD's default project.
- **BOOT-07:** A failed Reconciled platform sync leaves healthy networking and
  Argo CD in place. Ambiguous Kubernetes datastore or datapath state triggers a
  rebuild rather than an improvised mixed datapath.
- **BOOT-08:** Bootstrap changes are source-first, change one substrate pin at
  a time unless a compatibility transition is inseparable, and restore the
  prior declaration on rollback.

### Cluster networking

- **NET-01:** Cilium is the sole Kubernetes service, network-policy, and
  north-south datapath owner, with kube-proxy replacement and L7 proxying
  enabled. `socketLB.hostNamespaceOnly` is true, which keeps socket load
  balancing out of Pods (ADR 0008 §2).
- **NET-02:** Cilium uses IPv4 `kubernetes` IPAM and VXLAN encapsulation. UDP
  8472 is permitted only among Nodes, and Pod routes are not advertised to the
  LAN.
- **NET-03:** One Cilium agent and one standalone Envoy run per Node; one
  Cilium operator and one Hubble Relay run for this homelab-sized platform.
  Hubble UI and persistent flows are excluded. Hubble's metrics are collected
  ([ADR 0022](../adr/0022-hubble-metrics.md)).
- **NET-04:** Ansible owns an LB-IPAM pool spanning `192.168.0.240` through
  `192.168.0.247`, restricted by namespace and generated Service identity. BGP
  and L2 announcements remain disabled.
- **NET-05:** Argo CD owns one shared Gateway in a dedicated platform namespace
  and requests `192.168.0.240`. A second Gateway requires a distinct trust
  boundary.
- **NET-06:** Only selected Workload namespaces may attach routes. Application
  namespaces may own admitted `HTTPRoute` resources; cross-namespace references
  require explicit platform-owned `ReferenceGrant` resources.
- **NET-07:** Bootstrap namespaces do not receive cluster-wide default-deny.
  Every Workload namespace receives platform-owned default-deny ingress and
  egress plus exact allowances.
- **NET-08:** Source addresses and Envoy forwarding headers are preserved for
  diagnostics but are never interpreted as tailnet user identity.

### GitOps and artifacts

- **GITOPS-01:** The `alexandria-platform` repository is the sole desired
  state source for the Reconciled platform. Argo CD reconciles only its
  protected `main` branch and immutable published packages.
- **GITOPS-02:** The repository uses an explicit Kustomize catalog rooted at
  `clusters/homelab/bootstrap` and `clusters/homelab`, lifecycle-aligned
  component paths, and `workloads/mouseion` bindings. It does not introduce
  speculative environment overlays or directory-generating ApplicationSets.
- **GITOPS-03:** One child Application represents each independently versioned
  or recoverable lifecycle unit. Sync waves and health gates, never sleeps,
  encode dependencies.
- **GITOPS-04:** Reconciled platform packages use exact versions. Cilium, Argo
  CD, and Gateway API versions remain exclusively pinned by Ansible. Renovate
  may propose but never merge changes automatically. Only Mouseion's web, NLP
  and chart pins may change and merge without a person, within the updater's
  limits ([ADR 0017](../adr/0017-mouseion-deploys-itself.md) §1, §2).
- **GITOPS-05:** Mouseion publishes one SemVer release containing a public OCI
  Helm chart and public `web` and `nlp` images. The chart uses an exact version;
  both images use OCI digests; release metadata records all three artifacts. The
  dictionary index is a separate public OCI image with its own version,
  `<index format>-<dump date>`, and holds only sources that Mouseion's licence
  review has cleared for republication (ADR 0008 §5). A main build of Mouseion
  may keep an earlier `web` or `nlp` image, which its chart names by digest
  ([ADR 0017](../adr/0017-mouseion-deploys-itself.md) §1).
- **GITOPS-06:** Mouseion artifacts are published only by a GitHub-hosted job
  whose `GITHUB_TOKEN` grants `contents: read` and `packages: write`. Publishing
  is immutable and refuses an existing version.
- **GITOPS-07:** Anonymous clean clients, Argo CD, and clean Nodes must fetch
  the exact chart and images without repository Secrets, `imagePullSecret`
  values, Node registry credentials, Bitwarden values, or either GitHub App.
- **GITOPS-08:** Mouseion CI owns generic package behavior; the platform owns
  chart/image pins, environment values, secret references, PostgreSQL binding,
  policies, and exposure. Cross-repository Kustomize patches, duplicate
  resource overrides, and mutable references are forbidden.
- **GITOPS-09:** Automated sync, self-heal, and prune are enabled with
  `allowEmpty: false`. Namespace, child Application, shared Gateway,
  certificate, store, and other high-blast-radius deletion requires explicit
  prune confirmation.
- **GITOPS-10:** GitHub-hosted pull-request checks render all Helm and Kustomize
  inputs, validate Kubernetes and pinned CRD schemas, enforce ownership and
  catalog dependencies, reject mutable pins and forbidden credentials, and
  scan for secrets without cluster or LAN credentials.

### Secret authority

- **SECRET-01:** Bitwarden Secrets Manager has projects
  `alexandria-platform` and `mouseion`, each with one dedicated machine account
  limited to that project. The personal Password Manager vault is not used.
- **SECRET-02:** Machine-account tokens reside only in Ansible Vault and in
  separate Ansible-owned Kubernetes Secrets in `external-secrets`. Argo CD and
  ESO never own or patch those token Secrets.
- **SECRET-03:** Argo CD installs cert-manager first, then internal TLS for the
  Bitwarden SDK server, then pinned ESO and SDK-server releases.
- **SECRET-04:** `bitwarden-platform` and `bitwarden-mouseion`
  `ClusterSecretStore` resources use explicit namespace allowlists. PushSecret
  reconcilers and broad or regular-expression grants are disabled.
- **SECRET-05:** Every `ExternalSecret` uses explicit `spec.data`, remote names
  of `<scope>.<target-secret>.<key>`, `Periodic` refresh at one hour,
  `creationPolicy: Owner`, and `deletionPolicy: Retain`. The scope is the
  project's or component's name, matching the Bitwarden project. `dataFrom.find`
  is forbidden.
- **SECRET-06:** One harmless canary per project continuously proves store
  access. Store and canary failures are visible in Argo CD health.
- **SECRET-07:** Machine tokens rotate every 90 days; runtime values use their
  consumer-specific activation procedure. Replacement is verified before old
  material is revoked.
- **SECRET-08:** Existing materialized Secrets may carry workloads through a
  provider outage, but new reconciliation and clean rebuild wait for provider
  recovery. No second export of runtime values is retained.

### Tailnet edge and certificates

- **EDGE-01:** Authorized clients reach applications through
  `tailnet client -> Tailscale Connector -> 192.168.0.240 -> Cilium Envoy ->
  HTTPRoute backend`. Tailscale L7 ingress is not placed in this path.
- **EDGE-02:** A two-replica Connector advertises only
  `192.168.0.240/32` through a dedicated auto-approved tag and retains default
  subnet-router SNAT. No LAN, Pod CIDR, Service CIDR, or LB-IPAM range is
  advertised.
- **EDGE-03:** `group:alexandria-users`, initially containing the operator, may
  reach TCP 443 on the Gateway VIP and TCP/UDP 53 on the private DNS Tailscale
  Service IP. Tailnet membership alone grants nothing.
- **EDGE-04:** `apps.justinhayes.me` is tailnet-only application DNS. A
  two-replica, authoritative, non-recursive CoreDNS service returns wildcard A
  records to `192.168.0.240` with a 300-second TTL. The Gateway rejects names
  without an attached route.
- **EDGE-05:** OpenTofu owns tailnet tags, groups, grants, route approval, and
  split DNS. Initial policy omits split DNS; after the platform-created DNS
  Service obtains its Tailscale IP, a second Infra transaction adds that exact
  resolver.
- **EDGE-06:** The shared Gateway exposes TCP 443 only and serves one publicly
  trusted Let's Encrypt wildcard certificate for
  `*.apps.justinhayes.me`. TCP 80 and HTTP-01 are unavailable.
- **EDGE-07:** A namespaced ACME Issuer and explicit Certificate use DNS-01
  against the public `justinhayes.me` zone at deSEC. Argo CD installs the
  solver, a pinned and source-reviewed `su541/cert-manager-desec-webhook`, whose
  Secret access is limited to the deSEC token. Validation starts only after both
  deSEC nameservers return the challenge record. Staging succeeds before
  production; private keys rotate on renewal.
- **EDGE-08:** OpenTofu owns only the runtime token's policies: deny writes by
  default and allow only the `_acme-challenge.apps` TXT RRset in
  `justinhayes.me`. It never owns the zone or its site and mail records, so
  platform teardown cannot remove them. The runtime token is created outside
  OpenTofu without domain or token management permissions, stored in Bitwarden,
  and delivered by an explicit `ExternalSecret`; OpenTofu receives only its
  non-secret ID. The certificate Secret is rebuildable and is not backed up.
- **EDGE-09:** Hover remains the registrar and names deSEC's nameservers for
  `justinhayes.me`, a documented manual step. deSEC and Tailscale administration
  credentials remain outside both the cluster and OpenTofu state.

### Operator access

- **ACCESS-01:** Argo CD is available only at
  `https://argocd.apps.justinhayes.me` through the shared Gateway. UI and CLI
  use the same route; CLI uses SSO and gRPC-web. `argocd-server` accepts plain
  HTTP only from admitted in-cluster traffic behind Envoy.
- **ACCESS-02:** A dedicated GitHub OAuth App backs Dex. Dex retains stable
  numeric subjects, binds only the operator's exact subject to `role:admin`,
  and gives every other authenticated subject an explicit no-permission role.
- **ACCESS-03:** Anonymous access, local API accounts, automation tokens, and
  the web terminal are disabled. Sessions last eight hours.
- **ACCESS-04:** A separate GitHub App provides exact-URL Git access
  with only Metadata read and Contents read. It has no webhooks, user
  authorization, owner-wide template, PAT, deploy key, or fallback credential.
- **ACCESS-05:** Ansible owns each Argo repository Secret and the GitHub App
  private key in Ansible Vault. The OAuth secret is a runtime value in the
  Bitwarden platform project and is materialized by ESO.
- **ACCESS-06:** The built-in Argo administrator is disabled after exact-subject
  SSO validation and is not retained as a recovery secret. Temporary recovery
  uses Kubernetes access and `kubectl port-forward`, then removes all temporary
  local-account material.
- **ACCESS-07:** A platform-owned `alexandria-readonly` ClusterRole and binding
  permit safe get/list/watch and Pod logs but deny Secret contents, token
  subresources, mutation, RBAC, CSR, exec, attach, port-forward, and Node proxy.
- **ACCESS-08:** The trusted control machine creates and approves, with the
  admin kubeconfig, a 30-day client certificate for the read-only identity. The
  Ansible-held admin kubeconfig remains break-glass authority; Git remains the
  normal write path.
- **ACCESS-09:** GitHub App and OAuth credentials rotate every 180 days and
  after exposure or scope changes. Replacement is proven before revocation
  where the provider supports overlap.
- **ACCESS-10:** The Standalone VM `control01` is the Control machine and has no
  other job. It runs no coding agent, development toolchain, container runtime,
  or service for other machines, and holds no model credential and no credential
  that can push to GitHub. It accepts no inbound connection from the LAN; the
  tailnet policy defines the operator's access. SSH never accepts a password, and
  a console password, kept by the operator, is the way back when that access
  fails ([ADR 0020](../adr/0020-control01-is-the-control-machine.md) §1 to §3).
- **ACCESS-11:** After
  [#392](https://github.com/justin-hayes/alexandria-infra/issues/392), dev01 keeps
  only the `mouseion_readonly` database login. It has no access to the Talos API,
  the Kubernetes API, the Standalone VMs over SSH, the recovery share, or
  `control01`, and no read-only cluster credential.
  `control01` is not a database client
  ([ADR 0020](../adr/0020-control01-is-the-control-machine.md) §4).

### Workload admission

- **WORKLOAD-01:** Each Workload has one dedicated namespace and one immutable
  Workload identity. Initial namespaces are `mouseion` and `platform-smoke`.
  The one exception is the temporary namespace `mouseion-restore`, which exists
  only while the quarterly restore test runs and is not a Workload
  ([ADR 0020](../adr/0020-control01-is-the-control-machine.md) §8).
- **WORKLOAD-02:** Workload namespaces carry exact tenancy, identity, and
  lifecycle labels. Gateway eligibility exists only in `activating` or
  `active`. Pod Security enforce/warn/audit is `restricted`, pinned to the
  cluster minor version.
- **WORKLOAD-03:** Lifecycle states are `declared`, `admitted`, `activating`,
  `active`, `decommissioning`, and `removed`. `admitted` creates the boundary
  but no Workload Application. Failed activation removes exposure and returns
  to `admitted`.
- **WORKLOAD-04:** A platform-project boundary Application owns Namespace,
  labels, quota, defaults, tokenless ServiceAccount, policy, caches, grants,
  and guardrails. A restricted Workload Application owns only admitted
  application resources, `HTTPRoute`, and `ExternalSecret`.
- **WORKLOAD-05:** Mouseion aggregate requests are 6 CPU, 12 GiB memory, and
  10 GiB ephemeral storage; limits are 10 CPU, 18 GiB memory, and 30 GiB
  ephemeral storage. Object ceilings are 30 Pods, 10 Services, 20 ConfigMaps,
  20 Secrets, and 20 Jobs.
- **WORKLOAD-06:** Mouseion container defaults are requests of `100m`, `128Mi`,
  and `256Mi` ephemeral storage and limits of 1 CPU, 1 GiB, and 2 GiB.
  Per-container maxima are 4 CPU, 8 GiB, and 10 GiB.
- **WORKLOAD-07:** The platform owns exactly two Mouseion `local-path`,
  `ReadWriteOnce` cache PVCs: 10 GiB for Stanza and 5 GiB for Hugging Face.
  They are disposable reproducible caches, receive no backup promise, and are
  not created or resized by Mouseion. The dictionary index is an immutable
  published public image with its own version, mounted read-only, not mutable
  storage (ADR 0008 §5). The `local-path` StorageClass and its provisioner are
  the `local-path-storage` package in `alexandria-platform`, and it is the only
  default StorageClass (ADR 0010 §6).
- **WORKLOAD-08:** `platform-smoke` is subject to the same boundary with zero
  PVCs, at most 3 Pods and 2 Services, aggregate requests of `250m` CPU and
  `256Mi` memory, and aggregate limits of `500m` CPU and `512Mi` memory.
- **WORKLOAD-09:** Workload policy grants only reviewed bilateral paths.
  Mouseion paths are Gateway-to-web TCP 8080, web-to-NLP TCP 50051, DNS,
  web-to-`192.168.0.15:5432`, and web-to-`192.168.0.16:443`. Internet egress is
  limited to the exact model-download endpoints, OPDS endpoints, and optional
  OpenAI-compatible endpoint recorded in Mouseion's cluster contract
  ([justin-hayes/mouseion#1131](https://github.com/justin-hayes/mouseion/issues/1131)).
  Everything else remains denied.
- **WORKLOAD-10:** Mouseion uses a platform-owned ServiceAccount with token
  automount disabled and receives no Kubernetes API permission, cluster-scoped
  resource, registry credential, raw Secret, RBAC, policy, Namespace, quota,
  PVC, or Argo CD authority.
- **WORKLOAD-11:** The `platform` AppProject uses explicit source, destination,
  API-group, and kind allowlists derived from rendered packages. The `mouseion`
  AppProject permits only the exact public chart source and platform Git source,
  the `mouseion` namespace, and admitted namespaced kinds.
- **WORKLOAD-12:** Decommissioning removes Gateway eligibility and routes first,
  verifies dependency and data disposition, removes Workload resources and
  generated Secrets, explicitly disposes caches, and deletes the Namespace last
  in a separate approved change. Remote Bitwarden values survive namespace
  deletion.

### PostgreSQL contract

- **DATA-01:** One directly managed PostgreSQL 19 primary runs on the dedicated
  Standalone VM `db01`. It shares the Proxmox failure domain and is not HA.
- **DATA-02:** The service objective is verified restoration within eight hours
  and no more than 15 minutes of committed-data loss, for up to 20 GiB of live
  data while Synology and required hosted authorities remain available.
- **DATA-03:** OpenTofu owns `db01`, with Proxmox deletion protection, and its
  separate 50 GiB `local-lvm` data disk. Ansible owns guarded filesystem
  initialization, PostgreSQL, pgBackRest, TLS, firewall, checks, and recovery.
  The disk is not encrypted, so the service starts unattended. Live `PGDATA`
  never uses NFS.
- **DATA-04:** PostgreSQL listens only on loopback and `192.168.0.15` and
  requires `hostssl`, SCRAM-SHA-256, and `sslmode=verify-full`. The firewall and
  `pg_hba.conf` admit exact client addresses to exact databases. The clients
  of Mouseion's login are the three Nodes (`192.168.0.10` to `192.168.0.12`)
  ([ADR 0013](../adr/0013-mouseion-runs-on-the-cluster.md) §1, §5).
  The read-only login is admitted from dev01 (`192.168.0.100`) only.
- **DATA-05:** Every client uses the stable name
  `postgres.infra.justinhayes.me`. It has no public DNS record; each client
  environment maps it to an address. The Reconciled platform owns the in-cluster
  mapping.
- **DATA-06:** Ansible owns the private CA shared by PostgreSQL and the object
  store, and one-year server certificates for both services; only the public CA
  is committed for application trust. The local `postgres` administrator has no
  TCP login.
- **DATA-07:** Each app has one non-superuser login that owns only its App
  database. Mouseion's login runs its embedded application and River migrations.
  Its pool holds at most 10 connections, its role at most 20, and the server at
  most 50. A separate read-only login serves copies of Mouseion's data.
- **DATA-08:** Bitwarden is authoritative for database passwords. Ansible fetches
  them transiently to reconcile roles. ESO delivers Mouseion's password to the
  cluster from the same value
  ([ADR 0013](../adr/0013-mouseion-runs-on-the-cluster.md) §2). dev01 holds
  the `mouseion_readonly` password and no other
  ([ADR 0020](../adr/0020-control01-is-the-control-machine.md) §4).
- **DATA-09:** Backups use encrypted pgBackRest to a dedicated Synology NFS share
  with a 100 GiB quota, five-minute archive timeout, weekly full and daily
  differential backups, four complete chains, and eight weekly encrypted logical
  dumps with globals.
- **DATA-10:** Restore always targets a scratch cluster and moves clients only
  after validation. A successful restore precedes the first cutover. Quarterly
  PITR and annual timed replacement-VM exercises prove RPO/RTO; restores reapply
  the current Bitwarden credentials.
- **DATA-11:** A five-minute systemd check reports disk, mount, PostgreSQL,
  archive, backup, repository, capacity, and TLS state through Healthchecks.io.
  Disk and repository alert at 70 percent and require expansion before 80
  percent. Each result is also a metric
  ([ADR 0021](../adr/0021-metrics-from-db01-and-obj01.md) §6).
- **DATA-12:** This specification deploys no PostgreSQL. Deployment and
  Mouseion's cutover follow ADR 0004 and do not wait for `PlatformReady`.

The implementation-ready procedures that satisfy `DATA-01` through `DATA-12`
and `READY-06` live in [`docs/postgresql/`](../postgresql/README.md).

### Object storage contract

| ID | Requirement |
| --- | --- |
| `OBJ-01` | One non-HA Garage server on the Standalone VM `obj01` (§1) |
| `OBJ-02` | Verified restore within eight hours, at most 15 minutes of lost files (§7) |
| `OBJ-03` | VM ownership, deletion protection, guarded data disk (§1) |
| `OBJ-04` | Pinned Garage version, replication factor 1, flushed writes (§4) |
| `OBJ-05` | `s3.infra.justinhayes.me`, verified TLS, exact client addresses (§3); only the three Nodes are clients of the `mouseion` bucket ([ADR 0013](../adr/0013-mouseion-runs-on-the-cluster.md) §1, §5) |
| `OBJ-06` | One bucket, key, and size limit per app, with Bitwarden as key authority (§2) |
| `OBJ-07` | Optional expiry per app, which the app's key cannot change (§2) |
| `OBJ-08` | Encrypted snapshots of every bucket every 15 minutes (§5) |
| `OBJ-09` | Retention per app, and a weekly read-back of all backup data (§5) |
| `OBJ-10` | Restore to a scratch bucket first, using the two-snapshot rule (§6) |
| `OBJ-11` | One five-minute health check covering #148's signal table |
| `OBJ-12` | Recovery proven before any app moves, then exercised regularly (§7) |

The implementation-ready procedures that satisfy `OBJ-01` through `OBJ-12`
live in [`docs/garage/`](../garage/README.md).

### Lifecycle and recovery

- **LIFE-01:** Installation order is external prerequisites; Talos machine
  configuration, etcd and Kubernetes; Gateway API CRDs; Cilium/Hubble; Argo CD and staged root handoff; certificate
  foundation; ESO/stores/canaries; public wildcard certificate; Tailscale
  Operator; private DNS/Connector; split DNS; Gateway exposure; access; Workload
  boundaries.
- **LIFE-02:** One lifecycle transaction changes one component pin or one
  external configuration surface. A reviewed compatibility plan may group only
  an inseparable transition.
- **LIFE-03:** Pull-request checks precede live checks. A trusted-control-machine
  verifier emits timestamped sanitized reports after initial installation,
  every accepted lifecycle change, every recovery, and monthly. A routine
  Mouseion update by the updater needs no report
  ([ADR 0017](../adr/0017-mouseion-deploys-itself.md) §1, §2).
- **LIFE-04:** Reviewed reports live under
  `alexandria-infra/docs/evidence/platform/` and include date, source revisions,
  component pins, duration, individual gates, and final verdicts. Secrets,
  private data, and unreviewed raw logs never enter Git.
- **LIFE-05:** A planned change gets one source-level corrective attempt or 60
  minutes of diagnosis after a hard-gate failure, whichever comes first, then
  restores the previous declaration and reruns local and end-to-end gates.
- **LIFE-06:** Rebuild replaces continued live repair when datastore or
  datapath state is ambiguous, ownership overlap exists, or the prior
  declaration cannot reproduce its previous verdict.
- **LIFE-07:** The encrypted Synology recovery bundle contains Ansible Vault,
  OpenTofu state, and required non-secret recovery inputs but no Bitwarden
  runtime values. Bundle, Synology, and Bitwarden recovery keys remain outside
  the bundle.
- **LIFE-08:** Every accepted OpenTofu-state or Ansible-Vault mutation creates,
  checksums, decrypts, and parses a new bundle in a temporary location. Retain
  ten transaction versions and twelve monthly versions under Synology
  snapshots.
- **LIFE-09:** Initial commissioning and annual exercises rebuild the actual
  three-Node cluster from empty Talos VMs, created from the pinned Talos image,
  and a clean checkout to `PlatformReady` within four hours, assuming declared
  external authorities and the Talos image are available.
- **LIFE-10:** Security and patch updates are reviewed monthly. Known-exploited
  or critical fixes apply within seven days; other supported security and patch
  releases within 30 days. Nothing auto-merges or auto-upgrades, except
  Mouseion's web, NLP and chart pins
  ([ADR 0017](../adr/0017-mouseion-deploys-itself.md) §1, §2).
- **LIFE-11:** Every runbook states prerequisites, authoritative inputs,
  commands, expected observations, hard stops, rollback or rebuild path, and
  retained evidence.

### Readiness verdicts

- **READY-01:** `BootstrapReady` requires API reachability; three Ready Nodes;
  exact Gateway API CRDs; healthy CoreDNS, Cilium agents/operator, kube-proxy
  replacement, cross-Node connectivity, and Hubble Relay; available Argo CD
  CRDs/controllers; exact repository access; successful staged root handoff;
  zero Ansible/Argo ownership overlap; and Node ports that, probed from the
  trusted control machine, answer only where the platform allows (`NET-02`).
  Its report names the Talos and Kubernetes versions.
- **READY-02:** `PlatformReady` requires every gate that the readiness command
  holds for it to pass (ADR 0008 §4). Those gates cover healthy Bitwarden stores
  and canaries; only the Gateway `/32` advertised; healthy private DNS, split DNS,
  Connector, and ProxyGroup; an available metrics API returning CPU and memory
  for every Node; the `local-path` storage provisioner and default StorageClass;
  and an Accepted, Programmed, ResolvedRefs Gateway holding only
  `192.168.0.240`.
- **READY-03:** `platform-smoke` proves authorized tailnet DNS, public TLS,
  Gateway routing, cross-Node service, and default-deny policy. Negative checks
  prove recursion, TCP 80, non-tailnet access, unauthorized tailnet access,
  undeclared traffic, and unlabelled route attachment fail.
- **READY-04:** Argo readiness proves UI and CLI SSO for the exact subject,
  deny-by-default for another subject, failure of anonymous/local-token/terminal
  access, exact repository scope, and recovery without Gateway, DNS, SSO, ESO,
  or Git.
- **READY-05:** Artifact readiness proves anonymous clean pulls of the exact
  chart version and both image digests and absence of every registry credential
  path.
- **READY-06:** `MouseionReady` proves that Mouseion is `active` on the cluster
  ([ADR 0013](../adr/0013-mouseion-runs-on-the-cluster.md) §3) and that its
  failure alert is configured
  ([ADR 0017](../adr/0017-mouseion-deploys-itself.md) §4). It requires
  `PlatformReady` and the gates `mouseion-bindings`, `mouseion-inputs`,
  `mouseion-active`, `mouseion-deployed`, `mouseion-serving`, and
  `mouseion-alert`.
- **READY-07:** Every hard gate is pass/fail. Warning-only exceptions cannot
  produce a readiness verdict.

## Dependency graph

The remaining work is split into these specs:

- [#185: Rebuild the cluster on Cilium and hand it to Argo CD](https://github.com/justin-hayes/alexandria-infra/issues/185)
- [#186: Serve cluster apps over private HTTPS](https://github.com/justin-hayes/alexandria-infra/issues/186)
- [#187: Give the operator safe access to Argo CD and the cluster](https://github.com/justin-hayes/alexandria-infra/issues/187)
- [justin-hayes/mouseion#4422: Publish Mouseion as versioned images and a chart](https://github.com/justin-hayes/mouseion/issues/4422)
- [#188: Prepare the cluster to receive Mouseion](https://github.com/justin-hayes/alexandria-infra/issues/188)

GitHub's native parent and blocking links are authoritative for order and
status. This document does not repeat them. The [platform repository
index](../platform-repository.md) lists the tickets in `alexandria-platform`.

## Ticket acceptance contract

Every implementation ticket contains:

- The requirement IDs it satisfies.
- Its prerequisites and native blocking edges where the tracker supports them.
- One owned, demonstrable outcome and explicit non-goals.
- Executable positive and negative checks rather than resource-presence claims.
- The sanitized evidence retained on completion.
- Hard stop conditions and the rollback or rebuild response.
- No unresolved product or architecture choice.

Component tickets also deliver their local recovery procedure, and add or
un-allowlist the readiness gates they make pass (ADR 0008 §4). Verification and
documentation are not deferred until the end.

## Decision traceability

| Decision | Source |
| --- | --- |
| Supported K3s, Cilium, and Argo bootstrap | [Research supported k3s, Cilium, and Argo CD bootstrap constraints](https://github.com/justin-hayes/alexandria-infra/issues/45) |
| Tailscale and certificate options | [Research Tailscale-only Gateway API and certificate options](https://github.com/justin-hayes/alexandria-infra/issues/36) |
| Bootstrap and GitOps ownership | [Choose the bootstrap and GitOps ownership boundary](https://github.com/justin-hayes/alexandria-infra/issues/38) |
| Desired-state repository and reconciliation | [Choose the desired-state repository and reconciliation model](https://github.com/justin-hayes/alexandria-infra/issues/40) |
| Secret authority and recovery | [Choose the External Secrets root of trust and recovery model](https://github.com/justin-hayes/alexandria-infra/issues/41) |
| Cluster networking and Gateway | [Choose the cluster networking and Gateway architecture](https://github.com/justin-hayes/alexandria-infra/issues/44) |
| Tailnet exposure and public trust | [Choose the Tailscale exposure and certificate trust model](https://github.com/justin-hayes/alexandria-infra/issues/37); `EDGE-07` through `EDGE-09` replace its Route 53 choice with deSEC, a European provider that can limit a token to one RRset. deSEC hosts all of `justinhayes.me` because Hover cannot create the NS records to delegate `apps` |
| PostgreSQL placement and contract | [Choose PostgreSQL placement and its infrastructure contract](https://github.com/justin-hayes/alexandria-infra/issues/43), revised by [ADR 0004](../adr/0004-shared-postgresql-on-db01.md) |
| Lifecycle and readiness | [Define the platform lifecycle and readiness contract](https://github.com/justin-hayes/alexandria-infra/issues/46) |
| Argo CD access and Git authentication | [Choose Argo CD access and repository authentication](https://github.com/justin-hayes/alexandria-infra/issues/47) |
| Workload namespace and tenancy | [Define workload namespace and tenancy policy](https://github.com/justin-hayes/alexandria-infra/issues/48) |
| Mouseion artifact publication | [Choose Mouseion artifact visibility and registry authentication](https://github.com/justin-hayes/alexandria-infra/issues/49) |
| Cluster edge, socket load balancing, Argo CD configuration, readiness command, dictionary image, and catalog contents | [ADR 0008](../adr/0008-cilium-gateway-and-readiness-command.md), which revises the decisions above where they differ |
| Specification and handoff shape | [Define the implementation specification and handoff](https://github.com/justin-hayes/alexandria-infra/issues/50) |

No bulk ADR conversion is required. A later ADR is appropriate only when
implementation exposes a new hard-to-reverse, surprising tradeoff not already
settled by this specification and its linked decisions.
