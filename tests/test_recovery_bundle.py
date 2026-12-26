from __future__ import annotations

import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/recovery_bundle.py"
RUNTIME_AUTHORITY_DOC = ROOT / "docs/bitwarden/runtime-authority.md"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from playbook_test_support import assert_secret_not_in_output  # noqa: E402


VAULT_MARKER = "-".join(("recovery", "vault", "sentinel", "57"))
BITWARDEN_VAULT_MARKER = "-".join(("recovery", "bitwarden", "sentinel", "57"))
STATE_MARKER = "-".join(("recovery", "state", "sentinel", "57"))
STATE_BACKUP_MARKER = "-".join(("recovery", "backup", "sentinel", "57"))
OTHER_STATE_MARKER = "-".join(("recovery", "other", "sentinel", "57"))
TFVARS_MARKER = "-".join(("recovery", "tfvars", "sentinel", "57"))
EXTERNAL_STATE_MARKER = "-".join(("recovery", "external", "state", "sentinel", "57"))
EXTERNAL_STATE_BACKUP_MARKER = "-".join(
    ("recovery", "external", "backup", "sentinel", "57")
)
EXTERNAL_TFVARS_MARKER = "-".join(("recovery", "external", "tfvars", "sentinel", "57"))
PASSPHRASE = "-".join(("recovery", "passphrase", "57"))
WRONG_PASSPHRASE = "-".join(("wrong", "passphrase", "57"))
ALL_MARKERS = (
    VAULT_MARKER,
    BITWARDEN_VAULT_MARKER,
    STATE_MARKER,
    STATE_BACKUP_MARKER,
    OTHER_STATE_MARKER,
    TFVARS_MARKER,
    EXTERNAL_STATE_MARKER,
    EXTERNAL_STATE_BACKUP_MARKER,
    EXTERNAL_TFVARS_MARKER,
)
EXPECTED_INPUTS = {
    "region": "EU",
    "web_vault": "https://vault.bitwarden.eu",
    "organization_id": "ec7302c3-8c90-4f85-9167-b4e800fc3206",
    "api_server_url": "https://vault.bitwarden.eu/api",
    "identity_server_url": "https://vault.bitwarden.eu/identity",
    "alexandria_platform_project_id": "809297cc-559a-41bb-be0e-b4f201360555",
    "mouseion_project_id": "e15e2d44-2708-4305-abb4-b4f2013616d0",
}
TRANSACTION_RE = re.compile(r"^alexandria-recovery-\d{8}T\d{6}Z\.tar\.gz\.gpg$")
MONTHLY_RE = re.compile(r"^alexandria-recovery-monthly-\d{6}\.tar\.gz\.gpg$")
MANIFEST_NAME = "manifest.sha256"
NON_SECRET_INPUTS_PATH = "recovery/non-secret-inputs.json"
VAULT_RELATIVE = "ansible/group_vars/all/vault.yml"
FIXED_NOW = datetime(2026, 12, 25, 12, 34, 56, tzinfo=timezone.utc)


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return FIXED_NOW.replace(tzinfo=None)
        return FIXED_NOW.astimezone(tz)


def load_recovery_module():
    spec = importlib.util.spec_from_file_location(
        "recovery_bundle_under_test", SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def source_contents() -> dict[str, str]:
    return {
        "ansible/group_vars/all/vault.yml": (
            "$ANSIBLE_VAULT;1.1;AES256\n"
            f"marker: {VAULT_MARKER}\n"
        ),
        "ansible/group_vars/all/bitwarden-vault.yml": (
            "$ANSIBLE_VAULT;1.1;AES256\n"
            f"marker: {BITWARDEN_VAULT_MARKER}\n"
        ),
        "tofu/terraform.tfstate": (
            '{"version": 4, "serial": 1, "marker": "' + STATE_MARKER + '"}\n'
        ),
        "tofu/terraform.tfstate.backup": (
            '{"version": 4, "serial": 0, "marker": "' + STATE_BACKUP_MARKER + '"}\n'
        ),
        "tofu/other.tfstate": (
            '{"version": 4, "serial": 2, "marker": "' + OTHER_STATE_MARKER + '"}\n'
        ),
        "tofu/terraform.tfvars": f'region = "{TFVARS_MARKER}"\n',
        "tofu/external/terraform.tfstate": (
            '{"version": 4, "serial": 1, "marker": "'
            + EXTERNAL_STATE_MARKER
            + '"}\n'
        ),
        "tofu/external/terraform.tfstate.backup": (
            '{"version": 4, "serial": 0, "marker": "'
            + EXTERNAL_STATE_BACKUP_MARKER
            + '"}\n'
        ),
        "tofu/external/terraform.tfvars": (
            f'desec_token_id = "{EXTERNAL_TFVARS_MARKER}"\n'
            'tailnet_operator_login = "operator@example.com"\n'
            "tailnet_hosts = {\n"
            '  dev01 = "100.64.0.10"\n'
            '  mouseion = "100.64.0.20"\n'
            "}\n"
            "tailnet_shared_access = []\n"
            'private_dns_address = "100.64.0.207"\n'
        ),
    }


def make_source(root: Path, *, contents: dict[str, str] | None = None) -> Path:
    if contents is None:
        contents = source_contents()
    for relative, text in contents.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "tofu/terraform.tfvars.example").write_text(
        'region = "example-value"\n', encoding="utf-8"
    )
    (root / "tofu/external/terraform.tfvars.example").write_text(
        'desec_token_id = "example-token-id"\n', encoding="utf-8"
    )
    for root_name in ("tofu", "tofu/external"):
        terraform_dir = root / root_name / ".terraform"
        terraform_dir.mkdir(parents=True, exist_ok=True)
        (terraform_dir / "terraform.tfstate").write_text(
            '{"version": 4, "marker": "ignored"}\n', encoding="utf-8"
        )
    nested = root / "tofu/external/nested"
    nested.mkdir(parents=True, exist_ok=True)
    (nested / "rogue.tfstate").write_text(
        '{"version": 4, "marker": "ignored"}\n', encoding="utf-8"
    )
    doc = root / "docs/bitwarden/runtime-authority.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(RUNTIME_AUTHORITY_DOC, doc)
    return root


def archive_members() -> dict[str, bytes]:
    members = {
        relative: text.encode("utf-8")
        for relative, text in source_contents().items()
    }
    members[NON_SECRET_INPUTS_PATH] = (
        json.dumps(EXPECTED_INPUTS, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    return members


def manifest_bytes(members: dict[str, bytes]) -> bytes:
    lines = [
        f"{hashlib.sha256(data).hexdigest()}  {relative}\n"
        for relative, data in sorted(members.items())
        if relative != MANIFEST_NAME
    ]
    return "".join(lines).encode("utf-8")


class RecoveryBundleTestCase(unittest.TestCase):
    def run_script(
        self,
        *args: object,
        env_extra: dict[str, str] | None = None,
        passphrase: str | None = PASSPHRASE,
        path_prefix: Path | None = None,
        timeout: float = 60,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(env_extra or {})
        if path_prefix is not None:
            env["PATH"] = f"{path_prefix}{os.pathsep}{env.get('PATH', '')}"
        command = [sys.executable, str(SCRIPT), *(str(arg) for arg in args)]
        stdin_data = None
        if passphrase is not None:
            command.extend(["--passphrase-fd", "0"])
            stdin_data = passphrase + "\n"
        return subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            input=stdin_data,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )

    def run_script_with_passphrase_file(
        self,
        *args: object,
        env_extra: dict[str, str] | None = None,
        passphrase: str = PASSPHRASE,
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as temporary:
            passphrase_file = Path(temporary) / "passphrase"
            passphrase_file.write_text(passphrase + "\n", encoding="utf-8")
            passphrase_file.chmod(0o600)
            fd = os.open(passphrase_file, os.O_RDONLY)
            try:
                env = os.environ.copy()
                env.update(env_extra or {})
                command = [
                    sys.executable,
                    str(SCRIPT),
                    *(str(arg) for arg in args),
                    "--passphrase-fd",
                    str(fd),
                ]
                return subprocess.run(
                    command,
                    cwd=ROOT,
                    env=env,
                    pass_fds=(fd,),
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                os.close(fd)

    def run_module_main(
        self,
        module: object,
        arguments: list[str],
        env: dict[str, str],
        *,
        passphrase: str = PASSPHRASE,
    ) -> tuple[int, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        old_umask = os.umask(0)
        os.umask(old_umask)
        try:
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(
                    module, "_read_passphrase", return_value=passphrase
                ),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = module.main(arguments)
        finally:
            os.umask(old_umask)
        return code, stdout.getvalue() + stderr.getvalue()

    def make_environment(self, work: Path) -> tuple[Path, Path, Path, dict[str, str]]:
        source = make_source(work / "source")
        destination = work / "bundles"
        destination.mkdir(mode=0o700)
        temporary = work / "tmp"
        temporary.mkdir(mode=0o700)
        env = {"RECOVERY_BUNDLE_DIR": str(destination), "TMPDIR": str(temporary)}
        return source, destination, temporary, env

    def assert_output_has_no_secrets(self, result: subprocess.CompletedProcess[str]) -> None:
        output = result.stdout + result.stderr
        for forbidden in (*ALL_MARKERS, PASSPHRASE, WRONG_PASSPHRASE):
            assert_secret_not_in_output(self, forbidden, output)

    def assert_no_plaintext(self, directories: list[Path]) -> None:
        for directory in directories:
            if not directory.exists():
                continue
            for path in sorted(directory.rglob("*")):
                if not path.is_file():
                    continue
                data = path.read_bytes()
                for marker in ALL_MARKERS:
                    if marker.encode() in data:
                        self.fail(f"plaintext sentinel remained in {path}")

    def assert_repo_has_no_plaintext(self) -> None:
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file():
                continue
            if ".git" in path.parts or "__pycache__" in path.parts:
                continue
            data = path.read_bytes()
            for marker in ALL_MARKERS:
                if marker.encode() in data:
                    self.fail(f"plaintext sentinel was written into the repository: {path}")

    def transaction_bundles(self, destination: Path) -> list[Path]:
        return sorted(
            path
            for path in destination.iterdir()
            if path.is_file() and TRANSACTION_RE.match(path.name)
        )

    def monthly_bundles(self, destination: Path) -> list[Path]:
        return sorted(
            path
            for path in destination.iterdir()
            if path.is_file() and MONTHLY_RE.match(path.name)
        )

    def snapshot_destination(self, destination: Path) -> dict[str, bytes]:
        return {
            entry.name: entry.read_bytes() if entry.is_file() else b"<non-file>"
            for entry in sorted(destination.iterdir())
        }

    def assert_destination_unchanged(
        self, destination: Path, snapshot: dict[str, bytes]
    ) -> None:
        self.assertEqual(self.snapshot_destination(destination), snapshot)

    def assert_clean_temp(self, tmp: Path) -> None:
        self.assertEqual(list(tmp.iterdir()), [])

    def encrypt_archive(
        self,
        path: Path,
        members: dict[str, bytes],
        passphrase: str = PASSPHRASE,
    ) -> Path:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            gnupg = work / "gnupg"
            gnupg.mkdir(mode=0o700)
            tar_path = work / "bundle.tar.gz"
            with tarfile.open(tar_path, "w:gz") as archive:
                for name, data in members.items():
                    info = tarfile.TarInfo(name=name)
                    info.size = len(data)
                    info.mode = 0o600
                    info.mtime = 0
                    archive.addfile(info, io.BytesIO(data))
            env = os.environ.copy()
            env["GNUPGHOME"] = str(gnupg)
            real_gpg = shutil.which("gpg")
            self.assertIsNotNone(real_gpg)
            result = subprocess.run(
                [
                    str(real_gpg),
                    "--batch",
                    "--yes",
                    "--pinentry-mode",
                    "loopback",
                    "--no-symkey-cache",
                    "--cipher-algo",
                    "AES256",
                    "--compress-algo",
                    "none",
                    "--passphrase-fd",
                    "0",
                    "--symmetric",
                    "--output",
                    str(path),
                    str(tar_path),
                ],
                input=passphrase + "\n",
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(result.returncode, 0, "could not build test bundle")
        path.chmod(0o600)
        return path

    def complete_members(self) -> dict[str, bytes]:
        members = archive_members()
        members[MANIFEST_NAME] = manifest_bytes(members)
        return members

    def create_corrupting_gpg_stub(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        real_gpg = shutil.which("gpg")
        self.assertIsNotNone(real_gpg)
        stub = directory / "gpg"
        stub.write_text(
            f"#!{sys.executable}\n"
            "import os, subprocess, sys\n"
            f"REAL = {str(real_gpg)!r}\n"
            "args = sys.argv[1:]\n"
            "if '--symmetric' in args:\n"
            "    result = subprocess.run([REAL, *args])\n"
            "    if result.returncode != 0:\n"
            "        raise SystemExit(result.returncode)\n"
            "    path = args[args.index('--output') + 1]\n"
            "    with open(path, 'r+b') as handle:\n"
            "        handle.seek(0, os.SEEK_END)\n"
            "        size = handle.tell()\n"
            "        handle.seek(max(size // 2, 0))\n"
            "        original = handle.read(1)\n"
            "        handle.seek(-1, os.SEEK_CUR)\n"
            "        handle.write(bytes([original[0] ^ 1]))\n"
            "    raise SystemExit(0)\n"
            "os.execv(REAL, [REAL, *args])\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return directory

    def create_blocking_gpg_stub(self, directory: Path, ready_file: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        real_gpg = shutil.which("gpg")
        self.assertIsNotNone(real_gpg)
        stub = directory / "gpg"
        stub.write_text(
            f"#!{sys.executable}\n"
            "import os, sys, time\n"
            f"REAL = {str(real_gpg)!r}\n"
            "args = sys.argv[1:]\n"
            "if '--symmetric' in args:\n"
            f"    open({str(ready_file)!r}, 'w', encoding='utf-8').write('ready\\n')\n"
            "    time.sleep(120)\n"
            "    raise SystemExit(1)\n"
            "os.execv(REAL, [REAL, *args])\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        return directory

    def start_interrupted_create(
        self,
        source: Path,
        env: dict[str, str],
        path_prefix: Path,
        ready_file: Path,
    ) -> subprocess.Popen[str]:
        child_env = dict(env)
        child_env["PATH"] = f"{path_prefix}{os.pathsep}{os.environ.get('PATH', '')}"
        process = subprocess.Popen(
            [
                sys.executable,
                str(SCRIPT),
                "create",
                "--source-root",
                str(source),
                "--passphrase-fd",
                "0",
            ],
            cwd=ROOT,
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        process.stdin.write(PASSPHRASE + "\n")
        process.stdin.flush()
        deadline = time.monotonic() + 15
        while not ready_file.exists():
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                self.fail(f"create exited before the stub was ready: {stdout}{stderr}")
            if time.monotonic() > deadline:
                process.kill()
                stdout, stderr = process.communicate()
                self.fail(f"create did not reach the stub in time: {stdout}{stderr}")
            time.sleep(0.02)
        return process

    def test_good_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)

            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            self.assert_output_has_no_secrets(create)

            transactions = self.transaction_bundles(destination)
            self.assertEqual(len(transactions), 1)
            bundle = transactions[0]
            self.assertEqual(stat.S_IMODE(bundle.stat().st_mode), 0o600)
            monthlies = self.monthly_bundles(destination)
            self.assertEqual(len(monthlies), 1)
            self.assertEqual(monthlies[0].read_bytes(), bundle.read_bytes())
            bundle_bytes = bundle.read_bytes()
            for marker in ALL_MARKERS:
                self.assertNotIn(marker.encode(), bundle_bytes)
            self.assertEqual(list(tmp.iterdir()), [])

            verify = self.run_script("verify", env_extra=env)
            self.assertEqual(verify.returncode, 0, verify.stderr)
            self.assert_output_has_no_secrets(verify)
            verify_explicit = self.run_script(
                "verify", "--bundle", bundle, env_extra=env
            )
            self.assertEqual(verify_explicit.returncode, 0, verify_explicit.stderr)
            self.assertEqual(list(tmp.iterdir()), [])

            restore_dir = work / "restore"
            restore = self.run_script(
                "restore", "--to", restore_dir, env_extra=env
            )
            self.assertEqual(restore.returncode, 0, restore.stderr)
            self.assert_output_has_no_secrets(restore)

            expected_files = {
                **source_contents(),
                "recovery/non-secret-inputs.json": None,
            }
            for relative, text in expected_files.items():
                path = restore_dir / relative
                self.assertTrue(path.is_file(), relative)
                if text is not None:
                    self.assertEqual(path.read_text(encoding="utf-8"), text)
            self.assertFalse((restore_dir / "tofu/terraform.tfvars.example").exists())
            self.assertFalse(
                (restore_dir / "tofu/external/terraform.tfvars.example").exists()
            )
            for excluded in (
                "tofu/.terraform/terraform.tfstate",
                "tofu/external/.terraform/terraform.tfstate",
                "tofu/external/nested/rogue.tfstate",
            ):
                self.assertFalse((restore_dir / excluded).exists(), excluded)
            self.assertEqual(
                json.loads(
                    (restore_dir / "recovery/non-secret-inputs.json").read_text(
                        encoding="utf-8"
                    )
                ),
                EXPECTED_INPUTS,
            )

            manifest_lines = (restore_dir / "manifest.sha256").read_text(
                encoding="utf-8"
            ).splitlines()
            self.assertEqual(len(manifest_lines), len(expected_files))
            listed = set()
            for line in manifest_lines:
                digest, relative = line.split("  ", 1)
                listed.add(relative)
                actual = hashlib.sha256(
                    (restore_dir / relative).read_bytes()
                ).hexdigest()
                self.assertEqual(actual, digest, relative)
            self.assertEqual(listed, set(expected_files))
            self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_passphrase_from_nonzero_file_descriptor(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script_with_passphrase_file(
                "create", "--source-root", source, env_extra=env
            )
            self.assertEqual(create.returncode, 0, create.stderr)
            self.assert_output_has_no_secrets(create)
            verify = self.run_script_with_passphrase_file(
                "verify", env_extra=env
            )
            self.assertEqual(verify.returncode, 0, verify.stderr)
            self.assert_output_has_no_secrets(verify)
            self.assert_clean_temp(tmp)

    def test_missing_inputs_fail_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)

            missing_vault = make_source(work / "missing-vault")
            (missing_vault / VAULT_RELATIVE).unlink()
            missing_bitwarden = make_source(work / "missing-bitwarden")
            (missing_bitwarden / "ansible/group_vars/all/bitwarden-vault.yml").unlink()
            missing_state = make_source(work / "missing-state")
            for path in (missing_state / "tofu").glob("*.tfstate"):
                path.unlink()
            missing_external_state = make_source(work / "missing-external-state")
            for path in (missing_external_state / "tofu/external").glob("*.tfstate"):
                path.unlink()
            missing_external_tfvars = make_source(work / "missing-external-tfvars")
            (missing_external_tfvars / "tofu/external/terraform.tfvars").unlink()
            cases = (
                (missing_vault, "ansible/group_vars/all/vault.yml"),
                (missing_bitwarden, "ansible/group_vars/all/bitwarden-vault.yml"),
                (missing_state, "tofu state"),
                (missing_external_state, "tofu/external state"),
                (missing_external_tfvars, "tofu/external/terraform.tfvars"),
            )
            for source_root, expected in cases:
                with self.subTest(missing=expected):
                    result = self.run_script(
                        "create", "--source-root", source_root, env_extra=env
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(expected, result.stderr)
                    self.assert_output_has_no_secrets(result)
                    self.assert_destination_unchanged(destination, before)
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_external_tfvars_required_variables_and_values_are_validated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)
            valid = source_contents()["tofu/external/terraform.tfvars"]
            sentinel = "-".join(("external", "tfvars", "value", "sentinel"))
            invalid_cases = (
                (
                    "missing private_dns_address",
                    valid.replace('private_dns_address = "100.64.0.207"\n', ""),
                    "private_dns_address",
                ),
                (
                    "missing tailnet_hosts",
                    re.sub(
                        r"tailnet_hosts = \{[^}]*\}\n",
                        "",
                        valid,
                        flags=re.DOTALL,
                    ),
                    "tailnet_hosts",
                ),
                (
                    "missing desec_token_id",
                    valid.replace(
                        f'desec_token_id = "{EXTERNAL_TFVARS_MARKER}"\n', ""
                    ),
                    "desec_token_id",
                ),
                (
                    "missing operator login",
                    valid.replace(
                        'tailnet_operator_login = "operator@example.com"\n', ""
                    ),
                    "tailnet_operator_login",
                ),
                (
                    "missing shared access",
                    valid.replace("tailnet_shared_access = []\n", ""),
                    "tailnet_shared_access",
                ),
                (
                    "invalid private DNS address",
                    valid.replace(
                        'private_dns_address = "100.64.0.207"',
                        f'private_dns_address = "{sentinel}"',
                    ),
                    "private_dns_address",
                ),
                (
                    "IPv6 private DNS address",
                    valid.replace(
                        'private_dns_address = "100.64.0.207"',
                        'private_dns_address = "2001:db8::1"',
                    ),
                    "private_dns_address",
                ),
                (
                    "invalid tailnet host address",
                    valid.replace(
                        'dev01 = "100.64.0.10"', f'dev01 = "{sentinel}"'
                    ),
                    "tailnet_hosts",
                ),
                (
                    "non-map tailnet hosts",
                    valid.replace(
                        'tailnet_hosts = {\n  dev01 = "100.64.0.10"\n'
                        '  mouseion = "100.64.0.20"\n}',
                        f'tailnet_hosts = "{sentinel}"',
                    ),
                    "tailnet_hosts",
                ),
                (
                    "malformed HCL",
                    f'private_dns_address = "{sentinel}\n',
                    "not valid HCL",
                ),
            )
            for index, (label, contents, expected) in enumerate(invalid_cases):
                with self.subTest(case=label):
                    mutated = source_contents()
                    mutated["tofu/external/terraform.tfvars"] = contents
                    bad_source = make_source(
                        work / f"invalid-external-{index}", contents=mutated
                    )
                    result = self.run_script(
                        "create", "--source-root", bad_source, env_extra=env
                    )
                    self.assertNotEqual(result.returncode, 0, label)
                    self.assertIn(expected, result.stderr)
                    self.assertNotIn(sentinel, result.stdout + result.stderr)
                    self.assert_output_has_no_secrets(result)
                    self.assert_destination_unchanged(destination, before)
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_bundle_requires_valid_external_tfvars_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            _, destination, tmp, env = self.make_environment(work)
            target = work / "restore-invalid-external"
            sentinel = "-".join(("external", "bundle", "value", "sentinel"))
            valid = source_contents()["tofu/external/terraform.tfvars"]
            cases = (
                (
                    "missing external tfvars",
                    None,
                    "tofu/external/terraform.tfvars",
                ),
                (
                    "missing private_dns_address",
                    valid.replace('private_dns_address = "100.64.0.207"\n', ""),
                    "private_dns_address",
                ),
                (
                    "missing tailnet_hosts",
                    re.sub(
                        r"tailnet_hosts = \{[^}]*\}\n",
                        "",
                        valid,
                        flags=re.DOTALL,
                    ),
                    "tailnet_hosts",
                ),
                (
                    "invalid private_dns_address",
                    valid.replace(
                        'private_dns_address = "100.64.0.207"',
                        f'private_dns_address = "{sentinel}"',
                    ),
                    "private_dns_address",
                ),
                (
                    "invalid tailnet_hosts",
                    valid.replace(
                        'dev01 = "100.64.0.10"', f'dev01 = "{sentinel}"'
                    ),
                    "tailnet_hosts",
                ),
                (
                    "malformed HCL",
                    f'private_dns_address = "{sentinel}\n',
                    "not valid HCL",
                ),
            )
            for index, (label, contents, expected) in enumerate(cases):
                with self.subTest(case=label):
                    members = archive_members()
                    if contents is None:
                        members.pop("tofu/external/terraform.tfvars")
                    else:
                        members["tofu/external/terraform.tfvars"] = contents.encode(
                            "utf-8"
                        )
                    members[MANIFEST_NAME] = manifest_bytes(members)
                    bundle = work / f"bad-external-{index}.tar.gz.gpg"
                    self.encrypt_archive(bundle, members)

                    verify = self.run_script(
                        "verify", "--bundle", bundle, env_extra=env
                    )
                    self.assertNotEqual(verify.returncode, 0, label)
                    self.assertIn(expected, verify.stderr)
                    self.assertNotIn(sentinel, verify.stdout + verify.stderr)
                    self.assert_output_has_no_secrets(verify)

                    restore = self.run_script(
                        "restore",
                        "--bundle",
                        bundle,
                        "--to",
                        target,
                        env_extra=env,
                    )
                    self.assertNotEqual(restore.returncode, 0, label)
                    self.assertIn(expected, restore.stderr)
                    self.assertNotIn(sentinel, restore.stdout + restore.stderr)
                    self.assert_output_has_no_secrets(restore)
                    self.assertFalse(target.exists())
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])

    def test_pre_cutover_legacy_bundle_fails_verify_and_remains_retained(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            valid = source_contents()["tofu/external/terraform.tfvars"]
            legacy_tfvars = valid.replace(
                'private_dns_address = "100.64.0.207"\n', ""
            )
            self.assertNotEqual(legacy_tfvars, valid)
            legacy_members = archive_members()
            legacy_members["tofu/external/terraform.tfvars"] = legacy_tfvars.encode(
                "utf-8"
            )
            legacy_members[MANIFEST_NAME] = manifest_bytes(legacy_members)
            now = datetime.now(timezone.utc)
            legacy_monthly = (
                destination
                / f"alexandria-recovery-monthly-{now.strftime('%Y%m')}.tar.gz.gpg"
            )
            self.encrypt_archive(legacy_monthly, legacy_members)
            legacy_bytes = legacy_monthly.read_bytes()

            legacy_verify = self.run_script(
                "verify", "--bundle", legacy_monthly, env_extra=env
            )
            self.assertNotEqual(legacy_verify.returncode, 0)
            self.assertIn("private_dns_address", legacy_verify.stderr)
            self.assert_output_has_no_secrets(legacy_verify)

            legacy_restore_target = work / "restore-legacy"
            legacy_restore = self.run_script(
                "restore",
                "--bundle",
                legacy_monthly,
                "--to",
                legacy_restore_target,
                env_extra=env,
            )
            self.assertNotEqual(legacy_restore.returncode, 0)
            self.assertIn("private_dns_address", legacy_restore.stderr)
            self.assertFalse(legacy_restore_target.exists())
            self.assertEqual(legacy_monthly.read_bytes(), legacy_bytes)

            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            self.assertEqual(legacy_monthly.read_bytes(), legacy_bytes)
            transactions = self.transaction_bundles(destination)
            self.assertEqual(len(transactions), 1)
            self.assertEqual(len(self.monthly_bundles(destination)), 1)
            verify = self.run_script("verify", env_extra=env)
            self.assertEqual(verify.returncode, 0, verify.stderr)
            self.assert_output_has_no_secrets(verify)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])

    def test_bundle_requires_state_in_each_tofu_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            _, destination, tmp, env = self.make_environment(work)
            target = work / "restore-missing-root-state"
            cases = (
                (
                    "tofu",
                    ("tofu/terraform.tfstate", "tofu/other.tfstate"),
                    "tofu state file",
                ),
                (
                    "tofu/external",
                    ("tofu/external/terraform.tfstate",),
                    "tofu/external state file",
                ),
            )
            for label, removed, expected in cases:
                with self.subTest(root=label):
                    members = archive_members()
                    for relative in removed:
                        members.pop(relative)
                    members[MANIFEST_NAME] = manifest_bytes(members)
                    bundle = work / f"missing-{label.replace('/', '-')}.tar.gz.gpg"
                    self.encrypt_archive(bundle, members)

                    verify = self.run_script(
                        "verify", "--bundle", bundle, env_extra=env
                    )
                    self.assertNotEqual(verify.returncode, 0)
                    self.assertIn(expected, verify.stderr)
                    self.assert_output_has_no_secrets(verify)

                    restore = self.run_script(
                        "restore",
                        "--bundle",
                        bundle,
                        "--to",
                        target,
                        env_extra=env,
                    )
                    self.assertNotEqual(restore.returncode, 0)
                    self.assertIn(expected, restore.stderr)
                    self.assertFalse(target.exists())
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])

    def test_bundle_rejects_disallowed_and_nested_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            _, destination, tmp, env = self.make_environment(work)
            target = work / "restore-disallowed"
            cases = (
                (
                    "top-level terraform directory",
                    "tofu/.terraform/terraform.tfstate",
                    b"{}\n",
                    "unexpected file",
                ),
                (
                    "external terraform directory",
                    "tofu/external/.terraform/terraform.tfstate",
                    b"{}\n",
                    "unexpected file",
                ),
                (
                    "nested path under external root",
                    "tofu/external/nested/terraform.tfstate",
                    b"{}\n",
                    "unexpected file",
                ),
                (
                    "example variables file",
                    "tofu/external/terraform.tfvars.example",
                    b"desec_token_id = \"example\"\n",
                    "unexpected file",
                ),
                (
                    "nested traversal",
                    "tofu/external/../escape.tfstate",
                    b"{}\n",
                    "unsafe path",
                ),
            )
            for label, relative, data, expected in cases:
                with self.subTest(case=label):
                    members = archive_members()
                    members[relative] = data
                    members[MANIFEST_NAME] = manifest_bytes(members)
                    bundle = work / f"bad-{label.replace(' ', '-')}.tar.gz.gpg"
                    self.encrypt_archive(bundle, members)

                    verify = self.run_script(
                        "verify", "--bundle", bundle, env_extra=env
                    )
                    self.assertNotEqual(verify.returncode, 0)
                    self.assertIn(expected, verify.stderr)
                    self.assert_output_has_no_secrets(verify)

                    restore = self.run_script(
                        "restore",
                        "--bundle",
                        bundle,
                        "--to",
                        target,
                        env_extra=env,
                    )
                    self.assertNotEqual(restore.returncode, 0)
                    self.assertIn(expected, restore.stderr)
                    self.assertFalse(target.exists())
                    self.assertFalse((work / "escape.tfstate").exists())
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])

    def test_wrong_passphrase_fails_without_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)

            verify = self.run_script(
                "verify", env_extra=env, passphrase=WRONG_PASSPHRASE
            )
            self.assertNotEqual(verify.returncode, 0)
            self.assert_output_has_no_secrets(verify)
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])

            restore_directory = work / "restore-wrong"
            restore = self.run_script(
                "restore",
                "--to",
                restore_directory,
                env_extra=env,
                passphrase=WRONG_PASSPHRASE,
            )
            self.assertNotEqual(restore.returncode, 0)
            self.assert_output_has_no_secrets(restore)
            self.assertFalse(restore_directory.exists())
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])

            empty = self.run_script(
                "create",
                "--source-root",
                source,
                env_extra=env,
                passphrase="",
            )
            self.assertNotEqual(empty.returncode, 0)
            self.assert_output_has_no_secrets(empty)
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_passphrase_from_prompt_when_no_file_descriptor_given(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, _, tmp, env = self.make_environment(work)
            child_env = os.environ.copy()
            child_env.update(env)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "create", "--source-root", str(source)],
                cwd=ROOT,
                env=child_env,
                input=PASSPHRASE + "\n",
                capture_output=True,
                text=True,
                check=False,
                start_new_session=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_output_has_no_secrets(result)
            verify = self.run_script("verify", env_extra=env)
            self.assertEqual(verify.returncode, 0, verify.stderr)
            self.assert_clean_temp(tmp)

    def test_damaged_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)
            good_bundle = self.transaction_bundles(destination)[0]

            damaged = work / "damaged.tar.gz.gpg"
            data = bytearray(good_bundle.read_bytes())
            data[len(data) // 2] ^= 1
            damaged.write_bytes(data)
            damaged.chmod(0o600)
            damaged_before = damaged.read_bytes()

            verify = self.run_script(
                "verify", "--bundle", damaged, env_extra=env
            )
            self.assertNotEqual(verify.returncode, 0)
            self.assert_output_has_no_secrets(verify)
            self.assertEqual(damaged.read_bytes(), damaged_before)
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])

            restore_directory = work / "restore-damaged"
            restore = self.run_script(
                "restore",
                "--bundle",
                damaged,
                "--to",
                restore_directory,
                env_extra=env,
            )
            self.assertNotEqual(restore.returncode, 0)
            self.assert_output_has_no_secrets(restore)
            self.assertFalse(restore_directory.exists())
            self.assertEqual(damaged.read_bytes(), damaged_before)
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_manifest_checksum_mismatch_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            _, destination, tmp, env = self.make_environment(work)
            members = archive_members()
            manifest = manifest_bytes(members)
            members[VAULT_RELATIVE] = members[VAULT_RELATIVE] + b"tampered\n"
            members[MANIFEST_NAME] = manifest
            bundle = work / "bad-manifest.tar.gz.gpg"
            self.encrypt_archive(bundle, members)

            verify = self.run_script("verify", "--bundle", bundle, env_extra=env)
            self.assertNotEqual(verify.returncode, 0)
            self.assertIn("checksum", verify.stderr)
            self.assert_output_has_no_secrets(verify)
            restore_directory = work / "restore-bad-manifest"
            restore = self.run_script(
                "restore",
                "--bundle",
                bundle,
                "--to",
                restore_directory,
                env_extra=env,
            )
            self.assertNotEqual(restore.returncode, 0)
            self.assert_output_has_no_secrets(restore)
            self.assertFalse(restore_directory.exists())
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])

    def test_interrupted_create_leaves_newest_good_bundle_and_no_plaintext(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)

            for signum in (signal.SIGINT, signal.SIGTERM):
                with self.subTest(signal=signum.name):
                    stub_dir = work / f"bin-{signum.name}"
                    ready_file = work / f"ready-{signum.name}"
                    self.create_blocking_gpg_stub(stub_dir, ready_file)
                    process = self.start_interrupted_create(
                        source, env, stub_dir, ready_file
                    )
                    process.send_signal(signum)
                    stdout, stderr = process.communicate(timeout=15)
                    self.assertEqual(process.returncode, 128 + int(signum), stderr)
                    output = (stdout or "") + (stderr or "")
                    for forbidden in (*ALL_MARKERS, PASSPHRASE):
                        assert_secret_not_in_output(self, forbidden, output)
                    self.assert_destination_unchanged(destination, before)
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_restore_refuses_absolute_and_traversal_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            _, destination, tmp, env = self.make_environment(work)
            target = work / "restore-malicious"
            cases = (
                ("../escape.txt", work / "escape.txt", "relative"),
                (
                    str(work / "absolute-escape.txt"),
                    work / "absolute-escape.txt",
                    "absolute",
                ),
            )
            for entry_name, escaped_path, label in cases:
                with self.subTest(entry=label):
                    members = self.complete_members()
                    members[entry_name] = b"escaped\n"
                    bundle = work / f"malicious-{label}.tar.gz.gpg"
                    self.encrypt_archive(bundle, members)

                    verify = self.run_script(
                        "verify", "--bundle", bundle, env_extra=env
                    )
                    self.assertNotEqual(verify.returncode, 0)
                    self.assert_output_has_no_secrets(verify)
                    restore = self.run_script(
                        "restore",
                        "--bundle",
                        bundle,
                        "--to",
                        target,
                        env_extra=env,
                    )
                    self.assertNotEqual(restore.returncode, 0)
                    self.assert_output_has_no_secrets(restore)
                    self.assertFalse(escaped_path.exists())
                    self.assertFalse(target.exists())
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])

    def test_newest_good_bundle_survives_each_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)
            good_bundle = self.transaction_bundles(destination)[0]

            missing = make_source(work / "source-missing")
            (missing / VAULT_RELATIVE).unlink()
            corrupting_dir = self.create_corrupting_gpg_stub(work / "corrupt-bin")
            damaged = work / "damaged.tar.gz.gpg"
            data = bytearray(good_bundle.read_bytes())
            data[len(data) // 2] ^= 1
            damaged.write_bytes(data)
            restore_target = work / "restore-failure"
            failures = (
                (
                    "missing input",
                    lambda: self.run_script(
                        "create", "--source-root", missing, env_extra=env
                    ),
                ),
                (
                    "empty passphrase",
                    lambda: self.run_script(
                        "create",
                        "--source-root",
                        source,
                        env_extra=env,
                        passphrase="",
                    ),
                ),
                (
                    "create verification",
                    lambda: self.run_script(
                        "create",
                        "--source-root",
                        source,
                        env_extra=env,
                        path_prefix=corrupting_dir,
                    ),
                ),
                (
                    "wrong passphrase verify",
                    lambda: self.run_script(
                        "verify", env_extra=env, passphrase=WRONG_PASSPHRASE
                    ),
                ),
                (
                    "wrong passphrase restore",
                    lambda: self.run_script(
                        "restore",
                        "--to",
                        restore_target,
                        env_extra=env,
                        passphrase=WRONG_PASSPHRASE,
                    ),
                ),
                (
                    "damaged bundle",
                    lambda: self.run_script(
                        "verify", "--bundle", damaged, env_extra=env
                    ),
                ),
            )
            for label, action in failures:
                with self.subTest(failure=label):
                    result = action()
                    self.assertNotEqual(result.returncode, 0, result.stderr)
                    self.assert_output_has_no_secrets(result)
                    self.assert_destination_unchanged(destination, before)
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def previous_month_key(self, now: datetime, offset: int) -> str:
        total = now.year * 12 + (now.month - 1) - offset
        return f"{total // 12:04d}{total % 12 + 1:02d}"

    def test_retention_keeps_ten_transaction_and_twelve_monthly_versions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            now = datetime.now(timezone.utc)
            old_transactions = []
            for index in range(10):
                timestamp = now - timedelta(seconds=120 + index * 5)
                name = (
                    f"alexandria-recovery-{timestamp.strftime('%Y%m%dT%H%M%SZ')}"
                    ".tar.gz.gpg"
                )
                path = destination / name
                path.write_bytes(f"old-transaction-{index}".encode("utf-8"))
                old_transactions.append(path)
            # index 0 is the newest old transaction; index 9 is the oldest.
            for offset in range(1, 14):
                key = self.previous_month_key(now, offset)
                path = (
                    destination
                    / f"alexandria-recovery-monthly-{key}.tar.gz.gpg"
                )
                path.write_bytes(f"old-monthly-{key}".encode("utf-8"))
            untouched = {
                "alexandria-recovery-monthly-bad.tar.gz.gpg": b"not matching\n",
                "alexandria-recovery-20261224T213039Z.tar.gz.gpg.sha256": b"sidecar\n",
                "note.txt": b"operator note\n",
            }
            for name, content in untouched.items():
                (destination / name).write_bytes(content)

            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            self.assert_output_has_no_secrets(create)

            transactions = self.transaction_bundles(destination)
            self.assertEqual(len(transactions), 10)
            self.assertEqual(len(old_transactions) + 1 - len(transactions), 1)
            self.assertFalse(old_transactions[9].exists())
            for path in old_transactions[:9]:
                self.assertTrue(path.exists(), path.name)
            current = transactions[-1]
            self.assertTrue(current.name.startswith("alexandria-recovery-"))
            self.assertTrue(current.name.endswith(".tar.gz.gpg"))

            expected_months = {
                f"alexandria-recovery-monthly-{now.strftime('%Y%m')}.tar.gz.gpg"
            }
            for offset in range(1, 12):
                expected_months.add(
                    "alexandria-recovery-monthly-"
                    f"{self.previous_month_key(now, offset)}.tar.gz.gpg"
                )
            monthlies = {path.name for path in self.monthly_bundles(destination)}
            self.assertEqual(monthlies, expected_months)
            for offset in (12, 13):
                old = destination / (
                    "alexandria-recovery-monthly-"
                    f"{self.previous_month_key(now, offset)}.tar.gz.gpg"
                )
                self.assertFalse(old.exists(), old.name)
            current_monthly = (
                destination
                / f"alexandria-recovery-monthly-{now.strftime('%Y%m')}.tar.gz.gpg"
            )
            self.assertEqual(current_monthly.read_bytes(), current.read_bytes())

            for name, content in untouched.items():
                self.assertEqual((destination / name).read_bytes(), content)

            verify = self.run_script("verify", env_extra=env)
            self.assertEqual(verify.returncode, 0, verify.stderr)
            self.assert_output_has_no_secrets(verify)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])

    def test_monthly_copy_is_not_replaced_when_current_month_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            now = datetime.now(timezone.utc)
            monthly = (
                destination
                / f"alexandria-recovery-monthly-{now.strftime('%Y%m')}.tar.gz.gpg"
            )
            existing = b"existing-monthly-copy\n"
            monthly.write_bytes(existing)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            self.assertEqual(monthly.read_bytes(), existing)
            self.assertEqual(len(self.transaction_bundles(destination)), 1)
            self.assert_clean_temp(tmp)


    def test_same_second_create_does_not_overwrite_existing_transaction(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            module = load_recovery_module()
            target = destination / (
                f"alexandria-recovery-{FIXED_NOW.strftime('%Y%m%dT%H%M%SZ')}"
                ".tar.gz.gpg"
            )
            original = b"existing-good-transaction\n"
            target.write_bytes(original)
            target.chmod(0o600)
            before = self.snapshot_destination(destination)
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(module, "datetime", FixedDateTime),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                with self.assertRaises(module.RecoveryBundleError) as caught:
                    module.create_bundle(source, PASSPHRASE)
            self.assertIn("already exists", str(caught.exception))
            for forbidden in (*ALL_MARKERS, PASSPHRASE):
                assert_secret_not_in_output(
                    self, forbidden, stdout.getvalue() + stderr.getvalue()
                )
            self.assertEqual(target.read_bytes(), original)
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_concurrent_same_second_creates_publish_one_transaction(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            module = load_recovery_module()
            barrier = threading.Barrier(2)
            created: list[str] = []
            errors: list[str] = []
            lock = threading.Lock()

            def worker() -> None:
                try:
                    barrier.wait(timeout=10)
                    module.create_bundle(source, PASSPHRASE)
                except module.RecoveryBundleError as error:
                    with lock:
                        errors.append(str(error))
                except BaseException as error:
                    with lock:
                        errors.append(f"unexpected {type(error).__name__}: {error}")
                else:
                    with lock:
                        created.append("created")

            threads = [threading.Thread(target=worker) for _ in range(2)]
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(module, "datetime", FixedDateTime),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=60)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertEqual(created, ["created"], errors)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("already exists", errors[0])
            transactions = self.transaction_bundles(destination)
            monthlies = self.monthly_bundles(destination)
            self.assertEqual(len(transactions), 1)
            self.assertEqual(len(monthlies), 1)
            self.assertEqual(monthlies[0].read_bytes(), transactions[0].read_bytes())
            for forbidden in (*ALL_MARKERS, PASSPHRASE):
                assert_secret_not_in_output(
                    self, forbidden, stdout.getvalue() + stderr.getvalue()
                )
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_concurrent_monthly_copy_install_is_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            module = load_recovery_module()
            destination = work / "bundles"
            destination.mkdir(mode=0o700)
            monthly = destination / "alexandria-recovery-monthly-202612.tar.gz.gpg"
            transactions = []
            for index in range(2):
                path = destination / f"transaction-{index}"
                path.write_bytes(f"transaction-{index}\n".encode("utf-8"))
                path.chmod(0o600)
                transactions.append(path)
            barrier = threading.Barrier(2)
            outcomes: list[bool] = []
            errors: list[str] = []
            lock = threading.Lock()

            def worker(transaction: Path) -> None:
                try:
                    barrier.wait(timeout=10)
                    outcome = module._install_monthly_copy(transaction, monthly)
                except BaseException as error:
                    with lock:
                        errors.append(f"{type(error).__name__}: {error}")
                else:
                    with lock:
                        outcomes.append(outcome)

            threads = [
                threading.Thread(target=worker, args=(transaction,))
                for transaction in transactions
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertEqual(errors, [])
            self.assertEqual(sorted(outcomes), [False, True])
            self.assertIn(
                monthly.read_bytes(),
                [transaction.read_bytes() for transaction in transactions],
            )
            self.assertEqual(
                [
                    path.name
                    for path in destination.iterdir()
                    if path.name.startswith(".alexandria-recovery-monthly-")
                ],
                [],
            )

    def test_workspace_cleanup_failure_is_surfaced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)
            module = load_recovery_module()
            original_rmtree = module.shutil.rmtree
            attempted: list[Path] = []
            leftover_had_plaintext = False

            def failing_rmtree(path, *args, **kwargs):
                attempted.append(Path(path))
                raise OSError(errno.EACCES, "injected cleanup failure")

            try:
                with mock.patch.object(module.shutil, "rmtree", failing_rmtree):
                    code, output = self.run_module_main(module, ["verify"], env)
            finally:
                for path in attempted:
                    if path.exists():
                        if any(
                            marker.encode() in item.read_bytes()
                            for item in path.rglob("*")
                            if item.is_file()
                            for marker in ALL_MARKERS
                        ):
                            leftover_had_plaintext = True
                        original_rmtree(path)
            self.assertNotEqual(code, 0)
            self.assertIn("temporary recovery workspace", output)
            self.assertIn("plaintext may remain", output)
            for forbidden in (*ALL_MARKERS, PASSPHRASE):
                assert_secret_not_in_output(self, forbidden, output)
            self.assertTrue(attempted)
            self.assertTrue(leftover_had_plaintext)
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])

    def test_failed_restore_staging_failure_leaves_no_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)
            module = load_recovery_module()
            real_populate = module._populate_staging

            def failing_populate(contents_dir, files, staging):
                real_populate(contents_dir, files[:1], staging)
                raise module.RecoveryBundleError("injected staging failure")

            target = work / "restore-staging-failure"
            with mock.patch.object(module, "_populate_staging", failing_populate):
                code, output = self.run_module_main(
                    module, ["restore", "--to", str(target)], env
                )
            self.assertNotEqual(code, 0)
            self.assertIn("injected staging failure", output)
            for forbidden in (*ALL_MARKERS, PASSPHRASE):
                assert_secret_not_in_output(self, forbidden, output)
            self.assertFalse(target.exists())
            self.assertEqual(
                [
                    path.name
                    for path in work.iterdir()
                    if path.name.startswith(".alexandria-recovery-restore-")
                ],
                [],
            )
            self.assert_destination_unchanged(destination, before)
            self.assert_clean_temp(tmp)
            self.assert_no_plaintext([destination, tmp])
            self.assert_repo_has_no_plaintext()

    def test_failed_and_interrupted_restore_roll_back_partial_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source, destination, tmp, env = self.make_environment(work)
            create = self.run_script("create", "--source-root", source, env_extra=env)
            self.assertEqual(create.returncode, 0, create.stderr)
            before = self.snapshot_destination(destination)
            module = load_recovery_module()
            real_publish = module._publish_staged_file

            for label, expected_code in (("failed", 1), ("interrupted", 130)):
                with self.subTest(case=label):
                    target = work / f"restore-{label}"
                    target.mkdir(mode=0o700)
                    calls: list[str] = []

                    def flaky_publish(
                        staged,
                        target_file,
                        relative,
                        _calls=calls,
                        _label=label,
                    ):
                        _calls.append(relative)
                        if len(_calls) == 2:
                            if _label == "interrupted":
                                raise module.Interrupted(signal.SIGINT)
                            raise module.RecoveryBundleError(
                                "injected restore failure"
                            )
                        return real_publish(staged, target_file, relative)

                    with mock.patch.object(
                        module, "_publish_staged_file", side_effect=flaky_publish
                    ):
                        code, output = self.run_module_main(
                            module, ["restore", "--to", str(target)], env
                        )
                    self.assertEqual(code, expected_code, output)
                    for forbidden in (*ALL_MARKERS, PASSPHRASE):
                        assert_secret_not_in_output(self, forbidden, output)
                    self.assertEqual(list(target.iterdir()), [])
                    self.assertEqual(
                        [
                            path.name
                            for path in work.iterdir()
                            if path.name.startswith(".alexandria-recovery-restore-")
                        ],
                        [],
                    )
                    self.assert_destination_unchanged(destination, before)
                    self.assert_clean_temp(tmp)
                    self.assert_no_plaintext([target, destination, tmp])
            self.assert_repo_has_no_plaintext()


if __name__ == "__main__":
    unittest.main()
