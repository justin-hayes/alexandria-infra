#!/usr/bin/env python3
"""Run every database and object-store playbook shard concurrently."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence, TextIO


ROOT = Path(__file__).resolve().parents[1]
LOG_ROOT = ROOT / ".validation-logs"
# Disk-backed, unlike a tmpfs /tmp, and outside the repository, where
# issue-postgresql-certificate.sh refuses to write the tests' keys.
WORK_ROOT = Path("/var/tmp")
SHARD_COUNT = 4
# Tests at a time in each object-store shard. CI runs 4, but gives every shard its
# own machine. Here all eight shards share one, and each server container uses about
# 10 of the 128 inotify instances that Linux allows root by default.
OBJECT_STORE_JOBS = 1


@dataclass(frozen=True)
class Shard:
    name: str
    env: dict[str, str]
    command: tuple[str, ...]


@dataclass(frozen=True)
class ShardResult:
    shard: Shard
    returncode: int
    log_path: Path
    error: str | None = None


@dataclass
class _ShardState:
    shard: Shard
    log_path: Path
    work_dir: Path | None = None
    log_handle: TextIO | None = None
    process: subprocess.Popen[bytes] | None = None
    returncode: int | None = None
    launch_error: str | None = None


def default_shards() -> list[Shard]:
    """Return the four database and four object-store shard commands."""
    python = sys.executable
    database = (
        *(python, "-m", "unittest", "discover", "-s", "tests"),
        *("-p", "test_database_playbook.py", "-v", "--durations", "0"),
    )
    object_store = (
        *(python, "scripts/run_parallel_tests.py", "test_object_store_playbook"),
        *("--jobs", str(OBJECT_STORE_JOBS)),
    )
    shards: list[Shard] = []
    for suite, variable, command in (
        ("database", "DATABASE_TEST_SHARD", database),
        ("object-store", "OBJECT_STORE_TEST_SHARD", object_store),
    ):
        for index in range(1, SHARD_COUNT + 1):
            selector = f"{index}/{SHARD_COUNT}"
            shards.append(
                Shard(
                    name=f"{suite}-{index}-of-{SHARD_COUNT}",
                    env={variable: selector},
                    command=command,
                )
            )
    return shards


def create_log_dir(now: datetime | None = None) -> Path:
    """Create and return a fresh run log directory for the current UTC time."""
    timestamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    candidate = LOG_ROOT / timestamp
    try:
        candidate.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        candidate = LOG_ROOT / f"{timestamp}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def _create_work_parent(run_name: str) -> Path:
    """Create a private work directory for this run, never reusing an existing one."""
    candidate = WORK_ROOT / f"alexandria-validation-{run_name}"
    try:
        candidate.mkdir(mode=0o700)
    except FileExistsError:
        candidate = Path(tempfile.mkdtemp(prefix=f"{candidate.name}-", dir=WORK_ROOT))
    return candidate


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def _terminate_and_wait(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_validation(
    shards: Sequence[Shard],
    *,
    log_dir: Path,
    work_parent: Path | None = None,
    cwd: Path = ROOT,
    output: TextIO | None = None,
) -> int:
    """Run ``shards`` concurrently, write per-shard logs, and summarize results.

    Shard work directories hold multi-gigabyte loop-disk images, so by default
    they live in a per-run directory under ``WORK_ROOT``, named after ``log_dir``.
    That default parent is removed with them.
    """
    output = output or sys.stdout
    log_dir.mkdir(parents=True, exist_ok=True)
    owns_work_parent = work_parent is None
    if work_parent is None:
        work_parent = _create_work_parent(log_dir.name)
    else:
        work_parent.mkdir(parents=True, exist_ok=True)
    states: list[_ShardState] = []
    cleanup_errors: list[str] = []
    try:
        for shard in shards:
            log_path = log_dir / f"{shard.name}.log"
            state = _ShardState(shard=shard, log_path=log_path)
            states.append(state)
            try:
                state.work_dir = Path(
                    tempfile.mkdtemp(
                        prefix=f"ai-validation-{shard.name}-",
                        dir=str(work_parent),
                    )
                )
            except OSError as exc:
                state.launch_error = f"could not create work directory: {exc}"
                state.returncode = 1
                continue
            try:
                state.log_handle = log_path.open("w", encoding="utf-8")
            except OSError as exc:
                state.launch_error = f"could not open log: {exc}"
                state.returncode = 1
                continue
            env = os.environ.copy()
            env.update(shard.env)
            env["TMPDIR"] = str(state.work_dir)
            try:
                state.process = subprocess.Popen(
                    list(shard.command),
                    cwd=cwd,
                    env=env,
                    stdout=state.log_handle,
                    stderr=subprocess.STDOUT,
                )
            except (OSError, ValueError) as exc:
                state.launch_error = f"could not launch: {exc}"
                state.returncode = 1
                try:
                    state.log_handle.close()
                except OSError as close_exc:
                    cleanup_errors.append(
                        f"could not close log for {state.shard.name} "
                        f"{_display_path(state.log_path)}: {close_exc}"
                    )
                state.log_handle = None
        for state in states:
            if state.process is None:
                continue
            state.returncode = state.process.wait()
    finally:
        for state in states:
            if state.process is not None:
                try:
                    _terminate_and_wait(state.process)
                except OSError as exc:
                    cleanup_errors.append(
                        f"could not stop {state.shard.name} "
                        f"(pid {state.process.pid}): {exc}"
                    )
        for state in states:
            if state.log_handle is None:
                continue
            try:
                state.log_handle.close()
            except OSError as exc:
                cleanup_errors.append(
                    f"could not close log for {state.shard.name} "
                    f"{_display_path(state.log_path)}: {exc}"
                )
        work_dir_left = False
        for state in states:
            if state.work_dir is None:
                continue
            try:
                shutil.rmtree(state.work_dir)
            except OSError as exc:
                work_dir_left = True
                cleanup_errors.append(
                    f"could not remove work directory for {state.shard.name} "
                    f"{_display_path(state.work_dir)}: {exc}"
                )
        if owns_work_parent and not work_dir_left:
            try:
                work_parent.rmdir()
            except OSError as exc:
                cleanup_errors.append(
                    f"could not remove work directory parent "
                    f"{_display_path(work_parent)}: {exc}"
                )

    results = [
        ShardResult(
            shard=state.shard,
            returncode=state.returncode if state.returncode is not None else 1,
            log_path=state.log_path,
            error=state.launch_error,
        )
        for state in states
    ]
    lines: list[str] = []
    for result in results:
        status = "PASS" if result.returncode == 0 else "FAIL"
        lines.append(
            f"{status} {result.shard.name} (exit {result.returncode}): "
            f"log {_display_path(result.log_path)}"
        )
        if result.error is not None:
            lines.append(f"  launch error: {result.error}")
    failed = [result for result in results if result.returncode != 0]
    if failed:
        lines.append(f"{len(failed)} of {len(results)} shards failed")
        for result in failed:
            lines.append(
                f"FAILED {result.shard.name}: {_display_path(result.log_path)}"
            )
    else:
        lines.append(f"All {len(results)} shards passed")
    if cleanup_errors:
        lines.append(f"{len(cleanup_errors)} cleanup error(s):")
        lines.extend(cleanup_errors)
    print("\n".join(lines), file=output)
    return 1 if failed or cleanup_errors else 0


def main() -> int:
    return run_validation(default_shards(), log_dir=create_log_dir())


if __name__ == "__main__":
    raise SystemExit(main())
