from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from typing import Any

import jinja2
import yaml


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-argocd.yml"
VARS = ROOT / "ansible/group_vars/all/vars.yml"
OWNERSHIP = ROOT / "docs/validation/ownership.json"
ALLOWLIST = ROOT / "docs/validation/readiness-allowlist.json"
REPOSITORY_URL = "https://github.com/justin-hayes/alexandria-platform.git"
ROOT_NAME = "root"
NAMESPACE = "argocd"
BOOTSTRAP_PATH = "clusters/homelab/bootstrap"
COMPLETE_PATH = "clusters/homelab"
CREATE_TASK = "Create the Argo CD root Application at the bootstrap catalog"
ADVANCE_TASK = "Advance the Argo CD root Application to the complete catalog"
READ_TASK = "Read the Argo CD root Application"
DECIDE_TASK = "Determine whether the Argo CD root Application needs bootstrap handoff"
REJECT_TASK = "Require the existing Argo CD root Application to use a declared catalog path"
VALIDATE_TASK = (
    "Require the existing Argo CD root Application to match the declared source and sync policy"
)
PROJECTS_TASK = "Read the Argo CD AppProjects during root handoff"
BOOTSTRAP_HEALTH_TASK = (
    "Wait for the Argo CD root Application to become Healthy at the bootstrap catalog"
)
COMPLETE_SYNC_TASK = "Wait for the Argo CD root Application to sync the complete catalog"
APPLICATIONS_HEALTH_TASK = (
    "Wait for every catalog Application except Mouseion to become Healthy"
)


def load_playbook() -> dict:
    return yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]


def load_variables() -> dict:
    return yaml.safe_load(VARS.read_text(encoding="utf-8"))


def render(value: Any, variables: dict) -> Any:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.globals["lookup"] = lambda *args, **kwargs: "/test"
    if isinstance(value, str):
        return environment.from_string(value).render(**variables)
    if isinstance(value, list):
        return [render(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: render(item, variables) for key, item in value.items()}
    return value


def all_tasks(play: dict) -> list[dict]:
    tasks: list[dict] = []
    for section in ("pre_tasks", "tasks", "post_tasks"):
        tasks.extend(play.get(section, []) or [])
    return tasks


def task_by_name(play: dict, name: str) -> dict | None:
    return next((task for task in all_tasks(play) if task.get("name") == name), None)


def play_variables(play: dict, variables: dict) -> dict:
    rendered = dict(variables)
    for key, value in play.get("vars", {}).items():
        rendered[key] = render(value, rendered)
    return rendered


def application_definitions(play: dict, variables: dict) -> list[dict]:
    definitions = []
    for task in all_tasks(play):
        module = task.get("kubernetes.core.k8s")
        if not isinstance(module, dict):
            continue
        definition = module.get("definition")
        if isinstance(definition, dict) and definition.get("kind") == "Application":
            definitions.append(render(definition, play_variables(play, variables)))
    return definitions


def expected_application_errors(definition: dict, path: str) -> list[str]:
    errors: list[str] = []
    metadata = definition.get("metadata", {})
    if metadata.get("name") != ROOT_NAME or metadata.get("namespace") != NAMESPACE:
        errors.append("root Application must be argocd/root")
    annotations = metadata.get("annotations", {})
    if annotations.get("argocd.argoproj.io/sync-options") != "Prune=confirm":
        errors.append("root Application must require prune confirmation")
    spec = definition.get("spec", {})
    if spec.get("project") != "default":
        errors.append("root Application must use Argo CD's default project")
    source = spec.get("source", {})
    if source.get("repoURL") != REPOSITORY_URL:
        errors.append("root Application repoURL must be the exact platform repository URL")
    if source.get("targetRevision") != "main":
        errors.append("root Application targetRevision must be main (GITOPS-01)")
    if source.get("path") != path:
        errors.append(f"root Application path must be {path}")
    destination = spec.get("destination", {})
    if destination.get("server") != "https://kubernetes.default.svc":
        errors.append("root Application destination server must be the cluster API")
    if destination.get("namespace") != NAMESPACE:
        errors.append("root Application destination namespace must be argocd")
    sync_policy = spec.get("syncPolicy", {})
    automated = sync_policy.get("automated", {})
    if automated.get("allowEmpty") is not False:
        errors.append("root Application automated sync must set allowEmpty: false")
    if automated.get("prune") is not True or automated.get("selfHeal") is not True:
        errors.append("root Application automated sync must enable prune and selfHeal")
    if "Prune=confirm" not in sync_policy.get("syncOptions", []):
        errors.append("root Application syncOptions must include Prune=confirm")
    return errors


def root_application_errors(play: dict, variables: dict) -> list[str]:
    errors: list[str] = []
    rendered_vars = play_variables(play, variables)
    if rendered_vars.get("argocd_repository_url") != REPOSITORY_URL:
        errors.append("argocd_repository_url must be the exact platform repository URL")
    if rendered_vars.get("argocd_root_application_name") != ROOT_NAME:
        errors.append("argocd_root_application_name must be root")
    if rendered_vars.get("argocd_root_bootstrap_path") != BOOTSTRAP_PATH:
        errors.append(f"argocd_root_bootstrap_path must be {BOOTSTRAP_PATH}")
    if rendered_vars.get("argocd_root_complete_path") != COMPLETE_PATH:
        errors.append(f"argocd_root_complete_path must be {COMPLETE_PATH}")

    named_tasks = {
        name: task_by_name(play, name)
        for name in (
            CREATE_TASK,
            ADVANCE_TASK,
            READ_TASK,
            DECIDE_TASK,
            REJECT_TASK,
            VALIDATE_TASK,
            PROJECTS_TASK,
            BOOTSTRAP_HEALTH_TASK,
            COMPLETE_SYNC_TASK,
            APPLICATIONS_HEALTH_TASK,
        )
    }
    for name, task in named_tasks.items():
        if task is None:
            errors.append(f"missing task: {name}")

    definitions = application_definitions(play, variables)
    if len(definitions) != 2:
        errors.append(
            "bootstrap-argocd.yml must declare exactly the root Application "
            f"(bootstrap and complete definitions); found {len(definitions)} Application tasks"
        )
    for definition in definitions:
        metadata = definition.get("metadata", {})
        if metadata.get("name") != ROOT_NAME or metadata.get("namespace") != NAMESPACE:
            errors.append("the only Application created by Ansible must be argocd/root")

    create = named_tasks[CREATE_TASK]
    advance = named_tasks[ADVANCE_TASK]
    if create is not None:
        definition = render(
            create.get("kubernetes.core.k8s", {}).get("definition", {}), rendered_vars
        )
        errors.extend(expected_application_errors(definition, BOOTSTRAP_PATH))
        if "resources | length == 0" not in str(create.get("when", "")):
            errors.append("root Application must be created only when it is absent")
    if advance is not None:
        definition = render(
            advance.get("kubernetes.core.k8s", {}).get("definition", {}), rendered_vars
        )
        errors.extend(expected_application_errors(definition, COMPLETE_PATH))
        if "argocd_root_handoff_needed" not in str(advance.get("when", "")):
            errors.append("root Application must advance only when bootstrap handoff is needed")

    decide = named_tasks[DECIDE_TASK]
    if decide is not None:
        set_fact = decide.get("ansible.builtin.set_fact", {})
        expression = str(set_fact.get("argocd_root_handoff_needed", ""))
        if "resources | length == 0" not in expression or not (
            "argocd_root_bootstrap_path" in expression
            or BOOTSTRAP_PATH in expression
        ):
            errors.append(
                "argocd_root_handoff_needed must be true only when absent or at the bootstrap path"
            )

    reject = named_tasks[REJECT_TASK]
    if reject is not None:
        assertion = reject.get("ansible.builtin.assert", {})
        condition = " ".join(str(item) for item in assertion.get("that", []))
        if (
            "argocd_root_bootstrap_path" not in condition
            or "argocd_root_complete_path" not in condition
            or "resources | length == 0" not in condition
        ):
            errors.append(
                "existing root Application path must be limited to the bootstrap and complete paths"
            )
        if not assertion.get("fail_msg"):
            errors.append("an unexpected root Application path must fail loudly")

    validate = named_tasks[VALIDATE_TASK]
    if validate is not None:
        assertion = validate.get("ansible.builtin.assert", {})
        condition = " ".join(str(item) for item in assertion.get("that", []))
        for required in (
            "spec.project",
            "spec.source.repoURL",
            "spec.source.targetRevision",
            "spec.destination.server",
            "spec.destination.namespace",
            "allowEmpty",
            "prune",
            "selfHeal",
            "syncOptions",
            "Prune=confirm",
            "argocd.argoproj.io/sync-options",
        ):
            if required not in condition:
                errors.append(
                    "existing root Application validation must check its declared "
                    f"source and sync policy ({required})"
                )
        if not assertion.get("fail_msg"):
            errors.append("an invalid existing root Application must fail loudly")
        if "resources | length == 1" not in str(validate.get("when", "")):
            errors.append(
                "existing root Application validation must run only when the root exists"
            )

    projects = named_tasks[PROJECTS_TASK]
    if projects is not None:
        until = str(projects.get("until", ""))
        if "platform" not in until or "mouseion" not in until:
            errors.append("root handoff must wait for both platform and mouseion AppProjects")
        if "argocd_root_handoff_needed" not in str(projects.get("when", "")):
            errors.append("project wait must run only during bootstrap handoff")
    for label, task, expected_path in (
        ("bootstrap", named_tasks[BOOTSTRAP_HEALTH_TASK], "argocd_root_bootstrap_path"),
        ("complete", named_tasks[COMPLETE_SYNC_TASK], "argocd_root_complete_path"),
    ):
        if task is None:
            continue
        until = str(task.get("until", ""))
        if label == "bootstrap" and "Healthy" not in until:
            errors.append(f"{label} root Application wait must require Healthy status")
        if label == "complete" and "status.health" in until:
            errors.append(
                "complete root Application wait must not require root health, "
                "which includes Mouseion"
            )
        for required in (
            "Synced",
            "comparedTo.source.path",
            "comparedTo.source.repoURL",
            "comparedTo.source.targetRevision",
            "comparedTo.destination.server",
            "comparedTo.destination.namespace",
            expected_path,
        ):
            if required not in until:
                errors.append(
                    f"{label} root Application wait must require the observed sync to match ({required})"
                )
        if "argocd_root_handoff_needed" not in str(task.get("when", "")):
            errors.append(f"{label} root Application wait must run only during handoff")

    applications = named_tasks[APPLICATIONS_HEALTH_TASK]
    if applications is not None:
        until = str(applications.get("until", ""))
        for required in ("Healthy", "'mouseion'", "argocd_root_application_name"):
            if required not in until:
                errors.append(f"catalog Application wait must use {required}")
        if "argocd_root_handoff_needed" not in str(applications.get("when", "")):
            errors.append("catalog Application wait must run only during handoff")

    if all(named_tasks[name] is not None for name in named_tasks):
        tasks = all_tasks(play)
        index = {task.get("name"): position for position, task in enumerate(tasks)}
        order = (
            READ_TASK,
            REJECT_TASK,
            VALIDATE_TASK,
            DECIDE_TASK,
            CREATE_TASK,
            PROJECTS_TASK,
            BOOTSTRAP_HEALTH_TASK,
            ADVANCE_TASK,
            COMPLETE_SYNC_TASK,
            APPLICATIONS_HEALTH_TASK,
        )
        positions = [index[name] for name in order]
        if positions != sorted(positions):
            errors.append(
                "root Application tasks must read/validate, create at bootstrap, wait for projects and health, then advance to complete"
            )

    text = PLAYBOOK.read_text(encoding="utf-8")
    for field in ("syncPolicy:", "allowEmpty: false", "prune: true", "selfHeal: true"):
        if text.count(field) != 1:
            errors.append(
                "root Application bootstrap and complete stages must share one definition "
                f"({field})"
            )
    if "ApplicationSet" in text or "directory:" in text:
        errors.append("root handoff must not use an ApplicationSet or directory generator")
    return errors


class BootstrapRootApplicationTests(unittest.TestCase):
    """Root Application handoff (BOOT-06, GITOPS-01, GITOPS-09; ADR 0008 §6)."""

    def test_root_application_is_staged_idempotently(self) -> None:
        self.assertEqual(
            root_application_errors(load_playbook(), load_variables()), []
        )

    def test_catalog_wait_ignores_only_mouseion_health(self) -> None:
        task = task_by_name(load_playbook(), APPLICATIONS_HEALTH_TASK)
        expression = jinja2.Environment().compile_expression(task["until"])

        def met(**health: str | None) -> bool:
            resources = [
                {
                    "metadata": {"name": name},
                    "status": {"health": {"status": status}} if status else {},
                }
                for name, status in health.items()
            ]
            return expression(
                argocd_catalog_applications={"resources": resources},
                argocd_root_application_name=ROOT_NAME,
            )

        self.assertTrue(met(root="Progressing", gateway="Healthy", mouseion="Progressing"))
        self.assertTrue(met(root="Healthy", gateway="Healthy"))
        self.assertFalse(met(gateway="Degraded", mouseion="Healthy"))
        self.assertFalse(met(gateway="Healthy", access=None))
        self.assertFalse(met(root="Progressing", mouseion="Healthy"))

    def test_missing_unexpected_path_rejection_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        play["tasks"] = [
            task for task in play["tasks"] if task.get("name") != REJECT_TASK
        ]
        errors = root_application_errors(play, load_variables())
        self.assertIn(f"missing task: {REJECT_TASK}", errors)

    def test_missing_project_wait_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        project_task = task_by_name(play, PROJECTS_TASK)
        project_task["until"] = "argocd_root_appprojects.resources | length == 1"
        errors = root_application_errors(play, load_variables())
        self.assertIn(
            "root handoff must wait for both platform and mouseion AppProjects", errors
        )

    def test_allow_empty_sync_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        create = task_by_name(play, CREATE_TASK)
        create["kubernetes.core.k8s"]["definition"]["spec"]["syncPolicy"][
            "automated"
        ]["allowEmpty"] = True
        errors = root_application_errors(play, load_variables())
        self.assertIn(
            "root Application automated sync must set allowEmpty: false", errors
        )

    def test_complete_path_omission_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        advance = task_by_name(play, ADVANCE_TASK)
        advance["kubernetes.core.k8s"]["definition"]["spec"]["source"][
            "path"
        ] = "{{ argocd_root_bootstrap_path }}"
        errors = root_application_errors(play, load_variables())
        self.assertIn(f"root Application path must be {COMPLETE_PATH}", errors)

    def test_missing_existing_root_validation_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        play["tasks"] = [
            task for task in play["tasks"] if task.get("name") != VALIDATE_TASK
        ]
        errors = root_application_errors(play, load_variables())
        self.assertIn(f"missing task: {VALIDATE_TASK}", errors)

    def test_weak_existing_root_validation_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        validation = task_by_name(play, VALIDATE_TASK)
        validation["ansible.builtin.assert"]["that"] = [
            condition
            for condition in validation["ansible.builtin.assert"]["that"]
            if "spec.source.repoURL" not in str(condition)
        ]
        errors = root_application_errors(play, load_variables())
        self.assertIn(
            "existing root Application validation must check its declared source and sync policy (spec.source.repoURL)",
            errors,
        )

    def test_stale_sync_status_without_compared_to_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        wait = task_by_name(play, BOOTSTRAP_HEALTH_TASK)
        wait["until"] = "\n".join(
            line
            for line in str(wait["until"]).splitlines()
            if "comparedTo.source.path" not in line
        )
        errors = root_application_errors(play, load_variables())
        self.assertIn(
            "bootstrap root Application wait must require the observed sync to match (comparedTo.source.path)",
            errors,
        )

    def test_root_claim_is_bootstrap_owned(self) -> None:
        document = json.loads(OWNERSHIP.read_text(encoding="utf-8"))
        self.assertIn(
            "argoproj.io/v1alpha1/Application/argocd/root",
            document["resource_claims"]["bootstrap"],
        )

    def test_root_handoff_is_not_allowlisted(self) -> None:
        document = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
        self.assertEqual(document.get("BootstrapReady", {}), {})


if __name__ == "__main__":
    unittest.main()
