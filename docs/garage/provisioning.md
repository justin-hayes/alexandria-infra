# Garage provisioning procedures

Run everything from the trusted control machine.

## G1: create the VM

Prerequisites:

- Proxmox has at least 2 GiB of RAM and 82 GiB of `local-lvm` space to spare,
  bringing assigned VM memory from 52 to 54 of 62 GiB.
- `192.168.0.16` is unused and outside the router's DHCP range.

Hard stop: any item is false. Do not create the VM first and resolve it later.

OpenTofu owns `obj01` (`OBJ-01`, ADR 0007 §1): the **Object store VM**
(`obj01`) with 1 vCPU, 2 GiB RAM, a 32 GiB system disk on `scsi0`, a 50 GiB
`local-lvm` data disk on `scsi1`, `192.168.0.16/24`, start on boot, and the
provider's `protection = true`, which makes Proxmox refuse to remove the VM or
its disks. The VM module needs no change: the bpg/proxmox provider defaults
`on_boot = true`, so start on boot is satisfied without a setting in the module.
Its guarded data disk comes in G2.

Expected observation: `tofu plan` adds only `obj01` and changes no other VM.

Hard stop: the plan replaces, changes, or destroys any existing VM.

Then apply the Standalone VM baseline to it:

```bash
cd ansible
ansible-playbook playbooks/site.yml --limit 192.168.0.16
```

## G2: prepare the data disk

The data disk is ext4, labelled `garage`, mounted at `/srv/garage` by UUID with
`defaults,nodev,nosuid,nofail` (`OBJ-03`). It is not encrypted (ADR 0007 §1,
ADR 0004 §6).

Ansible formats the disk only when all of these hold: it is the `scsi1` device,
it is exactly 50 GiB, `wipefs` finds no signature, and it is not mounted. If it
already carries the `garage` label, Ansible mounts it and never formats it.
Anything else is a hard stop.

The guard `/usr/local/sbin/alexandria-garage-disk-check` verifies the mount,
filesystem, device, label, and UUID. Garage's systemd drop-in requires the
mount, waits for the network, and runs the guard as root before starting, so a
missing disk keeps Garage stopped instead of letting it create an empty store.

## G3: install Garage

`ansible/playbooks/object-store.yml` installs pinned Garage v2.6.0 from the
upstream static binary, verifies its SHA-256, runs it as the `garage` system
user under `garage.service` with `garage server --single-node`, and creates the
single-node layout (`OBJ-04`). The same playbook reconciles the TLS proxy,
client firewall rules, app buckets and keys, expiry, backups, and health check
described in [G4](#g4-tls) through [G7](#g7-expire-files-by-age) and
[K1](backup-and-recovery.md#k1-backups) through
[K3](backup-and-recovery.md#k3-five-minute-health-check).

Prerequisites and authoritative inputs:

- `obj01` from [G1](#g1-create-the-vm) and its data disk from
  [G2](#g2-prepare-the-data-disk); the first playbook run prepares the disk.
- The object store server certificate and key from [G4](#g4-tls) steps 1–2,
  stored in Ansible Vault as `vault_object_store_server_cert` and
  `vault_object_store_server_key`, and the committed public CA at
  `ansible/files/postgresql-ca.crt`.
- The Synology backup share and its server and export path in
  `object_store_backup_share_server` and `object_store_backup_share_path` in
  `ansible/group_vars/object_store.yml`, and
  `vault_object_store_restic_password` in Ansible Vault and the recovery
  bundle, as in [K1](backup-and-recovery.md#k1-backups).
- The Healthchecks.io ping URL in `vault_object_store_healthchecks_url`, as in
  [K3](backup-and-recovery.md#k3-five-minute-health-check).
- The desired `object_store_apps` entries in
  `ansible/group_vars/object_store.yml`, each app's token in Ansible Vault
  under its `token_var`, and each app's key ID and secret in Bitwarden Secrets
  Manager. The shipped `mouseion` entry requires
  `vault_bitwarden_mouseion_machine_account_token`,
  `mouseion.object-store.access-key-id`, and
  `mouseion.object-store.secret-access-key`, as in
  [G6](#g6-app-buckets-and-keys).
- The control machine with this repository, `openssl`, the `bws` CLI, Ansible
  Vault access, Bitwarden access, and access to apply
  `ansible/playbooks/object-store.yml`.

Prepare those inputs in the order above before the first run; the playbook's
pre-tasks refuse to start without them. Then run it from the control machine:

```bash
cd ansible
ansible-playbook playbooks/object-store.yml --limit 192.168.0.16
```

The later sections [G4](#g4-tls) through [G7](#g7-expire-files-by-age) and
[K1](backup-and-recovery.md#k1-backups) through
[K3](backup-and-recovery.md#k3-five-minute-health-check) state what each part
configures, its expected observation, and its checks; changes to any input are
applied by rerunning this same command.

`/etc/garage.toml` sets metadata in `/srv/garage/meta`, data in
`/srv/garage/data`, SQLite metadata, replication factor 1, metadata and data
flushing on, a six-hour metadata snapshot interval, region `garage`, S3 on
`127.0.0.1:3900`, and RPC on `127.0.0.1:3901`. No admin HTTP API is enabled.
The RPC secret is generated once on `obj01` and readable only by `garage` and
root. The unit requires the data disk mount, waits for the network, and runs
`/usr/local/sbin/alexandria-garage-disk-check` as root before starting.

Expected observation: `systemctl is-active garage.service` is `active`,
`garage health` exits 0, and a second run of the playbook reports `changed=0`.
No Garage port answers from another host.

Hard stops: a checksum mismatch, an absent or unrecognized data disk, or a
failed guard. Do not start Garage against a different disk. If the checksum does
not match, stop and verify the release before retrying.

Upgrading is in [operations.md](operations.md#upgrading-garage).

## G4: TLS

`nginx` from Debian terminates TLS for the S3 name (`OBJ-05`, ADR 0007 §3).
The same private CA as PostgreSQL signs a one-year certificate for
`s3.infra.justinhayes.me` and `192.168.0.16`; the CA private key lives in Ansible
Vault as `vault_postgresql_ca_key` and never reaches `obj01`.

Prerequisites and authoritative inputs:

- The CA directory outside the repository from
  [P4](../postgresql/provisioning.md#p4-pki), holding `ca.key`, `ca.crt`, and
  `ca.srl`.
- The control machine with this repository, `openssl`, Ansible Vault access,
  and access to apply `ansible/playbooks/object-store.yml`.

Complete steps 1 and 2 before the first playbook run in
[G3](#g3-install-garage); step 3 applies the same playbook for the first and
any later certificate change.

1. Issue the server certificate from that CA into a fresh, empty directory
   outside the repository:

   ```bash
   scripts/issue-postgresql-certificate.sh issue \
     --ca-dir /path/to/postgresql-ca --out /path/to/object-store-server \
     --name s3.infra.justinhayes.me --address 192.168.0.16
   ```

   The script does not change. `server.crt` and `server.key` are written with
   mode `0600` on the key and never printed.
2. Store `server.crt` and `server.key` in Ansible Vault as
   `vault_object_store_server_cert` and `vault_object_store_server_key`. Never
   commit or print the private key, and remove the temporary directory after
   storing both values.
3. Apply the playbook:

   ```bash
   cd ansible
   ansible-playbook playbooks/object-store.yml --limit 192.168.0.16
   ```

   The playbook installs nginx, removes its default site, and listens only on
   `192.168.0.16:443` with TLS 1.2 or later and no port 80. It proxies to
   `127.0.0.1:3900`, passes `Host` unchanged with `$http_host`, sets no upload
   limit (`client_max_body_size 0`), turns request and response buffering off,
   sets read and send timeouts to 300 seconds, and turns the access log off. It
   installs the certificate and a `root:root` mode-`0600` key, installs the
   public CA at `/usr/local/share/ca-certificates/alexandria-ca.crt`, and
   refreshes the system trust store. It enables
   `alexandria-object-store-hosts.service`, which maps
   `s3.infra.justinhayes.me` to `192.168.0.16` in `obj01`'s `/etc/hosts` and
   restores that line at boot if it is missing or wrong. A systemd drop-in
   makes nginx wait for `network-online.target`. A changed certificate reloads
   nginx and does not restart Garage.
4. Verify from dev01, from the root of this repository, with the name mapped
   to `192.168.0.16` and the public CA committed at
   `ansible/files/postgresql-ca.crt`. Define the functions in step 0 of
   [K6's test restore](backup-and-recovery.md#test-restore), then:

   ```bash
   tls_check() {
     openssl s_client -connect s3.infra.justinhayes.me:443 \
       -CAfile ansible/files/postgresql-ca.crt \
       -verify_hostname s3.infra.justinhayes.me \
       -verify_return_error </dev/null
   }
   with_dev01_admitted tls_check
   ```

   dev01 is admitted until the ADR 0013 §5 retirement, and the guard leaves that
   admission as it is. After it, the guard admits dev01 for the check only, and
   removes it when the check ends, also when it fails. It must then print that
   port 443 is closed; after any `STOP`, run `remove_dev01` until it does.

   Expected observation: the handshake succeeds, the chain verifies to the
   committed CA (`Verify return code: 0 (ok)`), the hostname matches, and the
   served certificate expires more than 30 days out. A signed S3 request to
   `https://s3.infra.justinhayes.me` succeeds with the CA and fails without it,
   and port 80 is closed.

Hard stops: a missing `vault_object_store_server_cert` or
`vault_object_store_server_key`, a certificate and key that do not match, a
private key written inside the repository, or verification failing. Never
disable verification or lower TLS below 1.2; issue a new certificate into a
fresh directory.

Rollback: restore the previous `vault_object_store_server_cert` and
`vault_object_store_server_key` in Ansible Vault, rerun
`ansible/playbooks/object-store.yml`, and repeat the verification. Renewal is in
[operations.md](operations.md#certificate-renewal).

Retained evidence: record the certificate serial, expiry, commands run, and
verification result under `docs/evidence/`; never include private keys or
Ansible Vault values.

## G5: client admission

The firewall admits each listed exact client address to port 443 (`OBJ-05`,
ADR 0007 §3). Access to a bucket is decided by its key, not the client address.

`object_store_apps` in `ansible/group_vars/object_store.yml` lists each app and
its `clients`, each an entry with `name` and an exact IPv4 `address`; an
optional `/32` is accepted. It ships one entry, `mouseion`, with four clients:
`dev01` at `192.168.0.100`, and the three Nodes `node01` at `192.168.0.10`,
`node02` at `192.168.0.11`, and `node03` at `192.168.0.12`, matching
`talos_nodes` in `ansible/group_vars/all/vars.yml`. The Nodes are clients
because Pod traffic leaves the cluster with the Node's address (ADR 0013 §1);
Mouseion runs on the cluster, and `dev01` stays a client, for the stopped
Compose way back, until it is retired (ADR 0013 §5); after that the list holds
only the Nodes. The playbook generates rules equivalent to:

```bash
ufw allow from 192.168.0.100 to 192.168.0.16 port 443 proto tcp comment 'dev01'
ufw allow from 192.168.0.10 to 192.168.0.16 port 443 proto tcp comment 'node01'
ufw allow from 192.168.0.11 to 192.168.0.16 port 443 proto tcp comment 'node02'
ufw allow from 192.168.0.12 to 192.168.0.16 port 443 proto tcp comment 'node03'
```

It removes stale rules for the same destination and port while leaving
unrelated firewall rules in place.

Prerequisites and authoritative inputs:

- The baseline firewall from [G1](#g1-create-the-vm) is enabled.
- The desired `object_store_apps` list is in
  `ansible/group_vars/object_store.yml`.

Apply the playbook as in [G4](#g4-tls).

Expected observation: from each listed client (the Nodes, and `dev01` until its
retirement) port 443 answers and port 80 is closed; an address not listed receives no answer; removing a client from the
list closes port 443 to it on the next run; and a second run reports
`changed=0`.

From each Node, the S3 endpoint answers with the `mouseion` app key over
verified TLS. Talos Nodes have no shell or SSH, so run the check with the pinned
Mouseion web image by digest and its `wait-s3` argument in a temporary `kubectl`
Pod in namespace `mouseion`, pinned to each Node in turn. The Pod carries the
chart's web labels so cluster policy admits it, and never starts the Mouseion
web server. From an `alexandria-platform` checkout, read `web.digest` from
`workloads/mouseion/release.yaml` and `web.objectStore.accessKeyId` from
`workloads/mouseion/values.yaml`:

```bash
PLATFORM=/path/to/alexandria-platform
WEB_DIGEST=$(python3 -c \
  'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["web"]["digest"])' \
  "$PLATFORM/workloads/mouseion/release.yaml")
WEB_IMAGE="ghcr.io/justin-hayes/mouseion/web@$WEB_DIGEST"
ACCESS_KEY_ID=$(python3 -c \
  'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["web"]["objectStore"]["accessKeyId"])' \
  "$PLATFORM/workloads/mouseion/values.yaml")
for node in node01 node02 node03; do
  kubectl --context alexandria-talos -n mouseion delete pod s3-node-check \
    --ignore-not-found
  kubectl --context alexandria-talos -n mouseion apply -f - <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: s3-node-check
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
    - ip: "192.168.0.16"
      hostnames:
        - s3.infra.justinhayes.me
  securityContext:
    runAsNonRoot: true
    runAsUser: 65532
    runAsGroup: 65532
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: wait-s3
      image: "$WEB_IMAGE"
      imagePullPolicy: IfNotPresent
      args: ["wait-s3"]
      env:
        - name: MOUSEION_S3_ENDPOINT
          value: "https://s3.infra.justinhayes.me"
        - name: MOUSEION_S3_BUCKET
          value: "mouseion"
        - name: MOUSEION_S3_REGION
          value: "garage"
        - name: MOUSEION_S3_ACCESS_KEY_ID
          value: "$ACCESS_KEY_ID"
        - name: MOUSEION_S3_SECRET_ACCESS_KEY
          valueFrom:
            secretKeyRef:
              name: mouseion-object-store
              key: secret-access-key
        - name: AWS_CA_BUNDLE
          value: "/etc/mouseion/ca/ca.crt"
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
    --for=jsonpath='{.status.phase}'=Succeeded pod/s3-node-check --timeout=90s
  kubectl --context alexandria-talos -n mouseion logs pod/s3-node-check
  kubectl --context alexandria-talos -n mouseion delete pod s3-node-check
done
```

Expected observation: each Pod reaches phase `Succeeded` and exits 0, proving
the `mouseion` bucket answers over verified TLS with the app key.

Rollback: remove the Node's `clients` entry from the `mouseion` entry in
`ansible/group_vars/object_store.yml`, rerun
`ansible-playbook playbooks/object-store.yml --limit 192.168.0.16` from
`ansible/`, and repeat the Node check. Expected observation: the Pod fails and
port 443 gives no answer from that Node. Reapply by restoring the client entry
and rerunning the playbook; removing a client leaves its bucket, key, and
objects in place.

Hard stops: address ranges, hostnames, wildcards, incomplete or invalid
addresses, `0.0.0.0`, and `255.255.255.255` are refused. Never admit an address
range or hostname.

Retained evidence: record the admission run result under `docs/evidence/`;
never include secret material.

## G6: app buckets and keys

Each entry in `object_store_apps` gives one app a private **App bucket** and
key on `obj01` (`OBJ-06`, ADR 0007 §2). An entry has:

- `name`: a unique non-empty app name.
- `bucket`: a unique bucket name of lowercase letters, digits, and hyphens
  (`^[a-z0-9][a-z0-9-]{1,62}$`, at most 55 characters so the
  `<bucket>-restore` recovery alias fits Garage's 63-character alias limit),
  never ending in `-restore`, which restores use.
- `max_size_gib`: a whole number of GiB, at least 1.
- `token_var`: the Ansible Vault variable holding the app's Bitwarden
  machine-account token.
- `access_key_id_key` and `secret_access_key_key`: the Bitwarden secret names
  for the app's key ID and secret.
- `clients`: the exact client addresses admitted by [G5](#g5-client-admission).
- `retired_access_key_ids`: an optional list of non-empty key IDs to delete
  after a key rotation.

The shipped entry is `mouseion`: bucket `mouseion`, `max_size_gib: 15`,
`token_var: vault_bitwarden_mouseion_machine_account_token`,
`access_key_id_key: mouseion.object-store.access-key-id`, and
`secret_access_key_key: mouseion.object-store.secret-access-key`.

Prerequisites and authoritative inputs:

- Garage from [G3](#g3-install-garage) and the TLS and client rules from
  [G4](#g4-tls) and [G5](#g5-client-admission).
- The desired `object_store_apps` list in
  `ansible/group_vars/object_store.yml`.
- Each app's token in Ansible Vault under its `token_var`, and its key ID and
  secret in Bitwarden Secrets Manager under the configured key names.

Apply the playbook as in [G4](#g4-tls).

The playbook reads each app's token and key values with the shared Bitwarden
tasks, passes secrets only on standard input, and sets `no_log` on every task
that handles them. It talks to Garage with `garage json-api <endpoint> -` and
sends the JSON payload on standard input, never as command arguments. For each
app it:

1. Looks up the key ID with `GetKeyInfo` and imports it from Bitwarden only if
   it is missing. If the ID already exists with a different secret, the run
   fails and names the app; Garage cannot change an existing key's secret.
2. Creates the bucket if it is missing and sets its size limit (`maxSize`) to
   `max_size_gib`; the playbook owns this limit and preserves any existing
   object-count (`maxObjects`) quota.
3. Grants the key read and write on its own bucket, never owner, and revokes
   any grant on another bucket and any owner grant on its own bucket.
4. Deletes each existing key listed in `retired_access_key_ids`.

The playbook never deletes a bucket or an object. Removing an entry from
`object_store_apps` leaves its bucket, key, and objects in place.

Expected observation: each app's key reads, writes, lists, and deletes in its
own bucket; it receives 403 on every other bucket and on deleting its own
bucket; a write over the size limit receives 403 until the limit is raised; a
drifted grant is corrected; a removed entry keeps its bucket and objects; and
a second run reports `changed=0`.

Hard stops: duplicate app names or buckets, a bucket ending in `-restore`, an
invalid or over-55-character bucket name, a `max_size_gib` that is not a whole
number of at least 1, an empty token variable or Bitwarden key name, a
`retired_access_key_ids` that is not a list of non-empty strings, a missing
Bitwarden value, or an existing key ID with a different secret. Stop and
correct the configuration or Bitwarden entry; never delete a bucket or object to
recover from a mismatch.

Key rotation is in [operations.md](operations.md#key-rotation). Retained
evidence: record the applied entries and the command result under
`docs/evidence/`; never include tokens, key secrets, or Ansible Vault values.

## G7: expire files by age

An app's entry in `object_store_apps` may expire its objects by age
(`OBJ-07`, ADR 0007 §2):

- `expire_after_days`: an optional whole number of at least 1.
- `expire_prefix`: optional, allowed only with `expire_after_days`, and a
  non-empty string used verbatim.

Absent both fields, the app's bucket has no lifecycle rule. The shipped
`mouseion` entry sets neither, so its files never expire by age.

The playbook owns the whole lifecycle configuration of each configured app
bucket. With `expire_after_days` set, it writes exactly one enabled rule with
ID `alexandria-expiry`, expiring objects after that many days, and with the
given prefix filter when `expire_prefix` is set. Without it, it removes any
lifecycle configuration on the bucket, including a rule set by hand.
Garage's command line cannot set these rules, so the playbook uses Debian's
`python3-boto3` against S3 on `127.0.0.1:3900` with region `garage` and
path-style addressing.

The playbook creates or finds a Garage key named `alexandria-management`,
gives it only the owner permission on each app bucket, and reads its secret
from Garage with `GetKeyInfo` (`showSecretKey`) only when needed. The secret
is passed to the inline Python process on standard input as JSON and is never
stored. Each app's own key cannot set or delete its lifecycle rule and
receives 403 when it tries, and the management key receives 403 when it tries
to list objects.

Garage processes expiry once a day, after midnight UTC. An expired object is
removed from the live bucket, but already-taken backup snapshots keep it for
the backup retention period, so deleted data survives in backups for that
period.

Prerequisites and authoritative inputs:

- Garage, the app buckets, and the app keys from
  [G6](#g6-app-buckets-and-keys).
- The desired `object_store_apps` entries in
  `ansible/group_vars/object_store.yml`.
- The control machine with this repository and access to apply
  `ansible/playbooks/object-store.yml`.

Apply the playbook as in [G4](#g4-tls).

Expected observation: reading the bucket lifecycle configuration through S3
returns the single `alexandria-expiry` rule when configured, and no lifecycle
configuration after the fields are removed; a second run reports `changed=0`;
the app's key gets 403 when setting or deleting the rule; the management key
gets 403 when listing objects; and a hand-set rule is removed when
`expire_after_days` is absent. Objects cannot be aged in a test, so
commissioning checks a rule expressed in days on `obj01`.

Hard stops: `expire_after_days` of zero or a fraction, a non-integer value,
or `expire_prefix` without `expire_after_days` (including an empty prefix)
stops the playbook. Stop and correct the entry; never set a rule by hand to
work around a refused value.

Rollback: remove both fields from the entry and apply the playbook to delete
the bucket's lifecycle configuration. Objects already expired are not
restored by removing the rule; restore the bucket through the recovery
procedure if needed.

Retained evidence: record the applied entries, the rule read back through
S3, and the command results under `docs/evidence/`; never include key secrets,
tokens, or Ansible Vault values.
