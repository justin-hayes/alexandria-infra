from __future__ import annotations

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

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import keep_ansible_collections  # noqa: E402


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/talos.yml"
VARS = ROOT / "ansible/group_vars/all/vars.yml"
VAULT_VAR = "vault_talos_secrets"
SENTINEL = "unit-test-talos-value"
CONTEXT = "alexandria-talos"
NODE_ADDRESSES = ("192.168.0.10", "192.168.0.11", "192.168.0.12")
CONTROL_PLANE = "192.168.0.10"
CONFIG_NAMES = ("node01.yaml", "node02.yaml", "node03.yaml", "talosconfig")
OTHER_KUBECONFIG = {
    "apiVersion": "v1",
    "kind": "Config",
    "current-context": "existing-context",
    "contexts": [
        {
            "name": "existing-context",
            "context": {"cluster": "existing", "user": "existing"},
        }
    ],
    "clusters": [
        {"name": "existing", "cluster": {"server": "https://192.0.2.1:6443"}}
    ],
    "users": [{"name": "existing", "user": {"token": "stub-token"}}],
}

TALOSCTL_STUB = """#!/usr/bin/env python3
import hashlib
import json
import os
import sys
from pathlib import Path

import yaml

args = sys.argv[1:]
state_dir = Path(os.environ["TALOSCTL_STUB_STATE"])
state_dir.mkdir(parents=True, exist_ok=True)
state_path = state_dir / "state.json"
log_path = state_dir / "calls.jsonl"


def load_state():
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.setdefault("etcd_data_failed", 0)
        return state
    return {
        "configured": [],
        "applied": {},
        "bootstrapped": False,
        "failed_once": [],
        "etcd_data_failed": 0,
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
    for role in ("controlplane", "worker"):
        (directory / f"{role}.yaml").write_text(
            f"machine:\\n  type: {role}\\n  secrets-sha256: {digest}\\n",
            encoding="utf-8",
        )
    (directory / "talosconfig").write_text(
        "context: alexandria\\n"
        "contexts:\\n"
        "  alexandria:\\n"
        "    endpoints: []\\n"
        "    ca: c3R1Yi1jYQ==\\n",
        encoding="utf-8",
    )
    entry["returncode"] = 0
    log(entry)
    raise SystemExit(0)

if "machineconfig" in args and "patch" in args:
    source = Path(args[args.index("patch") + 1])
    patch = Path(option("--patch")[1:])
    Path(option("--output")).write_text(
        source.read_text(encoding="utf-8") + patch.read_text(encoding="utf-8"),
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
    if "--dry-run" in args:
        entry.update({"returncode": 0, "insecure": insecure})
        if os.environ.get("TALOSCTL_STUB_FAIL_DRY_RUN"):
            sys.stderr.write(os.environ["TALOSCTL_STUB_FAIL_DRY_RUN"] + "\\n")
            fail(entry)
        log(entry)
        diff = "No changes." if previous == digest else "- old\\n+ new"
        # talosctl 1.15.0 prints the apply results to standard error.
        sys.stderr.write(
            "Dry run summary:\\n"
            "Applied configuration without a reboot (skipped in dry-run).\\n"
            f"Config diff:\\n\\n{diff}\\n"
        )
        raise SystemExit(0)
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

# On Talos 1.15 this call hangs until etcd is bootstrapped.
if "etcd" in args and "members" in args and not state["bootstrapped"]:
    fail(entry, 124)

if "list" in args and "/var/lib/etcd" in args:
    fail_setting = os.environ.get("TALOSCTL_STUB_FAIL_ETCD_DATA", "")
    always_fail = fail_setting == "always"
    fail_times = int(fail_setting) if fail_setting.isdigit() else 0
    if always_fail or state.get("etcd_data_failed", 0) < fail_times:
        state["etcd_data_failed"] = state.get("etcd_data_failed", 0) + 1
        save_state(state)
        fail(entry)
    entry["returncode"] = 0
    log(entry)
    print(".")
    if state["bootstrapped"]:
        print("member")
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
    name = option("--force-context-name")
    target = Path(args[args.index("kubeconfig") + 1])
    if "--merge" not in args or "--force" not in args or not name:
        fail(entry)
    fetched = {"cluster": "alexandria", "user": "admin@alexandria"}
    if target.exists():
        config = yaml.safe_load(target.read_text(encoding="utf-8"))
        context_name = name
    else:
        # talosctl 1.15.0 turns --merge off for a missing file and then
        # ignores --force-context-name.
        config = {"apiVersion": "v1", "kind": "Config"}
        context_name = "admin@alexandria"
    for section, entry_name, key, value in (
        ("contexts", context_name, "context", fetched),
        ("clusters", "alexandria", "cluster", {"server": f"https://{node}:6443"}),
        ("users", "admin@alexandria", "user", {"token": "stub"}),
    ):
        items = [i for i in config.get(section) or [] if i["name"] != entry_name]
        items.append({"name": entry_name, key: value})
        config[section] = items
    config["current-context"] = context_name
    target.write_text(yaml.safe_dump(config), encoding="utf-8")
    entry["returncode"] = 0
    log(entry)
    raise SystemExit(0)

fail(entry)
"""

KUBECTL_STUB = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

import yaml

args = sys.argv[1:]
with (Path(os.environ["TALOSCTL_STUB_STATE"]) / "kubectl.jsonl").open(
    "a", encoding="utf-8"
) as handle:
    handle.write(json.dumps(args) + "\\n")
if "--kubeconfig" not in args:
    raise SystemExit(2)
path = Path(args[args.index("--kubeconfig") + 1])
config = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
names = [item["name"] for item in config.get("contexts") or []]
if "get-contexts" in args:
    name = args[args.index("get-contexts") + 1]
    if name not in names:
        raise SystemExit(1)
    print(name)
    raise SystemExit(0)
if "/readyz" in args:
    name = args[args.index("--context") + 1]
    if name not in names or os.environ.get("KUBECTL_STUB_NOT_READY"):
        raise SystemExit(1)
    print("ok")
    raise SystemExit(0)
raise SystemExit(2)
"""


def find_ansible_playbook() -> str:
    found = shutil.which("ansible-playbook")
    if found:
        return found
    sibling = Path(sys.executable).with_name("ansible-playbook")
    if sibling.is_file():
        return str(sibling)
    raise AssertionError("ansible-playbook is required to run Talos tests")


def command_argv(entry: dict) -> list[str]:
    return [str(item) for item in entry["argv"]]


def command_kind(argv: list[str]) -> str:
    if "--client" in argv:
        return "version-client"
    if "gen" in argv and "config" in argv:
        return "gen-config"
    if "--dry-run" in argv:
        return "dry-run"
    if "apply-config" in argv:
        return "apply-config"
    if "list" in argv and "/var/lib/etcd" in argv:
        return "etcd-data"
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


class TalosPlaybookTests(unittest.TestCase):
    """Three empty VMs become a cluster, with stubbed talosctl and kubectl."""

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
        shutil.copyfile(PLAYBOOK, playbooks / "talos.yml")
        (self.repo / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
        for name, source in (("talosctl", TALOSCTL_STUB), ("kubectl", KUBECTL_STUB)):
            stub = self.bin / name
            stub.write_text(source, encoding="utf-8")
            stub.chmod(0o755)
        self.config_dir = self.home / ".config/alexandria/talos"
        self.kubeconfig = self.home / ".kube/config"

    def run_playbook(
        self,
        *,
        sentinel: bool = True,
        environment_extra: dict[str, str] | None = None,
        extra: dict[str, str] | None = None,
        unreachable: str | None = None,
        fail_apply_once: str | None = None,
        apply_retries: int = 0,
        fail_bootstrap_once: bool = False,
        bootstrap_retries: int = 0,
        fail_etcd_data: str | None = None,
        etcd_data_retries: int = 0,
    ) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        for name in (
            "ANSIBLE_VAULT_PASSWORD_FILE",
            "ANSIBLE_CONFIG",
            "ANSIBLE_INVENTORY",
        ):
            environment.pop(name, None)
        environment.pop("KUBECONFIG", None)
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
            }
        )
        environment.update(environment_extra or {})
        if unreachable:
            environment["TALOSCTL_STUB_UNREACHABLE_NODE"] = unreachable
        if fail_apply_once:
            environment["TALOSCTL_STUB_FAIL_APPLY_ONCE_NODE"] = fail_apply_once
        if fail_bootstrap_once:
            environment["TALOSCTL_STUB_FAIL_BOOTSTRAP_ONCE"] = "1"
        if fail_etcd_data:
            environment["TALOSCTL_STUB_FAIL_ETCD_DATA"] = fail_etcd_data
        command = [
            find_ansible_playbook(),
            "-i",
            "localhost,",
            "-c",
            "local",
            "-vvv",
            "-e",
            f"@{VARS}",
        ]
        if sentinel:
            command.extend(["-e", f"{VAULT_VAR}={SENTINEL}"])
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
                f"talos_etcd_data_retries={etcd_data_retries}",
                "-e",
                "talos_etcd_data_delay=0",
            ]
        )
        for key, value in (extra or {}).items():
            command.extend(["-e", f"{key}={value}"])
        command.append("ansible/playbooks/talos.yml")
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
        self.assertNotIn(SENTINEL, output)

    def calls_of(self, kind: str, calls: list[dict] | None = None) -> list[dict]:
        return [
            call
            for call in (self.calls() if calls is None else calls)
            if command_kind(call["argv"]) == kind
        ]

    def assert_passed(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_no_sentinel(result)

    def contexts(self) -> dict:
        config = yaml.safe_load(self.kubeconfig.read_text(encoding="utf-8"))
        return {item["name"]: item["context"] for item in config["contexts"]}

    def test_playbook_stays_local_and_installs_nothing_on_the_cluster(self) -> None:
        text = PLAYBOOK.read_text(encoding="utf-8")
        for forbidden in ("bootstrap-credentials", "bootstrap-argocd"):
            self.assertNotIn(forbidden, text)
        plays = yaml.safe_load(text)
        self.assertEqual(len(plays), 1)
        self.assertEqual(plays[0]["hosts"], "localhost")
        self.assertEqual(plays[0]["connection"], "local")
        self.assertIs(plays[0]["gather_facts"], False)

    def test_first_run_builds_the_cluster(self) -> None:
        result = self.run_playbook()
        self.assert_passed(result)

        self.assertEqual(stat.S_IMODE(self.config_dir.stat().st_mode), 0o700)
        for name in CONFIG_NAMES:
            path = self.config_dir / name
            self.assertTrue(path.is_file(), name)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, name)

        generation = self.calls_of("gen-config")
        self.assertEqual(len(generation), 1)
        self.assertEqual(
            generation[0]["secrets_sha256"],
            hashlib.sha256(SENTINEL.encode()).hexdigest(),
        )
        self.assertNotIn(SENTINEL, json.dumps(self.calls()))

        applies = self.calls_of("apply-config")
        self.assertEqual(
            [
                (node_value(c["argv"]), Path(option_value(c["argv"], "--file")).name)
                for c in applies
            ],
            list(zip(NODE_ADDRESSES, CONFIG_NAMES)),
        )
        self.assertTrue(all("--insecure" in call["argv"] for call in applies))
        self.assertEqual(self.calls_of("dry-run"), [])

        bootstrap = self.calls_of("bootstrap")
        self.assertEqual([node_value(c["argv"]) for c in bootstrap], [CONTROL_PLANE])
        calls = self.calls()
        self.assertLess(
            calls.index(self.calls_of("etcd-data")[0]), calls.index(bootstrap[0])
        )

    def test_missing_kubeconfig_is_created_private_with_the_context(self) -> None:
        self.assert_passed(self.run_playbook())

        self.assertEqual(stat.S_IMODE(self.kubeconfig.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.kubeconfig.parent.stat().st_mode), 0o700)
        self.assertEqual(list(self.contexts()), [CONTEXT])
        argv = self.calls_of("kubeconfig")[0]["argv"]
        self.assertEqual(node_value(argv), CONTROL_PLANE)
        self.assertEqual(option_value(argv, "kubeconfig"), str(self.kubeconfig))
        self.assertIn("--merge", argv)
        self.assertIn("--force", argv)
        self.assertEqual(option_value(argv, "--force-context-name"), CONTEXT)

    def write_existing_kubeconfig(self) -> None:
        self.kubeconfig.parent.mkdir(exist_ok=True)
        self.kubeconfig.write_text(
            yaml.safe_dump(OTHER_KUBECONFIG), encoding="utf-8"
        )

    def test_existing_unrelated_context_survives(self) -> None:
        self.write_existing_kubeconfig()

        self.assert_passed(self.run_playbook())

        contexts = self.contexts()
        self.assertEqual(sorted(contexts), [CONTEXT, "existing-context"])
        self.assertEqual(
            contexts["existing-context"],
            OTHER_KUBECONFIG["contexts"][0]["context"],
        )
        config = yaml.safe_load(self.kubeconfig.read_text(encoding="utf-8"))
        for section in ("clusters", "users"):
            self.assertIn(OTHER_KUBECONFIG[section][0], config[section])

    def test_context_that_is_not_ready_is_fetched_again(self) -> None:
        self.assert_passed(self.run_playbook())
        before = len(self.calls_of("kubeconfig"))

        self.assert_passed(
            self.run_playbook(environment_extra={"KUBECTL_STUB_NOT_READY": "1"})
        )

        self.assertEqual(len(self.calls_of("kubeconfig")), before + 1)

    def test_first_run_retries_insecure_apply_until_maintenance_api_answers(
        self,
    ) -> None:
        result = self.run_playbook(
            fail_apply_once="192.168.0.12",
            apply_retries=3,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_no_sentinel(result)
        node_applies = [
            call
            for call in self.calls()
            if command_kind(call["argv"]) == "apply-config"
            and node_value(command_argv(call)) == "192.168.0.12"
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
        self.assert_passed(self.run_playbook())
        files = [self.config_dir / name for name in CONFIG_NAMES]
        files.append(self.kubeconfig)
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files}
        call_count = len(self.calls())

        second = self.run_playbook()

        self.assert_passed(second)
        self.assertRegex(second.stdout, r"localhost\s*:.*\schanged=0\s")
        for path, (content, modified) in before.items():
            self.assertEqual(path.read_bytes(), content, path.name)
            self.assertEqual(path.stat().st_mtime_ns, modified, path.name)
        calls = self.calls()[call_count:]
        self.assertEqual(
            [node_value(c["argv"]) for c in self.calls_of("dry-run", calls)],
            list(NODE_ADDRESSES),
        )
        for kind in ("apply-config", "bootstrap", "kubeconfig"):
            self.assertEqual(self.calls_of(kind, calls), [], kind)

    def test_changed_configuration_is_applied_to_that_node_only(self) -> None:
        self.assert_passed(self.run_playbook())
        state_path = self.state / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["applied"]["192.168.0.11"] = "something-else"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        call_count = len(self.calls())

        self.assert_passed(self.run_playbook())

        applies = self.calls_of("apply-config", self.calls()[call_count:])
        self.assertEqual([node_value(c["argv"]) for c in applies], ["192.168.0.11"])
        self.assertNotIn("--insecure", applies[0]["argv"])

    def test_configure_node_limits_first_run_configuration_to_that_node(self) -> None:
        self.assert_passed(
            self.run_playbook(extra={"talos_configure_node": "node03"})
        )

        config_calls = [
            call
            for call in self.calls()
            if command_kind(call["argv"]) in {"version", "dry-run", "apply-config"}
        ]
        self.assertEqual(
            [(command_kind(c["argv"]), node_value(c["argv"])) for c in config_calls],
            [
                ("version", "192.168.0.12"),
                ("apply-config", "192.168.0.12"),
            ],
        )
        self.assertEqual(
            Path(option_value(config_calls[-1]["argv"], "--file")).name,
            "node03.yaml",
        )
        state = json.loads((self.state / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(list(state["applied"]), ["192.168.0.12"])

    def test_configure_node_restricts_an_existing_cluster_to_that_node(self) -> None:
        self.assert_passed(self.run_playbook())
        state_path = self.state / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        for address in NODE_ADDRESSES:
            state["applied"][address] = "something-else"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        call_count = len(self.calls())

        self.assert_passed(
            self.run_playbook(extra={"talos_configure_node": "node03"})
        )

        calls = self.calls()[call_count:]
        config_calls = [
            call
            for call in calls
            if command_kind(call["argv"]) in {"version", "dry-run", "apply-config"}
        ]
        self.assertEqual(
            [(command_kind(c["argv"]), node_value(c["argv"])) for c in config_calls],
            [
                ("version", "192.168.0.12"),
                ("dry-run", "192.168.0.12"),
                ("apply-config", "192.168.0.12"),
            ],
        )
        applied = json.loads(state_path.read_text(encoding="utf-8"))["applied"]
        self.assertEqual(applied["192.168.0.10"], "something-else")
        self.assertEqual(applied["192.168.0.11"], "something-else")
        self.assertNotEqual(applied["192.168.0.12"], "something-else")

    def test_unknown_configure_node_stops_before_applying_anything(self) -> None:
        result = self.run_playbook(extra={"talos_configure_node": "node04"})

        self.assert_stopped_before_anything(
            result,
            "talos_configure_node must be empty or name exactly one Node",
        )
        self.assertIn("node04", result.stdout + result.stderr)

    def test_failed_dry_run_stops_without_applying_or_printing_the_diff(self) -> None:
        self.assert_passed(self.run_playbook())
        call_count = len(self.calls())

        result = self.run_playbook(
            environment_extra={"TALOSCTL_STUB_FAIL_DRY_RUN": "diff-with-a-secret"}
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("diff-with-a-secret", result.stdout + result.stderr)
        calls = self.calls()[call_count:]
        for kind in ("apply-config", "etcd-data", "bootstrap"):
            self.assertEqual(self.calls_of(kind, calls), [], kind)

    def test_initialized_node_with_transient_etcd_query_failure_does_not_bootstrap(
        self,
    ) -> None:
        first = self.run_playbook()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        call_count = len(self.calls())

        second = self.run_playbook(fail_etcd_data="1", etcd_data_retries=3)
        output = second.stdout + second.stderr
        self.assertEqual(second.returncode, 0, output)
        second_calls = self.calls()[call_count:]
        etcd_calls = [
            call for call in second_calls if command_kind(call["argv"]) == "etcd-data"
        ]
        self.assertEqual([call["returncode"] for call in etcd_calls], [1, 0])
        bootstrap_calls = [
            call for call in second_calls if command_kind(call["argv"]) == "bootstrap"
        ]
        self.assertEqual(bootstrap_calls, [])

    def test_persistently_failed_etcd_query_stops_without_bootstrap(self) -> None:
        result = self.run_playbook(
            fail_etcd_data="always",
            etcd_data_retries=2,
        )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        calls = self.calls()
        etcd_calls = [
            call for call in calls if command_kind(call["argv"]) == "etcd-data"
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
        self.assertFalse(self.kubeconfig.exists())

    def test_playbook_stops_when_a_node_does_not_answer_at_all(self) -> None:
        result = self.run_playbook(unreachable="192.168.0.12")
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
            [call for call in calls if command_kind(call["argv"]) == "etcd-data"],
            [],
        )
        failed_applies = [
            call
            for call in calls
            if command_kind(call["argv"]) == "apply-config"
            and node_value(command_argv(call)) == "192.168.0.12"
        ]
        self.assertEqual(len(failed_applies), 1)
        self.assertNotEqual(failed_applies[0]["returncode"], 0)
        self.assertFalse(self.kubeconfig.exists())

    def assert_stopped_before_anything(
        self, result: subprocess.CompletedProcess[str], message: str
    ) -> None:
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn(message, output)
        self.assertFalse(self.config_dir.exists())
        self.assertFalse(self.kubeconfig.parent.exists())
        self.assertEqual(self.calls(), [])

    def test_missing_or_blank_vault_variable_stops_before_any_task(self) -> None:
        for result in (
            self.run_playbook(sentinel=False),
            self.run_playbook(extra={VAULT_VAR: "   "}),
        ):
            self.assert_stopped_before_anything(
                result, f"Missing required Ansible Vault variable(s): {VAULT_VAR}"
            )

if __name__ == "__main__":
    unittest.main()
