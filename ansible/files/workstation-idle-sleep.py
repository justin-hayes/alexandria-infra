#!/usr/bin/env python3
"""Suspend or power off the Workstation after it has been idle.

Run once a minute as root by workstation-idle-sleep.timer. The machine is
busy while an SSH session is open, an NVENC stream is running, or a systemd
sleep inhibitor blocks sleep. If any of those cannot be read or understood,
the machine stays awake.

State lives under /run so a fresh boot starts the idle count again. A resume
is detected as a jump in CLOCK_BOOTTIME minus CLOCK_MONOTONIC; it also starts
the idle count again. Output is written only when the state or reason changes.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_STATE_DIR = Path("/run/workstation-idle-sleep")
STATE_FILE = "state.json"
RESUME_JUMP_SECONDS = 1.0

SESSION_ID = re.compile(r"^[A-Za-z0-9_.-]+$")
WHOLE_NUMBER = re.compile(r"^[0-9]+$")
UPTIME_NUMBER = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
INHIBIT_FOOTER = re.compile(r"^\d+\s+inhibitors?\s+listed\.?$")


def run_command(argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None


def ssh_session_busy() -> bool | None:
    """True for an open sshd session, False if none, None if unreadable."""
    listing = run_command(["loginctl", "list-sessions", "--no-legend"])
    if listing is None or listing.returncode != 0:
        return None
    sessions: list[str] = []
    for raw_line in listing.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        session = line.split()[0]
        if not SESSION_ID.fullmatch(session):
            return None
        sessions.append(session)
    for session in sessions:
        shown = run_command(
            [
                "loginctl",
                "show-session",
                session,
                "-p",
                "Service",
                "-p",
                "State",
            ]
        )
        if shown is None or shown.returncode != 0:
            return None
        properties: dict[str, str] = {}
        for raw_line in shown.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if "=" not in line:
                return None
            key, value = line.split("=", 1)
            if key not in ("Service", "State"):
                return None
            properties[key] = value.strip()
        if "Service" not in properties or "State" not in properties:
            return None
        if properties["Service"] == "sshd" and properties["State"] != "closing":
            return True
    return False


def stream_busy() -> bool | None:
    """True for any active NVENC session, False if none, None if unreadable."""
    result = run_command(
        [
            "nvidia-smi",
            "--query-gpu=encoder.stats.sessionCount",
            "--format=csv,noheader",
        ]
    )
    if result is None or result.returncode != 0:
        return None
    counts: list[int] = []
    for raw_line in result.stdout.splitlines():
        text = raw_line.strip()
        if not text:
            continue
        if not WHOLE_NUMBER.fullmatch(text):
            return None
        counts.append(int(text))
    if not counts:
        return None
    return any(count > 0 for count in counts)


def inhibitor_fields(
    line: str,
    header_fields: list[str],
    header_starts: list[int],
    header_indices: dict[str, int],
) -> list[str] | None:
    fields = line.split()
    if len(fields) == len(header_fields):
        candidate = fields
    else:
        if len(fields) <= len(header_fields):
            return None
        if len(line) < header_starts[-1] + 1:
            return None
        candidate = []
        for index, start in enumerate(header_starts):
            end = (
                header_starts[index + 1]
                if index + 1 < len(header_starts)
                else len(line)
            )
            value = line[start:end].strip()
            if not value:
                return None
            candidate.append(value)
    uid = candidate[header_indices["UID"]]
    pid = candidate[header_indices["PID"]]
    what = candidate[header_indices["WHAT"]]
    mode = candidate[header_indices["MODE"]]
    if (
        not WHOLE_NUMBER.fullmatch(uid)
        or not WHOLE_NUMBER.fullmatch(pid)
        or not what
        or mode not in ("block", "delay")
    ):
        return None
    return candidate


def inhibitor_busy() -> bool | None:
    """True for a blocking sleep inhibitor, False if none, None if unreadable."""
    result = run_command(["systemd-inhibit", "--list", "--no-pager"])
    if result is None or result.returncode != 0:
        return None
    lines = result.stdout.splitlines()
    header_index = -1
    header_fields: list[str] = []
    header_starts: list[int] = []
    header_indices: dict[str, int] = {}
    for index, line in enumerate(lines):
        fields = line.split()
        required = ("WHO", "UID", "USER", "PID", "COMM", "WHAT", "WHY", "MODE")
        if all(name in fields for name in required) and fields[-1] == "MODE":
            header_index = index
            header_fields = fields
            header_starts = [
                match.start() for match in re.finditer(r"\S+", line)
            ]
            header_indices = {
                name: fields.index(name) for name in required
            }
            break
    if header_index < 0:
        return None
    busy = False
    what_index = header_indices["WHAT"]
    mode_index = header_indices["MODE"]
    for line in lines[header_index + 1 :]:
        text = line.strip()
        if not text:
            continue
        if INHIBIT_FOOTER.fullmatch(text):
            continue
        fields = inhibitor_fields(
            line, header_fields, header_starts, header_indices
        )
        if fields is None:
            return None
        what = fields[what_index]
        mode = fields[mode_index]
        if mode == "block" and "sleep" in what.split(":"):
            busy = True
    return busy


def busy_reason() -> str | None:
    unknown = False
    for reason, check in (
        ("ssh", ssh_session_busy()),
        ("stream", stream_busy()),
        ("inhibitor", inhibitor_busy()),
    ):
        if check is True:
            return reason
        if check is None:
            unknown = True
    return "unknown" if unknown else None


def read_clock(variable: str, clock_id: int) -> float:
    override = os.environ.get(variable)
    if override is not None:
        return float(override)
    return time.clock_gettime(clock_id)


def parse_minutes() -> int:
    raw = os.environ.get("WORKSTATION_IDLE_MINUTES", "30").strip()
    if not WHOLE_NUMBER.fullmatch(raw):
        raise ValueError("WORKSTATION_IDLE_MINUTES must be a whole number")
    return int(raw)


def parse_action() -> str:
    action = os.environ.get("WORKSTATION_IDLE_ACTION", "suspend").strip()
    if action not in ("suspend", "poweroff"):
        raise ValueError("WORKSTATION_IDLE_ACTION must be suspend or poweroff")
    return action


def load_state(path: Path) -> tuple[float, float, str | None] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        last_busy = float(data["last_busy"])
        offset = float(data["boottime_offset"])
    except (KeyError, TypeError, ValueError):
        return None
    reported = data.get("reported")
    if reported is not None and not isinstance(reported, str):
        return None
    return last_busy, offset, reported


def save_state(
    state_dir: Path,
    path: Path,
    *,
    last_busy: float,
    offset: float,
    reported: str | None,
) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "boottime_offset": offset,
        "last_busy": last_busy,
        "reported": reported,
    }
    path.write_text(
        json.dumps(payload, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    try:
        minutes = parse_minutes()
        action = parse_action()
        monotonic = read_clock("WORKSTATION_IDLE_MONOTONIC", time.CLOCK_MONOTONIC)
        boottime = read_clock("WORKSTATION_IDLE_BOOTTIME", time.CLOCK_BOOTTIME)
    except (OSError, ValueError) as error:
        print(f"workstation-idle-sleep: {error}", file=sys.stderr)
        return 2

    offset = boottime - monotonic
    state_dir = Path(
        os.environ.get("WORKSTATION_IDLE_STATE_DIR", str(DEFAULT_STATE_DIR))
    )
    state_path = state_dir / STATE_FILE
    state = load_state(state_path)
    if state is None:
        last_busy = monotonic
        reported: str | None = None
    else:
        last_busy, stored_offset, reported = state
        if offset > stored_offset + RESUME_JUMP_SECONDS:
            last_busy = monotonic

    reason = busy_reason()
    action_to_run: str | None = None
    if reason is not None:
        last_busy = monotonic
        status_key = f"busy:{reason}"
        message = f"busy: {reason}"
    elif monotonic - last_busy >= minutes * 60:
        last_busy = monotonic
        action_to_run = action
        status_key = f"action:{action}"
        message = f"idle: running systemctl {action}"
    else:
        status_key = "idle"
        message = "idle"

    if status_key != reported:
        print(message, flush=True)
        reported = status_key

    save_state(
        state_dir,
        state_path,
        last_busy=last_busy,
        offset=offset,
        reported=reported,
    )

    if action_to_run is None:
        return 0
    result = run_command(["systemctl", action_to_run])
    if result is None:
        print(
            f"workstation-idle-sleep: could not run systemctl {action_to_run}",
            file=sys.stderr,
        )
        return 1
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
