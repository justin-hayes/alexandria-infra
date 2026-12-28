from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
README = ROOT / "README.md"
VALIDATOR = ROOT / "scripts/validate_repository.py"
FIXTURES = ROOT / "tests/fixtures/policies"
MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
REFERENCE_DEFINITION = re.compile(r"^\s{0,3}\[([^\]]+)\]:\s*(<[^>]*>|\S+)")
# Every place that names the Talos version. Renovate updates them together.
TALOS_VERSION_PLACES = {
    "ansible/group_vars/all/vars.yml": r"^talos_version: (\d+\.\d+\.\d+)$",
    "ansible/files/talos/common.yaml": r"nocloud-installer/[0-9a-f]+:v(\d+\.\d+\.\d+)$",
    "tofu/main.tf": r"factory\.talos\.dev/image/[0-9a-f]+/v(\d+\.\d+\.\d+)/",
    ".github/workflows/validate.yml": r"talos/releases/download/v(\d+\.\d+\.\d+)/talosctl",
}


def tracked_paths(base: Path = ROOT) -> set[str]:
    result = subprocess.run(
        ["git", "-C", str(base), "ls-files", "-z"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return set()
    return {item for item in result.stdout.decode().split("\0") if item}


def markdown_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        return target[1 : target.index(">")]
    return target.split()[0] if target else target


def readme_link_targets(text: str) -> list[str]:
    lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    targets = [
        markdown_target(match.group(1))
        for match in MARKDOWN_LINK.finditer("\n".join(lines))
    ]
    for line in lines:
        match = REFERENCE_DEFINITION.match(line)
        if match:
            targets.append(markdown_target(match.group(2)))
    return targets


def missing_relative_links(text: str, base: Path = ROOT) -> list[str]:
    tracked = tracked_paths(base)
    resolved_base = base.resolve()
    missing: list[str] = []
    for target in readme_link_targets(text):
        if not target or target.startswith("#") or target.startswith("//"):
            continue
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
            continue
        path = target.split("#", 1)[0].split("?", 1)[0]
        if not path:
            continue
        candidate = base / path
        if not candidate.exists():
            missing.append(target)
            continue
        try:
            relative = candidate.resolve().relative_to(resolved_base).as_posix()
        except ValueError:
            missing.append(target)
            continue
        if candidate.is_dir():
            prefix = "" if relative == "." else relative.rstrip("/") + "/"
            is_tracked = any(item.startswith(prefix) for item in tracked)
        else:
            is_tracked = relative in tracked
        if not is_tracked:
            missing.append(target)
    return missing


def talos_versions(texts: dict[str, str]) -> set[str]:
    versions: set[str] = set()
    for path, pattern in TALOS_VERSION_PLACES.items():
        found = re.findall(pattern, texts[path], re.MULTILINE)
        if len(found) != 1:
            raise ValueError(f"{path} must name the Talos version exactly once")
        versions.update(found)
    return versions


class RepositoryValidationTests(unittest.TestCase):
    def talos_version_texts(self) -> dict[str, str]:
        return {
            path: (ROOT / path).read_text(encoding="utf-8")
            for path in TALOS_VERSION_PLACES
        }

    def test_every_talos_place_names_one_version(self) -> None:
        self.assertEqual(len(talos_versions(self.talos_version_texts())), 1)

    def test_changing_any_one_talos_place_is_rejected(self) -> None:
        texts = self.talos_version_texts()
        (version,) = talos_versions(texts)
        for path in TALOS_VERSION_PLACES:
            with self.subTest(path=path):
                changed = dict(texts)
                changed[path] = texts[path].replace(version, "1.15.999")
                self.assertEqual(talos_versions(changed), {version, "1.15.999"})

    def test_readme_relative_links_exist(self) -> None:
        missing = missing_relative_links(README.read_text(encoding="utf-8"))
        self.assertEqual(missing, [])

    def test_missing_relative_readme_link_is_rejected(self) -> None:
        missing = missing_relative_links(
            "[missing](docs/missing.md)\n"
            "[missing section](docs/missing.md#section)\n"
            "[present](CONTEXT.md)\n"
            "[present directory](docs/adr/)\n"
            "[anchor](#status)\n"
            "[external](https://example.com/missing.md)\n"
        )
        self.assertEqual(missing, ["docs/missing.md", "docs/missing.md#section"])

    def test_missing_reference_style_readme_link_is_rejected(self) -> None:
        missing = missing_relative_links(
            "[missing][ref]\n"
            "[present reference]: CONTEXT.md \"Context\"\n"
            "[missing reference]: docs/missing-reference.md\n"
        )
        self.assertEqual(missing, ["docs/missing-reference.md"])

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

    def run_validator(
        self,
        check: str,
        path: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(VALIDATOR), check]
        if path is not None:
            command.append(str(path))
        return subprocess.run(
            command,
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def test_repository_policy_passes(self) -> None:
        result = self.run_validator("all")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repository_identifiers_pass(self) -> None:
        result = self.run_validator("identifiers")
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_event_text(
        self, document: dict, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "event.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return self.run_validator("event-text", path, env=env)

    def event_payload(
        self,
        kind: str,
        *,
        owner: str = "repo-owner",
        author: str = "repo-owner",
        issue_title: object = "Ordinary issue title",
        issue_body: object = "Ordinary issue body",
        pull_request_title: object = "Ordinary pull request title",
        pull_request_body: object = "Ordinary pull request body",
        comment_body: object = "Ordinary comment body",
        review_body: object = "Ordinary review body",
    ) -> dict:
        repository = {"owner": {"login": owner}}
        issue = {
            "title": issue_title,
            "body": issue_body,
            "user": {"login": author},
        }
        pull_request = {
            "title": pull_request_title,
            "body": pull_request_body,
            "user": {"login": author},
        }
        comment = {"body": comment_body, "user": {"login": author}}
        review = {"body": review_body, "user": {"login": author}}
        if kind == "issues":
            return {"action": "opened", "issue": issue, "repository": repository}
        if kind == "pull_request":
            return {
                "action": "opened",
                "pull_request": pull_request,
                "repository": repository,
            }
        if kind == "issue_comment":
            return {
                "action": "created",
                "issue": issue,
                "comment": comment,
                "repository": repository,
            }
        if kind == "pull_request_review_comment":
            return {
                "action": "created",
                "pull_request": pull_request,
                "comment": comment,
                "repository": repository,
            }
        if kind == "pull_request_review":
            return {
                "action": "submitted",
                "pull_request": pull_request,
                "review": review,
                "repository": repository,
            }
        raise ValueError(kind)

    def test_event_text_refuses_tailnet_name_and_token_in_each_causing_field(self) -> None:
        tailnet = "tail" + "1a2b" + ".ts.net"
        token = "ghp" + "_" + "A1b2C3d4E5f6G7h8I9j0"
        cases = (
            ("issues", ("issue.title", "issue.body")),
            ("pull_request", ("pull_request.title", "pull_request.body")),
            ("issue_comment", ("comment.body",)),
            ("pull_request_review_comment", ("comment.body",)),
            ("pull_request_review", ("review.body",)),
        )
        field_arguments = {
            "issue.title": "issue_title",
            "issue.body": "issue_body",
            "pull_request.title": "pull_request_title",
            "pull_request.body": "pull_request_body",
            "comment.body": "comment_body",
            "review.body": "review_body",
        }
        for kind, fields in cases:
            for field in fields:
                for refused, rule in (
                    (tailnet, "tailnet name"),
                    (token, "secret-like material"),
                ):
                    with self.subTest(kind=kind, field=field, rule=rule):
                        payload = self.event_payload(
                            kind, **{field_arguments[field]: refused}
                        )
                        result = self.run_event_text(payload)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(field, result.stderr)
                        self.assertIn(rule, result.stderr)
                        self.assertNotIn(refused, result.stderr)

    def test_event_text_allows_ordinary_text_and_empty_body(self) -> None:
        cases = (
            ("issues", "issue_body"),
            ("pull_request", "pull_request_body"),
            ("issue_comment", "comment_body"),
            ("pull_request_review_comment", "comment_body"),
            ("pull_request_review", "review_body"),
        )
        for kind, body_key in cases:
            for body in ("", None, "Update the validation guide and link the ADR."):
                with self.subTest(kind=kind, body=body):
                    payload = self.event_payload(kind, **{body_key: body})
                    result = self.run_event_text(payload)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_event_text_skips_other_author_text(self) -> None:
        refused = "tail" + "1a2b" + ".ts.net"
        cases = (
            ("issues", "issue_title", "issue_body"),
            ("pull_request", "pull_request_title", "pull_request_body"),
            ("issue_comment", "comment_body", None),
            ("pull_request_review_comment", "comment_body", None),
            ("pull_request_review", "review_body", None),
        )
        for kind, first_key, second_key in cases:
            kwargs: dict[str, object] = {"author": "other-person", first_key: refused}
            if second_key is not None:
                kwargs[second_key] = refused
            with self.subTest(kind=kind):
                result = self.run_event_text(self.event_payload(kind, **kwargs))
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_event_text_skips_parent_and_uncausing_text(self) -> None:
        refused = "tail" + "1a2b" + ".ts.net"
        cases = (
            ("issue_comment", "issue_title", "issue_body"),
            ("pull_request_review_comment", "pull_request_title", "pull_request_body"),
            ("pull_request_review", "pull_request_title", "pull_request_body"),
        )
        for kind, first_key, second_key in cases:
            payload = self.event_payload(
                kind, **{first_key: refused, second_key: refused}
            )
            with self.subTest(kind=kind):
                result = self.run_event_text(payload)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_event_text_scans_minimal_payload_without_author_metadata(self) -> None:
        refused = "tail" + "1a2b" + ".ts.net"
        result = self.run_event_text({"issue": {"title": refused, "body": "Ordinary"}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("issue.title", result.stderr)
        self.assertIn("tailnet name", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_event_text_uses_repository_owner_environment_fallback(self) -> None:
        refused = "tail" + "1a2b" + ".ts.net"
        env = os.environ.copy()
        env["GITHUB_REPOSITORY_OWNER"] = "repo-owner"
        other_author = self.run_event_text(
            {"comment": {"body": refused, "user": {"login": "other-person"}}},
            env=env,
        )
        self.assertEqual(other_author.returncode, 0, other_author.stderr)
        owner_author = self.run_event_text(
            {"comment": {"body": refused, "user": {"login": "repo-owner"}}},
            env=env,
        )
        self.assertNotEqual(owner_author.returncode, 0)
        self.assertIn("comment.body", owner_author.stderr)
        self.assertIn("tailnet name", owner_author.stderr)
        self.assertNotIn(refused, owner_author.stderr)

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

    def test_tailnet_ipv4_sentence_period_is_rejected_without_echoing_value(self) -> None:
        refused = "100.65" + ".1.2"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text(f"Use address {refused}.\n", encoding="utf-8")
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

    def test_tailnet_ipv6_dotted_tail_is_rejected_without_echoing_value(self) -> None:
        refused = "fd7a:115c:a1e0" + "::1.2.3.4"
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

    def test_other_github_addresses_are_rejected_without_echoing_value(self) -> None:
        refused_addresses = (
            "someone" + "@" + "github.com",
            "someone" + "@" + "users.noreply.github.com",
            "someone" + "@" + "sub.github.com",
        )
        for refused in refused_addresses:
            with self.subTest(domain=refused.split("@", 1)[1]):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "identifiers.txt"
                    path.write_text(f"contact: {refused}\n", encoding="utf-8")
                    result = self.run_validator("identifiers", path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("email address", result.stderr)
                self.assertNotIn(refused, result.stderr)

    def test_punycode_tld_email_is_rejected_without_echoing_value(self) -> None:
        refused = "person" + "@" + "contractor.xn--p1ai"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text(f"contact: {refused}\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("email address", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_only_known_systemd_unit_is_exempt(self) -> None:
        refused = "other" + "@" + "19-main.service"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "identifiers.txt"
            path.write_text(f"unit: {refused}\n", encoding="utf-8")
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("email address", result.stderr)
        self.assertNotIn(refused, result.stderr)

    def test_identifier_in_file_with_invalid_utf8_is_still_rejected(self) -> None:
        refused = "tail" + "1a2b" + ".ts.net"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid-utf8.txt"
            path.write_bytes(
                b"prefix \xff host: " + refused.encode("ascii") + b"\n"
            )
            result = self.run_validator("identifiers", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tailnet name", result.stderr)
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
            "not an address: 1.100.64.1.2",
            "test ipv6: fd7a:115c:a1e0::1",
            "test ipv6 uppercase: FD7A:115C:A1E0::1",
            "test ipv6 sentence period: fd7a:115c:a1e0::1.",
            "own domain: someone@justinhayes.me",
            "own subdomain: someone@mail.justinhayes.me",
            "github ssh: git@github.com",
            "example: someone@example.com",
            "example subdomain: someone@docs.example.com",
            "example hyphenated subdomain: someone@team-1.example.com",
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
