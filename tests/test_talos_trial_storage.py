from __future__ import annotations

import os
import re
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
PLAYBOOK = ROOT / "ansible/playbooks/talos-trial-storage.yml"
WORKFLOW = ROOT / ".github/workflows/validate.yml"
VALIDATION_DOC = ROOT / "docs/validation/README.md"
PLATFORM_REPO = "https://github.com/justin-hayes/alexandria-platform.git"
PLATFORM_COMMIT = "0c8ba7661f9a09dab11e89f9587019b19ddf5feb"
PLATFORM_COMPONENT = "components/local-path-storage"
NAMESPACE = "talos-trial-storage"
AGNHOST_IMAGE = (
    "registry.k8s.io/e2e-test-images/agnhost:2.53@"
    "sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85"
)
SYNTAX_CHECK_COMMAND = (
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/talos-trial-storage.yml"
)


def find_ansible_playbook() -> str:
    found = shutil.which("ansible-playbook")
    if found:
        return found
    sibling = Path(sys.executable).with_name("ansible-playbook")
    if sibling.is_file():
        return str(sibling)
    raise AssertionError(
        "ansible-playbook is required to run Talos trial storage tests"
    )


def load_play() -> dict:
    plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
    return plays[0]


def jinja_environment() -> jinja2.Environment:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.globals["lookup"] = lambda *args, **kwargs: "/test-home"
    environment.tests["match"] = (
        lambda value, pattern: re.match(pattern, str(value)) is not None
    )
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
    variables: dict[str, Any] = {}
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


class TalosTrialStorageTests(unittest.TestCase):
    """Trial local-path storage proves data survives a trial Node restart."""

    def test_playbook_targets_only_the_trial_cluster(self) -> None:
        play = load_play()
        self.assertEqual(play.get("hosts"), "localhost")
        self.assertEqual(play.get("connection"), "local")
        self.assertIs(play.get("gather_facts"), False)

        variables = resolve_variables(play)
        self.assertEqual(variables["kube_context"], "admin@talos-trial")
        self.assertEqual(
            variables["kubeconfig_path"],
            "/test-home/.config/alexandria/talos-trial/kubeconfig",
        )
        self.assertEqual(
            variables["talosconfig_path"],
            "/test-home/.config/alexandria/talos-trial/talosconfig",
        )
        self.assertEqual(variables["local_path_platform_repo"], PLATFORM_REPO)
        self.assertEqual(variables["local_path_platform_commit"], PLATFORM_COMMIT)
        self.assertEqual(
            variables["local_path_component_path"], PLATFORM_COMPONENT
        )

    def test_platform_commit_is_a_full_40_character_sha(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        commit = variables["local_path_platform_commit"]
        self.assertEqual(len(commit), 40)
        self.assertRegex(commit, r"^[0-9a-f]{40}$")
        self.assertEqual(commit, PLATFORM_COMMIT)

        requirement = task_by_name(
            play, "Require a full 40-character lowercase platform commit SHA"
        )
        self.assertTrue(assertion_passes(requirement, **variables))
        self.assertFalse(
            assertion_passes(
                requirement,
                **{**variables, "local_path_platform_commit": commit[:39]},
            )
        )
        self.assertFalse(
            assertion_passes(
                requirement,
                **{**variables, "local_path_platform_commit": commit[:12]},
            )
        )
        self.assertFalse(
            assertion_passes(
                requirement,
                **{**variables, "local_path_platform_commit": commit.upper()},
            )
        )

    def test_fetches_renders_and_applies_the_pinned_component(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        temp_vars = {
            **variables,
            "storage_temp_dir": {"path": "/tmp/trial-platform"},
        }

        clone = task_by_name(play, "Clone the public platform repository")
        clone_argv = render(clone["ansible.builtin.command"]["argv"], temp_vars)
        self.assertIn(PLATFORM_REPO, clone_argv)
        self.assertIs(clone.get("changed_when"), False)

        permissions = task_by_name(
            play, "Restrict the temporary platform directory permissions"
        )
        self.assertEqual(permissions["ansible.builtin.file"]["mode"], "0700")

        checkout = task_by_name(play, "Check out the pinned platform commit")
        checkout_argv = render(checkout["ansible.builtin.command"]["argv"], temp_vars)
        self.assertIn("checkout", checkout_argv)
        self.assertIn(PLATFORM_COMMIT, checkout_argv)

        render_task = task_by_name(
            play, "Render the pinned local-path storage component"
        )
        render_argv = render(
            render_task["ansible.builtin.command"]["argv"], temp_vars
        )
        self.assertEqual(render_argv[:2], ["kubectl", "kustomize"])
        self.assertIn(
            f"/tmp/trial-platform/platform/{PLATFORM_COMPONENT}", render_argv
        )

        apply = task_by_name(
            play, "Apply the pinned local-path storage component to the trial"
        )
        apply_argv = [
            render(item, temp_vars)
            for item in apply["ansible.builtin.command"]["argv"]
        ]
        self.assertEqual(
            apply_argv,
            ["kubectl", "--context", "admin@talos-trial", "apply", "-f", "-"],
        )
        self.assertEqual(
            render(apply["environment"]["KUBECONFIG"], temp_vars),
            variables["kubeconfig_path"],
        )
        self.assertIn(
            "local_path_manifest", apply["ansible.builtin.command"]["stdin"]
        )

    def test_refuses_k3s_ansible_context_before_any_cluster_task(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        pre_tasks = play.get("pre_tasks") or []
        self.assertGreaterEqual(len(pre_tasks), 1)
        self.assertEqual(
            pre_tasks[0].get("name"),
            "Refuse any trial storage context other than admin@talos-trial",
        )
        refusal = task_by_name(
            play, "Refuse any trial storage context other than admin@talos-trial"
        )
        self.assertTrue(assertion_passes(refusal, **variables))
        self.assertFalse(
            assertion_passes(
                refusal, **{**variables, "kube_context": "k3s-ansible"}
            )
        )
        self.assertFalse(
            assertion_passes(
                refusal, **{**variables, "kube_context": "some-other-context"}
            )
        )

    def test_ansible_playbook_refuses_the_k3s_ansible_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            home = work / "home"
            home.mkdir()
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
                    "HOME": str(home),
                    "ANSIBLE_NOCOLOR": "1",
                    "ANSIBLE_RETRY_FILES_ENABLED": "0",
                    "ANSIBLE_LOCAL_TEMP": str(work / "ansible-local"),
                    "ANSIBLE_REMOTE_TEMP": str(work / "ansible-remote"),
                }
            )
            result = subprocess.run(
                [
                    find_ansible_playbook(),
                    "-i",
                    "localhost,",
                    "-c",
                    "local",
                    "-e",
                    "kube_context=k3s-ansible",
                    str(PLAYBOOK),
                ],
                cwd=work,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
                timeout=180,
            )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("only admin@talos-trial is allowed", output)
        self.assertFalse((home / ".config/alexandria/talos-trial").exists())

    def test_refuses_alternative_kubeconfig_and_wrong_server_before_cluster_tasks(
        self,
    ) -> None:
        play = load_play()
        variables = resolve_variables(play)
        pre_tasks = play.get("pre_tasks") or []
        pre_task_names = [task.get("name") for task in pre_tasks]

        path_task = task_by_name(
            play, "Refuse any trial storage kubeconfig other than the fixed trial path"
        )
        self.assertIn(path_task, pre_tasks)
        self.assertTrue(assertion_passes(path_task, **variables))
        for alternative in (
            "/test-home/.kube/config",
            "/tmp/other-kubeconfig",
            "/test-home/.config/alexandria/talos-trial/other-kubeconfig",
        ):
            with self.subTest(alternative=alternative):
                self.assertFalse(
                    assertion_passes(
                        path_task, **{**variables, "kubeconfig_path": alternative}
                    )
                )

        read_task = task_by_name(
            play, "Read the trial storage kubeconfig server for the fixed context"
        )
        self.assertIn(read_task, pre_tasks)
        self.assertIs(read_task.get("changed_when"), False)
        self.assertIs(read_task.get("failed_when"), False)
        argv = [
            render(item, variables)
            for item in read_task["ansible.builtin.command"]["argv"]
        ]
        self.assertEqual(
            argv,
            [
                "kubectl",
                "--kubeconfig",
                variables["kubeconfig_path"],
                "config",
                "view",
                "--minify",
                "--context",
                "admin@talos-trial",
                "-o",
                "jsonpath={.clusters[0].cluster.server}",
            ],
        )
        self.assertNotIn("--raw", argv)

        server_assert = task_by_name(
            play, "Require the trial storage kubeconfig server to be the control plane"
        )
        self.assertIn(server_assert, pre_tasks)
        self.assertTrue(
            assertion_passes(
                server_assert,
                **variables,
                trial_storage_kubeconfig_server={
                    "rc": 0,
                    "stdout": "https://192.168.0.17:6443\n",
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                server_assert,
                **variables,
                trial_storage_kubeconfig_server={
                    "rc": 0,
                    "stdout": "https://192.168.0.18:6443\n",
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                server_assert,
                **variables,
                trial_storage_kubeconfig_server={"rc": 1, "stdout": ""},
            )
        )
        self.assertLess(
            pre_task_names.index(path_task["name"]),
            pre_task_names.index(read_task["name"]),
        )
        self.assertLess(
            pre_task_names.index(read_task["name"]),
            pre_task_names.index(server_assert["name"]),
        )

    def test_ansible_playbook_refuses_an_alternative_kubeconfig(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            home = work / "home"
            home.mkdir()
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
                    "HOME": str(home),
                    "ANSIBLE_NOCOLOR": "1",
                    "ANSIBLE_RETRY_FILES_ENABLED": "0",
                    "ANSIBLE_LOCAL_TEMP": str(work / "ansible-local"),
                    "ANSIBLE_REMOTE_TEMP": str(work / "ansible-remote"),
                }
            )
            result = subprocess.run(
                [
                    find_ansible_playbook(),
                    "-i",
                    "localhost,",
                    "-c",
                    "local",
                    "-e",
                    "kubeconfig_path=/tmp/other-kubeconfig",
                    str(PLAYBOOK),
                ],
                cwd=work,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
                timeout=180,
            )
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("kubeconfig_path", output)
        self.assertIn("only", output)
        self.assertFalse((home / ".config/alexandria/talos-trial").exists())

    def test_claims_are_ten_and_five_gib_on_local_path_read_write_once(
        self,
    ) -> None:
        play = load_play()
        variables = resolve_variables(play)
        claims = variables["storage_claims"]
        self.assertEqual(len(claims), 2)
        self.assertEqual({claim["size"] for claim in claims}, {"10Gi", "5Gi"})
        self.assertEqual(len({claim["name"] for claim in claims}), 2)

        task = task_by_name(play, "Create the trial storage claims")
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

    def test_pod_runs_restricted_agnhost_on_trial02_mounting_both_claims(
        self,
    ) -> None:
        play = load_play()
        variables = resolve_variables(play)
        claims = variables["storage_claims"]

        namespace_task = task_by_name(
            play, "Create the temporary trial storage namespace"
        )
        namespace = render(
            namespace_task["kubernetes.core.k8s"]["definition"], variables
        )
        self.assertEqual(namespace["metadata"]["name"], NAMESPACE)
        self.assertEqual(
            namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"],
            "restricted",
        )

        pod_task = task_by_name(play, "Create the trial storage Pod on trial02")
        pod = render(pod_task["kubernetes.core.k8s"]["definition"], variables)
        self.assertEqual(pod["kind"], "Pod")
        self.assertEqual(pod["metadata"]["namespace"], NAMESPACE)
        self.assertEqual(
            pod["spec"]["nodeSelector"],
            {"kubernetes.io/hostname": "trial02"},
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
            "Remove the trial storage Pod before restarting the trial worker Node",
            "Restart the trial worker Node",
            "Wait for the restarted trial worker Node to become Ready",
            "Recreate the trial storage Pod on trial02 after the restart",
            "Wait for the trial storage Pod to become Ready after the restart",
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

        reboot_task = task_by_name(play, "Restart the trial worker Node")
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
                "192.168.0.18",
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

        read_first = task_by_name(play, "Read the first bound trial storage claim")
        record_first = task_by_name(
            play, "Record the first bound trial storage volume name"
        )
        read_second = task_by_name(play, "Read the second bound trial storage claim")
        record_second = task_by_name(
            play, "Record the second bound trial storage volume name"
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
                    "trial_storage_claim_first": {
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
                    "trial_storage_claim_second": {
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
            play, "Wait for both recorded trial storage PersistentVolumes to be gone"
        )
        until_expression = jinja_environment().compile_expression(wait["until"])
        confirm = task_by_name(
            play, "Confirm both recorded trial storage PersistentVolumes are gone"
        )
        partial_vars = {**variables, "storage_volume_names": ["pv-first"]}
        self.assertTrue(
            until_expression(
                remaining_trial_storage_volumes={"resources": []}, **partial_vars
            )
        )
        self.assertTrue(
            until_expression(
                remaining_trial_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-unrelated"}}]
                },
                **partial_vars,
            )
        )
        self.assertFalse(
            until_expression(
                remaining_trial_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-first"}}]
                },
                **partial_vars,
            )
        )
        self.assertTrue(
            assertion_passes(
                confirm,
                **partial_vars,
                remaining_trial_storage_volumes={"resources": []},
            )
        )
        self.assertTrue(
            assertion_passes(
                confirm,
                **partial_vars,
                remaining_trial_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-unrelated"}}]
                },
            )
        )
        self.assertFalse(
            assertion_passes(
                confirm,
                **partial_vars,
                remaining_trial_storage_volumes={
                    "resources": [{"metadata": {"name": "pv-first"}}]
                },
            )
        )

    def test_namespace_and_volume_cleanup_are_in_the_always_section(self) -> None:
        play = load_play()
        variables = resolve_variables(play)
        block = storage_block(play)
        self.assertIn("always", block)
        outer_always = block["always"]
        self.assertEqual(len(outer_always), 1)
        outer_cleanup = outer_always[0]
        self.assertIn("block", outer_cleanup)
        self.assertIn("always", outer_cleanup)

        create = task_by_name(
            play, "Create the temporary trial storage namespace"
        )
        self.assertIn(create, block["block"])

        inner_cleanup = outer_cleanup["block"][0]
        self.assertIn("block", inner_cleanup)
        self.assertIn("always", inner_cleanup)

        delete = task_by_name(
            play, "Remove the temporary trial storage namespace"
        )
        self.assertIn(delete, inner_cleanup["block"])
        self.assertEqual(delete["kubernetes.core.k8s"]["state"], "absent")
        self.assertEqual(delete["kubernetes.core.k8s"]["kind"], "Namespace")
        self.assertEqual(
            render(delete["kubernetes.core.k8s"]["name"], variables), NAMESPACE
        )

        wait = task_by_name(
            play, "Wait for both recorded trial storage PersistentVolumes to be gone"
        )
        self.assertIn(wait, inner_cleanup["always"])
        self.assertEqual(
            wait["kubernetes.core.k8s_info"]["kind"], "PersistentVolume"
        )
        self.assertIn("storage_volume_names", str(wait["until"]))

        confirm = task_by_name(
            play, "Confirm both recorded trial storage PersistentVolumes are gone"
        )
        self.assertIn(confirm, inner_cleanup["always"])
        self.assertIn(
            "storage_volume_names", " ".join(assertion_conditions(confirm))
        )

        remove_temp = task_by_name(
            play, "Remove the temporary platform checkout"
        )
        self.assertIn(remove_temp, outer_cleanup["always"])
        self.assertEqual(remove_temp["ansible.builtin.file"]["state"], "absent")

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
