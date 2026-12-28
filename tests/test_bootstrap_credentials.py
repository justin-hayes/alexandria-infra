from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-credentials.yml"
SITE = ROOT / "ansible/playbooks/site.yml"
OWNERSHIP = ROOT / "docs/validation/ownership.json"
ROTATION_DOC = ROOT / "docs/bitwarden/runtime-authority.md"

PLATFORM_VAR = "vault_bitwarden_platform_machine_account_token"
MOUSEION_VAR = "vault_bitwarden_mouseion_machine_account_token"
NAMESPACE = "external-secrets"
SECRETS = (
    ("bitwarden-platform-token", PLATFORM_VAR),
    ("bitwarden-mouseion-token", MOUSEION_VAR),
)
ROTATION_COMMAND = (
    "ansible-playbook -i inventory.yml --ask-vault-pass "
    "playbooks/bootstrap-credentials.yml"
)


def find_ansible_playbook() -> str:
    found = shutil.which("ansible-playbook")
    if found:
        return found
    sibling = Path(sys.executable).with_name("ansible-playbook")
    if sibling.is_file():
        return str(sibling)
    raise AssertionError("ansible-playbook is required to run bootstrap credentials tests")


def iter_tasks(play: dict):
    for section in ("pre_tasks", "tasks", "post_tasks"):
        for task in play.get(section, []) or []:
            if "block" in task:
                for nested in task["block"]:
                    yield nested
                for nested in task.get("always", []) or []:
                    yield nested
                for nested in task.get("rescue", []) or []:
                    yield nested
            else:
                yield task


def load_credentials_play() -> dict:
    plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
    return plays[0]


class BootstrapCredentialsTests(unittest.TestCase):
    """Bitwarden machine tokens reach external-secrets without leaking."""

    def run_without_vault(
        self,
        extra: dict[str, str] | None = None,
        raw_extra: list[str] | None = None,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            playbook_copy = directory / "bootstrap-credentials.yml"
            shutil.copyfile(PLAYBOOK, playbook_copy)
            environment = os.environ.copy()
            for name in (
                "ANSIBLE_VAULT_PASSWORD_FILE",
                "ANSIBLE_CONFIG",
                "ANSIBLE_INVENTORY",
            ):
                environment.pop(name, None)
            environment.update(
                {
                    "ANSIBLE_NOCOLOR": "1",
                    "ANSIBLE_RETRY_FILES_ENABLED": "0",
                    "ANSIBLE_LOCAL_TEMP": str(directory / "ansible-local"),
                    "ANSIBLE_REMOTE_TEMP": str(directory / "ansible-remote"),
                }
            )
            command = [
                find_ansible_playbook(),
                "-i",
                "localhost,",
                "-c",
                "local",
            ]
            for key, value in (extra or {}).items():
                command.extend(["-e", f"{key}={value}"])
            for value in raw_extra or []:
                command.extend(["-e", value])
            command.append(str(playbook_copy))
            return subprocess.run(
                command,
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
                timeout=180,
            )

    def test_missing_vault_variables_stop_the_playbook_and_are_named(self) -> None:
        result = self.run_without_vault()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Missing required Ansible Vault variable(s)", output)
        self.assertIn(PLATFORM_VAR, output)
        self.assertIn(MOUSEION_VAR, output)

    def test_one_missing_vault_variable_is_named_without_leaking_the_other(self) -> None:
        sentinel = "unit-test-platform-token-sentinel"
        result = self.run_without_vault({PLATFORM_VAR: sentinel})
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Missing required Ansible Vault variable(s)", output)
        self.assertIn(MOUSEION_VAR, output)
        self.assertNotIn(PLATFORM_VAR, output)
        self.assertNotIn(sentinel, output)

    def test_null_vault_variable_is_treated_as_missing(self) -> None:
        result = self.run_without_vault(
            extra={PLATFORM_VAR: "unit-test-platform-token-sentinel"},
            raw_extra=[json.dumps({MOUSEION_VAR: None})],
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Missing required Ansible Vault variable(s)", output)
        self.assertIn(MOUSEION_VAR, output)

    def test_playbook_defines_namespace_and_token_secrets_without_tracking(self) -> None:
        play = load_credentials_play()
        variables = play.get("vars", {})
        self.assertEqual(variables.get("external_secrets_namespace"), NAMESPACE)
        self.assertEqual(
            variables.get("bitwarden_token_secrets"),
            [
                {"name": name, "token_var": token_var}
                for name, token_var in SECRETS
            ],
        )
        text = PLAYBOOK.read_text(encoding="utf-8")
        self.assertNotIn("argocd.argoproj.io", text)

    def test_secret_tasks_hide_values_from_output(self) -> None:
        play = load_credentials_play()
        tasks = list(iter_tasks(play))
        secret_k8s_tasks = []
        for task in tasks:
            module = task.get("kubernetes.core.k8s")
            if isinstance(module, dict):
                definition = module.get("definition", {})
                if isinstance(definition, dict) and definition.get("kind") == "Secret":
                    secret_k8s_tasks.append(task)
        self.assertEqual(len(secret_k8s_tasks), 1)
        self.assertIs(secret_k8s_tasks[0].get("no_log"), True)
        definition = secret_k8s_tasks[0]["kubernetes.core.k8s"]["definition"]
        self.assertEqual(
            definition["metadata"]["namespace"], "{{ external_secrets_namespace }}"
        )
        self.assertEqual(
            definition["data"]["token"],
            "{{ vars[item.token_var] | string | b64encode }}",
        )
        secret_info_tasks = [
            task
            for task in tasks
            if isinstance(task.get("kubernetes.core.k8s_info"), dict)
            and task["kubernetes.core.k8s_info"].get("kind") == "Secret"
        ]
        self.assertEqual(len(secret_info_tasks), 1)
        self.assertIs(secret_info_tasks[0].get("no_log"), True)

        for task in tasks:
            serialized = yaml.safe_dump(task, sort_keys=True)
            if "token_var" in serialized or "vault_bitwarden_" in serialized:
                if "ansible.builtin.fail" in task:
                    continue
                self.assertIs(
                    task.get("no_log"),
                    True,
                    f"task touching Vault token values must set no_log:\n{serialized}",
                )

    def test_ownership_claims_include_credentials_resources(self) -> None:
        document = json.loads(OWNERSHIP.read_text(encoding="utf-8"))
        bootstrap = set(document["resource_claims"]["bootstrap"])
        expected = {
            f"v1/Namespace//{NAMESPACE}",
            "v1/Secret/external-secrets/bitwarden-platform-token",
            "v1/Secret/external-secrets/bitwarden-mouseion-token",
        }
        self.assertTrue(expected.issubset(bootstrap), expected - bootstrap)

    def test_site_imports_credentials_before_argocd_complete_catalog_wait(self) -> None:
        imports = [
            item["ansible.builtin.import_playbook"]
            for item in yaml.safe_load(SITE.read_text(encoding="utf-8"))
            if isinstance(item, dict) and "ansible.builtin.import_playbook" in item
        ]
        credentials = "bootstrap-credentials.yml"
        self.assertIn(credentials, imports)
        bootstrap_imports = [name for name in imports if name.startswith("bootstrap-")]
        self.assertEqual(
            bootstrap_imports,
            [
                # One import for each platform.
                "bootstrap-network.yml",
                "bootstrap-network.yml",
                credentials,
                "bootstrap-argocd.yml",
            ],
        )
        self.assertLess(
            imports.index(credentials), imports.index("bootstrap-argocd.yml")
        )

    def test_rotation_step_names_the_exact_playbook_command(self) -> None:
        text = ROTATION_DOC.read_text(encoding="utf-8")
        self.assertIn(ROTATION_COMMAND, text)


if __name__ == "__main__":
    unittest.main()
