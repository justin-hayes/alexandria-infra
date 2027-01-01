from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
RUNBOOK = ROOT / "docs/workstation/README.md"
README = ROOT / "README.md"
REQUIRED_SECTIONS = [
    "## What it is",
    "## Firmware settings",
    "## Rebuild from an empty disk",
    "## Pair a client",
    "## Wake and sleep",
    "## Update",
    "## Go back to an older kernel",
    "## When the desktop does not start",
    "## Restore user state by hand",
]
EXPECTED_REFERENCES = {
    "ansible/playbooks/workstation-kickstart.yml",
    "ansible/playbooks/workstation-wake.yml",
    "ansible/playbooks/workstation.yml",
    "ansible/playbooks/workstation-check.yml",
    "ansible/playbooks/workstation-update.yml",
    "scripts/recovery_bundle.py",
}
REFERENCE_PATTERN = re.compile(
    r"(?:ansible/)?playbooks/[A-Za-z0-9_./-]+\.yml"
    r"|scripts/[A-Za-z0-9_.-]+\.(?:py|sh)"
)
MAC_ADDRESS = re.compile(r"(?i)(?<![0-9a-f])(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?![0-9a-f])")
TAILNET_NAME = re.compile(
    r"(?<![A-Za-z0-9])tail[0-9a-f]{4,}\.ts\.net\b", re.IGNORECASE
)


def normalize_reference(reference: str) -> str:
    if reference.startswith("playbooks/"):
        return f"ansible/{reference}"
    return reference


class WorkstationRunbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = RUNBOOK.read_text(encoding="utf-8")
        cls.readme = README.read_text(encoding="utf-8")

    def test_required_sections_are_in_order(self) -> None:
        headings = [
            line for line in self.text.splitlines() if line.startswith("## ")
        ]
        self.assertEqual(headings, REQUIRED_SECTIONS)

    def test_every_named_script_and_playbook_exists(self) -> None:
        found = {
            normalize_reference(match.group(0))
            for match in REFERENCE_PATTERN.finditer(self.text)
        }
        self.assertTrue(EXPECTED_REFERENCES.issubset(found), EXPECTED_REFERENCES - found)
        for reference in sorted(found):
            self.assertTrue(
                (ROOT / reference).is_file(),
                f"runbook names {reference}, which does not exist",
            )

    def test_document_contains_no_private_identifiers(self) -> None:
        match = MAC_ADDRESS.search(self.text)
        self.assertIsNone(
            match, "runbook contains a hardware address"
        )
        self.assertNotIn("/dev/disk/by-id/", self.text)
        match = TAILNET_NAME.search(self.text)
        self.assertIsNone(match, "runbook contains a tailnet name")

    def test_readme_links_runbook(self) -> None:
        self.assertIn("(docs/workstation/README.md)", self.readme)


if __name__ == "__main__":
    unittest.main()
