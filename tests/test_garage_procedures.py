from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs/garage"
SPECIFICATION = ROOT / "docs/spec/k3s-platform.md"
VALIDATOR = ROOT / "scripts/validate_repository.py"

REQUIREMENTS = tuple(f"OBJ-{number:02d}" for number in range(1, 13))
UNTRACED = set(REQUIREMENTS) - {
    "OBJ-01",
    "OBJ-02",
    "OBJ-03",
    "OBJ-04",
    "OBJ-05",
    "OBJ-06",
    "OBJ-07",
    "OBJ-08",
    "OBJ-09",
    "OBJ-10",
    "OBJ-12",
}

REQUIRED_FILES = ("README.md",)


class GarageProcedureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.documents = {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted(DOCS.glob("*.md"))
        }
        cls.procedure_text = "\n".join(
            text for name, text in cls.documents.items() if name != "README.md"
        )
        cls.specification = SPECIFICATION.read_text(encoding="utf-8")

    def test_required_documents_exist(self) -> None:
        for name in REQUIRED_FILES:
            self.assertTrue((DOCS / name).is_file(), f"docs/garage/{name} is missing")

    def test_every_requirement_is_traced(self) -> None:
        for requirement in REQUIREMENTS:
            if requirement in UNTRACED:
                self.assertNotIn(
                    requirement,
                    self.procedure_text,
                    f"{requirement} is in UNTRACED but already has a procedure",
                )
            else:
                self.assertIn(
                    requirement,
                    self.procedure_text,
                    f"{requirement} must appear in a Garage procedure document",
                )

    def test_untraced_list_is_current(self) -> None:
        for requirement in UNTRACED:
            self.assertNotIn(
                requirement,
                self.procedure_text,
                f"{requirement} is in UNTRACED but already has a procedure",
            )

    def test_every_requirement_is_in_the_specification(self) -> None:
        for requirement in REQUIREMENTS:
            self.assertIn(
                requirement,
                self.specification,
                f"{requirement} must appear in docs/spec/k3s-platform.md",
            )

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
