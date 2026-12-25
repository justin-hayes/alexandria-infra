from __future__ import annotations

import subprocess
import sys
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

    def test_secret_fixture_is_rejected(self) -> None:
        result = self.run_validator("secrets", FIXTURES / "committed-secret.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret-like material", result.stderr)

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
