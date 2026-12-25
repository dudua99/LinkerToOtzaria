# Deep review of runtime PRs #45 and #53

Both changes are based on `feat/linker-recall-v45` (#44), not `main`. Review scope
is the optimization delta against `203fb35454dbce9fb1e68f88f3c8f16649d1e522`.
#45 is rebased and merged first; #53 is rebased onto that result. Existing
output-affecting v45 lineage remains output-affecting: this review does not
waive the full relink required by #44.

## Garbage collection: origin and continuing purpose

- `818c039e3bf4d60df0f28d0c76d334b2ec3fcaa7` (2026-07-22) introduced
  batch checkpoints and full GC before measuring memory and deciding whether
  to replace a worker. This let oversized books resume instead of being lost
  when the worker exhausted memory.
- `a9ae2d4` (2026-08-31) changed full GC after every batch to every 20 batches,
  or after every batch when memory reached 80% of the recycle cap.
- `d6209a8` (2026-09-03) added the forked worker pool, pre-fork collection and
  `gc.freeze()` for the shared library, and private-memory accounting in children.
  The pre-fork collection is distinct from the per-batch policy changed in #45.
- `e3d2e3f` (2026-09-03) added collection before judging apparent book growth,
  so cyclic garbage does not unnecessarily defer a book to the heavy phase.

Independently downloaded the performance artifact of successful full run
[48826818669](https://github.com/Otzaria/LinkerToOtzaria/actions/runs/48826818669).
It records 60,263 batches, 196,003.713 worker-seconds, and 60,315.025 GC-seconds:
**30.77% of worker wall time**. Its GC counters also report many collected
objects. They do not measure bytes returned to the OS; neither a claim that GC
was useless nor a claim that these pauses all reclaimed substantial memory
follows from those counters.

The safety purpose still applies. Live Sefaria caches cannot be collected, so a
worker can remain near its cap despite GC. #45 correctly preserves periodic
GC, always collects above the cap before deciding to recycle, and preserves
collection before heavy-book deferral. Only the near-cap trigger now waits for
2% cap growth from the lowest observed memory since the last collection.
The watermark belongs to the worker process and persists across books.

Added integration regressions for a watermark surviving multiple small books
and for above-cap garbage falling below the cap after collection, with no
worker recycle and with the post-GC memory recorded in metrics.

## CPU changes and corrections made during review

The normalization optimization keeps the same removal ranges and mappings.
The last step's output/mapping is unused; earlier steps reuse their already
computed removal list. The empty-entity shortcut has no entities to remap.
Chapter bounds still use the first and last available in-scope segments and
validate the final range; searching inward avoids querying every interior leaf.

Two cache boundaries needed strengthening before accepting #53:

1. `Ref.clear_cache()` and `Ref.remove_index_from_cache(title)` now expire the
   corresponding cached state arrays as well as Ref aliases. Invalidation also
   works when all Ref aliases have already been evicted.
2. Passage caching bounds payloads as well as entry count: patterns longer than
   1,024 characters and answers with more than 1,024 passage entries are returned
   in full without retention. The 8,192-entry bound includes negative answers.
   Ordering, duplicates, and caller-owned result lists remain unchanged.

Both new regression scenarios fail against the submitted patch and pass after
these corrections. Additional differential cases cover nested composers,
expanding replacements, and nested footnotes. The full pinned-source CPU suite
has 20 tests, including 3,003 normalization inputs. The setup script
resets all six managed upstream files; applying the patch to the exact pin
reproduces the edited sources byte for byte.

A local microbenchmark of 5,000 normalization mappings, repeated three times,
measured median 0.1805 s before and 0.1179 s after (~35% less). This measures only
that function on synthetic inputs, not production relink time. The authors'
whole-book timings/output comparisons are supporting evidence; this review did
not rerun a complete production library or qualify a new RAM/concurrency budget.
The existing worker caps, recycle checks, governor, and heavy-book policy stay.

## Local validation environment

Python 3.12 on macOS. Full-suite results and final commit/check status are posted
in each PR review. Linux-only process/RLIMIT checks are skipped on this host.
The unchanged artifact-restore tests invoke GNU `stat -c`; macOS BSD `stat`
causes six subtest failures in one test. Re-running the download/retry module
with the installed GNU coreutils on PATH verifies that environment requirement.
