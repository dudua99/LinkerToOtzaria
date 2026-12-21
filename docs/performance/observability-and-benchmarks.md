# Relink performance evidence and equivalence gates

The performance tools answer two independent questions: where the run spent time,
and whether a proposed change produces the same links. A smaller fixture passing
is useful evidence; it does not certify a full relink, a different GPU backend,
or a production memory/concurrency budget.

## Durable run summary (O1)

Record phase boundaries into the same run directory:

```sh
python3 ci/perf_event.py --output "$RUN_DIR/perf/phases.jsonl" --phase ner --event start
# Run the existing NER command.
python3 ci/perf_event.py --output "$RUN_DIR/perf/phases.jsonl" --phase ner --event end --status success
```

The Python API is `record_event(path, phase, event, instance="default", status=None)`.
Use a distinct `instance` for intentional repeated phases. Each event records the
host, Linux boot ID, run ID/attempt, commit, UTC epoch and monotonic clock. A phase
without both boundaries stays incomplete; a clock from another host, boot or run
is never subtracted. A non-Linux host uses a labelled wall-clock fallback.

Before stopping the GPU service, save its final `/metrics` response to
`$RUN_DIR/perf/gpu_metrics.json`. Then summarize, including on failed/cancelled runs:

```sh
python3 ci/summarize_perf.py \
  --run-dir "$RUN_DIR" --output "$RUN_DIR/perf_summary.json" \
  --identity "$RUN_DIR/perf/identity.json"
```

`identity.json` may contain `run_id`, `run_attempt`, `linker_commit`,
`engine_fingerprint`, `resolution_fingerprint`, `snapshot_sha256`, `model_identity`,
`normalizer_identity`, `environment`, `cache_mode`, `stage_identities`, and `cache`.
The latter two retain the stage-specific fingerprints and cache hit/miss/provenance
records. Supply immutable identities for the executed inputs, not a later mutable
checkout HEAD. If omitted, GitHub run coordinates and commit come from the environment.

The summary has its own versioned schema in `schema/perf_summary.schema.json`.
It is a separate release/diagnostic asset, outside the link payload hash and the
strict cross-repository `relink_manifest.json` contract. Missing files and malformed
JSONL tails produce a partial report with diagnostic reasons. They never become a
zero duration, zero GPU utilization or a success certificate. JSON duplicate keys
and non-finite values are rejected by the reader. Detailed error examples are capped
at 100; the full error count is retained. Quantile memory is bounded: counts, totals
and maxima are exact, and quantiles explicitly say when a deterministic reservoir
was used.

The workflow captures service counters before teardown, including a failed NER
command, and retains the last successfully captured response. Host sampling runs
on each compute target and on the Oracle resolver. Setup, model startup, planning,
NER, the engine, teardown and packing have separate clocks where that topology
executes them. The server's legacy online engine still includes its inference
calls inside the engine interval; that interval alone is not a pure resolver
benchmark.

`ci/finalize_perf_summary.py --run-dir "$RUN_DIR" --workspace "$GITHUB_WORKSPACE"`
refreshes the compute report **after** packing and the existing publication-work
validation/corrected pool counts. It accepts that publication copy only for the
same run and attempt. Stale optional summaries are removed before regeneration.
Oracle diagnostics are uploaded by `always()` steps before workspace cleanup.
These diagnostic steps are nonblocking; they cannot certify or suppress a failed
link publication gate. In particular, a resolver-only setup does not reuse a
surviving producer `stage_fingerprints.json` as its current GPU identity.

The compute report becomes an immutable asset in the content-addressed release.
Publishing, output-pointer creation and baseline commit therefore use a separate
`publisher_perf.json` with their step outcomes, paired clocks and the exact compute
report descriptor. They never edit an already published compute report. The small
completion report is retained in the optional prerelease
`linker-perf-RUN-ATTEMPT`; its upload is bounded to 60 seconds, with a 90-day Actions
artifact fallback. Its own diagnostic upload is explicitly outside the measured
publisher interval. Detailed compute logs retain the existing 14-day policy.

An empty-delta run with identical lineage can reuse a previously published payload.
Its handoff carries the current run's optional compute summary beside the new
manifest and the verified release pointer. No asset in the old payload release is
changed. The completion report records `publication_mode: "reuse"`, the selected
release tag, and separate `reuse` (validation) and `pointer` clocks. A complete reuse
report requires both steps to succeed, both clocks to finish successfully, and the
ordinary `publish` and `baseline` steps to be skipped. Failed validation or pointer
publication stays partial; skipped writes are never invented as measured work.

### Read the units correctly

| Field | Meaning | Do not infer |
| --- | --- | --- |
| `phases[].wall_seconds` | Paired phase duration, monotonic when boot/host match | A sum of overlapping/nested phases is total runtime |
| `cpu.summed_worker_spans` | Sum of elapsed instrumented spans across all workers | Machine CPU seconds or run wall time |
| `cpu.nested_resolve_spans` | Subspans already inside `resolve_seconds` | Additional time to add to the outer total |
| `cpu.batch_process_cpu_seconds` | Per-batch process CPU deltas | Startup, other services or uninstrumented work |
| `host.tracked_process_cpu_seconds_lower_bound` | `/proc` own-CPU deltas for observed process lifetimes | Short-lived unsampled children or the first observation of a PID |
| `host.weighted_host_cpu_percent` | Interval-weighted utilization of the whole host | Instantaneous utilization from `ps %CPU` |
| `phases[].host_sample_window` | Host samples clipped to phase UTC boundaries | Exact CPU work split at a phase boundary; it weights boundary samples proportionally |
| `gpu.service_metrics` | One final cumulative service snapshot, including probes/warmup unless separately counted | Hardware GPU utilization or a sum of all historical snapshots |
| `max_observed_sum_rss_kib_includes_shared_pages` | Sum of sampled process RSS | Total unique memory: shared pages are counted repeatedly |
| `max_observed_sum_pss_kib` / `private_kib` | Complete sampled process-list sums when readable | Guaranteed lifetime peaks or values for unreadable processes |

The sampler retains `ps` lifetime CPU percentage only with an explicit basis label.
Interval CPU is computed from own `utime+stime`, keyed by PID and start ticks; child
CPU is not added into parents a second time. PSS and private memory come from
`smaps_rollup` when permitted. Missing sensors remain absent/null.

On WSL, after Linux GPU probes fail, an optional fixed PowerShell PDH query reads
Windows GPU Engine and adapter memory counters. It sums processes on the same
physical engine and selects the busiest engine. It does **not** sum distinct
engines and call that GPU utilization. The source and basis explicitly say that
other Windows applications are included. `LINKER_WSL_GPU_DEVICE` can select the
actual `luid_..._phys_N` adapter. Localized/unavailable counters remain unavailable;
no empty readings or fabricated VRAM capacity are emitted.

### Cost history and ETA

`book_costs` contains the exact book identity, attempted line count, worker span
sum, entity count, source hash and engine/resolution identity when known. A cost
row becomes `complete:true` only after a matching `book_done` event, with complete
outer timers, exact identity and eligible line count. Retries/duplicated batch work
remain visible and cannot masquerade as a complete clean cost sample.

A relink resolves exactly the books whose source changed, or every book after an
engine change, so a cost bound to the exact source hash, line count and engine
never matches a real run. The scheduler therefore scales a book's last complete
cost per current eligible line. Rows must share one engine, so books compare in
one unit; any single engine can rank them, because the order never decides output.
Incomplete, duplicate, mixed-engine, corrupt or oversized history keeps the
existing stable fallback order. `carried_book_costs` holds the complete costs of
books a run did not attempt, from the restored `previous_perf_summary.json`, so a
run that resolves few or no books does not erase the next run's history. Once a
run completes a book, rows from other engines are dropped.

Optional `--baseline-summary old/perf_summary.json --plan ner_plan.json --workers N`
adds a coverage-qualified historical estimate. `--plan` takes the pinned NER plan,
not aggregate `relink_work.json`. Missing books are counted explicitly. The wall
lower bound is the larger of total estimated worker seconds divided by workers and
the largest unsplittable book; this is not a deadline. It does not alter production
concurrency, and different text/citation mix or unmeasured overhead can invalidate
historical rates.

### Live progress during CPU resolution

The incremental driver prints the work estimate in its existing minute-by-minute
progress line. It no longer divides elapsed time by the number of completed books.
One expensive remaining book can therefore keep a substantial estimate even after
thousands of short books finish. An incomplete book fraction never rounds the book
percentage to 100.0%, or a positive historical estimate to `eta ~0:00`.

Live historical costs require the exact engine identity (they estimate absolute
seconds) and complete historical work, scaled to the **eligible** line count from
a digest-checked book manifest. Planned row ranges cannot substitute for that
count: headings, skipped rows and context escalation make them different.
Metadata is loaded once, with an
8 MiB history/root-manifest cap, a 2 MiB per-book cap and a 64 MiB combined book
manifest cap. Missing history or a history without matching completed engine
entries avoids the manifest scan entirely.
This diagnostic reader checks metadata; the resolver independently retains its
full raw-payload and snapshot validation gate.

The driver snapshots existing metric-file offsets before starting workers, then
reads at most 256 KiB per worker per report. It ignores foreign attempts and old
timestamps, retains partial JSONL writes safely, and deduplicates batches across
worker replacements. A 200,000-batch cap bounds its tracking memory; finished books
are removed from that state. It never rescans full historical logs, raw NER payloads
or checkpoint trees on each progress tick. A backlog explicitly makes ETA unknown
until the bounded reader catches up.

For covered pending books, completed eligible batches reduce their historical work
cost proportionally. The optimistic wall estimate is the larger of remaining
worker cost divided by fresh-heartbeat workers and the largest remaining whole-book
cost. This is a historical estimate, not a deadline: citation mix within a book,
startup, memory limits and final assembly can change it. Partial coverage reports
the covered work separately and keeps the total ETA unknown. A completed batch
count without the final book ledger marker also leaves finalization time unknown.
Checkpoint-adopted books do not inflate current throughput.

Worker state is reported with separate evidence: fresh current-invocation
heartbeats, workers with newly observed batch progress in the last interval, and
kernel-owned pending books (including books with a recorded recovery). A heartbeat
alone is not proof of CPU work. The existing active-book file lacks PID/generation
ownership, so the driver never assigns its claim to a specific worker. Workers
without observed batch advancement stay `activity unknown (waiting/startup/long
batch)`; they are not declared idle or stalled. A legitimate single batch may run
for longer than the reporting interval.

## Canonical output equality (O2)

```sh
python3 scripts/compare_linker_outputs.py \
  --baseline baseline/artifacts --candidate candidate/artifacts \
  --kind artifacts --corpus recorded-ner.json.gz --output equality.json
```

Every record is schema-validated. The comparator preserves file coverage, record
order, duplicates, book/line identity, source hash, offsets, target ref, context and
relative direction. A duplicate citation anchor is invalid, not deduplicated. It
also rejects unknown fields, symlinks, duplicate JSON keys and malformed data.
Only JSON whitespace and object-key order are immaterial. With a source corpus,
it additionally verifies source hashes and UTF-16 boundaries, including surrogate
pair boundaries. Empty output requires an explicit `--allow-empty` for a pinned
zero-link case; two accidentally empty directories cannot certify a run.

Raw GPU output uses `--kind raw-ner --corpus CORPUS`. The supported envelope is
`{results:[...]}` with optional `schema_version:1`, `corpus_sha256`,
`service_identity`, and `model_backends`. Count, order and every entity/part span
are validated against the exact normalized text. Service identity includes code
and tuning, so it may intentionally differ between the two sides; both identities
are retained in the report. Stable model/tokenizer/normalizer/data identities must
be pinned independently in the benchmark manifest. `--kind ner-batches` compares
an extracted **batch-only** JSON tree, validates normalization hashes and requires
exact coverage of every source corpus row. Do not pass a directory containing
handoff manifests as if those were batch payloads.

## Paired command benchmark and resource curves

`schema/relink_benchmark.schema.json` defines a strict manifest. The runner also
enforces content hashes, safe pinned file paths, corpus/output compatibility,
required executed-code roles and production repetition counts. The manifest records:

- Profile: `cpu-fixed-ner`, `gpu-raw`, or `end-to-end`.
- Dataset class: `fixture` or `production`; cache protocol: `process-cold`, `warm`,
  or `explicit-reset`. Cache clearing/warmup must be explicit in the pinned commands.
- Immutable snapshot, model, tokenizer, normalizer, resolver dump, baseline code
  revision and candidate code revision identities.
- Pinned files (`path`, `sha256`, `role`), including corpus, `baseline-code`, and
  `candidate-code`; CPU mode also requires a `recorded-ner` role.
- Baseline/candidate `argv` arrays, optional `cwd` and environment, output kind/path,
  repetitions, timeout, optional wall regression and memory thresholds.

Prepare a manifest in a validation workspace containing the pinned input/code
files. Relative file pins cannot follow symlinks or escape that workspace. `cwd`
may point at the separate baseline/candidate patched Sefaria checkouts. Commands
may use `{manifest_dir}`, `{corpus}`, `{output_dir}`, `{workers}`, `{repeat}` and
`{soak_seconds}`; substitution is literal, never shell evaluation. The output path
is relative to each isolated run directory. A command must consume `{output_dir}`.

```sh
# Validate pins and save a concrete plan; no benchmark subprocess runs.
python3 scripts/benchmark_relink.py --manifest validation/manifest.json --output-dir validation/plan

# Execute the reviewed fixture plan in a fresh output directory.
python3 scripts/benchmark_relink.py --manifest validation/manifest.json --output-dir validation/run --execute

# An explicit production corpus run and an explicit benchmark-only worker sweep.
python3 scripts/benchmark_relink.py --manifest validation/production.json --output-dir validation/curve \
  --execute --allow-production --worker-curve
```

The resource catalog defaults to `ci/relink_profiles.json`, or an explicit
`--resource-profiles` path. Its bytes and selected configuration are retained in
the report. Current defaults are local 12 workers, Oracle 2, server 3; opt-in curves
are local 1/4/8/12, Oracle 1/2, server 1/2/3. The runner never writes back an optimal
worker count. Production repetitions must be at least three. Baseline/candidate
order alternates per repetition. Pre-existing output is refused; input pins are
rechecked after execution and after fault scenarios. Every successful paired output
must match, and every baseline repetition must be deterministic before a wall ratio
is accepted. A fixture result is explicitly labelled as harness evidence.

`benchmark_report.json` is updated after each child/paired comparison. It records
wall time, actual `wait4` user/system CPU, maximum reported RSS, logs, return codes,
timeouts, corpus rate, equality, identity and the independent acceptance gates.
`wait4` covers the child and descendants it reaped, not a pre-existing GPU or Mongo
service; use the service/host metrics for their cost. Its RSS is not simultaneous
process-tree PSS. A failed equivalence or nondeterministic baseline suppresses the
reported accepted timing ratio. The full-production-relink gate always remains
`not_run`: a bounded benchmark alone cannot pass it.

### Explicit crash, bounded memory failure, and soak

The manifest may declare `faults` with a safe name, `kind`, and concrete `resume_argv`:

- `kill-process-group` requires `after_seconds`. The runner kills its own isolated
  group and reruns the explicit recovery command against the same output directory.
- `address-space-limit` requires `address_space_bytes`; Linux `RLIMIT_AS` bounds the
  child. This is a bounded allocation-failure experiment, **not** a claim to have
  reproduced the machine's OOM killer. Unsupported platforms report unsupported.

`--run-faults` is required to execute those experiments. The fault must really cause
a nonzero exit, recovery must succeed, and recovered canonical output must match
the clean baseline. Production fault commands should use the real checkpointed
driver: `replay_fixed_ner.py` deliberately refuses to adopt stale output and does
not pretend to exercise production checkpoint recovery.

`--soak-seconds N` requires both pinned commands to consume that token, succeed,
and run for at least that duration. Without it, the soak gate remains `not_run`.
GPU load generation/warmup is owned by `ci/ner_shared_model_probe.py`; the runner
does not add an implicit expensive soak to ordinary CI.

## Real CPU producer with fixed NER

From each independently patched Sefaria checkout, using its pinned environment:

```sh
PYTHONPATH=. python /path/to/LinkerToOtzaria/scripts/replay_fixed_ner.py \
  --engine /path/to/selected-checkout/src/link_books.py \
  --corpus /validation/whole-books.json.gz --snapshot-db /validation/lines_snapshot.db \
  --output-dir /validation/baseline-run --workers 2
```

The real resolver, real target checks and selected checkout's `NerBundle` run in
fresh spawned processes. Each worker owns whole books; no intra-book parallelism
breaks ibid context. Fixed raw NER is materialized with production batch boundaries
and strict digests. Normalizer drift fails. A live inference request fails. Output
is canonical artifact JSONL and independently checked for source hash, UTF-16
offset, duplicate anchors, canonical target and target text availability.

The complete corpus shape is:

```json
{
  "schema_version": 1,
  "coverage": "complete-books",
  "provenance": {"snapshot_sha256": "<exact SQLite SHA-256>", "model_identity": "<pinned model>"},
  "books": [{"source_name": "Sefaria", "canonical_he_title": "<title>", "line_count": 123,
             "source_book_hash": "<standard 16-hex snapshot book hash>"}],
  "rows": [{"source": "Sefaria", "title": "<title>", "index": 0, "content": "<stored HTML/text>",
            "context": "<snapshot context>", "normalized": "<exact normalized input>", "ner": {"entities": []}}]
}
```

Retain every stored line, including headings and ineligible lines, in source index
order. Skipped lines have empty NER. The book hash is the production snapshot hash
over index/content/context with NUL separators. The reader checks the claimed
count/hash and compares the complete source tuples against the pinned snapshot;
self-consistent truncation is rejected. Existing `cases`/row-list fixtures require
`--allow-sparse-regression` and are explicitly marked sparse. The 13-case v41 fixture
is valuable regression coverage, not evidence of complete-book state continuity.

`replay_report.json` separates handoff preparation, per-book resolve/map wall time
and process CPU. Worker initialization is also measured separately, including
process CPU, construction time and maximum reported RSS. Baseline code uses its
full `library.get_linker("he")` startup; code with `build_citation_linker` uses that
actual production constructor, so the replay does not pre-apply the startup
optimization to the baseline. It records engine/dependency hashes and checks inputs stayed fixed.
It does not certify production fork-pool memory behavior, recycling, recovery or
full-run tail scheduling. Those need the real workflow on the qualified environment.

## Validation without the production stack

```sh
python3 -m unittest discover -s tests -p 'test_perf*.py' -v
python3 -m unittest discover -s tests -p 'test_replay_fixed_ner.py' -v
python3 -m unittest discover -s tests -v
```

These exercise strict mutation rejection, clock boundaries, missing sensors,
concurrent timing semantics, PID reuse, real bounded child processes, timeout and
crash/recovery orchestration, full-book snapshot coverage, and production handoff
materialization. Optional real resolver/GPU/soak/full-production evidence must be
reported separately with actual inputs, environment and test commands.
