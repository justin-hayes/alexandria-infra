#!/usr/bin/env python3
"""Create, verify and restore the encrypted Synology recovery bundle."""

from __future__ import annotations

import argparse
import errno
import getpass
import hashlib
import ipaddress
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Iterator


ROOT = Path(__file__).resolve().parents[1]
TRANSACTION_RE = re.compile(
    r"^alexandria-recovery-(\d{8}T\d{6}Z)\.tar\.gz\.gpg$"
)
MONTHLY_RE = re.compile(r"^alexandria-recovery-monthly-(\d{6})\.tar\.gz\.gpg$")
MANIFEST_NAME = "manifest.sha256"
NON_SECRET_INPUTS_PATH = "recovery/non-secret-inputs.json"
RUNTIME_AUTHORITY_DOC = "docs/bitwarden/runtime-authority.md"
VAULT_PATHS = (
    "ansible/group_vars/all/vault.yml",
    "ansible/group_vars/all/bitwarden-vault.yml",
)
TOFU_ROOTS = ("tofu", "tofu/external")
EXTERNAL_TFVARS_PATH = "tofu/external/terraform.tfvars"
EXTERNAL_TFVARS_REQUIRED = (
    "desec_token_id",
    "tailnet_hosts",
    "private_dns_address",
    "tailnet_operator_login",
    "tailnet_shared_access",
)
TAILNET_LOGIN_RE = re.compile(r"^[^@*\s]+@[^@*\s]+$")
MAX_TRANSACTION_BUNDLES = 10
MAX_MONTHLY_BUNDLES = 12
NON_SECRET_KEYS = (
    "region",
    "web_vault",
    "organization_id",
    "api_server_url",
    "identity_server_url",
    "alexandria_platform_project_id",
    "mouseion_project_id",
)


class RecoveryBundleError(Exception):
    """A user-facing recovery bundle failure."""


class Interrupted(Exception):
    """Raised when a signal interrupts a recovery bundle command."""

    def __init__(self, signum: int) -> None:
        super().__init__(f"interrupted by signal {signum}")
        self.signum = signum


def _handle_signal(signum: int, _frame: object) -> None:
    raise Interrupted(signum)


@contextmanager
def _signal_as_exception() -> Iterator[None]:
    previous: dict[int, object] = {}
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, _handle_signal)
        except (OSError, ValueError):
            continue
    try:
        yield
    finally:
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler)
            except (OSError, ValueError):
                continue


def _remove_directory(path: Path, error_message: str) -> None:
    try:
        shutil.rmtree(path)
    except OSError:
        raise RecoveryBundleError(error_message) from None


@contextmanager
def _workspace() -> Iterator[Path]:
    try:
        path = Path(tempfile.mkdtemp(prefix="alexandria-recovery-"))
    except OSError:
        raise RecoveryBundleError(
            "could not create the temporary recovery workspace"
        ) from None
    try:
        os.chmod(path, 0o700)
    except OSError:
        _remove_directory(
            path,
            "could not secure or remove the temporary recovery workspace",
        )
        raise RecoveryBundleError(
            "could not secure the temporary recovery workspace"
        ) from None
    try:
        yield path
    finally:
        _remove_directory(
            path,
            "could not remove the temporary recovery workspace; "
            "plaintext may remain",
        )


@contextmanager
def _temp_path_in(directory: Path, prefix: str) -> Iterator[Path]:
    descriptor, name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=directory)
    os.close(descriptor)
    path = Path(name)
    try:
        os.chmod(path, 0o600)
        yield path
    finally:
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
        except OSError:
            pass


def _publish_new_file(temporary: Path, target: Path) -> bool:
    """Publish temporary at target without replacing an existing file."""
    try:
        os.link(temporary, target)
        return True
    except FileExistsError:
        return False
    except OSError as error:
        if error.errno not in (
            errno.EPERM,
            errno.EACCES,
            errno.EOPNOTSUPP,
            errno.ENOSYS,
        ):
            raise
    try:
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except FileExistsError:
        return False
    try:
        with os.fdopen(descriptor, "wb") as output, temporary.open("rb") as source:
            shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
    except BaseException as error:
        try:
            target.unlink()
        except OSError:
            raise RecoveryBundleError(
                f"could not remove partial published file: {target}"
            ) from error
        raise
    return True


def _read_passphrase(passphrase_fd: int | None) -> str:
    if passphrase_fd is not None:
        if passphrase_fd < 0:
            raise RecoveryBundleError("passphrase file descriptor must be non-negative")
        try:
            with os.fdopen(os.dup(passphrase_fd), "rb") as handle:
                raw = handle.readline()
        except OSError:
            raise RecoveryBundleError(
                f"cannot read passphrase from file descriptor {passphrase_fd}"
            ) from None
        try:
            passphrase = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise RecoveryBundleError("passphrase is not valid UTF-8") from None
        if passphrase.endswith("\n"):
            passphrase = passphrase[:-1]
        if passphrase.endswith("\r"):
            passphrase = passphrase[:-1]
        if not passphrase:
            raise RecoveryBundleError("passphrase must not be empty")
        return passphrase
    try:
        passphrase = getpass.getpass("Recovery bundle passphrase: ")
    except (EOFError, KeyboardInterrupt):
        raise RecoveryBundleError("passphrase was not provided") from None
    if not passphrase:
        raise RecoveryBundleError("passphrase must not be empty")
    return passphrase


def _run_gpg(
    workspace: Path,
    passphrase: str,
    arguments: list[str],
    *,
    error_message: str,
) -> None:
    homedir = workspace / "gnupg"
    homedir.mkdir(mode=0o700, exist_ok=True)
    command = [
        "gpg",
        "--batch",
        "--yes",
        "--no-tty",
        "--quiet",
        "--pinentry-mode",
        "loopback",
        "--no-symkey-cache",
        "--homedir",
        str(homedir),
        "--passphrase-fd",
        "0",
        *arguments,
    ]
    environment = os.environ.copy()
    environment["GNUPGHOME"] = str(homedir)
    environment["LC_ALL"] = "C"
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
        )
    except OSError:
        raise RecoveryBundleError("GnuPG is not available") from None
    try:
        try:
            stdout, stderr = process.communicate(
                input=(passphrase + "\n").encode("utf-8"), timeout=300
            )
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise RecoveryBundleError("GnuPG timed out") from None
        except BaseException:
            process.kill()
            process.communicate()
            raise
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    if process.returncode != 0:
        # Never print raw GnuPG output: it may include local paths or prompt text.
        _ = stdout, stderr
        raise RecoveryBundleError(error_message)


def _encrypt_file(
    workspace: Path, source: Path, destination: Path, passphrase: str
) -> None:
    _run_gpg(
        workspace,
        passphrase,
        [
            "--cipher-algo",
            "AES256",
            "--compress-algo",
            "none",
            "--symmetric",
            "--output",
            str(destination),
            str(source),
        ],
        error_message="GnuPG could not encrypt the recovery bundle",
    )


def _decrypt_file(
    workspace: Path, source: Path, destination: Path, passphrase: str
) -> None:
    _run_gpg(
        workspace,
        passphrase,
        [
            "--decrypt",
            "--output",
            str(destination),
            str(source),
        ],
        error_message="GnuPG could not decrypt the recovery bundle (wrong passphrase or damaged bundle)",
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_non_secret_inputs(source_root: Path) -> dict[str, str]:
    document = source_root / RUNTIME_AUTHORITY_DOC
    if not document.is_file():
        raise RecoveryBundleError(f"missing required input: {RUNTIME_AUTHORITY_DOC}")
    try:
        lines = document.read_text(encoding="utf-8").splitlines()
    except OSError:
        raise RecoveryBundleError(
            f"cannot read required input: {RUNTIME_AUTHORITY_DOC}"
        ) from None
    in_section = False
    parsed: dict[str, str] = {}
    for line in lines:
        if line.startswith("## "):
            in_section = line.strip() == "## Recovery inputs"
            continue
        if not in_section:
            continue
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) != 2:
            continue
        label = cells[0].replace("`", "").strip()
        value = cells[1].replace("`", "").strip()
        if label.lower() == "input" or set(label) <= {"-", ":", " "}:
            continue
        if label == "Region":
            parsed["region"] = value
        elif label == "Web vault":
            parsed["web_vault"] = value
        elif label == "Organization ID":
            parsed["organization_id"] = value
        elif label == "API server URL":
            parsed["api_server_url"] = value
        elif label == "Identity server URL":
            parsed["identity_server_url"] = value
        elif label.endswith(" project ID"):
            project = label[: -len(" project ID")].strip()
            key = project.replace("-", "_").replace(" ", "_") + "_project_id"
            parsed[key] = value
    missing = [key for key in NON_SECRET_KEYS if not parsed.get(key)]
    if missing:
        raise RecoveryBundleError(
            "missing recovery input(s) in "
            f"{RUNTIME_AUTHORITY_DOC}: {', '.join(missing)}"
        )
    return {key: parsed[key] for key in NON_SECRET_KEYS}


class _TfvarsParseError(Exception):
    """The external root's non-secret tfvars file cannot be parsed."""


def _strip_hcl_comments(text: str) -> str:
    result: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    escaped = False
    while index < length:
        char = text[index]
        if in_string:
            result.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            result.append(char)
            index += 1
            continue
        if char == "#":
            newline = text.find("\n", index)
            if newline == -1:
                break
            result.append("\n")
            index = newline + 1
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index)
            if newline == -1:
                break
            result.append("\n")
            index = newline + 1
            continue
        if text.startswith("/*", index):
            closing = text.find("*/", index + 2)
            if closing == -1:
                raise _TfvarsParseError("unterminated block comment")
            result.append("\n" * text.count("\n", index, closing + 2))
            index = closing + 2
            continue
        result.append(char)
        index += 1
    if in_string:
        raise _TfvarsParseError("unterminated string")
    return "".join(result)


def _scan_hcl_quoted(text: str, index: int) -> tuple[str, int]:
    start = index
    index += 1
    escaped = False
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            raw = text[start : index + 1]
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                raise _TfvarsParseError("invalid quoted string") from None
            if not isinstance(value, str):
                raise _TfvarsParseError("invalid quoted string")
            return value, index + 1
        elif char == "\n":
            raise _TfvarsParseError("unterminated string")
        index += 1
    raise _TfvarsParseError("unterminated string")


def _scan_hcl_balanced(
    text: str, index: int, opener: str, closer: str
) -> tuple[str, int]:
    start = index
    depth = 0
    in_string = False
    escaped = False
    while index < len(text):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            index += 1
            continue
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return text[start + 1 : index], index + 1
        index += 1
    raise _TfvarsParseError("unterminated collection")


def _parse_external_tfvars(text: str) -> dict[str, tuple[str, str]]:
    cleaned = _strip_hcl_comments(text)
    assignments: dict[str, tuple[str, str]] = {}
    index = 0
    length = len(cleaned)
    while True:
        while index < length and (
            cleaned[index].isspace() or cleaned[index] in ",;"
        ):
            index += 1
        if index >= length:
            break
        start = index
        if not (cleaned[index].isalpha() or cleaned[index] == "_"):
            raise _TfvarsParseError("expected a variable name")
        while index < length and (
            cleaned[index].isalnum() or cleaned[index] in "_-"
        ):
            index += 1
        key = cleaned[start:index]
        while index < length and cleaned[index] in " \t":
            index += 1
        if index >= length or cleaned[index] != "=":
            raise _TfvarsParseError(f"expected '=' after {key}")
        index += 1
        while index < length and cleaned[index] in " \t":
            index += 1
        if index >= length:
            raise _TfvarsParseError(f"missing value for {key}")
        if cleaned[index] == '"':
            value, index = _scan_hcl_quoted(cleaned, index)
            kind = "string"
        elif cleaned[index] == "{":
            value, index = _scan_hcl_balanced(cleaned, index, "{", "}")
            kind = "map"
        elif cleaned[index] == "[":
            value, index = _scan_hcl_balanced(cleaned, index, "[", "]")
            kind = "list"
        else:
            raise _TfvarsParseError(f"unsupported value for {key}")
        while index < length and cleaned[index] in " \t\r":
            index += 1
        if index < length and cleaned[index] not in "\n;":
            raise _TfvarsParseError(f"unexpected text after {key}")
        if index < length and cleaned[index] in "\n;":
            index += 1
        if key in assignments:
            raise _TfvarsParseError(f"duplicate variable {key}")
        assignments[key] = (kind, value)
    return assignments


def _parse_external_tfvars_map(inner: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    index = 0
    length = len(inner)
    while True:
        while index < length and (inner[index].isspace() or inner[index] == ","):
            index += 1
        if index >= length:
            break
        if inner[index] == '"':
            key, index = _scan_hcl_quoted(inner, index)
        elif inner[index].isalpha() or inner[index] == "_":
            start = index
            while index < length and (
                inner[index].isalnum() or inner[index] in "_-"
            ):
                index += 1
            key = inner[start:index]
        else:
            raise _TfvarsParseError("invalid map key")
        while index < length and inner[index].isspace():
            index += 1
        if index >= length or inner[index] != "=":
            raise _TfvarsParseError("expected '=' in map")
        index += 1
        while index < length and inner[index].isspace():
            index += 1
        if index >= length or inner[index] != '"':
            raise _TfvarsParseError("map values must be quoted strings")
        value, index = _scan_hcl_quoted(inner, index)
        if not key.strip() or not value.strip():
            raise _TfvarsParseError("map entries must be non-empty")
        if key in entries:
            raise _TfvarsParseError("duplicate map key")
        entries[key] = value
        separator = False
        while index < length and inner[index] in " \t\r\n,":
            if inner[index] in "\n,":
                separator = True
            index += 1
        if index < length and not separator:
            raise _TfvarsParseError("map entries must be separated")
    return entries


def _validate_external_tfvars_text(text: str) -> None:
    try:
        assignments = _parse_external_tfvars(text)
    except _TfvarsParseError as error:
        raise RecoveryBundleError(
            f"{EXTERNAL_TFVARS_PATH} is not valid HCL: {error}"
        ) from None
    missing = [
        key for key in EXTERNAL_TFVARS_REQUIRED if key not in assignments
    ]
    if missing:
        raise RecoveryBundleError(
            f"{EXTERNAL_TFVARS_PATH} is missing required variable(s): "
            + ", ".join(missing)
        )
    invalid: list[str] = []

    kind, value = assignments["desec_token_id"]
    if kind != "string" or not value.strip():
        invalid.append("desec_token_id")

    kind, value = assignments["private_dns_address"]
    if kind != "string":
        invalid.append("private_dns_address")
    else:
        try:
            ipaddress.IPv4Address(value.strip())
        except ValueError:
            invalid.append("private_dns_address")

    kind, value = assignments["tailnet_operator_login"]
    if kind != "string" or not TAILNET_LOGIN_RE.fullmatch(value.strip()):
        invalid.append("tailnet_operator_login")

    kind, value = assignments["tailnet_hosts"]
    if kind != "map":
        invalid.append("tailnet_hosts")
    else:
        try:
            hosts = _parse_external_tfvars_map(value)
        except _TfvarsParseError:
            invalid.append("tailnet_hosts")
        else:
            if not hosts:
                invalid.append("tailnet_hosts")
            else:
                for address in hosts.values():
                    try:
                        ipaddress.ip_address(address.strip())
                    except ValueError:
                        invalid.append("tailnet_hosts")
                        break

    kind, _ = assignments["tailnet_shared_access"]
    if kind != "list":
        invalid.append("tailnet_shared_access")

    if invalid:
        raise RecoveryBundleError(
            f"{EXTERNAL_TFVARS_PATH} has invalid required variable(s): "
            + ", ".join(dict.fromkeys(invalid))
        )


def _tofu_root_sources(
    source_root: Path, root: str
) -> tuple[dict[str, Path], bool]:
    selected: dict[str, Path] = {}
    root_dir = source_root / root
    has_state = False
    if not root_dir.is_dir():
        return selected, has_state
    for pattern in ("*.tfstate", "*.tfstate.backup", "*.tfvars"):
        for path in sorted(root_dir.glob(pattern)):
            if not path.is_file():
                continue
            if path.name.endswith(".example"):
                continue
            relative = f"{root}/{path.name}"
            selected[relative] = path
            if pattern == "*.tfstate":
                has_state = True
    return selected, has_state


def _selected_sources(source_root: Path) -> tuple[dict[str, Path], dict[str, str]]:
    if not source_root.is_dir():
        raise RecoveryBundleError(f"source root is not a directory: {source_root}")
    selected: dict[str, Path] = {}
    for relative in VAULT_PATHS:
        path = source_root / relative
        if not path.is_file():
            raise RecoveryBundleError(f"missing required input: {relative}")
        selected[relative] = path
    external_tfvars = source_root / EXTERNAL_TFVARS_PATH
    if not external_tfvars.is_file():
        raise RecoveryBundleError(f"missing required input: {EXTERNAL_TFVARS_PATH}")
    try:
        external_tfvars_text = external_tfvars.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise RecoveryBundleError(
            f"cannot read required input: {EXTERNAL_TFVARS_PATH}"
        ) from None
    _validate_external_tfvars_text(external_tfvars_text)
    for root in TOFU_ROOTS:
        root_selected, has_state = _tofu_root_sources(source_root, root)
        selected.update(root_selected)
        if not has_state:
            raise RecoveryBundleError(
                f"missing required input: {root} state file (*.tfstate)"
            )
    non_secret = _parse_non_secret_inputs(source_root)
    return selected, non_secret


def _stage_bundle(
    source_root: Path, stage: Path
) -> tuple[list[str], dict[str, str]]:
    selected, non_secret = _selected_sources(source_root)
    staged: list[str] = []
    for relative, source_path in sorted(selected.items()):
        destination = stage / PurePosixPath(relative)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            shutil.copyfile(source_path, destination)
        except OSError:
            raise RecoveryBundleError(f"cannot read required input: {relative}") from None
        os.chmod(destination, 0o600)
        staged.append(relative)
    non_secret_path = stage / PurePosixPath(NON_SECRET_INPUTS_PATH)
    non_secret_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    non_secret_path.write_text(
        json.dumps(non_secret, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.chmod(non_secret_path, 0o600)
    staged.append(NON_SECRET_INPUTS_PATH)
    staged.sort()
    manifest_lines = []
    for relative in staged:
        digest = _sha256_file(stage / PurePosixPath(relative))
        manifest_lines.append(f"{digest}  {relative}\n")
    manifest = stage / MANIFEST_NAME
    manifest.write_text("".join(manifest_lines), encoding="utf-8")
    os.chmod(manifest, 0o600)
    return [*staged, MANIFEST_NAME], non_secret


def _create_tar(stage: Path, relative_files: list[str], destination: Path) -> None:
    try:
        with tarfile.open(destination, "w:gz") as archive:
            for relative in relative_files:
                source = stage / PurePosixPath(relative)
                info = tarfile.TarInfo(name=relative)
                info.size = source.stat().st_size
                info.mode = 0o600
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                with source.open("rb") as handle:
                    archive.addfile(info, handle)
    except OSError:
        raise RecoveryBundleError("could not write the recovery bundle archive") from None


def _safe_relative_path(name: str) -> PurePosixPath:
    if not name or name.startswith("/") or "\\" in name or "\x00" in name:
        raise RecoveryBundleError(f"unsafe path in recovery bundle: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(
        part in ("", ".", "..") for part in path.parts
    ):
        raise RecoveryBundleError(f"unsafe path in recovery bundle: {name!r}")
    return path


def _extract_tar_safely(archive_path: Path, destination: Path) -> list[str]:
    extracted: list[str] = []
    seen: set[str] = set()
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                relative = _safe_relative_path(member.name)
                normalized = relative.as_posix()
                if normalized in seen:
                    raise RecoveryBundleError(
                        f"duplicate path in recovery bundle: {normalized}"
                    )
                seen.add(normalized)
                target = destination / relative
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o700)
                    continue
                if not member.isfile():
                    raise RecoveryBundleError(
                        f"unsupported entry in recovery bundle: {normalized}"
                    )
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                source = archive.extractfile(member)
                if source is None:
                    raise RecoveryBundleError(
                        f"cannot read entry in recovery bundle: {normalized}"
                    )
                with source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
                os.chmod(target, 0o600)
                extracted.append(normalized)
    except tarfile.TarError:
        raise RecoveryBundleError("recovery bundle archive is damaged") from None
    except OSError:
        raise RecoveryBundleError("could not extract the recovery bundle archive") from None
    return sorted(extracted)


def _allowed_bundle_path(relative: str) -> bool:
    if relative in (*VAULT_PATHS, NON_SECRET_INPUTS_PATH):
        return True
    for root in ("tofu/external", "tofu"):
        prefix = root + "/"
        if not relative.startswith(prefix):
            continue
        name = relative[len(prefix) :]
        if "/" in name or not name:
            return False
        if name.endswith(".example"):
            return False
        return (
            name.endswith(".tfstate")
            or name.endswith(".tfstate.backup")
            or name.endswith(".tfvars")
        )
    return False


def _validate_contents(contents_dir: Path, extracted: list[str]) -> None:
    manifest_path = contents_dir / MANIFEST_NAME
    if MANIFEST_NAME not in extracted or not manifest_path.is_file():
        raise RecoveryBundleError("recovery bundle is missing manifest.sha256")
    try:
        manifest_lines = manifest_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        raise RecoveryBundleError("cannot read manifest.sha256") from None
    checksums: dict[str, str] = {}
    for line in manifest_lines:
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match:
            raise RecoveryBundleError("recovery bundle manifest is malformed")
        digest, relative = match.groups()
        relative_path = _safe_relative_path(relative).as_posix()
        if relative_path != relative:
            raise RecoveryBundleError("recovery bundle manifest path is not normalized")
        if relative_path in (MANIFEST_NAME,) or relative_path in checksums:
            raise RecoveryBundleError("recovery bundle manifest has duplicate entries")
        checksums[relative_path] = digest
    expected = set(extracted) - {MANIFEST_NAME}
    if set(checksums) != expected:
        raise RecoveryBundleError(
            "recovery bundle manifest does not match archived files"
        )
    for relative, digest in checksums.items():
        if not _allowed_bundle_path(relative):
            raise RecoveryBundleError(
                f"unexpected file in recovery bundle: {relative}"
            )
        actual = _sha256_file(contents_dir / PurePosixPath(relative))
        if actual != digest:
            raise RecoveryBundleError(f"checksum mismatch for {relative}")
    for relative in (*VAULT_PATHS, NON_SECRET_INPUTS_PATH):
        if relative not in checksums:
            raise RecoveryBundleError(f"recovery bundle is missing {relative}")
    for root in TOFU_ROOTS:
        prefix = root + "/"
        if not any(
            relative.startswith(prefix)
            and "/" not in relative[len(prefix) :]
            and relative.endswith(".tfstate")
            for relative in checksums
        ):
            raise RecoveryBundleError(
                f"recovery bundle is missing a {root} state file"
            )
    if (
        EXTERNAL_TFVARS_PATH not in checksums
        or not (contents_dir / PurePosixPath(EXTERNAL_TFVARS_PATH)).is_file()
    ):
        raise RecoveryBundleError(
            f"recovery bundle is missing {EXTERNAL_TFVARS_PATH}"
        )
    try:
        external_tfvars_text = (
            contents_dir / PurePosixPath(EXTERNAL_TFVARS_PATH)
        ).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise RecoveryBundleError(
            f"cannot read {EXTERNAL_TFVARS_PATH} in recovery bundle"
        ) from None
    _validate_external_tfvars_text(external_tfvars_text)
    try:
        inputs = json.loads(
            (contents_dir / PurePosixPath(NON_SECRET_INPUTS_PATH)).read_text(
                encoding="utf-8"
            )
        )
    except (OSError, json.JSONDecodeError):
        raise RecoveryBundleError(
            "recovery/non-secret-inputs.json is not valid JSON"
        ) from None
    if not isinstance(inputs, dict) or set(inputs) != set(NON_SECRET_KEYS):
        raise RecoveryBundleError(
            "recovery/non-secret-inputs.json does not contain the expected inputs"
        )
    for key in NON_SECRET_KEYS:
        value = inputs[key]
        if not isinstance(value, str) or not value:
            raise RecoveryBundleError(
                f"recovery/non-secret-inputs.json has an invalid {key}"
            )


def _load_and_validate(
    bundle: Path, passphrase: str, workspace: Path
) -> tuple[Path, list[str]]:
    if not bundle.is_file():
        raise RecoveryBundleError(f"recovery bundle not found: {bundle}")
    verification = Path(tempfile.mkdtemp(prefix="validate-", dir=workspace))
    os.chmod(verification, 0o700)
    decrypted_tar = verification / "bundle.tar.gz"
    _decrypt_file(workspace, bundle, decrypted_tar, passphrase)
    contents_dir = verification / "contents"
    contents_dir.mkdir(mode=0o700)
    extracted = _extract_tar_safely(decrypted_tar, contents_dir)
    _validate_contents(contents_dir, extracted)
    return contents_dir, extracted


def _bundle_directory() -> Path:
    value = os.environ.get("RECOVERY_BUNDLE_DIR", "")
    if not value:
        raise RecoveryBundleError("RECOVERY_BUNDLE_DIR is not set")
    directory = Path(value)
    if not directory.is_dir():
        raise RecoveryBundleError(
            f"RECOVERY_BUNDLE_DIR is not a directory: {directory}"
        )
    return directory


def _resolve_bundle(args: argparse.Namespace) -> Path:
    if getattr(args, "bundle", None) is not None:
        return Path(args.bundle)
    directory = _bundle_directory()
    transactions: list[tuple[str, Path]] = []
    monthlies: list[tuple[str, Path]] = []
    for entry in directory.iterdir():
        if not entry.is_file() or entry.is_symlink():
            continue
        match = TRANSACTION_RE.match(entry.name)
        if match:
            transactions.append((match.group(1), entry))
            continue
        match = MONTHLY_RE.match(entry.name)
        if match:
            monthlies.append((match.group(1), entry))
    if transactions:
        return max(transactions, key=lambda item: item[0])[1]
    if monthlies:
        return max(monthlies, key=lambda item: item[0])[1]
    raise RecoveryBundleError(f"no recovery bundle found in {directory}")


def _prune_bundles(directory: Path) -> list[Path]:
    transactions: list[tuple[str, Path]] = []
    monthlies: list[tuple[str, Path]] = []
    for entry in directory.iterdir():
        if not entry.is_file() or entry.is_symlink():
            continue
        match = TRANSACTION_RE.match(entry.name)
        if match:
            transactions.append((match.group(1), entry))
            continue
        match = MONTHLY_RE.match(entry.name)
        if match:
            monthlies.append((match.group(1), entry))
    pruned: list[Path] = []
    transactions.sort(key=lambda item: item[0])
    try:
        for _, path in transactions[:-MAX_TRANSACTION_BUNDLES]:
            path.unlink()
            pruned.append(path)
        monthlies.sort(key=lambda item: item[0])
        for _, path in monthlies[:-MAX_MONTHLY_BUNDLES]:
            path.unlink()
            pruned.append(path)
    except OSError:
        raise RecoveryBundleError(
            "could not prune old recovery bundles"
        ) from None
    return sorted(pruned)


def _install_monthly_copy(transaction: Path, monthly: Path) -> bool:
    if monthly.exists() or monthly.is_symlink():
        return False
    try:
        with _temp_path_in(monthly.parent, ".alexandria-recovery-monthly-") as temporary:
            with transaction.open("rb") as source, temporary.open("wb") as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            if not _publish_new_file(temporary, monthly):
                return False
            os.chmod(monthly, 0o600)
            return True
    except OSError:
        raise RecoveryBundleError(
            "could not install the monthly recovery bundle copy"
        ) from None


def create_bundle(source_root: Path, passphrase: str) -> list[Path]:
    destination = _bundle_directory()
    with _workspace() as workspace:
        stage = workspace / "stage"
        stage.mkdir(mode=0o700)
        relative_files, _ = _stage_bundle(source_root, stage)
        tar_path = workspace / "bundle.tar.gz"
        _create_tar(stage, relative_files, tar_path)
        now = datetime.now(timezone.utc)
        transaction_name = (
            f"alexandria-recovery-{now.strftime('%Y%m%dT%H%M%SZ')}.tar.gz.gpg"
        )
        monthly_name = (
            f"alexandria-recovery-monthly-{now.strftime('%Y%m')}.tar.gz.gpg"
        )
        target = destination / transaction_name
        monthly = destination / monthly_name
        pruned: list[Path] = []
        with _temp_path_in(destination, ".alexandria-recovery-") as temporary:
            _encrypt_file(workspace, tar_path, temporary, passphrase)
            _load_and_validate(temporary, passphrase, workspace)
            if target.exists() or target.is_symlink():
                raise RecoveryBundleError(f"recovery bundle already exists: {target}")
            try:
                published = _publish_new_file(temporary, target)
            except OSError:
                raise RecoveryBundleError(
                    "could not publish the recovery bundle"
                ) from None
            if not published:
                raise RecoveryBundleError(f"recovery bundle already exists: {target}")
            os.chmod(target, 0o600)
        try:
            installed_monthly = _install_monthly_copy(target, monthly)
            pruned = _prune_bundles(destination)
        except RecoveryBundleError as error:
            raise RecoveryBundleError(
                f"{error}; the transaction bundle remains at {target}"
            ) from None
        print(f"Created: {target}")
        print(f"Verified: {target}")
        if installed_monthly:
            print(f"Monthly: {monthly}")
        else:
            print(f"Monthly: {monthly} (exists)")
        for path in pruned:
            print(f"Pruned: {path}")
        return [target, monthly, *pruned]


def verify_bundle(bundle: Path, passphrase: str) -> None:
    with _workspace() as workspace:
        _, files = _load_and_validate(bundle, passphrase, workspace)
        print(f"Verified: {bundle} ({len(files)} files)")


def _validate_restore_target(target_directory: Path) -> bool:
    if target_directory.is_symlink():
        raise RecoveryBundleError("restore target must not be a symlink")
    if target_directory.exists():
        if not target_directory.is_dir():
            raise RecoveryBundleError(
                f"restore target exists and is not a directory: {target_directory}"
            )
        return True
    return False


def _validate_restore_conflicts(target_directory: Path, files: list[str]) -> None:
    for relative in files:
        relative_path = _safe_relative_path(relative)
        target = target_directory / relative_path
        current = target_directory
        for part in relative_path.parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise RecoveryBundleError(
                    f"restore target contains a symlink: {current}"
                )
            if current.exists() and not current.is_dir():
                raise RecoveryBundleError(
                    f"restore target path is not a directory: {current}"
                )
        if target.exists() or target.is_symlink():
            raise RecoveryBundleError(
                f"restore target already contains: {relative}"
            )


def _populate_staging(
    contents_dir: Path, files: list[str], staging: Path
) -> None:
    for relative in files:
        relative_path = _safe_relative_path(relative)
        source = contents_dir / relative_path
        target = staging / relative_path
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(descriptor, "wb") as output, source.open("rb") as input_file:
            shutil.copyfileobj(input_file, output)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(target, 0o600)


def _publish_staged_file(staged: Path, target: Path, relative: str) -> None:
    try:
        os.link(staged, target)
        return
    except FileExistsError:
        raise RecoveryBundleError(
            f"restore target already contains: {relative}"
        ) from None
    except OSError as error:
        if error.errno not in (
            errno.EPERM,
            errno.EACCES,
            errno.EOPNOTSUPP,
            errno.ENOSYS,
        ):
            raise
    try:
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except FileExistsError:
        raise RecoveryBundleError(
            f"restore target already contains: {relative}"
        ) from None
    try:
        with os.fdopen(descriptor, "wb") as output, staged.open("rb") as input_file:
            shutil.copyfileobj(input_file, output)
            output.flush()
            os.fsync(output.fileno())
    except BaseException as error:
        try:
            target.unlink()
        except OSError:
            raise RecoveryBundleError(
                f"could not remove partial restored file: {relative}"
            ) from error
        raise
    os.chmod(target, 0o600)


def _install_staged_files(
    staging: Path, files: list[str], target_directory: Path
) -> None:
    installed: list[Path] = []
    created_directories: list[Path] = []
    try:
        for relative in files:
            relative_path = _safe_relative_path(relative)
            staged = staging / relative_path
            target = target_directory / relative_path
            current = target_directory
            for part in relative_path.parts[:-1]:
                current = current / part
                if current.is_symlink():
                    raise RecoveryBundleError(
                        f"restore target contains a symlink: {current}"
                    )
                if current.exists():
                    if not current.is_dir():
                        raise RecoveryBundleError(
                            f"restore target path is not a directory: {current}"
                        )
                else:
                    try:
                        os.mkdir(current, 0o700)
                    except FileExistsError:
                        if not current.is_dir() or current.is_symlink():
                            raise RecoveryBundleError(
                                f"restore target path is not a directory: {current}"
                            ) from None
                    else:
                        created_directories.append(current)
            _publish_staged_file(staged, target, relative)
            installed.append(target)
    except BaseException as error:
        rollback_failed = False
        for path in reversed(installed):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                rollback_failed = True
        for directory in reversed(created_directories):
            try:
                directory.rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                rollback_failed = True
        if rollback_failed:
            raise RecoveryBundleError(
                "could not roll back the partial restore; remove partial files"
            ) from error
        raise


def _copy_restored_files(
    contents_dir: Path, files: list[str], target_directory: Path
) -> None:
    target_exists = _validate_restore_target(target_directory)
    if target_exists:
        _validate_restore_conflicts(target_directory, files)
    parent = target_directory.parent
    try:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        raise RecoveryBundleError(
            f"could not create restore target parent: {parent}"
        ) from None
    try:
        staging = Path(
            tempfile.mkdtemp(prefix=".alexandria-recovery-restore-", dir=parent)
        )
    except OSError:
        raise RecoveryBundleError(
            "could not create the temporary restore staging directory"
        ) from None
    staging_to_remove: Path | None = staging
    try:
        try:
            os.chmod(staging, 0o700)
            _populate_staging(contents_dir, files, staging)
            if target_exists:
                _install_staged_files(staging, files, target_directory)
            else:
                if target_directory.is_symlink() or target_directory.exists():
                    raise RecoveryBundleError(
                        f"restore target appeared during restore: {target_directory}"
                    )
                os.rename(staging, target_directory)
                staging_to_remove = None
        except OSError:
            raise RecoveryBundleError(
                "could not restore recovery bundle files"
            ) from None
    finally:
        if staging_to_remove is not None and (
            staging_to_remove.exists() or staging_to_remove.is_symlink()
        ):
            _remove_directory(
                staging_to_remove,
                "could not remove the temporary restore staging directory; "
                "plaintext may remain",
            )


def restore_bundle(bundle: Path, target_directory: Path, passphrase: str) -> None:
    with _workspace() as workspace:
        contents_dir, files = _load_and_validate(bundle, passphrase, workspace)
        _copy_restored_files(contents_dir, files, target_directory)
        print(f"Restored: {target_directory} ({len(files)} files)")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    create_parser = subcommands.add_parser(
        "create", help="create and verify a new encrypted recovery bundle"
    )
    create_parser.add_argument(
        "--source-root",
        type=Path,
        default=ROOT,
        help="repository root holding the Vault, OpenTofu and documentation inputs",
    )
    create_parser.add_argument(
        "--passphrase-fd",
        type=int,
        default=None,
        help="read the passphrase from this file descriptor instead of prompting",
    )
    verify_parser = subcommands.add_parser(
        "verify", help="verify an encrypted recovery bundle without modifying it"
    )
    verify_parser.add_argument("--bundle", type=Path, default=None)
    verify_parser.add_argument("--passphrase-fd", type=int, default=None)
    restore_parser = subcommands.add_parser(
        "restore", help="verify and safely restore an encrypted recovery bundle"
    )
    restore_parser.add_argument("--to", type=Path, required=True)
    restore_parser.add_argument("--bundle", type=Path, default=None)
    restore_parser.add_argument("--passphrase-fd", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        with _signal_as_exception():
            passphrase = _read_passphrase(args.passphrase_fd)
            if args.command == "create":
                create_bundle(Path(args.source_root), passphrase)
            elif args.command == "verify":
                bundle = _resolve_bundle(args)
                verify_bundle(bundle, passphrase)
            elif args.command == "restore":
                bundle = _resolve_bundle(args)
                restore_bundle(bundle, Path(args.to), passphrase)
            else:
                raise RecoveryBundleError(f"unknown command: {args.command}")
    except Interrupted as error:
        print(f"error: {error}", file=sys.stderr)
        return 128 + error.signum
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130
    except RecoveryBundleError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"error: {error.strerror or 'filesystem error'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
