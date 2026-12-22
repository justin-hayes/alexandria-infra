from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from docker_harness import (  # noqa: E402
    DockerHarness,
    ServerImage,
    require_docker,
)


class DockerAvailabilityTests(unittest.TestCase):
    def test_skips_with_a_clear_message_locally_when_docker_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as empty_path:
            with mock.patch.dict(os.environ, {"PATH": empty_path, "CI": ""}, clear=False):
                with self.assertRaises(unittest.SkipTest) as caught:
                    require_docker()
        self.assertIn("Docker", str(caught.exception))

    def test_fails_instead_of_skipping_in_ci_when_docker_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as empty_path:
            with mock.patch.dict(os.environ, {"PATH": empty_path, "CI": "true"}, clear=False):
                with self.assertRaises(RuntimeError) as caught:
                    require_docker()
        self.assertIn("CI", str(caught.exception))
        self.assertIn("Docker", str(caught.exception))


class StandaloneVMBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.image = ServerImage()
        cls.addClassCleanup(cls.image.close)
        cls.image.build()

    def test_baseline_firewall_and_second_run_with_no_changes(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            harness.exec_detached(
                server,
                ["python3", "-m", "http.server", "8080", "--bind", "0.0.0.0"],
            )
            harness.wait_for_local_port(server, 22)
            harness.wait_for_local_port(server, 8080)
            client = harness.start_client("client", address=harness.client_address)

            first = harness.run_playbook(
                "ansible/playbooks/site.yml",
                limit=server,
            )
            self.assertEqual(first.returncode, 0, first.diagnostics())
            self.assertIn(server, first.recap, first.diagnostics())
            self.assertGreater(first.ok, 0, first.diagnostics())
            self.assertEqual(first.failed, 0, first.diagnostics())
            self.assertEqual(first.unreachable, 0, first.diagnostics())

            self.assertTrue(
                harness.tcp_connect(client, harness.server_address, 22, timeout=5.0),
                "a client in lan_cidr must reach the server on port 22",
            )
            self.assertFalse(
                harness.tcp_connect(client, harness.server_address, 8080, timeout=2.0),
                "a client in lan_cidr must not reach another listening port",
            )

            second = harness.run_playbook(
                "ansible/playbooks/site.yml",
                limit=server,
            )
            self.assertEqual(second.returncode, 0, second.diagnostics())
            self.assertIn(server, second.recap, second.diagnostics())
            self.assertGreater(second.ok, 0, second.diagnostics())
            self.assertEqual(second.failed, 0, second.diagnostics())
            self.assertEqual(second.unreachable, 0, second.diagnostics())
            self.assertEqual(
                second.changed,
                0,
                f"second baseline run must change nothing\n{second.diagnostics()}",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_loop_disk_is_50_gib_exactly_inside_the_container(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50)
            self.assertEqual(disk.size_bytes, 50 * 1024**3)
            self.assertEqual(disk.path.stat().st_size, 53687091200)
            self.assertLess(
                disk.path.stat().st_blocks * 512,
                1024 * 1024,
                "the 50 GiB backing file must stay sparse",
            )
            result = harness.exec_in(server, ["blockdev", "--getsize64", disk.device])
            self.assertEqual(result.stdout.strip(), "53687091200")
            self.assertTrue(
                any(item.startswith("loop:") for item in harness.remaining_resources()),
                "the attached loop device must be tracked before cleanup",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_resources_are_removed_after_a_deliberately_failing_run(self) -> None:
        harness = DockerHarness(image=self.image.name)
        try:
            with harness:
                server = harness.start_server()
                harness.attach_loop_disk(size_gib=50)
                harness.start_client("client", address=harness.client_address)
                failing_playbook = harness.work_dir / "failing.yml"
                failing_playbook.write_text(
                    "---\n"
                    "- name: Deliberately fail\n"
                    "  hosts: standalone\n"
                    "  gather_facts: false\n"
                    "  tasks:\n"
                    "    - name: Fail the harness run\n"
                    "      ansible.builtin.fail:\n"
                    "        msg: deliberate harness failure\n",
                    encoding="utf-8",
                )
                result = harness.run_playbook(failing_playbook, limit=server)
                self.assertNotEqual(result.returncode, 0)
                self.assertGreaterEqual(result.failed, 1)
                self.assertIn("deliberate harness failure", result.stdout)
                left = harness.remaining_resources()
                self.assertTrue(any(item.startswith("container:") for item in left), left)
                self.assertTrue(any(item.startswith("network:") for item in left), left)
                self.assertTrue(any(item.startswith("volume:") for item in left), left)
                self.assertTrue(any(item.startswith("loop:") for item in left), left)
                raise RuntimeError("deliberate harness test failure")
        except RuntimeError as error:
            self.assertEqual(str(error), "deliberate harness test failure")
        else:
            self.fail("the deliberate test failure did not propagate")
        self.assertEqual(harness.remaining_resources(), [])

    def test_resources_are_removed_when_the_backup_share_is_wedged(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            address, path = harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /srv/pgbackrest && "
                    f"mount -t nfs4 -o vers=4.1,hard,noatime {address}:{path} /srv/pgbackrest && "
                    "mkdir /srv/pgbackrest/repo && sync /srv/pgbackrest/repo",
                ],
            )
            # Stop only the server threads, so the hard mount has nobody to answer it.
            harness.exec_in(server, ["sh", "-c", "echo 0 > /proc/fs/nfsd/threads"])
            harness.exec_detached(
                server,
                ["sh", "-c", "cd /srv/pgbackrest && echo data > repo/file && sync repo/file"],
            )
            blocked = harness.exec_in(
                server, ["timeout", "3", "sync", "/srv/pgbackrest/repo"], check=False
            )
            self.assertEqual(
                blocked.returncode,
                124,
                f"the share must be wedged before cleanup: {blocked.stdout}{blocked.stderr}",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_two_harnesses_use_separate_networks(self) -> None:
        with DockerHarness(image=self.image.name) as first:
            with DockerHarness(image=self.image.name) as second:
                self.assertNotEqual(first.subnet, second.subnet)
        self.assertEqual(first.remaining_resources() + second.remaining_resources(), [])


if __name__ == "__main__":
    unittest.main()
