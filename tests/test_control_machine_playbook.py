from __future__ import annotations

import base64
import io
import json
import os
import re
import shlex
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any

import jinja2
import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from docker_harness import (  # noqa: E402
    DockerHarness,
    ProvisionedImage,
    ServerImage,
    require_docker,
)

INVENTORY = ROOT / "ansible/inventory.yml"
PLAYBOOK = ROOT / "ansible/playbooks/control-machine.yml"
CONTROL_VARS = ROOT / "ansible/group_vars/control.yml"
ALL_VARS = ROOT / "ansible/group_vars/all/vars.yml"
WORKFLOW = ROOT / ".github/workflows/validate.yml"
VALIDATION_DOC = ROOT / "docs/validation/README.md"
TOFU_VERSIONS = ROOT / "tofu/versions.tofu"
EXTERNAL_TOFU_VERSIONS = ROOT / "tofu/external/versions.tofu"

SYNTAX_CHECK_COMMAND = (
    "ansible-playbook --syntax-check -i ansible/inventory.yml "
    "ansible/playbooks/control-machine.yml"
)

CONTROL_HOST = "control01"
WRONG_HOSTNAME = "dev01"
OPERATOR = "justin"
OPERATOR_HOME = f"/home/{OPERATOR}"
CONTAINER_REPO = f"{OPERATOR_HOME}/alexandria"
CONTAINER_ANSIBLE = f"{CONTAINER_REPO}/ansible"
CONTAINER_VENV = f"{OPERATOR_HOME}/.local/share/alexandria-ansible"
ROOT_VENV = "/root/.local/share/alexandria-ansible"
RECOVERY_MOUNT = "/srv/alexandria-recovery"
TAILSCALE_INTERFACE = "tailscale0"
TAILSCALE_NETNS = "tailnet"
TAILSCALE_SERVER_ADDRESS = "10.254.254.2"
TAILSCALE_PEER_ADDRESS = "10.254.254.1"
UNATTENDED_REBOOT_CONFIG = (
    "/etc/apt/apt.conf.d/51alexandria-control-unattended-upgrades"
)
TAILSCALE_NETFILTER_MARKER = (
    "/run/alexandria-control-test/tailscale-netfilter-off"
)
OPERATOR_SSH_KEY = "/root/control-test-key"
NON_SSH_PORT = 8080
STALE_SENTINEL = "ALEXANDRIA_STALE_EXTRACTION_SENTINEL"
TOOLS = ("talosctl", "kubectl", "helm", "argocd", "bws")

# The Docker fixture copies only these synthetic, repository-controlled inputs.
# Real Vault files and other ignored local files under ansible/ are never
# archived into a reusable image.
FIXTURE_INPUTS = (
    "ansible/ansible.cfg",
    "ansible/inventory.yml",
    "ansible/requirements.yml",
    "ansible/group_vars/all/vars.yml",
    "ansible/group_vars/control.yml",
    "ansible/playbooks/control-machine.yml",
    "ansible/playbooks/control-machine-check.yml",
    "ansible/playbooks/tasks/control-machine-firewall.yml",
    "tofu/versions.tofu",
)

EXPECTED_SHAS = {
    "control_talosctl_sha256": "609de34d0484df86edd70c75b6718e5de7260f11ca7b55cd68bc629d8fccd8da",
    "control_kubectl_sha256": "ce77dd448bc306a1dee7b5913fa805b2dd1d6039340b8032b17be1b1c0c79f4d",
    "control_helm_sha256": "ceb5ab7ba9f8e973a79c23fe68b5932dbf4f943cb2de0679aaf54e68794a9ffd",
    "control_argocd_sha256": "ba0626c66c1edb9f2e0b19ed3bae641c9994c915abb586e3ff226a58bd19034b",
    "control_bws_sha256": "ba8233c3a4aee5d43e3c73bbd04d99e9bc5aba13bbbfd06d89b073abe732b860",
}


def _jinja_environment() -> jinja2.Environment:
    environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
    environment.filters["regex_findall"] = (
        lambda value, pattern: re.findall(pattern, str(value))
    )
    environment.globals["lookup"] = (
        lambda kind, *args: Path(str(args[0])).read_text(encoding="utf-8")
        if kind == "file"
        else (_ for _ in ()).throw(AssertionError(f"unexpected lookup {kind}"))
    )
    return environment


def _render_value(environment: jinja2.Environment, value: Any, variables: dict) -> Any:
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
        return [_render_value(environment, item, variables) for item in value]
    if isinstance(value, dict):
        return {
            key: _render_value(environment, item, variables)
            for key, item in value.items()
        }
    return value


def render_control_vars(
    *,
    base_overrides: dict[str, Any] | None = None,
    control_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    variables = yaml.safe_load(ALL_VARS.read_text(encoding="utf-8"))
    variables.update(
        {
            "playbook_dir": str(PLAYBOOK.parent),
            "ansible_env": {"HOME": "/root"},
        }
    )
    variables.update(base_overrides or {})
    raw = yaml.safe_load(CONTROL_VARS.read_text(encoding="utf-8"))
    environment = _jinja_environment()
    for key, value in raw.items():
        if control_overrides and key in control_overrides:
            variables[key] = control_overrides[key]
            continue
        variables[key] = _render_value(environment, value, variables)
    if control_overrides:
        variables.update(control_overrides)
    return variables


def flatten_inventory_hosts(group: dict) -> set[str]:
    hosts = set((group.get("hosts") or {}).keys())
    for child in (group.get("children") or {}).values():
        hosts |= flatten_inventory_hosts(child)
    return hosts


def repo_archive(root: Path = ROOT) -> str:
    buffer = io.BytesIO()
    names = list(FIXTURE_INPUTS)
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in names:
            archive.add(root / name, arcname=name, recursive=False)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def provision_control_fixture(harness: DockerHarness, server: str) -> None:
    harness.exec_in(
        server,
        [
            "sh",
            "-c",
            "export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update -qq && "
            "apt-get install -y -qq --no-install-recommends "
            "ansible-core git iproute2 ufw; "
            f"id -u {OPERATOR} >/dev/null 2>&1 || useradd -m -s /bin/sh {OPERATOR}; "
            f"printf '{OPERATOR} ALL=(ALL) NOPASSWD:ALL\\n' "
            f"> /etc/sudoers.d/{OPERATOR}; "
            f"chmod 0440 /etc/sudoers.d/{OPERATOR}",
        ],
        timeout=900,
    )
    harness.exec_in(
        server,
        [
            "sh",
            "-c",
            f"rm -rf {CONTAINER_REPO} && mkdir -p {CONTAINER_REPO} && "
            f"base64 -d | tar -xzf - -C {CONTAINER_REPO} && "
            f"chown -R {OPERATOR}:{OPERATOR} {CONTAINER_REPO}",
        ],
        input=repo_archive(),
        timeout=120,
    )
    harness.exec_in(
        server,
        [
            "sh",
            "-c",
            "ansible-galaxy collection install --no-deps "
            f"--requirements-file {CONTAINER_REPO}/ansible/requirements.yml "
            "--collections-path /usr/share/ansible/collections",
        ],
        timeout=600,
    )


def install_tailscale_stub(
    harness: DockerHarness,
    server: str,
    backend_state: str = "Running",
    raw_status: str | None = None,
) -> None:
    status = (
        raw_status
        if raw_status is not None
        else json.dumps({"BackendState": backend_state})
    )
    marker_dir = Path(TAILSCALE_NETFILTER_MARKER).parent
    script = (
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  \"status --json\")\n"
        f"    printf '%s\\n' {shlex.quote(status)}\n"
        "    ;;\n"
        "  \"ip -4\")\n"
        f"    printf '%s\\n' {shlex.quote(TAILSCALE_SERVER_ADDRESS)}\n"
        "    ;;\n"
        "  \"set --netfilter-mode=off\")\n"
        f"    mkdir -p {shlex.quote(str(marker_dir))}\n"
        f"    : > {shlex.quote(TAILSCALE_NETFILTER_MARKER)}\n"
        "    ;;\n"
        "  version)\n"
        "    printf '%s\\n' '1.90.0'\n"
        "    ;;\n"
        "  *)\n"
        "    printf 'unsupported tailscale stub command: %s\\n' \"$*\" >&2\n"
        "    exit 1\n"
        "    ;;\n"
        "esac\n"
    )
    harness.exec_in(
        server,
        [
            "sh",
            "-c",
            "mkdir -p /usr/local/bin && "
            f"rm -f {shlex.quote(TAILSCALE_NETFILTER_MARKER)} && "
            "cat > /usr/local/bin/tailscale && "
            "chmod 0755 /usr/local/bin/tailscale",
        ],
        input=script,
    )


def authorize_operator_ssh(harness: DockerHarness, server: str) -> None:
    script = (
        "set -e; "
        f"rm -f {shlex.quote(OPERATOR_SSH_KEY)} {shlex.quote(OPERATOR_SSH_KEY)}.pub; "
        f"ssh-keygen -q -t ed25519 -N '' -C control-test "
        f"-f {shlex.quote(OPERATOR_SSH_KEY)}; "
        f"cat {shlex.quote(OPERATOR_SSH_KEY)}.pub >> "
        "/etc/ssh/harness_authorized_keys; "
        "chmod 0644 /etc/ssh/harness_authorized_keys"
    )
    harness.exec_in(server, ["sh", "-c", script])


def ssh_over_tailnet(
    harness: DockerHarness,
    server: str,
    remote: str,
    *,
    user: str = OPERATOR,
    timeout: float = 120,
) -> Any:
    command = [
        "ip",
        "netns",
        "exec",
        TAILSCALE_NETNS,
        "ssh",
        "-F",
        "/dev/null",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "PreferredAuthentications=publickey",
        "-o",
        "PasswordAuthentication=no",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "LogLevel=ERROR",
        "-i",
        OPERATOR_SSH_KEY,
        f"{user}@{TAILSCALE_SERVER_ADDRESS}",
        remote,
    ]
    return harness.exec_in(server, command, check=False, timeout=timeout)


def create_tailscale0_interface(harness: DockerHarness, server: str) -> None:
    harness.exec_in(
        server,
        [
            "sh",
            "-e",
            "-c",
            f"ip netns add {TAILSCALE_NETNS}; "
            f"ip link add {TAILSCALE_INTERFACE} type veth "
            f"peer name {TAILSCALE_NETNS}-peer; "
            f"ip link set {TAILSCALE_NETNS}-peer netns {TAILSCALE_NETNS}; "
            f"ip addr add {TAILSCALE_SERVER_ADDRESS}/30 dev {TAILSCALE_INTERFACE}; "
            f"ip link set {TAILSCALE_INTERFACE} up; "
            f"ip netns exec {TAILSCALE_NETNS} ip link set lo up; "
            f"ip netns exec {TAILSCALE_NETNS} ip link set "
            f"{TAILSCALE_NETNS}-peer up; "
            f"ip netns exec {TAILSCALE_NETNS} ip addr add "
            f"{TAILSCALE_PEER_ADDRESS}/30 dev {TAILSCALE_NETNS}-peer",
        ],
    )


def connect_from_tailnet(
    harness: DockerHarness,
    server: str,
    host: str,
    port: int,
    *,
    timeout: float = 3.0,
) -> bool:
    script = (
        "import socket, sys\n"
        "sock = socket.socket()\n"
        "sock.settimeout(float(sys.argv[3]))\n"
        "try:\n"
        "    sock.connect((sys.argv[1], int(sys.argv[2])))\n"
        "except OSError:\n"
        "    raise SystemExit(1)\n"
        "finally:\n"
        "    sock.close()\n"
    )
    result = harness.exec_in(
        server,
        [
            "ip",
            "netns",
            "exec",
            TAILSCALE_NETNS,
            "python3",
            "-c",
            script,
            host,
            str(port),
            str(timeout),
        ],
        check=False,
        timeout=timeout + 10,
    )
    return result.returncode == 0


class ControlMachinePlaybookStaticTests(unittest.TestCase):
    """The control machine playbook settings, pins and wiring without Docker."""

    def test_inventory_has_a_local_control_group_outside_standalone(self) -> None:
        inventory = yaml.safe_load(INVENTORY.read_text(encoding="utf-8"))
        control = inventory["all"]["children"]["control"]
        self.assertEqual(set(control["hosts"]), {CONTROL_HOST})
        host = control["hosts"][CONTROL_HOST]
        self.assertEqual(host["ansible_connection"], "local")
        self.assertIn("ansible_python_interpreter", host)
        standalone = inventory["all"]["children"]["standalone"]
        self.assertNotIn(CONTROL_HOST, flatten_inventory_hosts(standalone))
        self.assertNotIn(
            "control-machine.yml",
            (ROOT / "ansible/playbooks/site.yml").read_text(encoding="utf-8"),
        )

    def test_first_task_stops_unless_the_hostname_is_control01_or_control01_temp(
        self,
    ) -> None:
        plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
        self.assertEqual(len(plays), 1)
        play = plays[0]
        self.assertEqual(play["hosts"], "control")
        first = play["tasks"][0]
        assertion = first["ansible.builtin.assert"]
        conditions = assertion["that"]
        if isinstance(conditions, str):
            conditions = [conditions]
        joined = "\n".join(str(condition) for condition in conditions)
        self.assertIn("hostname", joined)
        self.assertIn("control_machine_allowed_hostnames", joined)
        variables = render_control_vars()
        self.assertEqual(
            variables["control_machine_allowed_hostnames"],
            ["control01", "control01-temp"],
        )

    def test_versions_and_checksums_come_from_their_pins(self) -> None:
        rendered = render_control_vars()
        for name, expected in EXPECTED_SHAS.items():
            self.assertEqual(rendered[name], expected, name)
        expected_urls = {
            "control_talosctl_download_url": (
                "https://github.com/siderolabs/talos/releases/download/"
                "v1.15.0/talosctl-linux-amd64"
            ),
            "control_kubectl_download_url": (
                "https://dl.k8s.io/release/v1.36.8/bin/linux/amd64/kubectl"
            ),
            "control_argocd_download_url": (
                "https://github.com/argoproj/argo-cd/releases/download/"
                "v3.6.7/argocd-linux-amd64"
            ),
            "control_helm_download_url": (
                "https://get.helm.sh/helm-v3.22.2-linux-amd64.tar.gz"
            ),
            "control_bws_download_url": (
                "https://github.com/bitwarden/sdk-sm/releases/download/"
                "bws-v2.1.0/bws-x86_64-unknown-linux-gnu-2.1.0.zip"
            ),
        }
        for name, expected in expected_urls.items():
            self.assertEqual(rendered[name], expected, name)

        changed = render_control_vars(
            base_overrides={
                "talos_version": "9.9.1",
                "kubernetes_version": "9.9.2",
                "argocd_version": "v9.9.3",
            }
        )
        self.assertIn("/v9.9.1/", changed["control_talosctl_download_url"])
        self.assertIn("/v9.9.2/", changed["control_kubectl_download_url"])
        self.assertIn("/v9.9.3/", changed["control_argocd_download_url"])

        self.assertEqual(rendered["control_tofu_version"], "1.13.13")
        external = EXTERNAL_TOFU_VERSIONS.read_text(encoding="utf-8")
        [external_version] = re.findall(r'required_version = "([^"]+)"', external)
        self.assertEqual(
            external_version,
            rendered["control_tofu_version"],
            "tofu/external/versions.tofu must agree with tofu/versions.tofu",
        )
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "versions.tofu"
            altered.write_text(
                'terraform {\n  required_version = "9.8.7"\n}\n', encoding="utf-8"
            )
            changed_tofu = render_control_vars(
                control_overrides={"control_tofu_versions_file": str(altered)}
            )
            self.assertEqual(changed_tofu["control_tofu_version"], "9.8.7")

        workflow = WORKFLOW.read_text(encoding="utf-8")
        for variable, package in (
            ("control_ansible_core_version", "ansible-core"),
            ("control_kubernetes_python_version", "kubernetes"),
        ):
            pins = set(re.findall(rf"{package}==([0-9.]+)", workflow))
            self.assertEqual(len(pins), 1, f"{package} pin must be exact in CI")
            self.assertEqual(rendered[variable], pins.pop())

        lines = CONTROL_VARS.read_text(encoding="utf-8").splitlines()
        for name in EXPECTED_SHAS:
            index = next(i for i, line in enumerate(lines) if line.startswith(f"{name}:"))
            previous = next(
                lines[i] for i in range(index - 1, -1, -1) if lines[i].strip()
            )
            self.assertIn("Renovate cannot update this SHA-256", previous, name)

    def test_recovery_share_is_mounted_with_netdev_and_nofail(self) -> None:
        rendered = render_control_vars()
        self.assertEqual(rendered["control_recovery_share_server"], "192.168.0.189")
        self.assertEqual(
            rendered["control_recovery_share_path"], "/volume1/alexandria-recovery"
        )
        self.assertEqual(
            rendered["control_recovery_share_mount_path"], RECOVERY_MOUNT
        )
        options = rendered["control_recovery_share_options"]
        self.assertIn("_netdev", options)
        self.assertIn("nofail", options)

    def test_fixture_archive_excludes_local_only_and_ignored_inputs(self) -> None:
        with tarfile.open(
            fileobj=io.BytesIO(base64.b64decode(repo_archive())), mode="r:gz"
        ) as archive:
            archived = set(archive.getnames())
        self.assertEqual(archived, set(FIXTURE_INPUTS))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in FIXTURE_INPUTS:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture\n", encoding="utf-8")
            local_only = (
                "ansible/group_vars/all/vault.yml",
                "ansible/group_vars/all/bitwarden-vault.yml",
                "ansible/vault.yml",
                "ansible/untracked-local.yml",
                "ansible/.terraform/plugin",
            )
            for name in local_only:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("local secret\n", encoding="utf-8")
            with tarfile.open(
                fileobj=io.BytesIO(base64.b64decode(repo_archive(root))),
                mode="r:gz",
            ) as archive:
                built = set(archive.getnames())
            self.assertEqual(built, set(FIXTURE_INPUTS))
            for name in local_only:
                self.assertNotIn(name, built)
                self.assertNotIn(name, archived)

    def test_pinning_policy_is_documented_and_applied(self) -> None:
        control_text = CONTROL_VARS.read_text(encoding="utf-8")
        self.assertIn("Pinning policy", control_text)
        self.assertIn("Repository-managed packages have no artifact SHA-256 pin", control_text)
        self.assertIn("signed OpenTofu repository", control_text)
        playbook_text = PLAYBOOK.read_text(encoding="utf-8")
        self.assertIn("tofu={{ control_tofu_version }}", playbook_text)
        self.assertIn("selection: hold", playbook_text)
        self.assertIn(
            "signed-by=/etc/apt/keyrings/opentofu.gpg", playbook_text
        )
        self.assertIn(
            "signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg",
            playbook_text,
        )
        requirements = yaml.safe_load(
            (ROOT / "ansible/requirements.yml").read_text(encoding="utf-8")
        )["collections"]
        self.assertTrue(requirements)
        for collection in requirements:
            self.assertEqual(collection["type"], "git")
            self.assertRegex(collection["version"], r"^[0-9a-f]{40}$")

    def test_syntax_check_is_in_the_validate_job_and_docs(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        validate_start = workflow.index("  validate:\n")
        database_start = workflow.index("  database:\n")
        self.assertIn(SYNTAX_CHECK_COMMAND, workflow[validate_start:database_start])
        self.assertIn(
            SYNTAX_CHECK_COMMAND,
            [
                line.strip()
                for line in VALIDATION_DOC.read_text(encoding="utf-8").splitlines()
            ],
        )


class ControlMachinePlaybookIntegrationTests(unittest.TestCase):
    """Run the local-connection playbook inside a harness container."""

    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.image = ServerImage()
        cls.addClassCleanup(cls.image.close)
        cls.image.build()
        cls.fixture = ProvisionedImage(
            source=cls.image.name,
            label=f"{cls.image.label}-control",
            tag=f"{cls.image.label}:control",
            setup=provision_control_fixture,
        )
        cls.addClassCleanup(cls.fixture.close)
        cls.fixture.build()

    def _run_ansible(
        self,
        harness: DockerHarness,
        server: str,
        executable: str,
        playbook: str,
        limit: str,
        *,
        extra_vars: dict[str, str] | None = None,
        timeout: float = 600,
        user: str | None = None,
    ) -> Any:
        command = [
            executable,
            "-i",
            "inventory.yml",
            f"playbooks/{playbook}",
            "--limit",
            limit,
        ]
        for key, value in (extra_vars or {}).items():
            command.extend(["-e", f"{key}={value}"])
        home = OPERATOR_HOME if user else "/root"
        script = (
            "unset SSH_CONNECTION SSH_CLIENT; "
            f"cd {shlex.quote(CONTAINER_ANSIBLE)} && "
            f"export HOME={shlex.quote(home)} ANSIBLE_NOCOLOR=1 "
            "ANSIBLE_RETRY_FILES_ENABLED=0 && "
            f"exec {shlex.join(command)}"
        )
        if user:
            docker_command = [
                "runuser",
                "-u",
                user,
                "--",
                "env",
                f"HOME={home}",
                "sh",
                "-c",
                script,
            ]
        else:
            docker_command = ["sh", "-c", script]
        return harness.exec_in(
            server, docker_command, check=False, timeout=timeout
        )

    def _run_ansible_over_tailnet(
        self,
        harness: DockerHarness,
        server: str,
        executable: str,
        playbook: str,
        limit: str,
        *,
        extra_vars: dict[str, str] | None = None,
        timeout: float = 600,
        user: str = OPERATOR,
        marker: str | None = None,
    ) -> Any:
        command = [
            executable,
            "-i",
            "inventory.yml",
            f"playbooks/{playbook}",
            "--limit",
            limit,
        ]
        for key, value in (extra_vars or {}).items():
            command.extend(["-e", f"{key}={value}"])
        home = OPERATOR_HOME if user else "/root"
        script = (
            f"cd {shlex.quote(CONTAINER_ANSIBLE)} && "
            f"export HOME={shlex.quote(home)} ANSIBLE_NOCOLOR=1 "
            "ANSIBLE_RETRY_FILES_ENABLED=0 && "
            f"{shlex.join(command)}; rc=$?; "
            + (f"echo {shlex.quote(marker)}; " if marker else "")
            + "exit $rc"
        )
        return ssh_over_tailnet(
            harness, server, script, user=user, timeout=timeout
        )

    def _recap(self, result: Any, host: str) -> dict[str, int]:
        output = result.stdout + result.stderr
        match = re.search(rf"^{re.escape(host)}\s+:\s+(.*)$", result.stdout, re.M)
        self.assertIsNotNone(match, f"missing recap for {host}\n{output}")
        assert match is not None
        return {
            key: int(value)
            for key, value in re.findall(r"(\w+)=(\d+)", match.group(1))
        }

    def test_non_root_operator_run_passes_check_mounts_share_and_second_run_changes_nothing(
        self,
    ) -> None:
        harness = DockerHarness(image=self.fixture.name, hostname=CONTROL_HOST)
        with harness:
            server = harness.start_server()
            address, path = harness.start_nfs_share(server)
            extra = {
                "control_recovery_share_server": address,
                "control_recovery_share_path": path,
            }
            client = harness.start_client("client", address=harness.client_address)
            rendered = render_control_vars()
            install_tailscale_stub(harness, server)
            create_tailscale0_interface(harness, server)
            authorize_operator_ssh(harness, server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    f"set -e; ufw --force reset >/dev/null; "
                    "ufw default deny incoming >/dev/null; "
                    "ufw default allow outgoing >/dev/null; "
                    "ufw allow 22/tcp >/dev/null; "
                    f"ufw allow {NON_SSH_PORT}/tcp >/dev/null; "
                    "ufw --force enable >/dev/null",
                ],
            )
            harness.exec_detached(
                server,
                [
                    "python3",
                    "-m",
                    "http.server",
                    str(NON_SSH_PORT),
                    "--bind",
                    "0.0.0.0",
                ],
            )
            harness.wait_for_local_port(server, NON_SSH_PORT, timeout=30.0)
            for stale in (
                f"{rendered['control_helm_extract_dir']}/linux-amd64/helm",
                f"{rendered['control_bws_extract_dir']}/bws",
            ):
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"mkdir -p {shlex.quote(str(Path(stale).parent))} && "
                        f"printf '#!/bin/sh\\necho {STALE_SENTINEL}\\n' > "
                        f"{shlex.quote(stale)} && chmod 0755 {shlex.quote(stale)}",
                    ],
                )
            self.assertTrue(
                harness.tcp_connect(
                    client, harness.server_address, 22, timeout=5.0
                ),
                "LAN SSH must work before the playbook closes it",
            )
            self.assertTrue(
                connect_from_tailnet(
                    harness, server, TAILSCALE_SERVER_ADDRESS, NON_SSH_PORT
                ),
                "the pre-existing UFW allow rule must work before the run",
            )
            first = self._run_ansible_over_tailnet(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars=extra,
                timeout=1800,
                user=OPERATOR,
                marker="FIRST_SESSION_SURVIVED",
            )
            first_output = first.stdout + first.stderr
            self.assertEqual(first.returncode, 0, first_output)
            self.assertIn("FIRST_SESSION_SURVIVED", first.stdout, first_output)
            first_recap = self._recap(first, CONTROL_HOST)
            self.assertEqual(first_recap.get("failed"), 0, first_output)
            self.assertEqual(first_recap.get("unreachable"), 0, first_output)
            self.assertGreater(first_recap.get("changed", 0), 0, first_output)

            # As scripts/recovery_bundle.py does: gpg can decrypt without its
            # agent, but cannot encrypt with a passphrase.
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "set -e; home=$(mktemp -d); echo bundle > \"$home/in\"; "
                    "echo passphrase | gpg --homedir \"$home\" --batch --no-tty "
                    "--pinentry-mode loopback --passphrase-fd 0 "
                    "--symmetric --output \"$home/out\" \"$home/in\"",
                ],
            )

            self.assertFalse(
                harness.tcp_connect(
                    client, harness.server_address, 22, timeout=3.0
                ),
                "LAN SSH must be refused after the playbook closes it",
            )
            self.assertTrue(
                connect_from_tailnet(
                    harness, server, TAILSCALE_SERVER_ADDRESS, 22
                ),
                "SSH through tailscale0 must be admitted",
            )
            self.assertFalse(
                connect_from_tailnet(
                    harness, server, TAILSCALE_SERVER_ADDRESS, NON_SSH_PORT
                ),
                "a non-SSH port on tailscale0 must be refused",
            )
            fresh = ssh_over_tailnet(harness, server, "hostname")
            self.assertEqual(
                fresh.returncode, 0, fresh.stdout + fresh.stderr
            )
            self.assertEqual(fresh.stdout.strip(), CONTROL_HOST)
            netfilter_marker = harness.exec_in(
                server,
                ["test", "-f", TAILSCALE_NETFILTER_MARKER],
                check=False,
            )
            self.assertEqual(
                netfilter_marker.returncode,
                0,
                "the playbook must disable Tailscale's netfilter mode",
            )

            ufw_status = harness.exec_in(
                server, ["ufw", "status", "verbose"]
            ).stdout
            self.assertIn("Status: active", ufw_status)
            self.assertIn(
                "Default: deny (incoming), allow (outgoing)", ufw_status
            )
            self.assertRegex(
                ufw_status,
                rf"(?m)^22/tcp\s+on\s+{TAILSCALE_INTERFACE}\s+ALLOW IN",
            )
            ufw_added = harness.exec_in(
                server, ["ufw", "show", "added"]
            ).stdout
            self.assertIn(f"on {TAILSCALE_INTERFACE}", ufw_added)
            self.assertIn("port 22", ufw_added)
            self.assertNotIn(harness.subnet, ufw_added)
            added_rules = [
                line.strip()
                for line in ufw_added.splitlines()
                if line.strip().startswith("ufw ")
            ]
            self.assertEqual(len(added_rules), 1, ufw_added)
            self.assertNotIn(str(NON_SSH_PORT), ufw_added)
            for tool in ("helm", "bws"):
                stale_check = harness.exec_in(
                    server,
                    [
                        "grep",
                        "-q",
                        STALE_SENTINEL,
                        f"/usr/local/bin/{tool}",
                    ],
                    check=False,
                )
                self.assertNotEqual(
                    stale_check.returncode,
                    0,
                    f"{tool} must come from the verified archive, not a stale extraction",
                )

            sshd = harness.exec_in(server, ["sshd", "-T"]).stdout
            sshd_settings = {}
            for line in sshd.splitlines():
                parts = line.split(None, 1)
                if len(parts) == 2:
                    sshd_settings[parts[0]] = parts[1].strip()
            for key, value in (
                ("passwordauthentication", "no"),
                ("kbdinteractiveauthentication", "no"),
                ("permitrootlogin", "no"),
                ("allowtcpforwarding", "yes"),
                ("pubkeyauthentication", "yes"),
            ):
                self.assertEqual(sshd_settings.get(key), value, sshd)

            apt_config = harness.exec_in(server, ["apt-config", "dump"]).stdout
            for setting in (
                'APT::Periodic::Update-Package-Lists "1";',
                'APT::Periodic::Unattended-Upgrade "1";',
                'Unattended-Upgrade::Automatic-Reboot "false";',
            ):
                self.assertIn(setting, apt_config)
            reboot_config = harness.exec_in(
                server, ["cat", UNATTENDED_REBOOT_CONFIG]
            ).stdout
            self.assertIn(
                'Unattended-Upgrade::Automatic-Reboot "false";',
                reboot_config,
            )
            timer = harness.exec_in(
                server, ["systemctl", "is-enabled", "apt-daily-upgrade.timer"]
            ).stdout.strip()
            self.assertEqual(timer, "enabled", timer)

            mount = harness.exec_in(
                server,
                [
                    "findmnt",
                    "--mountpoint",
                    RECOVERY_MOUNT,
                    "--noheadings",
                    "--output",
                    "TARGET,SOURCE,FSTYPE",
                ],
                check=False,
            )
            self.assertEqual(mount.returncode, 0, mount.stdout + mount.stderr)
            mount_fields = mount.stdout.split()
            self.assertEqual(mount_fields[0], RECOVERY_MOUNT)
            self.assertEqual(mount_fields[1], f"{address}:{path}")
            self.assertIn(mount_fields[2], ("nfs", "nfs4"))

            fstab = harness.exec_in(server, ["cat", "/etc/fstab"]).stdout
            entries = [
                line for line in fstab.splitlines() if RECOVERY_MOUNT in line
            ]
            self.assertEqual(len(entries), 1, fstab)
            self.assertIn(f"{address}:{path}", entries[0])
            self.assertIn("_netdev", entries[0])
            self.assertIn("nofail", entries[0])

            linked = harness.exec_in(
                server, ["readlink", "-f", "/usr/local/bin/ansible-playbook"]
            ).stdout.strip()
            self.assertEqual(
                linked, f"{CONTAINER_VENV}/bin/ansible-playbook"
            )
            owner = harness.exec_in(
                server, ["stat", "-c", "%U", CONTAINER_VENV]
            ).stdout.strip()
            self.assertEqual(owner, OPERATOR)
            for tool in TOOLS:
                metadata = harness.exec_in(
                    server,
                    ["stat", "-c", "%a", f"/usr/local/bin/{tool}"],
                    check=False,
                )
                self.assertEqual(
                    metadata.returncode,
                    0,
                    f"{tool} is not installed: {metadata.stdout}{metadata.stderr}",
                )
                self.assertEqual(metadata.stdout.strip(), "755", tool)

            installed_tofu = harness.exec_in(
                server, ["dpkg-query", "-W", "-f=${Version}", "tofu"]
            ).stdout.strip()
            self.assertEqual(installed_tofu, rendered["control_tofu_version"])
            holds = harness.exec_in(server, ["apt-mark", "showhold"]).stdout.split()
            self.assertIn("tofu", holds)
            for repository in ("opentofu.list", "tailscale.list"):
                present = harness.exec_in(
                    server,
                    ["sh", "-c", f"test -f /etc/apt/sources.list.d/{repository}"],
                    check=False,
                )
                self.assertEqual(present.returncode, 0, repository)
            venv_python = f"{CONTAINER_VENV}/bin/python"
            ansible_version = harness.exec_in(
                server, [f"{CONTAINER_VENV}/bin/ansible", "--version"]
            ).stdout
            self.assertIn(
                f"core {rendered['control_ansible_core_version']}", ansible_version
            )
            kubernetes_version = harness.exec_in(
                server,
                [
                    venv_python,
                    "-c",
                    "import importlib.metadata; "
                    "print(importlib.metadata.version('kubernetes'))",
                ],
            ).stdout.strip()
            self.assertEqual(
                kubernetes_version, rendered["control_kubernetes_python_version"]
            )

            collections = harness.exec_in(
                server,
                [
                    "/usr/local/bin/ansible-galaxy",
                    "collection",
                    "list",
                    "--format",
                    "json",
                ],
                timeout=120,
            )
            installed = set()
            for entries_by_path in json.loads(collections.stdout).values():
                installed.update(entries_by_path)
            self.assertTrue(
                {"community.general", "kubernetes.core", "ansible.posix"}.issubset(
                    installed
                ),
                collections.stdout,
            )

            check = self._run_ansible(
                harness,
                server,
                "/usr/local/bin/ansible-playbook",
                "control-machine-check.yml",
                "localhost",
                timeout=300,
                user=OPERATOR,
            )
            check_output = check.stdout + check.stderr
            self.assertEqual(check.returncode, 0, check_output)
            check_recap = self._recap(check, "localhost")
            self.assertEqual(check_recap.get("failed"), 0, check_output)

            second = self._run_ansible_over_tailnet(
                harness,
                server,
                "/usr/local/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars=extra,
                timeout=600,
                user=OPERATOR,
                marker="SECOND_SESSION_SURVIVED",
            )
            second_output = second.stdout + second.stderr
            self.assertEqual(second.returncode, 0, second_output)
            self.assertIn("SECOND_SESSION_SURVIVED", second.stdout, second_output)
            second_recap = self._recap(second, CONTROL_HOST)
            self.assertEqual(second_recap.get("failed"), 0, second_output)
            self.assertEqual(second_recap.get("unreachable"), 0, second_output)
            self.assertEqual(second_recap.get("changed"), 0, second_output)

            for command in ("docker", "podman"):
                found = harness.exec_in(
                    server,
                    ["sh", "-c", f"command -v {command}"],
                    check=False,
                )
                self.assertNotEqual(
                    found.returncode,
                    0,
                    f"{command} must not be installed: {found.stdout}",
                )
        self.assertEqual(harness.remaining_resources(), [])

    def _assert_ufw_not_enabled(self, harness: DockerHarness, server: str) -> None:
        enabled = harness.exec_in(
            server,
            [
                "sh",
                "-c",
                "test -f /etc/ufw/ufw.conf && "
                "grep -qx 'ENABLED=yes' /etc/ufw/ufw.conf",
            ],
            check=False,
        )
        self.assertNotEqual(
            enabled.returncode,
            0,
            "ufw must not be enabled after a refused run",
        )
        ufw_status = harness.exec_in(
            server,
            [
                "sh",
                "-c",
                "if command -v ufw >/dev/null 2>&1; then ufw status; fi",
            ],
            check=False,
        )
        self.assertNotIn("Status: active", ufw_status.stdout)

    def test_not_running_tailscale_stops_before_enabling_ufw(self) -> None:
        harness = DockerHarness(image=self.fixture.name, hostname=CONTROL_HOST)
        with harness:
            server = harness.start_server()
            address, path = harness.start_nfs_share(server)
            extra = {
                "control_recovery_share_server": address,
                "control_recovery_share_path": path,
            }
            client = harness.start_client("client", address=harness.client_address)
            # Start from a machine that has no collections yet, as a fresh
            # Control machine does: the first run installs them and stops at the
            # tailnet guard; only a later run loads the UFW tasks.
            harness.exec_in(
                server, ["rm", "-rf", "/usr/share/ansible/collections"]
            )
            install_tailscale_stub(harness, server, "Stopped")
            create_tailscale0_interface(harness, server)
            authorize_operator_ssh(harness, server)
            result = self._run_ansible(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars=extra,
                timeout=1800,
                user=OPERATOR,
            )
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, output)
            self.assertIn("Join the tailnet and run this playbook again.", output)
            self.assertIn("The firewall has not been changed.", output)
            self._assert_ufw_not_enabled(harness, server)
            self.assertTrue(
                harness.tcp_connect(
                    client, harness.server_address, 22, timeout=5.0
                ),
                "LAN SSH must still work when the firewall is left unchanged",
            )

            mount = harness.exec_in(
                server,
                [
                    "findmnt",
                    "--mountpoint",
                    RECOVERY_MOUNT,
                    "--noheadings",
                    "--output",
                    "TARGET,SOURCE,FSTYPE",
                ],
                check=False,
            )
            self.assertEqual(mount.returncode, 0, mount.stdout + mount.stderr)
            mount_fields = mount.stdout.split()
            self.assertEqual(mount_fields[0], RECOVERY_MOUNT)
            self.assertEqual(mount_fields[1], f"{address}:{path}")
            self.assertIn(mount_fields[2], ("nfs", "nfs4"))
            check = self._run_ansible(
                harness,
                server,
                "/usr/local/bin/ansible-playbook",
                "control-machine-check.yml",
                "localhost",
                timeout=300,
                user=OPERATOR,
            )
            check_output = check.stdout + check.stderr
            self.assertEqual(check.returncode, 0, check_output)
            check_recap = self._recap(check, "localhost")
            self.assertEqual(check_recap.get("failed"), 0, check_output)

            install_tailscale_stub(
                harness, server, raw_status='{"BackendState": '
            )
            malformed = self._run_ansible(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars=extra,
                timeout=600,
                user=OPERATOR,
            )
            malformed_output = malformed.stdout + malformed.stderr
            self.assertNotEqual(malformed.returncode, 0, malformed_output)
            self.assertIn(
                "Join the tailnet and run this playbook again.",
                malformed_output,
            )
            self.assertIn("The firewall has not been changed.", malformed_output)
            self.assertNotIn("Unexpected Exception", malformed_output)
            self._assert_ufw_not_enabled(harness, server)
            self.assertTrue(
                harness.tcp_connect(
                    client, harness.server_address, 22, timeout=5.0
                ),
                "LAN SSH must still work after malformed tailscale status",
            )

            install_tailscale_stub(harness, server)
            no_route = self._run_ansible(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars=extra,
                timeout=600,
                user=OPERATOR,
            )
            no_route_output = no_route.stdout + no_route.stderr
            self.assertNotEqual(no_route.returncode, 0, no_route_output)
            self.assertIn(
                "this playbook must be run from an SSH session",
                no_route_output,
            )
            self.assertIn(
                "The firewall has not been changed.", no_route_output
            )
            self._assert_ufw_not_enabled(harness, server)
            self.assertTrue(
                harness.tcp_connect(
                    client, harness.server_address, 22, timeout=5.0
                ),
                "LAN SSH must still work when the tailnet route proof fails",
            )
            marker = harness.exec_in(
                server,
                ["test", "-f", TAILSCALE_NETFILTER_MARKER],
                check=False,
            )
            self.assertNotEqual(
                marker.returncode,
                0,
                "Tailscale netfilter mode must not change before the route proof",
            )

            second = self._run_ansible_over_tailnet(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars=extra,
                timeout=600,
                user=OPERATOR,
                marker="FIRST_SESSION_SURVIVED",
            )
            second_output = second.stdout + second.stderr
            self.assertEqual(second.returncode, 0, second_output)
            self.assertIn("FIRST_SESSION_SURVIVED", second.stdout, second_output)
            second_recap = self._recap(second, CONTROL_HOST)
            self.assertEqual(second_recap.get("failed"), 0, second_output)
            self.assertGreater(second_recap.get("changed", 0), 0, second_output)
            self.assertFalse(
                harness.tcp_connect(
                    client, harness.server_address, 22, timeout=3.0
                ),
                "LAN SSH must be refused once tailscale is running and the firewall is applied",
            )
            self.assertTrue(
                connect_from_tailnet(
                    harness, server, TAILSCALE_SERVER_ADDRESS, 22
                ),
                "SSH through tailscale0 must be admitted after the second run",
            )
            fresh = ssh_over_tailnet(harness, server, "hostname")
            self.assertEqual(
                fresh.returncode, 0, fresh.stdout + fresh.stderr
            )
            self.assertEqual(fresh.stdout.strip(), CONTROL_HOST)
            marker = harness.exec_in(
                server,
                ["test", "-f", TAILSCALE_NETFILTER_MARKER],
                check=False,
            )
            self.assertEqual(
                marker.returncode,
                0,
                "the playbook must disable Tailscale's netfilter mode",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_wrong_checksum_stops_the_run_and_installs_no_tool(self) -> None:
        harness = DockerHarness(image=self.fixture.name, hostname=CONTROL_HOST)
        wrong = "0" * 64
        with harness:
            server = harness.start_server()
            result = self._run_ansible(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars={"control_talosctl_sha256": wrong},
                timeout=600,
            )
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, output)
            lowered = output.lower()
            self.assertIn("checksum", lowered)
            self.assertIn("did not match", lowered)
            for tool in TOOLS:
                exists = harness.exec_in(
                    server,
                    ["sh", "-c", f"test ! -e /usr/local/bin/{tool}"],
                    check=False,
                )
                self.assertEqual(
                    exists.returncode,
                    0,
                    f"{tool} must not be installed after a checksum failure",
                )
        self.assertEqual(harness.remaining_resources(), [])

    def test_wrong_archive_checksum_stops_without_installing_stale_extraction(
        self,
    ) -> None:
        harness = DockerHarness(image=self.fixture.name, hostname=CONTROL_HOST)
        wrong = "0" * 64
        with harness:
            server = harness.start_server()
            rendered = render_control_vars()
            for stale in (
                f"{rendered['control_helm_extract_dir']}/linux-amd64/helm",
                f"{rendered['control_bws_extract_dir']}/bws",
            ):
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"mkdir -p {shlex.quote(str(Path(stale).parent))} && "
                        f"printf '#!/bin/sh\\necho {STALE_SENTINEL}\\n' > "
                        f"{shlex.quote(stale)} && chmod 0755 {shlex.quote(stale)}",
                    ],
                )
            result = self._run_ansible(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars={"control_helm_sha256": wrong},
                timeout=900,
            )
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, output)
            lowered = output.lower()
            self.assertIn("checksum", lowered)
            self.assertIn("did not match", lowered)
            for tool in TOOLS:
                exists = harness.exec_in(
                    server,
                    ["sh", "-c", f"test ! -e /usr/local/bin/{tool}"],
                    check=False,
                )
                self.assertEqual(
                    exists.returncode,
                    0,
                    f"{tool} must not be installed after an archive checksum failure",
                )
            fstab = harness.exec_in(server, ["cat", "/etc/fstab"], check=False)
            self.assertNotIn(RECOVERY_MOUNT, fstab.stdout)
        self.assertEqual(harness.remaining_resources(), [])

    def test_wrong_existing_recovery_mount_stops_without_changing_state(
        self,
    ) -> None:
        harness = DockerHarness(image=self.fixture.name, hostname=CONTROL_HOST)
        with harness:
            server = harness.start_server()
            address, path = harness.start_nfs_share(server)
            extra = {
                "control_recovery_share_server": address,
                "control_recovery_share_path": path,
            }
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    f"mkdir -p {shlex.quote(RECOVERY_MOUNT)} && "
                    f"mount -t tmpfs tmpfs {shlex.quote(RECOVERY_MOUNT)}",
                ],
            )
            result = self._run_ansible(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                extra_vars=extra,
                timeout=1800,
            )
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, output)
            self.assertIn("Refusing to continue", output)
            self.assertIn("tmpfs", output)
            self.assertIn(f"{address}:{path}", output)
            self.assertIn("filesystem type nfs4", output)
            fstab = harness.exec_in(server, ["cat", "/etc/fstab"], check=False)
            self.assertNotIn(RECOVERY_MOUNT, fstab.stdout)
            self._assert_ufw_not_enabled(harness, server)
        self.assertEqual(harness.remaining_resources(), [])

    def test_another_hostname_stops_before_anything_changes(self) -> None:
        harness = DockerHarness(image=self.fixture.name, hostname=WRONG_HOSTNAME)
        with harness:
            server = harness.start_server()
            result = self._run_ansible(
                harness,
                server,
                "/usr/bin/ansible-playbook",
                "control-machine.yml",
                CONTROL_HOST,
                timeout=120,
            )
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, output)
            self.assertIn("Refusing to run", output)
            self.assertIn("control01-temp", output)
            self.assertNotIn("Install the Debian packages", output)
            for path in (
                CONTAINER_VENV,
                ROOT_VENV,
                "/var/cache/alexandria-control-downloads",
                "/etc/apt/sources.list.d/opentofu.list",
                "/etc/apt/sources.list.d/tailscale.list",
                "/usr/local/lib/alexandria-control",
                *(f"/usr/local/bin/{tool}" for tool in TOOLS),
            ):
                absent = harness.exec_in(
                    server,
                    ["sh", "-c", f"test ! -e {shlex.quote(path)}"],
                    check=False,
                )
                self.assertEqual(
                    absent.returncode,
                    0,
                    f"{path} must not exist when the hostname is refused",
                )
            mount = harness.exec_in(
                server,
                ["findmnt", "--mountpoint", RECOVERY_MOUNT],
                check=False,
            )
            self.assertNotEqual(mount.returncode, 0, mount.stdout)
            fstab = harness.exec_in(server, ["cat", "/etc/fstab"], check=False)
            self.assertNotIn(RECOVERY_MOUNT, fstab.stdout)
        self.assertEqual(harness.remaining_resources(), [])


if __name__ == "__main__":
    unittest.main()
