from __future__ import annotations

import copy
import unittest
from pathlib import Path
from typing import Any

import jinja2
import yaml


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-argocd.yml"
SITE = ROOT / "ansible/playbooks/site.yml"
VARS = ROOT / "ansible/group_vars/all/vars.yml"
HEALTH_KEY = "resource.customizations.health.argoproj.io_Application"
WRONG_HEALTH_KEY = HEALTH_KEY + ".lua"
ARGOCD_CHART_VERSION = "10.20.14"
ARGOCD_VERSION = "v3.6.7"
ARGOCD_NAMESPACE = "argocd"


def load_playbook() -> dict:
    plays = yaml.safe_load(PLAYBOOK.read_text())
    return plays[0]


def load_variables() -> dict:
    return yaml.safe_load(VARS.read_text())


def site_imports() -> list[str]:
    plays = yaml.safe_load(SITE.read_text())
    imports: list[str] = []
    for play in plays:
        if not isinstance(play, dict):
            continue
        for key in ("ansible.builtin.import_playbook", "import_playbook"):
            if key in play:
                imports.append(str(play[key]))
    return imports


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


def helm_values(play: dict, variables: dict) -> dict:
    play_vars = dict(variables)
    for key, value in play.get("vars", {}).items():
        play_vars[key] = render(value, play_vars)
    helm_task = next(
        (
            task["kubernetes.core.helm"]
            for task in play.get("tasks", [])
            if "kubernetes.core.helm" in task
        ),
        None,
    )
    if helm_task is None:
        return {}
    values = helm_task.get("values")
    if isinstance(values, str):
        values = play_vars.get(values.strip("{} "), values)
    return render(values, play_vars)


def bootstrap_argocd_errors(
    play: dict, variables: dict, imports: list[str]
) -> list[str]:
    errors: list[str] = []
    if variables.get("argocd_chart_version") != ARGOCD_CHART_VERSION:
        errors.append(
            f"argocd_chart_version must be {ARGOCD_CHART_VERSION} (BOOT-05)"
        )
    if variables.get("argocd_version") != ARGOCD_VERSION:
        errors.append(f"argocd_version must be {ARGOCD_VERSION} (BOOT-05)")
    if variables.get("argocd_namespace") != ARGOCD_NAMESPACE:
        errors.append(f"argocd_namespace must be {ARGOCD_NAMESPACE} (BOOT-01)")
    if play.get("hosts") != "localhost" or play.get("connection") != "local":
        errors.append("Argo CD bootstrap play must run on localhost with connection local")

    repository_task = next(
        (
            task["kubernetes.core.helm_repository"]
            for task in play.get("tasks", [])
            if "kubernetes.core.helm_repository" in task
        ),
        None,
    )
    if (
        repository_task is None
        or repository_task.get("name") != "argo"
        or repository_task.get("repo_url") != "https://argoproj.github.io/argo-helm"
    ):
        errors.append("the argo Helm repository must be registered")

    helm_task = next(
        (
            task["kubernetes.core.helm"]
            for task in play.get("tasks", [])
            if "kubernetes.core.helm" in task
        ),
        None,
    )
    if helm_task is None:
        errors.append("missing kubernetes.core.helm release task")
    else:
        play_vars = dict(variables)
        for key, value in play.get("vars", {}).items():
            play_vars[key] = render(value, play_vars)
        resolved = render(helm_task, play_vars)
        expected = {
            "name": "argocd",
            "chart_ref": "argo/argo-cd",
            "chart_version": ARGOCD_CHART_VERSION,
            "release_namespace": ARGOCD_NAMESPACE,
            "release_state": "present",
            "create_namespace": True,
            "wait": True,
        }
        for key, value in expected.items():
            if resolved.get(key) != value:
                errors.append(f"Helm release {key} must be {value!r}")

    values = helm_values(play, variables)
    configs = values.get("configs", {})
    cm = configs.get("cm", {}) if isinstance(configs, dict) else {}
    params = configs.get("params", {}) if isinstance(configs, dict) else {}
    if WRONG_HEALTH_KEY in cm:
        errors.append(
            f"argocd-cm must use the exact health key {HEALTH_KEY}, not the .lua suffix"
        )
    health = cm.get(HEALTH_KEY)
    if not isinstance(health, str) or not health.strip():
        errors.append(f"argocd-cm must set the Lua health check at {HEALTH_KEY}")
    elif "hs.status" not in health or "return hs" not in health:
        errors.append("the Application health check must be a Lua health function")
    if cm.get("application.resourceTrackingMethod") != "annotation":
        errors.append(
            "argocd-cm must set application.resourceTrackingMethod to annotation (G6)"
        )
    if params.get("server.insecure") != "true" or not isinstance(
        params.get("server.insecure"), str
    ):
        errors.append(
            'argocd-cmd-params-cm must set server.insecure to the string "true" (ACCESS-01)'
        )
    server = values.get("server", {}) if isinstance(values, dict) else {}
    ingress = server.get("ingress", {}) if isinstance(server, dict) else {}
    service = server.get("service", {}) if isinstance(server, dict) else {}
    if ingress.get("enabled") is not False:
        errors.append("Argo CD server must not enable an Ingress (ACCESS-01, C7)")
    if service.get("type") != "ClusterIP":
        errors.append(
            "Argo CD server Service must be ClusterIP, not a LoadBalancer (ACCESS-01, C7)"
        )

    if "bootstrap-network.yml" not in imports:
        errors.append("site.yml must import bootstrap-network.yml")
    if "bootstrap-argocd.yml" not in imports:
        errors.append("site.yml must import bootstrap-argocd.yml")
    elif (
        "bootstrap-network.yml" in imports
        and imports.index("bootstrap-argocd.yml") < imports.index("bootstrap-network.yml")
    ):
        errors.append(
            "site.yml must import bootstrap-argocd.yml after bootstrap-network.yml (BOOT-05)"
        )
    return errors


class BootstrapArgocdTests(unittest.TestCase):
    """Argo CD is installed by the pinned Bootstrap playbook (BOOT-01, BOOT-02,
    BOOT-05, ACCESS-01; ADR 0008 §3)."""

    def test_playbook_installs_pinned_argocd_with_required_values(self) -> None:
        errors = bootstrap_argocd_errors(
            load_playbook(), load_variables(), site_imports()
        )
        self.assertEqual(errors, [])

    def test_health_check_with_lua_suffix_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        values = play.get("vars", {}).get("argocd_values")
        cm = values["configs"]["cm"]
        cm[WRONG_HEALTH_KEY] = cm.pop(HEALTH_KEY)
        errors = bootstrap_argocd_errors(play, load_variables(), site_imports())
        self.assertIn(
            f"argocd-cm must use the exact health key {HEALTH_KEY}, not the .lua suffix",
            errors,
        )

    def test_missing_server_insecure_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        play["vars"]["argocd_values"]["configs"]["params"].pop("server.insecure")
        errors = bootstrap_argocd_errors(play, load_variables(), site_imports())
        self.assertIn(
            'argocd-cmd-params-cm must set server.insecure to the string "true" (ACCESS-01)',
            errors,
        )

    def test_ingress_or_loadbalancer_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        server = play["vars"]["argocd_values"]["server"]
        server["ingress"]["enabled"] = True
        server["service"]["type"] = "LoadBalancer"
        errors = bootstrap_argocd_errors(play, load_variables(), site_imports())
        self.assertIn(
            "Argo CD server must not enable an Ingress (ACCESS-01, C7)", errors
        )
        self.assertIn(
            "Argo CD server Service must be ClusterIP, not a LoadBalancer (ACCESS-01, C7)",
            errors,
        )

    def test_wrong_chart_pin_is_rejected(self) -> None:
        variables = load_variables()
        variables["argocd_chart_version"] = "10.20.13"
        errors = bootstrap_argocd_errors(load_playbook(), variables, site_imports())
        self.assertIn(
            f"argocd_chart_version must be {ARGOCD_CHART_VERSION} (BOOT-05)", errors
        )

    def test_import_before_network_is_rejected(self) -> None:
        imports = list(site_imports())
        imports.remove("bootstrap-argocd.yml")
        imports.insert(imports.index("bootstrap-network.yml"), "bootstrap-argocd.yml")
        errors = bootstrap_argocd_errors(load_playbook(), load_variables(), imports)
        self.assertIn(
            "site.yml must import bootstrap-argocd.yml after bootstrap-network.yml (BOOT-05)",
            errors,
        )


if __name__ == "__main__":
    unittest.main()
