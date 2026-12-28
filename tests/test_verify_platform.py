from __future__ import annotations

import re
import base64
import contextlib
import copy
import errno
import importlib.util
import io
import itertools
import json
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import jinja2
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/verify_platform.py"
FIXTURE_DIR = ROOT / "tests/fixtures/readiness"
PASSING_FIXTURE = FIXTURE_DIR / "bootstrap-ready-answers.json"
CERTIFICATES_FIXTURE = FIXTURE_DIR / "certificates-internal-answers.json"
STORE_PLATFORM_FIXTURE = FIXTURE_DIR / "store-platform-answers.json"
STORE_MOUSEION_FIXTURE = FIXTURE_DIR / "store-mouseion-answers.json"
TAILSCALE_OPERATOR_FIXTURE = FIXTURE_DIR / "tailscale-operator-answers.json"
PRIVATE_DNS_FIXTURE = FIXTURE_DIR / "private-dns-answers.json"
SPLIT_DNS_FIXTURE = FIXTURE_DIR / "split-dns-answers.json"
WILDCARD_CERTIFICATE_FIXTURE = FIXTURE_DIR / "wildcard-certificate-answers.json"
WILDCARD_CERTIFICATE_PATH = "GET /apis/cert-manager.io/v1/namespaces/platform-gateway/certificates/wildcard-apps"
WILDCARD_ISSUER_PATH = "GET /apis/cert-manager.io/v1/namespaces/platform-gateway/issuers/letsencrypt-production"
GATEWAY_FIXTURE = FIXTURE_DIR / "gateway-answers.json"
GATEWAY_PATH = "GET /apis/gateway.networking.k8s.io/v1/namespaces/platform-gateway/gateways/shared"
GATEWAY_ROUTE_FIXTURE = FIXTURE_DIR / "gateway-route-answers.json"
SMOKE_PATH_FIXTURE = FIXTURE_DIR / "smoke-path-answers.json"
SMOKE_DENIALS_FIXTURE = FIXTURE_DIR / "smoke-denials-answers.json"
ARGOCD_SSO_FIXTURE = FIXTURE_DIR / "argocd-sso-answers.json"
ARGOCD_SETTINGS_KEY = "https://argocd.apps.justinhayes.me:443/api/v1/settings"
ARGOCD_APPLICATIONS_KEY = "https://argocd.apps.justinhayes.me:443/api/v1/applications"
ARGOCD_GRPC_WEB_KEY = (
    "POST https://argocd.apps.justinhayes.me:443/cluster.SettingsService/Get"
)
ARGOCD_LOCAL_ACCESS_FIXTURE = FIXTURE_DIR / "argocd-local-access-answers.json"
ARGOCD_RBAC_CM_PATH = "GET /api/v1/namespaces/argocd/configmaps/argocd-rbac-cm"
ROLE_BINDINGS = "GET /apis/rbac.authorization.k8s.io/v1/rolebindings"
CLUSTER_ROLE_BINDINGS = "GET /apis/rbac.authorization.k8s.io/v1/clusterrolebindings"
ARGOCD_CM_PATH = "GET /api/v1/namespaces/argocd/configmaps/argocd-cm"
ARGOCD_SECRET_PATH = "GET /api/v1/namespaces/argocd/secrets/argocd-secret"
ARGOCD_INITIAL_SECRET_PATH = (
    "GET /api/v1/namespaces/argocd/secrets/argocd-initial-admin-secret"
)
ARGOCD_PROJECTS_PATH = "GET /apis/argoproj.io/v1alpha1/namespaces/argocd/appprojects"
ROOT_APPLICATION_PATH = (
    "GET /apis/argoproj.io/v1alpha1/namespaces/argocd/applications/root"
)
SMOKE_PATH_KEY = (
    "https://smoke.apps.justinhayes.me:443/dial?host=back&port=8080&request=hostname"
)
SMOKE_INTERNET_KEY = (
    "https://smoke.apps.justinhayes.me:443/dial?host=1.1.1.1&port=443&request=hostname"
)
SMOKE_BACK_PORT_KEY = (
    "https://smoke.apps.justinhayes.me:443/dial?"
    "host=10.42.0.12&port=8081&protocol=udp&request=hostname"
)
GATEWAY_ROUTE_DEPLOYMENT_PATH = "GET /apis/apps/v1/namespaces/tailscale/deployments/operator"
TAILSCALE_FIXTURE_CLIENT_ID = "readiness-fixture-client-id"
TAILSCALE_FIXTURE_SECRET_VALUE = "readiness-fixture-client-secret"
READONLY_ROLE_FIXTURE = FIXTURE_DIR / "readonly-role-answers.json"
MOUSEION_BOUNDARY_FIXTURE = FIXTURE_DIR / "mouseion-boundary-answers.json"
MOUSEION_DRY_RUN_KEY = (
    "POST /api/v1/namespaces/mouseion/pods?dryRun=All&fieldManager=alexandria-readiness-"
)
MOUSEION_BINDINGS_FIXTURE = FIXTURE_DIR / "mouseion-bindings-answers.json"
MOUSEION_INPUTS_FIXTURE = FIXTURE_DIR / "mouseion-inputs-answers.json"
MOUSEION_DATABASE_SECRET_KEY = (
    "GET /apis/external-secrets.io/v1/namespaces/mouseion/externalsecrets/mouseion-database"
)
MOUSEION_LLM_SECRET_KEY = (
    "GET /apis/external-secrets.io/v1/namespaces/mouseion/externalsecrets/mouseion-llm"
)
MOUSEION_STANZA_CLAIM_KEY = (
    "GET /api/v1/namespaces/mouseion/persistentvolumeclaims/mouseion-stanza"
)
MOUSEION_RELEASE_FIXTURE = FIXTURE_DIR / "mouseion-release-answers.json"
MOUSEION_ACTIVE_FIXTURE = FIXTURE_DIR / "mouseion-active-answers.json"
MOUSEION_DEPLOYED_FIXTURE = FIXTURE_DIR / "mouseion-deployed-answers.json"
MOUSEION_SERVING_FIXTURE = FIXTURE_DIR / "mouseion-serving-answers.json"
MOUSEION_APPLICATION_KEY = (
    "GET /apis/argoproj.io/v1alpha1/namespaces/argocd/applications/mouseion"
)
MOUSEION_HUGGINGFACE_CLAIM_KEY = (
    "GET /api/v1/namespaces/mouseion/persistentvolumeclaims/mouseion-huggingface"
)
MOUSEION_PODS = "/api/v1/namespaces/mouseion/pods"
MOUSEION_PODS_KEY = f"GET {MOUSEION_PODS}"
MOUSEION_LOGIN_KEY = "https://mouseion.apps.justinhayes.me:443/login"
MOUSEION_RESOLVER_KEY = "A mouseion.apps.justinhayes.me"
MOUSEION_READINESS_ISSUE = (
    "https://github.com/justin-hayes/alexandria-infra/issues/308"
)
MOUSEION_PULL_CREATE_KEY = (
    f"POST {MOUSEION_PODS}?fieldManager=alexandria-readiness-release"
)
MOUSEION_PULL_LIST_KEY = (
    f"GET {MOUSEION_PODS}?labelSelector="
    "alexandria.io%2Fprobe%3Dalexandria-readiness-absent"
)
MOUSEION_POD_KEY = f"{MOUSEION_PODS}/alexandria-readiness-absent"
MOUSEION_PULL_DELETE_KEY = f"DELETE {MOUSEION_POD_KEY}"
MOUSEION_PULL_GET_KEY = f"GET {MOUSEION_POD_KEY}"
ROOT_KEY = "GET /apis/argoproj.io/v1alpha1/namespaces/argocd/applications/root"
MOUSEION_POLICIES_KEY = (
    "GET /apis/cilium.io/v2/namespaces/mouseion/ciliumnetworkpolicies"
)
MOUSEION_NETWORK_POLICIES_KEY = (
    "GET /apis/networking.k8s.io/v1/namespaces/mouseion/networkpolicies"
)
MOUSEION_CLUSTERWIDE_KEY = "GET /apis/cilium.io/v2/ciliumclusterwidenetworkpolicies"
MOUSEION_CA_KEY = "GET /api/v1/namespaces/mouseion/configmaps/alexandria-ca"
POSTGRES_TLS_KEY = "postgres.infra.justinhayes.me:5432"
S3_TLS_KEY = "s3.infra.justinhayes.me:443"
READONLY_CREDENTIAL_FIXTURE = FIXTURE_DIR / "readonly-credential-answers.json"
METRICS_FIXTURE = FIXTURE_DIR / "metrics-answers.json"
METRICS_APISERVICE_PATH = (
    "GET /apis/apiregistration.k8s.io/v1/apiservices/v1beta1.metrics.k8s.io"
)
METRICS_NODES_PATH = "GET /apis/metrics.k8s.io/v1beta1/nodes"
STORAGE_FIXTURE = FIXTURE_DIR / "storage-answers.json"
STORAGE_DEPLOYMENT_PATH = (
    "GET /apis/apps/v1/namespaces/local-path-storage/deployments/local-path-provisioner"
)
STORAGE_CLASSES_PATH = "GET /apis/storage.k8s.io/v1/storageclasses"
UNREACHABLE_FIXTURE = FIXTURE_DIR / "unreachable-answers.json"
# The ports each platform's Nodes must and must not answer, by Node address.
NODE_FIREWALL_TABLE = {
    "k3s": {
        "192.168.0.10": ((22, 6443), (2379, 4240, 4244, 5001, 10250)),
        "192.168.0.11": ((22,), (2379, 4240, 4244, 5001, 6443, 10250)),
        "192.168.0.12": ((22,), (2379, 4240, 4244, 5001, 6443, 10250)),
    },
    "talos": {
        "192.168.0.10": ((6443, 50000), (2379, 4240, 4244, 10250, 50001)),
        "192.168.0.11": ((50000,), (2379, 4240, 4244, 6443, 10250, 50001)),
        "192.168.0.12": ((50000,), (2379, 4240, 4244, 6443, 10250, 50001)),
    },
}
PLAYBOOK = ROOT / "ansible/playbooks/bootstrap-network.yml"
ALLOWLIST = ROOT / "docs/validation/readiness-allowlist.json"
REPOSITORY_URL = "https://github.com/justin-hayes/alexandria-platform.git"
ISSUE_URL = "https://github.com/justin-hayes/alexandria-infra/issues/62"


def load_verify_module():
    spec = importlib.util.spec_from_file_location("verify_platform_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def merge_mapping(target, source):
    for key, value in source.items():
        if (
            key in target
            and isinstance(target[key], dict)
            and isinstance(value, dict)
        ):
            merge_mapping(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def self_signed_certificate() -> str:
    with tempfile.TemporaryDirectory() as directory:
        return subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                "ec_paramgen_curve:prime256v1", "-nodes", "-days", "30",
                "-subj", "/CN=alexandria-readonly",
                "-keyout", str(Path(directory) / "key"),
            ],
            capture_output=True,
            check=True,
        ).stdout.decode("ascii")


READONLY_CERTIFICATE = self_signed_certificate()


def write_readonly_kubeconfig(path: Path, certificate: str) -> None:
    name = "alexandria-readonly"
    user = {
        "client-certificate-data": base64.b64encode(certificate.encode()).decode()
    }
    path.write_text(
        yaml.safe_dump(
            {
                "current-context": name,
                "contexts": [{"name": name, "context": {"user": name}}],
                "users": [{"name": name, "user": user}],
            }
        ),
        encoding="utf-8",
    )


def rsa_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode("ascii")


GITHUB_APP_PRIVATE_KEY = rsa_private_key()


def issue_certificate(hostname: str) -> tuple[str, str]:
    """Return a new CA certificate and a chain file for a leaf it signed."""
    now = datetime.now(timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test CA")])

    def certificate(subject, key, extension):
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(extension, critical=False)
            .sign(ca_key, hashes.SHA256())
            .public_bytes(serialization.Encoding.PEM)
            .decode("ascii")
        )

    authority = certificate(ca_name, ca_key, x509.BasicConstraints(True, None))
    leaf = certificate(
        x509.Name([]),
        leaf_key,
        x509.SubjectAlternativeName([x509.DNSName(hostname)]),
    )
    key_pem = leaf_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return authority, leaf + key_pem


@contextlib.contextmanager
def tls_server(chain: str, *, postgres: bool, answer: bytes = b"S"):
    """Serve one TLS connection on loopback, after SSLRequest when postgres."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "chain"
        path.write_text(chain, encoding="ascii")
        context.load_cert_chain(path)
    received: list[bytes] = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(5)

        def serve() -> None:
            with contextlib.suppress(OSError):
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(5)
                    if postgres:
                        received.append(connection.recv(8))
                        connection.sendall(answer)
                        if answer != b"S":
                            return
                    with context.wrap_socket(connection, server_side=True) as tls:
                        tls.recv(1)

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            yield listener.getsockname()[1], received
        finally:
            thread.join()


def grpc_web_body(message: bytes, trailers: bytes) -> str:
    """Encode one gRPC-web message frame and its trailer frame."""
    frames = b"".join(
        bytes([flag]) + len(data).to_bytes(4, "big") + data
        for flag, data in ((0, message), (0x80, trailers))
    )
    return base64.b64encode(frames).decode()


def node_firewall_answers(platform: str):
    return load_json(FIXTURE_DIR / f"node-firewall-{platform}-answers.json")


def passing_answers(now: datetime | None = None):
    answers = load_json(PASSING_FIXTURE)
    variables = yaml.safe_load(
        (ROOT / "ansible/group_vars/all/vars.yml").read_text(encoding="utf-8")
    )
    gateway_version = variables["gateway_api_version"]
    cilium_version = str(variables["cilium_version"])
    requests = answers["requests"]
    for crd in requests[
        "GET /apis/apiextensions.k8s.io/v1/customresourcedefinitions"
    ]["body"]["items"]:
        if crd["metadata"]["name"].endswith(".gateway.networking.k8s.io"):
            crd["metadata"]["annotations"][
                "gateway.networking.k8s.io/bundle-version"
            ] = gateway_version
    image_tag = cilium_version if cilium_version.startswith("v") else f"v{cilium_version}"
    cilium_daemonset = requests["GET /apis/apps/v1/namespaces/kube-system/daemonsets/cilium"]
    cilium_daemonset["body"]["spec"]["template"]["spec"]["containers"][0][
        "image"
    ] = f"quay.io/cilium/cilium:{image_tag}"
    requests[
        "GET /api/v1/namespaces/kube-system/configmaps/alexandria-bootstrap-verified"
    ]["body"]["data"]["cilium-version"] = cilium_version
    requests[ROOT_APPLICATION_PATH]["body"]["status"]["reconciledAt"] = (
        (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    requests["GET /api/v1/namespaces/argocd/secrets"]["body"]["items"][0]["data"][
        "githubAppPrivateKey"
    ] = base64.b64encode(GITHUB_APP_PRIVATE_KEY.encode()).decode()
    answers["probe"]["http"] = node_firewall_answers("k3s")["probe"]["http"]
    return answers


class VerifyPlatformTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.verify = load_verify_module()

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.tmp = Path(self.temp_dir.name)

    def write_allowlist(self, document) -> Path:
        path = self.tmp / "allowlist.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def repository_root_with_split_dns_tfvars(
        self,
        name: str,
        tfvars: str = 'private_dns_address = "100.64.0.207"\n',
    ) -> Path:
        root = self.tmp / f"split-dns-{name}"
        root.mkdir(parents=True)
        for directory in ("ansible", "docs"):
            (root / directory).symlink_to(ROOT / directory)
        path = root / "tofu/external/terraform.tfvars"
        path.parent.mkdir(parents=True)
        path.write_text(tfvars, encoding="utf-8")
        return root

    def run_command(
        self,
        arguments: list[str],
        *,
        answers=None,
        allowlist=None,
        report: Path | None = None,
        root: Path = ROOT,
        now: datetime | None = None,
    ):
        allowlist_path = self.write_allowlist(
            {"BootstrapReady": {}} if allowlist is None else allowlist
        )
        if answers is None:
            answers = passing_answers()
        cluster = self.verify.RecordedCluster(answers)
        tailnet_client = self.verify.RecordedTailnetClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        dns_client = self.verify.RecordedDnsClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        resolver_client = self.verify.RecordedResolverClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        http_probe = self.verify.RecordedHttpProbeClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        split_dns_client = self.verify.RecordedTailscaleDnsStatusClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        route_probe = self.verify.RecordedRouteProbeClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        github_client = self.verify.RecordedGitHubAppClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        release_client = self.verify.RecordedReleaseFileClient(
            answers.get("probe", {}) if isinstance(answers, dict) else {}
        )
        argv = list(arguments)
        if report is not None:
            argv.extend(["--report", str(report)])
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = self.verify.run(
                argv,
                cluster=cluster,
                root=root,
                allowlist_path=allowlist_path,
                now=now,
                tailnet_client=tailnet_client,
                dns_client=dns_client,
                resolver_client=resolver_client,
                http_probe=http_probe,
                split_dns_client=split_dns_client,
                route_probe=route_probe,
                readonly_kubeconfig=self.readonly_kubeconfig(),
                github_client=github_client,
                release_client=release_client,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def readonly_kubeconfig(self) -> Path:
        """A read-only kubeconfig whose certificate lasts 30 days from today."""
        path = self.tmp / "alexandria-readonly.config"
        if not path.exists():
            write_readonly_kubeconfig(path, READONLY_CERTIFICATE)
        return path

    def test_passing_gate_exits_zero(self) -> None:
        code, output, _ = self.run_command(["--gate", "api-reachable"])
        self.assertEqual(code, 0)
        self.assertIn("PASS api-reachable", output)

    def test_passing_bootstrap_verdict_exits_zero(self) -> None:
        code, output, _ = self.run_command(["--platform", "k3s", "--verdict", "BootstrapReady"])
        self.assertEqual(code, 0, output)
        self.assertIn("BootstrapReady: granted", output)
        for gate in self.verify.BOOTSTRAP_GATES:
            self.assertIn(f"PASS {gate}", output)

    def test_failing_gate_exits_one(self) -> None:
        answers = passing_answers()
        deployment = answers["requests"][
            "GET /apis/apps/v1/namespaces/kube-system/deployments/coredns"
        ]["body"]
        deployment["status"]["readyReplicas"] = 0
        deployment["status"]["conditions"] = []
        code, output, _ = self.run_command(
            ["--gate", "coredns-healthy"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL coredns-healthy", output)

    def test_storage_gate_passes(self) -> None:
        code, output, _ = self.run_command(
            ["--gate", "storage"], answers=load_json(STORAGE_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS storage", output)

    def test_storage_gate_fails_when_deployment_missing(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        answers["requests"][STORAGE_DEPLOYMENT_PATH] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn(
            "deployment/local-path-storage/local-path-provisioner not found", output
        )

    def test_storage_gate_fails_when_deployment_not_available(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        deployment = answers["requests"][STORAGE_DEPLOYMENT_PATH]["body"]
        deployment["status"]["readyReplicas"] = 1
        deployment["status"]["conditions"] = []
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn(
            "deployment/local-path-storage/local-path-provisioner is not "
            "available with a ready replica",
            output,
        )

    def test_storage_gate_fails_when_available_replicas_is_zero(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        deployment = answers["requests"][STORAGE_DEPLOYMENT_PATH]["body"]
        deployment["status"]["readyReplicas"] = 1
        deployment["status"]["availableReplicas"] = 0
        deployment["status"]["conditions"] = [
            {
                "type": "Available",
                "status": "True",
                "reason": "MinimumReplicasAvailable",
                "message": "Deployment has minimum availability.",
            }
        ]
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn(
            "deployment/local-path-storage/local-path-provisioner is not "
            "available with a ready replica",
            output,
        )

    def test_storage_gate_fails_without_default_storage_class(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        storage_class = answers["requests"][STORAGE_CLASSES_PATH]["body"]["items"][0]
        storage_class["metadata"]["annotations"].pop(
            "storageclass.kubernetes.io/is-default-class"
        )
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn("no default StorageClass", output)

    def test_storage_gate_fails_with_second_default_storage_class(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        items = answers["requests"][STORAGE_CLASSES_PATH]["body"]["items"]
        items.append(
            {
                "apiVersion": "storage.k8s.io/v1",
                "kind": "StorageClass",
                "metadata": {
                    "name": "second-default",
                    "annotations": {
                        "storageclass.kubernetes.io/is-default-class": "true"
                    },
                },
                "provisioner": "rancher.io/local-path",
            }
        )
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn("found 2 default StorageClasses", output)
        self.assertNotIn("second-default", output)

    def test_storage_gate_fails_with_stable_and_beta_defaults(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        items = answers["requests"][STORAGE_CLASSES_PATH]["body"]["items"]
        items.append(
            {
                "apiVersion": "storage.k8s.io/v1",
                "kind": "StorageClass",
                "metadata": {
                    "name": "beta-default",
                    "annotations": {
                        "storageclass.beta.kubernetes.io/is-default-class": "true"
                    },
                },
                "provisioner": "rancher.io/local-path",
            }
        )
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn("found 2 default StorageClasses", output)
        self.assertNotIn("beta-default", output)

    def test_storage_gate_fails_with_wrong_provisioner(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        storage_class = answers["requests"][STORAGE_CLASSES_PATH]["body"]["items"][0]
        storage_class["provisioner"] = "example.com/other"
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn(
            "default StorageClass does not have provisioner 'rancher.io/local-path'",
            output,
        )
        self.assertNotIn("example.com/other", output)

    def test_storage_gate_fails_with_wrong_default_storage_class_name(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        storage_class = answers["requests"][STORAGE_CLASSES_PATH]["body"]["items"][0]
        storage_class["metadata"]["name"] = "other-path"
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn("default StorageClass is not 'local-path'", output)
        self.assertNotIn("other-path", output)

    def test_storage_gate_error_answer_exits_two(self) -> None:
        for path in (STORAGE_DEPLOYMENT_PATH, STORAGE_CLASSES_PATH):
            with self.subTest(path=path):
                answers = load_json(STORAGE_FIXTURE)
                answers["requests"][path]["status"] = 403
                code, output, _ = self.run_command(
                    ["--gate", "storage"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR storage", output)

    def test_storage_gate_collects_deployment_gate_failure_before_authorization_error(
        self,
    ) -> None:
        answers = load_json(STORAGE_FIXTURE)
        answers["requests"][STORAGE_DEPLOYMENT_PATH]["status"] = 429
        answers["requests"][STORAGE_CLASSES_PATH]["status"] = 403
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 2, output)
        self.assertIn("ERROR storage", output)

    def test_storage_gate_reports_deployment_gate_failure_and_continues(self) -> None:
        answers = load_json(STORAGE_FIXTURE)
        answers["requests"][STORAGE_DEPLOYMENT_PATH]["status"] = 429
        code, output, _ = self.run_command(["--gate", "storage"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL storage", output)
        self.assertIn("returned HTTP 429", output)

    def test_unreachable_api_exits_two(self) -> None:
        answers = load_json(UNREACHABLE_FIXTURE)
        code, output, _ = self.run_command(
            ["--verdict", "BootstrapReady"], answers=answers
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR", output)

    def test_api_server_error_cannot_be_evaluated_exits_two(self) -> None:
        answers = passing_answers()
        answers["requests"][
            "GET /apis/apps/v1/namespaces/kube-system/deployments/coredns"
        ]["status"] = 500
        code, output, _ = self.run_command(
            ["--gate", "coredns-healthy"], answers=answers
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR coredns-healthy", output)

    def test_unreadable_ownership_precondition_exits_two(self) -> None:
        root = self.tmp / "bad-ownership-root"
        ownership = root / "docs/validation/ownership.json"
        ownership.parent.mkdir(parents=True)
        ownership.write_text("{not json", encoding="utf-8")
        code, output, _ = self.run_command(
            ["--platform", "k3s", "--gate", "ownership-disjoint"],
            answers=passing_answers(),
            root=root,
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR ownership-disjoint", output)

    def test_allowlisted_failure_withholds_verdict_and_prints_ticket(self) -> None:
        answers = passing_answers()
        deployment = answers["requests"][
            "GET /apis/apps/v1/namespaces/kube-system/deployments/coredns"
        ]["body"]
        deployment["status"]["readyReplicas"] = 0
        deployment["status"]["conditions"] = []
        allowlist = {"BootstrapReady": {"coredns-healthy": ISSUE_URL}}
        report_dir = self.tmp / "reports"
        code, output, _ = self.run_command(
            ["--platform", "k3s", "--verdict", "BootstrapReady"],
            answers=answers,
            allowlist=allowlist,
            report=report_dir,
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL coredns-healthy", output)
        self.assertIn(ISSUE_URL, output)
        self.assertIn("BootstrapReady: withheld", output)
        reports = list(report_dir.glob("*-BootstrapReady.md"))
        self.assertEqual(len(reports), 1)
        report_text = reports[0].read_text(encoding="utf-8")
        self.assertIn(ISSUE_URL, report_text)
        self.assertIn("BootstrapReady: withheld", report_text)

    def test_passing_gate_still_allowlisted_is_a_failure(self) -> None:
        allowlist = {"BootstrapReady": {"api-reachable": ISSUE_URL}}
        report_dir = self.tmp / "stale-reports"
        code, output, _ = self.run_command(
            ["--platform", "k3s", "--verdict", "BootstrapReady"],
            allowlist=allowlist,
            report=report_dir,
        )
        self.assertEqual(code, 1)
        self.assertIn("still allowlisted", output)
        self.assertIn("FAIL api-reachable", output)
        self.assertIn(ISSUE_URL, output)
        self.assertIn("BootstrapReady: withheld", output)
        reports = list(report_dir.glob("*-BootstrapReady.md"))
        self.assertEqual(len(reports), 1)
        report_text = reports[0].read_text(encoding="utf-8")
        self.assertIn(
            "| api-reachable | FAIL | " + ISSUE_URL + " |", report_text
        )
        self.assertNotIn("| api-reachable | PASS |", report_text)
        self.assertIn("BootstrapReady: withheld", report_text)

    def test_real_allowlist_names_existing_gates_and_issue_urls(self) -> None:
        document = load_json(ALLOWLIST)
        self.assertEqual(self.verify.validate_allowlist(document), [])
        for verdict, entries in document.items():
            self.assertIn(verdict, self.verify.VERDICT_GATES)
            for gate, url in entries.items():
                self.assertIn(gate, self.verify.VERDICT_GATES[verdict])
                self.assertRegex(
                    url,
                    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[0-9]+$",
                )

    def test_invalid_allowlist_is_refused_with_exit_two(self) -> None:
        for document in (
            {"BootstrapReady": {"not-a-gate": ISSUE_URL}},
            {"BootstrapReady": {"api-reachable": "not-a-url"}},
            {"UnknownVerdict": {"api-reachable": ISSUE_URL}},
            [],
        ):
            with self.subTest(document=document):
                code, _, stderr = self.run_command(
                    ["--gate", "api-reachable"], allowlist=document
                )
                self.assertEqual(code, 2)
                self.assertIn("ERROR", stderr)

    def test_report_is_sanitized_and_contains_required_fields(self) -> None:
        report_dir = self.tmp / "reports"
        fixed_now = datetime(2026, 12, 25, 12, 34, 56, tzinfo=timezone.utc)
        code, output, _ = self.run_command(
            ["--platform", "k3s", "--verdict", "BootstrapReady"],
            answers=passing_answers(fixed_now),
            report=report_dir,
            now=fixed_now,
        )
        self.assertEqual(code, 0, output)
        report_path = report_dir / "20261225T123456Z-BootstrapReady.md"
        self.assertTrue(report_path.exists())
        report_text = report_path.read_text(encoding="utf-8")
        for required in (
            "- Date: 2026-12-25T12:34:56Z",
            "- Duration:",
            "- Source revisions: alexandria-infra ",
            "; alexandria-platform 93ea104cd3d0822211ce684bd0d913f62076842b",
            "- Component pin K3s:",
            "- Component pin Cilium:",
            "- Component pin Gateway API:",
            "- Component pin Argo CD chart: 10.20.14",
            "- Component pin Argo CD: v3.6.7",
            "| Gate | Result | Ticket | Detail |",
            "BootstrapReady: granted",
        ):
            self.assertIn(required, report_text)
        for sentinel in (
            GITHUB_APP_PRIVATE_KEY.splitlines()[1],
            base64.b64encode(GITHUB_APP_PRIVATE_KEY.encode()).decode(),
            "test-sentinel-admin-password-0004",
            "test-sentinel-certificate-0005",
            "-----BEGIN CERTIFICATE-----",
            "test-sentinel",
            base64.b64encode(REPOSITORY_URL.encode()).decode(),
        ):
            self.assertNotIn(sentinel, report_text)
            self.assertNotIn(sentinel, output)

    def test_sanitize_redacts_secret_material(self) -> None:
        private_key = (
            "-----BEGIN " + "PRIVATE KEY-----abc" + "-----END PRIVATE KEY-----"
        )
        token = "gh" + "p_" + "1234567890abcdef"
        assignment = "pass" + "word: test-sentinel-value-123456"
        redacted = self.verify.sanitize_text(
            "\n".join((private_key, token, assignment))
        )
        self.assertNotIn("abc", redacted)
        self.assertNotIn(token, redacted)
        self.assertNotIn("test-sentinel-value-123456", redacted)
        self.assertIn("[redacted", redacted)

    def test_report_without_observed_platform_revision_says_unavailable(self) -> None:
        answers = passing_answers()
        answers["requests"][
            "GET /apis/argoproj.io/v1alpha1/namespaces/argocd/applications/root"
        ]["body"]["status"]["sync"].pop("revision")
        report_dir = self.tmp / "unavailable-revision-reports"
        code, output, _ = self.run_command(
            ["--gate", "api-reachable"],
            answers=answers,
            report=report_dir,
        )
        self.assertEqual(code, 0, output)
        report_text = next(report_dir.glob("*-gates.md")).read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "alexandria-platform unavailable (reconciled Desired-state revision not observed)",
            report_text,
        )

    def test_report_does_not_render_unsanitized_marker_versions_or_stale_allowlist(self) -> None:
        answers = passing_answers()
        marker = answers["requests"][
            "GET /api/v1/namespaces/kube-system/configmaps/alexandria-bootstrap-verified"
        ]["body"]["data"]
        marker["cilium-version"] = "ghp_" + "1234567890abcdef" + "-test-sentinel-version"
        marker["verified-at"] = "-----BEGIN CERTIFICATE-----test-sentinel-cert-0005-----END CERTIFICATE-----"
        report_dir = self.tmp / "marker-report"
        code, output, _ = self.run_command(
            ["--gate", "cross-node-connectivity"],
            answers=answers,
            report=report_dir,
        )
        self.assertEqual(code, 1)
        reports = list(report_dir.glob("*-gates.md"))
        self.assertEqual(len(reports), 1)
        report_text = reports[0].read_text(encoding="utf-8")
        for sentinel in (
            "ghp_" + "1234567890abcdef",
            "test-sentinel-version",
            "test-sentinel-cert-0005",
            "-----BEGIN CERTIFICATE-----",
        ):
            self.assertNotIn(sentinel, output)
            self.assertNotIn(sentinel, report_text)
        self.assertIn("FAIL cross-node-connectivity", output)
        self.assertIn("| cross-node-connectivity | FAIL |", report_text)

    def test_repository_scope_needs_no_session_or_signing_key(self) -> None:
        answers = passing_answers()
        self.assertNotIn(ARGOCD_SECRET_PATH, answers["requests"])
        self.assertFalse([key for key in answers["requests"] if "/proxy/" in key])
        code, output, _ = self.run_command(
            ["--gate", "repository-scope"], answers=answers
        )
        self.assertEqual(code, 0, output)
        self.assertFalse(hasattr(self.verify, "_argocd_auth_headers"))

    def test_repository_scope_requires_a_live_root_connection(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)

        def run(mutate):
            answers = passing_answers()
            status = answers["requests"][ROOT_APPLICATION_PATH]["body"]["status"]
            status["reconciledAt"] = "2026-12-27T11:45:00Z"
            mutate(status)
            return self.run_command(
                ["--gate", "repository-scope"], answers=answers, now=now
            )

        code, output, _ = run(lambda status: None)
        self.assertEqual(code, 0, output)
        code, output, _ = run(
            lambda status: status.update(
                conditions=[{"type": "OrphanedResourceWarning"}]
            )
        )
        self.assertEqual(code, 0, output)
        cases = (
            (
                lambda status: status.update(reconciledAt="2026-12-27T11:44:59Z"),
                "not reconciled in the last 15 minutes",
            ),
            (lambda status: status.pop("reconciledAt"), "no reconciliation time"),
            (
                lambda status: status.update(reconciledAt="2026-12-27T12:02:01Z"),
                "reconciled in the future",
            ),
            (lambda status: status["sync"].pop("revision"), "no synchronized commit"),
            (
                lambda status: status["sync"].update(revision="main"),
                "no synchronized commit",
            ),
            (
                lambda status: status.update(
                    conditions=[{"type": "ComparisonError"}]
                ),
                "reports ComparisonError",
            ),
            (
                lambda status: status.update(
                    conditions=[{"type": "InvalidSpecError"}]
                ),
                "reports InvalidSpecError",
            ),
            (
                lambda status: status.update(conditions=[{"type": "Unheard-canary"}]),
                "reports an unknown condition",
            ),
        )
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                code, output, _ = run(mutate)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL repository-scope", output)
                self.assertIn(expected, output)
                self.assertNotIn("canary", output)
        code, output, _ = run(
            lambda status: status.update(reconciledAt="2026-12-27T12:02:00Z")
        )
        self.assertEqual(code, 0, output)

    def github_answers(self, **changes):
        answers = passing_answers()
        answers["probe"]["github"].update(changes)
        return answers

    def test_repository_scope_fails_when_github_does_not_confirm_the_app(self) -> None:
        def installation(**changes):
            body = dict(passing_answers()["probe"]["github"]["body"], **changes)
            return {"body": body}

        cases = (
            ({"status": 401}, "refused the App credential with HTTP 401"),
            ({"status": 403}, "with HTTP 403"),
            ({"status": 404}, "with HTTP 404"),
            (installation(app_id=1), "belongs to another App"),
            (installation(suspended_at="canary"), "is suspended"),
            (installation(repository_selection="all"), "not limited to selected"),
            (
                installation(permissions={"contents": "write", "metadata": "read"}),
                "exactly contents:read and metadata:read",
            ),
            (
                installation(
                    permissions={"contents": "read", "metadata": "read", "issues": "read"}
                ),
                "exactly contents:read",
            ),
            (installation(permissions={"metadata": "read"}), "exactly contents:read"),
        )
        for changes, expected in cases:
            with self.subTest(expected=expected):
                code, output, _ = self.run_command(
                    ["--gate", "repository-scope"],
                    answers=self.github_answers(**changes),
                )
                self.assertEqual(code, 1, output)
                self.assertIn(expected, output)
                self.assertNotIn("canary", output)

    def test_repository_scope_unanswered_github_is_an_error(self) -> None:
        for changes in ({"status": 500}, {"status": 301}, {"error": "network"}):
            with self.subTest(changes=changes):
                code, output, _ = self.run_command(
                    ["--gate", "repository-scope"],
                    answers=self.github_answers(**changes),
                )
                self.assertEqual(code, 2, output)

    def test_repository_scope_fails_on_an_unusable_private_key(self) -> None:
        answers = passing_answers()
        answers["requests"]["GET /api/v1/namespaces/argocd/secrets"]["body"]["items"][
            0
        ]["data"]["githubAppPrivateKey"] = base64.b64encode(b"canary-key").decode()
        code, output, _ = self.run_command(
            ["--gate", "repository-scope"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("not a usable RSA key", output)
        self.assertNotIn("canary", output)

    def test_github_app_token_is_short_lived_and_signed_by_the_key(self) -> None:
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        token = self.verify.github_app_token("123", GITHUB_APP_PRIVATE_KEY, now)
        header, claims, signature = (
            base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
            for part in token.split(".")
        )
        self.assertEqual(json.loads(header), {"alg": "RS256", "typ": "JWT"})
        claims_document = json.loads(claims)
        self.assertEqual(claims_document["iss"], "123")
        self.assertEqual(claims_document["iat"], int(now.timestamp()) - 60)
        self.assertEqual(claims_document["exp"], int(now.timestamp()) + 300)
        serialization.load_pem_private_key(
            GITHUB_APP_PRIVATE_KEY.encode(), password=None
        ).public_key().verify(
            signature,
            token.rsplit(".", 1)[0].encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )

    def test_github_client_sends_one_get_and_quotes_nothing(self) -> None:
        requests = []

        def opener(request, timeout):
            requests.append(request)
            raise urllib.error.HTTPError(request.full_url, 401, "canary", {}, None)

        client = self.verify.GitHubAppClient(opener=opener)
        self.assertEqual(client.installation("42", "jwt"), (401, None))
        self.assertEqual(
            [(r.get_method(), r.full_url, r.data) for r in requests],
            [("GET", "https://api.github.com/app/installations/42", None)],
        )

        def broken(request, timeout):
            raise urllib.error.URLError("canary jwt")

        with self.assertRaises(self.verify.ClusterUnreachable) as raised:
            self.verify.GitHubAppClient(opener=broken).installation("42", "jwt")
        self.assertNotIn("canary", str(raised.exception))
        with self.assertRaises(self.verify.ClusterUnreachable):
            client.installation("42/../x", "jwt")
        self.assertEqual(len(requests), 1)
        self.assertIsNone(
            self.verify._NoRedirect().redirect_request(None, None, 302, "", {}, "x")
        )

    def test_repository_scope_negative_cases(self) -> None:
        path = "GET /api/v1/namespaces/argocd/secrets"
        cases = []
        two = passing_answers()
        duplicate = copy.deepcopy(two["requests"][path]["body"]["items"][0])
        duplicate["metadata"]["name"] = "second-repository"
        two["requests"][path]["body"]["items"].append(duplicate)
        cases.append(("two repository Secrets", two, "found 2"))

        wrong_url = passing_answers()
        wrong = b"https://github.com/example/other.git"
        wrong_url["requests"][path]["body"]["items"][0]["data"]["url"] = (
            base64.b64encode(wrong).decode()
        )
        cases.append(("wrong URL", wrong_url, "URL does not match"))

        repo_creds = passing_answers()
        repo_creds["requests"][path]["body"]["items"].append(
            {
                "metadata": {
                    "name": "robot-creds",
                    "namespace": "argocd",
                    "labels": {"argocd.argoproj.io/secret-type": "repo-creds"},
                },
                "data": {},
            }
        )
        cases.append(("repo-creds present", repo_creds, "repo-creds"))

        for forbidden_field in ("project", "username", "password", "sshPrivateKey"):
            extra = passing_answers()
            extra["requests"][path]["body"]["items"][0]["data"][forbidden_field] = (
                base64.b64encode(b"forbidden").decode()
            )
            cases.append(
                (
                    f"forbidden credential field {forbidden_field}",
                    extra,
                    "outside the declared GitHub App keys",
                )
            )

        wrong_app_id = passing_answers()
        wrong_app_id["requests"][path]["body"]["items"][0]["data"][
            "githubAppID"
        ] = base64.b64encode(b"9999999").decode()
        cases.append(
            ("wrong App ID", wrong_app_id, "GitHub App ID does not match")
        )

        wrong_installation_id = passing_answers()
        wrong_installation_id["requests"][path]["body"]["items"][0]["data"][
            "githubAppInstallationID"
        ] = base64.b64encode(b"9999999").decode()
        cases.append(
            (
                "wrong installation ID",
                wrong_installation_id,
                "installation ID does not match",
            )
        )

        credential_template = passing_answers()
        credential_template["requests"][path]["body"]["items"].append(
            {
                "metadata": {
                    "name": "template",
                    "namespace": "argocd",
                    "labels": {
                        "argocd.argoproj.io/secret-type": "credential-template"
                    },
                },
                "data": {},
            }
        )
        cases.append(
            (
                "credential template present",
                credential_template,
                "credential-template",
            )
        )

        for label, answers, expected in cases:
            with self.subTest(case=label):
                code, output, _ = self.run_command(
                    ["--gate", "repository-scope"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL repository-scope", output)
                self.assertIn(expected, output)

    def test_ownership_disjoint_negative_cases(self) -> None:
        answers = passing_answers()
        tracking = answers["requests"][
            "GET /api/v1/namespaces/argocd/configmaps/argocd-cm"
        ]["body"]
        tracking["metadata"]["annotations"] = {
            "argocd.argoproj.io/tracking-id": "test-tracking"
        }
        code, output, _ = self.run_command(
            ["--gate", "ownership-disjoint"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("tracking-id annotation", output)

        legacy = passing_answers()
        legacy["requests"][
            "GET /api/v1/namespaces/argocd/configmaps/argocd-cm"
        ]["body"]["metadata"]["labels"] = {"argocd.argoproj.io/instance": "x"}
        code, output, _ = self.run_command(
            ["--gate", "ownership-disjoint"], answers=legacy
        )
        self.assertEqual(code, 1)
        self.assertIn("instance label", output)

        missing = passing_answers()
        missing["requests"][
            "GET /api/v1/namespaces/argocd/configmaps/argocd-cmd-params-cm"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "ownership-disjoint"], answers=missing
        )
        self.assertEqual(code, 1)
        self.assertIn("bootstrap claim v1/ConfigMap/argocd/argocd-cmd-params-cm is missing", output)

        root = self.tmp / "ownership-overlap-root"
        ownership = root / "docs/validation/ownership.json"
        ownership.parent.mkdir(parents=True)
        overlap = {
            "bootstrap": ["cilium"],
            "reconciled": ["platform-catalog"],
            "resource_claims": {
                "bootstrap": ["v1/ConfigMap/argocd/argocd-cm"],
                "reconciled": ["v1/ConfigMap/argocd/argocd-cm"],
            },
        }
        ownership.write_text(json.dumps(overlap), encoding="utf-8")
        code, output, _ = self.run_command(
            ["--platform", "k3s", "--gate", "ownership-disjoint"], answers=passing_answers(), root=root
        )
        self.assertEqual(code, 1)
        self.assertIn("resource claims overlap", output)

        malformed_root = self.tmp / "ownership-malformed-root"
        malformed_ownership = malformed_root / "docs/validation/ownership.json"
        malformed_ownership.parent.mkdir(parents=True)
        malformed_ownership.write_text(
            json.dumps(
                {
                    "bootstrap": ["cilium"],
                    "reconciled": ["platform-catalog"],
                    "resource_claims": {
                        "bootstrap": ["v1/ConfigMap/argocd/argocd-cm", 42],
                        "reconciled": [],
                    },
                }
            ),
            encoding="utf-8",
        )
        code, output, _ = self.run_command(
            ["--platform", "k3s", "--gate", "ownership-disjoint"],
            answers=passing_answers(),
            root=malformed_root,
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR ownership-disjoint", output)
        self.assertIn("must be a list of strings", output)

        tracking_answers = load_json(
            FIXTURE_DIR / "ownership-claim-tracking-answers.json"
        )
        code, output, _ = self.run_command(
            ["--gate", "ownership-disjoint"], answers=tracking_answers
        )
        self.assertEqual(code, 1)
        self.assertIn("v1/Service/argocd/argocd-server", output)
        self.assertIn("tracking-id annotation", output)

    def test_cilium_healthy_requires_socket_lb_hostns_only(self) -> None:
        answers = passing_answers()
        data = answers["requests"][
            "GET /api/v1/namespaces/kube-system/configmaps/cilium-config"
        ]["body"]["data"]
        del data["bpf-lb-sock-hostns-only"]
        code, output, _ = self.run_command(
            ["--gate", "cilium-healthy"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL cilium-healthy", output)
        self.assertIn("bpf-lb-sock-hostns-only", output)

        false_value = passing_answers()
        false_value["requests"][
            "GET /api/v1/namespaces/kube-system/configmaps/cilium-config"
        ]["body"]["data"]["bpf-lb-sock-hostns-only"] = "false"
        code, output, _ = self.run_command(
            ["--gate", "cilium-healthy"], answers=false_value
        )
        self.assertEqual(code, 1)
        self.assertIn("bpf-lb-sock-hostns-only", output)

    def test_cilium_healthy_requires_gateway_alpn_and_app_protocol(self) -> None:
        for key in ("enable-gateway-api-alpn", "enable-gateway-api-app-protocol"):
            with self.subTest(key=key):
                answers = passing_answers()
                answers["requests"][
                    "GET /api/v1/namespaces/kube-system/configmaps/cilium-config"
                ]["body"]["data"][key] = "false"
                code, output, _ = self.run_command(
                    ["--gate", "cilium-healthy"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn(f"cilium-config differs for {key}", output)

    def test_malformed_list_fixture_cannot_pass_or_look_empty(self) -> None:
        answers = load_json(FIXTURE_DIR / "malformed-list-answers.json")
        code, output, _ = self.run_command(
            ["--gate", "legacy-datapath-absent"], answers=answers
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR legacy-datapath-absent", output)
        self.assertIn("missing items", output)

    def test_cross_node_connectivity_requires_current_observation(self) -> None:
        not_ready_pod = passing_answers()
        not_ready_pod["requests"]["GET /api/v1/namespaces/kube-system/pods"][
            "body"
        ]["items"][0]["status"]["conditions"][0]["status"] = "False"
        code, output, _ = self.run_command(
            ["--gate", "cross-node-connectivity"],
            answers=not_ready_pod,
        )
        self.assertEqual(code, 1)
        self.assertIn("Cilium agent Pods are not all Running and Ready", output)

        endpoint_not_ready = passing_answers()
        endpoint_not_ready["requests"][
            "GET /apis/cilium.io/v2/ciliumendpoints"
        ]["body"]["items"][0]["status"]["state"] = "not-ready"
        code, output, _ = self.run_command(
            ["--gate", "cross-node-connectivity"],
            answers=endpoint_not_ready,
        )
        self.assertEqual(code, 1)
        self.assertIn("CiliumEndpoint(s) are not ready", output)

        malformed_endpoints = passing_answers()
        malformed_endpoints["requests"][
            "GET /apis/cilium.io/v2/ciliumendpoints"
        ] = {"status": 200, "body": {"kind": "CiliumEndpointList"}}
        code, output, _ = self.run_command(
            ["--gate", "cross-node-connectivity"],
            answers=malformed_endpoints,
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR cross-node-connectivity", output)

        missing_pods = passing_answers()
        missing_pods["requests"].pop("GET /api/v1/namespaces/kube-system/pods")
        code, output, _ = self.run_command(
            ["--gate", "cross-node-connectivity"],
            answers=missing_pods,
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR cross-node-connectivity", output)

    def test_other_gate_negative_cases(self) -> None:
        crd_path = "GET /apis/apiextensions.k8s.io/v1/customresourcedefinitions"
        extra_crd = passing_answers()
        extra_crd["requests"][crd_path]["body"]["items"].append(
            {
                "metadata": {
                    "name": "listenersets.gateway.networking.k8s.io",
                    "annotations": {
                        "gateway.networking.k8s.io/bundle-version": "v1.6.1"
                    },
                },
                "spec": {"group": "gateway.networking.k8s.io"},
            }
        )
        code, output, _ = self.run_command(
            ["--gate", "gateway-crds"], answers=extra_crd
        )
        self.assertEqual(code, 1)
        self.assertIn("unexpected listenersets", output)

        legacy = passing_answers()
        legacy["requests"]["GET /apis/apps/v1/deployments"]["body"]["items"].append(
            {"metadata": {"name": "traefik", "namespace": "kube-system"}}
        )
        code, output, _ = self.run_command(
            ["--gate", "legacy-datapath-absent"], answers=legacy
        )
        self.assertEqual(code, 1)
        self.assertIn("deployment/kube-system/traefik", output)

        mismatch = passing_answers()
        mismatch["requests"][
            "GET /api/v1/namespaces/kube-system/configmaps/alexandria-bootstrap-verified"
        ]["body"]["data"]["cilium-version"] = "1.99.0"
        code, output, _ = self.run_command(
            ["--gate", "cross-node-connectivity"], answers=mismatch
        )
        self.assertEqual(code, 1)
        self.assertIn("running", output)

        bad_time = passing_answers()
        bad_time["requests"][
            "GET /api/v1/namespaces/kube-system/configmaps/alexandria-bootstrap-verified"
        ]["body"]["data"]["verified-at"] = "yesterday"
        code, output, _ = self.run_command(
            ["--gate", "cross-node-connectivity"], answers=bad_time
        )
        self.assertEqual(code, 1)
        self.assertIn("RFC3339", output)

        proxy = passing_answers()
        proxy["requests"][
            "GET /apis/apps/v1/namespaces/kube-system/daemonsets/kube-proxy"
        ] = {
            "status": 200,
            "body": {"metadata": {"name": "kube-proxy", "namespace": "kube-system"}},
        }
        code, output, _ = self.run_command(
            ["--gate", "kube-proxy-replaced"], answers=proxy
        )
        self.assertEqual(code, 1)
        self.assertIn("kube-proxy", output)

        root_wrong = passing_answers()
        root_wrong["requests"]["GET /apis/argoproj.io/v1alpha1/applications"]["body"][
            "items"
        ][0]["spec"]["source"]["path"] = "clusters/homelab/bootstrap"
        code, output, _ = self.run_command(
            ["--gate", "root-handoff"], answers=root_wrong
        )
        self.assertEqual(code, 1)
        self.assertIn("clusters/homelab", output)

        stale_status = passing_answers()
        stale_status["requests"]["GET /apis/argoproj.io/v1alpha1/applications"]["body"][
            "items"
        ][0]["status"]["sync"]["comparedTo"]["source"][
            "path"
        ] = "clusters/homelab/bootstrap"
        code, output, _ = self.run_command(
            ["--gate", "root-handoff"], answers=stale_status
        )
        self.assertEqual(code, 1)
        self.assertIn("observed sync path is not clusters/homelab", output)

        invalid_settings = []
        revision = passing_answers()
        revision["requests"]["GET /apis/argoproj.io/v1alpha1/applications"]["body"][
            "items"
        ][0]["spec"]["source"]["targetRevision"] = "feature"
        invalid_settings.append(("targetRevision is not main", revision))

        destination = passing_answers()
        destination["requests"]["GET /apis/argoproj.io/v1alpha1/applications"][
            "body"
        ]["items"][0]["spec"]["destination"]["server"] = "https://example.invalid"
        invalid_settings.append(("destination server is not in-cluster", destination))

        allow_empty = passing_answers()
        allow_empty["requests"]["GET /apis/argoproj.io/v1alpha1/applications"][
            "body"
        ]["items"][0]["spec"]["syncPolicy"]["automated"]["allowEmpty"] = True
        invalid_settings.append(("allowEmpty is not false", allow_empty))

        prune = passing_answers()
        prune["requests"]["GET /apis/argoproj.io/v1alpha1/applications"]["body"][
            "items"
        ][0]["spec"]["syncPolicy"]["automated"]["prune"] = False
        invalid_settings.append(("prune is not true", prune))

        self_heal = passing_answers()
        self_heal["requests"]["GET /apis/argoproj.io/v1alpha1/applications"][
            "body"
        ]["items"][0]["spec"]["syncPolicy"]["automated"]["selfHeal"] = False
        invalid_settings.append(("selfHeal is not true", self_heal))

        sync_options = passing_answers()
        sync_options["requests"]["GET /apis/argoproj.io/v1alpha1/applications"][
            "body"
        ]["items"][0]["spec"]["syncPolicy"]["syncOptions"] = []
        invalid_settings.append(("syncOptions is missing Prune=confirm", sync_options))

        for expected, answers in invalid_settings:
            with self.subTest(expected=expected):
                code, output, _ = self.run_command(
                    ["--gate", "root-handoff"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn(expected, output)

    def test_certificates_internal_passes(self) -> None:
        code, output, _ = self.run_command(
            ["--gate", "certificates-internal"],
            answers=load_json(CERTIFICATES_FIXTURE),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS certificates-internal", output)

    def test_certificates_internal_fails_when_certificate_not_ready(self) -> None:
        answers = load_json(CERTIFICATES_FIXTURE)
        certificate = answers["requests"][
            "GET /apis/cert-manager.io/v1/namespaces/external-secrets/certificates/bitwarden-tls-certs"
        ]["body"]
        certificate["status"]["conditions"][0]["status"] = "False"
        code, output, _ = self.run_command(
            ["--gate", "certificates-internal"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL certificates-internal", output)
        self.assertIn("bitwarden-tls-certs is not Ready", output)

    def test_certificates_internal_fails_when_cert_manager_unavailable(self) -> None:
        answers = load_json(CERTIFICATES_FIXTURE)
        deployment = answers["requests"][
            "GET /apis/apps/v1/namespaces/cert-manager/deployments/cert-manager"
        ]["body"]
        deployment["status"]["readyReplicas"] = 0
        deployment["status"]["availableReplicas"] = 0
        deployment["status"]["conditions"] = []
        code, output, _ = self.run_command(
            ["--gate", "certificates-internal"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL certificates-internal", output)
        self.assertIn("deployment/cert-manager/cert-manager is not available", output)

        missing = load_json(CERTIFICATES_FIXTURE)
        missing["requests"][
            "GET /apis/apps/v1/namespaces/cert-manager/deployments/cert-manager-webhook"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "certificates-internal"], answers=missing
        )
        self.assertEqual(code, 1)
        self.assertIn("deployment/cert-manager/cert-manager-webhook missing", output)

    def test_certificates_internal_error_answer_exits_two(self) -> None:
        answers = load_json(CERTIFICATES_FIXTURE)
        answers["requests"].pop(
            "GET /apis/apps/v1/namespaces/cert-manager/deployments/cert-manager"
        )
        code, output, _ = self.run_command(
            ["--gate", "certificates-internal"], answers=answers
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR certificates-internal", output)

    def test_metrics_passes(self) -> None:
        code, output, _ = self.run_command(
            ["--gate", "metrics"], answers=load_json(METRICS_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS metrics", output)

    def test_metrics_fails_when_apiservice_missing(self) -> None:
        answers = load_json(METRICS_FIXTURE)
        answers["requests"][METRICS_APISERVICE_PATH] = {"status": 404, "body": {}}
        answers["requests"].pop(METRICS_NODES_PATH)
        answers["requests"].pop("GET /api/v1/nodes")
        code, output, _ = self.run_command(["--gate", "metrics"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL metrics", output)
        self.assertIn("APIService v1beta1.metrics.k8s.io not found", output)

    def test_metrics_fails_when_apiservice_not_available(self) -> None:
        answers = load_json(METRICS_FIXTURE)
        apiservice = answers["requests"][METRICS_APISERVICE_PATH]["body"]
        apiservice["status"]["conditions"][0]["status"] = "False"
        answers["requests"].pop(METRICS_NODES_PATH)
        answers["requests"].pop("GET /api/v1/nodes")
        code, output, _ = self.run_command(["--gate", "metrics"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL metrics", output)
        self.assertIn("APIService v1beta1.metrics.k8s.io is not Available", output)

    def test_metrics_fails_when_apiservice_points_to_another_service(self) -> None:
        answers = load_json(METRICS_FIXTURE)
        apiservice = answers["requests"][METRICS_APISERVICE_PATH]["body"]
        apiservice["spec"]["service"]["namespace"] = "kube-system"
        answers["requests"].pop(METRICS_NODES_PATH)
        answers["requests"].pop("GET /api/v1/nodes")
        code, output, _ = self.run_command(["--gate", "metrics"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL metrics", output)
        self.assertIn("service/kube-system/metrics-server", output)

    def test_metrics_fails_when_a_node_has_no_figures(self) -> None:
        for scenario, node in (
            ("cpu-missing", "node01"),
            ("memory-empty", "node02"),
            ("metrics-item-missing", "node03"),
        ):
            with self.subTest(scenario=scenario):
                answers = load_json(METRICS_FIXTURE)
                items = answers["requests"][METRICS_NODES_PATH]["body"]["items"]
                if scenario == "cpu-missing":
                    items[0]["usage"].pop("cpu")
                elif scenario == "memory-empty":
                    items[1]["usage"]["memory"] = ""
                else:
                    items.pop(2)
                code, output, _ = self.run_command(
                    ["--gate", "metrics"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL metrics", output)
                self.assertIn(node, output)

    def test_metrics_fails_when_lists_are_missing_or_empty(self) -> None:
        cases = (
            ("GET /api/v1/nodes", 404, "Nodes not found"),
            (METRICS_NODES_PATH, 404, "Node metrics not found"),
        )
        for path, status, expected in cases:
            with self.subTest(path=path):
                answers = load_json(METRICS_FIXTURE)
                answers["requests"][path] = {"status": status, "body": {}}
                code, output, _ = self.run_command(
                    ["--gate", "metrics"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL metrics", output)
                self.assertIn(expected, output)
        answers = load_json(METRICS_FIXTURE)
        answers["requests"]["GET /api/v1/nodes"]["body"]["items"] = []
        code, output, _ = self.run_command(["--gate", "metrics"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL metrics", output)
        self.assertIn("no Nodes listed", output)

    def test_metrics_api_refusal_exits_two(self) -> None:
        for path, status in (
            (METRICS_APISERVICE_PATH, 403),
            (METRICS_NODES_PATH, 403),
            (METRICS_NODES_PATH, 500),
        ):
            with self.subTest(path=path, status=status):
                answers = load_json(METRICS_FIXTURE)
                answers["requests"][path] = {"status": status, "body": {}}
                code, output, _ = self.run_command(
                    ["--gate", "metrics"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR metrics", output)

    def test_store_platform_passes(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        code, output, _ = self.run_command(
            ["--gate", "store-platform"],
            answers=load_json(STORE_PLATFORM_FIXTURE),
            now=now,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS store-platform", output)

    def test_store_platform_fails_when_sdk_server_missing(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_PLATFORM_FIXTURE)
        answers["requests"][
            "GET /apis/apps/v1/namespaces/external-secrets/deployments/bitwarden-sdk-server"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "store-platform"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-platform", output)
        self.assertIn(
            "deployment/external-secrets/bitwarden-sdk-server missing", output
        )

    def test_store_platform_fails_when_sdk_server_scaled_to_zero(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_PLATFORM_FIXTURE)
        deployment = answers["requests"][
            "GET /apis/apps/v1/namespaces/external-secrets/deployments/bitwarden-sdk-server"
        ]["body"]
        deployment["spec"]["replicas"] = 0
        deployment["status"]["readyReplicas"] = 0
        deployment["status"]["availableReplicas"] = 0
        code, output, _ = self.run_command(
            ["--gate", "store-platform"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-platform", output)
        self.assertIn(
            "deployment/external-secrets/bitwarden-sdk-server is not available",
            output,
        )

    def test_store_platform_fails_when_sdk_server_not_available(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        for scenario in (
            "condition-false",
            "no-ready-replicas",
            "available-replicas-short",
        ):
            with self.subTest(scenario=scenario):
                answers = load_json(STORE_PLATFORM_FIXTURE)
                deployment = answers["requests"][
                    "GET /apis/apps/v1/namespaces/external-secrets/deployments/bitwarden-sdk-server"
                ]["body"]
                if scenario == "condition-false":
                    deployment["status"]["conditions"][0]["status"] = "False"
                elif scenario == "available-replicas-short":
                    deployment["status"]["availableReplicas"] = 0
                else:
                    deployment["status"]["readyReplicas"] = 0
                    deployment["status"]["availableReplicas"] = 0
                code, output, _ = self.run_command(
                    ["--gate", "store-platform"], answers=answers, now=now
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL store-platform", output)
                self.assertIn(
                    "deployment/external-secrets/bitwarden-sdk-server is not available",
                    output,
                )

    def test_store_platform_fails_when_store_not_ready(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_PLATFORM_FIXTURE)
        store = answers["requests"][
            "GET /apis/external-secrets.io/v1/clustersecretstores/bitwarden-platform"
        ]["body"]
        store["status"]["conditions"][0]["status"] = "False"
        code, output, _ = self.run_command(
            ["--gate", "store-platform"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-platform", output)
        self.assertIn("bitwarden-platform is not Ready", output)

    def test_store_platform_fails_when_canary_not_ready(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_PLATFORM_FIXTURE)
        canary = answers["requests"][
            "GET /apis/external-secrets.io/v1/namespaces/external-secrets/externalsecrets/platform-canary"
        ]["body"]
        canary["status"]["conditions"][0]["status"] = "False"
        code, output, _ = self.run_command(
            ["--gate", "store-platform"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-platform", output)
        self.assertIn("platform-canary is not Ready", output)

    def test_store_platform_fails_when_canary_is_stale(self) -> None:
        now = datetime(2026, 12, 25, 15, 30, tzinfo=timezone.utc)
        code, output, _ = self.run_command(
            ["--gate", "store-platform"],
            answers=load_json(STORE_PLATFORM_FIXTURE),
            now=now,
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-platform", output)
        self.assertIn("last synced more than 2 hours ago", output)

    def test_store_platform_fails_when_objects_missing(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_PLATFORM_FIXTURE)
        answers["requests"][
            "GET /apis/external-secrets.io/v1/namespaces/external-secrets/externalsecrets/platform-canary"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "store-platform"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-platform", output)
        self.assertIn("platform-canary missing", output)

    def test_store_platform_error_answer_exits_two(self) -> None:
        answers = load_json(STORE_PLATFORM_FIXTURE)
        answers["requests"].pop(
            "GET /apis/external-secrets.io/v1/clustersecretstores/bitwarden-platform"
        )
        code, output, _ = self.run_command(
            ["--gate", "store-platform"], answers=answers
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR store-platform", output)

    def test_store_mouseion_passes(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        code, output, _ = self.run_command(
            ["--gate", "store-mouseion"],
            answers=load_json(STORE_MOUSEION_FIXTURE),
            now=now,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS store-mouseion", output)

    def test_store_mouseion_fails_when_sdk_server_missing(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_MOUSEION_FIXTURE)
        answers["requests"][
            "GET /apis/apps/v1/namespaces/external-secrets/deployments/bitwarden-sdk-server"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "store-mouseion"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-mouseion", output)
        self.assertIn(
            "deployment/external-secrets/bitwarden-sdk-server missing", output
        )

    def test_store_mouseion_fails_when_sdk_server_scaled_to_zero(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_MOUSEION_FIXTURE)
        deployment = answers["requests"][
            "GET /apis/apps/v1/namespaces/external-secrets/deployments/bitwarden-sdk-server"
        ]["body"]
        deployment["spec"]["replicas"] = 0
        deployment["status"]["readyReplicas"] = 0
        deployment["status"]["availableReplicas"] = 0
        code, output, _ = self.run_command(
            ["--gate", "store-mouseion"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-mouseion", output)
        self.assertIn(
            "deployment/external-secrets/bitwarden-sdk-server is not available",
            output,
        )

    def test_store_mouseion_fails_when_sdk_server_not_available(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        for scenario in (
            "condition-false",
            "no-ready-replicas",
            "available-replicas-short",
        ):
            with self.subTest(scenario=scenario):
                answers = load_json(STORE_MOUSEION_FIXTURE)
                deployment = answers["requests"][
                    "GET /apis/apps/v1/namespaces/external-secrets/deployments/bitwarden-sdk-server"
                ]["body"]
                if scenario == "condition-false":
                    deployment["status"]["conditions"][0]["status"] = "False"
                elif scenario == "available-replicas-short":
                    deployment["status"]["availableReplicas"] = 0
                else:
                    deployment["status"]["readyReplicas"] = 0
                    deployment["status"]["availableReplicas"] = 0
                code, output, _ = self.run_command(
                    ["--gate", "store-mouseion"], answers=answers, now=now
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL store-mouseion", output)
                self.assertIn(
                    "deployment/external-secrets/bitwarden-sdk-server is not available",
                    output,
                )

    def test_store_mouseion_fails_when_store_not_ready(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_MOUSEION_FIXTURE)
        store = answers["requests"][
            "GET /apis/external-secrets.io/v1/clustersecretstores/bitwarden-mouseion"
        ]["body"]
        store["status"]["conditions"][0]["status"] = "False"
        code, output, _ = self.run_command(
            ["--gate", "store-mouseion"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-mouseion", output)
        self.assertIn("bitwarden-mouseion is not Ready", output)

    def test_store_mouseion_fails_when_canary_not_ready(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        answers = load_json(STORE_MOUSEION_FIXTURE)
        canary = answers["requests"][
            "GET /apis/external-secrets.io/v1/namespaces/external-secrets/externalsecrets/mouseion-canary"
        ]["body"]
        canary["status"]["conditions"][0]["status"] = "False"
        code, output, _ = self.run_command(
            ["--gate", "store-mouseion"], answers=answers, now=now
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-mouseion", output)
        self.assertIn("mouseion-canary is not Ready", output)

    def test_store_mouseion_fails_when_canary_is_stale(self) -> None:
        now = datetime(2026, 12, 25, 15, 30, tzinfo=timezone.utc)
        code, output, _ = self.run_command(
            ["--gate", "store-mouseion"],
            answers=load_json(STORE_MOUSEION_FIXTURE),
            now=now,
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL store-mouseion", output)
        self.assertIn("last synced more than 2 hours ago", output)

    def test_store_mouseion_fails_when_objects_missing(self) -> None:
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        for path, expected in (
            (
                "GET /apis/external-secrets.io/v1/namespaces/external-secrets/externalsecrets/mouseion-canary",
                "mouseion-canary missing",
            ),
            (
                "GET /apis/external-secrets.io/v1/clustersecretstores/bitwarden-mouseion",
                "ClusterSecretStore bitwarden-mouseion missing",
            ),
        ):
            with self.subTest(path=path):
                answers = load_json(STORE_MOUSEION_FIXTURE)
                answers["requests"][path] = {"status": 404, "body": {}}
                code, output, _ = self.run_command(
                    ["--gate", "store-mouseion"], answers=answers, now=now
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL store-mouseion", output)
                self.assertIn(expected, output)

    def test_store_mouseion_error_answer_exits_two(self) -> None:
        answers = load_json(STORE_MOUSEION_FIXTURE)
        answers["requests"].pop(
            "GET /apis/external-secrets.io/v1/clustersecretstores/bitwarden-mouseion"
        )
        code, output, _ = self.run_command(
            ["--gate", "store-mouseion"], answers=answers
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR store-mouseion", output)

    def test_tailscale_operator_passes(self) -> None:
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        report_dir = self.tmp / "tailscale-report"
        code, output, stderr = self.run_command(
            ["--gate", "tailscale-operator"],
            answers=answers,
            report=report_dir,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS tailscale-operator", output)
        self.assertIn("only tag:k8s-operator", output)
        self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, output)
        self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, output)
        self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, stderr)
        self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, stderr)
        report_text = next(report_dir.glob("*-gates.md")).read_text(encoding="utf-8")
        self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, report_text)
        self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, report_text)

    def test_tailscale_operator_fails_when_deployment_missing(self) -> None:
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        answers["requests"][
            "GET /apis/apps/v1/namespaces/tailscale/deployments/operator"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "tailscale-operator"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL tailscale-operator", output)
        self.assertIn("deployment/tailscale/operator missing", output)

    def test_tailscale_operator_fails_when_deployment_not_available(self) -> None:
        for scenario in ("condition-false", "no-ready-replicas"):
            with self.subTest(scenario=scenario):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                deployment = answers["requests"][
                    "GET /apis/apps/v1/namespaces/tailscale/deployments/operator"
                ]["body"]
                if scenario == "condition-false":
                    deployment["status"]["conditions"][0]["status"] = "False"
                else:
                    deployment["status"]["readyReplicas"] = 0
                    deployment["status"]["availableReplicas"] = 0
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL tailscale-operator", output)
                self.assertIn(
                    "deployment/tailscale/operator is not available", output
                )

    def test_tailscale_operator_kubernetes_error_exits_two(self) -> None:
        for path in (
            "GET /apis/apps/v1/namespaces/tailscale/deployments/operator",
            "GET /api/v1/namespaces/tailscale/secrets/operator-oauth",
        ):
            with self.subTest(path=path):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                answers["requests"][path]["status"] = 500
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 2)
                self.assertIn("ERROR tailscale-operator", output)
                self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, output)
        with self.subTest(unreachable=True):
            answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
            answers["unreachable"] = True
            code, output, _ = self.run_command(
                ["--gate", "tailscale-operator"], answers=answers
            )
            self.assertEqual(code, 2)
            self.assertIn("ERROR tailscale-operator", output)
            self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, output)

    def test_tailscale_operator_fails_when_oauth_secret_missing(self) -> None:
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        answers["requests"][
            "GET /api/v1/namespaces/tailscale/secrets/operator-oauth"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "tailscale-operator"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL tailscale-operator", output)
        self.assertIn("Secret tailscale/operator-oauth missing", output)

    def test_tailscale_operator_fails_when_oauth_secret_fields_missing(self) -> None:
        for key in ("client_id", "client_secret"):
            with self.subTest(key=key):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                del answers["requests"][
                    "GET /api/v1/namespaces/tailscale/secrets/operator-oauth"
                ]["body"]["data"][key]
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL tailscale-operator", output)
                self.assertIn(
                    f"Secret tailscale/operator-oauth is missing {key}", output
                )

    def test_tailscale_operator_malformed_oauth_secret_exits_two(self) -> None:
        for scenario in ("data-not-object", "invalid-base64"):
            with self.subTest(scenario=scenario):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                secret = answers["requests"][
                    "GET /api/v1/namespaces/tailscale/secrets/operator-oauth"
                ]["body"]
                if scenario == "data-not-object":
                    secret["data"] = "bad"
                else:
                    secret["data"]["client_id"] = "not base64!"
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 2)
                self.assertIn("ERROR tailscale-operator", output)
                self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, output)

    def test_tailscale_operator_fails_when_device_missing(self) -> None:
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        devices = answers["probe"]["tailnet_devices"]["devices"]
        devices[:] = [
            device
            for device in devices
            if device["hostname"] != "tailscale-operator"
        ]
        code, output, _ = self.run_command(
            ["--gate", "tailscale-operator"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL tailscale-operator", output)
        self.assertIn("tailnet device tailscale-operator missing", output)

    def test_tailscale_operator_fails_when_device_is_duplicated(self) -> None:
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        devices = answers["probe"]["tailnet_devices"]["devices"]
        devices.append(copy.deepcopy(devices[0]))
        code, output, _ = self.run_command(
            ["--gate", "tailscale-operator"], answers=answers
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL tailscale-operator", output)
        self.assertIn(
            "tailnet has multiple devices named tailscale-operator", output
        )

    @staticmethod
    def operator_answers(*connected: object) -> dict:
        """Answers with one operator device per value of connectedToControl.

        None leaves the field out.
        """
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        devices = answers["probe"]["tailnet_devices"]["devices"]
        operator = devices.pop(0)
        for index, value in enumerate(connected):
            device = copy.deepcopy(operator)
            if index:
                device["name"] = f"tailscale-operator-{index}.example.ts.net"
            if value is not None:
                device["connectedToControl"] = value
            devices.append(device)
        return answers

    def test_tailscale_operator_ignores_offline_duplicate(self) -> None:
        for connected in ((False, True), (True, False), (False, False, True)):
            with self.subTest(connected=connected):
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"],
                    answers=self.operator_answers(*connected),
                )
                self.assertEqual(code, 0, output)
                self.assertIn("PASS tailscale-operator", output)

    def test_tailscale_operator_fails_without_exactly_one_connected(self) -> None:
        multiple = "tailnet has multiple devices named tailscale-operator"
        none_connected = f"{multiple}, none of them connected"
        for connected, expected in (
            ((True, True), multiple),
            ((False, True, True), multiple),
            ((False, False), none_connected),
            # A missing or malformed field counts as connected.
            ((None, None), multiple),
            ((None, True), multiple),
            (("false", True), multiple),
            ((0, True), multiple),
        ):
            with self.subTest(connected=connected):
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"],
                    answers=self.operator_answers(*connected),
                )
                self.assertEqual(code, 1, output)
                self.assertIn(f"FAIL tailscale-operator: {expected}\n", output)

    def test_tailscale_operator_duplicates_on_both_platforms(self) -> None:
        unreadable = self.operator_answers(False, True)
        unreadable["probe"]["tailnet_devices"]["devices"][-2]["tags"] = "bad"
        for platform in ("k3s", "talos"):
            for answers, expected_code, result in (
                (self.operator_answers(False, True), 0, "PASS"),
                (self.operator_answers(True, True), 1, "FAIL"),
                (unreadable, 2, "ERROR"),
            ):
                with self.subTest(platform=platform, result=result):
                    code, output, _ = self.run_command(
                        ["--platform", platform, "--gate", "tailscale-operator"],
                        answers=answers,
                    )
                    self.assertEqual(code, expected_code, output)
                    self.assertIn(f"{result} tailscale-operator", output)

    def test_tailscale_operator_checks_offline_duplicate(self) -> None:
        for field, value, expected in (
            ("tags", ["tag:other"], "operator device is missing tag:k8s-operator"),
            (
                "tags",
                ["tag:k8s-operator", "tag:other"],
                "operator device has unexpected tags: tag:other",
            ),
            ("authorized", False, "operator device is not authorized"),
            (
                "advertisedRoutes",
                ["192.168.0.240/32"],
                "operator device advertises routes: 192.168.0.240/32",
            ),
            (
                "enabledRoutes",
                ["192.168.0.240/32"],
                "operator device has enabled routes: 192.168.0.240/32",
            ),
        ):
            with self.subTest(field=field, value=value):
                answers = self.operator_answers(True, False)
                offline = answers["probe"]["tailnet_devices"]["devices"][-1]
                self.assertIs(offline["connectedToControl"], False)
                offline[field] = value
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL tailscale-operator", output)
                self.assertIn(expected, output)

    def test_tailscale_operator_accepts_single_device_in_any_state(self) -> None:
        for connected in (None, True, False):
            with self.subTest(connected=connected):
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"],
                    answers=self.operator_answers(connected),
                )
                self.assertEqual(code, 0, output)
                self.assertIn("PASS tailscale-operator", output)

    def test_tailscale_operator_fails_with_wrong_or_additional_tags(self) -> None:
        cases = (
            (["tag:k8s-operator", "tag:alexandria-platform"], "unexpected tags: tag:alexandria-platform"),
            (["tag:other"], "missing tag:k8s-operator"),
            ([], "missing tag:k8s-operator"),
        )
        for tags, expected in cases:
            with self.subTest(tags=tags):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                device = answers["probe"]["tailnet_devices"]["devices"][0]
                device["tags"] = tags
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL tailscale-operator", output)
                self.assertIn(expected, output)

    def test_tailscale_operator_fails_when_device_not_authorized(self) -> None:
        for authorized in (False, None):
            with self.subTest(authorized=authorized):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                device = answers["probe"]["tailnet_devices"]["devices"][0]
                if authorized is None:
                    device.pop("authorized")
                else:
                    device["authorized"] = authorized
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL tailscale-operator", output)
                self.assertIn("operator device is not authorized", output)

    def test_tailscale_operator_fails_when_operator_advertises_routes(self) -> None:
        cases = (
            ("advertisedRoutes", "192.168.0.240/32", "operator device advertises routes"),
            ("enabledRoutes", "192.168.1.0/24", "operator device has enabled routes"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                device = answers["probe"]["tailnet_devices"]["devices"][0]
                device[field].append(value)
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL tailscale-operator", output)
                self.assertIn(expected, output)
                self.assertIn(value, output)

    def test_tailscale_operator_fails_on_cluster_device_routes(self) -> None:
        cases = (
            ("advertisedRoutes", "192.168.1.0/24", "advertises routes"),
            ("enabledRoutes", "192.168.1.0/24", "has enabled routes"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                answers["probe"]["tailnet_devices"]["devices"].append(
                    {
                        "name": "alexandria-proxy.example.ts.net",
                        "hostname": "alexandria-proxy",
                        "tags": ["tag:alexandria-platform"],
                        "authorized": True,
                        "advertisedRoutes": [value] if field == "advertisedRoutes" else [],
                        "enabledRoutes": [value] if field == "enabledRoutes" else [],
                    }
                )
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 1)
                self.assertIn("FAIL tailscale-operator", output)
                self.assertIn(
                    f"cluster device alexandria-proxy {expected}", output
                )
                self.assertIn(value, output)

    def test_tailscale_operator_allows_gateway_route_on_proxy_device(self) -> None:
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        answers["probe"]["tailnet_devices"]["devices"].append(
            {
                "name": "gateway-route-0.example.ts.net",
                "hostname": "gateway-route-0",
                "tags": ["tag:alexandria-platform"],
                "authorized": True,
                "advertisedRoutes": ["192.168.0.240/32"],
                "enabledRoutes": ["192.168.0.240/32"],
            }
        )
        code, output, _ = self.run_command(
            ["--gate", "tailscale-operator"], answers=answers
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS tailscale-operator", output)

    def test_tailscale_operator_ignores_routes_on_non_cluster_devices(self) -> None:
        answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
        device = answers["probe"]["tailnet_devices"]["devices"][1]
        device["advertisedRoutes"] = ["192.168.0.240/32"]
        device["enabledRoutes"] = ["192.168.0.240/32"]
        code, output, _ = self.run_command(
            ["--gate", "tailscale-operator"], answers=answers
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS tailscale-operator", output)

    def test_tailscale_operator_probe_error_exits_two(self) -> None:
        for probe in (
            {"unreachable": True},
            {},
            {"tailnet_devices": "bad"},
            {"tailnet_devices": {"devices": "bad"}},
            {"error": "oauth"},
            {"error": "devices"},
            {"tailnet_status": "bad"},
        ):
            with self.subTest(probe=probe):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                answers["probe"] = probe
                code, output, _ = self.run_command(
                    ["--gate", "tailscale-operator"], answers=answers
                )
                self.assertEqual(code, 2)
                self.assertIn("ERROR tailscale-operator", output)
                self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, output)
                self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, output)

    def test_tailscale_operator_oauth_and_api_errors_do_not_leak_secrets(self) -> None:
        for error in ("oauth", "devices"):
            with self.subTest(error=error):
                answers = load_json(TAILSCALE_OPERATOR_FIXTURE)
                answers["probe"] = {"error": error}
                report_dir = self.tmp / f"error-report-{error}"
                code, output, stderr = self.run_command(
                    ["--gate", "tailscale-operator"],
                    answers=answers,
                    report=report_dir,
                )
                self.assertEqual(code, 2)
                self.assertIn("ERROR tailscale-operator", output)
                report_text = next(report_dir.glob("*-gates.md")).read_text(
                    encoding="utf-8"
                )
                for text in (output, stderr, report_text):
                    self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, text)
                    self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, text)

    def test_tailscale_operator_client_exchanges_oauth_and_lists_devices(self) -> None:
        requests = []

        class Response:
            def __init__(self, body):
                self.status = 200
                self._body = json.dumps(body).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._body

        def opener(request, timeout):
            self.assertEqual(timeout, 30)
            requests.append(request)
            if request.full_url == self.verify.TailnetClient.TOKEN_URL:
                return Response({"access_token": "short-lived-token"})
            self.assertEqual(
                request.full_url, self.verify.TailnetClient.DEVICES_URL
            )
            return Response({"devices": [{"hostname": "tailscale-operator"}]})

        client = self.verify.TailnetClient(opener=opener)
        devices = client.list_devices(
            TAILSCALE_FIXTURE_CLIENT_ID, TAILSCALE_FIXTURE_SECRET_VALUE
        )
        self.assertEqual(devices, [{"hostname": "tailscale-operator"}])
        self.assertEqual(len(requests), 2)
        token_request, devices_request = requests
        self.assertEqual(token_request.get_method(), "POST")
        self.assertEqual(
            token_request.full_url, self.verify.TailnetClient.TOKEN_URL
        )
        token_body = token_request.data.decode("utf-8")
        self.assertIn("grant_type=client_credentials", token_body)
        self.assertEqual(devices_request.get_method(), "GET")
        self.assertEqual(
            devices_request.full_url,
            self.verify.TailnetClient.DEVICES_URL,
        )
        self.assertEqual(
            devices_request.get_header("Authorization"),
            "Bearer short-lived-token",
        )
        self.assertEqual(devices_request.get_header("Accept"), "application/json")

    def test_tailscale_operator_client_errors_are_sanitized(self) -> None:
        cases = (
            (
                "oauth-401",
                lambda request: urllib.error.HTTPError(
                    request.full_url,
                    401,
                    "Unauthorized",
                    {},
                    io.BytesIO(b'{"error":"invalid_client"}'),
                ),
                "Tailscale OAuth token exchange failed with HTTP 401",
            ),
            (
                "devices-500",
                lambda request: urllib.error.HTTPError(
                    request.full_url,
                    500,
                    "Server Error",
                    {},
                    io.BytesIO(b"upstream detail"),
                )
                if request.full_url == self.verify.TailnetClient.DEVICES_URL
                else _successful_token_response(),
                "Tailscale devices query failed with HTTP 500",
            ),
            (
                "invalid-json",
                lambda request: _raw_response(
                    b'{"access_token": "token-without-closing-brace'
                ),
                "Tailscale OAuth token exchange returned invalid JSON",
            ),
            (
                "malformed-devices",
                lambda request: _raw_response(
                    b'{"access_token": "short-lived-token"}'
                )
                if request.full_url == self.verify.TailnetClient.TOKEN_URL
                else _raw_response(b'{"devices": "bad"}'),
                "Tailscale devices query returned a malformed device list",
            ),
            (
                "missing-token",
                lambda request: _raw_response(b'{"token_type": "bearer"}'),
                "Tailscale OAuth token exchange returned no access token",
            ),
        )

        class RawResponse:
            def __init__(self, body):
                self.status = 200
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._body

        def _raw_response(body):
            return RawResponse(body)

        def _successful_token_response():
            return RawResponse(b'{"access_token": "short-lived-token"}')

        for name, behavior, expected in cases:
            with self.subTest(name=name):
                def opener(request, timeout):
                    del timeout
                    result = behavior(request)
                    if isinstance(result, Exception):
                        raise result
                    return result

                client = self.verify.TailnetClient(opener=opener)
                with self.assertRaises(
                    self.verify.ClusterUnreachable
                ) as raised:
                    client.list_devices(
                        TAILSCALE_FIXTURE_CLIENT_ID,
                        TAILSCALE_FIXTURE_SECRET_VALUE,
                    )
                message = str(raised.exception)
                self.assertIn(expected, message)
                self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, message)
                self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, message)
                self.assertNotIn("short-lived-token", message)
                self.assertNotIn("invalid_client", message)
                self.assertNotIn("upstream detail", message)

    def test_wildcard_certificate_passes(self) -> None:
        now = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
        code, output, _ = self.run_command(
            ["--gate", "wildcard-certificate"],
            answers=load_json(WILDCARD_CERTIFICATE_FIXTURE),
            now=now,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS wildcard-certificate", output)
        self.assertIn("wildcard-apps", output)
        self.assertIn("letsencrypt-production", output)

    def test_wildcard_certificate_passes_at_21_day_boundary(self) -> None:
        now = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
        answers = load_json(WILDCARD_CERTIFICATE_FIXTURE)
        answers["requests"][WILDCARD_CERTIFICATE_PATH]["body"]["status"][
            "notAfter"
        ] = (now + timedelta(days=21)).isoformat().replace("+00:00", "Z")
        code, output, _ = self.run_command(
            ["--gate", "wildcard-certificate"],
            answers=answers,
            now=now,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS wildcard-certificate", output)

    def test_wildcard_certificate_fails_for_failing_answers(self) -> None:
        now = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)

        def mutate(mutator):
            answers = copy.deepcopy(load_json(WILDCARD_CERTIFICATE_FIXTURE))
            mutator(answers)
            return answers

        def certificate(answers):
            return answers["requests"][WILDCARD_CERTIFICATE_PATH]["body"]

        def issuer(answers):
            return answers["requests"][WILDCARD_ISSUER_PATH]["body"]

        def missing(answers):
            answers["requests"][WILDCARD_CERTIFICATE_PATH] = {
                "status": 404,
                "body": {},
            }

        def not_ready(answers):
            certificate(answers)["status"]["conditions"][0]["status"] = "False"

        def missing_wildcard(answers):
            certificate(answers)["spec"]["dnsNames"] = ["apps.justinhayes.me"]

        def short_validity(answers):
            certificate(answers)["status"]["notAfter"] = "2027-01-15T00:00:00Z"

        def malformed_not_after(answers):
            certificate(answers)["status"]["notAfter"] = "not-a-date"

        def staging_issuer_ref(answers):
            certificate(answers)["spec"]["issuerRef"]["name"] = "letsencrypt-staging"

        def cluster_issuer_ref(answers):
            certificate(answers)["spec"]["issuerRef"]["kind"] = "ClusterIssuer"

        def staging_issuer_server(answers):
            issuer(answers)["spec"]["acme"][
                "server"
            ] = "https://acme-staging-v02.api.letsencrypt.org/directory"

        def missing_issuer(answers):
            answers["requests"][WILDCARD_ISSUER_PATH] = {"status": 404, "body": {}}

        cases = (
            (
                "missing",
                missing,
                "Certificate platform-gateway/wildcard-apps missing",
            ),
            (
                "not-ready",
                not_ready,
                "Certificate platform-gateway/wildcard-apps is not Ready",
            ),
            (
                "missing-wildcard",
                missing_wildcard,
                "does not cover *.apps.justinhayes.me",
            ),
            (
                "short-validity",
                short_validity,
                "less than 21 days remaining",
            ),
            (
                "malformed-not-after",
                malformed_not_after,
                "no valid notAfter",
            ),
            (
                "staging-issuer-ref",
                staging_issuer_ref,
                "does not reference production Issuer letsencrypt-production",
            ),
            (
                "cluster-issuer-ref",
                cluster_issuer_ref,
                "does not reference production Issuer letsencrypt-production",
            ),
            (
                "staging-issuer-server",
                staging_issuer_server,
                "does not use the Let's Encrypt production ACME server",
            ),
            (
                "missing-issuer",
                missing_issuer,
                "Issuer platform-gateway/letsencrypt-production missing",
            ),
        )
        for name, mutator, expected in cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--gate", "wildcard-certificate"],
                    answers=mutate(mutator),
                    now=now,
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL wildcard-certificate", output)
                self.assertIn(expected, output)

    def test_wildcard_certificate_api_error_exits_two(self) -> None:
        for path in (WILDCARD_CERTIFICATE_PATH, WILDCARD_ISSUER_PATH):
            with self.subTest(path=path):
                answers = load_json(WILDCARD_CERTIFICATE_FIXTURE)
                answers["requests"][path]["status"] = 500
                code, output, _ = self.run_command(
                    ["--gate", "wildcard-certificate"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR wildcard-certificate", output)
        with self.subTest(missing_answer=True):
            answers = load_json(WILDCARD_CERTIFICATE_FIXTURE)
            answers["requests"].pop(WILDCARD_CERTIFICATE_PATH)
            code, output, _ = self.run_command(
                ["--gate", "wildcard-certificate"], answers=answers
            )
            self.assertEqual(code, 2, output)
            self.assertIn("ERROR wildcard-certificate", output)

    def test_gateway_passes(self) -> None:
        code, output, _ = self.run_command(
            ["--gate", "gateway"],
            answers=load_json(GATEWAY_FIXTURE),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS gateway", output)
        self.assertIn("Gateway platform-gateway/shared", output)
        self.assertIn("192.168.0.240", output)

    def test_gateway_passes_with_gateway_level_resolvedrefs_true(self) -> None:
        answers = load_json(GATEWAY_FIXTURE)
        answers["requests"][GATEWAY_PATH]["body"]["status"]["conditions"].append(
            {
                "type": "ResolvedRefs",
                "status": "True",
                "observedGeneration": 1,
            }
        )
        code, output, _ = self.run_command(
            ["--gate", "gateway"], answers=answers
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS gateway", output)

    def test_gateway_missing_is_failure(self) -> None:
        answers = load_json(GATEWAY_FIXTURE)
        answers["requests"][GATEWAY_PATH] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "gateway"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL gateway", output)
        self.assertIn("Gateway platform-gateway/shared missing", output)

    def test_gateway_fails_for_failing_gateway_conditions(self) -> None:
        for condition in ("Accepted", "Programmed"):
            for scenario in ("false", "missing"):
                with self.subTest(condition=condition, scenario=scenario):
                    answers = load_json(GATEWAY_FIXTURE)
                    body = answers["requests"][GATEWAY_PATH]["body"]
                    conditions = body["status"]["conditions"]
                    if scenario == "false":
                        next(
                            item
                            for item in conditions
                            if item["type"] == condition
                        )["status"] = "False"
                        expected = (
                            f"Gateway platform-gateway/shared {condition} "
                            "condition is False"
                        )
                    else:
                        body["status"]["conditions"] = [
                            item
                            for item in conditions
                            if item["type"] != condition
                        ]
                        expected = (
                            "Gateway platform-gateway/shared is missing "
                            f"{condition} condition"
                        )
                    code, output, _ = self.run_command(
                        ["--gate", "gateway"], answers=answers
                    )
                    self.assertEqual(code, 1, output)
                    self.assertIn("FAIL gateway", output)
                    self.assertIn(expected, output)

    def test_gateway_optional_gateway_resolvedrefs_false_fails(self) -> None:
        answers = load_json(GATEWAY_FIXTURE)
        answers["requests"][GATEWAY_PATH]["body"]["status"]["conditions"].append(
            {"type": "ResolvedRefs", "status": "False"}
        )
        code, output, _ = self.run_command(
            ["--gate", "gateway"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL gateway", output)
        self.assertIn(
            "Gateway platform-gateway/shared ResolvedRefs condition is False",
            output,
        )

    def test_gateway_fails_for_failing_listener_conditions(self) -> None:
        for scenario in ("false", "missing"):
            with self.subTest(scenario=scenario):
                answers = load_json(GATEWAY_FIXTURE)
                listener = answers["requests"][GATEWAY_PATH]["body"]["status"][
                    "listeners"
                ][0]
                conditions = listener["conditions"]
                if scenario == "false":
                    next(
                        item
                        for item in conditions
                        if item["type"] == "ResolvedRefs"
                    )["status"] = "False"
                    expected = (
                        "Gateway platform-gateway/shared listener https "
                        "ResolvedRefs condition is False"
                    )
                else:
                    listener["conditions"] = [
                        item
                        for item in conditions
                        if item["type"] != "ResolvedRefs"
                    ]
                    expected = (
                        "Gateway platform-gateway/shared listener https is "
                        "missing ResolvedRefs condition"
                    )
                code, output, _ = self.run_command(
                    ["--gate", "gateway"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL gateway", output)
                self.assertIn(expected, output)

    def test_gateway_fails_when_any_listener_lacks_resolvedrefs(self) -> None:
        answers = load_json(GATEWAY_FIXTURE)
        listeners = answers["requests"][GATEWAY_PATH]["body"]["status"][
            "listeners"
        ]
        listeners.append(
            {
                "name": "http",
                "conditions": [
                    {"type": "Accepted", "status": "True"},
                    {"type": "Programmed", "status": "True"},
                ],
            }
        )
        code, output, _ = self.run_command(
            ["--gate", "gateway"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL gateway", output)
        self.assertIn(
            "Gateway platform-gateway/shared listener http is missing "
            "ResolvedRefs condition",
            output,
        )

    def test_gateway_fails_without_listeners(self) -> None:
        for scenario in ("missing", "empty"):
            with self.subTest(scenario=scenario):
                answers = load_json(GATEWAY_FIXTURE)
                status = answers["requests"][GATEWAY_PATH]["body"]["status"]
                if scenario == "missing":
                    status.pop("listeners")
                else:
                    status["listeners"] = []
                code, output, _ = self.run_command(
                    ["--gate", "gateway"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL gateway", output)
                self.assertIn(
                    "Gateway platform-gateway/shared has no status listeners",
                    output,
                )

    def test_gateway_fails_for_missing_wrong_or_extra_addresses(self) -> None:
        def mutate(mutator):
            answers = copy.deepcopy(load_json(GATEWAY_FIXTURE))
            mutator(answers["requests"][GATEWAY_PATH]["body"])
            return answers

        def missing_status(body):
            body["status"].pop("addresses")

        def missing_spec(body):
            body["spec"].pop("addresses")

        def wrong_status(body):
            body["status"]["addresses"][0]["value"] = "192.168.0.241"

        def wrong_spec(body):
            body["spec"]["addresses"][0]["value"] = "192.168.0.241"

        def extra_status(body):
            body["status"]["addresses"].append(
                {"type": "IPAddress", "value": "192.168.0.241"}
            )

        def extra_spec(body):
            body["spec"]["addresses"].append(
                {"type": "IPAddress", "value": "192.168.0.241"}
            )

        cases = (
            (
                "missing-status",
                missing_status,
                "Gateway platform-gateway/shared has no status address",
            ),
            (
                "missing-spec",
                missing_spec,
                "Gateway platform-gateway/shared has no spec address",
            ),
            (
                "wrong-status",
                wrong_status,
                "Gateway platform-gateway/shared status address is "
                "192.168.0.241, expected 192.168.0.240",
            ),
            (
                "wrong-spec",
                wrong_spec,
                "Gateway platform-gateway/shared spec address is "
                "192.168.0.241, expected 192.168.0.240",
            ),
            (
                "extra-status",
                extra_status,
                "Gateway platform-gateway/shared has 2 status addresses",
            ),
            (
                "extra-spec",
                extra_spec,
                "Gateway platform-gateway/shared has 2 spec addresses",
            ),
        )
        for name, mutator, expected in cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--gate", "gateway"], answers=mutate(mutator)
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL gateway", output)
                self.assertIn(expected, output)

    def test_gateway_reports_no_unknown_listener_condition_type(self) -> None:
        answers = load_json(GATEWAY_FIXTURE)
        answers["requests"][GATEWAY_PATH]["body"]["status"]["listeners"][0][
            "conditions"
        ].append({"type": "canary-type", "status": "True", "observedGeneration": -1})
        code, output, _ = self.run_command(["--gate", "gateway"], answers=answers)
        self.assertEqual(code, 1, output)
        self.assertIn("an unknown condition observedGeneration is stale", output)
        self.assertNotIn("canary", output)

    def test_gateway_api_error_exits_two(self) -> None:
        for scenario in (
            "http-500",
            "missing-answer",
            "malformed",
            "malformed-listeners",
            "malformed-listener-conditions",
            "unreachable",
        ):
            with self.subTest(scenario=scenario):
                answers = load_json(GATEWAY_FIXTURE)
                if scenario == "http-500":
                    answers["requests"][GATEWAY_PATH]["status"] = 500
                elif scenario == "missing-answer":
                    answers["requests"].pop(GATEWAY_PATH)
                elif scenario == "malformed":
                    answers["requests"][GATEWAY_PATH]["body"]["status"][
                        "addresses"
                    ] = "bad"
                elif scenario == "malformed-listeners":
                    answers["requests"][GATEWAY_PATH]["body"]["status"][
                        "listeners"
                    ] = "bad"
                elif scenario == "malformed-listener-conditions":
                    answers["requests"][GATEWAY_PATH]["body"]["status"][
                        "listeners"
                    ][0]["conditions"] = "bad"
                else:
                    answers["unreachable"] = True
                code, output, _ = self.run_command(
                    ["--gate", "gateway"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR gateway", output)

    def run_argocd_sso(self, mutate=None):
        answers = load_json(ARGOCD_SSO_FIXTURE)
        if mutate is not None:
            mutate(answers["probe"])
        return self.run_command(["--gate", "argocd-sso"], answers=answers)

    def test_https_probe_allows_only_gets_and_one_named_post(self) -> None:
        probe = self.verify.HttpProbeClient(timeout=0.1)
        sent: list[bytes] = []

        class Tls:
            def __init__(self):
                self._answer = b""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def sendall(self, data):
                sent.append(data)
                head = data.split(b"\r\n\r\n", 1)[0]
                if head.startswith(b"POST /cluster.SettingsService/Get "):
                    self._answer = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/grpc-web+proto\r\n"
                        b"Content-Length: 5\r\n\r\n\x80\0\0\0\0"
                    )
                else:
                    self._answer = b"HTTP/1.1 401 Unauthorized\r\n\r\n"

            def recv(self, size):
                answer, self._answer = self._answer, b""
                return answer

        with mock.patch.object(
            self.verify.socket, "create_connection"
        ) as connect, mock.patch.object(
            self.verify.ssl, "create_default_context"
        ) as context:
            context.return_value.wrap_socket.return_value = Tls()
            get = probe.https_get(
                "192.0.2.1", 443, "example.test", "/api/v1/settings"
            )
            grpc_web = probe.argocd_settings_grpc_web(
                "192.0.2.1", 443, "example.test"
            )
            connect.reset_mock()
            for method, path, body in (
                ("POST", "/api/v1/session", b""),
                ("POST", "/api/v1/session", b'{"username":"admin","password":"x"}'),
                ("POST", "/session.SessionService/Create", b""),
                ("DELETE", "/cluster.SettingsService/Get", b""),
                ("DELETE", "/api/v1/session", b""),
                ("PUT", "/", b""),
                ("GET", "/", b"unexpected"),
                ("POST", "/cluster.SettingsService/Get", b"unexpected"),
            ):
                with self.subTest(method=method, path=path, body=body):
                    with self.assertRaises(ValueError):
                        probe._exchange(
                            "192.0.2.1", 443, "example.test", method, path, body
                        )
            connect.assert_not_called()
        self.assertEqual(get["status"], 401)
        self.assertEqual(
            grpc_web,
            {
                "status": 200,
                "content_type": "application/grpc-web+proto",
                "body": b"\x80\0\0\0\0",
            },
        )
        get_head, _, get_body = sent[0].partition(b"\r\n\r\n")
        self.assertTrue(get_head.startswith(b"GET /api/v1/settings HTTP/1.1\r\n"))
        self.assertEqual(get_body, b"")
        grpc_head, _, grpc_payload = sent[1].partition(b"\r\n\r\n")
        self.assertTrue(
            grpc_head.startswith(b"POST /cluster.SettingsService/Get HTTP/1.1\r\n")
        )
        self.assertIn(b"\r\nContent-Type: application/grpc-web+proto\r\n", grpc_head)
        self.assertEqual(grpc_payload, bytes(5))
        self.assertEqual(len(sent), 2)
        self.assertEqual(
            {
                name
                for name in vars(self.verify.HttpProbeClient)
                if not name.startswith("_")
            },
            {
                "https_get",
                "argocd_settings_grpc_web",
                "negotiated_alpn",
                "tcp_connect",
                "verify_tls",
            },
        )

    def test_https_probe_reports_the_alpn_protocol_and_sends_nothing(self) -> None:
        context = mock.Mock()
        tls = context.wrap_socket.return_value
        tls.__enter__ = lambda self_: tls
        tls.__exit__ = lambda *args: False
        tls.selected_alpn_protocol.return_value = "h2"
        with mock.patch.object(
            self.verify.socket, "create_connection"
        ), mock.patch.object(
            self.verify.ssl, "create_default_context", return_value=context
        ):
            alpn = self.verify.HttpProbeClient().negotiated_alpn(
                "192.0.2.1", 443, "example.test"
            )
        self.assertEqual(alpn, "h2")
        context.set_alpn_protocols.assert_called_once_with(["h2", "http/1.1"])
        tls.sendall.assert_not_called()

    def test_argocd_sso_passes(self) -> None:
        code, output, _ = self.run_argocd_sso()
        self.assertEqual(code, 0, output)
        self.assertIn("PASS argocd-sso", output)
        self.assertIn("argocd-sso", self.verify.VERDICT_GATES["PlatformReady"])

    def test_argocd_sso_failing_answers(self) -> None:
        def answer(key: str, **changes):
            return lambda probe: probe["http"]["https_requests"][key].update(changes)

        cases = (
            (
                answer(ARGOCD_APPLICATIONS_KEY, status=200, body='{"items":[]}'),
                "returned HTTP 200, expected 401",
            ),
            (answer(ARGOCD_APPLICATIONS_KEY, status=403), "expected 401"),
            (answer(ARGOCD_SETTINGS_KEY, status=404), "returned HTTP 404, expected 200"),
            (answer(ARGOCD_SETTINGS_KEY, body="{}"), "no Dex GitHub connector"),
            (answer(ARGOCD_SETTINGS_KEY, body="<html>"), "did not return the public"),
            (
                answer(
                    ARGOCD_SETTINGS_KEY,
                    body='{"dexConfig":{"connectors":[{"type":"ldap"}]}}',
                ),
                "no Dex GitHub connector",
            ),
            # What the Gateway answered while it translated gRPC-web to gRPC.
            (
                answer(ARGOCD_GRPC_WEB_KEY, status=404, body_base64=""),
                "gRPC-web /cluster.SettingsService/Get returned HTTP 404, expected 200",
            ),
            (
                answer(ARGOCD_GRPC_WEB_KEY, content_type="text/html"),
                "did not return a gRPC-web answer",
            ),
            (
                answer(ARGOCD_GRPC_WEB_KEY, body_base64=""),
                "ended with gRPC status missing, expected OK",
            ),
            (
                answer(
                    ARGOCD_GRPC_WEB_KEY,
                    body_base64=grpc_web_body(b"settings", b"grpc-status: 12\r\n"),
                ),
                "ended with gRPC status UNIMPLEMENTED",
            ),
            (
                answer(
                    ARGOCD_GRPC_WEB_KEY,
                    body_base64=grpc_web_body(b"", b"grpc-status: 0\r\n"),
                ),
                "did not return settings with the URL",
            ),
            (
                answer(
                    ARGOCD_GRPC_WEB_KEY,
                    body_base64=grpc_web_body(b"", b"grpc-status: canary\r\n"),
                ),
                "ended with gRPC status unknown",
            ),
            (
                answer(
                    ARGOCD_GRPC_WEB_KEY,
                    body_base64=grpc_web_body(b"settings", b"grpc-status: 0\r\n"),
                ),
                "did not return settings with the URL",
            ),
            (
                answer(
                    ARGOCD_GRPC_WEB_KEY,
                    body_base64=grpc_web_body(
                        b"\x0a\x15https://example.invalid", b"grpc-status: 0\r\n"
                    ),
                ),
                "did not return settings with the URL",
            ),
            (lambda probe: probe["http"].update(alpn="http/1.1"), "HTTP/2 by ALPN"),
            (lambda probe: probe["http"].update(alpn=None), "HTTP/2 by ALPN"),
            (
                answer(
                    ARGOCD_GRPC_WEB_KEY,
                    body_base64=base64.b64encode(b"\0\0\0\0\x09short").decode(),
                ),
                "truncated answer",
            ),
            (
                answer(ARGOCD_SETTINGS_KEY, error="certificate"),
                "certificate verification failed",
            ),
            (
                lambda probe: probe["resolver"]["queries"][
                    "A argocd.apps.justinhayes.me"
                ]["answers"][0].update(data="192.168.0.241"),
                "did not return exactly 192.168.0.240",
            ),
        )
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                code, output, _ = self.run_argocd_sso(mutate)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL argocd-sso", output)
                self.assertIn(expected, output)
                self.assertNotIn("canary", output)

    def test_argocd_sso_requires_the_declared_policy_and_session_limits(self) -> None:
        def data(path, **changes):
            def mutate(entries):
                for key, value in changes.items():
                    target = entries[path]["body"]["data"]
                    key = key.replace("__", ".")
                    if value is None:
                        target.pop(key)
                    else:
                        target[key] = value

            return mutate

        def dex(old, new):
            def mutate(entries):
                target = entries[ARGOCD_CM_PATH]["body"]["data"]
                self.assertIn(old, target["dex.config"])
                target["dex.config"] = target["dex.config"].replace(old, new)

            return mutate

        policy = "argocd-rbac-cm does not hold exactly"
        session = "argocd-cm does not hold the declared Dex expiry"
        cases = (
            (data(ARGOCD_RBAC_CM_PATH, policy__csv="g, 1, role:admin"), policy),
            (data(ARGOCD_RBAC_CM_PATH, policy__default="role:readonly"), policy),
            (data(ARGOCD_RBAC_CM_PATH, scopes="[groups]"), policy),
            (data(ARGOCD_RBAC_CM_PATH, scopes=None), policy),
            (data(ARGOCD_RBAC_CM_PATH, policy__extra__csv="g, 2, role:admin"), policy),
            (dex("idTokens: 8h", "idTokens: 24h"), session),
            (dex("absoluteLifetime: 8h", "absoluteLifetime: 24h"), session),
            (dex("- authorization_code", "- refresh_token"), session),
            (dex("    grantTypes:\n      - authorization_code\n", ""), session),
            (data(ARGOCD_CM_PATH, dex__config=None), session),
            (data(ARGOCD_CM_PATH, dex__config=": ["), session),
            (
                lambda entries: entries[ARGOCD_RBAC_CM_PATH].update(status=404),
                "configmap/argocd-rbac-cm is missing",
            ),
        )
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                answers = load_json(ARGOCD_SSO_FIXTURE)
                mutate(answers["requests"])
                code, output, _ = self.run_command(
                    ["--gate", "argocd-sso"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn(expected, output)

    def test_argocd_sso_unanswered_probes_exit_two(self) -> None:
        cases = (
            lambda probe: probe["http"].update(error="connection"),
            lambda probe: probe["resolver"].update(error="timeout"),
            lambda probe: probe["http"]["https_requests"].pop(ARGOCD_GRPC_WEB_KEY),
        )
        for mutate in cases:
            code, output, _ = self.run_argocd_sso(mutate)
            self.assertEqual(code, 2, output)
            self.assertIn("ERROR argocd-sso", output)

    def run_argocd_local_access(self, mutate=None):
        answers = load_json(ARGOCD_LOCAL_ACCESS_FIXTURE)
        if mutate is not None:
            mutate(answers)
        return self.run_command(["--gate", "argocd-local-access"], answers=answers)

    def test_argocd_local_access_passes_and_is_a_platform_admin_gate(self) -> None:
        code, output, _ = self.run_argocd_local_access()
        self.assertEqual(code, 0, output)
        self.assertIn("PASS argocd-local-access", output)
        self.assertIn(
            "argocd-local-access", self.verify.VERDICT_GATES["PlatformReady"]
        )
        self.assertIn("argocd-local-access", self.verify.ADMIN_GATES)

    def test_argocd_local_access_failing_answers(self) -> None:
        def answer(key: str, **changes):
            return lambda answers: answers["probe"]["http"]["https_requests"][
                key
            ].update(changes)

        def settings(**changes):
            def mutate(answers):
                entry = answers["probe"]["http"]["https_requests"][ARGOCD_SETTINGS_KEY]
                document = json.loads(entry["body"])
                document.update(changes)
                entry["body"] = json.dumps(
                    {k: v for k, v in document.items() if v is not None}
                )

            return mutate

        def data(path: str, key: str):
            return lambda answers: answers["requests"][path]["body"]["data"].update(
                {key: "canary-value"}
            )

        cases = (
            (
                answer(ARGOCD_APPLICATIONS_KEY, status=200),
                "anonymous /api/v1/applications returned HTTP 200",
            ),
            (answer(ARGOCD_SETTINGS_KEY, status=500), "returned HTTP 500, expected 200"),
            (answer(ARGOCD_SETTINGS_KEY, body="<html>"), "did not return the public"),
            # Argo CD omits userLoginsDisabled when a local account can sign in.
            (settings(userLoginsDisabled=None), "a local account can sign in"),
            (settings(execEnabled=True), "the web terminal is enabled"),
            (answer(ARGOCD_SETTINGS_KEY, error="certificate"), "verification failed"),
            (data(ARGOCD_CM_PATH, "accounts.robot"), "has accounts.robot"),
            (
                data(ARGOCD_SECRET_PATH, "accounts.robot.tokens"),
                "has accounts.robot.tokens",
            ),
            (
                data(ARGOCD_SECRET_PATH, "admin.password"),
                "holds administrator password data",
            ),
            (
                data(ARGOCD_SECRET_PATH, "admin.passwordMtime"),
                "holds administrator password data",
            ),
            (data(ARGOCD_SECRET_PATH, "admin.tokens"), "holds administrator tokens"),
            (
                lambda answers: answers["requests"][ARGOCD_PROJECTS_PATH]["body"][
                    "items"
                ][1].update(
                    status={"jwtTokensByRole": {"deployer": {"items": [{"iat": 1}]}}}
                ),
                "AppProject tokens recorded by platform",
            ),
            (
                lambda answers: answers["requests"][ARGOCD_INITIAL_SECRET_PATH].update(
                    status=200,
                    body={"data": {"password": "canary-value"}},
                ),
                "secret/argocd-initial-admin-secret exists",
            ),
            (
                lambda answers: answers["requests"][ARGOCD_PROJECTS_PATH]["body"][
                    "items"
                ][1]["spec"].update(roles=[{"name": "deployer"}]),
                "AppProject roles defined by platform",
            ),
        )
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                code, output, _ = self.run_argocd_local_access(mutate)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL argocd-local-access", output)
                self.assertIn(expected, output)
                self.assertNotIn("canary-value", output)

    def test_argocd_local_access_unanswered_requests_exit_two(self) -> None:
        cases = (
            lambda answers: answers["probe"]["http"]["https_requests"].pop(
                ARGOCD_SETTINGS_KEY
            ),
            lambda answers: answers["requests"].pop(ARGOCD_INITIAL_SECRET_PATH),
            lambda answers: answers["requests"][ARGOCD_SECRET_PATH].update(status=403),
        )
        for mutate in cases:
            code, output, _ = self.run_argocd_local_access(mutate)
            self.assertEqual(code, 2, output)
            self.assertIn("ERROR argocd-local-access", output)

    def test_gateway_route_passes(self) -> None:
        answers = load_json(GATEWAY_ROUTE_FIXTURE)
        report_dir = self.tmp / "gateway-route-report"
        code, output, stderr = self.run_command(
            ["--gate", "gateway-route"],
            answers=answers,
            report=report_dir,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS gateway-route", output)
        self.assertIn("x.apps.justinhayes.me", output)
        self.assertIn("404", output)
        self.assertIn("port 80 does not accept connections", output)
        self.assertIn("192.168.0.240/32", output)
        self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, output)
        self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, output)
        report_text = next(report_dir.glob("*-gates.md")).read_text(encoding="utf-8")
        self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, report_text)
        self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, report_text)

    def test_gateway_route_passes_for_port_80_non_connection_outcomes(self) -> None:
        for port_80 in (
            {"connected": False},
            {"outcome": "refused"},
            {"outcome": "host-unreachable"},
            {"outcome": "network-unreachable"},
        ):
            with self.subTest(port_80=port_80):
                answers = load_json(GATEWAY_ROUTE_FIXTURE)
                answers["probe"]["http"]["port_80"] = port_80
                code, output, _ = self.run_command(
                    ["--gate", "gateway-route"], answers=answers
                )
                self.assertEqual(code, 0, output)
                self.assertIn("PASS gateway-route", output)
                self.assertIn("port 80 does not accept connections", output)

    def test_gateway_route_certificate_verification_failure(self) -> None:
        answers = load_json(GATEWAY_ROUTE_FIXTURE)
        answers["probe"]["http"]["https"] = {"error": "certificate"}
        code, output, _ = self.run_command(
            ["--gate", "gateway-route"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL gateway-route", output)
        self.assertIn("certificate verification failed", output)

    def test_gateway_route_wrong_status_fails(self) -> None:
        for status in (200, 301, 503):
            with self.subTest(status=status):
                answers = load_json(GATEWAY_ROUTE_FIXTURE)
                answers["probe"]["http"]["https"] = {"status": status}
                code, output, _ = self.run_command(
                    ["--gate", "gateway-route"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL gateway-route", output)
                self.assertIn(f"returned HTTP {status}, expected 404", output)

    def test_gateway_route_port_80_connection_fails(self) -> None:
        answers = load_json(GATEWAY_ROUTE_FIXTURE)
        answers["probe"]["http"]["port_80"] = {"connected": True}
        code, output, _ = self.run_command(
            ["--gate", "gateway-route"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL gateway-route", output)
        self.assertIn(
            "port 80 on 192.168.0.240 accepts connections; expected it not to accept connections",
            output,
        )

    def test_http_probe_tcp_connect_treats_non_connection_outcomes_as_no_connection(
        self,
    ) -> None:
        probe = self.verify.HttpProbeClient(timeout=0.1)
        for error in (
            ConnectionRefusedError(errno.ECONNREFUSED, "refused"),
            TimeoutError("timed out"),
            socket.timeout("timed out"),
            OSError(errno.ECONNREFUSED, "refused"),
            OSError(errno.ETIMEDOUT, "timed out"),
            OSError(errno.EHOSTUNREACH, "host unreachable"),
            OSError(errno.ENETUNREACH, "network unreachable"),
        ):
            with self.subTest(error=type(error).__name__, errno=getattr(error, "errno", None)):
                with mock.patch.object(
                    self.verify.socket,
                    "create_connection",
                    side_effect=error,
                ):
                    self.assertFalse(probe.tcp_connect("192.168.0.240", 80))
        connection = mock.MagicMock()
        with mock.patch.object(
            self.verify.socket, "create_connection", return_value=connection
        ):
            self.assertTrue(probe.tcp_connect("192.168.0.240", 80))
        with mock.patch.object(
            self.verify.socket,
            "create_connection",
            side_effect=OSError(errno.EACCES, "not permitted"),
        ):
            with self.assertRaises(self.verify.ClusterUnreachable):
                probe.tcp_connect("192.168.0.240", 80)

    def test_gateway_route_probe_errors_exit_two(self) -> None:
        cases = (
            ("http-error", lambda probe: probe.update({"http": {"error": "timeout"}})),
            (
                "https-error",
                lambda probe: probe["http"].update(
                    {"https": {"error": "timeout"}}
                ),
            ),
            (
                "port-80-error",
                lambda probe: probe["http"].update(
                    {"port_80": {"error": "unexpected"}}
                ),
            ),
            (
                "port-80-unknown-outcome",
                lambda probe: probe["http"].update(
                    {"port_80": {"outcome": "garbled"}}
                ),
            ),
            (
                "https-malformed",
                lambda probe: probe["http"].update(
                    {"https": {"malformed": True}}
                ),
            ),
            (
                "port-80-malformed",
                lambda probe: probe["http"].update(
                    {"port_80": {"connected": "bad"}}
                ),
            ),
            (
                "port-80-malformed-flag",
                lambda probe: probe["http"].update(
                    {"port_80": {"malformed": True}}
                ),
            ),
        )
        for name, mutator in cases:
            with self.subTest(name=name):
                answers = load_json(GATEWAY_ROUTE_FIXTURE)
                mutator(answers["probe"])
                code, output, _ = self.run_command(
                    ["--gate", "gateway-route"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR gateway-route", output)

    def test_gateway_route_missing_and_wrong_routes_fail(self) -> None:
        def connector_devices(answers):
            return [
                device
                for device in answers["probe"]["tailnet_devices"]["devices"]
                if device["hostname"].startswith("gateway-route-")
            ]

        with self.subTest(case="missing"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            for device in connector_devices(answers):
                device["advertisedRoutes"] = []
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL gateway-route", output)
            self.assertIn(
                "no gateway-route Connector device advertises 192.168.0.240/32",
                output,
            )

        with self.subTest(case="extra"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            connector_devices(answers)[0]["advertisedRoutes"].append(
                "192.168.0.0/24"
            )
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL gateway-route", output)
            self.assertIn("advertises unexpected routes: 192.168.0.0/24", output)

        with self.subTest(case="wrong"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            for device in connector_devices(answers):
                device["advertisedRoutes"] = ["192.168.0.0/24"]
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL gateway-route", output)
            self.assertIn("advertises unexpected routes: 192.168.0.0/24", output)
            self.assertIn(
                "no gateway-route Connector device advertises 192.168.0.240/32",
                output,
            )

        with self.subTest(case="unexpected-enabled"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            connector_devices(answers)[0]["enabledRoutes"].append(
                "192.168.0.0/24"
            )
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL gateway-route", output)
            self.assertIn(
                "has unexpected enabled routes: 192.168.0.0/24", output
            )

        with self.subTest(case="non-connector-advertiser"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            private_dns = next(
                device
                for device in answers["probe"]["tailnet_devices"]["devices"]
                if device["hostname"] == "private-dns-0"
            )
            private_dns["advertisedRoutes"] = ["192.168.0.240/32"]
            private_dns["enabledRoutes"] = ["192.168.0.240/32"]
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL gateway-route", output)
            self.assertIn(
                "is not a gateway-route Connector device", output
            )

        with self.subTest(case="operator-advertises"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            operator = next(
                device
                for device in answers["probe"]["tailnet_devices"]["devices"]
                if device["hostname"] == "tailscale-operator"
            )
            operator["advertisedRoutes"] = ["192.168.0.240/32"]
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL gateway-route", output)
            self.assertIn(
                "advertises unexpected routes: 192.168.0.240/32", output
            )

    def test_gateway_route_tailnet_api_error_exits_two(self) -> None:
        for error in ("oauth", "devices"):
            with self.subTest(error=error):
                answers = load_json(GATEWAY_ROUTE_FIXTURE)
                answers["probe"]["error"] = error
                code, output, _ = self.run_command(
                    ["--gate", "gateway-route"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR gateway-route", output)
                self.assertNotIn(TAILSCALE_FIXTURE_CLIENT_ID, output)
                self.assertNotIn(TAILSCALE_FIXTURE_SECRET_VALUE, output)
        with self.subTest(unreachable=True):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            answers["probe"]["unreachable"] = True
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 2, output)
            self.assertIn("ERROR gateway-route", output)

    def test_gateway_route_missing_oauth_secret_fails(self) -> None:
        answers = load_json(GATEWAY_ROUTE_FIXTURE)
        answers["requests"][
            "GET /api/v1/namespaces/tailscale/secrets/operator-oauth"
        ] = {"status": 404, "body": {}}
        code, output, _ = self.run_command(
            ["--gate", "gateway-route"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL gateway-route", output)
        self.assertIn("Secret tailscale/operator-oauth missing", output)

    def test_smoke_path_passes(self) -> None:
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"],
            answers=load_json(SMOKE_PATH_FIXTURE),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS smoke-path", output)
        self.assertIn("smoke.apps.justinhayes.me", output)
        self.assertIn("192.168.0.240", output)
        self.assertIn("back-6c4b7d8e5f-bbbbb", output)
        self.assertIn("Node node03", output)
        self.assertIn("front-7f5c8d9b6f-aaaaa", output)
        self.assertIn("Node node02", output)

    def test_smoke_path_resolver_failures(self) -> None:
        answers = load_json(SMOKE_PATH_FIXTURE)
        query = answers["probe"]["resolver"]["queries"][
            "A smoke.apps.justinhayes.me"
        ]
        query["rcode"] = "NXDOMAIN"
        query["answers"] = []
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn(
            "system resolver smoke.apps.justinhayes.me A returned NXDOMAIN",
            output,
        )

        wrong = load_json(SMOKE_PATH_FIXTURE)
        wrong["probe"]["resolver"]["queries"]["A smoke.apps.justinhayes.me"][
            "answers"
        ][0]["data"] = "192.168.0.99"
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=wrong
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn(
            "system resolver smoke.apps.justinhayes.me A did not return exactly 192.168.0.240",
            output,
        )

    def test_smoke_path_tls_and_http_failures(self) -> None:
        answers = load_json(SMOKE_PATH_FIXTURE)
        answers["probe"]["http"]["https_requests"][SMOKE_PATH_KEY] = {
            "error": "certificate"
        }
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn("certificate verification failed", output)

        status = load_json(SMOKE_PATH_FIXTURE)
        status["probe"]["http"]["https_requests"][SMOKE_PATH_KEY] = {
            "status": 404,
            "body": "",
        }
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=status
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn("returned HTTP 404, expected 200", output)

    def test_smoke_path_fails_when_dial_does_not_reach_back_pod(self) -> None:
        cases = (
            (
                "errors",
                "{\"errors\":[\"Get 'http://back:8080/hostname': connection refused\"]}",
                "front /dial reported errors",
            ),
            (
                "wrong-hostname",
                "{\"responses\":[\"front-7f5c8d9b6f-aaaaa\"]}",
                "instead of back Pod back-6c4b7d8e5f-bbbbb",
            ),
            (
                "empty",
                "{}",
                "front /dial did not reach back Pod back-6c4b7d8e5f-bbbbb",
            ),
        )
        for name, body, expected in cases:
            with self.subTest(name=name):
                answers = load_json(SMOKE_PATH_FIXTURE)
                answers["probe"]["http"]["https_requests"][SMOKE_PATH_KEY][
                    "body"
                ] = body
                code, output, _ = self.run_command(
                    ["--gate", "smoke-path"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL smoke-path", output)
                self.assertIn(expected, output)

    def test_smoke_path_fails_when_pods_share_a_node(self) -> None:
        answers = load_json(SMOKE_PATH_FIXTURE)
        pods = answers["requests"]["GET /api/v1/namespaces/platform-smoke/pods"][
            "body"
        ]["items"]
        back = next(
            pod
            for pod in pods
            if pod["metadata"]["labels"]["app.kubernetes.io/component"] == "back"
        )
        back["spec"]["nodeName"] = "node02"
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn("run on the same Node node02", output)

    def test_smoke_path_fails_when_pods_are_missing_or_not_ready(self) -> None:
        path = "GET /api/v1/namespaces/platform-smoke/pods"
        answers = load_json(SMOKE_PATH_FIXTURE)
        answers["requests"][path]["body"]["items"] = [
            pod
            for pod in answers["requests"][path]["body"]["items"]
            if pod["metadata"]["labels"]["app.kubernetes.io/component"] != "back"
        ]
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn(
            "expected one Running and Ready back Pod in platform-smoke, found 0",
            output,
        )

        not_ready = load_json(SMOKE_PATH_FIXTURE)
        back = not_ready["requests"][path]["body"]["items"][1]
        back["status"]["conditions"][0]["status"] = "False"
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=not_ready
        )
        self.assertEqual(code, 1, output)
        self.assertIn(
            "expected one Running and Ready back Pod in platform-smoke, found 0",
            output,
        )

        duplicate = load_json(SMOKE_PATH_FIXTURE)
        items = duplicate["requests"][path]["body"]["items"]
        items.append(copy.deepcopy(items[1]))
        items[2]["metadata"]["name"] = "back-6c4b7d8e5f-ccccc"
        code, output, _ = self.run_command(
            ["--gate", "smoke-path"], answers=duplicate
        )
        self.assertEqual(code, 1, output)
        self.assertIn(
            "expected one Running and Ready back Pod in platform-smoke, found 2",
            output,
        )

    def test_smoke_path_probe_errors_exit_two(self) -> None:
        cases = (
            (
                "missing-pods-answer",
                lambda answers: answers["requests"].pop(
                    "GET /api/v1/namespaces/platform-smoke/pods"
                ),
            ),
            (
                "malformed-pods-list",
                lambda answers: answers["requests"][
                    "GET /api/v1/namespaces/platform-smoke/pods"
                ].update({"body": {}}),
            ),
            (
                "missing-dial-answer",
                lambda answers: answers["probe"]["http"]["https_requests"].pop(
                    SMOKE_PATH_KEY
                ),
            ),
            (
                "malformed-dial-body",
                lambda answers: answers["probe"]["http"]["https_requests"][
                    SMOKE_PATH_KEY
                ].update({"body": "not-json"}),
            ),
            (
                "missing-resolver-answer",
                lambda answers: answers["probe"]["resolver"]["queries"].pop(
                    "A smoke.apps.justinhayes.me"
                ),
            ),
            (
                "http-probe-error",
                lambda answers: answers["probe"]["http"].update(
                    {"error": "timeout"}
                ),
            ),
        )
        for name, mutator in cases:
            with self.subTest(name=name):
                answers = load_json(SMOKE_PATH_FIXTURE)
                mutator(answers)
                code, output, _ = self.run_command(
                    ["--gate", "smoke-path"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR smoke-path", output)

    def test_smoke_denials_passes(self) -> None:
        code, output, _ = self.run_command(
            ["--gate", "smoke-denials"],
            answers=load_json(SMOKE_DENIALS_FIXTURE),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS smoke-denials", output)
        self.assertIn("192.168.0.240", output)
        self.assertIn("1.1.1.1:443", output)
        self.assertIn("8081", output)
        self.assertIn("port 80", output)
        self.assertIn("does not accept connections", output)
        self.assertIn("back-6c4b7d8e5f-bbbbb", output)

    def test_smoke_denials_passes_for_port_80_non_connection_outcomes(self) -> None:
        for port_80 in (
            {"connected": False},
            {"outcome": "refused"},
            {"outcome": "timeout"},
            {"outcome": "host-unreachable"},
            {"outcome": "network-unreachable"},
        ):
            with self.subTest(port_80=port_80):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                answers["probe"]["http"]["port_80"] = port_80
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 0, output)
                self.assertIn("PASS smoke-denials", output)
                self.assertIn("port 80 on 192.168.0.240 does not accept connections", output)

    def test_smoke_denials_port_80_connection_fails(self) -> None:
        answers = load_json(SMOKE_DENIALS_FIXTURE)
        answers["probe"]["http"]["port_80"] = {"connected": True}
        code, output, _ = self.run_command(
            ["--gate", "smoke-denials"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-denials", output)
        self.assertIn(
            "port 80 on 192.168.0.240 accepts connections; expected it not to accept connections",
            output,
        )

    def test_smoke_denials_fails_when_either_dial_succeeds(self) -> None:
        cases = (
            (SMOKE_INTERNET_KEY, "{\"responses\":[\"1.1.1.1\"]}", "unexpectedly reached 1.1.1.1:443"),
            (
                SMOKE_BACK_PORT_KEY,
                "{\"responses\":[\"back-6c4b7d8e5f-bbbbb\"]}",
                "unexpectedly reached back Pod back-6c4b7d8e5f-bbbbb on undeclared port 8081",
            ),
        )
        for key, body, expected in cases:
            with self.subTest(key=key):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                answers["probe"]["http"]["https_requests"][key]["body"] = body
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL smoke-denials", output)
                self.assertIn(expected, output)

    def test_smoke_denials_requires_dial_responses_and_route_availability(self) -> None:
        for key in (SMOKE_INTERNET_KEY, SMOKE_BACK_PORT_KEY):
            with self.subTest(case="wrong-status", key=key):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                answers["probe"]["http"]["https_requests"][key] = {
                    "status": 404,
                    "body": "",
                }
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL smoke-denials", output)
                self.assertIn("returned HTTP 404, expected 200", output)

            with self.subTest(case="certificate", key=key):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                answers["probe"]["http"]["https_requests"][key] = {
                    "error": "certificate"
                }
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL smoke-denials", output)
                self.assertIn("certificate verification failed", output)

            with self.subTest(case="no-result", key=key):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                answers["probe"]["http"]["https_requests"][key]["body"] = "{}"
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL smoke-denials", output)
                self.assertIn("returned no result", output)

    def test_smoke_denials_fails_when_back_pod_or_resolver_invalid(self) -> None:
        answers = load_json(SMOKE_DENIALS_FIXTURE)
        answers["probe"]["resolver"]["queries"]["A smoke.apps.justinhayes.me"][
            "answers"
        ][0]["data"] = "192.168.0.99"
        code, output, _ = self.run_command(
            ["--gate", "smoke-denials"], answers=answers
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-denials", output)
        self.assertIn("did not return exactly 192.168.0.240", output)

        missing_ip = load_json(SMOKE_DENIALS_FIXTURE)
        path = "GET /api/v1/namespaces/platform-smoke/pods"
        missing_ip["requests"][path]["body"]["items"][1]["status"].pop("podIP")
        code, output, _ = self.run_command(
            ["--gate", "smoke-denials"], answers=missing_ip
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-denials", output)
        self.assertIn(
            "back Pod back-6c4b7d8e5f-bbbbb has no podIP", output
        )

        missing_back = load_json(SMOKE_DENIALS_FIXTURE)
        missing_back["requests"][path]["body"]["items"] = [
            pod
            for pod in missing_back["requests"][path]["body"]["items"]
            if pod["metadata"]["labels"]["app.kubernetes.io/component"] != "back"
        ]
        code, output, _ = self.run_command(
            ["--gate", "smoke-denials"], answers=missing_back
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-denials", output)
        self.assertIn(
            "expected one Running and Ready back Pod in platform-smoke, found 0",
            output,
        )

    def test_smoke_denials_probe_errors_exit_two(self) -> None:
        cases = (
            (
                "malformed-dial-body",
                lambda answers: answers["probe"]["http"]["https_requests"][
                    SMOKE_INTERNET_KEY
                ].update({"body": "not-json"}),
            ),
            (
                "missing-dial-answer",
                lambda answers: answers["probe"]["http"]["https_requests"].pop(
                    SMOKE_BACK_PORT_KEY
                ),
            ),
            (
                "port-80-error",
                lambda answers: answers["probe"]["http"].update(
                    {"port_80": {"error": "unexpected"}}
                ),
            ),
            (
                "port-80-unknown-outcome",
                lambda answers: answers["probe"]["http"].update(
                    {"port_80": {"outcome": "garbled"}}
                ),
            ),
            (
                "missing-pods-answer",
                lambda answers: answers["requests"].pop(
                    "GET /api/v1/namespaces/platform-smoke/pods"
                ),
            ),
        )
        for name, mutator in cases:
            with self.subTest(name=name):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                mutator(answers)
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR smoke-denials", output)

    def test_http_probe_returns_status_and_body(self) -> None:
        probe = self.verify.HttpProbeClient(timeout=0.1)

        class FakeTls:
            def __init__(self, response: bytes):
                self._response = response
                self._sent = bytearray()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def sendall(self, data: bytes) -> None:
                self._sent.extend(data)

            def recv(self, size: int) -> bytes:
                del size
                chunk = self._response
                self._response = b""
                return chunk

        class FakeRaw:
            def __init__(self, tls):
                self._tls = tls

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __getattr__(self, name):
                return getattr(self._tls, name)

        class FakeContext:
            def __init__(self, response: bytes):
                self._response = response

            def wrap_socket(self, raw, server_hostname=None):
                del raw, server_hostname
                return FakeTls(self._response)

        cases = (
            (
                "content-length",
                b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{\"ok\":true}\r\nX",
                "{\"ok\":true}",
            ),
            (
                "chunked",
                b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                b"b\r\n{\"ok\":true}\r\n0\r\n\r\n",
                "{\"ok\":true}",
            ),
        )
        for name, response, expected_body in cases:
            with self.subTest(name=name):
                context = FakeContext(response)
                with mock.patch.object(
                    self.verify.socket,
                    "create_connection",
                    side_effect=lambda *args, **kwargs: FakeRaw(
                        FakeTls(response)
                    ),
                ), mock.patch.object(
                    self.verify.ssl,
                    "create_default_context",
                    return_value=context,
                ):
                    result = probe.https_get(
                        "192.168.0.240", 443, "smoke.apps.justinhayes.me", "/dial"
                    )
                self.assertEqual(result, {"status": 200, "body": expected_body})
                self.assertEqual(
                    getattr(context, "minimum_version", None),
                    self.verify.ssl.TLSVersion.TLSv1_2,
                )

    def test_platform_ready_gates_are_registered_and_pass(self) -> None:
        self.assertEqual(
            self.verify.VERDICT_GATES["PlatformReady"],
            (
                "certificates-internal",
                "store-platform",
                "store-mouseion",
                "wildcard-certificate",
                "tailscale-operator",
                "private-dns",
                "gateway",
                "gateway-route",
                "split-dns",
                "smoke-path",
                "smoke-denials",
                "readonly-role",
                "argocd-sso",
                "argocd-local-access",
                "readonly-credential",
                "metrics",
                "storage",
            ),
        )
        allowlist = load_json(ALLOWLIST)
        self.assertEqual(
            allowlist,
            {
                "BootstrapReady": {},
                "PlatformReady": {},
                "MouseionOnboardingReady": {},
                "MouseionReady": {
                    "mouseion-active": MOUSEION_READINESS_ISSUE,
                    "mouseion-deployed": MOUSEION_READINESS_ISSUE,
                    "mouseion-serving": MOUSEION_READINESS_ISSUE,
                },
            },
        )
        self.assertEqual(self.verify.validate_allowlist(allowlist), [])

        answers = load_json(CERTIFICATES_FIXTURE)
        for fixture in (
            STORE_PLATFORM_FIXTURE,
            STORE_MOUSEION_FIXTURE,
            TAILSCALE_OPERATOR_FIXTURE,
            PRIVATE_DNS_FIXTURE,
            SPLIT_DNS_FIXTURE,
            WILDCARD_CERTIFICATE_FIXTURE,
            GATEWAY_FIXTURE,
            GATEWAY_ROUTE_FIXTURE,
            SMOKE_PATH_FIXTURE,
            SMOKE_DENIALS_FIXTURE,
            READONLY_ROLE_FIXTURE,
            ARGOCD_SSO_FIXTURE,
            ARGOCD_LOCAL_ACCESS_FIXTURE,
            READONLY_CREDENTIAL_FIXTURE,
            METRICS_FIXTURE,
            STORAGE_FIXTURE,
        ):
            fixture_answers = load_json(fixture)
            answers["requests"].update(fixture_answers.get("requests", {}))
            if "access_reviews" in fixture_answers:
                answers["access_reviews"] = fixture_answers["access_reviews"]
            if "probe" in fixture_answers:
                probe = answers.setdefault("probe", {})
                merge_mapping(probe, fixture_answers["probe"])
        code, output, _ = self.run_command(
            ["--verdict", "PlatformReady"],
            answers=answers,
            allowlist={"BootstrapReady": {}, "PlatformReady": {}},
            root=self.repository_root_with_split_dns_tfvars("verdict-pass"),
            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PlatformReady: granted", output)
        for gate in self.verify.VERDICT_GATES["PlatformReady"]:
            self.assertIn(f"PASS {gate}", output)

    def test_platform_ready_withheld_on_gate_failure(self) -> None:
        answers = self.build_platform_ready_answers()
        answers["probe"]["http"]["https_requests"][SMOKE_PATH_KEY]["body"] = (
            "{\"errors\":[\"timeout\"]}"
        )
        code, output, _ = self.run_command(
            ["--verdict", "PlatformReady"],
            answers=answers,
            allowlist={"BootstrapReady": {}, "PlatformReady": {}},
            root=self.repository_root_with_split_dns_tfvars("withheld"),
            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn("PlatformReady: withheld", output)

    def test_platform_ready_empty_allowlist_and_stale_entry_behaviour(self) -> None:
        self.assertEqual(
            self.verify.validate_allowlist(
                {"BootstrapReady": {}, "PlatformReady": {}}
            ),
            [],
        )
        self.assertEqual(
            self.verify.validate_allowlist({"PlatformReady": {}}), []
        )
        stale = {
            "BootstrapReady": {},
            "PlatformReady": {
                "smoke-path": "https://github.com/justin-hayes/alexandria-platform/issues/5"
            },
        }
        code, output, _ = self.run_command(
            ["--verdict", "PlatformReady"],
            answers=self.build_platform_ready_answers(),
            allowlist=stale,
            root=self.repository_root_with_split_dns_tfvars("stale"),
            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-path", output)
        self.assertIn("passing gate is still allowlisted", output)
        self.assertIn("PlatformReady: withheld", output)

    def build_platform_ready_answers(self) -> dict:
        answers = load_json(CERTIFICATES_FIXTURE)
        for fixture in (
            STORE_PLATFORM_FIXTURE,
            STORE_MOUSEION_FIXTURE,
            TAILSCALE_OPERATOR_FIXTURE,
            PRIVATE_DNS_FIXTURE,
            SPLIT_DNS_FIXTURE,
            WILDCARD_CERTIFICATE_FIXTURE,
            GATEWAY_FIXTURE,
            GATEWAY_ROUTE_FIXTURE,
            SMOKE_PATH_FIXTURE,
            SMOKE_DENIALS_FIXTURE,
            READONLY_ROLE_FIXTURE,
            ARGOCD_SSO_FIXTURE,
            ARGOCD_LOCAL_ACCESS_FIXTURE,
            READONLY_CREDENTIAL_FIXTURE,
            METRICS_FIXTURE,
            STORAGE_FIXTURE,
        ):
            fixture_answers = load_json(fixture)
            answers["requests"].update(fixture_answers.get("requests", {}))
            if "access_reviews" in fixture_answers:
                answers["access_reviews"] = fixture_answers["access_reviews"]
            if "probe" in fixture_answers:
                probe = answers.setdefault("probe", {})
                merge_mapping(probe, fixture_answers["probe"])
        return answers

    def test_readonly_role_passes_when_reads_allowed_and_the_rest_refused(self) -> None:
        answers = load_json(READONLY_ROLE_FIXTURE)
        code, output, _ = self.run_command(
            ["--gate", "readonly-role"], answers=answers
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS readonly-role", output)

    def test_readonly_role_fails_on_an_excess_or_a_missing_right(self) -> None:
        for action in (
            "get /secrets",
            "create /pods/exec",
            "get /nodes/proxy",
            "create /serviceaccounts/token",
            "list rbac.authorization.k8s.io/clusterroles",
            "list certificates.k8s.io/certificatesigningrequests",
            "patch apps/deployments",
        ):
            with self.subTest(allowed=action):
                answers = load_json(READONLY_ROLE_FIXTURE)
                answers["access_reviews"]["allowed"].append(action)
                code, output, _ = self.run_command(
                    ["--gate", "readonly-role"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn(f"excluded actions allowed: {action}", output)
        for action in (
            "get /pods/log",
            "watch cilium.io/ciliumendpoints",
            "get metrics.k8s.io/nodes",
        ):
            with self.subTest(refused=action):
                answers = load_json(READONLY_ROLE_FIXTURE)
                answers["access_reviews"]["allowed"].remove(action)
                code, output, _ = self.run_command(
                    ["--gate", "readonly-role"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn(f"read actions refused: {action}", output)

    def test_readonly_role_fails_on_bindings_the_reviews_cannot_see(self) -> None:
        user = {"kind": "User", "name": "alexandria-readonly"}
        cases = (
            (ROLE_BINDINGS, "one", [user], "also named by RoleBinding apps/one"),
            (
                CLUSTER_ROLE_BINDINGS,
                "two",
                [user],
                "also named by ClusterRoleBinding two",
            ),
            (ROLE_BINDINGS, "alexandria-readonly", [user], "also named by RoleBinding"),
            (
                ROLE_BINDINGS,
                "three",
                [{"kind": "Group", "name": "system:authenticated"}],
                "every user is named by RoleBinding apps/three",
            ),
            (
                ROLE_BINDINGS,
                "four",
                [{"kind": "Group", "name": "system:unauthenticated"}],
                "every user is named by RoleBinding apps/four",
            ),
        )
        for path, name, subjects, expected in cases:
            with self.subTest(expected=expected):
                answers = load_json(READONLY_ROLE_FIXTURE)
                answers["requests"][path]["body"]["items"].append(
                    {
                        "metadata": {"name": name, "namespace": "apps"},
                        "subjects": subjects,
                    }
                )
                code, output, _ = self.run_command(
                    ["--gate", "readonly-role"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn(expected, output)

    def test_readonly_role_without_a_decision_is_an_error(self) -> None:
        cluster = mock.Mock()
        cluster.access_review.return_value = self.verify.Response(201, {"status": {}})
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = self.verify.run(["--gate", "readonly-role"], cluster=cluster)
        self.assertEqual(code, 2)
        self.assertIn("ERROR readonly-role", stdout.getvalue())

    def test_kubernetes_adapter_sends_only_get_and_access_reviews(self) -> None:
        cluster = object.__new__(self.verify.KubernetesCluster)
        cluster._api = mock.Mock()
        cluster._api.call_api.return_value = {"status": {"allowed": False}}
        cluster.get("/api/v1/nodes")
        cluster.access_review(
            "alexandria-readonly",
            ("system:authenticated",),
            {"verb": "get", "group": "", "resource": "secrets"},
        )
        sent = [call.args[:2] for call in cluster._api.call_api.call_args_list]
        self.assertEqual(
            sent,
            [
                ("/api/v1/nodes", "GET"),
                (self.verify.SUBJECT_ACCESS_REVIEW_PATH, "POST"),
            ],
        )
        self.assertEqual(
            cluster._api.call_api.call_args.kwargs["body"]["spec"],
            {
                "user": "alexandria-readonly",
                "groups": ["system:authenticated"],
                "resourceAttributes": {
                    "verb": "get",
                    "group": "",
                    "resource": "secrets",
                },
            },
        )
        cluster._api.reset_mock()
        for method, path in (
            ("POST", "/api/v1/namespaces/default/configmaps"),
            ("PUT", self.verify.SUBJECT_ACCESS_REVIEW_PATH),
            ("PATCH", "/api/v1/nodes/one"),
            ("DELETE", "/api/v1/namespaces/default/pods/one"),
            ("POST", self.verify.SUBJECT_ACCESS_REVIEW_PATH),
            ("GET", "/api/v1/namespaces/default/pods/real/exec?command=true"),
            ("GET", "/api/v1/namespaces/default/pods/real/attach"),
            ("GET", "/api/v1/namespaces/default/pods/real/portforward"),
            ("GET", "/api/v1/nodes/real/proxy/healthz"),
            ("GET", "/api/v1/namespaces/default/services/real/proxy/"),
        ):
            with self.subTest(method=method, path=path):
                with self.assertRaises(ValueError):
                    cluster._send(method, path, {})
        with self.assertRaises(ValueError):
            cluster._send("GET", "/api/v1/nodes", {}, {})
        cluster._api.call_api.assert_not_called()
        self.assertEqual(SCRIPT.read_text(encoding="utf-8").count("call_api("), 1)

    def platform_ready_time(self, days_before_expiry: float) -> datetime:
        expiry = self.verify.readonly_certificate_expiry(self.readonly_kubeconfig())
        return expiry - timedelta(days=days_before_expiry)

    def run_readonly_credential(self, answers=None, days_before_expiry=29.0):
        return self.run_command(
            ["--gate", "readonly-credential"],
            answers=load_json(READONLY_CREDENTIAL_FIXTURE)
            if answers is None
            else answers,
            now=self.platform_ready_time(days_before_expiry),
        )

    def test_readonly_credential_passes_on_real_answers(self) -> None:
        code, output, _ = self.run_readonly_credential()
        self.assertEqual(code, 0, output)
        self.assertIn("PASS readonly-credential", output)

    def test_readonly_credential_fails_with_fewer_than_7_days_left(self) -> None:
        code, output, _ = self.run_readonly_credential(days_before_expiry=7)
        self.assertEqual(code, 0, output)
        code, output, _ = self.run_readonly_credential(days_before_expiry=6.99)
        self.assertEqual(code, 1, output)
        self.assertIn("fewer than 7 days", output)
        self.assertIn("scripts/issue-readonly-credential.sh", output)

    def test_readonly_credential_needs_every_refusal_to_be_403(self) -> None:
        for action, method, path, _ in self.recorded_probes():
            for status in (200, 201, 400, 404, 409):
                with self.subTest(action=action, status=status):
                    answers = load_json(READONLY_CREDENTIAL_FIXTURE)
                    answers["requests"][f"{method} {path}"]["status"] = status
                    code, output, _ = self.run_readonly_credential(answers)
                    self.assertEqual(code, 1, output)
                    self.assertIn(f"{action} not refused (HTTP {status})", output)

    def recorded_probes(self):
        """The probes as a recording names them: without a random suffix."""
        return self.verify.readonly_refusal_probes("alexandria-readiness-absent")

    def test_readonly_credential_unanswered_requests_exit_two(self) -> None:
        keys = [f"{method} {path}" for _, method, path, _ in self.recorded_probes()]
        keys.append(f"GET {self.verify.READONLY_LOG_PODS_PATH}")
        keys.append("GET /api/v1/namespaces/kube-system/pods/coredns-a/log?tailLines=1")
        for key in keys:
            for status in (401, 500, 503):
                with self.subTest(key=key, status=status):
                    answers = load_json(READONLY_CREDENTIAL_FIXTURE)
                    answers["requests"][key] = {"status": status, "body": {}}
                    code, output, _ = self.run_readonly_credential(answers)
                    self.assertEqual(code, 2, output)
                    self.assertIn(f"HTTP {status}", output)
            with self.subTest(key=key, unanswered=True):
                answers = load_json(READONLY_CREDENTIAL_FIXTURE)
                del answers["requests"][key]
                code, output, _ = self.run_readonly_credential(answers)
                self.assertEqual(code, 2, output)

    def test_readonly_credential_probes_what_the_ticket_forbids(self) -> None:
        self.assertEqual(
            [action for action, *_ in self.recorded_probes()],
            [
                "get a Secret",
                "create a ConfigMap",
                "delete a ConfigMap",
                "exec",
                "attach",
                "port-forward",
                "Node proxy",
                "create a ServiceAccount token",
                "list ClusterRoles",
                "list CertificateSigningRequests",
            ],
        )
        # Nothing can change: a probe that is not a GET is a server-side dry
        # run or names an object that does not exist, and a delete is both.
        for action, method, path, _ in self.recorded_probes():
            with self.subTest(action=action):
                absent = "/alexandria-readiness-absent" in path
                dry_run = path.endswith("?dryRun=All")
                if method == "DELETE":
                    self.assertTrue(absent and dry_run)
                elif method == "POST":
                    self.assertTrue(dry_run or absent)
                else:
                    self.assertEqual(method, "GET")

    def test_readonly_credential_fails_when_reads_are_refused(self) -> None:
        log = (
            "GET /api/v1/namespaces/kube-system/pods/coredns-a/log?tailLines=1"
        )
        listing = f"GET {self.verify.READONLY_LOG_PODS_PATH}"
        for key, message in (
            (listing, "listing Pods returned HTTP 403"),
            (log, "reading a Pod log returned HTTP 403"),
        ):
            with self.subTest(key=key):
                answers = load_json(READONLY_CREDENTIAL_FIXTURE)
                answers["requests"][key] = {"status": 403, "body": {}}
                code, output, _ = self.run_readonly_credential(answers)
                self.assertEqual(code, 1, output)
                self.assertIn(message, output)
        answers = load_json(READONLY_CREDENTIAL_FIXTURE)
        for pod in answers["requests"][listing]["body"]["items"]:
            pod["status"]["phase"] = "Pending"
        code, output, _ = self.run_readonly_credential(answers)
        self.assertEqual(code, 1, output)
        self.assertIn("no running coredns Pod", output)

    def test_kubernetes_adapter_probe_reports_the_status(self) -> None:
        from kubernetes.client.exceptions import ApiException

        cluster = object.__new__(self.verify.KubernetesCluster)
        cluster._api = mock.Mock()
        name = self.verify.new_absent_name()
        self.assertRegex(name, r"^alexandria-readiness-absent-[0-9a-f]{12}$")
        self.assertNotEqual(name, self.verify.new_absent_name())
        for _, method, path, body in self.verify.readonly_refusal_probes(name):
            with self.subTest(method=method, path=path):
                cluster._api.call_api.side_effect = ApiException(status=403)
                self.assertEqual(cluster.probe(method, path, body).status, 403)
                self.assertEqual(
                    cluster._api.call_api.call_args.args[:2], (path, method)
                )
                if method == "DELETE":
                    self.assertIsNone(cluster._api.call_api.call_args.kwargs["body"])
        cluster._api.call_api.side_effect = ApiException(status=0)
        with self.assertRaises(self.verify.ClusterUnreachable):
            cluster.probe("GET", "/api/v1/nodes")
        cluster._api.reset_mock()
        for method, path in (
            ("POST", "/api/v1/namespaces/default/configmaps"),
            ("DELETE", "/api/v1/namespaces/default/configmaps/real?dryRun=All"),
            ("POST", "/api/v1/namespaces/default/pods/real/exec?command=true"),
        ):
            with self.subTest(refused=path):
                with self.assertRaises(ValueError):
                    cluster.probe(method, path)
        # A probe is refused with another body, without its dry run, with any
        # other query, or for a name without this run's kind of suffix.
        fixed = self.verify.readonly_refusal_probes("alexandria-readiness-absent")
        for _, method, path, body in self.verify.readonly_refusal_probes(name):
            if method == "GET":
                continue
            variants = [
                (method, path, {"spec": {}}),
                (method, path.replace("?dryRun=All", ""), body),
                (method, path + ("&" if "?" in path else "?") + "extra=1", body),
                ("PUT", path, body),
            ]
            if "?dryRun=All" not in path:
                # Without a dry run to drop, that variant is the probe itself.
                variants.remove((method, path, body))
            if body is not None:
                variants.append((method, path, None))
            for variant in variants:
                with self.subTest(variant=variant[:2], body=variant[2]):
                    with self.assertRaises(ValueError):
                        cluster.probe(*variant)
        for _, method, path, body in fixed:
            if method == "GET":
                continue
            with self.subTest(unsuffixed=path):
                with self.assertRaises(ValueError):
                    cluster.probe(method, path, body)
        cluster._api.call_api.assert_not_called()

    def run_with_kubeconfigs(self, arguments, *, readonly: Path, now=None, root=None):
        """Run without an injected cluster, recording which credential loads."""
        answers = self.build_platform_ready_answers()
        loaded: list[tuple[str | None, str | None]] = []
        used: list[tuple[str, str]] = []
        verify = self.verify

        class Cluster(verify.RecordedCluster):
            def __init__(self, kubeconfig=None, context=None):
                super().__init__(answers)
                loaded.append((kubeconfig, context))
                self.name = context

            def _recorded(self, method, path):
                used.append((self.name, path))
                return super()._recorded(method, path)

            def access_review(self, user, groups, attributes):
                used.append((self.name, verify.SUBJECT_ACCESS_REVIEW_PATH))
                return super().access_review(user, groups, attributes)

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(verify, "KubernetesCluster", Cluster), (
            contextlib.redirect_stdout(stdout)
        ), contextlib.redirect_stderr(stderr):
            code = verify.run(
                list(arguments),
                root=root,
                allowlist_path=self.write_allowlist({}),
                now=now,
                readonly_kubeconfig=readonly,
            )
        return code, stdout.getvalue() + stderr.getvalue(), loaded, used

    def test_default_credential_is_read_only_and_admin_gates_say_so(self) -> None:
        readonly = self.readonly_kubeconfig()
        code, output, loaded, used = self.run_with_kubeconfigs(
            ["--gate", "certificates-internal", "--gate", "readonly-role"], readonly=readonly
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(
            loaded,
            [
                (str(readonly), "alexandria-readonly"),
                ("~/.kube/config", "alexandria-talos"),
            ],
        )
        self.assertEqual(
            {name for name, path in used if "/cert-manager/" in path},
            {"alexandria-readonly"},
        )
        self.assertIn("PASS readonly-role: [admin context alexandria-talos] ", output)
        self.assertNotIn("PASS certificates-internal: [", output)

    def root_with_variables(self, **variables: str) -> Path:
        root = self.tmp / "repository"
        (root / "ansible/group_vars/all").mkdir(parents=True, exist_ok=True)
        (root / "ansible/group_vars/all/vars.yml").write_text(
            yaml.safe_dump(variables), encoding="utf-8"
        )
        return root

    def test_admin_context_follows_the_current_platform(self) -> None:
        root = self.root_with_variables(
            cluster_platform="talos",
            kube_context_k3s="k3s-ansible",
            kube_context_talos="alexandria-talos",
        )
        _, output, loaded, _ = self.run_with_kubeconfigs(
            ["--gate", "readonly-role"], readonly=self.readonly_kubeconfig(), root=root
        )
        self.assertEqual(loaded, [("~/.kube/config", "alexandria-talos")], output)
        self.assertIn("[admin context alexandria-talos] ", output)

    def test_missing_platform_or_admin_context_is_an_evaluation_error(self) -> None:
        contexts = {
            "kube_context_k3s": "k3s-ansible",
            "kube_context_talos": "alexandria-talos",
        }
        # An unknown platform stops the whole run, a missing context only the
        # gates that need it.
        for variables, prefix, message in (
            ({**contexts, "cluster_platform": "k8s"}, "ERROR: ", "not 'k8s'"),
            (contexts, "ERROR: ", "cluster_platform must be k3s or talos, not None"),
            (
                {"cluster_platform": "k3s"},
                "ERROR readonly-role",
                "kube_context_k3s is missing",
            ),
            (
                {"cluster_platform": "talos", "kube_context_k3s": "k3s-ansible"},
                "ERROR readonly-role",
                "kube_context_talos is missing",
            ),
        ):
            with self.subTest(variables=variables):
                code, output, loaded, _ = self.run_with_kubeconfigs(
                    ["--gate", "readonly-role"],
                    readonly=self.readonly_kubeconfig(),
                    root=self.root_with_variables(**variables),
                )
                self.assertEqual(code, 2, output)
                self.assertIn(prefix, output)
                self.assertIn(message, output)
                self.assertEqual(loaded, [])

    def test_explicit_flags_apply_to_every_gate_but_readonly_credential(self) -> None:
        readonly = self.readonly_kubeconfig()
        for flags, expected in (
            (["--context", "other"], (None, "other")),
            (["--kubeconfig", "/elsewhere"], ("/elsewhere", None)),
        ):
            with self.subTest(flags=flags):
                code, output, loaded, _ = self.run_with_kubeconfigs(
                    [
                        "--gate", "certificates-internal",
                        "--gate", "readonly-role",
                        "--gate", "readonly-credential",
                        *flags,
                    ],
                    readonly=readonly,
                    now=self.platform_ready_time(29),
                )
                self.assertEqual(code, 0, output)
                self.assertEqual(
                    loaded, [expected, (str(readonly), "alexandria-readonly")]
                )
                self.assertNotIn("[admin context", output)

    def test_missing_or_expired_read_only_file_exits_2_without_admin(self) -> None:
        missing = self.tmp / "missing.config"
        broken = self.tmp / "broken.config"
        broken.write_text("{}", encoding="utf-8")
        for readonly, now in (
            (missing, None),
            (broken, None),
            (self.readonly_kubeconfig(), self.platform_ready_time(0)),
        ):
            with self.subTest(readonly=readonly.name):
                code, output, loaded, _ = self.run_with_kubeconfigs(
                    ["--gate", "certificates-internal", "--gate", "readonly-role"],
                    readonly=readonly,
                    now=now,
                )
                self.assertEqual(code, 2, output)
                self.assertIn("scripts/issue-readonly-credential.sh", output)
                self.assertEqual(loaded, [])
        # Admin gates alone do not run on the admin file without it either.
        code, output, loaded, _ = self.run_with_kubeconfigs(
            ["--gate", "readonly-role"], readonly=missing
        )
        self.assertEqual(code, 2, output)
        self.assertEqual(loaded, [])
        # With flags, only the gate that needs the file errors.
        code, output, _, _ = self.run_with_kubeconfigs(
            ["--gate", "readonly-credential", "--context", "k3s-ansible"],
            readonly=missing,
        )
        self.assertEqual(code, 2, output)
        self.assertIn("ERROR readonly-credential", output)
        self.assertIn("scripts/issue-readonly-credential.sh", output)

    def test_every_gate_that_reads_a_secret_or_a_proxy_is_an_admin_gate(self) -> None:
        requested: list[str] = []
        recorded = self.verify.RecordedCluster._recorded

        def recording(cluster, method, path):
            requested.append(path)
            return recorded(cluster, method, path)

        admin: set[str] = set()
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        for verdict, answers in (
            ("BootstrapReady", passing_answers(now)),
            ("PlatformReady", self.build_platform_ready_answers()),
            ("MouseionOnboardingReady", self.build_mouseion_ready_answers()),
            ("MouseionReady", self.build_mouseion_cluster_ready_answers()),
        ):
            for gate in self.verify.VERDICT_GATES[verdict]:
                if gate == "readonly-credential":
                    continue
                requested.clear()
                with mock.patch.object(
                    self.verify.RecordedCluster, "_recorded", recording
                ):
                    code, output, _ = self.run_command(
                        ["--platform", "k3s", "--gate", gate],
                        answers=answers,
                        root=self.repository_root_with_split_dns_tfvars(f"{verdict}-{gate}"),
                        now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
                    )
                self.assertEqual(code, 0, output)
                if any("/secrets" in path or "/proxy/" in path for path in requested):
                    admin.add(gate)
        # readonly-role reads none: it is admin because it reviews access.
        # mouseion-boundary reads none either: it is admin because it reviews
        # access and sends server-side dry runs. mouseion-active shares those
        # checks. mouseion-release is admin because it creates and deletes probe
        # Pods, and mouseion-bindings because it lists cluster-wide Cilium
        # policies.
        self.assertEqual(
            admin,
            self.verify.ADMIN_GATES
            - {
                "readonly-role",
                "mouseion-boundary",
                "mouseion-active",
                "mouseion-bindings",
                "mouseion-release",
            },
        )

    def test_readonly_role_covers_every_read_of_the_non_admin_gates(self) -> None:
        paths: set[str] = set()
        now = datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc)
        recorded_get = self.verify.RecordedCluster.get

        def recording_get(cluster, path):
            paths.add(path)
            return recorded_get(cluster, path)

        for verdict, answers in (
            ("BootstrapReady", passing_answers(now)),
            ("PlatformReady", self.build_platform_ready_answers()),
            ("MouseionOnboardingReady", self.build_mouseion_ready_answers()),
            ("MouseionReady", self.build_mouseion_cluster_ready_answers()),
        ):
            arguments = ["--platform", "k3s"]
            for gate in self.verify.VERDICT_GATES[verdict]:
                if gate not in self.verify.ADMIN_GATES | {"readonly-credential"}:
                    arguments.extend(["--gate", gate])
            with mock.patch.object(self.verify.RecordedCluster, "get", recording_get):
                code, output, _ = self.run_command(
                    arguments,
                    answers=answers,
                    root=self.repository_root_with_split_dns_tfvars(verdict),
                    now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
                )
            self.assertEqual(code, 0, output)
        self.assertGreater(len(paths), 30)
        for path in sorted(paths - {"/readyz"}):
            parts = path.split("?")[0].strip("/").split("/")
            with self.subTest(path=path):
                self.assertIn(parts[0], ("api", "apis"), "not a resource path")
            group = "" if parts[0] == "api" else parts[1]
            rest = parts[2:] if parts[0] == "api" else parts[3:]
            if rest[0] == "namespaces" and len(rest) > 2:
                rest = rest[2:]
            with self.subTest(path=path):
                self.assertIn((group, rest[0]), self.verify.READONLY_RESOURCES)
                self.assertLessEqual(len(rest), 2, "subresource reads are not granted")

    def build_mouseion_ready_answers(self) -> dict:
        answers = self.build_platform_ready_answers()
        boundary = load_json(MOUSEION_BOUNDARY_FIXTURE)
        # Lists that PlatformReady's gates also read keep their recordings.
        for key, answer in boundary["requests"].items():
            answers["requests"].setdefault(key, answer)
        answers["access_reviews"] = [
            answers["access_reviews"],
            boundary["access_reviews"],
        ]
        bindings = load_json(MOUSEION_BINDINGS_FIXTURE)
        for key, answer in bindings["requests"].items():
            answers["requests"].setdefault(key, answer)
        answers["probe"]["http"]["tls"] = bindings["probe"]["http"]["tls"]
        answers["requests"].update(load_json(MOUSEION_INPUTS_FIXTURE)["requests"])
        release = load_json(MOUSEION_RELEASE_FIXTURE)
        for key, answer in release["requests"].items():
            answers["requests"].setdefault(key, answer)
        answers["probe"]["release"] = release["probe"]["release"]
        return answers

    runs = itertools.count()

    def run_mouseion_ready(self, answers):
        return self.run_command(
            ["--verdict", "MouseionOnboardingReady"],
            answers=answers,
            allowlist=load_json(ALLOWLIST),
            root=self.repository_root_with_split_dns_tfvars(f"mouseion-{next(self.runs)}"),
            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
        )

    def test_mouseion_onboarding_verdict_holds_platform_and_mouseion_gates(
        self,
    ) -> None:
        gates = self.verify.VERDICT_GATES["MouseionOnboardingReady"]
        self.assertEqual(
            gates,
            self.verify.VERDICT_GATES["PlatformReady"]
            + (
                "mouseion-boundary",
                "mouseion-bindings",
                "mouseion-inputs",
                "mouseion-release",
            ),
        )
        code, output, _ = self.run_mouseion_ready(self.build_mouseion_ready_answers())
        self.assertEqual(code, 0, output)
        self.assertIn("MouseionOnboardingReady: granted", output)
        for gate in gates:
            self.assertIn(f"PASS {gate}", output)

        answers = self.build_mouseion_ready_answers()
        answers["requests"][MOUSEION_DRY_RUN_KEY + "privileged"]["status"] = 201
        code, output, _ = self.run_mouseion_ready(answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL mouseion-boundary", output)
        self.assertIn("MouseionOnboardingReady: withheld", output)

    def build_mouseion_cluster_ready_answers(self) -> dict:
        answers = self.build_platform_ready_answers()
        active = load_json(MOUSEION_ACTIVE_FIXTURE)
        for key, answer in active["requests"].items():
            answers["requests"].setdefault(key, copy.deepcopy(answer))
        answers["access_reviews"] = [
            answers["access_reviews"],
            active["access_reviews"],
        ]
        bindings = load_json(MOUSEION_BINDINGS_FIXTURE)
        for key, answer in bindings["requests"].items():
            answers["requests"].setdefault(key, copy.deepcopy(answer))
        answers["probe"]["http"]["tls"] = bindings["probe"]["http"]["tls"]
        answers["requests"].update(
            copy.deepcopy(load_json(MOUSEION_INPUTS_FIXTURE)["requests"])
        )
        deployed = load_json(MOUSEION_DEPLOYED_FIXTURE)
        for key, answer in deployed["requests"].items():
            if "persistentvolumeclaims/" in key:
                answers["requests"][key] = copy.deepcopy(answer)
            else:
                answers["requests"].setdefault(key, copy.deepcopy(answer))
        answers["probe"]["release"] = deployed["probe"]["release"]
        serving = load_json(MOUSEION_SERVING_FIXTURE)
        merge_mapping(answers["probe"], serving["probe"])
        return answers

    def run_mouseion_cluster_ready(self, answers, allowlist=None):
        return self.run_command(
            ["--verdict", "MouseionReady"],
            answers=answers,
            allowlist=(
                {"BootstrapReady": {}, "PlatformReady": {}, "MouseionReady": {}}
                if allowlist is None
                else allowlist
            ),
            root=self.repository_root_with_split_dns_tfvars(
                f"mouseion-ready-{next(self.runs)}"
            ),
            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
        )

    def test_mouseion_ready_verdict_holds_platform_and_mouseion_gates(self) -> None:
        gates = self.verify.VERDICT_GATES["MouseionReady"]
        self.assertEqual(
            gates,
            self.verify.VERDICT_GATES["PlatformReady"]
            + (
                "mouseion-bindings",
                "mouseion-inputs",
                "mouseion-active",
                "mouseion-deployed",
                "mouseion-serving",
            ),
        )
        self.assertNotIn("mouseion-release", gates)
        self.assertIn("MouseionReady", self.verify.PREREQUISITE_VERDICTS)
        self.assertEqual(
            self.verify.PREREQUISITE_VERDICTS["MouseionReady"], ("PlatformReady",)
        )
        code, output, _ = self.run_mouseion_cluster_ready(
            self.build_mouseion_cluster_ready_answers()
        )
        self.assertEqual(code, 0, output)
        self.assertIn("MouseionReady: granted", output)
        for gate in gates:
            self.assertIn(f"PASS {gate}", output)

        answers = self.build_mouseion_cluster_ready_answers()
        answers["requests"]["GET /api/v1/namespaces/mouseion"]["body"]["metadata"][
            "labels"
        ]["alexandria.io/lifecycle"] = "admitted"
        code, output, _ = self.run_mouseion_cluster_ready(answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL mouseion-active", output)
        self.assertIn("MouseionReady: withheld", output)

    def test_mouseion_ready_is_withheld_by_exactly_the_three_new_gates_before_the_move(
        self,
    ) -> None:
        answers = self.build_mouseion_ready_answers()
        answers["requests"][MOUSEION_APPLICATION_KEY] = {"status": 404, "body": {}}
        answers["requests"][MOUSEION_PODS_KEY] = {
            "status": 200,
            "body": {"items": []},
        }
        serving = load_json(MOUSEION_SERVING_FIXTURE)
        serving["probe"]["http"]["https_requests"][MOUSEION_LOGIN_KEY] = {
            "status": 404,
            "body": "",
        }
        merge_mapping(answers["probe"], serving["probe"])
        code, output, _ = self.run_command(
            ["--verdict", "MouseionReady"],
            answers=answers,
            allowlist=load_json(ALLOWLIST),
            root=self.repository_root_with_split_dns_tfvars(
                f"mouseion-ready-before-move-{next(self.runs)}"
            ),
            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(code, 1, output)
        self.assertIn("MouseionReady: withheld", output)
        failures = [line for line in output.splitlines() if line.startswith("FAIL ")]
        self.assertEqual(len(failures), 3, output)
        self.assertEqual(
            [line.split(":", 1)[0] for line in failures],
            ["FAIL mouseion-active", "FAIL mouseion-deployed", "FAIL mouseion-serving"],
        )
        for line in failures:
            self.assertIn(f"[allowlisted: {MOUSEION_READINESS_ISSUE}]", line)

    def test_a_platform_allowlist_entry_withholds_every_mouseion_verdict(
        self,
    ) -> None:
        allowlist = {
            "PlatformReady": {
                "store-mouseion": "https://github.com/justin-hayes/x/issues/1"
            }
        }
        for verdict, answers in (
            ("PlatformReady", self.build_platform_ready_answers()),
            ("MouseionOnboardingReady", self.build_mouseion_ready_answers()),
            ("MouseionReady", self.build_mouseion_cluster_ready_answers()),
        ):
            with self.subTest(verdict):
                code, output, _ = self.run_command(
                    ["--verdict", verdict],
                    answers=answers,
                    allowlist=allowlist,
                    root=self.repository_root_with_split_dns_tfvars(
                        f"mouseion-{next(self.runs)}"
                    ),
                    now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
                )
                self.assertEqual(code, 1, output)
                self.assertIn(
                    "FAIL store-mouseion: passing gate is still allowlisted", output
                )
                self.assertIn(f"{verdict}: withheld (stale allowlist)", output)

    def run_mouseion_inputs(self, answers, now=None):
        return self.run_command(
            ["--gate", "mouseion-inputs"],
            answers=answers,
            now=now or datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
        )

    def test_mouseion_inputs_passes_with_pending_claims(self) -> None:
        code, output, _ = self.run_mouseion_inputs(
            load_json(MOUSEION_INPUTS_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-inputs", output)
        self.assertNotIn("mouseion-inputs", self.verify.ADMIN_GATES)

    def test_mouseion_inputs_fails_on_a_wrong_secret_or_claim(self) -> None:
        def secret(answers):
            return answers["requests"][MOUSEION_DATABASE_SECRET_KEY]["body"]

        def claim(answers):
            return answers["requests"][MOUSEION_STANZA_CLAIM_KEY]["body"]["spec"]

        cases = (
            (
                "mouseion-database is not Ready",
                lambda a: secret(a)["status"]["conditions"][0].update(status="False"),
            ),
            (
                "mouseion-database has no valid refreshTime",
                lambda a: secret(a)["status"].pop("refreshTime"),
            ),
            (
                "mouseion-database last synced more than 2 hours ago",
                lambda a: secret(a)["status"].update(
                    refreshTime="2026-12-25T10:00:00Z"
                ),
            ),
            (
                "mouseion-database refreshTime is in the future",
                lambda a: secret(a)["status"].update(
                    refreshTime="2026-12-25T13:00:00Z"
                ),
            ),
            (
                "ExternalSecret mouseion/mouseion-database missing",
                lambda a: a["requests"].update(
                    {MOUSEION_DATABASE_SECRET_KEY: {"status": 404, "body": {}}}
                ),
            ),
            (
                "ExternalSecret mouseion/mouseion-llm missing",
                lambda a: a["requests"].update(
                    {MOUSEION_LLM_SECRET_KEY: {"status": 404, "body": {}}}
                ),
            ),
            (
                "mouseion-stanza does not request 10Gi",
                lambda a: claim(a)["resources"]["requests"].update(storage="5Gi"),
            ),
            (
                "mouseion-stanza is not of class local-path",
                lambda a: claim(a).update(storageClassName="standard"),
            ),
            (
                "mouseion-stanza is not ReadWriteOnce only",
                lambda a: claim(a).update(accessModes=["ReadWriteMany"]),
            ),
            (
                "PersistentVolumeClaim mouseion/mouseion-stanza missing",
                lambda a: a["requests"].update(
                    {MOUSEION_STANZA_CLAIM_KEY: {"status": 404, "body": {}}}
                ),
            ),
        )
        for expected, mutate in cases:
            with self.subTest(expected=expected):
                answers = load_json(MOUSEION_INPUTS_FIXTURE)
                mutate(answers)
                code, output, _ = self.run_mouseion_inputs(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-inputs", output)
                self.assertIn(expected, output)

    def test_mouseion_inputs_refuses_a_lost_or_deleted_claim(self) -> None:
        for field, value, message in (
            ("status", {"phase": "Lost"}, "mouseion-stanza is Lost"),
            (
                "metadata",
                {"deletionTimestamp": "2026-12-25T12:00:00Z"},
                "mouseion-stanza is being deleted",
            ),
        ):
            with self.subTest(message):
                answers = load_json(MOUSEION_INPUTS_FIXTURE)
                claim = answers["requests"][MOUSEION_STANZA_CLAIM_KEY]["body"]
                claim.setdefault(field, {}).update(value)
                code, output, _ = self.run_mouseion_inputs(answers)
                self.assertEqual(code, 1, output)
                self.assertIn(message, output)

    def test_mouseion_inputs_error_answer_exits_two(self) -> None:
        for key, status in (
            (MOUSEION_DATABASE_SECRET_KEY, 403),
            (MOUSEION_STANZA_CLAIM_KEY, 403),
            (MOUSEION_STANZA_CLAIM_KEY, 500),
        ):
            with self.subTest(key=key, status=status):
                answers = load_json(MOUSEION_INPUTS_FIXTURE)
                answers["requests"][key] = {"status": status, "body": {}}
                code, output, _ = self.run_mouseion_inputs(answers)
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR mouseion-inputs", output)

    def test_mouseion_inputs_malformed_claim_exits_two(self) -> None:
        for spec in (None, {}, {"resources": None}, {"resources": {}}):
            with self.subTest(spec=spec):
                answers = load_json(MOUSEION_INPUTS_FIXTURE)
                answers["requests"][MOUSEION_STANZA_CLAIM_KEY]["body"]["spec"] = spec
                code, output, _ = self.run_mouseion_inputs(answers)
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR mouseion-inputs", output)

    def run_mouseion_release(self, answers, **limits):
        """Run the gate and return the exit code, output and Pod requests."""
        calls = []
        probe = self.verify.RecordedCluster.probe

        def recording(cluster, method, path, body=None):
            calls.append((method, path, body))
            return probe(cluster, method, path, body)

        patches = {"MOUSEION_POLL_SECONDS": 0, **limits}
        with mock.patch.multiple(self.verify, **patches), mock.patch.object(
            self.verify.RecordedCluster, "probe", recording
        ):
            code, output, _ = self.run_command(
                ["--gate", "mouseion-release"], answers=answers
            )
        return code, output, calls

    def pull_answers(self, *nodes):
        """The fixture with these changes to the listed Pods."""
        answers = load_json(MOUSEION_RELEASE_FIXTURE)
        items = answers["requests"][MOUSEION_PULL_LIST_KEY][0]["body"]["items"]
        for index, change in nodes:
            for key, value in change.items():
                items[index][key].update(value)
        return answers

    def assert_pull_probes_removed(self, calls) -> None:
        created = [b["metadata"]["name"] for m, _, b in calls if m == "POST"]
        deleted = {p.rsplit("/", 1)[1]: b for m, p, b in calls if m == "DELETE"}
        self.assertLessEqual(set(created), set(deleted))
        for body in deleted.values():
            self.assertRegex(body["preconditions"]["uid"], r"^[0-9a-f-]{36}$")
        confirmed = {p.rsplit("/", 1)[1] for m, p, _ in calls if m == "GET"}
        self.assertLessEqual(set(created), confirmed)

    def test_mouseion_release_pulls_every_image_on_every_node(self) -> None:
        code, output, calls = self.run_mouseion_release(
            load_json(MOUSEION_RELEASE_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-release", output)
        self.assertIn("mouseion-release", self.verify.ADMIN_GATES)
        self.assert_pull_probes_removed(calls)
        for method, path, body in calls:
            self.verify.check_kubernetes_request(method, path, body)
        pods = [body for method, _, body in calls if method == "POST"]
        self.assertEqual(
            [pod["spec"]["nodeName"] for pod in pods], ["node01", "node02", "node03"]
        )
        self.assertEqual(len({pod["metadata"]["name"] for pod in pods}), 3)
        uids = [b["preconditions"]["uid"] for m, _, b in calls if m == "DELETE"]
        self.assertEqual(len(set(uids)), 3)
        for pod in pods:
            name = pod["metadata"]["name"]
            self.assertRegex(name, r"^alexandria-readiness-absent-[0-9a-f]{12}$")
            spec = pod["spec"]
            self.assertNotIn("imagePullSecrets", spec)
            self.assertEqual(spec["serviceAccountName"], "mouseion")
            self.assertEqual(spec["restartPolicy"], "Never")
            self.assertEqual(
                spec["securityContext"],
                {
                    "runAsNonRoot": True,
                    "runAsUser": 65535,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
            )
            [container] = spec["containers"]
            self.assertEqual(container["image"], self.verify.MOUSEION_PROBE_IMAGE)
            self.assertEqual(container["command"], ["/pause"])
            self.assertEqual(
                container["securityContext"],
                {
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                },
            )
            # The kubelet reports a failed pull only for a mounted volume.
            self.assertEqual(
                container["volumeMounts"],
                [
                    {"name": image, "mountPath": f"/pull/{image}", "readOnly": True}
                    for image in ("web", "nlp", "dictionary")
                ],
            )
            images = {v["name"]: v["image"] for v in spec["volumes"]}
            self.assertEqual(set(images), {"web", "nlp", "dictionary"})
            for image, volume in images.items():
                self.assertEqual(volume["pullPolicy"], "Always")
                self.assertRegex(
                    volume["reference"],
                    f"^ghcr.io/justin-hayes/mouseion/{image}@sha256:[0-9a-f]{{64}}$",
                )

    def test_mouseion_release_retries_until_every_pod_runs(self) -> None:
        answers = load_json(MOUSEION_RELEASE_FIXTURE)
        listed = answers["requests"][MOUSEION_PULL_LIST_KEY]
        first = json.loads(json.dumps(listed[0]))
        waiting = {"waiting": {"reason": "ErrImagePull"}}
        first["body"]["items"][0]["status"] = {
            "phase": "Pending",
            "containerStatuses": [{"state": waiting}],
        }
        first["body"]["items"][1]["status"] = {"phase": "Pending"}
        listed.insert(0, first)
        code, output, _ = self.run_mouseion_release(answers)
        self.assertEqual(code, 0, output)

    def test_mouseion_release_fails_when_a_node_cannot_pull(self) -> None:
        def waiting(reason):
            return {
                "status": {
                    "phase": "Pending",
                    "containerStatuses": [{"state": {"waiting": {"reason": reason}}}],
                }
            }

        deadline = {"MOUSEION_PULL_SECONDS": 0}
        for answers, message, limits in (
            # The other Nodes run; this one is retried until the deadline.
            (
                self.pull_answers((1, waiting("ImagePullBackOff"))),
                "Node node02: ImagePullBackOff, not Running in time",
                deadline,
            ),
            (
                self.pull_answers((2, {"status": {"phase": "Failed"}})),
                "Node node03: Pod Failed",
                {},
            ),
            (
                self.pull_answers((0, waiting("InvalidImageName"))),
                "Node node01: InvalidImageName",
                {},
            ),
            (
                self.pull_answers((0, waiting("ContainerCreating"))),
                "Node node01: not Running in time",
                deadline,
            ),
        ):
            with self.subTest(message=message):
                code, output, calls = self.run_mouseion_release(answers, **limits)
                self.assertEqual(code, 1, output)
                self.assertIn(message, output)
                self.assertNotIn("Node node0" + ("2" if "node01" in message else "1"), output)
                self.assert_pull_probes_removed(calls)

    def test_mouseion_release_fails_when_a_pod_is_not_the_probe(self) -> None:
        def volume(pod):
            pod["spec"]["volumes"][1]["image"]["reference"] = "ghcr.io/other/nlp:latest"

        changes = {
            "volumes": volume,
            "nodeName": lambda pod: pod["spec"].update(nodeName="node01"),
            "serviceAccountName": lambda pod: pod["spec"].update(
                serviceAccountName="other"
            ),
            "securityContext": lambda pod: pod["spec"].update(securityContext={}),
            "containers": lambda pod: pod["spec"]["containers"].append({}),
            "volumeMounts": lambda pod: pod["spec"]["containers"][0][
                "volumeMounts"
            ][0].update(readOnly=False),
            "image pull Secret": lambda pod: pod["spec"].update(
                imagePullSecrets=[{"name": "registry"}]
            ),
            "identity": lambda pod: pod["metadata"].update(
                uid="ffffffff-ffff-4fff-8fff-ffffffffffff"
            ),
            "probe label": lambda pod: pod["metadata"].update(labels={}),
        }
        for message, change in changes.items():
            for source in ("created", "listed"):
                with self.subTest(message=message, source=source):
                    answers = load_json(MOUSEION_RELEASE_FIXTURE)
                    requests = answers["requests"]
                    if source == "created":
                        # A changed UID in the answer is the identity.
                        if message == "identity":
                            continue
                        pod = requests[MOUSEION_PULL_CREATE_KEY][1]["body"]
                    else:
                        pod = requests[MOUSEION_PULL_LIST_KEY][0]["body"]["items"][1]
                    change(pod)
                    code, output, calls = self.run_mouseion_release(answers)
                    self.assertEqual(code, 1, output)
                    self.assertIn("Node node02: Pod", output)
                    self.assertIn(message, output)
                    self.assert_pull_probes_removed(calls)

    def test_mouseion_release_never_deletes_a_pod_it_did_not_create(self) -> None:
        answers = load_json(MOUSEION_RELEASE_FIXTURE)
        answers["requests"][MOUSEION_PULL_CREATE_KEY][1] = {"status": 409, "body": {}}
        code, output, calls = self.run_mouseion_release(answers)
        self.assertEqual(code, 1, output)
        self.assertIn("Node node02: Pod name already exists (HTTP 409)", output)
        first, second = [b["metadata"]["name"] for m, _, b in calls if m == "POST"]
        self.assertEqual(
            [p for m, p, _ in calls if m == "DELETE"], [f"{MOUSEION_PODS}/{first}"]
        )
        self.assertNotIn(second, output)

    def test_mouseion_release_classifies_a_refused_pod(self) -> None:
        for status, message, cause in (
            (403, "pods is forbidden: violates PodSecurity", "Pod Security"),
            (403, "exceeded quota: mouseion", "ResourceQuota"),
            (
                403,
                "maximum cpu usage per Container is 4",
                "LimitRange container CPU maximum",
            ),
            (403, "maximum memory usage per Container is 8Gi", "LimitRange"),
            (422, "Pod is invalid", "validation"),
        ):
            with self.subTest(cause=cause):
                answers = load_json(MOUSEION_RELEASE_FIXTURE)
                answers["requests"][MOUSEION_PULL_CREATE_KEY][1] = {
                    "status": status,
                    "body": {"message": message + " private detail"},
                }
                code, output, calls = self.run_mouseion_release(answers)
                self.assertEqual(code, 1, output)
                self.assertIn(f"Node node02: Pod refused by {cause} (HTTP", output)
                self.assertNotIn("private detail", output)
                self.assertEqual(
                    [m for m, _, _ in calls if m != "GET"], ["POST", "POST", "DELETE"]
                )

    def test_mouseion_release_fails_when_removal_is_not_clean(self) -> None:
        def answer(key, value):
            answers = load_json(MOUSEION_RELEASE_FIXTURE)
            answers["requests"][key] = value
            return answers

        remains = answer(MOUSEION_PULL_GET_KEY, {"status": 200, "body": {}})
        refused = answer(MOUSEION_PULL_DELETE_KEY, {"status": 409, "body": {}})
        relabelled = answer(
            MOUSEION_PULL_DELETE_KEY, {"status": 200, "body": {"metadata": {}}}
        )
        # A Pod whose label went is not listed any more.
        unlisted = answer(MOUSEION_PULL_DELETE_KEY, relabelled["requests"][MOUSEION_PULL_DELETE_KEY])
        del unlisted["requests"][MOUSEION_PULL_LIST_KEY][0]["body"]["items"][1]
        for answers, message, limits in (
            (remains, "probe Pods may remain", {"MOUSEION_REMOVAL_SECONDS": 0}),
            (refused, "returned HTTP 409", {}),
            (relabelled, "lost its label", {}),
            (unlisted, "lost its label", {"MOUSEION_PULL_SECONDS": 0}),
        ):
            with self.subTest(message=message):
                code, output, _ = self.run_mouseion_release(answers, **limits)
                self.assertEqual(code, 1, output)
                self.assertIn(message, output)

    def test_mouseion_release_fails_while_anything_is_deployed(self) -> None:
        def application(a):
            a["requests"]["GET /apis/argoproj.io/v1alpha1/applications"]["body"][
                "items"
            ][0]["spec"]["project"] = "mouseion"

        deployments = "GET /apis/apps/v1/namespaces/mouseion/deployments"
        account = "GET /api/v1/namespaces/mouseion/serviceaccounts/mouseion"
        for change, message in (
            (application, "Applications use the mouseion project"),
            (
                lambda a: a["requests"][deployments]["body"].update(
                    items=[{"metadata": {"name": "web"}}]
                ),
                "Deployments exist in mouseion: web",
            ),
            (
                lambda a: a["requests"][account]["body"].update(
                    imagePullSecrets=[{"name": "registry"}]
                ),
                "names an image pull Secret",
            ),
            (
                lambda a: a["requests"].update({account: {"status": 404, "body": {}}}),
                "ServiceAccount mouseion not found",
            ),
            (
                lambda a: a["requests"][ROOT_KEY]["body"]["status"]["sync"].update(
                    status="OutOfSync"
                ),
                "root Application is not Synced",
            ),
        ):
            with self.subTest(message=message):
                answers = load_json(MOUSEION_RELEASE_FIXTURE)
                change(answers)
                code, output, calls = self.run_mouseion_release(answers)
                self.assertEqual(code, 1, output)
                self.assertIn(message, output)
                self.assertEqual([m for m, _, _ in calls if m != "GET"], [])

    def test_mouseion_release_creates_no_pod_without_valid_digests(self) -> None:
        def answer(change):
            answers = load_json(MOUSEION_RELEASE_FIXTURE)
            [entry] = answers["probe"]["release"].values()
            change(entry)
            return answers

        for answers, message in (
            (
                answer(lambda e: e.update(body=e["body"].replace("sha256:e4", "v2"))),
                "no sha256 digest for web",
            ),
            (answer(lambda e: e.update(body="- chart")), "no sha256 digest for chart"),
            (
                answer(lambda e: e.update(body=e["body"].replace("2.1.0", "latest"))),
                "no version for chart",
            ),
            (answer(lambda e: e.update(body="{")), "is not YAML"),
            (answer(lambda e: e.update(status=404)), "is not in alexandria-platform"),
        ):
            with self.subTest(message=message):
                code, output, calls = self.run_mouseion_release(answers)
                self.assertEqual(code, 1, output)
                self.assertIn(message, output)
                self.assertEqual(calls, [])

    def test_mouseion_release_error_answer_exits_two(self) -> None:
        def answer(change):
            answers = load_json(MOUSEION_RELEASE_FIXTURE)
            change(answers)
            return answers

        def status(key, code):
            return lambda a: a["requests"][key].update(status=code)

        def created(entry):
            return lambda a: a["requests"][MOUSEION_PULL_CREATE_KEY].__setitem__(
                1, entry
            )

        forbidden = {
            "status": 403,
            "body": {"message": 'User "admin" cannot create resource "pods"'},
        }
        for answers in (
            answer(status("GET /api/v1/nodes", 403)),
            answer(status(ROOT_KEY, 500)),
            answer(lambda a: a["probe"].pop("release")),
            answer(lambda a: [e.pop("status") for e in a["probe"]["release"].values()]),
            answer(
                lambda a: [e.update(status="200") for e in a["probe"]["release"].values()]
            ),
            answer(created(forbidden)),
            answer(created({"status": 401, "body": {}})),
            answer(created({"status": 403, "body": {}})),
            answer(created({"status": 500, "body": {}})),
            answer(created({"status": 201, "body": {}})),
            answer(
                lambda a: a["requests"][MOUSEION_PULL_LIST_KEY][0].update(status=401)
            ),
        ):
            code, output, calls = self.run_mouseion_release(answers)
            self.assertEqual(code, 2, output)
            self.assertIn("ERROR mouseion-release", output)
            created_names = [b["metadata"]["name"] for m, _, b in calls if m == "POST"]
            deleted = [p.rsplit("/", 1)[1] for m, p, _ in calls if m == "DELETE"]
            self.assertLessEqual(set(deleted), set(created_names))
            if created_names:
                self.assertEqual(calls[-1][0], "GET")

    def test_mouseion_release_report_names_the_release_probed(self) -> None:
        with mock.patch.object(self.verify, "MOUSEION_POLL_SECONDS", 0):
            code, output, _ = self.run_command(
                ["--gate", "mouseion-release"],
                answers=load_json(MOUSEION_RELEASE_FIXTURE),
                report=self.tmp / "report",
            )
        self.assertEqual(code, 0, output)
        [report] = (self.tmp / "report").iterdir()
        text = report.read_text(encoding="utf-8")
        for expected in (
            "- Mouseion release probed: alexandria-platform "
            "93ea104cd3d0822211ce684bd0d913f62076842b; chart 2.1.0 sha256:bc3ed4",
            "web sha256:e42e3c",
            "nlp sha256:0382d1",
            "dictionary 14-2026-10-30 sha256:0e80d9",
        ):
            self.assertIn(expected, text)

    def run_mouseion_active(self, answers):
        return self.run_command(["--gate", "mouseion-active"], answers=answers)

    def test_mouseion_active_passes(self) -> None:
        code, output, _ = self.run_mouseion_active(
            load_json(MOUSEION_ACTIVE_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-active", output)
        self.assertIn("active with Gateway access", output)
        self.assertIn("mouseion-active", self.verify.ADMIN_GATES)

    def test_mouseion_active_fails_when_a_guardrail_is_wrong(self) -> None:
        base = "GET /api/v1/namespaces/mouseion"

        def labels(answers):
            return answers["requests"][base]["body"]["metadata"]["labels"]

        cases = {
            "lifecycle admitted": (
                lambda a: labels(a).update({"alexandria.io/lifecycle": "admitted"}),
                "alexandria.io/lifecycle",
            ),
            "gateway access missing": (
                lambda a: labels(a).pop("alexandria.io/gateway-access"),
                "alexandria.io/gateway-access",
            ),
            "gateway access false": (
                lambda a: labels(a).update({"alexandria.io/gateway-access": "false"}),
                "alexandria.io/gateway-access",
            ),
            "privileged admitted": (
                lambda a: a["requests"][MOUSEION_DRY_RUN_KEY + "privileged"].update(
                    status=201, body={}
                ),
                "privileged Pod",
            ),
            "access allowed": (
                lambda a: a["access_reviews"]["allowed"].append("get /pods/log"),
                "get /pods/log in mouseion",
            ),
        }
        for name, (change, message) in cases.items():
            with self.subTest(name):
                answers = load_json(MOUSEION_ACTIVE_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_active(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-active", output)
                self.assertIn(message, output)

    def test_mouseion_active_error_answer_exits_two(self) -> None:
        answers = load_json(MOUSEION_ACTIVE_FIXTURE)
        answers["requests"]["GET /api/v1/namespaces/mouseion"] = {
            "status": 500,
            "body": {},
        }
        code, output, _ = self.run_mouseion_active(answers)
        self.assertEqual(code, 2, output)
        self.assertIn("ERROR mouseion-active", output)

    def run_mouseion_deployed(self, answers):
        return self.run_command(["--gate", "mouseion-deployed"], answers=answers)

    def test_mouseion_deployed_passes(self) -> None:
        code, output, _ = self.run_mouseion_deployed(
            load_json(MOUSEION_DEPLOYED_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-deployed", output)
        self.assertIn("Synced and Healthy", output)
        self.assertIn("observed digests", output)
        self.assertIn("pinned dictionary image read-only", output)
        self.assertNotIn("mouseion-deployed", self.verify.ADMIN_GATES)

    def test_mouseion_deployed_fails_on_application_or_claims(self) -> None:
        def application(answers):
            return answers["requests"][MOUSEION_APPLICATION_KEY]["body"]

        def claim(answers, key=MOUSEION_STANZA_CLAIM_KEY):
            return answers["requests"][key]["body"]["status"]

        cases = (
            (
                "Application argocd/mouseion not found",
                lambda a: a["requests"].update(
                    {MOUSEION_APPLICATION_KEY: {"status": 404, "body": {}}}
                ),
            ),
            (
                "Application mouseion is not of project mouseion",
                lambda a: application(a)["spec"].update(project="platform"),
            ),
            (
                "Application mouseion is not Synced",
                lambda a: application(a)["status"]["sync"].update(status="OutOfSync"),
            ),
            (
                "Application mouseion is not Healthy",
                lambda a: application(a)["status"]["health"].update(status="Degraded"),
            ),
            (
                "PersistentVolumeClaim mouseion/mouseion-stanza is not Bound",
                lambda a: claim(a).update(phase="Pending"),
            ),
            (
                "PersistentVolumeClaim mouseion/mouseion-huggingface is not Bound",
                lambda a: claim(a, MOUSEION_HUGGINGFACE_CLAIM_KEY).update(
                    phase="Pending"
                ),
            ),
            (
                "PersistentVolumeClaim mouseion/mouseion-stanza missing",
                lambda a: a["requests"].update(
                    {MOUSEION_STANZA_CLAIM_KEY: {"status": 404, "body": {}}}
                ),
            ),
            (
                "PersistentVolumeClaim mouseion/mouseion-huggingface missing",
                lambda a: a["requests"].update(
                    {MOUSEION_HUGGINGFACE_CLAIM_KEY: {"status": 404, "body": {}}}
                ),
            ),
        )
        for message, change in cases:
            with self.subTest(message=message):
                answers = load_json(MOUSEION_DEPLOYED_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_deployed(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-deployed", output)
                self.assertIn(message, output)

    def test_mouseion_deployed_fails_on_wrong_or_missing_images(self) -> None:
        def pod(answers, component):
            return next(
                pod
                for pod in answers["requests"][MOUSEION_PODS_KEY]["body"]["items"]
                if pod["metadata"]["labels"]["app.kubernetes.io/component"] == component
            )

        def web_volume(answers):
            return next(
                volume
                for volume in pod(answers, "web")["spec"]["volumes"]
                if volume["name"] == "dictionary"
            )

        def web_mount(answers):
            return next(
                mount
                for mount in pod(answers, "web")["spec"]["containers"][0][
                    "volumeMounts"
                ]
                if mount["name"] == "dictionary"
            )

        wrong = "ghcr.io/justin-hayes/mouseion/web@sha256:" + "a" * 64
        wrong_nlp = "ghcr.io/justin-hayes/mouseion/nlp@sha256:" + "b" * 64
        wrong_dictionary = (
            "ghcr.io/justin-hayes/mouseion/dictionary@sha256:" + "c" * 64
        )
        cases = (
            (
                "web digest",
                lambda a: pod(a, "web")["spec"]["containers"][0].update(image=wrong),
                "does not run the pinned web image",
            ),
            (
                "web image missing",
                lambda a: pod(a, "web")["spec"]["containers"][0].pop("image"),
                "container web has no image",
            ),
            (
                "web containers missing",
                lambda a: pod(a, "web")["spec"].update(containers=[]),
                "has no containers",
            ),
            (
                "nlp init digest",
                lambda a: pod(a, "nlp")["spec"]["initContainers"][0].update(
                    image=wrong_nlp
                ),
                "initContainer provision does not run the pinned nlp image",
            ),
            (
                "nlp digest",
                lambda a: pod(a, "nlp")["spec"]["containers"][0].update(
                    image=wrong_nlp
                ),
                "container nlp does not run the pinned nlp image",
            ),
            (
                "dictionary digest",
                lambda a: web_volume(a)["image"].update(reference=wrong_dictionary),
                "does not use the pinned dictionary image",
            ),
            (
                "second unpinned image volume",
                lambda a: pod(a, "web")["spec"]["volumes"].append(
                    {
                        "name": "extra",
                        "image": {
                            "reference": wrong_dictionary,
                            "pullPolicy": "IfNotPresent",
                        },
                    }
                ),
                "image volume does not use the pinned dictionary image",
            ),
            (
                "dictionary volume missing",
                lambda a: pod(a, "web")["spec"].update(
                    volumes=[
                        volume
                        for volume in pod(a, "web")["spec"]["volumes"]
                        if volume["name"] != "dictionary"
                    ]
                ),
                "has no image volume",
            ),
            (
                "dictionary reference missing",
                lambda a: web_volume(a)["image"].pop("reference"),
                "image volume without a reference",
            ),
            (
                "dictionary volume name missing",
                lambda a: web_volume(a).pop("name"),
                "image volume without a name",
            ),
            (
                "dictionary unmounted",
                lambda a: pod(a, "web")["spec"]["containers"][0].pop("volumeMounts"),
                "does not mount dictionary volume dictionary",
            ),
            (
                "dictionary mounted read-write",
                lambda a: web_mount(a).update(readOnly=False),
                "mounts dictionary volume dictionary read-write",
            ),
            (
                "dictionary mountPath missing",
                lambda a: web_mount(a).pop("mountPath"),
                "mounts dictionary volume dictionary without a mountPath",
            ),
            (
                "dictionary mountPath empty",
                lambda a: web_mount(a).update(mountPath=""),
                "mounts dictionary volume dictionary without a mountPath",
            ),
            (
                "web pod missing",
                lambda a: pod(a, "web")["status"].update(phase="Pending"),
                "no Running web Pod in mouseion",
            ),
            (
                "nlp pod missing",
                lambda a: a["requests"][MOUSEION_PODS_KEY]["body"].update(
                    items=[
                        item
                        for item in a["requests"][MOUSEION_PODS_KEY]["body"]["items"]
                        if item["metadata"]["labels"]["app.kubernetes.io/component"]
                        != "nlp"
                    ]
                ),
                "no Running nlp Pod in mouseion",
            ),
        )
        for name, change, message in cases:
            with self.subTest(name):
                answers = load_json(MOUSEION_DEPLOYED_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_deployed(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-deployed", output)
                self.assertIn(message, output)

    def test_mouseion_deployed_checks_observed_container_statuses(self) -> None:
        def pod(answers, component):
            return next(
                pod
                for pod in answers["requests"][MOUSEION_PODS_KEY]["body"]["items"]
                if pod["metadata"]["labels"]["app.kubernetes.io/component"] == component
            )

        def status(answers, component, key, index=0):
            return pod(answers, component)["status"][key][index]

        wrong_web = "ghcr.io/justin-hayes/mouseion/web@sha256:" + "d" * 64
        wrong_nlp = "ghcr.io/justin-hayes/mouseion/nlp@sha256:" + "e" * 64
        digest_mismatch = "observed imageID does not match the pinned digest"
        cases = (
            (
                "web observed imageID wrong",
                lambda a: status(a, "web", "containerStatuses").update(
                    imageID=wrong_web
                ),
                digest_mismatch,
            ),
            (
                "nlp observed imageID wrong",
                lambda a: status(a, "nlp", "containerStatuses").update(
                    imageID=wrong_nlp
                ),
                digest_mismatch,
            ),
            (
                "nlp init observed imageID wrong",
                lambda a: status(a, "nlp", "initContainerStatuses").update(
                    imageID=wrong_nlp
                ),
                digest_mismatch,
            ),
            (
                "web observed imageID missing",
                lambda a: status(a, "web", "containerStatuses").pop("imageID"),
                "container web has no observed imageID",
            ),
            (
                "web containerStatus missing",
                lambda a: pod(a, "web")["status"].pop("containerStatuses"),
                "container web has no containerStatuses entry",
            ),
            (
                "nlp containerStatus missing",
                lambda a: pod(a, "nlp")["status"].update(containerStatuses=[]),
                "container nlp has no containerStatuses entry",
            ),
            (
                "nlp initContainerStatus missing",
                lambda a: pod(a, "nlp")["status"].pop("initContainerStatuses"),
                "initContainer provision has no initContainerStatuses entry",
            ),
            (
                "web container waiting",
                lambda a: status(a, "web", "containerStatuses").update(
                    state={"waiting": {"reason": "CrashLoopBackOff"}}
                ),
                "container web is not running",
            ),
            (
                "web container terminated",
                lambda a: status(a, "web", "containerStatuses").update(
                    state={"terminated": {"exitCode": 0}}
                ),
                "container web is not running",
            ),
            (
                "nlp init container failed",
                lambda a: status(a, "nlp", "initContainerStatuses").update(
                    state={"terminated": {"exitCode": 1, "reason": "Error"}}
                ),
                "initContainer provision has not completed successfully",
            ),
            (
                "nlp init container waiting",
                lambda a: status(a, "nlp", "initContainerStatuses").update(
                    state={"waiting": {"reason": "CrashLoopBackOff"}}
                ),
                "initContainer provision has not completed successfully",
            ),
            (
                "nlp init container exited without code",
                lambda a: status(a, "nlp", "initContainerStatuses").update(
                    state={"terminated": {"reason": "Error"}}
                ),
                "initContainer provision has not completed successfully",
            ),
        )
        for name, change, message in cases:
            with self.subTest(name):
                answers = load_json(MOUSEION_DEPLOYED_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_deployed(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-deployed", output)
                self.assertIn(message, output)

        # An init container still running and a bare digest imageID both pass.
        answers = load_json(MOUSEION_DEPLOYED_FIXTURE)
        init_status = status(answers, "nlp", "initContainerStatuses")
        init_status["state"] = {"running": {}}
        init_status["imageID"] = (
            "sha256:0382d16617adef9c0bb5118a48d1997923ee39d0e5b94b403e1b69c34d261952"
        )
        code, output, _ = self.run_mouseion_deployed(answers)
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-deployed", output)

    def test_mouseion_deployed_fails_on_pin_read_and_errors_exit_two(self) -> None:
        answers = load_json(MOUSEION_DEPLOYED_FIXTURE)
        [entry] = answers["probe"]["release"].values()
        entry.update(status=404)
        code, output, _ = self.run_mouseion_deployed(answers)
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL mouseion-deployed", output)
        self.assertIn("is not in alexandria-platform", output)

        answers = load_json(MOUSEION_DEPLOYED_FIXTURE)
        answers["requests"][ROOT_KEY]["body"]["status"]["sync"].update(
            status="OutOfSync"
        )
        code, output, _ = self.run_mouseion_deployed(answers)
        self.assertEqual(code, 1, output)
        self.assertIn("root Application is not Synced", output)

        for key in (MOUSEION_PODS_KEY, MOUSEION_APPLICATION_KEY):
            with self.subTest(key=key):
                answers = load_json(MOUSEION_DEPLOYED_FIXTURE)
                answers["requests"][key] = {"status": 500, "body": {}}
                code, output, _ = self.run_mouseion_deployed(answers)
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR mouseion-deployed", output)

    def run_mouseion_serving(self, answers):
        return self.run_command(["--gate", "mouseion-serving"], answers=answers)

    def test_mouseion_serving_passes(self) -> None:
        code, output, _ = self.run_mouseion_serving(
            load_json(MOUSEION_SERVING_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-serving", output)
        self.assertIn("mouseion.apps.justinhayes.me", output)
        self.assertIn("returned 200 with a verified certificate", output)
        self.assertNotIn("mouseion-serving", self.verify.ADMIN_GATES)

    def test_mouseion_serving_fails_when_not_serving(self) -> None:
        def entry(answers):
            return answers["probe"]["http"]["https_requests"][MOUSEION_LOGIN_KEY]

        def resolver(answers):
            return answers["probe"]["resolver"]["queries"][MOUSEION_RESOLVER_KEY]

        cases = (
            (
                "certificate",
                lambda a: entry(a).update({"error": "certificate"}),
                "certificate verification failed",
            ),
            (
                "connection",
                lambda a: entry(a).update({"error": "timeout"}),
                "connection failed",
            ),
            (
                "status 404",
                lambda a: entry(a).update(status=404, body=""),
                "returned HTTP 404, expected 200",
            ),
            (
                "resolver wrong",
                lambda a: resolver(a)["answers"][0].update(data="192.168.0.99"),
                "system resolver mouseion.apps.justinhayes.me A did not return "
                "exactly 192.168.0.240",
            ),
            (
                "resolver nxdomain",
                lambda a: resolver(a).update(rcode="NXDOMAIN", answers=[]),
                "system resolver mouseion.apps.justinhayes.me A returned NXDOMAIN",
            ),
        )
        for name, change, message in cases:
            with self.subTest(name):
                answers = load_json(MOUSEION_SERVING_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_serving(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-serving", output)
                self.assertIn(message, output)

    def test_mouseion_serving_error_answer_exits_two(self) -> None:
        answers = load_json(MOUSEION_SERVING_FIXTURE)
        answers["probe"]["http"]["https_requests"][MOUSEION_LOGIN_KEY] = {
            "malformed": True
        }
        code, output, _ = self.run_mouseion_serving(answers)
        self.assertEqual(code, 2, output)
        self.assertIn("ERROR mouseion-serving", output)

    def test_adapter_sends_only_the_generated_pull_probe(self) -> None:
        name = self.verify.new_absent_name()
        digests = {i: "sha256:" + "a" * 64 for i in ("web", "nlp", "dictionary")}
        method, path, body = self.verify.mouseion_pull_probe(
            name, name, "node01", digests
        )
        self.verify.check_kubernetes_request(method, path, body)
        options = self.verify.mouseion_pull_delete(
            "00000000-0000-4000-8000-000000000001"
        )
        self.verify.check_kubernetes_request(
            "DELETE", f"{MOUSEION_PODS}/{name}", options
        )

        def changed(change):
            copy = json.loads(json.dumps(body))
            change(copy)
            return (method, path, copy)

        for request in (
            changed(lambda b: b["spec"].update(imagePullSecrets=[{"name": "x"}])),
            changed(lambda b: b["spec"]["containers"][0].update(image="busybox")),
            changed(
                lambda b: b["spec"]["volumes"][0]["image"].update(
                    reference="ghcr.io/other/web@sha256:" + "a" * 64
                )
            ),
            changed(lambda b: b["metadata"].update(name="mouseion-web")),
            changed(lambda b: b["metadata"].update(namespace="default")),
            changed(lambda b: b.pop("spec")),
            (method, MOUSEION_PODS, body),
            (method, path.replace("mouseion/", "default/"), body),
            ("DELETE", f"{MOUSEION_PODS}/{name}", None),
            ("DELETE", f"{MOUSEION_PODS}/{name}", {**options, "gracePeriodSeconds": 0}),
            (
                "DELETE",
                f"{MOUSEION_PODS}/{name}",
                self.verify.mouseion_pull_delete("any"),
            ),
            ("DELETE", f"{MOUSEION_PODS}/mouseion-web", options),
            ("DELETE", f"{MOUSEION_PODS}/{name}?gracePeriodSeconds=0", options),
            ("DELETE", f"/api/v1/namespaces/default/pods/{name}", options),
            ("DELETE", MOUSEION_PODS, options),
            ("PATCH", f"{MOUSEION_PODS}/{name}", options),
        ):
            with self.subTest(request=request[:2]):
                with self.assertRaises(ValueError):
                    self.verify.check_kubernetes_request(*request)

    def test_adapter_keeps_a_refusal_status_for_classification(self) -> None:
        status = self.verify._refusal_status('{"message": "exceeded quota"}')
        self.assertEqual(status, {"message": "exceeded quota"})
        for body in (None, "not JSON", "[]"):
            self.assertEqual(self.verify._refusal_status(body), {})

    def test_release_file_is_fetched_without_a_credential(self) -> None:
        requests = []

        def opener(request, timeout):
            requests.append(request)
            response = io.BytesIO(b"chart: {}")
            response.status = 200
            return response

        client = self.verify.ReleaseFileClient(opener)
        self.assertEqual(client.fetch("https://example.com/f"), (200, "chart: {}"))
        self.assertEqual(requests[0].get_method(), "GET")
        self.assertFalse(requests[0].has_header("Authorization"))

    def run_mouseion_bindings(self, answers):
        return self.run_command(["--gate", "mouseion-bindings"], answers=answers)

    def test_mouseion_bindings_passes(self) -> None:
        code, output, _ = self.run_mouseion_bindings(
            load_json(MOUSEION_BINDINGS_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-bindings", output)

    def test_mouseion_bindings_reads_policies_however_they_are_written(self) -> None:
        answers = load_json(MOUSEION_BINDINGS_FIXTURE)
        items = answers["requests"][MOUSEION_POLICIES_KEY]["body"]["items"]
        policies = {item["metadata"]["name"]: item for item in items}
        hosts = policies["allow-web-egress-to-data-services"]["spec"]
        for rule in hosts["egress"]:
            rule["toCIDRSet"] = [{"cidr": cidr} for cidr in rule.pop("toCIDR")]
        nlp = policies["allow-nlp-ingress-from-web"]
        peer = nlp["spec"]["ingress"][0]["fromEndpoints"][0]["matchLabels"]
        peer["k8s:io.kubernetes.pod.namespace"] = "mouseion"
        nlp["specs"] = [nlp.pop("spec")]
        rules = policies["allow-nlp-dns-egress"]["spec"]["egress"][0]["toPorts"][0]
        rules["rules"]["dns"].reverse()
        code, output, _ = self.run_mouseion_bindings(answers)
        self.assertEqual(code, 0, output)

    def test_mouseion_bindings_fails_when_the_allowed_set_differs(self) -> None:
        def spec(answers, name):
            items = answers["requests"][MOUSEION_POLICIES_KEY]["body"]["items"]
            return next(i for i in items if i["metadata"]["name"] == name)["spec"]

        def add(rule):
            def change(answers):
                spec(answers, "allow-web-egress-to-data-services")["egress"].append(rule)

            return change

        def port(number):
            return [{"ports": [{"port": number, "protocol": "TCP"}]}]

        def dns(change):
            def apply(answers):
                port = spec(answers, "allow-web-dns-egress")["egress"][0]["toPorts"][0]
                change(port["rules"]["dns"])

            return apply

        def rename(answers):
            items = answers["requests"][MOUSEION_POLICIES_KEY]["body"]["items"]
            for item in items:
                if item["metadata"]["name"] == "allow-web-egress-to-nlp":
                    item["metadata"]["name"] = "renamed"

        def swap(answers):
            first = spec(answers, "allow-web-egress-to-classical-hosts")["egress"]
            second = spec(answers, "allow-web-egress-to-data-services")["egress"]
            second.append(first.pop())

        def remove(answers):
            items = answers["requests"][MOUSEION_POLICIES_KEY]["body"]["items"]
            items[:] = [
                i for i in items if i["metadata"]["name"] != "allow-gateway-to-web"
            ]

        cases = (
            (rename, "missing policies: allow-web-egress-to-nlp"),
            (rename, "unexpected policies: renamed"),
            (swap, "policies not as declared: allow-web-egress-to-classical-hosts"),
            (
                lambda a: spec(a, "default-deny").update(
                    endpointSelector={"matchLabels": {"a": "b"}}
                ),
                "policies not as declared: default-deny",
            ),
            (
                lambda a: a["requests"][MOUSEION_CLUSTERWIDE_KEY]["body"].update(
                    items=[{"metadata": {"name": "open"}}]
                ),
                "unexpected CiliumClusterwideNetworkPolicy open",
            ),
            (
                dns(lambda r: r.__setitem__(slice(None), [{"matchPattern": "*"}])),
                "53/UDP with rules",
            ),
            (dns(lambda r: r.pop()), "53/UDP with rules"),
            (
                dns(lambda r: r[-1].update(matchPattern="*.cluster.local")),
                "53/UDP with rules",
            ),
            (dns(lambda r: r.pop(0)), "53/UDP with rules"),
            (
                dns(lambda r: r.append({"matchName": "private-detail.example"})),
                "53/UDP with rules",
            ),
            (
                add({"toCIDR": ["192.168.0.15/32"], "toPorts": port("22")}),
                "extra: web egress to 192.168.0.15/32 on 22/TCP",
            ),
            (add({"toEntities": ["world"], "toPorts": port("443")}), "entity world"),
            (add({"toCIDR": ["0.0.0.0/0"]}), "0.0.0.0/0 on all ports"),
            (
                add({"toFQDNs": [{"matchPattern": "*.hf.co"}], "toPorts": port("443")}),
                "toFQDNs with matchPattern",
            ),
            (remove, "missing: web ingress from entity ingress on 8080/TCP"),
            (
                lambda a: spec(a, "allow-web-egress-to-classical-hosts")["egress"][0][
                    "toFQDNs"
                ].pop(),
                "missing: web egress to name api.openai.com on 443/TCP",
            ),
            (
                lambda a: spec(a, "allow-web-dns-egress")["egress"][0]["toPorts"][
                    0
                ].pop("rules"),
                "missing: web egress to",
            ),
            (
                lambda a: spec(a, "allow-nlp-dns-egress").update(endpointSelector={}),
                "extra: {} egress to",
            ),
            (
                lambda a: spec(a, "allow-gateway-to-web").update(
                    egressDeny=[{"toEntities": ["all"]}]
                ),
                "allow-gateway-to-web uses egressDeny",
            ),
            (
                lambda a: spec(a, "allow-gateway-to-web")["ingress"][0].update(
                    fromCIDR=["10.0.0.0/8"]
                ),
                "mixes peer kinds",
            ),
            (
                lambda a: spec(a, "allow-gateway-to-web")["ingress"][0]["toPorts"][
                    0
                ].update(rules={"http": [{"path": "/private-detail"}]}),
                "8080/TCP with rules",
            ),
            (
                lambda a: a["requests"][MOUSEION_NETWORK_POLICIES_KEY]["body"].update(
                    items=[{"metadata": {"name": "open"}}]
                ),
                "NetworkPolicy open",
            ),
        )
        for change, expected in cases:
            with self.subTest(expected=expected):
                answers = load_json(MOUSEION_BINDINGS_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_bindings(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-bindings", output)
                self.assertIn(expected, output)
                # Reports name unexpected fields, never their values.
                self.assertNotIn("private-detail", output)
                self.assertNotIn("*.hf.co", output)

    def test_mouseion_bindings_fails_when_the_ca_or_a_certificate_is_wrong(
        self,
    ) -> None:
        def ca(value):
            return lambda a: a["requests"][MOUSEION_CA_KEY]["body"].update(data=value)

        def tls(key, error):
            return lambda a: a["probe"]["http"]["tls"].update({key: {"error": error}})

        repository_ca = (ROOT / "ansible/files/postgresql-ca.crt").read_text()
        cases = (
            (
                lambda a: a["requests"].update(
                    {MOUSEION_CA_KEY: {"status": 404, "body": {}}}
                ),
                "ConfigMap mouseion/alexandria-ca not found",
            ),
            (ca({}), "does not hold the repository CA"),
            (ca({"ca.crt": READONLY_CERTIFICATE}), "does not hold the repository CA"),
            (
                ca({"ca.crt": repository_ca + READONLY_CERTIFICATE}),
                "does not hold the repository CA",
            ),
            (tls(POSTGRES_TLS_KEY, "certificate"), "postgres.infra.justinhayes.me"),
            (tls(S3_TLS_KEY, "certificate"), "s3.infra.justinhayes.me"),
            (tls(POSTGRES_TLS_KEY, "refused"), "refused TLS"),
        )
        for change, expected in cases:
            with self.subTest(expected=expected):
                answers = load_json(MOUSEION_BINDINGS_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_bindings(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-bindings", output)
                self.assertIn(expected, output)

    def test_mouseion_bindings_error_answer_exits_two(self) -> None:
        cases = (
            lambda a: a["requests"][MOUSEION_POLICIES_KEY].update(status=403),
            lambda a: a["requests"][MOUSEION_CA_KEY].update(status=500),
            lambda a: a["requests"][MOUSEION_CLUSTERWIDE_KEY].update(status=403),
            lambda a: a["requests"].pop(MOUSEION_NETWORK_POLICIES_KEY),
            lambda a: a["requests"][MOUSEION_POLICIES_KEY]["body"]["items"][1][
                "spec"
            ].update(ingress="all"),
            lambda a: a["probe"]["http"]["tls"].update(
                {S3_TLS_KEY: {"error": "probe"}}
            ),
        )
        for index, change in enumerate(cases):
            with self.subTest(index=index):
                answers = load_json(MOUSEION_BINDINGS_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_bindings(answers)
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR mouseion-bindings", output)

    def test_tls_probe_trusts_only_the_given_ca_and_checks_the_name(self) -> None:
        ca_pem, chain = issue_certificate("localhost")
        other_ca, _ = issue_certificate("localhost")
        probe = self.verify.HttpProbeClient(timeout=5.0)
        for postgres in (False, True):
            with self.subTest(postgres=postgres):
                with tls_server(chain, postgres=postgres) as (port, received):
                    probe.verify_tls("localhost", port, ca_pem, postgres)
                if postgres:
                    self.assertEqual(received, [bytes.fromhex("0000000804d2162f")])
                for hostname, trusted in (
                    ("localhost", other_ca),
                    ("127.0.0.1", ca_pem),
                ):
                    with tls_server(chain, postgres=postgres) as (port, _):
                        with self.assertRaises(self.verify.TlsCertificateError):
                            probe.verify_tls(hostname, port, trusted, postgres)

    def test_tls_probe_cannot_evaluate_an_unloadable_ca(self) -> None:
        probe = self.verify.HttpProbeClient(timeout=5.0)
        for ca_pem in ("", "not a certificate"):
            with self.subTest(ca_pem=ca_pem):
                with self.assertRaises(self.verify.ClusterUnreachable):
                    probe.verify_tls("localhost", 1, ca_pem)

    def test_tls_probe_fails_a_postgresql_server_without_tls(self) -> None:
        ca_pem, chain = issue_certificate("localhost")
        probe = self.verify.HttpProbeClient(timeout=5.0)
        with tls_server(chain, postgres=True, answer=b"N") as (port, _):
            with self.assertRaises(self.verify.TlsCertificateError):
                probe.verify_tls("localhost", port, ca_pem, True)
        with tls_server(chain, postgres=True, answer=b"") as (port, _):
            with self.assertRaises(self.verify.ClusterUnreachable):
                probe.verify_tls("localhost", port, ca_pem, True)

    def run_mouseion_boundary(self, answers):
        return self.run_command(["--gate", "mouseion-boundary"], answers=answers)

    def test_mouseion_boundary_passes(self) -> None:
        code, output, _ = self.run_mouseion_boundary(
            load_json(MOUSEION_BOUNDARY_FIXTURE)
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS mouseion-boundary", output)

    def test_mouseion_boundary_fails_when_a_guardrail_is_wrong(self) -> None:
        base = "GET /api/v1/namespaces/mouseion"
        deny = (
            "GET /apis/cilium.io/v2/namespaces/mouseion/ciliumnetworkpolicies/"
            "default-deny"
        )
        applications = "GET /apis/argoproj.io/v1alpha1/applications"
        bindings = "GET /apis/rbac.authorization.k8s.io/v1/"
        account = {
            "kind": "ServiceAccount",
            "name": "mouseion",
            "namespace": "mouseion",
        }

        def body(answers, key):
            return answers["requests"][key]["body"]

        def labels(answers):
            return body(answers, base)["metadata"]["labels"]

        def bind(kind, subject, namespace=None):
            metadata = {"name": "extra"}
            if namespace:
                metadata["namespace"] = namespace
            return lambda answers: body(answers, bindings + kind)["items"].append(
                {"metadata": metadata, "subjects": [subject]}
            )

        application = (
            "GET /apis/argoproj.io/v1alpha1/namespaces/argocd/applications/"
            "mouseion-boundary"
        )
        clusterrole = "GET /apis/rbac.authorization.k8s.io/v1/clusterroles/"
        everyone = {"kind": "Group", "name": "system:authenticated"}

        def app(change):
            return lambda answers: change(body(answers, application)["spec"])

        def untrack(key, item=False):
            def change(answers):
                obj = body(answers, key)
                if item:
                    obj = obj["items"][0]
                obj["metadata"]["annotations"] = {
                    "argocd.argoproj.io/tracking-id": "other:/Kind:mouseion/x"
                }

            return change

        def widen(name, rule):
            return lambda answers: body(answers, clusterrole + name)["rules"].append(
                rule
            )

        def refusal(suffix, status, message):
            return lambda answers: answers["requests"][
                MOUSEION_DRY_RUN_KEY + suffix
            ].update(status=status, body={"message": message})

        def status(suffix, value):
            return lambda answers: answers["requests"][
                MOUSEION_DRY_RUN_KEY + suffix
            ].update(status=value, body={})

        def defaults(answers):
            return body(answers, MOUSEION_DRY_RUN_KEY + "defaults")["spec"][
                "containers"
            ][0]["resources"]

        quota = f"{base}/resourcequotas"
        ranges = f"{base}/limitranges"
        cases = {
            "namespace missing": (
                lambda a: a["requests"].update(
                    {base: {"status": 404, "body": {}}}
                ),
                "Namespace mouseion not found",
            ),
            "tenancy label": (
                lambda a: labels(a).update({"alexandria.io/tenancy": "platform"}),
                "alexandria.io/tenancy",
            ),
            "identity label": (
                lambda a: labels(a).pop("alexandria.io/workload"),
                "alexandria.io/workload",
            ),
            "lifecycle label": (
                lambda a: labels(a).update({"alexandria.io/lifecycle": "active"}),
                "alexandria.io/lifecycle",
            ),
            "gateway label": (
                lambda a: labels(a).update({"alexandria.io/gateway-access": "true"}),
                "alexandria.io/gateway-access",
            ),
            "pod security level": (
                lambda a: labels(a).update(
                    {"pod-security.kubernetes.io/enforce": "baseline"}
                ),
                "pod-security.kubernetes.io/enforce",
            ),
            "pod security version": (
                lambda a: labels(a).update(
                    {"pod-security.kubernetes.io/warn-version": "latest"}
                ),
                "pod-security.kubernetes.io/warn-version",
            ),
            "quota value": (
                lambda a: body(a, quota)["items"][0]["spec"]["hard"].update(
                    {"limits.cpu": "12"}
                ),
                "ResourceQuota",
            ),
            "quota scope": (
                lambda a: body(a, quota)["items"][0]["spec"].update(
                    scopes=["BestEffort"]
                ),
                "ResourceQuota",
            ),
            "no quota": (
                lambda a: body(a, quota)["items"].clear(),
                "ResourceQuota",
            ),
            "limit default": (
                lambda a: body(a, ranges)["items"][0]["spec"]["limits"][0][
                    "max"
                ].update(cpu="8"),
                "LimitRange",
            ),
            "second limit range": (
                lambda a: body(a, ranges)["items"].append({"spec": {"limits": []}}),
                "LimitRange",
            ),
            "service account missing": (
                lambda a: a["requests"].update(
                    {f"{base}/serviceaccounts/mouseion": {"status": 404, "body": {}}}
                ),
                "ServiceAccount mouseion/mouseion not found",
            ),
            "service account token": (
                lambda a: body(a, f"{base}/serviceaccounts/mouseion").pop(
                    "automountServiceAccountToken"
                ),
                "automount",
            ),
            "registry credential": (
                lambda a: body(a, f"{base}/serviceaccounts/mouseion").update(
                    imagePullSecrets=[{"name": "registry"}]
                ),
                "image pull Secret",
            ),
            "pod security context changed": (
                lambda a: body(a, MOUSEION_DRY_RUN_KEY + "defaults")["spec"].update(
                    securityContext={}
                ),
                "securityContext",
            ),
            "container security context changed": (
                lambda a: body(a, MOUSEION_DRY_RUN_KEY + "defaults")["spec"][
                    "containers"
                ][0].pop("securityContext"),
                "securityContext",
            ),
            "every account binding": (
                bind(
                    "clusterrolebindings",
                    {"kind": "Group", "name": "system:serviceaccounts"},
                ),
                "ClusterRoleBinding extra",
            ),
            "logs allowed": (
                lambda a: a["access_reviews"]["allowed"].append("get /pods/log"),
                "get /pods/log in mouseion",
            ),
            "cron jobs allowed": (
                lambda a: a["access_reviews"]["allowed"].append("create batch/cronjobs"),
                "create batch/cronjobs",
            ),
            "default deny missing": (
                lambda a: a["requests"].update(
                    {deny: {"status": 404, "body": {}}}
                ),
                "default-deny not found",
            ),
            "default deny widened": (
                lambda a: body(a, deny)["spec"].update(egress=[{"toEntities": ["all"]}]),
                "default-deny",
            ),
            "application in project": (
                lambda a: body(a, applications)["items"].append(
                    {"metadata": {"name": "mouseion"}, "spec": {"project": "mouseion"}}
                ),
                "mouseion project: mouseion",
            ),
            "privileged admitted": (status("privileged", 201), "privileged Pod"),
            "five CPUs admitted": (status("five-cpu", 201), "5-CPU"),
            "privileged unexplained": (status("privileged", 404), "HTTP 404"),
            "compliant refused": (
                refusal("defaults", 403, "exceeded quota: mouseion"),
                "compliant Pod by ResourceQuota",
            ),
            "privileged refused by quota": (
                refusal("privileged", 403, "exceeded quota: mouseion"),
                "refused by ResourceQuota, not Pod Security",
            ),
            "privileged refused by validation": (
                status("privileged", 422),
                "refused by validation, not Pod Security",
            ),
            "five CPUs refused by quota": (
                refusal("five-cpu", 403, "exceeded quota: mouseion"),
                "refused by ResourceQuota",
            ),
            "five CPUs refused for memory": (
                refusal("five-cpu", 403, "maximum memory usage per Container is 8Gi"),
                "refused by LimitRange,",
            ),
            "application missing": (
                lambda a: a["requests"].update(
                    {application: {"status": 404, "body": {}}}
                ),
                "Application argocd/mouseion-boundary not found",
            ),
            "application project": (
                app(lambda spec: spec.update(project="mouseion")),
                "is not of project platform",
            ),
            "application path": (
                app(lambda spec: spec["source"].update(path="components/other")),
                "is not of project platform",
            ),
            "application repository": (
                app(lambda spec: spec["source"].update(repoURL="https://example.com/r")),
                "is not of project platform",
            ),
            "namespace not owned": (
                untrack(base),
                "Namespace mouseion is not tracked",
            ),
            "quota not owned": (
                untrack(quota, item=True),
                "ResourceQuota mouseion is not tracked",
            ),
            "limits not owned": (
                untrack(ranges, item=True),
                "LimitRange mouseion is not tracked",
            ),
            "account not owned": (
                untrack(f"{base}/serviceaccounts/mouseion"),
                "ServiceAccount mouseion is not tracked",
            ),
            "deny not owned": (
                untrack(deny),
                "CiliumNetworkPolicy default-deny is not tracked",
            ),
            "authenticated role binding": (
                bind("rolebindings", everyone, "mouseion"),
                "RoleBinding mouseion/extra",
            ),
            "authenticated cluster role binding": (
                bind("clusterrolebindings", everyone),
                "ClusterRoleBinding extra",
            ),
            "default binding grants more": (
                widen(
                    "system:basic-user",
                    {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]},
                ),
                "ClusterRoleBinding system:basic-user",
            ),
            "default binding reads more URLs": (
                widen(
                    "system:discovery",
                    {"nonResourceURLs": ["/metrics"], "verbs": ["get"]},
                ),
                "ClusterRoleBinding system:discovery",
            ),
            "default binding with another role": (
                lambda a: body(a, bindings + "clusterrolebindings")["items"][0][
                    "roleRef"
                ].update(name="cluster-admin"),
                "ClusterRoleBinding system:basic-user",
            ),
            "no default request": (
                lambda a: defaults(a)["requests"].update(cpu="200m"),
                "defaults",
            ),
            "no default limit": (
                lambda a: defaults(a).pop("limits"),
                "defaults",
            ),
            "secrets allowed": (
                lambda a: a["access_reviews"]["allowed"].append("list /secrets"),
                "list /secrets in mouseion",
            ),
            "cluster-wide allowed": (
                lambda a: a["access_reviews"]["allowed"].append("list /nodes"),
                "list /nodes",
            ),
            "token allowed": (
                lambda a: a["access_reviews"]["allowed"].append(
                    "create /serviceaccounts/token"
                ),
                "create /serviceaccounts/token",
            ),
            "role binding": (
                bind("rolebindings", account, "mouseion"),
                "RoleBinding mouseion/extra",
            ),
            "role binding without subject namespace": (
                bind(
                    "rolebindings",
                    {"kind": "ServiceAccount", "name": "mouseion"},
                    "mouseion",
                ),
                "RoleBinding mouseion/extra",
            ),
            "cluster role binding": (
                bind("clusterrolebindings", account),
                "ClusterRoleBinding extra",
            ),
            "user binding": (
                bind(
                    "clusterrolebindings",
                    {"kind": "User", "name": "system:serviceaccount:mouseion:mouseion"},
                ),
                "ClusterRoleBinding extra",
            ),
            "namespace group binding": (
                bind(
                    "clusterrolebindings",
                    {"kind": "Group", "name": "system:serviceaccounts:mouseion"},
                ),
                "ClusterRoleBinding extra",
            ),
        }
        for name, (change, message) in cases.items():
            with self.subTest(name):
                answers = load_json(MOUSEION_BOUNDARY_FIXTURE)
                change(answers)
                code, output, _ = self.run_mouseion_boundary(answers)
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL mouseion-boundary", output)
                self.assertIn(message, output)

    def test_mouseion_boundary_error_answer_exits_two(self) -> None:
        namespace = "GET /api/v1/namespaces/mouseion"
        for key, status in (
            (namespace, 500),
            (namespace + "/resourcequotas", 403),
            (MOUSEION_DRY_RUN_KEY + "privileged", 500),
            (MOUSEION_DRY_RUN_KEY + "five-cpu", 401),
            (MOUSEION_DRY_RUN_KEY + "privileged", 403),
            (MOUSEION_DRY_RUN_KEY + "defaults", 403),
        ):
            with self.subTest(key=key, status=status):
                answers = load_json(MOUSEION_BOUNDARY_FIXTURE)
                answers["requests"][key] = {"status": status, "body": {}}
                code, output, _ = self.run_mouseion_boundary(answers)
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR mouseion-boundary", output)

    def test_mouseion_boundary_does_not_take_an_evaluation_error_as_a_refusal(
        self,
    ) -> None:
        answers = load_json(MOUSEION_BOUNDARY_FIXTURE)
        answers["access_reviews"]["evaluation_errors"] = ["list /nodes"]
        code, output, _ = self.run_mouseion_boundary(answers)
        self.assertEqual(code, 2, output)
        self.assertIn("evaluation error", output)

    def test_mouseion_boundary_dry_runs_change_only_what_they_test(self) -> None:
        name = self.verify.new_absent_name()
        probes = {
            label: (method, path, body)
            for label, method, path, body in self.verify.mouseion_dry_run_probes(name)
        }
        self.assertEqual(list(probes), ["privileged", "five-cpu", "defaults"])
        for label, (method, path, body) in probes.items():
            with self.subTest(label):
                self.assertEqual(method, "POST")
                self.assertEqual(
                    path,
                    MOUSEION_DRY_RUN_KEY.removeprefix("POST ") + label,
                )
                self.assertEqual(body["metadata"]["name"], name)
                self.verify.check_kubernetes_request(method, path, body)
        compliant = probes["defaults"][2]["spec"]
        self.assertNotIn("resources", compliant["containers"][0])
        privileged = probes["privileged"][2]["spec"]["containers"][0]
        self.assertTrue(privileged["securityContext"]["privileged"])
        five = probes["five-cpu"][2]["spec"]["containers"][0]["resources"]
        self.assertEqual(five, {"requests": {"cpu": "5"}, "limits": {"cpu": "5"}})

        method, path, body = probes["defaults"]
        for variant in (
            (method, path.replace("dryRun=All&", ""), body),
            (method, path + "&extra=1", body),
            (method, path, {**body, "spec": {}}),
            (method, path.replace("mouseion", "default"), body),
            (method, path, self.verify.mouseion_dry_run_probes(
                "alexandria-readiness-absent")[2][3]),
            ("PUT", path, body),
        ):
            with self.subTest(refused=variant[:2]):
                with self.assertRaises(ValueError):
                    self.verify.check_kubernetes_request(*variant)

    def test_cli_requires_one_verdict_or_gate_selection(self) -> None:
        for arguments in (
            [],
            ["--verdict", "BootstrapReady", "--gate", "api-reachable"],
            ["--gate", "unknown-gate"],
            ["--verdict", "UnknownVerdict"],
            ["--gate", "api-reachable", "--kubeconfig", ""],
            ["--gate", "api-reachable", "--kubeconfig="],
            ["--gate", "api-reachable", "--context", ""],
            ["--gate", "api-reachable", "--context", " "],
        ):
            with self.subTest(arguments=arguments):
                code, _, stderr = self.run_command(arguments)
                self.assertEqual(code, 2)
                self.assertIn("ERROR", stderr)

    def test_playbook_records_verification_marker_after_connectivity(self) -> None:
        playbook = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
        tasks = playbook[0]["tasks"]
        connectivity_index = next(
            index
            for index, task in enumerate(tasks)
            if task.get("name")
            == "Verify cross-Node connectivity and service translation"
        )
        marker_index = next(
            index
            for index, task in enumerate(tasks)
            if task.get("name") == "Record the bootstrap verification marker"
        )
        read_index = next(
            index
            for index, task in enumerate(tasks)
            if task.get("name") == "Read the bootstrap verification marker"
        )
        self.assertGreater(marker_index, connectivity_index)
        self.assertGreater(marker_index, read_index)

        read_task = tasks[read_index]
        info = read_task["kubernetes.core.k8s_info"]
        self.assertEqual(info["kind"], "ConfigMap")
        self.assertEqual(info["namespace"], "kube-system")
        self.assertEqual(info["name"], "alexandria-bootstrap-verified")
        self.assertEqual(read_task["register"], "bootstrap_verified")

        marker = tasks[marker_index]
        k8s = marker["kubernetes.core.k8s"]
        self.assertEqual(k8s["state"], "present")
        self.assertTrue(k8s["apply"])
        self.assertEqual(k8s["server_side_apply"]["field_manager"], "alexandria-infra")
        definition = k8s["definition"]
        self.assertEqual(definition["kind"], "ConfigMap")
        self.assertEqual(
            definition["metadata"]["name"], "alexandria-bootstrap-verified"
        )
        self.assertEqual(definition["metadata"]["namespace"], "kube-system")
        data = definition["data"]
        self.assertIn("cilium-version", data)
        self.assertIn("verified-at", data)

        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)

        def fake_now(**kwargs):
            if kwargs.get("utc") is not True or kwargs.get("fmt") != "%Y-%m-%dT%H:%M:%SZ":
                raise AssertionError("unexpected now() arguments")
            return "2026-12-25T12:00:00Z"

        environment.globals["now"] = fake_now
        rendered = environment.from_string(data["cilium-version"]).render(
            cilium_version="1.20.2"
        )
        self.assertEqual(rendered, "1.20.2")
        rendered_time = environment.from_string(data["verified-at"]).render()
        self.assertRegex(
            rendered_time,
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$",
        )

        condition = environment.compile_expression(marker["when"])
        matching = {
            "resources": [
                {
                    "data": {
                        "cilium-version": "1.20.2",
                        "verified-at": "2026-12-25T12:00:00Z",
                    }
                }
            ]
        }
        self.assertFalse(condition(bootstrap_verified=matching, cilium_version="1.20.2"))
        changed_version = {
            "resources": [
                {
                    "data": {
                        "cilium-version": "1.20.1",
                        "verified-at": "2026-12-25T12:00:00Z",
                    }
                }
            ]
        }
        self.assertTrue(condition(bootstrap_verified=changed_version, cilium_version="1.20.2"))
        self.assertTrue(
            condition(
                bootstrap_verified={"resources": []}, cilium_version="1.20.2"
            )
        )
        missing_time = {
            "resources": [{"data": {"cilium-version": "1.20.2"}}]
        }
        self.assertTrue(
            condition(bootstrap_verified=missing_time, cilium_version="1.20.2")
        )

    def test_private_dns_gate_passes_for_passing_answers(self) -> None:
        answers = load_json(PRIVATE_DNS_FIXTURE)
        code, output, _ = self.run_command(
            ["--gate", "private-dns"], answers=answers
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS private-dns", output)
        self.assertIn("x.apps.justinhayes.me", output)
        self.assertIn("192.168.0.240", output)
        self.assertIn("TTL 300", output)
        self.assertNotIn("100.64.0.10", output)

    def test_private_dns_gate_fails_for_failing_answers(self) -> None:
        def mutate(mutator):
            answers = copy.deepcopy(load_json(PRIVATE_DNS_FIXTURE))
            mutator(answers)
            return answers

        def queries(answers):
            return answers["probe"]["dns"]["queries"]

        def wrong_address(answers):
            for transport in ("udp", "tcp"):
                queries(answers)[f"{transport} x.apps.justinhayes.me A"][
                    "answers"
                ][0]["data"] = "192.168.0.241"

        def wrong_ttl(answers):
            for transport in ("udp", "tcp"):
                queries(answers)[f"{transport} x.apps.justinhayes.me A"][
                    "answers"
                ][0]["ttl"] = 299

        def aaaa_answer(answers):
            for transport in ("udp", "tcp"):
                queries(answers)[f"{transport} x.apps.justinhayes.me AAAA"][
                    "answers"
                ].append(
                    {
                        "name": "x.apps.justinhayes.me.",
                        "type": "AAAA",
                        "ttl": 300,
                        "data": "fd7a:115c:a1e0::1",
                    }
                )

        def aaaa_nxdomain(answers):
            for transport in ("udp", "tcp"):
                queries(answers)[f"{transport} x.apps.justinhayes.me AAAA"][
                    "rcode"
                ] = "NXDOMAIN"

        def example_resolves(answers):
            for transport in ("udp", "tcp"):
                entry = queries(answers)[f"{transport} example.com A"]
                entry["rcode"] = "NOERROR"
                entry["answers"] = [
                    {
                        "name": "example.com.",
                        "type": "A",
                        "ttl": 60,
                        "data": "203.0.113.10",
                    }
                ]

        def not_authoritative(answers):
            queries(answers)["udp x.apps.justinhayes.me A"][
                "authoritative"
            ] = False

        def offers_recursion(answers):
            queries(answers)["tcp x.apps.justinhayes.me A"][
                "recursion_available"
            ] = True

        def tcp_wrong_address(answers):
            queries(answers)["tcp x.apps.justinhayes.me A"]["answers"][0][
                "data"
            ] = "192.168.0.241"

        def missing_service_address(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ]["body"]["status"] = {"loadBalancer": {"ingress": []}}

        def missing_service(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ] = {"status": 404, "body": {}}

        cases = (
            ("wrong-address", wrong_address, "returned an unexpected address"),
            ("wrong-ttl", wrong_ttl, "returned TTL 299"),
            ("aaaa-answer", aaaa_answer, "instead of NODATA"),
            ("aaaa-nxdomain", aaaa_nxdomain, "AAAA returned NXDOMAIN"),
            ("example-resolves", example_resolves, "instead of REFUSED"),
            ("not-authoritative", not_authoritative, "not authoritative"),
            ("offers-recursion", offers_recursion, "offered recursion"),
            (
                "tcp-wrong-address",
                tcp_wrong_address,
                "tcp x.apps.justinhayes.me A returned an unexpected address",
            ),
            ("missing-address", missing_service_address, "no Tailscale address"),
            ("missing-service", missing_service, "Service platform-dns/private-dns missing"),
        )
        for name, mutator, expected in cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--gate", "private-dns"], answers=mutate(mutator)
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL private-dns", output)
                self.assertIn(expected, output)

    def test_private_dns_probe_and_malformed_answers_are_errors(self) -> None:
        def mutate(mutator):
            answers = copy.deepcopy(load_json(PRIVATE_DNS_FIXTURE))
            mutator(answers)
            return answers

        def queries(answers):
            return answers["probe"]["dns"]["queries"]

        def tcp_timeout(answers):
            queries(answers)["tcp x.apps.justinhayes.me A"] = {
                "error": "timeout"
            }

        def malformed_response(answers):
            queries(answers)["udp x.apps.justinhayes.me A"] = {
                "malformed": True
            }

        def missing_query_answer(answers):
            del queries(answers)["tcp example.com A"]

        def malformed_answer(answers):
            queries(answers)["udp x.apps.justinhayes.me A"]["answers"] = [
                {
                    "name": "x.apps.justinhayes.me.",
                    "type": "A",
                }
            ]

        def malformed_service_status(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ]["body"]["status"] = {"loadBalancer": {"ingress": "bad"}}

        def invalid_service_address(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ]["body"]["status"]["loadBalancer"]["ingress"][0]["ip"] = "not-an-ip"

        cases = (
            ("tcp-timeout", tcp_timeout, "ERROR private-dns"),
            ("malformed-response", malformed_response, "ERROR private-dns"),
            ("missing-query", missing_query_answer, "ERROR private-dns"),
            ("malformed-answer", malformed_answer, "ERROR private-dns"),
            ("malformed-service", malformed_service_status, "ERROR private-dns"),
            ("invalid-address", invalid_service_address, "ERROR private-dns"),
        )
        for name, mutator, expected in cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--gate", "private-dns"], answers=mutate(mutator)
                )
                self.assertEqual(code, 2, output)
                self.assertIn(expected, output)

    def test_split_dns_gate_passes_for_passing_answers(self) -> None:
        answers = load_json(SPLIT_DNS_FIXTURE)
        code, output, _ = self.run_command(
            ["--gate", "split-dns"],
            answers=answers,
            root=self.repository_root_with_split_dns_tfvars("passing"),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS split-dns", output)
        self.assertIn("apps.justinhayes.me", output)
        self.assertIn("192.168.0.240", output)
        self.assertNotIn("100.64.0.207", output)

    def test_split_dns_gate_fails_for_failing_answers(self) -> None:
        root = self.repository_root_with_split_dns_tfvars("failing")

        def mutate(mutator):
            answers = copy.deepcopy(load_json(SPLIT_DNS_FIXTURE))
            mutator(answers)
            return answers

        def queries(answers):
            return answers["probe"]["resolver"]["queries"]

        def wrong_app_address(answers):
            queries(answers)["A x.apps.justinhayes.me"]["answers"][0][
                "data"
            ] = "192.168.0.241"

        def empty_app_answers(answers):
            queries(answers)["A x.apps.justinhayes.me"]["answers"] = []

        def apex_changed(answers):
            queries(answers)["A justinhayes.me"]["answers"][0][
                "data"
            ] = "203.0.113.10"

        def other_changed(answers):
            queries(answers)["A example.com"]["answers"][0][
                "data"
            ] = "203.0.113.10"

        def resolver_refused(answers):
            entry = queries(answers)["A x.apps.justinhayes.me"]
            entry["rcode"] = "REFUSED"
            entry["answers"] = []

        def service_mismatch(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ]["body"]["status"]["loadBalancer"]["ingress"][0][
                "ip"
            ] = "100.64.0.208"

        def missing_service_address(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ]["body"]["status"] = {"loadBalancer": {"ingress": []}}

        def missing_service(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ] = {"status": 404, "body": {}}

        cases = (
            (
                "wrong-app-address",
                wrong_app_address,
                "system resolver x.apps.justinhayes.me A did not return exactly 192.168.0.240",
            ),
            (
                "empty-app-answers",
                empty_app_answers,
                "system resolver x.apps.justinhayes.me A returned no addresses instead of 192.168.0.240",
            ),
            (
                "apex-changed",
                apex_changed,
                "system resolver justinhayes.me A returned",
            ),
            (
                "other-changed",
                other_changed,
                "system resolver example.com A returned",
            ),
            (
                "resolver-refused",
                resolver_refused,
                "system resolver x.apps.justinhayes.me A returned REFUSED",
            ),
            (
                "service-mismatch",
                service_mismatch,
                "configured private DNS address does not match live Service address",
            ),
            ("missing-address", missing_service_address, "no Tailscale address"),
            (
                "missing-service",
                missing_service,
                "Service platform-dns/private-dns missing",
            ),
        )
        for name, mutator, expected in cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--gate", "split-dns"], answers=mutate(mutator), root=root
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL split-dns", output)
                self.assertIn(expected, output)

    def test_split_dns_probe_and_malformed_answers_are_errors(self) -> None:
        root = self.repository_root_with_split_dns_tfvars("probe-errors")

        def mutate(mutator):
            answers = copy.deepcopy(load_json(SPLIT_DNS_FIXTURE))
            mutator(answers)
            return answers

        def queries(answers):
            return answers["probe"]["resolver"]["queries"]

        def resolver_error(answers):
            answers["probe"]["resolver"] = {"error": "timeout"}

        def malformed_response(answers):
            queries(answers)["A x.apps.justinhayes.me"] = {"malformed": True}

        def query_error(answers):
            queries(answers)["A example.com"] = {"error": "connection-refused"}

        def missing_query_answer(answers):
            del queries(answers)["A justinhayes.me"]

        def malformed_answer(answers):
            queries(answers)["A x.apps.justinhayes.me"]["answers"] = [
                {"name": "x.apps.justinhayes.me.", "type": "A"}
            ]

        def invalid_resolver_address(answers):
            queries(answers)["A x.apps.justinhayes.me"]["answers"][0][
                "data"
            ] = "not-an-ip"

        def malformed_service_status(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ]["body"]["status"] = {"loadBalancer": {"ingress": "bad"}}

        def invalid_service_address(answers):
            answers["requests"][
                "GET /api/v1/namespaces/platform-dns/services/private-dns"
            ]["body"]["status"]["loadBalancer"]["ingress"][0][
                "ip"
            ] = "not-an-ip"

        cases = (
            ("resolver-error", resolver_error, "ERROR split-dns"),
            ("malformed-response", malformed_response, "ERROR split-dns"),
            ("query-error", query_error, "ERROR split-dns"),
            ("missing-query", missing_query_answer, "ERROR split-dns"),
            ("malformed-answer", malformed_answer, "ERROR split-dns"),
            (
                "invalid-resolver-address",
                invalid_resolver_address,
                "ERROR split-dns",
            ),
            (
                "malformed-service",
                malformed_service_status,
                "ERROR split-dns",
            ),
            (
                "invalid-service-address",
                invalid_service_address,
                "ERROR split-dns",
            ),
        )
        for name, mutator, expected in cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--gate", "split-dns"], answers=mutate(mutator), root=root
                )
                self.assertEqual(code, 2, output)
                self.assertIn(expected, output)

    def test_split_dns_configured_address_errors_and_mismatch(self) -> None:
        answers = load_json(SPLIT_DNS_FIXTURE)

        def make_root(
            name: str, text: str | None
        ) -> Path:
            root = self.tmp / f"split-dns-root-{name}"
            path = root / "tofu/external/terraform.tfvars"
            path.parent.mkdir(parents=True)
            if text is not None:
                path.write_text(text, encoding="utf-8")
            return root

        passing_text = (
            '# private_dns_address = "100.64.0.208"\n'
            '// private_dns_address = "100.64.0.209"\n'
            '/* private_dns_address = "100.64.0.210" */\n'
            'private_dns_address = "100.64.0.207" # live Service\n'
        )
        code, output, _ = self.run_command(
            ["--platform", "k3s", "--gate", "split-dns"],
            answers=answers,
            root=make_root("valid", passing_text),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS split-dns", output)

        error_cases = (
            ("missing", None, "cannot read configured split DNS address"),
            (
                "invalid",
                'private_dns_address = "not-an-ip"\n',
                "private_dns_address is not an IP address",
            ),
            (
                "ipv6",
                'private_dns_address = "2001:db8::1"\n',
                "private_dns_address must be an IPv4 address",
            ),
            (
                "duplicate",
                'private_dns_address = "100.64.0.207"\n'
                'private_dns_address = "100.64.0.207"\n',
                "must set private_dns_address exactly once",
            ),
            (
                "absent",
                'other = "value"\n',
                "must set private_dns_address exactly once",
            ),
            (
                "commented-only",
                '# private_dns_address = "100.64.0.207"\nother = "value"\n',
                "must set private_dns_address exactly once",
            ),
        )
        for name, text, expected in error_cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--platform", "k3s", "--gate", "split-dns"],
                    answers=answers,
                    root=make_root(name, text),
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR split-dns", output)
                self.assertIn(expected, output)

        code, output, _ = self.run_command(
            ["--platform", "k3s", "--gate", "split-dns"],
            answers=answers,
            root=make_root(
                "mismatch",
                'private_dns_address = "100.64.0.208"\n',
            ),
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL split-dns", output)
        self.assertIn(
            "configured private DNS address does not match live Service address",
            output,
        )
        self.assertNotIn("100.64.0.208", output)
        self.assertNotIn("100.64.0.207", output)

    def test_gateway_route_rejects_missing_extra_unauthorized_disabled_or_stale_devices_and_tolerates_one_replica(self) -> None:
        def connector_devices(answers):
            return [
                device
                for device in answers["probe"]["tailnet_devices"]["devices"]
                if device["hostname"].startswith("gateway-route-")
            ]

        with self.subTest(case="one-replica"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            devices = answers["probe"]["tailnet_devices"]["devices"]
            connectors = connector_devices(answers)
            devices.remove(connectors[-1])
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 0, output)
            self.assertIn("PASS gateway-route", output)

        with self.subTest(case="all-missing"):
            answers = load_json(GATEWAY_ROUTE_FIXTURE)
            devices = answers["probe"]["tailnet_devices"]["devices"]
            devices[:] = [
                device
                for device in devices
                if device["hostname"] != "tailscale-operator"
                and not device["hostname"].startswith("gateway-route-")
            ]
            code, output, _ = self.run_command(
                ["--gate", "gateway-route"], answers=answers
            )
            self.assertEqual(code, 1, output)
            self.assertIn("FAIL gateway-route", output)
            self.assertIn(
                "no gateway-route Connector device advertises 192.168.0.240/32",
                output,
            )

        failure_cases = (
            (
                "unauthorized",
                lambda device: device.update({"authorized": False}),
                "is not authorized",
            ),
            (
                "missing-tag",
                lambda device: device.update({"tags": []}),
                "is not tagged tag:alexandria-platform",
            ),
            (
                "disabled",
                lambda device: device.update({"enabledRoutes": []}),
                "does not enable 192.168.0.240/32",
            ),
            (
                "stale-missing-route",
                lambda device: device.update({"advertisedRoutes": []}),
                "no gateway-route Connector device advertises 192.168.0.240/32",
            ),
        )
        for name, mutator, expected in failure_cases:
            with self.subTest(case=name):
                answers = load_json(GATEWAY_ROUTE_FIXTURE)
                connectors = connector_devices(answers)
                for device in connectors:
                    mutator(device)
                code, output, _ = self.run_command(
                    ["--gate", "gateway-route"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL gateway-route", output)
                self.assertIn(expected, output)

    def test_gateway_route_passes_with_offline_old_connector(self) -> None:
        answers = load_json(GATEWAY_ROUTE_FIXTURE)
        devices = answers["probe"]["tailnet_devices"]["devices"]
        live = next(
            device for device in devices if device["hostname"] == "gateway-route-0"
        )
        live["connectedToControl"] = True
        old = copy.deepcopy(live)
        old["name"] = "gateway-route-0-1.example.ts.net"
        old["connectedToControl"] = False
        devices.append(old)
        code, output, _ = self.run_command(
            ["--gate", "gateway-route"], answers=answers
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS gateway-route", output)

    def test_gateway_route_requires_tailscale_route_probe(self) -> None:
        for name, route, expected in (
            ("missing-route", {"interface": None}, "no route to 192.168.0.240"),
            (
                "wrong-interface",
                {"interface": "eth0"},
                "does not use a tailscale interface",
            ),
        ):
            with self.subTest(name=name):
                answers = load_json(GATEWAY_ROUTE_FIXTURE)
                answers["probe"]["route"] = route
                code, output, _ = self.run_command(
                    ["--gate", "gateway-route"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL gateway-route", output)
                self.assertIn(expected, output)
        for route in (
            {"error": "failed"},
            {"malformed": True},
            {"interface": ""},
            "bad",
        ):
            with self.subTest(route=route):
                answers = load_json(GATEWAY_ROUTE_FIXTURE)
                answers["probe"]["route"] = route
                code, output, _ = self.run_command(
                    ["--gate", "gateway-route"], answers=answers
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR gateway-route", output)

    def test_gateway_rejects_stale_conditions_and_wrong_listener_sets(self) -> None:
        def mutate(mutator):
            answers = copy.deepcopy(load_json(GATEWAY_FIXTURE))
            mutator(answers["requests"][GATEWAY_PATH]["body"])
            return answers

        def stale_gateway_condition(body):
            next(
                item
                for item in body["status"]["conditions"]
                if item["type"] == "Accepted"
            )["observedGeneration"] = 0

        def stale_programmed(body):
            next(
                item
                for item in body["status"]["conditions"]
                if item["type"] == "Programmed"
            ).pop("observedGeneration")

        def stale_listener_condition(body):
            next(
                item
                for item in body["status"]["listeners"][0]["conditions"]
                if item["type"] == "ResolvedRefs"
            )["observedGeneration"] = 0

        def generation_advanced(body):
            body["metadata"]["generation"] = 2

        def wrong_status_listener_name(body):
            body["status"]["listeners"][0]["name"] = "http"

        def wrong_status_listener_port(body):
            body["status"]["listeners"][0]["port"] = 8443

        def spec_listener_port(body):
            body["spec"]["listeners"][0]["port"] = 80

        def spec_extra_listener(body):
            body["spec"]["listeners"].append(
                {"name": "http", "protocol": "HTTP", "port": 80}
            )

        cases = (
            ("stale-gateway-condition", stale_gateway_condition, "observedGeneration is stale"),
            ("stale-programmed", stale_programmed, "observedGeneration is stale"),
            ("stale-listener-condition", stale_listener_condition, "observedGeneration is stale"),
            ("generation-advanced", generation_advanced, "observedGeneration is stale"),
            ("wrong-status-listener-name", wrong_status_listener_name, "status listener names do not match"),
            ("wrong-status-listener-port", wrong_status_listener_port, "status port does not match"),
            ("spec-listener-port", spec_listener_port, "spec listeners do not match"),
            ("spec-extra-listener", spec_extra_listener, "spec listeners do not match"),
        )
        for name, mutator, expected in cases:
            with self.subTest(name=name):
                code, output, _ = self.run_command(
                    ["--gate", "gateway"], answers=mutate(mutator)
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL gateway", output)
                self.assertIn(expected, output)

        answers = load_json(GATEWAY_FIXTURE)
        answers["requests"][GATEWAY_PATH]["body"]["metadata"].pop("generation")
        code, output, _ = self.run_command(
            ["--gate", "gateway"], answers=answers
        )
        self.assertEqual(code, 2, output)
        self.assertIn("ERROR gateway", output)

    def test_smoke_denials_requires_positive_control_and_network_denial_errors(self) -> None:
        for name, error, expected in (
            (
                "http-protocol-error",
                "malformed HTTP response",
                "failed with a protocol error",
            ),
            (
                "udp-unsupported",
                "unsupported protocol. udp",
                "failed with a protocol error",
            ),
            (
                "unknown-error",
                "unexpected backend text",
                "failed without a network-policy denial signature",
            ),
        ):
            with self.subTest(name=name):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                key = (
                    SMOKE_BACK_PORT_KEY
                    if "udp" in error
                    else SMOKE_INTERNET_KEY
                )
                answers["probe"]["http"]["https_requests"][key]["body"] = (
                    json.dumps({"errors": [error]})
                )
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL smoke-denials", output)
                self.assertIn(expected, output)
                self.assertNotIn(error, output)

        for name, body, expected in (
            (
                "positive-errors",
                json.dumps({"errors": ["context deadline exceeded"]}),
                "positive-control front /dial reported errors",
            ),
            (
                "positive-wrong",
                json.dumps({"responses": ["front-7f5c8d9b6f-aaaaa"]}),
                "positive-control front /dial returned an unexpected response",
            ),
        ):
            with self.subTest(name=name):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                answers["probe"]["http"]["https_requests"][SMOKE_PATH_KEY][
                    "body"
                ] = body
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL smoke-denials", output)
                self.assertIn(expected, output)

        for error in (
            "connect: connection refused",
            "network is unreachable",
            "context deadline exceeded",
        ):
            with self.subTest(denial_error=error):
                answers = load_json(SMOKE_DENIALS_FIXTURE)
                answers["probe"]["http"]["https_requests"][SMOKE_INTERNET_KEY][
                    "body"
                ] = json.dumps({"errors": [error]})
                code, output, _ = self.run_command(
                    ["--gate", "smoke-denials"], answers=answers
                )
                self.assertEqual(code, 0, output)
                self.assertIn("PASS smoke-denials", output)

        answers = load_json(SMOKE_DENIALS_FIXTURE)
        answers["probe"]["http"]["https_requests"].pop(SMOKE_PATH_KEY)
        code, output, _ = self.run_command(
            ["--gate", "smoke-denials"], answers=answers
        )
        self.assertEqual(code, 2, output)
        self.assertIn("ERROR smoke-denials", output)

    def test_split_dns_gate_checks_live_split_dns_mapping(self) -> None:
        root = self.repository_root_with_split_dns_tfvars("mapping")
        for name, mapping, expected in (
            (
                "removed",
                {},
                "effective Tailscale split DNS has no route for apps.justinhayes.me",
            ),
            (
                "wrong",
                {"apps.justinhayes.me": ["100.64.0.208"]},
                "effective Tailscale split DNS mapping for apps.justinhayes.me does not match the configured private DNS address",
            ),
            (
                "stale",
                {"apps.justinhayes.me": ["100.64.0.206"]},
                "effective Tailscale split DNS mapping for apps.justinhayes.me does not match the configured private DNS address",
            ),
            (
                "extra",
                {"apps.justinhayes.me": ["100.64.0.207", "100.64.0.208"]},
                "effective Tailscale split DNS mapping for apps.justinhayes.me has unexpected nameservers",
            ),
        ):
            with self.subTest(name=name):
                answers = load_json(SPLIT_DNS_FIXTURE)
                answers["probe"]["split_dns"] = {"mapping": mapping}
                code, output, _ = self.run_command(
                    ["--gate", "split-dns"], answers=answers, root=root
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL split-dns", output)
                self.assertIn(expected, output)
                for value in ("100.64.0.206", "100.64.0.207", "100.64.0.208"):
                    self.assertNotIn(value, output)

        for name, split_dns in (
            ("error", {"error": "failed"}),
            ("malformed", {"malformed": True}),
            ("missing-mapping", {}),
            ("bad-mapping", {"mapping": {"apps.justinhayes.me": ["not-an-ip"]}}),
        ):
            with self.subTest(probe=name):
                answers = load_json(SPLIT_DNS_FIXTURE)
                answers["probe"]["split_dns"] = split_dns
                code, output, _ = self.run_command(
                    ["--gate", "split-dns"], answers=answers, root=root
                )
                self.assertEqual(code, 2, output)
                self.assertIn("ERROR split-dns", output)
        answers = load_json(SPLIT_DNS_FIXTURE)
        answers["probe"].pop("split_dns")
        code, output, _ = self.run_command(
            ["--gate", "split-dns"], answers=answers, root=root
        )
        self.assertEqual(code, 2, output)
        self.assertIn("ERROR split-dns", output)

    def test_split_dns_status_parser_and_client(self) -> None:
        output = (
            "=== 'Use Tailscale DNS' status ===\n\n"
            "Split DNS Routes:\n"
            "  - apps.justinhayes.me            -> 100.64.0.207\n"
            "  - ts.net.                        -> 100.100.100.100\n\n"
            "Search Domains:\n"
            "  - example.ts.net\n"
        )
        mapping = self.verify.parse_tailscale_split_dns_status(output)
        self.assertEqual(
            mapping,
            {
                "apps.justinhayes.me": ["100.64.0.207"],
                "ts.net": ["100.100.100.100"],
            },
        )
        self.assertEqual(
            self.verify.parse_tailscale_split_dns_status(
                "Split DNS Routes:\n\nSearch Domains:\n"
            ),
            {},
        )
        for malformed in (
            "no routes section\n",
            "Split DNS Routes:\n  not a route\n",
            "Split DNS Routes:\n  - apps.justinhayes.me -> not-an-ip\n",
        ):
            with self.subTest(malformed=malformed):
                with self.assertRaises(ValueError):
                    self.verify.parse_tailscale_split_dns_status(malformed)

        result = mock.Mock(returncode=0, stdout=output)
        client = self.verify.TailscaleDnsStatusClient(
            runner=mock.Mock(return_value=result)
        )
        self.assertEqual(client.mapping(), mapping)
        failed = self.verify.TailscaleDnsStatusClient(
            runner=mock.Mock(return_value=mock.Mock(returncode=1, stdout=""))
        )
        with self.assertRaises(self.verify.ClusterUnreachable):
            failed.mapping()
        broken = self.verify.TailscaleDnsStatusClient(
            runner=mock.Mock(return_value=mock.Mock(returncode=0, stdout="bad"))
        )
        with self.assertRaises(self.verify.ClusterUnreachable):
            broken.mapping()

        recorded = self.verify.RecordedTailscaleDnsStatusClient(
            {"split_dns": {"output": output}}
        )
        self.assertEqual(recorded.mapping(), mapping)

    def test_split_dns_allows_public_dns_changes_for_non_app_hosts(self) -> None:
        answers = load_json(SPLIT_DNS_FIXTURE)
        for host in ("justinhayes.me", "example.com"):
            answers["probe"]["resolver"]["queries"][f"A {host}"]["answers"] = [
                {
                    "name": f"{host}.",
                    "type": "A",
                    "ttl": 0,
                    "data": "93.184.216.34",
                }
            ]
        code, output, _ = self.run_command(
            ["--gate", "split-dns"],
            answers=answers,
            root=self.repository_root_with_split_dns_tfvars("public-change"),
        )
        self.assertEqual(code, 0, output)
        self.assertIn("PASS split-dns", output)

        answers["probe"]["resolver"]["queries"]["A example.com"]["answers"][0][
            "data"
        ] = "192.168.0.240"
        code, output, _ = self.run_command(
            ["--gate", "split-dns"],
            answers=answers,
            root=self.repository_root_with_split_dns_tfvars("private-app"),
        )
        self.assertEqual(code, 1, output)
        self.assertIn("returned the private app address", output)

    def test_dns_client_requests_recursion_and_checks_response_source(self) -> None:
        def encode_name(name: str) -> bytes:
            result = bytearray()
            for label in name.rstrip(".").split("."):
                result.append(len(label))
                result.extend(label.encode("ascii"))
            result.append(0)
            return bytes(result)

        class FakeUdpSocket:
            instances = []

            def __init__(self, sender=("100.64.0.207", 53)):
                self.sent = b""
                self.sender = sender
                self.packet = b""
                self.__class__.instances.append(self)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def settimeout(self, timeout):
                self.timeout = timeout

            def sendto(self, data, address):
                self.sent = data
                self.address = address

            def recvfrom(self, size):
                del size
                query_id = struct.unpack("!H", self.sent[:2])[0]
                response = (
                    struct.pack("!HHHHHH", query_id, 0x8500, 1, 0, 0, 0)
                    + encode_name("x.apps.justinhayes.me")
                    + struct.pack("!HH", 1, 1)
                )
                return response, self.sender

        FakeUdpSocket.instances = []
        with mock.patch.object(
            self.verify.socket,
            "socket",
            side_effect=lambda *args: FakeUdpSocket(),
        ):
            result = self.verify.DnsClient(timeout=0.1).query(
                "100.64.0.207", "x.apps.justinhayes.me", "A", "udp"
            )
        self.assertEqual(result["rcode"], "NOERROR")
        sent = FakeUdpSocket.instances[0].sent
        query_id, flags, qdcount, ancount, nscount, arcount = struct.unpack(
            "!HHHHHH", sent[:12]
        )
        self.assertEqual(qdcount, 1)
        self.assertEqual(ancount, 0)
        self.assertEqual(flags & 0x0100, 0x0100)
        self.assertEqual(FakeUdpSocket.instances[0].address, ("100.64.0.207", 53))

        FakeUdpSocket.instances = []
        with mock.patch.object(
            self.verify.socket,
            "socket",
            side_effect=lambda *args: FakeUdpSocket(
                sender=("100.64.0.208", 53)
            ),
        ):
            with self.assertRaises(self.verify.ClusterUnreachable):
                self.verify.DnsClient(timeout=0.1).query(
                    "100.64.0.207", "x.apps.justinhayes.me", "A", "udp"
                )

    def test_dns_response_rejects_wrong_question_and_answer_class(self) -> None:
        def encode_name(name: str) -> bytes:
            result = bytearray()
            for label in name.rstrip(".").split("."):
                result.append(len(label))
                result.extend(label.encode("ascii"))
            result.append(0)
            return bytes(result)

        def packet(question_class: int, answer_class: int) -> bytes:
            header = struct.pack("!HHHHHH", 0x1234, 0x8500, 1, 1, 0, 0)
            question = (
                encode_name("x.apps.justinhayes.me")
                + struct.pack("!HH", 1, question_class)
            )
            answer = (
                b"\xc0\x0c"
                + struct.pack("!HHIH", 1, answer_class, 300, 4)
                + bytes([192, 168, 0, 240])
            )
            return header + question + answer

        for name, data in (
            ("question-class", packet(3, 1)),
            ("answer-class", packet(1, 3)),
        ):
            with self.subTest(name=name):
                with self.assertRaises(self.verify.ClusterUnreachable):
                    self.verify.parse_dns_response(data, 0x1234)

    def test_sanitize_redacts_tailnet_identifiers_and_tokens(self) -> None:
        token = "gh" + "p_" + "1234567890abcdef"
        cleaned = self.verify.sanitize_text(
            "address 100.64.0.207 host private-dns.example.ts.net ipv6 "
            f"fd7a:115c:a1e0::1 token {token}"
        )
        for forbidden in (
            "100.64.0.207",
            "private-dns.example.ts.net",
            "fd7a:115c:a1e0::1",
            token,
        ):
            self.assertNotIn(forbidden, cleaned)
        self.assertIn("[redacted tailnet address]", cleaned)
        self.assertIn("[redacted tailnet name]", cleaned)

    def test_reports_redact_private_identifiers_and_hostile_backend_text(self) -> None:
        sentinel = "hostile-backend-response-sentinel-0006"
        token = "gh" + "p_" + "1234567890abcdef"
        answers = load_json(SMOKE_DENIALS_FIXTURE)
        requests = answers["probe"]["http"]["https_requests"]
        requests[SMOKE_INTERNET_KEY]["body"] = json.dumps(
            {
                "errors": [
                    sentinel,
                    "100.64.0.207",
                    "private-dns.example.ts.net",
                    "fd7a:115c:a1e0::1",
                    token,
                ]
            }
        )
        requests[SMOKE_BACK_PORT_KEY]["body"] = json.dumps(
            {"responses": [sentinel]}
        )
        report_dir = self.tmp / "hostile-smoke-report"
        code, output, stderr = self.run_command(
            ["--gate", "smoke-denials"],
            answers=answers,
            report=report_dir,
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL smoke-denials", output)
        report_text = next(report_dir.glob("*-gates.md")).read_text(encoding="utf-8")
        for text in (output, stderr, report_text):
            for forbidden in (
                sentinel,
                "100.64.0.207",
                "private-dns.example.ts.net",
                "fd7a:115c:a1e0::1",
                token,
            ):
                self.assertNotIn(forbidden, text)

        split_answers = load_json(SPLIT_DNS_FIXTURE)
        split_answers["probe"]["split_dns"] = {
            "mapping": {"apps.justinhayes.me": ["100.64.0.208"]}
        }
        split_report_dir = self.tmp / "split-report-safe"
        code, output, _ = self.run_command(
            ["--gate", "split-dns"],
            answers=split_answers,
            root=self.repository_root_with_split_dns_tfvars("report-safe"),
            report=split_report_dir,
        )
        self.assertEqual(code, 1, output)
        split_report = next(split_report_dir.glob("*-gates.md")).read_text(
            encoding="utf-8"
        )
        for text in (output, split_report):
            for forbidden in (
                "100.64.0.207",
                "100.64.0.208",
                "private-dns.example.ts.net",
            ):
                self.assertNotIn(forbidden, text)

    def test_report_includes_observed_platform_component_pins(self) -> None:
        answers = passing_answers()
        pins = load_json(FIXTURE_DIR / "platform-pins-answers.json")
        answers["requests"].update(pins["requests"])
        report_dir = self.tmp / "observed-pins-report"
        code, output, _ = self.run_command(
            ["--gate", "api-reachable"],
            answers=answers,
            report=report_dir,
        )
        self.assertEqual(code, 0, output)
        report_text = next(report_dir.glob("*-gates.md")).read_text(
            encoding="utf-8"
        )
        for expected in (
            "- Component pin cert-manager chart: v1.22.0",
            "- Component pin External Secrets chart: 3.0.0",
            "- Component pin cert-manager-desec-webhook chart: 2.0.2",
            "- Component pin Tailscale Operator chart: 1.106.6",
            "- Component pin CoreDNS image: registry.k8s.io/coredns/coredns:v1.15.0@sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26",
            "- Component pin agnhost image: registry.k8s.io/e2e-test-images/agnhost:2.53@sha256:99c6b4bb4a1e1df3f0b3752168c89358794d02258ebebc26bf21c29399011a85",
        ):
            self.assertIn(expected, report_text)

        missing_dir = self.tmp / "missing-pins-report"
        code, output, _ = self.run_command(
            ["--gate", "api-reachable"],
            answers=passing_answers(),
            report=missing_dir,
        )
        self.assertEqual(code, 0, output)
        missing_text = next(missing_dir.glob("*-gates.md")).read_text(
            encoding="utf-8"
        )
        for label in self.verify.PLATFORM_PIN_LABELS:
            self.assertIn(f"- Component pin {label}: not observed", missing_text)

    def test_dns_client_parses_wire_responses(self) -> None:
        def encode_name(name: str) -> bytes:
            result = bytearray()
            for label in name.rstrip(".").split("."):
                result.append(len(label))
                result.extend(label.encode("ascii"))
            result.append(0)
            return bytes(result)

        def response(
            query_id: int,
            flags: int,
            answers: bytes = b"",
            answer_count: int = 0,
        ) -> bytes:
            header = struct.pack(
                "!HHHHHH", query_id, flags, 1, answer_count, 0, 0
            )
            question = (
                encode_name("x.apps.justinhayes.me")
                + struct.pack("!HH", 1, 1)
            )
            return header + question + answers

        def answer(rtype: int, ttl: int, rdata: bytes) -> bytes:
            return (
                b"\xc0\x0c"
                + struct.pack("!HHIH", rtype, 1, ttl, len(rdata))
                + rdata
            )

        a_packet = response(
            0x1234,
            0x8400,
            answer(1, 300, bytes([192, 168, 0, 240])),
            1,
        )
        parsed = self.verify.parse_dns_response(a_packet, 0x1234)
        self.assertEqual(parsed["rcode"], "NOERROR")
        self.assertTrue(parsed["authoritative"])
        self.assertFalse(parsed["recursion_available"])
        self.assertEqual(
            parsed["answers"],
            [
                {
                    "name": "x.apps.justinhayes.me.",
                    "type": "A",
                    "ttl": 300,
                    "data": "192.168.0.240",
                }
            ],
        )

        nodata = self.verify.parse_dns_response(response(0x1235, 0x8400), 0x1235)
        self.assertEqual(nodata["rcode"], "NOERROR")
        self.assertEqual(nodata["answers"], [])

        refused = self.verify.parse_dns_response(response(0x1236, 0x8005), 0x1236)
        self.assertEqual(refused["rcode"], "REFUSED")
        self.assertFalse(refused["authoritative"])
        self.assertFalse(refused["recursion_available"])

        aaaa_packet = response(
            0x1237,
            0x8400,
            answer(28, 300, bytes.fromhex("fd7a115ca1e000000000000000000001")),
            1,
        )
        parsed_aaaa = self.verify.parse_dns_response(aaaa_packet, 0x1237)
        self.assertEqual(parsed_aaaa["answers"][0]["type"], "AAAA")
        self.assertEqual(
            parsed_aaaa["answers"][0]["data"],
            "fd7a:115c:a1e0::1",
        )

        for name, packet, expected_id in (
            ("short", b"\x00\x01", 1),
            ("wrong-id", response(0x1238, 0x8400), 0x9999),
            ("not-response", response(0x1239, 0x0100), 0x1239),
            (
                "truncated-answer",
                response(0x123A, 0x8400, b"\xc0\x0c\x00\x01\x00", 1),
                0x123A,
            ),
            (
                "truncated-flag",
                response(0x123B, 0x8200),
                0x123B,
            ),
        ):
            with self.subTest(name=name):
                with self.assertRaises(self.verify.ClusterUnreachable):
                    self.verify.parse_dns_response(packet, expected_id)

        with self.assertRaises(self.verify.ClusterUnreachable):
            self.verify.parse_dns_response(
                a_packet, 0x1234, expected_name="other.apps.justinhayes.me"
            )
        with self.assertRaises(self.verify.ClusterUnreachable):
            self.verify.parse_dns_response(
                a_packet, 0x1234, expected_record_type="AAAA"
            )

    def talos_answers(self):
        """The passing answers as a Talos cluster gives them: kubernetes IPAM."""
        answers = passing_answers()
        answers["requests"][
            "GET /api/v1/namespaces/kube-system/configmaps/cilium-config"
        ]["body"]["data"]["ipam"] = "kubernetes"
        answers["probe"]["http"] = node_firewall_answers("talos")["probe"]["http"]
        return answers

    def two_node_answers(self):
        answers = self.talos_answers()
        requests = answers["requests"]
        requests["GET /api/v1/nodes"]["body"]["items"].pop()
        for name in ("cilium", "cilium-envoy"):
            status = requests[
                f"GET /apis/apps/v1/namespaces/kube-system/daemonsets/{name}"
            ]["body"]["status"]
            status["desiredNumberScheduled"] = 2
            status["numberReady"] = 2
        requests[
            "GET /apis/discovery.k8s.io/v1/namespaces/kube-system/endpointslices"
        ]["body"]["items"][0]["endpoints"].pop()
        pods = requests["GET /api/v1/namespaces/kube-system/pods"]["body"]["items"]
        pods.remove(
            next(pod for pod in pods if pod["spec"].get("nodeName") == "node03")
        )
        return answers

    def test_talos_bootstrap_verdict_is_granted(self) -> None:
        code, output, stderr = self.run_command(
            ["--platform", "talos", "--verdict", "BootstrapReady"],
            answers=self.talos_answers(),
        )
        self.assertEqual(code, 0, output + stderr)
        self.assertIn("BootstrapReady: granted", output)
        for gate in self.verify.BOOTSTRAP_GATES:
            self.assertIn(f"PASS {gate}", output)

    def test_talos_rejects_cluster_pool_ipam(self) -> None:
        code, output, _ = self.run_command(
            ["--platform", "talos", "--gate", "cilium-healthy"],
            answers=passing_answers(),
        )
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL cilium-healthy", output)
        self.assertIn("ipam", output)

    def test_talos_rejects_two_nodes(self) -> None:
        for gate, expected in (
            ("nodes-ready", "expected 3 Nodes, found 2"),
            ("cilium-healthy", "is not ready on 3 Nodes"),
            ("hubble-relay", "hubble-peer has 2/3 ready peers"),
            ("cross-node-connectivity", "expected 3 Cilium agent Pods, found 2"),
        ):
            with self.subTest(gate=gate):
                code, output, _ = self.run_command(
                    ["--platform", "talos", "--gate", gate],
                    answers=self.two_node_answers(),
                )
                self.assertEqual(code, 1, output)
                self.assertIn(f"FAIL {gate}", output)
                self.assertIn(expected, output)

    def test_unreadable_answers_are_evaluation_errors_on_either_platform(
        self,
    ) -> None:
        for platform in ("k3s", "talos"):
            for gate in (
                "api-reachable",
                "nodes-ready",
                "gateway-crds",
                "coredns-healthy",
                "cilium-healthy",
                "kube-proxy-replaced",
                "hubble-relay",
                "legacy-datapath-absent",
                "cross-node-connectivity",
            ):
                with self.subTest(platform=platform, gate=gate):
                    code, output, _ = self.run_command(
                        ["--platform", platform, "--gate", gate],
                        answers=load_json(FIXTURE_DIR / "unreachable-answers.json"),
                    )
                    self.assertEqual(code, 2, output)
                    self.assertIn(f"ERROR {gate}", output)

    def test_platform_default_follows_cluster_platform(self) -> None:
        for platform, expected_code, expected in (
            ("talos", 0, "PASS cilium-healthy"),
            ("k3s", 1, "FAIL cilium-healthy"),
        ):
            with self.subTest(platform=platform):
                root = self.root_with_variables(
                    cluster_platform=platform,
                    cilium_version=str(
                        yaml.safe_load(
                            (ROOT / "ansible/group_vars/all/vars.yml").read_text(
                                encoding="utf-8"
                            )
                        )["cilium_version"]
                    ),
                )
                code, output, stderr = self.run_command(
                    ["--gate", "cilium-healthy"],
                    answers=self.talos_answers(),
                    root=root,
                )
                self.assertEqual(code, expected_code, output + stderr)
                self.assertIn(expected, output)

    def test_platform_option_takes_the_admin_context_of_that_platform(self) -> None:
        root = self.root_with_variables(
            cluster_platform="k3s",
            kube_context_k3s="k3s-ansible",
            kube_context_talos="alexandria-talos",
        )
        _, output, loaded, _ = self.run_with_kubeconfigs(
            ["--platform", "talos", "--gate", "readonly-role"],
            readonly=self.readonly_kubeconfig(),
            root=root,
        )
        self.assertEqual(loaded, [("~/.kube/config", "alexandria-talos")], output)

    def test_talos_report_replaces_k3s_pin_with_talos_and_kubernetes(self) -> None:
        report_dir = self.tmp / "talos-report"
        fixed_now = datetime(2026, 12, 25, 12, 34, 56, tzinfo=timezone.utc)
        code, output, _ = self.run_command(
            ["--platform", "talos", "--gate", "api-reachable"],
            answers=self.talos_answers(),
            report=report_dir,
            now=fixed_now,
        )
        self.assertEqual(code, 0, output)
        report_text = (report_dir / "20261225T123456Z-gates.md").read_text(
            encoding="utf-8"
        )
        variables = yaml.safe_load(
            (ROOT / "ansible/group_vars/all/vars.yml").read_text(encoding="utf-8")
        )
        self.assertIn(
            f"- Component pin Talos: {variables['talos_version']}", report_text
        )
        self.assertIn(
            f"- Component pin Kubernetes: {variables['kubernetes_version']}",
            report_text,
        )
        for name in ("Cilium", "Gateway API", "Argo CD chart", "Argo CD"):
            self.assertIn(f"- Component pin {name}: ", report_text)
        self.assertNotIn("- Component pin K3s:", report_text)

    def test_mouseion_gates_judge_both_platforms_alike(self) -> None:
        def answer(key, status, body=None):
            return lambda a: a["requests"].update(
                {key: {"status": status, "body": body or {}}}
            )

        def second_pod(status, body=None):
            return lambda a: a["requests"][MOUSEION_PULL_CREATE_KEY].__setitem__(
                1, {"status": status, "body": body or {}}
            )

        namespace = "GET /api/v1/namespaces/mouseion"
        cases = (
            (
                "mouseion-boundary",
                MOUSEION_BOUNDARY_FIXTURE,
                # Talos refuses a privileged Pod by default, so a Namespace
                # without its labels must still fail.
                lambda a: a["requests"][namespace]["body"]["metadata"].update(
                    labels={}
                ),
                "Namespace labels wrong or missing",
                answer(namespace, 500),
            ),
            (
                "mouseion-bindings",
                MOUSEION_BINDINGS_FIXTURE,
                answer(MOUSEION_CA_KEY, 404),
                "ConfigMap mouseion/alexandria-ca not found",
                answer(MOUSEION_CLUSTERWIDE_KEY, 403),
            ),
            (
                "mouseion-inputs",
                MOUSEION_INPUTS_FIXTURE,
                answer(MOUSEION_STANZA_CLAIM_KEY, 404),
                "PersistentVolumeClaim mouseion/mouseion-stanza missing",
                answer(MOUSEION_STANZA_CLAIM_KEY, 500),
            ),
            (
                "mouseion-release",
                MOUSEION_RELEASE_FIXTURE,
                second_pod(403, {"message": "pods is forbidden: violates PodSecurity"}),
                "Node node02: Pod refused by Pod Security",
                second_pod(500),
            ),
            (
                "mouseion-active",
                MOUSEION_ACTIVE_FIXTURE,
                lambda a: a["requests"][namespace]["body"]["metadata"]["labels"].update(
                    {"alexandria.io/lifecycle": "admitted"}
                ),
                "alexandria.io/lifecycle",
                answer(namespace, 500),
            ),
            (
                "mouseion-deployed",
                MOUSEION_DEPLOYED_FIXTURE,
                lambda a: a["requests"][MOUSEION_STANZA_CLAIM_KEY]["body"]["status"].update(
                    phase="Pending"
                ),
                "PersistentVolumeClaim mouseion/mouseion-stanza is not Bound",
                answer(MOUSEION_PODS_KEY, 500),
            ),
            (
                "mouseion-serving",
                MOUSEION_SERVING_FIXTURE,
                lambda a: a["probe"]["http"]["https_requests"][MOUSEION_LOGIN_KEY].update(
                    status=404, body=""
                ),
                "returned HTTP 404, expected 200",
                lambda a: a["probe"]["http"]["https_requests"][
                    MOUSEION_LOGIN_KEY
                ].update({"malformed": True}),
            ),
        )
        for platform, (gate, fixture, wrong, message, unreadable) in itertools.product(
            ("k3s", "talos"), cases
        ):
            for change, expected_code, expected in (
                (lambda a: None, 0, f"PASS {gate}"),
                (wrong, 1, message),
                (unreadable, 2, f"ERROR {gate}"),
            ):
                with self.subTest(platform=platform, gate=gate, code=expected_code):
                    answers = load_json(fixture)
                    change(answers)
                    with mock.patch.object(self.verify, "MOUSEION_POLL_SECONDS", 0):
                        code, output, _ = self.run_command(
                            ["--platform", platform, "--gate", gate],
                            answers=answers,
                            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
                        )
                    self.assertEqual(code, expected_code, output)
                    self.assertIn(expected, output)

    def test_mouseion_release_needs_every_node_of_the_platform(self) -> None:
        for platform in ("k3s", "talos"):
            with self.subTest(platform=platform):
                answers = load_json(MOUSEION_RELEASE_FIXTURE)
                requests = answers["requests"]
                requests["GET /api/v1/nodes"]["body"]["items"].pop()
                # Creating a Pod would now be an evaluation error.
                del requests[MOUSEION_PULL_CREATE_KEY]
                code, output, _ = self.run_command(
                    ["--platform", platform, "--gate", "mouseion-release"],
                    answers=answers,
                )
                self.assertEqual(code, 1, output)
                self.assertIn("expected 3 named Nodes", output)

    def test_mouseion_gates_take_the_credential_of_the_platform(self) -> None:
        readonly = self.readonly_kubeconfig()
        for platform, context in (("k3s", "k3s-ansible"), ("talos", "alexandria-talos")):
            for gate, expected in (
                ("mouseion-boundary", ("~/.kube/config", context)),
                ("mouseion-active", ("~/.kube/config", context)),
                ("mouseion-bindings", ("~/.kube/config", context)),
                ("mouseion-release", ("~/.kube/config", context)),
                ("mouseion-inputs", (str(readonly), "alexandria-readonly")),
                ("mouseion-deployed", (str(readonly), "alexandria-readonly")),
                ("mouseion-serving", (str(readonly), "alexandria-readonly")),
            ):
                with self.subTest(platform=platform, gate=gate):
                    _, output, loaded, _ = self.run_with_kubeconfigs(
                        ["--platform", platform, "--gate", gate], readonly=readonly
                    )
                    self.assertEqual(loaded, [expected], output)

    def test_mouseion_verdict_and_report_on_both_platforms(self) -> None:
        def withhold(answers):
            answers["requests"][MOUSEION_DATABASE_SECRET_KEY] = {
                "status": 404,
                "body": {},
            }

        def unreadable(answers):
            answers["requests"][MOUSEION_DATABASE_SECRET_KEY] = {
                "status": 500,
                "body": {},
            }

        for platform, pins, other in (
            ("k3s", ("K3s",), "Talos"),
            ("talos", ("Talos", "Kubernetes"), "K3s"),
        ):
            for change, expected_code, result in (
                (lambda a: None, 0, "granted"),
                (withhold, 1, "withheld"),
                (unreadable, 2, "withheld"),
            ):
                with self.subTest(platform=platform, code=expected_code):
                    answers = self.build_mouseion_ready_answers()
                    change(answers)
                    name = f"mouseion-{platform}-{expected_code}"
                    with mock.patch.object(self.verify, "MOUSEION_POLL_SECONDS", 0):
                        code, output, _ = self.run_command(
                            [
                                "--platform",
                                platform,
                                "--verdict",
                                "MouseionOnboardingReady",
                            ],
                            answers=answers,
                            report=self.tmp / f"report-{name}",
                            root=self.repository_root_with_split_dns_tfvars(name),
                            now=datetime(2026, 12, 25, 12, 30, tzinfo=timezone.utc),
                        )
                    self.assertEqual(code, expected_code, output)
                    self.assertIn(f"MouseionOnboardingReady: {result}", output)
                    [report] = (self.tmp / f"report-{name}").iterdir()
                    text = report.read_text(encoding="utf-8")
                    self.assertIn("- Mouseion release probed: ", text)
                    for pin in pins:
                        self.assertIn(f"- Component pin {pin}: ", text)
                    self.assertNotIn(f"- Component pin {other}: ", text)

    def run_node_firewall(self, platform, answers):
        return self.run_command(
            ["--platform", platform, "--gate", "node-firewall"], answers=answers
        )

    def test_node_firewall_passes_when_required_and_forbidden_ports_match(
        self,
    ) -> None:
        for platform, expected in (
            (
                "k3s",
                "192.168.0.10 answers required 22, 6443; "
                "192.168.0.11 answers required 22; "
                "192.168.0.12 answers required 22; "
                "forbidden ports did not answer",
            ),
            (
                "talos",
                "192.168.0.10 answers required 6443, 50000; "
                "192.168.0.11 answers required 50000; "
                "192.168.0.12 answers required 50000; "
                "forbidden ports did not answer",
            ),
        ):
            with self.subTest(platform=platform):
                code, output, stderr = self.run_node_firewall(
                    platform, node_firewall_answers(platform)
                )
                self.assertEqual(code, 0, output + stderr)
                self.assertIn("PASS node-firewall", output)
                self.assertIn(expected, output)

    def test_node_firewall_probes_each_tcp_port_with_three_second_timeout(
        self,
    ) -> None:
        for platform, table in NODE_FIREWALL_TABLE.items():
            with self.subTest(platform=platform):
                required_ports = {
                    (address, port)
                    for address, (required, _) in table.items()
                    for port in required
                }
                calls: list[tuple[str, int, float | None]] = []

                def tcp_connect(address, port, timeout=None):
                    calls.append((address, port, timeout))
                    return (address, port) in required_ports

                context = mock.MagicMock()
                context.platform = platform
                context.tcp_connect.side_effect = tcp_connect
                passed, detail = self.verify.gate_node_firewall(context)
                self.assertTrue(passed, detail)
                expected = {
                    (address, port)
                    for address, (required, forbidden) in table.items()
                    for port in (*required, *forbidden)
                }
                self.assertEqual(
                    {(address, port) for address, port, _ in calls}, expected
                )
                self.assertTrue(all(timeout == 3.0 for _, _, timeout in calls))

    def test_node_firewall_answering_forbidden_port_fails(self) -> None:
        for platform, table in NODE_FIREWALL_TABLE.items():
            for address, (_, forbidden) in table.items():
                for port in forbidden:
                    with self.subTest(platform=platform, node=address, port=port):
                        answers = node_firewall_answers(platform)
                        answers["probe"]["http"]["tcp"][f"{address}:{port}"] = {
                            "connected": True
                        }
                        code, output, _ = self.run_node_firewall(platform, answers)
                        self.assertEqual(code, 1, output)
                        self.assertIn("FAIL node-firewall", output)
                        self.assertIn(f"{address}: answered forbidden {port}", output)

    def test_node_firewall_silent_required_port_fails(self) -> None:
        # A Node with one required port cannot lose it without looking off, so
        # only the control plane has cases.
        for platform, port in (
            (platform, port)
            for platform, table in NODE_FIREWALL_TABLE.items()
            for port in table["192.168.0.10"][0]
        ):
            for outcome in ("refused", "timeout"):
                with self.subTest(platform=platform, port=port, outcome=outcome):
                    answers = node_firewall_answers(platform)
                    answers["probe"]["http"]["tcp"][f"192.168.0.10:{port}"] = {
                        "outcome": outcome
                    }
                    code, output, _ = self.run_node_firewall(platform, answers)
                    self.assertEqual(code, 1, output)
                    self.assertIn("FAIL node-firewall", output)
                    self.assertIn(
                        f"192.168.0.10: required {port} did not answer", output
                    )

    def test_node_firewall_node_off_is_evaluation_error(self) -> None:
        for platform, table in NODE_FIREWALL_TABLE.items():
            for nodes in (*((address,) for address in table), tuple(table)):
                with self.subTest(platform=platform, nodes=nodes):
                    answers = node_firewall_answers(platform)
                    for address in nodes:
                        for port in table[address][0]:
                            answers["probe"]["http"]["tcp"][f"{address}:{port}"] = {
                                "outcome": "timeout"
                            }
                    code, output, _ = self.run_node_firewall(platform, answers)
                    self.assertEqual(code, 2, output)
                    self.assertIn("ERROR node-firewall", output)
                    self.assertIn(
                        f"no required port answered on Node(s) {', '.join(nodes)}; "
                        "Node may be off",
                        output,
                    )

    def test_node_firewall_open_port_fails_although_no_required_port_answers(
        self,
    ) -> None:
        for platform, table in NODE_FIREWALL_TABLE.items():
            for address, (required, forbidden) in table.items():
                with self.subTest(platform=platform, node=address):
                    answers = node_firewall_answers(platform)
                    tcp = answers["probe"]["http"]["tcp"]
                    for port in required:
                        tcp[f"{address}:{port}"] = {"outcome": "timeout"}
                    tcp[f"{address}:{forbidden[0]}"] = {"connected": True}
                    code, output, _ = self.run_node_firewall(platform, answers)
                    self.assertEqual(code, 1, output)
                    self.assertIn("FAIL node-firewall", output)
                    self.assertIn(f"answered forbidden {forbidden[0]}", output)

    def test_node_firewall_open_port_is_not_hidden_by_another_node_off(
        self,
    ) -> None:
        for platform, table in NODE_FIREWALL_TABLE.items():
            with self.subTest(platform=platform):
                answers = node_firewall_answers(platform)
                tcp = answers["probe"]["http"]["tcp"]
                for port in table["192.168.0.12"][0]:
                    tcp[f"192.168.0.12:{port}"] = {"outcome": "timeout"}
                tcp["192.168.0.11:10250"] = {"connected": True}
                code, output, _ = self.run_node_firewall(platform, answers)
                self.assertEqual(code, 1, output)
                self.assertIn("192.168.0.11: answered forbidden 10250", output)
                self.assertIn(
                    "no required port answered on Node(s) 192.168.0.12", output
                )

    def test_node_addresses_agree_wherever_they_are_declared(self) -> None:
        def read(name: str) -> str:
            return (ROOT / name).read_text(encoding="utf-8")

        def block(text: str, opening: str, closing: str) -> str:
            start = text.index(opening)
            return text[start : text.index(closing, start)]

        rules = self.verify.NODE_FIREWALL_RULES
        variables = yaml.safe_load(read("ansible/group_vars/all/vars.yml"))
        talos = {node["name"]: node["address"] for node in variables["talos_nodes"]}
        main = read("tofu/main.tf")
        entry = r'(node\d+) *= *\{[^}]*?{field} *= *"([0-9.]+)'
        self.assertEqual(
            dict(
                re.findall(
                    entry.replace("{field}", "address"),
                    block(main, "talos_nodes = {", "\n  }\n"),
                )
            ),
            talos,
        )
        sources = block(main, "talos_firewall_sources = [", "]")
        for address in talos.values():
            self.assertIn(f'"{address}/32"', sources)
        self.assertEqual(sorted(rules["talos"]), sorted(talos.values()))

        k3s = dict(
            re.findall(
                entry.replace("{field}", "ipv4"),
                block(read("tofu/variables.tf"), 'variable "nodes"', "\n}\n"),
            )
        )
        self.assertEqual(sorted(k3s), sorted(talos))
        children = yaml.safe_load(read("ansible/inventory.yml"))["all"]["children"]
        groups = children["k3s_cluster"]["children"]
        hosts = [host for group in groups.values() for host in group["hosts"]]
        self.assertEqual(sorted(hosts), sorted(k3s.values()))
        self.assertEqual(sorted(rules["k3s"]), sorted(k3s.values()))

    def test_node_firewall_malformed_recorded_answers_exit_two(self) -> None:
        for platform, required in (("k3s", 22), ("talos", 50000)):
            cases = (
                ("missing", lambda tcp: tcp.pop(f"192.168.0.12:{required}")),
                (
                    "unknown-outcome",
                    lambda tcp: tcp.update(
                        {"192.168.0.10:2379": {"outcome": "garbled"}}
                    ),
                ),
                (
                    "malformed-connected",
                    lambda tcp: tcp.update(
                        {"192.168.0.10:2379": {"connected": "yes"}}
                    ),
                ),
            )
            for name, mutate in cases:
                with self.subTest(platform=platform, name=name):
                    answers = node_firewall_answers(platform)
                    mutate(answers["probe"]["http"]["tcp"])
                    code, output, _ = self.run_node_firewall(platform, answers)
                    self.assertEqual(code, 2, output)
                    self.assertIn("ERROR node-firewall", output)

    def test_open_node_port_withholds_bootstrap_verdict(self) -> None:
        for platform, answers in (
            ("k3s", passing_answers()),
            ("talos", self.talos_answers()),
        ):
            with self.subTest(platform=platform):
                answers["probe"]["http"]["tcp"]["192.168.0.11:10250"] = {
                    "connected": True
                }
                code, output, _ = self.run_command(
                    ["--platform", platform, "--verdict", "BootstrapReady"],
                    answers=answers,
                )
                self.assertEqual(code, 1, output)
                self.assertIn("FAIL node-firewall", output)
                self.assertIn("BootstrapReady: withheld", output)


if __name__ == "__main__":
    unittest.main()
