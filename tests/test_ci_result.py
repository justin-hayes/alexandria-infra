from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/ci_result.py"


def needs_payload(results: dict[str, str]) -> str:
    return json.dumps(
        {job: {"result": result, "outputs": {}} for job, result in results.items()}
    )


class CiResultTests(unittest.TestCase):
    def run_ci_result(self, payload: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT)],
            cwd=ROOT,
            input=payload,
            capture_output=True,
            text=True,
            check=False,
        )

    def run_results(
        self, results: dict[str, str], *, plain: bool = False
    ) -> subprocess.CompletedProcess[str]:
        payload = json.dumps(results) if plain else needs_payload(results)
        return self.run_ci_result(payload)

    def test_all_jobs_succeed(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "success",
                "database": "success",
                "object-store": "success",
            }
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_optional_jobs_skipped(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "success",
                "database": "skipped",
                "object-store": "skipped",
            }
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_plain_result_strings_are_accepted(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "success",
                "database": "skipped",
                "object-store": "success",
            },
            plain=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_job_fails(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "success",
                "database": "failure",
                "object-store": "success",
            }
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("database", result.stderr)
        self.assertIn("failure", result.stderr)

    def test_cancelled_job_fails(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "success",
                "database": "success",
                "object-store": "cancelled",
            }
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("object-store", result.stderr)
        self.assertIn("cancelled", result.stderr)

    def test_skipped_validate_fails(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "skipped",
                "database": "success",
                "object-store": "success",
            }
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("validate", result.stderr)
        self.assertIn("skipped", result.stderr)

    def test_failed_changes_with_optional_jobs_skipped_fails(self) -> None:
        result = self.run_results(
            {
                "changes": "failure",
                "validate": "success",
                "database": "skipped",
                "object-store": "skipped",
            }
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("changes", result.stderr)
        self.assertIn("failure", result.stderr)

    def test_missing_job_fails(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "success",
                "object-store": "success",
            }
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing", result.stderr)
        self.assertIn("database", result.stderr)

    def test_unknown_job_fails(self) -> None:
        result = self.run_results(
            {
                "changes": "success",
                "validate": "success",
                "database": "success",
                "object-store": "success",
                "lint": "success",
            }
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lint", result.stderr)


if __name__ == "__main__":
    unittest.main()
