# PostgreSQL provisioning procedures

These procedures create the single primary PostgreSQL 17 service on
`services01`. They are **not yet applied** (`DATA-12`). Run each step from the
trusted control machine with an encrypted Ansible Vault available; never paste a
secret value into a shell that records history.

Steps `P1` and `P2` require a future Infra change and an explicit maintenance
decision. Steps `P4` through `P8` are owned by Ansible. Step `P9` is owned by
the Reconciled platform and is documented here only as a contract.

## P0: prerequisites

- `services01` (`192.168.0.14`) exists, is reachable, and the runner baseline is
  healthy per [runner operations](../runner-operations.md).
- The trusted control machine holds Ansible Vault and the target kubeconfig.
- Bitwarden Secrets Manager has the `mouseion` project and a machine account
  limited to it (`SECRET-01`).
- OpenTofu state is current and no other change is in flight.

Expected observation: `ansible -i ansible/inventory.yml services -m ping` returns
success for all hosts.

Hard stop: any unreachable host, stale OpenTofu state, or unavailable Bitwarden
project. Do not improvise a local password or a second secret authority.

## P1: provision the OpenTofu disk

OpenTofu owns one separate destroy-protected 50 GiB `local-lvm` disk on
`services01` (`DATA-03`). It owns the device and nothing that lives on it.

The intended change extends the `vm` module with an optional second disk
(`scsi1`) enabled only for `services01`, and enables Proxmox protection so the
device cannot be removed by an ordinary destroy:

```hcl
dynamic "disk" {
  for_each = var.data_disk_size == null ? [] : [var.data_disk_size]

  content {
    datastore_id = var.datastore_id
    interface    = "scsi1"
    size         = disk.value
  }
}

lifecycle {
  prevent_destroy = true
}
```

Set `data_disk_size = 50` for `services01` only. Confirm the plan before apply:

```bash
cd tofu
tofu fmt -check -recursive
tofu init -backend=false -input=false
tofu validate
tofu plan -out=postgres-disk.tfplan
```

Expected observation: the plan adds exactly one 50 GiB disk to the `services01`
VM and changes nothing on `node01`-`node03`, `ci01`, or the k3s configuration.

Hard stop: the plan shows a VM replacement, a disk on any other VM, or any
in-place change to an existing disk. Restore the prior declaration and stop
(`BOOT-08`).

Retained evidence: the saved plan, the applied disk path
(`/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1` or the PVE equivalent),
and `lsblk` output showing the new device.

## P2: guarded LUKS2 initialization

Ansible owns guarded LUKS2 initialization, the filesystem, and the mount
(`DATA-03`). The data disk holds `PGDATA` and never uses NFS.

### Guard checks (all must pass)

```bash
DEV=/dev/disk/by-id/<the P1 device id>
ls -l "$DEV"                                  # resolves to a real scsi1 device
blockdev --getsize64 "$DEV"                   # exactly 53687091200 bytes (50 GiB)
lsblk -o NAME,SIZE,TYPE,MOUNTPOINTS "$DEV"
wipefs -n "$DEV"                              # no filesystem, LVM, or RAID signature
pvs; vgs; lvs                                # device is not in any volume group
grep -E "crypttab|fstab" /etc/crypttab /etc/fstab || true
```

The guard fails if the device is the OS disk, is already mounted, carries any
signature, appears in LVM, or is referenced by `fstab` or `crypttab`. Any
signature means an explicit re-provision decision is required and recorded before
proceeding.

### Initialize

Provide the LUKS passphrase from Ansible Vault through a file descriptor, never
on the command line:

```bash
cryptsetup luksFormat --type luks2 --cipher aes-xts-plain64 \
  --key-size 512 --pbkdf argon2id --key-file /run/luks.key "$DEV"
cryptsetup open --key-file /run/luks.key "$DEV" pgdata
mkfs.ext4 -L pgdata /dev/mapper/pgdata
install -d -o postgres -g postgres -m 0700 /srv/pgdata
```

Persist by UUID, not by device name:

```bash
cryptsetup luksUUID "$DEV"        # crypttab UUID
blkid /dev/mapper/pgdata          # filesystem UUID for fstab
```

`/etc/crypttab`: `pgdata UUID=<luks UUID> /run/luks.key luks,discard`
`/etc/fstab`: `UUID=<fs UUID> /srv/pgdata ext4 defaults,nodev,nosuid 0 2`

Expected observation: `cryptsetup status pgdata` reports active with LUKS2 and
argon2id, `findmnt /srv/pgdata` shows the LUKS mapper source, and
`lsblk -f` shows no NFS mount on `PGDATA`.

Hard stop: the device resolves to the wrong VM, the size differs, a signature
exists without a recorded decision, or the passphrase file is world-readable.
Rollback: `umount /srv/pgdata && cryptsetup close pgdata`, revert `fstab` and
`crypttab`, and only then decide whether to re-format.

Retained evidence: `cryptsetup luksDump` (UUID and parameters), `blkid`, mount
options, and a sha256 checksum canary: write `/srv/pgdata/canary` containing a
known string and record its `sha256sum` for later restore comparison.

## P3: install PostgreSQL 17

Ansible owns the PostgreSQL packages and cluster (`DATA-03`).

```bash
apt-get update
apt-get install -y postgresql-common
/usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y
apt-get install -y postgresql-17 postgresql-client-17 postgresql-contrib-17
```

Place the cluster on the encrypted volume and never on the OS disk:

```bash
pg_dropcluster --stop 17 main 2>/dev/null || true
pg_createcluster 17 main --datadir=/srv/pgdata/17/main
sed -i "s/^data_directory.*/data_directory = '\/srv\/pgdata\/17\/main'/" \
  /etc/postgresql/17/main/postgresql.conf
pg_ctlcluster 17 main start
```

Expected observation: `pg_lsclusters` shows `17 main 5432 online` with the
encrypted data directory, and `sudo -u postgres psql -c 'select version()'`
reports PostgreSQL 17.x.

Hard stop: the candidate package is not 17.x, the data directory resolves
outside `/srv/pgdata`, or the cluster cannot start. Do not continue to P4 until
the cluster is online and pinned.

Retained evidence: installed package versions, `pg_lsclusters`, and the resolved
`data_directory`.

## P4: PKI

Ansible owns a private PostgreSQL CA and one annual server certificate
(`DATA-06`). The CA private key and server private key never leave Ansible Vault
and `services01`. **Only the public CA certificate is committed** — to the
platform desired state, for application trust.

Certificate requirements:

- Key: EC P-256 or RSA 3072, server key mode `0600`, owner `postgres`.
- Validity: one year.
- Subject Alternative Names must cover every name a client uses with
  `sslmode=verify-full`, at minimum the stable endpoint
  `postgres.mouseion.svc.cluster.local`, plus `postgres.mouseion.svc`,
  `postgres.mouseion`, and the IP `192.168.0.14`.

```bash
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout /etc/postgresql/17/main/server.key \
  -subj "/CN=postgres.mouseion.svc.cluster.local" \
  -addext "subjectAltName=DNS:postgres.mouseion.svc.cluster.local,DNS:postgres.mouseion.svc,DNS:postgres.mouseion,IP:192.168.0.14" \
  -out /run/server.csr
openssl x509 -req -in /run/server.csr -CA <ca.crt> -CAkey <ca.key> \
  -CAcreateserial -days 365 -copy_extensions copy -out server.crt
chown postgres:postgres server.key server.crt
chmod 600 server.key && chmod 644 server.crt
```

Expected observation: `openssl x509 -in server.crt -noout -text` shows the SAN
set and a `notAfter` one year out; `stat -c '%a %U' server.key` is `600 postgres`.

Hard stop: a SAN is missing, the certificate expires within 30 days, or the
private key is group- or world-readable. Renew through
[operations certificate rotation](operations.md#certificate-rotation).

Retained evidence: the public certificate and `openssl` SAN and `notAfter`
output. Never the CA private key.

## P5: server configuration

Ansible owns the server configuration that enforces TLS, SCRAM, loopback and
`192.168.0.14` listening, exact connectivity, and a 50-connection cap
(`DATA-04`, `DATA-07`).

`/etc/postgresql/17/main/postgresql.conf`:

```conf
listen_addresses = 'localhost,192.168.0.14'
port = 5432
ssl = on
ssl_cert_file = '/etc/postgresql/17/main/server.crt'
ssl_key_file  = '/etc/postgresql/17/main/server.key'
ssl_min_protocol_version = 'TLSv1.2'
password_encryption = 'scram-sha-256'
max_connections = 50
wal_level = replica
archive_mode = on
archive_command = 'pgbackrest --stanza=mouseion archive-push %p'
archive_timeout = 300
```

`/etc/postgresql/17/main/pg_hba.conf` admits TCP only from the three Node
addresses and requires `hostssl` with SCRAM-SHA-256 (PostgreSQL spelling
`scram-sha-256`). The local `postgres` administrator has no TCP login
(`DATA-06`):

```conf
local   all   postgres              peer
local   all   all                   peer
hostssl mouseion mouseion 192.168.0.10/32 scram-sha-256
hostssl mouseion mouseion 192.168.0.11/32 scram-sha-256
hostssl mouseion mouseion 192.168.0.12/32 scram-sha-256
```

Expected observation:

```bash
sudo -u postgres psql -c "show listen_addresses; show ssl; show password_encryption; show max_connections;"
ss -ltnp | grep 5432        # only 127.0.0.1 and 192.168.0.14
sudo -u postgres psql -c "select count(*) from pg_hba_file_rules where error is not null;"
```

`listen_addresses` lists only loopback and `192.168.0.14`; port 5432 binds only
those two addresses; no `pg_hba` rule has an error; and every non-loopback rule
is `hostssl` with `scram-sha-256`.

Hard stop: any `host` (non-TLS) rule, any rule for `0.0.0.0/0`, any trust rule,
or a listener on an unintended address.

Retained evidence: the settings output, the sanitized `pg_hba.conf`, and the
`pg_hba_file_rules` parity check.

## P6: roles and migrations

Ansible owns one least-privilege login (`DATA-07`). It is never a superuser and
owns only its database and schema. The server caps connections at 50; the role
and the application pool each cap at 10.

```sql
CREATE ROLE mouseion LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
  NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 10 PASSWORD :'pw';
CREATE DATABASE mouseion OWNER mouseion;
REVOKE ALL ON DATABASE mouseion FROM PUBLIC;
\connect mouseion
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO mouseion;
```

Pass `:'pw'` from a transient, mode-`0600` file fetched from Bitwarden in `P7`;
prefix the statement with `\set pw` sourced from that file and never from shell
history. Mouseion applies its current embedded application and River migrations
at startup as `mouseion`; set the pgx pool `MaxConns=10` in Mouseion's
configuration.

Expected observation:

```bash
sudo -u postgres psql -c "\du mouseion"
sudo -u postgres psql -d mouseion -c "\dn+"
```

`mouseion` is not superuser, has no role or database creation rights, has
`Connection limit 10`, owns the `mouseion` database and the `public` schema, and
owns nothing else.

Hard stop: `mouseion` is a superuser, has `CREATEDB` or `CREATEROLE`, owns
objects outside its database, or a migration requires superuser. A migration
that needs elevated rights is a defect in the Mouseion artifact, not a reason to
widen the role.

Retained evidence: redacted `\du` and schema ownership output, Mouseion's pool
setting, and the migration log.

Prerequisites: `P5` complete. Rollback: drop the `mouseion` database and role
and re-run from a clean `P6`; never widen the role to recover.

## P7: Bitwarden reconciliation

Bitwarden is authoritative for the database password (`DATA-08`). A second
authority is forbidden.

1. Store the password once in the Bitwarden `mouseion` project under the secret
   key that `SECRET-05` maps to `<namespace>.<target-secret>.<key>`.
2. Ansible fetches it transiently to reconcile the role in `P6`. The task uses
   `no_log: true`; the value never reaches Ansible output, facts, Git, or
   OpenTofu state.
3. ESO reads the same value into the `mouseion` namespace. The public CA from
   `P4` is delivered as the client `sslrootcert` input.

Expected observation: the Ansible run reports `changed` without printing the
value, and `grep -R` over the repo and `tofu/terraform.tfstate` finds no copy of
the password.

Hard stop: the secret key is absent from Bitwarden, or Ansible cannot read it.
Stop; never generate a divergent local password. Rotation follows
[operations password rotation](operations.md#password-rotation).

Retained evidence: the redacted Ansible summary and a successful
`sslmode=verify-full` login, with the value itself never recorded.

Prerequisites: `P6` ready to consume the value. Rollback: restore the previous
Bitwarden value and re-run `P6`; keep only one value in Bitwarden throughout.

## P8: network boundary

Ansible owns the host firewall; the Reconciled platform owns cluster policy
(`DATA-04`). Both must permit only the intended path.

On `services01`, admit TCP 5432 only from the three Node addresses. The runner
baseline already default-denies inbound traffic, so add no inbound rule beyond
these:

```bash
ufw allow from 192.168.0.10 to any port 5432 proto tcp comment 'mouseion web via node01'
ufw allow from 192.168.0.11 to any port 5432 proto tcp comment 'mouseion web via node02'
ufw allow from 192.168.0.12 to any port 5432 proto tcp comment 'mouseion web via node03'
ufw status numbered
```

The platform network policy permits only Mouseion egress to `192.168.0.14:5432`
(`WORKLOAD-09`). It is declared in `alexandria-platform`; do not duplicate or
override it here.

Expected observation: `ufw status` lists exactly the three allow rules above for
5432 and a default deny; no rule admits any other source.

Hard stop: any allow from outside the cluster, any `0.0.0.0/0` rule, or a
cluster policy that permits a namespace other than `mouseion`.

Retained evidence: the sanitized `ufw status` output and the rendered policy
reference.

Prerequisites: `P5` listening on `192.168.0.14`. Rollback: remove the three
allow rules and re-run the runner baseline firewall configuration.

## P9: EndpointSlice contract

The stable in-cluster endpoint is `postgres.mouseion.svc.cluster.local`,
implemented by a platform-owned selectorless Service and EndpointSlice targeting
`192.168.0.14:5432` (`DATA-05`). The platform (`alexandria-platform`) owns and
applies these resources; this procedure only fixes the contract and is **not
applied by this effort** (`DATA-12`).

```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: mouseion
spec:
  ports:
    - name: postgres
      port: 5432
      protocol: TCP
      targetPort: 5432
  # no selector: the endpoint is external to the cluster
---
apiVersion: discovery.k8s.io/v1
kind: EndpointSlice
metadata:
  name: postgres-1
  namespace: mouseion
  labels:
    kubernetes.io/service-name: postgres
addressType: IPv4
ports:
  - name: postgres
    port: 5432
    protocol: TCP
endpoints:
  - addresses:
      - 192.168.0.14
    conditions:
      ready: true
```

- The selectorless Service resolves to exactly one address.
- The EndpointSlice carries exactly one address at a time. Restore cutover
  replaces it; it never holds two addresses.
- The Service is `ClusterIP` only. No `NodePort`, `LoadBalancer`, or selector.
- The connection reaches `192.168.0.14` while `sslmode=verify-full` verifies the
  `postgres.mouseion.svc.cluster.local` SAN from `P4`.

Expected observation from a Node or admitted Pod:

```bash
getent hosts postgres.mouseion.svc.cluster.local
psql "host=postgres.mouseion.svc.cluster.local dbname=mouseion sslmode=verify-full" -c 'select 1'
```

Hard stop: Infra owns or edits these resources, a selector appears, or the
EndpointSlice holds more than one address. Ownership overlap with Ansible fails
validation.

Retained evidence: the rendered Service and EndpointSlice, plus the verified
`sslmode=verify-full` connection when the platform is admitted.

Prerequisites: an admitted `mouseion` namespace and the platform ticket that
owns the endpoint. Rollback: revert the EndpointSlice address per
[backup and recovery B4](backup-and-recovery.md#b4-isolated-restore-and-pitr);
the Service has no other state.

## Rollback and rebuild

Because no step here is applied by this effort, rollback is per step: revert the
Infra change (`P1`), close and wipe the LUKS device (`P2`), stop and remove the
cluster (`P3`), or revert the Ansible configuration (`P4`-`P8`). If datastore or
ownership state becomes ambiguous, rebuild rather than repair (`LIFE-06`), then
restore per [backup and recovery](backup-and-recovery.md).
