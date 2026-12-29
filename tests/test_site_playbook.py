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

import jinja2
import yaml

from playbook_test_support import keep_ansible_collections, tasks_with_ancestors
from test_talos_playbook import KUBECTL_STUB, TALOSCTL_STUB


ROOT = Path(__file__).parents[1]
SITE = ROOT / "ansible/playbooks/site.yml"
CONTROL = ROOT / "ansible/playbooks/control-machine-check.yml"
K3S = ROOT / "ansible/playbooks/k3s.yml"
PLAYBOOKS = ROOT / "ansible/playbooks"
VARS = ROOT / "ansible/group_vars/all/vars.yml"

ALL_COLLECTIONS = (
    "community.general",
    "kubernetes.core",
    "ansible.posix",
    "ansible.utils",
    "k3s.orchestration",
)


def collections_json(*names: str) -> str:
    return json.dumps(
        {"/collections": {name: {"version": "1.0.0"} for name in names}}
    )


def site_imports(platform: str | None = None) -> list[str]:
    """The playbooks site.yml imports, in order, on one platform or on all."""
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    imports = []
    for item in yaml.safe_load(SITE.read_text(encoding="utf-8")):
        name = item.get("ansible.builtin.import_playbook")
        if name is None:
            continue
        if platform and "when" in item:
            condition = environment.compile_expression(item["when"])
            if not condition(cluster_platform=platform):
                continue
        imports.append(name)
    return imports


def k3s_role_includes() -> dict[str, dict]:
    includes: dict[str, dict] = {}
    for play in yaml.safe_load(K3S.read_text(encoding="utf-8")) or []:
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

    def test_each_platform_imports_its_nodes_then_the_shared_bootstrap(self) -> None:
        for platform in ("k3s", "talos"):
            with self.subTest(platform=platform):
                self.assertEqual(
                    site_imports(platform),
                    [
                        "control-machine-check.yml",
                        f"{platform}.yml",
                        "bootstrap-network.yml",
                        "bootstrap-credentials.yml",
                        "bootstrap-argocd.yml",
                    ],
                )

    def test_talos_path_has_no_play_outside_the_control_machine(self) -> None:
        for name in site_imports("talos"):
            text = (PLAYBOOKS / name).read_text(encoding="utf-8")
            for play in yaml.safe_load(text):
                self.assertEqual(play["hosts"], "localhost", name)
            included = re.findall(r"(?:include|import)_tasks:\s*(\S+)", text)
            for source in (name, *included):
                for target in re.findall(
                    r"delegate_to:\s*(.+)",
                    (PLAYBOOKS / source).read_text(encoding="utf-8"),
                ):
                    self.assertEqual(target, "localhost", source)

    def test_k3s_path_never_names_the_talos_api(self) -> None:
        for name in site_imports("k3s"):
            # The shared control check names talosctl for Talos only.
            # SiteRunTests.test_k3s_run_never_calls_talosctl proves it never runs it.
            if name == "control-machine-check.yml":
                continue
            text = (PLAYBOOKS / name).read_text(encoding="utf-8")
            self.assertNotIn("talosctl", text, name)
            self.assertNotIn("50000", text, name)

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
            "Wait for the Argo CD root Application to sync the complete catalog",
            argocd_text,
        )
        self.assertIn("argocd_root_complete_path", argocd_text)
        includes = k3s_role_includes()
        for role in ("prereq", "k3s_server", "k3s_agent"):
            self.assertIn(role, includes, f"k3s.yml must include k3s role {role}")
            apply = includes[role].get("apply")
            self.assertIsInstance(
                apply,
                dict,
                f"k3s.yml must apply no_log to the {role} role",
            )
            self.assertIs(
                apply.get("no_log"),
                True,
                f"k3s.yml must set apply.no_log true on the {role} role",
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
        self.assertEqual(
            first.get("ansible.builtin.import_playbook"),
            "control-machine-check.yml",
        )
        self.assertNotIn("tags", first, "--tags node-firewall must skip the check")


def run_playbook(
    work: Path, arguments: list[str], **extra_environment: str
) -> subprocess.CompletedProcess[str]:
    """Run ansible-playbook with `work` as HOME and no configuration of the caller's."""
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
            "HOME": str(work),
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_LOCAL_TEMP": str(work / "ansible-local"),
            "ANSIBLE_REMOTE_TEMP": str(work / "ansible-remote"),
            **extra_environment,
        }
    )
    return subprocess.run(
        [ansible_playbook, *arguments],
        cwd=work,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


class K3sImportTests(unittest.TestCase):
    """Run site.yml's import of k3s.yml against a Node that cannot answer."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        # Stands in for ssh: records every attempt to contact the Node and fails.
        self.contacts = self.work / "contacts"
        self.ssh = self.work / "ssh"
        self.ssh.write_text(
            f"#!/bin/sh\necho \"$@\" >> '{self.contacts}'\nexit 255\n",
            encoding="utf-8",
        )
        self.ssh.chmod(0o755)

    def run_import(self, platform: str) -> subprocess.CompletedProcess[str]:
        entry = next(
            item
            for item in yaml.safe_load(SITE.read_text(encoding="utf-8"))
            if item.get("ansible.builtin.import_playbook") == K3S.name
        )
        playbook = self.work / "import.yml"
        playbook.write_text(
            yaml.safe_dump(
                [{**entry, "ansible.builtin.import_playbook": str(K3S)}]
            ),
            encoding="utf-8",
        )
        inventory = self.work / "inventory.yml"
        node = {
            # A documentation address (RFC 5737), never a real Node.
            "ansible_host": "192.0.2.1",
            "ansible_connection": "ssh",
            "ansible_ssh_executable": str(self.ssh),
        }
        children = {
            "server": {"hosts": {"unanswering": node}},
            "agent": {"hosts": {}},
        }
        inventory.write_text(
            yaml.safe_dump({"k3s_cluster": {"children": children}}),
            encoding="utf-8",
        )
        return run_playbook(
            self.work,
            [
                "-i",
                str(inventory),
                str(playbook),
                "-e",
                f"@{VARS}",
                "-e",
                f"cluster_platform={platform}",
            ],
        )

    def test_talos_never_contacts_a_k3s_node(self) -> None:
        result = self.run_import("talos")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertRegex(
            result.stdout,
            r"unanswering\s+: ok=0\s+changed=0\s+unreachable=0\s+failed=0\s",
        )
        self.assertFalse(self.contacts.exists(), output)

    def test_k3s_contacts_the_node(self) -> None:
        result = self.run_import("k3s")
        self.assertRegex(result.stdout, r"unanswering\s+: .*unreachable=1\s")
        self.assertTrue(self.contacts.exists(), result.stdout + result.stderr)


class SiteRunTests(unittest.TestCase):
    """Run site.yml with stubbed tools up to its first download, which fails."""

    FIRST_DOWNLOAD = "Download the selected standard Gateway API CRDs"

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        self.state = self.work / "state"
        self.state.mkdir()
        variables = self.work / "group_vars/all"
        variables.mkdir(parents=True)
        shutil.copyfile(VARS, variables / "vars.yml")
        self.contacts = self.work / "contacts"
        self.write_tool(
            "ssh", f"#!/bin/sh\necho \"$@\" >> '{self.contacts}'\nexit 255\n"
        )
        self.write_tool("helm", "#!/bin/sh\necho 'v3.19.0+g3d8990f'\n")
        self.write_tool("argocd", "#!/bin/sh\necho 'argocd: v3.6.7'\n")
        self.write_tool("tofu", "#!/bin/sh\necho 'OpenTofu v1.9.0'\n")
        self.write_tool("jq", "#!/bin/sh\necho 'jq-1.7.1'\n")
        self.write_tool("gpg", "#!/bin/sh\necho 'gpg (GnuPG) 2.2.40'\n")
        self.write_tool("tailscale", "#!/bin/sh\necho '1.76.0'\n")
        self.write_tool(
            "ansible-galaxy",
            f"#!/bin/sh\necho '{collections_json(*ALL_COLLECTIONS)}'\n",
        )
        self.write_tool("talosctl", TALOSCTL_STUB)
        self.write_tool("talos-kubectl", KUBECTL_STUB)
        self.write_tool(
            "kubectl",
            "#!/bin/sh\n"
            'case "$*" in\n'
            "  'version --client') echo 'Client Version: v1.36.8' ;;\n"
            "  *'config view'*) echo 'https://192.168.0.10:6443' ;;\n"
            "  *'get --raw=/readyz') echo ok ;;\n"
            f"  *) exec '{self.bin}/talos-kubectl' \"$@\" ;;\n"
            "esac\n",
        )

    def write_tool(self, name: str, source: str) -> None:
        tool = self.bin / name
        tool.write_text(source, encoding="utf-8")
        tool.chmod(0o755)

    def run_site(
        self, platform: str, children: dict, *arguments: str
    ) -> subprocess.CompletedProcess[str]:
        repository = yaml.safe_load(
            (ROOT / "ansible/inventory.yml").read_text(encoding="utf-8")
        )
        everything = {"hosts": repository["all"]["hosts"], "children": children}
        inventory = self.work / "inventory.yml"
        inventory.write_text(yaml.safe_dump({"all": everything}), encoding="utf-8")
        return run_playbook(
            self.work,
            [
                "-i",
                str(inventory),
                str(SITE),
                *arguments,
                "-e",
                f"cluster_platform={platform}",
                "-e",
                "vault_talos_secrets=unit-test-talos-value",
                "-e",
                f"gateway_api_base_url=file://{self.work}/no-such-directory",
            ],
            PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            TALOSCTL_STUB_STATE=str(self.state),
        )

    def unanswering_group(self, address: str) -> dict:
        # A documentation address (RFC 5737), never a real machine.
        return {
            "hosts": {
                address: {
                    "ansible_connection": "ssh",
                    "ansible_ssh_executable": str(self.bin / "ssh"),
                }
            }
        }

    def talosctl_calls(self) -> str:
        calls = self.state / "calls.jsonl"
        return calls.read_text(encoding="utf-8") if calls.exists() else ""

    def assert_reached_the_network_playbook(
        self, result: subprocess.CompletedProcess[str]
    ) -> None:
        output = result.stdout + result.stderr
        self.assertIn(f"TASK [{self.FIRST_DOWNLOAD}]", result.stdout, output)
        self.assertRegex(result.stdout, r"localhost\s+: .*failed=1\s", output)

    def test_talos_run_opens_no_ssh_connection(self) -> None:
        nodes = {"k3s_cluster": self.unanswering_group("192.0.2.1")}
        standalone = {"standalone": self.unanswering_group("192.0.2.2")}
        for label, children, arguments in (
            ("Nodes in the inventory", nodes, ()),
            ("documented command", nodes | standalone, ("--limit", "localhost")),
        ):
            with self.subTest(label):
                result = self.run_site("talos", children, *arguments)
                self.assert_reached_the_network_playbook(result)
                self.assertIn('"bootstrap"', self.talosctl_calls())
                self.assertFalse(self.contacts.exists(), result.stdout)

    def test_repository_inventory_accepts_the_talos_command(self) -> None:
        # --list-tasks contacts nothing.
        result = run_playbook(
            self.work,
            [
                "-i",
                str(ROOT / "ansible/inventory.yml"),
                str(SITE),
                "--limit",
                "localhost",
                "--list-tasks",
            ],
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_k3s_run_never_calls_talosctl(self) -> None:
        result = self.run_site("k3s", {})
        self.assert_reached_the_network_playbook(result)
        self.assertEqual(self.talosctl_calls(), "")


class ControlMachineCheckTests(unittest.TestCase):
    """Run control-machine-check.yml with stub tools, then a stand-in Node play."""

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
        self.write_tool("argocd", "argocd: v3.6.7")
        self.write_tool("tofu", "OpenTofu v1.9.0")
        self.write_tool("jq", "jq-1.7.1")
        self.write_tool("gpg", "gpg (GnuPG) 2.2.40")
        self.write_tool("tailscale", "1.76.0")
        self.write_tool("ansible-galaxy", collections_json(*ALL_COLLECTIONS))
        for package in ("kubernetes", "netaddr"):
            (self.packages / f"{package}.py").write_text("", encoding="utf-8")

    def write_collections(self, *names: str) -> None:
        self.write_tool("ansible-galaxy", collections_json(*names))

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

    def run_check(self, *extra_vars: str) -> subprocess.CompletedProcess[str]:
        plays = [
            yaml.safe_load(CONTROL.read_text(encoding="utf-8"))[0],
            {
                "name": "Stand in for the first Node play",
                "hosts": "node",
                "gather_facts": False,
                "tasks": [{"ansible.builtin.debug": {"msg": self.NODE_REACHED}}],
            },
        ]
        playbook = self.work / "control-machine-check.yml"
        playbook.write_text(yaml.safe_dump(plays, sort_keys=False), encoding="utf-8")
        arguments = ["-i", "node,", str(playbook)]
        for assignment in (
            "talos_version=1.15.0",
            *(extra_vars or ("cluster_platform=k3s",)),
        ):
            arguments += ["-e", assignment]
        return run_playbook(
            self.work,
            arguments,
            PATH=str(self.bin),
            PYTHONPATH=str(self.packages),
        )

    def assert_stops(self, *messages: str, extra_vars: tuple[str, ...] = ()) -> None:
        result = self.run_check(*extra_vars)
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

    def test_unknown_platform_stops_the_run_and_names_it(self) -> None:
        self.assert_stops(
            'cluster_platform must be k3s or talos, not "k8s"',
            extra_vars=("cluster_platform=k8s",),
        )

    def test_undefined_platform_stops_the_run(self) -> None:
        self.assert_stops(
            'cluster_platform must be k3s or talos, not "undefined"',
            extra_vars=("unrelated=1",),
        )

    def write_talosctl(self, version: str) -> None:
        self.write_tool("talosctl", f"Client:\\n\\tTag:         {version}\\n\\tSHA: 0")

    def test_talos_passes_with_the_pinned_talosctl(self) -> None:
        self.write_talosctl("v1.15.0")
        result = self.run_check("cluster_platform=talos")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(self.NODE_REACHED, output)

    def test_missing_talosctl_stops_a_talos_run(self) -> None:
        self.assert_stops(
            "The control machine needs talosctl 1.15.0",
            "Error executing command",
            extra_vars=("cluster_platform=talos",),
        )

    def test_wrong_talosctl_stops_a_talos_run(self) -> None:
        for version in ("v1.14.3", "v1.15.01"):
            with self.subTest(version=version):
                self.write_talosctl(version)
                self.assert_stops(
                    "The control machine needs talosctl 1.15.0",
                    version,
                    extra_vars=("cluster_platform=talos",),
                )

    def test_k3s_does_not_need_talosctl(self) -> None:
        self.assertFalse((self.bin / "talosctl").exists())
        result = self.run_check("cluster_platform=k3s")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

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

    def test_each_missing_collection_stops_the_run_and_is_named(self) -> None:
        for platform in ("k3s", "talos"):
            for collection in (
                "community.general",
                "kubernetes.core",
                "ansible.posix",
                "ansible.utils",
            ):
                with self.subTest(platform=platform, collection=collection):
                    self.write_collections(
                        *(n for n in ALL_COLLECTIONS if n != collection)
                    )
                    if platform == "talos":
                        self.write_talosctl("v1.15.0")
                    self.assert_stops(
                        f"The control machine needs the Ansible collection {collection}",
                        extra_vars=(f"cluster_platform={platform}",),
                    )

    def test_k3s_orchestration_is_needed_only_on_k3s(self) -> None:
        self.write_collections(
            *(n for n in ALL_COLLECTIONS if n != "k3s.orchestration")
        )
        self.assert_stops(
            "The control machine needs the Ansible collection k3s.orchestration",
            extra_vars=("cluster_platform=k3s",),
        )
        self.write_talosctl("v1.15.0")
        result = self.run_check("cluster_platform=talos")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(self.NODE_REACHED, output)

    def test_missing_argocd_stops_the_run_and_is_named(self) -> None:
        (self.bin / "argocd").unlink()
        self.assert_stops("The control machine needs argocd")

    def test_each_missing_required_tool_stops_the_run_and_is_named(self) -> None:
        tools = {
            "tofu": "OpenTofu v1.9.0",
            "jq": "jq-1.7.1",
            "gpg": "gpg (GnuPG) 2.2.40",
            "tailscale": "1.76.0",
        }
        for tool, output in tools.items():
            with self.subTest(tool=tool):
                (self.bin / tool).unlink()
                try:
                    self.assert_stops(f"The control machine needs {tool}")
                finally:
                    self.write_tool(tool, output)

    def test_missing_required_tools_are_named_together_in_one_run(self) -> None:
        for tool in ("tofu", "jq", "gpg", "tailscale"):
            (self.bin / tool).unlink()
        self.assert_stops(
            "The control machine needs tofu",
            "The control machine needs jq",
            "The control machine needs gpg",
            "The control machine needs tailscale",
        )

    def test_a_run_without_argocd_and_ansible_utils_names_both(self) -> None:
        (self.bin / "argocd").unlink()
        self.write_collections(*(n for n in ALL_COLLECTIONS if n != "ansible.utils"))
        self.assert_stops(
            "The control machine needs argocd",
            "The control machine needs the Ansible collection ansible.utils",
        )

    def test_a_collection_in_any_path_counts(self) -> None:
        output = json.dumps(
            {
                "/first": {"community.general": {"version": "1"}},
                "/second": {
                    "kubernetes.core": {"version": "1"},
                    "ansible.posix": {"version": "1"},
                },
                "/third": {
                    "ansible.utils": {"version": "1"},
                    "k3s.orchestration": {"version": "1"},
                },
            }
        )
        self.write_tool("ansible-galaxy", output)
        result = self.run_check()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(self.NODE_REACHED, output)

    def test_an_unreadable_collection_list_reports_every_required_collection(
        self,
    ) -> None:
        for name, mutate in (
            ("absent", lambda: (self.bin / "ansible-galaxy").unlink()),
            (
                "failing",
                lambda: self.write_tool(
                    "ansible-galaxy",
                    collections_json(*ALL_COLLECTIONS),
                    exit_code=1,
                ),
            ),
            ("invalid JSON", lambda: self.write_tool("ansible-galaxy", "not json")),
        ):
            with self.subTest(name):
                self.write_tool(
                    "ansible-galaxy", collections_json(*ALL_COLLECTIONS)
                )
                mutate()
                self.assert_stops(
                    *(
                        f"The control machine needs the Ansible collection {collection}"
                        for collection in ALL_COLLECTIONS
                    )
                )

    def test_control_machine_check_uses_only_ansible_builtin_modules(self) -> None:
        task_keywords = {
            "name", "when", "loop", "loop_control", "register", "changed_when",
            "failed_when", "check_mode", "vars", "ignore_errors", "tags",
            "become", "notify", "args", "environment", "delegate_to", "run_once",
            "until", "retries", "delay", "no_log", "block", "rescue", "always",
            "connection", "throttle", "any_errors_fatal", "ignore_unreachable",
            "debugger", "diff", "listen", "async", "poll",
        }

        keys: list[str] = []
        for play in yaml.safe_load(CONTROL.read_text(encoding="utf-8")):
            for task, _ in tasks_with_ancestors(play):
                keys.extend(key for key in task if key not in task_keywords)
        self.assertTrue(keys, "no tasks found in control-machine-check.yml")
        for key in keys:
            self.assertTrue(
                key.startswith("ansible.builtin."),
                f"control-machine-check.yml uses non-builtin module {key}",
            )


if __name__ == "__main__":
    unittest.main()
