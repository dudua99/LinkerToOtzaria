"""Heavy-book deferral: a book that balloons a resolver is deferred, not dropped.

A few texts grow a worker by many GB inside one book (12.5 GB on 2026-09-03) and
took the WSL VM down four times. The engine now (1) defers such a book between
batches, keeping its finished shards, (2) resolves deferred books only after every
ordinary book is done, at most HEAVY_BOOK_SLOTS at a time, and (3) can bound a
worker's address space so a runaway line ends in a MemoryError inside that worker.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import link_books  # noqa: E402


class _Doc:
    resolved_refs = []


class _Linker:
    def __init__(self):
        self.calls = []

    def bulk_link(self, texts, book_context_refs=None, type_filter=None, **_):
        self.calls.append(list(texts))
        return [_Doc() for _ in texts]


class DeferralTest(unittest.TestCase):
    def test_book_that_grows_past_the_threshold_is_deferred_with_its_shards_kept(self):
        bk = link_books.BookKey("source", "giant")
        lines = [(i, f"שורה {i}", "ספר") for i in range(5)]
        with tempfile.TemporaryDirectory() as tmp:
            checkpoint = os.path.join(tmp, "checkpoint")
            output = os.path.join(tmp, "artifacts", "giant.jsonl")
            first = _Linker()
            # 1 GB at book start, 5 GB after the first batch: +4 GB > 2.5 GB threshold.
            with mock.patch.object(link_books, "BATCH_LINES", 2), \
                    mock.patch.object(link_books, "RSS_CAP", 1e12), \
                    mock.patch.object(link_books, "HEAVY_BOOK_GROWTH_BYTES", 2.5e9), \
                    mock.patch.object(link_books, "worker_memory_bytes", side_effect=[1e9, 5e9, 5e9]):
                with self.assertRaises(link_books.BookDeferred) as ctx:
                    link_books.process_book_checkpointed(
                        first, bk, lines, lambda _l: None, lambda: None, checkpoint, output,
                        lambda _rss, _b: self.fail("deferral must win over recycling"),
                    )
            self.assertEqual(ctx.exception.book_key, bk)
            self.assertEqual(ctx.exception.growth_bytes, 4e9)
            self.assertEqual(first.calls, [["שורה 0", "שורה 1"]])
            self.assertTrue(os.path.exists(os.path.join(checkpoint, "000000000000.jsonl")))
            self.assertFalse(os.path.exists(output), "partial book became publicly visible")

            # Heavy phase: same book, deferral disabled, resumes from the kept shard.
            second = _Linker()
            with mock.patch.object(link_books, "BATCH_LINES", 2), \
                    mock.patch.object(link_books, "RSS_CAP", 1e12), \
                    mock.patch.object(link_books, "worker_memory_bytes", return_value=9e9):
                count, words = link_books.process_book_checkpointed(
                    second, bk, lines, lambda _l: None, lambda: None, checkpoint, output,
                    lambda _rss, _b: self.fail("unexpected recycle"), defer_when_heavy=False,
                )
            self.assertEqual(second.calls, [["שורה 2", "שורה 3"], ["שורה 4"]])
            self.assertEqual((count, words), (0, 10))
            self.assertTrue(os.path.exists(output))

    def test_heavy_phase_uses_its_own_recycle_cap(self):
        # Under a slot the ordinary cap (1 byte here) must not recycle the worker;
        # the heavy cap (huge) governs, so the book completes in one life.
        bk = link_books.BookKey("source", "deferred")
        lines = [(i, f"שורה {i}", "ספר") for i in range(3)]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(link_books, "BATCH_LINES", 2), \
                    mock.patch.object(link_books, "RSS_CAP", 1), \
                    mock.patch.object(link_books, "worker_memory_bytes", return_value=5e9):
                count, _ = link_books.process_book_checkpointed(
                    _Linker(), bk, lines, lambda _l: None, lambda: None,
                    os.path.join(tmp, "cp"), os.path.join(tmp, "out.jsonl"),
                    lambda _rss, _b: self.fail("ordinary cap must not apply under a slot"),
                    defer_when_heavy=False, recycle_cap=1e12,
                )
            self.assertEqual(count, 0)

    def test_uncollected_batch_garbage_does_not_defer(self):
        # Growth is judged after a collection: 1 GB at start, 5 GB of mostly cyclic
        # garbage after the batch, 1.5 GB once collected -> not a heavy book.
        bk = link_books.BookKey("source", "garbage")
        lines = [(i, f"שורה {i}", "ספר") for i in range(2)]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(link_books, "BATCH_LINES", 2), \
                    mock.patch.object(link_books, "RSS_CAP", 1e12), \
                    mock.patch.object(link_books, "GC_EVERY_BATCHES", 1000), \
                    mock.patch.object(link_books, "HEAVY_BOOK_GROWTH_BYTES", 2.5e9), \
                    mock.patch.object(link_books, "worker_memory_bytes", side_effect=[1e9, 5e9, 1.5e9]):
                count, _ = link_books.process_book_checkpointed(
                    _Linker(), bk, lines, lambda _l: None, lambda: None,
                    os.path.join(tmp, "cp"), os.path.join(tmp, "out.jsonl"),
                    lambda _rss, _b: self.fail("unexpected recycle"),
                )
            self.assertEqual(count, 0)

    def test_growth_below_the_threshold_does_not_defer(self):
        bk = link_books.BookKey("source", "normal")
        lines = [(i, f"שורה {i}", "ספר") for i in range(3)]
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(link_books, "BATCH_LINES", 2), \
                    mock.patch.object(link_books, "RSS_CAP", 1e12), \
                    mock.patch.object(link_books, "HEAVY_BOOK_GROWTH_BYTES", 2.5e9), \
                    mock.patch.object(link_books, "worker_memory_bytes", return_value=1e9):
                count, _ = link_books.process_book_checkpointed(
                    _Linker(), bk, lines, lambda _l: None, lambda: None,
                    os.path.join(tmp, "cp"), os.path.join(tmp, "out.jsonl"),
                    lambda _rss, _b: self.fail("unexpected recycle"),
                )
            self.assertEqual(count, 0)


class CollectionTest(unittest.TestCase):
    """A full collection costs seconds on a loaded library: near the cap it waits for growth."""

    def test_collection_state_is_shared_across_books_in_one_worker(self):
        with mock.patch.object(link_books, "_MEMORY_AFTER_GC", 895):
            # Each small book starts its batch counter again; it must not trigger
            # another collection merely because it is the next book.
            for _ in range(10):
                self.assertFalse(link_books.collection_due(900, 1000, 1))
            self.assertTrue(link_books.collection_due(915, 1000, 1))

    def test_a_collection_can_avoid_recycling_and_reports_the_collected_memory(self):
        bk = link_books.BookKey("source", "garbage-near-cap")
        metrics = []
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(link_books, "BATCH_LINES", 2), \
                mock.patch.object(link_books, "RSS_CAP", 1000), \
                mock.patch.object(link_books, "GC_EVERY_BATCHES", 20), \
                mock.patch.object(link_books, "_MEMORY_AFTER_GC", None), \
                mock.patch.object(link_books, "worker_memory_bytes", side_effect=[500, 1005, 995, 999]), \
                mock.patch("gc.collect", return_value=7) as collect:
            count, _ = link_books.process_book_checkpointed(
                _Linker(), bk, [(i, f"שורה {i}", "ספר") for i in range(4)],
                lambda _: None, lambda: None, os.path.join(tmp, "cp"),
                os.path.join(tmp, "out.jsonl"),
                lambda *_: self.fail("collected memory is below the recycle cap"),
                metric_log=metrics.append)
            self.assertEqual(count, 0)
            collect.assert_called_once_with()
        self.assertEqual([row["gc_collected"] for row in metrics], [7, 0])
        self.assertEqual([row["rss_bytes"] for row in metrics], [995, 999])

    def run_batches(self, memory, cap=1000):
        """The 1-based batches after which a collection ran; ``memory``: (before, after) of each batch."""
        patch = mock.patch.object(link_books, "_MEMORY_AFTER_GC", None)
        patch.start()
        self.addCleanup(patch.stop)
        collected = []
        for batch, (before, after) in enumerate(memory, 1):
            if link_books.collection_due(before, cap, batch):
                with mock.patch.object(link_books, "worker_memory_bytes", return_value=after):
                    self.assertEqual(link_books.collect_garbage()[1], after)
                collected.append(batch)
        return collected

    def test_steady_memory_near_the_cap_is_collected_once(self):
        self.assertEqual(self.run_batches([(900, 895)] * 19), [1])

    def test_growth_near_the_cap_is_collected(self):
        self.assertEqual(self.run_batches([(810, 810), (820, 0), (829, 0), (830, 815), (834, 0), (835, 820)]), [1, 4, 6])

    def test_growth_is_measured_from_the_lowest_memory_since(self):
        self.assertEqual(self.run_batches([(900, 900), (805, 0), (830, 806)]), [1, 3])

    def test_the_periodic_collection_stays(self):
        self.assertEqual(self.run_batches([(100, 100)] * 45), [20, 40])

    def test_a_recycle_is_judged_on_collected_memory(self):
        self.assertEqual(self.run_batches([(990, 990), (1001, 995), (1001, 1001)]), [1, 2, 3])


class OrderingAndMarkersTest(unittest.TestCase):
    def test_partition_puts_deferred_books_after_ordinary_ones_and_skips_done(self):
        books = [link_books.BookKey("s", f"b{i}") for i in range(4)]
        with tempfile.TemporaryDirectory() as run:
            os.makedirs(os.path.join(run, "done"))
            open(os.path.join(run, "done", link_books.claim_id(books[0])), "w").close()
            link_books.mark_heavy(run, link_books.claim_id(books[2]), books[2], 3_000_000_000, "test")
            normal, heavy = link_books.partition_pending(books, run)
            self.assertEqual(normal, [books[1], books[3]])
            self.assertEqual(heavy, [books[2]])
            marker = link_books.heavy_marker_path(run, link_books.claim_id(books[2]))
            self.assertTrue(os.path.exists(marker))
            import json
            with open(marker, encoding="utf-8") as fh:
                payload = json.load(fh)
            self.assertEqual(payload["canonical_he_title"], "b2")
            self.assertEqual(payload["growth_bytes"], 3_000_000_000)

    def test_marked_book_waits_for_the_heavy_phase_even_when_seen_by_a_peer(self):
        # The OOM scenario: worker A defers X, worker B (still walking its ordinary
        # list) meets X's marker a moment later. B must skip it - not take a slot and
        # run it at the heavy cap beside ten ordinary workers.
        bk = link_books.BookKey("s", "x")
        cid = link_books.claim_id(bk)
        with tempfile.TemporaryDirectory() as run:
            self.assertEqual(link_books.gate_heavy_book(run, cid, heavy_phase=False), "normal")
            link_books.mark_heavy(run, cid, bk, 900_000_000, "test")
            self.assertEqual(link_books.gate_heavy_book(run, cid, heavy_phase=False), "skip")
            self.assertEqual(link_books.gate_heavy_book(run, cid, heavy_phase=True), "heavy")

    def test_memory_error_is_recognised_through_process_batch_wrapping(self):
        try:
            try:
                raise MemoryError("boom")
            except MemoryError as inner:
                raise RuntimeError("line 7 failed to link: MemoryError: boom") from inner
        except RuntimeError as wrapped:
            self.assertTrue(link_books.is_memory_error(wrapped))
        self.assertTrue(link_books.is_memory_error(MemoryError()))
        self.assertFalse(link_books.is_memory_error(RuntimeError("other")))


@unittest.skipUnless(sys.platform.startswith("linux"), "flock/RLIMIT_AS are POSIX")
class HeavySlotAndLimitTest(unittest.TestCase):
    def test_slots_bound_concurrency_and_are_reusable(self):
        with tempfile.TemporaryDirectory() as run:
            first = link_books.HeavySlot.acquire(run, 2)
            second = link_books.HeavySlot.acquire(run, 2)
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            self.assertNotEqual(first.path, second.path)
            # flock is per open file description, so exclusion holds against a child
            # AND against this process's own next acquire (a leaked slot fd would block
            # the leaker itself - which is why the worker loop releases in `finally`).
            self.assertIsNone(link_books.HeavySlot.acquire(run, 2))
            pid = os.fork()
            if pid == 0:
                third = link_books.HeavySlot.acquire(run, 2)
                os._exit(0 if third is None else 1)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.WEXITSTATUS(status), 0, "third acquire must fail while two are held")
            first.release()
            pid = os.fork()
            if pid == 0:
                freed = link_books.HeavySlot.acquire(run, 2)
                os._exit(0 if freed is not None else 1)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.WEXITSTATUS(status), 0, "a released slot is available again")
            second.release()

    def test_address_space_limit_applies_within_the_hard_limit(self):
        import resource
        pid = os.fork()
        if pid == 0:  # never lower the test process's own limit
            applied = link_books.apply_address_space_limit(40 * 1024 ** 3)
            soft, _hard = resource.getrlimit(resource.RLIMIT_AS)
            os._exit(0 if applied == soft == 40 * 1024 ** 3 else 1)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.WEXITSTATUS(status), 0)
        self.assertEqual(link_books.apply_address_space_limit(0), 0)

    def test_address_space_limit_is_refused_when_the_baseline_image_crowds_it(self):
        import resource
        notes = []
        before = resource.getrlimit(resource.RLIMIT_AS)
        # This process already maps far more than 2 KiB: the ceiling would MemoryError
        # every allocation, so it must be refused, logged, and leave the limit alone.
        self.assertEqual(link_books.apply_address_space_limit(2048, notes.append), 0)
        self.assertEqual(resource.getrlimit(resource.RLIMIT_AS), before)
        self.assertEqual(len(notes), 1)
        self.assertIn("refused", notes[0])
        self.assertGreater(link_books.virtual_bytes(), 2048)


if __name__ == "__main__":
    unittest.main()
