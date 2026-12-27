from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/check_collection_dependencies.py"


class CollectionDependencyTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)

    def install(
        self, name: str, version: str, dependencies: dict[str, str] | None = None
    ) -> None:
        namespace, collection = name.split(".")
        target = self.path / "ansible_collections" / namespace / collection
        target.mkdir(parents=True)
        info = {
            "namespace": namespace,
            "name": collection,
            "version": version,
            "dependencies": dependencies or {},
        }
        (target / "MANIFEST.json").write_text(json.dumps({"collection_info": info}))

    def write_collection_requirements(self, name: str, content: str) -> None:
        directory = self.path / "ansible_collections" / name.replace(".", "/") / "collections"
        directory.mkdir()
        (directory / "requirements.yml").write_text(content, encoding="utf-8")

    def run_check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.path)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_satisfied_dependency_passes(self) -> None:
        self.install("example.app", "1.0.0", {"example.library": ">=1.9.0,<2.0.0"})
        self.install("example.library", "1.10.0")
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_dependency_fails(self) -> None:
        self.install("example.app", "1.0.0", {"example.library": ">=1.0.0"})
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("example.app needs example.library >=1.0.0", result.stderr)
        self.assertIn("not installed", result.stderr)

    def test_incompatible_dependency_fails(self) -> None:
        self.install("example.app", "1.0.0", {"example.library": ">=1.10.0"})
        self.install("example.library", "1.9.0")
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("but 1.9.0 is installed", result.stderr)

    def test_dependency_only_in_collection_requirements_must_be_installed(self) -> None:
        self.install("example.app", "1.0.0")
        self.write_collection_requirements(
            "example.app", "collections:\n  - name: example.library\n"
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("example.app needs example.library", result.stderr)
        self.assertIn("not installed", result.stderr)
        self.assertIn("pin it in ansible/requirements.yml", result.stderr)

        self.install("example.library", "1.0.0")
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_collection_requirements_may_be_plain_names(self) -> None:
        self.install("example.app", "1.0.0")
        self.write_collection_requirements("example.app", "collections:\n  - example.library\n")
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("example.app needs example.library", result.stderr)

    def test_collection_requirements_version_range_is_checked(self) -> None:
        self.install("example.app", "1.0.0")
        self.write_collection_requirements(
            "example.app",
            'collections:\n  - name: example.library\n    version: ">=1.10.0"\n',
        )
        self.install("example.library", "1.9.0")
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "example.app needs example.library >=1.10.0, but 1.9.0 is installed",
            result.stderr,
        )

    def test_no_collections_fails(self) -> None:
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no installed collections found", result.stderr)


if __name__ == "__main__":
    unittest.main()
