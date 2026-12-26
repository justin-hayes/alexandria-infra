# AGENTS.md

## Agent skills

### Issue tracker

Issues and specs live in this repo's GitHub Issues (via the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

The five canonical roles map to the default label strings. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Public text

Issues, pull requests, comments and commit messages are public and keep their edit
history. Never put a secret, a tailnet name or address, details of who can reach
which device, or another person's email address or login into them. Report live
checks by the name of the gate and its result. If something slips through, tell
the operator at once, because editing the text leaves the old version readable.
