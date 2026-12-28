#!/usr/bin/env python3
"""Generate the Talos machine configuration and talosconfig from committed patches.

The Node list and the Talos and Kubernetes versions come from
ansible/group_vars/all/vars.yml.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
PATCH_DIR = ROOT / "ansible" / "files" / "talos"
COMMON_PATCH = PATCH_DIR / "common.yaml"
CONTROL_PLANE_PATCH = PATCH_DIR / "controlplane.yaml"
VARS_FILE = ROOT / "ansible" / "group_vars" / "all" / "vars.yml"

# The Image Factory schematic; talos_version supplies the tag.
TALOS_INSTALLER_REPOSITORY = (
    "factory.talos.dev/nocloud-installer/"
    "376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba"
)
CLUSTER_NAME = "alexandria"


@dataclass(frozen=True)
class Settings:
    talos_version: str
    kubernetes_version: str
    nodes: tuple[tuple[str, str], ...]
    control_plane_address: str


class TalosConfigError(Exception):
    """A user-facing Talos configuration generation failure."""


def _resolved_output(output: Path) -> Path:
    resolved = output.expanduser().resolve()
    if resolved == ROOT or ROOT in resolved.parents:
        raise TalosConfigError(
            "refusing to write generated Talos configuration inside the repository"
        )
    return resolved


def _load_settings() -> Settings:
    try:
        variables = yaml.safe_load(VARS_FILE.read_text(encoding="utf-8"))
        nodes = variables["talos_nodes"]
        return Settings(
            talos_version=str(variables["talos_version"]),
            kubernetes_version=str(variables["kubernetes_version"]),
            nodes=tuple((node["name"], node["role"]) for node in nodes),
            control_plane_address=next(
                node["address"] for node in nodes if node["role"] == "controlplane"
            ),
        )
    except (OSError, yaml.YAMLError, KeyError, TypeError, StopIteration):
        raise TalosConfigError(
            f"could not read the Talos settings from {VARS_FILE.relative_to(ROOT)}"
        ) from None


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


def _check_talosctl(talosctl: str, required: str) -> None:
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
    if tag != required:
        raise TalosConfigError(
            f"talosctl version {tag} is not supported; {required} is required"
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


def _talosctl(step: str, command: list[str]) -> None:
    result = _run(command)
    if result.returncode != 0:
        raise TalosConfigError(
            f"talosctl {step} failed with exit status {result.returncode}"
        )


def _generate(
    talosctl: str, settings: Settings, secret_path: Path, generated_dir: Path
) -> None:
    for patch in (COMMON_PATCH, CONTROL_PLANE_PATCH):
        if not patch.is_file():
            raise TalosConfigError(f"missing Talos patch file: {patch.relative_to(ROOT)}")
    installer = f"{TALOS_INSTALLER_REPOSITORY}:v{settings.talos_version}"
    if installer not in COMMON_PATCH.read_text(encoding="utf-8"):
        raise TalosConfigError(
            "the common patch does not use the pinned Talos installer image"
        )
    major_minor = ".".join(settings.talos_version.split(".")[:2])
    _talosctl(
        "gen config",
        [
            talosctl,
            "gen",
            "config",
            CLUSTER_NAME,
            f"https://{settings.control_plane_address}:6443",
            "--with-secrets",
            str(secret_path),
            "--kubernetes-version",
            settings.kubernetes_version,
            "--talos-version",
            f"v{major_minor}",
            "--config-patch",
            f"@{COMMON_PATCH}",
            "--config-patch-control-plane",
            f"@{CONTROL_PLANE_PATCH}",
            "--output",
            str(generated_dir),
        ],
    )
    _talosctl(
        "config endpoint",
        [
            talosctl,
            "config",
            "endpoint",
            settings.control_plane_address,
            "--context",
            CLUSTER_NAME,
            "--talosconfig",
            str(generated_dir / "talosconfig"),
        ],
    )


def _name_nodes(talosctl: str, settings: Settings, generated_dir: Path) -> None:
    """Write <name>.yaml per Node: its role's configuration plus its hostname."""
    for name, role in settings.nodes:
        source = "controlplane" if role == "controlplane" else "worker"
        hostname_patch = generated_dir / f"{name}.hostname.yaml"
        hostname_patch.write_text(
            "apiVersion: v1alpha1\nkind: HostnameConfig\n"
            f"auto: off\nhostname: {name}\n",
            encoding="utf-8",
        )
        _talosctl(
            "machineconfig patch",
            [
                talosctl,
                "machineconfig",
                "patch",
                str(generated_dir / f"{source}.yaml"),
                "--patch",
                f"@{hostname_patch}",
                "--output",
                str(generated_dir / f"{name}.yaml"),
            ],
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
    settings = _load_settings()
    talosctl = shutil.which("talosctl")
    if talosctl is None:
        raise TalosConfigError("talosctl was not found on PATH")
    _check_talosctl(talosctl, settings.talos_version)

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
        _generate(talosctl, settings, secret_path, generated_dir)
        _name_nodes(talosctl, settings, generated_dir)
        output_names = [f"{name}.yaml" for name, _ in settings.nodes]
        output_names.append("talosconfig")
        contents = {
            name: (generated_dir / name).read_bytes() for name in output_names
        }
    except BaseException:
        _cleanup_workspace(workspace, strict=False)
        raise
    _cleanup_workspace(workspace, strict=True)

    contents["talosconfig"] = _keep_existing_talosconfig(
        resolved, contents["talosconfig"]
    )
    for name in output_names:
        if _write_file(resolved, name, contents[name]):
            print(f"wrote {resolved / name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the Talos machine configuration and talosconfig."
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="directory to write one <node>.yaml per Node and talosconfig",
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
