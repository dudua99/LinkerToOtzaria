"""GPU-only producer for the content-addressed raw-NER handoff."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import re
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from linker_artifact import BookKey  # noqa: E402
from incremental import format_progress  # noqa: E402
from link_books import (  # noqa: E402
    BATCH_CHARS,
    BATCH_LINES,
    all_book_keys,
    book_lines,
    claim_id,
    transport_batches,
    validate_snapshot_contract,
)
from ner_handoff import (  # noqa: E402
    SCHEMA_VERSION,
    canonical_json,
    load_json_strict,
    safe_relative_path,
    sha256_bytes,
    sha256_file,
    validate_batch,
    validate_book_key,
    validate_ner_result,
    validate_plan,
    write_json_atomic,
)

CLAIM_STALE_SEC = 600
CLAIM_HEARTBEAT_SEC = 30
NER_MAX_WAIT_SEC = int(os.environ.get("LINKER_NER_MAX_WAIT_SEC", "1800"))
HEX64 = re.compile(r"[0-9a-f]{64}")
_HTTP_SESSION = None
_HTTP_SESSION_KEY = None
_RAW_CACHE = None
_RAW_CACHE_KEY = None
_READY_UNTIL = {}


def _http_session():
    """Reuse connections within a worker; never inherit a parent's live session."""
    import requests
    global _HTTP_SESSION, _HTTP_SESSION_KEY
    key = (os.getpid(), id(requests))
    if _HTTP_SESSION_KEY != key:
        if _HTTP_SESSION is not None:
            _HTTP_SESSION.close()
        _HTTP_SESSION = requests.Session()
        _HTTP_SESSION_KEY = key
    return _HTTP_SESSION


def _raw_cache():
    global _RAW_CACHE, _RAW_CACHE_KEY
    directory = os.environ.get("LINKER_RAW_NER_CACHE_DIR", "")
    fingerprint = os.environ.get("LINKER_NER_STAGE_FINGERPRINT", "")
    if not directory:
        return None
    if not directory or not HEX64.fullmatch(fingerprint):
        raise RuntimeError("raw NER cache requires a directory and a 64-hex stage fingerprint")
    budget = int(os.environ.get("LINKER_RAW_NER_CACHE_MAX_BYTES", str(20 * 1024 ** 3)))
    key = (os.getpid(), directory, fingerprint, budget)
    if _RAW_CACHE_KEY != key:
        from raw_ner_cache import RawNerCache
        _RAW_CACHE = RawNerCache(directory, fingerprint, max_bytes=budget)
        _RAW_CACHE_KEY = key
    return _RAW_CACHE


def _mark_recently_used(cache, texts):
    """Make RawNerCache.prune() least-recently-used instead of oldest-written.

    prune() evicts by mtime and a read never moved it, so an entry hit every week
    went first once it was old. Refresh it on each verified hit. This lives here,
    not in raw_ner_cache.py, because that file is a NER stage-identity source:
    editing it re-keys the cache and so discards every stored result once. A failed
    touch only leaves this one entry in write order.
    """
    try:
        os.utime(cache._path(cache._key(texts, "he")))
    except OSError:
        pass


def _recognize_batch(url, texts, label):
    """A cache-only producer never probes or loads the model service."""
    cache = _raw_cache()
    if cache is not None:
        cached = cache.get(texts, lang="he")
        if cached is not None:
            _mark_recently_used(cache, texts)
            return cached
    key = (os.getpid(), url, os.environ.get("LINKER_NER_SERVICE_ID", ""))
    if time.monotonic() >= _READY_UNTIL.get(key, 0):
        _wait_for_ner(url, label)
        _READY_UNTIL[key] = time.monotonic() + 60
    try:
        results = _post_bulk(url, texts)
    except Exception:
        _READY_UNTIL.pop(key, None)
        raise
    if cache is not None:
        cache.put(texts, results, lang="he")
    return results


def _log(label: str, message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} ner-{label} {message}", flush=True)


def _post_bulk(url: str, texts: list[str]) -> list[dict]:
    import requests
    endpoint = url.rstrip("/") + "/bulk-recognize-entities"
    response = None
    for attempt in range(3):
        try:
            response = _http_session().post(
                endpoint,
                json={"texts": texts, "lang": "he"},
                timeout=600,
            )
        except (requests.ConnectionError, requests.Timeout) as error:
            if attempt == 2:
                raise RuntimeError(
                    f"GPU transport failed after {attempt + 1} attempts: "
                    f"{type(error).__name__}: {error}"
                ) from error
            time.sleep(2 ** attempt)
            continue
        if response.status_code in {502, 503, 504} and attempt < 2:
            time.sleep(2 ** attempt)
            continue
        if not response.ok:
            body = response.text[:2000].replace("\n", "\\n")
            raise RuntimeError(
                f"GPU server HTTP {response.status_code} for {len(texts)} texts; "
                f"body={body!r}"
            )
        break
    assert response is not None
    try:
        data = json.loads(response.text, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        body = response.text[:2000].replace("\n", "\\n")
        raise RuntimeError(
            f"GPU server returned invalid/duplicate-key JSON for {len(texts)} texts: "
            f"{error}; status={response.status_code}; body={body!r}"
        ) from error
    if type(data) is not dict or set(data) != {"results"} or type(data["results"]) is not list:
        raise RuntimeError("GPU server returned an invalid bulk response")
    if len(data["results"]) != len(texts):
        raise RuntimeError(
            f"GPU server returned {len(data['results'])} results for {len(texts)} inputs"
        )
    for index, (result, text) in enumerate(zip(data["results"], texts)):
        validate_ner_result(result, text, f"gpu.results[{index}]")
    return data["results"]


def _unique_object(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError(f"duplicate key {key!r}")
        value[key] = item
    return value


def _wait_for_ner(url: str, label: str) -> None:
    deadline = time.monotonic() + NER_MAX_WAIT_SEC
    expected = os.environ.get("LINKER_NER_SERVICE_ID", "")
    while True:
        try:
            response = _http_session().get(
                url.rstrip("/") + "/otzaria-ready",
                timeout=min(10, max(0.1, deadline - time.monotonic())),
            )
            response.raise_for_status()
            value = json.loads(response.text, object_pairs_hook=_unique_object)
            if not isinstance(value, dict) or value.get("ready") is not True or value.get("inference_thread_alive") is not True:
                raise RuntimeError("NER readiness did not confirm a live inference thread")
        except Exception as error:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"NER unavailable after {NER_MAX_WAIT_SEC}s") from error
            _log(label, "NER unavailable; waiting up to 15s")
            time.sleep(min(15, remaining))
            continue
        # A wrong engine is not a transient availability problem: never wait or adopt.
        if expected and value.get("service_identity") != expected:
            raise RuntimeError("NER service identity does not match the requested engine")
        return


def _load_plan(
    args,
) -> tuple[
    dict,
    list[BookKey],
    dict[tuple[str, str], str],
    dict[tuple[str, str], tuple[tuple[int, int], ...]],
]:
    plan = load_json_strict(args.plan)
    validated = validate_plan(
        plan,
        request_id=args.relink_request_id,
        snapshot_sha256=sha256_file(args.snapshot),
        engine_fingerprint=args.engine_fingerprint,
    )
    books = [BookKey(item["source_name"], item["canonical_he_title"]) for item in validated["changed"]]
    hashes = {
        (item["source_name"], item["canonical_he_title"]): item["hash"]
        for item in validated["current_books"]
    }
    ranges = {
        (item["source_name"], item["canonical_he_title"]): tuple(
            (start, end) for start, end in item["ner_ranges"]
        )
        for item in validated["changed"]
    }
    return validated, books, hashes, ranges


def _plan_context_ranges(validated: dict) -> dict[tuple[str, str], tuple[tuple[int, int], ...]]:
    """Whole-book ranges of the context-probe books of a validated plan."""
    return {
        (item["source_name"], item["canonical_he_title"]): tuple(
            (start, end) for start, end in item["context_ranges"]
        )
        for item in validated["changed"]
        if "context_ranges" in item
    }


def _accepted_layouts(
    ner_ranges: tuple[tuple[int, int], ...],
    context_ranges: tuple[tuple[int, int], ...] | None,
) -> list[list[list[int]]]:
    layouts = [[list(item) for item in ner_ranges]]
    if context_ranges is not None:
        layouts.append([list(item) for item in context_ranges])
    return layouts


def build_producer_normalizer():
    """Construct the pinned training-time normalizer without importing sefaria.model."""
    from sefaria.helper.normalization import NormalizerComposer

    class ProducerNormalizer:
        def __init__(self):
            self.normalizer = NormalizerComposer(
                ["unidecode", "fn-marker", "html", "double-space", "maqaf", "cantillation"]
            )

        def _normalize_input(self, inputs):
            return [self.normalizer.normalize(value) for value in inputs]

    return ProducerNormalizer()


def _checkpoint_document(args, books, hashes, ner_ranges, context_ranges=None) -> dict:
    context_ranges = context_ranges or {}
    return {
        "schema_version": SCHEMA_VERSION,
        "relink_request_id": args.relink_request_id,
        "snapshot_sha256": sha256_file(args.snapshot),
        "engine_fingerprint": args.engine_fingerprint,
        "batch_lines": BATCH_LINES,
        "batch_chars": BATCH_CHARS,
        "books": [
            {
                "source_name": book.source_name,
                "canonical_he_title": book.canonical_he_title,
                "source_book_hash": hashes[(book.source_name, book.canonical_he_title)],
                "ner_ranges": [
                    [start, end]
                    for start, end in ner_ranges[
                        (book.source_name, book.canonical_he_title)
                    ]
                ],
                **(
                    {"context_ranges": [
                        list(item)
                        for item in context_ranges[(book.source_name, book.canonical_he_title)]
                    ]}
                    if (book.source_name, book.canonical_he_title) in context_ranges
                    else {}
                ),
            }
            for book in books
        ],
    }


def _verify_descriptor(root: Path, descriptor: dict, where: str) -> Path:
    if type(descriptor) is not dict or set(descriptor) != {"batch_start", "path", "size", "sha256"}:
        raise RuntimeError(f"{where}: invalid descriptor shape")
    if type(descriptor["batch_start"]) is not int or descriptor["batch_start"] < 0:
        raise RuntimeError(f"{where}: invalid batch_start")
    relative = safe_relative_path(descriptor["path"], f"{where}.path")
    path = (root / relative).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as error:
        raise RuntimeError(f"{where}: path escapes checkpoint") from error
    if (type(descriptor["size"]) is not int or descriptor["size"] <= 0
            or type(descriptor["sha256"]) is not str
            or not HEX64.fullmatch(descriptor["sha256"])):
        raise RuntimeError(f"{where}: invalid content descriptor")
    if (not path.is_file() or path.stat().st_size != descriptor["size"]
            or sha256_file(path) != descriptor["sha256"]):
        raise RuntimeError(f"{where}: checkpoint content digest mismatch")
    return path


def _validate_completed_book(
    root: Path,
    book: BookKey,
    source_hash: str,
    ner_ranges: tuple[tuple[int, int], ...],
    context_ranges: tuple[tuple[int, int], ...] | None = None,
) -> None:
    cid = claim_id(book)
    path = root / "ner-data" / cid / "book_manifest.json"
    value = load_json_strict(path)
    required = {
        "schema_version", "book", "source_book_hash", "line_count",
        "eligible_line_count", "ner_ranges", "batches",
    }
    if type(value) is not dict or set(value) != required:
        raise RuntimeError(f"checkpoint book {book!r} has an invalid manifest")
    if type(value["schema_version"]) is not int or value["schema_version"] != SCHEMA_VERSION:
        raise RuntimeError(f"checkpoint book {book!r} has an unsupported schema")
    if validate_book_key(value["book"], "checkpoint.book") != (
        book.source_name, book.canonical_he_title
    ):
        raise RuntimeError(f"checkpoint book {book!r} identity mismatch")
    if value["source_book_hash"] != source_hash:
        raise RuntimeError(f"checkpoint book {book!r} source hash mismatch")
    if value["ner_ranges"] not in _accepted_layouts(ner_ranges, context_ranges):
        raise RuntimeError(f"checkpoint book {book!r} NER line plan mismatch")
    for field in ("line_count", "eligible_line_count"):
        if type(value[field]) is not int or value[field] < 0:
            raise RuntimeError(f"checkpoint book {book!r} has invalid {field}")
    if type(value["batches"]) is not list:
        raise RuntimeError(f"checkpoint book {book!r} batches must be an array")
    starts = []
    expected_parent = (root / "ner-data" / cid).resolve()
    for index, descriptor in enumerate(value["batches"]):
        batch_path = _verify_descriptor(
            root, descriptor, f"checkpoint.book.batches[{index}]"
        )
        if (
            batch_path.parent != expected_parent
            or not re.fullmatch(r"[0-9]{12}\.json", batch_path.name)
        ):
            raise RuntimeError(
                f"checkpoint book {book!r} has a batch outside its data directory"
            )
        starts.append(descriptor["batch_start"])
    if starts != sorted(set(starts)):
        raise RuntimeError(f"checkpoint book {book!r} batch starts are not sorted/unique")


def _validate_partial_book(
    root: Path,
    book: BookKey,
    source_hash: str,
    ner_ranges: tuple[tuple[int, int], ...],
    context_ranges: tuple[tuple[int, int], ...] | None = None,
) -> dict:
    cid = claim_id(book)
    path = root / "partial" / cid / "partial_manifest.json"
    value = load_json_strict(path)
    required = {
        "schema_version", "book", "source_book_hash", "line_count",
        "ner_ranges", "batches",
    }
    if type(value) is not dict or set(value) not in (required, required | {"journal_version"}):
        raise RuntimeError(f"partial checkpoint book {book!r} has an invalid manifest")
    commits = path.parent / "batch-commits"
    if "journal_version" in value:
        if type(value["journal_version"]) is not int or value["journal_version"] != 1:
            raise RuntimeError("unsupported partial checkpoint journal version")
        if not commits.is_dir():
            raise RuntimeError("partial checkpoint journal directory is missing")
        if type(value["batches"]) is not list:
            raise RuntimeError("partial checkpoint legacy prefix is not an array")
        appended = []
        for entry in sorted(commits.iterdir()):
            if re.fullmatch(r"[0-9]{12}\.json\.tmp-[0-9]+", entry.name):
                continue  # never committed: an interrupted descriptor write
            if not re.fullmatch(r"[0-9]{12}\.json", entry.name):
                raise RuntimeError("unexpected partial checkpoint journal entry")
            descriptor = load_json_strict(entry)
            if not isinstance(descriptor, dict) or type(descriptor.get("batch_start")) is not int or entry.name != f"{descriptor['batch_start']:012d}.json":
                raise RuntimeError("partial checkpoint journal sequence mismatch")
            appended.append(descriptor)
        value = {**value, "batches": value["batches"] + appended}
    elif commits.exists():
        # A directory can precede the atomic version upgrade on a crashed writer.
        if any(commits.iterdir()):
            raise RuntimeError("unversioned partial checkpoint has journal entries")
    if type(value["schema_version"]) is not int or value["schema_version"] != SCHEMA_VERSION:
        raise RuntimeError(f"partial checkpoint book {book!r} has an unsupported schema")
    if validate_book_key(value["book"], "partial_checkpoint.book") != (
        book.source_name, book.canonical_he_title
    ):
        raise RuntimeError(f"partial checkpoint book {book!r} identity mismatch")
    if value["source_book_hash"] != source_hash:
        raise RuntimeError(f"partial checkpoint book {book!r} source hash mismatch")
    if value["ner_ranges"] not in _accepted_layouts(ner_ranges, context_ranges):
        raise RuntimeError(f"partial checkpoint book {book!r} NER line plan mismatch")
    if type(value["line_count"]) is not int or value["line_count"] < 0:
        raise RuntimeError(f"partial checkpoint book {book!r} has invalid line_count")
    if type(value["batches"]) is not list:
        raise RuntimeError(f"partial checkpoint book {book!r} batches must be an array")
    starts = []
    expected_parent = (root / "partial" / cid).resolve()
    for index, descriptor in enumerate(value["batches"]):
        batch_path = _verify_descriptor(
            root, descriptor, f"partial_checkpoint.book.batches[{index}]"
        )
        if (
            batch_path.parent != expected_parent
            or not re.fullmatch(r"[0-9]{12}\.json", batch_path.name)
        ):
            raise RuntimeError(
                f"partial checkpoint book {book!r} has a batch outside its work directory"
            )
        starts.append(descriptor["batch_start"])
    if starts != sorted(set(starts)):
        raise RuntimeError(
            f"partial checkpoint book {book!r} batch starts are not sorted/unique"
        )
    return value


def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _ensure_partial_journal(root, book, source_hash, line_count, layout, descriptors):
    temporary = root / "partial" / claim_id(book)
    manifest = temporary / "partial_manifest.json"
    existing = load_json_strict(manifest) if manifest.exists() else None
    commits = temporary / "batch-commits"
    commits.mkdir(exist_ok=True)
    _fsync_directory(temporary)
    if existing is None or "journal_version" not in existing:
        # Legacy completed batches remain a read-only prefix. Only new descriptors
        # are appended, so no migration rewrites shard content or drops progress.
        write_json_atomic(manifest, {
            "schema_version": SCHEMA_VERSION, "journal_version": 1,
            "book": book.to_dict(), "source_book_hash": source_hash,
            "line_count": line_count, "ner_ranges": [list(item) for item in layout],
            "batches": descriptors,
        })
        _fsync_directory(temporary)
        _fsync_directory(temporary.parent)


def _commit_partial_batch(temporary: Path, descriptor: dict) -> None:
    """Publish one immutable descriptor only after its data shard is durable."""
    _fsync_directory(temporary)
    target = temporary / "batch-commits" / f"{descriptor['batch_start']:012d}.json"
    staging = target.with_name(target.name + f".tmp-{os.getpid()}")
    staging.unlink(missing_ok=True)  # uncommitted leftover from this PID's prior attempt
    try:
        with staging.open("xb") as stream:
            stream.write(canonical_json(descriptor))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(staging, target)  # atomic no-replace commit, even during stale-owner overlap
        except FileExistsError:
            if load_json_strict(target) != descriptor:
                raise RuntimeError("conflicting immutable NER batch commit")
        _fsync_directory(target.parent)
    finally:
        staging.unlink(missing_ok=True)


def _prepare_root(args, books, hashes, ner_ranges, context_ranges=None) -> Path:
    root = Path(args.output)
    context_ranges = context_ranges or {}
    expected = _checkpoint_document(args, books, hashes, ner_ranges, context_ranges)
    checkpoint = root / "checkpoint.json"
    migrate_checkpoint = False
    if checkpoint.exists():
        actual = load_json_strict(checkpoint)
        if actual != expected:
            source_fingerprint = getattr(args, "checkpoint_engine_fingerprint", None)
            source_expected = {**expected, "engine_fingerprint": source_fingerprint}
            if not source_fingerprint or actual != source_expected:
                raise RuntimeError(
                    "existing NER checkpoint belongs to different immutable inputs"
                )
            migrate_checkpoint = True
            _log(
                "driver",
                "resuming operator-attested output-neutral engine migration checkpoint",
            )
        else:
            _log("driver", "resuming exact validated prior-attempt NER checkpoint")
    else:
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True)
        write_json_atomic(checkpoint, expected)
    for name in ("claims", "worker-heartbeats"):
        shutil.rmtree(root / name, ignore_errors=True)
    for name in ("claims", "done", "failed", "partial", "worker-heartbeats", "ner-data"):
        (root / name).mkdir(parents=True, exist_ok=True)
    # A book-level engine/API failure is retryable on a new workflow attempt. Preserve
    # any already-committed batches after revalidation; a malformed partial checkpoint
    # fails closed instead of being silently discarded. A clean completed book is
    # trusted only after every content descriptor is revalidated.
    for book in books:
        cid = claim_id(book)
        failed = root / "failed" / cid
        done = root / "done" / cid
        if failed.exists():
            # missing_ok on both: exists() and unlink() are two syscalls, and the same
            # LBYL shape at link_books.py:1620 cost 36 workers on 2026-09-06.  This
            # reconciliation runs before any worker starts, so nothing races it today —
            # keep it EAFP anyway so a future concurrent caller cannot resurrect it.
            failed.unlink(missing_ok=True)
            done.unlink(missing_ok=True)
            shutil.rmtree(root / "ner-data" / cid, ignore_errors=True)
            partial = root / "partial" / cid
            manifest = partial / "partial_manifest.json"
            if manifest.exists():
                _validate_partial_book(
                    root,
                    book,
                    hashes[(book.source_name, book.canonical_he_title)],
                    ner_ranges[(book.source_name, book.canonical_he_title)],
                    context_ranges.get((book.source_name, book.canonical_he_title)),
                )
            elif partial.exists():
                shutil.rmtree(partial)
        elif done.exists():
            _validate_completed_book(
                root,
                book,
                hashes[(book.source_name, book.canonical_he_title)],
                ner_ranges[(book.source_name, book.canonical_he_title)],
                context_ranges.get((book.source_name, book.canonical_he_title)),
            )
            shutil.rmtree(root / "partial" / cid, ignore_errors=True)
        else:
            if (root / "ner-data" / cid / "book_manifest.json").is_file():
                # The directory rename committed, but the process died before done.
                _validate_completed_book(
                    root, book, hashes[(book.source_name, book.canonical_he_title)],
                    ner_ranges[(book.source_name, book.canonical_he_title)],
                    context_ranges.get((book.source_name, book.canonical_he_title)),
                )
                done.touch()
                shutil.rmtree(root / "partial" / cid, ignore_errors=True)
                continue
            partial = root / "partial" / cid
            manifest = partial / "partial_manifest.json"
            if manifest.exists():
                _validate_partial_book(
                    root,
                    book,
                    hashes[(book.source_name, book.canonical_he_title)],
                    ner_ranges[(book.source_name, book.canonical_he_title)],
                    context_ranges.get((book.source_name, book.canonical_he_title)),
                )
            elif partial.exists():
                # A kill between mkdir and the first atomic manifest write contains
                # no committed progress. Discard only that uncommitted directory.
                shutil.rmtree(partial)
    expected_partial = {claim_id(book) for book in books}
    unexpected_partial = {
        item.name for item in (root / "partial").iterdir()
        if item.name not in expected_partial
    }
    if unexpected_partial:
        raise RuntimeError(
            f"checkpoint contains partial data for unplanned books: "
            f"{sorted(unexpected_partial)!r}"
        )
    resumed = sum((root / "done" / claim_id(book)).exists() for book in books)
    if resumed:
        _log("driver", f"validated {resumed}/{len(books)} completed book checkpoint(s)")
    if migrate_checkpoint:
        # All completed and partial descriptors have now been content-verified against
        # the exact request/snapshot/book hashes. Rebind only the engine fingerprint;
        # the CPU resolver still validates every normalized line and NER result before
        # consuming the handoff.
        write_json_atomic(checkpoint, expected)
    return root


def _try_claim(root: Path, cid: str) -> bool:
    claim = root / "claims" / cid
    done = root / "done" / cid
    if done.exists():
        return False
    try:
        claim.mkdir()
    except FileExistsError:
        heartbeat = claim / "heartbeat"
        try:
            if time.time() - heartbeat.stat().st_mtime < CLAIM_STALE_SEC:
                return False
        except FileNotFoundError:
            # mkdir() and heartbeat.touch() are two syscalls. A second worker can
            # observe the fresh directory in between them; treating that tiny window
            # as stale lets both workers process the same book. The directory mtime is
            # the fail-safe creation heartbeat until the real heartbeat exists.
            try:
                if time.time() - claim.stat().st_mtime < CLAIM_STALE_SEC:
                    return False
            except FileNotFoundError:
                # The owner may have completed and removed the claim while we looked.
                return False
        except OSError:
            return False
        shutil.rmtree(claim, ignore_errors=True)
        try:
            claim.mkdir()
        except FileExistsError:
            return False
    (claim / "heartbeat").touch()
    return True


def _heartbeat(root: Path, cid: str, worker_heartbeat: Path) -> None:
    worker_heartbeat.touch()
    (root / "claims" / cid / "heartbeat").touch()


def _claim_heartbeat_loop(
    root: Path,
    cid: str,
    worker_heartbeat: Path,
    stop: threading.Event,
) -> None:
    """Keep a claimed book leased while one GPU request is blocked.

    A bulk request may legitimately occupy the HTTP timeout for as long as the stale
    claim threshold. The worker's main loop therefore cannot be the lease clock: a
    small daemon heartbeat keeps peers from stealing the stable partial/<claim_id>
    directory while its owner is still blocked in transport/recovery.
    """
    while not stop.wait(CLAIM_HEARTBEAT_SEC):
        try:
            _heartbeat(root, cid, worker_heartbeat)
        except FileNotFoundError:
            # Completion removes the claim before the worker stops this helper.
            return


def _produce_layout(
    args, recognizer, book, source_hash, lines, layout, root, worker_hb, batch_descriptors,
) -> tuple[list[dict], int, bool]:
    """NER one planned layout of a book into its partial directory.

    Returns the batch descriptors, the eligible line count and whether any line
    produced an entity.
    """
    cid = claim_id(book)
    temporary = root / "partial" / cid
    partial_manifest_path = temporary / "partial_manifest.json"
    by_start = {descriptor["batch_start"]: descriptor for descriptor in batch_descriptors}
    eligible_count = 0
    has_entity = False
    expected_starts = set()
    selected_indices = {
        line_index
        for range_start, range_end in layout
        for line_index in range(range_start, range_end)
    }
    current_indices = {line_index for line_index, _, _ in lines}
    if not selected_indices <= current_indices:
        raise RuntimeError(f"NER plan selects absent lines for {book!r}")
    _ensure_partial_journal(root, book, source_hash, len(lines), layout, batch_descriptors)
    for start, batch in transport_batches(lines, selected_indices):
        _heartbeat(root, cid, worker_hb)
        expected_starts.add(start)
        normalized = recognizer._normalize_input([content for _, content, _ in batch])
        existing = by_start.get(start)
        if existing is not None:
            value = load_json_strict(_verify_descriptor(
                root, existing, f"partial_checkpoint.resume[{start}]"
            ))
            validate_batch(
                value,
                expected_book=(book.source_name, book.canonical_he_title),
                expected_start=start,
                normalized_lines=list(
                    zip((line_index for line_index, _, _ in batch), normalized)
                ),
            )
            has_entity = has_entity or any(line["result"]["entities"] for line in value["lines"])
            eligible_count += len(batch)
            continue
        try:
            results = _recognize_batch(args.ner_url, normalized, args.worker_label)
        except Exception as error:
            _log(
                args.worker_label,
                f"bulk failure at {book.canonical_he_title!r}/{start}: {error}; "
                "checking service and retrying the identical batch once",
            )
            _wait_for_ner(args.ner_url, args.worker_label)
            results = _recognize_batch(args.ner_url, normalized, args.worker_label)
        line_records = [
            {
                "line_index": line_index,
                "normalized_sha256": sha256_bytes(text.encode("utf-8")),
                "result": result,
            }
            for (line_index, _, _), text, result in zip(batch, normalized, results)
        ]
        has_entity = has_entity or any(record["result"]["entities"] for record in line_records)
        batch_path = temporary / f"{start:012d}.json"
        size, digest = write_json_atomic(batch_path, {
            "schema_version": SCHEMA_VERSION,
            "book": book.to_dict(),
            "batch_start": start,
            "lines": line_records,
        })
        relative = f"partial/{cid}/{batch_path.name}"
        descriptor = {
            "batch_start": start, "path": relative, "size": size, "sha256": digest,
        }
        _commit_partial_batch(temporary, descriptor)
        batch_descriptors.append(descriptor)
        by_start[start] = descriptor
        eligible_count += len(batch)
    if set(by_start) != expected_starts:
        raise RuntimeError(
            f"partial checkpoint batch ledger differs from the current book for {book!r}"
        )
    return sorted(batch_descriptors, key=lambda item: item["batch_start"]), eligible_count, has_entity


def _produce_book(
    args,
    recognizer,
    con,
    book: BookKey,
    source_hash: str,
    ner_ranges: tuple[tuple[int, int], ...],
    root: Path,
    worker_hb: Path,
    context_ranges: tuple[tuple[int, int], ...] | None = None,
) -> None:
    cid = claim_id(book)
    lines = book_lines(con, book)
    book_root = root / "ner-data" / cid
    temporary = root / "partial" / cid
    partial_manifest_path = temporary / "partial_manifest.json"
    layout = ner_ranges
    if partial_manifest_path.exists():
        partial_manifest = _validate_partial_book(
            root, book, source_hash, ner_ranges, context_ranges
        )
        if partial_manifest["line_count"] != len(lines):
            raise RuntimeError(f"partial checkpoint line count changed for {book!r}")
        layout = tuple((start, end) for start, end in partial_manifest["ner_ranges"])
        batch_descriptors = list(partial_manifest["batches"])
    else:
        shutil.rmtree(temporary, ignore_errors=True)
        temporary.mkdir(parents=True)
        batch_descriptors = []
    batch_descriptors, eligible_count, has_entity = _produce_layout(
        args, recognizer, book, source_hash, lines, layout, root, worker_hb, batch_descriptors,
    )
    if context_ranges is not None and layout == ner_ranges and has_entity:
        # A probed line may move the ibid history: the resolver needs the whole book.
        _log(args.worker_label, f"context probe hit an entity in {book.canonical_he_title!r}; "
             "covering the whole book")
        shutil.rmtree(temporary)
        temporary.mkdir(parents=True)
        layout = context_ranges
        batch_descriptors, eligible_count, _ = _produce_layout(
            args, recognizer, book, source_hash, lines, layout, root, worker_hb, [],
        )
    final_descriptors = [
        {
            **descriptor,
            "path": f"ner-data/{cid}/{Path(descriptor['path']).name}",
        }
        for descriptor in batch_descriptors
    ]
    write_json_atomic(temporary / "book_manifest.json", {
        "schema_version": SCHEMA_VERSION,
        "book": book.to_dict(),
        "source_book_hash": source_hash,
        "line_count": len(lines),
        "eligible_line_count": eligible_count,
        "ner_ranges": [list(item) for item in layout],
        "batches": final_descriptors,
    })
    _fsync_directory(temporary)
    # EAFP, and safe to ignore errors: the very next statement is the atomic rename
    # that PUBLISHES the book, and it fails loudly if anything is still in the way.
    # The producer's claim protocol (_try_claim) is heartbeat-based rather than
    # kernel-locked, so a stale takeover can briefly overlap the old owner here.
    shutil.rmtree(book_root, ignore_errors=True)
    os.replace(temporary, book_root)
    _fsync_directory(book_root.parent)
    _fsync_directory(root / "partial")
    (root / "done" / cid).touch()
    # Keep recovery metadata until the directory itself is committed. A crash before
    # this cleanup is harmless; final handoff readers use only book_manifest.json.
    (book_root / "partial_manifest.json").unlink(missing_ok=True)
    shutil.rmtree(book_root / "batch-commits", ignore_errors=True)
    shutil.rmtree(root / "claims" / cid, ignore_errors=True)
    _log(args.worker_label, f"done {book.source_name}/{book.canonical_he_title!r} lines={len(lines)}")


def _largest_books_first(
    con: sqlite3.Connection,
    books: list[BookKey],
    ner_ranges: dict[tuple[str, str], tuple[tuple[int, int], ...]] | None = None,
) -> list[BookKey]:
    """Start the longest immutable books first so the bounded GPU window is useful.

    The snapshot index serves each COUNT without materialising book text. Every worker
    computes the same deterministic order, while the claim directory still assigns a
    book to exactly one worker. This prevents one unusually large book from starting
    only after all short books and becoming the sole non-resumable tail at the deadline.
    """
    sized = []
    for book in books:
        if ner_ranges is None:
            row = con.execute(
                "SELECT COUNT(*) FROM lines_snapshot "
                "WHERE source_name=? AND canonical_he_title=?",
                (book.source_name, book.canonical_he_title),
            ).fetchone()
            if row is None or type(row[0]) is not int or row[0] < 0:
                raise RuntimeError(f"could not measure planned book {book!r}")
            size = row[0]
        else:
            size = sum(
                end - start
                for start, end in ner_ranges[
                    (book.source_name, book.canonical_he_title)
                ]
            )
        sized.append((size, book.source_name, book.canonical_he_title, book))
    sized.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [item[3] for item in sized]


def worker(args) -> int:
    validated, books, hashes, ner_ranges = _load_plan(args)
    context_ranges = _plan_context_ranges(validated)
    root = Path(args.output)
    for name in ("claims", "done", "failed", "partial", "worker-heartbeats", "ner-data"):
        (root / name).mkdir(parents=True, exist_ok=True)
    worker_hb = root / "worker-heartbeats" / args.worker_label
    worker_hb.touch()
    # Kaggle is intentionally Mongo-free. Importing LinkerEntityRecognizer would load
    # `sefaria.model` and synchronously probe Mongo even though this phase needs only
    # the training-time normalizer. Keep the exact pinned upstream step sequence here;
    # the resolver later imports the full recognizer to parse RawRefs and resolve them.
    recognizer = build_producer_normalizer()
    con = sqlite3.connect(f"file:{os.path.abspath(args.snapshot)}?mode=ro", uri=True)
    validate_snapshot_contract(con)
    try:
        work_order = _largest_books_first(con, books, ner_ranges)
        while True:
            remaining = [
                book for book in work_order
                if not (root / "done" / claim_id(book)).exists()
            ]
            if not remaining:
                return 0
            made_progress = False
            for book in remaining:
                cid = claim_id(book)
                if not _try_claim(root, cid):
                    continue
                made_progress = True
                heartbeat_stop = threading.Event()
                heartbeat_thread = threading.Thread(
                    target=_claim_heartbeat_loop,
                    args=(root, cid, worker_hb, heartbeat_stop),
                    name=f"claim-heartbeat-{cid[:12]}",
                    daemon=True,
                )
                heartbeat_thread.start()
                try:
                    _produce_book(
                        args,
                        recognizer,
                        con,
                        book,
                        hashes[(book.source_name, book.canonical_he_title)],
                        ner_ranges[(book.source_name, book.canonical_he_title)],
                        root,
                        worker_hb,
                        context_ranges.get((book.source_name, book.canonical_he_title)),
                    )
                except Exception as error:
                    write_json_atomic(root / "failed" / cid, {
                        "book": book.to_dict(), "error_type": type(error).__name__, "error": str(error),
                    })
                    (root / "done" / cid).touch()
                    shutil.rmtree(root / "claims" / cid, ignore_errors=True)
                    _log(args.worker_label, f"ERROR {book.canonical_he_title!r}: {type(error).__name__}: {error}")
                finally:
                    heartbeat_stop.set()
                    heartbeat_thread.join()
            if not made_progress:
                worker_hb.touch()
                time.sleep(15)
    finally:
        con.close()
        worker_hb.unlink(missing_ok=True)
        if _RAW_CACHE is not None:
            _log(args.worker_label, "raw NER cache: " + json.dumps(_RAW_CACHE.stats, sort_keys=True))
            write_json_atomic(root / "cache-metrics" / f"{args.worker_label}.json", {
                "schema_version": 1, "worker": args.worker_label,
                "stage_fingerprint": os.environ.get("LINKER_NER_STAGE_FINGERPRINT", ""),
                **_RAW_CACHE.stats,
            })
        if _HTTP_SESSION is not None:
            _HTTP_SESSION.close()


def finalize(args) -> int:
    _, books, _, _ = _load_plan(args)
    root = Path(args.output)
    failures = list((root / "failed").glob("*")) if (root / "failed").is_dir() else []
    missing = [book for book in books if not (root / "done" / claim_id(book)).exists()]
    if failures or missing:
        raise RuntimeError(f"NER handoff incomplete: failures={len(failures)} missing={len(missing)}")
    descriptors = []
    for book in books:
        path = root / "ner-data" / claim_id(book) / "book_manifest.json"
        if not path.is_file():
            raise RuntimeError(f"NER handoff missing book manifest for {book!r}")
        descriptors.append({
            "book": book.to_dict(),
            "manifest_path": str(path.relative_to(root)),
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
        })
    write_json_atomic(root / "ner_manifest.json", {
        "schema_version": SCHEMA_VERSION,
        "relink_request_id": args.relink_request_id,
        "snapshot_sha256": sha256_file(args.snapshot),
        "engine_fingerprint": args.engine_fingerprint,
        "batch_lines": BATCH_LINES,
        "batch_chars": BATCH_CHARS,
        "books": descriptors,
    })
    _log("driver", f"finalized NER handoff for {len(books)} book(s)")
    return len(books)


def driver(args, progress_seconds: float = 60.0) -> int:
    validated, books, hashes, ner_ranges = _load_plan(args)
    root = _prepare_root(args, books, hashes, ner_ranges, _plan_context_ranges(validated))
    cache = _raw_cache()
    if cache is not None:
        cache.prune()
    processes = []
    deadline = (
        time.monotonic() + args.deadline_seconds
        if args.deadline_seconds is not None else None
    )
    # The producer's only output is one `done` line per book, and a big book can take
    # minutes: without this the stage looks dead for long stretches.  Counts come from
    # the done ledger and the plan, never from a worker's log.
    planned_lines = {
        claim_id(book): sum(
            end - start
            for start, end in ner_ranges[(book.source_name, book.canonical_he_title)]
        )
        for book in books
    }
    # _prepare_root keeps the done markers of a resumed exact-attempt checkpoint, so a
    # retry starts with books already complete.  They belong in N/M but not in the rate
    # the ETA is built from (see format_progress).
    adopted_at_start = sum((root / "done" / cid).exists() for cid in planned_lines)

    def report_progress(now, started_at):
        done = [cid for cid in planned_lines if (root / "done" / cid).exists()]
        _log("driver", format_progress(
            books_done=len(done),
            books_total=len(books),
            books_adopted=adopted_at_start,
            lines_done=sum(planned_lines[cid] for cid in done),
            lines_total=sum(planned_lines.values()),
            elapsed=now - started_at,
            workers_alive=sum(1 for process in processes if process.poll() is None),
            workers_replaced=0,  # this driver never replaces a producer worker
        ))

    try:
        for number in range(1, args.workers + 1):
            command = [sys.executable, os.path.abspath(__file__)] + [
                "--snapshot", os.path.abspath(args.snapshot),
                "--plan", os.path.abspath(args.plan),
                "--output", os.path.abspath(args.output),
                "--relink-request-id", args.relink_request_id,
                "--engine-fingerprint", args.engine_fingerprint,
                "--ner-url", args.ner_url,
                "--worker-label", f"w{number:02d}",
            ]
            processes.append(subprocess.Popen(command, start_new_session=True))
        stage_started_at = time.monotonic()
        next_progress = stage_started_at + progress_seconds
        while any(process.poll() is None for process in processes):
            if deadline is not None and time.monotonic() >= deadline:
                completed = sum(
                    (root / "done" / claim_id(book)).exists() for book in books
                )
                raise TimeoutError(
                    f"NER producer deadline reached with {completed}/{len(books)} "
                    "book checkpoints complete; preserving them for an exact-attempt retry"
                )
            if time.monotonic() >= next_progress:
                next_progress = time.monotonic() + progress_seconds
                report_progress(time.monotonic(), stage_started_at)
            time.sleep(1)
        report_progress(time.monotonic(), stage_started_at)
        codes = [process.returncode for process in processes]
    finally:
        live = [process for process in processes if process.poll() is None]
        for process in live:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.time() + 15
        for process in live:
            while process.poll() is None and time.time() < deadline:
                time.sleep(0.25)
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()
        if cache is not None:
            cache.prune()
    if all(code != 0 for code in codes):
        raise RuntimeError(f"all NER workers failed: {codes}")
    return finalize(args)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--relink-request-id", required=True)
    parser.add_argument("--engine-fingerprint", required=True)
    parser.add_argument("--ner-url", default="http://127.0.0.1:5051")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument(
        "--deadline-seconds", type=int,
        help="stop before the runner ceiling so a partial checkpoint can be uploaded",
    )
    parser.add_argument(
        "--checkpoint-engine-fingerprint",
        help=(
            "operator-attested old engine fingerprint accepted only for an otherwise "
            "exact checkpoint; the checkpoint is rebound to the current fingerprint"
        ),
    )
    parser.add_argument("--worker-label")
    args = parser.parse_args()
    if args.workers < 1 or args.workers > 8:
        parser.error("--workers must be between 1 and 8")
    if args.deadline_seconds is not None and args.deadline_seconds < 60:
        parser.error("--deadline-seconds must be at least 60")
    if args.worker_label:
        raise SystemExit(worker(args))
    def terminate(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    driver(args)


if __name__ == "__main__":
    main()
