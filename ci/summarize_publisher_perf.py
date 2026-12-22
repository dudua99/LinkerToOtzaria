#!/usr/bin/env python3
"""Record completion clocks without modifying an already published release asset."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ci.perf_contract import read_json, sha256_file, write_json_atomic
from ci.summarize_perf import Reader, summarize_phases


def build_report(events, compute_summary, *, release_tag=None, outcomes=None,
                 publication_mode="publish", environment=None):
    if publication_mode not in {"publish", "reuse"}:
        raise ValueError("invalid publisher completion mode")
    env = os.environ if environment is None else environment
    run_id, attempt, commit = (env.get(name) for name in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA"))
    if any(not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", value) for value in (run_id, attempt)):
        raise ValueError("publisher completion requires exact GitHub run/attempt")
    # A publish-only re-run ships the summary of the attempt that computed it.
    compute_attempt = env.get("HANDOFF_ATTEMPT") or attempt
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("publisher completion requires exact executed commit")
    if release_tag and not re.fullmatch(r"linker-release-sha256-[0-9a-f]{64}", release_tag):
        raise ValueError("invalid immutable payload release tag")
    reader = Reader()
    def current_events():
        for row in reader.rows(events):
            if any(str(row.get(key)) != expected for key, expected in
                   (("run_id", run_id), ("run_attempt", attempt), ("linker_commit", commit))):
                reader.problem(events, "ignored publisher phase from another run/attempt/commit")
                continue
            yield row
    phases = summarize_phases(current_events(), reader)
    descriptor = None
    if compute_summary is not None and Path(compute_summary).is_file():
        path = Path(compute_summary)
        try:
            value = read_json(path)
            identity = value.get("identity", {})
            if (type(value.get("schema_version")) is not int or value["schema_version"] != 1
                    or str(identity.get("run_id")) != run_id or str(identity.get("run_attempt")) != compute_attempt
                    or identity.get("linker_commit") != commit):
                raise ValueError("compute summary belongs to another run/attempt/commit")
            descriptor = {"name": path.name, "size": path.stat().st_size, "sha256": sha256_file(path)}
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            reader.problem(path, exc)
    outcomes = outcomes or {}
    required = ("reuse", "pointer") if publication_mode == "reuse" else ("publish", "pointer", "baseline")
    complete = (all(outcomes.get(phase) == "success" for phase in required)
                and all(any(row["phase"] == phase and row["wall_seconds"] is not None and row["status"] == "success"
                            for row in phases) for phase in required))
    if publication_mode == "reuse":
        complete = complete and bool(release_tag) and all(
            outcomes.get(phase) == "skipped" for phase in ("publish", "baseline"))
    return {"schema_version": 1, "kind": "publisher_completion", "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": "complete" if complete and not reader.issue_count else "partial",
            "identity": {"run_id": run_id, "run_attempt": attempt, "linker_commit": commit},
            "publication_mode": publication_mode,
            "release_tag": release_tag or None, "compute_summary_descriptor": descriptor,
            "step_outcomes": {name: outcomes.get(name) for name in ("publish", "reuse", "pointer", "baseline")},
            "phases": phases,
            "definitions": {"scope": "new payload publication and baseline commit, or existing release verification; output pointer in both modes; no compute asset is changed",
                            "wall": "paired clocks per host/boot; do not sum overlapping phases or infer total workflow time",
                            "excluded": "this diagnostic report's own optional upload"},
            "diagnostics": {"missing_inputs": reader.missing, "issue_count": reader.issue_count, "issues": reader.issues}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--compute-summary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = build_report(args.events, args.compute_summary, release_tag=os.environ.get("LINKER_RELEASE_TAG"),
                          publication_mode=os.environ.get("PERF_PUBLICATION_MODE", "publish"),
                          outcomes={name: os.environ.get(f"PERF_{name.upper()}_OUTCOME")
                                    for name in ("publish", "reuse", "pointer", "baseline")})
    write_json_atomic(args.output, report)
    print(f"publisher performance: {report['status']}")


if __name__ == "__main__":
    main()
