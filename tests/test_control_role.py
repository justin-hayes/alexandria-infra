from __future__ import annotations

import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]

CONTROL_ROLE_TERMS = ("dev01", "192.168.0.100", "trusted control machine")
SCANNED_FILES = frozenset({"README.md", "SECURITY.md", "CONTEXT.md"})
SCANNED_DIRECTORIES = ("docs/", "ansible/", "scripts/", "tofu/")
EXCLUDED_DIRECTORIES = ("docs/evidence/", "docs/adr/", "docs/research/")
EXCLUDED_FILES = frozenset(
    {
        "docs/platform/move-mouseion.md",
        "ansible/group_vars/all/vault.yml",
        "ansible/group_vars/all/bitwarden-vault.yml",
    }
)

ALLOWED = {
    "CONTEXT.md": "glossary (terms to avoid)",
    "docs/spec/k3s-platform.md": "specification ACCESS-11, DATA-04 and DATA-08",
    "docs/postgresql/README.md": "read-only database client (mouseion_readonly) documentation",
    "docs/postgresql/operations.md": "read-only database client (mouseion_readonly) documentation",
    "docs/postgresql/provisioning.md": "read-only database client (mouseion_readonly) documentation",
    "tofu/external/tailnet.tf": "tailnet policy keeps every non-control use of dev01",
    "docs/validation/README.md": (
        "boundary command documents both --machine dev01 and --machine control01 modes"
    ),
}

LEFTOVERS = {
    "README.md": 2,
    "ansible/files/talos/common.yaml": 1,
    "ansible/files/talos/controlplane.yaml": 1,
    "ansible/group_vars/database.yml": 2,
    "docs/bitwarden/runtime-authority.md": 1,
    "docs/garage/README.md": 2,
    "docs/garage/backup-and-recovery.md": 35,
    "docs/garage/operations.md": 6,
    "docs/garage/provisioning.md": 7,
    "docs/platform/alerting.md": 1,
    "docs/platform/argocd-oauth-app.md": 1,
    "docs/platform/break-glass-argocd-port-forward.md": 1,
    "docs/platform/desec-token.md": 1,
    "docs/platform/pause-mouseion-updates.md": 2,
    "docs/platform/private-dns-split.md": 10,
    "docs/platform/readonly-credential.md": 1,
    "docs/platform/rebuild-from-empty-nodes.md": 4,
    "docs/platform/recovery-bundle.md": 2,
    "docs/platform/return-to-git.md": 1,
    "docs/platform/rollback-or-rebuild.md": 1,
    "docs/platform/rotate-bootstrap-credentials.md": 1,
    "docs/platform/tailnet-policy.md": 5,
    "docs/platform/tailnet-routing.md": 4,
    "docs/platform/update-talos-nodes.md": 1,
    "scripts/issue-postgresql-certificate.sh": 1,
    "scripts/issue-readonly-credential.sh": 1,
    "scripts/setup-bitwarden-authority.sh": 2,
    "scripts/verify_boundary.py": 8,
    "tofu/main.tf": 1,
}


def tracked_paths(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{root} is not a git repository")
    return [item for item in result.stdout.decode().split("\0") if item]


def in_scan_scope(relative: str) -> bool:
    if relative in EXCLUDED_FILES:
        return False
    if relative in SCANNED_FILES:
        return True
    if relative.startswith(EXCLUDED_DIRECTORIES):
        return False
    if any(part in (".terraform", ".git") for part in Path(relative).parts):
        return False
    return relative.startswith(SCANNED_DIRECTORIES)


def scan_control_role_lines(root: Path) -> tuple[dict[str, int], list[str]]:
    counts: dict[str, int] = {}
    inspection_failures: list[str] = []
    for relative in tracked_paths(root):
        if not in_scan_scope(relative):
            continue
        path = root / relative
        try:
            mode = path.lstat().st_mode
        except OSError:
            inspection_failures.append(
                f"{relative}: cannot inspect tracked file (lstat failed)"
            )
            continue
        if not stat.S_ISREG(mode):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            inspection_failures.append(
                f"{relative}: cannot read tracked file"
            )
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            inspection_failures.append(
                f"{relative}: tracked file is not UTF-8 text"
            )
            continue
        if "\x00" in text:
            inspection_failures.append(
                f"{relative}: tracked file contains NUL bytes"
            )
            continue
        matches = sum(
            1
            for line in text.splitlines()
            if any(term in line.lower() for term in CONTROL_ROLE_TERMS)
        )
        if matches:
            counts[relative] = matches
    return counts, inspection_failures


def count_control_role_lines(root: Path) -> dict[str, int]:
    counts, inspection_failures = scan_control_role_lines(root)
    if inspection_failures:
        raise RuntimeError("; ".join(inspection_failures))
    return counts


def check_control_role(
    root: Path = ROOT,
    allowed: dict[str, str] = ALLOWED,
    leftovers: dict[str, int] = LEFTOVERS,
) -> list[str]:
    counts, inspection_failures = scan_control_role_lines(root)
    failures: list[str] = list(inspection_failures)
    for relative in sorted(set(counts) | set(leftovers)):
        if relative in allowed:
            continue
        actual = counts.get(relative, 0)
        if relative in leftovers:
            expected = leftovers[relative]
            if actual == expected:
                continue
            if actual > expected:
                failures.append(
                    f"{relative}: expected {expected} LEFTOVERS match(es), found {actual}; "
                    f"remove the new control-role mention(s) instead of raising the "
                    f"LEFTOVERS entry"
                )
            else:
                failures.append(
                    f"{relative}: expected {expected} LEFTOVERS match(es), found {actual}; "
                    f"lower or delete the LEFTOVERS entry"
                )
        elif actual:
            failures.append(
                f"{relative}: expected 0 control-role matches, found {actual}; "
                f"no ALLOWED or LEFTOVERS entry"
            )
    return failures


def write_temporary_repository(
    files: dict[str, str], *, untracked: dict[str, str] | None = None
) -> tempfile.TemporaryDirectory[str]:
    directory = tempfile.TemporaryDirectory()
    root = Path(directory.name)
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "--", "."], cwd=root, check=True)
    for relative, text in (untracked or {}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return directory


class ControlRoleTests(unittest.TestCase):
    def test_repository_mentions_are_allowed_or_counted(self) -> None:
        self.assertEqual(check_control_role(ROOT), [])

    def test_allowed_entries_have_reasons_and_no_overlap(self) -> None:
        for relative, reason in ALLOWED.items():
            self.assertTrue(reason.strip(), relative)
        self.assertFalse(set(ALLOWED) & set(LEFTOVERS))

    def test_scanner_counts_case_insensitive_matching_lines_in_scope(self) -> None:
        with write_temporary_repository(
            {
                "README.md": "One DEV01 line\nunrelated\n",
                "docs/guide.md": (
                    "dev01 and 192.168.0.100 on one line\n"
                    "Trusted Control Machine\n"
                    "no match here\n"
                ),
                "docs/adr/0001.md": "dev01\n",
                "docs/evidence/proof.md": "dev01\n",
                "docs/research/notes.md": "dev01\n",
                "docs/platform/move-mouseion.md": "dev01\n",
                "notes/outside.md": "dev01\n",
            },
            untracked={"docs/untracked.md": "dev01\n"},
        ) as directory:
            counts = count_control_role_lines(Path(directory))
        self.assertEqual(
            counts,
            {
                "README.md": 1,
                "docs/guide.md": 2,
            },
        )

    def test_more_matches_than_leftovers_entry_fails(self) -> None:
        with write_temporary_repository(
            {"docs/guide.md": "dev01\n192.168.0.100\nTrusted Control Machine\n"}
        ) as directory:
            failures = check_control_role(
                Path(directory), allowed={}, leftovers={"docs/guide.md": 1}
            )
        self.assertEqual(len(failures), 1)
        message = failures[0]
        self.assertIn("docs/guide.md", message)
        self.assertRegex(message, r"(?<!\d)1(?!\d)")
        self.assertRegex(message, r"(?<!\d)3(?!\d)")

    def test_fewer_matches_than_leftovers_entry_fails(self) -> None:
        with write_temporary_repository({"docs/guide.md": "dev01\n"}) as directory:
            failures = check_control_role(
                Path(directory), allowed={}, leftovers={"docs/guide.md": 4}
            )
        self.assertEqual(len(failures), 1)
        message = failures[0]
        self.assertIn("docs/guide.md", message)
        self.assertRegex(message, r"(?<!\d)4(?!\d)")
        self.assertRegex(message, r"(?<!\d)1(?!\d)")

    def test_matching_file_with_no_entry_fails(self) -> None:
        with write_temporary_repository(
            {"docs/unlisted.md": "dev01\n192.168.0.100\nTrusted Control Machine\n"}
        ) as directory:
            failures = check_control_role(Path(directory), allowed={}, leftovers={})
        self.assertEqual(len(failures), 1)
        message = failures[0]
        self.assertIn("docs/unlisted.md", message)
        self.assertRegex(message, r"(?<!\d)0(?!\d)")
        self.assertRegex(message, r"(?<!\d)3(?!\d)")

    def test_allowed_file_matches_are_permanently_allowed(self) -> None:
        with write_temporary_repository({"CONTEXT.md": "dev01\n" * 7}) as directory:
            failures = check_control_role(
                Path(directory),
                allowed={"CONTEXT.md": "glossary"},
                leftovers={},
            )
        self.assertEqual(failures, [])

    def test_unreadable_tracked_file_fails(self) -> None:
        with write_temporary_repository({"docs/guide.md": "dev01\n"}) as directory:
            root = Path(directory)
            original_read_bytes = Path.read_bytes

            def denied(path: Path) -> bytes:
                if path == root / "docs/guide.md":
                    raise PermissionError("denied")
                return original_read_bytes(path)

            with mock.patch.object(Path, "read_bytes", denied):
                failures = check_control_role(
                    root,
                    allowed={"docs/guide.md": "fixture"},
                    leftovers={},
                )
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("docs/guide.md", failures[0])
        self.assertIn("cannot read tracked file", failures[0])

    def test_non_utf8_tracked_file_fails(self) -> None:
        with write_temporary_repository({"docs/guide.md": "dev01\n"}) as directory:
            root = Path(directory)
            bad = root / "docs" / "bad.md"
            bad.write_bytes(b"\xff\xfe dev01\n")
            subprocess.run(
                ["git", "add", "docs/bad.md"], cwd=root, check=True
            )
            failures = check_control_role(
                root,
                allowed={},
                leftovers={"docs/guide.md": 1},
            )
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("docs/bad.md", failures[0])
        self.assertIn("not UTF-8", failures[0])


if __name__ == "__main__":
    unittest.main()
