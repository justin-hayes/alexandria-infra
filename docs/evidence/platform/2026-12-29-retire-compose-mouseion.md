# Compose Mouseion retired from dev01

Live evidence for [justin-hayes/alexandria-infra#311](https://github.com/justin-hayes/alexandria-infra/issues/311)
(`DATA-04`, `DATA-08`, `OBJ-05`, `LIFE-04`, `LIFE-08`, ADR 0013 §5).
All times are UTC on 2026-12-29.

**Result:** dev01 has no Compose Mouseion, and no access to Mouseion's bucket or
its `mouseion` database login.

**Deviations:** the operator decided both.

- ADR 0013 §5 and #311 ask for a second `MouseionReady: granted` at
  least seven days after the first. The operator waived the wait and accepted the
  move on the same day.
- #311 asks to revoke dev01's LLM key. It is the same key that the cluster uses,
  so the operator kept it. dev01's copies were deleted with `.env` and its
  backup, and a search of the operator's code, settings, scratch and worktree
  folders found no other.

## Verdicts

| Verdict | Time | Result |
| --- | --- | --- |
| Day of the move | 07:49:21 | [granted](20261229T074921Z-MouseionReady.md) |
| Before the retirement, in place of the one after seven days | 10:31:13 | [granted, 22 gates PASS](20261229T103113Z-MouseionReady.md) |
| After the retirement | 10:40:11 | [granted, 22 gates PASS](20261229T104011Z-MouseionReady.md) |

## Steps

The change is [#317](https://github.com/justin-hayes/alexandria-infra/pull/317),
merged as `fba3143c2b126824d2ad7d9f0852c07583e6940a`.

| Time | Event |
| --- | --- |
| 10:34:26 to 10:35:25 | `database.yml` failed four times. The logged failure was an SSH refusal before any task; the operator's terminal did not use the agent that held the key |
| 10:36:06 | `database.yml` applied: 2 changed, 0 failed |
| 10:36:35 | `object-store.yml` applied: 1 changed, 0 failed |
| 10:36:48 | Compose containers, volumes and network removed |
| 10:38:47 | Tailnet policy applied without the sidecar; the next plan showed no changes |
| 10:38:48 | Sidecar's device removed from the tailnet; its auth key no longer existed (404) |
| 10:39:44 | Recovery bundle `alexandria-recovery-20261229T103940Z.tar.gz.gpg` created; `verify` passed |
| 10:40:11 | dev01 admitted to `obj01` temporarily, for the final verdict |
| 10:41:23 | Temporary admission removed; port 443 closed again |

## Volumes

| Volume | Content |
| --- | --- |
| `mouseion_huggingface-data`, `mouseion_stanza-data` | Downloaded language models |
| `mouseion_tailscale-state` | The sidecar's state |
| `mouseion_library-files` | Five EPUBs from before the object store. The current Compose files no longer declare this volume, so it was removed by name |

Four of the five EPUBs were in the newest object store snapshot. The fifth was in
no snapshot, and no Library file in the database refers to it. It was copied out
of the volume, with its SHA-256 checked, before the volume was removed.

## Checks

| Check | Result |
| --- | --- |
| Database login `mouseion` from dev01 | refused: no `pg_hba.conf` entry |
| Database login `mouseion_readonly` from dev01 | works |
| Port 443 of `obj01` from dev01 | closed |
| Containers, volumes and networks of Compose project `mouseion` | none |
| Old address | does not resolve |
| `https://mouseion.apps.justinhayes.me/login` | 200, certificate verified |
| `python3 -m unittest tests.test_database_playbook tests.test_object_store_playbook -k client` | 6 tests, OK |
| `.env`, its backup and `compose.override.yaml` on dev01 | deleted |
| Settings kept from the file store move | already deleted on 2026-12-25 |
