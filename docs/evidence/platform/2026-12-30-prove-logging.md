# Logging proven live

Live evidence for [justin-hayes/alexandria-infra#379](https://github.com/justin-hayes/alexandria-infra/issues/379)
(ADR 0018 §§3–7 and §9). All times are UTC on 2026-12-30 unless a date is given.
The repository revisions were `80abd05` of `alexandria-infra` and `a01c3a6` of
`alexandria-platform`, and from 21:41 the `main` of `alexandria-platform` that the
`PlatformReady` report names. Logging was deployed at 19:19:56.

**Result:** logs and events are found, a restart of `node03` loses nothing, the alert
and its recovery arrive, and `PlatformReady` is granted. The measurement after a day
was [waived](#storage-and-memory) and replaced by one hour.

**Deviations:**

- An agent ran the steps. It searched Loki through its API. The operator confirmed
  that a log search works in Grafana.
- The collector of `node03` was removed with a node affinity that excludes `node03`,
  not with a `nodeSelector`, so that no Node needed a new label.

## Search

| Check | Result |
| --- | --- |
| Logs of containers on `node01`, `node02` and `node03` | found on each |
| Events at 19:27 | 251 records, each with a different UID and resource version |
| Log of a deleted Pod | `front` in `platform-smoke`, deleted at 19:22:51, is found up to its last line at 19:22:49 |

An event that Kubernetes updates is stored again with each update: 33 of the 251
records are updates. Events from before the first collector took the lease, at
19:20:00, are not collected.

## Restart of node03

`talosctl reboot --drain --wait` ran from 19:24:54 to 19:25:16. Loki was seen ready
again at 19:26:07. Its volume stayed.

The logs of ten containers on `node01` and `node02`, from 19:21 to 19:27, were
compared with Loki by the timestamp of each line. None of their 321 lines is
missing. The `back` Pod, which writes every few seconds, has all 108.

## Network

From the `front` Pod in `platform-smoke`, a connection to Loki on TCP 3100 times out,
by name and by Pod address. The same Pod reaches `back` on TCP 8080, and Prometheus
reads the metrics of Loki on that Pod address and port.

## Alert

| Time | Event |
| --- | --- |
| 19:28:23 | automatic sync of `root` and `log-collector` off |
| 19:28:26 | the collector of `node03` is gone |
| 21:28 | `LogsNotArriving` is pending for `node03` |
| 21:38 | it fires |
| 21:40 | the operator receives the alert in Telegram |
| 21:41:03 | automatic sync of `root` on, which restores that of `log-collector` |
| 21:43:45 | the affinity is removed by hand |
| 21:44:04 | all three collectors are ready |
| 21:44:34 | the alert has cleared |
| 21:48 | the operator receives the recovery in Telegram |

Argo CD did not remove the temporary affinity: it reported the Application as Synced,
because Git does not mention that field. Its automatic sync therefore does not undo
a field added by hand.

After its return the collector sent the logs of the 2 hours 15 minutes. The logs of
the five containers on `node03` that had written since 19:26 were compared with Loki,
and none of their 217 lines is missing.

## Storage and memory

Prometheus has the size and the free space of `/var/mnt/local-path-provisioner` on
`node03`: 51.5 GB and 49.7 GB.

The operator waived the measurement after a day. All three Nodes are measured for one
hour instead, after the alert test.

From 21:50 to 22:50, with all three collectors running:

| Measure | Value |
| --- | --- |
| Lines | 18139, of 3.5 MB |
| Received by Loki, with the metadata of the lines | 10.05 MB |
| 30 days at this rate, not compressed | 7.2 GB (6.7 GiB); the limit is 8 GiB |
| 30 days at the average compression of the stored chunks, 6.5 | about 1.1 GB |
| Volume of Loki at the end | 14.8 MB, of which 4.9 MB write-ahead log |

| Memory in that hour | Highest | Limit |
| --- | --- | --- |
| Loki | 126 MiB | 1 GiB |
| Each collector | 49 MiB | 256 MiB |
| Grafana, without its two sidecars | 258 MiB | 1 GiB |

**Not proven:** daily peaks, and the memory Loki needs when it has held chunks for up
to 48 hours.

## The deployment check's address

Argo CD deployed a new Mouseion version at 21:41:40 and the controller reported it at
21:42:48, with the collectors of the two other Nodes running, its own among them.

| Query | Count |
| --- | --- |
| Redacted lines of the controller's Pod since 19:31 | 1 |
| First query of step 6, all of `argocd` | 4 |
| Second query of step 6, unredacted lines | no data |

The first query of step 6 is not proof by itself. It also counts lines of
`argocd-application-controller` that match without a report. The count recorded
in the first row is therefore of the Pod of `argocd-notifications-controller` only.

## Lines lost after a long backlog

When the collectors started, they read the logs that were already on the Nodes.
Loki refused 40197 of these lines, with the reason `entry too far behind`, and the
collectors dropped them. For the deleted `front` Pod, 1400 of 25410 lines are
missing, all from before 19:20.

Loki accepts a line only if it is at most one hour older than the newest line of the
same stream, which is half of `max_chunk_age`. The collector sends up to ten batches
at once and reads rotated files beside the current one, so old lines can arrive after
new ones.

This was repeated on the control machine with the two pinned images and 26000 lines
that cover 24 hours:

| Log files | Senders | `max_chunk_age` | Lines stored |
| --- | --- | --- | --- |
| one | 10 (as deployed) | 2 h (as deployed) | 25900 |
| one | 1 | 2 h | 26000 |
| current and rotated | 10 (as deployed) | 2 h (as deployed) | 13300 |
| current and rotated | 1 | 2 h | 13100 |
| current and rotated | 10 (as deployed) | 48 h | 26000 |

A short restart is not affected. After an outage of more than an hour, lines can be
lost although the collector retries without a time limit (ADR 0018 §5).
[justin-hayes/alexandria-platform#92](https://github.com/justin-hayes/alexandria-platform/pull/92)
sets `max_chunk_age` to 48 h, so that Loki accepts lines up to 24 hours late.
It was merged at 20:03:24.
Loki ran with it from 21:42:31. The backlog of `node03` after that lost nothing, but it
is a weak test, because it held few lines per container. The table above is the proof.

## Verdicts

| Verdict | Result |
| --- | --- |
| `BootstrapReady`, before the restart | granted, no report kept |
| `PlatformReady`, after the restart | granted, 18 gates PASS, no report kept |
| `PlatformReady`, at the end | [granted, 18 gates PASS](20261230T225022Z-PlatformReady.md) |
