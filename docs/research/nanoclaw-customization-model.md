# Research: how a customized NanoClaw install changes and upgrades over time

Ticket: #78 "Research the NanoClaw customization and upgrade model" (child of wayfinder map #76; blocks #81).
Scope: how code-level skills (`/add-*`) change the checkout, how `/update-nanoclaw` and `/update-skills` treat a customized checkout, which state git tracks, whether the checkout can track a private fork remote, and how templates and `instructions.prepend.md` fit into version control.

Sources, in priority order:

- **Code:** `nanocoai/nanoclaw` `main` at commit `acc2b1c` (committed 2026-10-26), read from a shallow clone. Key files: `scripts/update-nanoclaw.ts`, `scripts/update/transaction.ts`, `scripts/update/channel.ts`, `scripts/update-skills.ts`, `scripts/skill-apply.ts`, `scripts/upgrade-state.ts`, `src/upgrade-state.ts`, `setup/lib/setup-commit.ts`, `src/templates/create-agent.ts`, `src/templates/restamp.ts`, `src/group-persona.ts`, `src/config.ts`, `.gitignore`, `.claude/skills/{update-nanoclaw,update-skills,add-telegram}/`, `templates/README.md`.
- **Docs:** `docs.nanoclaw.dev` pages `operate/upgrading`, `extend/overview`, `extend/writing-skills`, `templates/updating`, `templates/overview`, `installation` (fetched 2026-10-29), and in-repo `docs/skills-model.md`, `docs/upgrade-recovery.md`, `docs/BRANCH-FORK-MAINTENANCE.md`.

Where the docs and the code differ, the code wins and the difference is listed in section 7.

---

## TL;DR

1. **Skills are additive copies, never merges.** A channel skill copies its adapter from the `channels` registry branch and appends one import to a barrel. A provider skill copies from its own `payload/` folder on `main`. Setup then commits what it changed as a labeled local commit (`setup: apply <skill>`). The fork's git history is the only record of which skills are installed. There is no recipe file.
2. **`/update-nanoclaw` is a staged transaction and refuses a dirty tree.** It merges upstream into a separate stage worktree, refreshes installed skills there, builds and tests there, and only then resets the live branch. Failures roll back the code and a snapshot of `.env`, `data/`, `groups/`, `store/`, and the manual-service files. Local *commits* are fine: they are merged into the stage. Uncommitted changes block it.
3. **`/update-skills` standalone is not transactional.** It refuses a dirty tree, then rewrites skill-owned files in the live checkout. It does not commit, does not snapshot, and has no rollback. The result is an uncommitted diff, which then blocks the next `/update-nanoclaw`.
4. **Git tracks code, skills, and build inputs. It does not track agent state.** `groups/`, `data/`, `store/`, `.env`, `templates/*` (except its README), and `~/.config/nanoclaw/` are all outside git. The updater's snapshot is transient: it exists only from cutover until the next prune. A fresh clone is not a restorable instance without a separate backup of those paths.
5. **A private fork as `origin` works, with one trap.** The updater uses a remote named `upstream` for releases and adds one if it is missing. Registry branches are searched origin-first, so a fork that also carries a `channels` branch silently wins over upstream. The override env var is read from the process environment, not `.env`.
6. **Templates and persona are unversioned by default.** `templates/` is gitignored, and the persona that stamping writes to `groups/<folder>/instructions.prepend.md` is gitignored too. To version a template, keep its source in a tracked location and point `NANOCLAW_TEMPLATES_DIR` at it. Editing a stamped agent's `groups/` file directly is the unversioned path, and a restamp overwrites it (flagged as CUSTOMIZED).

---

## 1. How `/add-*` skills change the checkout

### 1.1 Where a skill's code comes from

| Skill kind | Skill definition (on `main`) | Code it brings | Source |
|---|---|---|---|
| Channel (`add-telegram`, `add-slack`, …) | `.claude/skills/add-<name>/SKILL.md` + `REMOVE.md` | Adapter and tests | `nc:copy from-branch:channels` → `git show refs/remotes/<remote>/channels:<path>` |
| Provider (`add-codex`, `add-opencode`, `add-cursor`) | same, plus `payload/` | Host, container, and setup code | `nc:copy` from the skill's own `payload/`; no remote needed |
| Tool / utility (`add-tavily-tool`, `add-clidash`) | same | Files in the skill folder | copied locally |
| Operational (`add-ollama-provider`, …) | `SKILL.md` only | nothing | none |

Evidence: `.claude/skills/add-telegram/SKILL.md:29` (`nc:copy from-branch:channels`), `:44` (`nc:append to:src/channels/index.ts`), `:59-64` (`nc:dep @chat-adapter/telegram@4.41.1`, exact pin). `payload/` folders exist on `main` for add-codex, add-cursor, add-iron-proxy, add-onecli, and add-opencode only (`git ls-files '.claude/skills/*/payload/*'`).

The engine: `scripts/skill-apply.ts` `applyOne`, case `copy`. In install mode it copies only files that do not exist yet (`filter((line) => ctx.mode === 'refresh' || !has(root, destOf(line)))`), so re-running an install does not overwrite an edited file. In refresh mode it overwrites them. The fetch is `git fetch <remote> +refs/heads/<branch>:refs/remotes/<remote>/<branch>` followed by `git show` into a temp file and a `mv` (`scripts/git-show-to-file.ts`).

### 1.2 What lands in the checkout

For `/add-telegram`, the checkout gains:

- New tracked files: `src/channels/telegram*.ts` and their tests (copied from `channels`).
- One line appended to `src/channels/index.ts` (the barrel), which is the only reach-in into core.
- A new entry in `package.json` and `pnpm-lock.yaml` (exact pin).
- A setup-step line in `setup/index.ts` (skipped on trunk because `pair-telegram` already ships there).
- `.env` keys (`TELEGRAM_BOT_TOKEN`, …). `.env` is gitignored, so these never reach a commit.

Setup commits what the apply changed. `setup/lib/setup-commit.ts` snapshots the dirty paths before and after the apply, commits only the paths whose content changed, uses `--no-verify` and `commit.gpgSign=false`, and writes the commit message `setup: apply <skill>` (the pattern named in `.claude/skills/update-nanoclaw/SKILL.md` step 1). It also carries the upgrade marker forward so the tripwire does not fire on the setup commit. `NANOCLAW_SETUP_COMMIT=0` turns this off, and the operator then commits by hand (`setup-commit.ts:158-160`).

Consequences for a fork:

- The fork's history is the install record. There is no separate recipe or manifest file in the code. `docs/skills-model.md` describes "one recipe skill that lists all your skills," but nothing in `scripts/` or `setup/` generates or reads one.
- A channel's adapter code is ordinary tracked source in the fork after install. On update, it appears as a local addition, which does not conflict with upstream.

### 1.3 Removal

The skill-apply header says "Remove is derived from the journal — no hand-written REMOVE.md" (`scripts/skill-apply.ts:16`, `:1080`). That is not how removal works in practice:

- The journal is built in memory during one `applySkill` call and is not written to disk. `removeSkill` is called only from `scripts/test-registry-skills.ts:368`.
- Operators remove a skill by following the hand-written `REMOVE.md`. `CONTRIBUTING.md:98`, `docs/skill-guidelines.md:48`, and `docs.nanoclaw.dev/extend/overview` all require it whenever apply leaves anything behind. `add-telegram/REMOVE.md` is the template: delete the barrel line, `rm` the copied files, delete the setup-step line, remove `.env` keys, `pnpm uninstall`.
- REMOVE.md is prose plus commands, so it is only as complete as its author made it. `docs/skill-guidelines.md:206` names the common failure, an incomplete REMOVE.md.

---

## 2. How the updaters handle a customized checkout

### 2.1 `/update-nanoclaw` (transaction)

Preconditions, in order:

1. **Clean live tree.** `assertClean` (`scripts/update/transaction.ts:212`) runs `git status --porcelain`. That includes untracked files that are not gitignored. Local *commits* do not block it. The skill says to commit leftover files as local customizations and never to stash them, because the updater discovers installed skills from the working tree.
2. **Named branch.** `currentBranch` rejects detached HEAD (`transaction.ts:206`).
3. **Official remote.** `.claude/skills/update-nanoclaw/SKILL.md` step 1 picks `upstream` if it exists, else `origin` if its URL matches `nanocoai/nanoclaw`, else adds `upstream` = `https://github.com/nanocoai/nanoclaw.git`, then fetches it.
4. **Controller from upstream.** The skill extracts `scripts/` and `src/install-slug.ts` from `upstream/main` with `git archive`, so the newest safety code runs before any mutation.

Staging (`prepareUpdate`, `transaction.ts:255`):

- Records `originalHead`, creates backup branch `backup/pre-update-<hash>-<ts>-<n>` and tag `pre-update-…` at that commit, and creates stage worktree on branch `update-nanoclaw/<id>` from `originalHead`.
- Applies upstream with `merge` (default), `rebase`, or `cherry-pick` inside the stage. Local commits are part of the merge base, so they carry through.
- A conflict sets phase `conflict` (exit 2). The operator resolves it inside the stage and runs `resume`.

Channel selection (`scripts/update/channel.ts`):

- `stable` (default) = newest annotated `vX.Y.Z` tag on the upstream remote. `beta` = newest `-rc.N` if newer than stable. `edge` = upstream `main`.
- The backward check is `git merge-base HEAD <upstream/main>`, then "is the base an ancestor of the target tag" (`channel.ts:152-170`). Local commits do not count as "ahead," so a fork with commits on top of a release is not blocked.
- Local tags that differ from upstream's stop the update; there is no `--force`.

Validation (`validateUpdate`, `transaction.ts:338`), all in the stage:

1. `refreshInstalledSkills(stageRoot)` re-applies every installed channel and provider in refresh mode, which overwrites skill-owned files. The result is committed as `chore: refresh installed skill payloads` (`:350`). A gateway skill is refreshed too when its own files changed.
2. Install frozen deps, `pnpm run build`, `pnpm test`, and the agent-runner typecheck when Bun is present.

Cutover (`cutoverUpdate`, `transaction.ts:850`):

1. Requires phase `validated`, a clean live tree, and a live HEAD that still equals `originalHead`.
2. Stops the service, then drains this install's labeled agent containers.
3. `createSnapshot` copies `MUTABLE_PATHS` = `.env`, `data`, `groups`, `store`, `start-nanoclaw.sh`, `nanoclaw.pid` (`transaction.ts:439`, `:477`) into `<transactionRoot>/snapshot/`, built in `snapshot.new` and renamed into place.
4. `git reset --hard <targetHead>` on the live branch (`:875`). This is the only moment the live checkout changes.
5. Install, build, and rebuild the agent image if `container/` changed.

Finish (`finishUpdate`, `:912`): requires every breaking-change requirement acknowledged (derived from added `[BREAKING]` lines in the `CHANGELOG.md` diff, and an `onecli` requirement when its pin moved). It refuses a dirty live tree, stamps `data/upgrade-state.json` with the exact version, commit, and tree, restarts the service, and health-checks it. Any failure there calls `rollbackAfter`.

Rollback (`rollbackLocal`, `:797`): stop service and containers, `reset --hard originalHead`, restore the snapshot by copy-beside-then-rename, rebuild, restart, health-check. If that also fails, `manualRecovery` prints the exact remaining commands (`:772`).

Retention: `cleanup` removes the stage worktree and stage branch but keeps the backup branch, backup tag, and snapshot (`:988`). `prune` keeps the newest successful transaction plus anything newer or in flight (`:999`).

What the transaction does **not** cover:

- Anything outside `MUTABLE_PATHS`. `templates/` survives because the reset does not touch ignored files, but it is not snapshotted. `~/.config/nanoclaw/` is not snapshotted at all.
- External components. OneCLI is outside git, so the controller creates a requirement with a rollback instruction. The updater cannot restore it.
- The backup tag. `docs.nanoclaw.dev/operate/upgrading` warns that `git reset --hard pre-update-…` restores code only.

### 2.2 `/update-skills` (standalone)

`scripts/update-skills.ts` `main()` (line ~296) requires a clean tree and then calls `refreshInstalledSkills(root, …)` directly on the live checkout. Differences from the transaction path:

- No stage worktree. The files are written into the live tree.
- No commit. Neither `update-skills.ts` nor `skill-apply.ts` contains a `commit` call (verified by grep). The refresh leaves tracked files modified in the working tree.
- No snapshot and no rollback. A bad refresh is undone with git by hand.
- Validation (`pnpm run build`, `pnpm test`) and the image rebuild are instructions in `.claude/skills/update-skills/SKILL.md`, not steps the script runs.

Operational consequence: after a standalone `/update-skills`, the tree is dirty, so the next `/update-nanoclaw` refuses to start until the operator commits or discards those changes. The SKILL does not say so.

### 2.3 Where local edits go

- **Edits to skill-owned files** (for example, to the telegram adapter) are overwritten on every refresh, in both paths. In the transaction path the overwrite is captured in the `chore: refresh installed skill payloads` commit on the stage branch, so the edit is recoverable from git history only if the operator committed it first. `docs.nanoclaw.dev/operate/upgrading` says to commit edits before refreshing.
- **Edits to files upstream also changed** become conflicts in the stage merge, and the operator resolves them there.
- **Edits to files upstream did not change** survive the merge.

### 2.4 The upgrade tripwire

The marker `data/upgrade-state.json` is gitignored. It stores version, commit, and tree (`src/upgrade-state.ts`). At startup `isUpgradeCurrent` requires an exact match against HEAD (`src/upgrade-state.ts:121-133`). Consequences:

- A raw `git pull` trips it.
- A hand-made local commit also trips it, even with the same package version. `docs/upgrade-recovery.md` documents the override: verify the commit, run the same build and test, then `pnpm exec tsx scripts/upgrade-state.ts set`.
- Setup's own commits carry the marker forward, so they do not trip it.

---

## 3. Tracked versus runtime state

Verified with `git check-ignore -v` against the `.gitignore` at `acc2b1c`.

| Path | Git status | Notes |
|---|---|---|
| `src/`, `setup/`, `scripts/`, `container/` (Dockerfile, `build.sh`, `CLAUDE.md`, `agent-runner/`), `bin/ncl`, `package.json`, `pnpm-lock.yaml`, `versions.json`, `CHANGELOG.md` | tracked | Upstream code, plus fork edits and setup-apply files |
| `.claude/skills/*` (SKILL.md, REMOVE.md, `payload/`) | tracked | The skill definitions are upstream; the payloads they copy are fork code once applied |
| `templates/README.md` | tracked | The only tracked file under `templates/` |
| `templates/*` (other than README) | **ignored** (`.gitignore:63`) | Library templates and anything the operator drops in |
| `groups/*` | **ignored** (`.gitignore:15`) | Per-agent persona, memory, `plugins/`, generated `CLAUDE.md`, `container.json` |
| `groups/*/instructions.prepend.md`, `groups/*/memory/` | ignored | Edited by operators; part of agent state |
| `**/CLAUDE.local.md` | ignored | Per-group local memory |
| `data/` (`v2.db`, `v2-sessions/`, `upgrade-state.json`, `ncl.sock`, `logs`) | **ignored** (`.gitignore:20`) | Host database and session queues |
| `store/`, `logs/`, `dist/`, `node_modules/` | ignored | Build and runtime outputs |
| `.env`, `.env*` | **ignored** (`.gitignore:29-30`) | Secrets and per-install settings, including `NANOCLAW_UPDATE_CHANNEL` |
| `start-nanoclaw.sh`, `nanoclaw.pid` | ignored | Manual-service state |
| `.nanoclaw/` | ignored (`.gitignore:48`) | Named "skills system (local per-installation state)"; I found no code that writes it in this snapshot |
| `~/.config/nanoclaw/` | outside checkout | `mount-allowlist.json`, `sender-allowlist.json`, `account.json`, `registry-auth.json`, `device-key.json`, `host-id` (`setup/registry-login.ts:28-30`, `src/modules/mount-security/index.ts:65-69`) |
| `<parent>/.nanoclaw-updates/<slug>/` | outside checkout | Transaction state, snapshots (`transaction.ts:142-145`) |
| systemd/launchd unit, `~/.local/bin/ncl`, Docker image | outside checkout | Created by setup; the image is per-checkout |

Implications:

- A git clone plus the fork's history rebuilds **code and skill installs**, not the instance. Rebuilding needs `.env`, `data/`, `groups/`, and `~/.config/nanoclaw/` from a separate backup.
- The snapshot is a rollback aid tied to an update, not a backup. It is retained only until a newer successful update is pruned.
- `groups/` is the only place a template-stamped persona lives after stamping (section 5).

---

## 4. Tracking a private fork remote

The updater names its remotes explicitly, so a fork as `origin` works. The mechanics:

| Step | Behavior | Effect on a fork |
|---|---|---|
| Official remote (update) | `upstream` if defined; else `origin` if its URL is `nanocoai/nanoclaw`; else adds `upstream` (SKILL step 1) | Fine. A fork as `origin` gets `upstream` added automatically. |
| Release tags | `ls-remote --tags <upstream>`, only `vX.Y.Z[-rc.N]^{}` (`channel.ts` `RELEASE_TAG`) | Fork-only tags and `pre-update-*` backup tags are excluded. |
| Backward check | merge-base with `<upstream>/main` (`channel.ts:152`) | Fork commits do not count as "ahead." |
| Registry remote (skills) | `resolveRegistryRemote` (`scripts/update-skills.ts:161`): override env var, else the **first** remote that has the branch, origin first | **Trap:** a fork that also carries `channels` is used silently. |
| Override | `NANOCLAW_REGISTRY_REMOTE` or `NANOCLAW_CHANNELS_REMOTE`, read from `process.env` only | The scripts do not read `.env`. Export it in the shell (or Claude session) that runs `/update-nanoclaw` or `/update-skills`. |
| Pushing | No code in `scripts/`, `setup/`, or `src/` runs `git push` (verified by grep) | The updater never publishes anything to the fork. |
| Pulling | A raw `git pull` from `origin` trips the tripwire | Not a fork problem, but it is the usual way a fork user breaks an install. |

Recommended layout, which the code supports without special handling:

- `origin` = the private fork. Push the fork's `main` and any fork branches there.
- `upstream` = `https://github.com/nanocoai/nanoclaw.git`, fetch only.
- Do **not** push a `channels` branch to the fork. If one exists, set `NANOCLAW_REGISTRY_REMOTE=upstream` in the environment of the session that runs the updater.
- Never name the fork's remote `upstream`. The updater trusts that name.

---

## 5. Templates and `instructions.prepend.md` in version control

### 5.1 Where things live

- **Template library:** `templates/` at the checkout root. Only `templates/README.md` is tracked. Everything else is gitignored (`.gitignore:63-64`). `templates/README.md` says so: "a fetched template never blocks an update."
- **Override:** `NANOCLAW_TEMPLATES_DIR` points the template library at another *local* path (`src/config.ts:81-83`). Refs cannot escape the directory (the README says absolute paths, `~`, and `../` are rejected). The override can point at a tracked directory outside the checkout.
- **Stamped agent:** on create, `createAgentFromTemplate` (`src/templates/create-agent.ts`) writes `groups/<folder>/instructions.prepend.md` from the template's `ai.nanoco.nanoclaw/context/instructions.md`, using `flag: 'wx'` so it never overwrites (`src/group-persona.ts`). It copies the whole plugin to `groups/<folder>/plugins/<name>/` as a read-only baseline.
- **Restamp:** `src/templates/restamp.ts` replaces the persona from the template. If the live file differs from what the previous template version stamped, it is flagged `CUSTOMIZED — local edits lost` and overwritten (`:154-184`).

### 5.2 What this means for version control

- A template you author is **not versioned** if you put it in `templates/`. Keep the source in a tracked location and point `NANOCLAW_TEMPLATES_DIR` at it. This is the only supported way to version a template from inside an install.
- A stamped agent's persona **lives only in `groups/`** (gitignored). Editing `groups/<folder>/instructions.prepend.md` by hand, as `docs.nanoclaw.dev/guides/customize-an-agent` and `docs/installation` tell you to, makes an edit with no git record. A later restamp flags it as CUSTOMIZED and overwrites it. The durable edit is in the template source, followed by a restamp.
- `plugins/<name>/` is the baseline, read-only in the container. Edits there are not detected as customizations (`templates/updating.md`, "Because `plugins/<name>/` is the baseline...").
- The updater's snapshot includes `groups/` at cutover, so an update does not lose persona or memory. Nothing else preserves them.
- `templates/` is not in `MUTABLE_PATHS`. An update does not touch it (reset does not remove ignored files), so it survives, but it is not snapshotted and cannot be rolled back.

### 5.3 Restamp flow (for reference)

1. Edit the template source (the tracked copy).
2. Copy it into the local template library (`templates/` or the `NANOCLAW_TEMPLATES_DIR` path). Restamping reads only the local copy, so skipping this step lists every surface as `unchanged` and reports a no-op.
3. `ncl groups create --template <ref>` (dry run), review the CUSTOMIZED flags, then `--yes`.
4. `ncl groups restart --id <group>`.

---

## 6. Answers to the ticket's questions

1. **How do `/add-*` skills change the checkout?** Additive file copies (channel code from the `channels` branch, provider code from `payload/`, tool code from the skill folder), one barrel-line append, exact dependency pins, and `.env` keys. Setup commits them as `setup: apply <skill>`. Removal is a hand-written `REMOVE.md` (section 1).
2. **How do the updaters handle local changes?** `/update-nanoclaw` requires a clean tree, merges into a stage worktree, validates there, and only then resets the live branch. Failures restore code and a snapshot of mutable state. `/update-skills` standalone needs a clean tree, writes directly into the live checkout, commits nothing, and has no rollback (section 2).
3. **Which state is tracked in git?** Code, skill definitions, skill payloads, dependency pins, and `templates/README.md`. Runtime state is untracked: `groups/`, `data/`, `store/`, `.env`, `templates/*`, and `~/.config/nanoclaw/` (section 3).
4. **Can the checkout track a private remote?** Yes. Use `origin` = fork and `upstream` = nanocoai, and keep the fork free of a `channels` branch or export `NANOCLAW_REGISTRY_REMOTE`. Nothing in the updater pushes (section 4).
5. **How do templates and `instructions.prepend.md` fit into version control?** Neither is versioned by default. Keep template sources in a tracked directory and point `NANOCLAW_TEMPLATES_DIR` at it. Treat `groups/*/instructions.prepend.md` as runtime state that the snapshot protects only during an update (section 5).

---

## 7. Discrepancies between docs and code

| # | Claim | Where | What the code does |
|---|---|---|---|
| 1 | Remove is "derived from the journal — no hand-written REMOVE.md" | `scripts/skill-apply.ts:16`, `:1080` | The journal is in-memory. `removeSkill` runs only in a test harness. Operators follow `REMOVE.md`. The public docs (`extend/overview`) agree with `REMOVE.md`. |
| 2 | "Check `git status` before your first update" for library templates | `docs.nanoclaw.dev/operate/upgrading`, step 1 | Templates are gitignored, so `git status` never shows them. The check is moot. |
| 3 | `/update-skills` "refreshes installed skills" and then reports | `.claude/skills/update-skills/SKILL.md` §4 | It leaves an uncommitted diff with no commit, snapshot, or rollback. The SKILL does not say the tree will be dirty. |
| 4 | Setup commits skill files | upgrading, step 1 | True unless `NANOCLAW_SETUP_COMMIT=0`. The docs mention the setting only in the SKILL. |
| 5 | Fork is a "recipe" skill | `docs/skills-model.md` | No code generates or reads a recipe. The fork's history is the record. |
| 6 | `.nanoclaw/` is local skills state | `.gitignore:48` | No writer found in this snapshot. |
| 7 | `NANOCLAW_REGISTRY_REMOTE` "explicit override" | `docs.nanoclaw.dev/operate/upgrading` | Accurate, but it is read from `process.env` only. `.env` does not reach the updater scripts. |

---

## 8. Consequences for the NanoClaw deployment plan (#76)

These are findings, not decisions. Each one is an input for the map's open items.

- **Ansible vs. the wizard.** The wizard sets `.env` keys, commits skill applies, and stamps the marker. An Ansible role that touches the checkout directly will trip the tripwire unless it stamps (`docs/upgrade-recovery.md` "If you have your own upgrade flow").
- **Backups.** Because `groups/`, `data/`, `.env`, and `~/.config/nanoclaw/` are untracked, the experiment needs its own backup of those paths if it is to survive a rebuild. The map says "wipe-and-rebuild is fine," which means rebuild without restoring state.
- **First customization.** A persona in a template source with `NANOCLAW_TEMPLATES_DIR` pointed at a tracked path is the only version-controlled customization that avoids the `groups/` gap. A `setup: apply` skill is the only version-controlled code customization.
- **Remote layout.** `origin` = private fork, `upstream` = nanocoai, and no `channels` branch on the fork. Pin it in the plan.
- **Upgrades.** Use `/update-nanoclaw` only from a clean, committed tree. Do not run `/update-skills` standalone on a tree you want to upgrade later.

---

## 9. Open questions (not settled by reading)

- Whether `/update-nanoclaw` behaves as described on a real fork with a `channels` branch of its own. This needs an execution test, which this research did not run.
- Whether restamp's CUSTOMIZED detection survives a template edit that is itself committed in a `NANOCLAW_TEMPLATES_DIR` repo. The code reads `plugins/<name>/` as the baseline; the interaction with a moved template source is untested here.
- Whether `.nanoclaw/` was once written by a skills engine that has since moved out of `scripts/`. Only the current tree was read.
