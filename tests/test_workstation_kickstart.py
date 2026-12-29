from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
import urllib.request
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import keep_ansible_collections  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/workstation-kickstart.yml"
GROUP_VARS = ROOT / "ansible/group_vars/workstation.yml"
VAULT_EXAMPLE = ROOT / "ansible/vault.yml.example"
WORKFLOW = ROOT / ".github/workflows/validate.yml"
VALIDATION_DOC = ROOT / "docs/validation/README.md"
SYNTAX_CHECK_COMMAND = (
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/workstation-kickstart.yml"
)
PYKICKSTART_PIN = "pykickstart==3.78"
PLACEHOLDER_DISK_ID = "replace-with-workstation-disk-id"
TEST_DISK_ID = "test-only-workstation-disk"
TEST_PUBLIC_KEY = (
    "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAITestOnlyKeyMaterial000000000000000000000000"
)
TEST_VAULT_SENTINEL = "test-vault-sentinel-not-in-kickstart"
TEST_VAULT_SENTINEL_TWO = "test-workstation-sunshine-sentinel"


def find_tool(name: str, message: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    sibling = Path(sys.executable).with_name(name)
    if sibling.is_file():
        return str(sibling)
    raise AssertionError(message)


def free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class WorkstationKickstartTests(unittest.TestCase):
    """Render and serve the Workstation Kickstart file."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.group_vars = yaml.safe_load(GROUP_VARS.read_text(encoding="utf-8"))
        cls.release = cls.group_vars["workstation_fedora_release"]
        cls.ansible_playbook = find_tool(
            "ansible-playbook",
            "ansible-playbook is required to run the workstation Kickstart tests",
        )
        cls.ksvalidator = find_tool(
            "ksvalidator",
            "ksvalidator is required to run the workstation Kickstart tests",
        )

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.home = self.work / "home"
        self.home.mkdir()
        self.key_path = self.work / "id_test.pub"
        self.key_path.write_text(TEST_PUBLIC_KEY + "\n", encoding="utf-8")

    def environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        for name in (
            "ANSIBLE_VAULT_PASSWORD_FILE",
            "ANSIBLE_CONFIG",
            "ANSIBLE_INVENTORY",
        ):
            environment.pop(name, None)
        keep_ansible_collections(environment)
        environment.update(
            {
                "HOME": str(self.home),
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_RETRY_FILES_ENABLED": "0",
                "ANSIBLE_LOCAL_TEMP": str(self.work / "ansible-local"),
                "ANSIBLE_REMOTE_TEMP": str(self.work / "ansible-remote"),
            }
        )
        return environment

    def render_arguments(
        self,
        *,
        disk_id: str | None = TEST_DISK_ID,
        key_path: Path | None = None,
        output_dir: Path | None = None,
        output_file: Path | None = None,
        tags: tuple[str, ...] = ("--tags", "render"),
        extra: dict[str, str] | None = None,
    ) -> tuple[list[str], Path, Path]:
        output_dir = self.work / "kickstart" if output_dir is None else output_dir
        output_file = (
            output_dir / "workstation01.ks" if output_file is None else output_file
        )
        values: dict[str, object] = {
            "workstation_ssh_public_key_path": str(
                self.key_path if key_path is None else key_path
            ),
            "workstation_kickstart_directory": str(output_dir),
            "workstation_kickstart_file": str(output_file),
        }
        if disk_id is not None:
            values["vault_workstation_disk_id"] = disk_id
        values.update(extra or {})
        command = [
            self.ansible_playbook,
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            json.dumps(values),
            *tags,
            str(PLAYBOOK),
        ]
        return command, output_dir, output_file

    def run_playbook(
        self, command: list[str]
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command,
            cwd=self.work,
            env=self.environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )

    def test_group_variables_hold_the_workstation_inputs(self) -> None:
        self.assertEqual(self.group_vars["workstation_fedora_release"], 45)
        self.assertEqual(self.group_vars["workstation_address"], "192.168.0.19")
        self.assertEqual(self.group_vars["workstation_prefix"], 24)
        self.assertEqual(self.group_vars["workstation_netmask"], "255.255.255.0")
        self.assertEqual(self.group_vars["workstation_gateway"], "192.168.0.1")
        self.assertEqual(self.group_vars["workstation_nameserver"], "192.168.0.1")
        self.assertEqual(self.group_vars["workstation_hostname"], "workstation01")
        self.assertEqual(self.group_vars["workstation_admin_user"], "justin")
        self.assertEqual(self.group_vars["workstation_ssh_user"], "justin")
        self.assertEqual(
            self.group_vars["workstation_kickstart_server_address"], "192.168.0.100"
        )
        self.assertEqual(self.group_vars["workstation_kickstart_server_port"], 8080)
        self.assertEqual(
            self.group_vars["workstation_kickstart_directory"],
            "{{ lookup('env', 'HOME') }}/.cache/workstation-kickstart",
        )
        self.assertEqual(
            self.group_vars["workstation_kickstart_file"],
            "{{ workstation_kickstart_directory }}/{{ workstation_hostname }}.ks",
        )
        self.assertEqual(
            self.group_vars["workstation_ssh_public_key_path"],
            "{{ lookup('env', 'HOME') }}/.ssh/id_ed25519.pub",
        )
        vault_example = VAULT_EXAMPLE.read_text(encoding="utf-8")
        self.assertIn(
            f'vault_workstation_disk_id: "{PLACEHOLDER_DISK_ID}"', vault_example
        )

    def test_render_passes_ksvalidator_with_one_disk_and_no_secrets(self) -> None:
        command, output_dir, output_file = self.render_arguments(
            extra={
                "vault_postgresql_ca_key": TEST_VAULT_SENTINEL,
                "vault_workstation_sunshine_password": TEST_VAULT_SENTINEL_TWO,
            }
        )
        result = self.run_playbook(command)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertTrue(output_file.is_file(), output)
        self.assertTrue(output_dir.is_dir(), output)
        self.assertEqual(stat.S_IMODE(output_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(output_file.stat().st_mode), 0o600)

        validated = subprocess.run(
            [self.ksvalidator, "-v", f"F{self.release}", str(output_file)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        self.assertEqual(
            validated.returncode, 0, validated.stdout + validated.stderr
        )

        text = output_file.read_text(encoding="utf-8")
        self.assertIn("\ntext\n", "\n" + text)
        self.assertIn("lang en_US.UTF-8\n", text)
        self.assertIn("keyboard us\n", text)
        self.assertIn("timezone UTC --utc\n", text)
        self.assertIn(
            'url --mirrorlist="https://mirrors.fedoraproject.org/mirrorlist'
            f'?repo=fedora-{self.release}&arch=x86_64"\n',
            text,
        )
        self.assertIn(
            'repo --name=updates --mirrorlist="https://mirrors.fedoraproject.org/mirrorlist'
            f'?repo=updates-released-f{self.release}&arch=x86_64"\n',
            text,
        )
        self.assertIn(
            "network --bootproto=static --device=link "
            "--ip=192.168.0.19 --netmask=255.255.255.0 "
            "--gateway=192.168.0.1 --nameserver=192.168.0.1 "
            "--hostname=workstation01 --onboot=yes --activate\n",
            text,
        )

        disk_path = f"/dev/disk/by-id/{TEST_DISK_ID}"
        self.assertEqual(set(re.findall(r"/dev/[A-Za-z0-9/_.-]+", text)), {disk_path})
        self.assertIn(f"ignoredisk --only-use={disk_path}\n", text)
        self.assertIn(
            f"clearpart --all --initlabel --drives={disk_path}\n", text
        )
        self.assertEqual(text.count(disk_path), 2)
        self.assertIn("autopart --type=btrfs\n", text)
        self.assertNotIn("--encrypted", text)
        self.assertIn("rootpw --lock\n", text)
        self.assertIn("user --name=justin --groups=wheel --lock\n", text)
        self.assertIn(f'sshkey --username=justin "{TEST_PUBLIC_KEY}"\n', text)
        self.assertIn("%post\n", text)
        self.assertIn("mkdir -p /etc/sudoers.d\n", text)
        self.assertIn("cat > /etc/sudoers.d/justin <<'EOF'\n", text)
        self.assertIn("justin ALL=(ALL) NOPASSWD: ALL\n", text)
        self.assertIn("chmod 0440 /etc/sudoers.d/justin\n", text)
        self.assertIn("firewall --enabled --service=ssh\n", text)
        self.assertIn("services --enabled=sshd\n", text)
        self.assertIn("selinux --enforcing\n", text)
        self.assertIn("firstboot --disable\n", text)
        self.assertIn("reboot --eject\n", text)
        packages = text.split("%packages\n", 1)[1].split("%end", 1)[0]
        self.assertEqual(
            [line.strip() for line in packages.splitlines() if line.strip()],
            ["@core", "openssh-server", "python3", "python3-libdnf5", "ethtool"],
        )
        self.assertNotIn("--password", text)
        self.assertNotIn("--plaintext", text)
        self.assertNotIn(TEST_VAULT_SENTINEL, text)
        self.assertNotIn(TEST_VAULT_SENTINEL_TWO, text)
        self.assertNotIn("vault_", text)
        self.assertNotIn(TEST_VAULT_SENTINEL, output)
        self.assertNotIn(TEST_VAULT_SENTINEL_TWO, output)
        self.assertNotIn(TEST_DISK_ID, output)

    def test_refuses_invalid_inputs_without_writing_anything(self) -> None:
        private_key_like = (
            "-----BEGIN " + "OPENSSH PRIVATE KEY-----\ntest-key-content\n"
            "-----END " + "OPENSSH PRIVATE KEY-----\n"
        )
        cases: list[tuple[str, str | None]] = [
            ("missing disk id", None),
            ("empty disk id", ""),
            ("disk id with slash", "test-disk/with-slash"),
            ("placeholder disk id", PLACEHOLDER_DISK_ID),
        ]
        for label, disk_id in cases:
            with self.subTest(case=label):
                work = self.work / f"case-{re.sub(r'[^a-z]+', '-', label)}"
                work.mkdir()
                output_dir = work / "kickstart"
                output_file = output_dir / "workstation01.ks"
                command, _, _ = self.render_arguments(
                    disk_id=disk_id,
                    output_dir=output_dir,
                    output_file=output_file,
                    extra={
                        "vault_postgresql_ca_key": TEST_VAULT_SENTINEL,
                    },
                )
                result = self.run_playbook(command)
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertFalse(output_file.exists())
                self.assertFalse(output_dir.exists())
                self.assertNotIn(TEST_VAULT_SENTINEL, output)
                if label in ("missing disk id", "empty disk id"):
                    self.assertIn("vault_workstation_disk_id", output)
                if label == "disk id with slash":
                    self.assertNotIn("test-disk/with-slash", output)

        key_cases: list[tuple[str, Path | None, str | None]] = [
            ("missing key file", self.work / "missing.pub", None),
            ("garbage key file", None, "not-a-public-key\n"),
            ("private key file", None, private_key_like),
        ]
        for label, key_path, key_content in key_cases:
            with self.subTest(case=label):
                work = self.work / f"case-{re.sub(r'[^a-z]+', '-', label)}"
                work.mkdir()
                if key_path is None:
                    key_path = work / "id_test.pub"
                    assert key_content is not None
                    key_path.write_text(key_content, encoding="utf-8")
                output_dir = work / "kickstart"
                output_file = output_dir / "workstation01.ks"
                command, _, _ = self.render_arguments(
                    key_path=key_path,
                    output_dir=output_dir,
                    output_file=output_file,
                    extra={"vault_postgresql_ca_key": TEST_VAULT_SENTINEL},
                )
                result = self.run_playbook(command)
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertFalse(output_file.exists())
                self.assertFalse(output_dir.exists())
                if key_content is not None:
                    self.assertNotIn(key_content.strip(), output)
                self.assertNotIn(TEST_VAULT_SENTINEL, output)

    def test_refuses_to_write_inside_the_repository(self) -> None:
        output_dir = ROOT / "tests" / "workstation-kickstart-inside-repository"
        output_file = output_dir / "workstation01.ks"
        self.addCleanup(shutil.rmtree, output_dir, True)
        command, _, _ = self.render_arguments(
            output_dir=output_dir,
            output_file=output_file,
        )
        result = self.run_playbook(command)
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("refusing to write", output)
        self.assertFalse(output_file.exists())
        self.assertFalse(output_dir.exists())

    def start_serving_playbook(
        self, output_dir: Path, output_file: Path, port: int
    ) -> tuple[subprocess.Popen[bytes], int]:
        values = {
            "vault_workstation_disk_id": TEST_DISK_ID,
            "workstation_ssh_public_key_path": str(self.key_path),
            "workstation_kickstart_directory": str(output_dir),
            "workstation_kickstart_file": str(output_file),
            "workstation_kickstart_server_address": "127.0.0.1",
            "workstation_kickstart_server_port": port,
            "vault_postgresql_ca_key": TEST_VAULT_SENTINEL,
        }
        command = [
            self.ansible_playbook,
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            json.dumps(values),
            str(PLAYBOOK),
        ]
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))

        def make_controlling_terminal() -> None:
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        process = subprocess.Popen(
            command,
            cwd=self.work,
            env=self.environment(),
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
            preexec_fn=make_controlling_terminal,
        )
        os.close(slave)
        return process, master

    def read_until(
        self,
        process: subprocess.Popen[bytes],
        master: int,
        needle: bytes,
        timeout: float = 120,
    ) -> tuple[bytes, bool]:
        output = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select([master], [], [], min(0.5, remaining))
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output.extend(chunk)
                if needle in output:
                    return bytes(output), True
            elif process.poll() is not None:
                break
        while True:
            ready, _, _ = select.select([master], [], [], 0)
            if not ready:
                break
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
        return bytes(output), needle in output

    def assert_port_closed(self, port: int) -> None:
        with self.assertRaises(OSError):
            connection = socket.create_connection(("127.0.0.1", port), timeout=1)
            connection.close()

    def start_serving_until_prompt(
        self, output_dir: Path, output_file: Path
    ) -> tuple[subprocess.Popen[bytes], int, int, bytes]:
        last_output = b""
        for _ in range(3):
            port = free_tcp_port()
            process, master = self.start_serving_playbook(
                output_dir, output_file, port
            )
            output, found = self.read_until(
                process, master, b"Press Enter to stop serving"
            )
            if found:
                return process, master, port, output
            last_output = output
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            os.close(master)
        self.fail(
            "the full playbook did not reach the serving prompt:\n"
            + last_output.decode("utf-8", "replace")
        )

    def test_full_playbook_serves_fetches_and_cleans_up(self) -> None:
        output_dir = self.work / "served"
        output_file = output_dir / "workstation01.ks"
        process, master, port, output = self.start_serving_until_prompt(
            output_dir, output_file
        )
        url = f"http://127.0.0.1:{port}/workstation01.ks"
        try:
            self.assertIn(url.encode(), output)
            self.assertTrue(output_file.is_file())
            with urllib.request.urlopen(url, timeout=10) as response:
                fetched = response.read().decode("utf-8")
            self.assertEqual(fetched, output_file.read_text(encoding="utf-8"))
            self.assertNotIn(TEST_VAULT_SENTINEL, fetched)
            os.write(master, b"\n")
            returncode = process.wait(timeout=60)
            self.assertEqual(
                returncode, 0, output.decode("utf-8", "replace")
            )
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            os.close(master)
        self.assertFalse(output_file.exists())
        self.assertFalse(output_dir.exists())
        self.assert_port_closed(port)

    def test_interrupting_the_playbook_stops_the_server_and_cleans_up(self) -> None:
        output_dir = self.work / "served"
        output_file = output_dir / "workstation01.ks"
        process, master, port, output = self.start_serving_until_prompt(
            output_dir, output_file
        )
        url = f"http://127.0.0.1:{port}/workstation01.ks"
        try:
            self.assertIn(url.encode(), output)
            self.assertTrue(output_file.is_file())
            # A terminal Ctrl-C is SIGINT; the pause task asks whether to
            # continue or abort the interrupted play.
            time.sleep(0.3)
            os.write(master, b"\x03")
            interrupted, interrupted_prompt = self.read_until(
                process, master, b"Press 'C' to continue"
            )
            self.assertTrue(
                interrupted_prompt,
                "the pause task did not handle the interrupt:\n"
                + interrupted.decode("utf-8", "replace"),
            )
            time.sleep(0.3)
            os.write(master, b"a")
            returncode = process.wait(timeout=60)
            self.assertNotEqual(returncode, 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            os.close(master)
        self.assertFalse(output_file.exists())
        self.assertFalse(output_dir.exists())
        self.assert_port_closed(port)

    def test_syntax_check_is_in_the_validate_job_and_docs(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        validate_start = workflow.index("  validate:\n")
        database_start = workflow.index("  database:\n")
        validate_job = workflow[validate_start:database_start]
        self.assertIn(SYNTAX_CHECK_COMMAND, validate_job)
        self.assertIn(PYKICKSTART_PIN, validate_job)
        doc_lines = [
            line.strip()
            for line in VALIDATION_DOC.read_text(encoding="utf-8").splitlines()
        ]
        self.assertIn(SYNTAX_CHECK_COMMAND, doc_lines)
        self.assertTrue(
            any(
                line.startswith("python3 -m pip install") and PYKICKSTART_PIN in line
                for line in doc_lines
            ),
            "docs/validation/README.md must install pykickstart==3.78",
        )


if __name__ == "__main__":
    unittest.main()
