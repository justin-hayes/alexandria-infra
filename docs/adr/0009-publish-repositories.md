# The infrastructure and platform repositories are public

**Status: accepted.**

The homelab is meant to be shown as portfolio work beside Mouseion, but
`alexandria-infra` and the **Desired-state repository**, `alexandria-platform`,
are private. Switching them to public without preparation could expose details of
the network that nobody else needs, and history cannot be taken back once it is
public. This ADR fixes what is published, the terms and checks that apply, and
the order of the release. The homelab keeps running unchanged.

## Decision

### §1 Both repositories are published with their history

Both repositories become public with their history, issues, and pull requests.
Commits in old pull requests stay readable. That risk is accepted because they
hold no secret.

Some of those commits, in #201 and #203, hold details that §2 forbids. They are
known exceptions. The details describe the network but give no access to it, and
rewriting a branch would not remove them, because GitHub keeps the commits of
every pull request.

Making a repository private again does not remove copies that others have made.

This section replaces the word "private" in `GITOPS-01` of the
[platform specification](../spec/k3s-platform.md). The rest of that requirement
stands.

### §2 What may be published

This applies to the current files, to every new commit, and to the text of
issues, pull requests and comments, including their edit history. The commits
named in §1 are the only exceptions.

| May be published | Must not be published |
| --- | --- |
| LAN addresses, names under `justinhayes.me`, NAS paths, paths in the control machine's checkout | Secrets, in any form |
| Bitwarden organization and project IDs, and GitHub App IDs, which the manifests and playbooks need | The tailnet's name and its devices' addresses |
| Names of secrets | Who has access to shared devices, and to which ports |
| The project's own addresses under `justinhayes.me` | Any other person's email address or login |

### §3 Argo CD keeps its GitHub App

Argo CD keeps its GitHub App, so the bootstrap and readiness checks do not
change. The App's limits are proven in two parts: a list of the repositories its
installation can reach, and a refused read of any private repository outside the
installation.

The proof does not depend on one fixed private repository, and the record of the
check does not name the one that was used.

### §4 Both repositories use Apache-2.0

Both repositories use the Apache-2.0 licence, because the code is meant to be
reused. Mouseion stays AGPL-3.0.

### §5 Checks and GitHub settings

Checks:

- Each repository's existing check command gains a private identifier rule. The
  rule is the same in both.
- Both repositories scan their full history with a pinned version of gitleaks on
  every pull request. Known test values are allowed by exact value, never by
  path.
- Issue, pull request and comment text posted by the repository owner's account
  is checked with the same rules. This runs after posting, so it warns and
  cannot prevent. Each repository's agent instructions are the prevention.
- The infrastructure repository's checks end in one job that reports the result
  of all the others.

GitHub settings:

- `alexandria-infra` follows Mouseion: squash merges only, merged branches
  deleted, a required check with no bypass, and an administrator bypass only
  through pull requests. Unlike Mouseion, it also requires a branch to be up to
  date before merging, because its checks run only on pull requests and never on
  `main`.
- `alexandria-platform` keeps its stricter branch protection, which already
  applies to administrators. Its required check counts only when GitHub Actions
  reports it.
- Both repositories run only actions pinned to a full commit SHA, and only
  GitHub's own actions or ones listed by name in the settings.
- Only collaborators can open pull requests in either repository. Anyone can
  open an issue once they are public.
- Secret scanning, push protection, code scanning, private vulnerability
  reporting and approval for outside contributors are turned on at release,
  because GitHub offers them free only for public repositories.

### §6 The platform is released first

The platform repository is published first and the infrastructure repository
straight after. The settings that need public repositories (§5) follow. Argo CD's
repository address does not change.

## Considered Options

- **Publish both repositories with their history**: chosen, for the reasons
  above.
- **A new repository without history**: rejected. It would leave no old commits
  to expose, but it would lose the issues and pull requests that show how the
  work was planned and reviewed.
- **Publish only one repository**: rejected. The two repositories link to each
  other, so links into the private one would be broken for visitors.
