from __future__ import annotations

import copy
import unittest
from pathlib import Path
from typing import Any

import jinja2
import yaml

from playbook_test_support import tasks_with_ancestors


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-network.yml"
VARS = ROOT / "ansible/group_vars/all/vars.yml"
SITE = ROOT / "ansible/playbooks/site.yml"
BASELINE_VALUES = ROOT / "tests/fixtures/network/default-cilium-values.yml"
DATAPATH_ASSERTION = "Confirm the active Cilium datapath settings"
SOCKET_ASSERTION = (
    "cilium_config.resources[0].data['bpf-lb-sock-hostns-only'] == 'true'"
)
# What site.yml passes when it imports the playbook for Talos.
TALOS_INPUTS = {
    "expected_nodes": 3,
    "ipam_mode": "kubernetes",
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


def load_variables() -> dict:
    return yaml.safe_load(VARS.read_text())


def talos_variables() -> dict:
    variables = {**load_variables(), "cluster_platform": "talos"}
    variables["kube_context"] = render(variables["kube_context"], variables)
    return variables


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


def task_by_name(play: dict, name: str) -> dict:
    return next(
        task
        for task, _ in tasks_with_ancestors(play)
        if task.get("name") == name
    )


def assertion_conditions(task: dict) -> list[str]:
    that = task.get("ansible.builtin.assert", {}).get("that", [])
    if isinstance(that, str):
        return [that]
    return [str(condition) for condition in that]


def assertion_passes(task: dict, **variables: Any) -> bool:
    environment = jinja_environment()
    return all(
        bool(environment.compile_expression(condition)(**variables))
        for condition in assertion_conditions(task)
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


CONNECTIVITY_CLEANUP = "Remove the isolated Cilium connectivity namespace"


def task_chain_with_ancestors(play: dict, name: str) -> list[dict] | None:
    for task, ancestors in tasks_with_ancestors(play):
        if task.get("name") == name:
            return [*ancestors, task]
    return None


def connectivity_cleanup_errors(play: dict) -> list[str]:
    errors: list[str] = []
    chain = task_chain_with_ancestors(play, CONNECTIVITY_CLEANUP)
    if chain is None:
        return [f"missing task: {CONNECTIVITY_CLEANUP}"]
    task = chain[-1]
    for item in chain:
        if item is task:
            where = "the removal task"
        elif item is play:
            where = "the play of the removal task"
        else:
            where = "an enclosing block of the removal task"
        for key in ("ignore_errors", "failed_when"):
            if key in item:
                errors.append(f"{where} must not set {key}")
    removal = task.get("kubernetes.core.k8s")
    if not isinstance(removal, dict):
        errors.append("the removal task must use kubernetes.core.k8s")
        return errors
    for key, value in (
        ("state", "absent"),
        ("api_version", "v1"),
        ("kind", "Namespace"),
        ("name", "cilium-test"),
    ):
        if removal.get(key) != value:
            errors.append(f"the removal task must set {key} to {value}")
    if removal.get("wait") is not True:
        errors.append("the removal task must set wait: true")
    timeout = removal.get("wait_timeout")
    if (
        not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or timeout != 300
    ):
        errors.append("the removal task must set wait_timeout: 300")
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

    def test_connectivity_namespace_removal_waits_for_deletion(self) -> None:
        play = load_playbook()
        chain = task_chain_with_ancestors(play, CONNECTIVITY_CLEANUP)
        self.assertIsNotNone(chain)
        self.assertIs(chain[0], play)
        for item in chain:
            self.assertNotIn("ignore_errors", item)
            self.assertNotIn("failed_when", item)
        self.assertEqual(connectivity_cleanup_errors(play), [])

    def test_connectivity_namespace_removal_without_wait_is_rejected(self) -> None:
        play = copy.deepcopy(load_playbook())
        task = task_by_name(play, CONNECTIVITY_CLEANUP)
        task["kubernetes.core.k8s"].pop("wait", None)
        errors = connectivity_cleanup_errors(play)
        self.assertIn("the removal task must set wait: true", errors)

    def test_connectivity_namespace_removal_that_hides_a_failure_is_rejected(
        self,
    ) -> None:
        def task_hides_failure(play: dict) -> None:
            task = task_by_name(play, CONNECTIVITY_CLEANUP)
            task["failed_when"] = False

        def enclosing_block_hides_failure(play: dict) -> None:
            chain = task_chain_with_ancestors(play, CONNECTIVITY_CLEANUP)
            self.assertIsNotNone(chain)
            self.assertGreater(len(chain), 2)
            chain[-2]["ignore_errors"] = True

        def play_hides_ignore_errors(play: dict) -> None:
            play["ignore_errors"] = True

        def play_hides_failed_when(play: dict) -> None:
            play["failed_when"] = False

        for mutate, expected in (
            (
                task_hides_failure,
                "the removal task must not set failed_when",
            ),
            (
                enclosing_block_hides_failure,
                "an enclosing block of the removal task must not set "
                "ignore_errors",
            ),
            (
                play_hides_ignore_errors,
                "the play of the removal task must not set ignore_errors",
            ),
            (
                play_hides_failed_when,
                "the play of the removal task must not set failed_when",
            ),
        ):
            with self.subTest(mutate=mutate.__name__):
                play = copy.deepcopy(load_playbook())
                mutate(play)
                self.assertIn(expected, connectivity_cleanup_errors(play))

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

    def test_playbook_serves_only_the_live_cluster(self) -> None:
        self.assertNotIn("trial", PLAYBOOK.read_text().lower())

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

    def test_site_playbook_passes_inputs_for_talos_only(self) -> None:
        imports = {
            item["when"]: item.get("vars")
            for item in yaml.safe_load(SITE.read_text())
            if item.get("ansible.builtin.import_playbook") == PLAYBOOK.name
        }
        self.assertEqual(
            imports,
            {
                "cluster_platform == 'k3s'": None,
                "cluster_platform == 'talos'": TALOS_INPUTS,
            },
        )

    def test_talos_inputs_render_cilium_values_pool_and_node_count(
        self,
    ) -> None:
        play = load_playbook()
        variables = talos_variables()
        resolved = play_variables(play, variables, TALOS_INPUTS)
        values = helm_values(play, variables, TALOS_INPUTS)

        self.assertEqual(values["ipam"]["mode"], "kubernetes")
        self.assertEqual(
            values["ipam"]["operator"]["clusterPoolIPv4PodCIDRList"],
            ["10.42.0.0/16"],
        )
        self.assertEqual(values["k8sServiceHost"], "192.168.0.10")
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
            [{"start": "192.168.0.240", "stop": "192.168.0.247"}],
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

        self.assertEqual(resolved["expected_nodes"], 3)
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

        hubble_task = task_by_name(
            play, "Confirm Hubble Relay has a ready peer for every Node"
        )
        hubble_until = jinja_environment().compile_expression(
            hubble_task["until"]
        )
        self.assertTrue(
            hubble_until(
                hubble_peers={"stdout": "true\ntrue\ntrue"}, **resolved
            )
        )
        self.assertFalse(
            hubble_until(hubble_peers={"stdout": "true\ntrue"}, **resolved)
        )

        datapath_task = task_by_name(play, DATAPATH_ASSERTION)
        self.assertIn(
            "cilium_config.resources[0].data['ipam'] == ipam_mode",
            datapath_task["ansible.builtin.assert"]["that"],
        )

    def test_wait_for_cilium_lb_ipam_crd_before_applying_pool(self) -> None:
        play = load_playbook()
        create_name = "Wait for the CiliumLoadBalancerIPPool CRD to exist"
        established_name = "Wait for the CiliumLoadBalancerIPPool CRD"
        pool_name = (
            "Restrict the LB-IPAM pool to the generated shared Gateway service"
        )
        create = task_by_name(play, create_name)
        create_cmd = create["ansible.builtin.command"]["cmd"]
        self.assertIn("--for=create", create_cmd)
        self.assertIn(
            "crd/ciliumloadbalancerippools.cilium.io", create_cmd
        )
        wait = task_by_name(play, established_name)
        established_cmd = wait["ansible.builtin.command"]["cmd"]
        self.assertIn("--for=condition=Established", established_cmd)
        self.assertIn(
            "crd/ciliumloadbalancerippools.cilium.io", established_cmd
        )
        task_names = [task.get("name") for task in play.get("tasks", [])]
        self.assertLess(task_names.index(create_name), task_names.index(established_name))
        self.assertLess(task_names.index(established_name), task_names.index(pool_name))

    def test_kubeconfig_server_matches_declared_api_endpoint_before_mutations(
        self,
    ) -> None:
        play = load_playbook()
        read_task = task_by_name(
            play, "Read the kubeconfig server for the target context"
        )
        live = play_variables(play, load_variables())
        argv = render(read_task["ansible.builtin.command"]["argv"], live)
        self.assertEqual(argv[0], "kubectl")
        self.assertIn("--kubeconfig", argv)
        self.assertIn(live["kubeconfig_path"], argv)
        self.assertEqual(argv[argv.index("config") : argv.index("view")], ["config"])
        self.assertIn("view", argv)
        self.assertIn("--minify", argv)
        self.assertIn("--context", argv)
        self.assertIn(live["kube_context"], argv)
        self.assertIn("jsonpath={.clusters[0].cluster.server}", argv)
        self.assertNotIn("--raw", argv)

        confirm = task_by_name(
            play, "Confirm the kubeconfig targets the declared API endpoint"
        )
        self.assertTrue(
            assertion_passes(
                confirm,
                **live,
                kubeconfig_cluster_server={
                    "rc": 0,
                    "stdout": "https://192.168.0.10:6443\n",
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                confirm,
                **live,
                kubeconfig_cluster_server={
                    "rc": 0,
                    "stdout": "https://192.168.0.17:6443\n",
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                confirm,
                **live,
                kubeconfig_cluster_server={"rc": 1, "stdout": ""},
            )
        )

        talos = play_variables(play, talos_variables(), TALOS_INPUTS)
        argv = render(read_task["ansible.builtin.command"]["argv"], talos)
        self.assertIn("alexandria-talos", argv)
        self.assertEqual(talos["kube_api_endpoint"], "192.168.0.10")

        task_names = [task.get("name") for task in play.get("tasks", [])]
        for mutation_name in (
            "Download the selected standard Gateway API CRDs",
            "Apply the selected standard Gateway API CRDs",
            "Register the Cilium Helm repository",
            "Install the pinned Cilium and Hubble release",
            "Restrict the LB-IPAM pool to the generated shared Gateway service",
        ):
            self.assertLess(
                task_names.index(
                    "Confirm the kubeconfig targets the declared API endpoint"
                ),
                task_names.index(mutation_name),
            )


if __name__ == "__main__":
    unittest.main()
