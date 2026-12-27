from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from playbook_test_support import keep_ansible_collections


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

    def test_control_machine_check_is_the_first_play(self) -> None:
        first = yaml.safe_load(SITE.read_text(encoding="utf-8"))[0]
        self.assertEqual(first.get("hosts"), "localhost")
        self.assertIn("control machine", first["name"])
        self.assertNotIn("tags", first, "--tags node-firewall must skip the check")


class ControlMachineCheckTests(unittest.TestCase):
    """Run the first play of site.yml with stub tools, then a stand-in Node play."""

    NODE_REACHED = "stand-in-node-play-ran"

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.bin = self.work / "bin"
        self.packages = self.work / "packages"
        self.bin.mkdir()
        self.packages.mkdir()
        # PATH holds only this directory, so a real kubectl or helm is not found.
        for tool in ("chmod", "mkdir", "rm", "sleep"):
            (self.bin / tool).symlink_to(shutil.which(tool))
        self.write_tool("kubectl", "Client Version: v1.36.0")
        self.write_tool("helm", "v3.19.0+g3d8990f")
        for package in ("kubernetes", "netaddr"):
            (self.packages / f"{package}.py").write_text("", encoding="utf-8")

    def write_tool(self, name: str, output: str, exit_code: int = 0) -> None:
        tool = self.bin / name
        tool.write_text(
            f"#!/bin/sh\necho '{output}'\nexit {exit_code}\n", encoding="utf-8"
        )
        tool.chmod(0o755)

    def hide_package(self, name: str) -> None:
        # Shadows a package that the Python running the tests may have installed.
        (self.packages / f"{name}.py").write_text(
            f"raise ModuleNotFoundError(\"No module named '{name}'\")\n",
            encoding="utf-8",
        )

    def run_check(self) -> subprocess.CompletedProcess[str]:
        plays = [
            yaml.safe_load(SITE.read_text(encoding="utf-8"))[0],
            {
                "name": "Stand in for the first Node play",
                "hosts": "node",
                "gather_facts": False,
                "tasks": [{"ansible.builtin.debug": {"msg": self.NODE_REACHED}}],
            },
        ]
        playbook = self.work / "site.yml"
        playbook.write_text(yaml.safe_dump(plays, sort_keys=False), encoding="utf-8")
        ansible_playbook = shutil.which("ansible-playbook") or str(
            Path(sys.executable).with_name("ansible-playbook")
        )
        environment = os.environ.copy()
        for name in (
            "ANSIBLE_VAULT_PASSWORD_FILE",
            "ANSIBLE_CONFIG",
            "ANSIBLE_INVENTORY",
        ):
            environment.pop(name, None)
        keep_ansible_collections(environment)
        environment.update(
            {
                "HOME": str(self.work),
                "PATH": str(self.bin),
                "PYTHONPATH": str(self.packages),
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_LOCAL_TEMP": str(self.work / "ansible-local"),
                "ANSIBLE_REMOTE_TEMP": str(self.work / "ansible-remote"),
            }
        )
        return subprocess.run(
            [ansible_playbook, "-i", "node,", str(playbook)],
            cwd=self.work,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_stops(self, *messages: str) -> None:
        result = self.run_check()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        for message in messages:
            self.assertIn(message, output)
        self.assertNotIn(self.NODE_REACHED, output)

    def test_complete_control_machine_passes_without_changes(self) -> None:
        result = self.run_check()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(self.NODE_REACHED, output)
        self.assertRegex(result.stdout, r"localhost\s+: ok=\d+\s+changed=0\s")

    def test_missing_kubectl_stops_the_run(self) -> None:
        (self.bin / "kubectl").unlink()
        self.assert_stops("The control machine needs kubectl")

    def test_failing_kubectl_stops_the_run(self) -> None:
        self.write_tool("kubectl", "no version is set", exit_code=1)
        self.assert_stops("The control machine needs kubectl", "no version is set")

    def test_missing_helm_stops_the_run(self) -> None:
        (self.bin / "helm").unlink()
        self.assert_stops("The control machine needs Helm 3.x")

    def test_helm_4_stops_the_run(self) -> None:
        self.write_tool("helm", "v4.0.1+g12500dd")
        self.assert_stops("The control machine needs Helm 3.x", "v4.0.1+g12500dd")

    def test_missing_kubernetes_package_stops_the_run(self) -> None:
        self.hide_package("kubernetes")
        self.assert_stops(
            "The control machine needs the Python package kubernetes",
            "No module named 'kubernetes'",
        )

    def test_missing_netaddr_package_stops_the_run(self) -> None:
        self.hide_package("netaddr")
        self.assert_stops(
            "The control machine needs the Python package netaddr",
            "No module named 'netaddr'",
        )


if __name__ == "__main__":
    unittest.main()
