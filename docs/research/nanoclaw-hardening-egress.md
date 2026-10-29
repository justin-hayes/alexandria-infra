# Research: NanoClaw hardening controls, egress, and host requirements

Ticket: wayfinding research #79 "Research NanoClaw hardening and egress" (parent map #76; blocks #82).
Question: what hardening controls does NanoClaw offer, and what do they require from the host?
Scope: Claude provider, CLI and Telegram (polling) channels, Docker runtime.

Sources, cited inline:

- **Docs**: `https://docs.nanoclaw.dev/<page>.md` (index `llms.txt`). Pages used: `operate/hardening`, `operate/credentials`, `operate/gateways`, `guides/echo-hardened-runtime`, `concepts/security`, `concepts/container-lifecycle`, `channels/telegram`, `reference/container-config`.
- **Source**: `github.com/nanocoai/nanoclaw` at commit `acc2b1c` (shallow clone, read-only, not executed). Paths are repo-relative.

Where the docs and source disagree or the docs are silent, the source is taken as authoritative and the difference is marked.

---

## 1. Summary

- NanoClaw's isolation is one Docker container per active session, with no micro-VM option. The always-on flags (`--cap-drop=ALL`, `no-new-privileges`, `--init`, `--shm-size=1g`, PID cap 2048) need no host work (`src/drivers/docker-driver.ts:817-837`).
- **Egress lockdown is off by default.** With `NANOCLAW_EGRESS_LOCKDOWN=true`, agents join a Docker `--internal` network and the credential gateway is the only reachable hop. It fails closed (`src/egress-lockdown.ts`). It does **not** by itself restrict which internet destinations the gateway will forward to. For Iron Proxy, that is an explicit host allowlist. For OneCLI, the source here does not show one (see §4).
- Mount allowlist, sender policies, and the command gate are host-side and deny-by-default. They need only a file under `~/.config/nanoclaw/`, and a DB setting per messaging group.
- Credentials: OneCLI (default) or Iron Proxy. Both keep raw keys out of the container. Iron Proxy is a larger deployment (front proxy, Iron, Iron Control, Postgres, managed image build) with an explicit host allowlist and per-request approval.
- The Echo hardened image is a free, opt-in, digest-pinned image pulled from a gated registry. Signing in creates a NanoClaw account and a registry credential. It does not carry any agent credential. Building locally needs no account.
- **Host firewalling is needed beyond NanoClaw.** Docker `--internal` blocks routing to the internet, but the source does not show it blocking the agent container from reaching host-bound TCP services. See §8. This is an inference and needs a test on the target host.

---

## 2. Egress lockdown: how it is enforced

**Docs** (`operate/hardening`, "Lock down network egress"):
- `NANOCLAW_EGRESS_LOCKDOWN=true` puts agent containers on an `--internal` network (default `nanoclaw-egress`, override `NANOCLAW_EGRESS_NETWORK`). Internal networks have no internet route.
- The gateway container is attached to that network with an alias. OneCLI: container `onecli` (override `ONECLI_GATEWAY_CONTAINER`), alias `host.docker.internal`. Iron Proxy: alias `iron-proxy`.
- Lockdown fails fast with `EgressLockdownError` rather than spawning with open egress.

**Source** confirms the mechanism:
- `src/config.ts:110-112`: `EGRESS_LOCKDOWN` and `EGRESS_NETWORK` (default `nanoclaw-egress`) from process env, then `.env`.
- `src/egress-lockdown.ts`:
  - It checks that the network is `--internal`. If it exists and is not internal, it throws. If it is missing, it creates it with `network create --internal`.
  - It attaches the gateway with `network connect --alias <endpoint>`, where the endpoint comes from the gateway provider.
  - It throws `EgressLockdownError` when the network cannot be inspected or created, or the gateway is not attached.
- `src/drivers/index.ts:73-87`: when lockdown is on, the container gets `--network nanoclaw-egress`. Otherwise it gets `--add-host=<endpoint>:host-gateway` on Linux.
- `src/drivers/index.ts` (`reconcileNetworkAccess`): an adopted container that was started on the wrong network is restarted.
- The host sweep re-heals the gateway attachment each cycle (`src/host-sweep.queue.test.ts`, `singleton:egress-reheal` in `src/reconcile.ts`).
- **OneCLI provider** (`.claude/skills/add-onecli/payload/src/gateway-providers/onecli.ts:39, 324-325`): `endpoint: 'host.docker.internal'`, `target: { kind: 'runtime', identity: gatewayContainer }`, default container name `onecli`. Agent `HTTPS_PROXY` is `http://host.docker.internal:15001` (`onecli.test.ts:246`).

**Doc vs source, minor:** `egress-lockdown.ts` header comment says `host.docker.internal`, and the code uses the provider's `endpoint`. For OneCLI these are the same string, so no practical gap.

**Stale doc:** `docs/ollama.md` (in the repo, referenced by `.claude/skills/add-ollama-provider/SKILL.md:97`) describes a per-group `blockedHosts` field in `container.json` that adds `--add-host <domain>:0.0.0.0`. No `blockedHosts` symbol exists in `src/` or `container/agent-runner/src/` at this commit. Do not plan around it.

**Egress for the agent when lockdown is OFF** (default): the container runs on the normal bridge with `--add-host=host.docker.internal:host-gateway` (`src/drivers/docker-driver.ts:736`). It has direct internet access. `HTTPS_PROXY` is set, but only proxy-aware clients are credential-injected (`docs: operate/credentials`, "How the vault works").

---

## 3. Mount allowlist

Source: `src/modules/mount-security/index.ts`; docs `operate/hardening`, "Gate additional mounts".

- Per-group `additional_mounts` are denied unless `~/.config/nanoclaw/mount-allowlist.json` exists (`index.ts:131`). The file lives outside the project so the agent cannot edit it.
- Format: `allowedRoots` (`path`, `allowReadWrite`, `description`) and `blockedPatterns`.
- Validation order (docs, verified in source):
  1. Container path must be relative, non-empty, no `..` or `:`. Mounts land at `/workspace/extra/`.
  2. Host path is tilde-expanded, symlink-resolved, must exist.
  3. Real path must not match a blocked pattern. Built-in defaults always apply (`index.ts:55-75`): `.ssh`, `.gnupg`, `.gpg`, `.aws`, `.azure`, `.gcloud`, `.kube`, `.docker`, `.config/nanoclaw`, `.local/bin`, `credentials`, `.env`, `.netrc`, `id_rsa`, `id_ed25519`, and similar.
  4. Real path must sit under an `allowedRoots` entry.
  5. Read-only unless both the request asks for read-write and the root has `allowReadWrite: true`.
- The allowlist is re-read on file mtime change, so edits take effect on the next spawn.
- Mount edits are operator-only: `ncl groups config add-mount` / `remove-mount` run only from the host socket.
- The fixed mount table (`docs/concepts/container-lifecycle`) has no host home, no `.ssh`, no Docker socket. The per-session `/workspace` and group `/workspace/agent` are read-write.

**Gaps to watch:**
- `/var/run/docker.sock` is **not** in the default blocked list. It is protected only if no `allowedRoots` entry covers it. Never add a root that covers `/var/run`.
- Every session of an agent group shares the group folder read-write (`concepts/security`). The group is the real blast-radius unit.

---

## 4. Sender policies

Docs `operate/hardening`, "Restrict who can talk to your agents"; source `src/router.ts`, `src/db/messaging-groups.ts`, `src/cli/resources/messaging-groups.ts`, `src/cli/resources/dropped-messages.ts`.

Per messaging group, `unknown_sender_policy`:

| Policy | Behavior |
|---|---|
| `strict` | Silent drop, logged to dropped messages. |
| `request_approval` | Drop, plus Allow/Deny card DM'd to owner or admin. |
| `decline_notify` | DM polite decline, FYI to owner/admin, 24h dedup. Group chats behave as `strict`. |
| `public` | No access check. |

- Auto-created chats take the adapter's declared policy. Undeclared adapters default to `request_approval`. For Telegram, the policy is whatever `chat-sdk-bridge` declares. The Telegram doc does not state it. **Verify on the install** with `ncl messaging-groups`.
- Set explicitly with `ncl messaging-groups update --id <mg-id> --unknown-sender-policy strict`.
- Per-wiring `sender_scope known` requires explicit membership even in a `public` group. Messages from refused senders are not accumulated as context (`concepts/security`).
- Requires a reachable owner or admin DM. On a fresh install with no owner, approval requests are skipped and logged.
- **Telegram pairing** (`channels/telegram`): the bot does not bind to a user. Pairing sends a one-time 6-digit code from the chat. Codes are stored in `data/telegram-pairings.json` and do not expire. One wrong guess invalidates the code. The first paired user is promoted to owner if none exists. **Pairing needs the service running and polling.** Pairing is a required first step, so a long-lived unpaired bot is a gap to close.

---

## 5. Command gate

Source: `src/command-gate.ts`; `.claude/skills/add-*` and `container/agent-runner` take the lists from `src/provider-contracts/claude.ts:67-80`.

- **Filtered** (dropped silently, never reach the agent): `/start`, `/help`, `/login`, `/logout`, `/doctor`, `/checkup`, `/config`, `/settings`, `/remote-control`, `/rc`.
- **Admin** (owner or admin role in `user_roles`, otherwise "Permission denied"): `/compact`, `/context`, `/cost`, `/usage`, `/stats`, `/files`, `/reset`, `/new` come from the Claude provider contract (`src/provider-contracts/claude.ts:67-80`). `/clear` and `/upload-trace` are fixed in the host list `RUNNER_ADMIN`/`src/command-gate.ts:21-22`, which the runner also uses (`container/agent-runner/src/formatter.ts:50`).
- Matching is the same whether typed as `/cmd` or `/cmd@botname` (Telegram group form).

The command list is per provider (`commands` in the provider host contract), so a different provider can have a different list.

---

## 6. Container resource limits

Source: `src/config.ts:17`, `src/container-runner.ts:1494-1496`, `src/drivers/docker-driver.ts:817-837`.

| Setting | Default | Effect |
|---|---|---|
| `CONTAINER_CPU_LIMIT` | unset | `--cpus` when set. Unbounded otherwise. |
| `CONTAINER_MEMORY_LIMIT` | unset | `--memory` when set (docker size string, e.g. `8g`). Unbounded otherwise. On a swapless host, a runaway is OOM-killed. With swap, it can spill past the limit (docs). |
| `CONTAINER_PIDS_LIMIT` | `2048` | `--pids-limit`. Set to `0` or non-numeric to drop. |
| `--shm-size=1g` | fixed | Always set. |

- **No container-count or concurrency cap** env var exists in the source. `CONTAINER_TIMEOUT`, `IDLE_TIMEOUT`, `CONTAINER_MAX_OUTPUT_SIZE`, and `MAX_CONCURRENT_CONTAINERS` were removed (docs). Runaway control is the host sweep (`src/host-sweep.ts`): a container with a stale heartbeat is killed after `max(30 min, declared Bash timeout)` (`NANOCLAW_ABSOLUTE_CEILING_MS`) or `max(60 s, Bash timeout)` after a claim (`NANOCLAW_CLAIM_STUCK_MS`). Kill is `docker stop -t 1`.
- **Host-level need:** CPU and memory are unbounded by default. If the host runs other services, set the two env vars, or enforce limits at the cgroup or VM level.

---

## 7. Credential gateway: OneCLI vs Iron Proxy

### Shared invariant
Agent containers never hold raw keys. The gateway injects credentials into HTTPS requests in flight. A missing or unreachable gateway aborts the spawn (`concepts/container-lifecycle`, "Spawn"). Credentials are stubbed with the placeholder `onecli-managed` where a tool insists on a local file (`operate/credentials`).

### OneCLI (default)
- Standard setup installs it without asking. Runs as a Docker Compose stack plus `onecli` CLI. Pinned in `.claude/skills/add-onecli/versions.json`. The gateway's `/v1/health` is probed; setup never auto-upgrades (`operate/credentials`).
- Reuse, local, or remote (`NANOCLAW_ONECLI_API_HOST`, `NANOCLAW_ONECLI_API_TOKEN`).
- Approval per request is configurable per secret. The gateway holds the connection open and NanoClaw DMs an admin a card. No eligible approver means auto-deny (`operate/credentials`).
- **Host requirements:** Docker, the OneCLI stack (its ports bound on the host), and the dashboard reachable only over tunnel or tailnet. Set `APP_URL` if OAuth connect is used from a remote browser.
- **Destination policy:** NanoClaw's source does not implement a destination allowlist for OneCLI. The gateway is dual-homed (default bridge for upstream, `nanoclaw-egress` for agents). With lockdown on, the agent reaches only the gateway, but whether the gateway forwards to arbitrary hosts is OneCLI's behavior and is **not verified here** (external docs at `onecli.sh/docs`).

### Iron Proxy (alternative)
- Chosen in Advanced setup or `/add-iron-proxy`. Setting `NANOCLAW_GATEWAY_PROVIDER=iron-proxy` only records the choice; the skill must be run (`operate/gateways`).
- **Allowlist is explicit:** `allowed_hosts` = model host + provider model domains + `NANOCLAW_IRON_PROXY_ALLOWED_HOSTS` file (default `<gatewayRoot>/shared/allowed-hosts.json`) (`.claude/skills/add-iron-proxy/payload/src/gateway-providers/iron-proxy.ts:219`). Anything else goes to a human approval card.
- Front proxy (`.claude/skills/add-iron-proxy/SKILL.md:52`): the only network-facing listener, authenticates session identities, inspects HTTP inside HTTPS, checks the allowlist, waits for approval, then forwards to Iron on `127.0.0.1:18080`. Fails closed.
- **Host requirements:** more components than OneCLI. Iron Proxy, Iron Control (console on `127.0.0.1:10257`), Postgres, and a managed front-proxy image built locally from `assets/managed-proxy.Dockerfile` (rust, golang, alpine). The official image targets `linux/amd64`; Apple Silicon needs emulation. Setup refuses plain HTTP except for a local model, and refuses non-443 ports and IP addresses.
- **Bind address:** `SKILL.md:190` says the front listener should bind `127.0.0.1` or the Docker bridge address, not `0.0.0.0`.
- Switching gateways means re-registering provider credentials; do not switch to get through an update (`operate/gateways`).
- Docs: `NANOCLAW_GATEWAY_READ_ONLY_HOSTS` (GET/HEAD auto-approved) and `NANOCLAW_GATEWAY_UNCREDENTIALED_READS` (off by default) relax approval (`src/gateway-read-policy.ts`).

### Comparison for this scope (CLI + Telegram + Claude)

| Concern | OneCLI | Iron Proxy |
|---|---|---|
| Raw key isolation | Yes | Yes |
| Destination allowlist | Not shown in NanoClaw source | Explicit file, default-deny to human |
| Per-request approval | Per secret | Default for non-allowlisted hosts |
| Host footprint | OneCLI stack | Iron + Control + Postgres + local image build |
| Maturity in docs | Default; more docs | Alternative; requires skill |

For a minimal, experimental install the OneCLI default is simpler. If the destination allowlist is a hard requirement, pick Iron Proxy, or verify OneCLI's forwarding behavior first.

---

## 8. Echo hardened image vs local build

Docs `guides/echo-hardened-runtime`, `operate/hardening` ("Hardened image option"), `concepts/container-lifecycle` ("The image"); source `container/pull.sh`, `agent-images.json`, `setup/registry-login.ts`, `setup/install-cred-helper.ts`, `setup/lib/registry-state.ts`.

**Image:**
- Pre-built, patched image; digest-pinned in `versions.json` / `agent-images.json` (`v2026.10.0` -> `797273591697.dkr.ecr.us-east-1.amazonaws.com/nanoclaw/agent@sha256:a46074...`). Pulled from an ECR registry in **us-east-1** (docs say "a single US region"; source confirms).
- Contents: Node 22, Bun, pnpm, git, curl, unzip, tini, Chromium, agent runner, Claude Code CLI. Claude provider only. Other providers build locally.
- `container/pull.sh` checks digest, architecture, and the `dev.nanoclaw.agent-runner-lock-sha256` label. A lockfile mismatch warns and retags (documented temporary allowance). A missing label fails unless `NANOCLAW_ALLOW_UNLABELED_IMAGE=true`.
- Provenance label `dev.nanoclaw.image-source`: `hardened` (pulled), `local` (built here), `derived` (per-group `install_packages` on top).
- Docs: "Echo rebuilds and patches on its own CVE cadence." This is vendor claim; NanoClaw CI verifies only shape and, if present, a cosign signature (no SBOM or attestation). `operate/hardening` and the guide both say it is one layer, not a guarantee.

**Sign-in (what it shares and gains):**
- Browser device-code flow via WorkOS (`setup/registry-login.ts:60-61`). Writes `~/.config/nanoclaw/account.json` (0600) and `registry-auth.json`. Also records an optional product-email opt-in and consent version (`registry-login.ts:1002-1060`).
- The account token **never reaches the registry**. A docker credential helper (`docker-credential-nanoclaw`) exchanges it for a short-lived pull password per pull (`setup/install-cred-helper.ts`).
- Registry broker default: `https://registry.nanoclaw.dev` (`setup/lib/registry-state.ts:389`).
- Shares with NanoClaw: verified email, fact and time of each image fetch. Docs say building locally "sends nothing" and is unauthenticated.
- Gains: the scanned, pinned base image; no 3-10 min local build; ~800 MB download; "perks" entitlements listed on the account, none paid.
- Does **not** carry any agent credential, OneCLI key, or Telegram token.

**Host requirements:**
- Docker login via the helper. Outbound to `api.workos.com`, `registry.nanoclaw.dev`, and the ECR host, at pull or sign-in time only. Not needed at runtime.
- Local build needs outbound to Docker Hub (`node:22-slim`), Debian apt, npm (pnpm, Claude Code, agent-browser), and `bun.sh` (`container/Dockerfile:80`). Setup-time only.

---

## 9. Minimum outbound destinations: Claude provider, CLI and Telegram (polling)

### Agent container (runtime)

Under lockdown, the container can reach only the gateway. The gateway needs to forward to the Claude API.

| Destination | Needed for | Source |
|---|---|---|
| `api.anthropic.com:443` (via gateway) | Claude model calls | `src/provider-contracts/claude.ts:59` (`modelEndpoints.api`), `modelDomains: ['anthropic.com']` |
| `*.anthropic.com:443` (via gateway) | Declared provider domain; Iron approves this wildcard automatically | `src/provider-contracts/registry.ts:175`, Iron `allowed_hosts` |

Things the source does not show, and which need a test on a real agent:
- Claude Code (`@anthropic-ai/claude-code` 2.1.296 pinned) may contact other endpoints by default (telemetry, feature flags, updater). `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` is not set anywhere in `src/` or `container/`. Under Iron, `*.anthropic.com` covers any Anthropic subdomains. Under OneCLI, unknown hosts depend on gateway forwarding (§7).
- The agent can `install_packages` (apt or npm) or call MCP servers after admin approval (`concepts/security`). Those need PyPI, npm, apt, or the tool's host. Under lockdown these are blocked unless the gateway forwards them. Budget them as "approval-gated, add per need."
- `agent-browser` (Chromium) browsing is outbound to whatever pages the agent visits. Not a minimum, and out of scope for a CLI-only agent.

### Host process (not the container)

| Destination | Needed for | Source |
|---|---|---|
| `api.telegram.org:443` | Telegram polling (`getUpdates`, `sendMessage`), `getMe` at setup | Polling adapter runs in the host process (`src/channels/chat-sdk-bridge.ts:892`); `.claude/skills/add-telegram/SKILL.md:138` |
| Docker daemon (local socket) | Container lifecycle, gateway attach | `src/egress-lockdown.ts` |
| Gateway endpoint (local, `host.docker.internal` / `onecli` container) | Vault API | `ONECLI_URL` in `.env` |
| `api.anthropic.com` on the host | **Not needed at runtime.** The host does not call the model API. Only `claude setup-token` at setup (OAuth, `claude.ai`, `console.anthropic.com`). | `operate/credentials` |

Telegram is polling, so no inbound port is needed. The docs confirm: "you don't need a public URL, webhook, or open port" (`channels/telegram`). The CLI channel uses a local Unix socket (`channels/cli`). No network egress.

### Summary of minimum set

- **Agent:** `api.anthropic.com:443` through the gateway, plus whatever Claude Code needs beyond that (to be measured).
- **Host:** `api.telegram.org:443`; Docker and the gateway locally.
- **Setup or pull only:** `api.workos.com`, `registry.nanoclaw.dev`, ECR us-east-1, Docker Hub, apt, npm, `bun.sh`, `claude.ai`, `github.com`.

---

## 10. Host-level firewalling beyond NanoClaw

NanoClaw enforces egress at the container network level. The following are not handled by NanoClaw and belong on the host.

1. **Agent to host services (inference, verify before relying on it).** Docker `--internal` blocks forwarding off the bridge. The source does not show it blocking traffic from the bridge to host addresses. Non-lockdown mode also maps `host.docker.internal` to the host gateway (`docker-driver.ts:736`). Add a host firewall rule (nftables or iptables `DOCKER-USER`/INPUT) that drops traffic from the `nanoclaw-egress` subnet to host addresses except the gateway port. Test by curling SSH, the Tailscale IP, and any host-bound port from inside an agent container.
   - Docker-published ports bypass `ufw` INPUT rules. Check every published port (`docker ps`) on the host.
2. **Host outbound.** NanoClaw does not restrict the host. Limit host egress to `api.telegram.org:443`, the setup-time hosts in §9, and whatever the OneCLI or Iron stack needs.
3. **Gateway dual-homing.** The gateway is attached to both the default bridge and `nanoclaw-egress`. Any gateway destination limit must come from the gateway, not from NanoClaw. For OneCLI, verify this on the target host with a test request to an unlisted host.
4. **Management plane.** Management is SSH over LAN or tailnet only (map standing scope). Host firewall should keep SSH off public interfaces. Iron Control and the OneCLI dashboard bind to localhost or the host's network, so use a tunnel or the tailnet (`operate/credentials`).
5. **Resource limits.** CPU and memory caps are unset by default (§6). Set `CONTAINER_CPU_LIMIT` and `CONTAINER_MEMORY_LIMIT`, or enforce at the VM or cgroup level.
6. **Docker socket.** Never mount `/var/run/docker.sock` into agents. Not blocked by the default pattern list (§3).
7. **Pairing window.** Telegram pairing codes do not expire (`channels/telegram`). Pair promptly after install, and set `unknown_sender_policy` to `strict` on groups that do not need approval.

---

## 11. Open items (not resolved here)

- Whether OneCLI forwards to arbitrary hosts (external OneCLI docs, not NanoClaw source).
- The actual outbound set of Claude Code 2.1.296 under the gateway (needs a live agent with a packet capture).
- Telegram's default `unknown_sender_policy` on auto-create (source in `chat-sdk-bridge.ts`, not traced here).
- Whether the `docs/ollama.md` `blockedHosts` feature was removed or never shipped (not present in `src/` or `container/`).
- Whether Docker `--internal` blocks host-address traffic on the target Linux host (test required; see §10.1).
