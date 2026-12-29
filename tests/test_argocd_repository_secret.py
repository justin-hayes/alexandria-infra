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
    environment.filters["bool"] = lambda item: (
        item.lower() in ("yes", "on", "1", "true")
        if isinstance(item, str)
        else bool(item)
    )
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


def play_variables(play: dict, variables: dict) -> dict:
    rendered = dict(variables)
    for key, value in play.get("vars", {}).items():
        rendered[key] = render(value, rendered)
    return rendered


def evaluate_expression(
    expression: str, variables: dict, *, expose_vars: bool = False
) -> Any:
    expression = expression.strip()
    if not (expression.startswith("{{") and expression.endswith("}}")):
        expression = "{{ " + expression + " }}"
    rendered = render(expression, variables, expose_vars=expose_vars)
    text = str(rendered).strip()
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    return rendered


def missing_required_messages(output: str) -> str:
    """Only the lines carrying the Missing required message, without source context."""
    return "\n".join(
        line for line in output.splitlines() if "Missing required" in line
    )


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


def delete_secret_tasks(play: dict) -> list[dict]:
    return [
        task
        for task in iter_tasks(play)
        if isinstance(task.get("kubernetes.core.k8s"), dict)
        and task["kubernetes.core.k8s"].get("state") == "absent"
        and task["kubernetes.core.k8s"].get("kind") == "Secret"
        and task["kubernetes.core.k8s"].get("name")
        == "{{ argocd_repository_secret_name }}"
    ]


def rendered_secret_definition(play: dict, variables: dict) -> dict:
    play_vars = play_variables(play, variables)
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


def encoded(value: Any) -> str:
    return base64.b64encode(str(value).encode("utf-8")).decode("ascii")


def expected_secret_data(variables: dict) -> dict[str, str]:
    return {
        "type": encoded("git"),
        "url": encoded(REPOSITORY_URL),
        "githubAppID": encoded(variables[APP_ID_VAR]),
        "githubAppInstallationID": encoded(variables[INSTALLATION_ID_VAR]),
        "githubAppPrivateKey": encoded("unit-test-private-key-sentinel"),
    }


def existing_secret(variables: dict, data: dict[str, str]) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": SECRET_NAME,
            "namespace": NAMESPACE,
            "labels": {SECRET_TYPE_LABEL: "repository"},
        },
        "type": "Opaque",
        "data": data,
    }


def drift_result(play: dict, resources: list[dict]) -> bool:
    variables = play_variables(play, load_variables())
    variables[PRIVATE_KEY_VAR] = "unit-test-private-key-sentinel"
    variables["argocd_repository_secret_info"] = {"resources": resources}
    task = next(
        task
        for task in iter_tasks(play)
        if "argocd_repository_secret_drifted"
        in (task.get("ansible.builtin.set_fact") or {})
    )
    expression = str(
        task["ansible.builtin.set_fact"]["argocd_repository_secret_drifted"]
    )
    result = evaluate_expression(expression, variables, expose_vars=True)
    return bool(result)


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
        private_key = "test-private-key-sentinel"
        result = self.run_without_vault(
            extra={APP_ID_VAR: app_id, PRIVATE_KEY_VAR: private_key}
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        missing = missing_required_messages(output)
        self.assertIn("Missing required", output)
        self.assertIn(INSTALLATION_ID_VAR, missing)
        self.assertNotIn(APP_ID_VAR, missing)
        self.assertNotIn(PRIVATE_KEY_VAR, missing)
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
        missing = missing_required_messages(output)
        self.assertIn("Missing required", output)
        self.assertIn(PRIVATE_KEY_VAR, missing)
        self.assertNotIn(APP_ID_VAR, missing)
        self.assertNotIn(INSTALLATION_ID_VAR, missing)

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

    def test_forbidden_credential_fields_make_secret_drifted(self) -> None:
        play = load_playbook()
        variables = load_variables()
        exact = expected_secret_data(variables)
        self.assertFalse(
            drift_result(play, [existing_secret(variables, exact)]),
            "an exact declared repository Secret must not drift",
        )
        for forbidden in (
            "project",
            "username",
            "password",
            "sshPrivateKey",
            "tlsClientCertData",
        ):
            drifted = dict(exact)
            drifted[forbidden] = encoded("forbidden")
            self.assertTrue(
                drift_result(play, [existing_secret(variables, drifted)]),
                f"a forbidden {forbidden} field must make the repository Secret drift",
            )
        wrong_app_id = dict(exact)
        wrong_app_id["githubAppID"] = encoded("999999")
        self.assertTrue(
            drift_result(play, [existing_secret(variables, wrong_app_id)]),
            "a repository Secret with the wrong App ID must drift",
        )
        self.assertFalse(
            drift_result(play, []),
            "a missing repository Secret is created by the normal task, not drift deletion",
        )

    def test_reconciliation_deletes_drifted_secret_before_exact_recreate(self) -> None:
        play = load_playbook()
        variables = play_variables(play, load_variables())
        variables[PRIVATE_KEY_VAR] = "unit-test-private-key-sentinel"
        delete_tasks = delete_secret_tasks(play)
        self.assertEqual(len(delete_tasks), 1)
        delete_task = delete_tasks[0]
        self.assertIs(delete_task.get("no_log"), True)
        self.assertIn("argocd_repository_secret_drifted", str(delete_task.get("when", "")))

        create_task = secret_tasks(play)[0]
        self.assertIn(
            "argocd_repository_secret_drifted", str(create_task.get("when", ""))
        )
        self.assertIn("resources | length == 0", str(create_task.get("when", "")))
        tasks = list(iter_tasks(play))
        self.assertLess(tasks.index(delete_task), tasks.index(create_task))

        existing = existing_secret(variables, expected_secret_data(variables))
        drifted_existing = existing_secret(
            variables,
            {**expected_secret_data(variables), "project": encoded("platform")},
        )
        context = dict(variables)
        context["argocd_repository_secret_info"] = {"resources": [drifted_existing]}
        context["argocd_repository_secret_drifted"] = True
        self.assertTrue(
            bool(
                evaluate_expression(
                    str(create_task["when"]), context, expose_vars=True
                )
            )
        )
        context["argocd_repository_secret_drifted"] = False
        self.assertFalse(bool(evaluate_expression(
            str(create_task["when"]), context, expose_vars=True
        )))
        context["argocd_repository_secret_info"] = {"resources": []}
        self.assertTrue(bool(evaluate_expression(
            str(create_task["when"]), context, expose_vars=True
        )))
        context["argocd_repository_secret_info"] = {"resources": [existing]}
        context["argocd_repository_secret_drifted"] = False
        self.assertFalse(bool(evaluate_expression(
            str(create_task["when"]), context, expose_vars=True
        )))

        definition = rendered_secret_definition(play, load_variables())
        fields = secret_fields(definition)
        self.assertEqual(set(fields), set(EXPECTED_FIELDS))
        self.assertNotIn("project", fields)

    def test_secret_tasks_hide_values_from_output(self) -> None:
        play = load_playbook()
        tasks = secret_tasks(play)
        self.assertEqual(len(tasks), 1)
        self.assertIs(tasks[0].get("no_log"), True)
        for delete_task in delete_secret_tasks(play):
            self.assertIs(delete_task.get("no_log"), True)

        secret_read_tasks = [
            task
            for task in iter_tasks(play)
            if isinstance(task.get("kubernetes.core.k8s_info"), dict)
            and task["kubernetes.core.k8s_info"].get("kind") == "Secret"
        ]
        self.assertEqual(
            len(
                [
                    task
                    for task in secret_read_tasks
                    if task["kubernetes.core.k8s_info"].get("name")
                    == "{{ argocd_repository_secret_name }}"
                ]
            ),
            2,
        )
        for task in secret_read_tasks:
            self.assertIs(task.get("no_log"), True)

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
