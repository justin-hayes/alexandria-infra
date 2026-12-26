from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
README = ROOT / "README.md"
VALIDATOR = ROOT / "scripts/validate_repository.py"
FIXTURES = ROOT / "tests/fixtures/policies"
MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def readme_link_targets(text: str) -> list[str]:
    lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    targets: list[str] = []
    for match in MARKDOWN_LINK.finditer("\n".join(lines)):
        target = match.group(1).strip()
        if target.startswith("<") and ">" in target:
            target = target[1 : target.index(">")]
        else:
            target = target.split()[0] if target else target
        targets.append(target)
    return targets


def missing_relative_links(text: str, base: Path = ROOT) -> list[str]:
    missing: list[str] = []
    for target in readme_link_targets(text):
        if not target or target.startswith("#") or target.startswith("//"):
            continue
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
            continue
        path = target.split("#", 1)[0].split("?", 1)[0]
        if path and not (base / path).exists():
            missing.append(target)
    return missing


class RepositoryValidationTests(unittest.TestCase):
    def test_readme_relative_links_exist(self) -> None:
        missing = missing_relative_links(README.read_text(encoding="utf-8"))
        self.assertEqual(missing, [])

    def test_missing_relative_readme_link_is_rejected(self) -> None:
        missing = missing_relative_links(
            "[missing](docs/missing.md)\n"
            "[missing section](docs/missing.md#section)\n"
            "[present](CONTEXT.md)\n"
            "[anchor](#status)\n"
            "[external](https://example.com/missing.md)\n"
        )
        self.assertEqual(missing, ["docs/missing.md", "docs/missing.md#section"])

    def test_readme_sections_are_in_required_order(self) -> None:
        text = README.read_text(encoding="utf-8")
        sections = [
            line[3:].strip() for line in text.splitlines() if line.startswith("## ")
        ]
        self.assertEqual(
            sections,
            [
                "Introduction",
                "Architecture",
                "Highlights",
                "Status",
                "Repositories",
                "Finding your way around",
                "Licence",
            ],
        )
        self.assertIn("```mermaid", text)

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
