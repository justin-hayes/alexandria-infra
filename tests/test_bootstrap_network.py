from __future__ import annotations

import copy
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-network.yml"
DATAPATH_ASSERTION = "Confirm the active Cilium datapath settings"
SOCKET_ASSERTION = (
    "cilium_config.resources[0].data['bpf-lb-sock-hostns-only'] == 'true'"
)


def load_playbook() -> dict:
    plays = yaml.safe_load(PLAYBOOK.read_text())
    return plays[0]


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


if __name__ == "__main__":
    unittest.main()
