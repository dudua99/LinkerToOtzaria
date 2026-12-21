#!/usr/bin/env python3
"""Produce a durable, bounded diagnostic summary, never a correctness certificate.

Wall time comes ONLY from paired phase events. Concurrent worker spans, process
CPU counters, sampled host utilisation, and GPU service counters remain separate.
Missing/partial telemetry is represented explicitly and does not turn into zero.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from ci.perf_contract import finite_number, read_json, strict_json, write_json_atomic

SCHEMA_VERSION = 1
OUTER_SPANS = ("context_seconds", "resolve_seconds", "mapping_seconds",
               "write_fsync_seconds", "gc_seconds")
COUNT_FIELDS = ("lines", "chars", "words", "links", "ner_entities", "ner_empty_lines")
IDENTITY_FIELDS = ("run_id", "run_attempt", "linker_commit", "engine_fingerprint",
                   "resolution_fingerprint", "snapshot_sha256", "model_identity",
                   "normalizer_identity", "environment", "cache_mode", "stage_identities", "cache")
RUN_IDENTITY_FIELDS = ("run_id", "run_attempt", "linker_commit")
# The previous release's summary, restored into the run directory before resolving
# (relink.yml, ci/restore_artifact_store.sh): the run's only cost history.
PREVIOUS_SUMMARY = "previous_perf_summary.json"


def _foreign_identity(row, identity):
    return any(row.get(key) is not None and identity.get(key) is not None
               and str(row[key]) != str(identity[key]) for key in RUN_IDENTITY_FIELDS)


def _complete_identity(row, identity):
    """Unidentified historical records may inform diagnostics, not current-run cost."""
    return all(identity.get(key) is None or row.get(key) is not None
               and str(row[key]) == str(identity[key]) for key in RUN_IDENTITY_FIELDS)


def _current_rows(rows, reader, path, identity):
    for row in rows:
        if _foreign_identity(row, identity):
            reader.problem(path, "skipped record from a different run/attempt/commit")
            continue
        yield row


class Distribution:
    """Exact counts/sums/max; bounded deterministic reservoir for quantiles."""
    def __init__(self, capacity=20000):
        self.capacity = capacity
        self.values = []
        self.count = 0
        self.total = 0.0
        self.maximum = None
        self.rng = random.Random(0)

    def add(self, value):
        if not finite_number(value) or value < 0:
            return
        self.count += 1
        self.total += value
        self.maximum = max(value, self.maximum) if self.maximum is not None else value
        if len(self.values) < self.capacity:
            self.values.append(value)
        else:
            index = self.rng.randrange(self.count)
            if index < self.capacity:
                self.values[index] = value

    def result(self):
        values = sorted(self.values)
        def percentile(p):
            return values[max(0, math.ceil(len(values) * p) - 1)] if values else None
        return {"count": self.count, "sum": self.total if self.count else None,
                "max": self.maximum, "p50": percentile(.5), "p95": percentile(.95),
                "p99": percentile(.99), "quantiles": "exact" if self.count <= self.capacity
                else "deterministic_reservoir", "quantile_sample_count": len(values)}


class Reader:
    def __init__(self):
        self.issues = []
        self.issue_count = 0
        self.missing = []

    def problem(self, path, reason, line=None):
        self.issue_count += 1
        if len(self.issues) < 100:
            self.issues.append({"path": str(path), "line": line, "reason": str(reason)[:500]})

    def rows(self, path, *, optional=False):
        path = Path(path)
        if not path.exists():
            if not optional:
                self.missing.append(str(path))
            return
        try:
            with path.open(encoding="utf-8") as stream:
                for line_number, line in enumerate(stream, 1):
                    if not line.strip():
                        continue
                    try:
                        row = strict_json(line)
                        if type(row) is not dict:
                            raise ValueError("JSONL record must be an object")
                        yield row
                    except (ValueError, UnicodeError) as exc:
                        self.problem(path, exc, line_number)
        except (OSError, UnicodeError) as exc:
            self.problem(path, exc)

    def object(self, path, *, optional=False):
        if not Path(path).exists():
            if not optional:
                self.missing.append(str(path))
            return None
        try:
            value = read_json(path)
            if type(value) is not dict:
                raise ValueError("expected a JSON object")
            return value
        except (OSError, ValueError, UnicodeError) as exc:
            self.problem(path, exc)
            return None


def summarize_phases(rows, reader):
    pending = {}
    result = []
    for row in rows:
        try:
            if (type(row.get("schema_version")) is not int or row.get("schema_version") != 1 or row.get("type") != "phase"
                    or row.get("event") not in {"start", "end"}
                    or not isinstance(row.get("phase"), str) or not row["phase"]
                    or not finite_number(row.get("unix"))):
                raise ValueError("invalid phase event")
            # No monotonic subtraction across hosts, attempts, or boot IDs.
            key = tuple(row.get(k) for k in ("phase", "instance", "host", "boot_id", "run_id", "run_attempt"))
            if row["event"] == "start":
                if key in pending:
                    reader.problem("phases", f"duplicate start: {key}")
                    result.append(_phase(pending[key], None))
                pending[key] = row
            else:
                start = pending.pop(key, None)
                if start is None:
                    reader.problem("phases", f"end without matching start: {key}")
                result.append(_phase(start, row))
        except (ValueError, TypeError) as exc:
            reader.problem("phases", exc)
    result.extend(_phase(start, None) for start in pending.values())
    return sorted(result, key=lambda item: (item["start_unix"] or item["end_unix"] or 0, item["phase"]))


def _phase(start, end):
    row = start or end
    wall = None
    clock = None
    if start and end:
        left, right = start.get("monotonic_ns"), end.get("monotonic_ns")
        if start.get("boot_id") and start.get("boot_id") == end.get("boot_id") and type(left) is int and type(right) is int and right >= left:
            wall, clock = (right - left) / 1e9, "same_host_monotonic"
        elif end["unix"] >= start["unix"]:
            wall, clock = end["unix"] - start["unix"], "wall_clock_fallback"
    return {"phase": row["phase"], "instance": row.get("instance"), "host": row.get("host"),
            "run_id": row.get("run_id"), "run_attempt": row.get("run_attempt"),
            "start_unix": start["unix"] if start else None,
            "end_unix": end["unix"] if end else None, "wall_seconds": wall, "clock": clock,
            "status": end.get("status") if end else "incomplete"}


def summarize_cpu(paths, reader, identity):
    counters = Counter()
    spans = {name: Distribution() for name in OUTER_SPANS}
    nested = defaultdict(Distribution)
    batches = Distribution()
    cpu_time = Distribution()
    workers = {}
    books = {}
    completed = {}
    incomplete_books = set()
    unidentified = unverified = 0
    first = last = None
    for path in paths:
        for row in _current_rows(reader.rows(path), reader, path, identity):
            if row.get("event") == "book_done":
                source, title = row.get("source_name"), row.get("canonical_he_title")
                if isinstance(source, str) and isinstance(title, str):
                    if (source, title) in completed:
                        incomplete_books.add((source, title))
                        reader.problem(path, "duplicate book completion cannot certify a clean cost")
                    completed[(source, title)] = row
                continue
            if "batch_start" not in row or "lines" not in row:
                continue
            # A restored run directory can contain stale logs. Never charge them to
            # this attempt when their recorded identity proves they are another run.
            if any(row.get(k) is None for k in ("run_id", "run_attempt", "linker_commit")):
                unverified += 1
            if any(type(row.get(k)) is not int or row[k] < 0 for k in ("batch_start", "lines")):
                reader.problem(path, "invalid batch coordinates/count")
                continue
            invalid = [name for name in OUTER_SPANS if name in row
                       and (not finite_number(row[name]) or row[name] < 0)]
            if invalid:
                reader.problem(path, f"invalid spans: {invalid}")
                continue
            counters["batches"] += 1
            for name in COUNT_FIELDS:
                if type(row.get(name)) is int and row[name] >= 0:
                    counters[name] += row[name]
                    counters[name + "_measured_batches"] += 1
            total = sum(row.get(name, 0) for name in OUTER_SPANS)
            complete_spans = all(name in row for name in OUTER_SPANS)
            if not complete_spans:
                reader.problem(path, "partial outer batch timers; this batch cannot certify complete book cost")
            batches.add(total)
            for name in OUTER_SPANS:
                if name in row:
                    spans[name].add(row[name])
            detail = row.get("resolve_detail_seconds", {})
            if type(detail) is dict:
                for name, value in detail.items():
                    if finite_number(value) and value >= 0:
                        nested[name].add(value)
                    else:
                        reader.problem(path, f"invalid nested resolve span {name}")
            if "process_cpu_seconds" in row:
                if finite_number(row["process_cpu_seconds"]) and row["process_cpu_seconds"] >= 0:
                    cpu_time.add(row["process_cpu_seconds"])
                else:
                    reader.problem(path, "invalid process_cpu_seconds")
            unix = row.get("unix")
            valid_time = finite_number(unix)
            if valid_time:
                first = min(first, unix - total) if first is not None else unix - total
                last = max(last, unix) if last is not None else unix
            label = str(row.get("worker", path.stem))
            generation = str(row.get("worker_generation", row.get("pid", "unknown")))
            worker = workers.setdefault((label, generation), {"worker": label, "generation": generation,
                "batches": 0, "lines": 0, "worker_wall_seconds": 0.0,
                "first_batch_end_unix": None, "last_batch_end_unix": None, "peak_memory_bytes": None,
                "memory_kinds": set()})
            worker["batches"] += 1
            worker["lines"] += row["lines"]
            worker["worker_wall_seconds"] += total
            if valid_time:
                worker["first_batch_end_unix"] = min(worker["first_batch_end_unix"], unix) if worker["first_batch_end_unix"] is not None else unix
                worker["last_batch_end_unix"] = max(worker["last_batch_end_unix"], unix) if worker["last_batch_end_unix"] is not None else unix
            if finite_number(row.get("rss_bytes")) and row["rss_bytes"] >= 0:
                worker["peak_memory_bytes"] = max(worker["peak_memory_bytes"] or 0, row["rss_bytes"])
                worker["memory_kinds"].add(row.get("memory_kind", "unspecified"))
            source, title = row.get("source_name"), row.get("canonical_he_title")
            if not isinstance(source, str) or not isinstance(title, str) or not source or not title:
                unidentified += 1
                continue
            key = (source, title)
            if not complete_spans or not _complete_identity(row, identity):
                incomplete_books.add(key)
            book = books.setdefault(key, {"source_name": source, "canonical_he_title": title,
                "line_count": 0, "batch_count": 0, "worker_wall_seconds": 0.0,
                "entity_count": None, "complete": False, "source_book_hash": row.get("source_book_hash"),
                "engine_fingerprint": row.get("engine_fingerprint", identity.get("engine_fingerprint")),
                "resolution_fingerprint": row.get("resolution_fingerprint", identity.get("resolution_fingerprint"))})
            book["line_count"] += row["lines"]
            book["batch_count"] += 1
            book["worker_wall_seconds"] += total
            if type(row.get("ner_entities")) is int and row["ner_entities"] >= 0:
                book["entity_count"] = (book["entity_count"] or 0) + row["ner_entities"]
            if row.get("source_book_hash") != book["source_book_hash"]:
                book["source_book_hash"] = None
                reader.problem(path, f"mixed source hashes for {key}")
            if row.get("engine_fingerprint", identity.get("engine_fingerprint")) != book["engine_fingerprint"]:
                book["engine_fingerprint"] = None
                incomplete_books.add(key)
                reader.problem(path, f"mixed engine identities for {key}")
    for value in workers.values():
        value["memory_kinds"] = sorted(value["memory_kinds"])
    for key, value in books.items():
        done = completed.get(key)
        value["complete"] = bool(done and key not in incomplete_books and value["source_book_hash"] and value["engine_fingerprint"]
            and value["source_book_hash"] == done.get("source_book_hash")
            and value["engine_fingerprint"] == done.get("engine_fingerprint")
            and type(done.get("eligible_line_count")) is int
            and value["line_count"] == done["eligible_line_count"]
            and _complete_identity(done, identity))
    return {"status": "measured" if counters["batches"] else "not_measured",
            "counts": dict(counters), "unidentified_batches": unidentified,
            "identity_unverified_batches": unverified,
            "summed_worker_spans": {name: value.result() for name, value in spans.items()},
            "nested_resolve_spans": {name: value.result() for name, value in sorted(nested.items())},
            "batch_worker_wall_seconds": batches.result(), "batch_process_cpu_seconds": cpu_time.result(),
            "observed_batch_envelope_seconds": last - first if first is not None and last is not None else None,
            "workers": sorted(workers.values(), key=lambda value: (value["worker"], value["generation"]))}, list(books.values())


def summarize_host(rows, *, bounds=None):
    count = 0
    first = last = previous = None
    weighted_cpu = covered = process_cpu = 0.0
    process_delta_count = 0
    min_available = max_swap = max_rss = max_pss = max_private = None
    device_stats = {}
    reasons = set()
    gpu_samples = 0
    for row in rows:
        if row.get("type") != "sample" or not finite_number(row.get("unix")):
            continue
        now = row["unix"]
        interval = row.get("interval_seconds", now - previous if previous is not None else None)
        previous = now
        interval = interval if finite_number(interval) and interval > 0 else None
        interval_fraction = 1.0
        if bounds:
            if interval is None:
                if not bounds[0] <= now <= bounds[1]:
                    continue
            else:
                overlap = max(0, min(now, bounds[1]) - max(now - interval, bounds[0]))
                if not overlap:
                    continue
                interval_fraction = overlap / interval
                interval = overlap
        count += 1
        first = min(first, now) if first is not None else now
        last = max(last, now) if last is not None else now
        if interval is not None and finite_number(row.get("host_cpu_percent")):
            weighted_cpu += interval * row["host_cpu_percent"]
            covered += interval
        if finite_number(row.get("memavailable_kib")):
            min_available = min(min_available, row["memavailable_kib"]) if min_available is not None else row["memavailable_kib"]
        if finite_number(row.get("swaptotal_kib")) and finite_number(row.get("swapfree_kib")):
            swap = row["swaptotal_kib"] - row["swapfree_kib"]
            max_swap = max(max_swap, swap) if max_swap is not None else swap
        processes = row.get("processes", [])
        if type(processes) is list:
            for process in processes:
                if not isinstance(process, dict):
                    continue
                delta = process.get("cpu_seconds_delta")
                if finite_number(delta) and delta >= 0:
                    process_cpu += delta * interval_fraction
                    process_delta_count += 1
            for field, metric in (("rss_kib", "rss"), ("pss_kib", "pss"), ("private_kib", "private")):
                # Partial samples cannot pretend to be a complete process-tree sum.
                if processes and all(isinstance(p, dict) and finite_number(p.get(field)) for p in processes):
                    total = sum(p[field] for p in processes)
                    if metric == "rss":
                        max_rss = max(max_rss or 0, total)
                    elif metric == "pss":
                        max_pss = max(max_pss or 0, total)
                    else:
                        max_private = max(max_private or 0, total)
        gpu = row.get("gpu", {})
        if not isinstance(gpu, dict):
            continue
        if gpu.get("available") is False:
            reasons.add(str(gpu.get("reason", "sensor unavailable")))
        if finite_number(gpu.get("util_pct")):
            gpu_samples += 1
            key = (str(gpu.get("source", "unspecified")), str(gpu.get("device", "unspecified")),
                   str(gpu.get("utilization_basis", "device_utilization")))
            value = device_stats.setdefault(key, {"source": key[0], "device": key[1], "utilization_basis": key[2],
                "samples": 0, "covered_seconds": 0.0, "util_weighted_sum": 0.0,
                "peak_util_pct": None, "peak_mem_used_mb": None, "mem_total_mb": None})
            value["samples"] += 1
            if interval is not None:
                value["covered_seconds"] += interval
                value["util_weighted_sum"] += interval * gpu["util_pct"]
            value["peak_util_pct"] = max(value["peak_util_pct"] or 0, gpu["util_pct"])
            for name in ("mem_used_mb", "mem_total_mb"):
                if finite_number(gpu.get(name)):
                    target = "peak_mem_used_mb" if name == "mem_used_mb" else name
                    value[target] = max(value[target] or 0, gpu[name])
    for value in device_stats.values():
        value["weighted_util_pct"] = value.pop("util_weighted_sum") / value["covered_seconds"] if value["covered_seconds"] else None
    return {"status": "measured" if count else "not_measured", "samples": count,
            "first_unix": first, "last_unix": last, "cpu_covered_seconds": covered,
            "weighted_host_cpu_percent": weighted_cpu / covered if covered else None,
            "tracked_process_cpu_seconds_lower_bound": process_cpu if process_delta_count else None,
            "tracked_process_cpu_delta_count": process_delta_count,
            "min_mem_available_kib": min_available, "max_swap_used_kib": max_swap,
            "max_observed_sum_rss_kib_includes_shared_pages": max_rss,
            "max_observed_sum_pss_kib": max_pss, "max_observed_sum_private_kib": max_private,
            "gpu": {"status": "measured" if gpu_samples else "unavailable", "measured_samples": gpu_samples,
                    "total_samples": count, "reasons": sorted(reasons), "devices": list(device_stats.values())}}


def estimate_remaining(plan, baseline, current_books, workers, identity):
    """Coverage-qualified estimate, not production autotuning or a completion promise."""
    result = {"status": "unavailable", "reason": "no compatible baseline and plan", "matched_books": 0,
              "unknown_books": None, "estimated_remaining_worker_seconds": None,
              "optimistic_wall_lower_bound_seconds": None, "workers": workers}
    if not plan or not baseline or not isinstance(plan.get("changed"), list):
        return result
    old_identity = baseline.get("identity", {})
    stage = "resolution_fingerprint" if identity.get("resolution_fingerprint") else "engine_fingerprint"
    if not identity.get(stage) or identity.get(stage) != old_identity.get(stage):
        result["reason"] = "resolution/engine fingerprint mismatch or missing"
        return result
    history = {(x.get("source_name"), x.get("canonical_he_title")): x for x in baseline.get("book_costs", [])
               if isinstance(x, dict) and x.get("complete") is True}
    spent = {(x["source_name"], x["canonical_he_title"]): x["line_count"] for x in current_books}
    total = largest = 0.0
    matched = unknown = 0
    for item in plan["changed"]:
        key = (item.get("source_name"), item.get("canonical_he_title"))
        old = history.get(key)
        ranges = item.get("context_ranges", item.get("ner_ranges"))
        if not isinstance(ranges, list) or any(not isinstance(r, list) or len(r) != 2
                or any(type(n) is not int for n in r) or r[1] <= r[0] for r in ranges):
            unknown += 1
            continue
        lines = max(0, sum(right - left for left, right in ranges) - spent.get(key, 0))
        if not lines:
            continue
        if not old or not finite_number(old.get("worker_wall_seconds")) or not old.get("line_count"):
            unknown += 1
            continue
        cost = old["worker_wall_seconds"] * lines / old["line_count"]
        matched += 1
        total += cost
        largest = max(largest, cost)
    result.update(status="estimate" if matched else "unavailable", matched_books=matched, unknown_books=unknown,
                  reason="historical per-book average; current text/citation mix and unmeasured overhead may differ",
                  estimated_remaining_worker_seconds=total if matched else None,
                  optimistic_wall_lower_bound_seconds=max(total / workers, largest) if matched and workers > 0 else None)
    return result


def carried_book_costs(previous, books):
    """Complete costs of books this run did not attempt, from the previous summary.

    A run that resolves few or no books must not erase the history the next run
    schedules by. Rows stay in one engine's units: once this run completes a book,
    other engines' rows are dropped. Scheduling hints only, never output evidence.
    """
    if not isinstance(previous, dict):
        return []
    attempted = {(book["source_name"], book["canonical_he_title"]) for book in books}
    engines = {book["engine_fingerprint"] for book in books if book["complete"]}
    carried, seen, duplicates = {}, set(), set()
    for name in ("book_costs", "carried_book_costs"):
        rows = previous.get(name)
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("complete") is not True:
                continue
            key = (row.get("source_name"), row.get("canonical_he_title"))
            if not all(isinstance(part, str) and part for part in key) or key in attempted:
                continue
            if key in seen:
                duplicates.add(key)
            seen.add(key)
            if not engines or {row.get("engine_fingerprint")} == engines:
                carried[key] = row
    return [carried[key] for key in sorted(carried) if key not in duplicates]


def summarize(run_dir, *, identity=None, baseline=None, plan=None, workers=1):
    root = Path(run_dir)
    reader = Reader()
    supplied = identity or {}
    identities = {key: supplied.get(key) for key in IDENTITY_FIELDS}
    for key, env in (("run_id", "GITHUB_RUN_ID"), ("run_attempt", "GITHUB_RUN_ATTEMPT"), ("linker_commit", "GITHUB_SHA")):
        identities[key] = identities[key] or os.environ.get(env)
    phase_path, host_path = root / "perf/phases.jsonl", root / "perf/host.jsonl"
    phases = summarize_phases(_current_rows(reader.rows(phase_path), reader, phase_path, identities), reader)
    paths = sorted((root / "logs").glob("perf-*.jsonl"))
    if not paths:
        reader.missing.append(str(root / "logs/perf-*.jsonl"))
    cpu, books = summarize_cpu(paths, reader, identities)
    host = summarize_host(_current_rows(reader.rows(host_path), reader, host_path, identities))
    # Final service snapshot only. Cumulative snapshots must never be added together.
    gpu_metrics = reader.object(root / "perf/gpu_metrics.json")
    work = reader.object(root / "relink_work.json", optional=True)
    # Optional hints: an unreadable history is not a gap in this run's measurements.
    previous = Reader().object(root / PREVIOUS_SUMMARY, optional=True)
    gpu = {"status": "measured" if gpu_metrics is not None else "not_measured",
           "counter_basis": "one_final_cumulative_snapshot; includes probes/warmup unless service separates them",
           "service_metrics": gpu_metrics}
    for phase in phases:
        # Rates share the exact phase denominator; CPU lines are attempted batch lines,
        # not the full plan and not a count of distinct published lines.
        cpu_intervals = sum(item["phase"] == "cpu" for item in phases)
        lines = cpu["counts"].get("lines") if phase["phase"] == "cpu" and cpu_intervals == 1 else None
        phase["attempted_lines_per_second"] = lines / phase["wall_seconds"] if lines is not None and phase["wall_seconds"] else None
        # The full host scan above already reports malformed/foreign rows. Re-reading
        # for clipped windows must not multiply their diagnostic count per phase.
        window_reader = Reader()
        phase["host_sample_window"] = summarize_host(
            _current_rows(window_reader.rows(host_path, optional=True), window_reader, host_path, identities),
            bounds=(phase["start_unix"], phase["end_unix"])) if phase["start_unix"] is not None and phase["end_unix"] is not None else None
    result = {"schema_version": SCHEMA_VERSION, "generated_at": datetime.now(timezone.utc).isoformat(),
              "status": "partial" if reader.missing or reader.issue_count or not phases
              or cpu["status"] == "not_measured" or host["status"] == "not_measured"
              or any(p["wall_seconds"] is None for p in phases) else "complete",
              "identity": identities,
              "definitions": {
                  "phase_wall_seconds": "paired event duration; overlapping phases must not be added",
                  "worker_spans": "sum of elapsed batch spans across workers, not process CPU or run wall time",
                  "nested_resolve_spans": "subspans within resolve_seconds; never add to outer totals",
                  "batch_process_cpu_seconds": "sum of per-batch process_time deltas, excludes other processes and uninstrumented startup",
                  "tracked_process_cpu_seconds_lower_bound": "sum of /proc own-CPU deltas; excludes unsampled process lifetimes and first observations",
                  "book_costs": "observed attempted batches; repeated/retried work is included, missing book hashes are null",
                  "carried_book_costs": "complete costs of books this run did not attempt, carried from the previous summary in one engine's units; scheduling hints only",
                  "memory": "sampled peaks, not guaranteed lifetime maxima; RSS includes shared pages",
                  "phase_host_samples": "wall-timestamp interval overlap; boundary samples are proportionally weighted, not exact per-phase process CPU",
                  "gpu": "hardware telemetry and cumulative model-service timers are independent; missing sensor is not zero utilisation"},
              "phases": phases, "cpu": cpu, "host": host, "gpu": gpu, "work": work,
              "book_costs": sorted(books, key=lambda b: (b["source_name"], b["canonical_he_title"])),
              "carried_book_costs": carried_book_costs(previous, books),
              "slowest_books": sorted(books, key=lambda b: -b["worker_wall_seconds"])[:50],
              "eta": estimate_remaining(plan, baseline, books, workers, identities),
              "diagnostics": {"missing_inputs": reader.missing, "issue_count": reader.issue_count, "issues": reader.issues}}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--identity", type=Path, help="JSON identity object; never inferred from mutable HEAD")
    parser.add_argument("--baseline-summary", type=Path)
    parser.add_argument("--plan", type=Path, help="pinned ner_plan.json, for optional cost-weighted ETA")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    result = summarize(args.run_dir, identity=read_json(args.identity) if args.identity else None,
                       baseline=read_json(args.baseline_summary) if args.baseline_summary else None,
                       plan=read_json(args.plan) if args.plan else None, workers=args.workers)
    write_json_atomic(args.output, result)
    print(f"perf summary: {result['status']}; {len(result['phases'])} phase intervals; "
          f"{result['cpu']['counts'].get('batches', 0)} CPU batches; "
          f"GPU sensor {result['host']['gpu']['status']}; {args.output}")


if __name__ == "__main__":
    main()
