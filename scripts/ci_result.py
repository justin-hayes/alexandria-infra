#!/usr/bin/env python3
"""Decide whether the infrastructure CI checks all passed."""

from __future__ import annotations

import json
import sys
from typing import Any


ACCEPTED_RESULTS = {
    "changes": frozenset({"success"}),
    "validate": frozenset({"success"}),
    "database": frozenset({"success", "skipped"}),
    "object-store": frozenset({"success", "skipped"}),
}


def result_for(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("result")
    return value if isinstance(value, str) else None


def evaluate(raw: str) -> list[str]:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        return [f"input is not valid JSON: {error.msg}"]
    if not isinstance(payload, dict):
        return ["input must be a JSON object of job results"]
    failures = []
    for job in payload:
        if job not in ACCEPTED_RESULTS:
            failures.append(f"unknown job {job!r}")
    for job, accepted in ACCEPTED_RESULTS.items():
        if job not in payload:
            failures.append(f"missing required job {job!r}")
            continue
        result = result_for(payload[job])
        if result not in accepted:
            expected = ", ".join(sorted(accepted))
            failures.append(
                f"job {job!r} returned {result!r}; expected one of {expected}"
            )
    return failures


def main() -> int:
    failures = evaluate(sys.stdin.read())
    for failure in failures:
        print(f"ERROR: {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
