from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jinja2
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import keep_ansible_collections  # noqa: E402


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/talos-trial.yml"
VAULT_VAR = "vault_talos_trial_secrets"
TRIAL_SENTINEL = "unit-test-talos-trial-value"
LIVE_ADDRESSES = ("192.168.0.10", "192.168.0.11", "192.168.0.12")
FORBIDDEN_PLAYBOOK_TEXT = (
    *LIVE_ADDRESSES,
    "k3s-ansible",
    "bootstrap-credentials",
    "bootstrap-argocd",
    "tailnet",
    "bitwarden",
    "/.kube/config",
    "~/.kube/config",
)
EXPECTED_EXTRA_CILIUM_VALUES = {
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
}
EXPECTED_CILIUM_TEST_LABELS = {
    "pod-security.kubernetes.io/enforce": "privileged",
}

TALOSCTL_STUB = """#!/usr/bin/env python3
import hashlib
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
state_dir = Path(os.environ["TALOSCTL_STUB_STATE"])
state_dir.mkdir(parents=True, exist_ok=True)
state_path = state_dir / "state.json"
log_path = state_dir / "calls.jsonl"


def load_state():
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.setdefault("etcd_members_failed", 0)
        return state
    return {
        "configured": [],
        "applied": {},
        "bootstrapped": False,
        "failed_once": [],
        "etcd_members_failed": 0,
    }


def save_state(state):
    state_path.write_text(json.dumps(state), encoding="utf-8")


def log(entry):
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\\n")


def option(name):
    if name in args:
        index = args.index(name)
        if index + 1 < len(args):
            return args[index + 1]
    return None


def fail(entry, code=1):
    entry["returncode"] = code
    log(entry)
    sys.stderr.write("stub talosctl failed\\n")
    raise SystemExit(code)


state = load_state()
unreachable = os.environ.get("TALOSCTL_STUB_UNREACHABLE_NODE", "")
entry = {"argv": args}

if "--client" in args:
    entry["returncode"] = 0
    log(entry)
    print("Client:\\n  Tag: v1.15.0")
    raise SystemExit(0)

if "gen" in args and "config" in args:
    output = option("--output")
    secrets_path = option("--with-secrets")
    if not output or not secrets_path or not Path(secrets_path).is_file():
        fail(entry)
    data = Path(secrets_path).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    entry["secrets_sha256"] = digest
    if not data.strip():
        fail(entry)
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "controlplane.yaml").write_text(
        f"machine:\\n  type: controlplane\\n  secrets-sha256: {digest}\\n",
        encoding="utf-8",
    )
    (directory / "worker.yaml").write_text(
        f"machine:\\n  type: worker\\n  secrets-sha256: {digest}\\n",
        encoding="utf-8",
    )
    (directory / "talosconfig").write_text(
        "context: talos-trial\\n"
        "contexts:\\n"
        "  talos-trial:\\n"
        "    endpoints: []\\n"
        "    ca: c3R1Yi1jYQ==\\n",
        encoding="utf-8",
    )
    entry["returncode"] = 0
    log(entry)
    raise SystemExit(0)

if "config" in args and "endpoint" in args:
    talosconfig = option("--talosconfig")
    if not talosconfig or not Path(talosconfig).is_file():
        fail(entry)
    index = args.index("endpoint")
    if index + 1 >= len(args):
        fail(entry)
    endpoint = args[index + 1]
    path = Path(talosconfig)
    text = path.read_text(encoding="utf-8")
    text = text.replace(
        "    endpoints: []\\n",
        f"    endpoints:\\n      - {endpoint}\\n",
    )
    path.write_text(text, encoding="utf-8")
    entry["returncode"] = 0
    log(entry)
    raise SystemExit(0)

node = option("--nodes") or ""
if not node:
    fail(entry)

if unreachable and node == unreachable:
    fail(entry)

if "version" in args:
    if node not in state["configured"]:
        fail(entry)
    entry["returncode"] = 0
    log(entry)
    print("Server:\\n  Tag: v1.15.0")
    raise SystemExit(0)

if "apply-config" in args:
    config_path = option("--file")
    insecure = "--insecure" in args
    fail_apply_once = os.environ.get("TALOSCTL_STUB_FAIL_APPLY_ONCE_NODE", "")
    if (
        insecure
        and node == fail_apply_once
        and node not in state.setdefault("failed_once", [])
    ):
        state["failed_once"].append(node)
        save_state(state)
        fail(entry)
    if not insecure and node not in state["configured"]:
        fail(entry)
    if not config_path or not Path(config_path).is_file():
        fail(entry)
    content = Path(config_path).read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    previous = state["applied"].get(node)
    state["applied"][node] = digest
    if node not in state["configured"]:
        state["configured"].append(node)
    save_state(state)
    entry.update(
        {
            "returncode": 0,
            "config_sha256": digest,
            "insecure": insecure,
            "config_changed": previous != digest,
        }
    )
    log(entry)
    print("Applied configuration" if previous != digest else "No changes to apply")
    raise SystemExit(0)

if "etcd" in args and "members" in args:
    fail_setting = os.environ.get("TALOSCTL_STUB_FAIL_ETCD_MEMBERS", "")
    always_fail = fail_setting == "always"
    fail_times = int(fail_setting) if fail_setting.isdigit() else 0
    if always_fail or state.get("etcd_members_failed", 0) < fail_times:
        state["etcd_members_failed"] = state.get("etcd_members_failed", 0) + 1
        save_state(state)
        fail(entry)
    entry["returncode"] = 0
    log(entry)
    if state["bootstrapped"]:
        print("192.168.0.17")
    raise SystemExit(0)

if "bootstrap" in args:
    if (
        os.environ.get("TALOSCTL_STUB_FAIL_BOOTSTRAP_ONCE") == "1"
        and not state.get("bootstrap_failed_once")
    ):
        state["bootstrap_failed_once"] = True
        save_state(state)
        fail(entry)
    state["bootstrapped"] = True
    save_state(state)
    entry["returncode"] = 0
    log(entry)
    print("bootstrapped")
    raise SystemExit(0)

if "kubeconfig" in args:
    if "--merge=false" not in args or "--force" not in args:
        fail(entry)
    if option("--force-context-name") != "admin@talos-trial":
        fail(entry)
    index = args.index("kubeconfig")
    target = args[index + 1]
    if target == os.path.expanduser("~/.kube/config") or target.endswith(
        "/.kube/config"
    ):
        fail(entry)
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "apiVersion: v1\\n"
        "kind: Config\\n"
        "current-context: admin@talos-trial\\n"
        "contexts:\\n"
        "- name: admin@talos-trial\\n"
        "  context:\\n"
        "    cluster: talos-trial\\n"
        "    user: admin@talos-trial\\n"
        "clusters:\\n"
        "- name: talos-trial\\n"
        "  cluster:\\n"
        "    server: https://192.168.0.17:6443\\n"
        "users:\\n"
        "- name: admin@talos-trial\\n"
        "  user:\\n"
        "    token: stub\\n",
        encoding="utf-8",
    )
    entry.update({"returncode": 0, "kubeconfig_path": target})
    log(entry)
    raise SystemExit(0)

fail(entry)
"""

NETWORK_STUB = """---
- name: Record the trial network playbook inputs
  hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: Record the network playbook inputs
      ansible.builtin.copy:
        dest: "{{ lookup('env', 'TALOS_TRIAL_TEST_NETWORK_RECORD') }}"
        content: >-
          {{ {
            'kubeconfig_path': kubeconfig_path,
            'kube_context': kube_context,
            'kube_api_endpoint': kube_api_endpoint,
            'expected_nodes': expected_nodes,
            'ipam_mode': ipam_mode,
            'lb_ipam_pool_start': lb_ipam_pool_start,
            'lb_ipam_pool_stop': lb_ipam_pool_stop,
            'extra_cilium_values': extra_cilium_values,
            'cilium_test_namespace_labels': cilium_test_namespace_labels
          } | to_json }}
"""


def find_ansible_playbook() -> str:
    found = shutil.which("ansible-playbook")
    if found:
        return found
    sibling = Path(sys.executable).with_name("ansible-playbook")
    if sibling.is_file():
        return str(sibling)
    raise AssertionError("ansible-playbook is required to run Talos trial tests")


def jinja_environment() -> jinja2.Environment:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.globals["lookup"] = lambda *args, **kwargs: "/test-home"
    return environment


def render(value, variables: dict):
    environment = jinja_environment()
    if isinstance(value, str):
        stripped = value.strip()
        if (
            stripped.startswith("{{")
            and stripped.endswith("}}")
            and stripped.count("{{") == 1
        ):
            return environment.compile_expression(stripped[2:-2].strip())(**variables)
        return environment.from_string(value).render(**variables)
    if isinstance(value, list):
        return [render(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: render(item, variables) for key, item in value.items()}
    return value


def resolve_play_variables(play: dict) -> dict:
    variables: dict = {}
    for key, value in play.get("vars", {}).items():
        variables[key] = render(value, variables)
    return variables


def assertion_conditions(task: dict) -> list[str]:
    that = task.get("ansible.builtin.assert", {}).get("that", [])
    if isinstance(that, str):
        return [that]
    return [str(condition) for condition in that]


def assertion_passes(task: dict, **variables) -> bool:
    environment = jinja_environment()
    return all(
        bool(environment.compile_expression(condition)(**variables))
        for condition in assertion_conditions(task)
    )


def pre_task_by_name(play: dict, name: str) -> dict:
    for task in play.get("pre_tasks") or []:
        if task.get("name") == name:
            return task
    raise AssertionError(f"missing pre_task: {name}")


def iter_tasks(play: dict):
    for section in ("pre_tasks", "tasks", "post_tasks"):
        for task in play.get(section, []) or []:
            if "block" in task:
                yield from iter_tasks({"tasks": task["block"]})
                yield from iter_tasks({"tasks": task.get("always") or []})
                yield from iter_tasks({"tasks": task.get("rescue") or []})
            else:
                yield task


def command_argv(entry: dict) -> list[str]:
    return [str(item) for item in entry["argv"]]


def command_kind(argv: list[str]) -> str:
    if "--client" in argv:
        return "version-client"
    if "gen" in argv and "config" in argv:
        return "gen-config"
    if "apply-config" in argv:
        return "apply-config"
    if "etcd" in argv and "members" in argv:
        return "etcd-members"
    if "bootstrap" in argv:
        return "bootstrap"
    if "kubeconfig" in argv:
        return "kubeconfig"
    if "version" in argv:
        return "version"
    return "other"


def option_value(argv: list[str], name: str) -> str:
    index = argv.index(name)
    return argv[index + 1]


def node_value(argv: list[str]) -> str:
    return option_value(argv, "--nodes")


class TalosTrialPlaybookTests(unittest.TestCase):
    """The trial starts from empty VMs and never touches the live cluster."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.home = self.work / "home"
        self.home.mkdir()
        self.state = self.work / "state"
        self.state.mkdir()
        self.bin = self.work / "bin"
        self.bin.mkdir()
        self.repo = self.work / "repo"
        playbooks = self.repo / "ansible/playbooks"
        playbooks.mkdir(parents=True)
        shutil.copyfile(PLAYBOOK, playbooks / "talos-trial.yml")
        (playbooks / "bootstrap-network.yml").write_text(
            NETWORK_STUB, encoding="utf-8"
        )
        (self.repo / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
        (self.repo / "ansible/files").symlink_to(
            ROOT / "ansible/files", target_is_directory=True
        )
        stub = self.bin / "talosctl"
        stub.write_text(TALOSCTL_STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.network_record = self.work / "network-record.json"
        self.config_dir = self.home / ".config/alexandria/talos-trial"

    def run_playbook(
        self,
        *,
        sentinel: bool = True,
        extra: dict[str, str] | None = None,
        raw_extra: list[str] | None = None,
        unreachable: str | None = None,
        fail_apply_once: str | None = None,
        apply_retries: int = 0,
        fail_bootstrap_once: bool = False,
        bootstrap_retries: int = 0,
        fail_etcd_members: str | None = None,
        etcd_members_retries: int = 0,
    ) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        for name in (
            "ANSIBLE_VAULT_PASSWORD_FILE",
            "ANSIBLE_CONFIG",
            "ANSIBLE_INVENTORY",
        ):
            environment.pop(name, None)
        keep_ansible_collections(environment)
        environment.update(
            {
                "HOME": str(self.home),
                "PATH": f"{self.bin}{os.pathsep}{environment.get('PATH', '')}",
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_RETRY_FILES_ENABLED": "0",
                "ANSIBLE_LOCAL_TEMP": str(self.work / "ansible-local"),
                "ANSIBLE_REMOTE_TEMP": str(self.work / "ansible-remote"),
                "TALOSCTL_STUB_STATE": str(self.state),
                "TALOS_TRIAL_TEST_NETWORK_RECORD": str(self.network_record),
            }
        )
        if unreachable:
            environment["TALOSCTL_STUB_UNREACHABLE_NODE"] = unreachable
        if fail_apply_once:
            environment["TALOSCTL_STUB_FAIL_APPLY_ONCE_NODE"] = fail_apply_once
        if fail_bootstrap_once:
            environment["TALOSCTL_STUB_FAIL_BOOTSTRAP_ONCE"] = "1"
        if fail_etcd_members:
            environment["TALOSCTL_STUB_FAIL_ETCD_MEMBERS"] = fail_etcd_members
        command = [
            find_ansible_playbook(),
            "-i",
            "localhost,",
            "-c",
            "local",
        ]
        if sentinel:
            command.extend(["-e", f"{VAULT_VAR}={TRIAL_SENTINEL}"])
        command.extend(
            [
                "-e",
                f"talos_maintenance_apply_retries={apply_retries}",
                "-e",
                "talos_maintenance_apply_delay=0",
                "-e",
                f"talos_bootstrap_retries={bootstrap_retries}",
                "-e",
                "talos_bootstrap_delay=0",
                "-e",
                f"talos_etcd_members_retries={etcd_members_retries}",
                "-e",
                "talos_etcd_members_delay=0",
            ]
        )
        for key, value in (extra or {}).items():
            command.extend(["-e", f"{key}={value}"])
        for value in raw_extra or []:
            command.extend(["-e", value])
        command.append("ansible/playbooks/talos-trial.yml")
        return subprocess.run(
            command,
            cwd=self.repo,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )

    def calls(self) -> list[dict]:
        path = self.state / "calls.jsonl"
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def assert_no_sentinel(self, result: subprocess.CompletedProcess[str]) -> None:
        output = result.stdout + result.stderr
        self.assertNotIn(TRIAL_SENTINEL, output)

    def test_playbook_imports_only_startup_inputs_and_handles_secrets_safely(
        self,
    ) -> None:
        text = PLAYBOOK.read_text(encoding="utf-8")
        lowered = text.lower()
        for forbidden in FORBIDDEN_PLAYBOOK_TEXT:
            self.assertNotIn(forbidden.lower(), lowered, forbidden)

        document = yaml.safe_load(text)
        self.assertIsInstance(document, list)
        plays = [item for item in document if isinstance(item, dict)]
        play = plays[0]
        self.assertEqual(play.get("hosts"), "localhost")
        self.assertEqual(play.get("connection"), "local")
        self.assertIs(play.get("gather_facts"), False)
        variables = play.get("vars", {})
        self.assertIn(".config/alexandria/talos-trial", variables["talos_config_dir"])
        self.assertEqual(variables.get("kube_context"), "admin@talos-trial")
        self.assertEqual(variables.get("kube_api_endpoint"), "192.168.0.17")

        imports = []
        for item in plays:
            for key in ("ansible.builtin.import_playbook", "import_playbook"):
                if key in item:
                    imports.append((str(item[key]), item.get("vars", {})))
        self.assertEqual([name for name, _ in imports], ["bootstrap-network.yml"])
        network_vars = imports[0][1]
        self.assertEqual(network_vars.get("kube_context"), "admin@talos-trial")
        self.assertEqual(network_vars.get("kube_api_endpoint"), "192.168.0.17")
        self.assertEqual(network_vars.get("expected_nodes"), 2)
        self.assertEqual(network_vars.get("ipam_mode"), "kubernetes")
        self.assertEqual(
            network_vars.get("lb_ipam_pool_start"), "192.168.0.248"
        )
        self.assertEqual(network_vars.get("lb_ipam_pool_stop"), "192.168.0.248")
        self.assertEqual(
            network_vars.get("extra_cilium_values"), EXPECTED_EXTRA_CILIUM_VALUES
        )
        self.assertEqual(
            network_vars.get("cilium_test_namespace_labels"),
            EXPECTED_CILIUM_TEST_LABELS,
        )
        self.assertEqual(
            set(network_vars),
            {
                "kubeconfig_path",
                "kube_context",
                "kube_api_endpoint",
                "expected_nodes",
                "ipam_mode",
                "lb_ipam_pool_start",
                "lb_ipam_pool_stop",
                "extra_cilium_values",
                "cilium_test_namespace_labels",
            },
        )
        self.assertIn(
            ".config/alexandria/talos-trial/kubeconfig",
            network_vars.get("kubeconfig_path", ""),
        )

        tasks = list(iter_tasks(play))
        etcd_task = next(
            task
            for task in tasks
            if task.get("name") == "Read the trial etcd members"
        )
        self.assertEqual(
            etcd_task["ansible.builtin.command"]["argv"][:3],
            ["timeout", "15", "talosctl"],
        )
        generation_tasks = [
            task
            for task in tasks
            if "scripts/talos_config.py" in yaml.safe_dump(task, sort_keys=True)
        ]
        self.assertEqual(len(generation_tasks), 1)
        generation = generation_tasks[0]
        self.assertIs(generation.get("no_log"), True)
        command = generation["ansible.builtin.command"]
        self.assertIn("--output", command["argv"])
        self.assertEqual(command["stdin"], "{{ vault_talos_trial_secrets }}")
        for task in tasks:
            serialized = yaml.safe_dump(task, sort_keys=True)
            if VAULT_VAR in serialized:
                self.assertIs(
                    task.get("no_log"),
                    True,
                    f"task touching {VAULT_VAR} must set no_log:\n{serialized}",
                )

    def test_first_run_builds_trial_and_imports_network_with_trial_inputs(
        self,
    ) -> None:
        result = self.run_playbook()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assert_no_sentinel(result)

        self.assertEqual(
            stat.S_IMODE(self.config_dir.stat().st_mode), 0o700
        )
        for name in ("trial01.yaml", "trial02.yaml", "talosconfig", "kubeconfig"):
            path = self.config_dir / name
            self.assertTrue(path.is_file(), name)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, name)
        kubeconfig = (self.config_dir / "kubeconfig").read_text(encoding="utf-8")
        self.assertIn("current-context: admin@talos-trial", kubeconfig)
        self.assertIn("192.168.0.17", kubeconfig)
        self.assertFalse((self.home / ".kube/config").exists())

        calls = self.calls()
        serialized_calls = json.dumps(calls)
        for forbidden in (*LIVE_ADDRESSES, "k3s-ansible", "/.kube/config"):
            self.assertNotIn(forbidden, serialized_calls)

        gen_calls = [call for call in calls if command_kind(call["argv"]) == "gen-config"]
        self.assertEqual(len(gen_calls), 1)
        self.assertEqual(
            gen_calls[0].get("secrets_sha256"),
            hashlib.sha256(TRIAL_SENTINEL.encode()).hexdigest(),
        )
        self.assertTrue(all(
            TRIAL_SENTINEL not in " ".join(command_argv(call)) for call in calls
        ))

        version_calls = [
            call for call in calls if command_kind(call["argv"]) == "version"
        ]
        self.assertEqual(
            {node_value(command_argv(call)) for call in version_calls},
            {"192.168.0.17", "192.168.0.18"},
        )
        self.assertTrue(all(call["returncode"] != 0 for call in version_calls))

        apply_calls = [
            call for call in calls if command_kind(call["argv"]) == "apply-config"
        ]
        self.assertEqual(len(apply_calls), 2)
        self.assertEqual(
            {node_value(command_argv(call)) for call in apply_calls},
            {"192.168.0.17", "192.168.0.18"},
        )
        for call in apply_calls:
            argv = command_argv(call)
            self.assertIn("--insecure", argv)
            self.assertTrue(call["insecure"])
            self.assertTrue(call["config_changed"])
            self.assertTrue(option_value(argv, "--file").endswith(".yaml"))

        etcd_calls = [
            call for call in calls if command_kind(call["argv"]) == "etcd-members"
        ]
        bootstrap_calls = [
            call for call in calls if command_kind(call["argv"]) == "bootstrap"
        ]
        self.assertEqual(len(etcd_calls), 1)
        self.assertEqual(etcd_calls[0]["returncode"], 0)
        self.assertEqual(len(bootstrap_calls), 1)
        self.assertEqual(node_value(command_argv(etcd_calls[0])), "192.168.0.17")
        self.assertEqual(node_value(command_argv(bootstrap_calls[0])), "192.168.0.17")
        self.assertLess(calls.index(etcd_calls[0]), calls.index(bootstrap_calls[0]))

        kubeconfig_calls = [
            call for call in calls if command_kind(call["argv"]) == "kubeconfig"
        ]
        self.assertEqual(len(kubeconfig_calls), 1)
        argv = command_argv(kubeconfig_calls[0])
        self.assertEqual(node_value(argv), "192.168.0.17")
        self.assertIn("--merge=false", argv)
        self.assertIn("--force", argv)
        self.assertEqual(option_value(argv, "--force-context-name"), "admin@talos-trial")
        temp_kubeconfig = option_value(argv, "kubeconfig")
        self.assertNotEqual(temp_kubeconfig, str(self.config_dir / "kubeconfig"))
        self.assertNotIn(str(self.repo), temp_kubeconfig)
        self.assertFalse(Path(temp_kubeconfig).exists())

        network = json.loads(self.network_record.read_text(encoding="utf-8"))
        self.assertEqual(
            network,
            {
                "kubeconfig_path": str(self.config_dir / "kubeconfig"),
                "kube_context": "admin@talos-trial",
                "kube_api_endpoint": "192.168.0.17",
                "expected_nodes": 2,
                "ipam_mode": "kubernetes",
                "lb_ipam_pool_start": "192.168.0.248",
                "lb_ipam_pool_stop": "192.168.0.248",
                "extra_cilium_values": EXPECTED_EXTRA_CILIUM_VALUES,
                "cilium_test_namespace_labels": EXPECTED_CILIUM_TEST_LABELS,
            },
        )

    def test_first_run_retries_insecure_apply_until_maintenance_api_answers(
        self,
    ) -> None:
        result = self.run_playbook(
            fail_apply_once="192.168.0.18",
            apply_retries=3,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_no_sentinel(result)
        node_applies = [
            call
            for call in self.calls()
            if command_kind(call["argv"]) == "apply-config"
            and node_value(command_argv(call)) == "192.168.0.18"
        ]
        self.assertEqual([call["returncode"] for call in node_applies], [1, 0])
        self.assertTrue(node_applies[-1]["config_changed"])

    def test_first_run_retries_bootstrap_until_etcd_is_available(self) -> None:
        result = self.run_playbook(
            fail_bootstrap_once=True,
            bootstrap_retries=2,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_no_sentinel(result)
        bootstrap_calls = [
            call for call in self.calls() if command_kind(call["argv"]) == "bootstrap"
        ]
        self.assertEqual([call["returncode"] for call in bootstrap_calls], [1, 0])

    def test_second_run_changes_nothing_and_does_not_bootstrap_again(self) -> None:
        first = self.run_playbook()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assert_no_sentinel(first)
        first_calls = self.calls()
        first_applied = {
            node_value(command_argv(call)): call["config_sha256"]
            for call in first_calls
            if command_kind(call["argv"]) == "apply-config"
        }
        before = {
            name: (
                (self.config_dir / name).read_bytes(),
                (self.config_dir / name).stat().st_mtime_ns,
            )
            for name in (
                "trial01.yaml",
                "trial02.yaml",
                "talosconfig",
                "kubeconfig",
            )
        }
        call_count = len(first_calls)

        second = self.run_playbook()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assert_no_sentinel(second)
        for name, (content, modified) in before.items():
            path = self.config_dir / name
            self.assertEqual(path.read_bytes(), content, name)
            self.assertEqual(path.stat().st_mtime_ns, modified, name)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, name)

        second_calls = self.calls()[call_count:]
        apply_calls = [
            call for call in second_calls if command_kind(call["argv"]) == "apply-config"
        ]
        self.assertEqual(len(apply_calls), 2)
        self.assertEqual(
            {node_value(command_argv(call)) for call in apply_calls},
            {"192.168.0.17", "192.168.0.18"},
        )
        for call in apply_calls:
            self.assertNotIn("--insecure", command_argv(call))
            self.assertFalse(call["insecure"])
            self.assertFalse(call["config_changed"])
            node = node_value(command_argv(call))
            self.assertEqual(call["config_sha256"], first_applied[node])
        self.assertEqual(
            [call for call in second_calls if command_kind(call["argv"]) == "bootstrap"],
            [],
        )
        etcd_calls = [
            call for call in second_calls if command_kind(call["argv"]) == "etcd-members"
        ]
        self.assertEqual(len(etcd_calls), 1)
        self.assertEqual(etcd_calls[0]["returncode"], 0)
        kubeconfig_calls = [
            call for call in second_calls if command_kind(call["argv"]) == "kubeconfig"
        ]
        self.assertEqual(len(kubeconfig_calls), 1)
        self.assertNotEqual(
            option_value(command_argv(kubeconfig_calls[0]), "kubeconfig"),
            str(self.config_dir / "kubeconfig"),
        )
        network = json.loads(self.network_record.read_text(encoding="utf-8"))
        self.assertEqual(network["kube_context"], "admin@talos-trial")
        self.assertEqual(network["kube_api_endpoint"], "192.168.0.17")
        self.assertFalse((self.home / ".kube/config").exists())

    def test_kubeconfig_is_written_when_missing_or_changed(self) -> None:
        first = self.run_playbook()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        final = self.config_dir / "kubeconfig"
        original = final.read_bytes()

        final.unlink()
        restarted_missing = self.run_playbook()
        self.assertEqual(
            restarted_missing.returncode,
            0,
            restarted_missing.stdout + restarted_missing.stderr,
        )
        self.assertEqual(final.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(final.stat().st_mode), 0o600)

        final.write_text("tampered kubeconfig\n", encoding="utf-8")
        restarted_changed = self.run_playbook()
        self.assertEqual(
            restarted_changed.returncode,
            0,
            restarted_changed.stdout + restarted_changed.stderr,
        )
        self.assertEqual(final.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(final.stat().st_mode), 0o600)

    def test_requires_fixed_trial_isolation_parameters_before_writing(self) -> None:
        document = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
        play = document[0]
        variables = resolve_play_variables(play)
        task = pre_task_by_name(play, "Require the fixed trial isolation parameters")
        self.assertTrue(assertion_passes(task, **variables))

        overrides = (
            {"talos_config_dir": "/tmp/other-trial"},
            {"kubeconfig_path": "/tmp/other-trial/kubeconfig"},
            {"talosconfig_path": "/tmp/other-trial/talosconfig"},
            {"kube_context": "other-context"},
            {"kube_api_endpoint": "192.168.0.18"},
            {"talos_control_plane_address": "192.168.0.18"},
        )
        for override in overrides:
            with self.subTest(override=override):
                self.assertFalse(
                    assertion_passes(task, **{**variables, **override})
                )

        mutated_nodes = copy.deepcopy(variables["talos_trial_nodes"])
        mutated_nodes[0]["address"] = "192.168.0.18"
        self.assertFalse(
            assertion_passes(task, **{**variables, "talos_trial_nodes": mutated_nodes})
        )
        mutated_nodes = copy.deepcopy(variables["talos_trial_nodes"])
        mutated_nodes[1]["name"] = "trial03"
        self.assertFalse(
            assertion_passes(task, **{**variables, "talos_trial_nodes": mutated_nodes})
        )
        extra_node = {
            "name": "trial03",
            "address": "192.168.0.19",
            "config": f"{variables['talos_config_dir']}/trial03.yaml",
        }
        self.assertFalse(
            assertion_passes(
                task,
                **{
                    **variables,
                    "talos_trial_nodes": [*variables["talos_trial_nodes"], extra_node],
                },
            )
        )

        for override in (
            {"kube_context": "other-context"},
            {"kubeconfig_path": str(self.work / "other-kubeconfig")},
            {"talos_control_plane_address": "192.168.0.18"},
        ):
            with self.subTest(subprocess_override=override):
                result = self.run_playbook(extra=override)
                output = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, output)
                self.assertIn(
                    "Refusing to run the Talos trial with overridden isolation parameters",
                    output,
                )
                self.assertFalse(self.config_dir.exists())
                self.assertFalse(self.network_record.exists())
                self.assertEqual(self.calls(), [])

    def test_initialized_node_with_transient_etcd_query_failure_does_not_bootstrap(
        self,
    ) -> None:
        first = self.run_playbook()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        call_count = len(self.calls())

        second = self.run_playbook(fail_etcd_members="1", etcd_members_retries=3)
        output = second.stdout + second.stderr
        self.assertEqual(second.returncode, 0, output)
        second_calls = self.calls()[call_count:]
        etcd_calls = [
            call for call in second_calls if command_kind(call["argv"]) == "etcd-members"
        ]
        self.assertEqual([call["returncode"] for call in etcd_calls], [1, 0])
        bootstrap_calls = [
            call for call in second_calls if command_kind(call["argv"]) == "bootstrap"
        ]
        self.assertEqual(bootstrap_calls, [])

    def test_persistently_failed_etcd_query_stops_without_bootstrap(self) -> None:
        result = self.run_playbook(
            fail_etcd_members="always",
            etcd_members_retries=2,
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        calls = self.calls()
        etcd_calls = [
            call for call in calls if command_kind(call["argv"]) == "etcd-members"
        ]
        self.assertGreaterEqual(len(etcd_calls), 2)
        self.assertTrue(all(call["returncode"] != 0 for call in etcd_calls))
        self.assertEqual(
            [call for call in calls if command_kind(call["argv"]) == "bootstrap"],
            [],
        )
        self.assertEqual(
            [call for call in calls if command_kind(call["argv"]) == "kubeconfig"],
            [],
        )
        self.assertFalse(self.network_record.exists())

    def test_playbook_stops_when_a_node_does_not_answer_at_all(self) -> None:
        result = self.run_playbook(unreachable="192.168.0.18")
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assert_no_sentinel(result)
        calls = self.calls()
        self.assertEqual(
            [
                call
                for call in calls
                if command_kind(call["argv"]) in {"bootstrap", "kubeconfig"}
            ],
            [],
        )
        self.assertEqual(
            [call for call in calls if command_kind(call["argv"]) == "etcd-members"],
            [],
        )
        failed_applies = [
            call
            for call in calls
            if command_kind(call["argv"]) == "apply-config"
            and node_value(command_argv(call)) == "192.168.0.18"
        ]
        self.assertEqual(len(failed_applies), 1)
        self.assertNotEqual(failed_applies[0]["returncode"], 0)
        self.assertFalse(self.network_record.exists())

    def test_missing_or_blank_vault_variable_stops_before_generating(self) -> None:
        missing = self.run_playbook(sentinel=False)
        output = missing.stdout + missing.stderr
        self.assertNotEqual(missing.returncode, 0, output)
        self.assertIn("Missing required Ansible Vault variable(s)", output)
        self.assertIn(VAULT_VAR, output)
        self.assertFalse(self.config_dir.exists())
        self.assertFalse(self.network_record.exists())
        self.assertEqual(self.calls(), [])

        blank = self.run_playbook(extra={VAULT_VAR: "   "})
        output = blank.stdout + blank.stderr
        self.assertNotEqual(blank.returncode, 0, output)
        self.assertIn("Missing required Ansible Vault variable(s)", output)
        self.assertIn(VAULT_VAR, output)
        self.assertFalse(self.config_dir.exists())
        self.assertFalse(self.network_record.exists())
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
