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

    def test_bootstrap_import_order_is_network_credentials_argocd(self) -> None:
        imports = [
            str(item["ansible.builtin.import_playbook"])
            for item in yaml.safe_load(SITE.read_text(encoding="utf-8"))
            if isinstance(item, dict) and "ansible.builtin.import_playbook" in item
        ]
        self.assertEqual(
            imports,
            [
                "bootstrap-network.yml",
                "bootstrap-credentials.yml",
                "bootstrap-argocd.yml",
            ],
        )

    def test_credentials_are_delivered_before_root_complete_catalog_wait(self) -> None:
        imports = [
            str(item["ansible.builtin.import_playbook"])
            for item in yaml.safe_load(SITE.read_text(encoding="utf-8"))
            if isinstance(item, dict) and "ansible.builtin.import_playbook" in item
        ]
        credentials = imports.index("bootstrap-credentials.yml")
        argocd = imports.index("bootstrap-argocd.yml")
        self.assertLess(credentials, argocd)

        credentials_text = (
            ROOT / "ansible/playbooks/bootstrap-credentials.yml"
        ).read_text(encoding="utf-8")
        for expected in (
            "bitwarden-platform-token",
            "bitwarden-mouseion-token",
            "external-secrets",
            "kind: Secret",
        ):
            self.assertIn(expected, credentials_text)

        argocd_text = (
            ROOT / "ansible/playbooks/bootstrap-argocd.yml"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "Wait for the Argo CD root Application to become Healthy at the complete catalog",
            argocd_text,
        )
        self.assertIn("argocd_root_complete_path", argocd_text)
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

    def test_k3s_collection_leaves_the_node_firewall_alone(self) -> None:
        inventory = yaml.safe_load(
            (ROOT / "ansible/inventory.yml").read_text(encoding="utf-8")
        )
        cluster = inventory["all"]["children"]["k3s_cluster"]["vars"]
        self.assertIs(
            cluster.get("manage_firewall"),
            False,
            "k3s-ansible would open the kubelet and VXLAN ports to every address (NET-02)",
        )
        variables = yaml.safe_load(
            (ROOT / "ansible/group_vars/all/vars.yml").read_text(encoding="utf-8")
        )
        self.assertIn(
            f"--cluster-cidr={variables['pod_cidr']}", cluster["extra_server_args"]
        )

    def test_k3s_leaves_local_storage_to_argo_cd(self) -> None:
        inventory = yaml.safe_load(
            (ROOT / "ansible/inventory.yml").read_text(encoding="utf-8")
        )
        cluster = inventory["all"]["children"]["k3s_cluster"]["vars"]
        self.assertIn(
            "--disable=local-storage",
            cluster["extra_server_args"].split(),
            "k3s and Argo CD would both own the local-path StorageClass (BOOT-03)",
        )

    def test_k3s_leaves_metrics_server_to_argo_cd(self) -> None:
        inventory = yaml.safe_load(
            (ROOT / "ansible/inventory.yml").read_text(encoding="utf-8")
        )
        cluster = inventory["all"]["children"]["k3s_cluster"]["vars"]
        self.assertIn(
            "--disable=metrics-server",
            cluster["extra_server_args"].split(),
            "k3s and Argo CD would both own the metrics APIService (BOOT-03)",
        )


if __name__ == "__main__":
    unittest.main()
