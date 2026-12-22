import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))

import precompute_ner  # noqa: E402
from ci import cleanup_local_ner_cache  # noqa: E402
from ner_handoff import NerBundle, SCHEMA_VERSION  # noqa: E402


class Response:
    def __init__(self, status, text):
        self.status_code = status
        self.text = text
        self.ok = 200 <= status < 300


class NerTransportTest(unittest.TestCase):
    def setUp(self):
        for name in ("_HTTP_SESSION", "_HTTP_SESSION_KEY"):
            replacement = mock.patch.object(precompute_ner, name, None)
            replacement.start()
            self.addCleanup(replacement.stop)

    @staticmethod
    def requests_module(responses):
        session = SimpleNamespace(post=mock.Mock(side_effect=responses), close=mock.Mock())
        return SimpleNamespace(
            post=session.post, Session=mock.Mock(return_value=session),
            ConnectionError=type("ConnectionError", (Exception,), {}),
            Timeout=type("Timeout", (Exception,), {}),
        )

    def test_transient_gateway_response_is_retried_with_same_batch(self):
        responses = [
            Response(503, "temporary"),
            Response(200, json.dumps({"results": [{"entities": []}]})),
        ]
        requests = self.requests_module(responses)
        with mock.patch.dict(sys.modules, {"requests": requests}), \
                mock.patch.object(precompute_ner.time, "sleep"):
            self.assertEqual(
                precompute_ner._post_bulk("http://gpu", ["אב"]),
                [{"entities": []}],
            )
        post = requests.post
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["json"], post.call_args_list[1].kwargs["json"])

    def test_nontransient_http_error_preserves_status_and_body(self):
        requests = self.requests_module([Response(500, "model exploded")])
        with mock.patch.dict(sys.modules, {"requests": requests}):
            with self.assertRaisesRegex(RuntimeError, "HTTP 500.*model exploded"):
                precompute_ner._post_bulk("http://gpu", ["אב"])

    def test_invalid_json_preserves_bounded_response_diagnostics(self):
        requests = self.requests_module([Response(200, "not-json")])
        with mock.patch.dict(sys.modules, {"requests": requests}):
            with self.assertRaisesRegex(RuntimeError, "invalid.*status=200.*not-json"):
                precompute_ner._post_bulk("http://gpu", ["אב"])


class NerBundleBoundaryTest(unittest.TestCase):
    def test_manifest_binds_character_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ner_manifest.json").write_text(
                json.dumps({
                    "schema_version": SCHEMA_VERSION,
                    "relink_request_id": "a" * 64,
                    "snapshot_sha256": "b" * 64,
                    "engine_fingerprint": "engine",
                    "batch_lines": 100,
                    "batch_chars": 120000,
                    "books": [],
                }),
                encoding="utf-8",
            )
            NerBundle(
                root,
                request_id="a" * 64,
                snapshot_sha256="b" * 64,
                engine_fingerprint="engine",
                changed_books=[],
                expected_batch_lines=100,
                expected_batch_chars=120000,
            )
            with self.assertRaisesRegex(RuntimeError, "character budget"):
                NerBundle(
                    root,
                    request_id="a" * 64,
                    snapshot_sha256="b" * 64,
                    engine_fingerprint="engine",
                    changed_books=[],
                    expected_batch_chars=60000,
                )


class LocalNerCacheCleanupTest(unittest.TestCase):
    def test_cleanup_removes_only_the_exact_completed_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            request = "a" * 64
            sibling = "b" * 64
            (root / "raw-ner" / request).mkdir(parents=True)
            (root / "raw-ner" / sibling).mkdir()
            with mock.patch.object(
                sys,
                "argv",
                [
                    "cleanup_local_ner_cache.py",
                    "--cache-root",
                    str(root),
                    "--request-id",
                    request,
                ],
            ):
                cleanup_local_ner_cache.main()
            self.assertFalse((root / "raw-ner" / request).exists())
            self.assertTrue((root / "raw-ner" / sibling).is_dir())

    @staticmethod
    def run_cleanup(root, request, *extra):
        argv = ["cleanup_local_ner_cache.py", "--cache-root", str(root), "--request-id", request, *extra]
        with mock.patch.object(sys, "argv", argv):
            cleanup_local_ner_cache.main()

    @staticmethod
    def age(path, days):
        stamp = time.time() - days * 86400
        for dirpath, dirnames, filenames in os.walk(path, topdown=False):
            for name in filenames + dirnames:
                os.utime(os.path.join(dirpath, name), (stamp, stamp), follow_symlinks=False)
        os.utime(path, (stamp, stamp), follow_symlinks=False)

    def test_batch_checkpoint_survives_until_the_payload_shipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            request, sibling = "a" * 64, "b" * 64
            for name in (request, sibling):
                (root / name / "source-1-1").mkdir(parents=True)
                (root / f".save-{name}.lock").touch()
            self.run_cleanup(root, request)
            self.assertTrue((root / request / "source-1-1").is_dir())
            self.run_cleanup(root, request, "--drop-batch-checkpoint")
            self.assertFalse((root / request).exists())
            self.assertFalse((root / f".save-{request}.lock").exists())
            self.assertTrue((root / sibling / "source-1-1").is_dir())
            self.assertTrue((root / f".save-{sibling}.lock").exists())

    def test_sweep_removes_only_other_requests_idle_past_the_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            current, stale, fresh, orphan, linked = (c * 64 for c in "abcde")
            for parent in (root, root / "raw-ner"):
                for name in (current, stale, fresh):
                    (parent / name / "source-1-1").mkdir(parents=True)
                    (parent / name / "source-1-1" / "manifest.json").write_text("{}")
            for name in (current, stale, fresh, orphan):
                (root / f".save-{name}.lock").touch()
            (root / "notes").mkdir()
            outside = root / "outside"
            (outside / "keep").mkdir(parents=True)
            (root / linked).symlink_to(outside, target_is_directory=True)
            for entry in [*root.iterdir(), *(root / "raw-ner").iterdir()]:
                if entry.name != "raw-ner":
                    self.age(entry, 30)
            # A fresh file deep inside keeps an otherwise old checkpoint.
            (root / fresh / "source-1-1" / "manifest.json").touch()
            (root / "raw-ner" / fresh / "source-1-1" / "manifest.json").touch()

            self.run_cleanup(root, current, "--max-age-days", "14")

            for parent in (root, root / "raw-ner"):
                self.assertFalse((parent / stale).exists())
                self.assertTrue((parent / fresh).is_dir())
            self.assertFalse((root / "raw-ner" / current).exists())
            self.assertTrue((root / current).is_dir())
            self.assertTrue((root / f".save-{current}.lock").exists())
            self.assertTrue((root / f".save-{fresh}.lock").exists())
            self.assertFalse((root / f".save-{stale}.lock").exists())
            self.assertFalse((root / f".save-{orphan}.lock").exists())
            self.assertTrue((root / "notes").is_dir())
            self.assertTrue((root / linked).is_symlink())
            self.assertTrue((outside / "keep").is_dir())

    def test_sweep_ages_out_recovery_backups_with_their_source_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            current, stale, fresh, active = (c * 64 for c in "abcd")
            backups = root / "raw-ner-backups"
            for name in (current, stale, fresh, active):
                (backups / name / "before-1-1").mkdir(parents=True)
                (backups / name / "before-1-1" / "checkpoint.json").write_text("{}")
                self.age(backups / name, 30)
            # A backup hardlinks old bytes: only its own directory says when it was taken.
            os.utime(backups / fresh)
            # The checkpoint it protects is still being resumed.
            (root / "raw-ner" / active).mkdir(parents=True)

            self.run_cleanup(root, current, "--max-age-days", "14")

            self.assertFalse((backups / stale).exists())
            for name in (current, fresh, active):
                self.assertTrue((backups / name / "before-1-1/checkpoint.json").is_file(), name)

    def payload_store(self, root, ages):
        """One retained payload per (digest letter, days since last use)."""
        workflow = (ROOT / ".github/workflows/relink.yml").read_text(encoding="utf-8")
        step = workflow.split("- name: Remove completed durable local checkpoints", 1)[1].split("- name:", 1)[0]
        self.assertIn('--payload-store "$LINKER_CACHE_DIR/artifact-store-releases"', step)
        self.assertIn('--current-payload "$(tr -d ', step)
        store = root / "artifact-store-releases"
        for letter, days in ages.items():
            (store / (letter * 64)).mkdir(parents=True)
            (store / (letter * 64) / "linker_links.zst").write_text(letter)
            self.age(store / (letter * 64), days)
        return store

    def prune(self, root, store, current):
        self.run_cleanup(root / "cache", "f" * 64, "--max-age-days", "14",
                         "--payload-store", str(store), "--current-payload", current * 64)

    @staticmethod
    def retained(store):
        return "".join(sorted(entry.name[0] for entry in store.iterdir()))

    def test_payload_store_keeps_the_current_the_two_newest_and_everything_recent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = self.payload_store(root, {"a": 90, "b": 80, "c": 30, "d": 20, "e": 60})
            self.prune(root, store, "a")
            self.assertEqual(self.retained(store), "acd")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = self.payload_store(root, {"a": 0, "b": 1, "c": 2, "d": 13, "e": 15})
            self.prune(root, store, "a")
            self.assertEqual(self.retained(store), "abcd")

    def test_payload_a_waiting_build_just_read_is_not_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = self.payload_store(root, {"a": 0, "b": 1, "c": 2, "d": 40})
            payload = store / ("d" * 64) / "linker_links.zst"
            os.utime(payload, (time.time(), payload.stat().st_mtime))  # read, not written
            self.prune(root, store, "a")
            self.assertEqual(self.retained(store), "abcd")

    def test_payload_prune_drops_abandoned_partials_and_never_leaves_the_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = self.payload_store(root, {"a": 0, "b": 40, "c": 50})
            abandoned = store / ("a" * 64) / "linker_links.zst.tmp-1-1"
            live = store / ("a" * 64) / "linker_links.zst.tmp-2-1"
            for path in (abandoned, live):
                path.write_text("partial")
            self.age(abandoned, 30)
            # A directory holding only a partial copy is not one of the two newest payloads.
            (store / ("d" * 64)).mkdir()
            (store / ("d" * 64) / "linker_links.zst.tmp-1-1").write_text("partial")
            self.age(store / ("d" * 64), 20)
            outside = root / "unpublished-payloads"
            outside.mkdir()
            (outside / "linker_links.zst").write_text("only copy")
            (store / ("e" * 64)).symlink_to(outside, target_is_directory=True)
            (store / "notes").mkdir()
            for entry in (store / ("e" * 64), store / "notes", outside):
                self.age(entry, 90)

            self.prune(root, store, "a")

            self.assertFalse(abandoned.exists())
            self.assertTrue(live.exists())
            self.assertEqual({entry.name for entry in store.iterdir()},
                             {"a" * 64, "b" * 64, "c" * 64, "e" * 64, "notes"})
            self.assertTrue((outside / "linker_links.zst").is_file())

    def test_a_prune_error_never_fails_a_published_relink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = self.payload_store(root, {"a": 0})
            with mock.patch.object(cleanup_local_ner_cache, "prune_payload_store", side_effect=OSError("disk")):
                self.prune(root, store, "a")

    def test_unsafe_retention_is_refused_before_any_checkpoint_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            request = "a" * 64
            checkpoint = root / "raw-ner" / request
            checkpoint.mkdir(parents=True)
            for age in ("1", "3", "nan", "inf"):
                with self.subTest(age=age), self.assertRaises(SystemExit) as error:
                    self.run_cleanup(root, request, "--max-age-days", age,
                                     "--payload-store", str(root / "payloads"),
                                     "--current-payload", "b" * 64)
                self.assertEqual(error.exception.code, 2)
                self.assertTrue(checkpoint.is_dir())


if __name__ == "__main__":
    unittest.main()
