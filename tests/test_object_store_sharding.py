from __future__ import annotations

import inspect
import os
import sys
import unittest
from pathlib import Path
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_object_store_playbook as object_store_playbook  # noqa: E402


def _flatten_cases(suite: unittest.TestSuite) -> list[unittest.TestCase]:
    cases: list[unittest.TestCase] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            cases.extend(_flatten_cases(item))
        else:
            cases.append(item)
    return cases


def _case_name(case: unittest.TestCase) -> str:
    class_name, method_name = case.id().rsplit(".", 2)[-2:]
    return f"{class_name}.{method_name}"


def _defined_test_names() -> set[str]:
    loader = unittest.TestLoader()
    names: set[str] = set()
    for _, cls in inspect.getmembers(object_store_playbook, inspect.isclass):
        if (
            issubclass(cls, unittest.TestCase)
            and cls is not unittest.TestCase
            and cls.__module__ == object_store_playbook.__name__
        ):
            names.update(
                f"{cls.__name__}.{name}" for name in loader.getTestCaseNames(cls)
            )
    return names


def _load_cases(selector: str | None) -> list[unittest.TestCase]:
    with mock.patch.dict(os.environ):
        os.environ.pop("OBJECT_STORE_TEST_SHARD", None)
        if selector is not None:
            os.environ["OBJECT_STORE_TEST_SHARD"] = selector
        suite = unittest.TestLoader().loadTestsFromModule(object_store_playbook)
    return _flatten_cases(suite)


class ObjectStoreShardSelectionTests(unittest.TestCase):
    def test_unset_or_empty_selector_selects_every_test(self) -> None:
        expected = _defined_test_names()
        self.assertTrue(expected)
        for selector in (None, ""):
            with self.subTest(selector=selector):
                names = [_case_name(case) for case in _load_cases(selector)]
                self.assertEqual(len(names), len(set(names)))
                self.assertEqual(set(names), expected)

    def test_four_shards_partition_every_test_exactly_once(self) -> None:
        every_test = _defined_test_names()
        seen: dict[str, str] = {}
        for index in range(1, 5):
            shard = f"{index}/4"
            first = [_case_name(case) for case in _load_cases(shard)]
            second = [_case_name(case) for case in _load_cases(shard)]
            self.assertEqual(first, second, f"shard {shard} is not deterministic")
            self.assertTrue(first, f"shard {shard} is empty")
            for name in first:
                self.assertNotIn(
                    name,
                    seen,
                    f"{name} appears in shards {seen.get(name)} and {shard}",
                )
                seen[name] = shard
        self.assertEqual(set(seen), every_test)

    def test_any_shard_count_partitions_every_test_exactly_once(self) -> None:
        every_test = _defined_test_names()
        for count in (1, 3, 5):
            union: set[str] = set()
            for index in range(1, count + 1):
                names = {
                    _case_name(case)
                    for case in _load_cases(f"{index}/{count}")
                }
                self.assertFalse(union & names, f"shard {index}/{count} repeats a test")
                union.update(names)
            self.assertEqual(union, every_test)

    def test_invalid_selectors_are_rejected(self) -> None:
        selectors = (
            "1",
            "1/",
            "/4",
            "a/4",
            "1/b",
            "0/4",
            "5/4",
            "1/0",
            "-1/4",
            "1/4/1",
        )
        for selector in selectors:
            with self.subTest(selector=selector):
                with self.assertRaisesRegex(ValueError, "OBJECT_STORE_TEST_SHARD"):
                    with mock.patch.dict(os.environ):
                        os.environ["OBJECT_STORE_TEST_SHARD"] = selector
                        object_store_playbook.load_tests(
                            unittest.TestLoader(), unittest.TestSuite(), None
                        )


if __name__ == "__main__":
    unittest.main()
