from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
VALIDATOR = ROOT / "scripts/validate_repository.py"
FIXTURES = ROOT / "tests/fixtures/policies"


class RepositoryValidationTests(unittest.TestCase):
    def run_validator(self, check: str, path: Path | None = None) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(VALIDATOR), check]
        if path is not None:
            command.append(str(path))
        return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)

    def test_repository_policy_passes(self) -> None:
        result = self.run_validator("all")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repository_identifiers_pass(self) -> None:
        result = self.run_validator("identifiers")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_secret_fixture_is_rejected(self) -> None:
        result = self.run_validator("secrets", FIXTURES / "committed-secret.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret-like material", result.stderr)

    def test_generated_tailnet_name_is_rejected_without_echoing_value(self) -> None:
        refused = "tail" + "1a2b" + ".ts.net"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text(f"host: {refused}\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tailnet name", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_tailnet_ipv4_address_is_rejected_without_echoing_value(self) -> None:
        refused = "100.64" + ".1.1"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text(f"address: {refused}\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tailnet IPv4 address", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_tailnet_ipv6_address_is_rejected_without_echoing_value(self) -> None:
        refused = "fd7a:115c:a1e0" + "::1:2"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text(f"address: {refused}\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tailnet IPv6 address", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_email_address_is_rejected_without_echoing_value(self) -> None:
        refused = "person" + "@" + "contractor.test"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text(f"contact: {refused}\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("email address", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_allowed_identifier_forms_pass(self) -> None:
        allowed_lines = (
            "tailnet: example.ts.net",
            "host: db01.example.ts.net",
            "placeholder: <tailnet>.ts.net",
            "test range start: 100.64.0.0",
            "test range middle: 100.64.0.128",
            "test range end: 100.64.0.255",
            "public dns: 100.100.100.100",
            "test ipv6: fd7a:115c:a1e0::1",
            "own domain: someone@justinhayes.me",
            "own subdomain: someone@mail.justinhayes.me",
            "github: git@github.com",
            "github url: git@github.com:justin-hayes/alexandria-infra.git",
            "example: someone@example.com",
            "example subdomain: someone@docs.example.com",
            "invalid: someone@host.invalid",
            "invalid subdomain: someone@sub.host.invalid",
            "systemd: postgresql@19-main.service",
            "systemd punctuation: postgresql@19-main.service.",
            "sentence punctuation: (someone@example.com), git@github.com.",
            "lan ssh: justin@192.168.0.15",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text("\n".join(allowed_lines) + "\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_other_github_email_addresses_are_rejected_without_echoing_value(self) -> None:
        refused_addresses = (
            "someone" + "@" + "github.com",
            "someone" + "@" + "users.github.com",
            "git" + "@" + "users.github.com",
        )
        for refused in refused_addresses:
            with self.subTest(address=refused):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "identifiers.txt"
                    path.write_text(f"contact: {refused}\n", encoding="utf-8")
                    result = self.run_validator("identifiers", path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("email address", result.stderr)
                self.assertNotIn(refused, result.stderr)

    def test_arbitrary_systemd_looking_suffix_is_rejected_without_echoing_value(self) -> None:
        for suffix in ("service", "socket", "timer", "target"):
            refused = "other" + "@" + f"unit.{suffix}"
            with self.subTest(suffix=suffix):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "identifiers.txt"
                    path.write_text(f"unit: {refused}\n", encoding="utf-8")
                    result = self.run_validator("identifiers", path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("email address", result.stderr)
                self.assertNotIn(refused, result.stderr)

    def test_sentence_punctuation_does_not_hide_refused_email(self) -> None:
        refused = "person" + "@" + "contractor.test"
        for punctuation in (".", ",", ";", ")", ":"):
            with self.subTest(punctuation=punctuation):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "identifiers.txt"
                    path.write_text(
                        f"Contact ({refused}){punctuation}\n", encoding="utf-8"
                    )
                    result = self.run_validator("identifiers", path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("email address", result.stderr)
                self.assertNotIn(refused, result.stderr)

    def test_sentence_punctuation_around_allowed_email_passes(self) -> None:
        lines = (
            "period: someone@example.com.",
            "comma: someone@example.com,",
            "semicolon: someone@example.com;",
            "parentheses: (someone@example.com),",
            "exact: git@github.com.",
            "unit: postgresql@19-main.service;",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_utf8_bytes_do_not_hide_refused_identifier(self) -> None:
        refused = "person" + "@" + "contractor.test"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.bin"
            path.write_bytes(
                b"description: \xff\xfe\n"
                + f"contact: {refused}\n".encode("utf-8")
            )
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("email address", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_dotted_tail_ipv6_addresses_are_rejected_without_echoing_value(self) -> None:
        refused_addresses = (
            "fd7a:115c:a1e0" + "::1" + "." + "2.3.4",
            "fd7a:115c:a1e0" + "::ffff:" + "192.0.2" + ".1",
        )
        for refused in refused_addresses:
            with self.subTest(address=refused):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "identifiers.txt"
                    path.write_text(f"address: ({refused}).\n", encoding="utf-8")
                    result = self.run_validator("identifiers", path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("tailnet IPv6 address", result.stderr)
                self.assertNotIn(refused, result.stderr)

    def test_mutable_component_fixture_is_rejected(self) -> None:
        result = self.run_validator("immutable", FIXTURES / "mutable-component.yml")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mutable component reference", result.stderr)

    def test_downloaded_providers_are_not_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = root / ".terraform/providers/README.yml"
            provider.parent.mkdir(parents=True)
            shutil.copy(FIXTURES / "mutable-component.yml", provider)
            self.assertEqual(self.run_validator("immutable", root).returncode, 0)

            shutil.copy(provider, root / "own.yml")
            self.assertNotEqual(self.run_validator("immutable", root).returncode, 0)

    def test_ownership_overlap_fixture_is_rejected(self) -> None:
        result = self.run_validator("ownership", FIXTURES / "ownership-overlap.json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("both bootstrap and reconciled", result.stderr)

    def test_resource_claim_overlap_fixture_is_rejected(self) -> None:
        result = self.run_validator(
            "ownership", FIXTURES / "ownership-resource-overlap.json"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("both bootstrap and reconciled", result.stderr)

    def test_malformed_claim_list_fixture_is_rejected(self) -> None:
        result = self.run_validator(
            "ownership", FIXTURES / "ownership-malformed-claims.json"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("resource_claims.bootstrap must be a list of strings", result.stderr)

    def test_malformed_claim_format_fixture_is_rejected(self) -> None:
        result = self.run_validator(
            "ownership", FIXTURES / "ownership-malformed-claim-format.json"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("malformed resource claim", result.stderr)


if __name__ == "__main__":
    unittest.main()
