"""Publication evidence stays immutable; timers preserve the underlying outcome."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ci.finalize_perf_summary import finalize
from ci.perf_contract import read_json, sha256_file, write_json_atomic
from ci.summarize_publisher_perf import build_report


class PhaseShellTest(unittest.TestCase):
    def test_success_and_failure_preserve_exit_and_record_completion(self):
        with tempfile.TemporaryDirectory(prefix="perf spaces ") as temporary:
            for code in (0, 7):
                output = Path(temporary) / f"events-{code}.jsonl"
                result = subprocess.run(["bash", str(ROOT / "ci/with_perf_phase.sh"), str(output), "pack",
                                         "bash", "-c", f"exit {code}"], capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)
                rows = [json.loads(line) for line in output.read_text().splitlines()]
                self.assertEqual([row["event"] for row in rows], ["start", "end"])
                self.assertEqual(rows[-1]["status"], "success" if code == 0 else "failed:7")

    def test_broken_diagnostics_cannot_change_failed_command_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake = root / "python3"
            fake.write_text("#!/bin/sh\nexit 99\n")
            fake.chmod(0o755)
            result = subprocess.run(["bash", str(ROOT / "ci/with_perf_phase.sh"), str(root / "events.jsonl"), "pack",
                                     "bash", "-c", "exit 7"], env=dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"]),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 7)

    def test_existing_exit_trap_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "events.jsonl"
            script = "source " + shlex.quote(str(ROOT / "ci/perf_shell.sh")) + "\ntrap 'echo existing-trap' EXIT\n"
            script += "perf_phase_begin " + shlex.quote(str(output)) + " pack\nexit 4\n"
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            self.assertEqual(result.returncode, 4)
            self.assertIn("existing-trap", result.stdout)
            self.assertFalse(output.exists())


class FinalSummaryTest(unittest.TestCase):
    def test_corrected_publication_work_is_retained_without_mutating_its_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run = root / "run"
            identity = dict(run_id="12", run_attempt="2", linker_commit="a" * 40)
            write_json_atomic(run / "perf/identity.json", identity)
            write_json_atomic(run / "relink_work.json", {"relink_run_id": 12, "relink_run_attempt": 2, "workers_replaced": 0})
            write_json_atomic(root / "relink_work.json", {"relink_run_id": 12, "relink_run_attempt": 2, "workers_replaced": 3})
            before = (root / "relink_work.json").read_bytes()
            result = finalize(run, root)
            self.assertEqual(result["work"]["workers_replaced"], 3)
            self.assertEqual((root / "relink_work.json").read_bytes(), before)
            self.assertEqual((run / "perf_summary.json").read_bytes(), (root / "perf_summary.json").read_bytes())

    def test_stale_publication_copy_is_not_reported_as_this_runs_work(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run = root / "run"
            write_json_atomic(run / "perf/identity.json", dict(run_id="12", run_attempt="2", linker_commit="a" * 40))
            write_json_atomic(root / "relink_work.json", {"relink_run_id": 11, "relink_run_attempt": 1, "workers_replaced": 999})
            write_json_atomic(root / "perf_summary.json", {"old": True})
            result = finalize(run, root)
            self.assertIsNone(result["work"])
            self.assertNotIn("old", read_json(root / "perf_summary.json"))
            self.assertTrue(any("ignored" in issue["reason"] for issue in result["diagnostics"]["issues"]))

    def test_resolver_identity_cannot_inherit_old_gpu_stage_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage = {"fingerprints": {key: "a" * 64 for key in ("normalization", "ner", "resolution", "artifact")}}
            write_json_atomic(root / "stack/stage_fingerprints.json", stage)
            (root / "stack/engine_fingerprint.txt").write_text("dump=known\nsefaria=known\n")
            write_json_atomic(root / "ner_manifest.json", {"snapshot_sha256": "b" * 64})
            output = root / "identity.json"
            result = subprocess.run([sys.executable, str(ROOT / "ci/write_perf_identity.py"), "--stack", str(root / "stack"),
                                     "--run-dir", str(root / "run"), "--plan", str(root / "ner_manifest.json"), "--output", str(output)],
                                    env=dict(os.environ, LINKER_STACK_ROLE="resolver"), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            identity = read_json(output)
            self.assertIsNone(identity["stage_identities"])
            self.assertIsNone(identity["model_identity"])
            self.assertIsNone(identity["resolution_fingerprint"])
            self.assertEqual(identity["snapshot_sha256"], "b" * 64)
            self.assertEqual(identity["engine_fingerprint"], "dump=known;sefaria=known;policy=drop;bavli=0")


class PublisherCompletionTest(unittest.TestCase):
    def reuse_fixture(self, root, *, phases=("reuse", "pointer")):
        identity = {"run_id": "12", "run_attempt": "2", "linker_commit": "a" * 40}
        environment = {"GITHUB_RUN_ID": "12", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40}
        summary = root / "perf_summary.json"
        write_json_atomic(summary, {"schema_version": 1, "identity": identity})
        rows = []
        for index, phase in enumerate(phases):
            base = dict(schema_version=1, type="phase", phase=phase, instance="default",
                        host="host", boot_id="boot", **identity)
            rows.extend([dict(base, event="start", unix=index * 10, monotonic_ns=index * 10_000_000_000),
                         dict(base, event="end", unix=index * 10 + 5,
                              monotonic_ns=index * 10_000_000_000 + 5_000_000_000, status="success")])
        events = root / "phases.jsonl"
        events.write_text("".join(json.dumps(row) + "\n" for row in rows))
        outcomes = dict(publish="skipped", reuse="success", pointer="success", baseline="skipped")
        return events, summary, environment, outcomes

    def test_reuse_records_the_old_release_and_current_summary_without_inventing_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            events, summary, environment, outcomes = self.reuse_fixture(Path(temporary))
            original = summary.read_bytes()
            tag = "linker-release-sha256-" + "b" * 64
            result = build_report(events, summary, release_tag=tag, publication_mode="reuse",
                                  outcomes=outcomes, environment=environment)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["publication_mode"], "reuse")
            self.assertEqual(result["release_tag"], tag)
            self.assertEqual(result["compute_summary_descriptor"]["sha256"], sha256_file(summary))
            self.assertEqual([phase["phase"] for phase in result["phases"]], ["reuse", "pointer"])
            self.assertEqual([phase["wall_seconds"] for phase in result["phases"]], [5, 5])
            self.assertEqual(result["step_outcomes"], outcomes)
            self.assertEqual(summary.read_bytes(), original)

    def test_reuse_cannot_certify_failed_skipped_or_unexpected_steps(self):
        with tempfile.TemporaryDirectory() as temporary:
            events, summary, environment, outcomes = self.reuse_fixture(Path(temporary))
            for phase, outcome in (("reuse", "failure"), ("reuse", "skipped"),
                                   ("pointer", "failure"), ("pointer", "skipped"),
                                   ("publish", "success"), ("baseline", "success")):
                with self.subTest(phase=phase, outcome=outcome):
                    result = build_report(events, summary, release_tag="linker-release-sha256-" + "b" * 64,
                                          publication_mode="reuse", environment=environment,
                                          outcomes={**outcomes, phase: outcome})
                    self.assertEqual(result["status"], "partial")
            result = build_report(events, summary, publication_mode="reuse", outcomes=outcomes,
                                  environment=environment)
            self.assertEqual(result["status"], "partial")

    def test_reuse_requires_its_own_successful_current_run_clock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            events, summary, environment, outcomes = self.reuse_fixture(root)
            original = [json.loads(line) for line in events.read_text().splitlines()]
            for mode in ("missing_end", "foreign_run", "failed_end", "ordinary_publish"):
                with self.subTest(mode=mode):
                    rows = json.loads(json.dumps(original))
                    if mode == "missing_end":
                        rows.pop(1)
                    elif mode == "foreign_run":
                        rows[0]["run_id"] = rows[1]["run_id"] = "11"
                    elif mode == "failed_end":
                        rows[1]["status"] = "failed:1"
                    else:
                        rows[0]["phase"] = rows[1]["phase"] = "publish"
                    events.write_text("".join(json.dumps(row) + "\n" for row in rows))
                    result = build_report(events, summary, release_tag="linker-release-sha256-" + "b" * 64,
                                          publication_mode="reuse", outcomes=outcomes, environment=environment)
                    self.assertEqual(result["status"], "partial")

    def test_reuse_cli_reads_the_workflow_mode_and_step_outcomes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            events, summary, environment, outcomes = self.reuse_fixture(root)
            output = root / "publisher_perf.json"
            tag = "linker-release-sha256-" + "b" * 64
            result = subprocess.run(
                [sys.executable, str(ROOT / "ci/summarize_publisher_perf.py"),
                 "--events", str(events), "--compute-summary", str(summary), "--output", str(output)],
                env={**os.environ, **environment, "LINKER_RELEASE_TAG": tag,
                     "PERF_PUBLICATION_MODE": "reuse",
                     **{f"PERF_{phase.upper()}_OUTCOME": outcome for phase, outcome in outcomes.items()}},
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = read_json(output)
            self.assertEqual(report["status"], "complete")
            self.assertEqual(report["publication_mode"], "reuse")
            self.assertEqual(report["release_tag"], tag)
            self.assertEqual(report["step_outcomes"], outcomes)

    def test_post_publish_clocks_bind_but_do_not_change_compute_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            identity = {"run_id": "12", "run_attempt": "2", "linker_commit": "a" * 40}
            environment = {"GITHUB_RUN_ID": "12", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40}
            summary = root / "perf_summary.json"
            write_json_atomic(summary, {"schema_version": 1, "identity": identity})
            original = summary.read_bytes()
            rows = []
            for index, phase in enumerate(("publish", "pointer", "baseline")):
                base = dict(schema_version=1, type="phase", phase=phase, instance="default", host="host", boot_id="boot", **identity)
                rows.extend([dict(base, event="start", unix=index * 10, monotonic_ns=index * 10_000_000_000),
                             dict(base, event="end", unix=index * 10 + 5, monotonic_ns=index * 10_000_000_000 + 5_000_000_000, status="success")])
            events = root / "phases.jsonl"
            events.write_text("".join(json.dumps(row) + "\n" for row in rows))
            outcomes = dict.fromkeys(("publish", "pointer", "baseline"), "success")
            result = build_report(events, summary, release_tag="linker-release-sha256-" + "b" * 64,
                                  outcomes=outcomes, environment=environment)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["publication_mode"], "publish")
            self.assertEqual([phase["wall_seconds"] for phase in result["phases"]], [5, 5, 5])
            self.assertEqual(result["compute_summary_descriptor"]["sha256"], sha256_file(summary))
            self.assertEqual(summary.read_bytes(), original)
            outcomes["baseline"] = "failure"
            self.assertEqual(build_report(events, summary, outcomes=outcomes, environment=environment)["status"], "partial")

    def test_foreign_run_phase_or_summary_does_not_certify_current_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_json_atomic(root / "perf_summary.json", {"schema_version": 1, "identity": {"run_id": "old"}})
            (root / "events.jsonl").write_text(json.dumps(dict(run_id="old", run_attempt="1", linker_commit="a" * 40)) + "\n")
            result = build_report(root / "events.jsonl", root / "perf_summary.json",
                                  environment={"GITHUB_RUN_ID": "12", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40})
            self.assertEqual(result["status"], "partial")
            self.assertIsNone(result["compute_summary_descriptor"])
            self.assertEqual(result["phases"], [])
            self.assertEqual(result["diagnostics"]["issue_count"], 2)


if __name__ == "__main__":
    unittest.main()
