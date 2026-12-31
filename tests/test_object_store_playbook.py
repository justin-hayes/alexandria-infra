from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from docker_harness import (  # noqa: E402
    OBJECT_STORE_GARAGE_BINARY,
    OBJECT_STORE_GARAGE_SHA256,
    OBJECT_STORE_GARAGE_VERSION,
    OBJECT_STORE_PACKAGES,
    SUBNET_POOL,
    DockerHarness,
    HttpStub,
    PlaybookResult,
    ProvisionedImage,
    ServerImage,
    require_docker,
)
from playbook_test_support import (  # noqa: E402
    BWS_CANARY,
    BWS_OTHER_TOKEN,
    BWS_SERVER_URL,
    BWS_TEST_TOKEN,
    MOUSEION_TOKEN_VAR,
    OTHER_APP,
    OTHER_TOKEN_VAR,
    PlaybookTestSupport,
)
from shard_selection import select_shard  # noqa: E402


S3_CERT_NAME = "s3.infra.justinhayes.me"
OBJECT_KEY = "loopback-object.txt"
OBJECT_PAYLOAD = "garage-loopback-object-payload-2d1f9c"
TEST_BUCKET = "playbook-test"
TEST_KEY_NAME = "playbook-test-key"
MOUSEION_BUCKET = "mouseion"
MOUSEION_ACCESS_KEY_ID_KEY = "mouseion.object-store.access-key-id"
MOUSEION_SECRET_ACCESS_KEY_KEY = "mouseion.object-store.secret-access-key"
MOUSEION_ACCESS_KEY_ID = "GK111111111111111111111111"
MOUSEION_SECRET_KEY = "mouseion-object-secret-0123456789abcdef0123456789abcdef"
OTHER_BUCKET = "otherapp-books"
OTHER_ACCESS_KEY_ID_KEY = "otherapp.object-store.access-key-id"
OTHER_SECRET_ACCESS_KEY_KEY = "otherapp.object-store.secret-access-key"
OTHER_ACCESS_KEY_ID = "GK222222222222222222222222"
OTHER_SECRET_KEY = "otherapp-object-secret-fedcba9876543210fedcba9876543210"
RESTIC_PASSWORD = "test-object-restic-password-160"
NFS_EXPORT_PATH = "/nfs-share"
MANAGEMENT_KEY_NAME = "alexandria-management"
HEALTHCHECK_PATH = "/healthchecks/object-store-check"
HEALTHCHECK_PATH_ID = "object-store-check-id-163"
OBJECT_STORE_CERT_PATH = "/etc/ssl/alexandria/object-store.crt"
OBJECT_STORE_KEY_PATH = "/etc/ssl/alexandria/object-store.key"
CHECK_SUCCESS_FILE = "/var/lib/alexandria/object-store-check-success"
HEALTH_METRICS_FILE = "/var/lib/alexandria/metrics/health.prom"
HEALTH_CHECK_NAMES = (
    "mounts",
    "garage",
    "s3",
    "backup",
    "backup_check",
    "capacity",
    "tls",
)

# Approximate seconds per test, used only to balance CI shards and to start the
# longest tests first. Keys are "ClassName.test_method"; a test missing here still
# runs and is assumed to be of average length. Values are the averages of three CI
# runs on 2026-12-26 with one test at a time. Running four at a time makes each
# test slower, but only their relative length matters.
TEST_SECONDS = {
    "ObjectStoreClientConfigurationTests.test_mouseion_client_list_holds_only_nodes": 1,
    "ObjectStorePlaybookTests.test_expiry_rule_follows_changes_and_removal": 185,
    "ObjectStorePlaybookTests.test_expiry_rule_is_added_and_a_hand_set_rule_removed": 185,
    "ObjectStorePlaybookTests.test_key_rotation": 160,
    "ObjectStorePlaybookTests.test_retired_keys_cannot_remove_active_or_service_keys": 160,
    "ObjectStorePlaybookTests.test_app_keys_reach_only_their_own_bucket": 159,
    "ObjectStorePlaybookTests.test_existing_repository_is_reused": 156,
    "ObjectStorePlaybookTests.test_certificate_change_reloads_nginx_only": 149,
    "ObjectStorePlaybookTests.test_healthcheck_signals": 143,
    "ObjectStorePlaybookTests.test_retention_is_per_app": 134,
    "ObjectStorePlaybookTests.test_garage_restarts_unattended_and_needs_its_disk": 130,
    "ObjectStorePlaybookTests.test_listed_client_uses_verified_tls": 128,
    "ObjectStorePlaybookTests.test_removed_app_keeps_its_snapshots": 120,
    "ObjectStorePlaybookTests.test_garage_runs_on_loopback_and_is_idempotent": 118,
    "ObjectStorePlaybookTests.test_garage_metrics_reach_only_the_admitted_address": 200,
    "ObjectStorePlaybookTests.test_snapshots_are_complete_and_encrypted": 116,
    "ObjectStorePlaybookTests.test_removed_app_keeps_its_bucket": 113,
    "ObjectStorePlaybookTests.test_app_key_cannot_change_expiry": 108,
    "ObjectStorePlaybookTests.test_whole_server_restore": 106,
    "ObjectStorePlaybookTests.test_absent_share_fails_safely": 101,
    "ObjectStoreBareImageTests.test_installs_packages_and_downloads_verified_garage_binary": 98,
    "ObjectStorePlaybookTests.test_bucket_limit_refuses_writes": 97,
    "ObjectStorePlaybookTests.test_unlisted_client_is_refused": 96,
    "ObjectStorePlaybookTests.test_duplicate_resolved_bucket_ids_are_refused": 90,
    "ObjectStorePlaybookTests.test_app_secrets_are_required_and_hidden": 85,
    "ObjectStorePlaybookTests.test_restore_cleans_up": 84,
    "ObjectStorePlaybookTests.test_disk_guard_refuses_unrecognized_disks": 80,
    "ObjectStorePlaybookTests.test_live_restore_locks_bucket_writers": 80,
    "ObjectStorePlaybookTests.test_healthcheck_finishes_when_the_share_is_unreachable": 76,
    "ObjectStorePlaybookTests.test_restore_uses_both_snapshots": 76,
    "ObjectStorePlaybookTests.test_bucket_emptied_during_sync_fails_without_allow_empty": 74,
    "ObjectStorePlaybookTests.test_live_restore_only_adds": 74,
    "ObjectStorePlaybookTests.test_restore_refuses_when_capacity_would_reach_70_percent": 73,
    "ObjectStorePlaybookTests.test_weekly_check_finds_corruption": 73,
    "ObjectStorePlaybookTests.test_failed_sync_takes_no_snapshot": 72,
    "ObjectStorePlaybookTests.test_emptied_bucket_fails_and_keeps_its_snapshot": 71,
    "ObjectStorePlaybookTests.test_healthcheck_accepts_empty_bucket": 71,
    "ObjectStorePlaybookTests.test_empty_bucket_is_backed_up": 70,
    "ObjectStorePlaybookTests.test_restore_refuses_unsafe_choices": 70,
    "ObjectStorePlaybookTests.test_expired_objects_are_deleted": 69,
    "ObjectStorePlaybookTests.test_healthcheck_pings_carry_no_detail": 67,
    "ObjectStorePlaybookTests.test_backup_runs_during_check": 61,
    "ObjectStorePlaybookTests.test_backup_waits_for_restore": 61,
    "ObjectStorePlaybookTests.test_incomplete_copy_takes_no_snapshot": 61,
    "ObjectStorePlaybookTests.test_healthcheck_zero_app_buckets_still_probes_s3": 54,
    "ObjectStorePlaybookTests.test_healthcheck_reports_bucket_size_and_limit": 140,
    "ObjectStorePlaybookTests.test_machine_metrics_reach_only_the_admitted_address": 210,
    "ObjectStorePlaybookTests.test_non_exact_client_addresses_are_refused": 31,
    "ObjectStorePlaybookTests.test_invalid_app_configuration_is_refused": 28,
    "ObjectStorePlaybookTests.test_non_exact_metrics_address_is_refused": 81,
    "ObjectStoreBareImageTests.test_wrong_checksum_is_refused": 26,
    "ObjectStorePlaybookTests.test_invalid_retention_is_refused": 21,
    "ObjectStorePlaybookTests.test_invalid_expiry_is_refused": 12,
    "ObjectStorePlaybookTests.test_duplicate_resolved_key_ids_are_refused": 6,
    "ObjectStorePlaybookTests.test_missing_certificate_variables_are_named": 6,
}
DEFAULT_TEST_SECONDS = 120


def _test_classes() -> list[type[unittest.TestCase]]:
    """Return every TestCase subclass defined in this module."""
    classes = {
        value
        for value in globals().values()
        if isinstance(value, type)
        and issubclass(value, unittest.TestCase)
        and value is not unittest.TestCase
        and value.__module__ == __name__
    }
    return sorted(classes, key=lambda cls: cls.__name__)


def _test_names(loader: unittest.TestLoader) -> dict[str, tuple[type[unittest.TestCase], str]]:
    cases: dict[str, tuple[type[unittest.TestCase], str]] = {}
    for cls in _test_classes():
        for method in loader.getTestCaseNames(cls):
            cases[f"{cls.__name__}.{method}"] = (cls, method)
    return cases


def _shard_names(names: set[str], shard: str) -> set[str]:
    """Return the test names in ``shard`` ("INDEX/COUNT", counting from 1)."""
    return select_shard(
        names,
        weights=TEST_SECONDS,
        default_weight=DEFAULT_TEST_SECONDS,
        selector=shard,
        variable="OBJECT_STORE_TEST_SHARD",
    )


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Run every test, or only one shard when ``OBJECT_STORE_TEST_SHARD`` is set."""
    shard = os.environ.get("OBJECT_STORE_TEST_SHARD")
    if not shard:
        return tests
    cases = _test_names(loader)
    selected = _shard_names(set(cases), shard)
    return unittest.TestSuite(
        cases[name][0](cases[name][1]) for name in sorted(selected)
    )


_BASELINE_VERIFY_SCRIPT = r"""
set -eu
for package in ufw unattended-upgrades nginx; do
  status="$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)"
  if [ "$status" != "install ok installed" ]; then
    echo "baseline package $package is not installed: $status" >&2
    exit 1
  fi
done
grep -qx 'APT::Periodic::Update-Package-Lists "1";' /etc/apt/apt.conf.d/20auto-upgrades
grep -qx 'APT::Periodic::Unattended-Upgrade "1";' /etc/apt/apt.conf.d/20auto-upgrades
test "$(systemctl is-enabled apt-daily-upgrade.timer)" = enabled
test "$(systemctl is-active apt-daily-upgrade.timer)" = active
current_lan="$1"
baked_lan="$2"
current_rule="ufw allow from $current_lan to any port 22 proto tcp"
if [ "$baked_lan" != "$current_lan" ] && \
    ufw show added | grep -Fqx "ufw allow from $baked_lan to any port 22 proto tcp"; then
  ufw --force delete allow from "$baked_lan" to any port 22 proto tcp >/dev/null
fi
if ! ufw show added | grep -Fqx "$current_rule"; then
  ufw allow from "$current_lan" to any port 22 proto tcp >/dev/null
fi
status="$(ufw status verbose)"
printf '%s\n' "$status" | grep -qx 'Status: active'
printf '%s\n' "$status" | grep -q 'Default: deny (incoming), allow (outgoing)'
ufw show added | grep -Fqx "$current_rule"
"""


def _prepare_baseline(harness: DockerHarness, server: str) -> str:
    """Run the Standalone VM baseline once into a reusable class fixture image."""
    # Allow SSH from every harness network, because each test gets its own. Tests that
    # call _run_baseline then narrow the rule to their network.
    result = harness.run_playbook(
        "ansible/playbooks/site.yml", limit=server, extra_vars={"lan_cidr": SUBNET_POOL}
    )
    if (
        result.returncode != 0
        or result.failed != 0
        or result.unreachable != 0
        or server not in result.recap
        or result.ok <= 0
    ):
        raise RuntimeError(f"baseline playbook failed:\n{result.diagnostics()}")
    harness.exec_in(
        server,
        [
            "sh",
            "-c",
            "export DEBIAN_FRONTEND=noninteractive; "
            "apt-get install -y -qq --no-install-recommends nginx; "
            "systemctl disable --now nginx.service >/dev/null 2>&1 || true",
        ],
        timeout=600,
    )
    return SUBNET_POOL


class _ObjectStorePlaybookTestSupport(PlaybookTestSupport):
    """Shared PKI setup and helpers for object-store playbook test classes."""

    PREBAKE_OBJECT_STORE = False
    PREPARE_BASELINE = False

    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.image = ServerImage(prebake_object_store=cls.PREBAKE_OBJECT_STORE)
        cls.addClassCleanup(cls.image.close)
        cls.image.build()
        cls.pki_dir = Path(tempfile.mkdtemp(prefix="ai-object-pki-"))
        cls.addClassCleanup(shutil.rmtree, cls.pki_dir, True)
        ca_dir = cls.pki_dir / "ca"
        server_dir = cls.pki_dir / "server"
        cls.ca_dir = ca_dir
        script = ROOT / "scripts/issue-postgresql-certificate.sh"
        commands = (
            ["bash", str(script), "init-ca", "--out", str(ca_dir)],
            [
                "bash",
                str(script),
                "issue",
                "--ca-dir",
                str(ca_dir),
                "--out",
                str(server_dir),
                "--name",
                S3_CERT_NAME,
                "--address",
                "192.168.0.16",
            ],
        )
        for command in commands:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"certificate setup failed: {command}\n{result.stdout}\n{result.stderr}"
                )
        cls.ca_cert = (ca_dir / "ca.crt").read_text(encoding="utf-8")
        cls.server_cert = (server_dir / "server.crt").read_text(encoding="utf-8")
        cls.server_key = (server_dir / "server.key").read_text(encoding="utf-8")
        cls.baseline_image = cls.image.name
        cls.baseline_lan_cidr = ""
        if cls.PREPARE_BASELINE:
            fixture = ProvisionedImage(
                source=cls.image.name,
                tag=f"{cls.image.label}:baseline",
                label=f"{cls.image.label}-baseline",
                setup=_prepare_baseline,
            )
            cls.baseline_fixture = fixture
            cls.addClassCleanup(fixture.close)
            cls.baseline_image = fixture.build()
            cls.baseline_lan_cidr = fixture.build_result

    def _harness(self) -> DockerHarness:
        image = self.baseline_image if self.PREPARE_BASELINE else self.image.name
        return DockerHarness(image=image)

    def _run_baseline(
        self, harness: DockerHarness, server: str, *, remote_user: str = "root"
    ):
        if not self.PREPARE_BASELINE:
            return super()._run_baseline(
                harness, server, remote_user=remote_user
            )
        if remote_user != "root":
            raise RuntimeError("baseline image expects the root remote user")
        result = harness.exec_in(
            server,
            [
                "sh",
                "-c",
                _BASELINE_VERIFY_SCRIPT,
                "sh",
                harness.lan_cidr,
                self.baseline_lan_cidr,
            ],
            check=False,
            timeout=60,
        )
        ok = result.returncode == 0
        recap = {
            server: {
                "ok": 1 if ok else 0,
                "changed": 0,
                "unreachable": 0,
                "failed": 0 if ok else 1,
                "skipped": 0,
                "rescued": 0,
                "ignored": 0,
            }
        }
        return PlaybookResult(
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            recap=recap,
        )

    def _mouseion_app(self, harness: DockerHarness, **overrides: object) -> dict[str, object]:
        app: dict[str, object] = {
            "name": "mouseion",
            "bucket": MOUSEION_BUCKET,
            "max_size_gib": 15,
            "token_var": MOUSEION_TOKEN_VAR,
            "access_key_id_key": MOUSEION_ACCESS_KEY_ID_KEY,
            "secret_access_key_key": MOUSEION_SECRET_ACCESS_KEY_KEY,
            "clients": [{"name": "testclient", "address": harness.client_address}],
        }
        app.update(overrides)
        return app

    def _other_app(self, harness: DockerHarness, **overrides: object) -> dict[str, object]:
        app: dict[str, object] = {
            "name": OTHER_APP,
            "bucket": OTHER_BUCKET,
            "max_size_gib": 2,
            "token_var": OTHER_TOKEN_VAR,
            "access_key_id_key": OTHER_ACCESS_KEY_ID_KEY,
            "secret_access_key_key": OTHER_SECRET_ACCESS_KEY_KEY,
            "clients": [{"name": "testclient", "address": harness.client_address}],
        }
        app.update(overrides)
        return app

    def _object_store_token_secrets(
        self,
        *,
        mouseion_access_key_id: str = MOUSEION_ACCESS_KEY_ID,
        mouseion_secret_key: str = MOUSEION_SECRET_KEY,
        other_access_key_id: str = OTHER_ACCESS_KEY_ID,
        other_secret_key: str = OTHER_SECRET_KEY,
    ) -> dict[str, dict[str, str]]:
        return {
            BWS_TEST_TOKEN: {
                MOUSEION_ACCESS_KEY_ID_KEY: mouseion_access_key_id,
                MOUSEION_SECRET_ACCESS_KEY_KEY: mouseion_secret_key,
                "mouseion.canary.value": BWS_CANARY,
            },
            BWS_OTHER_TOKEN: {
                OTHER_ACCESS_KEY_ID_KEY: other_access_key_id,
                OTHER_SECRET_ACCESS_KEY_KEY: other_secret_key,
            },
        }

    def _object_store_vars(
        self,
        harness: DockerHarness,
        data_device: str,
        *,
        apps: list[dict[str, object]] | None = None,
        token_secrets: dict[str, dict[str, str]] | None = None,
        include_cert: bool = True,
        include_key: bool = True,
        **overrides: object,
    ) -> dict[str, object]:
        if apps is None:
            apps = [self._mouseion_app(harness)]
        stub, _, _ = self._write_bws_stub(
            harness, token_secrets or self._object_store_token_secrets()
        )
        values: dict[str, object] = {
            "object_store_data_device": data_device,
            "object_store_listen_address": harness.server_address,
            "object_store_apps": apps,
            "object_store_bws_command": str(stub),
            "object_store_bws_server_url": BWS_SERVER_URL,
            "object_store_backup_share_server": harness.server_address,
            "object_store_backup_share_path": NFS_EXPORT_PATH,
            "vault_object_store_restic_password": RESTIC_PASSWORD,
            "vault_object_store_healthchecks_url": "http://127.0.0.1:9/healthchecks",
            MOUSEION_TOKEN_VAR: BWS_TEST_TOKEN,
            OTHER_TOKEN_VAR: BWS_OTHER_TOKEN,
        }
        if include_cert:
            values["vault_object_store_server_cert"] = self.server_cert
        if include_key:
            values["vault_object_store_server_key"] = self.server_key
        values.update(overrides)
        return values

    def _run_object_store(
        self,
        harness: DockerHarness,
        server: str,
        extra_vars: dict[str, object],
        *,
        timeout: float = 900,
        verbosity: int = 0,
        extra_env: dict[str, str] | None = None,
    ):
        stub_dir = harness.work_dir / "bws-stub"
        env: dict[str, str] = {}
        if (stub_dir / "tokens.json").is_file():
            env.update(
                self._bws_env(stub_dir / "tokens.json", stub_dir / "calls.log")
            )
        if extra_env:
            env.update(extra_env)
        return harness.run_playbook(
            "ansible/playbooks/object-store.yml",
            groups={"standalone": [server], "object_store": [server]},
            limit=server,
            extra_vars=extra_vars,
            timeout=timeout,
            verbosity=verbosity,
            extra_env=env or None,
        )


class ObjectStoreClientConfigurationTests(unittest.TestCase):
    """Check the real group variables without Docker."""

    def test_mouseion_client_list_holds_only_nodes(self) -> None:
        node_variables = yaml.safe_load(
            (ROOT / "ansible/group_vars/all/vars.yml").read_text(encoding="utf-8")
        )
        object_store = yaml.safe_load(
            (ROOT / "ansible/group_vars/object_store.yml").read_text(
                encoding="utf-8"
            )
        )
        nodes = {
            node["name"]: str(node["address"])
            for node in node_variables["talos_nodes"]
        }
        self.assertEqual(
            sorted(nodes),
            ["node01", "node02", "node03"],
            "talos_nodes must list the three Nodes",
        )
        apps = {app["name"]: app for app in object_store["object_store_apps"]}
        self.assertIn("mouseion", apps)
        entries = apps["mouseion"]["clients"]
        clients = {client["name"]: str(client["address"]) for client in entries}
        self.assertEqual(
            len(entries),
            len(clients),
            "each client entry must have a unique name",
        )
        self.assertEqual(clients, nodes)


class ObjectStorePlaybookTests(_ObjectStorePlaybookTestSupport, unittest.TestCase):
    PREBAKE_OBJECT_STORE = True
    PREPARE_BASELINE = True

    def _garage_cli(self, harness: DockerHarness, server: str, *args: object):
        return harness.exec_in(
            server,
            ["/usr/local/bin/garage", *[str(arg) for arg in args]],
            check=False,
            timeout=60,
        )

    def _wait_for_garage(
        self, harness: DockerHarness, server: str, timeout: float = 90
    ) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            state = harness.exec_in(
                server, ["systemctl", "is-active", "garage.service"], check=False
            )
            active = state.stdout.strip()
            health = self._garage_cli(harness, server, "health")
            if (
                active == "active"
                and health.returncode == 0
                and harness.tcp_connect(server, "127.0.0.1", 3900, timeout=1.0)
                and harness.tcp_connect(server, "127.0.0.1", 3901, timeout=1.0)
            ):
                return
            last = (
                f"service={active!r} health={health.returncode} "
                f"health_output={(health.stdout + health.stderr).strip()!r}"
            )
            time.sleep(0.5)
        logs = harness.exec_in(
            server,
            ["journalctl", "--no-pager", "-n", "60", "-u", "garage.service"],
            check=False,
        )
        self.fail(
            f"Garage in {server} did not become ready: {last}\n"
            f"{logs.stdout}\n{logs.stderr}"
        )

    def _create_bucket_and_key(
        self, harness: DockerHarness, server: str
    ) -> tuple[str, str, str]:
        bucket = self._garage_cli(harness, server, "bucket", "create", TEST_BUCKET)
        self.assertEqual(
            bucket.returncode, 0, bucket.stdout + bucket.stderr
        )
        created = self._garage_cli(harness, server, "key", "create", TEST_KEY_NAME)
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        key_id = self._garage_cli(
            harness, server, "key", "info", "--key-id", TEST_KEY_NAME
        )
        self.assertEqual(key_id.returncode, 0, key_id.stdout + key_id.stderr)
        secret = self._garage_cli(
            harness, server, "key", "info", "--secret-key", TEST_KEY_NAME
        )
        self.assertEqual(secret.returncode, 0, secret.stdout + secret.stderr)
        access_key = key_id.stdout.strip()
        secret_key = secret.stdout.strip()
        self.assertTrue(access_key)
        self.assertTrue(secret_key)
        allowed = self._garage_cli(
            harness,
            server,
            "bucket",
            "allow",
            "--read",
            "--write",
            "--key",
            access_key,
            TEST_BUCKET,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        return TEST_BUCKET, access_key, secret_key

    def _s3_object(
        self,
        harness: DockerHarness,
        server: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        *,
        put: bool,
        object_key: str = OBJECT_KEY,
        payload: str = OBJECT_PAYLOAD,
    ) -> str:
        script = """
import os
import boto3
from botocore.config import Config

client = boto3.client(
    "s3",
    endpoint_url="http://127.0.0.1:3900",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    config=Config(
        s3={"addressing_style": "path"},
        retries={"max_attempts": 2},
    ),
)
if os.environ["S3_PUT"] == "1":
    client.put_object(
        Bucket=os.environ["S3_BUCKET"],
        Key=os.environ["S3_KEY"],
        Body=os.environ["S3_PAYLOAD"].encode(),
    )
response = client.get_object(
    Bucket=os.environ["S3_BUCKET"],
    Key=os.environ["S3_KEY"],
)
body = response["Body"].read().decode()
if body != os.environ["S3_PAYLOAD"]:
    raise SystemExit("object payload mismatch")
print(body)
"""
        result = harness.exec_in(
            server,
            ["python3", "-c", script],
            check=False,
            timeout=60,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_BUCKET": bucket,
                "S3_KEY": object_key,
                "S3_PAYLOAD": payload,
                "S3_PUT": "1" if put else "0",
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_missing_certificate_variables_are_named(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            missing_both = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    include_cert=False,
                    include_key=False,
                ),
            )
            self.assertNotEqual(missing_both.returncode, 0, missing_both.diagnostics())
            output = missing_both.stdout + missing_both.stderr
            self.assertIn("vault_object_store_server_cert", output)
            self.assertIn("vault_object_store_server_key", output)
            self.assertNotIn("vault_postgresql_ca_key", output)

            missing_key = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    include_cert=True,
                    include_key=False,
                ),
            )
            self.assertNotEqual(missing_key.returncode, 0, missing_key.diagnostics())
            output = missing_key.stdout + missing_key.stderr
            self.assertIn("vault_object_store_server_key", output)
            self.assertNotIn("vault_object_store_server_cert", output)

            untouched = harness.exec_in(
                server,
                ["sh", "-c", "test ! -e /etc/ssl/alexandria/object-store.key"],
                check=False,
            )
            self.assertEqual(untouched.returncode, 0)
        self.assertEqual(harness.remaining_resources(), [])

    def test_non_exact_client_addresses_are_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            for address in (
                harness.subnet,
                "0.0.0.0/0",
                "192.168.0.0/24",
                "192.168.0.*",
                "dev01",
                "192.168.0",
                "192.168.0.256",
                "192.168.0.1/31",
                "0.0.0.0",
                "255.255.255.255",
                "fe80::1",
            ):
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(
                        harness,
                        "/dev/does-not-exist",
                        apps=[
                            self._mouseion_app(
                                harness,
                                clients=[{"name": "dev01", "address": address}],
                            )
                        ],
                    ),
                )
                self.assertNotEqual(result.returncode, 0, f"{address}\n{result.diagnostics()}")
                output = result.stdout + result.stderr
                self.assertIn("exact IPv4", output)
                self.assertIn("address ranges are refused", output)

            accepted = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    apps=[
                        self._mouseion_app(
                            harness,
                            clients=[
                                {
                                    "name": "dev01",
                                    "address": harness.client_address + "/32",
                                }
                            ],
                        )
                    ],
                ),
            )
            self.assertNotEqual(accepted.returncode, 0, accepted.diagnostics())
            self.assertNotIn("exact IPv4", accepted.stdout + accepted.stderr)
            self.assertIn(
                "existing block device", accepted.stdout + accepted.stderr
            )

            for path in (
                "/etc/nginx/conf.d/alexandria-object-store.conf",
                "/etc/ssl/alexandria/object-store.key",
            ):
                untouched = harness.exec_in(
                    server,
                    ["sh", "-c", f"test ! -e {path}"],
                    check=False,
                )
                self.assertEqual(untouched.returncode, 0, path)
        self.assertEqual(harness.remaining_resources(), [])

    def test_machine_metrics_reach_only_the_admitted_address(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            admitted = harness.start_client(
                "admitted", address=harness.client_address
            )
            other_address = harness.address(21)
            other = harness.start_client("other", address=other_address)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            for command in (
                ["ufw", "allow", "9100/tcp"],
                ["ufw", "allow", "9100/udp"],
                ["ufw", "allow", "9100", "comment", "node03 metrics"],
                [
                    "ufw",
                    "allow",
                    "from",
                    "203.0.113.50",
                    "to",
                    "any",
                    "port",
                    "9100",
                    "proto",
                    "tcp",
                ],
                ["ufw", "allow", "3903"],
            ):
                harness.exec_in(server, command, timeout=30)

            extra_vars = self._object_store_vars(harness, disk.device)
            extra_vars["metrics_client_address"] = harness.client_address
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="machine metrics first run")

            metrics = self._scrape_metrics(
                harness, admitted, harness.server_address, 9100, "node_uname_info"
            )
            self.assertIn("node_uname_info", metrics)
            self.assertIn('name="prometheus-node-exporter.service"', metrics)
            self.assertNotIn(
                'name="alexandria-object-store-healthcheck.service"', metrics
            )
            self.assertFalse(
                harness.tcp_connect(
                    other, harness.server_address, 9100, timeout=3.0
                ),
                "another client must not reach port 9100",
            )

            metrics_ports = (9100, 3903)

            def metrics_firewall_rules() -> list[str]:
                added = harness.exec_in(server, ["ufw", "show", "added"]).stdout
                return sorted(
                    line
                    for line in added.splitlines()
                    if any(
                        re.search(rf"(?:^|[\s/]){port}(?:[/\s]|$)", line)
                        for port in metrics_ports
                    )
                )

            expected_metrics_rules = sorted(
                f"ufw allow from {harness.client_address} to {harness.server_address} "
                f"port {port} proto tcp comment 'node03 metrics'"
                for port in metrics_ports
            )
            self.assertEqual(
                metrics_firewall_rules(),
                expected_metrics_rules,
                "only the exact metrics firewall rules may remain",
            )
            repeat = self._run_object_store(harness, server, extra_vars)
            self._assert_zero_changes(
                repeat, server, context="machine metrics second run"
            )
            self.assertEqual(
                metrics_firewall_rules(),
                expected_metrics_rules,
                "the exact metrics firewall rules must be idempotent",
            )

            def app_firewall_rules() -> list[str]:
                added = harness.exec_in(server, ["ufw", "show", "added"]).stdout
                return sorted(
                    line for line in added.splitlines() if "port 443" in line
                )

            app_rules_before = app_firewall_rules()
            self.assertTrue(app_rules_before, "the app client firewall rule must exist")

            changed_vars = dict(extra_vars)
            changed_vars["metrics_client_address"] = other_address
            second = self._run_object_store(harness, server, changed_vars)
            self._assert_server_ok(
                second, server, context="machine metrics address change"
            )
            self.assertGreater(second.changed, 0, second.diagnostics())
            self.assertFalse(
                harness.tcp_connect(
                    admitted, harness.server_address, 9100, timeout=3.0
                ),
                "the old metrics address must be refused after the address changes",
            )
            self.assertTrue(
                harness.tcp_connect(other, harness.server_address, 9100, timeout=3.0),
                "the new metrics address must reach port 9100",
            )
            expected_changed_metrics_rules = sorted(
                f"ufw allow from {other_address} to {harness.server_address} "
                f"port {port} proto tcp comment 'node03 metrics'"
                for port in metrics_ports
            )
            self.assertEqual(
                metrics_firewall_rules(),
                expected_changed_metrics_rules,
                "the changed address must replace the metrics firewall rules",
            )
            self.assertEqual(
                app_firewall_rules(),
                app_rules_before,
                "changing metrics_client_address must not change app client rules",
            )

            harness.stop_nfs_share(server)
            harness.restart_container(server, timeout=120)
            self._wait_for_systemd(harness, server)
            after_metrics = self._scrape_metrics(
                harness, other, harness.server_address, 9100, "node_uname_info", 90
            )
            self.assertIn("node_uname_info", after_metrics)
            after = harness.exec_in(
                server,
                [
                    "systemctl",
                    "show",
                    "-p",
                    "After",
                    "prometheus-node-exporter.service",
                ],
            ).stdout
            self.assertIn("network-online.target", after)
        self.assertEqual(harness.remaining_resources(), [])

    def test_non_exact_metrics_address_is_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            for address in ("192.168.0.0/24", f"{harness.client_address}\n"):
                variables = self._object_store_vars(harness, "/dev/does-not-exist")
                variables["metrics_client_address"] = address
                result = self._run_object_store(harness, server, variables)
                self.assertNotEqual(
                    result.returncode, 0, f"{address!r}\n{result.diagnostics()}"
                )
                self.assertIn("exact IPv4", result.stdout + result.stderr)
        self.assertEqual(harness.remaining_resources(), [])

    def _write_trusted_ca(self, harness: DockerHarness, client: str) -> None:
        harness.exec_in(
            client,
            [
                "sh",
                "-c",
                "cat > /tmp/object-store-ca.crt && chmod 0644 /tmp/object-store-ca.crt",
            ],
            input=self.ca_cert,
        )

    def _assert_object_store_name_answers(
        self, harness: DockerHarness, server: str
    ) -> None:
        script = """
import socket
import sys

name = sys.argv[1]
expected = sys.argv[2]
infos = socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM)
addresses = sorted({info[4][0] for info in infos})
if expected not in addresses:
    raise SystemExit("resolved " + ",".join(addresses))
with socket.create_connection((name, 443), timeout=5):
    pass
print(expected)
"""
        result = harness.exec_in(
            server,
            [
                "python3",
                "-c",
                script,
                S3_CERT_NAME,
                harness.server_address,
            ],
            check=False,
            timeout=30,
        )
        self.assertEqual(
            result.returncode,
            0,
            "the object store TLS name did not resolve and answer: "
            + result.stdout
            + result.stderr,
        )

    def _wait_for_nginx(
        self, harness: DockerHarness, server: str, timeout: float = 60
    ) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            state = harness.exec_in(
                server, ["systemctl", "is-active", "nginx.service"], check=False
            )
            active = state.stdout.strip()
            if active == "active" and harness.tcp_connect(
                server, harness.server_address, 443, timeout=1.0
            ):
                return
            last = f"service={active!r}"
            time.sleep(0.5)
        logs = harness.exec_in(
            server,
            ["journalctl", "--no-pager", "-n", "60", "-u", "nginx.service"],
            check=False,
        )
        self.fail(
            f"nginx in {server} did not become ready: {last}\n"
            f"{logs.stdout}\n{logs.stderr}"
        )

    def _s3_over_tls(
        self,
        harness: DockerHarness,
        client: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        *,
        use_ca: bool,
        put: bool = True,
        object_key: str = "verified-tls-object.bin",
    ):
        script = """
import hashlib
import os
import boto3
from botocore.config import Config

verify = os.environ["S3_CA_PATH"] if os.environ["S3_USE_CA"] == "1" else True
client = boto3.client(
    "s3",
    endpoint_url="https://s3.infra.justinhayes.me:443",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    verify=verify,
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=10,
        read_timeout=120,
        retries={"max_attempts": 1},
    ),
)
size = 20 * 1024 * 1024
unit = b"garage-verified-tls-payload-"
payload = (unit * (size // len(unit) + 1))[:size]
if os.environ["S3_PUT"] == "1":
    client.put_object(
        Bucket=os.environ["S3_BUCKET"],
        Key=os.environ["S3_KEY"],
        Body=payload,
    )
response = client.get_object(
    Bucket=os.environ["S3_BUCKET"],
    Key=os.environ["S3_KEY"],
)
body = response["Body"].read()
if len(body) != size or hashlib.sha256(body).digest() != hashlib.sha256(payload).digest():
    raise SystemExit("object payload mismatch")
print(len(body))
"""
        return harness.exec_in(
            client,
            ["python3", "-c", script],
            check=False,
            timeout=180,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_BUCKET": bucket,
                "S3_KEY": object_key,
                "S3_CA_PATH": "/tmp/object-store-ca.crt",
                "S3_USE_CA": "1" if use_ca else "0",
                "S3_PUT": "1" if put else "0",
            },
        )

    def test_listed_client_uses_verified_tls(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            allowed = harness.start_client(
                "allowed",
                address=harness.client_address,
                extra_args=(
                    "--add-host",
                    f"{S3_CERT_NAME}:{harness.server_address}",
                ),
            )
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[
                    self._mouseion_app(
                        harness,
                        clients=[
                            {"name": "dev01", "address": harness.client_address}
                        ],
                    )
                ],
            )
            first = self._run_object_store(harness, server, extra_vars, verbosity=3)
            self._assert_server_ok(first, server, context="TLS first run")
            self.assertGreater(first.changed, 0, first.diagnostics())
            output = first.stdout + first.stderr
            for line in self.server_key.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("-----"):
                    self._assert_secret_not_in_output(
                        stripped,
                        output,
                        "object store server private key must not appear in playbook output",
                    )

            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            hosts_unit = harness.exec_in(
                server,
                ["systemctl", "is-enabled", "alexandria-object-store-hosts.service"],
                check=False,
            )
            self.assertEqual(
                hosts_unit.stdout.strip(), "enabled", hosts_unit.stderr
            )
            self._assert_object_store_name_answers(harness, server)
            key_permissions = harness.exec_in(
                server,
                [
                    "stat",
                    "-c",
                    "%a %U %G",
                    "/etc/ssl/alexandria/object-store.key",
                ],
            ).stdout.strip()
            self.assertEqual(key_permissions, "600 root root")
            ca_installed = harness.exec_in(
                server,
                [
                    "test",
                    "-f",
                    "/usr/local/share/ca-certificates/alexandria-ca.crt",
                ],
                check=False,
            )
            self.assertEqual(ca_installed.returncode, 0)

            bucket, access_key, secret_key = self._create_bucket_and_key(
                harness, server
            )
            self._install_s3_client_tools(harness, allowed)
            self._write_trusted_ca(harness, allowed)

            verified = self._s3_over_tls(
                harness,
                allowed,
                bucket,
                access_key,
                secret_key,
                use_ca=True,
            )
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            self.assertEqual(verified.stdout.strip(), str(20 * 1024 * 1024))

            unverified = self._s3_over_tls(
                harness,
                allowed,
                bucket,
                access_key,
                secret_key,
                use_ca=False,
            )
            self.assertNotEqual(
                unverified.returncode,
                0,
                "a client without the private CA must not verify the server",
            )
            self.assertIn(
                "certificate",
                (unverified.stdout + unverified.stderr).lower(),
            )

            self.assertFalse(
                harness.tcp_connect(allowed, harness.server_address, 80, timeout=2.0),
                "port 80 must be closed",
            )

            harness.stop_nfs_share(server)
            harness.restart_container(server, timeout=120)
            self._wait_for_systemd(harness, server)
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            hosts_unit = harness.exec_in(
                server,
                ["systemctl", "is-active", "alexandria-object-store-hosts.service"],
                check=False,
            )
            self.assertEqual(
                hosts_unit.stdout.strip(), "active", hosts_unit.stderr
            )
            self._assert_object_store_name_answers(harness, server)
            harness.start_nfs_share(server)
            harness.exec_in(server, ["mount", "/srv/garage-backup"])
            after_restart = self._s3_over_tls(
                harness,
                allowed,
                bucket,
                access_key,
                secret_key,
                use_ca=True,
                put=False,
            )
            self.assertEqual(
                after_restart.returncode,
                0,
                after_restart.stdout + after_restart.stderr,
            )
            self.assertEqual(after_restart.stdout.strip(), str(20 * 1024 * 1024))

            second = self._run_object_store(harness, server, extra_vars)
            self._assert_zero_changes(second, server, context="TLS second run")
        self.assertEqual(harness.remaining_resources(), [])

    def test_certificate_change_reloads_nginx_only(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(harness, disk.device)

            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="TLS rotation setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            def served_certificate_fingerprint() -> str:
                script = (
                    "import hashlib, socket, ssl, sys\n"
                    "raw = socket.create_connection((sys.argv[1], 443), timeout=5)\n"
                    "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)\n"
                    "ctx.check_hostname = False\n"
                    "ctx.verify_mode = ssl.CERT_NONE\n"
                    "with ctx.wrap_socket(raw, server_hostname=sys.argv[2]) as tls:\n"
                    "    cert = tls.getpeercert(binary_form=True)\n"
                    "print(hashlib.sha256(cert).hexdigest())\n"
                )
                result = harness.exec_in(
                    server,
                    ["python3", "-c", script, harness.server_address, S3_CERT_NAME],
                    timeout=30,
                )
                return result.stdout.strip()

            def garage_pid() -> str:
                return harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "show",
                        "-p",
                        "MainPID",
                        "--value",
                        "garage.service",
                    ],
                ).stdout.strip()

            pid_before = garage_pid()
            fingerprint_before = served_certificate_fingerprint()

            new_cert, new_key = self._issue_server_cert(
                "192.168.0.16", label="rotation", name=S3_CERT_NAME
            )
            expected_fingerprint = hashlib.sha256(
                ssl.PEM_cert_to_DER_cert(new_cert)
            ).hexdigest()
            rotated_vars = dict(extra_vars)
            rotated_vars["vault_object_store_server_cert"] = new_cert
            rotated_vars["vault_object_store_server_key"] = new_key
            rotated = self._run_object_store(harness, server, rotated_vars)
            self._assert_server_ok(rotated, server, context="TLS rotation")
            self.assertGreater(rotated.changed, 0, rotated.diagnostics())
            self.assertEqual(
                garage_pid(),
                pid_before,
                "certificate rotation must reload nginx, not restart Garage",
            )
            self.assertEqual(
                served_certificate_fingerprint(),
                expected_fingerprint,
                "the rotated certificate must be served",
            )
            self.assertNotEqual(expected_fingerprint, fingerprint_before)

            again = self._run_object_store(harness, server, rotated_vars)
            self._assert_zero_changes(again, server, context="TLS rotation second run")
        self.assertEqual(harness.remaining_resources(), [])

    def test_unlisted_client_is_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            allowed = harness.start_client(
                "allowed", address=harness.client_address
            )
            refused = harness.start_client("refused", address=harness.address(21))
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[
                    self._mouseion_app(
                        harness,
                        clients=[
                            {"name": "dev01", "address": harness.client_address}
                        ],
                    )
                ],
            )
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="client admission setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            self.assertTrue(
                harness.tcp_connect(
                    allowed, harness.server_address, 443, timeout=2.0
                ),
                "the listed client must reach port 443",
            )
            self.assertFalse(
                harness.tcp_connect(
                    refused, harness.server_address, 443, timeout=2.0
                ),
                "an unlisted client must not reach port 443",
            )

            removed_vars = dict(extra_vars)
            removed_vars["object_store_apps"] = [
                self._mouseion_app(harness, clients=[])
            ]
            removed = self._run_object_store(harness, server, removed_vars)
            self._assert_server_ok(removed, server, context="client removal")
            self.assertGreater(removed.changed, 0, removed.diagnostics())
            self.assertFalse(
                harness.tcp_connect(
                    allowed, harness.server_address, 443, timeout=2.0
                ),
                "removing a client must close port 443 on the next run",
            )
            self.assertFalse(
                harness.tcp_connect(
                    refused, harness.server_address, 443, timeout=2.0
                ),
                "an unlisted client must stay refused",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_garage_runs_on_loopback_and_is_idempotent(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = harness.start_client("client", address=harness.client_address)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                metrics_client_address=harness.client_address,
            )

            first = self._run_object_store(
                harness, server, extra_vars, verbosity=3
            )
            self._assert_server_ok(first, server, context="Garage first run")
            self.assertGreater(first.changed, 0, first.diagnostics())
            self._wait_for_garage(harness, server)
            self._install_s3_client_tools(harness, server)

            rpc_secret = harness.exec_in(server, ["cat", "/etc/garage/rpc-secret"]).stdout
            self.assertRegex(rpc_secret.strip(), r"^[0-9a-f]{64}$")
            self._assert_secret_not_in_output(
                rpc_secret.strip(),
                first.stdout + first.stderr,
                "the RPC secret must not appear in playbook output",
            )
            secret_permissions = harness.exec_in(
                server,
                ["stat", "-c", "%a %U %G", "/etc/garage/rpc-secret"],
            ).stdout.strip()
            self.assertEqual(secret_permissions, "640 root garage")

            bucket, access_key, secret_key = self._create_bucket_and_key(
                harness, server
            )
            body = self._s3_object(
                harness, server, bucket, access_key, secret_key, put=True
            )
            self.assertEqual(body, OBJECT_PAYLOAD)

            for port in (3900, 3901):
                self.assertTrue(
                    harness.tcp_connect(server, "127.0.0.1", port, timeout=2.0),
                    f"Garage port {port} must listen on loopback",
                )
                self.assertFalse(
                    harness.tcp_connect(
                        server, harness.server_address, port, timeout=2.0
                    ),
                    f"Garage port {port} must listen on loopback only",
                )
            for port in (3900, 3901, 3902):
                self.assertFalse(
                    harness.tcp_connect(client, harness.server_address, port, timeout=2.0),
                    f"Garage port {port} must not answer from another container",
                )
            self.assertTrue(
                harness.tcp_connect(
                    client, harness.server_address, 3903, timeout=2.0
                ),
                "the admitted metrics client must reach the Garage admin API on port 3903",
            )
            self.assertFalse(
                harness.tcp_connect(server, "127.0.0.1", 3903, timeout=1.0),
                "the Garage admin API must not listen on loopback",
            )

            second = self._run_object_store(harness, server, extra_vars)
            self._assert_zero_changes(second, server, context="Garage second run")
            rpc_secret_after = harness.exec_in(
                server, ["cat", "/etc/garage/rpc-secret"]
            ).stdout
            self.assertEqual(
                rpc_secret_after,
                rpc_secret,
                "the RPC secret must be generated only once",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_garage_metrics_reach_only_the_admitted_address(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            admitted = harness.start_client(
                "admitted", address=harness.client_address
            )
            refused = harness.start_client("refused", address=harness.address(21))
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                metrics_client_address=harness.client_address,
            )
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="Garage metrics setup")
            self._wait_for_garage(harness, server)
            self._install_s3_client_tools(harness, server)

            config = harness.exec_in(server, ["cat", "/etc/garage.toml"]).stdout
            self.assertIn("[admin]", config)
            self.assertIn(
                f'api_bind_addr = "{harness.server_address}:3903"', config
            )
            self.assertNotIn("admin_token", config)
            self.assertNotIn("metrics_token", config)

            scrape_script = (
                "import sys, urllib.request\n"
                "with urllib.request.urlopen("
                "'http://' + sys.argv[1] + ':3903/metrics', timeout=5) as response:\n"
                "    sys.stdout.write(response.read().decode('utf-8'))\n"
            )

            def scrape_metrics(timeout: float, ready) -> str:
                deadline = time.monotonic() + timeout
                last = ""
                while time.monotonic() < deadline:
                    result = harness.exec_in(
                        admitted,
                        ["python3", "-c", scrape_script, harness.server_address],
                        check=False,
                        timeout=30,
                    )
                    last = result.stdout + result.stderr
                    lines = result.stdout.splitlines()
                    if result.returncode == 0 and ready(lines):
                        return result.stdout
                    time.sleep(1.0)
                self.fail(f"Garage metrics not readable: {last[:500]}")

            def s3_request_count(lines: list[str]) -> int:
                total = 0
                for line in lines:
                    if not line.startswith("api_s3_request_counter{"):
                        continue
                    value = line.rsplit(" ", 1)[-1]
                    if value.isdigit():
                        total += int(value)
                return total

            metrics = scrape_metrics(
                60.0, lambda lines: "cluster_healthy 1" in lines
            )
            self.assertIn("cluster_healthy 1", metrics.splitlines())
            before_s3 = s3_request_count(metrics.splitlines())

            bucket, access_key, secret_key = self._create_bucket_and_key(
                harness, server
            )
            body = self._s3_object(
                harness, server, bucket, access_key, secret_key, put=True
            )
            self.assertEqual(body, OBJECT_PAYLOAD)
            after_s3 = scrape_metrics(
                30.0, lambda lines: s3_request_count(lines) > before_s3
            )
            self.assertRegex(
                after_s3, r"(?m)^api_s3_request_counter\{[^}]*\} [1-9][0-9]*$"
            )

            self.assertFalse(
                harness.tcp_connect(
                    refused, harness.server_address, 3903, timeout=2.0
                ),
                "another client must not reach port 3903",
            )

            admin_script = """
import http.client
import json
import sys

host = sys.argv[1]
requests = (
    ("GET", "/v2/GetClusterStatus", None),
    ("GET", "/v2/ListBuckets", None),
    ("GET", "/v2/ListKeys", None),
    ("POST", "/v2/CreateKey", '{"name": "probe"}'),
)
statuses = {}
for method, path, body in requests:
    connection = http.client.HTTPConnection(host, 3903, timeout=10)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    response.read()
    statuses[path] = response.status
    connection.close()
print(json.dumps(statuses))
"""
            admin = harness.exec_in(
                admitted,
                ["python3", "-c", admin_script, harness.server_address],
                check=False,
                timeout=30,
            )
            self.assertEqual(admin.returncode, 0, admin.stdout + admin.stderr)
            self.assertEqual(
                json.loads(admin.stdout),
                {
                    "/v2/GetClusterStatus": 403,
                    "/v2/ListBuckets": 403,
                    "/v2/ListKeys": 403,
                    "/v2/CreateKey": 403,
                },
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_disk_guard_refuses_unrecognized_disks(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()

            wrong_size = harness.attach_loop_disk(size_gib=49, name="wrong-size")
            try:
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(harness, wrong_size.device),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                output = result.stdout + result.stderr
                self.assertIn(wrong_size.device, output)
                self.assertIn("50 GiB", output)
            finally:
                harness.detach_loop_disk(wrong_size)

            unrecognized = harness.attach_loop_disk(size_gib=50, name="unrecognized")
            try:
                self._write_unrecognized_signature(harness, server, unrecognized.device)
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(harness, unrecognized.device),
                )
                self.assertNotEqual(result.returncode, 0, result.diagnostics())
                self.assertIn(
                    "unrecognized signature", result.stdout + result.stderr
                )
            finally:
                harness.detach_loop_disk(unrecognized)

            mounted_elsewhere = harness.attach_loop_disk(
                size_gib=50, name="mounted-elsewhere"
            )
            try:
                self._mkfs_ext4(mounted_elsewhere.device, "garage")
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"mkdir -p /mnt/guard && mount {mounted_elsewhere.device} /mnt/guard",
                    ],
                )
                try:
                    result = self._run_object_store(
                        harness,
                        server,
                        self._object_store_vars(harness, mounted_elsewhere.device),
                    )
                    self.assertNotEqual(result.returncode, 0, result.diagnostics())
                    self.assertIn(
                        "mounted at /mnt/guard", result.stdout + result.stderr
                    )
                finally:
                    harness.exec_in(server, ["umount", "/mnt/guard"], check=False)
            finally:
                harness.detach_loop_disk(mounted_elsewhere)

            disk = harness.attach_loop_disk(size_gib=50, name="labelled-garage")
            self._mkfs_ext4(disk.device, "garage")
            marker = "labelled garage data survives\n"
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    f"set -e; mkdir -p /mnt/pre; mount {disk.device} /mnt/pre; "
                    f"printf '{marker}' > /mnt/pre/marker.txt; sync; umount /mnt/pre",
                ],
            )
            uuid_before = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertTrue(uuid_before)

            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            result = self._run_object_store(
                harness,
                server,
                self._object_store_vars(harness, disk.device),
            )
            self._assert_server_ok(result, server, context="labelled garage first run")
            self.assertGreater(result.changed, 0, result.diagnostics())
            self._wait_for_garage(harness, server)
            self.assertEqual(
                harness.exec_in(server, ["cat", "/srv/garage/marker.txt"]).stdout,
                marker,
            )
            uuid_after = harness.exec_in(
                server,
                ["blkid", "-p", "-s", "UUID", "-o", "value", disk.device],
            ).stdout.strip()
            self.assertEqual(
                uuid_after,
                uuid_before,
                "a labelled garage disk must not be formatted",
            )
            self.assertEqual(
                harness.exec_in(
                    server, ["findmnt", "-n", "-o", "SOURCE", "/srv/garage"]
                ).stdout.strip(),
                disk.device,
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_garage_restarts_unattended_and_needs_its_disk(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(harness, disk.device)

            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="Garage first run")
            self._wait_for_garage(harness, server)
            self._install_s3_client_tools(harness, server)

            bucket, access_key, secret_key = self._create_bucket_and_key(
                harness, server
            )
            body = self._s3_object(
                harness, server, bucket, access_key, secret_key, put=True
            )
            self.assertEqual(body, OBJECT_PAYLOAD)

            harness.stop_nfs_share(server)
            harness.restart_container(server, timeout=120)
            self._wait_for_systemd(harness, server)
            self._wait_for_garage(harness, server)
            after_restart = self._s3_object(
                harness, server, bucket, access_key, secret_key, put=False
            )
            self.assertEqual(after_restart, OBJECT_PAYLOAD)

            harness.stop_container(server, timeout=120)
            harness.detach_loop_disk(disk)
            self._docker("start", server, timeout=120)
            self._wait_for_systemd(harness, server)
            deadline = time.monotonic() + 30
            state = ""
            while time.monotonic() < deadline:
                active = harness.exec_in(
                    server, ["systemctl", "is-active", "garage.service"], check=False
                )
                state = active.stdout.strip()
                if state in {"inactive", "failed"}:
                    break
                time.sleep(0.5)
            self.assertIn(
                state,
                {"inactive", "failed"},
                f"Garage must stay stopped without its data disk (state: {state!r})",
            )
            self.assertFalse(
                harness.tcp_connect(server, "127.0.0.1", 3900, timeout=2.0),
                "Garage must not answer on its S3 port without its data disk",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_removed_app_keeps_its_bucket(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness), self._other_app(harness)],
            )
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="removed app setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            kept = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="kept.txt",
                payload="kept-after-removal",
            )
            self.assertTrue(kept.get("ok"), kept)

            removed_vars = dict(extra_vars)
            removed_vars["object_store_apps"] = [self._other_app(harness)]
            removed = self._run_object_store(harness, server, removed_vars)
            self._assert_server_ok(removed, server, context="removed app second run")

            fetched = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "get",
                bucket=MOUSEION_BUCKET,
                key="kept.txt",
            )
            self.assertTrue(
                fetched.get("ok"),
                f"removed app must keep its bucket, key, and objects: {fetched}",
            )
            self.assertEqual(fetched.get("body"), "kept-after-removal")
            listed = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertTrue(listed.get("ok"), listed)
            self.assertIn("kept.txt", listed.get("keys", []))
        self.assertEqual(harness.remaining_resources(), [])

    def test_key_rotation(self) -> None:
        new_access_key_id = "GK333333333333333333333333"
        new_secret_key = "mouseion-rotated-secret-abcdef0123456789abcdef0123456789"
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness)],
            )
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="key rotation setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            old_put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="old.txt",
                payload="old-key",
            )
            self.assertTrue(old_put.get("ok"), old_put)

            self._write_bws_stub(
                harness,
                self._object_store_token_secrets(
                    mouseion_access_key_id=new_access_key_id,
                    mouseion_secret_key=new_secret_key,
                ),
            )
            rotated = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(rotated, server, context="key rotation add new")
            self.assertGreater(rotated.changed, 0, rotated.diagnostics())

            for key_id, secret, object_key in (
                (MOUSEION_ACCESS_KEY_ID, MOUSEION_SECRET_KEY, "old-still.txt"),
                (new_access_key_id, new_secret_key, "new-works.txt"),
            ):
                result = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "put",
                    bucket=MOUSEION_BUCKET,
                    key=object_key,
                    payload=object_key,
                )
                self.assertTrue(
                    result.get("ok"),
                    f"both keys must work before retirement: {result}",
                )

            retire_vars = dict(extra_vars)
            retire_vars["object_store_apps"] = [
                self._mouseion_app(
                    harness,
                    retired_access_key_ids=[MOUSEION_ACCESS_KEY_ID],
                )
            ]
            retired = self._run_object_store(harness, server, retire_vars)
            self._assert_server_ok(retired, server, context="key rotation retire old")
            self.assertGreater(retired.changed, 0, retired.diagnostics())

            new_put = self._s3_client_operation(
                harness,
                client,
                new_access_key_id,
                new_secret_key,
                "put",
                bucket=MOUSEION_BUCKET,
                key="after-retire.txt",
                payload="new-key",
            )
            self.assertTrue(new_put.get("ok"), new_put)
            old_put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="after-retire-old.txt",
                payload="old-key",
            )
            self.assertFalse(old_put.get("ok"), old_put)
            self.assertEqual(old_put.get("status"), 403, old_put)

            again = self._run_object_store(harness, server, retire_vars)
            self._assert_zero_changes(again, server, context="key rotation second run")
        self.assertEqual(harness.remaining_resources(), [])

    def test_retired_keys_cannot_remove_active_or_service_keys(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            _, extra_vars, _ = self._start_backup_ready(
                harness,
                server,
                apps=[self._mouseion_app(harness), self._other_app(harness)],
            )
            self._wait_for_garage(harness, server)
            management_id = self._garage_key_id(
                harness, server, MANAGEMENT_KEY_NAME
            )
            backup_id = self._garage_key_id(
                harness, server, "alexandria-backup"
            )
            active_ids = {
                MOUSEION_ACCESS_KEY_ID,
                OTHER_ACCESS_KEY_ID,
                management_id,
                backup_id,
            }
            before = self._key_ids(harness, server)
            self.assertTrue(active_ids <= before, before)
            cases = (
                (
                    "other app active key",
                    [OTHER_ACCESS_KEY_ID],
                    ("mouseion", OTHER_APP, "cannot retire active key"),
                ),
                (
                    "own active key",
                    [MOUSEION_ACCESS_KEY_ID],
                    ("mouseion", "cannot retire its own active key"),
                ),
                (
                    "management service key",
                    [management_id],
                    ("mouseion", "cannot retire a Garage service key"),
                ),
                (
                    "backup service key",
                    [backup_id],
                    ("mouseion", "cannot retire a Garage service key"),
                ),
            )
            for label, retire_ids, expected_tokens in cases:
                apps = [
                    self._mouseion_app(
                        harness, retired_access_key_ids=retire_ids
                    ),
                    self._other_app(harness),
                ]
                retire_vars = dict(extra_vars)
                retire_vars["object_store_apps"] = apps
                result = self._run_object_store(harness, server, retire_vars)
                self.assertNotEqual(
                    result.returncode, 0, f"{label}\n{result.diagnostics()}"
                )
                output = result.stdout + result.stderr
                for token in expected_tokens:
                    self.assertIn(token, output, f"{label}\n{output}")
                self.assertEqual(
                    self._key_ids(harness, server),
                    before,
                    f"{label}: no key may be deleted",
                )
        self.assertEqual(harness.remaining_resources(), [])

    def test_duplicate_resolved_bucket_ids_are_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            _, extra_vars, _ = self._start_backup_ready(
                harness, server, apps=[self._mouseion_app(harness)]
            )
            self._wait_for_garage(harness, server)
            alias = "mouseion-alias"
            aliased = self._garage_cli(
                harness, server, "bucket", "alias", MOUSEION_BUCKET, alias
            )
            self.assertEqual(aliased.returncode, 0, aliased.stdout + aliased.stderr)
            duplicate_vars = dict(extra_vars)
            duplicate_vars["object_store_apps"] = [
                self._mouseion_app(harness),
                self._other_app(harness, bucket=alias),
            ]
            result = self._run_object_store(harness, server, duplicate_vars)
            self.assertNotEqual(result.returncode, 0, result.diagnostics())
            output = result.stdout + result.stderr
            self.assertIn("mouseion", output)
            self.assertIn(OTHER_APP, output)
            self.assertIn("resolve to the same Garage bucket", output)
            listed = self._garage_json_api(harness, server, "ListKeysInfo", {})
            self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
            other = [
                item
                for item in json.loads(listed.stdout)
                if item.get("accessKeyId") == OTHER_ACCESS_KEY_ID
            ]
            self.assertEqual(len(other), 1, other)
            self.assertEqual(
                other[0].get("buckets") or [],
                [],
                "duplicate bucket resolution must be refused before granting access",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_app_secrets_are_required_and_hidden(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness)],
            )
            first = self._run_object_store(
                harness, server, extra_vars, verbosity=3
            )
            self._assert_server_ok(first, server, context="secrets first run")
            output = first.stdout + first.stderr
            hidden_values = (
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                OTHER_ACCESS_KEY_ID,
                OTHER_SECRET_KEY,
                BWS_TEST_TOKEN,
                BWS_OTHER_TOKEN,
                BWS_CANARY,
            )
            for value in hidden_values:
                self._assert_secret_not_in_output(
                    value,
                    output,
                    "object store secrets must not appear at verbosity 3",
                )
            self._wait_for_garage(harness, server)
            management_id, management_secret = self._management_key_credentials(
                harness, server
            )
            for value in (management_id, management_secret):
                self._assert_secret_not_in_output(
                    value,
                    output,
                    "management key credentials must not appear at verbosity 3",
                )

            missing_secrets = self._object_store_token_secrets()
            del missing_secrets[BWS_TEST_TOKEN][MOUSEION_SECRET_ACCESS_KEY_KEY]
            self._write_bws_stub(harness, missing_secrets)
            missing = self._run_object_store(harness, server, extra_vars)
            self.assertNotEqual(missing.returncode, 0, missing.diagnostics())
            missing_output = missing.stdout + missing.stderr
            self.assertIn("mouseion", missing_output)
            self.assertIn(MOUSEION_SECRET_ACCESS_KEY_KEY, missing_output)
            for value in hidden_values:
                self._assert_secret_not_in_output(value, missing_output)

            changed_secret = "test-changed-mouseion-object-secret-9876543210abcdef"
            self._write_bws_stub(
                harness,
                self._object_store_token_secrets(
                    mouseion_secret_key=changed_secret
                ),
            )
            mismatch = self._run_object_store(harness, server, extra_vars)
            self.assertNotEqual(mismatch.returncode, 0, mismatch.diagnostics())
            mismatch_output = mismatch.stdout + mismatch.stderr
            self.assertIn("mouseion", mismatch_output)
            self.assertIn("different secret", mismatch_output)
            for value in (
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                changed_secret,
                BWS_TEST_TOKEN,
                BWS_CANARY,
            ):
                self._assert_secret_not_in_output(value, mismatch_output)
        self.assertEqual(harness.remaining_resources(), [])

    def test_invalid_app_configuration_is_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            base = self._mouseion_app(harness)
            cases = [
                (
                    "duplicate app name",
                    [base, self._other_app(harness, name="mouseion")],
                    "unique app names and bucket names",
                ),
                (
                    "duplicate bucket",
                    [base, self._other_app(harness, bucket=MOUSEION_BUCKET)],
                    "unique app names and bucket names",
                ),
                (
                    "restore bucket suffix",
                    [self._mouseion_app(harness, bucket="mouseion-restore")],
                    "not ending in -restore",
                ),
                (
                    "bucket longer than 55 characters",
                    [self._mouseion_app(harness, bucket="m" * 56)],
                    "at most 55 characters",
                ),
                (
                    "invalid bucket characters",
                    [self._mouseion_app(harness, bucket="Mouseion")],
                    "object_store_apps entries",
                ),
                (
                    "bucket with surrounding whitespace",
                    [self._mouseion_app(harness, bucket=" mouseion ")],
                    "object_store_apps entries",
                ),
                (
                    "zero size limit",
                    [self._mouseion_app(harness, max_size_gib=0)],
                    "whole max_size_gib of at least 1",
                ),
                (
                    "fractional size limit",
                    [self._mouseion_app(harness, max_size_gib=1.5)],
                    "whole max_size_gib of at least 1",
                ),
                (
                    "empty token variable",
                    [self._mouseion_app(harness, token_var="")],
                    "object_store_apps entries",
                ),
                (
                    "empty secret key name",
                    [self._mouseion_app(harness, secret_access_key_key=" ")],
                    "object_store_apps entries",
                ),
                (
                    "retired ids string",
                    [self._mouseion_app(harness, retired_access_key_ids="old-key")],
                    "retired_access_key_ids",
                ),
                (
                    "retired ids empty entry",
                    [self._mouseion_app(harness, retired_access_key_ids=[""])],
                    "retired_access_key_ids",
                ),
            ]
            for label, apps, expected in cases:
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(
                        harness,
                        "/dev/does-not-exist",
                        apps=apps,
                    ),
                )
                self.assertNotEqual(
                    result.returncode, 0, f"{label}\n{result.diagnostics()}"
                )
                output = result.stdout + result.stderr
                self.assertIn(expected, output, f"{label}\n{output}")
        self.assertEqual(harness.remaining_resources(), [])

    def test_duplicate_resolved_key_ids_are_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            apps = [self._mouseion_app(harness), self._other_app(harness)]
            token_secrets = self._object_store_token_secrets(
                other_access_key_id=MOUSEION_ACCESS_KEY_ID
            )
            result = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    apps=apps,
                    token_secrets=token_secrets,
                ),
            )
            self.assertNotEqual(result.returncode, 0, result.diagnostics())
            output = result.stdout + result.stderr
            self.assertIn("mouseion", output)
            self.assertIn(OTHER_APP, output)
            self.assertIn("same Garage access key ID", output)
            for secret in (
                MOUSEION_SECRET_KEY,
                OTHER_SECRET_KEY,
                BWS_TEST_TOKEN,
                BWS_OTHER_TOKEN,
            ):
                self._assert_secret_not_in_output(secret, output)
        self.assertEqual(harness.remaining_resources(), [])

    def _garage_json_api(
        self,
        harness: DockerHarness,
        server: str,
        endpoint: str,
        payload: object | None = None,
    ):
        argv = ["/usr/local/bin/garage", "json-api", endpoint]
        stdin = None
        if payload is not None:
            argv.append("-")
            stdin = json.dumps(payload)
        return harness.exec_in(
            server,
            argv,
            check=False,
            timeout=60,
            input=stdin,
        )

    def _start_s3_client(self, harness: DockerHarness) -> str:
        client = harness.start_client(
            "client",
            address=harness.client_address,
            extra_args=(
                "--add-host",
                f"{S3_CERT_NAME}:{harness.server_address}",
            ),
        )
        self._install_s3_client_tools(harness, client)
        self._write_trusted_ca(harness, client)
        return client

    def _s3_client_operation(
        self,
        harness: DockerHarness,
        client: str,
        access_key: str,
        secret_key: str,
        operation: str,
        *,
        bucket: str = "",
        key: str = "",
        payload: str = "",
    ) -> dict[str, object]:
        script = """
import json
import os
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

client = boto3.client(
    "s3",
    endpoint_url="https://s3.infra.justinhayes.me:443",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    verify="/tmp/object-store-ca.crt",
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=10,
        read_timeout=300,
        retries={"max_attempts": 1},
    ),
)
operation = os.environ["S3_OP"]
bucket = os.environ["S3_BUCKET"]
key = os.environ["S3_KEY"]
result = {"ok": True}
try:
    if operation == "put":
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=os.environ["S3_PAYLOAD"].encode(),
        )
    elif operation == "get":
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        result["body"] = body.decode()
    elif operation == "list":
        response = client.list_objects_v2(Bucket=bucket)
        result["keys"] = [item["Key"] for item in response.get("Contents", [])]
    elif operation == "delete":
        client.delete_object(Bucket=bucket, Key=key)
    elif operation == "delete_bucket":
        client.delete_bucket(Bucket=bucket)
    else:
        raise SystemExit(f"unknown operation: {operation}")
except ClientError as error:
    result = {"ok": False}
    result["code"] = error.response.get("Error", {}).get("Code", "")
    result["status"] = error.response.get("ResponseMetadata", {}).get(
        "HTTPStatusCode"
    )
print(json.dumps(result))
"""
        result = harness.exec_in(
            client,
            ["python3", "-c", script],
            check=False,
            timeout=180,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_OP": operation,
                "S3_BUCKET": bucket,
                "S3_KEY": key,
                "S3_PAYLOAD": payload,
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip() or "{}")

    def _management_key_credentials(
        self, harness: DockerHarness, server: str
    ) -> tuple[str, str]:
        listed = self._garage_json_api(harness, server, "ListKeysInfo", {})
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        matches = [
            key
            for key in json.loads(listed.stdout)
            if key.get("name") == MANAGEMENT_KEY_NAME
        ]
        self.assertEqual(
            len(matches),
            1,
            f"expected one {MANAGEMENT_KEY_NAME} key: {matches}",
        )
        key_id = matches[0]["accessKeyId"]
        info = self._garage_json_api(
            harness,
            server,
            "GetKeyInfo",
            {"id": key_id, "showSecretKey": True},
        )
        self.assertEqual(info.returncode, 0, info.stdout + info.stderr)
        secret = json.loads(info.stdout).get("secretAccessKey")
        self.assertTrue(secret, f"management key secret missing: {info.stdout}")
        return key_id, secret

    def _s3_lifecycle_operation(
        self,
        harness: DockerHarness,
        client: str,
        access_key: str,
        secret_key: str,
        operation: str,
        *,
        bucket: str,
        config: dict[str, object] | None = None,
    ) -> dict[str, object]:
        script = """
import datetime
import json
import os
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

client = boto3.client(
    "s3",
    endpoint_url="https://s3.infra.justinhayes.me:443",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    verify="/tmp/object-store-ca.crt",
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=10,
        read_timeout=120,
        retries={"max_attempts": 1},
    ),
)
operation = os.environ["S3_OP"]
bucket = os.environ["S3_BUCKET"]
result = {"ok": True}
try:
    if operation == "get":
        response = client.get_bucket_lifecycle_configuration(Bucket=bucket)
        result["rules"] = response.get("Rules", [])
    elif operation == "put":
        config = json.loads(os.environ["S3_CONFIG"])
        for rule in config.get("Rules", []):
            expiration = rule.get("Expiration") or {}
            date = expiration.get("Date")
            if isinstance(date, str):
                expiration["Date"] = datetime.datetime.strptime(
                    date, "%Y-%m-%dT%H:%M:%SZ"
                ).replace(tzinfo=datetime.timezone.utc)
        client.put_bucket_lifecycle_configuration(
            Bucket=bucket,
            LifecycleConfiguration=config,
        )
    elif operation == "delete":
        client.delete_bucket_lifecycle(Bucket=bucket)
    else:
        raise SystemExit(f"unknown operation: {operation}")
except ClientError as error:
    result = {"ok": False}
    result["code"] = error.response.get("Error", {}).get("Code", "")
    result["status"] = error.response.get("ResponseMetadata", {}).get(
        "HTTPStatusCode"
    )
print(json.dumps(result, default=str))
"""
        result = harness.exec_in(
            client,
            ["python3", "-c", script],
            check=False,
            timeout=120,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_OP": operation,
                "S3_BUCKET": bucket,
                "S3_CONFIG": json.dumps(config or {}),
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip() or "{}")

    def _lifecycle_rules(
        self,
        harness: DockerHarness,
        client: str,
        access_key: str,
        secret_key: str,
        *,
        bucket: str,
    ) -> list[dict[str, object]]:
        result = self._s3_lifecycle_operation(
            harness,
            client,
            access_key,
            secret_key,
            "get",
            bucket=bucket,
        )
        if result.get("ok"):
            return result.get("rules", [])
        if result.get("status") == 404 or result.get("code") == "NoSuchLifecycleConfiguration":
            return []
        self.fail(f"unexpected lifecycle read failure: {result}")
        return []

    def _s3_put_sparse_object(
        self,
        harness: DockerHarness,
        client: str,
        access_key: str,
        secret_key: str,
        *,
        bucket: str,
        key: str,
        size: int,
    ) -> dict[str, object]:
        script = """
import json
import os
import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import ClientError

path = "/tmp/s3-large-payload"
with open(path, "wb") as handle:
    handle.truncate(int(os.environ["S3_SIZE"]))
client = boto3.client(
    "s3",
    endpoint_url="https://s3.infra.justinhayes.me:443",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    verify="/tmp/object-store-ca.crt",
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=10,
        read_timeout=600,
        retries={"max_attempts": 1},
    ),
)
try:
    client.upload_file(
        path,
        os.environ["S3_BUCKET"],
        os.environ["S3_KEY"],
        Config=TransferConfig(
            multipart_threshold=64 * 1024 * 1024,
            multipart_chunksize=64 * 1024 * 1024,
            max_concurrency=2,
        ),
    )
    print(json.dumps({"ok": True}))
except ClientError as error:
    result = {"ok": False}
    result["code"] = error.response.get("Error", {}).get("Code", "")
    result["status"] = error.response.get("ResponseMetadata", {}).get(
        "HTTPStatusCode"
    )
    print(json.dumps(result))
"""
        result = harness.exec_in(
            client,
            ["python3", "-c", script],
            check=False,
            timeout=600,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_BUCKET": bucket,
                "S3_KEY": key,
                "S3_SIZE": str(size),
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip() or "{}")

    def test_bucket_limit_refuses_writes(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness, max_size_gib=1)],
            )
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="bucket limit setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            filled = self._s3_put_sparse_object(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                bucket=MOUSEION_BUCKET,
                key="full.bin",
                size=1024 * 1024 * 1024,
            )
            self.assertTrue(filled.get("ok"), f"1 GiB object must fit: {filled}")

            over_limit = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="over-limit.txt",
                payload="passes the quota",
            )
            self.assertFalse(over_limit.get("ok"), over_limit)
            self.assertEqual(over_limit.get("status"), 403, over_limit)

            raised_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness, max_size_gib=2)],
            )
            raised = self._run_object_store(harness, server, raised_vars)
            self._assert_server_ok(raised, server, context="bucket limit raised")
            self.assertGreater(raised.changed, 0, raised.diagnostics())

            allowed = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="over-limit.txt",
                payload="passes the quota",
            )
            self.assertTrue(allowed.get("ok"), allowed)
        self.assertEqual(harness.remaining_resources(), [])

    def test_app_keys_reach_only_their_own_bucket(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness), self._other_app(harness)],
            )

            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="app key isolation setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)

            credentials = {
                "mouseion": (
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    MOUSEION_BUCKET,
                    OTHER_BUCKET,
                ),
                OTHER_APP: (
                    OTHER_ACCESS_KEY_ID,
                    OTHER_SECRET_KEY,
                    OTHER_BUCKET,
                    MOUSEION_BUCKET,
                ),
            }
            for app_name, (key_id, secret, own_bucket, other_bucket) in credentials.items():
                object_key = f"{app_name}-object.txt"
                payload = f"payload-for-{app_name}"
                put = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "put",
                    bucket=own_bucket,
                    key=object_key,
                    payload=payload,
                )
                self.assertTrue(put.get("ok"), f"{app_name} own bucket write: {put}")
                get = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "get",
                    bucket=own_bucket,
                    key=object_key,
                )
                self.assertTrue(get.get("ok"), f"{app_name} own bucket read: {get}")
                self.assertEqual(get.get("body"), payload)
                listed = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "list",
                    bucket=own_bucket,
                )
                self.assertTrue(listed.get("ok"), f"{app_name} own bucket list: {listed}")
                self.assertIn(object_key, listed.get("keys", []))
                deleted = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "delete",
                    bucket=own_bucket,
                    key=object_key,
                )
                self.assertTrue(deleted.get("ok"), f"{app_name} own bucket delete: {deleted}")

                cross_put = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "put",
                    bucket=other_bucket,
                    key="cross-bucket.txt",
                    payload="not-allowed",
                )
                self.assertFalse(cross_put.get("ok"), cross_put)
                self.assertEqual(cross_put.get("status"), 403, cross_put)
                cross_list = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "list",
                    bucket=other_bucket,
                )
                self.assertFalse(cross_list.get("ok"), cross_list)
                self.assertEqual(cross_list.get("status"), 403, cross_list)
                delete_bucket = self._s3_client_operation(
                    harness,
                    client,
                    key_id,
                    secret,
                    "delete_bucket",
                    bucket=own_bucket,
                )
                self.assertFalse(delete_bucket.get("ok"), delete_bucket)
                self.assertEqual(delete_bucket.get("status"), 403, delete_bucket)

            # Drift the mouseion key: make it owner on its own bucket, remove
            # its own read/write, and grant it owner on an unrelated bucket.
            drift_bucket = "drifted-other"
            created = self._garage_cli(harness, server, "bucket", "create", drift_bucket)
            self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
            granted = self._garage_cli(
                harness,
                server,
                "bucket",
                "allow",
                "--read",
                "--write",
                "--owner",
                "--key",
                MOUSEION_ACCESS_KEY_ID,
                drift_bucket,
            )
            self.assertEqual(granted.returncode, 0, granted.stdout + granted.stderr)
            denied = self._garage_cli(
                harness,
                server,
                "bucket",
                "deny",
                "--read",
                "--write",
                "--key",
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_BUCKET,
            )
            self.assertEqual(denied.returncode, 0, denied.stdout + denied.stderr)
            owner = self._garage_cli(
                harness,
                server,
                "bucket",
                "allow",
                "--owner",
                "--key",
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_BUCKET,
            )
            self.assertEqual(owner.returncode, 0, owner.stdout + owner.stderr)

            reconciled = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(reconciled, server, context="drift reconciliation")
            self.assertGreater(reconciled.changed, 0, reconciled.diagnostics())

            own_put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="after-drift.txt",
                payload="drift-fixed",
            )
            self.assertTrue(own_put.get("ok"), own_put)
            drift_list = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=drift_bucket,
            )
            self.assertFalse(drift_list.get("ok"), drift_list)
            self.assertEqual(drift_list.get("status"), 403, drift_list)

            key_info = self._garage_json_api(
                harness, server, "GetKeyInfo", {"id": MOUSEION_ACCESS_KEY_ID}
            )
            self.assertEqual(key_info.returncode, 0, key_info.stdout + key_info.stderr)
            info = json.loads(key_info.stdout)
            own = next(
                bucket
                for bucket in info["buckets"]
                if MOUSEION_BUCKET in bucket["globalAliases"]
            )
            self.assertEqual(
                own["permissions"],
                {"owner": False, "read": True, "write": True},
            )
            self.assertFalse(
                any(
                    drift_bucket in bucket["globalAliases"]
                    for bucket in info["buckets"]
                ),
                "the drifted grant on another bucket must be revoked",
            )

            second = self._run_object_store(harness, server, extra_vars)
            self._assert_zero_changes(second, server, context="drift second run")
        self.assertEqual(harness.remaining_resources(), [])

    def _install_rclone_wrapper(
        self, harness: DockerHarness, server: str, body: str
    ) -> None:
        found = harness.exec_in(server, ["sh", "-c", "command -v rclone"])
        real = found.stdout.strip()
        self.assertTrue(
            real.startswith("/usr/"), f"unexpected rclone path: {real!r}"
        )
        harness.exec_in(server, ["sh", "-c", 'mv "$1" "$1.real"', "sh", real])
        wrapper = "#!/bin/sh\n" + body.replace("@REAL@", real + ".real")
        harness.exec_in(
            server,
            [
                "sh",
                "-c",
                'cat > "$1" && chmod 0755 "$1"',
                "sh",
                real,
            ],
            input=wrapper,
        )

    def _run_backup(
        self, harness: DockerHarness, server: str, *args: object
    ):
        return harness.exec_in(
            server,
            ["/usr/local/sbin/alexandria-object-backup", *[str(arg) for arg in args]],
            check=False,
            timeout=300,
        )

    def _restic(
        self,
        harness: DockerHarness,
        server: str,
        *args: object,
        password: str | None = None,
    ):
        env = {
            "RESTIC_REPOSITORY": "/srv/garage-backup/restic",
            "TZ": "UTC",
        }
        if password is None:
            env["RESTIC_PASSWORD_FILE"] = "/etc/alexandria/object-restic-password"
        else:
            env["RESTIC_PASSWORD"] = password
        return harness.exec_in(
            server,
            ["restic", *[str(arg) for arg in args]],
            check=False,
            timeout=300,
            env=env,
        )

    def _snapshots(
        self,
        harness: DockerHarness,
        server: str,
        bucket: str,
        *,
        password: str | None = None,
    ) -> list[dict[str, object]]:
        result = self._restic(
            harness,
            server,
            "snapshots",
            "--host",
            "obj01",
            "--tag",
            f"bucket={bucket}",
            "--json",
            password=password,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout or "[]")

    def _snapshot_has_files(
        self, harness: DockerHarness, server: str, snapshot_id: str
    ) -> bool:
        result = self._restic(harness, server, "ls", "--json", snapshot_id)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if item.get("struct_type") == "node" and item.get("type") == "file":
                return True
        return False

    @staticmethod
    def _snapshot_time(snapshot: dict[str, object]) -> datetime:
        raw = str(snapshot.get("time", ""))
        return datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S")

    def _create_snapshot(
        self,
        harness: DockerHarness,
        server: str,
        bucket: str,
        when: datetime,
        *,
        source_path: str | None = None,
        marker: str | None = None,
    ) -> None:
        if source_path is None:
            source_path = f"/root/object-check-source-{bucket}"
        if marker is not None:
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    'mkdir -p "$1" && printf "%s" "$SNAPSHOT_MARKER" > "$1/data.txt"',
                    "sh",
                    source_path,
                ],
                env={"SNAPSHOT_MARKER": marker},
            )
        result = self._restic(
            harness,
            server,
            "backup",
            "--host",
            "obj01",
            "--tag",
            f"bucket={bucket}",
            "--time",
            when.strftime("%Y-%m-%d %H:%M:%S"),
            "--retry-lock",
            "5m",
            source_path,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def _run_backup_check(
        self, harness: DockerHarness, server: str, *, timeout: float = 300
    ):
        return harness.exec_in(
            server,
            ["/usr/local/sbin/alexandria-object-backup-check"],
            check=False,
            timeout=timeout,
        )

    def _stop_backup_timers(
        self,
        harness: DockerHarness,
        server: str,
        *,
        extra_timers: tuple[str, ...] = (),
        extra_services: tuple[str, ...] = (),
    ) -> None:
        """Stop backup timers and services and wait until no timer job is running."""
        for timer in (
            "alexandria-object-backup.timer",
            "alexandria-object-backup-check.timer",
            *extra_timers,
        ):
            harness.exec_in(
                server, ["systemctl", "stop", timer], check=False, timeout=60
            )
        services = (
            "alexandria-object-backup.service",
            "alexandria-object-backup-check.service",
            *extra_services,
        )
        for service in services:
            harness.exec_in(
                server, ["systemctl", "stop", service], check=False, timeout=120
            )
        deadline = time.monotonic() + 30.0
        while True:
            states = {
                service: harness.exec_in(
                    server,
                    ["systemctl", "is-active", service],
                    check=False,
                ).stdout.strip()
                for service in services
            }
            if all(
                state not in {"active", "activating", "reloading"}
                for state in states.values()
            ):
                return
            if time.monotonic() >= deadline:
                self.fail(
                    f"backup services did not stop after timers stopped: {states}"
                )
            time.sleep(0.25)

    def _clear_snapshots(
        self,
        harness: DockerHarness,
        server: str,
        buckets: tuple[str, ...],
        *,
        keep_ids: dict[str, set[str]] | None = None,
        context: str = "test setup",
    ) -> None:
        """Forget snapshots created by timer activity so scenario sets are exact."""
        for bucket in buckets:
            snapshots = self._snapshots(harness, server, bucket)
            keep = set((keep_ids or {}).get(bucket, set()))
            remove = [item for item in snapshots if str(item.get("id")) not in keep]
            if not remove:
                continue
            forgotten = self._restic(
                harness,
                server,
                "forget",
                *[str(item["id"]) for item in remove],
            )
            self.assertEqual(
                forgotten.returncode,
                0,
                f"{context}: could not clear setup snapshots for {bucket}\n"
                f"{forgotten.stdout}{forgotten.stderr}",
            )
            remaining = self._snapshots(harness, server, bucket)
            if keep:
                self.assertEqual(
                    {str(item["id"]) for item in remaining},
                    keep,
                    f"{context}: unexpected snapshots remain for {bucket}",
                )
            else:
                self.assertEqual(
                    remaining,
                    [],
                    f"{context}: setup snapshots remain for {bucket}",
                )

    def _check_success_time(self, harness: DockerHarness, server: str) -> str:
        return harness.exec_in(
            server,
            ["cat", "/var/lib/alexandria/object-store-check-success"],
        ).stdout.strip()

    def _backup_key_secret(self, harness: DockerHarness, server: str) -> str:
        result = self._garage_cli(
            harness, server, "key", "info", "--secret-key", "alexandria-backup"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        secret = result.stdout.strip()
        self.assertTrue(secret)
        return secret

    def _restore_objects(
        self, harness: DockerHarness, server: str, snapshot_id: str
    ) -> dict[str, dict[str, object]]:
        harness.exec_in(server, ["rm", "-rf", "/root/restore-check"])
        restore = self._restic(
            harness,
            server,
            "restore",
            snapshot_id,
            "--target",
            "/root/restore-check",
        )
        self.assertEqual(restore.returncode, 0, restore.stdout + restore.stderr)
        script = """
import hashlib
import json
import os
import sys

root = sys.argv[1]
objects = None
for current, dirs, files in os.walk(root):
    if os.path.basename(current) == "objects":
        objects = current
        break
if objects is None:
    raise SystemExit("restored snapshot has no objects directory")
result = {}
for current, dirs, files in os.walk(objects):
    for name in files:
        path = os.path.join(current, name)
        with open(path, "rb") as handle:
            data = handle.read()
        result[os.path.relpath(path, objects)] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
print(json.dumps(result))
"""
        scan = harness.exec_in(
            server, ["python3", "-c", script, "/root/restore-check"]
        )
        return json.loads(scan.stdout)

    def _s3_put_multipart(
        self,
        harness: DockerHarness,
        client: str,
        access_key: str,
        secret_key: str,
        *,
        bucket: str,
        key: str,
        marker: str,
    ) -> dict[str, object]:
        script = """
import hashlib
import json
import os
import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config

unit = (os.environ["S3_MARKER"] + "-multipart-payload-").encode()
size = 6 * 1024 * 1024
data = (unit * (size // len(unit) + 1))[:size]
path = "/tmp/s3-multipart-payload"
with open(path, "wb") as handle:
    handle.write(data)
client = boto3.client(
    "s3",
    endpoint_url="https://s3.infra.justinhayes.me:443",
    region_name="garage",
    aws_access_key_id=os.environ["S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    verify="/tmp/object-store-ca.crt",
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "path"},
        connect_timeout=10,
        read_timeout=300,
        retries={"max_attempts": 1},
    ),
)
client.upload_file(
    path,
    os.environ["S3_BUCKET"],
    os.environ["S3_KEY"],
    Config=TransferConfig(
        multipart_threshold=5 * 1024 * 1024,
        multipart_chunksize=5 * 1024 * 1024,
        max_concurrency=1,
    ),
)
print(json.dumps({"ok": True, "sha256": hashlib.sha256(data).hexdigest(), "size": size}))
"""
        result = harness.exec_in(
            client,
            ["python3", "-c", script],
            check=False,
            timeout=300,
            env={
                "S3_ACCESS_KEY": access_key,
                "S3_SECRET_KEY": secret_key,
                "S3_BUCKET": bucket,
                "S3_KEY": key,
                "S3_MARKER": marker,
            },
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip() or "{}")

    def _start_backup_ready(
        self,
        harness: DockerHarness,
        server: str,
        *,
        apps: list[dict[str, object]] | None = None,
        verbosity: int = 0,
    ):
        disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
        baseline = self._run_baseline(harness, server)
        self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
        harness.start_nfs_share(server)
        extra_vars = self._object_store_vars(harness, disk.device, apps=apps)
        result = self._run_object_store(
            harness, server, extra_vars, verbosity=verbosity
        )
        self._assert_server_ok(result, server, context="backup setup")
        self._wait_for_garage(harness, server)
        return disk, extra_vars, result

    def test_snapshots_are_complete_and_encrypted(self) -> None:
        marker = "backup-secret-marker-160-8f3c2b"
        plain_payload = f"plain book content with {marker}\n"
        unicode_key = "covers/naïve book (1).txt"
        unicode_payload = "cover payload with spaces and unicode\n"
        multipart_key = "large/book.bin"
        multipart_marker = "multipart-marker-160"

        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk, extra_vars, first = self._start_backup_ready(
                harness, server, verbosity=3
            )
            timer_state = harness.exec_in(
                server,
                ["systemctl", "is-active", "alexandria-object-backup.timer"],
                check=False,
            )
            self.assertEqual(timer_state.stdout.strip(), "active")
            second = self._run_object_store(
                harness, server, extra_vars, verbosity=3
            )
            self._assert_zero_changes(second, server, context="backup second run")
            secret = self._backup_key_secret(harness, server)
            for result in (first, second):
                output = result.stdout + result.stderr
                self._assert_secret_not_in_output(secret, output)
                self._assert_secret_not_in_output(RESTIC_PASSWORD, output)

            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="snapshot backup setup"
            )

            for key, payload in (
                ("plain.txt", plain_payload),
                (unicode_key, unicode_payload),
            ):
                put = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "put",
                    bucket=MOUSEION_BUCKET,
                    key=key,
                    payload=payload,
                )
                self.assertTrue(put.get("ok"), put)
            multipart = self._s3_put_multipart(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                bucket=MOUSEION_BUCKET,
                key=multipart_key,
                marker=multipart_marker,
            )
            self.assertTrue(multipart.get("ok"), multipart)

            poller = (
                "rm -f /root/cmdline-scan.log /run/cmdline-poller.pid\n"
                "nohup sh -c 'while true; do "
                "for p in /proc/[0-9]*; do cat \"$p/cmdline\" "
                "2>/dev/null >> /root/cmdline-scan.log; echo >> "
                "/root/cmdline-scan.log; done; sleep 0.05; "
                "done' >/dev/null 2>&1 &\n"
                "echo $! > /run/cmdline-poller.pid\n"
            )
            harness.exec_in(server, ["sh", "-c", poller])
            try:
                backup = self._run_backup(harness, server)
            finally:
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "kill $(cat /run/cmdline-poller.pid) 2>/dev/null || true",
                    ],
                    check=False,
                )
            self.assertEqual(backup.returncode, 0, backup.stdout + backup.stderr)
            self._assert_secret_not_in_output(secret, backup.stdout + backup.stderr)
            process_arguments = harness.exec_in(
                server, ["cat", "/root/cmdline-scan.log"], check=False
            ).stdout
            self._assert_secret_not_in_output(secret, process_arguments)

            snaps = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertTrue(snaps, "backup must create a snapshot")
            snapshot_id = max(snaps, key=lambda item: str(item["time"]))["id"]
            restored = self._restore_objects(harness, server, snapshot_id)
            expected = {
                "plain.txt": hashlib.sha256(plain_payload.encode()).hexdigest(),
                unicode_key: hashlib.sha256(unicode_payload.encode()).hexdigest(),
                multipart_key: multipart["sha256"],
            }
            for key, digest in expected.items():
                self.assertIn(key, restored, restored)
                self.assertEqual(restored[key]["sha256"], digest, key)

            scan = harness.exec_in(
                server,
                [
                    "python3",
                    "-c",
                    (
                        "import pathlib, sys\n"
                        "root = pathlib.Path('/srv/garage-backup')\n"
                        "needles = [value.encode() for value in sys.argv[1:]]\n"
                        "for path in root.rglob('*'):\n"
                        "    if path.is_file():\n"
                        "        data = path.read_bytes()\n"
                        "        if any(needle in data for needle in needles):\n"
                        "            print(path)\n"
                        "            raise SystemExit(1)\n"
                    ),
                    marker,
                    multipart_marker,
                ],
                check=False,
                timeout=120,
            )
            self.assertEqual(
                scan.returncode,
                0,
                f"plaintext marker found in backup share: {scan.stdout}{scan.stderr}",
            )
            wrong = self._restic(
                harness,
                server,
                "snapshots",
                password="wrong-restic-password-160",
            )
            self.assertNotEqual(
                wrong.returncode,
                0,
                "the repository must be unreadable with the wrong password",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_empty_bucket_is_backed_up(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="empty bucket setup"
            )
            backup = self._run_backup(harness, server)
            self.assertEqual(backup.returncode, 0, backup.stdout + backup.stderr)
            snaps = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(snaps), 1, snaps)
            self.assertFalse(
                self._snapshot_has_files(harness, server, str(snaps[0]["id"]))
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_emptied_bucket_fails_and_keeps_its_snapshot(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="emptied bucket setup"
            )
            put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="book.txt",
                payload="keep this book",
            )
            self.assertTrue(put.get("ok"), put)
            first = self._run_backup(harness, server)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            before = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(before), 1, before)
            snapshot_id = str(before[0]["id"])

            deleted = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "delete",
                bucket=MOUSEION_BUCKET,
                key="book.txt",
            )
            self.assertTrue(deleted.get("ok"), deleted)

            failed = self._run_backup(harness, server)
            self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
            self.assertIn("empty", failed.stderr)
            self.assertIn("--allow-empty", failed.stderr)
            after_failure = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(after_failure), 1, after_failure)
            self.assertEqual(str(after_failure[0]["id"]), snapshot_id)

            allowed = self._run_backup(
                harness, server, "--allow-empty", MOUSEION_BUCKET
            )
            self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
            after_allow = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(after_allow), 2, after_allow)
            self.assertIn(snapshot_id, [str(item["id"]) for item in after_allow])
            newest = max(after_allow, key=lambda item: str(item["time"]))
            self.assertFalse(
                self._snapshot_has_files(harness, server, str(newest["id"]))
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_bucket_emptied_during_sync_fails_without_allow_empty(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET,),
                context="bucket emptied during sync setup",
            )
            put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="book.txt",
                payload="keep this book",
            )
            self.assertTrue(put.get("ok"), put)
            first = self._run_backup(harness, server)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            before = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(before), 1, before)
            snapshot_id = str(before[0]["id"])

            self._install_rclone_wrapper(
                harness,
                server,
                f"""
if [ "$1" = "sync" ]; then
  for arg in "$@"; do
    if [ "$arg" = "garage:mouseion" ]; then
      RCLONE_CONFIG_GARAGE_ACCESS_KEY_ID="{MOUSEION_ACCESS_KEY_ID}" \\
      RCLONE_CONFIG_GARAGE_SECRET_ACCESS_KEY="{MOUSEION_SECRET_KEY}" \\
      @REAL@ deletefile "garage:mouseion/book.txt" >/dev/null 2>&1 || true
    fi
  done
fi
exec @REAL@ "$@"
""",
            )
            failed = self._run_backup(harness, server)
            self.assertNotEqual(
                failed.returncode, 0, failed.stdout + failed.stderr
            )
            self.assertIn("empty", failed.stderr)
            self.assertIn("--allow-empty", failed.stderr)
            after_failure = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(after_failure), 1, after_failure)
            self.assertEqual(str(after_failure[0]["id"]), snapshot_id)

            re_put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="book.txt",
                payload="keep this book",
            )
            self.assertTrue(re_put.get("ok"), re_put)
            allowed = self._run_backup(
                harness, server, "--allow-empty", MOUSEION_BUCKET
            )
            self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
            after_allow = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(after_allow), 2, after_allow)
            self.assertIn(snapshot_id, [str(item["id"]) for item in after_allow])
            newest = max(after_allow, key=lambda item: str(item["time"]))
            self.assertFalse(
                self._snapshot_has_files(harness, server, str(newest["id"]))
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_failed_sync_takes_no_snapshot(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(
                harness,
                server,
                apps=[self._mouseion_app(harness), self._other_app(harness)],
            )
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET, OTHER_BUCKET),
                context="failed sync setup",
            )
            put_other = self._s3_client_operation(
                harness,
                client,
                OTHER_ACCESS_KEY_ID,
                OTHER_SECRET_KEY,
                "put",
                bucket=OTHER_BUCKET,
                key="ok.txt",
                payload="other app file",
            )
            self.assertTrue(put_other.get("ok"), put_other)
            put_mouseion = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="book.txt",
                payload="mouseion app file",
            )
            self.assertTrue(put_mouseion.get("ok"), put_mouseion)
            self._install_rclone_wrapper(
                harness,
                server,
                """
if [ "$1" = "sync" ]; then
  for arg in "$@"; do
    if [ "$arg" = "garage:mouseion" ]; then
      echo "injected rclone sync failure" >&2
      exit 1
    fi
  done
fi
exec @REAL@ "$@"
""",
            )
            backup = self._run_backup(harness, server)
            self.assertNotEqual(backup.returncode, 0, backup.stdout + backup.stderr)
            self.assertIn("mouseion", backup.stderr)
            self.assertIn("rclone sync failed", backup.stderr)
            self.assertEqual(
                self._snapshots(harness, server, MOUSEION_BUCKET),
                [],
                "a failed sync must not take a snapshot",
            )
            other_snaps = self._snapshots(harness, server, OTHER_BUCKET)
            self.assertEqual(len(other_snaps), 1, other_snaps)
        self.assertEqual(harness.remaining_resources(), [])

    def test_incomplete_copy_takes_no_snapshot(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(
                harness,
                server,
                apps=[self._mouseion_app(harness), self._other_app(harness)],
            )
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET, OTHER_BUCKET),
                context="incomplete copy setup",
            )
            put_other = self._s3_client_operation(
                harness,
                client,
                OTHER_ACCESS_KEY_ID,
                OTHER_SECRET_KEY,
                "put",
                bucket=OTHER_BUCKET,
                key="ok.txt",
                payload="other app file",
            )
            self.assertTrue(put_other.get("ok"), put_other)
            put_dir = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="dir/",
                payload="",
            )
            self.assertTrue(put_dir.get("ok"), put_dir)

            backup = self._run_backup(harness, server)
            self.assertNotEqual(backup.returncode, 0, backup.stdout + backup.stderr)
            self.assertIn("mouseion", backup.stderr)
            self.assertEqual(
                self._snapshots(harness, server, MOUSEION_BUCKET),
                [],
                "an incomplete copy must not take a snapshot",
            )
            other_snaps = self._snapshots(harness, server, OTHER_BUCKET)
            self.assertEqual(len(other_snaps), 1, other_snaps)
        self.assertEqual(harness.remaining_resources(), [])

    def test_absent_share_fails_safely(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="live.txt",
                payload="live object",
            )
            self.assertTrue(put.get("ok"), put)
            first = self._run_backup(harness, server)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)

            harness.stop_nfs_share(server)
            failed = self._run_backup(harness, server)
            self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
            self.assertIn("share", failed.stderr.lower())
            contents = harness.exec_in(
                server,
                ["python3", "-c", "import os; print(os.listdir('/srv/garage-backup'))"],
                check=False,
            )
            self.assertEqual(
                contents.stdout.strip(),
                "[]",
                "an unmounted share must receive no files on the system disk",
            )

            harness.restart_container(server, timeout=120)
            self._wait_for_systemd(harness, server)
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            mounted = harness.exec_in(
                server, ["findmnt", "-n", "/srv/garage-backup"], check=False
            )
            self.assertNotEqual(mounted.returncode, 0)
            fetched = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "get",
                bucket=MOUSEION_BUCKET,
                key="live.txt",
            )
            self.assertTrue(fetched.get("ok"), fetched)
            self.assertEqual(fetched.get("body"), "live object")
            still_failed = self._run_backup(harness, server)
            self.assertNotEqual(still_failed.returncode, 0)
            contents = harness.exec_in(
                server,
                ["python3", "-c", "import os; print(os.listdir('/srv/garage-backup'))"],
                check=False,
            )
            self.assertEqual(contents.stdout.strip(), "[]")
        self.assertEqual(harness.remaining_resources(), [])

    def test_existing_repository_is_reused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk, extra_vars, _ = self._start_backup_ready(harness, server)
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET,),
                context="existing repository setup",
            )
            put = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="kept.txt",
                payload="kept before wipe",
            )
            self.assertTrue(put.get("ok"), put)
            first = self._run_backup(harness, server)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            before = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(before), 1, before)
            snapshot_id = str(before[0]["id"])

            wrong_vars = dict(extra_vars)
            wrong_vars["vault_object_store_restic_password"] = "wrong-restic-password"
            wrong = self._run_object_store(harness, server, wrong_vars)
            self.assertNotEqual(wrong.returncode, 0, wrong.diagnostics())
            after_wrong = self._snapshots(
                harness, server, MOUSEION_BUCKET, password=RESTIC_PASSWORD
            )
            self.assertEqual(len(after_wrong), 1, after_wrong)

            repaired = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(repaired, server, context="restored password")

            # The blank-disk rebuild below runs with the correct password and
            # reuses the retained repository after the wrong-password failure.
            harness.exec_in(server, ["systemctl", "stop", "garage.service"])
            unmounted = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "for _ in $(seq 30); do umount /srv/garage && exit 0; sleep 0.5; done; exit 1",
                ],
                check=False,
            )
            self.assertEqual(unmounted.returncode, 0, unmounted.stdout + unmounted.stderr)
            harness.detach_loop_disk(disk)
            blank_disk = harness.attach_loop_disk(size_gib=50, name="garage-data-blank")
            blank_vars = dict(extra_vars)
            blank_vars["object_store_data_device"] = blank_disk.device
            rebuilt = self._run_object_store(harness, server, blank_vars)
            self._assert_server_ok(rebuilt, server, context="blank data disk")
            self._wait_for_garage(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET,),
                keep_ids={MOUSEION_BUCKET: {snapshot_id}},
                context="blank data disk setup",
            )

            kept = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(kept), 1, kept)
            self.assertEqual(str(kept[0]["id"]), snapshot_id)

            next_run = self._run_backup(harness, server)
            self.assertNotEqual(next_run.returncode, 0, next_run.stdout + next_run.stderr)
            self.assertIn("empty", next_run.stderr)
            still = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(still), 1, still)
            self.assertEqual(str(still[0]["id"]), snapshot_id)
        self.assertEqual(harness.remaining_resources(), [])

    def test_retention_is_per_app(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            apps = [
                self._mouseion_app(harness),
                self._other_app(harness, backup_retention_days=5),
            ]
            _, extra_vars, _ = self._start_backup_ready(
                harness, server, apps=apps
            )
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET, OTHER_BUCKET),
                context="retention setup",
            )

            base = datetime.now(timezone.utc).replace(
                minute=0, second=0, microsecond=0
            ) - timedelta(hours=1)
            times = {
                "latest": base,
                "within1h": base - timedelta(hours=1),
                "within1h_pair": base - timedelta(minutes=30),
                "within1d12h": base - timedelta(days=1, hours=12),
                "pair3d_a": (base - timedelta(days=3)).replace(minute=15),
                "pair3d_b": (base - timedelta(days=3)).replace(minute=45),
                "older6d": base - timedelta(days=6),
                "pair10d_a": (base - timedelta(days=10)).replace(minute=20),
                "pair10d_b": (base - timedelta(days=10)).replace(minute=50),
                "older62d": base - timedelta(days=62),
                "older64d": base - timedelta(days=64),
                "older90d": base - timedelta(days=90),
            }
            for bucket in (MOUSEION_BUCKET, OTHER_BUCKET):
                for label, when in times.items():
                    self._create_snapshot(
                        harness,
                        server,
                        bucket,
                        when,
                        marker=f"{bucket}-{label}",
                    )

            checked = self._run_backup_check(harness, server)
            self.assertEqual(
                checked.returncode, 0, checked.stdout + checked.stderr
            )
            success = self._check_success_time(harness, server)
            self.assertRegex(
                success, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
            )

            mouseion_times = {
                self._snapshot_time(item)
                for item in self._snapshots(harness, server, MOUSEION_BUCKET)
            }
            other_times = {
                self._snapshot_time(item)
                for item in self._snapshots(harness, server, OTHER_BUCKET)
            }
            recent = {
                times["latest"].replace(tzinfo=None),
                times["within1h"].replace(tzinfo=None),
                times["within1h_pair"].replace(tzinfo=None),
                times["within1d12h"].replace(tzinfo=None),
            }
            pair3 = {
                times["pair3d_a"].replace(tzinfo=None),
                times["pair3d_b"].replace(tzinfo=None),
            }
            pair10 = {
                times["pair10d_a"].replace(tzinfo=None),
                times["pair10d_b"].replace(tzinfo=None),
            }
            self.assertTrue(recent <= mouseion_times, mouseion_times)
            self.assertEqual(len(mouseion_times & pair3), 1, mouseion_times)
            self.assertEqual(len(mouseion_times & pair10), 1, mouseion_times)
            self.assertIn(times["older6d"].replace(tzinfo=None), mouseion_times)
            self.assertIn(times["older62d"].replace(tzinfo=None), mouseion_times)
            self.assertNotIn(
                times["older64d"].replace(tzinfo=None), mouseion_times
            )
            self.assertNotIn(
                times["older90d"].replace(tzinfo=None), mouseion_times
            )
            self.assertEqual(len(mouseion_times), 8, mouseion_times)

            self.assertTrue(recent <= other_times, other_times)
            self.assertEqual(len(other_times & pair3), 1, other_times)
            self.assertEqual(len(other_times & pair10), 0, other_times)
            for older in ("older6d", "older62d", "older64d", "older90d"):
                self.assertNotIn(
                    times[older].replace(tzinfo=None), other_times
                )
            self.assertEqual(len(other_times), 5, other_times)

            for timer in (
                "alexandria-object-backup.timer",
                "alexandria-object-backup-check.timer",
            ):
                harness.exec_in(server, ["systemctl", "start", timer])
            second = self._run_object_store(harness, server, extra_vars)
            self._assert_zero_changes(
                second, server, context="retention second run"
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_removed_app_keeps_its_snapshots(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            _, extra_vars, _ = self._start_backup_ready(
                harness,
                server,
                apps=[self._mouseion_app(harness), self._other_app(harness)],
            )
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET, OTHER_BUCKET),
                context="removed app setup",
            )
            old = datetime.now(timezone.utc).replace(
                microsecond=0
            ) - timedelta(days=100)
            recent = datetime.now(timezone.utc).replace(
                microsecond=0
            ) - timedelta(hours=1)
            for bucket, label in (
                (MOUSEION_BUCKET, "mouseion"),
                (OTHER_BUCKET, "other"),
            ):
                self._create_snapshot(
                    harness,
                    server,
                    bucket,
                    old,
                    marker=f"old-{label}",
                )
                self._create_snapshot(
                    harness,
                    server,
                    bucket,
                    recent,
                    marker=f"recent-{label}",
                )
            removed_snaps = self._snapshots(
                harness, server, MOUSEION_BUCKET
            )
            kept_snaps = self._snapshots(harness, server, OTHER_BUCKET)
            self.assertEqual(len(removed_snaps), 2, removed_snaps)
            self.assertEqual(len(kept_snaps), 2, kept_snaps)
            recent_mouseion = next(
                item
                for item in removed_snaps
                if self._snapshot_time(item) == recent.replace(tzinfo=None)
            )
            kept_ids = {str(item["id"]) for item in kept_snaps}

            removed_vars = dict(extra_vars)
            removed_vars["object_store_apps"] = [self._mouseion_app(harness)]
            removed = self._run_object_store(harness, server, removed_vars)
            self._assert_server_ok(
                removed, server, context="removed app retention setup"
            )
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness,
                server,
                (MOUSEION_BUCKET, OTHER_BUCKET),
                keep_ids={
                    MOUSEION_BUCKET: {
                        str(item["id"]) for item in removed_snaps
                    },
                    OTHER_BUCKET: kept_ids,
                },
                context="removed app retention setup",
            )

            checked = self._run_backup_check(harness, server)
            self.assertEqual(
                checked.returncode, 0, checked.stdout + checked.stderr
            )
            self.assertRegex(
                self._check_success_time(harness, server),
                r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$",
            )
            mouseion_after = self._snapshots(
                harness, server, MOUSEION_BUCKET
            )
            self.assertEqual(len(mouseion_after), 1, mouseion_after)
            self.assertEqual(
                str(mouseion_after[0]["id"]),
                str(recent_mouseion["id"]),
                "the configured app's old snapshot should be thinned",
            )
            kept_after = self._snapshots(harness, server, OTHER_BUCKET)
            self.assertEqual(
                {str(item["id"]) for item in kept_after},
                kept_ids,
                "a removed app's snapshots must be left untouched",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_weekly_check_finds_corruption(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="corruption check setup"
            )
            self._create_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                datetime.now(timezone.utc).replace(microsecond=0)
                - timedelta(minutes=5),
                marker="corruption-check-data",
            )
            first = self._run_backup_check(harness, server)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            success_before = self._check_success_time(harness, server)
            self.assertRegex(
                success_before, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
            )

            time.sleep(1.1)
            corrupt = harness.exec_in(
                server,
                ["python3", "-c", """
import os

root = "/srv/garage-backup/restic/data"
for current, dirs, files in os.walk(root):
    for name in sorted(files):
        path = os.path.join(current, name)
        with open(path, "r+b") as handle:
            first = handle.read(1)
            handle.seek(0)
            handle.write(bytes([first[0] ^ 0xFF]))
        print(path)
        raise SystemExit(0)
raise SystemExit("no repository data file to corrupt")
"""],
            )
            self.assertTrue(corrupt.stdout.strip(), corrupt.stderr)

            failed = self._run_backup_check(harness, server)
            self.assertNotEqual(
                failed.returncode, 0, failed.stdout + failed.stderr
            )
            self.assertEqual(
                self._check_success_time(harness, server),
                success_before,
                "a failed check must leave the success time unchanged",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_backup_runs_during_check(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="backup during check setup"
            )
            source = "/root/object-check-large-source"
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /root/object-check-large-source && "
                    "head -c 33554432 /dev/urandom > "
                    "/root/object-check-large-source/payload.bin",
                ],
                timeout=120,
            )
            self._create_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                datetime.now(timezone.utc).replace(microsecond=0)
                - timedelta(minutes=5),
                source_path=source,
            )

            orchestrator = """
import json
import os
import subprocess
import time

check = subprocess.Popen(
    ["/usr/local/sbin/alexandria-object-backup-check"],
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
)
frozen_pid = None
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open("/proc/" + name + "/cmdline", "rb") as handle:
                raw = handle.read()
        except OSError:
            continue
        argv = [part.decode("utf-8", "replace") for part in raw.split(b"\\0") if part]
        if (
            argv
            and os.path.basename(argv[0]) == "restic"
            and "check" in argv
            and "--read-data" in argv
        ):
            try:
                os.kill(int(name), 19)
            except ProcessLookupError:
                continue
            frozen_pid = int(name)
            break
    if frozen_pid is not None or check.poll() is not None:
        break
    time.sleep(0.001)
if frozen_pid is None:
    out, err = check.communicate(timeout=30)
    print(json.dumps({"frozen": False, "check_rc": check.returncode, "check_out": out, "check_err": err}))
    raise SystemExit(0)
backup_result = None
try:
    backup = subprocess.run(
        ["/usr/local/sbin/alexandria-object-backup", "--allow-empty", "mouseion"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    backup_result = {"rc": backup.returncode, "stdout": backup.stdout, "stderr": backup.stderr}
except subprocess.TimeoutExpired as error:
    backup_result = {"rc": None, "timeout": True, "stdout": error.stdout or "", "stderr": error.stderr or ""}
os.kill(frozen_pid, 18)
try:
    out, err = check.communicate(timeout=60)
    check_rc = check.returncode
except subprocess.TimeoutExpired:
    check.kill()
    out, err = check.communicate()
    check_rc = None
print(json.dumps({"frozen": True, "backup": backup_result, "check_rc": check_rc, "check_out": out, "check_err": err}))
"""
            result = harness.exec_in(
                server,
                ["python3", "-c", orchestrator],
                check=False,
                timeout=150,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            observed = json.loads(result.stdout)
            self.assertTrue(
                observed.get("frozen"),
                f"restic check read-back was never observed: {observed}",
            )
            backup_result = observed["backup"]
            self.assertEqual(
                backup_result["rc"],
                0,
                f"backup during check failed: {backup_result}",
            )
            self.assertEqual(
                observed.get("check_rc"),
                0,
                f"check failed alongside backup: {observed}",
            )
            self.assertRegex(
                self._check_success_time(harness, server),
                r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_invalid_retention_is_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            cases = [
                ("below three", 2),
                ("zero", 0),
                ("negative", -5),
                ("fraction", 1.5),
                ("fraction above three", 3.5),
                ("integral float", 3.0),
                ("string", "5"),
                ("boolean", True),
            ]
            for label, value in cases:
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(
                        harness,
                        "/dev/does-not-exist",
                        apps=[
                            self._mouseion_app(
                                harness, backup_retention_days=value
                            )
                        ],
                    ),
                )
                self.assertNotEqual(
                    result.returncode, 0, f"{label}\n{result.diagnostics()}"
                )
                output = result.stdout + result.stderr
                self.assertIn(
                    "backup_retention_days", output, f"{label}\n{output}"
                )
                self.assertNotIn("existing block device", output, label)

            accepted = self._run_object_store(
                harness,
                server,
                self._object_store_vars(
                    harness,
                    "/dev/does-not-exist",
                    apps=[
                        self._mouseion_app(
                            harness, backup_retention_days=3
                        )
                    ],
                ),
            )
            self.assertNotEqual(accepted.returncode, 0, accepted.diagnostics())
            accepted_output = accepted.stdout + accepted.stderr
            self.assertNotIn(
                "optional backup_retention_days must be a whole number",
                accepted_output,
            )
            self.assertIn("existing block device", accepted_output)
        self.assertEqual(harness.remaining_resources(), [])

    def test_invalid_expiry_is_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            cases = [
                (
                    "zero days",
                    [self._mouseion_app(harness, expire_after_days=0)],
                    "expire_after_days",
                ),
                (
                    "fractional days",
                    [self._mouseion_app(harness, expire_after_days=1.5)],
                    "expire_after_days",
                ),
                (
                    "string days",
                    [self._mouseion_app(harness, expire_after_days="30")],
                    "expire_after_days",
                ),
                (
                    "prefix without days",
                    [self._mouseion_app(harness, expire_prefix="uploads/")],
                    "expire_prefix",
                ),
                (
                    "empty prefix",
                    [
                        self._mouseion_app(
                            harness,
                            expire_after_days=30,
                            expire_prefix="",
                        )
                    ],
                    "expire_prefix",
                ),
            ]
            for label, apps, expected in cases:
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(
                        harness,
                        "/dev/does-not-exist",
                        apps=apps,
                    ),
                )
                self.assertNotEqual(
                    result.returncode, 0, f"{label}\n{result.diagnostics()}"
                )
                output = result.stdout + result.stderr
                self.assertIn(expected, output, f"{label}\n{output}")
                self.assertNotIn("existing block device", output, label)
        self.assertEqual(harness.remaining_resources(), [])

    def test_expiry_rule_is_added_and_a_hand_set_rule_removed(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            plain_vars = self._object_store_vars(
                harness, disk.device, apps=[self._mouseion_app(harness)]
            )
            first = self._run_object_store(harness, server, plain_vars)
            self._assert_server_ok(first, server, context="expiry setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            management_id, management_secret = self._management_key_credentials(
                harness, server
            )
            self.assertEqual(
                self._lifecycle_rules(
                    harness,
                    client,
                    management_id,
                    management_secret,
                    bucket=MOUSEION_BUCKET,
                ),
                [],
            )

            hand_set = self._s3_lifecycle_operation(
                harness,
                client,
                management_id,
                management_secret,
                "put",
                bucket=MOUSEION_BUCKET,
                config={
                    "Rules": [
                        {
                            "ID": "hand-set",
                            "Status": "Enabled",
                            "Filter": {"Prefix": ""},
                            "Expiration": {"Days": 10},
                        }
                    ]
                },
            )
            self.assertTrue(hand_set.get("ok"), hand_set)
            cleared = self._run_object_store(harness, server, plain_vars)
            self._assert_server_ok(cleared, server, context="hand-set rule removal")
            self.assertGreater(cleared.changed, 0, cleared.diagnostics())
            self.assertEqual(
                self._lifecycle_rules(
                    harness,
                    client,
                    management_id,
                    management_secret,
                    bucket=MOUSEION_BUCKET,
                ),
                [],
            )

            configured_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness, expire_after_days=30)],
            )
            configured = self._run_object_store(harness, server, configured_vars)
            self._assert_server_ok(configured, server, context="expiry added")
            self.assertGreater(configured.changed, 0, configured.diagnostics())
            rules = self._lifecycle_rules(
                harness,
                client,
                management_id,
                management_secret,
                bucket=MOUSEION_BUCKET,
            )
            self.assertEqual(len(rules), 1, rules)
            self.assertEqual(rules[0].get("ID"), "alexandria-expiry")
            self.assertEqual(rules[0].get("Status"), "Enabled")
            self.assertEqual(rules[0].get("Expiration", {}).get("Days"), 30)
            self.assertNotIn("Date", rules[0].get("Expiration", {}))
            prefix = (rules[0].get("Filter") or {}).get(
                "Prefix", rules[0].get("Prefix", "")
            )
            self.assertFalse(prefix, rules[0])

            repeated = self._run_object_store(harness, server, configured_vars)
            self._assert_zero_changes(repeated, server, context="expiry second run")
        self.assertEqual(harness.remaining_resources(), [])

    def test_expiry_rule_follows_changes_and_removal(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            plain_vars = self._object_store_vars(
                harness, disk.device, apps=[self._mouseion_app(harness)]
            )
            configured_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness, expire_after_days=30)],
            )
            first = self._run_object_store(harness, server, configured_vars)
            self._assert_server_ok(first, server, context="expiry set on first run")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            management_id, management_secret = self._management_key_credentials(
                harness, server
            )
            rules = self._lifecycle_rules(
                harness,
                client,
                management_id,
                management_secret,
                bucket=MOUSEION_BUCKET,
            )
            self.assertEqual(len(rules), 1, rules)
            self.assertEqual(rules[0].get("Expiration", {}).get("Days"), 30)

            changed_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[
                    self._mouseion_app(
                        harness,
                        expire_after_days=7,
                        expire_prefix="uploads/",
                    )
                ],
            )
            changed = self._run_object_store(harness, server, changed_vars)
            self._assert_server_ok(changed, server, context="expiry changed")
            self.assertGreater(changed.changed, 0, changed.diagnostics())
            rules = self._lifecycle_rules(
                harness,
                client,
                management_id,
                management_secret,
                bucket=MOUSEION_BUCKET,
            )
            self.assertEqual(len(rules), 1, rules)
            self.assertEqual(rules[0].get("ID"), "alexandria-expiry")
            self.assertEqual(rules[0].get("Status"), "Enabled")
            self.assertEqual(rules[0].get("Expiration", {}).get("Days"), 7)
            self.assertEqual(
                (rules[0].get("Filter") or {}).get(
                    "Prefix", rules[0].get("Prefix")
                ),
                "uploads/",
            )

            removed = self._run_object_store(harness, server, plain_vars)
            self._assert_server_ok(removed, server, context="expiry removed")
            self.assertGreater(removed.changed, 0, removed.diagnostics())
            self.assertEqual(
                self._lifecycle_rules(
                    harness,
                    client,
                    management_id,
                    management_secret,
                    bucket=MOUSEION_BUCKET,
                ),
                [],
            )
            removed_again = self._run_object_store(harness, server, plain_vars)
            self._assert_zero_changes(
                removed_again, server, context="expiry removed second run"
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_app_key_cannot_change_expiry(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)

            plain_vars = self._object_store_vars(
                harness, disk.device, apps=[self._mouseion_app(harness)]
            )
            first = self._run_object_store(harness, server, plain_vars)
            self._assert_server_ok(first, server, context="expiry permission setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            management_id, management_secret = self._management_key_credentials(
                harness, server
            )
            attempt = {
                "Rules": [
                    {
                        "ID": "app-attempt",
                        "Status": "Enabled",
                        "Expiration": {"Days": 3},
                    }
                ]
            }

            put_without_rule = self._s3_lifecycle_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                config=attempt,
            )
            self.assertFalse(put_without_rule.get("ok"), put_without_rule)
            self.assertEqual(put_without_rule.get("status"), 403, put_without_rule)
            delete_without_rule = self._s3_lifecycle_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "delete",
                bucket=MOUSEION_BUCKET,
            )
            self.assertFalse(delete_without_rule.get("ok"), delete_without_rule)
            self.assertEqual(
                delete_without_rule.get("status"), 403, delete_without_rule
            )

            put_object = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="owned-object.txt",
                payload="owned-by-mouseion",
            )
            self.assertTrue(put_object.get("ok"), put_object)
            management_list = self._s3_client_operation(
                harness,
                client,
                management_id,
                management_secret,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertFalse(management_list.get("ok"), management_list)
            self.assertEqual(management_list.get("status"), 403, management_list)

            expiring_vars = self._object_store_vars(
                harness,
                disk.device,
                apps=[self._mouseion_app(harness, expire_after_days=30)],
            )
            configured = self._run_object_store(harness, server, expiring_vars)
            self._assert_server_ok(configured, server, context="expiry permission rule")
            self.assertGreater(configured.changed, 0, configured.diagnostics())
            rules_before = self._lifecycle_rules(
                harness,
                client,
                management_id,
                management_secret,
                bucket=MOUSEION_BUCKET,
            )
            self.assertEqual(len(rules_before), 1, rules_before)

            put_with_rule = self._s3_lifecycle_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                config=attempt,
            )
            self.assertFalse(put_with_rule.get("ok"), put_with_rule)
            self.assertEqual(put_with_rule.get("status"), 403, put_with_rule)
            delete_with_rule = self._s3_lifecycle_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "delete",
                bucket=MOUSEION_BUCKET,
            )
            self.assertFalse(delete_with_rule.get("ok"), delete_with_rule)
            self.assertEqual(delete_with_rule.get("status"), 403, delete_with_rule)
            rules_after = self._lifecycle_rules(
                harness,
                client,
                management_id,
                management_secret,
                bucket=MOUSEION_BUCKET,
            )
            self.assertEqual(rules_after, rules_before)
            management_list_after = self._s3_client_operation(
                harness,
                client,
                management_id,
                management_secret,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertFalse(management_list_after.get("ok"), management_list_after)
            self.assertEqual(
                management_list_after.get("status"), 403, management_list_after
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_expired_objects_are_deleted(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            client = self._start_s3_client(harness)
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness, disk.device, apps=[self._mouseion_app(harness)]
            )
            first = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(first, server, context="expiry worker setup")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            management_id, management_secret = self._management_key_credentials(
                harness, server
            )

            for key in ("uploads/old.txt", "uploads/sub/old2.txt", "kept/keep.txt"):
                put = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "put",
                    bucket=MOUSEION_BUCKET,
                    key=key,
                    payload=f"payload-{key}",
                )
                self.assertTrue(put.get("ok"), put)

            past_date_rule = self._s3_lifecycle_operation(
                harness,
                client,
                management_id,
                management_secret,
                "put",
                bucket=MOUSEION_BUCKET,
                config={
                    "Rules": [
                        {
                            "ID": "alexandria-expiry",
                            "Status": "Enabled",
                            "Filter": {"Prefix": "uploads/"},
                            "Expiration": {"Date": "2000-01-01T00:00:00Z"},
                        }
                    ]
                },
            )
            self.assertTrue(past_date_rule.get("ok"), past_date_rule)

            removed_state = harness.exec_in(
                server,
                ["rm", "-f", "/srv/garage/meta/lifecycle_worker_state"],
                check=False,
            )
            self.assertEqual(removed_state.returncode, 0, removed_state.stderr)
            restarted = harness.exec_in(
                server,
                ["systemctl", "restart", "garage.service"],
                check=False,
                timeout=120,
            )
            self.assertEqual(restarted.returncode, 0, restarted.stderr)
            self._wait_for_garage(harness, server)

            deadline = time.monotonic() + 90
            keys: list[str] = []
            while time.monotonic() < deadline:
                listed = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "list",
                    bucket=MOUSEION_BUCKET,
                )
                self.assertTrue(listed.get("ok"), listed)
                keys = list(listed.get("keys", []))
                if "uploads/old.txt" not in keys and "uploads/sub/old2.txt" not in keys:
                    break
                time.sleep(0.5)
            self.assertNotIn("uploads/old.txt", keys)
            self.assertNotIn("uploads/sub/old2.txt", keys)
            self.assertIn("kept/keep.txt", keys)
        self.assertEqual(harness.remaining_resources(), [])

    def _run_restore(
        self, harness: DockerHarness, server: str, *args: object
    ):
        return harness.exec_in(
            server,
            [
                "/usr/local/sbin/alexandria-object-restore",
                *[str(arg) for arg in args],
            ],
            check=False,
            timeout=300,
        )

    def _install_restore_verification_pause(
        self, harness: DockerHarness, server: str
    ) -> None:
        self._install_rclone_wrapper(
            harness,
            server,
            ": > /root/restore-pause-entered\n"
            "while [ ! -e /root/restore-pause-release ]; do sleep 0.05; done\n"
            "exec @REAL@ \"$@\"\n",
        )

    def _start_paused_live_restore(
        self, harness: DockerHarness, server: str
    ) -> None:
        harness.exec_in(
            server,
            [
                "rm",
                "-f",
                "/root/restore-rc",
                "/root/restore.log",
                "/root/restore-pause-entered",
                "/root/restore-pause-release",
            ],
        )
        harness.exec_detached(
            server,
            [
                "sh",
                "-c",
                "rm -f /root/restore-rc; "
                "/usr/local/sbin/alexandria-object-restore live --app mouseion "
                "> /root/restore.log 2>&1; echo $? > /root/restore-rc",
            ],
        )
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            entered = harness.exec_in(
                server,
                ["sh", "-c", "test -f /root/restore-pause-entered"],
                check=False,
            )
            if entered.returncode == 0:
                return
            finished = harness.exec_in(
                server,
                ["sh", "-c", "test -f /root/restore-rc"],
                check=False,
            )
            if finished.returncode == 0:
                log = harness.exec_in(
                    server, ["cat", "/root/restore.log"], check=False
                )
                self.fail(
                    "live restore finished before verification paused:\n"
                    + log.stdout
                    + log.stderr
                )
            time.sleep(0.05)
        self.fail("live restore never reached the verification pause")

    def _resume_paused_live_restore(
        self, harness: DockerHarness, server: str
    ) -> tuple[int, str]:
        harness.exec_in(server, ["touch", "/root/restore-pause-release"])
        waited = harness.exec_in(
            server,
            [
                "sh",
                "-c",
                "for _ in $(seq 900); do "
                "[ -f /root/restore-rc ] && exit 0; sleep 0.1; done; exit 1",
            ],
            check=False,
            timeout=120,
        )
        self.assertEqual(waited.returncode, 0, waited.stdout + waited.stderr)
        rc = harness.exec_in(server, ["cat", "/root/restore-rc"]).stdout.strip()
        log = harness.exec_in(server, ["cat", "/root/restore.log"], check=False).stdout
        return int(rc), log

    def _make_snapshot(
        self,
        harness: DockerHarness,
        server: str,
        bucket: str,
        files: dict[str, str],
        time_value: str,
    ) -> str:
        mirror_dir = f"/srv/garage/mirror/{bucket}"
        script = """
import json
import os
import shutil
import sys

base = sys.argv[1]
objects = os.path.join(base, "objects")
shutil.rmtree(base, ignore_errors=True)
os.makedirs(objects)
payloads = json.load(sys.stdin)
for key, payload in payloads.items():
    path = os.path.join(objects, key)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(payload)
"""
        harness.exec_in(
            server,
            ["python3", "-c", script, mirror_dir],
            input=json.dumps(files),
        )
        before = {str(item["id"]) for item in self._snapshots(harness, server, bucket)}
        restic_time = time_value.replace("T", " ").rstrip("Z")
        backup = harness.exec_in(
            server,
            [
                "sh",
                "-c",
                (
                    f"cd {mirror_dir} && exec restic backup --host obj01 "
                    f"--tag bucket={bucket} --time '{restic_time}' ."
                ),
            ],
            check=False,
            timeout=180,
            env={
                "RESTIC_REPOSITORY": "/srv/garage-backup/restic",
                "RESTIC_PASSWORD_FILE": "/etc/alexandria/object-restic-password",
                "TZ": "UTC",
            },
        )
        self.assertEqual(backup.returncode, 0, backup.stdout + backup.stderr)
        after = self._snapshots(harness, server, bucket)
        created = [item for item in after if str(item["id"]) not in before]
        self.assertEqual(len(created), 1, created)
        return str(created[0]["id"])

    def _bucket_aliases(self, harness: DockerHarness, server: str) -> set[str]:
        listed = self._garage_json_api(harness, server, "ListBucketsInfo", {})
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        aliases: set[str] = set()
        for bucket in json.loads(listed.stdout):
            aliases.update(bucket.get("globalAliases") or [])
        return aliases

    def _key_names(self, harness: DockerHarness, server: str) -> list[str]:
        listed = self._garage_json_api(harness, server, "ListKeysInfo", {})
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        return [str(item.get("name", "")) for item in json.loads(listed.stdout)]

    def _key_ids(self, harness: DockerHarness, server: str) -> set[str]:
        listed = self._garage_json_api(harness, server, "ListKeysInfo", {})
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        return {
            str(item.get("accessKeyId"))
            for item in json.loads(listed.stdout)
            if item.get("accessKeyId")
        }

    def _restore_path_state(
        self, harness: DockerHarness, server: str, path: str
    ) -> bool:
        result = harness.exec_in(
            server,
            [
                "python3",
                "-c",
                "import os, sys; print(os.path.exists(sys.argv[1]))",
                path,
            ],
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip() == "True"

    def test_restore_uses_both_snapshots(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="restore both setup"
            )
            self._wait_for_nginx(harness, server)
            first_id = self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {"deleted-after-t.txt": "deleted payload", "base.txt": "base"},
                "2027-01-05T10:00:00Z",
            )
            second_id = self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {"written-between.txt": "written payload", "base.txt": "base"},
                "2027-01-05T14:00:00Z",
            )
            result = self._run_restore(
                harness,
                server,
                "scratch",
                "--app",
                "mouseion",
                "--at",
                "2027-01-05T12:00:00Z",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(first_id, result.stdout)
            self.assertIn(second_id, result.stdout)
            key_path = "/root/.alexandria-object-restore-mouseion.key"
            self.assertIn(key_path, result.stdout)
            stat = harness.exec_in(server, ["stat", "-c", "%a %U %G", key_path])
            self.assertEqual(stat.stdout.strip(), "600 root root")
            key = json.loads(
                harness.exec_in(server, ["cat", key_path]).stdout
            )
            self.assertEqual(key["bucket"], MOUSEION_BUCKET + "-restore")
            self.assertEqual(key["hostname"], S3_CERT_NAME)
            self.assertEqual(key["endpoint"], f"https://{S3_CERT_NAME}:443")
            self.assertTrue(key["access_key_id"])
            secret = key["secret_access_key"]
            self.assertTrue(secret)
            self._assert_secret_not_in_output(secret, result.stdout + result.stderr)
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )

            client = self._start_s3_client(harness)
            listed = self._s3_client_operation(
                harness,
                client,
                key["access_key_id"],
                secret,
                "list",
                bucket=key["bucket"],
            )
            self.assertTrue(listed.get("ok"), listed)
            self.assertEqual(
                sorted(listed.get("keys", [])),
                ["base.txt", "deleted-after-t.txt", "written-between.txt"],
            )
            for object_key, payload in (
                ("deleted-after-t.txt", "deleted payload"),
                ("written-between.txt", "written payload"),
                ("base.txt", "base"),
            ):
                fetched = self._s3_client_operation(
                    harness,
                    client,
                    key["access_key_id"],
                    secret,
                    "get",
                    bucket=key["bucket"],
                    key=object_key,
                )
                self.assertTrue(fetched.get("ok"), fetched)
                self.assertEqual(fetched.get("body"), payload, object_key)
        self.assertEqual(harness.remaining_resources(), [])

    def test_restore_refuses_unsafe_choices(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="restore refusal setup"
            )
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {"same.txt": "one"},
                "2027-01-05T00:00:00Z",
            )
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {"same.txt": "one", "gap.txt": "two"},
                "2027-01-06T01:00:00Z",
            )
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {"same.txt": "one"},
                "2027-01-07T00:00:00Z",
            )
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {"same.txt": "two"},
                "2027-01-07T06:00:00Z",
            )
            cases = (
                (
                    "before first",
                    "2026-12-31T23:59:59Z",
                    ("no snapshot was started before",),
                ),
                (
                    "after last",
                    "2027-01-08T00:00:00Z",
                    ("no snapshot was started at or after",),
                ),
                (
                    "gap",
                    "2027-01-05T12:00:00Z",
                    ("24 hours",),
                ),
                (
                    "different content",
                    "2027-01-07T03:00:00Z",
                    ("different content", "same.txt"),
                ),
                (
                    "invalid time",
                    "not-a-time",
                    ("--at",),
                ),
            )
            for label, time_value, expected in cases:
                result = self._run_restore(
                    harness,
                    server,
                    "scratch",
                    "--app",
                    "mouseion",
                    "--at",
                    time_value,
                )
                self.assertNotEqual(
                    result.returncode, 0, f"{label}\n{result.stdout}{result.stderr}"
                )
                output = result.stdout + result.stderr
                for token in expected:
                    self.assertIn(token, output, f"{label}: {output}")
            self.assertNotIn(
                MOUSEION_BUCKET + "-restore",
                self._bucket_aliases(harness, server),
            )
            self.assertFalse(
                self._restore_path_state(
                    harness, server, "/root/.alexandria-object-restore-mouseion.key"
                )
            )
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_restore_refuses_when_capacity_would_reach_70_percent(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=1, name="garage-data-small")
            baseline = self._run_baseline(harness, server)
            self.assertEqual(baseline.returncode, 0, baseline.diagnostics())
            harness.start_nfs_share(server)
            extra_vars = self._object_store_vars(
                harness,
                disk.device,
                object_store_data_size_bytes=str(1024 ** 3),
            )
            setup = self._run_object_store(harness, server, extra_vars)
            self._assert_server_ok(setup, server, context="small disk setup")
            self._wait_for_garage(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="capacity restore setup"
            )
            # 400 MiB used + 200 MiB unpacked stays below 70 percent, but
            # adding the 200 MiB upload copy crosses it.
            fill = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "dd if=/dev/zero of=/srv/garage/fill.bin bs=1M count=400 status=none",
                ],
                check=False,
                timeout=120,
            )
            self.assertEqual(fill.returncode, 0, fill.stderr)
            mirror_dir = f"/srv/garage/mirror/{MOUSEION_BUCKET}"
            snapshot = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    (
                        f"rm -rf {mirror_dir} && mkdir -p {mirror_dir}/objects && "
                        f"dd if=/dev/zero of={mirror_dir}/objects/big.bin "
                        "bs=1M count=200 status=none && "
                        f"cd {mirror_dir} && exec restic backup --host obj01 "
                        f"--tag bucket={MOUSEION_BUCKET} "
                        "--time '2027-01-05 10:00:00' ."
                    ),
                ],
                check=False,
                timeout=240,
                env={
                    "RESTIC_REPOSITORY": "/srv/garage-backup/restic",
                    "RESTIC_PASSWORD_FILE": "/etc/alexandria/object-restic-password",
                    "TZ": "UTC",
                },
            )
            self.assertEqual(
                snapshot.returncode, 0, snapshot.stdout + snapshot.stderr
            )
            harness.exec_in(server, ["rm", "-rf", mirror_dir])
            result = self._run_restore(
                harness, server, "scratch", "--app", "mouseion"
            )
            self.assertNotEqual(
                result.returncode, 0, result.stdout + result.stderr
            )
            output = result.stdout + result.stderr
            self.assertIn("70 percent", output)
            self.assertIn(
                str(2 * 200 * 1024 * 1024),
                output,
                "capacity projection must include unpacking and the upload copy",
            )
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )
            self.assertNotIn(
                MOUSEION_BUCKET + "-restore",
                self._bucket_aliases(harness, server),
            )
            self.assertFalse(
                self._restore_path_state(
                    harness, server, "/root/.alexandria-object-restore-mouseion.key"
                )
            )

            refill = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "rm -f /srv/garage/fill.bin && "
                    "dd if=/dev/zero of=/srv/garage/fill.bin bs=1M count=600 status=none",
                ],
                check=False,
                timeout=120,
            )
            self.assertEqual(refill.returncode, 0, refill.stderr)
            unpack_only = self._run_restore(
                harness, server, "scratch", "--app", "mouseion"
            )
            self.assertNotEqual(
                unpack_only.returncode,
                0,
                unpack_only.stdout + unpack_only.stderr,
            )
            self.assertIn("70 percent", unpack_only.stdout + unpack_only.stderr)
        self.assertEqual(harness.remaining_resources(), [])

    def test_live_restore_only_adds(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="live restore setup"
            )
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            for object_key, payload in (
                ("newer.txt", "newer live content"),
                ("changed.txt", "live changed content"),
                ("same.txt", "same"),
            ):
                put = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "put",
                    bucket=MOUSEION_BUCKET,
                    key=object_key,
                    payload=payload,
                )
                self.assertTrue(put.get("ok"), put)
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {
                    "missing.txt": "restore me",
                    "changed.txt": "backup old content",
                    "same.txt": "same",
                },
                "2027-01-05T10:00:00Z",
            )
            keys_before = self._key_names(harness, server)
            result = self._run_restore(
                harness, server, "live", "--app", "mouseion"
            )
            self.assertNotEqual(
                result.returncode, 0, result.stdout + result.stderr
            )
            self.assertIn("changed.txt", result.stdout + result.stderr)
            self.assertEqual(self._key_names(harness, server), keys_before)
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )
            listed = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertTrue(listed.get("ok"), listed)
            self.assertEqual(
                sorted(listed.get("keys", [])),
                ["changed.txt", "missing.txt", "newer.txt", "same.txt"],
            )
            expected = {
                "missing.txt": "restore me",
                "newer.txt": "newer live content",
                "changed.txt": "live changed content",
                "same.txt": "same",
            }
            for object_key, payload in expected.items():
                fetched = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "get",
                    bucket=MOUSEION_BUCKET,
                    key=object_key,
                )
                self.assertTrue(fetched.get("ok"), fetched)
                self.assertEqual(fetched.get("body"), payload, object_key)
        self.assertEqual(harness.remaining_resources(), [])

    def test_live_restore_locks_bucket_writers(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="live restore lock setup"
            )
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {"missing.txt": "restored while live paused"},
                "2027-01-05T10:00:00Z",
            )
            self._install_restore_verification_pause(harness, server)

            self._start_paused_live_restore(harness, server)
            try:
                restored = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "get",
                    bucket=MOUSEION_BUCKET,
                    key="missing.txt",
                )
                self.assertTrue(restored.get("ok"), restored)
                self.assertEqual(restored.get("body"), "restored while live paused")
                blocked = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "put",
                    bucket=MOUSEION_BUCKET,
                    key="blocked-during-live.txt",
                    payload="must not be written",
                )
                self.assertFalse(blocked.get("ok"), blocked)
                self.assertEqual(blocked.get("status"), 403, blocked)
            finally:
                rc, log = self._resume_paused_live_restore(harness, server)
            self.assertEqual(rc, 0, log)
            written = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="after-success.txt",
                payload="written after successful live restore",
            )
            self.assertTrue(written.get("ok"), written)
            listed = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertTrue(listed.get("ok"), listed)
            self.assertEqual(
                sorted(listed.get("keys", [])),
                ["after-success.txt", "missing.txt"],
            )

            put_conflict = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="conflict.txt",
                payload="live content",
            )
            self.assertTrue(put_conflict.get("ok"), put_conflict)
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {
                    "conflict.txt": "snapshot content",
                    "failure-missing.txt": "restored before failure",
                },
                "2027-01-05T11:00:00Z",
            )

            self._start_paused_live_restore(harness, server)
            try:
                kept = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "get",
                    bucket=MOUSEION_BUCKET,
                    key="conflict.txt",
                )
                self.assertTrue(kept.get("ok"), kept)
                self.assertEqual(kept.get("body"), "live content")
                added = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "get",
                    bucket=MOUSEION_BUCKET,
                    key="failure-missing.txt",
                )
                self.assertTrue(added.get("ok"), added)
                self.assertEqual(added.get("body"), "restored before failure")
                blocked = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "put",
                    bucket=MOUSEION_BUCKET,
                    key="blocked-during-failure.txt",
                    payload="must not be written",
                )
                self.assertFalse(blocked.get("ok"), blocked)
                self.assertEqual(blocked.get("status"), 403, blocked)
            finally:
                rc, log = self._resume_paused_live_restore(harness, server)
            self.assertNotEqual(rc, 0, log)
            self.assertIn("conflict.txt", log)
            written = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="after-failure.txt",
                payload="written after failed live restore",
            )
            self.assertTrue(written.get("ok"), written)
            conflict = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "get",
                bucket=MOUSEION_BUCKET,
                key="conflict.txt",
            )
            self.assertTrue(conflict.get("ok"), conflict)
            self.assertEqual(conflict.get("body"), "live content")
            listed = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertTrue(listed.get("ok"), listed)
            self.assertEqual(
                sorted(listed.get("keys", [])),
                [
                    "after-failure.txt",
                    "after-success.txt",
                    "conflict.txt",
                    "failure-missing.txt",
                    "missing.txt",
                ],
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_whole_server_restore(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk, extra_vars, _ = self._start_backup_ready(harness, server)
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="whole restore setup"
            )
            payloads = {
                "book.txt": "whole server book payload",
                "covers/cover.txt": "whole server cover payload",
            }
            for object_key, payload in payloads.items():
                put = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "put",
                    bucket=MOUSEION_BUCKET,
                    key=object_key,
                    payload=payload,
                )
                self.assertTrue(put.get("ok"), put)
            first_backup = self._run_backup(harness, server)
            self.assertEqual(
                first_backup.returncode, 0, first_backup.stdout + first_backup.stderr
            )
            before = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertEqual(len(before), 1, before)
            snapshot_id = str(before[0]["id"])

            harness.exec_in(server, ["systemctl", "stop", "garage.service"])
            unmounted = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "for _ in $(seq 30); do umount /srv/garage && exit 0; sleep 0.5; done; exit 1",
                ],
                check=False,
            )
            self.assertEqual(
                unmounted.returncode, 0, unmounted.stdout + unmounted.stderr
            )
            harness.detach_loop_disk(disk)
            blank_disk = harness.attach_loop_disk(
                size_gib=50, name="garage-data-blank"
            )
            blank_vars = dict(extra_vars)
            blank_vars["object_store_data_device"] = blank_disk.device
            rebuilt = self._run_object_store(harness, server, blank_vars)
            self._assert_server_ok(rebuilt, server, context="blank data disk")
            self._wait_for_garage(harness, server)
            self._wait_for_nginx(harness, server)
            self._stop_backup_timers(harness, server)
            empty = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertTrue(empty.get("ok"), empty)
            self.assertEqual(empty.get("keys"), [], "replacement bucket starts empty")

            restored = self._run_restore(
                harness, server, "live", "--app", "mouseion"
            )
            self.assertEqual(
                restored.returncode, 0, restored.stdout + restored.stderr
            )
            self.assertIn(snapshot_id, restored.stdout)
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )
            for object_key, payload in payloads.items():
                fetched = self._s3_client_operation(
                    harness,
                    client,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    "get",
                    bucket=MOUSEION_BUCKET,
                    key=object_key,
                )
                self.assertTrue(fetched.get("ok"), fetched)
                self.assertEqual(fetched.get("body"), payload, object_key)

            next_backup = self._run_backup(harness, server)
            self.assertEqual(
                next_backup.returncode, 0, next_backup.stdout + next_backup.stderr
            )
            after = self._snapshots(harness, server, MOUSEION_BUCKET)
            self.assertGreaterEqual(len(after), 2, after)
            self.assertIn(snapshot_id, [str(item["id"]) for item in after])
        self.assertEqual(harness.remaining_resources(), [])

    def test_restore_cleans_up(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="restore cleanup setup"
            )
            self._wait_for_nginx(harness, server)
            client = self._start_s3_client(harness)
            put_live = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="live-only.txt",
                payload="live only content",
            )
            self.assertTrue(put_live.get("ok"), put_live)
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {
                    "missing.txt": "added from snapshot",
                    "base.txt": "base content",
                },
                "2027-01-05T10:00:00Z",
            )
            success = self._run_restore(
                harness, server, "live", "--app", "mouseion"
            )
            self.assertEqual(success.returncode, 0, success.stdout + success.stderr)
            self.assertNotIn(
                "alexandria-object-restore-live-mouseion",
                self._key_names(harness, server),
            )
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )

            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                {
                    "missing.txt": "added from snapshot",
                    "base.txt": "base content",
                    "conflict.txt": "snapshot content",
                },
                "2027-01-05T11:00:00Z",
            )
            put_conflict = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "put",
                bucket=MOUSEION_BUCKET,
                key="conflict.txt",
                payload="live content",
            )
            self.assertTrue(put_conflict.get("ok"), put_conflict)
            failed = self._run_restore(
                harness, server, "live", "--app", "mouseion"
            )
            self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
            self.assertIn("conflict.txt", failed.stdout + failed.stderr)
            self.assertNotIn(
                "alexandria-object-restore-live-mouseion",
                self._key_names(harness, server),
            )
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )
            conflict = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "get",
                bucket=MOUSEION_BUCKET,
                key="conflict.txt",
            )
            self.assertTrue(conflict.get("ok"), conflict)
            self.assertEqual(conflict.get("body"), "live content")

            scratch = self._run_restore(
                harness,
                server,
                "scratch",
                "--app",
                "mouseion",
                "--at",
                "2027-01-05T10:30:00Z",
            )
            self.assertEqual(scratch.returncode, 0, scratch.stdout + scratch.stderr)
            key_path = "/root/.alexandria-object-restore-mouseion.key"
            self.assertTrue(self._restore_path_state(harness, server, key_path))
            self.assertIn(MOUSEION_BUCKET + "-restore", self._bucket_aliases(harness, server))

            live_before = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertTrue(live_before.get("ok"), live_before)
            live_keys_before = sorted(live_before.get("keys", []))
            removed = self._run_restore(
                harness, server, "remove-scratch", "--app", "mouseion"
            )
            self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
            self.assertFalse(self._restore_path_state(harness, server, key_path))
            self.assertNotIn(
                MOUSEION_BUCKET + "-restore", self._bucket_aliases(harness, server)
            )
            self.assertFalse(
                any(
                    name.startswith("alexandria-object-restore")
                    for name in self._key_names(harness, server)
                )
            )
            live_after = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "list",
                bucket=MOUSEION_BUCKET,
            )
            self.assertTrue(live_after.get("ok"), live_after)
            self.assertEqual(
                sorted(live_after.get("keys", [])), live_keys_before
            )
            conflict_after = self._s3_client_operation(
                harness,
                client,
                MOUSEION_ACCESS_KEY_ID,
                MOUSEION_SECRET_KEY,
                "get",
                bucket=MOUSEION_BUCKET,
                key="conflict.txt",
            )
            self.assertTrue(conflict_after.get("ok"), conflict_after)
            self.assertEqual(conflict_after.get("body"), "live content")
            removed_again = self._run_restore(
                harness, server, "remove-scratch", "--app", "mouseion"
            )
            self.assertEqual(
                removed_again.returncode, 0, removed_again.stdout + removed_again.stderr
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_backup_waits_for_restore(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            self._start_backup_ready(harness, server)
            self._stop_backup_timers(harness, server)
            self._clear_snapshots(
                harness, server, (MOUSEION_BUCKET,), context="backup wait setup"
            )
            files = {
                f"items/item-{index:03d}.txt": f"payload {index}"
                for index in range(300)
            }
            self._make_snapshot(
                harness,
                server,
                MOUSEION_BUCKET,
                files,
                "2027-01-05T10:00:00Z",
            )
            harness.exec_detached(
                server,
                [
                    "sh",
                    "-c",
                    "rm -f /root/restore-rc /root/restore.log; "
                    "/usr/local/sbin/alexandria-object-restore scratch "
                    "--app mouseion > /root/restore.log 2>&1; "
                    "echo $? > /root/restore-rc",
                ],
            )
            lock_probe = (
                "import fcntl, os\n"
                "fd = os.open('/run/lock/alexandria-object-backup.lock', "
                "os.O_RDWR | os.O_CREAT, 0o600)\n"
                "try:\n"
                "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                "    print('free')\n"
                "except OSError:\n"
                "    print('held')\n"
                "finally:\n"
                "    os.close(fd)\n"
            )
            deadline = time.monotonic() + 60
            held = False
            while time.monotonic() < deadline:
                probe = harness.exec_in(
                    server,
                    ["python3", "-c", lock_probe],
                    check=False,
                )
                if probe.stdout.strip() == "held":
                    held = True
                    break
                finished = harness.exec_in(
                    server,
                    ["sh", "-c", "test -f /root/restore-rc"],
                    check=False,
                )
                if finished.returncode == 0:
                    log = harness.exec_in(
                        server, ["cat", "/root/restore.log"], check=False
                    )
                    self.fail("restore finished before backup could run: " + log.stdout)
                time.sleep(0.02)
            self.assertTrue(held, "restore never held the backup lock")
            stopped = harness.exec_in(
                server,
                [
                    "pkill",
                    "-STOP",
                    "-f",
                    "^/usr/bin/python3 /usr/local/sbin/alexandria-object-restore",
                ],
                check=False,
            )
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
            try:
                snapshots_before = self._snapshots(
                    harness, server, MOUSEION_BUCKET
                )
                backup = self._run_backup(harness, server)
                self.assertEqual(
                    backup.returncode, 0, backup.stdout + backup.stderr
                )
                self.assertIn("lock is held", backup.stderr)
                self.assertEqual(
                    self._snapshots(harness, server, MOUSEION_BUCKET),
                    snapshots_before,
                )
            finally:
                harness.exec_in(
                    server,
                    [
                        "pkill",
                        "-CONT",
                        "-f",
                        "^/usr/bin/python3 /usr/local/sbin/alexandria-object-restore",
                    ],
                    check=False,
                )
            waited = harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "for _ in $(seq 300); do "
                    "[ -f /root/restore-rc ] && exit 0; sleep 0.1; done; exit 1",
                ],
                check=False,
                timeout=60,
            )
            self.assertEqual(waited.returncode, 0, waited.stderr)
            restore_rc = harness.exec_in(
                server, ["cat", "/root/restore-rc"], check=False
            )
            restore_log = harness.exec_in(
                server, ["cat", "/root/restore.log"], check=False
            )
            self.assertEqual(
                restore_rc.stdout.strip(),
                "0",
                restore_log.stdout + restore_log.stderr,
            )
            self.assertFalse(
                self._restore_path_state(harness, server, "/srv/garage/restore")
            )
        self.assertEqual(harness.remaining_resources(), [])


    def _run_healthcheck(
        self, harness: DockerHarness, server: str, *, timeout: float = 65
    ) -> tuple[subprocess.CompletedProcess[str], float]:
        started = time.monotonic()
        result = harness.exec_in(
            server,
            ["/usr/local/sbin/alexandria-object-store-healthcheck"],
            check=False,
            timeout=timeout,
        )
        elapsed = time.monotonic() - started
        return result, elapsed

    def _expect_healthcheck_ping(
        self,
        stub: HttpStub,
        *,
        fail: bool,
        context: str,
        base_path: str = HEALTHCHECK_PATH,
    ) -> None:
        requests = stub.take()
        self.assertEqual(
            len(requests), 1, f"{context}: expected one ping, got {requests!r}"
        )
        request = requests[0]
        expected_path = base_path.rstrip("/") + ("/fail" if fail else "")
        self.assertEqual(request.method, "GET", context)
        self.assertEqual(request.path, expected_path, context)
        self.assertNotIn("?", request.path, context)
        self.assertEqual(request.body, b"", f"{context}: ping body must be empty")
        allowed_headers = {"host", "accept-encoding", "user-agent", "connection"}
        self.assertTrue(
            {name.lower() for name in request.headers} <= allowed_headers,
            f"{context}: unexpected headers {request.headers!r}",
        )
        for name, value in request.headers.items():
            lowered = value.lower()
            for forbidden in (
                S3_CERT_NAME,
                "/srv/",
                "garage",
                "restic",
                "error",
                HEALTHCHECK_PATH_ID,
            ):
                self._assert_secret_not_in_output(
                    forbidden,
                    lowered,
                    f"{context}: ping header {name} must carry no detail",
                )

    def _assert_health_metrics(
        self,
        harness: DockerHarness,
        server: str,
        *,
        context: str,
        before: int,
        after: int,
        previous_timestamp: int | None = None,
        expected_failures: tuple[str, ...] = (),
        expected_bucket_metrics: dict[str, tuple[int, int]] | None = None,
    ) -> int:
        unknown = set(expected_failures) - set(HEALTH_CHECK_NAMES)
        self.assertEqual(
            unknown,
            set(),
            f"{context}: unknown health check names {sorted(unknown)}",
        )
        result = harness.exec_in(
            server, ["cat", HEALTH_METRICS_FILE], check=False
        )
        self.assertEqual(
            result.returncode,
            0,
            f"{context}: health metrics file must exist: {result.stderr}",
        )
        raw = result.stdout
        self.assertTrue(
            raw.endswith("\n"),
            f"{context}: health metrics file must end with a newline: {raw!r}",
        )
        lines = raw.splitlines()
        self.assertGreaterEqual(
            len(lines),
            len(HEALTH_CHECK_NAMES) + 1,
            f"{context}: missing health metrics lines: {raw!r}",
        )
        values: dict[str, int] = {}
        for index, name in enumerate(HEALTH_CHECK_NAMES):
            prefix = f'alexandria_health_check_ok{{check="{name}"}} '
            line = lines[index]
            self.assertTrue(
                line.startswith(prefix),
                f"{context}: expected {name} metric at line {index + 1}, got {line!r}",
            )
            raw_value = line[len(prefix) :]
            self.assertIn(
                raw_value,
                ("0", "1"),
                f"{context}: {name} metric value must be 0 or 1, got {raw_value!r}",
            )
            values[name] = int(raw_value)
        timestamp_prefix = "alexandria_health_check_timestamp_seconds "
        timestamp_line = lines[len(HEALTH_CHECK_NAMES)]
        self.assertTrue(
            timestamp_line.startswith(timestamp_prefix),
            f"{context}: expected timestamp metric line, got {timestamp_line!r}",
        )
        timestamp_text = timestamp_line[len(timestamp_prefix) :]
        self.assertTrue(
            timestamp_text.isdigit(),
            f"{context}: timestamp must be integer epoch seconds: {timestamp_text!r}",
        )
        timestamp = int(timestamp_text)
        self.assertGreaterEqual(timestamp, before, context)
        self.assertLessEqual(timestamp, after, context)
        if previous_timestamp is not None:
            self.assertGreaterEqual(timestamp, previous_timestamp, context)
        expected = {
            name: 0 if name in expected_failures else 1
            for name in HEALTH_CHECK_NAMES
        }
        self.assertEqual(
            values,
            expected,
            f"{context}: health check metric values",
        )
        tail = lines[len(HEALTH_CHECK_NAMES) + 1 :]
        if expected_bucket_metrics is not None:
            expected_lines: list[str] = []
            for bucket, (size, quota) in expected_bucket_metrics.items():
                label = (
                    str(bucket)
                    .replace("\\", "\\\\")
                    .replace('"', '\\"')
                    .replace("\n", "\\n")
                )
                expected_lines.append(
                    f'alexandria_bucket_bytes{{bucket="{label}"}} {size}'
                )
                expected_lines.append(
                    f'alexandria_bucket_quota_bytes{{bucket="{label}"}} {quota}'
                )
            self.assertEqual(
                tail,
                expected_lines,
                f"{context}: bucket metric lines",
            )
        else:
            self.assertEqual(
                len(tail) % 2,
                0,
                f"{context}: bucket metric lines must be pairs: {tail!r}",
            )
            for index in range(0, len(tail), 2):
                size_line, quota_line = tail[index], tail[index + 1]
                self.assertTrue(
                    size_line.startswith('alexandria_bucket_bytes{bucket="'),
                    f"{context}: unexpected health metrics line {size_line!r}",
                )
                self.assertTrue(
                    quota_line.startswith(
                        'alexandria_bucket_quota_bytes{bucket="'
                    ),
                    f"{context}: unexpected health metrics line {quota_line!r}",
                )
                for line in (size_line, quota_line):
                    _, separator, value = line.partition('"} ')
                    self.assertTrue(
                        separator and value.isdigit(),
                        f"{context}: bucket metric value must be an integer: {line!r}",
                    )
        return timestamp

    def _write_check_success(
        self, harness: DockerHarness, server: str, when: datetime
    ) -> None:
        stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
        harness.exec_in(
            server,
            [
                "sh",
                "-c",
                "mkdir -p /var/lib/alexandria && "
                f"cat > {CHECK_SUCCESS_FILE} && "
                f"chmod 0644 {CHECK_SUCCESS_FILE}",
            ],
            input=stamp + "\n",
        )

    def _trust_test_ca_for_object_store(self, harness: DockerHarness, server: str) -> None:
        harness.exec_in(
            server,
            [
                "sh",
                "-c",
                "cat > /usr/local/share/ca-certificates/alexandria-ca.crt && "
                "chmod 0644 /usr/local/share/ca-certificates/alexandria-ca.crt",
            ],
            input=self.ca_cert,
        )

    def _served_object_store_cert_fingerprint(
        self, harness: DockerHarness, server: str
    ) -> str:
        script = (
            "import hashlib, socket, ssl, sys\n"
            "raw = socket.create_connection((sys.argv[1], 443), timeout=5)\n"
            "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)\n"
            "ctx.check_hostname = False\n"
            "ctx.verify_mode = ssl.CERT_NONE\n"
            "with ctx.wrap_socket(raw, server_hostname=sys.argv[2]) as tls:\n"
            "    cert = tls.getpeercert(binary_form=True)\n"
            "print(hashlib.sha256(cert).hexdigest())\n"
        )
        result = harness.exec_in(
            server,
            ["python3", "-c", script, harness.server_address, S3_CERT_NAME],
            timeout=30,
        )
        return result.stdout.strip()

    def _garage_key_id(self, harness: DockerHarness, server: str, name: str) -> str:
        listed = self._garage_json_api(harness, server, "ListKeysInfo", {})
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        matches = [
            key
            for key in json.loads(listed.stdout)
            if key.get("name") == name
        ]
        self.assertEqual(len(matches), 1, matches)
        return str(matches[0]["accessKeyId"])

    def _garage_bucket_id(self, harness: DockerHarness, server: str, bucket: str) -> str:
        listed = self._garage_json_api(harness, server, "ListBucketsInfo", {})
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        matches = [
            item
            for item in json.loads(listed.stdout)
            if bucket in (item.get("globalAliases") or [])
        ]
        self.assertEqual(len(matches), 1, matches)
        return str(matches[0]["id"])

    def _inject_block_error(self, harness: DockerHarness, server: str) -> None:
        self._write_trusted_ca(harness, server)
        put = self._s3_client_operation(
            harness,
            server,
            MOUSEION_ACCESS_KEY_ID,
            MOUSEION_SECRET_KEY,
            "put",
            bucket=MOUSEION_BUCKET,
            key="block-error.bin",
            payload="block-error-payload-" + "x" * 4096,
        )
        self.assertTrue(put.get("ok"), put)
        time.sleep(3.0)
        cleared = self._garage_cli(
            harness, server, "repair", "--yes", "clear-resync-queue"
        )
        self.assertEqual(cleared.returncode, 0, cleared.stdout + cleared.stderr)
        corrupt = harness.exec_in(
            server,
            [
                "python3",
                "-c",
                (
                    "import os\n"
                    "root = '/srv/garage/data'\n"
                    "candidates = []\n"
                    "for current, dirs, files in os.walk(root):\n"
                    "    for name in files:\n"
                    "        stem = name[:-4] if name.endswith('.zst') else name\n"
                    "        if len(stem) == 64 and all(\n"
                    "            c in '0123456789abcdef' for c in stem\n"
                    "        ):\n"
                    "            candidates.append(os.path.join(current, name))\n"
                    "candidates.sort()\n"
                    "if not candidates:\n"
                    "    listing = []\n"
                    "    for current, dirs, files in os.walk(root):\n"
                    "        for name in files:\n"
                    "            listing.append(os.path.join(current, name))\n"
                    "    raise SystemExit('no data block files found: ' + repr(listing[:80]))\n"
                    "path = candidates[0]\n"
                    "with open(path, 'r+b') as handle:\n"
                    "    first = handle.read(1)\n"
                    "    handle.seek(0)\n"
                    "    handle.write(bytes([first[0] ^ 0xff]))\n"
                    "print(path)\n"
                ),
            ],
            check=False,
            timeout=60,
        )
        self.assertEqual(corrupt.returncode, 0, corrupt.stdout + corrupt.stderr)
        scrub = self._garage_cli(
            harness, server, "repair", "--yes", "scrub", "start"
        )
        self.assertEqual(scrub.returncode, 0, scrub.stdout + scrub.stderr)
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            listed = self._garage_json_api(
                harness, server, "ListBlockErrors", {"node": "*", "body": None}
            )
            if listed.returncode == 0:
                parsed = json.loads(listed.stdout or "{}")
                success = parsed.get("success") or {}
                if any(
                    isinstance(errors, list) and errors
                    for errors in success.values()
                ):
                    return
            time.sleep(0.25)
        self.fail("Garage did not record the corrupted block as a block error")

    def _clear_block_errors(self, harness: DockerHarness, server: str) -> None:
        cleared = self._garage_cli(
            harness, server, "repair", "--yes", "clear-resync-queue"
        )
        self.assertEqual(cleared.returncode, 0, cleared.stdout + cleared.stderr)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            listed = self._garage_json_api(
                harness, server, "ListBlockErrors", {"node": "*", "body": None}
            )
            if listed.returncode == 0:
                parsed = json.loads(listed.stdout or "{}")
                success = parsed.get("success") or {}
                if not any(
                    isinstance(errors, list) and errors
                    for errors in success.values()
                ):
                    return
            time.sleep(0.25)
        self.fail("Garage still reported block errors after clearing the resync queue")

    def test_healthcheck_signals(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            admitted = harness.start_client(
                "admitted", address=harness.client_address
            )
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="healthcheck baseline")
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                base_path = HEALTHCHECK_PATH
                healthcheck_url = f"{stub.base_url}{base_path}"
                extra_vars = self._object_store_vars(
                    harness,
                    disk.device,
                    vault_object_store_healthchecks_url=healthcheck_url,
                    object_store_healthcheck_capacity_paths=["/mnt/hc-cap"],
                    metrics_client_address=harness.client_address,
                )
                first = self._run_object_store(harness, server, extra_vars, verbosity=3)
                self._assert_server_ok(first, server, context="healthcheck setup")
                self.assertGreater(first.changed, 0, first.diagnostics())
                first_output = first.stdout + first.stderr
                for secret in (healthcheck_url,):
                    self._assert_secret_not_in_output(
                        secret,
                        first_output,
                        "Healthchecks.io ping URL must not appear in playbook output",
                    )

                url_meta = harness.exec_in(
                    server,
                    [
                        "stat",
                        "-c",
                        "%U:%G %a",
                        "/etc/alexandria/object-healthchecks-url",
                    ],
                ).stdout.strip()
                self.assertEqual(url_meta, "root:root 600")
                hosts_unit = harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "is-enabled",
                        "alexandria-object-store-hosts.service",
                    ],
                    check=False,
                )
                self.assertEqual(
                    hosts_unit.stdout.strip(), "enabled", hosts_unit.stderr
                )
                self._wait_for_nginx(harness, server)
                self._assert_object_store_name_answers(harness, server)

                timer_active = harness.exec_in(
                    server,
                    ["systemctl", "is-active", "alexandria-object-store-healthcheck.timer"],
                    check=False,
                )
                self.assertEqual(
                    timer_active.stdout.strip(), "active", timer_active.stderr
                )
                timer_enabled = harness.exec_in(
                    server,
                    ["systemctl", "is-enabled", "alexandria-object-store-healthcheck.timer"],
                    check=False,
                )
                self.assertEqual(
                    timer_enabled.stdout.strip(), "enabled", timer_enabled.stderr
                )
                timer_show = harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "show",
                        "alexandria-object-store-healthcheck.timer",
                        "-p",
                        "TimersCalendar",
                        "-p",
                        "AccuracyUSec",
                        "-p",
                        "Persistent",
                    ],
                    check=False,
                ).stdout
                self.assertIn("OnCalendar=*-*-* *:00/5:00", timer_show)
                self.assertIn("AccuracyUSec=1s", timer_show)
                self.assertIn("Persistent=no", timer_show)
                service_show = harness.exec_in(
                    server,
                    [
                        "systemctl",
                        "show",
                        "alexandria-object-store-healthcheck.service",
                        "-p",
                        "User",
                        "-p",
                        "Type",
                        "-p",
                        "TimeoutStartUSec",
                    ],
                    check=False,
                ).stdout
                self.assertIn("User=root", service_show)
                self.assertIn("Type=oneshot", service_show)
                self.assertNotIn("infinity", service_show.lower())

                second = self._run_object_store(harness, server, extra_vars)
                self._assert_zero_changes(
                    second, server, context="second healthcheck playbook run"
                )
                self._stop_backup_timers(
                    harness,
                    server,
                    extra_timers=("alexandria-object-store-healthcheck.timer",),
                    extra_services=(
                        "alexandria-object-store-healthcheck.service",
                    ),
                )

                self._trust_test_ca_for_object_store(harness, server)
                self._wait_for_garage(harness, server)
                self._wait_for_nginx(harness, server)
                url_path = "/etc/alexandria/object-healthchecks-url"
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"printf 'not-a-url\\n' > {url_path}",
                    ],
                )
                try:
                    stub.clear()
                    bad_url_result, _ = self._run_healthcheck(harness, server)
                    self.assertEqual(bad_url_result.returncode, 2)
                    self.assertEqual(stub.take(), [])
                    self.assertIn("invalid", bad_url_result.stderr.lower())
                finally:
                    harness.exec_in(
                        server,
                        ["sh", "-c", f"cat > {url_path}"],
                        input=healthcheck_url + "\n",
                    )

                backup_key_secret = self._backup_key_secret(harness, server)
                now = datetime.now(timezone.utc)
                last_timestamp: int | None = None

                def expect_run(
                    context: str,
                    should_pass: bool,
                    *,
                    expected_failures: tuple[str, ...] = (),
                    timeout: float = 65,
                ):
                    nonlocal last_timestamp
                    self.assertEqual(
                        should_pass,
                        not expected_failures,
                        f"{context}: pass/fail must match expected failures",
                    )
                    before = int(time.time())
                    stub.clear()
                    result, _ = self._run_healthcheck(
                        harness, server, timeout=timeout
                    )
                    after = int(time.time())
                    self.assertEqual(result.stdout, "", f"{context}: must print no stdout")
                    for secret in (
                        healthcheck_url,
                        RESTIC_PASSWORD,
                        MOUSEION_SECRET_KEY,
                        backup_key_secret,
                    ):
                        self._assert_secret_not_in_output(
                            secret, result.stdout + result.stderr, context
                        )
                    if should_pass:
                        self.assertEqual(
                            result.returncode,
                            0,
                            f"{context}: check must pass\n{result.stderr}",
                        )
                        self.assertEqual(
                            result.stderr, "", f"{context}: passing check must write no detail"
                        )
                    else:
                        self.assertEqual(
                            result.returncode,
                            1,
                            f"{context}: check must fail with exit 1\n{result.stderr}",
                        )
                        self.assertTrue(
                            result.stderr.strip(),
                            f"{context}: failure detail must reach stderr/journal",
                        )
                    last_timestamp = self._assert_health_metrics(
                        harness,
                        server,
                        context=context,
                        before=before,
                        after=after,
                        previous_timestamp=last_timestamp,
                        expected_failures=expected_failures,
                    )
                    self._expect_healthcheck_ping(
                        stub, fail=not should_pass, context=context, base_path=base_path
                    )
                    expected = {
                        name: 0 if name in expected_failures else 1
                        for name in HEALTH_CHECK_NAMES
                    }
                    if expected_failures:
                        scrape_needle = (
                            'alexandria_health_check_ok{check="'
                            + expected_failures[0]
                            + '"} 0'
                        )
                    else:
                        scrape_needle = (
                            'alexandria_health_check_ok{check="'
                            + HEALTH_CHECK_NAMES[0]
                            + '"} 1'
                        )
                    scraped = self._scrape_metrics(
                        harness,
                        admitted,
                        harness.server_address,
                        9100,
                        scrape_needle,
                        timeout=30,
                    )
                    scraped_checks = {}
                    for line in scraped.splitlines():
                        match = re.fullmatch(
                            r'alexandria_health_check_ok\{check="([a-z0-9_]+)"\} ([01])',
                            line,
                        )
                        if match:
                            scraped_checks[match.group(1)] = int(match.group(2))
                    self.assertEqual(
                        scraped_checks,
                        expected,
                        f"{context}: scraped health check metrics",
                    )
                    return result

                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "mkdir -p /root/hc-source && echo healthcheck > /root/hc-source/marker",
                    ],
                )

                for attempt in range(1, 3):
                    context = (
                        f"backup snapshot older than 30 minutes (attempt {attempt})"
                    )
                    stale_now = datetime.now(timezone.utc)
                    self._clear_snapshots(
                        harness,
                        server,
                        (MOUSEION_BUCKET,),
                        context=context,
                    )
                    self._create_snapshot(
                        harness,
                        server,
                        MOUSEION_BUCKET,
                        stale_now - timedelta(minutes=45),
                        source_path="/root/hc-source",
                    )
                    self.assertEqual(
                        len(self._snapshots(harness, server, MOUSEION_BUCKET)),
                        1,
                        f"{context}: expected only the stale snapshot",
                    )
                    self._write_check_success(harness, server, stale_now)
                    result = expect_run(context, False, expected_failures=("backup",))
                    self.assertIn("backup", result.stderr.lower())

                self._create_snapshot(
                    harness,
                    server,
                    MOUSEION_BUCKET,
                    datetime.now(timezone.utc),
                    source_path="/root/hc-source",
                )
                expect_run("baseline all signals", True)

                metrics_mode = harness.exec_in(
                    server, ["stat", "-c", "%a", HEALTH_METRICS_FILE]
                ).stdout.strip()
                self.assertEqual(metrics_mode, "644")
                metrics_entries = harness.exec_in(
                    server, ["ls", "-A", "/var/lib/alexandria/metrics"]
                ).stdout.split()
                self.assertEqual(
                    metrics_entries,
                    ["health.prom"],
                    "no temporary health metrics file may remain",
                )
                node_metrics = self._scrape_metrics(
                    harness,
                    admitted,
                    harness.server_address,
                    9100,
                    "node_textfile_scrape_error 0",
                )
                node_metric_lines = node_metrics.splitlines()
                self.assertIn("node_textfile_scrape_error 0", node_metric_lines)
                self.assertIn(
                    'alexandria_health_check_ok{check="mounts"} 1',
                    node_metric_lines,
                )
                self.assertIn(
                    'alexandria_health_check_ok{check="backup_check"} 1',
                    node_metric_lines,
                )
                self.assertTrue(
                    any(
                        line.startswith("alexandria_health_check_timestamp_seconds ")
                        for line in node_metric_lines
                    ),
                    "Node Exporter must serve the health check timestamp",
                )

                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "mv /var/lib/alexandria/metrics /var/lib/alexandria/metrics.backup && "
                        "touch /var/lib/alexandria/metrics",
                    ],
                )
                try:
                    stub.clear()
                    blocked_result, _ = self._run_healthcheck(harness, server)
                    self.assertEqual(
                        blocked_result.returncode,
                        0,
                        "health check must pass when metrics directory is a file\n"
                        + blocked_result.stderr,
                    )
                    self.assertEqual(blocked_result.stdout, "")
                    self.assertEqual(blocked_result.stderr, "")
                    self._expect_healthcheck_ping(
                        stub,
                        fail=False,
                        context="health metrics directory replaced by a file",
                    )
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            "rm -f /var/lib/alexandria/metrics && "
                            "mv /var/lib/alexandria/metrics.backup "
                            "/var/lib/alexandria/metrics",
                        ],
                    )

                harness.exec_in(server, ["rm", "-f", CHECK_SUCCESS_FILE])
                result = expect_run(
                    "backup check success file missing",
                    False,
                    expected_failures=("backup_check",),
                )
                self.assertIn("backup check", result.stderr.lower())

                self._write_check_success(
                    harness, server, now - timedelta(days=9)
                )
                result = expect_run(
                    "backup check success older than 8 days",
                    False,
                    expected_failures=("backup_check",),
                )
                self.assertIn("backup check", result.stderr.lower())

                self._write_check_success(harness, server, now)
                expect_run("backup check restored", True)

                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "dd if=/dev/zero of=/mnt/hc-cap/fill bs=1M count=8 status=none",
                    ],
                )
                try:
                    result = expect_run(
                        "capacity at least 70 percent full",
                        False,
                        expected_failures=("capacity",),
                    )
                    self.assertIn("capacity", result.stderr.lower())
                finally:
                    harness.exec_in(server, ["rm", "-f", "/mnt/hc-cap/fill"])
                expect_run("capacity below 70 percent", True)

                harness.exec_in(server, ["umount", "/srv/garage-backup"])
                self._mount_wrong_backup_share(harness, server, "/srv/garage-backup")
                try:
                    result = expect_run(
                        "backup share mounted from unexpected source",
                        False,
                        expected_failures=("mounts",),
                    )
                    self.assertIn("mounts", result.stderr.lower())
                finally:
                    harness.exec_in(server, ["umount", "/srv/garage-backup"])
                    harness.exec_in(server, ["mount", "/srv/garage-backup"])
                expect_run("backup share mounted from expected source", True)

                harness.exec_in(server, ["umount", "/srv/garage-backup"])
                try:
                    result = expect_run(
                        "backup share not mounted",
                        False,
                        expected_failures=("mounts", "backup"),
                    )
                    self.assertIn("mounts", result.stderr.lower())
                finally:
                    harness.exec_in(server, ["mount", "/srv/garage-backup"])
                expect_run("backup share remounted", True)

                harness.exec_in(server, ["umount", "-l", "/srv/garage"])
                try:
                    result = expect_run(
                        "object store data disk not mounted",
                        False,
                        expected_failures=("mounts", "garage", "s3"),
                    )
                    self.assertIn("mounts", result.stderr.lower())
                finally:
                    harness.exec_in(server, ["mount", "/srv/garage"])
                expect_run("object store data disk remounted", True)

                harness.exec_in(server, ["systemctl", "stop", "garage.service"])
                try:
                    result = expect_run(
                        "Garage unhealthy",
                        False,
                        expected_failures=("garage", "s3"),
                    )
                    self.assertIn("garage", result.stderr.lower())
                finally:
                    harness.exec_in(server, ["systemctl", "start", "garage.service"])
                    self._wait_for_garage(harness, server)
                expect_run("Garage healthy again", True)

                self._inject_block_error(harness, server)
                try:
                    result = expect_run(
                        "Garage block error present",
                        False,
                        expected_failures=("garage",),
                    )
                    self.assertIn("listblockerrors", result.stderr.lower())
                finally:
                    self._clear_block_errors(harness, server)
                expect_run("Garage block errors cleared", True)

                backup_key_id = self._garage_key_id(
                    harness, server, "alexandria-backup"
                )
                bucket_id = self._garage_bucket_id(
                    harness, server, MOUSEION_BUCKET
                )
                denied = self._garage_json_api(
                    harness,
                    server,
                    "DenyBucketKey",
                    {
                        "bucketId": bucket_id,
                        "accessKeyId": backup_key_id,
                        "permissions": {"read": True},
                    },
                )
                self.assertEqual(denied.returncode, 0, denied.stdout + denied.stderr)
                try:
                    result = expect_run(
                        "S3 bucket listing fails",
                        False,
                        expected_failures=("s3",),
                    )
                    self.assertIn("s3", result.stderr.lower())
                finally:
                    allowed = self._garage_json_api(
                        harness,
                        server,
                        "AllowBucketKey",
                        {
                            "bucketId": bucket_id,
                            "accessKeyId": backup_key_id,
                            "permissions": {
                                "owner": False,
                                "read": True,
                                "write": False,
                            },
                        },
                    )
                    self.assertEqual(
                        allowed.returncode, 0, allowed.stdout + allowed.stderr
                    )
                expect_run("S3 bucket listing restored", True)

                short_cert, short_key = self._issue_short_lived_cert(
                    "192.168.0.16", days=5, name=S3_CERT_NAME
                )
                expected_short_fp = hashlib.sha256(
                    ssl.PEM_cert_to_DER_cert(short_cert)
                ).hexdigest()
                original_fp = self._served_object_store_cert_fingerprint(
                    harness, server
                )
                self.assertNotEqual(expected_short_fp, original_fp)
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"cat > {OBJECT_STORE_CERT_PATH} && chmod 0644 {OBJECT_STORE_CERT_PATH}",
                    ],
                    input=short_cert,
                )
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        f"cat > {OBJECT_STORE_KEY_PATH} && chmod 0600 {OBJECT_STORE_KEY_PATH}",
                    ],
                    input=short_key,
                )
                harness.exec_in(server, ["systemctl", "reload", "nginx.service"])
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    if (
                        self._served_object_store_cert_fingerprint(harness, server)
                        == expected_short_fp
                    ):
                        break
                    time.sleep(0.25)
                else:
                    self.fail("nginx did not reload the short-lived certificate")
                try:
                    result = expect_run(
                        "TLS certificate expires within 30 days",
                        False,
                        expected_failures=("tls",),
                    )
                    self.assertIn("tls", result.stderr.lower())
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            f"cat > {OBJECT_STORE_CERT_PATH} && chmod 0644 {OBJECT_STORE_CERT_PATH}",
                        ],
                        input=self.server_cert,
                    )
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            f"cat > {OBJECT_STORE_KEY_PATH} && chmod 0600 {OBJECT_STORE_KEY_PATH}",
                        ],
                        input=self.server_key,
                    )
                    harness.exec_in(server, ["systemctl", "reload", "nginx.service"])
                    deadline = time.monotonic() + 15.0
                    while time.monotonic() < deadline:
                        if (
                            self._served_object_store_cert_fingerprint(harness, server)
                            == original_fp
                        ):
                            break
                        time.sleep(0.25)
                    else:
                        self.fail("nginx did not restore the original certificate")
                expect_run("TLS certificate restored", True)
        self.assertEqual(harness.remaining_resources(), [])

    def test_healthcheck_accepts_empty_bucket(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="empty bucket baseline")
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                healthcheck_url = stub.base_url + HEALTHCHECK_PATH
                extra_vars = self._object_store_vars(
                    harness,
                    disk.device,
                    vault_object_store_healthchecks_url=healthcheck_url,
                    object_store_healthcheck_capacity_paths=["/mnt/hc-cap"],
                )
                first = self._run_object_store(harness, server, extra_vars)
                self._assert_server_ok(first, server, context="empty bucket setup")
                self._stop_backup_timers(
                    harness,
                    server,
                    extra_timers=("alexandria-object-store-healthcheck.timer",),
                    extra_services=(
                        "alexandria-object-store-healthcheck.service",
                    ),
                )
                self._trust_test_ca_for_object_store(harness, server)
                self._wait_for_garage(harness, server)
                self._wait_for_nginx(harness, server)

                backup = self._run_backup(harness, server)
                self.assertEqual(backup.returncode, 0, backup.stdout + backup.stderr)
                snapshots = self._snapshots(harness, server, MOUSEION_BUCKET)
                self.assertTrue(snapshots, "empty bucket must have a snapshot")
                self._write_check_success(
                    harness, server, datetime.now(timezone.utc)
                )
                stub.clear()
                result, _ = self._run_healthcheck(harness, server)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stderr, "")
                self._expect_healthcheck_ping(
                    stub, fail=False, context="empty bucket with recent snapshot"
                )
        self.assertEqual(harness.remaining_resources(), [])

    def test_healthcheck_reports_bucket_size_and_limit(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="bucket metrics baseline")
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                healthcheck_url = stub.base_url + HEALTHCHECK_PATH
                extra_vars = self._object_store_vars(
                    harness,
                    disk.device,
                    apps=[self._mouseion_app(harness), self._other_app(harness)],
                    vault_object_store_healthchecks_url=healthcheck_url,
                    object_store_healthcheck_capacity_paths=["/mnt/hc-cap"],
                )
                first = self._run_object_store(harness, server, extra_vars)
                self._assert_server_ok(first, server, context="bucket metrics setup")
                self._stop_backup_timers(
                    harness,
                    server,
                    extra_timers=("alexandria-object-store-healthcheck.timer",),
                    extra_services=(
                        "alexandria-object-store-healthcheck.service",
                    ),
                )
                self._trust_test_ca_for_object_store(harness, server)
                self._wait_for_garage(harness, server)
                self._wait_for_nginx(harness, server)

                payload = "bucket-metrics-payload-" + "x" * 200
                bucket_bytes = len(payload.encode("utf-8"))
                self._s3_object(
                    harness,
                    server,
                    MOUSEION_BUCKET,
                    MOUSEION_ACCESS_KEY_ID,
                    MOUSEION_SECRET_KEY,
                    put=True,
                    object_key="bucket-metrics.txt",
                    payload=payload,
                )
                info = self._garage_json_api(
                    harness, server, "GetBucketInfo", {"globalAlias": MOUSEION_BUCKET}
                )
                self.assertEqual(info.returncode, 0, info.stdout + info.stderr)
                self.assertEqual(
                    json.loads(info.stdout).get("bytes"),
                    bucket_bytes,
                    "Garage bucket bytes must be the stored object size",
                )

                now = datetime.now(timezone.utc)
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "mkdir -p /root/hc-source && echo healthcheck > /root/hc-source/marker",
                    ],
                )
                for bucket in (MOUSEION_BUCKET, OTHER_BUCKET):
                    self._create_snapshot(
                        harness,
                        server,
                        bucket,
                        now,
                        source_path="/root/hc-source",
                    )
                self._write_check_success(harness, server, now)

                stub.clear()
                before = int(time.time())
                healthy, _ = self._run_healthcheck(harness, server)
                after = int(time.time())
                self.assertEqual(
                    healthy.returncode, 0, healthy.stdout + healthy.stderr
                )
                self.assertEqual(healthy.stdout, "")
                self.assertEqual(healthy.stderr, "")
                healthy_timestamp = self._assert_health_metrics(
                    harness,
                    server,
                    context="bucket metrics healthy",
                    before=before,
                    after=after,
                    expected_bucket_metrics={
                        MOUSEION_BUCKET: (bucket_bytes, 15 * 1024**3),
                        OTHER_BUCKET: (0, 2 * 1024**3),
                    },
                )
                self._expect_healthcheck_ping(
                    stub, fail=False, context="bucket metrics healthy"
                )

                garage_binary = "/usr/local/bin/garage"
                real_garage = garage_binary + ".bucket-metrics-real"
                wrapper = (
                    "#!/bin/sh\n"
                    'for arg in "$@"; do\n'
                    '  if [ "$arg" = "GetBucketInfo" ]; then\n'
                    "    input=$(cat)\n"
                    '    case "$input" in\n'
                    f"      *'\"globalAlias\": \"{OTHER_BUCKET}\"'*)\n"
                    "        sleep 2\n"
                    "        date +%s > /root/bucket-metrics-slow-marker\n"
                    "        exit 1\n"
                    "        ;;\n"
                    "    esac\n"
                    f"    printf '%s' \"$input\" | {real_garage} \"$@\"\n"
                    "    exit $?\n"
                    "  fi\n"
                    "done\n"
                    f"exec {real_garage} \"$@\"\n"
                )
                harness.exec_in(server, ["mv", garage_binary, real_garage])
                try:
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            f"cat > {garage_binary} && chmod 0755 {garage_binary}",
                        ],
                        input=wrapper,
                    )
                    stub.clear()
                    before = int(time.time())
                    failed_lookup, _ = self._run_healthcheck(harness, server)
                    after = int(time.time())
                    self.assertEqual(
                        failed_lookup.returncode,
                        healthy.returncode,
                        failed_lookup.stdout + failed_lookup.stderr,
                    )
                    self.assertEqual(failed_lookup.stdout, "")
                    self.assertEqual(failed_lookup.stderr, "")
                    failed_timestamp = self._assert_health_metrics(
                        harness,
                        server,
                        context="bucket metrics one bucket lookup fails",
                        before=before,
                        after=after,
                        previous_timestamp=healthy_timestamp,
                        expected_bucket_metrics={
                            MOUSEION_BUCKET: (bucket_bytes, 15 * 1024**3),
                        },
                    )
                    marker = harness.exec_in(
                        server, ["cat", "/root/bucket-metrics-slow-marker"]
                    ).stdout.strip()
                    self.assertTrue(
                        marker.isdigit(),
                        f"slow bucket lookup marker was not written: {marker!r}",
                    )
                    self.assertGreaterEqual(
                        failed_timestamp,
                        int(marker),
                        "health timestamp must be written after bucket lookups",
                    )
                    self._expect_healthcheck_ping(
                        stub,
                        fail=False,
                        context="bucket metrics one bucket lookup fails",
                    )
                finally:
                    harness.exec_in(
                        server,
                        [
                            "sh",
                            "-c",
                            f"rm -f {garage_binary} && "
                            f"mv {real_garage} {garage_binary}",
                        ],
                    )
        self.assertEqual(harness.remaining_resources(), [])

    def test_healthcheck_zero_app_buckets_still_probes_s3(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="zero apps baseline")
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                healthcheck_url = stub.base_url + HEALTHCHECK_PATH
                extra_vars = self._object_store_vars(
                    harness,
                    disk.device,
                    apps=[],
                    vault_object_store_healthchecks_url=healthcheck_url,
                    object_store_healthcheck_capacity_paths=["/mnt/hc-cap"],
                )
                first = self._run_object_store(harness, server, extra_vars)
                self._assert_server_ok(first, server, context="zero apps setup")
                self._stop_backup_timers(
                    harness,
                    server,
                    extra_timers=("alexandria-object-store-healthcheck.timer",),
                    extra_services=(
                        "alexandria-object-store-healthcheck.service",
                    ),
                )
                self._trust_test_ca_for_object_store(harness, server)
                self._wait_for_garage(harness, server)
                self._wait_for_nginx(harness, server)
                self._write_check_success(
                    harness, server, datetime.now(timezone.utc)
                )
                stub.clear()
                before = int(time.time())
                passed, _ = self._run_healthcheck(harness, server)
                after = int(time.time())
                self.assertEqual(
                    passed.returncode, 0, passed.stdout + passed.stderr
                )
                self.assertEqual(passed.stdout, "")
                self.assertEqual(passed.stderr, "")
                passed_timestamp = self._assert_health_metrics(
                    harness,
                    server,
                    context="zero app buckets baseline",
                    before=before,
                    after=after,
                    expected_bucket_metrics={},
                )
                self._expect_healthcheck_ping(
                    stub, fail=False, context="zero app buckets baseline"
                )
                try:
                    harness.exec_in(
                        server, ["systemctl", "stop", "nginx.service"]
                    )
                    stub.clear()
                    failed, _ = self._run_healthcheck(harness, server)
                    self.assertEqual(
                        failed.returncode, 1, failed.stdout + failed.stderr
                    )
                    self.assertEqual(failed.stdout, "")
                    output = failed.stderr.lower()
                    self.assertIn("s3", output)
                    self.assertIn("signed request failed", output)
                    self._expect_healthcheck_ping(
                        stub, fail=True, context="zero app signed S3 probe fails"
                    )
                finally:
                    harness.exec_in(
                        server, ["systemctl", "start", "nginx.service"]
                    )
                    self._wait_for_nginx(harness, server)
                stub.clear()
                before = int(time.time())
                restored, _ = self._run_healthcheck(harness, server)
                after = int(time.time())
                self.assertEqual(
                    restored.returncode, 0, restored.stdout + restored.stderr
                )
                self.assertEqual(restored.stderr, "")
                self._assert_health_metrics(
                    harness,
                    server,
                    context="zero app buckets restored",
                    before=before,
                    after=after,
                    previous_timestamp=passed_timestamp,
                    expected_bucket_metrics={},
                )
                self._expect_healthcheck_ping(
                    stub, fail=False, context="zero app buckets restored"
                )
        self.assertEqual(harness.remaining_resources(), [])

    def test_healthcheck_finishes_when_the_share_is_unreachable(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="NFS healthcheck baseline")
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                healthcheck_url = stub.base_url + HEALTHCHECK_PATH
                extra_vars = self._object_store_vars(
                    harness,
                    disk.device,
                    vault_object_store_healthchecks_url=healthcheck_url,
                    object_store_healthcheck_capacity_paths=[
                        "/mnt/hc-cap",
                        "/srv/garage-backup",
                    ],
                )
                first = self._run_object_store(harness, server, extra_vars)
                self._assert_server_ok(first, server, context="NFS healthcheck setup")
                harness.exec_in(
                    server,
                    ["systemctl", "stop", "alexandria-object-store-healthcheck.timer"],
                    check=False,
                )
                self._trust_test_ca_for_object_store(harness, server)
                self._wait_for_garage(harness, server)
                self._wait_for_nginx(harness, server)
                now = datetime.now(timezone.utc)
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "mkdir -p /root/hc-source && echo healthcheck > /root/hc-source/marker",
                    ],
                )
                self._create_snapshot(
                    harness, server, MOUSEION_BUCKET, now, source_path="/root/hc-source"
                )
                self._write_check_success(harness, server, now)

                mounted = harness.exec_in(
                    server,
                    ["findmnt", "-n", "-o", "TARGET,FSTYPE", "--mountpoint", "/srv/garage-backup"],
                    check=False,
                )
                self.assertEqual(mounted.returncode, 0, mounted.stdout + mounted.stderr)
                self.assertIn("nfs4", mounted.stdout)
                harness.exec_in(server, ["systemctl", "stop", "nfs-server.service"])
                self.assertFalse(
                    harness.tcp_connect(server, "127.0.0.1", 2049, timeout=1.0),
                    "NFS server port 2049 must be closed for the unreachable test",
                )
                before = int(time.time())
                stub.clear()
                result, elapsed = self._run_healthcheck(
                    harness, server, timeout=65
                )
                after = int(time.time())
                self.assertLess(
                    elapsed,
                    60.0,
                    f"health check took {elapsed:.1f}s with NFS unreachable",
                )
                self.assertEqual(
                    result.returncode,
                    1,
                    "health check must fail with NFS unreachable\n" + result.stderr,
                )
                self.assertTrue(result.stderr.strip())
                self.assertIn("mounts", result.stderr.lower())
                for secret in (healthcheck_url, RESTIC_PASSWORD):
                    self._assert_secret_not_in_output(secret, result.stdout + result.stderr)
                self._assert_health_metrics(
                    harness,
                    server,
                    context="NFS share unreachable",
                    before=before,
                    after=after,
                    expected_failures=("mounts", "backup", "capacity"),
                )
                self._expect_healthcheck_ping(
                    stub, fail=True, context="NFS share unreachable"
                )
        self.assertEqual(harness.remaining_resources(), [])

    def test_healthcheck_pings_carry_no_detail(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="ping detail baseline")
            harness.start_nfs_share(server)
            harness.exec_in(
                server,
                [
                    "sh",
                    "-c",
                    "mkdir -p /mnt/hc-cap && "
                    "mount -t tmpfs -o size=10m tmpfs /mnt/hc-cap && "
                    "chmod 0777 /mnt/hc-cap",
                ],
            )
            with HttpStub(harness) as stub:
                base_path = HEALTHCHECK_PATH + "/" + HEALTHCHECK_PATH_ID
                healthcheck_url = stub.base_url + base_path
                extra_vars = self._object_store_vars(
                    harness,
                    disk.device,
                    vault_object_store_healthchecks_url=healthcheck_url,
                    object_store_healthcheck_capacity_paths=["/mnt/hc-cap"],
                )
                first = self._run_object_store(harness, server, extra_vars)
                self._assert_server_ok(first, server, context="ping detail setup")
                harness.exec_in(
                    server,
                    ["systemctl", "stop", "alexandria-object-store-healthcheck.timer"],
                    check=False,
                )
                self._trust_test_ca_for_object_store(harness, server)
                self._wait_for_garage(harness, server)
                self._wait_for_nginx(harness, server)
                now = datetime.now(timezone.utc)
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "mkdir -p /root/hc-source && echo healthcheck > /root/hc-source/marker",
                    ],
                )
                self._create_snapshot(
                    harness, server, MOUSEION_BUCKET, now, source_path="/root/hc-source"
                )
                self._write_check_success(harness, server, now)

                stub.clear()
                healthy, _ = self._run_healthcheck(harness, server)
                self.assertEqual(healthy.returncode, 0, healthy.stderr)
                self.assertEqual(healthy.stdout, "")
                self.assertEqual(healthy.stderr, "")
                self._expect_healthcheck_ping(
                    stub, fail=False, context="healthy ping", base_path=base_path
                )

                harness.exec_in(server, ["rm", "-f", CHECK_SUCCESS_FILE])
                stub.clear()
                failed, _ = self._run_healthcheck(harness, server)
                self.assertEqual(failed.returncode, 1, failed.stderr)
                self.assertEqual(failed.stdout, "")
                self.assertTrue(failed.stderr.strip())
                self._expect_healthcheck_ping(
                    stub, fail=True, context="failure ping", base_path=base_path
                )
        self.assertEqual(harness.remaining_resources(), [])


class ObjectStoreBareImageTests(_ObjectStorePlaybookTestSupport, unittest.TestCase):
    def test_wrong_checksum_is_refused(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            missing_binary = harness.exec_in(
                server,
                ["sh", "-c", f"test ! -e {OBJECT_STORE_GARAGE_BINARY}"],
                check=False,
            )
            self.assertEqual(
                missing_binary.returncode,
                0,
                "the bare image must not already contain the Garage binary",
            )
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            with HttpStub(harness) as stub:
                result = self._run_object_store(
                    harness,
                    server,
                    self._object_store_vars(
                        harness,
                        disk.device,
                        object_store_garage_download_url=f"{stub.base_url}/garage",
                    ),
                )
                requests = stub.take()
            self.assertTrue(
                requests,
                "the Garage download request must reach the HTTP stub",
            )
            self.assertTrue(
                any(
                    request.method == "GET" and request.path == "/garage"
                    for request in requests
                ),
                f"unexpected download requests: "
                f"{[(request.method, request.path) for request in requests]}",
            )
            self.assertNotEqual(result.returncode, 0, result.diagnostics())
            output = result.stdout + result.stderr
            lowered = output.lower()
            self.assertIn("checksum", lowered)
            self.assertIn("did not match", lowered)
            self.assertIn(OBJECT_STORE_GARAGE_SHA256, output)
            active = harness.exec_in(
                server, ["systemctl", "is-active", "garage.service"], check=False
            )
            self.assertNotEqual(
                active.stdout.strip(),
                "active",
                "Garage must not start when its binary checksum is wrong",
            )
            self.assertFalse(
                harness.tcp_connect(server, "127.0.0.1", 3900, timeout=2.0),
                "Garage must not listen when its binary checksum is wrong",
            )
        self.assertEqual(harness.remaining_resources(), [])

    def test_installs_packages_and_downloads_verified_garage_binary(self) -> None:
        harness = self._harness()
        with harness:
            server = harness.start_server()
            disk = harness.attach_loop_disk(size_gib=50, name="garage-data")
            baseline = self._run_baseline(harness, server)
            self._assert_server_ok(baseline, server, context="bare image baseline")
            for package in ("python3-boto3", "rclone", "restic"):
                missing = harness.exec_in(
                    server,
                    ["dpkg-query", "-W", "-f=${Status}", package],
                    check=False,
                )
                self.assertNotEqual(
                    missing.stdout.strip(),
                    "install ok installed",
                    f"{package} must not already be installed in the bare image",
                )
            missing_binary = harness.exec_in(
                server,
                ["sh", "-c", f"test ! -e {OBJECT_STORE_GARAGE_BINARY}"],
                check=False,
            )
            self.assertEqual(
                missing_binary.returncode,
                0,
                "the Garage binary must be absent immediately before the object-store playbook",
            )
            harness.start_nfs_share(server)
            result = self._run_object_store(
                harness,
                server,
                self._object_store_vars(harness, disk.device),
            )
            self._assert_server_ok(
                result, server, context="bare image object-store setup"
            )
            for package in OBJECT_STORE_PACKAGES:
                status = harness.exec_in(
                    server,
                    ["dpkg-query", "-W", "-f=${Status}", package],
                    check=False,
                )
                self.assertEqual(
                    status.returncode,
                    0,
                    f"{package} must be installed after the playbook\n"
                    f"{status.stdout}{status.stderr}",
                )
                self.assertEqual(
                    status.stdout.strip(),
                    "install ok installed",
                    f"{package} must be installed after the playbook",
                )
            metadata = harness.exec_in(
                server,
                ["stat", "-c", "%U:%G %a", OBJECT_STORE_GARAGE_BINARY],
            )
            self.assertEqual(
                metadata.stdout.strip(),
                "root:root 755",
                metadata.stdout + metadata.stderr,
            )
            checksum = harness.exec_in(
                server, ["sha256sum", OBJECT_STORE_GARAGE_BINARY]
            )
            self.assertEqual(
                checksum.stdout.split()[0],
                OBJECT_STORE_GARAGE_SHA256,
                "the downloaded Garage binary must match the pinned checksum\n"
                + checksum.stdout
                + checksum.stderr,
            )
            version = harness.exec_in(
                server, [OBJECT_STORE_GARAGE_BINARY, "--version"]
            )
            self.assertEqual(version.returncode, 0, version.stdout + version.stderr)
            self.assertIn(
                OBJECT_STORE_GARAGE_VERSION,
                version.stdout + version.stderr,
                "the downloaded Garage binary must match the pinned version",
            )
        self.assertEqual(harness.remaining_resources(), [])


if __name__ == "__main__":
    unittest.main()
