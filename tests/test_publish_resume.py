"""A re-run publish job resumes from the compute job's handoff; a taken output tag fails early.

GitHub's "Re-run failed jobs" keeps the outputs of the jobs that succeeded and starts
only `publish`, with a higher GITHUB_RUN_ATTEMPT than the one the handoff was built in.
The real workflow scripts run here; only remote I/O is stubbed.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import textwrap
import unittest

from ci.summarize_publisher_perf import build_report

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/relink.yml").read_text(encoding="utf-8")
COMMIT = "d" * 40
REQUEST = "e" * 64
RESUME_GUARD = "Refuse to resume a publish over a newer baseline"
TAG_PREFLIGHT = "Preflight — unused output pointer tag"


def step_block(name):
    return WORKFLOW.split("      - name: " + name + "\n", 1)[1].split("\n      - ", 1)[0]


def job_block(name, following):
    return WORKFLOW.split(f"\n  {name}:\n", 1)[1].split(f"\n  {following}:\n", 1)[0]


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


class WorkflowStepCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(ROOT / "ci", self.root / "ci", ignore=shutil.ignore_patterns("__pycache__"))
        self.binary = self.root / "bin"
        self.binary.mkdir()
        (self.root / "temp").mkdir()
        self.env = dict(os.environ, PATH=str(self.binary) + os.pathsep + os.environ["PATH"],
                        RUNNER_TEMP=str(self.root / "temp"), GITHUB_OUTPUT=str(self.root / "output"),
                        GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="2", GITHUB_SHA=COMMIT,
                        GITHUB_REPOSITORY="test/repo", GH_TOKEN="test-only", RELINK_REQUEST_ID=REQUEST)

    def stub_gh(self, body):
        gh = self.binary / "gh"
        gh.write_text("#!/usr/bin/env bash\n" + body)
        gh.chmod(0o755)

    def run_step(self, name, cwd=None):
        block = step_block(name)
        if "        run: |\n" in block:
            body = textwrap.dedent(block.split("        run: |\n", 1)[1])
        else:
            body = block.split("        run: ", 1)[1]
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", body], cwd=cwd or self.root,
                              env=self.env, capture_output=True, text=True)


class ResumedPublishTest(WorkflowStepCase):
    def setUp(self):
        super().setUp()
        # The compute job ran, and published its handoff, in attempt 1.
        self.env["HANDOFF_ATTEMPT"] = "1"
        payload = b"payload bytes"
        self.payload = hashlib.sha256(payload).hexdigest()
        self.manifest = dict(schema_version=2, sefaria_tag="tag-1", snapshot_zst_sha256="c" * 64,
                             engine_fingerprint="engine;policy=drop;bavli=0", payload_sha256=self.payload,
                             linker_commit=COMMIT, relink_run_id=12, relink_run_attempt=1,
                             relink_request_id=REQUEST, parent_run_id=21, parent_run_attempt=3)
        work = dict.fromkeys(("books_total", "books_adopted", "books_computed", "books_failed", "links_total",
                              "books_requeued_after_memoryerror", "books_reclaimed_after_worker_death",
                              "duplicates", "workers_replaced", "workers_recycled_for_heavy",
                              "pool_workers_replaced"), 0)
        work.update(schema_version=1, checkpoint_source=None, checkpoint_source_run_id=None,
                    checkpoint_source_attempt=None, generated_at="2026-12-05T16:28:00Z",
                    relink_run_id=12, relink_run_attempt=1)
        source = self.root / "source"
        (source / "baseline").mkdir(parents=True)
        (source / "linker_links.zst").write_bytes(payload)
        (source / "linker_links.zst.sha256").write_text(self.payload + "\n")
        (source / "relink_manifest.json").write_text(canonical(self.manifest))
        (source / "relink_work.json").write_text(canonical(work))
        (source / "meta.json").write_text("{}\n")
        (source / "baseline/one.json").write_text("{}\n")
        store = self.root / "releases/linker-publisher-handoff-12-1"
        store.mkdir(parents=True)
        with tarfile.open(store / "publisher_handoff.tar", "w") as bundle:
            for path in sorted(source.iterdir()):
                bundle.add(path, arcname=path.name)
        digest = hashlib.sha256((store / "publisher_handoff.tar").read_bytes()).hexdigest()
        (store / "publisher_handoff.tar.sha256").write_text(digest + "\n")
        # gh release download TAG ... -D DIR
        self.stub_gh('[ "$1 $2" = "release download" ] || exit 9\n'
                     '[ -d "$RELEASES/$3" ] || { echo "release not found" >&2; exit 1; }\n'
                     'cp "$RELEASES/$3"/* "${!#}/"\n')
        self.env.update(RELEASES=str(self.root / "releases"), PUBLISHED=str(self.root / "published"),
                        EXPECTED_REQUEST_ID=REQUEST, EXPECTED_PARENT_RUN_ID="21", EXPECTED_PARENT_RUN_ATTEMPT="3",
                        LINKER_RELEASE_TAG="linker-release-sha256-" + "b" * 64, PAYLOAD_SHA256=self.payload)
        (self.root / "ci/publish_release_handoff.sh").write_text(
            'mkdir -p "$PUBLISHED/$1"; out="$PUBLISHED/$1"; shift 3; cp "$@" "$out/"\n')

    def download_and_validate(self):
        for name in ("Download and safely extract publisher handoff release", "Validate compute handoff strictly"):
            result = self.run_step(name)
            self.assertEqual(result.returncode, 0, name + "\n" + result.stdout + result.stderr)

    def test_publish_only_rerun_consumes_the_handoff_of_the_compute_attempt(self):
        self.download_and_validate()
        self.assertEqual((self.root / "handoff/linker_links.zst").read_bytes(), b"payload bytes")

    def test_pointer_names_the_attempt_the_waiting_build_reads(self):
        # SeforimLibrary downloads linker-output-<request>-<the run's current attempt> and
        # requires that attempt in both files.  Nothing else in the manifest may move.
        (self.root / "handoff").mkdir()
        (self.root / "handoff/relink_manifest.json").write_text(canonical(self.manifest))
        result = self.run_step("Expose exact payload pointer to the waiting Seforim build")
        self.assertEqual(result.returncode, 0, result.stderr)
        published = self.root / "published" / f"linker-output-{REQUEST}-2"
        self.assertEqual(json.loads((published / "linker_release_pointer.json").read_text())["relink_run_attempt"], 2)
        self.assertEqual((published / "relink_manifest.json").read_text(),
                         canonical(dict(self.manifest, relink_run_attempt=2)))
        # The content-addressed release keeps the bytes the compute job produced.
        self.assertEqual((self.root / "handoff/relink_manifest.json").read_text(), canonical(self.manifest))

    def test_first_attempt_pointer_ships_the_manifest_bytes_untouched(self):
        self.env["GITHUB_RUN_ATTEMPT"] = "1"
        (self.root / "handoff").mkdir()
        (self.root / "handoff/relink_manifest.json").write_text(canonical(self.manifest))
        result = self.run_step("Expose exact payload pointer to the waiting Seforim build")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "published" / f"linker-output-{REQUEST}-1/relink_manifest.json").read_bytes(),
                         (self.root / "handoff/relink_manifest.json").read_bytes())

    def test_a_missing_or_future_handoff_attempt_is_refused(self):
        for value in ("", "0", "3", "x"):
            with self.subTest(value=value):
                self.env["HANDOFF_ATTEMPT"] = value
                result = self.run_step("Download and safely extract publisher handoff release")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error::publisher handoff attempt", result.stdout + result.stderr)

    def test_resumed_completion_report_binds_the_compute_attempts_summary(self):
        summary = self.root / "perf_summary.json"
        summary.write_text(canonical({"schema_version": 1, "identity": {
            "run_id": "12", "run_attempt": "1", "linker_commit": COMMIT}}))
        events = self.root / "phases.jsonl"
        events.write_text("")
        report = build_report(events, summary, environment=self.env)
        self.assertEqual(report["identity"]["run_attempt"], "2")
        self.assertIsNotNone(report["compute_summary_descriptor"])

    def test_both_producers_hand_their_own_attempt_to_the_publisher(self):
        output = "      handoff_attempt: ${{ github.run_attempt }}\n"
        self.assertIn(output, job_block("relink", "resolve"))
        self.assertIn(output, job_block("resolve", "publish"))
        self.assertIn(
            "      HANDOFF_ATTEMPT: ${{ needs.resolve.outputs.handoff_attempt || needs.relink.outputs.handoff_attempt }}\n",
            WORKFLOW.split("\n  publish:\n", 1)[1])


class ResumedBaselineTest(WorkflowStepCase):
    """A publish may be resumed days later: another relink must not be rolled back."""

    def git(self, *arguments, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *arguments],
                              cwd=cwd or self.work, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        super().setUp()
        self.assertIn("      - name: " + RESUME_GUARD + "\n", WORKFLOW)
        self.work = self.root / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.root / "origin.git")], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        self.git("remote", "add", "origin", str(self.root / "origin.git"))
        self.commit_baseline("old", "0" * 64, "{}\n")
        self.env.update(GITHUB_SHA=self.git("rev-parse", "HEAD"), HANDOFF_ATTEMPT="1")
        handoff = self.work / "handoff"
        handoff.mkdir()
        (handoff / "linker_links.zst.sha256").write_text("a" * 64 + "\n")
        (handoff / "meta.json").write_text('{"mine":1}\n')

    def commit_baseline(self, text, payload, meta):
        (self.work / "baseline").mkdir(exist_ok=True)
        (self.work / "baseline/one.json").write_text(text)
        (self.work / "meta.json").write_text(meta)
        (self.work / "baseline/published_release.json").write_text(canonical(
            {"payload_sha256": payload, "meta_sha256": hashlib.sha256(meta.encode()).hexdigest()}))
        self.git("add", "baseline", "meta.json")
        self.git("commit", "-q", "-m", text)
        self.git("push", "-q", "origin", "HEAD:main")

    def test_unmoved_baseline_resumes_even_when_code_moved(self):
        (self.work / "code.py").write_text("x\n")
        self.git("add", "code.py")
        self.git("commit", "-q", "-m", "code")
        self.git("push", "-q", "origin", "HEAD:main")
        self.assertEqual(self.run_step(RESUME_GUARD, cwd=self.work).returncode, 0)

    def test_a_newer_baseline_stops_the_resumed_publish(self):
        self.commit_baseline("newer", "f" * 64, '{"other":1}\n')
        result = self.run_step(RESUME_GUARD, cwd=self.work)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::", result.stdout + result.stderr)

    def test_the_baseline_this_run_already_pushed_is_not_foreign(self):
        self.commit_baseline("mine", "a" * 64, '{"mine":1}\n')
        result = self.run_step(RESUME_GUARD, cwd=self.work)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_ordinary_publish_does_not_consult_the_remote(self):
        self.env["GITHUB_RUN_ATTEMPT"] = "1"
        self.git("remote", "set-url", "origin", str(self.root / "absent.git"))
        self.assertEqual(self.run_step(RESUME_GUARD, cwd=self.work).returncode, 0)

    def test_the_guard_runs_before_anything_is_published(self):
        self.assertLess(WORKFLOW.index("- name: " + RESUME_GUARD),
                        WORKFLOW.index("- name: Publish content-addressed release without clobber"))


class OutputTagPreflightTest(WorkflowStepCase):
    """linker-output-<request>-<attempt> carries no run id, so a recovery dispatched after
    the original relink already published starts at attempt 1 on a taken tag."""

    def preflight(self, release=None, error="gh: Not Found (HTTP 404)"):
        self.assertIn("      - name: " + TAG_PREFLIGHT + "\n", WORKFLOW)
        self.env["GITHUB_RUN_ATTEMPT"] = "1"
        (self.root / "release.json").write_text(json.dumps(release))
        self.env["API_ERROR"] = "" if release else error
        self.stub_gh('[ "$2" = "repos/test/repo/releases/tags/linker-output-$RELINK_REQUEST_ID-1" ] || exit 9\n'
                     '[ -z "$API_ERROR" ] || { echo "$API_ERROR" >&2; exit 1; }\ncat release.json\n')
        return self.run_step(TAG_PREFLIGHT)

    def test_free_tag_passes(self):
        self.assertEqual(self.preflight().returncode, 0)

    def test_tag_of_another_run_fails_with_the_way_out(self):
        result = self.preflight({"target_commitish": COMMIT, "assets": [{"name": "relink_manifest.json"}]})
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::", result.stdout)
        self.assertIn("Re-run", result.stdout)

    def test_tag_on_another_commit_fails_even_without_assets(self):
        self.assertEqual(self.preflight({"target_commitish": "a" * 40, "assets": []}).returncode, 1)

    def test_empty_release_on_this_commit_is_still_adoptable(self):
        self.assertEqual(self.preflight({"target_commitish": COMMIT, "assets": []}).returncode, 0)

    def test_an_unanswered_query_leaves_the_decision_to_the_publisher(self):
        result = self.preflight(error="gh: Bad Gateway (HTTP 502)")
        self.assertEqual(result.returncode, 0)
        self.assertIn("::warning::", result.stdout)

    def test_both_producers_check_before_any_heavy_work(self):
        self.assertEqual(WORKFLOW.count("- name: " + TAG_PREFLIGHT), 2)
        for job, heavy in ((job_block("relink", "resolve"), "- name: Restore artifact store"),
                           (job_block("resolve", "publish"), "- name: Download and safely extract raw-NER handoff")):
            self.assertLess(job.index("- name: " + TAG_PREFLIGHT), job.index(heavy))


if __name__ == "__main__":
    unittest.main()
