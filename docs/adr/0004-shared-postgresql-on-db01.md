# One shared PostgreSQL server on a dedicated VM, `db01`

**Status: partly superseded by [ADR 0006](0006-retire-services01.md) §3.** `services01` is no longer the intended home for Garage. The rest of this record stands.

Mouseion's database runs as a superuser-owned Compose container on dev01 with no scheduled backup, and other apps will need PostgreSQL too. We run one PostgreSQL 19 server on a Standalone VM that does nothing else, and move Mouseion to it before Mouseion moves to k3s. This replaces the placement chosen in [#43](https://github.com/justin-hayes/alexandria-infra/issues/43): PostgreSQL 17 on `services01`, for Mouseion alone, reachable only from the Nodes.

## Decision

### §1 Dedicated VM

`db01` (`192.168.0.15`) runs PostgreSQL and its backup and monitoring tools, and no other service. It shares the Proxmox failure domain with every other VM and is not highly available.

### §2 One server, one database per app

Each app gets an **App database** owned by its own non-superuser login. Server-wide names (host, certificate, backup stanza) never carry an app's name. Point-in-time recovery rewinds every app, so recovering one app means restoring to a scratch cluster and copying its database back.

### §3 PostgreSQL 19 from the PostgreSQL apt repository

Mouseion already runs 19. Debian 13's own 17 would be an unsupported downgrade. The major version is pinned.

### §4 One verified name for every client

Clients connect to `postgres.infra.justinhayes.me` with `sslmode=verify-full` against a private CA. The name has no public DNS record: each client environment maps it to an address. It names the service, not the VM, so recovery can move it.

### §5 Clients are admitted one at a time

dev01 is the first client. The firewall and `pg_hba.conf` admit exact addresses for exact databases. Admitting the Nodes is separate, later work. Development and test databases stay off `db01`.

### §6 No disk encryption on `db01`; encrypted backups

`db01` starts unattended after a power cut. A LUKS disk that waits for an operator would keep every app down. The cost is that someone who steals the Proxmox disk can read the data. Backups leave the host, so they stay encrypted.

### §7 Recovery is proven before cutover

The objectives stay at no more than 15 minutes of lost commits and restoration within eight hours, using pgBackRest to Synology. No app moves to `db01` until a restore from its backups has succeeded.

## Considered Options

- **PostgreSQL on `services01`** (the #43 decision): dropped. The VM was chosen because it existed. Sharing it couples the database's reboots, disk and recovery to other services, and `services01` is now the intended home for Garage.
- **One server process per app**: rejected. It isolates recovery and upgrades, but multiplies backups, certificates and monitoring for small databases.
- **Waiting for `PlatformReady`**: rejected. Mouseion's data would stay without scheduled backups in the meantime.
- **LUKS with manual unlock** (the #43 decision): dropped for the reason in §6.
- **PostgreSQL inside k3s**: still rejected. A cluster rebuild must not involve the database.
