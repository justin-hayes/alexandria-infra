from __future__ import annotations

import hashlib
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from docker_harness import (  # noqa: E402
    DockerHarness,
    HttpStub,
    ServerImage,
    require_docker,
)
from playbook_test_support import PlaybookTestSupport  # noqa: E402


S3_CERT_NAME = "s3.infra.justinhayes.me"
OBJECT_KEY = "loopback-object.txt"
OBJECT_PAYLOAD = "garage-loopback-object-payload-2d1f9c"
TEST_BUCKET = "playbook-test"
TEST_KEY_NAME = "playbook-test-key"


class ObjectStorePlaybookTests(PlaybookTestSupport, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.image = ServerImage()
        cls.addClassCleanup(cls.image.close)
        cls.image.build()
        cls.pki_dir = Path(tempfile.mkdtemp(prefix="ai-object-pki-"))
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
                S3_CERT_NAME,
                "--address",
                "192.168.0.16",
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

    def _object_store_vars(
        self,
        harness: DockerHarness,
        data_device: str,
        *,
        apps: list[dict[str, object]] | None = None,
        include_cert: bool = True,
        include_key: bool = True,
        **overrides: object,
    ) -> dict[str, object]:
        if apps is None:
            apps = [
                {
                    "name": "mouseion",
                    "clients": [
                        {"name": "testclient", "address": harness.client_address}
                    ],
                }
            ]
        values: dict[str, object] = {
            "object_store_data_device": data_device,
            "object_store_listen_address": harness.server_address,
            "object_store_apps": apps,
        }
        if include_cert:
            values["vault_object_store_server_cert"] = self.server_cert
        if include_key:
            values["vault_object_store_server_key"] = self.server_key
        values.update(overrides)
        return values

    def _run_object_store(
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
            "ansible/playbooks/object-store.yml",
            groups={"standalone": [server], "object_store": [server]},
            limit=server,
            extra_vars=extra_vars,
            timeout=timeout,
            verbosity=verbosity,
            extra_env=extra_env,
        )

    def _garage_cli(self, harness: DockerHarness, server: str, *args: object):
        return harness.exec_in(
            server,
            ["/usr/local/bin/garage", *[str(arg) for arg in args]],
            check=False,
            timeout=60,
        )

    def _wait_for_garage(
        self, harness: DockerHarness, server: str, timeout: float = 90
    ) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            state = harness.exec_in(
                server, ["systemctl", "is-active", "garage.service"], check=False
            )
            active = state.stdout.strip()
            health = self._garage_cli(harness, server, "health")
            if (
                active == "active"
                and health.returncode == 0
                and harness.tcp_connect(server, "127.0.0.1", 3900, timeout=1.0)
                and harness.tcp_connect(server, "127.0.0.1", 3901, timeout=1.0)
            ):
                return
            last = (
                f"service={active!r} health={health.returncode} "
                f"health_output={(health.stdout + health.stderr).strip()!r}"
            )
            time.sleep(0.5)
        logs = harness.exec_in(
            server,
            ["journalctl", "--no-pager", "-n", "60", "-u", "garage.service"],
            check=False,
        )
        self.fail(
            f"Garage in {server} did not become ready: {last}\n"
            f"{logs.stdout}\n{logs.stderr}"
        )

    def _create_bucket_and_key(
        self, harness: DockerHarness, server: str
    ) -> tuple[str, str, str]:
        bucket = self._garage_cli(harness, server, "bucket", "create", TEST_BUCKET)
        self.assertEqual(
            bucket.returncode, 0, bucket.stdout + bucket.stderr
        )
        created = self._garage_cli(harness, server, "key", "create", TEST_KEY_NAME)
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        key_id = self._garage_cli(
            harness, server, "key", "info", "--key-id", TEST_KEY_NAME
        )
        self.assertEqual(key_id.returncode, 0, key_id.stdout + key_id.stderr)
        secret = self._garage_cli(
            harness, server, "key", "info", "--secret-key", TEST_KEY_NAME
        )
        self.assertEqual(secret.returncode, 0, secret.stdout + secret.stderr)
        access_key = key_id.stdout.strip()
        secret_key = secret.stdout.strip()
        self.assertTrue(access_key)
        self.assertTrue(secret_key)
        allowed = self._garage_cli(
            harness,
            server,
            "bucket",
            "allow",
            "--read",
            "--write",
            "--key",
            access_key,
            TEST_BUCKET,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        return TEST_BUCKET, access_key, secret_key

    def _s3_object(
        self,
        harness: DockerHarness,
        server: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        *,
        put: bool,
        object_key: str = OBJECT_KEY,
        payload: str = OBJECT_PAYLOAD,
    ) -> str:
        script = """
import os
import boto3
from botocore.config import Config

client = boto3.client(
    "s3",
    endpoint_url="http://127.0.0.1:3900",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    config=Config(
        s3={"addressing_style": "path"},
        retries={"max_attempts": 2},
    ),
)
if os.environ["S3_PUT"] == "1":
    client.put_object(
        Bucket=os.environ["S3_BUCKET"],
        Key=os.environ["S3_KEY"],
        Body=os.environ["S3_PAYLOAD"].encode(),
    )
response = client.get_object(
    Bucket=os.environ["S3_BUCKET"],
    Key=os.environ["S3_KEY"],
)
body = response["Body"].read().decode()
if body != os.environ["S3_PAYLOAD"]:
    raise SystemExit("object payload mismatch")
print(body)
"""
        result = harness.exec_in(
            server,
            ["python3", "-c", script],
            check=False,
            timeout=60,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_BUCKET": bucket,
                "S3_KEY": object_key,
                "S3_PAYLOAD": payload,
                "S3_PUT": "1" if put else "0",
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_missing_certificate_variables_are_named(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            missing_both = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    include_cert=False,
                    include_key=False,
                ),
            )
            self.assertNotEqual(missing_both.returncode, 0, missing_both.diagnostics())
            output = missing_both.stdout + missing_both.stderr
            self.assertIn("vault_object_store_server_cert", output)
            self.assertIn("vault_object_store_server_key", output)
            self.assertNotIn("vault_postgresql_ca_key", output)

            missing_key = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    include_cert=True,
                    include_key=False,
                ),
            )
            self.assertNotEqual(missing_key.returncode, 0, missing_key.diagnostics())
            output = missing_key.stdout + missing_key.stderr
            self.assertIn("vault_object_store_server_key", output)
            self.assertNotIn("vault_object_store_server_cert", output)

            untouched = harness.exec_in(
                server,
                ["sh", "-c", "test ! -e /etc/ssl/alexandria/object-store.key"],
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
                "192.168.0.0/24",
                "192.168.0.*",
                "dev01",
                "192.168.0",
                "192.168.0.256",
                "192.168.0.1/31",
                "0.0.0.0",
                "255.255.255.255",
                "fe80::1",
            ):
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(
                        harness,
                        "/dev/does-not-exist",
                        apps=[
                            {
                                "name": "mouseion",
                                "clients": [
                                    {"name": "dev01", "address": address}
                                ],
                            }
                        ],
                    ),
                )
                self.assertNotEqual(result.returncode, 0, f"{address}\n{result.diagnostics()}")
                output = result.stdout + result.stderr
                self.assertIn("exact IPv4", output)
                self.assertIn("address ranges are refused", output)

            accepted = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    apps=[
                        {
                            "name": "mouseion",
                            "clients": [
                                {
                                    "name": "dev01",
                                    "address": harness.client_address + "/32",
                                }
                            ],
                        }
                    ],
                ),
            )
            self.assertNotEqual(accepted.returncode, 0, accepted.diagnostics())
            self.assertNotIn("exact IPv4", accepted.stdout + accepted.stderr)
            self.assertIn(
                "existing block device", accepted.stdout + accepted.stderr
            )

            for path in (
                "/etc/nginx/conf.d/alexandria-object-store.conf",
                "/etc/ssl/alexandria/object-store.key",
            ):
                untouched = harness.exec_in(
                    server,
                    ["sh", "-c", f"test ! -e {path}"],
                    check=False,
                )
                self.assertEqual(untouched.returncode, 0, path)
        self.assertEqual(harness.remaining_resources(), [])

    def _write_trusted_ca(self, harness: DockerHarness, client: str) -> None:
        harness.exec_in(
            client,
            [
                "sh",
                "-c",
                "cat > /tmp/object-store-ca.crt && chmod 0644 /tmp/object-store-ca.crt",
            ],
            input=self.ca_cert,
        )

    def _wait_for_nginx(
        self, harness: DockerHarness, server: str, timeout: float = 60
    ) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            state = harness.exec_in(
                server, ["systemctl", "is-active", "nginx.service"], check=False
            )
            active = state.stdout.strip()
            if active == "active" and harness.tcp_connect(
                server, harness.server_address, 443, timeout=1.0
            ):
                return
            last = f"service={active!r}"
            time.sleep(0.5)
        logs = harness.exec_in(
            server,
            ["journalctl", "--no-pager", "-n", "60", "-u", "nginx.service"],
            check=False,
        )
        self.fail(
            f"nginx in {server} did not become ready: {last}\n"
            f"{logs.stdout}\n{logs.stderr}"
        )

    def _s3_over_tls(
        self,
        harness: DockerHarness,
        client: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        *,
        use_ca: bool,
        put: bool = True,
        object_key: str = "verified-tls-object.bin",
    ):
        script = """
import hashlib
import os
import boto3
from botocore.config import Config

verify = os.environ["S3_CA_PATH"] if os.environ["S3_USE_CA"] == "1" else True
client = boto3.client(
    "s3",
    endpoint_url="https://s3.infra.justinhayes.me:443",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    verify=verify,
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=10,
        read_timeout=120,
        retries={"max_attempts": 1},
    ),
)
size = 20 * 1024 * 1024
unit = b"garage-verified-tls-payload-"
payload = (unit * (size // len(unit) + 1))[:size]
if os.environ["S3_PUT"] == "1":
    client.put_object(
        Bucket=os.environ["S3_BUCKET"],
        Key=os.environ["S3_KEY"],
        Body=payload,
    )
response = client.get_object(
    Bucket=os.environ["S3_BUCKET"],
    Key=os.environ["S3_KEY"],
)
body = response["Body"].read()
if len(body) != size or hashlib.sha256(body).digest() != hashlib.sha256(payload).digest():
    raise SystemExit("object payload mismatch")
print(len(body))
"""
        return harness.exec_in(
            client,
            ["python3", "-c", script],
            check=False,
            timeout=180,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_BUCKET": bucket,
                "S3_KEY": object_key,
                "S3_CA_PATH": "/tmp/object-store-ca.crt",
                "S3_USE_CA": "1" if use_ca else "0",
                "S3_PUT": "1" if put else "0",
            },
        )

    def test_listed_client_uses_verified_tls(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            allowed = harness.start_client(
                "allowed",
                address=harness.client_address,
                extra_args=(
                    "--add-host",
                    f"{S3_CERT_NAME}:{harness.server_address}",
                ),
            )
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())

            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[
                    {
                        "name": "mouseion",
                        "clients": [
                            {"name": "dev01", "address": harness.client_address}
                        ],
                    }
                ],
            )
            first = self._run_object_store(harness, server, extra_vars, verbosity=3)
            self._assert_server_ok(first, server, context="TLS first run")
            self.assertGreater(first.changed, 0, first.diagnostics())
            output = first.stdout + first.stderr
            for line in self.server_key.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("-----"):
                    self.assertNotIn(
                        stripped,
                        output,
                        "object store server private key must not appear in playbook output",
                    )

            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            key_permissions = harness.exec_in(
                server,
                [
                    "stat",
                    "-c",
                    "%a %U %G",
                    "/etc/ssl/alexandria/object-store.key",
                ],
            ).stdout.strip()
            self.assertEqual(key_permissions, "600 root root")
            ca_installed = harness.exec_in(
                server,
                [
                    "test",
                    "-f",
                    "/usr/local/share/ca-certificates/alexandria-ca.crt",
                ],
                check=False,
            )
            self.assertEqual(ca_installed.returncode, 0)

            bucket, access_key, secret_key = self._create_bucket_and_key(
                harness, server
            )
            self._install_s3_client_tools(harness, allowed)
            self._write_trusted_ca(harness, allowed)

            verified = self._s3_over_tls(
                harness,
                allowed,
                bucket,
                access_key,
                secret_key,
                use_ca=True,
            )
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            self.assertEqual(verified.stdout.strip(), str(20 * 1024 * 1024))

            unverified = self._s3_over_tls(
                harness,
                allowed,
                bucket,
                access_key,
                secret_key,
                use_ca=False,
            )
            self.assertNotEqual(
                unverified.returncode,
                0,
                "a client without the private CA must not verify the server",
            )
            self.assertIn(
                "certificate",
                (unverified.stdout + unverified.stderr).lower(),
            )

            self.assertFalse(
                harness.tcp_connect(allowed, harness.server_address, 80, timeout=2.0),
                "port 80 must be closed",
            )

            self._docker("restart", server, timeout=120)
            self._wait_for_systemd(harness, server)
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            after_restart = self._s3_over_tls(
                harness,
                allowed,
                bucket,
                access_key,
                secret_key,
                use_ca=True,
                put=False,
            )
            self.assertEqual(
                after_restart.returncode,
                0,
                after_restart.stdout + after_restart.stderr,
            )
            self.assertEqual(after_restart.stdout.strip(), str(20 * 1024 * 1024))

            second = self._run_object_store(harness, server, extra_vars)
            self._assert_zero_changes(second, server, context="TLS second run")
        self.assertEqual(harness.remaining_resources(), [])

    def test_certificate_change_reloads_nginx_only(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            extra_vars = self._object_store_vars(harness, disk.device)

            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="TLS rotation setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            def served_certificate_fingerprint() -> str:
                script = (
                    "import hashlib, socket, ssl, sys\n"
                    "raw = socket.create_connection((sys.argv[1], 443), timeout=5)\n"
                    "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)\n"
                    "ctx.check_hostname = False\n"
                    "ctx.verify_mode = ssl.CERT_NONE\n"
                    "with ctx.wrap_socket(raw, server_hostname=sys.argv[2]) as tls:\n"
                    "    cert = tls.getpeercert(binary_form=True)\n"
                    "print(hashlib.sha256(cert).hexdigest())\n"
                )
                result = harness.exec_in(
                    server,
                    ["python3", "-c", script, harness.server_address, S3_CERT_NAME],
                    timeout=30,
                )
                return result.stdout.strip()

            def garage_pid() -> str:
                return harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "show",
                        "-p",
                        "MainPID",
                        "--value",
                        "garage.service",
                    ],
                ).stdout.strip()

            pid_before = garage_pid()
            fingerprint_before = served_certificate_fingerprint()

            new_cert, new_key = self._issue_server_cert(
                "192.168.0.16", label="rotation", name=S3_CERT_NAME
            )
            expected_fingerprint = hashlib.sha256(
                ssl.PEM_cert_to_DER_cert(new_cert)
            ).hexdigest()
            rotated_vars = dict(extra_vars)
            rotated_vars["vault_object_store_server_cert"] = new_cert
            rotated_vars["vault_object_store_server_key"] = new_key
            rotated = self._run_object_store(harness, server, rotated_vars)
            self._assert_server_ok(rotated, server, context="TLS rotation")
            self.assertGreater(rotated.changed, 0, rotated.diagnostics())
            self.assertEqual(
                garage_pid(),
                pid_before,
                "certificate rotation must reload nginx, not restart Garage",
            )
            self.assertEqual(
                served_certificate_fingerprint(),
                expected_fingerprint,
                "the rotated certificate must be served",
            )
            self.assertNotEqual(expected_fingerprint, fingerprint_before)

            again = self._run_object_store(harness, server, rotated_vars)
            self._assert_zero_changes(again, server, context="TLS rotation second run")
        self.assertEqual(harness.remaining_resources(), [])

    def test_unlisted_client_is_refused(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            allowed = harness.start_client(
                "allowed", address=harness.client_address
            )
            refused = harness.start_client("refused", address=harness.address(21))
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())

            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[
                    {
                        "name": "mouseion",
                        "clients": [
                            {"name": "dev01", "address": harness.client_address}
                        ],
                    }
                ],
            )
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="client admission setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            self.assertTrue(
                harness.tcp_connect(
                    allowed, harness.server_address, 443, timeout=2.0
                ),
                "the listed client must reach port 443",
            )
            self.assertFalse(
                harness.tcp_connect(
                    refused, harness.server_address, 443, timeout=2.0
                ),
                "an unlisted client must not reach port 443",
            )

            removed_vars = dict(extra_vars)
            removed_vars["object_store_apps"] = [
                {"name": "mouseion", "clients": []}
            ]
            removed = self._run_object_store(harness, server, removed_vars)
            self._assert_server_ok(removed, server, context="client removal")
            self.assertGreater(removed.changed, 0, removed.diagnostics())
            self.assertFalse(
                harness.tcp_connect(
                    allowed, harness.server_address, 443, timeout=2.0
                ),
                "removing a client must close port 443 on the next run",
            )
            self.assertFalse(
                harness.tcp_connect(
                    refused, harness.server_address, 443, timeout=2.0
                ),
                "an unlisted client must stay refused",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_garage_runs_on_loopback_and_is_idempotent(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = harness.start_client("client", address=harness.client_address)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            extra_vars = self._object_store_vars(harness, disk.device)

            first = self._run_object_store(
                harness, server, extra_vars, verbosity=3
            )
            self._assert_server_ok(first, server, context="Garage first run")
            self.assertGreater(first.changed, 0, first.diagnostics())
            self._wait_for_garage(harness, server)
            self._install_s3_client_tools(harness, server)

            rpc_secret = harness.exec_in(server, ["cat", "/etc/garage/rpc-secret"]).stdout
            self.assertRegex(rpc_secret.strip(), r"^[0-9a-f]{64}$")
            self.assertNotIn(
                rpc_secret.strip(),
                first.stdout + first.stderr,
                "the RPC secret must not appear in playbook output",
            )
            secret_permissions = harness.exec_in(
                server,
                ["stat", "-c", "%a %U %G", "/etc/garage/rpc-secret"],
            ).stdout.strip()
            self.assertEqual(secret_permissions, "640 root garage")

            bucket, access_key, secret_key = self._create_bucket_and_key(
                harness, server
            )
            body = self._s3_object(
                harness, server, bucket, access_key, secret_key, put=True
            )
            self.assertEqual(body, OBJECT_PAYLOAD)

            self.assertTrue(harness.tcp_connect(server, "127.0.0.1", 3900, timeout=2.0))
            self.assertTrue(harness.tcp_connect(server, "127.0.0.1", 3901, timeout=2.0))
            for port in (3900, 3901, 3902, 3903):
                self.assertFalse(
                    harness.tcp_connect(client, harness.server_address, port, timeout=2.0),
                    f"Garage port {port} must not answer from another container",
                )
            self.assertFalse(
                harness.tcp_connect(server, "127.0.0.1", 3903, timeout=1.0),
                "the Garage admin API must not listen without an admin section",
            )

            second = self._run_object_store(harness, server, extra_vars)
            self._assert_zero_changes(second, server, context="Garage second run")
            rpc_secret_after = harness.exec_in(
                server, ["cat", "/etc/garage/rpc-secret"]
            ).stdout
            self.assertEqual(
                rpc_secret_after,
                rpc_secret,
                "the RPC secret must be generated only once",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_disk_guard_refuses_unrecognized_disks(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()

            wrong_size = harness.attach_loop_disk(size_gib=49, name="wrong-size")
            try:
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(harness, wrong_size.device),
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
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(harness, unrecognized.device),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                self.assertIn(
                    "unrecognized signature", result.stdout + result.stderr
                )
            finally:
                harness.detach_loop_disk(unrecognized)

            mounted_elsewhere = harness.attach_loop_disk(
                size_gib=50, name="mounted-elsewhere"
            )
            try:
                self._mkfs_ext4(mounted_elsewhere.device, "garage")
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"mkdir -p /mnt/guard && mount {mounted_elsewhere.device} /mnt/guard",
                    ],
                )
                try:
                    result = self._run_object_store(
                        harness,
                        server,
                        self._object_store_vars(harness, mounted_elsewhere.device),
                    )
                    self.assertNotEqual(result.returncode, 0, result.diagnostics())
                    self.assertIn(
                        "mounted at /mnt/guard", result.stdout + result.stderr
                    )
                finally:
                    harness.exec_in(server, ["umount", "/mnt/guard"], check=False)
            finally:
                harness.detach_loop_disk(mounted_elsewhere)

            disk = harness.attach_loop_disk(size_gib=50, name="labelled-garage")
            self._mkfs_ext4(disk.device, "garage")
            marker = "labelled garage data survives\n"
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    f"set -e; mkdir -p /mnt/pre; mount {disk.device} /mnt/pre; "
                    f"printf '{marker}' > /mnt/pre/marker.txt; sync; umount /mnt/pre",
                ],
            )
            uuid_before = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertTrue(uuid_before)

            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            result = self._run_object_store(
                harness,
                server,
                self._object_store_vars(harness, disk.device),
            )
            self._assert_server_ok(result, server, context="labelled garage first run")
            self.assertGreater(result.changed, 0, result.diagnostics())
            self._wait_for_garage(harness, server)
            self.assertEqual(
                harness.exec_in(server, ["cat", "/srv/garage/marker.txt"]).stdout,
                marker,
            )
            uuid_after = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertEqual(
                uuid_after,
                uuid_before,
                "a labelled garage disk must not be formatted",
            )
            self.assertEqual(
                harness.exec_in(
                    server, ["findmnt", "-n", "-o", "SOURCE", "/srv/garage"]
                ).stdout.strip(),
                disk.device,
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_garage_restarts_unattended_and_needs_its_disk(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            extra_vars = self._object_store_vars(harness, disk.device)

            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="Garage first run")
            self._wait_for_garage(harness, server)
            self._install_s3_client_tools(harness, server)

            bucket, access_key, secret_key = self._create_bucket_and_key(
                harness, server
            )
            body = self._s3_object(
                harness, server, bucket, access_key, secret_key, put=True
            )
            self.assertEqual(body, OBJECT_PAYLOAD)

            self._docker("restart", server, timeout=120)
            self._wait_for_systemd(harness, server)
            self._wait_for_garage(harness, server)
            after_restart = self._s3_object(
                harness, server, bucket, access_key, secret_key, put=False
            )
            self.assertEqual(after_restart, OBJECT_PAYLOAD)

            self._docker("stop", server, timeout=120)
            harness.detach_loop_disk(disk)
            self._docker("start", server, timeout=120)
            self._wait_for_systemd(harness, server)
            deadline = time.monotonic() + 30
            state = ""
            while time.monotonic() < deadline:
                active = harness.exec_in(
                    server, ["systemctl", "is-active", "garage.service"], check=False
                )
                state = active.stdout.strip()
                if state in {"inactive", "failed"}:
                    break
                time.sleep(0.5)
            self.assertIn(
                state,
                {"inactive", "failed"},
                f"Garage must stay stopped without its data disk (state: {state!r})",
            )
            self.assertFalse(
                harness.tcp_connect(server, "127.0.0.1", 3900, timeout=2.0),
                "Garage must not answer on its S3 port without its data disk",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_wrong_checksum_is_refused(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            with HttpStub(harness) as stub:
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(
                        harness,
                        disk.device,
                        object_store_garage_download_url=f"{stub.base_url}/garage",
                    ),
                )
            self.assertNotEqual(result.returncode, 0, result.diagnostics())
            output = result.stdout + result.stderr
            self.assertIn("checksum", output.lower())
            active = harness.exec_in(
                server, ["systemctl", "is-active", "garage.service"], check=False
            )
            self.assertNotEqual(
                active.stdout.strip(),
                "active",
                "Garage must not start when its binary checksum is wrong",
            )
            self.assertFalse(
                harness.tcp_connect(server, "127.0.0.1", 3900, timeout=2.0),
                "Garage must not listen when its binary checksum is wrong",
            )
        self.assertEqual(harness.remaining_resources(), [])


if __name__ == "__main__":
    unittest.main()
