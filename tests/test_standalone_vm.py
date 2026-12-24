from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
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
    ServerImage,
    require_docker,
)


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


class PrebakedObjectStoreImageTests(unittest.TestCase):
    def test_prebaked_object_store_image_reuses_cleans_up_and_has_expected_contents(self) -> None:
        require_docker()

        def docker(*args: object, check: bool = True) -> subprocess.CompletedProcess[str]:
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

        image = ServerImage(prebake_object_store=True)
        try:
            name = image.build()
            self.assertEqual(image.build(), name, "a built image must be reused")
            image_id = docker("image", "inspect", "--format", "{{.Id}}", name).stdout.strip()
            self.assertEqual(image.build(), name)
            self.assertEqual(
                docker("image", "inspect", "--format", "{{.Id}}", name).stdout.strip(),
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
            contents = docker("run", "--rm", name, "sh", "-c", script)
            self.assertIn(OBJECT_STORE_GARAGE_VERSION, contents.stdout)
        finally:
            image.close()
        self.assertNotEqual(
            docker("image", "inspect", name, check=False).returncode,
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
            result = subprocess.run(
                ["docker", kind, "inspect", name],
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
            self.assertNotEqual(
                result.returncode,
                0,
                f"a failed build must not leave {kind} {name} behind",
            )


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

    def test_cleanup_leaves_preexisting_same_name_resources_untouched(self) -> None:
        def docker(*args: object, check: bool = True) -> subprocess.CompletedProcess[str]:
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

        suffix = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        net_label = f"pre-net-{suffix}"
        vol_label = f"pre-vol-{suffix}"
        container_label = f"pre-ctr-{suffix}"
        image_label = f"pre-img-{suffix}"
        base_label = f"pre-base-{suffix}"

        # Network name collision: enter refuses and cleanup leaves it.
        network = f"{net_label}-net"
        docker("network", "create", "--label", "preowned=yes", network)
        try:
            harness = DockerHarness(label=net_label, image=self.image.name)
            with self.assertRaises(RuntimeError):
                harness.__enter__()
            labels = docker(
                "network", "inspect", "--format", "{{json .Labels}}", network
            ).stdout
            self.assertIn("preowned", labels)
            self.assertEqual(harness.remaining_resources(), [])
        finally:
            docker("network", "rm", network, check=False)

        # Volume name collision: start_server refuses and cleanup leaves it.
        volume = f"{vol_label}-srv"
        docker("volume", "create", "--label", "preowned=yes", volume)
        try:
            harness = DockerHarness(label=vol_label, image=self.image.name)
            with harness:
                with self.assertRaises(RuntimeError):
                    harness.start_server()
            labels = docker(
                "volume", "inspect", "--format", "{{json .Labels}}", volume
            ).stdout
            self.assertIn("preowned", labels)
            self.assertEqual(harness.remaining_resources(), [])
        finally:
            docker("volume", "rm", volume, check=False)

        # Container name collision: start_server refuses and cleanup leaves it.
        container = f"{container_label}-server"
        docker(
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
            labels = docker(
                "container", "inspect", "--format", "{{json .Config.Labels}}", container
            ).stdout
            self.assertIn("preowned", labels)
            self.assertEqual(harness.remaining_resources(), [])
        finally:
            docker("rm", "-f", container, check=False)

        # Existing image tag: ServerImage never overwrites or removes it.
        tag = f"{image_label}:server"
        original_id = docker(
            "image", "inspect", "--format", "{{.Id}}", self.image.name
        ).stdout.strip()
        docker("tag", self.image.name, tag)
        try:
            image = ServerImage(label=image_label)
            with self.assertRaises(RuntimeError):
                image.build()
            image.close()
            self.assertEqual(
                docker("image", "inspect", "--format", "{{.Id}}", tag).stdout.strip(),
                original_id,
            )
        finally:
            docker("image", "rm", tag, check=False)

        # A pre-existing base image is not removed when the derived image closes.
        base = ServerImage(
            label=f"{base_label}-image", base_image=self.image.name
        )
        try:
            base.build()
            self.assertEqual(
                docker("image", "inspect", "--format", "{{.Id}}", self.image.name)
                .stdout.strip(),
                original_id,
            )
        finally:
            base.close()
        self.assertTrue(docker("image", "inspect", self.image.name, check=False).returncode == 0)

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

    def test_two_processes_allocate_distinct_harness_resources_and_clean_up(self) -> None:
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
    disk = harness.attach_loop_disk(size_bytes=1024 * 1024, name="shared-disk")
    info = {
        "subnet": harness.subnet,
        "loop": disk.device,
        "work_dir": str(harness.work_dir),
    }
    (coord / f"{name}.ready").write_text(json.dumps(info), encoding="utf-8")
    deadline = time.monotonic() + 30
    while len(list(coord.glob("*.ready"))) < count:
        if time.monotonic() > deadline:
            raise SystemExit("timed out waiting for the other harness process")
        time.sleep(0.05)
print(json.dumps({"info": info, "remaining": harness.remaining_resources()}))
"""
        tests_dir = str(Path(__file__).resolve().parent)
        with tempfile.TemporaryDirectory() as coord_text:
            names = ("first", "second")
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
            outputs: list[dict[str, object]] = []
            for process in processes:
                stdout, stderr = process.communicate(timeout=120)
                self.assertEqual(
                    process.returncode,
                    0,
                    f"harness process failed:\n{stdout}\n{stderr}",
                )
                outputs.append(json.loads(stdout.strip().splitlines()[-1]))
        infos = [output["info"] for output in outputs]
        self.assertEqual(len({info["subnet"] for info in infos}), 2)
        self.assertEqual(len({info["loop"] for info in infos}), 2)
        self.assertEqual(len({info["work_dir"] for info in infos}), 2)
        loops = docker_harness._parse_loops(docker_harness._list_loops())
        for output in outputs:
            self.assertEqual(output["remaining"], [])
            info = output["info"]
            self.assertNotIn(info["loop"], loops)
            self.assertFalse(Path(info["work_dir"]).exists())


if __name__ == "__main__":
    unittest.main()
