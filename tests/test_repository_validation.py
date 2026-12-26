from __future__ import annotations

import json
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

    def run_event_text(self, document: dict) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "event.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return self.run_validator("event-text", path)

    def test_event_text_refuses_tailnet_name_and_token_in_each_field(self) -> None:
        tailnet = "tail" + "1a2b" + ".ts.net"
        token = "ghp" + "_" + "A1b2C3d4E5f6G7h8I9j0"
        for kind in ("issue", "pull_request", "comment", "review"):
            for field in ("title", "body"):
                for refused, rule in (
                    (tailnet, "tailnet name"),
                    (token, "secret-like material"),
                ):
                    with self.subTest(kind=kind, field=field, rule=rule):
                        payload = {"title": "Ordinary title", "body": "Ordinary body"}
                        payload[field] = refused
                        result = self.run_event_text({kind: payload})
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(f"{kind}.{field}", result.stderr)
                        self.assertIn(rule, result.stderr)
                        self.assertNotIn(refused, result.stderr)

    def test_event_text_allows_ordinary_text_and_empty_body(self) -> None:
        for kind in ("issue", "pull_request", "comment", "review"):
            for body in ("", None, "Update the validation guide and link the ADR."):
                with self.subTest(kind=kind, body=body):
                    result = self.run_event_text(
                        {kind: {"title": "Fix validation guide", "body": body}}
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_event_text_checks_parent_title_and_body(self) -> None:
        refused = "tail" + "1a2b" + ".ts.net"
        result = self.run_event_text(
            {
                "action": "submitted",
                "review": {"body": "Looks good"},
                "pull_request": {"title": refused, "body": "Ordinary description"},
            }
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pull_request.title", result.stderr)
        self.assertIn("tailnet name", result.stderr)
        self.assertNotIn(refused, result.stderr)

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
            "github: someone@github.com",
            "github subdomain: someone@users.github.com",
            "example: someone@example.com",
            "example subdomain: someone@docs.example.com",
            "invalid: someone@host.invalid",
            "systemd: postgresql@19-main.service",
            "lan ssh: justin@192.168.0.15",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text("\n".join(allowed_lines) + "\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_mutable_component_fixture_is_rejected(self) -> None:
        result = self.run_validator("immutable", FIXTURES / "mutable-component.yml")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mutable component reference", result.stderr)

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
