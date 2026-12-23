from __future__ import annotations

import sys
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

    def _object_store_vars(
        self, harness: DockerHarness, data_device: str, **overrides: object
    ) -> dict[str, object]:
        values: dict[str, object] = {
            "object_store_data_device": data_device,
        }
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

    def test_garage_runs_on_loopback_and_is_idempotent(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = harness.start_client("client", address=harness.client_address)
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
