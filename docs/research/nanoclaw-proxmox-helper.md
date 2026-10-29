# Research: what the NanoClaw Proxmox helper does, and whether a Standalone VM can replace it

Ticket: wayfinding research #77 "Audit the NanoClaw Proxmox helper" (parent map #76; blocks #80).
Scope: host mutations on the PVE node, LXC configuration, in-container install, the `update` command, and whether the same steps reproduce cleanly on a Tofu-cloned Debian 13 Standalone VM (Ansible base, then `nanoclaw.sh`).

Method: read-only. No script was executed. Sources were read at the pinned revisions below.

## Sources and pins

| Source | Revision | Used for |
|---|---|---|
| `glifocat/nanoclaw-proxmox`, tag `nanoclaw-helper-v2.2` | commit `d1343faae4e8946eccc6394c0b5225bfbb1673da` | `ct/nanoclaw.sh`, `install/nanoclaw-install.sh`, `json/nanoclaw.json` |
| `community-scripts/core` (the engine the helper loads) | commit `6f9088594d1541019858da37b864e610c568daf2` (2026-09-25) | pinned in `ct/nanoclaw.sh` as `COMMUNITY_SCRIPTS_CORE_URL` |
| `nanocoai/nanoclaw` | latest GitHub release `v2026.10.0` (the helper's default target; `v2026.10.1-rc.*` are pre-releases) | upstream install, update controller, Docker usage, diagnostics |
| `docs.nanoclaw.dev` | index `/llms.txt`; pages Installation, Hardening, Security model, Upgrading | upstream requirements and the helper's documented behaviour |
| `pve.proxmox.com/wiki/Linux_Container` | current wiki | unprivileged containers, nesting, AppArmor, cgroup and FUSE notes |
| This repo | `origin/main` at `3832dd6` | `ansible/playbooks/site.yml`, `tofu/variables.tf`, `docs/adr/0001-*` |

Line references below are to the files at those revisions. Engine references use function names as well as paths, because the engine is split across many files.

## Answer in brief

- **What the helper is.** A bash wrapper on the PVE host. It sources the community-scripts engine (pinned), creates an unprivileged Debian 13 LXC with `nesting=1` and `keyctl=1`, and runs `install/nanoclaw-install.sh` inside it. That script installs Node 22, Docker (from Docker's own apt repo), a `nanoclaw` account in the `docker` group, and a release checkout at `/home/nanoclaw/nanoclaw`. It then runs `pnpm install` and `pnpm run build`. It hands the interactive setup to NanoClaw's own `nanoclaw.sh` wizard. It does not run the wizard unattended.
- **Host footprint.** Small by default. The helper can run a full `apt-get upgrade` on the PVE host, but only after an interactive "1" at a prompt. It downloads a Debian 13 CT template with `pveam`, and writes `/etc/pve/lxc/<CTID>.conf`. Telemetry is on by default and posts to community-scripts.
- **`update`.** A container-side `/usr/bin/update` that fetches the engine's update helper and the helper's pinned `ct/nanoclaw.sh`, then calls NanoClaw's own staged updater (`scripts/update-nanoclaw.ts`). It refuses to run over a pending transaction, and it stops on breaking-change requirements.
- **Reproducible on a Standalone VM?** Yes for the install and the update mechanics. Every in-container step has a direct equivalent that Ansible or a plain shell runbook can perform. What does not carry over is the engine glue: the `update` entrypoint, the telemetry, and the LXC-specific root-login setup (which should not be carried over). See section 6.
- **What the VM gains.** No nesting or keyctl (both widen the LXC's exposed surface), no unprivileged-LXC Docker quirks, a normal kernel for Docker, and the existing Standalone baseline (ufw default-deny, unattended-upgrades) applied for free. No PVE host upgrades or template downloads, and no community telemetry.
- **What the VM loses.** The `update` command and its staging of the release, the helper's cheap 2 vCPU / 8 GiB / 40 GiB footprint (the Tofu Standalone default is 4 vCPU / 8 GiB / 60 GiB), and `pct enter` (SSH from the LAN replaces it).

## 1. PVE host: what the helper mutates

Step order follows `ct/nanoclaw.sh` and the engine.

| # | Step | Mechanism | When it runs | Persistent? |
|---|---|---|---|---|
| H1 | Load the engine | `_cs_boot`: sources local `../../core/core/build.func` if present, else `curl`s `build.func` from the pinned core commit. The engine then prefetches ~30 `.func` files in parallel into `/dev/shm` or `/tmp` (`core/build.func`, `_cs_prefetch_engine`). | Every run | No. Swept after 60 min. |
| H2 | Host version gate | Engine preflight. Upstream docs state the helper supports PVE 8.0–8.9 and 9.0–9.2 and refuses other versions. | Every run | No |
| H3 | Optional host LXC-stack upgrade | `offer_lxc_stack_upgrade_and_maybe_retry` (`pve/backend.func:2241`) runs only when `pve-container` or `lxc-pve` has a newer candidate. Option `1` runs `apt_update_safe` then **`apt-get upgrade -y` for every host package**. Suppressed by `DISABLE_UPDATE=yes` or `PHS_SILENT=1`. The default answer is "ignore" (`*) return 2`). | Pre-create (`backend.func:2911`), and again on the retry paths (`:3084`, `:3120`) | Yes, if accepted. This is a normal host upgrade. |
| H4 | Template catalog refresh | `pveam update` (`core/core.func:636-642`; `pve/backend.func:2715`) | When the template is not already local | Yes: catalog cache |
| H5 | Template download | `pveam download <TEMPLATE_STORAGE> <debian-13 standard template>` (`pve/backend.func:2481`, `:2886`, retried up to 3 times). Target storage is the user's choice, defaulting to `local` per the engine's storage picker. | When no matching template is local | Yes: a tarball in template storage, reused by later CTs |
| H6 | Storage checks | `pvesm status`, free-space and health checks (`pve/backend.func:2013-2106`) | Every run | No. Read-only except for warnings. |
| H7 | Create the CT | `pct create` with `-unprivileged 1 -features nesting=1,keyctl=1` (see section 2) | Every run | Yes: `/etc/pve/lxc/<CTID>.conf` |
| H8 | Host settings file, if the user saves defaults | Advanced/defaults flow can write `/usr/local/community-scripts/default.vars` and the `diagnostics` file on the host (`ui/defaults.func`, `ui/menu.func:98`) | Only if the user saves defaults in the menu | Yes |
| H9 | Telemetry | `DIAGNOSTICS="yes"` is set in `variables()` (`ui/build-ui.func`). Events POST to `telemetry.community-scripts.org` (`api/telemetry.func:47`). Opt-out is the Diagnostics menu, or the `diagnostics` file read at `api/telemetry.func:251`. | Every run | Yes: the setting persists in the file above |
| H10 | Build logs | `BUILD_LOG=/tmp/create-lxc-<sid>.log` and `combined_log=/tmp/install-<sid>-combined.log` (`ui/build-ui.func`) | Every run | No: `/tmp`, cleared on reboot |

Not done by the helper, verified by reading: no changes to host `sysctl`, `modules`, AppArmor, or `apt` sources. The `sysctl.d` lines in the engine are advisory text only (`ui/build-ui.func:203-208`, `host/preflight.func:114`). No GPU or USB passthrough is configured, because `var_gpu` is not set and USB passthrough is for privileged CTs only (`pve/backend.func`, `configure_usb_passthrough`).

## 2. LXC configuration

From `ct/nanoclaw.sh` defaults, `json/nanoclaw.json`, and `pve/backend.func`:

| Setting | Value | Source |
|---|---|---|
| OS | Debian 13 | `var_os`, `var_version` |
| Unprivileged | `1` (`-unprivileged 1`) | `var_unprivileged`; `pve/backend.func:378` |
| Nesting | `1` (`features nesting=1`) | `var_nesting`; `backend.func:236-238` |
| keyctl | `1`, added whenever `CT_TYPE=1` | `backend.func:240-243` ("needed for Docker" in the engine's comment) |
| Cores / RAM / disk | 2 / 8192 MiB / 40 GiB | `ct/nanoclaw.sh`, `json/nanoclaw.json` |
| FUSE, mknod, TUN | off by default | `ui/defaults.func:345-352`; the helper does not enable them |
| GPU / USB passthrough | off | `var_gpu` not set; USB only for privileged CTs |
| Root login | `passwd -d root`, and the console getty autologins root (`lxc/install.func` `customize`, ~lines 1639-1700) when no password is set. `PermitRootLogin yes` is written to sshd only if `SSH_ROOT=yes` (`lxc/install.func:1580-1611`). The helper does not set `SSH_ROOT`. | Engine defaults |
| Network | `vmbr0`, DHCP by default | `build_container`, `pve/backend.func:175-200` |

Meaning of the features, from the Proxmox wiki: an unprivileged CT maps container root to an unprivileged host UID through user namespaces. `nesting` "exposes procfs and sysfs to allow nested containers". AppArmor and seccomp apply to the CT unless `lxc.apparmor.profile = unconfined` is set (not set here). The wiki recommends against FUSE in CTs because of freezer issues. cgroup v1 is gone on PVE 9.

## 3. In-container install (`install/nanoclaw-install.sh`)

In order:

1. `update_os` (`lxc/install.func:1352`): `apt update` then `apt upgrade -y`. It also removes the Python `EXTERNALLY-MANAGED` marker. This is a full upgrade of the CT.
2. `apt install -y build-essential python3 git dbus-user-session libpam-systemd systemd-container` (install lines 16-24). `systemd-container` provides `machinectl`, which the helper's printed resume command uses.
3. `setup_nodejs` with `NODE_VERSION=22`, `NODE_MODULE=corepack` (line 26; `lib/runtime.func:1262`). Node 22 is needed because the upstream host requires 22+.
4. `setup_docker` (line 30; `lib/runtime.func:220-400`). Default `USE_DOCKER_REPO=true`. Adds Docker's apt repo (`download.docker.com`) and installs `docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin`, `docker-compose-plugin`. Writes `/etc/docker/daemon.json` with `log-driver: journald`. Enables the daemon. Portainer only if `DOCKER_PORTAINER=true`, which the helper does not set.
5. Create the account: `useradd --create-home --shell /bin/bash nanoclaw`, `usermod -aG docker nanoclaw`, `loginctl enable-linger nanoclaw` (lines 35-39).
6. Fetch the checkout (lines 56 and 65-73). Default path: `fetch_and_deploy_gh_release nanoclaw nanocoai/nanoclaw tarball latest /home/nanoclaw/nanoclaw` (`lib/forge.func:2174`), which unpacks the release tarball and writes `~/.nanoclaw` (the version). Then `git init -b main`, add remote `upstream`, fetch the tag, `git reset -q <tag>`, and `git checkout -- .`. Git identity is set to `NanoClaw <nanoclaw@localhost>`. Ownership goes to `nanoclaw`.
   - `var_nanoclaw_ref=main` instead clones upstream `main` (lines 41-53).
7. `runuser -u nanoclaw -- pnpm install --frozen-lockfile` (line 80), then `pnpm run build` (line 84).
8. `motd_ssh`, `customize`, `cleanup_lxc` (lines 87-89). These are the root autologin, the `/root/.bashrc` and `.bash_profile` tweaks, the MOTD, and `pkg_clean`. None of them is NanoClaw-specific.

Not run by the helper: the upstream wizard. The helper prints the command to start it (`pct exec <CTID> -- machinectl shell nanoclaw@ ... nanoclaw.sh`), or runs it if the user answers `y` at an interactive prompt. The wizard then handles sign-in, OneCLI, the agent image, the service, and channel pairing, as documented in `docs.nanoclaw.dev/installation`.

## 4. The `update` command

Container side:

- `write_update_entrypoint` (`core/core.func`, ~lines 239-297) writes `/usr/bin/update`. The file bakes in `COMMUNITY_SCRIPTS_URL` (the helper tag), `COMMUNITY_SCRIPTS_CORE_URL` (the core commit), and the slug `nanoclaw`.
- `/usr/bin/update` fetches the engine's `misc/update.sh` from the pinned core commit and runs it with `bash -c`. The fallback is a direct pull of `ct/nanoclaw.sh` from the helper tag.
- `misc/update.sh` asks `community-scripts.org/api/update-info?slug=nanoclaw` whether the app is still updatable. It fails open if the website is down. It then pulls and runs the helper's `ct/nanoclaw.sh` update path.

Helper's `update_script` (in `ct/nanoclaw.sh`):

1. Locate the checkout: `/home/nanoclaw/nanoclaw`, falling back to `/opt/nanoclaw` for helper v2.1 and earlier.
2. Refuse if a transaction under `<parent>/.nanoclaw-updates/*/*/state.json` is in a phase other than `complete`, `rolled-back`, or `abandoned`.
3. Release path (default): `check_for_gh_release` against `nanocoai/nanoclaw`. Fetch the new tag into `upstream`, then `nanoclaw_record_payloads`, then `nanoclaw_apply_update`, then write `~/.nanoclaw`.
4. `main` path (`~/.nanoclaw-ref == main`): fetch `upstream/main`. If it is already an ancestor of HEAD, stop with "no update available". Otherwise run the same record and apply steps.
5. `nanoclaw_record_payloads`: **if the working tree is dirty, it runs `git add --all` and commits the result as `chore: record installed NanoClaw payloads`**. If the upgrade marker matched HEAD, it re-stamps the marker. This is the helper's way of satisfying the upstream "clean tree" rule.
6. `nanoclaw_apply_update` runs NanoClaw's transaction through `pnpm exec tsx scripts/update-nanoclaw.ts`:
   - `prepare --upstream-ref <ref> --strategy merge`
   - If the staged result has `requirements`, it runs `abandon`, prints the breaking-change items, and stops. The running install is unchanged.
   - `validate`. On failure it runs `abandon`.
   - `cutover`, `finish`, `cleanup`.

Upstream docs confirm the transaction model: the controller stages in a separate worktree, builds and tests there, and cuts over only after validation. Upstream says a raw `git pull` is refused at boot (`upgrade-state` tripwire). See `docs.nanoclaw.dev/operate/upgrading`.

## 5. Upstream facts that bear on this

- **Docker is mandatory and has no Docker-free mode** (install comment, `install/nanoclaw-install.sh:28-29`; upstream `installation.md`). Agents and the OneCLI gateway run in containers.
- **Agent containers get no privileges beyond normal Docker.** `src/drivers/docker-driver.ts` applies `--cap-drop=ALL`, `--security-opt no-new-privileges`, `--init`, `--pids-limit 2048`, and `--user uid:gid`. Spawn creates the agent on a bridge network, or on `--internal` for egress lockdown, and adds `--add-host host.docker.internal:host-gateway` on Linux. No `--privileged`, no Docker socket in the agent.
- **Setup's Docker install path differs from the helper's.** The upstream Linux installer (`setup/install-docker.sh`) runs `curl -fsSL https://get.docker.com | /bin/sh`. The helper uses Docker's apt repo through the engine. Both give Docker CE. The versions differ, and the helper's is pinned by the Docker repo, not by NanoClaw.
- **Upstream runs PostHog diagnostics by default.** `setup/lib/diagnostics.sh` sends `ph_event` calls to `us.i.posthog.com`, and `nanoclaw.sh` emits them too. Opt-out is `NANOCLAW_NO_DIAGNOSTICS=1`. The helper does not set it (grep of `ct/` and `install/` finds nothing). So a helper install sends upstream events as well as community-scripts telemetry.
- **Root:** `nanoclaw.sh` warns and offers to continue as root, and recommends a regular user (lines 284-302). The helper's `nanoclaw` account avoids that warning.
- **Upstream Linux services:** a systemd user unit, `Restart=always`, plus `loginctl enable-linger` (`docs installation`). Helper and VM both satisfy this.
- **Forks:** `docs.nanoclaw.dev/operate/upgrading` says the controller refuses to start on a dirty tree or a detached HEAD, and that heavily customized forks should use `/migrate-nanoclaw` rather than a merge. Relevant to the customization model in ticket #78.

## 6. Can the steps be reproduced on a Tofu-cloned Standalone VM?

Yes. Mapping:

| LXC path | Standalone VM equivalent | Notes |
|---|---|---|
| H1-H10 (PVE host work) | Not needed. Tofu clones Template 9000 (`tofu/modules/vm`, `clone { full = true }`). | No PVE host upgrade, template download, or host config. |
| `pct create` with nesting, keyctl, unprivileged | `proxmox_virtual_environment_vm` (existing module) | No nesting or keyctl needed. |
| `update_os` (full `apt upgrade`) | Ansible base already runs `apt update` and unattended-upgrades. Add a one-time full upgrade, or accept the base's cadence. | Baseline in `ansible/playbooks/site.yml` lines 1-45. |
| Packages: build-essential, python3, git, dbus-user-session, libpam-systemd | Ansible `apt` task | `systemd-container` is only for the helper's `machinectl` path. Not needed on a VM. |
| Node 22 via `setup_nodejs` | Ansible task: NodeSource or `nodeenv`, as upstream docs describe. `corepack` enable. | Upstream docs list both methods. |
| Docker via `setup_docker` (docker-ce repo) | Either Debian `docker.io` (the existing `ci01` precedent, `site.yml` ~lines 190-300) or Docker's apt repo (the helper's choice). | Decision for the plan. Debian's package keeps one apt source. Docker's repo matches the helper. |
| `nanoclaw` account, `docker` group, linger | Ansible `user` plus `loginctl enable-linger` | Same root-equivalence as the helper; see section 7. |
| Release checkout (tarball, then `git reset`) | `git clone --branch <tag>` into `/home/nanoclaw/nanoclaw`. For a fork, clone the fork. | Helper's tarball step only exists to avoid a full clone. The end state is the same tag. |
| `pnpm install --frozen-lockfile`, `pnpm run build` | Same, as the `nanoclaw` user | |
| Wizard (`bash nanoclaw.sh`) | Same, run interactively as `nanoclaw` | Not automatable end to end. Upstream `NANOCLAW_SKIP` and env vars cover scripting, but the one-liner is interactive. |
| `customize` (root passwordless, autologin, `PermitRootLogin yes`) | **Do not reproduce.** | LXC console workaround. A VM should use cloud-init SSH keys and the existing ufw base. |
| `motd_ssh`, `cleanup_lxc` | Not needed | Cosmetic |
| `update` entrypoint and the helper's `update_script` | Replace with a documented runbook or small script, as the `nanoclaw` user: `git status` must be clean, then `pnpm exec tsx scripts/update-nanoclaw.ts prepare --upstream-ref <tag> --strategy merge`, `validate`, `cutover`, `finish`, `cleanup`. Or use `/update-nanoclaw` from a coding agent. | This is the only part that needs design work. See section 7. |
| Telemetry | Set `NANOCLAW_NO_DIAGNOSTICS=1` in the service environment if the plan wants upstream PostHog off. The community-scripts telemetry does not apply. | Decision for the plan |

Gaps that do not reproduce cleanly: (a) the helper's `update` pulls its own pinned script and checks a website; a VM needs an equivalent that it owns; (b) `nanoclaw_record_payloads` auto-commits a dirty tree, which hides local changes. On a fork that is the wrong default. The VM runbook should refuse to run on a dirty tree, as upstream does, and leave commits to the operator.

## 7. Gains and losses against the LXC path

Gains from the VM:

- **Isolation of the root-equivalent Docker daemon.** Docker group membership is root-equivalent (the helper says so, `install:33-34`). In an LXC that is root-equivalent only inside the CT, and the CT's user namespace limits the host impact. A VM is a separate kernel. This matches the reasoning in `docs/adr/0001-ci-runner-on-standalone-vm.md`.
- **No nesting, no keyctl, no AppArmor exceptions.** The LXC path exposes procfs and sysfs to nested containers (`nesting=1`) and needs `keyctl=1`. The VM path needs neither.
- **Normal Docker kernel behaviour.** See section 8.
- **Baseline and lifecycle.** ufw default-deny, unattended-upgrades, cloud-init SSH, Tofu rebuilds, and the existing inventory and Ansible roles all apply without new code.
- **No host coupling.** No PVE host `apt upgrade`, no template cache, no community-scripts engine fetched at install time.
- **No community telemetry.** The helper's default telemetry does not apply.

Losses from the VM:

- **The `update` command.** The VM needs a runbook or script (section 6). This is the main cost.
- **Footprint.** A VM reserves its RAM. The Standalone default is 8192 MiB and 60 GiB, against the helper's 8192 MiB and 40 GiB. Upstream requires 4 GB+ and warns below 3,700 MB. Reducing the Standalone size is possible, but the VM will not be thinner than a CT.
- **`pct enter`.** Replaced by SSH from the LAN, which the ufw baseline already allows.
- **Helper's one-command install.** Replaced by an Ansible role plus the wizard.

## 8. Docker-in-unprivileged-LXC caveats

What the sources say:

- The helper's own notes: nesting and keyctl "so Docker can run inside the container" (`json/nanoclaw.json`); the docker group is "root-equivalent inside the LXC" (same file, and `install:33-34`).
- The engine: `keyctl=1` is "needed for Docker" (`pve/backend.func:240`).
- The Proxmox wiki: unprivileged CTs rely on user namespaces, and `nesting` exposes procfs and sysfs. Privileged CTs are documented as unsafe. The wiki recommends against FUSE in CTs. An AppArmor escape hatch (`lxc.apparmor.profile = unconfined`) exists but is "not recommended" (section "AppArmor").

Caveats this research did **not** verify on hardware, and that should be tested on the target host before relying on the LXC path:

- Docker's overlay storage driver inside a nested unprivileged user namespace.
- Bridge creation and iptables/nftables NAT inside the CT's network namespace, which the NanoClaw spawn path needs (`--network bridge`, `host-gateway`, and the `--internal` egress network from `src/egress-lockdown.ts`).
- Interaction between the CT's AppArmor profile and Docker's `docker-default` profile.
- Whether `pct` and the CT's `cgroup2` delegation behave on PVE 9.x.

The VM path does not carry these risks in the same form. Docker runs on a normal kernel with its usual defaults, the same way `ci01` already runs it.

## 9. Recommendation for the map

- Plan for the **Standalone VM** path, not the helper. Keep the helper as a reference for steps and for the upstream-supported install sequence.
- Do not use the helper's `update` for a customized fork. Its `nanoclaw_record_payloads` auto-commits and its clone expects upstream. Use the upstream controller with a clean tree, or `/migrate-nanoclaw` for heavy drift.
- Decide explicitly on: Docker source (Debian `docker.io` for consistency with `ci01`, or Docker's repo to match the helper), `NANOCLAW_NO_DIAGNOSTICS`, and the RAM and disk size.

## Open items and limits

- Not verified: that the helper's LXC path works end to end on PVE 9.x; that the VM path works end to end (this is a plan, not a deployment); the Docker-in-LXC items in section 8.
- Not read: the engine's `check_for_release` GitHub branch in full (only its entry point), `misc/update.sh` line by line (only its website and fetch behaviour), and the upstream `container/pull.sh` registry login path (relevant to the hardened image, not to the helper's steps).
- Not checked: the SSH-root default for the helper's CT (`SSH_ROOT` default) — the helper doesn't set it, and this research does not state the engine default.
