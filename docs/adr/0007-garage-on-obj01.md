# Garage on a dedicated VM, `obj01`

**Status: partly superseded by
[ADR 0021](0021-metrics-from-db01-and-obj01.md) §5.** Garage's administration API
is now enabled, for metrics only. The rest of this record stands.

Mouseion's book files and covers live in a Garage container on `dev01` with no
scheduled backup. Its database on `db01` is backed up, but holds only references
to those files. If `dev01`'s disk fails, restoring the database still leaves no
books, and any other app that needs file storage would have to bring its own
store and its own backups. A new **Standalone VM**, `obj01`, runs one Garage
server and nothing else. Each app gets its own **App bucket** and key over
verified TLS, and every bucket is backed up encrypted to Synology. This
supersedes [ADR 0006](0006-retire-services01.md) §3, which left Garage's host
undecided.

## Decision

### §1 Dedicated VM

`obj01` (`192.168.0.16`) is a **Standalone VM** with 1 vCPU, 2 GiB RAM, a
32 GiB system disk, a 50 GiB `local-lvm` data disk, start on boot, and Proxmox
deletion protection. It shares the Proxmox failure domain with every other VM
and is not highly available. It runs Garage and its backup, TLS, and monitoring
tools, and no other service.

The **Standalone VM** baseline applies unchanged. The data disk is unencrypted
ext4 for the reason in [ADR 0004](0004-shared-postgresql-on-db01.md) §6: the
VM must start unattended after a power cut. The playbook refuses any disk it
does not recognize, and Garage stays stopped if its data disk is missing, so
apps never write to an empty replacement.

A new object store playbook owns everything inside `obj01` except the baseline.
A second run changes nothing. The guarded data disk setup, guarded backup share
mount, and Bitwarden lookup are shared tasks used by both playbooks; behaviour
on `db01` does not change.

### §2 One server, one bucket and key per app

One Garage v2.6.0 server runs as its own user under systemd from the upstream
static binary at a pinned version and SHA-256. It has one node, replication
factor 1, SQLite metadata, and region `garage`. Its S3 and internal ports listen
on loopback only. The HTTP administration API is enabled for metrics only,
without a token, on the VM's own address
([ADR 0021](0021-metrics-from-db01-and-obj01.md) §5). The playbook uses the local
command line.

One app list drives buckets, keys, limits, firewall rules, and backups. Each
entry has a bucket name, a size limit, exact client addresses, and the
Bitwarden names of its key ID and secret. It may also set an expiry rule and a
backup retention. Secrets reach Garage on standard input, never as command
arguments. The playbook imports each key from Bitwarden, grants it read and
write on its own bucket only, and fails if a value is missing. It never deletes
a bucket or an object, and removing an entry leaves the bucket in place. Garage
cannot change the secret of an existing key ID, so key rotation adds a new pair
and moves the app before the old key is retired.

An expiry rule deletes objects a set number of days after they were written,
optionally under one prefix; the default is no rule. Garage's command line
cannot set one, so the playbook sets it through S3 with a management key that
can administer buckets but not read files. An app's own key cannot change its
rule, and removing the setting from an entry removes the rule.

The specification ships with one entry: the `mouseion` bucket limited to 15 GiB,
with `dev01` (`192.168.0.100`) as its client. It sets no expiry rule and uses
the default backup retention.

### §3 One verified name

Clients use `https://s3.infra.justinhayes.me` on port 443, with path-style
addressing. Like the PostgreSQL name, it has no public DNS record and each
client environment maps it to an address. It names the service, not the VM, so
the VM can be replaced without reconfiguring clients.

nginx from Debian terminates TLS, because Garage's S3 endpoint does not support
it. It passes the `Host` header through unchanged, since S3 signatures cover
it, and sets no upload size limit of its own. The existing private CA signs the
certificate using the existing issuing script with a different name and
address. The CA key stays in Ansible Vault and never reaches `obj01`. The CA now
serves both services, so `DATA-06` is updated and CA replacement covers both.

The firewall admits each listed client address to port 443. Access to a bucket
is decided by the key, not the address.

### §4 Durability of a single copy

Metadata and data flushing are both turned on. They are off by default because
Garage expects other nodes to hold copies, and here there are none. Garage
snapshots its own metadata every six hours for local repair after a crash.

This is a single copy with replication factor 1. See **Accepted Risk** below.

### §5 Backups are taken through S3

Every 15 minutes, for each bucket, rclone syncs the bucket to a local mirror on
the data disk with a read-only backup key, then restic takes an encrypted
snapshot of that mirror. rclone and restic come from Debian.

The snapshot's recorded time is when the sync started. Every object written
before that time and not since deleted is therefore in it. If the sync fails,
no snapshot is taken. rclone reports success even when it skips a name it
cannot store as a file, such as one ending in `/`. Each run therefore lists the
bucket first, then checks afterwards that every listed object is in the mirror,
unless it has since been deleted or replaced. Otherwise it takes no snapshot.

A bucket that has always been empty is backed up normally. If a bucket is empty
but its newest snapshot is not, the run fails and takes no snapshot until the
operator allows it.

The mirror doubles disk use, so the 50 GiB disk supports about 17 GiB of live
files before the 70 percent alert. The restic repository is on its own Synology
NFS share with a 100 GiB quota, exported only to `obj01`. Live files never use
NFS.

By default, keep every snapshot for 2 days, then one per hour for 63 days. The
longest-lived database copies are the eight weekly logical dumps, about 56 days.
An app may set a shorter or longer hourly period, applied to its own snapshots
only. With a shorter one, its files can be matched only to database restores
inside that period. Snapshots of apps removed from the list stay. Deleted data
survives in backups for the retention period; an app with a 30-day expiry and
the default retention could keep data for about 93 days.

A weekly job removes expired snapshots, then reads back and verifies all backup
data. The verification does not lock the repository, so backups continue during
it. The restic password is in Ansible Vault and the recovery bundle.

S3 metadata such as content type is not preserved. Mouseion stores none. An app
that needs it must raise that before it is admitted.

### §6 Matching files to a database restore

For a database restored to time `T`, restore the **union** of two snapshots of
the app's bucket: the last one started before `T`, and the first one started at
or after `T`.

This is complete for an app that keeps these three rules, which Mouseion does
(its ADR 0199 §4 and §5):

1. It writes an object before committing a reference to it.
2. It never replaces an object's content.
3. It deletes an object only if it was last written more than 24 hours ago.

An object that existed before the first snapshot is in the first. A newer one
is too young to have been deleted before the second. This needs the two
snapshots to be less than 24 hours apart. Extra objects are harmless, because
the app's cleanup removes them.

A restore command on `obj01` applies this rule. It refuses if either snapshot is
missing, if they are 24 hours or more apart, or if they hold different content
under one name. Without a time, it uses the newest snapshot alone.

If files and database are both lost, choose a `T` no later than the start of the
newest snapshot. Restore objects before starting the app on the older database.
Never point a test copy of an app at the live bucket: its cleanup would delete
live files.

### §7 Recovery is proven before any app moves

Restore one bucket with the restore command: it fills a scratch bucket with its
own key. After checking it, run the command again to copy missing objects to
the live bucket. This never deletes or overwrites live objects, and backups
pause while it runs.

Rebuild the whole server by running the playbook on a blank disk, then
restoring each bucket through S3. Garage's internal files are never restored.

The objective is a verified restore within eight hours and no more than 15
minutes of lost files. Recovery is proven on the real `obj01` with test data
before any app moves, and exercised regularly afterwards.

One health check runs every five minutes and reports a single pass or fail to
its own Healthchecks.io check, with an empty body. It fails when:

| Signal | Fails when |
| --- | --- |
| Mounts | The data disk or backup share is not mounted from its expected source |
| Garage | The node is unhealthy, or any stored block has an error |
| S3 | A signed request through the TLS name fails |
| Backup | Any bucket's newest snapshot is older than 30 minutes |
| Backup check | The last successful weekly check is older than 8 days |
| Capacity | The system disk, data disk, or backup share is at least 70 percent full |
| TLS | The served certificate expires within 30 days |

## Considered Options

Host options:

- **Synology**: live files and their backups would share one NAS.
- **Staying on `dev01`**: files would still depend on a development machine.
- **k3s**: the goal is to run Mouseion and Langfuse on the cluster, but their
  lasting data stays outside it, as ADR 0004 decided for PostgreSQL. A full
  rebuild is the cluster's standard repair and an annual exercise (`LIFE-06`,
  `LIFE-09`), and each one would mean restoring every bucket. The platform
  specification's only app storage is `local-path`, for disposable caches, which
  ties data to one Node's disk. All three Nodes share the Proxmox host with
  `obj01`, so running there adds no resilience. Reconsider if there are ever
  several physical hosts with replicated storage.
- **`db01`**: ruled out by ADR 0004 §1.

Store options:

- **Garage**: chosen. It is the store Mouseion runs today and has the features
  needed here.
- **RustFS**: stable since September 2026, but 18 security advisories were
  published between then and 23 December, six of them high severity. Some broke
  access control between buckets. It offers nothing Mouseion needs beyond
  Garage.
- **SeaweedFS**: the first alternative to try if Garage stops fitting, because
  Langfuse officially supports it.

Backups are plain files taken through S3, so changing the store later means a
bucket copy and reworking the Garage parts of the playbook.

## Accepted Risk

Garage's documentation advises against replication factor 1 beyond test
deployments. A second VM on the same Proxmox host would not remove the shared
failure, so this design relies on flushing writes and on frequent, tested
backups.
