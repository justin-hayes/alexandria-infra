from __future__ import annotations

import copy
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import (  # noqa: E402
    assert_secret_not_in_output,
    keep_ansible_collections,
)


ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / "ansible/playbooks"
WAKE = PLAYBOOKS / "workstation-wake.yml"
CONFIG = PLAYBOOKS / "workstation.yml"
CHECK = PLAYBOOKS / "workstation-check.yml"
KICKSTART = PLAYBOOKS / "workstation-kickstart.yml"
GROUP_VARS = ROOT / "ansible/group_vars/workstation.yml"
ALL_VARS = ROOT / "ansible/group_vars/all/vars.yml"
INVENTORY = ROOT / "ansible/inventory.yml"
VAULT_EXAMPLE = ROOT / "ansible/vault.yml.example"
SITE = PLAYBOOKS / "site.yml"
WORKFLOW = ROOT / ".github/workflows/validate.yml"
VALIDATION_DOC = ROOT / "docs/validation/README.md"

SYNTAX_CHECK_COMMANDS = (
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/workstation-wake.yml",
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/workstation.yml",
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/workstation-check.yml",
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/workstation-update.yml",
)
TEST_MAC = "02:00:00:00:00:01"
GATE_LINE_PATTERN = re.compile(
    r'"msg": "((?:ssh|ports|wake-armed|nvidia): (?:PASS|FAIL \([^"]*\)))"'
)
NVIDIA_LSMOD_OK = "Module Size Used by\nnvidia 12345 0\n"
NVIDIA_MODINFO_OK = (
    "filename: /lib/modules/6.17.0-test/nvidia.ko\nversion: 580.1\n"
)
NVIDIA_SMI_OK = "NVIDIA GeForce RTX 3080\n"
NVIDIA_SERVICES_OK = "enabled\nenabled\n"
WORKSTATION_STUB = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

program = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["WORKSTATION_STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps([program, *args]) + "\\n")

if program == "grubby":
    if args == ["--default-kernel"]:
        sys.stdout.write(
            os.environ.get("STUB_DEFAULT_KERNEL", "/boot/vmlinuz-testkernel-1")
            + "\\n"
        )
        raise SystemExit(0)
elif program == "rpm":
    if args[:1] == ["-q"]:
        sys.stdout.write(os.environ.get("STUB_AKMOD_VERSION", "580.1"))
        raise SystemExit(0)
elif program == "modinfo":
    version = os.environ.get("STUB_MODINFO_VERSION", "580.1")
    marker = os.environ.get("STUB_BUILD_MARKER", "")
    if marker and Path(marker).exists():
        version = os.environ.get("STUB_MODINFO_VERSION_AFTER_BUILD", version)
    if not version:
        sys.stderr.write("modinfo: ERROR: Module nvidia not found.\\n")
        raise SystemExit(1)
    if "-F" in args:
        sys.stdout.write(version + "\\n")
    else:
        sys.stdout.write(
            "filename: /lib/modules/test/nvidia.ko\\n"
            f"version: {version}\\n"
        )
    raise SystemExit(0)
elif program == "akmods":
    marker = os.environ.get("STUB_BUILD_MARKER", "")
    if marker and os.environ.get("STUB_AKMODS_SUCCEEDS", "1") == "1":
        Path(marker).write_text("built", encoding="utf-8")
    raise SystemExit(int(os.environ.get("STUB_AKMODS_RC", "0")))
elif program == "reboot":
    raise SystemExit(0)

sys.stderr.write(f"stub {program}: unexpected arguments {args!r}\\n")
raise SystemExit(2)
"""

SSH_STUB = """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
log = os.environ["SSH_STUB_LOG"]
with open(log, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")

def emit(name, default=""):
    value = os.environ.get(name, default)
    sys.stdout.write(value)
    if value and not value.endswith("\\n"):
        sys.stdout.write("\\n")

if os.environ.get("SSH_STUB_FAIL") == "1":
    sys.stderr.write("stub ssh: connection refused\\n")
    raise SystemExit(255)

index = 0
while index < len(args):
    if args[index] == "-o":
        index += 2
    else:
        break
if index + 1 >= len(args):
    sys.stderr.write("stub ssh: missing target or command\\n")
    raise SystemExit(2)
target = args[index]
remote = args[index + 1:]

if remote == ["true"]:
    raise SystemExit(int(os.environ.get("SSH_STUB_TRUE_RC", "0")))

command = remote[0]
if command == "firewall-cmd":
    if "--list-rich-rules" in remote:
        emit("SSH_STUB_RICH_RULES")
        raise SystemExit(0)
    if "--list-services" in remote:
        emit("SSH_STUB_SERVICES")
        raise SystemExit(0)
    if "--list-ports" in remote:
        emit("SSH_STUB_PORTS")
        raise SystemExit(0)
elif command == "nmcli":
    if remote[1:] == ["-t", "-f", "DEVICE,TYPE,STATE", "device", "status"]:
        emit("SSH_STUB_DEVICE_STATUS", "eth0:ethernet:connected\\n")
        raise SystemExit(0)
elif command == "ethtool":
    emit("SSH_STUB_ETHTOOL", "Settings for eth0:\\n\\tWake-on: g\\n")
    raise SystemExit(0)
elif command == "lsmod":
    emit("SSH_STUB_LSMOD", "Module Size Used by\\nnvidia 12345 0\\n")
    raise SystemExit(int(os.environ.get("SSH_STUB_LSMOD_RC", "0")))
elif command.startswith("modinfo "):
    emit(
        "SSH_STUB_MODINFO",
        "filename: /lib/modules/6.17.0-test/nvidia.ko\\nversion: 580.1\\n",
    )
    raise SystemExit(int(os.environ.get("SSH_STUB_MODINFO_RC", "0")))
elif command == "nvidia-smi":
    emit("SSH_STUB_NVIDIA_SMI", "NVIDIA GeForce RTX 3080\\n")
    raise SystemExit(int(os.environ.get("SSH_STUB_NVIDIA_SMI_RC", "0")))
elif command == "systemctl":
    if remote[1:] == [
        "is-enabled",
        "nvidia-suspend.service",
        "nvidia-resume.service",
    ]:
        emit("SSH_STUB_NVIDIA_SERVICES", "enabled\\nenabled\\n")
        raise SystemExit(
            int(os.environ.get("SSH_STUB_NVIDIA_SERVICES_RC", "0"))
        )

sys.stderr.write(f"stub ssh: unexpected command {remote!r}\\n")
raise SystemExit(2)
"""


def find_tool(name: str, message: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    sibling = Path(sys.executable).with_name(name)
    if sibling.is_file():
        return str(sibling)
    raise AssertionError(message)


def iter_tasks(tasks: list[dict[str, Any]]):
    for task in tasks:
        yield task
        for section in ("block", "rescue", "always"):
            yield from iter_tasks(task.get(section) or [])


def play_tasks(play: dict[str, Any]) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for section in ("pre_tasks", "tasks", "post_tasks"):
        tasks.extend(play.get(section) or [])
    return tasks


def task_by_name(play: dict[str, Any], name: str) -> dict[str, Any]:
    for task in iter_tasks(play_tasks(play)):
        if task.get("name") == name:
            return task
    raise AssertionError(f"missing task: {name}")


def task_index(play: dict[str, Any], name: str) -> int:
    for index, task in enumerate(iter_tasks(play_tasks(play))):
        if task.get("name") == name:
            return index
    raise AssertionError(f"missing task: {name}")


def listening_tcp_socket() -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    return listener


def closed_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def rich_rule_for(port: int, protocol: str = "tcp", cidr: str = "192.168.0.0/24") -> str:
    return (
        f'rule family="ipv4" source address="{cidr}" '
        f'port port="{port}" protocol="{protocol}" accept'
    )


class WorkstationUpdateTests(unittest.TestCase):
    """Update the Workstation without losing its NVIDIA driver."""

    UPDATE_PLAYBOOK = PLAYBOOKS / "workstation-update.yml"
    SYNTAX_CHECK = (
        "ansible-playbook --syntax-check -i ansible/inventory.yml "
        "ansible/playbooks/workstation-update.yml"
    )
    DNF_CONF_TASK_NAMES = (
        "Check /etc/dnf/dnf.conf exists",
        "Read /etc/dnf/dnf.conf",
        "Record the /etc/dnf/dnf.conf contents",
        "Read the current installonly_limit in /etc/dnf/dnf.conf",
        "Check whether installonly_limit keeps at least three kernels",
        "Keep at least three kernels in /etc/dnf/dnf.conf",
    )
    UNAME_STUB = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

program = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["WORKSTATION_STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps([program, *args]) + "\\n")

if program == "uname" and args == ["-r"]:
    sys.stdout.write(os.environ.get("STUB_RUNNING_KERNEL", "testkernel-1") + "\\n")
    raise SystemExit(0)

sys.stderr.write(f"stub {program}: unexpected arguments {args!r}\\n")
raise SystemExit(2)
"""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.home = self.work / "home"
        self.home.mkdir()
        self.bin = self.work / "bin"
        self.bin.mkdir()

    @property
    def ansible_playbook(self) -> str:
        return find_tool(
            "ansible-playbook",
            "ansible-playbook is required to run the workstation update tests",
        )

    def environment(self, **extra: str) -> dict[str, str]:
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
                "PATH": f"{self.bin}{os.pathsep}{environment.get('PATH', '')}",
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_RETRY_FILES_ENABLED": "0",
                "ANSIBLE_LOCAL_TEMP": str(self.work / "ansible-local"),
                "ANSIBLE_REMOTE_TEMP": str(self.work / "ansible-remote"),
                **extra,
            }
        )
        return environment

    def run_playbook(
        self,
        playbook: Path,
        extra: dict[str, Any] | None = None,
        environment_extra: dict[str, str] | None = None,
        timeout: int = 180,
    ) -> subprocess.CompletedProcess[str]:
        command = [
            self.ansible_playbook,
            "-i",
            "localhost,",
            "-c",
            "local",
        ]
        if extra:
            command.extend(["-e", json.dumps(extra)])
        command.append(str(playbook))
        return subprocess.run(
            command,
            cwd=self.work,
            env=self.environment(**(environment_extra or {})),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )

    def update_play(self) -> dict[str, Any]:
        plays = yaml.safe_load(self.UPDATE_PLAYBOOK.read_text(encoding="utf-8"))
        self.assertEqual(len(plays), 3)
        return plays[1]

    def write_update_stubs(self) -> None:
        for name in ("grubby", "rpm", "modinfo", "akmods", "reboot"):
            stub = self.bin / name
            stub.write_text(WORKSTATION_STUB, encoding="utf-8")
            stub.chmod(0o755)
        uname = self.bin / "uname"
        uname.write_text(self.UNAME_STUB, encoding="utf-8")
        uname.chmod(0o755)

    def restart_port(self) -> int:
        listener = listening_tcp_socket()
        self.addCleanup(listener.close)
        return listener.getsockname()[1]

    def run_update_subset(
        self,
        *,
        task_names: tuple[str, ...] | None = None,
        running_kernel: str = "testkernel-1",
        default_kernel: str = "testkernel-2",
        modinfo_version: str = "580.1",
        modinfo_version_after_build: str | None = None,
        akmod_version: str = "580.1",
        loaded_version: str | None = "580.1",
        dnf_conf_text: str | None = "[main]\ninstallonly_limit=3\n",
        dnf_conf_path: Path | None = None,
        ssh_port: int = 9,
        akmods_rc: str = "0",
        akmods_succeeds: str = "1",
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]], Path]:
        play = self.update_play()
        tasks: list[dict[str, Any]] = []
        for original in play_tasks(play):
            task = copy.deepcopy(original)
            if task_names is not None and task.get("name") not in task_names:
                continue
            if "ansible.builtin.dnf" in task:
                task.pop("ansible.builtin.dnf")
                task["ansible.builtin.debug"] = {
                    "msg": "dnf task replaced in the test"
                }
            elif "ansible.builtin.reboot" in task:
                task.pop("ansible.builtin.reboot")
                task["ansible.builtin.command"] = {"argv": ["reboot"]}
            tasks.append(task)
        directory = Path(tempfile.mkdtemp(prefix="update-subset-", dir=self.work))
        playbook = directory / "update.yml"
        subset = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": copy.deepcopy(play.get("vars") or {}),
            "tasks": tasks,
        }
        playbook.write_text(
            yaml.safe_dump([subset], sort_keys=False), encoding="utf-8"
        )
        if dnf_conf_path is None:
            dnf_conf_path = directory / "dnf.conf"
            if dnf_conf_text is not None:
                dnf_conf_path.write_text(dnf_conf_text, encoding="utf-8")
        loaded_path = directory / "nvidia-version"
        if loaded_version is not None:
            loaded_path.write_text(loaded_version + "\n", encoding="utf-8")
        self.write_update_stubs()
        log = directory / "calls.jsonl"
        environment = {
            "WORKSTATION_STUB_LOG": str(log),
            "STUB_BUILD_MARKER": str(directory / "akmods-built"),
            "STUB_RUNNING_KERNEL": running_kernel,
            "STUB_DEFAULT_KERNEL": f"/boot/vmlinuz-{default_kernel}",
            "STUB_MODINFO_VERSION": modinfo_version,
            "STUB_MODINFO_VERSION_AFTER_BUILD": (
                modinfo_version
                if modinfo_version_after_build is None
                else modinfo_version_after_build
            ),
            "STUB_AKMOD_VERSION": akmod_version,
            "STUB_AKMODS_RC": akmods_rc,
            "STUB_AKMODS_SUCCEEDS": akmods_succeeds,
        }
        extra = {
            "workstation_dnf_conf_path": str(dnf_conf_path),
            "workstation_nvidia_loaded_version_path": str(loaded_path),
            "workstation_address": "127.0.0.1",
            "workstation_ssh_port": ssh_port,
            "workstation_ssh_timeout": 5,
        }
        result = self.run_playbook(
            playbook, extra=extra, environment_extra=environment
        )
        calls: list[list[str]] = []
        if log.exists():
            calls = [
                json.loads(line)
                for line in log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        return result, calls, dnf_conf_path

    def test_update_playbook_wakes_updates_packages_and_imports_the_check(self) -> None:
        plays = yaml.safe_load(self.UPDATE_PLAYBOOK.read_text(encoding="utf-8"))
        self.assertEqual(len(plays), 3)
        self.assertEqual(
            plays[0]["ansible.builtin.import_playbook"], "workstation-wake.yml"
        )
        play = plays[1]
        self.assertEqual(play["hosts"], "workstation")
        self.assertIs(play["become"], True)
        self.assertIs(play["gather_facts"], True)
        self.assertEqual(
            play["vars_files"],
            ["../group_vars/workstation.yml", "../group_vars/all/vars.yml"],
        )
        self.assertEqual(
            plays[2]["ansible.builtin.import_playbook"], "workstation-check.yml"
        )

        dnf_conf = task_by_name(
            play, "Keep at least three kernels in /etc/dnf/dnf.conf"
        )
        self.assertEqual(
            dnf_conf["community.general.ini_file"],
            {
                "path": "{{ workstation_dnf_conf_path }}",
                "section": "main",
                "option": "installonly_limit",
                "value": "3",
                "state": "present",
                "no_extra_spaces": True,
            },
        )
        self.assertIn("workstation_dnf_installonly_limit_ok", str(dnf_conf["when"]))
        limit_read = task_by_name(
            play, "Read the current installonly_limit in /etc/dnf/dnf.conf"
        )
        read_expression = str(
            limit_read["ansible.builtin.set_fact"][
                "workstation_dnf_installonly_limit"
            ]
        )
        self.assertIn("[main]", read_expression)
        self.assertIn("installonly_limit", read_expression)
        limit_check = task_by_name(
            play, "Check whether installonly_limit keeps at least three kernels"
        )
        limit_expression = str(
            limit_check["ansible.builtin.set_fact"][
                "workstation_dnf_installonly_limit_ok"
            ]
        )
        self.assertIn(">= 3", limit_expression)

        update = task_by_name(play, "Update all Workstation packages")
        self.assertEqual(
            update["ansible.builtin.dnf"],
            {"name": "*", "state": "latest", "update_cache": True},
        )

        grubby = task_by_name(play, "Read the kernel that will start next")
        self.assertEqual(
            grubby["ansible.builtin.command"]["argv"],
            ["grubby", "--default-kernel"],
        )
        self.assertIs(grubby["changed_when"], False)
        next_kernel = task_by_name(play, "Record the kernel that will start next")
        self.assertIn(
            "regex_replace('^/boot/vmlinuz-', '')",
            str(
                next_kernel["ansible.builtin.set_fact"][
                    "workstation_next_kernel"
                ]
            ),
        )
        kernel_devel = task_by_name(
            play, "Install kernel-devel for the kernel that starts next"
        )
        self.assertEqual(
            kernel_devel["ansible.builtin.dnf"],
            {
                "name": "kernel-devel-{{ workstation_next_kernel }}",
                "state": "present",
            },
        )
        modinfo = task_by_name(
            play, "Read the installed NVIDIA module for the kernel that starts next"
        )
        self.assertEqual(
            modinfo["ansible.builtin.command"]["argv"],
            [
                "modinfo",
                "-k",
                "{{ workstation_next_kernel }}",
                "-F",
                "version",
                "nvidia",
            ],
        )
        rpm = task_by_name(play, "Read the installed akmod-nvidia version")
        self.assertEqual(
            rpm["ansible.builtin.command"]["argv"],
            ["rpm", "-q", "--qf", "%{VERSION}", "akmod-nvidia"],
        )
        needs_build = task_by_name(
            play,
            "Record whether the NVIDIA module must be built for the kernel that starts next",
        )
        needs_expression = str(
            needs_build["ansible.builtin.set_fact"]["workstation_nvidia_needs_build"]
        )
        self.assertIn("workstation_nvidia_next_module_version", needs_expression)
        self.assertIn("workstation_installed_driver_version", needs_expression)
        build = task_by_name(
            play, "Build the NVIDIA module for the kernel that starts next"
        )
        self.assertEqual(
            build["ansible.builtin.command"]["argv"],
            ["akmods", "--force", "--kernels", "{{ workstation_next_kernel }}"],
        )
        self.assertEqual(build["when"], "workstation_nvidia_needs_build")
        self.assertIs(build["failed_when"], False)
        self.assertIs(build["changed_when"], True)
        recheck = task_by_name(
            play, "Re-read the NVIDIA module for the kernel that starts next"
        )
        self.assertEqual(
            recheck["ansible.builtin.command"]["argv"],
            ["modinfo", "-k", "{{ workstation_next_kernel }}", "nvidia"],
        )
        failed = task_by_name(
            play, "Fail when the NVIDIA module is missing for the kernel that starts next"
        )
        self.assertIn(
            "{{ workstation_next_kernel }}",
            failed["ansible.builtin.fail"]["msg"],
        )
        self.assertIn("workstation_nvidia_next_module.rc", failed["when"])

        restart_fact = task_by_name(
            play, "Record whether the kernel or the driver changed"
        )
        restart_expression = str(
            restart_fact["ansible.builtin.set_fact"][
                "workstation_update_restart_required"
            ]
        )
        for token in (
            "workstation_running_kernel_before",
            "workstation_next_kernel",
            "workstation_loaded_driver_version_before",
            "workstation_installed_driver_version",
        ):
            self.assertIn(token, restart_expression)
        restart = task_by_name(
            play, "Restart the Workstation when the kernel or the driver changed"
        )
        self.assertIn("ansible.builtin.reboot", restart)
        self.assertEqual(restart["when"], "workstation_update_restart_required")
        wait = task_by_name(
            play, "Wait for SSH on the Workstation after a restart"
        )
        self.assertEqual(
            wait["ansible.builtin.wait_for"],
            {
                "host": "{{ workstation_address }}",
                "port": "{{ workstation_ssh_port }}",
                "delay": 2,
                "timeout": "{{ workstation_ssh_timeout }}",
            },
        )
        self.assertEqual(wait["delegate_to"], "localhost")
        self.assertIs(wait["become"], False)
        self.assertEqual(wait["when"], "workstation_update_restart_required")

        order_names = (
            "Check /etc/dnf/dnf.conf exists",
            "Read the current installonly_limit in /etc/dnf/dnf.conf",
            "Keep at least three kernels in /etc/dnf/dnf.conf",
            "Read the running kernel before updating",
            "Read the loaded NVIDIA driver version before updating",
            "Update all Workstation packages",
            "Read the kernel that will start next",
            "Install kernel-devel for the kernel that starts next",
            "Read the installed NVIDIA module for the kernel that starts next",
            "Read the installed akmod-nvidia version",
            "Record whether the NVIDIA module must be built for the kernel that starts next",
            "Build the NVIDIA module for the kernel that starts next",
            "Re-read the NVIDIA module for the kernel that starts next",
            "Fail when the NVIDIA module is missing for the kernel that starts next",
            "Record whether the kernel or the driver changed",
            "Restart the Workstation when the kernel or the driver changed",
            "Wait for SSH on the Workstation after a restart",
        )
        order = [task_index(play, name) for name in order_names]
        self.assertEqual(order, sorted(order))

    def test_no_version_lock_or_automatic_updates_in_workstation_playbooks(self) -> None:
        for path in (
            self.UPDATE_PLAYBOOK,
            CONFIG,
            WAKE,
            CHECK,
            KICKSTART,
            GROUP_VARS,
        ):
            text = path.read_text(encoding="utf-8")
            for forbidden in ("versionlock", "dnf-automatic"):
                self.assertNotIn(
                    forbidden,
                    text,
                    f"{path.relative_to(ROOT)} mentions {forbidden}",
                )

    def test_update_playbook_syntax_check_is_in_validate_job_and_docs(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        validate_start = workflow.index("  validate:\n")
        database_start = workflow.index("  database:\n")
        validate_job = workflow[validate_start:database_start]
        doc_lines = [
            line.strip()
            for line in VALIDATION_DOC.read_text(encoding="utf-8").splitlines()
        ]
        check_command = (
            "ansible-playbook --syntax-check -i ansible/inventory.yml "
            "ansible/playbooks/workstation-check.yml"
        )
        self.assertIn(self.SYNTAX_CHECK, SYNTAX_CHECK_COMMANDS)
        self.assertIn(self.SYNTAX_CHECK, validate_job)
        self.assertIn(self.SYNTAX_CHECK, doc_lines)
        self.assertLess(
            validate_job.index(check_command), validate_job.index(self.SYNTAX_CHECK)
        )
        prose = [
            line
            for line in VALIDATION_DOC.read_text(encoding="utf-8").splitlines()
            if "syntax checks for" in line
        ]
        self.assertTrue(any("workstation-update" in line for line in prose))

    def test_update_keeps_installonly_limit_at_least_three_without_lowering_a_larger_value(
        self,
    ) -> None:
        cases = (
            (
                "keeps a larger value",
                "[main]\ninstallonly_limit=5\nbest=True\n",
                "installonly_limit=5",
                False,
            ),
            (
                "raises a lower value",
                "[main]\ninstallonly_limit=2\nbest=True\n",
                "installonly_limit=3",
                True,
            ),
            (
                "adds a missing value",
                "[main]\n# comment\nbest=True\n",
                "installonly_limit=3",
                True,
            ),
            (
                "creates a missing file",
                None,
                "installonly_limit=3",
                True,
            ),
        )
        for label, content, expected_line, changed in cases:
            with self.subTest(case=label):
                result, _calls, conf = self.run_update_subset(
                    task_names=self.DNF_CONF_TASK_NAMES,
                    dnf_conf_text=content,
                )
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                lines = [
                    line.strip()
                    for line in conf.read_text(encoding="utf-8").splitlines()
                ]
                self.assertIn(expected_line, lines)
                if label in ("keeps a larger value", "raises a lower value", "adds a missing value"):
                    self.assertIn("best=True", lines)
                if changed:
                    self.assertRegex(output, r"changed=[1-9]")
                else:
                    self.assertRegex(output, r"changed=0")

    def test_update_refuses_to_restart_and_names_the_kernel_when_the_module_is_missing(
        self,
    ) -> None:
        result, calls, _conf = self.run_update_subset(
            running_kernel="testkernel-old",
            default_kernel="testkernel-new",
            modinfo_version="",
            modinfo_version_after_build="",
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("testkernel-new", output)
        self.assertIn(
            "The NVIDIA module was not built for kernel testkernel-new", output
        )
        self.assertIn(
            ["akmods", "--force", "--kernels", "testkernel-new"], calls
        )
        self.assertNotIn("reboot", [call[0] for call in calls])

    def test_update_restarts_once_when_the_kernel_changed_and_the_module_exists(
        self,
    ) -> None:
        result, calls, _conf = self.run_update_subset(
            running_kernel="testkernel-old",
            default_kernel="testkernel-new",
            ssh_port=self.restart_port(),
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            [call for call in calls if call[0] == "reboot"], [["reboot"]]
        )
        self.assertNotIn("akmods", [call[0] for call in calls])
        self.assertIn(
            "Wait for SSH on the Workstation after a restart", output
        )

    def test_update_restarts_once_when_only_the_driver_changed(self) -> None:
        result, calls, _conf = self.run_update_subset(
            running_kernel="testkernel-new",
            default_kernel="testkernel-new",
            loaded_version="570.0",
            ssh_port=self.restart_port(),
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            [call for call in calls if call[0] == "reboot"], [["reboot"]]
        )
        self.assertNotIn("akmods", [call[0] for call in calls])

    def test_update_builds_the_module_when_its_version_differs(self) -> None:
        result, calls, _conf = self.run_update_subset(
            running_kernel="testkernel-new",
            default_kernel="testkernel-new",
            loaded_version="570.0",
            modinfo_version="570.0",
            modinfo_version_after_build="580.1",
            akmod_version="580.1",
            ssh_port=self.restart_port(),
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            [call for call in calls if call[0] == "akmods"],
            [["akmods", "--force", "--kernels", "testkernel-new"]],
        )
        self.assertEqual(
            [call for call in calls if call[0] == "reboot"], [["reboot"]]
        )

    def test_update_does_not_restart_or_build_when_nothing_changed(self) -> None:
        conf = self.work / "dnf.conf"
        conf.write_text("[main]\ninstallonly_limit=3\n", encoding="utf-8")
        for run in range(2):
            with self.subTest(run=run):
                result, calls, _conf = self.run_update_subset(
                    running_kernel="testkernel-9",
                    default_kernel="testkernel-9",
                    dnf_conf_path=conf,
                )
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                self.assertRegex(output, r"changed=0")
                self.assertRegex(output, r"failed=0")
                self.assertNotIn("reboot", [call[0] for call in calls])
                self.assertNotIn("akmods", [call[0] for call in calls])


class WorkstationPlaybookTests(unittest.TestCase):
    """Wake, configure and check the Workstation from the trusted control machine."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.home = self.work / "home"
        self.home.mkdir()
        self.bin = self.work / "bin"
        self.bin.mkdir()
        self.ssh_log = self.work / "ssh-calls.jsonl"

    @property
    def ansible_playbook(self) -> str:
        return find_tool(
            "ansible-playbook",
            "ansible-playbook is required to run the workstation playbook tests",
        )

    def environment(self, **extra: str) -> dict[str, str]:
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
                "PATH": f"{self.bin}{os.pathsep}{environment.get('PATH', '')}",
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_RETRY_FILES_ENABLED": "0",
                "ANSIBLE_LOCAL_TEMP": str(self.work / "ansible-local"),
                "ANSIBLE_REMOTE_TEMP": str(self.work / "ansible-remote"),
                **extra,
            }
        )
        return environment

    def run_playbook(
        self,
        playbook: Path,
        extra: dict[str, Any] | None = None,
        environment_extra: dict[str, str] | None = None,
        timeout: int = 180,
    ) -> subprocess.CompletedProcess[str]:
        command = [
            self.ansible_playbook,
            "-i",
            "localhost,",
            "-c",
            "local",
        ]
        if extra:
            command.extend(["-e", json.dumps(extra)])
        command.append(str(playbook))
        return subprocess.run(
            command,
            cwd=self.work,
            env=self.environment(**(environment_extra or {})),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )

    def write_ssh_stub(self) -> None:
        stub = self.bin / "ssh"
        stub.write_text(SSH_STUB, encoding="utf-8")
        stub.chmod(0o755)

    def ssh_calls(self) -> list[list[str]]:
        if not self.ssh_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.ssh_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def gate_lines(self, output: str) -> list[str]:
        return GATE_LINE_PATTERN.findall(output)

    def write_workstation_stubs(self) -> None:
        for name in ("grubby", "rpm", "modinfo", "akmods", "reboot"):
            stub = self.bin / name
            stub.write_text(WORKSTATION_STUB, encoding="utf-8")
            stub.chmod(0o755)

    def run_nvidia_subset(
        self, module_path: Path, **stub: str
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        names = (
            "Read the kernel that will start next",
            "Record the kernel that will start next",
            "Read the installed NVIDIA module for the kernel that starts next",
            "Read the installed akmod-nvidia version",
            "Record whether the NVIDIA module must be built for the kernel that starts next",
            "Build the NVIDIA module for the kernel that starts next",
            "Re-read the NVIDIA module for the kernel that starts next",
            "Fail when the NVIDIA module is missing for the kernel that starts next",
            "Check whether the NVIDIA module is loaded",
            "Restart the Workstation when the NVIDIA module is not loaded",
        )
        tasks: list[dict[str, Any]] = []
        for name in names:
            task = copy.deepcopy(task_by_name(play, name))
            if "ansible.builtin.reboot" in task:
                task.pop("ansible.builtin.reboot")
                task["ansible.builtin.command"] = {"argv": ["reboot"]}
            tasks.append(task)
        self.write_workstation_stubs()
        directory = self.work / "nvidia-subsets" / str(
            len(list((self.work / "nvidia-subsets").glob("*")))
            if (self.work / "nvidia-subsets").is_dir()
            else 0
        )
        directory.mkdir(parents=True)
        playbook = directory / "nvidia.yml"
        subset = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "tasks": tasks,
        }
        playbook.write_text(
            yaml.safe_dump([subset], sort_keys=False), encoding="utf-8"
        )
        log = directory / "calls.jsonl"
        environment = {
            "WORKSTATION_STUB_LOG": str(log),
            "STUB_BUILD_MARKER": str(directory / "akmods-built"),
            "STUB_DEFAULT_KERNEL": "/boot/vmlinuz-testkernel-9",
            "STUB_AKMOD_VERSION": "580.1",
            **stub,
        }
        result = self.run_playbook(
            playbook,
            extra={"workstation_nvidia_module_path": str(module_path)},
            environment_extra=environment,
        )
        calls: list[list[str]] = []
        if log.exists():
            calls = [
                json.loads(line)
                for line in log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        return result, calls

    def test_inventory_adds_workstation_outside_standalone(self) -> None:
        inventory = yaml.safe_load(INVENTORY.read_text(encoding="utf-8"))
        all_group = inventory["all"]
        self.assertEqual(all_group["hosts"]["localhost"]["ansible_connection"], "local")
        children = all_group["children"]
        self.assertIn("workstation", children)
        self.assertIn("standalone", children)
        workstation = children["workstation"]
        self.assertEqual(
            workstation["hosts"]["192.168.0.19"]["ansible_user"], "justin"
        )
        self.assertNotIn("192.168.0.19", json.dumps(children["standalone"]))
        self.assertNotIn("workstation", json.dumps(children["standalone"]))

    def test_group_variables_hold_the_ticket_inputs(self) -> None:
        variables = yaml.safe_load(GROUP_VARS.read_text(encoding="utf-8"))
        self.assertEqual(
            variables["workstation_timezone"],
            "{{ vault_workstation_timezone | default('Etc/UTC') }}",
        )
        self.assertEqual(variables["workstation_wake_broadcast"], "192.168.0.255")
        self.assertEqual(variables["workstation_wake_port"], 9)
        self.assertEqual(variables["workstation_ssh_port"], 22)
        self.assertEqual(variables["workstation_ssh_timeout"], 180)
        self.assertEqual(variables["workstation_ssh_user"], "justin")
        self.assertEqual(variables["workstation_allowed_ports"], ["22/tcp"])
        self.assertEqual(
            variables["workstation_forbidden_tcp_ports"],
            [111, 631, 3389, 5900, 47990],
        )
        self.assertEqual(variables["workstation_gpu_name"], "RTX 3080")
        vault_example = VAULT_EXAMPLE.read_text(encoding="utf-8")
        self.assertIn('vault_workstation_mac: "00:00:5E:00:53:01"', vault_example)
        self.assertIn('# vault_workstation_timezone: "Etc/UTC"', vault_example)

    def test_site_playbook_and_its_imports_never_target_workstation(self) -> None:
        imported: list[str] = []
        for item in yaml.safe_load(SITE.read_text(encoding="utf-8")):
            if isinstance(item, dict) and "ansible.builtin.import_playbook" in item:
                imported.append(str(item["ansible.builtin.import_playbook"]))
        self.assertNotIn("workstation.yml", imported)
        self.assertNotIn("workstation-wake.yml", imported)
        self.assertNotIn("workstation-check.yml", imported)

        seen: set[Path] = set()

        def scan(path: Path) -> None:
            path = path.resolve()
            if path in seen:
                return
            seen.add(path)
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("192.168.0.19", text, path)
            self.assertNotIn("hosts: workstation", text, path)
            for alias in re.findall(r"delegate_to:\s*(.+)", text):
                self.assertNotIn("workstation", alias, path)
            loaded = yaml.safe_load(text)
            if not isinstance(loaded, list):
                return
            if loaded and all(
                isinstance(item, dict)
                and ("hosts" in item or "ansible.builtin.import_playbook" in item)
                for item in loaded
            ):
                for play in loaded:
                    self.assertNotIn("workstation", str(play.get("hosts", "")), path)
                    if "ansible.builtin.import_playbook" in play:
                        scan(path.parent / str(play["ansible.builtin.import_playbook"]))
                    for task in iter_tasks(play_tasks(play)):
                        for key in ("include_tasks", "import_tasks", "ansible.builtin.include_tasks", "ansible.builtin.import_tasks"):
                            if key in task:
                                scan(path.parent / str(task[key]))
            else:
                for task in iter_tasks(loaded):
                    for key in ("include_tasks", "import_tasks", "ansible.builtin.include_tasks", "ansible.builtin.import_tasks"):
                        if key in task:
                            scan(path.parent / str(task[key]))

        scan(SITE)
        for name in imported:
            scan(PLAYBOOKS / name)

    def test_wake_playbook_sends_magic_packet_without_printing_mac(self) -> None:
        play = yaml.safe_load(WAKE.read_text(encoding="utf-8"))[0]
        self.assertEqual(play["hosts"], "localhost")
        self.assertEqual(play["connection"], "local")
        self.assertIs(play["gather_facts"], False)
        self.assertEqual(
            play["vars_files"],
            ["../group_vars/workstation.yml", "../group_vars/all/vars.yml"],
        )
        wake = task_by_name(play, "Send the Wake-on-LAN magic packet")
        self.assertIs(wake.get("no_log"), True)
        self.assertEqual(
            wake["community.general.wakeonlan"],
            {
                "mac": "{{ vault_workstation_mac }}",
                "broadcast": "{{ workstation_wake_broadcast }}",
                "port": "{{ workstation_wake_port }}",
            },
        )
        wait = task_by_name(play, "Wait for the Workstation to accept SSH")
        self.assertEqual(
            wait["ansible.builtin.wait_for"],
            {
                "host": "{{ workstation_address }}",
                "port": "{{ workstation_ssh_port }}",
                "delay": 2,
                "timeout": "{{ workstation_ssh_timeout }}",
            },
        )

    def test_wake_playbook_sends_a_magic_packet_for_the_vaulted_mac(self) -> None:
        udp_listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(udp_listener.close)
        udp_listener.bind(("127.0.0.1", 0))
        udp_listener.settimeout(10)
        udp_port = udp_listener.getsockname()[1]

        tcp_listener = listening_tcp_socket()
        self.addCleanup(tcp_listener.close)
        tcp_port = tcp_listener.getsockname()[1]

        received: list[tuple[bytes, str]] = []

        def receive() -> None:
            try:
                data, address = udp_listener.recvfrom(2048)
                received.append((data, str(address)))
            except OSError:
                pass

        thread = threading.Thread(target=receive, daemon=True)
        thread.start()
        result = self.run_playbook(
            WAKE,
            extra={
                "vault_workstation_mac": TEST_MAC,
                "workstation_wake_broadcast": "127.0.0.1",
                "workstation_wake_port": udp_port,
                "workstation_address": "127.0.0.1",
                "workstation_ssh_port": tcp_port,
                "workstation_ssh_timeout": 10,
            },
        )
        thread.join(timeout=5)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertTrue(received, "no Wake-on-LAN packet reached the loopback listener")
        payload = received[0][0]
        mac_bytes = bytes.fromhex(TEST_MAC.replace(":", ""))
        self.assertEqual(payload[:6], b"\xff" * 6)
        self.assertGreaterEqual(len(payload), 6 + 16 * 6)
        self.assertTrue(
            all(
                payload[offset : offset + 6] == mac_bytes
                for offset in range(6, len(payload), 6)
            )
        )
        assert_secret_not_in_output(self, TEST_MAC, output)
        assert_secret_not_in_output(self, TEST_MAC.replace(":", ""), output)

    def test_wake_playbook_refuses_a_missing_vaulted_mac(self) -> None:
        result = self.run_playbook(WAKE)
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Missing required Ansible Vault variable(s): vault_workstation_mac", output)

    def test_config_playbook_wakes_first_and_configures_the_workstation(self) -> None:
        plays = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(len(plays), 2)
        self.assertEqual(
            plays[0]["ansible.builtin.import_playbook"], "workstation-wake.yml"
        )
        play = plays[1]
        self.assertEqual(play["hosts"], "workstation")
        self.assertIs(play["become"], True)
        self.assertIs(play["gather_facts"], True)
        self.assertEqual(
            play["vars_files"],
            ["../group_vars/workstation.yml", "../group_vars/all/vars.yml"],
        )

        timezone = task_by_name(play, "Set the Workstation time zone")
        self.assertEqual(
            timezone["community.general.timezone"],
            {"name": "{{ workstation_timezone }}"},
        )

        device_status = task_by_name(play, "Read the network device status")
        self.assertEqual(
            device_status["ansible.builtin.command"]["argv"],
            ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"],
        )
        read_wol = task_by_name(play, "Read Wake-on-LAN for the active wired connection")
        self.assertEqual(
            read_wol["ansible.builtin.command"]["argv"],
            [
                "nmcli",
                "-g",
                "802-3-ethernet.wake-on-lan",
                "connection",
                "show",
                "{{ workstation_wired_connection }}",
            ],
        )
        armed = task_by_name(
            play, "Check whether Wake-on-LAN is already armed for magic packets"
        )
        armed_expression = str(armed["ansible.builtin.set_fact"]["workstation_wol_armed"])
        for token in ("magic", "64", "0x40"):
            self.assertIn(token, armed_expression)
        modify = task_by_name(
            play, "Arm Wake-on-LAN for magic packets on the active wired connection"
        )
        self.assertEqual(modify["when"], "not workstation_wol_armed")
        self.assertEqual(
            modify["ansible.builtin.command"]["argv"],
            [
                "nmcli",
                "connection",
                "modify",
                "{{ workstation_wired_connection }}",
                "802-3-ethernet.wake-on-lan",
                "magic",
            ],
        )
        reapply = task_by_name(play, "Reapply the active wired connection")
        self.assertEqual(reapply["when"], "not workstation_wol_armed")
        self.assertEqual(
            reapply["ansible.builtin.command"]["argv"],
            ["nmcli", "device", "reapply", "{{ workstation_wired_device }}"],
        )

        add_rules = task_by_name(play, "Add every allowed LAN firewall rich rule")
        self.assertEqual(add_rules["loop"], "{{ workstation_allowed_ports }}")
        firewall_rule = add_rules["ansible.posix.firewalld"]
        self.assertEqual(firewall_rule["state"], "enabled")
        self.assertIs(firewall_rule["permanent"], True)
        self.assertIs(firewall_rule["immediate"], True)
        self.assertIn("{{ lan_cidr }}", firewall_rule["rich_rule"])
        self.assertIn("source address=", firewall_rule["rich_rule"])
        self.assertIn("item.split('/')[0]", firewall_rule["rich_rule"])
        self.assertIn("item.split('/')[1]", firewall_rule["rich_rule"])

        add_index = task_index(play, "Add every allowed LAN firewall rich rule")
        for name in (
            "Remove every general firewalld service from the default zone",
            "Remove every firewalld port from the default zone",
            "Remove every stale firewalld rich rule from the default zone",
        ):
            remove = task_by_name(play, name)
            self.assertEqual(remove["ansible.posix.firewalld"]["state"], "disabled")
            self.assertIs(remove["ansible.posix.firewalld"]["permanent"], True)
            self.assertIs(remove["ansible.posix.firewalld"]["immediate"], True)
            self.assertGreater(task_index(play, name), add_index, name)

        read_services = task_by_name(play, "Record the firewalld services to remove")
        self.assertIn("workstation_firewalld_active_services", str(read_services))
        self.assertIn("workstation_firewalld_permanent_services", str(read_services))

    def test_config_playbook_installs_rpm_fusion_and_the_nvidia_driver(self) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        gpg = task_by_name(play, "Install distribution-gpg-keys")
        self.assertEqual(
            gpg["ansible.builtin.dnf"],
            {"name": "distribution-gpg-keys", "state": "present"},
        )
        keys = task_by_name(play, "Import the RPM Fusion free and nonfree signing keys")
        self.assertEqual(
            keys["ansible.builtin.rpm_key"],
            {"key": "{{ item }}", "state": "present"},
        )
        self.assertEqual(
            keys["loop"],
            [
                "/usr/share/distribution-gpg-keys/rpmfusion/RPM-GPG-KEY-rpmfusion-free-fedora-{{ workstation_fedora_release }}",
                "/usr/share/distribution-gpg-keys/rpmfusion/RPM-GPG-KEY-rpmfusion-nonfree-fedora-{{ workstation_fedora_release }}",
            ],
        )
        release = task_by_name(
            play, "Install the RPM Fusion free and nonfree release packages"
        )
        self.assertEqual(
            release["ansible.builtin.dnf"],
            {
                "name": [
                    "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-{{ workstation_fedora_release }}.noarch.rpm",
                    "https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-{{ workstation_fedora_release }}.noarch.rpm",
                ],
                "state": "present",
                "disable_gpg_check": False,
            },
        )
        packages = task_by_name(play, "Install the NVIDIA driver packages")
        self.assertEqual(
            packages["ansible.builtin.dnf"],
            {
                "name": [
                    "akmod-nvidia",
                    "xorg-x11-drv-nvidia",
                    "xorg-x11-drv-nvidia-cuda",
                    "xorg-x11-drv-nvidia-power",
                    "kernel-devel-{{ ansible_kernel }}",
                ],
                "state": "present",
            },
        )
        services = task_by_name(
            play, "Enable the NVIDIA suspend and resume services"
        )
        self.assertEqual(
            services["ansible.builtin.systemd_service"],
            {"name": "{{ item }}", "enabled": True},
        )
        self.assertEqual(
            services["loop"],
            ["nvidia-suspend.service", "nvidia-resume.service"],
        )

        grubby = task_by_name(play, "Read the kernel that will start next")
        self.assertEqual(
            grubby["ansible.builtin.command"]["argv"],
            ["grubby", "--default-kernel"],
        )
        self.assertIs(grubby["changed_when"], False)
        next_name = task_by_name(
            play, "Record the kernel that will start next"
        )
        next_expression = str(
            next_name["ansible.builtin.set_fact"]["workstation_next_kernel"]
        )
        self.assertIn("regex_replace('^/boot/vmlinuz-', '')", next_expression)
        next_devel = task_by_name(
            play, "Install kernel-devel for the kernel that starts next"
        )
        self.assertEqual(
            next_devel["ansible.builtin.dnf"],
            {"name": "kernel-devel-{{ workstation_next_kernel }}", "state": "present"},
        )
        modinfo = task_by_name(
            play, "Read the installed NVIDIA module for the kernel that starts next"
        )
        self.assertEqual(
            modinfo["ansible.builtin.command"]["argv"],
            [
                "modinfo",
                "-k",
                "{{ workstation_next_kernel }}",
                "-F",
                "version",
                "nvidia",
            ],
        )
        rpm = task_by_name(play, "Read the installed akmod-nvidia version")
        self.assertEqual(
            rpm["ansible.builtin.command"]["argv"],
            ["rpm", "-q", "--qf", "%{VERSION}", "akmod-nvidia"],
        )
        needs_build = task_by_name(
            play,
            "Record whether the NVIDIA module must be built for the kernel that starts next",
        )
        needs_expression = str(
            needs_build["ansible.builtin.set_fact"][
                "workstation_nvidia_needs_build"
            ]
        )
        self.assertIn("workstation_nvidia_next_module_version", needs_expression)
        self.assertIn("workstation_akmod_nvidia_version", needs_expression)
        build = task_by_name(
            play, "Build the NVIDIA module for the kernel that starts next"
        )
        self.assertEqual(
            build["ansible.builtin.command"]["argv"],
            ["akmods", "--force", "--kernels", "{{ workstation_next_kernel }}"],
        )
        self.assertEqual(build["when"], "workstation_nvidia_needs_build")
        self.assertIs(build["failed_when"], False)
        self.assertIs(build["changed_when"], True)
        recheck = task_by_name(
            play, "Re-read the NVIDIA module for the kernel that starts next"
        )
        self.assertEqual(
            recheck["ansible.builtin.command"]["argv"],
            ["modinfo", "-k", "{{ workstation_next_kernel }}", "nvidia"],
        )
        failed = task_by_name(
            play, "Fail when the NVIDIA module is missing for the kernel that starts next"
        )
        self.assertIn(
            "{{ workstation_next_kernel }}",
            failed["ansible.builtin.fail"]["msg"],
        )
        self.assertIn("workstation_nvidia_next_module.rc", failed["when"])
        stat = task_by_name(play, "Check whether the NVIDIA module is loaded")
        self.assertIn(
            "/sys/module/nvidia", stat["ansible.builtin.stat"]["path"]
        )
        reboot = task_by_name(
            play, "Restart the Workstation when the NVIDIA module is not loaded"
        )
        self.assertIn("ansible.builtin.reboot", reboot)
        self.assertEqual(
            reboot["when"], "not workstation_nvidia_module_loaded.stat.exists"
        )
        order = [
            task_index(play, name)
            for name in (
                "Install distribution-gpg-keys",
                "Import the RPM Fusion free and nonfree signing keys",
                "Install the RPM Fusion free and nonfree release packages",
                "Install the NVIDIA driver packages",
                "Enable the NVIDIA suspend and resume services",
                "Read the kernel that will start next",
                "Install kernel-devel for the kernel that starts next",
                "Read the installed NVIDIA module for the kernel that starts next",
                "Read the installed akmod-nvidia version",
                "Record whether the NVIDIA module must be built for the kernel that starts next",
                "Build the NVIDIA module for the kernel that starts next",
                "Re-read the NVIDIA module for the kernel that starts next",
                "Fail when the NVIDIA module is missing for the kernel that starts next",
                "Check whether the NVIDIA module is loaded",
                "Restart the Workstation when the NVIDIA module is not loaded",
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_config_playbook_fails_without_restarting_when_the_nvidia_module_was_not_built(
        self,
    ) -> None:
        result, calls = self.run_nvidia_subset(
            self.work / "absent-nvidia-module",
            STUB_MODINFO_VERSION="",
            STUB_MODINFO_VERSION_AFTER_BUILD="",
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("testkernel-9", output)
        self.assertIn(
            "The NVIDIA module was not built for kernel testkernel-9", output
        )
        self.assertIn(
            ["akmods", "--force", "--kernels", "testkernel-9"], calls
        )
        self.assertNotIn("reboot", [call[0] for call in calls])

    def test_config_playbook_fails_naming_the_kernel_when_akmods_fails(self) -> None:
        result, calls = self.run_nvidia_subset(
            self.work / "absent-nvidia-module",
            STUB_MODINFO_VERSION="",
            STUB_MODINFO_VERSION_AFTER_BUILD="",
            STUB_AKMODS_RC="1",
            STUB_AKMODS_SUCCEEDS="0",
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn(
            "The NVIDIA module was not built for kernel testkernel-9", output
        )
        self.assertIn(
            ["akmods", "--force", "--kernels", "testkernel-9"], calls
        )
        self.assertNotIn("reboot", [call[0] for call in calls])

    def test_config_playbook_restarts_once_when_the_module_is_built_but_not_loaded(
        self,
    ) -> None:
        result, calls = self.run_nvidia_subset(self.work / "absent-nvidia-module")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            [call for call in calls if call[0] == "reboot"], [["reboot"]]
        )
        self.assertNotIn("akmods", [call[0] for call in calls])

    def test_config_playbook_does_not_restart_when_module_loaded_and_is_idempotent(
        self,
    ) -> None:
        loaded = self.work / "loaded-nvidia-module"
        loaded.write_text("", encoding="utf-8")
        for _ in range(2):
            result, calls = self.run_nvidia_subset(loaded)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertRegex(output, r"changed=0")
            self.assertRegex(output, r"failed=0")
            self.assertNotIn("akmods", [call[0] for call in calls])
            self.assertNotIn("reboot", [call[0] for call in calls])

    def test_config_playbook_rebuilds_when_module_version_differs(self) -> None:
        loaded = self.work / "loaded-nvidia-module"
        loaded.write_text("", encoding="utf-8")
        result, calls = self.run_nvidia_subset(
            loaded,
            STUB_MODINFO_VERSION="570.0",
            STUB_MODINFO_VERSION_AFTER_BUILD="580.1",
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            [call for call in calls if call[0] == "akmods"],
            [["akmods", "--force", "--kernels", "testkernel-9"]],
        )
        self.assertNotIn("reboot", [call[0] for call in calls])

    def test_check_playbook_is_local_read_only_and_ordered(self) -> None:
        plays = yaml.safe_load(CHECK.read_text(encoding="utf-8"))
        self.assertEqual(len(plays), 1)
        play = plays[0]
        self.assertEqual(play["hosts"], "localhost")
        self.assertEqual(play["connection"], "local")
        self.assertIs(play["gather_facts"], False)
        self.assertNotIn("become", play)
        self.assertEqual(
            play["vars_files"],
            ["../group_vars/workstation.yml", "../group_vars/all/vars.yml"],
        )
        self.assertEqual(
            play["vars"]["workstation_ssh_options"],
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "StrictHostKeyChecking=no",
                "-o",
                "UserKnownHostsFile=/dev/null",
            ],
        )
        text = CHECK.read_text(encoding="utf-8")
        self.assertNotIn("wakeonlan", text)
        self.assertNotIn("import_playbook", text)
        for task in iter_tasks(play_tasks(play)):
            for module in (
                "ansible.builtin.shell",
                "ansible.posix.firewalld",
                "community.general.timezone",
                "ansible.builtin.dnf",
            ):
                self.assertNotIn(module, task, task.get("name"))
            if "ansible.builtin.command" in task:
                argv = str(task["ansible.builtin.command"].get("argv", ""))
                self.assertIn("workstation_ssh_options", argv)
        reports = [
            task_index(play, "Report the SSH gate"),
            task_index(play, "Report the ports gate"),
            task_index(play, "Report the wake-armed gate"),
            task_index(play, "Report the nvidia gate"),
        ]
        self.assertEqual(reports, sorted(reports))
        fail = task_by_name(play, "Fail when any Workstation gate failed")
        self.assertIn("workstation_failed_gates", str(fail))

    def check_environment(
        self,
        *,
        rich_rules: str,
        services: str = "",
        ports_output: str = "",
        device_status: str = "eth0:ethernet:connected\n",
        ethtool: str = "Settings for eth0:\n\tWake-on: g\n",
        lsmod: str = NVIDIA_LSMOD_OK,
        lsmod_rc: str = "0",
        modinfo: str = NVIDIA_MODINFO_OK,
        modinfo_rc: str = "0",
        nvidia_smi: str = NVIDIA_SMI_OK,
        nvidia_smi_rc: str = "0",
        nvidia_services: str = NVIDIA_SERVICES_OK,
        nvidia_services_rc: str = "0",
        ssh_fail: bool = False,
    ) -> dict[str, str]:
        self.write_ssh_stub()
        return {
            "SSH_STUB_LOG": str(self.ssh_log),
            "SSH_STUB_RICH_RULES": rich_rules,
            "SSH_STUB_SERVICES": services,
            "SSH_STUB_PORTS": ports_output,
            "SSH_STUB_DEVICE_STATUS": device_status,
            "SSH_STUB_ETHTOOL": ethtool,
            "SSH_STUB_LSMOD": lsmod,
            "SSH_STUB_LSMOD_RC": lsmod_rc,
            "SSH_STUB_MODINFO": modinfo,
            "SSH_STUB_MODINFO_RC": modinfo_rc,
            "SSH_STUB_NVIDIA_SMI": nvidia_smi,
            "SSH_STUB_NVIDIA_SMI_RC": nvidia_smi_rc,
            "SSH_STUB_NVIDIA_SERVICES": nvidia_services,
            "SSH_STUB_NVIDIA_SERVICES_RC": nvidia_services_rc,
            "SSH_STUB_FAIL": "1" if ssh_fail else "0",
        }

    def run_check(
        self,
        allowed_port: int,
        forbidden_ports: list[int],
        **stub: Any,
    ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        extra = {
            "workstation_address": "127.0.0.1",
            "workstation_allowed_ports": [f"{allowed_port}/tcp"],
            "workstation_forbidden_tcp_ports": forbidden_ports,
            "workstation_tcp_probe_timeout": 1,
        }
        result = self.run_playbook(
            CHECK,
            extra=extra,
            environment_extra=self.check_environment(**stub),
        )
        output = result.stdout + result.stderr
        return result, self.gate_lines(output)

    def test_check_passes_every_gate_and_stays_read_only(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        result, gates = self.run_check(
            allowed_port,
            [forbidden_port],
            rich_rules=rich_rule_for(allowed_port) + "\n",
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            gates,
            ["ssh: PASS", "ports: PASS", "wake-armed: PASS", "nvidia: PASS"],
        )
        self.assertRegex(result.stdout, r"localhost\s+:.*changed=0")
        calls = self.ssh_calls()
        self.assertTrue(calls)
        for call in calls:
            self.assertIn("BatchMode=yes", call)
            self.assertIn("ConnectTimeout=5", call)
            self.assertIn("StrictHostKeyChecking=no", call)
            self.assertIn("UserKnownHostsFile=/dev/null", call)
            self.assertTrue(any(arg.startswith("justin@") for arg in call), call)

    def test_nothing_answers_reports_fail_no_ssh_for_all_three_gates(self) -> None:
        allowed_port = closed_tcp_port()
        forbidden_port = closed_tcp_port()
        result, gates = self.run_check(
            allowed_port,
            [forbidden_port],
            rich_rules="",
            ssh_fail=True,
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual(
            gates,
            [
                "ssh: FAIL (cannot log in)",
                "ports: FAIL (no SSH)",
                "wake-armed: FAIL (no SSH)",
                "nvidia: FAIL (no SSH)",
            ],
        )
        self.assertIn(
            "Workstation check failed: ssh, ports, wake-armed, nvidia", output
        )

    def test_failed_ports_gate_is_named_and_wake_gate_still_runs(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        open_port = listening_tcp_socket()
        self.addCleanup(open_port.close)
        open_forbidden = open_port.getsockname()[1]
        result, gates = self.run_check(
            allowed_port,
            [open_forbidden],
            rich_rules=rich_rule_for(allowed_port) + "\n",
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual(gates[0], "ssh: PASS")
        self.assertEqual(gates[1], f"ports: FAIL (forbidden port(s) open: {open_forbidden})")
        self.assertEqual(gates[2], "wake-armed: PASS")
        self.assertEqual(gates[3], "nvidia: PASS")
        self.assertIn("Workstation check failed: ports", output)

    def test_open_unlisted_port_fails_ports(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        unlisted = listening_tcp_socket()
        self.addCleanup(unlisted.close)
        unlisted_port = unlisted.getsockname()[1]
        # The unlisted port answers from the control machine even though it is
        # not in the allowed list and the firewall lists match the allowed list.
        result, gates = self.run_check(
            allowed_port,
            [unlisted_port],
            rich_rules=rich_rule_for(allowed_port) + "\n",
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual(
            gates,
            [
                "ssh: PASS",
                f"ports: FAIL (forbidden port(s) open: {unlisted_port})",
                "wake-armed: PASS",
                "nvidia: PASS",
            ],
        )

    def test_closed_allowed_port_fails_ports(self) -> None:
        allowed_port = closed_tcp_port()
        forbidden_port = closed_tcp_port()
        result, gates = self.run_check(
            allowed_port,
            [forbidden_port],
            rich_rules=rich_rule_for(allowed_port) + "\n",
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertEqual(gates[0], "ssh: PASS")
        self.assertEqual(
            gates[1], f"ports: FAIL (allowed port(s) closed: {allowed_port})"
        )
        self.assertEqual(gates[2], "wake-armed: PASS")
        self.assertEqual(gates[3], "nvidia: PASS")

    def test_firewall_lists_must_equal_the_allowed_lan_rich_rules(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        expected = rich_rule_for(allowed_port) + "\n"
        cases = {
            "extra service": {"rich_rules": expected, "services": "ssh\n"},
            "extra port": {"rich_rules": expected, "ports_output": "5900/tcp\n"},
            "missing rich rule": {"rich_rules": ""},
            "extra rich rule": {
                "rich_rules": expected + rich_rule_for(allowed_port + 1) + "\n"
            },
            "rule from another source": {
                "rich_rules": rich_rule_for(allowed_port, cidr="192.168.0.50/32")
                + "\n"
            },
        }
        for label, settings in cases.items():
            with self.subTest(case=label):
                result, gates = self.run_check(
                    allowed_port, [forbidden_port], **settings
                )
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertEqual(gates[0], "ssh: PASS")
                self.assertIn("ports: FAIL (firewall rules differ", gates[1])
                self.assertEqual(gates[2], "wake-armed: PASS")
                self.assertEqual(gates[3], "nvidia: PASS")

    def test_wake_armed_gate_reports_failure_and_reason(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        cases = {
            "wake-on disabled": (
                {"ethtool": "Settings for eth0:\n\tWake-on: d\n"},
                "wake-armed: FAIL (Wake-on not armed)",
            ),
            "no wired device": (
                {"device_status": "wlan0:wifi:connected\n"},
                "wake-armed: FAIL (no active wired device)",
            ),
        }
        for label, (settings, reason) in cases.items():
            with self.subTest(case=label):
                result, gates = self.run_check(
                    allowed_port,
                    [forbidden_port],
                    rich_rules=rich_rule_for(allowed_port) + "\n",
                    **settings,
                )
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertEqual(
                    gates,
                    ["ssh: PASS", "ports: PASS", reason, "nvidia: PASS"],
                )
                self.assertIn("Workstation check failed: wake-armed", output)

    def test_nvidia_gate_fails_when_checks_fail(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        cases = {
            "nvidia-smi fails": (
                {"nvidia_smi": "", "nvidia_smi_rc": "1"},
                "nvidia-smi failed",
            ),
            "nvidia-smi names no GPU": (
                {"nvidia_smi": ""},
                "GPU does not name RTX 3080",
            ),
            "nvidia-smi names another GPU": (
                {"nvidia_smi": "NVIDIA GeForce RTX 4090\n"},
                "GPU does not name RTX 3080",
            ),
            "module not loaded": (
                {"lsmod": "Module Size Used by\n"},
                "NVIDIA module not loaded",
            ),
            "module missing for running kernel": (
                {"modinfo": "", "modinfo_rc": "1"},
                "NVIDIA module missing for the running kernel",
            ),
            "power services not enabled": (
                {"nvidia_services": "enabled\ndisabled\n"},
                "NVIDIA power services not enabled",
            ),
        }
        for label, (settings, reason) in cases.items():
            with self.subTest(case=label):
                result, gates = self.run_check(
                    allowed_port,
                    [forbidden_port],
                    rich_rules=rich_rule_for(allowed_port) + "\n",
                    **settings,
                )
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertEqual(
                    gates,
                    [
                        "ssh: PASS",
                        "ports: PASS",
                        "wake-armed: PASS",
                        f"nvidia: FAIL ({reason})",
                    ],
                )
                self.assertIn("Workstation check failed: nvidia", output)

    def test_check_playbook_nvidia_gate_uses_the_ssh_queries(self) -> None:
        play = yaml.safe_load(CHECK.read_text(encoding="utf-8"))[0]
        lsmod = task_by_name(play, "Read the loaded kernel modules over SSH")
        self.assertEqual(
            str(lsmod["ansible.builtin.command"]["argv"]),
            "{{ workstation_ssh_options + [workstation_ssh_target, 'lsmod'] }}",
        )
        modinfo = task_by_name(
            play, "Read the NVIDIA module information for the running kernel over SSH"
        )
        self.assertIn(
            "'modinfo -k $(uname -r) nvidia'",
            str(modinfo["ansible.builtin.command"]["argv"]),
        )
        smi = task_by_name(play, "Read the NVIDIA GPU name over SSH")
        self.assertIn(
            "'nvidia-smi', '--query-gpu=name', '--format=csv,noheader'",
            str(smi["ansible.builtin.command"]["argv"]),
        )
        services = task_by_name(
            play, "Read whether the NVIDIA power services are enabled over SSH"
        )
        self.assertIn(
            "'systemctl', 'is-enabled', 'nvidia-suspend.service', 'nvidia-resume.service'",
            str(services["ansible.builtin.command"]["argv"]),
        )
        result = task_by_name(play, "Record the nvidia gate result")
        self.assertIn("workstation_gpu_name", str(result))

    def test_workstation_files_reference_only_workstation_vault_variables(self) -> None:
        scan_files: list[Path] = []
        for pattern in (
            "workstation*.yml",
            "tasks/workstation*.yml",
        ):
            scan_files.extend(
                sorted(path for path in PLAYBOOKS.glob(pattern) if path.is_file())
            )
        for directory in (ROOT / "ansible/templates", ROOT / "ansible/files"):
            if directory.is_dir():
                scan_files.extend(
                    sorted(
                        path
                        for path in directory.rglob("workstation*")
                        if path.is_file()
                    )
                )
        if GROUP_VARS.is_file():
            scan_files.append(GROUP_VARS)
        unique_files = sorted(set(scan_files))
        self.assertIn(WAKE, unique_files)
        self.assertIn(CONFIG, unique_files)
        self.assertIn(CHECK, unique_files)
        self.assertIn(GROUP_VARS, unique_files)

        forbidden_patterns = (
            r"group_vars/all/vault",
            r"\bkubeconfig\b",
            r"\btalosconfig\b",
            r"\.kube/config",
            r"\.config/alexandria/talos",
            r"\bid_rsa\b",
            r"\bid_ed25519(?!\.pub)\b",
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
            r"\bserver\.key\b",
            r"\bca\.key\b",
            r"postgresql-ca\.crt",
        )
        for path in unique_files:
            text = path.read_text(encoding="utf-8")
            for variable in re.findall(r"\bvault_[A-Za-z0-9_]+\b", text):
                self.assertTrue(
                    variable.startswith("vault_workstation_"),
                    f"{path.relative_to(ROOT)} references {variable}",
                )
            for pattern in forbidden_patterns:
                self.assertNotRegex(
                    text,
                    pattern,
                    f"{path.relative_to(ROOT)} references a homelab credential",
                )

    def test_syntax_checks_are_in_the_validate_job_and_docs(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        validate_start = workflow.index("  validate:\n")
        database_start = workflow.index("  database:\n")
        validate_job = workflow[validate_start:database_start]
        doc_lines = [
            line.strip()
            for line in VALIDATION_DOC.read_text(encoding="utf-8").splitlines()
        ]
        positions = [validate_job.index(command) for command in SYNTAX_CHECK_COMMANDS]
        self.assertEqual(positions, sorted(positions))
        for command in SYNTAX_CHECK_COMMANDS:
            self.assertIn(command, validate_job)
            self.assertIn(command, doc_lines)


if __name__ == "__main__":
    unittest.main()
