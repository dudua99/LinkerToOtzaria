# CPU optimization validation for issue #18

## Scope and invariants

The baseline is LinkerToOtzaria `d32a1adba00867e5233f1666bb742e20a9a5fed9`
with its maintained patch applied to Sefaria
`59291d9f8754de0062711bc1cd49214b0e618fc5`. The candidate applies the new
`ci/sefaria_resolver.patch` to that same upstream pin. No test here substitutes a
different resolver, reduces candidate sets, truncates long input, removes
ambiguity, or changes citation transport boundaries.

The structural benchmarks below are small local CPU experiments. They do not
measure the share of production time spent in each function, GPU throughput,
Mongo query latency, private memory of the complete resolver, or end-to-end full
relink speed. Full corpus rollout still needs the production qualification and
exact artifact comparisons tracked by issue #18.

## Changes and their proof boundaries

| Issue task | Implemented change | Preserved behavior / qualification boundary |
| --- | --- | --- |
| C1 | A sorted literal-prefix index selects a superset of passage segment keys. | The original compiled regex remains authoritative. Original insertion order and duplicate passages are restored. Unsupported regex shapes fall back to the complete scan. No range, title or ambiguous candidate is discarded by a heuristic. |
| C2 | Primary Ref-cache entries and both reverse indexes now have the same lifetime. | Canonical keys, input aliases and `_obj` construction retain the prior LRU order. Eviction, overwrite, index invalidation and clear remove every corresponding membership. The production cache cap is unchanged. |
| C3 | `Ref.is_empty` uses `find_one(condition_query(lang), {"_id": 1}) is None`. | The exact predicate, language filtering, virtual-node handling and existing vstate branch are unchanged. The local whole-daf OR and explicit-range AND validation policies are unchanged. DB errors still propagate. |
| C4 | Validated batch descriptors are indexed by start. File bytes are read, hashed and parsed once; input normalization runs once. | Duplicate starts are rejected before indexing. Every use rechecks the bytes, including same-size/same-mtime replacement. No stat-based trust cache is used. Original source strings, normalized digest, exact line indices and payload schema remain checked. |
| C5 | Owned bounded compiled alias-regex caches and exact Tanakh quote-occurrence memoization. | Regex grammar, normalization and match mode are unchanged. Quote scans still inspect the complete available base corpus, count overlapping/repeated occurrences and fail closed for an incomplete corpus. Corpus replacement clears the quote cache. No final contextual link is memoized. |
| C6 | Context-free `TermMatcher` lookup reuses bounded tuples and returns fresh lists. | Language and exact part text are in the key. Only immutable title-map lookup is reused. Large keys and high-fanout results are resolved fully without being cached. Recursive resolver search, candidate ordering and context-dependent resolution remain unchanged. |
| C7 | Production creates NER, reference resolver and category resolver directly. | The unused person/topic resolver is replaced by an explicit rejecting sentinel. All current calls request citations; any future named-entity call fails loudly. Real pinned-runtime replay is the acceptance gate for this private builder API. |
| C8 | Validated empty NER rows avoid parser allocations, while still passing through the normal bulk linker. Checkpoint validation computes source hash and UTF-16 length once per represented line. Final artifact merging holds one sorted batch shard at a time. | Empty rows do not bypass resets, category processing, ibid state or document/offset mapping. Every resumed shard is still verified. Artifact sorting, duplicate preservation, atomic write, fsync and final replacement remain intact. A durable frontier that skips verification has **not** been enabled. |
| C9 | Optional `LINKER_COST_HISTORY` orders complete whole books by measured cost per eligible line. | Hints require `complete: true` and one engine across the history; duplicate, incomplete, mixed-engine, corrupt or oversized history is ignored. A book's cost is scaled to its current eligible lines, since a relink resolves edited books. No hints means the existing deterministic largest-line-count order. Unknown books use a measured median cost per line. No semantic work is skipped. |
| C10 / A6 | Unsafe stateful chunking and suffix reuse remain rejected, with explicit tests and the counterexample below. | Reordering whole books is safe. Independent chunks inside a stateful book are not introduced. Existing context-free cooperative batching remains available under its original guards. |

## Bounded metadata memory

The passage index adds one `(existing segment string, ordinal)` pair per distinct
segment; strings are referenced, not copied. It is built once with the library
and can be inherited by the existing fork pool. It is bounded by the static
passage corpus, rather than by the number of resolver queries.

The Ref reverse index now has one title membership and one owner mapping per
live primary key. Its size is at most the existing Ref cache limit. This repairs
the old append-only metadata leak without increasing the cache limit or worker
memory budget.

Term lookup holds at most 4,096 entries, each with at most 256 input characters
and 1,024 term references. Unusually large keys and result sets still resolve
completely and are not retained. Quote-occurrence memoization holds at most
4,096 input phrases of at most 2,048 characters; results contain book titles and
duplicate-occurrence markers, not copies of biblical text. Compiled tractate
scope patterns are capped at 128 entries; the two alias-pattern caches at 2,048
entries each. These are per-process caches and do not justify raising the
worker count or caps without private-memory measurements.

Final artifact construction no longer creates a second book-sized list of all
new records. It sorts one transport shard at a time and merges that ordered
stream with the existing reused-record list. Adjacent shard line partitions
must be strictly increasing; overlap fails before the atomic writer replaces
the previous artifact. This preserves the existing full stable-sort byte order
on valid partitions, including repeated equal records.

## Reproduce the actual upstream differential tests

Preparation requires Python's standard library, Git and network access to the
two pinned GitHub sources. Test execution itself needs no Django, database,
spaCy, transformer model or GPU. Use a new destination; preparation deliberately
refuses to overwrite previous evidence.

```bash
python scripts/prepare_cpu_validation.py --destination /tmp/cpu-upstream
export SEFARIA_CPU_SOURCE=/tmp/cpu-upstream/optimized
export SEFARIA_CPU_BASELINE=/tmp/cpu-upstream/baseline
export REQUIRE_CPU_UPSTREAM_TESTS=1
python -m unittest discover -s tests -p 'test_cpu_*.py' -v
```

For GitHub Actions, preparation supports `--github-env "$GITHUB_ENV"`; it writes
both exact paths and `REQUIRE_CPU_UPSTREAM_TESTS=1` for the next step. The required
flag turns missing source paths into a hard failure. Without the optional
prepared trees, ordinary dependency-free unit runs clearly report the upstream
tests as skipped rather than pretending to execute them.

Preparation records source-file and patch SHA-256 digests in
`validation_inputs.json`. The upstream classes and methods are extracted from
those **real patched files** through Python AST and executed with small injected
data providers. Production algorithms are not copied into a second test
implementation. Stateful upstream methods, passage ordering and cache eviction
are exercised directly; Mongo's matching behavior and network latency still
require the real-runtime qualification.

The tests cover:

- 20,000 Ref-cache accesses with cap four and reverse-index assertions; 4,000
  deterministic mixed canonical/alias/`_obj` accesses comparing old and new
  resolved values and LRU order; complete alias invalidation, overwrite and clear.
- Passage ranges, prefix-colliding titles, escaped punctuation, Hebrew titles,
  duplicates, original ordering and unsupported regex fallbacks, with an
  instrumented proof that unrelated keys are not scanned.
- Existence-query equivalence for zero, one and 100,000 matching-version counts,
  an empty projected document, language predicates, vstate bypass and DB errors.
- Term result ordering, duplicates, cache-list mutation isolation, language
  keys, negative entries, entry bounds, oversized keys and oversized fanout.
- Exact NER original-input binding, one normalization, empty-row behavior,
  short-normalizer replies, same-size/same-mtime corruption, duplicate JSON keys,
  restored recognizer after failure and indexed descriptor lookup.
- Regex grammar equivalence, complete-corpus quote ambiguity/overlap,
  cache invalidation, bounded cache size, historical scheduling identity and
  completion requirements, atomic byte-equivalent streaming artifact merge.
- Explicit rejection of stateful suffix reuse and cooperative chunks, plus the
  upstream history counterexample described below.

The focused final CPU run used Python 3.12.13: all 29 tests passed with no skips.
The complete isolated CPU worktree run covered 701 test cases with 14
environment-dependent skips and one expected integration failure:
`test_committed_fingerprint_has_a_reviewed_relink_policy`. The CPU branch does
not edit the separately owned fingerprint adoption/relink registry. All
functional and checkpoint tests passed. The final integration report is
authoritative for that policy gate, the complete merged PR and real-runtime
replay results.

## Local structural benchmark evidence

The committed `issue18_cpu_microbench.json` contains all raw timing samples,
Python/platform details and the candidate patch digest. Reproduce it with:

```bash
python scripts/benchmark_cpu_metadata.py \
  --baseline /tmp/cpu-upstream/baseline \
  --optimized /tmp/cpu-upstream/optimized \
  --output /tmp/cpu-microbench.json
```

On the local Python 3.12.13 run, the passage fixture had 24,000 segment keys,
12,000 books and 200 lookups per sample. Each indexed lookup tested two keys;
the baseline tested all 24,000. Ordered output was identical. Three baseline
samples were 4.648, 3.773 and 3.987 seconds; candidate samples were 0.0158,
0.00382 and 0.0322 seconds. Initialization was 0.0192 versus 0.0443 seconds.
These measurements demonstrate the structural reduction in this fixture, with
visible machine scheduling variance. They are not a production speedup claim.

With Ref-cache limit four and eight alternating references, at 10,000 calls the
baseline retained 20,000 reverse entries and about 1.175 MB of traced live
allocations; at 20,000 calls it retained 40,000 and about 2.353 MB. The candidate
retained four reverse entries at both checkpoints, with about 2.8 KB and 3.1 KB
of traced live allocations. The small remaining difference includes benchmark
measurement bookkeeping. This is a bounded-cache structural test, not a
measurement of total resolver RSS/private memory or copy-on-write savings.

## A6: why the existing sidecar is not a general suffix equivalence proof

`IbidContext` schema four stores book identity, batch start and extent, the
associated shard digest, normalized recent refs, last emitted ref, and the
preceding citation's line/end/failed/refs/trusted-ref tuple. Restart reconstructs
that state only for the exact verified shard. A missing or invalid sidecar
causes recomputation of that batch and every subsequent batch.

Pinned upstream `IbidHistory` also contains `_last_titles` and `_title_ref_map`
in addition to `_last_refs`, and separate last-title/last-reference limits.
Consider history A: `Old 1, Recent 0, Recent 1, Recent 2`, and history B:
`Recent 0, Recent 1, Recent 2`. Both have exactly the same last-three refs, but
only A retains the `Old` title lookup. The test executes the actual pinned
`IbidHistory` class and verifies this difference. Equality of recent normalized
refs is therefore not sufficient to prove arbitrary in-batch resolver state
equivalence.

Current `IbidContext` deliberately reconstructs recent-reference state at the
existing **transport** boundary. Preserving those boundaries preserves the
existing behavior; changing them or creating independently scheduled suffixes
would require a new proof. The sidecar also does not, by itself, bind a later
snapshot's full heading-derived placement, source context strings, original and
normalized text of no-output lines, all reset/failure effects, resolver/model
identity, or the old/new line mapping. Heading positions are rebuilt from the
whole current book. Previous-citation line/end values can change when source
lines move even if the final link count stays constant.

Accordingly, the implementation continues to reject per-line artifact reuse,
partial `ner_indices` coverage and cooperative batch claims for a stateful book.
It retains the whole-book fallback after potentially relevant edits. Verified
empty NER can use the existing narrowly proven inert-probe path; it is not
treated as a general proof that downstream state or source placement is equal.
Any future convergence experiment must compare the complete state and exact
suffix artifacts, including negative/reset events and offset/source identity,
against full replay before its feature gate can be enabled.

## Remaining performance qualification

Collect function-level profiles of representative Hartman commentary books,
both Aspaklaria volumes and ordinary books with fixed recorded NER. The existing
`resolve_seconds` wrapper includes descriptor IO, JSON, normalization and bulk
linker work; it must not be described as pure Sefaria CPU time. New
`resolve_detail_seconds` records those nested spans separately, while
`process_cpu_seconds` measures actual process CPU during the batch.

Every batch now carries book/source identity, source hash, engine fingerprint,
line extent, worker PID and generation. A successful unique book completion
produces `event=book_done`; incomplete/retried samples are excluded from exact
cost scheduling when completed line coverage differs. Nested spans and
`book_elapsed_s` must not be added again to outer batch-wall totals.

Keep the existing memory governor, exclusive claims, heavy phase, stall
recovery, exact cache identity and publish barrier. New durable checkpoint
frontiers, recursive-search rewrites and stateful suffix/chunk execution remain
off until their own profiles and equivalence evidence justify them. Scheduling
cannot shorten the lower bound of one giant sequential book that already
started at time zero; the exact resolver work reductions are necessary for
that case and for balanced full runs.
