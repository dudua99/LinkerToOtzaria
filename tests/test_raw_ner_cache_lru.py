import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import precompute_ner as producer


RESULT = [{"entities": []}]


class RawNerCacheLeastRecentlyUsedTest(unittest.TestCase):
    """prune() evicts by mtime; the producer refreshes it on every verified hit."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        environment = mock.patch.dict(os.environ, {
            "LINKER_RAW_NER_CACHE_DIR": temp.name,
            "LINKER_NER_STAGE_FINGERPRINT": "a" * 64,
            "LINKER_RAW_NER_CACHE_MAX_BYTES": "100000",
        })
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("_RAW_CACHE", "_RAW_CACHE_KEY"):
            fresh = mock.patch.object(producer, name, None)
            fresh.start()
            self.addCleanup(fresh.stop)
        self.cache = producer._raw_cache()
        self.hot, self.cold = ["בראשית א א"], ["שמות א א"]
        for texts in (self.hot, self.cold):
            self.assertTrue(self.cache.put(texts, RESULT, lang="he"))
        # Both are past prune()'s grace period, and the entry about to be used is the
        # OLDER write: write-order eviction would remove exactly the wrong one.
        os.utime(self.path(self.hot), (1, 1))
        os.utime(self.path(self.cold), (2, 2))

    def path(self, texts):
        return self.cache._path(self.cache._key(texts, "he"))

    def recognize(self, texts):
        # A hit is served from the cache alone; the model is never probed or called.
        with mock.patch.object(producer, "_wait_for_ner", side_effect=AssertionError("model probed")), \
                mock.patch.object(producer, "_post_bulk", side_effect=AssertionError("model called")):
            return producer._recognize_batch("unused", list(texts), "test")

    def test_a_verified_hit_outlives_a_newer_entry_nobody_used(self):
        self.assertEqual(self.recognize(self.hot), RESULT)
        self.assertGreater(self.path(self.hot).stat().st_mtime, time.time() - 600)
        self.assertEqual(self.path(self.cold).stat().st_mtime, 2)
        # The touched entry is still the same verified entry: mtime is not identity.
        self.assertEqual(self.cache.get(self.hot), RESULT)

        self.cache.max_bytes = self.path(self.hot).stat().st_size
        self.assertEqual(self.cache.prune()["removed"], 1)
        self.assertTrue(self.path(self.hot).exists())
        self.assertFalse(self.path(self.cold).exists())

    def test_a_failed_touch_never_fails_the_hit(self):
        with mock.patch.object(producer.os, "utime", side_effect=PermissionError("read-only cache")):
            self.assertEqual(self.recognize(self.hot), RESULT)
        self.assertEqual(self.path(self.hot).stat().st_mtime, 1)


if __name__ == "__main__":
    unittest.main()
