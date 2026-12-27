from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path


RUNNER = Path(__file__).resolve().parents[1] / "scripts/run_parallel_tests.py"
PRELUDE = """\
import os, pathlib, signal, time, unittest
COORD = pathlib.Path(os.environ["COORD"])
def note(text):
    with open(COORD / "events", "a") as handle:
        handle.write(text + "\\n")
def wait_for(name):
    deadline = time.monotonic() + 15
    while not (COORD / name).exists():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for " + name)
        time.sleep(0.02)
"""


class ParallelTestRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)

    def _command(self, body: str, jobs: int) -> tuple[list[str], dict[str, str]]:
        (self.dir / "stub_module.py").write_text(PRELUDE + textwrap.dedent(body), encoding="utf-8")
        command = [
            sys.executable, "-B", str(RUNNER), "stub_module",
            "--tests-dir", str(self.dir), "--jobs", str(jobs),
        ]
        return command, {**os.environ, "COORD": str(self.dir)}

    def _run(self, body: str, *, jobs: int = 2) -> subprocess.CompletedProcess[str]:
        command, env = self._command(body, jobs)
        return subprocess.run(
            command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=60, check=False,
        )

    def _events(self) -> list[str]:
        path = self.dir / "events"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def test_tests_overlap_and_share_one_class_fixture(self) -> None:
        result = self._run(
            """
            class Cases(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    note("setup"); cls.addClassCleanup(note, "cleanup")
                def test_a(self):
                    (COORD / "a").touch(); wait_for("b"); note("test")
                def test_b(self):
                    (COORD / "b").touch(); wait_for("a"); note("test")
            """
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self._events(), ["setup", "test", "test", "cleanup"])
        self.assertIn("Ran 2 of 2 tests", result.stdout)

    def test_longest_tests_start_first_and_jobs_is_a_limit(self) -> None:
        result = self._run(
            """
            TEST_SECONDS = {"Cases.test_a": 1, "Cases.test_b": 9}
            DEFAULT_TEST_SECONDS = 5
            class Cases(unittest.TestCase):
                def test_a(self): note("start a"); time.sleep(0.1); note("end a")
                def test_b(self): note("start b"); time.sleep(0.1); note("end b")
                def test_c(self): note("start c"); time.sleep(0.1); note("end c")
            """,
            jobs=1,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(
            self._events(), ["start b", "end b", "start c", "end c", "start a", "end a"]
        )

    def test_failures_and_crashes_fail_the_run_with_their_output(self) -> None:
        result = self._run(
            """
            class Cases(unittest.TestCase):
                def test_crash(self): os.kill(os.getpid(), signal.SIGKILL)
                def test_fail(self): os.system("echo child output"); self.fail("deliberate")
                def test_pass(self): pass
            """
        )
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("child output", result.stdout)
        self.assertIn("AssertionError: deliberate", result.stdout)
        self.assertIn("FAILED Cases.test_crash", result.stdout)
        self.assertIn("FAILED Cases.test_fail", result.stdout)
        self.assertIn("PASS Cases.test_pass", result.stdout)

    def test_fixture_errors_fail_the_run_after_cleanup(self) -> None:
        for name, body in {
            "setUpClass Cases": "cls.addClassCleanup(note, 'cleanup'); raise RuntimeError('broken')",
            "class cleanup Cases": "cls.addClassCleanup(note, 'cleanup'); cls.addClassCleanup(int, 'x')",
        }.items():
            with self.subTest(name=name):
                (self.dir / "events").unlink(missing_ok=True)
                result = self._run(
                    f"""
                    class Cases(unittest.TestCase):
                        @classmethod
                        def setUpClass(cls): {body}
                        def test_a(self): pass
                    """
                )
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"FAILED {name}", result.stdout)
                self.assertEqual(self._events(), ["cleanup"])

    def test_load_tests_selection_applies_and_no_tests_is_a_failure(self) -> None:
        body = """
            class Cases(unittest.TestCase):
                def test_a(self): note("a")
                def test_b(self): note("b")
            def load_tests(loader, tests, pattern):
                return unittest.TestSuite(Cases(name) for name in {names})
            """
        result = self._run(body.format(names=["test_b"]))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self._events(), ["b"])
        self.assertEqual(self._run(body.format(names=[])).returncode, 1)

    def test_termination_lets_tests_clean_up_before_the_fixture(self) -> None:
        command, env = self._command(
            """
            class Cases(unittest.TestCase):
                @classmethod
                def setUpClass(cls): cls.addClassCleanup(note, "class cleanup")
                def test_a(self):
                    try:
                        (COORD / "a").touch(); time.sleep(60)
                    finally:
                        time.sleep(0.3); note("test cleanup")
            """,
            1,
        )
        process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 15
        while not (self.dir / "a").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        process.send_signal(signal.SIGTERM)
        self.assertNotEqual(process.wait(timeout=30), 0)
        self.assertEqual(self._events(), ["test cleanup", "class cleanup"])


if __name__ == "__main__":
    unittest.main()
