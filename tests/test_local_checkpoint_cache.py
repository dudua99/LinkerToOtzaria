import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from ci import local_checkpoint_cache as cache


class LocalCheckpointCacheTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.run = self.root / "run"
        self.cache = self.root / "cache"
        self.repo = self.root / "repo"
        self.book = {
            "source_name": "Source",
            "canonical_he_title": "Book",
            "hash": "1" * 16,
            "ner_ranges": [[0, 1]],
            "reuse": [],
        }
        claim = hashlib.sha1(b"Source\0Book").hexdigest()
        self.claim = claim
        (self.run / "checkpoints" / claim).mkdir(parents=True)
        (self.run / "changed_books.json").write_text(
            json.dumps([self.book]), encoding="utf-8"
        )
        (self.run / "checkpoints" / claim / "000000000000.jsonl").write_text(
            '{"record":"exact"}\n', encoding="utf-8"
        )
        (self.run / "done").mkdir()
        (self.run / "done" / claim).write_text("", encoding="utf-8")
        artifact = self.repo / "artifacts" / "Source" / "Book.jsonl"
        artifact.parent.mkdir(parents=True)
        artifact.write_text('{"record":"complete"}\n', encoding="utf-8")
        self.args = argparse.Namespace(
            cache_root=str(self.cache),
            run_dir=str(self.run),
            repo=str(self.repo),
            source_run_id=123,
            source_run_attempt=1,
            request_id="b" * 64,
            parent_run_id=456,
            parent_run_attempt=2,
            snapshot_sha256="c" * 64,
            sefaria_tag="tag-1",
            sefaria_metadata_sha256="d" * 64,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_round_trip_carries_the_ibid_state_beside_its_shard(self):
        # A stateful-ibid book resumes from the state written next to each shard; a
        # durable checkpoint that dropped it would make the book replay from batch 0.
        sidecar = self.run / "checkpoints" / self.claim / "000000000000.ibid.json"
        sidecar.write_text('{"schema":3,"resolved_refs":[]}', encoding="utf-8")
        cache.save(self.args)
        sidecar.unlink()

        cache.restore(self.args)

        self.assertEqual(sidecar.read_text(encoding="utf-8"), '{"schema":3,"resolved_refs":[]}')

    def test_round_trip_restores_plan_shards_and_completed_outputs(self):
        prior = self.run / "checkpoints" / self.claim / "prior.jsonl"
        prior.write_text('{"record":"prior"}\n', encoding="utf-8")
        locks = self.run / "checkpoints" / self.claim / ".batch-locks"
        locks.mkdir()
        (locks / "000000000000.lock").write_text("ephemeral", encoding="utf-8")
        cache.save(self.args)
        (self.run / "changed_books.json").unlink()
        (self.run / "checkpoints" / self.claim / "000000000000.jsonl").unlink()
        (self.run / "done" / "stale").write_text("", encoding="utf-8")

        cache.restore(self.args)

        self.assertEqual(
            json.loads((self.run / "changed_books.json").read_text(encoding="utf-8")),
            [self.book],
        )
        self.assertTrue(
            (self.run / "checkpoints" / self.claim / "000000000000.jsonl").is_file()
        )
        self.assertEqual(
            (self.run / "checkpoints" / self.claim / "prior.jsonl").read_text(
                encoding="utf-8"
            ),
            '{"record":"prior"}\n',
        )
        self.assertFalse(
            (self.run / "checkpoints" / self.claim / ".batch-locks").exists()
        )
        completed = json.loads((self.run / "completed_books.json").read_text(encoding="utf-8"))
        self.assertEqual(completed[0]["claim_id"], self.claim)
        self.assertEqual(completed[0]["artifact"], f"{self.claim}.jsonl")
        self.assertTrue((self.run / "completed_artifacts" / f"{self.claim}.jsonl").is_file())
        self.assertTrue((self.run / "done" / "stale").is_file())

    def test_schema_one_cache_remains_restorable(self):
        cache.save(self.args)
        source = cache.cache_path(self.args)
        (source / "completed_books.json").unlink()
        if (source / "completed_artifacts").is_dir():
            for item in (source / "completed_artifacts").iterdir():
                item.unlink()
            (source / "completed_artifacts").rmdir()
        manifest_path = source / "checkpoint_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["schema_version"] = 1
        manifest["files"] = cache.listed_files(source)
        manifest_path.write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        cache.restore(self.args)
        self.assertFalse((self.run / "completed_books.json").exists())

    def test_digest_tamper_is_rejected(self):
        cache.save(self.args)
        source = cache.cache_path(self.args)
        shard = next((source / "checkpoints").rglob("*.jsonl"))
        shard.write_text("tampered\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "file set/size/digest mismatch"):
            cache.restore(self.args)

    def test_identity_mismatch_is_rejected(self):
        cache.save(self.args)
        self.args.snapshot_sha256 = "e" * 64
        with self.assertRaisesRegex(RuntimeError, "snapshot_sha256 mismatch"):
            cache.restore(self.args)

    def test_unexpected_member_is_rejected(self):
        cache.save(self.args)
        source = cache.cache_path(self.args)
        (source / "claim").mkdir()
        (source / "claim" / "unsafe").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "unsafe/unexpected checkpoint member"):
            cache.restore(self.args)

    def test_standalone_roundtrip_is_explicit_and_has_no_fictitious_parent(self):
        self.args.topology = "standalone"
        self.args.parent_run_id = self.args.parent_run_attempt = 0
        cache.save(self.args)
        cache.restore(self.args)
        manifest = json.loads((cache.cache_path(self.args) / "checkpoint_manifest.json").read_text())
        self.assertEqual(manifest["topology"], "standalone")
        self.assertEqual(manifest["parent_run_id"], 0)
        self.args.topology = "serial"
        with self.assertRaisesRegex(RuntimeError, "topology mismatch"):
            cache.restore(self.args)

    def test_standalone_rejects_parent_coordinates(self):
        self.args.topology = "standalone"
        with self.assertRaisesRegex(RuntimeError, "must not carry a parent"):
            cache.save(self.args)

    def test_periodic_save_reuses_old_cache_inode_but_not_live_shard(self):
        cache.save(self.args)
        relative = Path("checkpoints") / self.claim / "000000000000.jsonl"
        old_inode = (cache.cache_path(self.args) / relative).stat().st_ino
        cache.save(self.args)
        cached = cache.cache_path(self.args) / relative
        self.assertEqual(cached.stat().st_ino, old_inode)
        self.assertNotEqual(cached.stat().st_ino, (self.run / relative).stat().st_ino)
        # An accidental in-place write in the live tree cannot mutate recovery data.
        (self.run / relative).write_text("new data")
        self.assertEqual(cached.read_text(), '{"record":"exact"}\n')

    def _finish_book_during_copy(self, *, marker, failed=False):
        """The worker removes a book's shards while a save is copying the second one."""
        shards = self.run / "checkpoints" / self.claim
        (shards / "000000000001.jsonl").write_text('{"record":"two"}\n', encoding="utf-8")
        done = self.run / "done" / self.claim
        done.unlink()
        copied = []
        real = cache._copy_immutable

        def copy(source, destination, previous=None):
            if source.parent == shards:
                copied.append(source)
                if len(copied) == 2:
                    if marker:
                        done.write_text("", encoding="utf-8")
                    if failed:
                        (self.run / "failed").mkdir()
                        (self.run / "failed" / self.claim).write_text("", encoding="utf-8")
                    shutil.rmtree(shards)
            return real(source, destination, previous)

        return mock.patch.object(cache, "_copy_immutable", side_effect=copy)

    def test_book_finished_while_its_shards_are_copied_is_saved_as_completed(self):
        # Run 36072909683: one finished book failed the whole periodic save.
        error = None
        with self._finish_book_during_copy(marker=True):
            try:
                cache.save(self.args)
            except OSError as caught:
                error = caught
        self.assertIsNone(error)
        saved = cache.cache_path(self.args)
        completed = json.loads((saved / "completed_books.json").read_text(encoding="utf-8"))
        self.assertEqual([book["claim_id"] for book in completed], [self.claim])
        self.assertTrue((saved / "completed_artifacts" / f"{self.claim}.jsonl").is_file())
        # Never a partial shard set: it would read as a gap in the book.
        self.assertFalse((saved / "checkpoints" / self.claim).exists())
        cache.restore(self.args)

    def test_shard_that_vanishes_from_an_unfinished_book_still_fails_the_save(self):
        with self._finish_book_during_copy(marker=False), self.assertRaises(FileNotFoundError):
            cache.save(self.args)
        self.assertFalse(cache.cache_path(self.args).exists())

    def test_shard_that_vanishes_from_a_failed_book_still_fails_the_save(self):
        with self._finish_book_during_copy(marker=True, failed=True), self.assertRaises(FileNotFoundError):
            cache.save(self.args)

    def test_vanished_shard_before_type_check_requires_a_completed_book(self):
        shard = self.run / "checkpoints" / self.claim / "000000000000.jsonl"
        (self.run / "done" / self.claim).unlink()
        original = Path.is_file

        def is_file(path):
            if path == shard and path.exists():
                path.unlink()
            return original(path)

        with mock.patch.object(Path, "is_file", is_file), self.assertRaises(FileNotFoundError):
            cache.save(self.args)
        self.assertFalse(cache.cache_path(self.args).exists())

    def test_new_committed_shards_are_added_on_the_next_save(self):
        cache.save(self.args)
        newer = self.run / "checkpoints" / self.claim / "000000000100.jsonl"
        newer.write_text('{"record":"next"}\n')
        cache.save(self.args)
        newer.unlink()
        cache.restore(self.args)
        self.assertEqual(newer.read_text(), '{"record":"next"}\n')

    def test_interrupted_generation_swap_can_restore_the_last_durable_generation(self):
        cache.save(self.args)
        destination = cache.cache_path(self.args)
        destination.rename(destination.with_name(destination.name + ".previous"))
        cache.restore(self.args)
        self.assertEqual((self.run / "checkpoint_source.txt").read_text(), "source-123-1\n")

    def test_kill_after_each_generation_rename_keeps_a_complete_recovery_candidate(self):
        class Killed(BaseException):
            pass

        # First publication, an ordinary later save, a retry with only .previous,
        # and a retry with only .replacement left by an earlier killed first save.
        for mode, rename_count in (("first", 2), ("canonical", 3),
                                   ("previous", 2), ("replacement", 4)):
            for stop_after in range(1, rename_count + 1):
                with self.subTest(mode=mode, stop_after=stop_after):
                    scenario = self.root / f"{mode}-{stop_after}"
                    run = scenario / "run"
                    shutil.copytree(self.run, run)
                    args = argparse.Namespace(**{**vars(self.args), "run_dir": str(run),
                                                  "cache_root": str(scenario / "cache")})
                    destination = cache.cache_path(args)
                    if mode != "first":
                        cache.save(args)
                        if mode != "canonical":
                            destination.rename(destination.with_name(destination.name + "." + mode))
                    calls = []
                    original_replace = os.replace

                    def replace_and_kill(source, target):
                        original_replace(source, target)
                        target = Path(target)
                        if target.parent == destination.parent and target.name in {
                            destination.name, destination.name + ".replacement", destination.name + ".previous",
                        }:
                            calls.append(target.name)
                            if len(calls) == stop_after:
                                raise Killed()

                    with mock.patch.object(cache.os, "replace", replace_and_kill):
                        with self.assertRaises(Killed):
                            cache.save(args)
                    self.assertEqual(len(calls), stop_after)
                    cache.restore(args)
                    self.assertEqual((run / "checkpoint_source.txt").read_text(), "source-123-1\n")
                    self.assertEqual((run / "checkpoints" / self.claim / "000000000000.jsonl").read_text(),
                                     '{"record":"exact"}\n')
                    # Another successful save must also recover after the injected
                    # failure; repeated cancellation must not strand the generation.
                    cache.save(args)
                    cache.restore(args)

    def test_newest_valid_replacement_wins_and_corrupt_newer_generation_falls_back(self):
        cache.save(self.args)
        newer = self.run / "checkpoints" / self.claim / "000000000100.jsonl"
        newer.write_text('{"record":"new"}\n')
        cache.save(self.args)
        canonical = cache.cache_path(self.args)
        replacement = canonical.with_name(canonical.name + ".replacement")
        canonical.rename(replacement)
        cache.restore(self.args)
        self.assertEqual(newer.read_text(), '{"record":"new"}\n')
        # Only the older complete generation now passes the digest contract.
        (replacement / "checkpoints" / self.claim / newer.name).write_text("corrupt")
        cache.restore(self.args)
        self.assertFalse(newer.exists())

    def test_wrong_identity_replacement_never_supersedes_valid_previous(self):
        cache.save(self.args)
        cache.save(self.args)
        canonical = cache.cache_path(self.args)
        replacement = canonical.with_name(canonical.name + ".replacement")
        canonical.rename(replacement)
        manifest = replacement / "checkpoint_manifest.json"
        value = json.loads(manifest.read_text())
        value["snapshot_sha256"] = "e" * 64
        manifest.write_text(json.dumps(value))
        selected, _, _ = cache._select_generation(self.args)
        self.assertEqual(selected, canonical.with_name(canonical.name + ".previous"))
        cache.restore(self.args)

    def test_generation_sequence_beats_clock_rollback_and_live_temps_are_ignored(self):
        with mock.patch.object(cache.time, "time_ns", return_value=200):
            cache.save(self.args)
        with mock.patch.object(cache.time, "time_ns", return_value=100):
            cache.save(self.args)
        canonical = cache.cache_path(self.args)
        live = canonical.with_name("." + canonical.name + ".uncommitted")
        shutil.copytree(canonical, live)
        path = live / "checkpoint_manifest.json"
        value = json.loads(path.read_text())
        value["generation"] = 1000000
        path.write_text(json.dumps(value))
        selected, manifest, _ = cache._select_generation(self.args)
        self.assertEqual(selected, canonical)
        self.assertEqual(manifest["generation"], 2)
        self.assertEqual(manifest["created_unix_ns"], 100)

    def test_save_and_restore_hold_same_lock_during_hardlink_reuse_and_verified_copy(self):
        import fcntl
        lock = self.cache / f".generation-{self.args.request_id}.lock"
        checked = []

        def assert_locked():
            with lock.open("rb") as stream:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            checked.append(True)

        original_copy = cache._copy_immutable
        original_select = cache._select_generation

        def copy(*args, **kwargs):
            assert_locked()
            return original_copy(*args, **kwargs)

        def select(*args, **kwargs):
            assert_locked()
            return original_select(*args, **kwargs)

        with mock.patch.object(cache, "_copy_immutable", copy):
            cache.save(self.args)
        with mock.patch.object(cache, "_select_generation", select):
            cache.restore(self.args)
        self.assertGreaterEqual(len(checked), 3)


if __name__ == "__main__":
    unittest.main()
