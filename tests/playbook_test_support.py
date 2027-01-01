"""Helpers shared by the database and object store playbook tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from docker_harness import NFS_EXPORT_ROOT, NFS_SHARE_DIRECTORY

if TYPE_CHECKING:
    from docker_harness import DockerHarness


ROOT = Path(__file__).resolve().parents[1]


def keep_ansible_collections(environment: dict[str, str]) -> None:
    """Pin Ansible's default collection path before a test replaces HOME."""
    ansible_home = environment.get("ANSIBLE_HOME") or os.path.expanduser("~/.ansible")
    environment.setdefault(
        "ANSIBLE_COLLECTIONS_PATH",
        f"{ansible_home}/collections:/usr/share/ansible/collections",
    )


PLAY_TASK_SECTIONS = ("pre_tasks", "tasks", "post_tasks")
TASK_SECTIONS = ("block", "rescue", "always")


def tasks_with_ancestors(
    play: dict,
) -> Iterator[tuple[dict, list[dict]]]:
    """Yield each task in a play with its ancestors: the play and enclosing blocks."""
    for section in PLAY_TASK_SECTIONS:
        yield from _tasks_in_section(play.get(section) or [], [play])


def _tasks_in_section(
    tasks: list[dict], ancestors: list[dict]
) -> Iterator[tuple[dict, list[dict]]]:
    for task in tasks:
        yield task, ancestors
        for section in TASK_SECTIONS:
            yield from _tasks_in_section(
                task.get(section) or [], [*ancestors, task]
            )


def assert_secret_not_in_output(
    test_case: unittest.TestCase,
    forbidden: str,
    output: str,
    context: str = "secret material must not appear in output",
) -> None:
    """Fail without printing either the forbidden value or the inspected output."""
    if forbidden in output:
        test_case.fail(f"{context}: secret material leaked into output")

CERT_NAME = "postgres.infra.justinhayes.me"
MOUSEION_DB = "mouseion"
MOUSEION_LOGIN = "mouseion"
MOUSEION_READONLY_LOGIN = "mouseion_readonly"
MOUSEION_PASSWORD = "test-mouseion-pw"
MOUSEION_READONLY_PASSWORD = "test-mouseion-ro-pw"
OTHER_APP = "otherapp"
OTHER_DB = "otherapp"
OTHER_LOGIN = "otherapp"
OTHER_READONLY_LOGIN = "otherapp_readonly"
OTHER_PASSWORD = "test-otherapp-pw"
OTHER_READONLY_PASSWORD = "test-otherapp-ro-pw"
BWS_TEST_TOKEN = "test-bws-mouseion-token"
BWS_OTHER_TOKEN = "test-bws-otherapp-token"
MOUSEION_TOKEN_VAR = "vault_bitwarden_mouseion_machine_account_token"
OTHER_TOKEN_VAR = "vault_bitwarden_otherapp_machine_account_token"
BWS_CANARY = "test-bws-canary"
BWS_SERVER_URL = "https://vault.bitwarden.eu"


class PlaybookTestSupport:
    """Generic container, certificate, BWS and disk helpers for playbook tests."""

    def _run_baseline(
        self, harness: DockerHarness, server: str, *, remote_user: str = "root"
    ):
        return harness.run_playbook(
            "ansible/playbooks/site.yml",
            limit=server,
            remote_user=remote_user,
        )

    def _assert_server_ok(
        self,
        result,
        server: str,
        *,
        context: str,
        changed: int | None = None,
        require_recap: bool = True,
    ) -> None:
        self.assertEqual(result.returncode, 0, f"{context}\n{result.diagnostics()}")
        if require_recap:
            self.assertIn(
                server,
                result.recap,
                f"{context}: target server {server!r} missing from parsed recap\n"
                f"{result.diagnostics()}",
            )
        self.assertEqual(result.failed, 0, f"{context}\n{result.diagnostics()}")
        self.assertEqual(result.unreachable, 0, f"{context}\n{result.diagnostics()}")
        if require_recap:
            self.assertGreater(result.ok, 0, f"{context}\n{result.diagnostics()}")
        if changed is not None:
            self.assertEqual(
                result.changed,
                changed,
                f"{context}: expected changed={changed}\n{result.diagnostics()}",
            )

    def _assert_zero_changes(self, result, server: str, *, context: str) -> None:
        self._assert_server_ok(result, server, context=context, changed=0)

    def _assert_secret_not_in_output(
        self,
        forbidden: str,
        output: str,
        context: str = "secret material must not appear in output",
    ) -> None:
        assert_secret_not_in_output(self, forbidden, output, context)

    def _issue_server_cert(
        self, address: str, *, label: str, name: str | None = None
    ) -> tuple[str, str]:
        cert_name = name or CERT_NAME
        out = Path(tempfile.mkdtemp(prefix=f"{label}-", dir=self.pki_dir))
        script = ROOT / "scripts/issue-postgresql-certificate.sh"
        command = [
            "bash",
            str(script),
            "issue",
            "--ca-dir",
            str(self.ca_dir),
            "--out",
            str(out),
            "--name",
            cert_name,
            "--address",
            address,
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise RuntimeError(
                f"certificate issue failed: {command}\n{result.stdout}\n{result.stderr}"
            )
        return (out / "server.crt").read_text(encoding="utf-8"), (
            out / "server.key"
        ).read_text(encoding="utf-8")

    def _issue_short_lived_cert(
        self, address: str, days: int = 5, name: str | None = None
    ) -> tuple[str, str]:
        cert_name = name or CERT_NAME
        directory = Path(tempfile.mkdtemp(prefix="short-cert-", dir=self.pki_dir))
        key = directory / "server.key"
        csr = directory / "server.csr"
        ext = directory / "server.ext"
        cert = directory / "server.crt"
        ca_cert = self.ca_dir / "ca.crt"
        ca_key = self.ca_dir / "ca.key"
        serial = self.ca_dir / "ca.srl"
        ext.write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=serverAuth\n"
            f"subjectAltName=DNS:{cert_name},IP:{address}\n",
            encoding="utf-8",
        )
        commands = [
            [
                "openssl",
                "genpkey",
                "-algorithm",
                "EC",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-out",
                str(key),
            ],
            ["chmod", "0600", str(key)],
            [
                "openssl",
                "req",
                "-new",
                "-key",
                str(key),
                "-out",
                str(csr),
                "-subj",
                f"/CN={cert_name}",
            ],
            [
                "openssl",
                "x509",
                "-req",
                "-in",
                str(csr),
                "-CA",
                str(ca_cert),
                "-CAkey",
                str(ca_key),
                "-CAcreateserial",
                "-CAserial",
                str(serial),
                "-out",
                str(cert),
                "-days",
                str(days),
                "-sha256",
                "-extfile",
                str(ext),
            ],
            [
                "openssl",
                "verify",
                "-CAfile",
                str(ca_cert),
                "-verify_hostname",
                cert_name,
                "-verify_ip",
                address,
                str(cert),
            ],
        ]
        for command in commands:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                raise RuntimeError(
                    f"short-lived certificate setup failed: {command}\n"
                    f"{result.stdout}\n{result.stderr}"
                )
        return cert.read_text(encoding="utf-8"), key.read_text(encoding="utf-8")

    def _docker(self, *args: object, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        command = ["docker", *(str(arg) for arg in args)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        if result.returncode != 0:
            self.fail(
                f"docker command failed ({result.returncode}): {' '.join(command)}\n"
                f"{result.stdout}\n{result.stderr}"
            )
        return result

    def _wait_for_systemd(self, harness: DockerHarness, server: str, timeout: float = 180) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            result = harness.exec_in(
                server,
                ["systemctl", "is-system-running"],
                check=False,
                timeout=30,
            )
            state = result.stdout.strip()
            last = state or result.stderr.strip()
            if state in {"running", "degraded"}:
                return
            time.sleep(0.5)
        self.fail(f"systemd in {server} did not become ready: {last}")

    def _scrape_metrics(
        self,
        harness: DockerHarness,
        container: str,
        host: str,
        port: int,
        expect_substring: str,
        timeout: float = 60.0,
    ) -> str:
        script = (
            "import sys, urllib.request\n"
            "url = 'http://' + sys.argv[1] + ':' + sys.argv[2] + '/metrics'\n"
            "with urllib.request.urlopen(url, timeout=5) as response:\n"
            "    sys.stdout.write(response.read().decode('utf-8'))\n"
        )
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            result = harness.exec_in(
                container,
                ["python3", "-c", script, host, str(port)],
                check=False,
                timeout=30,
            )
            last = result.stdout + result.stderr
            if result.returncode == 0 and expect_substring in result.stdout:
                return result.stdout
            time.sleep(1.0)
        self.fail(
            f"metrics on {host}:{port} not readable: {last[:500]}"
        )

    def _install_client_tools(self, harness: DockerHarness, client: str) -> None:
        harness.exec_in(
            client,
            [
                "sh",
                "-c",
                "export DEBIAN_FRONTEND=noninteractive; "
                "apt-get update -qq && "
                "apt-get install -y -qq --no-install-recommends ca-certificates curl && "
                "install -d /etc/apt/keyrings && "
                "curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc "
                "-o /etc/apt/keyrings/pgdg.asc && "
                "printf 'deb [signed-by=/etc/apt/keyrings/pgdg.asc] "
                "https://apt.postgresql.org/pub/repos/apt trixie-pgdg main\\n' "
                "> /etc/apt/sources.list.d/pgdg.list && "
                "apt-get update -qq && "
                "apt-get install -y -qq --no-install-recommends postgresql-client-19",
            ],
            timeout=600,
        )

    def _install_s3_client_tools(self, harness: DockerHarness, container: str) -> None:
        probe = harness.exec_in(
            container,
            ["python3", "-c", "import boto3, botocore"],
            check=False,
            timeout=60,
        )
        if probe.returncode == 0:
            return
        harness.exec_in(
            container,
            [
                "sh",
                "-c",
                "export DEBIAN_FRONTEND=noninteractive; "
                "apt-get update -qq && "
                "apt-get install -y -qq --no-install-recommends "
                "ca-certificates python3-boto3",
            ],
            timeout=600,
        )

    def _write_ca_to_client(self, harness: DockerHarness, client: str) -> None:
        harness.exec_in(
            client,
            ["sh", "-c", "cat > /tmp/pg-ca.crt && chmod 0644 /tmp/pg-ca.crt"],
            input=self.ca_cert,
        )

    def _write_unrecognized_signature(self, harness: DockerHarness, server: str, device: str) -> None:
        script = (
            "import sys\n"
            "with open(sys.argv[1], 'r+b') as handle:\n"
            "    handle.seek(1080)\n"
            "    handle.write(b'\\x53\\xef')\n"
            "    handle.flush()\n"
        )
        harness.exec_in(server, ["python3", "-c", script, device])

    def _mkfs_ext4(self, device: str, label: str) -> None:
        if shutil.which("mkfs.ext4") is None:
            self.fail("mkfs.ext4 is required to prepare harness test disks")
        prefix = [] if os.geteuid() == 0 else ["sudo", "-n"]
        result = subprocess.run(
            [*prefix, "mkfs.ext4", "-q", "-F", "-L", label, str(device)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            self.fail(f"mkfs.ext4 failed for {device}: {result.stdout}\n{result.stderr}")

    def _app_token_secrets(self) -> dict[str, dict[str, str]]:
        return {
            BWS_TEST_TOKEN: {
                "mouseion.database.password": MOUSEION_PASSWORD,
                "mouseion.database-readonly.password": MOUSEION_READONLY_PASSWORD,
                "mouseion.canary.value": BWS_CANARY,
            },
            BWS_OTHER_TOKEN: {
                "otherapp.database.password": OTHER_PASSWORD,
                "otherapp.database-readonly.password": OTHER_READONLY_PASSWORD,
            },
        }

    def _mount_wrong_backup_share(
        self, harness: DockerHarness, server: str, mount_path: str
    ) -> None:
        """Mount a copy of the unmounted backup share from another export path.

        The path differs from the expected source, not the address: the kernel can
        reuse an earlier NFS mount's client and report that client's address. The
        copy keeps the share's content, so only the mount source is wrong.
        """
        wrong_path = "/wrong-share"
        wrong_directory = NFS_EXPORT_ROOT + wrong_path
        harness.exec_in(server, ["rm", "-rf", wrong_directory])
        harness.exec_in(server, ["cp", "-a", NFS_SHARE_DIRECTORY, wrong_directory])
        source = f"{harness.server_address}:{wrong_path}"
        harness.exec_in(
            server,
            ["mount", "-t", "nfs4", "-o", "vers=4.1,hard,noatime", source, mount_path],
        )
        mounted = harness.exec_in(
            server, ["findmnt", "-n", "-o", "FSTYPE,SOURCE", mount_path]
        ).stdout.split()
        self.assertEqual(mounted, ["nfs4", source])

    def _write_bws_stub(
        self,
        harness: DockerHarness,
        token_secrets: dict[str, dict[str, str]],
    ) -> tuple[Path, Path, Path]:
        directory = harness.work_dir / "bws-stub"
        directory.mkdir(parents=True, exist_ok=True)
        stub = directory / "bws"
        tokens_file = directory / "tokens.json"
        log_file = directory / "calls.log"
        log_file.write_text("", encoding="utf-8")
        tokens_file.write_text(
            json.dumps(
                {
                    token: [
                        {"key": key, "value": value}
                        for key, value in secrets.items()
                    ]
                    for token, secrets in token_secrets.items()
                }
            ),
            encoding="utf-8",
        )
        stub.write_text(
            f"#!{sys.executable}\n"
            "import hashlib, json, os, sys\n"
            "args = sys.argv[1:]\n"
            "if len(args) != 6 or args[0] != '--server-url' or "
            "args[2:] != ['secret', 'list', '-o', 'json']:\n"
            "    sys.stderr.write('unexpected bws arguments\\n')\n"
            "    raise SystemExit(2)\n"
            "if args[1] != os.environ.get('BWS_STUB_SERVER_URL'):\n"
            "    sys.stderr.write('unexpected bws server url\\n')\n"
            "    raise SystemExit(2)\n"
            "token = os.environ.get('BWS_ACCESS_TOKEN', '')\n"
            "with open(os.environ['BWS_STUB_TOKENS_FILE'], encoding='utf-8') as handle:\n"
            "    tokens = json.load(handle)\n"
            "if not token or token not in tokens:\n"
            "    sys.stderr.write('unexpected bws access token\\n')\n"
            "    raise SystemExit(2)\n"
            "with open(os.environ['BWS_STUB_LOG_FILE'], 'a', encoding='utf-8') as handle:\n"
            "    handle.write(hashlib.sha256(token.encode()).hexdigest() + '\\n')\n"
            "print(json.dumps(tokens[token]))\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return stub, tokens_file, log_file

    def _bws_env(self, tokens_file: Path, log_file: Path) -> dict[str, str]:
        return {
            "BWS_STUB_TOKENS_FILE": str(tokens_file),
            "BWS_STUB_LOG_FILE": str(log_file),
            "BWS_STUB_SERVER_URL": BWS_SERVER_URL,
        }

    def _app_extra_vars(self, harness: DockerHarness, data_device: str, stub: Path) -> dict[str, object]:
        clients = [
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": MOUSEION_DB,
                "login": MOUSEION_LOGIN,
            },
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": MOUSEION_DB,
                "login": MOUSEION_READONLY_LOGIN,
            },
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": OTHER_DB,
                "login": OTHER_LOGIN,
            },
            {
                "name": "dev01",
                "address": harness.client_address,
                "database": OTHER_DB,
                "login": OTHER_READONLY_LOGIN,
            },
        ]
        apps = [
            {
                "name": MOUSEION_DB,
                "database": MOUSEION_DB,
                "login": MOUSEION_LOGIN,
                "password_key": "mouseion.database.password",
                "connection_limit": 20,
                "token_var": MOUSEION_TOKEN_VAR,
                "read_only": {
                    "login": MOUSEION_READONLY_LOGIN,
                    "password_key": "mouseion.database-readonly.password",
                    "connection_limit": 5,
                },
            },
            {
                "name": OTHER_APP,
                "database": OTHER_DB,
                "login": OTHER_LOGIN,
                "password_key": "otherapp.database.password",
                "connection_limit": 6,
                "token_var": OTHER_TOKEN_VAR,
                "read_only": {
                    "login": OTHER_READONLY_LOGIN,
                    "password_key": "otherapp.database-readonly.password",
                    "connection_limit": 2,
                },
            },
        ]
        extra_vars = self._database_vars(harness, data_device, clients=clients, apps=apps)
        extra_vars.update(
            {
                "postgresql_bws_command": str(stub),
                "postgresql_bws_server_url": BWS_SERVER_URL,
                MOUSEION_TOKEN_VAR: BWS_TEST_TOKEN,
                OTHER_TOKEN_VAR: BWS_OTHER_TOKEN,
            }
        )
        return extra_vars
