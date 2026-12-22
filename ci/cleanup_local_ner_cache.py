#!/usr/bin/env python3
"""Remove one completed request's durable local checkpoints and sweep stale local state."""
from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import re
import shutil
import time

HEX64 = re.compile(r"[0-9a-f]{64}")
LOCK_PREFIX = ".save-"
LOCK_SUFFIX = ".lock"
PAYLOAD = "linker_links.zst"
RECENT_PAYLOADS = 2


def exact_child(parent: Path, request_id: str) -> Path:
    target = (parent / request_id).resolve()
    if target.parent != parent or target.name != request_id:
        raise RuntimeError("resolved local checkpoint target escaped its exact namespace")
    return target


def newest_mtime(path: Path) -> float:
    """Latest mtime anywhere under path; symlinks are not followed."""
    newest = path.lstat().st_mtime
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except FileNotFoundError:
                pass
    return newest


def sweep_stale(root: Path, keep: str, max_age_days: float, now: float) -> list[Path]:
    """Remove other requests' checkpoints untouched for max_age_days."""
    cutoff = now - max_age_days * 86400
    removed = []
    backups = root / "raw-ner-backups"
    for parent in (root / "raw-ner", root, backups):
        if not parent.is_dir():
            continue
        for entry in sorted(parent.iterdir()):
            if entry.name == keep or not HEX64.fullmatch(entry.name) or entry.is_symlink():
                continue
            if not entry.is_dir() or newest_mtime(entry) >= cutoff:
                continue
            # A recovery backup outlives the checkpoint it was taken from.
            if parent == backups and (root / "raw-ner" / entry.name).exists():
                continue
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry)
    # A save lock goes only with its checkpoint: a live saver may still hold it.
    for entry in sorted(root.glob(f"{LOCK_PREFIX}*{LOCK_SUFFIX}")):
        request = entry.name[len(LOCK_PREFIX):-len(LOCK_SUFFIX)]
        if request == keep or not HEX64.fullmatch(request) or not entry.is_file():
            continue
        if (root / request).exists() or entry.lstat().st_mtime >= cutoff:
            continue
        entry.unlink(missing_ok=True)
        removed.append(entry)
    return removed


def prune_payload_store(store: Path, current: str, max_age_days: float, now: float) -> list[Path]:
    """Remove retained payloads unused for max_age_days, except current and the newest ones.

    The waiting SeforimLibrary build reads this store without a lock, and falls back to
    the published release only before it starts copying. Its job is bounded at three days,
    so the caller's age limit must stay well above that; a read also counts as use.
    """
    cutoff = now - max_age_days * 86400
    removed, payloads = [], []
    if not store.is_dir():
        return removed
    for entry in sorted(store.iterdir()):
        if entry.is_symlink() or not entry.is_dir() or not HEX64.fullmatch(entry.name):
            continue
        used = newest_mtime(entry)  # before deleting a partial touches the directory
        for partial in entry.glob(f"{PAYLOAD}.tmp-*"):
            if partial.lstat().st_mtime < cutoff:
                partial.unlink(missing_ok=True)
                removed.append(partial)
        payload = entry / PAYLOAD
        written = 0
        if payload.is_file():
            written = payload.lstat().st_mtime
            used = max(used, payload.lstat().st_atime)
        if entry.name != current:
            payloads.append((written, used, entry))
    payloads.sort(key=lambda item: item[0], reverse=True)
    for index, (written, used, entry) in enumerate(payloads):
        if (written and index < RECENT_PAYLOADS) or used >= cutoff:
            continue
        shutil.rmtree(entry, ignore_errors=True)
        removed.append(entry)
    return removed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache-root", required=True)
    parser.add_argument("--request-id", required=True)
    parser.add_argument(
        "--drop-batch-checkpoint",
        action="store_true",
        help="also remove this request's batch checkpoint (only once its payload shipped)",
    )
    parser.add_argument(
        "--max-age-days",
        type=float,
        help="also remove other requests' checkpoints untouched for this many days",
    )
    parser.add_argument("--payload-store", help="also prune retained release payloads in this directory")
    parser.add_argument("--current-payload", help="sha256 of the payload that must be kept")
    args = parser.parse_args()
    if not HEX64.fullmatch(args.request_id):
        parser.error("--request-id must be 64 lowercase hexadecimal characters")
    if args.max_age_days is not None and (not math.isfinite(args.max_age_days) or args.max_age_days < 1):
        parser.error("--max-age-days must be finite and at least 1")
    if args.payload_store is not None:
        if args.max_age_days is None or not HEX64.fullmatch(args.current_payload or ""):
            parser.error("--payload-store requires --max-age-days and a sha256 --current-payload")
        if args.max_age_days <= 3:
            parser.error("payload retention must exceed the waiting build's three-day timeout")
        if not Path(args.payload_store).is_absolute() or Path(args.payload_store) == Path("/"):
            parser.error("--payload-store must be a specific absolute directory")
    root = Path(args.cache_root)
    if not root.is_absolute() or root == Path("/"):
        parser.error("--cache-root must be a specific absolute directory")
    root = root.resolve()
    target = exact_child((root / "raw-ner").resolve(), args.request_id)
    shutil.rmtree(target, ignore_errors=True)
    print(f"removed completed local raw-NER checkpoint: {target}")
    if args.drop_batch_checkpoint:
        batch = exact_child(root, args.request_id)
        shutil.rmtree(batch, ignore_errors=True)
        (root / f"{LOCK_PREFIX}{args.request_id}{LOCK_SUFFIX}").unlink(missing_ok=True)
        print(f"removed shipped local batch checkpoint: {batch}")
    if args.max_age_days is not None:
        # Hygiene only: a sweep failure must never fail a successful relink.
        try:
            for path in sweep_stale(root, args.request_id, args.max_age_days, time.time()):
                print(f"removed stale local checkpoint: {path}")
        except OSError as error:
            print(f"::warning::stale local checkpoint sweep stopped: {error}")
    if args.payload_store is not None:
        try:
            for path in prune_payload_store(Path(args.payload_store).resolve(), args.current_payload,
                                            args.max_age_days, time.time()):
                print(f"removed old retained payload: {path}")
        except OSError as error:
            print(f"::warning::retained payload pruning stopped: {error}")


if __name__ == "__main__":
    main()
