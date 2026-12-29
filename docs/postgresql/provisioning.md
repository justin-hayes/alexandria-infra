# PostgreSQL provisioning procedures

Run everything from the trusted control machine. Ansible applies `P2` to `P8`
through `ansible/playbooks/database.yml`; the settings below are its contract.

## P0: prerequisites

- Proxmox has at least 4 GiB of RAM and 82 GiB of `local-lvm` space to spare.
- `192.168.0.15` is unused and outside the router's DHCP range.
- The Synology share from [B1](backup-and-recovery.md#b1-pgbackrest) exists.
- Bitwarden's `mouseion` project holds the two passwords from [P7](#p7-passwords).

Hard stop: any item is false. Do not create the VM first and resolve it later.

## P1: create the VM

OpenTofu owns `db01` (`DATA-01`, `DATA-03`): 2 vCPUs, 4 GiB RAM, a 32 GiB system
disk on `scsi0`, a 50 GiB data disk on `scsi1`, `192.168.0.15/24`, start on boot,
and the provider's `protection = true`, which makes Proxmox refuse to remove the
VM or its disks.

Expected observation: `tofu plan` adds only `db01` and changes no other VM.

Hard stop: the plan replaces, changes, or destroys any existing VM.

Then apply the Standalone VM baseline to it:

```bash
cd ansible
ansible-playbook playbooks/site.yml --limit 192.168.0.15
```

## P2: prepare the data disk

The disk is ext4, labelled `pgdata`, mounted at `/srv/pgdata` by UUID with
`defaults,nodev,nosuid,nofail` (`DATA-03`). It is not encrypted (ADR 0004 §6).

Ansible formats the disk only when all of these hold: it is the `scsi1` device,
it is exactly 50 GiB, `wipefs -n` finds no signature, and it is not mounted. If
it already carries the `pgdata` label, Ansible mounts it and never formats it.
Anything else is a hard stop.

PostgreSQL's unit gets a drop-in so an absent disk stops the database instead of
starting an empty one, and so the LAN address exists before it binds:

```ini
[Unit]
RequiresMountsFor=/srv/pgdata
Wants=network-online.target
After=network-online.target
```

## P3: install PostgreSQL 19

Install `postgresql-19` and `pgbackrest` from the PostgreSQL apt repository
(`DATA-01`). Generate the `en_US.UTF-8` locale first, because Mouseion's database
uses it. Stop Debian's automatic cluster creation with `create_main_cluster =
false` in `/etc/postgresql-common/createcluster.conf`, then:

```bash
pg_createcluster 19 main --datadir=/srv/pgdata/19/main --locale=en_US.UTF-8
```

Expected observation: `pg_lsclusters` shows `19 main 5432 online` with that data
directory, and `SHOW data_checksums` is `on`.

Unattended upgrades cover Debian's repositories only, so PostgreSQL changes only
when an operator [upgrades it](operations.md#minor-upgrade).

## P4: PKI

A private CA shared by PostgreSQL and the object store signs one server
certificate per service per year (`DATA-06`). Sign on the control machine with
`scripts/issue-postgresql-certificate.sh`; the CA private key lives in Ansible
Vault and never reaches `db01` or `obj01`. The harness, commissioning, and every
renewal use the same script.

| Item | Location |
| --- | --- |
| Public CA certificate | `ansible/files/postgresql-ca.crt`, committed |
| CA private key | Ansible Vault, `vault_postgresql_ca_key` |
| PostgreSQL server certificate | Ansible Vault, `vault_postgresql_server_cert` |
| PostgreSQL server private key | Ansible Vault, `vault_postgresql_server_key` |
| Object store server certificate | Ansible Vault, `vault_object_store_server_cert` |
| Object store server private key | Ansible Vault, `vault_object_store_server_key` |

Create the CA and issue the PostgreSQL server certificate, keeping both
directories outside the repository:

```bash
scripts/issue-postgresql-certificate.sh init-ca --out /path/to/postgresql-ca
scripts/issue-postgresql-certificate.sh issue \
  --ca-dir /path/to/postgresql-ca --out /path/to/postgresql-server
```

`init-ca` creates an EC P-256 CA valid for ten years, writing `ca.key` and
`ca.crt` in `--out`. `issue` creates an EC P-256 server key and a 365-day
certificate, writing `server.key` and `server.crt` in `--out` and keeping the
serial in `ca.srl` in the CA directory. Both directories are created with mode
`0700`. The script refuses output and CA directories inside the repository,
never overwrites existing files, and never prints a private key. `--name` and
`--address` override the defaults `postgres.infra.justinhayes.me` and
`192.168.0.15`. The same CA and script issue the object store certificate for
`s3.infra.justinhayes.me` at `192.168.0.16`; see
[G4](../garage/provisioning.md#g4-tls).

- CA certificate: `CA:TRUE`, `keyCertSign`, and `cRLSign`; commit only the public
  certificate at `ansible/files/postgresql-ca.crt`.
- PostgreSQL server certificate: `CA:FALSE`, `digitalSignature`, `serverAuth`,
  and Subject Alternative Names `DNS:postgres.infra.justinhayes.me` and
  `IP:192.168.0.15`.
- Object store server certificate: `CA:FALSE`, `digitalSignature` and
  `serverAuth`, and Subject Alternative Names `DNS:s3.infra.justinhayes.me` and
  `IP:192.168.0.16`.
- PostgreSQL key on `db01`: EC P-256, mode `0600`, owner `postgres`.
- Object store key on `obj01`: EC P-256, mode `0600`, owner `root`.
- Files on `db01`: `/etc/postgresql/19/main/server.crt` and `server.key`.
- Files on `obj01`: `/etc/ssl/alexandria/object-store.crt` and
  `object-store.key`.

Hard stop: a private key is written inside the repository.

## P5: server configuration

Every network connection requires TLS and SCRAM-SHA-256 (`DATA-04`), and the
server caps connections at 50 (`DATA-07`). In
`/etc/postgresql/19/main/conf.d/alexandria.conf`:

```conf
listen_addresses = 'localhost,192.168.0.15'
max_connections = 50
shared_buffers = 1GB
effective_cache_size = 3GB
ssl = on
ssl_cert_file = '/etc/postgresql/19/main/server.crt'
ssl_key_file = '/etc/postgresql/19/main/server.key'
ssl_min_protocol_version = 'TLSv1.2'
password_encryption = 'scram-sha-256'
wal_level = replica
archive_mode = on
archive_command = 'pgbackrest --stanza=main archive-push %p'
archive_timeout = 300
```

`pg_hba.conf` starts with these lines and holds no other rule than the client
lines from [P8](#p8-client-admission). The `postgres` administrator therefore has
no TCP login.

```conf
local   all   postgres   peer
local   all   all        peer
```

Expected observation: `ss -ltn` shows port 5432 on loopback and `192.168.0.15`
only, and `pg_hba_file_rules` reports no error.

## P6: app databases and logins

Each app gets one login that owns one App database (`DATA-07`). For Mouseion:

```sql
CREATE ROLE mouseion LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  NOBYPASSRLS CONNECTION LIMIT 20;
CREATE DATABASE mouseion OWNER mouseion;
REVOKE ALL ON DATABASE mouseion FROM PUBLIC;

CREATE ROLE mouseion_readonly LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
  NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 5;
GRANT pg_read_all_data TO mouseion_readonly;
GRANT CONNECT ON DATABASE mouseion TO mouseion_readonly;
ALTER ROLE mouseion_readonly SET default_transaction_read_only = on;

\connect mouseion
ALTER SCHEMA public OWNER TO mouseion;
```

Mouseion's pool is capped at 10 in its own configuration. The role allows 20 so
that a restart, a migration, or an operator command can overlap the running pool.

`pg_read_all_data` applies in every database, so the read-only login is contained
by `CONNECT` and `pg_hba.conf`. Every App database must revoke `PUBLIC`.

Hard stop: a login is a superuser, or a migration requires one. Fix the
migration, not the role. `pgcrypto` is a trusted extension, so the owner can
create it.

## P7: passwords

Bitwarden is authoritative (`DATA-08`). The `mouseion` project holds:

| Bitwarden key | Login |
| --- | --- |
| `mouseion.database.password` | `mouseion` |
| `mouseion.database-readonly.password` | `mouseion_readonly` |

Generate each with `openssl rand -hex 32`, which needs no escaping in a
connection URL. Ansible reads them with the `mouseion` machine account using
`no_log: true` and sets the role passwords. The cluster consumes the first
through `ExternalSecret mouseion-database`. Until the ADR 0013 §5 retirement,
the stopped Compose way back on dev01 holds a copy too (see
[password rotation](operations.md#password-rotation)).

Hard stop: a key is absent. Never invent a local password.

## P8: client admission

Admission is one firewall rule per exact client address and one `pg_hba.conf`
line per address, database, and login tuple (`DATA-04`). dev01 has both logins;
the three Nodes have the `mouseion` login only (ADR 0013 §1):

```bash
ufw allow from 192.168.0.100 to 192.168.0.15 port 5432 proto tcp comment 'dev01'
ufw allow from 192.168.0.10 to 192.168.0.15 port 5432 proto tcp comment 'node01'
ufw allow from 192.168.0.11 to 192.168.0.15 port 5432 proto tcp comment 'node02'
ufw allow from 192.168.0.12 to 192.168.0.15 port 5432 proto tcp comment 'node03'
```

```conf
hostssl mouseion mouseion          192.168.0.100/32 scram-sha-256
hostssl mouseion mouseion_readonly 192.168.0.100/32 scram-sha-256
hostssl mouseion mouseion          192.168.0.10/32 scram-sha-256
hostssl mouseion mouseion          192.168.0.11/32 scram-sha-256
hostssl mouseion mouseion          192.168.0.12/32 scram-sha-256
```

Every client uses `postgres.infra.justinhayes.me` (`DATA-05`). The platform maps
it in cluster Pods. On dev01, `/etc/hosts` maps it for operator tools, and the
stopped Compose way back maps it for itself.
Docker rewrites container traffic to dev01's address, so any container on dev01
can reach the port; the password is what separates them. On the Nodes, Pod
traffic leaves with the Node's address, which is why the Node addresses, not
Pod addresses, are admitted (ADR 0013 §1). The read-only login stays on dev01;
only dev01's `mouseion` login admission ends with Compose (ADR 0013 §5).

Expected observation from dev01 (after the ADR 0013 §5 retirement, use
`user=mouseion_readonly`, the only login dev01 keeps):

```bash
psql "host=postgres.infra.justinhayes.me dbname=mouseion user=mouseion sslmode=verify-full sslrootcert=postgresql-ca.crt" -c 'select 1'
```

From each Node, the same check succeeds with the `mouseion` login over
`sslmode=verify-full`; `mouseion_readonly` is refused and the same command fails
with `sslmode=disable`. Talos Nodes have no shell or SSH, so run the check as a
temporary `kubectl` Pod in namespace `mouseion`, pinned to each Node in turn.
The Pod carries the chart's web labels so cluster policy admits it, and never
starts the Mouseion web server:

```bash
for node in node01 node02 node03; do
  kubectl --context alexandria-talos -n mouseion delete pod database-node-check \
    --ignore-not-found
  kubectl --context alexandria-talos -n mouseion apply -f - <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: database-node-check
  namespace: mouseion
  labels:
    app.kubernetes.io/name: mouseion
    app.kubernetes.io/component: web
spec:
  restartPolicy: Never
  serviceAccountName: mouseion
  automountServiceAccountToken: false
  nodeName: $node
  hostAliases:
    - ip: "192.168.0.15"
      hostnames:
        - postgres.infra.justinhayes.me
  securityContext:
    runAsNonRoot: true
    runAsUser: 65532
    runAsGroup: 65532
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: psql
      image: postgres:19
      imagePullPolicy: IfNotPresent
      env:
        - name: PGPASSWORD
          valueFrom:
            secretKeyRef:
              name: mouseion-database
              key: password
        - name: PGCONNECT_TIMEOUT
          value: "5"
      command:
        - psql
        - -X
        - -Atq
        - -v
        - ON_ERROR_STOP=1
        - -c
        - select 1
        - "host=postgres.infra.justinhayes.me dbname=mouseion user=mouseion sslmode=verify-full sslrootcert=/etc/mouseion/ca/ca.crt"
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      volumeMounts:
        - name: ca
          mountPath: /etc/mouseion/ca
          readOnly: true
  volumes:
    - name: ca
      configMap:
        name: alexandria-ca
        items:
          - key: ca.crt
            path: ca.crt
EOF
  kubectl --context alexandria-talos -n mouseion wait \
    --for=jsonpath='{.status.phase}'=Succeeded pod/database-node-check --timeout=90s
  kubectl --context alexandria-talos -n mouseion logs pod/database-node-check
  kubectl --context alexandria-talos -n mouseion delete pod database-node-check
done
```

Expected observation: each Pod reaches phase `Succeeded`, its log prints `1`,
and `user=mouseion_readonly` in place of `user=mouseion` is refused at
`pg_hba.conf`. Port 5432 is closed to every other LAN address.

Rerunning `ansible/playbooks/database.yml` applies admission changes by updating
the firewall and reloading `pg_hba.conf`; PostgreSQL does not restart, so live
connections stay up.

Rollback: remove the Node entry from `postgresql_clients` in
`ansible/group_vars/database.yml`, rerun `ansible-playbook playbooks/database.yml`
from `ansible/`, and repeat the Node check. Expected observation: the Pod's
connection fails and port 5432 is refused from that Node. Reapply by restoring
the entry and rerunning the playbook.

Hard stop: any `host` rule, `trust` rule, or address range.

## P9: unattended start

Reboot `db01`. Within five minutes, without anyone logging in, `P8`'s check
passes from dev01 and the Healthchecks.io check is green (ADR 0004 §6).
