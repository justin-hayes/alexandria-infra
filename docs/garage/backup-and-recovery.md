# Garage backup and recovery procedures

Run everything from the trusted control machine unless a step names `obj01`.

## K1: backups

Every 15 minutes, `alexandria-object-backup.timer` runs
`/usr/local/sbin/alexandria-object-backup` as root to take encrypted snapshots
of every **App bucket** (`OBJ-08`, ADR 0007 §5). Each run takes the lock
`/run/lock/alexandria-object-backup.lock`, so a restore can pause backups, then
checks the share at `/srv/garage-backup` with
`/usr/local/sbin/alexandria-object-share-ready`. The share is the dedicated
100 GiB Synology NFS export, mounted at `/srv/garage-backup` with
`vers=4.1,_netdev,hard,noatime,nofail`; an empty mountpoint stays `root:root`
mode `0000`. If the share is absent or mounted from an unexpected source, the
run fails and writes nothing to the system disk.

For each bucket in `object_store_apps`, the run:

1. Records the UTC start time, then lists every object and its size through S3
   using the read-only Garage key `alexandria-backup`. The key's secret is read
   from Garage at run time and passed to rclone only in its environment.
2. If the bucket is empty and its newest snapshot contains files, fails that
   bucket and takes no snapshot. `--allow-empty <bucket>` allows one run.
3. Runs `rclone sync --use-server-modtime` into
   `/srv/garage/mirror/<bucket>/objects/`.
4. Checks that every listed object is in the mirror at its listed size. A
   missing or different object is tolerated only when a fresh bucket listing
   shows that it was deleted or replaced; otherwise it takes no snapshot. This
   catches names ending in `/` that rclone skips.
5. Runs `restic backup .` from `/srv/garage/mirror/<bucket>` with host `obj01`,
   tag `bucket=<bucket>`, `--time` set to the recorded start time, and
   `--retry-lock 5m`. The snapshot includes the `objects` directory, so a bucket
   that has always been empty is backed up normally.

A failure in one bucket takes no snapshot for that bucket, does not stop the
other buckets, and makes the run exit non-zero. Apps removed from
`object_store_apps` are no longer backed up, and their snapshots stay.

The restic repository is `/srv/garage-backup/restic`. The playbook creates it
only when that directory is absent or empty; an existing repository is opened
and the playbook stops if the password in
`/etc/alexandria/object-restic-password` is wrong. Ambiguous non-empty contents
stop the playbook without modification. The password comes from
`vault_object_store_restic_password` in Ansible Vault and the recovery bundle.
Without it the backups are unreadable.

Snapshot times are UTC. A snapshot's recorded time is when its sync started,
so every object written before that time and not since deleted is in it. S3
metadata such as content type is not preserved; Mouseion stores none, and an
app that needs S3 metadata must raise that before it is admitted.

Prerequisites and authoritative inputs:

- `obj01` commissioned through [G1](provisioning.md#g1-create-the-vm) through
  [G6](provisioning.md#g6-app-buckets-and-keys).
- The Synology share and its server and path in
  `object_store_backup_share_server` and `object_store_backup_share_path`.
- `vault_object_store_restic_password` in Ansible Vault and the recovery bundle.

Apply the playbook as in [G4](provisioning.md#g4-tls).

Expected observation: the timer is active with a 15-minute schedule;
`/etc/alexandria/object-restic-password` is `root:root` mode `0600`; the
backup key has only read permission on each app bucket; the first run creates
snapshots and the second run reports `changed=0`; no backup secret appears in
playbook output or process arguments; and a restic snapshot restores the files
byte-identically. A missing share or an emptied bucket fails the run and takes
no snapshot.

Hard stops: a missing or empty share server or path, an ambiguous repository
directory, a repository that cannot be opened with the configured password, a
missing restic password, an incomplete mirror copy, or a bucket emptied since
its newest snapshot without `--allow-empty`. Never delete or overwrite a
repository or snapshot to continue.

Rollback: restore the previous `vault_object_store_restic_password` if the
password was recorded incorrectly and rerun the playbook only when the
repository opens with it. If the repository is damaged or its password is lost,
stop and rebuild it by hand only after preserving the old share contents; do
not reuse the directory.

Retained evidence: record the run result, bucket names, snapshot IDs and times,
and any `--allow-empty` use under `docs/evidence/`; never include the restic
password, backup key secret, or snapshot data.
