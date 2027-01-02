from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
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
    "move-mouseion.md",
    "update-talos-nodes.md",
    "alerting.md",
    "pause-mouseion-updates.md",
    "control-machine.md",
)
EXISTING_DOCUMENTS = (
    "recovery-bundle.md",
    "github-app.md",
    "argocd-oauth-app.md",
    "grafana-oauth-app.md",
    "mouseion-updater-app.md",
    "mouseion-starter-app.md",
)
REQUIRED_SECTIONS = (
    "## Prerequisites",
    "## Authoritative inputs",
    "## Commands",
    "## Expected results",
    "## Hard stops",
    "## Rollback or rebuild",
    "## Retained evidence",
)
REQUIREMENTS = (
    "BOOT-07",
    "BOOT-08",
    "ACCESS-06",
    "ACCESS-10",
    "ACCESS-11",
    "LIFE-05",
    "LIFE-06",
    "LIFE-11",
)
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
    "move-mouseion.md": ("LIFE-04", "LIFE-05", "LIFE-11"),
    "update-talos-nodes.md": ("LIFE-02", "LIFE-05", "LIFE-10", "LIFE-11"),
    "alerting.md": ("SECRET-05", "SECRET-07", "LIFE-11"),
    "pause-mouseion-updates.md": ("LIFE-05", "LIFE-11"),
    "control-machine.md": ("ACCESS-10", "ACCESS-11", "LIFE-11"),
}
EXPECTED_REFERENCES = {
    "scripts/recovery_bundle.py",
    "scripts/verify_platform.py",
    "scripts/validate_repository.py",
    "scripts/setup-bitwarden-authority.sh",
    "ansible/playbooks/storage-restart-check.yml",
    "scripts/talos_config.py",
    "scripts/certificate_limit.py",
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


def flat_text(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def assert_order(test: unittest.TestCase, text: str, *parts: str) -> None:
    positions = []
    for part in parts:
        test.assertIn(part, text)
        positions.append(text.index(part))
    test.assertEqual(positions, sorted(positions), parts)


# What the stub adds to a command that ran with the stopped Nodes' override file.
STOPPED = ' with module "talos_vm" { started = false on_boot = false }'

# A plan file holds the arguments it was planned with, so a test can tell which
# plan was shown or applied. `show -json` answers with the test's recorded plan,
# REPLACE_JSON for a plan of a replacement, or STATE_JSON without a plan file.
TOFU_STUB = """#!/usr/bin/env bash
override_suffix=
if [ -f stopped_override.tf ]; then
  override_suffix=" with $(tr -s ' \\n' ' ' < stopped_override.tf | sed 's/ $//')"
fi
echo "$*$override_suffix" >> "$STUB_LOG"
case "$1" in
  plan)
    [ -z "${FAIL_PLAN:-}" ] || exit 1
    for argument in "$@"; do
      case "$argument" in -out=*) printf '%s\\n' "$*$override_suffix" > "${argument#-out=}" ;; esac
    done ;;
  show)
    [ -z "${FAIL_SHOW:-}" ] || exit 1
    if [ "$*" = "show -json" ]; then cat "$STATE_JSON"; exit; fi
    plan="${@: -1}"
    [ -f "$plan" ] || exit 1
    if [ -n "${REPLACE_JSON:-}" ] && grep -q -- -replace= "$plan"; then
      cat "$REPLACE_JSON"
    elif [ "$2" = -json ]; then cat "$PLAN_JSON"; else cat "$plan"; fi ;;
  apply)
    plan="${@: -1}"
    [ -f "$plan" ] && [ -z "${FAIL_APPLY:-}" ] || exit 1
    echo "applied: $(cat "$plan")" >> "$STUB_LOG" ;;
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
        text = (DOCS / "rebuild-from-empty-nodes.md").read_text(encoding="utf-8")
        self.helper = one_block(text, "plan_changes() {")
        self.scratch = self.home / ".cache/scratch/switch-to-talos"
        self.scratch.mkdir(parents=True, mode=0o700)

    def review(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run_blocks(self.helper, "cd tofu", "plan_changes none", **env)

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


def encrypt_vault(home: Path, vault: Path, content: str, passphrase: str) -> None:
    """Encrypt a throwaway Vault. The passphrase and the content reach
    ansible-vault through pipes, so neither is ever stored in clear text."""
    reader, writer = os.pipe()
    try:
        with os.fdopen(writer, "w", encoding="utf-8") as pipe:
            pipe.write(passphrase)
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
            env={**os.environ, "HOME": str(home)},
            input=content,
            pass_fds=(reader,),
            check=True,
            capture_output=True,
            text=True,
        )
    finally:
        os.close(reader)


class TalosSecretCheckTests(BlockRunner):
    """The real ansible-vault and talosctl, with throwaway secrets and Vault."""

    PASSPHRASE = "throwaway-passphrase"

    @classmethod
    def setUpClass(cls) -> None:
        cls.talosctl = shutil.which("talosctl")
        if cls.talosctl is None or shutil.which("ansible-vault") is None:
            raise AssertionError("talosctl 1.15.0 and ansible-vault must be on PATH")
        # To standard output, so that no file holds the secrets.
        cls.secrets = subprocess.run(
            [cls.talosctl, "gen", "secrets", "-o", "/dev/stdout", "--force"],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        ).stdout

        def leaves(value: object):
            if isinstance(value, dict):
                for item in value.values():
                    yield from leaves(item)
            elif isinstance(value, str):
                yield value

        cls.values = [x for x in leaves(yaml.safe_load(cls.secrets)) if len(x) >= 16]

    def setUp(self) -> None:
        super().setUp()
        text = (DOCS / "rebuild-from-empty-nodes.md").read_text(encoding="utf-8")
        self.block = one_block(text, "talos_config.py")
        step = text[: text.index(self.block)]
        self.assertLess(step.rindex("recovery_bundle.py restore"), len(step))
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
        encrypt_vault(self.home, vault, content, self.PASSPHRASE)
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
            rebuild.index("plan_replacement $NODES"),
        )
        for expected in (
            "module.talos_vm[",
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
        canonical_roots = (
            "/home/justin/Code/alexandria-infra",
            "/home/justin/Code/alexandria-platform",
        )
        for name, text in self.document_texts.items():
            cwd = canonical_roots[0]
            for block in fence.findall(text):
                for line in block.splitlines():
                    command = line.strip()
                    if command.startswith("cd "):
                        target = command[3:].strip()
                        cwd = posixpath.normpath(
                            target if target.startswith("/") else posixpath.join(cwd, target)
                        )
                    elif "python3 scripts/" in command:
                        self.assertIn(
                            cwd,
                            canonical_roots,
                            f"docs/platform/{name} runs {command!r} from {cwd}, not a repository root",
                        )

    def test_control_machine_proves_tailnet_before_closing_lan_session(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        step = text[text.index("#### 4.") : text.index("#### 5.")]
        flat = flat_text(step)
        assert_order(
            self,
            flat,
            "tailscale up",
            "open a second session",
            "playbooks/control-machine.yml",
            "Close the first session only when the second works",
        )
        self.assertIn("leave the first LAN session open", flat)
        for expected in (
            "tailnet SSH session",
            "SSH_CONNECTION",
            "Refusing to close the LAN",
            "firewall has not been changed",
            "removes stale UFW rules",
            "TCP 22 on `tailscale0`",
            "tailscale set --netfilter-mode=off",
        ):
            self.assertIn(expected, flat)

    def test_control_machine_verifies_bundle_before_restoring_it(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        step = text[text.index("#### 6.") : text.index("#### 7.")]
        flat = flat_text(step)
        assert_order(
            self,
            flat,
            "scripts/recovery_bundle.py verify --bundle",
            "scripts/recovery_bundle.py restore --to",
        )
        self.assertIn("mode `0600`", flat)
        self.assertIn("vault_control_ssh_private_key: |", flat)
        self.assertIn("findmnt --mountpoint /srv/alexandria-recovery", flat)
        self.assertIn("192.168.0.189:/volume1/alexandria-recovery", flat)
        self.assertIn("nfs4", flat)
        self.assertIn("set -euo pipefail", flat)
        self.assertIn('restore --to "$RESTORE_DIR" --bundle "$BUNDLE"', flat)
        self.assertIn('verify --bundle "$new_bundle"', flat)
        self.assertNotIn("findmnt -T", text)

    def test_control_machine_admits_and_hands_over_before_the_build(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        step = text[text.index("#### 1.") : text.index("#### 2.")]
        flat = flat_text(step)
        for expected in (
            "Talos ingress rules",
            "Proxmox firewall rules for the Nodes",
            "DSM `alexandria-recovery` recovery-share export",
            "Make and verify a new recovery bundle",
            "no OpenTofu or Ansible state is applied from the applying machine",
            "The way back is a new bundle made on `control01`",
            "never restore the older handover bundle",
        ):
            self.assertIn(expected, flat)

    def test_control_machine_rebuild_deletes_temp_vm_and_admission_last(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        rebuild = text[text.index("### Rebuild after a loss") :].split("\n## ")[0]
        flat = flat_text(rebuild)
        assert_order(
            self,
            flat,
            "clone the Template",
            "admit `192.168.0.18`",
            "skip the OpenTofu creation",
            "skipping steps 5 and 7",
            "leave the old `tofu/` state out",
            "OpenTofu create `control01`",
            "-target='module.standalone_vm[\"control01\"]'",
            "Build the final `control01` normally",
            "Delete the temporary VM and its DSM recovery-share admission last",
            "then in DSM remove `192.168.0.18`",
        )
        self.assertIn("without removing existing admissions", flat)
        self.assertIn("stop if the plan touches any other VM", flat)
        self.assertNotIn("unless the whole host was lost", flat)
        self.assertTrue(flat.strip().endswith("Keep `192.168.0.17` admitted."))

    def test_control_machine_whole_host_recovery_hands_off_before_cluster_steps(
        self,
    ) -> None:
        runbook = self.runbook_texts["control-machine.md"]
        rebuild = runbook[runbook.index("### Rebuild after a loss") :].split("\n## ")[0]
        flat = flat_text(rebuild)
        for expected in (
            "before any live kubeconfig generation or read-only credential issuance",
            "Do not run Build step 7 until the build spec has created the cluster",
            "skip Build step 7 for now",
            "only after the build spec has created the cluster",
        ):
            self.assertIn(expected, flat)
        step7 = runbook[runbook.index("#### 7.") : runbook.index("### Rebuild after a loss")]
        self.assertIn("This step requires the cluster to exist.", flat_text(step7))
        build_spec = flat_text(
            (ROOT / "docs/spec/build-spec.md").read_text(encoding="utf-8")
        )
        for expected in (
            "hands off here once the final `control01` owns the restored state and is reachable, before Build step 7",
            "Do not run Build step 7 until the cluster is installed in step 2 below",
            "After the cluster exists, Build step 7 of the [Control machine runbook](../platform/control-machine.md) is safe to run on `control01`",
            "it must not run before the cluster exists",
        ):
            self.assertIn(expected, build_spec)

    def test_control_machine_authorizes_new_key_from_trusted_device_or_console(
        self,
    ) -> None:
        text = self.runbook_texts["control-machine.md"]
        step = text[text.index("#### 5.") : text.index("#### 6.")]
        flat = flat_text(step)
        for expected in (
            "operator's own trusted device",
            "Proxmox and DSM consoles",
            "never from the old applying machine after the handover bundle",
        ):
            self.assertIn(expected, flat)
        self.assertNotIn("machine that has access today", flat_text(text))

    def test_control_machine_requires_clean_main_checkout(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        flat = flat_text(text)
        for expected in (
            "clean checkout of `main`",
            "This change must merge to `main` before the live procedure runs",
            "never apply a draft or feature branch from the new Control machine",
        ):
            self.assertIn(expected, flat)
        step3 = text[text.index("#### 3.") : text.index("#### 4.")]
        for expected in (
            "git clone --branch main",
            "git switch main",
            "git rev-parse --abbrev-ref HEAD",
            "git status --porcelain",
            "git merge-base --is-ancestor origin/main HEAD",
            "git ls-files --error-unmatch ansible/playbooks/control-machine.yml",
        ):
            self.assertIn(expected, step3)

    def test_control_machine_rebuild_corrects_provider_settings_before_first_plan(
        self,
    ) -> None:
        text = self.runbook_texts["control-machine.md"]
        rebuild = text[text.index("### Rebuild after a loss") :].split("\n## ")[0]
        flat = flat_text(rebuild)
        assert_order(
            self,
            flat,
            "proxmox_endpoint",
            "proxmox_node",
            "template_vm_id",
            "datastore_id",
            "control_ssh_public_key",
            "read -rsp 'Proxmox API token: '",
            "tofu plan -out=",
        )
        assert_order(
            self,
            flat_text(text),
            "scripts/recovery_bundle.py restore --to",
            "proxmox_endpoint",
        )
        step4 = rebuild[rebuild.index("4. On") : rebuild.index("5. On")]
        self.assertIn("Step 6 verifies and restores", flat_text(step4))
        self.assertIn(
            "`tofu/versions.tofu` sets the provider endpoint from `var.proxmox_endpoint`, so exporting the environment does not change the restored endpoint",
            flat,
        )

    def test_control_machine_ssh_agent_host_keys_and_recovered_public_key(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        flat = flat_text(text)
        for expected in (
            "`ssh-agent`",
            "ssh-add ~/.ssh/id_ed25519",
            "ssh-add -L",
            "ssh-keygen -y -f ~/.ssh/id_ed25519",
            "~/.ssh/known_hosts",
            "StrictHostKeyChecking=yes",
            "-F /dev/null",
            "BatchMode=yes",
        ):
            self.assertIn(expected, flat)
        step6 = text[text.index("#### 6.") : text.index("#### 7.")]
        assert_order(
            self,
            step6,
            "vault_control_ssh_private_key",
            "ssh-keygen -y -f ~/.ssh/id_ed25519",
            "ssh-add -L",
        )

    def test_control_machine_tailnet_step_is_device_enrollment_only(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        step = text[text.index("#### 4.") : text.index("#### 5.")]
        flat = flat_text(step)
        for expected in (
            "device under the existing tailnet policy",
            "Do not edit OpenTofu-managed tailnet tags, groups, grants, route approval, or split DNS",
            "#406",
            "separately reviewed change",
            "must not alter the external plan",
        ):
            self.assertIn(expected, flat)
        self.assertNotIn("Authorize `control01` in the tailnet policy", flat_text(text))

    def test_control_machine_evidence_is_sanitized_gate_results(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        evidence = text.split("## Retained evidence")[1]
        flat = flat_text(evidence)
        self.assertIn("only sanitized gate names and results", flat)
        self.assertNotIn("proof that the tailnet session worked", flat)
        self.assertNotIn("admission add and remove times", flat)
        self.assertNotIn("the UTC times, the OpenTofu plan lines", flat)

    def test_control_machine_describes_actual_secret_protections(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        results = text.split("## Expected results")[1].split("\n## ")[0]
        flat = flat_text(results)
        for expected in (
            "passphrase",
            "stay off disk",
            "encrypted in the Ansible Vault",
            "mode `0600`",
            "not encrypted at rest",
            "disk encryption is out of scope",
        ):
            self.assertIn(expected, flat)
        self.assertNotIn("left unencrypted on disk", flat_text(text))
        self.assertNotIn("unencrypted on disk", flat_text(text))

    def test_build_spec_restore_and_rebundle_are_fail_closed_and_bound(self) -> None:
        text = (ROOT / "docs/spec/build-spec.md").read_text(encoding="utf-8")
        flat = flat_text(text)
        self.assertIn("findmnt --mountpoint /srv/alexandria-recovery", flat)
        self.assertNotIn("findmnt -T", text)
        self.assertIn("192.168.0.189:/volume1/alexandria-recovery", flat)
        self.assertIn('verify --bundle "$BUNDLE"', flat)
        self.assertIn('restore --to "$RESTORE_DIR" --bundle "$BUNDLE"', flat)
        self.assertIn('verify --bundle "$new_bundle"', flat)
        self.assertIn("set -euo pipefail", flat)
        self.assertIn("stop if `create` fails before verifying", flat)

    def test_control_machine_runs_platform_gates_with_the_pinned_python(self) -> None:
        # Debian's python3 has no kubernetes package; the playbook installs it
        # only in this virtual environment.
        text = self.runbook_texts["control-machine.md"]
        path_line = (
            'export PATH="$HOME/.local/share/alexandria-ansible/bin:$PATH"'
        )
        blocks = re.findall(r"```bash\n(.*?)```", text, re.DOTALL)
        gate_blocks = [b for b in blocks if "scripts/verify_platform.py" in b]
        self.assertTrue(gate_blocks)
        for block in gate_blocks:
            self.assertIn(path_line, block)
            self.assertLess(
                block.index(path_line), block.index("scripts/verify_platform.py")
            )

    def test_control_machine_uses_no_deps_and_boundary_command(self) -> None:
        text = self.runbook_texts["control-machine.md"]
        step3 = text[text.index("#### 3.") : text.index("#### 4.")]
        self.assertIn("--no-deps", step3)
        self.assertIn("-r requirements.yml", step3)
        flat = flat_text(text)
        self.assertIn(
            "python3 scripts/verify_boundary.py --machine control01 --proxmox-host <proxmox-host>",
            flat,
        )
        self.assertIn("exits 0 only when every required path works", flat)
        for line in text.splitlines():
            if "findmnt" in line:
                self.assertIn("--mountpoint", line, line)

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

    def test_alerting_runbook_names_the_exact_keys_and_covers_rotation(self) -> None:
        alerting = self.runbook_texts["alerting.md"]
        for key in (
            "monitoring.alertmanager-config.telegram_bot_token",
            "monitoring.alertmanager-config.telegram_chat_id",
            "monitoring.alertmanager-config.healthchecks_ping_url",
        ):
            self.assertIn(key, alerting)
        for old_name in ("monitoring.telegram.", "monitoring.healthchecks."):
            self.assertNotIn(old_name, alerting)
        rotation = alerting.split("## Rotate the values")[1].split("\n## ")[0]
        for item in ("Telegram bot token", "Telegram chat ID", "Healthchecks.io ping URL"):
            self.assertIn(item, rotation)
        self.assertIn("5 minutes", alerting)
        self.assertIn("10 minutes", alerting)
        self.assertIn("does not need the cluster", alerting)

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

    def test_mouseion_ready_names_what_it_needs(self) -> None:
        link = "(../validation/README.md#mouseionready-prerequisites)"
        for name in (
                    "update-talos-nodes.md",
            "rebuild-from-empty-nodes.md",
        ):
            text = self.runbook_texts[name]
            prerequisites = text.split("## Prerequisites")[1].split("\n## ")[0]
            flat = flat_text(prerequisites)
            for expected in (
                "`MouseionReady` applies only where the cluster runs Mouseion",
                "`db01` and `obj01` admit",
                link,
            ):
                self.assertIn(expected, flat, name)
            for block in bash_blocks(text):
                if "--verdict MouseionReady" in block:
                    self.assertNotIn("--verdict PlatformReady", block, name)
                    self.assertNotIn("--verdict BootstrapReady", block, name)
            self.assertNotIn("temporary Pod", flat, name)
            self.assertNotIn("gets its gates from", text)
            self.assertNotIn("until its gates", flat_text(text))
            self.assertNotIn("no gates are defined", text)

        canonical = (ROOT / "docs/validation/README.md").read_text(encoding="utf-8")
        section = canonical.split("### `MouseionReady` prerequisites")[1].split("\n## ")[0]
        flat = flat_text(section)
        for expected in (
            "web and NLP Pods Running with their data and models, and a 200 from "
            "the login page",
            "applies only where the cluster runs Mouseion",
            "a client that `db01` and `obj01` admit",
            "from any other machine that is not admitted, stop",
            "trap remove_admission EXIT",
            "port 443 is still open",
        ):
            self.assertIn(expected, flat)

    def test_rebuild_bound_does_not_wait_for_mouseion(self) -> None:
        rebuild = self.runbook_texts["rebuild-from-empty-nodes.md"]
        commands = rebuild.split("## Commands")[1].split("\n## ")[0]
        before_finish = commands.split("tee ~/.cache/scratch/switch-to-talos/finish")[0]
        self.assertNotIn("--verdict BootstrapReady", before_finish)
        self.assertNotIn("--verdict MouseionReady", before_finish)
        health = [
            block
            for block in bash_blocks(before_finish)
            if "status.health.status" in block
        ]
        self.assertEqual(len(health), 1)
        self.assertIn("(root|mouseion)", health[0])
        self.assertNotRegex(
            health[0].replace("\\\n", " "),
            r"wait applications --all +--for=jsonpath='\{\.status\.health",
        )
        flat = flat_text(rebuild)
        for expected in (
            "outside the four-hour bound",
            "Data and Mouseion handoff",
            "the four-hour bound includes neither Mouseion's health",
        ):
            self.assertIn(expected, flat)

    def test_move_way_back_has_an_executable_retry(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        retry = move.split("### Retry after going back")[1].split("\n## ")[0]
        flat = flat_text(retry)
        assert_order(
            self,
            flat,
            "new reviewed activation pull request",
            "git revert",
            "gh pr create --draft",
            "`PlatformReady: granted`",
            "`MouseionReady: withheld`",
            "not allowlisted",
        )
        self.assertNotIn("repeating the move", flat_text(move))

    def test_move_mouseion_runbook_names_the_prepared_pr_and_its_commands(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        flat = re.sub(r"\s+", " ", move)
        for expected in (
            "https://github.com/justin-hayes/alexandria-platform/pull/68",
            "Activate Mouseion on the cluster (do not merge before the move)",
            "PlatformReady: granted",
            "MouseionReady: withheld",
            "https://smoke.apps.justinhayes.me",
            "404",
            "docker compose stop web nlp",
            "gh pr ready 68 --repo justin-hayes/alexandria-platform",
            "gh pr merge 68 --repo justin-hayes/alexandria-platform --squash",
            "check-objects",
            "mouseion-web.mouseion.svc.cluster.local:8080",
            "git revert",
            "argocd app confirm-deletion root",
            "argocd app confirm-deletion mouseion",
            "kubectl --context alexandria-talos -n mouseion get pods",
            "docker compose up -d web nlp",
            "60 minutes",
            "fix forward",
            "restore point",
            "docs/evidence/platform/",
        ):
            self.assertIn(expected, flat)

    def test_move_mouseion_lists_prerequisites_and_read_only_inputs(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        prerequisites = move.split("## Prerequisites")[1].split(
            "## Authoritative inputs"
        )[0]
        inputs = move.split("## Authoritative inputs")[1].split("## Commands")[0]
        for expected in (
            "`psql`",
            "`jq`",
            "tofu/external/terraform.tfvars",
            "SSH agent",
        ):
            self.assertIn(expected, prerequisites)
        for expected in (
            "tofu/external/terraform.tfvars",
            "`PlatformReady`",
            "`mouseion-bindings`",
            "`mouseion-inputs`",
            "`mouseion-active`",
            "`mouseion-deployed`",
            "`mouseion-serving`",
        ):
            self.assertIn(expected, inputs)
        self.assertNotIn("justin@", move)
        self.assertIn("ssh 192.168.0.15", move)
        self.assertIn("ssh 192.168.0.16", move)
        self.assertNotIn("2026-12-23", move)

    def test_move_mouseion_orders_the_outage_and_way_back(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        commands = move.split("## Commands")[1].split("## Expected results")[0]
        assert_order(
            self,
            commands,
            "python3 scripts/verify_platform.py --verdict PlatformReady",
            "python3 scripts/verify_platform.py --verdict MouseionReady",
            "https://smoke.apps.justinhayes.me",
            "gh pr checks 68",
            "gh pr ready 68",
            "docker compose stop web nlp",
            "gh pr merge 68",
            "get deployment mouseion-web",
            "rollout status deployment/mouseion-web",
            "check-objects",
            "mouseion-web.mouseion.svc.cluster.local:8080",
        )
        back = move.split("## Rollback or rebuild")[1].split("## Retained evidence")[0]
        assert_order(
            self,
            back,
            "git revert",
            "argocd app confirm-deletion root",
            "argocd app confirm-deletion mouseion",
            "-n mouseion get pods",
            "schema_migrations",
            "docker compose up -d web nlp",
        )

    def test_move_mouseion_way_back_reverts_without_project_source_steps(
        self,
    ) -> None:
        back = self.runbook_texts["move-mouseion.md"].split("## Rollback or rebuild")[1]
        back = back.split("## Retained evidence")[0]
        for absent in (
            "git checkout",
            "--amend",
            "revert-mouseion-project",
            "projects.yaml",
            "AppProject",
            "project source",
        ):
            self.assertNotIn(absent, back)
        assert_order(
            self,
            back,
            'git revert --no-edit "$MERGE"',
            "python3 scripts/validate_repository.py all",
            "gh pr checks revert-move-mouseion --watch",
            "gh pr merge revert-move-mouseion --squash",
            "argocd app confirm-deletion root",
            "argocd app confirm-deletion mouseion",
        )
        self.assertIn("never merge with conflict markers", flat_text(back))

    def test_move_mouseion_way_back_guards_both_paths_and_revalidates(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        back = move.split("## Rollback or rebuild")[1].split("## Retained evidence")[0]
        flat = flat_text(back)
        self.assertIn(
            "If the activation pull request was never merged, skip steps 1 and 2 "
            "and continue from step 3.",
            flat,
        )
        step3 = back[back.index("3. Before starting Compose") : back.index("4. Start Compose")]
        self.assertIn(
            "kubectl --context alexandria-talos -n mouseion get pods", step3
        )
        self.assertIn("schema_migrations", step3)
        self.assertIn("same version recorded before the move", flat_text(step3))
        self.assertIn("dirty flag `f`", flat_text(step3))
        self.assertLess(
            back.index("schema_migrations"),
            back.index("docker compose up -d web nlp"),
        )
        validation_blocks = [
            block
            for block in bash_blocks(back)
            if "validate_repository.py all" in block
        ]
        self.assertTrue(validation_blocks)
        for block in validation_blocks:
            for forbidden in ("git push", "gh pr create", "gh pr merge"):
                self.assertNotIn(forbidden, block)
        step5 = back[back.index("5. On either path") :]
        flat_step5 = flat_text(step5)
        for expected in (
            "python3 scripts/validate_repository.py all",
            "python3 scripts/verify_platform.py --verdict PlatformReady --report docs/evidence/platform/",
            "python3 scripts/verify_platform.py --verdict MouseionReady --report docs/evidence/platform/",
            "PlatformReady: granted",
            "MouseionReady: withheld",
            "mouseion-active",
            "mouseion-deployed",
            "mouseion-serving",
            "LIFE-03",
        ):
            self.assertIn(expected, flat_step5)
        assert_order(
            self,
            flat_step5,
            "exactly three `FAIL` lines",
            "before step 9 removed the three entries",
            "[allowlisted: https://github.com/justin-hayes/alexandria-infra/issues/308]",
            "after that removal, the same three lines have no allowlist marker",
            "do not add the entries back",
            "`MouseionReady` stays withheld",
        )
        self.assertNotIn("three allowlisted", flat_step5)
        self.assertLess(
            flat_step5.index("python3 scripts/validate_repository.py all"),
            flat_step5.index("PlatformReady --report"),
        )
        for expected in (
            "point every client back",
            "KOReader Device",
            "Calibre library",
            "Signing in on the Compose server alone is not enough",
        ):
            self.assertIn(expected, flat)

    def test_move_mouseion_separates_move_day_success_from_seven_day_acceptance(
        self,
    ) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        flat = flat_text(move)
        for expected in (
            'remove `mouseion-active`',
            '`"MouseionReady": {}` (an empty allowlist)',
            "move-day success evidence",
            "no allowlisted failure and an empty allowlist",
            "second `MouseionReady: granted` verdict at least seven days later",
            "https://github.com/justin-hayes/alexandria-infra/issues/311",
            "No newer Mouseion release is deployed and no schema change is made until "
            "the move is accepted",
            "The move is accepted only after seven days with `MouseionReady` granted on "
            "the first (move) day and again at least seven days later",
        ):
            self.assertIn(expected, flat)
        evidence = flat_text(move.split("## Retained evidence")[1])
        for expected in (
            "move-day removal of the three allowlist entries",
            "`MouseionReady: granted` result with the empty allowlist",
            "seven-day acceptance evidence in `alexandria-infra#311`",
            "second `MouseionReady: granted` verdict at least seven days later",
            "recovered `PlatformReady: granted` and `MouseionReady: withheld` results",
            "and whether each was allowlisted",
        ):
            self.assertIn(expected, evidence)
        self.assertNotIn("`mouseion-serving` allowlisted", evidence)

    def test_move_mouseion_merge_check_stops_before_ready_and_merge(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        commands = move.split("## Commands")[1].split("## Expected results")[0]
        pre_outage = commands.split("#### 5.")[0]
        checks = [
            block for block in bash_blocks(pre_outage) if "gh pr checks 68" in block
        ]
        ready = [
            block for block in bash_blocks(pre_outage) if "gh pr ready 68" in block
        ]
        self.assertEqual(len(checks), 1)
        self.assertEqual(len(ready), 1)
        self.assertNotIn("gh pr ready 68", checks[0])
        self.assertNotIn("gh pr merge 68", checks[0])
        self.assertNotIn("gh pr checks", ready[0])
        flat = flat_text(pre_outage)
        self.assertIn("Only when every check has passed", flat)
        self.assertIn(
            "If any check fails, or the pull request cannot be marked ready to merge, "
            "stop before stopping Compose; do not merge it.",
            flat,
        )
        step6 = move[move.index("#### 6.") : move.index("#### 7.")]
        actions = [block for block in bash_blocks(step6) if "gh pr merge 68" in block]
        self.assertEqual(len(actions), 1)
        self.assertNotIn("gh pr checks", actions[0])
        self.assertNotIn("gh pr ready", actions[0])

    def test_move_mouseion_repin_updates_pr_branch_and_all_pins(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        step3 = move[move.index("#### 3.") : move.index("#### 4.")]
        flat = flat_text(step3)
        for expected in (
            "gh pr checkout 68 --repo justin-hayes/alexandria-platform",
            "not in a `main` checkout",
            "workloads/mouseion/release.yaml",
            "workloads/mouseion/values.yaml",
            "tests/test_validate_repository.py",
            "MOUSEION_RELEASE",
            "clusters/homelab/applications/mouseion.yaml",
            "targetRevision",
            "validation/catalog.json",
            "PIN_TAG",
            'git rev-parse "${PIN_TAG}^{}"',
            "v2.1.1",
            "compared with the new pinned tag read from the pull request, not `v2.1.1`",
        ):
            self.assertIn(expected, flat)
        self.assertNotIn("v2.1.1^{}", step3)

    def test_move_mouseion_proves_restore_point_and_backup_coverage(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        step4 = move[move.index("#### 4.") : move.index("#### 5.")]
        flat = flat_text(step4)
        for expected in (
            "Identify the last change to Mouseion",
            "query_to_xml",
            "information_schema.columns",
            "<= now()",
            "NOT IN ('river_client'",
            "schema_migrations",
            "pg_stat_archiver",
            "at or after the last change",
            "at least 30 minutes ago",
            "less than 24 hours before it",
            "restore-point",
            "pgbackrest --stanza=main info",
            "last_archived_time",
            "must be newer than `T`",
            "stop before the outage",
        ):
            self.assertIn(expected, flat)
        self.assertIn("last change", flat)
        self.assertNotIn("newer than the last change", flat)
        self.assertLess(flat.index("last change"), flat.index("T=$(date"))

    def test_move_mouseion_bounds_outage_and_allows_one_corrective_attempt(
        self,
    ) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        flat = flat_text(move)
        for expected in (
            "The outage runs from stopping Compose `web` and `nlp` until the "
            "`mouseion-web` Pod is Ready and `https://mouseion.apps.justinhayes.me` "
            "serves with a trusted certificate",
            "model download and Python NLP initialization do not extend the outage",
            "deadline",
            "REMAINING",
            'timeout "$REMAINING"',
            'curl --max-time "$REMAINING"',
            "one source-level corrective attempt",
            "after service restoration",
            "at most 15 minutes for the analysis",
            "at most 10 minutes for the LLM job",
            "hard stops go to the Way back immediately",
        ):
            self.assertIn(expected, flat)
        self.assertNotIn(
            "The time from stopping Compose to the last check is under 60 minutes",
            flat,
        )

    def test_move_mouseion_polls_for_web_deployment_before_rollout(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        step6 = move[move.index("#### 6.") : move.index("#### 7.")]
        flat = flat_text(step6)
        self.assertIn(
            "until kubectl --context alexandria-talos -n mouseion get deployment mouseion-web",
            flat,
        )
        self.assertLess(
            flat.index("get deployment mouseion-web"),
            flat.index("rollout status deployment/mouseion-web"),
        )
        self.assertIn("A missing Deployment before the deadline is not a failure", flat)
        self.assertIn('timeout "$REMAINING"', flat)
        self.assertIn('--timeout="${REMAINING}s"', flat)

    def test_move_mouseion_koReader_requires_queued_report_and_new_sync(
        self,
    ) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        flat = flat_text(move)
        for expected in (
            "**Test connection** alone is only a connection check",
            "known queued report",
            "confirm the queued report is sent and arrives on Mouseion",
            "fresh progress change or run a progress sync",
            "does not prove either the queued report or a new sync succeeded",
        ):
            self.assertIn(expected, flat)

    def test_move_mouseion_calibre_uses_unheld_epub_and_fresh_llm_job(self) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        flat = flat_text(move)
        for expected in (
            "valid EPUB that Mouseion does not already hold",
            "within the upload cap",
            "do not require the object count to increase",
            "fresh analysis",
            "fresh LLM job created after the recorded push time",
            "Existing jobs before the push do not count",
        ):
            self.assertIn(expected, flat)
        self.assertNotIn("large EPUB", flat)

    def test_move_mouseion_reuses_credentials_and_revokes_temporary_ones(
        self,
    ) -> None:
        move = self.runbook_texts["move-mouseion.md"]
        flat = flat_text(move)
        for expected in (
            "reuse an existing Calibre library",
            "Reuse an existing KOReader Device login",
            "delete or revoke",
            "temporary credentials do not replace testing an existing Device's queued reports",
        ):
            self.assertIn(expected, flat)

    def test_move_mouseion_is_linked_from_rollback_or_rebuild(self) -> None:
        rollback = self.runbook_texts["rollback-or-rebuild.md"]
        paragraphs = re.split(r"\n\s*\n", rollback)
        self.assertTrue(
            any("(move-mouseion.md)" in paragraph for paragraph in paragraphs),
            "rollback-or-rebuild.md must link move-mouseion.md",
        )

    def test_pause_mouseion_runbook_identifies_the_applied_build_before_going_back(
        self,
    ) -> None:
        text = self.runbook_texts["pause-mouseion-updates.md"]
        flat = flat_text(text)
        for expected in (
            "git fetch origin",
            ".status.sync.revision",
            ".status.operationState.phase",
            ".spec.containers[*]",
            "Compare the sync revision with `git rev-parse origin/main`",
            "A failed or CrashLooping web Pod may already have run migrations "
            "before failing",
            "provenance is uncertain: hard stop and fix forward",
            "Right before merging, recheck what Argo CD applied or attempted",
            "do not merge; fix forward",
            "A one-off earlier `Synced/Healthy` from the old revision does not "
            "prove the rollback took effect",
            "do not call the rollback safe",
        ):
            self.assertIn(expected, flat)

    def test_pause_mouseion_go_back_creates_the_branch_and_restores_all_six_pins(
        self,
    ) -> None:
        text = self.runbook_texts["pause-mouseion-updates.md"]
        go_back = text.split("### Go back to an earlier build")[1].split(
            "### Last resort"
        )[0]
        flat = flat_text(go_back)
        for expected in (
            "git switch -c go-back-mouseion origin/main",
            "git push -u origin HEAD",
            "gh pr create --base main --head go-back-mouseion",
            "These are all six value occurrences in the three files.",
        ):
            self.assertIn(expected, flat)
        for path in (
            "clusters/homelab/applications/mouseion.yaml",
            "validation/catalog.json",
            "workloads/mouseion/release.yaml",
        ):
            self.assertIn(path, go_back)
        for value in (
            "`targetRevision`",
            "`chart.version`",
            "`chart.digest`",
            "`web.digest`",
            "`nlp.digest`",
            "`follow: hold`",
        ):
            self.assertIn(value, go_back)

    def test_pause_mouseion_last_resort_selects_pins_and_keeps_the_build_stopped(
        self,
    ) -> None:
        text = self.runbook_texts["pause-mouseion-updates.md"]
        last_resort = text.split("### Last resort: restore the database")[1].split(
            "### Resume automatic updates"
        )[0]
        flat = flat_text(last_resort)
        self.assertIn(
            "every learner change written after that restore point is lost", flat
        )
        assert_order(
            self,
            flat,
            "Identify the applied or attempted build",
            "Select and validate the earlier pins before restoring",
            "Keep the failed build from starting",
            "Stop Mouseion",
            "restore-mouseion-pins",
            "Restore the data with Mouseion stopped",
            "B4: restore",
            "Start the compatible version",
        )
        for expected in (
            "Both charts must have both annotations.",
            "If either chart lacks either annotation (`unknown`), or the applied "
            "or attempted chart, the restore point or the target pin set cannot "
            "be matched without doubt, hard stop: do not restore or start an "
            "earlier version; fix forward.",
            "The failed build can no longer start or restart.",
            "Leave the Application and its catalog entry absent until the start "
            "step.",
            "Every hard stop in K6 and B4 applies",
            "keep the earlier pins and `follow: hold` in "
            "`workloads/mouseion/release.yaml` unchanged",
            "the running chart version and web and NLP digests match the earlier "
            "target pins",
        ):
            self.assertIn(expected, flat)

    def test_pause_mouseion_states_the_life_05_rule_and_undoes_accidental_pause(
        self,
    ) -> None:
        text = self.runbook_texts["pause-mouseion-updates.md"]
        flat = flat_text(text)
        for expected in (
            "After a hard-gate failure of a planned Mouseion change, `LIFE-05` "
            "allows one source-level corrective attempt or 60 minutes of "
            "diagnosis, whichever comes first.",
            "Then restore the safe declaration: keep or set `follow: hold`, and "
            "restore the previous pins only when the migration comparison in Go "
            "back allows",
            "after a migration the hard stop remains, so fix forward or use the "
            "last resort",
            "Rerun the local gates",
            "and the end-to-end gates",
            "undo it with the Resume procedure (`follow: main`); never open "
            "another pause pull request",
        ):
            self.assertIn(expected, flat)

    def test_pause_mouseion_when_nothing_arrives_checks_jobs_and_both_repositories(
        self,
    ) -> None:
        text = self.runbook_texts["pause-mouseion-updates.md"]
        section = text.split("### When nothing arrives")[1].split(
            "## Expected results"
        )[0]
        flat = flat_text(section)
        for expected in (
            "gh workflow list --all --repo justin-hayes/mouseion",
            "gh workflow list --all --repo justin-hayes/alexandria-platform",
            "gh run view <run-id> --repo justin-hayes/mouseion --log-failed",
            "gh run view <run-id> --repo justin-hayes/mouseion \\",
            "--json jobs --jq",
            "--workflow update-mouseion.yml",
            "gh pr list --repo justin-hayes/alexandria-platform",
            "--workflow validate.yml --event pull_request \\ "
            "--branch automation/mouseion",
            "`gh workflow list --all` includes disabled workflows",
            "Scope every run read to its repository.",
            "`verify` runs after `publish`, so a failed `verify` job leaves the "
            "images and chart published",
            "Check the run's `plan`, check, `publish` and `verify` job results "
            "and the `publish` log before concluding",
            "that the updater opened or updated the `automation/mouseion` pull "
            "request, and that the `validate.yml` run of that pull request "
            "exists and passed before concluding",
        ):
            self.assertIn(expected, flat)
        # The updater's pull request starts `validate` itself.
        self.assertNotIn("workflow_dispatch", text)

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

    def test_every_node_restart_drains_the_node_first(self) -> None:
        # Without a drain, the Cilium operator is sent back to the Node that is
        # shutting down and leaves a rejected Pod each time.
        restarts = [
            line
            for text in self.runbook_texts.values()
            for line in "".join(bash_blocks(text)).replace("\\\n", " ").splitlines()
            if re.search(r"\btalosctl\b.*\sreboot\b", line)
        ]
        self.assertEqual(len(restarts), 3, restarts)
        for line in restarts:
            self.assertRegex(line, r"\sreboot --drain --wait\b")
        self.assertNotIn("--drain=false", "".join(self.runbook_texts.values()))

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


PYTHON_BUNDLE_STUB = """#!/usr/bin/env bash
echo "python3 $*" >> "$STUB_LOG"
case " $* " in
  *" verify "*)
    [ -z "${FAIL_VERIFY:-}" ] || exit 1 ;;
  *" restore "*)
    [ -z "${FAIL_RESTORE:-}" ] || exit 1
    prev=
    for arg in "$@"; do
      if [ "$prev" = "--to" ]; then
        mkdir -p "$arg/ansible/group_vars/all" "$arg/tofu" "$arg/tofu/external"
        : > "$arg/ansible/group_vars/all/bitwarden-vault.yml"
        if [ -z "${MISSING_RESTORE_FILE:-}" ]; then
          : > "$arg/ansible/group_vars/all/vault.yml"
        fi
        : > "$arg/tofu/terraform.tfstate"
        : > "$arg/tofu/terraform.tfvars"
        : > "$arg/tofu/external/terraform.tfstate"
        : > "$arg/tofu/external/terraform.tfvars"
      fi
      prev="$arg"
    done ;;
  *" create "*)
    [ -z "${FAIL_CREATE:-}" ] || exit 1
    [ -z "${CREATE_NO_OUTPUT:-}" ] || exit 0
    created="$RECOVERY_BUNDLE_DIR/alexandria-recovery-20990102T000000Z.tar.gz.gpg"
    [ -n "${SKIP_CREATE_FILE:-}" ] || : > "$created"
    echo "Created: $created" ;;
esac
"""


class ControlMachineBundleTests(BlockRunner):
    """The Control machine's restore and rebundle blocks fail closed."""

    BUNDLE = "alexandria-recovery-20990101T000000Z.tar.gz.gpg"
    NEW_BUNDLE = "alexandria-recovery-20990102T000000Z.tar.gz.gpg"

    def setUp(self) -> None:
        super().setUp()
        text = (DOCS / "control-machine.md").read_text(encoding="utf-8")
        step6 = text[text.index("#### 6.") : text.index("#### 7.")]
        restore, rebundle, _ = bash_blocks(step6)
        rebuild = text[text.index("### Rebuild after a loss") :].split("\n## ")[0]
        apply_block = one_block(
            rebuild,
            'tofu apply "$HOME/.cache/scratch/control01-create.plan"',
        )
        self.share = self.repo.parent / "share"
        self.share.mkdir()
        (self.share / self.BUNDLE).touch()
        self.restore = self.prepare(restore)
        self.rebundle = self.prepare(rebundle)
        self.apply_bundle = self.prepare(apply_block)
        self.stub("python3", PYTHON_BUNDLE_STUB)
        self.stub(
            "git",
            '#!/usr/bin/env bash\necho "git $*" >> "$STUB_LOG"\n',
        )
        self.stub(
            "findmnt",
            "#!/usr/bin/env bash\n"
            'if [ "${MOUNT_RC:-0}" != 0 ]; then exit "$MOUNT_RC"; fi\n'
            'printf "%s\\n" "${MOUNT_INFO:-192.168.0.189:/volume1/alexandria-recovery nfs4}"\n',
        )

    def prepare(self, block: str) -> str:
        return block.replace(
            "/home/justin/Code/alexandria-infra", str(self.repo)
        ).replace("/srv/alexandria-recovery", str(self.share))

    def reset_work(self) -> None:
        for root in (self.repo, self.home):
            for child in root.iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        (self.repo / "tofu").mkdir(parents=True)
        self.log.write_text("", encoding="utf-8")

    def python_lines(self) -> list[str]:
        return [
            line
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.startswith("python3 ")
        ]

    def test_restore_binds_verify_and_restore_to_the_same_bundle(self) -> None:
        result = self.run_blocks(self.restore)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        verify, restore = self.python_lines()
        self.assertIn("scripts/recovery_bundle.py verify --bundle ", verify)
        self.assertIn("scripts/recovery_bundle.py restore --to ", restore)
        self.assertEqual(
            verify.split("--bundle ", 1)[1],
            restore.split("--bundle ", 1)[1],
        )
        self.assertEqual(
            verify.split("--bundle ", 1)[1], f"{self.share}/{self.BUNDLE}"
        )
        for relative in (
            "ansible/group_vars/all/vault.yml",
            "ansible/group_vars/all/bitwarden-vault.yml",
            "tofu/terraform.tfstate",
            "tofu/terraform.tfvars",
            "tofu/external/terraform.tfstate",
            "tofu/external/terraform.tfvars",
        ):
            path = self.repo / relative
            self.assertTrue(path.is_file(), relative)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, relative)
        self.assertEqual(list(self.home.glob(".cache/scratch/alexandria-restore.*")), [])
        self.assertIn("git status --short", self.log.read_text(encoding="utf-8"))

    def test_restore_stops_on_a_missing_or_wrong_nfs_mount(self) -> None:
        for name, env in (
            ("findmnt fails", {"MOUNT_RC": "1"}),
            ("wrong source", {"MOUNT_INFO": "192.168.0.189:/volume1/other nfs4"}),
            ("wrong type", {"MOUNT_INFO": "192.168.0.189:/volume1/alexandria-recovery ext4"}),
            (
                "containing or extra field",
                {
                    "MOUNT_INFO": (
                        "192.168.0.189:/volume1/alexandria-recovery nfs4 extra"
                    )
                },
            ),
        ):
            with self.subTest(name):
                self.reset_work()
                result = self.run_blocks(self.restore, **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("STOP:", result.stdout + result.stderr)
                self.assertEqual(self.python_lines(), [])

    def test_restore_stops_on_verify_restore_or_install_failure(self) -> None:
        for name, env in (
            ("verify fails", {"FAIL_VERIFY": "1"}),
            ("restore fails", {"FAIL_RESTORE": "1"}),
            ("install fails", {"MISSING_RESTORE_FILE": "1"}),
        ):
            with self.subTest(name):
                self.reset_work()
                result = self.run_blocks(self.restore, **env)
                self.assertNotEqual(result.returncode, 0)
                lines = self.python_lines()
                if name == "verify fails":
                    self.assertEqual(len(lines), 1)
                    self.assertIn("verify", lines[0])
                else:
                    self.assertEqual(len(lines), 2)
                    self.assertIn("restore", lines[1])
                self.assertNotIn("git status", self.log.read_text(encoding="utf-8"))
                if name != "verify fails":
                    self.assertFalse(
                        (self.repo / "ansible/group_vars/all/vault.yml").exists()
                    )

    def test_rebundle_verifies_only_the_new_bundle_after_create(self) -> None:
        result = self.run_blocks(self.rebundle)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        create, verify = self.python_lines()
        self.assertIn(
            f"scripts/recovery_bundle.py create --source-root {self.repo}", create
        )
        self.assertEqual(
            verify,
            f"python3 scripts/recovery_bundle.py verify --bundle "
            f"{self.share}/{self.NEW_BUNDLE}",
        )

    def test_rebundle_does_not_verify_when_create_fails(self) -> None:
        for name, env in (
            ("create fails", {"FAIL_CREATE": "1"}),
            ("create prints nothing", {"CREATE_NO_OUTPUT": "1"}),
            ("create leaves no file", {"SKIP_CREATE_FILE": "1"}),
        ):
            with self.subTest(name):
                self.reset_work()
                result = self.run_blocks(self.rebundle, **env)
                self.assertNotEqual(result.returncode, 0)
                lines = self.python_lines()
                self.assertEqual(len(lines), 1, lines)
                self.assertIn("create", lines[0])
                if name != "create fails":
                    self.assertIn("STOP: create did not report a new bundle", result.stdout)

    def test_rebundle_stops_on_a_wrong_mount(self) -> None:
        result = self.run_blocks(
            self.rebundle,
            MOUNT_INFO="192.168.0.189:/volume1/other nfs4",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.python_lines(), [])

    def test_rebuild_apply_still_bundles_after_a_failed_apply_and_stops_on_bundle_failure(
        self,
    ) -> None:
        def plan_file() -> None:
            scratch = self.home / ".cache/scratch"
            scratch.mkdir(parents=True, exist_ok=True)
            (scratch / "control01-create.plan").write_text("plan\n", encoding="utf-8")

        with self.subTest("apply succeeds"):
            self.reset_work()
            plan_file()
            result = self.run_blocks(self.apply_bundle)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                [line.split()[2] for line in self.python_lines()],
                ["create", "verify"],
            )
        with self.subTest("apply fails part way"):
            self.reset_work()
            plan_file()
            result = self.run_blocks(self.apply_bundle, FAIL_APPLY="1")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("STOP: apply or new bundle failed", result.stdout)
            self.assertEqual(
                [line.split()[2] for line in self.python_lines()],
                ["create", "verify"],
            )
        with self.subTest("bundle create fails"):
            self.reset_work()
            plan_file()
            result = self.run_blocks(self.apply_bundle, FAIL_CREATE="1")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(
                [line.split()[2] for line in self.python_lines()],
                ["create"],
            )


NODES = ("node01", "node02", "node03")
FIREWALL_SOURCES = (
    "192.168.0.10/32",
    "192.168.0.11/32",
    "192.168.0.12/32",
    "192.168.0.17/32",
    "192.168.0.100/32",
    "10.42.0.0/16",
)
IMAGE = "proxmox_download_file.talos_image"


def talos(node: str, resource: str = "vm.vm") -> str:
    return f'module.talos_vm["{node}"].proxmox_virtual_environment_{resource}'


def replacement(
    nodes: tuple[str, ...] = NODES,
    gone: tuple[str, ...] = (),
    after: dict | None = None,
) -> list[dict]:
    """The changes of a plan that replaces these Talos VMs, stopped."""
    changes = []
    for node in nodes:
        actions = ("create",) if node in gone else ("delete", "create")
        stopped = {"started": False, "on_boot": False, **(after or {})}
        changes.append(change(talos(node), None, stopped, actions=actions))
        for resource in ("firewall_options.vm", "firewall_rules.allowed_sources"):
            changes.append(
                change(talos(node, resource), {}, {}, actions=("delete", "create"))
            )
    return changes


class RebuildRunner(BlockRunner):
    def setUp(self) -> None:
        super().setUp()
        self.text = (DOCS / "rebuild-from-empty-nodes.md").read_text(encoding="utf-8")
        self.commands = self.text.split("## Commands")[1].split("\n## ")[0]
        self.scratch = self.home / ".cache/scratch/switch-to-talos"
        self.helpers = (
            one_block(self.text, "plan_changes() {"),
            one_block(self.text, "stopped_nodes() {"),
            one_block(self.text, "plan_replacement() {"),
        )

    def assert_no_override_left(self) -> None:
        self.assertEqual(list(self.repo.rglob("stopped_override.tf")), [])


class ReplacementPlanTests(RebuildRunner):
    def setUp(self) -> None:
        super().setUp()
        self.stub("python3", '#!/usr/bin/env bash\necho "$*" >> "$STUB_LOG"\n')
        self.nodes = one_block(self.text, "NODES='node01 node02 node03'")
        self.plan = one_block(self.text, "plan_replacement $NODES")
        self.apply = one_block(
            self.text,
            'tofu apply -parallelism=1 "$HOME/.cache/scratch/switch-to-talos/rebuild.plan"',
        )
        self.saved = self.scratch / "rebuild.plan"

    def review(self, *before: str, **env: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("", encoding="utf-8")
        return self.run_blocks(*self.helpers, self.nodes, *before, self.plan, **env)

    def applied(self, **env: str) -> list[str]:
        self.log.write_text("", encoding="utf-8")
        self.run_blocks("cd tofu", self.apply, **env)
        return self.log.read_text(encoding="utf-8").splitlines()

    def assert_passes(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("STOP", result.stdout)
        self.assertIn("replaces exactly what was asked", result.stdout)
        self.assertTrue(self.saved.is_file())

    def assert_refused(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("STOP: no replacement to apply", result.stdout)
        self.assertNotIn("replaces exactly", result.stdout)
        self.assertFalse(self.saved.exists())
        self.assertFalse([x for x in self.applied() if x.startswith("applied:")])

    def test_the_right_replacement_passes_and_is_planned_stopped(self) -> None:
        image = change(IMAGE, None, {}, actions=("create",))
        untouched = change('module.standalone_vm["db01"].x', {}, {}, actions=("no-op",))
        for name, changes in (
            ("all three", replacement()),
            ("a VM already gone", replacement(gone=("node02",))),
            ("a new image", [*replacement(), image, untouched]),
        ):
            with self.subTest(name):
                self.set_plan(*changes)
                result = self.review()
                self.assert_passes(result)
                self.assertIn(talos("node01"), result.stdout)
        [plan] = [
            x
            for x in self.log.read_text(encoding="utf-8").splitlines()
            if x.startswith("plan ")
        ]
        self.assertEqual(
            plan,
            "plan "
            + " ".join(
                f"-replace={talos(node, resource)}"
                for node in NODES
                for resource in (
                    "vm.vm",
                    "firewall_options.vm",
                    "firewall_rules.allowed_sources",
                )
            )
            + f" -out={self.saved}{STOPPED}",
        )
        self.assert_no_override_left()
        self.assertEqual(self.scratch.stat().st_mode & 0o777, 0o700)

    def test_only_the_replacement_apply_runs_one_vm_at_a_time(self) -> None:
        applies = [
            line.strip()
            for line in self.text.splitlines()
            if line.strip().startswith("tofu apply")
        ]
        expected = (
            'tofu apply -parallelism=1 '
            '"$HOME/.cache/scratch/switch-to-talos/rebuild.plan"'
        )
        self.assertIn(expected, applies)
        self.assertIn(expected, self.apply)
        for line in applies:
            if line != expected:
                self.assertNotIn("-parallelism", line)

        self.scratch.mkdir(parents=True, exist_ok=True)
        for name in ("rebuild", "talos", "none"):
            (self.scratch / f"{name}.plan").write_text(f"{name}\n", encoding="utf-8")
        run = (
            self.apply,
            one_block(
                self.text,
                'tofu apply "$HOME/.cache/scratch/switch-to-talos/talos.plan"',
            ),
            one_block(
                self.text,
                'tofu apply "$HOME/.cache/scratch/switch-to-talos/none.plan"',
            ),
        )
        logged = []
        for block in run:
            self.log.write_text("", encoding="utf-8")
            result = self.run_blocks(block)
            self.assertEqual(result.returncode, 0, result.stderr)
            logged.extend(
                line
                for line in self.log.read_text(encoding="utf-8").splitlines()
                if line.startswith("apply ")
            )
        self.assertEqual(
            logged,
            [
                f"apply -parallelism=1 {self.scratch}/rebuild.plan",
                f"apply {self.scratch}/talos.plan",
                f"apply {self.scratch}/none.plan",
            ],
        )

    def test_a_wrong_or_incomplete_replacement_is_refused(self) -> None:
        good = replacement()
        update = ("update",)
        for name, changes in (
            ("one VM is not replaced", replacement(("node01", "node02"))),
            ("its firewall is not replaced", [c for c in good if c["address"] != talos("node03", "firewall_options.vm")]),
            ("a VM only updated", [change(talos("node01"), {}, {}), *good[1:]]),
            ("a VM only deleted", [change(talos("node01"), {}, None, actions=("delete",)), *good[1:]]),
            ("an extra VM", [*good, change('module.vm["node01"].proxmox_virtual_environment_vm.vm', {}, {"started": True}, actions=update)]),
            ("db01", [*good, change('module.standalone_vm["db01"].proxmox_virtual_environment_vm.vm', {}, {}, actions=update)]),
            ("an unexpected firewall resource", [*good, change("proxmox_virtual_environment_cluster_firewall.this", {}, {}, actions=update)]),
            ("a fourth Node's firewall", [*good, change(talos("node04", "firewall_rules.allowed_sources"), None, {}, actions=("create",))]),
            ("the image only deleted", [*good, change(IMAGE, {}, None, actions=("delete",))]),
            ("a VM would start", replacement(after={"started": True})),
            ("a VM would start at boot", replacement(after={"on_boot": True})),
            ("no changes", []),
        ):
            with self.subTest(name):
                self.set_plan(*changes)
                self.assert_refused(self.review())

    def test_an_unreadable_replacement_plan_is_refused(self) -> None:
        for name, env, answer in (
            ("tofu plan fails", {"FAIL_PLAN": "1"}, None),
            ("tofu show fails", {"FAIL_SHOW": "1"}, None),
            ("tofu show prints nothing", {}, ""),
            ("tofu show prints no plan", {}, "{}"),
            ("tofu show prints no JSON", {}, "Error: nope"),
        ):
            with self.subTest(name):
                self.set_plan(*replacement())
                if answer is not None:
                    self.plan_json.write_text(answer, encoding="utf-8")
                self.scratch.mkdir(parents=True, exist_ok=True)
                self.saved.write_text("old\n", encoding="utf-8")
                self.assert_refused(self.review(**env))
                self.assert_no_override_left()

    def test_one_node_is_replaced_with_the_others_out_of_the_plan(self) -> None:
        update = (DOCS / "update-talos-nodes.md").read_text(encoding="utf-8")
        one = one_block(update, "TARGET=(-target=")
        start = one_block(self.text, "plan_changes talos")
        self.set_plan(*replacement(("node02",)))
        result = self.review(one)
        self.assert_passes(result)
        [plan] = [
            x
            for x in self.log.read_text(encoding="utf-8").splitlines()
            if x.startswith("plan ")
        ]
        self.assertEqual(
            plan,
            f"plan -replace={talos('node02')}"
            f" -replace={talos('node02', 'firewall_options.vm')}"
            f" -replace={talos('node02', 'firewall_rules.allowed_sources')}"
            f' -target=module.talos_vm["node02"] -out={self.saved}{STOPPED}',
        )
        self.log.write_text("", encoding="utf-8")
        self.set_plan()
        self.assertEqual(self.run_blocks(*self.helpers, one, "cd tofu", start.replace("cd tofu\n", "")).returncode, 0)
        self.assertIn(
            f"plan -out={self.scratch}/talos.plan",
            self.log.read_text(encoding="utf-8").splitlines(),
        )

        # Without the target, the override stops the other two: refused.
        stop = change(talos("node01"), {"started": True}, {"started": False, "on_boot": False})
        self.set_plan(*replacement(("node02",)), stop)
        self.assert_refused(self.review(one, "TARGET=()"))
        self.assertIn("rebuild-from-empty-nodes.md#5-replace-the-three-talos-vms", update)
        self.assertIn("set `NODES=node02` on the Proxmox host", re.sub(r"\s+", " ", update))
        self.assertIn("### 5. Replace the three Talos VMs\n", self.text)

    def test_a_bundle_follows_the_apply_also_when_it_fails(self) -> None:
        for name, env in (("applied", {}), ("failed", {"FAIL_APPLY": "1"})):
            with self.subTest(name):
                self.set_plan(*replacement())
                self.assert_passes(self.review())
                log = self.applied(**env)
                self.assertEqual(
                    [x.split()[1] for x in log if x.startswith("scripts/")],
                    ["create", "verify"],
                )
                self.assertIn(f"create --source-root {self.repo}", "\n".join(log))
        flat = re.sub(r"\s+", " ", self.commands)
        self.assertIn("also when the apply failed part way", flat)
        self.assertIn("restore the newest bundle, never an older one", flat)
        self.assertLess(
            self.commands.index('switch-to-talos/rebuild.plan"\ncd ..'),
            self.commands.index("plan_changes talos"),
        )


class ProxmoxCheckTests(RebuildRunner):
    """The state comparison and the check of the new VMs, on a fake Proxmox."""

    ADDRESSES = {
        "node01": "101", "node02": "102", "node03": "103",
        "talos-node01": "201", "talos-node02": "202", "talos-node03": "203",
        "db01": "150",
    }

    def setUp(self) -> None:
        super().setUp()
        self.pve = self.home / "pve"
        self.pve.mkdir()
        self.stub(
            "qm",
            "#!/usr/bin/env bash\n"
            f'cd "{self.pve}"\n'
            'case "$1" in list) cat list ;; *) cat "$1_$2" ;; esac\n',
        )
        self.stub(
            "pvesh",
            "#!/usr/bin/env bash\n"
            f'cd "{self.pve}"\n'
            'vmid="${2#*/qemu/}"; cat "${2##*/}_${vmid%%/*}"\n',
        )
        self.state_json = self.home / "state.json"
        self.compare = one_block(self.text, "STATE_VMS=")
        self.listed = one_block(self.text, 'qm list | awk -v state="$STATE_VMS"')
        self.check = one_block(self.text, "pvesh")
        self.list_vms(self.ADDRESSES)
        for name, vmid in self.ADDRESSES.items():
            self.vm(vmid)

    def list_vms(self, vms: dict[str, str]) -> None:
        rows = "".join(f"{vmid} {name} stopped 8192 64.00 0\n" for name, vmid in vms.items())
        (self.pve / "list").write_text("VMID NAME STATUS MEM(MB) BOOTDISK(GB) PID\n" + rows)

    def vm(self, vmid: str, **changed: object) -> None:
        rules = [
            {"type": "in", "action": "ACCEPT", "iface": "net0", "source": source, "enable": 1}
            for source in FIREWALL_SOURCES
        ]
        answers = {
            "status": "status: stopped\n",
            "config": "name: x\nnet0: virtio=02:00:00:00:00:01,bridge=vmbr0,firewall=1\n",
            "options": json.dumps({"enable": 1, "policy_in": "DROP"}),
            "rules": json.dumps(rules),
            **changed,
        }
        for part, answer in answers.items():
            path = self.pve / f"{part}_{vmid}"
            if answer is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(answer if isinstance(answer, str) else json.dumps(answer))

    def state(self, vms: dict[str, str]) -> None:
        resources = [
            {"type": "proxmox_virtual_environment_vm", "values": {"vm_id": int(vmid), "name": name}}
            for name, vmid in vms.items()
        ]
        resources.append({"type": "proxmox_download_file", "values": {}})
        self.state_json.write_text(
            json.dumps(
                {
                    "format_version": "1.0",
                    "values": {"root_module": {"child_modules": [{"resources": [r]} for r in resources]}},
                }
            )
        )

    def compared(self) -> str:
        result = self.run_blocks(self.compare, STATE_JSON=str(self.state_json))
        lines = [x for x in result.stdout.splitlines() if x.startswith("STATE_VMS=")]
        return result.stdout + self.run_blocks(*lines, self.listed).stdout

    def test_every_node_vm_must_be_in_the_state(self) -> None:
        nodes = {k: v for k, v in self.ADDRESSES.items() if k != "db01"}
        self.state(nodes)
        output = self.compared()
        self.assertIn("the state matches Proxmox", output)
        self.assertNotIn("STOP", output)
        for name, state in (
            ("an older state knows the old VM", {**nodes, "talos-node02": "902"}),
            ("an old Node VM is unknown", {k: v for k, v in nodes.items() if k != "node01"}),
            ("an empty state", {}),
        ):
            with self.subTest(name):
                self.state(state)
                output = self.compared()
                self.assertIn("STOP: not in the state: VM ", output)
                self.assertNotIn("the state matches Proxmox", output)
        self.state(nodes)
        for name, state in (("no answer", ""), ("not a state", "{}")):
            with self.subTest(name):
                self.state_json.write_text(state)
                output = self.compared()
                self.assertIn("STOP: the state cannot be read", output)
                self.assertNotIn("the state matches Proxmox", output)
        with self.subTest("qm list fails"):
            self.state(nodes)
            (self.pve / "list").unlink()
            output = self.compared()
            self.assertIn("STOP: qm list shows no VM", output)
            self.assertNotIn("the state matches Proxmox", output)

    def test_the_state_left_by_the_failed_attempt_stops(self) -> None:
        nodes = {k: v for k, v in self.ADDRESSES.items() if k != "db01"}
        self.state({**nodes, "talos-node01": "202"})
        self.list_vms({k: v for k, v in self.ADDRESSES.items() if k != "talos-node01"})
        output = self.compared()
        self.assertIn(
            "STOP: state entries talos-node01 and talos-node02 share VM ID 202 "
            "(Proxmox VM talos-node02)",
            output.splitlines(),
        )
        self.assertNotIn("the state matches Proxmox", output)

    def test_an_id_belonging_to_another_vm_stops_without_a_duplicate(self) -> None:
        nodes = {k: v for k, v in self.ADDRESSES.items() if k != "db01"}
        with self.subTest("a Talos Node"):
            self.state({
                k: ("150" if k == "talos-node01" else v)
                for k, v in nodes.items()
            })
            self.list_vms({k: v for k, v in self.ADDRESSES.items() if k != "talos-node01"})
            output = self.compared()
            self.assertIn(
                "STOP: state entry talos-node01 has VM ID 150, which belongs to "
                "Proxmox VM db01",
                output.splitlines(),
            )
            self.assertNotIn("the state matches Proxmox", output)
        with self.subTest("db01"):
            self.state(self.ADDRESSES)
            self.list_vms({
                **{k: v for k, v in self.ADDRESSES.items() if k != "db01"},
                "db01-old": "150",
            })
            output = self.compared()
            self.assertIn(
                "STOP: state entry db01 has VM ID 150, which belongs to "
                "Proxmox VM db01-old",
                output.splitlines(),
            )
            self.assertNotIn("the state matches Proxmox", output)

    def test_a_vm_missing_from_proxmox_passes(self) -> None:
        nodes = {k: v for k, v in self.ADDRESSES.items() if k != "db01"}
        self.state(nodes)
        self.list_vms({k: v for k, v in self.ADDRESSES.items() if k != "talos-node02"})
        output = self.compared()
        self.assertIn("the state matches Proxmox", output.splitlines())
        self.assertNotIn("STOP", output)

    def test_a_stale_state_entry_is_repaired_in_order(self) -> None:
        flat = flat_text(self.text)
        repair = flat[flat.index("If a state entry points at the wrong VM"):]
        repair = repair[:repair.index("A new VM's firewall")]
        block = one_block(self.text, "tofu state rm")
        for expected in (
            "cd tofu",
            "tofu state rm 'module.talos_vm[\"node01\"]'",
            "cd ..",
            'recovery_bundle.py create --source-root "$(pwd)"',
            "recovery_bundle.py verify",
        ):
            self.assertIn(expected, block)
        assert_order(
            self,
            repair,
            "tofu state rm",
            "recovery_bundle.py create",
            "recovery_bundle.py verify",
            "Repeat the comparison",
        )
        for expected in (
            "The stale entry is the one whose name differs from the VM's name",
            "talos-node01",
            "talos-node02",
            "talos-node03",
            "db01",
            "obj01",
            "Never remove the VM",
            "The older bundle holds the wrong state and must not be restored",
        ):
            self.assertIn(expected, repair)

    def test_the_repair_stops_at_the_first_failed_step(self) -> None:
        block = one_block(self.text, "tofu state rm")
        self.stub(
            "tofu",
            "#!/usr/bin/env bash\n"
            'echo "tofu $* in ${PWD##*/}" >> "$STUB_LOG"\n'
            '[ -z "${FAIL_STATE_RM:-}" ] || exit 1\n',
        )
        self.stub(
            "python3",
            "#!/usr/bin/env bash\n"
            'echo "python3 $* in ${PWD##*/}" >> "$STUB_LOG"\n'
            'case " $* " in\n'
            '  *" create "*) [ -z "${FAIL_CREATE:-}" ] || exit 1 ;;\n'
            '  *" verify "*) [ -z "${FAIL_VERIFY:-}" ] || exit 1 ;;\n'
            "esac\n",
        )
        state_rm = 'tofu state rm module.talos_vm["node01"] in tofu'
        create = (
            f"python3 scripts/recovery_bundle.py create --source-root "
            f"{self.repo} in repo"
        )
        verify = "python3 scripts/recovery_bundle.py verify in repo"
        for name, env, expected in (
            ("state rm fails", {"FAIL_STATE_RM": "1"}, [state_rm]),
            ("bundle create fails", {"FAIL_CREATE": "1"}, [state_rm, create]),
            (
                "bundle verify fails",
                {"FAIL_VERIFY": "1"},
                [state_rm, create, verify],
            ),
        ):
            with self.subTest(name):
                self.log.write_text("", encoding="utf-8")
                result = self.run_blocks(block, **env)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(
                    self.log.read_text(encoding="utf-8").splitlines(), expected
                )

    def test_wrong_state_stops_do_not_allow_destroying_a_vm(self) -> None:
        flat = flat_text(self.text)
        repair = flat[flat.index("If a state entry points at the wrong VM"):]
        repair = repair[:repair.index("A new VM's firewall")]
        self.assertIn("repair the state only and do not destroy any VM", repair)
        self.assertIn("stop and change nothing", repair)
        destructive = repair.index("qm destroy <vmid>")
        self.assertLess(repair.index("stop and change nothing"), destructive)
        self.assertLess(
            repair.index("Repeat the comparison with Proxmox above."), destructive
        )
        family = repair[
            repair.index("If `qm list` printed `STOP: not in the state: VM ...`") :
            destructive
        ]
        for expected in (
            "STOP: not in the state: VM ...",
            "STOP: the state cannot be read",
            "STOP: qm list shows no VM",
            "restore the newest bundle",
            "after confirming no state entry names it",
        ):
            self.assertIn(expected, family)

    def test_new_vms_are_stopped_and_firewalled_before_they_start(self) -> None:
        result = self.run_blocks(self.check)
        self.assertEqual(
            result.stdout,
            "".join(f"talos-{node}: stopped and firewalled\n" for node in NODES),
            result.stderr,
        )
        sources = re.search(
            r"talos_firewall_sources = \[(.*?)\]",
            (ROOT / "tofu/main.tf").read_text(encoding="utf-8"),
            re.DOTALL,
        ).group(1)
        self.assertEqual(set(re.findall(r'"([^"]+)"', sources)), set(FIREWALL_SOURCES))
        good = json.loads((self.pve / "rules_202").read_text())
        for name, changed in (
            ("running", {"status": "status: running\n"}),
            ("no firewall on net0", {"config": "net0: virtio=02:00:00:00:00:01,bridge=vmbr0\n"}),
            ("firewall=0", {"config": "net0: virtio,bridge=vmbr0,firewall=0\n"}),
            ("firewall disabled", {"options": {"policy_in": "DROP"}}),
            ("input accepted", {"options": {"enable": 1, "policy_in": "ACCEPT"}}),
            ("no rules", {"rules": []}),
            ("a source is missing", {"rules": good[1:]}),
            ("a seventh source", {"rules": [*good, {**good[0], "source": "0.0.0.0/0"}]}),
            ("a rule is off", {"rules": [{**good[0], "enable": 0}, *good[1:]]}),
            ("pvesh fails", {"options": None}),
        ):
            with self.subTest(name):
                self.vm("202", **changed)
                output = self.run_blocks(self.check).stdout
                self.assertIn("STOP: talos-node02: ", output)
                self.assertNotIn("talos-node02: stopped and", output)
                self.vm("202")
        with self.subTest("the Control machine source is missing"):
            self.vm(
                "202",
                rules=[
                    rule for rule in good if rule["source"] != "192.168.0.17/32"
                ],
            )
            output = self.run_blocks(self.check).stdout
            self.assertIn(
                "STOP: talos-node02: rules do not admit exactly the six sources",
                output,
            )
            self.assertNotIn("talos-node02: stopped and", output)
            self.vm("202")
        with self.subTest("the VM is missing"):
            self.list_vms({k: v for k, v in self.ADDRESSES.items() if k != "talos-node02"})
            self.assertIn("STOP: talos-node02: ", self.run_blocks(self.check).stdout)
        with self.subTest("one Node, the others running"):
            self.list_vms(self.ADDRESSES)
            self.vm("201", status="status: running\n")
            self.assertEqual(
                self.run_blocks(self.check, NODES="node02").stdout,
                "talos-node02: stopped and firewalled\n",
            )


class SplitDnsFromARunbookTests(BlockRunner):
    """The section that the rebuild links to."""

    def setUp(self) -> None:
        super().setUp()
        self.split = (DOCS / "private-dns-split.md").read_text(encoding="utf-8")
        section = self.split.split("### Rebuilt cluster or new private DNS address")[1]
        self.section = section.split("\n## ")[0]
        step1 = one_block(self.split, "read -rsp")
        # Each prompt reads the next line, as it reads what the operator types.
        self.step1 = re.sub(r"(?m)^( *read -rsp .*)$", r"\1\nthrowaway", step1)
        self.step2 = one_block(self.split, "service-before.json")
        self.stub("curl", "#!/usr/bin/env bash\ncat >/dev/null; echo '{}'\n")
        self.stub(
            "kubectl",
            "#!/usr/bin/env bash\n"
            """echo '{"status":{"loadBalancer":{"ingress":[{"ip":"100.64.0.207"}]}}}'\n""",
        )
        self.stub(
            "argocd",
            "#!/usr/bin/env bash\n"
            'if [ "$5" = 1 ]; then echo "${ANSWER:-No}"; [ "${ANSWER:-No}" = Yes ]; else echo Yes; fi\n',
        )
        tfvars = self.repo / "tofu/external/terraform.tfvars"
        tfvars.parent.mkdir()
        tfvars.write_text('private_dns_address = "100.64.0.207"\n')

    def test_the_section_works_in_the_current_checkout_and_leaves_the_shell(self) -> None:
        self.assertNotIn("\ncd ", "\n" + self.step1.replace("   ", ""))
        enter = one_block(self.section, "bash")
        self.assertEqual(enter.strip(), "bash")
        flat = re.sub(r"\s+", " ", self.section)
        for expected in ("run step 1, then step 2", "`exit` back to your runbook"):
            self.assertIn(expected, flat)
        for name in ("rebuild-from-empty-nodes.md",):
            runbook = (DOCS / name).read_text(encoding="utf-8")
            self.assertIn(
                "private-dns-split.md#rebuilt-cluster-or-new-private-dns-address",
                runbook,
                name,
            )
            rbac = one_block(runbook, "rbac can")
            with self.subTest(name):
                # Pasted into one terminal: the section, then the sign-in proof.
                pasted = "\n".join(
                    (enter, self.step1, self.step2, 'echo "in $-"', "exit", rbac, 'echo "alive $-"')
                )
                result = self.run_blocks("bash --norc -s", stdin=pasted)
                output = result.stdout.splitlines()
                self.assertIn("Live and configured private_dns_address match", output, result.stderr)
                [inside] = [x for x in output if x.startswith("in ")]
                [after] = [x for x in output if x.startswith("alive ")]
                self.assertIn("e", inside)
                self.assertNotIn("e", after.split()[1])
                self.assertEqual(output[-3:-1], ["Yes", "No"])

                # Even a shell with `set -e` survives the expected denial.
                result = self.run_blocks("set -euo pipefail", rbac, "echo alive")
                self.assertIn("No\nalive\n", result.stdout)
                allowed = self.run_blocks(rbac, ANSWER="Yes").stdout
                self.assertIn("STOP: user ID 1 is allowed", allowed)

    def test_a_mismatch_stops_only_the_shell_of_the_section(self) -> None:
        (self.repo / "tofu/external/terraform.tfvars").write_text(
            'private_dns_address = "100.64.0.1"\n'
        )
        pasted = "\n".join(("bash", self.step1, self.step2, 'echo "alive $?"'))
        result = self.run_blocks("bash --norc -s", stdin=pasted)
        self.assertIn("STOP: live private DNS Service address", result.stderr)
        self.assertRegex(result.stdout, r"(?m)^alive ")


class TalosRebuildTests(RebuildRunner):
    def test_the_rebuild_replaces_the_talos_vms(self) -> None:
        parts = (
            "playbooks/control-machine-check.yml",
            "get pv,pvc -A",
            "recovery_bundle.py restore --to",
            "scripts/talos_config.py",
            "STATE_VMS=",
            "python3 scripts/certificate_limit.py",
            "plan_replacement $NODES",
            "tofu apply",
            "pvesh",
            "plan_changes talos",
            "ansible 192.168.0.15 -i inventory.yml",
            "playbooks/site.yml --limit localhost",
            "scripts/issue-readonly-credential.sh",
            "playbooks/storage-restart-check.yml",
            "--verdict PlatformReady --report",
            "tee ~/.cache/scratch/switch-to-talos/finish",
            "--verdict BootstrapReady --report",
            "--verdict MouseionReady --report",
            "plan_changes after",
            "recovery_bundle.py create --source-root /home",
        )
        positions = [self.commands.index(part) for part in parts]
        self.assertEqual(positions, sorted(positions), parts)
        self.assertLess(
            self.commands.index("playbooks/control-machine-check.yml"),
            self.commands.index("tee ~/.cache/scratch/switch-to-talos/start"),
        )
        for gone in ("reset.yml", "Template"):
            self.assertNotIn(gone, self.text)
        flat = re.sub(r"\s+", " ", self.text)
        self.assertIn(
            "Stop if a claim holds data that cannot be downloaded again", flat
        )
        self.assertIn("pinned Talos image", flat)

    def test_the_certificate_limit_is_checked_before_the_vms_are_replaced(self) -> None:
        block = one_block(self.commands, "scripts/certificate_limit.py")
        before, after = self.commands.split(block)
        for destroys in ("plan_replacement $NODES", "tofu apply"):
            self.assertNotIn(destroys, before)
            self.assertIn(destroys, after)
        # A retry starts at the comparison with Proxmox, so it passes the check.
        self.assertIn("STATE_VMS=", before)

        for code in (0, 1, 2):
            with self.subTest(code):
                self.stub("python3", f"#!/usr/bin/env bash\nexit {code}\n")
                self.assertEqual(
                    self.run_blocks(block).stdout,
                    f"STOP: exit {code}, replace no VM\n" if code else "",
                )

        step = flat_text(self.commands.split("\n### 5. ")[1].split("\n### ")[0])
        for expected in (
            "Go on only if it exits 0",
            "**Exit 1:** none is available. Wait until the printed UTC time",
            "**Exit 2:** it cannot tell. Run the check again later",
            "Never count by hand or go on without an answer",
            "its Gateway no longer serves HTTPS, and it is being rebuilt for that reason",
            "A retry after the old VMs were replaced counts as lost too,"
            " unless the new Gateway already serves HTTPS",
            "at most about 34 hours later, apps have no HTTPS, `PlatformReady` is"
            " withheld and the four-hour bound is missed",
        ):
            self.assertIn(expected, step)

    def test_a_lost_cluster_requests_its_certificate_again(self) -> None:
        for name in ("kubectl", "cmctl"):
            self.stub(name, f'#!/usr/bin/env bash\necho "{name} $*" >> "$STUB_LOG"\n')
        step = self.commands.split("\n### 8. ")[1].split("\n### ")[0]
        result = self.run_blocks(
            one_block(step, "get certificate wildcard-apps"),
            one_block(step, "cmctl renew"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        read, renew = self.log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            read.startswith(
                "kubectl --context alexandria-talos -n platform-gateway"
                " get certificate wildcard-apps -o jsonpath="
            ),
            read,
        )
        self.assertEqual(
            renew,
            "cmctl renew --context alexandria-talos -n platform-gateway wildcard-apps",
        )

    def test_a_bundle_follows_every_apply_also_when_it_fails(self) -> None:
        self.stub("python3", '#!/usr/bin/env bash\necho "$*" >> "$STUB_LOG"\n')
        self.scratch.mkdir(parents=True, mode=0o700)
        applies = [b for b in bash_blocks(self.commands) if "tofu apply" in b]
        self.assertEqual(len(applies), 3)
        for name in ("rebuild", "talos", "none"):
            (self.scratch / f"{name}.plan").write_text(f"{name}\n", encoding="utf-8")
        for block in applies:
            for env in ({}, {"FAIL_APPLY": "1"}):
                with self.subTest(block, **env):
                    self.log.write_text("", encoding="utf-8")
                    result = self.run_blocks("cd tofu", block, **env)
                    log = self.log.read_text(encoding="utf-8").splitlines()
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(log[0].startswith("apply "), log)
                    self.assertEqual(
                        [x for x in log if x.startswith("scripts/")],
                        [
                            f"scripts/recovery_bundle.py create --source-root {self.repo}",
                            "scripts/recovery_bundle.py verify",
                        ],
                    )

    def test_a_probe_that_answers_stops_the_talos_vms(self) -> None:
        self.stub("python3", "#!/usr/bin/env bash\n")
        probe = self.commands.split("ansible 192.168.0.15")[-1].split("\n### ")[0]
        flat = re.sub(r"\s+", " ", probe)
        self.assertIn("If one answers, stop", flat)
        self.assertIn("Never configure a Node that the LAN can reach", flat)
        self.scratch.mkdir(parents=True, mode=0o700)
        result = self.run_blocks(
            *self.helpers,
            one_block(probe, "stopped_nodes plan_changes none"),
            one_block(probe, "none.plan\""),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"applied: plan -out={self.scratch}/none.plan{STOPPED}",
            self.log.read_text(encoding="utf-8"),
        )
        self.assert_no_override_left()

    def test_without_the_override_file_nothing_is_planned(self) -> None:
        (self.repo / "tofu/stopped_override.tf").mkdir()
        result = self.run_blocks(
            *self.helpers, "cd tofu", "stopped_nodes plan_changes none"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("STOP: no override file", result.stdout)
        self.assertEqual(self.log.read_text(encoding="utf-8"), "")

    def test_every_block_of_a_rebuild_runs_in_order(self) -> None:
        record = '#!/usr/bin/env bash\necho "{name} $* in ${{PWD##*/}}" >> "$STUB_LOG"\n'
        for name in ("findmnt", "git", "ansible", "ansible-playbook", "tailscale",
                     "talosctl", "timeout"):
            self.stub(name, record.format(name=name))
        self.stub("ansible-vault", record.format(name="ansible-vault"))
        self.stub(
            "argocd",
            record.format(name="argocd") + 'case "$*" in *"can 1 "*) exit 1 ;; esac\n',
        )
        self.stub(
            "kubectl",
            record.format(name="kubectl")
            + 'case "$*" in *osImage*) for n in 1 2 3; do'
            ' echo "node0$n Talos (v1.2.3) v4.5.6"; done ;; esac\n',
        )
        self.stub(
            "python3",
            record.format(name="python3")
            + f'if [ "$1" = - ]; then exec {sys.executable} "$@"; fi\n'
            'if [ "$1" = -c ]; then cat; fi\n'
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
        vms = "".join(f"20{n} talos-node0{n} stopped 8192 64.00 0\n" for n in (1, 2, 3))
        self.stub(
            "qm",
            "#!/usr/bin/env bash\n"
            'case "$1" in\n'
            f"  list) printf '%s' 'VMID NAME STATUS\n{vms}' ;;\n"
            "  status) echo 'status: stopped' ;;\n"
            "  config) echo 'net0: virtio,bridge=vmbr0,firewall=1' ;;\n"
            "esac\n",
        )
        rules = json.dumps(
            [
                {"type": "in", "action": "ACCEPT", "iface": "net0", "source": source, "enable": 1}
                for source in FIREWALL_SOURCES
            ]
        )
        self.stub(
            "pvesh",
            "#!/usr/bin/env bash\n"
            'case "$2" in\n'
            """  */options) echo '{"enable":1,"policy_in":"DROP"}' ;;\n"""
            f"  */rules) echo '{rules}' ;;\n"
            "esac\n",
        )
        replace = self.repo.parent / "replace.json"
        replace.write_text(
            json.dumps({"format_version": "1.2", "resource_changes": replacement()})
        )
        state = self.repo.parent / "state.json"
        state.write_text('{"format_version": "1.0"}')
        # The last two blocks of the probe step run only when a probe answers.
        probe = self.commands.split("ansible 192.168.0.15")[-1].split("\n### ")[0]
        failure = bash_blocks(probe)
        # The repair block runs only after a STOP for a stale state entry.
        repair = [b for b in bash_blocks(self.commands) if "tofu state rm" in b]
        # These blocks run only without a certificate after a lost cluster.
        no_certificate = [
            b for b in bash_blocks(self.commands) if "certificate wildcard-apps" in b
            or "cmctl renew" in b
        ]
        self.assertEqual(len(no_certificate), 2)
        blocks = [
            b
            for b in bash_blocks(self.commands)
            if b not in failure and b not in repair and b not in no_certificate
        ]
        result = self.run_blocks(
            *blocks,
            'echo "ended in ${PWD##*/}"',
            stdin="throwaway\n",
            REPLACE_JSON=str(replace),
            STATE_JSON=str(state),
            STATE_VMS=" ".join(f"20{n}:talos-node0{n}" for n in (1, 2, 3)),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("STOP ", result.stdout)
        self.assertNotIn("STOP:", result.stdout)
        self.assertEqual(result.stderr.count("No such file"), 0, result.stderr)
        self.assertIn("Talos secrets: valid", result.stdout)
        self.assertIn("ended in repo", result.stdout)
        log = self.log.read_text(encoding="utf-8")
        for expected in (
            "ansible-playbook -i inventory.yml --ask-vault-pass"
            " playbooks/control-machine-check.yml --limit localhost in ansible",
            "ansible-playbook -i inventory.yml --ask-vault-pass playbooks/site.yml"
            " --limit localhost in ansible",
            "python3 scripts/recovery_bundle.py create --source-root",
            "issue-readonly  in repo",
        ):
            self.assertIn(expected, log)
        [replaced] = [x for x in log.splitlines() if x.startswith("applied: plan -replace=")]
        assert_order(
            self, log, "python3 scripts/certificate_limit.py in repo", replaced
        )
        self.assertTrue(replaced.endswith(STOPPED), replaced)
        self.assertIn(f"applied: plan -out={self.scratch}/talos.plan\n", log)
        self.assert_no_override_left()
        self.assertIn("replaces exactly what was asked", result.stdout)
        self.assertEqual(result.stdout.count(": stopped and firewalled"), 3)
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
        self.assertNotIn("reset.yml", rollback)

    def test_the_proxmox_token_is_read_hidden_and_never_typed_into_a_command(
        self,
    ) -> None:
        for name in ("update-talos-nodes.md", "rebuild-from-empty-nodes.md"):
            text = self.read(name)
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

    def test_a_rebuild_does_not_end_an_old_read_only_credential(self) -> None:
        flat = re.sub(r"\s+", " ", self.read("readonly-credential.md"))
        self.assertNotIn("A rebuilt cluster has a new CA", flat)
        self.assertIn("same `vault_talos_secrets` keeps the CA", flat)

    def test_break_glass_links_the_admin_entry_renewal(self) -> None:
        text = self.read("break-glass-argocd-port-forward.md")
        self.assertIn(
            "(update-talos-nodes.md#once-a-year)",
            text.split("## Prerequisites")[1].split("\n## ")[0],
        )
        self.assertIn("\n### Once a year\n", self.read("update-talos-nodes.md"))

    def test_the_readme_links_the_talos_bootstrap_ready_report(self) -> None:
        flat = re.sub(r"\s+", " ", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertNotIn("Argo CD, proven at `BootstrapReady`", flat)
        self.assertIn("`BootstrapReady` is granted on Talos", flat)
        self.assertIn("20261228T145243Z-BootstrapReady.md", flat)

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
        for gone in (
            "playbooks/reset.yml",
            "playbooks/site.yml",
            "tofu destroy",
        ):
            self.assertNotIn(gone, text)

    def test_the_build_spec_creates_vms_only_on_an_empty_host(self) -> None:
        text = (ROOT / "docs/spec/build-spec.md").read_text(encoding="utf-8")
        self.assertIn("(../platform/rebuild-from-empty-nodes.md)", text)
        self.assertLess(text.index("qm list"), text.index("tofu apply"))
        check = one_block(text, "qm list")
        header = "VMID NAME STATUS\\n"
        for name, listed, stops in (
            ("empty host", "", False),
            ("only others", header + "200 db01 running\\n", False),
            ("old Node", header + "101 node01 stopped\\n", True),
            ("Talos Node", header + "203 talos-node03 running\\n", True),
        ):
            with self.subTest(name):
                self.stub("qm", f"#!/usr/bin/env bash\nprintf '{listed}'\n")
                result = self.run_blocks(check)
                self.assertEqual("STOP" in result.stdout, stops, result.stderr)
                self.assertEqual("no Node VM exists" in result.stdout, not stops)
        self.stub("qm", "#!/usr/bin/env bash\nexit 1\n")
        result = self.run_blocks(check)
        self.assertIn("STOP", result.stdout)
        self.assertNotIn("no Node VM exists", result.stdout)

        helper = one_block(text, "stopped_nodes() {")
        self.assertEqual(
            helper, one_block(self.read("rebuild-from-empty-nodes.md"), "stopped_nodes() {")
        )
        self.run_blocks(helper, one_block(text, "tofu apply"), stdin="throwaway-token\n")
        self.assertEqual(
            self.log.read_text(encoding="utf-8").splitlines(),
            ["init", f"apply{STOPPED}"],
        )
        self.assertFalse((self.repo / "tofu/stopped_override.tf").exists())

    def test_a_lost_host_keeps_the_new_state_and_joins_the_rebuild(self) -> None:
        text = (ROOT / "docs/spec/build-spec.md").read_text(encoding="utf-8")
        rebuild = self.read("rebuild-from-empty-nodes.md")
        order = ("qm list", "recovery_bundle.py restore", "tofu apply",
                 "recovery_bundle.py create")
        positions = [text.index(part) for part in order]
        self.assertEqual(positions, sorted(positions), order)
        flat = flat_text(text)
        self.assertIn("lists the lost host's VMs", flat)
        self.assertIn("from step 1, in the same checkout, and skip step 3", flat)
        step = flat_text(rebuild.split("\n### 3.")[1].split("\n### ")[0])
        self.assertIn("After a lost host", step)
        self.assertIn("skip this step", step)

    def test_the_build_spec_names_the_pinned_tools(self) -> None:
        text = (ROOT / "docs/spec/build-spec.md").read_text(encoding="utf-8")
        versions = (ROOT / "tofu/versions.tofu").read_text(encoding="utf-8")
        [tofu] = re.findall(r'required_version = "([^"]+)"', versions)
        self.assertIn(f"OpenTofu {tofu}", text)
        workflow = (ROOT / ".github/workflows/validate.yml").read_text(encoding="utf-8")
        for package in ("kubernetes", "ansible-core"):
            [pin] = set(re.findall(rf"{package}==[0-9.]+", workflow))
            self.assertIn(pin, text)
        self.assertNotIn("terraform (", text)


class LostHostTests(BlockRunner):
    """The build spec's blocks with the real recovery bundle and a throwaway
    state: only Proxmox and OpenTofu are stubbed."""

    EXTERNAL_TFVARS = (
        'desec_token_id = "throwaway"\n'
        'tailnet_operator_login = "operator@example.com"\n'
        'tailnet_hosts = {\n  dev01 = "100.64.0.10"\n}\n'
        "tailnet_shared_access = []\n"
        'private_dns_address = "100.64.0.20"\n'
    )

    def setUp(self) -> None:
        super().setUp()
        self.text = (ROOT / "docs/spec/build-spec.md").read_text(encoding="utf-8")
        self.share = self.repo.parent / "share"
        self.share.mkdir()
        # A clean checkout: tracked files only.
        for name in ("scripts", "docs"):
            (self.repo / name).symlink_to(ROOT / name)
        self.stub(
            "python3",
            f'#!/usr/bin/env bash\nexec {sys.executable} "$@"'
            " --passphrase-fd 3 3<<<throwaway\n",
        )
        self.stub(
            "findmnt",
            "#!/usr/bin/env bash\n"
            "echo '192.168.0.189:/volume1/alexandria-recovery nfs4'\n",
        )
        self.stub(
            "tofu",
            "#!/usr/bin/env bash\n"
            'echo "$* in ${PWD##*/}" >> "$STUB_LOG"\n'
            'if [ "$1" = apply ]; then\n'
            "  echo new-host > terraform.tfstate\n"
            '  [ -z "${FAIL_APPLY:-}" ]\n'
            "fi\n",
        )
        old = self.repo.parent / "old"
        self.files = {
            "ansible/group_vars/all/vault.yml": "vault\n",
            "ansible/group_vars/all/bitwarden-vault.yml": "bitwarden\n",
            "tofu/terraform.tfvars": 'node = "throwaway"\n',
            "tofu/terraform.tfstate": "lost-host\n",
            "tofu/terraform.tfstate.backup": "lost-host-backup\n",
            "tofu/external/terraform.tfstate": "external\n",
            "tofu/external/terraform.tfvars": self.EXTERNAL_TFVARS,
        }
        for relative, content in self.files.items():
            path = old / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        (old / "docs").symlink_to(ROOT / "docs")
        self.bundle("create", "--source-root", str(old))

    def bundle(self, *arguments: str) -> None:
        subprocess.run(
            [sys.executable, str(ROOT / "scripts/recovery_bundle.py"), *arguments,
             "--passphrase-fd", "0"],
            input="throwaway\n",
            env={**os.environ, "RECOVERY_BUNDLE_DIR": str(self.share)},
            check=True,
            capture_output=True,
            text=True,
            timeout=300,
        )

    def block(self, marker: str) -> str:
        return one_block(self.text, marker).replace(
            "/srv/alexandria-recovery", str(self.share)
        )

    def newest(self) -> dict[str, str]:
        target = Path(tempfile.mkdtemp(dir=self.repo.parent))
        self.bundle("restore", "--to", str(target))
        return {
            name: (target / name).read_text(encoding="utf-8")
            for name in self.files
            if (target / name).exists()
        }

    def test_the_bundle_made_after_the_apply_holds_only_the_new_state(self) -> None:
        for name, env in (("applied", {}), ("applied in part", {"FAIL_APPLY": "1"})):
            with self.subTest(name):
                shutil.rmtree(self.repo / "tofu", ignore_errors=True)
                shutil.rmtree(self.repo / "ansible", ignore_errors=True)
                (self.repo / "tofu").mkdir()
                old = set(self.share.iterdir())
                result = self.run_blocks(
                    self.block("recovery_bundle.py restore"),
                    'echo "STATE: $(ls tofu/*.tfstate* 2>/dev/null)"',
                    self.block("stopped_nodes() {"),
                    self.block("tofu apply"),
                    self.block("recovery_bundle.py create"),
                    stdin="throwaway-token\n",
                    # Bundle names have one-second resolution.
                    **env,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("STATE: \n", result.stdout)
                self.assertEqual(
                    list(self.home.glob(".cache/scratch/alexandria-restore.*")), []
                )
                self.assertTrue(set(self.share.iterdir()) >= old)
                expected = dict(self.files, **{"tofu/terraform.tfstate": "new-host\n"})
                del expected["tofu/terraform.tfstate.backup"]
                self.assertEqual(self.newest(), expected)
                time.sleep(1)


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
        encrypt_vault(self.home, self.vault, content, self.PASSPHRASE)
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
