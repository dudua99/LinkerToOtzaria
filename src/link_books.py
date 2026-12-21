"""Linker engine (stage 2): lines_snapshot.db -> ref-based artifacts.

Deterministic function: for each source book in the snapshot, run the Sefaria linker
over its cleaned lines and emit one artifact file of unambiguous citation links.

Key contracts:
- Runs on the *snapshot* (post-cleaning line.content) — never raw merged.json/.txt —
  so `start`/`end` index the exact bytes the DB stores. See LINKER_IMPLEMENTATION_STAGES.md.
- Ambiguity policy: DROP by default (a clickable link cannot be ambiguous). `--bavli-convention`
  optionally keeps the one case the corpus shows is decidable (Bavli/Yerushalmi, Mishnah/Gemara).
- Output format is owned by linker_artifact.py — this module never re-implements it.

Run (from the Sefaria-Project dir, its venv, with the NER server up):
  cd <Sefaria-Project> && PYTHONPATH=. .venv/bin/python <repo>/src/link_books.py \
      --snapshot /path/to/lines_snapshot.db --repo <repo> --run-dir /path/to/workdir [--label w1]
"""
from __future__ import annotations

import argparse
import bisect
import collections
import dataclasses
import functools
import hashlib
import itertools
import math
import os
import re
import resource
import sqlite3
import sys
import threading
import time
import uuid
import warnings
from contextlib import contextmanager
from html.parser import HTMLParser

# django/requests are imported lazily (main/ner_alive): the incremental driver imports
# this module for claim_id alone and must not drag the whole Sefaria stack with it.

# linker_artifact lives next to this file — import it as the single format authority.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from linker_artifact import (  # noqa: E402
    BookKey, LinkRecord, book_key_to_relpath, content_hash, local_heading_ref, remove_artifact, write_artifact,
)
from line_baseline import (  # noqa: E402
    indices_from_ranges, placed_by_daf_headings, recurring_heading_labels, requires_book_context,
)

# Lines per bulk NER call. This is transport granularity: the explicit ibid context
# below keeps citation history continuous across these boundaries. Tunable per host:
# GPU serving OOMs on 100-line batches of monster books (16GB VRAM), so Kaggle runs
# use a smaller batch via env.
BATCH_LINES = int(os.environ.get("LINKER_BATCH_LINES", "100"))
# A line-count ceiling alone lets one pathological HTML/data row dominate a batch.
# Keep ordinary batches large, but split before the aggregate source text becomes
# unreasonably expensive for normalization, JSON transport, or resolution.  A single
# over-budget line is still emitted alone so no source row can be silently skipped.
BATCH_CHARS = int(os.environ.get("LINKER_BATCH_CHARS", "120000"))
# Give up on a dead NER after this long (crash-looped GPU service, not a blip).
NER_MAX_WAIT_SEC = int(os.environ.get("LINKER_NER_MAX_WAIT_SEC", "1800"))
# Self-recycle above this many bytes. Overridable per machine: recycling costs a full
# library reload (~8s on M-series, ~22s on Neoverse-N1), so give workers headroom when
# RAM allows (e.g. 3e9 on a 22GB box with 2 workers) and keep the tight default for CI.
RSS_CAP = float(os.environ.get("LINKER_RSS_CAP_BYTES", 1.8e9))
GC_EVERY_BATCHES = max(1, int(os.environ.get("LINKER_GC_EVERY_BATCHES", "20")))
HEARTBEAT_SECONDS = max(5, int(os.environ.get("LINKER_HEARTBEAT_SECONDS", "30")))
CLAIM_STALE_SEC = 900    # compatibility argument; the kernel lock is liveness authority
RESCAN_WAIT_SEC = max(1, int(os.environ.get("LINKER_RESCAN_SECONDS", "60")))
# Heavy books.  A handful of texts grow a resolver by many GB inside one book (one
# reached 12.5 GB on 2026-09-03 and took the whole VM down).  Instead of dropping such
# a book, a worker that grows by more than this many bytes over the book (judged on the
# same figure as the recycle cap) DEFERS it: its finished shards stay, a marker sends
# it to the heavy phase, and the worker recycles.  0 disables deferral.
HEAVY_BOOK_GROWTH_BYTES = float(os.environ.get("LINKER_HEAVY_BOOK_GROWTH_BYTES", 2.5e9))
# The heavy phase starts only once every other book is done; then at most this many
# deferred books resolve concurrently (kernel-locked slots).  Budget: slots x
# (HEAVY_RSS_CAP + one batch of growth, judged only between batches) + the pool
# master + idle children + mongod's cache must stay below the VM.  That VM is the
# WSL2 VM of the RUNNER's own Windows account, sized by that account's .wslconfig -
# outside this repo and not readable from any other account - so the only honest
# figure for a given run is its OWN perf/host.jsonl: relink 34016397157 measured
# MemTotal 41,072,256 KiB = 42.1 GB with 12 GiB of swap.  This comment used to assert
# a flat "32 GB VM", which it was not.  The interactive WSL VM on the same machine
# belongs to a DIFFERENT Windows account (26 GB with 32 GiB of swap) and is NOT this
# one: the swap figures alone tell the two apart.  Never size the linker from it.
HEAVY_BOOK_SLOTS = max(1, int(os.environ.get("LINKER_HEAVY_BOOK_SLOTS", "2")))
# Recycle cap while resolving a deferred book under a slot: the ordinary cap would
# recycle such a worker after nearly every batch.  Judged on the same figure as RSS_CAP.
HEAVY_RSS_CAP = float(os.environ.get("LINKER_HEAVY_RSS_CAP_BYTES", 5e9))
# A worker idling in the heavy phase (no free slot) still holds the private memory it
# accumulated; above this many bytes it recycles so the heavy books get that RAM.
HEAVY_IDLE_RECYCLE_BYTES = float(os.environ.get("LINKER_HEAVY_IDLE_RECYCLE_BYTES", 3e8))
# A deferred (heavy) book is taken ONLY by a worker whose current life is fresh.  In
# relink 34016397157 the same book that a fresh worker linked in 2.3 s killed the run
# on a worker that had already processed 75 books this life: one line asked for
# 11.9 GB on top of that accumulated Ref cache and hit the 26 GB address-space ceiling
# (`w06 ERROR ... line 43 failed to link: MemoryError`).  Heavy books are the ones
# that need the whole budget, so they get a worker that owns none of it yet.  A worker
# that is not fresh recycles BEFORE claiming the book (nothing is held yet, so nothing
# leaks); the same book is then picked up by the fresh image.  0/false disables.
HEAVY_FRESH_WORKER = os.environ.get("LINKER_HEAVY_FRESH_WORKER", "1").strip().lower() \
    not in ("0", "false", "no", "off", "")
# "Fresh" is `no book completed in this life` OR `private growth below this` - a
# disjunction on purpose: a fresh image has processed 0, so it can never be sent
# round again by this rule, whatever the memory reading says (no recycle loop).
# Same figure as the idle-recycle threshold: below it a life is not worth shedding.
HEAVY_FRESH_GROWTH_BYTES = float(os.environ.get("LINKER_HEAVY_FRESH_GROWTH_BYTES", 3e8))
# Last-resort address-space ceilings (RLIMIT_AS soft limit, bytes; 0 = unlimited).  A
# single line that balloons past the deferral check gets a MemoryError inside THIS
# worker - which defers the book in the normal phase, and in the heavy phase requeues
# it once onto a fresh worker before failing the run - instead of the kernel OOM
# killer taking down the runner.  RLIMIT_AS bounds VIRTUAL size per process and is a
# ceiling, never a reservation: two heavy slots may map more than the VM holds, which
# is precisely why the ceiling exists (a MemoryError inside one worker instead of an
# OOM kill of the runner) and why the fresh-worker rule above removes the accumulated
# growth that let one ordinary book reach it.
WORKER_ADDRESS_SPACE_BYTES = int(float(os.environ.get("LINKER_WORKER_ADDRESS_SPACE_BYTES", "0")))
HEAVY_WORKER_ADDRESS_SPACE_BYTES = int(float(os.environ.get("LINKER_HEAVY_WORKER_ADDRESS_SPACE_BYTES", "0")))
# Pool memory governor: the ceilings above are per process, so together they can
# exhaust the host (36112302819 took the whole machine down). Below the soft floor
# (MemAvailable) the largest worker is asked to drop its book; below the hard floor,
# or after the grace, it is killed. 0 = a fraction of MemTotal.
POOL_MEMORY_GOVERNOR = os.environ.get("LINKER_POOL_MEMORY_GOVERNOR", "1").strip().lower() \
    not in ("0", "false", "no", "off", "")
POOL_MEMORY_SOFT_FLOOR_BYTES = float(os.environ.get("LINKER_POOL_MEMORY_SOFT_FLOOR_BYTES", "0"))
POOL_MEMORY_HARD_FLOOR_BYTES = float(os.environ.get("LINKER_POOL_MEMORY_HARD_FLOOR_BYTES", "0"))
POOL_MEMORY_SOFT_FLOOR_FRACTION = 0.18
POOL_MEMORY_HARD_FLOOR_FRACTION = 0.10
POOL_MEMORY_MIN_VICTIM_BYTES = float(os.environ.get("LINKER_POOL_MEMORY_MIN_VICTIM_BYTES", 2e9))
POOL_MEMORY_GRACE_SECONDS = float(os.environ.get("LINKER_POOL_MEMORY_GRACE_SECONDS", "20"))
POOL_MEMORY_KILL_INTERVAL_SECONDS = 2.0
# Heavy-phase memory retries continue while the book commits new batches (36072909683:
# 1108 -> 1971 -> 6193); a second standstill in a row fails it. Hard cap below.
MEMORY_RETRY_LIMIT = max(1, int(os.environ.get("LINKER_MEMORY_RETRY_LIMIT", "40")))
NER_URL = "http://127.0.0.1:5051/recognize-entities"
# Exit status a forked pool child uses to ask the warm master for a fresh image (see
# run_pool): the equivalent of the standalone worker's self-exec, without reloading
# the library.  Distinct from every status the engine or the kernel otherwise produces.
RECYCLE_EXIT_CODE = 75
# True inside a run_pool child: switches the recycle cap to private memory and the
# recycle action from execv to a pool exit.
_POOL_CHILD = False
HEARTBEAT_NAMESPACE_ENV = "LINKER_HEARTBEAT_NAMESPACE"
_HEARTBEAT_NAMESPACE_RE = re.compile(r"[0-9a-f]{32}")

_HEADING_RE = re.compile(r"^[\s\ufeff]*<h[1-6](?:\s|>)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]*>")
_HEBREW_RE = re.compile(r"[\u0590-\u05ff]")


def is_heading_line(content: str) -> bool:
    """Structural headings are navigation labels, never clickable prose."""
    return bool(_HEADING_RE.match(content or ""))


def is_ner_eligible_line(content: str) -> bool:
    """Return whether a stored row contains visible Hebrew prose for the NER.

    Besides headings, this excludes image-only/data rows whose hidden payload can
    be megabytes long. The pinned linker is Hebrew-only, so sending such rows adds
    no links and can make a batch needlessly slow or run out of memory.
    """
    if not content or len(content.strip()) <= 1 or is_heading_line(content):
        return False
    visible = _HTML_TAG_RE.sub(" ", content)
    return len(_HEBREW_RE.findall(visible)) >= 2


def heading_line_indices(lines) -> list[int]:
    """The sorted indices of a book's <hN> rows, which transport_batches never sends."""
    return sorted(line_index for line_index, content, _ in lines
                  if is_heading_line(content) or _BP_HEADING_LINE_RE.match(content or ""))


def transport_batches(lines, selected_indices=None):
    """Yield deterministic, content-bounded NER/resolver batches.

    ``batch_start`` is the first row's ordinal position in the immutable per-book
    snapshot, not its user-visible line index.  Producer and resolver share this
    helper, making the raw-NER handoff fail closed if either boundary changes.
    """
    selected = None if selected_indices is None else set(selected_indices)
    batch = []
    batch_chars = 0
    batch_start = None
    for position, row in enumerate(lines):
        line_index, content, _context_ref = row
        if selected is not None and line_index not in selected:
            continue
        if not is_ner_eligible_line(content):
            continue
        size = len(content)
        if batch and (len(batch) >= BATCH_LINES or batch_chars + size > BATCH_CHARS):
            yield batch_start, batch
            batch = []
            batch_chars = 0
            batch_start = None
        if batch_start is None:
            batch_start = position
        batch.append(row)
        batch_chars += size
    if batch:
        yield batch_start, batch


def transport_seams(lines) -> list[int]:
    """The line opening each transport batch after the first, over the whole book."""
    return [batch[0][0] for _, batch in transport_batches(lines)][1:]


@contextmanager
def periodic_heartbeat(callback, interval=HEARTBEAT_SECONDS):
    """Refresh a live worker/book claim while one resolver batch is blocked."""
    stop = threading.Event()
    errors = []

    def run():
        while not stop.wait(interval):
            try:
                callback()
            except BaseException as error:  # surfaced on the owning worker thread
                errors.append(error)
                return

    callback()
    thread = threading.Thread(target=run, name="linker-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
    if errors:
        raise RuntimeError("periodic linker heartbeat failed") from errors[0]


# Sefaria's linker package logs at INFO through the root handler Django installs, and
# nothing in this repo ever set a level on it: one line per DH cache miss plus two per
# bulk_link call made 441k lines / 121 MB of the 123 MB relink log of 2026-09-06 —
# 98% of it — burying every real message and every worker's progress.  None of it is
# progress (perf-<label>.jsonl already records per-batch timings, and the incremental
# driver prints a `progress:` line per minute), so the whole package drops to WARNING.
# The two emitters are named explicitly as well: a level configured on a CHILD logger
# by Django's LOGGING dict would out-vote the package level and bring the flood back.
QUIET_SEFARIA_LOGGERS = (
    "sefaria.model.linker",
    "sefaria.model.linker.linker",
    "sefaria.model.linker.referenceable_book_node",
)


def quiet_sefaria_linker_logs() -> dict:
    """Drop Sefaria's linker INFO firehose to WARNING.  WARNING+ is untouched.

    Call AFTER django.setup(): that is what applies Django's LOGGING dict, which would
    otherwise reset the levels set here.  Pool children inherit the levels across
    fork (logging state is ordinary process memory), so the master setting them once
    before forking covers every resolver.

    Idempotent, and called a second time immediately before the workers start: the
    whole Sefaria/linker/NER import chain runs in between, and anything in it that
    re-applied a logging dictConfig would silently restore the 121 MB firehose.
    Returns the resulting EFFECTIVE level per logger so the caller can state, in one
    line, that the silencing actually took.
    """
    import logging
    levels = {}
    for name in QUIET_SEFARIA_LOGGERS:
        logger = logging.getLogger(name)
        logger.setLevel(logging.WARNING)
        levels[name] = logging.getLevelName(logger.getEffectiveLevel())
    return levels


def validate_snapshot_contract(con) -> None:
    """Require the context-aware snapshot produced by the current DB build."""
    try:
        meta = dict(con.execute("SELECT key, value FROM lines_snapshot_meta"))
        columns = {
            row[1] for row in con.execute("PRAGMA table_info(lines_snapshot)")
        }
    except sqlite3.DatabaseError as error:
        raise RuntimeError(f"invalid lines snapshot: {error}") from error
    if meta.get("schema_version") != "2" or meta.get("context_policy") != "explicit-relative-v1":
        raise RuntimeError(
            "snapshot must be schema 2 with context_policy=explicit-relative-v1; "
            "rebuild Phase-1 with the current SeforimLibrary generator"
        )
    required = {"source_name", "canonical_he_title", "line_index", "content", "context_ref"}
    if columns != required:
        raise RuntimeError(f"unexpected lines_snapshot columns: {sorted(columns)!r}")


def rss_bytes() -> int:
    """Return the process's *current* resident set, not its historical maximum.

    Linux preserves ``ru_maxrss`` across ``execve``.  This worker deliberately
    self-recycles with ``os.execv``; using the high-water mark therefore made every
    fresh image inherit the old over-cap value and immediately exec again forever.
    ``/proc/self/statm`` is the kernel's current-RSS source on Linux.  ``ps`` is a
    portable current-RSS fallback; ``getrusage`` remains only the last resort.
    """
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/statm", encoding="ascii") as fh:
                fields = fh.read().split()
            resident_pages = int(fields[1])
            if resident_pages < 0:
                raise ValueError("negative resident page count")
            return resident_pages * int(os.sysconf("SC_PAGE_SIZE"))
        except (OSError, ValueError, IndexError):
            pass
    try:
        import subprocess
        rss_kib = int(subprocess.check_output(
            ["ps", "-o", "rss=", "-p", str(os.getpid())], text=True,
        ).strip())
        if rss_kib < 0:
            raise ValueError("negative RSS")
        return rss_kib * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        # Last-resort estimate.  ru_maxrss is bytes on macOS and KiB elsewhere.
        multiplier = 1 if sys.platform == "darwin" else 1024
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * multiplier


def private_bytes() -> int:
    """Private (non-shared) resident bytes of this process, from ``/proc/self/smaps_rollup``.

    A forked pool child shares the master's loaded library copy-on-write, so its plain
    RSS starts at the master's size and says nothing about the child's own growth.  In
    pool mode the recycle cap therefore judges ``Private_Clean + Private_Dirty``: the
    pages this child actually owns (its Ref cache, batch documents, dirtied shared pages).
    """
    total = 0
    with open("/proc/self/smaps_rollup", encoding="ascii") as fh:
        for line in fh:
            if line.startswith(("Private_Clean:", "Private_Dirty:")):
                total += int(line.split()[1]) * 1024
    return total


def worker_memory_bytes() -> int:
    """The figure the recycle cap is judged against for this worker image."""
    if _POOL_CHILD:
        return private_bytes()
    return rss_bytes()


def heartbeat_directory(run_dir: str) -> str:
    """The current driver's private heartbeat directory, or the legacy default.

    The incremental driver creates a 128-bit namespace per invocation.  Pool children
    inherit it from their master, so an old durable-run heartbeat can never inflate the
    next run's ``workers_alive`` progress number.  Standalone use keeps the historical
    flat directory for compatibility.
    """
    namespace = os.environ.get(HEARTBEAT_NAMESPACE_ENV)
    if namespace is None:
        return os.path.join(run_dir, "worker-heartbeats")
    if not _HEARTBEAT_NAMESPACE_RE.fullmatch(namespace):
        raise RuntimeError(f"invalid {HEARTBEAT_NAMESPACE_ENV} value")
    return os.path.join(run_dir, "worker-heartbeats", namespace)


def prepare_pool_child(snapshot: str, run_dir: str, label: str):
    """Per-child state after fork: Django handles closed, own SQLite handle, own
    heartbeat path, and proof that the private-memory cap can be judged here.

    Returns ``(connection, heartbeat_path)``.  Kept outside main() so the one piece of
    the pool that touches inherited resources is unit-testable without Sefaria.
    """
    try:
        from django.db import connections as _django_connections
        _django_connections.close_all()
    except Exception:
        pass
    # The recycle cap judges PRIVATE memory in a pool child (see private_bytes); fail
    # loudly here rather than letting every child trip the zero-progress guard if the
    # kernel lacks smaps_rollup.
    try:
        private_bytes()
    except OSError as error:
        raise RuntimeError(
            "--pool-workers requires /proc/self/smaps_rollup for the private "
            f"memory cap: {error}"
        ) from error
    connection = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)
    return connection, os.path.join(heartbeat_directory(run_dir), label)


def _recycle_process() -> None:
    """Replace this worker image.

    Standalone workers exec themselves afresh (a full library reload).  A pool child
    instead exits with RECYCLE_EXIT_CODE so the master forks a fresh child from its
    already-loaded image; the caller has already released every claim it held.
    """
    if _POOL_CHILD:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(RECYCLE_EXIT_CODE)
    os.execv(sys.executable, [sys.executable] + sys.argv)


# ── pool memory governor ──────────────────────────────────────────────────────────
class HostMemoryPressure(BaseException):
    """The governor asked this worker to drop its book.

    BaseException so Sefaria's ``except Exception`` cannot swallow it; the book loop
    handles it exactly like a MemoryError.
    """


MEMORY_CURRENT_DIR = "current"
GOVERNOR_KILL_ERROR = "killed by the pool memory governor"
SINGLE_HEAVY_MARKER = "heavy-one-at-a-time"
_MEMORY_WINDOW = False
_MEMORY_RECYCLE_REQUESTED = False
# Set by ANY MemoryError or abort in this image, even one Sefaria swallows (a bare
# ``except:`` there drops a citation silently): such an image commits nothing more.
_IMAGE_TAINTED = False
_TAINT_TOOL_ID = 3


def _taint_on_raise(_code, _offset, exception):
    global _IMAGE_TAINTED
    if isinstance(exception, (MemoryError, HostMemoryPressure)):
        _IMAGE_TAINTED = True


def install_memory_taint_monitor() -> bool:
    """Watch every raise in this process (sys.monitoring, Python 3.12+)."""
    monitoring = getattr(sys, "monitoring", None)
    if monitoring is None:
        return False
    try:
        monitoring.use_tool_id(_TAINT_TOOL_ID, "linker-memory-taint")
    except ValueError:
        return monitoring.get_tool(_TAINT_TOOL_ID) == "linker-memory-taint"
    monitoring.register_callback(_TAINT_TOOL_ID, monitoring.events.RAISE, _taint_on_raise)
    monitoring.set_events(_TAINT_TOOL_ID, monitoring.events.RAISE)
    return True


class TaintedImage(HostMemoryPressure):
    """The commit gate's refusal (a swallowed MemoryError or abort in this image)."""


def refuse_to_commit_after_memory_trouble() -> None:
    """The commit gate: nothing computed after a MemoryError or abort is written."""
    if _IMAGE_TAINTED:
        raise TaintedImage(
            "this worker image hit a MemoryError or a governor abort; it commits nothing more"
        )


def single_heavy_marker_path(run_dir: str) -> str:
    return os.path.join(run_dir, MEMORY_DIR, SINGLE_HEAVY_MARKER)


def single_heavy_mode(run_dir: str) -> bool:
    """Heavy books run one at a time until the book the governor stopped is done
    (else two giants would stop each other in turn)."""
    try:
        with open(single_heavy_marker_path(run_dir), encoding="ascii") as fh:
            cid = fh.read().strip()
    except OSError:
        return False
    return bool(cid) and not os.path.exists(os.path.join(run_dir, "done", cid))


def enter_single_heavy_mode(run_dir: str, cid: str, log) -> None:
    if single_heavy_mode(run_dir):
        return
    path = single_heavy_marker_path(run_dir)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = f"{path}.tmp-{os.getpid()}"
        with open(temporary, "w", encoding="ascii") as fh:
            fh.write(cid)
        os.replace(temporary, path)
    except OSError:
        return
    log("heavy phase: the memory governor had to stop a book; heavy books run one at a "
        "time until it is done")


def _on_memory_pressure(_signum, _frame):
    """SIGUSR1: abort the book in progress, or recycle at the next safe point."""
    global _MEMORY_RECYCLE_REQUESTED, _IMAGE_TAINTED
    _MEMORY_RECYCLE_REQUESTED = True
    if _MEMORY_WINDOW:
        _IMAGE_TAINTED = True
        raise HostMemoryPressure(
            "host MemAvailable fell below the pool memory floor; the pool memory "
            "governor stopped this book"
        )


def install_memory_pressure_handler() -> None:
    """Pool children only: the master is the one process that never resolves."""
    import signal
    signal.signal(signal.SIGUSR1, _on_memory_pressure)
    signal.siginterrupt(signal.SIGUSR1, False)


def current_book_path(run_dir: str, label: str) -> str:
    return os.path.join(run_dir, MEMORY_DIR, MEMORY_CURRENT_DIR, label)


@contextmanager
def memory_pressure_window(run_dir: str, label: str, record: dict, log=None):
    """While resolving a book: abortable, and the book is published for the master."""
    import json as _json
    global _MEMORY_WINDOW
    path = current_book_path(run_dir, label)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = f"{path}.tmp-{os.getpid()}"
        with open(temporary, "w", encoding="utf-8") as fh:
            _json.dump(record, fh, ensure_ascii=False, sort_keys=True)
        os.replace(temporary, path)
    except Exception as error:
        if log is not None:
            log(f"pool memory governor: could not publish the current book ({error}); "
                "a kill of this worker could not be accounted")
    _MEMORY_WINDOW = True
    try:
        if _MEMORY_RECYCLE_REQUESTED:
            raise HostMemoryPressure("the pool memory governor asked before the book began")
        yield
    finally:
        # The published book stays until the book loop is done with it (its own
        # failure accounting included), so a kill in between is still charged.
        _MEMORY_WINDOW = False


def close_memory_window() -> None:
    """From here the book only assembles its shards: no abort may land."""
    global _MEMORY_WINDOW
    _MEMORY_WINDOW = False


def read_current_book(run_dir: str, label: str):
    """The book a (dead) worker had published on entering its window, or None."""
    import json as _json
    try:
        with open(current_book_path(run_dir, label), encoding="utf-8") as fh:
            value = _json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    if not all(isinstance(value.get(key), str)
               for key in ("claim_id", "source_name", "canonical_he_title")):
        return None
    return value


def clear_current_book(run_dir: str, label: str) -> None:
    try:
        os.remove(current_book_path(run_dir, label))
    except OSError:
        pass


def mem_available_bytes():
    """MemAvailable of this (guest) kernel, or None where /proc/meminfo is absent."""
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def mem_total_bytes():
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def owned_bytes_from_smaps(text: str) -> int:
    """Private resident plus swapped bytes from an smaps_rollup text."""
    total = 0
    for line in text.splitlines():
        if line.startswith(("Private_Clean:", "Private_Dirty:", "SwapPss:")):
            total += int(line.split()[1]) * 1024
    return total


def process_private_bytes(pid: int):
    """What another process (a pool child) owns, swap included, or None if gone."""
    try:
        with open(f"/proc/{int(pid)}/smaps_rollup", encoding="ascii") as fh:
            return owned_bytes_from_smaps(fh.read())
    except (OSError, ValueError, IndexError):
        return None


def pool_memory_floors(total=None) -> tuple:
    """(soft, hard) MemAvailable floors in bytes; explicit env wins over fractions."""
    if total is None:
        total = mem_total_bytes() or 0
    soft = POOL_MEMORY_SOFT_FLOOR_BYTES or total * POOL_MEMORY_SOFT_FLOOR_FRACTION
    hard = POOL_MEMORY_HARD_FLOOR_BYTES or total * POOL_MEMORY_HARD_FLOOR_FRACTION
    return float(soft), float(min(hard, soft))


class PoolMemoryGovernor:
    """Once per pool poll: ask the largest worker to drop its book (one request at a
    time), kill it after the grace or below the hard floor. Readers are injectable."""

    def __init__(self, *, log, soft_floor, hard_floor, min_victim=POOL_MEMORY_MIN_VICTIM_BYTES,
                 grace=POOL_MEMORY_GRACE_SECONDS, kill_interval=POOL_MEMORY_KILL_INTERVAL_SECONDS,
                 read_available=mem_available_bytes, read_private=process_private_bytes,
                 send_signal=os.kill):
        self.log = log
        self.soft_floor = float(soft_floor)
        self.hard_floor = float(hard_floor)
        self.min_victim = float(min_victim)
        self.grace = float(grace)
        self.kill_interval = float(kill_interval)
        self.read_available = read_available
        self.read_private = read_private
        self.send_signal = send_signal
        self.asked = {}      # pid -> unix time the child was asked
        self.reasked = set()
        self.killed = {}     # pid -> private bytes at the kill
        self.last_kill = 0.0
        self.last_idle_note = 0.0

    def forget(self, pid: int) -> None:
        self.asked.pop(pid, None)
        self.reasked.discard(pid)

    def was_killed(self, pid: int):
        """Private bytes the governor killed ``pid`` at, or None if it did not."""
        return self.killed.pop(pid, None)

    def tick(self, active: dict, now: float) -> None:
        import signal
        available = self.read_available()
        if available is None or available >= self.soft_floor:
            if available is not None and available >= self.soft_floor * 1.25:
                self.asked.clear()  # recovered: a later dip starts with a fresh grace
                self.reasked.clear()
            return
        if now - self.last_kill < self.kill_interval:
            return  # let the last kill free its memory first
        sizes = []
        for label, (pid, _spawned) in active.items():
            if pid in self.killed:
                continue
            size = self.read_private(pid)
            if size is not None and size >= self.min_victim:
                sizes.append((size, label, pid))
        if not sizes:
            if now - self.last_idle_note >= 60:
                self.last_idle_note = now
                self.log(
                    f"pool memory governor: MemAvailable {format_bytes_gb(available)} is "
                    f"below the {format_bytes_gb(self.soft_floor)} floor but no worker owns "
                    f"{format_bytes_gb(self.min_victim)}; not intervening"
                )
            return
        sizes.sort(reverse=True)
        size, label, pid = sizes[0]
        overdue = pid in self.asked and now - self.asked[pid] >= self.grace
        if available < self.hard_floor or overdue:
            reason = ("below the hard floor " + format_bytes_gb(self.hard_floor)
                      if available < self.hard_floor else
                      f"still alive {now - self.asked[pid]:.0f}s after being asked")
            self.log(
                f"pool memory governor: MemAvailable {format_bytes_gb(available)} {reason}; "
                f"killing {label} pid={pid} ({format_bytes_gb(size)} private)"
            )
            try:
                self.send_signal(pid, signal.SIGKILL)
            except ProcessLookupError:
                return
            self.killed[pid] = int(size)
            self.last_kill = now
            return
        live = {child_pid for child_pid, _spawned in active.values()}
        pending = [asked_pid for asked_pid, asked_at in self.asked.items()
                   if asked_pid in live and now - asked_at < self.grace]
        if pending:
            # One request at a time; repeat it once at half the grace in case the
            # abort landed where Python swallows it (a finalizer).
            for asked_pid in pending:
                if (asked_pid not in self.reasked
                        and now - self.asked[asked_pid] >= self.grace / 2):
                    self.reasked.add(asked_pid)
                    try:
                        self.send_signal(asked_pid, signal.SIGUSR1)
                    except ProcessLookupError:
                        pass
            return
        if pid in self.asked:
            return
        self.log(
            f"pool memory governor: MemAvailable {format_bytes_gb(available)} below the "
            f"{format_bytes_gb(self.soft_floor)} floor; asking {label} pid={pid} "
            f"({format_bytes_gb(size)} private) to give up its book"
        )
        try:
            self.send_signal(pid, signal.SIGUSR1)
        except ProcessLookupError:
            return
        self.asked[pid] = now


def _os_thread_count():
    """Threads the KERNEL sees — the number CPython itself judges at fork(), which
    counts threads started by native libraries that ``threading`` never hears about."""
    try:
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def fork_thread_inventory() -> str:
    """One line naming everything alive at the moment the pool forks.

    Every relink log carries two warnings about this instant — CPython's "This process
    is multi-threaded, use of fork()" and pymongo's "MongoClient opened before fork" —
    and neither names a single thread, so the 2026-09-06 post-mortem could not tell
    whether the threads were ours to stop.  This states them: the Python threads by
    name, and the kernel's own count next to it (a native runtime's threads exist for
    fork() even though ``threading`` cannot see them).
    """
    names = sorted(thread.name for thread in threading.enumerate())
    os_threads = _os_thread_count()
    return (
        f"fork-time threads: {len(names)} python "
        f"({', '.join(names) or 'none'}), "
        f"{'unknown' if os_threads is None else os_threads} OS"
    )


def run_pool(worker_count, run_dir, master_label, child_setup, child_body, *,
             restart_limit=2, stall_seconds=1800.0, log=print, poll_seconds=1.0,
             governor=None) -> int:
    """Fork ``worker_count`` resolver children from this already-loaded process.

    The master keeps the loaded Sefaria library, resolver tries and verified NER
    bundle; every child shares those pages copy-on-write instead of loading its own
    ~2 GB copy.  ``gc.freeze()`` moves the shared objects out of every child's
    collector so their GC traffic does not needlessly dirty shared pages.

    Per child the master reproduces the standalone supervisor contract: a heartbeat
    file per label that a stall watchdog judges, bounded replacement of a child that
    dies with a nonzero status, and an immediate re-fork of a child that exits with
    RECYCLE_EXIT_CODE (the pool's cheap equivalent of self-exec).  The master refreshes
    its own heartbeat (``master_label``) so the outer driver's watchdog sees it alive
    while children work.  Children stay in the master's process group, so the outer
    driver's group TERM/KILL reaches them; the master also forwards SIGTERM itself.

    ``child_setup(label)`` runs in the child before ``child_body()``; the body's int
    return (None = 0) becomes the child's exit status.  Returns 0 when the last life
    of every label ended cleanly, else 1 — the driver still judges the ledger.
    """
    import gc
    import json as _json
    import signal
    import traceback

    heartbeat_dir = heartbeat_directory(run_dir)
    os.makedirs(heartbeat_dir, exist_ok=True)
    master_hb = os.path.join(heartbeat_dir, master_label)
    labels = [f"w{n:02d}" for n in range(1, int(worker_count) + 1)]
    active = {}          # label -> (pid, spawned_at)
    codes = {label: [] for label in labels}
    restarts = {label: 0 for label in labels}
    terminating = False

    def touch_master():
        open(master_hb, "a").close()
        os.utime(master_hb, None)

    def fork_child(label):
        try:
            os.remove(os.path.join(heartbeat_dir, label))
        except FileNotFoundError:
            pass
        clear_current_book(run_dir, label)  # never charge a new life for an old book
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            with warnings.catch_warnings():
                # CPython 3.12 deprecates fork() in a process that has more than one OS
                # thread.  The threads here are not ours: they belong to the loaded
                # library (pymongo's topology monitors) and to whatever native runtime
                # the import chain started — the master itself runs nothing in parallel
                # (its heartbeats are inline, and the driver's progress line lives in
                # another process).  Forking before them is not available: sharing the
                # ~2 GB loaded library copy-on-write is the entire point of the pool, so
                # the fork must come after the load.  What IS available is naming them,
                # which the inventory line above does on every run — so this filter
                # hides one already-answered message and nothing else.  It is bound to
                # that exact message text and category, and only around the fork call.
                warnings.filterwarnings(
                    "ignore",
                    message=r"This process \(pid=\d+\) is multi-threaded, use of fork\(\)",
                    category=DeprecationWarning,
                )
                pid = os.fork()
        except OSError as error:
            # EAGAIN/ENOMEM is exactly the host state this pool exists to survive: give
            # up on THIS label (the driver judges the ledger; peers keep working) rather
            # than unwinding into finally and terminating every healthy sibling.
            log(f"pool: fork for {label} failed ({error}); leaving it to its peers")
            codes[label].append(1)
            return None
        if pid == 0:
            code = 1
            try:
                global _POOL_CHILD
                _POOL_CHILD = True
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                child_setup(label)
                result = child_body()
                code = 0 if result is None else int(result)
            except SystemExit as error:
                if error.code is None:
                    code = 0
                else:
                    code = error.code if isinstance(error.code, int) else 1
            except BaseException:
                traceback.print_exc()
                code = 1
            finally:
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(code)
        active[label] = (pid, time.time())
        return pid

    def signal_children(sig):
        for _label, (pid, _spawned) in list(active.items()):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass

    def reap_nonblocking():
        # Poll only the children this pool owns: waitpid(-1) would also swallow the
        # status of any subprocess a future master might run.
        for label, (child_pid, _spawned) in list(active.items()):
            try:
                pid, status = os.waitpid(child_pid, os.WNOHANG)
            except ChildProcessError:
                del active[label]
                return label, 1, child_pid
            if pid == 0:
                continue
            del active[label]
            if os.WIFSIGNALED(status):
                return label, -os.WTERMSIG(status), child_pid
            return label, os.WEXITSTATUS(status), child_pid
        return None

    def on_term(_signum, _frame):
        nonlocal terminating
        terminating = True
        signal_children(signal.SIGTERM)

    previous = signal.signal(signal.SIGTERM, on_term)
    # Children inherit SIG_IGN until they install the governor's handler.
    previous_usr1 = signal.signal(signal.SIGUSR1, signal.SIG_IGN)
    # State, once, what else is alive at the moment of the fork.  Two warnings in every
    # relink log are about exactly this and neither says which threads it means; the
    # inventory is what makes the next post-mortem able to answer it (see
    # fork_thread_inventory).
    log(f"pool master: {fork_thread_inventory()}")
    # Drop the garbage the library load left behind before freezing: frozen objects
    # are inherited by every child and never collected again.
    gc.collect()
    gc.freeze()
    try:
        for label in labels:
            fork_child(label)
        while active:
            touch_master()
            reaped = reap_nonblocking()
            if reaped is not None:
                label, code, pid = reaped
                killed_at = None
                if governor is not None:
                    governor.forget(pid)
                    killed_at = governor.was_killed(pid)
                if terminating:
                    codes[label].append(code)
                    continue
                if killed_at is not None:
                    # A governor kill is a recycle, not a crash.
                    try:
                        account_governor_kill(run_dir, label, killed_at, log)
                    except Exception as error:
                        log(f"pool memory governor: accounting for {label} failed: {error}")
                    fork_child(label)
                    continue
                if code == RECYCLE_EXIT_CODE:
                    log(f"pool: {label} recycled; forking a fresh child from the warm master")
                    fork_child(label)
                    continue
                codes[label].append(code)
                if code == 0:
                    continue
                if restarts[label] >= restart_limit:
                    log(
                        f"pool: {label} exited {code}; bounded replacement limit "
                        f"{restart_limit} exhausted — peers may still complete its books"
                    )
                    continue
                restarts[label] += 1
                log(
                    f"pool: {label} exited {code} before finishing; starting bounded "
                    f"replacement {restarts[label]}/{restart_limit}"
                )
                fork_child(label)
                continue
            now = time.time()
            for label, (pid, spawned) in list(active.items()):
                try:
                    last = max(spawned, os.path.getmtime(os.path.join(heartbeat_dir, label)))
                except OSError:
                    last = spawned
                if now - last > stall_seconds:
                    log(f"pool: {label} pid={pid} has no heartbeat for {now - last:.0f}s; killing it")
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if governor is not None:
                try:
                    governor.tick(active, now)
                except Exception as error:  # a governor bug must never stop the pool
                    log(f"pool memory governor: tick failed: {error}")
            time.sleep(poll_seconds)
    finally:
        signal.signal(signal.SIGTERM, previous)
        if previous_usr1 is not None:
            signal.signal(signal.SIGUSR1, previous_usr1)
        signal_children(signal.SIGTERM)
        deadline = time.time() + float(os.environ.get("LINKER_PROCESS_TERM_GRACE", "15"))
        while active and time.time() < deadline:
            if reap_nonblocking() is None:
                time.sleep(0.2)
        signal_children(signal.SIGKILL)
        while active:
            if reap_nonblocking() is None:
                time.sleep(0.2)
        try:
            os.makedirs(os.path.join(run_dir, "logs"), exist_ok=True)
            with open(os.path.join(run_dir, "logs", "pool-exit-codes.json"), "w", encoding="utf-8") as fh:
                _json.dump(codes, fh, sort_keys=True)
        except OSError:
            pass
    unclean = sorted(label for label, seen in codes.items() if seen and seen[-1] != 0)
    log(f"pool: exit codes {codes}" + (f"; unclean labels {unclean}" if unclean else ""))
    return 1 if unclean else 0


def recycle_needed(current_rss: int, cap: float, processed: int) -> bool:
    """Decide whether a worker life may safely self-recycle.

    An over-cap worker that has completed no book cannot make progress by execing
    itself again.  Treat that as a configuration/infrastructure failure instead of
    creating a hot zero-progress restart loop until the outer job timeout.
    """
    if current_rss <= cap:
        return False
    if processed <= 0:
        raise RuntimeError(
            f"worker RSS {current_rss} exceeds cap {int(cap)} before completing any book; "
            "refusing a zero-progress recycle loop"
        )
    return True


RECYCLE_PROGRESS_FILE = "recycle-progress.json"


def committed_shard_count(checkpoint_dir: str) -> int:
    """How many batches of one book are committed on disk right now."""
    try:
        return sum(1 for name in os.listdir(checkpoint_dir) if name.endswith(".jsonl")
                   and name[0].isdigit())
    except FileNotFoundError:
        return 0


def refuse_a_book_that_recycles_without_progress(checkpoint_dir: str) -> None:
    """Fail a book that would recycle a second time having committed nothing new.

    A recycle is only worth its cost if the next life starts further along.  A book
    that replays the same batches every life (2026-09: a stateful-ibid book deleted
    its own shards, so relinks 35458432836 and 35477368314 span three workers for
    hours at 100% CPU and never finished) must therefore end as a loud failure, not
    as a job that burns its whole 48-hour ceiling.  recycle_needed() cannot see this:
    a life that commits 27 batches and loses them looks identical to one that keeps
    them, so the comparison has to survive the exec - hence a file, not a counter.
    """
    import json as _json

    marker = os.path.join(checkpoint_dir, RECYCLE_PROGRESS_FILE)
    committed = committed_shard_count(checkpoint_dir)
    previous = None
    try:
        with open(marker, encoding="utf-8") as fh:
            previous = _json.load(fh).get("committed_shards")
    except Exception:
        previous = None
    if isinstance(previous, int) and committed <= previous:
        raise RuntimeError(
            f"book is recycling without progress: {committed} committed batch(es) now, "
            f"{previous} before the previous recycle; refusing an endless replay"
        )
    tmp = f"{marker}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            _json.dump({"committed_shards": committed}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, marker)
    except BaseException:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        raise


def claim_id(bk: BookKey) -> str:
    """Filesystem-safe, collision-free handle for a book (claim/done markers)."""
    h = hashlib.sha1(f"{bk.source_name}\0{bk.canonical_he_title}".encode("utf-8"))
    return h.hexdigest()


CLAIM_EVENT_DIR = "claim-events"


def record_claim_event(run_dir: str, kind: str, cid: str) -> None:
    """Note one EXCEPTIONAL claim transition so the driver can summarise the run.

    Only the rare paths write here: a claim taken over from an owner that died, and a
    second completion of a book (which the exclusive claim makes impossible — the
    marker exists so a regression shows up as a number in the summary line instead of
    as a silently absent invariant).  Best effort: failing to journal must never fail
    a book, and these markers are diagnostics, never a gate.
    """
    try:
        directory = os.path.join(run_dir, CLAIM_EVENT_DIR)
        os.makedirs(directory, exist_ok=True)
        open(os.path.join(directory, f"{kind}-{cid}"), "w").close()
    except OSError:
        pass


def count_claim_events(run_dir: str, kind: str) -> int:
    """How many distinct books recorded ``kind`` (see record_claim_event)."""
    try:
        names = os.listdir(os.path.join(run_dir, CLAIM_EVENT_DIR))
    except OSError:
        return 0
    return sum(1 for name in names if name.startswith(f"{kind}-"))


def mark_done(run_dir: str, cid: str) -> bool:
    """Publish the book's `done` marker; False if one already existed.

    Exactly the file the checkpoint saver, the driver's completeness assertion and
    BookClaim.acquire read — `<run>/done/<claim id>`, an empty regular file — with
    only the CREATION made exclusive, so a second completion of the same book is
    counted rather than silently overwriting the first.
    """
    path = os.path.join(run_dir, "done", cid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
    except FileExistsError:
        record_claim_event(run_dir, "duplicate", cid)
        return False
    return True


class BookClaim:
    """Exclusive, crash-safe ownership of one book in an engine run.

    The old directory/heartbeat protocol used the heartbeat as both liveness and
    ownership.  A slow but healthy resolver could therefore be declared stale;
    two workers then wrote the same checkpoint directory and one could delete a
    shard while the other was still reading it.  The marker remains useful for
    recovering after a *dead* process, but an advisory lock is now the authority
    for a live owner.  ``flock`` is released by the kernel if that owner dies,
    making a stale takeover safe without allowing concurrent resolvers.
    """

    def __init__(self, claim_path: str, lock_fd: int):
        self.claim_path = claim_path
        self.lock_fd = lock_fd
        self.released = False

    @staticmethod
    def acquire(run_dir: str, cid: str, stale_seconds: int = CLAIM_STALE_SEC):
        """Return the sole live claim for ``cid``, or ``None`` if unavailable."""
        import fcntl
        import shutil

        claims_root = os.path.join(run_dir, "claim")
        os.makedirs(claims_root, exist_ok=True)
        claim_path = os.path.join(claims_root, cid)
        # Keep the lock file outside the mutable claim directory: reclaiming the
        # directory must never drop the kernel lock that serializes reclaimers.
        lock_path = os.path.join(claims_root, f".{cid}.lock")
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock_fd)
            return None

        def abandon_lock():
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

        if os.path.exists(os.path.join(run_dir, "done", cid)):
            abandon_lock()
            return None

        heartbeat_path = os.path.join(claim_path, "hb")
        try:
            os.mkdir(claim_path)
        except FileExistsError:
            # Reaching this branch while holding the advisory lock proves that no
            # live worker owns the claim, and that the previous owner never reached
            # release() — i.e. it died holding the book.  Waiting for the old
            # heartbeat to age out used to strand a crashed worker's book for up to
            # 15 minutes even though the kernel had already released its ownership
            # lock.  Retire only the mutable claim directory immediately; immutable
            # batch checkpoints live elsewhere and are reused by this worker.
            retired = f"{claim_path}.abandoned-{uuid.uuid4().hex}"
            try:
                os.replace(claim_path, retired)
            except FileNotFoundError:
                # EAFP: nothing left to retire.  Only the lock holder may remove the
                # claim directory, so this is a torn release rather than a peer — but
                # an exists()/replace() pair would be exactly the two-syscall window
                # this task exists to close.
                pass
            else:
                shutil.rmtree(retired, ignore_errors=True)
            os.mkdir(claim_path)
            # Journalled only once the takeover actually succeeded, so the closing
            # summary counts books recovered rather than takeovers attempted.
            record_claim_event(run_dir, "recovered", cid)

        open(heartbeat_path, "w").close()
        return BookClaim(claim_path, lock_fd)

    @staticmethod
    def is_claimed(run_dir: str, cid: str) -> bool:
        """True only while a LIVE worker owns ``cid``.

        Probes the ownership lock with a SHARED, non-blocking flock.  Shared probes do
        not exclude each other, so twelve rescanning workers cannot hide an available
        book from one another, while a live owner's exclusive lock does refuse them.
        The kernel drops a dead owner's lock, so a crashed worker's book reports
        unclaimed and the next acquire() takes it over — the book is retried, never
        stranded, which is the whole point of never dropping a heavy book.

        Advisory only: acquire() remains the sole authority on ownership.  A false
        "claimed" costs one rescan round; a false "free" costs one refused acquire.
        """
        import fcntl

        lock_path = os.path.join(run_dir, "claim", f".{cid}.lock")
        try:
            # No O_CREAT: probing must not litter the claim root for books this run
            # never reaches, and a missing lock file simply means "never claimed".
            fd = os.open(lock_path, os.O_RDONLY)
        except FileNotFoundError:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        finally:
            os.close(fd)

    def heartbeat(self) -> None:
        """Refresh liveness without ever recreating a claim we no longer own."""
        if self.released:
            raise RuntimeError("attempted to heartbeat a released book claim")
        try:
            os.utime(os.path.join(self.claim_path, "hb"), None)
        except FileNotFoundError as error:
            raise RuntimeError("book claim disappeared while its owner was live") from error

    def release(self) -> None:
        """Drop ownership and make the book immediately available to a peer."""
        if self.released:
            return
        import fcntl
        import shutil
        try:
            shutil.rmtree(self.claim_path, ignore_errors=True)
        finally:
            fcntl.flock(self.lock_fd, fcntl.LOCK_UN)
            os.close(self.lock_fd)
            self.released = True


class BatchClaim:
    """Kernel-owned non-blocking claim for one immutable resolver batch."""

    def __init__(self, fd):
        self.fd = fd

    @classmethod
    def acquire(cls, checkpoint_dir: str, batch_start: int):
        import fcntl

        lock_dir = os.path.join(checkpoint_dir, ".batch-locks")
        os.makedirs(lock_dir, exist_ok=True)
        path = os.path.join(lock_dir, f"{batch_start:012d}.lock")
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        return cls(fd)

    def release(self):
        import fcntl

        if self.fd is None:
            return
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None


class BookDeferred(Exception):
    """Raised between batches when the current book grew this worker past
    HEAVY_BOOK_GROWTH_BYTES; the caller marks it heavy and recycles."""

    def __init__(self, bk, growth_bytes, batches):
        super().__init__(f"{bk.source_name}/{bk.canonical_he_title} grew this worker by "
                         f"{growth_bytes} bytes over {batches} batch(es)")
        self.book_key = bk
        self.growth_bytes = growth_bytes
        self.batches = batches


def _memory_exception(error: BaseException):
    """The MemoryError (or governor abort) in ``error``'s cause chain, or None."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        if isinstance(current, (MemoryError, HostMemoryPressure)):
            return current
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def is_memory_error(error: BaseException) -> bool:
    """True if ``error`` is, or was caused by, a MemoryError or a governor abort."""
    return _memory_exception(error) is not None


def memory_error_site(error: BaseException, depth: int = 5) -> list:
    """Innermost ``dir/file.py:function:line`` frames of the memory exception."""
    import traceback
    try:  # runs right after a MemoryError: never let it raise a second one
        memory = _memory_exception(error)
        if memory is None or memory.__traceback__ is None:
            return []
        # No source lookup; the site is the interrupted frame, not the signal handler.
        frames = [(frame.f_code, lineno) for frame, lineno in traceback.walk_tb(memory.__traceback__)
                  if frame.f_code.co_name != "_on_memory_pressure"][-max(1, int(depth)):]
        site = []
        for code, lineno in frames:
            parts = code.co_filename.replace("\\", "/").split("/")
            site.append(f"{'/'.join(parts[-2:])}:{code.co_name}:{lineno}")
        return site
    except BaseException:
        return []


def virtual_bytes() -> int:
    """This process's virtual size (what RLIMIT_AS is judged against); 0 if unknown."""
    try:
        with open("/proc/self/statm", encoding="ascii") as fh:
            return int(fh.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError, AttributeError):
        return 0


def apply_address_space_limit(limit_bytes: int, log=None) -> int:
    """Set this process's RLIMIT_AS soft limit (never above the hard limit).

    RLIMIT_AS bounds VIRTUAL size, and a loaded Sefaria image already maps several GB
    before the first book.  A ceiling the baseline crowds (less than half of it left)
    would turn every book into a MemoryError - deferred, then failed - and waste the
    whole relink; refuse it loudly instead, leaving the current limit in place.
    Returns the soft limit actually applied, or 0 when disabled/unsupported/refused."""
    if not limit_bytes or limit_bytes <= 0 or not hasattr(resource, "RLIMIT_AS"):
        return 0
    baseline = virtual_bytes()
    if baseline * 2 > limit_bytes:
        if log is not None:
            log(
                f"address-space limit {int(limit_bytes)} refused: baseline virtual size "
                f"{baseline} leaves less than half of it for book growth"
            )
        return 0
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    wanted = int(limit_bytes)
    if hard != resource.RLIM_INFINITY and wanted > hard:
        wanted = hard
    try:
        resource.setrlimit(resource.RLIMIT_AS, (wanted, hard))
    except (ValueError, OSError):
        return 0
    return wanted


def heavy_marker_path(run_dir: str, cid: str) -> str:
    return os.path.join(run_dir, "heavy", cid)


def mark_heavy(run_dir: str, cid: str, bk: BookKey, growth_bytes: int, reason: str) -> None:
    """Persist the deferral decision for every worker (and every later life) to see."""
    import json as _json
    os.makedirs(os.path.join(run_dir, "heavy"), exist_ok=True)
    path = heavy_marker_path(run_dir, cid)
    temporary = f"{path}.tmp-{os.getpid()}"
    with open(temporary, "w", encoding="utf-8") as fh:
        _json.dump({**bk.to_dict(), "growth_bytes": int(growth_bytes), "reason": reason,
                    "unix": time.time()}, fh, ensure_ascii=False)
    os.replace(temporary, path)


def gate_heavy_book(run_dir: str, cid: str, heavy_phase: bool) -> str:
    """Decide how a worker may touch a book right now.

    Returns "normal" (no marker), "skip" (marked heavy but ordinary books are still
    pending somewhere - a peer may have marked it a moment ago; it must wait for the
    heavy phase, or two slot-holders at 8 GB each would run beside ten ordinary
    workers), or "heavy" (marked and the heavy phase has begun: take a slot).
    """
    if not os.path.exists(heavy_marker_path(run_dir, cid)):
        return "normal"
    return "heavy" if heavy_phase else "skip"


# ── memory events: fresh workers for heavy books, one requeue after MemoryError ──
# Everything under <run>/memory is THIS invocation's bookkeeping: the driver wipes it
# with the other ledgers, and the checkpoint saver's allow-list has no member that
# could match it, so a requeue can never be carried into another run - let alone
# adopted there as a completed book.
MEMORY_DIR = "memory"
MEMORY_JOURNAL = "journal.jsonl"
REQUEUE_MARKER_DIR = "requeued-after-memoryerror"


def worker_is_fresh_for_heavy(processed: int, growth_bytes: int) -> bool:
    """May this worker life take a deferred (heavy) book?

    Fresh = it has completed no book yet, OR it owns less than
    HEAVY_FRESH_GROWTH_BYTES of private memory above its life baseline.  The first
    disjunct is what makes the rule terminate: a freshly forked/exec'd image has
    ``processed == 0``, so it is fresh by definition and cannot be sent round again,
    whatever a memory reading says.  The second spares a fork for a life that
    happens to have linked a few tiny books without growing.
    """
    if processed <= 0:
        return True
    return growth_bytes <= HEAVY_FRESH_GROWTH_BYTES


def format_bytes_gb(value) -> str:
    """11888857088 -> '11.9 GB'.  Growth figures are read at a glance, never summed."""
    return f"{float(value) / 1e9:.1f} GB"


_MEMORY_LINE_RE = re.compile(r"\bline (\d+) failed to link\b")


def memory_error_line_number(message: str):
    """The line a wrapped MemoryError names, or None.

    On the raw-NER path this is the batch's FIRST line, not the offending row.
    """
    found = _MEMORY_LINE_RE.search(message or "")
    return int(found.group(1)) if found else None


def memory_journal_path(run_dir: str) -> str:
    return os.path.join(run_dir, MEMORY_DIR, MEMORY_JOURNAL)


def journal_memory_event(run_dir: str, event: dict) -> None:
    """Append one memory event (best effort; a journal must never fail a book).

    One short O_APPEND write per event is atomic against the other eleven workers,
    so the file stays parseable without a lock.  Events, not state: the requeue
    marker below is the authority on whether a book's single retry was spent.
    """
    import json as _json
    try:
        directory = os.path.join(run_dir, MEMORY_DIR)
        os.makedirs(directory, exist_ok=True)
        payload = _json.dumps(
            {"unix": time.time(), **event}, ensure_ascii=False, sort_keys=True
        ) + "\n"
        fd = os.open(
            os.path.join(directory, MEMORY_JOURNAL),
            os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644,
        )
        try:
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
    except (OSError, TypeError, ValueError):
        pass


def read_memory_journal(run_dir: str) -> list:
    """Every journalled memory event, oldest first; a torn final line is ignored."""
    import json as _json
    events = []
    try:
        with open(memory_journal_path(run_dir), encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    value = _json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    events.append(value)
    except OSError:
        return []
    return events


def count_memory_events(run_dir: str, event: str) -> int:
    """How many events of one kind this run journalled (recycles are per event)."""
    return sum(1 for item in read_memory_journal(run_dir) if item.get("event") == event)


def requeue_marker_path(run_dir: str, cid: str, attempt: int = 1) -> str:
    """Marker of a book's ``attempt``-th memory retry (the first keeps its old name)."""
    name = cid if attempt <= 1 else f"{cid}.{int(attempt)}"
    return os.path.join(run_dir, MEMORY_DIR, REQUEUE_MARKER_DIR, name)


def read_memory_retries(run_dir: str, cid: str) -> list:
    """Every retry this book was granted, oldest first; ``{}`` for a torn marker."""
    import json as _json
    records = []
    attempt = 1
    while True:
        path = requeue_marker_path(run_dir, cid, attempt)
        if not os.path.exists(path):
            return records
        try:
            with open(path, encoding="utf-8") as stream:
                stored = _json.load(stream)
        except (OSError, ValueError):
            stored = {}
        records.append(stored if isinstance(stored, dict) else {})
        attempt += 1


def _made_progress(before: dict, after: dict) -> bool:
    earlier, later = before.get("committed"), after.get("committed")
    return (type(earlier) is int and type(later) is int and later > earlier)


def _standstill(before: dict, after: dict) -> bool:
    """No new batch, by the book's own doing (a governor stop is outside pressure)."""
    return not after.get("governor") and not _made_progress(before, after)


def claim_memory_requeue(run_dir: str, cid: str, record: dict):
    """(granted, earlier retries) for a heavy-phase memory failure.

    Granted while ``record["committed"]`` rises; one standstill is forgiven, a second
    in a row is not. O_EXCL numbered markers; a torn marker fails the book.
    """
    import json as _json
    earlier = read_memory_retries(run_dir, cid)
    if earlier:
        if len(earlier) >= MEMORY_RETRY_LIMIT:
            return False, earlier
        if not earlier[-1]:
            return False, earlier  # torn: never grant on a record we cannot read
        if _standstill(earlier[-1], record):
            standstill_before = len(earlier) >= 2 and _standstill(earlier[-2], earlier[-1])
            if standstill_before or "committed" not in earlier[-1]:
                return False, earlier
    path = requeue_marker_path(run_dir, cid, len(earlier) + 1)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Written aside, then linked: exclusive like O_EXCL, and never torn by a kill.
    temporary = f"{path}.tmp-{os.getpid()}"
    with open(temporary, "w", encoding="utf-8") as stream:
        _json.dump(record, stream, ensure_ascii=False, sort_keys=True)
        stream.write("\n")
    try:
        os.link(temporary, path)
    except FileExistsError:
        return False, read_memory_retries(run_dir, cid)
    finally:
        try:
            os.remove(temporary)
        except OSError:
            pass
    return True, earlier


def current_memory_limits(heavy: bool) -> dict:
    """The ceilings actually in force in THIS worker, for the failure message."""
    address_space = 0
    if hasattr(resource, "RLIMIT_AS"):
        soft = resource.getrlimit(resource.RLIMIT_AS)[0]
        address_space = 0 if soft == resource.RLIM_INFINITY else int(soft)
    return {
        "address_space_bytes": address_space,
        "recycle_cap_bytes": int(HEAVY_RSS_CAP if heavy else RSS_CAP),
        "heavy_growth_bytes": int(HEAVY_BOOK_GROWTH_BYTES),
    }


def _memory_attempt_phrase(record: dict) -> str:
    """One attempt for the log: growth this life, batch, worker, progress, site."""
    worker = record.get("worker") or "an unknown worker"
    if "growth_bytes" not in record:
        return f"figures unavailable (journal record incomplete) on {worker}"
    line_number = record.get("line")
    where = "" if line_number is None else f" in the batch from line {line_number}"
    processed = record.get("processed")
    after = "" if processed is None else \
        f" after {processed} book{'' if processed == 1 else 's'}"
    committed = record.get("committed")
    shards = "" if type(committed) is not int else f", {committed} batch(es) committed"
    site = record.get("site") or []
    at = "" if not site else f", at {site[-1]}"
    size = format_bytes_gb(record["growth_bytes"])
    what = (f"killed holding {size}" if record.get("error") == GOVERNOR_KILL_ERROR
            else f"grew {size} this life")
    return f"{what}{where} on {worker}{after}{shards}{at}"


def format_memory_requeue_line(*, bk, growth_bytes, worker, processed, line_number=None,
                               retry=1, committed=None, site=None) -> str:
    """The one line an operator needs when a book is given another attempt."""
    return "memory: requeued {}/{!r} after MemoryError, retry {} ({}; retrying on a fresh worker)".format(
        bk.source_name, bk.canonical_he_title, int(retry),
        _memory_attempt_phrase({
            "growth_bytes": growth_bytes, "worker": worker, "processed": processed,
            "line": line_number, "committed": committed, "site": site or [],
        }),
    )


def format_memory_failure(*, bk, earlier: list, last: dict, limits: dict) -> str:
    """One line: the book, every attempt and the live ceilings."""
    attempts = list(earlier) + [last]
    listed = "; ".join(
        f"attempt {index} {_memory_attempt_phrase(item)}"
        for index, item in enumerate(attempts, start=1)
    )
    return (
        "{}/{!r}: MemoryError on {} attempt(s), stopped because it no longer made "
        "progress or reached the retry limit {} ({}); limits: address space {}, "
        "recycle cap {}, heavy deferral threshold {}".format(
            bk.source_name, bk.canonical_he_title, len(attempts), MEMORY_RETRY_LIMIT,
            listed,
            limits.get("address_space_bytes", 0) or "unlimited",
            limits.get("recycle_cap_bytes", 0),
            limits.get("heavy_growth_bytes", 0),
        )
    )


def write_failed_book(run_dir: str, cid: str, bk: BookKey, note=None, mark_done_too=True) -> None:
    """`failed` (the driver will not advance) plus `done` (no retry in this run)."""
    import json as _json
    os.makedirs(os.path.join(run_dir, "failed"), exist_ok=True)
    with open(os.path.join(run_dir, "failed", cid), "w", encoding="utf-8") as ff:
        _json.dump({**bk.to_dict(), **({"note": note} if note else {})}, ff, ensure_ascii=False)
    if mark_done_too:
        mark_done(run_dir, cid)


def account_governor_kill(run_dir: str, label: str, private_bytes_at_kill: int, log) -> None:
    """Account a killed worker's book as the worker would have (defer/retry/fail),
    so a kill can never become an endless retry."""
    current = read_current_book(run_dir, label)
    clear_current_book(run_dir, label)
    base = {"event": "killed-by-memory-governor", "worker": label,
            "growth_bytes": int(private_bytes_at_kill)}
    if current is None:
        journal_memory_event(run_dir, base)
        return
    cid = current["claim_id"]
    bk = BookKey(current["source_name"], current["canonical_he_title"])
    journal_memory_event(run_dir, {**base, "claim_id": cid,
                                   "source_name": bk.source_name,
                                   "canonical_he_title": bk.canonical_he_title})
    import fcntl
    lock_path = os.path.join(run_dir, "claim", f".{cid}.lock")
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            peer_holds = False
        except BlockingIOError:
            peer_holds = True  # already resuming: charge it all the same, never mark done
        _account_killed_book(run_dir, label, cid, bk, current, private_bytes_at_kill, log,
                             peer_holds)
    finally:
        os.close(lock_fd)


def _account_killed_book(run_dir, label, cid, bk, current, private_bytes_at_kill, log,
                         peer_holds=False):
    if os.path.exists(os.path.join(run_dir, "done", cid)):
        return
    heavy = bool(current.get("heavy"))
    attempt = {
        "claim_id": cid, "source_name": bk.source_name,
        "canonical_he_title": bk.canonical_he_title, "worker": label,
        "processed": current.get("processed"), "growth_bytes": int(private_bytes_at_kill),
        "line": None, "phase": "heavy" if heavy else "normal",
        "error": GOVERNOR_KILL_ERROR, "governor": not current.get("exclusive"),
        "committed": committed_shard_count(os.path.join(run_dir, "checkpoints", cid)),
        "limits": current.get("limits") or {},
    }
    if not heavy:
        journal_memory_event(run_dir, {"event": "deferred-after-memoryerror", **attempt})
        mark_heavy(run_dir, cid, bk, attempt["growth_bytes"], "killed by the pool memory governor")
        log(f"pool memory governor: deferred {bk.source_name}/{bk.canonical_he_title!r} "
            "to the heavy phase")
        return
    enter_single_heavy_mode(run_dir, cid, log)
    won, earlier = claim_memory_requeue(run_dir, cid, attempt)
    if won:
        journal_memory_event(run_dir, {"event": "requeued-after-memoryerror", **attempt})
        log(format_memory_requeue_line(
            bk=bk, growth_bytes=attempt["growth_bytes"], worker=label,
            processed=attempt["processed"], retry=len(earlier) + 1,
            committed=attempt["committed"],
        ))
        return
    journal_memory_event(run_dir, {"event": "failed-after-requeue", **attempt})
    note = format_memory_failure(bk=bk, earlier=earlier, last=attempt, limits=attempt["limits"])
    write_failed_book(run_dir, cid, bk, note, mark_done_too=not peer_holds)
    log(f"ERROR {bk.canonical_he_title!r}: {note}")


def partition_pending(books, run_dir: str):
    """Split undone books into (normal, heavy) preserving order."""
    normal, heavy = [], []
    for bk in books:
        cid = claim_id(bk)
        if os.path.exists(os.path.join(run_dir, "done", cid)):
            continue
        (heavy if os.path.exists(heavy_marker_path(run_dir, cid)) else normal).append(bk)
    return normal, heavy


def unclaimed(books, run_dir: str):
    """Of ``books``, those no live worker owns right now — the rescan's hand-out set.

    Every worker used to walk the same ordered pending list and start anything that
    merely lacked a `done` marker, so a book already being resolved was resolved again
    by each worker that arrived.  In relink 34016397157 that produced 2,148 redundant
    completions out of 7,274 (29.5%), 1,107 books completed 2-10 times each, and
    268,047 book-lines re-read from the snapshot for nothing; the resulting pile-up on
    the same artifact is also what raced `os.remove(out_path)`.

    The filter is advisory and deliberately snapshot-in-time: BookClaim.acquire still
    decides ownership, and a book whose owner dies reappears here on the next pass
    because the kernel released that owner's lock.  Books are therefore skipped for a
    round, never removed from the run — the caller's loop keeps going until every book
    carries a `done` marker.
    """
    return [bk for bk in books if not BookClaim.is_claimed(run_dir, claim_id(bk))]


class HeavySlot:
    """One of HEAVY_BOOK_SLOTS kernel-locked slots; held while a heavy book resolves.

    flock is released by the kernel on any death, so a slot can never leak."""

    def __init__(self, fd: int, path: str, extra_fds=()):
        self.fd = fd
        self.path = path
        self.extra_fds = list(extra_fds)

    @classmethod
    def acquire(cls, run_dir: str, slots: int):
        import fcntl
        root = os.path.join(run_dir, "heavy-slots")
        os.makedirs(root, exist_ok=True)
        for index in range(slots):
            path = os.path.join(root, f"{index:02d}.lock")
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                continue
            return cls(fd, path)
        return None

    @classmethod
    def acquire_all(cls, run_dir: str, slots: int):
        """Every slot or none: this book resolves with no other heavy book beside it."""
        import fcntl
        root = os.path.join(run_dir, "heavy-slots")
        os.makedirs(root, exist_ok=True)
        held = []
        for index in range(slots):
            path = os.path.join(root, f"{index:02d}.lock")
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                for other in held:
                    os.close(other)
                return None
            held.append(fd)
        return cls(held[0], os.path.join(root, "00.lock"), held[1:])

    def release(self) -> None:
        for fd in self.extra_fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self.extra_fds = []
        if self.fd is not None:
            try:
                os.close(self.fd)   # closing drops the flock
            finally:
                self.fd = None


class BookWorkInProgress(Exception):
    """Another worker owns at least one missing batch; rescan without failing."""


def capture_prior_artifact(checkpoint_dir, out_path, lock_path):
    """Snapshot the old artifact once before cooperative assemblers can replace it."""
    import fcntl
    import shutil

    os.makedirs(checkpoint_dir, exist_ok=True)
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    prior = os.path.join(checkpoint_dir, "prior.jsonl")
    absent = os.path.join(checkpoint_dir, "prior.absent")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if not os.path.exists(prior) and not os.path.exists(absent):
            if os.path.isfile(out_path):
                # Keep an interrupted copy beside the run-scoped lock rather than
                # inside the durable checkpoint allow-list. A killed worker may
                # leave this file behind, but checkpoint save deliberately excludes
                # claim state and another worker can safely replace it.
                temporary = f"{lock_path}.{os.getpid()}.tmp"
                shutil.copy2(out_path, temporary)
                os.replace(temporary, prior)
            else:
                with open(absent, "xb") as stream:
                    stream.flush()
                    os.fsync(stream.fileno())
        return prior if os.path.isfile(prior) else None
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def ner_alive() -> bool:
    import requests
    try:
        # raise_for_status: an HTTP 500 means the service is NOT healthy — without it
        # a broken NER reads as "alive" and the failure gets misattributed to the book.
        requests.post(NER_URL, json={"text": "בדיקה", "lang": "he"}, timeout=60).raise_for_status()
        return True
    except Exception:
        return False


def wait_for_ner(log) -> None:
    # Bounded: an NER that stays dead is broken infrastructure (e.g. a CUDA OOM
    # crash-loop on a GPU runner), not a blip. Waiting forever burned a whole Kaggle
    # session in silence once — fail loudly instead and let the driver report it.
    waited = 0
    while not ner_alive():
        if waited >= NER_MAX_WAIT_SEC:
            raise RuntimeError(f"NER still dead after {waited}s — giving up (broken NER service)")
        log("NER unreachable; waiting 15s")
        time.sleep(15)
        waited += 15


def all_book_keys(con) -> list[BookKey]:
    rows = con.execute(
        "SELECT DISTINCT source_name, canonical_he_title FROM lines_snapshot "
        "ORDER BY source_name, canonical_he_title"
    ).fetchall()
    return [BookKey(s, t) for s, t in rows]


def book_lines(con, bk: BookKey) -> list[tuple[int, str, str]]:
    return con.execute(
        "SELECT line_index, content, context_ref FROM lines_snapshot "
        "WHERE source_name=? AND canonical_he_title=? ORDER BY line_index",
        (bk.source_name, bk.canonical_he_title),
    ).fetchall()


def verified_book_costs(path, eligible_line_counts, source_book_hashes, engine_fingerprint):
    """Read optional scheduling hints; stale or incomplete samples cannot influence order.

    This file is never an output/reuse authority. Missing, corrupt, duplicate or
    oversized history simply falls back to the deterministic line-count order.
    Exact engine, source and completed-line coverage exclude partial/retried work.
    """
    import json
    import math

    if not path or not engine_fingerprint:
        return {}
    try:
        with open(path, "rb") as stream:
            raw = stream.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            return {}
        document = json.loads(raw)
        rows = document.get("book_costs") if isinstance(document, dict) else None
        if not isinstance(rows, list):
            return {}
        costs, seen, duplicates = {}, set(), set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = (row.get("source_name"), row.get("canonical_he_title"))
            if not all(isinstance(part, str) for part in key):
                continue
            if key in seen:
                duplicates.add(key)
            seen.add(key)
            seconds = row.get("worker_wall_seconds")
            line_count = row.get("line_count")
            if (key not in eligible_line_counts or row.get("complete") is not True
                    or row.get("source_book_hash") != source_book_hashes.get(key)
                    or not source_book_hashes.get(key)
                    or row.get("engine_fingerprint") != engine_fingerprint
                    or type(line_count) is not int or line_count != eligible_line_counts[key]
                    or type(seconds) not in (int, float) or not math.isfinite(seconds)
                    or seconds <= 0):
                continue
            costs[key] = float(seconds)
        return {key: value for key, value in costs.items() if key not in duplicates}
    except (OSError, ValueError, TypeError, OverflowError):
        return {}


def largest_books_first(books, eligible_line_counts, book_costs=None):
    """Deterministically start expensive CPU books early without rescanning SQLite."""
    wanted = {(book.source_name, book.canonical_he_title) for book in books}
    if set(eligible_line_counts) != wanted or any(
        type(value) is not int or value < 0 for value in eligible_line_counts.values()
    ):
        raise RuntimeError("could not size every requested resolver book")
    # Unknown books use the observed median seconds per line. This preserves the
    # old order when no valid measurements exist and keeps mixed predictions in
    # the same unit. Never split a book or change its citation/ibid boundaries.
    costs = book_costs or {}
    rates = sorted(cost / eligible_line_counts[key] for key, cost in costs.items()
                   if key in eligible_line_counts and eligible_line_counts[key] > 0)
    rate = rates[len(rates) // 2] if rates else 1.0
    return sorted(
        books,
        key=lambda book: (
            -costs.get((book.source_name, book.canonical_he_title),
                       eligible_line_counts[(book.source_name, book.canonical_he_title)] * rate),
            book.source_name,
            book.canonical_he_title,
        ),
    )


def disambiguate_bavli(cands):
    """Opt-in disambiguation for the single corpus-documented decidable case.

    Returns a single Ref if the candidates differ ONLY on the Bavli/Yerushalmi or
    Mishnah/Gemara axis (prefer Bavli / Mishnah); otherwise None (drop). Conservative
    by design: when unsure it drops, so a bad link is never emitted — only a missing one.
    """
    if not cands:
        return None
    cats = {c.index.get_primary_category() for c in cands}
    # Bavli vs Yerushalmi: both are "Talmud"; distinguish by title prefix.
    titles = {c.index.title for c in cands}
    bavli = [c for c in cands if not c.index.title.startswith("Jerusalem Talmud")]
    yeru = [c for c in cands if c.index.title.startswith("Jerusalem Talmud")]
    if bavli and yeru and len(bavli) == 1 and _same_location(bavli[0], yeru):
        return bavli[0]
    # Mishnah vs Gemara: prefer the Mishnah reading.
    mishnah = [c for c in cands if c.index.get_primary_category() == "Mishnah"]
    talmud = [c for c in cands if c.index.get_primary_category() == "Talmud"]
    if mishnah and talmud and len(mishnah) == 1:
        return mishnah[0]
    return None


def _same_location(one, others) -> bool:
    # crude: the same masechta name after stripping the Jerusalem prefix
    base = one.index.title
    return any(o.index.title.replace("Jerusalem Talmud ", "") == base for o in others)


class IbidContext:
    """Preserve Sefaria's ibid history across transport batches of one book.

    ``Linker.bulk_link`` resets its resolver at every call, whereas the inputs in a
    book are consecutive lines.  We skip only that *first* reset on later calls;
    resets caused by a failed citation inside Sefaria still run normally.  This is
    deliberately pinned-private API use: fail loudly if the pinned linker no longer
    exposes the contract rather than silently making output batch-size dependent.
    """

    IBID_STATE_SCHEMA = 6

    def __init__(self):
        self.initialized = False
        # These are Sefaria Ref objects, not serialized data: the state lives only
        # within this worker and has at most the resolver's three remembered refs.
        self.resolved_refs: tuple[object, ...] = ()
        self.last_emitted_ref = None
        # The immediately preceding citation, including a text-rebuilt target.
        # It is separate from Sefaria's history: recovery never rewrites that history.
        self.previous_citation = None
        # The verse when that preceding citation is one Sefaria itself did not
        # resolve (a recovered Tanakh citation): Sefaria's own "שם" never saw it.
        self.recovered_citation = None
        # process_batch's guards over a dropped bare portion word and a restored "שם"
        # history (see there): line-crossing state, so it crosses batches as well.
        self.lemma_dropped = False
        self.portion_context = None  # (portion Ref, word, lemma words, line)
        self.history_restored = False  # (line, end)
        self.history_stopped = False

    def state(self, book_key, batch_start: int, batch, shard_sha256: str) -> dict:
        """The whole cross-batch state, as normalized ref strings.

        A batch's output depends on this and nothing else, so writing it beside the
        shard makes a recycled worker resume with byte-identical history instead of
        replaying the book from its first batch.  It carries the identity of the
        exact shard it followed, because history adopted for the wrong batch would
        change the output silently - the one failure this checkpoint must not have.
        """
        return {
            "schema": self.IBID_STATE_SCHEMA,
            "book": [book_key.source_name, book_key.canonical_he_title],
            "batch_start": int(batch_start),
            # The start alone does not say which lines the batch held: a batch whose
            # last lines yield no link writes the same shard bytes as a shorter one
            # starting there, and adopting its state would carry lines into the next
            # batch's history that it never saw.
            "batch_extent": [len(batch), int(batch[-1][0])],
            "shard_sha256": shard_sha256,
            "resolved_refs": [ref.normal() for ref in self.resolved_refs],
            "last_emitted_ref": (
                None if self.last_emitted_ref is None else self.last_emitted_ref.normal()
            ),
            "previous_citation": None if self.previous_citation is None else {
                "line": self.previous_citation[0], "end": self.previous_citation[1],
                "failed": self.previous_citation[2],
                "refs": [ref.normal() for ref in self.previous_citation[3]],
                "trusted_ref": (None if self.previous_citation[4] is None
                                else self.previous_citation[4].normal()),
            },
            "recovered_citation": (
                None if self.recovered_citation is None else self.recovered_citation.normal()
            ),
            "lemma_dropped": bool(self.lemma_dropped),
            "portion_context": None if self.portion_context is None else {
                "ref": self.portion_context[0].normal(), "word": self.portion_context[1],
                "lemma_words": list(self.portion_context[2]), "line": int(self.portion_context[3]),
            },
            "history_restored": (None if self.history_restored is False
                                 else [int(self.history_restored[0]), int(self.history_restored[1])]),
            "history_stopped": bool(self.history_stopped),
        }

    def restore_state(self, state, ref_factory, book_key, batch_start, batch, shard_sha256) -> None:
        """Adopt a state() written for this exact shard; raise if it is unusable.

        Refusing loudly is the point: the caller then recomputes that batch (and
        every later one) rather than continuing with a silently different history.
        Nothing is assigned until every field has been rebuilt, so a rejected state
        can never leave half of one batch's history next to half of another's.
        """
        if ref_factory is None:
            raise RuntimeError("ibid history requires a Ref factory")
        if not isinstance(state, dict) or state.get("schema") != self.IBID_STATE_SCHEMA:
            raise RuntimeError("unrecognized ibid checkpoint state")
        if "previous_citation" not in state:
            raise RuntimeError("missing preceding citation state")
        recovered = state.get("recovered_citation", 0)
        if recovered is not None and not isinstance(recovered, str):
            raise RuntimeError("malformed recovered citation state")
        if state.get("book") != [book_key.source_name, book_key.canonical_he_title]:
            raise RuntimeError("ibid checkpoint state belongs to a different book")
        if state.get("batch_start") != int(batch_start):
            raise RuntimeError("ibid checkpoint state belongs to a different batch")
        if state.get("batch_extent") != [len(batch), int(batch[-1][0])]:
            raise RuntimeError("ibid checkpoint state covers a different span of lines")
        if state.get("shard_sha256") != shard_sha256:
            raise RuntimeError("ibid checkpoint state does not match its shard")
        refs = state.get("resolved_refs")
        last = state.get("last_emitted_ref")
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            raise RuntimeError("malformed ibid checkpoint refs")
        if last is not None and not isinstance(last, str):
            raise RuntimeError("malformed ibid checkpoint antecedent")
        resolved = tuple(ref_factory(normal) for normal in refs)
        emitted = None if last is None else ref_factory(last)
        previous = state.get("previous_citation")
        if previous is not None:
            if (not isinstance(previous, dict)
                    or set(previous) != {"line", "end", "failed", "refs", "trusted_ref"}
                    or type(previous["line"]) is not int or previous["line"] < 0
                    or type(previous["end"]) is not int or previous["end"] < 0
                    or type(previous["failed"]) is not bool
                    or not isinstance(previous["refs"], list)
                    or not all(isinstance(r, str) for r in previous["refs"])
                    or (previous["trusted_ref"] is not None
                        and not isinstance(previous["trusted_ref"], str))):
                raise RuntimeError("malformed preceding citation state")
            previous = (previous["line"], previous["end"], previous["failed"],
                        tuple(ref_factory(r) for r in previous["refs"]),
                        None if previous["trusted_ref"] is None else ref_factory(previous["trusted_ref"]))
        recovered = None if recovered is None else ref_factory(recovered)
        lemma_dropped = state.get("lemma_dropped")
        history_stopped = state.get("history_stopped")
        if type(lemma_dropped) is not bool or type(history_stopped) is not bool:
            raise RuntimeError("malformed portion lemma state")
        if "portion_context" not in state or "history_restored" not in state:
            raise RuntimeError("missing portion lemma state")
        portion = state["portion_context"]
        if portion is not None:
            if (not isinstance(portion, dict)
                    or set(portion) != {"ref", "word", "lemma_words", "line"}
                    or not isinstance(portion["ref"], str) or not isinstance(portion["word"], str)
                    or not isinstance(portion["lemma_words"], list)
                    or not all(isinstance(w, str) for w in portion["lemma_words"])
                    or type(portion["line"]) is not int or portion["line"] < 0):
                raise RuntimeError("malformed portion context state")
            portion = (ref_factory(portion["ref"]), portion["word"], tuple(portion["lemma_words"]),
                       portion["line"])
        restored = state["history_restored"]
        if restored is None:
            restored = False
        elif (not isinstance(restored, list) or len(restored) != 2
              or not all(type(v) is int and v >= 0 for v in restored)):
            raise RuntimeError("malformed restored history state")
        else:
            restored = (restored[0], restored[1])
        self.resolved_refs = resolved
        self.last_emitted_ref = emitted
        self.previous_citation = previous
        self.recovered_citation = recovered
        self.lemma_dropped = lemma_dropped
        self.portion_context = portion
        self.history_restored = restored
        self.history_stopped = history_stopped
        self.initialized = True

    @staticmethod
    def _resolver(linker):
        resolver = getattr(linker, "_ref_resolver", None)
        history = getattr(resolver, "_ibid_history", None)
        if resolver is None or history is None or not callable(
            getattr(resolver, "reset_ibid_history", None)
        ):
            raise RuntimeError(
                "pinned Sefaria linker does not expose the ibid-history contract"
            )
        return resolver

    def _restore(self, resolver):
        resolver.reset_ibid_history()
        for ref in self.resolved_refs:
            resolver._ibid_history.last_refs = ref

    def resolve(self, linker, invoke):
        """Run one bulk call while retaining only its initial ibid history reset."""
        resolver = self._resolver(linker)
        original_reset = resolver.reset_ibid_history
        if self.initialized:
            self._restore(resolver)
            skipped_initial_reset = False

            def reset_ibid_history():
                nonlocal skipped_initial_reset
                if not skipped_initial_reset:
                    skipped_initial_reset = True
                    return
                original_reset()

            resolver.reset_ibid_history = reset_ibid_history
        try:
            docs = invoke()
        finally:
            resolver.reset_ibid_history = original_reset
        self.initialized = True
        self.resolved_refs = tuple(resolver._ibid_history.last_refs)
        return docs


_DOTTED_NUMBER_RE = re.compile(r"[א-ת]{1,3}(?:['׳]|[\"״][א-ת])?\.")


def dotted_numbered_trim(raw):
    """``raw`` without the period printed after its Hebrew numerals, or None.

    "(במדבר ה. כ.)" prints a verse address with periods. The NER keeps the
    period in a number ("כ."), so the resolver reads it like a Talmud amud and
    an otherwise exact Tanakh address fails. Only titles followed by exactly a
    chapter and a verse qualify; no other part type, title after a number or
    punctuation inside a number is rewritten. A lone dotted number stays out:
    "בזוהר (עי' בראשית מד.)" is Zohar folio 44a, not Genesis 44.
    """
    parts = list(getattr(raw, "raw_ref_parts", None) or ())
    types = [getattr(getattr(part, "type", None), "name", None) for part in parts]
    if "NUMBERED" not in types:
        return None
    first = types.index("NUMBERED")
    if (first == 0 or any(t != "NAMED" for t in types[:first])
            or any(t != "NUMBERED" for t in types[first:]) or len(types) - first != 2):
        return None
    start, end = raw.span.range
    text = raw.span.text
    # Part spans are offsets into the citation's own span.
    ranges = [part.span.range for part in parts]
    # "(מלכים א. יג.)" is Hilkhot Melakhim 1:13 and "(שמואל א. יא.)" Samuel 1:11:
    # a period after a title's last letter makes that letter a number.
    if any(text[b:b + 1] == "." or part.text.endswith(".")
           for part, kind, (_a, b) in zip(parts, types, ranges) if kind == "NAMED"):
        return None
    # Every letter after the title must be one of the numbers: in "(ח. ב.)"
    # with a part only for "ח." the verse was left out, so Sefaria's reading
    # would not be the comma form's.
    title_end = ranges[first - 1][1]
    outside = list(text[title_end:])
    for a, b in ranges[first:]:
        outside[a - title_end:b - title_end] = " " * (b - a)
    if re.search(r"[א-ת]", "".join(outside)):
        return None
    ends = [b - 1 if kind == "NUMBERED" and _DOTTED_NUMBER_RE.fullmatch(part.text) else b
            for part, kind, (_a, b) in zip(parts, types, ranges)]
    if ends == [b for _a, b in ranges]:
        return None
    # Drop the period from the citation too when it is its last character, so
    # the anchor is the one "(במדבר ה, כ)" gets.
    last = ranges[-1][1]
    new_end = start + ends[-1] if last == end - start and ends[-1] < last else end
    from sefaria.model.linker.ref_part import RawRef

    span = raw.span.doc.subspan(slice(start, new_end))
    trimmed = [part.clone(span=span.subspan(slice(a, part_end)))
               for part, (a, _b), part_end in zip(parts, ranges, ends)]
    return RawRef(span, raw.lang, trimmed)


def _is_chapter_verse_tanakh(ref) -> bool:
    """A Tanakh book or a commentary on it, addressed by chapter and verse.

    Commentaries such as Haamek Davar number their verses as plain integers;
    no Tanakh-category text has a Talmud (daf/amud) address.
    """
    node = getattr(ref, "index_node", None)
    names = list(getattr(node, "sectionNames", None) or ())[:2]
    address_types = list(getattr(node, "addressTypes", None) or ())
    return (_top_category(getattr(ref, "index", None)) == "Tanakh"
            and names in (["Chapter", "Verse"], ["Chapter", "Passuk"])
            and not {"Talmud", "Folio", "Amud"} & set(address_types))


_TORAH_BOOKS = frozenset(("Genesis", "Exodus", "Leviticus", "Numbers", "Deuteronomy"))
# "עה"ת", "על התורה", "בחומש", "בפירושו לתורה", "בפי' התורה": a commentator's
# work on the Torah, printed between its name and the address.
_TORAH_QUALIFIER_RE = re.compile(
    r"""(?<![א-ת"״'׳])(?:ו?ב?(?:פירושו|פירוש|פי['׳])\s+)?"""
    r"""(?:(?:על\s+)?התורה|לתורה|עה["״]ת|ב?חומש)(?![א-ת"״'׳])""")


def torah_qualifier_strip(raw):
    """``raw`` without the "on the Torah" words before its Torah book, or None.

    "רש"י עה"ת (במדבר ה, יג)" and "הרמב"ן בחומש (ויקרא ב, ב)" name Rashi's and
    Ramban's commentaries, as "רש"י (במדבר ה, יג)" does; the extra words only
    stop the resolver matching the commentator with the book. The NER puts
    them in a part of their own or inside the commentator's or the book's
    part. Only titles followed by a chapter and a verse qualify, and the words
    must stand directly before the book's name.
    """
    parts = list(getattr(raw, "raw_ref_parts", None) or ())
    types = [getattr(getattr(part, "type", None), "name", None) for part in parts]
    if "NUMBERED" not in types:
        return None
    first = types.index("NUMBERED")
    if (first == 0 or any(t != "NAMED" for t in types[:first])
            or any(t != "NUMBERED" for t in types[first:]) or len(types) - first != 2):
        return None
    text = raw.span.text
    titles, qualifiers = [], []  # character ranges in the citation's span
    for part in parts[:first]:
        a, b = part.span.range
        cursor = a
        for match in _TORAH_QUALIFIER_RE.finditer(text, a, b):
            qualifiers.append((match.start(), match.end()))
            titles.append((cursor, match.start()))
            cursor = match.end()
        titles.append((cursor, b))
    if len(qualifiers) != 1:
        return None
    # Each remaining title is its text without surrounding blanks or brackets.
    kept = []
    for a, b in titles:
        while a < b and text[a] in " \t([":
            a += 1
        while b > a and text[b - 1] in " \t)]":
            b -= 1
        if re.search(r"[א-ת]", text[a:b]):
            kept.append((a, b))
    if (len(kept) < 2 or kept[-1][0] < qualifiers[0][1]
            or any(a >= qualifiers[0][1] for a, _ in kept[:-1])):
        # The book must be the only title after the words, and the commentator
        # must be printed before them: in "ורש"י עה"ת (בראשית ז, כב)" the NER
        # left "רש"י" outside, and the verse alone is not what "רש"י (...)" reads.
        return None
    if not re.fullmatch(r"[\s(\[]*", text[qualifiers[0][1]:kept[-1][0]]):
        return None
    from sefaria.model.linker.ref_part import RawRef

    start, end = raw.span.range
    offset = kept[0][0]  # a bracket opening the citation's span
    span = raw.span.doc.subspan(slice(start + offset, end))
    named = parts[0]
    trimmed = [named.clone(span=span.subspan(slice(a - offset, b - offset))) for a, b in kept]
    trimmed += [part.clone(span=span.subspan(slice(part.span.range[0] - offset, part.span.range[1] - offset)))
                for part in parts[first:]]
    return RawRef(span, raw.lang, trimmed)


def _torah_commentary(ref) -> bool:
    """A commentary indexed on one of the five books of the Torah."""
    index = getattr(ref, "index", None)
    bases = list(getattr(index, "base_text_titles", None) or ())
    return (bool(getattr(index, "dependence", None)) and bool(bases)
            and set(bases) <= _TORAH_BOOKS)


def _rewritten_tanakh_address(raw):
    """(rewritten citation, whether "on the Torah" words were dropped), or None."""
    stripped = torah_qualifier_strip(raw)
    current = stripped or raw
    current = dotted_numbered_trim(current) or current
    return None if current is raw else (current, stripped is not None)


def _printed_section_values(text: str, chapter: bool) -> set:
    """The numbers a printed chapter or verse token can mean.

    "פרק כא" and "פסוק ט" name their section; a chapter may also carry the
    bare "פ" of "פרק" ("פ"א" is chapter 1, or 81). A verse token is otherwise
    read only as a plain numeral: "פט"ו" is "פסוק ט"ו", which must never be
    traded for a chapter.
    """
    plain = _NIQQUD_RE.sub("", _plain_quotes(text)).strip()
    named = re.fullmatch(r"(?P<word>פרק|פ['׳]|פסוק|פס['׳])\s+(?P<number>\S+)", plain)
    if named is not None:
        word = named["word"].replace("׳", "'")
        if word not in (("פרק", "פ'") if chapter else ("פסוק", "פס'")):
            return set()
        plain = named["number"]
    letters = re.sub(r"[^א-ת]", "", plain)
    values = {_numeral(letters)} if _is_canonical_numeral(letters) else set()
    if chapter and named is None and letters.startswith("פ") and _is_canonical_numeral(letters[1:]):
        values.add(_numeral(letters[1:]))
    return values


def _accepts_rewritten(retry, qualified, raw=None) -> bool:
    """The rewritten citation reads only as an explicit chapter/verse Tanakh address.

    Without its "on the Torah" words a commentator's citation must read as that
    commentator's work on that Torah book, with text at the verse. Every reading
    keeps the printed order: the first number is its chapter and the second its
    verse, so "(דברים י"ט פט"ו)" is never read as 15:19.
    """
    if retry is None or retry.resolution_failed:
        return False
    readings = retry.resolved_raw_refs if retry.is_ambiguous else [retry]
    if not readings or not all(
            reading.ref is not None and getattr(reading, "context_type", None) is None
            and _is_chapter_verse_tanakh(reading.ref) for reading in readings):
        return False
    raw = raw if raw is not None else getattr(retry, "raw_entity", None)
    numbers = [part.text for part in getattr(raw, "raw_ref_parts", None) or ()
               if getattr(getattr(part, "type", None), "name", None) == "NUMBERED"]
    if len(numbers) != 2:
        return False
    chapters = _printed_section_values(numbers[0], True)
    verses = _printed_section_values(numbers[1], False)
    if not all(len(reading.ref.sections) >= 2 and reading.ref.sections[0] in chapters
               and reading.ref.sections[1] in verses for reading in readings):
        return False
    if not qualified:
        return True
    return all(_torah_commentary(reading.ref) and target_has_text(reading.ref) for reading in readings)


def _split_torah_commentary(first, second):
    """"רש"י בפירושו על התורה" + "(ויקרא יא, מג)" as one citation, or None.

    The NER sometimes ends a citation at the "on the Torah" words and starts
    another at the parenthesized address. Join them only when nothing but
    blanks or an opening bracket separates the two.
    """
    a_parts = list(getattr(first, "raw_ref_parts", None) or ())
    b_parts = list(getattr(second, "raw_ref_parts", None) or ())
    if (not a_parts or any(part.type.name != "NAMED" for part in a_parts)
            or [part.type.name for part in b_parts] != ["NAMED", "NUMBERED", "NUMBERED"]
            or first.span.doc is not second.span.doc):
        return None
    a_start, a_end = first.span.range
    b_start, b_end = second.span.range
    words = _TORAH_QUALIFIER_RE.search(first.span.text)
    if (words is None or first.span.text[words.end():].strip()
            or not re.fullmatch(r"[\s(\[]*", first.span.doc.text[a_end:b_start])):
        return None
    from sefaria.model.linker.ref_part import RawRef

    span = first.span.doc.subspan(slice(a_start, b_end))
    parts = [part.clone(span=span.subspan(slice(part.span.range[0], part.span.range[1])))
             for part in a_parts]
    parts += [part.clone(span=span.subspan(slice(part.span.range[0] + b_start - a_start,
                                                  part.span.range[1] + b_start - a_start)))
              for part in b_parts]
    return RawRef(span, first.lang, parts)


@contextmanager
def dotted_tanakh_addresses(linker):
    """Resolve "(במדבר ה. כ.)" and "רש"י עה"ת (במדבר ה, כ)" as their plain forms.

    Only a citation Sefaria failed is retried, inside the same bulk call, so its
    ibid history, book context and every later guard see the plain form. The
    retry counts only when every reading is a chapter/verse Tanakh address whose
    title is printed: "(שבת כ. ג.)" stays a failed Talmud amud, and neither
    "(במדבר רבה ה. כ.)" nor a title taken from context is rewritten. Without
    "עה"ת"/"בחומש"/"על התורה" a commentator's citation must name his work on
    that Torah book with text at the verse (see :func:`_accepts_rewritten`).
    """
    resolver = getattr(linker, "_ref_resolver", None)
    original = getattr(resolver, "resolve_raw_ref", None)
    original_bulk = getattr(resolver, "bulk_resolve", None)
    original_update = getattr(resolver, "_update_ibid_history", None)
    if original is None or original_bulk is None:
        yield
        return
    # Readings completed by dropping "עה"ת"/"בחומש"/"על התורה", by identity.
    qualified = {}

    def resolve_raw_ref(book_context_ref, raw_ref):
        resolved = original(book_context_ref, raw_ref)
        if resolved is not None and not resolved.resolution_failed:
            return resolved
        rewritten = _rewritten_tanakh_address(raw_ref)
        if rewritten is None:
            return resolved
        retry = original(book_context_ref, rewritten[0])
        if not _accepts_rewritten(retry, rewritten[1], rewritten[0]):
            return resolved
        if rewritten[1]:
            qualified[id(retry)] = retry
        return retry

    def update_ibid_history(raw_ref, resolved_ref):
        # A commentary completed from its "on the Torah" words leaves Sefaria's
        # "שם" history as main's failed citation did (reset): it must not become
        # the reference point that makes a later "(שם ב, ד)" ambiguous with the
        # citations before it, nor keep those older citations alive.
        if resolved_ref is not None and qualified.pop(id(resolved_ref), None) is resolved_ref:
            return original_update(raw_ref, None)
        return original_update(raw_ref, resolved_ref)

    def bulk_resolve(raw_refs, book_context_ref=None, *args, **kwargs):
        raw_refs = list(raw_refs)
        pairs = {}
        for i in range(len(raw_refs) - 1):
            pair = _split_torah_commentary(raw_refs[i], raw_refs[i + 1])
            if pair is not None and torah_qualifier_strip(pair) is not None:
                pairs[i] = pair
        if not pairs:
            return original_bulk(raw_refs, book_context_ref, *args, **kwargs)
        # Resolve in order, in the same calls Sefaria would make: a joined pair
        # is tried at its own position, with this book's context and the ibid
        # history its predecessors left, so the trial is the real resolution.
        # Only the first call may reset that history.
        reset = kwargs.pop("reset_ibids", args[1] if len(args) > 1 else True)
        args = args[:1]

        def run(chunk, first):
            return original_bulk(chunk, book_context_ref, *args, reset_ibids=reset and first, **kwargs)

        resolved, chunk, first, i = [], [], True, 0
        while i < len(raw_refs):
            pair = pairs.get(i)
            if pair is not None:
                resolved += run(chunk, first)
                chunk, first = [], False
                # Joined only for the commentary itself: otherwise both citations
                # resolve separately, the address keeping main's verse reading.
                trial = resolve_raw_ref(book_context_ref, pair)
                qualified.pop(id(trial), None)
                if _accepts_rewritten(trial, True, torah_qualifier_strip(pair)):
                    # A fresh copy: the trial may have set its parts to match.
                    resolved += run([_split_torah_commentary(raw_refs[i], raw_refs[i + 1])], False)
                    if original_update is not None:
                        # Main resolved the address alone right after the failed
                        # words: its reading is the "שם" history main had.
                        address = raw_refs[i + 1]
                        original_update(address, resolve_raw_ref(book_context_ref, address))
                    i += 2
                    continue
            chunk.append(raw_refs[i])
            i += 1
        return resolved + run(chunk, first)

    wrappers = {"resolve_raw_ref": (resolve_raw_ref, original), "bulk_resolve": (bulk_resolve, original_bulk)}
    if original_update is not None:
        wrappers["_update_ibid_history"] = (update_ibid_history, original_update)
    shadowed = {name: name in vars(resolver) for name in wrappers}
    for name, (wrapper, _original) in wrappers.items():
        setattr(resolver, name, wrapper)
    try:
        yield
    finally:
        qualified.clear()
        for name, (_wrapper, value) in wrappers.items():
            if shadowed[name]:
                setattr(resolver, name, value)
            else:
                delattr(resolver, name)


def process_book(
    linker, bk, lines, skipped_log, heartbeat, precomputed=None,
    context_ref_factory=None,
):
    """Link one book's lines into a list of LinkRecord (unambiguous only).

    Calls heartbeat() once per batch so a long book keeps its claim fresh and is
    never falsely stolen by another worker mid-processing.
    """
    records: list[LinkRecord] = []
    words = 0
    ibid_context = IbidContext() if requires_book_context(lines) else None
    positions = talmud_positions(bk, lines, context_ref_factory)
    labels = recurring_heading_labels(lines)
    headings = heading_line_indices(lines)
    for batch_start, batch in transport_batches(lines):
        heartbeat()
        batch_records, batch_words = process_batch(
            linker, bk, batch, skipped_log, batch_start=batch_start, precomputed=precomputed,
            context_ref_factory=context_ref_factory, ibid_context=ibid_context,
            talmud_positions=positions, heading_labels=labels, heading_lines=headings,
        )
        records.extend(batch_records)
        words += batch_words
    return records, words


def _commentary_range_contains(normal, segment, ref_factory):
    """Whether an emitted target of the same commentary (amud/daf/range) holds ``segment``."""
    try:
        container = ref_factory(normal)
    except Exception:
        return False
    if (getattr(container.index, 'title', None) != segment.index.title or not container.sections
            or len(segment.sections) < len(container.sections)):
        return False
    size = len(container.sections)
    return list(container.sections) <= list(segment.sections)[:size] <= list(container.toSections)[:size]


class _CommentaryDhRetry:
    """A failed citation offered again to commentary_dh_citation after its ordinary pass."""

    def __init__(self, citation):
        self.citation = citation


def _with_commentary_dh_retry(citations, content):
    has_dh = 'ד"ה' in content or 'ד״ה' in content
    for citation in citations:
        yield citation
        if (has_dh and getattr(citation, "resolution_failed", False)
                and not getattr(citation, "text_rebuilt", False)
                and has_raw_part_type(citation, "NAMED")):
            yield _CommentaryDhRetry(citation)


def process_batch(
    linker, bk, batch, skipped_log, *, batch_start=0, precomputed=None,
    context_ref_factory=None, metrics=None, ibid_context=None, talmud_positions=None,
    heading_labels=None, heading_lines=None,
):
    """Link one transport batch, optionally continuing a book's ibid history.

    ``talmud_positions`` (from :func:`talmud_positions`) places lines whose own
    context Sefaria cannot parse, for relative-citation recovery only.
    ``heading_labels`` (from :func:`recurring_heading_labels`) names the work a
    line quotes, for recovered Tanakh citations and bare portion labels only.
    ``heading_lines`` (from :func:`heading_line_indices`, over the whole book) are
    the <hN> rows: transport batches never carry them, yet no "שם" reaches back
    across one. Production callers must pass it; without it only the headings
    inside ``batch`` are seen (direct calls in tests).
    """
    started = time.perf_counter()
    cpu_started = time.process_time()
    words = sum(len(content.split()) for _, content, _ in batch)
    context_objects = []
    for _line_index, _content, context_ref in batch:
        try:
            context_objects.append(
                context_ref_factory(context_ref) if context_ref_factory and context_ref else None
            )
        except Exception:
            # Non-Sefaria books may have titles that Ref cannot parse. They still
            # link context-free; relative citations fail closed below.
            context_objects.append(None)
    context_done = time.perf_counter()
    def resolve(invoke):
        with dotted_tanakh_addresses(linker):
            if ibid_context is None:
                return invoke()
            return ibid_context.resolve(linker, invoke)

    try:
        if precomputed is not None:
            docs = resolve(lambda: precomputed.resolve_batch(
                linker, bk, batch, batch_start, book_context_refs=context_objects,
                metrics=metrics,
            ))
        else:
            docs = resolve(lambda: linker.bulk_link(
                [content for _, content, _ in batch],
                book_context_refs=context_objects,
                type_filter="citation", with_failures=True,
            ))
        if len(docs) != len(batch):  # a short reply would silently drop tail lines
            raise RuntimeError(f"bulk_link returned {len(docs)} docs for {len(batch)} lines")
    except Exception:
        if precomputed is None and not ner_alive():
            raise
        # Batch failed but NER is alive: replay line-by-line to pinpoint the broken
        # line, then FAIL the book on it (logged first, for diagnosis). A swallowed
        # line would silently drop all its citations while the book counts as linked
        # and the baseline advances past it — the bootstrap lost 216 lines this way.
        docs = []
        for batch_offset, (li, content, _context_ref) in enumerate(batch):
            try:
                if precomputed is not None:
                    # A replay failure is a corrupt/mismatched handoff or resolver bug.
                    # Re-batching would destroy the exact context boundary in the
                    # signed contract, so fail the book rather than guessing.
                    raise
                docs.append(resolve(lambda: linker.bulk_link(
                    [content],
                    book_context_refs=[context_objects[batch_offset]],
                    type_filter="citation", with_failures=True,
                )[0]))
            except Exception as le:
                skipped_log(f"{bk.source_name}\t{bk.canonical_he_title}\t{li}\t{type(le).__name__}: {le}")
                raise RuntimeError(
                    f"line {li} failed to link: {type(le).__name__}: {le}") from le

    resolve_done = time.perf_counter()
    records: list[LinkRecord] = []
    # Prefer the preceding emitted target for a remaining ambiguous "שם".  Unlike
    # Sefaria's resolver history this deliberately excludes records we reject.
    last_ref = ibid_context.last_emitted_ref if ibid_context is not None else None
    # (line, end, failed, candidates, trusted target) across transport boundaries.
    previous = ibid_context.previous_citation if ibid_context is not None else None
    # The preceding citation's verse when this linker, not Sefaria, resolved it.
    recovered_citation = getattr(ibid_context, "recovered_citation", None)
    # (line, end) of an anchor extended over the lone verse number Sefaria split off
    # "(שמ"א ט, כ)": that number is part of the citation already linked, not one of its own.
    covered = None
    # (line, work, corrected work): a quotation proved that this line's "שם"/untitled
    # address belongs to another work than Sefaria's history; the NEXT citation of the
    # same line inherits that correction only when it is also untitled, resolved from
    # that history, and itself emitted (see quote_sibling_ref). Every other citation,
    # whatever path resolves or drops it, ends the chain.
    quote_rebase = None
    # A line opened with a bare portion word we dropped ("מקץ - ..."), and no citation
    # has been emitted since: a bare "(שם)" now means that lemma's verse.
    # These four, like the history above, continue across transport batches through
    # ibid_context (and its checkpoint), so a book's links never depend on where its
    # batches happen to be cut.
    lemma_dropped = getattr(ibid_context, "lemma_dropped", False)
    # (portion ref, word, lemma words, line) of the last bare portion word dropped, until
    # a citation is emitted or a heading starts a new source: a following "(שם ...)" may
    # still continue its book (see portion_ibid_ref).
    portion_context = getattr(ibid_context, "portion_context", None)
    # (line, end) of a dropped non-citation over which the "שם" history was restored,
    # while nothing has been emitted since: a printed address no citation placed ends it,
    # on that line or on any line after it (history_stopped).
    history_restored = getattr(ibid_context, "history_restored", False)
    history_stopped = getattr(ibid_context, "history_stopped", False)
    headings = sorted(set(heading_lines or ()).union(
        li for li, content, _ in batch if _BP_HEADING_LINE_RE.match(content or "")))
    for (line_index, content, context_ref), context_object, doc in zip(batch, context_objects, docs):
        # The last <hN> line at or before this one: a "שם" never reaches back across it.
        at = bisect.bisect_right(headings, line_index) - 1
        heading_line = headings[at] if at >= 0 else None
        if portion_context is not None and heading_line is not None and heading_line > portion_context[3]:
            portion_context = None
        # Digest the exact content the offsets index, so the build can drop this line's
        # links if the source book changed before Phase-2 applies them (cross-cycle drift).
        src_hash = content_hash(content)
        if bk.source_name == "Sefaria":
            # Only Sefaria's Bavli commentaries: in KSK compilations and books
            # placed by headings (e.g. Chavruta) a bracket often cites another
            # rishon or the book's own note. Offsets/hash stay the original's.
            content = bracketed_relative_as_parenthesized(content)
        # spaCy spans are Python code-point offsets; the Kotlin consumer indexes the
        # SAME content string in UTF-16 units. They diverge only past a non-BMP char
        # (each adds one extra UTF-16 unit) — convert exactly, on the rare lines only.
        has_non_bmp = any(ord(c) > 0xFFFF for c in content)
        # code point -> UTF-16 offset, built once per line (never a prefix rescan per record)
        u16_at = list(itertools.accumulate((2 if ord(c) > 0xFFFF else 1 for c in content),
                                           initial=0)) if has_non_bmp else None
        marker_end = leading_hebrew_numeral_marker_end(content)
        relative_source = context_object if bk.source_name == "Sefaria" else None
        base_source = bool(_bavli_tractate_itself(getattr(relative_source, 'index', None)))
        targum_leads = None  # lazily scan this line once, shared by its Torah citations
        emitted = {}  # id(citation) -> (index in records, code-point end) of its first record
        line_first_record = len(records)
        citations = list(recoverable_citations(linker, doc.resolved_refs, content, relative_source,
                                               context_ref_factory))
        citation_starts = sorted(rr.raw_entity.span.range[0] for rr in citations)
        for rr in _with_commentary_dh_retry(citations, content):
            dh_retry = None
            if isinstance(rr, _CommentaryDhRetry):
                rr = rr.citation
                dh_retry = True
            try:
                if dh_retry:
                    # Only after the ordinary paths dropped the failed citation, or
                    # linked just its address before a separate "<writer> ד"ה" part.
                    dh_retry = commentary_dh_citation(content, *rr.raw_entity.span.range, context_ref_factory)
                    if dh_retry is not None and id(rr) in emitted:
                        at, emitted_end = emitted[id(rr)]
                        tail = dh_retry[3]
                        prior = records[at]
                        if (tail is None and dh_retry[1] < emitted_end < dh_retry[2]
                                and prior.relative_direction is None
                                and _commentary_range_contains(prior.target_ref, dh_retry[0], context_ref_factory)
                                and re.match(r'[\s)\],]*ב?ד["״]ה', _QUOTE_HTML_TAG_RE.sub('', content[emitted_end:]))):
                            # "להדיא ברש"י בבא מציעא (ק"ב, א) ד"ה קרי כאן": the address was read
                            # without its leading word as the commentary's amud; its own DH,
                            # right after it, narrows that record to the segment (display only).
                            new_end = dh_retry[2]
                            if has_non_bmp:
                                new_end = u16_at[new_end]
                            records[at] = dataclasses.replace(
                                prior, target_ref=dh_retry[0].normal(), end=max(prior.end, new_end))
                            continue
                        if tail is None or tail < emitted_end or tail >= dh_retry[2]:
                            continue
                        if (prior.relative_direction is None and _commentary_range_contains(
                                prior.target_ref, dh_retry[0], context_ref_factory)):
                            # "(דף י"ח ע"א) בתוס' ד"ה X" already linked that Tosafot amud:
                            # narrow the same record to the DH segment (display only; its
                            # ibid history is unchanged) instead of a second link.
                            new_end = prior.end
                            if re.fullmatch(r'[\s)\],]*', _QUOTE_HTML_TAG_RE.sub('', content[emitted_end:tail])):
                                new_end = dh_retry[2]
                                if has_non_bmp:
                                    new_end = u16_at[new_end]
                            records[at] = dataclasses.replace(
                                prior, target_ref=dh_retry[0].normal(), end=max(prior.end, new_end))
                            continue
                        dh_retry = (dh_retry[0], tail, dh_retry[2], tail)
                    if dh_retry is None:
                        continue
                if (covered is not None and covered[0] == line_index
                        and rr.raw_entity.span.range[0] < covered[1]):
                    continue  # its "שם" history is the extended citation's
                # A quotation's correction of the history's work is consumed here: only
                # an emitted, untitled, history-resolved citation passes it on (below).
                inherited_rebase = None
                if dh_retry is None:
                    if quote_rebase is not None and quote_rebase[0] == line_index:
                        inherited_rebase = quote_rebase
                    quote_rebase = None
                passed_rebase = None
                # Failures are fetched only for recovery from the text; they must not
                # reset the "שם" antecedent.
                failed = getattr(rr, "resolution_failed", False)
                text_rebuilt = getattr(rr, "text_rebuilt", False)
                relative = has_raw_part_type(rr, "RELATIVE") and not avodah_zarah_misread_relative(
                    rr, content, heading_labels.get(line_index) if heading_labels else None)
                if (history_restored is not False and dh_retry is None and has_raw_part_type(rr, "IBID")
                        and (history_stopped or _BP_UNPLACED_DAF_RE.search(_fp_plain(
                            content[history_restored[1]:rr.raw_entity.span.range[0]]
                            if history_restored[0] == line_index else content[:rr.raw_entity.span.range[0]])))):
                    # ספר התשב"ץ 972: "(כ"ב ע"ב) ... (תניא) [תנן] התם (ק"ד ע"ב) ... (שם ק"ה ע"ב)":
                    # the restored history reaches no further than a printed address no
                    # citation placed; this "שם" is that unknown tractate, not Ketubot.
                    last_ref, previous, recovered_citation, history_restored = None, None, None, False
                    history_stopped = False
                ref = None if failed else _pick_ref(rr, last_ref)
                if ref is not None and recovered_citation is not None and not continues_recovered_citation(
                        rr, ref, recovered_citation):
                    ref = None  # Sefaria's "שם" continued an older citation than the recovered one
                # Restored when the "citation" proves to be no citation at all (an
                # emendation's old reading, a bare word spelling a portion's name).
                history_before = (last_ref, previous, recovered_citation)
                portion_continued = None
                if portion_context is not None and dh_retry is None and not failed:
                    portion_continued = portion_ibid_ref(rr, *portion_context[:3])
                    if portion_continued is not None:
                        ref = portion_continued
                if (portion_continued is None and lemma_dropped and dh_retry is None
                        and rr.raw_entity.raw_ref_parts
                        and all(part.type.name == 'IBID' for part in rr.raw_entity.raw_ref_parts)):
                    continue  # "מקץ - ... (שם)": the lemma's own verse, which nothing printed names
                recovered_chain = recovered_citation
                if dh_retry is None:
                    recovered_citation = None
                alias_ref = None
                if ref is None and not failed and not text_rebuilt:
                    # "דבר'" is Deuteronomy, not "ד" + "בר'" (Otzaria/otzaria#6755).
                    ref = alias_ref = exact_alias_ref(rr, content, relative_source, context_ref_factory)
                if ref is None and not failed and not text_rebuilt and context_ref_factory is not None:
                    # "(ברכות ו, ב) כל אדם שיש בו יראת שמים": daf 6b, not Mishnah 6:2.
                    ref = quoted_bavli_reading(rr, content, citation_starts, relative_source,
                                               bk.canonical_he_title)
                original_ref = ref
                if not failed and (not text_rebuilt or getattr(rr, "resets_emitted_history", False)):
                    # A citation this book drops is not an antecedent for the next "שם".
                    last_ref = None
                start, end = rr.raw_entity.span.range
                misread_dropped = False
                if ref is not None and alias_ref is None and not text_rebuilt:
                    # "סק"ט" read as ק"ט: note 109 instead of 9 (otzaria#7642 QA).
                    misread = hundred_note_misread(ref, content[start:end], context_ref_factory, relative_source,
                                                   _QUOTE_HTML_TAG_RE.sub(" ", content[max(0, start - 40):start]),
                                                   sentence=_sentence_before(content, start))
                    if misread is False:
                        # Only a printed commentator's note may still place it (below).
                        ref = original_ref = None
                        misread_dropped = True
                    elif misread is not None:
                        ref = original_ref = misread
                if ref is not None and alias_ref is None and not text_rebuilt and not misread_dropped:
                    # "(ב"ק ד' מ"א)" read as Mishnah 4:1 is daf 41; "זבחים (י"א א', י"ג ב')"
                    # folded into Zevachim 17b prints no such amud (its members are split
                    # in recoverable_citations when they can be).
                    daf_reading = mishnah_daf_misread(rr, ref, content, start, end, context_ref_factory)
                    if daf_reading is False or (daf_reading is None
                                                and folded_daf_list(rr, ref, content, start, end)):
                        ref = original_ref = None
                        misread_dropped = True
                    elif daf_reading is not None:
                        ref = original_ref = daf_reading
                if alias_ref is not None:
                    end = alias_address_end(rr, content, alias_ref)  # "(שמ"א ט, כ)"
                    if end > rr.raw_entity.span.range[1]:
                        covered = (line_index, end)
                raw_end = end
                # A model span may stop at the numeral in "יד: ושם". Recover
                # the printed amud before checking a relative address, including
                # failed resolutions for which there is no Ref to narrow yet.
                if relative:
                    end = relative_address_end(content, start, end)
                # Sefaria's reading of the citation before this one, whatever we emit for it.
                prior_citation = previous
                preceding = None if previous is None else (
                    content[previous[1]:start] if previous[0] == line_index and previous[1] <= start
                    else "" if previous[0] == line_index else None,
                    previous[2], previous[3])
                antecedent = None if previous is None else previous[4]
                if portion_continued is not None:
                    antecedent = portion_context[0]  # the dropped portion's book, proven above
                if dh_retry is None:  # the retried citation's history is already recorded
                    previous = (line_index, end, failed, [] if failed else candidate_refs(rr), None)
                # A named commentary's own address that the resolver dropped or misread:
                # Yam shel Shelomoh perek/siman (its tractate is tagged NAMED), or a
                # Rashi/Tosafot DH on a printed daf (retried after the ordinary paths).
                named_work = dh_retry
                if named_work is None and has_raw_part_type(rr, "NAMED"):
                    named_work = yam_shel_shelomoh_ref(content, start, end, context_ref_factory)
                    if named_work is False:
                        continue  # Yam shel Shelomoh's own address with no linkable target
                sa_note = False
                if named_work is None:
                    # "(סימן שע"א בט"ז ס"ק ג')": a Taz/Shakh se'if katan (Otzaria/otzaria#7642).
                    # Its writer and numbers are printed (or its siman is the source's own):
                    # a "שם" in it is not Sefaria's history, which the ibid guards below check.
                    named_work = sa_commentator_note_ref(
                        content, start, end, relative_source, context_ref_factory, citation_starts)
                    if named_work is False:
                        continue  # "סקי"ג": note 13 or 113, and nothing chooses
                    sa_note = named_work is not None
                if misread_dropped and named_work is None:
                    continue
                if named_work is not None:
                    ref, start, end = named_work[:3]
                    relative = False
                    if end > rr.raw_entity.span.range[1]:
                        covered = (line_index, end)
                # "... בפרק ... (ו)גבי" can be an attached editorial note,
                # not daf 6. Guard every recovery path, including the ordinary
                # chapter-led resolver, rather than only explicit chapter splits.
                if ((original_ref is None or text_rebuilt)
                        and re.search(r'\([א-ת]$', content[start:end])
                        and re.match(r'\)[א-ת]', content[end:])
                        and any(_chapter_marker(word) for word in
                                _plain_quotes(_HTML_TAG_RE.sub(' ', content[start:end])).split())):
                    continue
                spelled = None
                regrouped = None
                regrouped_alias = False
                chapters = ()
                chapter_led = False
                own_daf = None
                contextual = None
                quoted_ibid = None
                code_commentary = None
                bounded_chapter = None
                named_commentary = None
                self_commentary = False
                self_commentary_ref = None
                ownership_fallback = False
                ownership_base_repaired = False
                own_ibid = False
                chapter_ibid = False
                supported_biblical = False
                local_target_ref = None
                commentary_relative = None
                source_relative = None if named_work is not None else explicit_own_relative_ref(
                    linker, rr, content, start, end, relative_source, context_ref_factory)
                preserves_own_history = (source_relative is not None and original_ref is not None
                    and not failed and not text_rebuilt
                    and original_ref.normal() == source_relative[0].normal())
                tanakh_relative = None
                if (source_relative is None and original_ref is None and not text_rebuilt
                        and named_work is None):
                    # A relative verse address in a commentary on Tanakh, proved by
                    # its own book, side and adjoining quotation; see tanakh_relative_ref.
                    inner = relative_parenthesis_span(content, start, end)
                    tanakh_relative = tanakh_relative_ref(
                        rr, content, *inner, relative_source, context_ref_factory)
                    if (tanakh_relative is not None and inner[0] != start
                            and names_another_work(content[start:inner[0]], context_ref_factory)):
                        tanakh_relative = None  # the address locates that work's words
                    if tanakh_relative is not None:
                        start, end = inner
                    source_relative = tanakh_relative
                if source_relative is not None:
                    ref, relative = source_relative[0], False
                elif named_work is None:
                    scoped = explicit_relative_address(content[start:end], relative_source, context_ref_factory)
                    strict_scope = relative_requires_scope_proof(relative_source, content[start:end])
                    if strict_scope and scoped is not None and any(
                            not _in_tractate(candidate, scoped[0].index.title) for candidate in candidate_refs(rr)):
                        continue
                    if strict_scope and scoped is not None and (ref is None or ref.index.title == scoped[0].index.title):
                        # A successful upstream base-text guess must pass the same
                        # work-identity proof as a failed/ambiguous recovery in
                        # the scopes audited for that guard. Other commentaries'
                        # established base targets retain their legacy validation.
                        continue
                if ref is None:
                    own_daf = parenthesized_rif_daf(
                        linker, rr, content, relative_source, context_ref_factory)
                    if own_daf is not None:
                        ref, relative = own_daf, False
                if ref is None and not failed:
                    own_daf = own_tractate_daf_ref(
                        rr, content, start, end, context_object, context_ref_factory,
                        preceding=preceding,
                        names_elsewhere=functools.partial(clause_names_elsewhere, linker))
                    if own_daf is not None:
                        ref, relative = own_daf, False
                if failed and source_relative is None and named_work is None:
                    regrouped = parenthesized_address(linker, rr, content, context_object)
                    if regrouped is None and relative:
                        regrouped = non_directional_relative_ref(linker, rr, context_object)
                        if regrouped is not None:
                            ref, (start, end) = regrouped
                    if regrouped is not None:
                        if len(regrouped) == 4:
                            ref, (start, end), chapters, regrouped_alias = regrouped
                        if end > rr.raw_entity.span.range[1]:
                            covered = (line_index, end)  # "לקמן (שמ"א ט, כ)"
                    else:
                        regrouped = chapter_led_citation(linker, rr, context_object)
                        if regrouped is not None:
                            ref, chapters = regrouped
                            chapter_led = True
                        else:
                            # "בפ"ק דשבת (קיח.) א"ר יוחנן ... כל המענג את השבת": a misnumbered
                            # chapter; the daf stands when the quotation proves it.
                            proven_daf = quote_proven_chapter_daf(
                                chapter_led_citation(linker, rr, context_object, True), rr, content,
                                next((at for at in citation_starts if at >= rr.raw_entity.span.range[1]), None))
                            if proven_daf is not None:
                                ref, regrouped = proven_daf, (proven_daf, ())
                    relative = relative and regrouped is None
                    if ref is None and not relative:
                        spelled = geresh_numeral_ref(content[start:end], context_ref_factory)
                        ref = spelled
                    if ref is None and not relative:
                        code_note = quote_code_commentary_ref(
                            content, start, context_ref_factory, citation_starts)
                        if code_note is not None:
                            (ref, end), regrouped = code_note, code_note
                            if end > rr.raw_entity.span.range[1]:
                                covered = (line_index, end)  # "הש"ך רס"י | שע"א": the siman is this citation's
                if ref is None and not relative and antecedent is not None:
                    contextual = contextual_ibid_ref(
                        linker, rr, content, start, end, antecedent, context_ref_factory,
                        gap=None if preceding is None else preceding[0])
                    ref = contextual
                if ref is None and not relative:
                    quoted_ibid = quoted_biblical_ibid_ref(
                        linker, rr, content, start, end, context_ref_factory)
                    if quoted_ibid is None:
                        quoted_ibid = abbreviated_biblical_ibid_ref(
                            linker, rr, content, start, end, context_ref_factory)
                    ref = quoted_ibid
                if (ref is None and not relative and failed and regrouped is None
                        and source_relative is None and named_work is None):
                    # "בפסוק (דברים ז, יב)", "במדרש [שמו"ר א, כז]": last, after every other recovery.
                    regrouped = neutral_parenthesized_address(linker, rr, content, context_object)
                    if regrouped is not None:
                        ref, (start, end), chapters, regrouped_alias = regrouped
                        if end > rr.raw_entity.span.range[1]:
                            covered = (line_index, end)
                if ref is None and not relative:
                    continue
                quote_stop = next((at for at in citation_starts if at >= end), None)
                bavli_display = None  # the Bavli chapter a Mishnah chapter reading is shown as
                # The quoted words (or a printed commentator's note), not ibid history, proved this work.
                quote_proven = sa_note
                if (ref is not None and context_ref_factory is not None and not text_rebuilt
                        and (ref is original_ref or ref is contextual)):
                    if quote_untitled_address(rr) and _quote_family(ref.index):
                        # "ברמב"ם פ"ו שם ה"ו ז"ל כל ימי האשה ...": the quoted words, not
                        # Sefaria's "שם" history, say which halakhot/tractate is meant.
                        tokens = quote_after_citation(content, end, quote_stop)
                        rebased = None
                        if inherited_rebase is not None and quote_inherits_work(rr, ref):
                            rebased = quote_rebased_ref(ref, inherited_rebase[1:], context_ref_factory)
                            if rebased is not None and quote_evidence(tokens, ref).proves:
                                rebased = None  # its own quotation keeps the history's work
                        if rebased is None:
                            rebased = quote_sibling_ref(tokens, rr, ref, context_ref_factory)
                        if rebased is not None:
                            # Passed on only once this record is emitted.
                            passed_rebase = (line_index, ref.index.title, rebased.index.title)
                            ref, quote_proven = rebased, True
                # A recovered verse citation may close a commentator's words (under his
                # heading) or quote the commentary the source explains: show those.
                display_ref = None
                if alias_ref is not None or regrouped_alias:
                    open_at, close_end = _citation_bounds(content, start, end)
                    label = heading_labels.get(line_index) if heading_labels else None
                    labeled = (None if label is None else labeled_commentary_ref(
                        label, ref, content, open_at, close_end, context_ref_factory))
                    if labeled is False:
                        continue
                    display_ref = labeled or (
                        targum_quote_ref(ref, content, open_at, close_end, context_ref_factory)
                        if alias_ref is not None else None) or (
                        alias_attributed_ref(ref, content, open_at, close_end, relative_source, context_ref_factory)
                        or base_commentary_quote_ref(
                            ref, content, open_at, close_end, relative_source, context_ref_factory)
                        if alias_ref is not None and relative_source is not None else None)
                # A parenthesized Hebrew number opening a line is its structural
                # marker, not a citation (for example "(נח)" as Parashat Noach).
                if end <= marker_end:
                    continue
                anchor_text = content[start:end]
                relative_direction = None
                if ref is not None:
                    # Only a locally governing attribution may change an already
                    # resolved citation. A distant self-explanation is not evidence
                    # against a new, independently named Gemara quotation.
                    attribution = citation_local_attribution(content, start, end)
                    source_index = getattr(relative_source, 'index', None)
                    if (attribution in ('self', 'other') and not base_source
                            and not getattr(source_index, 'base_text_titles', None)
                            and (text_rebuilt or failed and regrouped is None)
                            and _bavli_tractate_itself(ref.index)):
                        continue  # a new recovery cannot erase a named, unplaced writer
                    if (attribution == 'ambiguous' and source_relative is None
                            and (text_rebuilt or failed and regrouped is None)
                            and _bavli_tractate_itself(ref.index)):
                        continue
                    if attribution and not base_source and _bavli_tractate_itself(ref.index):
                        before_address = ref
                        ref, end = attributed_daf_address(ref, content, start, end, context_ref_factory,
                                                         repair_printed=attribution == 'self')
                        ownership_base_repaired = (ref is not before_address and (
                            not before_address.sections or ref.sections[0] < before_address.sections[0]
                            or ref.toSections[0] > before_address.toSections[0]))
                        anchor_text = content[start:end]
                        if not existing_base_address_agrees(ref, anchor_text, context_ref_factory,
                                                           prefix=content[:start], following=content[end:]):
                            continue
                    if (attribution in ('self', 'other') and getattr(source_index, 'base_text_titles', None)
                            and _top_category(source_index) == 'Talmud'
                            and _bavli_tractate_itself(ref.index)):
                        self_commentary = attribution == 'self'
                        ownership_fallback = True
                    # Completing a cut-off relative span must not hide the
                    # same mark from the legacy whole-daf narrowing path.
                    marked = (None if named_work is not None else
                              amud_marked_daf(ref, content, start, min(raw_end, end), context_ref_factory))
                    # The citation is where its daf and its named chapter meet. Only a
                    # chapter-led citation needs that; a parenthesized address stands alone.
                    if chapters and marked is None:
                        narrowed = chapter_amud(ref, chapters, content, end, context_ref_factory)
                        if narrowed is not None:
                            ref = narrowed
                        elif chapter_led:
                            continue
                    elif chapters and chapter_led and not any(c.overlaps(marked[0]) for c in chapters):
                        continue
                    if marked is not None:
                        ref, end = marked
                        anchor_text = content[start:end]
                    if self_commentary:
                        # Chapter membership belongs to the Gemara address.
                        # Validate it before changing the work to its commentary.
                        own = own_commentary_self_ref(rr, ref, content, start, end,
                                                     relative_source, context_ref_factory,
                                                     work_antecedent=antecedent, linker=linker)
                        if own is not None:
                            self_commentary_ref = own
                            ownership_fallback = False
                    if ownership_fallback:
                        # Preserve both successful resolver candidates and the
                        # pre-existing parenthesized/chapter recovery paths.
                        # New text-rebuilt guesses have no established link.
                        if (text_rebuilt or original_ref is None and regrouped is None and source_relative is None
                                or not existing_base_address_agrees(ref, content[start:relative_address_end(
                                    content, start, end)], context_ref_factory,
                                    prefix=content[:start], following=content[end:])):
                            continue
                    # "בפ"ק דפסחים": the Bavli chapter, narrowed to the segment its quotation
                    # proves. Display only, like the daf narrowing: Sefaria's Mishnah
                    # chapter stays the citation and the "שם" antecedent.
                    if getattr(getattr(ref, "index", None), "title", "").startswith("Mishnah "):
                        # "בירושלמי (פ"ק דפאה ופ"ק דחגיגה)": the list goes on in the Yerushalmi.
                        listed_after = records[-1] if records and records[-1].line_index == line_index else None
                        bavli_display = mishnah_chapter_as_bavli(
                            ref, content, start, end, relative_source, bk.canonical_he_title,
                            context_ref_factory, quote_after_citation(content, end, quote_stop),
                            after_yerushalmi=(
                                listed_after is not None and not has_non_bmp
                                and listed_after.target_ref.startswith("Jerusalem Talmud ")
                                and listed_after.end <= start
                                and not content[listed_after.end:start].strip(" ,\u00a0")))
                    target_ref = ref.normal()
                    if is_implausible_citation_target(
                            target_ref if bavli_display is None else bavli_display.normal(), anchor_text):
                        continue
                    if (is_discourse_abbreviation_daf(ref, content, start, end)
                            or definite_parasha_misread(rr, ref, content, start, end)):
                        continue
                    emendation = parenthesized_emendation(content, start, end)
                    bare_word = not emendation and bare_portion_name_misread(
                        ref, content, start, end,
                        under_heading=bool(heading_labels and line_index in heading_labels))
                    if emendation or bare_word:
                        # Not a citation: transparent to the "שם" history, so the next
                        # "(שם ...)" keeps the citation before it.
                        last_ref, previous, recovered_citation = history_before
                        opened_at = rr.raw_entity.span.range[0]
                        if history_restored is not False and (history_stopped or _BP_UNPLACED_DAF_RE.search(_fp_plain(
                                content[history_restored[1]:opened_at] if history_restored[0] == line_index
                                else content[:opened_at]))):
                            # "(לך) [לי] ... (ק"ד ע"ב) ... (לך) [לי] ... (שם שם יג)": an address no
                            # citation placed already ended the restored history; a second
                            # non-citation must not bring it back.
                            last_ref, previous, recovered_citation = None, None, None
                        history_restored = (line_index, end) if last_ref is not None or previous is not None else False
                        history_stopped = False
                        if bare_word:
                            if (previous is not None and heading_line is not None
                                    and previous[0] < heading_line):
                                # The older history belongs to another source: no
                                # "שם" after this word may reach back to it.
                                last_ref, previous, recovered_citation = None, None, None
                            lemma_at_start = not _fp_plain(content[:start]).strip()
                            bare = _fp_plain(content[start:end]).strip(" ,.:;")
                            # "נח) (שם)": a numbered paragraph names no portion to continue.
                            numeral = re.fullmatch(r"[א-ת]+", bare) is not None and _is_canonical_numeral(bare)
                            portion_context = None if numeral else (
                                ref, bare, bare_lemma_words(content, end) if lemma_at_start else (), line_index)
                            if lemma_at_start:
                                lemma_dropped = True
                        continue
                    owner = parenthesis_owner_ref(rr, ref, content, start, end, context_ref_factory)
                    if owner is None:
                        owner = work_governed_parasha_ref(rr, ref, content, start, end, context_ref_factory)
                    if owner is False:
                        continue
                    if owner is not None and display_ref is None:
                        display_ref = owner  # the named work's place; the address stays the antecedent
                    if relative and talmud_address_contradicts(target_ref, anchor_text):
                        corrected = spelled_talmud_ref(target_ref, anchor_text, context_ref_factory)
                        if corrected is None:
                            continue
                        ref, target_ref = context_ref_factory(corrected), corrected
                    relative_direction = (source_relative[1] if source_relative is not None else
                                          None if named_work is not None else
                                          relative_ref_direction(rr, ref, context_object, anchor_text))
                recovered = None
                if relative and relative_direction is None:
                    position = context_object
                    if bk.source_name != "Sefaria":
                        # Its context ref only counts lines; Phase 2 also needs the record's own context.
                        position = talmud_positions.get(line_index) if talmud_positions and context_ref else None
                    recovered = own_tractate_relative_ref(
                        anchor_text, position, context_ref_factory
                    ) or untitled_relative_ref(
                        anchor_text, position, context_ref_factory
                    ) or chapter_located_relative_ref(anchor_text, position, context_ref_factory)
                    if recovered is None:
                        # "תוס' לקמן עב: (ד"ה באומר)": the named commentary on the
                        # line's own tractate, proved and scoped by the helper itself.
                        commentary_relative = relative_commentary_citation(
                            rr, content, start, end, position, context_ref_factory)
                        if commentary_relative is None:
                            continue
                        recovered = commentary_relative[0], commentary_relative[3]
                        start, end = commentary_relative[1:3]
                        anchor_text = content[start:end]
                    ref, relative_direction = recovered
                    # The newly accepted inner parenthesis must not hide the
                    # actual cited work outside the NER span: "כתב הרא\"ש ז\"ל
                    # לעיל (ח' ע\"א)" cites Rosh, not the underlying Gemara.
                    # Older whole-anchor forms keep their published behavior.
                    scope_words = clause_before(content, start)
                    if base_source or citation_local_attribution(content, start, end):
                        scope_words = [word for word in scope_words if not is_self_writing(word)
                                       and not _CITED_WRITING_RE.fullmatch(word)]
                    if commentary_relative is not None:
                        pass
                    elif bk.source_name != "Sefaria" and position is not None:
                        # Dicta's context counts lines, not a Sefaria work. The
                        # printed address and heading position prove the amud;
                        # ownership is checked separately before choosing a work.
                        if any(not _in_tractate(candidate, ref.index.title) for candidate in candidate_refs(rr)):
                            continue
                        attribution = citation_local_attribution(content, start, end, target=ref)
                        if attribution == 'self':
                            local_target_ref = local_relative_heading_ref(
                                bk, talmud_positions, line_index, ref, relative_direction)
                            if local_target_ref is None or not relative_clause_is_clear(
                                    linker, rr, content, start, end, position, ref, allow_self=True):
                                continue
                        elif attribution == 'other':
                            named = named_commentary_citation_ref(ref, content, start, end, context_ref_factory)
                            if named is None or not named_relative_scope_is_clear(
                                    linker, content, start, ref, named):
                                continue  # never replace an unproved writer with Gemara
                            ref = named
                        elif attribution or not relative_clause_is_clear(
                                linker, rr, content, start, end, position, ref):
                            continue
                    elif "(" in _bare_anchor(anchor_text) and (
                            clause_names_elsewhere(
                                linker, scope_words, ref, ref.index.title)
                            or commentary_qualifier_after(content, end)):
                        continue
                    target_ref = ref.normal()
                code_commentary = explicit_code_commentary_ref(
                    ref, content, start, end, context_ref_factory)
                if code_commentary is not None:
                    ref, target_ref = code_commentary, code_commentary.normal()
                    relative_direction = None
                own_ibid = own_commentary_ibid_is_proven(
                    rr, ref, content, start, end, context_object, antecedent, context_ref_factory,
                    preceding=prior_citation, line_index=line_index)
                if has_raw_part_type(rr, 'IBID') and (antecedent is None or ref.index.title != antecedent.index.title):
                    chapter_ibid = chapter_ibid_is_proven(rr, ref, content, start, end, context_ref_factory)
                if (has_raw_part_type(rr, "IBID") and not has_raw_part_type(rr, "NAMED")
                        and (antecedent is None or ref.index.title != antecedent.index.title)
                        and own_daf is None and recovered is None and quoted_ibid is None
                        and not own_ibid and not chapter_ibid and not quote_proven):
                    # A successful upstream guess can still carry a different
                    # work's private ibid history. Give it the SAME independent
                    # quotation proof as an ambiguous/failed candidate, before
                    # rejecting it. Availability alone is never that proof.
                    quoted_ibid = (quoted_biblical_ibid_ref(
                        linker, rr, content, start, end, context_ref_factory)
                        or abbreviated_biblical_ibid_ref(
                            linker, rr, content, start, end, context_ref_factory))
                    if quoted_ibid is None:
                        supported_biblical = resolved_biblical_ibid_is_supported(rr, ref, content, start, end)
                        if not supported_biblical:
                            continue
                    else:
                        ref, target_ref = quoted_ibid, quoted_ibid.normal()
                if local_target_ref is None and not target_has_text(ref):
                    bounded_chapter = named_chapter_content_ref(
                        ref, rr, anchor_text, context_ref_factory, content=content, end=end, source_ref=context_object)
                    if bounded_chapter is None:
                        continue
                    ref, target_ref = bounded_chapter, bounded_chapter.normal()
                if (base_code_has_commentary_address(ref, anchor_text)
                        or has_unproven_code_number(rr, ref)):
                    continue
                if (has_raw_part_type(rr, "IBID") and not has_raw_part_type(rr, "NAMED")
                        and (antecedent is None or ref.index.title != antecedent.index.title)
                        and own_daf is None and recovered is None and not quote_proven
                        and quoted_ibid is None and not own_ibid and not chapter_ibid and not supported_biblical):
                    # A rejected citation is not a book/address antecedent, even
                    # when Sefaria kept it in its private resolver history.
                    continue
                if (lemma_dropped and portion_continued is None and portion_context is not None
                        and portion_context[2] and has_raw_part_type(rr, "IBID")
                        and not has_raw_part_type(rr, "NAMED")
                        and not lemma_ibid_agrees(rr, ref, *portion_context[1:3])):
                    # "וירא ה' - ... (שם שם ה)": the same chapter is the lemma's, not the
                    # older citation's ("(בראשית יא ד)") the restored history continues.
                    # Only a "שם" is continued from that history: a citation that names its
                    # own work ("בפרשת ויגש", "(סמ"ע)") or prints its own address ("(ג, ז)")
                    # is not, however many lines after the lemma it comes.
                    continue
                history_ref = (None if local_target_ref is not None or named_work is not None else
                               antecedent if own_ibid else None if ownership_base_repaired else ref)
                if tanakh_relative is not None:
                    history_ref = tanakh_relative[2]  # the verse, also under a self display
                if commentary_relative is not None:
                    # Like a text-rebuilt citation: Sefaria's own "שם" history never saw it,
                    # so it must not exempt a following ibid from its proof.
                    history_ref = None
                if own_ibid:
                    last_ref = antecedent
                # Upgrade only after the base citation passed every normal
                # address, work, direction, ibid and availability check. A
                # named writer is never evidence for a new Gemara recovery.
                display_base = (not base_source and not text_rebuilt
                    and (original_ref is not None or regrouped is not None
                         or source_relative is not None or recovered is not None)
                    and _bavli_tractate_itself(getattr(ref, 'index', None)))
                if (display_base and self_commentary_ref is None
                        and citation_local_attribution(content, start, end, target=ref) == 'self'):
                    # Relative reconstruction reaches this point after the early
                    # ownership branch. Apply the same proof to its validated
                    # base address, without adding a new history antecedent.
                    self_commentary_ref = own_commentary_self_ref(
                        rr, ref, content, start, end, relative_source,
                        context_ref_factory, work_antecedent=antecedent, linker=linker)
                corrected_dh = (editorial_commentary_dh_ref(
                    ref, content, start, end, relative_source, context_ref_factory)
                    if display_base else None)
                if corrected_dh is not None:
                    ref, target_ref = corrected_dh, corrected_dh.normal()
                    relative_direction = self_citation_direction(content, start, end)
                    history_ref = None  # the printed correction supersedes the old amud
                elif self_commentary_ref is not None:
                    ref, target_ref = self_commentary_ref, self_commentary_ref.normal()
                    relative_direction = self_citation_direction(content, start, end)
                    if history_ref is not None and _commented_tractates(ref, context_ref_factory) != [history_ref.index.title]:
                        history_ref = None  # a corrected work cannot preserve the wrong old antecedent
                elif display_base:
                    named_commentary = named_commentary_citation_ref(
                        ref, content, start, end, context_ref_factory)
                    if named_commentary is not None:
                        ref, target_ref = named_commentary, named_commentary.normal()
                        relative_direction = None
                if local_target_ref is not None:
                    target_ref = local_target_ref
                # Display-only like the commentary upgrades: the Torah verse stays the ibid antecedent.
                if (context_ref_factory is not None
                        and getattr(getattr(ref, 'index', None), 'title', None) in _TORAH_TITLES):
                    if targum_leads is None:
                        targum_leads = _bare_targum_leads(content)
                    raw_start = rr.raw_entity.span.range[0]
                    address_end = max((raw_start + part.span.range[1]
                        for part in rr.raw_entity.raw_ref_parts if part.type.name == 'NUMBERED'
                        and start < raw_start + part.span.range[1] <= end), default=end)
                    onkelos = bare_targum_onkelos_ref(
                        ref, content, start, end, context_ref_factory,
                        lead_spans=targum_leads, address_end=address_end)
                    if onkelos is not None:
                        target_ref = onkelos.normal()
                if display_ref is not None:
                    target_ref = display_ref.normal()  # the verse stays the "שם" antecedent
                if heading_work_contradicts(heading_labels.get(line_index) if heading_labels else None, ref,
                                            context_ref_factory, _bracket_lead(content, start)):
                    continue  # "(ברכות לג א)" under "תלמוד ירושלמי" is the Yerushalmi's Vilna daf
                if (target_ref == ref.normal()
                        and rr.raw_entity.raw_ref_parts
                        and all(part.type.name == 'NAMED' for part in rr.raw_entity.raw_ref_parts)
                        and cites_own_location(ref, relative_source)):
                    continue  # a bare name of its own section, e.g. "כי תשא" inside Exodus 30:12
                # Text-rebuilt targets stay out of the "שם" history, so later ibid
                # picks match a run without them.
                if (recovered is None and regrouped is None and spelled is None
                        and own_daf is None and contextual is None and quoted_ibid is None
                        and not text_rebuilt and code_commentary is None and bounded_chapter is None
                        and named_work is None
                        and (source_relative is None or preserves_own_history) and not own_ibid and not chapter_ibid):
                    last_ref = history_ref
                if tanakh_relative is not None or regrouped_alias:
                    # The verified verse is the citation a following "שם" continues,
                    # exactly as if Sefaria had resolved it.
                    last_ref = history_ref
                if (tanakh_relative is not None or alias_ref is not None or regrouped_alias) and last_ref is history_ref:
                    recovered_citation = history_ref
                elif (recovered_chain is not None and history_ref is not None
                      and (contextual is not None or quoted_ibid is not None
                           or (has_raw_part_type(rr, "IBID") and not has_raw_part_type(rr, "NAMED")
                               and history_ref.index.title == recovered_chain.index.title))):
                    # A "שם" emitted after a recovered citation ("(שם שם יח)" proved 12:18
                    # against Sefaria's 21:18, or chosen as 12:18 between 12:18 and 21:18
                    # because it continues 12:15) is the citation the next "שם"
                    # continues; Sefaria's own history still has not seen either.
                    last_ref = recovered_citation = history_ref
                if bavli_display is not None and target_ref == ref.normal():
                    target_ref = bavli_display.normal()
                if (target_ref == ref.normal() and relative_direction is None
                        and local_target_ref is None and context_ref_factory is not None
                        and _quote_narrowable(ref)):
                    # Point a whole daf/amud at the one segment its quotation (or the
                    # line's opening lemma, for the line's first citation) is in. Display
                    # only: the daf stays the "שם" antecedent.
                    lemma = citation_lemma(content, start) if citation_starts and citation_starts[0] >= start else []
                    narrowed = quote_narrowed_target(
                        quote_after_citation(content, end, quote_stop), lemma, ref, context_ref_factory,
                        quote_before_citation(content, start), quote_after_closed(content, end, quote_stop))
                    if narrowed is not None:
                        target_ref = narrowed.normal()
                record_context = context_ref if relative_direction is not None else None
                code_point_end = end  # the retry pass compares DH offsets in code points
                if has_non_bmp:
                    start = u16_at[start]
                    end = u16_at[end]
                records.append(LinkRecord(
                    book_key=bk, line_index=line_index,
                    start=start, end=end, target_ref=target_ref,
                    source_hash=src_hash,
                    context_ref=record_context,
                    relative_direction=relative_direction,
                ))
                emitted.setdefault(id(rr), (len(records) - 1, code_point_end))
                lemma_dropped = False
                portion_context = None
                history_restored = history_stopped = False
                if passed_rebase is not None:
                    quote_rebase = passed_rebase
                # A display upgrade preserves the resolver's proven base
                # antecedent; it must never seed a new commentary ibid chain.
                if dh_retry is None:
                    previous = (*previous[:4], history_ref)
            except Exception as ce:
                # A broken citation is OUR bug (resolver/normal()), not corpus noise —
                # fail the book loudly (logged first) instead of silently losing a link.
                skipped_log(f"{bk.source_name}\t{bk.canonical_he_title}\t{line_index}\tcit\t{type(ce).__name__}: {ce}")
                raise RuntimeError(
                    f"citation on line {line_index} failed: {type(ce).__name__}: {ce}") from ce
        if history_restored is not False and not history_stopped:
            # A printed address no citation placed, after the restore point on this
            # line or anywhere on a later line (even one the NER found nothing on),
            # ends the restored history for every "שם" after it, as on its own line.
            history_stopped = bool(_BP_UNPLACED_DAF_RE.search(_fp_plain(
                content[history_restored[1]:] if history_restored[0] == line_index else content)))
        # "ובסוכה (דף ה' ע"א)" linked to Yoma 5a from Sefaria's history: the printed
        # tractate governs its bracket (printed_tractate_decision). Display only; the
        # records' "שם" history is left as it was.
        if len(records) > line_first_record:
            def u16(at):
                return u16_at[at] if u16_at is not None else at
            sites = printed_bracket_sites(content, context_ref_factory, linker=linker,
                                          source_title=bk.canonical_he_title, source_ref=relative_source)
            kept = records[:line_first_record]
            line_records = records[line_first_record:]
            for at, record in enumerate(line_records):
                site = next((site for site in sites if u16(site[0]) <= record.start
                             and record.end <= u16(site[1]) and record.end > u16(site[2])), None)
                if site is None:
                    kept.append(record)
                    continue
                stop = min([u16(other[0]) for other in sites if other[0] >= site[1]]
                           + [r.start for r in line_records if r.start >= u16(site[1])] + [u16(len(content))])
                # quote_after_citation reads code points: map the stop back (rarely differs) to
                # the first code point from the site's end whose UTF-16 offset reaches it.
                if u16_at is None:
                    stop_cp = min(max(stop, site[1]), len(content))
                else:
                    stop_cp = min(bisect.bisect_left(u16_at, stop, site[1]), len(content))
                decision = printed_tractate_decision(content, site, record.target_ref, context_ref_factory, stop_cp)
                if decision == 'keep':
                    kept.append(record)
                elif decision != 'drop' and not heading_work_contradicts(
                        heading_labels.get(line_index) if heading_labels else None, decision, context_ref_factory):
                    span = (u16(site[0]), u16(site[1]))
                    if any(other is not record and other.start < span[1] and span[0] < other.end
                           for other in line_records):
                        span = (record.start, record.end)
                    kept.append(dataclasses.replace(record, start=span[0], end=span[1],
                                                    target_ref=decision.normal(), relative_direction=None))
            records[:] = kept
        # "(סימן שע"א בט"ז ס"ק ג') רוצה להוכיח ...": a comment's opening note address that
        # the model left untagged (Otzaria/otzaria#7642). Only where no citation of the
        # model touches it; it enters no "שם" history.
        opening = sa_comment_opening_note(content, [rr.raw_entity.span.range for rr in citations],
                                          relative_source, context_ref_factory)
        if opening is not None:
            ref, start, end = opening
            if has_non_bmp:
                start = u16_at[start]
                end = u16_at[end]
            if not any(r.line_index == line_index and r.start < end and start < r.end for r in records) and (
                    not heading_work_contradicts(heading_labels.get(line_index) if heading_labels else None, ref,
                                                 context_ref_factory, _bracket_lead(content, start))):
                records.append(LinkRecord(
                    book_key=bk, line_index=line_index, start=start, end=end, target_ref=ref.normal(),
                    source_hash=src_hash, context_ref=None, relative_direction=None,
                ))
        # "ביבמות דל"ג" that the NER did not tag at all (Otzaria/otzaria#7720).
        # Added after every NER citation of the line, outside all of their spans
        # and records, and kept out of the "שם" history.
        for start, end, ref in fused_daf_citations(
                content, [rr.raw_entity.span.range for rr in doc.resolved_refs], context_ref_factory):
            if has_non_bmp:
                start = u16_at[start]
                end = u16_at[end]
            if any(record.start < end and start < record.end for record in records[line_first_record:]):
                continue
            if heading_work_contradicts(heading_labels.get(line_index) if heading_labels else None, ref,
                                        context_ref_factory, _bracket_lead(content, start)):
                continue
            records.append(LinkRecord(
                book_key=bk, line_index=line_index, start=start, end=end,
                target_ref=ref.normal(), source_hash=src_hash))
        # "כדאמרינן בברכות (דף נא.)", "בפרק מפנין (דף קכ"ח)": a daf-only bracket after its
        # tractate or a Bavli chapter's own name. A failed NER citation does not block it
        # (its parts are re-read from the text); it stays out of the "שם" history.
        for start, end, ref in paren_daf_citations(
                content, paren_daf_blocking_spans(doc.resolved_refs),
                context_ref_factory, linker=linker, source_title=bk.canonical_he_title,
                source_ref=relative_source):
            if heading_work_contradicts(heading_labels.get(line_index) if heading_labels else None, ref,
                                        context_ref_factory, _bracket_lead(content, start)):
                continue
            if has_non_bmp:
                start = u16_at[start]
                end = u16_at[end]
            if any(record.start < end and start < record.end for record in records[line_first_record:]):
                continue
            records.append(LinkRecord(
                book_key=bk, line_index=line_index, start=start, end=end,
                target_ref=ref.normal(), source_hash=src_hash))
        # "אמרו חז"ל (שבת לא ע"א)", "בפסוק (בראשית א, ב)": a bracket that holds nothing
        # but complete addresses, which no record of the line touches. A citation the
        # model resolved and a rule above rejected whole stays rejected, unless the model
        # only guessed a place that does not exist: "(אבות ד כח)", "(רפ"ד דחלה)" as 3:284.
        rejected = [rr.raw_entity.span.range for rr in doc.resolved_refs
                    if id(rr) not in emitted and not getattr(rr, "resolution_failed", False)
                    and not getattr(rr, "is_ambiguous", False)
                    and (getattr(rr, "ref", None) is None or target_has_text(rr.ref))]
        # The second pass reads an address whose tractate stands before its bracket.
        tagged = {'tagged': [rr.raw_entity.span.range for rr in doc.resolved_refs]}
        for cites, more in ((printed_address_citations, tagged), (mishnah_named_citations, {})):
            for start, end, ref in cites(
                    content, [(record.start, record.end) if u16_at is None else
                              (bisect.bisect_left(u16_at, record.start), bisect.bisect_left(u16_at, record.end))
                              for record in records[line_first_record:]],
                    context_ref_factory, linker=linker, source_title=bk.canonical_he_title,
                    source_ref=relative_source, rejected=rejected, **more):
                if (heading_work_contradicts(heading_labels.get(line_index) if heading_labels else None, ref,
                                             context_ref_factory, _bracket_lead(content, start))
                        or cites_own_location(ref, relative_source)):
                    continue
                if has_non_bmp:
                    start = u16_at[start]
                    end = u16_at[end]
                records.append(LinkRecord(
                    book_key=bk, line_index=line_index, start=start, end=end,
                    target_ref=ref.normal(), source_hash=src_hash))
    if ibid_context is not None:
        ibid_context.last_emitted_ref = last_ref
        ibid_context.previous_citation = previous
        ibid_context.recovered_citation = recovered_citation
        ibid_context.lemma_dropped = lemma_dropped
        ibid_context.portion_context = portion_context
        ibid_context.history_restored = history_restored
        ibid_context.history_stopped = history_stopped
    if metrics is not None:
        finished = time.perf_counter()
        metrics.update({
            "source_name": bk.source_name,
            "canonical_he_title": bk.canonical_he_title,
            "event": "batch",
            "batch_start": batch_start,
            "batch_end_line": batch[-1][0] if batch else None,
            "lines": len(batch),
            "chars": sum(len(content) for _, content, _ in batch),
            "words": words,
            "context_seconds": context_done - started,
            "resolve_seconds": resolve_done - context_done,
            "mapping_seconds": finished - resolve_done,
            "process_cpu_seconds": time.process_time() - cpu_started,
            "links": len(records),
        })
        for name in ("cache_size", "cache_secondary_size"):
            getter = getattr(context_ref_factory, name, None)
            if callable(getter):
                metrics["ref_" + name] = getter()
        resolver = getattr(linker, "_ref_resolver", None)
        matcher_getter = getattr(resolver, "get_term_matcher", None)
        matcher = matcher_getter() if callable(matcher_getter) else None
        cache_info = getattr(matcher, "term_match_cache_info", None)
        if callable(cache_info):
            metrics["term_match_cache"] = cache_info()
    return records, words


def ibid_state_path(shard_path: str) -> str:
    """The ibid-state sidecar of one batch shard."""
    return f"{shard_path[:-len('.jsonl')]}.ibid.json" if shard_path.endswith(".jsonl") \
        else f"{shard_path}.ibid.json"


def shard_digest(shard_path: str) -> str:
    """The sha256 of one committed shard, binding an ibid state to its records."""
    digest = hashlib.sha256()
    with open(shard_path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_ibid_state(shard_path: str, state: dict) -> None:
    """Commit a shard's ibid state atomically, like the shard itself.

    A torn sidecar must never be read as a valid restart point, and a crash between
    the two renames is safe in one direction only: the shard is written first, so a
    sidecar can never describe a batch whose records are missing.
    """
    import json as _json
    path = ibid_state_path(shard_path)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            _json.dump(state, fh, ensure_ascii=False, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        # The rename itself must reach the disk too, or a machine crash could leave
        # a shard whose state is gone - recoverable, but only by replaying the book.
        directory = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        raise


def read_ibid_state(shard_path: str) -> dict:
    """The sidecar of `shard_path`; raises when it is absent or unreadable."""
    import json as _json
    with open(ibid_state_path(shard_path), encoding="utf-8") as fh:
        return _json.load(fh)


def merged_book_records(shard_paths, reused_records):
    """Merge exact ordered batches with reused lines, retaining at most one shard.

    Transport batches partition increasing line indices. Sort within each batch
    with the historical artifact key and verify that partitions do not overlap;
    then merge the independently sorted reused records. Duplicates and their
    stable order are preserved. The atomic writer still commits only at EOF.
    """
    import heapq
    from linker_artifact import read_artifact

    key = lambda record: (record.line_index, record.start, record.end, record.target_ref)

    def ordered_shards():
        last_line = None
        for path in shard_paths:
            records = sorted(read_artifact(path), key=key)
            if records and last_line is not None and records[0].line_index <= last_line:
                raise RuntimeError("checkpoint shards are not disjoint increasing line partitions")
            if records:
                last_line = records[-1].line_index
            yield from records
            del records

    reused_records.sort(key=key)
    return heapq.merge(reused_records, ordered_shards(), key=key)


def process_book_checkpointed(
    linker, bk, lines, skipped_log, heartbeat, checkpoint_dir, out_path, on_recycle,
    precomputed=None, ner_indices=None, reuse=(), context_ref_factory=None,
    metric_log=None, cooperative=False, prior_lock_path=None, defer_when_heavy=True,
    recycle_cap=None, ibid_context=None,
):
    """Link a book with an atomic checkpoint after every transport batch.

    Large books can grow Sefaria's in-process Ref caches until the kernel OOM-kills
    the worker.  Each completed batch is therefore written as an immutable JSONL
    shard.  Once RSS crosses the cap, ``on_recycle`` execs a fresh worker image;
    that image skips verified-complete shards and continues at the next batch.
    The public per-book artifact is replaced atomically only after every shard is
    present, so a crash can expose neither a partial new artifact nor a false done
    marker.
    """
    from linker_artifact import read_artifact

    if ner_indices is None:
        ner_indices = {line_index for line_index, _, _ in lines}
    else:
        ner_indices = set(ner_indices)
    current_by_index = {
        line_index: (content, context_ref)
        for line_index, content, context_ref in lines
    }
    stateful_ibid = ibid_context is not None
    if stateful_ibid:
        if reuse:
            raise RuntimeError("stateful ibid linking cannot reuse per-line artifacts")
        if set(ner_indices) != set(current_by_index):
            raise RuntimeError("stateful ibid linking must resolve the whole book")
        if cooperative:
            raise RuntimeError("stateful ibid linking cannot claim batches cooperatively")
    reuse_by_old = {}
    reused_destinations = set()
    for old_index, new_index in reuse:
        if (
            type(old_index) is not int
            or type(new_index) is not int
            or old_index < 0
            or new_index < 0
            or old_index in reuse_by_old
            or new_index in reused_destinations
        ):
            raise RuntimeError(f"invalid/duplicate line reuse mapping for {bk!r}")
        reuse_by_old[old_index] = new_index
        reused_destinations.add(new_index)
    current_indices = set(current_by_index)
    if (
        ner_indices & reused_destinations
        or ner_indices | reused_destinations != current_indices
    ):
        raise RuntimeError(f"line plan does not exactly partition {bk!r}")
    reused_records = []
    reused_line_hashes = {}
    prior_artifact = out_path
    if cooperative and reuse_by_old:
        if not prior_lock_path:
            raise RuntimeError("cooperative line reuse requires a prior-artifact lock")
        prior_artifact = capture_prior_artifact(
            checkpoint_dir, out_path, prior_lock_path
        )
    if reuse_by_old and prior_artifact and os.path.exists(prior_artifact):
        for record in read_artifact(prior_artifact):
            if record.book_key != bk:
                raise RuntimeError(
                    f"prior artifact contains a different book identity for {bk!r}"
                )
            new_index = reuse_by_old.get(record.line_index)
            if new_index is None:
                continue
            current_content, current_context = current_by_index[new_index]
            if new_index not in reused_line_hashes:
                reused_line_hashes[new_index] = content_hash(current_content)
            expected_source_hash = reused_line_hashes[new_index]
            if record.source_hash != expected_source_hash:
                raise RuntimeError(
                    f"reused artifact source hash mismatch for "
                    f"{bk.source_name}/{bk.canonical_he_title}/{record.line_index}"
                )
            if record.context_ref is not None and record.context_ref != current_context:
                raise RuntimeError(
                    f"reused artifact context mismatch for "
                    f"{bk.source_name}/{bk.canonical_he_title}/{record.line_index}"
                )
            reused_records.append(LinkRecord(
                book_key=bk,
                line_index=new_index,
                start=record.start,
                end=record.end,
                target_ref=record.target_ref,
                line_index_base=record.line_index_base,
                source_path=record.source_path,
                source_hash=record.source_hash,
                context_ref=record.context_ref,
                relative_direction=record.relative_direction,
            ))
    del reused_line_hashes
    os.makedirs(checkpoint_dir, exist_ok=True)
    shard_paths = []
    total_words = 0
    batches_this_life = 0
    cap = RSS_CAP if recycle_cap is None else float(recycle_cap)
    memory_at_start = worker_memory_bytes()
    # A shard alone is not a valid restart point for a stateful-ibid book: it holds
    # records but not Sefaria's last-three-reference state, so batch N+1 would resume
    # with a different history and a different output.  Each shard therefore carries
    # that state beside it, and a resumed batch adopts it.  Only where the state is
    # missing or unreadable does the replay-from-here rule apply, and then every later
    # shard goes too, because it was produced under history this life cannot reproduce.
    # (Before 2026-09-20 every shard was deleted unconditionally, so a book whose peak
    # exceeded the recycle cap replayed the same batches forever: relinks 35458432836
    # and 35477368314 both livelocked there and never finished.)
    ibid_resumable = stateful_ibid and context_ref_factory is not None
    # From the whole book: a batch may start mid-daf, below its heading.
    positions = talmud_positions(bk, lines, context_ref_factory)
    labels = recurring_heading_labels(lines)
    headings = heading_line_indices(lines)
    for i, batch in transport_batches(lines, ner_indices):
        total_words += sum(len(content.split()) for _, content, _ in batch)
        heartbeat()
        shard = os.path.join(checkpoint_dir, f"{i:012d}.jsonl")
        shard_paths.append(shard)
        if os.path.exists(shard) and stateful_ibid and not ibid_resumable:
            # This life cannot reproduce the history the shard was written under.
            remove_artifact(shard)
            remove_artifact(ibid_state_path(shard))
        if os.path.exists(shard):
            # A resumed shard is useful only if it is bound to this exact book, batch,
            # source content and contextual line identity. The cache manifest protects
            # bytes in transit; these semantic checks protect against restoring a valid
            # shard under the wrong plan/snapshot. Non-relative records intentionally
            # omit context_ref, while a relative record must retain the exact context.
            batch_by_index = {
                line_index: (content, context_ref)
                for line_index, content, context_ref in batch
            }
            validation_by_index = {}
            for record in read_artifact(shard):
                if record.book_key != bk:
                    raise RuntimeError(f"checkpoint shard contains a different book for {bk!r}")
                current = batch_by_index.get(record.line_index)
                if current is None:
                    raise RuntimeError(
                        f"checkpoint shard line {record.line_index} is outside its exact batch for {bk!r}"
                    )
                current_content, current_context = current
                if record.line_index not in validation_by_index:
                    validation_by_index[record.line_index] = (
                        content_hash(current_content), len(current_content.encode("utf-16-le")) // 2
                    )
                expected_hash, utf16_length = validation_by_index[record.line_index]
                if record.source_hash != expected_hash:
                    raise RuntimeError(
                        f"checkpoint shard source hash mismatch for "
                        f"{bk.source_name}/{bk.canonical_he_title}/{record.line_index}"
                    )
                if record.context_ref is not None and record.context_ref != current_context:
                    raise RuntimeError(
                        f"checkpoint shard context mismatch for "
                        f"{bk.source_name}/{bk.canonical_he_title}/{record.line_index}"
                    )
                if record.end > utf16_length:
                    raise RuntimeError(
                        f"checkpoint shard offset exceeds source line for "
                        f"{bk.source_name}/{bk.canonical_he_title}/{record.line_index}"
                    )
            if not stateful_ibid:
                continue
            try:
                ibid_context.restore_state(
                    read_ibid_state(shard), context_ref_factory, bk, i, batch,
                    shard_digest(shard),
                )
            except Exception as exc:  # any unusable state is recoverable by replay
                # Without this batch's history the next one cannot be reproduced, so
                # the shard is recomputed from the history in hand (the previous
                # batch's sidecar, or the book's start).  Every later shard is dropped
                # by the guard above, for the same reason.
                skipped_log(
                    f"{bk.source_name}\t{bk.canonical_he_title}\t"
                    f"batch {i}\tibid-state\t{type(exc).__name__}: {exc}"
                )
                ibid_resumable = False
                remove_artifact(shard)
                remove_artifact(ibid_state_path(shard))
            else:
                continue
        batch_claim = BatchClaim.acquire(checkpoint_dir, i) if cooperative else None
        if cooperative and batch_claim is None:
            continue
        try:
            # A peer may have committed the shard between our first existence check
            # and this lock acquisition. Its atomic rename is the completion marker.
            if os.path.exists(shard):
                continue
            metrics = {}
            records, _ = process_batch(
                linker, bk, batch, skipped_log, batch_start=i, precomputed=precomputed,
                context_ref_factory=context_ref_factory, metrics=metrics,
                ibid_context=ibid_context, talmud_positions=positions, heading_labels=labels,
                heading_lines=headings,
            )
            write_started = time.perf_counter()
            refuse_to_commit_after_memory_trouble()
            write_artifact(shard, records)
            if stateful_ibid:
                # Written after the shard, so a sidecar never describes absent records.
                state = ibid_context.state(bk, i, batch, shard_digest(shard))
                if _IMAGE_TAINTED:
                    remove_artifact(shard)
                    refuse_to_commit_after_memory_trouble()
                write_ibid_state(shard, state)
            write_done = time.perf_counter()
        finally:
            if batch_claim is not None:
                batch_claim.release()
        batches_this_life += 1
        # Drop batch-local resolved documents before measuring current RSS.  The
        # long-lived Sefaria caches remain; those are precisely what exec recycles.
        del records
        import gc
        current_rss = worker_memory_bytes()
        gc_started = time.perf_counter()
        collected = 0
        gc_ran = False
        if batches_this_life % GC_EVERY_BATCHES == 0 or current_rss >= cap * 0.8:
            collected = gc.collect()
            gc_ran = True
            current_rss = worker_memory_bytes()
        gc_done = time.perf_counter()
        if metric_log is not None:
            metric_log({
                **metrics,
                "write_fsync_seconds": write_done - write_started,
                "gc_seconds": gc_done - gc_started,
                "gc_collected": collected,
                "rss_bytes": current_rss,
                "memory_kind": "private" if _POOL_CHILD else "rss",
            })
        growth = current_rss - memory_at_start
        if (defer_when_heavy and HEAVY_BOOK_GROWTH_BYTES > 0 and growth > HEAVY_BOOK_GROWTH_BYTES
                and not gc_ran):
            # Cyclic batch garbage is not book growth: collect once and judge again
            # before sending the book to the serialized heavy phase.
            gc.collect()
            current_rss = worker_memory_bytes()
            growth = current_rss - memory_at_start
        if defer_when_heavy and HEAVY_BOOK_GROWTH_BYTES > 0 and growth > HEAVY_BOOK_GROWTH_BYTES:
            # The shard just written stays; the book resumes in the heavy phase under
            # a slot, and the caller recycles this bloated worker.  Deferral is judged
            # BEFORE the recycle cap and its threshold must sit below that cap, or a
            # ballooning book would only ever be recycled batch by batch, never deferred.
            raise BookDeferred(bk, growth, batches_this_life)
        if recycle_needed(current_rss, cap, batches_this_life):
            refuse_a_book_that_recycles_without_progress(checkpoint_dir)
            on_recycle(current_rss, batches_this_life)
            raise RuntimeError("worker recycle callback returned unexpectedly")

    refuse_to_commit_after_memory_trouble()
    close_memory_window()
    if cooperative and any(not os.path.isfile(path) for path in shard_paths):
        raise BookWorkInProgress
    count = write_artifact(out_path, merged_book_records(shard_paths, reused_records))
    return count, total_words


# Bavli-convention flag is read once into a module global by main().
_BAVLI_CONVENTION = False

_LEADING_PAREN_TOKEN = re.compile(r'^\s*\((?P<token>[א-ת\'"׳״]+)\)')
_HEBREW_NUMERAL_PUNCTUATION = str.maketrans("", "", "\'\"׳״")
_HEBREW_NUMERAL_VALUES = {
    letter: value
    for letter, value in zip(
        "אבגדהוזחטיכלמנסעפצקרשת",
        (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 30, 40, 50, 60, 70,
         80, 90, 100, 200, 300, 400),
    )
}


def leading_hebrew_numeral_marker_end(content: str) -> int:
    """End of a parenthesized Hebrew-number line marker, or zero.

    Short parenthesized citations also occur at the start of real source text.
    Accept only canonical Hebrew numerals: at most three letters in descending
    value order, plus the traditional טו/טז exceptions.  In particular, ``שם``
    is an ibid citation rather than the otherwise-valid numeral 340.
    """
    match = _LEADING_PAREN_TOKEN.match(content)
    if match is None:
        return 0
    letters = match.group("token").translate(_HEBREW_NUMERAL_PUNCTUATION)
    if not 1 <= len(letters) <= 3 or letters == "שם":
        return 0
    if any(letter not in _HEBREW_NUMERAL_VALUES for letter in letters):
        return 0
    values = [_HEBREW_NUMERAL_VALUES[letter] for letter in letters]
    if letters not in {"טו", "טז"} and any(
        left < right for left, right in zip(values, values[1:])
    ):
        return 0
    return match.end()


def _inherits_sections(candidate, last_ref) -> bool:
    candidate_sections = list(getattr(candidate, "sections", []))
    last_sections = list(getattr(last_ref, "sections", []))
    # The only permitted ambiguity is the final section (chapter/verse/daf
    # component).  A different depth is a different reference shape, not ibid
    # continuation evidence.
    if len(candidate_sections) != len(last_sections):
        return False
    prefix = candidate_sections[:-1]
    return bool(prefix) and prefix == last_sections[:-1]


def _ibid_candidate(rr, last_ref):
    """The candidate an ambiguous "שם" names, when only its section is in doubt.

    Sefaria offers the last three refs as ibid context without preferring the most
    recent, so "שם שם יד" after two chapters of one book is ambiguous and dropped
    (issue Otzaria/otzaria#1193). Deciding it by the preceding citation is only safe
    while every candidate is that same book — a candidate from another book would be
    a guess about which citation "שם" continues.
    """
    if last_ref is None or not has_raw_part_type(rr, "IBID"):
        return None
    candidates = [r.ref for r in rr.resolved_raw_refs if r.ref]
    if len(candidates) < 2:
        return None
    if {c.index.title for c in candidates} != {last_ref.index.title}:
        return None
    matches = [c for c in candidates if _inherits_sections(c, last_ref)]
    return matches[0] if len(matches) == 1 else None


def continues_recovered_citation(rr, ref, recovered) -> bool:
    """Whether Sefaria's reading of a "שם" continues the citation this linker recovered.

    Sefaria's private ibid history never saw a recovered citation, so right after
    "(למעלה יב טו)" it can read "(שם שם יח)" from an older Exodus 21 citation as
    Exodus 21:18. In the same book, every leading section the "שם" does not print
    must be the recovered citation's: after "(שמ"א יז)", "(שם פסוק ו)" is 17:6,
    never 14:6. When the recovered citation does not have them (a chapter, then
    "שם" alone), nothing proves the reading. Another book is left to the
    existing ibid proofs.
    """
    if not has_raw_part_type(rr, "IBID") or has_raw_part_type(rr, "NAMED"):
        return True
    if ref.index.title != recovered.index.title:
        return True
    printed = sum(1 for part in rr.raw_entity.raw_ref_parts
                  if getattr(getattr(part, "type", None), "name", None) == "NUMBERED")
    kept = len(ref.sections) - printed
    return kept <= 0 or (len(recovered.sections) >= kept
                         and list(ref.sections[:kept]) == list(recovered.sections[:kept]))


def _pick_ref(rr, last_ref=None):
    """Return the single target Ref for a resolved citation, or None to drop it."""
    if (
        not has_raw_part_type(rr, "RELATIVE")
        and getattr(getattr(rr, "context_type", None), "name", None) == "CURRENT_BOOK"
    ):
        return None
    if rr.is_ambiguous:
        ibid_ref = _ibid_candidate(rr, last_ref)
        if ibid_ref is not None:
            return ibid_ref
        if not _BAVLI_CONVENTION:
            return None
        cands = [r.ref for r in rr.resolved_raw_refs if r.ref]
        return disambiguate_bavli(cands)
    return rr.ref if rr.ref else None


# The clause names a Mishnah (or a work numbered like it) rather than the Gemara:
# "במשנה (ברכות ו, ב)", "ובירושלמי (ברכות ו, ב)", "ברע"ב (ברכות ו, ב)".
_BAVLI_MISHNAH_CUE_RE = re.compile(
    r"(?<![א-ת])[ובדלהכש]{0,3}(?:משנ[הת]|משנתנו|משניות|מתני(?:תין)?|מתני['׳]|מתנ['׳]|ירושלמי|ירוש['׳]|ירו['׳]"
    r"|תוספתא|תוספתות|פיה[\"״]מ|פיהמ[\"״]ש|פירוש\s+המשני|ברטנורא|ברטנורה|רע[\"״]ב|תוי[\"״]ט|תויו[\"״]ט"
    r"|תוספות\s+יו[\"״]ט|תפארת\s+ישראל|מלאכת\s+שלמה)(?![א-ת])")
# Its own title says the source is built on the Mishnah, the Yerushalmi or the Tosefta:
# "X על (ה)משנה/משניות/ירושלמי/תוספתא", an edition of one, or a commentary named for it.
_MISHNAH_SOURCE_TITLE_RE = re.compile(
    r"(?:^|\s)(?:על\s+)?(?:ה)?(?:משניות|ירושלמי|תוספתא)(?![א-ת])|על\s+(?:ה)?משנה(?![א-ת])|^משנה\s+ראשונה"
    r"|תפארת\s+ישראל|תוספות\s+יו[\"״]?ט|מלאכת\s+שלמה|ברטנורא|ברטנורה|רע[\"״]ב|תוי[\"״]ט|פני\s+משה|קרבן\s+העדה"
    r"|מראה\s+הפנים|שיירי\s+קרבן|חסדי\s+דוד|מנחת\s+ביכורים|מנחת\s+בכורים|פירוש\s+המשניות")


def _tractate_key(title: str) -> str:
    return re.sub(r"[^a-z]", "", title.lower())


def _mishnah_based_source(source_ref, source_title) -> bool:
    """A Mishnah/Yerushalmi/Tosefta commentary (by its catalog, or by its own title).

    Their writers number the Mishnah's chapters and mishnayot, so "(ברכות ו, ב)"
    there is not evidence of a daf, whatever words follow it.
    """
    categories = list(getattr(getattr(source_ref, "index", None), "categories", None) or ())
    if categories[:1] in (["Mishnah"], ["Tosefta"]) or categories[:2] == ["Talmud", "Yerushalmi"]:
        return True
    return bool(_MISHNAH_SOURCE_TITLE_RE.search(_plain_quotes(source_title or "")))


def _qe_plain(tokens):
    """Quotation tokens with every content word weighing one (a number too), as _qe_holds_run reads them."""
    return [None if token is None else (token[0], bool(token[1])) for token in tokens]


def _qe_before_proves(before, ref) -> bool:
    """Whether the words just before a citation are a quotation of ``ref`` that ends at it.

    "... עשאוה כמצולה שאין בה דגים (ברכות ט ב)": a tight run of _QE_PROOF content
    words (one of them long) whose last word is among the last _QE_BEFORE_REACH
    words before the citation. Words further back tell the story, not the source.
    """
    if not before or not _qe_may_prove(before):
        return False
    target = _qe_target(ref)
    if target is None:
        return False
    words = [i for i, token in enumerate(before) if token is not None]
    reach = set(words[-_QE_BEFORE_REACH:])
    return any(run[0] >= _QE_PROOF and run[1] >= 1 and run[5] >= _QE_PROOF_LONG and i in reach
               for run, _j, i in _qe_runs(before, target, "free"))


def _qe_holds_before(before, ref) -> bool:
    """Whether ``ref`` holds more than one content word of a run that ends at the citation."""
    if not before:
        return False
    target = _qe_target(ref)
    if target is None:
        return False
    plain = _qe_plain(before)
    words = [i for i, token in enumerate(plain) if token is not None]
    reach = set(words[-_QE_BEFORE_REACH:])
    return any(run[0] > 1 and i in reach for run, _j, i in _qe_runs(plain, target, "free"))


def _qe_mishnah_holds(after, before, mishnah) -> bool:
    """Whether the Mishnah holds words of the quotation at a citation, so they may be quoted from it.

    A run of two content words where the quotation begins (after the citation) or
    ends (before it), or a run as strong as a proof anywhere in either.
    """
    if after and _qe_holds_run(after, mishnah):
        return True
    if _qe_holds_before(before, mishnah):
        return True
    return any(tokens and quote_evidence(_qe_plain(tokens), mishnah, anchored="free").score >= _QE_PROOF
               for tokens in (after, before))


def _amud_marked_numeral(rr, content) -> bool:
    """Whether a lone daf numeral carries an amud mark inside its bracket: "[חולין ו'.]", "(סנה' ה':)".

    "." and ":" mark amud a and b; no mishnah is numbered by them. The mark must
    follow the numeral at once, and the numeral stand inside an open "(" or "["
    that closes after it: a period after the bracket ends a sentence.
    """
    parts = list(getattr(rr.raw_entity, "raw_ref_parts", ()) or ())
    if len(parts) != 2:
        return False
    raw_start = rr.raw_entity.span.range[0]
    numeral_end = raw_start + parts[1].span.range[1]
    mark = re.match(r"['׳]?[.:]", content[numeral_end:numeral_end + 2])
    if mark is None:
        return False
    head = content[max(0, raw_start - 40):numeral_end]
    tail = content[numeral_end + mark.end():numeral_end + mark.end() + 80]
    opened = max(head.rfind("("), head.rfind("[")) > max(head.rfind(")"), head.rfind("]"))
    shut = re.search(r"[()\[\]]", tail)
    return opened and shut is not None and shut.group() in ")]"


def quoted_bavli_reading(rr, content, citation_starts=(), source_ref=None, source_title=""):
    """The Bavli daf of a citation the resolver also reads as its tractate's Mishnah, proved by quotation.

    "(ברכות ו, ב) כל אדם שיש בו יראת שמים" is both Berakhot 6b and Mishnah Berakhot
    6:2, and the drop policy loses it. Most writers mean the daf, but the address
    alone never says so. Only positive evidence decides: the words quoted right after
    it (quote_chooses: the daf proves them, the Mishnah holds no run of them) or right
    before it (a run ending at the citation, _qe_before_proves), or an amud mark on a
    lone daf numeral inside its bracket ("[חולין ו'.]", _amud_marked_numeral). A Mishnah that holds
    a run of either quotation, a chapter-shaped address ("(פ' ט')"), a clause or a
    source that names the Mishnah, the Yerushalmi or the Tosefta, a writer who owns
    the address (citation_local_attribution), an "שם", a
    relative word or a third reading all leave it ambiguous (dropped, as before).
    """
    if not getattr(rr, "is_ambiguous", False) or getattr(rr, "resolution_failed", False):
        return None
    readings = [r for r in getattr(rr, "resolved_raw_refs", ()) or () if getattr(r, "ref", None) is not None]
    if len(readings) != 2 or any(getattr(r, "context_type", None) is not None for r in readings):
        return None
    bavli = [r.ref for r in readings if _bavli_tractate_itself(r.ref.index)]
    mishnah = [r.ref for r in readings if r.ref.index.title.startswith("Mishnah ")
               and list(getattr(r.ref.index, "categories", None) or ())[:1] == ["Mishnah"]
               and getattr(r.ref.index, "dependence", None) is None]
    if len(bavli) != 1 or len(mishnah) != 1:
        return None
    bavli, mishnah = bavli[0], mishnah[0]
    if _tractate_key(mishnah.index.title[len("Mishnah "):]) != _tractate_key(bavli.index.title):
        return None
    if not _quote_narrowable(bavli):
        return None  # a chapter's range ("(פ' ט')"), never one daf
    parts = list(getattr(rr.raw_entity, "raw_ref_parts", ()) or ())
    kinds = [getattr(getattr(part, "type", None), "name", None) for part in parts]
    if len(parts) < 2 or kinds[0] != "NAMED" or any(kind != "NUMBERED" for kind in kinds[1:]):
        return None
    if any(_CHAPTER_LEAD_RE.match(_alias_text(part.text)) for part in parts[1:]):
        return None
    start, end = rr.raw_entity.span.range
    if _BAVLI_MISHNAH_CUE_RE.search(" ".join(clause_before(content, start)) + " " + _plain_quotes(content[start:end])):
        return None
    if _mishnah_based_source(source_ref, source_title):
        return None
    if citation_local_attribution(content, start, end):
        # "ופי' התוס' וראשונים בשט"מ (כתובות ג')": a named writer's place, which a
        # new recovery never turns into a Gemara link (as for text-rebuilt citations).
        return None
    stop = next((at for at in citation_starts if at >= end), None)
    after = quote_after_citation(content, end, stop)
    before = quote_before_citation(content, start)
    if _qe_mishnah_holds(after, before, mishnah):
        return None  # the words may be quoted from the Mishnah
    if quote_chooses(after, mishnah, [bavli]) is not None or _qe_before_proves(before, bavli):
        return bavli
    if (_amud_marked_numeral(rr, content) and _WHOLE_DAF_RE.match(bavli.normal())
            and len(getattr(mishnah, "sections", ()) or ()) == 1
            and (sum(1 for token in after if token is not None and token[1]) < _QE_PROOF
                 or _qe_holds_run(after, bavli))):
        # "[חולין ו'.]": the whole daf. Words quoted after it that the daf does not
        # hold contradict the printed address ("(ב"ב ה'.) אין לך צדיק וצדיק שאינו
        # נכוה מחופתו של חברו" is 75a): then nothing is linked.
        return bavli
    return None


def _alias_text(text: str) -> str:
    """A NAMED part or title spelling, compared exactly (no prefix stripping)."""
    return (_NIQQUD_RE.sub("", _HTML_TAG_RE.sub("", text or ""))
            .replace("׳", "'").replace("״", '"').strip())


@functools.lru_cache(maxsize=4096)
def _index_he_aliases(title: str) -> frozenset:
    """Every Hebrew spelling the linker accepts as the complete name of one work.

    Index titles plus the titles of its match-template terms (joined in order).
    A template whose combinations would be unbounded contributes nothing, so an
    alias can be missing but never invented.
    """
    from sefaria.model import library
    from sefaria.model.schema import NonUniqueTerm

    index = library.get_index(title)
    aliases = {_alias_text(t) for t in index.all_titles("he")}
    for template in index.nodes.get_match_templates():
        options = []
        for slug in template.term_slugs:
            term = NonUniqueTerm.init(slug)
            options.append(sorted({_alias_text(t) for t in term.get_titles("he")}) if term else [])
        size = 1
        for option in options:
            size *= len(option)
        if 0 < size <= 4096:
            aliases.update(" ".join(combo) for combo in itertools.product(*options))
    aliases.discard("")
    return frozenset(aliases)


def _prefix_stripped_names(name: str) -> list[str]:
    """The names Sefaria's trie also tries after removing one Hebrew prefix."""
    from sefaria.utils.hebrew import get_prefixless_inds

    return [name[i:] for i in get_prefixless_inds(name)]


def _is_tanakh_book(index) -> bool:
    categories = list(getattr(index, "categories", None) or ())
    return (len(categories) == 2 and categories[0] == "Tanakh"
            and categories[1] in ("Torah", "Prophets", "Writings")
            and not getattr(index, "dependence", None)
            and not getattr(index, "base_text_titles", None))


def exact_alias_ref(rr, content=None, source_ref=None, ref_factory=None):
    """The one candidate whose complete name is the printed abbreviation.

    Sefaria also reads a title after stripping a Hebrew prefix, so ``דבר' כג יא``
    is both Deuteronomy (its listed alias ``דבר'``) and ``ד`` + ``בר'`` (Genesis),
    and the drop policy loses it (Otzaria/otzaria#6755). This resolves only that
    collision: one NAMED part followed by plain printed numbers, exactly one candidate
    -- a book of Tanakh, without inherited context -- spells the whole name, and
    every other candidate is a different work reached only through a stripped
    prefix. Two complete readings (``מ"ב``: II Kings / Mishnah Berurah) stay
    ambiguous and are dropped. The citation must stand inside a short
    parenthesis (Sefat Emet's running "במד' ג' מתנות" is "במדרש, שלש מתנות"), and
    the words adjoining it must not prove another verse: Chemdat Yamim prints
    ``(שמ"א ה,י)`` after a quotation of I Kings 5:10, Mechokekei Yehudah
    ``(דבר' טו א)`` before one of Deuteronomy 16:1. A citation the writer hands
    to a commentator ("וכן פירש"י ז"ל (דבר' יא ל)") or to his own explanation
    is not a verse link either.
    """
    if not getattr(rr, "is_ambiguous", False) or getattr(rr, "resolution_failed", False):
        return None
    if content is None or not _inside_parenthesis(content, *rr.raw_entity.span.range):
        return None
    parts = list(getattr(getattr(rr, "raw_entity", None), "raw_ref_parts", ()) or ())
    kinds = [getattr(getattr(part, "type", None), "name", None) for part in parts]
    if len(parts) < 2 or kinds[0] != "NAMED" or any(kind != "NUMBERED" for kind in kinds[1:]):
        return None
    # Plain numbers only: in "(שמ״א פ״ג)" after "עיין בע״ח" the name is Etz Chaim's
    # gate 41 and "פ״ג" its chapter, not I Samuel 3.
    if not all(_plain_number(part.text) for part in parts[1:]):
        return None
    name = _alias_text(parts[0].text)
    resolved = [r for r in getattr(rr, "resolved_raw_refs", ()) if getattr(r, "ref", None) is not None]
    if len(resolved) < 2 or not name:
        return None
    try:
        complete = [r for r in resolved if name in _index_he_aliases(r.ref.index.title)]
        if len(complete) != 1:
            return None
        winner = complete[0]
        if getattr(winner, "context_type", None) is not None or not _is_tanakh_book(winner.ref.index):
            return None
        target = _alias_full_address(winner.ref, content, *rr.raw_entity.span.range)
        if target is None:
            return None
        stripped = _prefix_stripped_names(name)
        for other in resolved:
            if other is winner:
                continue
            if other.ref.index.title == winner.ref.index.title or not any(
                    alias in _index_he_aliases(other.ref.index.title) for alias in stripped):
                return None
        open_at, close_end = _citation_bounds(content, *rr.raw_entity.span.range)
        before, after, lead = _adjoining_words(content, open_at, close_end)
        # Words after the sentence closes quote nothing of this citation ("(שמ"א ט, כ).
        # וזה דבר ..." is not I Kings 9:15); a quotation its colon opens does. Every
        # comparison below reads the same words.
        after = _sentence_words(content, open_at, close_end, after)
        quoted = _verse_quote_length(target, before, after)
        # A rival reading prints the same numbers: "(שמ"א ט, כ)" read as I Kings is 9:20,
        # not chapter 9.
        for other in resolved:
            if other is winner or not _is_tanakh_book(other.ref.index):
                continue
            rival = _alias_full_address(other.ref, content, *rr.raw_entity.span.range)
            if rival is not None and _verse_quote_length(rival, before, after) >= max(2, quoted + 1):
                return None
        if (_quote_contradicts(target, before, after,
                               after_ends=_ends_at_next_citation(content, close_end, after),
                               before_closed=_closed_by_ellipsis(lead),
                               quoted_word=_quoted_word_before(content, open_at))
                or (targum_quote_ref(target, content, open_at, close_end, ref_factory) is None
                    and alias_attributed_ref(target, content, open_at, close_end, source_ref, ref_factory) is False)):
            return None
    except Exception as error:
        if not _is_catalog_miss(error):
            raise  # a missing catalog entry proves nothing; database failures fail the book
        return None
    return target


def _alias_verse_tail(content, start, end):
    """(verse, end of its numeral) when a chapter citation's parenthesis closes on ", <verse>", else None.

    The recognizer reads "ט, כ" as two addresses, and Sefaria splits them into the
    chapter "שמ"א ט" and a lone "כ" (chapter 9 and chapter 20 of one list), so the
    alias candidate is a chapter although the writer printed a verse.
    """
    bounds = _bracket_pair(content, start, end)
    if bounds is None:
        return None
    match = _ALIAS_VERSE_TAIL_RE.match(content, end)
    if match is None or match.end() != bounds[1]:
        return None
    verse = _plain_number(match.group(1))
    return None if verse is None else (verse, match.end(1))


def _alias_full_address(ref, content, start, end):
    """The alias candidate with every number its parenthesis prints, or None.

    A chapter followed by ", <verse>" becomes that verse, which must exist; any other
    numeral left between the chapter and ")" is an address this reading lost
    ("(שמ"א ט, כ-כא)"), and a chapter link would hide it. A complete verse followed
    by a remark ("(שמ"א כא יד, עי' רש"י ז"ל)") is kept as printed.
    """
    if len(ref.sections) != 1:
        return ref
    bounds = _bracket_pair(content, start, end)
    if bounds is None:
        return ref
    tail = _alias_verse_tail(content, start, end)
    if tail is None:
        rest = _QUOTE_HTML_TAG_RE.sub(" ", content[end:bounds[1] - 1])
        return None if re.search(r"[א-ת]", rest) else ref
    try:
        verse = ref.subref(tail[0])
    except Exception as error:
        if isinstance(error, (ValueError, IndexError)) or _is_catalog_miss(error) or any(
                cls.__name__ == "InputError" for cls in type(error).__mro__):
            return None
        raise
    return verse if target_has_text(verse) else None


def _sentence_tail(content, open_at, close_end, *, colon_opens=False):
    """The text after a parenthesis that still belongs to the sentence holding it.

    The sentence ends at ".", ":", "?", "!" or another bracket. A colon right after the
    parenthesis opens the quotation the citation introduces instead, when the word
    before it announces Scripture ("משום דכתיב (שמ"ב כג ה): ערוכה בכל ושמורה",
    Kushiyot) or a quotation mark follows it ("כמו שנאמר (...): "כל העם הנותר""), or
    always, ``colon_opens``.
    """
    tail = content[close_end:close_end + 400]
    if tail.rfind("<") > tail.rfind(">"):
        tail = tail[:tail.rfind("<")]
    tail = _QUOTE_HTML_TAG_RE.sub(" ", tail)
    start = 0
    colon = re.match(r"\s*:\s*", tail)
    if colon is not None:
        lead = hebrew_quote_words(_QUOTE_HTML_TAG_RE.sub(" ", content[max(0, open_at - 200):open_at]))
        if (colon_opens or (lead and _SCRIPTURE_WORD_RE.fullmatch(lead[-1]))
                or tail[colon.end():colon.end() + 1] in "\"'״׳“”„"):
            start = colon.end()
    stop = re.search(r"[.:?!()\[\]]", tail[start:])
    return tail[start:start + stop.start()] if stop else tail[start:]


def _sentence_prefix(content, open_at, *, from_bracket=False):
    """The text before a parenthesis that belongs to the sentence holding it.

    The sentence begins after the last ".", ":", "?" or "!"; other parentheses inside
    it (their addresses) are dropped, or, ``from_bracket``, it begins after the last.
    """
    prefix = content[max(0, open_at - 2000):open_at]
    if open_at > 2000 and ">" in prefix and ("<" not in prefix or prefix.index(">") < prefix.index("<")):
        prefix = prefix[prefix.index(">") + 1:]
    prefix = re.split(r"[.:?!]", _QUOTE_HTML_TAG_RE.sub(" ", prefix))[-1]
    if from_bracket:
        return prefix[max(prefix.rfind(mark) for mark in "()[]") + 1:]
    return re.sub(r"[(\[][^()\[\]]*[)\]]", " ", prefix)


def _citation_heading(content, open_at):
    """The bold heading the citation stands under: the last "<b>...</b>" closed before it.

    Gur Aryeh's "<b>והלא יפת הוא הגדול.</b> כמו שהוכיח ..." names what the line explains;
    in a line of several headings (Siftei Chakhamim) only the nearest is the citation's.
    """
    heading = ""
    for found in re.finditer(r"<b>(.*?)</b>", content[:open_at], re.S):
        # A heading opens the line or follows a sentence's end; bold inside one is emphasis.
        before = _QUOTE_HTML_TAG_RE.sub(" ", content[:found.start()]).strip()
        if not before or before[-1] in ".:":
            heading = found.group(1)
    return heading


def _sentence_words(content, open_at, close_end, after, *, colon_opens=False):
    """``after`` (see _adjoining_words) cut where the sentence holding the parenthesis ends."""
    return list(after[:len(hebrew_quote_words(_sentence_tail(content, open_at, close_end,
                                                             colon_opens=colon_opens)))])


def alias_address_end(rr, content, ref):
    """The end of the printed address an :func:`exact_alias_ref` verse was read from."""
    start, end = rr.raw_entity.span.range
    printed = sum(1 for part in rr.raw_entity.raw_ref_parts
                  if getattr(getattr(part, "type", None), "name", None) == "NUMBERED")
    tail = _alias_verse_tail(content, start, end)
    if tail is None or printed != 1 or len(ref.sections) != 2 or ref.sections[-1] != tail[0]:
        return end
    return tail[1]


def alias_attributed_ref(verse, content, open_at, close_end, source_ref, ref_factory):
    """:func:`attributed_commentary_ref` for an :func:`exact_alias_ref` citation (no source: never located)."""
    before, after, _lead = _adjoining_words(content, open_at, close_end)
    # The sentence's words only, as in exact_alias_ref: "וכן כתב (דבר' ו ג)." hands the verse to
    # a writer whatever the next sentence quotes; "וכן כתב (דבר' ו ג): ושמעת ישראל" quotes it.
    after = _sentence_words(content, open_at, close_end, after, colon_opens=True)
    names = []
    attribution = _citation_attribution(content, open_at, verse, before, after, names, close_end=close_end)
    if source_ref is None and names and set(names) <= _SUPERCOMMENTARY_TITLES:
        return None  # "שכתב הרב" with no source to tell whose: the verse, as before
    if source_ref is None:
        # A passive "שהתבאר" says nothing of whose words, where nothing tells the source.
        return (None if attribution is None or attribution.startswith("promise") or attribution.endswith("-passive")
                else False)
    return attributed_commentary_ref(attribution, names, verse, source_ref, ref_factory,
                                     context=(content, open_at, close_end, verse))


def has_raw_part_type(rr, type_name: str) -> bool:
    parts = getattr(getattr(rr, "raw_entity", None), "raw_ref_parts", ())
    return any(getattr(getattr(part, "type", None), "name", None) == type_name for part in parts)


# An anthology's section headed by one of these works ("<h4>תלמוד ירושלמי</h4>" in
# אספקלריה) cites it by its own numbering: "(ברכות לג א)" is the Yerushalmi's Vilna daf,
# "(שבת ה כא)" Hilkhot Shabbat 5:21, "(כלאים פרק ה)" the Tosefta's chapter. A Talmud or
# Mishnah reading of them is another work; nothing maps those numbers back safely.
_HEADING_WORKS = {"תלמוד ירושלמי": "Jerusalem Talmud ", "ירושלמי": "Jerusalem Talmud ",
                  "משנה תורה": "Mishneh Torah, ", 'רמב"ם': "Mishneh Torah, ", "תוספתא": "Tosefta "}


def heading_work_contradicts(label, ref, ref_factory=None, lead="") -> bool:
    """Whether a Talmud/Mishnah/Tosefta target contradicts the work its section heading names.

    A tractate the heading's work does not have ("(נגעים יב ה)" under "תלמוד ירושלמי")
    is that tractate's own Mishnah, and a cross-reference ("ראה גם ר' יוסי שבת קיח ב")
    may point anywhere: both keep their link. ``lead`` is the bracket's text before
    the citation.
    """
    prefix = _HEADING_WORKS.get((label or "").strip())
    index = getattr(ref, "index", None)
    if prefix is None or index is None:
        return False
    title = getattr(index, "title", "") or ""
    if title.startswith(prefix) or _top_category(index) not in ("Talmud", "Mishnah", "Tosefta"):
        return False
    if re.search(r"(?:^|[\s,(\[])ו?(?:ראה|עיין|עי'|ע')(?:\s|$)", _plain_quotes(lead)):
        return False
    if prefix != "Mishneh Torah, " and ref_factory is not None:
        tractate = re.sub(r"^(?:Mishnah |Tosefta )", "", title)
        try:
            ref_factory(prefix + tractate)
        except Exception as error:
            if isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError)) or _is_catalog_miss(error):
                return False  # the heading's work has no such tractate
            raise
    return True


def _bracket_lead(content: str, start: int) -> str:
    """The text a citation's bracket holds before it ("" outside brackets)."""
    opening = max(content.rfind("(", 0, start), content.rfind("[", 0, start))
    closing = max(content.rfind(")", 0, start), content.rfind("]", 0, start))
    return content[opening + 1:start] if opening > closing else ""


# "ע"ז" abbreviates Avodah Zarah, but the NER's part tagger can type it RELATIVE
# (as if it were "על זה"): "ואמרו ז"ל (ע"ז כד.)".
_AVODAH_ZARAH_RELATIVE_RE = re.compile(r'[בד]?ע"ז')
_AVODAH_ZARAH_TITLES = frozenset({"Avodah Zarah", "Mishnah Avodah Zarah"})
# "(ע"ז ה ג)" is the Mishnah only after a Mishnah word; otherwise Rambam, Rosh or Yerushalmi
# use the same chapter-and-halakha shape.
_AZ_MISHNAH_OPENER_RE = re.compile(r'(?:^|\s)(?:[ודכ]{0,3}תנן|ו?ב?משנה|[ודכב]{0,3}מתני\'?|[ודכ]{0,2}מתניתין|ו?שנינו)(?=\s|$)')
# A citation, not "על זה ב' דברים": a "דף" word or an amud mark ("כד.", "י"ג ע"א", "יח, ב", "יב א").
_AZ_DAF_FORM_RE = re.compile(r'^דף\s|(?<!\')[.:]$|\sע"[אב]$|[\s,][אב]\'?$')
_AZ_LOOK_WORD = r'(?:ו?(?:עיין|עי\'|ע\'|ראה)|כמ"ש|כדאיתא)'
# "ואו"ש (ע"ז ח)", "(הל' ע"ז ח)": Hilkhot Avodah Zarah of Mishneh Torah or a code, not the tractate.
_AZ_CODE_WORDS = frozenset({"הל'", "הלכות", "הלכה", 'או"ש', 'כ"מ', 'כס"מ', 'מ"מ', 'לח"מ', 'מל"מ', 'ראב"ד',
                            "השגות", 'רמב"ם', "טור", 'ב"י', 'שו"ע', 'ש"ע', 'יו"ד', 'סמ"ג',
                            "ירושלמי", "ירוש'", "ירו'", "תוספתא", 'רא"ש', 'אשר"י', 'גרי"ז', 'פר"ח', 'תוי"ט'})
# Words that introduce a source: "ועי' ע"ז מ"ד ע"ב", "וכדאמרו ע"ז י' ב'".
_AZ_SOURCE_WORDS = frozenset({"עי'", "עיין", "ע'", "ראה", "איתא", "אי'", "מבואר", "אמר", "אמרו", "אמרינן", "אמרי'",
                              "כזה", 'מ"ש', "תניא", "גרסינן"})
# A heading over the line that names another work: "(ע"ז יח ב)" under "תלמוד ירושלמי" is its Vilna daf.
_AZ_OTHER_WORK_LABEL_RE = re.compile(r'ירושלמי|משנה תורה|רמב"ם|תוספתא')


def _az_plain(text: str) -> str:
    return " ".join(_NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", text))).replace(
        "\u201d", '"').replace("\u201c", '"').split())


def avodah_zarah_misread_relative(rr, content: str, label=None) -> bool:
    """"(ע"ז כד.)": the NER typed the tractate's abbreviation RELATIVE.

    The resolver still read Avodah Zarah, so the citation is named, not relative.
    It must be only "ע"ז" and the address the resolver read; every candidate must
    be the tractate (or its Mishnah), and the printed number must be its daf (or
    chapter). "ד' ע"ב" may be daf 72 as well as 4b, so it stays unread. The words
    must be a citation's: inside brackets ("(ע"ז יח)", "(עי' ע"ז יח)"), or with
    a "דף" word or an amud mark. After a code, a Mishneh Torah commentary or another
    work ("ואו"ש (ע"ז ח)", "הל' ע"ז", "והכסף משנה [ע"ז ג ו]"), or under a heading
    ``label`` of the Yerushalmi, Mishneh Torah or Tosefta, it is not the tractate. A
    Mishnah candidate needs a Mishnah word before it ("כדתנן (ע"ז ב ג)").
    """
    if label and _AZ_OTHER_WORK_LABEL_RE.search(label):
        return False
    if getattr(rr, "resolution_failed", False) or getattr(rr, "text_rebuilt", False):
        return False
    parts = _fp_parts(rr)
    if len(parts) < 2 or parts[0][0] != "RELATIVE" or any(kind != "NUMBERED" for kind, _ in parts[1:]):
        return False
    if not _AVODAH_ZARAH_RELATIVE_RE.fullmatch(_az_plain(parts[0][1])):
        return False
    candidates = candidate_refs(rr)
    if not candidates or any(getattr(getattr(ref, "index", None), "title", None) not in _AVODAH_ZARAH_TITLES
                             for ref in candidates):
        return False
    start, end = rr.raw_entity.span.range
    before = _az_plain(content[max(0, start - 40):start])
    words = [word.strip(".,:;") for word in before.replace("(", " ").replace("[", " ").split()[-3:]]
    if (any(form in _AZ_CODE_WORDS for word in words for form in _fp_prefixless(word))
            or re.search(r'(?:^|\s)ו?ה?כסף משנה$', " ".join(words))):
        return False
    if any(ref.index.title != "Avodah Zarah" for ref in candidates) and not _AZ_MISHNAH_OPENER_RE.search(
            " ".join(re.split(r'[.:;]', before)[-1].split()[-6:])):
        return False
    address = _az_plain(" ".join(text for _, text in parts[1:]))
    tokens = [token for token in (token.strip(".:,") for token in address.split()) if token]
    if tokens and tokens[0] == "דף":
        tokens = tokens[1:]
    elif len(tokens) > 1 and tokens[0] == "ד'":
        return False  # "ד' ע"ב": daf 72 or daf 4b
    letters = re.sub(r"[^א-ת]", "", tokens[0]) if tokens else ""
    if not _is_canonical_numeral(letters):
        return False
    number = _numeral(letters)
    for ref in candidates:
        sections = getattr(ref, "sections", None) or ()
        printed = (sections[0] + 1) // 2 if ref.index.title == "Avodah Zarah" and sections else (
            sections[0] if sections else None)
        if printed != number:
            return False
    # An amud mark printed right after the span: "ע"ז כד." (not the full stop after "ב'").
    attached = re.match(r'[.:]', content[end:end + 1]) and not address.endswith("'")
    opened = re.search(rf'[(\[]\s*(?:{_AZ_LOOK_WORD}\s*)?$', before)
    if _AZ_DAF_FORM_RE.search(address) or attached:
        # Outside brackets "ותירץ ע"ז כ"ה ע"א" may still be "על זה": a "דף" word, a word
        # that introduces a source, or the start of a clause must precede it.
        return bool(opened or address.startswith("דף ") or not before or before[-1] in ".:;,)]"
                    or any(form in _AZ_SOURCE_WORDS for form in _fp_prefixless(before.split()[-1])))
    after = _az_plain(content[end:end + 12])
    return bool(opened) and after[:1] in (")", "]")


# RELATIVE parts that point nowhere: "ע"פ"/"עפ"י" (according to), "ע"ע" (see further),
# "ז"ל" after a writer's name, "להדיא" (explicitly).
_NON_DIRECTIONAL_RELATIVE = frozenset({'ע"פ', 'עפ"י', 'ע"ע', 'וע"ע', 'ז"ל', 'להדיא', 'ולהדיא'})


def non_directional_relative_ref(linker, rr, context_ref):
    """(Ref, (start, end)) of a failed citation read without its non-directional RELATIVE part.

    "(ע"פ ברכות ח.)", "ע"ע גיטין יח.", "הרמב"ם ז"ל בפ"ג מהלכות תשובה": the NER typed a
    word that says nothing of where the citation is RELATIVE, and the resolver failed
    on it. A title must follow the word, the rest must hold an address, and it must
    resolve alone, unambiguously and not into the current book. A leading word is
    left out of the anchor.
    """
    raw = rr.raw_entity
    parts = list(raw.raw_ref_parts)
    at = [i for i, part in enumerate(parts) if part.type.name == "RELATIVE"]
    if len(at) != 1 or _az_plain(getattr(parts[at[0]], "text", "")) not in _NON_DIRECTIONAL_RELATIVE:
        return None
    rest = parts[:at[0]] + parts[at[0] + 1:]
    kinds = [part.type.name for part in rest]
    # A title must follow the word: "ופירש"י ע"פ מה שאמרו" is no address of Rashi's.
    if (not set(kinds) <= _PAREN_ADDRESS_TYPES or "NUMBERED" not in kinds
            or not any(part.type.name == "NAMED" for part in parts[at[0] + 1:])):
        return None
    from sefaria.model.linker.ref_part import RawRef

    span = raw.span
    if at[0] == 0:
        try:
            span = raw.subspan(slice(1, None))
        except AssertionError:  # Sefaria's own guard for part/token misalignment
            return None
        rest = [part.realign_to_new_raw_ref(raw.span, span) for part in rest]
    resolved = linker._ref_resolver.resolve_raw_ref(context_ref, RawRef(span, raw.lang, rest))
    if resolved is None or resolved.is_ambiguous or getattr(resolved, "ref", None) is None:
        return None
    if getattr(getattr(resolved, "context_type", None), "name", None) == "CURRENT_BOOK":
        return None
    return resolved.ref, span.range


_PAREN_ADDRESS_TYPES = {"NAMED", "NUMBERED", "DH"}
# A chapter locator: "בפרק X", "בפ' X", "בריש X", "בסוף X", "בס"פ X", "ר"פ X".
_CHAPTER_LEAD_RE = re.compile(r"^ו?[במ]?(?:פרק|פ['׳]|ריש|סוף|ס[\"״]פ|ר[\"״]פ|רפ[\"״]|ספ[\"״])(?![א-ת])")


def _locates_only(part) -> bool:
    # A commentator or book named before "(" is the work cited, so it must not be dropped.
    return part.type.name == "RELATIVE" or (
        part.type.name == "NAMED" and bool(_CHAPTER_LEAD_RE.match(_HTML_TAG_RE.sub("", part.text).strip())))


def parenthesized_address_parts(raw_entity, content: str, *, any_lead: bool = False) -> int | None:
    """Index of the first part inside the citation's one "(", or None.

    The parts before it must only locate the address ("בריש מרובה", "בפרק דלקמן"),
    unless ``any_lead``, and those inside must spell a title and an address on their
    own ("ב״ק דף סג:").
    """
    raw_start, raw_end = raw_entity.span.range
    text = content[raw_start:raw_end]
    if text.count("(") != 1 or ")" in text:
        return None
    paren = text.index("(")
    parts = list(raw_entity.raw_ref_parts)
    first = next((i for i, part in enumerate(parts) if part.span.range[0] > paren), None)
    if not first or any(part.span.range[1] > paren for part in parts[:first]):
        return None
    address = [part.type.name for part in parts[first:]]
    if not set(address) <= _PAREN_ADDRESS_TYPES or not (
            any_lead or all(_locates_only(part) for part in parts[:first])):
        return None
    if "NAMED" not in address or "NUMBERED" not in address:
        return None
    return first


def _related_works(one, other) -> bool:
    """Whether two indexes are one work, one comments on the other, or one names the other."""
    titles = (one.title, other.title)
    bases = [set(getattr(index, "base_text_titles", None) or ()) for index in (one, other)]
    return (titles[0] == titles[1] or titles[0] in bases[1] or titles[1] in bases[0]
            or bool(bases[0] & bases[1])
            or any(re.search(rf"(?:^|\s){re.escape(a)}(?:\s|$)", b) for a, b in (titles, titles[::-1])))


_NIQQUD_RE = re.compile(r"[\u0591-\u05c7]")
_QUOTE_INTRO_RE = re.compile(r"(?<![א-ת])(?:ו?שנאמר|דכתיב|כדכתיב|שהרי\s+הוא\s+אומר)(?![א-ת])")
# A '>' inside a quoted HTML attribute does not end its tag. Attribute text
# must never become positive quotation evidence after stripping half a tag.
_QUOTE_HTML_TAG = r'''<(?:"[^"]*"|'[^']*'|[^'">])*>'''
_QUOTE_HTML_TAG_RE = re.compile(_QUOTE_HTML_TAG)
_QUOTE_CLOSE_RE = re.compile(rf"(?:\s|{_QUOTE_HTML_TAG})*\)")


def hebrew_quote_words(text: str) -> tuple[str, ...]:
    """Words for exact quotation evidence; never used to change stored offsets."""
    import html

    plain = html.unescape(_QUOTE_HTML_TAG_RE.sub(" ", text)).replace("־", " ")
    def object_pronoun(match):
        word = match.group()
        bare = _NIQQUD_RE.sub("", word)
        # Quoters spell אֹתָם as אותם. Retain the vowel distinction from אַתֶּם
        # ("you"); deleting arbitrary ו/י would conflate unrelated words.
        if bare in {"אתם", "אתן", "אתו", "אתה"} and re.match(r"א[\u0591-\u05c7]*\u05b9", word):
            return "או" + bare[1:]
        return word
    plain = re.sub(r"[א-ת\u0591-\u05c7]+", object_pronoun, plain)
    plain = _NIQQUD_RE.sub("", plain)
    return tuple(re.findall(r"[א-ת]+", plain))


@functools.lru_cache(maxsize=1024)
def _hebrew_ref_words(normal: str) -> tuple[str, ...]:
    from sefaria.model import Ref

    return hebrew_quote_words(Ref(normal).text("he").as_string())


@functools.lru_cache(maxsize=64)
def _hebrew_book_quote_text(title: str) -> str:
    words = _hebrew_ref_words(title)
    return " " + " ".join(words) + " " if len(words) <= 100_000 else ""


def _unique_quote(title, words):
    corpus = _hebrew_book_quote_text(title)
    quote = " " + " ".join(words) + " "
    at = corpus.find(quote)
    # Count overlapping occurrences too; adjacent quotations share a boundary space.
    return at >= 0 and corpus.find(quote, at + 1) < 0


@functools.lru_cache(maxsize=1)
def _tanakh_quote_books() -> tuple:
    from sefaria.model import library

    # Include every base book, so a repeated phrase in another biblical book
    # cannot manufacture evidence for one of the resolver's remembered books.
    indexes = library.get_indexes_in_category("Tanakh", include_dependant=False, full_records=True)
    titles = sorted(index.title for index in indexes if list(index.categories) in (
        ["Tanakh", "Torah"], ["Tanakh", "Prophets"], ["Tanakh", "Writings"]))
    # The category also contains complex ancillary works that cannot be read at
    # book level. An incomplete base corpus cannot establish global uniqueness.
    if len(titles) != 39:
        return ()
    books = tuple((title, _hebrew_book_quote_text(title)) for title in titles)
    return books if all(corpus.strip() for _title, corpus in books) else ()


_QUOTE_OCCURRENCE_CORPUS = None
_QUOTE_OCCURRENCE_CACHE = collections.OrderedDict()
_QUOTE_WORD_BOOKS = None
_QUOTE_INDEX_MIN_QUERIES = 32


def _quote_candidate_books(quote, books):
    """A superset of books containing an exact space-delimited quotation.

    One bit per book keeps the index proportional to the immutable vocabulary,
    rather than the number of queries. It proves only that all words occur in
    a book; the original substring scan still decides order and multiplicity.
    Noncanonical strings retain the full scan, including partial-word queries.
    """
    global _QUOTE_WORD_BOOKS
    words = quote.split(' ')
    if len(words) < 3 or words[0] or words[-1] or not all(words[1:-1]):
        return (1 << len(books)) - 1
    if _QUOTE_WORD_BOOKS is None:
        # A tiny working set is already served by the LRU; avoid charging it
        # for an index that would never amortize its construction.
        if len(_QUOTE_OCCURRENCE_CACHE) < _QUOTE_INDEX_MIN_QUERIES:
            return (1 << len(books)) - 1
        index = {}
        for ordinal, (_title, corpus) in enumerate(books):
            bit = 1 << ordinal
            for word in set(corpus.split(' ')):
                if word:
                    index[word] = index.get(word, 0) | bit
        _QUOTE_WORD_BOOKS = index
    candidates = (1 << len(books)) - 1
    for word in words[1:-1]:
        candidates &= _QUOTE_WORD_BOOKS.get(word, 0)
        if not candidates:
            break
    return candidates


def _tanakh_quote_occurrences(quote):
    """Exact indexed and bounded memoization of the complete-corpus scan.

    Duplicate occurrences within one book deliberately appear twice. Corpus
    identity is checked on each call, including after reloads and test fixtures;
    no final resolution or citation-history-dependent decision is cached.
    """
    global _QUOTE_OCCURRENCE_CORPUS, _QUOTE_WORD_BOOKS
    books = _tanakh_quote_books()
    if books is not _QUOTE_OCCURRENCE_CORPUS:
        _QUOTE_OCCURRENCE_CACHE.clear()
        _QUOTE_WORD_BOOKS = None
        _QUOTE_OCCURRENCE_CORPUS = books
    if quote in _QUOTE_OCCURRENCE_CACHE:
        _QUOTE_OCCURRENCE_CACHE.move_to_end(quote)
        return _QUOTE_OCCURRENCE_CACHE[quote]
    found = []
    candidates = _quote_candidate_books(quote, books)
    for ordinal, (title, corpus) in enumerate(books):
        if not (candidates & (1 << ordinal)):
            continue
        at = corpus.find(quote)
        if at >= 0:
            found.append(title)
            if corpus.find(quote, at + 1) >= 0:
                found.append(title)
    result = tuple(found)
    if len(quote) <= 2048:
        _QUOTE_OCCURRENCE_CACHE[quote] = result
        if len(_QUOTE_OCCURRENCE_CACHE) > 4096:
            _QUOTE_OCCURRENCE_CACHE.popitem(last=False)
    return result


def adjoining_quote_words(content, start, end):
    # Keep a complete short quotation (sometimes two verses), but never borrow
    # evidence across another parenthesized citation or from HTML attributes.
    prefix = _QUOTE_HTML_TAG_RE.sub(" ", content[:start]).rstrip(" ([")
    cut = max(prefix.rfind(mark) for mark in "()[]")
    before = hebrew_quote_words(prefix[cut + 1:])[-24:]
    tail = content[end:]
    close = _QUOTE_CLOSE_RE.match(tail)
    after = hebrew_quote_words(tail[close.end():])[:8] if close else ()
    return before, after


def unquoted_clause_words(words, phrases):
    """Keep potential work names outside the positively identified quoted words.

    Biblical words such as 'בית' also begin book titles. Only words covered by
    an exact, globally unique four-word quotation lose their title reading.
    Original tokens (including author acronyms) are retained everywhere else.
    """
    normalized = [(word, i) for i, token in enumerate(words) for word in hebrew_quote_words(token)]
    quoted = set()
    for phrase in phrases:
        size = len(phrase.split())
        for j in range(len(normalized) - size + 1):
            if " " + " ".join(word for word, _i in normalized[j:j + size]) + " " == phrase:
                quoted.update(i for _word, i in normalized[j:j + size])
    return [word for i, word in enumerate(words) if i not in quoted]


class _TextRebuiltCitation:
    is_ambiguous = False
    resolution_failed = False
    context_type = None
    text_rebuilt = True

    def __init__(self, raw, ref):
        self.raw_entity, self.ref = raw, ref


def recoverable_citations(linker, citations, content, source_ref=None, ref_factory=None):
    """Recover chapter-led Bavli addresses and independently explicit Bible lists.

    Every group must resolve without source or ibid context. No commentator,
    relative address, range, or omitted title is stripped to manufacture a group.
    Rebuilt groups pass through the ordinary record/offset validation below and
    never enter the legacy ibid history.
    """
    citations = tuple(citations)
    for rr in citations:
        chapter_dapim = explicit_chapter_dapim(linker, rr, content, source_ref, ref_factory)
        if chapter_dapim:
            old_end = rr.raw_entity.span.range[1]
            new_end = chapter_dapim[-1].raw_entity.span.range[1]
            if new_end > old_end and any(
                    other is not rr and other.raw_entity.span.range[0] < new_end
                    and other.raw_entity.span.range[1] > old_end for other in citations):
                chapter_dapim = ()  # another recognized citation owns the added address
        if chapter_dapim:
            # Preserve the original successful citation's history reset. Only
            # the first split address owns it; later members are new citations.
            chapter_dapim[0].resets_emitted_history = not getattr(rr, "resolution_failed", False)
            yield from chapter_dapim
            continue
        folded = split_folded_daf_list(rr, content, ref_factory)
        if folded:
            # "זבחים (י"א א', י"ג ב')": its printed amudim, not the resolver's folded one.
            folded[0].resets_emitted_history = True
            yield from folded
            continue
        rebuilt = (split_explicit_verses(linker, rr, content)
                   or split_shared_chapter_verses(linker, rr, content, ref_factory)
                   if getattr(rr, "resolution_failed", False) else ())
        yield from rebuilt or (rr,)


def parenthesized_rif_daf(linker, rr, content, source_ref, ref_factory):
    """Rif's editorial '(דף ה.)' addresses the declared base tractate.

    This does not give Rif Bavli pagination: relative addresses, citations of
    Rif itself, other writers/tractates, and unparenthesized numbers stay out.
    """
    index = getattr(source_ref, 'index', None)
    if (ref_factory is None or getattr(index, 'collective_title', None) != 'Rif'
            or not getattr(index, 'dependence', None)):
        return None
    parts = rr.raw_entity.raw_ref_parts
    if len(parts) != 1 or parts[0].type.name != 'NUMBERED':
        return None
    start, end = rr.raw_entity.span.range
    anchor = _NIQQUD_RE.sub('', _plain_quotes(content[start:end]))
    match = re.fullmatch(_DAF_ADDRESS, anchor)
    if match is None or match['prefix'] != 'דף ' or not match['mark']:
        return None
    if not (re.search(r'\(\s*$', _QUOTE_HTML_TAG_RE.sub(' ', content[:start]))
            and re.match(r'\s*\)', _QUOTE_HTML_TAG_RE.sub(' ', content[end:]))):
        return None
    bases = [title for title in getattr(index, 'base_text_titles', ())
             if _is_bavli_tractate_title(title, ref_factory)]
    if len(bases) != 1:
        return None
    target = _address_ref(match, bases[0], ref_factory)
    if target is None or not target_has_text(target):
        return None
    words = clause_before(content, start)
    if (any(relative in ' '.join(words) for relative in ('לעיל', 'לקמן', 'להלן'))
            or citation_local_attribution(content, start, end)
            or commentary_qualifier_after(content, end)
            or postfix_interpretation_qualifier(content, end)
            or clause_names_elsewhere(linker, words, target, bases[0])):
        return None
    # A previous parenthesized address does not end an explicitly named work:
    # "ובשבת (דף ג.) ... ובהמשך (דף ה.)" may still address Shabbat.
    # Inspect this paragraph through the current address, so an explicitly
    # printed return to the base tractate can supersede the foreign work too.
    printed_works = preceding_printed_tractates(content, end, include_direct_addresses=True)
    if printed_works and printed_works != {bases[0]}:
        return None
    # The resolver borrows titles from its earlier ibid history even when this
    # absolute editorial address prints no "שם". Those inferred titles are not
    # textual evidence against Rif's declared base. Keep rejecting contradictory
    # candidates supported independently of that history.
    candidates = rr.resolved_raw_refs if rr.is_ambiguous else (rr,)
    if any(candidate.ref.index.title not in (index.title, bases[0])
           or list(candidate.ref.sections) != list(target.sections)
           or list(candidate.ref.toSections) != list(target.toSections)
           for candidate in candidates if candidate.ref is not None
           and getattr(getattr(candidate, 'context_type', None), 'name', None) != 'IBID'):
        return None
    if (not getattr(rr, 'resolution_failed', False) and not rr.is_ambiguous
            and rr.ref.normal() == target.normal()):
        return None  # an already correct citation keeps its established history
    return target


def split_shared_chapter_verses(linker, rr, content, ref_factory):
    """A Bible title, one chapter and an ascending list of separately printed verses.

    Resolve the title and first complete address without book/ibid context. Every
    remaining token must be a canonical numeral in the same chapter with text.
    Keep separate raw spans; never interpret a range, prose or a second title as
    an omitted chapter. A malformed member rejects the whole proposed list.
    """
    raw = rr.raw_entity
    parts = list(raw.raw_ref_parts)
    if (ref_factory is None or not 5 <= len(parts) <= 14
            or [part.type.name for part in parts] != ['NAMED'] + ['NUMBERED'] * (len(parts) - 1)):
        return ()
    start, end = raw.span.range
    if (citation_local_attribution(content, start, end)
            or postfix_interpretation_qualifier(content, end)):
        return ()
    if (content[start:start + parts[0].span.range[0]].strip(' \t\n([')
            or content[start + parts[-1].span.range[1]:end].strip(' \t\n)]')):
        return ()
    for left, right in zip(parts, parts[1:]):
        gap = content[start + left.span.range[1]:start + right.span.range[0]]
        if not re.fullmatch(r'\s+', _HTML_TAG_RE.sub('', gap)):
            return ()
    tokens = [_NIQQUD_RE.sub('', _plain_quotes(part.text)) for part in parts[1:]]
    if not all(re.fullmatch(_GERESH_NUMERAL, token) for token in tokens):
        return ()
    letters = [re.sub(r'[^א-ת]', '', token) for token in tokens]
    if not all(_is_canonical_numeral(token) for token in letters):
        return ()
    chapter, *verses = [_numeral(token) for token in letters]
    if any(left >= right for left, right in zip(verses, verses[1:])):
        return ()
    from sefaria.model.linker.ref_part import RawRef

    span = raw.subspan(slice(0, 3))
    first = RawRef(span, raw.lang, [part.realign_to_new_raw_ref(raw.span, span) for part in parts[:3]])
    resolved = linker._ref_resolver.resolve_raw_ref(None, first)
    if (resolved is None or resolved.is_ambiguous or resolved.ref is None
            or getattr(resolved, 'context_type', None) is not None):
        return ()
    ref = resolved.ref
    if (_top_category(ref.index) != 'Tanakh' or getattr(ref.index, 'dependence', None)
            or list(ref.sections) != [chapter, verses[0]] or ref.toSections != ref.sections):
        return ()
    # Short aliases and two-number lists can encode a volume/chapter instead:
    # "שמו' ב' ח' י\"ד" means II Samuel 8:14, not Exodus 2:8,14.
    # Require a complete Hebrew index title, not the linker's shorter terms.
    nodes = getattr(ref.index, 'nodes', None)
    title = _NIQQUD_RE.sub('', _plain_quotes(_HTML_TAG_RE.sub('', parts[0].text)))
    titles = getattr(nodes, 'all_node_titles', lambda _lang: ())('he')
    if (re.search(r'''["']''', title) or not any(
            title == prefix + _NIQQUD_RE.sub('', _plain_quotes(alias))
            for alias in titles for prefix in _LEAD_PREFIXES)):
        return ()
    # In a one-chapter book these can instead be verse numbers with no printed
    # chapter. Likewise "פרקים" explicitly introduces chapters, not verses.
    # An unidentified translation cannot be rebuilt as the base Bible.
    lengths = getattr(nodes, 'lengths', ()) or ()
    combined = letters[0] + letters[1]
    if (_is_canonical_numeral(combined)
            and (not lengths or _numeral(combined) <= lengths[0])):
        return ()  # "דברים כ ד י יב" can instead mean chapter כד, verses י יב
    words = [_NIQQUD_RE.sub('', word) for word in clause_before(content, start)]
    if (lengths and lengths[0] == 1
            or any(re.fullmatch(r'ו?[בכלמד]?פרקים', word) for word in words)
            or any(re.fullmatch(r'ו?[בכלמדשה]{0,2}תרג(?:ום|ם|מ[והםן]?|ומ[והםן]?|ומא)', word)
                   for word in words[-4:])
            or any(re.fullmatch(r'ו?[בכלמד]?(?:באור|ביאור|פירוש)[יי]?', word)
                   for word in words)
            or clause_names_elsewhere(linker, words, ref, ref.index.title)):
        return ()
    result = []
    for i, verse in enumerate(verses):
        try:
            target = ref_factory(f'{ref.index.title} {chapter}:{verse}')
        except Exception as error:
            if isinstance(error, (ValueError, IndexError)) or any(
                    cls.__name__ == 'InputError' and cls.__module__ == 'sefaria.system.exceptions'
                    for cls in type(error).__mro__):
                return ()
            raise
        if (list(target.sections) != [chapter, verse] or target.toSections != target.sections
                or not target_has_text(target)):
            return ()
        indices = slice(0, 3) if i == 0 else slice(i + 2, i + 3)
        span = raw.subspan(indices)
        aligned = [part.realign_to_new_raw_ref(raw.span, span) for part in parts[indices]]
        result.append(_TextRebuiltCitation(RawRef(span, raw.lang, aligned), target))
    return tuple(result)


def split_explicit_verses(linker, rr, content):
    raw = rr.raw_entity
    parts = list(raw.raw_ref_parts)
    groups = []
    for i, part in enumerate(parts):
        if part.type.name == "NAMED":
            if not groups or parts[groups[-1][-1]].type.name == "NUMBERED":
                groups.append([])
        if not groups or part.type.name not in ("NAMED", "NUMBERED"):
            return ()
        groups[-1].append(i)
    if not 2 <= len(groups) <= 4:
        return ()
    for group in groups:
        kinds = [parts[i].type.name for i in group]
        if kinds != ["NAMED", "NUMBERED", "NUMBERED"]:
            return ()
    raw_start = raw.span.range[0]
    for left, right in zip(groups, groups[1:]):
        gap = content[raw_start + parts[left[-1]].span.range[1]:raw_start + parts[right[0]].span.range[0]]
        if not re.fullmatch(r"\s*[,;]\s*", gap):
            return ()
    from sefaria.model.linker.ref_part import RawRef

    rebuilt = []
    for group in groups:
        try:
            span = raw.subspan(slice(group[0], group[-1] + 1))
        except AssertionError:
            return ()
        aligned = [parts[i].realign_to_new_raw_ref(raw.span, span) for i in group]
        smaller = RawRef(span, raw.lang, aligned)
        resolved = linker._ref_resolver.resolve_raw_ref(None, smaller)
        if (resolved is None or resolved.is_ambiguous or resolved.ref is None
                or getattr(resolved, "context_type", None) is not None):
            return ()
        ref = resolved.ref
        numbers = [_NIQQUD_RE.sub("", _plain_quotes(parts[i].text)) for i in group[1:]]
        if not all(re.fullmatch(_GERESH_NUMERAL, token) for token in numbers):
            return ()
        letters = [re.sub(r"[^א-ת]", "", token) for token in numbers]
        if (_top_category(ref.index) != "Tanakh" or getattr(ref.index, "dependence", None)
                or len(ref.sections) != 2 or list(ref.sections) != list(ref.toSections)
                or not all(_is_canonical_numeral(token) for token in letters)
                or list(ref.sections) != [_numeral(token) for token in letters]
                or ref.is_empty()):
            return ()
        rebuilt.append(_TextRebuiltCitation(smaller, ref))
    return tuple(rebuilt)


def quoted_tanakh_address(ref, content: str, start: int, end: int, *, absorbed_lead=False,
                         allow_introduced=True) -> bool:
    """Positive evidence for a dropped explicit verse or an inherited verse address.

    Four consecutive words must occur in the addressed text and uniquely in its
    book, excluding shared formulas such as "וידבר ה' אל משה". An absorbed
    lead additionally needs an explicit quotation introducer, or must itself be
    part of the quotation ("ויקרא (בראשית א ה) אלהים לאור יום"). A nearby author's
    name is not a quotation introducer. No fuzzy matching or alternate address is
    used: a printed wrong address is never silently repaired.
    """
    if (_top_category(ref.index) != "Tanakh" or getattr(ref.index, "dependence", None)
            or not 1 <= len(ref.sections) <= 2 or list(ref.sections) != list(ref.toSections)):
        return False
    expected = _hebrew_ref_words(ref.normal())
    if len(expected) < 4:
        return False
    before = hebrew_quote_words(content[:start])[-16:]
    tail = content[end:]
    close = _QUOTE_CLOSE_RE.match(tail)
    after = hebrew_quote_words(tail[close.end():])[:16] if close else ()

    def matches(words):
        return any(tuple(words[i:i + 4]) == expected[j:j + 4]
                   and _unique_quote(ref.index.title, words[i:i + 4])
                   for i in range(len(words) - 3) for j in range(len(expected) - 3))

    if not absorbed_lead:
        # At an ibid anchor, only the immediately adjoining quoted words count.
        return matches(before[-8:]) or matches(after[:8])
    raw = content[start:end]
    if "(" not in raw:
        return False
    opening = start + raw.index("(")
    lead = hebrew_quote_words(content[start:opening])
    prefix = _NIQQUD_RE.sub("", _plain_quotes(content[:opening]))
    intros = list(_QUOTE_INTRO_RE.finditer(prefix))
    if allow_introduced and intros:
        following = prefix[intros[-1].end():].strip()
        raw_lead = _NIQQUD_RE.sub("", _plain_quotes(content[start:opening]))
        raw_intros = list(_QUOTE_INTRO_RE.finditer(raw_lead))
        raw_lead = raw_lead[raw_intros[-1].end():].strip() if raw_intros else raw_lead
        if following == raw_lead and matches(after[:8]):
            return True
    # The whole absorbed lead is quoted text, not a preceding work's name.
    return bool(lead and len(lead) <= 3 and len(after) >= 3 and any(
        lead + after[:4 - len(lead)] == expected[i:i + 4]
        and _unique_quote(ref.index.title, lead + after[:4 - len(lead)])
        for i in range(len(expected) - 3)))


def lead_names_other_works(linker, raw, first: int, ref, content: str | None = None) -> bool:
    """Whether the parts before ``first`` (the parenthesis) stay outside the citation of ref.

    The NER may join words before the parenthesis to the citation in it ("בנדה (ויקרא
    טו יט)", "בספר הישר בפרק זה בורר (סנהדרין דף כד.)", Otzaria/otzaria#3453, #3450).
    A Bible address needs an adjoining, distinctive quotation. Its lead must itself
    be quoted words, or complete unrelated titles after an explicit quotation
    introducer. A Bavli address needs complete unrelated titles plus a chapter that
    contains it. Unknown words and unfinished titles ("ירושלמי", "רש\"י") do not
    prove that a lead can be discarded. Existing chapter-only locators are handled
    separately by parenthesized_address.
    """
    if _top_category(ref.index) != "Tanakh" and not _bavli_tractate_itself(ref.index):
        return False
    from sefaria.model.linker.ref_part import LEAF_TRIE_ENTRY

    trie = linker._ref_resolver.get_ref_part_title_trie()
    tanakh = _top_category(ref.index) == "Tanakh"
    if tanakh:
        if content is None or not quoted_tanakh_address(
                ref, content, *raw.span.range, absorbed_lead=True):
            return False
        if quoted_tanakh_address(ref, content, *raw.span.range,
                                absorbed_lead=True, allow_introduced=False):
            return True  # the entire lead is part of the actual quoted verse
    placed = False
    works = {}
    for part in raw.raw_ref_parts[:first]:
        text = _NIQQUD_RE.sub("", _plain_quotes(part.text))
        if part.type.name == "RELATIVE":
            continue
        if part.type.name in ("NAMED", "NUMBERED") and _CHAPTER_LEAD_RE.match(text):
            if any(chapter.overlaps(ref) for chapter in named_chapters(text, ref)):
                placed = True
            elif part.type.name == "NUMBERED":
                return False
            # A named chapter phrase only narrows the address (see parenthesized_address).
            continue
        if part.type.name != "NAMED":
            return False
        if not tanakh:
            chapters = named_chapters(text, ref)
            if chapters:
                if not any(chapter.overlaps(ref) for chapter in chapters):
                    return False
                placed = True
                continue
        if tanakh:
            text = _QUOTE_INTRO_RE.sub("", text).strip()
            if not text:
                continue
        titles, _ = trie.get_continuations(text, allow_partial=False)
        if titles is None:
            return False  # the trie is incomplete, especially for commentary aliases
        named = {}
        for node in (titles[LEAF_TRIE_ENTRY] if LEAF_TRIE_ENTRY in titles else ()):
            try:
                index = node.ref().index
            except Exception:
                continue
            named[index.title] = index
        if not named:
            return False
        works.update(named)
    category = _top_category(ref.index)
    return (tanakh or placed) and not any(
        _related_works(work, ref.index) or (tanakh and getattr(work, "dependence", None))
        or (not placed and _top_category(work) == category)
        for work in works.values())


def _top_category(index):
    return (list(getattr(index, "categories", None) or ()) or [None])[0]


def parenthesized_address(linker, rr, content: str, context_ref):
    """(Ref, (start, end), chapters, alias) of a failed citation's parenthesized address, resolved alone.

    The NER joins a chapter phrase the resolver cannot read to an explicit address in
    parentheses; the address alone is unambiguous (Otzaria/otzaria#2490). Any other lead
    must pass :func:`lead_names_other_works`. The chapters the
    phrase names that overlap it may narrow it, but never drop it: authors use some
    chapter names for other chapters than Sefaria ("דיני ממונות בתרא" for "זה בורר").
    ``alias`` is true when only :func:`exact_alias_ref` decided the address: Sefaria's
    own "שם" history never saw it (``לקמן (שמ"א יז ג)``, then ``(שם שם יח)``).
    """
    raw = rr.raw_entity
    first = parenthesized_address_parts(raw, content, any_lead=True)
    if first is None:
        return None
    from sefaria.model.linker.ref_part import RawRef

    try:
        span = raw.subspan(slice(first, None))
    except AssertionError:  # Sefaria's own guard for part/token misalignment
        return None
    parts = [part.realign_to_new_raw_ref(raw.span, span) for part in raw.raw_ref_parts[first:]]
    resolved = linker._ref_resolver.resolve_raw_ref(context_ref, RawRef(span, raw.lang, parts))
    if resolved is None:
        return None
    # The address alone may hit the same prefix collision as a whole citation.
    target = exact_alias_ref(resolved, content) if resolved.is_ambiguous else resolved.ref
    if target is None:
        return None
    # "כמבואר לקמן (שמ"א ט, כ)": the verse the alias read is anchored with the chapter.
    span_range = (span.range[0], alias_address_end(resolved, content, target)) if resolved.is_ambiguous else span.range
    if getattr(getattr(resolved, "context_type", None), "name", None) == "CURRENT_BOOK":
        return None
    raw_start, raw_end = raw.span.range
    text = content[raw_start:raw_end]
    lead = text[raw.raw_ref_parts[0].span.range[0]:text.index("(")]
    phrase = ()
    if not all(_locates_only(part) for part in raw.raw_ref_parts[:first]) and not lead_names_other_works(
            linker, raw, first, target, content):
        # Otzaria/otzaria#7372: "דבהמוכר בית (ב"ב דף סו.)", "בזבחים פ' ב"ש (זבחים דף מה:)".
        close = content.find(")", span.range[0])
        address = content[span.range[0]:close if close >= 0 else len(content)]
        phrase = None if resolved.is_ambiguous or _phrase_attributed(content, raw_start, lead, close) else (
            chapter_phrase_chapters(lead, target, address))
        if phrase is None:
            return None
    chapters = tuple(c for c in named_chapters(lead, target) if c.overlaps(target))
    chapters += tuple(c for c in phrase if all(c.normal() != k.normal() for k in chapters))
    return target, span_range, chapters, bool(resolved.is_ambiguous)


# -- A neutral word before a bracketed address ("בפסוק (דברים ז, יב)") ----------
#
# The NER joins a word that names no work to the explicit address after it
# ("הש"ס (ב"ב קמא, א)", "במדרש [שמו"ר א, כז]", "הה"ד (תהלים קל"ו י')"), sometimes
# with the bracket itself ("בפסוק ("). Tried only after every other recovery
# failed. Each closed list fits only its own kind of target: "במדרש (תהלים יח, ו)"
# is Midrash Tehillim, "בזוהר (שמות ...)" the Zohar; a writer or another work in the
# clause before owns the address.
_NEUTRAL_LEAD_RES = {
    'verse': re.compile(r'ו?[בהמל]?ה?פסוק|ו?ה?ה"ד|ו?עה"[פכ]|ו?(?:כד|ד|ו)?כתיב|ו?ש?נאמר|ו?שנא\''),
    'gemara': re.compile(r'ו?[דמבכ]?ה?(?:ש"ס|גמ\'|גמרא|תלמוד|תלמודא|סוגיא|סוגיין)'),
    'mishnah': re.compile(r'ו?[דמבכ]?ה?(?:משנה|משנתנו|מתני\'|מתניתין)|ו?(?:כד|ד)?תנן|ו?ש?שנינו'),
    'midrash': re.compile(r'ו?[דמבכ]?ה?(?:מדרש|מד\'|מדרשים)'),
    'generic': re.compile(
        r'ו?(?:עיין|עי\'|ע\'|עיי\'|יעויין|ראה|עוד)|ו?(?:כד|ד|מד)?(?:איתא|אי\'|אמרינן|אמרי\')'
        r'|ו?(?:ש|כד|ד)?אמרו|ו?(?:כ|ד|כד)?מבואר|ו?(?:כמבו\'|מבו\')|ו?(?:ע"פ|עפ"י)|ו?[כד]?(?:חז"ל|רז"ל)'),
}
_NEUTRAL_IBID_RE = re.compile(r'ו?שם(?: שם)?')
_NEUTRAL_GENERIC_CATEGORIES = frozenset({'Tanakh', 'Mishnah', 'Tosefta', 'Midrash'})


def _neutral_lead_kind(part):
    """The kind of target a neutral lead part admits, or None."""
    text = _NIQQUD_RE.sub('', _plain_quotes(part.text)).strip(' ([')
    if part.type.name == 'IBID':
        return 'generic' if _NEUTRAL_IBID_RE.fullmatch(text) else None
    if part.type.name != 'NAMED':
        return None
    return next((kind for kind, regex in _NEUTRAL_LEAD_RES.items() if regex.fullmatch(text)), None)


def _neutral_lead_fits(kind, ref) -> bool:
    index = ref.index
    if getattr(index, 'dependence', None) or getattr(index, 'base_text_titles', None):
        return False
    category = _top_category(index)
    if kind == 'verse':
        return category == 'Tanakh'
    if kind == 'gemara':
        return bool(_bavli_tractate_itself(index))
    if kind == 'mishnah':
        return category == 'Mishnah'
    if kind == 'midrash':
        return category == 'Midrash'
    return (category in _NEUTRAL_GENERIC_CATEGORIES or bool(_bavli_tractate_itself(index))
            or list(getattr(index, 'categories', None) or ())[:2] == ['Talmud', 'Yerushalmi'])


def bracketed_address_parts(raw_entity, content: str) -> int | None:
    """Like parenthesized_address_parts(any_lead=True), for "(" or "[", glued or not.

    "בפסוק (דברים ז, יב", "במדרש [שמו"ר א, כז": the lead part may end with the bracket.
    """
    raw_start, raw_end = raw_entity.span.range
    text = content[raw_start:raw_end]
    opens = [i for i, c in enumerate(text) if c in '([']
    if len(opens) != 1 or ')' in text or ']' in text:
        return None
    paren = opens[0]
    parts = list(raw_entity.raw_ref_parts)
    first = next((i for i, part in enumerate(parts) if part.span.range[0] > paren), None)
    if not first or any(part.span.range[1] > paren + 1 for part in parts[:first]):
        return None
    address = [part.type.name for part in parts[first:]]
    if not set(address) <= _PAREN_ADDRESS_TYPES or "NAMED" not in address or "NUMBERED" not in address:
        return None
    return first


def neutral_parenthesized_address(linker, rr, content: str, context_ref):
    """(Ref, (start, end), chapters, False) of a failed citation's bracketed address, or None.

    The lead parts are neutral words that fit the address's work, or (for a Bavli
    address) a chapter phrase of its own tractate (chapter_phrase_chapters); the
    clause before names no writer, work or other tractate. Only when the address
    resolves alone and unambiguously, outside the current book.
    """
    raw = rr.raw_entity
    first = bracketed_address_parts(raw, content)
    if first is None:
        return None
    lead_parts = raw.raw_ref_parts[:first]
    kinds = [_neutral_lead_kind(part) for part in lead_parts]
    rest = ' '.join(_NIQQUD_RE.sub('', _plain_quotes(part.text)).strip(' ([')
                    for part, kind in zip(lead_parts, kinds) if kind is None)
    raw_start, raw_end = raw.span.range
    clause, _ = _paren_daf_clause(content, raw_start)
    if any(_paren_daf_owned_word(word) and not re.search(r'[א-ת]["״][א-ת]', word) for word in clause) or (
            rest and (_phrase_writer_words(_phrase_tokens(rest)) or any(
                _paren_daf_owned_word(word) and not re.search(r'[א-ת]["״][א-ת]', word)
                for word in _phrase_tokens(rest)))):
        return None  # a writer or another work owns the address
    from sefaria.model.linker.ref_part import RawRef

    try:
        span = raw.subspan(slice(first, None))
    except AssertionError:
        return None
    parts = [part.realign_to_new_raw_ref(raw.span, span) for part in raw.raw_ref_parts[first:]]
    resolved = linker._ref_resolver.resolve_raw_ref(context_ref, RawRef(span, raw.lang, parts))
    if resolved is None or resolved.is_ambiguous or resolved.ref is None:
        return None
    if getattr(getattr(resolved, "context_type", None), "name", None) == "CURRENT_BOOK":
        return None
    target = resolved.ref
    text = content[raw_start:raw_end]
    bracket = min(i for i in (text.find('('), text.find('[')) if i >= 0)
    chapters = ()
    if not rest:
        if not all(_neutral_lead_fits(kind, target) for kind in kinds):
            return None
    else:
        # "גמרא פ' הניזיקין (גיטין נו, א)": the rest must place the daf in its own tractate.
        if not _bavli_tractate_itself(target.index) or any(
                kind is not None and not _neutral_lead_fits(kind, target) for kind in kinds):
            return None
        close = content.find(')' if text[bracket] == '(' else ']', raw_start + bracket)
        if _phrase_attributed(content, raw_start, rest, close):
            return None
        address = content[raw_start + bracket:close if close >= 0 else len(content)]
        chapters = chapter_phrase_chapters(rest, target, address)
        if chapters is None:
            return None
    own = frozenset()
    if _bavli_tractate_itself(target.index):
        books = _fused_daf_books()
        alias_map = _paren_daf_pattern(books)[2]
        own = alias_map.get(target.index.title, frozenset())
        if any(_paren_daf_other_tractate(word, alias_map[''] - own) for word in clause):
            return None
    if any(_paren_daf_owned_word(word, own) or _paren_daf_author_title(clause, i) for i, word in enumerate(clause)):
        return None
    if clause and clause_names_a_work(linker, clause + _phrase_tokens(rest), getattr(target.index, 'title', None)):
        return None
    return target, span.range, chapters, False


# -- A chapter phrase before a parenthesized Bavli address (Otzaria/otzaria#7372) --
#
# "וקשה דבהמוכר בית (ב"ב דף סו.)": the NER joins a chapter name that Sefaria spells
# otherwise ("המוכר את הבית") to the explicit address, and the whole citation fails.
# The parenthesis is complete on its own; the lead only has to be shown to name a
# place in that same tractate and nothing else: no commentator, other work, ibid or
# stray word. chapter_phrase_chapters reads the lead as
#     [genre word]* [the tractate itself] [chapter locator]* [chapter name] [ד+the tractate]
# ("בגמרא", "ובזבחים", "בפ'", "ב"ש"). A name Sefaria knows must contain the address;
# a printed abbreviation, truncation, spelling or numeral is matched word by word
# within the tractate's own chapters only (_phrase_name_chapters).
_PHRASE_GENRES = frozenset({
    "גמרא", "גמ'", "גמ", "תלמוד", "בבלי", "ש\"ס", "משנה", "משנת", "מתני'", "מתניתין",
    "ברייתא", "בריית'", "מימרא", "סוגיא", "סוגיין", "הדיא",
})
_PHRASE_GENRE_PREFIXES = ("", "ו", "ב", "ה", "ד", "מ", "ל", "וב", "וה", "וד", "ומ", "דב", "דה", "בה", "מה", "ובה", "ודה")
_PHRASE_WORD_PREFIXES = ("", "ו", "ב", "מ", "ד", "ל", "וב", "ומ", "וד", "דב", "דמ", "ודב", "ודמ")
_PHRASE_LOCATOR_RE = re.compile(r'^ו?ד?[במ]?(?:פרק|פ\'|ר"פ|ס"פ|ריש|סוף|שי?להי)$')
_PHRASE_ORDINAL_LOCATOR_RE = re.compile(r'^ו?ד?[במ]?(?:[רס]?פ"[א-ת]{1,2}|[רס]?פ\'[א-ת])$')
_PHRASE_ORDINAL_WORDS = frozenset({
    "קמא", "ראשון", "שני", "שלישי", "רביעי", "חמישי", "ששי", "שישי", "שביעי", "שמיני", "תשיעי",
    "עשירי", "בתרא", "אחרון",
})
_PHRASE_NUMERAL_WORDS = {
    "א'": ("אחד", "אחת"), "ב'": ("שני", "שתי", "שנים", "שניים", "שתים"),
    "ג'": ("שלשה", "שלושה", "שלש", "שלוש"), "ד'": ("ארבעה", "ארבע"),
    "ה'": ("חמשה", "חמישה", "חמש"), "ו'": ("ששה", "שישה", "שש"), "ז'": ("שבעה", "שבע"),
    "ח'": ("שמונה",), "ט'": ("תשעה", "תשע"), "י'": ("עשרה", "עשר"),
}
# Words too common to show by themselves that a lead names a chapter.
_PHRASE_WEAK_WORDS = frozenset({
    "את", "על", "כל", "אין", "אלו", "אילו", "הן", "זה", "מי", "יש", "לא", "אם", "ר'", "רבי",
    "קמא", "בתרא", "שני", "אחד", "בית", "יום", "דם", "הכל", "כיצד", "ואלו", "אחר", "אמר",
})
_PHRASE_SKIPPABLE = frozenset({"את", "על", "מן", "של", "ו"})
# Words that name a writer or another work: never part of an unknown chapter name.
_PHRASE_WORK_WORDS = frozenset({
    "תוספות", "תוספתא", "ירושלמי", "ירושלמית", "מרדכי", "ספרי", "ספרא", "מכילתא", "מדרש", "זוהר",
    "פירוש", "פירושו", "פי'", "הגהות", "הגה", "חידושי", "חדושי", "חידושיו", "חדושיו", "שיטה", "תשובה",
    "תשובות", "ספר", "ספרו", "רבינו", "רבנו", "הרב", "פוסקים", "גאונים", "שם",
})
_PHRASE_CHAPTER_WORDS_RE = re.compile(r'(?:^|\s)(?:בבלי|גמרא|גמ\'|ש"ס|תלמוד|פרק|פ\'|ר"פ|ס"פ)(?:\s|$)')


def _phrase_word(word: str) -> str:
    """A word compared without its article, the vowel letters ו/י and a plural's final ן/ם."""
    word = word.replace("'", "")
    if len(word) > 3 and word.startswith("ה"):
        word = word[1:]
    word = word[:1] + re.sub("[וי]", "", word[1:])
    return word[:-1] + "ם" if len(word) > 3 and word.endswith("ן") else word


_PHRASE_WEAK_FORMS = frozenset(_phrase_word(w) for w in _PHRASE_WEAK_WORDS)


def _phrase_tokens(lead: str) -> list[str]:
    plain = _NIQQUD_RE.sub("", _plain_quotes(lead)).replace("[", "").replace("]", "")
    return [t.strip(",.;:") for t in plain.split() if t.strip(",.;:")]


def _phrase_unprefixed(token: str, prefixes=_PHRASE_WORD_PREFIXES):
    return [token[len(p):] for p in prefixes if token.startswith(p) and len(token) - len(p) >= 2]


@functools.lru_cache(maxsize=4096)
def _phrase_bare_names(spelled) -> tuple:
    """The chapter's own names as word lists, without locator words or ordinals."""
    names = []
    for name in sorted(spelled):
        if _PHRASE_CHAPTER_WORDS_RE.search(name) or re.fullmatch(r'[רס]?פ"[א-ת]{1,2}|[א-ת]{1,2}\'?|[א-ת]"[א-ת]', name):
            continue
        names.append(tuple(name.split()))
    return tuple(names)


@functools.lru_cache(maxsize=128)
def _phrase_other_tractates(title: str):
    """(aliases, full chapter names, chapter-name first words) of every other Bavli tractate."""
    aliases, names, firsts = set(), set(), set()
    for other, other_aliases, chapters in _bavli_chapter_books():
        if other == title:
            continue
        aliases.update(_plain_quotes(a) for a in other_aliases)
        for _, spelled in chapters:
            for name in _phrase_bare_names(frozenset(spelled)):
                names.add(" ".join(name))
                firsts.add(_phrase_word(name[0]))
    return frozenset(aliases), frozenset(names), frozenset(firsts)


def _phrase_match(words: list[str], name: list[str]) -> bool | None:
    """Whether every printed word occurs in order in a chapter name (None: no match).

    True when the match is distinctive: a full name, an abbreviation spanning words,
    or a word that is not among _PHRASE_WEAK_WORDS.
    """
    def step(i, j, strong):
        if i == len(words):
            return strong or (j == len(name) and len(words) == len(name) > 1)
        word = words[i]
        for k in range(j, len(name)):
            # The first printed word may skip leading words ("האומנין" for "השוכר את האומנין"),
            # a later one only a particle ("המוכר בית" for "המוכר את הבית").
            if k > j and i and any(w not in _PHRASE_SKIPPABLE for w in name[j:k]):
                break
            options = []
            if _phrase_word(word) == _phrase_word(name[k]):
                options.append((k + 1, _phrase_word(word) not in _PHRASE_WEAK_FORMS and len(_phrase_word(word)) >= 3))
            if word in _PHRASE_NUMERAL_WORDS and name[k] in _PHRASE_NUMERAL_WORDS[word]:
                options.append((k + 1, False))
            if '"' in word:
                letters = word.replace('"', "")
                span = name[k:k + len(letters)]
                if len(letters) >= 2 and len(span) == len(letters) and all(
                        w.replace("'", "")[:1] == letter for w, letter in zip(span, letters)):
                    options.append((k + len(letters), True))
            for nxt, distinctive in options:
                if step(i + 1, nxt, strong or distinctive):
                    return True
        return False

    return True if words and step(0, 0, False) else None


def _phrase_name_chapters(words: list[str], ref, *, prefixed: bool) -> tuple:
    """The chapters of ref's tractate whose name the printed words spell."""
    found = []
    firsts = _phrase_unprefixed(words[0]) if prefixed else [words[0]]
    for whole, spelled in _book_chapters(ref.index.title):
        names = _phrase_bare_names(frozenset(spelled))
        if any(_phrase_match([first, *words[1:]], name) for first in firsts for name in names):
            found.append(whole)
    return tuple(found)


def _phrase_tractate_words(tokens: list[str], aliases, prefixes) -> int:
    """How many leading tokens spell one of ``aliases`` (0: none)."""
    for alias in sorted(aliases, key=lambda a: -len(a.split())):
        size = len(alias.split())
        if len(tokens) >= size and any(
                " ".join([first, *tokens[1:size]]) == alias for first in _phrase_unprefixed(tokens[0], prefixes)):
            return size
    return 0


# A writer, a commentary or another work: whoever is named right before a chapter
# phrase owns its address ("כמו שפרש"י בפרק ר"י (ע"ז ס')", "תוס' פ"ק דב"ק ד' י"א
# ודמציעא פרק המפקיד (ב"מ לו:)"). A sage asking about the Gemara itself ("הקשה ר"ת
# דבריש הנזקין") is not listed: his words point at the Talmud's page.
_PHRASE_WRITER_RE = re.compile(
    r'^ו?(?:כד|כש|כ|ד|ב|ל|מ|ש)?ה?(?:תוס\'?|תוספות|תוספ\'|תוספתא|תו\'|רש"י|פירש"י|פרש"י|פיר"ש|פרש"ת|רשב"ם|'
    r'רי"ף|ר"ן|רא"ש|רשב"א|ריטב"א|רמב"ן|רמב"ם|ראב"ד|רא"ה|רז"ה|מרדכי|ירושלמי|ירוש\'|מהרש"א|מהרש"ל|'
    r'נ"י|נמוק"י|נמוקי|מאירי|קונטרס|קונט\'|הגהות|הגה"מ|מקובצת|שטמ"ק|שאלתות|שאילתות|עיטור|טור|בה"ג|'
    r'סמ"ג|סמ"ק|השגות|מלחמות|המאור|מכילתא|ספרי|ספרא|מדרש|זוהר|תד"ה|תוד"ה|'
    r'חידושי|חדושי|חי\'|חידושיו|חדושיו|הלכות|הל\'|פסקי|תשובות|שו"ת)$')
# Sages who write on the Talmud: they head a list of their own places ("כמו שכתב ר"ת
# ודבפרק המוכר"), though alone they may ask about the Gemara itself.
_PHRASE_LIST_WRITER_RE = re.compile(r'^ו?(?:כד|כש|כ|ד|ב|ל|מ|ש)?ה?(?:ר"ת|ר"י|ר"ח|ריב"א|ריצב"א|רשב"ם|ר"ש|ר"ם|רבינו|רבנו)$')
# A daf number with its amud mark ("ל"ו.", "קיב:"), which does not end a sentence.
_PHRASE_DAF_MARK = r'(?=[א-ת])ק?["\']?(?:ט[וז]|[יכלמנסעפצ]?["\']?[א-ט]?)["\']?[.:]'
_PHRASE_HONORIFIC_RE = re.compile(r'ז"?ל|זצ"ל|נ"ע|ע"ה|זלה"ה|שם|גם')
# A commentary's caption after the address: "(יבמות ל' ע"ב) בד"ה אשה".
_PHRASE_CAPTION_RE = re.compile(r'\s*(?:<[^>]*>\s*)*ו?(?:ב|ס|ת|תו|בתוס\'|תוס\')?ד"ה')


def _phrase_writer_words(words) -> bool:
    return any(_PHRASE_WRITER_RE.match(w) for w in words)


def _phrase_attributed(content: str, raw_start: int, lead: str, close: int) -> bool:
    """Whether a chapter-phrase lead belongs to a writer's or another work's citation.

    The words just before it (past honorifics and genre words) name a writer; the
    lead continues a list governed by one ("ודפ' החובל" after "תוס' פ' נערה דף מ"ז");
    or a commentary's caption follows the address.
    """
    if close >= 0 and _PHRASE_CAPTION_RE.match(_plain_quotes(content[close + 1:close + 24])):
        return True
    before = _NIQQUD_RE.sub("", _plain_quotes(content[max(0, raw_start - 200):raw_start]))
    clause = re.split(r"[()\[\]:;.]", before)[-1]
    # The last two words before it, past honorifics and a genre word the writer's own
    # ("ממ"ש רש"י במתניתין דפרק זה בורר"); a conjoined genre word ("וסוגיין דהכא")
    # opens a new item. "ובשאילתות דרב אחאי": a name may run on in a ד-construct.
    seen = []
    for word in reversed(_phrase_tokens(clause)):
        if _PHRASE_HONORIFIC_RE.fullmatch(word):
            continue
        if any(t in _PHRASE_GENRES for t in _phrase_unprefixed(word, _PHRASE_GENRE_PREFIXES)):
            if word.startswith("ו"):
                break
            continue
        seen.append(word)
        if len(seen) == 3 or len(seen) == 2 and not word.startswith("ד"):
            break
    if _phrase_writer_words(seen[:2]) or len(seen) == 3 and _phrase_writer_words(seen[2:]):
        return True
    tokens = _phrase_tokens(lead)
    if tokens and tokens[0].startswith("וד") and len(tokens[0]) > 3:
        # "ודפ' X" adds a place to a list; the list's head, the nearest writer or genre
        # word back in its sentence, decides whose places these are ("תוס' פ"ק דב"ק ...
        # ודמציעא", but "וסוגיין דהכא ודפ' הספינה", "דפ' חומר בקודש (...) ודפ' הרואה").
        for raw_word in reversed(before.split()[-30:]):
            word = raw_word.strip("()[],")
            # A sentence ends at "." / ":" / ";" — not at an amud mark ("ל"ו.", "כ:").
            if re.search(r"[.:;]$", word) and not re.fullmatch(_PHRASE_DAF_MARK, word):
                break
            word = word.strip(".:;")
            if _PHRASE_WRITER_RE.match(word) or _PHRASE_LIST_WRITER_RE.match(word):
                return True
            if any(t in _PHRASE_GENRES for t in _phrase_unprefixed(word, _PHRASE_GENRE_PREFIXES)):
                return False
    return False


def chapter_phrase_chapters(lead: str, ref, address: str = ""):
    """The chapters (possibly none) a chapter-phrase lead places a Bavli address in, or None.

    None rejects the lead: it holds anything besides the grammar above, its tractate
    differs, its chapter name belongs only to chapters that do not contain the
    address, or (without a locator word) the name is not one of the tractate's.
    ``address`` is the parenthesis' own text, up to its ")".
    """
    if not _bavli_tractate_itself(ref.index):
        return None
    plain_address = _plain_quotes(address)
    if re.search(r'דפי|רי"ף|רא"ש|ר"ן|מרדכי', plain_address):
        return None  # "(קידושין כ: מדפי הרי"ף)": the Rif's own pages
    if re.search(r'[.:]?\s+(?:ו?ב?(?:תוס\'|רש"י)\s+)?(?:ב|ס|ת|תו)?ד"ה', plain_address) and not re.search(
            r'(?:ושם|וע"ש|ועי\'|ועיין)[^)]*ד"ה', plain_address):
        return None  # "(גיטין דף לו. ד"ה בזמן)": a commentary's caption, not "(... ושם ד"ה)"
    if re.match(r'\(?\s*ע"ז\s+(?:ע"[אב]|א\')(?![א-ת])', plain_address):
        return None  # "(ע"ז ע"א)": daf 77 of the tractate named before, not Avodah Zarah
    # One amud or one whole daf ("(גיטין דף עח"), never a range of dapim.
    sections, to_sections = list(getattr(ref, "sections", ()) or ()), list(getattr(ref, "toSections", ()) or ())
    if ref.is_range() and not (len(sections) == len(to_sections) == 1 and sections[0] % 2
                               and to_sections[0] == sections[0] + 1):
        return None
    books = {title: (aliases, chapters) for title, aliases, chapters in _bavli_chapter_books()}
    if ref.index.title not in books:
        return None
    aliases = {_plain_quotes(a) for a in books[ref.index.title][0]}
    tokens = _phrase_tokens(lead)
    if len(tokens) == 1 and '"' in tokens[0] and not re.match(r'ו?(?:ד|ב|דב)[א-ת]|ו?[רס]פ"|ו?פ"ק', tokens[0]):
        return None  # "ור"י", "ופ"ה" (פירש הקונטרס): an acronym alone, not "בח"ה" / "דפ"ק"
    while tokens and any(t in _PHRASE_GENRES for t in _phrase_unprefixed(tokens[0], _PHRASE_GENRE_PREFIXES)):
        tokens = tokens[1:]
    if tokens and re.fullmatch(r"ו?ב?מס(?:'|כת)", tokens[0]):
        tokens = tokens[1:]
        if not _phrase_tractate_words(tokens, aliases, ("",)):
            return None
    tokens = tokens[_phrase_tractate_words(tokens, aliases, _PHRASE_WORD_PREFIXES):] if tokens else tokens
    if tokens and tokens[-1].startswith("ד") and len(tokens) > 1:
        tail = tokens[-1][1:]
        if tail in aliases:
            tokens = tokens[:-1]
        elif any(tail in {_plain_quotes(a) for a in other} for title, (other, _) in books.items()):
            return None  # "בפ"ק דשבת (ביצה ...)": two tractates
    locators = []
    while tokens and (_PHRASE_LOCATOR_RE.match(tokens[0]) or _PHRASE_ORDINAL_LOCATOR_RE.match(tokens[0])):
        locators.append(tokens.pop(0))
    if not tokens and not locators:
        return None
    exact = named_chapters(" ".join(locators + tokens), ref) if locators else ()
    ordinal = (any(_PHRASE_ORDINAL_LOCATOR_RE.match(t) for t in locators)
               or (len(tokens) == 1 and (tokens[0] in _PHRASE_ORDINAL_WORDS or tokens[0] in _PHRASE_NUMERAL_WORDS
                                         or re.fullmatch(r"[א-ת]{1,2}['\"]?|[א-ת]\"[א-ת]", tokens[0])
                                         and not _phrase_name_chapters(tokens, ref, prefixed=False))))
    if ordinal:
        # A number names a chapter only through Sefaria's own ordinals ("פ"ק", "פרק שני").
        if tokens and not (len(tokens) == 1 and exact):
            return None
        hits = tuple(c for c in exact if c.overlaps(ref))
        return hits or None
    if not tokens:
        return None  # a bare "בר"פ" is left to the existing locator rule
    named = exact or _phrase_name_chapters(tokens, ref, prefixed=not locators)
    if named:
        hits = tuple(c for c in named if c.overlaps(ref))
        return hits or None  # the chapter named does not contain the address
    if not locators:
        return None  # an unknown word, not shown to be a chapter
    # An unknown name stays a short phrase of plain words: a writer's or a book's
    # name ("בפ' כירה ברש"י") is not a chapter's.
    if len(tokens) > 3 or _phrase_writer_words(tokens) or any(
            set(_phrase_unprefixed(t)) & _PHRASE_WORK_WORDS
            or i and ('"' in t or "'" in t) and t not in _PHRASE_NUMERAL_WORDS for i, t in enumerate(tokens)):
        return None  # "בפ' השואל במאירי", "בפ' הזהב בעיטור"
    other_aliases, other_names, other_firsts = _phrase_other_tractates(ref.index.title)
    if any(set(_phrase_unprefixed(t)) & other_aliases for t in tokens):
        return None  # "בריש פרק הזורק בגיטין (ע"ז ב')": the chapter is another tractate's
    if " ".join(tokens) in other_names:
        return None  # "בפרק הזהב (שבת ...)": another tractate's chapter
    first = _phrase_word(tokens[0])
    if (first not in _PHRASE_WEAK_FORMS and len(first) >= 3 and first in other_firsts
            and not any(_phrase_word(n[0]) == first for _, spelled in books[ref.index.title][1]
                        for n in _phrase_bare_names(frozenset(spelled)))):
        return None  # "דבפרק הגוזל (ב"מ קיב.)": a name only another tractate's chapters open with
    return ()


def chapter_led_splits(raw_entity) -> list[tuple[str, int, int]]:
    """(lead text, title part index, title start) for each chapter-then-title reading.

    The title is a NAMED part, or its tail from a word opening with "ד" ("בפרק שני
    דכתובות"); an address of NUMBERED/DH parts must follow it.
    """
    parts = list(raw_entity.raw_ref_parts)
    if any(part.type.name not in _PAREN_ADDRESS_TYPES for part in parts):
        return []
    splits = []
    for i, part in enumerate(parts):
        address = [p.type.name for p in parts[i + 1:]]
        if part.type.name != "NAMED" or "NUMBERED" not in address or not set(address) <= {"NUMBERED", "DH"}:
            continue
        part_start = part.span.range[0]
        starts = [part_start] if i else []
        starts += [part_start + m.end() - 1 for m in re.finditer(r"\sד", part.text)]
        for title_start in starts:
            lead = raw_entity.span.text[parts[0].span.range[0]:title_start].strip()
            if lead:
                splits.append((lead, i, title_start))
    return splits


# Words that place a citation within its chapter: "בריש", "סוף", "שלהי".
# Strip the new spelling's attaching ד before expanding ordinary prefixes too;
# otherwise "דשילהי כלל גדול" is recognized as a marker but loses its proof.
_CHAPTER_EDGE_RE = re.compile(r"^ו?[במ]?(?:ריש|סוף|שי?להי) |^ו?ד[במ]?שילהי ")
_LEAD_PREFIXES = ("", "ו", "ב", "מ", "ד", "ל", "וב", "ומ", "דב", "דמ")


def _plain_quotes(text: str) -> str:
    return " ".join(_HTML_TAG_RE.sub(" ", text).replace("״", '"').replace("׳", "'").split())


def chapter_lead_names(lead: str) -> set[str]:
    """The chapter designations a citation's lead text can spell exactly."""
    lead = _plain_quotes(lead)
    leads = {lead, _CHAPTER_EDGE_RE.sub("", lead)}
    # "בספ"ק", "ברפ"ק": the end or opening of chapter one; Sefaria spells "פ"ק", "ספ"א".
    leads |= {re.sub(r'^(ו?[בדמ]?)[רס]פ"ק$', r'\1פ"ק', l) for l in leads}
    return {l[len(p):] for l in leads for p in _LEAD_PREFIXES if l.startswith(p) and len(l) > len(p)}


def chapter_names(match_templates, term_titles) -> frozenset[str]:
    """Every spelling of one chapter node from Sefaria's own term titles.

    "פרק"+"שני" also yields "פ"ב", "רפ"ב" and "ספ"ב", which the ordinal term
    spells with the chapter word already in it.
    """
    names = set()
    for template in match_templates:
        slugs = template["term_slugs"]
        titles = [[_plain_quotes(t) for t in term_titles(slug)] for slug in slugs]
        names.update(" ".join(combo) for combo in itertools.product(*titles))
        if len(slugs) == 2 and slugs[0] == "perek":
            names.update(t for t in titles[1] if re.match(r'^[רס]?פ"', t))
    return frozenset(names)


@functools.lru_cache(maxsize=None)
def _book_chapters(index_title: str) -> tuple:
    from sefaria.model import Ref, library
    from sefaria.model.schema import NonUniqueTerm

    def term_titles(slug):
        term = NonUniqueTerm.init(slug)
        return term.get_titles("he") if term else []

    structs = getattr(library.get_index(index_title), "alt_structs", None) or {}
    # A grouping node (Sippurei Maasiyot's "נוספים") has no range of its own.
    return tuple(
        (Ref(node["wholeRef"]), chapter_names(node.get("match_templates", []), term_titles))
        for node in structs.get("Chapters", {}).get("nodes", []) if "wholeRef" in node
    )


def named_chapters(lead: str, ref) -> tuple:
    """The chapters of ref's book that a citation's lead text names."""
    names = chapter_lead_names(lead)
    return tuple(whole for whole, spelled in _book_chapters(ref.index.title) if names & spelled)


def _unique_short_chapter(names, chapters):
    """A shortened chapter name is evidence only within an independently known work."""
    prefixes = {name for name in names
                if not re.fullmatch(r'פרק|פ\'|ר"פ|ס"פ|ריש|סוף|שי?להי', name)}
    shortened = tuple(whole for whole, spelled in chapters if any(
        name.startswith(prefix + ' ') for prefix in prefixes for name in spelled))
    return shortened if len(shortened) == 1 else ()


def chapter_led_citation(linker, rr, context_ref, contradicted=False):
    """(Ref, named chapters) of a failed "פרק X דמסכת דף N" citation, or None.

    Sefaria reads a chapter only after the title ("כתובות פרק שני דף יח"), so a chapter
    before it fails the whole citation. The title and address resolve alone, and the
    chapter named must contain the result (Otzaria/otzaria#2490).

    ``contradicted`` asks instead for the one reading whose named chapters all MISS
    it ("בפ"ק דשבת (קיח.)"); only quotation evidence may then accept it
    (quote_proven_chapter_daf).
    """
    raw = rr.raw_entity
    splits = chapter_led_splits(raw)
    if not splits:
        return None
    if contradicted:
        readings = {}
        for lead, ref in _chapter_led_readings(linker, raw, splits, context_ref):
            chapters = named_chapters(lead, ref)
            if not chapters or any(chapter.overlaps(ref) for chapter in chapters):
                return None
            readings.setdefault(ref.normal(), (ref, chapters))
        return next(iter(readings.values())) if len(readings) == 1 else None
    found = {}
    for lead, ref in _chapter_led_readings(linker, raw, splits, context_ref):
        chapters = named_chapters(lead, ref)
        if any(chapter.overlaps(ref) for chapter in chapters):
            known = found.setdefault(ref.normal(), (ref, []))[1]
            known.extend(c for c in chapters if all(c.normal() != k.normal() for k in known))
    if len(found) != 1:
        return None
    ref, chapters = next(iter(found.values()))
    return ref, tuple(chapters)


_CHAPTER_LED_LAST = [None, None, None]  # (raw entity, context, readings) of the last call


def _chapter_led_readings(linker, raw, splits, context_ref):
    """(chapter lead, Ref) for each title-and-address reading of a chapter-led citation.

    The contradicted-chapter recovery asks again for the same citation right after
    the ordinary one: its readings are resolved once.
    """
    last_raw, last_context, readings = _CHAPTER_LED_LAST
    if last_raw is raw and last_context is context_ref:
        return readings
    readings = list(_resolve_chapter_led_readings(linker, raw, splits, context_ref))
    _CHAPTER_LED_LAST[:] = [raw, context_ref, readings]
    return readings


def _resolve_chapter_led_readings(linker, raw, splits, context_ref):
    from sefaria.model.linker.ref_part import RawRef

    parts = raw.raw_ref_parts
    raw_start = raw.span.range[0]
    end = parts[-1].span.range[1]
    for lead, i, title_start in splits:
        span = raw.span.doc.subspan(slice(raw_start + title_start, raw_start + end))
        title = parts[i].clone(span=raw.span.subspan(slice(title_start, parts[i].span.range[1])))
        address = [p.realign_to_new_raw_ref(raw.span, span) for p in [title, *parts[i + 1:]]]
        resolved = linker._ref_resolver.resolve_raw_ref(context_ref, RawRef(span, raw.lang, address))
        if resolved is None:
            continue
        for candidate in resolved.resolved_raw_refs if resolved.is_ambiguous else [resolved]:
            ref = candidate.ref
            if ref is None or getattr(getattr(candidate, "context_type", None), "name", None):
                continue
            yield lead, ref


def quote_proven_chapter_daf(reading, rr, content, stop=None):
    """The explicit daf of a failed "בפ"ק דשבת (קיח.)" whose chapter contradicts it, proven by quotation.

    Writers (and printers) misnumber the chapter; the daf and the words quoted after
    it still locate the passage. ``reading`` is chapter_led_citation(...,
    contradicted=True): the one Bavli daf/amud read, every chapter named missing it.
    The quotation must prove it (quote_evidence) and occur in no named chapter.
    """
    if reading is None:
        return None
    ref, chapters = reading
    if not _quote_narrowable(ref):
        return None
    tokens = quote_after_citation(content, rr.raw_entity.span.range[1], stop)
    if sum(1 for token in tokens if token is not None and token[1]) < _QE_PROOF:
        return None
    if not quote_evidence(tokens, ref).proves:
        return None
    if any(_qe_holds_run(tokens, chapter) for chapter in chapters):
        return None
    return ref


# A mark after a daf, past spaces and tags ("מד</small>:"): "." for amud a, ":" or "ע"ב" for amud b.
_AMUD_AFTER_RE = re.compile(rf'(?:\s|{_QUOTE_HTML_TAG})*(?:(?P<mark>[.:])|ע["״](?P<side>[אב]))')


def chapter_amud(ref, chapters, content: str, end: int, ref_factory):
    """The one amud of a whole daf inside its named chapters, or None when the text marks the other.

    "רפ"ג דערכין (דף י"ג)" is 13b, where chapter 3 opens; "דף יז." before a chapter that
    opens on 17b contradicts it.
    """
    match = _WHOLE_DAF_RE.match(ref.normal())
    if match is None or ref_factory is None or not ref.is_talmud():
        return ref
    amudim = {side: _amud_ref(match.group(1), int(match.group(2)), side, ref_factory) for side in "אב"}
    inside = [side for side, amud in amudim.items()
              if amud is not None and any(chapter.overlaps(amud) for chapter in chapters)]
    if len(inside) != 1:
        return ref
    written = _AMUD_AFTER_RE.match(content, end)
    if written is not None:
        side = written["side"] or ("א" if written["mark"] == "." else "ב")
        if side != inside[0]:
            return None
    return amudim[inside[0]]


_WHOLE_DAF_RE = re.compile(r"^(.+) (\d+)$")


def amud_marked_daf(ref, content: str, start: int, end: int, ref_factory):
    """(Ref, end) of amud b after a whole-daf anchor, past spaces and HTML tags.

    The NER cuts "נא:" before the mark when "ושם" follows (Otzaria/otzaria#2490). Only ":"
    mid-line is an amud mark: "." also separates list items, and a line-final ":" ends it.
    The returned end includes the mark in the original content, preserving its offsets.
    """
    if ref_factory is None or end >= len(content):
        return None
    written = _AMUD_AFTER_RE.match(content, end)
    if written is None or written["mark"] != ":":
        return None
    marked_end = written.end()
    if not _HTML_TAG_RE.sub("", content[marked_end:]).strip():
        return None
    match = _WHOLE_DAF_RE.match(ref.normal())
    if match is None or not ref.is_talmud():
        return None
    tokens = _HTML_TAG_RE.sub("", content[start:end]).split()
    if not tokens or int(match.group(2)) not in _hebrew_number(tokens[-1]):
        return None
    marked = _amud_ref(match.group(1), int(match.group(2)), "ב", ref_factory)
    return None if marked is None else (marked, marked_end)


def relative_ref_direction(rr, target_ref, source_ref, anchor_text: str) -> str | None:
    """Validate an explicit relative citation and return its direction.

    Context is deliberately confined to NER parts marked RELATIVE. A bare
    "לעיל"/"לקמן" without a numbered or named destination is too vague and is
    dropped. An unnamed relative target must remain in the exact source book;
    cross-book resolution is accepted only when the citation explicitly names a
    book. Same-book targets must also be on the requested side of the source.
    """
    if not has_raw_part_type(rr, "RELATIVE"):
        return None
    if getattr(rr, "is_ambiguous", False) or source_ref is None or target_ref is None:
        return None
    context_type = getattr(getattr(rr, "context_type", None), "name", None)
    if context_type != "CURRENT_BOOK":
        return None
    side = _relative_side(anchor_text)
    if side is None:
        return None
    above, below = side == "above", side == "below"
    has_named = has_raw_part_type(rr, "NAMED")
    has_numbered = has_raw_part_type(rr, "NUMBERED") or has_raw_part_type(rr, "RANGE")
    if not (has_named or has_numbered):
        return None
    source_title = getattr(getattr(source_ref, "index", None), "title", None)
    target_title = getattr(getattr(target_ref, "index", None), "title", None)
    if not has_named and (not source_title or target_title != source_title):
        return None
    if target_title == source_title:
        source_order = source_ref.order_id()
        target_order = target_ref.order_id()
        if above and not target_order < source_order:
            return None
        if below and not target_order > source_order:
            return None
    return side


def _relative_side(anchor_text: str) -> str | None:
    above = "לעיל" in anchor_text
    below = "לקמן" in anchor_text or "להלן" in anchor_text
    if above == below:
        return None
    return "above" if above else "below"


_GEMATRIA = {
    "א": 1, "ב": 2, "ג": 3, "ד": 4, "ה": 5, "ו": 6, "ז": 7, "ח": 8, "ט": 9,
    "י": 10, "כ": 20, "ך": 20, "ל": 30, "מ": 40, "ם": 40, "נ": 50, "ן": 50, "ס": 60,
    "ע": 70, "פ": 80, "ף": 80, "צ": 90, "ץ": 90, "ק": 100, "ר": 200, "ש": 300, "ת": 400,
}
# "טו, ב" / "טו,ב" / "ט״ו ע״ב" — the daf token and its amud marker.
_DAF_COMMA_RE = re.compile(r"(\S+?)\s*,\s*([אב])(?![א-ת])")
# A bare ``עא`` is a very common daf numeral (e.g. ``עבודה זרה עא, א``),
# not an amud marker.  Require its customary geresh/gershayim so the comma
# form remains the single address in that phrase.
_DAF_AMUD_RE = re.compile(r"(\S+)\s+ע[\"'״׳]([אב])(?![א-ת])")
_TALMUD_TARGET_RE = re.compile(r"^(.+?) (\d+)([ab])(?::[\d:]+)?(?:-(\d+)([ab]))?(?::|$)")


def _numeral(letters: str) -> int | None:
    values = [_GEMATRIA[c] for c in letters]
    if not values or len(values) > 3:
        return None
    # A numeral's letters never ascend ("קנג"); טו/טז are the one spelled exception.
    if letters not in ("טו", "טז") and any(a < b for a, b in zip(values, values[1:])):
        return None
    return sum(values)


def _hebrew_number(token: str) -> set[int]:
    letters = re.sub(r"[^א-ת]", "", token.split("דף")[-1])
    # A one-letter proclitic ("דל״ג", "בטו") may stick to the number.
    candidates = (letters, letters[1:]) if len(letters) > 1 else (letters,)
    return {value for value in map(_numeral, candidates) if value is not None}


def _spelled_addresses(anchor_text: str) -> list[tuple[str, str]]:
    return [
        (token, side)
        for regex in (_DAF_COMMA_RE, _DAF_AMUD_RE)
        for token, side in (m.groups() for m in regex.finditer(anchor_text))
        if _hebrew_number(token)
    ]


def talmud_address_contradicts(target_ref: str, anchor_text: str) -> bool:
    """True when the anchor spells a daf/amud and the resolved target is a different one.

    The Sefaria linker reads an in-book relative daf citation in comma form
    ("להלן עירובין טו, ב") as an offset from the citing amud, not as an address
    (issue Otzaria/otzaria#1348).
    """
    target = _TALMUD_TARGET_RE.match(target_ref)
    if not target:
        return False
    spelled = _spelled_addresses(anchor_text)
    if not spelled:
        return False
    addresses = {
        (int(target.group(i)), "א" if target.group(i + 1) == "a" else "ב")
        for i in (2, 4) if target.group(i)
    }
    return not any(
        (daf, side) in addresses for token, side in spelled for daf in _hebrew_number(token)
    )


def spelled_talmud_ref(target_ref: str, anchor_text: str, ref_factory) -> str | None:
    """The ref the anchor itself spells, in the resolved target's tractate.

    Recovers the true address of a contradicted citation; the tractate comes from
    the resolved target because the citation named it. Returns None when the anchor
    spells more than one address, when the daf is unreadable, or when the rebuilt
    ref does not exist (a daf past the end of the tractate).
    """
    target = _TALMUD_TARGET_RE.match(target_ref)
    spelled = _spelled_addresses(anchor_text)
    if not target or len(spelled) != 1 or ref_factory is None:
        return None
    ref = _daf_ref(target.group(1), *spelled[0], ref_factory)
    return ref.normal() if ref is not None else None


def _daf_ref(tractate: str, token: str, side: str, ref_factory):
    letters = re.sub(r"[^א-ת]", "", token.split("דף")[-1])
    daf = _numeral(letters) or (_numeral(letters[1:]) if len(letters) > 1 else None)
    if daf is None:
        return None
    return _amud_ref(tractate, daf, side, ref_factory)


def _amud_ref(tractate: str, daf: int, side: str, ref_factory):
    try:
        return ref_factory(f"{tractate} {daf}{'a' if side == 'א' else 'b'}")
    except Exception:
        return None


# "פ"ב." / "פ"ק." abbreviate פרק ב / פרק קמא, not a daf.
_CHAPTER_ABBREVIATION_RE = re.compile(r"פ[\"'״׳]")
# The address may open a parenthesis after the word: "לעיל (דף לו:)" (Otzaria/otzaria#3450).
_RELATIVE_WORD = r"[וד]?(?:לקמן|לעיל|להלן)(?:\s+בסמוך)?(?:\s*\(\s*|\s+)"
_UNTITLED_DAF = r"[א-ת]{1,3}|[א-ת]{1,2}[\"״][א-ת]|[א-ת]['׳]"
# One daf address: "יא:", "דף כ"ג.", "ב,א" or "צה ע"ב".
_DAF_ADDRESS = (
    rf"(?P<prefix>דף\s+|ד['׳]\s*)?(?P<daf>{_UNTITLED_DAF})"
    r"(?:\s*(?P<mark>[.:])|\s*,\s*(?P<comma>[אב])|\s+ע[\"״](?P<amud>[אב]))")
# The whole anchor: "לקמן יא:", "לעיל דף כ"ג.", "לעיל ב,א", "לקמן צה ע"ב", or "לקמן ע"ב".
_UNTITLED_RELATIVE_RE = re.compile(
    rf"{_RELATIVE_WORD}(?:{_DAF_ADDRESS}|ע[\"״](?P<only>[אב]))")
_PUNCT_SIDE = {".": "א", ":": "ב"}
# An editor's square bracket around a relative address: "לקמן [דף נג.]",
# "דלעיל [מ"ה ע"ב]", "[לעיל דף ה.]" (Otzaria/otzaria#6778).
_BRACKETED_RELATIVE_RES = (
    re.compile(rf"(?<![א-ת])[וד]?(?:לקמן|לעיל|להלן)(?:\s+בסמוך)?\s*(?P<open>\[)\s*{_DAF_ADDRESS}\s*(?P<close>\])"),
    re.compile(rf"(?P<open>\[)\s*[וד]?(?:לקמן|לעיל|להלן)(?:\s+בסמוך)?\s+{_DAF_ADDRESS}\s*(?P<close>\])"),
)


def bracketed_relative_as_parenthesized(content: str) -> str:
    """Read an editor's bracketed relative address exactly like a parenthesized one.

    Only the two bracket characters of a complete relative daf address are
    replaced, one character for one, so every NER/UTF-16 offset is unchanged
    and every parenthesis-based position, direction, ownership and DH guard
    applies to it unchanged. Other brackets (corrections, "[שם]", "[ד"ה ...]")
    keep their meaning.
    """
    if "[" not in content:
        return content
    chars = None
    for regex in _BRACKETED_RELATIVE_RES:
        for match in regex.finditer(content):
            # A daf numeral, not "[ריש ע"א]", "[סוף ע"ב]", "[שם]" or "[ד"כ]" (= דף כ).
            letters = re.sub(r"[^א-ת]", "", match["daf"])
            if letters == "שם" or not _is_canonical_numeral(letters):
                continue
            chars = chars or list(content)
            chars[match.start("open")], chars[match.end("close") - 1] = "(", ")"
    return content if chars is None else "".join(chars)


def _bare_anchor(anchor_text: str) -> str:
    return anchor_text.strip().strip("()").strip()



def own_tractate_relative_ref(anchor_text: str, source_ref, ref_factory):
    """The (Ref, direction) of "לקמן גיטין דף כג:" cited from within Gittin or its commentary.

    Sefaria leaves a relative citation that names a tractate unresolved, since its
    לקמן/לעיל part matches nothing once the title supplies the book. The whole anchor
    must be the relative word, the source's own tractate and one daf address.
    """
    if not _is_talmud_source(source_ref, ref_factory):
        return None
    tractates = _own_tractates(source_ref, ref_factory)
    if len(tractates) != 1:
        return None
    he = ref_factory(tractates[0]).index.get_title("he")
    if not he:
        return None
    match = re.fullmatch(rf"{_RELATIVE_WORD}{re.escape(he)}\s+{_DAF_ADDRESS}",
                         _bare_anchor(anchor_text))
    if match is None:
        return None
    return _on_stated_side(_address_ref(match, tractates[0], ref_factory), source_ref,
                           _relative_side(match.group()))


def untitled_relative_ref(anchor_text: str, source_ref, ref_factory):
    """The (Ref, direction) of "לקמן יא:" or "לעיל ע"א" cited from within a tractate or its commentary.

    The tractate is the source's own: the tractate itself, or the one a commentary
    "X on <tractate>" is on. A lone amud is the source's own daf. Anything beyond one
    such address (a chapter, a section, "שם", a typo) is dropped.
    """
    match = _UNTITLED_RELATIVE_RE.fullmatch(_bare_anchor(anchor_text))
    if match is None or not _is_talmud_source(source_ref, ref_factory):
        return None
    side_word = _relative_side(match.group())
    tractates = _own_tractates(source_ref, ref_factory)
    if len(tractates) != 1:
        return None
    if match["only"]:
        amud = source_ref.sections[0]
        # A source spanning amudim has no single own daf to take the other side of.
        if source_ref.toSections[0] != amud:
            return None
        target = _amud_ref(tractates[0], (amud + 1) // 2, match["only"], ref_factory)
        return _on_stated_side(target, source_ref, side_word)
    return _on_stated_side(_address_ref(match, tractates[0], ref_factory), source_ref, side_word)


# A daf address ending the anchor: "(דף כא.)", "התם (דף כז.)", "שם לט:".
_TRAILING_DAF_RE = re.compile(rf"(?:^|(?<=[\s(])){_DAF_ADDRESS}$")


def _in_tractate(ref, tractate: str) -> bool:
    title = getattr(getattr(ref, "index", None), "title", None) or ""
    return title == tractate or title.endswith(f" on {tractate}")


def candidate_refs(rr) -> list:
    found = [r.ref for r in rr.resolved_raw_refs] if getattr(rr, "is_ambiguous", False) else [rr.ref]
    return [ref for ref in found if ref is not None]


def clause_before(content: str, start: int) -> list[str]:
    """The last words before an anchor, back to its clause's start; its own "(" is skipped."""
    text = _plain_quotes(content[:start]).rstrip(" ([")
    cut = max(text.rfind(mark) for mark in ".:;()[]")
    return text[cut + 1:].split()


def commentary_qualifier_after(content: str, end: int) -> bool:
    """A DH immediately after the citation still qualifies its cited work.

    E.g. Tosafot Shevuot604: 'לעיל (דף מו.) [בד"ה בדרבנן וכו׳]'. The
    qualifier may sit outside the NER entity but rules out a bare Gemara target.
    """
    tail = content[end:]
    close = _QUOTE_CLOSE_RE.match(tail)
    if close:
        tail = tail[close.end():]
    tail = " ".join(_QUOTE_HTML_TAG_RE.sub(" ", tail).replace(
        "״", '"').replace("׳", "'").split()).lstrip(" ([")
    return bool(re.match(r"(?:ב?ד[\"']ה)(?![א-ת])", tail))


def postfix_interpretation_qualifier(content: str, end: int) -> bool:
    """An attached 'בפירוש רש"י'/'בתרגום אונקלוס' owns the preceding location.

    Read visible words after the location's closing brackets and commas.
    A sentence-ending period remains a boundary; HTML attributes provide no words.
    This vetoes a new base-text guess without inventing a commentary target.
    """
    tail = _NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[end:])))
    tail = re.sub(r'^\s*[.:]\s*(?=[)\]])', '', tail)
    tail = tail.lstrip(' \t\r\n)],')
    return bool(re.match(
        r'(?:(?:שם|התם)\s+)?ו?[בכלמד]?(?:פירוש|פרוש|ביאור|באור|תרגו[םמ])'
        r'(?:י|ו|ה|ם|ן|ים|יהם|יהן|א)?(?![א-ת])', tail))


_TORAH_TITLES = frozenset({'Genesis', 'Exodus', 'Leviticus', 'Numbers', 'Deuteronomy'})
# Match the original HTML so all positions remain source offsets. Tags are the
# first alternative: their attributes cannot supply a translation name.
_TARGUM_MARKS = r'[\u0591-\u05c7]*'
_TARGUM_WORD = ''.join(letter + _TARGUM_MARKS for letter in 'תרגום')
_TARGUM_WORD_RE = re.compile(_TARGUM_WORD)
_ONKELOS_WORD = ''.join(letter + _TARGUM_MARKS for letter in 'אונקלוס')
_TARGUM_SPACE = rf'(?:\s|{_QUOTE_HTML_TAG})'
_BARE_TARGUM_LEAD_RE = re.compile(
    rf'{_QUOTE_HTML_TAG}|(?P<lead>(?<![א-ת\u0591-\u05c7"\'״׳])'
    rf'(?:ו{_TARGUM_MARKS})?(?:[בכלמדהש]{_TARGUM_MARKS}){{0,2}}{_TARGUM_WORD}'
    rf'(?![א-ת\u0591-\u05c7]))')
_TARGUM_LOCATOR_RE = re.compile(
    rf'(?:{_TARGUM_SPACE}+{_ONKELOS_WORD}(?![א-ת\u0591-\u05c7]))?'
    rf'(?P<locator>{_TARGUM_SPACE}*[(\[]?{_TARGUM_SPACE}*)')
_TARGUM_FOLLOWING_RE = re.compile(
    rf'(?:{_TARGUM_SPACE}|[()\[\],"\'״׳]|[.:](?={_TARGUM_SPACE}*[)\]]))*'
    r'(?P<word>[א-ת][א-ת\u0591-\u05c7"\'״׳]*)(?!\w)')
_NAMED_OTHER_TARGUM_RE = re.compile(
    r'ו?ה?(?:ירושלמי|ירושלמית|יונתן|יב["\']ע|ת["\']י|ירוש["\']|המיוחס)')


def cites_own_location(ref, source_ref) -> bool:
    """True when the target contains the citing line, i.e. leads back to where the reader is."""
    if source_ref is None or getattr(getattr(ref, 'index', None), 'title', None) != source_ref.index.title:
        return False
    # A source broader than the target makes contains() expand it through the database.
    if len(source_ref.sections) < len(ref.sections):
        return False
    return ref.contains(source_ref)


def _bare_targum_leads(content):
    """Sorted intervals in which a citation can start after a bare targum word."""
    if not _TARGUM_WORD_RE.search(content):
        return (), ()
    starts, ends = [], []
    for match in _BARE_TARGUM_LEAD_RE.finditer(content):
        if match['lead'] is not None:
            locator = _TARGUM_LOCATOR_RE.match(content, match.end())
            starts.append(locator.start('locator'))
            ends.append(locator.end())
    return starts, ends


def bare_targum_onkelos_ref(ref, content, start, end, ref_factory, *,
                           lead_spans=None, address_end=None):
    """'תרגום' directly governing a Torah citation names Targum Onkelos.

    Only the word right before the citation or its opening bracket counts. A named
    other targum, a Prophets/Writings book or an Onkelos gap keeps the Bible target.
    """
    index = getattr(ref, 'index', None)
    if (ref_factory is None or getattr(index, 'title', None) not in _TORAH_TITLES
            or getattr(index, 'dependence', None)):
        return None
    starts, ends = _bare_targum_leads(content) if lead_spans is None else lead_spans
    lead = bisect.bisect_right(starts, start) - 1
    if lead < 0 or start > ends[lead]:
        return None
    # An entity may absorb the writer after its address. Inspect from the last
    # numbered part, not just from the model's entity end. A dot before a closing
    # bracket belongs to the address; a dot after that bracket ends the sentence.
    following = _TARGUM_FOLLOWING_RE.match(content, end if address_end is None else address_end)
    word = (_NIQQUD_RE.sub('', _plain_quotes(following['word']))
            if following else '')
    if (_NAMED_OTHER_TARGUM_RE.fullmatch(word)
            or _NAMED_OTHER_TARGUM_RE.fullmatch(word.strip('"\''))):
        return None
    try:
        target = ref_factory('Onkelos ' + ref.normal())
    except Exception as error:
        if isinstance(error, (ValueError, IndexError)) or any(
                cls.__name__ == 'InputError' and cls.__module__ == 'sefaria.system.exceptions'
                for cls in type(error).__mro__):
            return None
        raise
    if (getattr(target.index, 'title', None) != 'Onkelos ' + index.title
            or list(target.sections) != list(ref.sections)
            or list(target.toSections) != list(ref.toSections)
            or not target_has_text(target)):
        return None
    return target


def untitled_daf_anchor(anchor_text, source_ref, ref_factory):
    """One explicit amud, with only an ibid, Gemara or verified chapter locator.

    A trailing address alone is insufficient: "רש\"י (דף כא.)" names Rashi,
    not the base Talmud. Every word before the address must be accounted for.
    """
    if not _is_talmud_source(source_ref, ref_factory) or _relative_side(anchor_text) is not None:
        return None
    tractates = _own_tractates(source_ref, ref_factory)
    anchor = _NIQQUD_RE.sub("", _plain_quotes(_bare_anchor(anchor_text)))
    match = _TRAILING_DAF_RE.search(anchor)
    if len(tractates) != 1 or match is None:
        return None
    target = _address_ref(match, tractates[0], ref_factory)
    if target is None:
        return None
    prefix = anchor[:match.start()].strip(" ()")
    gemara = r"ו?[במ]?(?:גמרא|גמ['\"]?)"
    if not prefix or re.fullmatch(rf"(?:(?:שם|התם)\s*)?(?:{gemara})?|{gemara}\s+(?:שם|התם)", prefix):
        return target
    if _OWN_CHAPTER_RE.fullmatch(prefix):
        source_amud = _amud_ref(tractates[0], (source_ref.sections[0] + 1) // 2,
                                "א" if source_ref.sections[0] % 2 else "ב", ref_factory)
        return target if source_amud is not None and any(
            whole.overlaps(source_amud) and whole.overlaps(target)
            for whole, _names in _book_chapters(tractates[0])) else None
    if not (_CHAPTER_LEAD_RE.match(prefix) or re.match(r"ו?[במ]?[רס]?פ[\"']", prefix)):
        return None
    return target if any(chapter.overlaps(target) for chapter in named_chapters(prefix, target)) else None


def own_tractate_daf_ref(rr, content: str, start: int, end: int, source_ref, ref_factory, *,
                         preceding=None, names_elsewhere=None):
    """The own tractate's amud for an untitled daf citation Sefaria reads only in that tractate.

    In a Bavli tractate or its "X on <tractate>" commentary, "(דף כא.)" or "התם (דף כז.)"
    names the tractate's own daf. Sefaria offers it together with the same address in the
    commentary, or only in the commentary through the current book, so the citation was
    dropped (Otzaria/otzaria#3450). Every candidate must be that one amud, the anchor must
    end with it and name no side; a relative citation stays with its own recovery.

    Sefaria's reading may only lack what the text says elsewhere: the clause before the
    anchor must name no other tractate or chapter (``names_elsewhere``), and the preceding
    citation (``preceding``: the text between, or None on another line; whether it failed;
    its candidates) must lie in this tractate when "שם" refers to it or when nothing but
    a few words separate them ("(ב"מ דף מד: ודף מה.)").
    """
    anchor_text = content[start:end]
    target = untitled_daf_anchor(anchor_text, source_ref, ref_factory)
    if target is None:
        return None
    tractate = target.index.title
    candidates = candidate_refs(rr)
    if target is None or not candidates:
        return None
    for candidate in candidates:
        if not _in_tractate(candidate, tractate):
            return None
        if list(candidate.sections) != list(target.sections) or (
                list(candidate.toSections) != list(target.toSections)):
            return None
    gap, failed, refs = preceding if preceding is not None else (None, True, [])
    adjacent = gap is not None and len(_plain_quotes(gap).strip(" ()[].,:;-–").split()) <= 3
    if has_raw_part_type(rr, "IBID") or adjacent:
        if failed or not refs or not all(_in_tractate(ref, tractate) for ref in refs):
            return None
    if names_elsewhere is not None and names_elsewhere(clause_before(content, start), target, tractate):
        return None
    return target


_RELATIVE_DISCOURSE_ABBREVIATIONS = frozenset({
    'אע"ג', 'וא"ת', 'א"ת', 'וי"ל', 'י"ל', 'צ"ל', 'א"כ', 'א"נ', 'ה"ל', 'דה"ל',
    'וה"ל', 'והל"ל', 'הל"ל', 'דהל"ל', 'ע"י', 'ע"כ', 'א"ל', 'כ"ע', 'לכ"ע', 'דכ"ע',
    'י"ס', 'ס"ד', 'א"נ', 'מ"מ', 'מ"ל', 'נ"מ', 'ה"נ', 'כ"ש', 'א"א', 'כדפ"ל',
    'ת"ל', 'כר"ע', 'ר"ע', 'דל"ל', 'דה"נ', 'ה"מ', 'בד"א', 'אע"פ', 'כה"ג', 'ב"ד', 'ס"ל', 'לענ"ד',
})
_OWN_CHAPTERS_DISCOURSE_ABBREVIATIONS = frozenset({'למ"ד', 'דלמ"ד'})
_NATIVE_CITATION_VERB_RE = re.compile(
    r'(?P<prefix>ו?[דכבשמ]{0,2})(?:אמרינן|אמרו|אמר|קאמר|פריך|תנא|תנן|תניא|משמע|מוכח|מייתי|איתא|גרסינן|אשכחן|מפורש|מפרשינן|קתני|מצינו|פוסק|מסיק|מסקינן|פסלינן|קיי["״]ל)')
_CITED_WRITING_RE = re.compile(
    r'ו?[דכבשמל]?(?:כתב|כתבו|פירש|פירשו|פירוש|לפרש|מפרש|מפרשים|פי[\"\']|כמ[\"]ש|כמש[\"]כ)')
_SELF_WRITING_RE = re.compile(
    r'(?:ו?[כדשבמל]{0,3}(?:כתבתי|כתבנו|פירשתי|פירשנו|ב[י]?ארתי|ב[י]?ארנו|'
    r'הארכתי|הארכנו|אמרתי|אמרנו|הבאתי|הבאנו|הוכחתי|הוכחנו)[הו]?'
    r'|ו?[כדש]{0,3}(?:פרישית|פרישנא|כתיבנא|פרשינן|אפרש|אבאר|נרחיב)'
    r'|ו?כד?כתבינן'
    r'|ו?כד?פי[\"\'])')
_ATTRIBUTION_BREAKS = frozenset({
    'אבל', 'אלא', 'ומיהו', 'מיהו', 'ואילו', 'והא', 'נראה', 'ונראה',
    'וההיא', 'ואמר', 'ואמרינן', 'ואיתא', 'ואשכחן', 'והאמר', 'ואף', 'ואם',
})
_TOSAFOT_WRITER = r'ו?[בכלמד]?ה?(?:תוספות|תוספ?["\'])'
_EXTERNAL_ATTRIBUTION_RE = re.compile(
    r'ו?[בכלמד]?(?:רש[\"\']י|ר[\"\']ת|קונטרס|קונט\')|' + _TOSAFOT_WRITER)
_WRITING_ATTRIBUTION_RE = re.compile(
    r'ו?[כדשבמל]{0,3}(?:פירשו?|פרשו?|כתבו?|מפורש|פי[\"\']|פרש[\"\']י)')


_POSTFIX_SELF_WRITING_RE = re.compile(
    r'ו?(?:הארכתי|הארכנו|פירשתי|פירשנו|ביארתי|ביארנו|בארתי|בארנו|כתבתי|כתבנו|'
    r'הבאתי|הבאנו|הוכחתי|הוכחנו|אמרתי|אמרנו|אפרש|נרחיב)')


def is_self_writing(word):
    return bool(_SELF_WRITING_RE.fullmatch(
        _NIQQUD_RE.sub('', _plain_quotes(word)).strip('(),;:.[]')))


def self_locator_gap_is_clear(words, *, target=None):
    """Consume actual location words, never prose merely starting with ב/מ/ד."""
    words = list(words)
    while words and words[-1] in ('לעיל', 'לקמן', 'להלן', 'שם', 'התם'):
        words.pop()
    for i in range(len(words) - 2, -1, -1):
        if words[i] == 'סמוך' and words[i + 1] in ('לתחילתו', 'לסופו'):
            del words[i:i + 2]
    neutral = {'שם', 'התם', 'לעיל', 'לקמן', 'להלן', 'למעלה', 'למטה', 'בסמוך',
               'טעם', 'טעמא', 'זה', 'לה', 'נמי', 'כבר', 'וכן', 'בארוכה', 'באורך', 'בקצרה',
               'בפירקין', 'בפרקין', 'פירקין', 'פרקין', 'ברישמכילתין', 'ברישמכלתין',
               'במקומו', 'במקומה', 'באריכות', 'בסוף', 'בריש', 'בשלהי', 'בו', 'קצת'}
    if words[:2] in (['דבר', 'זה'], ['ענין', 'זה'], ['דינין', 'אלו']):
        words = words[2:]
    at = 0
    while at < len(words) and (words[at] in neutral or words[at].lstrip('ו') in neutral):
        at += 1
    remaining = words[at:]
    if not remaining:
        return True
    phrase = ' '.join(remaining)
    if re.match(r'^ו?מ(?:פרק|פ["\']|ריש|סוף|שלהי)', phrase):
        return False  # a proof FROM another discussion is not our writing there
    names = chapter_lead_names(phrase)
    chapter_works = set().union(*(_chapter_alias_works(False).get(name, set()) for name in names))
    known_chapter = bool(names & _chapter_alias_works().keys())
    if target is not None and chapter_works and target.index.title not in chapter_works:
        return False
    if target is not None and at and words[at - 1] in ('בריש', 'בסוף', 'בשלהי'):
        chapters = _book_chapters(target.index.title)
        exact = [chapter for chapter, aliases in chapters if names & aliases]
        if exact:
            return any(chapter.overlaps(target) for chapter in exact)
        # Ellipsis is local to a printed address, never a new global chapter
        # alias. 'בריש הדיינין' may abbreviate a longer canonical title.
        # A descriptive size adjective may distinguish a short chapter name
        # absent from metadata; the validated amud must still select one node.
        shortened = remaining[:-1] if remaining[-1] in ('זוטא', 'רבתי', 'קטן', 'גדול') else remaining
        abbreviation = ' '.join(shortened)
        if (1 <= len(shortened) <= 4 and all(re.fullmatch(r'[א-ת]{2,}', w) for w in shortened)
                and not any(_NATIVE_CITATION_VERB_RE.fullmatch(w) or w in _ATTRIBUTION_BREAKS
                            for w in shortened)):
            matching = [chapter for chapter, aliases in chapters if chapter.overlaps(target)
                        and any(name.endswith(' ' + abbreviation) or name == abbreviation
                                or len(shortened) < len(remaining) and name.startswith(abbreviation + ' ')
                                for name in aliases)]
            return len(matching) == 1
        return False
    if known_chapter:
        chapters = named_chapters(phrase, target) if target is not None else ()
        return not chapters or any(chapter.overlaps(target) for chapter in chapters)
    for _, aliases, chapters in _bavli_chapter_books():
        for alias in aliases:
            book = rf'ו?[בדל]?(?:מסכת\s+)?{re.escape(_plain_quotes(alias))}'
            if re.fullmatch(book, phrase):
                return True
            match = re.fullmatch(rf'{book}\s+(.+)', phrase)
            if match and any(chapter_lead_names(match[1]) & names for _, names in chapters):
                return True
    return False


def _attribution_tokens(text):
    return [word.strip('(),;:.[]') for word in
            _NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', text))).split()]


def postfix_self_writing(words):
    """A writing predicate explicitly attached to this printed location."""
    return bool(len(words) > 1 and (
        _POSTFIX_SELF_WRITING_RE.fullmatch(words[0]) and words[1] in ('שם', 'התם')
        or words[0] in ('נרחיב', 'ונרחיב') and words[1] == 'בה'
        or words[0] in ('שם', 'ושם', 'התם') and _POSTFIX_SELF_WRITING_RE.fullmatch(words[1])))


def own_chapters_postfix_self_writing(anchor, words):
    """An immediate retrospective explanation owns this construct locator.

    'בסוף פירקין דלעיל (...) פירשתי דלא ...' needs no additional שם.
    Keep this extension local to the new locator: subordinate, comparative,
    coordinated and prospective predicates do not establish its ownership.
    """
    if not words or not re.fullmatch(
            r'פירשתי|פירשנו|ביארתי|ביארנו|בארתי|בארנו|כתבתי|כתבנו|פרישית|פרישנא', words[0]):
        return False
    anchor = _NIQQUD_RE.sub('', _plain_quotes(_bare_anchor(
        _QUOTE_HTML_TAG_RE.sub(' ', anchor))))
    return bool(_OWN_CHAPTERS_RELATIVE_RE.match(anchor))


def citation_postfix_words(content, start, end):
    """Visible, immediately attached writer words shared by scope and upgrades."""
    tail = _QUOTE_HTML_TAG_RE.sub(' ', content[end:]).lstrip(' )]')
    # A cut-off mark may precede the closing parenthesis. Sentence punctuation
    # without that close must not lend the next sentence's writer to this one.
    tail = re.sub(r'^[.:]\s*[)\]]\s*', '', tail)
    # The entity can stop before its attached "ושם ד"ה X) הבאתי שם".
    # Read the writer after this printed DH, keeping the original raw anchor.
    continued_dh = re.match(r'^ו?שם\s+ב?ד["\']ה\s+(?:[א-ת\"\']+\s*){1,8}[)\]]\s*',
                            _plain_quotes(tail))
    if continued_dh:
        tail = tail[continued_dh.end():]
    after = _attribution_tokens(tail)[:4]
    # A chapter entity can end before its separate numeric parenthesis. Only
    # the immediately attached parenthesis may extend the citation for scope.
    attached = re.match(r'^\([^()]{1,80}\)\s*', tail)
    if attached is None and content[start:end].rstrip().endswith('('):
        closing_location = re.match(r'^[^()]{1,80}\)\s*', tail)
        if closing_location and re.search(_DAF_ADDRESS, _plain_quotes(closing_location[0])):
            attached = closing_location
    native_after = _attribution_tokens(tail[attached.end():] if attached else tail)[:8]
    if attached:
        after = native_after[:4]
    return after, native_after


def citation_prefix_commentary(content, start, end, *, target=None):
    """A named writer and writing predicate directly governing a locator.

    Do not scan a fixed window for a name: every intervening word must be a
    location phrase. A new quotation, subject, negation or qualified Tosafot
    title therefore cannot donate its author to the next citation.
    """
    prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start])
    before = _attribution_tokens(' '.join(clause_before(prefix, len(prefix))))
    anchor = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[start:end]))
    lead_text = anchor.split('(', 1)[0]
    if '(' not in anchor:
        address = _TRAILING_DAF_RE.search(lead_text)
        if address and _is_canonical_numeral(re.sub(r'[^א-ת]', '', address['daf'])):
            lead_text = lead_text[:address.start()]
    lead = _attribution_tokens(lead_text)
    # The entity may begin with its relative word or chapter, or inside the
    # numeric parenthesis. Only prefix words identify the writer itself.
    for i in range(len(before) - 1, -1, -1):
        word = before[i]
        family = ('Rashi' if re.fullmatch(r'ו?[בכלמד]?(?:רש["\']י|קונטרס|קונט\')|פרש["\']י', word)
                  else 'Tosafot' if re.fullmatch(_TOSAFOT_WRITER, word) else None)
        if family is None:
            continue
        after = before[i + 1:]
        preceding_predicate = bool(i and _WRITING_ATTRIBUTION_RE.fullmatch(before[i - 1]))
        combined = bool(re.fullmatch(r'פרש["\']י', word))
        if after[:1] in (['גופיה'], ['עצמו']):
            after = after[1:]
        following_predicate = bool(after and _WRITING_ATTRIBUTION_RE.fullmatch(after[0]))
        if following_predicate:
            after = after[1:]
        elif not preceding_predicate and not combined and not word.startswith('ב'):
            return None
        if (not preceding_predicate and not following_predicate and not combined
                and any(w.startswith('ו') for w in after + lead)):
            return None  # a bare locative writer cannot cross a coordinated citation
        _, following = citation_postfix_words(content, start, end)
        # The entity's span may include prose after its numbered parenthesis;
        # its parts need not cover that tail. Scope ends at the printed address,
        # not at an arbitrary NER end offset.
        closed_location = re.search(r'\([^()]+\)', anchor)
        if closed_location:
            following = _attribution_tokens(anchor[closed_location.end():]) + following
        if following[:1] in (['שם'], ['ושם']):
            following = following[1:]  # an attached ibid is still inside the printed locator
        native_after = bool(following and (
            _NATIVE_CITATION_VERB_RE.fullmatch(following[0])
            or following[0] == 'נמי' and len(following) > 1
               and _NATIVE_CITATION_VERB_RE.fullmatch(following[1])))
        if native_after and any(w.startswith('ו') for w in after + lead):
            return None  # a new Gemara quotation also ends explicit writing scope
        if (len(before) - i > 8 or not self_locator_gap_is_clear(after + lead, target=target)
                or any(_NATIVE_CITATION_VERB_RE.fullmatch(w) or w in _ATTRIBUTION_BREAKS
                       for w in after + lead)):
            return None
        return family
    return None


def citation_local_attribution(content, start, end, *, target=None):
    """Identify the writer governing this citation, not a word elsewhere in prose.

    Only a nearby self predicate followed by a locator qualifies. A new native
    quotation predicate or a coordinating clause ends that attribution. The
    immediately following writer predicate also qualifies the printed address.
    """
    tokens = _attribution_tokens
    after, native_after = citation_postfix_words(content, start, end)
    postfix_ambiguous = False
    if after:
        # A new coordinated subject compares explanations; it does not own
        # the preceding Gemara quotation. A negative explanation is likewise
        # a contrast, not the cited work's positive attribution.
        negative_writer = (bool(_EXTERNAL_ATTRIBUTION_RE.fullmatch(after[0]))
                           and len(after) > 1 and after[1] == 'לא')
        comparative_writer = (after[0].startswith('כ')
                              and bool(_WRITING_ATTRIBUTION_RE.fullmatch(after[0][1:])))
        if (not after[0].startswith('ו') and not comparative_writer and not negative_writer and
                ((_EXTERNAL_ATTRIBUTION_RE.fullmatch(after[0]) and (
                    after[0].startswith('ב') or any(
                        _WRITING_ATTRIBUTION_RE.fullmatch(w) or w == 'ד"ה' for w in after[1:])))
                or (_WRITING_ATTRIBUTION_RE.fullmatch(after[0]) and any(
                    _EXTERNAL_ATTRIBUTION_RE.fullmatch(w) for w in after[:3]))
                or re.fullmatch(r'פרש["\']י', after[0]))):
            return 'other'
        if not after[0].startswith('ו') and _EXTERNAL_ATTRIBUTION_RE.fullmatch(after[0]):
            postfix_ambiguous = not negative_writer
        if (postfix_self_writing(after)
                or own_chapters_postfix_self_writing(content[start:end], after)):
            return 'self'

    if citation_prefix_commentary(content, start, end, target=target) is not None:
        return 'other'
    visible_prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start])
    # Printed locations do not end a coordinated writing list. Editorial
    # brackets retain their visible words (e.g. [כדכתבינן]).
    def location(match):
        body = _NIQQUD_RE.sub('', _plain_quotes(match[1])).strip()
        return ' ' if re.match(_DAF_ADDRESS, body) else ' ' + match[1] + ' '
    scope_prefix = re.sub(r'\(([^()]*)\)', location, visible_prefix).replace('[', ' ').replace(']', ' ')
    before = [word.strip('(),;:.[]') for word in clause_before(scope_prefix, len(scope_prefix))]
    lead = tokens(_QUOTE_HTML_TAG_RE.sub(' ', content[start:end]).split('(', 1)[0])
    words = before + lead
    own = [i for i, word in enumerate(words) if is_self_writing(word)]
    if not own:
        cited_locator = any(re.fullmatch(r'ו?(?:כתב|כתבו|פירש|פירשו|פירוש|פי["\'])', word)
                            and len(before) - i <= 6 and all(w in {
                                'לעיל', 'לקמן', 'להלן', 'שם', 'התם', 'בסמוך', 'כבר'}
                                for w in before[i + 1:])
                            for i, word in enumerate(before))
        return 'ambiguous' if postfix_ambiguous or cited_locator else None
    at = own[-1]
    gap = words[at + 1:]
    outside_gap = before[at + 1:] if at < len(before) else gap
    self_word = words[at].lstrip('ו')
    comparative = (self_word.startswith('כ') and is_self_writing(self_word[1:])
                   or bool(re.fullmatch(r'כד?פי["\']', self_word))
                   or 'כמו' in words[max(0, at - 2):at])
    weak_proof = any(stem in words[at] for stem in
                     ('אמרתי', 'אמרנו', 'הבאתי', 'הבאנו', 'הוכחתי', 'הוכחנו'))
    if (comparative or weak_proof) and any(w.startswith('ו') and w not in ('ולעיל', 'ולקמן', 'ולהלן', 'ובסמוך')
                           for w in gap):
        return None  # the completed "as I explained" does not own a new citation
    after_native = bool(native_after and (
        _NATIVE_CITATION_VERB_RE.fullmatch(native_after[0]) or
        native_after[0] == 'נמי' and len(native_after) > 1 and
        _NATIVE_CITATION_VERB_RE.fullmatch(native_after[1])))
    if (max(0, len(before) - at - 1) > 6 or len(gap) > 12
            or any(_NATIVE_CITATION_VERB_RE.fullmatch(w) or w in _ATTRIBUTION_BREAKS for w in gap)
            or after_native and any(w.startswith('ו') and w not in
                ('ולעיל', 'ולקמן', 'ולהלן', 'ובסמוך') for w in gap)):
        return None
    if weak_proof and any(re.match(r'ו?מ(?:פרק|פ["\']|ריש|סוף|שלהי|ההיא)', word) for word in gap):
        return None  # bringing a proof FROM Gemara does not claim to write there
    if not self_locator_gap_is_clear(outside_gap, target=target):
        return 'ambiguous'  # an unknown locator is no positive proof of Gemara
    # These predicates may introduce a quotation FROM Gemara. Preserve an
    # established candidate, but do not invent either work without an own-text
    # relative locator or a stronger writing predicate.
    if (weak_proof
            and not re.search(r'(?<![א-ת])ו?(?:לעיל|לקמן|להלן|למעלה|למטה|שם)(?![א-ת])',
                              ' '.join(gap))):
        return 'ambiguous'
    quoted_by = words[max(0, at - 4):at]
    if any(_WRITING_ATTRIBUTION_RE.fullmatch(w) or _CITED_WRITING_RE.fullmatch(w)
           for w in quoted_by):
        if (any(w in ('הרב', 'רבנו', 'רבינו', 'הגאון', 'ספר', 'חידושי', 'בחידושי') for w in quoted_by)
                or any(re.search(r'[א-ת]["\'][א-ת]', w)
                       and w not in _RELATIVE_DISCOURSE_ABBREVIATIONS
                       and not _is_canonical_numeral(re.sub(r'[^א-ת]', '', w)) for w in quoted_by)):
            return 'other'
    if any(_EXTERNAL_ATTRIBUTION_RE.fullmatch(w) for w in words[max(0, at - 2):]):
        return 'other'
    return 'self'


def self_citation_direction(content, start, end):
    anchor_side = _relative_side(_plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[start:end])))
    if anchor_side:
        return anchor_side
    prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start])
    return _relative_side(' '.join(clause_before(prefix, len(prefix))[-6:]))


def named_commentary_citation_ref(target, content, start, end, ref_factory):
    """Upgrade a validated Gemara address to its explicitly named direct commentary.

    Failure leaves the existing Gemara link intact. Never infer a segment from
    a Gemara segment, collapse a chapter range, or equate R"T or a different
    Tosafot work with the ordinary Tosafot commentary.
    """
    if (ref_factory is None or not _bavli_tractate_itself(target.index)
            or not target.sections or not target.toSections
            or citation_local_attribution(content, start, end, target=target) != 'other'):
        return None
    if not existing_base_address_agrees(target, content[start:relative_address_end(
            content, start, end)], ref_factory, prefix=content[:start], following=content[end:]):
        return None
    words, _ = citation_postfix_words(content, start, end)
    prefix_family = citation_prefix_commentary(content, start, end, target=target)
    families = {prefix_family} if prefix_family else set()
    for i, word in enumerate(words[:3]):
        if re.fullmatch(r'ו?[בכלמד]?(?:רש["\']י|קונטרס|קונט\')|פרש["\']י', word):
            families.add('Rashi')
        if re.fullmatch(_TOSAFOT_WRITER, word):
            # The following abbreviation/name can identify another work.
            # Only an unqualified name, DH, or writing predicate is proven.
            rest = words[i + 1:]
            if rest[:1] == ['שם']:
                rest = rest[1:]
            coordinated_clause = bool(rest and rest[0].startswith('ו')
                                      and not _EXTERNAL_ATTRIBUTION_RE.fullmatch(rest[0]))
            if (rest and not re.fullmatch(r'[ברס]?ד["\']ה', rest[0])
                    and not _WRITING_ATTRIBUTION_RE.fullmatch(rest[0]) and not coordinated_clause):
                return None
            families.add('Tosafot')
    if len(families) != 1:
        return None
    first, last = target.sections[0], target.toSections[0]
    title = next(iter(families)) + ' on ' + target.index.title
    if first == last:
        commentary = _amud_ref(title, (first + 1) // 2, 'א' if first % 2 else 'ב', ref_factory)
    elif first % 2 and last == first + 1:
        try:
            commentary = ref_factory(f'{title} {(first + 1) // 2}')
        except Exception as error:
            if isinstance(error, (ValueError, IndexError)) or any(
                    cls.__name__ == 'InputError' and cls.__module__ == 'sefaria.system.exceptions'
                    for cls in type(error).__mro__):
                return None
            raise
    else:
        return None
    return commentary if (commentary is not None
        and _commented_tractates(commentary, ref_factory) == [target.index.title]
        and target_has_text(commentary)) else None


def named_relative_scope_is_clear(linker, content, start, base, commentary):
    """A named writer proves ownership, not the relative citation's tractate.

    Keep foreign work locators in the governing clause even when the nearest
    predicate names the expected commentary. Ordinary prose and sage acronyms
    need not become Gemara quotation predicates to cite a named commentary.
    """
    from sefaria.model.linker.ref_part import LEAF_TRIE_ENTRY

    prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start])
    words = _attribution_tokens(' '.join(clause_before(prefix, len(prefix))))
    if len(words) > 512:
        return False
    trie = linker._ref_resolver.get_ref_part_title_trie()
    allowed = {base.index.title, 'Mishnah ' + base.index.title, commentary.index.title}
    for i, word in enumerate(words):
        if word in ('ספר', 'בספר', 'חידושי', 'בחידושי'):
            return False
        known_writer = False
        for size in (1, 2, 3):
            if i + size > len(words):
                break
            node, _ = trie.get_continuations(' '.join(words[i:i + size]), allow_partial=False)
            if node is None or LEAF_TRIE_ENTRY not in node:
                continue
            for entry in node[LEAF_TRIE_ENTRY]:
                try:
                    named = entry.ref()
                except Exception:
                    continue
                if (getattr(named.index, 'dependence', None)
                        or getattr(named.index, 'base_text_titles', None)
                        or _top_category(named.index) in ('Talmud', 'Mishnah', 'Tosefta')):
                    if named.index.title not in allowed:
                        return False
                    known_writer = True
        if (not known_writer and i and re.search(r'[א-ת]["\'][א-ת]', word)
                and re.fullmatch(r'ו?(?:עיין|ראה|כתב|פירש|הרב|הגאון|רבנו|רבינו)', words[i - 1])
                and not _EXTERNAL_ATTRIBUTION_RE.fullmatch(word)):
            return False
    return True


def attributed_address_parts(anchor, tractate, ref_factory, *, verified_target=None):
    """Read printed addresses for validation, without creating a new recovery.

    Existing citations use d+numeral (דל"ט), a numbered daf such as פ"ח with
    an explicit amud, and quoted amud letters. Do not mistake דף ע"ב (daf72)
    for a daf named "דף" followed by amud b.
    """
    parts = []
    for match in re.finditer(rf'(?<![א-ת]){_DAF_ADDRESS}', anchor):
        if match['daf'] == 'דף' and not match['prefix']:
            continue
        letters = re.sub(r'[^א-ת]', '', match['daf'])
        original_letters = letters
        if letters.startswith('ד') and not _is_canonical_numeral(letters):
            letters = letters[1:]
        explicit_amud = match['amud'] or match['comma']
        side = explicit_amud or _PUNCT_SIDE.get(match['mark'])
        spelled_daf = ((match['prefix'] or '').startswith('דף') or letters != original_letters)
        known_page = (verified_target is not None and bool(verified_target.sections)
                      and verified_target.sections[0] <= 2 * (_numeral(letters) or 0)
                      and (verified_target.sections[0] + 1) // 2 == _numeral(letters)
                      and (verified_target.toSections[0] + 1) // 2 == _numeral(letters))
        if side and _is_canonical_numeral(letters) and (explicit_amud or spelled_daf or known_page):
            ref = _amud_ref(tractate, _numeral(letters), side, ref_factory)
        else:
            ref = _address_ref(match, tractate, ref_factory)
        parts.append((match.start(), match.end(), ref))
    for match in re.finditer(rf'(?<![א-ת])({_UNTITLED_DAF})\s+([אב])[\'\"](?![א-ת])', anchor):
        if any(left < match.end() and match.start() < right for left, right, _ in parts):
            continue
        letters = re.sub(r'[^א-ת]', '', match[1])
        ref = _amud_ref(tractate, _numeral(letters), match[2], ref_factory) if _is_canonical_numeral(letters) else None
        parts.append((match.start(), match.end(), ref))
    return sorted(parts, key=lambda p: p[0])


def attributed_daf_address(target, content, start, end, ref_factory, *, repair_printed=False):
    """Normalize a printed attributed amud before checking either ownership path."""
    end = relative_address_end(content, start, end)
    anchor = _NIQQUD_RE.sub('', _plain_quotes(_bare_anchor(_QUOTE_HTML_TAG_RE.sub(' ', content[start:end]))))
    matches = attributed_address_parts(anchor, target.index.title, ref_factory, verified_target=target)
    whole = _WHOLE_DAF_RE.fullmatch(target.normal())
    if (whole or repair_printed) and len(matches) == 1 and matches[0][1] == len(anchor):
        printed = matches[0][2]
        if printed is not None:
            contained = (bool(target.sections) and target.sections[0] <= printed.sections[0]
                         and printed.toSections[0] <= target.toSections[0])
            if whole and contained or repair_printed and not contained:
                target = printed
    return target, end


def existing_base_address_agrees(target, anchor, ref_factory, *, prefix='', following=''):
    """Ownership fallback cannot preserve a contradictory or collapsed daf."""
    open_location = _QUOTE_HTML_TAG_RE.sub(' ', anchor).rstrip().endswith('(')
    anchor = _NIQQUD_RE.sub('', _plain_quotes(_bare_anchor(_QUOTE_HTML_TAG_RE.sub(' ', anchor))))
    parts = attributed_address_parts(anchor, target.index.title, ref_factory, verified_target=target)
    whole = re.search(rf'(?<![א-ת])דף\s+({_UNTITLED_DAF})$', anchor)
    work_words = anchor
    spans = [(left, right) for left, right, _ in parts]
    if whole:
        spans.append(whole.span())
    for left, right in sorted(spans, reverse=True):
        work_words = work_words[:left] + ' ' * (right - left) + work_words[right:]
    words = _attribution_tokens(work_words)
    named_in_anchor = any(
        re.fullmatch(rf'ו?[במדל]?(?:מסכת\s+)?{re.escape(_plain_quotes(alias))}',
                     ' '.join(words[i:i + size]))
        for book, aliases, _ in _bavli_chapter_books() if book == target.index.title
        for alias in aliases for i in range(len(words)) for size in (1, 2, 3))
    before = _NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', prefix))).rstrip(' ([')
    if re.search(r'(?:^|\s)ו?(?:עי[\'\"]|עיין|ראה)$', before):
        before = ''  # עי' is an instruction to look, not an Eruvin alias
    for book, aliases, _ in _bavli_chapter_books():
        if book != target.index.title:
            for alias in aliases:
                name = rf'ו?[במדל]?(?:מסכת\s+)?{re.escape(_plain_quotes(alias))}'
                located = rf'ו?[במדל](?:מסכת\s+)?{re.escape(_plain_quotes(alias))}|(?:ו?[במדל]?מסכת\s+){re.escape(_plain_quotes(alias))}'
                prefix_name = located if re.search(r'["\']', _plain_quotes(alias)) else name
                if (not named_in_anchor and re.search(rf'(?:^|\s)(?:{prefix_name})$', before) or any(
                        re.fullmatch(name, ' '.join(words[i:i + size]))
                        for i in range(len(words)) for size in (1, 2, 3))):
                    return False
    addresses = [ref for _, _, ref in parts]
    if addresses:
        return (all(address is not None for address in addresses)
                and target.sections[:1] == addresses[0].sections
                and target.toSections[:1] == addresses[-1].toSections)
    if whole:
        letters = re.sub(r'[^א-ת]', '', whole[1])
        return (_is_canonical_numeral(letters) and bool(target.sections)
                and (target.sections[0] + 1) // 2 == _numeral(letters)
                and (target.toSections[0] + 1) // 2 == _numeral(letters))
    if _chapter_marker(anchor):
        # A chapter NER span may stop before its printed title continuation
        # and daf: "פ' כל המנחות" + "באות מצה (לעיל נה.)". An established
        # chapter guess cannot contradict that immediately attached address.
        tail = _NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', following)))
        if open_location:
            tail = '(' + tail
        attached = re.match(r'^\s*([^().,:;]{0,60}?)\(([^()]{1,80})\)', tail)
        if attached:
            continuation, location = attached.groups()
            if not continuation.strip() or named_chapters(anchor + ' ' + continuation, target):
                printed = [_address_ref(match, target.index.title, ref_factory) for match in
                           re.finditer(rf'(?<![א-ת]){_DAF_ADDRESS}', location)]
                if printed and (len(printed) != 1 or printed[0] is None
                        or not target.sections or not target.toSections
                        or not target.sections[0] <= printed[0].sections[0]
                        or not printed[0].toSections[0] <= target.toSections[0]):
                    return False
    return True  # e.g. a sole existing chapter range, with no printed daf


def own_commentary_self_ref(rr, target, content, start, end, source_ref, ref_factory, *, printed_ref=None,
                           work_antecedent=None, linker=None):
    """Retarget a locally explicit self-citation to the same author's printed daf.

    Do not copy Gemara segment numbers into a commentary, infer a page for a
    bare chapter, or use Rif pagination as Bavli pagination. A counterpart on a
    different tractate must be a real direct Bavli commentary of the same name.
    """
    if (source_ref is None or ref_factory is None or target is None
            or not _bavli_tractate_itself(target.index)
            or len(_commented_tractates(source_ref, ref_factory)) != 1):
        return None
    after, _ = citation_postfix_words(content, start, end)
    if (own_chapters_postfix_self_writing(content[start:end], after)
            and not postfix_self_writing(after)
            and (linker is None or not relative_clause_is_clear(
                linker, rr, content, start, end, source_ref, target, allow_self=True))):
        return None  # the new postfix proof must retain the complete work scope
    anchor = _NIQQUD_RE.sub('', _plain_quotes(_bare_anchor(
        _QUOTE_HTML_TAG_RE.sub(' ', content[start:end]))))
    matches = list(re.finditer(rf'(?<![א-ת]){_DAF_ADDRESS}', anchor))
    quoted = list(re.finditer(rf'(?<![א-ת])(?P<daf>{_UNTITLED_DAF})\s+(?P<side>[אב])[\'\"](?![א-ת])', anchor))
    match = matches[0] if len(matches) == 1 and matches[0].end() == len(anchor) else None
    if printed_ref is None and (len(matches) + len(quoted) > 1 or re.search(r'[-–—]|\sעד\s', anchor)
                                or has_raw_part_type(rr, 'RANGE')):
        return None
    printed = printed_ref or (_address_ref(match, target.index.title, ref_factory) if match else None)
    if printed is None and len(quoted) == 1 and quoted[0].end() == len(anchor):
        token = re.sub(r'[^א-ת]', '', quoted[0]['daf'])
        if _is_canonical_numeral(token):
            printed = _amud_ref(target.index.title, _numeral(token), quoted[0]['side'], ref_factory)
    whole = re.search(rf'(?<![א-ת])דף\s+({_UNTITLED_DAF})$', anchor)
    if printed is None and whole and len(re.findall(r'(?<![א-ת])דף(?![א-ת])', anchor)) == 1:
        token = re.sub(r'[^א-ת]', '', whole[1])
        if _is_canonical_numeral(token):
            try:
                printed = ref_factory(f'{target.index.title} {_numeral(token)}')
            except Exception as error:
                if isinstance(error, (ValueError, IndexError)) or any(
                        cls.__name__ == 'InputError' and cls.__module__ == 'sefaria.system.exceptions'
                        for cls in type(error).__mro__):
                    return None
                raise
    if printed is None:
        relative = explicit_relative_address(content[start:end], source_ref, ref_factory)
        printed = relative[0] if relative else None
    if printed is None or printed.index.title != target.index.title or not target_has_text(printed):
        return None
    source_base = _commented_tractates(source_ref, ref_factory)
    prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start])
    outside = clause_before(prefix, len(prefix))
    writing = [i for i, word in enumerate(outside) if is_self_writing(word)]
    locator_before = outside[writing[-1] + 1:] if writing else outside[-6:]
    numeric = [match.start() for match in matches + quoted]
    if whole:
        numeric.append(whole.start())
    chapter_lead = anchor[:min(numeric)].strip().rstrip(' (') if numeric else anchor.split('(', 1)[0]
    locator = _attribution_tokens(' '.join(locator_before) + ' ' + chapter_lead)
    # A printed daf cannot acquire this author's commentary when the very
    # chapter governing it proves a different location. Check both sides of
    # the NER boundary; preserve the ordinary base fallback on failed ownership.
    chapter_locator = locator
    if postfix_self_writing(citation_postfix_words(content, start, end)[0]):
        # A postfix writer owns the current location. A coordinated, explicitly
        # named work/chapter starts that location, even outside the NER span;
        # retain its attached chapter, but not a completed earlier citation's.
        location_start = 0
        work_aliases = next((aliases for book, aliases, _ in _bavli_chapter_books()
                             if book == printed.index.title), ())
        for i, word in enumerate(locator):
            before_word = locator[i - 1] if i else ''
            coordinated = word.startswith('ו') or before_word in ('ו', 'ובמסכת', 'ובמסכתא')
            if not coordinated:
                continue
            names_work = any(re.fullmatch(
                rf'ו?[במדל]?(?:מסכת\s+)?{re.escape(_plain_quotes(alias))}',
                ' '.join(locator[i:i + size]))
                for alias in work_aliases for size in (1, 2, 3))
            if _chapter_marker(word) or names_work:
                location_start = i - 1 if before_word in ('ו', 'ובמסכת', 'ובמסכתא') else i
        chapter_locator = locator[location_start:]
    for i, word in enumerate(chapter_locator):
        if not _chapter_marker(word):
            continue
        # A tractate's title may also name its first chapter. Only an explicit
        # chapter locator may contradict ownership; bare title suffixes cannot.
        located = []
        for end_at in range(i + 1, len(chapter_locator) + 1):
            lead = ' '.join(chapter_locator[i:end_at])
            works = set().union(*(_chapter_alias_works(False).get(name, set())
                                  for name in chapter_lead_names(lead)))
            chapters = named_chapters(lead, printed)
            if works or chapters:
                located.append((works, chapters))
        if located:
            # A numbered word can start a chapter's name. Its complete title
            # takes precedence over the shorter ordinal interpretation.
            works, chapters = located[-1]
            if works and printed.index.title not in works:
                return None
            if chapters and not any(chapter.overlaps(printed) for chapter in chapters):
                return None
    if source_base != [printed.index.title]:
        explicit_work = any(
            re.fullmatch(rf'ו?[במדל]?(?:מסכת\s+)?{re.escape(_plain_quotes(alias))}',
                         ' '.join(locator[i:i + size]))
            for book, aliases, _ in _bavli_chapter_books() if book == printed.index.title
            for alias in aliases for i in range(len(locator)) for size in (1, 2, 3))
        inherited_work = (has_raw_part_type(rr, 'IBID') and work_antecedent is not None
                          and work_antecedent.index.title == printed.index.title)
        names = chapter_lead_names(chapter_lead)
        works = set().union(*(_chapter_alias_works().get(name, set()) for name in names))
        unique_chapter = (works == {printed.index.title}
                          and any(chapter.overlaps(printed) for chapter in named_chapters(chapter_lead, printed)))
        if not explicit_work and not inherited_work and not unique_chapter:
            # An unnamed own chapter belongs to the source commentary, never
            # to an unrelated upstream tractate guess at the same number.
            source_work = source_base[0]
            if list(printed.sections) == list(printed.toSections):
                corrected = _amud_ref(source_work, (printed.sections[0] + 1) // 2,
                                      'א' if printed.sections[0] % 2 else 'ב', ref_factory)
            else:
                try:
                    corrected = ref_factory(f'{source_work} {(printed.sections[0] + 1) // 2}')
                except Exception:
                    return None
            if (corrected is None or not _chapter_marker(chapter_lead)
                    or not any(chapter.overlaps(corrected) for chapter in named_chapters(chapter_lead, corrected))
                    or not target_has_text(corrected)):
                return None
            printed = corrected
    if has_raw_part_type(rr, 'RELATIVE'):
        proven = explicit_relative_address(content[start:end], source_ref, ref_factory)
        if (proven is None or proven[0].index.title != printed.index.title
                or proven[0].sections != printed.sections or proven[0].toSections != printed.toSections):
            return None
    direction = self_citation_direction(content, start, end)
    if (has_raw_part_type(rr, 'RELATIVE') and direction is None
            or direction is not None and (source_base != [printed.index.title]
                or _on_stated_side(printed, source_ref, direction) is None)):
        return None
    for book, aliases, _ in _bavli_chapter_books():
        if book == printed.index.title:
            continue
        if any(re.fullmatch(rf'ו?[במדל]?(?:מסכת\s+)?{re.escape(_plain_quotes(alias))}',
                            ' '.join(locator[i:i + size]))
               for alias in aliases for i in range(len(locator)) for size in (1, 2, 3)):
            return None
    family = source_ref.index.title.rsplit(' on ', 1)[0]
    title = family + ' on ' + printed.index.title
    if list(printed.sections) != list(printed.toSections):
        try:
            own = ref_factory(f'{title} {(printed.sections[0] + 1) // 2}')
        except Exception:
            return None
    else:
        own = _amud_ref(title, (printed.sections[0] + 1) // 2,
                        'א' if printed.sections[0] % 2 else 'ב', ref_factory)
    if (own is None or _commented_tractates(own, ref_factory) != [printed.index.title]
            or not target_has_text(own)):
        return None
    offered = [candidate for candidate in candidate_refs(rr)
               if candidate.index.title == own.index.title
               and candidate.sections[:1] == own.sections
               and candidate.toSections[:1] == own.toSections and target_has_text(candidate)]
    return offered[0] if len(offered) == 1 else own


def relative_requires_scope_proof(source_ref, anchor):
    """Apply the audited ownership veto without discarding other legacy targets."""
    if _bavli_tractate_itself(getattr(source_ref, 'index', None)):
        return False
    return (getattr(getattr(source_ref, 'index', None), 'title', '').startswith('Tosafot on ')
            or bool(re.search(r'(?<![א-ת])בסמוך(?![א-ת])', anchor)))


def chapter_quotation_clause(linker, words, target):
    """Find a new native quotation within an independently verified chapter.

    A nearby work/writer locator stays attached: 'בגיטין דתנן' and
    'רש"י אמר' cannot lose their owner merely because a predicate follows it.
    Unprefixed predicates require a coordinating quotation marker.
    """
    # "קשה לר\"ת דעד כאן לא פליגי ר\"מ ור' יהודה בפרק ..." quotes
    # a new dispute between explicitly named sages. The questioner's writer
    # is not the subject of that dispute. Require the complete two-subject
    # clause, and use this only after the caller proved chapter membership.
    sage = r'''(?:ר"[משיע]|ר' (?:מאיר|שמעון|יהודה|יוסי|עקיבא|ישמעאל|אליעזר|אלעזר))'''
    dispute = rf'ד(?:עד כאן לא |לא )?פליגי {sage} ו{sage}'
    for i in range(len(words)):
        question = (i == 2 and re.fullmatch(r'ו?(?:קשה|קשיא|תימה)', words[0])
                    and re.fullmatch(r'ל(?:ר"ת|רש"י|רמב"ם|רמב"ן|רשב"א)', words[1]))
        if question and re.fullmatch(dispute, ' '.join(words[i:])):
            return words[i:]
    for i in range(len(words) - 1, 0, -1):
        word = _NIQQUD_RE.sub('', _plain_quotes(words[i])).strip('(),;:.')
        predicate = _NATIVE_CITATION_VERB_RE.fullmatch(word)
        nominal = re.fullmatch(r'ו?דאיכא סתמא אחרינא', ' '.join(words[i:]))
        if predicate is None and nominal is None:
            continue
        if predicate is not None and not (predicate['prefix'].lstrip('ו')
                or words[i - 1] in ('והא', 'הא')
                or (word.startswith('ו') and words[i + 1:i + 2] == ['נמי'])):
            continue
        nearby = words[max(0, i - 3):i]
        # A complete nominal quotation has the same ownership veto as a verb.
        # Its existence must not be negated immediately before the phrase.
        if nominal is not None and any(re.fullmatch(r'ו?[דשכ]?(?:לא|אין|לית)', w) for w in nearby):
            continue
        if any(is_self_writing(w) or _CITED_WRITING_RE.fullmatch(w) for w in nearby):
            continue
        if clause_names_elsewhere(linker, nearby, target, target.index.title,
                                  allow_discourse=nominal is not None):
            continue
        return words[i:]
    return words


_DISCUSSION_PREDICATES = ('פליגי', 'איפליגו', 'איפלגו')
# Words that turn a following bare tractate name into a work/section locator.
_TOPIC_NAME_GOVERNOR_RE = re.compile(
    r"ו?[בכלמדש]?(?:מס['\"]?|מסכת|מסכתא|מסכתות|הל['\"]?|הלכות|הלכה|פרק|פ['\"]|עיין|ע['\"]|"
    r"ראה|גמ['\"]?|גמרא|ש\"ס|בבלי|ירושלמי|ירוש['\"]?|תוספתא|תוספ?['\"]|תוספות|ספר|ספרי|"
    r"רמב\"ם|טור|שו\"ע|דף|סוגיא|סוגיית|סוגיין|ריש|סוף|שלהי|שילהי|משנה|מתני['\"]?)")


def _is_discussion_predicate(word):
    native = _NATIVE_CITATION_VERB_RE.fullmatch(word)
    return word in _DISCUSSION_PREDICATES or bool(native and not native['prefix'])


def coordinated_discussion_tractates(scope, visible_prefix):
    """Tractates whose coordinated citation governs the completed discussion in scope.

    Either inside the scope ('ובגיטין פליגי ...') or, when the scope opens with
    the discussion predicate, immediately before the parenthesized address
    that closed the clause ('ובמס' נדרים (דף עד.) פליגי ...', Otzaria/otzaria#6778).
    """
    aliases = collections.defaultdict(set)
    for title, names, _ in _bavli_chapter_books():
        for name in names:
            aliases[_plain_quotes(name)].add(title)

    def named(words):
        for size in (1, 2, 3):
            if size > len(words):
                break
            phrase = ' '.join(words[-size:])
            match = re.fullmatch(r"ו[במדל]?(?:(?:מס'|מסכת)\s+)?(.+)", phrase)
            if match and match[1] in aliases:
                return aliases[match[1]]
        return set()

    found = set()
    for i in range(1, len(scope)):
        if _is_discussion_predicate(scope[i]):
            for size in (1, 2, 3):
                if i - size >= 0 and scope[i - size].startswith('ו'):
                    found |= named(scope[i - size:i])
    if scope and _is_discussion_predicate(scope[0]):
        text = _plain_quotes(visible_prefix).rstrip(' ([')
        cut = max(text.rfind(mark) for mark in '.:;()[]')
        if cut >= 0 and text[cut] == ')':
            opening = text.rfind('(', 0, cut)
            if opening >= 0 and re.fullmatch(
                    r"\s*(?:דף\s+)?[א-ת]{1,3}['\"]?(?:[.:]|\s+ע[\"']?[אב]['\"]?)?\s*", text[opening + 1:cut]):
                found |= named(text[:opening].split()[-3:])
    return found


def drop_coordinated_topic_mentions(words, tractates):
    """Drop a bare, ungoverned repetition of the coordinated tractate's name.

    Inside its own completed discussion such a word is subject matter ('להפרת
    נדרים' after 'ובמס' נדרים (...) פליגי'), not a second locator. Prefixed or
    governed forms ('בנדרים', 'מס' נדרים'), other tractates and the clause's
    final word remain for the caller's foreign-work check.
    """
    if not tractates:
        return words
    names = {_plain_quotes(name) for title, aliases, _ in _bavli_chapter_books()
             if title in tractates for name in aliases if ' ' not in name.strip()}
    return [word for i, word in enumerate(words)
            if not (word in names and i + 1 < len(words)
                    and not (i and _TOPIC_NAME_GOVERNOR_RE.fullmatch(words[i - 1])))]


def _sage_argument_abbreviation(word, previous_word):
    """A comparison to a sage, or an explicitly governed Beit Shammai/Hillel argument."""
    return bool(re.fullmatch(r'ו?[בלמשה]?כדר"[משיע]', word)
                or re.fullmatch(r'ו?ד?ב"[שה]', word)
                and previous_word in ('טעמא', 'אליבא', 'סברי', 'דברי'))


def completed_tractate_discussion_clause(words):
    """Retain all scope except a coordinated tractate's completed discussion.

    This is used only before a coordinated own-chapter locator followed by a
    new discussion predicate. No author, unknown book or intervening locator
    is removed. The caller bounds the clause and checks the remaining words.
    """
    aliases = {_plain_quotes(alias) for _, names, _ in _bavli_chapter_books() for alias in names}
    kept = []
    at = 1 if words[:1] == ['ז"ל'] else 0
    while at < len(words):
        skipped = 0
        if words[at].startswith('ו'):
            for size in (1, 2, 3):
                if at + size >= len(words):
                    break
                phrase = ' '.join(words[at:at + size])[1:]
                predicate = words[at + size]
                native = _NATIVE_CITATION_VERB_RE.fullmatch(predicate)
                discussion = predicate in ('פליגי', 'איפליגו', 'איפלגו') or native and not native['prefix']
                if discussion and (phrase in aliases or phrase[:1] in 'במדל' and phrase[1:] in aliases):
                    skipped = size
                    break
        if skipped:
            at += skipped
        else:
            kept.append(words[at])
            at += 1
    return kept


def relative_clause_is_clear(linker, rr, content, start, end, source_ref, target, *,
                             allow_self=False, chapter_proof=()):
    """A scoped relative address may quote a discussion, not the earlier writer.

    Keep unknown writer acronyms and governing commentary/self attributions out.
    Ordinary Talmud abbreviations and unfinished regular-word title prefixes do
    not name a book. A native discussion predicate can separate Tosafot's Rashi/
    Rabbenu Tam attribution from the Gemara address that follows it.
    """
    # A caller with an independently proved local heading may retain its own
    # writing predicate. Unknown/foreign work names still pass every guard below.
    attribution = citation_local_attribution(content, start, end)
    if (commentary_qualifier_after(content, end) or has_raw_part_type(rr, "DH")
            or attribution and not (allow_self and attribution == 'self')):
        return False
    anchor = _NIQQUD_RE.sub('', _plain_quotes(content[start:end]))
    own_chapters = _OWN_CHAPTERS_RELATIVE_RE.match(_bare_anchor(_QUOTE_HTML_TAG_RE.sub(' ', anchor)))
    prefix_words = clause_before(content, start)
    if own_chapters:
        visible_prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start])
        prefix_words = _attribution_tokens(' '.join(clause_before(visible_prefix, len(visible_prefix))))
        if not allow_self and any(is_self_writing(word) for word in prefix_words):
            return False
    words = [word for word in prefix_words if not is_self_writing(word)]
    def located_chapters(lead):
        exact = named_chapters(lead, target)
        return exact or (_unique_short_chapter(chapter_lead_names(lead),
                         _book_chapters(target.index.title)) if chapter_proof else ())
    # Discourse can narrow the governing clause only after an independently
    # verified chapter contains the address. Bare relatives keep the full clause.
    chapter_lead = anchor.split('(', 1)[0].strip()
    located = any(chapter.overlaps(target) for chapter in chapter_proof) or (
        _chapter_marker(chapter_lead) and any(
            chapter.overlaps(target) for chapter in located_chapters(chapter_lead)))
    if not located:
        # The chapter may end immediately before the NER span: 'כדתניא בפ"ק
        # (לעיל דף ב.)'. Moving an entity boundary cannot change its owner.
        located = any(_chapter_marker(word) and any(
            chapter.overlaps(target) for chapter in located_chapters(' '.join(words[i:])))
            for i, word in enumerate(words))
    tail = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[end:])).lstrip(' )]')
    after = tail.split()[:2]
    after_native = bool(after and (
        _NATIVE_CITATION_VERB_RE.fullmatch(after[0])
        or after[0] == 'נמי' and len(after) > 1 and _NATIVE_CITATION_VERB_RE.fullmatch(after[1])))
    coordinated_relative = bool(re.match(r'^ו(?:לעיל|לקמן|להלן)(?![א-ת])', anchor))
    if after_native and (located or coordinated_relative):
        # 'ומיהו בפרק X (...) משמע' and 'ולעיל (...) נמי אמרינן'
        # introduce a new Gemara quotation after an earlier explanation. Keep
        # adjacent writer/work locators; an uncoordinated self-citation cannot
        # acquire a different owner merely from a later Gemara word.
        transitions = [i for i, word in enumerate(words)
                       if word in ('ומיהו', 'מיהו', 'אבל', 'אולם', 'ברם', 'ואילו', 'ועוד')]
        at = transitions[-1] if transitions else len(words) if coordinated_relative else None
        nearby = [] if at is None else words[max(0, at - 3):at]
        if transitions:
            nearby = [w for w in nearby if not is_self_writing(w)]
        if at is not None and not clause_names_elsewhere(linker, nearby, target, target.index.title):
            words = words[at:]
    if (own_chapters and own_chapters[1].startswith('ו') and words
            and (after_native or after and re.fullmatch(r'איפליגו|איפלגו|פליגי', after[0]))):
        # A new, explicitly quoted discussion can follow a completed Gemara
        # clause ('ובגיטין פליגי ... ובפרקין דלעיל (...) איפליגו'). Inspect the
        # WHOLE prefix, including self predicates filtered out above. Only a
        # coordinated tractate immediately governing an earlier discussion
        # may be left behind; distance alone never detaches a writer/work.
        scope = prefix_words
        if len(scope) <= 64:
            prior = completed_tractate_discussion_clause(scope)
            prior = drop_coordinated_topic_mentions(
                prior, coordinated_discussion_tractates(scope, visible_prefix))
            if (not any(is_self_writing(w) or _CITED_WRITING_RE.fullmatch(w) for w in scope)
                    and not clause_names_elsewhere(linker, prior, target, target.index.title,
                        allow_discourse=True, extra_discourse=_OWN_CHAPTERS_DISCOURSE_ABBREVIATIONS)):
                words = []
    if located:
        words = chapter_quotation_clause(linker, words, target)
    self_writing = any(is_self_writing(word) for word in words)
    cited_writing = (bool(own_chapters) and any(_CITED_WRITING_RE.fullmatch(word) for word in words)
        or not has_raw_part_type(rr, 'RELATIVE') and any(
        _CITED_WRITING_RE.fullmatch(_NIQQUD_RE.sub('', word).strip('(),;:.'))
        and len(words) - i <= 7 and self_locator_gap_is_clear(words[i + 1:])
        for i, word in enumerate(words)))
    if (not self_writing and not cited_writing
            and (not words or not clause_names_elsewhere(linker, words, target, target.index.title))):
        return True
    if len(words) > 512:
        return False
    words = [_NIQQUD_RE.sub('', _plain_quotes(word)).strip('(),;:.') for word in words]
    raw_anchor = _NIQQUD_RE.sub('', _plain_quotes(content[start:end]))
    native = [i for i, word in enumerate(words) if _NATIVE_CITATION_VERB_RE.fullmatch(word)]
    for i, word in enumerate(words):
        if word in ('ההיא', 'מפרש') and (words[i + 1:] == ['ד'] or
                i == len(words) - 1 and raw_anchor.startswith('ד')):
            native.append(i)
    last_native = max(native, default=-1)
    writers = [i for i, word in enumerate(words)
               if _CITED_WRITING_RE.fullmatch(word) or is_self_writing(word)]
    # A governing "פירש לעיל" stays a commentary even if its later text quotes Gemara.
    if any(i > last_native for i in writers):
        return False
    tosafot = getattr(getattr(source_ref, 'index', None), 'title', '').startswith('Tosafot on ')
    from sefaria.model.linker.ref_part import LEAF_TRIE_ENTRY
    trie = linker._ref_resolver.get_ref_part_title_trie()
    own = {target.index.title, 'Mishnah ' + target.index.title}
    def attribution(i):
        # "רש״י אמר לעיל" could still refer to Rashi's own discussion.
        # Require an intervening explanation before its Gemara predicate,
        # or the explicitly subordinate "ר״ת מפרש דלקמן ..." form.
        explanation = (last_native - i >= 3 and any(j < last_native for j in writers))
        subordinate = (i + 1 == last_native and words[last_native] == 'מפרש'
                       and raw_anchor.startswith('ד')
                       and bool(re.fullmatch(r'ו?[בכלמד]?ר"ת', words[i])))
        return tosafot and (explanation or subordinate)
    for i, word in enumerate(words):
        # Do not turn a named but otherwise unknown writer into a discourse abbreviation.
        governed = i > 0 and re.fullmatch(
            r'ו?(?:עיין|ראה|כתב|פירש|ספר|הרב|הגאון|רבנו|רבינו)', words[i - 1])
        variants = {word[n:] for n in range(3)
                    if n == 0 or re.fullmatch(r'[ובכלמדשה]{1,2}', word[:n])}
        sage_argument = (tosafot and not governed
                         and _sage_argument_abbreviation(word, words[i - 1] if i else None))
        discourse = (_RELATIVE_DISCOURSE_ABBREVIATIONS | _OWN_CHAPTERS_DISCOURSE_ABBREVIATIONS
                     if own_chapters else _RELATIVE_DISCOURSE_ABBREVIATIONS)
        common = (bool(variants & discourse) or sage_argument) and not governed
        rt = bool(re.fullmatch(r'ו?[בכלמד]?ר"ת', word))
        rashi = bool(re.fullmatch(r'ו?[בכלמד]?רש"י', word))
        kuntres = bool(re.fullmatch(r'ו?[בכלמה]?(?:קונטרס|קונט\')', word))
        if rt or rashi or kuntres:
            if not attribution(i):
                return False
            continue
        if re.fullmatch(r'ו?[בכלמדשה]{0,2}(?:ש"ס|גמרא|גמ[\'"]?|מתני[\'"]?|מתניתין)', word):
            continue  # a generic Gemara/Mishnah descriptor identifies no other work
        if any(_chapter_marker(lead) for lead in chapter_lead_names(word) | {word}):
            if not any(chapter.overlaps(target) for j in range(i + 1, len(words) + 1)
                       for chapter in located_chapters(' '.join(words[i:j]))):
                return False
            continue  # a proven פ״ג/ס״פ is an address, not an unknown author acronym
        if re.search(r'[א-ת]["\'][א-ת]', word) and not common:
            letters = re.sub(r'[^א-ת]', '', word)
            if governed or not _is_canonical_numeral(letters):
                return False
        if word in ('ספר', 'בספר', 'חידושי', 'בחידושי'):
            return False
        # A discourse abbreviation is not enough to dismiss a complete known
        # commentary alias (e.g. מ״מ / ע״י). Those ambiguous readings stay out.
        for length in (1, 2, 3):
            if i + length > len(words):
                break
            node, _ = trie.get_continuations(' '.join(words[i:i + length]), allow_partial=False)
            if node is None or LEAF_TRIE_ENTRY not in node:
                continue
            for named_node in node[LEAF_TRIE_ENTRY]:
                try:
                    named = named_node.ref()
                except Exception:
                    continue
                if getattr(named.index, 'dependence', None) or getattr(named.index, 'base_text_titles', None):
                    title = named.index.title
                    if attribution(i) and (title.startswith('Rashi on ') or title == 'Sefer HaYashar'):
                        continue
                    return False
                if _top_category(named.index) not in ('Talmud', 'Mishnah', 'Tosefta') or named.sections:
                    continue  # a bare sage/chapter alias is not a work locator
                if named.index.title not in own:
                    if (named.index.title == 'Mishnah Parah' and word == 'פרה'
                            and i > 0 and words[i - 1] in ('גבי', 'וגבי')
                            and i + 1 < len(words) and words[i + 1] == 'אדומה'):
                        continue  # the red-heifer law, not a tractate locator
                    # כר׳ + a sage's name is "like Rabbi ...", not the
                    # title-trie's coincidentally identical Keritot abbreviation.
                    if (word in ("כר'", "וכר'") and i + 1 < len(words)
                            and words[i + 1] in {
                                'ישמעאל', 'אבא', 'אחא', 'עקיבא', 'מאיר', 'יהודה', 'יוסי',
                                'שמעון', 'אליעזר', 'אלעזר', 'יהושע', 'יוחנן', 'חנינא'}):
                        continue
                    # The resolver's permissive title trie also reads כפרה as
                    # Mishnah Parah, הכלים as Kelim and כר׳ as Keritot. Require
                    # an actual tractate name, with only a locator prefix.
                    title = named.index.get_title('he')
                    title = re.sub(r'^(?:משנה|תוספתא)\s+', '', title)
                    phrase = ' '.join(words[i:i + length])
                    base = re.sub(r'^(?:Mishnah|Tosefta) ', '', named.index.title)
                    aliases = {title}
                    for canonical, book_aliases, _ in _bavli_chapter_books():
                        if canonical == base:
                            aliases.update(book_aliases)
                    if not any(re.fullmatch(rf'ו?[במדל]?{re.escape(_plain_quotes(alias))}', phrase)
                               for alias in aliases):
                        continue
                    # "משבת קפריש" describes the Shabbat prohibition, not a tractate.
                    if named.index.title in ('Shabbat', 'Mishnah Shabbat') and any(
                            w in ('קפריש', 'העלם', 'אמלאכות', 'מלאכה', 'אשבת')
                            for w in words[max(0, i - 2):i + 3]):
                        continue
                    return False
    return True


def explicit_relative_address(anchor, source_ref, ref_factory):
    """The printed own-tractate address; this alone proves no cited work."""
    if (getattr(source_ref, 'index', None) is None or ref_factory is None
            or len(_own_tractates(source_ref, ref_factory)) != 1
            or not _is_talmud_source(source_ref, ref_factory)):
        return None
    anchor = _NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', anchor)))
    recovered = (own_tractate_relative_ref(anchor, source_ref, ref_factory)
                 or untitled_relative_ref(anchor, source_ref, ref_factory)
                 or chapter_located_relative_ref(anchor, source_ref, ref_factory))
    if recovered is None:
        # "בפ\"ב לקמן (דף יז:)": the chapter precedes the relative word,
        # rather than sitting inside its parenthesis.
        at = re.search(r'(?<![א-ת])[וד]?(?:לקמן|לעיל|להלן)(?![א-ת])', anchor)
        if at is None or at.start() == 0:
            return None
        lead = anchor[:at.start()].strip()
        recovered = untitled_relative_ref(anchor[at.start():], source_ref, ref_factory)
        if recovered is None:
            return None
        if at.group().startswith('ד') and _OWN_CHAPTERS_BEFORE_RELATIVE_RE.fullmatch(lead):
            return recovered  # "ובפרקין דלעיל (דף יז:)" (Otzaria/otzaria#6778)
        if not _chapter_marker(lead) or not any(
                chapter.overlaps(recovered[0]) for chapter in named_chapters(lead, recovered[0])):
            return None
    return recovered


def relative_address_end(content, start, end):
    """Include a cut-off amud mark only before a closing bracket or 'ושם'."""
    anchor = _plain_quotes(content[start:end])
    numeral = re.search(rf'(?:^|[\s(])({_UNTITLED_DAF})$', anchor)
    if numeral is None or not _is_canonical_numeral(re.sub(r'[^א-ת]', '', numeral[1])):
        return end
    mark = _AMUD_AFTER_RE.match(content, end)
    if mark is None:
        return end
    tail = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[mark.end():])).lstrip()
    return mark.end() if re.match(r'[)\]]|ו?שם(?![א-ת])', tail) else end


def explicit_own_relative_ref(linker, rr, content, start, end, source_ref, ref_factory):
    """One printed relative amud with independently checked source and ownership."""
    if _bavli_tractate_itself(getattr(source_ref, 'index', None)):
        return None  # base Gemara retains its successful-candidate/ibid behavior
    recovered = explicit_relative_address(content[start:end], source_ref, ref_factory)
    if recovered is None:
        return None
    target, direction = recovered
    if any(not _in_tractate(candidate, target.index.title) for candidate in candidate_refs(rr)):
        return None
    construct_locator = _OWN_CHAPTERS_RELATIVE_RE.match(_NIQQUD_RE.sub('', _plain_quotes(
        _bare_anchor(_QUOTE_HTML_TAG_RE.sub(' ', content[start:end])))))
    attribution = citation_local_attribution(content, start, end)
    current = None if getattr(rr, 'resolution_failed', False) or rr.is_ambiguous else _pick_ref(rr)
    if (construct_locator and attribution != 'self'
            and not getattr(rr, 'text_rebuilt', False) and current is not None
            and current.index.title != target.index.title
            and current.sections[:1] == target.sections and current.toSections[:1] == target.toSections):
        return None  # address proof alone cannot replace an established commentary
    chapter_evidence = _chapter_relative_evidence(content[start:end], source_ref, ref_factory)
    if (attribution and chapter_evidence is not None and chapter_evidence[2]
            and (getattr(rr, 'resolution_failed', False) or rr.is_ambiguous
                 or getattr(rr, 'text_rebuilt', False) or _pick_ref(rr) is None)):
        return None  # a new shortened-chapter guess has no legacy ownership exception
    if attribution == 'self':
        own = own_commentary_self_ref(rr, target, content, start, end, source_ref, ref_factory, linker=linker)
        if own is not None:
            current = _pick_ref(rr)
            return (own if current is not None and own.normal() == current.normal()
                    else target), direction
    if attribution:
        # Preserve a resolved base address or the existing independently
        # proved relative path when its ownership cannot be upgraded. New
        # text rebuilds and contradictory work/address candidates stay out.
        if getattr(rr, 'text_rebuilt', False):
            return None
        current = None if getattr(rr, 'resolution_failed', False) or rr.is_ambiguous else _pick_ref(rr)
        legacy = (own_tractate_relative_ref(content[start:end], source_ref, ref_factory)
                  or untitled_relative_ref(content[start:end], source_ref, ref_factory)
                  or chapter_located_relative_ref(content[start:end], source_ref, ref_factory))
        if current is None:
            if legacy is None or legacy[0].normal() != target.normal():
                return None
            prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start])
            before = _attribution_tokens(' '.join(clause_before(prefix, len(prefix))))
            independent_chapter = chapter_located_relative_ref(content[start:end], source_ref, ref_factory) is not None
            offered_work = bool(candidate_refs(rr))
            if (not offered_work and not independent_chapter and (
                    any(_EXTERNAL_ATTRIBUTION_RE.fullmatch(word) for word in before)
                    or attribution == 'other' and any(is_self_writing(word) for word in before))):
                return None
            scope = [word for word in before
                     if not is_self_writing(word) and not _CITED_WRITING_RE.fullmatch(word)]
            if (not offered_work and not independent_chapter and not any(is_self_writing(word) for word in before)
                    and any(re.fullmatch(r'ו?(?:כתב|כתבו|פירש|פירשו|פירוש|פי["\'])', word) for word in before)
                    and clause_names_elsewhere(linker, scope, target, target.index.title)):
                return None
            current = target
        elif current.index.title != target.index.title:
            return None
        elif current.sections[:1] != target.sections or current.toSections[:1] != target.toSections:
            if (len(current.sections) == 1 and current.sections[0] % 2
                    and current.toSections == [current.sections[0] + 1]
                    and current.sections[0] <= target.sections[0] <= current.toSections[0]):
                current = target  # the printed amud independently narrows a whole daf
            else:
                return None
        if not existing_base_address_agrees(target, content[start:end], ref_factory,
                                           prefix=content[:start], following=content[end:]):
            return None
        return current, direction
    current = getattr(rr, 'ref', None)
    if (not getattr(rr, 'is_ambiguous', False) and current is not None
            and current.index.title == source_ref.index.title
            and current.sections[:1] == target.sections and current.toSections[:1] == target.toSections):
        words = clause_before(content, start)
        own_words = [i for i, word in enumerate(words) if is_self_writing(word)]
        nearby_own = words[own_words[-1]:] if own_words else []
        weak_proof = bool(nearby_own and any(stem in nearby_own[0] for stem in
            ('אמרתי', 'אמרנו', 'הבאתי', 'הבאנו', 'הוכחתי', 'הוכחנו')))
        from_source = any(re.match(r'ו?מ(?:פרק|פ["\']|ריש|סוף|שלהי|ההיא)', word) for word in nearby_own[1:])
        if (nearby_own and len(nearby_own) <= 12 and not weak_proof and not from_source and not any(
                _NATIVE_CITATION_VERB_RE.fullmatch(word) for word in nearby_own[1:])):
            return None  # preserve offered own commentary and its legacy history
    # Upstream may interpret the printed numeral as a chapter-relative offset,
    # or offer a whole daf when the amud mark fell outside its NER span. Its
    # work identity still constrains us; its arithmetic must not veto the
    # independently printed, direction-checked address.
    if commentary_qualifier_after(content, end):
        return own_relative_dh_ref(linker, rr, content, start, end, source_ref,
                                   target, direction, ref_factory)
    chapter_proof = (chapter_evidence[1] if chapter_evidence is not None
                     and chapter_evidence[0][0].normal() == target.normal() else ())
    if not relative_clause_is_clear(linker, rr, content, start, end, source_ref, target,
                                    chapter_proof=chapter_proof):
        return None
    current = _pick_ref(rr)
    if ((chapter_evidence is not None and chapter_evidence[2] or construct_locator)
            and not getattr(rr, 'resolution_failed', False) and not rr.is_ambiguous
            and not getattr(rr, 'text_rebuilt', False) and current is not None
            and current.index.title == target.index.title
            and current.sections[:1] == target.sections
            and current.toSections[:1] == target.toSections):
        return current, direction
    return target, direction


def opening_commentary_dh(text):
    """An opening bold DH, short hyphen-separated title or first sentence."""
    for bold in re.finditer(r'<b>(.*?)</b>', text, re.S):
        if hebrew_quote_words(text[:bold.start()]):
            break
        heading = hebrew_quote_words(bold[1])
        if heading:
            return heading
    plain_heading = re.match(r'^(.{1,220}?)\s+[-–—]\s+', _QUOTE_HTML_TAG_RE.sub(' ', text), re.S)
    if plain_heading:
        heading = hebrew_quote_words(plain_heading[1])
        if 1 <= len(heading) <= 24:
            return heading
    plain = _QUOTE_HTML_TAG_RE.sub(' ', text)
    if '.' in plain and '<' not in plain and '>' not in plain:
        heading = hebrew_quote_words(plain.split('.', 1)[0])
        if 1 <= len(heading) <= 12:
            return heading
    return ()


def editorial_commentary_dh_ref(target, content, start, end, source_ref, ref_factory):
    """An attached editorial DH and explicit 'שם ע״א/ב' can correct an amud.

    Require the same daf, a locally governing writing predicate, the source's
    actual direct commentary and one exact opening heading on the printed
    corrected side. Never search adjacent pages or guess a work from a DH.
    """
    if (ref_factory is None or source_ref is None
            or not _bavli_tractate_itself(target.index) or not target.sections
            or (target.sections[0] + 1) // 2 != (target.toSections[0] + 1) // 2
            or _commented_tractates(source_ref, ref_factory) != [target.index.title]
            or citation_prefix_commentary(content, start, end) is not None):
        return None
    tail = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[end:])).lstrip(' )')
    correction = re.match(r'^\[ב?ד["\']ה\s+([א-ת"\' ]+?)\s+שם\s+ע["\']([אב])\]\s*', tail)
    if correction is None:
        return None
    dh = hebrew_quote_words(correction[1])
    if not 1 <= len(dh) <= 5:
        return None
    before = _attribution_tokens(' '.join(clause_before(content, start)))
    writers = [i for i, word in enumerate(before)
               if is_self_writing(word) or _CITED_WRITING_RE.fullmatch(word)]
    if not writers or not self_locator_gap_is_clear(before[writers[-1] + 1:]):
        return None
    if any(_EXTERNAL_ATTRIBUTION_RE.fullmatch(w)
           or w in ('הרב', 'רבנו', 'רבינו', 'הגאון', 'ספר', 'חידושי', 'בחידושי')
           or re.search(r'[א-ת]["\'][א-ת]', w)
               and w not in _RELATIVE_DISCOURSE_ABBREVIATIONS
               and not _is_canonical_numeral(re.sub(r'[^א-ת]', '', w)) for w in before):
        return None
    if not existing_base_address_agrees(target, content[start:end], ref_factory,
                                       prefix=content[:start], following=content[end:]):
        return None
    daf = (target.sections[0] + 1) // 2
    printed = _amud_ref(target.index.title, daf, correction[2], ref_factory)
    direction = self_citation_direction(content, start, end)
    if (printed is None or not target_has_text(printed)
            or direction is None or _on_stated_side(printed, source_ref, direction) is None):
        return None
    chapter_lead = _plain_quotes(_bare_anchor(content[start:end])).split('(', 1)[0]
    if _chapter_marker(chapter_lead) and not any(
            chapter.overlaps(printed) for chapter in named_chapters(chapter_lead, printed)):
        return None
    own = _amud_ref(source_ref.index.title, daf, correction[2], ref_factory)
    if own is None or not target_has_text(own):
        return None
    found = [segment for segment in own.all_segment_refs()
             if opening_commentary_dh(segment.text('he').as_string())[:len(dh)] == dh]
    return found[0] if len(found) == 1 else None


def chapter_ibid_is_proven(rr, ref, content, start, end, ref_factory):
    """Preserve a sole offered amud independently named by its quoted chapter.

    A preceding rejected writer citation supplies no history. Instead require
    an immediately quoted, globally unique chapter and the exact printed amud.
    This does not invent a target or seed legacy resolver/ibid history.
    """
    if (ref_factory is None or not has_raw_part_type(rr, 'IBID')
            or getattr(rr, 'resolution_failed', False) or getattr(rr, 'is_ambiguous', False)
            or _pick_ref(rr) is None or rr.ref.normal() != ref.normal()
            or not _bavli_tractate_itself(ref.index)
            or citation_local_attribution(content, start, end)
            or commentary_qualifier_after(content, end)):
        return False
    printed = untitled_daf_anchor(content[start:end], ref, ref_factory)
    if printed is None or printed.normal() != ref.normal():
        return False
    words = [w.strip('(),;:.[]') for w in _NIQQUD_RE.sub('', _plain_quotes(
        _QUOTE_HTML_TAG_RE.sub(' ', content[:start]))).rstrip(' ([').split()[-12:]]
    for length in range(1, min(8, len(words)) + 1):
        names = chapter_lead_names(' '.join(words[-length:]))
        works = set().union(*(_chapter_alias_works().get(name, set()) for name in names))
        if works != {ref.index.title} or not any(
                whole.overlaps(ref) and names & aliases for whole, aliases in _book_chapters(ref.index.title)):
            continue
        before = words[:-length]
        if before and re.fullmatch(r'ו?[במ]?ש[י]?להי', before[-1]):
            before = before[:-1]
        if before and (_NATIVE_CITATION_VERB_RE.fullmatch(before[-1])
                       or re.fullmatch(r'ו?[דכש]?גריס', before[-1])):
            return True
    return False


def own_commentary_ibid_is_proven(rr, ref, content, start, end, source_ref, antecedent, ref_factory,
                                *, preceding=None, line_index=None):
    """Preserve 'ובמקומה (שם ד״ה X) כתבתיה' as the citing commentary.

    The prior validated base-Gemara target supplies the exact amud. An already
    offered own-work candidate must be its sole matching opening DH there.
    No target is reconstructed, and no self-reference becomes bare Gemara.
    """
    if (source_ref is None or antecedent is None or ref_factory is None
            or not has_raw_part_type(rr, 'IBID') or not has_raw_part_type(rr, 'DH')
            or ref.index.title != source_ref.index.title
            or antecedent.index.title not in (getattr(source_ref.index, 'base_text_titles', None) or ())
            or not _bavli_tractate_itself(antecedent.index)
            or len(ref.sections) < 2 or list(ref.sections) != list(ref.toSections)
            or not antecedent.sections or antecedent.sections[0] != antecedent.toSections[0]
            or ref.sections[0] != antecedent.sections[0]):
        return False
    before = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[:start])).rstrip(' ([').split()
    tail = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[end:])).lstrip(' )]')
    match = re.fullmatch(r'ו?שם\s*\(?\s*ב?ד["\']ה\s+([א-ת\"\' ]+)',
                         _plain_quotes(_bare_anchor(content[start:end])))
    if match is None:
        return False
    old_form = bool(before and before[-1] in ('במקומה', 'ובמקומה')
                    and re.match(r'כתבתיה(?![א-ת])', tail))
    dh_mark = re.search(r'ב?ד["״\'׳]ה', content[start:end])
    ownership_end = start + dh_mark.start() if dh_mark else end
    self_form = citation_local_attribution(content, start, ownership_end) == 'self'
    if (not self_form and preceding is not None and preceding[0] == line_index
            and preceding[1] <= start
            and re.fullmatch(r'[\s)\],.:;]*ו?', content[preceding[1]:start])):
        opening = content.rfind('(', 0, preceding[1])
        if opening >= 0:
            self_form = citation_local_attribution(content, opening, preceding[1]) == 'self'
    if not old_form and not self_form:
        return False
    if old_form and any(_CITED_WRITING_RE.fullmatch(word.strip('(),;:.')) or is_self_writing(word)
           or re.fullmatch(r'ו?(?:עיין|ראה|העתיק|ציטט)', word.strip('(),;:.'))
           for word in clause_before(content, start)):
        return False  # first-person words inside an explicitly attributed quotation are not ours
    dh = hebrew_quote_words(match[1])
    if not 1 <= len(dh) <= 5:
        return False
    amud = ref.sections[0]
    container = ref_factory(f'{source_ref.index.title} {(amud + 1) // 2}{"a" if amud % 2 else "b"}')
    found = [s for s in container.all_segment_refs()
             if opening_commentary_dh(s.text('he').as_string())[:len(dh)] == dh]
    return len(found) == 1 and found[0].normal() == ref.normal()


def own_relative_dh_ref(linker, rr, content, start, end, source_ref, target, direction, ref_factory):
    """A DH outside a relative anchor identifies Tosafot, never bare Gemara.

    Require a candidate in the citing commentary at that exact printed amud,
    no other work in the preceding clause, and one unique matching DH.
    """
    if not any(candidate.index.title == source_ref.index.title for candidate in candidate_refs(rr)):
        return None
    if clause_names_elsewhere(linker, clause_before(content, start), target, target.index.title):
        return None
    tail = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', content[end:])).lstrip(' )]([')
    match = re.match(r'ב?ד["\']ה\s+([א-ת ]+?)\s+(?:וכו[\'"׳״]|וגו[\'"׳״])', tail)
    if match is None:
        return None
    dh = hebrew_quote_words(match[1])
    if not 1 <= len(dh) <= 5:
        return None
    address = source_ref.index.title + target.normal()[len(target.index.title):]
    container = ref_factory(address)
    found = []
    for segment in container.all_segment_refs():
        if opening_commentary_dh(segment.text('he').as_string())[:len(dh)] == dh:
            found.append(segment)
    return (found[0], direction) if len(found) == 1 else None


# --- Named-commentary DH citations and Yam shel Shelomoh addresses (v42 A.6, B.9-B.11, B.20) ---

_DH_COMMENTARY_FAMILIES = ('Rashi', 'Tosafot')
_DH_WRITERS = (r'ו?[שד]?[בכלמ]?ה?(?:תוספות|תוספ?["\'])'
               r'|ו?[שד]?[בכלמ]?(?:רש["\']י|קונטרס|קונט\'|פרש["\']י)')
_DH_TOSAFOT_RE = re.compile(r'ו?[שד]?[בכלמ]?ה?(?:תוספות|תוספ?["\'])')
_DH_RASHI_RE = re.compile(r'ו?[שד]?[בכלמ]?(?:רש["\']י|קונטרס|קונט\'|פרש["\']י)')
# A self-reference to the current discussion may separate the writer from the address:
# "קושית תוס' בשמעתין [חולין ס"ח. ד"ה שליא]".
_DH_GAP_WORDS = frozenset({'בשמעתין', 'בשמעתא', 'בשמעתתא', 'בסוגיין', 'בסוגין', 'בסוגיא',
                           'בסוגייא', 'שם', 'ז"ל'})
# Without a named writer, only a neutral lead may introduce the address. A word that may
# be (part of) another work's name ("בערוך לנר נדה ...") leaves the citation unlinked.
_DH_UNNAMED_LEADS = frozenset({
    'עיין', 'ועיין', "ע'", "עי'", "וע'", "ועי'", "עיי'", "ועיי'", 'ראה', 'וראה', 'עוד', 'ועוד',
    'אמנם', 'ואמנם', 'אבל', 'אולם', 'ואולם', 'והנה', 'וכן', 'גם', 'וגם', 'אך', 'ואך', 'וכמו',
    'כמו', 'כמבואר', 'וכמבואר', 'מבואר', 'ומבואר', 'כדאיתא', 'וכדאיתא', 'איתא', 'ואיתא',
    'כמ"ש', 'וכמ"ש', 'מ"ש', 'ומ"ש', 'יעויין', 'ויעויין', 'ועיי"ש', 'עיי"ש',
    'וכ"כ', 'כ"כ', 'וכ"ה', 'כ"ה', 'ע"ש', 'וע"ש', 'עי"ש', 'ועי"ש', 'ע"ע', 'וע"ע', 'למ"ש', 'ולמ"ש',
    'וכיו"ב', 'כיו"ב', 'רז"ל', 'חז"ל', 'ז"ל',
})
# Sages quoted inside Tosafot ("שיטת ר"ת בתוס'") are not another work.
_DH_TOSAFOT_SAGES = frozenset({'ר"ת', 'ר"י', 'ריב"א', 'ריצב"א', 'ר"ת ז"ל'})
_DH_TERMINATOR_WORDS = frozenset({
    "וכו'", "כו'", "וגו'", 'וכו', 'עי"ש', 'עיי"ש', 'ע"ש', 'ע"כ', 'עכ"ל', 'ושם', 'ועיין', 'עיין',
    "ועי'", 'ע"א', 'ע"ב', 'ד"ה', 'וד"ה', 'בד"ה', 'ובד"ה', 'תוד"ה', 'רד"ה',
})
# Another named writer between the citation and the last Rashi/Tosafot mention.
_DH_OTHER_WRITER_RE = re.compile(
    r'ו?[בדלמשכ]?ה?(?:רשב["\']א|ריטב["\']א|ר["\']ן|רא["\']ש|רמב["\']ם|רמב["\']ן|מהרש["\']א|'
    r'מהרש["\']ל|מהר["\']ם|ראב["\']ד|רי["\']ף|רי["\']ד|ר["\']ח|פנ["\']י|ש["\']ך|ט["\']ז|מג["\']א|'
    r'ב["\']י|ב["\']ח|פמ["\']ג|רע["\']א|צל["\']ח|מאירי|נמוקי|ערוך|מהרי["\']ט|ריב["\']ש|'
    r'רשב["\']ם|רבינו|רבנו|הגאון|חידושי|חידושיו|חי\'|ספר|שו["\']ת|תשובת|תשו\'|שיטה|שטמ["\']ק|'
    r'ישנים|יש["\']ש|ים|פני|קרן|חכמת)')


def _visible_with_offsets(content):
    """Tag-free text with normalized quote marks, and each visible char's raw offset."""
    chars, offsets, at = [], [], 0
    for tag in _QUOTE_HTML_TAG_RE.finditer(content):
        chars.append(content[at:tag.start()])
        offsets.extend(range(at, tag.start()))
        at = tag.end()
    chars.append(content[at:])
    offsets.extend(range(at, len(content)))
    offsets.append(len(content))
    return ''.join(chars).replace('״', '"').replace('׳', "'"), offsets


def _visible_at(offsets, raw):
    return bisect.bisect_left(offsets, raw)


def _dh_family(word):
    word = word.strip('(),;:.[]')
    if _DH_TOSAFOT_RE.fullmatch(word):
        return 'Tosafot'
    if _DH_RASHI_RE.fullmatch(word):
        return 'Rashi'
    return None


def _dh_tractate_aliases():
    """{printed alias: Bavli tractate} for aliases naming exactly one tractate."""
    books = _bavli_chapter_books()
    key = tuple((title, tuple(aliases)) for title, aliases, _ in books)
    return _dh_tractate_alias_table(key)


@functools.lru_cache(maxsize=4)
def _dh_tractate_alias_table(key):
    owners = collections.defaultdict(set)
    for title, aliases in key:
        for alias in aliases:
            alias = _plain_quotes(_NIQQUD_RE.sub('', alias))
            if len(re.sub(r'[^א-ת]', '', alias)) >= 2:
                owners[alias].add(title)
    table = {alias: next(iter(titles)) for alias, titles in owners.items() if len(titles) == 1}
    names = '|'.join(re.escape(a) for a in sorted(table, key=len, reverse=True))
    return table, names


_DH_NUM = r'[א-ת]{1,2}"[א-ת]|[א-ת]{1,3}\'?'


@functools.lru_cache(maxsize=4)
def _dh_address_re(names):
    return re.compile(
        rf'(?P<tr>ו?[בדלמ]?(?:מסכת\s+|מס\'\s*)?(?P<alias>{names}))(?![א-ת"\'])'
        rf'\s*[\[(]?\s*(?:דף\s+)?(?P<daf>{_DH_NUM})(?![א-ת"])'
        r'(?:\s*(?P<mark>[.:])|\s*,?\s*ע"(?P<amud>[אב])|\s*,\s*(?P<comma>[אב])\'?(?![א-ת])'
        r'|\s+(?P<bare>[אב])\'?(?![א-ת"]))?'
        r'\s*[\])]?\s*,?\s*[\[(]?\s*'
        rf'(?:(?P<w2>{_DH_WRITERS})\s+)?'
        r'(?P<dhmark>ו?ב?(?:תו?|ר)?ד"ה)\s+')


def _canonical_number(token):
    letters = re.sub(r'[^א-ת]', '', token)
    return _numeral(letters) if letters and _is_canonical_numeral(letters) else None


def _dh_tokens(text, limit=24):
    """Opening words of a commentary segment, keeping abbreviation marks."""
    import html
    plain = _NIQQUD_RE.sub('', _plain_quotes(html.unescape(_QUOTE_HTML_TAG_RE.sub(' ', text))))
    tokens = []
    for raw in plain.split():
        token = re.sub(r'[^א-ת"\']', '', raw).lstrip('"\'')
        if re.search(r'[א-ת]', token):
            tokens.append(token)
            if limit is not None and len(tokens) >= limit:
                break
    return tokens


def _dh_letters(token):
    return re.sub(r'[^א-ת]', '', token)


def _dh_prefix_length(cited, words):
    """How many cited DH words open ``words``: exact, abbreviation or acronym aware.

    An acronym ("ואבע"א") matches consecutive words whose prefixes spell it
    ("ואי בעית אימא"); a geresh abbreviation ("ר'") is a prefix of one word.
    """
    best = 0

    def acronym_ends(letters, at, used):
        if not letters:
            if used >= 2:
                yield at
            return
        if at >= len(words):
            return
        word = _dh_letters(words[at])
        for size in range(1, min(len(letters), len(word)) + 1):
            if word[:size] == letters[:size]:
                yield from acronym_ends(letters[size:], at + 1, used + 1)

    def walk(ci, wi):
        nonlocal best
        best = max(best, ci)
        if ci == len(cited) or wi >= len(words):
            return
        token, word = cited[ci], words[wi]
        letters, other = _dh_letters(token), _dh_letters(word)
        if not letters:
            return
        if letters == other:
            walk(ci + 1, wi + 1)
            return
        if token.endswith("'") and other.startswith(letters):
            walk(ci + 1, wi + 1)
        if word.endswith("'") and letters.startswith(other) and other:
            walk(ci + 1, wi + 1)
        if '"' in token.strip('"'):
            for after in set(acronym_ends(letters, wi, 0)):
                walk(ci + 1, after)

    walk(0, 0)
    return best


_DH_WORD_RE = re.compile(r'\s*([^\s\])(.:;,?!\-–—]+)')


def _dh_cited_words(text, at):
    """(words, [(start, end)], closed) of a printed DH starting at ``at``.

    ``closed`` means a closing bracket or an explicit continuation word ("וכו'",
    "עי"ש", another ד"ה) ends the DH: all its words are then the heading.
    Sentence punctuation or the line's end may also follow prose after it.
    """
    words, spans = [], []
    pos = at
    while len(words) < 8:
        match = _DH_WORD_RE.match(text, pos)
        if match is None:
            rest = text[pos:].lstrip()
            return words, spans, bool(rest) and rest[0] in '])'
        token = match[1]
        if token in _DH_TERMINATOR_WORDS or token.strip('"\'') in _DH_TERMINATOR_WORDS:
            return words, spans, True
        if not re.search(r'[א-ת]', token):
            return words, spans, False
        words.append(token)
        spans.append((match.start(1), match.end(1)))
        pos = match.end()
    return words, spans, False


def _dh_segment_matches(title, daf, sides, cited, closed, ref_factory):
    """(unique matching segment or None, best matched length, any first-word match).

    A closed DH must match in full. Otherwise a full unique match wins; failing
    that, the first word must open exactly one segment, since a later printed
    word may be prose and cannot choose between segments.
    """
    scored = []
    for side in sides:
        container = _amud_ref(title, daf, side, ref_factory)
        if container is None:
            continue
        try:
            if container.index.title != title or not target_has_text(container):
                continue
            segments = container.all_segment_refs()
        except Exception as error:
            if not any(cls.__name__ == 'InputError' for cls in type(error).__mro__):
                raise
            continue
        for segment in segments:
            length = _dh_prefix_length(cited, _dh_tokens(segment.text('he').as_string()))
            if length:
                scored.append((length, segment))
    if not scored:
        return None, 0, False
    best = max(length for length, _ in scored)
    full = [segment for length, segment in scored if length == len(cited)]
    if len(full) == 1:
        return full[0], best, True
    if closed or full or len(scored) != 1 or len(_dh_letters(cited[0])) < 2:
        return None, best, True
    return scored[0][1], best, True


# "עמש"כ בס"ד בחולין ... בתד"ה X": the author's own gloss on that Tosafot, not Tosafot.
_DH_SELF_RE = re.compile(r'ו?(?:ע|כ|וכ)?מש["\']כ|ו?ב?ס["\']ד|ו?בעזה["\']י')


def _dh_name_acronym(word):
    """An acronym that is no numeral, discourse abbreviation or neutral lead: a writer's name."""
    letters = re.sub(r'[^א-ת]', '', word)
    return bool(re.search(r'[א-ת]"[א-ת]', word) and letters
                and not _is_canonical_numeral(letters) and not _is_canonical_numeral(letters[1:])
                and word not in _RELATIVE_DISCOURSE_ABBREVIATIONS and word not in _DH_UNNAMED_LEADS
                and word not in _DH_GAP_WORDS and word.lstrip('ו') not in _DH_TOSAFOT_SAGES
                and _dh_family(word) is None)


def _dh_prefix_owner(text):
    """The writer governing an address, from the clause words before it.

    ('named', family) when Rashi/Tosafot directly precede it (self-references
    such as "בשמעתין" aside); ('blocked', None) when another writer or the
    author's own writing does; ('unnamed', family or None) after a neutral lead,
    with the clause's last Rashi/Tosafot mention; None after any other word.
    """
    text = re.sub(r'\([^()]*\)|\[[^\[\]]*\]', ' ', text).rstrip(' [(')
    words = []  # nearest first, back to the clause's start
    for token in reversed(text.split()):
        word = token.strip('(),;:[]')
        if token[-1] in '.:;?!' and not (len(word.rstrip('.')) <= 4 and _canonical_number(word.rstrip('.'))):
            break
        words.append(word.rstrip('.'))
    at = 0
    while at < len(words) and words[at] in _DH_GAP_WORDS:
        at += 1
    if any(_DH_SELF_RE.fullmatch(word) or is_self_writing(word) for word in words[at:at + 3]):
        return 'blocked', None
    if at < len(words):
        family = _dh_family(words[at])
        if family is not None:
            # "מהרש"א בתוס' ..." is that writer's remark inside Tosafot.
            if (words[at].startswith('ב') and at + 1 < len(words)
                    and (_DH_OTHER_WRITER_RE.fullmatch(words[at + 1]) or _dh_name_acronym(words[at + 1]))):
                return 'blocked', None
            return 'named', family
        if _DH_OTHER_WRITER_RE.fullmatch(words[at]) or _dh_name_acronym(words[at]):
            return 'blocked', None
        if words[at] not in _DH_UNNAMED_LEADS:
            return None
    for word in words[at:]:
        family = _dh_family(word)
        if family is not None:
            return 'unnamed', family
        if is_self_writing(word) or _DH_SELF_RE.fullmatch(word) or _DH_OTHER_WRITER_RE.fullmatch(word):
            return 'blocked', None
    return 'unnamed', None


def commentary_dh_citation(content, start, end, ref_factory):
    """(Ref, start, end, own writer+DH part start or None) of a failed "<writer> <tractate> <daf> ד"ה <words>".

    The writer is Rashi or Tosafot: printed in the DH mark (תוד"ה / רד"ה), next to
    it, or governing the address directly (only self-references such as
    "בשמעתין" between). The cited DH must open exactly one segment of that
    commentary on the printed daf (both amudim when none is printed); acronyms
    and abbreviations match word prefixes. Without any named writer, link only
    when exactly one of Rashi/Tosafot has such a unique segment, the other none,
    and the clause names no other writer (a Rashi/Tosafot mention earlier in it
    must agree). Never a guess: every other case stays unlinked.
    """
    if ref_factory is None or ('ד"ה' not in content and 'ד״ה' not in content):
        return None
    text, offsets = _visible_with_offsets(content)
    vs, ve = _visible_at(offsets, start), _visible_at(offsets, end)
    table, names = _dh_tractate_aliases()
    if not names:
        return None
    pattern = _dh_address_re(names)
    match = None
    for pos in range(vs, min(ve, len(text))):
        if pos and re.match(r'[א-ת"\']', text[pos - 1]):
            continue
        match = pattern.match(text, pos)
        if match is not None:
            break
    if match is None:
        return None
    tractate = table[match['alias']]
    daf = _canonical_number(match['daf'])
    if daf is None or daf < 2:
        return None
    side = ({'.': 'א', ':': 'ב'}.get(match['mark'] or '')
            or match['amud'] or match['comma'] or match['bare'])
    sides = (side,) if side else ('א', 'ב')
    cited, spans, closed = _dh_cited_words(text, match.end())
    if not cited:
        return None
    explicit = set()
    mark = match['dhmark'].lstrip('ו').lstrip('ב')
    if mark.startswith('ת'):
        explicit.add('Tosafot')
    elif mark.startswith('ר'):
        explicit.add('Rashi')
    if match['w2']:
        explicit.add(_dh_family(match['w2']))
    owner = _dh_prefix_owner(text[:match.start()])
    if owner is not None and owner[0] == 'blocked':
        return None  # another writer's (or the author's own) remark on that heading
    if owner is not None and owner[0] == 'named':
        explicit.add(owner[1])
    if len(explicit) > 1:
        return None
    if explicit:
        families = tuple(explicit)
    elif owner is None:
        return None
    else:
        families = _DH_COMMENTARY_FAMILIES
    found = {}
    for family in families:
        found[family] = _dh_segment_matches(f'{family} on {tractate}', daf, sides,
                                            cited, closed, ref_factory)
    if explicit:
        segment, best, _ = found[families[0]]
    else:
        hits = [family for family in families if found[family][2]]
        if len(hits) != 1 or found[hits[0]][0] is None:
            return None
        if owner[1] is not None and owner[1] != hits[0]:
            return None  # the clause's writer has no such DH there
        # A heading quotes the Gemara by design ("שליא בבית" on Niddah 18a:7 "שליא
        # דתנן שליא בבית"); ד"ה never designates the Gemara text itself.
        segment, best, _ = found[hits[0]]
    if segment is None or not target_has_text(segment):
        return None
    used = _dh_prefix_length(cited, _dh_tokens(segment.text('he').as_string()))
    # The anchor is this citation only: from its writer (or tractate) to its DH
    # words, even when the model's span also held a neighbouring citation.
    lead = re.search(rf'(?<![א-ת"\'])(?:{_DH_WRITERS})(?:\s+(?:{"|".join(map(re.escape, _DH_GAP_WORDS))}))*'
                     r'\s*[\[(]?\s*$', text[vs:match.start()])
    first = vs + lead.start() if lead else match.start()
    # Its own "<writer> ד"ה" / "תוד"ה" part, when the writer is printed there.
    tail = (offsets[match.start('w2')] if match['w2'] else offsets[match.start('dhmark')]
            if mark.startswith(('ת', 'ר')) else None)
    return segment, max(start, offsets[first]), offsets[spans[used - 1][1] - 1] + 1, tail


# --- Rashi/Tosafot at a relative daf of the source's own tractate (Otzaria/otzaria#7643) ---

# "תוס' לקמן עב: (ד"ה באומר מותר)", "רש"י לעיל (דף ג:) ד"ה X", "התוס' לעיל דצ"ו ע"ב בד"ה X".
# The writer must directly govern the relative word: "תוס' רי"ד לקמן" is another work.
_WRITER_RELATIVE_RE = re.compile(
    rf'(?P<writer>{_DH_WRITERS})(?![א-ת"\'])\s+(?:ז"ל\s+)?(?P<rel>ו?ד?(?:לקמן|לעיל|להלן))\s+'
    r'(?:[\[(]\s*)?(?:דף\s+)?(?P<daf>[א-ת]{1,2}"[א-ת]|[א-ת]{1,3}\'?)(?![א-ת"\'])'
    r'(?:\s*(?P<mark>[.:])|\s*,?\s*ע"(?P<amud>[אב])(?![א-ת"\']))')
# "(ד"ה X)", "תוד"ה X", "בד"ה X", and the end of a heading: "סוד"ה X", "(סוף ד"ה X)".
_WRITER_RELATIVE_DH_RE = re.compile(
    r'\s*[)\]]?\s*,?\s*[\[(]?\s*(?:ב?(?:סוף|ריש)\s+)?(?P<dhmark>ו?ב?(?:סו?|תו?|ר)?ד"ה)\s+')
# A gloss on the commentary, or the author's own remark on it, is not the commentary.
_WRITER_RELATIVE_GLOSS_RE = re.compile(
    r'ו?[בלמ]?(?:הגהות|הגהת|הגה"ה|גליון|גליוני|גליונות|ביאור|באור|דברינו|דברי"נו)'
    r'|ו?ב?ס"ד|ו?בעזה"י|ו?בעזהי"ת')
# "עמש"כ בתוס'" may be the author's own note on Tosafot; "כמש"כ התוס'" names Tosafot's words.
_WRITER_RELATIVE_SELF_LEAD_RE = re.compile(r'ו?(?:ע|ע\'\s*)?מ(?:ש"כ|"ש)|ו?עמש"כ|ו?עמ"ש')
# Predicate abbreviations that may precede a named writer; any other acronym may be
# another writer whose remark "in Tosafot" is cited ("מהרש"א בתוס'").
_WRITER_RELATIVE_PREDICATES = frozenset({
    'כמש"כ', 'וכמש"כ', 'מש"כ', 'ומש"כ', 'כמ"ש', 'וכמ"ש', 'מ"ש', 'ומ"ש', 'עפמש"כ', 'ועפמש"כ',
    'לפמש"כ', 'ולפמש"כ', 'לפמ"ש', 'ולפמ"ש', 'עפמ"ש', 'ועפמ"ש', 'עפ"מ', 'ועפ"מ', 'כ"מ', 'וכ"מ',
    'כ"כ', 'וכ"כ', 'כ"ה', 'וכ"ה', 'ע"ע', 'וע"ע', 'עי"ש', 'ע"ש', 'כדמוכח', 'מ"מ', 'ומ"מ', 'א"כ',
    'וא"כ', 'ע"פ', 'ועי"ש', 'וע"ש', 'כנ"ל', 'הנ"ל', 'עיי"ש', 'ועיי"ש', 'וכו\'', 'כו\'',
})
# A work, rather than a writer, governing the clause: its pages are not this tractate's.
_WRITER_RELATIVE_WORK_RE = re.compile(
    r'ו?[בדלמש]?(?:ספר|ספרו|חידושי|חידושיו|חי\'|שו"ת|תשובת|תשובות|תשו\'|ת\'|ירושלמי|תוספתא|ספרא|ספרי|מכילתא|מדרש)')
# An open quotation of another author: his "לקמן" counts his own pages.
_QUOTATION_OPEN_RE = re.compile(r'(?<![א-ת"\'])(?:וז"ל|וזה\s+לשונו|וזלה"ק|וזל"ה)(?![א-ת"\'])')
# A bare ע"כ is usually "על כרחך"; it closes a quotation only before punctuation.
_QUOTATION_CLOSE_RE = re.compile(
    r'(?<![א-ת"\'])(?:עכ"ל|עכ"ד|עכל"ה|עכלה"ק|עד\s+כאן\s+לשונו|ע"כ(?=\s*[.:;)\]]))(?![א-ת"\'])')


def _dh_words_in(cited, tokens):
    """Whether the cited heading's words occur consecutively anywhere in ``tokens``."""
    return any(_dh_prefix_length(cited, tokens[at:at + 4 * len(cited) + 8]) == len(cited)
               for at in range(len(tokens)))


_COMMENTARY_OPENINGS = {}


def _commentary_openings(title, ref_factory):
    """Opening words of every segment of a whole commentary, cached per title."""
    if title not in _COMMENTARY_OPENINGS:
        openings = []

        def walk(node):
            if isinstance(node, str):
                tokens = _dh_tokens(node)
                if tokens:
                    openings.append(tokens)
            elif isinstance(node, (list, tuple)):
                for child in node:
                    walk(child)
        try:
            walk(ref_factory(title).text('he').text)
        except Exception as error:
            if not any(cls.__name__ == 'InputError' for cls in type(error).__mro__):
                raise
        if len(_COMMENTARY_OPENINGS) >= 64:
            _COMMENTARY_OPENINGS.pop(next(iter(_COMMENTARY_OPENINGS)))
        _COMMENTARY_OPENINGS[title] = openings
    return _COMMENTARY_OPENINGS[title]


def _writer_relative_owner_is_clear(prefix, writer, tractate):
    """Whether the words before "<writer> לקמן/לעיל" leave the writer and tractate as printed.

    Only the citation's own list item counts (back to the last punctuation mark or
    dash): a completed earlier citation, of any tractate, does not govern it.
    """
    words = [word.strip('(),;:.[]') for word in prefix.split()]
    words = [word for word in words if word]
    cut = max(prefix.rfind(mark) for mark in '.:;()[],-–—')
    item = [word.strip('(),;:.[]"\'') for word in prefix[cut + 1:].split()]
    item = [word for word in item if word]
    # The author's own note on the commentary, or a gloss on it, is not the commentary.
    if (words[-1:] in (['על'], ['ועל']) or any(
            _WRITER_RELATIVE_GLOSS_RE.fullmatch(word) or (
                is_self_writing(word) and not re.fullmatch(r'ו?כד?(?:פי["\']|כתבינן)', word))
            for word in item[-4:])):
        return False
    located = writer.lstrip('ו')[:1] in ('ב', 'ל', 'מ')
    if words and located and _WRITER_RELATIVE_SELF_LEAD_RE.fullmatch(words[-1]):
        return False  # "עמש"כ בתוס'": possibly the author's own note there
    if words and not writer.startswith('ו') and words[-1] not in _WRITER_RELATIVE_PREDICATES and (
            _DH_OTHER_WRITER_RE.fullmatch(words[-1]) or located and _dh_name_acronym(words[-1])):
        return False  # "מהרש"א בתוס'": another writer's remark on the commentary
    # An open quotation of another author: his "לקמן" counts his own pages.
    opened = list(_QUOTATION_OPEN_RE.finditer(prefix))
    if opened and not _QUOTATION_CLOSE_RE.search(prefix, opened[-1].end()):
        return False
    table, _names = _dh_tractate_aliases()
    for i, word in enumerate(item):
        if _WRITER_RELATIVE_WORK_RE.fullmatch(word):
            return False
        for size in (2, 1):
            phrase = ' '.join(item[i:i + size])
            bare = re.sub(r'^ו?[בדלמש]?(?:מסכת\s+|מס\'\s*)?', '', phrase)
            for alias in {phrase, bare, phrase[1:], phrase[2:]}:
                owner = table.get(alias)
                if owner is not None and owner != tractate:
                    return False  # another tractate's "לקמן"
    return True


def relative_commentary_citation(rr, content, start, end, position, ref_factory):
    """(Ref, start, end, direction) of a failed "<Rashi/Tosafot> לקמן/לעיל <daf><amud> [ד"ה X]".

    ``position`` is the line's own Bavli place: its Sefaria context in a commentary on
    a tractate, or its daf heading in a non-Sefaria "X על <tractate>" (talmud_positions).
    The relative word then counts that tractate's dapim, so the citation is the named
    commentary on that tractate at the printed amud, on the stated side of the line.
    The amud must exist with text; a printed DH narrows it only to the one segment it
    opens (commentary_dh_citation's matcher); otherwise the amud itself is the
    target, unless that heading opens a segment only on an adjacent amud, or its
    words are absent from the amud yet open a segment elsewhere in the commentary. Another named work in the clause, a gloss or self-reference on the
    commentary, an open quotation of another author, or any doubt leaves it unlinked.
    """
    if (ref_factory is None or position is None or not getattr(rr, 'resolution_failed', False)
            or getattr(rr, 'text_rebuilt', False) or getattr(rr, 'is_ambiguous', False)
            or not _is_talmud_source(position, ref_factory)):
        return None
    parts = list(getattr(rr.raw_entity, 'raw_ref_parts', ()) or ())
    kinds = [getattr(getattr(part, 'type', None), 'name', None) for part in parts]
    # The model may tag a d-prefixed daf ("ד"י ע"א") as DH; the text is parsed below.
    if (not set(kinds) <= {'NAMED', 'RELATIVE', 'NUMBERED', 'DH'} or kinds.count('NAMED') != 1
            or 'RELATIVE' not in kinds or not {'NUMBERED', 'DH'} & set(kinds)):
        return None
    named = _plain_quotes(getattr(parts[kinds.index('NAMED')], 'text', '') or '').strip(' ([')
    if _dh_family(named) is None:
        return None  # the only named part must be the writer, never a tractate or work
    tractates = _own_tractates(position, ref_factory)
    if len(tractates) != 1:
        return None
    tractate = tractates[0]
    text, offsets = _visible_with_offsets(content)
    vs, ve = _visible_at(offsets, start), _visible_at(offsets, end)
    lead = re.compile(r'[^א-ת]*').match(text, vs).end()
    if lead >= ve or (lead and re.match(r'[א-ת"\']', text[lead - 1])):
        return None
    match = _WRITER_RELATIVE_RE.match(text, lead)
    if match is None or match.start('daf') >= ve:
        return None
    family = _dh_family(match['writer'])
    if family is None or match['daf'] in ('ע"א', 'ע"ב', 'ד"ה'):
        return None  # "לקמן ע"ב." may close a sentence after the other amud
    letters = re.sub(r'[^א-ת]', '', match['daf'])
    daf = _canonical_number(letters)
    if daf is None and len(letters) > 1 and letters[0] == 'ד':
        daf = _canonical_number(letters[1:])  # "דצ"ו ע"ב" is דף צ"ו
    if daf is None or daf < 2:
        return None
    side = _PUNCT_SIDE.get(match['mark'] or '') or match['amud']
    direction = _relative_side(match['rel'])
    prefix = text[:match.start()]
    if not _writer_relative_owner_is_clear(prefix, match['writer'], tractate):
        return None
    base = _on_stated_side(_amud_ref(tractate, daf, side, ref_factory), position, direction)
    if base is None:
        return None
    title = f'{family} on {tractate}'
    amud = _amud_ref(title, daf, side, ref_factory)
    if (amud is None or amud.index.title != title
            or _commented_tractates(amud, ref_factory) != [tractate] or not target_has_text(amud)):
        return None
    target, close = amud, match.end()
    dh = _WRITER_RELATIVE_DH_RE.match(text, match.end())
    if dh is not None:
        mark = dh['dhmark'].lstrip('ו').lstrip('ב')
        if (mark.startswith('ת') and family != 'Tosafot') or (mark.startswith('ר') and family != 'Rashi'):
            return None
        cited, spans, closed = _dh_cited_words(text, dh.end())
        if cited:
            segment, _best, opens = _dh_segment_matches(title, daf, (side,), cited, closed, ref_factory)
            if not opens:
                # A heading found only on an adjacent amud contradicts the printed one
                # (or Sefaria pages it elsewhere): neither amud is proved.
                at = 2 * daf - (side == 'א')
                for near in (at - 1, at + 1):
                    if _dh_segment_matches(title, (near + 1) // 2, ('א' if near % 2 else 'ב',),
                                           cited, closed, ref_factory)[0] is not None:
                        return None
                # Words absent from the printed amud that open a heading elsewhere in
                # the commentary: a misprinted daf ("פ'." for "ס'."), not a lost heading.
                if (not _dh_words_in(cited, _dh_tokens(amud.text('he').as_string(), limit=None))
                        and any(_dh_prefix_length(cited, opening) == len(cited)
                                for opening in _commentary_openings(title, ref_factory))):
                    return None
            # Otherwise the printed amud stands: Sefaria's text may lack that
            # heading (Tosafot on Shabbat 72b:1:2 is empty), and no segment is guessed.
            if segment is not None and target_has_text(segment):
                used = _dh_prefix_length(cited, _dh_tokens(segment.text('he').as_string()))
                target, close = segment, spans[used - 1][1]
    return target, offsets[match.start()], offsets[close - 1] + 1, direction


_YSS_WRITER_RE = re.compile(r'(?<![א-ת"\'])ו?[הבדכלמש]{0,3}(?:יש"ש|ים של שלמה)(?:\s+ז"ל)?\s*$')


@functools.lru_cache(maxsize=4)
def _yss_address_re(names):
    return re.compile(
        rf'ו?[בדל]?(?:מסכת\s+|מס\'\s*)?(?P<alias>{names})(?![א-ת"\'])\s*,?\s*'
        rf'(?:פרק\s+(?P<p1>{_DH_NUM})|פ"(?P<p2>[א-ת])|פ\'\s*(?P<p3>{_DH_NUM})|(?P<p4>{_DH_NUM}))(?![א-ת"])'
        rf'\s*,?\s*(?:סימן\s+|סי\'\s*)?(?P<siman>{_DH_NUM})(?![א-ת"\'])')


def yam_shel_shelomoh_ref(content, start, end, ref_factory):
    """(Ref, start, end) of 'יש"ש [<tractate> <perek> <siman>]' as Yam shel Shelomoh.

    The writer must directly precede the address (HTML, an opening bracket and
    'ז"ל' aside). The perek:siman must exist with text in Sefaria's "Yam shel
    Shelomoh on <tractate>". When it does not (no such work in Sefaria, e.g. on
    Bava Kamma, or no such siman) return False: the address is still Yam shel
    Shelomoh's, so nothing may be linked for it (never the Mishnah or Gemara).
    """
    if ref_factory is None or not re.search(r'יש["״]ש|ים של שלמה', content):
        return None
    text, offsets = _visible_with_offsets(content)
    vs, ve = _visible_at(offsets, start), _visible_at(offsets, end)
    table, names = _dh_tractate_aliases()
    if not names:
        return None
    pattern = _yss_address_re(names)
    for pos in range(vs, min(ve, len(text))):
        if pos and re.match(r'[א-ת"\']', text[pos - 1]):
            continue
        match = pattern.match(text, pos)
        if match is None:
            continue
        if not _YSS_WRITER_RE.search(text[:pos].rstrip(' [(')):
            return None
        perek_token = match['p1'] or match['p2'] or match['p3'] or match['p4']
        perek = 1 if perek_token == 'ק' else _canonical_number(perek_token)
        siman = _canonical_number(match['siman'])
        if not perek or not siman:
            return None  # words, not a perek/siman address ("יבמות ריש פרק", "ביצה ל"ו והא")
        title = f'Yam shel Shelomoh on {table[match["alias"]]}'
        try:
            candidate = ref_factory(f'{title} {perek}:{siman}')
        except Exception as error:
            if isinstance(error, (ValueError, IndexError)) or any(
                    cls.__name__ == 'InputError' for cls in type(error).__mro__):
                return False
            raise
        if (candidate.index.title != title or list(candidate.sections) != [perek, siman]
                or not target_has_text(candidate)):
            return False
        return candidate, start, max(end, offsets[match.end() - 1] + 1)
    return None


def clause_names_elsewhere(linker, words: list[str], target, tractate: str, *, allow_discourse=False,
                          extra_discourse=frozenset()) -> bool:
    """Whether these words, ending just before target's address, may place it elsewhere.

    They do when they name another tractate, or a chapter that does not contain target:
    a chapter phrase ("בפ' הוציאו לו את הכף") must open with the name of one of the
    tractate's own chapters that contains it, and a chapter's bare name counts only right
    before the address, since many are also a sage's name ("ר' ישמעאל").
    """
    from sefaria.model.linker.ref_part import LEAF_TRIE_ENTRY

    trie = linker._ref_resolver.get_ref_part_title_trie()
    if len(words) > 64:
        return True  # do not silently forget a work named earlier in a long clause
    own = {tractate, f"Mishnah {tractate}"}
    words = [_NIQQUD_RE.sub("", word) for word in words]
    if any(is_self_writing(word) for word in words):
        return True  # an author's self-reference is not the underlying Gemara
    # A prefixed third-person predicate can describe a sage's Gemara argument
    # ('והוא לטעמיה אזיל דפירש לעיל'). Do not turn it alone into a writer
    # attribution. First-person forms above and named writers below still veto.
    if any(re.match(r"ו?[במ]?(?:פירש|פירשו|פירוש|כתב|כתבו|חידושי|ספר)(?![א-ת])", word)
           for word in words):
        return True
    for i, word in enumerate(words):
        if _CHAPTER_LEAD_RE.match(word) and not any(
                chapter.overlaps(target)
                for j in range(i + 1, len(words) + 1)
                for chapter in named_chapters(" ".join(words[i:j]), target)):
            return True
        for n in (1, 2, 3):
            if i + n > len(words):
                break
            titles, _ = trie.get_continuations(" ".join(words[i:i + n]), allow_partial=False)
            if titles is None:
                if n == 1 and re.search(r"[א-ת][\"'][א-ת]", word):
                    letters = re.sub(r"[^א-ת]", "", word)
                    if not _is_canonical_numeral(letters):
                        variants = {word[j:] for j in range(3)
                                    if j == 0 or re.fullmatch(r'[ובכלמדשה]{1,2}', word[:j])}
                        governed = i > 0 and re.fullmatch(
                            r'ו?(?:עיין|ראה|כתב|פירש|ספר|הרב|הגאון|רבנו|רבינו)', words[i - 1])
                        if not (allow_discourse and not governed
                                and variants & (_RELATIVE_DISCOURSE_ABBREVIATIONS | extra_discourse)):
                            return True
                continue
            if LEAF_TRIE_ENTRY not in titles:
                if n == 1 and not re.fullmatch(
                        r"ו?[במ]?(?:גמרא|גמ['\"]?|מתני['\"]?|מתניתין|פירקין|פרקין)", word):
                    return True  # e.g. רש"י: an unfinished commentary title
                continue
            for node in titles[LEAF_TRIE_ENTRY]:
                try:
                    named = node.ref()
                except Exception:
                    continue
                if getattr(named.index, "dependence", None) or getattr(named.index, "base_text_titles", None):
                    return True
                if _top_category(named.index) not in ("Talmud", "Mishnah", "Tosefta"):
                    continue
                if not named.sections:
                    if named.index.title not in own:
                        return True
                elif i + n == len(words) and not (
                        named.index.title == tractate and named.overlaps(target)):
                    return True
    return False


_IBID_VERSE_RE = re.compile(
    rf"(?P<ibids>שם\s+(?:שם\s+)?)(?P<verse_label>פסוק\s+)?(?P<first>{_UNTITLED_DAF})"
    rf"(?:\s+(?P<second>{_UNTITLED_DAF}))?")


def quoted_biblical_ibid_ref(linker, rr, content, start, end, ref_factory):
    """Identify a fully addressed biblical quote without inheriting lost history.

    A four-word phrase must occur exactly once in the entire Tanakh, in the
    printed verse. Two printed numbers supply both chapter and verse. With just
    a verse number, the resolver must independently offer that exact address;
    no chapter is invented. Different adjoining quotations, short quotations,
    commentary candidates, ranges and contradictory numbers all fail closed.
    This evidence does not revive or modify Sefaria's ibid history.
    """
    if ref_factory is None or not has_raw_part_type(rr, "IBID"):
        return None
    anchor = _NIQQUD_RE.sub("", _plain_quotes(_bare_anchor(content[start:end])))
    match = _IBID_VERSE_RE.fullmatch(anchor)
    if match is None or (match['verse_label'] and match['second']):
        return None
    tokens = [re.sub(r"[^א-ת]", "", match[n]) for n in ("first", "second") if match[n]]
    if (not all(_is_canonical_numeral(t) for t in tokens)
            or (match["ibids"].split().count("שם") == 2 and len(tokens) != 1)):
        return None
    numbers = [_numeral(t) for t in tokens]
    refs = [] if getattr(rr, "resolution_failed", False) else candidate_refs(rr)
    if any(_top_category(r.index) != "Tanakh" or getattr(r.index, "dependence", None)
           for r in refs):
        return None
    if len(numbers) == 1 and not refs:
        return None  # the omitted chapter cannot be inferred from the words alone
    windows = adjoining_quote_words(content, start, end)
    quotes = {" " + " ".join(words[i:i + 4]) + " "
              for words in windows for i in range(len(words) - 3)}
    if not quotes:
        return None
    distinctive = {}
    for quote in quotes:
        found = _tanakh_quote_occurrences(quote)
        if len(found) == 1:
            distinctive.setdefault(found[0], set()).add(quote)
    if len(distinctive) != 1:
        return None
    title, phrases = next(iter(distinctive.items()))
    if len(numbers) == 2:
        try:
            refs = [ref_factory(f"{title} {numbers[0]}:{numbers[1]}")]
        except Exception:
            return None
    found = {}
    for ref in refs:
        if (ref.index.title != title or len(ref.sections) != 2
                or list(ref.sections) != list(ref.toSections)
                or list(ref.sections[-len(numbers):]) != numbers):
            continue
        words = unquoted_clause_words(clause_before(content, start), phrases)
        if clause_names_elsewhere(linker, words, ref, title):
            continue
        verse = " " + " ".join(_hebrew_ref_words(ref.normal())) + " "
        if any(phrase in verse for phrase in phrases):
            found[ref.normal()] = ref
    return next(iter(found.values())) if len(found) == 1 else None


def resolved_biblical_ibid_is_supported(rr, ref, content, start, end):
    """Validate an existing, unambiguous Bible verse; never choose a new target.

    Sefaria legitimately returns to an earlier biblical book after quoting
    another work. Do not discard its sole successful candidate solely because
    that book differs from the immediately preceding citation. Require the exact
    printed address and two distinct adjoining words in the verse, in order.
    Short/imprecise quotations can support this existing address; recovering a
    failed or ambiguous address still requires the stronger global-quote proof.
    """
    if (not has_raw_part_type(rr, 'IBID') or has_raw_part_type(rr, 'NAMED')
            or getattr(rr, 'resolution_failed', False) or getattr(rr, 'is_ambiguous', False)
            or getattr(rr, 'text_rebuilt', False) or _top_category(ref.index) != 'Tanakh'
            or getattr(ref.index, 'dependence', None) or len(ref.sections) != 2
            or list(ref.sections) != list(ref.toSections)):
        return False
    refs = candidate_refs(rr)
    if len(refs) != 1 or refs[0].normal() != ref.normal():
        return False
    anchor = _NIQQUD_RE.sub('', _plain_quotes(_bare_anchor(content[start:end])))
    match = _IBID_VERSE_RE.fullmatch(anchor)
    if match is None or (match['verse_label'] and match['second']):
        return False
    tokens = [re.sub(r'[^א-ת]', '', match[n]) for n in ('first', 'second') if match[n]]
    if (len(match['ibids'].split()) == 2 and len(tokens) != 1
            or not all(_is_canonical_numeral(token) for token in tokens)
            or list(ref.sections[-len(tokens):]) != [_numeral(token) for token in tokens]):
        return False
    words = clause_before(content, start)
    for word in words:
        word = _plain_quotes(word).strip('(),;:.')
        if (_CITED_WRITING_RE.fullmatch(word) or is_self_writing(word)
                or re.fullmatch(r'ו?(?:עיין|ראה|ספר|בספר|חידושי|בחידושי|ירושלמי)', word)
                or re.fullmatch(r'ו?[בכלמד]?(?:קונטרס|קונט\')', word)):
            return False
        # Unknown writer acronyms cannot borrow this existing-candidate rule.
        if re.search(r'[א-ת]["\'][א-ת]', word):
            variants = {word[n:] for n in range(3)
                        if n == 0 or re.fullmatch(r'[ובכלמדשה]{1,2}', word[:n])}
            common = _RELATIVE_DISCOURSE_ABBREVIATIONS | {'הקב"ה', 'רבש"ע', 'ד"א', 'זש"ה', 'א"ר', 'ז"ה'}
            if not variants & common and not _is_canonical_numeral(re.sub(r'[^א-ת]', '', word)):
                return False
    verse = _hebrew_ref_words(ref.normal())
    before, after = adjoining_quote_words(content, start, end)
    prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start]).rstrip(' ([')
    if '<' in prefix or '>' in prefix:
        return False
    # Square brackets can contain an editor's corrected quotation, as in
    # Aggadat Bereshit136. Retain them for validation of the existing candidate;
    # a prior parenthesized citation still ends the adjoining evidence.
    cut = max(prefix.rfind(mark) for mark in '()')
    editorial = hebrew_quote_words(prefix[cut + 1:])[-8:]
    for quote in (before[-8:], after[:8], editorial):
        # Ordered support tolerates omitted articles/abbreviated divine names,
        # without rewriting the quote, numbers, or upstream candidate.
        for i, one in enumerate(quote):
            for two in quote[i + 1:]:
                if one != two and any(one == word and two in verse[j + 1:]
                                      for j, word in enumerate(verse)):
                    return True
    return False


def abbreviated_biblical_ibid_ref(linker, rr, content, start, end, ref_factory):
    """Resolve a short, explicitly abbreviated and addressed ibid quotation.

    Unlike the general four-word evidence, the ENTIRE phrase must be globally
    unique, immediately followed by וגו׳/וגומר, and contained in one existing
    base-Bible candidate with the printed verse number. No chapter is invented.
    """
    if (ref_factory is None or not has_raw_part_type(rr, 'IBID')
            or has_raw_part_type(rr, 'NAMED') or has_raw_part_type(rr, 'DH')):
        return None
    anchor = _NIQQUD_RE.sub('', _plain_quotes(_bare_anchor(content[start:end])))
    match = _IBID_VERSE_RE.fullmatch(anchor)
    if match is None or (match['verse_label'] and match['second']):
        return None
    ibids = match['ibids'].split()
    if not ((ibids == ['שם', 'שם'] and match['second'] is None)
            or (ibids == ['שם'] and match['second'] is not None)):
        return None
    tokens = [re.sub(r'[^א-ת]', '', match[n]) for n in ('first', 'second') if match[n]]
    if not all(_is_canonical_numeral(token) for token in tokens):
        return None
    numbers = [_numeral(token) for token in tokens]
    refs = candidate_refs(rr)
    if not refs or any(_top_category(r.index) != 'Tanakh'
                       or getattr(r.index, 'dependence', None) for r in refs):
        return None
    prefix = _QUOTE_HTML_TAG_RE.sub(' ', content[:start]).rstrip(' ([')
    if '<' in prefix or '>' in prefix:
        return None
    ellipsis = re.search(r'\s+וג(?:ו[\'"׳״]|ומר)\s*[,;]?\s*$', prefix)
    if ellipsis is None:
        return None
    before = prefix[:ellipsis.start()]
    cut = max(before.rfind(mark) for mark in ',.;:!?()[]')
    intros = list(_QUOTE_INTRO_RE.finditer(before))
    intros += list(re.finditer(
        r'(?<![א-ת])(?:ו?שנא[\'"׳״]|(?:מה\s+)?שכתיב|שכתוב)(?![א-ת])', before))
    if intros:
        cut = max(cut, max(intro.end() for intro in intros) - 1)
    quoted = before[cut + 1:]
    words = hebrew_quote_words(quoted)
    if not 2 <= len(words) <= 8:
        return None
    # A conventional expansion in Aggadat Bereshit: "את יד ימינו" for
    # Genesis48:14's "את ימינו". This exact expansion is the sole variant;
    # arbitrary word deletion could erase a negation or change the subject.
    variants = {words}
    if words == ('וישלח', 'ישראל', 'את', 'יד', 'ימינו'):
        variants.add(('וישלח', 'ישראל', 'את', 'ימינו'))
    found = {}
    for variant in variants:
        phrase = ' ' + ' '.join(variant) + ' '
        hits = _tanakh_quote_occurrences(phrase)
        if len(hits) != 1:
            continue
        for ref in refs:
            if (ref.index.title != hits[0] or len(ref.sections) != 2
                    or list(ref.sections) != list(ref.toSections)
                    or list(ref.sections[-len(numbers):]) != numbers):
                continue
            if phrase not in ' ' + ' '.join(_hebrew_ref_words(ref.normal())) + ' ':
                continue
            # Remove only the exact positively identified quote, retaining all
            # author/work attributions that precede it in the same clause.
            original = ' ' + ' '.join(words) + ' '
            unquoted = unquoted_clause_words(clause_before(content, start), {original})
            if not clause_names_elsewhere(linker, unquoted, ref, ref.index.title):
                found[ref.normal()] = ref
    return next(iter(found.values())) if len(found) == 1 else None


def contextual_ibid_ref(linker, rr, content, start, end, antecedent, ref_factory, *, gap=None):
    """Recover only an explicit address using the immediately preceding validated target.

    No failed intervening citation is skipped. This isolated context does not enter
    Sefaria's resolver history. Biblical inheritance additionally needs matching
    quoted words, so a printed wrong verse or prose misclassified as ibid stays out.
    """
    if ref_factory is None or not has_raw_part_type(rr, "IBID"):
        return None
    anchor = _NIQQUD_RE.sub("", _plain_quotes(_bare_anchor(content[start:end])))
    if _bavli_tractate_itself(antecedent.index):
        if not re.match(r"^(?:שם|התם)\s", anchor):
            return None
        target = untitled_daf_anchor(anchor, antecedent, ref_factory)
        if target is None:
            return None
        words = _plain_quotes(gap).split() if gap is not None else clause_before(content, start)
        return None if clause_names_elsewhere(linker, words, target, target.index.title) else target
    if (_top_category(antecedent.index) != "Tanakh"
            or getattr(antecedent.index, "dependence", None)
            or len(antecedent.sections) != 2
            or list(antecedent.sections) != list(antecedent.toSections)):
        return None
    match = _IBID_VERSE_RE.fullmatch(anchor)
    if match is None or (match['verse_label'] and match['second']):
        return None
    tokens = [re.sub(r"[^א-ת]", "", match[name]) for name in ("first", "second") if match[name]]
    if not all(_is_canonical_numeral(token) for token in tokens):
        return None
    if match["ibids"].split().count("שם") == 2 and len(tokens) != 1:
        return None
    sections = ([_numeral(t) for t in tokens] if len(tokens) == 2
                else [antecedent.sections[0], _numeral(tokens[0])])
    try:
        target = ref_factory(f"{antecedent.index.title} {sections[0]}:{sections[1]}")
    except Exception:
        return None
    if (list(target.sections) != sections or list(target.toSections) != sections
            or target.index.title != antecedent.index.title):
        return None
    return target if quoted_tanakh_address(target, content, start, end) else None


# Relative citations inside a commentary on a book of Tanakh (Otzaria/otzaria#6755):
# "(למעלה יב טו)", "(להלן כו, ה)", "(לעיל פסוק ג)", "(ר' להלן פרק לד פסוק כה)".
_TANAKH_RELATIVE_SIDE = {"לעיל": "above", "למעלה": "above",
                         "לקמן": "below", "להלן": "below", "למטה": "below"}
_TANAKH_NUMBER = r"[א-ת]{1,3}['׳]?|[א-ת]{1,2}[\"״][א-ת]"
_TANAKH_NUMBER_RE = re.compile(_TANAKH_NUMBER)
# The verse printed after a comma inside the same parenthesis: "(שמ"א ט, כ)".
_ALIAS_VERSE_TAIL_RE = re.compile(r"\s*,\s*(" + _TANAKH_NUMBER + r")\s*[)\]]")
_TANAKH_LEAD = r"(?:ו?(?:ראה|עיין)\s+|(?:ו?ע|ועי|ר)['׳]\s*)"
_TANAKH_VERSE_WORD = r"(?:פסוק|פס['׳])"
_TANAKH_RELATIVE_RE = re.compile(
    rf"(?:{_TANAKH_LEAD})?ו?(?P<word>לעיל|לקמן|להלן|למעלה|למטה)\s+(?:"
    rf"(?:פרק\s+|פ['׳]\s*)(?P<labeled_chapter>{_TANAKH_NUMBER})(?:\s*,\s*|\s+){_TANAKH_VERSE_WORD}\s*"
    rf"(?P<labeled_verse>{_TANAKH_NUMBER})"
    rf"|(?:פסוק\s+|פס['׳]\s*)(?P<verse_only>{_TANAKH_NUMBER})"
    rf"|פ['׳]\s*(?P<pe>{_TANAKH_NUMBER})"
    # A separator is required: "יז" is one number, never chapter 10 verse 7.
    rf"|(?P<chapter>{_TANAKH_NUMBER})(?:\s*[,:]\s*|\s+)(?P<verse>{_TANAKH_NUMBER})"
    rf"|(?P<single>{_TANAKH_NUMBER}))")
# Ibn Ezra on Isaiah prints the same addresses in square brackets: "[לעיל י\"ג]".
_TANAKH_PAREN_OPEN_RE = re.compile(rf"[(\[]\s*(?:{_TANAKH_LEAD})?$")
_TANAKH_PAREN_CLOSE_RE = re.compile(r"\s*[)\]]")
_TANAKH_RELATIVE_WORD_RE = re.compile(r"לעיל|לקמן|להלן|למעלה|למטה")
# "וגו'" after a quotation still leaves the quoted words adjoining the address.
_QUOTE_ELLIPSIS = frozenset({"וגו", "וגומר", "וכו", "וכולי", "כו", "כולי"})
# Words that hand the address to a named writer or to a commentary on the verse.
_WRITER_LEAD_RE = re.compile(r"ו?[בכשד]?(?:פי|פירוש|פירש|פרש|פירשו|כתב|כתבו|הביא|הביאו|דברי)$")
# The writer's own first-person explanation: "כמו שפרשתי", "כבר ביארנו", "התבאר
# אצלי", Ramban's "כאשר אמרנו". ("אמרתי" is too often the speaker of a verse.)
# Also the promise "כאשר אפרש בפסוק ..." / "אפרשנה בפ' ..." (Ibn Ezra on Exodus).
_SELF_PROMISE = r"[אנ](?:פרש|באר)(?:נה|נו|נהו|הו|ם)?"
_SELF_PROMISE_RE = re.compile(rf"ו?(?:כ|ש|כש|וש|כאשר)?(?:{_SELF_PROMISE}|יתבאר)")
_SELF_EXPLANATION_RE = re.compile(
    r"(?:ו?(?:כ|ש|כש|וש|כאשר)?(?:(?:פירש|פרש|ביאר|באר|כתב|הזכר|הוכח)(?:תי|נו)(?:ו|יו|הו|ה|ם)?|אמרנו"
    rf"|{_SELF_PROMISE})|אצלי)")
# The passive "it was / will be explained": Maharal's "כמו שהתבאר בפסוק (למעלה ג, ז)" and
# "ועוד יתבאר בסוף המגילה בפסוק (להלן ט, ל)" in his own Ohr Chadash. In a supercommentary
# it may be the commentator's explanation or Scripture's own statement (Yahel Ohr's "כמו
# שהתבאר בפ' ראה, לא תוכל לזבוח את הפסח ... (דבר' טז ה)"): see attributed_commentary_ref.
# "נתפרש" ("it is stated explicitly") is Scripture's, and a passive placed in a section
# ("שנתבאר בפרשת ...") is no place of his: neither counts.
_SELF_PASSIVE_RE = re.compile(r"ו?(?:כ|ש|כש|וש|כאשר)?(?:[הנ]תבאר|יתבאר)")
# His promise right after the parenthesis, in its sentence: Ibn Ezra's "וענית ואמרת (דבר' כו ה)
# ובמקומו אפרשנו" and "הזכיר לא תבשל גדי (למטה כג יט) ועוד אבארנהו". One placing word may
# come first.
_TRAILING_PROMISE_RE = re.compile(rf"ו?{_SELF_PROMISE}")
_TRAILING_PROMISE_PLACES = frozenset({"ובמקומו", "במקומו", "ובמקומה", "במקומה", "ושם", "ועוד", "עוד"})
# "ובגעתי אל מקומו אפרשנו": when he reaches its place.
_TRAILING_PROMISE_REACH_RE = re.compile(r"ו?(?:ב|כש)(?:געתי|הגיעי|אגיע|נגיע)\s+(?:אל|עד|על)\s+(?:מקומו|מקומה)")
# "כאשר אפרש", "כמו שאפרש": the promise as a comparison.
_TRAILING_PROMISE_AS = frozenset({"כאשר", "וכאשר", "כמו", "וכמו"})
# Another writer's explanation cited by the address: "וכן פירש"י ז"ל (דבר' יא ל)",
# "וכמו שפירש רש"י אצל 'ועלית אתה ואהרן' (להלן יט, כד)", "וכן פי' הח' ז"ל". The reader is
# sent to his words, which the verse does not hold. A name alone is not enough
# ("והקשה הרא"ם שהרי כתיב ..." cites the verse), nor is a verb alone outside the
# plain "פירש" (Gur Aryeh's "שכן כתב" is Scripture, Ibn Ezra's "ופי'" "its meaning").
_ATTRIBUTION_PREFIX = r"ו?(?:כ|ש|כש|ד|כד|ב|מ|כמ|וכ|וש)?"
_ATTRIBUTION_NAME_RE = re.compile(
    _ATTRIBUTION_PREFIX + r'(?:ה?(?P<name>רש"י|רמב"ן|רמב"ם|ראב"ע|רשב"ם|רד"ק|רלב"ג|רא"ם|מהר"ל|ספורנו|מזרחי'
    r'|רדי"א|אברבנאל|אברבנל|אונקלוס|אנקלוס|תרגום|מתרגם|חכם|מפרש|מפרשים)|(?P<title>הח|הרב))')
_ATTRIBUTION_PHRASE_RE = re.compile(r"אבן\s+עזרא|אור\s+החיים|בעל\s+הטורים|דעת\s+זקנים|שפתי\s+חכמים")
_ATTRIBUTION_VERB_RE = re.compile(_ATTRIBUTION_PREFIX + r"(?:פירש|פרש|פירשו|פרשו|פי'|כתב|כתבו|הביא|הביאו|ביאר|ביארו"
                                  r"|תרגם|תירגם|הזכיר|הזכירו)")
# "in his saying", "he intended": "ושמא לזה כיוון רש"י באמרו (לעיל ו יב)" (Siftei Chakhamim).
_ATTRIBUTION_SAYING_RE = re.compile(r"ו?(?:באמרו|באמרם|כיוון|כוון)")
# "he says"/"he asks": a writer's words only when no quotation of the verse adjoins
# the address ("הכתוב יאמר ואתה פה עמוד עמדי (דבר' ה כח)" is Scripture speaking).
_ATTRIBUTION_SPEECH_RE = re.compile(r"ו?(?:יאמר|ישאל)")
# Explaining with the commentator in one word, or the bare third-person "פירש" of a
# supercommentary on Rashi ("כמו שפירש אצל ..."); not "לפרש" or "פירוש".
_ATTRIBUTION_WORD_RE = re.compile(_ATTRIBUTION_PREFIX + r'(?:פירש"י|פרש"י|פירש|פרש|פריש)')
# "he proved", only where the clause places the proof at the verse (Gur Aryeh's "כמו
# שהוכיח לקמן בפרשת נח גבי "אחי יפת הגדול""): elsewhere it is "rebuked", and the verse
# is cited ("ממה שהוכיח הקב"ה לעלי על בניו (שמ"א ב, כז)", Reshit Chochmah).
_ATTRIBUTION_PROOF_RE = re.compile(_ATTRIBUTION_PREFIX + r"הוכיח")
# "that he explained", abbreviated, under the same condition: Siftei Chakhamim's "והא
# דפי' אצל ארורה האדמה (להלן ג יז)" is Rashi there; Ibn Ezra's own "ופי'" is "its meaning".
_ATTRIBUTION_ABBREVIATED_RE = re.compile(r"ו?(?:ד|כד|ש|כש|וכש)פי'")
# A writer named by title, not name: Mechokekei Yehudah's "הח'" (החכם) is Ibn Ezra, whom
# it explains. Like a bare verb, the title alone does not say where his words are.
_GENERIC_WRITERS = frozenset({"הח", "חכם", "הרב"})
# "הרב" is Siftei Chakhamim's Rashi ("והא דכ' הרב (להלן פסוק יז) ושרצו בארץ מגיד ..."), and
# many another rabbi elsewhere: only a supercommentary hands it the explained commentary.
_SUPERCOMMENTARY_TITLES = frozenset({"הרב"})
# "דכ'"/"שכ'": "that he wrote", abbreviated.
# "וכ"כ" ("and so wrote"): HaKtav VeHaKabalah's "וכ"כ רש"י (לקמן כ"ד) טרם אכלה לדבר ...".
_ATTRIBUTION_ABBREVIATED_VERB_RE = re.compile(r"ו?[דש]כ'|ו?כ\"כ")
# A quoted verse given as an example or a source of a word: it is the citation.
_EXAMPLE_LEADS = frozenset({"כמו", "וכמו", "וכן", "מלשון", "לשון", "כלשון", "מגזרת"})
# ... or as the reason for what the writer explained: "פירש רש"י דמצוה לעמוד משום "ועמדו שני
# האנשים" (לעיל יט, יז)" (Gur Aryeh, of Rashi on Yevamot 106a) cites the verse.
_REASON_LEADS = frozenset({"משום", "ומשום", "מפני", "ומפני", "דכתיב", "מדכתיב"})
# Targum named before the address: its words are cited, not the verse's (Ohr Chadash's
# "בתרגום שלנו, שאמר (להלן פסוק טז) "ויאמר ממוכן", "הוא המן"").
_TARGUM_NAMES = frozenset({"תרגום", "מתרגם", "אונקלוס", "אנקלוס"})
# "וז"ל": the writer named before it is quoted verbatim from here on.
_QUOTE_OPENERS = frozenset({'וז"ל', "וזל", "וזה לשונו", "וזה לשונם"})
# A supercommentary's "he says"/"he asks"/"he wrote" of the commentator it explains.
_COMMENTATOR_SPEAKS_RE = re.compile(r"יאמר|ישאל|כתב")
# Words that only locate an explanation: "וכן פירשנו למעלה אצל ...", "כמו שפרשתי במלת ...".
_SELF_LOCATORS = frozenset({"אצל", "גבי", "על", "במלת", "במילת", "בפסוק", "ובפסוק", "בפרשת", "ובפרשת", "בפ",
                            "ובפ", "בפירוש", "למעלה", "לעיל", "למטה", "לקמן", "להלן", "כבר"})
# "בפ' כי תשא": a section locator may be followed by the section's name.
_SECTION_LOCATORS = frozenset({"בפ", "ובפ", "בפרשת", "ובפרשת"})
# "ובפסוק (לעיל כד, ה)" right after another citation and its quotation goes on with the
# same writer: Gur Aryeh's "דרש"י כתב בפסוק (לעיל יט, כב) "..." ובפסוק (לעיל כד, ה) "..."".
_VERSE_LOCATORS = frozenset({"בפסוק", "ובפסוק"})
_CONTINUATION_LOCATORS = frozenset({"ובפסוק", "ובפ", "ובפרשת", "וגבי", "ואצל"})
# A writer's words located at the verse they explain: "כמו שכתב רש"י גבי ויולד את שם ...".
_QUOTE_LOCATORS = frozenset({"אצל", "גבי", "על", "בפסוק", "ובפסוק", "בפ", "ובפ"})
# Scripture introduced after the writer is named: the citation is the verse again.
_SCRIPTURE_WORD_RE = re.compile(r"ו?(?:ד|כד|ש|כ|וכ)?(?:כתיב|כתוב|הכתוב|נאמר|קרא)")


def _is_catalog_miss(error) -> bool:
    """Sefaria's own "no such title/address"; anything else (database, bugs) fails the book."""
    return any(cls.__name__ in ("InputError", "BookNameError")
               and cls.__module__ == "sefaria.system.exceptions" for cls in type(error).__mro__)


def _plain_number(text):
    """One bare canonical numeral ("יז", "ט\"ו", "ב'"), without a section marker."""
    token = _alias_text(text).strip(" ,.:;")
    return _tanakh_number(token) if _TANAKH_NUMBER_RE.fullmatch(token) else None


def _tanakh_number(token):
    letters = re.sub(r"[^א-ת]", "", token or "")
    # "פ"ב" / "ע"א" are a chapter and an amud, not 82 and 71.
    if re.search(r"[\"״]", token or "") and letters[:1] in ("פ", "ע"):
        return None
    return _numeral(letters) if _is_canonical_numeral(letters) else None


def _base_titles(index, ref_factory):
    """The books a commentary's index says it explains.

    Sefaria lists none for "Ibn Ezra HaKatzar on Exodus" and numbers its levels as
    plain integers, though they are named Chapter and Verse: a commentary on Tanakh
    without base texts is on the book of Tanakh its title ends with ("... on Exodus")
    when its levels carry those names.
    """
    bases = list(getattr(index, "base_text_titles", None) or ())
    if (bases or ref_factory is None or getattr(index, "dependence", None) != "Commentary"
            or _top_category(index) != "Tanakh"):
        return bases
    match = re.search(r" on ([^,;]+)$", getattr(index, "title", None) or "")
    if match is None or list(getattr(getattr(index, "nodes", None), "sectionNames", None) or ())[:2] != [
            "Chapter", "Verse"]:
        return bases
    try:
        book = ref_factory(match.group(1))
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return bases
    return [book.index.title] if not getattr(book, "sections", None) and _is_tanakh_book(book.index) else bases


_NUMBERED_NOTES_FILL = 0.9
_VERSE_REACH = 0.85
# At most this share of the chapters a node comments on may run past the book's verses.
_STRAY_CHAPTERS = 0.1


@functools.lru_cache(maxsize=256)
def _verse_numbering(title, book):
    """The chapters of commentary node ``title`` whose numbers are not ``book``'s verses, or None for all.

    Sefaria types the levels of Siftei Chakhamim, Mizrachi, Divrei David and Ohr Chadash
    as plain integers, though it names them Chapter and Verse; their numbers are the
    book's verses. A node named so whose numbers have no gaps yet stop short of the
    chapters' ends numbers notes 1, 2, 3. Every Sefaria node named Chapter and Verse that
    numbers the verses either skips more than one number in ten (the verses it is silent
    on) or reaches 85% of the verses of the chapters it comments on.

    A chapter that numbers more verses than the book's chapter, or that the book lacks,
    holds something else, and only it is set aside, while such chapters are at most one
    in ten of those the node comments on: Netinah LaGer on Genesis files notes past the
    verses in chapters 13, 34 and 37, and the openings of its other chapters quote the
    verse each is filed at (255 of 270 that quote a single verse of Genesis). Bekhor Shor's
    Exodus, Numbers and Deuteronomy are alike. More such chapters, and the node numbers
    something else.
    """
    from sefaria.model import Ref

    try:
        ref = Ref(title)
        if getattr(ref.index_node, "sectionNames", None) is None and ref.index_node.has_default_child():
            ref = ref.default_child_ref()
        chapters, verses = ref.text("he").text, Ref(book).text("he").text
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return None
    if not isinstance(chapters, list) or not isinstance(verses, list):
        return None

    def last_filled(items):
        return max((at for at, item in enumerate(items, 1) if item), default=0)

    stray, commented = set(), 0
    reach = filled = book_verses = 0
    for at, numbered in enumerate(chapters, 1):
        last = last_filled(numbered) if isinstance(numbered, list) else 0
        if not last:
            continue
        commented += 1
        if at > len(verses) or last > len(verses[at - 1]):
            stray.add(at)
            continue
        reach, book_verses = reach + last, book_verses + len(verses[at - 1])
        filled += sum(1 for item in numbered[:last] if item)
    if len(stray) > _STRAY_CHAPTERS * commented:
        return None
    # Notes numbered in sequence leave no gaps and stop early in the chapter; a commentary
    # by verse skips the verses it is silent on, or reaches the chapter's end.
    if not reach or not (filled < _NUMBERED_NOTES_FILL * reach or reach >= _VERSE_REACH * book_verses):
        return None
    return frozenset(stray)


def _verse_numbering_fits(title, book, chapter):
    """Whether node ``title``'s ``chapter`` numbers ``book``'s verses (see _verse_numbering)."""
    stray = _verse_numbering(title, book)
    return stray is not None and chapter not in stray


def _tanakh_source_position(source_ref, ref_factory):
    """(base book, chapter or None, verse or None) of a line of a Tanakh commentary.

    The book is the commentary's only Tanakh base text, or the Tanakh book its
    own schema node is titled by (Siftei Chakhamim, Mechokekei Yehudah); a node
    titled by another Tanakh book than the only base text (Pardes Yosef's Exodus,
    listed on Genesis alone) has no position. Chapter and verse come from address
    types Sefaria labels Perek/Pasuk, or from levels it names Chapter and Verse
    whose numbers fit the book's verses in that chapter (_verse_numbering_fits); a level named
    otherwise (Mechokekei Yehudah's "Comment", a note number) is never a verse.
    """
    index = getattr(source_ref, "index", None)
    if (index is None or ref_factory is None or _top_category(index) != "Tanakh"
            or not getattr(index, "dependence", None) or _is_tanakh_book(index)):
        return None
    bases = _base_titles(index, ref_factory)

    def tanakh_book(title):
        try:
            found = ref_factory(title)
        except Exception as error:
            if not _is_catalog_miss(error):
                raise
            return None
        return (found.index.title if not getattr(found, "sections", None)
                and _is_tanakh_book(found.index) else None)

    books, titled = set(), set()
    node = getattr(source_ref, "index_node", None)
    while node is not None and getattr(node, "parent", None) is not None:
        title = node.get_primary_title("en")
        book = tanakh_book(title) if title else None
        if book:
            titled.add(book)
            if book in bases or any(base.endswith(" on " + book) for base in bases):
                books.add(book)
        node = node.parent
    node = getattr(source_ref, "index_node", None)
    if len(bases) == 1 and not books:
        books.update(filter(None, [tanakh_book(bases[0])]))
    if len(books) != 1 or titled - books:
        return None
    book = next(iter(books))
    address_types = list(getattr(node, "addressTypes", None) or ())
    if (address_types[:2] != ["Perek", "Pasuk"] and len(address_types) >= 2
            and list(getattr(node, "sectionNames", None) or ())[:2] in (["Chapter", "Verse"], ["Chapter", "Passuk"])
            and list(getattr(source_ref, "sections", None) or ())[:1]
            and _verse_numbering_fits(node.full_title("en"), book, source_ref.sections[0])):
        address_types = ["Perek", "Pasuk"]
    sections = list(getattr(source_ref, "sections", None) or ())
    to_sections = list(getattr(source_ref, "toSections", None) or ())
    chapter = verse = None
    if address_types[:1] == ["Perek"] and sections and to_sections[:1] == sections[:1]:
        chapter = sections[0]
        if address_types[1:2] == ["Pasuk"] and len(sections) > 1 and to_sections[1:2] == sections[1:2]:
            verse = sections[1]
    return book, chapter, verse


def _relative_order(side, chapter, verse, source_chapter, source_verse):
    """True/False on the stated side of the source; None when the source cannot tell."""
    if source_chapter is None:
        return None
    if source_verse is None:
        if chapter == source_chapter:
            return None
        return chapter < source_chapter if side == "above" else chapter > source_chapter
    if (chapter, verse) == (source_chapter, source_verse):
        return False
    return ((chapter, verse) < (source_chapter, source_verse)) == (side == "above")


# Spellings a quotation may use for the Tetragrammaton and for אלהים. Applied to
# the corpus and to the quotation alike, so a quoted "ושב ד' אלקיך" still meets
# "וְשָׁב יְהוָה אֱלֹהֶיךָ".
_DIVINE_NAME_WORDS = {"ה": "יהוה", "ד": "יהוה", "יי": "יהוה", "ידוד": "יהוה", "יקוק": "יהוה",
                      "וה": "ויהוה", "וד": "ויהוה"}
_ELOKIM_RE = re.compile(r"^([ובלכמהש]{0,2})אלו?ק")


def _divine_word(word):
    return _ELOKIM_RE.sub(r"\1אלה", _DIVINE_NAME_WORDS.get(word, word))


def _skeleton_word(word):
    """A word without its inner vowel letters: "הרואה" and "הראה" are one quotation."""
    word = _divine_word(word)
    return word[:1] + re.sub("[וי]", "", word[1:])


def _adjoining_run(words, verse_words, *, from_end):
    """The number of words touching the parenthesis that occur in order in the verse."""
    joined = " " + " ".join(verse_words) + " "
    best = 0
    for size in range(1, len(words) + 1):
        run = words[-size:] if from_end else words[:size]
        if " " + " ".join(run) + " " not in joined:
            break
        best = size
    return best


# Sefaria marks enlarged and small letters inside a word ("שְׁמַ<big>ע</big>" in
# Deuteronomy 6:4); the tag is not a word boundary.
_LETTER_SIZE_TAG_RE = re.compile(r"</?(?:big|small)>")


@functools.lru_cache(maxsize=4096)
def _tanakh_ref_words(normal: str) -> tuple[str, ...]:
    """A verse's (or chapter's) words for the quotation checks of the Tanakh rules."""
    from sefaria.model import Ref

    return hebrew_quote_words(_LETTER_SIZE_TAG_RE.sub("", Ref(normal).text("he").as_string()))


def _verse_quote_length(target, before, after):
    """Exact words touching the parenthesis, in order in the verse ("ה'" spells the Name)."""
    verse_words = [_divine_word(word) for word in _tanakh_ref_words(target.normal())]
    if not verse_words:
        return 0
    return max(_adjoining_run([_divine_word(word) for word in before], verse_words, from_end=True),
               _adjoining_run([_divine_word(word) for word in after], verse_words, from_end=False))


@functools.lru_cache(maxsize=256)
def _chapter_verse_refs(book, chapter, ref_factory):
    try:
        whole = ref_factory(f"{book} {chapter}")
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return ()
    if whole.index.title != book or list(whole.sections) != [chapter]:
        return ()
    return tuple(whole.all_segment_refs())


def _tanakh_verse(book, chapter, verse, ref_factory):
    try:
        target = ref_factory(f"{book} {chapter}:{verse}")
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return None
    if (target.index.title != book or list(target.sections) != [chapter, verse]
            or list(target.toSections) != [chapter, verse] or target.is_empty()):
        return None
    return target


def _adjoining_words(content, open_at, close_end):
    """(before, after, lead) words touching a parenthesized citation.

    Quotation words come after HTML tag removal (never from attributes) and stop
    at another bracket; a trailing "וגו'" is skipped. Ten words before, twelve
    after. ``lead`` keeps the last four plain words before the parenthesis for
    attribution checks.
    """
    prefix = content[max(0, open_at - 2000):open_at]
    if open_at > 2000 and ">" in prefix and ("<" not in prefix or prefix.index(">") < prefix.index("<")):
        prefix = prefix[prefix.index(">") + 1:]  # the window began inside a tag
    prefix = _QUOTE_HTML_TAG_RE.sub(" ", prefix)
    prefix = prefix[max(prefix.rfind(mark) for mark in "()[]") + 1:]
    before = list(hebrew_quote_words(prefix)[-10:])
    if before and before[-1] in _QUOTE_ELLIPSIS:
        before.pop()
    tail = content[close_end:close_end + 400]
    if tail.rfind("<") > tail.rfind(">"):
        tail = tail[:tail.rfind("<")]  # the window ended inside a tag
    tail = _QUOTE_HTML_TAG_RE.sub(" ", tail)
    tail = tail[:min([at for at in (tail.find(mark) for mark in "()[]") if at >= 0], default=len(tail))]
    after = list(hebrew_quote_words(tail)[:12])
    lead = _NIQQUD_RE.sub("", _plain_quotes(prefix)).split()[-4:]
    return before, after, lead


# The words after a parenthesis read as a run beside it; the wider window of
# _adjoining_words only shows a quotation that goes on past "וגו'".
_AFTER_RUN_WORDS = 8


def _lead_word(lead):
    """The last plain word before a parenthesis, without punctuation ("" if none)."""
    words = hebrew_quote_words(lead[-1]) if lead else ()
    return words[-1] if words else ""


def _closed_by_ellipsis(lead):
    """Whether the words before a parenthesis end with "וגו'"/"וכו'": the quotation closed there."""
    return _lead_word(lead) in _QUOTE_ELLIPSIS


_CITATION_OPEN_RE = re.compile(r"[(\[][^()\[\]]{0,24}$")
_CITATION_SHUT_RE = re.compile(r"[^()\[\]]{0,24}[)\]]")
_CITATION_PAIRS = {"(": ")", "[": "]"}


def _bracket_pair(content, start, end):
    """(opening, end of closing) of the matched "(...)" or "[...]" around a citation span, else None."""
    if not 0 <= start < end <= len(content):
        return None
    opening = _CITATION_OPEN_RE.search(content, max(0, start - 24), start + (content[start] in _CITATION_PAIRS))
    if opening is None:
        return None
    shut = _CITATION_PAIRS[content[opening.start()]]
    if content[end - 1] == shut and end - 1 > opening.start():
        return opening.start(), end
    closing = _CITATION_SHUT_RE.match(content, end)
    if closing is None or content[closing.end() - 1] != shut:
        return None
    return opening.start(), closing.end()


def _citation_bounds(content, start, end):
    """The enclosing bracket pair around a citation span, else the span."""
    return _bracket_pair(content, start, end) or (start, end)


def _ends_at_next_citation(content, close_end, after):
    """Whether the words after a parenthesis run straight into the next bracket."""
    tail = _QUOTE_HTML_TAG_RE.sub(" ", content[close_end:close_end + 400])
    cut = min([at for at in (tail.find(mark) for mark in "([") if at >= 0], default=-1)
    return cut >= 0 and len(hebrew_quote_words(tail[:cut])) <= len(after[:_AFTER_RUN_WORDS])


def _inside_parenthesis(content, start, end):
    """Whether a citation span stands inside a short (...) or [...] of its own."""
    return _bracket_pair(content, start, end) is not None


@functools.lru_cache(maxsize=1)
def _tanakh_skeleton_index():
    """The 39 books in skeleton spelling, or None when the corpus is incomplete (see _skeleton_index_from)."""
    from sefaria.model import Ref

    books = _tanakh_quote_books()
    if not books:
        return None
    verses = {}
    for title, _corpus in books:
        rows = []
        for chapter, texts in enumerate(Ref(title).text("he").text, 1):
            for verse, text in enumerate(texts, 1):
                words = [_skeleton_word(word) for word in hebrew_quote_words(_LETTER_SIZE_TAG_RE.sub("", text))]
                rows.append((f"{title} {chapter}:{verse}", " ".join(words)))
        verses[title] = rows
    return _skeleton_index_from(verses)


# A Bloom filter of the corpus's adjacent word pairs: a cheap first test before a
# substring scan. A false positive only costs that scan; a pair is never missed.
_PAIR_FILTER_BITS = 1 << 23


def _pair_slots(first, second):
    mixed = hash((first, second))
    return mixed & (_PAIR_FILTER_BITS - 1), (mixed >> 23) & (_PAIR_FILTER_BITS - 1)


class _SkeletonIndex:
    """Every verse of Tanakh in skeleton spelling, in one string, for quotation checks.

    ``corpus``: every book's words, " | " between books, so a quotation spanning
    two verses is still found; each verse's place in it is kept, so the verses
    holding a run are found by position, never by scanning every verse.
    ``weights``: per word, how rare it is in Tanakh (log of inverse frequency).
    """

    def __init__(self, verses):
        chunks, starts, ends, normals, books = [], [], [], [], set()
        offset = 1  # the corpus opens with a space
        for title, rows in verses.items():
            books.add(title)
            if chunks:
                chunks.append("|")
                offset += 2
            for normal, text in rows:
                text = " ".join(text.split())
                if not text:
                    continue
                starts.append(offset - 1)  # the spaces around the verse
                ends.append(offset + len(text))
                normals.append(normal)
                chunks.append(text)
                offset += len(text) + 1
        self.corpus = " " + " ".join(chunks) + " "
        self.books = frozenset(books)
        self._starts = starts
        self._ends = ends
        self._normals = normals
        words = self.corpus.split()
        bits = bytearray(_PAIR_FILTER_BITS // 8)
        for pair in zip(words, words[1:]):
            for slot in _pair_slots(*pair):
                bits[slot >> 3] |= 1 << (slot & 7)
        self._pairs = bytes(bits)
        counts = collections.Counter(word for word in words if word != "|")
        total = sum(counts.values())
        self._rare = math.log(total)
        self.weights = {word: math.log(total / count) for word, count in counts.items()}
        self._with_word = {}

    def weight(self, word):
        return self.weights.get(word, self._rare)

    def count(self, word):
        """How many times a word occurs in Tanakh (0 when never), from its weight."""
        return round(math.exp(self._rare - self.weights[word])) if word in self.weights else 0

    def occurrences(self, run, limit):
        """How many times a run (" a b ") occurs, counted up to ``limit + 1``.

        Unlike ``str.count``, two occurrences that share the space between them are
        both counted ("אלף למטה אלף למטה").
        """
        found, at = 0, self.corpus.find(run)
        while at >= 0 and found <= limit:
            found += 1
            at = self.corpus.find(run, at + 1)
        return found

    def has_pair(self, first, second):
        return all(self._pairs[slot >> 3] >> (slot & 7) & 1 for slot in _pair_slots(first, second))

    def verses_with_word(self, word):
        """verses_with(" word "), remembered for the most recent words."""
        found = self._with_word.pop(word, None)
        if found is None:
            found = tuple(self.verses_with(f" {word} "))
            if len(self._with_word) >= 1024:
                del self._with_word[next(iter(self._with_word))]
        self._with_word[word] = found
        return found

    def verses_with(self, run):
        """(normal, text) of each verse that holds the run whole (" a b "), in corpus order."""
        found, at = [], self.corpus.find(run)
        while at >= 0:
            row = bisect.bisect_right(self._starts, at) - 1
            # A run spanning two verses lies in neither of them.
            if row >= 0 and at + len(run) - 1 <= self._ends[row]:
                found.append((self._normals[row], self.corpus[self._starts[row]:self._ends[row] + 1]))
            at = self.corpus.find(run, at + 1)
        return found


def _skeleton_index_from(verses):
    """``verses``: {book: [(normal, skeleton text), ...]} in book and verse order."""
    return _SkeletonIndex(verses)


def _skeleton_runs(index, verse_text, words, *, from_end):
    """(longest Tanakh run beside the parenthesis, longest of those inside the verse).

    A run touching the parenthesis counts from two words. One may also start up
    to two words away (Or LaShamayim's "(שמ"א א, יד) בואו ונלכה הגלגל" opens with
    a word of its own), but then needs three, so the writer's own prose ("רק הוא
    כמו") is not mistaken for a quotation, and is a contradiction only when the
    touching word is not the cited verse's. The verse's own support is counted
    from every start: Mechilta's "אם יוספים אנחנו לשמוע את קול ד' אלהינו ומתנו
    (דבר' ה כב)" quotes 5:22 although the verse has "עוד" before "ומתנו".
    """
    skeleton = [_skeleton_word(word) for word in words]
    if from_end:
        skeleton.reverse()
    found, supported = "", 0
    # When the word touching the parenthesis is the cited verse's, the quotation
    # starts there ("ואם לא יחפוץ ליבם, וחלצה (דבר' כה ט)" runs into 25:7 before it).
    starts_in_verse = bool(skeleton) and f" {skeleton[0]} " in verse_text
    for skip in range(min(3, len(skeleton))):
        for size in range(1, len(skeleton) - skip + 1):
            run = skeleton[skip:skip + size]
            if size > 1 and not index.has_pair(*((run[-1], run[-2]) if from_end else (run[-2], run[-1]))):
                break  # its newest word pair is not in Tanakh: no full scan needed
            text = " " + " ".join(run[::-1] if from_end else run) + " "
            # One word is in the corpus exactly when it has a weight: no scan.
            if (run[0] not in index.weights) if size == 1 else (text not in index.corpus):
                break
            if text in verse_text:
                supported = max(supported, size)
            if size >= (2 if skip == 0 else 3) and size > len(found.split()) and not (skip and starts_in_verse):
                found = text
    return found, supported


def _quotes_cited_verse_apart(index, verse_text, words, found):
    """Whether three of the words, apart from the contradicting run, quote the cited verse as rarely.

    One quotation of two verses cited by one of them: Arvei Nachal's "גם ה' העביר
    חטאתך ואולם ניאצת את אויבי ה' (שמ"ב יב, יג)" runs from 12:13 into 12:14, and Reshit
    Chochma's "(שמ"א יא, ז) ותצלח רוח אלהים אל שאול בשומעו וגו' ויקח צמד בקר" reaches
    11:7 after its "וגו'".
    """
    skeleton = [_skeleton_word(word) for word in words]
    for at in range(len(skeleton) - 2):
        run = " " + " ".join(skeleton[at:at + 3]) + " "
        if run in verse_text and run not in found and index.occurrences(run, 3) <= 3:
            return True
    return False


def _quote_contradicts(target, before, after, *, after_ends=False, before_closed=False, quoted_word=None):
    """Whether a quotation beside a citation pinpoints a verse other than the printed one.

    The printed address can itself be a misprint: Mechokekei Yehudah's "(דבר' טו א)
    שמור את חדש האביב" quotes Deuteronomy 16:1, Chemdat Yamim's "אדמוני עם יפה
    עיניים (שמ"ב טז יב)" I Samuel 16:12. Spelling is compared without inner
    "ו"/"י" ("הרואה" = "הראה"), reading "ה'"/"ד'" as the Name and "אלקים" as
    "אלהים". A run beside the parenthesis (see _skeleton_runs) that is not in the
    cited verse, occurs at most three times in Tanakh, and belongs to a verse of
    the cited book (from four words, of any book) whose words explain the
    quotation better than the cited verse's do (each shared word weighted by its
    rarity) contradicts the address. "ויאמר להם
    פרו ורבו וכבשה" stays Genesis 1:28 although its first words are 9:1's. The run
    contradicts nothing when it is the cited verse's own phrase with one word of
    the writer's (Mechokekei Yehudah's "כאשר צוך ד' אלהיך (דבר' ד כג)": 4:23 has
    "אשר צוך"), or when the same side also quotes the cited verse apart from it
    (see _quotes_cited_verse_apart).

    When the other side of the parenthesis quotes the cited verse (two words or
    more), the run is the next quotation: Ibn Ezra's "אתה עובר היום (דבר' ט א)" is
    followed by the words of 29:27, cited next. So are words after a quotation
    closed by "וגו'"/"וכו'" (``before_closed``: Reshit Chochma's "שעפר בעפר וכו'
    (שמ"ב טז, יג), ואמר כי ה' אמר לו קלל את דוד" goes on to 16:10). Words after the
    parenthesis that end at the next bracket (``after_ends``) are the next
    citation's quotation when the word before the parenthesis is the cited verse's
    (Mechokekei Yehudah's "כתיב שמור (דבר' ה יב) עד שוא (שם שם יז)"): they then
    contradict nothing, though they may still quote the cited verse. Otherwise the
    writer quotes after his addresses (Malbim's "(שמ"א ב יא) וירם קרן משיחו, (תהלים
    ...)", a quotation of 2:10). Without the complete corpus nothing can be ruled
    out, and the citation is not accepted.

    A writer may also leave out a few of the verse's words: Chemdat Yamim's "וישכם
    שמואל בבקר (שמ"א טז יב)" quotes "וישכם שמואל לקראת שאול בבקר", I Samuel 15:12
    (see _gapped_quote). And a single word quoted in quotation marks just before
    the parenthesis, which occurs in one verse of Tanakh only, of the cited book,
    pinpoints that verse: Mechokekei Yehudah's ""תפאר" (דבר', כז ד)" is 24:20's "לא
    תפאר אחריך" (``quoted_word``).
    """
    index = _tanakh_skeleton_index()
    if index is None or target.index.title not in index.books:
        return True
    verse_words = [_skeleton_word(word) for word in _tanakh_ref_words(target.normal())]
    verse_text = " " + " ".join(verse_words) + " "
    near_after = after[:_AFTER_RUN_WORDS]
    sides = [(before, before, _skeleton_runs(index, verse_text, before, from_end=True)),
             (near_after, after, _skeleton_runs(index, verse_text, near_after, from_end=False))]
    next_quotation = after_ends and bool(before) and f" {_skeleton_word(before[-1])} " in verse_text
    if quoted_word and _quoted_word_contradicts(index, target, verse_text, quoted_word):
        return True
    for (words, wider, (found, supported)), (_other, _wider, (_found, other_supported)) in zip(sides, sides[::-1]):
        if words is near_after and (next_quotation or before_closed):
            continue
        if other_supported >= 2:
            continue
        window = {_skeleton_word(word) for word in words}
        own = sum(index.weight(word) for word in window & set(verse_words))

        def explains_better(verses, size):
            # Another book needs four words: shorter runs of it are prose or formulas
            # ("גם ידי", "וכן הוא אומר", "נערה בתולה" beside Deuteronomy's ketiv "נער").
            return any(sum(index.weight(word) for word in window & set(text.split())) > own
                       for normal, text in verses
                       if size >= 4 or normal.rpartition(" ")[0] == target.index.title)

        if (found and found not in verse_text and index.occurrences(found, 3) <= 3
                and not (supported >= 3 and supported >= len(found.split()) - 1)
                and not _quotes_cited_verse_apart(index, verse_text, wider, found)
                and explains_better(index.verses_with(found), len(found.split()))):
            return True
        # The same quotation with a few of the verse's words left out (see _gapped_quote).
        if supported < 3 and not _quotes_cited_verse_apart(index, verse_text, wider, ""):
            verses, size = _gapped_quote(index, verse_words, words, from_end=words is before)
            if verses and explains_better(verses, size):
                return True
    return False


# Verse words a writer may leave out between the words he quotes, in all:
# "וישכם שמואל בבקר" for "וישכם שמואל לקראת שאול בבקר".
_QUOTE_GAP = 3
# A quoted word this common is no evidence for the few verses holding it.
_GAPPED_KEY_LIMIT = 300


# One-letter prefixes a quoter adds or leaves out: "ההר בוער באש" for 5:20's "וההר
# בער באש", "שש מאות אלף" for Exodus 12:37's "כשש מאות אלף".
_QUOTED_PREFIXES = "ובכלמהש"


@functools.lru_cache(maxsize=4096)
def _quoted_word_forms(word):
    """The verse spellings a quoted skeleton word stands for.

    The word itself, with or without one prefix letter, and a "-ת" verb for the
    verse's plene "-תה" ("והחרמת" for "והחרמתה"). A skeleton of one letter ("היו"
    is "ה") stands only for itself.
    """
    forms = {word}
    if len(word) >= 2:
        forms.update(prefix + word for prefix in _QUOTED_PREFIXES)
        if word[0] in _QUOTED_PREFIXES and len(word) >= 4:
            forms.add(word[1:])
    if len(word) >= 4 and word.endswith("ת"):
        forms.add(word + "ה")
    return frozenset(forms)


def _gapped_match(run, verse_words):
    """Whether ``run`` occurs in order in ``verse_words``, at most _QUOTE_GAP words left out in all."""
    run = [_quoted_word_forms(word) for word in run]
    for first, word in enumerate(verse_words):
        if word not in run[0]:
            continue
        at, skipped = first, 0
        for forms in run[1:]:
            # The nearest occurrence leaves out the fewest words for the rest.
            at_next = next((j for j in range(at + 1, min(len(verse_words), at + 2 + _QUOTE_GAP - skipped))
                            if verse_words[j] in forms), None)
            if at_next is None:
                break
            skipped += at_next - at - 1
            at = at_next
        else:
            return True
    return False


def _gapped_quote(index, verse_words, words, *, from_end):
    """(verses, size): the few verses that alone hold the side's touching words, a few left out.

    Three to six words touching the parenthesis, in order, with at most
    _QUOTE_GAP verse words left out between them (see _gapped_match), and not so
    in the cited verse (``verse_words``). Every such verse holds a form of the
    rarest of the first three words, so only the verses holding one are read. The longest such
    run is kept; it pinpoints only when at most three verses hold it.
    """
    skeleton = [_skeleton_word(word) for word in words][-6:] if from_end else \
        [_skeleton_word(word) for word in words][:6]
    if len(skeleton) < 3:
        return (), 0
    touching = skeleton[::-1] if from_end else skeleton
    # Prose is not a quotation: each of the first three words must be a word of Tanakh.
    occurrences = [sum(index.count(form) for form in _quoted_word_forms(word)) for word in touching[:3]]
    if not all(occurrences) or min(occurrences) > _GAPPED_KEY_LIMIT:
        return (), 0
    key = touching[occurrences.index(min(occurrences))]
    candidates = list({normal: (normal, text) for form in sorted(_quoted_word_forms(key)) if index.count(form)
                       for normal, text in index.verses_with_word(form)}.values())
    best, size = (), 0
    for length in range(3, len(touching) + 1):
        run = touching[:length][::-1] if from_end else touching[:length]
        if _gapped_match(run, verse_words):
            break  # the cited verse holds it: no contradiction from here on
        found = [(normal, text) for normal, text in candidates if _gapped_match(run, text.split())]
        if not found:
            break
        best, size = found, length
    return (tuple(best), size) if 0 < len(best) <= 3 else ((), 0)


# A single word in quotation marks just before the parenthesis: ""תפאר" (דבר', כז ד)".
_QUOTED_WORD_RE = re.compile(r'(?:^|[\s(\[,;:.])["״“”]([א-ת\u0591-\u05c7]+)["״“”]\s*$')


def _quoted_word_before(content, open_at):
    match = _QUOTED_WORD_RE.search(content[max(0, open_at - 80):open_at])
    return _NIQQUD_RE.sub("", match.group(1)) if match else None


def _quoted_word_contradicts(index, target, verse_text, word):
    """Whether a quoted word absent from the cited verse is found in one other verse of its book only.

    One verse may hold the word twice: "ותלחץ" is Numbers 22:25's alone.
    """
    word = _skeleton_word(word)
    if f" {word} " in verse_text or not 1 <= index.count(word) <= 3:
        return False
    verses = {normal for normal, _text in index.verses_with_word(word)}
    return len(verses) == 1 and next(iter(verses)).rpartition(" ")[0] == target.index.title


def _continued_attribution(content, open_at, target, names):
    """The attribution an "ובפסוק" right after another relative citation carries on.

    Gur Aryeh's "דרש"י כתב בפסוק (לעיל יט, כב) "וגם הכהנים ..." ובפסוק (לעיל כד, ה) "וישלח
    את נערי"": between the two parentheses stand only the first one's quotation and the
    continuing locator (_CONTINUATION_LOCATORS); the clause before the first is read.
    """
    close = max(content.rfind(")", 0, open_at), content.rfind("]", 0, open_at))
    opening = max(content.rfind("(", 0, close), content.rfind("[", 0, close)) if close > 0 else -1
    if opening < 0:
        return None
    # The first citation must stand right after its own locator ("כתב בפסוק (...)"): then no
    # quotation precedes it, and its clause is read as it was for it.
    lead = _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", content[max(0, opening - 40):opening]))).split()
    if not lead or lead[-1].strip("'.,:;\"") not in _QUOTE_LOCATORS:
        return None
    between = _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", content[close + 1:open_at])))
    match = re.fullmatch(r'\s*(?:"[^"]*"[\s,]*)?(\S+)\s*', between)
    address = " ".join(_NIQQUD_RE.sub("", _plain_quotes(content[opening + 1:close])).split())
    if (match is None or match.group(1).strip("'.,") not in _CONTINUATION_LOCATORS
            or not _TANAKH_RELATIVE_RE.fullmatch(address)):
        return None
    return _citation_attribution(content, opening, target, (), (), names, follow=False)


def _citation_attribution(content, open_at, target, before, after=(), names=None, *, follow=True,
                          close_end=None):
    """'other' / 'self' / 'promise' / 'promise-verse' when the clause before a citation hands it to a writer.

    'promise' is the writer's own explanation still to come ("כאשר אפרש בפ' ..."), which
    is at the verse even when it cannot be found; 'promise-verse' places it at the verse
    itself ("בפסוק"). A passive "שהתבאר"/"יתבאר" adds "-passive". None: nobody's. ``names`` receives the writers named
    in the clause. An "ובפסוק" continuing another citation is that one's
    (_continued_attribution). With ``close_end``, a promise right after the parenthesis
    that ends its clause is 'promise' too, when the clause before hands the citation to
    nobody (_promises_after).

    The words quoting ``target`` that touch the parenthesis are set aside first:
    "ובכל אשר אמרתי אליכם (למטה כג יג)" is the verse speaking. The clause ends at
    a bracket or a sentence mark; the last six of its words are read. After "וז"ל"
    the writer named before it is quoted verbatim, and his own verse citations
    are verses (Mechokekei Yehudah: "וכן פי' הרמב"ן וז"ל "וכן אמר ויתנו עליו פתיל
    תכלת ... (למטה לט לא)"). A bare "יאמר"/"ישאל" touching the parenthesis, with no
    quotation of the verse on either side, hands it to the commentator being
    explained ("וכן יאמר (דבר' ה ה) "אל תשית לב אל המלות""), and so does a bare
    "כתב" ("וכן כתב (דבר' ו ג) עה"פ "שמע ישראל""). A first-person word is
    the writer's own explanation only when nothing but a locating word ("אצל",
    "במלת") or the verse's words follow it: Ibn Ezra's "זהו שהזכרתי שתחלת ספר
    הברית, אתם ראיתם (למעלה כ יט)" cites the verse; "ובזה פירשנו הפסוק (שמ"א ג, ג)"
    names the verse itself.
    """
    found = _clause_attribution(content, open_at, target, before, after, names, follow=follow)
    if found is None and close_end is not None and _promises_after(content, open_at, close_end):
        return "promise-after"
    return found


def _clause_attribution(content, open_at, target, before, after=(), names=None, *, follow=True):
    """_citation_attribution from the clause before the parenthesis alone."""
    inherited = _continued_attribution(content, open_at, target, names) if follow else None
    if inherited is not None:
        return inherited
    prefix = content[max(0, open_at - 2000):open_at]
    if open_at > 2000 and ">" in prefix and ("<" not in prefix or prefix.index(">") < prefix.index("<")):
        prefix = prefix[prefix.index(">") + 1:]
    prefix = _QUOTE_HTML_TAG_RE.sub(" ", prefix)
    prefix = prefix[max(prefix.rfind(mark) for mark in "()[]") + 1:]
    prefix = re.split(r"[.:;?!]", _NIQQUD_RE.sub("", _plain_quotes(prefix)))[-1]
    tokens = prefix.split()
    while tokens and hebrew_quote_words(tokens[-1]) and all(
            word in _QUOTE_ELLIPSIS for word in hebrew_quote_words(tokens[-1])):
        tokens.pop()
    verse = [_skeleton_word(word) for word in _tanakh_ref_words(target.normal())]
    quoted = _adjoining_run([_skeleton_word(word) for word in before], verse, from_end=True)
    left = quoted
    while tokens and left > 0:
        left -= len(hebrew_quote_words(tokens.pop()))
    if quoted and tokens and tokens[-1].strip('.,:;"-–\'') in _EXAMPLE_LEADS | _REASON_LEADS:
        return None  # "וכן פי' רש"י ז"ל מלשון 'עקש ופתלתל' (דבר' לב ה)": the verse is the example
    # "כמו שכתב רש"י גבי ויולד את שם ואת חם ואת יפת (לעיל ה לב)": the verse's words, a few
    # spelled the writer's way, after a locator; the clause before the locator is read.
    walked = 0
    while walked < min(len(tokens), 10) and all(
            _skeleton_word(piece) in verse for piece in hebrew_quote_words(tokens[-1 - walked]) or ("-",)):
        walked += 1
    located = (walked < len(tokens) and walked + quoted >= 2
               and tokens[-1 - walked].strip('.,:;"-–\'') in _QUOTE_LOCATORS)
    if located:
        del tokens[len(tokens) - walked:]
    window = [token.strip('.,:;"-–') for token in tokens[-6:]]
    words = [token.strip("'") for token in window]
    opened = max((at for at, word in enumerate(words) if word in _QUOTE_OPENERS
                  or " ".join(words[at:at + 2]) in _QUOTE_OPENERS), default=-1)
    if opened >= 0:
        window, words = window[opened + 1:], words[opened + 1:]
    scripture = max((at for at, word in enumerate(words) if _SCRIPTURE_WORD_RE.fullmatch(word)), default=-1)
    named = [at for at, word in enumerate(words) if _ATTRIBUTION_NAME_RE.fullmatch(word)]
    named += [at for at in range(len(words)) if _ATTRIBUTION_PHRASE_RE.match(" ".join(words[at:at + 2]))]
    # Not when the verse's words adjoin the parenthesis: Gur Aryeh's "שתרגום של "בין קדש ובין
    # שור" (לעיל כ, א)" cites the verse that is translated.
    targum = [at for at in named if not quoted
              and (name := _ATTRIBUTION_NAME_RE.fullmatch(words[at])) and name["name"] in _TARGUM_NAMES]
    if names is not None:
        names.extend(" ".join(words[at:at + 2]) if _ATTRIBUTION_PHRASE_RE.match(" ".join(words[at:at + 2]))
                     else (_ATTRIBUTION_NAME_RE.fullmatch(words[at])["name"]
                           or _ATTRIBUTION_NAME_RE.fullmatch(words[at])["title"] or words[at]) for at in sorted(named))
    explained = [at for at, token in enumerate(window)
                 if _ATTRIBUTION_VERB_RE.fullmatch(token) or _ATTRIBUTION_VERB_RE.fullmatch(words[at])
                 or _ATTRIBUTION_ABBREVIATED_VERB_RE.fullmatch(token)
                 or _ATTRIBUTION_SAYING_RE.fullmatch(words[at])
                 or quoted < 2 and _ATTRIBUTION_SPEECH_RE.fullmatch(words[at])]
    attributed = [at for at, word in enumerate(words) if _ATTRIBUTION_WORD_RE.fullmatch(word)
                  or located and (_ATTRIBUTION_PROOF_RE.fullmatch(word)
                                  or _ATTRIBUTION_ABBREVIATED_RE.fullmatch(window[at]))]
    if named and explained:
        attributed.append(max(named + explained))
    attributed += targum
    if attributed and max(attributed) > scripture:
        if names is not None:
            # "פירש"י" names Rashi; a bare "פירש"/"כדפריש'" names the commentator explained.
            names.extend('רש"י' for at in attributed if re.search(r'ש"י$', words[at]))
        return "other"
    if (not quoted and words and _COMMENTATOR_SPEAKS_RE.fullmatch(words[-1])
            and _verse_quote_length(target, (), after) < 2):
        if names is not None:
            names.append("?")  # "וכן כתב (...)": whose words, and where, is not shown
        return "other"
    selves = [at for at, word in enumerate(words)
              if _SELF_EXPLANATION_RE.fullmatch(word) or _SELF_PASSIVE_RE.fullmatch(word)]
    promise = bool(selves) and bool(_SELF_PROMISE_RE.fullmatch(words[selves[-1]]))
    passive = "-passive" if selves and _SELF_PASSIVE_RE.fullmatch(words[selves[-1]]) else ""
    if not selves or selves[-1] < scripture:
        return None
    pieces = [piece for word in words[selves[-1] + 1:] for piece in hebrew_quote_words(word) or (word,)]
    named_section = 0
    # A promise may say what it will explain: "ועוד אפרש טעמו כי הוא "פן יפגענו" (למטה ה ג)".
    # It is shown at the verse only with its words' evidence (_explains), else the verse
    # stands, unless it names the verse itself as the place (_VERSE_LOCATORS).
    topic = 3 if promise else 0
    locator = None
    if passive and any(piece in _SECTION_LOCATORS for piece in pieces):
        return None
    for piece in pieces:
        if piece in _SELF_LOCATORS or _skeleton_word(piece) in verse:
            named_section = 2 if piece in _SECTION_LOCATORS else 0
            locator = piece if piece in _SELF_LOCATORS else locator
        elif named_section:
            named_section -= 1  # "וזה אפרש בפ' כי תשא ובפסוק מי יתן ..."
        elif topic:
            topic -= 1
        else:
            return None
    # A promise placed at the verse itself ("ועוד יתבאר בסוף המגילה בפסוק (להלן ט, ל)") is his
    # words there; "בפ'" may be the section around it ("כאשר אפרש בפ' ונפלינו", at 33:21).
    if promise and locator in _VERSE_LOCATORS:
        return "promise-verse" + passive
    return ("promise" if promise else "self") + passive


def _promises_after(content, open_at, close_end):
    """Whether the clause after the parenthesis is the writer's promise alone (_TRAILING_PROMISE_RE).

    Nothing may follow the verb in the clause: "ואבארנו בפרשת בהר" places it elsewhere, and
    "ואפרש עתה הטעם" explains it here. "כאשר"/"כמו ש" may lead it (_TRAILING_PROMISE_AS).
    """
    # A comma may part it from the parenthesis: Ibn Ezra's ""לא תקים לך מצבה" (דבר' טז כב),
    # ובגעתי אל מקומו אפרשנו".
    tail = _NIQQUD_RE.sub("", _plain_quotes(_sentence_tail(content, open_at, close_end))).lstrip(" ,")
    words = [word.strip(";'\"-–") for word in tail.split(",")[0].split()]
    words = [word for word in words if word]
    if words and words[0] in _TRAILING_PROMISE_PLACES:
        words = words[1:]
    elif len(words) > 3 and _TRAILING_PROMISE_REACH_RE.fullmatch(" ".join(words[:3])):
        words = words[3:]
    if len(words) == 2 and words[0] in _TRAILING_PROMISE_AS:
        # Ibn Ezra's "כי כמוהו שלם ישלם (למטה כב ב) כאשר אפרש"; "כמו" needs its "ש".
        if words[0].endswith("כמו"):
            words = [words[1][1:]] if words[1].startswith("ש") else words
        else:
            words = words[1:]
    return len(words) == 1 and bool(_TRAILING_PROMISE_RE.fullmatch(words[0]))


# The catalog's dependence tags of a Targum: Targum Sheni on Esther alone is "targum".
_TARGUM_DEPENDENCES = ("Targum", "targum")


@functools.lru_cache(maxsize=128)
def _commentaries_named(book: str) -> dict:
    """{Hebrew name: titles} of the commentaries and targumim on exactly this one book of Tanakh."""
    from sefaria.model import library, Term

    names = collections.defaultdict(set)
    for dependence in ("Commentary",) + _TARGUM_DEPENDENCES:
        for index in library.get_dependant_indices(book, dependence_type=dependence, full_records=True):
            if list(getattr(index, "base_text_titles", None) or ()) != [book]:
                continue
            collective = getattr(index, "collective_title", None)
            term = Term().load({"name": collective}) if collective else None
            for title in term.get_titles("he") if term else ():
                names[_alias_text(title)].add(index.title)
    return {name: tuple(sorted(titles)) for name, titles in names.items()}


def _verse_commentary(title, verse, ref_factory):
    """``title``'s commentary on the verse, when ``title`` comments on exactly the verse's book."""
    try:
        commentary = ref_factory(f"{title} {verse.sections[0]}:{verse.sections[1]}")
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return None
    if (list(getattr(commentary.index, "base_text_titles", None) or ()) != [verse.index.title]
            or list(commentary.sections) != list(verse.sections)):
        return None
    return commentary


def _commentary_quote_segment(commentary, words, verse, *, run, anchored=False, scripture=True):
    """The segment of a verse's commentary holding ``run`` consecutive ``words`` the verse does not hold.

    ``anchored``: only the first ``run`` words are tried. ``scripture=False``: nor any
    verse of Tanakh: Yahel Ohr's "כמו "אמרי לי" (למטה כ יג) ואמר פרעה לבני ישראל" pairs
    two verses, as Ibn Ezra on 20:13 does; the second is Exodus 14:3, not his words.
    """
    index = None if scripture else _tanakh_skeleton_index()
    if not scripture and index is None:
        return None  # Scripture cannot be told apart from his words
    skeleton = [_skeleton_word(word) for word in words]
    if len(skeleton) < run:
        return None
    verse_text = " " + " ".join(_skeleton_word(word) for word in _tanakh_ref_words(verse.normal())) + " "
    segments = [(segment, " " + " ".join(_skeleton_word(word) for word in _hebrew_ref_words(segment.normal())) + " ")
                for segment in commentary.all_segment_refs()]
    whole = None if scripture else _commentary_skeleton_text(commentary.index_node.full_title("en"))
    if not scripture and whole is None:
        return None
    for at in range(1 if anchored else len(skeleton) - run + 1):
        piece = " " + " ".join(skeleton[at:at + run]) + " "
        if (piece in verse_text or index is not None and index.occurrences(piece, 0)
                or not scripture and any(word in _QUOTE_ELLIPSIS for word in words[at:at + run])):
            continue  # the verse's words, which the commentary quotes as its heading
        held = [segment for segment, text in segments if piece in text]
        if held and (whole is None or whole.count(piece) <= sum(text.count(piece) for _segment, text in segments)):
            return held[0]  # (a phrase it uses elsewhere too, "אין מקרא יוצא מידי פשוטו", is not his words here)
    return None


def labeled_commentary_ref(label, verse, content, open_at, close_end, ref_factory):
    """A line under a heading naming a commentary on the cited book: that commentary's words.

    Aspaklaria's "<h4>רש"י</h4>" over "פקדו - לשון פקידה, כמו ותפקדנו לבקרים. (שמ"א יד יז)"
    is Rashi on I Samuel 14:17, and the same address under "<h4>רד"ק</h4>" is Radak's.
    Only an address closing the line is the heading's. Returns None when the
    heading names no commentary on that book (the verse stands); the commentary's
    segment when three consecutive words of the line, not the verse's own, are in
    it on that verse; else False: the line is the commentator's, and his words
    cannot be found, so it links nowhere.
    """
    if (ref_factory is None or len(getattr(verse, "sections", ())) != 2
            or re.sub(r"[\s.:;,]", "", _HTML_TAG_RE.sub("", content[close_end:]))):
        return None
    titles = _commentaries_named(verse.index.title).get(label, ())
    if not titles:
        return None
    words = hebrew_quote_words(content[max(0, open_at - 2000):open_at])[-60:]
    for title in titles:
        commentary = _verse_commentary(title, verse, ref_factory)
        found = commentary and _commentary_quote_segment(commentary, words, verse, run=3)
        if found:
            return found
    return False


@functools.lru_cache(maxsize=256)
def _sibling_commentaries(authors, collective, book):
    """Titles of the commentaries on exactly ``book`` by the same authors, or else of one collective title.

    Ibn Ezra's short commentary on Exodus ("Ibn Ezra HaKatzar") promises an explanation
    in his commentary on Deuteronomy: the author is the same, the collective title is not.
    """
    from sefaria.model import library

    indices = [index for index in library.get_dependant_indices(book, dependence_type="Commentary", full_records=True)
               if list(getattr(index, "base_text_titles", None) or ()) == [book]]
    if authors:
        return tuple(sorted(index.title for index in indices
                            if tuple(getattr(index, "authors", None) or ()) == authors))
    return tuple(sorted(index.title for index in indices
                        if collective and getattr(index, "collective_title", None) == collective))


@functools.lru_cache(maxsize=256)
def _collective_he_names(title):
    """The Hebrew names of a commentary's collective title: "רש"י" for Rashi on Genesis."""
    from sefaria.model import library, Term

    collective = getattr(library.get_index(title), "collective_title", None)
    term = Term().load({"name": collective}) if collective else None
    return frozenset(_alias_text(name) for name in (term.get_titles("he") if term else ()))


def _own_commentary_on(source_ref, verse, ref_factory):
    """The writer's own commentary on ``verse``: on his own book, or his commentary on another book."""
    index = getattr(source_ref, "index", None)
    if index is None or ref_factory is None or len(getattr(verse, "sections", ())) != 2:
        return None
    if verse.index.title in _base_titles(index, ref_factory):
        return _own_commentary_verse(source_ref, verse, ref_factory)
    titles = _sibling_commentaries(tuple(getattr(index, "authors", None) or ()),
                                   getattr(index, "collective_title", None), verse.index.title)
    own = _verse_commentary(titles[0], verse, ref_factory) if len(titles) == 1 else None
    return own if own is not None and target_has_text(own) else None


def _named_base_commentary(verse, names, source_ref, ref_factory):
    """The commentary a supercommentary explains, on ``verse``, when the clause names its writer.

    Siftei Chakhamim explains Rashi: "ושמא לזה כיוון רש"י באמרו (לעיל ו יב)" and "כמו שכתב
    רש"י גבי ..." send the reader to Rashi on that verse, and so does Gur Aryeh's "וכמו
    שפירש רש"י אצל "ועלית אתה ואהרן" (להלן יט, כד)" (see _explained_commentaries). The
    source must explain exactly one commentary on the verse's book, and every writer
    named must be that commentary's.
    """
    found = _explained_commentaries(verse, source_ref, ref_factory)
    if len(found) != 1:
        return None
    commentary = found[0]
    if not all(_alias_text(name) in _collective_he_names(commentary.index.title) for name in names):
        return None
    return commentary if target_has_text(commentary) else None


def _explained_titles(source_ref, book, ref_factory):
    """The titles of the works besides ``book`` that the source's index says it explains, on ``book``.

    The index lists them; on the source's own book it may leave one out: Sefaria lists Ibn
    Ezra on Genesis, Leviticus, Numbers and Deuteronomy for Mechokekei Yehudah, not Ibn
    Ezra on Exodus, which its Exodus explains alike (Yahel Ohr's "ואמר בפ' (למטה כג כא) כי
    שמי בקרבו, משל לעגול ..."). There the commentaries on the book with the collective
    title of one it lists are added.
    """
    index = getattr(source_ref, "index", None)
    titles = [title for title in getattr(index, "base_text_titles", None) or () if title != book]
    position = _tanakh_source_position(source_ref, ref_factory) if titles else None
    if position is None or position[0] != book:
        return titles
    collectives = []
    for title in titles:
        try:
            collective = getattr(ref_factory(title).index, "collective_title", None)
        except Exception as error:
            if not _is_catalog_miss(error):
                raise
            continue
        if collective and collective not in collectives:
            collectives.append(collective)
    for collective in collectives:
        titles += [title for title in _sibling_commentaries((), collective, book) if title not in titles]
    return titles


def _base_commentaries_on(verse, source_ref, ref_factory):
    """The commentaries on ``verse`` that the source explains by its index (_explained_titles)."""
    index = getattr(source_ref, "index", None)
    if index is None or ref_factory is None or len(getattr(verse, "sections", ())) != 2:
        return []
    return [commentary for title in _explained_titles(source_ref, verse.index.title, ref_factory)
            for commentary in (_verse_commentary(title, verse, ref_factory),) if commentary is not None]


# Supercommentaries whose Sefaria index lists only the verse's book, by collective title,
# with the collective title of the commentary they explain: Maharal's Gur Aryeh is on Rashi.
_EXPLAINED_COLLECTIVES = {"Gur Aryeh": "Rashi"}


def _explained_commentaries(verse, source_ref, ref_factory):
    """The commentaries on ``verse`` that the source explains.

    The source's index names them (Siftei Chakhamim: Rashi), or _EXPLAINED_COLLECTIVES
    does where the index lists only the verse's book (Gur Aryeh).
    """
    found = _base_commentaries_on(verse, source_ref, ref_factory)
    collective = _EXPLAINED_COLLECTIVES.get(getattr(getattr(source_ref, "index", None), "collective_title", None))
    if not found and collective is not None and len(getattr(verse, "sections", ())) == 2:
        titles = _sibling_commentaries((), collective, verse.index.title)
        found = [commentary for commentary in (_verse_commentary(title, verse, ref_factory) for title in titles)
                 if commentary is not None]
    return found


def _explained_commentary(verse, source_ref, ref_factory):
    """The one commentary on ``verse`` that the source explains (_explained_commentaries), or None."""
    found = _explained_commentaries(verse, source_ref, ref_factory)
    return found[0] if len(found) == 1 and target_has_text(found[0]) else None


# Evidence that a commentary on a verse holds the explanation a citation sends the reader
# to: its own words (not the verse it quotes as a heading) share the words around the
# citation more than the commentary on all but this share of the book's verses do.
_EVIDENCE_RANK = 0.05
_EVIDENCE_NEIGHBOUR = 3
_EVIDENCE_NEIGHBOURHOOD = 3
_EVIDENCE_BEFORE = 30
_EVIDENCE_AFTER = 10


def _commentary_body(segment):
    """A commentary segment without its heading: "<b>ונפלינו.</b> מגזרת ..." / "ונפלינו. מגזרת ..."."""
    text = segment.strip()
    if text.startswith("<b>"):
        return _QUOTE_HTML_TAG_RE.sub(" ", re.sub(r"<b>.*?</b>", " ", text, count=1, flags=re.S))
    plain = _QUOTE_HTML_TAG_RE.sub(" ", text)
    heading = re.match(r"\s*([^.]{0,80}?)\.\s", plain)
    return plain[heading.end():] if heading and len(heading.group(1).split()) <= 8 else plain


@functools.lru_cache(maxsize=32)
def _commentary_skeleton_text(title):
    """A whole commentary's words in skeleton spelling, " "-joined, or None when it cannot be read."""
    from sefaria.model import Ref

    try:
        ref = Ref(title)
        if getattr(ref.index_node, "sectionNames", None) is None and ref.index_node.has_default_child():
            ref = ref.default_child_ref()
        text = ref.text("he").text
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return None

    def strings(item):
        if isinstance(item, str):
            yield item
        elif isinstance(item, list):
            for inner in item:
                yield from strings(inner)

    return " " + " ".join(_skeleton_word(word) for piece in strings(text)
                          for word in hebrew_quote_words(_QUOTE_HTML_TAG_RE.sub(" ", piece))) + " "


@functools.lru_cache(maxsize=32)
def _commentary_units(title):
    """{(chapter, verse): skeletons of its words} of a commentary addressed by chapter and verse."""
    from sefaria.model import Ref

    try:
        ref = Ref(title)
        if getattr(ref.index_node, "sectionNames", None) is None and ref.index_node.has_default_child():
            # "Ibn Ezra on Genesis" opens the whole work; its body is the default node
            # after the introduction (Ibn Ezra on Isaiah, Ramban on every book alike).
            ref = ref.default_child_ref()
        if list(getattr(ref.index_node, "sectionNames", None) or ())[:2] != ["Chapter", "Verse"]:
            return {}
        chapters = ref.text("he").text
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return {}
    units = {}
    for chapter, verses in enumerate(chapters if isinstance(chapters, list) else (), 1):
        for verse, segments in enumerate(verses if isinstance(verses, list) else (), 1):
            segments = segments if isinstance(segments, list) else [segments]
            words = frozenset(_evidence_form(_skeleton_word(word)) for segment in segments
                              if isinstance(segment, str) for word in hebrew_quote_words(_commentary_body(segment)))
            if words:
                units[(chapter, verse)] = words
    return units


# Words that say nothing of what an explanation is about: particles, pronouns, the copula, as
# written (their skeletons are content words too: "אשור", "היום"). Ibn Ezra's "כאשר" stands in an
# eighth of his verses.
_FUNCTION_WORDS = frozenset("""
    אשר כאשר באשר לאשר מאשר שאשר ואשר וכאשר כמו וכמו כמוהו הוא היא הם הן הנה הנם והוא והיא והם והן
    והנה שהוא שהיא שהם שהן זאת זהו הזה הזאת הזו האלה אלה אלו וזה וזאת שזה מזה בזה לזה כזה כזאת
    ככה וככה וכך וכן לכן ולכן אכן ואל ועל ואת ועם וגם ורק ואך ואם אין ואין ויש ולא שלא ושלא וכי
    וכל בכל לכל מכל הכל עוד ועוד ואף ומה למה ולמה היה היו תהיה להיות והיה ואחר אחרי לפני לפי ולפי
    כמה ועד ומן אבל אלא ואלא בעבור ובעבור בעבר אותו אותה אותם להם להן בהם ממנו ממנה מהם
    כמוהו כמהו הזאת הזה הלא והלא שהיה שהיו אחר""".split())


def _says_nothing_of_topic(word):
    """Whether a word around a citation is a function word (_FUNCTION_WORDS) or the writer's
    promise or explanation itself ("אפרשנו", "ובמקומו", "ובגעתי", "שפירשתי")."""
    return (word in _FUNCTION_WORDS or word in _TRAILING_PROMISE_PLACES
            or word in ("מקומו", "מקומה") or _SELF_EXPLANATION_RE.fullmatch(word) is not None
            or _SELF_PASSIVE_RE.fullmatch(word) is not None
            or re.fullmatch(r"ו?(?:ב|כש)(?:געתי|הגיעי|אגיע|נגיע)", word) is not None)


def _evidence_form(skeleton):
    """A word's skeleton without a leading "ו" and article "ה", when three letters stay: "הבשר" is "בשר"."""
    for letter in "וה":
        if len(skeleton) > 3 and skeleton[0] == letter:
            skeleton = skeleton[1:]
    return skeleton


# An abbreviation: a quotation mark between letters ("עיי"ש", "הקב"ה"), or a geresh
# closing a word of up to three letters ("פי'", "וכו'"); not a closing quotation mark.
_CONTEXT_ABBREVIATION_RE = re.compile(r"[א-ת][\"'״׳][א-ת]|^[^א-ת]*[א-ת]{1,3}['׳]")


def _context_words(text):
    """The words of ``text`` without abbreviations, each read before its marks are dropped."""
    words = []
    for token in _QUOTE_HTML_TAG_RE.sub(" ", text).replace("־", " ").split():
        if not _CONTEXT_ABBREVIATION_RE.search(_NIQQUD_RE.sub("", token)):
            words.extend(hebrew_quote_words(token))
    return words


def _citation_context_words(content, open_at, close_end, verse):
    """Skeletons of the words around a citation, without the verse's words touching it.

    The words are the sentence that introduces the parenthesis (at most thirty), the
    one it opens (see _sentence_tail; at most ten) and the line's bold heading, which
    names what the line explains (Gur Aryeh's "<b>והלא יפת הוא הגדול.</b> כמו שהוכיח
    ...", see _citation_heading); of three letters or more, without abbreviations and
    without other citations' addresses: what the writer says the explanation is about.
    A sentence that moves on ("ועתה לענין אחר.") says nothing of it, and neither do its
    function words nor the promise itself (_says_nothing_of_topic): "אשר הכינתי ...
    (דבר' לב ח) כאשר אפרש" holds no word of what is promised. Each word is read in its
    base form (_evidence_form): "הבשר" is "בשר".
    """
    before = _context_words(_sentence_prefix(content, open_at))[-_EVIDENCE_BEFORE:]
    after = _context_words(_sentence_tail(content, open_at, close_end))[:_EVIDENCE_AFTER]
    verse_words = [_divine_word(word) for word in _tanakh_ref_words(verse.normal())]
    before = before[:len(before) - _adjoining_run([_divine_word(w) for w in before], verse_words, from_end=True)]
    after = after[_adjoining_run([_divine_word(w) for w in after], verse_words, from_end=False):]
    before += _context_words(_citation_heading(content, open_at))
    return frozenset(_evidence_form(_skeleton_word(word)) for word in before + after
                     if len(word) >= 3 and not _says_nothing_of_topic(word))


@functools.lru_cache(maxsize=1024)
def _commentary_headings(normal):
    """Skeletons of the bold headings that open the segments of a commentary on a verse."""
    from sefaria.model import Ref

    try:
        text = Ref(normal).text("he").text
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return ()
    def strings(item):
        if isinstance(item, str):
            yield item
        elif isinstance(item, list):
            for inner in item:
                yield from strings(inner)

    headings = []
    for piece in strings(text):
        opened = re.match(r"\s*<b>(.*?)</b>", piece, re.S)
        if opened:
            words = hebrew_quote_words(_QUOTE_HTML_TAG_RE.sub(" ", opened.group(1)))
            headings.append(tuple(_skeleton_word(word) for word in words))
    return tuple(headings)


def _opens_with_quotation(commentary, context):
    """Whether the words of the verse touching the parenthesis, two or more, are a heading of
    ``commentary`` there (_commentary_headings), or it theirs: Ibn Ezra's "בהנחל עליון גוים
    (דבר' לב ח) כאשר אפרש" and his "<b>בהנחל עליון גוים.</b>" on Deuteronomy 32:8."""
    if context is None:
        return False
    content, open_at, _close_end, verse = context
    before = list(hebrew_quote_words(_sentence_prefix(content, open_at, from_bracket=True))[-10:])
    while before and before[-1] in _QUOTE_ELLIPSIS:
        before.pop()
    verse_words = [_divine_word(word) for word in _tanakh_ref_words(verse.normal())]
    run = _adjoining_run([_divine_word(word) for word in before], verse_words, from_end=True)
    if run < 2:
        return False
    quoted = " " + " ".join(_skeleton_word(word) for word in before[len(before) - run:]) + " "
    for heading in _commentary_headings(commentary.normal()):
        joined = " " + " ".join(heading) + " "
        if len(heading) >= 2 and joined in quoted or quoted in joined:
            return True
    return False


def _explains(commentary, source_ref, context):
    """Whether ``commentary`` on a verse holds what the words around the citation speak of.

    Ibn Ezra's "כאשר אפרש בפ' ונפלינו אני ועמך (למטה לג טז)", in a discussion of the
    stars, is not his grammatical note on 33:16 (the discussion is at 33:21); his "כאשר
    אפרש בפסוק "כי תקנה עבד עברי" (למטה כא ב)", on Abraham the Hebrew, is his words on
    21:2. Each shared word counts by its rarity in the commentary (log of verses per
    verse holding it); the cited verse must score above zero and be outscored by at most
    one in twenty of the book's other verses, the source's own verse aside, and by no
    verse within three of it in its chapter three times over.
    """
    if context is None:
        return False
    node = getattr(commentary, "index_node", None)
    units = _commentary_units(node.full_title("en")) if node is not None else {}
    unit = tuple(list(commentary.sections)[:2])
    words = _citation_context_words(*context)
    if unit not in units or not words:
        return False
    count = len(units)
    weights = {}
    for word in words:
        holding = sum(1 for held in units.values() if word in held)
        if holding:
            weights[word] = math.log(count / holding)

    def score(held):
        return sum(weight for word, weight in weights.items() if word in held)

    own = None
    source_node = getattr(source_ref, "index_node", None)
    if source_node is not None and source_node.full_title("en") == node.full_title("en"):
        own = tuple(list(source_ref.sections)[:2])
    mine = score(units[unit])
    if mine <= 0:
        return False
    scores = {key: score(held) for key, held in units.items() if key not in (unit, own)}
    # A verse nearby that holds it far better is where it is, under another numbering:
    # Mechokekei Yehudah's "שמלת חמד ... לשני טעמים (דבר' ה טז)" is Ibn Ezra on 5:18.
    if any(value >= _EVIDENCE_NEIGHBOUR * mine for (chapter, verse), value in scores.items()
           if chapter == unit[0] and abs(verse - unit[1]) <= _EVIDENCE_NEIGHBOURHOOD):
        return False
    return sum(1 for value in scores.values() if value >= mine) <= _EVIDENCE_RANK * count


def attributed_commentary_ref(attribution, names, verse, source_ref, ref_factory, *, own=True, context=None):
    """Where a citation handed to a writer sends the reader: a Ref; None for the verse; False for nowhere.

    ``context`` is (content, open, close end, verse) of the citation. His own
    explanation ('self') is his commentary on the verse. His promise of one
    ('promise', "כאשר אפרש בפסוק ...") is his commentary there only when it holds what
    the promise is about (_explains): otherwise the verse. Another writer's ('other')
    is the commentary the source explains when the clause names its writer (see
    _named_base_commentary); a bare verb ("כדפריש'", "שהוכיח") or a title ("הח'") is
    that commentary only when it holds what the clause is about. Anything else cannot
    be located and links nowhere.
    """
    if attribution is None:
        return None
    if attribution.endswith("-passive"):
        if _explains_commentaries(source_ref, ref_factory):
            return None  # whose explanation, or Scripture's own statement: the verse stands
        attribution = attribution[:-len("-passive")]
        if attribution == "self":
            # "כמו שהתבאר בפסוק" may still be Scripture's statement: without his words there, the verse.
            return _own_commentary_on(source_ref, verse, ref_factory) if own else None
    if attribution == "self":
        found = _own_commentary_on(source_ref, verse, ref_factory) if own else None
        return found if found is not None else False
    if attribution in ("promise", "promise-after"):
        found = _own_commentary_on(source_ref, verse, ref_factory) if own else None
        if found is None:
            return None
        if _explains(found, source_ref, context):
            return found
        # "בהנחל עליון גוים (דבר' לב ח) כאשר אפרש": he promises to explain the words he quotes,
        # and his commentary there opens with them.
        return found if attribution == "promise-after" and _opens_with_quotation(found, context) else None
    if attribution == "promise-verse":
        # "ועוד יתבאר ... בפסוק (להלן ט, ל)": his words at that verse, where they exist.
        return _own_commentary_on(source_ref, verse, ref_factory) if own else None
    if any(name not in _GENERIC_WRITERS for name in names):
        return _named_base_commentary(verse, names, source_ref, ref_factory) or False
    if names and set(names) <= _SUPERCOMMENTARY_TITLES and not _explains_commentaries(source_ref, ref_factory):
        return None  # "שכתב הרב": some rabbi, and the verse stands as before
    found = _explained_commentary(verse, source_ref, ref_factory)
    if found is not None and _explains(found, source_ref, context):
        return found
    # His words quoted beside the address are the strongest evidence of all: Yahel Ohr's "וכ"כ
    # הח' ז"ל (דבר' כב ח) וסיים וז"ל "ומלות רבות ..."" is Ibn Ezra on Deuteronomy 22:8:3.
    quoted = base_commentary_quote_ref(verse, *context[:3], source_ref, ref_factory) if context else None
    return quoted if quoted is not None else False


def _explains_commentaries(source_ref, ref_factory):
    """Whether the source is a supercommentary: its index lists a base text that is not
    a book of Tanakh (Siftei Chakhamim: Rashi), or _EXPLAINED_COLLECTIVES names one."""
    index = getattr(source_ref, "index", None)
    if index is None or getattr(index, "collective_title", None) in _EXPLAINED_COLLECTIVES:
        return index is not None
    for title in getattr(index, "base_text_titles", None) or ():
        try:
            base = ref_factory(title).index
        except Exception as error:
            if not _is_catalog_miss(error):
                raise
            continue
        if not _is_tanakh_book(base):
            return True
    return False


_SEE_ALSO_RE = re.compile(r"ו?(?:עיין|עיי|עי|ע|ראה|רא)")


def base_commentary_quote_ref(verse, content, open_at, close_end, source_ref, ref_factory):
    """The commentary a supercommentary explains, when the words beside the citation quote it there.

    Mechokekei Yehudah explains Ibn Ezra: its "וכן (דבר' יד כב) יאמר "ודע אם תחל ממעל
    הנה האחד ראש"" quotes Ibn Ezra on Deuteronomy 14:22, not the verse. Four
    consecutive words of the sentence holding the parenthesis (_sentence_prefix,
    _sentence_tail), not the verse's own, must be in a work the source comments on
    (_explained_titles), on the cited verse. Three words of the verse touching the
    parenthesis show that the verse itself is cited, unless the commentary's words
    go on right after them: Yahel Ohr's "ואמר בפ' (למטה כג כא) כי שמי בקרבו, משל
    לעגול שהנקודה ..." quotes Ibn Ezra, who quotes the verse and explains it.
    """
    if ref_factory is None or len(getattr(verse, "sections", ())) != 2:
        return None
    titles = _explained_titles(source_ref, verse.index.title, ref_factory)
    if not titles:
        return None
    before = list(hebrew_quote_words(_sentence_prefix(content, open_at, from_bracket=True))[-10:])
    while before and before[-1] in _QUOTE_ELLIPSIS:
        before.pop()  # "ויהי כאשר התעו וגו' (לעיל כ יג)": the verse's words touch the parenthesis
    after = hebrew_quote_words(_sentence_tail(content, open_at, close_end))[:12]
    # "והוא כנעני (דבר' יא ל) ועיין שם בפי' הח' ז"ל שכתב על 'אלוני מורה' ...": what
    # follows "see" is another reference, and the citation is the verse's.
    cut = next((at for at, word in enumerate(after) if _SEE_ALSO_RE.fullmatch(word)), len(after))
    after = after[:cut]
    verse_words = [_divine_word(word) for word in _tanakh_ref_words(verse.normal())]
    quoted_before = _adjoining_run([_divine_word(word) for word in before], verse_words, from_end=True)
    quoted_after = _adjoining_run([_divine_word(word) for word in after], verse_words, from_end=False)
    lead = before[len(before) - quoted_before - 1] if len(before) > quoted_before else ""
    if quoted_before >= 3 or _SCRIPTURE_WORD_RE.fullmatch(lead):
        # "כאשר צוך ד' אלהיך" (דבר' ד כג) ושם פי' הח' ז"ל ...", "כדכתיב (...)": the verse is cited.
        return None
    if quoted_after >= 3:
        # The commentator quoting the verse after the address: his words must follow at once.
        searches, anchored = [after[quoted_after:]], True
    else:
        searches, anchored = [before, after], False
    for title in titles:
        commentary = _verse_commentary(title, verse, ref_factory)
        if commentary is None:
            continue
        for words in searches:
            found = _commentary_quote_segment(commentary, words, verse, run=4, anchored=anchored, scripture=False)
            if found is not None:
                return found
    return None


# Targum Jonathan by his initials (Jonathan ben Uziel), alone or fused with "ת'": "ת"י", "יב"ע",
# "יוב"ע", "ותיוב"ע", "בתיב"ע", "וכתיב"ע" (_JONATHAN_TARGUM_RE); "יונתן" only right after a Targum
# word ("תרגום יונתן"), since a lone "יונתן" is Saul's son. No "כ"/"ד" before "ת"י" ("בכת"י" is a
# manuscript).
_JONATHAN_TARGUM_RE = re.compile(r"""[ושהבל]{0,2}ת"י|[ושהבלכד]{0,3}ת?"?יו?ב"ע""")
_JONATHAN_NAMES = frozenset({"יונתן"})
# The Jerusalem Targum, which spans several books and is not linked (_targum_titles).
_JERUSALEM_TARGUM_NAMES = frozenset({"ירושלמי", "הירושלמי", "ירושלמית", "ירוש'"})
# "תרגום שני": Targum Sheni on Esther (_is_second_targum), not the Targum printed beside the verse.
_SECOND_TARGUM_NAMES = frozenset({"שני", "השני"})
# A word naming a Targum beside a citation (niqqud and quotation marks plain): "שת'", "הת"א",
# "מתרגם", "מתורגם", "תרגומו", "אונקלוס", "אונקלס", or Jonathan's initials. A bare "ת'" is also
# four hundred ("ת' איש"): it counts only before a quotation or "ע"פ" (_BARE_TARGUM_FOLLOWERS). No
# "כ"/"ד" before "ת'" ("דכת'" is "דכתיב").
_TARGUM_SIGNAL_RE = re.compile(
    r"""(?:ו?ש|ה)ת'|[ושהבל]{0,2}ת"א|ה?מת'|[ושהבלכד]{0,3}(?:תרגם|תירגם|תרגמו|תרגומו|תרגומא|תרגום"""
    r"""|תרגומים|תרגמינן|מתרגם|מתרגמינן|מתרגמין|מתרגמים|מתורגם|מתורגמים|תורגם|יתורגם|אונקלוס|אונקלס"""
    r"""|אנקלוס)|""" + _JONATHAN_TARGUM_RE.pattern)
_BARE_TARGUM_RE = re.compile(r"ו?ת'")
_BARE_TARGUM_FOLLOWERS = frozenset({'ע"פ', "על", "בפסוק"})
# What may stand between a Targum's name and the address it names: "תרגום של "בין קדש ובין שור" (...)".
_TARGUM_ADDRESS_LINKS = frozenset({"של", "על", 'ע"פ', "בפסוק"})
# The names that make a Targum the work at the address: not a bare "ת'" (four hundred), nor "יש
# מתרגמים", "המתורגם" (any translation).
_TARGUM_ADDRESS_NAME_RE = re.compile(
    r"""(?:ו?ש|ה)ת'|[ושהבל]{0,2}ת"א|ה?מת'|[ושהבלכד]{0,3}(?:תרגם|תירגם|תרגמו|תרגומו|תרגומא|תרגום|תרגמינן"""
    r"""|מתרגם|מתרגמינן|אונקלוס|אונקלס|אנקלוס)|""" + _JONATHAN_TARGUM_RE.pattern)
# A name saying which Targum: Onkelos ("ת"א", "אונקלוס"); Jonathan and the Jerusalem Targum are
# _JONATHAN_TARGUM_RE, or _JONATHAN_NAMES / _JERUSALEM_TARGUM_NAMES after a Targum word.
_ONKELOS_NAME_RE = re.compile(r"""[ושהבל]{0,2}ת"א|[ושהבלכד]{0,3}(?:אונקלוס|אונקלס|אנקלוס)""")
# A single Aramaic word proves its Targum only when Hebrew Tanakh holds it this rarely, unless the
# writer quotes it as the Targum's (_explicit_targum_words).
_TARGUM_WORD_TANAKH_MAX = 3
# A letter the writer may add to, or drop from, the Targum's word he quotes: "ת' מדינחא" for
# Onkelos's "למדינחא".
_TARGUM_PREFIX_LETTERS = "ובדהכלמש"


@functools.lru_cache(maxsize=64)
def _targum_titles(book):
    """The Targumim on exactly ``book``: Onkelos Genesis and Targum Jonathan on Genesis, not Targum Neofiti.

    The catalog tags Targum Sheni on Esther "targum", every other Targum "Targum"
    (_TARGUM_DEPENDENCES).
    """
    from sefaria.model import library

    return tuple(dict.fromkeys(
        index.title for dependence in _TARGUM_DEPENDENCES
        for index in library.get_dependant_indices(book, dependence_type=dependence, full_records=True)
        if list(getattr(index, "base_text_titles", None) or ()) == [book]))


def _is_second_targum(title):
    """Whether ``title`` is a second Targum on its book (Targum Sheni on Esther): chosen when named, or
    when it alone holds the most words quoted, never on a tie (targum_quote_ref)."""
    return title.startswith("Targum Sheni ")


@functools.lru_cache(maxsize=1024)
def _targum_words(normal):
    """A Targum verse's words; a tag inside a word ("<b>וְ</b>דַיְנִין") does not split it."""
    from sefaria.model import Ref

    return hebrew_quote_words(_QUOTE_HTML_TAG_RE.sub("", Ref(normal).text("he").as_string()))


def _targum_texts(verse, ref_factory):
    """{title: (Ref, skeleton text, words)} of the Targumim on exactly the verse's book, at the verse."""
    found = {}
    try:
        titles = _targum_titles(verse.index.title)
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return found
    for title in titles:
        try:
            targum = ref_factory(f"{title} {verse.sections[0]}:{verse.sections[1]}")
        except Exception as error:
            if not _is_catalog_miss(error):
                raise
            continue
        if (targum.index.title != title or list(targum.sections) != list(verse.sections)
                or list(targum.toSections) != list(verse.sections)):
            continue
        words = _targum_words(targum.normal())
        if words:
            found[title] = (targum, " " + " ".join(_skeleton_word(word) for word in words) + " ", frozenset(words))
    return found


def _prefixed_in(word, words):
    """Whether ``word`` is one of ``words``, or one with a letter of _TARGUM_PREFIX_LETTERS added or dropped."""
    return (word in words or any(letter + word in words for letter in _TARGUM_PREFIX_LETTERS)
            or len(word) > 3 and word[0] in _TARGUM_PREFIX_LETTERS and word[1:] in words)


def _quotes_targum(words, text, verse_words, index, *, single, touching_end=None):
    """Whether ``words`` hold a run of a Targum's ``text`` that Hebrew Tanakh does not.

    Two words or more: the run is nowhere in Hebrew Tanakh and holds a word the verse
    lacks ("יתפרק חושנא", "לית בר"). One word, when ``single``: not the verse's, of three
    letters or more, and in Hebrew Tanakh at most _TARGUM_WORD_TANAKH_MAX times
    ("ודיינין"); a prefix letter may differ (_prefixed_in: "מדינחא" for "למדינחא").
    ``touching_end``: the run must touch the parenthesis on that side, and
    hold a word of three letters or more that Hebrew Tanakh never has ("טפשא"): a verse
    quoted in the writer's spelling may match a Targum's (Siftei Chakhamim's "ומקצת אחיו"
    for "ומקצה אחיו" is Targum Jonathan's, its abbreviated "והי' אם" Onkelos's "ויהי אם").
    """
    skeleton = [_skeleton_word(word) for word in words]
    text_words = None
    for size in range(min(4, len(skeleton)), 0, -1):
        for at in range(len(skeleton) - size + 1):
            if touching_end == "end" and at + size != len(skeleton) or touching_end == "start" and at:
                continue
            run = skeleton[at:at + size]
            if size == 1:
                if not single or len(run[0]) < 3 or index.count(run[0]) > _TARGUM_WORD_TANAKH_MAX:
                    continue
                text_words = set(text.split()) if text_words is None else text_words
                if _prefixed_in(run[0], text_words) and not _prefixed_in(run[0], verse_words):
                    return True
                continue
            joined = " " + " ".join(run) + " "
            if joined not in text or all(word in verse_words for word in run):
                continue
            if not index.occurrences(joined, 0) and (touching_end is None or any(
                    len(word) >= 3 and not index.count(word) for word in run)):
                return True
    return False


def _names_targum_word(word, words, text, verse_plain, verse_words):
    """Whether a word the writer quotes as the Targum's is the Targum's, there, and not the verse's.

    Its spelling decides first: Karnei Ohr's "תרגם עפ"י הפשוט "ושלחו"" is Onkelos's
    "ושלחו", not the verse's "וישלחו", though their skeletons are one. However often
    Hebrew Tanakh holds it ("בתרגום "חלף""), a prefix letter may differ (_prefixed_in).
    """
    if len(word) < 3:
        return False
    if _prefixed_in(word, words) and not _prefixed_in(word, verse_plain):
        return True
    skeleton = _skeleton_word(word)
    return (len(skeleton) >= 3 and _prefixed_in(skeleton, set(text.split()))
            and not _prefixed_in(skeleton, verse_words))


def _targum_named(tokens):
    """For each token (stripped of punctuation), whether it names a Targum (_TARGUM_SIGNAL_RE, or a bare
    "ת'" before a quotation or one of _BARE_TARGUM_FOLLOWERS)."""
    words = [token.strip('"') for token in tokens]
    return [_TARGUM_SIGNAL_RE.fullmatch(word) is not None
            or _BARE_TARGUM_RE.fullmatch(word) is not None and at + 1 < len(tokens)
            and (tokens[at + 1].startswith('"') or tokens[at + 1] in _BARE_TARGUM_FOLLOWERS)
            for at, word in enumerate(words)]


def _explicit_targum_words(tokens, named):
    """The first word of each quotation among the three words after a Targum's name, in the
    first four words after the address (``tokens``).

    "(שמ"ב יז כה) בתרגום "חלף"", "(למטה כד נט) תרגם עפ"י הפשוט "ושלחו"": the writer gives
    these as that verse's Targum's words (_names_targum_word); so is the word right after
    "שלו" (Divrei David's "בלתי היום (לעיל כ"א כ"ו) ותרגום שלו אלהין"). A name before
    the address may govern another verse ("ת"א "ואמר" ... כמו "ויאמר אבי" (...)").
    """
    found = []
    for at, naming in enumerate(named[:4]):
        if naming:
            for token in tokens[at + 1:at + 4]:
                if token.startswith('"'):
                    found.extend(hebrew_quote_words(token)[:1])
            if tokens[at + 1:at + 2] in (["שלו"], ["שלה"]) and at + 2 < len(tokens):
                found.extend(hebrew_quote_words(tokens[at + 2])[:1])
    return found


def _targum_named_at(content, open_at):
    """The words right before the parenthesis that name a Targum as the work at its address, or ().

    Gur Aryeh's "שתרגום של "בין קדש ובין שור" (לעיל כ, א)", Netinah LaGer's "ת' ע"פ "בגוי
    נבל" (לקמן פסוק כ"א)", "וכן תרגם אונקלוס (דבר' כו יג)": a Targum's name, then at most
    one of _TARGUM_ADDRESS_LINKS and one quotation of the verse it translates. A bare
    "ת'" (four hundred: "היו עמו ת' "איש עמו" (...)") and the general "מתרגמים",
    "המתורגם" do not count (_TARGUM_ADDRESS_NAME_RE).
    """
    text = _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", content[max(0, open_at - 300):open_at])))
    quoted = re.search(r'"[^"()\[\]]{1,120}"\s*$', text)
    tokens = (text[:quoted.start()] if quoted else text).split()
    if tokens and tokens[-1] in _TARGUM_ADDRESS_LINKS:
        tokens.pop()
    names = []
    while tokens and (tokens[-1] in _JONATHAN_NAMES or tokens[-1] in _JERUSALEM_TARGUM_NAMES
                      or tokens[-1] in _SECOND_TARGUM_NAMES
                      or tokens[-1] in ("בן", "עוזיאל") or _TARGUM_SIGNAL_RE.fullmatch(tokens[-1])):
        names.append(tokens.pop())
    if not any(_TARGUM_ADDRESS_NAME_RE.fullmatch(name) for name in names):
        return ()
    return tuple(reversed(names))


# "ובמקרא כתוב "בין קדש ובין ברד" (לעיל טז, יד)": Scripture's words, set against the Targum's
# before them. Not "כתוב"/"שנאמר" alone: "ותרגם על מה שכתוב "..." (...)" is the Targum's.
_SCRIPTURE_CONTRAST_RE = re.compile(r"ו?ב(?:מקרא|קרא|כתוב)")


def _after_scripture_contrast(text, *, scripture=False):
    """``text`` after its last word setting Scripture against the Targum (_SCRIPTURE_CONTRAST_RE), else all.

    ``scripture``: also after the clause break before a word introducing Scripture
    (_SCRIPTURE_WORD_RE), as for the Targum's words: "תרגומו "בין רקם ובין חגרא", ובאחד
    מהם כתיב (ר' לעיל כ, א)" cites the verse, while "ות"א "ונטל מתמן" על מה שכתוב (...)"
    and "... על מה שקרא לבאר" are the Targum's rendering of it.
    """
    tokens = text.split()
    for at in range(len(tokens) - 1, -1, -1):
        word = _NIQQUD_RE.sub("", tokens[at]).strip(".,:;!?-–'\"")
        if _SCRIPTURE_CONTRAST_RE.fullmatch(word):
            return " ".join(tokens[at + 1:])
        if scripture and _SCRIPTURE_WORD_RE.fullmatch(word):
            for brk in range(at - 1, -1, -1):
                if tokens[brk].rstrip("\"'״׳").endswith((",", ";")):
                    return " ".join(tokens[brk + 1:])
            scripture = False
    return text


_LISTED_QUOTE_RE = re.compile(
    r'\s*(?:(?:ו|וכן)\s+)?(?:(?P<name>[^\s"()\[\]]+)\s+(?:של|על)\s+)?"[^"()\[\]]{1,120}"\s*(?=[(\[])')
# "בשניהם 'בין חגר ובין רקם'": the words after the second address are both addresses' (_listed_tail).
_SHARED_BY_BOTH_RE = re.compile(r"ו?[בל]?(?:שניהם|שתיהם|שניהן|שתיהן)")


def _targum_designated(tokens, named, split):
    """'onkelos' / 'jonathan' / 'jerusalem' / 'second' / None: which Targum the name nearest the parenthesis says.

    ``tokens`` are the words before the parenthesis (the first ``split``) and after it;
    ``named`` marks the words naming a Targum. A name says which Targum when it is
    Onkelos's or Jonathan's own ("ת"א", "אונקלוס", "תיוב"ע"), or a Targum word
    followed by "יונתן", "ירושלמי" or "שני". "ותרגום ירושלמי מפרש בענין אחר, אבל ת"א "ונטל
    מתמן אברהם" (לעיל כ, א)" is Onkelos's; "ובתרגום יונתן ... (...) מתרגם ודיינין" Jonathan's;
    "ויאמר ממוכן (להלן פסוק טז) בתרגום שני "ואמר ממוכן דהוא דניאל"" Targum Sheni's.
    """
    found = []
    for at, word in enumerate(tokens):
        word = word.strip('"')
        following = tokens[at + 1].strip('"') if at + 1 < len(tokens) else ""
        if _ONKELOS_NAME_RE.fullmatch(word):
            kind = "onkelos"
        elif _JONATHAN_TARGUM_RE.fullmatch(word) or named[at] and following in _JONATHAN_NAMES:
            kind = "jonathan"
        elif named[at] and following in _JERUSALEM_TARGUM_NAMES:
            kind = "jerusalem"
        elif named[at] and following in _SECOND_TARGUM_NAMES:
            kind = "second"
        else:
            continue
        found.append((split - at if at < split else at - split + 1, kind))
    return min(found)[1] if found else None


def _listed_tail(content, close_end):
    """(words, tokens) of the sentence after the next parenthesis, when only a quotation stands between.

    Only what the writer gives to both: Netinah LaGer's ""ויכל לדבר אתו" (לעיל י"ז כ"ב)
    "כאשר כלה לדבר" (שם י"ח ל"ג) ח' "ושיצי למללא, כד שיצי למללא"" lists two verses,
    then their Targumim in order, and the first gets the first ("ושיצי למללא"), as from
    two quotations in a row ("ושיצי למללא" ו"כד שיצי למללא"); Gur Aryeh's two "תרגום של
    "..." (...)" go on "בשניהם" (_SHARED_BY_BOTH_RE, among the first three words: "ת"א
    בשניהם"), and the first gets all. One quotation is the second address's alone: in "במקרא כתוב "בין
    קדש ובין שור" (לעיל כ, א) ותרגום של "בין קדש ובין ברד" (לעיל טז, יד) תרגומו "בין
    רקם ובין חגרא"" the first is the verse. Else ((), ()).
    """
    tail = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", content[close_end:close_end + 400]))
    listed = _LISTED_QUOTE_RE.match(" " + tail)
    if listed is None or listed["name"] is not None and not _TARGUM_SIGNAL_RE.fullmatch(
            _NIQQUD_RE.sub("", listed["name"])):
        return (), ()
    address = re.match(r"[(\[][^()\[\]]{1,40}[)\]]", tail[listed.end() - 1:])
    if address is None:
        return (), ()
    rest = tail[listed.end() - 1 + address.end():]
    stop = re.search(r"[.:?!()\[\]]", rest)
    rest = rest[:stop.start()] if stop else rest
    opening = [word.strip(".,:;!?-–'\"") for word in _NIQQUD_RE.sub("", rest).split()[:3]]
    if not any(_SHARED_BY_BOTH_RE.fullmatch(word) for word in opening):
        quotes = list(re.finditer(r'"([^"]{1,200})"', rest))
        pieces = quotes[0][1].split(",") if quotes else ()
        if len(pieces) >= 2:
            rest = rest[:quotes[0].start()] + '"' + pieces[0] + '"'
        elif len(quotes) >= 2 and re.fullmatch(r"\s*(?:ו|וכן\s*)?", rest[quotes[0].end():quotes[1].start()]):
            rest = rest[:quotes[0].end()]  # "ושיצי למללא" ו"כד שיצי למללא": the first is the first's
        else:
            return (), ()
    return (list(hebrew_quote_words(rest)[:10]),
            [word.strip(".,:;!?-–()[]") for word in _NIQQUD_RE.sub("", rest).split()[:4]])


def targum_quote_ref(verse, content, open_at, close_end, ref_factory, *, address_proven=True):
    """The Targum on a cited verse, when the words beside the citation quote it there.

    Netinah LaGer's "צ"ע על הת"א שת' (לקמן כ"ג י"ד) "וקלי וכרמל, וקלי ופירוכן"" and
    Siftei Chakhamim's "ושפטו השני (להלן פסוק כו) מתרגם ודיינין" send the reader to
    Onkelos, not to the Hebrew verse. Evidence comes from the sentence holding the
    parenthesis (_sentence_prefix, _sentence_tail), ten words on each side, read
    against each Targum on exactly that book (_quotes_targum). When a word of the
    sentence names a Targum (_TARGUM_SIGNAL_RE), one rare word quoted (in quotation
    marks, or right after that word) is enough, and a quotation among the three words
    after the name is enough however common (_names_targum_word); otherwise
    two words touching the parenthesis are needed (Minei Targuma's "בגוי נבל (לקמן
    פסוק כ"א) בעמא טפשא"). Two addresses listed together share the words after the
    second (_listed_tail). A quotation of the Hebrew verse alone ("כמ"ש (לקמן פסוק
    י"ז) "ויסר מעלי רק את המות הזה"") proves nothing. A Targum named as the work at
    the address (_targum_named_at) is shown even without its words. The Targum the name
    nearest the parenthesis designates (_targum_designated: no Jerusalem Targum is
    linked); else, of several, the one holding more of the words quoted, else Onkelos;
    otherwise exactly one. While the address
    itself is still to be proven (``address_proven`` false), neither the name nor a
    common word counts: Aramaic "קדם" stands in the Targum of every "לפני ה'".
    """
    if ref_factory is None or len(getattr(verse, "sections", ())) != 2:
        return None
    index = _tanakh_skeleton_index()
    if index is None:
        return None
    # What the writer said before "ובמקרא כתוב" is not of this address (_after_scripture_contrast),
    # nor are the words before another address in the sentence (from_bracket), but its names are.
    prefix = _after_scripture_contrast(_sentence_prefix(content, open_at))
    own_prefix = _after_scripture_contrast(_sentence_prefix(content, open_at, from_bracket=True), scripture=True)
    lead = _NIQQUD_RE.sub("", _plain_quotes(prefix)).split()[-12:]
    tail = _NIQQUD_RE.sub("", _plain_quotes(_sentence_tail(content, open_at, close_end))).split()[:4]
    tokens = [word.strip(".,:;!?-–()[]") for word in lead + tail]
    named = _targum_named(tokens)
    bound = _targum_named_at(content, open_at) if address_proven else ()
    signal = any(named)
    designated = (bound and _targum_designated(list(bound), _targum_named(list(bound)), len(bound))
                  or _targum_designated(tokens, named, len(lead)))
    if designated == "jerusalem":
        return None  # the Jerusalem Targum is not linked; Onkelos's words are not his
    before = list(hebrew_quote_words(own_prefix)[-10:])
    after = list(hebrew_quote_words(_sentence_tail(content, open_at, close_end))[:10])
    # Words after a second address are not borrowed for one the writer gives to Scripture
    # ("במקרא כתוב "..." (...) ותרגום של "..." (...) ..."), whatever they list.
    own_text = _sentence_prefix(content, open_at, from_bracket=True)
    listed, listed_tokens = (_listed_tail(content, close_end) if _after_scripture_contrast(own_text) == own_text
                             else ((), ()))
    listed_signal = signal or any(_targum_named(listed_tokens))
    # One word proves a Targum only as a quotation of it: in quotation marks when the sentence
    # names a Targum, or right after the word naming it ("מתרגם ודיינין", Netinah LaGer's bare
    # "ת' מדינחא"), never in the prose ("שהיו דנין בכל עת"); a quotation given to the
    # address before ("ת"א "חגרא" (...) ... (לעיל טז, יד)") is that address's.
    singles = []
    sentence = [token.strip(".,:;!?-–()[]") for token in (
        _NIQQUD_RE.sub("", _plain_quotes(own_prefix)).split()[-10:]
        + _NIQQUD_RE.sub("", _plain_quotes(_sentence_tail(content, open_at, close_end))).split()[:10])]
    for at, token in enumerate(sentence):
        previous = sentence[at - 1].strip('"') if at else ""
        if (signal and token.startswith('"') or _TARGUM_SIGNAL_RE.fullmatch(previous)
                or _BARE_TARGUM_RE.fullmatch(previous)):
            singles.extend(hebrew_quote_words(token)[:1])
    after_tokens = [token.strip(".,:;!?-–()[]") for token in _NIQQUD_RE.sub(
        "", _plain_quotes(_sentence_tail(content, open_at, close_end))).split()[:10]]
    explicit = _explicit_targum_words(after_tokens, _targum_named(after_tokens)) if address_proven else []
    if not signal and not bound and not singles and not listed and not any(
            len(word) >= 3 and not index.count(word)
            for word in map(_skeleton_word, before[-4:] + after[:4])):
        return None  # no run touching the parenthesis could hold a word Hebrew Tanakh lacks
    verse_plain = set(_tanakh_ref_words(verse.normal()))
    verse_words = {_skeleton_word(word) for word in verse_plain}
    texts = _targum_texts(verse, ref_factory)
    quoting = []
    for title, (targum, text, words) in texts.items():
        if any(_quotes_targum(run, text, verse_words, index, single=False,
                              touching_end=None if signal else side)
               for run, side in ((before, "end"), (after, "start"))) or listed and _quotes_targum(
                listed, text, verse_words, index, single=False,
                touching_end=None if listed_signal else "start") or any(
                _quotes_targum([word], text, verse_words, index, single=True) for word in singles) or any(
                _names_targum_word(word, words, text, verse_plain, verse_words) for word in explicit):
            quoting.append(targum)
    if not quoting and bound:
        quoting = [targum for targum, _text, _words in texts.values()]
    if designated == "second" and not any(_is_second_targum(title) for title in texts):
        designated = None  # "ותרגם השני", "תרגום שני המקראות": the second verse, two verses
    if designated == "second":
        quoting = [targum for targum in quoting if _is_second_targum(targum.index.title)]
    elif designated is not None:
        quoting = [targum for targum in quoting
                   if targum.index.title.startswith("Onkelos ") == (designated == "onkelos")]
    if len(quoting) > 1:
        # The one holding more of the words quoted (Yahel Ohr's "לתרע בית דינא דבאתריה" is
        # Jonathan's), else Onkelos (Netinah LaGer's "ואמר אבא" is both's). The writer's
        # prose is no quotation ("לפני חכמי העיר" is not Jonathan's "חכימי").
        quoted, inside = [], False
        for token in sentence:
            inside = inside or token.startswith('"')
            if inside:
                quoted.extend(hebrew_quote_words(token))
            inside = inside and not (token.endswith('"') and len(token) > 1 and token != '"')
        evidence = {_skeleton_word(word) for word in quoted + list(listed) + singles + explicit}
        evidence = {word for word in evidence if len(word) >= 3 and not _prefixed_in(word, verse_words)}
        shares = {targum.index.title: sum(_prefixed_in(word, set(texts[targum.index.title][1].split()))
                                          for word in evidence) for targum in quoting}
        best = [targum for targum in quoting if shares[targum.index.title] == max(shares.values())]
        # A tie is Onkelos's; on a book without him, the Targum printed beside the verse, not
        # Targum Sheni ("בתרגום שלנו ... "ויאמר ממוכן", "הוא המן"" is Targum Esther's).
        quoting = best if len(best) == 1 else [
            targum for targum in best if targum.index.title.startswith("Onkelos ")] or [
            targum for targum in best if not _is_second_targum(targum.index.title)]
    if len(quoting) != 1 or not target_has_text(quoting[0]):
        return None
    return quoting[0]


# Works the recognizer may take into a citation before its parenthesis that Sefaria's
# catalog does not resolve by name alone ("ספרי" and "מכילתא" are several books).
_NON_SCRIPTURE_WORKS = frozenset({
    "ספרי", "מכילתא", "ספרא", "תורת כהנים", "מדרש", "המדרש", "מדרשו", "מדרשם", "גמרא", "הגמרא", "תלמוד",
    "התלמוד", "ירושלמי", "הירושלמי", "תוספתא", "התוספתא", "ברייתא", "הברייתא", "משנה", "המשנה", "זוהר",
    "הזוהר", "תרגום", "התרגום", "רבה", "תנחומא", "ילקוט", "פסיקתא", "הפסיקתא", "אגדה", "האגדה"})


def names_another_work(text, ref_factory):
    """Whether the words a recognized citation holds before its parenthesis name a work besides Scripture.

    Ramban's "אבל בתורת כהנים (להלן פסוק לז) שנינו" cites the Sifra on that verse: its
    address is not the verse's link (see relative_parenthesis_span). Each run of up to
    four words, with or without a prefix letter, is read as a title.
    """
    words = [word.strip(".,:;'\"") for word in _NIQQUD_RE.sub("", _plain_quotes(text)).split()]
    words = [word for word in words if word]
    for at in range(len(words)):
        for size in range(1, min(4, len(words) - at) + 1):
            run = " ".join(words[at:at + size])
            for name in [run, *_prefix_stripped_names(run)]:
                if name in _NON_SCRIPTURE_WORKS:
                    return True
                if ref_factory is None:
                    continue
                try:
                    index = ref_factory(name).index
                except (ValueError, IndexError, KeyError, AttributeError, TypeError):
                    continue  # free text the parser trips on names nothing
                except Exception as error:
                    if not _is_catalog_miss(error):
                        raise
                    continue
                if _top_category(index) != "Tanakh":
                    return True
    return False


def relative_parenthesis_span(content, start, end):
    """The address inside the one parenthesis a citation span ends in, when words precede it.

    The recognizer takes Ibn Ezra's "ועוד אפרשנו בפ' לא תבערו אש (למטה לה ג)" as one
    citation from "בפ'": the address is "למטה לה ג", and so is the link, unless the
    words before it name another work (names_another_work).
    """
    opening = max(content.rfind("(", start, end), content.rfind("[", start, end))
    if (opening <= start or content.count("(", start, end) + content.count("[", start, end) != 1
            or re.search(r"[)\]]", content[start:end]) or _TANAKH_RELATIVE_WORD_RE.search(content, start, opening)):
        return start, end
    inner = opening + 1 + (len(content[opening + 1:end]) - len(content[opening + 1:end].lstrip()))
    return (inner, end) if inner < end else (start, end)


def tanakh_relative_ref(rr, content, start, end, source_ref, ref_factory):
    """(Ref, direction, verse) of a relative verse citation in a commentary on Tanakh.

    Sefaria leaves "(למעלה יב טו)" unresolved (it reads למעלה as a name) and finds
    "(להלן כו, ה)" ambiguous between the base verse and the commentary itself, so
    both are dropped; the existing relative recovery is Bavli-only. The whole
    parenthesis must be one relative word and one address, and the target lies in
    the commentary's own Tanakh book on the stated side of the source line. The
    printed numbers alone never prove a verse: unlabeled ones ("יב טו", a single
    "טו", Ibn Ezra's "פ' יד") also need the words that adjoin the parenthesis to
    occur in that verse, in order (two words; three when the side cannot be
    checked or the reading is inferred). Only an explicit "פסוק" / "פרק ... פסוק"
    label stands alone, and only when the source verse proves the side and no
    writer is named just before it. A quotation that pinpoints another verse
    rejects the address (see _quote_contradicts). The cited verse is the
    target, except that the writer's own first-person reference ("כמו שפרשתי",
    "כאשר אמרנו") shows his commentary on that verse, which must then exist;
    another writer's explanation ("כמו שפירש רש"י") is never guessed.
    """
    if (source_ref is None or ref_factory is None or not _TANAKH_RELATIVE_WORD_RE.search(content, start, end)
            or any(has_raw_part_type(rr, kind) for kind in ("IBID", "DH"))):
        return None
    inner_start = start + (content[start:start + 1] in "([")
    inner_end = end - (content[end - 1:end] in ")]")
    window = max(0, inner_start - 24)
    opening = _TANAKH_PAREN_OPEN_RE.search(content[window:inner_start])
    closing = _TANAKH_PAREN_CLOSE_RE.match(content, inner_end)
    if opening is None or closing is None or inner_end <= inner_start:
        return None
    open_at = window + opening.start()
    if _CITATION_PAIRS[content[open_at]] != content[closing.end() - 1]:
        return None  # "(לעיל י"ג]" is not one bracket
    anchor = " ".join(_NIQQUD_RE.sub("", _plain_quotes(content[open_at + 1:inner_end])).split())
    match = _TANAKH_RELATIVE_RE.fullmatch(anchor)
    if match is None:
        return None
    position = _tanakh_source_position(source_ref, ref_factory)
    if position is None:
        return None
    book, source_chapter, source_verse = position
    side = _TANAKH_RELATIVE_SIDE[match["word"]]

    before, after, lead_words = _adjoining_words(content, open_at, closing.end())
    # As in exact_alias_ref: words after the sentence closes quote nothing of this citation.
    # Hoffmann's "שנה שנה (עיין לעיל פסוק מ). <a quotation of Genesis>" stays Leviticus 25:40.
    after = _sentence_words(content, open_at, closing.end(), after)
    after_ends = _ends_at_next_citation(content, closing.end(), after)
    before_closed = _closed_by_ellipsis(lead_words)
    writer_lead = any('"' in word or _WRITER_LEAD_RE.fullmatch(word.strip(".,:;'")) for word in lead_words)
    # "כמו שפרשתי (לעיל פסוק ג)": his explanation is cited, not a quotation, so the
    # words after it open the next clause (Ramban on Exodus 19:20) and prove nothing.
    self_touches = bool(_SELF_EXPLANATION_RE.fullmatch(_lead_word(lead_words)))
    quoted_word = _quoted_word_before(content, open_at)

    def accept(chapter, verse, *, printed, labeled):
        order = _relative_order(side, chapter, verse, source_chapter, source_verse)
        if order is False:
            return None  # decided by the numbers alone, before Sefaria is asked
        target = _tanakh_verse(book, chapter, verse, ref_factory)
        if target is None or not self_touches and _quote_contradicts(
                target, before, after, after_ends=after_ends, before_closed=before_closed,
                quoted_word=quoted_word):
            return None
        if labeled and order and source_verse is not None and not writer_lead:
            return target
        needed = 2 if printed and order else 3
        if _verse_quote_length(target, before, after) >= needed:
            return target
        # The verse's Targum quoted beside the address proves it as well (Netinah LaGer's
        # "ות"א בעמא טפשא (לקמן פסוק כ"א)").
        return target if printed and targum_quote_ref(target, content, open_at, closing.end(), ref_factory,
                                                      address_proven=False) else None

    if match["labeled_chapter"]:
        numbers = [_tanakh_number(match["labeled_chapter"]), _tanakh_number(match["labeled_verse"])]
        found = accept(*numbers, printed=True, labeled=True) if all(numbers) else None
    elif match["verse_only"]:
        number = _tanakh_number(match["verse_only"])
        found = (accept(source_chapter, number, printed=True, labeled=True)
                 if number and source_chapter is not None else None)
    elif match["chapter"]:
        numbers = [_tanakh_number(match["chapter"]), _tanakh_number(match["verse"])]
        found = accept(*numbers, printed=True, labeled=False) if all(numbers) else None
    else:
        # A lone number is a verse of this chapter for some writers and a chapter
        # for others (Metzudot); "פ'" is either, and Metzudat Zion's "(לקמן פ״ט)" is
        # Psalm 89 or "פרק ט". Exactly one reading may prove itself.
        token = match["pe"] or match["single"]
        number = _tanakh_number(token)
        chapters = [number] if number else _section_marked_numbers(token)
        if not chapters:
            return None
        readings = {}
        if source_chapter is not None:
            target = accept(source_chapter, chapters[0], printed=False, labeled=False)
            if target is not None:
                readings[target.normal()] = target
        for chapter in chapters if max(len(before), len(after)) >= 3 else ():
            if source_chapter is not None and (
                    chapter > source_chapter if side == "above" else chapter < source_chapter):
                continue  # the whole chapter lies on the other side of the source
            quoted = [segment for segment in _quoted_chapter_verses(book, chapter, before, after, ref_factory)
                      if _relative_order(side, chapter, list(segment.sections)[-1],
                                         source_chapter, source_verse) is not False]
            if len(quoted) > 1:
                return None
            if quoted:
                target = accept(chapter, list(quoted[0].sections)[-1], printed=False, labeled=False)
                if target is not None:
                    readings[target.normal()] = target
        found = next(iter(readings.values())) if len(readings) == 1 else None
    if found is None:
        return None
    # The verse stays the antecedent of a following "שם" under a self display.
    names = []
    # Aramaic words beside the address that its Targum holds there: the Targum is cited.
    targum = targum_quote_ref(found, content, open_at, closing.end(), ref_factory)
    if targum is not None:
        return targum, side, found
    shown = attributed_commentary_ref(_citation_attribution(content, open_at, found, before, after, names,
                                                            close_end=closing.end()),
                                      names, found, source_ref, ref_factory, own=source_verse is not None,
                                      context=(content, open_at, closing.end(), found))
    if shown is False:
        return None  # an explanation is meant, and it cannot be located
    if shown is None:
        shown = base_commentary_quote_ref(found, content, open_at, closing.end(), source_ref, ref_factory)
    return shown or found, side, found


def _section_marked_numbers(token):
    """Chapters a "ע״ג" / "פ״ט" may print in a relative Tanakh address: 73; 89 or 9 ("פרק ט")."""
    letters = re.sub(r"[^א-ת]", "", token or "")
    if not re.search(r"[\"״]", token or "") or letters[:1] not in ("פ", "ע") or not _is_canonical_numeral(letters):
        return []
    numbers = [_numeral(letters)]
    if letters[0] == "פ" and _is_canonical_numeral(letters[1:]):
        numbers.append(_numeral(letters[1:]))
    return numbers


def _quoted_chapter_verses(book, chapter, before, after, ref_factory):
    """The verses of a chapter that three adjoining words quote, reading the chapter once first."""
    runs = [" " + " ".join(map(_divine_word, words)) + " " for words in (before[-3:], after[:3]) if len(words) >= 3]
    # "(לקמן פ״ט)" in Isaiah, or "(לקמן קכ)", names no chapter: Ref would raise.
    segments = _chapter_verse_refs(book, chapter, ref_factory) if runs else ()
    if not segments:
        return []
    text = " " + " ".join(map(_divine_word, _tanakh_ref_words(f"{book} {chapter}"))) + " "
    if not any(run in text for run in runs):
        return []
    return [segment for segment in segments if _verse_quote_length(segment, before, after) >= 3]


def _own_commentary_verse(source_ref, verse, ref_factory):
    """The source's own words on ``verse``, when its section addresses that book's chapters and verses.

    Mechokekei Yehudah's Genesis section numbers chapter and note, and its index lists
    Deuteronomy too: "(דבר' יג ג)" in it is not its "Genesis 13:3".
    """
    node = getattr(source_ref, "index_node", None)
    names = list(getattr(node, "sectionNames", None) or ())
    bases = _base_titles(source_ref.index, ref_factory)
    if names[:2] != ["Chapter", "Verse"] or (
            bases != [verse.index.title] and node.get_primary_title("en") != verse.index.title):
        return None
    if (list(getattr(node, "addressTypes", None) or ())[:2] != ["Perek", "Pasuk"]
            and not _verse_numbering_fits(node.full_title("en"), verse.index.title, verse.sections[0])):
        return None  # its second level is not the book's verses (see _verse_numbering_fits)
    try:
        own = ref_factory(f"{node.full_title('en')} {verse.sections[0]}:{verse.sections[1]}")
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return None
    if (own.index.title != source_ref.index.title or list(own.sections) != list(verse.sections)
            or list(own.toSections) != list(verse.sections) or not target_has_text(own)):
        return None
    return own


# A chapter phrase with the relative word before it or inside the parenthesis:
# "בספ"ב (לקמן דף יט:)", "לקמן פ"ב (דף טז:)", "לקמן בפירקין (דף ה.)".
_CHAPTER_RELATIVE_RE = re.compile(
    rf"(?P<before>{_RELATIVE_WORD})?(?P<chapter>[^()]+?)\s*\(\s*(?P<inside>{_RELATIVE_WORD})?{_DAF_ADDRESS}")
# "בפירקין": the chapter the citing line is in.
_OWN_CHAPTER_RE = re.compile(r"ו?[בד]?(?:פירקין|פרקין)")
# "בפירקין דלעיל", "בסוף פירקין דלעיל": Rashi and Tosafot mean this or any
# earlier chapter of the tractate, so only the address places it.
_OWN_CHAPTERS_BEFORE_RELATIVE_RE = re.compile(
    r"ו?(?:[בד]?(?:סוף|שילהי|שלהי|ריש)\s+)?[בד]?(?:פירקין|פרקין)")
_OWN_CHAPTERS_RELATIVE_RE = re.compile(
    rf'({_OWN_CHAPTERS_BEFORE_RELATIVE_RE.pattern})\s+ד(?:לעיל|לקמן|להלן)(?![א-ת])')


def chapter_located_relative_ref(anchor_text: str, source_ref, ref_factory):
    """The (Ref, direction) of "בספ"ב (לקמן דף יט:)" cited from within a tractate or its commentary.

    The relative word, the chapter and the one address must all agree: the chapter must be
    the source's own one ("בפירקין") or one the phrase names in Sefaria's own chapter terms,
    and it must contain the address (Otzaria/otzaria#3450).
    """
    evidence = _chapter_relative_evidence(anchor_text, source_ref, ref_factory)
    return None if evidence is None else evidence[0]


def _chapter_relative_evidence(anchor_text, source_ref, ref_factory):
    """Return the relative target, its chapters and whether the name was shortened."""
    match = _CHAPTER_RELATIVE_RE.fullmatch(_bare_anchor(anchor_text))
    if match is None or bool(match["before"]) == bool(match["inside"]):
        return None
    if not _is_talmud_source(source_ref, ref_factory):
        return None
    tractates = _own_tractates(source_ref, ref_factory)
    if len(tractates) != 1:
        return None
    side_word = _relative_side(match["before"] or match["inside"])
    found = _on_stated_side(_address_ref(match, tractates[0], ref_factory), source_ref, side_word)
    if found is None:
        return None
    target = found[0]
    chapter = _plain_quotes(match["chapter"])
    shortened = False
    if _OWN_CHAPTER_RE.fullmatch(chapter):
        amud = source_ref.sections[0]
        if source_ref.toSections[0] != amud:
            return None
        source = _amud_ref(tractates[0], (amud + 1) // 2, "א" if amud % 2 else "ב", ref_factory)
        chapters = [whole for whole, _names in _book_chapters(tractates[0])
                    if source is not None and whole.overlaps(source)]
    else:
        chapters = named_chapters(chapter, target)
        if not chapters:
            chapters = _unique_short_chapter(chapter_lead_names(chapter),
                                             _book_chapters(target.index.title))
            shortened = bool(chapters)
    return (found, tuple(chapters), shortened) if any(whole.overlaps(target) for whole in chapters) else None


def _address_ref(match, tractate: str, ref_factory):
    daf = match["daf"]
    letters = re.sub(r"[^א-ת]", "", daf)
    # "ע"ב." may be amud b, not daf 72; "פ"ב." is a chapter; "פנ:" is a typo, not daf 130.
    if (re.fullmatch(r"ע[\"״'׳][אב]", daf) or _CHAPTER_ABBREVIATION_RE.match(daf)
            or not _is_canonical_numeral(letters)):
        return None
    # "ד' ע"ב" may be "דף ע"ב" as well as daf 4b.
    if letters == "ד" and not (match["prefix"] or "").startswith("דף") and (
            daf != "ד" or match["amud"]):
        return None
    side = _PUNCT_SIDE[match["mark"]] if match["mark"] else match["comma"] or match["amud"]
    return _amud_ref(tractate, _numeral(letters), side, ref_factory)


# "(תהלים יח' לא')": a title, then a chapter and an optional verse.
_GERESH = "'׳‘’"
# The other number may use Sefaria's standard gershayim spelling, including two
# apostrophes: "תהלים י\"ח לא'", "תהלים יח' ל״א", or "תהלים י''ח לא'".
_GERESH_NUMERAL = rf"(?:[א-ת]{{1,3}}[{_GERESH}]?|[א-ת]{{1,2}}(?:[\"״“”]|'')[א-ת])"
_GERESH_CITATION = (r"(?P<title>[א-ת][א-ת\"״{g} ]*{lazy})\s+(?P<chapter>{number})"
                    r"(?:\s*,?\s+(?P<verse>{number}))?")
# The greedy reading keeps "מלכים א'" whole when "א'" is not a chapter.
_GERESH_CITATION_RES = [re.compile(_GERESH_CITATION.format(g=_GERESH, number=_GERESH_NUMERAL, lazy=lazy))
                        for lazy in ("?", "")]
_MULTI_LETTER_GERESH_RE = re.compile(rf"[א-ת]{{2,3}}[{_GERESH}]")


def geresh_numeral_ref(anchor_text: str, ref_factory):
    """The Ref of "תהלים יח' לא'", whose geresh after a multi-letter number fails Sefaria.

    Sefaria reads a geresh only after a single letter. Only a whole anchor of a Tanakh
    title and canonical numbers is rebuilt, into a Ref with exactly those sections.
    """
    if ref_factory is None or not _MULTI_LETTER_GERESH_RE.search(anchor_text):
        return None
    anchor = _bare_anchor(anchor_text)
    for regex in _GERESH_CITATION_RES:
        match = regex.fullmatch(anchor)
        tokens = [token for token in (match["chapter"], match["verse"]) if token] if match else []
        if not any(_MULTI_LETTER_GERESH_RE.fullmatch(token) for token in tokens):
            continue
        letters = [re.sub(r"[^א-ת]", "", token) for token in tokens]
        if not all(_is_canonical_numeral(token) for token in letters):
            continue
        try:
            title = re.sub(rf"(?<= [א-ת])[{_GERESH}]$", "", match["title"].strip())
            ref = ref_factory(" ".join([title, *letters]))
        except Exception:
            continue
        # A Talmud title would read "יב' ב'" as a Mishnah; Ref never checks the verse exists.
        if (ref.primary_category == "Tanakh"
                and list(ref.sections) == [_numeral(token) for token in letters]
                and not ref.is_empty()):
            return ref
    return None


def _is_canonical_numeral(letters: str) -> bool:
    value = _numeral(letters)
    if value is None or value >= 400:
        return False
    hundreds, rest = divmod(value, 100)
    tens, units = divmod(rest, 10)
    spelled = {15: "טו", 16: "טז"}.get(rest, " יכלמנסעפצ"[tens] + " אבגדהוזחט"[units])
    return letters == (" קרש"[hundreds] + spelled).replace(" ", "")


def _is_talmud_source(source_ref, ref_factory) -> bool:
    return (source_ref is not None and ref_factory is not None
            and bool(source_ref.is_talmud()) and bool(source_ref.sections))


def _own_tractates(source_ref, ref_factory) -> list[str]:
    return (_commented_tractates(source_ref, ref_factory)
            or _bavli_tractate_itself(source_ref.index))


def _commented_tractates(source_ref, ref_factory) -> list[str]:
    # A commentary "X on <tractate>" is laid out by the tractate's own amudim; one on
    # Rif or Zohar is not.
    own = source_ref.index.title
    return [t for t in getattr(source_ref.index, "base_text_titles", None) or ()
            if own.endswith(f" on {t}") and _is_bavli_tractate_title(t, ref_factory)]


def _is_bavli_tractate_title(title: str, ref_factory) -> bool:
    try:
        return bool(_bavli_tractate_itself(ref_factory(title).index))
    except Exception:
        return False


def _bavli_tractate_itself(index) -> list[str]:
    # Only a tractate (["Talmud", "Bavli", "Seder ..."]) qualifies; a work such as Rif
    # is paged by its own dapim.
    categories = list(getattr(index, "categories", None) or ())
    if (categories[:2] == ["Talmud", "Bavli"] and len(categories) == 3
            and categories[2].startswith("Seder ")
            and getattr(index, "dependence", None) is None
            and not getattr(index, "base_text_titles", None)):
        return [index.title]
    return []


_HEADING_LINE_RE = re.compile(r"\s*<h([1-6])[^>]*>(.*?)</h\1>\s*", re.S)
# A heading that spells an address: "דף כג:", "דף כג ע"ב", "דף כג עמוד ב", "צ' ע"א".
_HEADING_ADDRESS_RE = re.compile(
    rf"(?P<prefix>דף\s+)?(?P<daf>{_UNTITLED_DAF})"
    r"(?:\s*(?P<mark>[.:])|\s+ע[\"״'׳](?P<amud>[אב])|\s+עמוד\s+(?P<amud_word>[אב]))?")
_HEADING_AMUD_RE = re.compile(r"(?:ע[\"״'׳]|עמוד\s+)(?P<amud>[אב])")


class _TalmudPositions(dict):
    """Amud positions plus exact own-book heading identities, bounded to one book."""
    def __init__(self, book_key):
        super().__init__()
        self.book_key = book_key
        self.heading_targets = collections.defaultdict(list)
        self.heading_hashes = collections.Counter()


def local_relative_heading_ref(bk, positions, line_index, target, direction):
    """An own-work relative needs one actual heading, in the stated direction."""
    if not isinstance(positions, _TalmudPositions) or positions.book_key != bk:
        return None
    headings = positions.heading_targets.get(target.normal(), ())
    if len(headings) != 1:
        return None
    heading_index, digest = headings[0]
    if positions.heading_hashes[digest] != 1:
        return None
    if not ((direction == 'above' and heading_index < line_index)
            or (direction == 'below' and heading_index > line_index)):
        return None
    return local_heading_ref(bk, digest)


def talmud_positions(bk, lines, ref_factory) -> dict:
    """The Bavli amud of each line of a non-Sefaria "X על <tractate>", from its daf headings.

    Sefaria cannot parse such a book's own context ref, so a relative daf citation in
    it has no position. A line is placed by the nearest "דף ..." heading above it only
    when that heading spells one amud and no other heading in its stack disagrees.
    """
    # KSK quotes other rishonim, whose "לקמן" often means their own tractate.
    if not placed_by_daf_headings(bk) or ref_factory is None:
        return {}
    tractate = _commented_bavli_tractate(bk.canonical_he_title, ref_factory)
    if tractate is None:
        return {}
    refs = {}

    def amud_ref(address):
        if address not in refs:
            refs[address] = _amud_ref(tractate, address[0], address[1], ref_factory)
        return refs[address]

    positions = _TalmudPositions(bk)
    stack = {}
    ref = None
    for line_index, content, _context_ref in lines:
        heading = _HEADING_LINE_RE.fullmatch(content or "")
        if heading:
            digest = content_hash(content)
            positions.heading_hashes[digest] += 1
            level = int(heading.group(1))
            stack = {lvl: text for lvl, text in stack.items() if lvl < level}
            stack[level] = re.sub(r"\s+", " ", _HTML_TAG_RE.sub("", heading.group(2))).strip()
            address = _stack_address(stack)
            ref = amud_ref(address) if address is not None else None
            # A nested commentary label inherits its position, but is not itself
            # the requested daf heading. Different headings for one address are
            # ambiguous even when their text hashes differ.
            if (ref is not None and stack[level].startswith('דף')
                    and _heading_address(stack[level], canonical=True) == address):
                positions.heading_targets[ref.normal()].append((line_index, digest))
        if ref is not None:
            positions[line_index] = ref
    return positions


def _commented_bavli_tractate(title: str, ref_factory):
    parts = (title or "").split(" על ")
    found = set()
    for i in range(1, len(parts)):
        he = " על ".join(parts[i:])
        try:
            ref = ref_factory(he)
        except Exception:
            continue
        if not ref.sections and ref.index.get_title("he") == he:
            found.update(_bavli_tractate_itself(ref.index))
    return found.pop() if len(found) == 1 else None


def _stack_address(stack):
    """The (daf, amud) of the innermost "דף" heading, or None on any doubt."""
    daf_levels = [lvl for lvl, text in stack.items() if text.startswith("דף")]
    if not daf_levels:
        return None
    nearest = max(daf_levels)
    address = _heading_address(stack[nearest], canonical=True)
    if address is None or address[1] is None:
        return None
    for lvl, text in stack.items():
        if lvl == nearest:
            continue
        other = _heading_address(text, canonical=False)
        if other is None:
            amud_only = _HEADING_AMUD_RE.fullmatch(text)
            other = (address[0], amud_only["amud"]) if amud_only else None
        # Any other "דף" heading must spell this same amud; others only when they spell one.
        if (other is None and text.startswith("דף")) or (other is not None and other != address):
            return None
    return address


def _heading_address(text: str, *, canonical: bool):
    match = _HEADING_ADDRESS_RE.fullmatch(text)
    if match is None:
        return None
    letters = re.sub(r"[^א-ת]", "", match["daf"])
    valid = _is_canonical_numeral(letters) if canonical else _numeral(letters) is not None
    if not valid:
        return None
    amud = (_PUNCT_SIDE[match["mark"]] if match["mark"]
            else match["amud"] or match["amud_word"])
    # A bare "א" is a section number; only "דף א" or "א." spells a daf.
    if amud is None and not match["prefix"]:
        return None
    return _numeral(letters), amud


def _on_stated_side(target, source_ref, side_word: str):
    if target is None:
        return None
    amud = target.sections[0]
    if side_word == "above" and not amud < source_ref.sections[0]:
        return None
    if side_word == "below" and not amud > source_ref.toSections[0]:
        return None
    return target, side_word


# Abbreviations the linker reads as a book name: מ״א (Magen Avraham) as I Kings and
# עמ׳ (a page number) as Amos.
_NON_CITATION_ABBREVIATIONS = (
    (re.compile(r"^\W*מ[\"'״׳]א(?:\W*$|\s+(?:סי|ס[\"'״׳]ק|סק))"), "I Kings"),
    (re.compile(r"^\W*עמ[\"'׳]"), "Amos"),
)
_MISHNAH_CHAPTER_MISREAD_RE = re.compile(r"פ[\"'״׳]ק\s+ד?עירובין")


def is_abbreviation_misread(target_ref: str, anchor_text: str) -> bool:
    return any(
        (target_ref == book or target_ref.startswith(book + " ")) and pattern.search(anchor_text)
        for pattern, book in _NON_CITATION_ABBREVIATIONS
    )


def is_mishnah_chapter_misread(target_ref: str, anchor_text: str) -> bool:
    """Reject ``פ\"ק דעירובין`` when the linker chose Mishnah Eruvin.

    The phrase ordinarily names the first Bavli chapter; without an explicit daf
    we cannot safely manufacture its full range, but retaining a link into the
    Mishnah is demonstrably wrong (#1348).  An anchor that itself says ``משנה``
    is left alone because that reading is explicit.
    """
    return (
        target_ref.startswith("Mishnah Eruvin")
        and "משנה" not in anchor_text
        and bool(_MISHNAH_CHAPTER_MISREAD_RE.search(anchor_text))
    )


# Availability belongs to the final target, including legacy and relative paths.
# Cache by type and normal form so transport batches do not repeat Mongo queries.
_TARGET_TEXT_CACHE = collections.OrderedDict()
_EXPLICIT_TARGET_RANGE_RE = re.compile(r" \d+[ab]?(?::\d+[ab]?)*-\d+[ab]?(?::\d+[ab]?)*$")


def target_has_text(ref) -> bool:
    key = type(ref), ref.normal()
    if key in _TARGET_TEXT_CACHE:
        _TARGET_TEXT_CACHE.move_to_end(key)
        return _TARGET_TEXT_CACHE[key]
    # is_empty() on an out-of-bounds range can report False: validate endpoints
    # independently instead of treating any text in its parent as range evidence.
    try:
        # A resolver-created virtual Ref can print a normal form that its schema
        # cannot parse back (four Nefesh David addresses in the published payload).
        # Schema-backed refs must round-trip before exporting that canonical key.
        canonical = True
        if getattr(ref, "index_node", None) is not None:
            parsed = type(ref)(key[1])
            canonical = parsed.normal() == key[1]
            ref = parsed
        available = canonical and not ref.is_empty()
        if available and ref.is_range():
            start_exists = not ref.starting_ref().is_empty()
            end_exists = not ref.ending_ref().is_empty()
            # A canonical whole daf ("Ramban on Shabbat 122") implicitly spans
            # both amudim; one may have no commentary. It is still a valid scope
            # when the other has text. Explicit numeric ranges require both ends.
            available = ((start_exists and end_exists) if _EXPLICIT_TARGET_RANGE_RE.search(key[1])
                         else (start_exists or end_exists))
    except Exception as error:
        # Some upstream alt-structure nodes have an invalid reversed boundary.
        # That is an unusable citation; database/transport failures still fail the book.
        if not any(cls.__name__ == "InputError" and cls.__module__ == "sefaria.system.exceptions"
                   for cls in type(error).__mro__):
            raise
        available = False
    _TARGET_TEXT_CACHE[key] = available
    if len(_TARGET_TEXT_CACHE) > 65_536:
        _TARGET_TEXT_CACHE.popitem(last=False)
    return available


@functools.lru_cache(maxsize=4096)
def _chapter_content_bounds(normal: str) -> str | None:
    from sefaria.model import Ref

    scope = Ref(normal)
    leaves = scope.all_segment_refs()
    if not leaves or len(leaves) > 10_000:
        return None
    available = [leaf for leaf in leaves if scope.contains(leaf) and target_has_text(leaf)]
    if not available:
        return None
    result = available[0].to(available[-1])
    # This is strictly an intersection with the declared chapter, never a move
    # to the first line of its parent or to text after the requested range.
    if not scope.contains(result) or not target_has_text(result):
        return None
    return result.normal()


def _chapter_marker(text):
    return (_CHAPTER_LEAD_RE.match(text) or re.match(
        r'ו?[במ]?(?:[רס]?פ["״][א-ת]+|ריש|סוף|שי?להי)(?![א-ת])', text))


class _CompletedFootnotes(HTMLParser):
    """Locate closed footnotes without consuming the citation's current note."""

    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.text = text
        self.lines = [0] + [match.end() for match in re.finditer('\n', text)]
        self.stack = []
        self.ranges = []

    def position(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag in {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
                   'link', 'meta', 'param', 'source', 'track', 'wbr'}:
            return
        classes = (dict(attrs).get('class') or '').split()
        note = ('footnote' if 'footnote' in classes else
                'marker' if 'footnote-marker' in classes else None)
        self.stack.append((tag, self.position(), note))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] != tag:
                continue
            _, start, note = self.stack[i]
            del self.stack[i:]
            end = self.text.find('>', self.position())
            if note and end >= 0:
                self.ranges.append((start, end + 1))
            break


def _printed_work_scopes(text):
    if 'footnote' not in text:
        return text, (), None
    parser = _CompletedFootnotes(text)
    parser.feed(text)
    parser.close()
    pieces, notes, end = [], [], 0
    for left, right in sorted(parser.ranges):
        if left < end:
            continue
        pieces.extend((text[end:left], ' '))
        notes.append(text[left:right])
        end = right
    active = next((start for _, start, note in reversed(parser.stack)
                   if note == 'footnote'), None)
    return ''.join(pieces) + text[end:], notes, text[active:] if active is not None else None


def preceding_printed_tractates(content, start, *, include_direct_addresses=False):
    """Closest explicitly cited Bavli work, including earlier printed locations.

    A book-like word alone is insufficient: its alias must lead into a printed
    daf, optionally through a chapter. Parentheses do not reset this discussion.
    This constrains only a new unnamed-chapter/source-tractate assumption.
    Rif's new base-tractate inference also checks adjacent work/daf addresses,
    with or without brackets. A whole daf must print the word "דף";
    the established unnamed-chapter recovery retains its original grammar.
    Completed notes contribute separate evidence and cannot erase a printed
    main-text work. An explicit work in the current note owns its own citation.
    """
    scope = content[:start]
    if include_direct_addresses:
        scope, notes, active = _printed_work_scopes(scope)
        current = _printed_tractates_in_scope(active, True, all_works=True) if active is not None else set()
        if current:
            return current
        titles = _printed_tractates_in_scope(scope, True)
        for note in notes:
            titles.update(_printed_tractates_in_scope(note, True, all_works=True))
        return titles
    return _printed_tractates_in_scope(scope, False)


@functools.lru_cache(maxsize=1)
def _bavli_citation_owners():
    """Registered writer names from dependent Bavli title templates."""
    from sefaria.model import library
    from sefaria.model.schema import NonUniqueTerm

    indexes = list(library.get_indexes_in_category('Bavli', include_dependant=True, full_records=True))
    bases = {template['term_slugs'][0] for index in indexes if _bavli_tractate_itself(index)
             for template in index.nodes.serialize().get('match_templates', [])
             if len(template.get('term_slugs', [])) == 1}
    owners = set()
    for index in indexes:
        if not getattr(index, 'dependence', None) or not getattr(index, 'collective_title', None):
            continue
        for template in index.nodes.serialize().get('match_templates', []):
            slugs = template.get('term_slugs', [])
            if len(slugs) == 2 and len(set(slugs) & bases) == 1:
                owners.update(set(slugs) - bases)
    names = set()
    for slug in owners:
        term = NonUniqueTerm.init(slug)
        if term is not None:
            names.update(' '.join(_NIQQUD_RE.sub('', _plain_quotes(name)).split())
                         for name in term.get_titles('he') if name.strip())
    return frozenset(names), max((len(name.split()) for name in names), default=0)


def _printed_owner_before(prefix, start):
    words = _attribution_tokens(' '.join(clause_before(prefix, start)))
    if not words:
        return False
    names, size = _bavli_citation_owners()
    words = words[-(size + 8):]
    cut = max((i + 1 for i, word in enumerate(words) if word in _ATTRIBUTION_BREAKS), default=0)
    words = words[cut:]
    for i in range(len(words)):
        for n in range(1, min(size, len(words) - i) + 1):
            phrase = ' '.join(words[i:i + n])
            if any(phrase.startswith(lead + prep + article)
                   and phrase[len(lead + prep + article):] in names
                   for lead in ('', 'ו') for prep in ('', 'ב', 'כ', 'ל', 'מ', 'ד')
                   for article in ('', 'ה')):
                return True
    return False


@functools.lru_cache(maxsize=128)
def _tractate_scope_pattern(aliases):
    names = '|'.join(re.escape(_plain_quotes(alias)) for alias in sorted(aliases, key=len, reverse=True))
    return re.compile(rf'(?<![א-ת])ו?[בדלמכ]?(?:מסכת\s+)?(?:{names})(?![א-ת])')


@functools.lru_cache(maxsize=2048)
def _chapter_lead_patterns(alias):
    escaped = re.escape(_plain_quotes(alias))
    return (re.compile(rf'(.+?)\s+ד?(?:מסכת\s+)?{escaped}'),
            re.compile(rf'ו?[במדל]?(?:מסכת\s+)?{escaped}\s+(.+)'))


@functools.lru_cache(maxsize=2048)
def _chapter_proof_patterns(alias):
    escaped = re.escape(_NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', alias))))
    return (re.compile(rf'(?<![א-ת])(?:ו?[במדל])?{escaped}(?![א-ת])'),
            re.compile(rf'(?:ד|במסכת\s+){escaped}(?![א-ת])'))


def _printed_tractates_in_scope(scope, include_direct_addresses, *, all_works=False):
    prefix = _NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', scope)))
    last, titles = -1, set()
    for title, aliases, _ in _bavli_chapter_books():
        for match in _tractate_scope_pattern(tuple(aliases)).finditer(prefix):
            tail = prefix[match.end():].lstrip()
            if include_direct_addresses:
                tail = tail.lstrip(',').lstrip()
            address_tail = tail
            # The printed work survives the address's bracket placement.
            # Require a daf/amud indicator so prose such as "בשבת רב" cannot
            # turn the word "רב" into an unmarked page number.
            address = (re.match(_DAF_ADDRESS, tail)
                       if include_direct_addresses else None)
            if address is None and include_direct_addresses:
                whole = re.match(rf'{_HEADING_ADDRESS_RE.pattern}(?![א-ת])', tail)
                if whole is not None and whole['prefix']:
                    address = whole
            if address is None:
                opening = re.search(r'[(\[]' if include_direct_addresses else r'\(', tail)
                if opening is None or (opening.start() and (
                        not _chapter_marker(tail)
                        or any(c in tail[:opening.start()] for c in (
                            '.:;)]' if include_direct_addresses else '.:;[]')))):
                    continue
                address_tail = tail[opening.end():].lstrip()
                address = re.match(_DAF_ADDRESS, address_tail)
            if address is None or not _is_canonical_numeral(re.sub(r'[^א-ת]', '', address['daf'])):
                continue
            work = title
            address_end = len(prefix) - len(address_tail) + address.end()
            if include_direct_addresses and (
                    _printed_owner_before(prefix, match.start())
                    or citation_local_attribution(prefix, match.start(), address_end)
                    or commentary_qualifier_after(prefix, address_end)
                    or postfix_interpretation_qualifier(prefix, address_end)):
                # An ownership hint is veto evidence, never an emitted Ref.
                work = 'attributed:' + title
            if all_works:
                titles.add(work)
                continue
            if match.start() > last:
                last, titles = match.start(), {work}
            elif match.start() == last:
                titles.add(work)
    return titles


def _titled_chapter_address(body, books):
    """One complete tractate alias and amud, optionally followed by a separate ibid."""
    choices = {}
    for title, aliases, _chapters in books:
        for alias in aliases:
            escaped = re.escape(_plain_quotes(alias)).replace(r'\ ', r'\s+')
            escaped = escaped.replace('"', '["״]').replace("'", "['׳]")
            named = re.match(rf'\s*(?:מסכת\s+)?{escaped}\s+', body)
            address = re.compile(_DAF_ADDRESS).match(body, named.end()) if named else None
            if address and re.fullmatch(r'\s*(?:ו?שם)?\s*', body[address.end():]):
                choices[title, address.start(), address.end()] = address
    if len(choices) != 1:
        return None
    (title, left, right), address = next(iter(choices.items()))
    return title, address, left, right


def explicit_chapter_dapim(linker, rr, content, source_ref, ref_factory):
    """Read a named chapter and its printed amud(s), without chapter-relative arithmetic.

    'בפרק קמא דסוכה (יג, ב. יד, א)' names two absolute amudim, not an
    offset from the chapter's beginning. An unnamed tractate requires a unique
    chapter name across Bavli, or a directly paged own tractate. In particular a
    Rif commentary's page is never used as a Bavli page (#3610).
    """
    if ref_factory is None or any(has_raw_part_type(rr, kind) for kind in ('RELATIVE', 'IBID', 'DH')):
        return ()
    raw = rr.raw_entity
    start, end = raw.span.range
    if postfix_interpretation_qualifier(content, end):
        return ()  # only veto rebuilding; the existing resolver result survives
    anchor = content[start:end]
    extended = '(' not in anchor
    if extended:
        adjacent = re.match(r'[ \t]{0,16}\([^()\r\n]{1,120}\)', content[end:end + 140])
        if adjacent is None:
            return ()
        anchor += adjacent[0]
    if anchor.count('(') != 1:
        return ()
    opening = anchor.index('(')
    lead = _NIQQUD_RE.sub('', _plain_quotes(anchor[:opening]))
    # The NER may absorb the citation adverb into its first NAMED part.
    # It locates no work and does not change the raw anchor's offsets.
    lead = re.sub(r'^בהדיא\s+', '', lead)
    # A writer absorbed into the entity still owns the citation. Consume only
    # a complete direct-commentary qualifier, then prove chapter and daf in the
    # named tractate before selecting that commentary below.
    named_family = None
    writer = re.match(r'^(ו?[בכלמד]?(?:רש"י|קונטרס|קונט\'|תוספות|תוס\'))\s+', lead)
    if writer:
        named_family = 'Rashi' if re.search(r'רש"י|קונטרס|קונט', writer[1]) else 'Tosafot'
        lead = lead[writer.end():]
    # "פ' שני" is a spelled chapter ordinal, like "פרק שני". Normalize
    # only this explicit chapter+printed-daf grammar, never the stored text.
    lead = re.sub(r"^(ו?[במ]?)פ'\s+", r'\1פרק ', lead)
    if not any(_chapter_marker(word) for word in lead.split()):
        return ()
    # Parse the original string so every rebuilt anchor retains exact raw offsets.
    body = anchor[opening + 1:].rstrip(' )')
    if not re.search(rf'{_DAF_ADDRESS}\s*(?:ו?שם)?\s*$', body):
        return ()  # an incomplete address cannot require a catalogue lookup
    addresses = []
    cursor = 0
    books = _bavli_chapter_books()
    titled = _titled_chapter_address(body, books)
    if titled is not None:
        inner_title, address, left, right = titled
        addresses.append((address, opening + 1 + left, opening + 1 + right))
        cursor = len(body)
    elif extended:
        return ()  # crossing the NER boundary requires a printed work and amud
    while cursor < len(body) and len(addresses) < 4:
        spaces = re.match(r'\s*', body[cursor:]).end()
        cursor += spaces
        match = re.compile(_DAF_ADDRESS).match(body, cursor)
        if match is None:
            return ()
        addresses.append((match, opening + 1 + cursor, opening + 1 + match.end()))
        cursor = match.end()
        if cursor == len(body):
            break
        separator = re.match(r'\s*[.;]\s*', body[cursor:])
        if separator is None or cursor + separator.end() == len(body):
            return ()
        cursor += separator.end()
    if not addresses or cursor != len(body):
        return ()
    if extended:
        end = start + addresses[-1][2]
        if postfix_interpretation_qualifier(content, end):
            return ()
    # Both printed orders name the same work. Consume the entire alias and
    # require the remaining phrase to start with a chapter locator.
    explicit_leads = collections.defaultdict(set)
    first_chapters = set()
    outer_titles = set()
    if titled is not None:
        explicit_leads[inner_title].update(chapter_lead_names(lead))
    for title, aliases, _ in books:
        for alias in aliases:
            after_pattern, before_pattern = _chapter_lead_patterns(alias)
            after = after_pattern.fullmatch(lead)
            before = before_pattern.fullmatch(lead)
            for match in (after, before):
                if match and _chapter_marker(match[1]):
                    outer_titles.add(title)
                    explicit_leads[title].update(chapter_lead_names(match[1]))
                    if re.fullmatch(r'ו?[במ]?ריש', match[1]):
                        first_chapters.add(title)
    if titled is not None and outer_titles and outer_titles != {inner_title}:
        return ()  # chapter membership cannot choose between contradictory printed works
    if not _chapter_marker(lead) and not explicit_leads:
        return ()
    explicit, unnamed = {}, {}
    lead_names = chapter_lead_names(lead)
    aliases = _chapter_alias_works()
    contenders = set().union(*(aliases.get(name, set()) for name in lead_names))
    for title, _, chapters in books:
        for whole, names in chapters:
            if lead_names & names:
                unnamed.setdefault(title, []).append(whole)
            if explicit_leads.get(title, set()) & names:
                explicit.setdefault(title, []).append(whole)
        if title in explicit_leads and title not in explicit:
            shortened = _unique_short_chapter(explicit_leads[title], chapters)
            if shortened:
                explicit[title] = shortened
            elif title in first_chapters and chapters:
                explicit[title] = (chapters[0][0],)
    if explicit_leads and not explicit:
        return ()  # a named work cannot fall back to another work's chapter
    choices = explicit or unnamed
    attribution = citation_local_attribution(content, start, end)
    if not explicit and len(contenders) > 1:
        if not _is_talmud_source(source_ref, ref_factory):
            return ()
        own = _own_tractates(source_ref, ref_factory)
        previous_works = preceding_printed_tractates(content, start)
        offered = None if getattr(rr, 'resolution_failed', False) or rr.is_ambiguous else _pick_ref(rr)
        offered_work = (offered is not None and _bavli_tractate_itself(offered.index)
                        and offered.index.title in own)
        if attribution != 'self' and not offered_work and previous_works and not previous_works <= set(own):
            return ()  # "ומפ"ק" can continue the explicitly cited foreign tractate
        choices = {title: chapters for title, chapters in choices.items() if title in own}
    if len(choices) != 1:
        return ()
    title, chapters = next(iter(choices.items()))
    targets = [_address_ref(match, title, ref_factory) for match, _, _ in addresses]
    if any(target is None or not any(chapter.overlaps(target) for chapter in chapters)
           or not target_has_text(target) for target in targets):
        return ()
    words = clause_before(content, start)
    # Reuse the complete work-ownership check. An unfinished ordinary-word
    # title prefix ('תורה' in 'דבר תורה') alone is not a named foreign work.
    if named_family:
        if attribution == 'self':
            return ()
        qualified = []
        for target in targets:
            if target.sections != target.toSections:
                return ()  # a whole printed daf cannot select just commentary amud a
            amud = target.sections[0]
            commentary = _amud_ref(named_family + ' on ' + title, (amud + 1) // 2,
                                   'א' if amud % 2 else 'ב', ref_factory)
            if (commentary is None or _commented_tractates(commentary, ref_factory) != [title]
                    or not target_has_text(commentary)):
                return ()
            qualified.append(commentary)
        targets = qualified
    elif attribution in ('other', 'ambiguous'):
        return ()
    elif attribution == 'self':
        own_targets = [own_commentary_self_ref(rr, target, content, start, end,
                                              source_ref, ref_factory, printed_ref=target,
                                              linker=linker) for target in targets]
        if any(target is None for target in own_targets):
            return ()
        targets = own_targets
    elif not relative_clause_is_clear(linker, rr, content, start, end, source_ref, targets[0],
                                     chapter_proof=chapters):
        return ()
    if (len(targets) == 1 and not getattr(rr, 'resolution_failed', False)
            and not rr.is_ambiguous and _pick_ref(rr) is not None):
        current = rr.ref
        if current is not None and current.normal() == targets[0].normal():
            return ()  # an unchanged own-candidate must keep its legacy ibid role
        if (current is not None and current.index.title == targets[0].index.title
                and current.sections[:1] == targets[0].sections
                and current.toSections[:1] == targets[0].toSections):
            return ()  # preserve an already correct, possibly more precise segment
    from sefaria.model.linker.ref_part import RawRef

    result = []
    for i, (target, (_, left, right)) in enumerate(zip(targets, addresses)):
        left = left if i else 0
        span = raw.span.doc.subspan(slice(start + left, start + right))
        parts = [part.realign_to_new_raw_ref(raw.span, span) for part in raw.raw_ref_parts
                 if left <= part.span.range[0] and part.span.range[1] <= right]
        result.append(_TextRebuiltCitation(RawRef(span, raw.lang, parts), target))
    return tuple(result)


# "ביבמות דל"ג": a Bavli tractate, then "ד" fused to a gershayim daf numeral
# (Otzaria/otzaria#7720). Sefaria's NER sometimes tags nothing there at all, so
# the address is rebuilt from the text alone. Positive evidence is required:
# a Gemara locator word (or an opening bracket, a chapter, or a list of such
# addresses) introduces the tractate, and no writer, other work or Yerushalmi
# owns the clause. "בכריתות דכ"מ" (דכל מקום), "שבת דק"ל" (the day, דקיימא לן)
# and "התוס' בגיטין דל"ה ד"ה" therefore stay unlinked.
_FUSED_DAF_QUOTE = '"״”'
_FUSED_DAF_NUMERAL = rf'[א-ת]{{1,2}}[{_FUSED_DAF_QUOTE}][א-ת]'
# Words that introduce a Gemara location; a leading "ו" is stripped first.
_FUSED_DAF_LEADS = frozenset({
    'עיין', "עי'", "ע'", "עיי'", 'ראה', 'וראה',
    'כמבואר', 'מבואר', 'דמבואר', 'המבואר', 'כדמבואר', "כמבו'", "מבו'", "דמבו'",
    'כמפורש', 'מפורש', 'דמפורש', 'מפורשת', 'להדיא', 'כדמוכח', 'מוכח', 'דמוכח',
    'כדאיתא', 'דאיתא', 'איתא', "כדאי'", "דאי'", "אי'",
    'כדאמרינן', 'דאמרינן', 'אמרינן', 'מדאמרינן', "כדאמרי'", "דאמרי'", "אמרי'", "מדאמרי'",
    'כדתנן', 'דתנן', 'תנן', 'כדתניא', 'דתניא', 'תניא', 'שנינו', 'ששנינו',
    'ברייתא', 'בברייתא', 'אמרו', 'שאמרו', 'דאמרו', 'כדאמרו', 'ילפינן', 'דילפינן',
    'פריך', 'דפריך', 'מצינו', 'הובא', 'דהובא',
    'בש"ס', 'הש"ס', 'מש"ס', 'דש"ס', 'דבש"ס', 'מהש"ס', 'כש"ס',
    "גמ'", "בגמ'", "הגמ'", "מגמ'", "דבגמ'", "דגמ'", 'גמרא', 'בגמרא', 'הגמרא', 'מגמרא',
    'סוגיא', 'בסוגיא', 'מסוגיא', 'הסוגיא', 'דסוגיא', "סוגי'", "בסוגי'", "מסוגי'",
    'סוגית', 'בסוגית', 'סוגיית', 'בסוגיית', 'מסוגיית',
    "מס'", "במס'", "למס'", "ממס'", "דמס'", 'מסכת', 'במסכת', 'למסכת', 'ממסכת', 'דמסכת', "במ'",
    'הך', 'בהך', 'מהך', 'להך', 'כהך', 'ההיא', 'בההיא', 'מההיא', 'כההיא', 'מהא', 'כהא',
    'חז"ל', 'דחז"ל', 'כדחז"ל',
})
# Place words: they name the Talmud, not a quotation from it. A discourse
# abbreviation after them ("במסכת שבת דע"ז" = דעבודה זרה) still needs an amud.
_FUSED_DAF_PLACE_LEADS = frozenset({
    'בש"ס', 'הש"ס', 'מש"ס', 'דש"ס', 'דבש"ס', 'מהש"ס', 'כש"ס',
    "גמ'", "בגמ'", "הגמ'", "מגמ'", "דבגמ'", "דגמ'", 'גמרא', 'בגמרא', 'הגמרא', 'מגמרא',
    'סוגיא', 'בסוגיא', 'מסוגיא', 'הסוגיא', 'דסוגיא', "סוגי'", "בסוגי'", "מסוגי'",
    'סוגית', 'בסוגית', 'סוגיית', 'בסוגיית', 'מסוגיית',
    "מס'", "במס'", "למס'", "ממס'", "דמס'", 'מסכת', 'במסכת', 'למסכת', 'ממסכת', 'דמסכת', "במ'",
    'הך', 'בהך', 'מהך', 'להך', 'כהך', 'ההיא', 'בההיא', 'מההיא', 'כההיא', 'מהא', 'כהא',
    'חז"ל', 'דחז"ל', 'כדחז"ל',
})
# "דכ"ט ע"ג": the third/fourth column of a Yerushalmi folio.
_FUSED_DAF_COLUMN_RE = re.compile(rf'[ \t]+[סר]?ע[{_FUSED_DAF_QUOTE}][גד](?![א-ת])')
# Words that usually, not always, introduce a Gemara location ("הקושיא ביבמות").
_FUSED_DAF_WEAK_LEADS = frozenset({
    'כמ"ש', 'מ"ש', 'ממ"ש', 'למ"ש', 'במ"ש', 'ס"ל', 'דס"ל', 'סובר', 'דסובר', 'סבר', 'דסבר',
    'הא', 'דהא', 'בהא', 'להא', 'התם', 'שם', 'לזה', 'הוא', 'היא', 'עוד', 'גם', 'כן',
    'מחלוקת', 'פלוגתא', 'דפליגי', 'פליגי', 'קיי"ל', 'דקיי"ל', 'קי"ל', 'דקי"ל',
    'אמר', 'דאמר', 'כדאמר', 'קאמר', 'דקאמר', 'משני', 'דמשני', 'מקשה', 'דמקשה', 'הקשה', 'קשה', 'להעיר',
    'מייתי', 'דמייתי', 'דרשינן', 'דדרשינן', 'כדדרשינן', 'משמע', 'דמשמע', 'כדמשמע',
    'גרסינן', 'דגרסינן', 'כדגרסינן', "גרסי'", "דגרסי'", "כדגרסי'", 'דבגמרא', 'בגמרא',
    'קושיא', 'הקושיא', 'קושית', 'קושיית', 'הקושי', "קו'", "הקו'", "קושי'", "וקושי'",
    'מימרא', 'המימרא', 'מימרת', 'שמעתא', 'בשמעתא', 'שמעתתא', 'עובדא', 'מעשה', 'המעשה',
    'הברייתא', "הסוגי'", 'מהסוגיא', 'מסוגייא', 'בסוגייא', 'סוגייא',
})
# Discourse abbreviations that also spell a daf (קיימא לן, מאן דאמר, סלקא דעתך, מאי
# טעמא, קל וחומר, יום טוב, כהן גדול / סנהדרין של כ"ג, עם הארץ, נותן טעם, ל"ט
# מלאכות ...): after a weak lead they need a printed amud.
_FUSED_DAF_RISKY = frozenset({
    'קל', 'מד', 'סד', 'מט', 'קו', 'יט', 'כג', 'עה', 'נט', 'לט', 'יא', 'כא', 'פא',
    'עא', 'עב', 'עז', 'מא', 'מב', 'טז', 'מז', 'קסד'})
# Of those, the ones that open a new clause after a place word: "במסכת שבת דע"ז
# איתקש לנדה" (דעבודה זרה), "בש"ס פסחים דמ"ד" (דמאן דאמר).
_FUSED_DAF_CLAUSE_OPENERS = frozenset({
    'קל', 'מד', 'סד', 'מט', 'קו', 'יט', 'כג', 'עה', 'נט', 'לט', 'יא', 'כא', 'פא', 'עא', 'עז'})
# "ל"ד" is "לא דמי" when what follows is what it is compared to ("גם בשבת דל"ד
# למוקצה", "דל"ד כלל"); else a daf ("הקשו מסוגיא דמנחות דל"ד", "בנדרים דל"ד דיש").
_FUSED_DAF_NOT_ALIKE_RE = re.compile(r'[ \t]+(?:ל[א-ת]|כלל(?![א-ת])|מידי(?![א-ת]))')
# A numbered or named chapter of the same tractate: "בפ"ק דחולין די"ג".
_FUSED_DAF_CHAPTER_RE = re.compile(r'ו?[בדמל]?[רס]?פ"(?:ק|[א-ט]|י[א-ט]?|כ)|ו?[בדמל]?פ(?:רק|\')')
# Writers, other works and self-reference that own a following tractate address.
_FUSED_DAF_OWNER_RE = re.compile(
    r'ו?[בדלמכש]{0,2}ה?(?:'
    r'רש"י|רש"ל|פרש"י|פירש"י|רשב"ם|פרשב"ם|פירשב"ם|רשב"א|ר"ן|רמב"ן|רמב"ם|רמב"ן|רא"ש|רי"ף|ר"ף|ריטב"א|רא"ה|ראב"ד|'
    r'ר"ח|ר"ת|רי"ד|רמ"ה|ריב"א|ריצב"א|רז"ה|רבינו|רבנו|מאירי|מרדכי|מהרש"א|מהרש"ל|מהר"ם|'
    r'נמוק"י|נ"י|נמ"י|פנ"י|צל"ח|שמ"ק|שטמ"ק|ש"מ|יש"ש|תוס[א-ת]*["\']?|תו\'|תו"ס|תוד"ה|'
    r'קונטרס|קונט\'|פי\'|פירוש|פירושו|פירושם|פי\'|ביאור|באור|חי\'|חידושי|חדושי|חידושיו|חדושיו|'
    r'חידושינו|חידושיהם|הגהות|הגה\'|הגהת|ספר|ס\'|ספרו|ז"ל|זצ"ל|נ"י|שליט"א|הגאון|גאון|מרן|'
    r'ירושלמי|ירוש\'|ירושל\'|ירו\'|תוספתא|משנה|מתני\'|מתניתין|משנתנו|משניות|ספרא|ספרי|מכילתא|'
    r'מדרש|מדרשו|זוהר|זהר|רמבם|הלכות|הלכ\'|הל\'|ה\'|שו"ת|תשובה|תשובות|כמש"כ|מש"כ|'
    r'לעיל|לקמן|להלן|למעלה|למטה|'
    r'רש"ש|רע"א|גליון|גליוני|גליונות|שיטה|מקובצת|נימוק"י|ריא"ז|שלטי|הגהו\'|הגהות|אשירי|הג"א|'
    r'עט"א|טו"א|טורי|משור'
    r')(?![א-ת"\'])')
# "בא"ז", "בשטמ"ק": "in" an acronym-named work (not the Talmud, a chapter or its DH).
_FUSED_DAF_IN_WORK_RE = re.compile(r'ו?[בל]ה?[א-ת]{1,4}"[א-ת]')
_FUSED_DAF_ACRONYM_TRACTATES = frozenset({'ב"ק', 'ב"מ', 'ב"ב', 'ע"ז', 'ר"ה', 'מ"ק', 'מו"ק'})
# "ביבמות דל"ג ע"ב", "דל"ג:" (amud b mid-line), "דל"ג סע"א".
_FUSED_DAF_AMUD_RE = re.compile(rf'[ \t]+[סר]?ע[{_FUSED_DAF_QUOTE}](?P<side>[אב])(?![א-ת])|[ \t]*(?P<colon>:)')
_FUSED_DAF_TAIL_RE = re.compile(rf'(?:[ \t]*(?:{_QUOTE_HTML_TAG}))*[ \t]*[,.;]?[ \t]*(?:ו?שם[ \t]+)?(?P<word>[^\s<]*)')


@functools.lru_cache(maxsize=4)
def _fused_daf_pattern(books):
    """One regex over every tractate alias usable before a fused daf number."""
    names = {}
    for title, aliases in books:
        for alias in aliases:
            plain = _plain_quotes(alias)
            letters = re.sub(r'[^א-ת]', '', plain)
            if (_NIQQUD_RE.search(alias) or plain.startswith('מסכת') or plain == 'נזירות'
                    or plain.endswith("'") and len(letters) < 5):
                continue  # "עי'"=עיין, "שב'"; "נזירות" is the vow itself
            names.setdefault(plain, set()).add(title)
    names = {alias: titles.pop() for alias, titles in names.items() if len(titles) == 1}
    def spelled(alias):
        escaped = re.escape(alias).replace(r'\ ', r'[ \t]+').replace(r'\-', r'[ \t\-]+')
        return escaped.replace('"', f'[{_FUSED_DAF_QUOTE}]').replace("'", "['׳]")
    alternation = '|'.join(spelled(alias) for alias in sorted(names, key=len, reverse=True))
    regex = re.compile(
        rf'(?<![א-ת{_FUSED_DAF_QUOTE}\'׳])(?P<prefix>ו?[בדלמכ]?)(?P<name>{alternation})[ \t]+'
        rf'(?:ד(?P<num>{_FUSED_DAF_NUMERAL})|(?P<page>דף|ד[\'׳])[ \t]*(?P<pnum>{_FUSED_DAF_NUMERAL}|[א-ת]{{1,3}}[\'׳]?))'
        rf'(?![א-ת{_FUSED_DAF_QUOTE}\'׳])')
    lookup = {re.sub(r'\s+', ' ', alias): title for alias, title in names.items()}
    return regex, lookup


_FUSED_DAF_PREFILTER_RE = re.compile(rf'[ \t]ד{_FUSED_DAF_NUMERAL}')


def _fused_daf_words(text):
    return _NIQQUD_RE.sub('', _plain_quotes(_QUOTE_HTML_TAG_RE.sub(' ', text))).replace('”', '"').split()


def fused_daf_sites(content, books, in_range, chapter_ok=None):
    """Code-point (start, end, title, daf, side) of every proven "ביבמות דל"ג".

    ``books`` is ((title, aliases), ...); ``in_range(title, daf)`` says whether
    the daf exists; ``chapter_ok(title, chapter, daf)``, when given, whether a
    numbered chapter ("בפ"ג דברכות") contains it. ``side`` is 'א'/'ב' for a
    printed amud, else None. Printed "דף" addresses only serve as list heads
    ("ביבמות דף ל"ג ובשבת דמ"א").
    """
    if not _FUSED_DAF_PREFILTER_RE.search(content):
        return []
    regex, lookup = _fused_daf_pattern(books)
    found = []
    chain = {}  # end offset -> lead strength of a proven address
    for match in regex.finditer(content):
        title = lookup.get(re.sub(r'[\s\-]+', ' ', _plain_quotes(match['name'])).replace('”', '"'))
        if title is None:
            continue
        number = match['num'] or match['pnum']
        letters = re.sub(r'[^א-ת]', '', number)
        if not _is_canonical_numeral(letters) or not in_range(title, _numeral(letters)):
            continue
        if _FUSED_DAF_COLUMN_RE.match(content, match.end()):
            continue  # "דכ"ט ע"ג": a Yerushalmi column, not a Bavli amud
        end, side = match.end(), None
        amud = _FUSED_DAF_AMUD_RE.match(content, end)
        if amud is not None and amud['side']:
            end, side = amud.end(), amud['side']
        elif amud is not None and _HTML_TAG_RE.sub('', content[amud.end():]).strip():
            end, side = amud.end(), 'ב'  # a mid-line ":" marks amud b; a final ":" ends the line
        lead = _fused_daf_lead(content, match.start(), match['prefix'], chain)
        if isinstance(lead, tuple):  # a numbered chapter of the same tractate
            if chapter_ok is not None and not chapter_ok(title, lead[1], _numeral(letters)):
                continue
            lead = 'quote'
        if lead is None or side is None and (
                lead == 'weak' and letters in _FUSED_DAF_RISKY
                or lead == 'place' and letters in _FUSED_DAF_CLAUSE_OPENERS):
            continue  # "במסכת שבת דע"ז" (דעבודה זרה) needs a quotation verb or an amud
        if _fused_daf_owned_after(content, end):
            continue
        if side is None and letters == 'לד' and _FUSED_DAF_NOT_ALIKE_RE.match(content, end):
            continue  # "גם בשבת דל"ד למוקצה": לא דמי
        if side is None and letters in _FUSED_DAF_RISKY and _fused_daf_repeated_phrase(
                content, match.start('num'), match.end()):
            continue  # "היאך ס"ד דחמורות ... בהא דאמרו בזבחים דס"ד דחמורות": סלקא דעתך
        chain[end] = lead
        if match['num']:
            found.append((match.start(), end, title, _numeral(letters), side))
    return found


# A lead word is read within this many characters before the tractate.
_FUSED_DAF_LEAD_WINDOW = 400


def _fused_daf_lead(content, start, prefix, chain):
    """The evidence that a Gemara location is introduced, or None.

    'quote' (a quotation verb, a bracket or a chapter), 'place' (a place word:
    "במסכת", "בש"ס", "בהך"), 'weak', or ('chapter', number) for a numbered
    chapter of the same tractate whose range the caller may verify.
    """
    window = max(0, start - _FUSED_DAF_LEAD_WINDOW)
    before = content[window:start]
    words = _fused_daf_words(before)
    if window and words:
        words = words[1:]  # possibly cut in the middle
    # The clause back to its punctuation, at most eight words. An opening
    # bracket is transparent: "פרש"י (סנהדרין דכ"ג)" locates Rashi's words.
    bare = words[:]
    while bare and bare[-1] in ('(', '['):
        bare.pop()
    if bare and bare[-1].endswith(('(', '[')):
        bare[-1] = bare[-1].rstrip('([')
    clause = []
    opened = None
    for i in range(len(bare) - 1, max(-1, len(bare) - 9), -1):
        word = bare[i]
        if re.search(r'[.:;)\]]', word):
            break  # the previous clause ended here
        clause.append(word.strip('()[],'))
        if re.match(r'[(\[]', word):
            opened = i
            break  # "[כרש"י פ"ו דסוטה": the bracket's own first word still counts
    if any(_fused_daf_owner(word) for word in clause):
        return None
    if opened is not None:
        # "בר"ן (פ"ב דכתובות דכ"ו)": the writer just before the bracket owns it.
        for word in reversed(bare[max(0, opened - 2):opened]):
            if re.search(r'[.:;)\]]', word):
                break
            if _fused_daf_owner(word.strip('()[],')):
                return None
    if _QUOTE_HTML_TAG_RE.sub(' ', before).rstrip().endswith(('(', '[')):
        # "[כחולין דמ"ו]" is "as in the Gemara"; "ובדברי שאול (ב"מ דקי"ד)" instead
        # locates the named book by the daf it comments on.
        if 'כ' not in prefix and any(
                re.match(r'ו?[בל]', word) and word not in _FUSED_DAF_LEADS
                and word not in _FUSED_DAF_WEAK_LEADS and not _FUSED_DAF_CHAPTER_RE.fullmatch(word)
                for word in clause[:3]):
            return None
        return 'quote'
    # A list of proven addresses: "ביבמות דף ל"ג ובשבת דמ"א", "כתובות דנ"ז, ב"מ דצ"ו".
    tail = re.search(r'[ \t]*(,?)[ \t]*$', before)
    if window + tail.start() in chain and (prefix.startswith('ו') or tail[1]):
        return chain[window + tail.start()]
    if not words:
        return None
    last = words[-1]
    if re.search(r'[.:;]$', last):
        # A new sentence: "...טבל. בב"מ דפ"ח ואב"ע". A period after a number may
        # instead be its amud mark inside a continuing list.
        if prefix in ('ב', 'וב', 'מ', 'ומ') and not re.search(r'["\'\d]', last):
            return 'weak'
        return None
    if re.search(r'[,)\]]$', last):
        return None
    stem = last[1:] if last.startswith('ו') and len(last) > 2 else last
    if last in _FUSED_DAF_LEADS or stem in _FUSED_DAF_LEADS:
        if last not in _FUSED_DAF_PLACE_LEADS and stem not in _FUSED_DAF_PLACE_LEADS:
            return 'quote'
        # A place word the writer introduces with a quotation verb is a location:
        # "כמבואר בש"ס נדה דל"ד", "ועיין במסכת שבת דע"ז".
        prior = words[-2] if len(words) > 1 else ''
        prior_stem = prior[1:] if prior.startswith('ו') and len(prior) > 2 else prior
        if any(word in _FUSED_DAF_LEADS and word not in _FUSED_DAF_PLACE_LEADS
               for word in (prior, prior_stem)):
            return 'quote'
        return 'place'
    # "בפ"ק דחולין די"ג", "בפרק הבונה דשבת דק"ד": the chapter's own tractate.
    if prefix in ('', 'ד'):
        for word in clause[:3]:
            if _FUSED_DAF_CHAPTER_RE.fullmatch(word):
                number = re.fullmatch(r'ו?[בדמל]?[רס]?פ"(ק|[א-ט]|י[א-ט]?|כ)', word)
                if number is None:
                    return 'quote'
                return ('chapter', 1 if number[1] == 'ק' else _numeral(number[1]))
    if last in _FUSED_DAF_WEAK_LEADS or stem in _FUSED_DAF_WEAK_LEADS:
        return 'weak'
    return None


def _fused_daf_repeated_phrase(content, number_start, number_end):
    """The numeral and its Aramaic continuation ("ס"ד דחמורות") recur elsewhere in the line."""
    following = re.match(r'[ \t]+(ד[א-ת]{3,})(?![א-ת"״׳\'])', content[number_end:number_end + 40])
    if following is None or number_start < 0:
        return False
    phrase = _plain_quotes(content[number_start:number_end] + ' ' + following[1])
    plain = _plain_quotes(content)
    return plain.count(phrase) > 1


def _fused_daf_owner(word):
    """A writer, another work or a self-reference named in the citation's clause."""
    if _FUSED_DAF_OWNER_RE.fullmatch(word) or is_self_writing(word):
        return True
    return bool(_FUSED_DAF_IN_WORK_RE.fullmatch(word) and not _FUSED_DAF_CHAPTER_RE.fullmatch(word)
                and word not in _FUSED_DAF_LEADS
                and re.sub(r'^ו?[בל]ה?', '', word) not in _FUSED_DAF_ACRONYM_TRACTATES)


def _fused_daf_owned_after(content, end):
    """A following DH or (uncoordinated) writer owns the address: "דל"ג ברש"י ד"ה"."""
    tail = _FUSED_DAF_TAIL_RE.match(content, end)
    word = _plain_quotes(tail['word']).strip('(),;:.[]') if tail else ''
    following = _fused_daf_words(content[end:end + 60])[:3]
    if any(re.search(r'ד"ה|דיבור', _plain_quotes(w)) for w in following):
        return True
    return bool(word and not word.startswith('ו') and _FUSED_DAF_OWNER_RE.fullmatch(word))


@functools.lru_cache(maxsize=1)
def _fused_daf_books():
    return tuple((title, aliases) for title, aliases, _ in _bavli_chapter_books())


def _fused_daf_ref(title, daf, side, ref_factory):
    """The printed amud, or the whole daf as Sefaria's NER prints it ("Yevamot 33")."""
    if daf < 2:
        return None
    if side:
        ref = _amud_ref(title, daf, side, ref_factory)
    else:
        try:
            ref = ref_factory(f"{title} {daf}")
        except Exception:
            return None
    if (ref is None or getattr(getattr(ref, 'index', None), 'title', None) != title
            or not ref.sections or ref.sections[0] not in (2 * daf - 1, 2 * daf)
            or ref.toSections[0] not in (2 * daf - 1, 2 * daf)):
        return None
    return ref if target_has_text(ref) else None


def fused_daf_citations(content, taken, ref_factory):
    """(start, end, Ref) of each proven "ביבמות דל"ג" the NER left untagged.

    ``taken`` holds the code-point spans of every NER citation on the line,
    including failed ones: a tagged citation keeps its own (possibly rejected)
    reading, so this rule only adds addresses nothing else claimed. Rebuilt
    addresses never enter the "שם" history.
    """
    if ref_factory is None or not _FUSED_DAF_PREFILTER_RE.search(content):
        return []
    def in_range(title, daf):
        return _fused_daf_ref(title, daf, None, ref_factory) is not None
    result = []
    def chapter_ok(title, number, daf):
        chapters = next((chapters for book, _, chapters in _bavli_chapter_books() if book == title), ())
        ref = _fused_daf_ref(title, daf, None, ref_factory)
        return (number <= len(chapters) and ref is not None
                and bool(chapters[number - 1][0].overlaps(ref)))
    for start, end, title, daf, side in fused_daf_sites(
            content, _fused_daf_books(), in_range, chapter_ok):
        if any(left < end and start < right for left, right in taken):
            continue
        ref = _fused_daf_ref(title, daf, side, ref_factory)
        if ref is not None:
            result.append((start, end, ref))
    return result


# -- A tractate named right before a daf-only bracket ("בכתובות (דף סד.)") --------
#
# "כדאמרינן בברכות (דף נא.)", "מהא דפסחים (דף עא)", "ממסכת שבת [סג.]": the bracket
# holds only the daf, the tractate stands right before it. The NER often tags
# nothing here, or glues a discourse word to the tractate and the resolver fails.
# Only a tractate that is the clause's own subject may be read: no writer, other
# work, self-reference, Mishnah/Yerushalmi/Tosefta, other tractate, unknown acronym
# or relative word in the clause; a chapter phrase before it must contain the daf;
# no caption or writer right after the bracket. The bracket must print the page
# ("דף"/"ד'") or an amud; a bare "(ז)" may be a note marker.
_PAREN_DAF_NUMERAL = rf'(?:[א-ת]{{1,2}}[{_FUSED_DAF_QUOTE}][א-ת]|[א-ת]{{1,3}}[\'׳]?)'
_PAREN_DAF_AMUD = (rf'[ \t]*[.:]|[ \t]*,?[ \t]*[רס]?ע[{_FUSED_DAF_QUOTE}][אב]'
                   rf'|[ \t]*,[ \t]*[אב][\'׳]?|[ \t]+[אב](?:[\'׳]|(?=[ \t]*[)\]]))')
# "נזירות" is the vow; two-letter abbreviations ("יב'", "עי'") are ordinary words.
_PAREN_DAF_SKIPPED_ALIASES = frozenset({'נזירות'})
# Discourse and sages' acronyms a clause may hold before a Gemara location.
_PAREN_DAF_DISCOURSE = _RELATIVE_DISCOURSE_ABBREVIATIONS | frozenset({
    'וכ"ה', 'כ"ה', 'ע"ש', 'עיי"ש', 'יעו"ש', 'וע"ש', 'ע"ע', 'וע"ע', 'ע"פ', 'עפ"י', 'א"ר', 'ת"ר',
    'ות"ר', 'דת"ר', 'ת"ש', 'ה"ה', 'וה"ה', 'אא"כ', 'כ"ש', 'וכ"ש', 'ק"ו', 'מק"ו', 'ג"ש', 'בג"ש',
    'ר"מ', 'ור"מ', 'דר"מ', 'כר"מ', 'ר"י', 'ור"י', 'דר"י', 'כר"י', 'ר"א', 'ור"א', 'דר"א', 'כר"א',
    'ר"ע', 'ור"ע', 'דר"ע', 'ר"ג', 'ור"ג', 'דר"ג', 'ר"נ', 'ור"נ', 'דר"נ', 'רשב"ג', 'ורשב"ג', 'דרשב"ג',
    'ריב"ל', 'דריב"ל', 'ר"ל', 'ור"ל', 'דר"ל', 'כר"ל', 'ב"ש', 'וב"ש', 'דב"ש', 'ב"ה', 'וב"ה', 'דב"ה',
    'ת"ק', 'דת"ק', 'כת"ק', 'יו"ט', 'ביו"ט', 'דיו"ט', 'עכו"ם', 'ע"ה', 'כה"ג', 'בה"מ', 'ביהמ"ק',
    'ג"כ', 'אע"ג', 'עכ"ל', 'עכ"ד', 'נ"ל', 'צ"ע', 'מ"ד', 'למ"ד', 'כמ"ד', 'לפ"ז', 'לפי"ז', 'עפ"ז', 'הנ"ל',
    'ענ"ד', 'לענ"ד', 'נלע"ד', 'פע"ד', 'לפע"ד', 'לפענ"ד', 'נראה"ל', 'אח"כ', 'מה"ת', 'משא"כ', 'ק"ל', 'א"ש', 'ת"ת', 'עש"ס',
    'בעה"י', 'אפ"ה', 'מה"ט', 'מ"ט', 'וק"ל',
    # Reasoning and quoting ("דאל"כ", "נלענ"ד", "אמרז"ל") that names no writer.
    'אל"כ', 'אלת"ה', 'אל"ה', 'ק"ק', 'קצ"ע', 'צע"ק', 'צל"ע', 'צע"ג', 'ה"ט', 'קי"ל', 'קיי"ל', 'קיימ"ל', 'קימ"ל',
    'קימל"ן', 'ש"ס', 'יע"ע', 'ע"ק', 'עו"ק', 'עכ"פ', 'עכ"ז', 'ה"ז', 'ז"א', 'עש"ה', 'נלענ"ד', 'נלפע"ד', 'הנלע"ד',
    'אפ"ל', 'אעפ"י', 'אעפ"כ', 'ל"ש', 'ל"מ', 'ל"ק', 'לק"מ', 'ל"ד', 'ל"נ', 'נל"פ', 'יל"ע', 'יל"פ', 'צ"ב', 'משו"ה',
    'מש"ה', 'הול"ל', 'הו"ל', 'ה"פ', 'ה"ק', 'כיו"ב', 'כי"ב', 'עפי"ז', 'עי"ז', 'כעי"ז', 'בלא"ה', 'קמ"ל', 'סד"א',
    'ה"ג', 'ה"נ', 'כ"מ', 'כד"ד', 'כה"ג', 'תכ"ד', 'קס"ד', 'דו"ק', 'כש"כ', 'מכ"ש', 'ממ"נ', 'אי"ל', 'מ"ש', 'הב"ע', 'י"א', 'י"מ', 'א"צ', 'שא"צ', 'כ"ז', 'כ"כ',
    'רז"ל', 'חכז"ל', 'אז"ל', 'אחז"ל', 'אמרז"ל', 'מרז"ל', 'משאז"ל', 'ממשאז"ל',
    # Subjects: "דשיל"מ", "ביוהכ"פ", "ס"ת".
    'הקב"ה', 'קב"ה', 'ס"ס', 'שיל"מ', 'א"י', 'ח"ל', 'חו"ל', 'ק"ש', 'ד"ת', 'מדה"ת', 'מד"ס', 'יוהכ"פ', 'יוה"כ',
    'יה"כ', 'חוה"מ', 'ס"ת', 'סת"מ', 'העכו"ם', 'כו"ע', 'זוז"ג', 'זוו"ג', 'מ"ע', 'ל"ת', 'עדל"ת', 'זא"ז', 'זל"ז',
    'שלבל"ע', 'שלב"ל', 'ת"ח', 'מעל"ע', 'תכ"ד', 'תוכ"ד', 'גזה"כ', 'גזיה"כ', 'יצה"ר', 'היצה"ר', 'עוה"ז', 'העוה"ז',
    'עוה"ב', 'זה"ז', 'שו"פ', 'קו"ח', 'גז"ש', 'א"א', 'ב"נ', 'יי"נ', 'איסוה"נ', 'שבת"ק',
    # Sages of the Talmud: "דראב"ע", "וכרשב"י".
    'ראב"ע', 'ראב"י', 'ריב"ב', 'רשב"י', 'רשב"ל', 'ראב"ש', 'ריו"ח', 'רנב"י', 'ראב"צ', 'ריב"ז', 'רבב"ח', 'ריה"ג',
})
# "אר"ח", "דאר"ש", "כדא"ר": "said Rabbi X", the Talmud's own quoting.
_PAREN_DAF_SAID_RE = re.compile(r'[ודשכ]{0,3}(?:אר"[א-ת]|א"ר|אריב"ל|ארשב"ל)')
_PAREN_DAF_DISCOURSE_PREFIXES = ('', 'ו', 'ד', 'וד', 'ש', 'וש', 'כ', 'וכ', 'ל', 'ול', 'ב', 'וב', 'מ', 'ומ')


def _paren_daf_discourse(word) -> bool:
    return bool(_PAREN_DAF_SAID_RE.fullmatch(word)) or any(
        word.startswith(p) and word[len(p):] in _PAREN_DAF_DISCOURSE for p in _PAREN_DAF_DISCOURSE_PREFIXES)


# Words that make a Gemara location out of an unprefixed tractate ("עיין כתובות (דף ז.)").
_PAREN_DAF_UNPREFIXED_LEADS = _FUSED_DAF_LEADS | _FUSED_DAF_WEAK_LEADS | frozenset({
    'ועיין', "ועי'", "וע'", 'יעויין', 'ויעויין', 'עיי"ש', 'וראה', 'עוד', 'ועוד', 'וכן', 'כן', 'גם',
    'מש"ס', 'ש"ס', 'בבלי', 'בבבלי', 'תלמוד', 'בתלמוד', 'ובגמ\'', 'ובגמרא', 'ובש"ס',
    'אסוגיא', 'אסוגיין', 'סוגיין', 'בסוגיין', 'מסוגיין', 'אהא', 'אהך', 'אההיא', 'בהאי', 'מהאי', 'כהאי',
    'עש"ס', 'בגמר', 'גמר', 'בגמרת', 'גמרת', 'דבגמר', 'תלמודין', 'בתלמודין', 'בתלמודן', 'תלמודא', 'בתלמודא',
    'ערוכה', 'ערוך', 'ערוכות',
})
# A word that belongs to one tractate's own name: "בסדר יומא", "דשחיטת חולין".
_PAREN_DAF_TITLE_HEADS = {'Yoma': re.compile(r'ו?[בדלמכ]{0,2}סדר'), 'Chullin': re.compile(r'ו?[בדלמכ]{0,2}שחיטת')}
# "בחיבורי", "בביאורנו", "בספרו": the writer's (or another's) own book on the tractate.
_PAREN_DAF_BOOK_WORD_RE = re.compile(
    r'ו?[בלמד]?(?:חיבור|חבור|ביאור|באור|פירוש|פרוש|הגהות|הגהת|חידוש|חדוש|קונטרס|ספר|מאמר|'
    r'תשובת|תשובות|דרוש|דרושי|שיעור|שיעורי|רשימות|הערות|קובץ|שו"ת|ס\'|ח"[א-ת])(?:י|ינו|נו|יו|ו|ם|ה|ם)?')
# Rishonim's works on the Rif named by a plain word ("בבעל המאור", "במלחמות", "בהשגות").
_PAREN_DAF_WORK_WORD_RE = re.compile(
    r'ו?[בדלמכ]?ה?(?:מאור|השגות|השגת|עיטור|אשכול|ראבי"ה|ראב"ן|תום\'|אסיפת|אסיפה)|ו?ב?ה?מלחמות')
_PAREN_DAF_AUTHOR_BOOKS = frozenset({'המאור', 'העיטור', 'התרומה', 'התרומות', 'הלכות', 'הטורים', 'העקידה',
                                     'הערוך', 'המכתם', 'האשכול', 'המנהיג', 'השאלתות', 'הנתיבות', 'העיקרים'})
_PAREN_DAF_WRITING_RE = re.compile(
    r'ו?[דכשמה]{0,2}(?:כתב|כתבו|כותב|כתבתי|כתבנו|פירש|פירשו|פרש|פרשו|מפרש|מפרשים|פי\'|ביאר|ביארו|'
    r'באר|בארו|הגיה|הגיהו|העיר|העירו|הקשה|הקשו|תירץ|תירצו|השיג|השיגו|צידד|דקדק|דקדקו|מש"כ|כמש"כ)')
_PAREN_DAF_EDGE_RE = re.compile(r'ו?ד?[בדמ]?(?:ריש|רישא|ראש|תחלת|תחילת|סוף|שלהי|שילהי)')
_PAREN_DAF_BAVLI_MARK_RE = re.compile(r'בבלי|ש"ס דילן|ש"ס דידן|תלמודא דידן|תלמוד שלנו|גמ\' דידן')


def _paren_daf_other_tractate(word, aliases, prefixes=_PHRASE_WORD_PREFIXES):
    return any(stem in aliases for stem in [word, *_phrase_unprefixed(word, prefixes)])


def _paren_daf_clause(content, start):
    """(words of the clause before ``start`` in printed order, what ended it).

    The clause runs back to punctuation, a bracket or a comma, at most 8 words.
    """
    window = max(0, start - _FUSED_DAF_LEAD_WINDOW)
    words = _fused_daf_words(content[window:start])
    if window and words:
        words = words[1:]
    clause, boundary = [], 'start'
    for word in reversed(words):
        if len(clause) == 8:
            boundary = 'long'
            break
        if re.fullmatch(r'[(\[][א-ת]{2,}[)\]]', word):
            continue  # "סוף (פרק) מסכת": an editor's one-word addition
        if re.fullmatch(r'[(\[][א-ת]+["\'][א-ת]?[)\]]', word) and (
                _fused_daf_owner(word.strip('()[]')) or _PHRASE_WRITER_RE.match(word.strip('()[]'))):
            clause.append(word.strip('()[]'))  # "וכן כתב [רש"י]": the editor names the writer
            boundary = 'stop'
            break
        if word in ('(', '['):
            boundary = 'open'
            break
        if re.search(r'[.:;)\]]$', word):
            boundary = 'stop'
            break
        if word.endswith(','):
            boundary = 'comma'
            break
        added = re.sub(r'^([(\[])([א-ת]{1,2})[)\]](?=[א-ת])', r'\2', word)  # "[ב]פ"ק": an editor's letter
        bare = added.strip('()[],')
        if not bare:
            continue
        clause.append(bare)
        if re.match(r'[(\[]', added):
            boundary = 'open'
            break
    clause.reverse()
    return clause, boundary


_PAREN_DAF_GEMARA_GENRES = _PHRASE_GENRES - {"משנה", "משנת", "מתני'", "מתניתין"}


def _paren_daf_owned_word(word, own=frozenset()):
    """A writer, a work, a self-reference, a writing verb or an unknown acronym."""
    stem = word[1:] if word.startswith('ו') and len(word) > 2 else word
    if (word in _FUSED_DAF_LEADS or stem in _FUSED_DAF_LEADS or _paren_daf_discourse(word)
            or stem in ('תשובה', 'שיעור') or re.fullmatch(r'ו?(?:כד|ד|כ)?מפרש', word)
            or any(t in _PAREN_DAF_GEMARA_GENRES for t in _phrase_unprefixed(word, _PHRASE_GENRE_PREFIXES))):
        return False  # "ובש"ס", "בגמ'", "מהא", "וא"כ", "כדמפרש": the Talmud itself or discourse
    if (_fused_daf_owner(word) or is_self_writing(word) or _PAREN_DAF_BOOK_WORD_RE.fullmatch(word)
            or _PAREN_DAF_WRITING_RE.fullmatch(word) or _PAREN_DAF_WORK_WORD_RE.fullmatch(word)):
        return True
    if re.search(r'[א-ת]["״][א-ת]', word):
        letters = re.sub(r'[^א-ת]', '', word)
        return not (_paren_daf_discourse(word) or word in _FUSED_DAF_LEADS or word in _FUSED_DAF_WEAK_LEADS
                    or _PHRASE_ORDINAL_LOCATOR_RE.match(word) or _PHRASE_LOCATOR_RE.match(word)
                    or _paren_daf_other_tractate(word, own)
                    or _is_canonical_numeral(letters)
                    or any(t in _PHRASE_GENRES for t in _phrase_unprefixed(word, _PHRASE_GENRE_PREFIXES)))
    return False


def _paren_daf_unknown_acronym(word) -> bool:
    """An acronym _paren_daf_owned_word rejects only for being unknown ("ובדמ"י").

    It may still be ordinary discourse, so a quotation's proof can accept the address.
    With the article, or after "see (in)", it names a writer or a book ("הפ"י", "עברא"ש", "וער"ן"): never.
    """
    if _fused_daf_owner(re.sub('^ו?ע(?=[א-ת])', '', word)):
        return False
    return bool(re.search(r'[א-ת]["״][א-ת]', word)) and not (
        re.match(r'ו?[דכשבלמ]{0,2}ה[א-ת]+["״]|ו?[א-ת]?מהר|ו?[א-ת]?מוהר|ו?עי?ב(?!ש["״]ס|ו["״]?ז|ז["״]ל)[א-ת]*["״]', word) or _fused_daf_owner(word) or is_self_writing(word)
        or _PHRASE_WRITER_RE.match(word) or _PAREN_DAF_BOOK_WORD_RE.fullmatch(word)
        or _PAREN_DAF_WRITING_RE.fullmatch(word) or _PAREN_DAF_WORK_WORD_RE.fullmatch(word))


def _paren_daf_author_title(words, i) -> bool:
    """"בעל המאור", "בעל העיטור": a rishon named by his book; "מדברי X": someone's words."""
    if re.fullmatch(r'ו?[בדלמכ]?בעל', words[i]) and i + 1 < len(words) and words[i + 1] in _PAREN_DAF_AUTHOR_BOOKS:
        return True
    if re.fullmatch(r'ו?[בדלמכ]?דברי', words[i]) and i + 1 < len(words):
        nxt = words[i + 1]
        return not (nxt in _FUSED_DAF_LEADS or _paren_daf_discourse(nxt) or nxt in ('חז"ל', 'רז"ל', 'הגמ\'', 'הגמרא', 'הש"ס')
                    or any(t in _PAREN_DAF_GEMARA_GENRES for t in _phrase_unprefixed(nxt, _PHRASE_GENRE_PREFIXES)))
    return False


# The Talmud's own voice in a clause: a writer named before it cites the Gemara
# ("הקשו התוס' מהא דתנן בב"מ (דף ז.)").
_PAREN_DAF_QUOTING_RE = re.compile(
    r'ו?(?:[כד]|כד|מד|מהא?ד|ד?ב?ה?א ד)?(?:אמרינן|אמרי\'|תנן|תניא|גרסינן|גרסי\'|איתא|אי\'|אמרו|דרשינן|ילפינן)')
# The same right after the bracket: "(דף ז.) גבי ...", "(ל"ט) דאמרינן ...", "(ו.) אמר רבא".
_PAREN_DAF_GEMARA_AFTER_RE = re.compile(
    r'[\s)\].,:]*(?:<[^<>]*>[\s)\].,:]*)*(?:ו?[כד]?(?:אמרינן|אמרי[\'׳]|קאמר|תנן|תניא|תני|פריך|מקשה|מקשינן|משני|גרסינן|גרסי[\'׳]|'
    r'איתא|אי[\'׳]|בעי|מיבעיא|איבעיא|דריש|דרשינן|מייתי|פליגי|אמרו)|ו?גבי|ת["״”]ר|ת["״”]ש|ו?ד?א["״”]ר|'
    r'ו?[כד]?אמר (?:רב|רבי|רבא|רבה|אביי|שמואל|עולא|ר[\'׳]|ריש|מר|ליה))(?![א-ת])')
_PAREN_DAF_AFTER_WRITING_RE = re.compile(
    r'ו?(?:כתב|כתבו|הקשה|הקשו|פירש|פירשו|פי\'|תירץ|תירצו|העיר|העירו|השיג|השיגו|האריך|האריכו|כ\'|מ"ש)')


def _paren_daf_owned_after(content, end) -> bool:
    """A writer's verb ("(דף ד') הקשו התוס'") or an editor's corrected page ("(דף כ"ב) [דף כ"ד]") follows."""
    tail = _QUOTE_HTML_TAG_RE.sub(' ', content[end:end + 80])
    if re.match(r'\s*\[\s*(?:דף|ד[\'׳]|צ"ל|צריך לומר)?\s*[א-ת]{1,3}["״\']?[א-ת]?[\'׳]?\s*(?:[.:]|ע["״][אב])?\s*\]', tail):
        return True
    words = _fused_daf_words(tail)
    if any(re.search(r"ד(?:''|\")ה", w) for w in words[:3]):
        return True  # "ד''ה": a caption spelled with two gereshes
    return bool(words and _PAREN_DAF_AFTER_WRITING_RE.fullmatch(words[0].strip('(),;:.[]')))


def _paren_daf_list_owned(content, start, depth=3) -> bool:
    """Whether a list this address continues ("התוס' בבכורות (דף כ') וקידושין (דף ל')") has a writer."""
    head = re.search(rf'[)\]][\s,;]*(?:{_QUOTE_HTML_TAG}[\s,;]*)*$', content[:start])
    if head is None or depth == 0:
        return False
    close = head.start()
    opener = content.rfind('(' if content[close] == ')' else '[', max(0, close - 60), close)
    if opener < 0:
        return False
    clause, _ = _paren_daf_clause(content, opener)
    if any(_paren_daf_owned_word(w) and not re.search(r'[א-ת]["״][א-ת]', w) or _paren_daf_author_title(clause, i)
           for i, w in enumerate(clause)):
        return True
    if not clause or not clause[0].startswith('ו'):
        return False
    at = content.rfind(clause[0], 0, opener)
    return at >= 0 and _paren_daf_list_owned(content, at, depth - 1)


# "בשני של סנהדרין", "בג' של יומא", "באחרון של תמורה": a chapter's number.
_PAREN_DAF_OF_CHAPTER = {word: i for i, words in enumerate((
    ('ראשון', "א'"), ('שני', "ב'"), ('שלישי', "ג'"), ('רביעי', "ד'"), ('חמישי', "ה'"), ('ששי', 'שישי', "ו'"),
    ('שביעי', "ז'"), ('שמיני', "ח'"), ('תשיעי', "ט'"), ('עשירי', "י'"))) for word in words}
_PAREN_DAF_OF_CHAPTER['אחרון'] = -1
# Sages whose saying ends at its place: "אמר רבא מכות (ו.)", "כר' מאיר ב"ק (דף ז.)".
_PAREN_DAF_SAGES = frozenset("""רבא אביי רבה רבינא שמואל לוי עולא רב רבי""".split())
_PAREN_DAF_SAGE_NAMES = frozenset("""
    חנינא פפא יוסף אבא יהושע אסי אמי יוחנן אשי חמא זירא אהבה חייא הונא חסדא נחמן ששת כהנא אלעזר אליעזר עקיבא
    מאיר יהודה שמעון יוסי ישמעאל טרפון אבהו לוי יצחק דימי רבין אדא גידל המנונא זביד אחא נתן""".split())


def _paren_daf_sage_said(clause) -> bool:
    """Whether the clause ends with a sage of the Talmud ("אמר רבא", "לר' מאיר", "בר חנינא")."""
    last = clause[-1]
    if any(last.startswith(p) and last[len(p):] in _PAREN_DAF_SAGES for p in ('', 'ד', 'כ', 'ל', 'וכ', 'ול')):
        return True
    return len(clause) > 1 and last in _PAREN_DAF_SAGE_NAMES and re.fullmatch(
        r"ו?[דכלמ]?(?:ר'|רב|רבי|בר|בן|א\"ר|אר\")", clause[-2]) is not None


def _paren_daf_sequence_owned(content, start) -> bool:
    """Whether the sentence of a comma list ("יבמות (ל.), גיטין (ה:)") names a writer or an unknown acronym."""
    window = max(0, start - 240)
    head = _QUOTE_HTML_TAG_RE.sub(' ', content[window:start])
    cut = max((m.end() for m in re.finditer(r'[.:](?=\s)', head)), default=0)
    if not cut and window:
        return True  # a list longer than the window: its head is unknown
    words = [w.strip('()[],;:.') for w in _fused_daf_words(head[cut:])]
    words = [w for w in words if w]
    return any(_paren_daf_owned_word(w) or _paren_daf_author_title(words, i) for i, w in enumerate(words))


# "ההוא דב"ק", "בעובדא דכתובות", "מהך דאיסי דב"ק": a noun that a tractate's place defines.
_PAREN_DAF_PLACE_NOUN = (r'ו?[דבכלמ]{0,2}ה?(?:הוא|היא|ההוא|ההיא|הך|עובדא|סוגיא|סוגי\'|סוגיות|איבעיא|בעיא|ברייתא|מתניתא|מימרא|'
                         r'קרא|דרשא|סתמא|פלוגתא|מחלוקת|רישא|סיפא|אגדתא|אגדה|מעשה|קושיא|קושית|קושיית|לישנא)')


def _paren_daf_lead(content, start, prefix, title, alias_map, *, bare_mas=False):
    """The clause before a tractate cited by a daf-only bracket, or None to abstain.

    Returns (clause words in printed order, chapter-phrase words, edge, doubt): the
    chapter phrase ("בפ"ב", "בפרק המוכר את הבית") is left for the caller to check
    against the daf; edge is "first"/"last" for "בריש"/"בסוף" the tractate, or the
    index of a chapter named by its number ("בשני של"). ``doubt``
    says the words neither prove nor exclude the reading ("אנא סוטה (מ"ט א')", an
    unknown acronym, a second tractate): only a quotation from the daf accepts it.
    """
    clause, boundary = _paren_daf_clause(content, start)
    own = alias_map[title]
    others = alias_map['']
    # "בפירקא קמא דסנהדרין", "בפרק בת' דביצה": the Aramaic and shortened spellings.
    if len(clause) > 1 and clause[-1] in ('פירקא', 'פרקא') and _PAREN_DAF_EDGE_RE.fullmatch(clause[-2]):
        clause = clause[:-1]  # "בריש פירקא דיבמות (דף ו)" names no chapter
    clause = [re.sub(r"^(ו?ד?[בדמ]?)פי?רקא$", r'\1פרק', w) for w in clause]
    clause = ["בתרא" if w in ("בת'", "בתר'") or w == 'אחרון' and i and _PHRASE_LOCATOR_RE.match(clause[i - 1]) else "קמא" if w == "קמ'" else w for i, w in enumerate(clause)]
    # From the Talmud's own voice on ("כדאמרינן ב...", "בגמ' ב...") the words are its place.
    quoting = max((i for i, w in enumerate(clause) if _PAREN_DAF_QUOTING_RE.fullmatch(w)), default=-1)
    located = max((i for i, w in enumerate(clause) if w in _FUSED_DAF_LEADS or any(
        t in _PAREN_DAF_GEMARA_GENRES for t in _phrase_unprefixed(w, _PHRASE_GENRE_PREFIXES))), default=-1)
    chapter_at, doubt = None, False
    for i, word in enumerate(clause):
        if i < quoting:
            continue
        if _paren_daf_author_title(clause, i):
            return None  # "בעל המאור"
        if (i + 1 == len(clause) or _PHRASE_LOCATOR_RE.match(clause[i + 1])) and (
                re.fullmatch('ו?[בדלמכ]?אלפסי?|ו?ש?כ"כ', word) or word == 'מ"ש' and i and re.fullmatch(
                    "ו?(?:עיין|עיי?'|ע'|יעויי?ן|ראה)", clause[i - 1])):
            # "וכ"כ באלפס במסכת קדושין [ד' ס"ו]", "כתבו התוספות ... וכ"כ בפ' התכלת (דף מ"ט)",
            # "עי' מ"ש בסוכה (כ ע"ב), שהארכתי": the writer's own words there.
            return None
        if _paren_daf_owned_word(word, own):
            if re.fullmatch(r"ו?ד?[בדמכ]?ה?(?:משנה|משנת|מתני'|מתניתין)", word):
                # "משנה בסוף סוכה (דף נ"ו)": the mishnah, by its place in the Gemara; not
                # "כסף משנה", "משנה ראשונה", "משנת חיים", which are works.
                if word.endswith('משנת') or i and not (
                        clause[i - 1] in _FUSED_DAF_LEADS or _paren_daf_discourse(clause[i - 1])) and (
                        word == 'משנה') or i + 1 < len(clause) and re.fullmatch(
                        'תורה|ברורה|למלך|ראשונה|אחרונה|שלמה|הלכה|סדורה', clause[i + 1]):
                    doubt = True
            elif not _paren_daf_unknown_acronym(word):
                return None  # "בחת"ס", "הט"א", "רש"י": another work or writer
            elif i > located:
                doubt = True
        pair = i + 1 < len(clause) and _paren_daf_other_tractate(f'{word} {clause[i + 1]}', others - own)
        if pair or _paren_daf_other_tractate(word, others - own):
            # Another tractate right before this one is a list ("בשבת ובכתובות (דף ז.)"), or
            # the owner of a chapter's name; one further back is another citation's.
            if i + (2 if pair else 1) == len(clause) or not re.match('[בדמכ]', prefix):
                doubt = True
        if chapter_at is None and (_PHRASE_LOCATOR_RE.match(word) or _PHRASE_ORDINAL_LOCATOR_RE.match(word)
                                   or _PAREN_DAF_EDGE_RE.fullmatch(word)) and not (
                word == 'דריש' and any(map(_PHRASE_LOCATOR_RE.match, clause[i + 1:]))):  # "קא דריש בפרק קמא"
            chapter_at = i
    item = clause[0] if clause else None
    list_item = (prefix.startswith('ו') if item is None else item.startswith('ו') and bool(
        _PHRASE_LOCATOR_RE.match(item) or _PHRASE_ORDINAL_LOCATOR_RE.match(item)
        or _PAREN_DAF_EDGE_RE.fullmatch(item) or _paren_daf_other_tractate(item, own)))
    if list_item and _paren_daf_list_owned(content, start - sum(
            len(w) + 1 for w in clause) if clause else start):
        return None  # "לשיטת התוס' בבכורות (דף כ') וקידושין (דף ל')": the list's writer owns it
    if bare_mas and clause and not (
            clause[-1] in _PAREN_DAF_UNPREFIXED_LEADS or clause[-1].lstrip('ו') in _PAREN_DAF_UNPREFIXED_LEADS
            or _paren_daf_discourse(clause[-1]) or _PAREN_DAF_EDGE_RE.fullmatch(clause[-1])
            or _PHRASE_LOCATOR_RE.match(clause[-1]) or _PHRASE_ORDINAL_LOCATOR_RE.match(clause[-1])):
        return None  # "בתפארת יוסף מס' שבת (פח:)": a book on the tractate
    chapter, edge = None, None
    if chapter_at is not None:
        chapter = clause[chapter_at:]
        if len(chapter) == 1 and _PAREN_DAF_EDGE_RE.fullmatch(chapter[0]):
            chapter, edge = None, ('first' if re.search(r'ריש|ראש|תח', chapter[0]) else 'last')
    elif clause and prefix.endswith('ד') and not (
            clause[-1] in _PAREN_DAF_UNPREFIXED_LEADS or clause[-1].lstrip('ו') in _PAREN_DAF_UNPREFIXED_LEADS
            or any(t in _PHRASE_GENRES for t in _phrase_unprefixed(clause[-1], _PHRASE_GENRE_PREFIXES))
            or re.fullmatch(_PAREN_DAF_PLACE_NOUN, clause[-1])):
        # "בהמוכר את הבית דב"ב": a construct head that is not a known lead may
        # be a chapter (checked by the caller) or a work ("בפני יהושע דכתובות").
        head = []
        for word in reversed(clause):
            if (word in _PAREN_DAF_UNPREFIXED_LEADS or word.lstrip('ו') in _PAREN_DAF_UNPREFIXED_LEADS
                    or any(t in _PHRASE_GENRES for t in _phrase_unprefixed(word, _PHRASE_GENRE_PREFIXES))
                    or re.fullmatch(_PAREN_DAF_PLACE_NOUN, word)):
                break
            head.insert(0, word)
        chapter = head
    if clause and clause[-1] == 'של' and len(clause) > 1:
        # "ממה שאמרו בשני של ערכין [דף י' ע"ב]"
        number = re.sub(r"^ו?ש?[בדמ]?(?=[א-ת]{2}|[א-י]')", '', clause[-2])
        if number in _PAREN_DAF_OF_CHAPTER:
            return clause, None, _PAREN_DAF_OF_CHAPTER[number], doubt
    if title == 'Pesachim' and clause and re.fullmatch('ו?[בדמכ]?ערבי', clause[-1]):
        return clause, None, 9, doubt  # "בערבי פסחים (דף ק"ו)": its tenth chapter
    if not prefix.strip('ו') and chapter is None and edge is None:
        # An unprefixed tractate is a location only after a lead word or a new sentence.
        last = clause[-1] if clause else None
        if last is None:
            if boundary == 'comma' and re.search(r'[)\]][\s,;]*(?:<[^<>]*>[\s,;]*)*$', content[max(0, start - 60):start]):
                # "יבמות (ל.), גיטין (ה:)": the next item of a list of addresses.
                doubt = doubt or _paren_daf_sequence_owned(content, start)
            elif boundary not in ('start', 'stop', 'open'):
                doubt = True
        elif title in _PAREN_DAF_TITLE_HEADS and _PAREN_DAF_TITLE_HEADS[title].fullmatch(last):
            pass  # "בסדר יומא", "דשחיטת חולין"
        elif re.fullmatch(r"ו?[בדמכש]{0,2}(?:מסכת?|מסכת|גמ|גמר)'?", last) or last in ('דילן', 'דידן') or (
                _paren_daf_sage_said(clause)):
            pass  # "במסכת' יומא", "מש"ס דילן חולין", "אמר רבא מכות"
        elif not (last in _PAREN_DAF_UNPREFIXED_LEADS or last.lstrip('ו') in _PAREN_DAF_UNPREFIXED_LEADS
                  or any(t in _PHRASE_GENRES for t in _phrase_unprefixed(last, _PHRASE_GENRE_PREFIXES))):
            doubt = True
    return clause, chapter, edge, doubt


@functools.lru_cache(maxsize=4)
def _paren_daf_pattern(books):
    """(regex, alias -> title, title -> its aliases (and '' -> every alias))."""
    names = {}
    every = {}
    for title, aliases in books:
        for alias in aliases:
            plain = _plain_quotes(alias)
            letters = re.sub(r'[^א-ת]', '', plain)
            if _NIQQUD_RE.search(alias) or plain in _PAREN_DAF_SKIPPED_ALIASES:
                continue
            if plain.endswith("'") and len(letters) < 3:
                continue  # "עי'", "כר'", "בר'": ordinary words far more often than a tractate
            every.setdefault(title, set()).add(plain)
            if plain.startswith('מסכת'):
                continue
            names.setdefault(plain, set()).add(title)
    names = {alias: titles.pop() for alias, titles in names.items() if len(titles) == 1}

    def spelled(alias):
        escaped = re.escape(alias).replace(r'\ ', r'[ \t]+').replace(r'\-', r'[ \t\-]+')
        return escaped.replace('"', f'[{_FUSED_DAF_QUOTE}]').replace("'", "['׳]")
    alternation = '|'.join(spelled(alias) for alias in sorted(names, key=len, reverse=True))
    regex = re.compile(
        rf'(?<![א-ת{_FUSED_DAF_QUOTE}\'׳])(?P<prefix>ו?(?:[דכ]?[בדמ]|כ)?)(?P<mas>(?:מסכתא?|מס[\'׳])[ \t]*)?'
        rf'(?P<name>{alternation})(?P<gap>(?:[ \t]|<[^<>]{{0,80}}>){{0,6}})(?P<open>[(\[])[ \t]*'
        rf'(?P<page>דף[ \t]*|ד[\'׳][ \t]*)?(?P<num>{_PAREN_DAF_NUMERAL})(?![א-ת{_FUSED_DAF_QUOTE}])'
        rf'(?P<amud>{_PAREN_DAF_AMUD})?[ \t]*\.?[ \t]*(?P<close>[)\]])')
    lookup = {re.sub(r'\s+', ' ', alias): title for alias, title in names.items()}
    alias_map = {title: frozenset(a for a in aliases) for title, aliases in every.items()}
    alias_map[''] = frozenset(a for aliases in every.values() for a in aliases)
    return regex, lookup, alias_map


# A daf-only bracket with a printed page word or amud ("(דף ז)", "[סג.]", "(כ"ח ב')").
_PAREN_DAF_PREFILTER_RE = re.compile(
    rf'[(\[][ \t]*(?:(?:דף|ד[\'׳])[ \t]*{_PAREN_DAF_NUMERAL}(?![א-ת{_FUSED_DAF_QUOTE}])(?:{_PAREN_DAF_AMUD})?'
    rf'|{_PAREN_DAF_NUMERAL}(?![א-ת{_FUSED_DAF_QUOTE}])(?:{_PAREN_DAF_AMUD}))[ \t]*\.?[ \t]*[)\]]')


_PAREN_DAF_BARE_AMUD_RE = re.compile(r'[ \t]+[אב]')
_PAREN_DAF_MAX_CHAPTERS = 24  # Shabbat's: a larger bare number is no chapter


def _paren_daf_bare_number(match) -> bool:
    """"(ס"ד)", "(נא א)": a number with neither a page word nor a printed amud mark."""
    return not match['page'] and (not match['amud'] or _PAREN_DAF_BARE_AMUD_RE.fullmatch(match['amud']) is not None)


_PAREN_DAF_CHAPTER_LIKE_RE = re.compile(r'[(\[][ \t]*פ(?:["״”]([א-ט])|[\'׳])[ \t]*[)\]]$')
_PAREN_DAF_PLAIN_NUMBER_RE = re.compile(r'[(\[][ \t]*((?!פ)(?:[א-ת]{1,2}["״”][א-ת]|[א-ת][\'׳]?))[ \t]*[)\]]')


def _paren_daf_chapter_like(content, start, end, chapters) -> bool:
    """"בסנהדרין [פ"ב]": daf 82, or the second chapter.

    Not when the tractate has no such chapter, or the line prints another bare number
    that no chapter reaches ("חולין (ק"ה) ... יומא (פ"ו)"). An amud settles it: "(פ"ח א')".
    """
    match = _PAREN_DAF_CHAPTER_LIKE_RE.search(content, start, end)
    if match is None or match[1] and chapters and _numeral(match[1]) > len(chapters):
        return False
    for other in _PAREN_DAF_PLAIN_NUMBER_RE.finditer(content, max(0, start - 1500), end + 1500):
        letters = re.sub(r'[^א-ת]', '', other[1])
        if _is_canonical_numeral(letters) and _numeral(letters) > _PAREN_DAF_MAX_CHAPTERS:
            return False
    return True


def _paren_daf_marker_neighbour(content, match, daf) -> bool:
    """Whether the line also holds the bare number before or after this one: a run of note markers."""
    return any(_numeral(re.sub(r'[^א-ת]', '', m[1])) in (daf - 1, daf + 1)
               for m in re.finditer(r'[(\[][ \t]*([א-ת]{1,3}|[א-ת]{1,2}["״”][א-ת])[ \t]*[)\]]',
                                    content[max(0, match.start() - 2000):match.end() + 2000]))


# The same with a bare number of two letters or from ten up ("(ס"ד)", "[נ]").
_PAREN_DAF_WIDE_PREFILTER_RE = re.compile(
    rf'[(\[][ \t]*(?:(?:דף|ד[\'׳])[ \t]*)?{_PAREN_DAF_NUMERAL}(?![א-ת{_FUSED_DAF_QUOTE}])(?:{_PAREN_DAF_AMUD})?'
    rf'[ \t]*\.?[ \t]*[)\]]')


def paren_daf_sites(content, books, in_range):
    """Code-point (start, end, title, daf, side, lead) of each "<tractate> (<daf>)".

    ``books`` is ((title, aliases), ...); ``in_range(title, daf)`` says whether the
    daf exists. ``side`` is 'א'/'ב' for a printed amud, else None (the whole daf).
    ``lead`` is :func:`_paren_daf_lead`'s (clause, chapter phrase, edge, doubt) for
    the caller's chapter, work and quotation checks. A bare number ("(ס"ד)", "(נא א)")
    is read too: :func:`_paren_daf_bare_number` says when it needs a quotation.
    """
    if '(' not in content and '[' not in content or not _PAREN_DAF_WIDE_PREFILTER_RE.search(content):
        return []
    regex, lookup, alias_map = _paren_daf_pattern(books)
    found = []
    for match in regex.finditer(content):
        title = lookup.get(re.sub(r'[\s\-]+', ' ', _plain_quotes(match['name'])).replace('”', '"'))
        if title is None:
            continue
        address = _paren_daf_address(match, page_needed=False)
        if address is None or not in_range(title, address[0]):
            continue
        daf, side = address
        if _fused_daf_owned_after(content, match.end()) or _paren_daf_owned_after(content, match.end()):
            continue  # "(דף ז.) בתוס' ד"ה", "(דף ד') הקשו התוס'": the commentary's words
        lead = _paren_daf_lead(content, match.start(), match['prefix'] + (match['mas'] and 'ב' or ''),
                               title, alias_map, bare_mas=bool(match['mas'] and not match['prefix']))
        if lead is None:
            continue
        if _paren_daf_bare_number(match):
            if daf < 10 or '<sup' in match['gap']:
                continue  # "(ז)": far more often a chapter or a note; "חולין <sup>(ס)</sup>" is a note's mark
            clause, chapter, edge, doubt = lead
            if (title in _PAREN_DAF_COMMON_TITLES or daf <= _PAREN_DAF_MAX_CHAPTERS
                    or _paren_daf_marker_neighbour(content, match, daf)):
                doubt = True
            lead = clause, chapter, edge, doubt
        found.append((match.start(), match.end(), title, daf, side, lead))
    return found


def _paren_daf_amud_label(index: int) -> str:
    return f"{(index + 1) // 2}{'a' if index % 2 else 'b'}"


def paren_daf_misnumbered(content, end, ref, chapter, ref_factory, stop=None) -> bool:
    """Whether the words quoted after the address sit elsewhere in its chapter, not on its daf.

    "בפרק כל הגט (דף כ"ז) הכותב טופסי גיטין": the writer's (or printer's) page is off;
    the Mishnah is on 26a. The quotation must hold no run on the daf or the amud on
    either side of it, and prove itself (quote_evidence) in the chapter.
    """
    if chapter is None or ref_factory is None or not _quote_narrowable(ref):
        return False
    tokens = quote_after_citation(content, end, stop)
    if sum(1 for token in tokens if token is not None and token[1]) < _QE_PROOF:
        return False
    first, last = ref.sections[0], ref.toSections[0]
    lo, hi = max(chapter.sections[0], first - 1), min(chapter.toSections[0], last + 1)
    try:
        window = ref_factory(f"{ref.index.title} {_paren_daf_amud_label(lo)}-{_paren_daf_amud_label(hi)}"
                             if lo != hi else f"{ref.index.title} {_paren_daf_amud_label(lo)}")
    except Exception as error:
        if not _is_input_error(error):
            raise
        return False
    if _qe_holds_run(tokens, window):
        return False
    return quote_evidence(tokens, chapter).proves


def _has_title_trie(linker) -> bool:
    return callable(getattr(getattr(linker, '_ref_resolver', None), 'get_ref_part_title_trie', None))


def _talmud_or_mishnah_itself(index) -> bool:
    """A tractate of the Mishnah, the Tosefta or either Talmud, not a work on one."""
    categories = list(getattr(index, 'categories', None) or ())
    return (categories[:1] in (['Mishnah'], ['Tosefta'], ['Talmud']) and getattr(index, 'dependence', None) is None
            and not getattr(index, 'base_text_titles', None)
            and not any(re.search('Rishonim|Acharonim|Commentary', c) for c in categories))


def clause_names_a_work(linker, words, tractate=None) -> bool:
    """Whether two or three adjoining words spell the full title of a work other than a tractate.

    "בפני יהושע בכתובות (דף ז.)": an acharon's book located by the daf it comments
    on. Single words are left to the closed lists (_paren_daf_owned_word): many are
    also the opening of some title ("בית", "אור").
    """
    if not _has_title_trie(linker):
        return False
    from sefaria.model.linker.ref_part import LEAF_TRIE_ENTRY

    trie = linker._ref_resolver.get_ref_part_title_trie()
    words = [_NIQQUD_RE.sub('', w) for w in words]
    for n in (3, 2):
        for i in range(len(words) - n + 1):
            window = words[i:i + n]
            for variant in {" ".join([first, *window[1:]]) for first in _phrase_unprefixed(window[0])}:
                if not variant or len(variant.split()) != n:
                    continue
                titles, _ = trie.get_continuations(variant, allow_partial=False)
                if not titles or LEAF_TRIE_ENTRY not in titles:
                    continue
                for node in titles[LEAF_TRIE_ENTRY]:
                    try:
                        index = node.ref().index
                    except Exception:
                        continue
                    if _talmud_or_mishnah_itself(index):
                        continue  # "במסכת סוטה" is also Mishnah Sotah's title, "פרק החליל" a chapter's
                    if not _bavli_tractate_itself(index) or (tractate and index.title != tractate):
                        return True
    return False


# Commentaries on the tractates that Sefaria does not hold: "נסתפק בכפות תמרים בר"ה (דף ל"ב ע"ב)".
_PAREN_DAF_SERIES = frozenset((
    'כפות תמרים', 'תורת חיים', 'קרן אורה', 'ברכת הזבח', 'פנים מאירות', 'בכור שור', 'מגיני שלמה', 'מרומי שדה',
    'אור חדש', 'מנחת אהרן', 'ראש יוסף', 'מחנה אפרים', 'בית לוי'))


@functools.lru_cache(maxsize=1)
def _commentary_series_names():
    """The two- and three-word names of the works the library splits by the book explained:
    "פני יהושע" of "פני יהושע על כתובות", "שער המלך" of "שער המלך על משנה תורה"."""
    try:
        from sefaria.model import library
        titles = library.full_title_list('he')
    except (ModuleNotFoundError, AttributeError):
        return _PAREN_DAF_SERIES
    names = (_NIQQUD_RE.sub('', _plain_quotes(title)).partition(' על ') for title in titles)
    # "קדשי בדק הבית בפ"ק דזבחים", "באיזהו מקומן בזבחים [נ"ו א']": the Talmud's own terms.
    return _PAREN_DAF_SERIES.union(name for name, on, _ in names if on and len(name.split()) in (2, 3)) - {
        'בדק הבית', *_paren_chapter_table()}


def _paren_daf_series_named(clause, address='', tractates=()) -> bool:
    """"וכמ"ש בפני יהושע במס' ר"ה [טז:]": clause_names_a_work knows only a whole title.

    Only right before the address, or before "על מסכת ...": these names are also plain words ("למראית העין",
    "תמימים לבדק הבית ... בכריתות").
    """
    names = _commentary_series_names() if len(clause) > 1 else ()
    source = re.match(r'ו?(?:מ|דב)([^(\[<]+)', _plain_quotes(address))
    if not names or source and source[1].strip() in tractates:
        return False  # "ראיית הקצות החושן מבבא בתרא [קנ"א ע"ב]": he argues from the Gemara
    address = next((i for i, w in enumerate(clause) if _PHRASE_LOCATOR_RE.match(w) or _PHRASE_ORDINAL_LOCATOR_RE.match(w)
                    or _PAREN_DAF_EDGE_RE.fullmatch(w)), len(clause))
    return any(
        ' '.join([first, *clause[at - n + 1:at]]) in names
        for at in (address, *(i for i in range(address) if clause[i] == 'על')) for n in (2, 3) if n <= at
        for first in {clause[at - n], *_phrase_unprefixed(clause[at - n]), re.sub('^ו?[בדלמכש]?ה', '', clause[at - n])})


_PAREN_DAF_RIF_SOURCE_RE = re.compile(r'נמוקי יוסף|נימוקי יוסף|רי"ף|שלטי הגבורים|המאור|מלחמת|מלחמות|רא"ש|מרדכי')
_PAREN_DAF_YERUSHALMI_SOURCE_RE = re.compile(r'ירושלמי|ירושלים')
_PAREN_DAF_MISHNAH_SOURCE_RE = re.compile(r'משנ(?:ה|יות)(?! תורה)|מתני')


def _paren_daf_book_before(clause) -> bool:
    """"ועיין בהפלאה כתובות (דף ז)": a word that may be a book's name, not the Talmud's."""
    return bool(clause) and (re.fullmatch('ו?[בל][א-ת]{3,}', clause[-1]) is not None or any(
        re.fullmatch(r"ו?(?:עיין|עי'|ע'|עיי'|יעוין|יעויין|ויעי'|ראה)", w) for w in clause[-4:]))


def _paren_daf_quoted(content, start, end, ref, stop) -> bool:
    """Whether the words beside the address prove themselves on the printed daf."""
    return (quote_evidence(quote_after_citation(content, end, stop), ref).proves
            or quote_evidence(quote_before_citation(content, start), ref, anchored="free").proves)


def paren_daf_citations(content, taken, ref_factory, *, linker=None, source_title='', source_ref=None):
    """(start, end, Ref) of each proven "<tractate> (<daf>)" or "פרק <name> (<daf>)".

    ``taken``: code-point spans of the line's citations that keep their own reading
    (paren_daf_blocking_spans); a failed or ambiguous one does not block (its parts are
    re-read here from the text). Rebuilt addresses never enter the "שם" history.

    A reading the words before the bracket leave in doubt (an unprefixed tractate after
    an ordinary word, a chapter that does not hold the daf, a Rif-paged source) is
    accepted only when the words quoted beside it are on the printed daf.
    """
    if ref_factory is None or not _PAREN_DAF_WIDE_PREFILTER_RE.search(content):
        return []
    title_text = source_title or ''
    categories = list(getattr(getattr(source_ref, 'index', None), 'categories', None) or ())
    rif_paged = bool(_PAREN_DAF_RIF_SOURCE_RE.search(title_text))  # "(דף טז.)" may be the Rif's own page
    yerushalmi = bool(_PAREN_DAF_YERUSHALMI_SOURCE_RE.search(title_text)) or 'Yerushalmi' in categories
    mishnah = bool(_PAREN_DAF_MISHNAH_SOURCE_RE.search(title_text)) or categories[:1] == ['Mishnah']

    def in_range(title, daf):
        return _fused_daf_ref(title, daf, None, ref_factory) is not None
    try:
        books, chapter_books, table = _fused_daf_books(), _bavli_chapter_books(), _paren_chapter_table()
    except ModuleNotFoundError:  # unit tests that run without Sefaria's library
        return []
    chapters_of = {book: chapters for book, _, chapters in chapter_books}
    alias_map = _paren_daf_pattern(books)[2]

    def chapter_holds(key, daf):
        chapters, ref = chapters_of.get(key[0], ()), _fused_daf_ref(key[0], daf, None, ref_factory)
        return ref is not None and key[1] < len(chapters) and chapters[key[1]][0].overlaps(ref)
    sites = [(start, end, title, None, daf, side, lead)
             for start, end, title, daf, side, lead in paren_daf_sites(content, books, in_range)]
    named = paren_chapter_daf_sites(content, table, alias_map)
    # A name Sefaria lists for one chapter may open another's ("הזורק (דף עט:)" is Gittin's
    # "הזורק גט"): the chapter that holds the daf is looked for first.
    # "בפ' ב"מ (דף ז:)" may name a chapter (במה מדליקין): both readings are tried.
    done = {site[1] for site in sites
            if not (site[6][0] and _PAREN_CHAPTER_WORD_RE.fullmatch(site[6][0][-1]))} | {end for _, end, key, daf, _, _ in named if chapter_holds(key, daf)}
    phrased = paren_chapter_phrase_sites(content, table, alias_map, done, chapter_holds)
    found = {site[1] for site in phrased}
    sites += [(start, end, key[0], key[1], daf, side, (lead[0], None, None, lead[3]))
              for start, end, key, daf, side, lead in [
                  *(site for site in named if site[1] not in found), *phrased]]
    result, linked = [], []  # ``linked``: the accepted spans, disjoint and in order
    starts = sorted([left for left, _ in taken] + [site[0] for site in sites] + [len(content)])
    for start, end, title, chapter_index, daf, side, (clause, chapter, edge, doubt) in sites:
        if any(left < end and start < right for left, right in taken):
            continue
        at = bisect.bisect_left(linked, (end,))
        if at and linked[at - 1][1] > start:
            continue
        address = content[start:end]
        if doubt and not _paren_daf_book_before(clause) and _PAREN_DAF_GEMARA_AFTER_RE.match(content[end:end + 120]):
            doubt = False  # "וראיה ... חולין (נח ע"א) דאמר רבא": the Talmud speaks right after it
        if _paren_daf_chapter_like(content, start, end, chapters_of.get(title, ())):
            doubt = True
        if rif_paged or yerushalmi and not _PAREN_DAF_BAVLI_MARK_RE.search(_plain_quotes(' '.join(clause))):
            doubt = True  # a Yerushalmi commentary's daf may be the Yerushalmi's own
        if mishnah and side and not re.search(r'דף|ד[\'׳]|[.:][ \t]*[)\]]|ע["״]', address):
            doubt = True  # "(ו, ב)" in a Mishnah commentary: perhaps chapter and mishnah
        ref = _fused_daf_ref(title, daf, side, ref_factory)
        if ref is None:
            continue
        chapters = chapters_of.get(title, ())
        if chapter_index is not None and not (
                chapter_index < len(chapters) and chapters[chapter_index][0].overlaps(ref)):
            doubt = True  # the daf lies outside the chapter named
        if edge is not None:
            at = {'first': 0, 'last': -1}.get(edge, edge)
            if not -len(chapters) <= at < len(chapters) or not chapters[at][0].overlaps(ref):
                doubt = True
        if chapter:
            bracket = address[max(address.rfind('('), address.rfind('[')):]
            if chapter_phrase_chapters(' '.join(chapter), ref, bracket) is None:
                doubt = True
        stop = starts[min(bisect.bisect_left(starts, end), len(starts) - 1)]
        if doubt and not _paren_daf_quoted(content, start, end, ref, stop):
            continue
        if clause and (clause_names_a_work(linker, clause, title) or _paren_daf_series_named(
                clause, address, alias_map[''])):
            continue  # "בפני יהושע בכתובות (דף ז.)"
        home = (chapters[chapter_index][0] if chapter_index is not None and chapter_index < len(chapters)
                else next((c for c, _ in chapters if c.overlaps(ref)), None))
        if paren_daf_misnumbered(content, end, ref, home, ref_factory, stop):
            continue  # the quotation is elsewhere in the chapter: a misnumbered page
        result.append((start, end, ref))
        bisect.insort(linked, (start, end))
    return result


def paren_daf_blocking_spans(resolved_refs) -> list:
    """The spans of a line's NER citations that paren_daf_citations must leave alone.

    A failed citation has no reading of its own, and neither has an ambiguous one that
    was never linked: "בפרק כל שעה (דף מ')" is read as several works' folio 40.
    """
    return [rr.raw_entity.span.range for rr in resolved_refs
            if not getattr(rr, "resolution_failed", False) and not getattr(rr, "is_ambiguous", False)]

# -- A record inside "<tractate> (<daf>)" must be that tractate's ----------------
#
# The NER often reads only "(דף ה' ע"א)" and Sefaria completes it from its ibid
# history or the book's own tractate: "ובסוכה (דף ה' ע"א)" was linked to Yoma 5a,
# "בשבת (ל"א ע"א)" to Berakhot 31a, "בפ' הוציאו לו [נ"ו ע"א]" to Bekhorot 56a.
# The tractate (or a chapter unique in the Bavli) printed right before the bracket
# governs it. A record of any other work there is re-targeted to the printed daf
# when paren_daf_citations accepts the site (a tractate that is also a common word
# needs the quotation's proof), and dropped otherwise, unless the quotation after
# it is found on the record's own target.
_PAREN_DAF_COMMON_TITLES = frozenset({
    'Berakhot', 'Shabbat', 'Sukkah', 'Beitzah', 'Megillah', 'Nedarim', 'Makkot', 'Shevuot', 'Taanit',
    'Chagigah', 'Nazir', 'Niddah', 'Tamid', 'Temurah'})


def printed_bracket_sites(content, ref_factory, *, linker=None, source_title='', source_ref=None):
    """[(start, end, open_at, tractate, accepted Ref or None)] of every daf bracket a printed name governs.

    The name is a tractate's (with its prefix) right before the bracket, or a chapter's
    unique in the whole Bavli whose range holds the daf; the daf must exist. ``accepted``
    is paren_daf_citations' reading of the same site, or None where it abstains.
    """
    if ref_factory is None or not _PAREN_DAF_PREFILTER_RE.search(content):
        return []
    title_text = source_title or ''
    categories = list(getattr(getattr(source_ref, 'index', None), 'categories', None) or ())
    if (_PAREN_DAF_RIF_SOURCE_RE.search(title_text) or _PAREN_DAF_YERUSHALMI_SOURCE_RE.search(title_text)
            or 'Yerushalmi' in categories):
        return []  # their own pages: the record may read the bracket rightly
    try:
        books, chapter_books, table = _fused_daf_books(), _bavli_chapter_books(), _paren_chapter_table()
    except ModuleNotFoundError:  # unit tests that run without Sefaria's library
        return []
    chapters_of = {book: chapters for book, _, chapters in chapter_books}
    regex, lookup, alias_map = _paren_daf_pattern(books)
    accepted = {(start, end): ref for start, end, ref in paren_daf_citations(
        content, [], ref_factory, linker=linker, source_title=source_title, source_ref=source_ref)}
    sites = []
    for match in regex.finditer(content):
        title = lookup.get(re.sub(r'[\s\-]+', ' ', _plain_quotes(match['name'])).replace('”', '"'))
        address = _paren_daf_address(match) if title is not None else None
        if address is None or _fused_daf_ref(title, address[0], address[1], ref_factory) is None:
            continue
        if _PAREN_DAF_BARE_AMUD_RE.fullmatch(match['amud'] or '') and (match.start(), match.end()) not in accepted:
            continue  # "(ד ב)", "(דף ד ב)": where it is not accepted it governs nothing
        sites.append((match.start(), match.end(), match.start('open'), title,
                      accepted.get((match.start(), match.end()))))
    for start, end, key, daf, side, lead in paren_chapter_daf_sites(content, table, alias_map):
        if lead[3] and (start, end) not in accepted:
            continue  # words that leave the chapter in doubt govern nothing
        ref = _fused_daf_ref(key[0], daf, side, ref_factory)
        chapters = chapters_of.get(key[0], ())
        if ref is None or key[1] >= len(chapters) or not chapters[key[1]][0].overlaps(ref):
            continue
        open_at = max(content.rfind('(', start, end), content.rfind('[', start, end))
        sites.append((start, end, open_at, key[0], accepted.get((start, end))))
    # A chapter named only by a shortened or a bare name governs its bracket where it is accepted.
    known = {(site[0], site[1]) for site in sites}
    sites += [(start, end, max(content.rfind('(', start, end), content.rfind('[', start, end)), ref.index.title, ref)
              for (start, end), ref in accepted.items() if (start, end) not in known]
    return sites


def _record_tractates(target_ref: str, ref_factory) -> set:
    """The Bavli tractates a record's target is or comments on (empty for any other work)."""
    try:
        index = ref_factory(target_ref).index
    except Exception as error:
        if not _is_input_error(error):
            raise
        return set()
    return set(_bavli_tractate_itself(index)) | set(getattr(index, 'base_text_titles', None) or ())


def printed_tractate_decision(content, site, target_ref, ref_factory, stop=None):
    """'keep', 'drop' or the Ref to re-target a record inside ``site`` to (see above)."""
    start, end, _open_at, title, new = site
    if title in _record_tractates(target_ref, ref_factory):
        return 'keep'
    tokens = quote_after_citation(content, end, stop)
    try:
        old = ref_factory(target_ref)
    except Exception as error:
        if not _is_input_error(error):
            raise
        old = None
    old_run = old is not None and _qe_holds_run(tokens, old)
    if new is None:
        return 'keep' if old_run else 'drop'
    new_run = _qe_holds_run(tokens, new)
    if old_run and not new_run:
        return 'keep'  # the words quoted are on the record's own page
    # Only a printed tractate name can be a common word; a chapter's name is no "day".
    if (title not in _PAREN_DAF_COMMON_TITLES or not _paren_daf_pattern(_fused_daf_books())[0].match(content, start)
            or quote_evidence(tokens, new).proves or (new_run and not old_run)):
        return new
    return 'keep' if old_run else 'drop'  # "בשבת" may be the day: no proof either way


# -- A Bavli chapter's own name right before a daf-only bracket ("בפרק מפנין (דף קכ"ח)") --
#
# No tractate is printed: the chapter's name must belong to exactly one chapter of
# the whole Bavli (no ordinal, no "בתרא"), the daf must lie inside that chapter, and
# the clause must pass the same checks as a tractate's (_paren_daf_lead).
_PAREN_CHAPTER_WORD_RE = re.compile(r'ו?ד?[בדמ]?(?:פרק|פ[\'׳]|פר[\'׳]|[רס]["״]פ)')
_PAREN_DAF_BRACKET_RE = re.compile(
    rf'(?P<open>[(\[])[ \t]*(?P<page>דף[ \t]*|ד[\'׳][ \t]*)?(?P<num>{_PAREN_DAF_NUMERAL})(?![א-ת{_FUSED_DAF_QUOTE}])'
    rf'(?P<amud>{_PAREN_DAF_AMUD})?[ \t]*\.?[ \t]*(?P<close>[)\]])')


def _paren_daf_address(match, *, page_needed=True):
    """(daf, side) of a daf-only bracket, or None ("(ז)", "(ד' ע"ב)", "(דף ע"א)")."""
    if (match['open'] == '(') != (match['close'] == ')'):
        return None
    page, amud = match['page'], match['amud']
    if page_needed and not page and not amud:
        return None
    letters = re.sub(r'[^א-ת]', '', match['num'])
    if not _is_canonical_numeral(letters):
        return None
    if (letters == 'ד' and not page and amud and 'ע' in amud
            or page and page.strip() != 'דף' and letters in ('עא', 'עב')):
        return None  # "(ד' ע"ב)": daf 4b or daf 72
    side = None
    if amud:
        mark = amud.strip(' \t,')
        side = {'.': 'א', ':': 'ב'}.get(mark) or re.sub(r'[^א-ת]', '', mark)[-1:]
        if side not in ('א', 'ב'):
            return None
    return _numeral(letters), side


def _paren_bavli_chapters(words, table, holds, *, whole=False):
    """{(tractate, index): whether it is the chapter's full name} of every chapter of the
    Bavli that ``holds`` the daf and whose name the printed ``words`` begin or abbreviate."""
    joined = ' '.join(words)
    found = {key: True for key in table.get(joined, ()) if holds(key)}
    if whole:
        return found
    head = _phrase_word(words[0])
    loose = '"' in words[0] or words[0] in _PHRASE_NUMERAL_WORDS
    for name, keys in table.items():
        spelled = name.split()
        if (loose or _phrase_word(spelled[0]) == head) and _phrase_match(words, spelled):
            for key in keys:
                if key not in found and holds(key):
                    found[key] = False
    return found


def _paren_chapter_owner(words, alias_map):
    """The tractate printed right before a chapter's name ("בנדה פרק האשה (דף נ"ט)"), or None."""
    while words and re.fullmatch("ו?[בדמ]?(?:ריש|סוף|שלהי|גמ'|גמרא)", words[-1]):
        words = words[:-1]
    if not words or re.search(r'[.:;)\]]$', words[-1]):
        return None
    last = words[-1].strip('()[],')
    titles = [title for title, own in alias_map.items() if title and _paren_daf_other_tractate(last, own)]
    if not titles and len(words) > 1:
        pair = f"{words[-2].strip('()[],')} {last}"
        titles = [title for title, own in alias_map.items() if title and _paren_daf_other_tractate(pair, own)]
    return titles[0] if len(titles) == 1 else None


def paren_chapter_phrase_sites(content, table, alias_map, done, chapter_holds):
    """paren_chapter_daf_sites for a chapter's name that is shortened, abbreviated, shared
    by two tractates, or printed without "פרק".

    "בפ' האשה (דף פז:)", "פ' הי' קורא (דף יג.)", "בהמפקיד (דף לג:)": of all the Bavli's
    chapters whose name the words can be, exactly one holds the daf (``chapter_holds((tractate,
    index), daf)``). ``done``: the ends of the sites already read.
    """
    if not _PAREN_DAF_PREFILTER_RE.search(content):
        return []
    found = []
    every = alias_map['']
    for match in _PAREN_DAF_BRACKET_RE.finditer(content):
        if match.end() in done:
            continue
        address = _paren_daf_address(match)
        if address is None or _paren_daf_bare_number(match) or _fused_daf_owned_after(
                content, match.end()) or _paren_daf_owned_after(content, match.end()):
            continue
        holds = functools.partial(chapter_holds, daf=address[0])
        open_at = match.start()
        window = max(0, open_at - 200)
        tokens = [(_NIQQUD_RE.sub('', _plain_quotes(t[0])).replace('”', '"'), window + t.start())
                  for t in re.finditer(r'<[^>]*>|[^\s<]+', content[window:open_at]) if not t[0].startswith('<')]
        if window and tokens:
            tokens = tokens[1:]
        words = [w for w, _ in tokens]
        first = len(words)
        while first and len(words) - first < 7 and not re.search(r'[.:;,)\]]$|^[(\[]', words[first - 1]):
            first -= 1
        at = next((i for i in range(len(words) - 2, first - 1, -1) if _PAREN_CHAPTER_WORD_RE.fullmatch(words[i])), None)
        if at is not None:
            name, options = words[at + 1:], [words[at + 1:]]
            if len(name) > 5:
                continue
        else:
            # Without "פרק" only a chapter's full name, with the prefix of a location.
            options = []
            for i in range(first, len(words)):
                for prefix in ('ב', 'דב', 'וב', 'ודב', 'מ', 'ד', 'ר"פ ', 'בר"פ ', 'ס"פ '):
                    if words[i].startswith(prefix) and len(words[i]) - len(prefix) >= 2:
                        options.append([words[i][len(prefix):], *words[i + 1:]])
                if options:
                    at = i
                    hits = [o for o in options if (len(o) > 1 or len(o[0]) >= 4)
                            and _paren_bavli_chapters(o, table, holds, whole=True)]
                    if hits:
                        options = hits
                        break
                    options = []
        if not options:
            continue
        name = options[0]
        joined = ' '.join(name)
        if (name[0] in _PHRASE_ORDINAL_WORDS or any(w in _PHRASE_WORK_WORDS for w in name)
                or not (len(name) == 1 and '"' in joined) and any(
                    _paren_daf_other_tractate(w, every, ('',)) for w in (*name, joined))
                or any(_paren_daf_owned_word(w) and not re.search(r'[א-ת]["״][א-ת]', w) for w in name)):
            continue
        chapters = _paren_bavli_chapters(name, table, holds)
        owner = _paren_chapter_owner(words[:at], alias_map)
        chapters = {key: full for key, full in chapters.items() if key[0] == owner} or chapters
        if len(chapters) != 1:
            chapters = {key: True for key, full in chapters.items() if full}
            if len(chapters) != 1 or len(name) < 2:
                continue
        (((title, index), full),) = chapters.items()
        lead = _paren_daf_lead(content, tokens[at][1], 'ב', title, alias_map)
        if lead is None:
            continue
        clause, _, _, doubt = lead
        # An acronym ("ב"מ" is במה מדליקין) may be anything, and a lone word that opens or
        # is the name of several chapters ("המביא") rests on the daf alone.
        if any('"' in w for w in name) or len(name) == 1 and (
                len(name[0]) < 4 or len(table.get(joined, ())) > 1 or name[0] in _PHRASE_WEAK_WORDS):
            doubt = doubt or owner != title or '"' in joined
        if not full and joined in table and owner != title and not any(
                (title, index) in keys and f'{spelled} '.startswith((f'{joined} ', f"{joined.removeprefix('ה')} "))
                for spelled, keys in table.items()):
            doubt = True  # "השולח [כ"ב ע"א]" is Gittin's chapter by its letters, "השליח" of Meilah only by its sound
        found.append((tokens[at][1], match.end(), (title, index), *address, (clause, None, None, doubt)))
    return found


def paren_chapter_daf_sites(content, table, alias_map):
    """Code-point (start, end, chapters, daf, side, lead) of each "פרק <name> (<daf>)".

    ``table`` maps a chapter's bare name to the chapter keys of every Bavli chapter
    that bears it; only a name with one key is read. ``alias_map`` is
    _paren_daf_pattern's. The caller checks that the daf lies in the chapter.
    """
    if not _PAREN_DAF_PREFILTER_RE.search(content) or not re.search(r'פרק|פ[\'׳]|פר[\'׳]|[רס]["״]פ', content):
        return []
    found = []
    for match in _PAREN_DAF_BRACKET_RE.finditer(content):
        address = _paren_daf_address(match)
        if address is None or _fused_daf_owned_after(content, match.end()) or _paren_daf_owned_after(
                content, match.end()):
            continue
        open_at = match.start()
        window = max(0, open_at - 200)
        tokens = [(_NIQQUD_RE.sub('', _plain_quotes(t[0])).replace('”', '"'), window + t.start())
                  for t in re.finditer(r'<[^>]*>|[^\s<]+', content[window:open_at]) if not t[0].startswith('<')]
        if window and tokens:
            tokens = tokens[1:]
        words = [w for w, _ in tokens]
        at = None
        for i in range(len(words) - 1, max(-1, len(words) - 7), -1):
            if re.search(r'[.:;,)\]]$|^[(\[]', words[i]):
                break
            if _PAREN_CHAPTER_WORD_RE.fullmatch(words[i]):
                at = i
                break
        if at is None or at == len(words) - 1:
            continue
        name = ' '.join(words[at + 1:])
        keys = table.get(name)
        if not keys or len(keys) != 1:
            continue
        (key,) = keys
        if any(_paren_daf_other_tractate(w, alias_map['']) for w in words[at + 1:]):
            continue  # "בפרק מפנין דשבת": a tractate's own address (paren_daf_sites)
        if _paren_chapter_owner(words[:at], alias_map) not in (None, key[0]):
            continue  # "בנדה פרק האשה (דף נ"ט)": not that chapter of Pesachim (paren_chapter_phrase_sites)
        start = tokens[at][1]
        lead = _paren_daf_lead(content, start, 'וב' if words[at].startswith('ו') else 'ב', key[0], alias_map)
        if lead is None:
            continue
        found.append((start, match.end(), key, *address, lead))
    return found


@functools.lru_cache(maxsize=1)
def _paren_chapter_table():
    """Bare chapter name -> {(tractate, chapter index)} over the whole Bavli."""
    table = collections.defaultdict(set)
    for title, _, chapters in _bavli_chapter_books():
        for i, (_, spelled) in enumerate(chapters):
            for name in _phrase_bare_names(frozenset(spelled)):
                if len(name) == 1 and (name[0] in _PHRASE_ORDINAL_WORDS or name[0] in _PHRASE_NUMERAL_WORDS
                                       or name[0] in _PHRASE_WEAK_WORDS):
                    continue
                table[' '.join(name)].add((title, i))
    return {name: frozenset(keys) for name, keys in table.items()}


@functools.lru_cache(maxsize=1)
def _bavli_chapter_books():
    from sefaria.model import library
    from sefaria.model.schema import NonUniqueTerm

    books = []
    for index in library.get_indexes_in_category("Bavli", include_dependant=False, full_records=True):
        if not _bavli_tractate_itself(index):
            continue
        aliases = set(index.nodes.all_node_titles("he"))
        # Linker terms also carry the printed abbreviations (ב"מ, ר"ה, גטין).
        # Use only templates consisting of one term that identifies this book.
        for template in index.nodes.serialize().get("match_templates", []):
            slugs = template.get("term_slugs", [])
            if len(slugs) == 1:
                term = NonUniqueTerm.init(slugs[0])
                if term is not None:
                    aliases.update(term.get_titles("he"))
        books.append((index.title, tuple(sorted(aliases)), _book_chapters(index.title)))
    return tuple(books)


@functools.lru_cache(maxsize=2)
def _chapter_alias_works(include_prefixes=True):
    aliases = collections.defaultdict(set)
    for title, _, chapters in _bavli_chapter_books():
        for _, names in chapters:
            for name in names:
                words = name.split()
                # Printed chapter names can abbreviate a longer canonical title:
                # Gittin's "הזורק גט" also competes with Shabbat's "הזורק".
                for end in range(1, len(words) + 1) if include_prefixes else (len(words),):
                    aliases[" ".join(words[:end])].add(title)
    return aliases


def chapter_book_is_proven(ref, anchor, tail, source_ref=None) -> bool:
    """A chapter ordinal/shared name does not independently identify its tractate.

    A tractate just outside the NER span still belongs to the address ("פרק שני
    דגיטין"). Otherwise require a chapter name unique across canonical Bavli
    tractates, or a relative chapter in the citing work's own tractate.
    """
    books = _bavli_chapter_books()
    bases = set(getattr(ref.index, "base_text_titles", None) or ())
    target = {title for title, _, _ in books if title in bases}
    if len(target) != 1:
        return False
    def plain(text):
        return _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", text)))
    text = plain(anchor)
    after = plain(tail).lstrip(" )] ")
    # Only the immediately following ד<title> (or במסכת title) can extend
    # the address. Do not mistake a later comparison to another work for it.
    explicit = set()
    for title, aliases, _ in books:
        for alias in aliases:
            inside_pattern, following_pattern = _chapter_proof_patterns(alias)
            if (inside_pattern.search(text) or following_pattern.match(after)):
                explicit.add(title)
    if explicit:
        return explicit == target
    # A source's printed relative locator can refer to its own base tractate;
    # an arbitrary resolver ibid cannot manufacture this evidence.
    if (source_ref is not None and bases & set(getattr(source_ref.index, "base_text_titles", None) or ())
            and source_ref.is_talmud() and source_ref.sections and ref.sections):
        if (re.search(r'(?<![א-ת])ו?לעיל(?![א-ת])', text)
                and ref.toSections[0] < source_ref.sections[0]):
            return True
        if (re.search(r'(?<![א-ת])ו?(?:לקמן|להלן)(?![א-ת])', text)
                and ref.sections[0] > source_ref.toSections[0]):
            return True
    words = [word.strip("()[],:;.") for word in text.split()]
    anchor_words = len(words)
    words += [word.strip("()[],:;.") for word in after.split()[:3]]
    names = set().union(*(chapter_lead_names(" ".join(words[i:j]))
                          for i in range(min(anchor_words, 16))
                          for j in range(i + 1, min(len(words), i + 8) + 1)))
    aliases = _chapter_alias_works()
    matches = [(len(name.split()), title) for name in names for title in aliases.get(name, ())]
    if not matches:
        return False
    longest = max(length for length, _ in matches)
    return {title for length, title in matches if length == longest} == target


def named_chapter_content_ref(ref, rr, anchor, ref_factory, *, content=None, end=None, source_ref=None):
    """Repair empty boundaries only for an independently named canonical chapter.

    Sefaria copies Bavli chapter bounds to its commentaries, whose first/last
    comment may be absent. Do not treat that as a malformed printed segment:
    keep the actual text INSIDE the chapter. An explicit numeric range has no
    such evidence and must retain both endpoints or stay omitted.
    """
    if (ref_factory is None or _top_category(ref.index) != "Talmud"
            or not ref.is_range() or ref.is_segment_level()
            or not getattr(ref.index, "base_text_titles", None)):
        return None
    parts = getattr(rr.raw_entity, "raw_ref_parts", ())
    if any(getattr(getattr(part, "type", None), "name", None) == "NUMBERED"
           and not _chapter_marker(_plain_quotes(getattr(part, "text", ""))) for part in parts):
        return None
    words = [word.strip("()[],:;.") for word in
             _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", anchor))).split()]
    if len(words) > 16 or not any(_chapter_marker(word) for word in words):
        return None
    spelled = set().union(*(chapter_lead_names(" ".join(words[i:j]))
                            for i in range(len(words)) for j in range(i + 1, min(len(words), i + 8) + 1)))
    if not any(whole.normal() == ref.normal() and spelled & names
               for whole, names in _book_chapters(ref.index.title)):
        return None
    tail = "" if content is None or end is None else content[end:]
    if not chapter_book_is_proven(ref, anchor, tail, source_ref):
        return None
    normal = _chapter_content_bounds(ref.normal())
    return None if normal is None else ref_factory(normal)


def base_code_has_commentary_address(ref, anchor: str) -> bool:
    # A se'if katan belongs to a commentator, not to the Shulchan Arukh itself.
    # Do not guess the commentator or remove the prefix and invent a base se'if.
    return getattr(getattr(ref, "index", None), "title", "").startswith("Shulchan Arukh,") and bool(re.search(
        r'(?<![א-ת])ו?[בלמכ]?(?:ס[\"\']ק|סק[\"\']|סעיף\s+קטן)', _plain_quotes(anchor)))


_CODE_NOTE_ADDRESS_RE = re.compile(
    r"ו?ב?(?P<part>יו[\"]ד|חו[\"]מ)\s+"
    r"(?:(?:סימן|סי['\"]?)\s+)?(?P<chapter>[א-ת'\"]{1,7})\s+"
    r"(?:ס[\"]ק\s*|סק[\"]?\s*|סעיף\s+קטן\s+)(?P<note>[א-ת'\"]{1,7})")
_CODE_NOTE_AUTHOR_RE = re.compile(
    r"(?<![א-ת])ו?[כשה]?(?:ה)?(?P<author>ש[\"]ך|ט[\"]ז)"
    r"(?:\s+ז[\"]ל)?(?:\s+שם)?(?:\s+בסי'\s+הנ[\"]ל)?$")


def explicit_code_commentary_ref(ref, content, start, end, ref_factory):
    """Recover a named Shakh/Taz with its own printed siman and se'if katan.

    The full anchor must spell the code, both canonical numbers and the note
    marker. A directly attributed, unambiguous author must precede it. Never
    subtract100 from the resolver's result or infer an author from a source book.
    """
    if ref_factory is None or not getattr(getattr(ref, "index", None), "title", "").startswith("Shulchan Arukh,"):
        return None
    def plain(text):
        return _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", text)))
    anchor = plain(content[start:end]).strip(" ()[]")
    address = _CODE_NOTE_ADDRESS_RE.fullmatch(anchor)
    if address is None:
        return None
    before = plain(content[:start]).rstrip(" ([")
    cut = max(before.rfind(mark) for mark in ".:;()[]")
    before = before[cut + 1:].strip()
    author = _CODE_NOTE_AUTHOR_RE.search(before)
    if author is None:
        return None
    lead = before[:author.start()].strip()
    if lead and not re.search(r"(?:כתב|ועיין|ועי'|ולא|קושית|קושיית)$", lead):
        return None  # e.g. "הבית יוסף והש\"ך": more than one attributed work
    letters = [re.sub(r"[^א-ת]", "", address[k]) for k in ("chapter", "note")]
    # These are the existing strict canonical numerals (below400). Other spellings
    # stay omitted rather than expanding the accepted address language implicitly.
    if not all(_is_canonical_numeral(n) for n in letters):
        return None
    chapter, note = map(_numeral, letters)
    part = {"יו\"ד": "Yoreh De'ah", 'חו\"מ': "Choshen Mishpat"}[address["part"]]
    if ref.index.title != f"Shulchan Arukh, {part}":
        return None
    title = {"ש\"ך": "Siftei Kohen", 'ט\"ז': "Turei Zahav"}[author["author"]]
    title = f"{title} on Shulchan Arukh, {part}"
    try:
        candidate = ref_factory(f"{title} {chapter}:{note}")
    except Exception:
        return None
    if (candidate.index.title != title or candidate.sections != [chapter, note]
            or candidate.toSections != candidate.sections or not target_has_text(candidate)):
        return None
    return candidate


# --- A Shulchan Arukh commentator's own se'if katan (Otzaria/otzaria#7642) ----------
# "(סימן שע"א בט"ז ס"ק ג')", "ועיין בט"ז ס"ק ה'", "הש"ך יו"ד סי' קי"א ס"ק ה'": the
# commentator, the se'if katan and the siman are printed (or the siman is the source's
# own); the Shulchan Arukh section is printed or is the source commentary's own.
_SA_PARTS = ("Orach Chayim", "Yoreh De'ah", "Even HaEzer", "Choshen Mishpat")
_SA_NOTE_WORKS = {
    'ט"ז': ("Turei Zahav on Shulchan Arukh, {part}", _SA_PARTS),
    'ש"ך': ("Siftei Kohen on Shulchan Arukh, {part}", ("Yoreh De'ah", "Choshen Mishpat")),
}
_SA_PRINTED_PARTS = {
    'או"ח': "Orach Chayim", 'א"ח': "Orach Chayim",
    'יו"ד': "Yoreh De'ah", 'י"ד': "Yoreh De'ah",
    'אה"ע': "Even HaEzer", 'אבה"ע': "Even HaEzer", 'אע"ז': "Even HaEzer",
    'חו"מ': "Choshen Mishpat", 'ח"מ': "Choshen Mishpat",
}
_SA_NUM = r'[א-ת]{1,4}(?:"[א-ת]|\')?'
_SA_PART_RE = r'(?:' + '|'.join(sorted(map(re.escape, _SA_PRINTED_PARTS), key=len, reverse=True)) + r')'
# "סי' X", and its end or opening: "סס"י ל"ו", "ר"ס X", "סוף סימן X".
# The abbreviations take a numeral that is marked as one: "ס"ס דלמא" is ספק ספיקא.
_SA_SIMAN_RE = (rf'[ובלד]{{0,2}}(?:(?:ב?(?:סוף|ריש)\s+)?(?:סימן|סי\'|סי)\s*'
                rf'|(?:סס"י|רס"י|ס"ס|ר"ס)\s*(?=[א-ת]{{1,3}}"[א-ת]|[א-ת]\'))'
                rf'(?P<siman>{_SA_NUM})(?![א-ת"\'])')
# The se'if katan: "ס"ק ג'", "סק"ג", "סקי"א", "סעיף קטן ד", optionally "סוף/ריש ס"ק".
_SA_NOTE_RE = (r'(?:(?:ב?(?:סוף|ריש)|ר"ס|ס"ס)\s+)?'
               rf'(?:ס"ק\s*(?P<n1>{_SA_NUM})|סק"(?P<n2>[א-ת])|סק(?P<n3>[א-ת]{{1,2}}"[א-ת])'
               rf'|סעיף\s+קטן\s+(?P<n4>{_SA_NUM}))(?![א-ת"\'])')
_SA_AUTHOR_RE = re.compile(r'(?<![א-ת"\'])(?P<prefix>[ובדכלמהעש]{0,3})(?P<author>ט"ז|ש"ך)(?:\s+ז"ל)?')
_SA_AFTER_AUTHOR_RE = re.compile(
    rf'(?:\s+(?:ב?(?P<part>{_SA_PART_RE})\s+)?{_SA_SIMAN_RE})?\s*{_SA_NOTE_RE}')
_SA_SIMAN_BEFORE_RE = re.compile(rf'(?:[ובד]{{0,2}}(?P<part>{_SA_PART_RE})\s+)?{_SA_SIMAN_RE}\s+')
# The same siman right before a span that starts at the writer ("ביו"ד סי' פ"ד | וש"ך ס"ק ל"ה").
_SA_SIMAN_ENDING_RE = re.compile(
    rf'(?<![א-ת"\'])(?:[ובד]{{0,2}}(?P<part>{_SA_PART_RE})\s+)?(?<![א-ת"\']){_SA_SIMAN_RE}\s+$')
# What may stand between the model's span start and the commentator's address.
_SA_LEAD_RE = re.compile(r'(?:[\s(\[]|ו?(?:שם|לעיל|לקמן|עיין|עי\'|עיי\'|ע\'|ראה)(?![א-ת"\']))*')
# Words before "סימן X" that leave the siman the Shulchan Arukh's own ("ועיין לעיל סי' ...").
_SA_SIMAN_LEADS = frozenset({
    'עיין', 'ועיין', "עי'", "ועי'", "ע'", "וע'", "עיי'", "ועיי'", 'ראה', 'וראה', 'לעיל', 'ולעיל',
    'לקמן', 'ולקמן', 'וכן', 'כמ"ש', 'וכמ"ש', 'אבל', 'אמנם', 'ומ"ש', 'מ"ש', 'וכ"כ', 'כ"כ', 'והנה',
    'ועוד', 'גם', 'וגם', 'ע"ש', 'ועמש"כ', 'עמש"כ', 'ועמ"ש', 'עמ"ש'})
# A number's own label: "סימן ט"ז ס"ק ג" is se'if katan 3 of siman 16, not the Taz.
_SA_NUMBER_LABELS = frozenset({
    'סימן', "סי'", 'סי', 'בסימן', "בסי'", 'ובסימן', "ובסי'", 'סעיף', "סעי'", "ס'", 'בסעיף', 'ס"ס',
    'דף', 'פרק', "פ'", 'אות', "או'", 'באות', 'הלכה', "ה'", 'כלל', 'דין', 'שער', 'חלק', "ח'",
    'עמוד', "עמ'", 'מצוה', 'שורש', 'תשובה', 'ס"ק', 'סק', 'שאלה', 'גליון', 'פסקא', 'מאמר',
    'פסוק', 'משנה', 'סעיפים', 'סימנים', 'דפים', 'אותיות', 'ענף', 'עיקר', 'קונטרס', 'פרט'})
_SA_CLAUSE_STOP = ".:;()[]"


def _sa_number(letters: str) -> int | None:
    """A canonical Hebrew numeral below 1000 ("תקי"א" = 511), else None."""
    hundreds = re.match(r'(?:תת|תש|תר|תק|ת|ש|ר|ק)?', letters)[0]
    rest = letters[len(hundreds):]
    if rest and not _is_canonical_numeral(rest):
        return None
    value = sum(_GEMATRIA[c] for c in hundreds) + (_numeral(rest) if rest else 0)
    return value or None


def _sa_source_part(source_ref):
    """(Shulchan Arukh section, siman) of a source commentary laid out by its simanim.

    The section is the one every Shulchan Arukh base text of the source commentary
    names (Sefaria's base_text_titles, or its own "X on Shulchan Arukh, <section>"
    title). The siman is its context's first section when that is a Siman.
    """
    index = getattr(source_ref, "index", None)
    if index is None:
        return None, None
    names = [str(t).replace("_", " ") for t in (getattr(index, "base_text_titles", None) or ())]
    names.append(str(getattr(index, "title", "")))
    parts = {m[1] for name in names
             for m in [re.search(r"(?:^| on )Shulchan Arukh, (Orach Chayim|Yoreh De'ah|Even HaEzer|Choshen Mishpat)$",
                                 name)] if m}
    if len(parts) != 1:
        return None, None
    siman = None
    node_names = list(getattr(getattr(source_ref, "index_node", None), "sectionNames", None) or ())
    sections = list(getattr(source_ref, "sections", None) or ())
    if node_names[:1] == ["Siman"] and sections:
        siman = sections[0]
    return parts.pop(), siman


def _sa_lemma_word_matches(word, target):
    """A lemma word against a target word; "הדלק'" abbreviates "הדלקה"."""
    if word == target:
        return True
    return word.endswith("'") and len(word) > 2 and target.startswith(word[:-1])


_SA_QUOTE_INTRO = frozenset({'כתב', 'שכתב', 'דכתב', 'וכתב', 'הביא', 'שהביא', 'והביא', 'וז"ל', 'ז"ל', 'שם',
                              'ע"ש', 'ד"ה', 'בד"ה', "כו'", 'גבי', 'בענין', 'בדין'})


def _sa_note_opens_lemma(content, end, candidate, within=None) -> bool:
    """Whether the printed note holds the two words that open the lemma after its address.

    Abbreviated words count by their prefix, so the printed note keeps a lemma like
    "ועסי' רס"ג" that the quotation tokens skip as abbreviations. ``within``: only
    among the note's first words (its own opening), after the writer's "כתב / וז"ל".
    """
    read = getattr(candidate, "text", None)
    if not callable(read):
        return False
    lemma = re.findall(r"[א-ת][א-ת\"']*", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", content[end:end + 120])))
    if within is not None:
        while lemma and lemma[0] in _SA_QUOTE_INTRO:
            lemma = lemma[1:]
    lemma = lemma[:2]
    if len(lemma) < 2:
        return False
    try:
        text = read("he").text
    except Exception as error:
        if not (_is_input_error(error) or isinstance(error, (ValueError, IndexError, AttributeError))):
            raise
        return False
    def flat(item):
        return " ".join(flat(x) for x in item) if isinstance(item, list) else (item or "")
    words = re.findall(r"[א-ת][א-ת\"']*", _plain_quotes(_NIQQUD_RE.sub("", _QUOTE_HTML_TAG_RE.sub(" ", flat(text)))))
    if within is not None:
        words = words[:within]
    return any(_sa_lemma_word_matches(lemma[0], words[k]) and _sa_lemma_word_matches(lemma[1], words[k + 1])
               for k in range(len(words) - 1))


def _sa_note_quoted_neighbour(content, end, candidate, title, siman, note, ref_factory, stop=None,
                              heading=False):
    """The se'if katan next to the printed one (at most two away) that the adjoining quotation proves.

    Editions number a commentator's notes differently ("(סימן קי"ח בט"ז ס"ק י"א) וז"ל
    ..." quoting Sefaria's 118:12). Only words that follow the citation in the same
    sentence count: a comment's opening lemma, or the words an unbracketed citation
    runs into ("הש"ך סי' ל"ז ס"ק ט' גבי נוגע בעדות"); after a bracketed source note
    ("... [ש"ך סק"ט] וזה שכתב") the writer goes on in his own words. The printed note
    must hold no run of them, and exactly one neighbour must hold the proving run.
    Otherwise None: the printed note stands.
    """
    lead = re.match(rf"(?:\s|{_QUOTE_HTML_TAG}|[)\],'\"])*", content[end:])
    if re.match(r"[.:;(\[]", content[end + lead.end():end + lead.end() + 1] or "."):
        return None  # the words after the citation are another sentence's
    if not heading and re.search(r"[)\]]", _QUOTE_HTML_TAG_RE.sub("", lead.group())):
        return None  # a bracketed source note: the words after it are the writer's own
    # The writer's own voice is no quotation: "... סק"ז והא ודאי דרבנו פסק ..." (QA #7642).
    voice = _SA_AUTHOR_VOICE_RE.search(content, end)
    if voice is not None and (stop is None or voice.start() < stop):
        stop = voice.start()
    tokens = quote_after_citation(content, end, stop)
    if not tokens or not _qe_may_prove(tokens) or _qe_holds_run(tokens, candidate) or _sa_note_opens_lemma(
            content, end, candidate):
        return None
    try:
        siman_ref = ref_factory(f"{title} {siman}")
    except Exception as error:
        if not (_is_input_error(error) or isinstance(error, (ValueError, IndexError))):
            raise
        return None
    # A comment's lemma must prove it from its own opening words (first or second):
    # "(ט"ז סק"א) ועסי' רס"ג כו' ר"ל ... הדלקה עושה מצוה" quotes 675:1's last words and
    # then argues in words that 675:2 happens to hold. In prose the writer may first
    # say "כתב בשם ..." before the words he quotes.
    match = quote_evidence(tokens, siman_ref, anchored="lemma" if heading else "start")
    narrowed = quote_narrowed_ref(match, siman_ref, ref_factory)
    if narrowed is None:
        return None
    first, last = list(narrowed.sections)[:2], list(narrowed.toSections)[:2]
    if first != last or len(first) != 2 or first[0] != siman or first[1] == note or abs(first[1] - note) > 2:
        return None
    try:
        neighbour = ref_factory(f"{title} {siman}:{first[1]}")
    except Exception as error:
        if not (_is_input_error(error) or isinstance(error, (ValueError, IndexError))):
            raise
        return None
    if not target_has_text(neighbour):
        return None
    return neighbour


_SA_AUTHOR_VOICE_RE = re.compile(
    r'(?<![א-ת])(?:והא\s+ודאי|ונראה|ונ["״]ל|ולפ["״]ז|ולפי\s+זה|ולענ["״]ד|ולע["״]ד|ולי\s+נראה|וקשה|ולכאורה|והנה|ומיהו)(?![א-ת])')


_SA_UNNAMED_NOTE_RE = re.compile(rf'(?:שם\s+)?{_SA_NOTE_RE}(?=\s*[)\]])')


def _sa_unnamed_heading_note(content, start, end, source_ref, ref_factory, starts=()):
    """(Ref, start, end) of a comment opening "(שם ס"ק ה') <quotation>" without its writer.

    Only in a commentary on one Shulchan Arukh section laid out by its simanim: the
    note is the Taz's or the Shakh's on the comment's own siman, and the quotation
    that opens the comment must prove exactly one of them while the other holds no
    run of it. "שם" names no writer: the previous comment's may not be this one's.
    """
    if not re.search(r'ס[״"]ק|סק[״"]|סעיף\s+קטן', content[start:end]):
        return None
    part, siman = _sa_source_part(source_ref)
    if part is None or siman is None:
        return None
    text, offsets = _visible_with_offsets(content)
    vs = _visible_at(offsets, start)
    if text[:vs].strip(" ([\u00a0"):
        return None  # a comment's opening address only
    found = _SA_UNNAMED_NOTE_RE.match(text, vs)
    if found is None:
        return None
    letters = re.sub(r'[^א-ת]', '', next(found[k] for k in ("n1", "n2", "n3", "n4") if found[k]))
    note = _numeral(letters) if _is_canonical_numeral(letters) else None
    if not note:
        return None
    new_end = offsets[found.end() - 1] + 1
    tokens = quote_after_citation(content, new_end, next((at for at in starts if at >= new_end), None))
    if not _qe_may_prove(tokens):
        return None
    candidates = []
    for pattern, parts in _SA_NOTE_WORKS.values():
        if part not in parts:
            continue
        title = pattern.format(part=part)
        try:
            candidate = ref_factory(f"{title} {siman}:{note}")
        except Exception as error:
            if not (_is_input_error(error) or isinstance(error, (ValueError, IndexError))):
                raise
            continue
        if (candidate.index.title == title and list(candidate.sections) == [siman, note]
                and target_has_text(candidate)):
            candidates.append(candidate)
    proven = [candidate for candidate in candidates if quote_evidence(tokens, candidate).proves]
    if len(proven) != 1 or any(_qe_holds_run(tokens, candidate) for candidate in candidates
                               if candidate is not proven[0]):
        return None
    return proven[0], start, new_end


def _sa_hundred_or_note(content, start, end, candidate, title, siman, note, ref_factory, stop=None):
    """``candidate`` (note X) unless the siman also has note 100 + X; then the one the
    adjoining words (after the citation, or before it) prove while the other holds no
    run of them. Undecided, the printed X stands ("עש"ך סקי"ב" in Netivot on 46 is
    46:12, the Shakh's quoted words abbreviated past matching; four of five such
    notes in a whole-library sample were X): None only when the words hold a run
    of 100 + X and none of X."""
    try:
        other = ref_factory(f"{title} {siman}:{100 + note}")
    except Exception as error:
        if not (_is_input_error(error) or isinstance(error, (ValueError, IndexError))):
            raise
        return candidate
    if list(getattr(other, "sections", ())) != [siman, 100 + note] or not target_has_text(other):
        return candidate
    after = quote_after_citation(content, end, stop)
    before = quote_before_citation(content, start)
    def proves(ref):
        return quote_evidence(after, ref).proves or quote_evidence(before, ref, anchored="free").proves
    def holds(ref):
        return _qe_holds_run(after, ref) or quote_evidence(before, ref, anchored="free").score > 1
    for chosen, rejected in ((candidate, other), (other, candidate)):
        if proves(chosen) and not holds(rejected):
            return chosen
    if holds(other) and not holds(candidate):
        return None  # the words are note 100 + X's, short of proving it: nothing is linked
    return candidate


def sa_commentator_note_ref(content, start, end, source_ref, ref_factory, starts=()):
    """(Ref, start, end) of a Taz/Shakh se'if katan cited with its siman and section.

    The siman is printed before ("סימן שע"א בט"ז ס"ק ג'") or after the writer
    ("הט"ז סי' קכ"ג ס"ק ה'"), or, when nothing in the clause places it elsewhere,
    it is the source commentary's own siman ("ועיין בט"ז ס"ק ה'"). The section is
    printed (יו"ד / או"ח ...) or is the source commentary's single Shulchan Arukh
    section. A printed number's label ("סימן ט"ז ס"ק ג'") means ט"ז / ש"ך is a
    numeral. The se'if katan must exist with text. Otherwise None: the ordinary
    paths decide. False: "סקי"ג" in a siman with both 13 and 113 whose
    adjoining words hold a run of 113 and none of 13; nothing is linked.
    """
    if ref_factory is None:
        return None
    if not re.search(r'[טש][״"][זך]', content[start:end]):
        return _sa_unnamed_heading_note(content, start, end, source_ref, ref_factory, starts)
    text, offsets = _visible_with_offsets(content)
    vs, ve = _visible_at(offsets, start), _visible_at(offsets, end)
    lead = _SA_LEAD_RE.match(text, vs).end()
    author = _SA_AUTHOR_RE.match(text, lead)
    siman_before = None
    if author is None:
        siman_before = _SA_SIMAN_BEFORE_RE.match(text, lead)
        if siman_before is None:
            return None
        author = _SA_AUTHOR_RE.match(text, siman_before.end())
        if author is None:
            return None
    if author.start() >= ve:
        return None
    after = _SA_AFTER_AUTHOR_RE.match(text, author.end())
    if after is None:
        return None
    if siman_before is None and lead == author.start() and not after["siman"]:
        # The model's span starts at the writer; its siman may be printed just before.
        siman_before = _SA_SIMAN_ENDING_RE.search(text, max(0, lead - 60), lead)
        if siman_before is not None and author["prefix"] == "ו" and author["author"] == 'ט"ז':
            return None  # "סימן קט"ו וט"ז": simanim 115 and 16 as well
    if siman_before is not None and after["siman"]:
        return None  # two simanim
    before = text[:lead if siman_before is None else siman_before.start()]
    clause = before[max(before.rfind(mark) for mark in _SA_CLAUSE_STOP) + 1:]
    words = clause.split()
    lead_words = text[vs:lead].replace("(", " ").replace("[", " ").split()
    at_heading = not text[:vs].strip(" ([\u00a0")
    if any(w.lstrip("ו") == "שם" for w in lead_words) and not at_heading:
        return None  # "שם" continues an earlier citation's siman or section
    if siman_before is not None and words and words[-1] not in _SA_SIMAN_LEADS:
        return None  # "רש"ל פ"ק דחולין סי' ב' ט"ז סק"ז": the siman is another work's
    def labelled(word):
        return any(word[cut:] in _SA_NUMBER_LABELS for cut in (0, 1, 2))
    # "ובט"ז יו"ד סי' קכ"ג ס"ק ה'" after "סי' רנ"ג": "in the Taz" with its own siman is no numeral.
    own_address = "ב" in author["prefix"] and after["siman"]
    if siman_before is None and words and not own_address and (
            labelled(words[-1]) or len(words) > 1 and labelled(words[-2])):
        return None  # "סימן ט"ז ס"ק ג'", "דין ג' ט"ז סק"ו": the writer's abbreviation is a number
    letters_note = next(after[k] for k in ("n1", "n2", "n3", "n4") if after[k])
    printed_part = (siman_before["part"] if siman_before is not None else after["part"])
    siman_token = siman_before["siman"] if siman_before is not None else after["siman"]
    tail = text[after.end():after.end() + 40]
    if re.match(rf'\s*(?:,\s*)?(?:[ובד]{{0,2}}{_SA_PART_RE}(?![א-ת])|ד?(?:לעיל|לקמן|להלן)(?![א-ת]))', tail) or (
            siman_token is None and re.match(rf'\s*(?:,\s*)?{_SA_SIMAN_RE}', tail)):
        return None  # the siman or section follows: "ט"ז ס"ק ה' בסי' קכ"ג"
    if not printed_part and re.search(rf'(?<![א-ת"\'])[ובד]{{0,2}}{_SA_PART_RE}(?![א-ת"\'])', clause):
        return None  # another section is named in the clause (unless the citation prints its own)
    book_part, own_siman = _sa_source_part(source_ref)
    part = _SA_PRINTED_PARTS[printed_part] if printed_part else book_part
    if part is None:
        return None
    if siman_token is None:
        # The source's own siman, unless the clause names another place.
        if printed_part or own_siman is None or re.search(
                rf'(?<![א-ת"\']){_SA_SIMAN_RE}|(?<![א-ת])ד?(?:לעיל|לקמן|להלן|הנ"ל)(?![א-ת])'
                rf'|(?<![א-ת])[ובל]{{0,2}}(?:סימן|סי\'|סי)\s+(?:הקודם|הבא|שלפניו|שלאחריו|שאחריו|שאח"ז|שלפ"ז)(?![א-ת])',
                clause + " " + " ".join(lead_words)):
            return None
        if not at_heading and re.match(r'\s*(?:,\s*)?ד?שם(?![א-ת])', tail):
            return None  # "בט"ז ס"ק ה' שם": there, in a siman cited before
        siman = own_siman
    else:
        siman = _sa_number(re.sub(r'[^א-ת]', '', siman_token))
        if at_heading and not printed_part and own_siman is not None and siman != own_siman:
            return None  # a comment's opening siman is its own: "(סימן ט"ז בט"ז ...)" under siman 47 is a misprint
    note_letters = re.sub(r'[^א-ת]', '', letters_note)
    note = _numeral(note_letters) if _is_canonical_numeral(note_letters) else None
    if not siman or not note:
        return None
    pattern, parts = _SA_NOTE_WORKS[author["author"]]
    if part not in parts:
        return None
    title = pattern.format(part=part)
    try:
        candidate = ref_factory(f"{title} {siman}:{note}")
    except Exception as error:
        if not (_is_input_error(error) or isinstance(error, (ValueError, IndexError))):
            raise
        return None
    if (candidate.index.title != title or list(candidate.sections) != [siman, note]
            or list(candidate.toSections) != [siman, note] or not target_has_text(candidate)):
        return None
    new_end = offsets[after.end() - 1] + 1
    stop = next((at for at in starts if at >= new_end), None)
    if after["n3"] and len(note_letters) >= 2:
        # "סקי"ג" is note 13, or 113 written without its ק: when the siman has both,
        # the quoted words may choose 113; words of 113 alone link nothing (False).
        chosen = _sa_hundred_or_note(content, start, new_end, candidate, title, siman, note, ref_factory, stop)
        if chosen is None:
            return False
        if chosen is not candidate:
            return chosen, start, new_end  # the quotation chose note 100 + X
    neighbour = _sa_note_quoted_neighbour(content, new_end, candidate, title, siman, note, ref_factory,
                                          stop, at_heading)
    return neighbour or candidate, start, new_end


_HUNDRED_NOTE_RE = re.compile(r'(?<![א-ת])[ובדל]?(?:סק"(?P<a>[אבגדהוזחטיכלמנסעפצ])|ס"ק\s*(?P<b>[אבגדהוזחטיכלמנסעפצ])\'?)(?![א-ת"\'])')


# Commentators laid out by siman and se'if katan: (title prefix, its printed names,
# the Shulchan Arukh sections it covers when it covers more than one, else False).
# Tur, Beit Yosef, Bach, Prisha, Darkhei Moshe, responsa and later works number otherwise.
_SA_PARTS_ALL = ("Orach Chayim", "Yoreh De'ah", "Even HaEzer", "Choshen Mishpat")
_SK_COMMENTATORS = (
    ("Siftei Kohen on Shulchan Arukh, ", r'ש"ך|ש"כ|שפתי כהן', ("Yoreh De'ah", "Choshen Mishpat")),
    ("Turei Zahav on Shulchan Arukh, ", r'ט"ז|טורי זהב', _SA_PARTS_ALL),
    ("Me'irat Einayim on Shulchan Arukh, ", r'סמ"ע', False),
    ("Ketzot HaChoshen on Shulchan Arukh, ", r'קצוה"ח|קצה"ח|קצו"ח|קצות החושן|קצות', False),
    ("Netivot HaMishpat, ", r'נתה"מ|נה"מ|נתיבות', False),
    ("Pitchei Teshuva on Shulchan Arukh, ", r'פ"ת|פת"ש|פתחי תשובה', ("Yoreh De'ah", "Even HaEzer", "Choshen Mishpat")),
    ("Magen Avraham", r'מג"א|מ"א|מגן אברהם', False),
    ("Beit Shmuel", r'ב"ש|בית שמואל', False),
    ("Chelkat Mechokek", r'חלקת מחוקק|חמ"ח', False),
    ("Ba'er Hetev on Shulchan Arukh, ", r'באה"ט|בה"ט|באר היטב', _SA_PARTS_ALL),
    ("Sha'arei Teshuvah on Shulchan Arukh, ", r'שע"ת|שערי תשובה', False),
    ("Beur HaGra on Shulchan Arukh, ", r'גר"א|הגר"א', _SA_PARTS_ALL),
    ("Chok Yaakov on Shulchan Arukh, Orach Chayim", r'חק יעקב|ח"י', False),
    ("Machatzit HaShekel on Orach Chayim", r'מחצית השקל|מחה"ש', False),
    ("Peleti on Shulchan Arukh, Yoreh De'ah", r'פלתי', False),
    ("Kereti on Shulchan Arukh, Yoreh De'ah", r'כרתי', False),
    ("Torat HaShlamim on Shulchan Arukh, Yoreh De'ah", r'תורת השלמים|תוה"ש', False),
    # The Peri Megadim's two commentaries, each on Orach Chayim and Yoreh De'ah: its
    # section must be printed, or be the resolver's when the source rivals neither
    # (R. Akiva Eiger on Orach Chayim's "משבצות זהב סי' ק"ח סק"ח" is not Yoreh De'ah's).
    ("Peri Megadim on Yoreh De'ah, Mishbezot Zahav", r'משבצות זהב|מש"ז', ("Orach Chayim", "Yoreh De'ah")),
    ("Peri Megadim on Orach Chayim, Mishbezot Zahav", r'משבצות זהב|מש"ז', ("Orach Chayim", "Yoreh De'ah")),
)
# The writer's own earlier words or another work's: "מה שכתבתי סימן מ"ו סק"ג", "דרכי משה".
_SK_OTHER_WRITING_RE = re.compile(
    r'(?<![א-ת])[ובדהלמש]{0,2}(?:(?:מה\s+)?ש?כתבתי|ו?הוכחתי|ו?כתבנו|ו?בספרי|ו?בחיבורי|ו?בחבורי|דרכי\s+משה|ד"מ|הגהות\s+על\s+הטור|ב"י|בית\s+יוסף|טור|ב"ח|פרישה|דרישה)(?![א-ת"])')


_SA_SPELLED_PARTS = {"אורח חיים": "Orach Chayim", "יורה דעה": "Yoreh De'ah", "אבן העזר": "Even HaEzer",
                     "אבן העזר": "Even HaEzer", "חושן משפט": "Choshen Mishpat", "חשן משפט": "Choshen Mishpat"}


def _title_sa_part(title):
    """The Shulchan Arukh section a commentary's title names ("... Choshen Mishpat",
    "Peri Megadim on Yoreh De'ah, Mishbezot Zahav"), or None."""
    found = re.search(r"(Orach Chayim|Yoreh De'ah|Even HaEzer|Choshen Mishpat)", title or "")
    return found.group(1) if found else None


def _sentence_before(content, start, limit=250):
    """The visible words of the sentence an anchor is in, before it (at most ``limit`` characters)."""
    text = _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", content[max(0, start - limit):start]))
    ends = [m.end() for m in re.finditer(r"[.:](?=\s)", text)]
    return text[ends[-1]:] if ends else text


def _sk_work_title(ref) -> str:
    """A note's work: its index title, or the commentary node it names inside a
    multi-commentary index ("Peri Megadim on Yoreh De'ah, Mishbezot Zahav 43:9")."""
    title = str(getattr(getattr(ref, "index", None), "title", ""))
    try:
        normal = ref.normal()
    except Exception as error:
        if not isinstance(error, (AttributeError, TypeError, ValueError)):
            raise
        return title
    found = re.fullmatch(r"(.+?) \d+(?::\d+)*", normal or "")
    return found.group(1) if found and found.group(1).startswith(title) else title


def _sk_commentator_named(ref, anchor, before, strict=False) -> bool:
    """Whether the anchor (or the words just before it) names the target commentator
    itself, in a single section or with that section printed, and no other writing.

    ``strict`` (``before`` is the anchor's whole sentence): no other commentator of
    _SK_COMMENTATORS is named after it either."""
    title = _sk_work_title(ref)
    entry = next((e for e in _SK_COMMENTATORS if title.startswith(e[0])), None)
    if entry is None:
        return False
    plain = _plain_quotes(before + " " + anchor).replace("־", " ")
    named = list(re.finditer(rf'(?<![א-ת"\'])[ובדהלמשכע]{{0,3}}(?:{entry[1]})(?![א-ת"])', plain))
    if not named:
        return False
    if _SK_OTHER_WRITING_RE.search(plain[named[-1].end():]):
        return False  # another writing named after the commentator, closer to the note
    if strict and any(re.search(rf'(?<![א-ת"\'])[ובדהלמשכע]{{0,3}}(?:{other[1]})(?![א-ת"])',
                                plain[named[-1].end():]) for other in _SK_COMMENTATORS if other is not entry):
        return False  # another commentator named after it, closer to the note
    if entry[2]:
        part = _title_sa_part(title)
        def parts_in(text):
            return {_SA_SPELLED_PARTS.get(m.group(1)) or _SA_PRINTED_PARTS[m.group(1)] for m in re.finditer(
                rf'(?<![א-ת"\'])[ובדלמ]{{0,2}}({_SA_PART_RE}|{"|".join(_SA_SPELLED_PARTS)})(?![א-ת"\'])', text)}
        # Its section after its name ("ביאור הגר"א לחו"מ"), else just before it in the clause
        # ("ביו"ד סי' ק"ח בפתחי תשובה").
        lead = plain[:named[-1].start()]
        lead = lead[max(lead.rfind(mark) for mark in ".:;()[]") + 1:]
        printed = parts_in(plain[named[-1].start():]) or parts_in(lead)
        if part is None or printed != {part}:
            return None  # its section is not printed: the resolver's, unless the source rivals it
    return True


def hundred_note_misread(ref, anchor, ref_factory, source_ref=None, before="", sentence=""):
    """The note a resolver misread as one hundred more: "סק"ט" as ק"ט (109).

    When the anchor prints exactly one single-letter note X and the resolved last
    section is 100 + X, the printed note is X: its Ref when that note has text, the
    target is a siman/se'if-katan commentator the anchor names (with its section
    printed, the source commentary's own, or the resolver's when the source comments
    on no other section this commentator covers) and nothing names the writer's own or
    another writing; else False (drop the citation). None when the anchor says
    nothing of the kind. A commentator named earlier in the anchor's ``sentence``
    (the resolver's work from context: "גם השערי תשובה (סוף סימן רס"ח) ... והדר
    תבריה לגזיזיה (בסימן תקפ"ב (סק"ה)") is named too, when no other commentator
    or writing is named after it.
    """
    sections = list(getattr(ref, "sections", None) or ())
    if ref_factory is None or not sections or sections[-1] < 100 or list(ref.toSections) != sections:
        return None
    if str(getattr(getattr(ref, "index", None), "title", "")).startswith("Shulchan Arukh,"):
        return None  # the code has no se'if katan: explicit_code_commentary_ref reads its commentator
    notes = list(_HUNDRED_NOTE_RE.finditer(_plain_quotes(anchor)))
    if len(notes) != 1:
        return None
    note = _GEMATRIA[notes[0]["a"] or notes[0]["b"]]
    if sections[-1] != 100 + note:
        return None
    rest = _plain_quotes(anchor).replace(notes[0].group(), " ")
    title = _sk_work_title(ref)
    own = str(getattr(getattr(source_ref, "index", None), "title", "")) == str(getattr(ref.index, "title", ""))
    if own and any(title.startswith(e[0]) for e in _SK_COMMENTATORS):
        # "לקמן סק"ז" in Sha'arei Teshuvah: the resolver read the commentary's own
        # note, which needs no name.
        named = True
    else:
        named = _sk_commentator_named(ref, anchor, before)
    if named is False and sentence:
        named = _sk_commentator_named(ref, anchor, sentence, strict=True)
    if named is False:
        return False  # Tur / Beit Yosef / a responsum's paragraph, or nothing names the commentator
    if named is None:
        # A commentator on several sections, none printed: the resolver's section stands
        # ("הש"ך סי' שי"ג סק"ב" in a responsum), unless the source comments on another
        # section that this commentator also covers, a rival reading of the same address.
        part, _own = _sa_source_part(source_ref)
        entry = next(e for e in _SK_COMMENTATORS if title.startswith(e[0]))
        if part and part in entry[2] and _title_sa_part(title) != part:
            return False
    if not re.search(r'(?:סימן|סי\'|סי|ס"ס|ר"ס|סס"י|רס"י|יו"ד|חו"מ|או"ח|אה"ע|ח"מ|י"ד)\s*\(?\s*[א-ת]', rest):
        # No siman printed: only a commentary on the same Shulchan Arukh section, at that
        # very siman, places the note ("עש"ך סק"ח" in Netivot on 66). "שם" is history's.
        part, own_siman = _sa_source_part(source_ref)
        if (own_siman != sections[0] or re.search(r'(?<![א-ת])ו?שם(?![א-ת])', rest)
                or part is None or _title_sa_part(title) != part):
            return False
    normal = ref.normal()
    fixed = re.sub(r"\d+$", str(note), normal)
    if fixed == normal:
        return None
    try:
        candidate = ref_factory(fixed)
    except Exception as error:
        if not (_is_input_error(error) or isinstance(error, (ValueError, IndexError))):
            raise
        return False
    if (candidate.index.title != ref.index.title or list(candidate.sections) != sections[:-1] + [note]
            or not target_has_text(candidate)):
        return False
    return candidate


# ---------------------------------------------------------------------------
# Bavli addresses the resolver misreads from its own NUMBERED parts.
#
# "(ב"ק ד' מ"א)": the parts NAMED ב"ק | NUMBERED ד' | NUMBERED מ"א read, without
# ambiguity, as Mishnah Bava Kamma 4:1 (perek 4, mishnah 1). After a tractate
# that has a Bavli, "ד'" is the printed "דף": the citation is Bava Kamma 41.
# "זבחים (י"א א', י"ג ב')": a list of two amudim folds into one invented amud,
# Zevachim 17b (11a + 13 amudim). Its printed members are separate citations.
# ---------------------------------------------------------------------------
_DAF_LIST_TOKEN_RE = re.compile(r"[א-ת\u0591-\u05c7\"'״׳”“]+|\S")
_DAF_LIST_SIDE_RE = re.compile(r'[סר]?ע"([אב])')
_DAF_LIST_NUMERAL_RE = re.compile(r"ו?([א-ת]{1,3}'?|[א-ת]{1,2}\"[א-ת])")
# A chapter word: "פ'", "פרק", "פ"ד", "פי"א", "ר"פ", "ספ"ב", "ריש", "סוף".
_DAF_LIST_CHAPTER_RE = re.compile(
    r"ו?[בדמל]?(?:פרק|פ'|[רס]\"פ|[רס]?פ\"[א-ת]|[רס]?פ[א-ת]\"[א-ת]|ריש|סוף|שלהי|סו\"פ)")
# A Mishnah word before the address: "ד'" may then be the mishnah's number.
_MISHNAH_CUE_RE = re.compile(
    r"(?<![א-ת])ו?[דכמבל]?ד?(?:תנן|מתני'?|מתניתין|משנה|משנתנו|שנינו|ששנינו|תנינן)(?![א-ת])")
# ... or, in the cited work's name itself, a chapter or halakha word.
_MISHNAH_NAMED_CUE_RE = re.compile(r"משנ|מתני|פרק|(?<![א-ת])ו?[בדמל]?[רס]?פ['\"]|הלכ|הל'")
_MISHNAH_DAF_REST_RE = re.compile(
    r"\s*,?\s*ד'\s*(?P<daf>[א-ת]{1,3}'?|[א-ת]{1,2}\"[א-ת])"
    r"(?P<amud>\s*[.:]|\s*,\s*(?P<comma>[אב])'?|\s+[סר]?ע\"(?P<ayin>[אב])|\s+(?P<word>[אב])')?\s*")


def _daf_list_norm(token):
    return _NIQQUD_RE.sub('', token).replace('״', '"').replace('׳', "'").replace('”', '"').replace('“', '"')


def _canonical_daf_numeral(token):
    """The daf of a printed numeral token ("י"ג", "קנ"ב", "ז'", "וי"ג"), or None."""
    match = _DAF_LIST_NUMERAL_RE.fullmatch(token)
    if match is None:
        return None
    letters = re.sub(r"[^א-ת]", "", match[1])
    if token.startswith("ו") and match[1] == token and _is_canonical_numeral(letters):
        return _numeral(letters)  # "ו'" is six, not a conjunction
    return _numeral(letters) if _is_canonical_numeral(letters) else None


def printed_daf_members(text, names=frozenset()):
    """The daf addresses printed in a citation's address text ("(י"א א', י"ג ב')").

    Returns (members, numerals, clean, chapter). Each member is a dict with ``dafs``
    (the dafim its numeral can be), ``side`` ('א'/'ב' or None), ``both`` (both amudim
    printed), ``ambiguous`` (an amud letter that may be a daf, or "ד'" that may be
    "דף") and its ``start``/``end`` in ``text``. ``numerals`` counts the printed
    numbers the resolver may combine (a daf and an amud letter each count). ``clean``
    is False when another word is printed among them; ``chapter`` when a chapter
    word ("פ'", "פ"ד", "פרק", "ר"פ") is. ``names`` are the cited tractate's one-word
    titles: "(ע"ז ב' ע"ב)" repeats "ע"ז", which is no daf 77.
    """
    members, numerals, clean, chapter, page_word = [], 0, True, False, False
    tokens = [(m.start(), m.end(), _daf_list_norm(m.group())) for m in _DAF_LIST_TOKEN_RE.finditer(
        _QUOTE_HTML_TAG_RE.sub(lambda tag: ' ' * len(tag.group()), text))]

    def member(dafs, left, right, ambiguous=False):
        members.append({'dafs': set(dafs), 'side': None, 'both': False, 'ambiguous': ambiguous,
                        'start': left, 'end': right})
    i = 0
    while i < len(tokens):
        left, right, token = tokens[i]
        following = tokens[i + 1] if i + 1 < len(tokens) else (right, right, '')
        last = members[-1] if members else None
        i += 1
        if token in ',;()[]':
            page_word = False
            if last is not None and token in '()[]':
                last['sealed'] = True  # "(ע"ד:) ב": a bracket ends the member
            continue
        if token in '.:':
            if (last is not None and last['side'] is None and last['end'] == left and not last['ambiguous']
                    and not last.get('sealed')):
                last['side'], last['end'] = ('א' if token == '.' else 'ב'), right
                last['bare'] = False  # "ב:" is daf 2b
                if following[0] == right and following[2] in ('א', 'ב'):
                    # "יב:ב": the daf, a colon and its amud letter.
                    last['side'], last['end'] = following[2], following[1]
                    numerals += 1
                    i += 1
            continue
        if token in names or (token[:1] in 'ובד' and token[1:] in names):
            if last is not None:
                last['sealed'] = True
            page_word = False
            continue
        if token in ('עד', 'ועד', '-', '–', '—'):
            clean, page_word = False, False  # a range: "דף ע"א ע"ב עד דף ע"ג"
            continue
        if not page_word and _DAF_LIST_CHAPTER_RE.fullmatch(token) and not (
                re.fullmatch(r'פ"[א-ת]', token) and _canonical_daf_numeral(token)
                and (following[2] in ('.', ':') and following[0] == right
                     or re.fullmatch(r"[אב]'?|[סר]?ע\"[אב]", following[2]))):
            # "פ"ה ב'" is daf 85b; "(פ"ד דף מ"ט ב)", "(פ' בא לו)" and "פ' א'" cite a chapter.
            chapter, page_word = True, False
            continue
        if token in ('דף', 'ודף', 'בדף', 'דדף'):
            page_word = True
            continue
        if token == "ד'" and not page_word:
            numerals += 1
            if following[2] in ('ע"א', 'ע"ב'):
                # "ד' ע"ב": daf 4b, or "דף ע"ב" (daf 72).
                member({4, 70 + _GEMATRIA[following[2][-1]]}, left, following[1], ambiguous=True)
                i += 1
                continue
            if (_canonical_daf_numeral(following[2]) and not re.fullmatch(r"[אב]'?", following[2])
                    and not _DAF_LIST_SIDE_RE.fullmatch(following[2])):
                numerals -= 1
                page_word = True  # "ד' מ"ט" is "דף מ"ט"
                continue
            if last is not None and last['side'] is not None and re.fullmatch(r"[אב]'?", following[2]):
                # "(ג' ב' ד' ב')": after a complete amud, the next amud of daf 4.
                member({4}, left, right)
                continue
            member({4}, left, right, ambiguous=True)  # "ד' ב'": daf 4b, or "דף ב'"
            continue
        if (re.fullmatch(r"ו(?:[אב]'?|[סר]?ע\"[אב])", token) and last is not None
                and last['side'] not in (None, token.rstrip("'")[-1]) and not last.get('sealed')):
            last['both'] = True  # "מז א וב", "ע"א וע"ב": both amudim of the daf
            numerals += 1
            continue
        side = _DAF_LIST_SIDE_RE.fullmatch(token)
        if side is not None:
            if page_word and token in ('ע"א', 'ע"ב'):
                member({70 + _GEMATRIA[side[1]]}, left, right)  # "דף ע"א" is daf 71
                numerals += 1
                page_word = False
            elif last is None or last['side'] is not None or last.get('sealed'):
                if token not in ('ע"א', 'ע"ב'):
                    clean = False
                    continue
                numerals += 1
                if last is not None and not last.get('sealed') and last['side'] not in (None, side[1]):
                    # "כ"ח ע"א, ע"ב": both amudim of daf 28, unless "ע"ב" is daf 72.
                    last['both'] = True
                    member({70 + _GEMATRIA[side[1]]}, left, right, ambiguous=True)
                else:
                    member({70 + _GEMATRIA[side[1]]}, left, right)  # "(ע"ב א' ב')": daf 72
            else:
                last['side'], last['end'] = side[1], right
            continue
        if re.fullmatch(r"[אב]'?", token) and last is not None and not page_word and not last.get('sealed'):
            numerals += 1
            if last['side'] is None and not last['ambiguous']:
                last['side'], last['end'] = token[0], right
                continue
            if last['side'] is not None and last['side'] != token[0]:
                last['both'] = True  # "קכ"ו א' ב'": both amudim, unless "ב'" is daf 2
            member({_GEMATRIA[token[0]]}, left, right, ambiguous=True)
            continue
        daf = _canonical_daf_numeral(token)
        if daf is None and re.fullmatch(r'ד[א-ת]{1,2}"[א-ת]', token):
            daf = _canonical_daf_numeral(token[1:])  # "די"ח": "דף י"ח"
        page_word = False
        if daf is None:
            clean = False
            continue
        numerals += 1
        member({daf}, left, right)
        members[-1]['bare'] = token in ('א', 'ב')  # an amud letter as often as daf 1 or 2
    return members, numerals, clean, chapter


def _daf_list_address(rr, start, end, *, single_name=False):
    """Where a citation's address starts: after its last NAMED part, all later parts NUMBERED.

    ``single_name`` requires the citation to be one NAMED part and its numbers.
    """
    parts = getattr(getattr(rr, 'raw_entity', None), 'raw_ref_parts', None) or ()
    kinds = [getattr(getattr(part, 'type', None), 'name', None) for part in parts]
    if 'NAMED' not in kinds or any(kind not in ('NAMED', 'NUMBERED') for kind in kinds):
        return None
    last_named = len(kinds) - 1 - kinds[::-1].index('NAMED')
    if last_named == len(kinds) - 1 or (single_name and (kinds[0] != 'NAMED' or last_named != 0)):
        return None
    span = getattr(parts[last_named], 'span', None)
    if span is None:
        return None
    named_end = start + span.range[1]
    return named_end if start < named_end <= end else None


def _tractate_word_titles(index):
    """The tractate's one-word Hebrew titles ("ע"ז", "ב"ק", "שבת"), normalized."""
    titles = set()
    for getter in ('all_titles', 'get_title'):
        try:
            found = getattr(index, getter)('he')
        except Exception as error:
            if not isinstance(error, (AttributeError, TypeError, ValueError, KeyError)):
                raise
            continue
        titles.update([found] if isinstance(found, str) else found or ())
    return frozenset(_daf_list_norm(title) for title in titles if title and ' ' not in title.strip())


def folded_daf_list(rr, ref, content, start, end) -> bool:
    """Whether a resolved Bavli amud is none of the dafim its citation prints.

    "זבחים (י"א א', י"ג ב')" resolves to Zevachim 17b and "תענית (ה:ב)" to Taanit 6a:
    the resolver folds two printed numbers or more into one address. A target the
    address prints (any member, each end of a range) is the resolver's own reading
    and stays, and so does any chapter citation ("(פ' בא לו)", "(ר"פ ה)") or an
    address with another word in it.
    """
    index = getattr(ref, 'index', None)
    if not _bavli_tractate_itself(index) or not getattr(ref, 'sections', None):
        return False
    named_end = _daf_list_address(rr, start, end)
    if named_end is None:
        return False
    members, numerals, clean, chapter = printed_daf_members(content[named_end:end],
                                                           _tractate_word_titles(index))
    if numerals < 2 or chapter or not clean or not members:
        return False  # only an address of numbers alone is read here
    first, last = ref.sections[0], ref.toSections[0]

    def printed(amud, any_side=False):
        daf, side = (amud + 1) // 2, 'א' if amud % 2 else 'ב'
        return any(daf in member['dafs'] and (any_side or member['side'] in (None, side)
                                              or member['both'] or member['ambiguous'])
                   for member in members)
    if first % 2 == 1 and last == first + 1:
        return not printed(first, any_side=True)  # a whole daf
    if last != first:
        # A range ("Bekhorot 51b:12-52a:1", a mishnah across two amudim) folds
        # nothing when an amud it covers is printed.
        return not any(printed(amud) for amud in range(first, last + 1))
    return not printed(first)


# Words that name the Gemara before a tractate's name ("בגמרא מנחות", "במסכת ביצה").
_DAF_LIST_LEAD_WORD_RE = re.compile(r"ו?[בדלמ]?ה?(?:מס'|מסכת|מסכתא|גמ'|גמרא|ש\"ס|בבלי)")


def _names_tractate(named, index) -> bool:
    """Whether a citation's name is the tractate's own title or its abbreviation ("מנחו'").

    Gemara words before it ("בגמ'", "במסכת") and one proclitic are allowed; a writer,
    a work or any other word is not.
    """
    words = _daf_list_norm(_QUOTE_HTML_TAG_RE.sub(' ', named)).replace('(', ' ').replace('[', ' ').split()
    while len(words) > 1 and _DAF_LIST_LEAD_WORD_RE.fullmatch(words[0]):
        words = words[1:]
    name = ' '.join(words)
    titles = set()
    for getter in ('all_titles', 'get_title'):
        try:
            found = getattr(index, getter)('he')
        except Exception as error:
            if not isinstance(error, (AttributeError, TypeError, ValueError, KeyError)):
                raise
            continue
        titles.update([found] if isinstance(found, str) else found or ())
    titles = {' '.join(_daf_list_norm(title).split()) for title in titles if title}
    for candidate in (name, name[1:] if name[:1] in 'ובדלמכ' else None,
                      name[2:] if name[:2] in ('וב', 'ומ', 'וד', 'ול', 'דב', 'מב', 'וכ') else None):
        if not candidate:
            continue
        if candidate in titles:
            return True
        letters = candidate[:-1]
        if (candidate.endswith("'") and len(letters) >= 3 and re.fullmatch(r'[א-ת]+', letters)
                and any(title.startswith(letters) and ' ' not in title for title in titles)):
            return True  # "מנחו'", "סנהדר'", "כתובו'"
    return False


def split_folded_daf_list(rr, content, ref_factory):
    """One citation per printed amud of an address the resolver folded into another.

    "זבחים (י"א א', י"ג ב')" cites Zevachim 11a and 13b, not the 17b it resolves to.
    Only a citation of one tractate title and a complete list of explicit amudim
    ("י"א א', י"ג ב'", "סד, ב. צ, ב", "ח' סע"ב. ל"ד ב'", "יב:ב") is rebuilt; each
    member must be an amud of that tractate with text. A writer, a commentary
    qualifier, a chapter word, an amud-less or ambiguous member, a range or any
    other word keeps it whole, and the guard in process_batch then drops it.
    """
    if (ref_factory is None or getattr(rr, 'resolution_failed', False) or getattr(rr, 'is_ambiguous', False)
            or getattr(rr, 'text_rebuilt', False)):
        return ()
    ref = getattr(rr, 'ref', None)
    if ref is None:
        return ()
    contextual = getattr(getattr(rr, 'context_type', None), 'name', None) is not None
    raw = rr.raw_entity
    start, end = raw.span.range
    named_end = _daf_list_address(rr, start, end)
    kinds = [part.type.name for part in raw.raw_ref_parts]
    if named_end is None or not folded_daf_list(rr, ref, content, start, end):
        return ()
    lead_start, chapter_lead = start, None
    named_at = [i for i, kind in enumerate(kinds) if kind == 'NAMED']
    if (kinds[0] == 'NAMED' and len(named_at) > 1
            and not _names_tractate(content[start:named_end], ref.index)
            and all(_CHAPTER_LEAD_RE.match(_alias_text(raw.raw_ref_parts[i].text)) for i in named_at[:-1])):
        # "בפרק חלק (סנהדרין קב ב)": the chapter's name, then the bracket the tractate
        # and its daf are printed in; the citation is rebuilt from the bracket, and
        # each amud must be in that chapter.
        lead_start = start + raw.raw_ref_parts[named_at[-1]].span.range[0]
        between = content[start + raw.raw_ref_parts[named_at[-2]].span.range[1]:lead_start]
        if not re.fullmatch(r'\s*[(\[]\s*', _QUOTE_HTML_TAG_RE.sub(' ', between)):
            return ()
        chapter_lead = content[start:start + raw.raw_ref_parts[named_at[-2]].span.range[1]]
        if not re.match(rf"(?:\s|{_QUOTE_HTML_TAG})*[)\]]", content[end:]):
            return ()  # the bracket closes at the citation's end
    elif contextual:
        return ()  # a context's reading; only a printed tractate in its bracket is rebuilt
    elif kinds[0] != 'NAMED':
        # "כ"ז בב"ב דף ע"ו א'": "כ"ז" (כל זה) read as a number before the tractate,
        # and folded with its amud into 89a. One such word alone may lead the name;
        # the citation is rebuilt from the name on.
        first_named = kinds.index('NAMED')
        if kinds.count('NAMED') != 1 or any(kind != 'NUMBERED' for kind in kinds[:first_named]):
            return ()
        lead_start = start + raw.raw_ref_parts[first_named].span.range[0]
        if len(_QUOTE_HTML_TAG_RE.sub(' ', content[start:lead_start]).split()) != 1:
            return ()
    if not _names_tractate(content[lead_start:named_end], ref.index):
        return ()  # "בגמ' (סנהדרין" may lead it; "ובהלכותיו (עירובין" or a writer may not
    address = content[named_end:end]
    members, _numerals, clean, chapter = printed_daf_members(address, _tractate_word_titles(ref.index))
    visible = _daf_list_norm(_QUOTE_HTML_TAG_RE.sub(' ', address))
    if (not clean or chapter or not members or len(members) > 6
            or any(member['side'] is None or member['both'] or member['ambiguous']
                   or member.get('bare') for member in members)
            or re.search(r"[-–—]|(?<![א-ת])עד(?![א-ת])", visible)
            or re.search(r"[(\[]", _QUOTE_HTML_TAG_RE.sub(" ", address[members[0]['end']:]))
            or re.match(r'(?:\s|[)\]])*[במ]?דפי\s+(?:ה)?רי["״]ף', _QUOTE_HTML_TAG_RE.sub(" ", content[end:]))):
        # A bracket opened after the first member is a note on it, not a member:
        # "לו ב [דף יח א מדפי הרי"ף]" is the Rif's page.
        return ()
    lead = _daf_list_norm(_QUOTE_HTML_TAG_RE.sub(' ', content[lead_start:named_end + members[0]['start']]))
    opened = re.search(r"[(\[][^()\[\]]*$", lead)
    closed = re.search(r"[)\]]", visible)
    if opened is not None:
        # The whole bracket is the list: it closes at the span's end, or right after it.
        if closed is not None:
            if visible[closed.end():].strip():
                return ()
        elif not re.match(rf"(?:\s|{_QUOTE_HTML_TAG})*[)\]]", content[end:]):
            return ()
    elif closed is not None or re.match(
            r"\s*(?:[א-ת]{1,3}['׳]|[א-ת]{1,2}[\"״][א-ת]|[סר]?ע[\"״][אב])(?![א-ת])",
            _QUOTE_HTML_TAG_RE.sub(' ', content[end:])):
        return ()  # an unbracketed list must end where the citation ends
    if (citation_local_attribution(content, start, end) or commentary_qualifier_after(content, end)
            or postfix_interpretation_qualifier(content, end)):
        return ()
    tractate = ref.index.title
    targets, seen = [], set()
    for member in members:
        (daf,) = member['dafs']
        if (daf, member['side']) in seen:
            return ()
        seen.add((daf, member['side']))
        target = _amud_ref(tractate, daf, member['side'], ref_factory)
        if (target is None or getattr(target.index, 'title', None) != tractate
                or not target_has_text(target)):
            return ()
        targets.append(target)
    if chapter_lead is not None:
        spelled = chapter_lead_names(_alias_text(chapter_lead))
        chapters = [whole for whole, names in _book_chapters(tractate) if spelled & names]
        if len(chapters) != 1 or not all(chapters[0].contains(target) for target in targets):
            return ()  # the chapter's name must place every printed amud
    from sefaria.model.linker.ref_part import RawRef

    result = []
    offset = named_end - start
    for i, (target, member) in enumerate(zip(targets, members)):
        left = lead_start - start if i == 0 else offset + member['start']
        right = offset + member['end']
        span = raw.span.doc.subspan(slice(start + left, start + right))
        parts = [part.realign_to_new_raw_ref(raw.span, span) for part in raw.raw_ref_parts
                 if left <= part.span.range[0] and part.span.range[1] <= right]
        result.append(_TextRebuiltCitation(RawRef(span, raw.lang, parts), target))
    return tuple(result)


@functools.lru_cache(maxsize=64)
def _first_bavli_daf(tractate, ref_factory):
    try:
        first = ref_factory(tractate).first_available_section_ref()
        return (first.sections[0] + 1) // 2 if first is not None and first.sections else None
    except Exception as error:
        if isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError)) or _is_catalog_miss(error):
            return None
        raise


def mishnah_daf_misread(rr, ref, content, start, end, ref_factory):
    """The Bavli daf of "<tractate> ד' <numeral>" that the resolver read as a Mishnah.

    "(ב"ק ד' מ"א)", "בב"ק ד' פ"ח", "בכתו' ד' י"ב" resolve to Mishnah Bava Kamma 4:1,
    8:4 and Ketubot 4:12: "ד'" read as perek (or mishnah) 4. After the name of a
    tractate that has a Bavli it is "דף". Returns the Bavli Ref (its printed amud,
    else the whole daf), False when that daf has no text (the Mishnah reading is
    wrong all the same), or None when the citation is not this shape: a Mishnah
    word ("משנה ב"ק ד' מ"א", "דתנן", "פרק"), "ד' מ' א'" (mishnah 1), a Mishnah-only
    tractate, or Tamid's Mishnah chapters before its Bavli begins.
    """
    title = getattr(getattr(ref, 'index', None), 'title', '') or ''
    if ref_factory is None or not title.startswith('Mishnah '):
        return None
    named_end = _daf_list_address(rr, start, end, single_name=True)
    if named_end is None:
        return None
    named = _daf_list_norm(_QUOTE_HTML_TAG_RE.sub(' ', content[start:named_end]))
    rest = _daf_list_norm(_QUOTE_HTML_TAG_RE.sub(' ', content[named_end:end]))
    match = _MISHNAH_DAF_REST_RE.fullmatch(rest)
    if match is None or _MISHNAH_CUE_RE.search(named) or _MISHNAH_NAMED_CUE_RE.search(named):
        return None
    before = _daf_list_norm(_QUOTE_HTML_TAG_RE.sub(' ', content[max(0, start - 40):start]))
    if _MISHNAH_CUE_RE.search(' '.join(before.split()[-4:])):
        return None
    letters = re.sub(r"[^א-ת]", "", match['daf'])
    if not _is_canonical_numeral(letters):
        return False
    after = _daf_list_norm(_QUOTE_HTML_TAG_RE.sub(' ', content[end:end + 12]))
    if letters in ('מ', 'ה') and (match['word'] or re.match(r"\s*[א-ת]{1,2}['\"]", after)):
        return None  # "ד' מ' א'": perek 4, mishnah (halakha) 1
    if match['amud'] is None and re.match(r"\s*(?:[א-ת]{1,2}\"[א-ת]|[א-ת]{1,3}')(?![א-ת])", after):
        return None  # the address continues past the span: not one daf
    tractate = title[len('Mishnah '):]
    try:
        bavli = ref_factory(tractate)
    except Exception as error:
        if isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError)) or _is_catalog_miss(error):
            return None
        raise
    if not _bavli_tractate_itself(getattr(bavli, 'index', None)):
        return None
    tractate = bavli.index.title  # "Mishnah Ta'anit" is the Bavli's "Taanit"
    daf = _numeral(letters)
    side = (_PUNCT_SIDE[match['amud'].strip()] if match['amud'] and match['amud'].strip() in _PUNCT_SIDE
            else match['comma'] or match['ayin'] or match['word'])
    target = None
    if side:
        target = _amud_ref(tractate, daf, side, ref_factory)
    else:
        try:
            target = ref_factory(f"{tractate} {daf}")
        except Exception as error:
            if not (isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError))
                    or _is_catalog_miss(error) or _is_input_error(error)):
                raise
    if target is not None and getattr(target.index, 'title', None) == tractate and target_has_text(target):
        return target
    first = _first_bavli_daf(tractate, ref_factory)
    return None if first is not None and daf < first else False


def sa_comment_opening_note(content, spans, source_ref, ref_factory):
    """(Ref, start, end) of a comment that opens with its note's bracketed address alone.

    "(סימן שע"א בט"ז ס"ק ג') רוצה להוכיח ..." in a commentary on one Shulchan Arukh
    section: the brackets hold nothing but the address sa_commentator_note_ref reads.
    None when any of the model's citations (``spans``) touches the brackets: its own
    path decided.
    """
    if (source_ref is None or ref_factory is None
            or not re.match(r'\s*(?:<[^>]*>\s*)*[(\[]', content)
            or not re.search(r'ס[״"]ק|סק[״"]|סעיף\s+קטן', content[:300])):
        return None
    text, offsets = _visible_with_offsets(content)
    found = re.match(r'\s*[(\[]\s*', text)
    if found is None:
        return None
    close = re.compile(r'[)\]]').search(text, found.end(), found.end() + 60)
    if close is None:
        return None
    start, end = offsets[found.end()], offsets[close.start() - 1] + 1
    while end > start and content[end - 1].isspace():
        end -= 1
    if any(a < close.start() + 1 and found.start() < b for a, b in
           ((_visible_at(offsets, a), _visible_at(offsets, b)) for a, b in spans)):
        return None
    note = sa_commentator_note_ref(content, start, end, source_ref, ref_factory)
    if not note or note[2] != end:
        return None  # the brackets hold more than the address
    return note


def has_unproven_code_number(rr, ref) -> bool:
    """Do not turn common prose/halakhot abbreviations into Rambam segments.

    Bare לא / כ׳ / מה״נ may be prose, unlike explicitly labelled הלכה כ׳.
    Omit the ambiguous reading; a coincidentally existing segment proves no number.
    """
    if not getattr(getattr(ref, "index", None), "title", "").startswith("Mishneh Torah,"):
        return False
    return any(getattr(getattr(part, "type", None), "name", None) == "NUMBERED"
               and _NIQQUD_RE.sub("", _plain_quotes(getattr(part, "text", ""))).strip()
               in {"לא", "כ'", 'מה"נ'}
               for part in getattr(rr.raw_entity, "raw_ref_parts", ()))


# --- Prose and foreign-work readings of an otherwise resolvable citation ---------------
# (link reports v42: B.12, B.14, B.15, B.17, B.19)

def _fp_plain(text: str) -> str:
    return _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", text)))


def _fp_prefixless(word: str) -> list[str]:
    """The word and its forms without up to three leading prefix letters (ו, ה, ב, ...)."""
    forms = [word]
    while len(forms) < 4 and len(forms[-1]) > 2 and forms[-1][0] in "והבדשכלמ":
        forms.append(forms[-1][1:])
    return forms


def _fp_parts(rr):
    return [(getattr(getattr(part, "type", None), "name", None), getattr(part, "text", ""))
            for part in getattr(getattr(rr, "raw_entity", None), "raw_ref_parts", ())]


_DEFINITE_PARASHA_RE = re.compile(r"^[ובלמכשד]{0,3}(?:פרשת|פר'|פ')\s*ה(?P<name>[א-ת]+)$")
# The opening tag of the bold/heading element that may hold a whole section heading.
_FP_OPEN_TAG_RE = re.compile(r"<(?P<tag>b|strong|h[1-6])(?:\s[^>]*)?>\s*$", re.I)


def definite_parasha_misread(rr, ref, content: str, start: int, end: int) -> bool:
    """"פרשת הדברים שאירעו" is "the account of the events", not Parashat Devarim.

    Sefaria's resolver strips a definite article after "פרשת", so a common noun
    phrase can resolve to a weekly portion. The article is a real way to name
    several portions ("פרשת המשפטים", "בפרשת השמיני"), so only two shapes are
    rejected: the definite name followed at once by a relative clause ("ש..."),
    which modifies the noun, not the portion; and the definite form of a
    portion named like its own book ("הדברים", "השמות"), which is the plain
    plural noun. A whole bold heading ("<b>פרשת הדברים:</b>") still names the
    portion of its own section.
    """
    parts = _fp_parts(rr)
    if not parts or any(kind != "NAMED" for kind, _ in parts):
        return False
    index = getattr(ref, "index", None)
    is_range = getattr(ref, "is_range", None)
    if _top_category(index) != "Tanakh" or not callable(is_range) or not is_range():
        return False
    anchor = _fp_plain(content[start:end]).strip()
    match = _DEFINITE_PARASHA_RE.match(anchor)
    if match is None or "ה" + match["name"] == "האזינו":
        return False
    following = _fp_plain(content[end:end + 40])
    if re.match(r"ש[א-ת]{2,}", following) and not re.match(r"(?:שם|של|שלו|שלה)(?![א-ת])", following):
        return True
    try:
        book = index.get_title("he")
    except Exception:
        return False
    if match["name"] != book:
        return False
    opened = _FP_OPEN_TAG_RE.search(content[:start])
    if opened is not None:
        closing = re.match(rf"\s*[:.]?\s*</{opened['tag']}\s*>", content[end:], re.I)
        if closing is not None:
            return False  # the section heading names its own portion
    return True


# --- A bare one-word portion name -------------------------------------------------------
# (Otzaria/otzaria#7631) Sefaria's resolver links any single word that spells a weekly
# portion's name to the whole portion: "וַיָּשׇׁב" in II Kings 1:13 became Parashat Vayeshev,
# "נח)" and "צו)" (paragraphs 58 and 96) became Noach and Tzav, "(לך) [לי]" (a textual
# emendation) became Lech Lecha, and Aspaklaria's "(בשלח)" (Yalkut Reuveni's place) became
# the Torah portion. A portion named by its word alone is a citation only with proof.

# A word that names the portion it precedes ("בפרשה וירא", "סדר נח"). "פ'" may also be a
# chapter ("פ' נח" in Psalms) and "ס'" a siman, so neither proves a portion; "הפרשת" is
# "the separating of", "מפרשת" "explains", "כסדר" "in order".
_PORTION_MARKER_RE = re.compile(r"[ובלדש]{0,2}(?:פרשת|פר'|פרשתא|סדר|סדרת|סדרה)|[ובלדשמ]{0,2}ה?פרשה")
# "(סוף יתרו)", "(ר"פ בהר)": a place in the portion printed inside the same parenthesis.
_BP_POSITION_WORDS = frozenset({
    "סוף", "בסוף", "ובסוף", "וסוף", "סיף", "בסיף", "ריש", "ברישא", 'ס"פ', 'בס"פ', 'וס"פ', 'ר"פ', 'בר"פ',
    'ור"פ', "תחלת", "תחילת", "בתחלת", "בתחילת"})
_BP_SEE_WORDS = frozenset({"עיין", "ועיין", "עי'", "ועי'", "ע'", "וע'", "ראה", "וראה"})
# "בפרשת היום (נח)": this week's portion.
_BP_THIS_WEEK = frozenset({"היום", "השבוע", "דהיום", "דהשבוע", "דיומא"})
# A heading that adds the special Shabbat, the new month or the year to the portion's name:
# "משפטים ופ' שקלים", "<b>תרומה ור"ח אדר שנת תרע"ג.</b>", "ויקהל ופרה שנת תר"פ".
_BP_HEADING_ADDITION_RE = re.compile(
    r"(?:ו(?:פ'|פרשת)?\s*(?:שקלים|זכור|פרה|החדש|החודש|ר\"ח(?:\s+[א-ת]+)?|ראש\s+חו?דש(?:\s+[א-ת]+)?|חנוכה"
    r"|שבת\s+(?:שובה|שירה|הגדול|נחמו|חזון|חנוכה|ר\"ח))\s*)?(?:שנת\s+[א-ת\"']+\s*)?[.:]?")
_BP_DIVINE = frozenset({"ה", "ד", "יי", "ידוד", "השם", "יהוה", "יקוק", "הויה", "הוי"})
_BP_DIVINE_FORM_RE = re.compile(r"[ובלמכשה]{1,2}(?:יהוה|יקוק|ידוד)")
# "בה'", "לה'", "וה'": a prefixed abbreviated name, spelled out before the words are read.
_BP_PREFIXED_NAME_RE = re.compile(r"(?<![א-ת])([ובלמכש]{1,2})(?:ה|ד|יי)['\u05f3](?![א-ת])")
_BP_QUOTE_TAIL = frozenset({"וגו", "וגומר", "וכו", "כו", "וגו׳"})
_BP_SENTENCE_STOP_RE = re.compile(r"[:.;]|\(|\[")
# Words that introduce a quotation of Scripture.
_BP_QUOTE_INTRO = frozenset({"שנאמר", "שנא", "שנ", "ונאמר", "נאמר", "כתיב", "דכתיב", "וכתיב", "כדכתיב",
                             "ככתוב", "שכתוב", "וכתוב", "כמש", "וכמש", "הפסוק", "בפסוק", "מקרא", "קרא"})
# Common to many portions: no proof of one ("ויאמר ה' אל משה", "בני ישראל").
_BP_GENERIC = frozenset({"ויאמר", "וידבר", "לאמר", "אמר", "ויאמרו", "משה", "אהרן", "ישראל", "בני", "אלהים",
                         "אלקים", "אלהיך", "אלקיך", "אלהיכם", "אלקיכם", "דבר", "האלה", "הזה", "הזאת",
                         "ויהי", "והיה", "היום", "אשר", "ויעש", "צוה", "כאשר", "ארץ", "הארץ"})
# Works arranged by the weekly portions: "(X)" right after one is that work's own place
# ("בתו"כ (בחוקותי)", "במדרש (וישב)"), as "בספר X בפרשת Y" is (work_governed_parasha_ref).
_BP_WORK_OWNERS = frozenset({
    'תו"כ', "ספרא", "ספרי", "מכילתא", "מדרש", "המדרש", "מדרשו", "מדרשים", "תנחומא", "ילמדנו", "ילקוט",
    "הילקוט", "ילק\"ש", 'יל"ש', "זהר", "הזהר", 'זוה"ק', 'הזוה"ק', 'זה"ק', "תיקונים", "פסיקתא", "רבה", 'מד"ר',
    'ב"ר', 'שמו"ר', 'ויק"ר', 'במד"ר', 'דב"ר', "רבות", 'רש"י', 'פרש"י', 'פירש"י', 'רמב"ן', "ראב\"ע",
    "אלשיך", "אברבנאל", 'אוה"ח', "ספורנו", "חזקוני", 'בעה"ט', "תרגום", "אונקלוס", "יונתן", "ספר", "ס'"})


def _bp_key(word: str) -> str:
    """Spelling-tolerant comparison key for a quoted Scripture word.

    Divine names in any printed form (also with a prefix letter) are one key;
    "אלקים" is "אלהים"; final letters are medial; inner ו/י (plene spelling) are ignored.
    """
    if word in _BP_DIVINE or _BP_DIVINE_FORM_RE.fullmatch(word):
        return "#שם"
    word = word.replace("אלק", "אלה").translate(_QE_FINALS)
    if len(word) > 2 and word[0] == "ו":
        word = word[1:]  # "בשכבך" quotes "ובשכבך"
    return word[:1] + re.sub("[וי]", "", word[1:])


def _bp_quote_words(text: str) -> list:
    return list(hebrew_quote_words(_BP_PREFIXED_NAME_RE.sub(r"\1יהוה", _plain_quotes(text))))


# Letter-size marks inside a word ("שְׁמַ֖<big>ע</big>") must not split it.
_BP_INLINE_TAG_RE = re.compile(r"</?(?:big|small|span|sup|sub|b|i|u|font)(?:\s[^>]*)?>", re.I)


# The written form (ketiv) of a word read otherwise: quoters quote the reading (qere).
_BP_KETIV_RE = re.compile(r'<span class="mam-kq-k">.*?</span>', re.S)


def bare_portion_words(text: str) -> str:
    """" key key key " for a portion's Hebrew text; single letters are {פ}/{ס} marks."""
    words = hebrew_quote_words(_BP_INLINE_TAG_RE.sub("", _BP_KETIV_RE.sub("", text)))
    return " " + " ".join(_bp_key(w) for w in words if len(w) > 1) + " "


_BP_PORTION_TEXTS = {}


def _bp_portion_text(normal: str) -> str:
    """The portion's comparison keys; only a missing address or text is cached as empty.

    A database or other unexpected failure propagates (the book fails loudly and is
    retried) instead of silently unlinking every bare name for the worker's life.
    """
    if normal not in _BP_PORTION_TEXTS:
        from sefaria.model import Ref

        try:
            text = Ref(normal).text("he").as_string()
        except Exception as error:
            if not (isinstance(error, (ValueError, IndexError, KeyError)) or _is_catalog_miss(error)):
                raise
            text = ""
        if len(_BP_PORTION_TEXTS) > 256:
            _BP_PORTION_TEXTS.clear()
        _BP_PORTION_TEXTS[normal] = bare_portion_words(text)
    return _BP_PORTION_TEXTS[normal]


def _bp_run_found(words, portion: str, *, from_end: bool) -> int:
    """Length of the longest run of quoted words, from the quotation's start (or end), in the portion."""
    keys = [_bp_key(w) for w in words]
    best = 0
    for size in range(1, len(keys) + 1):
        run = keys[-size:] if from_end else keys[:size]
        if f" {' '.join(run)} " not in portion:
            break
        best = size
    return best


def _bp_content(word: str) -> bool:
    return len(word) >= 3 and word not in _QE_FUNCTION and word not in _BP_GENERIC


def _bp_proves(run) -> bool:
    """Two distinctive words, or one long one in a run of three: common words prove no verse."""
    distinctive = [w for w in run if _bp_content(w)]
    named = len(run) >= 3 and any(w in _BP_DIVINE for w in run)  # "ויפץ ה' אותם"
    return bool(distinctive) and (len(distinctive) + named >= 2 or len(run) >= 4
                                  or len(run) >= 3 and any(len(w) >= 5 for w in distinctive))


def _bp_near_run(words, portion: str, *, from_end: bool) -> bool:
    """A quotation of four words or more with one word changed, added or left out
    ("על"/"אל", "ובמועדיכם", "אשר לו יעדה" for "אשר לא [לו] יעדה").

    The run starts at the quotation's edge, its last word matches, and at least three
    distinctive words (not a divine name, not "ויאמר ... משה") match the portion.
    """
    keys = [_bp_key(w) for w in words]
    tokens = portion.split()
    if from_end:
        keys, words, tokens = keys[::-1], list(words)[::-1], tokens[::-1]
    if len(keys) < 4:
        return False
    for at, token in enumerate(tokens):
        if token != keys[0]:
            continue
        i, j, edited, matched = 0, at, False, []
        while i < len(keys) and j < len(tokens):
            if tokens[j] == keys[i]:
                matched.append(i)
                i, j = i + 1, j + 1
                continue
            if edited:
                break
            edited = True
            if j + 1 < len(tokens) and tokens[j + 1] == keys[i]:
                j += 1  # a word the quotation leaves out
            elif i + 1 < len(keys) and keys[i + 1] == tokens[j]:
                i += 1  # a word the writer adds
            else:
                i, j = i + 1, j + 1  # one word changed
        if not matched or len(matched) + (1 if edited else 0) < 4 or matched[-1] < 3:
            continue
        if sum(1 for i in matched if _bp_content(words[i])) >= 3:
            return True
    return False


def _bp_quoted_verse(content: str, start: int, end: int, portion: str, word: str = "") -> bool:
    """The parenthesized name sits beside a quotation of its own portion's verse.

    "שנאמר (משפטים) עזוב תעזוב עמו", "ויפץ ה' אותם (נח)": the quoted words, read from
    the parenthesis outward, are consecutive words of the portion. Three words prove it;
    a complete two-word quotation ("שנאמר (עקב) ובו תדבק:", "כתיב עתה ידעתי (וירא)")
    does too, and so does a longer one with one word changed.
    """
    if not portion.strip():
        return False
    tail = content[end:]
    close = re.match(rf"(?:\s|{_QUOTE_HTML_TAG})*[)\]]", tail)
    if close is None:
        # "(תרומה. "אבני שהם" [כ"ה, ז'])": the verse quoted in the same parenthesis.
        inner = re.match(r'\s*[.,:]\s*["\u05f4\u201c\u201d]([^"\u05f4\u201c\u201d()]{3,80})["\u05f4\u201c\u201d]',
                         _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", tail[:200])))
        if inner is None:
            return False
        quoted = _bp_quote_words(inner[1])
        return (len(quoted) >= 2 and _bp_run_found(quoted, portion, from_end=False) == len(quoted)
                and _bp_proves(quoted))
    after_text = tail[close.end():close.end() + 300]
    if re.match(rf"(?:\s|{_QUOTE_HTML_TAG})*[\[(]", after_text):
        return False  # "(לך) [לי]": an emendation or a second parenthesis, not a quotation
    if word and re.search(r"\[\s*" + re.escape(word) + r"\s*\]", _fp_plain(after_text[:60])):
        return False  # "נתתי (לך) ממנה [לך] בן": the editor moved a word of the quotation
    stop = _BP_SENTENCE_STOP_RE.search(_QUOTE_HTML_TAG_RE.sub(" ", after_text))
    clause = _QUOTE_HTML_TAG_RE.sub(" ", after_text)[:stop.start() if stop else None]
    after = _bp_quote_words(clause)[:12]
    while after and after[-1] in _BP_QUOTE_TAIL:
        after.pop()
    prefix = _QUOTE_HTML_TAG_RE.sub(" ", content[:start]).rstrip()
    prefix = re.sub(r"[(\[]\s*$", "", prefix)
    cut = max(prefix.rfind(mark) for mark in "()[]")
    before = _bp_quote_words(prefix[cut + 1:])[-12:]
    if word and before and after and _bp_run_found(
            [before[-1], *hebrew_quote_words(word), after[0]], portion, from_end=False) >= 3:
        return False  # "וגם נתתי (לך) ממנה": a word of the quotation itself, set off by the editor
    while before and before[-1] in _BP_QUOTE_TAIL:
        before.pop()
    # "שנאמר (משפטים) והפדה:", "(קדושים) בפסוק קדושים תהיו": the quotation is announced.
    announced = bool(before) and before[-1] in _BP_QUOTE_INTRO
    if after and after[0] in _BP_QUOTE_INTRO | {"פסוק", "עהפ", "עפ"}:
        after, announced = after[1:], True
    found = _bp_run_found(after, portion, from_end=False)
    if found >= 3 and _bp_proves(after[:found]):
        return True
    if announced and (found >= 2 and _bp_proves(after[:2]) or found == len(after) == 1 and stop is not None
                      and len(after[0]) >= 4 and _bp_content(after[0])):
        return True
    # A complete two-word quotation: the clause ends, or "וגו'" / "שם בארנו" goes on.
    if found == 2 and _bp_proves(after[:2]) and (
            len(after) == 2 and stop is not None or len(after) > 2 and after[2] in _BP_QUOTE_TAIL | {"שם"}):
        return True
    found = _bp_run_found(before, portion, from_end=True)
    if found >= 3 and _bp_proves(before[-found:]):
        return True
    if found == 2 and _bp_proves(before[-2:]) and (
            len(before) >= 3 and before[-3] in _BP_QUOTE_INTRO
            or all(len(w) >= 4 and _bp_content(w) for w in before[-2:])):
        return True  # "כתיב עתה ידעתי (וירא)", "וחיית ורבית (נצבים)"
    return _bp_near_run(after, portion, from_end=False) or _bp_near_run(before, portion, from_end=True)


def bare_portion_name_misread(ref, content: str, start: int, end: int, portion_text=None,
                              under_heading: bool = False) -> bool:
    """"וַיָּשׇׁב", "(נח)", "צו)", "(לך) [לי]": a single word, not a weekly portion.

    The resolver reads any word spelling a portion's name ("and he sat", "rest",
    "command", "to you", "came", "and he saw", "58", "96") as the whole portion. With no
    portion marker the word is a citation only when the text proves it:
    - a marker word right before it ("בפרשה וירא", "סדר תרומה", "בפרשת היום (נח)"),
      or a place in it inside the same parenthesis ("(סוף יתרו)", "(ר"פ בהר)");
    - a whole line that is the name alone, a section heading ("<b>ויקהל</b>"), or the
      name and its special Shabbat, new month or year ("משפטים ופ' שקלים"); a
      numeral-valued name (נח, צו) alone only in bold, since numbered paragraphs look
      the same, and never a vocalized word, which is Scripture's own text;
    - a name alone in parentheses beside a quotation of a verse of that portion
      ("שנאמר (בהר) ובשנה השביעית שבת שבתון", "ויפץ ה' אותם (נח)").
    Never when the parenthesis is another work's place: right after its name
    ("בתו"כ (בחוקותי)", "התו"כ פר' (בהר)"), or closing an excerpt under a recurring
    heading (``under_heading``: Aspaklaria's "...(בשלח)" under "<h4>ילקוט ראובני</h4>").
    Anything else (Scripture's own words, a lemma, prose, a numbered paragraph, a
    location label of another work, an emendation) loses the link.
    """
    index = getattr(ref, "index", None)
    if getattr(index, "title", None) not in _TORAH_TITLES:
        return False
    sections, to_sections = getattr(ref, "sections", None), getattr(ref, "toSections", None)
    if not sections or not to_sections or sections[0] == to_sections[0]:
        return False  # a verse, a chapter or the whole book keeps its own rules
    raw_anchor = content[start:end]
    words = _fp_plain(raw_anchor).strip(" ,.:;").split()
    if len(words) != 1:
        return False
    word = words[0]
    if _PARASHA_ANCHOR_RE.match(word):
        return False  # "בפרשת־נח": the marker is printed inside the anchor
    before = _fp_plain(content[:start])
    def owned(words_before, span=1):
        """"בתו"כ", "ובמכילתא", "מהר"ם אלשיך", "בליקוטי תורה": a work arranged by the portions.

        A portion marker may follow a two-word title ("מהר"ם אלשיך פרשת"); a bare
        parenthesis only its owner's last word ("רש"י שנאמר (X)" is Scripture).
        """
        return any(form in _BP_WORK_OWNERS or form in ("ליקוטי", "לקוטי")
                   for word_before in words_before[-span:] for form in _fp_prefixless(word_before))

    corrected = re.search(r"\([^()\[\]]{1,40}\)\s*\[\s*$", before)
    if corrected is not None:
        # "פרשת (לך לך) [וירא]": the editor's corrected portion after its marker.
        marked = before[:corrected.start()].split()
        return not (marked and _PORTION_MARKER_RE.fullmatch(marked[-1])) or owned(marked[:-1], 2)
    parenthesized = re.search(r"\(\s*$", before) is not None
    previous = [w.lstrip("([") for w in before.rstrip(" ([").split()]
    after_line = _fp_plain(content[end:]).strip(" .:,;\u00a0")
    vocalized = bool(_NIQQUD_RE.search(raw_anchor))

    if previous and (_PORTION_MARKER_RE.fullmatch(previous[-1]) or len(previous) > 1 and (
            previous[-1] in _BP_THIS_WEEK and _PORTION_MARKER_RE.fullmatch(previous[-2]))):
        # "התו"כ פר' (בהר)": the portion of another work.
        marker_at = -1 if _PORTION_MARKER_RE.fullmatch(previous[-1]) else -2
        return parenthesized and owned(previous[:marker_at], 2)
    position = re.search(r"\((?:\s*(?P<see>\S+)\s+)?\s*(?P<at>\S+)\s*$", before)
    if (position is not None and position["at"] in _BP_POSITION_WORDS
            and (position["see"] is None or position["see"] in _BP_SEE_WORDS)):
        opened = before[:position.start()].split()
        return owned(opened) or under_heading and not _fp_plain(content[end:]).strip(" )].:,;\u00a0")
    if not vocalized and not before.strip():
        if not after_line:
            if not (re.fullmatch(r"[א-ת]+", word) and _is_canonical_numeral(word)):
                return False  # the section heading names its portion
            # "נח" / "צו" alone may number a paragraph; only a bold heading with nothing
            # but the name is the portion ("<b>צו</b>" in Divrei Yehonatan, Koren's siddur).
            if re.fullmatch(r"\s*<(?P<tag>b|strong)>\s*" + re.escape(raw_anchor) + r"\s*</(?P=tag)>\s*",
                            content):
                return False
        elif _BP_HEADING_ADDITION_RE.fullmatch(after_line):
            return False  # "משפטים ופ' שקלים", "תרומה ור"ח אדר שנת תרע"ג."
    if not parenthesized:
        return True  # "[קדושים] תהיו": a bracket is the editor's word, not a citation
    if owned(previous):
        return True  # "בתו"כ (בחוקותי)": the portion of another work
    if under_heading and not _fp_plain(content[end:]).strip(" )].:,;\u00a0"):
        return True  # the excerpt's closing label names the heading work's section
    portion = (portion_text(ref) if portion_text is not None
               else _bp_portion_text(ref.normal()))
    return not _bp_quoted_verse(content, start, end, portion, word)


_BP_HEADING_LINE_RE = re.compile(r"\s*<h[1-6][\s>]", re.I)


# A bare daf address in parentheses: "(ק"ד ע"ב)", "התם (קט"ו:)", "(דף י ע"א)".
_BP_UNPLACED_DAF_RE = re.compile(
    r"\(\s*(?:דף\s+|ד'\s+)?[א-ת]{1,3}[\"']?[א-ת]?\s*(?:ע\"[אב]|ע'\s*[אב]|עמוד\s+[אב]|[.:])\s*\)")


def bare_lemma_words(content: str, end: int) -> tuple:
    """The words after a line-opening lemma word, up to its dash or punctuation ("וירא ה' כי שנואה לאה -")."""
    tail = _fp_plain(content[end:end + 120])
    lemma = re.split(r"\s[-–—]|[-–—]\s|[:.,;()\[\]]", tail, maxsplit=1)[0]
    return tuple(_bp_quote_words(lemma)[:4])


def lemma_ibid_agrees(rr, ref, word, lemma_words) -> bool:
    """Whether a "(שם שם ה)" after a dropped lemma of several words lands on that lemma's verse.

    An ibid that prints its chapter stands on its own; one that inherits the chapter
    ("שם שם", a bare "שם") must reach the verse the lemma quotes: "וירא ה' כי שנואה
    לאה - ... (שם שם לא)" is Genesis 29:31, the history's chapter.
    """
    parts = _fp_parts(rr)
    if sum(kind == "IBID" for kind, _ in parts) == 1 and sum(kind == "NUMBERED" for kind, _ in parts) >= 2:
        return True
    verse = list(getattr(ref, "sections", ()) or ())
    if len(verse) != 2 or list(getattr(ref, "toSections", ()) or ()) != verse:
        return False
    return _bp_run_found([word, *lemma_words], _bp_portion_text(ref.normal()), from_end=False) == 1 + len(lemma_words)


def portion_ibid_ref(rr, portion, word, lemma_words):
    """The verse a "(שם ...)" continues from a dropped bare portion word, or None.

    "בהעלותך - ... (שם ח ב)", "ויגש - ... (שם שם יח)": the word was no citation, yet the
    writer's "שם" continues the book of the portion it names. Sefaria's own reading is
    kept only when it is one verse inside that portion, and either the address prints
    its chapter ("(שם ח ב)") or the verse itself holds the lemma ("ויגש" in Genesis
    44:18, not "וירא ה' כי שנואה לאה" in Genesis 18:31). A lemma of several words
    must be in the verse even then: "וירא בלק - ... (שם כב ב)" is Numbers 22:2, not
    Genesis 22:2 in Vayera.
    """
    parts = _fp_parts(rr)
    if not parts or any(kind == "NAMED" for kind, _ in parts) or not any(kind == "IBID" for kind, _ in parts):
        return None
    sections, to_sections = list(getattr(portion, "sections", ()) or ()), list(getattr(portion, "toSections", ()) or ())
    candidates = [rr.ref] if getattr(rr, "ref", None) is not None else [
        r.ref for r in getattr(rr, "resolved_raw_refs", ()) or () if getattr(r, "ref", None) is not None]
    explicit = sum(kind == "IBID" for kind, _ in parts) == 1 and sum(kind == "NUMBERED" for kind, _ in parts) >= 2
    found = []
    for ref in candidates:
        verse = list(getattr(ref, "sections", ()) or ())
        if (getattr(getattr(ref, "index", None), "title", None) != getattr(portion.index, "title", None)
                or len(verse) != 2 or list(getattr(ref, "toSections", ()) or ()) != verse
                or not sections or not sections <= verse <= to_sections):
            continue
        if (not explicit or lemma_words) and _bp_run_found(
                [word, *lemma_words], _bp_portion_text(ref.normal()), from_end=False) < 1 + len(lemma_words):
            continue
        found.append(ref)
    return found[0] if len(found) == 1 else None


def parenthesized_emendation(content: str, start: int, end: int) -> bool:
    """"ואי (לך) [לא] מתיא", "כדאיתא (בפ"א) [בפ"ח]": the deleted reading of an emendation.

    Printed editions mark a correction as "(old) [new]": one word alone in
    parentheses, followed at once by a bracketed replacement. The parenthesized
    word is a reading the editor rejects, never a citation of its own.
    """
    words = _fp_plain(content[start:end]).strip(" ,.:;").split()
    # "וּכְתִיב: (שם) ["וַיִּשְׁלַח..." (Ein Yaakov): an ibid whose verse the editor supplies.
    if len(words) != 1 or words[0] in _IBID_WORDS:
        return False
    if not re.search(r"\(\s*$", _fp_plain(content[:start])):
        return False
    # A digit in brackets is a footnote mark, not a replacement reading.
    return re.match(rf"(?:\s|{_QUOTE_HTML_TAG})*\)(?:\s|{_QUOTE_HTML_TAG})*\[(?!\s*\d+\s*\])\s*[^\s\]]",
                    content[end:]) is not None


# A code section or a volume ("חלק א") read as the title of the whole citation.
_PART_DESIGNATOR_RE = re.compile(
    r'(?:או"ח|א"ח|אה"ע|אבה"ע|אהע"ז|יו"ד|חו"מ|ח"מ|אורח\s+חיים|אבן\s+העזר|יורה\s+דעה|חושן\s+משפט'
    r'|(?P<volume>ח"[א-ט]))$')
# The subject of "X (address) כתב": the address locates X's words.
_OWNER_PREDICATE_RE = re.compile(
    r'(?:ו?(?:ד|ש|וש)?(?:כ\'|כת\'|כתב|כתבו|כותב|הק\'|הקשה|הקשו|מקשה|תי\'|תירץ|תירצו|מתרץ|ביאר|ביארו|מבאר'
    r'|הביא|הביאו|מביא|הסתפק|מסתפק|דן|דנו|נקט|נקטו|האריך|מחדש|חידש|פסק|פסקו|השיג|העיר|הוכיח|העלה'
    r'|צידד|החמיר|הקיל|התיר|אסר|הכריע|דחה|תמה|השיב|ס"ל|כ"כ|חילק|מבואר|הו"ד))$')
# The code itself, its glosses and the generic "the decisors": the address is theirs.
_CODE_OWNERS = frozenset({'מחבר', 'שו"ע', 'ש"ע', 'שלחן', 'שולחן', 'רמ"א', 'מרן', 'הגה', 'הגהה', 'הגהות',
                          'פוסקים', 'אחרונים', 'פוסק', 'קיי"ל', 'קי"ל', 'פסקינן'})
_VOLUME_OWNERS = frozenset({'חיי'})
# Prose words that introduce a topic rather than name a work.
_OWNER_TOPIC_WORDS = frozenset({'גבי', 'לגבי', 'בענין', 'לענין', 'בדין', 'לדין', 'ואילו', 'כגון'})
_SA_PART_TITLES = ("Orach Chayim", "Even HaEzer", "Yoreh De'ah", "Choshen Mishpat")


def _paren_owner_words(content: str, start: int):
    """(prefix before "(", bold owner words or None) for an entity opening a parenthesis."""
    before = content[:start]
    stripped = re.sub(r"(?:\s|<(?:small|span|i|font)(?:\s[^>]*)?>)+$", "", before, flags=re.I)
    if not stripped.endswith("("):
        return None, None
    before = stripped[:-1]
    stripped = re.sub(r"(?:\s|<(?:small|span|i|font)(?:\s[^>]*)?>)+$", "", before, flags=re.I)
    bold = None
    closing = re.search(r"</(?:b|strong)\s*>$", stripped, re.I)
    if closing is not None:
        opened = max(stripped.rfind("<b>"), stripped.rfind("<b "), stripped.rfind("<strong"))
        if opened >= 0:
            # Prefix letters printed before the bold name belong to it ("וה<b>חזו"א</b>").
            lead = re.search(r"[א-ת]{0,3}$", _QUOTE_HTML_TAG_RE.sub(" ", stripped[:opened]))
            bold = _fp_plain((lead.group(0) if lead else "") + stripped[opened:]).split()
    return before, bold


# A list item's bold heading: "2. <b>הרואה קשת</b> (או"ח רכט) – <u>ערוך</u> ..." (Dor HaMelaktim;
# the linker's input line starts at the bold words, the printed number is not part of it).
_LIST_MARKER_RE = re.compile(r"^\s*(?:<[^>]+>\s*)*(?:(?:\d{1,3}|[א-ת]{1,2})\s*[.)]\s*(?:<[^>]+>\s*)*)?$")


def _bold_list_topic(content: str, start: int, end: int) -> bool:
    """A bold list heading, its code location, then a dash and the sources.

    In a numbered source list ("N. <b>topic</b> (location) – source") the bold
    words are the topic located in the code; the works quoted for it come only
    after the dash. Nothing but an optional list marker may open the line before the bold heading,
    with no prefix letter attached to it ("וה<b>X</b>" is a subject in prose).
    """
    before = content[:start]
    opened = max(before.rfind("<b>"), before.rfind("<b "), before.rfind("<strong"))
    if opened < 0 or not _LIST_MARKER_RE.match(before[:opened]):
        return False
    close = re.match(r"[^()]{0,60}?\)(?:\s|<[^>]+>)*[–—-]", content[end:end + 120])
    return close is not None


def _paren_predicate(content: str, end: int) -> bool:
    tail = _fp_plain(content[end:end + 120])
    close = re.match(r"[^()]{0,60}?\)\s*(?P<word>\S+)", tail)
    if close is None:
        return False
    return bool(_OWNER_PREDICATE_RE.fullmatch(close["word"].strip(",.:;")))


def _named_owner_ref(words, ref, ref_factory):
    """The named work's own siman, when the owner is a code work in the catalog."""
    if ref_factory is None or not getattr(ref, "sections", None):
        return None
    title = ref.index.title
    part = title.split(", ", 1)[1] if title.startswith("Shulchan Arukh, ") else None
    names = []
    for at in range(len(words)):
        phrase = words[at:]
        if len(phrase) > 3:
            continue
        for first in _fp_prefixless(phrase[0]):
            names.append(" ".join([first, *phrase[1:]]))
    for name in names:
        try:
            index = ref_factory(name).index
        except Exception as error:
            if isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError)) or _is_catalog_miss(error):
                continue
            raise
        if index.title == title:
            return ref  # the parenthesis is the named code's own address
        if _top_category(index) != "Halakhah":
            continue
        for address in ([f"{index.title}, {part} {ref.sections[0]}"] if part else []) + [
                f"{index.title} {ref.sections[0]}"]:
            try:
                candidate = ref_factory(address)
            except Exception as error:
                if isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError)) or _is_catalog_miss(error):
                    continue
                raise
            if (candidate.index.title == index.title and list(candidate.sections) == [ref.sections[0]]
                    and target_has_text(candidate)):
                return candidate
        return False
    return False


def parenthesis_owner_ref(rr, ref, content: str, start: int, end: int, ref_factory):
    """Whose address is "<b>בגשר החיים</b> (ח"א כט, ה)" / "וה<b>חזו"א</b> (אה"ע עג)"?

    A parenthesis holding only a code section or a volume number ("או"ח רמב",
    "ח"א כט") resolves to the Shulchan Arukh or Chayei Adam by that designator
    alone. When it directly follows a named work or authority, it is that work's
    address. The owner is proven only by its printed shape: a bold name right
    before the parenthesis, or a writing predicate right after it ("X (...) כתב"),
    and for a volume ("ח"א") also any word it is attached to. The code and its
    glosses (המחבר, השו"ע, הרמ"א) and "the decisors" keep the code's link. Another
    code work in the catalog gets its own siman (הטור → Tur); an unknown work
    loses the link (False). None leaves the citation untouched.
    """
    title = getattr(getattr(ref, "index", None), "title", "")
    if not (title.startswith("Shulchan Arukh, ") or title == "Chayyei Adam"):
        return None
    parts = _fp_parts(rr)
    # The resolver may type the designator itself as NAMED ("או"ח"); any other
    # name in the entity is the resolver's own reading of the owner.
    if not parts or any(kind == "NAMED" for kind, _ in parts[1:]):
        return None
    designator = _PART_DESIGNATOR_RE.match(_fp_plain(parts[0][1]).strip())
    if designator is None or (title == "Chayyei Adam") != bool(designator["volume"]):
        return None
    before, bold = _paren_owner_words(content, start)
    if before is None:
        return None
    if bold:
        if _bold_list_topic(content, start, end):
            return None
        words = bold
    else:
        clause = re.split(r"[.:;()\[\],–—\-]", _fp_plain(before))[-1].split()
        words = clause[-3:]
        if not words or not re.search(r"[א-ת]", words[-1]):
            return None
        if not _paren_predicate(content, end) and not (designator["volume"] and not re.fullmatch(
                r"ו?(?:עיין|עי'|ע'|ועי'|וע'|ראה|וראה|עיי\"ש|ע\"ש|ז\"ל|שם|ושם|כמבואר|כדאיתא|בו|בה|בהם|בהן|זה|כו'|וכו'|וגו'|וכדומה)", words[-1])
                and not _OWNER_PREDICATE_RE.fullmatch(words[-1])):
            return None
        if any(w in _OWNER_TOPIC_WORDS for w in words):
            return None
    owners = _CODE_OWNERS if not designator["volume"] else _VOLUME_OWNERS
    if any(form in owners for word in words for form in _fp_prefixless(word)):
        return None
    if " ".join(words).endswith("שלחן ערוך") or " ".join(words).endswith("שולחן ערוך"):
        return None
    owned = _named_owner_ref(words, ref, ref_factory)
    return None if owned is ref else owned


_GENERIC_GEMARA_WORDS = frozenset({
    "גמ'", "בגמ'", "ובגמ'", "הגמ'", "והגמ'", "דבגמ'", "גמרא", "בגמרא", "ובגמרא", "הגמרא", "והגמרא",
    'ש"ס', 'בש"ס', 'ובש"ס', 'הש"ס', 'והש"ס', 'מש"ס', 'ומש"ס', 'דהש"ס'})
_IBID_WORDS = frozenset({"שם", "ושם", "התם", "והתם"})
# Talmudic discourse abbreviations that also spell a daf: סלקא דעתך, מאי טעמא,
# מאן דאמר, קל וחומר.
_DISCOURSE_DAF_ABBREVIATIONS = frozenset({'ס"ד', 'מ"ט', 'מ"ד', 'ק"ו'})


def is_discourse_abbreviation_daf(ref, content: str, start: int, end: int) -> bool:
    """"ובגמרא מ"ט אמר קרא", "ובש"ס שם ס"ד דרב קטינא ס"ל": not a daf.

    The citation names no tractate, only "the Gemara" (and perhaps "שם"), and
    its whole address is a bare discourse abbreviation with no daf or amud mark,
    continued by more words of the same sentence. Such a "daf" is the Gemara's
    own question or assumption.
    """
    if not _bavli_tractate_itself(getattr(ref, "index", None)):
        return False
    words = _fp_plain(content[start:end]).strip(" ([").split()
    if len(words) < 2 or words[-1] not in _DISCOURSE_DAF_ABBREVIATIONS:
        return False
    lead = words[:-1]
    if not any(w in _GENERIC_GEMARA_WORDS for w in lead) or not all(
            w in _GENERIC_GEMARA_WORDS or w in _IBID_WORDS for w in lead):
        return False
    following = _QUOTE_HTML_TAG_RE.sub(" ", content[end:end + 40])
    following = _plain_quotes(following) if following.strip() else ""
    next_word = re.match(r"\s*([א-ת][^\s]*)", following)
    if next_word is None or not re.match(r"\s", content[end:end + 1] or "x"):
        return False
    return not re.match(r"(?:ע\"[אב]|עמוד|ע'|דף|ד'|סע\"[אב]|רע\"[אב])", next_word.group(1))


# "ס'" alone is also the letter samekh; only "בס'" is "in the book".
_WORK_LEAD_RE = re.compile(r"ו?(?:ב|שב|וב|מ|דב)?(?:חבור|חיבור|ספר|חבורי|חיבורי|חבורנו|חיבורנו|ספרנו)|ו?(?:ב|שב|מ)ס'")
_WORK_FILLERS = frozenset({"באריכות", "בארוכה", 'ז"ל', 'הנ"ל', "הנזכר", "הקדוש", "על", "התורה"})
# Words that show "ספר" is Scripture, a count or a scroll ("מספר של מעלה", "בספר א' כתיבת יד",
# "ספר הברית" read in Mishpatim), or that the title boundary was not found ("ועיין", "שהוא").
_NOT_A_WORK = frozenset({"התורה", "תורה", "החומש", "חומש", "האחד", "השני", "הראשון", "השלישי", "זה", "הזה",
                         "ההוא", "שבידו", "קצתם", "ריש", "סוף", "בני", "מספר", "כדאיתא", "כו'", "וכו'", "היינו",
                         'מ"ש', "שם", "ושם", "של", "את", "שהוא", "שהיא", "הוא", "היא", "אשר", "א'", "אחד", "אחר",
                         "גדול", "מיוחד", "הברית", "עיין", "ועיין", "ע'", "עי'", "וע'", "ועי'", 'ע"ל', 'וע"ל',
                         "לעיל", "לקמן", "להלן"})
_PARASHA_ANCHOR_RE = re.compile(r"^[ובלמכשד]{0,3}(?:פרשת|פר'|פ')\s*[א-ת]")


def work_governed_parasha_ref(rr, ref, content: str, start: int, end: int, ref_factory):
    """"בחבור גור אריה באריכות בפרשת שמות" cites Gur Aryeh, not Exodus.

    A Torah portion named right after "בחבור/בספר <Title>" (only fillers such as
    "באריכות" between) is that work's place. Its commentary on the book, when
    the catalog has one, gets the same portion range; otherwise the portion's
    link is dropped (False). Titles of Scripture itself (התורה, החומש, a book of
    Tanakh, "the second scroll") are not other works. None keeps the link.
    """
    parts = _fp_parts(rr)
    if not parts or any(kind != "NAMED" for kind, _ in parts) or ref_factory is None:
        return None
    if getattr(getattr(ref, "index", None), "title", None) not in _TORAH_TITLES:
        return None
    # Only a portion's range has a scope to transfer; a whole book (no sections)
    # keeps the resolver's link.
    sections, to_sections = getattr(ref, "sections", None), getattr(ref, "toSections", None)
    if not sections or not to_sections:
        return None
    anchor = _fp_plain(content[start:end]).strip()
    if not _PARASHA_ANCHOR_RE.match(anchor) or "(" in anchor:
        return None
    clause = re.split(r"[.:;()\[\],]", _fp_plain(content[:start]))[-1].split()
    at = len(clause) - 1
    while at >= 0 and clause[at] in _WORK_FILLERS:
        at -= 1
    title = []
    while at >= 0 and not _WORK_LEAD_RE.fullmatch(clause[at]) and len(title) < 4:
        title.insert(0, clause[at])
        at -= 1
    if at < 0 or not _WORK_LEAD_RE.fullmatch(clause[at]) or not 0 < len(title) <= 3:
        return None
    if any(word in _NOT_A_WORK for word in title):
        return None
    title = [word.strip('"') for word in title]
    try:
        book = ref.index.get_title("he")
    except Exception:
        return None
    names = [" ".join(title)]
    if title[0].startswith("ה") and len(title[0]) > 2:
        names.append(" ".join([title[0][1:], *title[1:]]))
    for name in names:
        try:
            named = ref_factory(name).index
        except Exception as error:
            if not (isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError))
                    or _is_catalog_miss(error)):
                raise
            named = None
        if named is not None and _top_category(named) == "Tanakh":
            return None  # "בספר שמות בפרשת בא" is Scripture itself
    for name in names:
        try:
            index = ref_factory(f"{name} על {book}").index
        except Exception as error:
            if isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError)) or _is_catalog_miss(error):
                continue
            raise
        if index.title == ref.index.title or ref.index.title not in (getattr(index, "base_text_titles", None) or ()):
            continue
        # The portion's verses, else its chapters: a commentary may skip the last verses.
        first, last = sections[0], to_sections[0]
        for address in (ref.normal().replace(ref.index.title, index.title, 1),
                        f"{index.title} {first}" + (f"-{last}" if last != first else "")):
            try:
                candidate = ref_factory(address)
            except Exception as error:
                if (isinstance(error, (ValueError, IndexError, KeyError, AttributeError, TypeError))
                        or _is_catalog_miss(error)):
                    continue
                raise
            if candidate.index.title == index.title and target_has_text(candidate):
                return candidate
    return False


def is_implausible_citation_target(target_ref: str, anchor_text: str) -> bool:
    return (
        is_abbreviation_misread(target_ref, anchor_text)
        or is_mishnah_chapter_misread(target_ref, anchor_text)
    )


# ---------------------------------------------------------------------------
# Quotation evidence: the words a writer quotes beside a citation.
#
# "ברמב"ם פ"ו שם ה"ו ז"ל כל ימי האשה מיום שיקבע לה וסת ..." quotes Issurei Biah
# 6:6, whatever Sefaria's "שם" history says; "בדף י"ד ע"ב איתמר הפכן על צידיהן"
# quotes Sukkah, not the Eruvin of the previous line. The component below only
# MEASURES how strongly such words occur, as one tight run, in a candidate's text;
# the rules that use it (quote_evidence_*) decide only between concrete
# candidates the citation's own address permits, or narrow a whole daf/amud to
# the one segment that holds the quotation. Weak evidence never changes a target.
# ---------------------------------------------------------------------------
_QE_FINALS = str.maketrans("ךםןףץ", "כמנפצ")
_QE_PREFIXES = frozenset("ודהבלשכמ")
# Words that join a citation to the quoted words, or stand for omitted words.
_QE_CONNECTORS = frozenset("""
    גבי דאמר דאמרינן אמרינן דאמרו דתנן תנן דתניא דתנא איתא דאיתא דקאמר דקתני קתני דגרסינן גרסינן
    וזה וזהו לשונו ושם שם עיין ועיין עי ועי דכתב שכתב וכתב כתב וכתבו שכתבו דכתבו
    וכו כו וגו וגומר וגומר עכל
    שנאמר ונאמר נאמר שנא דכתיב וכתיב כתיב כדכתיב שכתוב וכתוב כמו שנאמר תלמוד לומר תל""".split())
# Function words: they may continue a run, but they are never evidence by themselves.
_QE_FUNCTION = frozenset("""
    את על של אל מן עם כי אם לא לו לה לי לך בו בה בי הוא היא הם הן זה זו זאת אין יש כל או גם אף
    כך כן אבל אלא אי הא האי ההוא ההיא ליה להו לן ביה בהו מיניה מינה נמי מאי היכי דמי הכי התם הכא
    אמר אמרי אמרו קאמר רב רבי רבא רבה תנא תני איתמר אתמר מתני גמ דף עמוד משום מפני אפילו אפי
    היה היו הזה הזאת אותו אותה אשר כאשר כמו וכן לכן ולא שלא דלא אינו אינה אינם עד אחר לפני בין
    ומה מה למה אלו אלה הני הנך דהא והא כדי אמאי ואי דאי אלמא שמע מינה תא שמע תיקו ליכא איכא
    אתה אני אנו אנחנו אתם אתן אותי אותך אותנו אותם להם לנו ישראל אדם דבר""".split())
_QE_AFTER_WORDS = 24      # words read after a citation, up to its sentence's end
_QE_LEMMA_WORDS = 12      # words of an opening bold heading read as the lemma
_QE_SOURCE_GAP = 6        # the writer's own words inserted inside a quotation
_QE_TARGET_GAP = 2        # words of the target he leaves out
_QE_START_WITHIN = 4      # a quotation begins within the first words after the address
_QE_LEMMA_START_WITHIN = 2  # ... a commentator's lemma (anchored="lemma") within the first two
_QE_PROOF = 3             # content words in the run that prove a target
_QE_PROOF_LONG = 1        # of them, words of four consonants in every reading (_qe_long)
_QE_SEGMENT_LIMIT = 4000  # no evidence is read from a larger target


def _qe_key(word):
    """A word's comparison key: final letters as medial, inner ו/י dropped ("איתמר" is "אתמר").

    A skeleton of fewer than four letters is too ambiguous ("שונא" and "שנא", "לומר"
    and "למר"): such a word is compared as spelled.
    """
    word = word.translate(_QE_FINALS)
    skeleton = word[:1] + re.sub("[וי]", "", word[1:])
    return skeleton if len(skeleton) >= 4 else word


@functools.lru_cache(maxsize=65_536)
def _qe_forms(word):
    """The keys a word may stand for: itself, or without one or two attached prefix letters."""
    if word.startswith("#"):
        return frozenset({word})
    forms = {_qe_key(word)}
    for cut in (1, 2):
        if len(word) - cut >= 3 and all(letter in _QE_PREFIXES for letter in word[:cut]):
            if cut == 2 and word[0] not in "וד":
                continue
            key = _qe_key(word[cut:])
            if len(key) >= 3:
                forms.add(key)
    return frozenset(forms)


@functools.lru_cache(maxsize=65_536)
def _qe_target_forms(word):
    """A target word's keys: its _qe_forms and, for a long word, its stem without a plural ending
    ("משתבחין" also stands for the lemma's "משתבח")."""
    forms = _qe_forms(word)
    # Aramaic's future first person plural takes נ or ל ("ניחוש" and "ליחוש", "נימא" and
    # "לימא"): printings and writers differ.
    if word.startswith("נ") and len(word) >= 4:
        forms = forms | _qe_forms("ל" + word[1:])
    key = _qe_key(word)
    if len(key) >= 6 and key[-1] in "נמ" and len(key) < len(word):
        forms = forms | {key[:-1]}
    # A spelled-out number in the target also stands for a quotation's letter numeral
    # ("ארבעה" for "ד'"); the quotation's own spelled words keep their spelling.
    number = _qe_single_number(word)
    if number is not None:
        forms = forms | {f"#{number}"}
    return forms


def _qe_long(forms) -> bool:
    """Whether every reading of a word keeps four consonants or more (a distinctive word).

    A number ("#12") is distinctive.
    """
    if all(form.startswith("#") for form in forms):
        return True
    return min(len(form[:1] + re.sub("[וי]", "", form[1:])) for form in forms) >= 4


def _qe_is_function(word):
    if word in _QE_FUNCTION:
        return True
    for cut in (1, 2):
        if len(word) > cut and all(letter in _QE_PREFIXES for letter in word[:cut]) and word[cut:] in _QE_FUNCTION:
            return True
    return len(re.sub("[וי]", "", word[1:])) < 2  # fewer than three consonants


_QE_ABBREVIATION_RE = re.compile(r"[א-ת][\"'״׳][א-ת]|^[א-ת]{1,3}['׳]$")
_QE_FOOTNOTE_RE = re.compile(
    r"<(?P<tag>i|sup|span)\b[^>]*class=[\"'][^\"']*footnote[^\"']*[\"'][^>]*>.*?</(?P=tag)>", re.S)


def quote_evidence_tokens(text):
    """The words of ``text`` for quotation evidence, in order.

    Each word is ``(forms, content)``; an abbreviation ("ז"ל", "א"ר", "כו'") or a
    connector ("גבי", "דאמר") is ``None``: it neither proves nor breaks a run.
    """
    import html

    plain = html.unescape(_QUOTE_HTML_TAG_RE.sub(" ", _QE_FOOTNOTE_RE.sub(" ", text))).replace("־", " ")
    plain = _NIQQUD_RE.sub("", plain)
    items = []  # words, or ready tokens (None / numerals)
    for raw in plain.split():
        core = raw.strip("()[]{}.,:;!?<>|-–—\"'״׳“”„")
        if not core:
            continue
        if _QE_ABBREVIATION_RE.search(core) or _QE_ABBREVIATION_RE.search(raw.strip("()[]{}.,:;!?")):
            numeral = _qe_numeral_token(raw.strip("()[]{}.,:;!?"))
            # A number is a distinctive word of the quotation ("על י"ב עמודים").
            items.append((None if numeral is None else (numeral, 2),))
            continue
        for word in re.findall(r"[א-ת]+", core):
            items.append((None,) if word in _QE_CONNECTORS else word)
    tokens = []
    for item in _qe_merge_numerals(items):
        if isinstance(item, tuple):
            tokens.append(item[0])
        elif item.startswith("#"):
            tokens.append((frozenset({item}), 2))  # a number is the most distinctive word
        else:
            tokens.append((_qe_forms(item), not _qe_is_function(item)))
    return tokens


# The quotation a citation introduces runs to its sentence's end: never past
# another parenthesized citation or into the next sentence.
_QE_SENTENCE_END_RE = re.compile(r"[.:;?!](?=\s|$|<)|[(\[]")


def quote_before_citation(content, start):
    """Tokens of the words right before a citation, back to the previous bracket (at most 30).

    Writers who cite after the words ("... תיקו (חולין ס"ז ב')") quote before it. A
    sentence that ends before the words introducing the citation ("... נשמר. ואמרו במסכת
    סוכה (") is not its quotation, nor is the line's bold heading (citation_lemma).
    """
    head = content[:start]
    if "</b>" in head:  # a bold heading is the lemma (citation_lemma), not these words
        head = head[head.rindex("</b>") + len("</b>"):]
    head = _QUOTE_HTML_TAG_RE.sub(" ", head).rstrip(" ([.:")
    cut = max(head.rfind(mark) for mark in "()[].:")
    return quote_evidence_tokens(head[cut + 1:])[-30:]


def quote_after_citation(content, end, stop=None):
    """Tokens of the words right after a citation, to its sentence's end (at most _QE_AFTER_WORDS).

    ``stop`` is where the line's next citation starts: its words are its own.
    """
    tail = content[end:stop] if stop is not None and stop > end else content[end:]
    lead = re.match(rf"(?:\s|{_QUOTE_HTML_TAG}|[)\]\.:,'\"״׳])*", tail)
    tail = tail[lead.end():] if lead else tail
    stop = _QE_SENTENCE_END_RE.search(_QUOTE_HTML_TAG_RE.sub(lambda m: " " * len(m.group()), tail))
    tokens = quote_evidence_tokens(tail[:stop.start()] if stop else tail)
    return tokens[:_QE_AFTER_WORDS]


def quote_after_closed(content, end, stop=None):
    """Whether the words after a citation run, in one sentence, into an ibid of the same work.

    Be'er Hetev cites after its words: "... שלש תבואות בשתי שנים (ערכין כ"ט ב') במשנה
    אינו גואל לא קתני ... וליכא (שם בגמ')". The words between the two citations end
    at a bracket that opens "שם": they are the ibid's. (Words that end at a citation
    of another work, as most quotations followed by "(עיין ...)" do, are not told apart.)
    """
    tail = content[end:stop] if stop is not None and stop > end else content[end:]
    lead = re.match(rf"(?:\s|{_QUOTE_HTML_TAG}|[)\]\.:,'\"״׳])*", tail)
    begin = lead.end() if lead else 0
    blank = _QUOTE_HTML_TAG_RE.sub(lambda m: " " * len(m.group()), tail)
    found = _QE_SENTENCE_END_RE.search(blank, begin)
    if found is None or found.group() not in "([":
        return False
    if not any(token is not None for token in quote_evidence_tokens(tail[begin:found.start()])):
        return False
    return re.match(r"(?:\s|<[^>]*>)*ו?שם(?![א-ת])", content[end + found.end():]) is not None


_QE_LEMMA_RE = re.compile(r"\s*(?:<[^>]+>\s*)*<b>(?P<lemma>.*?)</b>", re.S)


def _lemma_is_verse(lemma_text):
    """Whether a bold heading is a verse: "ולא תטמאו גו'", or its words a run of Tanakh."""
    plain = _NIQQUD_RE.sub("", _plain_quotes(_QUOTE_HTML_TAG_RE.sub(" ", lemma_text)))
    if re.search(r"(?<![א-ת])ו?גו(?:מר)?['׳]?(?![א-ת])", plain):
        return True
    words = [word for word in hebrew_quote_words(re.sub(r"\S*[\"'״׳]\S*", " ", plain))]
    if len(words) < 2:
        return False
    return bool(_tanakh_quote_occurrences(" " + " ".join(words) + " "))


class _VerseLemma(list):
    """A verse heading (citation_lemma): no lemma to narrow by, and the words after the
    citation are the writer's own, wherever in them the Gemara's begin."""

    __slots__ = ()


def citation_lemma(content, start):
    """Tokens of the bold heading that opens the line before a citation ("<b>גמ' משתבח ליה כו'.</b>")."""
    match = _QE_LEMMA_RE.match(content)
    if match is None or match.end() > start:
        return []
    if _lemma_is_verse(match.group("lemma")):
        return _VerseLemma()
    tokens = quote_evidence_tokens(match.group("lemma"))
    # The heading names the base text it explains ("גמ'", "מתני'", "רש"י ד"ה"): leading
    # abbreviations are its label, not the lemma.
    while tokens and tokens[0] is None:
        tokens.pop(0)
    while tokens and tokens[-1] is None:
        tokens.pop()
    return tokens[:_QE_LEMMA_WORDS]


# Spelled-out numbers in a target ("שנים עשר עמודים") and letter numerals in a
# quotation ("על י"ב עמודים") meet as one token "#12".
_QE_UNITS = {
    "אחד": 1, "אחת": 1, "שנים": 2, "שתים": 2, "שני": 2, "שתי": 2, "שלשה": 3, "שלושה": 3, "שלש": 3,
    "שלוש": 3, "שלשת": 3, "שלושת": 3, "ארבעה": 4, "ארבע": 4, "ארבעת": 4, "חמשה": 5, "חמישה": 5,
    "חמש": 5, "חמשת": 5, "חמשת": 5, "ששה": 6, "שישה": 6, "שש": 6, "ששת": 6, "שבעה": 7, "שבע": 7,
    "שבעת": 7, "שמנה": 8, "שמונה": 8, "שמנת": 8, "שמונת": 8, "תשעה": 9, "תשע": 9, "תשעת": 9,
}
_QE_TEN_WORDS = {"עשר": 10, "עשרה": 10, "עשרת": 10}
_QE_TENS = {"עשרים": 20, "שלשים": 30, "שלושים": 30, "ארבעים": 40, "חמשים": 50, "חמישים": 50,
            "ששים": 60, "שישים": 60, "שבעים": 70, "שמנים": 80, "שמונים": 80, "תשעים": 90}
_QE_NUMBER_PREFIXES = ("", "ו", "ב", "ל", "ה", "מ", "וב", "ול", "וה", "ומ", "כ", "ש", "ד")


def _qe_prefixed(table):
    """Every spelling of a table's number words with an attached prefix ("ושלשה")."""
    return {prefix + word: value for word, value in table.items() for prefix in _QE_NUMBER_PREFIXES}


_QE_UNITS_P = _qe_prefixed(_QE_UNITS)
_QE_TENS_P = _qe_prefixed(_QE_TENS)
_QE_ANY_NUMBER_P = {**_qe_prefixed(_QE_TEN_WORDS), **_QE_TENS_P, **_QE_UNITS_P}


def _qe_single_number(word):
    return _QE_ANY_NUMBER_P.get(word)


def _qe_merge_numerals(words):
    """Words with every two-word spelled number ("שנים עשר", "עשרים וארבעה") as one token "#n".

    A single number word stays a word: _qe_forms gives it the "#n" form too.
    """
    if not any(isinstance(word, str) and word in _QE_ANY_NUMBER_P for word in words):
        return words
    out, i = [], 0
    while i < len(words):
        word, nxt = words[i], words[i + 1] if i + 1 < len(words) else ""
        if not isinstance(word, str) or not isinstance(nxt, str):
            out.append(word)
            i += 1
            continue
        unit = _QE_UNITS_P.get(word)
        if unit is not None and nxt in _QE_TEN_WORDS:
            out.append(f"#{10 + unit}")
            i += 2
            continue
        tens = _QE_TENS_P.get(word)
        extra = _QE_UNITS.get(nxt[1:]) if tens is not None and nxt.startswith("ו") else None
        if extra is not None:
            out.append(f"#{tens + extra}")
            i += 2
            continue
        out.append(word)
        i += 1
    return out


# A letter numeral as printed: one letter and a geresh ("ד'"), or a tens letter, a
# gershayim and a unit ("י"ב"). Not "כו'", "גמ'", "ר"ל", "ע"א"/"ע"ב" (the amudim).
_QE_NUMERAL_RE = re.compile("^[ובלהמ]{0,2}(?:([א-טיכלמנסעפצ])['׳]|([יכלמנסעפצ]|ט(?=[\"״][וז]))[\"״]([א-ט]))$")


def _qe_numeral_token(raw):
    """The "#n" form of a letter numeral with its mark ("י"ב", "ד'", "ל'"), 1-99; "ה'" (the Name) aside."""
    match = _QE_NUMERAL_RE.match(raw)
    if match is None or raw.strip("\"״׳'").endswith(("ה", "ע\"א", "ע\"ב")) and match.group(1) == "ה":
        return None
    if match.group(2) == "ע" and match.group(3) in "אב":
        return None
    letters = match.group(1) or match.group(2) + match.group(3)
    if not _is_canonical_numeral(letters):
        return None
    return frozenset({f"#{_numeral(letters)}"})


# Negations (_qe_runs): a run that leaves one out says the opposite of the writer.
_QE_NEGATIONS = frozenset("""
    לא ולא דלא שלא לאו ולאו דלאו אין ואין דאין שאין אינו אינה אינן אינם לית""".split())
_QE_NEGATION_FORMS = frozenset({"לא", "ולא", "דלא", "שלא", "לאו", "אינ", "ואינ", "אינו", "אינה", "אינמ", "אננ",
                                "לית"})


def _qe_is_negation(token) -> bool:
    """Whether a quotation token is a negation ("לא", "שאין", "אינו")."""
    return token is not None and bool(token[0] & _QE_NEGATION_FORMS)


class _QuoteTarget:
    """One target's words, their segment, and where each comparison key occurs."""

    __slots__ = ("segments", "seg_of", "positions", "size", "negations")

    def __init__(self, segments):
        self.segments = tuple(normal for normal, _words in segments)
        self.seg_of = []
        self.positions = collections.defaultdict(list)
        negations = set()
        at = 0
        for k, (_normal, words) in enumerate(segments):
            for word in _qe_merge_numerals(words):
                for form in _qe_target_forms(word):
                    self.positions[form].append(at)
                if word in _QE_NEGATIONS:
                    negations.add(at)
                self.seg_of.append(k)
                at += 1
        self.size = at
        self.negations = frozenset(negations)


def _qe_strings(item):
    if isinstance(item, str):
        yield item
    elif isinstance(item, list):
        for inner in item:
            yield from _qe_strings(inner)


def _qe_nested(text, path):
    for index in path:
        if not isinstance(text, list) or not 0 <= index < len(text):
            return ""
        text = text[index]
    return " ".join(_qe_strings(text))


_QE_TOP_TEXT_CACHE = collections.OrderedDict()
_QE_TARGET_CACHE = collections.OrderedDict()


def _qe_top_text(top):
    key = top.normal()
    if key in _QE_TOP_TEXT_CACHE:
        _QE_TOP_TEXT_CACHE.move_to_end(key)
        return _QE_TOP_TEXT_CACHE[key]
    text = top.text("he").text
    _QE_TOP_TEXT_CACHE[key] = text
    if len(_QE_TOP_TEXT_CACHE) > 256:
        _QE_TOP_TEXT_CACHE.popitem(last=False)
    return text


@functools.lru_cache(maxsize=8192)
def _qe_segment_words(text):
    """A segment's words for quotation evidence (a segment read for several targets is read once)."""
    return hebrew_quote_words(_QE_FOOTNOTE_RE.sub(" ", text))


def quote_target_segments(ref):
    """[(segment normal, words)] of a target, read once per top section; None if unreadable or too large."""
    if not callable(getattr(ref, "all_segment_refs", None)):
        return None  # not a schema-backed Ref: nothing to read
    try:
        names = getattr(getattr(ref, "index_node", None), "sectionNames", None)
        if names and len(ref.sections) == len(names) - 1 and len(ref.toSections) == len(ref.sections):
            # Whole sections (a Bavli amud or daf, a Mishneh Torah chapter): their
            # segments are the items of their own texts, read without building a Ref
            # for each segment.
            sections = ref.split_spanning_ref() if ref.is_range() else [ref]
            out = []
            for section in sections if len(sections) <= 2 else ():
                if section.is_range():
                    break
                text = _qe_top_text(section)
                if not isinstance(text, list) or not all(isinstance(item, str) for item in text):
                    break
                base = section.normal()
                out.extend((f"{base}:{k}", _qe_segment_words(item)) for k, item in enumerate(text, 1)
                           if item.strip())
            else:
                if out and len(out) <= _QE_SEGMENT_LIMIT:
                    return out
        segments = ref.all_segment_refs()
        if not segments or len(segments) > _QE_SEGMENT_LIMIT:
            return None
        out = []
        for segment in segments:
            top = segment.top_section_ref()
            text = _qe_top_text(top)
            path = [n - 1 for n in segment.sections[len(top.sections):]]
            out.append((segment.normal(), _qe_segment_words(_qe_nested(text, path))))
        return out
    except Exception as error:
        if not (_is_catalog_miss(error) or any(
                cls.__name__ == "InputError" for cls in type(error).__mro__)):
            raise
        return None


_QE_TARGET_WORDS_BUDGET = 400_000  # words held by all cached targets (a Bavli amud is ~500)
_QE_TARGET_CACHE_WORDS = 0


def _qe_target(ref):
    """A target's _QuoteTarget, cached by total size: a Bavli chapter holds ~15,000 words."""
    global _QE_TARGET_CACHE_WORDS
    key = ref.normal()
    if key in _QE_TARGET_CACHE:
        _QE_TARGET_CACHE.move_to_end(key)
        return _QE_TARGET_CACHE[key]
    segments = quote_target_segments(ref)
    target = None if segments is None else _QuoteTarget(segments)
    size = 1 if target is None else max(1, target.size)
    if size > _QE_TARGET_WORDS_BUDGET // 8:
        return target  # too large to keep: used once (a chapter range), then dropped
    _QE_TARGET_CACHE[key] = target
    _QE_TARGET_CACHE_WORDS += size
    while _QE_TARGET_CACHE_WORDS > _QE_TARGET_WORDS_BUDGET and _QE_TARGET_CACHE:
        _old_key, old = _QE_TARGET_CACHE.popitem(last=False)
        _QE_TARGET_CACHE_WORDS -= 1 if old is None else max(1, old.size)
    return target


class QuoteMatch(tuple):
    """(score, tight, first segment, last segment, rival): the best run of a quotation in a target.

    ``score`` counts its content words, ``tight`` its word pairs adjacent on both
    sides; ``rival`` is the best score of a run that starts in another segment.
    """
    __slots__ = ()
    score = property(lambda self: self[0])
    tight = property(lambda self: self[1])
    first = property(lambda self: self[2])
    last = property(lambda self: self[3])
    rival = property(lambda self: self[4])

    long = property(lambda self: self[5] if len(self) > 5 else 0)
    # The best run left a negation out on either side, or has one on one side only.
    flipped = property(lambda self: bool(self[6]) if len(self) > 6 else False)

    @property
    def proves(self):
        # Three content words, one of them of four consonants or more (a skeleton
        # of three letters is common to many words), and one adjacent pair.
        return self.score >= _QE_PROOF and self.tight >= 1 and self.long >= _QE_PROOF_LONG


_QE_NO_MATCH = QuoteMatch((0, 0, None, None, 0, 0))


def _qe_runs(tokens, target, anchored):
    """[(run, last target position, last quotation index)] of every tight run.

    run = (score, tight, first quotation index, first target position, words, long words,
    negation left out): the last says a negation lies in one of the run's gaps, in the
    quotation or in the target (it is not part of the score or of the run's choice).
    """
    best = {}
    runs = []
    words = [i for i, token in enumerate(tokens) if token is not None]
    # "lemma": a comment's lemma opens with the first words after its address.
    opening = set(words[:_QE_LEMMA_START_WITHIN if anchored == "lemma" else _QE_START_WITHIN])
    for i in words:
        forms, content = tokens[i][:2]
        long = bool(content) and _qe_long(forms)
        content = int(content)  # a number weighs two (quote_evidence_tokens)
        positions = sorted({j for form in forms for j in target.positions.get(form, ())})
        for j in positions:
            run = None
            for di in range(1, _QE_SOURCE_GAP + 2):
                if i - di < 0:
                    break
                for dj in range(1, _QE_TARGET_GAP + 2):
                    prev = best.get((i - di, j - dj))
                    if prev is None:
                        continue
                    skipped = prev[6] or (
                        di > 1 and any(_qe_is_negation(tokens[k]) for k in range(i - di + 1, i))
                        or dj > 1 and any(k in target.negations for k in range(j - dj + 1, j)))
                    candidate = (prev[0] + content, prev[1] + (di == 1 and dj == 1), prev[2], prev[3],
                                 prev[4] + 1, prev[5] + long, skipped)
                    if run is None or candidate[:2] > run[:2]:
                        run = candidate
            if run is None:
                if anchored in ("start", "lemma") and i not in opening:
                    continue
                run = (int(content), 0, i, j, 1, int(long), False)
            best[(i, j)] = run
            runs.append((run, j, i))
    return runs


def quote_match(tokens, target, *, anchored="start"):
    """The best tight run of ``tokens`` in ``target`` (a _QuoteTarget).

    A run follows the quotation's order; between consecutive matched words it may
    skip at most _QE_SOURCE_GAP of the writer's words and _QE_TARGET_GAP of the
    target's. ``anchored="start"`` requires it to begin within the first
    _QE_START_WITHIN words (the quotation adjoins the citation); ``"all"`` requires
    every content word of a lemma to be matched.

    ``rival`` is the best run that starts in another segment, wherever in the
    quotation it starts ("על י"ב עמודים" later in the writer's sentence is the next
    segment's "על שנים עשר עמודים"). Words quoted after the best run's own that are
    found in the next segment continue the quotation there: the result is both.
    """
    if target is None or not tokens:
        return _QE_NO_MATCH
    runs = _qe_runs(tokens, target, anchored)
    if not runs:
        return _QE_NO_MATCH
    words = [i for i, token in enumerate(tokens) if token is not None]
    if anchored == "all":
        needed = sum(1 for token in tokens if token is not None and token[1])
        matched = [(run, j, i) for run, j, i in runs if run[0] == needed and run[4] == len(words)]
        if not needed or not matched:
            return _QE_NO_MATCH
        runs = matched
    (score, tight, _i0, j0, _n, long_words, skipped), j_end, i_end = max(runs, key=lambda item: item[0][:2])
    first, last = target.seg_of[j0], target.seg_of[j_end]
    # The run left a negation out, or only one side of it says "לא"/"אין": the segment
    # may say the opposite of the writer ("דבר מבואה אבר מבואה דנפשיה מצי מעכב" against
    # 21b:10's "... לא מצי מעכב").
    flipped = skipped or (any(_qe_is_negation(tokens[k]) for k in range(_i0, i_end + 1))
                          != any(k in target.negations for k in range(j0, j_end + 1)))
    if anchored == "all":
        rival = max((run[0] for run, _j, _i in runs if target.seg_of[run[3]] != first), default=0)
        return QuoteMatch((score, tight, target.segments[first], target.segments[last], rival, long_words,
                           flipped))
    others = runs if anchored == "free" else _qe_runs(tokens, target, "free")
    anchored_starts = ({(run[2], run[3]) for run, _j, _i in runs} if anchored in ("start", "lemma")
                       else None)
    by_segment = {}
    continued = {}
    for run, _j, _i in others:
        segment = target.seg_of[run[3]]
        if first <= segment <= last:
            continue
        if segment == last + 1 and run[2] > i_end:
            # Words quoted after the best run's own, found in the next segment: the
            # quotation goes on there ("... פסולה, נעשו כשפודין של מתכת").
            continued[segment] = max(continued.get(segment, 0), run[0])
        else:
            # A run that starts inside the quotation, not at its opening words, must
            # match the best run's score to compete: two words in common anywhere in
            # an amud are common; the best run's own strength is not.
            free = anchored_starts is not None and (run[2], run[3]) not in anchored_starts
            value = run[0] if not free or run[0] >= score else min(run[0], score - 2)
            by_segment[segment] = max(by_segment.get(segment, 0), value)
    rival = max(by_segment.values(), default=0)
    goes_on = max(continued.values(), default=0) if last == first and rival < score - 1 else 0
    if anchored in ("start", "lemma") and rival < score - 1:
        # The quotation's opening words are the previous segment's ("ל"ש אלא שנטמא הסכין
        # בטמא מת כו'" from 79a:15 before "דמעיקרא ..." in 79a:16): the quotation starts
        # there, unless the chosen segment holds those words as well ("מיין ושכר יזיר"
        # closes 3b:11 and is repeated in 3b:12), or its words quoted further on are more.
        own = {}
        for run, _j, _i in runs:
            if target.seg_of[run[3]] == first:
                own[run[2]] = max(own.get(run[2], 0), run[0])
        opening = max((run[0] for run, j, i in runs
                       if target.seg_of[run[3]] == first - 1 and target.seg_of[j] == first - 1 and i < _i0
                       and run[0] >= 2 and run[1] >= 1 and run[5] >= 1 and own.get(run[2], 0) < run[0]),
                      default=0)
        if opening and opening > goes_on:
            return QuoteMatch((score, tight, target.segments[first - 1], target.segments[first], rival,
                               long_words, flipped))
    if goes_on >= 2:
        last = first + 1
    return QuoteMatch((score, tight, target.segments[first], target.segments[last], rival, long_words, flipped))


def _qe_holds_run(tokens, ref) -> bool:
    """Whether ``ref`` holds more than one content word of the quotation in a run: not contradicted.

    A lone number ("ד'" against an "ארבעה" somewhere in the page) is one word, though
    it weighs two when it is part of a run.
    """
    plain = [None if token is None else (token[0], bool(token[1])) for token in tokens]
    return quote_evidence(plain, ref).score > 1


def quote_evidence(tokens, ref, *, anchored="start"):
    """quote_match of ``tokens`` in ``ref``'s text (read and cached once per target)."""
    if not tokens or ref is None:
        return _QE_NO_MATCH
    return quote_match(tokens, _qe_target(ref), anchored=anchored)


_QE_FLIP_SCORE = 5  # a run this weak that may say the opposite (QuoteMatch.flipped) narrows nothing
_QE_FLIP_LEAD = 3   # ... and a stronger one must lead every other segment by this much


def quote_narrowed_ref(match, ref, ref_factory, *, polarity=True):
    """The segment (or two adjoining segments) of a whole daf/amud/chapter that alone holds the quotation.

    A weak run that left a negation out (QuoteMatch.flipped) narrows nothing; with
    ``polarity=False`` the caller decides that itself (quote_narrowed_target).
    """
    if ref_factory is None or not match.proves or match.rival >= match.score - 1:
        return None
    if polarity and _qe_flipped(match):
        return None
    normal = match.first if match.first == match.last else f"{match.first}-{match.last.rsplit(' ', 1)[-1]}"
    try:
        narrowed = ref_factory(normal)
    except Exception:
        return None
    if not ref.contains(narrowed) or len(narrowed.all_segment_refs()) > 2:
        return None
    return narrowed


def _qe_flipped(match) -> bool:
    """A run that may say the opposite of the writer (QuoteMatch.flipped) proves no segment
    when it is weak, or when another segment holds nearly as much of the quotation: "מעשר
    שני שיש לי בביתי יהא מחולל על סלע שתעלה בידי מן הכיס דא"ר יוסי לא חילל" runs 8 words
    into Eruvin 37b:6 ("... על סלע חדשה ... — שחילל") across the writer's "לא", while 37b:4
    holds 6 of them and 37b:5 says "רבי יוסי אומר: לא חילל"."""
    return match.flipped and (match.score <= _QE_FLIP_SCORE or match.rival > match.score - _QE_FLIP_LEAD)


def quote_chooses(tokens, original, alternatives):
    """The one alternative the quotation proves while the original holds no run of it, or None.

    The original must be clearly contradicted (at most one content word of a run),
    exactly one alternative must prove it (_QE_PROOF content words in a tight run),
    and every other must stay at most one content word.
    """
    if not tokens or original is None or not alternatives:
        return None
    if sum(1 for token in tokens if token is not None and token[1]) < _QE_PROOF:
        return None
    if _qe_holds_run(tokens, original):
        return None
    scored = [(quote_evidence(tokens, ref), ref) for ref in alternatives]
    proven = [(match, ref) for match, ref in scored if match.proves]
    if len(proven) != 1 or any(_qe_holds_run(tokens, ref) for match, ref in scored if ref is not proven[0][1]):
        return None
    return proven[0]



def _is_input_error(error) -> bool:
    return any(cls.__name__ in ("InputError", "PartialRefInputError") for cls in type(error).__mro__)


@functools.lru_cache(maxsize=256)
def _quote_sibling_titles(title: str) -> tuple:
    """The works one address can belong to when its work came from "שם" history alone.

    A Bavli tractate's daf and a Mishneh Torah's chapter:halakhah are printed the
    same in every tractate/halakhot, so a quotation decides between them.
    """
    from sefaria.model import library

    try:
        index = library.get_index(title)
    except Exception as error:
        if not _is_catalog_miss(error):
            raise
        return ()
    if _bavli_tractate_itself(index):
        return tuple(other for other, _aliases, _chapters in _bavli_chapter_books() if other != title)
    if (title.startswith("Mishneh Torah, ")
            and list(getattr(index, "categories", None) or ())[:2] == ["Halakhah", "Mishneh Torah"]):
        return tuple(sorted(
            other.title for other in library.get_indexes_in_category(
                "Mishneh Torah", include_dependant=False, full_records=True)
            if other.title.startswith("Mishneh Torah, ") and other.title != title
            and getattr(other, "dependence", None) is None))
    return ()


_QE_SAME_ADDRESS_MISSES = collections.OrderedDict()


def quote_same_address(ref, title, ref_factory):
    """``ref``'s printed address in the work ``title``, if that work has text there.

    Addresses that a work lacks (most halakhot have no "6:6") are remembered, so a
    sibling search does not raise and catch the same parse error again.
    """
    own = ref.index.title
    normal = ref.normal()
    if not normal.startswith(own + " "):
        return None
    wanted = title + normal[len(own):]
    if wanted in _QE_SAME_ADDRESS_MISSES:
        return None
    try:
        other = ref_factory(wanted)
    except Exception as error:
        if not _is_input_error(error):
            raise
        _QE_SAME_ADDRESS_MISSES[wanted] = True
        if len(_QE_SAME_ADDRESS_MISSES) > 65_536:
            _QE_SAME_ADDRESS_MISSES.popitem(last=False)
        return None
    if (getattr(getattr(other, "index", None), "title", None) != title
            or list(other.sections) != list(ref.sections)
            or list(other.toSections) != list(ref.toSections) or not target_has_text(other)):
        return None
    return other


def quote_untitled_address(rr) -> bool:
    """Whether a citation prints no title of its own: "שם", or numbers only (by part types)."""
    types = [getattr(getattr(part, "type", None), "name", None)
             for part in getattr(rr.raw_entity, "raw_ref_parts", ())]
    if "IBID" not in types and "NAMED" in types:
        return False
    return set(types) <= {"IBID", "NAMED", "NUMBERED"} and "NUMBERED" in types


def _quote_family(index) -> bool:
    """Bavli tractates and Mishneh Torah halakhot: works whose addresses look alike (_quote_sibling_titles)."""
    return bool(_bavli_tractate_itself(index)) or (
        getattr(index, "title", "").startswith("Mishneh Torah, ")
        and list(getattr(index, "categories", None) or ())[:2] == ["Halakhah", "Mishneh Torah"])


def quote_inherits_work(rr, ref) -> bool:
    """Whether a citation's work came only from history: "שם", or an address with no title.

    A NAMED part that spells the work itself ("בעירובין שם", "בהלכות שגגות") or a
    chapter of it fixes the work; an author's name ("ברמב"ם") does not.
    """
    if not quote_untitled_address(rr) or not _quote_family(ref.index):
        return False
    parts = list(getattr(rr.raw_entity, "raw_ref_parts", ()))
    types = [getattr(getattr(part, "type", None), "name", None) for part in parts]
    aliases = _index_he_aliases(ref.index.title)
    for part, kind in zip(parts, types):
        if kind != "NAMED":
            continue
        name = _alias_text(getattr(part, "text", ""))
        if name in aliases or any(n in aliases for n in _prefix_stripped_names(name)):
            return False
        if _bavli_tractate_itself(ref.index) and named_chapters(name, ref):
            return False
    return True


def quote_sibling_ref(tokens, rr, ref, ref_factory):
    """The sibling work (same address) that the adjoining quotation proves, the original contradicted.

    Only for a citation whose work came from history (quote_inherits_work).
    """
    if ref_factory is None or ref.is_range() and not _bavli_tractate_itself(ref.index):
        return None
    if not _qe_may_prove(tokens):
        return None
    if _qe_target(ref) is None or _qe_holds_run(tokens, ref):
        return None  # unread, or not contradicted: before any sibling is read
    if not quote_inherits_work(rr, ref):
        return None
    titles = _quote_sibling_titles(ref.index.title)
    siblings = [other for other in (quote_same_address(ref, title, ref_factory) for title in titles)
                if other is not None]
    chosen = quote_chooses(tokens, ref, siblings)
    return None if chosen is None else chosen[1]


def quote_rebased_ref(ref, rebase, ref_factory):
    """A later citation in the same line that inherits the work a quotation already corrected."""
    wrong, right = rebase
    if ref.index.title != wrong:
        return None
    return quote_same_address(ref, right, ref_factory)


def _quote_narrowable(ref) -> bool:
    """A whole daf or amud of a Bavli tractate (not a segment, not several dapim)."""
    if not _bavli_tractate_itself(getattr(ref, "index", None)) or len(ref.sections) != 1:
        return False
    if not ref.is_range():
        return True
    return bool(_WHOLE_DAF_RE.match(ref.normal())) or (
        ref.sections and ref.toSections and ref.sections[0] + 1 == ref.toSections[0]
        and ref.sections[0] % 2 == 1)


def quote_lemma_narrowed_ref(lemma, ref, ref_factory):
    """The one segment of a whole daf/amud holding every word of the line's bold lemma, in order.

    Gilyon HaShas's "<b>גמ' משתבח ליה כו'.</b> כעין זה ברכות לח ע"א": all its words
    (two or more, one a content word of four letters), matched without any word
    between them, and nowhere else in the daf. A lemma that is a verse (see
    citation_lemma) is not narrowed by: the Gemara quotes the verse in one segment
    and the writer's point is in another ("אשה כי תזריע גו' אפילו שפחה").
    """
    words = [token for token in lemma if token is not None]
    if (ref_factory is None or len(words) < 2 or len(words) != len(lemma)
            or not any(content and _qe_long(forms) for forms, content in words)):
        return None
    match = quote_evidence(lemma, ref, anchored="all")
    if match.score < 1 or match.tight != len(words) - 1 or match.rival or match.first != match.last:
        return None
    try:
        narrowed = ref_factory(match.first)
    except Exception as error:
        if not _is_input_error(error):
            raise
        return None
    return narrowed if ref.contains(narrowed) else None


def _qe_may_prove(tokens) -> bool:
    """Whether tokens could prove anything at all, before any text is read."""
    return (sum(1 for token in tokens if token is not None and token[1]) >= _QE_PROOF
            and any(token is not None and token[1] and _qe_long(token[0]) for token in tokens))


def quote_narrowed_target(tokens, lemma, ref, ref_factory, before=(), closed=False):
    """A whole daf/amud narrowed to the segment its adjoining quotation (or lemma) proves, else None.

    ``before`` are the words just before the citation: when they prove another
    segment, the writer quoted there and cited after it, and nothing is narrowed.
    ``closed`` says the words after the citation run into an ibid ("... וליכא (שם
    בגמ')", quote_after_closed): when words before the citation are a quotation of the
    page too, the writer cites after his words, and those after it are the ibid's; they narrow
    nothing unless the words before agree, and those proving the neighbouring segment
    prove another one.
    """
    if ref_factory is None or not _quote_narrowable(ref):
        return None
    narrowed = None
    if _qe_may_prove(tokens):
        match = quote_evidence(tokens, ref)
        narrowed = quote_narrowed_ref(match, ref, ref_factory, polarity=False)
        if narrowed is not None and _qe_neighbours_compete(tokens, match, ref):
            narrowed = None
        if narrowed is not None and _qe_flipped(match):
            return None  # the page, not the lemma's segment instead
    by_lemma = False
    if narrowed is None and lemma:
        narrowed = quote_lemma_narrowed_ref(lemma, ref, ref_factory)
        by_lemma = narrowed is not None
    if narrowed is None and isinstance(lemma, _VerseLemma) and _qe_may_prove(tokens):
        # "<b>הוי משכימי בבקר שכר ירדפו וגו'</b> בשבת קיט: דרשו מהאי קרא דלא חרבה ירושלים
        # אלא בשביל שבטלו ק"ש": the verse proves nothing (the Gemara quotes it, the point
        # may be elsewhere); the words after the citation prove 119b:7 from their middle.
        match = quote_evidence(tokens, ref, anchored="free")
        narrowed = quote_narrowed_ref(match, ref, ref_factory)
        if narrowed is not None and _qe_neighbours_compete(tokens, match, ref):
            narrowed = None
    if narrowed is None:
        return None
    # The words after the citation are an ibid's, and those before it a quotation of
    # this page: the writer cites after his words.
    cites_after = not by_lemma and closed and _qe_before_quotes(before, ref)
    if _qe_before_elsewhere(before, narrowed, ref, neighbours=not cites_after):
        return None
    if cites_after and not _qe_before_agrees(before, narrowed, ref):
        return None
    return narrowed


_QE_BEFORE_TIGHT = 5   # adjacent word pairs of a run before the citation that prove another segment
_QE_BEFORE_REACH = 6   # such a run ends within this many words of the citation


def _qe_chosen_segments(narrowed, target):
    """The indices in ``target`` of a narrowed segment or two-segment range."""
    normal = narrowed.normal()
    first_normal = normal.split("-")[0]
    last_normal = first_normal if "-" not in normal else (
        first_normal.rsplit(" ", 1)[0] + " " + normal.split("-")[1])
    chosen = [k for k, segment in enumerate(target.segments) if segment in (first_normal, last_normal)]
    return set(range(min(chosen), max(chosen) + 1)) if chosen else set()


def _qe_before_elsewhere(before, narrowed, ref, neighbours=True):
    """Whether the words before a citation prove a segment other than ``narrowed``.

    Writers quote first and cite after: "... (חולין ס"ז ב')". A tight run of those words
    ending at the citation that lies elsewhere on the daf, stronger than any run they
    have in the chosen segment or its ``neighbours`` (a formula repeated across
    segments such as "פתח לה פיתחא להאי פרשתא מהכא"), leaves the page whole. Most
    writers tell the passage before the one they cite (its neighbour); when the words
    after the citation are an ibid's (quote_after_closed), the neighbour is elsewhere
    too: Be'er Hetev's "... שלש תבואות בשתי שנים (ערכין כ"ט ב')" quotes the Mishnah in
    29b:2, and the Gemara after it (29b:3) is "(שם בגמ')"'s.
    """
    if not before or not _qe_may_prove(before):
        return False
    target = _qe_target(ref)
    if target is None:
        return False
    chosen = _qe_chosen_segments(narrowed, target)
    if not chosen:
        return False
    if neighbours:
        chosen = chosen | {min(chosen) - 1, max(chosen) + 1}
    words = [i for i, token in enumerate(before) if token is not None]
    reach = set(words[-_QE_BEFORE_REACH:])
    elsewhere = held = 0
    for run, j, i in _qe_runs(before, target, "free"):
        if target.seg_of[run[3]] in chosen or target.seg_of[j] in chosen:
            held = max(held, run[0])
        elif run[0] >= _QE_PROOF and run[1] >= _QE_BEFORE_TIGHT and run[5] >= 1 and i in reach:
            elsewhere = max(elsewhere, run[0])
    return elsewhere > held


def _qe_before_quotes(before, ref):
    """Whether the words before a citation prove a run anywhere in ``ref``'s text."""
    if not before or not _qe_may_prove(before):
        return False
    target = _qe_target(ref)
    return target is not None and any(
        run[0] >= _QE_PROOF and run[1] >= 2 and run[5] >= 1 for run, _j, _i in _qe_runs(before, target, "free"))


def _qe_before_agrees(before, narrowed, ref):
    """Whether the words before a citation hold two content words of a tight run in ``narrowed``."""
    target = _qe_target(ref)
    if target is None:
        return False
    chosen = _qe_chosen_segments(narrowed, target)
    return any(run[0] >= 2 and run[1] >= 1 and (target.seg_of[run[3]] in chosen or target.seg_of[j] in chosen)
               for run, j, _i in _qe_runs(before, target, "free"))


_QE_EDGE_SEGMENTS = 2


def _qe_neighbours_compete(tokens, match, ref):
    """Whether the amudim around a narrowed daf/amud hold the quotation as well.

    Writers cite the daf where a passage starts or ends: "(דף כ"ו)" for words on 27a.
    The last two segments of the previous amud and the first two of the next are read
    with the cited text; a run there as strong as the best run (the same words
    repeated across the boundary), or the best run starting there, leaves the whole
    daf/amud as it was. A quotation that starts on the cited amud and goes on into
    the next is the cited amud's.
    """
    if not callable(getattr(ref, "prev_section_ref", None)):
        return False  # not a schema-backed Ref
    try:
        first = ref.starting_ref() if ref.is_range() else ref
        last = ref.ending_ref() if ref.is_range() else ref
        before, after = first.prev_section_ref(), last.next_section_ref()
    except Exception as error:
        if not (_is_catalog_miss(error) or _is_input_error(error)):
            raise
        return False
    own = _qe_target(ref)
    if own is None:
        return False
    edges_before = (quote_target_segments(before) or [])[-_QE_EDGE_SEGMENTS:] if before is not None else []
    edges_after = (quote_target_segments(after) or [])[:_QE_EDGE_SEGMENTS] if after is not None else []
    if not edges_before and not edges_after:
        return False
    own_segments = quote_target_segments(ref) or []
    joint = _QuoteTarget(edges_before + own_segments + edges_after)
    outer = {normal for normal, _words in edges_before + edges_after}
    best = quote_match(tokens, joint)
    if best.first in outer:
        return True  # the quotation starts before (or after) the cited amud
    runs = _qe_runs(tokens, joint, "free")
    return any(run[0] >= match.score and joint.segments[joint.seg_of[run[3]]] in outer
               for run, _j, _i in runs)



# "בפ"ק דפסחים", "פרק שני דגיטין": a chapter, then its tractate with the
# attached ד. In this Talmudic idiom the chapter is the Bavli's (#1348); the
# Bavli chapter holds that chapter's mishnayot as well.
_CHAPTER_OF_TRACTATE_RE = re.compile(
    r'^[\[(]?(?P<lead>(?:[ובמ]?ד?)?(?:[רס]?פ"\S+|פרק\s+\S+|(?:ריש|סוף|שי?להי)\s+(?:פ"\S+|פרק\s+\S+)))'
    r'\s+ד(?:מסכת\s+)?(?P<tractate>[^\s\])]+(?:\s[^\s\])]+)?)[\])]?$')
# A mishnah number or the word משנה/מתניתין right after the address says the Mishnah is meant.
_MISHNAH_MARK_AFTER_RE = re.compile(
    r'^(?:\s|<[^>]*>|[\])])*[\[(]?\s*(?:מ["״\'׳][א-ת]|משנה|מתני|במתני|ובמתני|מתניתין|דמתני)')


_PAREN_CHAPTER_INTRO_RE = re.compile(
    r'ו?(?:כ?ד?תנן|תנינן|דתנינן|אמרינן|ד?אמרינן|כדאמרינן|איתא|ד?איתא|כדאיתא|בגמ\'|בגמרא|הגמ\'|הגמרא|'
    r'בש"ס|הש"ס|עי\'|עיין|ועי\'|וכו\'|כו\'|שם|התם)')


_MISHNAH_WORD_RE = re.compile(
    r'ו?[בלמ]?ה?(?:משנה|משנתנו|משניות|מתני|מתניתין|מתנית|פיה"מ|פיהמ"ש|פהמ"ש)(?:\'|׳)?')
_MISHNAH_BOOK_LEADS = frozenset({"כסף", "מגיד", "לחם", "המגיד", "הכסף", "הלחם", "בכסף", "במגיד", "בלחם",
                                 "וכסף", "ומגיד", "ולחם", "מרכבת", "תוספות", "מלאכת", "חזון"})
_GEMARA_WORD_RE = re.compile(r'ו?[בלמ]?ה?(?:גמרא|גמ|ש"ס|תלמוד|סוגיא|סוגיין)(?:\'|׳)?')
# The verbs that cite a mishnah: "בהדיא תנן בפ"ג דברכות", "כמו ששנינו".
_MISHNAH_TEACH_RE = re.compile(r'[ומ]{0,2}(?:כ?ד?תנן|ד?תנינן|כדתנינן|ש?שנינו)')
# A named writer or the writer himself owns the chapter: "בפ"ה דשבועות כתב הרמב"ם",
# "כמו שכתבנו פ"ק דקדושין": the Rambam's commentary on the Mishnah, or his own words.
_CHAPTER_QUOTE_INTRO_RE = re.compile(r'ו?(?:ה?כי|כד|ד)?(?:איתא|אמרינן|גרסינן|איתמר|תניא|מסקינן|קאמר)')
_CHAPTER_OWNER_RE = re.compile(
    r'[ובלדהשכמ]{0,3}(?:רמב"ם|רבינו|רבנו|הרע"ב|ברטנורא|כתבנו|כתבתי|ביארנו|בארנו|ביארתי|'
    r'פירשנו|פירשתי|שכתבנו|שכתבתי|כמשכתבנו)(?:\s*ז"ל)?')


def _chapter_owned(content, start, end):
    """Whether the Rambam (or "רבינו") or the writer himself owns the address, in its clause."""
    clause = _QUOTE_HTML_TAG_RE.sub(" ", content[:start]).rstrip(" ([")  # "דתנן [ספ"ב דכתובות]"
    cut = max(clause.rfind(mark) for mark in ".:;()[]")
    before = _NIQQUD_RE.sub("", _plain_quotes(clause[cut + 1:])).split()[-4:]
    tail = _QUOTE_HTML_TAG_RE.sub(" ", content[end:end + 120])
    stop = min([at for at in (tail.find(mark) for mark in ".:;()[]") if at >= 0], default=len(tail))
    after = _NIQQUD_RE.sub("", _plain_quotes(tail[:stop])).split()[:3]
    for word in reversed(before):  # nearest first: "כמ"ש רבינו פ"ב והכי איתא פ"ה דמעילה"
        if _CHAPTER_QUOTE_INTRO_RE.fullmatch(word.strip(",")):
            break  # the address is the Talmud's that the writer goes on to cite
        if _CHAPTER_OWNER_RE.fullmatch(word.strip(",")):
            return True
    return any(_CHAPTER_OWNER_RE.fullmatch(word.strip(",")) for word in after)


_GEMARA_AFTER_RE = re.compile(
    r'(?:ו?[בלמ]?ה?(?:גמרא|גמ\'?|ש"ס|תלמודא)|ו?(?:ד|כד)?(?:אמרינן|קאמרינן|פריך|מקשה|משני|מסיק|מסקינן))')


def _gemara_follows(content, end):
    """Whether the Gemara is named right after the address: "בפ"ק דגיטין משני הש"ס"."""
    tail = _QUOTE_HTML_TAG_RE.sub(" ", content[end:end + 80]).lstrip(" )]")
    stop = min([at for at in (tail.find(mark) for mark in ".:;([") if at >= 0], default=len(tail))
    words = _NIQQUD_RE.sub("", _plain_quotes(tail[:stop])).split()[:3]
    return any(_GEMARA_AFTER_RE.fullmatch(word.strip(",")) for word in words)


def _mishnah_governs_before(content, start):
    """Whether a Mishnah word, or a verb citing a mishnah, governs the address from just before it.

    "בפי' המשנה בפ"ה דבכורות", "במשניות פ"ב דשבת", "בהדיא תנן בפ"ג דברכות", "משנה
    שלימה שנינו בפ"ק": the Mishnah (or the Rambam's commentary on it) is meant. A
    Gemara word nearer the address ("תנן במשנה ... ובגמרא בפ"ק דכתובות") gives the
    address back to the Bavli.
    """
    clause = _QUOTE_HTML_TAG_RE.sub(" ", content[:start]).rstrip(" ([")  # "דתנן [ספ"ב דכתובות]"
    cut = max(clause.rfind(mark) for mark in ".:;()[]")
    words = [word.strip(",") for word in _NIQQUD_RE.sub("", _plain_quotes(clause[cut + 1:])).split()]
    for k in range(len(words) - 1, max(-1, len(words) - 5), -1):
        word = words[k]
        if _GEMARA_WORD_RE.fullmatch(word):
            return False
        # "כסף משנה", "מגיד משנה", "לחם משנה", "משנה למלך" are books, not the Mishnah.
        if _MISHNAH_TEACH_RE.fullmatch(word):
            return True
        if (_MISHNAH_WORD_RE.fullmatch(word) and not (k and words[k - 1] in _MISHNAH_BOOK_LEADS)
                and not (k + 1 < len(words) and words[k + 1] == "למלך")):
            return True
    return False


def _is_mishnah_source(source_ref, book_title) -> bool:
    """A commentary on the Mishnah or the Yerushalmi: its "פ"ב דב"ב" is not the Bavli's chapter."""
    index = getattr(source_ref, "index", None)
    if index is not None:
        categories = list(getattr(index, "categories", None) or ())
        bases = [str(base) for base in getattr(index, "base_text_titles", None) or ()]
        if ("Mishnah" in categories or "Yerushalmi" in categories
                or any(base.startswith(("Mishnah ", "Jerusalem Talmud ")) for base in bases)):
            return True
    title = book_title or ""
    for book in _MISHNAH_NAMED_BOOKS:
        title = title.replace(book, " ")
    return bool(re.search(r"(?<![א-ת])[הלבו]?(?:משנה|משניות|מתני|ירושלמי)", title))


# Books whose names hold "משנה" but that are not on the Mishnah.
_MISHNAH_NAMED_BOOKS = ("מרכבת המשנה", "כסף משנה", "לחם משנה", "מגיד משנה", "משנה למלך", "משנה ברורה",
                        "בכסף משנה", "המגיד משנה")


_YERUSHALMI_CLAUSE_RE = re.compile(r"(?<![א-ת])[ובד]{0,2}(?:ירושלמי|ירוש['׳])")


def _yerushalmi_governs_before(content, start) -> bool:
    """Whether "בירושלמי" leads the clause of a chapter address ("בירושלמי פ"ב דפיאה ופ"א דחגיגה")."""
    clause = _QUOTE_HTML_TAG_RE.sub(" ", content[:start])
    clause = re.split(r"[.:;?!]\s", clause)[-1]
    words = clause.split()[-12:]
    return any(_YERUSHALMI_CLAUSE_RE.match(_plain_quotes(word)) for word in words)


def mishnah_chapter_as_bavli(ref, content, start, end, source_ref, book_title, ref_factory, tokens=(),
                             after_yerushalmi=False):
    """The Bavli chapter a "בפ"ק דפסחים" citation names, for Sefaria's Mishnah chapter reading.

    Writers outside the Mishnah's commentaries use "פרק X ד<מסכת>" for the Bavli
    chapter (a sample of the published Mishnah links: 42 of 45 were Gemara
    discussions). The chapter is found by the printed designation in the Bavli's
    own chapter names, never by the Mishnah's number: the orders differ (Megillah's
    "פ"ג" is the Bavli's "הקורא עומד", the Mishnah's fourth chapter; "פרק חלק" is
    the Bavli's eleventh, the Mishnah's tenth). Only a whole Mishnah chapter of a
    tractate with that Bavli chapter is shown so; a mishnah number or
    "משנה"/"מתני'" in or right after the address, or a Mishnah/Yerushalmi
    commentary as source, keeps the Mishnah. So does "בירושלמי" in the address's
    clause, or a Jerusalem Talmud citation the address continues (``after_yerushalmi``:
    "בירושלמי (פ"ק דפאה ופ"ק דחגיגה)"). Display only (see process_batch).
    """
    if after_yerushalmi or _yerushalmi_governs_before(content, start):
        return None
    index = getattr(ref, "index", None)
    title = getattr(index, "title", "")
    if (ref_factory is None or not title.startswith("Mishnah ")
            or list(getattr(index, "categories", None) or ())[:1] != ["Mishnah"]
            or len(ref.sections) != 1 or ref.toSections[0] != ref.sections[0]):
        return None
    anchor = _NIQQUD_RE.sub("", _plain_quotes(content[start:end])).strip()
    match = _CHAPTER_OF_TRACTATE_RE.match(anchor)
    if match is None or "משנה" in anchor or "מתני" in anchor:
        return None
    if (_MISHNAH_MARK_AFTER_RE.match(content[end:]) or _is_mishnah_source(source_ref, book_title)
            or _chapter_owned(content, start, end)):
        return None
    # "בהדיא תנן בפ"ג דברכות", "בפי' המשנה בפ"ה דבכורות": the Mishnah, unless the
    # quoted words prove one segment of the Bavli chapter.
    needs_proof = _mishnah_governs_before(content, start) and not _gemara_follows(content, end)
    # "השיירי קרבן (פ"ג דסוטה)", "ומראה הפנים (פ"ב דסוטה)": a parenthesized chapter
    # locates the work named before it (here a Yerushalmi commentary), unless that
    # is a plain quotation introduction ("כדתנן (פ"ק דכתובות)").
    before = _QUOTE_HTML_TAG_RE.sub(" ", content[:start]).rstrip()
    if anchor.startswith("(") or before.endswith("("):
        lead = before.rstrip("( ").split()
        if not lead or not _PAREN_CHAPTER_INTRO_RE.fullmatch(_plain_quotes(lead[-1])):
            return None
    bavli_title = title[len("Mishnah "):]
    books = {other: aliases for other, aliases, _chapters in _bavli_chapter_books()}
    if bavli_title not in books:
        return None
    names = {_plain_quotes(alias) for alias in books[bavli_title]}
    tractate = _plain_quotes(match["tractate"]).rstrip(",.;:")
    # The printed name must spell this tractate ("דב"ב", "דע"ז", "דקדושין"), or
    # shorten one of its names with a geresh ("דברכו'").
    if tractate not in names and not (
            tractate.endswith("'") and len(tractate) >= 4
            and any(name.startswith(tractate[:-1]) for name in names)):
        return None
    printed = chapter_lead_names(match["lead"])
    named = [whole for whole, spelled in _book_chapters(bavli_title) if printed & spelled]
    if len(named) != 1:
        return None  # the printed designation must name exactly one Bavli chapter
    whole = named[0]
    try:
        chapter = ref_factory(whole.normal())
    except Exception as error:
        if not _is_input_error(error):
            raise
        return None
    if not target_has_text(chapter):
        return None
    narrowed = (quote_narrowed_ref(quote_evidence(tokens, chapter), chapter, ref_factory)
                if _qe_may_prove(tokens) else None)
    if narrowed is None and needs_proof:
        return None
    return narrowed or chapter



# "הש"ך רס"י שע"א", "הט"ז סי' קכ"ג ס"ק ה": a Shulchan Arukh commentator and a
# siman without its section (יו"ד / חו"מ ...). The section is not printed; only the
# quoted words can say which one is meant.
_UNSECTIONED_CODE_NOTE_RE = re.compile(
    r'(?<![א-ת])[ובדכלמה]{0,3}(?P<author>ש"ך|ט"ז)(?:\s+ז"ל)?\s+'
    r'(?:ר"ס|רס"י|רסי\'|ריש\s+(?:סי\'|סימן)|ס"ס|סס"י|סוף\s+(?:סי\'|סימן)|סי\'|סימן)\s*'
    r'(?P<siman>[א-ת]{1,3}(?:"[א-ת]|\')?)(?![א-ת"\'])'
    r'(?:\s+(?:ס"ק|סק"|סעיף\s+קטן)\s*(?P<note>[א-ת]{1,2}(?:"[א-ת]|\')?)(?![א-ת"\']))?')
_CODE_NOTE_SECTIONS = {
    "ש\"ך": ("Siftei Kohen", ("Yoreh De'ah", "Choshen Mishpat")),
    "ט\"ז": ("Turei Zahav", ("Orach Chayim", "Yoreh De'ah", "Even HaEzer", "Choshen Mishpat")),
}


def quote_code_commentary_ref(content, start, ref_factory, starts=()):
    """(Ref, end) of "הש"ך רס"י שע"א <quoted words>": the one section the quotation proves.

    The siman (and se'if katan, when printed) must be canonical numerals and exist
    in each section read; exactly one section's commentary there must hold the
    quotation (quote_evidence) and every other at most one content word of it.
    """
    if ref_factory is None:
        return None
    plain = _plain_quotes(content[start:start + 80])
    if plain != content[start:start + len(plain)]:
        return None  # HTML or typographic marks inside: offsets would not map back
    match = _UNSECTIONED_CODE_NOTE_RE.match(plain)
    if match is None:
        return None
    letters = [re.sub(r"[^א-ת]", "", match[k]) for k in ("siman", "note") if match[k]]
    if not all(_is_canonical_numeral(n) for n in letters):
        return None
    numbers = [_numeral(n) for n in letters]
    title, sections = _CODE_NOTE_SECTIONS[match["author"]]
    candidates = []
    for section in sections:
        try:
            candidate = ref_factory(f"{title} on Shulchan Arukh, {section} {':'.join(map(str, numbers))}")
        except Exception as error:
            if not _is_input_error(error):
                raise
            continue
        if list(candidate.sections) == numbers and target_has_text(candidate):
            candidates.append(candidate)
    end = start + match.end()
    # The quotation ends where the line's next citation starts (``starts``).
    tokens = quote_after_citation(content, end, next((at for at in starts if at >= end), None))
    if len(candidates) < 2 or sum(1 for token in tokens if token is not None and token[1]) < _QE_PROOF:
        return None
    scored = [(quote_evidence(tokens, candidate), candidate) for candidate in candidates]
    proven = [(found, candidate) for found, candidate in scored if found.proves]
    if len(proven) != 1 or any(_qe_holds_run(tokens, candidate) for found, candidate in scored if candidate is not proven[0][1]):
        return None
    found, ref = proven[0]
    return (quote_narrowed_ref(found, ref, ref_factory) or ref), end


def book_line_plan(bk, lines, item, precomputed):
    """(NER line indices, line reuse pairs, stateful ibid) for one requested book.

    An unescalated context probe stays narrow and stateless: its probed lines have no
    NER entity, so no ibid history moves.  Otherwise it covers the whole book.
    """
    stateful_ibid = requires_book_context(lines)
    all_indices = {line_index for line_index, _, _ in lines}
    if "ner_ranges" in item:
        ner_indices = indices_from_ranges(item["ner_ranges"])
        reuse_value = item.get("reuse")
        if type(reuse_value) is not list:
            raise RuntimeError(f"line reuse plan is not an array for {bk!r}")
        reuse = []
        for index, pair in enumerate(reuse_value):
            if (
                type(pair) is not list
                or len(pair) != 2
                or any(type(value) is not int for value in pair)
            ):
                raise RuntimeError(
                    f"invalid line reuse pair {index} for {bk!r}"
                )
            reuse.append(tuple(pair))
    else:
        ner_indices = all_indices
        reuse = []
    if "context_ranges" in item:
        if indices_from_ranges(item["context_ranges"]) != all_indices:
            raise RuntimeError(f"context probe does not cover the book {bk!r}")
        key = (bk.source_name, bk.canonical_he_title)
        if precomputed is not None and key not in precomputed.escalated:
            if not stateful_ibid or any(precomputed.entity_lines(key).values()):
                raise RuntimeError(f"unescalated context probe is not inert for {bk!r}")
            stateful_ibid = False
        else:
            ner_indices = all_indices
            reuse = []
    return ner_indices, reuse, stateful_ibid


# -- Complete printed addresses in a bracket ("(חולין נט ע"א)", "[ב"ק ל.]") -------
#
# The NER usually finds these but glues the word before the bracket to them ("בפסוק
# (בראשית א, ב)", "אמרו חז"ל (שבת לא ע"א)"), and the resolver then fails on the whole
# entity. A bracket whose *entire* text is a list of complete addresses needs no help
# from the word before it, except for ownership: "רש"י (שבת לא ע"א)" is Rashi's
# comment there, not the Gemara.
#
# One pass, last on the line, over the brackets no emitted record touches. Each
# family below reads one address at a position of the bracket's normalized text; the
# whole bracket must parse, so an unknown word anywhere in it leaves it unlinked.
# Two families that read the same text as different places cancel each other. The
# addresses are rebuilt from text: they never enter the "שם" history.
_PA_OPEN = {'(': ')', '[': ']'}
_PA_MAX_BRACKET = 160
_PA_PREFILTER_RE = re.compile(r'[(\[]')
_PA_PIECE_RE = re.compile(
    r'(?P<tag><[^<>]*>)|(?P<entity>&(?:nbsp|quot|amp|thinsp|ensp|emsp|#39|#34|lrm|rlm|zwnj|zwj);)'
    r'|(?P<drop>[\u0591-\u05bd\u05bf-\u05c7\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad]+)'
    r"|(?P<two>''|׳׳|’’|‘‘)")
_PA_ENTITY = {'&quot;': '"', '&#34;': '"', '&#39;': "'", '&amp;': '&', '&lrm;': '', '&rlm;': '',
              '&zwnj;': '', '&zwj;': ''}
_PA_CHARS = str.maketrans({'״': '"', '”': '"', '“': '"', '„': '"', '׳': "'", '’': "'", '‘': "'", '`': "'",
                           '´': "'", '־': '-', '–': '-', '—': '-', '‐': '-', '‑': '-', '\u00a0': ' ',
                           '\u2009': ' ', '\u202f': ' ', '\n': ' ', '\r': ' ', '\t': ' ', '׃': ':'})


def _pa_view(content):
    """(text, at): the line without tags, niqqud and bidi marks, quotes and dashes unified.

    ``at[i]`` is the code-point offset in ``content`` of ``text[i]``. Spaces are kept
    one for one. A <br> reads as a space.
    """
    out, at, pos = [], [], 0
    for piece in _PA_PIECE_RE.finditer(content):
        for i in range(pos, piece.start()):
            out.append(content[i])
            at.append(i)
        pos = piece.end()
        kind = piece.lastgroup
        value = (' ' if kind == 'tag' and re.match(r'</?(?:br|p|div|h\d)\b', piece[0], re.I) else
                 _PA_ENTITY.get(piece[0], ' ') if kind == 'entity' else '"' if kind == 'two' else '')
        if value:
            out.append(value)
            at.append(piece.start())
    for i in range(pos, len(content)):
        out.append(content[i])
        at.append(i)
    return ''.join(out).translate(_PA_CHARS), at


def _pa_brackets(text):
    """(open, close) of every innermost balanced bracket of ``text``, in order."""
    found, last = [], None
    for match in re.finditer(r'[()\[\]]', text):
        mark = match[0]
        if mark in _PA_OPEN:
            last = match.start()
        elif last is not None:
            if _PA_OPEN[text[last]] == mark and match.start() - last - 1 <= _PA_MAX_BRACKET:
                found.append((last, match.start()))
            last = None
    return found


# Words that may introduce an address inside its bracket, and what may join two.
_PA_ITEM_LEAD_RE = re.compile(
    r"(?:ו?(?:עיין|עי'|ע'|ראה|ר'(?= )|כדאי'|כדאיתא|כדאמרינן|כדאמר|כמבואר|מבואר|כמובא|מובא|הובא|מקורו|"
    r"כדכתיב|דכתיב|כמ\"ש|כמש\"כ|שנאמר|כמו שנאמר|כמו שכתוב|ככתוב|כדתנן|דתנן|כדתניא|דתניא|"
    r"ע\"פ|עפ\"י|על פי|ע\"ד|לפי|ועוד|וגם|גם|וכן|וכ\"ה|כ\"ה|ו?ע\"ע|ו?ב?ה?(?:גמרא|גמ'|בבלי|ש\"ס))[ :,]+)")
# After an amud's own mark a space is enough: "(יומא ה. סוטה ז:)".
_PA_JOIN_RE = re.compile(r"[ ]*(?:[;,.][ ]*|[ ](?=ו)|(?<=[.:])[ ]+)")
# Families whose next address may follow a space alone, when it names another book:
# "(נדרים לג ב"ק נח כתובות קח)". The second item of their keys is the book.
_PA_SPACED_LISTS = frozenset({'bavli'})
_PA_TAIL_RE = re.compile(r"[ .,;:]*(?:(?:וש\"נ|ו?ע\"ש|ו?עיי\"ש|ו?עיין שם|ועוד|וע\"ש היטב|וכו'|ובכ\"מ|"
                         r"וראה שם עוד|ו?שם|ב?(?:משנה|מתני'|גמ'|גמרא))[ .,;]*)?")


class _PrintedBracket:
    """One bracket and its surroundings, as the families see it."""
    __slots__ = ('text', 'open', 'close', 'content', 'raw_open', 'raw_close', 'ref_factory', 'linker',
                 'source_title', 'source_ref', 'tagged', 'owner', '_lead_text', '_words', '_boundary')

    def __init__(self, text, open_at, close_at, content, raw_open, raw_close, ref_factory, linker,
                 source_title, source_ref, tagged=None):
        self.text, self.open, self.close = text, open_at, close_at
        self.content, self.raw_open, self.raw_close = content, raw_open, raw_close
        self.ref_factory, self.linker = ref_factory, linker
        self.source_title, self.source_ref = source_title or '', source_ref
        self.tagged = tagged  # code-point spans of the model's citations on the line; None: not known
        self.owner = None  # _pa_owner's memo
        self._lead_text = None
        self._words = None

    @property
    def lead_text(self):
        """The text before the bracket (_pa_lead_text)."""
        if self._lead_text is None:
            self._lead_text = _pa_lead_text(self.content, self.raw_open)
        return self._lead_text

    @property
    def lead_words(self):
        """Up to 8 words of the clause before the bracket, in printed order."""
        if self._words is None:
            # The view joins what tags split: "ה<b>רי"ף</b>", "<b>תוס</b>'".
            words, self._boundary = _paren_daf_clause(self.lead_text, len(self.lead_text))
            # A footnote's number or brace is printed onto the word after it ("הטומאה12ובתוספתא",
            # "(736)המאירי", "{ותוס'", "1213[ותוס'"); "בריטב''א" prints two geresh marks.
            self._words = [word for word in (re.sub(r"^.*[\d{}*][()\[\]]*", '', w).replace("''", '"') for w in words)
                           if word]
        return self._words

    @property
    def boundary(self):
        self.lead_words
        return self._boundary

    def ref(self, name):
        """``ref_factory(name)`` with text, or None for an address that does not exist."""
        try:
            ref = self.ref_factory(name)
        except Exception as error:
            if _is_input_error(error) or isinstance(error, (ValueError, IndexError, KeyError)):
                return None
            raise
        return ref if ref is not None and target_has_text(ref) else None


# == PA ownership ==
#
# Who owns the address of a bracket: "חשוקי חמד (ברכות דף נד.)", "ה<b>ריטב"א</b>
# (ב"ב קעה:)" and "(שבת לא ע"א) בתוס' ד"ה X" cite that writer's words on the page,
# "הביאו תוס' מהגמ' (חולין צ.)" the Gemara itself. The clause is read back from the
# bracket to the nearest writer or work; a word that turns to the Talmud ("דאיתא
# בגמ'", "מהא ד", "ארז"ל") on the way ends the search: nobody owns the address.
_PaOwner = collections.namedtuple('_PaOwner', 'back word kind names clear caption', defaults=('work', (), False, ()))
_PA_LEAD_WINDOW = 700
_PA_LEAD_WORDS = 10
_PA_FOOTNOTE_OPEN = '<i class="footnote">'
# A note marker with the note printed inline after it; a bare marker.
_PA_FOOTNOTE_RE = re.compile(r'<sup\b[^>]*>[^<]{0,12}</sup>\s*(?:<i class="footnote">.*?</i>)?', re.S)
_PA_TOKEN_RE = re.compile(r"(?P<word>[א-ת]+(?:[\"'][א-ת]+)*'?)|(?P<mark>[.:;,?!()\[\]{}]|(?<![א-ת])-|-(?![א-ת]))")

# Said of any writer, between his name and the address.
_PA_HONORIFICS = frozenset({
    'ז"ל', 'זצ"ל', 'זצוק"ל', 'זצוקללה"ה', 'זללה"ה', 'זי"ע', 'זיע"א', 'נ"ע', 'ע"ה', 'נר"ו', 'שליט"א', "הק'",
    'הקדוש', 'הנ"ל', 'שם', 'עה"ת', 'עה"פ', 'זלה"ה', 'ז"ל"ה'})
# One printed form of a word that stands for another in a name.
_PA_NAME_WORDS = {
    **dict.fromkeys(("תוס'", 'תוס', "תוספ'", 'תוספ', 'תוספת', "תוספו'", "תו'", 'תוד"ה', 'תד"ה', 'תוספות'), 'תוספות'),
    **dict.fromkeys(('פרש"י', 'פירש"י', 'פרשי', 'פירשי', "רש'י", "פרש'י", 'רש"י'), 'רש"י'),
    **dict.fromkeys(("חי'", 'חדושי', 'חידושי'), 'חידושי'),
    **dict.fromkeys(("פי'", 'פירוש', 'פרוש', "פיר'"), 'פירוש'),
    **dict.fromkeys(("הג'", "הגה'", 'הגהת', 'הגהות'), 'הגהות'),
    'רבנו': 'רבינו', 'מקובצות': 'מקובצת', 'שטה': 'שיטה', 'נמוקי': 'נימוקי', 'ריטב"ה': 'ריטב"א',
    'יו"ט': 'יום טוב', 'רעק"א': 'רבי עקיבא איגר', 'רע"א': 'רבי עקיבא איגר',
    'גרעק"א': 'רבי עקיבא איגר', 'שי"ף': 'שיף',
}
# A writer's printed names -> the names Sefaria gives his commentaries (empty: not there, or
# not by the page). A name of the library itself needs no entry (_pa_commentaries).
_PA_WRITERS = {
    'רש"י': ('רש"י',), 'תוספות': ('תוספות',), 'רשב"ם': ('רשב"ם',), 'פרשב"ם': ('רשב"ם',),
    'רמב"ן': ('רמב"ן', 'חידושי רמב"ן'), 'חידושי רמב"ן': ('חידושי רמב"ן',),
    'רשב"א': ('רשב"א',), 'חידושי רשב"א': ('רשב"א',), 'ריטב"א': ('ריטב"א',), 'חידושי ריטב"א': ('ריטב"א',),
    'ר"ן': ('ר"ן',), 'פירוש ר"ן': ('ר"ן',), 'חידושי ר"ן': (), 'מאירי': ('מאירי',), 'חידושי מאירי': ('מאירי',),
    'בית הבחירה': ('מאירי',), 'רא"ש': ('רא"ש',), 'פירוש רא"ש': ('פירוש רא"ש',), 'רי"ף': (), 'מרדכי': (),
    'ר"ח': ('רבינו חננאל',), 'פירוש ר"ח': ('רבינו חננאל',), 'רבינו חננאל': ('רבינו חננאל',),
    'רגמ"ה': ('רבינו גרשום',), 'רבינו גרשום': ('רבינו גרשום',),
    'רא"ה': ('רא"ה', 'חידושי רא"ה'), 'רמ"ה': ('יד רמה',), 'יד רמ"ה': ('יד רמה',), 'יד רמה': ('יד רמה',),
    'תוספות רא"ש': ('תוספות רא"ש',), 'תוהרא"ש': ('תוספות רא"ש',), 'תוספות רי"ד': ('תוספות רי"ד',),
    'תורי"ד': ('תוספות רי"ד',), 'תוספות ישנים': ('תוספות ישנים',), 'תו"י': ('תוספות ישנים',),
    'תוספות שאנץ': ('תוספות שאנץ',),
    'מהרש"א': ('חידושי הלכות', 'חידושי אגדות'), 'חידושי מהרש"א': ('חידושי הלכות', 'חידושי אגדות'),
    'מהרש"א ח"א': ('חידושי אגדות',), 'ח"א מהרש"א': ('חידושי אגדות',), 'ח"א למהרש"א': ('חידושי אגדות',),
    'מהר"ם': ('מהר"ם',), 'מהר"ם שיף': ('מהר"ם שיף',), 'פנ"י': ('פני יהושע',), 'פני יהושע': ('פני יהושע',),
    'רש"ש': ('רש"ש',), 'צל"ח': ('צל"ח',), 'שיטה מקובצת': ('שיטה מקובצת',),
    **dict.fromkeys(('שטמ"ק', 'שיטמ"ק', 'שמ"ק'), ('שיטה מקובצת',)),
    'יעב"ץ': ('הגהות יעב"ץ',), 'הגהות יעב"ץ': ('הגהות יעב"ץ',), 'גליון ש"ס': ('גליון ש"ס',),
    'חידושי רבי עקיבא איגר': ('חידושי רבי עקיבא איגר',),
    'חידושי חתם סופר': ('חידושי חתם סופר',), 'חידושי חת"ס': ('חידושי חתם סופר',),
    'ערוך לנר': ('ערוך לנר',), 'ערל"נ': ('ערוך לנר',),
    # On Scripture.
    **dict.fromkeys(('ראב"ע', 'אב"ע', 'אבן עזרא', "ן' עזרא"), ('אבן עזרא',)),
    **dict.fromkeys(('רבינו בחיי', "ר' בחיי", 'רבי בחיי', 'בחיי'), ('רבינו בחיי',)),
    **dict.fromkeys(('בעה"ט', 'בעל הטורים'), ('בעל הטורים',)), **dict.fromkeys(('אוה"ח', 'אור החיים'), ('אור החיים',)),
    'רד"ק': ('רד"ק',), 'רלב"ג': ('רלב"ג',), 'מלבי"ם': ('מלבי"ם',), 'ספורנו': ('ספורנו',), 'חזקוני': ('חזקוני',),
    **dict.fromkeys(('אלשיך', 'מהר"ם אלשיך', 'משה אלשיך'), ('אלשיך',)),
    **dict.fromkeys(('רא"ם', 'מזרחי', 'אליהו מזרחי'), ('מזרחי',)),
    'גו"א': ('גור אריה',), 'רס"ג': ('רס"ג',), 'אברבנאל': ('אברבנאל',), 'כלי יקר': ('כלי יקר',),
    'העמק דבר': ('העמק דבר',), 'עמ"ד': ('העמק דבר',), 'אונקלוס': ('תרגום אונקלוס',),
    'תיב"ע': ('תרגום יונתן',), 'ריקאנטי': (), 'רקאנטי': (),
    # On the Mishnah.
    **dict.fromkeys(('רע"ב', 'ברטנורא', 'ברטנורה', 'עובדיה מברטנורא', 'ר"ב'), ('ברטנורא',)),
    **dict.fromkeys(('תוי"ט', 'תויו"ט', 'תיו"ט', 'תוספות יום טוב'), ('תוספות יום טוב',)),
    'רמב"ם': ('רמב"ם',),
    **dict.fromkeys(('פיה"מ', 'פיהמ"ש', 'פהמ"ש', 'פירוש המשניות', 'פירוש המשנה', 'פירוש המשניות לרמב"ם', 'פירוש המשנה לרמב"ם',
                     'פיה"מ לרמב"ם', 'פיהמ"ש לרמב"ם', 'משניות לרמב"ם'), ('רמב"ם',)),
    # On the Talmud his name alone may be the novellae, the glosses or a responsum: no such work there, no link.
    **dict.fromkeys(('תוספות רבי עקיבא איגר', 'רבי עקיבא איגר', 'גר"ע איגר'), ('תוספות רבי עקיבא איגר',)),
    'ר"ש משאנץ': ('ר"ש משאנץ',), 'מלאכת שלמה': ('מלאכת שלמה',),
}
# Names that are also something else: a sage or a date without the article or a "ב" ("ר"ש", "ר"ב").
_PA_ARTICLED_NAMES = {'ר"ש': ('ר"ש משאנץ',), 'ר"ב': ('ברטנורא',), 'ש"מ': (), 'ב"ח': (),
                      'ר"נ': ('ר"ן',)}
# "וכתב הר"מ (...)", "הר"א אלאשבילי (ברכות נ"ד ע"ב)": no Tanna or Amora takes the article.
_PA_ARTICLED_RE = re.compile(r'[ושדכלמב]{0,2}הר"[א-ת]')
# "בר"ח (במדבר כח, יא)" is the new moon; these are named only on the Talmud.
_PA_TALMUD_NAMES = frozenset({'ר"ח', 'יעב"ץ', 'רמ"ה', 'מהר"ם', 'תו"י', 'רא"ה'})

# Words that place what follows in the Talmud, bare or with their prefixes.
_PA_TALMUD_PLACE_RE = re.compile(
    r"(?P<prefix>ו?(?:כד|[שדכ])?[בהלמד]{0,2})(?:גמרא|גמ'?|גמר'|ש\"ס|תלמוד|תלמודא|תלמודינו|סוגיא|סוגיין|סוגית|סוגיית|סוגי'|"
    r"שמעתין|שמעתא|ברייתא|ברייתות|ברית'|מימרא|משנה|משנת|משנתנו|משנתינו|משניות|מתני'?|מתניתין|מתנית'|מסכת|מס'|מסכתא)")
# "הר"מ בפירושו למשנה (פרה פ"ט מ"ו)", "בחזון נחום על המשניות (...)": a commentary on the Mishnah, not the Mishnah.
_PA_ON_MISHNA_RE = re.compile(
    r"(?:[ושדכהב]{0,2}(?:פי'|פירוש|פירושו|פירושם|פירושיו|ביאורו|חידושיו|תוספותיו|הגהותיו|גליון|גליוני|מפרשי) [להב]?(?:משנה|משניות)"
    r"|על ה?משניות)")
# Words that quote it: "כדאמרינן (שבת ז.)", "ת"ר (...)", "מאמר חז"ל (...)", "ילפינן מהא (...)".
_PA_TALMUD_SPEECH_RE = re.compile(
    r"ו?[כדשמה]{0,3}(?:אמרינן|אמרי'|אמרי|אמרו|אמרם|אמרום|איתא|אית'|אי'|תנן|תנינן|תניא|תני'|תני|תנא|תנו|שנינו|גרסינן|גרסי'|גר'|"
    r"ילפינן|ילפי'|דרשינן|דרשי'|דרשו|דרשוהו|פריך|פרכינן|מקשינן|מקשי'|מייתי|אשכחן|מצינו|קתני|מסקינן|קיי\"ל|קי\"ל|קיימ\"ל|אמר|קאמר|"
    r"אתמר|איתמר)"
    r"|ו?[דכ]?(?:ת\"ר|ת\"ש|תנ\"ה|תנו רבנן)|ו?[דכשבמל]{0,2}(?:הא|הך|ההיא|התם)"
    r"|ו?[דכשבמלה]{0,3}(?:מאמר|מאמרם|מאמרי|מאמרז\"ל|מארז\"ל|אמרז\"ל|ארז\"ל|אחז\"ל|אז\"ל|חז\"ל|רז\"ל|חכז\"ל|חכמינו|חכמים|חכמי'|רבותינו|רבנן|חכמי)")
# Abbreviations that name nobody, whatever letters precede them: "וכ"כ תוס'", "הקב"ה", "ועד"ז".
_PA_DISCOURSE = frozenset((
    'כ"כ כ"ה כ"מ כ"ד כ"פ כה"ק ה"ק הק"ק כעי"ז עי"ז עד"ז עפ"ז לפ"ז עז"א עד"ש ז"ש ז"פ ז"ס זש"ה זשה"כ זש"נ זה"ש זפ"ה '
    'כמ"ש כמו"ש כומ"ש כמש"נ עפמ"ש עפימ"ש עפמש"נ עדמ"ש במ"ש למ"ש מ"ש '
    'ה"ד הה"ד כד"א כמד"א ד"א ה"א כה"א א"ה ע"מ ע"פ עפ"י עפ"ד עכ"פ עכ"ל עכ"ד עכל"ה קמ"ל מ"ע ל"ת מל"ת כו"ע דכו"ע ש"מ ש"ם ס"ל ל"ק ק"ק '
    'קב"ה קוב"ה שי"ת השי"ת ש"י אאע"ה אע"ה משרע"ה מרע"ה דהמע"ה מע"ה שהע"ה שלמהע"ה יצה"ר יצר"ר יצ"ט ת"ח ת"ת ס"ת סת"ם ד"ת א"י ח"ל חו"ל '
    'בי"ד ב"ד בנ"י כנ"י ק"ש רה"ר רה"י יוה"כ יוהכ"פ עוה"ז עוה"ב עו"כ עכו"ם נ"ח ר"ה בהמ"ד בהמ"ק ביהמ"ד ביהמ"ק גמ"ח ח"ו מה"ש מדה"ת מה"ד '
    'גזה"כ גזיה"כ תוכ"ד כ"י ל"א י"א י"מ י"ל צ"ל נ"ל א"א א"ש אח"ז אח"כ משו"ה מש"ה מ"ה תנ"ך תוה"ק ר"ל ס"פ ר"פ סו"פ פ"ר פ"ק רפ"ק ספ"ק י"י הו"ד '
    'רשב"י רשב"ל רבב"ח ריב"ז ריה"ג ר"ט ר"פ ר"ע ר"מ ר"א ר"י ר"ג ר"נ ר"ל ב"ש ב"ה ריב"ל רשב"ג ת"ק חכ"א ח"א ח"ב ח"ג ח"ד נ"ט ש"ץ '
    'בס"ד בסה"ד סד"ה נח\' ש"ח ש"ש מז"ל כמשז"ל שז"ל ז"א ע"ז ע"כ ע"ש עי"ש יעו"ש הנז"ל כש"נ ריה"ז קרי"ס יצי"מ אדה"ר חוה"מ יו"ט ב"נ ע"ה א"ל '
    'ראב"א ראב"י ר"ש ר"ז ע"א י"ט בב"מ ב"ב ב"מ ב"ק ג"פ פא"מ מ"א מק"א במק"ד').split())
# The same, but only as they stand: "דה"ג בפ' הישן" is a reading, "בה"ג (חולין ...)" a work.
_PA_PLAIN_WORDS = frozenset({'ה"ג', 'דה"ג', 'וה"ג', 'הכותב', "הל'"})
# Nouns that name a work only near the address: "בספר הפלאה בהכותב [...]", "פירוש התואר אב במה שהוא ... (...)".
_PA_NOUNS = frozenset({'פירוש', 'ספר', "ס'", 'שיטה', 'הלכות', 'רבינו', 'ביאור', 'לשון', 'קונטרס'})
_PA_OWN_NOTE_RE = re.compile(r'ו?ע(?:יי)?מ(?:"ש|ש"כ)')  # "ועמ"ש (שבת לא.)": see what I wrote
_PA_REVERED = frozenset({'ז"ל', 'זצ"ל', 'זצוק"ל', 'זללה"ה', 'זלה"ה', 'נר"ו', 'שליט"א'})
_PA_CAPTION_WORD_RE = re.compile(r'ו?[בס]{0,2}(?:תו?|ר)?ד"ה')
_PA_NAME_PREFIX_RE = re.compile(r'ו?(?:כש|כד|[שדכ])?[בכלמד]?ה?')
# Before a name: the head of another work ("הגהות מהר"ם", "תוספות הרשב"א"), unless the pair is itself a name.
_PA_WORK_HEADS = frozenset({
    'הגהות', 'ביאור', 'באור', 'תוספות', 'פסקי', 'פסק', 'שו"ת', 'תשובות', 'תשובת', "תשו'", 'ספר', 'גליון', 'גליוני', 'מהדורא',
    'קונטרס', 'ליקוטי', 'לקוטי', 'חידושי', 'פירוש', 'שיטת', 'שיטה', 'תלמידי', 'תלמיד', 'בעל', 'כתבי', 'שיעורי', 'חכמת', 'ח"א',
    'ח"ב', 'הלכות', 'השגות', 'השגת', 'רבינו', "ר'", 'רבי', 'הרב', 'ר', 'נכד', 'חתן', 'בן', 'אבי', 'בית'})
_PA_POINTS_OF_VIEW = frozenset({'שיטת', 'תלמידי', 'תלמיד'})
_PA_WRITING_WORDS = frozenset({'כתב', 'כתבו', "כ'", "כת'", 'פירש', 'פירשו', "פי'", 'ביאר', 'ביארו', 'שכתב', 'שכתבו', 'דכתב', 'דכתבו'})
_PA_OWN_PLACES = frozenset({
    'בפירושו', "בפי'", 'בחידושיו', 'בחדושיו', "בחי'", 'בפיה"מ', 'בפיהמ"ש', 'כאן', 'בפסוק', 'במקומו', 'להדיא', 'בחומש',
    'המשנה', 'המשניות', 'בתוספותיו', 'בפירושם', 'בביאורו'})
# Between two writers these hand the address to the second: "הר"ן הביא דעת תוס' (ב"מ סו.)".
_PA_BRINGS_RE = re.compile(
    r"ו?[דשכ]?(?:הביא|הביאו|הבי'|מביא|מביאים|ציין|ציינו|הוכיח|הוכיחו|בשם|משם|הקשה|הקשו|ע\"פ|עפ\"י|עפ\"ד|דלא|עיין|עי'|ע'|וע\"ע|ע\"ע|ועי'|ראה)")

_PA_SEE_RE = re.compile(r"ו?(?:עיין|עיי'|עי'|ע'|ע\"ע|ראה)")  # "ע' ר' שמואל (ב"מ כו:)": a writer; the Talmud's speakers are not looked up


@functools.lru_cache(maxsize=1)
def _pa_commentaries():
    """({base text: {name: titles}}, names of works, names of Scripture's books): the commentaries laid out by the base text itself.

    A name is the collective title Sefaria gives them ("ריטב"א"), or the work's own. A
    commentary on a commentary (Milchemet Hashem, on the Rif) follows other pages.
    """
    try:
        from sefaria.model import library, Term
    except ImportError:  # unit tests that run without Sefaria's library
        return {}, frozenset(), frozenset()
    indices = list(library.all_index_records())
    bases = {index.title for index in indices if not getattr(index, 'dependence', None)}
    terms, table, works, ours, scripture = {}, {}, set(), set(), set()
    for index in indices:
        dependence = getattr(index, 'dependence', None)
        titles = {re.split(r' על |[,;(]', _alias_text(title))[0].strip() for title in index.nodes.get_titles('he')}
        if not dependence and _top_category(index) in ('Tanakh', 'Talmud', 'Mishnah', 'Tosefta'):
            ours.update(_pa_name(title.split()) for title in titles)
            if _top_category(index) == 'Tanakh':
                scripture.update(title for title in titles if title)
            continue
        collective = getattr(index, 'collective_title', None)
        if collective and collective not in terms:
            term = Term().load({'name': collective})
            terms[collective] = [_alias_text(title) for title in term.get_titles('he')] if term else []
        names = {_pa_name(title.replace('_', ' ').split()) for title in terms.get(collective, ())}
        works.update(names, (_pa_name(title.split()) for title in titles))
        on = list(getattr(index, 'base_text_titles', None) or ())
        if dependence and on and all(title in bases for title in on):
            for title in on:
                for name in names or {_pa_name(title_.split()) for title_ in titles}:
                    table.setdefault(title, {}).setdefault(name, set()).add(index.title)
    works = frozenset(name for name in works if 1 < len(name.split()) < 5 or '"' in name)
    works -= {f'{lead}{name}' for name in ours for lead in ('', 'ספר ', 'מסכת ', 'משנה ')}
    return {base: {name: tuple(sorted(found)) for name, found in names.items()}
            for base, names in table.items()}, works - _PA_NOT_WORKS, frozenset(scripture)


# Titles that are ordinary words before an address.
_PA_NOT_WORKS = frozenset({
    'משנה תורה', 'דברי תורה', 'דברי חכמים', 'לשון חכמים', 'יום טוב', 'בית אל', 'בית יעקב', 'אור חדש', 'בית המלך'})
# Books on the Talmud, Scripture and the Mishnah that Sefaria does not have, or has under another
# name, as they are printed before an address on them.
_PA_BOOKS = frozenset((
    'חשוקי חמד|מכתם|ראש יוסף|תורת חיים|קרן אורה|עולת שלמה|חשק שלמה|ראשית בכורים|שפת אמת|שפ"א|טורי אבן|טור"א|טו"א|'
    'נימוקי יוסף|נמק"י|נמוק"י|נמ"י|נ"י|מאור|בעל מאור|מאור קטן|מאור גדול|מלחמות|מלחמות השם|מלחמת השם|שלטי גבורים|שלטי הגבורים|'
    'מהר"ם חלאווה|ר"י מגאש|ר"י מיגאש|ר"י בן מיגש|הר"י בן מיגש|ן\' מיגש|אבן מיגש|אבן מיגאש|בן מיגש|ר"י ן\' מיגש|רב אלפסי|אלפסי|'
    'רבינו דוד|רבינו יונה|ר\' יונה|רבינו פרץ|רבינו גרשום|רבינו תם|תלמידי רבינו יונה|תוספות חדשים|תוספות חד מקמאי|שיטה לר"ן|'
    'שיטה לתלמיד ר"ן|מהדורא קמא|מהדורא בתרא|מהרצ"ח|מהר"ץ חיות|מהר"צ חיות|חזון נחום|תורת זרעים|תורת גיטין|סדר זרעים|סדר טהרות|'
    'ביאור גר"א|חידושי הגרי"ז|כתבי הגרי"ז|פורת יוסף|שיח יצחק|עיני שמואל|טל תורה|מרומי שדה|'
    'מגיני שלמה|באר שמואל|לחם שמים|מלאכה שלמה|אנשי שם|תוספות אנשי שם|משנה ראשונה|משנה אחרונה|תפארת ישראל|אבי עזרי|קובץ שיעורים|'
    'קהלות יעקב|אור גדול|גבורת ארי|יד דוד|יד מלאכי|מצפה איתן|אילת השחר|אהבת איתן|עצי ארזים|בית הבחירה|דרוש וחידוש|בית מאיר|'
    'חכמת מנוח|חכמת שלמה|ים של שלמה|הגהות אשרי|הגהות אשר"י|הגהות מרדכי|קיקיון דיונה|תוספות רבינו פרץ|תוספות רבי פרץ|'
    'תוספות ר\' פרץ|תוספות רבינו אלחנן|תוספות ר\' אלחנן|עבד המלך|אדרת אליהו|פת לחם|רינת יצחק|מנחת חינוך|תורה תמימה').split('|'))
# "ע"ע בראשונים (קידושין ז.)": those who write on the page, not the page.
_PA_WRITERS_AT_LARGE = frozenset({'ראשונים', 'אחרונים', 'מפרשים', 'פוסקים', 'הראשונים', 'האחרונים', 'המפרשים', 'הפוסקים'})
# "שנאמר ו"טפח (סוכה ז.)", "ש"דומיא (...)": a quotation opened after a prefix, not an abbreviation.
_PA_OPEN_QUOTE_RE = re.compile(r'[ושדהכלמב]{1,2}"[א-ת]{2,}')


def _pa_name_word(word):
    word = _PA_NAME_WORDS.get(word, word)
    if word.startswith('ה') and len(word) > 3 and ('"' in word or word[1:] in _PA_WRITERS or word[1:] in _PA_NAME_WORDS):
        word = _PA_NAME_WORDS.get(word[1:], word[1:])
    return word


def _pa_name(words):
    """A name as the tables spell it: "התוס' הרי"ד" -> "תוספות רי"ד"."""
    return ' '.join(map(_pa_name_word, words))


@functools.lru_cache(maxsize=1)
def _pa_books():
    return frozenset(_pa_name(book.split()) for book in _PA_BOOKS)


def _pa_stems(word):
    """(prefix, rest) of every reading of a word with Hebrew prefixes, the whole word first."""
    return [(word[:i], word[i:]) for i in range(min(5, len(word) - 1))
            if len(word) - i >= 2 and _PA_NAME_PREFIX_RE.fullmatch(word[:i])]


def _pa_name_at(items, at):
    """(size, prefix, names, kind) of the longest name of a writer or a work that ends at ``items[at]``
    (words nearest the bracket first), or None."""
    works, books = _pa_commentaries()[1], _pa_books()
    for size in (5, 4, 3, 2, 1):
        words = [word for word, _ in reversed(items[at:at + size])]
        if len(words) < size or any(mark for _, mark in items[at + 1:at + size]):
            continue
        for prefix, first in _pa_stems(words[0]):
            name = _pa_name([first, *words[1:]])
            if name in _PA_WRITERS:
                return size, prefix, _PA_WRITERS[name], 'writer'
            if name in _PA_ARTICLED_NAMES:
                if prefix[-1:] in ('ה', 'ב') or name == 'ב"ח' and not prefix and at == 0:
                    return size, prefix, _PA_ARTICLED_NAMES[name], 'writer'
                before = items[1] if len(items) > 1 else ('', '')
                if name == 'ר"ש' and at == 0 and prefix in ('', 'ו') and first[:1] == 'ר' and (
                        not before[0] or before[1] or _PA_SEE_RE.fullmatch(before[0])):
                    # "2. ר"ש (ערלה פ"ג מ"ז) - ..." opens with a writer; "דאמר ר"ש", "כר"ש" is the Tanna.
                    return size, prefix, _PA_ARTICLED_NAMES[name] if not prefix else (), 'writer'
                continue
            if name in works or name in books:
                return size, prefix, (name,), 'work'
    return None


def _pa_lead_text(content, raw_open):
    """The text before a bracket, as _pa_view shows it, without inline notes; inside a note, the note's own."""
    start = max(0, raw_open - _PA_LEAD_WINDOW)
    text = content[start:raw_open]
    if start:
        cut = max(text.find('>') + 1 if '>' in text and not 0 <= text.find('<') < text.find('>') else 0, text.find(' ') + 1)
        text = text[cut:]
    text = _PA_FOOTNOTE_RE.sub('', text)
    note = text.rfind(_PA_FOOTNOTE_OPEN)
    if note >= 0:
        text = text[note + len(_PA_FOOTNOTE_OPEN):]
    return _pa_view(text)[0]


def _pa_lead_items(text):
    """[(word, mark)] back from the end of ``text``, nearest first: ``mark`` is the punctuation after the word.

    "(שם)", "(לעיל)" and an editor's one added word are passed over, "[רש"י]" is read, and
    any other bracket is a mark ("close").
    """
    tokens = [(m.lastgroup, m[0]) for m in _PA_TOKEN_RE.finditer(text)]
    items, mark, pos = [], '', len(tokens) - 1
    while pos >= 0 and len(items) < 2 * _PA_LEAD_WORDS + 4:
        kind, value = tokens[pos]
        if kind == 'word':
            items.append((value, mark))
            mark = ''
        elif value in ')]}':
            opener = {')': '(', ']': '[', '}': '{'}[value]
            at = pos - 1
            while at >= 0 and tokens[at][0] == 'word' and pos - at < 6:
                at -= 1
            inner = [word for _, word in tokens[at + 1:pos]]
            if at >= 0 and tokens[at] == ('mark', opener) and inner:
                pos = at
                if value == ']' and _pa_name_at([(word, '') for word in reversed(inner)], 0):
                    items.extend((word, '') for word in reversed(inner))
                    mark = ''
                elif not (len(inner) == 1 and '"' not in inner[0]
                          or all(word in _PA_HONORIFICS or word in ('לעיל', 'לקמן', 'להלן', 'כאן') for word in inner)):
                    mark = 'close'
            else:
                mark = 'close'
                while pos > 0 and tokens[pos] != ('mark', opener):
                    pos -= 1
        elif value in '([{':
            break
        elif not mark or mark == '-':
            mark = value
        pos -= 1
    return items


def _pa_gap(words):
    """(whether the words between a writer and the address leave it his, the caption they quote).

    "תוס' בפרק הגוזל בתרא (ב"ק קיג.)", "רש"י ד"ה הכי גרסינן (...)", "הרמב"ם בפיה"מ (...)".
    """
    words = [word for word in words if word not in _PA_HONORIFICS]
    caption = ()
    for i, word in enumerate(words):
        if _PA_CAPTION_WORD_RE.fullmatch(word):
            words, caption = words[:i], tuple(words[i + 1:])
            break
    while words and (words[0] in _PA_OWN_PLACES or words[0] in _PA_WRITING_WORDS
                     or _PA_TALMUD_PLACE_RE.fullmatch(words[0])
                     or len(words) > 1 and words[0][1:] in _pa_tractate_names() and words[0][0] in 'בד'):
        words = words[1:]
        # "רש"י על הפסוק (...)"; "שמביא רש"י הפסוק (שופטים יא כט)" is the verse.
    if words[:1] == ['על'] and words[1:] in (['פסוק'], ['הפסוק'], ['התורה'], ['קרא'], ['המשנה'], ['המשניות']):
        words = []
    if words and words[0] in ('פרשת', 'בפרשת'):  # "רש"י בפרשת ויצא (בראשית כח, טו)"
        words = words[4:]
    if len(words) == 1 and words[0] == 'ר"פ':
        return False, caption  # "תוס' ר"פ (ב"ק מו.)": Rabbenu Peretz, or the start of an unnamed chapter
    if words and (_PHRASE_LOCATOR_RE.match(words[0]) or _PHRASE_ORDINAL_LOCATOR_RE.match(words[0])
                  or _PAREN_DAF_EDGE_RE.fullmatch(words[0])):
        words = words[7:]
    return not words and len(caption) < 9, caption


def _pa_named_alone(items, at, size, prefix, names):
    """Whether the name at ``items[at:at + size]`` is one writer's own, not part of a list or of another's work.

    "רש"י ותוס' (ב"ק ל.)", "הגהות הב"ח על הרא"ש (...)", "מהרש"א בתוס' (...)", "תוס' הרשב"א (...)".
    """
    rest = items[at + size:]
    while rest and rest[0][0] in _PA_HONORIFICS and rest[0][1] in ('', ','):
        rest = rest[1:] if rest[0][1] == '' else [(rest[1][0], ',')] + rest[2:] if len(rest) > 1 else []
    if not rest or rest[0][1] not in ('', ','):
        return True
    def other(i):  # another writer or work; "וכתבו התוס' (...)" has only a verb
        found = _pa_name_at(rest, i)
        if found:
            return found[2] != names or found[3] == 'work'  # "הרמב"ם בפי' המשנה (...)" is one
        return _pa_unknown_owner(rest, i) in ('work', 'genre')
    named = other(0)
    if rest[0][1] == ',':
        return not named
    if named or prefix.startswith('ו') and _PA_TALMUD_PLACE_RE.fullmatch(rest[0][0]):
        return False
    if not prefix and any(_pa_name_word(stem) in _PA_WORK_HEADS for _, stem in _pa_stems(rest[0][0])):
        head = next(_pa_name_word(stem) for _, stem in _pa_stems(rest[0][0]) if _pa_name_word(stem) in _PA_WORK_HEADS)
        # "פירוש התוס' (...)", "ספר פני יהושע (...)" are the writer's one work on the page.
        if head not in _PA_POINTS_OF_VIEW and head != 'פירוש' and not (size > 1 and head in ('ספר', 'חידושי')):
            return False
        rest = rest[1:]
    if prefix.startswith('ו'):
        return True
    for i, (word, mark) in enumerate(rest[:5]):
        if mark or _PA_BRINGS_RE.fullmatch(word):
            break
        if other(i):
            return False
    return True


@functools.lru_cache(maxsize=1)
def _pa_tractate_names():
    try:
        return _paren_daf_pattern(_fused_daf_books())[2]['']
    except ImportError:  # unit tests that run without Sefaria's library
        return frozenset()


@functools.lru_cache(maxsize=1)
def _pa_scripture_words():
    """First words of the names of Scripture's books: "בספר שמואל (...)" is no other work."""
    return frozenset(name.split()[0] for name in _pa_commentaries()[2])


def _pa_titled(items, at):
    """Whether ``items[at]`` opens a title of one to three words that the address follows:
    "ולשון רבינו שלמה פרק ואלו מגלחין [מו"ק כ"ד ע"א]", not "פירוש התואר אב במה שהוא זוכה לבנו (...)"."""
    words = [word for word, _ in reversed(items[:at])]
    return not items[at][0].endswith('הלכות') and any(_pa_gap(words[size:])[0] for size in (1, 2, 3))


def _pa_unknown_owner(items, at):
    """'self', 'verb', 'genre' or 'work' for a word that hands the address to someone, or None."""
    word = items[at][0]
    before = items[at + 1][0] if at + 1 < len(items) and not items[at + 1][1] else ''
    stems = {stem for _, stem in _pa_stems(word)} | {word}
    if _PA_ARTICLED_RE.fullmatch(word):
        return 'work'
    if (stems & _PA_DISCOURSE or word.endswith('ספר') and at and items[at - 1][0] in _pa_scripture_words()
            or stems & {"ה'", 'לעיל', 'לקמן', 'להלן', 'למעלה', 'למטה'} or word in _PA_PLAIN_WORDS or at == 0 and word == 'הלכות'
            or at > 3 and any(_pa_name_word(stem) in _PA_NOUNS for stem in stems) and not _pa_titled(items, at)
            or word in ('המדרש', 'מדרש') and before.endswith('בית') or word == 'רבינו' and before.endswith('משה')):
        # "כדאמרינן לקמן [פסחים ק"ד ע"א]": the tractate is printed, and it is the Talmud's.
        return 'self' if _PA_OWN_NOTE_RE.fullmatch(word) else None
    if _PA_OPEN_QUOTE_RE.fullmatch(word) or stems & _PA_ARTICLED_NAMES.keys():
        return None  # "אין כח ביד ב"ח לטרוף (...)" is a creditor, not the Bach
    if stems & _PA_WRITERS_AT_LARGE:
        return 'work'
    if is_self_writing(word) or _PA_OWN_NOTE_RE.fullmatch(word):
        return 'self'
    if _PAREN_DAF_WRITING_RE.fullmatch(word):
        return 'verb'
    if not _paren_daf_owned_word(word, _pa_tractate_names()):
        return None
    return 'genre' if any(regex.fullmatch(word) for genre, regex in _PA_GENRE_RES
                          if genre in ('yerushalmi', 'tosefta', 'midrash', 'zohar')) else 'work'


def _pa_read_lead(items):
    """(owner or None, whether the clause turns to the Talmud) from the words before a bracket."""
    if not items:
        return None, False
    if items[0][1] in ('.', ';', '?', '!', 'close'):
        return None, False
    apart = bool(items[0][1])  # "הר"ן, (נדרים כז.)": only a name touching the mark
    back, verb, revered = 0, None, False
    on_mishna = None
    heading = 0  # "רש"י ד"ה הכי גרסינן (...)": the words of a heading are not the clause's
    for at, (word, mark) in enumerate(items[:_PA_LEAD_WORDS]):
        if at and mark:
            break
        if _PA_CAPTION_WORD_RE.fullmatch(word):
            after = at + 1
            while after < len(items) and items[after][0] in _PA_HONORIFICS and not items[after][1]:
                after += 1
            if _pa_name_at(items, at):
                heading = at
            elif after < len(items) and not items[after][1] and _pa_name_at(items, after):
                heading = at + 1
            break
    for at, (word, mark) in enumerate(items[:_PA_LEAD_WORDS]):
        if at and mark:
            break
        if at < heading:
            back += 1
            continue
        if word in _PA_HONORIFICS:
            revered = revered or word in _PA_REVERED
            continue
        if (at in (1, 2) and word in ("ר'", 'רבי', 'הרב', 'הגאון') and at + 1 < len(items) and not items[at + 1][1]
                and _PA_SEE_RE.fullmatch(items[at + 1][0])):
            return _PaOwner(0, items[0][0], 'work'), False
        named = _pa_name_at(items, at)
        if named:
            size, prefix, names, kind = named
            gap, caption = _pa_gap([word for word, _ in reversed(items[:at])])
            if kind == 'work' and size > 1 and not gap and names[0] not in _pa_books():
                back += 1  # "אין יוצאין מידי ... בדק הבית" is no title there
                continue
            clear = (gap and not apart and _pa_named_alone(items, at, size, prefix, names)
                     and not (back and _pa_name_word(word).lstrip('ושדבהלמכ') == 'ר"ח'))  # "של ר"ח בראש השנה (...)"
            return _PaOwner(back, word, kind, names, clear, caption), False
        place = _PA_TALMUD_PLACE_RE.fullmatch(word)
        if place and at + 1 < len(items) and not items[at + 1][1] and _PA_ON_MISHNA_RE.fullmatch(f'{items[at + 1][0]} {word}'):
            on_mishna = _PaOwner(back, word, 'work')
        elif place:
            after = at + 1
            while after < len(items) and items[after][0] in _PA_HONORIFICS and not items[after][1]:
                after += 1
            # "רש"י בגמ' (...)" is Rashi on that Gemara; "הביאו מהגמ' (...)", "דבגמ' (...)" the Gemara.
            if not (place['prefix'] in ('', 'ב') and after < len(items) and not items[after][1]
                    and _pa_name_at(items, after)):
                return (_PaOwner(verb[0], verb[1], 'verb') if verb else None), True
        elif _PA_TALMUD_SPEECH_RE.fullmatch(word):
            return (_PaOwner(verb[0], verb[1], 'verb') if verb else None), True
        else:
            kind = _pa_unknown_owner(items, at) or (
                'work' if revered and not any(stem in _PA_DISCOURSE for _, stem in _pa_stems(word)) else None)
            if kind == 'work' and word in _PA_OWN_PLACES:
                after = at + 1
                while after < len(items) and items[after][0] in _PA_HONORIFICS and not items[after][1]:
                    after += 1
                if after < len(items) and not items[after][1] and _pa_name_at(items, after):
                    kind = None  # "הר"ן ז"ל בחי' (חולין קל"ב ע"ב)"
            if kind == 'verb':
                verb = verb or (back, word)
            elif kind:
                return _PaOwner(back, word, kind), False
        if apart:
            break
        revered = False
        back += 1
    return on_mishna or (_PaOwner(verb[0], verb[1], 'verb') if verb else None), False


def _pa_list_owner(text, items):
    """The owner of the address a list goes on from: "כתב הרמב"ן בפ"ק דמציעא [י"ד ע"א] ובפרק הספינה [...]"."""
    end = next((at for at, (_, mark) in enumerate(items) if at and mark), None)
    if end is None or items[end][1] != 'close' or not (
            items[end - 1][0].startswith('וב') or items[end - 1][0].startswith('וד')):
        return None
    lead = items[end - 1][0]
    if not (_PHRASE_LOCATOR_RE.match(lead) or _PHRASE_ORDINAL_LOCATOR_RE.match(lead) or _PAREN_DAF_EDGE_RE.fullmatch(lead)
            or lead[2:] in _pa_tractate_names()):
        return None
    at = text.rfind(lead)
    cut = max(text.rfind('(', 0, at), text.rfind('[', 0, at))
    owner, _ = _pa_read_lead(_pa_lead_items(text[:max(cut, 0)]))
    return owner and owner._replace(kind='list', clear=False)


def _pa_tail_items(bracket):
    """[(word, mark before it)] of the first words after the bracket."""
    text = _PA_FOOTNOTE_RE.sub('', bracket.content[bracket.raw_close + 1:bracket.raw_close + 200])
    items, mark = [], ''
    for match in _PA_TOKEN_RE.finditer(_pa_view(text)[0]):
        if match['word']:
            items.append((match[0], mark))
            mark = ''
            if len(items) == 6:
                break
        else:
            mark = mark or match[0]
    return items


def _pa_owner_after(bracket, turned):
    """The owner named right after a bracket: "(שבת לא ע"א) בתוס' ד"ה X", "(ב"ק ל.) הקשו התוס'"."""
    items = _pa_tail_items(bracket)
    if not items or items[0][1] not in ('', ','):
        return None
    first = items[0][0]
    if _PA_CAPTION_WORD_RE.fullmatch(first):
        names = ('תוספות',) if 'תד' in first or 'תוד' in first else ('רש"י',) if 'רד' in first else ()
        if not names:
            # "מדברי רשב"ם ... שכתב בגמרא [פסחים קו:] ד"ה נטל ידיו": the writers the clause names.
            lead = _pa_lead_items(bracket.lead_text)
            for at, (_, mark) in enumerate(lead):
                if mark in ('.', ';', '?', '!'):
                    break
                found = _pa_name_at(lead, at)
                if found:
                    names += tuple(name for name in found[2] if name not in names)
        names = names or ('רש"י', 'תוספות', 'רשב"ם', 'ר"ן')
        return _PaOwner(0, first, 'caption', names, True)
    def named(at):
        run = []
        for word, mark in items[at:at + 4]:
            if run and mark:
                break
            run.append((word, ''))
        for size in range(len(run), 0, -1):
            found = _pa_name_at(run[:size][::-1], 0)
            if found and found[0] == size:
                return found
        return None
    found = named(0)
    if found and found[1] in ('ב', 'בה'):
        after = items[found[0]][0] if len(items) > found[0] else ''
        return _PaOwner(0, first, found[3], found[2], not after.startswith('ו'))
    if turned or items[0][1]:
        return None
    if found and not found[1].startswith('ו') and _PAREN_DAF_WRITING_RE.fullmatch(first):
        return _PaOwner(1, first, found[3], found[2])  # "(...) פרש"י ..."
    if _PAREN_DAF_AFTER_WRITING_RE.fullmatch(first) and not first.startswith('ו'):
        found = named(1)
        if found:
            return _PaOwner(1, items[1][0], found[3], found[2])
    return None


def _pa_owner(bracket):
    """The writer or other work that owns the bracket's address, or None.

    A tuple that starts (words between it and the bracket, the word); honorifics ("ז"ל",
    "שם", "עה"ת") are not counted, so 0 is a name right before the bracket. Then ``kind``
    ('writer', 'work', 'genre' for a Yerushalmi, Tosefta or midrash word, 'verb', 'self',
    'caption', 'list'), ``names`` in Sefaria's spelling, ``clear`` when the words around
    prove the address his, and the caption quoted before the bracket.
    """
    if bracket.owner is None:
        text = bracket.lead_text
        items = _pa_lead_items(text)
        owner, turned = _pa_read_lead(items)
        for _ in range(4):
            # "תוס' (גיטין מא.) ו(חגיגה ב:)": the list's owner.
            bare = items[1:] if items and items[0] == ('ו', '') else items
            if owner is not None or not bare or bare[0][1] != 'close':
                break
            cut = max(text.rfind('('), text.rfind('['))
            text = text[:max(cut, 0)]
            items = _pa_lead_items(text)
            owner, turned = _pa_read_lead(items)
            if owner is not None:
                owner = owner._replace(kind='list', clear=False)
        if owner is None and not turned:
            owner = _pa_list_owner(text, items)
        bracket.owner = (owner or _pa_owner_after(bracket, turned),)
    return bracket.owner[0]


def _pa_same_address(node, base, size):
    """Whether two texts count by the same units: pages, or chapter and verse ("Chizkuni" numbers
    its verses by plain integers; Alshekh on the Torah counts paragraphs)."""
    return any(getattr(node, names, None) and list(getattr(node, names)[:size]) == list(getattr(base, names)[:size])
               for names in ('addressTypes', 'sectionNames'))


def _pa_commentary_ref(title, base, bracket):
    """``title``'s own text on exactly the address ``base``, or None."""
    book = base.index.title
    address, size = base.normal()[len(book):].strip(), len(base.sections)
    for name in (f'{title} {address}', f'{title}, {book} {address}'):
        ref = bracket.ref(name)
        if (ref is not None and ref.index.title == title and list(ref.sections) == list(base.sections)
                and list(ref.toSections) == list(base.toSections) and _pa_same_address(ref.index_node, base.index_node, size)):
            return ref
    return None


_PA_CAPTION_AFTER_RE = re.compile(r'\s*,?\s*[(\[]?\s*(?:ב?(?:סוף|ריש)\s+)?ו?[בס]{0,2}(?:תו?|ר)?ד"ה\s+')


def _pa_caption(bracket, owner):
    """(words, whether they are the whole caption) quoted with the address, or ((), False)."""
    if owner.caption:
        return list(owner.caption), False
    text = _pa_view(bracket.content[bracket.raw_close + 1:bracket.raw_close + 240])[0]
    match = _PA_CAPTION_AFTER_RE.match(text)
    if match is None:
        return (), False
    words, _, closed = _dh_cited_words(text, match.end())
    return words, closed


def _pa_owned_ref(bracket, owner, base):
    """The owner's own text on the address ``base`` ("רש"י (שבת לא ע"א)" -> Rashi on Shabbat
    31a), or None when it is not proven or not in the library: then nothing is linked."""
    if not getattr(owner, 'clear', False) or not owner.names or base is None:
        return None
    book = base.index.title
    talmud = bool(_bavli_tractate_itself(base.index))
    table = _pa_commentaries()[0].get(book, {})
    titles = {title for name in owner.names for title in table.get(name, ())
              if talmud or owner.word is None or not any(
                  _pa_name_word(stem) in _PA_TALMUD_NAMES for _, stem in _pa_stems(owner.word))}
    found = {title: ref for title in titles for ref in (_pa_commentary_ref(title, base, bracket),) if ref is not None}
    words, closed = _pa_caption(bracket, owner)
    amud = re.fullmatch(r'(\d+)([ab])', base.normal()[len(book):].strip()) if talmud else None
    if words and amud:
        matched = {title: _dh_segment_matches(title, int(amud[1]), ('א' if amud[2] == 'a' else 'ב',), words, closed,
                                              bracket.ref_factory) for title in found}
        opened = [title for title in matched if matched[title][2]]
        if len(opened) == 1:
            segment = matched[opened[0]][0]
            if segment is not None and target_has_text(segment):
                return segment
        elif not opened and (owner.caption or not re.search(r'[,;]', bracket.text[bracket.open:bracket.close])):
            return None  # that heading is not on the printed page
        found = {title: found[title] for title in opened or found}
    if owner.kind == 'caption' or len(found) != 1:
        return None  # a heading alone does not say whose it is
    return next(iter(found.values()))


# == end PA ownership ==

# The work a word right before the bracket names: it chooses between the works that share
# an address form ("(פאה פ"א)" after "התוספתא"), it never makes an incomplete address whole.
_PA_GENRE_RES = (
    ('yerushalmi', re.compile(r'ו?[שדכ]?[בהלמד]?ה?(?:ירושלמי|ירוש\'|ירושל\')')),
    ('tosefta', re.compile(r'ו?[שדכ]?[בהלמד]?ה?(?:תוספתא|תוספ\'|תוס\'תא)')),
    ('mishnah', re.compile(r'ו?[שדכ]?[בהלמד]?ה?(?:משנה|משנת|מתני\'|מתניתין|משנתנו)|ו?[דכ]?(?:תנן|תנינן)')),
    ('bavli', re.compile(r'ו?[שדכ]?[בהלמד]?ה?(?:גמרא|גמ\'|ש"ס|בבלי|תלמוד|תלמודא|סוגיא|סוגיין)')),
    ('midrash', re.compile(r'ו?[שדכ]?[בהלמד]?ה?(?:מדרש|מדרשו|מדרשם|רבה|רבתי|מד"ר|מ"ר|תנחומא)')),
    ('zohar', re.compile(r'ו?[שדכ]?[בהלמד]?ה?(?:זוהר|זהר|זוה"ק|זוה\'|זה"ק|תיקונים|תקונים)')),
)


def _pa_genre(bracket, within=3):
    """The genre named among the last ``within`` words before the bracket, nearest first, or None."""
    for word in reversed(bracket.lead_words[-within:]):
        for genre, regex in _PA_GENRE_RES:
            if regex.fullmatch(word):
                return genre
    return None


# == PA family: bavli ==
# A tractate and a page, both inside the bracket: "(שבת לא ע"א)", "[ב"ק ל.]", "(ברכות ה, א)",
# "(מסכת סוטה דף ט' ע"א וע"ב)", "(שבת פ"ב דף כא:)", "(נדרים ל:-לא.)", "(ברכות ה ע"א, ו ע"ב)".
# key = ('bavli', tractate, daf, side): side is 'א'/'ב', or None for a whole daf; of a range,
# its last amud. A later address of the bracket may leave the tractate out when it prints its amud.
#
# Three strengths of print:
#   marked ("לא.", "לא ע"ב", "דף לא"): only a page is written so;
#   naked  ("לא, ב", "ה' א'"): also a chapter and its mishnah or halakhah, when the tractate has
#          so many chapters. In the whole library such a pair before which no other work is named
#          is the page (chapter 1, which is no page, is one pair in 300), so the page is read
#          unless the words quoted beside the bracket are the mishnah's or the Yerushalmi's;
#   bare   ("שבת לא"): a whole daf past the tractate's last chapter; within it only a
#          quotation, or the Gemara named right before, tells the page from the chapter.
_PA_BAVLI_ALIASES = {'עכו"ם': 'Avodah Zarah', 'עבודת כוכבים': 'Avodah Zarah', 'עבודת אלילים': 'Avodah Zarah',
                     'מוע"ק': 'Moed Katan'}
# "לג"ב", "צג"א": daf and amud in one word, where the letters are no numeral of their own.
_PA_BAVLI_FUSED_RE = re.compile(r"(?P<num>[א-ת]{1,3})\"(?P<amud>[אב])(?![א-ת\"'])")
_PA_BAVLI_NUM = r"(?P<num{0}>יו\"ד|[א-ת]{{1,2}}\"[א-ת]|[א-ת]{{1,3}}'?)(?![א-ת\"'])"
_PA_BAVLI_SIDE = (r"[ ]*(?:(?P<dot{0}>[.:])|,?[ ]*(?:(?:[רס]|ריש[ ]|סוף[ ])?ע(?:\"|'[ ]?|מ'[ ]?|מוד[ ])?(?P<ayin{0}>[אב])'?"
                  r"|(?P<naked{0}>[אב])'?)(?![א-ת\"']))")
_PA_BAVLI_PAGE = r"(?P<page{0}>[במ]?דף[ ]*{1})"
_PA_BAVLI_ADDRESS = (_PA_BAVLI_PAGE + '?' + _PA_BAVLI_NUM + '(?:' + _PA_BAVLI_SIDE + ')?')
_PA_BAVLI_FROM_RE = re.compile(_PA_BAVLI_ADDRESS.format('', ''))
# "ד' נ"ט" is דף נ"ט; "ד' א'" is daf 4: both are read.
_PA_BAVLI_FROM_ABBREVIATED_RE = re.compile(
    r"(?P<page>ד'[ ]*)" + (_PA_BAVLI_NUM + '(?:' + _PA_BAVLI_SIDE + ')?').format(''))
_PA_BAVLI_TO_RE = re.compile(r"(?P<dash>[ ]*-[ ]*|[ ]+ו?עד[ ]+|[ ]+)" + _PA_BAVLI_ADDRESS.format('', r"|ד'[ ]*(?=[א-ת]+[\"'])"))
# The second amud of the same daf: "ע"א וע"ב", "ע"א-ב", "א, ב", ".-:".
_PA_BAVLI_BOTH_RE = re.compile(r"[ ]*[,-]?[ ]*(?:ו?(?:[רס]?ע\")?ב'?(?![א-ת\"'])|:)")
_PA_BAVLI_EDGE = r"ו?[בדמ]?(?:ריש|סוף|שלהי|שילהי|תחלת|תחילת)"
_PA_BAVLI_INNER_CHAPTER_RE = re.compile(
    r"(?P<phrase>[בד]?(?:[רס]?פ\"[א-ת]{1,2}|פרק|פ'|[רס]\"פ)(?:[ ]+[א-ת\"']+){0,5}?)[ ,]+(?=(?:דף|ד')|[א-ת]{1,3}"
    r"(?:[.:]|'|[ ,]+[אבער])|[א-ת]{1,2}\"[א-ת](?:[.:]|[ ,]+[אבער]))")
_PA_BAVLI_GEMARA_RE = re.compile(r"(?:^|[ (\[])ו?ב?ה?(?:גמרא|גמ'|ש\"ס|בבלי|תלמוד)[ ,]*$")
_PA_BAVLI_RAMBAM_SOURCE_RE = re.compile(r'משנה תורה|רמב"ם')
# A Rif-paged address after the bracket or an editor's: "(ב"מ מח.) מדפי הרי"ף".
_PA_BAVLI_RIF_AFTER_RE = re.compile(r"[ )\],]*(?:[במ]דפי|בדה\"ר|בדפיו|מדפיו)")


# Works on the Talmud named by plain words, which the owner before the bracket may be:
# "ועי' ערוך לנר (יבמות קיט.)" is its comment on that page. Not one of them in the library
# stands before words quoted from the page itself.
_PA_BAVLI_BOOK_RE = re.compile(
    r"(?:^| )ו?[שדכ]?[בלמ]?ה?(?:ערוך (?:לנר|השו?לחן)|אור שמח|אבי עזרי|קהי?לות יעקב|קרן אורה|[נח]י?מוקי (?:יוסף|חמד)|"
    r"חשוקי חמד|שפת אמת|מרכבת המשנה|תורת חיים|שער המלך|אבן האזל|עולת שלמה|ראש יוסף|(?:מגיד|כסף|לחם) משנה|"
    r"משנה (?:למלך|ברורה)|שערי? חיים|חשק שלמה|שפתי חכמים|מרומי שדה|משנת ר(?:'|בי) [א-ת'\"]+|הפלאה|יד (?:דוד|רמה|רמ\"ה)|"
    r"לב אריה|באר שבע|שיח יצחק|בית (?:יעקב|הבחירה|הלוי|מאיר|שמואל)|מצפה איתן|מגיני שלמה|מים קדושים|אורח מישור|"
    r"איי?לת השחר|נתיבות (?:הקו?דש|המשפט)|ברכת (?:אברהם|שמואל)|טל תורה|(?:ענף|עץ) יוסף|(?:עיון|עין) יעקב|"
    r"פרי (?:מגדים|חדש)|פני (?:יהושע|משה)|מנחת חי?נוך|צפנת פענח|אבני (?:נזר|מי?לואים)|קצות החו?שן|חזון איש|"
    r"דברי (?:יחזקאל|מלכיאל)|אמרי משה|זכר יצחק|שב שמעתתא|עמודי (?:אש|אור)|טורי אבן|גליון הש\"ס|שיטה מקובצת|"
    r"נחל יצחק|ים של שלמה|שלמי נדרים|פתחי נדה|דבר שאול|מכתם|מאירי|ראשונים|אחרונים|מפרשים|(?:רב|רבינו) אלפס|"
    r"(?:רבינו|רבנו|ר'|רב) (?:יונה|חננאל|גרשום|תם|ירוחם|ניסים|ניסים גאון|האי|האי גאון)|(?:אבן|ר\"י) מי?גא?ש|הלכותיו|"
    r"כפות תמרים|פורת יוסף|חמדת שלמה|ראשית בכורים|תורת גיטין|אשר לשלמה|גבורת ארי|בן יהוידע|עצמות יוסף|"
    r"מנחת אברהם|זבח תודה|קרבן העדה|חתם סופר|ה\"ה|הה\"מ|עתוס'|קונ'|קונטרס)$")
# "ועי' X (שבת ז. ח.)": whatever X is, the reader is sent to it, not to the Gemara.
_PA_BAVLI_LOOK_RE = re.compile(r"ו?(?:עיין|עי'|ע'|עיי'|ראה|ע\"ע|יעוי'|יעויין|כ\"כ|מש\"כ|כמש\"כ|הביא|הביאו|ציין|תמה)")
_PA_BAVLI_TALMUDIC_RE = re.compile(
    r"ו?[שדכמבל]{0,2}ה?(?:גמרא|גמ'|ג'|ש\"ס|סוגי.*|תלמוד.*|משנה|מתני.*|ברייתא|אמ(?:ר|רו|רינן|רי'|רם)|תנ.*|איתא|אי'|"
    r"שם|התם|הכא|לקמן|לעיל|להלן|מקומות|מקום|דוכת.*|פלוגת.*|מחלוקת|חז\"ל|רז\"ל|חכמים|רבותינו|רבנן|פרקין|"
    r"מה|זה|הא|הך|היא|ההיא|מ\"ש|מאי|ד?כתיב|פירש\"י|לשון|דעת|ענין|מימרא|אגדה|אגדת|כ\"ז|מס'|מסכת|ר'|רב|רבא|אביי|רבי|אשי|בן|בר)")


@functools.lru_cache(maxsize=2)
def _pa_bavli_names(books):
    """(regex of a printed tractate at the head of an address, alias -> title, title -> aliases)."""
    _, lookup, alias_map = _paren_daf_pattern(books)
    titles = {title for title, _ in books}
    lookup = {**{a: t for a, t in _PA_BAVLI_ALIASES.items() if t in titles}, **lookup}
    names = '|'.join(re.escape(n).replace(r'\ ', '[ -]+') for n in sorted(lookup, key=len, reverse=True))
    return re.compile(
        rf"(?:ו?[בדמל]?(?:מסכתא?|מס')[ ]+)?(?:(?P<edge>{_PA_BAVLI_EDGE})[ ]+)?(?:ו?[בדמל]?(?:מסכתא?|מס')[ ]+)?"
        rf"ו?[בדמלכ]?(?P<name>{names})(?![א-ת\"'])[ ,]*(?:(?P<after>סוף|ריש)[ ]+)?"), lookup, alias_map


def _pa_bavli_number(num):
    """The daf a printed numeral gives, or None ("יו"ד" is 10; "כל", "הוא", "ה"ב" are no numerals)."""
    letters = re.sub(r'[^א-ת]', '', num)
    letters = 'י' if letters == 'יוד' else letters
    value = _numeral(letters) if _is_canonical_numeral(letters) else None
    return value if value is not None and value >= 2 else None


def _pa_bavli_side(match):
    if match['dot']:
        return 'א' if match['dot'] == '.' else 'ב'
    return match['ayin'] or match['naked']


def _pa_bavli_strength(match):
    return 'marked' if match['page'] or match['dot'] or match['ayin'] else 'naked' if match['naked'] else 'bare'


def _pa_bavli_pages(bracket, pos):
    """(end, (daf, side), (last daf, last side) or None, strength) of every page or range read at ``pos``.

    A range is printed with a dash ("ל:-לא.", "לא-לב") or as two amudim that follow each other
    with nothing between them ("ע"ג ע"ב ע"ד ע"א").
    """
    text, close = bracket.text, bracket.close
    fused = _PA_BAVLI_FUSED_RE.match(text, pos, close)
    if fused and not _is_canonical_numeral(fused['num'] + fused['amud']) and _pa_bavli_number(fused['num']):
        yield fused.end(), (_pa_bavli_number(fused['num']), fused['amud']), None, 'marked'
    for regex in (_PA_BAVLI_FROM_RE, _PA_BAVLI_FROM_ABBREVIATED_RE):
        first = regex.match(text, pos, close)
        daf = _pa_bavli_number(first['num']) if first else None
        if daf is None:
            continue
        side, strength = _pa_bavli_side(first), _pa_bavli_strength(first)
        yield first.end(), (daf, side), None, strength
        if side == 'א':
            both = _PA_BAVLI_BOTH_RE.match(text, first.end(), close)
            if both and (both[0].strip() != ':' or first['dot']):
                yield both.end(), (daf, None), None, strength
        last = _PA_BAVLI_TO_RE.match(text, first.end(), close)
        end_daf = _pa_bavli_number(last['num']) if last else None
        if end_daf is None or bool(side) != bool(_pa_bavli_side(last)):
            continue
        end_side = _pa_bavli_side(last)
        start_at, end_at = 2 * daf + (side == 'ב'), 2 * end_daf + (end_side == 'ב' or end_side is None)
        if start_at < end_at <= start_at + 20 and (last['dash'].strip() or end_at == start_at + 1 and side):
            yield last.end(), (daf, side), (end_daf, end_side), strength


def _pa_bavli(bracket, pos, prev):
    try:
        names, lookup, _ = _pa_bavli_names(_fused_daf_books())
    except ModuleNotFoundError:  # unit tests that run without Sefaria's library
        return
    text, close = bracket.text, bracket.close
    name = names.match(text, pos, close)
    title, starts = None, []
    if name is not None:
        title = lookup.get(re.sub(r'[ -]+', ' ', name['name']))
        edge = name['edge'] or name['after']
        starts.append((name.end(), edge and ('first' if re.search('ריש|תח', edge) else 'last')))
        chapter = _PA_BAVLI_INNER_CHAPTER_RE.match(text, name.end(), close)
        if chapter is not None:
            starts.append((chapter.end(), chapter['phrase']))
    elif prev is not None and prev[0] == 'bavli':
        # "(ברכות ה ע"א, ו ע"ב)", "(... ושם ז.)": the tractate of the address before.
        title = prev[1]
        again = re.compile(r"ו?שם[ ,]+|ו(?=[א-ת])").match(text, pos, close)
        starts += [(pos, None)] + ([(again.end(), None)] if again else [])
    if title is None:
        return
    readings = collections.defaultdict(list)
    for start, chapter in starts:
        for end, first, last, strength in _pa_bavli_pages(bracket, start):
            if strength == 'bare' and (name is None or chapter):
                continue  # "(ברכות ה ע"א, ו)": a page, or a note's number
            if name is None and first[0] < prev[2] and (first[0] == 2 or not prev[3]):
                continue  # "(ב"מ קיג, א. ב.)", "(סנהדרין ק', ד.)": still the page before
            readings[end].append((first, last, strength, chapter))
    for end, found in readings.items():
        first, last, strength, chapter = found[0]
        key = ('bavli', title, *(last or first))
        yield end, key, functools.partial(_pa_bavli_resolve, bracket, pos, end, title, tuple(found))
        if strength != 'bare':
            # "(מכות י, א ד"ה מאי)": a comment's own place, for the writer named before the bracket.
            caption = re.compile(r"[ ,]*ב?ד\"ה[ ]").match(text, end, close)
            if caption is not None:
                last_letter = close - len(text[end:close]) + len(text[end:close].rstrip())
                yield last_letter, key, functools.partial(
                    _pa_bavli_resolve, bracket, pos, end, title, tuple(found), caption=True)


def _pa_bavli_ref(bracket, title, first, last):
    """The amud, the whole daf or the range, every end of it in the tractate."""
    ref = _fused_daf_ref(title, *first, bracket.ref_factory)
    if ref is None or last is None:
        return ref
    if _fused_daf_ref(title, *last, bracket.ref_factory) is None:
        return None
    side = {'א': 'a', 'ב': 'b', None: ''}
    return bracket.ref(f"{title} {first[0]}{side[first[1]]}-{last[0]}{side[last[1]]}")


def _pa_bavli_owner(bracket, strength):
    """_pa_owner, but the Mishnah printed in the Gemara owns no page: "שנינו במשנה (מכות ה:)"."""
    owner = _pa_owner(bracket)
    if owner is None or strength != 'marked' or not _PA_GENRE_RES[2][1].fullmatch(owner[1]):
        return owner
    words = bracket.lead_words
    for i in range(len(words) - 1, -1, -1):
        if not _PA_GENRE_RES[2][1].fullmatch(words[i]) and (
                _paren_daf_owned_word(words[i]) or _paren_daf_author_title(words, i)):
            return len(words) - 1 - i, words[i]
    return None


_PA_BAVLI_DOTTED_PAIR_RE = re.compile(r"(?<![א-ת\"'])([א-ת]{1,2})\. ([א-ת]{1,2})\.(?![א-ת\"'])")


def _pa_bavli_chapter_and_law(bracket, start, end):
    """Whether the page is one of "(שבת יט. כג.)", as some books print chapter and halakhah.

    "וכן בהלכותיו (שבת יב. ח.)" is Mishneh Torah: only a number too high for a chapter, or the
    Talmud named before the bracket, shows two pages.
    """
    for pair in _PA_BAVLI_DOTTED_PAIR_RE.finditer(bracket.text, bracket.open, bracket.close):
        if start < pair.end() and pair.start() < end and _numeral(pair[1]) <= 30:
            words = bracket.lead_words[-5:]
            return not any(_PA_GENRE_RES[3][1].fullmatch(word) or _PA_BAVLI_LOCATOR_RE.fullmatch(word)
                           for word in words)
    return False


# "3. דף על הדף (עירובין דף יג:) - "בקובץ..."": a numbered item is the book it quotes from.
_PA_BAVLI_ITEM_RE = re.compile(r"(?:^|[ .:])(?:\d{1,3}|[א-ת]{1,2})[.)][ ]+(?P<words>[^.,:;()\[\]]{2,40})$")


# "ה<b>עצמות יוסף</b> (קידושין סא.)": a prefix left outside the bold marks the name of a writer or a book.
_PA_BAVLI_BOLD_NAME_RE = re.compile(
    r"(?<![א-ת])[ודכשמבלה]{1,3}<b>(?P<words>[^<>]{2,40})</b>[\s:]*(?:<small>\s*)?$")


def _pa_bavli_sent_to_a_book(bracket, ref):
    """Whether the words before the bracket are one more work of a list, or what "ועי'" sends to.

    "ועי' X (שבת ז.)", "פרי אדר (פסחים אות ל"ג), מנחת כהן (פסחים דף ו.)", "וכ"כ המהר"ם חלאוה,
    ורבי דוד בונפיד (פסחים קז.)": at most three words, none of the Talmud and no chapter of it.
    """
    words = bracket.lead_words
    bold = _PA_BAVLI_BOLD_NAME_RE.search(bracket.content[max(0, bracket.raw_open - 80):bracket.raw_open])
    if bold and not any(_PA_BAVLI_TALMUDIC_RE.fullmatch(word) for word in bold['words'].split()):
        return True
    if re.match(r"[)\]][ ]*-[ ]", bracket.text[bracket.close:bracket.close + 4]):
        item = _PA_BAVLI_ITEM_RE.search(bracket.text[max(0, bracket.open - 50):bracket.open].rstrip())
        if item and not any(_PA_BAVLI_TALMUDIC_RE.fullmatch(word) for word in item['words'].split()):
            return True
    at = next((i for i in range(len(words) - 1, -1, -1) if _PA_BAVLI_LOOK_RE.fullmatch(words[i])), None)
    enough = 2
    if at is None:
        if bracket.boundary != 'comma':
            return False
        before = bracket.text[max(0, bracket.open - 120):bracket.open].rpartition(',')[0].rstrip()
        listed = before[-1:] in (')', ']')
        if not listed and not any(_PA_BAVLI_LOOK_RE.fullmatch(word)
                                  for word in re.split(r'[.:;()\[\]]', before)[-1].split()):
            return False
        at, enough = -1, 1  # a statement of the list's own is cited too: any word of the page keeps it
    named = [word for word in words[at + 1:] if word not in ('עוד', 'היטב', 'גם', 'נמי')]
    if len(named) == 3 and re.fullmatch(r"ו?(?:ר'|רב|רבי)", named[0]):
        named = named[1:]  # a name and a surname, "רבי דוד בונפיד": no sage of the Talmud
    return (0 < len(named) <= 3 and not any(
        _PA_BAVLI_TALMUDIC_RE.fullmatch(word) or _PA_BAVLI_LOCATOR_RE.fullmatch(word)
        or _PAREN_DAF_EDGE_RE.fullmatch(word) for word in named)
        and not any(_phrase_name_chapters(named[i:], ref, prefixed=True) for i in range(len(named)))
        and _pa_bavli_quoted(bracket, ref) < enough)


def _pa_bavli_resolve(bracket, start, end, title, readings, caption=False):
    refs = {}
    for first, last, strength, chapter in readings:
        ref = _pa_bavli_ref(bracket, title, first, last)
        if ref is not None:
            refs.setdefault(ref.normal(), (ref, first, last, strength, chapter))
    if not refs:
        return None
    chosen = next(iter(refs.values()))
    address = bracket.text[start:end]
    if re.fullmatch(r"[^ ]{0,2}(?:ע\"ז|עכו\"ם) (?:ע\"[אב]|[אב]')", address):
        return None  # "בחולין (ע"ז א')": daf 77 of the tractate before the bracket
    if len(refs) > 1:
        # "(חולין ד' ע"א)" is 4a or 71, "(ד' ב')" 4b or 2.
        proven = [reading for reading in refs.values() if _pa_bavli_quoted(bracket, reading[0]) == 2]
        if len(proven) != 1:
            return None
        chosen = proven[0]
    ref, first, last, strength, chapter = chosen
    owner = _pa_bavli_owner(bracket, strength)
    if owner is not None:
        # "הקה"י (יומא טז)": a book's own section, not a daf.
        return None if strength == 'bare' else _pa_owned_ref(bracket, owner, ref)
    if _pa_bavli_chapter_and_law(bracket, start, end):
        return None
    if _PA_BAVLI_BOOK_RE.search(' '.join(bracket.lead_words)) or _pa_bavli_sent_to_a_book(bracket, ref):
        return None
    fits = not caption and _pa_bavli_is_the_gemara(bracket, title, ref, strength)
    if not fits:
        return None
    if chapter and not _pa_bavli_inner_chapter(title, ref, chapter):
        return None
    # "בפרק במה מדליקין (שבת כ"ב)": the chapter holds the page, so 22 is no chapter.
    if strength != 'marked' and fits != 'chapter' and not _pa_bavli_is_a_page(bracket, start, title, first, strength, ref, address):
        return None
    if last is None:
        home = next((whole for whole, _ in _book_chapters(title) if whole.overlaps(ref)), None)
        if paren_daf_misnumbered(bracket.content, bracket.raw_close + 1, ref, home, bracket.ref_factory):
            return None  # the quotation is elsewhere in the chapter: a misnumbered page
    return ref


def _pa_bavli_quoted(bracket, ref):
    """2: the words quoted after or before the bracket prove ``ref``; 1: it holds a run of them; 0: none."""
    after = quote_evidence(quote_after_citation(bracket.content, bracket.raw_close + 1), ref)
    before = quote_evidence(quote_before_citation(bracket.content, bracket.raw_open), ref, anchored="free")
    return 2 if after.proves or before.proves else 1 if max(after.score, before.score) > 1 else 0


def _pa_bavli_is_a_page(bracket, start, title, first, strength, ref, address):
    """Whether "ה, א" / "לא" after a tractate is its page and not a chapter (see the head of the section)."""
    daf, side = first
    if strength == 'bare' and re.search(r'(?:פ"[א-ט]|ע"[אב])$', address):
        return False  # "(ברכות פ"ג)" is chapter 3; "(שבת ע"ב)" may be an amud
    source = bracket.source_title
    foreign = bool(_PAREN_DAF_MISHNAH_SOURCE_RE.search(source) or _PA_BAVLI_RAMBAM_SOURCE_RE.search(source)
                   or _pa_genre(bracket, 8) == 'mishnah')
    chapter_like = daf <= len(_book_chapters(title)) or 'פ"' in address
    if not chapter_like and not foreign:
        return True
    quoted = _pa_bavli_quoted(bracket, ref)
    if quoted == 2:
        return True
    gemara = (_pa_genre(bracket, 2) == 'bavli'
              or _PA_BAVLI_GEMARA_RE.search(bracket.text[bracket.open:start]) is not None)
    if foreign or strength == 'bare':
        return not foreign and (gemara or _pa_bavli_bare_pages_around(bracket))
    units = [bracket.ref(f"{work} {title} {daf}:{1 if side == 'א' else 2}") for work in ('Mishnah', 'Jerusalem Talmud')]
    return not any(unit is not None and _pa_bavli_quoted(bracket, unit) > quoted for unit in units)


def _pa_bavli_bare_pages_around(bracket):
    """Whether the bracket or one near it prints a bare page that no chapter can be.

    "(שבת לז ברכות מ)": a line that writes "ברכות מ" for a page writes "ברכות ו" for one too.
    """
    names, lookup, _ = _pa_bavli_names(_fused_daf_books())
    text = bracket.text
    left, right = max(0, bracket.open - 400), min(len(text), bracket.close + 400)
    for name in names.finditer(text, left, right):
        if text[max(0, name.start() - 1)] not in '([ ':
            continue
        page = _PA_BAVLI_FROM_RE.match(text, name.end(), right)
        if page is None or _pa_bavli_strength(page) != 'bare' or page.end() >= right:
            continue
        title = lookup.get(re.sub(r'[ -]+', ' ', name['name']))
        daf = _pa_bavli_number(page['num'])
        if (daf is not None and daf > len(_book_chapters(title)) and text[page.end()] in ')] ,;.'
                and re.search(r'[(\[][^()\[\]]*$', text[max(left, name.start() - 80):name.start() + 1])
                and _fused_daf_ref(title, daf, None, bracket.ref_factory) is not None):
            return True
    return False


def _pa_bavli_inner_chapter(title, ref, chapter):
    """Whether "שבת פ"ב דף כא:" / "ריש ברכות ב." names a chapter that holds the page."""
    chapters = _book_chapters(title)
    if chapter in ('first', 'last'):
        return not chapters or chapters[0 if chapter == 'first' else -1][0].overlaps(ref)
    # With its preposition a bare "פ"ב" is read as a chapter, not as an acronym.
    return bool(chapter_phrase_chapters(chapter if chapter[0] in 'בד' else 'ב' + chapter, ref))


def _pa_bavli_is_the_gemara(bracket, title, ref, strength):
    """Whether nothing around the bracket gives its page to another work or place.

    The writer before it is _pa_owner's; here: the source's own paging, a genre with its
    own pages, a caption or a writer after the bracket, a chapter or tractate before it
    that is not the page's.
    """
    source = bracket.source_title
    categories = list(getattr(getattr(bracket.source_ref, 'index', None), 'categories', None) or ())
    gemara = (_PAREN_DAF_BAVLI_MARK_RE.search(' '.join(bracket.lead_words))
              or 'בבלי' in bracket.text[bracket.open:bracket.close])
    if _PAREN_DAF_RIF_SOURCE_RE.search(source):
        return False
    if (_PAREN_DAF_YERUSHALMI_SOURCE_RE.search(source) or 'Yerushalmi' in categories) and not gemara:
        return False  # its pages may be the Yerushalmi's
    if _pa_genre(bracket) in ('yerushalmi', 'tosefta', 'midrash', 'zohar'):
        return False
    after = bracket.raw_close + 1
    if (_fused_daf_owned_after(bracket.content, after) or _paren_daf_owned_after(bracket.content, after)
            or _PA_BAVLI_RIF_AFTER_RE.match(bracket.text, bracket.close)):
        return False
    return _pa_bavli_lead_fits(bracket, title, ref)


_PA_BAVLI_LOCATOR_RE = re.compile(
    r"ו?[כשד]?[דבמל]?(?:פרק|פירקא|פ'|פר'|[רס]\"פ|[רס]?פ\"(?:ק|[א-ט]|י[א-ט]?|ט[וז]|כ[א-ט]?|ל)|[רס]?פ'[א-ת])")


def _pa_bavli_lead_fits(bracket, title, ref):
    """Whether a chapter or a tractate named right before the bracket is the page's own.

    "בפרק עשרה יוחסין (יבמות עה:)", "דבהמוכר בית (ב"ב דף ל.)", "בריש שבועות (קידושין ד.)":
    one of the two is wrong, and nothing shows which.
    """
    if bracket.text[bracket.open - 1:bracket.open] in ('(', '['):
        return False  # "((קידושין עה:))": the words before belong to the outer bracket
    words = bracket.lead_words
    if not words:
        return True
    _, lookup, alias_map = _pa_bavli_names(_fused_daf_books())
    own = alias_map.get(title, frozenset())
    others = alias_map[''] - own
    at = next((i for i in range(len(words) - 1, -1, -1) if _PA_BAVLI_LOCATOR_RE.fullmatch(words[i])
               or _PAREN_DAF_EDGE_RE.fullmatch(words[i])), None)
    if at is None:
        last = words[-1]
        if _paren_daf_other_tractate(last, others) and (
                len(words) > 1 and re.fullmatch(r"ו?[בדמל]?(?:מסכתא?|מס')", words[-2])
                or not any(lookup.get(stem) in _PAREN_DAF_COMMON_TITLES for stem in _phrase_unprefixed(last))):
            return False  # "במסכת שבת (ברכות ה.)"; "בשבת (ברכות ה.)" may be the day
        for size in range(min(4, len(words)), 0, -1):
            tail = words[-size:]
            if not re.match(r'ו?ד?[במ]', tail[0]):
                continue
            named = _phrase_name_chapters(tail, ref, prefixed=True)
            if named:
                return any(whole.overlaps(ref) for whole in named) and _pa_bavli_after_chapter(bracket, ref)
        if len(words) > 1 and last.startswith('ד') and any(
                stem in _PHRASE_GENRES for stem in _phrase_unprefixed(words[-2], _PHRASE_GENRE_PREFIXES)):
            return _pa_bavli_after_chapter(bracket, ref)  # "מתני' דהאומר (קידושין סו:)": a chapter's first word
        return True
    phrase = words[at:]
    while len(phrase) > 1 and _PA_GENRE_RES[3][1].fullmatch(phrase[-1]):
        phrase = phrase[:-1]  # "בפ"ק בגמ' [ב"ק ה' ע"ב]"
    if at and _paren_daf_other_tractate(words[at - 1], others):
        return False
    if _PAREN_DAF_EDGE_RE.fullmatch(phrase[0]):
        rest = phrase[1:]
        if not rest:
            return True
        size = _phrase_tractate_words(rest, own, _PHRASE_WORD_PREFIXES)
        if size:
            return (_pa_bavli_inner_chapter(title, ref, 'first' if re.search('ריש|ראש|תח', phrase[0]) else 'last')
                    or len(rest) > size + 1)
        if _phrase_tractate_words(rest, others, _PHRASE_WORD_PREFIXES):
            return False
        named = _phrase_name_chapters(rest[:4], ref, prefixed=False)
        return not named or any(whole.overlaps(ref) for whole in named)
    known = [(size, chapter_phrase_chapters(' '.join(phrase[:size]), ref)) for size in range(min(len(phrase), 6), 0, -1)]
    named = next((size for size, chapters in known if chapters), None)
    if named is None and (known[0][1] is None or len(phrase) > 6):
        return False
    # Two words or more after a chapter that holds the page are the words quoted from it; one word
    # may be the rest of another chapter's name.
    if named is not None and len(phrase) - named == 1 or not _pa_bavli_after_chapter(bracket, ref):
        return False
    return 'chapter' if named is not None else True


def _pa_bavli_after_chapter(bracket, ref):
    """A chapter before the bracket is one more printed word to misread: the model must have seen
    a citation there, and the bracket hold nothing but the address, on the chapter's own line."""
    if re.search(r"ועוד|וכו'", bracket.text[bracket.open:bracket.close]):
        return False
    if re.search(r'\n\s*$', bracket.content[:bracket.raw_open]):
        return False
    lead = max(0, bracket.raw_open - 40)
    return bracket.tagged is None or any(
        left <= bracket.raw_close and right > lead for left, right in bracket.tagged)
# == end PA family: bavli ==

# == PA family: tanakh ==
# == end PA family: tanakh ==

# == PA family: mishnah, yerushalmi, tosefta ==
# Three works share the tractates' names and the chapter-and-unit form. What tells them
# apart, in this order: the work printed in the bracket ("(תוספתא סוטה פ"ז ה"ב)"), the work
# named before it ("ובירושלמי [פאה פ"א ה"א]"), the letter of the unit. "מ"ה" is a mishnah;
# "ה"ה" a halakhah, never the Mishnah's, and without a name as likely Rambam's ("(שבת פ"ב
# ה"ג)"). Two bare numbers of a tractate with a Gemara may be a daf ("(ברכות ה, א)"). What
# stays open is linked only when the words quoted at the bracket are in the address itself.
#
# Printed numbers were checked against the words quoted beside them, over the whole library:
# - Yerushalmi: the printed halakhah holds the quotation in 94 of 100.
# - Tosefta: writers number it as the Vilna edition does (12 to 1 against Lieberman's where
#   the two differ), but one unit in six is off: a unit needs its quotation, the chapter not.
# - Avot: editions divide its chapters differently from _PA_MISHNAH_AVOT_SHARED on.
#
# Key: ('mishnah', printed work or '', tractate, chapter, unit or None, unit letter or '').
_PA_MISHNAH_TRACTATES = {
    'Berakhot': "ברכות|ברכו'", 'Peah': 'פאה|פיאה', 'Demai': 'דמאי', 'Kilayim': "כלאים|כלאי'",
    'Sheviit': "שביעית|שביעי'", 'Terumot': "תרומות|תרומו'", 'Maasrot': 'מעשרות',
    'Maaser Sheni': 'מעשר שני|מע"ש|מעש"ש', 'Challah': 'חלה', 'Orlah': 'ערלה', 'Bikkurim': 'ביכורים|בכורים',
    'Shabbat': 'שבת', 'Eruvin': "עירובין|ערובין|עירובי'", 'Pesachim': "פסחים|פסחי'", 'Shekalim': 'שקלים',
    'Yoma': 'יומא', 'Sukkah': 'סוכה', 'Beitzah': 'ביצה', 'Rosh Hashanah': 'ראש השנה|ר"ה',
    'Taanit': 'תענית|תעניות', 'Megillah': 'מגילה', 'Moed Katan': 'מועד קטן|מו"ק', 'Chagigah': 'חגיגה',
    'Yevamot': "יבמות|יבמו'", 'Ketubot': "כתובות|כתובו'", 'Nedarim': "נדרים|נדרי'", 'Nazir': 'נזיר',
    'Sotah': 'סוטה', 'Gittin': 'גיטין|גטין', 'Kiddushin': 'קידושין|קדושין',
    'Bava Kamma': 'בבא קמא|ב"ק', 'Bava Metzia': 'בבא מציעא|ב"מ', 'Bava Batra': 'בבא בתרא|ב"ב',
    'Sanhedrin': "סנהדרין|סנהד'|סנה'", 'Makkot': 'מכות', 'Shevuot': "שבועות|שבועו'",
    'Eduyot': "עדיות|עדויות|עדיו'", 'Avodah Zarah': 'עבודה זרה|ע"ז', 'Avot': 'פרקי אבות|אבות',
    'Horayot': "הוריות|הוריו'", 'Zevachim': 'זבחים', 'Menachot': 'מנחות', 'Chullin': 'חולין',
    'Bekhorot': 'בכורות', 'Arakhin': 'ערכין', 'Temurah': 'תמורה', 'Keritot': "כריתות|כריתו'",
    'Meilah': 'מעילה', 'Tamid': 'תמיד', 'Middot': 'מדות|מידות', 'Kinnim': 'קינים|קנים', 'Kelim': 'כלים',
    'Oholot': "אהלות|אהילות|אוהלות|אהלו'", 'Negaim': "נגעים|נגעי'", 'Parah': 'פרה', 'Tahorot': "טהרות|טהרו'",
    'Mikvaot': "מקואות|מקוואות|מקואו'", 'Niddah': 'נדה|נידה', 'Makhshirin': 'מכשירין|מכשירים', 'Zavim': 'זבים',
    'Tevul Yom': 'טבול יום|טבו"י', 'Yadayim': 'ידים|ידיים', 'Oktzin': 'עוקצין|עוקצים|עקצין',
    # The Tosefta alone divides Kelim into three.
    'Kelim Kamma': 'כלים בבא קמא|כלים קמא|כלים ב"ק', 'Kelim Metzia': 'כלים בבא מציעא|כלים מציעא|כלים ב"מ',
    'Kelim Batra': 'כלים בבא בתרא|כלים בתרא|כלים ב"ב'}
_PA_MISHNAH_LOOKUP = {name: title for title, names in _PA_MISHNAH_TRACTATES.items() for name in names.split('|')}
# No Gemara that an address could mean: neither daf nor halakhah. (Tamid's dapim start at 25.)
_PA_MISHNAH_ALONE = frozenset({'Eduyot', 'Avot', 'Tamid', 'Middot', 'Kinnim', 'Kelim', 'Oholot', 'Negaim', 'Parah',
                               'Tahorot', 'Mikvaot', 'Makhshirin', 'Zavim', 'Tevul Yom', 'Yadayim', 'Oktzin'})
# A Yerushalmi and no daf of its own; Shekalim is printed with the Bavli, by dapim.
_PA_MISHNAH_ZERAIM = frozenset({'Peah', 'Demai', 'Kilayim', 'Sheviit', 'Terumot', 'Maasrot', 'Maaser Sheni',
                                'Challah', 'Orlah', 'Bikkurim'})
_PA_MISHNAH_AVOT_SHARED = {1: 16, 2: 4, 3: 4, 4: 4, 5: 7, 6: 1}
_PA_MISHNAH_NUM = r"(?:[א-ת]{1,2}\"[א-ת]|[א-ת]{1,3})(?![א-ת\"])'?"
_PA_MISHNAH_CHAPTER_RE = re.compile(
    r"(?:[רס](?=פ\"))?(?:(?P<first>פ\"ק|פרק קמא)(?![א-ת\"'])|(?:פ\"(?=[א-ת]{1,2}(?![א-ת\"]))|פ(?=[א-ת]{1,2}\"[א-ת])|פ'[ ]*|פרק[ ]+)"
    rf"(?P<num>{_PA_MISHNAH_NUM}))")
_PA_MISHNAH_PLAIN_RE = re.compile(rf"(?P<num>{_PA_MISHNAH_NUM})")
_PA_MISHNAH_UNIT_RE = re.compile(
    r"(?:(?P<mishnah>מ\"(?=[א-ת]{1,2}(?![א-ת\"]))|מ(?=[א-ת]{1,2}\"[א-ת])|מ'[ ]*|משנה[ ]+)"
    r"|(?P<halakhah>הל\"(?=[א-ת](?![א-ת\"]))|ה\"(?=[א-ת]{1,2}(?![א-ת\"]))|ה(?=[א-ת]{1,2}\"[א-ת])|ה'[ ]*"
    rf"|הלכה[ ]+|הל'[ ]*))(?P<num>{_PA_MISHNAH_NUM})")
_PA_MISHNAH_RANGE_RE = re.compile(rf"[ ]*-[ ]*(?P<mark>מ\"|ה\"|מ'[ ]*|ה'[ ]*)?(?P<num>{_PA_MISHNAH_NUM})")
_PA_MISHNAH_GAP_RE = re.compile(r"[ ]*[,.:]?[ ]*")
_PA_MISHNAH_NAME = (r"(?:מסכת[ ]+|מס'[ ]*)?(?P<name>" + '|'.join(
    re.escape(name).replace(r'\ ', '[ -]+') for name in sorted(_PA_MISHNAH_LOOKUP, key=len, reverse=True))
    + r")(?![א-ת\"'])")
_PA_MISHNAH_NAME_RE = re.compile(
    r"(?P<and>ו)?ב?(?:(?P<yerushalmi>(?:תלמוד[ ]+)?ירושלמי|ירוש'|ירושל')|(?P<tosefta>תוספתא)|(?P<mishnah>משנה|מתני'))?"
    r"(?(yerushalmi)[ ,]+|(?(tosefta)[ ,]+|(?(mishnah)[ ,]+)))ו?[בד]?" + _PA_MISHNAH_NAME + r"[ ,.:]+")
_PA_MISHNAH_OF_RE = re.compile(r"[ ]+[בד]" + _PA_MISHNAH_NAME)
_PA_MISHNAH_SAME_RE = re.compile(r"(?P<and>ו)?(?:שם[ ,]+)?")
# The works as a word before the bracket names them.
_PA_MISHNAH_WORKS = (
    ('yerushalmi', re.compile(r"ו?[שדכמ]?[בהלמד]?ה?(?:ירושלמי|ירושלמית|ירושלמ'|ירושל'|ירוש'|ירו')")),
    ('tosefta', re.compile(r"ו?[שדכמ]?[בהלמד]?ה?(?:תוספתא|תוספת'|תוס'תא)")),
    ('mishnah', re.compile(r"ו?[שדכמ]?[בהלמד]?ה?(?:משנה|משנת|משניות|מתני'|מתניתין|משנתנו|משנתינו)"
                           r"|ו?[שדכ]{0,2}(?:תנן|תנינן|שנינו)")),
    ('baraita', re.compile(r"ו?[שדכמ]{0,2}[בה]?(?:תניא|תני|ברייתא|ברייתות|ת\"ר)")),
    ('gemara', re.compile(r"ו?[שדכמ]?[בהלמד]?ה?(?:גמרא|גמ'|ש\"ס|בבלי|תלמוד|תלמודא|סוגיא|סוגיין)")),
)
# "פירוש המשנה", "כסף משנה", "על הירושלמי": a book on the work, not the work.
_PA_MISHNAH_BOOK_LEADS = _MISHNAH_BOOK_LEADS | frozenset({'על', 'פירוש', 'בפירוש', "פי'", "בפי'",
                                                         'פני', 'נועם', 'שערי', 'גליון', 'חידושי'})
_PA_MISHNAH_BOOK_LEAD_RE = re.compile(r"ו?[שדכ]?[בל]?(?:נועם|שערי|גליון|גליוני|חידושי|חי'|ביאורי|הגהות)")
_PA_MISHNAH_BOOK_TAILS = frozenset({'אחרונה', 'ראשונה', 'ברורה', 'למלך', 'תורה', 'הלכה', 'שכיר', 'כסף', 'לחם'})
# Commentaries on these works that are named by plain words.
_PA_MISHNAH_COMMENTARY_RE = re.compile(
    r"(?<![א-ת])[ובהדלמכש]{0,3}(?:תפארת ישראל|מלאכת שלמה|תורת זרעים|חזון איש|חזון יחזקאל|חסדי דוד|שושנים לדוד"
    r"|אליהו רבא|דרך חיים|מגן אבות|מדרש שמואל|נחלת אבות|רוח חיים|פני משה|קרבן העדה|מראה הפנים|שיירי קרבן|שירי קרבן"
    r"|ציון ירושלים|עמודי ירושלים|גליוני הש\"ס|גליון הש\"ס|שנות אליהו|עזרת כהנים|חזון נחום|תוספות יום טוב"
    r"|תוספות אנשי שם|סדרי טהרות|ק\"ע|קה\"ע|ש\"ק|שי\"ק|פנ\"מ|פ\"מ|מה\"פ|מרה\"פ|יעבץ|לחם שמים|מנחת ביכורים|מנחת בכורים|יכין|בועז|רע\"ב|ברטנורא|ברטנורה)"
    r"(?![א-ת])")

# "במסכת אבות (אבות ג, ה)", "בפרק חלק": the place itself, not a work's title.
_PA_MISHNAH_LOCATION_RE = re.compile(
    r"ו?[שדכ]?[בדמ]?(?:מסכת|מס'|פרק|פ'|סוף|ריש|סדר|" + '|'.join(
        sorted({re.escape(word) for name in _PA_MISHNAH_LOOKUP for word in name.split()})) + ')')

# Commentaries on Rambam: "אור שמח (מעשר שני ג, י)" is his Hilkhot Maaser Sheni.
_PA_MISHNAH_RAMBAM_RE = re.compile(
    r"(?<![א-ת])[ובהדלמכש]{0,3}(?:אור שמח|כסף משנה|כס\"מ|לחם משנה|לח\"מ|מגיד משנה|משנה למלך|מל\"מ|משנ\"ל|משנל\"מ|אבן האזל"
    r"|מרכבת המשנה|מנחת חינוך|דרך אמונה|שער המלך|שעה\"מ|מעשה רקח|הר המוריה|קרית ספר|יד החזקה|צפנת פענח)(?![א-ת\"])")
_PA_MISHNAH_HILKHOT_RE = re.compile(r"[ושדכבלמ]{0,3}(?:הלכות|הל'|הלכו'|ה\"ל)")
# Their acronyms, right before a bracket that prints the work: "תיו"ט (משנה, פרה ט, ה)".
_PA_MISHNAH_ACRONYM_RE = re.compile(
    r"[ובהדלמכש]{0,3}(?:תוי\"ט|תיו\"ט|תויו\"ט|תי\"ט|רע\"ב|ר\"ב|ר\"ש|רא\"ש|תפא\"י|תפ\"י|רש\"ש|רעק\"א|מל\"ש|פיהמ\"ש|פהמ\"ש|פיה\"מ|ח\"ד|חז\"י)")
# "וראה עוד מעדני ארץ (כלאים ב, א)": what one is told to see is a book, and the address is its own.
_PA_MISHNAH_SEE_RE = re.compile(r"ו?(?:עיין|עי'|ע'|עיי'|ראה|ראו|ע\"ע)")
_PA_MISHNAH_HERE_RE = re.compile(r"ו?(?:עוד|גם|כן|שם|היטב|לעיל|לקמן|להלן|כאן|בזה|מה|מש\"כ|מ\"ש)")
_PA_MISHNAH_YERUSHALMI_BOOK_RE = re.compile(r"(?<!תרגום )(?<!מדרש )ירושלמי")
# "אמרו חז"ל (אבות ב, ד)": the sages of the Mishnah, not a writer on it.
_PA_MISHNAH_SAGES_RE = re.compile(r"[ושדכבלמה]{0,3}(?:חז\"ל|חכז\"ל|רז\"ל|ארז\"ל|אחז\"ל|אמז\"ל|אמרז\"ל|אחכז\"ל)")
_PA_MISHNAH_SAID_RE = re.compile(r"[ושדכבלמה]{0,3}(?:אמרו|אמרם|מאמרם|חכמינו|רבותינו|חכמים|דרשו)")

_PA_MISHNAH_TITLED_RE = re.compile(r"<(?P<tag>[bu])>(?P<words>[^<>]{2,40})</(?P=tag)>[ ,]*(?:<small>[ ]*)?$")
# Words after which a bare tractate name is a tractate: "כמבואר ערלה (פ"ב מ"ז)", "בסדר תמיד [פ"ז מ"ג]".
_PA_MISHNAH_CITING_RE = re.compile(
    r"ו?[שדכ]?[בהלמא]?(?:מסכת'?|מסכתא|מסכ'|מס'|במס'|פרק|פ'|פרקי|פירקי|סוף|ריש|ראש|תחילת|תחלת|בסדר|דסדר|במם'|דמס|בהדיא|סתמא|של|גבי|אצל|שם|התם"
    r"|אמרינן|אמרי'|אמרו|איתא|אי'|אית'|מבואר|מפורש|משמע|תנן|תניא|תני|שנינו|עיין|עי'|ע'|עיי'|יעוי'|יעי'|עין|ראה|כגון)")


def _pa_mishnah_number(token):
    letters = re.sub(r'[^א-ת]', '', token)
    return _numeral(letters) if _is_canonical_numeral(letters) else None


def _pa_mishnah_unit(text, pos, close, *, plain=True):
    """Every (end, unit, letter, last unit of a range) printed at ``pos``."""
    unit = _PA_MISHNAH_UNIT_RE.match(text, pos, close)
    letter = '' if unit is None else 'מ' if unit['mishnah'] else 'ה'
    if unit is None and plain:
        unit = _PA_MISHNAH_PLAIN_RE.match(text, pos, close)
    number = unit and _pa_mishnah_number(unit['num'])
    if not number or number > 60:  # "(ע"ז פ"ה ע"ב)": an amud, no unit
        return
    yield unit.end(), number, letter, None
    more = _PA_MISHNAH_RANGE_RE.match(text, unit.end(), close)
    last = more and _pa_mishnah_number(more['num'])
    if last and last > number and (not more['mark'] or more['mark'][0] == letter):
        yield more.end(), number, letter, last


def _pa_mishnah_address(text, pos, close, *, plain=True):
    """Every (end, chapter, chapter is marked, unit, letter, last unit, tractate) printed at ``pos``.

    The tractate is given only where it stands after the chapter ("פ"ב דבכורות מ"ג").
    """
    head = _PA_MISHNAH_CHAPTER_RE.match(text, pos, close)
    marked = head is not None
    if head is None and plain:
        head = _PA_MISHNAH_PLAIN_RE.match(text, pos, close)
    if head is None:
        return
    chapter = 1 if marked and head['first'] else _pa_mishnah_number(head['num'])
    if not chapter:
        return
    end, tractate = head.end(), None
    of = _PA_MISHNAH_OF_RE.match(text, end, close) if marked else None
    if of is not None:
        end, tractate = of.end(), _PA_MISHNAH_LOOKUP[re.sub(r'[ -]+', ' ', of['name'])]
    if marked:
        yield end, chapter, marked, None, '', None, tractate
    gap = _PA_MISHNAH_GAP_RE.match(text, end, close).end()
    # "פ"א מ"ב", "פי"אמ"ב" are printed; two bare numbers need something between them.
    for stop, unit, letter, last in _pa_mishnah_unit(text, gap, close, plain=gap > end):
        yield stop, chapter, marked, unit, letter, last, tractate


def _pa_mishnah_daf(address, chapter, marked, unit, letter):
    """(daf, side) that a tractate with a Gemara could mean by this address, or None.

    "(ברכות ו, א)"; "(זבחים פ"ה ב')" is daf 85b as well; "(עירובין פ' ב)", "(ב"ק ד' מ"א)".
    "משנה (גיטין פ"ז) גט שכתבו עברית" is daf 87: half of these chapters are dapim.
    """
    side = 'אב'[unit - 1] if unit in (1, 2) else None
    if marked:
        if not re.match(r"[רס]?פ(?!רק|\"ק)", address):
            return None
        if unit is None and chapter <= 2 and address.startswith("פ'"):
            return 80, 'אב'[chapter - 1]
        if chapter <= 9 and not letter and (side or unit is None):
            return 80 + chapter, side
        return None
    if address.startswith("ד'") and letter != 'ה':
        return (40 + unit if letter else unit), None
    return (chapter, side) if side and not letter else None


def _pa_mishnah_governor(bracket):
    """(work, owner) of the bracket: the nearest of a work named before it and a writer (_pa_owner)."""
    head = re.search(r"(?P<word>[א-ת]+'?)[ .:,\d]*$", bracket.text[max(0, bracket.open - 30):bracket.open])
    words = bracket.lead_words or ([head['word']] if head else [])
    owner = _pa_owner(bracket)
    if (_PA_MISHNAH_RAMBAM_RE.search(' '.join(words))
            or any(_PA_MISHNAH_HILKHOT_RE.fullmatch(word) for word in words[-3:])
            or words and words[-1].endswith("ה'")):  # "במל"מ ה' ביכורים (פ"ב ה"ט)"
        return 'rambam', None
    if _PA_MISHNAH_COMMENTARY_RE.search(' '.join(words)):
        return None, owner or (0, words[-1])
    if owner is not None:
        said = words[:len(words) - owner[0]]
        if said and (_PA_MISHNAH_SAGES_RE.fullmatch(said[-1]) or said[-1] == 'ז"ל' and len(said) > 1
                     and _PA_MISHNAH_SAID_RE.fullmatch(said[-2])):
            return None, None
    for back, i in enumerate(range(len(words) - 1, -1, -1)):
        if owner is not None and owner[0] < back:
            break
        word = re.sub(r'^\d+|\d+$', '', words[i])
        if word == 'מערבא' and i and re.search('בני$', words[i - 1]) or word == 'ישראל' and i > 1 and (
                words[i - 1] == 'ארץ' and re.search("(?:תלמוד|גמרא|גמ')$", words[i - 2])):
            return 'yerushalmi', None
        work = next((work for work, regex in _PA_MISHNAH_WORKS if regex.fullmatch(word)), None)
        if work is None:
            continue
        if work not in ('baraita', 'gemara') and (
                i and (words[i - 1] in _PA_MISHNAH_BOOK_LEADS or _PA_MISHNAH_BOOK_LEAD_RE.fullmatch(words[i - 1]))
                or i + 1 < len(words) and words[i + 1] in _PA_MISHNAH_BOOK_TAILS
                or i and re.match("ו?(?:ל|במשנ|במתנ)", word) and (
                    not _PA_MISHNAH_SEE_RE.fullmatch(words[i - 1])
                    and not _PA_MISHNAH_SAGES_RE.fullmatch(words[i - 1])  # "אמרו רז"ל במתני'"
                    and _paren_daf_owned_word(words[i - 1])  # "בש"ק לירושלמי", "רש"ש במשניות"
                    or words[i - 1] in ('ליקוטים', 'בליקוטים', 'גדול', 'סדר'))  # "אור גדול במשניות"
                or word.endswith('משנת') and i + 1 < len(words) and words[i + 1] != 'חסידים'  # Avot
                and not _PA_MISHNAH_LOCATION_RE.fullmatch(words[i + 1])):  # "משנת רב יוסף"
            return None, owner or (back, words[i])
        return work, None
    if owner is None and clause_names_a_work(bracket.linker, [
            word for word in words if not _PA_MISHNAH_LOCATION_RE.fullmatch(word)]):
        owner = 0, words[-1]  # "ובדרכי שמואל (אהלות פ"ב מ"א)"
    see = next((i for i in range(len(words) - 1, max(-1, len(words) - 6), -1)
                if _PA_MISHNAH_SEE_RE.fullmatch(words[i])), None)
    if owner is None and see is not None:
        seen = [word for word in words[see + 1:] if not _PA_MISHNAH_HERE_RE.fullmatch(word)]
        if seen and not any(_PA_MISHNAH_LOCATION_RE.fullmatch(word) for word in seen):
            owner = 0, seen[-1]
    return None, owner


def _pa_mishnah_titled(bracket):
    """Whether a phrase set in bold or underlined, as a book's title is, stands right before the bracket:
    "<u>לחם שמים</u> (ע"ז פרק א' משנה ח')", "כמ"ש <b>היעבץ</b> (אבות פ"ג מ"א)"."""
    title = _PA_MISHNAH_TITLED_RE.search(bracket.content[max(0, bracket.raw_open - 80):bracket.raw_open])
    words = re.findall(r"[א-ת\"']+", title['words']) if title else []
    return 0 < len(words) <= 3 and not any(
        _PA_MISHNAH_CITING_RE.fullmatch(word) or _PA_MISHNAH_LOCATION_RE.fullmatch(word) for word in words)


def _pa_mishnah_ref(bracket, work, tractate, chapter, unit=None, last=None):
    if work == 'mishnah':
        title = {'Avot': 'Pirkei Avot', 'Taanit': "Mishnah Ta'anit"}.get(tractate, f'Mishnah {tractate}')
    elif work == 'yerushalmi':
        title = f'Jerusalem Talmud {tractate}'
    else:
        title = f"Tosefta {'Oktsin' if tractate == 'Oktzin' else tractate}"
        if work == 'lieberman':
            title += ' (Lieberman)'
    return bracket.ref(f'{title} {chapter}' + (f':{unit}' if unit else '') + (f'-{last}' if unit and last else ''))


_PA_MISHNAH_CHAPTER_NAME_RE = re.compile(r"[ )\]:,.]*[בד]?(?:פרק|פ') ")


def _pa_mishnah_quotes(bracket):
    """The words quoted right after the bracket and right before it.

    "בתוספתא דזבחים [פ"ט ה"ח] בפרק אין בין דברי רבן גמליאל" names the chapter: its first words
    are no evidence for the unit.
    """
    chapter_name = _PA_MISHNAH_CHAPTER_NAME_RE.match(bracket.text, bracket.close + 1)
    return (() if chapter_name else quote_after_citation(bracket.content, bracket.raw_close + 1),
            quote_before_citation(bracket.content, bracket.raw_open))


def _pa_mishnah_proved(quotes, ref):
    """Whether the words at the bracket are a quotation of ``ref``."""
    after, before = quotes
    return ref is not None and (_qe_may_prove(after) and quote_evidence(after, ref).proves
                                or _qe_before_proves(before, ref))


def _pa_mishnah_checked(bracket, quotes, unit, chapter):
    """(ref, proved) of a printed unit against the words quoted at the bracket.

    "(אבות ד', כ"ב) יפה שעה אחת בתשובה": the quotation is 4:17 of the library's edition
    and the printed 4:22 holds none of it, so 4:17 is what the writer cites. A quotation
    found in the chapter but in no single unit leaves the chapter.
    """
    after, before = quotes
    if _pa_mishnah_proved(quotes, unit):
        return unit, True
    if unit is not None and (_qe_holds_run(after, unit) or _qe_holds_before(before, unit)):
        return unit, False
    match = quote_evidence(after, chapter) if _qe_may_prove(after) else _QE_NO_MATCH
    if not match.proves and _qe_before_proves(before, chapter):
        match = quote_evidence(before, chapter, anchored='free')
    if not match.proves:
        return unit, False
    found = quote_narrowed_ref(match, chapter, bracket.ref_factory)
    if found is None or found.sections[:2] != found.toSections[:2]:
        return chapter, True
    return bracket.ref(f"{chapter.normal()}:{found.sections[1]}"), True


def _pa_mishnah_resolve(bracket, printed, tractate, chapter, marked, unit, letter, last, comma, single, daf=None):
    if printed:
        work, owner = printed, None
        words = bracket.lead_words
        if words and (_PA_MISHNAH_ACRONYM_RE.fullmatch(words[-1])
                      or _PA_MISHNAH_COMMENTARY_RE.search(' '.join(words[-3:]))):
            return None  # "חסדי דוד (תוספתא תענית ב, ח)"
    else:
        work, owner = _pa_mishnah_governor(bracket)
    if work == 'rambam':
        return None
    if tractate.startswith('Kelim '):
        work = work or 'tosefta'
    if work == 'tosefta' and tractate.startswith('Bava '):
        if re.search('כלים', bracket.text[max(0, bracket.open - 60):bracket.close]):
            tractate = tractate.replace('Bava', 'Kelim')  # "בתוספתא דכלים (ב"מ פ"א)"
        elif re.search('כלים', bracket.source_title):
            return None  # the Tosefta's Bava Batra or its Kelim Batra
    quotes = _pa_mishnah_quotes(bracket) if single else ((), ())
    if work is None and owner is None and _pa_mishnah_titled(bracket):
        owner = 0, ''

    def ref(of, *address):
        return _pa_mishnah_ref(bracket, of, tractate, *address)

    if owner is not None:
        if letter == 'ה':
            return None  # "הרמב"ם (שבת פ"ב ה"ג)"
        base = ref('mishnah', chapter, unit, last)
        if not owner[1]:
            return base if not last and _pa_mishnah_proved(quotes, base) else None
        return _pa_owned_ref(bracket, owner, base) if base is not None else None
    if work == 'tosefta':
        whole = ref('tosefta', chapter)
        if whole is None or unit is None:
            return whole
        vilna, other = ref('tosefta', chapter, unit), ref('lieberman', chapter, unit)
        if _pa_mishnah_proved(quotes, vilna):
            return vilna
        if _pa_mishnah_proved(quotes, other):
            return other
        found, proved = _pa_mishnah_checked(bracket, quotes, vilna, whole)
        return found if proved else whole if vilna is not None or other is not None else None
    if work is None and letter == 'ה' and _PA_MISHNAH_YERUSHALMI_BOOK_RE.search(bracket.source_title):
        work = 'yerushalmi'  # a commentary on it: "וכן הוא ביבמות (פ"ח ה"ב)"
    if work == 'yerushalmi':
        whole = ref('yerushalmi', chapter)
        if whole is None or unit is None:
            return whole
        printed_unit = ref('yerushalmi', chapter, unit, last)
        if last or printed_unit is None and not (marked and letter):
            return printed_unit
        if not marked and comma and unit <= 2:  # "(ירוש' יומא ה,א)": the Venice edition's daf 5a
            return printed_unit if _pa_mishnah_proved(quotes, printed_unit) else None
        # "(ירושלמי מעשרות פ"ג ה"ז)": other editions divide a chapter into more halakhot.
        return _pa_mishnah_checked(bracket, quotes, printed_unit, whole)[0] or whole
    if letter == 'ה':
        # No work is named: only the one work whose halakhah holds the words quoted here.
        proved = [found for found in (ref('yerushalmi', chapter, unit), ref('tosefta', chapter, unit))
                  if _pa_mishnah_proved(quotes, found)] if single and not last else []
        return proved[0] if len(proved) == 1 else None
    whole = ref('mishnah', chapter)
    if whole is None:
        return None
    mishnah = ref('mishnah', chapter, unit, last) if unit else whole
    alone = tractate in _PA_MISHNAH_ALONE
    page = (_fused_daf_ref(tractate, *daf, bracket.ref_factory)
            if daf and not (printed and unit or alone or tractate in _PA_MISHNAH_ZERAIM) else None)
    if page is not None and (_pa_mishnah_proved(quotes, page) or _qe_holds_run(quotes[0], page)
                             or _qe_holds_before(quotes[1], page)):
        return None  # "(סנהדרין ב א)" after words of daf 2a
    if page is not None:
        sure = False
    elif letter == 'מ' or printed:
        sure = True
    elif work == 'baraita':
        sure = False
    elif unit is None:
        sure = alone or work == 'mishnah'
    elif marked:
        sure = alone or work == 'mishnah'  # "(שבת פ"ג ג)": as often the Rosh's siman
    else:
        sure = alone or work != 'gemara' and tractate in _PA_MISHNAH_ZERAIM or work == 'mishnah' and unit > 2
    if not sure:
        whole_too = tractate in _PA_MISHNAH_ZERAIM or alone or work == 'mishnah'
        return mishnah if (unit or whole_too) and not last and _pa_mishnah_proved(quotes, mishnah) else None
    if unit is None:
        if alone and work is None and not _pa_mishnah_proved(quotes, whole) and _pa_mishnah_proved(
                quotes, ref('tosefta', chapter)):
            return None  # "(כלים פ"א)" before the Tosefta's words
        return whole
    if last:
        return mishnah
    found, proved = _pa_mishnah_checked(bracket, quotes, mishnah, whole)
    if not proved and found is not None and tractate == 'Avot' and unit > _PA_MISHNAH_AVOT_SHARED.get(chapter, 0):
        return whole
    return found


def _pa_mishnah(bracket, pos, prev):
    """"(ערלה פ"ב מי"א)", "(אבות א, ג)", "(ירושלמי ברכות פ"א ה"ב, פ"ב ה"ג)", "(תוספתא סוטה פ"ז ה"ב)"."""
    text, close = bracket.text, bracket.close
    # "(שבת סה ע"א, פ"ו מ"ו)": after a daf, only what cannot be another daf.
    after_daf = bool(prev) and prev[0] == 'bavli' and prev[1] in _PA_MISHNAH_TRACTATES
    prev = (('mishnah', '', prev[1], 0, None, '') if after_daf else
            prev if prev and prev[0] == 'mishnah' else None)

    def reading(start, printed, tractate, address, after=False):
        end, chapter, marked, unit, letter, last = address
        single = prev is None and _PA_TAIL_RE.match(text, end, close).end() == close
        comma = ',' in text[start:end]
        # "(פ"ז דגיטין)", with the tractate after it, can only be a chapter.
        daf = None if after else _pa_mishnah_daf(text[start:end], chapter, marked, unit, letter)
        return end, ('mishnah', printed, tractate, chapter, last or unit, letter), lambda: _pa_mishnah_resolve(
            bracket, printed, tractate, chapter, marked, unit, letter, last, comma, single, daf)

    name = _PA_MISHNAH_NAME_RE.match(text, pos, close)
    if name is not None:
        printed = next((work for work in ('yerushalmi', 'tosefta', 'mishnah') if name[work]), '')
        tractate = _PA_MISHNAH_LOOKUP[re.sub(r'[ -]+', ' ', name['name'])]
        for *address, inner in _pa_mishnah_address(text, name.end(), close):
            if inner is not None:
                continue
            carried = printed
            if not printed and prev and prev[1]:
                # "(ירושלמי ברכות ד ג, ותענית ב ב)", but "(תוספתא ברכות ו א, ברכות ה ב)" is open.
                if name['and'] or address[4] and address[4] == prev[5]:
                    carried = prev[1]
                elif address[4] != 'מ':
                    continue
            yield reading(name.end(), carried, tractate, address)
        return
    same = _PA_MISHNAH_SAME_RE.match(text, pos, close)
    for *address, tractate in _pa_mishnah_address(text, same.end(), close,
                                                 plain=prev is not None and not after_daf):
        if tractate is not None:  # "(פ"ב דבכורות מ"ג)"
            yield reading(same.end(), prev[1] if prev and same['and'] else '', tractate, address, True)
        elif prev and (address[4] == 'מ' if after_daf else address[3] or prev[4] or address[1] > prev[3]):
            # "(סנהדרין, פ"ו, פ"א)" is no list of chapters.
            yield reading(same.end(), prev[1], prev[2], address)
    if prev and prev[4]:
        # "(אבות א ב וג)", "(כלים פ"א מ"ח ומ"ט)": another unit of the same chapter.
        joined = same['and'] or ';' not in text[max(0, pos - 3):pos]
        for end, unit, letter, last in _pa_mishnah_unit(text, same.end(), close):
            if unit > prev[4] and (letter == prev[5] or not letter and joined):
                yield reading(same.end(), prev[1], prev[2], (end, prev[3], False, unit, letter or prev[5], last))


_PA_MISHNAH_NAMED_RE = re.compile(
    r"(?<![א-ת\"'])(?P<lead>(?:(?:ו?[שדכ]?[בדלמה]?(?:מסכת|מס'|סוף|ריש|שלהי|שילהי)|ו?[שדכ]?ב?מ')[ ]+)*)"
    r"(?P<prefix>ו?[שדכ]?[בדלמ]?)" + _PA_MISHNAH_NAME + r"[ ]*$")
_PA_MISHNAH_EDITOR_RE = re.compile(r"[ ]*(?P<open>\[)[ ]*")


def mishnah_named_citations(content, taken, ref_factory, *, linker=None, source_title='', source_ref=None,
                            rejected=()):
    """(start, end, Ref) of each "<tractate> (<chapter and unit>)": "כדתנן בבכורים (פ"א מ"ד)",
    "בירושלמי דביצה (פ"ב הל' ד')", "בתוספתא דב"ק (פ"ט ה"ה)". A name with an article is
    no tractate: "משנת השבת (פרק ו)" is a book.

    The chapter must be printed as one ("פ"א", "פרק א"). In "במ' ערלה (פ"א) [פ"ב מ"י]" the
    editor's square brackets replace the chapter before them. The arguments are
    printed_address_citations'; the work is chosen by the same rules.
    """
    if ref_factory is None or not _PA_PREFILTER_RE.search(content):
        return []
    text, at = _pa_view(content)
    result = []

    def printed_address(open_at, close_at):
        """(start, address) of the bracket's one address, or None."""
        pos = open_at + 1
        while pos < close_at and text[pos] == ' ':
            pos += 1
        address = max((found for found in _pa_mishnah_address(text, pos, close_at, plain=False)
                       if found[6] is None and _PA_TAIL_RE.match(text, found[0], close_at).end() == close_at),
                      key=lambda found: found[0], default=None)
        return address and (pos, address)

    brackets = dict(_pa_brackets(text))
    for open_at, close_at in brackets.items():
        base = max(0, open_at - 60)
        name = _PA_MISHNAH_NAMED_RE.search(text[base:open_at])
        if name is None or name.start() == 0 and base:
            continue
        printed = printed_address(open_at, close_at)
        if printed is None:
            continue
        editor = _PA_MISHNAH_EDITOR_RE.match(text, close_at + 1) if text[open_at] == '(' else None
        if editor is not None:
            heads = list(_pa_mishnah_address(text, editor.end(), len(text), plain=False))
            if heads and heads[0][1] != printed[1][1] and not any(found[6] for found in heads):
                opened = editor.start('open')
                printed = printed_address(opened, brackets[opened]) if opened in brackets else None
                if printed is None:
                    continue
                close_at = brackets[opened]
        pos, address = printed
        start = base + name.start()
        before = re.search(r"(?P<word>[א-ת\"']+)(?P<gap>[^א-ת\"']*)$", text[base:start])
        # "הגעלת כלים (פרק י"ג)", "והיין הרקח כלאים (פ"ט מ"ד)": a bare name may end another name.
        doubtful = before is not None and not name['lead'] and not name['prefix'] and (
            _PA_MISHNAH_ACRONYM_RE.fullmatch(before['word']) is not None
            or not before['gap'].strip() and not _PA_MISHNAH_CITING_RE.fullmatch(before['word'])
            and not any(regex.fullmatch(before['word']) for _, regex in _PA_MISHNAH_WORKS))
        raw_start, raw_end = at[start], at[close_at] + 1
        if (any(left < raw_end and raw_start < right for left, right in taken)
                or any(left <= raw_start and raw_end - 1 <= right for left, right in rejected)):
            continue
        end, chapter, marked, unit, letter, last, _ = address
        bracket = _PrintedBracket(text, start, close_at, content, raw_start, at[close_at], ref_factory, linker,
                                  source_title, source_ref)
        ref = _pa_mishnah_resolve(
            bracket, '', _PA_MISHNAH_LOOKUP[re.sub(r'[ -]+', ' ', name['name'])], chapter, marked, unit, letter,
            last, False, True, _pa_mishnah_daf(text[pos:end], chapter, marked, unit, letter))
        if ref is not None and not (doubtful and _pa_mishnah_governor(bracket)[0] is None
                                    and not _pa_mishnah_proved(_pa_mishnah_quotes(bracket), ref)):
            result.append((raw_start, raw_end, ref))
    return result
# == end PA family: mishnah, yerushalmi, tosefta ==

# == PA family: midrash, zohar ==
# == end PA family: midrash, zohar ==

# == PA family: halacha, named commentary ==
# == end PA family: halacha, named commentary ==

# A family is ``f(bracket, pos, prev) -> iterable of (end, key, resolve)``: every way
# it reads one complete address of ``bracket.text`` that starts exactly at ``pos`` and
# ends at ``end`` (exclusive; never past ``bracket.close``). ``prev`` is the ``key`` of
# the address before it in the same bracket (whoever read it), for "(ברכות ה ע"א, ו.)".
# ``key`` is a hashable whose first item is the family's name; ``resolve()`` gives the
# Ref, or None to abstain on this address only.
_PA_FAMILIES = (_pa_bavli, _pa_mishnah)


def _pa_items(bracket):
    """[(start, end, resolves)] of the bracket's addresses, or [] unless all of it parses."""
    text, pos, close = bracket.text, bracket.open + 1, bracket.close
    items, prev, spaced = [], None, False
    while True:
        while pos < close and text[pos] == ' ':
            pos += 1
        for _ in range(3):
            lead = _PA_ITEM_LEAD_RE.match(text, pos, close)
            if lead is None:
                break
            pos = lead.end()
            while pos < close and text[pos] == ' ':
                pos += 1
        readings = [reading for family in _PA_FAMILIES for reading in family(bracket, pos, prev)
                    if not spaced or reading[1][0] == prev[0] and reading[1][1] != prev[1]]
        # Longest first; an address ends where the bracket's grammar can go on.
        best = None
        for end in sorted({r[0] for r in readings if pos < r[0] <= close}, reverse=True):
            rest = _PA_TAIL_RE.match(text, end, close)
            if (rest.end() == close or _PA_JOIN_RE.match(text, end, close)
                    or text[end] == ' ' and any(r[0] == end and r[1][0] in _PA_SPACED_LISTS for r in readings)):
                best = end
                break
        if best is None:
            return []
        chosen = [r for r in readings if r[0] == best]
        items.append((pos, best, [r[2] for r in chosen]))
        if len(items) > 12:
            return []
        prev = chosen[0][1] if len({r[1] for r in chosen}) == 1 else None
        if _PA_TAIL_RE.match(text, best, close).end() == close:
            return items
        join = _PA_JOIN_RE.match(text, best, close)
        spaced = join is None
        if spaced and prev is None:
            return []
        pos = best if spaced else join.end()


def printed_address_citations(content, taken, ref_factory, *, linker=None, source_title='', source_ref=None,
                              rejected=(), tagged=None):
    """(start, end, Ref) of each complete printed address in the line's brackets.

    ``taken``: code-point spans that already have their link. ``rejected``: spans the
    resolver read and a rule of process_batch refused; one that holds a whole address
    keeps it unlinked (a rejected part, "ברכות" of "(ברכות ה ע"א)", says nothing of it).
    ``tagged``: the spans of every citation of the model, resolved or not (None: not known).
    """
    if ref_factory is None or not _PA_FAMILIES or not _PA_PREFILTER_RE.search(content):
        return []
    text, at = _pa_view(content)
    result = []
    for open_at, close_at in _pa_brackets(text):
        bracket = _PrintedBracket(text, open_at, close_at, content, at[open_at], at[close_at], ref_factory,
                                  linker, source_title, source_ref, tagged)
        for start, end, resolves in _pa_items(bracket):
            raw_start, raw_end = at[start], at[end - 1] + 1
            if text[end - 1] == '"' and content[raw_end - 1:raw_end + 1] in ("''", '׳׳', '’’', '‘‘'):
                raw_end += 1
            if (any(left < raw_end and raw_start < right for left, right in taken)
                    or any(left <= raw_start and raw_end - 1 <= right for left, right in rejected)):
                continue
            refs = {}
            for resolve in resolves:
                ref = resolve()
                if ref is not None:
                    refs[ref.normal()] = ref
            if len(refs) == 1:
                result.append((raw_start, raw_end, next(iter(refs.values()))))
    return result


class _CitationOnlyEntityResolver:
    def bulk_resolve(self, *_args, **_kwargs):
        raise RuntimeError("citation-only linker cannot resolve named entities")


def build_citation_linker(library=None):
    """Build the pinned citation pipeline without loading unused person/topic data.

    Keep the original recognizer, reference resolver and category resolver. The
    explicit sentinel makes an accidental future non-citation request fail
    loudly instead of returning an incomplete result.
    """
    if library is None:
        from sefaria.model import library
    from sefaria.model.linker.linker import Linker

    return Linker(library._build_named_entity_recognizer("he"),
                  library._build_ref_resolver("he"),
                  _CitationOnlyEntityResolver(),
                  library._build_category_resolver("he"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True, help="lines_snapshot.db from dumpLines")
    ap.add_argument("--repo", required=True, help="LinkerToOtzaria repo root (artifacts/ written here)")
    ap.add_argument("--run-dir", required=True, help="transient workdir for claim/done/logs")
    ap.add_argument("--label", default="w1")
    ap.add_argument("--only-books", default=None,
                    help="restrict to book_keys listed in this JSON file "
                         "([{source_name, canonical_he_title}, …]); used by the incremental driver")
    ap.add_argument("--bavli-convention", action="store_true",
                    help="keep Bavli/Yerushalmi & Mishnah/Gemara ambiguities (prefer Bavli/Mishnah); default drops all ambiguous")
    ap.add_argument("--ner-bundle-dir", default=None,
                    help="raw-NER handoff root; disables all live GPU calls")
    ap.add_argument("--expected-engine-fingerprint", default=None)
    ap.add_argument("--expected-relink-request-id", default=None)
    ap.add_argument("--pool-workers", type=int, default=0,
                    help="load the library once, then fork this many resolver children "
                         "from it (copy-on-write); this process becomes their master")
    args = ap.parse_args()

    global _BAVLI_CONVENTION
    _BAVLI_CONVENTION = args.bavli_convention

    run = args.run_dir
    for d in ("done", "claim", "logs", "failed", "worker-heartbeats", "checkpoints",
              CLAIM_EVENT_DIR, os.path.join(MEMORY_DIR, REQUEUE_MARKER_DIR)):
        os.makedirs(os.path.join(run, d), exist_ok=True)
    heartbeat_path = os.path.join(heartbeat_directory(run), args.label)
    os.makedirs(os.path.dirname(heartbeat_path), exist_ok=True)

    def worker_heartbeat():
        # A watchdog monitors this worker-specific heartbeat, not book completion.
        # Giant healthy books may run for hours; process_book refreshes once per
        # batch, so only a genuinely stalled worker crosses the watchdog threshold.
        try:
            os.utime(heartbeat_path, None)
        except FileNotFoundError:
            open(heartbeat_path, "a").close()

    worker_heartbeat()

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {args.label} {msg}"
        with open(os.path.join(run, "logs", "progress.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
        # Also to stdout, flushed: on remote runners (Kaggle) the run dir is unreachable —
        # the CI job log is the ONLY live window into worker progress.
        print(line, flush=True)

    def skipped_log(line):
        with open(os.path.join(run, "logs", "skipped_lines.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    worker_generation = None

    def metric_log(value):
        import json as _json
        payload = {
            "unix": time.time(),
            "worker": args.label,
            "pid": os.getpid(),
            "worker_generation": worker_generation,
            "run_id": os.environ.get("GITHUB_RUN_ID", ""),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", ""),
            "linker_commit": os.environ.get("GITHUB_SHA", ""),
            **value,
        }
        with open(
            os.path.join(run, "logs", f"perf-{args.label}.jsonl"),
            "a",
            encoding="utf-8",
        ) as stream:
            stream.write(_json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sefaria.settings")
    # Before the library load: pool children inherit the monitor and any taint.
    install_memory_taint_monitor()
    import django
    django.setup()
    quiet_sefaria_linker_logs()
    from sefaria.model import Ref, library
    linker = build_citation_linker(library)

    con = sqlite3.connect(f"file:{args.snapshot}?mode=ro", uri=True)
    validate_snapshot_contract(con)
    books = all_book_keys(con)
    requested_items = None
    requested_plans = {}
    if args.only_books:
        import json as _json
        with open(args.only_books, encoding="utf-8") as fh:
            requested_items = _json.load(fh)
        if not isinstance(requested_items, list):
            raise RuntimeError("--only-books must contain a JSON array")
        wanted = set()
        for index, item in enumerate(requested_items):
            allowed_shapes = (
                {"source_name", "canonical_he_title"},
                {"source_name", "canonical_he_title", "hash"},
                {
                    "source_name", "canonical_he_title", "hash",
                    "ner_ranges", "reuse",
                },
                {
                    "source_name", "canonical_he_title", "hash",
                    "ner_ranges", "reuse", "context_ranges",
                },
            )
            if (not isinstance(item, dict)
                    or set(item) not in allowed_shapes
                    or not isinstance(item.get("source_name"), str)
                    or not isinstance(item.get("canonical_he_title"), str)):
                raise RuntimeError(f"--only-books entry {index} has an invalid shape")
            key = (item["source_name"], item["canonical_he_title"])
            if key in wanted:
                raise RuntimeError(f"--only-books contains duplicate book {key!r}")
            wanted.add(key)
            requested_plans[key] = item
        books = [bk for bk in books if (bk.source_name, bk.canonical_he_title) in wanted]
        if len(books) != len(wanted):
            missing = wanted - {(book.source_name, book.canonical_he_title) for book in books}
            raise RuntimeError(f"--only-books includes book(s) absent from snapshot: {sorted(missing)!r}")
        log(f"restricted to {len(books)}/{len(wanted)} requested books")
    precomputed = None
    if args.ner_bundle_dir:
        if not args.only_books:
            raise RuntimeError("--ner-bundle-dir requires --only-books")
        if not args.expected_engine_fingerprint or not args.expected_relink_request_id:
            raise RuntimeError("precomputed NER requires exact engine fingerprint and request identity")
        from incremental import sha256_of_file
        from ner_handoff import NerBundle
        expected_hashes = {}
        for index, item in enumerate(requested_items):
            digest = item.get("hash")
            if not isinstance(digest, str):
                raise RuntimeError(f"precomputed NER requires source hash on --only-books entry {index}")
            if "ner_ranges" not in item or "reuse" not in item:
                raise RuntimeError(
                    f"precomputed NER requires the exact line plan on --only-books entry {index}"
                )
            expected_hashes[(item["source_name"], item["canonical_he_title"])] = digest
        precomputed = NerBundle(
            args.ner_bundle_dir,
            request_id=args.expected_relink_request_id,
            snapshot_sha256=sha256_of_file(args.snapshot),
            engine_fingerprint=args.expected_engine_fingerprint,
            changed_books=[
                {
                    **book.to_dict(),
                    **{
                        name: requested_plans[(book.source_name, book.canonical_he_title)][name]
                        for name in ("ner_ranges", "context_ranges")
                        if name in requested_plans[(book.source_name, book.canonical_he_title)]
                    },
                }
                for book in books
            ],
            expected_book_hashes=expected_hashes,
            expected_batch_lines=BATCH_LINES,
            expected_batch_chars=BATCH_CHARS,
        )
        eligible_line_counts = {
            key: manifest["eligible_line_count"] for key, manifest in precomputed.books.items()
        }
        book_costs = verified_book_costs(
            os.environ.get("LINKER_COST_HISTORY"), eligible_line_counts,
            expected_hashes, args.expected_engine_fingerprint,
        )
        books = largest_books_first(books, eligible_line_counts, book_costs)
        log(f"resolver scheduling: {len(book_costs)} verified historical book cost(s)")
        log(f"verified raw-NER handoff for {len(books)} changed book(s); live GPU disabled")
    log(f"worker up: {len(books)} books in snapshot, bavli_convention={_BAVLI_CONVENTION}")

    def _worker_loop():
        """One worker life: claim, link and mark books until none remain."""
        nonlocal worker_generation
        worker_generation = uuid.uuid4().hex
        heavy_phase = False
        # Idle-recycle decisions are relative to this life's baseline: an absolute
        # threshold below a fresh image's own footprint would recycle forever.
        life_baseline = worker_memory_bytes()
        if not install_memory_taint_monitor():
            log("memory: sys.monitoring unavailable; a swallowed MemoryError cannot be gated")
        applied = apply_address_space_limit(WORKER_ADDRESS_SPACE_BYTES, log)
        log(
            f"worker life: virtual size {virtual_bytes()}, address-space limit "
            f"{applied or 'none'} (requested {WORKER_ADDRESS_SPACE_BYTES})"
        )

        def pending_books():
            # A single pass is not enough: a worker walks PAST a book whose claim a peer
            # holds — if that peer then dies mid-book (e.g. kernel OOM), nobody in a
            # one-pass world ever comes back, and the whole run fails hours later on the
            # completeness assertion. Rescan until every book is done: a worker may recover
            # a stale claim only after the dead owner has also released its kernel lock, so
            # each round either shrinks the set or politely waits a live peer out.
            #
            # Deferred (heavy) books come last: the heavy phase begins only once every
            # ordinary book is DONE (not merely claimed), so the memory they may need is
            # actually free, and HeavySlot bounds how many resolve at once.
            nonlocal heavy_phase
            remaining = books
            while remaining:
                normal, heavy = partition_pending(remaining, run)
                # Hand out only books no live peer owns.  The pending list itself is
                # unchanged (partition_pending still answers "which books lack a done
                # marker"), so the heavy phase still begins only once every ordinary
                # book is DONE — not merely claimed.
                if normal:
                    for bk in unclaimed(normal, run):
                        yield bk
                elif heavy:
                    if not heavy_phase:
                        heavy_phase = True
                        applied = apply_address_space_limit(HEAVY_WORKER_ADDRESS_SPACE_BYTES, log)
                        log(
                            f"heavy phase: {len(heavy)} deferred book(s) remain; at most "
                            f"{HEAVY_BOOK_SLOTS} in flight, address space "
                            + (str(applied) if applied else
                               f"kept at {resource.getrlimit(resource.RLIMIT_AS)[0] if hasattr(resource, 'RLIMIT_AS') else 'none'}")
                        )
                    for bk in unclaimed(heavy, run):
                        yield bk
                remaining = [bk for bk in remaining
                             if not os.path.exists(os.path.join(run, "done", claim_id(bk)))]
                if remaining:
                    worker_heartbeat()
                    # The loop condition stays the `done` ledger, never the claim
                    # state: a worker must outlive every claimed-but-unfinished book,
                    # or a peer dying at the tail would leave nobody to retry it.
                    owned = sum(1 for bk in remaining
                                if BookClaim.is_claimed(run, claim_id(bk)))
                    log(
                        f"rescan: {len(remaining)} book(s) still lack a done marker "
                        f"({owned} owned by a live peer); sleeping {RESCAN_WAIT_SEC}s"
                    )
                    time.sleep(RESCAN_WAIT_SEC)

        def recycle_now(message, claim=None, slot=None):
            """Shed this worker image, releasing everything it holds first.

            Every recycle states the two numbers a memory post-mortem needs -- books
            completed in this life and private bytes owned above the life baseline --
            so `pool: wNN recycled` is never the only record of why an image went.
            release() and HeavySlot.release() are idempotent, so the caller's
            `finally` is free to release again on the paths that reach it (these do
            not: exec/exit never returns).
            """
            close_memory_window()  # no abort may interrupt the release below
            clear_current_book(run, args.label)
            log(
                f"{message} [life: {processed} book(s), "
                f"{worker_memory_bytes() - life_baseline} private bytes above baseline]"
            )
            if claim is not None:
                claim.release()
            if slot is not None:
                slot.release()
            worker_heartbeat()
            con.close()
            _recycle_process()

        def defer_book(bk, cid, growth_bytes, reason, claim=None):
            # Persist the decision BEFORE the claim goes (a peer walking a stale list
            # must meet the marker, not a free claim), then shed this bloated image: the
            # book resumes from its shards in the heavy phase, under a slot, in a fresh
            # worker.
            mark_heavy(run, cid, bk, growth_bytes, reason)
            recycle_now(
                f"deferring {bk.source_name}/{bk.canonical_he_title!r} to the heavy phase "
                f"({reason}; grew {growth_bytes} bytes); recycling",
                claim,
            )

        processed = 0
        for bk in pending_books():
            if _MEMORY_RECYCLE_REQUESTED or _IMAGE_TAINTED:
                recycle_now("memory: recycling between books")
            cid = claim_id(bk)
            gate = gate_heavy_book(run, cid, heavy_phase)
            if gate == "skip":
                continue
            heavy = gate == "heavy"
            if heavy and HEAVY_FRESH_WORKER:
                # A heavy book gets a worker that owns none of the budget yet.  This
                # is decided BEFORE the slot and BEFORE the claim, so a recycle here
                # holds nothing: the book keeps its heavy marker, stays unclaimed and
                # undone, and the fresh image (or a fresh peer) takes it on the next
                # pass.  A fresh image has processed == 0, so it never lands here
                # twice in a row -- the rule cannot become a recycle loop.
                growth = worker_memory_bytes() - life_baseline
                if not worker_is_fresh_for_heavy(processed, growth):
                    journal_memory_event(run, {
                        "event": "recycled-for-heavy", "claim_id": cid,
                        "source_name": bk.source_name,
                        "canonical_he_title": bk.canonical_he_title,
                        "worker": args.label, "processed": processed,
                        "growth_bytes": int(growth),
                    })
                    recycle_now(
                        f"heavy phase: {bk.source_name}/{bk.canonical_he_title!r} needs a "
                        "fresh worker; recycling before claiming it"
                    )
            slot = None
            claim = None
            exclusive = heavy and single_heavy_mode(run)
            if heavy:
                slot = (HeavySlot.acquire_all(run, HEAVY_BOOK_SLOTS) if exclusive
                        else HeavySlot.acquire(run, HEAVY_BOOK_SLOTS))
                if slot is None:
                    # Every slot is busy; another heavy book (or a rescan) comes next.
                    # A pool child that idles here gives its accumulated PRIVATE memory
                    # back to the heavy pair - judged against this life's baseline, so a
                    # fresh image (pool child or exec'd standalone) never loops on itself.
                    worker_heartbeat()
                    time.sleep(15)
                    if worker_memory_bytes() - life_baseline > HEAVY_IDLE_RECYCLE_BYTES:
                        recycle_now("heavy phase: no free slot; recycling to release memory")
                    continue
            # Retry loop: a NER outage mid-book must retry THE SAME book, not skip to the
            # next one — every other worker may already be past it, and a book with neither
            # `done` nor `failed` would silently advance the baseline (the driver also
            # asserts completeness, but the engine must not create the gap to begin with).
            try:
                while True:
                    if os.path.exists(os.path.join(run, "done", cid)):
                        break
                    # Exclusive, unconditionally.  The raw-NER (cooperative) path used
                    # to skip the book claim entirely and rely on per-batch locks, so
                    # every worker that reached a book re-read its lines, re-validated
                    # its shards, re-assembled its artifact and wrote a second `done`
                    # marker: 29.5% of the completions in relink 34016397157.  Claiming
                    # BEFORE book_lines() is what makes a losing worker free.
                    claim = BookClaim.acquire(run, cid)
                    if claim is None:
                        break  # done, or another live worker owns it (it marks done/failed)
                    lines = book_lines(con, bk)
                    ner_indices, reuse, stateful_ibid = book_line_plan(
                        bk, lines,
                        requested_plans.get((bk.source_name, bk.canonical_he_title), {}),
                        precomputed,
                    )
                    cooperative = precomputed is not None and not stateful_ibid
                    if stateful_ibid and (reuse or set(ner_indices) != {
                        line_index for line_index, _, _ in lines
                    }):
                        raise RuntimeError(
                            "incremental plan omitted ibid context; resolve this whole book"
                        )
                    out_path = os.path.join(args.repo, book_key_to_relpath(bk))
                    checkpoint_dir = os.path.join(run, "checkpoints", cid)
                    t0 = time.time()
                    memory_before_book = worker_memory_bytes()
                    try:
                        worker_heartbeat()
                        if precomputed is None and ner_indices:
                            wait_for_ner(log)

                        def recycle_worker(current_rss, batches):
                            # The next exec (or a peer) must be able to claim the same book
                            # immediately and resume its immutable batch shards.  The slot,
                            # if this is a heavy book, goes with it: the fresh image
                            # re-acquires one rather than holding it across a fork.
                            recycle_now(
                                f"recycling mid-book (current RSS {current_rss} over cap "
                                f"{int(HEAVY_RSS_CAP if heavy else RSS_CAP)}) after {batches} "
                                f"checkpointed batch(es) this life",
                                claim, slot,
                            )

                        heartbeat = lambda: (
                            worker_heartbeat(),
                            claim.heartbeat() if claim is not None else None,
                        )
                        if _MEMORY_RECYCLE_REQUESTED:
                            recycle_now("pool memory governor: recycling before the book",
                                        claim, slot)
                        window = {"claim_id": cid, **bk.to_dict(), "heavy": heavy,
                                  "exclusive": exclusive,
                                  "processed": processed,
                                  "limits": current_memory_limits(heavy)}
                        with periodic_heartbeat(heartbeat), \
                                memory_pressure_window(run, args.label, window, log):
                            record_count, words = process_book_checkpointed(
                                linker, bk, lines, skipped_log, heartbeat,
                                checkpoint_dir, out_path, recycle_worker,
                                precomputed=precomputed,
                                ner_indices=ner_indices,
                                reuse=reuse,
                                context_ref_factory=Ref,
                                metric_log=metric_log,
                                cooperative=cooperative,
                                prior_lock_path=os.path.join(run, "claim", f"prior-{cid}.lock"),
                                defer_when_heavy=not heavy,
                                recycle_cap=HEAVY_RSS_CAP if heavy else None,
                                ibid_context=IbidContext() if stateful_ibid else None,
                            )
                    except BookWorkInProgress:
                        # A batch lock is still held by a process this worker took the book
                        # over from (a stale takeover can overlap a not-yet-reaped owner).
                        # Assemble on a later rescan, once every atomic shard exists —
                        # never write a book whose shards are incomplete.
                        break
                    except BookDeferred as deferred:
                        defer_book(bk, cid, deferred.growth_bytes,
                                   f"grew past the heavy threshold after {deferred.batches} batch(es)",
                                   claim)
                    except (Exception, HostMemoryPressure) as e:
                        detail = f"{type(e).__name__}: {e}"
                        fatal_memory = False
                        if is_memory_error(e) or _IMAGE_TAINTED:
                            # The address-space ceiling caught a runaway line. Nothing of
                            # this image is trustworthy after MemoryError, so the worker
                            # goes either way; the question is where the book goes.
                            site = memory_error_site(e)
                            if site:
                                log(f"memory: {bk.source_name}/{bk.canonical_he_title!r} "
                                    f"ran out in {' > '.join(site)}")
                            # Stopped by the governor while another heavy book ran beside it:
                            # outside pressure, not this book's own standstill.
                            governor_caused = _MEMORY_RECYCLE_REQUESTED and not exclusive
                            if heavy and _MEMORY_RECYCLE_REQUESTED:
                                enter_single_heavy_mode(run, cid, log)
                            attempt = {
                                "committed": committed_shard_count(checkpoint_dir),
                                "governor": governor_caused,
                                "asked_by_governor": _MEMORY_RECYCLE_REQUESTED,
                                "site": site,
                                "claim_id": cid,
                                "source_name": bk.source_name,
                                "canonical_he_title": bk.canonical_he_title,
                                "worker": args.label,
                                "processed": processed,
                                "growth_bytes": int(worker_memory_bytes() - memory_before_book),
                                "line": memory_error_line_number(str(e)),
                                "phase": "heavy" if heavy else "normal",
                                "error": detail,
                                "limits": current_memory_limits(heavy),
                            }
                            if not heavy:
                                # Normal phase: the designed lane is the heavy phase, which
                                # retries the book under a slot, a raised ceiling and (since
                                # the fresh-worker rule) an empty worker.  Deferral is not
                                # the book's one requeue - that budget is for the lane where
                                # a MemoryError is otherwise fatal.
                                journal_memory_event(run, {"event": "deferred-after-memoryerror",
                                                           **attempt})
                                defer_book(bk, cid, attempt["growth_bytes"], detail, claim)
                            won, earlier = claim_memory_requeue(run, cid, attempt)
                            if won:
                                # Undone and unclaimed: resumes from its shards on a fresh worker.
                                journal_memory_event(run, {"event": "requeued-after-memoryerror",
                                                           **attempt})
                                recycle_now(
                                    format_memory_requeue_line(
                                        bk=bk, growth_bytes=attempt["growth_bytes"],
                                        worker=args.label, processed=processed,
                                        line_number=attempt["line"], retry=len(earlier) + 1,
                                        committed=attempt["committed"], site=site,
                                    ),
                                    claim, slot,
                                )
                            # No more progress to buy: fail the run.
                            journal_memory_event(run, {"event": "failed-after-requeue", **attempt})
                            detail = format_memory_failure(
                                bk=bk, earlier=earlier, last=attempt, limits=attempt["limits"],
                            )
                            fatal_memory = True
                        if not fatal_memory and precomputed is None and ner_indices and not ner_alive():
                            # Infrastructure outage, not a book problem: release the claim, wait
                            # for NER, and retry this book (any worker may pick it up meanwhile).
                            # The heavy slot, if any, stays held across the retry.
                            log(f"NER outage during {bk.canonical_he_title!r}; releasing claim and waiting")
                            if claim is not None:
                                claim.release()
                            wait_for_ner(log)
                            continue
                        log(f"ERROR {bk.canonical_he_title!r}: {detail}")
                        with open(os.path.join(run, "logs", "errors.log"), "a", encoding="utf-8") as ef:
                            ef.write(f"{bk.source_name}\t{bk.canonical_he_title}\t{detail}\n")
                        # Record the failure so the incremental driver FAILS the run loudly:
                        # a book-level crash must never be silently absorbed into a done+exit-0.
                        # The `done` marker still stops THIS run from retrying it (poison-book
                        # loop guard). Content = the book_key (cid is not reversible) plus, for
                        # a memory failure, the note the driver quotes in its own error: the
                        # ##[error] a human reads is the driver's, not this line.
                        write_failed_book(run, cid, bk, detail if fatal_memory else None)
                        if fatal_memory:
                            # Exit before Python frees the exploded object graph.
                            recycle_now("memory: recycling after a failed book", claim, slot)
                        if claim is not None:
                            claim.release()
                        break

                    # Atomic per-book output: write the artifact only when the whole book is linked.
                    # A book with zero links writes no file (kept clean); a previously-linked book
                    # that now yields nothing has its stale artifact removed.  EAFP: the
                    # exists()/remove() pair here raced peers into 36 worker deaths across the
                    # two 2026-09-06 relinks (see linker_artifact.remove_artifact).
                    if record_count == 0:
                        remove_artifact(out_path)
                    newly_done = mark_done(run, cid)
                    if not newly_done:
                        log(
                            f"WARNING: {bk.source_name}/{bk.canonical_he_title!r} was already "
                            "marked done — the exclusive book claim did not hold"
                        )
                    elif precomputed is not None:
                        manifest = precomputed.books[(bk.source_name, bk.canonical_he_title)]
                        metric_log({
                            "event": "book_done",
                            "source_name": bk.source_name,
                            "canonical_he_title": bk.canonical_he_title,
                            "source_book_hash": manifest["source_book_hash"],
                            "engine_fingerprint": precomputed.engine_fingerprint,
                            "total_book_lines": len(lines),
                            "eligible_line_count": manifest["eligible_line_count"],
                            # A diagnostic elapsed span, not added to batch sums.
                            "book_elapsed_s": time.time() - t0,
                            "links": record_count,
                        })
                    import shutil
                    # Shards stay for the run in the raw-NER path: they are the local
                    # checkpoint's resumable state, and the next invocation resets them.
                    if not cooperative:
                        shutil.rmtree(checkpoint_dir, ignore_errors=True)
                    if claim is not None:
                        claim.release()
                    processed += 1
                    log(f"done {bk.source_name}/{bk.canonical_he_title!r} lines={len(lines)} words={words} links={record_count} {time.time()-t0:.1f}s")
                    worker_heartbeat()
                    break
            finally:
                # Every exit of the retry loop - done, a lost claim, contention, failure,
                # success - gives the claim and the slot back here.  flock is per open
                # file description, so a leaked fd would block even THIS worker's next
                # acquire and, once every slot leaked, leave the heavy phase spinning
                # until the job timeout.  (Recycling execs: the fd is O_CLOEXEC, the
                # kernel drops it.)
                #
                # The claim matters most on the BookWorkInProgress path, which leaves the
                # book UNFINISHED: holding its claim would hide the book from every peer's
                # rescan while this worker never comes back to it, and the run would spin
                # to the job timeout on a book nobody may touch.  release() is idempotent,
                # so the paths that already released (success, failure, NER outage) are
                # unaffected, and the ones that exec/exit never reach here.
                if claim is not None:
                    claim.release()
                if slot is not None:
                    slot.release()
                clear_current_book(run, args.label)

            if _MEMORY_RECYCLE_REQUESTED or _IMAGE_TAINTED:
                recycle_now("memory: recycling between books")

            # Self-recycle BETWEEN books (never mid-book): the Ref cache grows across books,
            # so releasing it here reclaims memory without abandoning a claimed, half-linked book.
            current_rss = worker_memory_bytes()
            if precomputed is None and recycle_needed(current_rss, RSS_CAP, processed):
                log(
                    f"recycling (current RSS {current_rss} over cap {int(RSS_CAP)}) "
                    f"after {processed} books this life"
                )
                _recycle_process()

        log(f"no more books (processed {processed} this life); exiting")
        # Leave the final heartbeat in place until the supervisor observes process exit.
        # Deleting it created a race where a still-live cleanly-exiting worker was treated
        # as stale from its original spawn time and killed with SIGTERM.
        worker_heartbeat()

    # Last moment before any book is linked and before the pool forks: re-assert the
    # quieting set right after django.setup(), because the whole Sefaria/linker/NER
    # import chain has run since then.  One line states the effective levels, so a
    # future post-mortem can tell "quieted" from "silently reconfigured back to INFO"
    # without diffing a 123 MB log.
    log("sefaria linker logs quieted: " + ", ".join(
        f"{name}={level}" for name, level in quiet_sefaria_linker_logs().items()
    ))

    if args.pool_workers:
        # Everything loaded above — Django, the library, the resolver tries, the
        # verified NER bundle — is shared copy-on-write by every forked child.  A child
        # only reopens its own SQLite handle and heartbeat; pymongo (4.x) resets its
        # own connections after fork (MongoClient._after_fork), and Django's DB
        # handles are closed so nothing inherited is used across the fork.
        #
        # That reset is what each child's first query reports as `UserWarning:
        # MongoClient opened before fork` (13 of them in run 34016397157, one per child
        # life).  The client is Sefaria's own module-level handle, created when the
        # library is loaded — i.e. necessarily before this fork, because loading once
        # and sharing the result IS the pool.  Creating a client per child would mean
        # rebinding Sefaria's global `db` inside the child, which this repo does not
        # own; closing the parent's client first is not obviously reversible in the
        # pinned pymongo, and a client the children cannot reopen would break every
        # relink.  So the warning stays visible and unfiltered: it names a real
        # constraint of this design, and the fork-time inventory above says exactly
        # which threads it is about.
        con.close()

        def _child_setup(label):
            nonlocal con, heartbeat_path
            args.label = label
            con, heartbeat_path = prepare_pool_child(args.snapshot, run, label)
            install_memory_pressure_handler()
            worker_heartbeat()

        governor = None
        if POOL_MEMORY_GOVERNOR and mem_available_bytes() is not None:
            soft, hard = pool_memory_floors()
            governor = PoolMemoryGovernor(log=log, soft_floor=soft, hard_floor=hard)
            log(f"pool memory governor: soft floor {format_bytes_gb(soft)}, hard floor "
                f"{format_bytes_gb(hard)} MemAvailable, victims from "
                f"{format_bytes_gb(POOL_MEMORY_MIN_VICTIM_BYTES)} private, grace "
                f"{POOL_MEMORY_GRACE_SECONDS:.0f}s")
        else:
            log("pool memory governor: off")
        log(f"pool master: forking {args.pool_workers} resolver child(ren) from the loaded library")
        code = run_pool(
            args.pool_workers, run, args.label, _child_setup, _worker_loop,
            restart_limit=max(0, int(os.environ.get("LINKER_POOL_RESTART_LIMIT", "2"))),
            stall_seconds=float(os.environ.get("LINKER_POOL_STALL_SECONDS", "1800")),
            log=log, governor=governor,
        )
        worker_heartbeat()
        sys.exit(code)

    _worker_loop()


if __name__ == "__main__":
    main()
