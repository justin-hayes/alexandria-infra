#!/usr/bin/env python3
"""Credential-free repository policy checks used by CI and local development."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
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
KNOWN_BAD_IDENTIFIER_FIXTURES: frozenset[Path] = frozenset()
TAILNET_NAME = re.compile(r"(?<![A-Za-z0-9])tail[0-9a-f]{4,}\.ts\.net\b", re.IGNORECASE)
IPV4_TOKEN = re.compile(
    r"(?<![0-9A-Za-z.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9A-Za-z])(?!\.?[0-9A-Za-z])"
)
TAILNET_IPV4_RANGE = ipaddress.ip_network("100.64.0.0/10")
ALLOWED_TAILNET_IPV4_NETWORK = ipaddress.ip_network("100.64.0.0/24")
ALLOWED_TAILNET_IPV4_ADDRESSES = frozenset({ipaddress.ip_address("100.100.100.100")})
# Split so this tracked script does not match its own identifier rule.
TAILNET_IPV6_PREFIX = "fd7a" + ":" + "115c" + ":" + "a1e0" + ":"
IPV6_TAILNET_TOKEN = re.compile(
    r"(?<![0-9A-Za-z:.])(?:"
    + re.escape(TAILNET_IPV6_PREFIX)
    + r")(?:[0-9a-f:]+(?:\.[0-9a-f]+)*)?"
    r"(?![0-9A-Za-z:])(?!\.?[0-9A-Za-z])",
    re.IGNORECASE,
)
ALLOWED_TAILNET_IPV6 = re.compile(
    r"^" + re.escape(TAILNET_IPV6_PREFIX) + r":[0-9a-f]{1,4}$",
    re.IGNORECASE,
)
_EMAIL_DOMAIN_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_EMAIL_TLD = r"(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])"
EMAIL_TOKEN = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@"
    + _EMAIL_DOMAIN_LABEL
    + r"(?:\."
    + _EMAIL_DOMAIN_LABEL
    + r")*\."
    + _EMAIL_TLD
    + r"(?![A-Za-z0-9-])"
)
ALLOWED_EMAIL_DOMAINS = ("justinhayes.me", "example.com")
ALLOWED_EMAIL_ADDRESSES = frozenset({"git@github.com"})
SYSTEMD_UNIT_STRINGS = frozenset({"postgresql@19-main.service"})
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
EVENT_TEXT_CAUSING_OBJECTS = (
    ("review", ("body",)),
    ("comment", ("body",)),
    ("pull_request", ("title", "body")),
    ("issue", ("title", "body")),
)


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
    return path.read_text(encoding="utf-8", errors="replace")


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


def email_domain_allowed(domain: str) -> bool:
    domain = domain.lower()
    if domain.endswith(".invalid"):
        return True
    return any(
        domain == allowed or domain.endswith(f".{allowed}")
        for allowed in ALLOWED_EMAIL_DOMAINS
    )


def identifier_kinds(line: str) -> list[str]:
    kinds: list[str] = []
    if TAILNET_NAME.search(line):
        kinds.append("tailnet name")
    for match in IPV4_TOKEN.finditer(line):
        try:
            address = ipaddress.ip_address(match.group(0))
        except ValueError:
            continue
        if address not in TAILNET_IPV4_RANGE:
            continue
        if (
            address in ALLOWED_TAILNET_IPV4_NETWORK
            or address in ALLOWED_TAILNET_IPV4_ADDRESSES
        ):
            continue
        kinds.append("tailnet IPv4 address")
        break
    for match in IPV6_TAILNET_TOKEN.finditer(line):
        if ALLOWED_TAILNET_IPV6.fullmatch(match.group(0)):
            continue
        kinds.append("tailnet IPv6 address")
        break
    for match in EMAIL_TOKEN.finditer(line):
        address = match.group(0)
        if address in SYSTEMD_UNIT_STRINGS or address in ALLOWED_EMAIL_ADDRESSES:
            continue
        domain = address.rsplit("@", 1)[1].lower()
        if email_domain_allowed(domain):
            continue
        kinds.append("email address")
        break
    return kinds


def check_identifiers(paths: Iterable[Path], skip_fixtures: bool = True) -> list[str]:
    failures: list[str] = []
    for path in iter_files(paths):
        if skip_fixtures and path in KNOWN_BAD_IDENTIFIER_FIXTURES:
            continue
        text = read_text(path)
        for line_number, line in enumerate(text.splitlines(), start=1):
            for kind in identifier_kinds(line):
                failures.append(report(path, f"line {line_number}: forbidden {kind}"))
    return failures


def event_owner_login(document: dict) -> str | None:
    repository = document.get("repository")
    if isinstance(repository, dict):
        owner = repository.get("owner")
        if isinstance(owner, dict):
            login = owner.get("login")
            if isinstance(login, str) and login:
                return login
    fallback = os.environ.get("GITHUB_REPOSITORY_OWNER")
    return fallback or None


def event_object_owned_by_owner(obj: dict, owner: str | None) -> bool:
    if owner is None:
        return True
    user = obj.get("user")
    if not isinstance(user, dict):
        return True
    login = user.get("login")
    if not isinstance(login, str):
        return True
    return login == owner


def check_event_text(path: Path) -> list[str]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return [report(path, "event file could not be read")]
    except UnicodeDecodeError:
        return [report(path, "event file is not valid JSON")]
    except json.JSONDecodeError as error:
        return [report(path, f"event file is not valid JSON: {error.msg}")]
    if not isinstance(document, dict):
        return [report(path, "event file must contain a JSON object")]
    failures: list[str] = []
    owner = event_owner_login(document)
    for object_name, fields in EVENT_TEXT_CAUSING_OBJECTS:
        target = document.get(object_name)
        if not isinstance(target, dict):
            continue
        if event_object_owned_by_owner(target, owner):
            for field in fields:
                text = target.get(field)
                if not isinstance(text, str):
                    continue
                field_path = f"{object_name}.{field}"
                for pattern in SECRET_PATTERNS:
                    if pattern.search(text):
                        failures.append(
                            report(
                                path,
                                f"{field_path}: secret-like material matches {pattern.pattern!r}",
                            )
                        )
                        break
                for line in text.splitlines():
                    for kind in identifier_kinds(line):
                        failures.append(report(path, f"{field_path}: forbidden {kind}"))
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
    elif check == "identifiers":
        failures = check_identifiers(paths or tracked_files(), skip_fixtures=paths is None)
    elif check == "event-text":
        failures = (
            check_event_text(paths[0])
            if paths
            else ["event-text requires a GitHub event JSON file path"]
        )
    elif check == "immutable":
        failures = check_immutable_references(paths or DEFAULT_SCAN_ROOTS)
    elif check == "ownership":
        failures = check_ownership(paths or [ROOT / "docs" / "validation" / "ownership.json"])
    else:
        failures = (
            check_secrets(paths or tracked_files(), skip_fixtures=paths is None)
            + check_identifiers(paths or tracked_files(), skip_fixtures=paths is None)
            + check_immutable_references(paths or DEFAULT_SCAN_ROOTS)
            + check_ownership([ROOT / "docs" / "validation" / "ownership.json"])
        )
    for failure in failures:
        print(f"ERROR: {failure}", file=sys.stderr)
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "check",
        choices=("all", "secrets", "identifiers", "event-text", "immutable", "ownership"),
    )
    parser.add_argument("paths", nargs="*", type=Path, help="optional files or directories to scan")
    args = parser.parse_args()
    paths = [path if path.is_absolute() else ROOT / path for path in args.paths]
    return run(args.check, paths or None)


if __name__ == "__main__":
    raise SystemExit(main())
