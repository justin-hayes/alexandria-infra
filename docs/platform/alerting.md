# Telegram alerts and the Healthchecks.io dead-man check

This runbook creates, verifies, rotates, and removes the cluster's Telegram bot,
the Telegram chat that receives its alerts, and the Healthchecks.io check that
raises the alarm when the cluster goes silent. It covers `SECRET-05`, `SECRET-07`,
and `LIFE-11`, and reflects ADR 0016 §4 and §9.

Run everything from the trusted control machine. The canonical trusted checkout
is `/home/justin/Code/alexandria-infra`. Never print, log, paste into an issue or
chat, or commit the bot token, the chat ID, or the ping URL. Treat all three as
secret values, even though Bitwarden stores them as separate keys.

## Prerequisites

- A Telegram account that can talk to the verified `@BotFather`, and a phone or
  client signed in to that account to start a chat with the new bot.
- Access to the operator's Healthchecks.io account, its project, and its
  integrations, to create, inspect, and delete checks.
- Write access to the Bitwarden project `alexandria-platform` in the web vault at
  `https://vault.bitwarden.eu`. The `alexandria-platform` machine account is
  read-only, so storing or changing values needs the operator's own login.
- The canonical trusted checkout with the git-ignored
  `ansible/group_vars/all/bitwarden-vault.yml`, the Ansible Vault passphrase,
  `bws`, `jq`, `curl`, and `kubectl`. Define `bws_as` as in
  [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md#verify-the-boundary).
- The admin kubeconfig at `~/.kube/config` with context `alexandria-talos` for
  the cluster activation and verification steps. Creating the bot, the check,
  and the Bitwarden values does not need the cluster. The activation steps wait
  for the `monitoring` Application and its `ExternalSecret` to exist.
- A Healthchecks.io notification integration that does not need the cluster, for
  example the account's email integration or a Pushover/SMS integration. It must
  deliver independently when the cluster is down. Do not assign a webhook that
  points at this cluster or depends on it.

## Authoritative inputs

- [ADR 0016](../adr/0016-prometheus-monitoring.md) §4 and §9: Alertmanager's
  configuration is an `ExternalSecret` from Bitwarden project
  `alexandria-platform`. `warning` and `critical` alerts and their recovery go
  to Telegram. `Watchdog` goes only to the Healthchecks.io webhook receiver,
  every 5 minutes, with 10 minutes' grace. `info` and `InfoInhibitor` go nowhere.
- The Desired-state repository file
  `alexandria-platform/components/monitoring/alertmanager-config.yaml`:
  `ExternalSecret monitoring/alertmanager-config` refreshes every hour with
  `Periodic` refresh and materializes Secret `alertmanager-config` key
  `alertmanager.yaml`. Its three remote keys are the ones below. The Alertmanager
  template inserts the chat ID unquoted as a YAML number, so the stored value
  must contain only its numeric ID, with no spaces, quotes, or line break.
- Bitwarden project `alexandria-platform`, keys:

  | Key | Value and source |
  | --- | --- |
  | `monitoring.alertmanager-config.telegram_bot_token` | Token issued by `@BotFather` for the cluster-only bot. |
  | `monitoring.alertmanager-config.telegram_chat_id` | Numeric ID of the private chat or dedicated group that receives the alerts. |
  | `monitoring.alertmanager-config.healthchecks_ping_url` | Base ping URL of the cluster `Watchdog` check, including its secret check UUID. |

- The bot is dedicated to this cluster. Do not reuse a bot from another service
  or cluster, do not add it to shared groups, and disable BotFather's group
  joining. A blank Healthchecks.io slug keeps the check on its own UUID ping URL;
  do not use a shared project ping key.
- [docs/bitwarden/runtime-authority.md](../bitwarden/runtime-authority.md): the
  Bitwarden project boundary, the `bws_as` helper, and the rule that runtime
  values never enter Git, Ansible Vault, or the recovery bundle.

## Commands

### Create the Telegram bot and chat ID

1. Open Telegram, confirm `@BotFather` has the verified badge, and create a bot
   with `/newbot`. Use the display name `Alexandria cluster alerts` and a
   username dedicated to this cluster, ending in `bot` (for example
   `alexandria_cluster_alerts_bot`). The username is permanent; if it is taken,
   choose another cluster-only username and record the actual username in the
   evidence file, never the token.

   BotFather shows the API token once. In the Bitwarden web vault, add it to
   project `alexandria-platform` under the key
   `monitoring.alertmanager-config.telegram_bot_token`. Do not paste it into a
   file, shell argument, issue, or chat. Do not add another secret with the same
   name.

2. Disable group joining for this bot: send `/setjoingroups` to BotFather, select
   the bot, and choose **Disable**. If the bot is ever added to a group by
   mistake, remove it and rotate its token.

3. Start a chat with the bot from the operator's Telegram account: open
   `https://t.me/<bot-username>` and press **Start**. A dedicated private group
   also works; add only the bot and the operator and send a message there. The
   message must exist before Telegram can report the chat ID.

4. Confirm the stored token works. The command prints only `ok` and the bot
   username, never the token:

   ```bash
   telegram_call() {
     local method="$1" data="${2:-}"
     bws_as platform secret list -o json |
       jq -r --arg method "$method" --arg data "$data" '
         map({(.key): .value}) | add
         | .["monitoring.alertmanager-config.telegram_bot_token"] as $token
         | ("https://api.telegram.org/bot" + $token + "/" + $method) as $url
         | "url = \($url | @json)"
           + (if $data == "" then "" else "\ndata = \($data | @json)" end)' |
       curl -sS -K -
   }

   telegram_call getMe | jq '{ok, username: .result.username}'
   ```

   Expected: `ok` is `true` and `username` is the new bot's username. Stop if
   Telegram returns `401 Unauthorized` or a different bot.

5. Read the chat ID from the pending update. This prints only numeric chat IDs
   and never message text or the token:

   ```bash
   telegram_call getUpdates | jq -r '[.result[].message.chat.id] | unique | .[]'
   ```

   If nothing is printed, send `/start` (or any message) to the bot again and
   repeat the command. If several IDs appear, choose the one for the chat created
   in step 3. Copy the numeric ID directly into the Bitwarden key
   `monitoring.alertmanager-config.telegram_chat_id`; do not record it in Git, an
   issue, or chat, and clear any terminal scrollback that captured it. For a
   group, the ID is negative and is still a single unquoted number.

### Create the Healthchecks.io check

1. In Healthchecks.io, create one new check in the operator's project:

   | Field | Value |
   | --- | --- |
   | Name | `alexandria-cluster-watchdog` |
   | Tags | `alexandria cluster` (optional) |
   | Schedule | Simple |
   | Period | 5 minutes |
   | Grace time | 10 minutes |
   | Slug | Leave blank, so the check uses its UUID ping URL |
   | Integrations | The non-cluster integration(s) from Prerequisites, such as email |

   Confirm the Period and Grace time are saved as five and ten minutes, not the
   defaults, and confirm at least one integration is ON. The check must not
   depend on the cluster to notify. Do not reuse the `db01` or `obj01` checks or
   their ping URLs.

2. On the new check's details page, copy its Ping URL (`https://hc-ping.com/…`)
   directly into the Bitwarden key
   `monitoring.alertmanager-config.healthchecks_ping_url`. The UUID in the URL
   is a credential: anyone who knows it can suppress an outage by pinging it.
   Never print, log, or commit the URL.

### Verify the stored values and external services

The key names must each appear exactly once. List only names and counts:

```bash
bws_as platform secret list -o json |
  jq -r '.[].key' |
  grep '^monitoring\.alertmanager-config\.' |
  sort | uniq -c
```

Expected exactly three lines, each with count `1`:

- `monitoring.alertmanager-config.healthchecks_ping_url`
- `monitoring.alertmanager-config.telegram_bot_token`
- `monitoring.alertmanager-config.telegram_chat_id`

If any is missing, duplicated, or has another suffix, stop and fix the
Bitwarden entries before continuing.

Define the two helpers from [Create the Telegram bot and chat ID](#create-the-telegram-bot-and-chat-id)
and the following ping helper. The ping helper reads the URL from Bitwarden into
memory and passes it to `curl` on standard input; it never prints the URL:

```bash
ping_check() {
  local suffix="${1:-}"
  local ping_url
  ping_url="$(bws_as platform secret list -o json |
    jq -r 'map({(.key): .value}) | add
      | .["monitoring.alertmanager-config.healthchecks_ping_url"]')"
  jq -n -r --arg url "${ping_url}${suffix}" '"url = \($url | @json)"' |
    curl -sS -o /dev/null -w '%{http_code}\n' -K -
}
```

Verify the bot token, chat ID, and a test message without printing either
stored value:

```bash
telegram_call getMe | jq '{ok, username: .result.username}'
chat_id="$(bws_as platform secret list -o json |
  jq -r 'map({(.key): .value}) | add
    | .["monitoring.alertmanager-config.telegram_chat_id"]')"
telegram_call getChat "chat_id=${chat_id}" | jq '{ok, type: .result.type}'
telegram_call sendMessage "chat_id=${chat_id}&text=alexandria%20monitoring%20test" |
  jq '{ok, message_id: .result.message_id}'
unset chat_id
```

Expected: `getMe` has `ok: true` and the intended username; `getChat` has
`ok: true` with `type` `private`, `group`, or `supergroup`; `sendMessage` has
`ok: true` and a `message_id`, and the operator sees the test message in the
chat. `400 chat not found` means the chat ID is wrong or the operator has not
started the chat with this bot. `401 Unauthorized` means the token is wrong or
has whitespace around it.

Verify the ping URL and its non-cluster notification path. First send a normal
success ping, which must return `200` and show the check Up in Healthchecks.io:

```bash
ping_check
```

Then send a failure signal, confirm the configured external notification
arrives (for example the email), and send a success ping again to recover the
check:

```bash
ping_check /fail
ping_check
```

Expected: both failure and recovery pings return `200`, the check shows Down
then Up, and the notification arrives through the integration configured in
Healthchecks.io without any cluster involvement. If the notification does not
arrive, fix the Healthchecks.io integration before continuing and leave the
check Up. Every ping helper call leaves no value in shell history.

### Activate the values in the cluster

Do this after the `monitoring` Application exists and its `ExternalSecret` has
been created. On a new cluster, allow Argo CD to finish syncing the `monitoring`
Application and wait for `statefulset/alertmanager-monitoring-alertmanager` to
exist before restarting it. If a sync attempt fails while its Pods are still
starting, refresh the Application and retry; that does not mean the Bitwarden
values are wrong. Force a refresh, wait for the ExternalSecret to report Ready,
restart Alertmanager so it cannot keep the previous configuration in memory, and
confirm the materialized Secret has only the expected key:

```bash
kubectl --context alexandria-talos -n monitoring annotate externalsecret alertmanager-config \
  force-sync="$(date +%s)" --overwrite
kubectl --context alexandria-talos -n monitoring get externalsecret alertmanager-config
kubectl --context alexandria-talos -n monitoring rollout restart \
  statefulset/alertmanager-monitoring-alertmanager
kubectl --context alexandria-talos -n monitoring rollout status \
  statefulset/alertmanager-monitoring-alertmanager --timeout=5m
kubectl --context alexandria-talos -n monitoring get secret alertmanager-config \
  -o go-template='{{range $k, $v := .data}}{{$k}}{{"\n"}}{{end}}'
```

Expected: `externalsecret alertmanager-config` reports `SecretSynced` and Ready
`True`, the rollout succeeds, and the Secret lists only `alertmanager.yaml`. Do
not print the Secret data: the rendered `alertmanager.yaml` contains all three
values. Wait up to five minutes and confirm the Healthchecks.io check is Up with
a new ping from the cluster, not a manual ping. If it stays New or Down, check
the `monitoring` Application, the ExternalSecret status, and the Alertmanager
logs before recording success; a manual ping is not proof of the cluster path.

## Expected results

- The Bitwarden project `alexandria-platform` has exactly one entry for each of
  `monitoring.alertmanager-config.telegram_bot_token`,
  `monitoring.alertmanager-config.telegram_chat_id`, and
  `monitoring.alertmanager-config.healthchecks_ping_url`.
- `getMe` succeeds for the cluster-only bot, the bot cannot be added to groups,
  `getChat` resolves the stored chat ID, and a `sendMessage` test is delivered to
  the operator's chat.
- The Healthchecks.io check `alexandria-cluster-watchdog` has a 5-minute period,
  10 minutes' grace, no slug ping URL, and at least one notification integration
  that does not depend on the cluster. A failure signal delivers an external
  notification and a later success ping returns it to Up.
- `ExternalSecret monitoring/alertmanager-config` is Ready, Secret
  `alertmanager-config` contains only `alertmanager.yaml`, Alertmanager is
  restarted with the refreshed configuration, and Watchdog pings make the
  Healthchecks.io check Up within the period.
- No bot token, chat ID, ping URL, or rendered `alertmanager.yaml` appears in
  Git, Ansible Vault, the recovery bundle, logs, issues, or chat.

## Rotate the values

Rotate every 180 days, and immediately after any exposure or suspected exposure.
Use the consumer's activation procedure and prove the replacement before revoking
the old material, except where the old token must be revoked at once to stop an
active leak. Update the existing Bitwarden entry in place; never add a second
entry with the same key. For each rotation, rerun [Verify the stored values and
external services](#verify-the-stored-values-and-external-services) and
[Activate the values in the cluster](#activate-the-values-in-the-cluster) before
deleting old material.

### Rotate the Telegram bot token and chat

The bot token is a single active token: BotFather has no overlapping second token
for the same bot. Two procedures are safe:

1. **Scheduled rotation with a replacement bot.** Keep the old bot and its
   entries working while the replacement is prepared. In BotFather create a new
   cluster-only bot as in [Create the Telegram bot and chat ID](#create-the-telegram-bot-and-chat-id),
   disable group joining, start a chat with it, and obtain its chat ID. In
   Bitwarden edit `monitoring.alertmanager-config.telegram_bot_token` and
   `monitoring.alertmanager-config.telegram_chat_id` in place with the new bot's
   values. Run the verification and activation steps, confirm a test message and
   a Watchdog ping reach the new bot and check, and only then delete the old bot
   in BotFather with `/deletebot`. The old token is invalid once the old bot is
   deleted, and old chat messages stop.
2. **Immediate rotation after token exposure.** Send `/revoke` to BotFather,
   select the affected bot, and receive its replacement token; the old token
   stops working at once while the bot and chat ID stay the same. Paste the new
   token directly into `monitoring.alertmanager-config.telegram_bot_token`,
   activate and verify with `getMe` and `sendMessage`. If the bot itself cannot
   be trusted, delete it with `/deletebot`, create a replacement as above, and
   replace both the token and chat ID.

### Rotate the Telegram chat ID

Start the replacement chat with the existing bot (a new private chat or a new
dedicated group), or send a fresh message in the intended chat, then read the ID
without printing message text:

```bash
telegram_call getUpdates | jq -r '[.result[].message.chat.id] | unique | .[]'
```

Edit `monitoring.alertmanager-config.telegram_chat_id` in place with the one
numeric ID, keeping no spaces or quotes. Run verification and activation, confirm
`getChat`, `sendMessage`, and Watchdog pings, then remove the bot from the old
group if there was one. The old chat ID cannot be revoked; switching the stored
value stops Alertmanager sending there.

### Rotate the Healthchecks.io ping URL

A Healthchecks.io check's UUID ping URL cannot be rotated in place; replacing it
means replacing the check. While the old check and URL still work, create a new
check in Healthchecks.io with the same settings (5-minute period, 10-minute
grace, default UUID ping URL, same non-cluster integrations) and a temporary
name such as `alexandria-cluster-watchdog-<YYYY-MM>`. Edit
`monitoring.alertmanager-config.healthchecks_ping_url` in place with the new
URL, run verification and activation, and wait until the new check is Up from
cluster pings. Only then delete the old check in Healthchecks.io and rename the
replacement to `alexandria-cluster-watchdog` if desired. The old URL stops
working when the old check is deleted. If the old URL was exposed, delete the old
check as soon as the replacement is Up; if it is actively being abused, delete
the old check first and accept the monitoring gap until the replacement is Up.
Run `ping_check` after the switch to confirm the stored URL points to the new
check.

## The Mouseion deployment check

Argo CD Notifications reports Mouseion's deployments to a check of its own
([ADR 0017](../adr/0017-mouseion-deploys-itself.md) §4). It is separate from the
cluster watchdog and from the `db01` and `obj01` checks.

| Field | Value |
| --- | --- |
| Name | `mouseion-deployments` |
| Schedule | Simple |
| Period | 365 days, the longest allowed, because a week without a deployment is normal |
| Grace time | 1 hour; a failure report alerts at once, without waiting for it |
| Slug | Leave blank |
| Integrations | The same as `alexandria-cluster-watchdog`; none may need the cluster |
| Bitwarden key | `argocd.notifications.healthchecks_url` in `alexandria-platform` |

Treat its ping URL like the watchdog's: never print, log, or commit it. To
replace it, create a new check with these settings, send it a success, a `/fail`
and a success ping, and confirm the notification arrives. Edit the Bitwarden key
in place, then refresh the ExternalSecret:

```bash
kubectl --context alexandria-talos -n argocd annotate externalsecret \
  argocd-notifications-healthchecks force-sync="$(date +%s)" --overwrite
```

Delete the old check only after Argo CD has reported to the new one.

### The ping URL in the controller's Pod log

`argocd-notifications-controller` writes the check's ping URL to its Pod log with
each report, whatever its log level is. No setting prevents this; the upstream
bug is
[argoproj/notifications-engine#495](https://github.com/argoproj/notifications-engine/issues/495).

This is an accepted risk. The URL allows only false reports to this one check,
which can hide a failed deployment, and gives no access to the cluster.
Replacing the check cuts off anyone who has the old URL, but does not keep the
new one out of the Pod log while the bug is there.

- Stored logs must not hold the URL. The log collector must redact it before a
  line is stored
  ([spec #377](https://github.com/justin-hayes/alexandria-infra/issues/377) §4).
- `argocd admin notifications template notify` prints the URL when it sends to
  the webhook. Do not share or keep its output.
- Replace the check when an Argo CD version with the upstream fix is running.
  Replace it at once if someone other than the operator may have the URL, or if
  false reports arrive.

## Hard stops

- Bitwarden write access to `alexandria-platform` is unavailable, a key is
  missing or duplicated, or a value cannot be entered without printing it. Stop;
  never invent values and never move them into Git, Ansible Vault, a ticket, or
  the recovery bundle.
- The bot is reused from another service or cluster, can be added to groups, or
  the chat is a shared or public chat rather than a cluster-only chat. Stop and
  create a dedicated bot/chat before storing values.
- The Telegram chat ID contains anything other than optional `-` and digits, or
  the bot token contains surrounding whitespace. Stop; the Alertmanager template
  inserts the chat ID unquoted and malformed values break its configuration.
- The Healthchecks.io check is not on a 5-minute period with 10 minutes' grace,
  has no notification integration, or its notification path depends on the
  cluster. Stop and fix the check before activation.
- A value appears in shell output, a log, Git, an issue, or a chat. Treat it as
  exposed: for the bot token follow [Immediate rotation after token
  exposure](#rotate-the-telegram-bot-token-and-chat) first; for the ping URL
  replace the check and delete the old one; for the chat ID move to a new chat.
  Do not record the exposed value. One occurrence does not count as exposure: the
  Mouseion deployment check's ping URL in the Pod log of
  `argocd-notifications-controller`; see [The Mouseion deployment
  check](#the-mouseion-deployment-check). This exception does not cover copies of
  that log, stored logs, any other place, or any other value, such as the
  watchdog's ping URL.
- The `alertmanager-config` ExternalSecret uses different remote key names or
  `dataFrom.find`. Stop and reconcile `alexandria-platform` to the explicit
  `spec.data` keys and `SECRET-05` naming rather than adding alias keys in
  Bitwarden.
- The ExternalSecret is not Ready, Alertmanager does not finish its rollout, or
  the replacement material is not proven before the old material is deleted.
  Stop, restore the previous Bitwarden values, reactivate and verify the old
  material, and do not delete the old bot or check.

## Rollback or rebuild

- If a rotation fails before the old material is revoked, edit the Bitwarden key
  back to the previous value from Bitwarden's version history (or keep the old
  value if it was never replaced), force the ExternalSecret refresh, restart
  Alertmanager, and verify the old bot/check works. The old Telegram token stays
  valid until the old bot is deleted or `/revoke` is used; the old Healthchecks
  check and URL stay valid until that check is deleted.
- If the bitwarden values were changed and the old ones are lost, restore the
  working values from Bitwarden version history where available; otherwise
  create a replacement bot/check as in the rotation sections. Do not recreate a
  missing key by copying a value from a manifest, log, or ticket.
- On a rebuild, read the three values from Bitwarden and let the new cluster's
  `ExternalSecret` materialize them. The recovery bundle never contains these
  runtime values. If Bitwarden itself is lost, recreate the BotFather bot and
  Healthchecks.io check as in [Commands](#commands) and update the three keys.
- If Telegram or Healthchecks.io is unavailable, do not delete values or
  replacement material. Existing materialized Secrets keep working during a
  provider outage; after recovery, force the ExternalSecret refresh and verify
  Watchdog pings and a test message. The old and new check/bot procedures above
  remain the rollback.

## Retained evidence

After the live steps are run, record a sanitized report under
`docs/evidence/platform/<UTC timestamp>-alerting.md`: the UTC date and time,
what was created or rotated (bot username only, check name, key names), the
key-existence count check, `getMe`/`getChat`/`sendMessage` results (no values),
the Healthchecks.io check settings and notification integration result, ping
HTTP status codes, the ExternalSecret Ready and Alertmanager restart results,
the Watchdog Up result, and any failure or rollback. Never record the bot token,
chat ID, ping URL, bot token URL, request headers, rendered `alertmanager.yaml`,
or raw Secret data. Rotating these Bitwarden runtime values does not change
OpenTofu state or the Ansible Vault, so it does not create a recovery bundle.
