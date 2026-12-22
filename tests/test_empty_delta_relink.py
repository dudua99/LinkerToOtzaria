"""An empty delta finishes without the raw-NER producer; any drift takes the full path."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
WORKFLOW = (ROOT / ".github/workflows/relink.yml").read_text(encoding="utf-8")
HELPER = ROOT / "ci/relink_empty_delta.py"
REQUEST = "a" * 64

# Stands in for the venv python: records every call and serves the planned deltas.
FAKE_PYTHON = r'''#!/usr/bin/env python3
import json, os, sys
script = sys.argv[1]
args = sys.argv[2:]
kind = os.path.basename(script)
if "--plan-only" in args:
    kind = "plan"
    plans = json.loads(os.environ["FAKE_PLANS"])
    seen = open(os.environ["CALLS"]).read().split().count("plan")
    with open(args[args.index("--plan-only") + 1], "w") as stream:
        json.dump({"changed": [{}] * plans[seen], "removed": []}, stream)
with open(os.environ["CALLS"], "a") as stream:
    stream.write(kind + "\n")
with open(os.environ["CALLS"] + ".args", "a") as stream:
    stream.write(json.dumps([kind, args]) + "\n")
if kind == "relink_empty_delta.py":
    sys.exit(int(os.environ["FAKE_EMPTY_RC"]))
'''


def compute_tail():
    """The real compute script from the plan to its end."""
    step = WORKFLOW.split("      - name: GPU NER producer or complete server relink\n", 1)[1]
    step = step.split("\n      - name: ", 1)[0]
    body = textwrap.dedent(step.split("        run: |\n", 1)[1])
    return body[body.index("ARGS=(\n"):]


class WorkflowPathTest(unittest.TestCase):
    def drive(self, *, plans, empty_rc=0, **extra):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            python = root / "sef/.venv/bin/python"
            python.parent.mkdir(parents=True)
            python.write_text(FAKE_PYTHON)
            python.chmod(0o755)
            (root / "ci").mkdir()
            for name in ("setup_stack.sh", "stop_ner.sh"):
                (root / "ci" / name).write_text(f'echo {name} >> "$CALLS"\n')
            (root / "ci/try_reuse_release.sh").write_text("exit 10\n")
            (root / "stack").mkdir()
            (root / "stack/ner_service_identity.txt").write_text("service\n")
            (root / "stack/stage_fingerprints.json").write_text('{"fingerprints":{"ner":"n"}}')
            (root / "run").mkdir()
            (root / "calls").touch()
            cache = root / "cache"
            if extra.pop("existing_bundle", False):
                (cache / "raw-ner" / REQUEST).mkdir(parents=True)
            env = dict(
                os.environ, CALLS=str(root / "calls"), FAKE_PLANS=json.dumps(plans),
                FAKE_EMPTY_RC=str(empty_rc), SEF_PROJECT=str(root / "sef"), RUN_DIR=str(root / "run"),
                GITHUB_OUTPUT=str(root / "output"), TARGET="local", RELINK_DRY_RUN="false",
                RELINK_REQUEST_ID=REQUEST, LIBRARY_RUN_ID="7", ALLOW_FULL_RELINK="",
                ADOPT_FINGERPRINT="", FINGERPRINT="engine", SEF_TAG="tag",
                LOCAL_CHECKPOINT_SOURCE_RUN_ID="", NER_CHECKPOINT_SOURCE_ENGINE_FINGERPRINT="",
                LINKER_LOCAL_CHECKPOINT_CACHE_ROOT=str(cache))
            env.update(extra)
            prelude = ("set -euo pipefail\nperf_phase() { :; }\ncapture_gpu_metrics() { :; }\n")
            result = subprocess.run(["bash", "-c", prelude + compute_tail()], cwd=root, env=env,
                                    capture_output=True, text=True)
            calls = (root / "calls").read_text().split()
            arguments = [json.loads(line) for line in
                         (root / "calls.args").read_text().splitlines()]
            return result, calls, arguments

    FULL_EMPTY = ["plan", "precompute_ner.py", "stop_ner.sh", "incremental.py"]
    FULL_CHANGED = ["plan", "setup_stack.sh", "precompute_ner.py", "stop_ner.sh", "incremental.py"]

    def test_empty_delta_never_starts_the_ner_producer(self):
        result, calls, arguments = self.drive(plans=[0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("precompute_ner.py", calls)
        self.assertEqual(calls, ["plan", "relink_empty_delta.py"])
        used = arguments[1][1]
        for flag in ("--verified-plan", "--ner-bundle-dir", "--relink-request-id",
                     "--engine-fingerprint", "--generated-at", "--snapshot", "--changelog"):
            self.assertIn(flag, used)

    def test_attested_adoption_reaches_the_empty_delta_run(self):
        _, _, arguments = self.drive(plans=[0], ADOPT_FINGERPRINT="old::new")
        used = arguments[1][1]
        self.assertIn("--adopt-fingerprint", used)
        self.assertEqual(used[used.index("--adopt-fingerprint") + 1], "old::new")

    def test_changed_books_take_the_unchanged_full_path(self):
        result, calls, _ = self.drive(plans=[2])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, self.FULL_CHANGED)

    def test_drift_replans_and_runs_the_full_path_with_models(self):
        result, calls, arguments = self.drive(plans=[0, 3], empty_rc=75)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["plan", "relink_empty_delta.py", *self.FULL_CHANGED])
        self.assertEqual(arguments[0], arguments[2])  # the very same planning command
        self.assertIn("--engine-pool", arguments[-1][1])

    def test_missing_plan_cache_ends_in_the_old_empty_full_path(self):
        result, calls, _ = self.drive(plans=[0, 0], empty_rc=75)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["plan", "relink_empty_delta.py", *self.FULL_EMPTY])

    def test_any_other_failure_stops_instead_of_falling_back(self):
        for code in (1, 2, 143):
            result, calls, _ = self.drive(plans=[0], empty_rc=code)
            self.assertEqual(result.returncode, code)
            self.assertEqual(calls, ["plan", "relink_empty_delta.py"])

    def test_recovery_and_existing_bundles_keep_the_producer_checks(self):
        for extra in ({"NER_CHECKPOINT_SOURCE_ENGINE_FINGERPRINT": "old"},
                      {"LOCAL_CHECKPOINT_SOURCE_RUN_ID": "9"}, {"existing_bundle": True}):
            with self.subTest(extra=extra):
                _, calls, _ = self.drive(plans=[0], **extra)
                self.assertEqual(calls, self.FULL_EMPTY)

    def test_kaggle_still_produces_its_handoff(self):
        _, calls, _ = self.drive(plans=[0], TARGET="kaggle")
        self.assertEqual(calls, ["plan", "precompute_ner.py"])


@unittest.skipIf(os.name == "nt", "the linker engine is POSIX-only")
class HelperTest(unittest.TestCase):
    """The real driver over a real snapshot: only the bundle is absent."""

    def setUp(self):
        self.assertTrue(HELPER.is_file(), "no empty-delta driver exists")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)

    @staticmethod
    def write_snapshot(path, text="line", books=("ספר", "אחר"), contract=True):
        path.unlink(missing_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as con, con:
            con.execute("CREATE TABLE lines_snapshot(source_name TEXT, canonical_he_title TEXT,"
                        "line_index INTEGER, content TEXT, context_ref TEXT)")
            con.execute("CREATE TABLE lines_snapshot_meta(key TEXT, value TEXT)")
            con.executemany("INSERT INTO lines_snapshot_meta VALUES(?,?)", [
                ("schema_version", "2" if contract else "1"),
                ("context_policy", "explicit-relative-v1")])
            con.executemany("INSERT INTO lines_snapshot VALUES(?,?,?,?,?)",
                            [("S", book, 0, text, book) for book in books])

    def prepare(self, name):
        """A repo whose baseline already covers the snapshot, minus one removed book."""
        import incremental
        from linker_artifact import BookKey, book_key_to_relpath
        root = self.base / name
        repo = root / "repo"
        (repo / "baseline").mkdir(parents=True)
        snapshot = root / "snapshot.db"
        self.write_snapshot(snapshot)
        hashes = dict(incremental.snapshot_book_hashes(str(snapshot)))
        gone = ("S", "נמחק")
        incremental.write_snapshot_baseline(
            str(repo / "baseline"), {**hashes, gone: "0" * 64}, engine_fingerprint="engine")
        artifact = repo / book_key_to_relpath(BookKey(*gone))
        artifact.parent.mkdir(parents=True)
        artifact.write_text("{}\n")
        plan = root / "plan.json"
        arguments = [
            "--repo", str(repo), "--snapshot", str(snapshot), "--sefaria-tag", "tag",
            "--generated-at", "2026-01-01T00:00:00Z", "--run-dir", str(root / "run"),
            "--sef-project", str(root), "--engine-fingerprint", "engine",
            "--relink-request-id", REQUEST]
        subprocess.run([sys.executable, str(ROOT / "src/incremental.py"), *arguments,
                        "--plan-only", str(plan)], check=True, capture_output=True)
        self.assertEqual(json.loads(plan.read_text())["changed"], [])
        return root, repo, snapshot, plan, [
            *arguments, "--verified-plan", str(plan), "--ner-bundle-dir", str(root / "absent")]

    @staticmethod
    def tree(repo):
        return {str(path.relative_to(repo)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in repo.rglob("*") if path.is_file()}

    @staticmethod
    def execute(script, arguments):
        return subprocess.run([sys.executable, str(script), *arguments],
                              capture_output=True, text=True)

    def test_result_is_byte_identical_to_the_plain_driver(self):
        _, plain, _, _, arguments = self.prepare("plain")
        result = self.execute(ROOT / "src/incremental.py", arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        root, repo, _, _, arguments = self.prepare("empty")
        result = self.execute(HELPER, arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tree(repo), self.tree(plain))
        self.assertIn("meta.json", self.tree(repo))
        self.assertFalse(any("artifacts" in name for name in self.tree(repo)))
        self.assertEqual(json.loads((root / "run/relink_work.json").read_text())["books_total"], 0)

    def test_drift_returns_75_before_touching_the_store(self):
        def changed_book(root, repo, snapshot, plan):
            self.write_snapshot(snapshot, text="another line")

        def lost_cache(root, repo, snapshot, plan):
            Path(str(plan) + ".resolver.json").unlink()

        def baseline_drift(root, repo, snapshot, plan):
            (repo / "baseline/snapshot_hashes.json").write_text("[]")

        for drift in (changed_book, lost_cache, baseline_drift):
            with self.subTest(drift=drift.__name__):
                root, repo, snapshot, plan, arguments = self.prepare(drift.__name__)
                drift(root, repo, snapshot, plan)
                before = self.tree(repo)
                result = self.execute(HELPER, arguments)
                self.assertEqual(result.returncode, 75, result.stderr)
                self.assertEqual(self.tree(repo), before)

    def test_snapshot_contract_check_of_the_skipped_producer_is_kept(self):
        root, repo, snapshot, plan, arguments = self.prepare("contract")
        self.write_snapshot(snapshot, contract=False)
        before = self.tree(repo)
        result = self.execute(HELPER, arguments)
        self.assertNotIn(result.returncode, (0, 75))
        self.assertIn("snapshot must be schema 2", result.stderr)
        self.assertEqual(self.tree(repo), before)


if __name__ == "__main__":
    unittest.main()
