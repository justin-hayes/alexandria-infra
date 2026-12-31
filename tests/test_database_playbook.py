from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from docker_harness import (  # noqa: E402
    NFS_EXPORT_PATH,
    NFS_EXPORT_ROOT,
    NFS_SHARE_DIRECTORY,
    DockerHarness,
    HttpStub,
    ServerImage,
    require_docker,
)
from playbook_test_support import (  # noqa: E402
    BWS_CANARY,
    BWS_OTHER_TOKEN,
    BWS_SERVER_URL,
    BWS_TEST_TOKEN,
    CERT_NAME,
    MOUSEION_DB,
    MOUSEION_LOGIN,
    MOUSEION_PASSWORD,
    MOUSEION_READONLY_LOGIN,
    MOUSEION_READONLY_PASSWORD,
    MOUSEION_TOKEN_VAR,
    OTHER_APP,
    OTHER_DB,
    OTHER_LOGIN,
    OTHER_PASSWORD,
    OTHER_READONLY_LOGIN,
    OTHER_READONLY_PASSWORD,
    OTHER_TOKEN_VAR,
    PlaybookTestSupport,
)
from shard_selection import select_shard  # noqa: E402


TEST_DB = "pgtestdb"
TEST_LOGIN = "pgtest"
TEST_PASSWORD = "pgtest-password"
READONLY_LOGIN = "pgtest_ro"
READONLY_PASSWORD = "pgtest-ro-password"

BACKUP_CIPHER_PASS = "test-pgbackrest-cipher-pass"
BACKUP_WRONG_CIPHER = "test-pgbackrest-wrong-cipher-pass"
BACKUP_MARKER = "pgbackrest-plaintext-marker-6b1d9f"
PITR_BEFORE = "before-target-row"
PITR_AFTER = "after-target-row"
LOGICAL_DUMP_KEY = "test-logical-dump-key"
LOGICAL_DUMP_MARKERS = {
    MOUSEION_DB: "logical-dump-mouseion-marker-4c7e2a",
    OTHER_DB: "logical-dump-otherapp-marker-9f1b3c",
}
LOGICAL_DUMP_MARKER = LOGICAL_DUMP_MARKERS[MOUSEION_DB]
LOGICAL_DUMP_EXTRA_SUFFIX = "-second-table"
HEALTHCHECK_PATH_ID = "hc-check-id-78d3a1"
HEALTHCHECK_PATH = f"/{HEALTHCHECK_PATH_ID}"
HEALTHCHECK_DEFAULT_URL = "http://healthchecks.invalid/token"
HEALTH_METRICS_PATH = "/var/lib/alexandria/metrics/health.prom"
HEALTH_CHECK_NAMES = (
    "mounts",
    "postgresql",
    "archive",
    "backup",
    "logical_dump",
    "capacity",
    "tls",
)

# Approximate seconds per test, used only to balance CI shards and to start the
# longest tests first. A test missing here still runs; it is just assumed to be of
# average length. Values are the averages of three CI runs on 2026-12-26 with one
# test at a time.
TEST_SECONDS = {
    "test_server_tls_admission_restart_and_idempotence": 344,
    "test_mouseion_app_database_logins_and_passwords": 324,
    "test_pgbackrest_backup_encryption_point_in_time_restore_and_share_boot": 262,
    "test_weekly_encrypted_logical_dumps_retention_and_failure": 189,
    "test_healthcheck_signals_pings_and_timer": 180,
    "test_labelled_pgdata_disk_is_mounted_without_formatting": 137,
    "test_healthcheck_nfs_unreachable_finishes_and_fails": 109,
    "test_bad_pgdata_mount_and_absent_disk_keep_postgres_stopped": 79,
    "test_machine_metrics_reach_only_the_admitted_address": 197,
    "test_postgresql_metrics_reach_only_the_admitted_address": 378,
    "test_non_exact_client_addresses_are_refused": 48,
    "test_disk_guard_refuses_wrong_size_unrecognized_and_mounted_elsewhere": 43,
    "test_non_exact_metrics_address_is_refused": 37,
    "test_missing_backup_share_and_cipher_variables_are_named": 29,
    "test_missing_certificate_vault_variables_are_named": 6,
    "test_client_admission_gives_dev01_only_the_readonly_login": 1,
}
DEFAULT_TEST_SECONDS = 120


def _test_classes() -> list[type[unittest.TestCase]]:
    """Return every TestCase subclass defined in this module."""
    classes = {
        value
        for value in globals().values()
        if isinstance(value, type)
        and issubclass(value, unittest.TestCase)
        and value is not unittest.TestCase
        and value.__module__ == __name__
    }
    return sorted(classes, key=lambda cls: cls.__name__)


def _test_names(
    loader: unittest.TestLoader,
) -> dict[str, tuple[type[unittest.TestCase], str]]:
    cases: dict[str, tuple[type[unittest.TestCase], str]] = {}
    for cls in _test_classes():
        for method in loader.getTestCaseNames(cls):
            cases[f"{cls.__name__}.{method}"] = (cls, method)
    return cases


def _shard_names(names: set[str], shard: str) -> set[str]:
    """Return the test names in ``shard`` ("INDEX/COUNT", counting from 1)."""
    weights = {
        name: TEST_SECONDS.get(name, TEST_SECONDS.get(name.rsplit(".", 1)[-1]))
        for name in names
        if name in TEST_SECONDS or name.rsplit(".", 1)[-1] in TEST_SECONDS
    }
    return select_shard(
        names,
        weights=weights,
        default_weight=DEFAULT_TEST_SECONDS,
        selector=shard,
        variable="DATABASE_TEST_SHARD",
    )


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Run every test, or only one shard when ``DATABASE_TEST_SHARD`` is set."""
    shard = os.environ.get("DATABASE_TEST_SHARD")
    if not shard:
        return tests
    cases = _test_names(loader)
    selected = _shard_names(set(cases), shard)
    return unittest.TestSuite(
        cases[name][0](cases[name][1]) for name in sorted(selected)
    )


class DatabaseClientGroupVarsTests(unittest.TestCase):
    """The real group variables admit the three Nodes, and dev01 read-only."""

    def test_client_admission_gives_dev01_only_the_readonly_login(self) -> None:
        database_vars = yaml.safe_load(
            (ROOT / "ansible/group_vars/database.yml").read_text(encoding="utf-8")
        )
        shared_vars = yaml.safe_load(
            (ROOT / "ansible/group_vars/all/vars.yml").read_text(encoding="utf-8")
        )
        nodes = {node["name"]: node["address"] for node in shared_vars["talos_nodes"]}
        self.assertEqual(
            nodes,
            {
                "node01": "192.168.0.10",
                "node02": "192.168.0.11",
                "node03": "192.168.0.12",
            },
        )
        clients = database_vars["postgresql_clients"]
        mouseion = sorted(
            (client["name"], client["address"], client["database"])
            for client in clients
            if client["login"] == "mouseion"
        )
        self.assertEqual(
            mouseion,
            sorted((name, address, "mouseion") for name, address in nodes.items()),
        )
        readonly = sorted(
            (client["name"], client["address"], client["database"])
            for client in clients
            if client["login"] == "mouseion_readonly"
        )
        self.assertEqual(readonly, [("dev01", "192.168.0.100", "mouseion")])


class DatabasePlaybookTests(PlaybookTestSupport, unittest.TestCase):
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
        cls.ca_dir = ca_dir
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
        remote_user: str = "root",
    ):
        return harness.run_playbook(
            "ansible/playbooks/database.yml",
            groups={"standalone": [server], "database": [server]},
            limit=server,
            extra_vars=extra_vars,
            timeout=timeout,
            verbosity=verbosity,
            extra_env=extra_env,
            remote_user=remote_user,
        )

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

    def _start_held_psql_connection(
        self,
        harness: DockerHarness,
        client: str,
        *,
        user: str,
        dbname: str,
        password: str,
    ) -> None:
        connection = (
            f"host={CERT_NAME} port=5432 dbname={dbname} user={user} "
            "sslmode=verify-full sslrootcert=/tmp/pg-ca.crt"
        )
        script = (
            "import os, pathlib, subprocess, time\n"
            "env = os.environ.copy()\n"
            f"env['PGPASSWORD'] = {json.dumps(password)}\n"
            "env['PGCONNECT_TIMEOUT'] = '5'\n"
            f"connection = {json.dumps(connection)}\n"
            "process = subprocess.Popen(\n"
            "    ['stdbuf', '-oL', 'psql', connection, '-X', '-Atq', '-v', 'ON_ERROR_STOP=1'],\n"
            "    stdin=subprocess.PIPE,\n"
            "    stdout=subprocess.PIPE,\n"
            "    stderr=subprocess.PIPE,\n"
            "    text=True,\n"
            "    bufsize=1,\n"
            "    env=env,\n"
            ")\n"
            "def query(sql):\n"
            "    process.stdin.write(sql + '\\n')\n"
            "    process.stdin.flush()\n"
            "    return process.stdout.readline().strip()\n"
            "first = query(\"SELECT 'connected';\")\n"
            "if first != 'connected':\n"
            "    pathlib.Path('/tmp/hold-connected').write_text('failed\\n')\n"
            "    raise SystemExit(1)\n"
            "pathlib.Path('/tmp/hold-connected').write_text(first + '\\n')\n"
            "deadline = time.time() + 300\n"
            "while not os.path.exists('/tmp/hold-go'):\n"
            "    if process.poll() is not None:\n"
            "        pathlib.Path('/tmp/hold-after').write_text('connection-lost\\n')\n"
            "        raise SystemExit(1)\n"
            "    if time.time() > deadline:\n"
            "        pathlib.Path('/tmp/hold-after').write_text('timeout\\n')\n"
            "        raise SystemExit(1)\n"
            "    time.sleep(0.1)\n"
            "second = query(\"SELECT 'still-alive';\")\n"
            "if second != 'still-alive':\n"
            "    pathlib.Path('/tmp/hold-after').write_text('failed: ' + second + '\\n')\n"
            "    raise SystemExit(1)\n"
            "pathlib.Path('/tmp/hold-after').write_text(second + '\\n')\n"
            "process.stdin.write('\\\\q\\n')\n"
            "process.stdin.flush()\n"
            "try:\n"
            "    process.wait(timeout=10)\n"
            "except subprocess.TimeoutExpired:\n"
            "    process.kill()\n"
        )
        harness.exec_in(
            client,
            [
                "sh",
                "-c",
                "cat > /tmp/hold-connection.py && chmod 0700 /tmp/hold-connection.py",
            ],
            input=script,
        )
        harness.exec_detached(client, ["python3", "/tmp/hold-connection.py"])

    def _wait_for_client_file(
        self,
        harness: DockerHarness,
        client: str,
        path: str,
        timeout: float = 30.0,
    ) -> str:
        deadline = time.monotonic() + timeout
        content = ""
        while time.monotonic() < deadline:
            content = harness.exec_in(
                client,
                ["sh", "-c", f"test -s {path} && cat {path} || true"],
                check=False,
            ).stdout.strip()
            if content:
                return content
            time.sleep(0.2)
        return content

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
            base = self._database_vars(
                harness,
                "/dev/does-not-exist",
                clients=[
                    {
                        "name": "testclient",
                        "address": harness.client_address,
                        "database": TEST_DB,
                        "login": TEST_LOGIN,
                    }
                ],
            )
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

            for database, login in (
                ("all", TEST_LOGIN),
                ("sameuser", TEST_LOGIN),
                ("samerole", TEST_LOGIN),
                ("replication", TEST_LOGIN),
                ("postgres", TEST_LOGIN),
                ("template0", TEST_LOGIN),
                ("template1", TEST_LOGIN),
                (TEST_DB, "all"),
                (TEST_DB, "postgres"),
            ):
                bad = self._run_database(
                    harness,
                    server,
                    self._database_vars(
                        harness,
                        "/dev/does-not-exist",
                        clients=[
                            {
                                "name": "badreserved",
                                "address": harness.client_address,
                                "database": database,
                                "login": login,
                            }
                        ],
                    ),
                )
                self.assertNotEqual(bad.returncode, 0, f"{database}/{login}\n{bad.diagnostics()}")

            for listen in (
                "localhost",
                "127.0.0.1,127.0.0.2",
                "0.0.0.0",
                "255.255.255.255",
                f"{harness.server_address}/24",
                "::1",
            ):
                bad_listen = dict(base)
                bad_listen["postgresql_listen_address"] = listen
                result = self._run_database(harness, server, bad_listen)
                self.assertNotEqual(result.returncode, 0, f"{listen}\n{result.diagnostics()}")
                self.assertIn(
                    "single exact PostgreSQL listen address",
                    result.stdout + result.stderr,
                )

            for app in (
                {
                    "name": "missingtoken",
                    "database": "missingtokendb",
                    "login": "missingtoken",
                    "password_key": "missingtoken.database.password",
                    "connection_limit": 20,
                    "read_only": {
                        "login": "missingtoken_ro",
                        "password_key": "missingtoken.database-readonly.password",
                        "connection_limit": 5,
                    },
                },
                {
                    "name": "maintenanceapp",
                    "database": "template1",
                    "login": "maintenanceapp",
                    "password_key": "maintenanceapp.database.password",
                    "connection_limit": 20,
                    "token_var": "vault_bitwarden_missingapp_token",
                    "read_only": {
                        "login": "maintenanceapp_ro",
                        "password_key": "maintenanceapp.database-readonly.password",
                        "connection_limit": 5,
                    },
                },
            ):
                bad_app = self._run_database(
                    harness,
                    server,
                    self._database_vars(harness, "/dev/does-not-exist", apps=[app]),
                )
                self.assertNotEqual(bad_app.returncode, 0, bad_app.diagnostics())
                output = bad_app.stdout + bad_app.stderr
                self.assertTrue(
                    "token_var" in output or "maintenance" in output,
                    output,
                )

            for path in (
                "/etc/postgresql/19/main/pg_hba.conf",
                "/etc/postgresql/19/main/conf.d/alexandria.conf",
            ):
                untouched = harness.exec_in(
                    server,
                    ["sh", "-c", f"test ! -e {path}"],
                    check=False,
                )
                self.assertEqual(untouched.returncode, 0, path)
        self.assertEqual(harness.remaining_resources(), [])

    def test_machine_metrics_reach_only_the_admitted_address(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            admitted = harness.start_client(
                "admitted", address=harness.client_address
            )
            other_address = harness.address(21)
            other = harness.start_client("other", address=other_address)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            for command in (
                ["ufw", "allow", "9100/tcp"],
                ["ufw", "allow", "9100/udp"],
                ["ufw", "allow", "9100", "comment", "node03 metrics"],
                [
                    "ufw",
                    "allow",
                    "from",
                    "203.0.113.50",
                    "to",
                    "any",
                    "port",
                    "9100",
                    "proto",
                    "tcp",
                ],
                ["ufw", "allow", "9187"],
            ):
                harness.exec_in(server, command, timeout=30)

            extra_vars = self._database_vars(harness, disk.device)
            extra_vars["metrics_client_address"] = harness.client_address
            first = self._run_database(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="machine metrics first run")

            metrics = self._scrape_metrics(
                harness, admitted, harness.server_address, 9100, "node_uname_info"
            )
            self.assertIn("node_uname_info", metrics)
            self.assertIn('name="prometheus-node-exporter.service"', metrics)
            self.assertNotIn('name="alexandria-healthcheck.service"', metrics)
            self.assertFalse(
                harness.tcp_connect(
                    other, harness.server_address, 9100, timeout=3.0
                ),
                "another client must not reach port 9100",
            )

            metrics_ports = (9100, 9187)

            def metrics_firewall_rules() -> list[str]:
                added = harness.exec_in(server, ["ufw", "show", "added"]).stdout
                return sorted(
                    line
                    for line in added.splitlines()
                    if any(
                        re.search(rf"(?:^|[\s/]){port}(?:[/\s]|$)", line)
                        for port in metrics_ports
                    )
                )

            expected_metrics_rules = sorted(
                f"ufw allow from {harness.client_address} to {harness.server_address} "
                f"port {port} proto tcp comment 'node03 metrics'"
                for port in metrics_ports
            )
            self.assertEqual(
                metrics_firewall_rules(),
                expected_metrics_rules,
                "only the exact metrics firewall rules may remain",
            )
            repeat = self._run_database(harness, server, extra_vars)
            self._assert_zero_changes(
                repeat, server, context="machine metrics second run"
            )
            self.assertEqual(
                metrics_firewall_rules(),
                expected_metrics_rules,
                "the exact metrics firewall rules must be idempotent",
            )

            def app_firewall_rules() -> list[str]:
                added = harness.exec_in(server, ["ufw", "show", "added"]).stdout
                return sorted(
                    line for line in added.splitlines() if "port 5432" in line
                )

            app_rules_before = app_firewall_rules()
            self.assertTrue(app_rules_before, "the app client firewall rule must exist")

            changed_vars = dict(extra_vars)
            changed_vars["metrics_client_address"] = other_address
            second = self._run_database(harness, server, changed_vars)
            self._assert_server_ok(
                second, server, context="machine metrics address change"
            )
            self.assertGreater(second.changed, 0, second.diagnostics())
            self.assertFalse(
                harness.tcp_connect(
                    admitted, harness.server_address, 9100, timeout=3.0
                ),
                "the old metrics address must be refused after the address changes",
            )
            self.assertTrue(
                harness.tcp_connect(other, harness.server_address, 9100, timeout=3.0),
                "the new metrics address must reach port 9100",
            )
            expected_changed_metrics_rules = sorted(
                f"ufw allow from {other_address} to {harness.server_address} "
                f"port {port} proto tcp comment 'node03 metrics'"
                for port in metrics_ports
            )
            self.assertEqual(
                metrics_firewall_rules(),
                expected_changed_metrics_rules,
                "the changed address must replace the metrics firewall rules",
            )
            self.assertEqual(
                app_firewall_rules(),
                app_rules_before,
                "changing metrics_client_address must not change app client rules",
            )

            harness.stop_nfs_share(server)
            harness.restart_container(server, timeout=120)
            self._wait_for_systemd(harness, server)
            after_metrics = self._scrape_metrics(
                harness, other, harness.server_address, 9100, "node_uname_info", 90
            )
            self.assertIn("node_uname_info", after_metrics)
            after = harness.exec_in(
                server,
                [
                    "systemctl",
                    "show",
                    "-p",
                    "After",
                    "prometheus-node-exporter.service",
                ],
            ).stdout
            self.assertIn("network-online.target", after)
        self.assertEqual(harness.remaining_resources(), [])

    def test_non_exact_metrics_address_is_refused(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            for address in ("192.168.0.0/24", f"{harness.client_address}\n"):
                variables = self._database_vars(harness, "/dev/does-not-exist")
                variables["metrics_client_address"] = address
                result = self._run_database(harness, server, variables)
                self.assertNotEqual(
                    result.returncode, 0, f"{address!r}\n{result.diagnostics()}"
                )
                self.assertIn("exact IPv4", result.stdout + result.stderr)
        self.assertEqual(harness.remaining_resources(), [])

    def test_postgresql_metrics_reach_only_the_admitted_address(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            admitted = harness.start_client(
                "admitted", address=harness.client_address
            )
            other_address = harness.address(21)
            other = harness.start_client("other", address=other_address)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            token_secrets = self._app_token_secrets()
            stub, tokens_file, call_log = self._write_bws_stub(harness, token_secrets)
            extra_vars = self._app_extra_vars(harness, disk.device, stub)
            extra_vars["metrics_client_address"] = harness.client_address
            extra_env = self._bws_env(tokens_file, call_log)

            first = self._run_database(
                harness, server, extra_vars, extra_env=extra_env
            )
            self._assert_server_ok(first, server, context="postgresql metrics first run")

            metrics = self._scrape_metrics(
                harness, admitted, harness.server_address, 9187, "pg_up"
            )

            probe_script = (
                "import sys, urllib.error, urllib.request\n"
                "url = 'http://' + sys.argv[1] + ':' + sys.argv[2] + "
                "'/probe?target=postgresql%3A%2F%2Fprometheus%40127.0.0.1%3A5432%2Fpostgres'\n"
                "try:\n"
                "    response = urllib.request.urlopen(url, timeout=5)\n"
                "except urllib.error.HTTPError as error:\n"
                "    print(error.code)\n"
                "    raise SystemExit(0)\n"
                "print(response.status)\n"
            )
            probe = harness.exec_in(
                admitted,
                ["python3", "-c", probe_script, harness.server_address, "9187"],
                check=False,
                timeout=30,
            )
            self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
            self.assertEqual(
                probe.stdout.strip(),
                "404",
                "the PostgreSQL metrics front must not serve /probe",
            )

            def metric_samples(name: str) -> list[tuple[str, str]]:
                samples = []
                for line in metrics.splitlines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    fields = stripped.split()
                    if len(fields) < 2:
                        continue
                    sample = fields[0]
                    metric_name = sample.split("{", 1)[0]
                    if metric_name == name:
                        samples.append((sample[len(metric_name) :], fields[1]))
                return samples

            pg_up = metric_samples("pg_up")
            self.assertTrue(pg_up, metrics)
            self.assertTrue(
                all(float(value) == 1 for _, value in pg_up),
                f"pg_up must be 1 while PostgreSQL is running: {pg_up}",
            )
            archiver = metric_samples("pg_stat_archiver_failed_count")
            self.assertTrue(
                archiver,
                "pg_stat_archiver_failed_count must be exported",
            )
            app_sizes = [
                (labels, value)
                for labels, value in metric_samples("pg_database_size_bytes")
                if f'"{MOUSEION_DB}"' in labels
            ]
            self.assertTrue(
                app_sizes,
                f"pg_database_size_bytes must report the App database: "
                f"{metric_samples('pg_database_size_bytes')}",
            )
            self.assertGreater(float(app_sizes[0][1]), 0)

            self.assertFalse(
                harness.tcp_connect(other, harness.server_address, 9187, timeout=3.0),
                "another client must not reach port 9187",
            )

            refused_psql = harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "prometheus",
                    "psql",
                    "-X",
                    "-d",
                    MOUSEION_DB,
                    "-Atqc",
                    "SELECT 1",
                ],
                check=False,
                timeout=30,
            )
            self.assertNotEqual(
                refused_psql.returncode,
                0,
                refused_psql.stdout + refused_psql.stderr,
            )
            refused_output = refused_psql.stdout + refused_psql.stderr
            self.assertIn("permission denied for database", refused_output)
            self.assertIn(MOUSEION_DB, refused_output)

            def prometheus_memberships() -> str:
                return self._psql_value(
                    harness,
                    server,
                    "SELECT coalesce(string_agg(granted.rolname, ',' ORDER BY granted.rolname), '') "
                    "FROM pg_auth_members m "
                    "JOIN pg_roles granted ON granted.oid = m.roleid "
                    "JOIN pg_roles member ON member.oid = m.member "
                    "WHERE member.rolname = 'prometheus'",
                )

            self.assertEqual(prometheus_memberships(), "pg_monitor")
            prometheus_attributes = json.loads(
                self._psql_value(
                    harness,
                    server,
                    "SELECT json_build_object("
                    "'login', rolcanlogin, "
                    "'superuser', rolsuper, "
                    "'createdb', rolcreatedb, "
                    "'createrole', rolcreaterole, "
                    "'inherit', rolinherit, "
                    "'replication', rolreplication, "
                    "'bypassrls', rolbypassrls, "
                    "'connection_limit', rolconnlimit, "
                    "'has_password', rolpassword IS NOT NULL"
                    ")::text FROM pg_authid WHERE rolname = 'prometheus'",
                )
            )
            self.assertEqual(
                prometheus_attributes,
                {
                    "login": True,
                    "superuser": False,
                    "createdb": False,
                    "createrole": False,
                    "inherit": False,
                    "replication": False,
                    "bypassrls": False,
                    "connection_limit": 3,
                    "has_password": False,
                },
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_database "
                    "WHERE datdba = (SELECT oid FROM pg_roles WHERE rolname = 'prometheus')",
                ),
                "0",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relowner = (SELECT oid FROM pg_roles WHERE rolname = 'prometheus') "
                    "AND n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema'",
                    dbname=MOUSEION_DB,
                ),
                "0",
            )

            env_stat = harness.exec_in(
                server,
                ["stat", "-c", "%U:%G %a", "/etc/default/prometheus-postgres-exporter"],
            ).stdout.strip()
            self.assertEqual(env_stat, "prometheus:prometheus 640")
            after = harness.exec_in(
                server,
                [
                    "systemctl",
                    "show",
                    "-p",
                    "After",
                    "prometheus-postgres-exporter.service",
                ],
            ).stdout
            self.assertIn("network-online.target", after)

            harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "psql",
                    "-X",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-d",
                    "postgres",
                    "-c",
                    f"REVOKE pg_read_all_data FROM {MOUSEION_READONLY_LOGIN}; "
                    "CREATE ROLE metricgrantor LOGIN; "
                    "GRANT pg_read_all_data TO metricgrantor WITH ADMIN OPTION; "
                    "SET ROLE metricgrantor; "
                    "GRANT pg_read_all_data TO prometheus; "
                    "RESET ROLE; "
                    "GRANT pg_read_all_data TO prometheus WITH ADMIN OPTION; "
                    "SET ROLE prometheus; "
                    f"GRANT pg_read_all_data TO {MOUSEION_READONLY_LOGIN}; "
                    "RESET ROLE; "
                    "ALTER ROLE prometheus CONNECTION LIMIT 7; "
                    "CREATE TYPE prometheus_owned_enum AS ENUM ('a'); "
                    "ALTER TYPE prometheus_owned_enum OWNER TO prometheus",
                ],
            )
            delegated_grantors = self._psql_value(
                harness,
                server,
                "SELECT count(*) FROM pg_auth_members m "
                "JOIN pg_roles granted ON granted.oid = m.roleid "
                "JOIN pg_roles member ON member.oid = m.member "
                "JOIN pg_roles grantor ON grantor.oid = m.grantor "
                "WHERE granted.rolname = 'pg_read_all_data' "
                "AND member.rolname = 'mouseion_readonly' "
                "AND grantor.rolname = 'prometheus'",
            )
            self.assertEqual(
                delegated_grantors,
                "1",
                "the drift setup must delegate mouseion_readonly's membership "
                "through the exporter role",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT rolconnlimit FROM pg_roles WHERE rolname = 'prometheus'",
                ),
                "7",
            )
            self.assertIn("pg_read_all_data", prometheus_memberships())
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_type t "
                    "JOIN pg_namespace n ON n.oid = t.typnamespace "
                    "WHERE t.typowner = (SELECT oid FROM pg_roles WHERE rolname = 'prometheus') "
                    "AND t.typname = 'prometheus_owned_enum' "
                    "AND n.nspname NOT LIKE 'pg_%' "
                    "AND n.nspname <> 'information_schema'",
                ),
                "1",
            )

            corrected = self._run_database(
                harness, server, extra_vars, extra_env=extra_env
            )
            self._assert_server_ok(
                corrected, server, context="postgresql metrics role correction"
            )
            self.assertGreater(corrected.changed, 0, corrected.diagnostics())
            self.assertEqual(prometheus_memberships(), "pg_monitor")
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_has_role('mouseion_readonly', 'pg_read_all_data', 'MEMBER')",
                ),
                "t",
                "one apply must leave mouseion_readonly with pg_read_all_data",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT has_database_privilege('mouseion_readonly', 'mouseion', 'CONNECT')",
                ),
                "t",
            )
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
                    "SELECT count(*) FROM pg_auth_members m "
                    "JOIN pg_roles granted ON granted.oid = m.roleid "
                    "JOIN pg_roles member ON member.oid = m.member "
                    "JOIN pg_roles grantor ON grantor.oid = m.grantor "
                    "WHERE granted.rolname = 'pg_read_all_data' "
                    "AND member.rolname = 'mouseion_readonly' "
                    "AND grantor.rolname = 'prometheus'",
                ),
                "0",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT rolconnlimit FROM pg_roles WHERE rolname = 'prometheus'",
                ),
                "3",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_namespace "
                    "WHERE nspowner = (SELECT oid FROM pg_roles WHERE rolname = 'prometheus')",
                ),
                "0",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_type t "
                    "JOIN pg_namespace n ON n.oid = t.typnamespace "
                    "WHERE t.typowner = (SELECT oid FROM pg_roles WHERE rolname = 'prometheus') "
                    "AND n.nspname NOT LIKE 'pg_%' "
                    "AND n.nspname <> 'information_schema'",
                ),
                "0",
            )

            second = self._run_database(
                harness, server, extra_vars, extra_env=extra_env
            )
            self._assert_zero_changes(
                second, server, context="postgresql metrics second run"
            )

            locked_database = "prometheus_locked_ownership"
            self._psql_value(
                harness,
                server,
                f"CREATE DATABASE {locked_database}",
            )
            self._psql_value(
                harness,
                server,
                "CREATE TABLE exporter_owned_table (id integer); "
                "ALTER TABLE exporter_owned_table OWNER TO prometheus",
                dbname=locked_database,
            )
            self._psql_value(
                harness,
                server,
                f"ALTER DATABASE {locked_database} ALLOW_CONNECTIONS false",
            )
            locked = self._run_database(
                harness, server, extra_vars, extra_env=extra_env
            )
            self.assertNotEqual(locked.returncode, 0, locked.diagnostics())
            locked_output = locked.stdout + locked.stderr
            self.assertIn(locked_database, locked_output)
            self.assertIn("still owns objects", locked_output)
            self.assertIn("connections disallowed", locked_output)

            harness.exec_in(
                server,
                ["systemctl", "stop", "postgresql@19-main.service"],
                timeout=60,
            )
            last = self._scrape_metrics(
                harness,
                admitted,
                harness.server_address,
                9187,
                "pg_up 0",
                timeout=90,
            )
            pg_down = False
            for line in last.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                fields = stripped.split()
                if len(fields) < 2:
                    continue
                if (
                    fields[0].split("{", 1)[0] == "pg_up"
                    and float(fields[1]) == 0
                ):
                    pg_down = True
                    break
            self.assertTrue(
                pg_down,
                f"PostgreSQL exporter must report pg_up 0 when PostgreSQL is stopped: "
                f"{last[:500]}",
            )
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

            oversized = harness.attach_loop_disk(size_gib=51, name="oversized")
            try:
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(harness, oversized.device, clients=clients),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                output = result.stdout + result.stderr
                self.assertIn(oversized.device, output)
                self.assertIn("50 GiB", output)
            finally:
                harness.detach_loop_disk(oversized)

            small_labelled = harness.attach_loop_disk(size_gib=49, name="small-labelled")
            try:
                self._mkfs_ext4(small_labelled.device, "pgdata")
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(harness, small_labelled.device, clients=clients),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                output = result.stdout + result.stderr
                self.assertIn(small_labelled.device, output)
                self.assertIn("smaller than the 50 GiB", output)
            finally:
                harness.detach_loop_disk(small_labelled)

            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "printf 'not a device\\n' > /srv/regular-device && "
                    "mknod /srv/fake-block b 240 0",
                ],
            )
            for device, expected in (
                ("/dev/loop999", "existing block device"),
                ("/dev/null", "existing block device"),
                ("/srv/regular-device", "existing block device"),
                ("/srv/fake-block", "must be the P2 scsi1 by-id device"),
            ):
                result = self._run_database(
                    harness,
                    server,
                    self._database_vars(harness, device, clients=clients),
                )
                self.assertNotEqual(result.returncode, 0, f"{device}\n{result.diagnostics()}")
                self.assertIn(expected, result.stdout + result.stderr, device)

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
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "set -eu; useradd -m -s /bin/sh -G sudo deploy; "
                    "printf 'deploy ALL=(ALL) NOPASSWD:ALL\\n' > /etc/sudoers.d/deploy; "
                    "chmod 0440 /etc/sudoers.d/deploy",
                ],
            )
            disk = harness.attach_loop_disk(size_gib=51, name="preformatted")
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
            baseline = self._run_baseline(harness, server, remote_user="deploy")
            self._assert_server_ok(baseline, server, context="non-root baseline")
            stock_no_acl = harness.exec_in(
                server,
                ["sh", "-c", "command -v setfacl"],
                check=False,
            )
            self.assertNotEqual(
                stock_no_acl.returncode,
                0,
                "stock image must not already provide setfacl before database.yml",
            )
            harness.start_nfs_share(server)
            uuid_before = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertTrue(uuid_before)

            result = self._run_database(
                harness,
                server,
                self._database_vars(harness, disk.device),
                remote_user="deploy",
            )
            self._assert_server_ok(result, server, context="labelled pgdata first run")
            self.assertGreater(result.changed, 0, result.diagnostics())
            acl_installed = harness.exec_in(
                server, ["dpkg-query", "-W", "-f=${Status}", "acl"], check=False
            )
            self.assertEqual(acl_installed.stdout.strip(), "install ok installed")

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

            second = self._run_database(
                harness,
                server,
                self._database_vars(harness, disk.device),
                remote_user="deploy",
            )
            self._assert_zero_changes(
                second,
                server,
                context="healthy already-mounted pgdata rerun",
            )
            self.assertEqual(
                harness.exec_in(server, ["cat", "/srv/pgdata/marker.txt"]).stdout,
                marker,
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_bad_pgdata_mount_and_absent_disk_keep_postgres_stopped(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="baseline")
            harness.start_nfs_share(server)
            self._mkfs_ext4(disk.device, "pgdata")
            extra_vars = self._database_vars(harness, disk.device)

            harness.exec_in(
                server,
                ["sh", "-c", "mkdir -p /srv/pgdata && mount -t tmpfs tmpfs /srv/pgdata"],
            )
            try:
                bad_fs = self._run_database(harness, server, extra_vars)
                self.assertNotEqual(bad_fs.returncode, 0, bad_fs.diagnostics())
                self.assertIn(
                    "filesystem at /srv/pgdata is tmpfs",
                    bad_fs.stdout + bad_fs.stderr,
                )
            finally:
                harness.exec_in(server, ["umount", "/srv/pgdata"], check=False)
            self._assert_no_main_cluster_started(harness, server)

            other = harness.attach_loop_disk(size_bytes=64 * 1024 * 1024, name="other-fs")
            try:
                self._mkfs_ext4(other.device, "pgdata")
                harness.exec_in(
                    server,
                    ["sh", "-c", f"mount {other.device} /srv/pgdata"],
                )
                try:
                    wrong_device = self._run_database(harness, server, extra_vars)
                    self.assertNotEqual(wrong_device.returncode, 0, wrong_device.diagnostics())
                    self.assertIn(
                        "is not mounted from the configured data device",
                        wrong_device.stdout + wrong_device.stderr,
                    )
                finally:
                    harness.exec_in(server, ["umount", "/srv/pgdata"], check=False)
            finally:
                harness.detach_loop_disk(other)
            self._assert_no_main_cluster_started(harness, server)
        self.assertEqual(harness.remaining_resources(), [])

    def _assert_no_main_cluster_started(self, harness: DockerHarness, server: str) -> None:
        ready = harness.exec_in(
            server,
            ["sh", "-c", "test ! -e /srv/pgdata/19/main/PG_VERSION"],
            check=False,
        )
        self.assertEqual(ready.returncode, 0, "main PostgreSQL data directory must not be initialized")
        clusters = harness.exec_in(server, ["pg_lsclusters"], check=False).stdout
        self.assertNotRegex(clusters, r"(?m)^19\s+main\s+5432\s+online\b")
        active = harness.exec_in(
            server,
            ["systemctl", "is-active", "postgresql@19-main.service"],
            check=False,
        )
        self.assertNotEqual(active.stdout.strip(), "active")
        self.assertFalse(harness.tcp_connect(server, "127.0.0.1", 5432, timeout=2.0))
        self.assertFalse(harness.tcp_connect(server, harness.server_address, 5432, timeout=2.0))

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
            extra_address = harness.address(22)
            second_client = harness.start_client(
                "second",
                address=extra_address,
                extra_args=("--add-host", f"{CERT_NAME}:{harness.server_address}"),
            )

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
            self._assert_server_ok(first, server, context="database first run")
            self.assertGreater(first.changed, 0, first.diagnostics())

            output = first.stdout + first.stderr
            for line in self.server_key.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("-----"):
                    self._assert_secret_not_in_output(
                        stripped,
                        output,
                        "server private key must not appear in playbook output",
                    )

            self._install_client_tools(harness, allowed)
            self._write_ca_to_client(harness, allowed)
            self._install_client_tools(harness, second_client)
            self._write_ca_to_client(harness, second_client)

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
            postgres_tcp_error = postgres_tcp.stdout + postgres_tcp.stderr
            self.assertIn("pg_hba.conf", postgres_tcp_error)
            self.assertNotIn("password authentication failed", postgres_tcp_error.lower())
            peer_login = harness.exec_in(
                server,
                ["sudo", "-u", "postgres", "psql", "-X", "-Atqc", "SELECT 'peer'"],
            )
            self.assertEqual(peer_login.stdout.strip(), "peer")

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
            parsed_hba = [tuple(row.split("|")) for row in hba_rows]
            expected_local = {
                ("local", "all", "postgres", "", "", "peer"),
                ("local", "all", "all", "", "", "peer"),
            }
            expected_hostssl = {
                (
                    "hostssl",
                    TEST_DB,
                    login,
                    harness.client_address,
                    "255.255.255.255",
                    "scram-sha-256",
                )
                for login in (TEST_LOGIN, READONLY_LOGIN)
            }
            self.assertEqual(
                len(parsed_hba),
                len(expected_local) + len(expected_hostssl),
                parsed_hba,
            )
            self.assertEqual(
                {row for row in parsed_hba if row[0] == "local"},
                expected_local,
                parsed_hba,
            )
            self.assertEqual(
                {row for row in parsed_hba if row[0] == "hostssl"},
                expected_hostssl,
                parsed_hba,
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_hba_file_rules "
                    "WHERE type <> 'local' AND 'postgres' = ANY(user_name)",
                ),
                "0",
                "postgres must have no TCP pg_hba rule",
            )
            self.assertTrue(
                all(row[0] in {"local", "hostssl"} for row in parsed_hba),
                parsed_hba,
            )
            hba_errors = self._psql_value(
                harness,
                server,
                "SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL",
            )
            self.assertEqual(hba_errors, "0")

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
            self.assertTrue(
                listen_hosts & {"127.0.0.1", "::1"},
                f"PostgreSQL must listen on loopback: {listeners}",
            )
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
            for package in ("postgresql-19", "pgbackrest"):
                policy = harness.exec_in(server, ["apt-cache", "policy", package]).stdout
                self.assertIn("apt.postgresql.org", policy, package)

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
            for package in ("postgresql-19", "pgbackrest"):
                policy = harness.exec_in(server, ["apt-cache", "policy", package]).stdout
                self.assertIn(
                    f"apt.postgresql.org",
                    policy,
                    f"{package} must come from the PGDG repository",
                )

            ufw_added = harness.exec_in(server, ["ufw", "show", "added"]).stdout
            client_rules = [
                line
                for line in ufw_added.splitlines()
                if harness.client_address in line and "5432" in line
            ]
            self.assertEqual(len(client_rules), 1, ufw_added)
            self.assertIn("comment 'testclient'", client_rules[0])

            second = self._run_database(harness, server, extra_vars)
            self._assert_zero_changes(second, server, context="second database playbook run")

            def served_cert_fingerprint() -> str:
                script = (
                    "import hashlib, socket, ssl, struct, sys\n"
                    "raw = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=3)\n"
                    "raw.settimeout(3)\n"
                    "raw.sendall(struct.pack('!II', 8, 80877103))\n"
                    "if raw.recv(1) != b'S':\n"
                    "    raise SystemExit(2)\n"
                    "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)\n"
                    "ctx.check_hostname = False\n"
                    "ctx.verify_mode = ssl.CERT_NONE\n"
                    "with ctx.wrap_socket(raw, server_hostname=None) as tls:\n"
                    "    cert = tls.getpeercert(binary_form=True)\n"
                    "print(hashlib.sha256(cert).hexdigest())\n"
                )
                result = harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "python3",
                        "-c",
                        script,
                        harness.server_address,
                        "5432",
                    ],
                    timeout=30,
                )
                return result.stdout.strip()

            def postmaster_pid() -> str:
                return harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "show",
                        "-p",
                        "MainPID",
                        "--value",
                        "postgresql@19-main.service",
                    ],
                ).stdout.strip()

            pid_before = postmaster_pid()
            fingerprint_before = served_cert_fingerprint()
            new_cert, new_key = self._issue_server_cert(
                harness.server_address, label="rotation"
            )
            expected_fingerprint = hashlib.sha256(
                ssl.PEM_cert_to_DER_cert(new_cert)
            ).hexdigest()
            rotated_vars = dict(extra_vars)
            rotated_vars["vault_postgresql_server_cert"] = new_cert
            rotated_vars["vault_postgresql_server_key"] = new_key
            rotated = self._run_database(harness, server, rotated_vars)
            self._assert_server_ok(rotated, server, context="certificate rotation")
            self.assertGreater(rotated.changed, 0, rotated.diagnostics())
            self.assertEqual(
                postmaster_pid(),
                pid_before,
                "certificate rotation must reload PostgreSQL, not restart it",
            )
            self.assertEqual(
                served_cert_fingerprint(),
                expected_fingerprint,
                "the rotated certificate must be served",
            )
            self.assertNotEqual(expected_fingerprint, fingerprint_before)
            rotated_login = self._psql_from_client(
                harness,
                allowed,
                user=TEST_LOGIN,
                dbname=TEST_DB,
                password=TEST_PASSWORD,
            )
            self.assertEqual(
                rotated_login.returncode,
                0,
                rotated_login.stdout + rotated_login.stderr,
            )

            # Adding a client applies pg_hba.conf with a reload, keeps an existing
            # PostgreSQL connection alive, and updates only that client's firewall rule;
            # removing it reverses both. Unrelated firewall rules stay.
            unrelated_ip = "203.0.113.250"
            harness.exec_in(
                server,
                [
                    "ufw",
                    "allow",
                    "from",
                    unrelated_ip,
                    "to",
                    harness.server_address,
                    "port",
                    "9999",
                    "proto",
                    "tcp",
                    "comment",
                    "unrelated",
                ],
            )
            clients_with_extra = clients + [
                {
                    "name": "secondclient",
                    "address": extra_address,
                    "database": TEST_DB,
                    "login": TEST_LOGIN,
                }
            ]
            added_vars = dict(rotated_vars)
            added_vars["postgresql_clients"] = clients_with_extra
            self._start_held_psql_connection(
                harness,
                allowed,
                user=TEST_LOGIN,
                dbname=TEST_DB,
                password=TEST_PASSWORD,
            )
            held_ready = self._wait_for_client_file(
                harness, allowed, "/tmp/hold-connected"
            )
            self.assertEqual(held_ready, "connected")
            pid_before_admission = postmaster_pid()
            added = self._run_database(harness, server, added_vars)
            self._assert_server_ok(added, server, context="add second client")
            self.assertGreater(added.changed, 0, added.diagnostics())
            self.assertEqual(
                postmaster_pid(),
                pid_before_admission,
                "adding a client must reload PostgreSQL, not restart it",
            )
            harness.exec_in(allowed, ["touch", "/tmp/hold-go"])
            held_after = self._wait_for_client_file(harness, allowed, "/tmp/hold-after")
            self.assertEqual(
                held_after,
                "still-alive",
                "adding a client must keep an existing PostgreSQL connection alive",
            )
            ufw_added = harness.exec_in(server, ["ufw", "show", "added"]).stdout
            added_rules = [
                line
                for line in ufw_added.splitlines()
                if extra_address in line and "5432" in line
            ]
            self.assertEqual(len(added_rules), 1, ufw_added)
            self.assertIn("comment 'secondclient'", added_rules[0])
            self.assertIn(unrelated_ip, ufw_added)
            second_login = self._psql_from_client(
                harness,
                second_client,
                user=TEST_LOGIN,
                dbname=TEST_DB,
                password=TEST_PASSWORD,
            )
            self.assertEqual(
                second_login.returncode,
                0,
                second_login.stdout + second_login.stderr,
            )
            self.assertEqual(second_login.stdout.strip(), "1")
            self.assertFalse(
                harness.tcp_connect(refused, harness.server_address, 5432, timeout=3.0),
                "adding a client must not admit an unlisted address",
            )
            hba_added = self._psql_value(
                harness,
                server,
                "SELECT type || '|' || array_to_string(database, ',') || '|' || "
                "array_to_string(user_name, ',') || '|' || coalesce(address, '') || '|' || "
                "coalesce(netmask, '') || '|' || coalesce(auth_method, '') "
                "FROM pg_hba_file_rules ORDER BY rule_number",
            ).splitlines()
            self.assertEqual(
                {tuple(row.split("|")) for row in hba_added if row.startswith("hostssl|")},
                expected_hostssl
                | {
                    (
                        "hostssl",
                        TEST_DB,
                        TEST_LOGIN,
                        extra_address,
                        "255.255.255.255",
                        "scram-sha-256",
                    )
                },
            )

            removed = self._run_database(harness, server, rotated_vars)
            self._assert_server_ok(removed, server, context="remove second client")
            self.assertGreater(removed.changed, 0, removed.diagnostics())
            self.assertEqual(
                postmaster_pid(),
                pid_before_admission,
                "removing a client must reload PostgreSQL, not restart it",
            )
            ufw_after = harness.exec_in(server, ["ufw", "show", "added"]).stdout
            self.assertNotIn(extra_address, ufw_after)
            self.assertIn(unrelated_ip, ufw_after)
            self.assertIn("comment 'testclient'", ufw_after)
            self.assertFalse(
                harness.tcp_connect(
                    second_client, harness.server_address, 5432, timeout=3.0
                ),
                "removing a client must close port 5432 to that address",
            )
            hba_after = self._psql_value(
                harness,
                server,
                "SELECT type || '|' || array_to_string(database, ',') || '|' || "
                "array_to_string(user_name, ',') || '|' || coalesce(address, '') || '|' || "
                "coalesce(netmask, '') || '|' || coalesce(auth_method, '') "
                "FROM pg_hba_file_rules ORDER BY rule_number",
            ).splitlines()
            self.assertEqual(
                {tuple(row.split("|")) for row in hba_after if row.startswith("hostssl|")},
                expected_hostssl,
            )

            harness.stop_nfs_share(server)
            harness.restart_container(server, timeout=120)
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

            harness.stop_container(server, timeout=120)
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

            token_secrets = self._app_token_secrets()
            stub, tokens_file, call_log = self._write_bws_stub(harness, token_secrets)
            extra_vars = self._app_extra_vars(harness, disk.device, stub)
            extra_env = self._bws_env(tokens_file, call_log)

            first = self._run_database(
                harness,
                server,
                extra_vars,
                verbosity=3,
                extra_env=extra_env,
            )
            self._assert_server_ok(first, server, context="app database first run")
            self.assertGreater(first.changed, 0, first.diagnostics())
            used_tokens = [
                line.strip()
                for line in call_log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(
                sorted(used_tokens),
                sorted(
                    [
                        hashlib.sha256(BWS_TEST_TOKEN.encode()).hexdigest(),
                        hashlib.sha256(BWS_OTHER_TOKEN.encode()).hexdigest(),
                    ]
                ),
                "each app must query Bitwarden with its own token variable",
            )
            output = first.stdout + first.stderr
            for name, secret in (
                ("mouseion password", MOUSEION_PASSWORD),
                ("mouseion readonly password", MOUSEION_READONLY_PASSWORD),
                ("otherapp password", OTHER_PASSWORD),
                ("otherapp readonly password", OTHER_READONLY_PASSWORD),
                ("mouseion token", BWS_TEST_TOKEN),
                ("otherapp token", BWS_OTHER_TOKEN),
                ("bws canary", BWS_CANARY),
                ("backup cipher pass", BACKUP_CIPHER_PASS),
                ("logical dump key", LOGICAL_DUMP_KEY),
            ):
                if secret in output:
                    self.fail(
                        f"secret value ({name}) must not appear in -vvv output"
                    )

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
            self._assert_zero_changes(second, server, context="second app playbook run")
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

            def write_tokens(token_map: dict[str, dict[str, str]]) -> None:
                tokens_file.write_text(
                    json.dumps(
                        {
                            token: [
                                {"key": key, "value": value}
                                for key, value in entries.items()
                            ]
                            for token, entries in token_map.items()
                        }
                    ),
                    encoding="utf-8",
                )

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
            missing = {token: dict(entries) for token, entries in token_secrets.items()}
            missing[BWS_TEST_TOKEN].pop("mouseion.database-readonly.password")
            write_tokens(missing)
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
                BWS_OTHER_TOKEN,
                BWS_CANARY,
                BACKUP_CIPHER_PASS,
                LOGICAL_DUMP_KEY,
                *LOGICAL_DUMP_MARKERS.values(),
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

            write_tokens(token_secrets)
            missing_token_vars = dict(extra_vars)
            missing_token_vars.pop(OTHER_TOKEN_VAR)
            call_log.write_text("", encoding="utf-8")
            missing_token = self._run_database(
                harness,
                server,
                missing_token_vars,
                extra_env=extra_env,
            )
            self.assertNotEqual(missing_token.returncode, 0, missing_token.diagnostics())
            missing_token_output = missing_token.stdout + missing_token.stderr
            self.assertIn(OTHER_TOKEN_VAR, missing_token_output)
            self._assert_secret_not_in_output(BWS_OTHER_TOKEN, missing_token_output)
            self._assert_secret_not_in_output(BWS_TEST_TOKEN, missing_token_output)
            self.assertEqual(
                call_log.read_text(encoding="utf-8").strip(),
                "",
                "a missing per-app token variable must fail before calling Bitwarden",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT rolconnlimit FROM pg_roles WHERE rolname = 'mouseion'",
                ),
                "19",
                "a missing per-app token variable must fail before login changes",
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

            # Pre-existing conflicting grants, memberships, and attributes are reconciled.
            self._psql_value(
                harness,
                server,
                "ALTER ROLE mouseion LOGIN CREATEDB CREATEROLE REPLICATION BYPASSRLS "
                "CONNECTION LIMIT 99",
            )
            self._psql_value(
                harness,
                server,
                "ALTER ROLE mouseion_readonly CONNECTION LIMIT 99",
            )
            self._psql_value(
                harness,
                server,
                "ALTER ROLE mouseion_readonly SET default_transaction_read_only = off",
            )
            self._psql_value(
                harness,
                server,
                "GRANT pg_write_all_data TO mouseion_readonly",
            )
            self._psql_value(
                harness,
                server,
                "GRANT CONNECT ON DATABASE otherapp TO mouseion_readonly",
            )
            self._psql_value(
                harness,
                server,
                "GRANT ALL ON DATABASE mouseion TO PUBLIC",
            )
            self._psql_value(
                harness,
                server,
                "ALTER ROLE mouseion PASSWORD 'wrong-password'",
            )
            self._psql_value(
                harness,
                server,
                "ALTER DATABASE mouseion OWNER TO postgres",
            )
            self._psql_value(
                harness,
                server,
                "CREATE DATABASE stray_owned_db OWNER mouseion",
            )
            self._psql_value(
                harness,
                server,
                "GRANT SELECT ON TABLE app_probe TO PUBLIC",
                dbname=MOUSEION_DB,
            )
            self._psql_value(
                harness,
                server,
                "GRANT INSERT ON TABLE app_probe TO mouseion_readonly",
                dbname=MOUSEION_DB,
            )
            self._psql_value(
                harness,
                server,
                "GRANT CREATE ON SCHEMA public TO mouseion_readonly",
                dbname=MOUSEION_DB,
            )
            self._psql_value(
                harness,
                server,
                "CREATE TABLE readonly_owned(id integer); "
                "ALTER TABLE readonly_owned OWNER TO mouseion_readonly",
                dbname=MOUSEION_DB,
            )

            reconciled = self._run_database(
                harness, server, extra_vars, extra_env=extra_env
            )
            self._assert_server_ok(reconciled, server, context="reconcile apps")
            self.assertGreater(reconciled.changed, 0, reconciled.diagnostics())
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT rolcanlogin || '|' || rolsuper || '|' || rolcreatedb || '|' || "
                    "rolcreaterole || '|' || rolreplication || '|' || rolbypassrls || '|' || "
                    "rolconnlimit FROM pg_roles WHERE rolname = 'mouseion'",
                ),
                "true|false|false|false|false|false|20",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT rolcanlogin || '|' || rolsuper || '|' || rolcreatedb || '|' || "
                    "rolcreaterole || '|' || rolreplication || '|' || rolbypassrls || '|' || "
                    "rolconnlimit FROM pg_roles WHERE rolname = 'mouseion_readonly'",
                ),
                "true|false|false|false|false|false|5",
            )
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
                    "SELECT pg_has_role('mouseion_readonly', 'pg_write_all_data', 'MEMBER')",
                ),
                "f",
            )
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
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT has_table_privilege('mouseion_readonly', 'app_probe', 'INSERT')",
                    dbname=MOUSEION_DB,
                ),
                "f",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND pg_get_userbyid(c.relowner) = 'mouseion_readonly'",
                    dbname=MOUSEION_DB,
                ),
                "0",
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'mouseion'",
                ),
                MOUSEION_LOGIN,
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'otherapp'",
                ),
                OTHER_LOGIN,
            )
            self.assertEqual(
                self._psql_value(
                    harness,
                    server,
                    "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'stray_owned_db'",
                ),
                "postgres",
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
            for user, password, dbname in (
                (MOUSEION_LOGIN, MOUSEION_PASSWORD, MOUSEION_DB),
                (MOUSEION_READONLY_LOGIN, MOUSEION_READONLY_PASSWORD, MOUSEION_DB),
            ):
                login = self._psql_from_client(
                    harness,
                    client,
                    user=user,
                    dbname=dbname,
                    password=password,
                )
                self.assertEqual(login.returncode, 0, login.stdout + login.stderr)
            wrong_password = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_LOGIN,
                dbname=MOUSEION_DB,
                password="wrong-password",
            )
            self.assertNotEqual(wrong_password.returncode, 0)
            readonly_write = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_READONLY_LOGIN,
                dbname=MOUSEION_DB,
                password=MOUSEION_READONLY_PASSWORD,
                sql="INSERT INTO app_probe VALUES (3)",
            )
            self.assertNotEqual(readonly_write.returncode, 0)
            cross_app = self._psql_from_client(
                harness,
                client,
                user=MOUSEION_READONLY_LOGIN,
                dbname=OTHER_DB,
                password=MOUSEION_READONLY_PASSWORD,
            )
            self.assertNotEqual(cross_app.returncode, 0)

            reconciled_again = self._run_database(
                harness, server, extra_vars, extra_env=extra_env
            )
            self._assert_zero_changes(
                reconciled_again, server, context="reconciled app rerun"
            )

            self._psql_value(
                harness,
                server,
                "ALTER ROLE mouseion SUPERUSER",
            )
            refused_superuser = self._run_database(
                harness, server, extra_vars, extra_env=extra_env
            )
            self.assertNotEqual(
                refused_superuser.returncode, 0, refused_superuser.diagnostics()
            )
            superuser_output = refused_superuser.stdout + refused_superuser.stderr
            self.assertIn("superuser", superuser_output.lower())
            self.assertIn("mouseion", superuser_output)
            for secret in (
                MOUSEION_PASSWORD,
                MOUSEION_READONLY_PASSWORD,
                OTHER_PASSWORD,
                BWS_TEST_TOKEN,
                BWS_OTHER_TOKEN,
            ):
                self._assert_secret_not_in_output(secret, superuser_output)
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

    def _repo_snapshot(
        self, harness: DockerHarness, server: str, root: str = "/srv/pgbackrest/pgbackrest"
    ) -> str:
        script = (
            "import pathlib\n"
            f"root = pathlib.Path({root!r})\n"
            "if not root.exists():\n"
            "    print('<absent>')\n"
            "    raise SystemExit(0)\n"
            "for path in sorted(root.rglob('*')):\n"
            "    print(path.relative_to(root))\n"
        )
        return harness.exec_in(
            server,
            ["python3", "-c", script],
            timeout=120,
        ).stdout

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
            missing["postgresql_backup_share_server"] = ""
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
            self._assert_secret_not_in_output(BACKUP_CIPHER_PASS, output)
            self._assert_secret_not_in_output(LOGICAL_DUMP_KEY, output)

            missing_logical_key = dict(base)
            missing_logical_key.pop("vault_postgresql_logical_dump_key")
            logical_key_result = self._run_database(harness, server, missing_logical_key)
            self.assertNotEqual(logical_key_result.returncode, 0, logical_key_result.diagnostics())
            logical_key_output = logical_key_result.stdout + logical_key_result.stderr
            self.assertIn("vault_postgresql_logical_dump_key", logical_key_output)
            self._assert_secret_not_in_output(LOGICAL_DUMP_KEY, logical_key_output)

            missing_healthchecks_url = self._database_vars(harness, "/dev/does-not-exist")
            missing_healthchecks_url.pop("postgresql_healthchecks_url")
            missing_url_result = self._run_database(
                harness, server, missing_healthchecks_url
            )
            self.assertNotEqual(missing_url_result.returncode, 0, missing_url_result.diagnostics())
            missing_url_output = missing_url_result.stdout + missing_url_result.stderr
            self.assertIn("vault_postgresql_healthchecks_url", missing_url_output)
            self._assert_secret_not_in_output(
                HEALTHCHECK_DEFAULT_URL, missing_url_output
            )

            empty_healthchecks_url = self._database_vars(harness, "/dev/does-not-exist")
            empty_healthchecks_url["postgresql_healthchecks_url"] = ""
            empty_url_result = self._run_database(
                harness, server, empty_healthchecks_url
            )
            self.assertNotEqual(empty_url_result.returncode, 0, empty_url_result.diagnostics())
            empty_url_output = empty_url_result.stdout + empty_url_result.stderr
            self.assertIn("postgresql_healthchecks_url", empty_url_output)
            self.assertIn("vault_postgresql_healthchecks_url", empty_url_output)
            self._assert_secret_not_in_output(
                HEALTHCHECK_DEFAULT_URL, empty_url_output
            )

            for bad_url in (
                f"{HEALTHCHECK_DEFAULT_URL}?token=1",
                f"{HEALTHCHECK_DEFAULT_URL}#fragment",
                f"{HEALTHCHECK_PATH}",
                f" {HEALTHCHECK_DEFAULT_URL}",
                f"{HEALTHCHECK_DEFAULT_URL} ",
                f"{HEALTHCHECK_DEFAULT_URL}\n",
                f"{HEALTHCHECK_DEFAULT_URL}\t",
                f"{HEALTHCHECK_DEFAULT_URL}\x01",
                "http://user:pass@healthchecks.invalid/token",
                "ftp://healthchecks.invalid/token",
            ):
                bad_url_vars = self._database_vars(harness, "/dev/does-not-exist")
                bad_url_vars["postgresql_healthchecks_url"] = bad_url
                bad_url_result = self._run_database(harness, server, bad_url_vars)
                self.assertNotEqual(
                    bad_url_result.returncode,
                    0,
                    f"{bad_url!r}\n{bad_url_result.diagnostics()}",
                )
                bad_url_output = bad_url_result.stdout + bad_url_result.stderr
                self.assertIn("Healthchecks.io", bad_url_output)
                self._assert_secret_not_in_output(
                    HEALTHCHECK_DEFAULT_URL, bad_url_output
                )
                self._assert_secret_not_in_output(
                    HEALTHCHECK_PATH_ID, bad_url_output
                )
        self.assertEqual(harness.remaining_resources(), [])

    def test_pgbackrest_backup_encryption_point_in_time_restore_and_share_boot(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="backup test baseline")
            share = harness.start_nfs_share(server)
            self.assertEqual(share, (harness.server_address, NFS_EXPORT_PATH))

            extra_vars = self._database_vars(harness, disk.device)
            first = self._run_database(
                harness,
                server,
                extra_vars,
                verbosity=3,
            )
            self._assert_server_ok(first, server, context="backup test first run")
            output = first.stdout + first.stderr
            for secret in (BACKUP_CIPHER_PASS, LOGICAL_DUMP_KEY):
                if secret in output:
                    self.fail("backup secret must not appear in playbook output")
            self.assertGreater(first.changed, 0, first.diagnostics())

            second = self._run_database(harness, server, extra_vars)
            self._assert_zero_changes(second, server, context="backup test second run")

            # Foreign and wrong-source mounts must be refused before any write.
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /srv/foreign-backup && chmod 0777 /srv/foreign-backup",
                ],
            )
            harness.exec_in(server, ["umount", "/srv/pgbackrest"])
            try:
                harness.exec_in(
                    server,
                    ["mount", "--bind", "/srv/foreign-backup", "/srv/pgbackrest"],
                )
                try:
                    foreign_run = self._run_database(harness, server, extra_vars)
                    self.assertNotEqual(foreign_run.returncode, 0, foreign_run.diagnostics())
                    self.assertIn(
                        "/srv/pgbackrest is mounted from",
                        foreign_run.stdout + foreign_run.stderr,
                    )
                    for unit in (
                        "pgbackrest-full.service",
                        "alexandria-logical-dump.service",
                    ):
                        started = harness.exec_in(
                            server,
                            ["systemctl", "start", unit],
                            check=False,
                            timeout=60,
                        )
                        self.assertNotEqual(
                            started.returncode,
                            0,
                            f"{unit} must fail on a foreign backup mount",
                        )
                        self.assertEqual(started.stdout, "", started.stderr)
                    self.assertEqual(
                        harness.exec_in(
                            server,
                            ["sh", "-c", "find /srv/foreign-backup -mindepth 1 -print"],
                        ).stdout,
                        "",
                        "nothing may be written to the foreign mount",
                    )
                finally:
                    harness.exec_in(server, ["umount", "/srv/pgbackrest"], check=False)
                self._mount_wrong_backup_share(harness, server, "/srv/pgbackrest")
                try:
                    wrong_nfs = self._run_database(harness, server, extra_vars)
                    self.assertNotEqual(wrong_nfs.returncode, 0, wrong_nfs.diagnostics())
                    self.assertIn(
                        f"{harness.server_address}:/wrong-share",
                        wrong_nfs.stdout + wrong_nfs.stderr,
                    )
                    for unit in (
                        "pgbackrest-full.service",
                        "alexandria-logical-dump.service",
                    ):
                        started = harness.exec_in(
                            server,
                            ["systemctl", "start", unit],
                            check=False,
                            timeout=60,
                        )
                        self.assertNotEqual(
                            started.returncode,
                            0,
                            f"{unit} must fail on a wrong-source NFS mount",
                        )
                finally:
                    harness.exec_in(server, ["umount", "/srv/pgbackrest"], check=False)
                    # A later check allows no other repository copy on the system disk.
                    harness.exec_in(server, ["rm", "-rf", f"{NFS_EXPORT_ROOT}/wrong-share"])
            finally:
                harness.exec_in(
                    server,
                    ["mount", "/srv/pgbackrest"],
                    check=False,
                )
            self.assertIn(
                f"{harness.server_address}:{NFS_EXPORT_PATH}",
                harness.exec_in(
                    server, ["findmnt", "-n", "-o", "SOURCE", "/srv/pgbackrest"]
                ).stdout,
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

            repo_before = self._repo_snapshot(harness, server)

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
                repo_after = self._repo_snapshot(harness, server)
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
            repo_after_scratch = self._repo_snapshot(harness, server)
            self.assertEqual(
                repo_after_scratch,
                repo_before,
                "scratch promotion, pg_amcheck, and stop must not add files to the repository",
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
                timeout=60,
            )
            self.assertNotEqual(
                unmounted_backup.returncode,
                0,
                "backup with the share unmounted must fail",
            )
            unmounted_logical = harness.exec_in(
                server,
                ["systemctl", "start", "alexandria-logical-dump.service"],
                check=False,
                timeout=60,
            )
            self.assertNotEqual(
                unmounted_logical.returncode,
                0,
                "logical dump with the share unmounted must fail",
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
            harness.restart_container(server, timeout=120)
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

            # A replacement VM with a retained repository stops restore-ready
            # without creating a stanza, starting main, or archiving fresh WAL (C5).
            harness.exec_in(server, ["systemctl", "stop", "postgresql@19-main.service"])
            dropped = harness.exec_in(
                server,
                ["pg_dropcluster", "--stop", "19", "main"],
                check=False,
                timeout=120,
            )
            self.assertEqual(dropped.returncode, 0, dropped.stdout + dropped.stderr)
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "test ! -e /etc/postgresql/19/main/postgresql.conf"],
                    check=False,
                ).returncode,
                0,
            )
            harness.start_nfs_share(server)
            harness.exec_in(server, ["mount", "/srv/pgbackrest"])
            replacement_repo_before = self._repo_snapshot(harness, server)
            replacement = self._run_database(harness, server, extra_vars)
            self.assertIn(
                server,
                replacement.recap,
                f"replacement run missing target recap\n{replacement.diagnostics()}",
            )
            self.assertEqual(replacement.returncode, 0, replacement.diagnostics())
            self.assertEqual(replacement.failed, 0, replacement.diagnostics())
            self.assertEqual(replacement.unreachable, 0, replacement.diagnostics())
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "test ! -e /etc/postgresql/19/main/postgresql.conf"],
                    check=False,
                ).returncode,
                0,
                "replacement restore-ready path must not create a main cluster",
            )
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "test ! -e /srv/pgdata/19/main/PG_VERSION"],
                    check=False,
                ).returncode,
                0,
            )
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "test -d /srv/pgdata/19"],
                    check=False,
                ).returncode,
                0,
            )
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "test -f /etc/pgbackrest/pgbackrest.conf"],
                    check=False,
                ).returncode,
                0,
            )
            self.assertEqual(
                self._repo_snapshot(harness, server),
                replacement_repo_before,
                "restore-ready path must not create a stanza, check, or archive fresh WAL",
            )
            self.assertEqual(
                harness.exec_in(
                    server,
                    ["sh", "-c", "test ! -e /srv/pgdata/19/main/pg_wal"],
                    check=False,
                ).returncode,
                0,
            )
            replacement_active = harness.exec_in(
                server,
                ["systemctl", "is-active", "postgresql@19-main.service"],
                check=False,
            )
            self.assertNotEqual(replacement_active.stdout.strip(), "active")
            self.assertFalse(harness.tcp_connect(server, "127.0.0.1", 5432, timeout=1.0))
            replacement_again = self._run_database(harness, server, extra_vars)
            self._assert_zero_changes(
                replacement_again, server, context="restore-ready rerun"
            )
        self.assertEqual(harness.remaining_resources(), [])

    def _logical_dump_sets(self, harness: DockerHarness, server: str) -> list[str]:
        script = (
            "import pathlib, re\n"
            "root = pathlib.Path('/srv/pgbackrest/logical')\n"
            "if not root.is_dir():\n"
            "    raise SystemExit(0)\n"
            "pattern = re.compile(r'^\\d{8}T\\d{6}Z(?:-\\d+)?$')\n"
            "for path in sorted(root.iterdir()):\n"
            "    if path.name.startswith('.') or not path.is_dir():\n"
            "        continue\n"
            "    if not pattern.match(path.name):\n"
            "        continue\n"
            "    manifest = path / 'manifest.sha256'\n"
            "    if manifest.is_file() and manifest.stat().st_size > 0:\n"
            "        print(path.name)\n"
        )
        result = harness.exec_in(
            server,
            ["python3", "-c", script],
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
            self._assert_server_ok(baseline, server, context="logical dump baseline")
            harness.start_nfs_share(server)

            token_secrets = self._app_token_secrets()
            stub, tokens_file, call_log = self._write_bws_stub(harness, token_secrets)
            extra_vars = self._app_extra_vars(harness, disk.device, stub)
            extra_vars.update(
                {
                    "postgresql_logical_dump_root": "/srv/wrong-logical",
                    "postgresql_logical_dump_key_file": "/srv/wrong-key",
                    "postgresql_logical_dump_databases_file": "/srv/wrong-db-list",
                    "postgresql_logical_dump_keep_sets": 1,
                }
            )
            extra_env = self._bws_env(tokens_file, call_log)

            first = self._run_database(
                harness,
                server,
                extra_vars,
                extra_env=extra_env,
            )
            self._assert_server_ok(first, server, context="logical dump first run")
            output = first.stdout + first.stderr
            for secret in (
                MOUSEION_PASSWORD,
                MOUSEION_READONLY_PASSWORD,
                OTHER_PASSWORD,
                OTHER_READONLY_PASSWORD,
                BWS_TEST_TOKEN,
                BWS_OTHER_TOKEN,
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
            for wrong_path in (
                "/srv/wrong-logical",
                "/srv/wrong-key",
                "/srv/wrong-db-list",
            ):
                absent = harness.exec_in(
                    server,
                    ["sh", "-c", f"test ! -e {wrong_path}"],
                    check=False,
                )
                self.assertEqual(
                    absent.returncode,
                    0,
                    f"{wrong_path} must not be used; removed logical-dump vars have no effect",
                )

            timer_active = harness.exec_in(
                server, ["systemctl", "is-active", "alexandria-logical-dump.timer"], check=False
            )
            self.assertEqual(timer_active.stdout.strip(), "active", timer_active.stderr)
            timer_enabled = harness.exec_in(
                server, ["systemctl", "is-enabled", "alexandria-logical-dump.timer"], check=False
            )
            self.assertEqual(timer_enabled.stdout.strip(), "enabled", timer_enabled.stderr)

            second = self._run_database(harness, server, extra_vars, extra_env=extra_env)
            self._assert_zero_changes(
                second, server, context="logical dump second database playbook run"
            )

            self._psql_value(
                harness,
                server,
                "CREATE ROLE logical_restore_reader NOLOGIN",
            )
            app_specs = {
                MOUSEION_DB: {
                    "owner": MOUSEION_LOGIN,
                    "prefix": "mouseion",
                    "markers": [
                        LOGICAL_DUMP_MARKERS[MOUSEION_DB],
                        LOGICAL_DUMP_MARKERS[MOUSEION_DB]
                        + LOGICAL_DUMP_EXTRA_SUFFIX,
                    ],
                },
                OTHER_DB: {
                    "owner": OTHER_LOGIN,
                    "prefix": "otherapp",
                    "markers": [
                        LOGICAL_DUMP_MARKERS[OTHER_DB],
                        LOGICAL_DUMP_MARKERS[OTHER_DB]
                        + LOGICAL_DUMP_EXTRA_SUFFIX,
                    ],
                },
            }
            for database, spec in app_specs.items():
                prefix = spec["prefix"]
                self._psql_value(
                    harness,
                    server,
                    f"CREATE TABLE {prefix}_probe(marker text); "
                    f"INSERT INTO {prefix}_probe VALUES ('{spec['markers'][0]}'); "
                    f"ALTER TABLE {prefix}_probe OWNER TO {spec['owner']}; "
                    f"CREATE TABLE {prefix}_second(marker text); "
                    f"INSERT INTO {prefix}_second VALUES ('{spec['markers'][1]}'); "
                    f"ALTER TABLE {prefix}_second OWNER TO {spec['owner']}; "
                    f"GRANT SELECT ON TABLE {prefix}_probe TO logical_restore_reader",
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
                        "needles = [value.encode() for value in sys.argv[2:]]\n"
                        "for path in root.rglob('*'):\n"
                        "    if not path.is_file():\n"
                        "        continue\n"
                        "    data = path.read_bytes()\n"
                        "    for needle in needles:\n"
                        "        if needle in data:\n"
                        "            print(path)\n"
                        "            raise SystemExit(1)\n"
                    ),
                    set_path,
                    *LOGICAL_DUMP_MARKERS.values(),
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
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

set_name = sys.argv[1]
globals_file = sys.argv[2]
apps = json.loads(sys.argv[3])
root = pathlib.Path("/srv/pgbackrest/logical") / set_name
key = "/etc/alexandria/logical-dump.key"
cluster = "logicalrestore"
datadir = "/srv/pgdata/19/logicalrestore"
port = 5544
work = pathlib.Path(tempfile.mkdtemp(prefix="restore-work-", dir="/srv"))
shutil.chown(work, "postgres", "postgres")
work.chmod(0o700)


def run(args, *, as_postgres=True, **kwargs):
    command = ["sudo", "-u", "postgres", *args] if as_postgres else list(args)
    result = subprocess.run(command, capture_output=True, text=True, **kwargs)
    if result.returncode != 0:
        raise RuntimeError(f"command failed: {command}\n{result.stdout}\n{result.stderr}")
    return result


def psql(db, sql, *extra):
    return run(
        ["psql", "-X", "-p", str(port), "-d", db, "-Atqc", sql, *extra]
    ).stdout.strip()


try:
    run(["sha256sum", "-c", "manifest.sha256"], cwd=str(root))
    decrypted_globals = work / "globals.sql"
    run(
        [
            "openssl",
            "enc",
            "-d",
            "-aes-256-cbc",
            "-pbkdf2",
            "-iter",
            "600000",
            "-pass",
            f"file:{key}",
            "-in",
            str(root / globals_file),
            "-out",
            str(decrypted_globals),
        ]
    )
    filtered_globals = work / "globals.filtered.sql"
    with decrypted_globals.open(encoding="utf-8") as source, filtered_globals.open(
        "w", encoding="utf-8"
    ) as target:
        for line in source:
            if line.strip() == "CREATE ROLE postgres;":
                continue
            target.write(line)
    shutil.chown(filtered_globals, "postgres", "postgres")
    filtered_globals.chmod(0o600)
    subprocess.run(
        ["pg_dropcluster", "--stop", "19", cluster],
        capture_output=True,
        text=True,
    )
    run(
        [
            "pg_createcluster",
            "19",
            cluster,
            f"--datadir={datadir}",
            f"--port={port}",
        ],
        as_postgres=False,
    )
    run(["pg_ctlcluster", "19", cluster, "start"], as_postgres=False)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        probe = subprocess.run(
            ["pg_isready", "-q", "-p", str(port)], capture_output=True, text=True
        )
        if probe.returncode == 0:
            break
        time.sleep(0.25)
    else:
        raise RuntimeError("scratch cluster did not become ready")
    run(
        [
            "psql",
            "-X",
            "-p",
            str(port),
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-q",
            "-f",
            str(filtered_globals),
        ]
    )
    if (
        psql(
            "postgres",
            "SELECT count(*) FROM pg_roles WHERE rolname = 'logical_restore_reader' AND NOT rolcanlogin",
        )
        != "1"
    ):
        raise RuntimeError("globals role definitions were not applied")
    for spec in apps:
        database = spec["database"]
        owner = spec["owner"]
        prefix = spec["prefix"]
        decrypted = work / f"{database}.dump"
        run(
            [
                "openssl",
                "enc",
                "-d",
                "-aes-256-cbc",
                "-pbkdf2",
                "-iter",
                "600000",
                "-pass",
                f"file:{key}",
                "-in",
                str(root / spec["file"]),
                "-out",
                str(decrypted),
            ]
        )
        psql("postgres", f'CREATE DATABASE "{database}" OWNER "{owner}"')
        psql("postgres", f'REVOKE ALL ON DATABASE "{database}" FROM PUBLIC')
        run(
            [
                "pg_restore",
                "--exit-on-error",
                "-p",
                str(port),
                "-d",
                database,
                str(decrypted),
            ]
        )
        table_owner = psql(
            database,
            f"SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = '{prefix}_probe'",
        )
        if table_owner != owner:
            raise RuntimeError(f"{database}: restored table owner {table_owner!r} != {owner!r}")
        second_owner = psql(
            database,
            f"SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = '{prefix}_second'",
        )
        if second_owner != owner:
            raise RuntimeError(f"{database}: restored second table owner {second_owner!r}")
        schema_owner = psql(
            database,
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'public'",
        )
        if schema_owner != owner:
            raise RuntimeError(f"{database}: restored public schema owner {schema_owner!r}")
        first_marker = psql(database, f"SELECT marker FROM {prefix}_probe")
        second_marker = psql(database, f"SELECT marker FROM {prefix}_second")
        if [first_marker, second_marker] != spec["markers"]:
            raise RuntimeError(
                f"{database}: markers {first_marker!r}/{second_marker!r} != {spec['markers']!r}"
            )
        granted = psql(
            database,
            f"SELECT has_table_privilege('logical_restore_reader', '{prefix}_probe', 'SELECT')",
        )
        if granted != "t":
            raise RuntimeError(f"{database}: explicit role grant was not restored")
finally:
    subprocess.run(
        ["pg_dropcluster", "--stop", "19", cluster],
        capture_output=True,
        text=True,
    )
    shutil.rmtree(work, ignore_errors=True)
"""
            apps_payload = [
                {
                    "database": database,
                    "file": dump_files[database],
                    "owner": app_specs[database]["owner"],
                    "prefix": app_specs[database]["prefix"],
                    "markers": app_specs[database]["markers"],
                }
                for database in (MOUSEION_DB, OTHER_DB)
            ]
            restored = harness.exec_in(
                server,
                [
                    "python3",
                    "-c",
                    verify_script,
                    first_set,
                    globals_files[0],
                    json.dumps(apps_payload),
                ],
                check=False,
                timeout=300,
            )
            self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
            leftover_clusters = harness.exec_in(server, ["pg_lsclusters"], check=False).stdout
            self.assertNotIn("logicalrestore", leftover_clusters)
            self.assertNotIn("logicalrestore", self._repo_snapshot(harness, server))

            # Incomplete directories are ignored by retention and health checks.
            harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "sh",
                    "-c",
                    "set -eu; cd /srv/pgbackrest/logical; "
                    "mkdir -p 20190101T000000Z 20990101T000000Z .tmp-leftover; "
                    "printf 'old partial\\n' > 20190101T000000Z/partial; "
                    "printf '' > 20990101T000000Z/manifest.sha256; "
                    "printf 'temp\\n' > .tmp-leftover/data",
                ],
            )
            incomplete_prefixes = (
                "20190101T000000Z/",
                "20990101T000000Z/",
                ".tmp-leftover/",
            )
            def selected_incomplete(snapshot: str) -> list[str]:
                selected = []
                for line in snapshot.splitlines():
                    parts = line.split(" ", 2)
                    if len(parts) < 2:
                        continue
                    relative = parts[1]
                    if any(
                        relative == prefix.rstrip("/")
                        or relative.startswith(prefix)
                        for prefix in incomplete_prefixes
                    ):
                        selected.append(line)
                return selected

            incomplete_before = selected_incomplete(
                self._logical_dump_snapshot(harness, server)
            )
            self.assertTrue(incomplete_before, "incomplete fixtures were not created")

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
            incomplete_after = selected_incomplete(
                self._logical_dump_snapshot(harness, server)
            )
            self.assertEqual(
                incomplete_after,
                incomplete_before,
                "retention must leave incomplete directories alone",
            )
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
            self._assert_secret_not_in_output(LOGICAL_DUMP_KEY, failure_output)
            for marker in LOGICAL_DUMP_MARKERS.values():
                self._assert_secret_not_in_output(marker, failure_output)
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
    ) -> tuple[subprocess.CompletedProcess[str], float]:
        command = ["sudo", "-u", "postgres", "/usr/local/sbin/alexandria-healthcheck"]
        started = time.monotonic()
        result = harness.exec_in(server, command, check=False, timeout=timeout)
        elapsed = time.monotonic() - started
        self.assertEqual(result.stdout, "", "healthcheck must print no details")
        self.assertEqual(result.stderr, "", "healthcheck must print no details")
        return result, elapsed

    def _pgdata_mount_state(self, harness: DockerHarness, server: str) -> str:
        """Describe the mounts at /srv/pgdata and the processes using them."""
        script = r"""
import os
devices = set()
for line in open("/proc/self/mountinfo"):
    fields = line.split()
    if fields[4] == "/srv/pgdata":
        print("mount:", line.strip())
        major, minor = fields[2].split(":")
        devices.add(os.makedev(int(major), int(minor)))
if not devices:
    print("mount: none")
for pid in filter(str.isdigit, os.listdir("/proc")):
    links = [f"/proc/{pid}/cwd", f"/proc/{pid}/root"]
    try:
        command = open(f"/proc/{pid}/cmdline").read().replace("\0", " ").strip()
        links += [f"/proc/{pid}/fd/{fd}" for fd in os.listdir(f"/proc/{pid}/fd")]
    except OSError:
        continue
    for link in links:
        try:
            if os.stat(link).st_dev in devices:
                print("user:", link, os.readlink(link), command)
        except OSError:
            pass
"""
        result = harness.exec_in(server, ["python3", "-c", script], check=False)
        return result.stdout + result.stderr

    def _healthcheck_signals(self, harness: DockerHarness, server: str) -> str:
        """Evaluate each signal of the installed healthcheck without pinging."""
        script = """
import runpy
check = runpy.run_path("/usr/local/sbin/alexandria-healthcheck", run_name="diagnostics")
nfs_ok = check["safe"](check["nfs_reachable"])
print("nfs_reachable", nfs_ok)
for name in ("pgdata_mounted", "postgresql_ok", "archive_ok", "backup_ok",
             "logical_dump_ok", "tls_ok"):
    print(name, check["safe"](check[name]))
for name in ("pgbackrest_mounted", "capacity_ok"):
    print(name, check["safe"](lambda: check[name](nfs_ok)))
"""
        result = harness.exec_in(
            server, ["sudo", "-u", "postgres", "python3", "-c", script], check=False
        )
        return result.stdout + result.stderr

    def _read_health_metrics(
        self, harness: DockerHarness, server: str
    ) -> tuple[dict[str, int], int]:
        result = harness.exec_in(server, ["cat", HEALTH_METRICS_PATH], check=False)
        self.assertEqual(
            result.returncode,
            0,
            f"health metrics file missing: {result.stdout}{result.stderr}",
        )
        self.assertTrue(
            result.stdout.endswith("\n"),
            "health metrics file must be newline-terminated",
        )
        checks: dict[str, int] = {}
        timestamp: int | None = None
        for line in result.stdout.splitlines():
            match = re.fullmatch(
                r'alexandria_health_check_ok\{check="([a-z_]+)"\} ([01])', line
            )
            if match:
                name, value = match.groups()
                self.assertNotIn(
                    name, checks, f"duplicate health check line: {line!r}"
                )
                checks[name] = int(value)
                continue
            match = re.fullmatch(
                r"alexandria_health_check_timestamp_seconds (\d+)", line
            )
            if match:
                self.assertIsNone(timestamp, "duplicate health timestamp line")
                timestamp = int(match.group(1))
                continue
            self.fail(f"unexpected health metrics line: {line!r}")
        self.assertIsNotNone(timestamp, "health metrics file has no timestamp")
        self.assertEqual(
            list(checks),
            list(HEALTH_CHECK_NAMES),
            "health checks must appear once each in the documented order",
        )
        return checks, timestamp

    def _unmount_backup_share(
        self, harness: DockerHarness, server: str, *, check: bool = True
    ) -> None:
        # An unmounted NFSv4 share can leave its client superblock attached,
        # which makes a later mount of the same export reuse the old server
        # address instead of the requested source. Shut that client down so
        # the tests can mount the share from another source.
        device = harness.exec_in(
            server,
            ["findmnt", "-n", "-o", "MAJ:MIN", "--mountpoint", "/srv/pgbackrest"],
            check=False,
        ).stdout.strip()
        result = harness.exec_in(
            server, ["umount", "/srv/pgbackrest"], check=check
        )
        if result.returncode != 0 or not device:
            return
        harness.exec_in(
            server,
            [
                "sh",
                "-c",
                'control="/sys/fs/nfs/$1/shutdown"; '
                'if [ -e "$control" ]; then echo 1 > "$control"; fi',
                "sh",
                device,
            ],
        )

    def _pgdata_mount_command(
        self, harness: DockerHarness, server: str, command: list[str]
    ) -> None:
        """Change the /srv/pgdata mount, reporting its state when that fails."""
        result = harness.exec_in(server, command, check=False)
        if result.returncode != 0:
            self.fail(
                f"{' '.join(command)} exited {result.returncode}: "
                f"{result.stdout}{result.stderr}\n"
                f"{self._pgdata_mount_state(harness, server)}"
            )

    def _wait_for_systemd_pgdata_device(
        self, harness: DockerHarness, server: str, device: str
    ) -> None:
        """Wait until systemd has seen that ``device`` backs /srv/pgdata.

        systemd rate-limits how often it reads the mount table. While it still
        believes another disk is mounted there, detaching that disk makes it
        stop srv-pgdata.mount, and PostgreSQL with it.
        """
        deadline = time.monotonic() + 15.0
        while True:
            what = harness.exec_in(
                server,
                ["systemctl", "show", "srv-pgdata.mount", "-p", "What", "--value"],
            ).stdout.strip()
            if what == device:
                return
            if time.monotonic() >= deadline:
                self.fail(
                    f"systemd still reports {what!r} at /srv/pgdata, not {device}\n"
                    f"{self._pgdata_mount_state(harness, server)}"
                )
            time.sleep(0.1)

    def _expect_healthcheck_ping(
        self,
        stub: HttpStub,
        *,
        fail: bool,
        context: str,
        base_path: str = HEALTHCHECK_PATH,
    ) -> None:
        requests = stub.take()
        self.assertEqual(
            len(requests), 1, f"{context}: expected one ping, got {requests!r}"
        )
        request = requests[0]
        expected_path = base_path.rstrip("/") + ("/fail" if fail else "")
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
                self._assert_secret_not_in_output(
                    forbidden,
                    lowered,
                    f"{context}: ping header {name} must carry no detail",
                )

    def _served_cert_fingerprint(self, harness: DockerHarness, server: str) -> str:
        script = (
            "import hashlib, socket, ssl, struct, sys\n"
            "raw = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=3)\n"
            "raw.settimeout(3)\n"
            "raw.sendall(struct.pack('!II', 8, 80877103))\n"
            "if raw.recv(1) != b'S':\n"
            "    raise SystemExit(2)\n"
            "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)\n"
            "ctx.check_hostname = False\n"
            "ctx.verify_mode = ssl.CERT_NONE\n"
            "with ctx.wrap_socket(raw, server_hostname=None) as tls:\n"
            "    cert = tls.getpeercert(binary_form=True)\n"
            "print(hashlib.sha256(cert).hexdigest())\n"
        )
        result = harness.exec_in(
            server,
            [
                "sudo",
                "-u",
                "postgres",
                "python3",
                "-c",
                script,
                harness.server_address,
                "5432",
            ],
            timeout=30,
        )
        return result.stdout.strip()

    def _reset_pgbackrest_repo(self, harness: DockerHarness, server: str) -> None:
        result = harness.exec_in(
            server,
            [
                "sudo",
                "-u",
                "postgres",
                "sh",
                "-c",
                "rm -rf /srv/pgbackrest/pgbackrest && "
                "pgbackrest --stanza=main stanza-create",
            ],
            check=False,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def _fake_time_backup(
        self,
        harness: DockerHarness,
        server: str,
        offset: str,
        backup_type: str,
    ) -> None:
        harness.exec_in(server, ["systemctl", "stop", "postgresql@19-main.service"])
        harness.exec_in(
            server,
            [
                "sh",
                "-c",
                "find /var/run/postgresql -name '.s.PGSQL.5432*' -delete 2>/dev/null || true",
            ],
            check=False,
        )
        harness.exec_detached(
            server,
            [
                "sudo",
                "-u",
                "postgres",
                "faketime",
                "-f",
                offset,
                "/usr/lib/postgresql/19/bin/postgres",
                "-D",
                "/srv/pgdata/19/main",
                "-c",
                "config_file=/etc/postgresql/19/main/postgresql.conf",
            ],
        )
        deadline = time.monotonic() + 30.0
        ready = None
        while time.monotonic() < deadline:
            ready = harness.exec_in(
                server,
                [
                    "sudo",
                    "-u",
                    "postgres",
                    "pg_isready",
                    "-h",
                    harness.server_address,
                    "-p",
                    "5432",
                ],
                check=False,
            )
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        self.assertIsNotNone(ready)
        self.assertEqual(
            ready.returncode,
            0,
            f"fake-clock PostgreSQL did not start: {ready.stdout}{ready.stderr}",
        )
        backup = harness.exec_in(
            server,
            [
                "sudo",
                "-u",
                "postgres",
                "pgbackrest",
                "--stanza=main",
                f"--type={backup_type}",
                "backup",
            ],
            check=False,
            timeout=180,
        )
        self.assertEqual(
            backup.returncode,
            0,
            f"{offset} {backup_type} backup failed: {backup.stdout}{backup.stderr}",
        )
        pid_file = "/srv/pgdata/19/main/postmaster.pid"
        pid = harness.exec_in(
            server, ["sh", "-c", f"head -1 {pid_file} 2>/dev/null || true"]
        ).stdout.strip()
        if pid:
            harness.exec_in(server, ["sh", "-c", f"kill -INT {pid}"], check=False)
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            gone = harness.exec_in(
                server, ["sh", "-c", f"test ! -e {pid_file}"], check=False
            )
            if gone.returncode == 0:
                break
            time.sleep(0.25)
        else:
            self.fail("fake-clock PostgreSQL did not stop")
        harness.exec_in(server, ["systemctl", "start", "postgresql@19-main.service"])
        self._wait_for_postgres(harness, server)
        self._wait_for_archive_idle(harness, server)

    def _health_info(self, harness: DockerHarness, server: str) -> list[dict[str, object]]:
        info = self._pgbackrest(
            harness, server, "--stanza=main", "--output=json", "info"
        )
        self.assertEqual(info.returncode, 0, info.stdout + info.stderr)
        return json.loads(info.stdout)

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

    def test_healthcheck_signals_pings_and_timer(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            admitted = harness.start_client(
                "admitted", address=harness.client_address
            )
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="healthcheck baseline")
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
                extra_vars["metrics_client_address"] = harness.client_address
                extra_vars.update(
                    {
                        "postgresql_healthchecks_url": healthcheck_url,
                        "postgresql_healthcheck_capacity_paths": ["/mnt/hc-cap"],
                    }
                )
                first = self._run_database(
                    harness, server, extra_vars, verbosity=3
                )
                self._assert_server_ok(first, server, context="healthcheck first run")
                self.assertGreater(first.changed, 0, first.diagnostics())
                first_output = first.stdout + first.stderr
                for secret in (healthcheck_url, HEALTHCHECK_PATH_ID):
                    self._assert_secret_not_in_output(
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
                        "-p",
                        "TimeoutStartUSec",
                    ],
                    check=False,
                ).stdout
                self.assertIn("User=postgres", service_show)
                self.assertIn("Type=oneshot", service_show)
                self.assertNotIn("infinity", service_show.lower())

                second = self._run_database(harness, server, extra_vars)
                self._assert_zero_changes(
                    second, server, context="second healthcheck playbook run"
                )

                # Stop the timer so background ticks cannot race ping assertions.
                harness.exec_in(
                    server, ["systemctl", "stop", "alexandria-healthcheck.timer"]
                )

                last_timestamp: int | None = None

                def expect_run(
                    context: str,
                    should_pass: bool,
                    *,
                    failed: set[str] | frozenset[str] = frozenset(),
                    timeout: float = 60,
                ) -> None:
                    nonlocal last_timestamp
                    if should_pass:
                        self.assertFalse(
                            failed, f"{context}: a passing run has no failed checks"
                        )
                    else:
                        self.assertTrue(
                            failed, f"{context}: a failing run names its failed checks"
                        )
                    stub.clear()
                    started = int(time.time())
                    result, _ = self._run_healthcheck(
                        harness, server, timeout=timeout
                    )
                    finished = int(time.time())
                    if should_pass:
                        if result.returncode != 0:
                            self.fail(
                                f"{context}: check must pass, exited "
                                f"{result.returncode}\n"
                                f"{self._healthcheck_signals(harness, server)}"
                                f"{self._pgdata_mount_state(harness, server)}"
                            )
                    else:
                        self.assertNotEqual(
                            result.returncode, 0, f"{context}: check must fail"
                        )
                    self._expect_healthcheck_ping(
                        stub, fail=not should_pass, context=context
                    )
                    checks, timestamp = self._read_health_metrics(harness, server)
                    expected = {
                        name: 0 if name in failed else 1
                        for name in HEALTH_CHECK_NAMES
                    }
                    self.assertEqual(checks, expected, context)
                    self.assertGreaterEqual(timestamp, started, context)
                    self.assertLessEqual(timestamp, finished, context)
                    if last_timestamp is not None:
                        self.assertGreaterEqual(timestamp, last_timestamp, context)
                    last_timestamp = timestamp
                    if failed:
                        scrape_needle = (
                            'alexandria_health_check_ok{check="'
                            + sorted(failed)[0]
                            + '"} 0'
                        )
                    else:
                        scrape_needle = (
                            'alexandria_health_check_ok{check="'
                            + HEALTH_CHECK_NAMES[0]
                            + '"} 1'
                        )
                    scraped = self._scrape_metrics(
                        harness,
                        admitted,
                        harness.server_address,
                        9100,
                        scrape_needle,
                        timeout=30,
                    )
                    scraped_checks = {}
                    for line in scraped.splitlines():
                        match = re.fullmatch(
                            r'alexandria_health_check_ok\{check="([a-z0-9_]+)"\} ([01])',
                            line,
                        )
                        if match:
                            scraped_checks[match.group(1)] = int(match.group(2))
                    self.assertEqual(
                        scraped_checks,
                        expected,
                        f"{context}: scraped health check metrics",
                    )

                self._wait_for_archive_idle(harness, server)
                stub.clear()
                service_started = int(time.time())
                service_start = harness.exec_in(
                    server,
                    ["systemctl", "start", "alexandria-healthcheck.service"],
                    check=False,
                    timeout=60,
                )
                service_finished = int(time.time())
                self.assertNotEqual(
                    service_start.returncode,
                    0,
                    "healthcheck service must report failure before any backups",
                )
                self._expect_healthcheck_ping(
                    stub, fail=True, context="service missing backups and dumps"
                )
                checks, timestamp = self._read_health_metrics(harness, server)
                self.assertEqual(
                    checks,
                    {
                        name: 0 if name in {"backup", "logical_dump"} else 1
                        for name in HEALTH_CHECK_NAMES
                    },
                    "service missing backups and dumps",
                )
                self.assertGreaterEqual(timestamp, service_started)
                self.assertLessEqual(timestamp, service_finished)
                last_timestamp = timestamp

                full = harness.exec_in(
                    server,
                    ["systemctl", "start", "pgbackrest-full.service"],
                    check=False,
                    timeout=180,
                )
                self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
                self._wait_for_archive_idle(harness, server)
                expect_run(
                    "logical dump missing", False, failed={"logical_dump"}
                )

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
                metrics_meta = harness.exec_in(
                    server,
                    ["stat", "-c", "%U:%G %a", HEALTH_METRICS_PATH],
                ).stdout.strip()
                self.assertEqual(metrics_meta, "postgres:postgres 644")
                metrics_entries = harness.exec_in(
                    server, ["ls", "-A", "/var/lib/alexandria/metrics"]
                ).stdout.splitlines()
                self.assertEqual(metrics_entries, ["health.prom"])

                # Archive: fresh waiting WAL passes; older than 15 minutes fails.
                ready_file = (
                    "/srv/pgdata/19/main/pg_wal/archive_status/"
                    "0000000100000000000000FE.ready"
                )
                harness.exec_in(
                    server,
                    ["sudo", "-u", "postgres", "sh", "-c", f"touch {ready_file}"],
                )
                try:
                    expect_run("archive fresh ready WAL", True)
                    harness.exec_in(
                        server,
                        [
                            "sudo",
                            "-u",
                            "postgres",
                            "sh",
                            "-c",
                            f"touch -d '20 minutes ago' {ready_file}",
                        ],
                    )
                    expect_run("archive old ready WAL", False, failed={"archive"})
                finally:
                    harness.exec_in(
                        server,
                        ["sudo", "-u", "postgres", "rm", "-f", ready_file],
                        check=False,
                    )
                expect_run("archive cleared", True)

                # Backup age: fabricate real old backups through a fake PG clock.
                faketime_install = harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "export DEBIAN_FRONTEND=noninteractive; "
                        "apt-get install -y -qq --no-install-recommends faketime",
                    ],
                    check=False,
                    timeout=300,
                )
                self.assertEqual(
                    faketime_install.returncode,
                    0,
                    faketime_install.stdout + faketime_install.stderr,
                )

                self._reset_pgbackrest_repo(harness, server)
                self._fake_time_backup(harness, server, "-28 hours", "full")
                self._fake_time_backup(harness, server, "-27 hours", "diff")
                old_success_info = self._health_info(harness, server)
                old_success_backups = old_success_info[0].get("backup", [])
                now = time.time()
                last_success = max(
                    float(backup["timestamp"]["stop"])
                    for backup in old_success_backups
                )
                last_full = max(
                    float(backup["timestamp"]["stop"])
                    for backup in old_success_backups
                    if backup.get("type") == "full"
                )
                self.assertGreater(now - last_success, 26 * 3600)
                self.assertLess(now - last_full, 8 * 86400)
                expect_run(
                    "backup last success older than 26 hours",
                    False,
                    failed={"backup"},
                )

                self._reset_pgbackrest_repo(harness, server)
                self._fake_time_backup(harness, server, "-9 days", "full")
                self._fake_time_backup(harness, server, "-1 hour", "diff")
                old_full_info = self._health_info(harness, server)
                old_full_backups = old_full_info[0].get("backup", [])
                now = time.time()
                last_success = max(
                    float(backup["timestamp"]["stop"])
                    for backup in old_full_backups
                )
                last_full = max(
                    float(backup["timestamp"]["stop"])
                    for backup in old_full_backups
                    if backup.get("type") == "full"
                )
                self.assertLess(now - last_success, 26 * 3600)
                self.assertGreater(now - last_full, 8 * 86400)
                expect_run(
                    "backup last full older than 8 days", False, failed={"backup"}
                )

                self._reset_pgbackrest_repo(harness, server)
                recent_full = harness.exec_in(
                    server,
                    ["systemctl", "start", "pgbackrest-full.service"],
                    check=False,
                    timeout=180,
                )
                self.assertEqual(
                    recent_full.returncode, 0, recent_full.stdout + recent_full.stderr
                )
                self._wait_for_archive_idle(harness, server)
                recent_info = self._health_info(harness, server)
                recent_backups = recent_info[0].get("backup", [])
                self.assertTrue(recent_backups, recent_info)
                expect_run("backup recent restored", True)

                # Mounts: wrong NFS source (NFS filesystem, wrong source), then absent.
                self._unmount_backup_share(harness, server)
                self._mount_wrong_backup_share(harness, server, "/srv/pgbackrest")
                try:
                    expect_run(
                        "mounts pgbackrest wrong NFS source",
                        False,
                        failed={"mounts"},
                    )
                finally:
                    self._unmount_backup_share(harness, server, check=False)
                    harness.exec_in(server, ["mount", "/srv/pgbackrest"])
                expect_run("mounts pgbackrest restored", True)
                self._unmount_backup_share(harness, server)
                try:
                    expect_run(
                        "mounts pgbackrest absent",
                        False,
                        failed={"mounts", "backup", "logical_dump"},
                    )
                finally:
                    harness.exec_in(server, ["mount", "/srv/pgbackrest"])
                expect_run("mounts pgbackrest remounted", True)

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
                    expect_run(
                        "mounts pgdata absent", False, failed={"mounts"}
                    )
                finally:
                    self._pgdata_mount_command(
                        harness, server, ["mount", "/srv/pgdata"]
                    )
                expect_run("mounts pgdata remounted", True)

                other_disk = harness.attach_loop_disk(
                    size_bytes=64 * 1024 * 1024, name="hc-other-fs"
                )
                try:
                    self._mkfs_ext4(other_disk.device, "otherfs")
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            f"mkdir -p /mnt/hc-other && mount {other_disk.device} /mnt/hc-other && "
                            "mkdir -p /mnt/hc-other/19/main/pg_wal/archive_status && "
                            "chown -R postgres:postgres /mnt/hc-other/19 && "
                            "umount /mnt/hc-other",
                        ],
                    )
                    harness.exec_in(server, ["umount", "-l", "/srv/pgdata"])
                    harness.exec_in(
                        server, ["mount", other_disk.device, "/srv/pgdata"]
                    )
                    try:
                        expect_run(
                            "mounts pgdata wrong identity",
                            False,
                            failed={"mounts"},
                        )
                    finally:
                        self._pgdata_mount_command(
                            harness, server, ["umount", "/srv/pgdata"]
                        )
                        self._pgdata_mount_command(
                            harness, server, ["mount", "/srv/pgdata"]
                        )
                        self._wait_for_systemd_pgdata_device(
                            harness, server, disk.device
                        )
                finally:
                    harness.detach_loop_disk(other_disk)
                expect_run("mounts pgdata identity restored", True)

                # PostgreSQL: smart shutdown rejects pg_isready while TLS stays healthy.
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "rm -f /run/holdfifo; mkfifo /run/holdfifo; chmod 666 /run/holdfifo",
                    ],
                )
                harness.exec_detached(
                    server,
                    [
                        "sh",
                        "-c",
                        "exec 3<>/run/holdfifo; exec sudo -u postgres psql -X -d postgres < /run/holdfifo",
                    ],
                )
                deadline = time.monotonic() + 15.0
                held = "0"
                while time.monotonic() < deadline:
                    held = self._psql_value(
                        harness,
                        server,
                        "SELECT count(*) FROM pg_stat_activity WHERE usename = 'postgres' "
                        "AND pid <> pg_backend_pid()",
                    )
                    if held not in ("", "0"):
                        break
                    time.sleep(0.25)
                self.assertNotEqual(held, "0", "idle SQL session was not established")
                postmaster = harness.exec_in(
                    server,
                    ["sh", "-c", "head -1 /srv/pgdata/19/main/postmaster.pid"],
                ).stdout.strip()
                self.assertTrue(postmaster)
                harness.exec_in(server, ["sh", "-c", f"kill -TERM {postmaster}"])
                time.sleep(1.5)
                rejecting = harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "pg_isready",
                        "-h",
                        harness.server_address,
                        "-p",
                        "5432",
                    ],
                    check=False,
                )
                self.assertNotEqual(rejecting.returncode, 0)
                self.assertIn("rejecting connections", rejecting.stdout)
                self.assertEqual(
                    harness.exec_in(
                        server,
                        ["systemctl", "is-active", "postgresql@19-main.service"],
                        check=False,
                    ).stdout.strip(),
                    "active",
                )
                self.assertTrue(self._served_cert_fingerprint(harness, server))
                try:
                    expect_run(
                        "postgresql rejecting connections",
                        False,
                        failed={"postgresql"},
                    )
                finally:
                    harness.exec_in(
                        server, ["sh", "-c", f"kill -INT {postmaster}"], check=False
                    )
                    deadline = time.monotonic() + 20.0
                    while time.monotonic() < deadline:
                        state = harness.exec_in(
                            server,
                            ["systemctl", "is-active", "postgresql@19-main.service"],
                            check=False,
                        ).stdout.strip()
                        if state != "active":
                            break
                        time.sleep(0.25)
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            "pkill -f '[h]oldfifo' || true; pkill -u postgres -x psql || true",
                        ],
                        check=False,
                    )
                    harness.exec_in(
                        server, ["systemctl", "start", "postgresql@19-main.service"]
                    )
                    self._wait_for_postgres(harness, server)
                    self._wait_for_archive_idle(harness, server)
                expect_run("postgresql restored", True)

                # Logical dump: old newest set fails even when a newer incomplete set exists.
                sets = self._logical_dump_sets(harness, server)
                self.assertEqual(len(sets), 1, sets)
                current_set = sets[0]
                old_set = (
                    datetime.now(timezone.utc) - timedelta(days=9)
                ).strftime("%Y%m%dT%H%M%SZ")
                incomplete_set = (
                    datetime.now(timezone.utc) + timedelta(days=1)
                ).strftime("%Y%m%dT%H%M%SZ")
                harness.exec_in(
                    server,
                    [
                        "sudo",
                        "-u",
                        "postgres",
                        "sh",
                        "-c",
                        "set -eu; cd /srv/pgbackrest/logical; "
                        f"mv {current_set} {old_set}; "
                        f"mkdir -p {incomplete_set}",
                    ],
                )
                try:
                    expect_run(
                        "logical dump older than 8 days",
                        False,
                        failed={"logical_dump"},
                    )
                    harness.exec_in(
                        server,
                        [
                            "sudo",
                            "-u",
                            "postgres",
                            "sh",
                            "-c",
                            "set -eu; cd /srv/pgbackrest/logical; "
                            f"mv {old_set} {current_set}",
                        ],
                    )
                    expect_run("logical dump recent with incomplete dir", True)
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sudo",
                            "-u",
                            "postgres",
                            "sh",
                            "-c",
                            "set -eu; cd /srv/pgbackrest/logical; "
                            f"rm -rf {incomplete_set} {old_set}; "
                            f"test -d {current_set} || mv {old_set} {current_set} 2>/dev/null || true",
                        ],
                        check=False,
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
                    expect_run(
                        "capacity at least 70 percent full",
                        False,
                        failed={"capacity"},
                    )
                finally:
                    harness.exec_in(server, ["rm", "-f", "/mnt/hc-cap/fill"])
                expect_run("capacity below 70 percent", True)

                # TLS: a valid, trusted, correctly named short-lived certificate fails.
                short_cert, short_key = self._issue_short_lived_cert(
                    harness.server_address, days=5
                )
                expected_short_fp = hashlib.sha256(
                    ssl.PEM_cert_to_DER_cert(short_cert)
                ).hexdigest()
                original_fp = self._served_cert_fingerprint(harness, server)
                self.assertNotEqual(expected_short_fp, original_fp)
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "cp -a /etc/postgresql/19/main/server.crt /root/hc-orig.crt && "
                        "cp -a /etc/postgresql/19/main/server.key /root/hc-orig.key",
                    ],
                )
                harness.exec_in(
                    server,
                    ["sh", "-c", "cat > /root/hc-short.crt && chmod 0600 /root/hc-short.crt"],
                    input=short_cert,
                )
                harness.exec_in(
                    server,
                    ["sh", "-c", "cat > /root/hc-short.key && chmod 0600 /root/hc-short.key"],
                    input=short_key,
                )
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "install -o postgres -g postgres -m 0644 /root/hc-short.crt "
                        "/etc/postgresql/19/main/server.crt && "
                        "install -o postgres -g postgres -m 0600 /root/hc-short.key "
                        "/etc/postgresql/19/main/server.key && "
                        "pg_ctlcluster 19 main reload",
                    ],
                )
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    if self._served_cert_fingerprint(harness, server) == expected_short_fp:
                        break
                    time.sleep(0.25)
                else:
                    self.fail("PostgreSQL did not reload the short-lived certificate")
                try:
                    expect_run(
                        "TLS certificate expires within 30 days",
                        False,
                        failed={"tls"},
                    )
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            "install -o postgres -g postgres -m 0644 /root/hc-orig.crt "
                            "/etc/postgresql/19/main/server.crt && "
                            "install -o postgres -g postgres -m 0600 /root/hc-orig.key "
                            "/etc/postgresql/19/main/server.key && "
                            "pg_ctlcluster 19 main reload",
                        ],
                    )
                    deadline = time.monotonic() + 15.0
                    while time.monotonic() < deadline:
                        if self._served_cert_fingerprint(harness, server) == original_fp:
                            break
                        time.sleep(0.25)
                    else:
                        self.fail("PostgreSQL did not restore the original certificate")
                self._wait_for_archive_idle(harness, server)
                expect_run("TLS certificate restored", True)

                checks, metrics_timestamp = self._read_health_metrics(
                    harness, server
                )
                scraped = self._scrape_metrics(
                    harness,
                    admitted,
                    harness.server_address,
                    9100,
                    'alexandria_health_check_ok{check="tls"} 1',
                    timeout=30,
                )
                self.assertIn("node_textfile_scrape_error 0", scraped)
                for name in HEALTH_CHECK_NAMES:
                    self.assertIn(
                        f'alexandria_health_check_ok{{check="{name}"}} 1',
                        scraped,
                    )
                scraped_timestamp = re.search(
                    r"^alexandria_health_check_timestamp_seconds ([\d.e+]+)$",
                    scraped,
                    re.MULTILINE,
                )
                self.assertIsNotNone(
                    scraped_timestamp,
                    "Node Exporter did not serve the health timestamp",
                )
                self.assertEqual(
                    float(scraped_timestamp.group(1)),
                    float(metrics_timestamp),
                )

                # Write failure: the metrics directory is replaced by a file.
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "mv /var/lib/alexandria/metrics "
                        "/var/lib/alexandria/metrics.saved && "
                        ": > /var/lib/alexandria/metrics",
                    ],
                )
                try:
                    stub.clear()
                    result, _ = self._run_healthcheck(harness, server)
                    self.assertEqual(
                        result.returncode,
                        0,
                        "health check must stay healthy when the metrics file "
                        "cannot be written",
                    )
                    self._expect_healthcheck_ping(
                        stub,
                        fail=False,
                        context="metrics directory replaced by a file",
                    )
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            "rm -f /var/lib/alexandria/metrics && "
                            "mv /var/lib/alexandria/metrics.saved "
                            "/var/lib/alexandria/metrics",
                        ],
                    )
        self.assertEqual(harness.remaining_resources(), [])

    def test_healthcheck_nfs_unreachable_finishes_and_fails(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="pgdata")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="nfs healthcheck baseline")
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
                base_path = HEALTHCHECK_PATH + "/"
                healthcheck_url = f"{stub.base_url}{base_path}"
                extra_vars = self._database_vars(harness, disk.device)
                extra_vars.update(
                    {
                        "postgresql_healthchecks_url": healthcheck_url,
                        "postgresql_healthcheck_capacity_paths": ["/mnt/hc-cap"],
                    }
                )
                first = self._run_database(harness, server, extra_vars)
                self._assert_server_ok(first, server, context="nfs healthcheck first run")
                self._wait_for_archive_idle(harness, server)
                harness.exec_in(
                    server, ["systemctl", "stop", "alexandria-healthcheck.timer"]
                )
                mounted = harness.exec_in(
                    server,
                    ["findmnt", "-n", "-o", "TARGET,FSTYPE", "--mountpoint", "/srv/pgbackrest"],
                    check=False,
                )
                self.assertEqual(mounted.returncode, 0, mounted.stdout + mounted.stderr)
                self.assertIn("nfs4", mounted.stdout)
                share_before = harness.exec_in(
                    server,
                    ["sh", "-c", f"find {NFS_SHARE_DIRECTORY} -mindepth 1 -print | sort"],
                ).stdout
                harness.exec_in(server, ["systemctl", "stop", "nfs-server.service"])
                self.assertFalse(
                    harness.tcp_connect(server, "127.0.0.1", 2049, timeout=1.0),
                    "NFS server port 2049 must be closed for the unreachable test",
                )
                stub.clear()
                started = int(time.time())
                result, elapsed = self._run_healthcheck(
                    harness, server, timeout=65
                )
                finished = int(time.time())
                self.assertLess(
                    elapsed,
                    60.0,
                    f"health check took {elapsed:.1f}s with NFS unreachable",
                )
                self.assertNotEqual(
                    result.returncode, 0, "health check must fail with NFS unreachable"
                )
                self._expect_healthcheck_ping(
                    stub,
                    fail=True,
                    context="NFS unreachable",
                    base_path=base_path,
                )
                checks, timestamp = self._read_health_metrics(harness, server)
                self.assertEqual(
                    checks,
                    {
                        name: 0 if name in {"mounts", "backup", "logical_dump"} else 1
                        for name in HEALTH_CHECK_NAMES
                    },
                    "NFS unreachable",
                )
                self.assertGreaterEqual(timestamp, started)
                self.assertLessEqual(timestamp, finished)

                for unit in (
                    "pgbackrest-full.service",
                    "alexandria-logical-dump.service",
                ):
                    started_at = time.monotonic()
                    job = harness.exec_in(
                        server,
                        ["systemctl", "start", unit],
                        check=False,
                        timeout=45,
                    )
                    job_elapsed = time.monotonic() - started_at
                    self.assertNotEqual(
                        job.returncode,
                        0,
                        f"{unit} must fail loudly when the mounted share is unreachable",
                    )
                    self.assertLess(
                        job_elapsed,
                        30.0,
                        f"{unit} took {job_elapsed:.1f}s with unreachable NFS",
                    )
                    failed_state = harness.exec_in(
                        server,
                        ["systemctl", "is-failed", unit],
                        check=False,
                    )
                    self.assertEqual(
                        failed_state.stdout.strip(),
                        "failed",
                        f"{unit}: {failed_state.stdout}{failed_state.stderr}",
                    )
                    journal = harness.exec_in(
                        server,
                        ["journalctl", "--no-pager", "-n", "10", "-u", unit],
                        check=False,
                    ).stdout.lower()
                    self.assertTrue(
                        "unavailable" in journal or "unexpected source" in journal,
                        f"{unit} did not record a clear failure: {journal}",
                    )
                share_after = harness.exec_in(
                    server,
                    ["sh", "-c", f"find {NFS_SHARE_DIRECTORY} -mindepth 1 -print | sort"],
                ).stdout
                self.assertEqual(
                    share_after,
                    share_before,
                    "unreachable scheduled jobs must not write to the backup share",
                )
        self.assertEqual(harness.remaining_resources(), [])


if __name__ == "__main__":
    unittest.main()
