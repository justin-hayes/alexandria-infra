from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import jinja2
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import keep_ansible_collections  # noqa: E402


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/storage-restart-check.yml"
VARS = ROOT / "ansible/group_vars/all/vars.yml"
WORKFLOW = ROOT / ".github/workflows/validate.yml"
VALIDATION_DOC = ROOT / "docs/validation/README.md"
NAMESPACE = "storage-restart-check"
AGNHOST_IMAGE = (
    "registry.k8s.io/e2e-test-images/agnhost:2.53@"
    "sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85"
)
SYNTAX_CHECK_COMMAND = (
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/storage-restart-check.yml"
)

# Answers the two reads the refusals need and records every call.
KUBECTL_STUB = """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(["kubectl", *args]) + "\\n")
if "view" in args:
    print(os.environ["STUB_SERVER"], end="")
    raise SystemExit(0)
if "storageclass" in args:
    raise SystemExit(int(os.environ["STUB_CLASS_RC"]))
if "node" in args:
    boot_id = os.environ["STUB_BOOT_ID"]
    rebooted = os.environ["STUB_LOG"] + ".rebooted"
    if os.path.exists(rebooted):
        with open(rebooted, encoding="utf-8") as handle:
            boot_id = handle.read() or boot_id
    print(json.dumps({"status": {
        "addresses": [
            {"type": "InternalIP", "address": os.environ["STUB_NODE_ADDRESS"]},
            {"type": "Hostname", "address": "node02"},
        ],
        "nodeInfo": {"bootID": boot_id},
    }}))
    raise SystemExit(int(os.environ["STUB_NODE_RC"]))
raise SystemExit(2)
"""

TALOSCTL_STUB = """#!/usr/bin/env python3
import json
import os
import sys

with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(["talosctl", *sys.argv[1:]]) + "\\n")
with open(os.environ["STUB_LOG"] + ".rebooted", "w", encoding="utf-8") as handle:
    handle.write(os.environ.get("STUB_BOOT_ID_AFTER", ""))
"""


def find_ansible_playbook() -> str:
    found = shutil.which("ansible-playbook")
    if found:
        return found
    sibling = Path(sys.executable).with_name("ansible-playbook")
    if sibling.is_file():
        return str(sibling)
    raise AssertionError(
        "ansible-playbook is required to run the storage restart check tests"
    )


def load_play() -> dict:
    plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
    return plays[0]


def jinja_environment() -> jinja2.Environment:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.globals["lookup"] = lambda *args, **kwargs: "/test-home"
    environment.filters["expanduser"] = lambda value: str(value)
    environment.filters["intersect"] = (
        lambda first, second: [item for item in first if item in second]
    )
    return environment


def render(value: Any, variables: dict) -> Any:
    environment = jinja_environment()
    if isinstance(value, str):
        stripped = value.strip()
        if (
            stripped.startswith("{{")
            and stripped.endswith("}}")
            and stripped.count("{{") == 1
        ):
            expression = stripped[2:-2].strip()
            return environment.compile_expression(expression)(**variables)
        return environment.from_string(value).render(**variables)
    if isinstance(value, list):
        return [render(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: render(item, variables) for key, item in value.items()}
    return value


def resolve_variables(play: dict) -> dict:
    variables: dict[str, Any] = yaml.safe_load(VARS.read_text(encoding="utf-8"))
    variables["cluster_platform"] = "talos"
    variables["kube_context"] = variables["kube_context_talos"]
    for key, value in play.get("vars", {}).items():
        variables[key] = render(value, variables)
    return variables


def iter_tasks(tasks: list[dict]):
    for task in tasks:
        yield task
        for section in ("block", "rescue", "always"):
            yield from iter_tasks(task.get(section) or [])


def task_by_name(play: dict, name: str) -> dict:
    for section in ("pre_tasks", "tasks", "post_tasks"):
        for task in iter_tasks(play.get(section) or []):
            if task.get("name") == name:
                return task
    raise AssertionError(f"missing task: {name}")


def storage_block(play: dict) -> dict:
    return next(
        task
        for task in play.get("tasks", [])
        if "block" in task and "always" in task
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


class StorageRestartCheckTests(unittest.TestCase):
    """local-path data on the live Talos Nodes survives a Worker restart."""

    def run_stubbed(
        self,
        work: Path,
        playbook: Path,
        arguments: list[str],
        **stub: str,
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        """Run a playbook against stubbed tools and a temporary HOME."""
        home = work / "home"
        stubs = work / "bin"
        home.mkdir()
        stubs.mkdir()
        for name, source in (
            ("kubectl", KUBECTL_STUB),
            ("talosctl", TALOSCTL_STUB),
        ):
            executable = stubs / name
            executable.write_text(source, encoding="utf-8")
            executable.chmod(0o755)
        log = work / "calls.jsonl"
        environment = os.environ.copy()
        for name in (
            "ANSIBLE_VAULT_PASSWORD_FILE",
            "ANSIBLE_CONFIG",
            "ANSIBLE_INVENTORY",
            "KUBECONFIG",
        ):
            environment.pop(name, None)
        keep_ansible_collections(environment)
        environment.update(
            {
                "HOME": str(home),
                "KUBECONFIG": str(home / ".kube/config"),
                "PATH": f"{stubs}{os.pathsep}{environment.get('PATH', '')}",
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_RETRY_FILES_ENABLED": "0",
                "ANSIBLE_LOCAL_TEMP": str(work / "ansible-local"),
                "ANSIBLE_REMOTE_TEMP": str(work / "ansible-remote"),
                "STUB_LOG": str(log),
                "STUB_SERVER": "https://192.168.0.10:6443",
                "STUB_CLASS_RC": "0",
                "STUB_NODE_ADDRESS": "192.168.0.11",
                "STUB_NODE_RC": "0",
                "STUB_BOOT_ID": "boot-before",
                **stub,
            }
        )
        command = [
            find_ansible_playbook(),
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            f"@{VARS}",
        ]
        result = subprocess.run(
            [*command, *arguments, str(playbook)],
            cwd=work,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        calls = [
            json.loads(line)
            for line in (
                log.read_text(encoding="utf-8").splitlines()
                if log.exists()
                else []
            )
        ]
        return result, calls

    def run_refusal(
        self,
        *,
        platform: str = "talos",
        confirm: str | None = "node02",
        extra: tuple[str, ...] = (),
        **stub: str,
    ) -> tuple[str, list[list[str]]]:
        """Run the playbook expecting a refusal; return its output and calls."""
        arguments = ["-e", f"cluster_platform={platform}"]
        if confirm is not None:
            arguments += ["-e", f"confirm_restart={confirm}"]
        for item in extra:
            arguments += ["-e", item]
        with tempfile.TemporaryDirectory() as directory:
            result, calls = self.run_stubbed(
                Path(directory), PLAYBOOK, arguments, **stub
            )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        # Only reads: nothing is created and no Node is restarted.
        for call in calls:
            self.assertEqual(call[0], "kubectl", call)
            self.assertTrue(
                {"view", "storageclass", "node"}.intersection(call), call
            )
        self.assertNotIn("Create the storage check namespace", output)
        return output, calls

    def run_restart(
        self, **stub: str
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        """Run the play's own identity check, restart and boot ID wait."""
        play = load_play()
        tasks = [
            dict(task_by_name(play, name))
            for name in (
                "Read the Kubernetes Node of the Worker",
                "Require the Worker to hold the address the restart targets",
                "Record the Worker boot ID before the restart",
                "Restart the Worker",
                "Wait for the restarted Worker to report a new boot ID",
            )
        ]
        tasks[-1].update(retries=1, delay=0)
        subset = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": play["vars"],
            "tasks": tasks,
        }
        with tempfile.TemporaryDirectory() as directory:
            playbook = Path(directory) / "restart.yml"
            playbook.write_text(
                yaml.safe_dump([subset], sort_keys=False), encoding="utf-8"
            )
            return self.run_stubbed(
                Path(directory),
                playbook,
                ["-e", "cluster_platform=talos"],
                **stub,
            )

    def test_playbook_targets_the_live_talos_cluster(self) -> None:
        play = load_play()
        self.assertEqual(play.get("hosts"), "localhost")
        self.assertEqual(play.get("connection"), "local")
        self.assertIs(play.get("gather_facts"), False)

        variables = resolve_variables(play)
        self.assertEqual(variables["kube_context"], "alexandria-talos")
        self.assertEqual(
            variables["talosconfig_path"],
            "/test-home/.config/alexandria/talos/talosconfig",
        )
        self.assertEqual(variables["storage_worker_name"], "node02")
        self.assertEqual(variables["storage_worker_address"], "192.168.0.11")

    def test_refuses_the_k3s_platform(self) -> None:
        output, calls = self.run_refusal(platform="k3s")
        self.assertIn("cluster_platform is talos", output)
        self.assertEqual(calls, [])

    def test_refuses_another_context(self) -> None:
        output, calls = self.run_refusal(extra=("kube_context=k3s-ansible",))
        self.assertIn("only alexandria-talos is allowed", output)
        self.assertEqual(calls, [])

    def test_refuses_a_wrong_server(self) -> None:
        output, calls = self.run_refusal(STUB_SERVER="https://192.168.0.17:6443")
        self.assertIn("does not target https://192.168.0.10:6443", output)
        self.assertIn("Talos Master's API endpoint", output)
        self.assertEqual(len(calls), 1)

    def test_refuses_a_missing_storage_class(self) -> None:
        output, calls = self.run_refusal(STUB_CLASS_RC="1")
        self.assertIn("StorageClass local-path", output)
        self.assertIn(
            [
                "kubectl",
                "--kubeconfig",
                calls[0][2],
                "--context",
                "alexandria-talos",
                "get",
                "storageclass",
                "local-path",
            ],
            calls,
        )

    def test_refuses_when_node02_is_not_at_the_address_to_be_restarted(
        self,
    ) -> None:
        for case, stub in (
            ("another address", {"STUB_NODE_ADDRESS": "192.168.0.12"}),
            ("unreadable", {"STUB_NODE_RC": "1"}),
            ("no boot ID", {"STUB_BOOT_ID": ""}),
        ):
            with self.subTest(case=case):
                output, calls = self.run_refusal(**stub)
                self.assertIn("nothing was created", output)
                self.assertEqual(calls[-1][-5:], ["get", "node", "node02", "-o", "json"])

    def test_a_new_boot_id_proves_the_restart(self) -> None:
        result, calls = self.run_restart(STUB_BOOT_ID_AFTER="boot-after")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([call[0] for call in calls], ["kubectl", "talosctl", "kubectl"])

    def test_an_unchanged_boot_id_fails_the_restart(self) -> None:
        result, calls = self.run_restart()
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("report a new boot ID", output)
        self.assertIn("talosctl", [call[0] for call in calls])

    def test_refuses_to_restart_without_confirmation(self) -> None:
        for confirm in (None, "node03", "yes"):
            with self.subTest(confirm=confirm):
                output, _ = self.run_refusal(confirm=confirm)
                self.assertIn("-e confirm_restart=node02", output)

    def test_confirmation_is_accepted_from_the_variable_or_the_prompt(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        task = task_by_name(play, "Require confirmation before restarting node02")
        for given in (
            {"confirm_restart": "node02", "storage_confirmation": {"skipped": True}},
            {"storage_confirmation": {"user_input": "node02"}},
        ):
            with self.subTest(given=given):
                self.assertTrue(assertion_passes(task, **variables, **given))

    def test_claims_are_ten_and_five_gib_on_local_path_read_write_once(
        self,
    ) -> None:
        play = load_play()
        variables = resolve_variables(play)
        claims = variables["storage_claims"]
        self.assertEqual(len(claims), 2)
        self.assertEqual({claim["size"] for claim in claims}, {"10Gi", "5Gi"})
        self.assertEqual(len({claim["name"] for claim in claims}), 2)

        task = task_by_name(play, "Create the storage check claims")
        self.assertEqual(task.get("loop"), "{{ storage_claims }}")
        definition = task["kubernetes.core.k8s"]["definition"]
        rendered_claims = [
            render(definition, {**variables, "item": claim}) for claim in claims
        ]
        for claim, rendered in zip(claims, rendered_claims):
            self.assertEqual(rendered["kind"], "PersistentVolumeClaim")
            self.assertEqual(rendered["metadata"]["name"], claim["name"])
            self.assertEqual(rendered["metadata"]["namespace"], NAMESPACE)
            spec = rendered["spec"]
            self.assertEqual(spec["storageClassName"], "local-path")
            self.assertEqual(spec["accessModes"], ["ReadWriteOnce"])
            self.assertEqual(
                spec["resources"]["requests"]["storage"], claim["size"]
            )
        self.assertEqual(
            {
                rendered["spec"]["resources"]["requests"]["storage"]
                for rendered in rendered_claims
            },
            {"10Gi", "5Gi"},
        )

    def test_pod_runs_restricted_agnhost_on_node02_mounting_both_claims(
        self,
    ) -> None:
        play = load_play()
        variables = resolve_variables(play)
        claims = variables["storage_claims"]

        namespace_task = task_by_name(
            play, "Create the storage check namespace"
        )
        namespace = render(
            namespace_task["kubernetes.core.k8s"]["definition"], variables
        )
        self.assertEqual(namespace["metadata"]["name"], NAMESPACE)
        self.assertEqual(
            namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"],
            "restricted",
        )

        pod_task = task_by_name(play, "Create the storage check Pod on node02")
        pod = render(pod_task["kubernetes.core.k8s"]["definition"], variables)
        self.assertEqual(pod["kind"], "Pod")
        self.assertEqual(pod["metadata"]["namespace"], NAMESPACE)
        self.assertEqual(
            pod["spec"]["nodeSelector"],
            {"kubernetes.io/hostname": "node02"},
        )
        containers = pod["spec"]["containers"]
        self.assertEqual(len(containers), 1)
        container = containers[0]
        self.assertEqual(container["image"], AGNHOST_IMAGE)
        security = container["securityContext"]
        self.assertIs(security["runAsNonRoot"], True)
        self.assertIs(security["allowPrivilegeEscalation"], False)
        self.assertIn("ALL", security["capabilities"]["drop"])
        self.assertEqual(security["seccompProfile"]["type"], "RuntimeDefault")
        self.assertIsInstance(security["runAsUser"], int)
        self.assertGreater(security["runAsUser"], 0)

        mounts = {
            mount["name"]: mount["mountPath"]
            for mount in container["volumeMounts"]
        }
        volumes = {
            volume["name"]: volume["persistentVolumeClaim"]["claimName"]
            for volume in pod["spec"]["volumes"]
        }
        self.assertEqual(
            mounts, {claim["name"]: claim["mount_path"] for claim in claims}
        )
        self.assertEqual(volumes, {claim["name"]: claim["name"] for claim in claims})

    def test_write_restart_and_compare_happen_in_order(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        tasks = storage_block(play)["block"]
        names = [task.get("name") for task in tasks]
        required = [
            "Write a 64 MiB random file to each claim and record its SHA-256",
            "Remove the storage check Pod before restarting the Worker",
            "Restart the Worker",
            "Wait for the restarted Worker to report a new boot ID",
            "Wait for the restarted Worker to become Ready",
            "Recreate the storage check Pod on node02 after the restart",
            "Wait for the storage check Pod to become Ready after the restart",
            "Read the SHA-256 checksums after the Node restart",
            "Confirm both stored files match their pre-restart SHA-256 checksums",
        ]
        for name in required:
            self.assertIn(name, names)
        positions = [names.index(name) for name in required]
        self.assertEqual(positions, sorted(positions))

        self.assertEqual(variables["storage_file_mib"], 64)
        write_task = task_by_name(
            play, "Write a 64 MiB random file to each claim and record its SHA-256"
        )
        self.assertEqual(write_task.get("loop"), "{{ storage_claims }}")
        write_argv = [
            render(item, {**variables, "item": variables["storage_claims"][0]})
            for item in write_task["ansible.builtin.command"]["argv"]
        ]
        write_command = write_argv[-1]
        self.assertIn("dd if=/dev/urandom", write_command)
        self.assertIn("bs=1M count=64", write_command)
        self.assertIn("sha256sum", write_command)

        reboot_task = task_by_name(play, "Restart the Worker")
        reboot_argv = [
            render(item, variables)
            for item in reboot_task["ansible.builtin.command"]["argv"]
        ]
        self.assertEqual(
            reboot_argv,
            [
                "talosctl",
                "--talosconfig",
                variables["talosconfig_path"],
                "--nodes",
                "192.168.0.11",
                "reboot",
                "--wait",
            ],
        )

    def test_checksum_comparison_fails_when_either_file_differs(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        task = task_by_name(
            play,
            "Confirm both stored files match their pre-restart SHA-256 checksums",
        )
        names = [claim["name"] for claim in variables["storage_claims"]]
        before = {names[0]: "a" * 64, names[1]: "b" * 64}
        self.assertTrue(
            assertion_passes(
                task,
                **{
                    **variables,
                    "storage_checksums_before": before,
                    "storage_checksums_after": dict(before),
                },
            )
        )
        for after in (
            {names[0]: "c" * 64, names[1]: "b" * 64},
            {names[0]: "a" * 64, names[1]: "d" * 64},
            {names[0]: "a" * 64},
        ):
            self.assertFalse(
                assertion_passes(
                    task,
                    **{
                        **variables,
                        "storage_checksums_before": before,
                        "storage_checksums_after": after,
                    },
                )
            )

    def test_records_each_bound_volume_and_cleans_up_partial_binds(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        block = storage_block(play)
        main_tasks = block["block"]
        main_names = [task.get("name") for task in main_tasks]

        read_first = task_by_name(play, "Read the first bound storage check claim")
        record_first = task_by_name(
            play, "Record the first bound storage check volume name"
        )
        read_second = task_by_name(play, "Read the second bound storage check claim")
        record_second = task_by_name(
            play, "Record the second bound storage check volume name"
        )
        self.assertIn("volumeName", str(read_first["until"]))
        self.assertIn("volumeName", str(read_second["until"]))
        self.assertLess(
            main_names.index(read_first["name"]),
            main_names.index(record_first["name"]),
        )
        self.assertLess(
            main_names.index(record_first["name"]),
            main_names.index(read_second["name"]),
        )
        self.assertLess(
            main_names.index(read_second["name"]),
            main_names.index(record_second["name"]),
        )

        first_expression = record_first["ansible.builtin.set_fact"][
            "storage_volume_names"
        ]
        self.assertEqual(
            render(
                first_expression,
                {
                    **variables,
                    "storage_volume_names": [],
                    "storage_claim_first": {
                        "resources": [
                            {
                                "status": {"phase": "Bound"},
                                "spec": {"volumeName": "pv-first"},
                            }
                        ]
                    },
                },
            ),
            ["pv-first"],
        )
        second_expression = record_second["ansible.builtin.set_fact"][
            "storage_volume_names"
        ]
        self.assertEqual(
            render(
                second_expression,
                {
                    **variables,
                    "storage_volume_names": ["pv-first"],
                    "storage_claim_second": {
                        "resources": [
                            {
                                "status": {"phase": "Bound"},
                                "spec": {"volumeName": "pv-second"},
                            }
                        ]
                    },
                },
            ),
            ["pv-first", "pv-second"],
        )

        wait = task_by_name(
            play, "Wait for both recorded storage check PersistentVolumes to be gone"
        )
        until_expression = jinja_environment().compile_expression(wait["until"])
        confirm = task_by_name(
            play, "Confirm both recorded storage check PersistentVolumes are gone"
        )
        partial_vars = {**variables, "storage_volume_names": ["pv-first"]}
        self.assertTrue(
            until_expression(
                remaining_storage_volumes={"resources": []}, **partial_vars
            )
        )
        self.assertTrue(
            until_expression(
                remaining_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-unrelated"}}]
                },
                **partial_vars,
            )
        )
        self.assertFalse(
            until_expression(
                remaining_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-first"}}]
                },
                **partial_vars,
            )
        )
        self.assertTrue(
            assertion_passes(
                confirm,
                **partial_vars,
                remaining_storage_volumes={"resources": []},
            )
        )
        self.assertTrue(
            assertion_passes(
                confirm,
                **partial_vars,
                remaining_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-unrelated"}}]
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                confirm,
                **partial_vars,
                remaining_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-first"}}]
                },
            )
        )

    def test_namespace_and_volume_cleanup_are_in_the_always_section(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        block = storage_block(play)
        self.assertEqual(len(block["always"]), 1)
        cleanup = block["always"][0]

        create = task_by_name(play, "Create the storage check namespace")
        self.assertIn(create, block["block"])

        delete = task_by_name(play, "Remove the storage check namespace")
        self.assertIn(delete, cleanup["block"])
        self.assertEqual(delete["kubernetes.core.k8s"]["state"], "absent")
        self.assertEqual(delete["kubernetes.core.k8s"]["kind"], "Namespace")
        self.assertEqual(
            render(delete["kubernetes.core.k8s"]["name"], variables), NAMESPACE
        )

        wait = task_by_name(
            play, "Wait for both recorded storage check PersistentVolumes to be gone"
        )
        self.assertIn(wait, cleanup["always"])
        self.assertEqual(
            wait["kubernetes.core.k8s_info"]["kind"], "PersistentVolume"
        )
        self.assertIn("storage_volume_names", str(wait["until"]))

        confirm = task_by_name(
            play, "Confirm both recorded storage check PersistentVolumes are gone"
        )
        self.assertIn(confirm, cleanup["always"])
        self.assertIn(
            "storage_volume_names", " ".join(assertion_conditions(confirm))
        )

    def test_syntax_check_is_in_the_validate_job_and_docs(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        validate_start = workflow.index("  validate:\n")
        database_start = workflow.index("  database:\n")
        self.assertIn(
            SYNTAX_CHECK_COMMAND, workflow[validate_start:database_start]
        )
        self.assertIn(
            SYNTAX_CHECK_COMMAND,
            [line.strip() for line in VALIDATION_DOC.read_text(encoding="utf-8").splitlines()],
        )


if __name__ == "__main__":
    unittest.main()
