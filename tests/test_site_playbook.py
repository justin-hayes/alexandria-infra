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
PLAYBOOKS = ROOT / "ansible/playbooks"
VARS = ROOT / "ansible/group_vars/all/vars.yml"

ALL_COLLECTIONS = (
    "community.general",
    "kubernetes.core",
    "ansible.posix",
)


def collections_json(*names: str) -> str:
    return json.dumps(
        {"/collections": {name: {"version": "1.0.0"} for name in names}}
    )


def load_control_play() -> dict:
    return yaml.safe_load(CONTROL.read_text(encoding="utf-8"))[0]


def control_assertion_task(play: dict) -> dict:
    return next(
        task
        for task, _ in tasks_with_ancestors(play)
        if isinstance(task.get("ansible.builtin.assert"), dict)
    )


def control_jinja_environment() -> jinja2.Environment:
    from ansible.plugins.loader import test_loader

    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.tests["version"] = test_loader.get("version").j2_function
    return environment


def assertion_conditions(task: dict) -> list[str]:
    that = task.get("ansible.builtin.assert", {}).get("that", [])
    if isinstance(that, str):
        return [that]
    return [str(condition) for condition in that]


def assertion_passes(play: dict, **variables) -> bool:
    environment = control_jinja_environment()
    task = control_assertion_task(play)
    return all(
        bool(environment.compile_expression(condition)(**variables))
        for condition in assertion_conditions(task)
    )


def render_control_fail_message(play: dict, **variables) -> str:
    environment = control_jinja_environment()
    task = control_assertion_task(play)
    context = dict(variables)
    for key, value in (task.get("vars") or {}).items():
        template = environment.from_string(str(value))
        context[key] = template.render(**context)
    template = environment.from_string(
        str(task["ansible.builtin.assert"].get("fail_msg", ""))
    )
    return template.render(**context)


def site_imports() -> list[str]:
    """The playbooks site.yml imports, in order."""
    imports = []
    for item in yaml.safe_load(SITE.read_text(encoding="utf-8")):
        if not isinstance(item, dict):
            continue
        name = item.get("ansible.builtin.import_playbook")
        if name is None:
            continue
        imports.append(name)
    return imports


class SitePlaybookTests(unittest.TestCase):
    """The full site run imports each playbook once and keeps secret output hidden (SECRET-02, SECRET-05)."""

    def test_imports_the_nodes_then_the_shared_bootstrap_once_each(self) -> None:
        imports = site_imports()
        self.assertEqual(
            imports,
            [
                "control-machine-check.yml",
                "talos.yml",
                "bootstrap-network.yml",
                "bootstrap-credentials.yml",
                "bootstrap-argocd.yml",
            ],
        )
        self.assertEqual(len(imports), len(set(imports)))
        for item in yaml.safe_load(SITE.read_text(encoding="utf-8")):
            if isinstance(item, dict) and "ansible.builtin.import_playbook" in item:
                self.assertNotIn("when", item)

    def test_talos_path_has_no_play_outside_the_control_machine(self) -> None:
        for name in site_imports():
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
        self, children: dict, *arguments: str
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

    def test_site_run_opens_no_ssh_connection(self) -> None:
        nodes = {"nodes": self.unanswering_group("192.0.2.1")}
        standalone = {"standalone": self.unanswering_group("192.0.2.2")}
        for label, children, arguments in (
            ("Nodes in the inventory", nodes, ()),
            ("documented command", nodes | standalone, ("--limit", "localhost")),
        ):
            with self.subTest(label):
                result = self.run_site(children, *arguments)
                self.assert_reached_the_network_playbook(result)
                self.assertIn('"bootstrap"', self.talosctl_calls())
                self.assertFalse(self.contacts.exists(), result.stdout)

    def test_repository_inventory_accepts_the_localhost_command(self) -> None:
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
        self.write_talosctl("v1.15.0")
        (self.packages / "kubernetes.py").write_text("", encoding="utf-8")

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
        for assignment in ("talos_version=1.15.0", *extra_vars):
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

    def write_talosctl(self, version: str) -> None:
        self.write_tool("talosctl", f"Client:\\n\\tTag:         {version}\\n\\tSHA: 0")

    def test_talos_passes_with_the_pinned_talosctl(self) -> None:
        result = self.run_check()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(self.NODE_REACHED, output)

    def test_missing_talosctl_stops_the_run(self) -> None:
        (self.bin / "talosctl").unlink()
        self.assert_stops(
            "The control machine needs talosctl 1.15.0",
            "Error executing command",
        )

    def test_wrong_talosctl_stops_the_run(self) -> None:
        for version in ("v1.14.3", "v1.15.01"):
            with self.subTest(version=version):
                self.write_talosctl(version)
                self.assert_stops(
                    "The control machine needs talosctl 1.15.0",
                    version,
                )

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

    def test_each_missing_collection_stops_the_run_and_is_named(self) -> None:
        for collection in ALL_COLLECTIONS:
            with self.subTest(collection=collection):
                self.write_collections(
                    *(n for n in ALL_COLLECTIONS if n != collection)
                )
                self.assert_stops(
                    f"The control machine needs the Ansible collection {collection}"
                )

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

    def test_a_run_without_argocd_and_a_collection_names_both(self) -> None:
        (self.bin / "argocd").unlink()
        self.write_collections(*(n for n in ALL_COLLECTIONS if n != "ansible.posix"))
        self.assert_stops(
            "The control machine needs argocd",
            "The control machine needs the Ansible collection ansible.posix",
        )

    def test_a_collection_in_any_path_counts(self) -> None:
        output = json.dumps(
            {
                "/first": {"community.general": {"version": "1"}},
                "/second": {
                    "kubernetes.core": {"version": "1"},
                    "ansible.posix": {"version": "1"},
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

    def test_control_machine_check_refuses_ansible_2_21(self) -> None:
        play = load_control_play()
        self.assertFalse(
            assertion_passes(
                play,
                control_machine_missing=[],
                ansible_version={"full": "2.21.0"},
            )
        )
        self.assertTrue(
            assertion_passes(
                play,
                control_machine_missing=[],
                ansible_version={"full": "2.22.1"},
            )
        )
        message = render_control_fail_message(
            play,
            control_machine_missing=[],
            ansible_version={"full": "2.21.0"},
        )
        self.assertIn("2.22.1", message)
        self.assertIn("2.21.0", message)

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
