"""Run the reuse handoff's real workflow scripts with only remote I/O stubbed."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/relink.yml").read_text(encoding="utf-8")


def step_block(name):
    return WORKFLOW.split("      - name: " + name + "\n", 1)[1].split("\n      - ", 1)[0]


class ReusePublisherTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(ROOT / "ci", self.root / "ci", ignore=shutil.ignore_patterns("__pycache__"))
        # This helper has its own transport tests. Here it captures exactly the bytes
        # each real workflow step would upload, without contacting GitHub.
        (self.root / "ci/publish_release_handoff.sh").write_text(
            '#!/bin/sh\nshift 3\nmkdir -p "$CAPTURED_ASSETS"\n'
            'for asset in "$@"; do cp "$asset" "$CAPTURED_ASSETS/"; done\n')
        self.run = self.root / "run"
        self.run.mkdir()
        self.payload = "a" * 64
        self.tag = "linker-release-sha256-" + "b" * 64
        self.manifest = dict(schema_version=2, sefaria_tag="tag-1", snapshot_zst_sha256="c" * 64,
                             engine_fingerprint="engine;policy=drop;bavli=0", payload_sha256=self.payload,
                             linker_commit="d" * 40, relink_run_id=12, relink_run_attempt=2,
                             relink_request_id="e" * 64, parent_run_id=21, parent_run_attempt=1)
        self.write_json(self.root / "relink_manifest.json", self.manifest)
        self.write_json(self.root / "perf_summary.json", {
            "schema_version": 1, "identity": {"run_id": "12", "run_attempt": "2", "linker_commit": "d" * 40}})
        self.summary_bytes = (self.root / "perf_summary.json").read_bytes()
        meta_sha = hashlib.sha256(b"old immutable meta.json").hexdigest()
        self.write_json(self.run / "reuse.json", dict(schema_version=1, release_tag=self.tag,
                                                    payload_sha256=self.payload, meta_sha256=meta_sha))
        self.release = {"draft": False, "assets": [
            {"name": "linker_links.zst", "digest": "sha256:" + self.payload},
            {"name": "meta.json", "digest": "sha256:" + meta_sha}]}
        self.write_json(self.root / "remote-release.json", self.release)
        binary = self.root / "bin"
        binary.mkdir()
        gh = binary / "gh"
        gh.write_text('#!/bin/sh\ncat "$REMOTE_RELEASE_FIXTURE"\n')
        gh.chmod(0o755)
        # Match Linux tar when this transport fixture runs on a macOS workstation.
        self.env = dict(os.environ, COPYFILE_DISABLE="1", PATH=str(binary) + os.pathsep + os.environ["PATH"],
                        RUN_DIR=str(self.run), RUNNER_TEMP=str(self.root / "temp"),
                        GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="2", HANDOFF_ATTEMPT="2", GITHUB_SHA="d" * 40,
                        GITHUB_REPOSITORY="test/repo",
                        GITHUB_OUTPUT=str(self.root / "output"), REUSE="true",
                        REMOTE_RELEASE_FIXTURE=str(self.root / "remote-release.json"),
                        CAPTURED_ASSETS=str(self.root / "published"),
                        EXPECTED_REQUEST_ID="e" * 64, EXPECTED_PARENT_RUN_ID="21", EXPECTED_PARENT_RUN_ATTEMPT="1")

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")

    def run_step(self, name):
        body = textwrap.dedent(step_block(name).split("        run: |\n", 1)[1])
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", body],
                              cwd=self.root, env=self.env, capture_output=True, text=True)

    def pack_and_unpack(self):
        result = self.run_step("Publish verified publisher handoff release")
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = self.root / "published/publisher_handoff.tar"
        with tarfile.open(archive) as bundle:
            self.assertEqual(set(bundle.getnames()), {"relink_manifest.json", "reuse.json", "perf_summary.json"})
        result = subprocess.run(
            [sys.executable, str(ROOT / "ci/unpack_publisher_handoff.py"), str(archive),
             str(archive.with_suffix(".tar.sha256")), str(self.root / "handoff")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "handoff/perf_summary.json").read_bytes(), self.summary_bytes)

    def test_workflow_reuses_payload_and_reports_current_run_success(self):
        self.pack_and_unpack()
        result = self.run_step("Validate reuse handoff and select the published release")
        self.assertEqual(result.returncode, 0, result.stderr)
        outputs = dict(line.split("=", 1) for line in (self.root / "output").read_text().splitlines())
        self.assertEqual(outputs, {"tag": self.tag, "payload_sha256": self.payload})
        self.env.update(LINKER_RELEASE_TAG=outputs["tag"], PAYLOAD_SHA256=outputs["payload_sha256"],
                        RELINK_REQUEST_ID="e" * 64, PERF_PUBLICATION_MODE="reuse", PERF_REUSE_OUTCOME="success",
                        PERF_PUBLISH_OUTCOME="skipped", PERF_POINTER_OUTCOME="success", PERF_BASELINE_OUTCOME="skipped")
        result = self.run_step("Expose exact payload pointer to the waiting Seforim build")
        self.assertEqual(result.returncode, 0, result.stderr)
        pointer = json.loads((self.root / "published/linker_release_pointer.json").read_text())
        self.assertEqual(pointer["release_tag"], self.tag)
        self.assertEqual(pointer["payload_sha256"], self.payload)
        self.assertEqual(pointer["relink_run_id"], 12)
        self.assertEqual((self.root / "published/relink_manifest.json").read_bytes(),
                         (self.root / "relink_manifest.json").read_bytes())
        result = self.run_step("Retain immutable publisher completion timing")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((self.root / "published/publisher_perf.json").read_text())
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["publication_mode"], "reuse")
        self.assertEqual(report["release_tag"], self.tag)
        self.assertEqual(report["compute_summary_descriptor"]["sha256"], hashlib.sha256(self.summary_bytes).hexdigest())
        self.assertEqual({row["phase"] for row in report["phases"]}, {"reuse", "pointer"})
        self.assertFalse((self.root / "linker_links.zst").exists())
        self.assertFalse((self.root / "baseline").exists())
        # Keep the Actions expression wiring covered as well as the executed scripts.
        completion = step_block("Retain immutable publisher completion timing")
        self.assertIn("LINKER_RELEASE_TAG: ${{ steps.release.outputs.tag || steps.reused.outputs.tag }}", completion)
        self.assertIn("PERF_PUBLICATION_MODE: ${{ steps.shape.outputs.reuse == 'true' && 'reuse' || 'publish' }}", completion)
        self.assertIn("PERF_REUSE_OUTCOME: ${{ steps.reused.outcome }}", completion)

    def test_failed_remote_verification_never_exposes_reuse_outputs(self):
        self.release["assets"][1]["digest"] = "sha256:" + "f" * 64
        self.write_json(self.root / "remote-release.json", self.release)
        self.pack_and_unpack()
        result = self.run_step("Validate reuse handoff and select the published release")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("release meta.json digest differs", result.stderr)
        self.assertFalse((self.root / "output").exists())
        rows = [json.loads(line) for line in (self.root / "temp/linker-publisher-perf/phases.jsonl").read_text().splitlines()]
        self.assertEqual([row["event"] for row in rows], ["start", "end"])
        self.assertTrue(rows[-1]["status"].startswith("failed:"))


if __name__ == "__main__":
    unittest.main()
