from __future__ import annotations

import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/issue-postgresql-certificate.sh"
DOCS = ROOT / "docs/postgresql"
DEFAULT_NAME = "postgres.infra.justinhayes.me"
DEFAULT_ADDRESS = "192.168.0.15"
VAULT_NAMES = (
    "vault_postgresql_ca_key",
    "vault_postgresql_server_cert",
    "vault_postgresql_server_key",
)


class PostgresqlCertificateTests(unittest.TestCase):
    def run_script(self, *args: object, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(SCRIPT), *(str(arg) for arg in args)],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )

    def run_ok(self, *args: object, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
        result = self.run_script(*args, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def run_openssl(self, *args: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["openssl", *(str(arg) for arg in args)],
            capture_output=True,
            text=True,
            check=False,
        )

    def init_ca(self, parent: Path) -> Path:
        ca_dir = parent / "ca"
        self.run_ok("init-ca", "--out", ca_dir)
        return ca_dir

    def issue(self, ca_dir: Path, out_dir: Path, *extra: object) -> subprocess.CompletedProcess[str]:
        return self.run_script(
            "issue", "--ca-dir", ca_dir, "--out", out_dir, *extra
        )

    def verify(
        self, ca_cert: Path, server_cert: Path, *, hostname: str | None = None, ip: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        args: list[object] = ["verify", "-CAfile", ca_cert]
        if hostname is not None:
            args.extend(["-verify_hostname", hostname])
        if ip is not None:
            args.extend(["-verify_ip", ip])
        args.append(server_cert)
        return self.run_openssl(*args)

    def test_issued_certificate_verifies_for_default_name_and_address(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = self.init_ca(work)
            server_dir = work / "server"
            result = self.issue(ca_dir, server_dir)
            self.assertEqual(result.returncode, 0, result.stderr)

            ca_cert = ca_dir / "ca.crt"
            server_cert = server_dir / "server.crt"
            self.assertEqual(self.verify(ca_cert, server_cert, hostname=DEFAULT_NAME).returncode, 0)
            self.assertEqual(self.verify(ca_cert, server_cert, ip=DEFAULT_ADDRESS).returncode, 0)
            self.assertNotEqual(
                self.verify(ca_cert, server_cert, hostname="wrong.infra.justinhayes.me").returncode,
                0,
            )

    def test_name_and_address_options_override_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = self.init_ca(work)
            server_dir = work / "server"
            result = self.issue(
                ca_dir,
                server_dir,
                "--name",
                "db.example.test",
                "--address",
                "192.168.0.99",
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            ca_cert = ca_dir / "ca.crt"
            server_cert = server_dir / "server.crt"
            self.assertEqual(self.verify(ca_cert, server_cert, hostname="db.example.test").returncode, 0)
            self.assertEqual(self.verify(ca_cert, server_cert, ip="192.168.0.99").returncode, 0)
            self.assertNotEqual(self.verify(ca_cert, server_cert, hostname=DEFAULT_NAME).returncode, 0)
            self.assertNotEqual(self.verify(ca_cert, server_cert, ip=DEFAULT_ADDRESS).returncode, 0)

    def test_server_certificate_is_valid_for_365_days(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = self.init_ca(work)
            server_dir = work / "server"
            result = self.issue(ca_dir, server_dir)
            self.assertEqual(result.returncode, 0, result.stderr)

            dates = self.run_openssl(
                "x509", "-in", server_dir / "server.crt", "-noout", "-startdate", "-enddate"
            )
            self.assertEqual(dates.returncode, 0, dates.stderr)
            values = {}
            for line in dates.stdout.splitlines():
                label, _, value = line.partition("=")
                values[label.strip()] = datetime.strptime(
                    value.strip(), "%b %d %H:%M:%S %Y %Z"
                ).replace(tzinfo=timezone.utc)
            self.assertEqual(values["notAfter"] - values["notBefore"], timedelta(days=365))

    def test_server_certificate_cannot_sign_another_certificate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = self.init_ca(work)
            server_dir = work / "server"
            result = self.issue(ca_dir, server_dir)
            self.assertEqual(result.returncode, 0, result.stderr)

            text = self.run_openssl(
                "x509", "-in", server_dir / "server.crt", "-noout", "-text"
            )
            self.assertEqual(text.returncode, 0, text.stderr)
            self.assertIn("CA:FALSE", text.stdout)
            self.assertNotIn("CA:TRUE", text.stdout)
            self.assertNotIn("Certificate Sign", text.stdout)
            self.assertIn("TLS Web Server Authentication", text.stdout)

    def test_issuing_twice_from_one_ca_gives_two_verifiable_certificates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = self.init_ca(work)
            first_dir = work / "server-1"
            second_dir = work / "server-2"
            for out_dir in (first_dir, second_dir):
                result = self.issue(ca_dir, out_dir)
                self.assertEqual(result.returncode, 0, result.stderr)

            ca_cert = ca_dir / "ca.crt"
            for out_dir in (first_dir, second_dir):
                self.assertEqual(
                    self.verify(ca_cert, out_dir / "server.crt", hostname=DEFAULT_NAME).returncode,
                    0,
                )
                self.assertEqual(
                    self.verify(ca_cert, out_dir / "server.crt", ip=DEFAULT_ADDRESS).returncode,
                    0,
                )

            serials = [
                self.run_openssl(
                    "x509", "-in", out_dir / "server.crt", "-noout", "-serial"
                ).stdout
                for out_dir in (first_dir, second_dir)
            ]
            self.assertNotEqual(serials[0], serials[1])
            self.assertTrue((ca_dir / "ca.srl").is_file())

    def test_private_keys_have_mode_0600_and_are_never_printed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = work / "ca"
            init_result = self.run_ok("init-ca", "--out", ca_dir)
            server_dir = work / "server"
            issue_result = self.run_script("issue", "--ca-dir", ca_dir, "--out", server_dir)
            self.assertEqual(issue_result.returncode, 0, issue_result.stderr)

            for key in (ca_dir / "ca.key", server_dir / "server.key"):
                self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600, str(key))
            self.assertEqual(stat.S_IMODE(ca_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(server_dir.stat().st_mode), 0o700)

            output = init_result.stdout + init_result.stderr + issue_result.stdout + issue_result.stderr
            self.assertNotIn("PRIVATE KEY", output)
            for key in (ca_dir / "ca.key", server_dir / "server.key"):
                for line in key.read_text().splitlines():
                    stripped = line.strip()
                    if stripped and not stripped.startswith("-----"):
                        self.assertNotIn(stripped, output)

    def test_existing_files_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = work / "ca"
            self.run_ok("init-ca", "--out", ca_dir)

            existing_ca = work / "existing-ca"
            existing_ca.mkdir()
            sentinel = "do not overwrite\n"
            (existing_ca / "ca.crt").write_text(sentinel)
            result = self.run_script("init-ca", "--out", existing_ca)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((existing_ca / "ca.crt").read_text(), sentinel)
            self.assertFalse((existing_ca / "ca.key").exists())

            for name in ("server.key", "server.crt"):
                out_dir = work / f"existing-{name}"
                out_dir.mkdir()
                (out_dir / name).write_text(sentinel)
                result = self.issue(ca_dir, out_dir)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((out_dir / name).read_text(), sentinel)
                other = "server.crt" if name == "server.key" else "server.key"
                self.assertFalse((out_dir / other).exists())

    def test_output_and_ca_directories_inside_repository_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            ca_dir = self.init_ca(work)

            refused_out = ROOT / "tests" / ".certificate-test-output"
            self.addCleanup(shutil.rmtree, refused_out, True)
            result = self.run_script("init-ca", "--out", refused_out)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(refused_out.exists())

            result = self.run_script("issue", "--ca-dir", ca_dir, "--out", refused_out)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(refused_out.exists())

            refused_ca = ROOT / "tests" / ".certificate-test-ca"
            self.addCleanup(shutil.rmtree, refused_ca, True)
            outside_out = work / "outside-out"
            result = self.run_script("issue", "--ca-dir", refused_ca, "--out", outside_out)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(refused_ca.exists())
            self.assertFalse(outside_out.exists())

            link = work / "repo-link"
            link.symlink_to(ROOT / "tests", target_is_directory=True)
            linked_out = link / ".certificate-symlink-output"
            self.addCleanup(shutil.rmtree, ROOT / "tests" / ".certificate-symlink-output", True)
            result = self.run_script("init-ca", "--out", linked_out)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((ROOT / "tests" / ".certificate-symlink-output").exists())

    def test_help_documents_file_names(self) -> None:
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0)
        for name in ("ca.key", "ca.crt", "ca.srl", "server.key", "server.crt"):
            self.assertIn(name, result.stdout)

    def test_procedures_document_script_and_vault_storage(self) -> None:
        provisioning = (DOCS / "provisioning.md").read_text()
        operations = (DOCS / "operations.md").read_text()
        for text in (provisioning, operations):
            self.assertIn("scripts/issue-postgresql-certificate.sh", text)
            for name in VAULT_NAMES:
                self.assertIn(name, text)
        self.assertIn("ansible/files/postgresql-ca.crt", provisioning)
        for name in ("ca.key", "ca.crt", "ca.srl", "server.key", "server.crt"):
            self.assertIn(name, provisioning)


if __name__ == "__main__":
    unittest.main()
