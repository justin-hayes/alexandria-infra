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
