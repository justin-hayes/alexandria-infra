#!/usr/bin/env python3
"""Generate the Talos trial machine configuration and talosconfig from committed patches."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PATCH_DIR = ROOT / "ansible" / "files" / "talos"
COMMON_PATCH = PATCH_DIR / "common.yaml"
CONTROL_PLANE_PATCH = PATCH_DIR / "controlplane.yaml"
WORKER_PATCH = PATCH_DIR / "worker.yaml"

TALOSCTL_VERSION = "1.15.0"
TALOS_VERSION = "v1.15"
KUBERNETES_VERSION = "1.36.8"
TALOS_INSTALLER_IMAGE = (
    "factory.talos.dev/nocloud-installer/"
    "376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba:v1.15.0"
)
CLUSTER_NAME = "talos-trial"
CLUSTER_ENDPOINT = "https://192.168.0.17:6443"
TALOS_ENDPOINT = "192.168.0.17"

OUTPUT_FILES = (
    ("controlplane.yaml", "trial01.yaml"),
    ("worker.yaml", "trial02.yaml"),
    ("talosconfig", "talosconfig"),
)


class TalosConfigError(Exception):
    """A user-facing Talos configuration generation failure."""


def _resolved_output(output: Path) -> Path:
    resolved = output.expanduser().resolve()
    if resolved == ROOT or ROOT in resolved.parents:
        raise TalosConfigError(
            "refusing to write generated Talos configuration inside the repository"
        )
    return resolved


def _run(command: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            command,
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except FileNotFoundError:
        raise TalosConfigError("talosctl was not found on PATH") from None


def _check_talosctl(talosctl: str) -> None:
    result = _run([talosctl, "version", "--client"])
    if result.returncode != 0:
        raise TalosConfigError("could not determine the talosctl version")
    output = result.stdout + result.stderr
    match = re.search(rb"(?m)^\s*Tag:\s*(\S+)\s*$", output)
    if not match:
        raise TalosConfigError("could not determine the talosctl version")
    tag = match.group(1).decode("ascii", "replace")
    if tag.startswith("v"):
        tag = tag[1:]
    if tag != TALOSCTL_VERSION:
        raise TalosConfigError(
            f"talosctl version {tag} is not supported; {TALOSCTL_VERSION} is required"
        )


def _write_secrets(workspace: Path, secret_data: bytes) -> Path:
    path = workspace / "secrets.yaml"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(secret_data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    return path


def _generate(talosctl: str, secret_path: Path, generated_dir: Path) -> None:
    for patch in (COMMON_PATCH, CONTROL_PLANE_PATCH, WORKER_PATCH):
        if not patch.is_file():
            raise TalosConfigError(f"missing Talos patch file: {patch.relative_to(ROOT)}")
    if TALOS_INSTALLER_IMAGE not in COMMON_PATCH.read_text(encoding="utf-8"):
        raise TalosConfigError(
            "the common patch does not use the pinned Talos installer image"
        )
    command = [
        talosctl,
        "gen",
        "config",
        CLUSTER_NAME,
        CLUSTER_ENDPOINT,
        "--with-secrets",
        str(secret_path),
        "--kubernetes-version",
        KUBERNETES_VERSION,
        "--talos-version",
        TALOS_VERSION,
        "--config-patch",
        f"@{COMMON_PATCH}",
        "--config-patch-control-plane",
        f"@{CONTROL_PLANE_PATCH}",
        "--config-patch-worker",
        f"@{WORKER_PATCH}",
        "--output",
        str(generated_dir),
    ]
    result = _run(command)
    if result.returncode != 0:
        raise TalosConfigError(
            f"talosctl gen config failed with exit status {result.returncode}"
        )
    endpoint_command = [
        talosctl,
        "config",
        "endpoint",
        TALOS_ENDPOINT,
        "--context",
        CLUSTER_NAME,
        "--talosconfig",
        str(generated_dir / "talosconfig"),
    ]
    result = _run(endpoint_command)
    if result.returncode != 0:
        raise TalosConfigError(
            "talosctl config endpoint failed with exit status "
            f"{result.returncode}"
        )


def _talosconfig_ca(text: bytes) -> tuple[bytes, ...]:
    return tuple(re.findall(rb"(?m)^[ \t]+ca:[ \t]*(\S+)[ \t]*$", text))


def _talosconfig_endpoints(text: bytes) -> tuple[bytes, ...]:
    match = re.search(
        rb"(?ms)^[ \t]+endpoints:[ \t]*(.*?)(?=^[ \t]+(?:ca|crt|key):)",
        text,
    )
    if not match:
        return ()
    return tuple(re.findall(rb"(?m)^[ \t]*-[ \t]*(\S+)[ \t]*$", match.group(1)))


def _keep_existing_talosconfig(output: Path, generated: bytes) -> bytes:
    """Keep a talosconfig for the same CA so a second run changes nothing.

    talosctl gen config issues a fresh admin client certificate on every run,
    even with the same secrets. The existing file remains valid while its CA
    matches the generated one, so preserve it byte for byte.
    """
    path = output / "talosconfig"
    if path.is_symlink() or not path.is_file():
        return generated
    try:
        existing = path.read_bytes()
    except OSError:
        return generated
    generated_ca = _talosconfig_ca(generated)
    generated_endpoints = _talosconfig_endpoints(generated)
    if (
        generated_ca
        and generated_endpoints
        and existing.startswith(b"context: " + CLUSTER_NAME.encode() + b"\n")
        and _talosconfig_ca(existing) == generated_ca
        and _talosconfig_endpoints(existing) == generated_endpoints
    ):
        return existing
    return generated


def _write_file(output: Path, name: str, data: bytes) -> bool:
    target = output / name
    if target.is_file() and not target.is_symlink():
        try:
            if target.read_bytes() == data:
                if (target.stat().st_mode & 0o777) != 0o600:
                    os.chmod(target, 0o600)
                return False
        except OSError:
            pass
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{name}.", suffix=".tmp", dir=output
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        os.chmod(target, 0o600)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            if temporary.exists() or temporary.is_symlink():
                temporary.unlink()
        except OSError:
            pass
    return True


def _prepare_output(output: Path) -> None:
    if output.exists():
        if not output.is_dir():
            raise TalosConfigError(f"output path is not a directory: {output}")
    else:
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(output, 0o700)


def _cleanup_workspace(workspace: Path, *, strict: bool) -> None:
    cleanup_error: OSError | None = None
    try:
        (workspace / "secrets.yaml").unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        cleanup_error = error
    try:
        shutil.rmtree(workspace)
    except FileNotFoundError:
        pass
    except OSError as error:
        cleanup_error = error
    if strict and cleanup_error is not None:
        raise TalosConfigError(
            "could not remove the temporary Talos configuration workspace"
        ) from cleanup_error


def generate(output: Path) -> None:
    resolved = _resolved_output(output)
    talosctl = shutil.which("talosctl")
    if talosctl is None:
        raise TalosConfigError("talosctl was not found on PATH")
    _check_talosctl(talosctl)

    secret_data = sys.stdin.buffer.read()
    if not secret_data.strip():
        raise TalosConfigError("Talos secrets on standard input are empty")

    _prepare_output(resolved)

    workspace = Path(
        tempfile.mkdtemp(prefix="alexandria-talos-config-", dir=resolved.parent)
    )
    try:
        os.chmod(workspace, 0o700)
        secret_path = _write_secrets(workspace, secret_data)
        generated_dir = workspace / "generated"
        generated_dir.mkdir(mode=0o700)
        _generate(talosctl, secret_path, generated_dir)
        contents = {
            source: (generated_dir / source).read_bytes()
            for source, _ in OUTPUT_FILES
        }
    except BaseException:
        _cleanup_workspace(workspace, strict=False)
        raise
    _cleanup_workspace(workspace, strict=True)

    contents["talosconfig"] = _keep_existing_talosconfig(
        resolved, contents["talosconfig"]
    )
    for source, target_name in OUTPUT_FILES:
        if _write_file(resolved, target_name, contents[source]):
            print(f"wrote {resolved / target_name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the Talos trial machine configuration and talosconfig."
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="directory to write trial01.yaml, trial02.yaml and talosconfig",
    )
    args = parser.parse_args(argv)
    try:
        generate(args.output)
    except TalosConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
