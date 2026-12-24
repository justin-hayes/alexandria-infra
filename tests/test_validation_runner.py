from __future__ import annotations

import io
import os
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
