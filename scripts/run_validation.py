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
SHARD_COUNT = 4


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


@dataclass
class _RunningShard:
    shard: Shard
    work_dir: Path
    log_path: Path
    log_handle: TextIO
    process: subprocess.Popen[bytes] | None = None


def default_shards() -> list[Shard]:
    """Return the four database and four object-store shard commands."""
    python = sys.executable
    shards: list[Shard] = []
    for suite, variable, pattern in (
        ("database", "DATABASE_TEST_SHARD", "test_database_playbook.py"),
        ("object-store", "OBJECT_STORE_TEST_SHARD", "test_object_store_playbook.py"),
    ):
        for index in range(1, SHARD_COUNT + 1):
            selector = f"{index}/{SHARD_COUNT}"
            shards.append(
                Shard(
                    name=f"{suite}-{index}-of-{SHARD_COUNT}",
                    env={variable: selector},
                    command=(
                        python,
                        "-m",
                        "unittest",
                        "discover",
                        "-s",
                        "tests",
                        "-p",
                        pattern,
                        "-v",
                        "--durations",
                        "0",
                    ),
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
    """Run ``shards`` concurrently, write per-shard logs, and summarize results."""
    output = output or sys.stdout
    log_dir.mkdir(parents=True, exist_ok=True)
    if work_parent is not None:
        work_parent.mkdir(parents=True, exist_ok=True)
    entries: list[_RunningShard] = []
    results: list[ShardResult] = []
    try:
        for shard in shards:
            work_dir = Path(
                tempfile.mkdtemp(
                    prefix=f"ai-validation-{shard.name}-",
                    dir=str(work_parent) if work_parent is not None else None,
                )
            )
            log_path = log_dir / f"{shard.name}.log"
            log_handle = log_path.open("w", encoding="utf-8")
            entry = _RunningShard(
                shard=shard,
                work_dir=work_dir,
                log_path=log_path,
                log_handle=log_handle,
            )
            entries.append(entry)
            env = os.environ.copy()
            env.update(shard.env)
            env["TMPDIR"] = str(work_dir)
            entry.process = subprocess.Popen(
                list(shard.command),
                cwd=cwd,
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
            )
        for entry in entries:
            assert entry.process is not None
            returncode = entry.process.wait()
            results.append(
                ShardResult(
                    shard=entry.shard,
                    returncode=returncode,
                    log_path=entry.log_path,
                )
            )
    finally:
        for entry in entries:
            if entry.process is not None:
                _terminate_and_wait(entry.process)
        for entry in entries:
            entry.log_handle.close()
        for entry in entries:
            shutil.rmtree(entry.work_dir, ignore_errors=True)

    lines: list[str] = []
    for result in results:
        status = "PASS" if result.returncode == 0 else "FAIL"
        lines.append(
            f"{status} {result.shard.name} (exit {result.returncode}): "
            f"log {_display_path(result.log_path)}"
        )
    failed = [result for result in results if result.returncode != 0]
    if failed:
        lines.append(f"{len(failed)} of {len(results)} shards failed")
        for result in failed:
            lines.append(
                f"FAILED {result.shard.name}: {_display_path(result.log_path)}"
            )
    else:
        lines.append(f"All {len(results)} shards passed")
    print("\n".join(lines), file=output)
    return 1 if failed else 0


def main() -> int:
    return run_validation(default_shards(), log_dir=create_log_dir())


if __name__ == "__main__":
    raise SystemExit(main())
