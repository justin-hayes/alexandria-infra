# Deployment alert proven live

Live evidence for [justin-hayes/alexandria-infra#364](https://github.com/justin-hayes/alexandria-infra/issues/364)
(ADR 0017 §4, `LIFE-03`, `LIFE-04`). All times are UTC on 2026-12-30.

**Result:** the Mouseion deployment check goes down on a failure report, the
notification arrives, and a success report brings it up again. `MouseionReady` is
[granted, 24 gates PASS](20261230T133336Z-MouseionReady.md), `mouseion-alert`
included, with an empty allowlist.

**How it was run:** an agent prepared and ran the steps. The operator entered the
passwords in a terminal, and confirmed what Healthchecks.io showed.

## Applying the settings

`ansible/playbooks/bootstrap-argocd.yml` ran from 13:28:05 to 13:28:27 at revision
`37d328ac7d31c5751f4c7c2de43a9eb40376cccc` of `main`, plus the local commit that
empties the allowlist. One task changed: the Helm release, from revision 1 to 2 of
the same chart, `10.20.14`. A comparison beforehand showed changes only to the
notifications ConfigMap, the controller's Deployment and Role, and the removal of
the chart's empty default Secret.

## The alert

| Time | Event |
| --- | --- |
| 13:28:14 | the controller reports success by itself, because Mouseion is Synced and Healthy |
| 13:28:45 | template `mouseion-failed` sent once by hand; Healthchecks.io answers 200 |
| by 13:32 | the operator sees the check Down and has received the notification |
| 13:32:23 | template `mouseion-deployed` sent once by hand; Healthchecks.io answers 200 |
| by 13:33 | the operator sees the check Up |

Both were sent with `argocd admin notifications template notify`. The command
accepts only a Secret named `argocd-notifications-secret`, so the real Secret was
piped to it under that name. Nothing in the cluster was changed for this.

## The verdict

Port 443 of `obj01` admitted the control machine only for this request, as
`docs/validation/README.md` describes. The admission was removed afterwards, and
the port was confirmed closed. A temporary `/etc/hosts` entry for
`s3.infra.justinhayes.me` on the control machine was removed too.

## The check's address was printed

`template notify` printed the check's address into the agent's session. It is not
in Git. The operator decided to keep the check: the address allows only false
reports to it.

The controller also writes the address to its Pod log when it reports. That is
[#381](https://github.com/justin-hayes/alexandria-infra/issues/381).

## Not proven

- That a real `Degraded` health or a failed sync fires `on-mouseion-failed`. Only
  its template was sent, by hand. The success trigger did fire by itself.
