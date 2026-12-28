from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import docker_harness  # noqa: E402
from docker_harness import (  # noqa: E402
    OBJECT_STORE_GARAGE_BINARY,
    OBJECT_STORE_GARAGE_SHA256,
    OBJECT_STORE_GARAGE_VERSION,
    OBJECT_STORE_PACKAGES,
    SERVER_PACKAGES,
    DockerHarness,
    ProvisionedImage,
    ServerImage,
    require_docker,
)
from playbook_test_support import assert_secret_not_in_output  # noqa: E402


class _DockerCommandTestCase(unittest.TestCase):
    """Shared docker CLI wrapper for the standalone harness tests."""

    def _docker(
        self, *args: object, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["docker", *(str(arg) for arg in args)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        if check and result.returncode != 0:
            self.fail(f"docker {' '.join(str(a) for a in args)} failed: {result.stderr}")
        return result


class DockerAvailabilityTests(unittest.TestCase):
    def _env_without_ci(self, path: str) -> dict[str, str]:
        env = {key: value for key, value in os.environ.items() if key != "CI"}
        env["PATH"] = path
        return env

    def test_skips_with_a_clear_message_locally_when_docker_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as empty_path:
            with mock.patch.dict(os.environ, self._env_without_ci(empty_path), clear=True):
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

    def test_empty_ci_still_fails_instead_of_skipping(self) -> None:
        with tempfile.TemporaryDirectory() as empty_path:
            with mock.patch.dict(os.environ, {"PATH": empty_path, "CI": ""}, clear=False):
                with self.assertRaises(RuntimeError) as caught:
                    require_docker()
        self.assertIn("CI", str(caught.exception))
        self.assertIn("Docker", str(caught.exception))

    def test_timed_out_docker_info_skips_locally_and_fails_in_ci(self) -> None:
        with tempfile.TemporaryDirectory() as bin_path:
            docker_bin = Path(bin_path) / "docker"
            docker_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            docker_bin.chmod(0o755)

            def raise_timeout(*_args: object, **_kwargs: object) -> object:
                raise subprocess.TimeoutExpired(["docker", "info"], 60)

            with mock.patch.dict(
                os.environ, self._env_without_ci(bin_path), clear=True
            ):
                with mock.patch.object(docker_harness, "_run", side_effect=raise_timeout):
                    with self.assertRaises(unittest.SkipTest) as caught:
                        require_docker()
            self.assertIn("timed out", str(caught.exception))

            with mock.patch.dict(
                os.environ, {"PATH": bin_path, "CI": "1"}, clear=False
            ):
                with mock.patch.object(docker_harness, "_run", side_effect=raise_timeout):
                    with self.assertRaises(RuntimeError) as caught:
                        require_docker()
            self.assertIn("CI", str(caught.exception))
            self.assertIn("timed out", str(caught.exception))


class DiagnosticsSafetyTests(unittest.TestCase):
    def test_exec_in_failure_keeps_environment_secret_out_of_args_and_error(self) -> None:
        sentinel = "sentinel-exec-secret-8f3a2b"
        harness = object.__new__(DockerHarness)
        seen: dict[str, object] = {}

        def fake_run(command: object, **kwargs: object) -> object:
            seen["command"] = [str(part) for part in command]  # type: ignore[union-attr]
            seen["env"] = dict(kwargs["env"])  # type: ignore[arg-type]
            return subprocess.CompletedProcess(
                command, 1, "", f"failure echoed {sentinel}"
            )

        with mock.patch.object(docker_harness.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(RuntimeError) as caught:
                harness.exec_in(
                    "server",
                    ["python3", "-c", "print('fail')"],
                    env={"SECRET_ENV": sentinel},
                )
        arguments = seen["command"]
        assert isinstance(arguments, list)
        self.assertFalse(
            any(f"SECRET_ENV={sentinel}" in part for part in arguments),
            "docker arguments must not contain KEY=value secrets",
        )
        self.assertFalse(
            any(sentinel in part for part in arguments),
            "docker arguments must not contain environment secret values",
        )
        self.assertIn("SECRET_ENV", arguments)
        environment = seen["env"]
        assert isinstance(environment, dict)
        self.assertEqual(environment["SECRET_ENV"], sentinel)
        self.assertNotIn(sentinel, str(caught.exception))

    def test_exec_in_timeout_redacts_command_and_output_secret(self) -> None:
        sentinel = "sentinel-timeout-secret-5c1d"
        harness = object.__new__(DockerHarness)
        seen: dict[str, object] = {}

        def fake_run(command: object, **kwargs: object) -> object:
            seen["command"] = [str(part) for part in command]  # type: ignore[union-attr]
            raise subprocess.TimeoutExpired(
                seen["command"], 60, output=f"partial {sentinel}", stderr=f"err {sentinel}"
            )

        with mock.patch.object(docker_harness.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                harness.exec_in(
                    "server",
                    ["sleep", "999"],
                    timeout=60,
                    env={"SECRET_ENV": sentinel},
                )
        arguments = seen["command"]
        assert isinstance(arguments, list)
        self.assertFalse(any(sentinel in part for part in arguments))
        error = caught.exception
        self.assertEqual(error.timeout, 60)
        self.assertFalse(sentinel in " ".join(str(part) for part in error.cmd))
        self.assertFalse(sentinel in str(error.output))
        self.assertFalse(sentinel in str(error.stderr))
        self.assertFalse(sentinel in str(error))

    def test_run_check_failure_and_timeout_redact_secret_material(self) -> None:
        sentinel = "sentinel-run-secret-2d7e"
        with mock.patch.object(
            docker_harness.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                ["docker", "exec"], 2, f"out {sentinel}", f"err {sentinel}"
            ),
        ):
            with self.assertRaises(RuntimeError) as caught:
                docker_harness._run(
                    ["docker", "exec", "container"],
                    check=True,
                    secrets=[sentinel],
                )
        self.assertNotIn(sentinel, str(caught.exception))

        with mock.patch.object(
            docker_harness.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(
                ["docker", "exec"], 30, output=f"out {sentinel}", stderr=f"err {sentinel}"
            ),
        ):
            with self.assertRaises(subprocess.TimeoutExpired) as timed_out:
                docker_harness._run(
                    ["docker", "exec", sentinel],
                    timeout=30,
                    secrets=[sentinel],
                )
        error = timed_out.exception
        self.assertEqual(error.timeout, 30)
        self.assertNotIn(sentinel, " ".join(str(part) for part in error.cmd))
        self.assertNotIn(sentinel, str(error.output))
        self.assertNotIn(sentinel, str(error.stderr))
        self.assertNotIn(sentinel, str(error))

    def test_secret_assertion_failure_does_not_echo_value_or_output(self) -> None:
        sentinel = "sentinel-assertion-secret-9b4c"
        assert_secret_not_in_output(self, sentinel, "clean output")
        with self.assertRaises(AssertionError) as caught:
            assert_secret_not_in_output(
                self, sentinel, f"before {sentinel} after", "secrecy check"
            )
        message = str(caught.exception)
        self.assertNotIn(sentinel, message)
        self.assertNotIn("before", message)
        self.assertIn("secret material leaked", message)

    def test_failed_image_inspect_is_not_treated_as_absent(self) -> None:
        with mock.patch.object(
            docker_harness,
            "_run",
            return_value=subprocess.CompletedProcess(
                ["docker", "image", "inspect"], 1, "", "daemon unavailable"
            ),
        ):
            with self.assertRaises(RuntimeError) as caught:
                docker_harness._remove_owned_image("tag:test", "sha256:abc")
        self.assertIn("could not inspect", str(caught.exception))
        with mock.patch.object(
            docker_harness,
            "_run",
            return_value=subprocess.CompletedProcess(
                ["docker", "image", "inspect"], 1, "", "Error: No such image: tag:test"
            ),
        ):
            self.assertIsNone(docker_harness._image_id("tag:test"))


class PrebakedObjectStoreImageTests(_DockerCommandTestCase):
    def test_prebaked_object_store_image_reuses_cleans_up_and_has_expected_contents(self) -> None:
        require_docker()
        image = ServerImage(prebake_object_store=True)
        try:
            name = image.build()
            self.assertEqual(image.build(), name, "a built image must be reused")
            image_id = self._docker(
                "image", "inspect", "--format", "{{.Id}}", name
            ).stdout.strip()
            self.assertEqual(image.build(), name)
            self.assertEqual(
                self._docker(
                    "image", "inspect", "--format", "{{.Id}}", name
                ).stdout.strip(),
                image_id,
            )
            expected_packages = list(SERVER_PACKAGES) + [
                package for package in OBJECT_STORE_PACKAGES if package not in SERVER_PACKAGES
            ]
            script = (
                "set -eu; "
                "for package in " + " ".join(expected_packages) + "; do "
                "status=$(dpkg-query -W -f='${Status}' \"$package\" 2>/dev/null || true); "
                'if [ "$status" != "install ok installed" ]; then '
                'echo "$package: $status" >&2; exit 1; fi; done; '
                f"test -f {OBJECT_STORE_GARAGE_BINARY}; "
                f"test \"$(stat -c '%U:%G %a' {OBJECT_STORE_GARAGE_BINARY})\" = 'root:root 755'; "
                f"test \"$(sha256sum {OBJECT_STORE_GARAGE_BINARY} | cut -d' ' -f1)\" = "
                f"'{OBJECT_STORE_GARAGE_SHA256}'; "
                f"{OBJECT_STORE_GARAGE_BINARY} --version"
            )
            contents = self._docker("run", "--rm", name, "sh", "-c", script)
            self.assertIn(OBJECT_STORE_GARAGE_VERSION, contents.stdout)

            host_key_glob = (
                "set -eu; "
                "for path in /etc/ssh/ssh_host_*; do "
                "[ -e \"$path\" ] || continue; echo \"$path\"; exit 1; done"
            )
            image_keys = self._docker(
                "run", "--rm", name, "sh", "-c", host_key_glob, check=False
            )
            self.assertEqual(
                image_keys.returncode,
                0,
                "image layers must not contain SSH host keys: " + image_keys.stdout,
            )
            self.assertEqual(image_keys.stdout.strip(), "")

            fixture = ProvisionedImage(
                source=name,
                tag=f"{image.label}:fixture",
                label=f"{image.label}-fixture",
                setup=lambda _harness, _server: "provisioned",
            )
            try:
                fixture_name = fixture.build()
                self.assertEqual(
                    fixture.build(), fixture_name, "a built fixture image must be reused"
                )
                self.assertEqual(fixture.build_result, "provisioned")
                fixture_id = self._docker(
                    "image", "inspect", "--format", "{{.Id}}", fixture_name
                ).stdout.strip()
                self.assertEqual(fixture.build(), fixture_name)
                self.assertEqual(
                    self._docker(
                        "image", "inspect", "--format", "{{.Id}}", fixture_name
                    ).stdout.strip(),
                    fixture_id,
                )
                fixture_keys = self._docker(
                    "run",
                    "--rm",
                    "--entrypoint",
                    "sh",
                    fixture_name,
                    "-c",
                    host_key_glob,
                    check=False,
                )
                self.assertEqual(
                    fixture_keys.returncode,
                    0,
                    "fixture image layers must not contain SSH host keys: "
                    + fixture_keys.stdout,
                )
                self.assertEqual(fixture_keys.stdout.strip(), "")
            finally:
                fixture.close()
            self.assertNotEqual(
                self._docker("image", "inspect", fixture.name, check=False).returncode,
                0,
                "closing the fixture image must remove it",
            )

            host_keys: list[str] = []
            for _ in range(2):
                harness = DockerHarness(image=name)
                with harness:
                    server = harness.start_server()
                    key = harness.exec_in(
                        server, ["cat", "/etc/ssh/ssh_host_ed25519_key"]
                    ).stdout
                    self.assertTrue(
                        key.startswith("-----BEGIN " + "OPENSSH PRIVATE KEY-----"),
                        "a started container must generate a fresh SSH host key",
                    )
                    host_keys.append(key)
                self.assertEqual(harness.remaining_resources(), [])
            self.assertFalse(
                host_keys[0] == host_keys[1],
                "separate containers must generate distinct SSH host keys",
            )
        finally:
            image.close()
        self.assertNotEqual(
            self._docker("image", "inspect", name, check=False).returncode,
            0,
            "closing the image must remove it",
        )

    def test_prebaked_image_build_refuses_wrong_garage_checksum(self) -> None:
        require_docker()
        image = ServerImage(prebake_object_store=True)
        try:
            with mock.patch.object(
                docker_harness, "OBJECT_STORE_GARAGE_SHA256", "0" * 64
            ):
                with self.assertRaises(RuntimeError) as caught:
                    image.build()
            self.assertIn("checksum", str(caught.exception).lower())
            self.assertTrue(
                "garage checksum mismatch" in str(caught.exception).lower(),
                f"unexpected build failure: {caught.exception}",
            )
        finally:
            image.close()
        for kind, name in (
            ("image", image.name),
            ("container", f"{image.label}-build"),
        ):
            result = self._docker(kind, "inspect", name, check=False)
            self.assertNotEqual(
                result.returncode,
                0,
                f"a failed build must not leave {kind} {name} behind",
            )


class StandaloneVMBaselineTests(_DockerCommandTestCase):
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

    def test_node_firewall_replaces_the_rules_open_to_every_address(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            node = harness.start_server()
            for port in ("6443", "10250", "5001"):
                harness.exec_detached(
                    node, ["python3", "-m", "http.server", port, "--bind", "0.0.0.0"]
                )
                harness.wait_for_local_port(node, int(port))
            client = harness.start_client("client", address=harness.client_address)
            peer = harness.start_client("peer")

            def run():
                return harness.run_playbook(
                    "ansible/playbooks/site.yml",
                    groups={"k3s_cluster": [node, peer]},
                    extra_vars={"cluster_platform": "k3s"},
                    limit=node,
                    extra_env={"ANSIBLE_RUN_TAGS": "node-firewall"},
                )

            fresh = run()
            self.assertEqual(fresh.returncode, 0, fresh.diagnostics())

            # The rules that k3s-ansible's prereq role adds when manage_firewall is on.
            for rule in (
                "6443/tcp",
                "5001/tcp",
                "8472/udp",
                "10250/tcp",
                "51820/udp",
                "51821/udp",
            ):
                harness.exec_in(node, ["ufw", "allow", rule])
            for source in ("10.42.0.0/16", "10.43.0.0/16"):
                harness.exec_in(node, ["ufw", "allow", "from", source])
            harness.exec_in(node, ["ufw", "allow", "22/tcp"])
            self.assertTrue(
                harness.tcp_connect(client, harness.server_address, 10250),
                "the wide rule must admit the client before it is removed",
            )

            refused = run()
            self.assertNotEqual(
                refused.returncode, 0, "an unknown open rule must stop the run"
            )
            self.assertIn("Open to every address: 22/tcp", refused.diagnostics())
            harness.exec_in(node, ["ufw", "delete", "allow", "22/tcp"])

            second = run()
            self.assertEqual(second.returncode, 0, second.diagnostics())
            self.assertEqual(second.changed, 0, second.diagnostics())

            for source, port, admitted in (
                (client, 22, True),
                (client, 6443, True),
                (client, 10250, False),
                (client, 5001, False),
                (peer, 6443, True),
                (peer, 10250, True),
                (peer, 5001, False),
            ):
                with self.subTest(source=source, port=port):
                    self.assertEqual(
                        harness.tcp_connect(source, harness.server_address, port),
                        admitted,
                    )
            status = harness.exec_in(node, ["ufw", "status"]).stdout
            vxlan = [line.split() for line in status.splitlines() if "8472" in line]
            peer_address = harness._container_addresses[peer]
            self.assertEqual(
                sorted(line[-1] for line in vxlan),
                sorted([harness.server_address, peer_address]),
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

    def test_server_leaves_the_host_console_alone(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            prompts = harness.exec_in(
                server, ["sh", "-c", "ps -e -o comm= | grep getty"], check=False
            )
            self.assertEqual(prompts.stdout, "")
            status = harness.exec_in(server, ["systemctl", "show", "-p", "ShowStatus"])
            self.assertEqual(status.stdout.strip(), "ShowStatus=no")
        self.assertEqual(harness.remaining_resources(), [])

    def test_backup_share_is_refused_when_an_nfs_daemon_is_not_running(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            server = harness.start_server()
            harness.exec_in(server, ["systemctl", "mask", "nfsdcld.service"])
            with self.assertRaisesRegex(RuntimeError, "nfsdcld.service is not running"):
                harness.start_nfs_share(server)
        self.assertEqual(harness.remaining_resources(), [])

    def test_cleanup_leaves_preexisting_same_name_resources_untouched(self) -> None:
        suffix = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        net_label = f"pre-net-{suffix}"
        vol_label = f"pre-vol-{suffix}"
        container_label = f"pre-ctr-{suffix}"
        image_label = f"pre-img-{suffix}"
        base_label = f"pre-base-{suffix}"

        # Network name collision: enter refuses and cleanup leaves it.
        network = f"{net_label}-net"
        self._docker("network", "create", "--label", "preowned=yes", network)
        try:
            harness = DockerHarness(label=net_label, image=self.image.name)
            with self.assertRaises(RuntimeError):
                harness.__enter__()
            labels = self._docker(
                "network", "inspect", "--format", "{{json .Labels}}", network
            ).stdout
            self.assertIn("preowned", labels)
            self.assertEqual(harness.remaining_resources(), [])
        finally:
            self._docker("network", "rm", network, check=False)

        # Volume name collision: start_server refuses and cleanup leaves it.
        volume = f"{vol_label}-srv"
        self._docker("volume", "create", "--label", "preowned=yes", volume)
        try:
            harness = DockerHarness(label=vol_label, image=self.image.name)
            with harness:
                with self.assertRaises(RuntimeError):
                    harness.start_server()
            labels = self._docker(
                "volume", "inspect", "--format", "{{json .Labels}}", volume
            ).stdout
            self.assertIn("preowned", labels)
            self.assertEqual(harness.remaining_resources(), [])
        finally:
            self._docker("volume", "rm", volume, check=False)

        # Container name collision: start_server refuses and cleanup leaves it.
        container = f"{container_label}-server"
        self._docker(
            "run",
            "-d",
            "--name",
            container,
            "--label",
            "preowned=yes",
            "--entrypoint",
            "sleep",
            self.image.name,
            "infinity",
        )
        try:
            harness = DockerHarness(label=container_label, image=self.image.name)
            with harness:
                with self.assertRaises(RuntimeError):
                    harness.start_server()
            labels = self._docker(
                "container", "inspect", "--format", "{{json .Config.Labels}}", container
            ).stdout
            self.assertIn("preowned", labels)
            self.assertEqual(harness.remaining_resources(), [])
        finally:
            self._docker("rm", "-f", container, check=False)

        # Existing image tag: ServerImage never overwrites or removes it.
        tag = f"{image_label}:server"
        original_id = self._docker(
            "image", "inspect", "--format", "{{.Id}}", self.image.name
        ).stdout.strip()
        self._docker("tag", self.image.name, tag)
        try:
            image = ServerImage(label=image_label)
            with self.assertRaises(RuntimeError):
                image.build()
            image.close()
            self.assertEqual(
                self._docker(
                    "image", "inspect", "--format", "{{.Id}}", tag
                ).stdout.strip(),
                original_id,
            )
        finally:
            self._docker("image", "rm", tag, check=False)

        # Existing fixture tag: ProvisionedImage also refuses to overwrite it.
        fixture_tag = f"{image_label}:fixture"
        self._docker("tag", self.image.name, fixture_tag)
        try:
            fixture = ProvisionedImage(
                source=self.image.name,
                tag=fixture_tag,
                label=f"{image_label}-fixture",
            )
            with self.assertRaises(RuntimeError):
                fixture.build()
            fixture.close()
            self.assertEqual(
                self._docker(
                    "image", "inspect", "--format", "{{.Id}}", fixture_tag
                ).stdout.strip(),
                original_id,
            )
        finally:
            self._docker("image", "rm", fixture_tag, check=False)

        # A pre-existing base image is not removed when the derived image closes.
        base = ServerImage(
            label=f"{base_label}-image", base_image=self.image.name
        )
        try:
            base.build()
            self.assertEqual(
                self._docker(
                    "image", "inspect", "--format", "{{.Id}}", self.image.name
                ).stdout.strip(),
                original_id,
            )
        finally:
            base.close()
        self.assertTrue(
            self._docker("image", "inspect", self.image.name, check=False).returncode
            == 0
        )

    def test_loop_attachment_timeout_still_detaches_and_removes_own_device(self) -> None:
        harness = DockerHarness(image=self.image.name)
        with harness:
            real_run = docker_harness._run

            def timed_out_losetup(command: object, **kwargs: object) -> object:
                rendered = [str(part) for part in command]  # type: ignore[union-attr]
                if "losetup" in rendered and "--find" in rendered:
                    actual = real_run(command, **kwargs)  # type: ignore[arg-type]
                    if actual.returncode == 0:  # type: ignore[union-attr]
                        raise subprocess.TimeoutExpired(rendered, kwargs.get("timeout", 60))
                    return actual
                return real_run(command, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(
                docker_harness, "_run", side_effect=timed_out_losetup
            ):
                with self.assertRaises(RuntimeError) as caught:
                    harness.attach_loop_disk(size_bytes=1024 * 1024, name="timed-out")
            self.assertIn("timed out", str(caught.exception))
            path = harness.work_dir / "timed-out.img"
            self.assertFalse(path.exists())
            loops = docker_harness._parse_loops(docker_harness._list_loops())
            self.assertNotIn(str(path), loops.values())
        self.assertEqual(harness.remaining_resources(), [])

    def test_two_harnesses_use_separate_networks(self) -> None:
        with DockerHarness(image=self.image.name) as first:
            with DockerHarness(image=self.image.name) as second:
                self.assertNotEqual(first.subnet, second.subnet)
        self.assertEqual(first.remaining_resources() + second.remaining_resources(), [])

    def test_concurrent_processes_allocate_distinct_harness_resources_and_clean_up(
        self,
    ) -> None:
        script = """\
import json
import pathlib
import sys
import time

sys.path.insert(0, sys.argv[1])
from docker_harness import DockerHarness

image, coord_text, name, count = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
coord = pathlib.Path(coord_text)
harness = DockerHarness(image=image)
with harness:
    (coord / f"{name}.ready").write_text(
        json.dumps({"subnet": harness.subnet, "work_dir": str(harness.work_dir)}),
        encoding="utf-8",
    )
    deadline = time.monotonic() + 60
    while not (coord / "go").exists():
        if time.monotonic() > deadline:
            raise SystemExit("timed out waiting for the allocation barrier")
        time.sleep(0.02)
    disk = harness.attach_loop_disk(size_bytes=1024 * 1024, name="shared-disk")
    info = {
        "subnet": harness.subnet,
        "loop": disk.device,
        "work_dir": str(harness.work_dir),
    }
    (coord / f"{name}.allocated").write_text(json.dumps(info), encoding="utf-8")
    deadline = time.monotonic() + 60
    while len(list(coord.glob("*.allocated"))) < count:
        if time.monotonic() > deadline:
            raise SystemExit("timed out waiting for the other harness allocations")
        time.sleep(0.02)
print(json.dumps({"info": info, "remaining": harness.remaining_resources()}))
"""
        tests_dir = str(Path(__file__).resolve().parent)
        names = ("first", "second", "third", "fourth")
        with tempfile.TemporaryDirectory() as coord_text:
            coord = Path(coord_text)
            processes = [
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        script,
                        tests_dir,
                        self.image.name,
                        coord_text,
                        name,
                        str(len(names)),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for name in names
            ]
            try:
                deadline = time.monotonic() + 90
                while len(list(coord.glob("*.ready"))) < len(names):
                    for process, name in zip(processes, names):
                        if process.poll() is not None:
                            stdout, stderr = process.communicate()
                            self.fail(
                                f"{name} harness process exited before the "
                                f"allocation barrier:\n{stdout}\n{stderr}"
                            )
                    if time.monotonic() > deadline:
                        self.fail(
                            "timed out waiting for harness processes to reach "
                            "the allocation barrier"
                        )
                    time.sleep(0.05)
                (coord / "go").write_text("go", encoding="utf-8")
                outputs: list[dict[str, object]] = []
                for process in processes:
                    stdout, stderr = process.communicate(timeout=180)
                    self.assertEqual(
                        process.returncode,
                        0,
                        f"harness process failed:\n{stdout}\n{stderr}",
                    )
                    outputs.append(json.loads(stdout.strip().splitlines()[-1]))
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                    for stream in (process.stdout, process.stderr):
                        if stream is not None:
                            stream.close()
        infos = [output["info"] for output in outputs]
        self.assertEqual(len({info["subnet"] for info in infos}), len(names))
        self.assertEqual(len({info["loop"] for info in infos}), len(names))
        self.assertEqual(len({info["work_dir"] for info in infos}), len(names))
        loops = docker_harness._parse_loops(docker_harness._list_loops())
        for output in outputs:
            self.assertEqual(output["remaining"], [])
            info = output["info"]
            self.assertNotIn(info["loop"], loops)
            self.assertFalse(Path(info["work_dir"]).exists())


if __name__ == "__main__":
    unittest.main()
