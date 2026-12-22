from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs/postgresql"
VALIDATOR = ROOT / "scripts/validate_repository.py"

REQUIREMENTS = tuple(f"DATA-{number:02d}" for number in range(1, 13)) + ("READY-06",)

REQUIRED_FILES = (
    "README.md",
    "provisioning.md",
    "backup-and-recovery.md",
    "operations.md",
)

CONTRACT_TERMS = (
    "PostgreSQL 19",
    "SCRAM-SHA-256",
    "sslmode=verify-full",
    "pgBackRest",
    "Healthchecks.io",
    "100 GiB",
    "15 minutes",
    "eight hours",
    "Four complete chains",
    "postgres.infra.justinhayes.me",
    "192.168.0.15",
    "archive_timeout = 300",
    "--archive-mode=off",
    "CONNECTION LIMIT 20",
)


class PostgresqlProcedureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.documents = {name: (DOCS / name).read_text() for name in REQUIRED_FILES}
        cls.text = "\n".join(cls.documents.values())

    def test_required_documents_exist(self) -> None:
        for name in REQUIRED_FILES:
            self.assertTrue((DOCS / name).is_file(), f"docs/postgresql/{name} is missing")

    def test_every_requirement_is_traced(self) -> None:
        for requirement in REQUIREMENTS:
            self.assertGreaterEqual(
                self.text.count(requirement),
                2,
                f"{requirement} must appear in the traceability table and in a procedure",
            )

    def test_contract_terms_are_present(self) -> None:
        for term in CONTRACT_TERMS:
            self.assertIn(term, self.text, f"procedures must state {term!r}")

    def test_superseded_placement_is_gone(self) -> None:
        for term in ("services01", "192.168.0.14", "PostgreSQL 17", "LUKS2"):
            self.assertNotIn(term, self.text, f"{term!r} was superseded by ADR 0004")

    def test_procedures_expose_no_secret_material(self) -> None:
        result = subprocess.run(
            [sys.executable, str(VALIDATOR), "secrets", str(DOCS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
