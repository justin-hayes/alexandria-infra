from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from docker_harness import (  # noqa: E402
    CLIENT_ADDRESS,
    SERVER_ADDRESS,
    DockerHarness,
    ServerImage,
    require_docker,
)


CERT_NAME = "postgres.infra.justinhayes.me"
REFUSED_ADDRESS = "172.31.108.21"
TEST_DB = "pgtestdb"
TEST_LOGIN = "pgtest"
TEST_PASSWORD = "pgtest-password"
READONLY_LOGIN = "pgtest_ro"
READONLY_PASSWORD = "pgtest-ro-password"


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
                "--address",
                SERVER_ADDRESS,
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
        data_device: str,
        *,
        clients: list[dict[str, str]] | None = None,
        include_cert: bool = True,
        include_key: bool = True,
    ) -> dict[str, object]:
        if clients is None:
            clients = [
                {
                    "name": "testclient",
                    "address": CLIENT_ADDRESS,
                    "database": TEST_DB,
                    "login": TEST_LOGIN,
                }
            ]
        values: dict[str, object] = {
            "postgresql_data_device": data_device,
            "postgresql_listen_address": SERVER_ADDRESS,
            "postgresql_clients": clients,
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
    ):
        return harness.run_playbook(
            "ansible/playbooks/database.yml",
            groups={"standalone": [server], "database": [server]},
            limit=server,
            extra_vars=extra_vars,
            timeout=timeout,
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

    def _psql_value(self, harness: DockerHarness, server: str, sql: str) -> str:
        result = harness.exec_in(
            server,
            ["sudo", "-u", "postgres", "psql", "-Atqc", sql],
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
                "apt-get install -y -qq --no-install-recommends postgresql-client ca-certificates",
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
    ) -> subprocess.CompletedProcess[str]:
        connection = (
            f"host={CERT_NAME} port=5432 dbname={dbname} user={user} "
            f"sslmode={sslmode} sslrootcert=/tmp/pg-ca.crt"
        )
        return harness.exec_in(
            client,
            ["psql", connection, "-Atqc", "SELECT 1"],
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
                "172.31.108.0/24",
                "0.0.0.0/0",
                "172.31.108.*",
                "0.0.0.0",
                "255.255.255.255",
            ):
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(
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
                    "/dev/does-not-exist",
                    clients=[
                        {
                            "name": "badadmin",
                            "address": CLIENT_ADDRESS,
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
                    "address": CLIENT_ADDRESS,
                    "database": TEST_DB,
                    "login": TEST_LOGIN,
                }
            ]

            wrong_size = harness.attach_loop_disk(size_gib=49, name="wrong-size")
            try:
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(wrong_size.device, clients=clients),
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
                    self._database_vars(unrecognized.device, clients=clients),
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
                        self._database_vars(mounted_elsewhere.device, clients=clients),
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
            uuid_before = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertTrue(uuid_before)

            result = self._run_database(harness, server, self._database_vars(disk.device))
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
                address=CLIENT_ADDRESS,
                extra_args=("--add-host", f"{CERT_NAME}:{SERVER_ADDRESS}"),
            )
            refused = harness.start_client("refused", address=REFUSED_ADDRESS)

            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())

            clients = [
                {
                    "name": "testclient",
                    "address": CLIENT_ADDRESS,
                    "database": TEST_DB,
                    "login": TEST_LOGIN,
                },
                {
                    "name": "testclient",
                    "address": CLIENT_ADDRESS,
                    "database": TEST_DB,
                    "login": READONLY_LOGIN,
                },
            ]
            extra_vars = self._database_vars(disk.device, clients=clients)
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
                harness.tcp_connect(refused, SERVER_ADDRESS, 5432, timeout=3.0),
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
            self.assertIn(SERVER_ADDRESS, listen_addresses)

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
                self.assertIn(fields[3], {CLIENT_ADDRESS, f"{CLIENT_ADDRESS}/32"}, row)
                if fields[3] == CLIENT_ADDRESS:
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
            self.assertIn(SERVER_ADDRESS, listen_hosts)
            self.assertTrue(listen_hosts <= {"127.0.0.1", "::1", SERVER_ADDRESS}, listen_hosts)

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
                if CLIENT_ADDRESS in line and "5432" in line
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
            self.assertFalse(harness.tcp_connect(allowed, SERVER_ADDRESS, 5432, timeout=2.0))
        self.assertEqual(harness.remaining_resources(), [])


if __name__ == "__main__":
    unittest.main()
