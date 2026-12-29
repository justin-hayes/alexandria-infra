from __future__ import annotations

import copy
import hashlib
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
    r'"msg": "((?:ssh|ports|wake-armed|nvidia|desktop-session|display|idle-sleep|sunshine): '
    r'(?:PASS|FAIL \([^"]*\)))"'
)
DISPLAY_HELPER = ROOT / "ansible/files/workstation-display-configure"
SUNSHINE_WAIT_HELPER = ROOT / "ansible/files/workstation-wait-for-display"
SUNSHINE_STREAM_MODE = ROOT / "ansible/files/workstation-stream-mode"
SUNSHINE_VERSION = "2026.914.233613"
SUNSHINE_VERSION_OUTPUT = f"Sunshine version v{SUNSHINE_VERSION}\n"
SUNSHINE_PASSWORD_SENTINEL = "test-sunshine-admin-password-sentinel"
SUNSHINE_APPS_OK = json.dumps(
    {
        "apps": [
            {"name": "Desktop", "image-path": "desktop.png"},
            {
                "name": "Steam Big Picture",
                "image-path": "steam.png",
                "detached": ["setsid steam steam://open/bigpicture"],
                "prep-cmd": [
                    {"do": "", "undo": "setsid steam steam://close/bigpicture"}
                ],
            },
        ]
    }
)
DISPLAY_OUTPUTS_OK = (
    "Output: 1 Virtual-workstation 01234567-89ab-cdef-0123-456789abcdef\n"
    "\tenabled\n"
    "\tconnected\n"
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
    if remote[1:] == ["is-active", "workstation-idle-sleep.timer"]:
        emit("SSH_STUB_IDLE_TIMER", "active")
        raise SystemExit(int(os.environ.get("SSH_STUB_IDLE_TIMER_RC", "0")))
    if remote[1:] == [
        "show",
        "workstation-idle-sleep.service",
        "-p",
        "Result",
        "-p",
        "ExecMainStatus",
        "-p",
        "ExecMainExitTimestampMonotonic",
    ]:
        emit(
            "SSH_STUB_IDLE_SERVICE",
            "Result=success\\nExecMainStatus=0\\n"
            "ExecMainExitTimestampMonotonic=0\\n",
        )
        raise SystemExit(int(os.environ.get("SSH_STUB_IDLE_SERVICE_RC", "0")))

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
        desktop_handlers = f'''elif command == "id":
    if remote[1:] == ["-u", "desktop"]:
        emit("SSH_STUB_DESKTOP_UID", "1000")
        raise SystemExit(int(os.environ.get("SSH_STUB_DESKTOP_UID_RC", "0")))
elif command == "loginctl":
    if remote[1:] == ["list-sessions", "--json=short"]:
        emit("SSH_STUB_LOGINCTL_SESSIONS", "[]")
        raise SystemExit(
            int(os.environ.get("SSH_STUB_LOGINCTL_SESSIONS_RC", "0"))
        )
    if len(remote) >= 3 and remote[1] == "show-session":
        session_key = "SSH_STUB_SESSION_" + remote[2].replace("-", "_").upper()
        emit(session_key, "")
        raise SystemExit(int(os.environ.get(session_key + "_RC", "0")))
elif command == "pgrep":
    if remote[1:] == ["-u", "desktop", "-x", "kwin_wayland"]:
        raise SystemExit(int(os.environ.get("SSH_STUB_PGREP_RC", "0")))
elif command == "cut":
    if remote[1:] == ["-d' '", "-f1", "/proc/uptime"]:
        emit("SSH_STUB_IDLE_UPTIME", "")
        raise SystemExit(int(os.environ.get("SSH_STUB_IDLE_UPTIME_RC", "0")))
elif command == "sudo":
    if len(remote) >= 4 and remote[1:4] == ["-u", "desktop", "env"]:
        rest = remote[4:]
        command_index = 0
        while command_index < len(rest) and "=" in rest[command_index]:
            command_index += 1
        subcommand = rest[command_index:]
        if subcommand == [
            "systemctl",
            "--user",
            "is-active",
            "workstation-display.service",
        ]:
            emit("SSH_STUB_DISPLAY_SERVICE", "active")
            raise SystemExit(
                int(os.environ.get("SSH_STUB_DISPLAY_SERVICE_RC", "0"))
            )
        if subcommand == [
            "systemctl",
            "--user",
            "is-active",
            "app-dev.lizardbyte.app.Sunshine.service",
        ]:
            emit("SSH_STUB_SUNSHINE_SERVICE", "active")
            raise SystemExit(
                int(os.environ.get("SSH_STUB_SUNSHINE_SERVICE_RC", "0"))
            )
        if subcommand == ["kscreen-doctor", "-o"]:
            emit(
                "SSH_STUB_DISPLAY_OUTPUTS",
                "Output: 1 Virtual-workstation uuid\\n\\tenabled\\n\\tconnected\\n",
            )
            raise SystemExit(
                int(os.environ.get("SSH_STUB_DISPLAY_OUTPUTS_RC", "0"))
            )
elif command == "sunshine":
    if remote[1:] == ["--version"]:
        emit("SSH_STUB_SUNSHINE_VERSION", "Sunshine version v{SUNSHINE_VERSION}\\n")
        raise SystemExit(
            int(os.environ.get("SSH_STUB_SUNSHINE_VERSION_RC", "0"))
        )
if command == "sudo" and remote[1:] == [
    "-u",
    "desktop",
    "cat",
    "/home/desktop/.config/sunshine/apps.json",
]:
    emit("SSH_STUB_SUNSHINE_APPS", {SUNSHINE_APPS_OK!r})
    raise SystemExit(
        int(os.environ.get("SSH_STUB_SUNSHINE_APPS_RC", "0"))
    )
'''
        stub_source = SSH_STUB.replace(
            'sys.stderr.write(f"stub ssh: unexpected command {remote!r}\\n")',
            desktop_handlers
            + 'sys.stderr.write(f"stub ssh: unexpected command {remote!r}\\n")',
            1,
        )
        stub = self.bin / "ssh"
        stub.write_text(stub_source, encoding="utf-8")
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
        matches = [
            (match.start(), match.group(1))
            for match in GATE_LINE_PATTERN.finditer(output)
        ]
        return [line for _, line in sorted(matches)]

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
        self.assertEqual(
            variables["workstation_allowed_ports"],
            [
                "22/tcp",
                "47984/tcp",
                "47989/tcp",
                "48010/tcp",
                "47998-48000/udp",
            ],
        )
        self.assertNotIn("47990/tcp", variables["workstation_allowed_ports"])
        self.assertEqual(
            variables["workstation_forbidden_tcp_ports"],
            [111, 631, 3389, 5900, 47990],
        )
        self.assertEqual(variables["workstation_gpu_name"], "RTX 3080")
        self.assertEqual(
            variables["workstation_display_output_name"], "Virtual-workstation"
        )
        self.assertEqual(
            variables["workstation_sunshine_version"], SUNSHINE_VERSION
        )
        self.assertEqual(
            variables["workstation_sunshine_rpm_url"],
            "https://github.com/SunshineStream/Sunshine/releases/download/"
            "v{{ workstation_sunshine_version }}/"
            "Sunshine-{{ workstation_sunshine_version }}-"
            "1.fc{{ workstation_fedora_release }}.x86_64.rpm",
        )
        self.assertEqual(
            variables["workstation_sunshine_rpm_sha256"],
            "a46b83e8c8e6c8fc2e0601464b43e9c3fd2f67907a23b537ea64ff58ba4fadf3",
        )
        self.assertEqual(variables["workstation_sunshine_username"], "sunshine")
        tcp_ports = [
            int(item.split("/")[0])
            for item in variables["workstation_allowed_ports"]
            if re.fullmatch(r"[0-9]+/tcp", item)
        ]
        self.assertEqual(tcp_ports, [22, 47984, 47989, 48010])
        vault_example = VAULT_EXAMPLE.read_text(encoding="utf-8")
        self.assertIn('vault_workstation_mac: "00:00:5E:00:53:01"', vault_example)
        self.assertIn(
            'vault_workstation_sunshine_password: '
            '"replace-with-workstation-sunshine-password"',
            vault_example,
        )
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

    def test_config_playbook_configures_the_virtual_display(self) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        packages = task_by_name(play, "Install the virtual display packages")
        self.assertEqual(
            packages["ansible.builtin.dnf"],
            {"name": ["krfb", "kscreen"], "state": "present"},
        )
        helper = task_by_name(
            play, "Install the virtual display configure helper"
        )
        self.assertEqual(
            helper["ansible.builtin.copy"],
            {
                "src": "{{ playbook_dir }}/../files/workstation-display-configure",
                "dest": "/usr/local/bin/workstation-display-configure",
                "owner": "root",
                "group": "root",
                "mode": "0755",
            },
        )
        self.assertTrue(DISPLAY_HELPER.is_file())
        helper_text = DISPLAY_HELPER.read_text(encoding="utf-8")
        self.assertIn('["kscreen-doctor", "-o"]', helper_text)
        self.assertIn("output.{name}.disable", helper_text)

        directories = task_by_name(
            play, "Create the desktop systemd user directories"
        )
        self.assertEqual(
            directories["ansible.builtin.file"],
            {
                "path": "{{ item }}",
                "state": "directory",
                "owner": "desktop",
                "group": "desktop",
                "mode": "0755",
            },
        )
        self.assertEqual(
            directories["loop"],
            [
                "/home/desktop/.config/systemd",
                "/home/desktop/.config/systemd/user",
                "/home/desktop/.config/systemd/user/graphical-session.target.wants",
            ],
        )

        unit = task_by_name(play, "Write the virtual display user service")
        unit_args = unit["ansible.builtin.copy"]
        self.assertEqual(
            unit_args["dest"],
            "/home/desktop/.config/systemd/user/workstation-display.service",
        )
        self.assertEqual(unit_args["owner"], "desktop")
        self.assertEqual(unit_args["group"], "desktop")
        self.assertEqual(unit_args["mode"], "0644")
        self.assertNotIn("--password", unit_args["content"])
        self.assertEqual(
            [
                line.strip()
                for line in unit_args["content"].splitlines()
                if line.strip()
            ],
            [
                "[Unit]",
                "After=graphical-session.target",
                "PartOf=graphical-session.target",
                "StartLimitIntervalSec=0",
                "[Service]",
                "Type=simple",
                "ExecStart=/usr/bin/krfb-virtualmonitor --name workstation --resolution 1920x1080",
                "ExecStartPost=/usr/local/bin/workstation-display-configure",
                "Restart=always",
                "RestartSec=2",
                "[Install]",
                "WantedBy=graphical-session.target",
            ],
        )

        enable = task_by_name(play, "Enable the virtual display user service")
        self.assertEqual(
            enable["ansible.builtin.file"],
            {
                "src": "../workstation-display.service",
                "dest": "/home/desktop/.config/systemd/user/graphical-session.target.wants/workstation-display.service",
                "state": "link",
                "owner": "desktop",
                "group": "desktop",
            },
        )

        read_uid = task_by_name(play, "Read the desktop user id")
        self.assertEqual(
            read_uid["ansible.builtin.command"]["argv"],
            ["id", "-u", "desktop"],
        )
        self.assertIs(read_uid["changed_when"], False)
        record_uid = task_by_name(play, "Record the desktop user id")
        self.assertIn(
            "workstation_desktop_uid_result",
            str(record_uid["ansible.builtin.set_fact"]["workstation_desktop_uid"]),
        )
        check_bus = task_by_name(
            play, "Check whether the desktop user bus exists"
        )
        self.assertEqual(
            check_bus["ansible.builtin.stat"]["path"],
            "/run/user/{{ workstation_desktop_uid }}/bus",
        )

        user_systemd_tasks = {
            "Reload the desktop systemd user manager": [
                "systemctl",
                "--user",
                "daemon-reload",
            ],
            "Read whether the virtual display service is active": [
                "systemctl",
                "--user",
                "is-active",
                "workstation-display.service",
            ],
            "Start the virtual display user service": [
                "systemctl",
                "--user",
                "start",
                "workstation-display.service",
            ],
        }
        for name, argv in user_systemd_tasks.items():
            task = task_by_name(play, name)
            self.assertEqual(task["ansible.builtin.command"]["argv"], argv)
            self.assertEqual(task["become_user"], "desktop")
            self.assertEqual(
                task["environment"],
                {
                    "XDG_RUNTIME_DIR": "/run/user/{{ workstation_desktop_uid }}",
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{{ workstation_desktop_uid }}/bus",
                },
            )
            self.assertIn(
                "workstation_desktop_bus.stat.exists", str(task["when"])
            )
        reload_task = task_by_name(
            play, "Reload the desktop systemd user manager"
        )
        self.assertIs(reload_task["changed_when"], False)
        active_task = task_by_name(
            play, "Read whether the virtual display service is active"
        )
        self.assertIs(active_task["failed_when"], False)
        self.assertIs(active_task["changed_when"], False)
        start_task = task_by_name(
            play, "Start the virtual display user service"
        )
        self.assertIs(start_task["changed_when"], True)
        self.assertIn(
            "workstation_display_service_state.stdout", str(start_task["when"])
        )
        self.assertIn("!= 'active'", str(start_task["when"]))

        order = [
            task_index(play, name)
            for name in (
                "Set the default systemd target to graphical.target",
                "Install the virtual display packages",
                "Install the virtual display configure helper",
                "Create the desktop systemd user directories",
                "Write the virtual display user service",
                "Enable the virtual display user service",
                "Read the desktop user id",
                "Record the desktop user id",
                "Check whether the desktop user bus exists",
                "Reload the desktop systemd user manager",
                "Read whether the virtual display service is active",
                "Start the virtual display user service",
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_display_configure_helper_disables_only_other_enabled_outputs(
        self,
    ) -> None:
        stub_source = '''#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["KSCREEN_STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")

if args == ["-o"]:
    counter = Path(os.environ["KSCREEN_STUB_COUNTER"])
    count = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    count += 1
    counter.write_text(str(count), encoding="utf-8")
    target_after = int(os.environ.get("KSCREEN_STUB_TARGET_AFTER", "1"))
    if count >= target_after:
        sys.stdout.write(os.environ["KSCREEN_STUB_OUTPUTS"])
    else:
        sys.stdout.write(
            os.environ.get(
                "KSCREEN_STUB_EARLY_OUTPUTS",
                "Output: 1 HDMI-A-1 placeholder\\n\\tdisabled\\n",
            )
        )
    raise SystemExit(int(os.environ.get("KSCREEN_STUB_OUTPUTS_RC", "0")))

raise SystemExit(0)
'''
        stub = self.bin / "kscreen-doctor"
        stub.write_text(stub_source, encoding="utf-8")
        stub.chmod(0o755)

        cases = (
            (
                "only virtual output enabled",
                "Output: 1 Virtual-workstation uuid\n\tenabled\n",
                None,
                1,
                "5",
                [["-o"]],
            ),
            (
                "disables another enabled output",
                (
                    "Output: 1 Virtual-workstation uuid\n\tenabled\n"
                    "Output: 2 HDMI-A-1 uuid2\n\tenabled\n"
                ),
                None,
                1,
                "5",
                [["-o"], ["output.HDMI-A-1.disable"]],
            ),
            (
                "ignores ANSI colors and disabled outputs",
                (
                    "\x1b[01;32mOutput: \x1b[0;0m1 Virtual-workstation uuid\n"
                    "\t\x1b[01;32menabled\x1b[0;0m\n"
                    "\tconnected\n"
                    "\x1b[01;32mOutput: \x1b[0;0m2 HDMI-A-1 uuid2\n"
                    "\t\x1b[01;31mdisabled\x1b[0;0m\n"
                ),
                None,
                1,
                "5",
                [["-o"]],
            ),
            (
                "waits for the virtual output to appear",
                (
                    "Output: 1 Virtual-workstation uuid\n\tenabled\n"
                    "Output: 2 HDMI-A-1 uuid2\n\tenabled\n"
                ),
                "Output: 1 HDMI-A-1 placeholder\n\tdisabled\n",
                2,
                "5",
                [["-o"], ["-o"], ["output.HDMI-A-1.disable"]],
            ),
            (
                "timeout does not disable outputs",
                "Output: 1 HDMI-A-1 uuid\n\tenabled\n",
                None,
                99,
                "0",
                [["-o"]],
            ),
        )
        for label, outputs, early, target_after, timeout, expected_calls in cases:
            with self.subTest(case=label):
                case_dir = self.work / "display-helper-cases" / label.replace(
                    " ", "-"
                )
                case_dir.mkdir(parents=True, exist_ok=True)
                log = case_dir / "calls.jsonl"
                counter = case_dir / "counter"
                environment = os.environ.copy()
                environment.update(
                    {
                        "PATH": f"{self.bin}{os.pathsep}{environment.get('PATH', '')}",
                        "KSCREEN_STUB_LOG": str(log),
                        "KSCREEN_STUB_COUNTER": str(counter),
                        "KSCREEN_STUB_OUTPUTS": outputs,
                        "KSCREEN_STUB_TARGET_AFTER": str(target_after),
                        "WORKSTATION_DISPLAY_CONFIGURE_TIMEOUT": timeout,
                    }
                )
                if early is not None:
                    environment["KSCREEN_STUB_EARLY_OUTPUTS"] = early
                result = subprocess.run(
                    [sys.executable, str(DISPLAY_HELPER)],
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = [
                    json.loads(line)
                    for line in log.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                self.assertEqual(calls, expected_calls)
                self.assertFalse(
                    any(
                        "enable" in " ".join(call)
                        for call in calls
                    )
                )
                if label == "timeout does not disable outputs":
                    self.assertIn("did not appear", result.stderr)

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
            task_index(play, "Report the desktop-session gate"),
            task_index(play, "Report the display gate"),
            task_index(play, "Report the sunshine gate"),
            task_index(play, "Report the idle-sleep gate"),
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
        desktop_sessions: str = '[{"session": "1", "user": "desktop"}]',
        desktop_session_properties: str = (
            "Name=desktop\nType=wayland\nSeat=seat0\nState=active\n"
        ),
        desktop_session_overrides: dict[str, str] | None = None,
        desktop_sessions_rc: str = "0",
        desktop_pgrep_rc: str = "0",
        desktop_uid: str = "1000",
        desktop_uid_rc: str = "0",
        idle_timer: str = "active",
        idle_timer_rc: str = "0",
        idle_service: str | None = None,
        idle_service_rc: str = "0",
        idle_uptime: str | None = None,
        idle_uptime_rc: str = "0",
        display_service: str = "active",
        display_service_rc: str = "0",
        display_outputs: str = DISPLAY_OUTPUTS_OK,
        display_outputs_rc: str = "0",
        sunshine_service: str = "active",
        sunshine_service_rc: str = "0",
        sunshine_version: str = SUNSHINE_VERSION_OUTPUT,
        sunshine_version_rc: str = "0",
        ssh_fail: bool = False,
    ) -> dict[str, str]:
        self.write_ssh_stub()
        idle_uptime_seconds = (
            Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        )
        if idle_service is None:
            idle_timestamp = max(
                1, int((float(idle_uptime_seconds) - 30) * 1_000_000)
            )
            idle_service = (
                "Result=success\n"
                "ExecMainStatus=0\n"
                f"ExecMainExitTimestampMonotonic={idle_timestamp}\n"
            )
        if idle_uptime is None:
            idle_uptime = f"{idle_uptime_seconds} 0.00\n"
        environment = {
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
            "SSH_STUB_LOGINCTL_SESSIONS": desktop_sessions,
            "SSH_STUB_LOGINCTL_SESSIONS_RC": desktop_sessions_rc,
            "SSH_STUB_SESSION_1": desktop_session_properties,
            "SSH_STUB_PGREP_RC": desktop_pgrep_rc,
            "SSH_STUB_DESKTOP_UID": desktop_uid,
            "SSH_STUB_DESKTOP_UID_RC": desktop_uid_rc,
            "SSH_STUB_IDLE_TIMER": idle_timer,
            "SSH_STUB_IDLE_TIMER_RC": idle_timer_rc,
            "SSH_STUB_IDLE_SERVICE": idle_service,
            "SSH_STUB_IDLE_SERVICE_RC": idle_service_rc,
            "SSH_STUB_IDLE_UPTIME": idle_uptime,
            "SSH_STUB_IDLE_UPTIME_RC": idle_uptime_rc,
            "SSH_STUB_DISPLAY_SERVICE": display_service,
            "SSH_STUB_DISPLAY_SERVICE_RC": display_service_rc,
            "SSH_STUB_DISPLAY_OUTPUTS": display_outputs,
            "SSH_STUB_DISPLAY_OUTPUTS_RC": display_outputs_rc,
            "SSH_STUB_SUNSHINE_SERVICE": sunshine_service,
            "SSH_STUB_SUNSHINE_SERVICE_RC": sunshine_service_rc,
            "SSH_STUB_SUNSHINE_VERSION": sunshine_version,
            "SSH_STUB_SUNSHINE_VERSION_RC": sunshine_version_rc,
            "SSH_STUB_FAIL": "1" if ssh_fail else "0",
        }
        for session, properties in (desktop_session_overrides or {}).items():
            environment[
                "SSH_STUB_SESSION_" + session.replace("-", "_").upper()
            ] = properties
        return environment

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
            [
                "ssh: PASS",
                "ports: PASS",
                "wake-armed: PASS",
                "nvidia: PASS",
                "desktop-session: PASS",
                "display: PASS",
                "sunshine: PASS",
                "idle-sleep: PASS",
            ],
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
                "desktop-session: FAIL (no SSH)",
                "display: FAIL (no SSH)",
                "sunshine: FAIL (no SSH)",
                "idle-sleep: FAIL (no SSH)",
            ],
        )
        self.assertIn(
            "Workstation check failed: ssh, ports, wake-armed, nvidia, "
            "desktop-session, display, sunshine, idle-sleep",
            output,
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
        self.assertEqual(gates[4], "desktop-session: PASS")
        self.assertEqual(gates[5], "display: PASS")
        self.assertEqual(gates[6], "sunshine: PASS")
        self.assertEqual(gates[7], "idle-sleep: PASS")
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
                "desktop-session: PASS",
                "display: PASS",
                "sunshine: PASS",
                "idle-sleep: PASS",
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
        self.assertEqual(gates[4], "desktop-session: PASS")
        self.assertEqual(gates[5], "display: PASS")
        self.assertEqual(gates[6], "sunshine: PASS")
        self.assertEqual(gates[7], "idle-sleep: PASS")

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
                self.assertEqual(gates[4], "desktop-session: PASS")
                self.assertEqual(gates[5], "display: PASS")
                self.assertEqual(gates[6], "sunshine: PASS")
                self.assertEqual(gates[7], "idle-sleep: PASS")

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
                    [
                        "ssh: PASS",
                        "ports: PASS",
                        reason,
                        "nvidia: PASS",
                        "desktop-session: PASS",
                        "display: PASS",
                        "sunshine: PASS",
                        "idle-sleep: PASS",
                    ],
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
                        "desktop-session: PASS",
                        "display: PASS",
                        "sunshine: PASS",
                        "idle-sleep: PASS",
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

    def test_idle_sleep_gate_uses_the_ssh_commands(self) -> None:
        play = yaml.safe_load(CHECK.read_text(encoding="utf-8"))[0]
        timer = task_by_name(play, "Read the idle sleep timer state over SSH")
        self.assertIn(
            "'systemctl', 'is-active', 'workstation-idle-sleep.timer'",
            str(timer["ansible.builtin.command"]["argv"]),
        )
        service = task_by_name(
            play, "Read the idle sleep service status over SSH"
        )
        service_argv = str(service["ansible.builtin.command"]["argv"])
        for token in (
            "'systemctl'",
            "'show'",
            "'workstation-idle-sleep.service'",
            "'-p'",
            "'Result'",
            "'ExecMainStatus'",
            "'ExecMainExitTimestampMonotonic'",
        ):
            self.assertIn(token, service_argv)
        uptime = task_by_name(play, "Read the system uptime over SSH")
        self.assertIn(
            "'/proc/uptime'",
            str(uptime["ansible.builtin.command"]["argv"]),
        )
        result = task_by_name(play, "Record the idle-sleep gate result")
        self.assertIn(
            "workstation_idle_sleep_ok", result["ansible.builtin.set_fact"]
        )

    def test_idle_sleep_gate_passes_and_reports_failures(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        rich_rules = rich_rule_for(allowed_port) + "\n"
        uptime_text = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
        recent_timestamp = max(
            1, int((float(uptime_text) - 30) * 1_000_000)
        )

        cases = {
            "timer inactive": (
                {"idle_timer": "inactive\n", "idle_timer_rc": "3"},
                "idle-sleep: FAIL (workstation-idle-sleep.timer is not active)",
            ),
            "service unreadable": (
                {"idle_service_rc": "1"},
                "idle-sleep: FAIL (cannot read idle sleep service status)",
            ),
            "result not success": (
                {
                    "idle_service": (
                        "Result=exit-code\nExecMainStatus=0\n"
                        f"ExecMainExitTimestampMonotonic={recent_timestamp}\n"
                    )
                },
                "idle-sleep: FAIL (idle sleep service result is not success)",
            ),
            "exit status not zero": (
                {
                    "idle_service": (
                        "Result=success\nExecMainStatus=1\n"
                        f"ExecMainExitTimestampMonotonic={recent_timestamp}\n"
                    )
                },
                "idle-sleep: FAIL (idle sleep service exit status is not 0)",
            ),
            "never run": (
                {
                    "idle_service": (
                        "Result=success\nExecMainStatus=0\n"
                        "ExecMainExitTimestampMonotonic=0\n"
                    )
                },
                "idle-sleep: FAIL (idle sleep service has not run yet)",
            ),
            "exit time unreadable": (
                {
                    "idle_service": (
                        "Result=success\nExecMainStatus=0\n"
                    )
                },
                "idle-sleep: FAIL (cannot read idle sleep service exit time)",
            ),
            "run too old": (
                {
                    "idle_service": (
                        "Result=success\nExecMainStatus=0\n"
                        "ExecMainExitTimestampMonotonic=800000000\n"
                    ),
                    "idle_uptime": "1000.00 0.00\n",
                },
                "idle-sleep: FAIL (idle sleep service did not run in the last two minutes)",
            ),
            "exactly two minutes old": (
                {
                    "idle_service": (
                        "Result=success\nExecMainStatus=0\n"
                        "ExecMainExitTimestampMonotonic=880000000\n"
                    ),
                    "idle_uptime": "1000.00 0.00\n",
                },
                "idle-sleep: FAIL (idle sleep service did not run in the last two minutes)",
            ),
            "uptime unreadable": (
                {"idle_uptime_rc": "1"},
                "idle-sleep: FAIL (cannot read system uptime)",
            ),
            "uptime malformed": (
                {"idle_uptime": "not-a-number\n"},
                "idle-sleep: FAIL (cannot read system uptime)",
            ),
        }
        for label, (settings, expected_line) in cases.items():
            with self.subTest(case=label):
                result, gates = self.run_check(
                    allowed_port,
                    [forbidden_port],
                    rich_rules=rich_rules,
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
                        "nvidia: PASS",
                        "desktop-session: PASS",
                        "display: PASS",
                        "sunshine: PASS",
                        expected_line,
                    ],
                )
                self.assertIn("Workstation check failed: idle-sleep", output)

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
        self.assertIn(SUNSHINE_WAIT_HELPER, unique_files)
        self.assertIn(SUNSHINE_STREAM_MODE, unique_files)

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

    def test_config_playbook_creates_the_desktop_account(self) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        packages = task_by_name(play, "Install the KDE Plasma desktop packages")
        self.assertEqual(
            packages["ansible.builtin.dnf"],
            {
                "name": ["@kde-desktop-environment", "plasma-login-manager"],
                "state": "present",
            },
        )
        account = task_by_name(play, "Create the desktop account")
        account_args = account["ansible.builtin.user"]
        self.assertEqual(account_args["name"], "desktop")
        self.assertIs(account_args["password_lock"], True)
        self.assertEqual(account_args["groups"], ["input"])
        self.assertIs(account_args["append"], False)
        self.assertIs(account_args["create_home"], True)
        self.assertEqual(account_args["shell"], "/bin/bash")
        self.assertEqual(account_args["home"], "/home/desktop")
        self.assertEqual(account_args["state"], "present")
        self.assertNotIn("wheel", str(account_args))
        self.assertNotIn("sudo", str(account_args))
        self.assertNotIn("password", account_args)

        sudoers = task_by_name(
            play, "Remove any sudoers entry for the desktop account"
        )
        self.assertEqual(
            sudoers["ansible.builtin.file"],
            {"path": "/etc/sudoers.d/desktop", "state": "absent"},
        )
        sudo_tasks = [
            task
            for task in iter_tasks(play_tasks(play))
            if "/etc/sudoers.d/desktop" in str(task)
        ]
        self.assertEqual(sudo_tasks, [sudoers])

        read_linger = task_by_name(
            play, "Read whether lingering is enabled for the desktop account"
        )
        self.assertEqual(
            read_linger["ansible.builtin.command"]["argv"],
            ["loginctl", "show-user", "desktop", "-p", "Linger", "--value"],
        )
        self.assertIs(read_linger["failed_when"], False)
        self.assertIs(read_linger["changed_when"], False)
        disable_linger = task_by_name(
            play, "Disable lingering for the desktop account"
        )
        self.assertEqual(
            disable_linger["ansible.builtin.command"]["argv"],
            ["loginctl", "disable-linger", "desktop"],
        )
        self.assertIn("workstation_desktop_linger.stdout", str(disable_linger["when"]))
        self.assertIn("!= 'no'", str(disable_linger["when"]))
        self.assertIs(disable_linger["changed_when"], True)

        order = [
            task_index(play, name)
            for name in (
                "Install the KDE Plasma desktop packages",
                "Create the desktop account",
                "Remove any sudoers entry for the desktop account",
                "Read whether lingering is enabled for the desktop account",
                "Disable lingering for the desktop account",
                "Create the desktop configuration directory",
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_config_playbook_configures_plasmalogin_and_kde_keys(self) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        config_dir = task_by_name(play, "Create the desktop configuration directory")
        self.assertEqual(
            config_dir["ansible.builtin.file"],
            {
                "path": "/home/desktop/.config",
                "state": "directory",
                "owner": "desktop",
                "group": "desktop",
                "mode": "0755",
            },
        )

        expected_keys = {
            ("/home/desktop/.config/kscreenlockerrc", "Daemon", "Autolock"): "false",
            ("/home/desktop/.config/kscreenlockerrc", "Daemon", "LockOnResume"): "false",
            (
                "/home/desktop/.config/powerdevilrc",
                "AC][Display",
                "TurnOffDisplayWhenIdle",
            ): "false",
            (
                "/home/desktop/.config/powerdevilrc",
                "AC][Display",
                "DimDisplayWhenIdle",
            ): "false",
            (
                "/home/desktop/.config/powerdevilrc",
                "AC][SuspendAndShutdown",
                "AutoSuspendAction",
            ): "0",
            ("/home/desktop/.config/kwalletrc", "Wallet", "Enabled"): "false",
        }
        ini_tasks = [
            task
            for task in iter_tasks(play_tasks(play))
            if "community.general.ini_file" in task
        ]
        self.assertEqual(len(ini_tasks), 6)
        actual_keys = {}
        rendered_sections = set()
        for task in ini_tasks:
            args = task["community.general.ini_file"]
            self.assertIs(args["no_extra_spaces"], True)
            self.assertIs(args["create"], True)
            self.assertEqual(args["owner"], "desktop")
            self.assertEqual(args["group"], "desktop")
            self.assertEqual(args["mode"], "0644")
            actual_keys[(args["path"], args["section"], args["option"])] = args["value"]
            rendered_sections.add("[" + args["section"] + "]")
        self.assertEqual(actual_keys, expected_keys)
        self.assertEqual(
            sorted(rendered_sections),
            ["[AC][Display]", "[AC][SuspendAndShutdown]", "[Daemon]", "[Wallet]"],
        )
        for task in iter_tasks(play_tasks(play)):
            for module in (
                "ansible.builtin.copy",
                "ansible.builtin.template",
                "ansible.builtin.lineinfile",
            ):
                if module in task:
                    self.assertNotRegex(
                        str(task[module]),
                        r"kscreenlockerrc|powerdevilrc|kwalletrc",
                        str(task.get("name")),
                    )

        plm_dir = task_by_name(
            play, "Create the Plasma Login Manager configuration directory"
        )
        self.assertEqual(
            plm_dir["ansible.builtin.file"],
            {
                "path": "/etc/plasmalogin.conf.d",
                "state": "directory",
                "owner": "root",
                "group": "root",
                "mode": "0755",
            },
        )
        autologin = task_by_name(
            play, "Write the Plasma Login Manager autologin configuration"
        )
        copy_args = autologin["ansible.builtin.copy"]
        self.assertEqual(
            copy_args["dest"],
            "/etc/plasmalogin.conf.d/workstation-autologin.conf",
        )
        self.assertEqual(copy_args["owner"], "root")
        self.assertEqual(copy_args["group"], "root")
        self.assertEqual(copy_args["mode"], "0644")
        self.assertEqual(
            [line.strip() for line in copy_args["content"].splitlines() if line.strip()],
            [
                "[Autologin]",
                "User=desktop",
                "Session=plasma.desktop",
                "Relogin=true",
            ],
        )

        sddm_check = task_by_name(play, "Check whether SDDM is installed")
        self.assertEqual(
            sddm_check["ansible.builtin.command"]["argv"],
            ["systemctl", "cat", "sddm.service"],
        )
        self.assertIs(sddm_check["failed_when"], False)
        self.assertIs(sddm_check["changed_when"], False)
        sddm_stop = task_by_name(play, "Stop and disable SDDM when it is installed")
        self.assertEqual(
            sddm_stop["ansible.builtin.systemd_service"],
            {"name": "sddm.service", "state": "stopped", "enabled": False},
        )
        self.assertIn("workstation_sddm_unit.rc", str(sddm_stop["when"]))

        alias = task_by_name(play, "Read the display manager alias")
        self.assertEqual(
            alias["ansible.builtin.stat"]["path"],
            "/etc/systemd/system/display-manager.service",
        )
        enable_alias = task_by_name(
            play, "Point the display manager alias at Plasma Login Manager"
        )
        self.assertEqual(
            enable_alias["ansible.builtin.command"]["argv"],
            ["systemctl", "enable", "--force", "plasmalogin.service"],
        )
        self.assertIn(
            "workstation_display_manager_alias", str(enable_alias["when"])
        )
        self.assertIn("plasmalogin.service", str(enable_alias["when"]))
        self.assertIs(enable_alias["changed_when"], True)
        plasmalogin = task_by_name(play, "Enable and start Plasma Login Manager")
        self.assertEqual(
            plasmalogin["ansible.builtin.systemd_service"],
            {"name": "plasmalogin.service", "enabled": True, "state": "started"},
        )

        get_default = task_by_name(play, "Read the default systemd target")
        self.assertEqual(
            get_default["ansible.builtin.command"]["argv"],
            ["systemctl", "get-default"],
        )
        self.assertIs(get_default["changed_when"], False)
        set_default = task_by_name(
            play, "Set the default systemd target to graphical.target"
        )
        self.assertEqual(
            set_default["ansible.builtin.command"]["argv"],
            ["systemctl", "set-default", "graphical.target"],
        )
        self.assertIn("graphical.target", str(set_default["when"]))
        self.assertIs(set_default["changed_when"], True)

        order = [
            task_index(play, name)
            for name in (
                "Create the desktop configuration directory",
                "Disable screen locking in kscreenlockerrc",
                "Keep the screen unlocked on resume in kscreenlockerrc",
                "Keep the display on when idle in powerdevilrc",
                "Disable display dimming when idle in powerdevilrc",
                "Disable automatic suspend in powerdevilrc",
                "Disable KWallet in kwalletrc",
                "Create the Plasma Login Manager configuration directory",
                "Write the Plasma Login Manager autologin configuration",
                "Check whether SDDM is installed",
                "Stop and disable SDDM when it is installed",
                "Read the display manager alias",
                "Point the display manager alias at Plasma Login Manager",
                "Enable and start Plasma Login Manager",
                "Read the default systemd target",
                "Set the default systemd target to graphical.target",
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_config_playbook_desktop_commands_are_conditional_and_idempotent(
        self,
    ) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        for task in iter_tasks(play_tasks(play)):
            self.assertNotIn("ansible.builtin.shell", task, task.get("name"))
            if "ansible.builtin.command" in task:
                if task.get("changed_when") is True:
                    self.assertIn("when", task, task.get("name"))
                else:
                    self.assertIs(task.get("changed_when"), False, task.get("name"))

        stub_source = '''#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

program = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["DESKTOP_STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps([program, *args]) + "\\n")

if program == "loginctl" and args == ["show-user", "desktop", "-p", "Linger", "--value"]:
    sys.stdout.write(os.environ.get("STUB_LINGER", "no") + "\\n")
    raise SystemExit(0)
if program == "loginctl" and args == ["disable-linger", "desktop"]:
    raise SystemExit(0)
if program == "systemctl" and args == ["get-default"]:
    sys.stdout.write(os.environ.get("STUB_TARGET", "graphical.target") + "\\n")
    raise SystemExit(0)
if program == "systemctl" and args == ["set-default", "graphical.target"]:
    raise SystemExit(0)
sys.stderr.write(f"stub {program}: unexpected arguments {args!r}\\n")
raise SystemExit(2)
'''
        for name in ("loginctl", "systemctl"):
            stub = self.bin / name
            stub.write_text(stub_source, encoding="utf-8")
            stub.chmod(0o755)

        names = (
            "Read whether lingering is enabled for the desktop account",
            "Disable lingering for the desktop account",
            "Read the default systemd target",
            "Set the default systemd target to graphical.target",
        )
        tasks = [copy.deepcopy(task_by_name(play, name)) for name in names]
        directory = self.work / "desktop-subsets"
        directory.mkdir()
        playbook = directory / "desktop.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "tasks": tasks,
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        log = directory / "calls.jsonl"

        first = self.run_playbook(
            playbook,
            environment_extra={
                "DESKTOP_STUB_LOG": str(log),
                "STUB_LINGER": "yes",
                "STUB_TARGET": "multi-user.target",
            },
        )
        first_output = first.stdout + first.stderr
        self.assertEqual(first.returncode, 0, first_output)
        self.assertRegex(first_output, r"changed=2")
        first_calls = [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertIn(["loginctl", "disable-linger", "desktop"], first_calls)
        self.assertIn(["systemctl", "set-default", "graphical.target"], first_calls)

        log.write_text("", encoding="utf-8")
        second = self.run_playbook(
            playbook,
            environment_extra={
                "DESKTOP_STUB_LOG": str(log),
                "STUB_LINGER": "no",
                "STUB_TARGET": "graphical.target",
            },
        )
        second_output = second.stdout + second.stderr
        self.assertEqual(second.returncode, 0, second_output)
        self.assertRegex(second_output, r"changed=0")
        self.assertRegex(second_output, r"failed=0")
        second_calls = [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertNotIn(["loginctl", "disable-linger", "desktop"], second_calls)
        self.assertNotIn(
            ["systemctl", "set-default", "graphical.target"], second_calls
        )

    def test_desktop_session_gate_passes_and_reports_failures(self) -> None:
        play = yaml.safe_load(CHECK.read_text(encoding="utf-8"))[0]
        list_sessions = task_by_name(play, "Read the loginctl sessions over SSH")
        self.assertIn(
            "'loginctl', 'list-sessions', '--json=short'",
            str(list_sessions["ansible.builtin.command"]["argv"]),
        )
        show_session = task_by_name(
            play, "Read each login session's properties over SSH"
        )
        self.assertIn(
            "'loginctl', 'show-session', item, '-p', 'Name', '-p', 'Type', "
            "'-p', 'Seat', '-p', 'State'",
            str(show_session["ansible.builtin.command"]["argv"]),
        )
        pgrep = task_by_name(
            play, "Read whether kwin_wayland runs as desktop over SSH"
        )
        self.assertIn(
            "'pgrep', '-u', 'desktop', '-x', 'kwin_wayland'",
            str(pgrep["ansible.builtin.command"]["argv"]),
        )

        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        rich_rules = rich_rule_for(allowed_port) + "\n"

        result, gates = self.run_check(
            allowed_port,
            [forbidden_port],
            rich_rules=rich_rules,
            desktop_sessions=(
                '[{"session": "1", "user": "justin"}, '
                '{"session": "2", "user": "desktop"}]'
            ),
            desktop_session_overrides={
                "1": "Name=justin\nType=tty\nSeat=seat0\nState=active\n",
                "2": "Name=desktop\nType=wayland\nSeat=seat0\nState=active\n",
            },
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            gates,
            [
                "ssh: PASS",
                "ports: PASS",
                "wake-armed: PASS",
                "nvidia: PASS",
                "desktop-session: PASS",
                "display: PASS",
                "sunshine: PASS",
                "idle-sleep: PASS",
            ],
        )
        calls = self.ssh_calls()
        self.assertTrue(
            any(
                "loginctl" in call
                and "list-sessions" in call
                and "--json=short" in call
                for call in calls
            )
        )
        self.assertTrue(
            any("loginctl" in call and "show-session" in call and "1" in call for call in calls)
        )
        self.assertTrue(
            any("loginctl" in call and "show-session" in call and "2" in call for call in calls)
        )
        self.assertTrue(
            any(
                "pgrep" in call
                and "desktop" in call
                and "kwin_wayland" in call
                for call in calls
            )
        )

        cases = {
            "no session": (
                {"desktop_sessions": "[]"},
                "desktop-session: FAIL (no desktop session)",
            ),
            "transaction fails": (
                {"desktop_sessions_rc": "1"},
                "desktop-session: FAIL (cannot read sessions)",
            ),
            "malformed session list": (
                {"desktop_sessions": "not json"},
                "desktop-session: FAIL (cannot read sessions)",
            ),
            "wrong user": (
                {
                    "desktop_session_properties": (
                        "Name=justin\nType=wayland\nSeat=seat0\nState=active\n"
                    )
                },
                "desktop-session: FAIL (no desktop session)",
            ),
            "wrong type": (
                {
                    "desktop_session_properties": (
                        "Name=desktop\nType=x11\nSeat=seat0\nState=active\n"
                    )
                },
                "desktop-session: FAIL (desktop session is not Wayland)",
            ),
            "wrong seat": (
                {
                    "desktop_session_properties": (
                        "Name=desktop\nType=wayland\nSeat=seat1\nState=active\n"
                    )
                },
                "desktop-session: FAIL (desktop session is not on seat0)",
            ),
            "inactive": (
                {
                    "desktop_session_properties": (
                        "Name=desktop\nType=wayland\nSeat=seat0\nState=online\n"
                    )
                },
                "desktop-session: FAIL (desktop session is not active)",
            ),
            "kwin_wayland not running": (
                {"desktop_pgrep_rc": "1"},
                "desktop-session: FAIL (kwin_wayland is not running as desktop)",
            ),
        }
        for label, (settings, expected_line) in cases.items():
            with self.subTest(case=label):
                result, gates = self.run_check(
                    allowed_port,
                    [forbidden_port],
                    rich_rules=rich_rules,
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
                        "nvidia: PASS",
                        expected_line,
                        "display: PASS",
                        "sunshine: PASS",
                        "idle-sleep: PASS",
                    ],
                )
                self.assertIn("Workstation check failed: desktop-session", output)

    def test_display_gate_uses_the_ssh_commands(self) -> None:
        play = yaml.safe_load(CHECK.read_text(encoding="utf-8"))[0]
        uid = task_by_name(play, "Read the desktop user id over SSH")
        self.assertEqual(
            str(uid["ansible.builtin.command"]["argv"]),
            "{{ workstation_ssh_options + [workstation_ssh_target, 'id', '-u', 'desktop'] }}",
        )
        service = task_by_name(
            play, "Read the virtual display service state over SSH"
        )
        service_argv = str(service["ansible.builtin.command"]["argv"])
        for token in (
            "workstation_ssh_options",
            "'sudo'",
            "'-u'",
            "'desktop'",
            "'env'",
            "XDG_RUNTIME_DIR=/run/user/",
            "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/",
            "'systemctl'",
            "'--user'",
            "'is-active'",
            "'workstation-display.service'",
        ):
            self.assertIn(token, service_argv)
        outputs = task_by_name(play, "Read the KScreen outputs over SSH")
        outputs_argv = str(outputs["ansible.builtin.command"]["argv"])
        for token in (
            "workstation_ssh_options",
            "'sudo'",
            "'-u'",
            "'desktop'",
            "'env'",
            "XDG_RUNTIME_DIR=/run/user/",
            "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/",
            "WAYLAND_DISPLAY=wayland-0",
            "'kscreen-doctor'",
            "'-o'",
        ):
            self.assertIn(token, outputs_argv)
        missing = task_by_name(play, "Record a missing virtual output reason")
        self.assertIn(
            "workstation_display_output_name",
            str(missing["ansible.builtin.set_fact"]),
        )
        result = task_by_name(play, "Record the display gate result")
        self.assertIn(
            "workstation_display_ok",
            result["ansible.builtin.set_fact"],
        )

    def test_display_gate_passes_and_reports_failures(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        rich_rules = rich_rule_for(allowed_port) + "\n"

        result, gates = self.run_check(
            allowed_port, [forbidden_port], rich_rules=rich_rules
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            gates,
            [
                "ssh: PASS",
                "ports: PASS",
                "wake-armed: PASS",
                "nvidia: PASS",
                "desktop-session: PASS",
                "display: PASS",
                "sunshine: PASS",
                "idle-sleep: PASS",
            ],
        )
        calls = self.ssh_calls()
        self.assertTrue(
            any(
                "sudo" in call
                and "XDG_RUNTIME_DIR=/run/user/1000" in call
                and "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus" in call
                and "systemctl" in call
                and "is-active" in call
                and "workstation-display.service" in call
                for call in calls
            )
        )
        self.assertTrue(
            any(
                "sudo" in call
                and "WAYLAND_DISPLAY=wayland-0" in call
                and "kscreen-doctor" in call
                and "-o" in call
                for call in calls
            )
        )

        colored_outputs = (
            "\x1b[01;32mOutput: \x1b[0;0m1 Virtual-workstation uuid\n"
            "\t\x1b[01;32menabled\x1b[0;0m\n"
            "\tconnected\n"
        )
        colored_result, colored_gates = self.run_check(
            allowed_port,
            [forbidden_port],
            rich_rules=rich_rules,
            display_outputs=colored_outputs,
        )
        colored_stdout = colored_result.stdout + colored_result.stderr
        self.assertEqual(colored_result.returncode, 0, colored_stdout)
        self.assertEqual(
            colored_gates[-3:],
            ["display: PASS", "sunshine: PASS", "idle-sleep: PASS"],
        )

        cases = {
            "service inactive": (
                {"display_service": "inactive\n", "display_service_rc": "3"},
                "display: FAIL (workstation-display.service is not active)",
            ),
            "output missing": (
                {
                    "display_outputs": (
                        "Output: 1 HDMI-A-1 uuid\n\tenabled\n"
                    )
                },
                "display: FAIL (output Virtual-workstation missing; "
                "other output(s) enabled: HDMI-A-1)",
            ),
            "other output enabled": (
                {
                    "display_outputs": (
                        "Output: 1 Virtual-workstation uuid\n\tenabled\n"
                        "Output: 2 HDMI-A-1 uuid2\n\tenabled\n"
                    )
                },
                "display: FAIL (other output(s) enabled: HDMI-A-1)",
            ),
            "virtual output disabled": (
                {
                    "display_outputs": (
                        "Output: 1 Virtual-workstation uuid\n\tdisabled\n"
                    )
                },
                "display: FAIL (output Virtual-workstation is not enabled)",
            ),
            "outputs unreadable": (
                {"display_outputs": "", "display_outputs_rc": "1"},
                "display: FAIL (cannot read display outputs)",
            ),
            "desktop user id unreadable": (
                {"desktop_uid": "", "desktop_uid_rc": "1"},
                "display: FAIL (cannot read desktop user id)",
            ),
        }
        for label, (settings, expected_line) in cases.items():
            with self.subTest(case=label):
                result, gates = self.run_check(
                    allowed_port,
                    [forbidden_port],
                    rich_rules=rich_rules,
                    **settings,
                )
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                sunshine_line = (
                    "sunshine: FAIL (cannot read desktop user id)"
                    if label == "desktop user id unreadable"
                    else "sunshine: PASS"
                )
                self.assertEqual(
                    gates,
                    [
                        "ssh: PASS",
                        "ports: PASS",
                        "wake-armed: PASS",
                        "nvidia: PASS",
                        "desktop-session: PASS",
                        expected_line,
                        sunshine_line,
                        "idle-sleep: PASS",
                    ],
                )
                if label == "desktop user id unreadable":
                    self.assertIn(
                        "Workstation check failed: display, sunshine", output
                    )
                else:
                    self.assertIn("Workstation check failed: display", output)

    def test_stream_mode_script_sets_mode_and_scale(self) -> None:
        stub_source = '''#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["KSCREEN_STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")
raise SystemExit(int(os.environ.get("KSCREEN_STUB_RC", "0")))
'''
        stub = self.bin / "kscreen-doctor"
        stub.write_text(stub_source, encoding="utf-8")
        stub.chmod(0o755)
        valid_cases = (
            (
                "1920x1080",
                {"SUNSHINE_CLIENT_WIDTH": "1920", "SUNSHINE_CLIENT_HEIGHT": "1080", "SUNSHINE_CLIENT_FPS": "60"},
                [
                    ["output.Virtual-workstation.addCustomMode.1920.1080.60000.full"],
                    ["output.Virtual-workstation.mode.1920x1080@60"],
                    ["output.Virtual-workstation.scale.1"],
                ],
            ),
            (
                "2560x1600",
                {"SUNSHINE_CLIENT_WIDTH": "2560", "SUNSHINE_CLIENT_HEIGHT": "1600", "SUNSHINE_CLIENT_FPS": "60"},
                [
                    ["output.Virtual-workstation.addCustomMode.2560.1600.60000.full"],
                    ["output.Virtual-workstation.mode.2560x1600@60"],
                    ["output.Virtual-workstation.scale.2"],
                ],
            ),
            (
                "3440x1440",
                {"SUNSHINE_CLIENT_WIDTH": "3440", "SUNSHINE_CLIENT_HEIGHT": "1440", "SUNSHINE_CLIENT_FPS": "60"},
                [
                    ["output.Virtual-workstation.addCustomMode.3440.1440.60000.full"],
                    ["output.Virtual-workstation.mode.3440x1440@60"],
                    ["output.Virtual-workstation.scale.1"],
                ],
            ),
        )
        invalid_cases = (
            ("empty width", {"SUNSHINE_CLIENT_WIDTH": "", "SUNSHINE_CLIENT_HEIGHT": "1080", "SUNSHINE_CLIENT_FPS": "60"}),
            ("non-numeric height", {"SUNSHINE_CLIENT_WIDTH": "1920", "SUNSHINE_CLIENT_HEIGHT": "abc", "SUNSHINE_CLIENT_FPS": "60"}),
            ("zero width", {"SUNSHINE_CLIENT_WIDTH": "0", "SUNSHINE_CLIENT_HEIGHT": "1080", "SUNSHINE_CLIENT_FPS": "60"}),
            ("negative height", {"SUNSHINE_CLIENT_WIDTH": "1920", "SUNSHINE_CLIENT_HEIGHT": "-1080", "SUNSHINE_CLIENT_FPS": "60"}),
            ("decimal width", {"SUNSHINE_CLIENT_WIDTH": "1920.5", "SUNSHINE_CLIENT_HEIGHT": "1080", "SUNSHINE_CLIENT_FPS": "60"}),
            ("decimal fps", {"SUNSHINE_CLIENT_WIDTH": "1920", "SUNSHINE_CLIENT_HEIGHT": "1080", "SUNSHINE_CLIENT_FPS": "59.94"}),
            ("missing fps", {"SUNSHINE_CLIENT_WIDTH": "1920", "SUNSHINE_CLIENT_HEIGHT": "1080"}),
        )
        cases = [
            (label, values, 0, expected)
            for label, values, expected in valid_cases
        ] + [
            (label, values, 2, [])
            for label, values in invalid_cases
        ]
        for label, values, expected_rc, expected_calls in cases:
            with self.subTest(case=label):
                case_dir = self.work / "stream-mode-cases" / label.replace(" ", "-")
                case_dir.mkdir(parents=True, exist_ok=True)
                log = case_dir / "calls.jsonl"
                environment = os.environ.copy()
                for name in (
                    "SUNSHINE_CLIENT_WIDTH",
                    "SUNSHINE_CLIENT_HEIGHT",
                    "SUNSHINE_CLIENT_FPS",
                    "WORKSTATION_DISPLAY_OUTPUT",
                ):
                    environment.pop(name, None)
                environment.update(values)
                environment.update(
                    {
                        "PATH": f"{self.bin}{os.pathsep}{environment.get('PATH', '')}",
                        "KSCREEN_STUB_LOG": str(log),
                    }
                )
                result = subprocess.run(
                    [sys.executable, str(SUNSHINE_STREAM_MODE)],
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, expected_rc, result.stderr)
                calls = []
                if log.exists():
                    calls = [
                        json.loads(line)
                        for line in log.read_text(encoding="utf-8").splitlines()
                        if line.strip()
                    ]
                self.assertEqual(calls, expected_calls)
                if expected_rc:
                    self.assertFalse(log.exists())

    def test_wait_for_display_helper_waits_for_the_virtual_output(self) -> None:
        stub_source = '''#!/usr/bin/env python3
import os
import sys

sys.stdout.write(os.environ.get("KSCREEN_STUB_OUTPUTS", ""))
raise SystemExit(int(os.environ.get("KSCREEN_STUB_RC", "0")))
'''
        stub = self.bin / "kscreen-doctor"
        stub.write_text(stub_source, encoding="utf-8")
        stub.chmod(0o755)
        base_environment = os.environ.copy()
        base_environment.update(
            {
                "PATH": f"{self.bin}{os.pathsep}{base_environment.get('PATH', '')}",
            }
        )
        success_environment = base_environment.copy()
        success_environment.update(
            {
                "KSCREEN_STUB_OUTPUTS": DISPLAY_OUTPUTS_OK,
                "WORKSTATION_WAIT_FOR_DISPLAY_TIMEOUT": "5",
            }
        )
        success = subprocess.run(
            [sys.executable, str(SUNSHINE_WAIT_HELPER)],
            env=success_environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(success.returncode, 0, success.stderr)

        timeout_environment = base_environment.copy()
        timeout_environment.update(
            {
                "KSCREEN_STUB_OUTPUTS": "Output: 1 HDMI-A-1 uuid\n\tenabled\n",
                "WORKSTATION_WAIT_FOR_DISPLAY_TIMEOUT": "0",
            }
        )
        timeout = subprocess.run(
            [sys.executable, str(SUNSHINE_WAIT_HELPER)],
            env=timeout_environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertNotEqual(timeout.returncode, 0)
        self.assertIn("did not appear", timeout.stderr)

    def test_config_playbook_installs_and_configures_sunshine(self) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        download = task_by_name(play, "Download the pinned Sunshine RPM")
        self.assertEqual(
            download["ansible.builtin.get_url"],
            {
                "url": "{{ workstation_sunshine_rpm_url }}",
                "dest": "/var/tmp/Sunshine-{{ workstation_sunshine_version }}-1.fc{{ workstation_fedora_release }}.x86_64.rpm",
                "checksum": "sha256:{{ workstation_sunshine_rpm_sha256 }}",
                "owner": "root",
                "group": "root",
                "mode": "0644",
            },
        )
        install = task_by_name(play, "Install the Sunshine RPM")
        self.assertEqual(
            install["ansible.builtin.dnf"],
            {
                "name": "/var/tmp/Sunshine-{{ workstation_sunshine_version }}-1.fc{{ workstation_fedora_release }}.x86_64.rpm",
                "state": "present",
                "disable_gpg_check": True,
            },
        )
        self.assertLess(
            task_index(play, "Download the pinned Sunshine RPM"),
            task_index(play, "Install the Sunshine RPM"),
        )

        for task_name, source_name, dest in (
            (
                "Install the Sunshine wait-for-display helper",
                "workstation-wait-for-display",
                "/usr/local/bin/workstation-wait-for-display",
            ),
            (
                "Install the Sunshine stream mode script",
                "workstation-stream-mode",
                "/usr/local/bin/workstation-stream-mode",
            ),
        ):
            task = task_by_name(play, task_name)
            self.assertEqual(
                task["ansible.builtin.copy"],
                {
                    "src": f"{{{{ playbook_dir }}}}/../files/{source_name}",
                    "dest": dest,
                    "owner": "root",
                    "group": "root",
                    "mode": "0755",
                },
            )
        self.assertTrue(SUNSHINE_WAIT_HELPER.is_file())
        self.assertTrue(SUNSHINE_STREAM_MODE.is_file())
        self.assertTrue(os.access(SUNSHINE_WAIT_HELPER, os.X_OK))
        self.assertTrue(os.access(SUNSHINE_STREAM_MODE, os.X_OK))
        wait_source = SUNSHINE_WAIT_HELPER.read_text(encoding="utf-8")
        for token in ("kscreen-doctor", "Virtual-workstation", '"60"'):
            self.assertIn(token, wait_source)
        mode_source = SUNSHINE_STREAM_MODE.read_text(encoding="utf-8")
        for token in (
            "SUNSHINE_CLIENT_WIDTH",
            "SUNSHINE_CLIENT_HEIGHT",
            "SUNSHINE_CLIENT_FPS",
            "addCustomMode",
            "scale",
        ):
            self.assertIn(token, mode_source)

        directories = task_by_name(play, "Create the Sunshine user directories")
        self.assertEqual(
            directories["ansible.builtin.file"],
            {
                "path": "{{ item }}",
                "state": "directory",
                "owner": "desktop",
                "group": "desktop",
                "mode": "0755",
            },
        )
        self.assertEqual(
            directories["loop"],
            [
                "/home/desktop/.config/systemd/user/app-dev.lizardbyte.app.Sunshine.service.d",
                "/home/desktop/.config/sunshine",
            ],
        )

        dropin = task_by_name(play, "Write the Sunshine user service drop-in")
        dropin_args = dropin["ansible.builtin.copy"]
        self.assertEqual(
            dropin_args["dest"],
            "/home/desktop/.config/systemd/user/app-dev.lizardbyte.app.Sunshine.service.d/workstation.conf",
        )
        self.assertEqual(dropin_args["owner"], "desktop")
        self.assertEqual(dropin_args["group"], "desktop")
        self.assertEqual(dropin_args["mode"], "0644")
        self.assertEqual(
            [line.strip() for line in dropin_args["content"].splitlines() if line.strip()],
            [
                "[Unit]",
                "After=workstation-display.service",
                "Wants=workstation-display.service",
                "[Service]",
                "Restart=on-failure",
                "RestartSec=5",
                "ExecStartPre=/usr/local/bin/workstation-wait-for-display",
                "Environment=WORKSTATION_DISPLAY_OUTPUT={{ workstation_display_output_name }}",
            ],
        )

        enable = task_by_name(play, "Enable the Sunshine user service")
        self.assertEqual(
            enable["ansible.builtin.file"],
            {
                "src": "/usr/lib/systemd/user/app-dev.lizardbyte.app.Sunshine.service",
                "dest": "/home/desktop/.config/systemd/user/graphical-session.target.wants/app-dev.lizardbyte.app.Sunshine.service",
                "state": "link",
                "owner": "desktop",
                "group": "desktop",
            },
        )

        config = task_by_name(play, "Write the Sunshine configuration")
        config_args = config["ansible.builtin.copy"]
        self.assertEqual(
            config_args["dest"], "/home/desktop/.config/sunshine/sunshine.conf"
        )
        self.assertEqual(config_args["owner"], "desktop")
        self.assertEqual(config_args["group"], "desktop")
        self.assertEqual(config_args["mode"], "0644")
        self.assertEqual(
            [line.strip() for line in config_args["content"].splitlines() if line.strip()],
            [
                "capture = kwin",
                "encoder = nvenc",
                "output_name = {{ workstation_display_output_name }}",
                'global_prep_cmd = [{"do":"/usr/local/bin/workstation-stream-mode","undo":""}]',
            ],
        )

        apps = task_by_name(play, "Write the Sunshine applications")
        apps_args = apps["ansible.builtin.copy"]
        self.assertEqual(
            apps_args["dest"], "/home/desktop/.config/sunshine/apps.json"
        )
        self.assertEqual(apps_args["owner"], "desktop")
        self.assertEqual(apps_args["group"], "desktop")
        self.assertEqual(apps_args["mode"], "0644")
        apps_data = json.loads(apps_args["content"])
        self.assertEqual(
            apps_data,
            {
                "apps": [
                    {"name": "Desktop", "image-path": "desktop.png"},
                    {
                        "name": "Steam Big Picture",
                        "image-path": "steam.png",
                        "detached": ["setsid steam steam://open/bigpicture"],
                        "prep-cmd": [
                            {
                                "do": "",
                                "undo": "setsid steam steam://close/bigpicture",
                            }
                        ],
                    },
                ]
            },
        )

        digest = task_by_name(play, "Record the Sunshine credentials digest")
        digest_args = digest["ansible.builtin.copy"]
        self.assertEqual(
            digest_args["dest"],
            "/home/desktop/.config/sunshine/.workstation-credentials-sha256",
        )
        self.assertEqual(digest_args["owner"], "desktop")
        self.assertEqual(digest_args["group"], "desktop")
        self.assertEqual(digest_args["mode"], "0600")
        digest_content = str(digest_args["content"])
        self.assertIn("workstation_sunshine_username", digest_content)
        self.assertIn("vault_workstation_sunshine_password", digest_content)
        self.assertIn("hash('sha256')", digest_content)
        self.assertIs(digest["no_log"], True)

        credentials = task_by_name(
            play, "Set the Sunshine administration credentials"
        )
        self.assertEqual(
            credentials["ansible.builtin.command"]["argv"],
            [
                "sunshine",
                "--creds",
                "{{ workstation_sunshine_username }}",
                "{{ vault_workstation_sunshine_password }}",
            ],
        )
        self.assertEqual(credentials["become_user"], "desktop")
        self.assertIs(credentials["no_log"], True)
        self.assertIs(credentials["changed_when"], False)
        secret_tasks = [
            task
            for task in iter_tasks(play_tasks(play))
            if "vault_workstation_sunshine_password" in str(task)
        ]
        self.assertEqual(secret_tasks, [digest, credentials])
        for task in secret_tasks:
            self.assertIs(task.get("no_log"), True)

        expected_environment = {
            "XDG_RUNTIME_DIR": "/run/user/{{ workstation_desktop_uid }}",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{{ workstation_desktop_uid }}/bus",
        }
        reload = task_by_name(
            play, "Reload the desktop systemd user manager for Sunshine"
        )
        self.assertEqual(
            reload["ansible.builtin.command"]["argv"],
            ["systemctl", "--user", "daemon-reload"],
        )
        self.assertEqual(reload["become_user"], "desktop")
        self.assertEqual(reload["environment"], expected_environment)
        self.assertIs(reload["changed_when"], False)
        self.assertIn("workstation_desktop_bus.stat.exists", str(reload["when"]))

        read_active = task_by_name(
            play, "Read whether the Sunshine user service is active"
        )
        self.assertEqual(
            read_active["ansible.builtin.command"]["argv"],
            [
                "systemctl",
                "--user",
                "is-active",
                "app-dev.lizardbyte.app.Sunshine.service",
            ],
        )
        self.assertEqual(read_active["become_user"], "desktop")
        self.assertEqual(read_active["environment"], expected_environment)
        self.assertIs(read_active["failed_when"], False)
        self.assertIs(read_active["changed_when"], False)
        self.assertIn(
            "workstation_desktop_bus.stat.exists", str(read_active["when"])
        )

        restart = task_by_name(play, "Start or restart the Sunshine user service")
        restart_argv = restart["ansible.builtin.command"]["argv"]
        self.assertEqual(restart_argv[0:2], ["systemctl", "--user"])
        self.assertEqual(restart_argv[3], "app-dev.lizardbyte.app.Sunshine.service")
        self.assertIn("start", str(restart_argv[2]))
        self.assertIn("restart", str(restart_argv[2]))
        self.assertEqual(restart["become_user"], "desktop")
        self.assertEqual(restart["environment"], expected_environment)
        self.assertIs(restart["changed_when"], True)
        restart_when = str(restart["when"])
        for token in (
            "workstation_desktop_bus.stat.exists",
            "workstation_sunshine_config_result",
            "workstation_sunshine_apps_result",
            "workstation_sunshine_credentials_digest_result",
            "workstation_sunshine_service_state",
        ):
            self.assertIn(token, restart_when)

        order = [
            task_index(play, name)
            for name in (
                "Start the virtual display user service",
                "Download the pinned Sunshine RPM",
                "Install the Sunshine RPM",
                "Install Steam",
                "Install the Sunshine wait-for-display helper",
                "Install the Sunshine stream mode script",
                "Create the Sunshine user directories",
                "Write the Sunshine user service drop-in",
                "Enable the Sunshine user service",
                "Write the Sunshine configuration",
                "Write the Sunshine applications",
                "Record the Sunshine credentials digest",
                "Set the Sunshine administration credentials",
                "Reload the desktop systemd user manager for Sunshine",
                "Read whether the Sunshine user service is active",
                "Start or restart the Sunshine user service",
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_steam_is_installed_and_apps_json_has_two_apps(self) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        steam = task_by_name(play, "Install Steam")
        self.assertEqual(
            steam["ansible.builtin.dnf"],
            {"name": "steam", "state": "present"},
        )
        self.assertGreater(
            task_index(play, "Install Steam"),
            task_index(play, "Install the RPM Fusion free and nonfree release packages"),
        )
        self.assertGreater(
            task_index(play, "Install Steam"),
            task_index(play, "Install the Sunshine RPM"),
        )
        self.assertLess(
            task_index(play, "Install Steam"),
            task_index(play, "Install the Sunshine wait-for-display helper"),
        )

        dnf_packages: list[str] = []
        for task in iter_tasks(play_tasks(play)):
            if "ansible.builtin.dnf" not in task:
                continue
            name = task["ansible.builtin.dnf"].get("name")
            dnf_packages.extend([str(item) for item in (name if isinstance(name, list) else [name])])
        self.assertEqual(
            sorted(dnf_packages),
            sorted(
                [
                    "firewalld",
                    "distribution-gpg-keys",
                    "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-{{ workstation_fedora_release }}.noarch.rpm",
                    "https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-{{ workstation_fedora_release }}.noarch.rpm",
                    "akmod-nvidia",
                    "xorg-x11-drv-nvidia",
                    "xorg-x11-drv-nvidia-cuda",
                    "xorg-x11-drv-nvidia-power",
                    "kernel-devel-{{ ansible_kernel }}",
                    "kernel-devel-{{ workstation_next_kernel }}",
                    "@kde-desktop-environment",
                    "plasma-login-manager",
                    "krfb",
                    "kscreen",
                    "/var/tmp/Sunshine-{{ workstation_sunshine_version }}-1.fc{{ workstation_fedora_release }}.x86_64.rpm",
                    "steam",
                ]
            ),
        )

        apps = task_by_name(play, "Write the Sunshine applications")
        apps_data = json.loads(apps["ansible.builtin.copy"]["content"])
        self.assertEqual(list(apps_data.keys()), ["apps"])
        self.assertEqual(len(apps_data["apps"]), 2)
        self.assertEqual(
            [app["name"] for app in apps_data["apps"]],
            ["Desktop", "Steam Big Picture"],
        )
        desktop = apps_data["apps"][0]
        self.assertEqual(desktop, {"name": "Desktop", "image-path": "desktop.png"})
        steam_app = apps_data["apps"][1]
        self.assertEqual(steam_app["image-path"], "steam.png")
        self.assertEqual(
            steam_app["detached"],
            ["setsid steam steam://open/bigpicture"],
        )
        self.assertEqual(
            steam_app["prep-cmd"],
            [
                {
                    "do": "",
                    "undo": "setsid steam steam://close/bigpicture",
                }
            ],
        )

    def test_sunshine_administration_password_is_not_in_playbook_output(self) -> None:
        play = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))[1]
        task = copy.deepcopy(
            task_by_name(play, "Set the Sunshine administration credentials")
        )
        task.pop("become_user", None)
        directory = self.work / "sunshine-credentials"
        directory.mkdir()
        playbook = directory / "credentials.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "tasks": [task],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        stub = self.bin / "sunshine"
        stub.write_text(
            '''#!/usr/bin/env python3
import hashlib
import json
import os
import sys

with open(os.environ["SUNSHINE_STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(
        json.dumps(
            [hashlib.sha256(arg.encode()).hexdigest() for arg in sys.argv[1:]]
        )
        + "\\n"
    )
raise SystemExit(0)
''',
            encoding="utf-8",
        )
        stub.chmod(0o755)
        log = directory / "calls.jsonl"
        result = self.run_playbook(
            playbook,
            extra={
                "workstation_sunshine_username": "sunshine",
                "vault_workstation_sunshine_password": SUNSHINE_PASSWORD_SENTINEL,
            },
            environment_extra={"SUNSHINE_STUB_LOG": str(log)},
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, "sunshine credentials task failed")
        assert_secret_not_in_output(self, SUNSHINE_PASSWORD_SENTINEL, output)
        calls = [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0],
            [
                hashlib.sha256(b"--creds").hexdigest(),
                hashlib.sha256(b"sunshine").hexdigest(),
                hashlib.sha256(SUNSHINE_PASSWORD_SENTINEL.encode()).hexdigest(),
            ],
        )

    def test_sunshine_gate_uses_the_ssh_commands(self) -> None:
        play = yaml.safe_load(CHECK.read_text(encoding="utf-8"))[0]
        service = task_by_name(
            play, "Read the Sunshine user service state over SSH"
        )
        service_argv = str(service["ansible.builtin.command"]["argv"])
        for token in (
            "workstation_ssh_options",
            "'sudo'",
            "'-u'",
            "'desktop'",
            "'env'",
            "XDG_RUNTIME_DIR=/run/user/",
            "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/",
            "'systemctl'",
            "'--user'",
            "'is-active'",
            "'app-dev.lizardbyte.app.Sunshine.service'",
        ):
            self.assertIn(token, service_argv)
        version = task_by_name(play, "Read the Sunshine version over SSH")
        version_argv = str(version["ansible.builtin.command"]["argv"])
        for token in (
            "workstation_ssh_options",
            "'sunshine'",
            "'--version'",
        ):
            self.assertIn(token, version_argv)
        mismatch = task_by_name(
            play, "Record a Sunshine version mismatch reason"
        )
        self.assertIn(
            "workstation_sunshine_version",
            str(mismatch["ansible.builtin.set_fact"]),
        )
        apps = task_by_name(play, "Read the Sunshine applications over SSH")
        apps_argv = str(apps["ansible.builtin.command"]["argv"])
        for token in (
            "workstation_ssh_options",
            "'sudo'",
            "'-u'",
            "'desktop'",
            "'cat'",
            "'/home/desktop/.config/sunshine/apps.json'",
        ):
            self.assertIn(token, apps_argv)
        unreadable_apps = task_by_name(
            play, "Record an unreadable Sunshine applications reason"
        )
        self.assertIn(
            "cannot read Sunshine applications",
            str(unreadable_apps["ansible.builtin.set_fact"]),
        )
        wrong_apps = task_by_name(
            play, "Record a Sunshine applications mismatch reason"
        )
        self.assertIn(
            "Desktop", str(wrong_apps["ansible.builtin.set_fact"])
        )
        self.assertIn(
            "Steam Big Picture", str(wrong_apps["ansible.builtin.set_fact"])
        )
        result = task_by_name(play, "Record the sunshine gate result")
        self.assertIn(
            "workstation_sunshine_ok", result["ansible.builtin.set_fact"]
        )

    def test_sunshine_gate_passes_and_reports_failures(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        rich_rules = rich_rule_for(allowed_port) + "\n"

        result, gates = self.run_check(
            allowed_port, [forbidden_port], rich_rules=rich_rules
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            gates,
            [
                "ssh: PASS",
                "ports: PASS",
                "wake-armed: PASS",
                "nvidia: PASS",
                "desktop-session: PASS",
                "display: PASS",
                "sunshine: PASS",
                "idle-sleep: PASS",
            ],
        )
        calls = self.ssh_calls()
        self.assertTrue(
            any(
                "systemctl" in call
                and "is-active" in call
                and "app-dev.lizardbyte.app.Sunshine.service" in call
                for call in calls
            )
        )
        self.assertTrue(
            any("sunshine" in call and "--version" in call for call in calls)
        )

        cases = {
            "service inactive": (
                {"sunshine_service": "inactive\n", "sunshine_service_rc": "3"},
                "sunshine: FAIL (Sunshine service is not active)",
            ),
            "version unreadable": (
                {"sunshine_version": "", "sunshine_version_rc": "1"},
                "sunshine: FAIL (cannot read Sunshine version)",
            ),
            "version mismatch": (
                {"sunshine_version": "Sunshine version v1.0\n"},
                f"sunshine: FAIL (Sunshine version does not match {SUNSHINE_VERSION})",
            ),
        }
        for label, (settings, expected_line) in cases.items():
            with self.subTest(case=label):
                result, gates = self.run_check(
                    allowed_port,
                    [forbidden_port],
                    rich_rules=rich_rules,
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
                        "nvidia: PASS",
                        "desktop-session: PASS",
                        "display: PASS",
                        expected_line,
                        "idle-sleep: PASS",
                    ],
                )
                self.assertIn("Workstation check failed: sunshine", output)

    def test_sunshine_gate_requires_desktop_and_steam_big_picture_apps(self) -> None:
        allowed = listening_tcp_socket()
        self.addCleanup(allowed.close)
        allowed_port = allowed.getsockname()[1]
        forbidden_port = closed_tcp_port()
        rich_rules = rich_rule_for(allowed_port) + "\n"
        extra = {
            "workstation_address": "127.0.0.1",
            "workstation_allowed_ports": [f"{allowed_port}/tcp"],
            "workstation_forbidden_tcp_ports": [forbidden_port],
            "workstation_tcp_probe_timeout": 1,
        }

        def run_with_apps(
            apps_output: str, apps_rc: str = "0"
        ) -> tuple[subprocess.CompletedProcess[str], list[str]]:
            environment = self.check_environment(rich_rules=rich_rules)
            environment["SSH_STUB_SUNSHINE_APPS"] = apps_output
            environment["SSH_STUB_SUNSHINE_APPS_RC"] = apps_rc
            result = self.run_playbook(
                CHECK, extra=extra, environment_extra=environment
            )
            output = result.stdout + result.stderr
            return result, self.gate_lines(output)

        result, gates = run_with_apps(SUNSHINE_APPS_OK)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(
            gates[-2:], ["sunshine: PASS", "idle-sleep: PASS"]
        )
        self.assertTrue(
            any(
                "sudo" in call
                and "-u" in call
                and "desktop" in call
                and "cat" in call
                and "/home/desktop/.config/sunshine/apps.json" in call
                for call in self.ssh_calls()
            )
        )

        swapped = json.dumps(
            {
                "apps": [
                    {
                        "name": "Steam Big Picture",
                        "image-path": "steam.png",
                        "detached": ["setsid steam steam://open/bigpicture"],
                        "prep-cmd": [
                            {
                                "do": "",
                                "undo": "setsid steam steam://close/bigpicture",
                            }
                        ],
                    },
                    {"name": "Desktop", "image-path": "desktop.png"},
                ]
            }
        )
        result, gates = run_with_apps(swapped)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            gates[-2:], ["sunshine: PASS", "idle-sleep: PASS"]
        )

        cases = {
            "missing Steam Big Picture": (
                json.dumps(
                    {"apps": [{"name": "Desktop", "image-path": "desktop.png"}]}
                ),
                "0",
                "sunshine: FAIL (Sunshine applications are not Desktop and Steam Big Picture)",
            ),
            "missing Desktop": (
                json.dumps(
                    {
                        "apps": [
                            {"name": "Steam Big Picture", "image-path": "steam.png"}
                        ]
                    }
                ),
                "0",
                "sunshine: FAIL (Sunshine applications are not Desktop and Steam Big Picture)",
            ),
            "extra app": (
                json.dumps(
                    {
                        "apps": [
                            {"name": "Desktop", "image-path": "desktop.png"},
                            {"name": "Steam Big Picture", "image-path": "steam.png"},
                            {"name": "Low Res Desktop", "image-path": "desktop.png"},
                        ]
                    }
                ),
                "0",
                "sunshine: FAIL (Sunshine applications are not Desktop and Steam Big Picture)",
            ),
            "empty apps list": (
                json.dumps({"apps": []}),
                "0",
                "sunshine: FAIL (Sunshine applications are not Desktop and Steam Big Picture)",
            ),
            "non-string app name": (
                json.dumps({"apps": [{"name": 5}, {"name": "Desktop"}]}),
                "0",
                "sunshine: FAIL (Sunshine applications are not Desktop and Steam Big Picture)",
            ),
            "malformed JSON": (
                "{not json",
                "0",
                "sunshine: FAIL (cannot read Sunshine applications)",
            ),
            "missing apps key": (
                json.dumps({"other": []}),
                "0",
                "sunshine: FAIL (cannot read Sunshine applications)",
            ),
            "unreadable file": (
                "",
                "1",
                "sunshine: FAIL (cannot read Sunshine applications)",
            ),
        }
        for label, (apps_output, apps_rc, expected_line) in cases.items():
            with self.subTest(case=label):
                result, gates = run_with_apps(apps_output, apps_rc)
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertEqual(
                    gates[-2:], [expected_line, "idle-sleep: PASS"]
                )
                self.assertIn("Workstation check failed: sunshine", output)


if __name__ == "__main__":
    unittest.main()
