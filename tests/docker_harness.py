"""Reusable disposable-container harness for Standalone VM and database tests.

The helper starts a privileged Debian 13 container running systemd on a
dedicated Docker bridge network, runs repository playbooks against it over SSH, as
in production, and cleans up every resource it
creates, including after a failure.

Public API
==========

``require_docker()``
    Check that the Docker CLI and daemon are usable. Outside CI this raises
    ``unittest.SkipTest`` with a clear message; when the ``CI`` environment
    variable is present (even if empty) it raises ``RuntimeError`` instead so
    CI fails. A timed-out ``docker info`` is treated like any other unavailable
    daemon.

``ProvisionedImage(source=..., tag=..., label=..., setup=...)``
    Build and remove one reusable fixture image by booting a container from
    ``source`` and running ``setup(harness, server)`` before commit. Package
    generated SSH host keys and the machine id are cleared before commit so
    clones boot with fresh values. Tag ownership and failed-inspect handling
    follow ``ServerImage``.

``ServerImage(label=None, base_image="debian:trixie",
prebake_object_store=False)``
    Build and remove one derived image (``.name``) with ``systemd``,
    ``systemd-sysv``, ``udev``, ``python3``, ``sudo``, ``openssh-server`` and
    ``util-linux``, and with shortened systemd default start and device
    timeouts. With ``prebake_object_store=True`` it also installs the
    object-store playbook base packages and the pinned Garage binary after
    verifying its SHA-256 during the build. Use it as a context manager or
    call ``build()`` and ``close()``. Share one image across test
    classes/methods with ``unittest.TestCase.addClassCleanup(image.close)``.
    An existing tag with this image's name is never overwritten or removed,
    and a base image that already existed is never removed. SSH host keys are
    removed before commit and generated fresh when a container first boots.

``DockerHarness(label=None, image=None, work_dir=None, subnet=None,
hostname="standalone-vm", repo_root=None)``
    Context manager owning one unique run id, scratch directory, Docker bridge
    network, ``/srv`` volume, containers and loop devices. Every resource it
    creates carries a per-run label and is only created when no resource with
    that name exists; cleanup only removes resources proven by that run label
    to belong to this harness. The network is
    created on entry from the first free ``/24`` of ``172.31.0.0/16``. Read
    ``subnet``, ``server_address``, ``client_address``, ``gateway_address`` or
    ``address(host)`` from the entered harness; never hard-code an address. If ``image`` is omitted the harness builds and removes its
    own ``ServerImage``. ``lan_cidr`` defaults to the network subnet and is
    passed to playbooks as an extra-vars override.

    Methods:
    - ``start_server(name="server", address=None, image=None, extra_args=())``
      starts the privileged systemd container (``--privileged``,
      ``--cgroupns=private``, tmpfs on ``/run`` and ``/run/lock``, host ``/dev``
      mounted, volume on ``/srv``), waits for systemd and sshd on port 22, and
      returns the container name.
    - ``start_client(name="client", address=None, image=None, extra_args=())``
      starts a non-privileged client container on the same network with a fixed
      address (defaults to the next free address from ``client_address``).
    - ``exec_in(container, command, check=True, timeout=120, input=None,
      env=None)`` runs ``command`` in a container and returns the
      ``subprocess.CompletedProcess``.
    - ``exec_detached(container, command)`` starts a background process in a
      container.
    - ``start_nfs_share(server="server")`` starts the kernel NFS server inside
      the server container, stores the share in ``NFS_SHARE_DIRECTORY`` (on the
      non-overlay ``/srv`` Docker volume), and returns ``(server_address,
      NFS_EXPORT_PATH)`` for playbook backup-share variables. The kernel server
      is required: the Linux 7.0 client asks for directory delegations, and
      NFS-Ganesha 6.5 answers in a way that makes directory access fail with
      ``Remote I/O error``.
    - ``stop_nfs_share(server="server", mount_paths=None)`` unmounts each mount
      path (default ``/srv/pgbackrest`` and ``/srv/garage-backup``) if mounted
      and disables/stops the NFS server so the next container boot has no
      backup share. Call it before ``restart_container`` or ``stop_container``;
      both refuse a container that still holds an NFS mount or detached
      superblock.
    - ``restart_container(container, timeout=120)`` and
      ``stop_container(container, timeout=120)`` refuse a container this
      harness did not create, and one that still holds an NFS mount (type
      ``nfs`` or ``nfs4`` in ``/proc/1/mountinfo``) or an NFS superblock still
      in use under ``/sys/fs/nfs/*:*``, naming what remains and directing the
      caller to ``stop_nfs_share`` first. Otherwise they run ``docker restart``
      or ``docker stop`` and raise ``RuntimeError`` when it fails.
    - ``run_playbook(playbook, groups=None, extra_vars=None, limit=None,
      timeout=600, extra_env=None, verbosity=0, remote_user="root")`` writes a
      temporary inventory with ``ansible_user=remote_user``, authorizes this
      harness's throwaway SSH key for every user of the hosts, includes
      ``ansible/group_vars/all/vars.yml`` and (when present)
      ``ansible/group_vars/database.yml`` and
      ``ansible/group_vars/object_store.yml`` as extra variables, then applies
      ``extra_vars`` overrides (including ``lan_cidr``) after them. By default
      the server is placed in ``standalone`` and limited to that host; later
      database tests can pass ``groups={"standalone": [server], "database":
      [server]}``. ``verbosity`` adds ``-v`` flags to the ansible-playbook
      invocation. Returns ``PlaybookResult`` with the play recap parsed.
    - ``attach_loop_disk(size_gib=None, size_bytes=None, name="disk")`` creates
      a sparse backing file in ``work_dir``, attaches it with ``losetup`` (using
      passwordless sudo when not root), and returns a ``LoopDisk`` whose device
      is visible in the container through the host ``/dev`` mount.
    - ``detach_loop_disk(disk)`` detaches only the tracked loop device and
      removes its backing file.
    - ``wait_for_local_port(container, port, timeout=30.0)`` and
      ``tcp_connect(container, host, port, timeout=2.0)`` wait for a listener
      inside a container and test a TCP connection from it.
    - ``remaining_resources()`` lists labeled containers, networks, volumes,
      tracked images, loop devices and the work directory still present for
      this harness; it is also used after ``with`` exits to verify cleanup.
    - ``cleanup()`` releases NFS mounts and the NFS server, then removes
      containers, loop devices, networks, volumes, an owned image and the
      temporary directory in that order. It is idempotent, attempts every step
      even when one fails, and can be called again to retry.

PlaybookResult exposes ``returncode``, ``stdout``, ``stderr``, ``recap`` and
summed ``ok``/``changed``/``failed``/``unreachable`` counts, plus
``diagnostics()``.

``HttpStub(harness, host=None)``
    Context manager running a stdlib HTTP server in the test process, bound to
    the harness bridge gateway (``harness.gateway_address``) so containers on
    the harness network can reach it. ``base_url`` is
    ``http://<gateway>:<port>``; ``requests`` records ``StubRequest`` entries
    with method, path, headers and body; ``clear()`` and ``take()`` reset or
    drain the recorded requests.
"""

from __future__ import annotations

import fcntl
import http.server
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
# Each harness takes the first free /24 of this range, so a network left behind by
# one run can never make the next one fail with an overlapping address pool.
SUBNET_POOL = "172.31.0.0/16"
_SERVER_HOST = 10
_CLIENT_HOST = 20
BASE_IMAGE = "debian:trixie"
SERVER_PACKAGES = (
    "systemd",
    "systemd-sysv",
    "udev",
    "python3",
    "sudo",
    "openssh-server",
    "util-linux",
    "nfs-common",
    "nfs-kernel-server",
)
# Mirrors the base packages installed by ansible/playbooks/object-store.yml and
# the pinned Garage binary in ansible/group_vars/object_store.yml.
OBJECT_STORE_PACKAGES = (
    "acl",
    "ca-certificates",
    "e2fsprogs",
    "iproute2",
    "nfs-common",
    "openssl",
    "python3-boto3",
    "rclone",
    "restic",
)
OBJECT_STORE_GARAGE_VERSION = "2.6.0"
OBJECT_STORE_GARAGE_DOWNLOAD_URL = (
    "https://garagehq.deuxfleurs.fr/_releases/v2.6.0/x86_64-unknown-linux-musl/garage"
)
OBJECT_STORE_GARAGE_SHA256 = "c270bd65431ca32f0b0d5df23bab71e3b64a08517fdf9037968f146ed17c51c7"
OBJECT_STORE_GARAGE_BINARY = "/usr/local/bin/garage"
# The kernel NFS server exports NFS_EXPORT_ROOT as the NFSv4 root (fsid=0): the
# container's own "/" is overlayfs, which nfsd cannot export as a pseudo-root.
# Clients therefore mount NFS_EXPORT_PATH, stored at NFS_SHARE_DIRECTORY.
NFS_EXPORT_ROOT = "/srv/nfs-export"
NFS_EXPORT_PATH = "/nfs-share"
NFS_SHARE_DIRECTORY = NFS_EXPORT_ROOT + NFS_EXPORT_PATH
_NFS_SERVER_CONFIG = """\
[nfsd]
threads=4
vers3=n
grace-time=10
lease-time=10
"""
# Tests boot the server with its backup share or data disk deliberately missing.
# The systemd defaults would wait 90 seconds for each before finishing the boot.
_SYSTEMD_TIMEOUT_CONFIG = (
    r"[Manager]\nDefaultDeviceTimeoutSec=10s\nDefaultTimeoutStartSec=20s\nShowStatus=no\n"
)
# The servers share the host's /dev, so login prompts and boot messages would appear on
# the host's own console. Servers running side by side then fight over its terminals,
# and the kernel spends its time redrawing the screen.
_CONSOLE_UNITS = "getty.target getty@.service serial-getty@.service console-getty.service getty-static.service"
_NFS_EXPORTS = f"{NFS_EXPORT_ROOT} *(rw,sync,no_subtree_check,no_root_squash,insecure,fsid=0)\n"
# Runs inside a container that is about to be killed. A process that exits while
# it holds a hard NFS mount whose server is gone waits for that server forever,
# and Docker then cannot remove the container. So unmount while the server still
# runs; if that fails, abort the outstanding requests, and as a last resort shut
# the NFS client down. Stop nfsd last: its kernel threads outlive the container.
# Mount and superblock discovery is shared with the restart/stop guard; the
# mountinfo path differs on purpose because teardown inspects its own namespace
# while the guard inspects PID 1.
_NFS_DISCOVERY_SCRIPT = """\
from pathlib import Path

def nfs_mounts(path):
    found = []
    for line in Path(path).read_text().splitlines():
        left, _, right = line.partition(" - ")
        if right.split()[0] in ("nfs", "nfs4"):
            found.append(left.split()[4])
    return found

def nfs_superblocks():
    # One MAJOR:MINOR directory per NFS superblock of this network namespace.
    # It also lists mounts already detached from the tree but still in use.
    return sorted(
        entry.as_posix()
        for entry in Path("/sys/fs/nfs").glob("*:*")
        if entry.is_dir()
    )

"""
_NFS_TEARDOWN_SCRIPT = (
    "import os, signal, subprocess, sys\n\n"
    + _NFS_DISCOVERY_SCRIPT
    + """\
def mounts():
    return nfs_mounts("/proc/self/mountinfo")

def run(*command, timeout):
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        return process.wait(timeout=timeout) == 0
    except subprocess.TimeoutExpired:
        process.kill()  # do not wait: it may be blocked in the kernel
        return False

def kill_holders(targets):
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) in (1, os.getpid()):
            continue
        links = [entry / "cwd", entry / "root"]
        try:
            links += (entry / "fd").iterdir()
        except OSError:
            pass
        for link in links:
            try:
                path = os.readlink(link)
            except OSError:
                continue
            if any(path == target or path.startswith(target + "/") for target in targets):
                try:
                    os.kill(int(entry.name), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                break

def client_controls():
    controls = [Path(block) / "shutdown" for block in nfs_superblocks()]
    return [control for control in controls if control.exists()]

clean = all([run("umount", target, timeout=10) for target in reversed(mounts())])
if not clean or mounts() or client_controls():
    for _ in range(3):
        targets = mounts()
        kill_holders(targets)
        for target in reversed(targets):
            run("umount", "-i", "-c", "-f", target, timeout=5)
        if not mounts() and not client_controls():
            break
    for control in client_controls():
        try:
            control.write_text("1")
        except OSError:
            pass
    for target in reversed(mounts()):
        run("umount", "-i", "-c", "-l", target, timeout=5)

threads = Path("/proc/fs/nfsd/threads")
if threads.exists():
    run("systemctl", "stop", "nfs-server.service", timeout=20)
if threads.exists() and int(threads.read_text()):
    threads.write_text("0")
if mounts():
    sys.exit("NFS mounts remain: " + ", ".join(mounts()))
"""
)
# Reports any NFS mount or detached superblock still held by a container.
# restart_container and stop_container refuse while either exists, because
# restarting or stopping can wedge the container so Docker can no longer remove
# it. The probe never unmounts: a test chooses when its share goes away.
_NFS_MOUNT_PROBE_SCRIPT = (
    "import json\n\n"
    + _NFS_DISCOVERY_SCRIPT
    + """\
print(json.dumps({
    "mounts": nfs_mounts("/proc/1/mountinfo"),
    "superblocks": nfs_superblocks(),
}))
"""
)
# The harness writes its throwaway public key here. It is outside the users' home
# directories, so it works for any remote user and leaves no trace in them.
_SSH_AUTHORIZED_KEYS = "/etc/ssh/harness_authorized_keys"
LABEL_KEY = "alexandria.harness"
RUN_LABEL_KEY = "alexandria.harness.run"
_BUILD_LABEL_KEY = "alexandria.harness.build"
_REMOVE_TIMEOUT = 60.0
_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_RECAP_RE = re.compile(
    r"^(?P<host>[^\s:]+)\s*:\s*"
    r"ok=(?P<ok>\d+)\s+changed=(?P<changed>\d+)\s+"
    r"unreachable=(?P<unreachable>\d+)\s+failed=(?P<failed>\d+)\s+"
    r"skipped=(?P<skipped>\d+)\s+rescued=(?P<rescued>\d+)\s+"
    r"ignored=(?P<ignored>\d+)\s*$",
    re.MULTILINE,
)
_CONNECT_SCRIPT = """\
import socket, sys
sock = socket.socket()
sock.settimeout(float(sys.argv[3]))
try:
    sock.connect((sys.argv[1], int(sys.argv[2])))
except OSError:
    raise SystemExit(1)
finally:
    sock.close()
"""
_WAIT_CONNECT_SCRIPT = """\
import socket, sys, time
host, port, timeout = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
deadline = time.monotonic() + timeout
while True:
    sock = socket.socket()
    sock.settimeout(0.5)
    try:
        sock.connect((host, port))
    except OSError:
        sock.close()
        if time.monotonic() >= deadline:
            raise SystemExit(1)
        time.sleep(0.2)
        continue
    sock.close()
    raise SystemExit(0)
"""


def _tail(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def _redact(text: str, secrets: Sequence[str] = ()) -> str:
    for secret in sorted({str(value) for value in secrets if value}, key=len, reverse=True):
        text = text.replace(secret, "[redacted]")
    return text


def _redact_stream(value: bytes | str | None, secrets: Sequence[str]) -> bytes | str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        for secret in sorted({str(item) for item in secrets if item}, key=len, reverse=True):
            value = value.replace(secret.encode(), b"[redacted]")
        return value
    return _redact(value, secrets)


def _run(
    command: Sequence[object],
    *,
    input: str | None = None,
    timeout: float | None = None,
    check: bool = False,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    secrets: Sequence[str] = (),
) -> subprocess.CompletedProcess[str]:
    rendered = [str(part) for part in command]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
        "cwd": cwd,
        "env": env,
    }
    if input is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = input
    try:
        result = subprocess.run(rendered, **kwargs)
    except subprocess.TimeoutExpired as error:
        sanitized = [_redact(part, secrets) for part in rendered] if secrets else rendered
        raise subprocess.TimeoutExpired(
            sanitized,
            error.timeout,
            output=_redact_stream(error.output, secrets),
            stderr=_redact_stream(error.stderr, secrets),
        ) from None
    if check and result.returncode != 0:
        raise RuntimeError(
            f"command failed ({result.returncode}): {_redact(' '.join(rendered), secrets)}\n"
            f"{_tail(_redact(result.stdout or '', secrets))}\n"
            f"{_tail(_redact(result.stderr or '', secrets))}"
        )
    return result


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return _tail((result.stdout or "") + ("\n" if result.stdout and result.stderr else "") + (result.stderr or ""))


def _validate_label(label: str) -> None:
    if not _LABEL_RE.match(label):
        raise ValueError(f"invalid harness label {label!r}; use lowercase letters, digits, '.', '_' or '-'")


def _image_exists(name: str) -> bool:
    result = _run(["docker", "image", "inspect", name], timeout=60)
    return result.returncode == 0


def _image_id(name: str) -> str | None:
    """Return the image id, None only when Docker proves the tag is absent."""
    result = _run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", name],
        timeout=60,
    )
    if result.returncode != 0:
        detail = _output(result)
        if re.search(r"no such image|no such|not found", detail, re.IGNORECASE):
            return None
        raise RuntimeError(f"could not inspect Docker image {name!r}: {detail}")
    value = result.stdout.strip()
    if not value:
        raise RuntimeError(f"could not inspect Docker image {name!r}: empty image id")
    return value


def _resource_labels(kind: str, name: str) -> dict[str, str] | None:
    """Return a container/network/volume's labels, or None when it is absent."""
    if kind == "container":
        command = ["docker", "container", "inspect", "--format", "{{json .Config.Labels}}", name]
    elif kind == "network":
        command = ["docker", "network", "inspect", "--format", "{{json .Labels}}", name]
    elif kind == "volume":
        command = ["docker", "volume", "inspect", "--format", "{{json .Labels}}", name]
    else:
        raise ValueError(f"unknown Docker resource kind {kind!r}")
    result = _run(command, timeout=30)
    if result.returncode != 0:
        return None
    text = result.stdout.strip()
    if not text or text == "null":
        return {}
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _label_args(*labels: tuple[str, str]) -> list[str]:
    args: list[str] = []
    for key, value in labels:
        args.extend(["--label", f"{key}={value}"])
    return args


def require_docker() -> None:
    """Require Docker; skip locally when unavailable and fail when ``CI`` is set."""
    reason: str | None = None
    docker = shutil.which("docker")
    if docker is None:
        reason = "the docker CLI is not on PATH"
    else:
        try:
            result = _run([docker, "info"], timeout=60)
        except subprocess.TimeoutExpired:
            reason = "docker info timed out after 60s"
        except OSError as error:
            reason = f"docker info could not run: {error}"
        else:
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip().splitlines()
                reason = "docker info failed" + (f": {detail[-1]}" if detail else "")
    if reason is None:
        return
    message = f"Docker is unavailable ({reason})"
    if "CI" in os.environ:
        raise RuntimeError(
            f"{message}; Docker is required in CI so the container harness tests cannot be skipped"
        )
    raise unittest.SkipTest(f"{message}; skipping container harness tests")


def _docker_remove(kind: str, name: str, *command: str) -> None:
    """Remove a Docker resource, retrying while the daemon still holds it."""
    deadline = time.monotonic() + _REMOVE_TIMEOUT
    while True:
        try:
            result = _run(["docker", *command, name], timeout=60)
        except subprocess.TimeoutExpired:
            detail = "docker did not answer within 60s"
        else:
            detail = _output(result)
            if result.returncode == 0 or re.search("no such|not found", detail, re.IGNORECASE):
                return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"remove {kind} {name}: {detail}")
        time.sleep(1.0)


def _remove_owned_image(tag: str, owned_id: str | None) -> bool:
    """Remove ``tag`` only when it still points at ``owned_id``.

    Returns True when the tag is proven absent after the call and False when it
    points at another image and was left alone. An inspect failure raises instead
    of treating the tag as absent.
    """
    if owned_id is None:
        raise RuntimeError(f"no built image id recorded for {tag!r}; refusing to remove it")
    current = _image_id(tag)
    if current is None:
        return True
    if current != owned_id:
        return False
    _docker_remove("image", tag, "image", "rm")
    return True


def _networks_in_use() -> list[ipaddress.IPv4Network]:
    """List the IPv4 networks of Docker and of the host's routes."""
    listed = _run(["docker", "network", "ls", "-q"], timeout=30, check=True).stdout.split()
    text = ""
    for network in listed:  # one at a time: another run may remove its own meanwhile
        text += _run(
            ["docker", "network", "inspect", "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", network],
            timeout=30,
        ).stdout
    if shutil.which("ip"):
        routes = _run(["ip", "-4", "route", "show", "table", "all"], timeout=30).stdout
        text += " ".join(re.findall(r"^(?:\w+ )?(\d[\d./]+)", routes, re.MULTILINE))
    return [
        ipaddress.IPv4Network(item, strict=False)
        for item in re.findall(r"\b\d+\.\d+\.\d+\.\d+(?:/\d+)?", text)
    ]


class ServerImage:
    """Build and remove one derived Debian 13 image for the harness containers."""

    def __init__(
        self,
        *,
        label: str | None = None,
        base_image: str = BASE_IMAGE,
        prebake_object_store: bool = False,
    ) -> None:
        self.label = label or f"ai-image-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        _validate_label(self.label)
        self.base_image = base_image
        self.prebake_object_store = prebake_object_store
        self.name = f"{self.label}:server"
        self._build_id = uuid.uuid4().hex
        self._build_container = f"{self.label}-build"
        self._pulled_base = False
        self._built = False
        self._built_image_id: str | None = None

    def _build_container_owned(self) -> bool:
        labels = _resource_labels("container", self._build_container)
        return bool(labels and labels.get(_BUILD_LABEL_KEY) == self._build_id)

    def build(self) -> str:
        if self._built:
            return self.name
        require_docker()
        if _image_id(self.name) is not None:
            raise RuntimeError(
                f"Docker image tag {self.name!r} already exists; refusing to overwrite or remove it"
            )
        if _resource_labels("container", self._build_container) is not None:
            raise RuntimeError(
                f"build container {self._build_container!r} already exists; refusing to reuse or remove it"
            )
        if _image_id(self.base_image) is None:
            pull = _run(["docker", "pull", self.base_image], timeout=900)
            if pull.returncode != 0:
                raise RuntimeError(
                    f"failed to pull {self.base_image}:\n{_output(pull)}"
                )
            self._pulled_base = True
        packages = list(SERVER_PACKAGES)
        if self.prebake_object_store:
            packages.extend(
                package for package in OBJECT_STORE_PACKAGES if package not in packages
            )
        install = (
            "set -eu; export DEBIAN_FRONTEND=noninteractive; "
            "apt-get update -qq; "
            "apt-get install -y -qq --no-install-recommends "
            + " ".join(packages)
            + "; rm -rf /var/lib/apt/lists/*; "
            "rm -f /etc/systemd/system/multi-user.target.wants/nfs-server.service "
            "/etc/systemd/system/multi-user.target.wants/rpcbind.service; "
            "mkdir -p /etc/systemd/system.conf.d; "
            f"printf '{_SYSTEMD_TIMEOUT_CONFIG}' > /etc/systemd/system.conf.d/harness-timeouts.conf; "
            f"for unit in {_CONSOLE_UNITS}; do "
            "ln -sf /dev/null /etc/systemd/system/$unit; done; "
            "rm -f /etc/ssh/ssh_host_*; "
            f"echo 'AuthorizedKeysFile {_SSH_AUTHORIZED_KEYS}' "
            "> /etc/ssh/sshd_config.d/harness.conf; "
            "mkdir -p /etc/systemd/system/ssh.service.wants; "
            "printf '%s\\n' "
            "'[Unit]' "
            "'Description=Generate SSH host keys on first boot' "
            "'Before=ssh.service' "
            "'[Service]' "
            "'Type=oneshot' "
            "'ExecStart=/usr/bin/ssh-keygen -A' "
            "'RemainAfterExit=yes' "
            "> /etc/systemd/system/sshd-host-keys.service; "
            "ln -sf ../sshd-host-keys.service "
            "/etc/systemd/system/ssh.service.wants/sshd-host-keys.service"
        )
        if self.prebake_object_store:
            install += (
                "; python3 -c '\n"
                "import hashlib, sys, urllib.request\n"
                "data = urllib.request.urlopen(sys.argv[1], timeout=120).read()\n"
                "actual = hashlib.sha256(data).hexdigest()\n"
                "if actual != sys.argv[2]:\n"
                '    raise SystemExit("Garage checksum mismatch: " + actual)\n'
                'with open("/tmp/garage", "wb") as binary:\n'
                "    binary.write(data)\n"
                f"' '{OBJECT_STORE_GARAGE_DOWNLOAD_URL}' '{OBJECT_STORE_GARAGE_SHA256}'; "
                "install -m 0755 -o root -g root /tmp/garage "
                f"{OBJECT_STORE_GARAGE_BINARY}; "
                "rm -f /tmp/garage"
            )
        committed = False
        committed_id: str | None = None
        try:
            result = _run(
                [
                    "docker",
                    "run",
                    "--name",
                    self._build_container,
                    *_label_args(
                        (LABEL_KEY, self.label),
                        (_BUILD_LABEL_KEY, self._build_id),
                    ),
                    self.base_image,
                    "sh",
                    "-c",
                    install,
                ],
                timeout=900,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"failed to build the server image from {self.base_image}:\n{_output(result)}"
                )
            if _image_id(self.name) is not None:
                raise RuntimeError(
                    f"Docker image tag {self.name!r} appeared during the build; refusing to overwrite it"
                )
            commit = _run(
                ["docker", "commit", self._build_container, self.name],
                timeout=120,
            )
            if commit.returncode != 0:
                raise RuntimeError(
                    f"failed to commit the server image {self.name}:\n{_output(commit)}"
                )
            committed = True
            image_id = _image_id(self.name)
            if image_id is None:
                raise RuntimeError(f"failed to inspect the new server image {self.name}")
            committed_id = image_id
            self._built = True
            self._built_image_id = image_id
            return self.name
        except Exception:
            if committed and committed_id is not None:
                try:
                    _remove_owned_image(self.name, committed_id)
                except RuntimeError:
                    pass
            raise
        finally:
            if self._build_container_owned():
                _run(["docker", "rm", "-f", self._build_container], timeout=60)

    def __enter__(self) -> "ServerImage":
        self.build()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        errors: list[str] = []
        if self._built:
            try:
                removed = _remove_owned_image(self.name, self._built_image_id)
            except RuntimeError as error:
                errors.append(str(error))
            else:
                if removed:
                    self._built = False
                else:
                    errors.append(
                        f"image tag {self.name!r} no longer points at this build; refusing to remove it"
                    )
                    self._built = False
        if self._pulled_base:
            try:
                result = _run(["docker", "image", "rm", self.base_image], timeout=120)
                detail = _output(result)
                if result.returncode != 0 and not re.search(
                    "no such|not found|image is being used|conflict|in use",
                    detail,
                    re.IGNORECASE,
                ):
                    try:
                        _docker_remove("pulled base image", self.base_image, "image", "rm")
                    except RuntimeError as error:
                        errors.append(str(error))
                        raise
                self._pulled_base = False
            except RuntimeError as error:
                if str(error) not in errors:
                    errors.append(str(error))
        if errors:
            raise RuntimeError("failed to clean up the server image: " + "; ".join(errors))


class ProvisionedImage:
    """Build and remove one reusable fixture image from a provisioned container.

    Tag ownership follows ``ServerImage``: an existing tag is never overwritten
    or removed, the built image id is recorded, and cleanup removes the tag only
    while it still points at that id. Package-generated SSH host keys and the
    machine id are cleared before commit so every clone boots with fresh values.
    """

    def __init__(
        self,
        *,
        source: str,
        tag: str | None = None,
        label: str | None = None,
        setup: Callable[[Any, str], Any] | None = None,
    ) -> None:
        self.source = source
        self.label = label or f"{source.split(':', 1)[0]}-fixture"
        _validate_label(self.label)
        self.name = tag or f"{source.split(':', 1)[0]}:fixture"
        self._setup = setup
        self.build_result: Any = None
        self._built = False
        self._built_image_id: str | None = None

    def build(self) -> str:
        if self._built:
            return self.name
        require_docker()
        if _image_id(self.name) is not None:
            raise RuntimeError(
                f"Docker image tag {self.name!r} already exists; refusing to overwrite or remove it"
            )
        if _image_id(self.source) is None:
            raise RuntimeError(f"source Docker image {self.source!r} does not exist")
        committed = False
        committed_id: str | None = None
        try:
            with DockerHarness(
                label=f"{self.label}-build", image=self.source
            ) as harness:
                server = harness.start_server()
                if self._setup is not None:
                    self.build_result = self._setup(harness, server)
                harness.exec_in(
                    server,
                    [
                        "sh",
                        "-c",
                        "rm -f /etc/ssh/ssh_host_*; "
                        "rm -f /etc/machine-id && touch /etc/machine-id",
                    ],
                    timeout=60,
                )
                if _image_id(self.name) is not None:
                    raise RuntimeError(
                        f"Docker image tag {self.name!r} appeared during the build; "
                        "refusing to overwrite it"
                    )
                commit = _run(
                    ["docker", "commit", server, self.name],
                    timeout=120,
                )
                if commit.returncode != 0:
                    raise RuntimeError(
                        f"failed to commit fixture image {self.name!r}: {_output(commit)}"
                    )
                committed = True
                image_id = _image_id(self.name)
                if image_id is None:
                    raise RuntimeError(f"failed to inspect fixture image {self.name!r}")
                committed_id = image_id
            self._built = True
            self._built_image_id = committed_id
            return self.name
        except Exception:
            if committed and committed_id is not None:
                try:
                    _remove_owned_image(self.name, committed_id)
                except RuntimeError:
                    pass
            raise

    def __enter__(self) -> "ProvisionedImage":
        self.build()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        if not self._built:
            return
        removed = _remove_owned_image(self.name, self._built_image_id)
        self._built = False
        if not removed:
            raise RuntimeError(
                f"image tag {self.name!r} no longer points at this build; refusing to remove it"
            )


def _parse_loops(text: str) -> dict[str, str]:
    loops: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if parts and parts[0].startswith("/dev/"):
            loops[parts[0]] = parts[1].strip() if len(parts) > 1 else ""
    return loops


@dataclass
class LoopDisk:
    path: Path
    device: str
    size_bytes: int


@dataclass
class PlaybookResult:
    returncode: int
    stdout: str
    stderr: str
    recap: dict[str, dict[str, int]] = field(default_factory=dict)

    def _sum(self, key: str) -> int:
        return sum(counts.get(key, 0) for counts in self.recap.values())

    @property
    def ok(self) -> int:
        return self._sum("ok")

    @property
    def changed(self) -> int:
        return self._sum("changed")

    @property
    def failed(self) -> int:
        return self._sum("failed")

    @property
    def unreachable(self) -> int:
        return self._sum("unreachable")

    def diagnostics(self) -> str:
        return (
            f"ansible-playbook exited {self.returncode}\n"
            f"--- stdout ---\n{self.stdout}\n"
            f"--- stderr ---\n{self.stderr}"
        )


def _parse_recap(stdout: str) -> dict[str, dict[str, int]]:
    recap: dict[str, dict[str, int]] = {}
    for match in _RECAP_RE.finditer(stdout):
        recap[match.group("host")] = {
            key: int(match.group(key))
            for key in ("ok", "changed", "unreachable", "failed", "skipped", "rescued", "ignored")
        }
    return recap


def _losetup_prefix() -> list[str]:
    if os.geteuid() == 0:
        return []
    if shutil.which("sudo"):
        probe = _run(["sudo", "-n", "losetup", "--version"], timeout=15)
        if probe.returncode == 0:
            return ["sudo", "-n"]
    return []


def _list_loops() -> str:
    result = _run(
        ["losetup", "--noheadings", "--output", "NAME,BACK-FILE"],
        timeout=30,
    )
    if result.returncode != 0:
        prefix = _losetup_prefix()
        if prefix:
            result = _run(
                [*prefix, "losetup", "--noheadings", "--output", "NAME,BACK-FILE"],
                timeout=30,
            )
    if result.returncode != 0:
        raise RuntimeError(f"could not list loop devices:\n{_output(result)}")
    return result.stdout


_LOOP_LOCK_PATH = Path("/tmp/alexandria-harness-losetup.lock")


@contextmanager
def _loop_allocation_lock() -> Iterator[None]:
    """Serialize ``losetup --find`` across every harness process on this host.

    The lock path is fixed under /tmp rather than inside a per-shard work
    directory or TMPDIR, so concurrent shards share one lock.
    """
    try:
        handle = _LOOP_LOCK_PATH.open("a+")
    except OSError:
        handle = _LOOP_LOCK_PATH.open("r")
    with handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@dataclass
class StubRequest:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


class HttpStub:
    """Stdlib HTTP server recording requests, reachable from harness containers."""

    def __init__(self, harness: DockerHarness, host: str | None = None) -> None:
        self.harness = harness
        self.host = host or harness.gateway_address
        self.port = 0
        self.requests: list[StubRequest] = []
        self._lock = threading.Lock()
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "HttpStub":
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def start(self) -> "HttpStub":
        if self._server is not None:
            return self
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _record(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length) if length > 0 else b""
                with stub._lock:
                    stub.requests.append(
                        StubRequest(
                            method=self.command,
                            path=self.path,
                            headers=dict(self.headers.items()),
                            body=body,
                        )
                    )
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                self._record()

            def do_POST(self) -> None:
                self._record()

            def log_message(self, format: str, *args: object) -> None:
                return

        class Server(http.server.ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = Server((self.host, 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def clear(self) -> None:
        with self._lock:
            self.requests.clear()

    def take(self) -> list[StubRequest]:
        with self._lock:
            requests = list(self.requests)
            self.requests.clear()
        return requests

    def close(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._server = None
        self._thread = None


class DockerHarness:
    """Disposable server/client containers, network, volume and loop disks.

    Call ``stop_nfs_share`` before restarting or stopping a container;
    ``restart_container`` and ``stop_container`` refuse one that still holds an
    NFS mount or detached superblock.
    """

    def __init__(
        self,
        *,
        label: str | None = None,
        image: str | None = None,
        work_dir: str | Path | None = None,
        subnet: str | None = None,
        hostname: str = "standalone-vm",
        repo_root: str | Path | None = None,
    ) -> None:
        require_docker()
        self.label = label or f"ai-harness-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        _validate_label(self.label)
        self._run_id = uuid.uuid4().hex
        self.image = image
        self._requested_subnet = subnet
        self._subnet: str | None = None
        self.hostname = hostname
        self.repo_root = Path(repo_root).resolve() if repo_root else ROOT
        parent = Path(work_dir) if work_dir is not None else Path(tempfile.gettempdir())
        parent.mkdir(parents=True, exist_ok=True)
        self.work_dir = Path(
            tempfile.mkdtemp(prefix=f"{self.label}-", dir=str(parent))
        ).resolve()
        self._own_image: ServerImage | None = None
        self._containers: list[str] = []
        self._container_addresses: dict[str, str] = {}
        self._networks: list[str] = []
        self._volumes: list[str] = []
        self._loops: list[LoopDisk] = []
        self._owned_images: list[str] = []
        self._used_addresses: set[str] = set()
        self._server_name: str | None = None
        self._inventory_counter = 0
        self._cleaned = False

    def __enter__(self) -> "DockerHarness":
        if self.image is None:
            self._own_image = ServerImage(label=f"{self.label}-image")
            try:
                self._own_image.build()
            except Exception:
                self.cleanup()
                raise
            self._owned_images.append(self._own_image.name)
            self.image = self._own_image.name
        elif not _image_exists(self.image):
            self.cleanup()
            raise RuntimeError(f"Docker image {self.image!r} does not exist")
        try:
            self._create_network()
        except BaseException:
            self.cleanup()
            raise
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.cleanup()

    @property
    def subnet(self) -> str:
        if self._subnet is None:
            raise RuntimeError("enter DockerHarness before using its network")
        return self._subnet

    @property
    def lan_cidr(self) -> str:
        return self.subnet

    def address(self, host: int) -> str:
        """Return the address with host number ``host`` in this harness's subnet."""
        return str(ipaddress.ip_network(self.subnet)[host])

    @property
    def server_address(self) -> str:
        return self.address(_SERVER_HOST)

    @property
    def client_address(self) -> str:
        return self.address(_CLIENT_HOST)

    @property
    def gateway_address(self) -> str:
        """Return the Docker bridge gateway address inside this harness's network."""
        if self._subnet is None or not self._networks:
            raise RuntimeError("enter DockerHarness before using its network")
        result = _run(
            [
                "docker",
                "network",
                "inspect",
                "--format",
                "{{(index .IPAM.Config 0).Gateway}}",
                self._networks[0],
            ],
            timeout=30,
        )
        gateway = result.stdout.strip()
        if result.returncode != 0 or not gateway:
            gateway = self.address(1)
        return gateway

    @property
    def server_name(self) -> str | None:
        return self._server_name

    def _label_filter(self) -> str:
        return f"label={RUN_LABEL_KEY}={self._run_id}"

    def _run_labels(self) -> tuple[tuple[str, str], ...]:
        return ((LABEL_KEY, self.label), (RUN_LABEL_KEY, self._run_id))

    def _owned(self, kind: str, name: str) -> bool:
        labels = _resource_labels(kind, name)
        return bool(labels and labels.get(RUN_LABEL_KEY) == self._run_id)

    def _ensure_name_free(self, kind: str, name: str) -> None:
        if _resource_labels(kind, name) is not None:
            raise RuntimeError(
                f"Docker {kind} {name!r} already exists; refusing to reuse or remove it"
            )

    def _create_network(self) -> None:
        network = f"{self.label}-net"
        self._ensure_name_free("network", network)
        if self._requested_subnet is not None:
            candidates = [str(ipaddress.ip_network(self._requested_subnet))]
        else:
            in_use = _networks_in_use()
            candidates = [
                str(candidate)
                for candidate in ipaddress.ip_network(SUBNET_POOL).subnets(new_prefix=24)
                if not any(candidate.overlaps(used) for used in in_use)
            ]
        for candidate in candidates:
            result = _run(
                [
                    "docker",
                    "network",
                    "create",
                    "--driver",
                    "bridge",
                    "--subnet",
                    candidate,
                    *_label_args(*self._run_labels()),
                    network,
                ],
                timeout=60,
            )
            if result.returncode == 0:
                if not self._owned("network", network):
                    raise RuntimeError(
                        f"Docker network {network!r} was not created with this harness run id"
                    )
                self._networks.append(network)
                self._subnet = candidate
                return
            if "overlaps" not in result.stderr:  # else another run took it first
                if self._owned("network", network):
                    self._networks.append(network)
                raise RuntimeError(f"failed to create Docker network {network}:\n{_output(result)}")
        raise RuntimeError(f"no free subnet for Docker network {network} (tried {len(candidates)})")

    def _ensure_volume(self) -> str:
        if self._volumes:
            return self._volumes[0]
        volume = f"{self.label}-srv"
        self._ensure_name_free("volume", volume)
        result = _run(
            [
                "docker",
                "volume",
                "create",
                *_label_args(*self._run_labels()),
                volume,
            ],
            timeout=60,
        )
        if result.returncode != 0:
            if self._owned("volume", volume):
                self._volumes.append(volume)
            raise RuntimeError(f"failed to create Docker volume {volume}:\n{_output(result)}")
        if not self._owned("volume", volume):
            raise RuntimeError(
                f"Docker volume {volume!r} was not created with this harness run id"
            )
        self._volumes.append(volume)
        return volume

    def _reserve_address(self, address: str) -> str:
        if address in self._used_addresses:
            raise RuntimeError(f"address {address} is already used by this harness")
        if address == self.server_address and self._server_name is not None:
            raise RuntimeError(f"address {address} is already used by the server")
        self._used_addresses.add(address)
        return address

    def _next_client_address(self) -> str:
        network = ipaddress.ip_network(self.subnet, strict=False)
        hosts = list(network.hosts())
        if not hosts:
            raise RuntimeError(f"network {self.subnet} has no usable host addresses")
        preferred_from = int(network.network_address) + _CLIENT_HOST
        candidates = [str(host) for host in hosts if int(host) >= preferred_from]
        candidates += [str(host) for host in hosts if int(host) < preferred_from]
        for candidate in candidates:
            if candidate not in self._used_addresses:
                return candidate
        raise RuntimeError(f"no free client address remains in {self.subnet}")

    def _wait_for_systemd(self, container: str, timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        last_state = ""
        while time.monotonic() < deadline:
            running = _run(
                ["docker", "inspect", "--format", "{{.State.Running}}", container],
                timeout=30,
            )
            if running.returncode == 0 and running.stdout.strip() != "true":
                logs = _run(["docker", "logs", container], timeout=30)
                raise RuntimeError(
                    f"server container {container} exited before systemd became ready:\n{_output(logs)}"
                )
            state = _run(
                ["docker", "exec", container, "systemctl", "is-system-running"],
                timeout=30,
            )
            last_state = " ".join(
                part.strip() for part in (state.stdout, state.stderr) if part and part.strip()
            )
            if state.returncode == 0 and state.stdout.strip() == "running":
                return
            if state.stdout.strip() == "degraded":
                return
            time.sleep(0.25)
        logs = _run(["docker", "logs", container], timeout=30)
        raise RuntimeError(
            f"systemd in {container} did not become ready within {timeout:.0f}s "
            f"(last state: {last_state!r}):\n{_output(logs)}"
        )

    def start_server(
        self,
        *,
        name: str = "server",
        address: str | None = None,
        image: str | None = None,
        extra_args: Sequence[str] = (),
    ) -> str:
        if self._server_name is not None:
            raise RuntimeError("the harness server is already running")
        if image is None:
            if self.image is None:
                raise RuntimeError("enter DockerHarness (or pass an image) before start_server()")
            image = self.image
        if address is None:
            address = self.server_address
        container = f"{self.label}-{name}"
        self._ensure_name_free("container", container)
        network = self._networks[0]
        volume = self._ensure_volume()
        command = [
            "docker",
            "run",
            "-d",
            "--name",
            container,
            "--hostname",
            self.hostname,
            *_label_args(*self._run_labels()),
            "--label",
            f"{LABEL_KEY}.role=server",
            "--network",
            network,
            "--ip",
            address,
            "--privileged",
            "--cgroupns=private",
            "--tmpfs",
            "/run",
            "--tmpfs",
            "/run/lock",
            "--mount",
            "type=bind,source=/dev,target=/dev",
            "--mount",
            f"type=volume,source={volume},target=/srv",
            "--entrypoint",
            "/sbin/init",
            *[str(arg) for arg in extra_args],
            image,
        ]
        self._reserve_address(address)
        result = _run(command, timeout=120)
        if result.returncode != 0:
            if self._owned("container", container):
                self._containers.append(container)
            raise RuntimeError(f"failed to start server container {container}:\n{_output(result)}")
        if not self._owned("container", container):
            raise RuntimeError(
                f"server container {container!r} was not created with this harness run id"
            )
        self._containers.append(container)
        self._container_addresses[container] = address
        self._server_name = container
        self._wait_for_systemd(container)
        self.wait_for_local_port(container, 22, timeout=60.0)
        return container

    def start_client(
        self,
        name: str = "client",
        *,
        address: str | None = None,
        image: str | None = None,
        extra_args: Sequence[str] = (),
    ) -> str:
        if image is None:
            if self.image is None:
                raise RuntimeError("enter DockerHarness (or pass an image) before start_client()")
            image = self.image
        if address is None:
            address = self._next_client_address()
        container = f"{self.label}-{name}"
        if container in self._containers:
            raise RuntimeError(f"container {container} is already running")
        self._ensure_name_free("container", container)
        network = self._networks[0]
        command = [
            "docker",
            "run",
            "-d",
            "--name",
            container,
            "--hostname",
            name,
            *_label_args(*self._run_labels()),
            "--label",
            f"{LABEL_KEY}.role=client",
            "--network",
            network,
            "--ip",
            address,
            "--entrypoint",
            "sleep",
            *[str(arg) for arg in extra_args],
            image,
            "infinity",
        ]
        self._reserve_address(address)
        result = _run(command, timeout=120)
        if result.returncode != 0:
            if self._owned("container", container):
                self._containers.append(container)
            raise RuntimeError(f"failed to start client container {container}:\n{_output(result)}")
        if not self._owned("container", container):
            raise RuntimeError(
                f"client container {container!r} was not created with this harness run id"
            )
        self._containers.append(container)
        self._container_addresses[container] = address
        return container

    def exec_in(
        self,
        container: str,
        command: Sequence[object],
        *,
        check: bool = True,
        timeout: float = 120,
        input: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        args: list[object] = ["docker", "exec"]
        env_values: tuple[str, ...] = ()
        run_env: dict[str, str] | None = None
        if env:
            env_map = {str(key): str(value) for key, value in env.items()}
            env_values = tuple(value for value in env_map.values() if value)
            for key in env_map:
                # Passing only the name makes Docker read the value from the CLI's
                # environment, keeping it out of the process argument list.
                args.extend(["-e", key])
            run_env = os.environ.copy()
            run_env.update(env_map)
        if input is not None:
            args.append("-i")
        args.append(container)
        args.extend(command)
        result = _run(
            args,
            input=input,
            timeout=timeout,
            env=run_env,
            secrets=env_values,
        )
        if check and result.returncode != 0:
            command_text = _redact(
                " ".join(str(part) for part in command), env_values
            )
            raise RuntimeError(
                f"command failed in {container}: {command_text}\n"
                f"{_redact(_output(result), env_values)}"
            )
        return result

    def exec_detached(self, container: str, command: Sequence[object]) -> None:
        result = _run(
            ["docker", "exec", "-d", container, *[str(part) for part in command]],
            timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"failed to start background command in {container}: "
                f"{' '.join(str(part) for part in command)}\n{_output(result)}"
            )

    def start_nfs_share(self, server: str = "server") -> tuple[str, str]:
        """Export a share via NFSv4 from the kernel NFS server in the server container."""
        if server not in self._containers:
            raise RuntimeError(f"container {server!r} is not a container in this harness")
        self.exec_in(
            server,
            [
                "sh",
                "-c",
                (
                    f"mkdir -p {NFS_SHARE_DIRECTORY} /etc/nfs.conf.d && "
                    f"chmod 0777 {NFS_SHARE_DIRECTORY} && "
                    f"case \"$(findmnt -n -o FSTYPE --target {NFS_SHARE_DIRECTORY})\" in "
                    "overlay|overlay2) echo 'NFS export must not be on overlayfs' >&2; exit 1;; esac"
                ),
            ],
        )
        for path, content in (
            ("/etc/nfs.conf.d/harness.conf", _NFS_SERVER_CONFIG),
            ("/etc/exports", _NFS_EXPORTS),
        ):
            self.exec_in(server, ["sh", "-c", f"cat > {path}"], input=content)
        started = self.exec_in(
            server, ["systemctl", "enable", "--now", "nfs-server.service"], check=False
        )
        threads = self.exec_in(server, ["cat", "/proc/fs/nfsd/threads"], check=False)
        if started.returncode != 0 or threads.stdout.strip() in ("", "0"):
            journal = self.exec_in(
                server,
                ["journalctl", "--no-pager", "-n", "60", "-u", "nfs*", "-u", "proc-fs-nfsd.mount"],
                check=False,
            )
            raise RuntimeError(
                f"the NFS server did not start in {server}:\n{_output(started)}\n{_output(journal)}"
            )
        self.wait_for_local_port(server, 2049, timeout=30.0)
        # Without these daemons nfsd accepts connections but never answers. A mount then
        # hangs holding a kernel-wide lock, which blocks NFS mounts in every container.
        for unit in ("nfs-mountd.service", "nfsdcld.service"):
            state = self.exec_in(server, ["systemctl", "is-active", unit], check=False)
            if state.stdout.strip() != "active":
                journal = self.exec_in(
                    server, ["journalctl", "--no-pager", "-n", "20", "-u", unit], check=False
                )
                raise RuntimeError(f"{unit} is not running in {server}:\n{_output(journal)}")
        return self._container_addresses[server], NFS_EXPORT_PATH

    def stop_nfs_share(
        self,
        server: str = "server",
        mount_paths: Sequence[str] | str | None = None,
    ) -> None:
        """Unmount the backup mountpoint(s), then stop and disable the NFS server."""
        if server not in self._containers:
            raise RuntimeError(f"container {server!r} is not a container in this harness")
        if mount_paths is None:
            paths = ("/srv/pgbackrest", "/srv/garage-backup")
        elif isinstance(mount_paths, str):
            paths = (mount_paths,)
        else:
            paths = tuple(str(path) for path in mount_paths)
        # A running archive-push keeps the mount busy for a moment. Never detach it
        # lazily here: stopping the server under a live hard mount wedges its users.
        self.exec_in(
            server,
            [
                "sh",
                "-c",
                "for target in \"$@\"; do "
                "for _ in $(seq 30); do "
                "mountpoint -q \"$target\" || continue 2; "
                "timeout -k 2 10 umount \"$target\" && continue 2; sleep 1; "
                "done; exit 1; "
                "done",
                "sh",
                *paths,
            ],
            timeout=420,
        )
        self.exec_in(server, ["systemctl", "disable", "--now", "nfs-server.service"])

    def _refuse_while_nfs_held(self, action: str, container: str) -> None:
        if container not in self._containers:
            raise RuntimeError(f"container {container!r} is not a container in this harness")
        running = _run(
            ["docker", "inspect", "--format", "{{.State.Running}}", container], timeout=30
        )
        if running.returncode != 0:
            raise RuntimeError(
                f"could not inspect container {container}: {_output(running)}"
            )
        if running.stdout.strip() != "true":
            return
        result = self.exec_in(
            container,
            ["python3", "-c", _NFS_MOUNT_PROBE_SCRIPT],
            timeout=60,
        )
        try:
            state = json.loads(result.stdout)
            if not isinstance(state, dict):
                raise ValueError("expected a JSON object")
        except (TypeError, ValueError) as error:
            raise RuntimeError(
                f"could not inspect NFS mounts in {container}: {result.stdout.strip()!r}"
            ) from error
        remaining: list[str] = []
        mounts = state.get("mounts") or []
        superblocks = state.get("superblocks") or []
        if mounts:
            remaining.append("NFS mounts " + ", ".join(str(mount) for mount in mounts))
        if superblocks:
            remaining.append(
                "NFS superblocks " + ", ".join(str(block) for block in superblocks)
            )
        if remaining:
            raise RuntimeError(
                f"refusing to {action} container {container}: "
                + "; ".join(remaining)
                + "; call stop_nfs_share first"
            )

    def _control_container(self, action: str, container: str, timeout: float) -> None:
        self._refuse_while_nfs_held(action, container)
        try:
            result = _run(["docker", action, container], timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(
                f"docker {action} {container} timed out after {timeout:g}s"
            ) from error
        if result.returncode != 0:
            raise RuntimeError(
                f"docker {action} {container} failed ({result.returncode}):\n{_output(result)}"
            )

    def restart_container(self, container: str, timeout: float = 120) -> None:
        """Restart a harness container once it no longer holds any NFS mount."""
        self._control_container("restart", container, timeout)

    def stop_container(self, container: str, timeout: float = 120) -> None:
        """Stop a harness container once it no longer holds any NFS mount."""
        self._control_container("stop", container, timeout)

    def _release_nfs(self, container: str) -> None:
        """Release every NFS mount and nfsd thread of a container about to be removed."""
        running = _run(
            ["docker", "inspect", "--format", "{{.State.Running}}", container], timeout=30
        )
        if running.stdout.strip() != "true":
            return
        self.exec_in(container, ["python3", "-c", _NFS_TEARDOWN_SCRIPT], timeout=120)

    def wait_for_local_port(self, container: str, port: int, timeout: float = 30.0) -> None:
        result = self.exec_in(
            container,
            [
                "python3",
                "-c",
                _WAIT_CONNECT_SCRIPT,
                "127.0.0.1",
                str(port),
                str(timeout),
            ],
            check=False,
            timeout=timeout + 15,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"port {port} did not accept connections inside {container} within {timeout:.0f}s:\n"
                f"{_output(result)}"
            )

    def tcp_connect(
        self,
        container: str,
        host: str,
        port: int,
        *,
        timeout: float = 2.0,
    ) -> bool:
        result = self.exec_in(
            container,
            [
                "python3",
                "-c",
                _CONNECT_SCRIPT,
                host,
                str(port),
                str(timeout),
            ],
            check=False,
            timeout=timeout + 10,
        )
        return result.returncode == 0

    def _recover_loop_after_failure(self, path: Path, size_bytes: int) -> None:
        """Find and clean up a loop device that this backing file was attached to."""
        try:
            loops = _parse_loops(_list_loops())
        except RuntimeError:
            loops = {}
        device = next((name for name, backing in loops.items() if backing == str(path)), None)
        if device is None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return
        disk = LoopDisk(path=path, device=device, size_bytes=size_bytes)
        self._loops.append(disk)
        try:
            self.detach_loop_disk(disk)
        except Exception:
            # Leave the tracked disk and backing file for cleanup() to retry.
            pass

    def attach_loop_disk(
        self,
        *,
        size_gib: float | None = None,
        size_bytes: int | None = None,
        name: str = "disk",
    ) -> LoopDisk:
        if (size_gib is None) == (size_bytes is None):
            raise ValueError("provide exactly one of size_gib or size_bytes")
        if size_gib is not None:
            if size_gib <= 0:
                raise ValueError("size_gib must be positive")
            total = int(size_gib * (1024**3))
        else:
            if size_bytes is None or size_bytes <= 0:
                raise ValueError("size_bytes must be positive")
            total = int(size_bytes)
        if shutil.which("losetup") is None:
            raise RuntimeError("losetup is required to attach a loop disk")
        path = self.work_dir / f"{name}.img"
        if path.exists():
            raise RuntimeError(f"loop disk backing file {path} already exists")
        with open(path, "wb") as handle:
            handle.truncate(total)
        prefix = _losetup_prefix()
        try:
            with _loop_allocation_lock():
                result = _run(
                    [*prefix, "losetup", "--find", "--show", str(path)],
                    timeout=60,
                )
        except subprocess.TimeoutExpired as error:
            self._recover_loop_after_failure(path, total)
            raise RuntimeError(
                f"losetup timed out attaching backing file {path}; refusing to leak it"
            ) from error
        if result.returncode != 0:
            self._recover_loop_after_failure(path, total)
            hint = ""
            if os.geteuid() != 0 and not prefix:
                hint = " (run as root or allow passwordless sudo for losetup)"
            raise RuntimeError(
                f"failed to attach {total}-byte sparse file {path} as a loop device{hint}:\n"
                f"{_output(result)}"
            )
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        device = lines[-1] if lines else ""
        if not device.startswith("/dev/"):
            self._recover_loop_after_failure(path, total)
            raise RuntimeError(
                f"losetup returned an unexpected device path for {path}: {result.stdout!r}"
            )
        disk = LoopDisk(path=path, device=device, size_bytes=total)
        self._loops.append(disk)
        return disk

    def detach_loop_disk(self, disk: LoopDisk) -> None:
        try:
            loops = _parse_loops(_list_loops())
        except RuntimeError as error:
            raise RuntimeError(f"could not inspect loop devices before detaching: {error}") from error
        if disk.device in loops and loops[disk.device] != str(disk.path):
            raise RuntimeError(
                f"refusing to detach loop device {disk.device}: it now backs {loops[disk.device]!r}"
            )
        prefix = _losetup_prefix()
        deadline = time.monotonic() + 5.0
        while disk.device in loops:
            result = _run([*prefix, "losetup", "--detach", disk.device], timeout=30)
            if result.returncode == 0:
                break
            loops = _parse_loops(_list_loops())
            if disk.device not in loops:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"failed to detach loop device {disk.device} for {disk.path}:\n{_output(result)}"
                )
            time.sleep(0.2)
        if disk in self._loops:
            self._loops.remove(disk)
        try:
            disk.path.unlink(missing_ok=True)
        except OSError as error:
            raise RuntimeError(f"failed to remove loop backing file {disk.path}: {error}") from error

    def _ansible_playbook(self) -> str:
        found = shutil.which("ansible-playbook")
        if found:
            return found
        sibling = Path(sys.executable).with_name("ansible-playbook")
        if sibling.is_file():
            return str(sibling)
        raise RuntimeError("ansible-playbook is not available on PATH or beside the Python interpreter")

    def _authorize_ssh(self, hosts: Sequence[str]) -> Path:
        """Let this harness's throwaway key log in to ``hosts``; return the private key."""
        key = self.work_dir / "ssh-key"
        if not key.exists():
            _run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", self.label, "-f", key],
                timeout=30,
                check=True,
            )
        public_key = key.with_name("ssh-key.pub").read_text(encoding="utf-8")
        for host in hosts:
            self.exec_in(host, ["sh", "-c", f"cat > {_SSH_AUTHORIZED_KEYS}"], input=public_key)
        return key

    @contextmanager
    def _ssh_environment(self, hosts: Sequence[str]) -> Iterator[dict[str, str]]:
        """Yield the Ansible settings for one playbook run over SSH.

        Connections are shared within the run only: a container restarted afterwards
        would leave a dead one behind. Their sockets need a short path, which
        ``work_dir`` may not have.
        """
        key = self._authorize_ssh(hosts)
        sockets = Path(tempfile.mkdtemp(prefix="ai-ssh-", dir="/tmp"))
        try:
            yield {
                # Ignore the developer's own SSH configuration, keys and known hosts.
                "ANSIBLE_SSH_ARGS": (
                    "-F /dev/null -o ControlMaster=auto -o ControlPersist=60s "
                    "-o IdentitiesOnly=yes -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
                ),
                "ANSIBLE_SSH_CONTROL_PATH_DIR": str(sockets),
                "ANSIBLE_HOST_KEY_CHECKING": "0",
                "ANSIBLE_PRIVATE_KEY_FILE": str(key),
            }
        finally:
            for socket_path in sockets.iterdir():
                _run(
                    ["ssh", "-F", "/dev/null", "-o", f"ControlPath={socket_path}", "-O", "exit", "-"],
                    timeout=30,
                )
            shutil.rmtree(sockets, ignore_errors=True)

    def _render_inventory(self, groups: Mapping[str, Sequence[str]], remote_user: str = "root") -> str:
        if not re.match(r"^[a-z_][a-z0-9_-]*$", remote_user):
            raise RuntimeError(f"invalid remote user name {remote_user!r}")
        for group, hosts in groups.items():
            if not _LABEL_RE.match(group):
                raise RuntimeError(f"invalid inventory group name {group!r}")
            if not hosts:
                raise RuntimeError(f"inventory group {group!r} has no hosts")
        lines = [
            "[all:vars]",
            "ansible_connection=ssh",
            f"ansible_user={remote_user}",
            "ansible_python_interpreter=/usr/bin/python3",
            "",
        ]
        for group, hosts in groups.items():
            lines.append(f"[{group}]")
            for host in hosts:
                lines.append(f"{host} ansible_host={self._container_addresses[host]}")
            lines.append("")
        return "\n".join(lines)

    def run_playbook(
        self,
        playbook: str | Path,
        *,
        groups: Mapping[str, Sequence[str]] | None = None,
        extra_vars: Mapping[str, Any] | None = None,
        limit: str | Sequence[str] | None = None,
        timeout: float = 600,
        extra_env: Mapping[str, str] | None = None,
        verbosity: int = 0,
        remote_user: str = "root",
    ) -> PlaybookResult:
        playbook_path = Path(playbook)
        if not playbook_path.is_absolute():
            playbook_path = self.repo_root / playbook_path
        if not playbook_path.is_file():
            raise RuntimeError(f"playbook {playbook_path} does not exist")
        if groups is None:
            if self._server_name is None:
                raise RuntimeError("start_server() before run_playbook(), or pass explicit groups")
            groups = {"standalone": [self._server_name]}
        validated_groups: dict[str, list[str]] = {}
        all_hosts: list[str] = []
        for group, raw_hosts in groups.items():
            hosts = [str(host) for host in raw_hosts]
            for host in hosts:
                if host not in self._containers:
                    raise RuntimeError(f"inventory host {host!r} is not a container in this harness")
                if host not in all_hosts:
                    all_hosts.append(host)
            validated_groups[str(group)] = hosts
        if not all_hosts:
            raise RuntimeError("the inventory has no harness containers")
        if limit is None:
            limit = ",".join(all_hosts)
        elif not isinstance(limit, str):
            limit = ",".join(str(item) for item in limit)
        self._inventory_counter += 1
        inventory = self.work_dir / f"inventory-{self._inventory_counter}.ini"
        inventory.write_text(
            self._render_inventory(validated_groups, remote_user), encoding="utf-8"
        )
        overrides: dict[str, Any] = {"lan_cidr": self.lan_cidr}
        if extra_vars:
            overrides.update({str(key): value for key, value in extra_vars.items()})
        overrides_path = self.work_dir / f"overrides-{self._inventory_counter}.json"
        overrides_path.write_text(
            json.dumps(overrides, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        if not isinstance(verbosity, int) or verbosity < 0 or verbosity > 5:
            raise ValueError("verbosity must be an integer from 0 to 5")
        command: list[object] = [
            self._ansible_playbook(),
        ]
        if verbosity:
            command.append("-" + "v" * verbosity)
        command.extend(
            [
                "-i",
                inventory,
                "--limit",
                limit,
                "-e",
                f"@{self.repo_root / 'ansible/group_vars/all/vars.yml'}",
            ]
        )
        for group_vars_name in ("database.yml", "object_store.yml"):
            group_vars = self.repo_root / "ansible/group_vars" / group_vars_name
            if group_vars.is_file():
                command.extend(["-e", f"@{group_vars}"])
        command.extend(["-e", f"@{overrides_path}", str(playbook_path)])
        env = os.environ.copy()
        env.update(
            {
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_FORCE_COLOR": "0",
                "ANSIBLE_RETRY_FILES_ENABLED": "0",
                "ANSIBLE_PIPELINING": "1",
            }
        )
        if extra_env:
            env.update({str(key): str(value) for key, value in extra_env.items()})
        with self._ssh_environment(all_hosts) as ssh_env:
            result = _run(
                command,
                timeout=timeout,
                cwd=self.repo_root,
                env={**env, **ssh_env},
                secrets=tuple(str(value) for value in (extra_env or {}).values()),
            )
        return PlaybookResult(
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            recap=_parse_recap(result.stdout),
        )

    def remaining_resources(self) -> list[str]:
        remaining: list[str] = []
        label_filter = self._label_filter()
        queries = (
            ("container", ["docker", "ps", "-a", "--filter", label_filter, "--format", "{{.Names}}"]),
            ("network", ["docker", "network", "ls", "--filter", label_filter, "--format", "{{.Name}}"]),
            ("volume", ["docker", "volume", "ls", "--filter", label_filter, "--format", "{{.Name}}"]),
        )
        for kind, query in queries:
            result = _run(query, timeout=30)
            if result.returncode != 0:
                remaining.append(f"{kind}-query-failed:{_output(result)}")
                continue
            for name in result.stdout.split():
                remaining.append(f"{kind}:{name}")
        for image in list(self._owned_images):
            if _image_exists(image):
                remaining.append(f"image:{image}")
        try:
            loops = _list_loops()
        except RuntimeError as error:
            remaining.append(f"loop-query-failed:{error}")
        else:
            tracked_devices = {disk.device for disk in self._loops}
            tracked_paths = {str(disk.path) for disk in self._loops}
            work_prefix = str(self.work_dir) + os.sep
            for device, backing in _parse_loops(loops).items():
                if (
                    device in tracked_devices
                    or backing in tracked_paths
                    or backing.startswith(work_prefix)
                ):
                    remaining.append(f"loop:{device} {backing}")
        if self.work_dir.exists():
            remaining.append(f"work_dir:{self.work_dir}")
        return remaining

    def cleanup(self) -> None:
        """Remove everything this harness created; call again to retry after a failure."""
        if self._cleaned:
            return
        errors: list[str] = []

        def attempt(step: Callable[..., None], *args: object) -> None:
            try:
                step(*args)
            except Exception as error:  # noqa: BLE001 - continue cleanup and report
                errors.append(str(error))

        for container in reversed(self._containers):
            if not self._owned("container", container):
                continue
            attempt(self._release_nfs, container)
            attempt(_docker_remove, "container", container, "rm", "-f", "-v")
        for disk in list(reversed(self._loops)):
            attempt(self.detach_loop_disk, disk)
        for network in reversed(self._networks):
            if not self._owned("network", network):
                continue
            attempt(_docker_remove, "network", network, "network", "rm")
        for volume in reversed(self._volumes):
            if not self._owned("volume", volume):
                continue
            attempt(_docker_remove, "volume", volume, "volume", "rm")
        if self._own_image is not None:
            attempt(self._own_image.close)
        # Keep the backing file of a loop device that is still attached.
        if self.work_dir.exists() and not self._loops:
            attempt(shutil.rmtree, self.work_dir)
        if errors:
            raise RuntimeError("Docker harness cleanup failed: " + "; ".join(errors))
        self._cleaned = True
