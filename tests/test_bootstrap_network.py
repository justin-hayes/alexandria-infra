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


GRPC_WEB_ASSERTION = (
    "((cilium_gatewayclass_config.resources[0].spec.httpOptions | default({}))"
    ".get('grpcWebTranslation') or {}).get('enabled') is sameas false"
)
GATEWAY_ASSERTIONS = (
    "cilium_config.resources[0].data['enable-gateway-api-alpn'] == 'true'",
    "cilium_config.resources[0].data['enable-gateway-api-app-protocol'] == 'true'",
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


def assertions(play: dict) -> list[str]:
    return [
        str(condition)
        for task in play.get("tasks", [])
        for condition in task.get("ansible.builtin.assert", {}).get("that", [])
    ]


def grpc_web_errors(play: dict) -> list[str]:
    """Check what the Argo CD CLI needs from the Gateway (ACCESS-01)."""
    errors: list[str] = []
    gateway_api = play.get("vars", {}).get("cilium_values", {}).get("gatewayAPI", {})
    if gateway_api.get("enableAlpn") is not True:
        errors.append("cilium_values.gatewayAPI.enableAlpn must be true")
    config = next(
        (
            task["kubernetes.core.k8s"]["definition"]
            for task in play.get("tasks", [])
            if task.get("kubernetes.core.k8s", {}).get("definition", {}).get("kind")
            == "CiliumGatewayClassConfig"
        ),
        {},
    )
    if config.get("spec", {}).get("httpOptions") != {
        "grpcWebTranslation": {"enabled": False}
    }:
        errors.append("the GatewayClass configuration must not translate gRPC-web")
    for required in (*GATEWAY_ASSERTIONS, GRPC_WEB_ASSERTION):
        if required not in assertions(play):
            errors.append(f"missing assertion: {required}")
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

    def test_gateway_accepts_the_argocd_cli(self) -> None:
        self.assertEqual(grpc_web_errors(load_playbook()), [])

    def test_gateway_settings_that_break_the_argocd_cli_are_rejected(self) -> None:
        def no_alpn(play: dict) -> None:
            play["vars"]["cilium_values"]["gatewayAPI"].pop("enableAlpn")

        def translated(play: dict) -> None:
            for task in play["tasks"]:
                definition = task.get("kubernetes.core.k8s", {}).get("definition", {})
                if definition.get("kind") == "CiliumGatewayClassConfig":
                    definition["spec"].pop("httpOptions")

        def unchecked(play: dict) -> None:
            for task in play["tasks"]:
                task.pop("ansible.builtin.assert", None)

        for mutate, expected in (
            (no_alpn, "enableAlpn must be true"),
            (translated, "must not translate gRPC-web"),
            (unchecked, "missing assertion"),
        ):
            with self.subTest(mutate=mutate.__name__):
                play = copy.deepcopy(load_playbook())
                mutate(play)
                self.assertIn(expected, "\n".join(grpc_web_errors(play)))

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
