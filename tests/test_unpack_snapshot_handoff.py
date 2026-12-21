import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).parents[1] / "ci" / "unpack_snapshot_handoff.py"
SPEC = importlib.util.spec_from_file_location("unpack_snapshot_handoff", SCRIPT)
handoff = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(handoff)

POSIX = sys.platform != "win32"


def compress(data: bytes) -> bytes:
    return subprocess.run(["zstd", "-q", "-c"], input=data, capture_output=True, check=True).stdout


@unittest.skipUnless(shutil.which("zstd"), "the handoff is decompressed by the zstd CLI")
class UnpackSnapshotHandoffTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.handoff = self.root / "handoff" / "lines_snapshot.db.zst"
        self.handoff.parent.mkdir()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.destination = self.inputs / "lines_snapshot.db"
        # Several read chunks, so a digest over only the first one cannot pass.
        self.snapshot = os.urandom(3 * handoff.CHUNK_BYTES + 12345)
        self.compressed = compress(self.snapshot)
        self.handoff.write_bytes(self.compressed)
        self.sha = hashlib.sha256(self.compressed).hexdigest()

    def leftovers(self):
        return sorted(path.name for path in self.inputs.iterdir() if path != self.destination)

    def test_verified_handoff_is_decompressed_in_place_without_a_copy(self):
        self.destination.write_bytes(b"stale snapshot from a crashed run")
        self.assertIsNone(handoff.unpack(self.handoff, self.sha, self.destination))
        self.assertEqual(self.destination.read_bytes(), self.snapshot)
        # Nothing but the .db lands in the workspace: no .zst copy, no temporary.
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.handoff.read_bytes(), self.compressed)

    def test_digest_mismatch_publishes_nothing_and_keeps_no_partial_output(self):
        stale = b"stale snapshot from a crashed run"
        self.destination.write_bytes(stale)
        reason = handoff.unpack(self.handoff, "0" * 64, self.destination)
        self.assertIn("not the pinned", reason)
        self.assertEqual(self.destination.read_bytes(), stale)
        self.assertEqual(self.leftovers(), [])

    def test_bytes_that_hash_right_but_do_not_decompress_are_rejected(self):
        truncated = self.compressed[: len(self.compressed) // 2]
        for name, data in (("garbage", b"not a zstd frame"), ("truncated", truncated)):
            with self.subTest(name):
                self.handoff.write_bytes(data)
                reason = handoff.unpack(self.handoff, hashlib.sha256(data).hexdigest(), self.destination)
                self.assertIn("zstd exited", reason)
                self.assertFalse(self.destination.exists())
                self.assertEqual(self.leftovers(), [])

    def test_missing_unreadable_or_malformed_inputs_are_rejected(self):
        self.assertIn("cannot open", handoff.unpack(self.root / "absent.zst", self.sha, self.destination))
        self.assertIsNotNone(handoff.unpack(self.handoff.parent, self.sha, self.destination))
        self.assertIn("64 lowercase hex", handoff.unpack(self.handoff, self.sha.upper(), self.destination))
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.leftovers(), [])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs are POSIX")
    def test_a_fifo_at_the_handoff_path_fails_fast_instead_of_hanging(self):
        fifo = self.root / "fifo.zst"
        os.mkfifo(fifo)
        self.assertIn("not a regular file", handoff.unpack(fifo, self.sha, self.destination))
        self.assertEqual(self.leftovers(), [])

    def test_missing_zstd_is_a_rejection_not_a_crash(self):
        with mock.patch.object(handoff.subprocess, "Popen", side_effect=FileNotFoundError("zstd")):
            self.assertIn("FileNotFoundError", handoff.unpack(self.handoff, self.sha, self.destination))
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.leftovers(), [])

    @unittest.skipUnless(POSIX, "an open file keeps its inode only on POSIX")
    def test_handoff_replaced_or_pruned_after_open_cannot_change_what_was_verified(self):
        # The SeforimLibrary side prunes old handoffs and mv -f's new ones into place.
        # Whatever happens to the PATH after the open, the bytes hashed are the bytes
        # decompressed, because one descriptor feeds both.
        def replace():
            staged = self.root / "new.zst"
            staged.write_bytes(compress(b"a different snapshot"))
            os.replace(staged, self.handoff)

        def prune():
            self.handoff.unlink()
            self.handoff.parent.rmdir()

        real_fstat = os.fstat
        for mutate in (replace, prune):
            with self.subTest(mutate.__name__):
                self.handoff.parent.mkdir(exist_ok=True)
                self.handoff.write_bytes(self.compressed)
                self.destination.unlink(missing_ok=True)
                pending = [mutate]

                def fstat_then_mutate(fd):
                    result = real_fstat(fd)
                    while pending:
                        pending.pop()()
                    return result

                with mock.patch.object(handoff.os, "fstat", side_effect=fstat_then_mutate):
                    self.assertIsNone(handoff.unpack(self.handoff, self.sha, self.destination))
                self.assertFalse(pending)
                self.assertEqual(self.destination.read_bytes(), self.snapshot)

    def test_cli_exit_status_and_reason(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(handoff.main([str(self.handoff), "f" * 64, str(self.destination)]), 1)
        self.assertIn("same-host snapshot handoff rejected:", stderr.getvalue())
        self.assertFalse(self.destination.exists())
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(handoff.main([str(self.handoff), self.sha, str(self.destination)]), 0)
        self.assertEqual(self.destination.read_bytes(), self.snapshot)


if __name__ == "__main__":
    unittest.main()
