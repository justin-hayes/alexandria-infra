from __future__ import annotations

import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
SITE = ROOT / "ansible/playbooks/site.yml"


def k3s_role_includes() -> dict[str, dict]:
    includes: dict[str, dict] = {}
    for play in yaml.safe_load(SITE.read_text(encoding="utf-8")) or []:
        if not isinstance(play, dict):
            continue
        for section in ("pre_tasks", "tasks", "post_tasks"):
            for task in play.get(section, []) or []:
                include = task.get("ansible.builtin.include_role") or task.get(
                    "include_role"
                )
                if not isinstance(include, dict):
                    continue
                name = str(include.get("name", ""))
                if name.startswith("k3s.orchestration."):
                    includes[name.removeprefix("k3s.orchestration.")] = include
    return includes


class SitePlaybookTests(unittest.TestCase):
    """The full site run keeps K3s role secret output out of verbose logs (SECRET-02, SECRET-05)."""

    def test_k3s_role_includes_apply_no_log(self) -> None:
        includes = k3s_role_includes()
        for role in ("prereq", "k3s_server", "k3s_agent"):
            self.assertIn(role, includes, f"site.yml must include k3s role {role}")
            apply = includes[role].get("apply")
            self.assertIsInstance(
                apply,
                dict,
                f"site.yml must apply no_log to the {role} role",
            )
            self.assertIs(
                apply.get("no_log"),
                True,
                f"site.yml must set apply.no_log true on the {role} role",
            )


if __name__ == "__main__":
    unittest.main()
