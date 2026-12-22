from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from docker_harness import (  # noqa: E402
    NFS_EXPORT_PATH,
    NFS_SHARE_DIRECTORY,
    DockerHarness,
    HttpStub,
    ServerImage,
    require_docker,
)


CERT_NAME = "postgres.infra.justinhayes.me"
TEST_DB = "pgtestdb"
TEST_LOGIN = "pgtest"
TEST_PASSWORD = "pgtest-password"
READONLY_LOGIN = "pgtest_ro"
READONLY_PASSWORD = "pgtest-ro-password"

MOUSEION_DB = "mouseion"
MOUSEION_LOGIN = "mouseion"
MOUSEION_READONLY_LOGIN = "mouseion_readonly"
MOUSEION_PASSWORD = "test-mouseion-pw"
MOUSEION_READONLY_PASSWORD = "test-mouseion-ro-pw"
OTHER_APP = "otherapp"
OTHER_DB = "otherapp"
OTHER_LOGIN = "otherapp"
OTHER_READONLY_LOGIN = "otherapp_readonly"
OTHER_PASSWORD = "test-otherapp-pw"
OTHER_READONLY_PASSWORD = "test-otherapp-ro-pw"
BWS_TEST_TOKEN = "test-bws-token"
BWS_CANARY = "test-bws-canary"
BWS_SERVER_URL = "https://vault.bitwarden.eu"
BACKUP_CIPHER_PASS = "test-pgbackrest-cipher-pass"
BACKUP_WRONG_CIPHER = "test-pgbackrest-wrong-cipher-pass"
BACKUP_MARKER = "pgbackrest-plaintext-marker-6b1d9f"
PITR_BEFORE = "before-target-row"
PITR_AFTER = "after-target-row"
LOGICAL_DUMP_KEY = "test-logical-dump-key"
LOGICAL_DUMP_MARKER = "logical-dump-marker-4c7e2a"
HEALTHCHECK_PATH_ID = "hc-check-id-78d3a1"
HEALTHCHECK_PATH = f"/{HEALTHCHECK_PATH_ID}"
HEALTHCHECK_DEFAULT_URL = "http://healthchecks.invalid/token"


class DatabasePlaybookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.image = ServerImage()
        cls.addClassCleanup(cls.image.close)
        cls.image.build()
        cls.pki_dir = Path(tempfile.mkdtemp(prefix="ai-db-pki-"))
        cls.addClassCleanup(shutil.rmtree, cls.pki_dir, True)
        ca_dir = cls.pki_dir / "ca"
        server_dir = cls.pki_dir / "server"
        script = ROOT / "scripts/issue-postgresql-certificate.sh"
        commands = (
            ["bash", str(script), "init-ca", "--out", str(ca_dir)],
            [
                "bash",
                str(script),
                "issue",
                "--ca-dir",
                str(ca_dir),
                "--out",
                str(server_dir),
                "--name",
                CERT_NAME,
            ],
        )
        for command in commands:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"certificate setup failed: {command}\n{result.stdout}\n{result.stderr}"
                )
        cls.ca_cert = (ca_dir / "ca.crt").read_text(encoding="utf-8")
        cls.server_cert = (server_dir / "server.crt").read_text(encoding="utf-8")
        cls.server_key = (server_dir / "server.key").read_text(encoding="utf-8")

    def _database_vars(
        self,
        harness: DockerHarness,
        data_device: str,
        *,
        clients: list[dict[str, str]] | None = None,
        apps: list[dict[str, object]] | None = None,
        include_cert: bool = True,
        include_key: bool = True,
    ) -> dict[str, object]:
        if clients is None:
            clients = [
                {
                    "name": "testclient",
                    "address": harness.client_address,
                    "database": TEST_DB,
                    "login": TEST_LOGIN,
                }
            ]
        values: dict[str, object] = {
            "postgresql_data_device": data_device,
            "postgresql_listen_address": harness.server_address,
            "postgresql_clients": clients,
            "postgresql_apps": apps if apps is not None else [],
            "postgresql_backup_share_server": harness.server_address,
            "postgresql_backup_share_path": NFS_EXPORT_PATH,
            "vault_pgbackrest_cipher_pass": BACKUP_CIPHER_PASS,
            "vault_postgresql_logical_dump_key": LOGICAL_DUMP_KEY,
            "postgresql_healthchecks_url": HEALTHCHECK_DEFAULT_URL,
        }
        if include_cert:
            values["vault_postgresql_server_cert"] = self.server_cert
        if include_key:
            values["vault_postgresql_server_key"] = self.server_key
        return values

    def _run_database(
        self,
        harness: DockerHarness,
        server: str,
        extra_vars: dict[str, object],
        *,
        timeout: float = 900,
        verbosity: int = 0,
        extra_env: dict[str, str] | None = None,
    ):
        return harness.run_playbook(
            "ansible/playbooks/database.yml",
            groups={"standalone": [server], "database": [server]},
            limit=server,
            extra_vars=extra_vars,
            timeout=timeout,
            verbosity=verbosity,
            extra_env=extra_env,
        )

    def _run_baseline(self, harness: DockerHarness, server: str):
        return harness.run_playbook(
            "ansible/playbooks/site.yml",
            limit=server,
        )

    def _docker(self, *args: object, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        command = ["docker", *(str(arg) for arg in args)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        if result.returncode != 0:
            self.fail(
                f"docker command failed ({result.returncode}): {' '.join(command)}\n"
                f"{result.stdout}\n{result.stderr}"
            )
        return result

    def _wait_for_systemd(self, harness: DockerHarness, server: str, timeout: float = 180) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            result = harness.exec_in(
                server,
                ["systemctl", "is-system-running"],
                check=False,
                timeout=30,
            )
            state = result.stdout.strip()
            last = state or result.stderr.strip()
            if state in {"running", "degraded"}:
                return
            time.sleep(0.5)
        self.fail(f"systemd in {server} did not become ready: {last}")

    def _wait_for_postgres(self, harness: DockerHarness, server: str, timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            result = harness.exec_in(
                server,
                ["sudo", "-u", "postgres", "psql", "-Atqc", "SELECT 1"],
                check=False,
                timeout=30,
            )
            last = (result.stdout + result.stderr).strip()
            if result.returncode == 0 and result.stdout.strip() == "1":
                return
            time.sleep(0.5)
        self.fail(f"PostgreSQL in {server} did not become ready: {last}")

    def _psql_value(
        self,
        harness: DockerHarness,
        server: str,
        sql: str,
        *,
        dbname: str = "postgres",
    ) -> str:
        result = harness.exec_in(
            server,
            ["sudo", "-u", "postgres", "psql", "-X", "-d", dbname, "-Atqc", sql],
        )
        return result.stdout.strip()

    def _install_client_tools(self, harness: DockerHarness, client: str) -> None:
        harness.exec_in(
            client,
            [
                "sh",
                "-c",
                "export DEBIAN_FRONTEND=noninteractive; "
                "apt-get update -qq && "
                "apt-get install -y -qq --no-install-recommends ca-certificates curl && "
                "install -d /etc/apt/keyrings && "
                "curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc "
                "-o /etc/apt/keyrings/pgdg.asc && "
                "printf 'deb [signed-by=/etc/apt/keyrings/pgdg.asc] "
                "https://apt.postgresql.org/pub/repos/apt trixie-pgdg main\\n' "
                "> /etc/apt/sources.list.d/pgdg.list && "
                "apt-get update -qq && "
                "apt-get install -y -qq --no-install-recommends postgresql-client-19",
            ],
            timeout=600,
        )

    def _write_ca_to_client(self, harness: DockerHarness, client: str) -> None:
        harness.exec_in(
            client,
            ["sh", "-c", "cat > /tmp/pg-ca.crt && chmod 0644 /tmp/pg-ca.crt"],
            input=self.ca_cert,
        )

    def _psql_from_client(
        self,
        harness: DockerHarness,
        client: str,
        *,
        user: str,
        dbname: str,
        password: str,
        sslmode: str = "verify-full",
        sql: str = "SELECT 1",
    ) -> subprocess.CompletedProcess[str]:
        connection = (
            f"host={CERT_NAME} port=5432 dbname={dbname} user={user} "
            f"sslmode={sslmode} sslrootcert=/tmp/pg-ca.crt"
        )
        return harness.exec_in(
            client,
            ["psql", connection, "-Atqc", sql],
            check=False,
            timeout=30,
            env={"PGPASSWORD": password, "PGCONNECT_TIMEOUT": "5"},
        )

    def _write_unrecognized_signature(self, harness: DockerHarness, server: str, device: str) -> None:
        script = (
            "import sys\n"
            "with open(sys.argv[1], 'r+b') as handle:\n"
            "    handle.seek(1080)\n"
            "    handle.write(b'\\x53\\xef')\n"
            "    handle.flush()\n"
        )
        harness.exec_in(server, ["python3", "-c", script, device])

    def _mkfs_ext4(self, device: str, label: str) -> None:
        if shutil.which("mkfs.ext4") is None:
            self.fail("mkfs.ext4 is required to prepare harness test disks")
        prefix = [] if os.geteuid() == 0 else ["sudo", "-n"]
        result = subprocess.run(
            [*prefix, "mkfs.ext4", "-q", "-F", "-L", label, str(device)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            self.fail(f"mkfs.ext4 failed for {device}: {result.stdout}\n{result.stderr}")

    def test_missing_certificate_vault_variables_are_named(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            base = self._database_vars(
                harness,
                "/dev/does-not-exist",
                include_cert=False,
                include_key=False,
            )
            missing_both = self._run_database(harness, server, base)
            self.assertNotEqual(missing_both.returncode, 0, missing_both.diagnostics())
            output = missing_both.stdout + missing_both.stderr
            self.assertIn("vault_postgresql_server_cert", output)
            self.assertIn("vault_postgresql_server_key", output)
            self.assertNotIn("vault_postgresql_ca_key", output)

            missing_key = self._run_database(
                harness,
                server,
                self._database_vars(
                    harness,
                    "/dev/does-not-exist",
                    include_cert=True,
                    include_key=False,
                ),
            )
            self.assertNotEqual(missing_key.returncode, 0, missing_key.diagnostics())
            output = missing_key.stdout + missing_key.stderr
            self.assertIn("vault_postgresql_server_key", output)
            self.assertNotIn("vault_postgresql_server_cert", output)

            untouched = harness.exec_in(
                server,
                ["sh", "-c", "test ! -e /etc/postgresql/19/main/server.key"],
                check=False,
            )
            self.assertEqual(untouched.returncode, 0)
        self.assertEqual(harness.remaining_resources(), [])

    def test_non_exact_client_addresses_are_refused(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            for address in (
                harness.subnet,
                "0.0.0.0/0",
                harness.address(0).removesuffix("0") + "*",
                "0.0.0.0",
                "255.255.255.255",
            ):
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(
                        harness,
                        "/dev/does-not-exist",
                        clients=[
                            {
                                "name": "badclient",
                                "address": address,
                                "database": TEST_DB,
                                "login": TEST_LOGIN,
                            }
                        ],
                    ),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                output = result.stdout + result.stderr
                self.assertIn("exact IPv4", output)
                self.assertIn("address ranges are refused", output)
            admin = self._run_database(
                harness,
                server,
                self._database_vars(
                    harness,
                    "/dev/does-not-exist",
                    clients=[
                        {
                            "name": "badadmin",
                            "address": harness.client_address,
                            "database": TEST_DB,
                            "login": "postgres",
                        }
                    ],
                ),
            )
            self.assertNotEqual(admin.returncode, 0, admin.diagnostics())
            self.assertIn("never exposed over TCP", admin.stdout + admin.stderr)
            untouched = harness.exec_in(
                server,
                ["sh", "-c", "test ! -e /etc/postgresql/19/main/pg_hba.conf"],
                check=False,
            )
            self.assertEqual(untouched.returncode, 0)
        self.assertEqual(harness.remaining_resources(), [])

    def test_disk_guard_refuses_wrong_size_unrecognized_and_mounted_elsewhere(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            clients = [
                {
                    "name": "testclient",
                    "address": harness.client_address,
                    "database": TEST_DB,
                    "login": TEST_LOGIN,
                }
            ]

            wrong_size = harness.attach_loop_disk(size_gib=49, name="wrong-size")
            try:
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(harness, wrong_size.device, clients=clients),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                output = result.stdout + result.stderr
                self.assertIn(wrong_size.device, output)
                self.assertIn("50 GiB", output)
            finally:
                harness.detach_loop_disk(wrong_size)

            unrecognized = harness.attach_loop_disk(size_gib=50, name="unrecognized")
            try:
                self._write_unrecognized_signature(harness, server, unrecognized.device)
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(harness, unrecognized.device, clients=clients),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                output = result.stdout + result.stderr
                self.assertIn("unrecognized signature", output)
            finally:
                harness.detach_loop_disk(unrecognized)

            mounted_elsewhere = harness.attach_loop_disk(size_gib=50, name="mounted-elsewhere")
            try:
                self._mkfs_ext4(mounted_elsewhere.device, "pgdata")
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"mkdir -p /mnt/guard && mount {mounted_elsewhere.device} /mnt/guard",
                    ],
                )
                try:
                    result = self._run_database(
                        harness,
                        server,
                        self._database_vars(harness, mounted_elsewhere.device, clients=clients),
                    )
                    self.assertNotEqual(result.returncode, 0, result.diagnostics())
                    output = result.stdout + result.stderr
                    self.assertIn("mounted at /mnt/guard", output)
                finally:
                    harness.exec_in(server, ["umount", "/mnt/guard"], check=False)
            finally:
                harness.detach_loop_disk(mounted_elsewhere)

            not_installed = harness.exec_in(
                server,
                ["dpkg-query", "-W", "postgresql-19"],
                check=False,
            )
            self.assertNotEqual(not_installed.returncode, 0)
        self.assertEqual(harness.remaining_resources(), [])

    def test_labelled_pgdata_disk_is_mounted_without_formatting(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="preformatted")
            self._mkfs_ext4(disk.device, "pgdata")
            marker = "preformatted data survives\n"
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    f"set -e; mkdir -p /mnt/pre; mount {disk.device} /mnt/pre; "
                    f"printf '{marker}' > /mnt/pre/marker.txt; sync; umount /mnt/pre",
                ],
            )
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            uuid_before = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertTrue(uuid_before)

            result = self._run_database(harness, server, self._database_vars(harness, disk.device))
            self.assertEqual(result.returncode, 0, result.diagnostics())
            self.assertGreater(result.changed, 0, result.diagnostics())

            self.assertEqual(
                harness.exec_in(server, ["cat", "/srv/pgdata/marker.txt"]).stdout,
                marker,
            )
            uuid_after = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertEqual(uuid_after, uuid_before, "labelled pgdata disk must not be reformatted")
            self.assertEqual(
                harness.exec_in(
                    server, ["findmnt", "-n", "-o", "SOURCE", "/srv/pgdata"]
                ).stdout.strip(),
                disk.device,
            )
            clusters = harness.exec_in(server, ["pg_lsclusters"]).stdout
            self.assertRegex(clusters, r"(?m)^19\s+main\s+5432\s+online\b")
        self.assertEqual(harness.remaining_resources(), [])

    def test_server_tls_admission_restart_and_idempotence(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            allowed = harness.start_client(
                "allowed",
                address=harness.client_address,
                extra_args=("--add-host", f"{CERT_NAME}:{harness.server_address}"),
            )
            refused = harness.start_client("refused", address=harness.address(21))

            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            clients = [
                {
                    "name": "testclient",
                    "address": harness.client_address,
                    "database": TEST_DB,
                    "login": TEST_LOGIN,
                },
                {
                    "name": "testclient",
                    "address": harness.client_address,
                    "database": TEST_DB,
                    "login": READONLY_LOGIN,
                },
            ]
            extra_vars = self._database_vars(harness, disk.device, clients=clients)
            first = self._run_database(harness, server, extra_vars)
            self.assertEqual(first.returncode, 0, first.diagnostics())
            self.assertIn(server, first.recap, first.diagnostics())
            self.assertGreater(first.ok, 0, first.diagnostics())
            self.assertGreater(first.changed, 0, first.diagnostics())
            self.assertEqual(first.failed, 0, first.diagnostics())
            self.assertEqual(first.unreachable, 0, first.diagnostics())

            output = first.stdout + first.stderr
            for line in self.server_key.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("-----"):
                    self.assertNotIn(stripped, output, "server private key must not appear in playbook output")

            self._install_client_tools(harness, allowed)
            self._write_ca_to_client(harness, allowed)

            harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "psql",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    f"CREATE ROLE {TEST_LOGIN} LOGIN PASSWORD '{TEST_PASSWORD}'",
                ],
            )
            harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "psql",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    f"CREATE ROLE {READONLY_LOGIN} LOGIN PASSWORD '{READONLY_PASSWORD}'",
                ],
            )
            harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "psql",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    f"CREATE DATABASE {TEST_DB} OWNER {TEST_LOGIN}",
                ],
            )

            admitted = self._psql_from_client(
                harness,
                allowed,
                user=TEST_LOGIN,
                dbname=TEST_DB,
                password=TEST_PASSWORD,
                sslmode="verify-full",
            )
            self.assertEqual(admitted.returncode, 0, admitted.stdout + admitted.stderr)
            self.assertEqual(admitted.stdout.strip(), "1")

            plain = self._psql_from_client(
                harness,
                allowed,
                user=TEST_LOGIN,
                dbname=TEST_DB,
                password=TEST_PASSWORD,
                sslmode="disable",
            )
            self.assertNotEqual(plain.returncode, 0, plain.stdout + plain.stderr)

            postgres_tcp = self._psql_from_client(
                harness,
                allowed,
                user="postgres",
                dbname="postgres",
                password="not-a-password",
                sslmode="verify-full",
            )
            self.assertNotEqual(postgres_tcp.returncode, 0, postgres_tcp.stdout + postgres_tcp.stderr)

            self.assertFalse(
                harness.tcp_connect(refused, harness.server_address, 5432, timeout=3.0),
                "a client address not in postgresql_clients must not reach port 5432",
            )

            expected_settings = {
                "max_connections": "50",
                "ssl": "on",
                "ssl_min_protocol_version": "TLSv1.2",
                "password_encryption": "scram-sha-256",
                "data_checksums": "on",
                "wal_level": "replica",
                "archive_mode": "on",
                "archive_command": "pgbackrest --stanza=main archive-push %p",
            }
            for name, expected in expected_settings.items():
                actual = self._psql_value(harness, server, f"SHOW {name}")
                self.assertEqual(actual, expected, f"SHOW {name}")

            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT setting FROM pg_settings WHERE name = 'archive_timeout'",
                ),
                "300",
            )
            for name, expected_bytes in (
                ("shared_buffers", 1024**3),
                ("effective_cache_size", 3 * 1024**3),
            ):
                actual_bytes = self._psql_value(
                    harness,
                    server,
                    "SELECT setting::bigint * current_setting('block_size')::bigint "
                    f"FROM pg_settings WHERE name = '{name}'",
                )
                self.assertEqual(actual_bytes, str(expected_bytes), name)

            listen_addresses = self._psql_value(harness, server, "SHOW listen_addresses")
            self.assertIn("localhost", listen_addresses)
            self.assertIn(harness.server_address, listen_addresses)

            hba_errors = self._psql_value(
                harness,
                server,
                "SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL",
            )
            self.assertEqual(hba_errors, "0")
            hba_rows = self._psql_value(
                harness,
                server,
                "SELECT type || '|' || array_to_string(database, ',') || '|' || "
                "array_to_string(user_name, ',') || '|' || coalesce(address, '') || '|' || "
                "coalesce(netmask, '') || '|' || coalesce(auth_method, '') "
                "FROM pg_hba_file_rules ORDER BY rule_number",
            ).splitlines()
            self.assertEqual(len(hba_rows), 4, hba_rows)
            local_rows = [row.split("|") for row in hba_rows[:2]]
            self.assertEqual(local_rows[0][0], "local")
            self.assertEqual(local_rows[0][1], "all")
            self.assertEqual(local_rows[0][2], "postgres")
            self.assertEqual(local_rows[0][5], "peer")
            self.assertEqual(local_rows[1][0], "local")
            self.assertEqual(local_rows[1][1], "all")
            self.assertEqual(local_rows[1][2], "all")
            self.assertEqual(local_rows[1][5], "peer")
            for row in hba_rows[2:]:
                fields = row.split("|")
                self.assertEqual(fields[0], "hostssl", row)
                self.assertEqual(fields[1], TEST_DB, row)
                self.assertIn(fields[2], {TEST_LOGIN, READONLY_LOGIN}, row)
                self.assertIn(fields[3], {harness.client_address, f"{harness.client_address}/32"}, row)
                if fields[3] == harness.client_address:
                    self.assertEqual(fields[4], "255.255.255.255", row)
                self.assertEqual(fields[5], "scram-sha-256", row)
            self.assertTrue(
                all(row.split("|")[0] in {"local", "hostssl"} for row in hba_rows),
                hba_rows,
            )
            hba_text = "\n".join(hba_rows) + self._psql_value(
                harness, server, "SELECT coalesce(string_agg(error, E'\\n'), '') FROM pg_hba_file_rules"
            )
            self.assertNotRegex(hba_text, r"(?m)^host\|")
            self.assertNotIn("trust", hba_text)

            clusters = harness.exec_in(server, ["pg_lsclusters"]).stdout
            cluster_lines = [line for line in clusters.splitlines() if line.strip().startswith("19 ")]
            self.assertEqual(len(cluster_lines), 1, clusters)
            self.assertRegex(
                cluster_lines[0],
                r"^19\s+main\s+5432\s+online\s+postgres\s+/srv/pgdata/19/main\b",
            )

            locales = {
                line.strip().lower()
                for line in harness.exec_in(server, ["locale", "-a"]).stdout.splitlines()
            }
            self.assertIn("en_us.utf8", locales)
            collate = self._psql_value(
                harness,
                server,
                "SELECT datcollate FROM pg_database WHERE datname = 'template1'",
            )
            self.assertIn(collate.lower(), {"en_us.utf-8", "en_us.utf8"})

            listeners = harness.exec_in(server, ["ss", "-ltn"]).stdout.splitlines()
            listen_hosts: set[str] = set()
            for line in listeners:
                if ":5432" not in line:
                    continue
                tokens = line.split()
                local = next(token for token in tokens if token.endswith(":5432"))
                host = local.rsplit(":", 1)[0].strip("[]")
                listen_hosts.add(host)
            self.assertTrue(listen_hosts, listeners)
            self.assertNotIn("0.0.0.0", listen_hosts)
            self.assertNotIn("::", listen_hosts)
            self.assertNotIn("*", listen_hosts)
            self.assertIn(harness.server_address, listen_hosts)
            self.assertTrue(listen_hosts <= {"127.0.0.1", "::1", harness.server_address}, listen_hosts)

            packages = harness.exec_in(
                server,
                [
                    "dpkg-query",
                    "-W",
                    "-f=${Package} ${Version}\n",
                    "postgresql-19",
                    "pgbackrest",
                ],
            ).stdout
            self.assertRegex(packages, r"(?m)^postgresql-19 19\.\S+")
            self.assertRegex(packages, r"(?m)^pgbackrest \S+")
            policy = harness.exec_in(server, ["apt-cache", "policy", "postgresql-19"]).stdout
            self.assertIn("apt.postgresql.org", policy)

            unattended = harness.exec_in(
                server,
                ["unattended-upgrade", "--dry-run", "--debug"],
                check=False,
                timeout=120,
            )
            unattended_output = unattended.stdout + unattended.stderr
            allowed_origins = next(
                (
                    line
                    for line in unattended_output.splitlines()
                    if line.startswith("Allowed origins are:")
                ),
                "",
            )
            self.assertTrue(allowed_origins, unattended_output)
            self.assertNotIn("apt.postgresql.org", allowed_origins)
            self.assertNotIn("o=PostgreSQL", allowed_origins)
            self.assertNotIn("origin=PostgreSQL", allowed_origins)
            self.assertNotIn("label=PostgreSQL", allowed_origins)

            ufw_added = harness.exec_in(server, ["ufw", "show", "added"]).stdout
            client_rules = [
                line
                for line in ufw_added.splitlines()
                if harness.client_address in line and "5432" in line
            ]
            self.assertEqual(len(client_rules), 1, ufw_added)
            self.assertIn("comment 'testclient'", client_rules[0])

            second = self._run_database(harness, server, extra_vars)
            self.assertEqual(second.returncode, 0, second.diagnostics())
            self.assertIn(server, second.recap, second.diagnostics())
            self.assertGreater(second.ok, 0, second.diagnostics())
            self.assertEqual(second.failed, 0, second.diagnostics())
            self.assertEqual(second.unreachable, 0, second.diagnostics())
            self.assertEqual(
                second.changed,
                0,
                f"second playbook run must change nothing\n{second.diagnostics()}",
            )

            harness.stop_nfs_share(server)
            self._docker("restart", server, timeout=120)
            self._wait_for_systemd(harness, server)
            self._wait_for_postgres(harness, server)
            after_restart = self._psql_from_client(
                harness,
                allowed,
                user=TEST_LOGIN,
                dbname=TEST_DB,
                password=TEST_PASSWORD,
                sslmode="verify-full",
            )
            self.assertEqual(
                after_restart.returncode,
                0,
                after_restart.stdout + after_restart.stderr,
            )
            self.assertEqual(after_restart.stdout.strip(), "1")

            self._docker("stop", server, timeout=120)
            harness.detach_loop_disk(disk)
            self._docker("start", server, timeout=120)
            self._wait_for_systemd(harness, server)
            time.sleep(1.0)

            active = harness.exec_in(
                server,
                ["systemctl", "is-active", "postgresql@19-main.service"],
                check=False,
            )
            self.assertNotEqual(active.returncode, 0, active.stdout + active.stderr)
            self.assertNotEqual(active.stdout.strip(), "active")
            pg_version = harness.exec_in(
                server,
                ["sh", "-c", "find /srv/pgdata -name PG_VERSION -print -quit 2>/dev/null"],
                check=False,
            )
            self.assertEqual(pg_version.stdout.strip(), "")
            self.assertFalse(harness.tcp_connect(server, "127.0.0.1", 5432, timeout=1.0))
            self.assertFalse(harness.tcp_connect(allowed, harness.server_address, 5432, timeout=2.0))
        self.assertEqual(harness.remaining_resources(), [])


    def _write_bws_stub(
        self,
        harness: DockerHarness,
        secrets: dict[str, str],
    ) -> tuple[Path, Path]:
        directory = harness.work_dir / "bws-stub"
        directory.mkdir(parents=True, exist_ok=True)
        stub = directory / "bws"
        secrets_file = directory / "secrets.json"
        secrets_file.write_text(
            json.dumps([{"key": key, "value": value} for key, value in secrets.items()]),
            encoding="utf-8",
        )
        stub.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            '[ "$#" -eq 6 ] || { echo "unexpected bws argument count" >&2; exit 2; }\n'
            '[ "$1" = "--server-url" ] || { echo "missing --server-url" >&2; exit 2; }\n'
            '[ "$2" = "$BWS_STUB_SERVER_URL" ] || { echo "unexpected server url" >&2; exit 2; }\n'
            '[ "$3" = "secret" ] && [ "$4" = "list" ] && [ "$5" = "-o" ] && [ "$6" = "json" ] '
            '|| { echo "unexpected bws subcommand" >&2; exit 2; }\n'
            '[ "${BWS_ACCESS_TOKEN:-}" = "$BWS_STUB_TOKEN" ] '
            '|| { echo "unexpected access token" >&2; exit 2; }\n'
            'cat "$BWS_STUB_SECRETS_FILE"\n',
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return stub, secrets_file

    def _app_extra_vars(self, harness: DockerHarness, data_device: str, stub: Path) -> dict[str, object]:
        clients = [
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": MOUSEION_DB,
                "login": MOUSEION_LOGIN,
            },
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": MOUSEION_DB,
                "login": MOUSEION_READONLY_LOGIN,
            },
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": OTHER_DB,
                "login": OTHER_LOGIN,
            },
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": OTHER_DB,
                "login": OTHER_READONLY_LOGIN,
            },
        ]
        apps = [
            {
                "name": MOUSEION_DB,
                "database": MOUSEION_DB,
                "login": MOUSEION_LOGIN,
                "password_key": "mouseion.database.password",
                "connection_limit": 20,
                "read_only": {
                    "login": MOUSEION_READONLY_LOGIN,
                    "password_key": "mouseion.database-readonly.password",
                    "connection_limit": 5,
                },
            },
            {
                "name": OTHER_APP,
                "database": OTHER_DB,
                "login": OTHER_LOGIN,
                "password_key": "otherapp.database.password",
                "connection_limit": 6,
                "read_only": {
                    "login": OTHER_READONLY_LOGIN,
                    "password_key": "otherapp.database-readonly.password",
                    "connection_limit": 2,
                },
            },
        ]
        extra_vars = self._database_vars(harness, data_device, clients=clients, apps=apps)
        extra_vars.update(
            {
                "postgresql_bws_command": str(stub),
                "postgresql_bws_server_url": BWS_SERVER_URL,
                "vault_bitwarden_mouseion_machine_account_token": BWS_TEST_TOKEN,
            }
        )
        return extra_vars

    def _wait_for_role_connection_counts(
        self,
        harness: DockerHarness,
        server: str,
        expected: str,
        timeout: float = 45.0,
    ) -> str:
        deadline = time.monotonic() + timeout
        counts = ""
        while time.monotonic() < deadline:
            counts = self._psql_value(
                harness,
                server,
                "SELECT count(*) FILTER (WHERE usename = 'mouseion') || '|' || "
                "count(*) FILTER (WHERE usename = 'mouseion_readonly') "
                "FROM pg_stat_activity",
            )
            if counts == expected:
                return counts
            time.sleep(0.25)
        return counts

    def test_mouseion_app_database_logins_and_passwords(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            client = harness.start_client(
                "allowed",
                address=harness.client_address,
                extra_args=("--add-host", f"{CERT_NAME}:{harness.server_address}"),
            )
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            secrets = {
                "mouseion.database.password": MOUSEION_PASSWORD,
                "mouseion.database-readonly.password": MOUSEION_READONLY_PASSWORD,
                "otherapp.database.password": OTHER_PASSWORD,
                "otherapp.database-readonly.password": OTHER_READONLY_PASSWORD,
                "mouseion.canary.value": BWS_CANARY,
            }
            stub, secrets_file = self._write_bws_stub(harness, secrets)
            extra_vars = self._app_extra_vars(harness, disk.device, stub)
            extra_env = {
                "BWS_STUB_SECRETS_FILE": str(secrets_file),
                "BWS_STUB_TOKEN": BWS_TEST_TOKEN,
                "BWS_STUB_SERVER_URL": BWS_SERVER_URL,
            }

            first = self._run_database(
                harness,
                server,
                extra_vars,
                verbosity=3,
                extra_env=extra_env,
            )
            self.assertEqual(first.returncode, 0, first.diagnostics())
            self.assertIn(server, first.recap, first.diagnostics())
            self.assertGreater(first.ok, 0, first.diagnostics())
            self.assertGreater(first.changed, 0, first.diagnostics())
            self.assertEqual(first.failed, 0, first.diagnostics())
            self.assertEqual(first.unreachable, 0, first.diagnostics())
            output = first.stdout + first.stderr
            for secret in (
                MOUSEION_PASSWORD,
                MOUSEION_READONLY_PASSWORD,
                OTHER_PASSWORD,
                OTHER_READONLY_PASSWORD,
                BWS_TEST_TOKEN,
                BWS_CANARY,
                BACKUP_CIPHER_PASS,
                LOGICAL_DUMP_KEY,
            ):
                if secret in output:
                    self.fail("secret value must not appear in -vvv output")

            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'mouseion'",
                ),
                MOUSEION_LOGIN,
            )
            owner_state = self._psql_value(
                harness,
                server,
                "SELECT rolcanlogin || '|' || rolsuper || '|' || rolcreatedb || '|' || "
                "rolcreaterole || '|' || rolreplication || '|' || rolbypassrls || '|' || "
                "rolconnlimit FROM pg_roles WHERE rolname = 'mouseion'",
            )
            self.assertEqual(owner_state, "true|false|false|false|false|false|20")
            readonly_state = self._psql_value(
                harness,
                server,
                "SELECT rolcanlogin || '|' || rolsuper || '|' || rolcreatedb || '|' || "
                "rolcreaterole || '|' || rolreplication || '|' || rolbypassrls || '|' || "
                "rolconnlimit FROM pg_roles WHERE rolname = 'mouseion_readonly'",
            )
            self.assertEqual(readonly_state, "true|false|false|false|false|false|5")
            readonly_config = self._psql_value(
                harness,
                server,
                "SELECT coalesce(array_to_string(rolconfig, ','), '') "
                "FROM pg_roles WHERE rolname = 'mouseion_readonly'",
            ).split(",")
            self.assertIn("default_transaction_read_only=on", readonly_config)
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_has_role('mouseion_readonly', 'pg_read_all_data', 'MEMBER')",
                ),
                "t",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'public'",
                    dbname=MOUSEION_DB,
                ),
                MOUSEION_LOGIN,
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_database d CROSS JOIN LATERAL "
                    "aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a "
                    "WHERE d.datname = 'mouseion' AND a.grantee = 0",
                ),
                "0",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'otherapp'",
                ),
                OTHER_LOGIN,
            )

            self._install_client_tools(harness, client)
            self._write_ca_to_client(harness, client)

            for user, password, dbname in (
                (MOUSEION_LOGIN, MOUSEION_PASSWORD, MOUSEION_DB),
                (MOUSEION_READONLY_LOGIN, MOUSEION_READONLY_PASSWORD, MOUSEION_DB),
                (OTHER_LOGIN, OTHER_PASSWORD, OTHER_DB),
            ):
                connection = self._psql_from_client(
                    harness,
                    client,
                    user=user,
                    dbname=dbname,
                    password=password,
                )
                self.assertEqual(connection.returncode, 0, connection.stdout + connection.stderr)
                self.assertEqual(connection.stdout.strip(), "1")

            hold_script = (
                "#!/bin/sh\n"
                "set -eu\n"
                "i=0\n"
                "while [ \"$i\" -lt 20 ]; do\n"
                f"  PGPASSWORD='{MOUSEION_PASSWORD}' psql "
                f"\"host={CERT_NAME} port=5432 dbname={MOUSEION_DB} user={MOUSEION_LOGIN} "
                "sslmode=verify-full sslrootcert=/tmp/pg-ca.crt\" "
                "-Atqc 'SELECT pg_sleep(60)' >/dev/null 2>&1 &\n"
                "  i=$((i+1))\n"
                "done\n"
                "i=0\n"
                "while [ \"$i\" -lt 5 ]; do\n"
                f"  PGPASSWORD='{MOUSEION_READONLY_PASSWORD}' psql "
                f"\"host={CERT_NAME} port=5432 dbname={MOUSEION_DB} user={MOUSEION_READONLY_LOGIN} "
                "sslmode=verify-full sslrootcert=/tmp/pg-ca.crt\" "
                "-Atqc 'SELECT pg_sleep(60)' >/dev/null 2>&1 &\n"
                "  i=$((i+1))\n"
                "done\n"
                "wait\n"
            )
            harness.exec_in(
                client,
                ["sh", "-c", "cat > /tmp/hold-connections.sh && chmod 0600 /tmp/hold-connections.sh"],
                input=hold_script,
            )
            harness.exec_detached(client, ["sh", "/tmp/hold-connections.sh"])
            counts = self._wait_for_role_connection_counts(harness, server, "20|5")
            self.assertEqual(counts, "20|5", f"held connections were {counts!r}")

            too_many_owner = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_LOGIN,
                dbname=MOUSEION_DB,
                password=MOUSEION_PASSWORD,
            )
            self.assertNotEqual(
                too_many_owner.returncode,
                0,
                too_many_owner.stdout + too_many_owner.stderr,
            )
            self.assertIn(
                "too many connections",
                (too_many_owner.stdout + too_many_owner.stderr).lower(),
            )
            too_many_readonly = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_READONLY_LOGIN,
                dbname=MOUSEION_DB,
                password=MOUSEION_READONLY_PASSWORD,
            )
            self.assertNotEqual(
                too_many_readonly.returncode,
                0,
                too_many_readonly.stdout + too_many_readonly.stderr,
            )
            self.assertIn(
                "too many connections",
                (too_many_readonly.stdout + too_many_readonly.stderr).lower(),
            )
            self._psql_value(
                harness,
                server,
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                "WHERE usename IN ('mouseion', 'mouseion_readonly') "
                "AND pid <> pg_backend_pid()",
            )
            counts_after = self._wait_for_role_connection_counts(harness, server, "0|0")
            self.assertEqual(counts_after, "0|0", f"sessions remained: {counts_after!r}")

            setup = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_LOGIN,
                dbname=MOUSEION_DB,
                password=MOUSEION_PASSWORD,
                sql="CREATE TABLE app_probe (id integer); INSERT INTO app_probe VALUES (1);",
            )
            self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
            write_attempt = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_READONLY_LOGIN,
                dbname=MOUSEION_DB,
                password=MOUSEION_READONLY_PASSWORD,
                sql="INSERT INTO app_probe VALUES (2)",
            )
            self.assertNotEqual(
                write_attempt.returncode,
                0,
                write_attempt.stdout + write_attempt.stderr,
            )
            self.assertIn(
                "read-only",
                (write_attempt.stdout + write_attempt.stderr).lower(),
            )
            dump = harness.exec_in(
                client,
                [
                    "/usr/lib/postgresql/19/bin/pg_dump",
                    f"host={CERT_NAME} port=5432 dbname={MOUSEION_DB} "
                    f"user={MOUSEION_READONLY_LOGIN} sslmode=verify-full "
                    "sslrootcert=/tmp/pg-ca.crt",
                ],
                check=False,
                timeout=120,
                env={"PGPASSWORD": MOUSEION_READONLY_PASSWORD, "PGCONNECT_TIMEOUT": "5"},
            )
            self.assertEqual(dump.returncode, 0, dump.stdout + dump.stderr)
            self.assertIn("app_probe", dump.stdout)

            cross_app = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_READONLY_LOGIN,
                dbname=OTHER_DB,
                password=MOUSEION_READONLY_PASSWORD,
            )
            self.assertNotEqual(
                cross_app.returncode,
                0,
                cross_app.stdout + cross_app.stderr,
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT has_database_privilege('mouseion_readonly', 'otherapp', 'CONNECT')",
                ),
                "f",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT has_database_privilege('mouseion_readonly', 'mouseion', 'CONNECT')",
                ),
                "t",
            )

            second = self._run_database(harness, server, extra_vars, extra_env=extra_env)
            self.assertEqual(second.returncode, 0, second.diagnostics())
            self.assertIn(server, second.recap, second.diagnostics())
            self.assertGreater(second.ok, 0, second.diagnostics())
            self.assertEqual(second.failed, 0, second.diagnostics())
            self.assertEqual(second.unreachable, 0, second.diagnostics())
            self.assertEqual(
                second.changed,
                0,
                f"second playbook run must change nothing\n{second.diagnostics()}",
            )
            for user, password in (
                (MOUSEION_LOGIN, MOUSEION_PASSWORD),
                (MOUSEION_READONLY_LOGIN, MOUSEION_READONLY_PASSWORD),
            ):
                again = self._psql_from_client(
                    harness,
                    client,
                    user=user,
                    dbname=MOUSEION_DB,
                    password=password,
                )
                self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
                self.assertEqual(again.stdout.strip(), "1")

            self._psql_value(
                harness,
                server,
                "ALTER ROLE mouseion CONNECTION LIMIT 19",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT rolconnlimit FROM pg_roles WHERE rolname = 'mouseion'",
                ),
                "19",
            )
            missing = dict(secrets)
            missing.pop("mouseion.database-readonly.password")
            secrets_file.write_text(
                json.dumps([{"key": key, "value": value} for key, value in missing.items()]),
                encoding="utf-8",
            )
            failed = self._run_database(harness, server, extra_vars, extra_env=extra_env)
            self.assertNotEqual(failed.returncode, 0, failed.diagnostics())
            failed_output = failed.stdout + failed.stderr
            self.assertIn("mouseion.database-readonly.password", failed_output)
            for secret in (
                MOUSEION_PASSWORD,
                MOUSEION_READONLY_PASSWORD,
                OTHER_PASSWORD,
                OTHER_READONLY_PASSWORD,
                BWS_TEST_TOKEN,
                BWS_CANARY,
                BACKUP_CIPHER_PASS,
                LOGICAL_DUMP_KEY,
                LOGICAL_DUMP_MARKER,
            ):
                if secret in failed_output:
                    self.fail("secret value must not appear in failure output")
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT rolconnlimit FROM pg_roles WHERE rolname = 'mouseion'",
                ),
                "19",
                "a missing Bitwarden key must fail before any login changes",
            )
            still = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_LOGIN,
                dbname=MOUSEION_DB,
                password=MOUSEION_PASSWORD,
            )
            self.assertEqual(still.returncode, 0, still.stdout + still.stderr)
            self.assertEqual(still.stdout.strip(), "1")
        self.assertEqual(harness.remaining_resources(), [])


    def _pgbackrest(
        self,
        harness: DockerHarness,
        server: str,
        *args: object,
        timeout: float = 180,
    ):
        return harness.exec_in(
            server,
            ["sudo", "-u", "postgres", "pgbackrest", *(str(arg) for arg in args)],
            check=False,
            timeout=timeout,
        )

    def _wait_for_scratch_postgres(
        self,
        harness: DockerHarness,
        server: str,
        port: int,
        timeout: float = 60.0,
    ) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            result = harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "psql",
                    "-X",
                    "-p",
                    str(port),
                    "-d",
                    "postgres",
                    "-Atqc",
                    "SELECT 'ready|' || pg_is_in_recovery()",
                ],
                check=False,
                timeout=30,
            )
            last = (result.stdout + result.stderr).strip()
            if result.returncode == 0 and result.stdout.strip() == "ready|false":
                return
            time.sleep(0.5)
        log = harness.exec_in(
            server,
            ["tail", "-n", "40", "/var/log/postgresql/postgresql-19-scratch.log"],
            check=False,
        ).stdout
        self.fail(
            f"scratch PostgreSQL on port {port} did not finish recovery: {last}\n{log}"
        )

    def _force_wal_archive(self, harness: DockerHarness, server: str) -> None:
        before = self._psql_value(
            harness,
            server,
            "SELECT coalesce(last_archived_wal, '') FROM pg_stat_archiver",
        )
        switched = self._psql_value(harness, server, "SELECT pg_switch_wal()")
        self.assertTrue(switched, "pg_switch_wal returned no WAL position")
        deadline = time.monotonic() + 60.0
        last_state = ""
        while time.monotonic() < deadline:
            state = self._psql_value(
                harness,
                server,
                "SELECT coalesce(last_archived_wal, '') || '|' || "
                "coalesce(last_failed_wal, '') || '|' || "
                "(SELECT count(*) FROM pg_ls_archive_statusdir() "
                "WHERE name LIKE '%.ready') FROM pg_stat_archiver",
            )
            last_state = state
            archived, _, rest = state.partition("|")
            _, _, ready = rest.partition("|")
            if archived and archived != before and ready == "0":
                return
            time.sleep(0.25)
        pg_log = harness.exec_in(
            server,
            ["tail", "-n", "30", "/var/log/postgresql/postgresql-19-main.log"],
            check=False,
        ).stdout
        self.fail(
            f"WAL segment was not archived in time (state {last_state!r})\n{pg_log}"
        )

    def test_missing_backup_share_and_cipher_variables_are_named(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            base = self._database_vars(harness, "/dev/does-not-exist")
            missing = dict(base)
            missing.pop("postgresql_backup_share_server")
            missing["postgresql_backup_share_path"] = ""
            missing.pop("vault_pgbackrest_cipher_pass")
            result = self._run_database(harness, server, missing)
            self.assertNotEqual(result.returncode, 0, result.diagnostics())
            output = result.stdout + result.stderr
            for name in (
                "postgresql_backup_share_server",
                "postgresql_backup_share_path",
                "vault_pgbackrest_cipher_pass",
            ):
                self.assertIn(name, output)
            self.assertNotIn(BACKUP_CIPHER_PASS, output)
            self.assertNotIn(LOGICAL_DUMP_KEY, output)

            missing_logical_key = dict(base)
            missing_logical_key.pop("vault_postgresql_logical_dump_key")
            logical_key_result = self._run_database(harness, server, missing_logical_key)
            self.assertNotEqual(logical_key_result.returncode, 0, logical_key_result.diagnostics())
            logical_key_output = logical_key_result.stdout + logical_key_result.stderr
            self.assertIn("vault_postgresql_logical_dump_key", logical_key_output)
            self.assertNotIn(LOGICAL_DUMP_KEY, logical_key_output)

            missing_healthchecks_url = self._database_vars(harness, "/dev/does-not-exist")
            missing_healthchecks_url.pop("postgresql_healthchecks_url")
            missing_url_result = self._run_database(
                harness, server, missing_healthchecks_url
            )
            self.assertNotEqual(missing_url_result.returncode, 0, missing_url_result.diagnostics())
            missing_url_output = missing_url_result.stdout + missing_url_result.stderr
            self.assertIn("vault_postgresql_healthchecks_url", missing_url_output)
            self.assertNotIn(HEALTHCHECK_DEFAULT_URL, missing_url_output)

            empty_healthchecks_url = self._database_vars(harness, "/dev/does-not-exist")
            empty_healthchecks_url["postgresql_healthchecks_url"] = ""
            empty_url_result = self._run_database(
                harness, server, empty_healthchecks_url
            )
            self.assertNotEqual(empty_url_result.returncode, 0, empty_url_result.diagnostics())
            empty_url_output = empty_url_result.stdout + empty_url_result.stderr
            self.assertIn("postgresql_healthchecks_url", empty_url_output)
            self.assertIn("vault_postgresql_healthchecks_url", empty_url_output)
            self.assertNotIn(HEALTHCHECK_DEFAULT_URL, empty_url_output)
        self.assertEqual(harness.remaining_resources(), [])

    def test_pgbackrest_backup_encryption_point_in_time_restore_and_share_boot(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            share = harness.start_nfs_share(server)
            self.assertEqual(share, (harness.server_address, NFS_EXPORT_PATH))

            extra_vars = self._database_vars(harness, disk.device)
            first = self._run_database(
                harness,
                server,
                extra_vars,
                verbosity=3,
            )
            self.assertEqual(first.returncode, 0, first.diagnostics())
            output = first.stdout + first.stderr
            for secret in (BACKUP_CIPHER_PASS, LOGICAL_DUMP_KEY):
                if secret in output:
                    self.fail("backup secret must not appear in playbook output")
            self.assertGreater(first.changed, 0, first.diagnostics())
            self.assertEqual(first.failed, 0, first.diagnostics())

            second = self._run_database(harness, server, extra_vars)
            self.assertEqual(second.returncode, 0, second.diagnostics())
            self.assertIn(server, second.recap, second.diagnostics())
            self.assertEqual(second.failed, 0, second.diagnostics())
            self.assertEqual(
                second.changed,
                0,
                f"second database playbook run must change nothing\n{second.diagnostics()}",
            )

            mount = harness.exec_in(
                server,
                ["findmnt", "-n", "-o", "SOURCE,FSTYPE,OPTIONS", "/srv/pgbackrest"],
            ).stdout
            self.assertIn(f"{harness.server_address}:{NFS_EXPORT_PATH}", mount)
            self.assertIn("nfs4", mount)
            for option in ("vers=4.1", "noatime"):
                self.assertIn(option, mount)

            for timer in ("pgbackrest-full.timer", "pgbackrest-diff.timer"):
                active = harness.exec_in(
                    server, ["systemctl", "is-active", timer], check=False
                )
                self.assertEqual(active.stdout.strip(), "active", timer)
                enabled = harness.exec_in(
                    server, ["systemctl", "is-enabled", timer], check=False
                )
                self.assertEqual(enabled.stdout.strip(), "enabled", timer)

            no_backup = self._pgbackrest(
                harness, server, "--stanza=main", "--output=json", "info"
            )
            self.assertEqual(no_backup.returncode, 0, no_backup.stdout + no_backup.stderr)
            no_backup_data = json.loads(no_backup.stdout)
            self.assertEqual(
                no_backup_data[0].get("backup", []),
                [],
                "playbook must not automatically take the first full backup",
            )

            self._psql_value(
                harness,
                server,
                "CREATE TABLE backup_probe(marker text); "
                f"INSERT INTO backup_probe VALUES ('{BACKUP_MARKER}')",
            )

            full_start = harness.exec_in(
                server,
                ["systemctl", "start", "pgbackrest-full.service"],
                check=False,
                timeout=180,
            )
            self.assertEqual(
                full_start.returncode,
                0,
                full_start.stdout + full_start.stderr,
            )
            check = self._pgbackrest(harness, server, "--stanza=main", "check")
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            info = self._pgbackrest(
                harness, server, "--stanza=main", "--output=json", "info"
            )
            self.assertEqual(info.returncode, 0, info.stdout + info.stderr)
            info_data = json.loads(info.stdout)
            backups = info_data[0].get("backup", [])
            self.assertTrue(backups, info.stdout)
            self.assertIn("full", {backup.get("type") for backup in backups}, info.stdout)

            marker_scan = harness.exec_in(
                server,
                [
                    "python3",
                    "-c",
                    (
                        "import pathlib, sys\n"
                        "root = pathlib.Path('/srv/pgbackrest')\n"
                        "needle = sys.argv[1].encode()\n"
                        "for path in root.rglob('*'):\n"
                        "    if path.is_file() and needle in path.read_bytes():\n"
                        "        print(path)\n"
                        "        raise SystemExit(1)\n"
                    ),
                    BACKUP_MARKER,
                ],
                check=False,
                timeout=120,
            )
            self.assertEqual(
                marker_scan.returncode,
                0,
                f"plaintext marker found in backup share: {marker_scan.stdout}{marker_scan.stderr}",
            )

            wrong_dir = "/srv/pgdata/19/wrongkey"
            harness.exec_in(
                server,
                [
                    "install",
                    "-d",
                    "-o",
                    "postgres",
                    "-g",
                    "postgres",
                    "-m",
                    "0700",
                    wrong_dir,
                ],
            )
            wrong_key = self._pgbackrest(
                harness,
                server,
                "--stanza=main",
                f"--pg1-path={wrong_dir}",
                "--archive-mode=off",
                f"--repo1-cipher-pass={BACKUP_WRONG_CIPHER}",
                "restore",
            )
            self.assertNotEqual(
                wrong_key.returncode,
                0,
                "restore with the wrong cipher key must fail: " + wrong_key.stdout,
            )
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", f'test -z "$(ls -A {wrong_dir})"'],
                    check=False,
                ).returncode,
                0,
            )

            # Point-in-time restore (B4).
            self._psql_value(
                harness,
                server,
                "CREATE TABLE pitr_probe(id text); "
                f"INSERT INTO pitr_probe VALUES ('{PITR_BEFORE}')",
            )
            time.sleep(2)
            target = self._psql_value(
                harness,
                server,
                "SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC', "
                "'YYYY-MM-DD HH24:MI:SS') || '+00'",
            )
            time.sleep(2)
            self._psql_value(
                harness,
                server,
                f"INSERT INTO pitr_probe VALUES ('{PITR_AFTER}')",
            )
            self._force_wal_archive(harness, server)

            harness.exec_in(server, ["systemctl", "stop", "postgresql@19-main.service"])
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                ready = harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "find /srv/pgdata/19/main/pg_wal/archive_status "
                        "-name '*.ready' -print 2>/dev/null",
                    ],
                    check=False,
                ).stdout.strip()
                if not ready:
                    break
                time.sleep(0.25)
            else:
                self.fail("live PostgreSQL still had ready WAL after stopping")

            repo_list_script = (
                "import pathlib\n"
                "root = pathlib.Path('/srv/pgbackrest/pgbackrest')\n"
                "for path in sorted(root.rglob('*')):\n"
                "    print(path.relative_to(root))\n"
            )
            repo_before = harness.exec_in(
                server, ["python3", "-c", repo_list_script], timeout=120
            ).stdout

            scratch_dir = "/srv/pgdata/19/scratch"
            create = harness.exec_in(
                server,
                [
                    "pg_createcluster",
                    "19",
                    "scratch",
                    f"--datadir={scratch_dir}",
                    "--port=5543",
                ],
                check=False,
                timeout=120,
            )
            self.assertEqual(create.returncode, 0, create.stdout + create.stderr)
            try:
                restore = self._pgbackrest(
                    harness,
                    server,
                    "--stanza=main",
                    f"--pg1-path={scratch_dir}",
                    "--delta",
                    "--archive-mode=off",
                    "--type=time",
                    f"--target={target}",
                    "--target-action=promote",
                    "restore",
                )
                self.assertEqual(restore.returncode, 0, restore.stdout + restore.stderr)
                repo_after = harness.exec_in(
                    server, ["python3", "-c", repo_list_script], timeout=120
                ).stdout
                self.assertEqual(
                    repo_after,
                    repo_before,
                    "scratch restore must not add files to the backup repository",
                )
                start_scratch = harness.exec_in(
                    server, ["pg_ctlcluster", "19", "scratch", "start"], check=False
                )
                self.assertEqual(
                    start_scratch.returncode,
                    0,
                    start_scratch.stdout + start_scratch.stderr,
                )
                self._wait_for_scratch_postgres(harness, server, 5543)
                scratch_probe = harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "psql",
                        "-X",
                        "-p",
                        "5543",
                        "-d",
                        "postgres",
                        "-Atqc",
                        "SELECT pg_is_in_recovery() || '|' || "
                        "coalesce((SELECT string_agg(id, ',' ORDER BY id) "
                        "FROM pitr_probe), '')",
                    ],
                ).stdout.strip()
                self.assertEqual(scratch_probe, f"false|{PITR_BEFORE}")
                amcheck = harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "/usr/lib/postgresql/19/bin/pg_amcheck",
                        "--port=5543",
                        "--all",
                        "--install-missing",
                    ],
                    check=False,
                    timeout=120,
                )
                self.assertEqual(amcheck.returncode, 0, amcheck.stdout + amcheck.stderr)
            finally:
                harness.exec_in(
                    server,
                    ["pg_dropcluster", "--stop", "19", "scratch"],
                    check=False,
                )

            harness.exec_in(server, ["systemctl", "start", "postgresql@19-main.service"])
            self._wait_for_postgres(harness, server)

            unmount = harness.exec_in(server, ["umount", "/srv/pgbackrest"], check=False)
            self.assertEqual(unmount.returncode, 0, unmount.stdout + unmount.stderr)
            mountpoint = harness.exec_in(
                server,
                ["sh", "-c", "findmnt -n -o TARGET --mountpoint /srv/pgbackrest"],
                check=False,
            )
            self.assertNotEqual(mountpoint.returncode, 0)
            meta = harness.exec_in(
                server, ["stat", "-c", "%U:%G %a", "/srv/pgbackrest"]
            ).stdout.strip()
            self.assertEqual(meta, "root:root 0")
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "find /srv/pgbackrest -mindepth 1 -print"],
                ).stdout,
                "",
            )
            share_files = harness.exec_in(
                server,
                ["sh", "-c", f"find {NFS_SHARE_DIRECTORY} -mindepth 1 -print | sort"],
            ).stdout
            unmounted_backup = harness.exec_in(
                server,
                ["systemctl", "start", "pgbackrest-full.service"],
                check=False,
                timeout=180,
            )
            self.assertNotEqual(
                unmounted_backup.returncode,
                0,
                "backup with the share unmounted must fail",
            )
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "find /srv/pgbackrest -mindepth 1 -print"],
                ).stdout,
                "",
            )
            self.assertEqual(
                harness.exec_in(
                    server, ["stat", "-c", "%U:%G %a", "/srv/pgbackrest"]
                ).stdout.strip(),
                "root:root 0",
            )
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", f"find {NFS_SHARE_DIRECTORY} -mindepth 1 -print | sort"],
                ).stdout,
                share_files,
            )
            system_repos = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "find / -xdev -name backup.info -print 2>/dev/null; "
                    f"find /srv -path {NFS_SHARE_DIRECTORY} -prune -o "
                    "-path /srv/pgdata -prune -o -name backup.info -print",
                ],
                check=False,
            ).stdout.strip()
            self.assertEqual(
                system_repos,
                "",
                "unmounted backup must not create a repository on the system disk",
            )

            harness.stop_nfs_share(server)
            self.assertFalse(
                harness.tcp_connect(server, "127.0.0.1", 2049, timeout=1.0),
                "NFS server must be stopped before the boot-unavailable check",
            )
            self._docker("restart", server, timeout=120)
            self._wait_for_systemd(harness, server)
            self._wait_for_postgres(harness, server)
            active = harness.exec_in(
                server, ["systemctl", "is-active", "postgresql@19-main.service"], check=False
            )
            self.assertEqual(active.stdout.strip(), "active", active.stdout + active.stderr)
            still_unmounted = harness.exec_in(
                server,
                ["sh", "-c", "findmnt -n -o TARGET --mountpoint /srv/pgbackrest"],
                check=False,
            )
            self.assertNotEqual(still_unmounted.returncode, 0)
            nfs_active = harness.exec_in(
                server, ["systemctl", "is-active", "nfs-server.service"], check=False
            )
            self.assertNotEqual(nfs_active.stdout.strip(), "active")
        self.assertEqual(harness.remaining_resources(), [])

    def _logical_dump_sets(self, harness: DockerHarness, server: str) -> list[str]:
        result = harness.exec_in(
            server,
            [
                "sh",
                "-c",
                "if [ ! -d /srv/pgbackrest/logical ]; then exit 0; fi; "
                "find /srv/pgbackrest/logical -mindepth 1 -maxdepth 1 -type d "
                "! -name '.*' -printf '%f\\n' | sort",
            ],
            timeout=120,
        )
        return [line for line in result.stdout.splitlines() if line.strip()]

    def _logical_dump_snapshot(self, harness: DockerHarness, server: str) -> str:
        script = (
            "import hashlib, pathlib\n"
            "root = pathlib.Path('/srv/pgbackrest/logical')\n"
            "if not root.is_dir():\n"
            "    print('<absent>')\n"
            "    raise SystemExit(0)\n"
            "for path in sorted(root.rglob('*')):\n"
            "    rel = path.relative_to(root)\n"
            "    if path.is_file():\n"
            "        digest = hashlib.sha256(path.read_bytes()).hexdigest()\n"
            "        print(f'file {rel} {digest}')\n"
            "    elif path.is_dir():\n"
            "        print(f'dir {rel}')\n"
        )
        return harness.exec_in(server, ["python3", "-c", script], timeout=120).stdout

    def _start_logical_dump_service(
        self,
        harness: DockerHarness,
        server: str,
        *,
        check: bool = True,
        timeout: float = 180,
    ):
        return harness.exec_in(
            server,
            ["systemctl", "start", "alexandria-logical-dump.service"],
            check=check,
            timeout=timeout,
        )

    def test_weekly_encrypted_logical_dumps_retention_and_failure(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            secrets = {
                "mouseion.database.password": MOUSEION_PASSWORD,
                "mouseion.database-readonly.password": MOUSEION_READONLY_PASSWORD,
                "otherapp.database.password": OTHER_PASSWORD,
                "otherapp.database-readonly.password": OTHER_READONLY_PASSWORD,
            }
            stub, secrets_file = self._write_bws_stub(harness, secrets)
            extra_vars = self._app_extra_vars(harness, disk.device, stub)
            extra_env = {
                "BWS_STUB_SECRETS_FILE": str(secrets_file),
                "BWS_STUB_TOKEN": BWS_TEST_TOKEN,
                "BWS_STUB_SERVER_URL": BWS_SERVER_URL,
            }

            first = self._run_database(
                harness,
                server,
                extra_vars,
                verbosity=3,
                extra_env=extra_env,
            )
            self.assertEqual(first.returncode, 0, first.diagnostics())
            self.assertEqual(first.failed, 0, first.diagnostics())
            output = first.stdout + first.stderr
            for secret in (
                MOUSEION_PASSWORD,
                MOUSEION_READONLY_PASSWORD,
                OTHER_PASSWORD,
                OTHER_READONLY_PASSWORD,
                BWS_TEST_TOKEN,
                BACKUP_CIPHER_PASS,
                LOGICAL_DUMP_KEY,
            ):
                if secret in output:
                    self.fail("secret value must not appear in playbook output")

            key_meta = harness.exec_in(
                server,
                ["stat", "-c", "%U:%G %a", "/etc/alexandria/logical-dump.key"],
            ).stdout.strip()
            self.assertEqual(key_meta, "postgres:postgres 600")
            listed_databases = harness.exec_in(
                server,
                ["cat", "/etc/alexandria/logical-dump-databases"],
            ).stdout.split()
            self.assertEqual(sorted(listed_databases), sorted([MOUSEION_DB, OTHER_DB]))

            timer_active = harness.exec_in(
                server, ["systemctl", "is-active", "alexandria-logical-dump.timer"], check=False
            )
            self.assertEqual(timer_active.stdout.strip(), "active", timer_active.stderr)
            timer_enabled = harness.exec_in(
                server, ["systemctl", "is-enabled", "alexandria-logical-dump.timer"], check=False
            )
            self.assertEqual(timer_enabled.stdout.strip(), "enabled", timer_enabled.stderr)

            second = self._run_database(harness, server, extra_vars, extra_env=extra_env)
            self.assertEqual(second.returncode, 0, second.diagnostics())
            self.assertIn(server, second.recap, second.diagnostics())
            self.assertEqual(second.failed, 0, second.diagnostics())
            self.assertEqual(
                second.changed,
                0,
                f"second database playbook run must change nothing\n{second.diagnostics()}",
            )

            for database in (MOUSEION_DB, OTHER_DB):
                self._psql_value(
                    harness,
                    server,
                    "CREATE TABLE logical_probe(marker text); "
                    f"INSERT INTO logical_probe VALUES ('{LOGICAL_DUMP_MARKER}')",
                    dbname=database,
                )

            started = self._start_logical_dump_service(harness, server, check=False)
            self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
            sets = self._logical_dump_sets(harness, server)
            self.assertEqual(len(sets), 1, sets)
            first_set = sets[0]
            self.assertRegex(first_set, r"^\d{8}T\d{6}Z(-\d{2})?$")
            set_path = f"/srv/pgbackrest/logical/{first_set}"
            entries = harness.exec_in(
                server,
                ["sh", "-c", f"find {set_path} -mindepth 1 -maxdepth 1 -printf '%f\\n' | sort"],
            ).stdout.splitlines()
            self.assertIn("manifest.sha256", entries)
            globals_files = [
                name
                for name in entries
                if name.startswith("globals-") and name.endswith(".sql.enc")
            ]
            self.assertEqual(len(globals_files), 1, entries)
            dump_files: dict[str, str] = {}
            for database in (MOUSEION_DB, OTHER_DB):
                matches = [
                    name
                    for name in entries
                    if name.startswith(f"{database}-") and name.endswith(".dump.enc")
                ]
                self.assertEqual(len(matches), 1, entries)
                dump_files[database] = matches[0]
            self.assertEqual(len(entries), 2 + len(dump_files), entries)

            manifest_check = harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "sh",
                    "-c",
                    f"cd {set_path} && sha256sum -c manifest.sha256",
                ],
                check=False,
            )
            self.assertEqual(
                manifest_check.returncode,
                0,
                manifest_check.stdout + manifest_check.stderr,
            )
            for name in [globals_files[0], *dump_files.values()]:
                self.assertIn(f"{name}: OK", manifest_check.stdout)
            manifest_lines = harness.exec_in(
                server, ["cat", f"{set_path}/manifest.sha256"]
            ).stdout.splitlines()
            self.assertEqual(len(manifest_lines), 1 + len(dump_files), manifest_lines)

            marker_scan = harness.exec_in(
                server,
                [
                    "python3",
                    "-c",
                    (
                        "import pathlib, sys\n"
                        "root = pathlib.Path(sys.argv[1])\n"
                        "needle = sys.argv[2].encode()\n"
                        "for path in root.rglob('*'):\n"
                        "    if path.is_file() and needle in path.read_bytes():\n"
                        "        print(path)\n"
                        "        raise SystemExit(1)\n"
                    ),
                    set_path,
                    LOGICAL_DUMP_MARKER,
                ],
                check=False,
                timeout=120,
            )
            self.assertEqual(
                marker_scan.returncode,
                0,
                f"plaintext marker found in logical dump set: {marker_scan.stdout}{marker_scan.stderr}",
            )

            verify_script = r"""
set -eu
set_name="$1"
root="/srv/pgbackrest/logical/$set_name"
key="/etc/alexandria/logical-dump.key"
work="$(mktemp -d)"
cleanup() {
  psql -X -d postgres -q -c 'DROP DATABASE IF EXISTS logical_restore' >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass "file:$key" \
  -in "$root/$2" -out "$work/globals.sql"
grep -q 'mouseion' "$work/globals.sql"
for spec in "$3:$4" "$5:$6"; do
  db="${spec%%:*}"
  file="${spec#*:}"
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass "file:$key" \
    -in "$root/$file" -out "$work/$db.dump"
  psql -X -d postgres -q -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS logical_restore" \
    -c "CREATE DATABASE logical_restore"
  pg_restore --no-owner --no-privileges -d logical_restore "$work/$db.dump"
  row="$(psql -X -d logical_restore -Atc 'SELECT marker FROM logical_probe')"
  [ "$row" = "$7" ] || { echo "restore mismatch for $db: $row" >&2; exit 1; }
  psql -X -d postgres -q -v ON_ERROR_STOP=1 -c "DROP DATABASE logical_restore"
done
"""
            restored = harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "sh",
                    "-c",
                    verify_script,
                    "verify",
                    first_set,
                    globals_files[0],
                    MOUSEION_DB,
                    dump_files[MOUSEION_DB],
                    OTHER_DB,
                    dump_files[OTHER_DB],
                    LOGICAL_DUMP_MARKER,
                ],
                check=False,
                timeout=180,
            )
            self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
            leftover_restore = self._psql_value(
                harness,
                server,
                "SELECT count(*) FROM pg_database WHERE datname = 'logical_restore'",
            )
            self.assertEqual(leftover_restore, "0")

            observed_sets = [first_set]
            for _ in range(8):
                run = harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "/usr/local/sbin/alexandria-logical-dump",
                    ],
                    check=False,
                    timeout=180,
                )
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                current = self._logical_dump_sets(harness, server)
                created = [name for name in current if name not in observed_sets]
                self.assertEqual(len(created), 1, current)
                observed_sets.append(created[0])
                expected_kept = sorted(observed_sets)[-8:]
                self.assertEqual(current, expected_kept)
            self.assertEqual(len(observed_sets), 9)
            self.assertEqual(len(expected_kept), 8)
            self.assertNotIn(first_set, expected_kept)
            before_failure = self._logical_dump_snapshot(harness, server)

            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "printf '%s\\n' missing_database_for_failure "
                    ">> /etc/alexandria/logical-dump-databases",
                ],
            )
            failed = self._start_logical_dump_service(harness, server, check=False)
            self.assertNotEqual(
                failed.returncode,
                0,
                "a failed pg_dump must make the unit fail",
            )
            failure_output = failed.stdout + failed.stderr
            self.assertNotIn(LOGICAL_DUMP_KEY, failure_output)
            self.assertNotIn(LOGICAL_DUMP_MARKER, failure_output)
            failed_state = harness.exec_in(
                server,
                ["systemctl", "is-failed", "alexandria-logical-dump.service"],
                check=False,
            )
            self.assertEqual(
                failed_state.stdout.strip(),
                "failed",
                failed_state.stdout + failed_state.stderr,
            )
            after_failure = self._logical_dump_snapshot(harness, server)
            self.assertEqual(
                after_failure,
                before_failure,
                "a failed pg_dump must leave existing sets untouched with no leftover temp set",
            )
            self.assertEqual(self._logical_dump_sets(harness, server), expected_kept)
        self.assertEqual(harness.remaining_resources(), [])

    def _run_healthcheck(
        self,
        harness: DockerHarness,
        server: str,
        *,
        timeout: float = 60,
        path_prefix: str | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], float]:
        binary = "/usr/local/sbin/alexandria-healthcheck"
        if path_prefix:
            command = [
                "sudo",
                "-u",
                "postgres",
                "env",
                f"PATH={path_prefix}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                binary,
            ]
        else:
            command = ["sudo", "-u", "postgres", binary]
        started = time.monotonic()
        result = harness.exec_in(server, command, check=False, timeout=timeout)
        elapsed = time.monotonic() - started
        self.assertEqual(result.stdout, "", "healthcheck must print no details")
        self.assertEqual(result.stderr, "", "healthcheck must print no details")
        return result, elapsed

    def _expect_healthcheck_ping(
        self,
        stub: HttpStub,
        *,
        fail: bool,
        context: str,
    ) -> None:
        requests = stub.take()
        self.assertEqual(
            len(requests), 1, f"{context}: expected one ping, got {requests!r}"
        )
        request = requests[0]
        expected_path = HEALTHCHECK_PATH + ("/fail" if fail else "")
        self.assertEqual(request.method, "GET", context)
        self.assertEqual(request.path, expected_path, context)
        self.assertNotIn("?", request.path, context)
        self.assertEqual(request.body, b"", f"{context}: ping body must be empty")
        allowed_headers = {"host", "accept-encoding", "user-agent", "connection"}
        self.assertTrue(
            {name.lower() for name in request.headers} <= allowed_headers,
            f"{context}: unexpected headers {request.headers!r}",
        )
        for name, value in request.headers.items():
            lowered = value.lower()
            for forbidden in (
                "standalone-vm",
                "/srv/",
                "pgbackrest",
                "postgresql",
                "error",
                HEALTHCHECK_PATH_ID,
            ):
                self.assertNotIn(
                    forbidden,
                    lowered,
                    f"{context}: ping header {name} contains {forbidden!r}",
                )

    def _wait_for_archive_idle(
        self,
        harness: DockerHarness,
        server: str,
        timeout: float = 60.0,
    ) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            last = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "find /srv/pgdata/19/main/pg_wal/archive_status "
                    "-name '*.ready' -print 2>/dev/null",
                ],
                check=False,
            ).stdout.strip()
            if not last:
                return
            time.sleep(0.25)
        self.fail(f"PostgreSQL archive_status still had .ready files: {last}")

    def _install_fake_pgbackrest_info(
        self,
        harness: DockerHarness,
        server: str,
        info: object,
    ) -> str:
        directory = "/tmp/hc-fake-bin"
        payload = json.dumps(info)
        script = (
            "#!/bin/sh\n"
            "cat <<'HEALTHCHECK_JSON'\n"
            f"{payload}\n"
            "HEALTHCHECK_JSON\n"
        )
        harness.exec_in(
            server,
            [
                "sh",
                "-c",
                f"mkdir -p {directory} && "
                f"cat > {directory}/pgbackrest && chmod 0755 {directory}/pgbackrest",
            ],
            input=script,
        )
        return directory

    def test_healthcheck_signals_pings_and_timer(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                healthcheck_url = f"{stub.base_url}{HEALTHCHECK_PATH}"
                extra_vars = self._database_vars(harness, disk.device)
                extra_vars.update(
                    {
                        "postgresql_healthchecks_url": healthcheck_url,
                        "postgresql_healthcheck_capacity_paths": ["/mnt/hc-cap"],
                    }
                )
                first = self._run_database(
                    harness, server, extra_vars, verbosity=3
                )
                self.assertEqual(first.returncode, 0, first.diagnostics())
                self.assertEqual(first.failed, 0, first.diagnostics())
                self.assertGreater(first.changed, 0, first.diagnostics())
                first_output = first.stdout + first.stderr
                for secret in (healthcheck_url, HEALTHCHECK_PATH_ID):
                    self.assertNotIn(
                        secret,
                        first_output,
                        "Healthchecks.io ping URL must not appear in playbook output",
                    )
                config_meta = harness.exec_in(
                    server,
                    [
                        "stat",
                        "-c",
                        "%U:%G %a",
                        "/etc/alexandria/healthchecks-url",
                    ],
                ).stdout.strip()
                self.assertEqual(config_meta, "postgres:postgres 600")

                timer_active = harness.exec_in(
                    server,
                    ["systemctl", "is-active", "alexandria-healthcheck.timer"],
                    check=False,
                )
                self.assertEqual(
                    timer_active.stdout.strip(), "active", timer_active.stderr
                )
                timer_enabled = harness.exec_in(
                    server,
                    ["systemctl", "is-enabled", "alexandria-healthcheck.timer"],
                    check=False,
                )
                self.assertEqual(
                    timer_enabled.stdout.strip(), "enabled", timer_enabled.stderr
                )
                timers = harness.exec_in(
                    server,
                    ["systemctl", "list-timers", "--all", "--no-pager"],
                    check=False,
                ).stdout
                self.assertIn("alexandria-healthcheck.timer", timers)
                timer_show = harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "show",
                        "alexandria-healthcheck.timer",
                        "-p",
                        "TimersCalendar",
                        "-p",
                        "AccuracyUSec",
                        "-p",
                        "Persistent",
                    ],
                    check=False,
                ).stdout
                self.assertIn("OnCalendar=*-*-* *:00/5:00", timer_show)
                self.assertIn("AccuracyUSec=1s", timer_show)
                self.assertIn("Persistent=no", timer_show)
                service_show = harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "show",
                        "alexandria-healthcheck.service",
                        "-p",
                        "User",
                        "-p",
                        "Type",
                    ],
                    check=False,
                ).stdout
                self.assertIn("User=postgres", service_show)
                self.assertIn("Type=oneshot", service_show)

                second = self._run_database(harness, server, extra_vars)
                self.assertEqual(second.returncode, 0, second.diagnostics())
                self.assertEqual(second.failed, 0, second.diagnostics())
                self.assertEqual(
                    second.changed,
                    0,
                    f"second database playbook run must change nothing\n{second.diagnostics()}",
                )

                # Stop the timer so background ticks cannot race ping assertions.
                harness.exec_in(
                    server, ["systemctl", "stop", "alexandria-healthcheck.timer"]
                )

                def expect_run(
                    context: str,
                    should_pass: bool,
                    *,
                    path_prefix: str | None = None,
                ) -> None:
                    stub.clear()
                    result, _ = self._run_healthcheck(
                        harness, server, path_prefix=path_prefix
                    )
                    if should_pass:
                        self.assertEqual(
                            result.returncode, 0, f"{context}: check must pass"
                        )
                    else:
                        self.assertNotEqual(
                            result.returncode, 0, f"{context}: check must fail"
                        )
                    self._expect_healthcheck_ping(
                        stub, fail=not should_pass, context=context
                    )

                stub.clear()
                service_start = harness.exec_in(
                    server,
                    ["systemctl", "start", "alexandria-healthcheck.service"],
                    check=False,
                    timeout=60,
                )
                self.assertNotEqual(
                    service_start.returncode,
                    0,
                    "healthcheck service must report failure before any backups",
                )
                self._expect_healthcheck_ping(
                    stub, fail=True, context="service missing backups and dumps"
                )

                full = harness.exec_in(
                    server,
                    ["systemctl", "start", "pgbackrest-full.service"],
                    check=False,
                    timeout=180,
                )
                self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
                self._wait_for_archive_idle(harness, server)
                expect_run("logical dump missing", False)

                dump = harness.exec_in(
                    server,
                    ["systemctl", "start", "alexandria-logical-dump.service"],
                    check=False,
                    timeout=180,
                )
                self.assertEqual(dump.returncode, 0, dump.stdout + dump.stderr)
                self._wait_for_archive_idle(harness, server)
                ready = harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "find /srv/pgdata/19/main/pg_wal/archive_status "
                        "-name '*.ready' -print",
                    ],
                ).stdout.strip()
                self.assertEqual(
                    ready, "", "idle database must have no waiting .ready WAL files"
                )
                expect_run("baseline idle database pass", True)

                # Mounts: wrong source and absent mount.
                harness.exec_in(server, ["umount", "/srv/pgbackrest"])
                harness.exec_in(
                    server,
                    ["mount", "--bind", NFS_SHARE_DIRECTORY, "/srv/pgbackrest"],
                )
                try:
                    expect_run("mounts wrong source", False)
                finally:
                    harness.exec_in(
                        server, ["umount", "/srv/pgbackrest"], check=False
                    )
                    harness.exec_in(server, ["mount", "/srv/pgbackrest"])
                expect_run("mounts restored", True)
                harness.exec_in(server, ["umount", "/srv/pgbackrest"])
                try:
                    expect_run("mounts absent", False)
                finally:
                    harness.exec_in(server, ["mount", "/srv/pgbackrest"])
                expect_run("mounts remounted", True)

                # pgdata absent; lazy detach keeps the running server's open files.
                harness.exec_in(server, ["umount", "-l", "/srv/pgdata"])
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "mkdir -p /srv/pgdata/19/main/pg_wal/archive_status && "
                        "chown -R postgres:postgres /srv/pgdata/19",
                    ],
                )
                self.assertEqual(
                    harness.exec_in(
                        server,
                        ["systemctl", "is-active", "postgresql@19-main.service"],
                        check=False,
                    ).stdout.strip(),
                    "active",
                )
                try:
                    expect_run("pgdata not mounted", False)
                finally:
                    harness.exec_in(server, ["mount", "/srv/pgdata"], check=False)
                expect_run("pgdata remounted", True)

                # PostgreSQL.
                harness.exec_in(
                    server, ["systemctl", "stop", "postgresql@19-main.service"]
                )
                try:
                    expect_run("postgresql stopped", False)
                finally:
                    harness.exec_in(
                        server, ["systemctl", "start", "postgresql@19-main.service"]
                    )
                    self._wait_for_postgres(harness, server)
                expect_run("postgresql restored", True)

                # Archive: an old .ready file is a waiting WAL segment.
                old_ready = (
                    "/srv/pgdata/19/main/pg_wal/archive_status/"
                    "0000000100000000000000FE.ready"
                )
                harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "sh",
                        "-c",
                        f"touch -d '20 minutes ago' {old_ready}",
                    ],
                )
                try:
                    expect_run("archive old ready WAL", False)
                finally:
                    harness.exec_in(
                        server,
                        ["sudo", "-u", "postgres", "rm", "-f", old_ready],
                        check=False,
                    )
                expect_run("archive cleared", True)

                # Backup: last success older than 26h, then last full older than 8d.
                real_info = self._pgbackrest(
                    harness, server, "--stanza=main", "--output=json", "info"
                )
                self.assertEqual(real_info.returncode, 0, real_info.stdout + real_info.stderr)
                info_data = json.loads(real_info.stdout)
                now = time.time()
                old_success = json.loads(json.dumps(info_data))
                for stanza in old_success:
                    for backup in stanza.get("backup", []):
                        timestamp = backup.setdefault("timestamp", {})
                        timestamp["start"] = now - 27 * 3600 - 3600
                        timestamp["stop"] = now - 27 * 3600
                fake_dir = self._install_fake_pgbackrest_info(
                    harness, server, old_success
                )
                try:
                    expect_run(
                        "backup success older than 26 hours",
                        False,
                        path_prefix=fake_dir,
                    )
                finally:
                    harness.exec_in(server, ["rm", "-rf", fake_dir], check=False)
                expect_run("backup recent restored", True)

                old_full = json.loads(json.dumps(info_data))
                stanza = old_full[0]
                full_entry = None
                for backup in stanza.get("backup", []):
                    if backup.get("type") == "full":
                        full_entry = backup
                        backup["timestamp"] = {
                            "start": now - 9 * 86400 - 3600,
                            "stop": now - 9 * 86400,
                        }
                self.assertIsNotNone(full_entry, real_info.stdout)
                recent_diff = json.loads(json.dumps(full_entry))
                recent_diff["type"] = "diff"
                recent_diff["label"] = "20990101-000000F_00000000"
                recent_diff["timestamp"] = {
                    "start": now - 7200,
                    "stop": now - 3600,
                }
                stanza.setdefault("backup", []).append(recent_diff)
                fake_dir = self._install_fake_pgbackrest_info(
                    harness, server, old_full
                )
                try:
                    expect_run(
                        "backup last full older than 8 days",
                        False,
                        path_prefix=fake_dir,
                    )
                finally:
                    harness.exec_in(server, ["rm", "-rf", fake_dir], check=False)
                expect_run("backup recent full restored", True)

                # Logical dump: newest set older than 8 days.
                sets = self._logical_dump_sets(harness, server)
                self.assertEqual(len(sets), 1, sets)
                current_set = sets[0]
                old_set = (
                    datetime.now(timezone.utc) - timedelta(days=9)
                ).strftime("%Y%m%dT%H%M%SZ")
                harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "sh",
                        "-c",
                        "cd /srv/pgbackrest/logical && "
                        f"mv {current_set} {old_set} && "
                        f"touch -d '9 days ago' {old_set}",
                    ],
                )
                try:
                    expect_run("logical dump older than 8 days", False)
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sudo",
                            "-u",
                            "postgres",
                            "sh",
                            "-c",
                            "cd /srv/pgbackrest/logical && "
                            f"mv {old_set} {current_set} && touch {current_set}",
                        ],
                    )
                expect_run("logical dump restored recent", True)

                # Capacity: fill the controlled tmpfs past 70 percent.
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "dd if=/dev/zero of=/mnt/hc-cap/fill bs=1M count=8 status=none",
                    ],
                )
                try:
                    expect_run("capacity at least 70 percent full", False)
                finally:
                    harness.exec_in(server, ["rm", "-f", "/mnt/hc-cap/fill"])
                expect_run("capacity below 70 percent", True)

                # TLS: install a short-lived certificate on the live server.
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "cp -a /etc/postgresql/19/main/server.crt /root/hc-orig.crt && "
                        "cp -a /etc/postgresql/19/main/server.key /root/hc-orig.key && "
                        "openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 5 "
                        "-subj /CN=test.invalid -keyout /root/hc-short.key "
                        "-out /root/hc-short.crt >/dev/null 2>&1 && "
                        "install -o postgres -g postgres -m 0644 /root/hc-short.crt "
                        "/etc/postgresql/19/main/server.crt && "
                        "install -o postgres -g postgres -m 0600 /root/hc-short.key "
                        "/etc/postgresql/19/main/server.key",
                    ],
                    timeout=120,
                )
                try:
                    harness.exec_in(
                        server,
                        ["systemctl", "restart", "postgresql@19-main.service"],
                    )
                    self._wait_for_postgres(harness, server)
                    expect_run("TLS certificate expires within 30 days", False)
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            "install -o postgres -g postgres -m 0644 /root/hc-orig.crt "
                            "/etc/postgresql/19/main/server.crt && "
                            "install -o postgres -g postgres -m 0600 /root/hc-orig.key "
                            "/etc/postgresql/19/main/server.key",
                        ],
                    )
                    harness.exec_in(
                        server,
                        ["systemctl", "restart", "postgresql@19-main.service"],
                    )
                    self._wait_for_postgres(harness, server)
                self._wait_for_archive_idle(harness, server)
                expect_run("TLS certificate restored", True)
        self.assertEqual(harness.remaining_resources(), [])

    def test_healthcheck_nfs_unreachable_finishes_and_fails(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                healthcheck_url = f"{stub.base_url}{HEALTHCHECK_PATH}"
                extra_vars = self._database_vars(harness, disk.device)
                extra_vars.update(
                    {
                        "postgresql_healthchecks_url": healthcheck_url,
                        "postgresql_healthcheck_capacity_paths": ["/mnt/hc-cap"],
                    }
                )
                first = self._run_database(harness, server, extra_vars)
                self.assertEqual(first.returncode, 0, first.diagnostics())
                harness.exec_in(
                    server, ["systemctl", "stop", "alexandria-healthcheck.timer"]
                )
                mounted = harness.exec_in(
                    server,
                    ["findmnt", "-n", "-o", "TARGET", "--mountpoint", "/srv/pgbackrest"],
                    check=False,
                )
                self.assertEqual(mounted.returncode, 0, mounted.stdout + mounted.stderr)
                harness.exec_in(server, ["systemctl", "stop", "nfs-server.service"])
                self.assertFalse(
                    harness.tcp_connect(server, "127.0.0.1", 2049, timeout=1.0),
                    "NFS server port 2049 must be closed for the unreachable test",
                )
                stub.clear()
                result, elapsed = self._run_healthcheck(
                    harness, server, timeout=65
                )
                self.assertLess(
                    elapsed,
                    60.0,
                    f"health check took {elapsed:.1f}s with NFS unreachable",
                )
                self.assertNotEqual(
                    result.returncode, 0, "health check must fail with NFS unreachable"
                )
                self._expect_healthcheck_ping(
                    stub, fail=True, context="NFS unreachable"
                )
        self.assertEqual(harness.remaining_resources(), [])


if __name__ == "__main__":
    unittest.main()
