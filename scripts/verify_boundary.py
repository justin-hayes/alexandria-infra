#!/usr/bin/env python3
"""Read-only boundary verification for dev01 and control01 (ADR 0020 §4)."""

from __future__ import annotations

import argparse
import errno
import fnmatch
import ipaddress
import os
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]

TALOS_NODES = ("192.168.0.10", "192.168.0.11", "192.168.0.12")
KUBERNETES_API_ADDRESS = "192.168.0.10"
DB01_ADDRESS = "192.168.0.15"
OBJ01_ADDRESS = "192.168.0.16"
CONTROL01_LAN_ADDRESS = "192.168.0.17"
LAN_NETWORK = ipaddress.ip_network("192.168.0.0/24")
RECOVERY_SHARE = "/srv/alexandria-recovery"
RECOVERY_SHARE_SOURCE = "192.168.0.189:/volume1/alexandria-recovery"
RECOVERY_SHARE_FSTYPES = ("nfs", "nfs4")
PROBE_TIMEOUT = 3.0

MACHINE_CHOICES = ("dev01", "control01")
MACHINE_EXPECTATIONS = {
    "dev01": {
        "talos-api": "refused",
        "kubernetes-api": "refused",
        "standalone-ssh": "port-refused",
        "control-ssh": "refused",
        "proxmox-ssh": "login-refused",
        "recovery-share": "not-mounted",
        "credential-files": "absent",
        "database-port": "answers",
    },
    "control01": {
        "talos-api": "answers",
        "kubernetes-api": "answers",
        "standalone-ssh": "login-works",
        "proxmox-ssh": "login-works",
        "recovery-share": "mounted",
    },
}
DEV01_CHECKS = tuple(MACHINE_EXPECTATIONS["dev01"])
CONTROL01_CHECKS = tuple(MACHINE_EXPECTATIONS["control01"])
CHECKS_BY_MACHINE = {
    "dev01": DEV01_CHECKS,
    "control01": CONTROL01_CHECKS,
}

KUBE_CREDENTIAL_PATTERNS = ("config*", "*.config")
TALOS_CONFIG_PATTERNS = ("talosconfig", "config*")
OTHER_CREDENTIAL_PATTERNS = (
    "vault.yml",
    "bitwarden-vault.yml",
    "*.tfstate*",
    "*.tfvars",
    "alexandria-recovery-*.gpg",
)
CREDENTIAL_ROOTS = (
    (".kube", KUBE_CREDENTIAL_PATTERNS),
    (".talos", KUBE_CREDENTIAL_PATTERNS),
    (".config/alexandria/talos", TALOS_CONFIG_PATTERNS),
    ("Code", OTHER_CREDENTIAL_PATTERNS),
    ("backups", OTHER_CREDENTIAL_PATTERNS),
)

PEM_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----", re.DOTALL
)
TOKEN_LIKE = re.compile(r"\b(?:gh[pousr]_|github_pat_|AKIA)[A-Za-z0-9_\-]{12,}\b")
INLINE_SECRET = re.compile(
    r"(?i)\b(?:password|secret|token|private[_-]?key|api[_-]?key|access[_-]?key)\b"
    r"\s*[:=]\s*[\"']?[^\s\"',|}]{8,}[\"']?"
)
TAILNET_IPV4_NETWORK = ipaddress.ip_network("100.64.0.0/10")
TAILNET_IPV6_NETWORK = ipaddress.ip_network(
    (ipaddress.IPv6Address("fd7a:115c:a1e0::1"), 48), strict=False
)
IPV4_CANDIDATE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6_CANDIDATE = re.compile(
    r"(?i)(?<![0-9a-f:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![0-9a-f:])"
)
TAILNET_NAME_CANDIDATE = re.compile(
    r"(?i)(?<![a-z0-9.-])(?:[a-z0-9-]+\.)+ts\.net\.?"
)

SSH_BASE_OPTIONS = (
    "-F",
    "/dev/null",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=3",
    "-o",
    "UpdateHostKeys=no",
    "-o",
    "ControlMaster=no",
    "-o",
    "ControlPath=none",
    "-o",
    "StrictHostKeyChecking=yes",
)
SSH_CONNECTION_REFUSED = re.compile(
    r"^ssh: connect to host .+ port \d+: Connection refused$"
)
SSH_CONNECTION_TIMEOUT = re.compile(
    r"^ssh: connect to host .+ port \d+: (?:Connection timed out|Operation timed out)$"
)
SSH_LOGIN_PERMISSION_DENIED = re.compile(
    r"^(?:[^\s:]+@[^\s:]+: )?Permission denied \([^)]+\)\.?$"
)

VERDICT_EXIT_CODES = {"PASS": 0, "FAIL": 1, "ERROR": 2}


class EvaluationError(Exception):
    """A probe could not establish an answer (exit 2)."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


@dataclass(frozen=True)
class CheckResult:
    check: str
    result: str
    detail: str


def _redact_argument_values(text: str, sensitive: list[str]) -> str:
    for value in sorted(set(sensitive), key=len, reverse=True):
        if not value:
            continue
        text = re.sub(re.escape(value), "[redacted]", text, flags=re.IGNORECASE)
    return text


def sanitize_text(text: str, sensitive: list[str]) -> str:
    text = _redact_argument_values(text, sensitive)
    text = PEM_BLOCK.sub("[redacted certificate or key]", text)
    text = TOKEN_LIKE.sub("[redacted token]", text)

    def redact_assignment(match: re.Match[str]) -> str:
        value = match.group(0)
        index = value.find(":")
        equals = value.find("=")
        if index == -1 or (equals != -1 and equals < index):
            index = equals
        return f"{value[:index].rstrip()}: [redacted]"

    text = INLINE_SECRET.sub(redact_assignment, text)

    def redact_tailnet_ipv4(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            parsed = ipaddress.ip_address(raw)
        except ValueError:
            return raw
        if parsed.version == 4 and parsed in TAILNET_IPV4_NETWORK:
            return "[redacted tailnet address]"
        return raw

    def redact_tailnet_ipv6(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            parsed = ipaddress.ip_address(raw)
        except ValueError:
            return raw
        if parsed.version == 6 and parsed in TAILNET_IPV6_NETWORK:
            return "[redacted tailnet address]"
        return raw

    text = TAILNET_NAME_CANDIDATE.sub("[redacted tailnet name]", text)
    text = IPV4_CANDIDATE.sub(redact_tailnet_ipv4, text)
    text = IPV6_CANDIDATE.sub(redact_tailnet_ipv6, text)
    return text


def sanitize_detail(
    text: str, sensitive: list[str], limit: int | None = None
) -> str:
    cleaned = sanitize_text(str(text), sensitive).replace("\n", " ").strip()
    if limit is not None and len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _argument_values(arguments: list[str]) -> list[str]:
    values: list[str] = []
    flags = ("--proxmox-host", "--control-tailnet-address")
    for index, token in enumerate(arguments):
        for flag in flags:
            if token == flag:
                if (
                    index + 1 < len(arguments)
                    and not arguments[index + 1].startswith("--")
                ):
                    values.append(arguments[index + 1])
            elif token.startswith(flag + "="):
                values.append(token.split("=", 1)[1])
    return [value for value in values if value]


def probe_tcp(
    address: str, port: int, timeout: float = PROBE_TIMEOUT
) -> bool:
    """Return whether a TCP connection is accepted; timeouts count as refused."""
    try:
        with socket.create_connection((address, port), timeout=timeout):
            return True
    except ConnectionRefusedError:
        return False
    except (TimeoutError, socket.timeout):
        return False
    except socket.gaierror as error:
        raise EvaluationError("could not resolve name") from error
    except OSError as error:
        if error.errno in (errno.ECONNREFUSED, errno.ETIMEDOUT):
            return False
        raise EvaluationError(
            f"TCP probe failed ({type(error).__name__})"
        ) from error


def _tcp_answer(
    tcp_probe: Callable[[str, int, float], bool],
    address: str,
    port: int,
) -> bool:
    try:
        return bool(tcp_probe(address, port, PROBE_TIMEOUT))
    except (TimeoutError, socket.timeout):
        return False
    except socket.gaierror as error:
        raise EvaluationError("could not resolve name") from error
    except EvaluationError:
        raise
    except OSError as error:
        if error.errno in (errno.ECONNREFUSED, errno.ETIMEDOUT):
            return False
        raise EvaluationError(
            f"TCP probe failed ({type(error).__name__})"
        ) from error


def _run_command(
    argv: list[str], env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT,
            env=env,
            check=False,
        )
    except FileNotFoundError as error:
        raise EvaluationError(f"missing tool: {argv[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise EvaluationError(f"{argv[0]} timed out") from error
    except OSError as error:
        raise EvaluationError(
            f"{argv[0]} could not run ({type(error).__name__})"
        ) from error


def ssh_login(
    user: str, host: str, env: dict[str, str] | None
) -> str:
    """Classify an SSH login as works or refused; other errors are evaluation errors."""
    argv = [
        "ssh",
        *SSH_BASE_OPTIONS,
        f"{user}@{host}",
        "true",
    ]
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT,
            env=env,
            check=False,
        )
    except FileNotFoundError as error:
        raise EvaluationError("missing tool: ssh") from error
    except subprocess.TimeoutExpired:
        return "refused"
    except OSError as error:
        raise EvaluationError(f"ssh could not run ({type(error).__name__})") from error
    if result.returncode == 0:
        return "works"
    lines = [line.strip() for line in (result.stderr or "").splitlines()]
    for line in lines:
        if line.lower().startswith("ssh: could not resolve hostname "):
            raise EvaluationError("could not resolve name")
        if "host key verification failed" in line.lower():
            raise EvaluationError("ssh host key verification failed")
    if any(SSH_LOGIN_PERMISSION_DENIED.match(line) for line in lines):
        return "refused"
    if any(SSH_CONNECTION_REFUSED.match(line) for line in lines):
        return "refused"
    if any(SSH_CONNECTION_TIMEOUT.match(line) for line in lines):
        return "refused"
    raise EvaluationError("ssh probe failed (unexpected error)")


def _findmnt_state(env: dict[str, str] | None) -> str:
    result = _run_command(
        [
            "findmnt",
            "-n",
            "-o",
            "TARGET,SOURCE,FSTYPE",
            "--mountpoint",
            RECOVERY_SHARE,
        ],
        env,
    )
    if result.returncode == 1:
        if (result.stderr or "").strip() or (result.stdout or "").strip():
            raise EvaluationError("findmnt failed (exit code 1)")
        return "not-mounted"
    if result.returncode != 0:
        raise EvaluationError(f"findmnt failed (exit code {result.returncode})")
    for line in (result.stdout or "").splitlines():
        fields = line.split()
        if not fields or fields[0] != RECOVERY_SHARE:
            continue
        if len(fields) < 3:
            raise EvaluationError("findmnt output could not be parsed")
        _target, source, fstype = fields[:3]
        if source == RECOVERY_SHARE_SOURCE and fstype in RECOVERY_SHARE_FSTYPES:
            return "mounted"
        return "unexpected"
    return "not-mounted"


def _display_path(path: Path, home: Path) -> str:
    try:
        relative = path.relative_to(home)
    except ValueError:
        return str(path)
    return "~/" + relative.as_posix()


def _scan_credential_files(home: Path) -> tuple[list[str], list[str]]:
    found: list[str] = []
    errors: list[str] = []

    for relative_root, patterns in CREDENTIAL_ROOTS:
        base = home / relative_root
        if not base.is_dir():
            continue

        def onerror(_error: OSError, label: str = relative_root) -> None:
            errors.append(f"cannot inspect credential directory ~/{label}")

        for directory, dirnames, filenames in os.walk(
            base, topdown=True, onerror=onerror, followlinks=False
        ):
            dirnames[:] = sorted(
                name for name in dirnames if name != ".terraform"
            )
            for filename in sorted(filenames):
                if fnmatch.fnmatch(filename, "*.example"):
                    continue
                if not any(
                    fnmatch.fnmatch(filename, pattern) for pattern in patterns
                ):
                    continue
                found.append(
                    _display_path(Path(directory) / filename, home)
                )
    return sorted(set(found)), errors


def find_credential_files(home: Path) -> list[str]:
    found, errors = _scan_credential_files(home)
    if errors:
        raise EvaluationError("; ".join(errors))
    return found


class Boundary:
    def __init__(
        self,
        *,
        machine: str,
        proxmox_host: str,
        control_tailnet_address: str | None,
        home: Path | None,
        env: dict[str, str] | None,
        tcp_probe: Callable[[str, int, float], bool],
    ) -> None:
        self.machine = machine
        self.expectations = MACHINE_EXPECTATIONS[machine]
        self.proxmox_host = proxmox_host
        self.control_tailnet_address = control_tailnet_address
        self.home = home
        self.env = env
        self.tcp_probe = tcp_probe

    def expectation(self, check: str) -> str:
        return self.expectations[check]

    def tcp(self, address: str, port: int) -> bool:
        return _tcp_answer(self.tcp_probe, address, port)

    def checks(self) -> dict[str, Callable[[], tuple[bool, str]]]:
        mapping: dict[str, Callable[[], tuple[bool, str]]] = {
            "talos-api": self.check_talos_api,
            "kubernetes-api": self.check_kubernetes_api,
            "standalone-ssh": self.check_standalone_ssh,
            "control-ssh": self.check_control_ssh,
            "proxmox-ssh": self.check_proxmox_ssh,
            "recovery-share": self.check_recovery_share,
            "credential-files": self.check_credential_files,
            "database-port": self.check_database_port,
        }
        return {
            name: mapping[name] for name in CHECKS_BY_MACHINE[self.machine]
        }

    @staticmethod
    def _combine(
        problems: list[str], errors: list[str], success_detail: str
    ) -> tuple[bool, str]:
        if errors:
            raise EvaluationError("; ".join(problems + errors))
        if problems:
            return False, "; ".join(problems)
        return True, success_detail

    def _tcp_targets(
        self,
        check: str,
        targets: tuple[tuple[str, str, int], ...],
    ) -> tuple[list[str], list[str]]:
        expect_answer = self.expectation(check) == "answers"
        problems: list[str] = []
        errors: list[str] = []
        for label, address, port in targets:
            try:
                answers = self.tcp(address, port)
            except EvaluationError as error:
                errors.append(f"{label}:{port} could not be evaluated ({error})")
                continue
            if expect_answer:
                if not answers:
                    problems.append(
                        f"{label}:{port} refused; expected answer"
                    )
            elif answers:
                problems.append(
                    f"{label}:{port} answered; expected refused"
                )
        return problems, errors

    def _ssh_targets(
        self,
        targets: tuple[tuple[str, str, str], ...],
        *,
        expect_works: bool,
    ) -> tuple[list[str], list[str]]:
        problems: list[str] = []
        errors: list[str] = []
        for label, user, host in targets:
            try:
                outcome = ssh_login(user, host, self.env)
            except EvaluationError as error:
                errors.append(f"{label} login could not be evaluated ({error})")
                continue
            if expect_works:
                if outcome != "works":
                    problems.append(
                        f"{label} login refused; expected it to work"
                    )
            elif outcome != "refused":
                problems.append(f"{label} login worked; expected refused")
        return problems, errors

    def check_talos_api(self) -> tuple[bool, str]:
        targets = tuple(
            (address, address, 50000) for address in TALOS_NODES
        )
        problems, errors = self._tcp_targets("talos-api", targets)
        expect_answer = self.expectation("talos-api") == "answers"
        word = "answered" if expect_answer else "refused"
        return self._combine(
            problems,
            errors,
            f"port 50000 {word} on all three Nodes ({', '.join(TALOS_NODES)})",
        )

    def check_kubernetes_api(self) -> tuple[bool, str]:
        targets = (
            (KUBERNETES_API_ADDRESS, KUBERNETES_API_ADDRESS, 6443),
        )
        problems, errors = self._tcp_targets("kubernetes-api", targets)
        expect_answer = self.expectation("kubernetes-api") == "answers"
        word = "answered" if expect_answer else "refused"
        return self._combine(
            problems,
            errors,
            f"{KUBERNETES_API_ADDRESS}:6443 {word}",
        )

    def check_standalone_ssh(self) -> tuple[bool, str]:
        if self.expectation("standalone-ssh") == "port-refused":
            targets = (
                ("db01", DB01_ADDRESS, 22),
                ("obj01", OBJ01_ADDRESS, 22),
            )
            problems, errors = self._tcp_targets(
                "standalone-ssh", targets
            )
            return self._combine(
                problems,
                errors,
                "port 22 refused on db01 and obj01",
            )
        targets = (
            ("db01", "justin", DB01_ADDRESS),
            ("obj01", "justin", OBJ01_ADDRESS),
        )
        problems, errors = self._ssh_targets(targets, expect_works=True)
        return self._combine(
            problems,
            errors,
            "SSH logins to db01 and obj01 work",
        )

    def check_control_ssh(self) -> tuple[bool, str]:
        if self.control_tailnet_address is None:
            raise EvaluationError("control tailnet address is missing")
        targets = (
            ("control01 LAN address", CONTROL01_LAN_ADDRESS, 22),
            (
                "control01 tailnet address",
                self.control_tailnet_address,
                22,
            ),
        )
        problems, errors = self._tcp_targets("control-ssh", targets)
        return self._combine(
            problems,
            errors,
            "port 22 refused on both control01 addresses (LAN and tailnet)",
        )

    def check_proxmox_ssh(self) -> tuple[bool, str]:
        expect_works = self.expectation("proxmox-ssh") == "login-works"
        problems, errors = self._ssh_targets(
            (("Proxmox host root", "root", self.proxmox_host),),
            expect_works=expect_works,
        )
        word = "works" if expect_works else "refused"
        return self._combine(
            problems,
            errors,
            f"Proxmox host root login {word}",
        )

    def check_recovery_share(self) -> tuple[bool, str]:
        state = _findmnt_state(self.env)
        if self.expectation("recovery-share") == "not-mounted":
            if state == "not-mounted":
                return True, f"nothing mounted at {RECOVERY_SHARE}"
            if state == "unexpected":
                return (
                    False,
                    f"another filesystem mounted at {RECOVERY_SHARE}; "
                    "expected nothing mounted",
                )
            return (
                False,
                f"recovery export mounted at {RECOVERY_SHARE}; "
                "expected nothing mounted",
            )
        if state == "mounted":
            return True, f"recovery export mounted at {RECOVERY_SHARE}"
        if state == "unexpected":
            return (
                False,
                f"unexpected filesystem mounted at {RECOVERY_SHARE}; "
                "expected the recovery export",
            )
        return (
            False,
            f"nothing mounted at {RECOVERY_SHARE}; expected recovery export",
        )

    def check_credential_files(self) -> tuple[bool, str]:
        if self.home is None:
            raise EvaluationError("cannot determine home directory")
        files, errors = _scan_credential_files(self.home)
        if errors:
            detail = "; ".join(errors)
            if files:
                detail = (
                    "credential files present: "
                    + ", ".join(files)
                    + "; "
                    + detail
                )
            raise EvaluationError(detail)
        if files:
            return False, "credential files present: " + ", ".join(files)
        return True, "no credential files found"

    def check_database_port(self) -> tuple[bool, str]:
        targets = ((f"db01 ({DB01_ADDRESS})", DB01_ADDRESS, 5432),)
        problems, errors = self._tcp_targets("database-port", targets)
        return self._combine(
            problems,
            errors,
            f"db01 ({DB01_ADDRESS}):5432 answered",
        )


def _source_revision(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except Exception:
        return "unavailable (git rev-parse HEAD failed)"
    return result.stdout.strip() or "unavailable (git rev-parse HEAD failed)"


def _evaluate(
    name: str, evaluator: Callable[[], tuple[bool, str]]
) -> CheckResult:
    try:
        passed, detail = evaluator()
    except EvaluationError as error:
        return CheckResult(name, "ERROR", str(error))
    except Exception as error:
        return CheckResult(
            name, "ERROR", f"unexpected evaluation error ({type(error).__name__})"
        )
    return CheckResult(name, "PASS" if passed else "FAIL", detail)


def _verdict(results: list[CheckResult]) -> str:
    if any(result.result == "ERROR" for result in results):
        return "ERROR"
    if any(result.result == "FAIL" for result in results):
        return "FAIL"
    return "PASS"


def build_report(
    *,
    machine: str,
    timestamp: datetime,
    duration_seconds: float,
    root: Path,
    results: list[CheckResult],
    sensitive: list[str],
    verdict: str,
) -> str:
    source_revision = sanitize_detail(_source_revision(root), sensitive)
    lines = [
        "# Boundary verification report",
        "",
        f"- Date: {timestamp.isoformat(timespec='seconds').replace('+00:00', 'Z')}",
        f"- Duration: {duration_seconds:.2f} s",
        f"- Machine: {machine}",
        f"- Source revisions: alexandria-infra {source_revision}",
        "",
        "## Checks",
        "",
        "| Check | Result | Detail |",
        "| --- | --- | --- |",
    ]
    for result in results:
        detail = sanitize_detail(result.detail, sensitive).replace("|", "\\|")
        lines.append(f"| {result.check} | {result.result} | {detail} |")
    lines.extend(["", "## Final result", "", f"- {machine}: {verdict}", ""])
    return "\n".join(lines)


def run(
    argv: list[str] | None = None,
    *,
    tcp_probe: Callable[[str, int, float], bool] | None = None,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    now: datetime | None = None,
    root: Path | None = None,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    sensitive = _argument_values(arguments)
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument(
        "--machine",
        required=True,
        choices=MACHINE_CHOICES,
        help="machine whose boundary is checked",
    )
    parser.add_argument(
        "--proxmox-host",
        required=True,
        metavar="HOST",
        help="Proxmox host the check logs in to as root",
    )
    parser.add_argument(
        "--control-tailnet-address",
        metavar="ADDR",
        help="control01 tailnet address (required in dev01 mode)",
    )
    parser.add_argument("--report", type=Path, metavar="DIRECTORY")
    try:
        args = parser.parse_args(arguments)
    except ValueError as error:
        message = str(error)
        if message.startswith("unrecognized arguments:"):
            message = "unrecognized arguments"
        print(
            sanitize_text(f"ERROR: {message}", sensitive),
            file=sys.stderr,
        )
        return 2

    for value in (args.proxmox_host, args.control_tailnet_address):
        if value:
            sensitive.append(value)
    if not args.proxmox_host.strip():
        print(
            sanitize_text("ERROR: --proxmox-host must not be empty", sensitive),
            file=sys.stderr,
        )
        return 2
    if args.machine == "dev01":
        if (
            args.control_tailnet_address is None
            or not args.control_tailnet_address.strip()
        ):
            print(
                sanitize_text(
                    "ERROR: --control-tailnet-address is required in dev01 mode",
                    sensitive,
                ),
                file=sys.stderr,
            )
            return 2
        try:
            tailnet_address = ipaddress.IPv4Address(
                args.control_tailnet_address
            )
        except ValueError:
            print(
                sanitize_text(
                    "ERROR: --control-tailnet-address must be a valid IPv4 address",
                    sensitive,
                ),
                file=sys.stderr,
            )
            return 2
        if tailnet_address in LAN_NETWORK:
            print(
                sanitize_text(
                    "ERROR: --control-tailnet-address must not be a LAN address",
                    sensitive,
                ),
                file=sys.stderr,
            )
            return 2
        control_tailnet_address: str | None = str(tailnet_address)
    else:
        control_tailnet_address = None

    if home is None:
        try:
            home = Path.home()
        except RuntimeError:
            home = None
    if root is None:
        root = ROOT
    started = time.monotonic()
    timestamp = now if now is not None else datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    timestamp = timestamp.astimezone(timezone.utc)

    boundary = Boundary(
        machine=args.machine,
        proxmox_host=args.proxmox_host,
        control_tailnet_address=control_tailnet_address,
        home=home,
        env=env,
        tcp_probe=tcp_probe or probe_tcp,
    )
    checks = boundary.checks()
    results: list[CheckResult] = []
    for name in CHECKS_BY_MACHINE[args.machine]:
        raw_result = _evaluate(name, checks[name])
        results.append(
            CheckResult(
                name,
                raw_result.result,
                sanitize_detail(raw_result.detail, sensitive),
            )
        )

    for result in results:
        print(f"{result.result} {result.check}: {result.detail}")

    verdict = _verdict(results)
    exit_code = VERDICT_EXIT_CODES[verdict]

    if args.report is not None:
        duration_seconds = time.monotonic() - started
        report_text = build_report(
            machine=args.machine,
            timestamp=timestamp,
            duration_seconds=duration_seconds,
            root=root,
            results=results,
            sensitive=sensitive,
            verdict=verdict,
        )
        report_name = (
            f"{timestamp.strftime('%Y%m%dT%H%M%SZ')}-boundary-{args.machine}.md"
        )
        report_path = args.report / report_name
        try:
            args.report.mkdir(parents=True, exist_ok=True)
            report_path.write_text(report_text, encoding="utf-8")
        except OSError:
            print(
                sanitize_text("ERROR: cannot write report", sensitive),
                file=sys.stderr,
            )
            return 2
        print(f"Report written: {report_name}")
    return exit_code


def main() -> int:
    arguments = list(sys.argv[1:])
    try:
        return run(arguments)
    except Exception as error:
        sensitive = _argument_values(arguments)
        print(
            sanitize_text(
                f"ERROR: unexpected failure ({type(error).__name__})", sensitive
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
