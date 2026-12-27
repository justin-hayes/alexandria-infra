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
TRIAL_CHECKS_BLOCK = "Verify trial cluster DNS, denied traffic, and a Gateway route"
TRIAL_REFUSAL_TASK = "Refuse trial checks with the live k3s-ansible context"
TRIAL_NAMESPACES = ("talos-trial-checks", "platform-gateway")
AGNHOST_IMAGE = (
    "registry.k8s.io/e2e-test-images/agnhost:2.53@"
    "sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85"
)

TRIAL_INPUTS = {
    "kubeconfig_path": "/test/.config/alexandria/talos-trial/kubeconfig",
    "kube_context": "admin@talos-trial",
    "kube_api_endpoint": "192.168.0.17",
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


def block_by_name(play: dict, name: str) -> dict:
    return next(
        task
        for task in play.get("tasks", [])
        if task.get("name") == name and "block" in task
    )


def kubernetes_definitions(tasks: list[dict]) -> list[dict]:
    definitions: list[dict] = []
    for task in all_tasks(tasks):
        module = task.get("kubernetes.core.k8s")
        if isinstance(module, dict) and isinstance(module.get("definition"), dict):
            definitions.append(module["definition"])
    return definitions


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
        self.assertEqual(values["k8sServiceHost"], "192.168.0.17")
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

    def test_trial_checks_are_off_by_default(self) -> None:
        play = load_playbook()
        self.assertIs(play.get("vars", {}).get("trial_checks_enabled"), False)
        resolved = play_variables(play, load_variables())
        self.assertFalse(resolved["trial_checks_enabled"])
        block = block_by_name(play, TRIAL_CHECKS_BLOCK)
        self.assertIn("trial_checks_enabled", str(block.get("when", "")))

    def test_trial_checks_refuse_live_k3s_ansible_context(self) -> None:
        play = load_playbook()
        refusal = task_by_name(play, TRIAL_REFUSAL_TASK)
        self.assertFalse(
            assertion_passes(
                refusal,
                trial_checks_enabled=True,
                kube_context="k3s-ansible",
            )
        )
        self.assertTrue(
            assertion_passes(
                refusal,
                trial_checks_enabled=True,
                kube_context="admin@talos-trial",
            )
        )
        self.assertTrue(
            assertion_passes(
                refusal,
                trial_checks_enabled=False,
                kube_context="k3s-ansible",
            )
        )
        task_names = [task.get("name") for task in play.get("tasks", [])]
        self.assertLess(
            task_names.index(TRIAL_REFUSAL_TASK),
            task_names.index("Wait for the K3s API server"),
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

    def test_trial_checks_always_remove_both_namespaces(self) -> None:
        play = load_playbook()
        block = block_by_name(play, TRIAL_CHECKS_BLOCK)
        created = {
            definition["metadata"]["name"]
            for definition in kubernetes_definitions(block.get("block") or [])
            if definition.get("kind") == "Namespace"
        }
        self.assertTrue(set(TRIAL_NAMESPACES).issubset(created))
        self.assertIn("always", block)
        removed = set()
        for task in block.get("always", []):
            module = task.get("kubernetes.core.k8s")
            if not isinstance(module, dict):
                continue
            if (
                module.get("state") == "absent"
                and module.get("api_version") == "v1"
                and module.get("kind") == "Namespace"
            ):
                removed.add(module.get("name"))
        self.assertEqual(removed, set(TRIAL_NAMESPACES))

    def test_trial_checks_use_pinned_restricted_pods_on_named_nodes(self) -> None:
        play = load_playbook()
        block = block_by_name(play, TRIAL_CHECKS_BLOCK)
        definitions = kubernetes_definitions(block.get("block") or [])
        namespaces = {
            definition["metadata"]["name"]: definition
            for definition in definitions
            if definition.get("kind") == "Namespace"
        }
        self.assertEqual(
            namespaces["talos-trial-checks"]["metadata"]
            .get("labels", {})
            .get("pod-security.kubernetes.io/enforce"),
            "restricted",
        )
        pods = [definition for definition in definitions if definition.get("kind") == "Pod"]
        self.assertGreaterEqual(len(pods), 4)
        nodes = set()
        for pod in pods:
            self.assertEqual(pod["metadata"].get("namespace"), "talos-trial-checks")
            node = pod["spec"].get("nodeSelector", {}).get("kubernetes.io/hostname")
            self.assertIn(node, {"trial01", "trial02"})
            nodes.add(node)
            for container in pod["spec"].get("containers", []):
                self.assertEqual(container.get("image"), AGNHOST_IMAGE)
                security = container.get("securityContext", {})
                self.assertIs(security.get("runAsNonRoot"), True)
                self.assertIs(security.get("allowPrivilegeEscalation"), False)
                self.assertIn(
                    "ALL",
                    security.get("capabilities", {}).get("drop", []),
                )
                self.assertEqual(
                    security.get("seccompProfile", {}).get("type"),
                    "RuntimeDefault",
                )
                run_as_user = security.get("runAsUser")
                self.assertTrue(
                    isinstance(run_as_user, int) and run_as_user > 0,
                    f"{pod['metadata']['name']} must run as a non-root user",
                )
        self.assertEqual(nodes, {"trial01", "trial02"})

    def test_trial_dns_check_has_answered_and_refused_cases(self) -> None:
        play = load_playbook()
        answered = task_by_name(
            play, "Confirm the trial DNS answers from the server Pod on trial02"
        )
        self.assertTrue(
            assertion_passes(
                answered,
                trial_dns_answer={"rc": 0, "stdout": "trial-server\n"},
            )
        )
        self.assertFalse(
            assertion_passes(
                answered,
                trial_dns_answer={"rc": 1, "stdout": ""},
            )
        )
        self.assertFalse(
            assertion_passes(
                answered,
                trial_dns_answer={"rc": 0, "stdout": "trial-route-server\n"},
            )
        )
        refused = task_by_name(
            play, "Confirm the trial DNS refuses an unknown Service name"
        )
        self.assertTrue(
            assertion_passes(
                refused,
                trial_dns_missing={"rc": 1, "stderr": "DNS: no such host\n"},
            )
        )
        self.assertFalse(
            assertion_passes(
                refused,
                trial_dns_missing={"rc": 0, "stderr": ""},
            )
        )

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

        trial = play_variables(play, load_variables(), TRIAL_INPUTS)
        self.assertTrue(
            assertion_passes(
                confirm,
                **trial,
                kubeconfig_cluster_server={
                    "rc": 0,
                    "stdout": "https://192.168.0.17:6443\n",
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                confirm,
                **trial,
                kubeconfig_cluster_server={
                    "rc": 0,
                    "stdout": "https://192.168.0.10:6443\n",
                },
            )
        )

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

    def test_trial_bootstrap_inputs_are_fixed(self) -> None:
        play = load_playbook()
        task = task_by_name(play, "Require the fixed trial bootstrap inputs")
        self.assertIn("trial_checks_enabled", str(task.get("when", "")))
        variables = play_variables(play, load_variables(), TRIAL_INPUTS)
        self.assertTrue(assertion_passes(task, **variables))
        for key, value in (
            ("kube_context", "k3s-ansible"),
            ("expected_nodes", 3),
            ("ipam_mode", "cluster-pool"),
            ("lb_ipam_pool_start", "192.168.0.240"),
            ("lb_ipam_pool_stop", "192.168.0.247"),
        ):
            with self.subTest(key=key):
                self.assertFalse(
                    assertion_passes(task, **{**variables, key: value})
                )

    def test_trial_denied_traffic_sequence_has_refused_cases(self) -> None:
        play = load_playbook()
        block = block_by_name(play, TRIAL_CHECKS_BLOCK)
        policies = {
            definition["metadata"]["name"]: definition
            for definition in kubernetes_definitions(block.get("block") or [])
            if definition.get("kind") == "CiliumNetworkPolicy"
        }
        default_deny = policies["trial-server-default-deny"]
        self.assertEqual(
            default_deny["spec"]["endpointSelector"]["matchLabels"],
            {"app": "trial-server"},
        )
        self.assertEqual(default_deny["spec"]["ingress"], [{}])
        allow = policies["trial-server-allow-client-a"]
        self.assertEqual(
            allow["spec"]["ingress"][0]["fromEndpoints"][0]["matchLabels"],
            {"app": "trial-client-a"},
        )

        initial = task_by_name(play, "Confirm the trial server answers before denial")
        self.assertTrue(
            assertion_passes(
                initial, trial_policy_initial={"rc": 0, "stdout": "trial-server\n"}
            )
        )
        self.assertFalse(
            assertion_passes(initial, trial_policy_initial={"rc": 1, "stdout": ""})
        )
        initial_other = task_by_name(
            play, "Confirm the second trial client is answered before denial"
        )
        self.assertTrue(
            assertion_passes(
                initial_other,
                trial_policy_initial_other={"rc": 0, "stdout": "trial-server\n"},
            )
        )
        self.assertFalse(
            assertion_passes(
                initial_other,
                trial_policy_initial_other={"rc": 1, "stdout": ""},
            )
        )
        block_names = [
            task.get("name")
            for task in block.get("block") or []
            if task.get("name")
        ]
        default_deny_index = block_names.index(
            "Apply a default-deny ingress CiliumNetworkPolicy to the trial server"
        )
        for baseline_name in (
            "Confirm the trial server answers before denial",
            "Confirm the second trial client is answered before denial",
        ):
            self.assertLess(block_names.index(baseline_name), default_deny_index)

        denied = task_by_name(
            play, "Confirm the default-deny policy refuses the first trial client"
        )
        self.assertTrue(
            assertion_passes(
                denied,
                trial_policy_denied={"rc": 7, "stdout": "curl_exit=7\n"},
            )
        )
        self.assertTrue(
            assertion_passes(
                denied,
                trial_policy_denied={"rc": 28, "stdout": "curl_exit=28\n"},
            )
        )
        for refused in (
            {"rc": 0, "stdout": "trial-server\n"},
            {"rc": 1},
            {"rc": 1, "stdout": ""},
            {"rc": 1, "stdout": "", "stderr": "Error from server: pod not found"},
            {"rc": 6, "stdout": "curl_exit=6\n"},
            {"rc": 22, "stdout": "curl_exit=22\n"},
            {"rc": 7, "stdout": "trial-server\ncurl_exit=7\n"},
        ):
            with self.subTest(denied=refused):
                self.assertFalse(
                    assertion_passes(denied, trial_policy_denied=refused)
                )
        allowed = task_by_name(
            play, "Confirm the allow policy admits the first trial client"
        )
        self.assertTrue(
            assertion_passes(
                allowed, trial_policy_allowed={"rc": 0, "stdout": "trial-server\n"}
            )
        )
        self.assertFalse(
            assertion_passes(allowed, trial_policy_allowed={"rc": 1, "stdout": ""})
        )
        other_denied = task_by_name(
            play,
            "Confirm the allow policy still refuses the second trial client",
        )
        self.assertTrue(
            assertion_passes(
                other_denied,
                trial_policy_other_denied={"rc": 7, "stdout": "curl_exit=7\n"},
            )
        )
        self.assertTrue(
            assertion_passes(
                other_denied,
                trial_policy_other_denied={"rc": 28, "stdout": "curl_exit=28\n"},
            )
        )
        for refused in (
            {"rc": 0, "stdout": "trial-server\n"},
            {"rc": 1},
            {"rc": 1, "stdout": "", "stderr": "Error from server: pod not found"},
            {"rc": 6, "stdout": "curl_exit=6\n"},
            {"rc": 22, "stdout": "curl_exit=22\n"},
            {"rc": 7, "stdout": "trial-server\ncurl_exit=7\n"},
        ):
            with self.subTest(other_denied=refused):
                self.assertFalse(
                    assertion_passes(other_denied, trial_policy_other_denied=refused)
                )

    def test_trial_route_uses_shared_gateway_and_refuses_unknown_host(self) -> None:
        play = load_playbook()
        block = block_by_name(play, TRIAL_CHECKS_BLOCK)
        definitions = kubernetes_definitions(block.get("block") or [])
        gateway = next(
            definition for definition in definitions if definition.get("kind") == "Gateway"
        )
        self.assertEqual(
            gateway["metadata"], {"name": "shared", "namespace": "platform-gateway"}
        )
        self.assertEqual(gateway["spec"]["gatewayClassName"], "cilium")
        listeners = gateway["spec"]["listeners"]
        self.assertEqual(len(listeners), 1)
        self.assertEqual(listeners[0]["protocol"], "HTTP")
        self.assertEqual(listeners[0]["port"], 80)
        route = next(
            definition
            for definition in definitions
            if definition.get("kind") == "HTTPRoute"
        )
        self.assertIn("trial.test", route["spec"]["hostnames"])
        self.assertEqual(
            route["spec"]["parentRefs"][0],
            {"name": "shared", "namespace": "platform-gateway"},
        )

        address_assert = task_by_name(
            play,
            "Confirm the temporary shared Gateway receives the trial pool address",
        )
        self.assertTrue(
            assertion_passes(
                address_assert,
                trial_gateway={
                    "resources": [
                        {"status": {"addresses": [{"value": "192.168.0.248"}]}}
                    ]
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                address_assert,
                trial_gateway={
                    "resources": [
                        {"status": {"addresses": [{"value": "192.168.0.247"}]}}
                    ]
                },
            )
        )
        gateway_service = (
            "cilium-gateway-shared.platform-gateway.svc.cluster.local"
        )
        for suffix in ("trial01", "trial02"):
            for prefix in (
                "Probe trial.test through the trial route from the client Pod on",
                "Probe other.test through the trial route from the client Pod on",
            ):
                probe = task_by_name(play, f"{prefix} {suffix}")
                self.assertIn(gateway_service, probe["ansible.builtin.command"]["cmd"])
        for suffix, register_name in (
            ("trial01", "trial_route_answer_trial01"),
            ("trial02", "trial_route_answer_trial02"),
        ):
            answered = task_by_name(
                play, f"Confirm trial.test answers from the client Pod on {suffix}"
            )
            self.assertTrue(
                assertion_passes(
                    answered,
                    **{
                        register_name: {
                            "rc": 0,
                            "stdout": "trial-route-server\n",
                        }
                    },
                )
            )
            self.assertFalse(
                assertion_passes(
                    answered, **{register_name: {"rc": 1, "stdout": ""}}
                )
            )
        for suffix, register_name in (
            ("trial01", "trial_route_unknown_trial01"),
            ("trial02", "trial_route_unknown_trial02"),
        ):
            refused = task_by_name(
                play,
                f"Confirm other.test returns 404 from the client Pod on {suffix}",
            )
            self.assertTrue(
                assertion_passes(
                    refused, **{register_name: {"rc": 0, "stdout": "404\n"}}
                )
            )
            self.assertFalse(
                assertion_passes(
                    refused, **{register_name: {"rc": 0, "stdout": "200\n"}}
                )
            )


if __name__ == "__main__":
    unittest.main()
