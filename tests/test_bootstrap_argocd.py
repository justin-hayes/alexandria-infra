from __future__ import annotations

import copy
import itertools
import json
import re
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
ARGOCD_URL = "https://argocd.apps.justinhayes.me"
OPERATOR_GITHUB_USER_ID = "1644362"
LABEL_TASK = "Give the Argo CD namespace access to the Gateway"
COMPLETE_WAIT_TASK = (
    "Wait for the Argo CD root Application to sync the complete catalog"
)
DEX_EXPIRY = {"idTokens": "8h", "refreshTokens": {"absoluteLifetime": "8h"}}
DEX_CONFIG = {
    "expiry": DEX_EXPIRY,
    "connectors": [
        {
            "type": "github",
            "id": "github",
            "name": "GitHub",
            "grantTypes": ["authorization_code"],
            "config": {
                "clientID": "$argocd-dex-github:clientID",
                "clientSecret": "$argocd-dex-github:clientSecret",
            },
        }
    ],
}
NOTIFICATIONS_HEALTHCHECKS = "argocd-notifications-healthchecks"
NOTIFICATIONS_SERVICE_URL = "$healthchecks-url"
NOTIFICATIONS_TEMPLATES = {
    "mouseion-failed": "/fail",
    "mouseion-deployed": None,
}
NOTIFICATIONS_TRIGGERS = {
    "on-mouseion-failed": (
        "app.metadata.name == 'mouseion' and "
        "(app.status?.health?.status == 'Degraded' or "
        "app.status?.operationState?.phase == 'Error' or "
        "app.status?.operationState?.phase == 'Failed')"
    ),
    "on-mouseion-deployed": (
        "app.metadata.name == 'mouseion' and "
        "app.status?.sync?.status == 'Synced' and "
        "app.status?.health?.status == 'Healthy' and "
        "app.status?.operationState?.phase != 'Error' and "
        "app.status?.operationState?.phase != 'Failed'"
    ),
}
NOTIFICATIONS_SENDS = {
    "on-mouseion-failed": "mouseion-failed",
    "on-mouseion-deployed": "mouseion-deployed",
}
NOTIFICATIONS_SUBSCRIPTIONS = [
    {
        "recipients": ["healthchecks"],
        "triggers": ["on-mouseion-failed", "on-mouseion-deployed"],
    }
]
SERVER_RESTRICTION = {
    "apiVersion": "cilium.io/v2",
    "kind": "CiliumNetworkPolicy",
    "metadata": {"name": "argocd-server-deny", "namespace": ARGOCD_NAMESPACE},
    "spec": {
        "endpointSelector": {
            "matchLabels": {
                "app.kubernetes.io/instance": "argocd",
                "app.kubernetes.io/name": "argocd-server",
            }
        },
        "ingressDeny": [
            {
                "fromEndpoints": [
                    {
                        "matchExpressions": [
                            {
                                "key": "k8s:io.kubernetes.pod.namespace",
                                "operator": "Exists",
                            }
                        ]
                    }
                ]
            },
            {"fromEntities": ["world", "remote-node"]},
        ],
    },
}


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


def play_tasks(play: dict) -> list[dict]:
    tasks: list[dict] = []
    for section in ("pre_tasks", "tasks", "post_tasks"):
        tasks.extend(play.get(section, []) or [])
    return tasks


def task_by_name(play: dict, name: str) -> dict | None:
    return next((task for task in play_tasks(play) if task.get("name") == name), None)


def command_text(task: dict | None) -> str:
    if not isinstance(task, dict):
        return ""
    command = task.get("ansible.builtin.command")
    if not isinstance(command, dict):
        return ""
    argv = command.get("argv")
    if isinstance(argv, list):
        return " ".join(str(item) for item in argv)
    return str(command.get("cmd", ""))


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


BREAK_GLASS = "argocd_break_glass_admin"
BREAK_GLASS_DEFINITION = re.compile(BREAK_GLASS + r"""["']?\s*[:=]""")


def committed_break_glass_definitions() -> list[str]:
    """Every place under ansible/ that gives the break-glass switch a value."""
    return [
        f"{path.relative_to(ROOT)}: {line.strip()}"
        for path in sorted((ROOT / "ansible").rglob("*"))
        if path.is_file()
        for line in path.read_text(errors="replace").splitlines()
        if BREAK_GLASS_DEFINITION.search(line) and "-e '" not in line
    ]


def local_access_errors(play: dict, variables: dict) -> list[str]:
    """ACCESS-03 and ACCESS-06: normal values never turn local access on."""
    errors: list[str] = []
    if play.get("vars", {}).get(BREAK_GLASS) is not False:
        errors.append("the play must default the break-glass switch to false")
    first = next(iter(play.get("pre_tasks", [])), {})
    if first.get("ansible.builtin.assert", {}).get("that") != [
        f"{BREAK_GLASS} is boolean"
    ]:
        errors.append("the play must first require a boolean break-glass switch")
    cm = helm_values(play, variables).get("configs", {}).get("cm", {})
    for key in ("admin.enabled", "users.anonymous.enabled", "exec.enabled"):
        if cm.get(key) != "false":
            errors.append(f"argocd-cm must set {key} to false (ACCESS-03)")
    if any(key.startswith("accounts.") for key in cm):
        errors.append("argocd-cm must declare no local account (ACCESS-03)")
    return errors


def notifications_errors(values: Any) -> list[str]:
    """ADR 0017 §4: report Mouseion deployments to Healthchecks.io."""
    errors: list[str] = []
    notifications = (
        values.get("notifications") if isinstance(values, dict) else None
    )
    if not isinstance(notifications, dict):
        return ["argocd_values must configure notifications"]
    if notifications.get("secret") != {
        "create": False,
        "name": NOTIFICATIONS_HEALTHCHECKS,
    }:
        errors.append(
            "notifications.secret must set create: false and name: "
            f"{NOTIFICATIONS_HEALTHCHECKS}"
        )
    notifiers = notifications.get("notifiers")
    service_text = (
        notifiers.get("service.webhook.healthchecks")
        if isinstance(notifiers, dict)
        else None
    )
    service = yaml.safe_load(service_text) if isinstance(service_text, str) else None
    if (
        not isinstance(service, dict)
        or service.get("url") != NOTIFICATIONS_SERVICE_URL
    ):
        errors.append(
            "notifications must define webhook service healthchecks with "
            f"address {NOTIFICATIONS_SERVICE_URL}"
        )
    templates = notifications.get("templates")
    templates = templates if isinstance(templates, dict) else {}
    for name, expected_path in NOTIFICATIONS_TEMPLATES.items():
        key = f"template.{name}"
        text = templates.get(key)
        template = yaml.safe_load(text) if isinstance(text, str) else None
        webhook = template.get("webhook") if isinstance(template, dict) else None
        config = webhook.get("healthchecks") if isinstance(webhook, dict) else None
        if not isinstance(config, dict):
            errors.append(
                f"notifications must define template {name} for webhook healthchecks"
            )
            continue
        if config.get("method") != "POST":
            errors.append(f"template {name} must use method POST")
        if expected_path is None:
            if config.get("path") not in (None, ""):
                errors.append(
                    f"template {name} must post to the service address itself"
                )
        elif config.get("path") != expected_path:
            errors.append(f"template {name} must post to path {expected_path}")
    triggers = notifications.get("triggers")
    triggers = triggers if isinstance(triggers, dict) else {}
    for name, expected_when in NOTIFICATIONS_TRIGGERS.items():
        key = f"trigger.{name}"
        text = triggers.get(key)
        conditions = yaml.safe_load(text) if isinstance(text, str) else None
        if (
            not isinstance(conditions, list)
            or len(conditions) != 1
            or not isinstance(conditions[0], dict)
        ):
            errors.append(
                f"notifications must define trigger {name} with one condition"
            )
            continue
        trigger = conditions[0]
        if trigger.get("when") != expected_when:
            errors.append(f"trigger {name} must use condition {expected_when}")
        expected_send = [NOTIFICATIONS_SENDS[name]]
        if trigger.get("send") != expected_send:
            errors.append(
                f"trigger {name} must send template {NOTIFICATIONS_SENDS[name]}"
            )
        elif f"template.{expected_send[0]}" not in templates:
            errors.append(
                f"trigger {name} references undefined template "
                f"{NOTIFICATIONS_SENDS[name]}"
            )
    if notifications.get("subscriptions") != NOTIFICATIONS_SUBSCRIPTIONS:
        errors.append(
            "notifications must have one global subscription with recipients "
            "[healthchecks] and both Mouseion triggers, without oncePer or a selector"
        )
    if "oncePer" in yaml.safe_dump(notifications, sort_keys=True):
        errors.append("notifications must not use oncePer")
    return errors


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

    errors.extend(local_access_errors(play, variables))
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
    if cm.get("url") != ARGOCD_URL:
        errors.append(f"argocd-cm url must be {ARGOCD_URL} (ACCESS-01)")
    if cm.get("users.session.duration") != "8h":
        errors.append("argocd-cm must end sessions after 8h (ACCESS-03)")
    dex = yaml.safe_load(cm.get("dex.config") or "null")
    dex = dex if isinstance(dex, dict) else {}
    if dex.get("expiry") != DEX_EXPIRY or any(
        connector.get("grantTypes") != ["authorization_code"]
        for connector in dex.get("connectors") or []
    ):
        errors.append(
            "GitHub sessions must end 8h after sign-in: 8h ID tokens and no refresh (ACCESS-03)"
        )
    if dex != DEX_CONFIG:
        errors.append(
            "argocd-cm must declare only the Dex GitHub connector reading argocd-dex-github (ACCESS-02)"
        )
    rbac = configs.get("rbac", {}) if isinstance(configs, dict) else {}
    if rbac.get("policy.csv") != f"g, {OPERATOR_GITHUB_USER_ID}, role:admin":
        errors.append(
            "argocd-rbac-cm must grant role:admin to the operator's numeric ID only (ACCESS-05)"
        )
    if rbac.get("policy.default") != "role:none":
        errors.append("argocd-rbac-cm must default to role:none (ACCESS-05)")
    if rbac.get("scopes") != "[federated_claims.user_id]":
        errors.append(
            "argocd-rbac-cm must match on federated_claims.user_id (ACCESS-05)"
        )
    if values.get("extraObjects") != [SERVER_RESTRICTION]:
        errors.append(
            "the release must deny Pods, other Nodes and the outside world access to argocd-server"
        )
    errors.extend(notifications_errors(values))

    names = [task.get("name") for task in play_tasks(play)]
    label_task = task_by_name(play, LABEL_TASK) or {}
    label = render(label_task.get("kubernetes.core.k8s", {}), variables)
    definition = label.get("definition", {})
    if (
        label.get("state") != "present"
        or definition.get("kind") != "Namespace"
        or definition.get("metadata")
        != {
            "name": ARGOCD_NAMESPACE,
            "labels": {"alexandria.io/gateway-access": "true"},
        }
    ):
        errors.append("the argocd namespace must get the Gateway access label")
    elif not (
        names.index("Install the pinned Argo CD release")
        < names.index(LABEL_TASK)
        < names.index(COMPLETE_WAIT_TASK)
    ):
        errors.append(
            "the Gateway label must follow the release and precede the complete catalog wait"
        )

    restriction_assert = task_by_name(
        play, "Confirm only the Gateway and its own Node can reach the Argo CD server"
    )
    if (
        "argocd_server_restriction.resources[0].spec == argocd_values.extraObjects[0].spec"
        not in (restriction_assert or {})
        .get("ansible.builtin.assert", {})
        .get("that", [])
    ):
        errors.append("the playbook must confirm the live server network restriction")

    server = values.get("server", {}) if isinstance(values, dict) else {}
    ingress = server.get("ingress", {}) if isinstance(server, dict) else {}
    service = server.get("service", {}) if isinstance(server, dict) else {}
    if ingress.get("enabled") is not False:
        errors.append("Argo CD server must not enable an Ingress (ACCESS-01, C7)")
    if service.get("type") != "ClusterIP":
        errors.append(
            "Argo CD server Service must be ClusterIP, not a LoadBalancer (ACCESS-01, C7)"
        )

    for task in play_tasks(play):
        helm_task = task.get("kubernetes.core.helm")
        if isinstance(helm_task, dict) and helm_task.get("force"):
            errors.append(
                "the Argo CD Helm release must not force-replace every object"
            )

    manifest_task = task_by_name(play, "Read the pinned Argo CD release manifest")
    if command_text(manifest_task) != "helm get manifest argocd --namespace {{ argocd_namespace }} --kube-context {{ kube_context }}":
        errors.append("the playbook must read the deployed Helm release manifest")
    if manifest_task is not None and manifest_task.get("no_log") is not True:
        errors.append("the deployed Helm release manifest task must set no_log")

    diff_task = task_by_name(
        play, "Compare the live Argo CD release with the pinned manifest"
    )
    diff_command = command_text(diff_task)
    for token in ("kubectl", "diff", "--server-side", "--force-conflicts", "-f", "-"):
        if token not in diff_command:
            errors.append(f"live Argo CD drift detection must call kubectl diff ({token})")
    if diff_task is not None:
        if diff_task.get("changed_when") is not False:
            errors.append("live Argo CD drift detection must not report changed")
        if diff_task.get("no_log") is not True:
            errors.append("live Argo CD drift detection must set no_log")
        failed_when = str(diff_task.get("failed_when", ""))
        if "0" not in failed_when or "1" not in failed_when:
            errors.append("kubectl diff must accept exit codes 0 and 1")

    reconcile_task = task_by_name(
        play, "Reconcile live Argo CD drift with the pinned release"
    )
    reconcile_command = command_text(reconcile_task)
    if "helm upgrade argocd argo/argo-cd" not in reconcile_command:
        errors.append("live drift must be reconciled with helm upgrade")
    if "--reuse-values" not in reconcile_command or "--force" in reconcile_command:
        errors.append("drift reconciliation must reuse pinned values without --force")
    if reconcile_task is not None and "argocd_live_diff.rc == 1" not in str(
        reconcile_task.get("when", "")
    ):
        errors.append("helm upgrade must run only when live drift was detected")

    configmap_delete = task_by_name(
        play, "Remove drifted Argo CD ConfigMaps so the pinned release recreates them"
    )
    delete_module = (
        configmap_delete.get("kubernetes.core.k8s", {})
        if isinstance(configmap_delete, dict)
        else {}
    )
    if (
        not isinstance(delete_module, dict)
        or delete_module.get("state") != "absent"
        or delete_module.get("kind") != "ConfigMap"
        or "argocd_drifted_configmaps" not in str(
            (configmap_delete or {}).get("loop", "")
        )
    ):
        errors.append(
            "drifted Argo CD ConfigMaps must be removed before the pinned release recreates them"
        )

    configmap_assert = task_by_name(
        play, "Confirm Argo CD owns its configuration with the declared values"
    )
    assertion_text = (
        " ".join(
            str(condition)
            for condition in configmap_assert.get("ansible.builtin.assert", {}).get(
                "that", []
            )
        )
        if isinstance(configmap_assert, dict)
        else ""
    )
    for required in (
        "resource.customizations.health.argoproj.io_Application",
        "resource.customizations.health.argoproj.io_Application.lua",
        "data['admin.enabled'] == argocd_values.configs.cm['admin.enabled']",
        "data['users.anonymous.enabled'] == 'false'",
        "data['exec.enabled'] == 'false'",
        "select('match', 'accounts[.]') | list | length == 0",
        "application.resourceTrackingMethod",
        "server.insecure",
        "policy.csv",
        "policy.default",
        "policy.matchMode",
        "scopes",
        "data['url'] == 'https://argocd.apps.justinhayes.me'",
        "data['users.session.duration'] == '8h'",
        "data['dex.config'] == argocd_values.configs.cm['dex.config']",
        "'g, ' ~ argocd_operator_github_user_id ~ ', role:admin'",
        "data['policy.default'] == 'role:none'",
        "data['scopes'] == '[federated_claims.user_id]'",
        "argocd_declared_configmap_data['argocd-cm']",
        "argocd_declared_configmap_data['argocd-cmd-params-cm']",
        "argocd_declared_configmap_data['argocd-rbac-cm']",
    ):
        if required not in assertion_text:
            errors.append(
                f"the Argo CD ConfigMap assertion must verify exact configuration ({required})"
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

    def test_force_helm_release_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        next(
            task["kubernetes.core.helm"]
            for task in play["tasks"]
            if "kubernetes.core.helm" in task
        )["force"] = True
        errors = bootstrap_argocd_errors(play, load_variables(), site_imports())
        self.assertIn(
            "the Argo CD Helm release must not force-replace every object", errors
        )

    def test_missing_live_drift_reconciliation_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        play["tasks"] = [
            task
            for task in play["tasks"]
            if task.get("name")
            not in (
                "Compare the live Argo CD release with the pinned manifest",
                "Reconcile live Argo CD drift with the pinned release",
            )
        ]
        errors = bootstrap_argocd_errors(play, load_variables(), site_imports())
        self.assertIn("live Argo CD drift detection must call kubectl diff (kubectl)", errors)
        self.assertIn("live drift must be reconciled with helm upgrade", errors)

    def test_weak_configmap_assertion_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        assertion = next(
            task["ansible.builtin.assert"]
            for task in play["tasks"]
            if task.get("name")
            == "Confirm Argo CD owns its configuration with the declared values"
        )
        assertion["that"] = [
            condition
            for condition in assertion["that"]
            if "server.insecure" not in str(condition)
        ]
        errors = bootstrap_argocd_errors(play, load_variables(), site_imports())
        self.assertIn(
            "the Argo CD ConfigMap assertion must verify exact configuration (server.insecure)",
            errors,
        )

    def mutated_errors(self, mutate) -> list[str]:
        play = copy.deepcopy(load_playbook())
        mutate(play)
        return bootstrap_argocd_errors(play, load_variables(), site_imports())

    def test_normal_values_cannot_turn_the_administrator_on(self) -> None:
        play = load_playbook()
        # No extra vars: the play default wins over every committed value.
        for committed in ({}, {BREAK_GLASS: True}):
            with self.subTest(committed=committed):
                values = helm_values(play, {**load_variables(), **committed})
                self.assertEqual(values["configs"]["cm"]["admin.enabled"], "false")
        self.assertEqual(
            committed_break_glass_definitions(),
            [f"ansible/playbooks/bootstrap-argocd.yml: {BREAK_GLASS}: false"],
        )
        switched_on = helm_values(
            {**play, "vars": {**play["vars"], BREAK_GLASS: True}}, load_variables()
        )
        self.assertEqual(switched_on["configs"]["cm"]["admin.enabled"], "true")

    def test_values_that_turn_local_access_on_are_rejected(self) -> None:
        def value(key: str, setting: str):
            return lambda play: play["vars"]["argocd_values"]["configs"][
                "cm"
            ].__setitem__(key, setting)

        cases = (
            (value("admin.enabled", "true"), "set admin.enabled to false"),
            (value("users.anonymous.enabled", "true"), "users.anonymous.enabled"),
            (value("exec.enabled", "true"), "set exec.enabled to false"),
            (value("accounts.robot", "apiKey"), "no local account"),
            (
                lambda play: play["vars"].__setitem__(BREAK_GLASS, True),
                "default the break-glass switch to false",
            ),
            (
                lambda play: play["vars"].__setitem__(BREAK_GLASS, "false"),
                "default the break-glass switch to false",
            ),
            (lambda play: play["pre_tasks"].pop(0), "require a boolean"),
        )
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, "\n".join(self.mutated_errors(mutate)))

    def test_each_run_leaves_the_password_state_of_its_switch(self) -> None:
        play = load_playbook()
        self.assertEqual(
            play["vars"]["argocd_clear_admin_password_command"][-1],
            '''{"data":{"admin.password":null,"admin.passwordMtime":null}}''',
        )
        remove = task_by_name(
            play, "Remove the initial administrator password Secret"
        )
        self.assertEqual(remove["kubernetes.core.k8s"]["state"], "absent")
        self.assertEqual(
            remove["kubernetes.core.k8s"]["name"], "argocd-initial-admin-secret"
        )
        self.assertEqual(remove["when"], f"not {BREAK_GLASS}")
        restart = task_by_name(play, "Generate a new initial administrator password")
        self.assertEqual(restart["when"][0], BREAK_GLASS)
        names = [task.get("name") for task in play_tasks(play)]
        self.assertLess(
            names.index(
                "Clear a leftover administrator password before turning the administrator on"
            ),
            names.index("Install the pinned Argo CD release"),
        )
        # The cleanup follows the last change to argocd-cm and precedes every wait.
        self.assertLess(
            names.index("Reconcile live Argo CD drift with the pinned release"),
            names.index("Remove the initial administrator password Secret"),
        )
        self.assertLess(
            names.index("Clear the administrator password, API tokens and local accounts"),
            names.index("Wait for the Argo CD controllers"),
        )
        for task in play_tasks(play):
            if "Secret" in str(task.get("kubernetes.core.k8s_info", {})):
                self.assertIs(task.get("no_log"), True, task["name"])

    def test_changed_sign_in_settings_are_rejected(self) -> None:
        cases = (
            ("cm", "url", "https://argocd.example.com", "url must be"),
            ("cm", "users.session.duration", "24h", "after 8h"),
            ("cm", "dex.config", "connectors: []", "Dex GitHub connector"),
            ("rbac", "policy.csv", "g, justin-hayes, role:admin", "numeric ID only"),
            ("rbac", "policy.default", "role:readonly", "default to role:none"),
            ("rbac", "scopes", "[groups]", "federated_claims.user_id"),
        )
        for section, key, value, expected in cases:
            with self.subTest(key=key):
                errors = self.mutated_errors(
                    lambda play: play["vars"]["argocd_values"]["configs"][
                        section
                    ].__setitem__(key, value)
                )
                self.assertIn(expected, "\n".join(errors))

    def test_github_sessions_that_outlive_8h_are_rejected(self) -> None:
        def dex_mutation(change):
            def mutate(play: dict) -> None:
                cm = play["vars"]["argocd_values"]["configs"]["cm"]
                dex = yaml.safe_load(cm["dex.config"])
                change(dex)
                cm["dex.config"] = yaml.safe_dump(dex)

            return mutate

        cases = {
            "no expiry": lambda dex: dex.pop("expiry"),
            "Dex default ID tokens": lambda dex: dex["expiry"].pop("idTokens"),
            "long ID tokens": lambda dex: dex["expiry"].update(idTokens="24h"),
            "long refresh": lambda dex: dex["expiry"]["refreshTokens"].update(
                absoluteLifetime="24h"
            ),
            "refresh allowed": lambda dex: dex["connectors"][0].pop("grantTypes"),
            "refresh granted": lambda dex: dex["connectors"][0]["grantTypes"].append(
                "refresh_token"
            ),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertIn(
                    "GitHub sessions must end 8h after sign-in",
                    "\n".join(self.mutated_errors(dex_mutation(change))),
                )

    def test_normal_run_removes_all_local_access_material(self) -> None:
        play = load_playbook()
        pattern = play["vars"]["argocd_local_access_keys"]
        removed = (
            "admin.password",
            "admin.passwordMtime",
            "admin.tokens",
            "accounts.robot.password",
            "accounts.robot.passwordMtime",
            "accounts.robot.tokens",
        )
        kept = ("server.secretkey", "dex.github.clientSecret", "admin.passwords")
        self.assertEqual(
            [key for key in removed + kept if re.match(pattern, key)], list(removed)
        )

        clear = task_by_name(
            play, "Clear the administrator password, API tokens and local accounts"
        )
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.tests["match"] = lambda value, regex: bool(re.match(regex, value))
        environment.filters["product"] = lambda a, b: list(itertools.product(a, b))
        environment.filters["to_json"] = json.dumps
        keys = environment.compile_expression(
            clear["vars"]["argocd_leftover_keys"].strip("{} \n")
        )(
            argocd_server_secret={
                "resources": [{"data": dict.fromkeys(removed + kept, "")}]
            },
            argocd_local_access_keys=pattern,
        )
        argv = environment.compile_expression(
            clear["ansible.builtin.command"]["argv"].strip("{} \n")
        )(
            argocd_clear_admin_password_command=play["vars"][
                "argocd_clear_admin_password_command"
            ],
            argocd_leftover_keys=keys,
            none=None,
        )
        self.assertEqual(
            argv[:-1], play["vars"]["argocd_clear_admin_password_command"][:-1]
        )
        self.assertEqual(json.loads(argv[-1]), {"data": dict.fromkeys(removed)})
        self.assertIs(clear["no_log"], True)
        self.assertEqual(
            clear["when"],
            [f"not {BREAK_GLASS}", "argocd_leftover_keys | length > 0"],
        )

        confirm = task_by_name(
            play, "Confirm the administrator password matches the break-glass switch"
        )
        self.assertIn(
            "select('match', argocd_local_access_keys) | list | length == 0",
            "\n".join(confirm["ansible.builtin.assert"]["that"]),
        )

    def test_weaker_server_restriction_is_rejected(self) -> None:
        def same_namespace_only(spec: dict) -> None:
            spec["ingressDeny"][0]["fromEndpoints"] = [{}]

        def world_allowed(spec: dict) -> None:
            spec["ingressDeny"].pop()

        def other_nodes_allowed(spec: dict) -> None:
            spec["ingressDeny"][1]["fromEntities"].remove("remote-node")

        def gateway_denied(spec: dict) -> None:
            spec["ingressDeny"][1]["fromEntities"].append("ingress")

        for mutate in (
            same_namespace_only,
            world_allowed,
            other_nodes_allowed,
            gateway_denied,
        ):
            with self.subTest(mutate=mutate.__name__):
                errors = self.mutated_errors(
                    lambda play: mutate(
                        play["vars"]["argocd_values"]["extraObjects"][0]["spec"]
                    )
                )
                self.assertIn(
                    "the release must deny Pods, other Nodes and the outside world access to argocd-server",
                    errors,
                )

    def test_notifications_report_mouseion_to_healthchecks(self) -> None:
        values = helm_values(load_playbook(), load_variables())
        notifications = values["notifications"]
        self.assertEqual(
            notifications["secret"],
            {"create": False, "name": NOTIFICATIONS_HEALTHCHECKS},
        )
        self.assertEqual(
            yaml.safe_load(notifications["notifiers"]["service.webhook.healthchecks"]),
            {"url": NOTIFICATIONS_SERVICE_URL},
        )
        for name, expected_when in NOTIFICATIONS_TRIGGERS.items():
            [trigger] = yaml.safe_load(
                notifications["triggers"][f"trigger.{name}"]
            )
            self.assertEqual(trigger["when"], expected_when)
            self.assertEqual(trigger["send"], [NOTIFICATIONS_SENDS[name]])
        failed = yaml.safe_load(
            notifications["templates"]["template.mouseion-failed"]
        )
        self.assertEqual(failed["webhook"]["healthchecks"]["method"], "POST")
        self.assertEqual(
            failed["webhook"]["healthchecks"]["path"], "/fail"
        )
        deployed = yaml.safe_load(
            notifications["templates"]["template.mouseion-deployed"]
        )
        self.assertEqual(deployed["webhook"]["healthchecks"]["method"], "POST")
        self.assertNotIn("path", deployed["webhook"]["healthchecks"])
        self.assertEqual(
            notifications["subscriptions"], NOTIFICATIONS_SUBSCRIPTIONS
        )
        self.assertNotIn("oncePer", yaml.safe_dump(notifications))

    def test_wrong_notifications_values_are_rejected(self) -> None:
        def mutate(function):
            def apply(play: dict) -> None:
                function(play["vars"]["argocd_values"]["notifications"])

            return apply

        cases = (
            (
                lambda notifications: notifications["secret"].update(
                    name="argocd-notifications-other"
                ),
                f"notifications.secret must set create: false and name: {NOTIFICATIONS_HEALTHCHECKS}",
            ),
            (
                lambda notifications: notifications["notifiers"].update(
                    {"service.webhook.healthchecks": "url: https://example.com\n"}
                ),
                "notifications must define webhook service healthchecks with address $healthchecks-url",
            ),
            (
                lambda notifications: notifications["triggers"].pop(
                    "trigger.on-mouseion-failed"
                ),
                "notifications must define trigger on-mouseion-failed with one condition",
            ),
            (
                lambda notifications: notifications["triggers"].__setitem__(
                    "trigger.on-mouseion-failed",
                    "- when: app.metadata.name == 'mouseion' and "
                    "app.status.operationState.phase in ['Error', 'Failed']\n"
                    "  send: [mouseion-failed]\n",
                ),
                "trigger on-mouseion-failed must use condition "
                + NOTIFICATIONS_TRIGGERS["on-mouseion-failed"],
            ),
            (
                lambda notifications: notifications["triggers"].__setitem__(
                    "trigger.on-mouseion-deployed",
                    "- when: app.metadata.name == 'mouseion' and "
                    "app.status?.sync?.status == 'Synced' and "
                    "app.status?.health?.status == 'Healthy'\n"
                    "  send: [mouseion-deployed]\n",
                ),
                "trigger on-mouseion-deployed must use condition "
                + NOTIFICATIONS_TRIGGERS["on-mouseion-deployed"],
            ),
            (
                lambda notifications: notifications["templates"].__setitem__(
                    "template.mouseion-failed",
                    notifications["templates"]["template.mouseion-failed"].replace(
                        "path: /fail", "path: /"
                    ),
                ),
                "template mouseion-failed must post to path /fail",
            ),
            (
                lambda notifications: notifications["templates"].__setitem__(
                    "template.mouseion-failed",
                    notifications["templates"]["template.mouseion-failed"].replace(
                        "    method: POST\n", ""
                    ),
                ),
                "template mouseion-failed must use method POST",
            ),
            (
                lambda notifications: notifications["templates"].__setitem__(
                    "template.mouseion-deployed",
                    notifications["templates"]["template.mouseion-deployed"]
                    + "    path: /fail\n",
                ),
                "template mouseion-deployed must post to the service address itself",
            ),
            (
                lambda notifications: notifications["subscriptions"][0].update(
                    oncePer="app.status.sync.revision"
                ),
                "notifications must not use oncePer",
            ),
        )
        for mutate_notifications, expected in cases:
            with self.subTest(expected=expected):
                errors = self.mutated_errors(mutate(mutate_notifications))
                self.assertIn(expected, errors)

    def test_missing_or_late_gateway_label_is_rejected(self) -> None:
        def missing(play: dict) -> None:
            play["tasks"].remove(task_by_name(play, LABEL_TASK))

        def late(play: dict) -> None:
            task = task_by_name(play, LABEL_TASK)
            play["tasks"].remove(task)
            play["tasks"].append(task)

        self.assertIn(
            "the argocd namespace must get the Gateway access label",
            self.mutated_errors(missing),
        )
        self.assertIn(
            "the Gateway label must follow the release and precede the complete catalog wait",
            self.mutated_errors(late),
        )


if __name__ == "__main__":
    unittest.main()
