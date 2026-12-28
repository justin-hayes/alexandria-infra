from __future__ import annotations

import posixpath
import re
import subprocess
import sys
import unittest
from pathlib import Path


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
    "ansible/playbooks/reset.yml",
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
            "playbooks/reset.yml",
            "playbooks/site.yml",
            "--limit k3s_cluster,localhost",
            "--forks=1",
            "verify_platform.py --verdict BootstrapReady --context k3s-ansible",
            "BootstrapReady",
        ):
            self.assertIn(expected, rebuild)

    def test_rebuild_restores_state_before_conditional_opentofu(self) -> None:
        rebuild = self.runbook_texts["rebuild-from-empty-nodes.md"]
        self.assertNotIn("with OpenTofu as in `docs/spec/build-spec.md` first", rebuild)
        self.assertLess(
            rebuild.index("scripts/recovery_bundle.py restore --to"),
            rebuild.index("tofu plan -out=recovery-node-plan"),
        )
        for expected in (
            'module.vm["node01"]',
            'module.vm["node02"]',
            'module.vm["node03"]',
            'module.standalone_vm["db01"]',
            'module.standalone_vm["obj01"]',
            "excludes the Standalone VMs",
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
            "kubectl --context k3s-ansible -n argocd port-forward svc/argocd-server 8080:80",
            break_glass,
        )
        self.assertIn(
            "verify_platform.py --verdict BootstrapReady --context k3s-ansible",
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

    def test_every_opentofu_step_limits_its_plan(self) -> None:
        sets = [
            {
                f'module.{module}["{node}"].proxmox_virtual_environment_vm.vm'
                for node in self.NODES
            }
            for module in ("vm", "talos_vm")
        ]
        # Even parts are prose, odd parts are fenced blocks.
        parts = self.text.split("```")
        plans = 0
        for block, prose in zip(parts[1::2], parts[2::2]):
            self.assertFalse(
                "tofu plan" in block and "tofu apply" in block,
                "a plan must be reviewed before it is applied",
            )
            for line in block.splitlines():
                if line.strip().startswith("tofu apply"):
                    self.assertIn(".plan", line)
            if "tofu plan" not in block:
                continue
            plans += 1
            flat = re.sub(r"\s+", " ", prose)
            self.assertIn("may contain only", flat, block)
            self.assertIn("Stop otherwise", flat, block)
            allowed = set(re.findall(r"`(module\.[^`]+)`", flat))
            self.assertIn(allowed, [set(), *sets], block)
        self.assertGreaterEqual(plans, 5)


if __name__ == "__main__":
    unittest.main()
