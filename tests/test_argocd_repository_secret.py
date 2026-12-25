from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import jinja2
import yaml


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-argocd.yml"
VARS = ROOT / "ansible/group_vars/all/vars.yml"
ALLOWLIST = ROOT / "docs/validation/readiness-allowlist.json"

PRIVATE_KEY_VAR = "vault_argocd_repository_app_private_key"
APP_ID_VAR = "argocd_repository_app_id"
INSTALLATION_ID_VAR = "argocd_repository_app_installation_id"
SECRET_NAME = "argocd-repository-alexandria-platform"
NAMESPACE = "argocd"
REPOSITORY_URL = "https://github.com/justin-hayes/alexandria-platform.git"
SECRET_TYPE_LABEL = "argocd.argoproj.io/secret-type"
EXPECTED_FIELDS = (
    "type",
    "url",
    "githubAppID",
    "githubAppInstallationID",
    "githubAppPrivateKey",
)


def find_ansible_playbook() -> str:
    found = shutil.which("ansible-playbook")
    if found:
        return found
    sibling = Path(sys.executable).with_name("ansible-playbook")
    if sibling.is_file():
        return str(sibling)
    raise AssertionError("ansible-playbook is required to run Argo CD repository tests")


def load_playbook() -> dict:
    return yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]


def load_variables() -> dict:
    return yaml.safe_load(VARS.read_text(encoding="utf-8"))


def render(value: Any, variables: dict, *, expose_vars: bool = False) -> Any:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.globals["lookup"] = lambda *args, **kwargs: "/test"
    environment.filters["b64encode"] = lambda item: base64.b64encode(
        str(item).encode("utf-8")
    ).decode("ascii")
    context = dict(variables)
    if expose_vars:
        context["vars"] = dict(variables)
    if isinstance(value, str):
        return environment.from_string(value).render(**context)
    if isinstance(value, list):
        return [render(item, context, expose_vars=expose_vars) for item in value]
    if isinstance(value, dict):
        return {
            key: render(item, context, expose_vars=expose_vars)
            for key, item in value.items()
        }
    return value


def iter_tasks(play: dict):
    for section in ("pre_tasks", "tasks", "post_tasks"):
        for task in play.get(section, []) or []:
            yield task


def secret_tasks(play: dict) -> list[dict]:
    tasks = []
    for task in iter_tasks(play):
        module = task.get("kubernetes.core.k8s")
        if not isinstance(module, dict):
            continue
        definition = module.get("definition")
        if isinstance(definition, dict) and definition.get("kind") == "Secret":
            tasks.append(task)
    return tasks


def rendered_secret_definition(play: dict, variables: dict) -> dict:
    play_vars = dict(variables)
    for key, value in play.get("vars", {}).items():
        play_vars[key] = render(value, play_vars)
    play_vars[PRIVATE_KEY_VAR] = "unit-test-private-key-sentinel"
    tasks = secret_tasks(play)
    if len(tasks) != 1:
        raise AssertionError(f"expected exactly one Secret task, found {len(tasks)}")
    definition = tasks[0]["kubernetes.core.k8s"]["definition"]
    return render(definition, play_vars, expose_vars=True)


def secret_fields(definition: dict) -> dict[str, str]:
    data = definition.get("data")
    string_data = definition.get("stringData")
    if isinstance(data, dict) and isinstance(string_data, dict):
        raise AssertionError("Secret definition must not set both data and stringData")
    if isinstance(string_data, dict):
        return {key: str(value) for key, value in string_data.items()}
    if isinstance(data, dict):
        decoded: dict[str, str] = {}
        for key, value in data.items():
            decoded[key] = base64.b64decode(str(value)).decode("utf-8")
        return decoded
    raise AssertionError("Secret definition has neither data nor stringData")


class ArgoCDRepositorySecretTests(unittest.TestCase):
    """Argo CD reads only the Desired-state repository through one GitHub App
    Secret (ACCESS-04, ACCESS-05, SECRET-02; G11)."""

    def run_without_vault(
        self,
        extra: dict[str, str] | None = None,
        raw_extra: list[str] | None = None,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            playbook_copy = directory / "bootstrap-argocd.yml"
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

    def test_missing_vault_variable_stops_playbook_before_any_change(self) -> None:
        result = self.run_without_vault()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Missing required", output)
        self.assertIn(PRIVATE_KEY_VAR, output)
        self.assertIn(APP_ID_VAR, output)
        self.assertIn(INSTALLATION_ID_VAR, output)
        self.assertNotIn("Require the trusted control-machine tools", output)
        self.assertNotIn("Install the pinned Argo CD release", output)

    def test_missing_vault_variable_is_named_and_supplied_values_are_hidden(self) -> None:
        app_id = "unit-test-app-id-0001"
        private_key = "unit-test-private-key-sentinel"
        result = self.run_without_vault(
            extra={APP_ID_VAR: app_id, PRIVATE_KEY_VAR: private_key}
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Missing required", output)
        self.assertIn(INSTALLATION_ID_VAR, output)
        self.assertNotIn(APP_ID_VAR, output)
        self.assertNotIn(PRIVATE_KEY_VAR, output)
        self.assertNotIn(app_id, output)
        self.assertNotIn(private_key, output)

    def test_only_vault_variable_missing_is_named(self) -> None:
        result = self.run_without_vault(
            extra={
                APP_ID_VAR: "unit-test-app-id-0002",
                INSTALLATION_ID_VAR: "unit-test-installation-id-0002",
            }
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("Missing required", output)
        self.assertIn(PRIVATE_KEY_VAR, output)
        self.assertNotIn(APP_ID_VAR, output)
        self.assertNotIn(INSTALLATION_ID_VAR, output)

    def test_playbook_defines_exactly_one_repository_secret(self) -> None:
        play = load_playbook()
        variables = load_variables()
        definition = rendered_secret_definition(play, variables)
        metadata = definition["metadata"]
        self.assertEqual(metadata["name"], SECRET_NAME)
        self.assertEqual(metadata["namespace"], NAMESPACE)
        labels = metadata.get("labels", {})
        self.assertEqual(labels.get(SECRET_TYPE_LABEL), "repository")
        fields = secret_fields(definition)
        self.assertEqual(set(fields), set(EXPECTED_FIELDS))
        self.assertEqual(fields["type"], "git")
        self.assertEqual(fields["url"], REPOSITORY_URL)
        self.assertEqual(fields["githubAppID"], str(variables[APP_ID_VAR]))
        self.assertEqual(
            fields["githubAppInstallationID"], str(variables[INSTALLATION_ID_VAR])
        )
        self.assertEqual(
            fields["githubAppPrivateKey"], "unit-test-private-key-sentinel"
        )
        self.assertNotIn("project", fields)
        self.assertNotIn("repo-creds", PLAYBOOK.read_text(encoding="utf-8"))
        self.assertIn(APP_ID_VAR, variables)
        self.assertIn(INSTALLATION_ID_VAR, variables)

    def test_secret_tasks_hide_values_from_output(self) -> None:
        play = load_playbook()
        tasks = secret_tasks(play)
        self.assertEqual(len(tasks), 1)
        self.assertIs(tasks[0].get("no_log"), True)

        secret_read_tasks = [
            task
            for task in iter_tasks(play)
            if isinstance(task.get("kubernetes.core.k8s_info"), dict)
            and task["kubernetes.core.k8s_info"].get("kind") == "Secret"
        ]
        self.assertEqual(len(secret_read_tasks), 1)
        self.assertIs(secret_read_tasks[0].get("no_log"), True)

        for task in iter_tasks(play):
            serialized = yaml.safe_dump(task, sort_keys=True)
            if (
                PRIVATE_KEY_VAR in serialized
                or "githubAppPrivateKey" in serialized
                or "vault_argocd" in serialized
            ):
                if "ansible.builtin.fail" in task:
                    continue
                self.assertIs(
                    task.get("no_log"),
                    True,
                    f"task touching the repository private key must set no_log:\n"
                    f"{serialized}",
                )

    def test_repository_scope_gate_is_not_allowlisted(self) -> None:
        document = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
        bootstrap_entries = document.get("BootstrapReady", {})
        self.assertNotIn("repository-scope", bootstrap_entries)


if __name__ == "__main__":
    unittest.main()
