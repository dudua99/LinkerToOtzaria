"""Live progress distinguishes liveness, observed advancement and unknown work."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import incremental as inc
from link_books import BATCH_CHARS, BATCH_LINES, BookClaim, claim_id
from linker_artifact import BookKey
from ner_handoff import SCHEMA_VERSION, write_json_atomic


class LiveProgressTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.book = BookKey("S", "large")
        self.cid = claim_id(self.book)
        self.item = dict(self.book.to_dict(), hash="a" * 16, ner_ranges=[[0, 1000]], reuse=[])
        self.identity = {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "c" * 40}
        self.environment = mock.patch.dict(os.environ, self.identity)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def reader(self, *, count=1000, labels=("w1",)):
        return inc.LiveBatchProgress(str(self.root), labels, [self.item], 100, "engine",
            {self.cid: count}, {self.cid: set(range(0, count, BATCH_LINES))})

    def row(self, **changed):
        return dict(event="batch", worker="w1", worker_generation="life-one", pid=12,
            run_id="123", run_attempt="2", linker_commit="c" * 40, unix=110,
            source_name="S", canonical_he_title="large", source_book_hash="a" * 16,
            engine_fingerprint="engine", batch_start=0, lines=100, batch_end_line=99) | changed

    def append(self, *rows, label="w1"):
        path = self.root / "logs" / f"perf-{label}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as stream:
            for row in rows:
                stream.write(json.dumps(row) + "\n")

    def test_restored_logs_foreign_attempts_and_duplicate_retries_do_not_advance_twice(self):
        self.append(self.row(batch_start=100))  # even a fresh-looking restored row
        reader = self.reader()
        self.append(self.row(), self.row(worker_generation="new-life"),
                    self.row(batch_start=200, run_attempt="1"), self.row(batch_start=300, unix=90))
        advanced, interval, lag = reader.poll(120, set())
        self.assertEqual((advanced, interval, lag), ({"w1"}, 20, False))
        self.assertEqual(reader.completed_batches, {self.cid: {0: 100}})
        eta = reader.eta({self.cid}, set(), {self.cid: 14400}, 12, "matched")
        self.assertEqual(eta["seconds"], 12960)  # one unsplittable book, never /12
        self.assertEqual(reader.poll(180, set())[0], set())

    def test_read_budget_partial_json_and_rotation_preserve_exact_progress(self):
        reader = self.reader()
        reader.MAX_BYTES = 64
        self.append(self.row())
        observations = []
        for _ in range(30):
            observations.append(reader.poll(120, set()))
            if not observations[-1][2]:
                break
        self.assertTrue(observations[0][2])
        self.assertEqual(reader.completed_batches, {self.cid: {0: 100}})
        path = self.root / "logs/perf-w1.jsonl"
        path.rename(path.with_suffix(".old"))
        self.append(self.row(batch_start=100, unix=180))
        for _ in range(30):
            if not reader.poll(180, set())[2]:
                break
        self.assertEqual(reader.completed_batches, {self.cid: {0: 100, 100: 100}})

    def test_completed_metrics_without_done_marker_leave_finalization_unknown(self):
        reader = self.reader(count=100)
        self.append(self.row())
        reader.poll(120, set())
        eta = reader.eta({self.cid}, set(), {self.cid: 100}, 12, "matched")
        self.assertEqual(eta["status"], "unknown")
        self.assertIsNone(eta["seconds"])
        reader.poll(180, {self.cid})
        self.assertFalse(reader.completed_batches)

    def test_oversized_partial_line_suffix_is_never_a_new_record(self):
        reader = self.reader()
        reader.MAX_BYTES, reader.MAX_LINE = 512, 500
        path = self.root / "logs/perf-w1.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x" * 512 + json.dumps(self.row()).encode() + b"\n"
                         + json.dumps(self.row(batch_start=100)).encode() + b"\n")
        for _ in range(10):
            if not reader.poll(120, set())[2]:
                break
        self.assertEqual(reader.completed_batches, {self.cid: {100: 100}})

    def test_discard_state_resets_on_truncation_and_old_partial_line_is_skipped(self):
        path = self.root / "logs/perf-w1.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"old unfinished prefix")
        reader = self.reader()
        self.append(self.row(), self.row(batch_start=100))
        reader.poll(120, set())
        self.assertEqual(reader.completed_batches, {self.cid: {100: 100}})
        path.write_bytes(b"x" * 512)
        reader.MAX_BYTES, reader.MAX_LINE = 512, 500
        reader.poll(120, set())
        path.write_text(json.dumps(self.row(batch_start=200)) + "\n")
        reader.poll(120, set())
        self.assertEqual(reader.completed_batches, {self.cid: {100: 100, 200: 100}})

    def test_wrong_source_or_engine_cannot_report_observed_activity(self):
        reader = self.reader()
        self.append(self.row(source_book_hash="f" * 16), self.row(engine_fingerprint="other"))
        self.assertEqual(reader.poll(120, set())[0], set())
        self.assertFalse(reader.completed_batches)

    def test_conflicting_batch_extent_disqualifies_cost_fraction(self):
        reader = self.reader()
        self.append(self.row(), self.row(lines=50))
        reader.poll(120, set())
        self.assertIn(self.cid, reader.invalid_books)
        self.assertIsNone(reader.eta({self.cid}, set(), {self.cid: 100}, 1, "matched")["seconds"])

    def test_numeric_overflow_in_optional_history_cannot_break_progress(self):
        reader = self.reader()
        reader.eligible_counts["second"] = 1000
        eta = reader.eta({self.cid, "second"}, set(), {self.cid: 1e308, "second": 1e308}, 1, "matched")
        self.assertIsNone(eta["seconds"])
        self.assertIn("numeric limits", eta["reason"])
        self.assertIn("eta unknown", inc.format_progress(books_done=0, books_total=2, elapsed=60,
            workers_alive=1, workers_replaced=0, eta=eta))

    def test_diagnostic_exception_does_not_change_engine_exit_or_replacement(self):
        run = self.root / "run"
        run.mkdir()
        only = self.root / "books.json"
        only.write_text(json.dumps([self.item]))
        process = mock.Mock(pid=7654321, returncode=0)
        process.wait.return_value = 0
        def spawn(*_args, **_kwargs):
            (run / "done").mkdir(exist_ok=True)
            (run / "done" / self.cid).touch()
            return process
        args = SimpleNamespace(python=sys.executable, snapshot=str(self.root / "unused.db"), repo=str(self.root),
            run_dir=str(run), sef_project=str(self.root), bavli_convention=False, engine_workers=1)
        stats = {}
        with mock.patch.dict(os.environ, {"LINKER_ENGINE_SCOPE_DIR": "", "LINKER_COST_HISTORY": ""}), \
                mock.patch("subprocess.Popen", side_effect=spawn), mock.patch("time.sleep"), \
                mock.patch.object(inc, "_poll_engine_without_reaping", return_value=0), \
                mock.patch.object(inc, "_terminate_owned_group", return_value=True), \
                mock.patch.object(inc.LiveBatchProgress, "poll", side_effect=OSError("diagnostic unavailable")), \
                mock.patch.object(inc, "_log") as log:
            self.assertEqual(inc._run_engine(args, str(only), progress_seconds=0, stats=stats), [0])
        self.assertEqual(stats["workers_replaced"], 0)
        self.assertTrue(any("worker liveness unknown" in call.args[0] for call in log.call_args_list))

    def test_heavy_tail_partial_history_and_no_live_workers_are_explicit(self):
        reader = self.reader()
        eta = reader.eta({self.cid}, set(), {self.cid: 14400}, 12, "matched")
        line = inc.format_progress(books_done=999, books_total=1000, books_adopted=998,
            elapsed=20000, workers_alive=12, workers_replaced=0, eta=eta)
        self.assertIn("eta ~4:00 (cost-weighted, optimistic; cost coverage 1/1)", line)
        partial = reader.eta({self.cid, "unknown"}, set(), {self.cid: 14400}, 12, "matched")
        line = inc.format_progress(books_done=998, books_total=1000, elapsed=20000,
            workers_alive=12, workers_replaced=0, eta=partial)
        self.assertIn("eta unknown (cost coverage 1/2; known work ~4:00, 1 unknown)", line)
        self.assertIsNone(reader.eta({self.cid}, set(), {self.cid: 14400}, 0, "matched")["seconds"])
        short = reader.eta({self.cid}, set(), {self.cid: 0.1}, 12, "matched")
        line = inc.format_progress(books_done=999, books_total=1000, elapsed=20000,
            workers_alive=12, workers_replaced=0, eta=short)
        self.assertIn("eta ~0:01", line)
        self.assertNotIn("~0:00", line)

    def test_only_current_generation_heartbeats_count_and_activity_does_not_claim_idle(self):
        heartbeat = self.root / "hb"
        heartbeat.mkdir()
        for label, modified in (("w1", 110), ("w2", 90), ("pool", 115), ("unknown", 115)):
            path = heartbeat / label
            path.touch()
            os.utime(path, (modified, modified))
        self.assertEqual(inc._alive_worker_labels(str(heartbeat), {"pool"}, 60, 120,
            {"w1", "w2"}, {"w1": 100, "w2": 100}), {"w1"})
        line = inc.format_progress(books_done=1, books_total=2, elapsed=100,
            workers_alive=12, workers_replaced=0,
            activity=dict(advancing=1, unknown=11, interval_seconds=60, claimed_books=1, recovering_books=1))
        self.assertIn("1 with batch progress/60s, 11 activity unknown", line)
        self.assertIn("books 1 claimed, 1 recovering", line)
        self.assertNotIn("11 idle", line)

    def test_claim_recovery_counts_kernel_ownership_not_stale_worker_metadata(self):
        (self.root / "done").mkdir()
        claim = BookClaim.acquire(str(self.root), self.cid)
        self.assertIsNotNone(claim)
        try:
            (self.root / "claim-events").mkdir(exist_ok=True)
            (self.root / "claim-events" / f"recovered-{self.cid}").touch()
            (self.root / "memory/current").mkdir(parents=True)
            # Two worker records may name the same book across a takeover. They
            # cannot manufacture two computing workers from one exclusive claim.
            for label in ("w1", "w2"):
                (self.root / "memory/current" / label).write_text(json.dumps(dict(claim_id=self.cid)))
            self.assertEqual(inc.live_claim_activity(str(self.root), {self.cid}, set(), 100), (1, 1))
        finally:
            claim.release()
        self.assertEqual(inc.live_claim_activity(str(self.root), {self.cid}, set(), 100), (0, 0))


class LiveCostMetadataTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.key = dict(source_name="S", canonical_he_title="book")
        self.item = dict(self.key, hash="a" * 16, ner_ranges=[[0, 10]], reuse=[])
        self.book = dict(schema_version=SCHEMA_VERSION, book=self.key, source_book_hash="a" * 16,
            line_count=10, eligible_line_count=8, ner_ranges=[[0, 10]],
            batches=[dict(batch_start=0, path="payload-not-read.json", size=1, sha256="d" * 64)])
        self.history = self.root / "history.json"
        write_json_atomic(self.history, {"book_costs": [dict(self.key, complete=True,
            source_book_hash="a" * 16, engine_fingerprint="engine", line_count=8, worker_wall_seconds=7200)]})
        self.write_bundle()

    def write_bundle(self):
        size, digest = write_json_atomic(self.root / "book.json", self.book)
        self.manifest = dict(schema_version=SCHEMA_VERSION, relink_request_id="a" * 64,
            snapshot_sha256="b" * 64, engine_fingerprint="engine", batch_lines=BATCH_LINES,
            batch_chars=BATCH_CHARS, books=[dict(book=self.key, manifest_path="book.json", size=size, sha256=digest)])
        write_json_atomic(self.root / "ner_manifest.json", self.manifest)

    def load(self):
        return inc.live_cost_metadata([self.item], str(self.root), str(self.history), "engine", "a" * 64)

    def test_exact_eligible_count_and_descriptor_identity_without_reading_payload_or_snapshot(self):
        with mock.patch.object(inc, "sha256_of_file", side_effect=AssertionError("snapshot must not be read")):
            costs, counts, starts, reason = self.load()
        cid = claim_id(BookKey(**self.key))
        self.assertEqual(costs, {cid: 7200})
        self.assertEqual(counts, {cid: 8})  # the plan has ten rows, only eight eligible
        self.assertEqual(starts, {cid: {0}})
        self.assertEqual(reason, "same-engine historical per-line costs")
        self.assertFalse((self.root / "payload-not-read.json").exists())

    def test_context_escalation_uses_manifest_count_not_short_probe_range(self):
        self.item["ner_ranges"] = [[0, 1]]
        self.item["context_ranges"] = [[0, 10]]
        self.assertEqual(next(iter(self.load()[1].values())), 8)

    def test_corrupt_descriptor_source_mismatch_or_metadata_budget_falls_back(self):
        (self.root / "book.json").write_bytes(b"corrupt")
        self.assertFalse(self.load()[0])
        self.write_bundle()
        self.item["hash"] = "f" * 16
        self.assertFalse(self.load()[0])
        self.item["hash"] = "a" * 16
        self.manifest["books"][0]["size"] = 2 * 1024 * 1024 + 1
        write_json_atomic(self.root / "ner_manifest.json", self.manifest)
        self.assertFalse(self.load()[0])

    def test_edited_book_scales_same_engine_history_by_eligible_lines(self):
        # A relink resolves the books whose source changed: a new hash and line count.
        self.item.update(hash="e" * 16, ner_ranges=[[0, 20]])
        self.book.update(source_book_hash="e" * 16, line_count=20, eligible_line_count=16,
                         ner_ranges=[[0, 20]])
        self.write_bundle()
        costs, counts, _starts, _reason = self.load()
        cid = claim_id(BookKey(**self.key))
        self.assertEqual(counts, {cid: 16})
        self.assertEqual(costs, {cid: 14400})

    def test_other_engine_or_incomplete_history_is_not_used(self):
        # Absolute seconds: an ETA never borrows another engine's speed.
        for changed in (dict(engine_fingerprint="other"), dict(line_count=0), dict(complete=False)):
            row = dict(self.key, complete=True, source_book_hash="a" * 16,
                       engine_fingerprint="engine", line_count=8, worker_wall_seconds=7200) | changed
            write_json_atomic(self.history, {"book_costs": [row]})
            self.assertFalse(self.load()[0])

    def test_carried_history_of_a_run_without_this_book_is_used(self):
        row = dict(self.key, complete=True, source_book_hash="f" * 16,
                   engine_fingerprint="engine", line_count=10, worker_wall_seconds=7200)
        write_json_atomic(self.history, {"book_costs": [], "carried_book_costs": [row]})
        self.assertEqual(self.load()[0], {claim_id(BookKey(**self.key)): 5760})

    def test_absent_or_engine_incompatible_history_avoids_manifest_io(self):
        (self.root / "ner_manifest.json").unlink()
        write_json_atomic(self.history, {"book_costs": [dict(engine_fingerprint="other", complete=True)]})
        self.assertEqual(self.load()[3], "no matching complete historical costs")
        self.history.unlink()
        self.assertEqual(self.load()[3], "no verified cost history")


if __name__ == "__main__":
    unittest.main()
