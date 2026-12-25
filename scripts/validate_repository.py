#!/usr/bin/env python3
"""Credential-free repository policy checks used by CI and local development."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from ownership import OwnershipError, ownership_overlaps, parse_ownership_document


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCAN_ROOTS = (ROOT / "ansible", ROOT / "tofu", ROOT / ".github")
FIXTURE_ROOT = ROOT / "tests" / "fixtures" / "policies"
KNOWN_BAD_SECRET_FIXTURES = frozenset({FIXTURE_ROOT / "committed-secret.txt"})
SECRET_PATTERNS = (
    re.compile(r"(?:gh[pousr]|github_pat|AKIA)[A-Za-z0-9_\-]{12,}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(
        r"(?im)^\s*[A-Za-z0-9_.-]*(?:password|secret|token|private[_-]?key|"
        r"api[_-]?key|access[_-]?key)\s*[:=]\s*[\"']?"
        r"(?!dry-run|short-lived|replace-with|example|dummy|test)"
        r"[A-Za-z0-9+/=_-]{20,}[\"']?\s*(?:#.*)?$"
    ),
)
EXACT_COMMIT = re.compile(r"^[0-9a-f]{40}$")
MUTABLE_VERSION = re.compile(
    r"(?:version|ref|revision|tag)\s*[:=]\s*[\"']?"
    r"(?:latest|stable|main|master|HEAD|\*|[~^><])",
    re.IGNORECASE,
)
MUTABLE_ACTION = re.compile(r"uses:\s*[^\s@]+@(?![0-9a-f]{40}\b)[^\s]+")


def iter_files(paths: Iterable[Path]) -> Iterable[Path]:
    for path in paths:
        if path.is_file():
            yield path
        elif path.is_dir():
            # .terraform/ holds downloaded providers, which this repository does not own.
            yield from sorted(
                item
                for item in path.rglob("*")
                if item.is_file() and ".terraform" not in item.relative_to(path).parts
            )


def tracked_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    return [ROOT / item for item in result.stdout.decode().split("\0") if item]


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ""


def report(path: Path, message: str) -> str:
    try:
        display = path.relative_to(ROOT)
    except ValueError:
        display = path
    return f"{display}: {message}"


def check_secrets(paths: Iterable[Path], skip_fixtures: bool = True) -> list[str]:
    failures: list[str] = []
    for path in iter_files(paths):
        relative = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        if skip_fixtures and path in KNOWN_BAD_SECRET_FIXTURES:
            continue
        if relative.as_posix() == "ansible/group_vars/all/vault.yml":
            failures.append(report(path, "vault.yml must not be committed"))
            continue
        text = read_text(path)
        for pattern in SECRET_PATTERNS:
            match = pattern.search(text)
            if not match:
                continue
            if path.name == "vault.yml.example" and "replace-with-" in text:
                continue
            failures.append(report(path, f"secret-like material matches {pattern.pattern!r}"))
            break
    return failures


def check_immutable_references(paths: Iterable[Path]) -> list[str]:
    failures: list[str] = []
    for path in iter_files(paths):
        text = read_text(path)
        for line_number, line in enumerate(text.splitlines(), start=1):
            if MUTABLE_VERSION.search(line):
                failures.append(report(path, f"line {line_number} has a mutable component reference"))
            if path.suffix in {".yml", ".yaml"} and MUTABLE_ACTION.search(line):
                failures.append(report(path, f"line {line_number} uses an unpinned GitHub Action"))
        if path.name == "requirements.yml":
            lines = text.splitlines()
            for index, line in enumerate(lines):
                if "type: git" not in line:
                    continue
                for offset, candidate in enumerate(lines[index + 1 :], start=index + 2):
                    if candidate.startswith("  - name:"):
                        break
                    match = re.match(r"\s*version:\s*[\"']?([^\s\"']+)", candidate)
                    if match and not EXACT_COMMIT.fullmatch(match.group(1)):
                        failures.append(
                            report(path, f"line {offset} uses a mutable Git dependency reference")
                        )
                        break
    return failures


def check_ownership(paths: Iterable[Path]) -> list[str]:
    failures: list[str] = []
    for path in iter_files(paths):
        try:
            document = json.loads(read_text(path))
        except json.JSONDecodeError as error:
            failures.append(report(path, f"ownership document is not valid JSON: {error.msg}"))
            continue
        try:
            ownership = parse_ownership_document(document)
        except OwnershipError as error:
            failures.append(report(path, str(error)))
            continue
        overlaps = ownership_overlaps(ownership)
        for resource in overlaps["capabilities"]:
            failures.append(report(path, f"{resource!r} is owned by both bootstrap and reconciled"))
        for resource in overlaps["resource_claims"]:
            failures.append(
                report(
                    path,
                    f"resource claim {resource!r} is owned by both bootstrap and reconciled",
                )
            )
    return failures


def run(check: str, paths: list[Path] | None = None) -> int:
    if check == "secrets":
        failures = check_secrets(paths or tracked_files(), skip_fixtures=paths is None)
    elif check == "immutable":
        failures = check_immutable_references(paths or DEFAULT_SCAN_ROOTS)
    elif check == "ownership":
        failures = check_ownership(paths or [ROOT / "docs" / "validation" / "ownership.json"])
    else:
        failures = (
            check_secrets(paths or tracked_files(), skip_fixtures=paths is None)
            + check_immutable_references(paths or DEFAULT_SCAN_ROOTS)
            + check_ownership([ROOT / "docs" / "validation" / "ownership.json"])
        )
    for failure in failures:
        print(f"ERROR: {failure}", file=sys.stderr)
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=("all", "secrets", "immutable", "ownership"))
    parser.add_argument("paths", nargs="*", type=Path, help="optional files or directories to scan")
    args = parser.parse_args()
    paths = [path if path.is_absolute() else ROOT / path for path in args.paths]
    return run(args.check, paths or None)


if __name__ == "__main__":
    raise SystemExit(main())
