"""Installs the per-test cache isolation for unittest discover (pytest gets it from conftest)."""
import functools
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_cache_isolation  # noqa: E402


class EngineCacheIsolationTest(unittest.TestCase):
    def test_a_table_cached_by_one_test_does_not_reach_the_next(self):
        engine = types.ModuleType("link_books")
        source = {"table": "first"}
        engine.table = functools.lru_cache(maxsize=None)(lambda: source["table"])
        seen = []

        class Inner(unittest.TestCase):
            def runTest(self):
                seen.append(engine.table())

        with mock.patch.dict(sys.modules, {"link_books": engine}):
            Inner().run()
            source["table"] = "second"
            Inner().run()
        self.assertEqual(seen, ["first", "second"])


if __name__ == "__main__":
    unittest.main()
