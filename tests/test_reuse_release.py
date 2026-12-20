import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))
import reuse_release  # noqa: E402

PAYLOAD = "a" * 64
FINGERPRINT = "dump=1;policy=drop;bavli=0"


class ReuseReleaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        meta = {
            "schema_version": 3,
            "snapshot": {"sha256": "b" * 64, "book_count": 2},
            "sefaria": {"export_tag": "tag-1"},
            "engine": {"ambiguity_policy": "drop", "bavli_convention": False,
                       "fingerprint": FINGERPRINT},
            "generated_at": "2026-01-01T00:00:00Z",
        }
        self.meta = self.tmp / "meta.json"
        self.meta.write_text(json.dumps(meta), encoding="utf-8")
        meta_sha = hashlib.sha256(self.meta.read_bytes()).hexdigest()
        self.tag = "linker-release-sha256-" + "c" * 64
        self.published = self.tmp / "published_release.json"
        self.published.write_text(json.dumps({
            "schema_version": 1, "release_tag": self.tag,
            "payload_sha256": PAYLOAD, "meta_sha256": meta_sha}), encoding="utf-8")
        self.plan = {"changed": [], "removed": [], "snapshot_sha256": "b" * 64,
                     "current_books": [{}, {}]}
        self.release = {"draft": False, "assets": [
            {"name": "linker_links.zst", "digest": "sha256:" + PAYLOAD},
            {"name": "meta.json", "digest": "sha256:" + meta_sha}]}

    def decide(self, **override):
        plan = {**self.plan, **override.pop("plan", {})}
        args = dict(sefaria_tag="tag-1", fingerprint=FINGERPRINT)
        args.update(override)
        return reuse_release.decide(plan, self.meta, self.published, **args)

    def test_identical_lineage_and_empty_delta_reuses(self):
        published, _ = self.decide()
        self.assertEqual(published["release_tag"], self.tag)
        self.assertIsNone(reuse_release.release_matches(self.release, published))

    def test_any_changed_or_removed_book_forces_the_full_path(self):
        self.assertIsNone(self.decide(plan={"changed": [{}]})[0])
        self.assertIsNone(self.decide(plan={"removed": [{}]})[0])

    def test_each_lineage_field_must_match_exactly(self):
        self.assertIsNone(self.decide(sefaria_tag="tag-2")[0])
        self.assertIsNone(self.decide(fingerprint=FINGERPRINT + ";x")[0])
        self.assertIsNone(self.decide(plan={"snapshot_sha256": "d" * 64})[0])
        self.assertIsNone(self.decide(plan={"current_books": [{}]})[0])

    def test_no_published_file_is_a_plain_no(self):
        self.published.unlink()
        self.assertIsNone(self.decide()[0])

    def test_meta_not_committed_with_the_pointer_is_refused(self):
        self.meta.write_text(self.meta.read_text() + " ", encoding="utf-8")
        self.assertIsNone(self.decide()[0])

    def test_corrupt_published_file_fails_loudly(self):
        self.published.write_text('{"schema_version": 1}', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.decide()

    def test_release_must_carry_the_exact_bytes(self):
        published, _ = self.decide()
        self.release["draft"] = True
        self.assertIsNotNone(reuse_release.release_matches(self.release, published))
        self.release["draft"] = False
        self.release["assets"][0]["digest"] = "sha256:" + "e" * 64
        self.assertIsNotNone(reuse_release.release_matches(self.release, published))

    def test_cli_exit_codes(self):
        release = self.tmp / "release.json"
        plan = self.tmp / "plan.json"
        out = self.tmp / "reuse.json"
        plan.write_text(json.dumps(self.plan), encoding="utf-8")
        base = [sys.executable, str(ROOT / "ci/reuse_release.py"), "decide",
                "--plan", str(plan), "--meta", str(self.meta),
                "--published", str(self.published), "--sefaria-tag", "tag-1",
                "--engine-fingerprint", FINGERPRINT, "--release-json", str(release),
                "--output", str(out)]
        self.assertEqual(subprocess.run(base).returncode, reuse_release.NO_REUSE)
        release.write_text(json.dumps(self.release), encoding="utf-8")
        self.assertEqual(subprocess.run(base).returncode, 0)
        self.assertEqual(json.loads(out.read_text())["payload_sha256"], PAYLOAD)

    def test_unpacker_accepts_only_the_exact_reuse_shape(self):
        def unpack(names):
            work = Path(tempfile.mkdtemp())
            for name in names:
                (work / name).write_text("{}")
            archive = work / "h.tar"
            with tarfile.open(archive, "w") as bundle:
                for name in names:
                    bundle.add(work / name, arcname=name)
            sidecar = work / "h.sha"
            sidecar.write_text(hashlib.sha256(archive.read_bytes()).hexdigest())
            return subprocess.run(
                [sys.executable, str(ROOT / "ci/unpack_publisher_handoff.py"),
                 str(archive), str(sidecar), str(work / "out")],
                capture_output=True).returncode

        self.assertEqual(unpack(["reuse.json", "relink_manifest.json"]), 0)
        self.assertNotEqual(unpack(["reuse.json"]), 0)
        self.assertNotEqual(unpack(["reuse.json", "relink_manifest.json", "meta.json"]), 0)


if __name__ == "__main__":
    unittest.main()
