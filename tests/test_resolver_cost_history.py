"""Historical resolver costs must reach the runs that can use them.

A relink restores the previous release's perf_summary.json as LINKER_COST_HISTORY.
An incremental relink resolves exactly the books whose source changed, and a full
relink happens because the engine changed, so hints bound to the exact source hash,
eligible line count and engine never matched: every relink logged
"resolver scheduling: 0 verified historical book cost(s)". A run that resolved no
book also published an empty history. The summaries here come from the real
finalize step over the records link_books writes. Hints only order work.
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from ci.finalize_perf_summary import finalize
import link_books as lb

ENGINE = "dump=d;engine_src=1111111111111111;policy=drop;bavli=0"
NEW_ENGINE = "dump=d;engine_src=2222222222222222;policy=drop;bavli=0"


def write_resolver_run(run_dir, run_id, engine, books):
    """The perf records of a raw-NER resolver run, in link_books' shape."""
    identity = dict(run_id=str(run_id), run_attempt="1", linker_commit="c" * 40)
    envelope = dict(identity, worker="w01", pid=7, worker_generation="g")
    rows = []
    for title, source_hash, lines, seconds in books:
        for start in range(0, lines, lb.BATCH_LINES):
            count = min(lb.BATCH_LINES, lines - start)
            span = seconds * count / lines
            rows.append(dict(
                envelope, unix=1000.0, event="batch", source_name="Sefaria",
                canonical_he_title=title, batch_start=start, batch_end_line=start + count - 1,
                lines=count, chars=40 * count, words=8 * count, context_seconds=0.0,
                resolve_seconds=span, mapping_seconds=0.0, process_cpu_seconds=span, links=0,
                source_book_hash=source_hash, engine_fingerprint=engine,
                resolve_detail_seconds={"bulk_link": span}, ner_entities=count, ner_empty_lines=0,
                write_fsync_seconds=0.0, gc_seconds=0.0, gc_collected=0, rss_bytes=1,
                memory_kind="private",
            ))
        rows.append(dict(
            envelope, unix=1001.0, event="book_done", source_name="Sefaria",
            canonical_he_title=title, source_book_hash=source_hash, engine_fingerprint=engine,
            total_book_lines=lines, eligible_line_count=lines, book_elapsed_s=seconds, links=0,
        ))
    (run_dir / "perf").mkdir(parents=True, exist_ok=True)
    (run_dir / "perf/identity.json").write_text(
        json.dumps(dict(identity, engine_fingerprint=engine)), encoding="utf-8")
    if rows:
        (run_dir / "logs").mkdir(parents=True, exist_ok=True)
        (run_dir / "logs/perf-w01.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


class ResolverCostHistoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # "dense" is short but citation-heavy: it costs more than the long book.
        self.first = self.publish("first", 1, ENGINE, [
            ("long", "a" * 16, 100, 10.0), ("dense", "b" * 16, 20, 200.0)])

    def publish(self, name, run_id, engine, books, history=None):
        """Finalize one run as relink.yml does; its summary is the next run's history."""
        workspace = self.root / name
        run_dir = workspace / "run"
        run_dir.mkdir(parents=True)
        if history is not None:
            shutil.copyfile(history, run_dir / "previous_perf_summary.json")
        write_resolver_run(run_dir, run_id, engine, books)
        finalize(run_dir, workspace)
        return run_dir / "perf_summary.json"

    def schedule(self, history, books):
        """link_books' order for the run; neither source hashes nor engine enter it."""
        counts = {("Sefaria", title): lines for title, (_hash, lines) in books.items()}
        costs = lb.verified_book_costs(history, counts)
        keys = [lb.BookKey("Sefaria", title) for title in sorted(books)]
        order = [book.canonical_he_title for book in lb.largest_books_first(keys, counts, costs)]
        return costs, order

    def test_edited_books_keep_their_measured_cost_per_line(self):
        costs, order = self.schedule(self.first, {"long": ("c" * 16, 110), "dense": ("d" * 16, 24)})
        self.assertEqual(order, ["dense", "long"])
        self.assertAlmostEqual(costs[("Sefaria", "dense")], 240.0)
        self.assertAlmostEqual(costs[("Sefaria", "long")], 11.0)

    def test_full_relink_after_an_engine_change_still_orders_by_measured_cost(self):
        # The resolver of a full relink runs NEW_ENGINE; ranking only needs one unit.
        costs, order = self.schedule(self.first, {"long": ("a" * 16, 100), "dense": ("b" * 16, 20)})
        self.assertEqual(order, ["dense", "long"])
        self.assertEqual(len(costs), 2)

    def test_run_without_resolver_work_does_not_erase_the_history(self):
        idle = self.publish("idle", 2, ENGINE, [], history=self.first)
        costs, order = self.schedule(idle, {"long": ("c" * 16, 110), "dense": ("d" * 16, 24)})
        self.assertEqual(order, ["dense", "long"])
        self.assertEqual(len(costs), 2)

    def test_partial_run_carries_the_books_it_did_not_resolve(self):
        second = self.publish("second", 2, ENGINE, [("dense", "d" * 16, 24, 120.0)], history=self.first)
        costs, order = self.schedule(second, {"long": ("e" * 16, 110), "dense": ("f" * 16, 24)})
        self.assertEqual(order, ["dense", "long"])
        self.assertAlmostEqual(costs[("Sefaria", "dense")], 120.0)  # the newest measurement wins
        self.assertAlmostEqual(costs[("Sefaria", "long")], 11.0)

    def test_engine_change_restarts_the_history_in_the_new_engine_units(self):
        second = self.publish("second", 2, NEW_ENGINE, [("dense", "d" * 16, 24, 120.0)], history=self.first)
        summary = json.loads(second.read_text(encoding="utf-8"))
        self.assertEqual(summary["carried_book_costs"], [])
        costs, _order = self.schedule(second, {"long": ("e" * 16, 110), "dense": ("f" * 16, 24)})
        self.assertEqual(set(costs), {("Sefaria", "dense")})

    def test_restored_history_is_a_hint_not_a_gap_in_this_run(self):
        corrupt = self.root / "corrupt.json"
        corrupt.write_text("{", encoding="utf-8")
        summary = json.loads(self.publish("third", 3, ENGINE, [("dense", "d" * 16, 24, 120.0)],
                                          history=corrupt).read_text(encoding="utf-8"))
        self.assertEqual(summary["carried_book_costs"], [])
        self.assertEqual(summary["diagnostics"]["issue_count"], 0)


if __name__ == "__main__":
    unittest.main()
