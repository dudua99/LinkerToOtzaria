#!/usr/bin/env python3
"""Run src/incremental.py for a verified empty delta, without a raw-NER bundle.

The driver reads the bundle only for changed books, but it may recompute the plan
('planning input drift') and find some. This wrapper takes the driver's own reading of
the cached plan: unless that reading is exact and empty it exits 75, before the driver
touched the artifact store or the baseline, and the caller replans and runs the full
path. Every other failure keeps the driver's exit status and must stop the run.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import incremental
import plan_cache

DRIFT = 75


class PlanDrift(Exception):
    """The verified plan is no longer an exact empty delta."""


def main() -> int:
    accepted = []
    load_plan = plan_cache.load_plan

    def load_empty_plan(path, args):
        # The producer this run skips is the only other reader that checks this.
        from link_books import validate_snapshot_contract
        with contextlib.closing(
                sqlite3.connect(f"file:{os.path.abspath(args.snapshot)}?mode=ro", uri=True)) as con:
            validate_snapshot_contract(con)
        plan = load_plan(path, args)
        if plan is None or plan["changed"]:
            raise PlanDrift("the cached plan is missing, drifted or not empty")
        accepted.append(path)
        return plan

    # run_incremental imports load_plan when it needs it, before its first mutation.
    plan_cache.load_plan = load_empty_plan
    try:
        incremental.main()
    except PlanDrift as error:
        print(f"empty-delta relink refused: {error}", file=sys.stderr)
        return DRIFT
    if not accepted:
        raise RuntimeError("the driver finished without reading the verified plan")
    return 0


if __name__ == "__main__":
    sys.exit(main())
