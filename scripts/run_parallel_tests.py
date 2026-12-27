#!/usr/bin/env python3
"""Run one unittest module with several tests at a time.

Class fixtures are built once, in this process. Each test then runs in its own
forked process, longest first by the module's ``TEST_SECONDS``. The module's
``load_tests`` still applies, so shard selectors work as they do with unittest.
"""

from __future__ import annotations

import argparse
import importlib
import multiprocessing
import os
import signal
import sys
import tempfile
import time
import traceback
import unittest
from dataclasses import dataclass
from multiprocessing.connection import wait
from multiprocessing.process import BaseProcess
from pathlib import Path
from types import ModuleType
from typing import Iterable, Iterator


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_JOBS = 4
# A forked test exits with one of these; any other status means that it crashed.
_PASSED, _FAILED = 0, 1


@dataclass
class _Running:
    name: str
    process: BaseProcess
    log_path: Path
    started: float


def _flatten(suite: Iterable[object]) -> Iterator[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _flatten(item)
        elif isinstance(item, unittest.TestCase):
            yield item


def _name(case: unittest.TestCase) -> str:
    return ".".join(case.id().rsplit(".", 2)[-2:])


def _longest_first(
    module: ModuleType, cases: Iterable[unittest.TestCase]
) -> list[unittest.TestCase]:
    weights = getattr(module, "TEST_SECONDS", {})
    default = getattr(module, "DEFAULT_TEST_SECONDS", 0)

    def weight(case: unittest.TestCase) -> int:
        # Keys are "Class.test_method", or "test_method" in a module with one class.
        name = _name(case)
        return weights.get(name, weights.get(name.split(".")[-1], default))

    return sorted(cases, key=lambda case: (-weight(case), _name(case)))


def _run_case(case: unittest.TestCase, log_path: Path) -> None:
    """Run one test in a forked process, with all of its output in ``log_path``."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    log = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.dup2(log, 1)
    os.dup2(log, 2)
    os.close(log)
    result = unittest.TextTestRunner(stream=sys.stderr, verbosity=2).run(case)
    sys.stdout.flush()
    sys.stderr.flush()
    raise SystemExit(_PASSED if result.wasSuccessful() else _FAILED)


def _run_cases(
    cases: list[unittest.TestCase], *, jobs: int, log_dir: Path
) -> tuple[dict[str, float], list[str]]:
    """Run ``cases`` and return each test's seconds and the names that failed."""
    context = multiprocessing.get_context("fork")
    pending = list(reversed(cases))
    running: list[_Running] = []
    seconds: dict[str, float] = {}
    failed: list[str] = []
    try:
        while pending or running:
            while pending and len(running) < jobs:
                case = pending.pop()
                log_path = log_dir / f"{len(seconds) + len(running)}.log"
                sys.stdout.flush()
                sys.stderr.flush()
                process = context.Process(target=_run_case, args=(case, log_path))
                started = time.monotonic()
                process.start()
                running.append(_Running(_name(case), process, log_path, started))
            ready = wait([item.process.sentinel for item in running])
            for item in [item for item in running if item.process.sentinel in ready]:
                item.process.join()
                running.remove(item)
                seconds[item.name] = time.monotonic() - item.started
                code = item.process.exitcode
                if item.log_path.exists():
                    print(item.log_path.read_text(encoding="utf-8", errors="replace"), end="")
                if code not in (_PASSED, _FAILED):
                    print(f"{item.name}: test process died (exit {code})")
                if code != _PASSED:
                    failed.append(item.name)
                status = "PASS" if code == _PASSED else "FAIL"
                print(f"{status} {item.name} {seconds[item.name]:.1f}s", flush=True)
    except KeyboardInterrupt:
        raise  # Ctrl-C reached the tests as well; only wait for their cleanup
    except BaseException:
        for item in running:
            if item.process.is_alive() and item.process.pid is not None:
                os.kill(item.process.pid, signal.SIGINT)
        raise
    finally:
        # Tests use the class fixtures until they end, so wait before removing them.
        for item in running:
            item.process.join()
    return seconds, failed


def run_module(module: ModuleType, *, jobs: int) -> int:
    """Run the tests of ``module`` and return the process exit status."""
    if hasattr(module, "setUpModule") or hasattr(module, "tearDownModule"):
        raise ValueError(f"{module.__name__} has module fixtures, which are not supported")
    cases = list(_flatten(unittest.defaultTestLoader.loadTestsFromModule(module)))
    if not cases:
        print(f"no tests selected in {module.__name__}")
        return 1
    started = time.monotonic()
    errors: list[str] = []
    skipped: list[str] = []
    ready: list[type[unittest.TestCase]] = []
    seconds: dict[str, float] = {}
    failed: list[str] = []
    classes = sorted({type(case) for case in cases}, key=lambda cls: cls.__name__)
    begun: list[type[unittest.TestCase]] = []
    try:
        for cls in classes:
            begun.append(cls)
            try:
                cls.setUpClass()
            except unittest.SkipTest as skip:
                skipped.append(f"{cls.__name__}: {skip}")
            except Exception:
                traceback.print_exc(file=sys.stdout)
                errors.append(f"setUpClass {cls.__name__}")
            else:
                ready.append(cls)
        setup_seconds = time.monotonic() - started
        print(f"class fixtures ready in {setup_seconds:.1f}s", flush=True)
        with tempfile.TemporaryDirectory(prefix="parallel-tests-") as log_dir:
            seconds, failed = _run_cases(
                _longest_first(module, (case for case in cases if type(case) in ready)),
                jobs=jobs,
                log_dir=Path(log_dir),
            )
    finally:
        for cls in reversed(begun):
            if cls in ready:
                try:
                    cls.tearDownClass()
                except Exception:
                    traceback.print_exc(file=sys.stdout)
                    errors.append(f"tearDownClass {cls.__name__}")
            cls.doClassCleanups()
            for error in cls.tearDown_exceptions:
                traceback.print_exception(*error, file=sys.stdout)
                errors.append(f"class cleanup {cls.__name__}")
    print("\nTest durations")
    for name, duration in sorted(seconds.items(), key=lambda item: -item[1]):
        print(f"{duration:.1f}s {name}")
    for reason in skipped:
        print(f"SKIPPED {reason}")
    for name in [*errors, *failed]:
        print(f"FAILED {name}")
    print(
        f"Ran {len(seconds)} of {len(cases)} tests, {jobs} at a time, "
        f"in {time.monotonic() - started:.1f}s: {'FAILED' if errors or failed else 'OK'}"
    )
    return 1 if errors or failed else 0


def _jobs(value: str) -> int:
    jobs = int(value)
    if jobs < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return jobs


def _terminated(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("module", help="test module, such as test_object_store_playbook")
    parser.add_argument("--jobs", type=_jobs, default=DEFAULT_JOBS, help="tests at a time")
    parser.add_argument("--tests-dir", type=Path, default=ROOT / "tests")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(args.tests_dir.resolve()))
    signal.signal(signal.SIGTERM, _terminated)
    return run_module(importlib.import_module(args.module), jobs=args.jobs)


if __name__ == "__main__":
    raise SystemExit(main())
