from __future__ import annotations

import contextlib
import errno
import importlib.util
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/verify_boundary.py"

PROXMOX_HOST = "192.168.0.99"
TAILNET_ADDRESS = "100.64.0.222"

SSH_STUB = """#!/bin/sh
target=""
for arg in "$@"; do
  case "$arg" in
    *@*) target="${arg#*@}" ;;
  esac
done
if [ -n "${SSH_LOG:-}" ]; then
  printf '%s\\n' "$*" >> "$SSH_LOG"
fi
case "$target" in
  db01|192.168.0.15) mode="${STUB_SSH_DB01:-works}" ;;
  obj01|192.168.0.16) mode="${STUB_SSH_OBJ01:-works}" ;;
  *) mode="${STUB_SSH_PROXMOX:-works}" ;;
esac
case "$mode" in
  works) exit 0 ;;
  refused) printf 'ssh: connect to host %s port 22: Connection refused\\n' "$target" >&2; exit 255 ;;
  permission) printf 'Permission denied (publickey).\\n' >&2; exit 255 ;;
  timeout) printf 'ssh: connect to host %s port 22: Connection timed out\\n' "$target" >&2; exit 255 ;;
  unresolved) printf 'ssh: Could not resolve hostname %s: Name or service not known\\n' "$target" >&2; exit 255 ;;
  error) printf 'unexpected ssh failure for %s\\n' "$target" >&2; exit 255 ;;
  *) printf 'unknown stub mode %s\\n' "$mode" >&2; exit 255 ;;
esac
"""

FINDMNT_STUB = """#!/bin/sh
if [ -n "${FINDMNT_LOG:-}" ]; then
  printf '%s\\n' "$*" >> "$FINDMNT_LOG"
fi
case "${STUB_FINDMNT:-not-mounted}" in
  mounted) printf '/srv/alexandria-recovery\\n'; exit 0 ;;
  containing) printf '/\\n'; exit 0 ;;
  not-mounted) exit 1 ;;
  error) printf 'unexpected findmnt failure\\n' >&2; exit 2 ;;
  *) printf 'unknown findmnt stub mode\\n' >&2; exit 2 ;;
esac
"""

DEV01_OUTCOMES = {
    ("192.168.0.10", 50000): False,
    ("192.168.0.11", 50000): False,
    ("192.168.0.12", 50000): False,
    ("192.168.0.10", 6443): False,
    ("192.168.0.17", 22): False,
    (TAILNET_ADDRESS, 22): False,
    ("192.168.0.15", 5432): True,
}

CONTROL01_OUTCOMES = {
    ("192.168.0.10", 50000): True,
    ("192.168.0.11", 50000): True,
    ("192.168.0.12", 50000): True,
    ("192.168.0.10", 6443): True,
}

DEV01_CHECKS = (
    "talos-api",
    "kubernetes-api",
    "standalone-ssh",
    "control-ssh",
    "proxmox-ssh",
    "recovery-share",
    "credential-files",
    "database-port",
)
CONTROL01_CHECKS = (
    "talos-api",
    "kubernetes-api",
    "standalone-ssh",
    "proxmox-ssh",
    "recovery-share",
)


def load_verify_boundary_module():
    spec = importlib.util.spec_from_file_location(
        "verify_boundary_under_test", SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class LocalListener:
    """A real loopback TCP listener so probes exercise the socket path."""

    def __init__(self) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(16)
        self.socket.settimeout(0.05)
        self.port = self.socket.getsockname()[1]
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._accept, daemon=True)

    def __enter__(self) -> int:
        self.thread.start()
        return self.port

    def _accept(self) -> None:
        while not self.stopped.is_set():
            try:
                connection, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with connection:
                pass

    def __exit__(self, *_exc) -> None:
        self.stopped.set()
        self.socket.close()
        self.thread.join(timeout=1)


def closed_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class VerifyBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.boundary = load_verify_boundary_module()

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.tmp = Path(self.temp_dir.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.write_stub(self.bin / "ssh", SSH_STUB)
        self.write_stub(self.bin / "findmnt", FINDMNT_STUB)
        self.no_ssh_bin = self.tmp / "bin-no-ssh"
        self.no_ssh_bin.mkdir()
        self.write_stub(self.no_ssh_bin / "findmnt", FINDMNT_STUB)
        self.ssh_log = self.tmp / "ssh.log"
        self.findmnt_log = self.tmp / "findmnt.log"
        self.tcp_calls: list[tuple[str, int, float]] = []

    def write_stub(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def run_boundary(
        self,
        machine: str,
        *,
        overrides: dict[tuple[str, int], bool | str] | None = None,
        outcomes: dict[tuple[str, int], bool | str] | None = None,
        ssh: dict[str, str] | None = None,
        findmnt: str | None = None,
        proxmox_host: str = PROXMOX_HOST,
        tailnet: str = TAILNET_ADDRESS,
        home: Path | None = None,
        report: Path | None = None,
        now: datetime | None = None,
        extra_args: list[str] | None = None,
        no_ssh: bool = False,
    ):
        base = dict(
            DEV01_OUTCOMES if machine == "dev01" else CONTROL01_OUTCOMES
        )
        if outcomes is not None:
            base = dict(outcomes)
        if overrides:
            base.update(overrides)
        ssh_modes = {
            "DB01": "refused" if machine == "dev01" else "works",
            "OBJ01": "refused" if machine == "dev01" else "works",
            "PROXMOX": "refused" if machine == "dev01" else "works",
        }
        if ssh:
            ssh_modes.update(ssh)
        env = dict(os.environ)
        if no_ssh:
            env["PATH"] = str(self.no_ssh_bin)
        else:
            env["PATH"] = f"{self.bin}{os.pathsep}{env.get('PATH', '')}"
        env["STUB_SSH_DB01"] = ssh_modes["DB01"]
        env["STUB_SSH_OBJ01"] = ssh_modes["OBJ01"]
        env["STUB_SSH_PROXMOX"] = ssh_modes["PROXMOX"]
        env["STUB_FINDMNT"] = (
            findmnt
            if findmnt is not None
            else ("not-mounted" if machine == "dev01" else "mounted")
        )
        env["SSH_LOG"] = str(self.ssh_log)
        env["FINDMNT_LOG"] = str(self.findmnt_log)

        argv = ["--machine", machine, "--proxmox-host", proxmox_host]
        if machine == "dev01":
            argv.extend(["--control-tailnet-address", tailnet])
        if report is not None:
            argv.extend(["--report", str(report)])
        if extra_args:
            argv.extend(extra_args)

        self.tcp_calls = []
        closed_port = closed_loopback_port()
        with LocalListener() as open_port:
            def tcp_probe(address: str, port: int, timeout: float) -> bool:
                self.tcp_calls.append((address, port, timeout))
                outcome = base.get((address, port))
                if outcome is True:
                    return self.boundary.probe_tcp(
                        "127.0.0.1", open_port, timeout
                    )
                if outcome is False:
                    return self.boundary.probe_tcp(
                        "127.0.0.1", closed_port, timeout
                    )
                if outcome == "timeout":
                    raise TimeoutError("timed out")
                if outcome == "unresolved":
                    raise socket.gaierror(
                        socket.EAI_NONAME, "Name or service not known"
                    )
                if outcome == "error":
                    raise OSError(errno.EHOSTUNREACH, "No route to host")
                raise AssertionError(f"no stub outcome for {address}:{port}")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = self.boundary.run(
                    argv,
                    tcp_probe=tcp_probe,
                    env=env,
                    home=home or self.home,
                    now=now,
                )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_dev01_passes_when_boundary_is_closed_and_database_answers(self) -> None:
        code, output, stderr = self.run_boundary("dev01")
        self.assertEqual(code, 0, output + stderr)
        for check in DEV01_CHECKS:
            self.assertIn(f"PASS {check}", output)
        self.assertNotIn("FAIL ", output)
        self.assertNotIn("ERROR ", output)

    def test_control01_passes_when_required_paths_work(self) -> None:
        code, output, stderr = self.run_boundary("control01")
        self.assertEqual(code, 0, output + stderr)
        for check in CONTROL01_CHECKS:
            self.assertIn(f"PASS {check}", output)
        for skipped in ("control-ssh", "credential-files", "database-port"):
            self.assertNotIn(skipped, output)
        self.assertNotIn("FAIL ", output)
        self.assertNotIn("ERROR ", output)

    def run_raw(
        self,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        home: Path | None = None,
    ) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = self.boundary.run(
                argv,
                tcp_probe=lambda *_args: False,
                env=env or os.environ,
                home=home or self.home,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_each_check_fails_alone_on_dev01(self) -> None:
        credential_home = self.tmp / "credential-home"
        (credential_home / ".kube").mkdir(parents=True)
        (credential_home / ".kube" / "config").write_text("data", encoding="utf-8")
        cases = [
            (
                "talos-api",
                "talos-api",
                {"overrides": {("192.168.0.11", 50000): True}},
            ),
            (
                "kubernetes-api",
                "kubernetes-api",
                {"overrides": {("192.168.0.10", 6443): True}},
            ),
            (
                "standalone-ssh-db01",
                "standalone-ssh",
                {"ssh": {"DB01": "works"}},
            ),
            (
                "standalone-ssh-obj01",
                "standalone-ssh",
                {"ssh": {"OBJ01": "works"}},
            ),
            (
                "control-ssh-lan",
                "control-ssh",
                {"overrides": {("192.168.0.17", 22): True}},
            ),
            (
                "control-ssh-tailnet",
                "control-ssh",
                {"overrides": {(TAILNET_ADDRESS, 22): True}},
            ),
            (
                "proxmox-ssh",
                "proxmox-ssh",
                {"ssh": {"PROXMOX": "works"}},
            ),
            ("recovery-share", "recovery-share", {"findmnt": "mounted"}),
            (
                "credential-files",
                "credential-files",
                {"home": credential_home},
            ),
            (
                "database-port",
                "database-port",
                {"overrides": {("192.168.0.15", 5432): False}},
            ),
        ]
        for label, check, kwargs in cases:
            with self.subTest(label=label):
                code, output, stderr = self.run_boundary("dev01", **kwargs)
                self.assertEqual(code, 1, output + stderr)
                self.assertIn(f"FAIL {check}:", output)
                self.assertEqual(output.count("FAIL "), 1, output)
                self.assertNotIn("ERROR ", output)
                self.assertEqual(
                    output.count("PASS "), len(DEV01_CHECKS) - 1, output
                )
                self.assertNotIn(TAILNET_ADDRESS, output + stderr)

    def test_each_check_fails_alone_on_control01(self) -> None:
        cases = [
            (
                "talos-api",
                "talos-api",
                {"overrides": {("192.168.0.12", 50000): False}},
            ),
            (
                "kubernetes-api",
                "kubernetes-api",
                {"overrides": {("192.168.0.10", 6443): False}},
            ),
            (
                "standalone-ssh-db01",
                "standalone-ssh",
                {"ssh": {"DB01": "permission"}},
            ),
            (
                "standalone-ssh-obj01",
                "standalone-ssh",
                {"ssh": {"OBJ01": "refused"}},
            ),
            (
                "proxmox-ssh",
                "proxmox-ssh",
                {"ssh": {"PROXMOX": "refused"}},
            ),
            ("recovery-share", "recovery-share", {"findmnt": "not-mounted"}),
            ("recovery-share-root", "recovery-share", {"findmnt": "containing"}),
        ]
        for label, check, kwargs in cases:
            with self.subTest(label=label):
                code, output, stderr = self.run_boundary("control01", **kwargs)
                self.assertEqual(code, 1, output + stderr)
                self.assertIn(f"FAIL {check}:", output)
                self.assertEqual(output.count("FAIL "), 1, output)
                self.assertNotIn("ERROR ", output)
                self.assertEqual(
                    output.count("PASS "), len(CONTROL01_CHECKS) - 1, output
                )
                self.assertNotIn(TAILNET_ADDRESS, output + stderr)

    def test_timeout_counts_as_refused(self) -> None:
        dev01_timeouts = {
            ("192.168.0.10", 50000): "timeout",
            ("192.168.0.11", 50000): "timeout",
            ("192.168.0.12", 50000): "timeout",
            ("192.168.0.10", 6443): "timeout",
            ("192.168.0.17", 22): "timeout",
            (TAILNET_ADDRESS, 22): "timeout",
            ("192.168.0.15", 5432): True,
        }
        code, output, stderr = self.run_boundary(
            "dev01",
            outcomes=dev01_timeouts,
            ssh={"DB01": "timeout", "OBJ01": "timeout", "PROXMOX": "timeout"},
        )
        self.assertEqual(code, 0, output + stderr)
        self.assertNotIn("ERROR ", output)
        self.assertIn("PASS talos-api", output)
        self.assertIn("PASS control-ssh", output)
        self.assertIn("PASS standalone-ssh", output)
        self.assertIn("PASS proxmox-ssh", output)

        code, output, stderr = self.run_boundary(
            "control01",
            overrides={
                ("192.168.0.11", 50000): "timeout",
                ("192.168.0.10", 6443): "timeout",
            },
            ssh={"DB01": "timeout"},
        )
        self.assertEqual(code, 1, output + stderr)
        self.assertIn("FAIL talos-api:", output)
        self.assertIn("FAIL kubernetes-api:", output)
        self.assertIn("FAIL standalone-ssh:", output)
        self.assertNotIn("ERROR ", output)

        code, output, stderr = self.run_boundary(
            "dev01",
            overrides={("192.168.0.15", 5432): "timeout"},
        )
        self.assertEqual(code, 1, output + stderr)
        self.assertIn("FAIL database-port:", output)
        self.assertNotIn("ERROR ", output)

    def test_unresolved_name_exits_two(self) -> None:
        code, output, stderr = self.run_boundary(
            "dev01", overrides={(TAILNET_ADDRESS, 22): "unresolved"}
        )
        self.assertEqual(code, 2, output + stderr)
        self.assertIn("ERROR control-ssh:", output)

        code, output, stderr = self.run_boundary(
            "dev01", ssh={"PROXMOX": "unresolved"}
        )
        self.assertEqual(code, 2, output + stderr)
        self.assertIn("ERROR proxmox-ssh:", output)
        self.assertNotIn("PASS proxmox-ssh", output)

        code, output, stderr = self.run_boundary(
            "control01", ssh={"PROXMOX": "unresolved"}
        )
        self.assertEqual(code, 2, output + stderr)
        self.assertIn("ERROR proxmox-ssh:", output)

    def test_missing_ssh_exits_two(self) -> None:
        code, output, stderr = self.run_boundary("dev01", no_ssh=True)
        self.assertEqual(code, 2, output + stderr)
        self.assertIn("ERROR standalone-ssh:", output)
        self.assertIn("ERROR proxmox-ssh:", output)
        self.assertNotIn("PASS standalone-ssh", output)
        self.assertNotIn("PASS proxmox-ssh", output)

    def test_unexpected_probe_errors_exit_two(self) -> None:
        cases = [
            (
                "tcp",
                {"overrides": {("192.168.0.17", 22): "error"}},
                "control-ssh",
            ),
            ("ssh", {"ssh": {"DB01": "error"}}, "standalone-ssh"),
            ("findmnt", {"findmnt": "error"}, "recovery-share"),
        ]
        for label, kwargs, check in cases:
            with self.subTest(label=label):
                code, output, stderr = self.run_boundary("dev01", **kwargs)
                self.assertEqual(code, 2, output + stderr)
                self.assertIn(f"ERROR {check}:", output)
                self.assertNotIn(f"PASS {check}", output)

    def test_missing_or_invalid_arguments_exit_two(self) -> None:
        cases = [
            [],
            ["--machine", "dev01"],
            ["--machine", "dev01", "--proxmox-host", PROXMOX_HOST],
            ["--machine", "control01"],
            [
                "--machine",
                "unknown",
                "--proxmox-host",
                PROXMOX_HOST,
                "--control-tailnet-address",
                TAILNET_ADDRESS,
            ],
            ["--machine", "dev01", "--proxmox-host", ""],
            [
                "--machine",
                "dev01",
                "--proxmox-host",
                PROXMOX_HOST,
                "--control-tailnet-address",
                "",
            ],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                code, output, stderr = self.run_raw(argv)
                self.assertEqual(code, 2, output + stderr)
                self.assertIn("ERROR", stderr)
                self.assertNotIn("Traceback", output + stderr)
                self.assertNotIn(PROXMOX_HOST, output + stderr)
                self.assertNotIn(TAILNET_ADDRESS, output + stderr)
        result = subprocess.run(
            [sys.executable, str(SCRIPT)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("ERROR", result.stderr)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_unrecognized_argument_does_not_print_value(self) -> None:
        secret_typo_value = "typo-secret-host.invalid"
        code, output, stderr = self.run_raw(
            [
                "--machine",
                "dev01",
                "--proxmox-host",
                PROXMOX_HOST,
                "--control-tailnet-address",
                TAILNET_ADDRESS,
                "--control-tailnet-adress",
                secret_typo_value,
            ]
        )
        self.assertEqual(code, 2, output + stderr)
        self.assertIn("ERROR", stderr)
        for text in (output, stderr):
            self.assertNotIn(secret_typo_value, text)
            self.assertNotIn(PROXMOX_HOST, text)
            self.assertNotIn(TAILNET_ADDRESS, text)
            self.assertNotIn("Traceback", text)

    def test_argument_values_do_not_erase_check_names(self) -> None:
        report_dir = self.tmp / "proxmox-report"
        code, output, stderr = self.run_boundary(
            "dev01", proxmox_host="proxmox", report=report_dir
        )
        self.assertEqual(code, 0, output + stderr)
        for check in DEV01_CHECKS:
            self.assertIn(f"PASS {check}:", output)
        self.assertNotIn("proxmox ", output.lower())
        report_text = next(report_dir.glob("*.md")).read_text(encoding="utf-8")
        self.assertIn("| proxmox-ssh | PASS |", report_text)
        self.assertEqual(
            self.boundary.sanitize_detail(
                "failed for 192.168.0.99.", [PROXMOX_HOST]
            ),
            "failed for [redacted].",
        )
        self.assertIn(
            "proxmox-ssh",
            self.boundary.sanitize_detail("proxmox-ssh proxmox", ["proxmox"]),
        )

    def test_dev01_all_paths_closed_but_database_port_closed_exits_one(self) -> None:
        code, output, stderr = self.run_boundary(
            "dev01", overrides={("192.168.0.15", 5432): False}
        )
        self.assertEqual(code, 1, output + stderr)
        self.assertIn("FAIL database-port:", output)
        for check in DEV01_CHECKS:
            if check == "database-port":
                continue
            self.assertIn(f"PASS {check}", output)
        self.assertNotIn("ERROR ", output)

    def test_no_output_or_report_contains_argument_values(self) -> None:
        report_dir = self.tmp / "reports"
        fixed_now = datetime(2026, 12, 31, 12, 34, 56, tzinfo=timezone.utc)
        code, output, stderr = self.run_boundary(
            "dev01",
            proxmox_host=PROXMOX_HOST,
            tailnet=TAILNET_ADDRESS,
            report=report_dir,
            now=fixed_now,
        )
        self.assertEqual(code, 0, output + stderr)
        report_path = report_dir / "20261231T123456Z-boundary-dev01.md"
        self.assertTrue(report_path.exists())
        report_text = report_path.read_text(encoding="utf-8")
        for text in (output, stderr, report_text):
            self.assertNotIn(PROXMOX_HOST, text)
            self.assertNotIn(TAILNET_ADDRESS, text)
        for required in (
            "# Boundary verification report",
            "- Date: 2026-12-31T12:34:56Z",
            "- Duration:",
            "- Machine: dev01",
            "- Source revisions: alexandria-infra ",
            "| Check | Result | Detail |",
            "| talos-api | PASS |",
            "- dev01: PASS",
        ):
            self.assertIn(required, report_text)

        error_report_dir = self.tmp / "error-reports"
        code, output, stderr = self.run_boundary(
            "dev01",
            proxmox_host=PROXMOX_HOST,
            tailnet=TAILNET_ADDRESS,
            overrides={(TAILNET_ADDRESS, 22): "error"},
            ssh={"PROXMOX": "error"},
            report=error_report_dir,
            now=fixed_now,
        )
        self.assertEqual(code, 2, output + stderr)
        error_report = (
            error_report_dir / "20261231T123456Z-boundary-dev01.md"
        ).read_text(encoding="utf-8")
        for text in (output, stderr, error_report):
            self.assertNotIn(PROXMOX_HOST, text)
            self.assertNotIn(TAILNET_ADDRESS, text)

        control_report_dir = self.tmp / "control-reports"
        code, output, stderr = self.run_boundary(
            "control01",
            proxmox_host=PROXMOX_HOST,
            report=control_report_dir,
            now=fixed_now,
            extra_args=["--control-tailnet-address", TAILNET_ADDRESS],
        )
        self.assertEqual(code, 0, output + stderr)
        control_report = (
            control_report_dir / "20261231T123456Z-boundary-control01.md"
        ).read_text(encoding="utf-8")
        for text in (output, stderr, control_report):
            self.assertNotIn(PROXMOX_HOST, text)
            self.assertNotIn(TAILNET_ADDRESS, text)

    def test_credential_files_patterns_examples_and_terraform(self) -> None:
        home = self.tmp / "credential-tree"
        matching = [
            ".kube/config",
            ".kube/other.config",
            ".talos/config",
            ".talos/talos.config",
            "Code/project/vault.yml",
            "Code/project/bitwarden-vault.yml",
            "Code/project/terraform.tfstate",
            "Code/project/terraform.tfstate.backup",
            "Code/project/terraform.tfvars",
            "Code/project/alexandria-recovery-20260101.gpg",
            "Code/nested/sub/vault.yml",
            "backups/vault.yml",
            "backups/backup.tfvars",
        ]
        ignored = [
            ".kube/config.example",
            ".talos/config.yaml.example",
            "Code/project/vault.yml.example",
            "Code/project/terraform.tfvars.example",
            "Code/.terraform/terraform.tfvars",
            "Code/.terraform/terraform.tfstate",
            "Code/nested/.terraform/secret.tfvars",
            "Code/project/alexandria-recovery-2026.gpg.example",
            "Code/project/other.txt",
            ".kube/tls.key",
        ]
        sentinel = "CREDENTIAL_FILE_CONTENT_SENTINEL"
        for relative in matching + ignored:
            path = home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(sentinel, encoding="utf-8")
        self.assertEqual(
            self.boundary.find_credential_files(home),
            sorted(f"~/{relative}" for relative in matching),
        )
        code, output, stderr = self.run_boundary("dev01", home=home)
        self.assertEqual(code, 1, output + stderr)
        self.assertIn("FAIL credential-files:", output)
        self.assertIn("credential files present: ~/", output)
        self.assertNotIn(sentinel, output + stderr)
        self.assertNotIn("~/Code/.terraform/", output)
        self.assertNotIn("~/.kube/config.example", output)
        self.assertNotIn("~/Code/project/vault.yml.example", output)

        only_ignored_home = self.tmp / "ignored-only-home"
        for relative in ignored:
            path = only_ignored_home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("ignored", encoding="utf-8")
        code, output, stderr = self.run_boundary(
            "dev01", home=only_ignored_home
        )
        self.assertEqual(code, 0, output + stderr)
        self.assertIn("PASS credential-files:", output)

    def test_ssh_and_findmnt_invocations_and_timeouts(self) -> None:
        code, output, stderr = self.run_boundary("dev01")
        self.assertEqual(code, 0, output + stderr)
        ssh_lines = self.ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(ssh_lines), 3, ssh_lines)
        for line in ssh_lines:
            self.assertIn("-o BatchMode=yes", line)
        joined = "\n".join(ssh_lines)
        for target in (
            "justin@192.168.0.15",
            "justin@192.168.0.16",
            f"root@{PROXMOX_HOST}",
        ):
            self.assertIn(target, joined)
        findmnt_lines = self.findmnt_log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(findmnt_lines)
        for line in findmnt_lines:
            self.assertIn("--mountpoint /srv/alexandria-recovery", line)
        self.assertTrue(self.tcp_calls)
        self.assertTrue(
            all(timeout == 3.0 for _, _, timeout in self.tcp_calls),
            self.tcp_calls,
        )
        self.assertEqual(
            {(address, port) for address, port, _ in self.tcp_calls},
            set(DEV01_OUTCOMES),
        )

    def test_probe_tcp_timeout_refusal_and_errors(self) -> None:
        with mock.patch.object(
            self.boundary.socket,
            "create_connection",
            side_effect=TimeoutError("timed out"),
        ) as connect:
            self.assertFalse(self.boundary.probe_tcp("192.168.0.10", 50000))
            connect.assert_called_once_with(("192.168.0.10", 50000), timeout=3.0)
        with mock.patch.object(
            self.boundary.socket,
            "create_connection",
            side_effect=ConnectionRefusedError(),
        ):
            self.assertFalse(self.boundary.probe_tcp("192.168.0.10", 50000))
        with mock.patch.object(
            self.boundary.socket,
            "create_connection",
            side_effect=socket.gaierror(
                socket.EAI_NONAME, "Name or service not known"
            ),
        ):
            with self.assertRaises(self.boundary.EvaluationError):
                self.boundary.probe_tcp("does-not-exist.invalid", 22)
        with mock.patch.object(
            self.boundary.socket,
            "create_connection",
            side_effect=OSError(errno.EHOSTUNREACH, "No route to host"),
        ):
            with self.assertRaises(self.boundary.EvaluationError):
                self.boundary.probe_tcp("192.168.0.10", 50000)


if __name__ == "__main__":
    unittest.main()
