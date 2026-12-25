from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import run_validation as validation_runner  # noqa: E402


CONCURRENT_SHARD_SCRIPT = """\
import os
import pathlib
import sys
import time

coord = pathlib.Path(sys.argv[1])
name = sys.argv[2]
count = int(sys.argv[3])
work_dir = pathlib.Path(os.environ["TMPDIR"])
assert work_dir.is_dir(), "TMPDIR must be an existing per-shard directory"
(work_dir / "shard-marker").write_text(name, encoding="utf-8")
(coord / f"{name}.started").write_text(str(work_dir), encoding="utf-8")
deadline = time.monotonic() + 15
while len(list(coord.glob("*.started"))) < count:
    if time.monotonic() > deadline:
        print("timed out waiting for other shards", file=sys.stderr)
        raise SystemExit(7)
    time.sleep(0.05)
print(f"verbose output from {name}")
"""

OUTCOME_SHARD_SCRIPT = """\
import os
import pathlib
import sys

coord = pathlib.Path(sys.argv[1])
name = sys.argv[2]
exit_code = int(sys.argv[3])
work_dir = pathlib.Path(os.environ["TMPDIR"])
assert work_dir.is_dir(), "TMPDIR must be an existing per-shard directory"
(coord / f"{name}.started").write_text(str(work_dir), encoding="utf-8")
if exit_code:
    print(f"deliberate failure output from {name}", file=sys.stderr)
    print(f"failure context from {name}")
else:
    print(f"success output from {name}")
raise SystemExit(exit_code)
"""

SECRET_ENV_FAILURE_SCRIPT = """\
import os
import pathlib
import sys

coord = pathlib.Path(sys.argv[1])
name = sys.argv[2]
work_dir = pathlib.Path(os.environ["TMPDIR"])
assert work_dir.is_dir(), "TMPDIR must be an existing per-shard directory"
assert os.environ.get("ALEXANDRIA_RUNNER_SENTINEL")
assert os.environ.get("ALEXANDRIA_SHARD_SENTINEL")
(coord / f"{name}.started").write_text(str(work_dir), encoding="utf-8")
print(f"deliberate failure output from {name}", file=sys.stderr)
print(f"failure context from {name}")
raise SystemExit(4)
"""

STARTED_WORKER_SCRIPT = """\
import os
import pathlib
import sys
import time

coord = pathlib.Path(sys.argv[1])
name = sys.argv[2]
work_dir = pathlib.Path(os.environ["TMPDIR"])
assert work_dir.is_dir(), "TMPDIR must be an existing per-shard directory"
(coord / f"{name}.started").write_text(str(work_dir), encoding="utf-8")
resource = coord / f"{name}.resource"
resource.write_text("acquired", encoding="utf-8")
time.sleep(0.3)
try:
    print(f"worker output from {name}")
finally:
    resource.unlink(missing_ok=True)
    (coord / f"{name}.cleaned").write_text("cleaned", encoding="utf-8")
"""


class ValidationRunnerTests(unittest.TestCase):
    def run_stub_shards(
        self,
        shards: list[validation_runner.Shard],
        log_dir: Path,
        work_parent: Path,
    ) -> tuple[int, str]:
        output = io.StringIO()
        code = validation_runner.run_validation(
            shards,
            log_dir=log_dir,
            work_parent=work_parent,
            output=output,
        )
        return code, output.getvalue()

    def test_default_command_runs_four_shards_of_each_suite(self) -> None:
        shards = validation_runner.default_shards()
        self.assertEqual(len(shards), 8)
        self.assertEqual(len({shard.name for shard in shards}), 8)
        database = {
            shard.env["DATABASE_TEST_SHARD"]: shard
            for shard in shards
            if "DATABASE_TEST_SHARD" in shard.env
        }
        object_store = {
            shard.env["OBJECT_STORE_TEST_SHARD"]: shard
            for shard in shards
            if "OBJECT_STORE_TEST_SHARD" in shard.env
        }
        expected = {f"{index}/4" for index in range(1, 5)}
        self.assertEqual(set(database), expected)
        self.assertEqual(set(object_store), expected)
        for shard in database.values():
            self.assertIn("test_database_playbook.py", shard.command)
            self.assertIn("unittest", shard.command)
            self.assertIn("discover", shard.command)
            self.assertIn("-v", shard.command)
            self.assertIn("--durations", shard.command)
            self.assertIn("0", shard.command)
        for shard in object_store.values():
            self.assertIn("test_object_store_playbook.py", shard.command)
            self.assertIn("unittest", shard.command)
            self.assertIn("discover", shard.command)
            self.assertIn("-v", shard.command)
            self.assertIn("--durations", shard.command)
            self.assertIn("0", shard.command)

    def test_default_log_dir_does_not_reuse_an_existing_directory(self) -> None:
        timestamp = datetime(2026, 12, 24, 20, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as temp_text:
            with mock.patch.object(validation_runner, "LOG_ROOT", Path(temp_text)):
                first = validation_runner.create_log_dir(timestamp)
                second = validation_runner.create_log_dir(timestamp)

                self.assertEqual(first.name, "20261224T200000Z")
                self.assertNotEqual(first, second)
                self.assertTrue(first.is_dir())
                self.assertTrue(second.is_dir())

    def test_shards_run_concurrently_with_distinct_work_dirs_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            base = Path(temp_text)
            coord = base / "coord"
            coord.mkdir()
            log_dir = base / "logs"
            work_parent = base / "work"
            names = ("database-1-of-4", "database-2-of-4", "object-store-1-of-4")
            shards = [
                validation_runner.Shard(
                    name=name,
                    env={},
                    command=(
                        sys.executable,
                        "-c",
                        CONCURRENT_SHARD_SCRIPT,
                        str(coord),
                        name,
                        str(len(names)),
                    ),
                )
                for name in names
            ]
            code, summary = self.run_stub_shards(shards, log_dir, work_parent)

            self.assertEqual(code, 0, summary)
            work_dirs: list[Path] = []
            logs: list[Path] = []
            for name in names:
                log_path = log_dir / f"{name}.log"
                self.assertTrue(log_path.is_file(), f"missing log for {name}")
                self.assertIn(
                    f"verbose output from {name}",
                    log_path.read_text(encoding="utf-8"),
                )
                logs.append(log_path)
                work_dir = Path((coord / f"{name}.started").read_text(encoding="utf-8"))
                self.assertTrue(work_dir.name.startswith("ai-validation-"), work_dir)
                work_dirs.append(work_dir)
                self.assertIn(name, summary)
            self.assertEqual(len(set(work_dirs)), len(names))
            self.assertEqual(len(set(logs)), len(names))
            for work_dir in work_dirs:
                self.assertFalse(
                    work_dir.exists(),
                    f"shard work directory was not cleaned: {work_dir}",
                )
            self.assertNotIn("timed out", summary)

    def outcome_shard(
        self, coord: Path, name: str, exit_code: int
    ) -> validation_runner.Shard:
        return validation_runner.Shard(
            name=name,
            env={},
            command=(
                sys.executable,
                "-c",
                OUTCOME_SHARD_SCRIPT,
                str(coord),
                name,
                str(exit_code),
            ),
        )

    def test_default_work_dirs_live_outside_repo_and_are_removed(self) -> None:
        self.assertEqual(validation_runner.LOG_ROOT, ROOT / ".validation-logs")
        self.assertEqual(validation_runner.WORK_ROOT, Path("/var/tmp"))
        with tempfile.TemporaryDirectory() as temp_text:
            base = Path(temp_text).resolve()
            coord = base / "coord"
            coord.mkdir()
            log_root = base / "logs"
            work_root = base / "var-tmp"
            work_root.mkdir()
            names = ("database-1-of-4", "object-store-2-of-4")
            shards = [
                self.outcome_shard(coord, names[0], 0),
                self.outcome_shard(coord, names[1], 3),
            ]
            output = io.StringIO()
            with (
                mock.patch.object(validation_runner, "LOG_ROOT", log_root),
                mock.patch.object(validation_runner, "WORK_ROOT", work_root),
                mock.patch.object(
                    validation_runner, "default_shards", return_value=shards
                ),
                contextlib.redirect_stdout(output),
            ):
                code = validation_runner.main()

            self.assertEqual(code, 1, output.getvalue())
            self.assertNotIn("cleanup error", output.getvalue())
            (log_dir,) = log_root.iterdir()
            work_dirs = [
                Path((coord / f"{name}.started").read_text(encoding="utf-8"))
                for name in names
            ]
            self.assertEqual(len(set(work_dirs)), len(names))
            for work_dir in work_dirs:
                self.assertEqual(
                    work_dir.parent, work_root / f"alexandria-validation-{log_dir.name}"
                )
            self.assertEqual(list(work_root.iterdir()), [])
            self.assertEqual(
                {path.name for path in log_dir.iterdir()},
                {f"{name}.log" for name in names},
            )
            self.assertIn(
                f"failure context from {names[1]}",
                (log_dir / f"{names[1]}.log").read_text(encoding="utf-8"),
            )

    def test_default_work_parent_never_reuses_an_existing_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            work_root = Path(temp_text)
            with mock.patch.object(validation_runner, "WORK_ROOT", work_root):
                first = validation_runner._create_work_parent("20261224T200000Z")
                second = validation_runner._create_work_parent("20261224T200000Z")

            self.assertEqual(first.name, "alexandria-validation-20261224T200000Z")
            self.assertNotEqual(first, second)
            for path in (first, second):
                self.assertEqual(path.parent, work_root)
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)

    def test_default_work_parent_cleanup_failures_are_reported_once(self) -> None:
        name = "database-1-of-4"
        for target, message in (
            ("shutil.rmtree", "could not remove work directory for"),
            ("Path.rmdir", "could not remove work directory parent"),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temp_text:
                base = Path(temp_text)
                coord = base / "coord"
                coord.mkdir()
                work_root = base / "var-tmp"
                work_root.mkdir()
                output = io.StringIO()
                with (
                    mock.patch.object(validation_runner, "WORK_ROOT", work_root),
                    mock.patch(
                        f"run_validation.{target}",
                        side_effect=OSError("simulated cleanup failure"),
                    ),
                ):
                    code = validation_runner.run_validation(
                        [self.outcome_shard(coord, name, 0)],
                        log_dir=base / "logs",
                        output=output,
                    )

                summary = output.getvalue()
                self.assertEqual(code, 1, summary)
                self.assertIn("1 cleanup error(s):", summary)
                self.assertIn(message, summary)
                self.assertTrue((base / "logs" / f"{name}.log").is_file())

    def test_failing_shard_exits_nonzero_names_shard_and_log_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            base = Path(temp_text)
            coord = base / "coord"
            coord.mkdir()
            log_dir = base / "logs"
            work_parent = base / "work"
            outcomes = (
                ("database-1-of-4", 0),
                ("object-store-2-of-4", 3),
            )
            shards = [
                validation_runner.Shard(
                    name=name,
                    env={},
                    command=(
                        sys.executable,
                        "-c",
                        OUTCOME_SHARD_SCRIPT,
                        str(coord),
                        name,
                        str(exit_code),
                    ),
                )
                for name, exit_code in outcomes
            ]
            code, summary = self.run_stub_shards(shards, log_dir, work_parent)

            self.assertNotEqual(code, 0)
            failing_log = log_dir / "object-store-2-of-4.log"
            self.assertIn("object-store-2-of-4", summary)
            self.assertIn(str(failing_log), summary)
            self.assertTrue(failing_log.is_file())
            log_text = failing_log.read_text(encoding="utf-8")
            self.assertIn("deliberate failure output from object-store-2-of-4", log_text)
            self.assertIn("failure context from object-store-2-of-4", log_text)
            self.assertNotIn("deliberate failure output", summary)
            self.assertNotIn("failure context from", summary)
            passing_log = log_dir / "database-1-of-4.log"
            self.assertTrue(passing_log.is_file())
            self.assertIn(
                "success output from database-1-of-4",
                passing_log.read_text(encoding="utf-8"),
            )
            for name, _ in outcomes:
                work_dir = Path((coord / f"{name}.started").read_text(encoding="utf-8"))
                self.assertFalse(
                    work_dir.exists(),
                    f"shard work directory was not cleaned after failure: {work_dir}",
                )

    def test_runner_summary_and_logs_do_not_echo_environment(self) -> None:
        sentinel = "test-runner-sentinel-value-8f3a"
        with mock.patch.dict(os.environ, {"ALEXANDRIA_RUNNER_SENTINEL": sentinel}):
            with tempfile.TemporaryDirectory() as temp_text:
                base = Path(temp_text)
                coord = base / "coord"
                coord.mkdir()
                log_dir = base / "logs"
                work_parent = base / "work"
                shard = validation_runner.Shard(
                    name="database-1-of-4",
                    env={},
                    command=(
                        sys.executable,
                        "-c",
                        OUTCOME_SHARD_SCRIPT,
                        str(coord),
                        "database-1-of-4",
                        "0",
                    ),
                )
                code, summary = self.run_stub_shards([shard], log_dir, work_parent)

                self.assertEqual(code, 0, summary)
                self.assertNotIn(sentinel, summary)
                self.assertNotIn(
                    sentinel,
                    (log_dir / "database-1-of-4.log").read_text(encoding="utf-8"),
                )

    def test_failing_shard_does_not_echo_secret_environment(self) -> None:
        sentinel = "test-runner-failure-sentinel-2c9e"
        with mock.patch.dict(
            os.environ,
            {"ALEXANDRIA_RUNNER_SENTINEL": sentinel},
        ):
            with tempfile.TemporaryDirectory() as temp_text:
                base = Path(temp_text)
                coord = base / "coord"
                coord.mkdir()
                log_dir = base / "logs"
                work_parent = base / "work"
                shard = validation_runner.Shard(
                    name="database-1-of-4",
                    env={"ALEXANDRIA_SHARD_SENTINEL": sentinel},
                    command=(
                        sys.executable,
                        "-c",
                        SECRET_ENV_FAILURE_SCRIPT,
                        str(coord),
                        "database-1-of-4",
                    ),
                )
                code, summary = self.run_stub_shards([shard], log_dir, work_parent)

                self.assertNotEqual(code, 0)
                log_path = log_dir / "database-1-of-4.log"
                self.assertIn(str(log_path), summary)
                self.assertIn("database-1-of-4", summary)
                log_text = log_path.read_text(encoding="utf-8")
                self.assertIn("deliberate failure output", log_text)
                self.assertIn("failure context", log_text)
                self.assertNotIn(sentinel, summary)
                self.assertNotIn(sentinel, log_text)
                work_dir = Path(
                    (coord / "database-1-of-4.started").read_text(encoding="utf-8")
                )
                self.assertFalse(work_dir.exists())

    def test_launch_failure_after_started_worker_reports_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            base = Path(temp_text)
            coord = base / "coord"
            coord.mkdir()
            log_dir = base / "logs"
            work_parent = base / "work"
            first_name = "database-1-of-4"
            second_name = "object-store-1-of-4"
            shards = [
                validation_runner.Shard(
                    name=first_name,
                    env={},
                    command=(
                        sys.executable,
                        "-c",
                        STARTED_WORKER_SCRIPT,
                        str(coord),
                        first_name,
                    ),
                ),
                validation_runner.Shard(
                    name=second_name,
                    env={},
                    command=(sys.executable, "-c", "raise SystemExit(0)"),
                ),
            ]
            real_popen = subprocess.Popen
            launched: list[subprocess.Popen[bytes]] = []

            def fake_popen(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
                if not launched:
                    process = real_popen(*args, **kwargs)
                    launched.append(process)
                    deadline = time.monotonic() + 10
                    while not (coord / f"{first_name}.resource").exists():
                        if time.monotonic() > deadline:
                            process.kill()
                            process.wait()
                            raise AssertionError("worker did not acquire its resource")
                        time.sleep(0.01)
                    return process
                raise OSError("simulated launch failure")

            with mock.patch.object(
                validation_runner.subprocess, "Popen", side_effect=fake_popen
            ):
                code, summary = self.run_stub_shards(shards, log_dir, work_parent)

            self.assertNotEqual(code, 0)
            self.assertIn(second_name, summary)
            self.assertIn(str(log_dir / f"{second_name}.log"), summary)
            self.assertIn("launch error", summary)
            self.assertIn("simulated launch failure", summary)
            self.assertTrue((coord / f"{first_name}.cleaned").is_file())
            self.assertFalse((coord / f"{first_name}.resource").exists())
            first_work_dir = Path(
                (coord / f"{first_name}.started").read_text(encoding="utf-8")
            )
            self.assertFalse(first_work_dir.exists())
            self.assertEqual(list(work_parent.iterdir()), [])
            self.assertIn(
                f"worker output from {first_name}",
                (log_dir / f"{first_name}.log").read_text(encoding="utf-8"),
            )

    def test_cleanup_failure_is_reported_and_other_work_dirs_removed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            base = Path(temp_text)
            coord = base / "coord"
            coord.mkdir()
            log_dir = base / "logs"
            work_parent = base / "work"
            names = ("database-1-of-4", "object-store-1-of-4")
            shards = [
                validation_runner.Shard(
                    name=name,
                    env={},
                    command=(
                        sys.executable,
                        "-c",
                        OUTCOME_SHARD_SCRIPT,
                        str(coord),
                        name,
                        "0",
                    ),
                )
                for name in names
            ]
            real_rmtree = shutil.rmtree
            failing_prefix = "ai-validation-database-1-of-4-"

            def flaky_rmtree(path: object, *args: object, **kwargs: object) -> None:
                if Path(path).name.startswith(failing_prefix):
                    raise OSError("simulated cleanup failure")
                real_rmtree(path, *args, **kwargs)

            with mock.patch.object(
                validation_runner.shutil, "rmtree", side_effect=flaky_rmtree
            ):
                code, summary = self.run_stub_shards(shards, log_dir, work_parent)

            self.assertNotEqual(code, 0)
            failing_work_dir = Path(
                (coord / f"{names[0]}.started").read_text(encoding="utf-8")
            )
            passing_work_dir = Path(
                (coord / f"{names[1]}.started").read_text(encoding="utf-8")
            )
            self.assertTrue(failing_work_dir.exists())
            self.assertFalse(passing_work_dir.exists())
            self.assertIn("cleanup error", summary)
            self.assertIn("simulated cleanup failure", summary)
            self.assertIn(names[0], summary)

    def test_log_open_failure_cleans_work_dir_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            base = Path(temp_text)
            coord = base / "coord"
            coord.mkdir()
            log_dir = base / "logs"
            log_dir.mkdir()
            work_parent = base / "work"
            blocked_name = "database-1-of-4"
            passing_name = "object-store-1-of-4"
            blocked_log = log_dir / f"{blocked_name}.log"
            blocked_log.mkdir()
            shards = [
                validation_runner.Shard(
                    name=blocked_name,
                    env={},
                    command=(sys.executable, "-c", "raise SystemExit(0)"),
                ),
                validation_runner.Shard(
                    name=passing_name,
                    env={},
                    command=(
                        sys.executable,
                        "-c",
                        OUTCOME_SHARD_SCRIPT,
                        str(coord),
                        passing_name,
                        "0",
                    ),
                ),
            ]
            code, summary = self.run_stub_shards(shards, log_dir, work_parent)

            self.assertNotEqual(code, 0)
            self.assertIn(blocked_name, summary)
            self.assertIn(str(blocked_log), summary)
            self.assertIn("could not open log", summary)
            self.assertTrue((log_dir / f"{passing_name}.log").is_file())
            self.assertTrue((coord / f"{passing_name}.started").is_file())
            self.assertFalse((coord / f"{blocked_name}.started").exists())
            self.assertEqual(list(work_parent.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
