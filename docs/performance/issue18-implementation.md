# Issue #18: implementation and qualification

This change implements the optimization and measurement work described in
[issue #18](https://github.com/Otzaria/LinkerToOtzaria/issues/18). The baseline is
Linker commit `d32a1adba00867e5233f1666bb742e20a9a5fed9`. Optimization work is kept
separate from permission to change production model batching, concurrency or
context reuse. A passing small replay is not evidence that a full production
relink will complete within a particular time or memory budget.

## What changes on the normal path

The CPU path reduces candidate scanning, fixes unbounded reverse Ref-cache
metadata, uses existence queries, avoids repeated NER descriptor scans and input
normalization, caches bounded context-free metadata, and initializes only the
citation pipeline. It keeps the original resolver search, reference-selection
policy, per-book ordering, source/NER validation and memory governor.

The NER path removes quadratic list construction, records separate model timers,
reuses HTTP connections and lightweight readiness, and journals completed batch
descriptors without rewriting their growing prefix. Local runs add a bounded,
content-addressed raw-NER cache with independent stage identities. The key covers
the exact ordered normalized transport batch, language, model/runtime and
numerical grouping settings. CPU-only implementation changes do not invalidate
that raw stage. This is batch-level reuse; insertion that changes transport
grouping can miss the cache and safely recompute.

Setup verifies extracted model files against their exact wheels and computes the
stage identity with the actual interpreter/backend before reusing or launching
the model service. The same NER fingerprint is part of its live service identity;
an old process cannot be reused under a newly installed runtime's cache key.

Local planning writes a verified optional companion so the CPU driver can reuse
the exact plan. An unchanged book's per-line baseline is reused only after source,
engine, schema and artifact checks. Standalone local runs receive the same durable
CPU checkpoint mechanism as serial runs. Completed immutable files can be linked
from a previous verified checkpoint generation; live worker files are never
hardlinked. Checkpoints survive compute completion until the publisher handoff
succeeds.

Standalone local raw-NER recovery does not require a CPU checkpoint. Dispatch a
new run on the updated revision with the same request ID, pinned snapshot and
Sefaria metadata/tag, `recovery_mode=true`, and the attested previous
`ner_checkpoint_source_engine_fingerprint`. Leave CPU source coordinates empty
when only inference is being reused across revisions. Under the host lease the
workflow first requires the existing raw checkpoint and preserves a hardlinked
backup under `raw-ner-backups/<request>/before-<run>-<attempt>`, swept after 14 idle
days like every other request's checkpoint, never before its source. The producer then
validates its normal request/input/batch contracts before rebinding the engine;
CPU resolution still runs under the new engine and strict release lineage.

## Coverage of all issue tasks

| Task | Implementation | Qualification / rollout |
|---|---|---|
| O1 | Structured CPU/subphase timers, actual process CPU, host/process memory and I/O sampling, model/service metrics, stage identities, explicit missing data, durable summaries and verified cost history. Live progress separates fresh heartbeats, observed batch advancement and aggregate book claims, with coverage-qualified cost-based ETA. | Diagnostic failure is nonfatal; unavailable sensors and unknown waiting/startup/finalization remain explicit. No book-count ETA or inference that every live worker is computing. See [measurement contract](observability-and-benchmarks.md). |
| O2 | Strict canonical/raw-NER comparator, pinned paired benchmark and fault runner, and real fixed-NER replay through the selected production reader and initializer. | Sparse regressions, complete-book replay, real-model parity and synthetic crash tests have distinct scope. Full target-host and full-corpus gates remain explicit. |
| C1 | Sorted passage candidate index with a proven literal book prefix; original regex and original candidate ordinals remain authoritative. | Unsupported regex forms fall back to the complete original scan. Differential upstream AST and real resolver regressions. |
| C2 | Primary LRU, canonical/alias membership and reverse-index membership now share a bounded lifetime. | Churn, overwrite, alias, clear and index-invalidation cases; no larger cache or RAM cap. |
| C3 | Exact-query `find_one(..., {"_id": 1})` for existence instead of counting all matches. | Original vstate/range behavior retained; real Mongo replay and predicate tests. |
| C4 | Direct `batch_start` lookup; hash/parse the same opened bytes; remove duplicate normalization in replay. | Same-size/same-mtime replacement still fails validation. No stat-only trust. |
| C5 | Bounded compiled alias/tractate patterns and exact quote-occurrence metadata; a lazy vocabulary-to-book index filters candidate books, shared by abbreviated ibid recovery. | Normalization, boundaries, order and duplicates remain part of equality checks. No broad regex rewrite. [Follow-up lookup measurements and limits](issue18-quote-index.md). |
| C6 | Bounded TermMatcher metadata cache keyed by language and exact text; cached containers are immutable and callers receive fresh lists. | No memoization of a context-sensitive resolver answer and no branch pruning. |
| C7 | Citation-only production constructor retains recognizer, reference resolver and category resolver; explicit entity-resolver sentinel. | Non-citation use fails loudly. Real replay chooses the actual old/new initializer separately. |
| C8 | Verified empty NER avoids parser allocations while preserving the upstream bulk/context loop; checkpoint line facts are computed once; final merge streams one sorted shard at a time. | Exact-byte merge checks and interrupted-write coverage. Full context traversal and checkpoint validation remain. |
| C9 | Whole-book longest-first scheduling can use completed historical costs bound to exact book hash, line count and engine identity. | Corrupt/stale/partial history falls back deterministically. No contextful book splitting. |
| C10 | Explicit worker/memory catalogs and repeatable benchmark worker curves. | Existing production worker counts/caps retained. Mac results do not qualify WSL/ROCm or Oracle budgets. |
| G1 | Exact citation-text deduplication for ref-parts, occurrence-preserving expansion and a byte-bounded in-process cache. | Implemented and real-model parity checked; `LINKER_NER_REF_PART_DEDUP=0` and cache disabled by default pending target-GPU soak. |
| G2 | Separate entity/ref-parts batch sizes and optional character budgets; a long item travels whole. | Defaults preserve existing model call sizes. Alternate settings require exact real-model output and resource qualification. |
| G3 | Linear flattening, explicit occurrence IDs and separate inference/partition/serialization metrics. | Default path preserves wire ordering and object independence; real-model and HTTP parity. |
| G4 | Append-only durable descriptor journal with one final manifest; torn-tail recovery, duplicate/digest checks and finalized immutable books. | Existing strict consumer manifests remain; journal tests cover partial writes and replay. |
| G5 | One HTTP Session per producer process; lightweight identity-bound readiness with bounded refresh; required-GPU guard. | A wrong backend is a hard failure when GPU is required. Transport retries are bounded and schema errors remain fatal. |
| A1 | Normalization → raw NER → resolution → artifact identity DAG; content-addressed raw-NER cache, bounded entry reads, optional I/O failures, atomic writes and age-protected GC. | Model/backend/normalizer/input changes miss; CPU-only changes preserve raw cache. Recovery IDs and cache paths do not invalidate inference. |
| A2 | Runnable bounded whole-book producer/consumer experiment with one CPU pool, immutable verified handoffs, count/byte backpressure, inherited host lease and all-book final barrier. | Production remains sequential. [Experiment instructions](../performance-overlap.md) require measured combined RAM/VRAM and exact output before rollout. |
| A3 | Exact plan companion; unchanged-book baseline reuse; prepare-before-plan avoids loading local models for an empty delta. | Any identity or artifact drift recomputes. Snapshot index/query plan is checked in the validation evidence. |
| A4 | Durable standalone/serial local CPU recovery; immutable-file reuse and crash-safe checkpoint generations. | Exact run/request/topology/input identities remain mandatory; corrupted bytes are never adopted. |
| A5 | Separate local, Oracle and legacy-server profiles, single-thread native math and independent telemetry/qualification. | No unmeasured promotion of the local fork-pool or 12-worker profile to Oracle. |
| A6 | Documented state-convergence investigation with a concrete `IbidHistory` counterexample and a regression guard. | Matching the last three refs is insufficient. Suffix reuse/contextful chunks remain disabled; full correct fallback is the completed research outcome. |

## Evidence and reproducibility

The [CPU report](issue18_cpu_validation.md) includes the actual pinned upstream
classes and a structural microbenchmark. In its synthetic 24,000-key passage
fixture, the indexed path examined two candidates per lookup while returning the
same ordered results. With a primary Ref-cache limit of four and 20,000 accesses,
the old reverse metadata retained 40,000 entries; the new metadata retained four.
These are structural tests, not predictions of an end-to-end speedup.

The [GPU report](../performance-gpu.md) records official model weights on the
Mac's CPU backend, separate dedup/cache/batching profiles and an actual Flask HTTP
replay at concurrency 1/2/4/8. Every compared result matches the pinned upstream
wire representation. The reports retain variable timings: a tiny workload can
become slower with a different grouping. CPU-model parity does not qualify GPU
throughput or ROCm stability.

The [repeated complete-book CPU benchmark](issue18_complete_book_benchmark.md)
compares three alternating baseline/candidate pairs with exactly the same recorded
NER, snapshot and resolver dump. All three comparisons contain the same 2,316
canonical records, and each baseline repeats deterministically.

| Measure, median of three runs | Baseline | Candidate | Change |
|---|---:|---:|---:|
| Replay elapsed time | 242.131 s | 69.208 s | 71.42% less; 3.50× speedup |
| Measured process-tree CPU, user + system | 149.444 s | 46.423 s | 68.94% less |
| Maximum-reported process RSS | 874.484 MiB | 879.281 MiB | 0.55% higher |

This is a one-worker spawn replay on a 10-CPU arm64 Mac, with a fresh Python
process per run and shared warm Mongo/OS caches. Elapsed time includes the selected
real initializer and replay validation; it does not include live NER inference.
The CPU counter excludes the separate Mongo service, and maximum-reported RSS is
not aggregate process-tree PSS. These results do not establish a memory reduction,
a throughput result on ROCm/Oracle, or a full-library speedup. The linked report
preserves all six timings and their variability, immutable inputs and exact scope.

The complete-book recorded corpus contains 4,465 source rows from:

| Source | Book | Rows |
|---|---|---:|
| Sefaria | ר"ן על גיטין | 1,495 |
| Sefaria | ר"ש משאנץ על משנה טהרות | 396 |
| Sefaria | רי"ף בבא מציעא | 1,023 |
| Sefaria | תוספות על יבמות | 1,551 |

It retains headings, skipped rows, original context, normalized text and exact raw
NER, and uses whole books in source order. Strict replay independently compares
every source row with the read-only SQLite snapshot; self-reported coverage is
insufficient. The canonical comparator checks file coverage, row order, duplicate
anchors, book/source hashes, targets, context, relative direction and UTF-16
offsets. Real replay additionally verifies that targets are canonical and have
text in the pinned resolver dump.

Pinned validation inputs:

- Sefaria commit: `59291d9f8754de0062711bc1cd49214b0e618fc5`.
- GPU server commit: `d9da16119e9c0de64224d7b187cd999b2ead4bad`.
- Official models: `models-v1`; exact model-file hashes are in the fixture provenance.
- Mongo dump: `dump-v1`, combined archive SHA-256
  `5b2e63e17d4284754184f938cdbd7f10798e11e20cb46c286c3fe2e821a7081d`.
- Snapshot compressed SHA-256:
  `6d3cd9271c964b135d38e292238b440080b6ced38e82f9ea6cb827ba99c39002`.
- Snapshot SQLite SHA-256:
  `7b8a8ff975097595d54963280e10e89cee8f020bf161f5bd93cdbea75a3311f4`.
- Complete-book corpus SHA-256:
  `4bff763a9bca9a575b8c7258c9921573a4a9ae4da7090d66e70245cecd0cd7de`.
- Python 3.12.13; locked CPU dependencies, native math threads one, hash seed 26;
  isolated baseline and candidate Sefaria checkouts with their respective patches.

Run `scripts/prepare_cpu_validation.py` before the stdlib test suite to fetch the
four exact pinned upstream source files and apply baseline/candidate patches.
`REQUIRE_CPU_UPSTREAM_TESTS=1` makes missing upstream tests fail rather than skip.
CI does this automatically on a hosted runner; it never competes for the live
production GPU or host lease.

## Promotion and recovery policy

The main release fingerprint remains strict even though raw-NER reuse has a
separate identity. The repository's published baseline predates the semantic
citation fixes merged in PR #17, so this change must not register an output-neutral
adoption that would skip those fixes. Its reviewed lineage policy requires a full
relink. An already cached raw stage may shorten future CPU-only relinks; the first
run populating a new stage cache is cold.

Before enabling dedup/cache model settings, different batches, overlap or different
worker budgets in production, run the pinned real-model and resolver protocols on
that target host, repeat the paired timings, verify every artifact, measure RAM,
private growth, swap, GPU memory and actual CPU consumption, and exercise
interruption/resume. Keep the existing configuration if there is no measured
benefit or any output/resource regression. Rollout never substitutes more RAM or
more workers for a correctness check.

Known limits are explicit: the whole-book corpus is a representative integration
test, not all books; Mac spawn workers do not establish Linux fork/COW behavior;
GPU sensors may be unavailable under WSL; future cost history is only useful when
its source/engine identities match; the largest unsplittable book can still
determine the tail. No full production relink speedup is claimed by this PR.
