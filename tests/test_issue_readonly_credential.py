from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import assert_secret_not_in_output  # noqa: E402


SCRIPT = ROOT / "scripts/issue-readonly-credential.sh"
SERVER = "https://192.0.2.10:6443"
CLUSTER_CA = base64.b64encode(b"stub cluster CA").decode("ascii")

# Stands in for kubectl: records every call and signs the request it is given
# with a throwaway CA, so nothing contacts a cluster.
KUBECTL_STUB = f"""#!{sys.executable}
import base64, json, os, subprocess, sys
from pathlib import Path

state = Path(os.environ["STUB_STATE"])
args = sys.argv[1:]
with (state / "calls.jsonl").open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")
if "view" in args:
    path = args[-1]
    sys.stdout.write("{SERVER}" if path.endswith(".server}}") else "{CLUSTER_CA}")
elif "create" in args:
    (state / "request.json").write_text(sys.stdin.read(), encoding="utf-8")
elif "approve" in args:
    (state / "approved").write_text(args[-1], encoding="utf-8")
elif "get" in args:
    spec = json.loads((state / "request.json").read_text())["spec"]
    (state / "request.pem").write_bytes(base64.b64decode(spec["request"]))
    days = os.environ.get("STUB_DAYS", "30")
    certificate = subprocess.run(
        ["openssl", "x509", "-req", "-in", str(state / "request.pem"),
         "-CA", str(state / "ca.crt"), "-CAkey", str(state / "ca.key"),
         "-CAcreateserial", "-days", days],
        check=True, capture_output=True,
    ).stdout
    sys.stdout.write(base64.b64encode(certificate).decode("ascii"))
else:
    sys.exit(1)
"""


class IssueReadonlyCredentialTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.state = self.work / "state"
        self.state.mkdir()
        self.home = self.work / "home"
        self.home.mkdir()
        binaries = self.work / "bin"
        binaries.mkdir()
        stub = binaries / "kubectl"
        stub.write_text(KUBECTL_STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.openssl(
            "req", "-x509", "-newkey", "ec", "-pkeyopt",
            "ec_paramgen_curve:prime256v1", "-nodes", "-subj", "/CN=stub CA",
            "-keyout", self.state / "ca.key", "-out", self.state / "ca.crt",
        )
        self.environment = dict(
            os.environ,
            HOME=str(self.home),
            PATH=f"{binaries}{os.pathsep}{os.environ['PATH']}",
            STUB_STATE=str(self.state),
        )
        self.out = self.home / ".kube/alexandria-readonly.config"

    def openssl(self, *args: object, data: bytes | None = None) -> str:
        result = subprocess.run(
            ["openssl", *(str(arg) for arg in args)],
            input=data,
            capture_output=True,
            check=True,
        )
        return result.stdout.decode("utf-8")

    def run_script(
        self, *args: object, script: Path = SCRIPT, **environment: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(script), *(str(arg) for arg in args)],
            cwd=ROOT,
            env={**self.environment, **environment},
            capture_output=True,
            text=True,
            check=False,
        )

    def calls(self) -> list[list[str]]:
        path = self.state / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def user(self, path: Path) -> dict[str, str]:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        return document["users"][0]["user"]

    def private_key(self, path: Path) -> str:
        return base64.b64decode(self.user(path)["client-key-data"]).decode("ascii")

    def test_issues_a_30_day_credential_without_printing_the_key(self) -> None:
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o600)
        document = yaml.safe_load(self.out.read_text(encoding="utf-8"))
        self.assertEqual(document["current-context"], "alexandria-readonly")
        self.assertEqual(
            [item["name"] for item in document["contexts"]], ["alexandria-readonly"]
        )
        self.assertEqual(document["users"][0]["name"], "alexandria-readonly")
        self.assertEqual(
            document["clusters"][0]["cluster"],
            {"server": SERVER, "certificate-authority-data": CLUSTER_CA},
        )
        self.assertEqual(
            [path.name for path in self.out.parent.iterdir()], [self.out.name]
        )

        key = self.private_key(self.out)
        output = result.stdout + result.stderr
        assert_secret_not_in_output(self, output, key)
        self.assertNotIn(self.user(self.out)["client-key-data"], output)
        self.assertNotIn("PRIVATE KEY", output)
        sent = (self.state / "calls.jsonl").read_text() + (
            self.state / "request.json"
        ).read_text()
        self.assertNotIn("PRIVATE KEY", sent)
        self.assertNotIn(self.user(self.out)["client-key-data"], sent)
        self.assertIn("Certificate expires: ", result.stdout)

    def test_requests_the_read_only_identity_and_approves_it_as_admin(self) -> None:
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)

        request = json.loads((self.state / "request.json").read_text())
        spec = request["spec"]
        self.assertEqual(spec["signerName"], "kubernetes.io/kube-apiserver-client")
        self.assertEqual(spec["usages"], ["client auth"])
        self.assertEqual(spec["expirationSeconds"], 30 * 24 * 60 * 60)
        subject = self.openssl(
            "req", "-noout", "-subject", "-nameopt", "RFC2253",
            data=base64.b64decode(spec["request"]),
        )
        self.assertEqual(subject.strip(), "subject=CN=alexandria-readonly")
        self.assertEqual(
            (self.state / "approved").read_text(), request["metadata"]["name"]
        )
        admin = [
            "--kubeconfig",
            str(self.home / ".kube/config"),
            "--context",
            "alexandria-talos",
        ]
        for call in self.calls():
            self.assertEqual(call[:4], admin)

    def test_running_it_again_renews_the_credential(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        first = self.private_key(self.out)
        first_name = (self.state / "approved").read_text()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.private_key(self.out), first)
        self.assertNotEqual((self.state / "approved").read_text(), first_name)

    def test_refuses_to_write_the_key_inside_the_repository(self) -> None:
        link = self.work / "link"
        link.symlink_to(ROOT / "docs")
        for out in (
            ROOT / "readonly.config",
            "readonly.config",
            ROOT / "docs/readonly.config",
            link / "readonly.config",
        ):
            with self.subTest(out=str(out)):
                result = self.run_script("--out", out)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("inside the repository", result.stderr)
        self.assertFalse((ROOT / "readonly.config").exists())
        self.assertFalse((ROOT / "docs/readonly.config").exists())
        self.assertEqual(self.calls(), [])

    def test_never_overwrites_the_admin_or_any_other_file(self) -> None:
        kube = self.home / ".kube"
        kube.mkdir(mode=0o700)
        admin = kube / "config"
        other = kube / "other.config"
        link = kube / "link.config"
        content = "current-context: k3s-ansible\n"
        admin.write_text(content)
        other.write_text(content)
        link.symlink_to(other)
        for out in (admin, other, link):
            with self.subTest(out=out.name):
                result = self.run_script("--out", out)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refusing", result.stderr)
        self.assertEqual(admin.read_text(), content)
        self.assertEqual(other.read_text(), content)
        self.assertEqual(self.calls(), [])

    def script_beside(self, **variables: str) -> Path:
        """A copy of the script in a repository holding only these variables."""
        root = self.work / "repository"
        (root / "scripts").mkdir(parents=True, exist_ok=True)
        (root / "ansible/group_vars/all").mkdir(parents=True, exist_ok=True)
        (root / "ansible/group_vars/all/vars.yml").write_text(
            yaml.safe_dump(variables), encoding="utf-8"
        )
        return Path(shutil.copy(SCRIPT, root / "scripts" / SCRIPT.name))

    def test_uses_the_context_of_the_current_platform(self) -> None:
        script = self.script_beside(
            cluster_platform="talos",
            kube_context_k3s="k3s-ansible",
            kube_context_talos="alexandria-talos",
        )
        result = self.run_script(script=script)
        self.assertEqual(result.returncode, 0, result.stderr)
        for call in self.calls():
            self.assertEqual(call[2:4], ["--context", "alexandria-talos"])

    def test_reads_quoted_values_as_yaml_does(self) -> None:
        script = self.script_beside()
        variables = script.parents[1] / "ansible/group_vars/all/vars.yml"
        variables.write_text(
            'cluster_platform: "talos"\n' "kube_context_talos: 'alexandria-talos'\n",
            encoding="utf-8",
        )
        result = self.run_script(script=script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[0][2:4], ["--context", "alexandria-talos"])

    def test_stops_when_the_platform_or_its_context_is_missing_or_unknown(
        self,
    ) -> None:
        contexts = {
            "kube_context_k3s": "k3s-ansible",
            "kube_context_talos": "alexandria-talos",
        }
        for variables, message in (
            ({**contexts, "cluster_platform": "k8s"}, "not 'k8s'"),
            (contexts, "cluster_platform is missing"),
            ({"cluster_platform": "k3s"}, "kube_context_k3s is missing"),
            (
                {"cluster_platform": "talos", "kube_context_k3s": "k3s-ansible"},
                "kube_context_talos is missing",
            ),
        ):
            with self.subTest(variables=variables):
                result = self.run_script(script=self.script_beside(**variables))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse(self.out.exists())

    def test_accepts_only_a_whole_value_of_k3s_or_talos(self) -> None:
        script = self.script_beside()
        variables = script.parents[1] / "ansible/group_vars/all/vars.yml"
        contexts = (
            "kube_context_k3s: k3s-ansible\n"
            "kube_context_talos: alexandria-talos\n"
        )
        for lines in (
            "cluster_platform: talos other\n",
            "cluster_platform: k3s,talos\n",
            "cluster_platform: talos#comment\n",
            'cluster_platform: "talos" other\n',
            "cluster_platform: \"talos'\n",
            "cluster_platform: talos\n  other\n",
            "cluster_platform: k3s\ncluster_platform: talos\n",
        ):
            with self.subTest(lines=lines):
                variables.write_text(lines + contexts, encoding="utf-8")
                result = self.run_script(script=script)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("must be k3s or talos", result.stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse(self.out.exists())
        for line in (
            "cluster_platform: talos  # switched\n",
            "cluster_platform: 'talos' # switched\n",
        ):
            with self.subTest(line=line):
                variables.write_text(line + contexts, encoding="utf-8")
                result = self.run_script(script=script)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    self.calls()[-1][2:4], ["--context", "alexandria-talos"]
                )

    def test_rejects_a_certificate_that_does_not_last_30_days(self) -> None:
        for days, message in (
            ("7", "less than 29 days"),
            ("365", "more than 30 days"),
        ):
            with self.subTest(days=days):
                result = self.run_script(STUB_DAYS=days)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.out.exists())
                self.assertEqual(list(self.out.parent.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
