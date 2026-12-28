from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs/platform"
SPECIFICATION = ROOT / "docs/spec/k3s-platform.md"
VALIDATOR = ROOT / "scripts/validate_repository.py"

REQUIRED_RUNBOOKS = (
    "rollback-or-rebuild.md",
    "rebuild-from-empty-nodes.md",
    "break-glass-argocd-port-forward.md",
    "rotate-bootstrap-credentials.md",
    "return-to-git.md",
    "desec-token.md",
    "tailnet-policy.md",
    "private-dns-split.md",
    "tailnet-routing.md",
    "readonly-credential.md",
    "switch-to-talos.md",
    "update-talos-nodes.md",
)
EXISTING_DOCUMENTS = ("recovery-bundle.md", "github-app.md", "argocd-oauth-app.md")
REQUIRED_SECTIONS = (
    "## Prerequisites",
    "## Authoritative inputs",
    "## Commands",
    "## Expected results",
    "## Hard stops",
    "## Rollback or rebuild",
    "## Retained evidence",
)
REQUIREMENTS = ("BOOT-07", "BOOT-08", "ACCESS-06", "LIFE-05", "LIFE-06", "LIFE-11")
RUNBOOK_REQUIREMENTS = {
    "rollback-or-rebuild.md": (
        "BOOT-07",
        "BOOT-08",
        "LIFE-05",
        "LIFE-06",
        "LIFE-11",
    ),
    "rebuild-from-empty-nodes.md": (
        "BOOT-07",
        "BOOT-08",
        "LIFE-05",
        "LIFE-06",
        "LIFE-09",
        "LIFE-11",
    ),
    "break-glass-argocd-port-forward.md": ("ACCESS-06", "LIFE-11"),
    "rotate-bootstrap-credentials.md": (
        "ACCESS-09",
        "SECRET-07",
        "LIFE-08",
        "LIFE-11",
    ),
    "return-to-git.md": (
        "BOOT-08",
        "LIFE-05",
        "LIFE-06",
        "LIFE-11",
    ),
    "desec-token.md": (
        "EDGE-07",
        "EDGE-08",
        "EDGE-09",
        "LIFE-11",
    ),
    "tailnet-policy.md": (
        "EDGE-01",
        "EDGE-05",
        "EDGE-09",
        "LIFE-11",
    ),
    "private-dns-split.md": (
        "EDGE-04",
        "EDGE-05",
        "LIFE-02",
        "LIFE-11",
    ),
    "tailnet-routing.md": (
        "EDGE-01",
        "EDGE-02",
        "EDGE-03",
        "NET-08",
        "LIFE-11",
    ),
    "readonly-credential.md": ("ACCESS-07", "ACCESS-08", "LIFE-11"),
    "switch-to-talos.md": ("LIFE-04", "LIFE-05", "LIFE-08", "LIFE-11"),
    "update-talos-nodes.md": ("LIFE-02", "LIFE-05", "LIFE-10", "LIFE-11"),
}
EXPECTED_REFERENCES = {
    "scripts/recovery_bundle.py",
    "scripts/verify_platform.py",
    "scripts/validate_repository.py",
    "scripts/setup-bitwarden-authority.sh",
    "ansible/playbooks/storage-restart-check.yml",
    "scripts/talos_config.py",
    "ansible/playbooks/site.yml",
    "ansible/playbooks/bootstrap-network.yml",
    "ansible/playbooks/bootstrap-argocd.yml",
    "ansible/playbooks/bootstrap-credentials.yml",
}
REFERENCE_PATTERN = re.compile(
    r"(?:ansible/)?playbooks/[A-Za-z0-9_./-]+\.yml"
    r"|scripts/[A-Za-z0-9_.-]+\.(?:py|sh)"
)
SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")
BLOCK_START = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|#|\||>)")


def sentence_units(text: str) -> list[str]:
    """Split Markdown prose into sentence-sized units, keeping list items apart."""
    blocks: list[str] = []
    current: list[str] = []
    in_fence = False

    def flush() -> None:
        if current:
            blocks.append(re.sub(r"\s+", " ", " ".join(current)).strip())
            current.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            in_fence = not in_fence
            continue
        if in_fence:
            flush()
            if stripped:
                blocks.append(stripped)
            continue
        if not stripped:
            flush()
            continue
        if BLOCK_START.match(line):
            flush()
            current.append(stripped)
        else:
            current.append(stripped)
    flush()
    units: list[str] = []
    for block in blocks:
        units.extend(part.strip() for part in SENTENCE_BOUNDARY.split(block) if part.strip())
    return units


def normalize_reference(reference: str) -> str:
    if reference.startswith("playbooks/"):
        return f"ansible/{reference}"
    return reference


def bash_blocks(text: str) -> list[str]:
    return re.findall(r"^ *```bash\n(.*?)^ *```", text, re.DOTALL | re.MULTILINE)


def one_block(text: str, marker: str) -> str:
    found = [block for block in bash_blocks(text) if marker in block]
    if len(found) != 1:
        raise AssertionError(f"expected one block with {marker!r}, found {len(found)}")
    return found[0]


def node_addresses(module: str) -> set[str]:
    return {
        f'module.{module}["{node}"].proxmox_virtual_environment_vm.vm'
        for node in ("node01", "node02", "node03")
    }


# A plan file holds the arguments it was planned with, so a test can tell which
# plan was shown or applied. `show -json` answers with the test's recorded plan.
TOFU_STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$1" in
  plan)
    [ -z "${FAIL_PLAN:-}" ] || exit 1
    for argument in "$@"; do
      case "$argument" in -out=*) printf '%s\\n' "$*" > "${argument#-out=}" ;; esac
    done ;;
  show)
    [ -z "${FAIL_SHOW:-}" ] || exit 1
    plan="${@: -1}"
    [ -f "$plan" ] || exit 1
    if [ "$2" = -json ]; then cat "$PLAN_JSON"; else cat "$plan"; fi ;;
  apply)
    [ -f "$2" ] || exit 1
    echo "applied: $(cat "$2")" >> "$STUB_LOG" ;;
esac
"""


class BlockRunner(unittest.TestCase):
    """Run a runbook's shell blocks with stubbed tools and a throwaway HOME."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        work = Path(directory.name)
        self.home = work / "home"
        self.repo = work / "repo"
        self.stubs = work / "stubs"
        self.log = work / "stub.log"
        self.plan_json = work / "plan.json"
        for path in (self.home, self.repo / "tofu", self.stubs):
            path.mkdir(parents=True)
        self.log.touch()
        self.set_plan()
        self.stub("tofu", TOFU_STUB)

    def stub(self, name: str, script: str) -> None:
        path = self.stubs / name
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)

    def set_plan(self, *changes: dict) -> None:
        self.plan_json.write_text(
            json.dumps({"format_version": "1.2", "resource_changes": list(changes)}),
            encoding="utf-8",
        )

    def run_blocks(
        self, *blocks: str, stdin: str = "", **env: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "--norc", "-c", "\n".join(blocks)],
            cwd=self.repo,
            env={
                "PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}",
                "HOME": str(self.home),
                "STUB_LOG": str(self.log),
                "PLAN_JSON": str(self.plan_json),
                **env,
            },
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
            # Without a controlling terminal, prompts read standard input.
            start_new_session=True,
        )


def change(
    address: str,
    before: dict,
    after: dict,
    unknown: dict | None = None,
    actions: tuple[str, ...] = ("update",),
) -> dict:
    return {
        "address": address,
        "change": {
            "actions": list(actions),
            "before": before,
            "after": after,
            "after_unknown": unknown or {},
        },
    }


class PlanChangesTests(BlockRunner):
    ADDRESS = 'module.vm["node01"].proxmox_virtual_environment_vm.vm'
    RUNNING = {
        "disk": [{"size": 32, "interface": "scsi0"}],
        "network_device": [{"bridge": "vmbr0", "firewall": False}],
        "ipv4_addresses": [["192.0.2.1"]],
        "started": True,
        "on_boot": True,
    }

    def setUp(self) -> None:
        super().setUp()
        text = (DOCS / "switch-to-talos.md").read_text(encoding="utf-8")
        self.helper = one_block(text, "plan_changes() {")
        self.scratch = self.home / ".cache/scratch/switch-to-talos"
        self.scratch.mkdir(parents=True, mode=0o700)

    def review(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run_blocks(
            self.helper, "cd tofu", "plan_changes none -var running_nodes=none", **env
        )

    def stopped(self, **changed: object) -> dict:
        after = {**self.RUNNING, "started": False, "on_boot": False, **changed}
        del after["ipv4_addresses"]
        return change(self.ADDRESS, self.RUNNING, after, {"ipv4_addresses": True})

    def test_no_changes_is_said_explicitly(self) -> None:
        self.set_plan(change(self.ADDRESS, self.RUNNING, self.RUNNING, actions=("no-op",)))
        result = self.review()
        self.assertEqual((result.returncode, result.stdout), (0, "no changes\n"))

    def test_a_stop_names_its_attributes_and_the_computed_ones(self) -> None:
        self.set_plan(self.stopped())
        result = self.review()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            f"update {self.ADDRESS} changes: on_boot=false started=false"
            " computed: ipv4_addresses\n",
        )

    def test_a_disk_or_network_change_at_an_allowed_address_says_stop(self) -> None:
        for name, changed in (
            ("disk.0.size", {"disk": [{"size": 64, "interface": "scsi0"}]}),
            ("disk.0.interface", {"disk": [{"size": 32}]}),
            (
                "network_device.0.firewall",
                {"network_device": [{"bridge": "vmbr0", "firewall": True}]},
            ),
        ):
            with self.subTest(name):
                self.set_plan(self.stopped(**changed))
                line = self.review().stdout
                self.assertTrue(line.startswith("STOP update "), line)
                self.assertIn(f" {name}", line)

    def test_an_action_other_than_update_says_stop(self) -> None:
        for actions, before, after in (
            (("delete", "create"), self.RUNNING, self.RUNNING),
            (("create",), None, self.RUNNING),
            (("delete",), self.RUNNING, None),
        ):
            with self.subTest(actions):
                self.set_plan(change(self.ADDRESS, before, after, actions=actions))
                line = self.review().stdout
                self.assertTrue(line.startswith(f"STOP {','.join(actions)} "), line)

    def test_an_unreadable_plan_is_not_an_empty_one(self) -> None:
        for name, env, answer in (
            ("tofu show fails", {"FAIL_SHOW": "1"}, None),
            ("tofu show prints nothing", {}, ""),
            ("tofu show prints no plan", {}, "{}"),
            ("tofu show prints no JSON", {}, "Error: nope"),
        ):
            with self.subTest(name):
                self.set_plan()
                if answer is not None:
                    self.plan_json.write_text(answer, encoding="utf-8")
                result = self.review(**env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "STOP: no plan to review\n")

    def test_a_failed_plan_leaves_no_old_plan_to_show_or_apply(self) -> None:
        old = self.scratch / "none.plan"
        old.write_text("old\n", encoding="utf-8")
        result = self.review(FAIL_PLAN="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "STOP: no plan to review\n")
        self.assertFalse(old.exists())
        self.assertNotIn("show", self.log.read_text(encoding="utf-8"))


class SwitchStepTests(BlockRunner):
    @classmethod
    def setUpClass(cls) -> None:
        text = (DOCS / "switch-to-talos.md").read_text(encoding="utf-8")
        cls.text = text
        commands, back = text.split("## Rollback or rebuild")
        cls.steps = {
            part.split(".", 1)[0]: part for part in commands.split("\n### ")[1:]
        }
        cls.back = dict(enumerate(re.split(r"\n\*\*\d\. ", back)[1:], start=1))

    def test_every_opentofu_step_shows_its_own_plan_and_lists_its_own_set(self) -> None:
        k3s, talos = node_addresses("vm"), node_addresses("talos_vm")
        steps = (
            (self.steps["1"], "before", None, set()),
            (self.steps["3"], "none", "none", k3s),
            (self.steps["4"], "talos", None, talos),
            (self.steps["9"], "after", None, set()),
            (self.back[1], "back-none", "none", k3s | talos),
            (self.back[2], "back-k3s", "k3s", k3s),
            (self.back[3], "back-check", None, set()),
        )
        helper = one_block(self.text, "plan_changes() {")
        scratch = self.home / ".cache/scratch/switch-to-talos"
        scratch.mkdir(parents=True, mode=0o700)
        planned = []
        for section, name, running, allowed in steps:
            with self.subTest(name):
                parts = section.split("```")
                index = next(
                    index
                    for index, part in enumerate(parts)
                    if index % 2 and re.search(r"^plan_changes ", part, re.MULTILINE)
                )
                block = parts[index].removeprefix("bash\n")
                prose = re.sub(r"\s+", " ", parts[index + 1])
                self.assertIn("may contain only", prose)
                self.assertIn("Stop otherwise", prose)
                self.assertEqual(set(re.findall(r"`(module\.[^`]+)`", prose)), allowed)
                self.assertNotIn("tofu apply", block)

                self.log.write_text("", encoding="utf-8")
                applies = [b for b in bash_blocks(section) if "tofu apply" in b]
                result = self.run_blocks(helper, block, *applies)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("no changes", result.stdout)
                variable = f"-var running_nodes={running} " if running else ""
                plan = f"plan {variable}-out={scratch}/{name}.plan"
                log = self.log.read_text(encoding="utf-8").splitlines()
                self.assertEqual([x for x in log if x.startswith("plan ")], [plan])
                self.assertEqual(
                    [x for x in log if x.startswith("applied:")],
                    [f"applied: {plan}"] if allowed else [],
                )
                planned.append(name)
        # The rehearsal plans a change of both sets and has its own test.
        self.assertEqual(
            sorted([*planned, "rehearsal"]),
            sorted(re.findall(r"^plan_changes ([\w-]+)", self.text, re.MULTILINE)),
        )
        self.assertEqual(self.text.count("tofu plan "), 1, "only plan_changes plans")

    def test_the_switch_plan_is_rehearsed_and_can_never_be_applied(self) -> None:
        step = self.steps["1"]
        block = one_block(step, "plan_changes rehearsal")
        before = one_block(step, "plan_changes before")
        self.assertLess(self.text.index(before), self.text.index(block))
        self.assertLess(
            self.text.index(block), self.text.index("gh pr merge switch/talos-current")
        )

        scratch = self.home / ".cache/scratch/switch-to-talos"
        scratch.mkdir(parents=True, mode=0o700)
        helper = one_block(self.text, "plan_changes() {")
        result = self.run_blocks(helper, "cd tofu", block)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            [x for x in log if x.startswith("plan ")],
            [f"plan -var running_nodes=talos -out={scratch}/rehearsal.plan"],
        )
        self.assertFalse((scratch / "rehearsal.plan").exists())
        for line in self.text.splitlines():
            if "tofu apply" in line:
                self.assertNotIn("rehearsal", line)

        prose = re.sub(r"\s+", " ", step.split(block)[1].split("```")[1])
        self.assertEqual(
            set(re.findall(r"`(module\.[^`]+)`", prose)),
            node_addresses("vm") | node_addresses("talos_vm"),
        )
        for sentence in (
            "exactly six lines, each an `update` without `STOP`",
            "`on_boot=false started=false`",
            "`on_boot=true started=true`",
            "After any `STOP`, do not go on",
            "nothing has changed yet",
        ):
            self.assertIn(sentence, prose)
        intro = re.sub(r"\s+", " ", step.split(block)[0].split("```")[-2])
        self.assertIn("changes both sets at once and is never applied", intro)

    def test_the_addresses_are_checked_silent_before_the_next_vms_start(self) -> None:
        self.stub("sudo", '#!/usr/bin/env bash\nexec "$@"\n')
        self.stub(
            "ping", '#!/usr/bin/env bash\n[[ " ${ANSWERS:-} " == *" ${@: -1} "* ]]\n'
        )
        self.stub(
            "ip",
            "#!/usr/bin/env bash\n"
            'echo "ip $*" >> "$STUB_LOG"\n'
            'if [ "$2" = show ] && [[ " ${HELD:-} " == *" $4 "* ]]; then\n'
            "  echo 'dev eth0 lladdr 02:00:00:00:00:01 STALE'\n"
            "fi\n",
        )
        for name, section in (("switch", self.steps["3"]), ("back", self.back[1])):
            block = one_block(section, "ip neigh")
            with self.subTest(name):
                silent = self.run_blocks(block)
                self.assertNotIn("STOP", silent.stdout)
                for address in ("192.168.0.10", "192.168.0.11", "192.168.0.12"):
                    self.assertIn(
                        f"ip neigh flush to {address}",
                        self.log.read_text(encoding="utf-8"),
                    )
                    for variable in ("ANSWERS", "HELD"):
                        found = self.run_blocks(block, **{variable: address})
                        self.assertIn(f"STOP: {address}", found.stdout, variable)
            flat = re.sub(r"\s+", " ", section)
            self.assertIn("`qm list` shows all six Node VMs `stopped`", flat, name)
        flat = re.sub(r"\s+", " ", self.back[1])
        self.assertIn("each only to stop it (`started=false`, `on_boot=false`)", flat)

    def versions(self, block: str, nodes: str, **env: str) -> str:
        variables = self.repo / "ansible/group_vars/all/vars.yml"
        variables.parent.mkdir(parents=True, exist_ok=True)
        variables.write_text("talos_version: 1.2.3\nkubernetes_version: 4.5.6\n")
        (self.home / ".cache/scratch/switch-to-talos").mkdir(
            parents=True, exist_ok=True
        )
        self.stub(
            "kubectl",
            '#!/usr/bin/env bash\nprintf %s "$NODES"\n[ -z "${FAIL_KUBECTL:-}" ]\n',
        )
        return self.run_blocks(block, NODES=nodes, **env).stdout

    def test_the_switch_starts_only_at_the_pinned_kubernetes_version(self) -> None:
        block = one_block(self.steps["1"], "kubeletVersion")
        same = "v4.5.6+k3s1\n" * 3
        self.assertNotIn("STOP", self.versions(block, same))
        for name, nodes in (
            ("older", "v4.5.6+k3s1\nv4.5.5+k3s1\nv4.5.6+k3s1\n"),
            ("longer", "v4.5.60+k3s1\n" * 3),
            ("two Nodes", "v4.5.6+k3s1\n" * 2),
            ("no answer", ""),
        ):
            with self.subTest(name):
                self.assertIn("STOP", self.versions(block, nodes))

    def test_the_switch_records_the_versions_that_ran(self) -> None:
        block = one_block(self.steps["9"], "osImage")

        def nodes(*rows: tuple[str, str]) -> str:
            return "".join(
                f"node0{number} {image} {kubelet}\n"
                for number, (image, kubelet) in enumerate(rows, start=1)
            )

        good = ("Talos (v1.2.3)", "v4.5.6")
        output = self.versions(block, nodes(good, good, good))
        self.assertNotIn("STOP", output)
        record = self.home / ".cache/scratch/switch-to-talos/versions"
        self.assertEqual(record.read_text(), nodes(good, good, good))
        for name, answer in (
            ("Talos", nodes(good, ("Talos (v1.2.4)", "v4.5.6"), good)),
            ("Kubernetes", nodes(good, good, ("Talos (v1.2.3)", "v4.5.7"))),
            ("not Talos", nodes(good, ("Debian GNU/Linux 13", "v4.5.6"), good)),
            ("two Nodes", nodes(good, good)),
            ("no answer", ""),
        ):
            with self.subTest(name):
                self.assertIn("STOP", self.versions(block, answer))
        self.assertIn("versions", self.text.split("## Retained evidence")[1])

    def test_the_proxmox_token_is_read_hidden_and_never_typed_into_a_command(
        self,
    ) -> None:
        for name in (
            "switch-to-talos.md",
            "update-talos-nodes.md",
            "rebuild-from-empty-nodes.md",
        ):
            text = (DOCS / name).read_text(encoding="utf-8")
            with self.subTest(name):
                block = one_block(text, "PROXMOX_VE_API_TOKEN")
                self.assertEqual(len(block.strip().splitlines()), 1, "run it alone")
                self.assertIn("read -rs", block)
                result = self.run_blocks(
                    block,
                    "bash -c 'echo \"length ${#PROXMOX_VE_API_TOKEN}\"'",
                    stdin="throwaway-token\n",
                )
                self.assertIn("length 15", result.stdout)
                self.assertNotIn("throwaway-token", result.stdout + result.stderr)
                for command in bash_blocks(text):
                    self.assertNotIn("PROXMOX_VE_API_TOKEN=", command)


class NodeRebuildPlanTests(BlockRunner):
    def test_the_plan_stays_in_owner_only_scratch_and_is_never_stale(self) -> None:
        text = (DOCS / "update-talos-nodes.md").read_text(encoding="utf-8")
        plan = one_block(text, "tofu plan -replace")
        apply = one_block(text, "tofu apply")
        self.stub("ansible-playbook", "#!/usr/bin/env bash\n")
        (self.repo / "ansible").mkdir()
        saved = self.home / ".cache/scratch/node-rebuild/node.plan"

        result = self.run_blocks(plan)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-replace=module.talos_vm", result.stdout)
        self.assertEqual(saved.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list((self.repo / "tofu").iterdir()), [])

        self.log.write_text("", encoding="utf-8")
        result = self.run_blocks(plan, FAIL_PLAN="1")
        self.assertFalse(saved.exists())
        self.assertNotIn("show", self.log.read_text(encoding="utf-8"))
        self.assertNotEqual(self.run_blocks(apply).returncode, 0)

        self.run_blocks(plan)
        self.log.write_text("", encoding="utf-8")
        self.assertEqual(self.run_blocks(apply).returncode, 0)
        self.assertIn(f"apply {saved}", self.log.read_text(encoding="utf-8"))
        self.assertFalse(saved.exists())


class TalosSecretCheckTests(BlockRunner):
    """The real ansible-vault and talosctl, with throwaway secrets and Vault."""

    PASSPHRASE = "throwaway-passphrase"

    @classmethod
    def setUpClass(cls) -> None:
        cls.talosctl = shutil.which("talosctl")
        if cls.talosctl is None or shutil.which("ansible-vault") is None:
            raise AssertionError("talosctl 1.15.0 and ansible-vault must be on PATH")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secrets.yaml"
            subprocess.run(
                [cls.talosctl, "gen", "secrets", "-o", str(path)],
                check=True,
                capture_output=True,
                timeout=120,
            )
            cls.secrets = path.read_text(encoding="utf-8")

        def leaves(value: object):
            if isinstance(value, dict):
                for item in value.values():
                    yield from leaves(item)
            elif isinstance(value, str):
                yield value

        cls.values = [x for x in leaves(yaml.safe_load(cls.secrets)) if len(x) >= 16]

    def setUp(self) -> None:
        super().setUp()
        text = (DOCS / "switch-to-talos.md").read_text(encoding="utf-8")
        step = text.split("\n### 2.")[1].split("\n### ")[0]
        self.assertLess(
            step.index("recovery_bundle.py restore"), step.index("talos_config.py")
        )
        self.block = one_block(step, "talos_config.py")
        (self.repo / "scripts").symlink_to(ROOT / "scripts")
        self.temporary = self.home / "tmp"
        self.scratch = self.home / ".cache/scratch/switch-to-talos"
        for path in (self.temporary, self.scratch):
            path.mkdir(parents=True, mode=0o700)

    def check(
        self, content: str, passphrase: str = PASSPHRASE
    ) -> subprocess.CompletedProcess[str]:
        vault = self.repo / "ansible/group_vars/all/vault.yml"
        vault.parent.mkdir(parents=True, exist_ok=True)
        # The passphrase and the content reach ansible-vault through pipes, so
        # neither is ever stored in clear text.
        reader, writer = os.pipe()
        try:
            with os.fdopen(writer, "w", encoding="utf-8") as pipe:
                pipe.write(self.PASSPHRASE)
            subprocess.run(
                [
                    "ansible-vault",
                    "encrypt",
                    "--vault-password-file",
                    f"/dev/fd/{reader}",
                    "--output",
                    vault,
                    "-",
                ],
                env={**os.environ, "HOME": str(self.home)},
                input=content,
                pass_fds=(reader,),
                check=True,
                capture_output=True,
                text=True,
            )
        finally:
            os.close(reader)
        self.assertTrue(
            vault.read_text(encoding="utf-8").startswith("$ANSIBLE_VAULT;")
        )
        result = self.run_blocks(
            self.block, stdin=f"{passphrase}\n", TMPDIR=str(self.temporary)
        )
        output = result.stdout + result.stderr
        for value in self.values:
            self.assertFalse(value in output, "a secret was printed")
        self.assertEqual(list(self.scratch.iterdir()), [])
        for path in self.home.rglob("*"):
            if path.is_file():
                left = path.read_bytes()
                self.assertFalse(
                    any(value.encode() in left for value in self.values), path
                )
        return result

    def vault(self, secrets: str) -> str:
        return yaml.safe_dump({"vault_talos_secrets": secrets})

    def assert_stop(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertIn("STOP: the Talos secrets", result.stdout)
        self.assertNotIn("Talos secrets: valid", result.stdout)

    def test_restored_secrets_that_make_a_valid_configuration_pass(self) -> None:
        result = self.check(self.vault(self.secrets))
        self.assertIn("Talos secrets: valid", result.stdout, result.stderr)
        self.assertNotIn("STOP", result.stdout)

    def test_bad_restored_secrets_stop(self) -> None:
        incomplete = yaml.safe_load(self.secrets)
        del incomplete["certs"]["etcd"]
        first = self.values[0]
        for name, content in (
            ("no entry", "other: value\n"),
            ("empty entry", "vault_talos_secrets:\n"),
            ("incomplete", self.vault(yaml.safe_dump(incomplete))),
            ("not secrets", self.vault(first)),
            ("broken YAML", f"vault_talos_secrets: '{first}\n"),
        ):
            with self.subTest(name):
                self.assert_stop(self.check(content))
        with self.subTest("wrong passphrase"):
            self.assert_stop(self.check(self.vault(self.secrets), "wrong"))

    def test_a_configuration_that_does_not_validate_stops(self) -> None:
        for node in ("node01", "node02", "node03"):
            with self.subTest(node):
                self.stub(
                    "talosctl",
                    "#!/usr/bin/env bash\n"
                    f'if [ "$1" = validate ] && [[ "$*" == */{node}.yaml ]]; then\n'
                    '  cat "${@: -1}"; exit 1\n'
                    "fi\n"
                    f'exec {self.talosctl} "$@"\n',
                )
                self.assert_stop(self.check(self.vault(self.secrets)))


class PlatformRunbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runbook_texts = {
            name: (DOCS / name).read_text(encoding="utf-8")
            for name in REQUIRED_RUNBOOKS
        }
        cls.document_texts = {
            name: (DOCS / name).read_text(encoding="utf-8")
            for name in (*REQUIRED_RUNBOOKS, *EXISTING_DOCUMENTS)
        }
        cls.text = "\n".join(cls.runbook_texts.values())
        cls.specification = SPECIFICATION.read_text(encoding="utf-8")

    def test_rebuild_lists_the_python_packages_and_rollback_links_to_it(self) -> None:
        def prerequisites(name: str) -> str:
            return self.runbook_texts[name].split("## Prerequisites")[1].split("\n## ")[0]

        rebuild = prerequisites("rebuild-from-empty-nodes.md")
        for package in (
            "kubernetes==32.0.1",
            "ansible-core==2.19.2",
            "netaddr==1.3.0",
        ):
            self.assertIn(package, rebuild)
        self.assertIn(
            "(rebuild-from-empty-nodes.md#prerequisites)",
            prerequisites("rollback-or-rebuild.md"),
        )

    def test_required_runbooks_and_existing_documents_exist(self) -> None:
        for name in (*REQUIRED_RUNBOOKS, *EXISTING_DOCUMENTS):
            self.assertTrue((DOCS / name).is_file(), f"docs/platform/{name} is missing")

    def test_each_runbook_has_the_life_11_sections_in_order(self) -> None:
        for name, text in self.runbook_texts.items():
            positions = []
            for section in REQUIRED_SECTIONS:
                self.assertEqual(
                    text.count(section),
                    1,
                    f"docs/platform/{name} must contain exactly one {section!r} heading",
                )
                positions.append(text.index(section))
            self.assertEqual(
                positions,
                sorted(positions),
                f"docs/platform/{name} sections are out of order",
            )

    def test_every_requirement_is_traced(self) -> None:
        for name, requirements in RUNBOOK_REQUIREMENTS.items():
            for requirement in requirements:
                self.assertIn(
                    requirement,
                    self.runbook_texts[name],
                    f"{requirement} must appear in docs/platform/{name}",
                )
        for requirement in REQUIREMENTS:
            self.assertIn(
                requirement,
                self.text,
                f"{requirement} must appear in a platform runbook",
            )

    def test_every_requirement_is_in_the_specification(self) -> None:
        for requirement in REQUIREMENTS:
            self.assertIn(
                requirement,
                self.specification,
                f"{requirement} must appear in docs/spec/k3s-platform.md",
            )

    def test_every_named_script_and_playbook_exists(self) -> None:
        found = {
            normalize_reference(match.group(0))
            for match in REFERENCE_PATTERN.finditer(self.text)
        }
        self.assertTrue(EXPECTED_REFERENCES.issubset(found), EXPECTED_REFERENCES - found)
        for reference in sorted(found):
            self.assertTrue(
                (ROOT / reference).is_file(),
                f"runbook names {reference}, which does not exist",
            )

    def test_talos_trial_evidence_records_limitations_removal_and_sanitized_details(
        self,
    ) -> None:
        report = (
            ROOT / "docs/evidence/platform/2026-12-27-talos-trial.md"
        ).read_text(encoding="utf-8")
        gates = (
            ROOT / "docs/evidence/platform/20261227T164654Z-gates.md"
        ).read_text(encoding="utf-8")
        flat = re.sub(r"\s+", " ", report)
        for expected in (
            "https://github.com/justin-hayes/alexandria-infra/blob/"
            "1e096ad20cd6a221572513b096f81b68688516cb/docs/platform/talos-trial.md",
            "Live trial proof was at `b59520234887b89d91dd4d2060b52499c475316c`",
            "merging main (`c506dc2`)",
            "`cilium-healthy` gate also require the Gateway ALPN/appProtocol Cilium settings added by #187",
            "covered by unit tests and fixtures only and was not exercised live",
            "All five conditions PASS for the historical trial revision",
            "no trial rerun was performed",
            "earlier #249 recreates lacked separately recorded pre-start memory checks",
            "#250 rebuild memory check passed",
            "Proxmox per-VM NIC firewall was added to `tofu/modules/talos-vm`",
            "Proxmox datacenter firewall must be enabled as a host prerequisite",
            "covered by module tests but was not live-verified",
            "Removal: completed 2026-12-27 under #251",
            "Proxmox lists no `trial01` or `trial02` VM and no nocloud image",
            "`vault_talos_trial_secrets` was removed from Ansible Vault",
            "`~/.config/alexandria/talos-trial/` including the original copy is gone",
            "new recovery bundle was created and verified (`10 files`; restores without `vault_talos_trial_secrets`)",
            "older bundles were retained per #251",
        ):
            self.assertIn(expected, flat)
        self.assertNotIn("Removal: pending", report)
        for text in (report, gates):
            self.assertNotIn("192.168.0.189", text)
            self.assertNotIn("/srv/alexandria-recovery", text)
            self.assertNotIn("answers required", text)
            self.assertNotIn("forbidden ports 10250", text)
            self.assertIn("node-firewall", text)
        self.assertNotIn("Component pin Argo CD", gates)

    def test_runbooks_link_existing_platform_documents(self) -> None:
        self.assertIn("docs/platform/recovery-bundle.md", self.text)
        self.assertIn("docs/platform/github-app.md", self.text)
        rotate = self.runbook_texts["rotate-bootstrap-credentials.md"]
        self.assertIn("docs/platform/recovery-bundle.md", rotate)
        self.assertIn("docs/platform/github-app.md", rotate)

    def test_rebuild_runbook_names_the_restore_and_rebuild_commands(self) -> None:
        rebuild = self.runbook_texts["rebuild-from-empty-nodes.md"]
        for expected in (
            "scripts/recovery_bundle.py restore --to",
            "/srv/alexandria-recovery",
            "playbooks/site.yml --limit localhost",
            "playbooks/storage-restart-check.yml",
            "BootstrapReady",
        ):
            self.assertIn(expected, rebuild)

    def test_rebuild_restores_state_before_conditional_opentofu(self) -> None:
        rebuild = self.runbook_texts["rebuild-from-empty-nodes.md"]
        self.assertNotIn("with OpenTofu as in `docs/spec/build-spec.md` first", rebuild)
        self.assertLess(
            rebuild.index("scripts/recovery_bundle.py restore --to"),
            rebuild.index("plan_changes rebuild"),
        )
        for expected in (
            'module.talos_vm["node01"]',
            'module.talos_vm["node02"]',
            'module.talos_vm["node03"]',
            'module.standalone_vm["db01"]',
            'module.standalone_vm["obj01"]',
        ):
            self.assertIn(expected, rebuild)

    def test_synology_snapshot_requirement_is_documented(self) -> None:
        recovery = self.document_texts["recovery-bundle.md"]
        for expected in (
            "Snapshot Replication",
            "LIFE-08",
            "ten transaction",
            "twelve monthly",
            "does not satisfy",
            "docs/evidence/platform/",
        ):
            self.assertIn(expected, recovery)
        for name in (
            "rebuild-from-empty-nodes.md",
            "rollback-or-rebuild.md",
            "rotate-bootstrap-credentials.md",
            "return-to-git.md",
        ):
            self.assertIn("recovery-bundle.md", self.runbook_texts[name])
            self.assertIn("LIFE-08", self.runbook_texts[name])

    def test_script_commands_run_from_the_repository_root(self) -> None:
        fence = re.compile(r"```bash\n(.*?)```", re.DOTALL)
        canonical_root = "/home/justin/Code/alexandria-infra"
        for name, text in self.document_texts.items():
            cwd = canonical_root
            for block in fence.findall(text):
                for line in block.splitlines():
                    command = line.strip()
                    if command.startswith("cd "):
                        target = command[3:].strip()
                        cwd = posixpath.normpath(
                            target if target.startswith("/") else posixpath.join(cwd, target)
                        )
                    elif "python3 scripts/" in command:
                        self.assertEqual(
                            cwd,
                            canonical_root,
                            f"docs/platform/{name} runs {command!r} from {cwd}, not the repository root",
                        )

    def test_rotate_bundles_before_revoking_old_credentials(self) -> None:
        rotate = self.runbook_texts["rotate-bootstrap-credentials.md"]
        github = rotate[
            rotate.index("### Rotate the GitHub App private key") :
            rotate.index("### Rotate both Bitwarden machine-account tokens")
        ]
        bitwarden = rotate[
            rotate.index("### Rotate both Bitwarden machine-account tokens") :
            rotate.index("### Validate after any accepted Vault mutation")
        ]
        github = re.sub(r"\s+", " ", github)
        bitwarden = re.sub(r"\s+", " ", bitwarden)
        self.assertLess(
            github.index("recovery_bundle.py create"),
            github.index("delete the old private key"),
        )
        self.assertLess(
            bitwarden.index("recovery_bundle.py create"),
            bitwarden.index("revoke the old tokens"),
        )
        self.assertIn("create and verify a new recovery bundle", github)
        self.assertIn("create and verify a new recovery bundle", bitwarden)

    def test_break_glass_runbook_uses_port_forward_and_removes_local_logins(self) -> None:
        break_glass = self.runbook_texts["break-glass-argocd-port-forward.md"]
        self.assertIn(
            "kubectl --context alexandria-talos -n argocd port-forward svc/argocd-server 8080:80",
            break_glass,
        )
        self.assertIn(
            "verify_platform.py --verdict BootstrapReady --context alexandria-talos",
            break_glass,
        )
        self.assertIn("temporary local login", break_glass)

    def test_break_glass_runbook_turns_the_administrator_on_and_off(self) -> None:
        break_glass = self.runbook_texts["break-glass-argocd-port-forward.md"]
        read = break_glass.index("### Read Argo CD's state with kubectl")
        on = break_glass.index("-e '{\"argocd_break_glass_admin\": true}'")
        off = break_glass.index("### Turn the administrator off")
        drill = break_glass.index("### Drill with the Gateway route removed")
        self.assertLess(read, on)
        self.assertLess(on, off)
        self.assertIn(
            "ansible-playbook -i inventory.yml --ask-vault-pass "
            "playbooks/bootstrap-argocd.yml\n",
            break_glass[off:drill],
        )
        self.assertIn("--gate argocd-local-access", break_glass[off:drill])
        for expected in (
            "argocd.argoproj.io/skip-reconcile=true",
            "delete httproute argocd-server",
            "argocd.argoproj.io/skip-reconcile-",
        ):
            self.assertIn(expected, break_glass[drill:])
        self.assertIn("when GitHub is down", break_glass)

    def test_break_glass_login_keeps_the_port_forward_alive(self) -> None:
        break_glass = self.runbook_texts["break-glass-argocd-port-forward.md"]
        self.assertIn(
            "argocd login 127.0.0.1:8080 --plaintext --skip-test-tls --username admin\n",
            break_glass,
        )
        self.assertIn("argocd logout", break_glass)

    def test_break_glass_offline_shutdown_turns_off_before_clearing(self) -> None:
        break_glass = self.runbook_texts["break-glass-argocd-port-forward.md"]
        offline = break_glass[
            break_glass.index("### Turn the administrator off without the playbook") :
            break_glass.index("### Drill with the Gateway route removed")
        ]
        disable = offline.index('{"data":{"admin.enabled":"false"}}')
        delete = offline.index("delete secret argocd-initial-admin-secret")
        clear = offline.index(
            '{"data":{"admin.password":null,"admin.passwordMtime":null,'
            '"admin.tokens":null}}'
        )
        self.assertLess(disable, delete)
        self.assertLess(delete, clear)
        self.assertNotIn("patch configmap argocd-cm", break_glass.replace(offline, ""))

    def test_readonly_revocation_deletes_first_and_restores_by_sync(self) -> None:
        readonly = self.runbook_texts["readonly-credential.md"]
        self.assertLess(
            readonly.index("delete clusterrolebinding alexandria-readonly"),
            readonly.index("argocd.argoproj.io/skip-reconcile=true"),
        )
        for expected in (
            "chmod 700 ~/.kube",
            "get rolebindings,clusterrolebindings --all-namespaces",
            '-p \'{"operation":{"sync":{}}}\'',
        ):
            self.assertIn(expected, readonly)
        self.assertNotIn("2>/dev/null", readonly)

    def test_rebuild_runbook_proves_github_sign_in(self) -> None:
        rebuild = self.runbook_texts["rebuild-from-empty-nodes.md"]
        proof = rebuild[rebuild.index("Before relying on GitHub sign-in") :]
        for expected in (
            "argocd-oauth-app.md#sign-in-from-the-command-line",
            "rbac can 1644362 sync applications",
            "rbac can 1 get applications",
        ):
            self.assertIn(expected, proof)

    def test_readiness_prerequisites_are_named(self) -> None:
        command = re.compile(
            r"verify_platform\.py +--(?:gate|verdict) (?:(?!--context)[^\n`])*[\n`]"
        )
        for name, text in self.document_texts.items():
            joined = text.replace("\\\n", " ")
            if name != "readonly-credential.md" and command.search(joined):
                self.assertIn("readonly-credential.md", text, name)
            if re.search(r"--gate repository-scope|--verdict BootstrapReady", joined):
                self.assertIn("api.github.com", text, name)

    def test_no_runbook_keeps_the_initial_administrator_secret(self) -> None:
        for name, text in self.runbook_texts.items():
            self.assertNotIn("Never delete `argocd-initial-admin-secret`", text, name)
            self.assertNotIn("until #197", text, name)

    def test_rotate_runbook_names_both_credential_procedures(self) -> None:
        rotate = self.runbook_texts["rotate-bootstrap-credentials.md"]
        self.assertIn(
            "ansible-playbook -i inventory.yml --ask-vault-pass "
            "playbooks/bootstrap-credentials.yml",
            rotate,
        )
        self.assertIn("vault_argocd_repository_app_private_key", rotate)
        self.assertIn("vault_bitwarden_platform_machine_account_token", rotate)
        self.assertIn("vault_bitwarden_mouseion_machine_account_token", rotate)
        self.assertIn("repository-scope", rotate)

    def test_rebuild_runbook_reaches_platform_ready_and_checks_split_dns_inputs(
        self,
    ) -> None:
        rebuild = self.runbook_texts["rebuild-from-empty-nodes.md"]
        for expected in (
            "PlatformReady",
            "private_dns_address",
            "tailnet_hosts",
            "scripts/issue-readonly-credential.sh",
            "PlatformReady --report",
            "scripts/verify_platform.py --gate split-dns",
            "docs/platform/private-dns-split.md",
            "bootstrap-credentials.yml",
            "bootstrap-argocd.yml",
        ):
            self.assertIn(expected, rebuild)
        import_section = rebuild[rebuild.index("`site.yml` imports"):]
        self.assertLess(
            import_section.index("bootstrap-credentials.yml"),
            import_section.index("bootstrap-argocd.yml"),
        )

    def test_split_dns_runbook_enforces_preapply_hard_stop_and_plan_review(self) -> None:
        split = self.runbook_texts["private-dns-split.md"]
        for expected in (
            "set -euo pipefail",
            "must set private_dns_address",
            "exactly once",
            "Live and configured private_dns_address match",
            "Never apply in the same command block as the plan review",
            "repeat step 2's comparison",
        ):
            self.assertIn(expected, split)

    def test_desec_runbook_orders_policies_before_secret_and_protects_header(self) -> None:
        desec = self.runbook_texts["desec-token.md"]
        normalized = re.sub(r"\s+", " ", desec)
        self.assertIn("Do not store its secret in Bitwarden yet", normalized)
        self.assertIn("Only after step 4 has applied both policies", normalized)
        self.assertIn("curl -sS -o /dev/null -w '%{http_code}\\n' -K -", desec)
        self.assertNotIn('-H "Authorization: Token', desec)
        self.assertIn("tailscale_dns_split_nameservers.apps", desec)
        self.assertIn("prevent_destroy", desec)

    def test_tailnet_runbooks_record_nodeport_absence_and_snat_wording(self) -> None:
        routing = self.runbook_texts["tailnet-routing.md"]
        self.assertIn("default subnet-router SNAT", routing)
        self.assertIn("never interpreted as tailnet user identity", routing)
        self.assertNotIn(
            "Source addresses and Envoy forwarding headers are preserved for",
            routing,
        )
        self.assertIn("actually absent", routing)
        self.assertIn("PASS gateway-route", routing)
        policy = self.runbook_texts["tailnet-policy.md"]
        self.assertIn("tailscale_dns_split_nameservers.apps", policy)
        self.assertIn("private_dns_address", policy)
        self.assertIn("desec_token_id", policy)

    def test_runbooks_expose_no_secret_material(self) -> None:
        result = subprocess.run(
            [sys.executable, str(VALIDATOR), "secrets", str(DOCS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_runbooks_match_public_repository_access(self) -> None:
        platform_documents = sorted(DOCS.glob("*.md"))
        self.assertTrue(platform_documents, "docs/platform has no runbook documents")
        for document in platform_documents:
            text = document.read_text(encoding="utf-8")
            self.assertNotIn(
                "dev01",
                text.lower(),
                f"docs/platform/{document.name} names the control machine",
            )
            for unit in sentence_units(text):
                self.assertFalse(
                    re.search(r"alexandria-infra", unit, re.IGNORECASE)
                    and re.search(r"\b404\b", unit, re.IGNORECASE),
                    f"docs/platform/{document.name} expects a 404 for alexandria-infra: {unit}",
                )
        for name in ("github-app.md", "rotate-bootstrap-credentials.md"):
            text = (DOCS / name).read_text(encoding="utf-8")
            self.assertIn(
                "GET /installation/repositories",
                text,
                f"docs/platform/{name} must check the installation repositories list",
            )
            units = sentence_units(text)
            self.assertTrue(
                any(
                    "GET /installation/repositories" in unit
                    and "justin-hayes/alexandria-platform" in unit
                    and re.search(r"\b(?:only|exactly)\b", unit)
                    for unit in units
                ),
                f"docs/platform/{name} must state that GET /installation/repositories "
                "lists only justin-hayes/alexandria-platform",
            )
            self.assertTrue(
                any(
                    re.search(r"\bprivate repository\b", unit, re.IGNORECASE)
                    and "outside the installation" in unit.lower()
                    and re.search(r"\b404\b", unit)
                    and re.search(r"do not record\b.*\bname\b", unit, re.IGNORECASE)
                    for unit in units
                ),
                f"docs/platform/{name} must state that reading any private repository "
                "outside the installation returns 404 without recording its name",
            )

    def test_mouseion_verdict_names_its_temporary_pods(self) -> None:
        for name in ("switch-to-talos.md", "update-talos-nodes.md"):
            prerequisites = self.runbook_texts[name].split("## Prerequisites")[1]
            flat = re.sub(r"\s+", " ", prerequisites.split("\n## ")[0])
            for expected in (
                "`MouseionOnboardingReady` creates one temporary Pod per Node",
                "count against the namespace's quota and pull Mouseion's images",
                "a run that is killed can leave its Pods, and their share of the "
                "quota, behind. [ADR 0011]"
                "(../adr/0011-readiness-may-create-temporary-pods.md#consequences)",
            ):
                self.assertIn(expected, flat, name)
            self.assertNotIn("gets its gates from", self.runbook_texts[name])
            self.assertNotIn("no gates are defined", self.runbook_texts[name])

    def test_going_back_after_an_update_restores_every_node_before_the_verdict(
        self,
    ) -> None:
        update = self.runbook_texts["update-talos-nodes.md"]
        back = update.split("## Rollback or rebuild")[1].split("## Retained")[0]
        flat = re.sub(r"\s+", " ", back)
        # The two lines it repeats install the image and wait; no verdict.
        for node in ("node02", "node03", "node01"):
            lines = one_block(update, f"wait --for=condition=Ready node/{node} ").split("\n")
            self.assertIn(" upgrade --image ", lines[0])
            self.assertIn(" wait ", lines[1])
        self.assertIn("first two lines of the step 3 block of each upgraded Node", flat)
        self.assertIn(
            "only when every upgraded Node is back, request `BootstrapReady`", flat
        )
        self.assertIn(
            "If the upgrade path is refused, rebuild with "
            "[rebuild from empty Nodes](rebuild-from-empty-nodes.md#commands).",
            flat,
        )

    def test_talos_update_takes_one_node_at_a_time_and_workers_first(self) -> None:
        update = self.runbook_texts["update-talos-nodes.md"]

        def upgraded_nodes(text: str) -> list[str]:
            code = "".join(re.findall(r"```bash\n(.*?)```", text, re.DOTALL))
            targets = []
            for line in code.replace("\\\n", " ").splitlines():
                if re.search(r"\btalosctl\b.*\supgrade\s", line):
                    nodes = re.findall(r"(?:--nodes|\s-n)[ =]+(\S+)", line)
                    self.assertEqual(len(nodes), 1, line)
                    self.assertRegex(nodes[0], r"^(?:\d+\.){3}\d+$", line)
                    targets.append(nodes[0])
            return targets

        upgraded_nodes(update)
        patch = update.split("### Talos patch")[1].split("\n### ")[0]
        self.assertEqual(
            upgraded_nodes(patch),
            ["192.168.0.11", "192.168.0.12", "192.168.0.10"],
        )

    def test_kubernetes_patch_is_one_command_to_the_master_then_one_verdict(
        self,
    ) -> None:
        update = self.runbook_texts["update-talos-nodes.md"]
        patch = update.split("### Kubernetes patch")[1].split("\n### ")[0]
        code = "".join(bash_blocks(patch)).replace("\\\n", " ").splitlines()
        upgrades = [
            index
            for index, line in enumerate(code)
            if " upgrade-k8s " in line and "--dry-run" not in line
        ]
        self.assertEqual(len(upgrades), 1, code)
        self.assertIn("--nodes 192.168.0.10 ", code[upgrades[0]])
        verdicts = [
            index for index, line in enumerate(code) if "--verdict BootstrapReady" in line
        ]
        self.assertEqual(len(verdicts), 1, code)
        self.assertGreater(verdicts[0], upgrades[0])
        self.assertIn(
            "the control plane first, because a kubelet must not be newer than "
            "the API server",
            re.sub(r"\s+", " ", patch),
        )

        talos = update.split("### Talos patch")[1].split("\n### ")[0]
        for node in ("node02", "node03", "node01"):
            block = one_block(talos, f"Ready node/{node} ")
            self.assertEqual(block.count(" upgrade --image "), 1, node)
            self.assertLess(
                block.index(" upgrade --image "),
                block.index("--verdict BootstrapReady"),
            )


class SwitchRunbookTests(unittest.TestCase):
    NODES = ("node01", "node02", "node03")

    @classmethod
    def setUpClass(cls) -> None:
        cls.text = (DOCS / "switch-to-talos.md").read_text(encoding="utf-8")
        commands = cls.text.split("## Commands")[1].split("## Expected results")[0]
        cls.switch = commands.split("\n### 3.")[1]
        cls.back = cls.text.split("## Rollback or rebuild")[1].split(
            "## Retained evidence"
        )[0]

    def assert_order(self, text: str, *parts: str) -> None:
        positions = []
        for part in parts:
            self.assertIn(part, text)
            positions.append(text.index(part))
        self.assertEqual(positions, sorted(positions), parts)

    def test_switch_order(self) -> None:
        self.assert_order(
            self.switch,
            "running_nodes=none",
            "ansible 192.168.0.15 -i inventory.yml",
            "playbooks/site.yml --limit localhost",
            "scripts/issue-readonly-credential.sh",
            "--verdict BootstrapReady --report",
            "--verdict PlatformReady --report",
            "--verdict MouseionOnboardingReady --report",
        )

    def test_going_back_selects_none_before_k3s(self) -> None:
        self.assert_order(
            self.back,
            "running_nodes=none",
            "running_nodes=k3s",
            "git revert",
            "--limit k3s_cluster,localhost",
            "scripts/issue-readonly-credential.sh",
            "--verdict BootstrapReady",
        )


# The rebuild's own blocks that are the switch's: (switch step, text that marks it).
# The behaviour of the switch's blocks is tested above.
SHARED_WITH_THE_SWITCH = (
    ("1", "plan_changes() {"),
    ("1", "PROXMOX_VE_ENDPOINT"),
    ("1", "PROXMOX_VE_API_TOKEN"),
    ("2", "recovery_bundle.py restore"),
    ("2", "talos_config.py"),
    ("5", "/dev/tcp/"),
    ("5", "ansible 192.168.0.15"),
    ("6", "playbooks/site.yml --limit localhost"),
    ("7", "wait applications"),
    ("7", "--gate readonly-credential"),
    ("7", "tailscale status"),
    ("7", "rbac can"),
    ("8", "storage-restart-check.yml"),
    ("9", "--verdict MouseionOnboardingReady"),
    ("9", "osImage"),
    ("9", "plan_changes after"),
    ("9", "recovery_bundle.py create"),
)

REPLACE_VMS = [
    f"-replace={address}" for address in sorted(node_addresses("talos_vm"))
]


class TalosRebuildTests(BlockRunner):
    def setUp(self) -> None:
        super().setUp()
        self.text = (DOCS / "rebuild-from-empty-nodes.md").read_text(encoding="utf-8")
        self.commands = self.text.split("## Commands")[1].split("\n## ")[0]
        self.scratch = self.home / ".cache/scratch/switch-to-talos"

    def test_the_rebuild_replaces_the_talos_vms_and_follows_the_switch(self) -> None:
        parts = (
            "get pv,pvc -A",
            "recovery_bundle.py restore --to",
            "scripts/talos_config.py",
            "plan_changes rebuild",
            "ansible 192.168.0.15 -i inventory.yml",
            "playbooks/site.yml --limit localhost",
            "scripts/issue-readonly-credential.sh",
            "playbooks/storage-restart-check.yml",
            "--verdict BootstrapReady --report",
            "--verdict PlatformReady --report",
            "--verdict MouseionOnboardingReady --report",
            "plan_changes after",
            "recovery_bundle.py create",
        )
        positions = [self.commands.index(part) for part in parts]
        self.assertEqual(positions, sorted(positions), parts)
        for gone in ("reset.yml", "k3s_cluster", "Template"):
            self.assertNotIn(gone, self.text)
        flat = re.sub(r"\s+", " ", self.text)
        self.assertIn(
            "Stop if a claim holds data that cannot be downloaded again", flat
        )
        self.assertIn("pinned Talos image", flat)

    def test_the_shared_blocks_are_the_switch_runbooks(self) -> None:
        switch = (DOCS / "switch-to-talos.md").read_text(encoding="utf-8")
        steps = {
            part.split(".", 1)[0]: part
            for part in switch.split("## Rollback or rebuild")[0].split("\n### ")[1:]
        }
        for step, marker in SHARED_WITH_THE_SWITCH:
            with self.subTest(marker):
                self.assertEqual(
                    one_block(self.text, marker), one_block(steps[step], marker)
                )

    def test_only_a_reviewed_replacement_of_the_talos_vms_is_applied(self) -> None:
        helper = one_block(self.text, "plan_changes() {")
        block = one_block(self.text, "plan_changes rebuild")
        apply = one_block(self.text, "rebuild.plan")
        self.scratch.mkdir(parents=True, mode=0o700)
        vm = 'module.talos_vm["node01"].proxmox_virtual_environment_vm.vm'
        self.set_plan(change(vm, {}, {}, actions=("delete", "create")))
        result = self.run_blocks(helper, block, apply)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"STOP delete,create {vm} ", result.stdout)
        log = self.log.read_text(encoding="utf-8").splitlines()
        [plan] = [x for x in log if x.startswith("plan ")]
        self.assertEqual(
            sorted(plan.split()[1:-1]), sorted(REPLACE_VMS), "replaces the three VMs"
        )
        self.assertEqual(plan.split()[-1], f"-out={self.scratch}/rebuild.plan")
        self.assertIn(f"applied: {plan}", log)

        (self.scratch / "rebuild.plan").write_text("old\n", encoding="utf-8")
        self.log.write_text("", encoding="utf-8")
        self.run_blocks(helper, block, apply, FAIL_PLAN="1")
        self.assertNotIn("applied:", self.log.read_text(encoding="utf-8"))

        prose = re.sub(
            r"\s+", " ", self.commands.split(block)[1].split("```bash")[0]
        )
        allowed = {
            f'module.talos_vm["{node}"].{resource}'
            for node in ("node01", "node02", "node03")
            for resource in (
                "proxmox_virtual_environment_vm.vm",
                "proxmox_virtual_environment_firewall_options.vm",
                "proxmox_virtual_environment_firewall_rules.allowed_sources",
            )
        }
        self.assertIn("may contain only", prose)
        self.assertIn("Stop otherwise", prose)
        self.assertEqual(set(re.findall(r"`(module\.talos_vm[^`]+)`", prose)), allowed)
        self.assertIn("`proxmox_download_file.talos_image`", prose)

    def test_a_probe_that_answers_stops_the_talos_vms(self) -> None:
        probe = self.commands.split("ansible 192.168.0.15")[-1].split("\n### ")[0]
        flat = re.sub(r"\s+", " ", probe)
        self.assertIn("If one answers, stop", flat)
        self.assertIn("Never configure a Node that the LAN can reach", flat)
        self.scratch.mkdir(parents=True, mode=0o700)
        result = self.run_blocks(
            one_block(self.text, "plan_changes() {"),
            one_block(probe, "running_nodes=none"),
            one_block(probe, "none.plan\""),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"applied: plan -var running_nodes=none -out={self.scratch}/none.plan",
            self.log.read_text(encoding="utf-8"),
        )

    def test_every_block_of_a_rebuild_runs_in_order(self) -> None:
        record = '#!/usr/bin/env bash\necho "{name} $* in ${{PWD##*/}}" >> "$STUB_LOG"\n'
        for name in ("findmnt", "git", "ansible", "ansible-playbook", "tailscale",
                     "argocd", "talosctl", "timeout"):
            self.stub(name, record.format(name=name))
        self.stub("ansible-vault", record.format(name="ansible-vault"))
        self.stub(
            "kubectl",
            record.format(name="kubectl")
            + 'case "$*" in *osImage*) for n in 1 2 3; do'
            ' echo "node0$n Talos (v1.2.3) v4.5.6"; done ;; esac\n',
        )
        self.stub(
            "python3",
            record.format(name="python3")
            + 'if [ "$1" = -c ]; then cat; fi\n'
            'if [ "$2" = restore ]; then\n'
            '  mkdir -p "$4/ansible/group_vars/all" "$4/tofu/external"\n'
            '  touch "$4/ansible/group_vars/all/"{vault,bitwarden-vault}.yml\n'
            '  echo private_dns_address > "$4/tofu/external/terraform.tfvars"\n'
            "fi\n",
        )
        (self.repo / "scripts").mkdir()
        issue = self.repo / "scripts/issue-readonly-credential.sh"
        issue.write_text(record.format(name="issue-readonly"), encoding="utf-8")
        issue.chmod(0o755)
        (self.repo / "ansible/group_vars/all").mkdir(parents=True)
        (self.repo / "ansible/group_vars/all/vars.yml").write_text(
            "talos_version: 1.2.3\nkubernetes_version: 4.5.6\n"
        )
        # The last two blocks of the probe step run only when a probe answers.
        probe = self.commands.split("ansible 192.168.0.15")[-1].split("\n### ")[0]
        failure = bash_blocks(probe)
        blocks = [b for b in bash_blocks(self.commands) if b not in failure]
        result = self.run_blocks(
            *blocks, 'echo "ended in ${PWD##*/}"', stdin="throwaway\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("STOP ", result.stdout)
        self.assertNotIn("STOP:", result.stdout)
        self.assertEqual(result.stderr.count("No such file"), 0, result.stderr)
        self.assertIn("Talos secrets: valid", result.stdout)
        self.assertIn("ended in repo", result.stdout)
        log = self.log.read_text(encoding="utf-8")
        for expected in (
            "ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml"
            " --limit localhost in ansible",
            "python3 scripts/recovery_bundle.py create --source-root",
            "issue-readonly  in repo",
        ):
            self.assertIn(expected, log)
        self.assertIn(f"applied: plan -replace=", log)
        self.assertEqual(list((self.repo / "tofu").glob("*.plan")), [])
        self.assertEqual(list(self.home.glob(".cache/scratch/alexandria-restore.*")), [])


class TalosEverydayRunbookTests(BlockRunner):
    def read(self, name: str) -> str:
        return (DOCS / name).read_text(encoding="utf-8")

    def test_the_site_playbook_stays_off_every_machine_but_this_one(self) -> None:
        self.stub(
            "ansible-playbook",
            '#!/usr/bin/env bash\necho "$* in ${PWD##*/}" >> "$STUB_LOG"\n',
        )
        (self.repo / "ansible").mkdir()
        for name in ("rollback-or-rebuild.md", "return-to-git.md"):
            with self.subTest(name):
                text = self.read(name)
                self.log.write_text("", encoding="utf-8")
                result = self.run_blocks(one_block(text, "playbooks/site.yml"))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    self.log.read_text(encoding="utf-8"),
                    "-i inventory.yml --ask-vault-pass playbooks/site.yml"
                    " --limit localhost in ansible\n",
                )
                self.assertIn(
                    "Never run", text.split("## Hard stops")[1].split("\n## ")[0]
                )
        rollback = self.read("rollback-or-rebuild.md")
        outside = re.sub(
            r"### Give local storage back to k3s.*?### Check the result",
            "",
            rollback,
            flags=re.DOTALL,
        )
        self.assertNotIn("k3s", outside)
        self.assertNotIn("reset.yml", rollback)

    def test_a_node_is_inspected_with_talosctl(self) -> None:
        self.stub("talosctl", '#!/usr/bin/env bash\necho "$*" >> "$STUB_LOG"\n')
        block = one_block(self.read("rollback-or-rebuild.md"), "dmesg")
        result = self.run_blocks(block)
        self.assertEqual(result.returncode, 0, result.stderr)
        prefix = f"--talosconfig {self.home}/.config/alexandria/talos/talosconfig --nodes "
        self.assertEqual(
            self.log.read_text(encoding="utf-8").splitlines(),
            [
                prefix + "192.168.0.10 health",
                prefix + "192.168.0.11 services",
                prefix + "192.168.0.11 logs kubelet --tail 100",
                prefix + "192.168.0.11 dmesg",
            ],
        )

    def test_talosconfig_is_a_break_glass_credential(self) -> None:
        text = self.read("break-glass-argocd-port-forward.md")
        prerequisites = re.sub(
            r"\s+", " ", text.split("## Prerequisites")[1].split("\n## ")[0]
        )
        for expected in (
            "`talosconfig`",
            "break-glass credential",
            "`~/.config/alexandria/talos/talosconfig`",
        ):
            self.assertIn(expected, prerequisites)
        flat = re.sub(r"\s+", " ", text)
        self.assertIn("`vault_talos_secrets`", flat)
        self.assertIn("An existing file for the same cluster is kept", flat)
        self.assertIn("scripts/talos_config.py", one_block(text, "talos_config.py"))

    def test_replacing_the_talos_secrets_means_rebuilding(self) -> None:
        for name in ("rotate-bootstrap-credentials.md", "recovery-bundle.md"):
            with self.subTest(name):
                flat = re.sub(r"\s+", " ", self.read(name))
                self.assertIn("`vault_talos_secrets`", flat)
                self.assertIn("Replacing it means rebuilding the cluster", flat)

    def test_the_build_spec_points_to_the_rebuild_runbook(self) -> None:
        text = (ROOT / "docs/spec/build-spec.md").read_text(encoding="utf-8")
        self.assertIn("(../platform/rebuild-from-empty-nodes.md)", text)
        for gone in ("playbooks/reset.yml", "playbooks/site.yml", "v1.36.8+k3s1"):
            self.assertNotIn(gone, text)


class TalosconfigAgainTests(BlockRunner):
    """The real ansible-vault and talosctl, with throwaway secrets and Vault."""

    PASSPHRASE = TalosSecretCheckTests.PASSPHRASE

    @classmethod
    def setUpClass(cls) -> None:
        TalosSecretCheckTests.setUpClass()
        cls.secrets = TalosSecretCheckTests.secrets
        cls.values = TalosSecretCheckTests.values

    def setUp(self) -> None:
        super().setUp()
        text = (DOCS / "break-glass-argocd-port-forward.md").read_text(
            encoding="utf-8"
        )
        self.block = one_block(text, "talos_config.py")
        (self.repo / "scripts").symlink_to(ROOT / "scripts")
        self.vault = self.repo / "ansible/group_vars/all/vault.yml"
        self.vault.parent.mkdir(parents=True)
        self.talosconfig = self.home / ".config/alexandria/talos/talosconfig"

    def make(self, content: str) -> str:
        password = self.home / "password"
        password.write_text(self.PASSPHRASE, encoding="utf-8")
        self.vault.write_text(content, encoding="utf-8")
        subprocess.run(
            ["ansible-vault", "encrypt", "--vault-password-file", password, self.vault],
            env={**os.environ, "HOME": str(self.home)},
            check=True,
            capture_output=True,
        )
        password.unlink()
        result = self.run_blocks(self.block, stdin=f"{self.PASSPHRASE}\n")
        output = result.stdout + result.stderr
        for value in self.values:
            self.assertFalse(value in output, "a secret was printed")
        return output

    def test_a_deleted_talosconfig_is_made_again_and_an_existing_one_is_kept(
        self,
    ) -> None:
        content = yaml.safe_dump({"vault_talos_secrets": self.secrets})
        self.assertNotIn("STOP", self.make(content))
        self.assertEqual(self.talosconfig.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.talosconfig.parent.stat().st_mode & 0o777, 0o700)
        first = self.talosconfig.read_bytes()
        self.assertNotIn("STOP", self.make(content))
        self.assertEqual(self.talosconfig.read_bytes(), first)
        self.talosconfig.unlink()
        self.assertNotIn("STOP", self.make(content))
        self.assertTrue(self.talosconfig.is_file())

    def test_a_vault_without_the_secrets_makes_no_talosconfig(self) -> None:
        self.assertIn("STOP: talosconfig was not made", self.make("other: value\n"))
        self.assertFalse(self.talosconfig.exists())


if __name__ == "__main__":
    unittest.main()
