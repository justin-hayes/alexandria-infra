from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/talos_config.py"
PATCHES = ROOT / "ansible" / "files" / "talos"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import assert_secret_not_in_output  # noqa: E402


VARS = ROOT / "ansible/group_vars/all/vars.yml"
TALOS_INSTALLER_IMAGE = (
    "factory.talos.dev/nocloud-installer/"
    "376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba:v1.15.0"
)
NODE_NAMES = ("node01", "node02", "node03")
NODE_FILES = tuple(f"{name}.yaml" for name in NODE_NAMES)
CONTROL_PLANE_FILE = "node01.yaml"
OUTPUT_NAMES = (*NODE_FILES, "talosconfig")
NODES = frozenset({"192.168.0.10/32", "192.168.0.11/32", "192.168.0.12/32"})
PODS = frozenset({"10.42.0.0/16"})
CONTROL_AND_DEV01 = frozenset({"192.168.0.17/32", "192.168.0.100/32"})

# Port, protocol, where, admitted from. This is the #237 firewall table plus
# TCP 4244 for Cilium Hubble Relay, TCP 9100 for Node Exporter (ADR 0016 §7)
# and TCP 9965 for Hubble metrics (ADR 0022 §4).
# All three admit the Nodes too: Cilium masquerades Pod traffic to another Node,
# so it arrives from the address of the Node that the Pod runs on.
FIREWALL_TABLE = (
    ("tcp", 6443, "control plane", NODES | PODS | CONTROL_AND_DEV01),
    ("tcp", 50000, "both", NODES | CONTROL_AND_DEV01),
    ("tcp", 50001, "control plane", NODES),
    ("tcp", 10250, "both", NODES | PODS),
    ("tcp", 4244, "both", NODES | PODS),
    ("tcp", 9100, "both", NODES | PODS),
    ("tcp", 9965, "both", NODES | PODS),
    # TCP 443 from Pods: the tailnet connector reaches the Gateway address, which
    # is outside the Pod and Service ranges that Talos admits (#63).
    ("tcp", 443, "both", PODS),
    ("tcp", 4240, "both", NODES),
    ("udp", 8472, "both", NODES),
)

REMOVED_KINDS = (
    "DiscoveryServiceConfig",
    "DiscoveryIdentityConfig",
    "KubePrismConfig",
    "KubeFlannelCNIConfig",
)


def documents(path: Path) -> list[dict]:
    return [
        document
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8"))
        if isinstance(document, dict)
    ]


def documents_as_strings(path: Path) -> list[dict]:
    return [
        document
        for document in yaml.load_all(
            path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader
        )
        if isinstance(document, dict)
    ]


def by_kind(items: list[dict], kind: str) -> list[dict]:
    return [item for item in items if item.get("kind") == kind]


def leaf_values(value: object):
    if isinstance(value, dict):
        for item in value.values():
            yield from leaf_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from leaf_values(item)
    elif isinstance(value, str):
        yield value


class TalosConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.talosctl = shutil.which("talosctl")
        if cls.talosctl is None:
            raise AssertionError("talosctl 1.15.0 must be on PATH")
        cls.secrets_tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.secrets_tmp.cleanup)
        secrets_path = Path(cls.secrets_tmp.name) / "secrets.yaml"
        result = subprocess.run(
            [cls.talosctl, "gen", "secrets", "-o", str(secrets_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        if result.returncode != 0:
            raise AssertionError("could not generate test Talos secrets")
        cls.secrets = secrets_path.read_text(encoding="utf-8")
        cls.secrets_document = yaml.safe_load(cls.secrets)

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def run_script(
        self,
        output: Path,
        *,
        secrets: str | None = None,
        path_prefix: Path | None = None,
        env_overrides: dict[str, str] | None = None,
        script: Path = SCRIPT,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        if path_prefix is not None:
            env["PATH"] = f"{path_prefix}{os.pathsep}{env.get('PATH', '')}"
        if env_overrides is not None:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, str(script), "--output", str(output)],
            cwd=ROOT,
            env=env,
            input=self.secrets if secrets is None else secrets,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def generate(self) -> Path:
        output = self.work / "talos-config"
        result = self.run_script(output)
        self.assertEqual(result.returncode, 0, result.stderr)
        return output

    def test_generates_valid_configs_with_modes_and_filenames(self) -> None:
        output = self.generate()
        self.assertEqual(
            sorted(path.name for path in output.iterdir()),
            sorted(OUTPUT_NAMES),
        )
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
        for name in OUTPUT_NAMES:
            path = output / name
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, name)
        talosconfig = yaml.safe_load((output / "talosconfig").read_text(encoding="utf-8"))
        context = talosconfig["contexts"]["alexandria"]
        self.assertEqual(context.get("endpoints"), ["192.168.0.10"])
        for name in NODE_FILES:
            result = subprocess.run(
                [self.talosctl, "validate", "-m", "cloud", "-c", str(output / name)],
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_existing_talosconfig_without_endpoint_is_replaced(self) -> None:
        output = self.generate()
        path = output / "talosconfig"
        original = path.read_text(encoding="utf-8")
        modified = re.sub(
            r"(?m)^([ \t]*)endpoints:\n[ \t]*- 192\.168\.0\.10\n",
            r"\1endpoints: []\n",
            original,
            count=1,
        )
        self.assertNotEqual(modified, original)
        path.write_text(modified, encoding="utf-8")
        result = self.run_script(output)
        self.assertEqual(result.returncode, 0, result.stderr)
        talosconfig = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual(
            talosconfig["contexts"]["alexandria"].get("endpoints"),
            ["192.168.0.10"],
        )

    def test_deleted_talosconfig_is_made_again_for_the_same_cluster(self) -> None:
        output = self.generate()
        path = output / "talosconfig"
        original = yaml.safe_load(path.read_text(encoding="utf-8"))
        path.unlink()

        result = self.run_script(output)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        renewed = yaml.safe_load(path.read_text(encoding="utf-8"))
        before, after = (
            document["contexts"]["alexandria"] for document in (original, renewed)
        )
        self.assertEqual(after["ca"], before["ca"])
        self.assertEqual(after["endpoints"], before["endpoints"])
        self.assertNotEqual(after["crt"], before["crt"])

    def test_documents_match_settings_table(self) -> None:
        output = self.generate()
        for filename, hostname in zip(NODE_FILES, NODE_NAMES):
            docs = documents(output / filename)
            kinds = {doc.get("kind") for doc in docs}
            for removed in REMOVED_KINDS:
                self.assertNotIn(removed, kinds, filename)
            self.assertNotIn("discovery.talos.dev", (output / filename).read_text())

            endpoints = by_kind(docs, "StaticEndpointsConfig")
            self.assertEqual(len(endpoints), 1, filename)
            self.assertEqual(endpoints[0]["addresses"], ["192.168.0.10"])

            cluster = by_kind(docs, "KubeClusterConfig")[0]
            self.assertEqual(cluster["endpoint"], "https://192.168.0.10:6443")

            resolver = by_kind(docs, "ResolverConfig")[0]
            self.assertIs(resolver["hostDNS"]["enabled"], True)
            self.assertIs(resolver["hostDNS"]["forwardKubeDNSToHost"], False)

            network = by_kind(docs, "KubeNetworkConfig")[0]
            self.assertEqual(network["podSubnets"], ["10.42.0.0/16"])
            self.assertEqual(network["serviceSubnets"], ["10.43.0.0/16"])

            install = by_kind(docs, "UnattendedInstallConfig")[0]
            self.assertEqual(install["installer"]["image"], TALOS_INSTALLER_IMAGE)

            volume = by_kind(docs, "VolumeConfig")[0]
            self.assertEqual(volume["name"], "EPHEMERAL")
            self.assertEqual(volume["provisioning"]["maxSize"], "43GiB")

            user_volume = by_kind(docs, "UserVolumeConfig")[0]
            self.assertEqual(user_volume["name"], "local-path-provisioner")
            self.assertEqual(
                user_volume["provisioning"]["diskSelector"]["match"], "system_disk"
            )
            self.assertEqual(user_volume["provisioning"]["minSize"], "16GiB")
            self.assertEqual(user_volume["provisioning"]["maxSize"], "48GiB")
            self.assertIs(user_volume["provisioning"]["grow"], True)
            # Talos 1.15.0 starts EPHEMERAL at this byte of the disk, after its
            # own partitions, and local-path follows it (seen live, #63).
            ephemeral_start = 4303355904
            gib = 1024**3
            sizes = [
                int(entry["provisioning"]["maxSize"].removesuffix("GiB")) * gib
                for entry in (volume, user_volume)
            ]
            # The backup GPT and alignment take the last MiB.
            self.assertLessEqual(
                ephemeral_start + sum(sizes) + 1024**2, 96 * gib, filename
            )

            default_action = by_kind(docs, "NetworkDefaultActionConfig")[0]
            self.assertEqual(default_action["ingress"], "block")

            node = by_kind(docs, "KubeNodeConfig")[0]
            self.assertNotIn(
                "node-role.kubernetes.io/control-plane", node.get("taints", {})
            )

            hostname_docs = by_kind(
                documents_as_strings(output / filename), "HostnameConfig"
            )
            self.assertEqual(len(hostname_docs), 1, filename)
            hostname_doc = hostname_docs[0]
            self.assertEqual(hostname_doc["auto"], "off")
            self.assertEqual(hostname_doc["hostname"], hostname)

            kubelet = by_kind(docs, "KubeletConfig")[0]
            self.assertTrue(kubelet["image"].endswith(":v1.36.8"))
            self.assertEqual(
                kubelet["extraArgs"], {"rotate-server-certificates": "true"}
            )

            if filename == CONTROL_PLANE_FILE:
                proxy = by_kind(docs, "KubeProxyConfig")
                self.assertEqual(len(proxy), 1)
                self.assertIs(proxy[0]["enabled"], False)
                self.assertIn(
                    "node-role.kubernetes.io/control-plane", node["labels"]
                )
                admission = by_kind(docs, "KubeAdmissionControlConfig")[0]
                self.assertEqual(admission["name"], "PodSecurity")
                self.assertEqual(
                    admission["configuration"]["defaults"]["enforce"], "baseline"
                )
            else:
                self.assertEqual(by_kind(docs, "KubeProxyConfig"), [])

    def test_firewall_rules_match_spec_table(self) -> None:
        output = self.generate()
        expected_control_plane = {
            (protocol, port): sources
            for protocol, port, where, sources in FIREWALL_TABLE
            if where in ("control plane", "both")
        }
        expected_worker = {
            (protocol, port): sources
            for protocol, port, where, sources in FIREWALL_TABLE
            if where == "both"
        }
        for filename, expected in (
            ("node01.yaml", expected_control_plane),
            ("node02.yaml", expected_worker),
            ("node03.yaml", expected_worker),
        ):
            docs = documents(output / filename)
            actual: dict[tuple[str, int], frozenset[str]] = {}
            for rule in by_kind(docs, "NetworkRuleConfig"):
                selector = rule["portSelector"]
                self.assertNotIn("except", str(rule))
                for port in selector["ports"]:
                    key = (selector["protocol"], int(port))
                    self.assertNotIn(key, actual, f"{filename}: duplicate rule {key}")
                    actual[key] = frozenset(
                        entry["subnet"] for entry in rule["ingress"]
                    )
            self.assertEqual(actual, expected, filename)
            self.assertIn(("udp", 8472), actual, filename)
            default_action = by_kind(docs, "NetworkDefaultActionConfig")[0]
            self.assertEqual(default_action["ingress"], "block")

    def test_pod_to_node_rules_admit_masqueraded_pods_on_all_nodes(self) -> None:
        output = self.generate()
        for name, port in (
            ("ingress-hubble-peer", 4244),
            ("ingress-node-exporter", 9100),
            ("ingress-hubble-metrics", 9965),
        ):
            for filename in NODE_FILES:
                with self.subTest(name=name, filename=filename):
                    rules = [
                        rule
                        for rule in by_kind(
                            documents(output / filename), "NetworkRuleConfig"
                        )
                        if rule.get("name") == name
                    ]
                    self.assertEqual(len(rules), 1, filename)
                    rule = rules[0]
                    self.assertEqual(rule["portSelector"]["protocol"], "tcp")
                    self.assertEqual(
                        [int(number) for number in rule["portSelector"]["ports"]],
                        [port],
                    )
                    self.assertEqual(
                        {entry["subnet"] for entry in rule["ingress"]}, NODES | PODS
                    )

    def test_output_path_inside_repository_is_refused(self) -> None:
        output = ROOT / "tests" / "talos-config-output-should-not-exist"
        self.assertFalse(output.exists())
        result = self.run_script(output)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the repository", result.stderr)
        self.assertFalse(output.exists())

        link = self.work / "repository-link"
        link.symlink_to(ROOT / "tests", target_is_directory=True)
        resolved_output = link / "talos-config-output-should-not-exist"
        result = self.run_script(resolved_output)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the repository", result.stderr)
        self.assertFalse((ROOT / "tests" / "talos-config-output-should-not-exist").exists())

    def test_temporary_workspace_ignores_tmpdir_inside_repository(self) -> None:
        def repository_paths() -> set[Path]:
            paths: set[Path] = set()
            for current, directories, files in os.walk(ROOT):
                directories[:] = [name for name in directories if name != ".git"]
                current_path = Path(current)
                for name in (*directories, *files):
                    paths.add((current_path / name).relative_to(ROOT))
            return paths

        output = self.work / "talos-config"
        before = repository_paths()
        result = self.run_script(
            output,
            env_overrides={
                "TMPDIR": str(ROOT),
                "TMP": str(ROOT),
                "TEMP": str(ROOT),
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            repository_paths(),
            before,
            "generated or scratch files were created inside the repository",
        )
        self.assertEqual(
            sorted(path.name for path in output.iterdir()),
            sorted(OUTPUT_NAMES),
        )
        for name in NODE_FILES:
            validation = subprocess.run(
                [self.talosctl, "validate", "-m", "cloud", "-c", str(output / name)],
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
            self.assertEqual(
                validation.returncode, 0, validation.stdout + validation.stderr
            )

    def test_wrong_talosctl_version_is_refused(self) -> None:
        stub_dir = self.work / "bin"
        stub_dir.mkdir()
        stub = stub_dir / "talosctl"
        stub.write_text(
            f"#!{sys.executable}\n"
            "print('Client:')\n"
            "print('\\tTag:\\t\\tv1.14.0')\n"
            "print('\\tOS/Arch:\\tlinux/amd64')\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        output = self.work / "talos-config"
        result = self.run_script(output, path_prefix=stub_dir)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("1.15.0 is required", result.stderr)
        self.assertFalse(output.exists())

    def test_empty_secrets_are_refused(self) -> None:
        for index, secrets in enumerate(("", "  \n\t\n")):
            output = self.work / f"talos-config-{index}"
            result = self.run_script(output, secrets=secrets)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("empty", result.stderr)
            self.assertFalse(output.exists())

    def test_no_secret_is_printed(self) -> None:
        output = self.work / "talos-config"
        result = self.run_script(output)
        self.assertEqual(result.returncode, 0, result.stderr)
        combined = result.stdout + result.stderr
        assert_secret_not_in_output(self, "-----BEGIN", combined)
        for value in leaf_values(self.secrets_document):
            stripped = value.strip()
            if len(stripped) >= 16:
                assert_secret_not_in_output(self, stripped, combined)
            for line in value.splitlines():
                stripped_line = line.strip()
                if len(stripped_line) >= 16:
                    assert_secret_not_in_output(self, stripped_line, combined)

    def test_second_run_leaves_identical_files_unchanged(self) -> None:
        output = self.generate()
        names = OUTPUT_NAMES
        original_bytes = {name: (output / name).read_bytes() for name in names}
        original_inodes = {name: (output / name).stat().st_ino for name in names}
        old_time = 1_000_000_000
        for name in names:
            os.utime(output / name, (old_time, old_time))

        result = self.run_script(output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        for name in names:
            path = output / name
            self.assertEqual(path.read_bytes(), original_bytes[name], name)
            self.assertEqual(path.stat().st_ino, original_inodes[name], name)
            self.assertEqual(path.stat().st_mtime, old_time, name)

        second = self.work / "talos-config-second"
        result = self.run_script(second)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in NODE_FILES:
            self.assertEqual(
                (second / name).read_bytes(), original_bytes[name], name
            )
        first_ca = re.findall(
            r"(?m)^[ \t]+ca:[ \t]*(\S+)[ \t]*$", original_bytes["talosconfig"].decode()
        )
        second_ca = re.findall(
            r"(?m)^[ \t]+ca:[ \t]*(\S+)[ \t]*$",
            (second / "talosconfig").read_text(encoding="utf-8"),
        )
        self.assertTrue(first_ca)
        self.assertEqual(first_ca, second_ca)

    def test_patch_addresses_match_the_node_list(self) -> None:
        nodes = yaml.safe_load(VARS.read_text(encoding="utf-8"))["talos_nodes"]
        every_node = {f"{node['address']}/32" for node in nodes}
        control_planes = [
            node["address"] for node in nodes if node["role"] == "controlplane"
        ]
        # The Control machine, dev01, and the Pod and Service networks.
        others = {
            "192.168.0.17/32",
            "192.168.0.100/32",
            "10.42.0.0/16",
            "10.43.0.0/16",
        }
        for name in ("common.yaml", "controlplane.yaml"):
            text = (PATCHES / name).read_text(encoding="utf-8")
            for address in re.findall(r"(?:\d{1,3}\.){3}\d{1,3}(?:/\d+)?", text):
                if "/" not in address:
                    address += "/32"
                self.assertIn(address, every_node | others, name)
            for document in documents(PATCHES / name):
                if document.get("kind") == "StaticEndpointsConfig":
                    self.assertEqual(document["addresses"], control_planes)
                if document.get("kind") == "NetworkRuleConfig":
                    admitted = {entry["subnet"] for entry in document["ingress"]}
                    if admitted & every_node:
                        self.assertLessEqual(every_node, admitted, document["name"])

    def test_patch_installer_image_matches_the_talos_version(self) -> None:
        version = yaml.safe_load(VARS.read_text(encoding="utf-8"))["talos_version"]
        install = by_kind(
            documents(PATCHES / "common.yaml"), "UnattendedInstallConfig"
        )[0]
        self.assertTrue(install["installer"]["image"].endswith(f":v{version}"))

    def copied_repository(self, **settings: object) -> Path:
        repository = self.work / "repository"
        shutil.copytree(PATCHES, repository / "ansible/files/talos")
        (repository / "scripts").mkdir()
        shutil.copy(SCRIPT, repository / "scripts/talos_config.py")
        variables = yaml.safe_load(VARS.read_text(encoding="utf-8"))
        variables.update(settings)
        target = repository / "ansible/group_vars/all/vars.yml"
        target.parent.mkdir(parents=True)
        target.write_text(yaml.safe_dump(variables), encoding="utf-8")
        return repository / "scripts/talos_config.py"

    def test_node_list_is_read_from_vars(self) -> None:
        script = self.copied_repository(
            talos_nodes=[
                {"name": "cp", "address": "192.0.2.1", "role": "controlplane"},
                {"name": "w", "address": "192.0.2.2", "role": "worker"},
            ]
        )
        output = self.work / "talos-config"
        result = self.run_script(output, script=script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            sorted(path.name for path in output.iterdir()),
            ["cp.yaml", "talosconfig", "w.yaml"],
        )
        cluster = by_kind(documents(output / "w.yaml"), "KubeClusterConfig")[0]
        self.assertEqual(cluster["endpoint"], "https://192.0.2.1:6443")

    def test_versions_are_read_from_vars(self) -> None:
        script = self.copied_repository(talos_version="1.15.9")
        output = self.work / "talos-config"
        result = self.run_script(output, script=script)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("1.15.9 is required", result.stderr)
        self.assertFalse(output.exists())

if __name__ == "__main__":
    unittest.main()
