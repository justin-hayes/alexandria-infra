from __future__ import annotations

import copy
import unittest
from pathlib import Path
from typing import Any

import jinja2
import yaml


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-network.yml"
VARS = ROOT / "ansible/group_vars/all/vars.yml"
BASELINE_VALUES = ROOT / "tests/fixtures/network/default-cilium-values.yml"
DATAPATH_ASSERTION = "Confirm the active Cilium datapath settings"
SOCKET_ASSERTION = (
    "cilium_config.resources[0].data['bpf-lb-sock-hostns-only'] == 'true'"
)

TRIAL_INPUTS = {
    "kubeconfig_path": "/test/.config/alexandria/talos-trial/kubeconfig",
    "kube_context": "admin@talos-trial",
    "kube_api_endpoint": "192.168.0.20",
    "expected_nodes": 2,
    "ipam_mode": "kubernetes",
    "lb_ipam_pool_start": "192.168.0.248",
    "lb_ipam_pool_stop": "192.168.0.248",
    "extra_cilium_values": {
        "cgroup": {
            "autoMount": {"enabled": False},
            "hostRoot": "/sys/fs/cgroup",
        },
        "securityContext": {
            "capabilities": {
                "cleanCiliumState": ["NET_ADMIN", "SYS_ADMIN", "SYS_RESOURCE"],
                "ciliumAgent": [
                    "CHOWN",
                    "KILL",
                    "NET_ADMIN",
                    "NET_RAW",
                    "IPC_LOCK",
                    "SYS_ADMIN",
                    "SYS_RESOURCE",
                    "DAC_OVERRIDE",
                    "FOWNER",
                    "SETGID",
                    "SETUID",
                ],
            }
        },
    },
    "cilium_test_namespace_labels": {
        "pod-security.kubernetes.io/enforce": "privileged"
    },
}


def load_playbook() -> dict:
    plays = yaml.safe_load(PLAYBOOK.read_text())
    return plays[0]


def load_variables() -> dict:
    return yaml.safe_load(VARS.read_text())


def combine(first: Any, second: Any, recursive: bool = False) -> Any:
    if not isinstance(first, dict) or not isinstance(second, dict):
        return copy.deepcopy(second)
    combined = copy.deepcopy(first)
    for key, value in second.items():
        if (
            recursive
            and key in combined
            and isinstance(combined[key], dict)
            and isinstance(value, dict)
        ):
            combined[key] = combine(combined[key], value, recursive=True)
        else:
            combined[key] = copy.deepcopy(value)
    return combined


def jinja_environment() -> jinja2.Environment:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.globals["lookup"] = lambda *args, **kwargs: "/test"
    environment.filters["combine"] = combine
    return environment


def render(value: Any, variables: dict) -> Any:
    environment = jinja_environment()
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{{") and stripped.endswith("}}"):
            expression = stripped[2:-2].strip()
            return environment.compile_expression(expression)(**variables)
        return environment.from_string(value).render(**variables)
    if isinstance(value, list):
        return [render(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: render(item, variables) for key, item in value.items()}
    return value


def play_variables(
    play: dict, variables: dict, overrides: dict | None = None
) -> dict:
    overrides = overrides or {}
    resolved = {**variables, **overrides}
    for key, value in play.get("vars", {}).items():
        if key in overrides:
            continue
        resolved[key] = render(value, resolved)
    return resolved


def helm_values(
    play: dict, variables: dict, overrides: dict | None = None
) -> dict:
    resolved = play_variables(play, variables, overrides)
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
    return render(helm_task.get("values"), resolved)


def all_tasks(tasks: list[dict]) -> list[dict]:
    flattened: list[dict] = []
    for task in tasks:
        flattened.append(task)
        for section in ("block", "rescue", "always"):
            flattened.extend(all_tasks(task.get(section) or []))
    return flattened


def task_by_name(play: dict, name: str) -> dict:
    return next(
        task for task in all_tasks(play.get("tasks", [])) if task.get("name") == name
    )


def socket_lb_errors(play: dict) -> list[str]:
    errors: list[str] = []
    cilium_values = play.get("vars", {}).get("cilium_values", {})
    socket_lb = cilium_values.get("socketLB")
    if not isinstance(socket_lb, dict) or socket_lb.get("hostNamespaceOnly") is not True:
        errors.append(
            "cilium_values.socketLB.hostNamespaceOnly must be set to true "
            "(ADR 0008 §2)"
        )

    datapath = next(
        (
            task["ansible.builtin.assert"]
            for task in play.get("tasks", [])
            if task.get("name") == DATAPATH_ASSERTION
        ),
        None,
    )
    if datapath is None:
        errors.append(f"missing task: {DATAPATH_ASSERTION}")
    elif SOCKET_ASSERTION not in datapath.get("that", []):
        errors.append(
            "datapath assertion must check "
            "cilium-config bpf-lb-sock-hostns-only == 'true'"
        )
    return errors


class BootstrapNetworkTests(unittest.TestCase):
    """Socket load balancing must stay out of Pods (ADR 0008 §2)."""

    def test_playbook_keeps_socket_load_balancing_out_of_pods(self) -> None:
        self.assertEqual(socket_lb_errors(load_playbook()), [])

    def test_playbook_suppresses_gateway_nodeports(self) -> None:
        play = load_playbook()
        gateway_api = play.get("vars", {}).get("cilium_values", {}).get(
            "gatewayAPI", {}
        )
        self.assertIs(
            gateway_api.get("gatewayClass", {}).get("create"),
            False,
            "Cilium Helm values must leave GatewayClass creation to Ansible "
            "so its parametersRef is not overwritten",
        )
        definitions = []
        for task in play.get("tasks", []):
            module = task.get("kubernetes.core.k8s")
            if isinstance(module, dict) and isinstance(
                module.get("definition"), dict
            ):
                definitions.append(module["definition"])
        gatewayclass_configs = [
            definition
            for definition in definitions
            if definition.get("kind") == "CiliumGatewayClassConfig"
        ]
        self.assertEqual(len(gatewayclass_configs), 1)
        config = gatewayclass_configs[0]
        self.assertEqual(
            config.get("spec", {}).get("service", {}).get(
                "allocateLoadBalancerNodePorts"
            ),
            False,
        )
        gatewayclasses = [
            definition
            for definition in definitions
            if definition.get("kind") == "GatewayClass"
        ]
        self.assertEqual(len(gatewayclasses), 1)
        gatewayclass = gatewayclasses[0]
        self.assertEqual(gatewayclass.get("metadata", {}).get("name"), "cilium")
        self.assertEqual(
            gatewayclass.get("spec", {}).get("controllerName"),
            "io.cilium/gateway-controller",
        )
        self.assertEqual(
            gatewayclass.get("spec", {}).get("parametersRef"),
            {
                "group": "cilium.io",
                "kind": "CiliumGatewayClassConfig",
                "name": config["metadata"]["name"],
                "namespace": config["metadata"]["namespace"],
            },
        )
        assertion = next(
            (
                task["ansible.builtin.assert"]
                for task in play.get("tasks", [])
                if task.get("name")
                == "Confirm the Cilium GatewayClass suppresses NodePorts for Gateway Services"
            ),
            None,
        )
        self.assertIsNotNone(assertion)
        condition = " ".join(str(item) for item in assertion.get("that", []))
        self.assertIn("allocateLoadBalancerNodePorts", condition)
        self.assertIn("parametersRef", condition)

    def test_missing_socket_lb_setting_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        play.get("vars", {}).get("cilium_values", {}).pop("socketLB", None)
        errors = socket_lb_errors(play)
        self.assertIn(
            "cilium_values.socketLB.hostNamespaceOnly must be set to true "
            "(ADR 0008 §2)",
            errors,
        )

    def test_missing_socket_lb_assertion_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        for task in play.get("tasks", []):
            if task.get("name") == DATAPATH_ASSERTION:
                assertion = task["ansible.builtin.assert"]
                assertion["that"] = [
                    condition
                    for condition in assertion.get("that", [])
                    if condition != SOCKET_ASSERTION
                ]
        errors = socket_lb_errors(play)
        self.assertIn(
            "datapath assertion must check "
            "cilium-config bpf-lb-sock-hostns-only == 'true'",
            errors,
        )

    def test_default_inputs_render_todays_cilium_values(self) -> None:
        play = load_playbook()
        rendered = helm_values(play, load_variables())
        baseline = yaml.safe_load(BASELINE_VALUES.read_text())
        self.assertEqual(rendered, baseline)

    def test_default_inputs_keep_live_node_count_pool_and_namespace(self) -> None:
        play = load_playbook()
        resolved = play_variables(play, load_variables())
        self.assertEqual(resolved["expected_nodes"], 3)
        self.assertEqual(resolved["ipam_mode"], "cluster-pool")
        self.assertEqual(
            (
                resolved["lb_ipam_pool_start"],
                resolved["lb_ipam_pool_stop"],
            ),
            ("192.168.0.240", "192.168.0.247"),
        )
        pool_task = task_by_name(
            play, "Restrict the LB-IPAM pool to the generated shared Gateway service"
        )
        definition = render(
            pool_task["kubernetes.core.k8s"]["definition"], resolved
        )
        self.assertEqual(
            definition["spec"]["blocks"],
            [{"start": "192.168.0.240", "stop": "192.168.0.247"}],
        )
        namespace_task = task_by_name(
            play, "Create the isolated Cilium connectivity namespace"
        )
        namespace = render(
            namespace_task["kubernetes.core.k8s"]["definition"], resolved
        )
        self.assertEqual(namespace["metadata"], {"name": "cilium-test"})
        ready_task = task_by_name(
            play, "Confirm the complete three-Node cluster is Ready"
        )
        ready_condition = jinja_environment().compile_expression(
            ready_task["ansible.builtin.assert"]["that"]
        )
        self.assertTrue(
            ready_condition(
                cluster_nodes={"resources": [{}, {}, {}]}, **resolved
            )
        )
        self.assertFalse(
            ready_condition(cluster_nodes={"resources": [{}, {}]}, **resolved)
        )

    def test_trial_inputs_render_trial_cilium_values_pool_and_node_count(
        self,
    ) -> None:
        play = load_playbook()
        variables = load_variables()
        resolved = play_variables(play, variables, TRIAL_INPUTS)
        values = helm_values(play, variables, TRIAL_INPUTS)

        self.assertEqual(values["ipam"]["mode"], "kubernetes")
        self.assertEqual(
            values["ipam"]["operator"]["clusterPoolIPv4PodCIDRList"],
            ["10.42.0.0/16"],
        )
        self.assertEqual(values["k8sServiceHost"], "192.168.0.20")
        self.assertEqual(
            values["cgroup"],
            {"autoMount": {"enabled": False}, "hostRoot": "/sys/fs/cgroup"},
        )
        capabilities = values["securityContext"]["capabilities"]
        self.assertEqual(
            capabilities["cleanCiliumState"],
            ["NET_ADMIN", "SYS_ADMIN", "SYS_RESOURCE"],
        )
        self.assertEqual(
            capabilities["ciliumAgent"],
            [
                "CHOWN",
                "KILL",
                "NET_ADMIN",
                "NET_RAW",
                "IPC_LOCK",
                "SYS_ADMIN",
                "SYS_RESOURCE",
                "DAC_OVERRIDE",
                "FOWNER",
                "SETGID",
                "SETUID",
            ],
        )
        self.assertNotIn("SYS_MODULE", capabilities["cleanCiliumState"])
        self.assertNotIn("SYS_MODULE", capabilities["ciliumAgent"])
        self.assertEqual(values["socketLB"], {"hostNamespaceOnly": True})

        pool_task = task_by_name(
            play, "Restrict the LB-IPAM pool to the generated shared Gateway service"
        )
        definition = render(
            pool_task["kubernetes.core.k8s"]["definition"], resolved
        )
        self.assertEqual(
            definition["spec"]["blocks"],
            [{"start": "192.168.0.248", "stop": "192.168.0.248"}],
        )

        namespace_task = task_by_name(
            play, "Create the isolated Cilium connectivity namespace"
        )
        namespace = render(
            namespace_task["kubernetes.core.k8s"]["definition"], resolved
        )
        self.assertEqual(
            namespace["metadata"],
            {
                "name": "cilium-test",
                "labels": {
                    "pod-security.kubernetes.io/enforce": "privileged"
                },
            },
        )

        self.assertEqual(resolved["expected_nodes"], 2)
        ready_task = task_by_name(
            play, "Confirm the complete three-Node cluster is Ready"
        )
        ready_condition = jinja_environment().compile_expression(
            ready_task["ansible.builtin.assert"]["that"]
        )
        self.assertTrue(
            ready_condition(cluster_nodes={"resources": [{}, {}]}, **resolved)
        )
        self.assertFalse(
            ready_condition(
                cluster_nodes={"resources": [{}, {}, {}]}, **resolved
            )
        )

        hubble_task = task_by_name(
            play, "Confirm Hubble Relay has a ready peer for every Node"
        )
        hubble_until = jinja_environment().compile_expression(
            hubble_task["until"]
        )
        self.assertTrue(
            hubble_until(hubble_peers={"stdout": "true\ntrue"}, **resolved)
        )
        self.assertFalse(
            hubble_until(
                hubble_peers={"stdout": "true\ntrue\ntrue"}, **resolved
            )
        )

        datapath_task = task_by_name(play, DATAPATH_ASSERTION)
        self.assertIn(
            "cilium_config.resources[0].data['ipam'] == ipam_mode",
            datapath_task["ansible.builtin.assert"]["that"],
        )


if __name__ == "__main__":
    unittest.main()
