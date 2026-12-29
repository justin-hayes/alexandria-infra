from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ansible/files/workstation-idle-sleep.py"
SERVICE_UNIT = ROOT / "ansible/files/workstation-idle-sleep.service"
TIMER_UNIT = ROOT / "ansible/files/workstation-idle-sleep.timer"
CONFIG_PLAYBOOK = ROOT / "ansible/playbooks/workstation.yml"
CHECK_PLAYBOOK = ROOT / "ansible/playbooks/workstation-check.yml"
GROUP_VARS = ROOT / "ansible/group_vars/workstation.yml"

STUB = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

program = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["IDLE_STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps([program, *args]) + "\\n")

def emit(name, default=""):
    value = os.environ.get(name, default)
    sys.stdout.write(value)
    if value and not value.endswith("\\n"):
        sys.stdout.write("\\n")

if program == "loginctl":
    if args == ["list-sessions", "--no-legend"]:
        emit("STUB_LOGINCTL_SESSIONS", "")
        raise SystemExit(int(os.environ.get("STUB_LOGINCTL_SESSIONS_RC", "0")))
    if len(args) >= 2 and args[0] == "show-session":
        key = "STUB_LOGINCTL_SHOW_" + args[1].replace("-", "_").upper()
        emit(key, "Service=sshd\\nState=active\\n")
        raise SystemExit(int(os.environ.get(key + "_RC", "0")))
elif program == "nvidia-smi":
    if args == [
        "--query-gpu=encoder.stats.sessionCount",
        "--format=csv,noheader",
    ]:
        emit("STUB_NVIDIA_SMI", "0\\n")
        raise SystemExit(int(os.environ.get("STUB_NVIDIA_SMI_RC", "0")))
elif program == "systemd-inhibit":
    if args == ["--list", "--no-pager"]:
        emit(
            "STUB_INHIBITORS",
            "WHO UID USER PID COMM WHAT WHY MODE\\n"
            "0 inhibitors listed.\\n",
        )
        raise SystemExit(int(os.environ.get("STUB_INHIBITORS_RC", "0")))
elif program == "systemctl":
    raise SystemExit(int(os.environ.get("STUB_SYSTEMCTL_RC", "0")))

sys.stderr.write(f"stub {program}: unexpected arguments {args!r}\\n")
raise SystemExit(2)
"""

INHIBIT_COLUMNS = (
    ("WHO", 14),
    ("UID", 5),
    ("USER", 9),
    ("PID", 5),
    ("COMM", 13),
    ("WHAT", 23),
    ("WHY", 21),
    ("MODE", 5),
)
INHIBIT_HEADER = "".join(
    name.ljust(width) for name, width in INHIBIT_COLUMNS
) + "\n"


def inhibitor_row(
    what: str = "sleep",
    mode: str = "block",
    why: str = "test",
) -> str:
    values = {
        "WHO": "who",
        "UID": "1000",
        "USER": "justin",
        "PID": "123",
        "COMM": "job",
        "WHAT": what,
        "WHY": why,
        "MODE": mode,
    }
    return "".join(
        values[name].ljust(width) for name, width in INHIBIT_COLUMNS
    ) + "\n"


class WorkstationIdleSleepTests(unittest.TestCase):
    """Test the idle sleep rule with stub commands and clocks."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        for name in (
            "loginctl",
            "nvidia-smi",
            "systemd-inhibit",
            "systemctl",
        ):
            stub = self.bin / name
            stub.write_text(
                STUB.replace(
                    "#!/usr/bin/env python3",
                    f"#!{sys.executable}",
                    1,
                ),
                encoding="utf-8",
            )
            stub.chmod(0o755)
        self.state = self.work / "state"
        self.log = self.work / "calls.jsonl"

    def reset(self) -> None:
        shutil.rmtree(self.state, ignore_errors=True)
        self.log.unlink(missing_ok=True)

    def run_idle(
        self,
        *,
        minutes: int = 30,
        action: str = "suspend",
        monotonic: float = 1000.0,
        offset: float = 0.0,
        env: dict[str, str] | None = None,
        path_prefix: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment.update(
            {
                "PATH": f"{path_prefix or self.bin}{os.pathsep}{environment.get('PATH', '')}",
                "IDLE_STUB_LOG": str(self.log),
                "WORKSTATION_IDLE_STATE_DIR": str(self.state),
                "WORKSTATION_IDLE_MONOTONIC": str(monotonic),
                "WORKSTATION_IDLE_BOOTTIME": str(monotonic + offset),
                "WORKSTATION_IDLE_MINUTES": str(minutes),
                "WORKSTATION_IDLE_ACTION": action,
            }
        )
        environment.update(env or {})
        return subprocess.run(
            [sys.executable, str(SCRIPT)],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def systemctl_calls(self) -> list[list[str]]:
        return [call for call in self.calls() if call[0] == "systemctl"]

    def read_state(self) -> dict[str, Any]:
        return json.loads(
            (self.state / "state.json").read_text(encoding="utf-8")
        )

    def test_ssh_session_is_busy_only_while_an_sshd_session_is_open(self) -> None:
        cases = (
            (
                "sshd active",
                {
                    "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
                    "STUB_LOGINCTL_SHOW_1": "Service=sshd\nState=active\n",
                },
                True,
            ),
            (
                "sshd closing",
                {
                    "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
                    "STUB_LOGINCTL_SHOW_1": "Service=sshd\nState=closing\n",
                },
                False,
            ),
            (
                "detached terminal without sshd",
                {
                    "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
                    "STUB_LOGINCTL_SHOW_1": "Service=none\nState=active\n",
                },
                False,
            ),
            (
                "one of two sessions is sshd",
                {
                    "STUB_LOGINCTL_SESSIONS": (
                        "1 1000 justin seat0\n"
                        "2 1000 justin -\n"
                    ),
                    "STUB_LOGINCTL_SHOW_1": "Service=none\nState=active\n",
                    "STUB_LOGINCTL_SHOW_2": "Service=sshd\nState=online\n",
                },
                True,
            ),
        )
        for label, env, busy in cases:
            with self.subTest(case=label):
                self.reset()
                first = self.run_idle(env=env, monotonic=1000.0)
                self.assertEqual(first.returncode, 0, first.stderr)
                second = self.run_idle(env=env, monotonic=2800.0)
                self.assertEqual(second.returncode, 0, second.stderr)
                if busy:
                    self.assertEqual(self.systemctl_calls(), [])
                    self.assertEqual(self.read_state()["last_busy"], 2800.0)
                    self.assertIn("busy: ssh", first.stdout)
                else:
                    self.assertEqual(
                        self.systemctl_calls(), [["systemctl", "suspend"]]
                    )
                    self.assertNotIn("busy", first.stdout + second.stdout)

    def test_stream_is_busy_above_zero_and_unknown_when_unreadable(self) -> None:
        cases = (
            ("zero", {"STUB_NVIDIA_SMI": "0"}, False, None),
            ("one", {"STUB_NVIDIA_SMI": "1"}, True, "stream"),
            ("one of two GPUs", {"STUB_NVIDIA_SMI": "0\n1\n"}, True, "stream"),
            ("two GPUs idle", {"STUB_NVIDIA_SMI": "0\n0\n"}, False, None),
            ("not available", {"STUB_NVIDIA_SMI": "[N/A]\n"}, True, "unknown"),
            ("not an integer", {"STUB_NVIDIA_SMI": "2.5\n"}, True, "unknown"),
            ("empty output", {"STUB_NVIDIA_SMI": ""}, True, "unknown"),
            (
                "command failed",
                {"STUB_NVIDIA_SMI": "0\n", "STUB_NVIDIA_SMI_RC": "1"},
                True,
                "unknown",
            ),
        )
        for label, env, busy, reason in cases:
            with self.subTest(case=label):
                self.reset()
                first = self.run_idle(env=env, monotonic=1000.0)
                self.assertEqual(first.returncode, 0, first.stderr)
                second = self.run_idle(env=env, monotonic=2800.0)
                self.assertEqual(second.returncode, 0, second.stderr)
                if busy:
                    self.assertEqual(self.systemctl_calls(), [])
                    self.assertIn(f"busy: {reason}", first.stdout)
                else:
                    self.assertEqual(
                        self.systemctl_calls(), [["systemctl", "suspend"]]
                    )

    def test_inhibitor_blocking_sleep_keeps_the_workstation_awake(self) -> None:
        cases = (
            (
                "block sleep",
                INHIBIT_HEADER + inhibitor_row(),
                True,
                "inhibitor",
            ),
            (
                "block colon separated sleep",
                INHIBIT_HEADER + inhibitor_row(what="shutdown:sleep:idle"),
                True,
                "inhibitor",
            ),
            (
                "block with multi word why",
                INHIBIT_HEADER
                + inhibitor_row(why="long running job")
                + "1 inhibitors listed.\n",
                True,
                "inhibitor",
            ),
            (
                "delay sleep",
                INHIBIT_HEADER + inhibitor_row(mode="delay"),
                False,
                None,
            ),
            (
                "block other what",
                INHIBIT_HEADER + inhibitor_row(what="idle"),
                False,
                None,
            ),
            (
                "no inhibitors",
                INHIBIT_HEADER + "0 inhibitors listed.\n",
                False,
                None,
            ),
            (
                "malformed row",
                INHIBIT_HEADER + "garbage\n",
                True,
                "unknown",
            ),
            (
                "unknown mode",
                INHIBIT_HEADER + inhibitor_row(mode="other"),
                True,
                "unknown",
            ),
            (
                "empty output",
                "",
                True,
                "unknown",
            ),
            (
                "command failed",
                INHIBIT_HEADER + inhibitor_row(),
                True,
                "unknown",
            ),
        )
        for label, output, busy, reason in cases:
            with self.subTest(case=label):
                self.reset()
                env = {"STUB_INHIBITORS": output}
                if label == "command failed":
                    env["STUB_INHIBITORS_RC"] = "1"
                first = self.run_idle(env=env, monotonic=1000.0)
                self.assertEqual(first.returncode, 0, first.stderr)
                second = self.run_idle(env=env, monotonic=2800.0)
                self.assertEqual(second.returncode, 0, second.stderr)
                if busy:
                    self.assertEqual(self.systemctl_calls(), [])
                    self.assertIn(f"busy: {reason}", first.stdout)
                else:
                    self.assertEqual(
                        self.systemctl_calls(), [["systemctl", "suspend"]]
                    )

    def test_unknown_when_any_busy_input_cannot_be_read(self) -> None:
        cases = (
            (
                "loginctl list failed",
                {
                    "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
                    "STUB_LOGINCTL_SESSIONS_RC": "1",
                },
            ),
            (
                "loginctl list malformed",
                {"STUB_LOGINCTL_SESSIONS": "bad/session\n"},
            ),
            (
                "loginctl show failed",
                {
                    "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
                    "STUB_LOGINCTL_SHOW_1": "Service=sshd\nState=active\n",
                    "STUB_LOGINCTL_SHOW_1_RC": "1",
                },
            ),
            (
                "loginctl show malformed",
                {
                    "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
                    "STUB_LOGINCTL_SHOW_1": "Service=sshd\nnot-a-property\n",
                },
            ),
            (
                "loginctl show missing state",
                {
                    "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
                    "STUB_LOGINCTL_SHOW_1": "Service=sshd\n",
                },
            ),
        )
        for label, env in cases:
            with self.subTest(case=label):
                self.reset()
                first = self.run_idle(env=env, monotonic=1000.0)
                self.assertEqual(first.returncode, 0, first.stderr)
                second = self.run_idle(env=env, monotonic=2800.0)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual(self.systemctl_calls(), [])
                self.assertIn("busy: unknown", first.stdout)

        for missing in ("loginctl", "nvidia-smi", "systemd-inhibit"):
            with self.subTest(missing=missing):
                self.reset()
                partial = self.work / f"partial-{missing}"
                partial.mkdir()
                for name in (
                    "loginctl",
                    "nvidia-smi",
                    "systemd-inhibit",
                    "systemctl",
                ):
                    if name != missing:
                        shutil.copy2(self.bin / name, partial / name)
                first = self.run_idle(
                    monotonic=1000.0,
                    env={"PATH": str(partial)},
                )
                self.assertEqual(first.returncode, 0, first.stderr)
                second = self.run_idle(
                    monotonic=2800.0,
                    env={"PATH": str(partial)},
                )
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual(self.systemctl_calls(), [])
                self.assertIn("busy: unknown", first.stdout)

    def test_twenty_nine_minutes_does_not_sleep_and_thirty_does(self) -> None:
        self.assertEqual(self.run_idle(monotonic=1000.0).returncode, 0)
        self.assertEqual(self.systemctl_calls(), [])
        self.assertEqual(self.read_state()["last_busy"], 1000.0)

        at_29 = self.run_idle(monotonic=1000.0 + 29 * 60)
        self.assertEqual(at_29.returncode, 0, at_29.stderr)
        self.assertEqual(self.systemctl_calls(), [])
        self.assertEqual(self.read_state()["last_busy"], 1000.0)

        at_30 = self.run_idle(monotonic=1000.0 + 30 * 60)
        self.assertEqual(at_30.returncode, 0, at_30.stderr)
        self.assertEqual(
            self.systemctl_calls(), [["systemctl", "suspend"]]
        )
        self.assertEqual(self.read_state()["last_busy"], 2800.0)
        self.assertIn("idle: running systemctl suspend", at_30.stdout)

    def test_missing_state_starts_the_idle_count_again(self) -> None:
        first = self.run_idle(monotonic=5000.0)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.systemctl_calls(), [])
        self.assertEqual(self.read_state()["last_busy"], 5000.0)

        second = self.run_idle(monotonic=5000.0 + 29 * 60)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.systemctl_calls(), [])

        # A fresh /run after a boot has no state, even with a small
        # monotonic clock; nothing sleeps until the limit passes again.
        self.reset()
        booted = self.run_idle(monotonic=100.0)
        self.assertEqual(booted.returncode, 0, booted.stderr)
        self.assertEqual(self.systemctl_calls(), [])
        self.assertEqual(self.read_state()["last_busy"], 100.0)

        after_limit = self.run_idle(monotonic=100.0 + 30 * 60)
        self.assertEqual(after_limit.returncode, 0, after_limit.stderr)
        self.assertEqual(
            self.systemctl_calls(), [["systemctl", "suspend"]]
        )

    def test_resume_resets_the_idle_count(self) -> None:
        self.assertEqual(self.run_idle(monotonic=1000.0).returncode, 0)
        at_29 = self.run_idle(monotonic=1000.0 + 29 * 60)
        self.assertEqual(at_29.returncode, 0, at_29.stderr)
        self.assertEqual(self.systemctl_calls(), [])

        resumed_at = 1000.0 + 30 * 60
        resumed = self.run_idle(monotonic=resumed_at, offset=120.0)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(self.systemctl_calls(), [])
        state = self.read_state()
        self.assertEqual(state["last_busy"], resumed_at)
        self.assertEqual(state["boottime_offset"], 120.0)

        after_resume_29 = self.run_idle(
            monotonic=resumed_at + 29 * 60, offset=120.0
        )
        self.assertEqual(after_resume_29.returncode, 0, after_resume_29.stderr)
        self.assertEqual(self.systemctl_calls(), [])

        after_resume_30 = self.run_idle(
            monotonic=resumed_at + 30 * 60, offset=120.0
        )
        self.assertEqual(after_resume_30.returncode, 0, after_resume_30.stderr)
        self.assertEqual(
            self.systemctl_calls(), [["systemctl", "suspend"]]
        )

    def test_small_clock_offset_change_does_not_reset_the_count(self) -> None:
        self.assertEqual(self.run_idle(monotonic=1000.0).returncode, 0)
        at_30 = self.run_idle(
            monotonic=1000.0 + 30 * 60, offset=0.5
        )
        self.assertEqual(at_30.returncode, 0, at_30.stderr)
        self.assertEqual(
            self.systemctl_calls(), [["systemctl", "suspend"]]
        )

    def test_both_actions_are_configurable(self) -> None:
        for action in ("suspend", "poweroff"):
            with self.subTest(action=action):
                self.reset()
                self.assertEqual(
                    self.run_idle(
                        action=action, monotonic=1000.0
                    ).returncode,
                    0,
                )
                result = self.run_idle(
                    action=action, monotonic=2800.0
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    self.systemctl_calls(), [["systemctl", action]]
                )

    def test_logs_only_when_the_state_or_reason_changes(self) -> None:
        ssh_env = {
            "STUB_LOGINCTL_SESSIONS": "1 1000 justin seat0\n",
            "STUB_LOGINCTL_SHOW_1": "Service=sshd\nState=active\n",
        }
        stream_env = {"STUB_NVIDIA_SMI": "1"}
        first = self.run_idle(monotonic=1000.0, env=ssh_env)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, "busy: ssh\n")

        repeated = self.run_idle(monotonic=1060.0, env=ssh_env)
        self.assertEqual(repeated.returncode, 0, repeated.stderr)
        self.assertEqual(repeated.stdout, "")

        changed_reason = self.run_idle(monotonic=1120.0, env=stream_env)
        self.assertEqual(changed_reason.returncode, 0, changed_reason.stderr)
        self.assertEqual(changed_reason.stdout, "busy: stream\n")

        repeated_stream = self.run_idle(monotonic=1180.0, env=stream_env)
        self.assertEqual(repeated_stream.returncode, 0, repeated_stream.stderr)
        self.assertEqual(repeated_stream.stdout, "")

        idle = self.run_idle(monotonic=1240.0)
        self.assertEqual(idle.returncode, 0, idle.stderr)
        self.assertEqual(idle.stdout, "idle\n")

        repeated_idle = self.run_idle(monotonic=1300.0)
        self.assertEqual(repeated_idle.returncode, 0, repeated_idle.stderr)
        self.assertEqual(repeated_idle.stdout, "")

        actioned = self.run_idle(monotonic=1240.0 + 30 * 60)
        self.assertEqual(actioned.returncode, 0, actioned.stderr)
        self.assertEqual(actioned.stdout, "idle: running systemctl suspend\n")

        repeated_action = self.run_idle(monotonic=1240.0 + 60 * 60)
        self.assertEqual(repeated_action.returncode, 0, repeated_action.stderr)
        self.assertEqual(repeated_action.stdout, "")
        self.assertEqual(
            self.systemctl_calls(),
            [["systemctl", "suspend"], ["systemctl", "suspend"]],
        )

    def test_invalid_configuration_fails_without_running_an_action(self) -> None:
        result = self.run_idle(action="hibernate")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.systemctl_calls(), [])
        self.assertIn("WORKSTATION_IDLE_ACTION", result.stderr)

        bad_minutes = self.run_idle(minutes=-1)  # type: ignore[arg-type]
        self.assertNotEqual(bad_minutes.returncode, 0)
        self.assertEqual(self.systemctl_calls(), [])
        self.assertIn("WORKSTATION_IDLE_MINUTES", bad_minutes.stderr)


class WorkstationIdlePlaybookTests(unittest.TestCase):
    """Static checks for the idle sleep configuration and units."""

    def test_group_variables_set_idle_minutes_and_action(self) -> None:
        variables = yaml.safe_load(GROUP_VARS.read_text(encoding="utf-8"))
        self.assertEqual(variables["workstation_idle_minutes"], 30)
        self.assertEqual(variables["workstation_idle_action"], "suspend")

    def test_config_playbook_installs_program_config_units_and_timer(self) -> None:
        plays = yaml.safe_load(CONFIG_PLAYBOOK.read_text(encoding="utf-8"))
        play = plays[1]
        tasks = play["tasks"]

        def task_index(name: str) -> int:
            for index, task in enumerate(tasks):
                if task.get("name") == name:
                    return index
            raise AssertionError(f"missing task: {name}")

        def task(name: str) -> dict[str, Any]:
            return tasks[task_index(name)]

        program = task("Install the Workstation idle sleep program")
        self.assertEqual(
            program["ansible.builtin.copy"],
            {
                "src": "{{ playbook_dir }}/../files/workstation-idle-sleep.py",
                "dest": "/usr/local/bin/workstation-idle-sleep",
                "owner": "root",
                "group": "root",
                "mode": "0755",
            },
        )
        config = task("Write the Workstation idle sleep configuration")
        config_args = config["ansible.builtin.copy"]
        self.assertEqual(
            config_args["dest"], "/etc/workstation/idle-sleep.conf"
        )
        self.assertEqual(config_args["owner"], "root")
        self.assertEqual(config_args["group"], "root")
        self.assertEqual(config_args["mode"], "0644")
        self.assertIn(
            "WORKSTATION_IDLE_MINUTES={{ workstation_idle_minutes }}",
            config_args["content"],
        )
        self.assertIn(
            "WORKSTATION_IDLE_ACTION={{ workstation_idle_action }}",
            config_args["content"],
        )
        self.assertEqual(
            task("Create the Workstation idle sleep configuration directory")[
                "ansible.builtin.file"
            ],
            {
                "path": "/etc/workstation",
                "state": "directory",
                "owner": "root",
                "group": "root",
                "mode": "0755",
            },
        )
        service = task("Install the Workstation idle sleep service")
        self.assertEqual(
            service["ansible.builtin.copy"]["src"],
            "{{ playbook_dir }}/../files/workstation-idle-sleep.service",
        )
        self.assertEqual(
            service["ansible.builtin.copy"]["dest"],
            "/etc/systemd/system/workstation-idle-sleep.service",
        )
        timer = task("Install the Workstation idle sleep timer")
        self.assertEqual(
            timer["ansible.builtin.copy"]["src"],
            "{{ playbook_dir }}/../files/workstation-idle-sleep.timer",
        )
        self.assertEqual(
            timer["ansible.builtin.copy"]["dest"],
            "/etc/systemd/system/workstation-idle-sleep.timer",
        )
        reload_task = task("Reload systemd for the Workstation idle sleep timer")
        self.assertEqual(
            reload_task["ansible.builtin.systemd_service"],
            {"daemon_reload": True},
        )
        when = str(reload_task["when"])
        self.assertIn("workstation_idle_sleep_service_unit", when)
        self.assertIn("workstation_idle_sleep_timer_unit", when)
        enable = task("Enable and start the Workstation idle sleep timer")
        self.assertEqual(
            enable["ansible.builtin.systemd_service"],
            {
                "name": "workstation-idle-sleep.timer",
                "enabled": True,
                "state": "started",
            },
        )

        gpg_index = task_index("Install distribution-gpg-keys")
        for name in (
            "Create the Workstation idle sleep configuration directory",
            "Install the Workstation idle sleep program",
            "Write the Workstation idle sleep configuration",
            "Install the Workstation idle sleep service",
            "Install the Workstation idle sleep timer",
            "Reload systemd for the Workstation idle sleep timer",
            "Enable and start the Workstation idle sleep timer",
        ):
            self.assertLess(task_index(name), gpg_index, name)
            self.assertGreater(
                task_index(name),
                task_index("Remove every stale firewalld rich rule from the default zone"),
                name,
            )

    def test_idle_sleep_units_have_required_settings(self) -> None:
        service_lines = [
            line.strip()
            for line in SERVICE_UNIT.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        for line in (
            "Type=oneshot",
            "EnvironmentFile=/etc/workstation/idle-sleep.conf",
            "ExecStart=/usr/local/bin/workstation-idle-sleep",
        ):
            self.assertIn(line, service_lines)
        timer_lines = [
            line.strip()
            for line in TIMER_UNIT.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        for line in (
            "OnCalendar=*-*-* *:*:00",
            "AccuracySec=1s",
            "Persistent=false",
            "WantedBy=timers.target",
        ):
            self.assertIn(line, timer_lines)

    def test_idle_sleep_program_has_test_seams_and_reads_each_reason(self) -> None:
        text = SCRIPT.read_text(encoding="utf-8")
        for token in (
            "loginctl",
            "list-sessions",
            "show-session",
            "nvidia-smi",
            "--query-gpu=encoder.stats.sessionCount",
            "systemd-inhibit",
            "--list",
            "WORKSTATION_IDLE_STATE_DIR",
            "WORKSTATION_IDLE_BOOTTIME",
            "WORKSTATION_IDLE_MONOTONIC",
            "CLOCK_BOOTTIME",
            "CLOCK_MONOTONIC",
        ):
            self.assertIn(token, text)


if __name__ == "__main__":
    unittest.main()
