#!/usr/bin/env python3
"""Check that every installed Ansible collection's dependencies are installed too.

Run it after installing ansible/requirements.yml with --no-deps: a dependency
missing here is missing from that file and would otherwise come from Galaxy.
Some collections name a dependency only in their own collections/requirements.yml,
so that file counts as well as the manifest.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml
from ansible.galaxy.dependency_resolution.versioning import meets_requirements


DEFAULT_PATH = Path.home() / ".ansible/collections"


def listed_requirements(collection: Path) -> list[tuple[str, str]]:
    """Return the names and version ranges in collections/requirements.yml."""
    path = collection / "collections/requirements.yml"
    if not path.is_file():
        return []
    content = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    requirements = []
    for entry in content.get("collections") or []:
        if isinstance(entry, str):
            entry = {"name": entry}
        requirements.append((entry["name"], str(entry.get("version") or "*")))
    return requirements


def check_dependencies(collections_path: Path) -> list[str]:
    installed: dict[str, dict] = {}
    needs: dict[str, list[tuple[str, str]]] = {}
    for manifest in sorted(
        collections_path.glob("ansible_collections/*/*/MANIFEST.json")
    ):
        info = json.loads(manifest.read_text(encoding="utf-8"))["collection_info"]
        name = f"{info['namespace']}.{info['name']}"
        installed[name] = info
        needs[name] = [
            *(info.get("dependencies") or {}).items(),
            *listed_requirements(manifest.parent),
        ]
    if not installed:
        return [f"no installed collections found in {collections_path}"]

    failures = []
    for name, dependencies in needs.items():
        for dependency, wanted in dependencies:
            if dependency not in installed:
                failures.append(
                    f"{name} needs {dependency} {wanted}, which is not installed; "
                    "pin it in ansible/requirements.yml"
                )
                continue
            version = installed[dependency]["version"]
            if not meets_requirements(version, wanted):
                failures.append(
                    f"{name} needs {dependency} {wanted}, but {version} is installed; "
                    "update its pin in ansible/requirements.yml"
                )
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "collections_path",
        nargs="?",
        type=Path,
        default=DEFAULT_PATH,
        help="directory containing ansible_collections (default: %(default)s)",
    )
    failures = check_dependencies(parser.parse_args().collections_path)
    for failure in failures:
        print(f"ERROR: {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
