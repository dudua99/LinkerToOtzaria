#!/usr/bin/env python3
"""Decide whether a relink can reuse the last published payload byte for byte.

An empty delta under an identical lineage packs exactly the payload already
published, so the pack, the handoff upload and a new payload release are waste.
Reuse requires ALL of: no changed/removed book, and the committed meta.json
(snapshot, book count, Sefaria tag, engine) equal to this run's, plus a
published_release.json committed beside that exact meta.json that names a live
release carrying that payload and that meta.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

HEX64 = re.compile(r"[0-9a-f]{64}")
TAG = re.compile(r"linker-release-sha256-[0-9a-f]{64}")
PUBLISHED_KEYS = {"schema_version", "release_tag", "payload_sha256", "meta_sha256"}
NO_REUSE = 10


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_published(path: Path) -> dict:
    value = _load(path)
    if not isinstance(value, dict) or set(value) != PUBLISHED_KEYS:
        raise ValueError("published_release.json does not match its exact key set")
    if value["schema_version"] != 1 or type(value["schema_version"]) is not int:
        raise ValueError("unsupported published_release.json schema")
    if not isinstance(value["release_tag"], str) or not TAG.fullmatch(value["release_tag"]):
        raise ValueError("published_release.json release_tag is not a content-addressed tag")
    for key in ("payload_sha256", "meta_sha256"):
        if not isinstance(value[key], str) or not HEX64.fullmatch(value[key]):
            raise ValueError(f"published_release.json {key} is not a sha256")
    return value


def release_matches(release: dict, published: dict) -> str | None:
    """None when the live release carries exactly the published bytes, else why not."""
    if release.get("draft") is not False:
        return "release is not published"
    assets = {item.get("name"): item.get("digest") for item in release.get("assets", [])}
    if assets.get("linker_links.zst") != "sha256:" + published["payload_sha256"]:
        return "release payload digest differs"
    if assets.get("meta.json") != "sha256:" + published["meta_sha256"]:
        return "release meta.json digest differs"
    return None


def decide(plan: dict, meta_path: Path, published_path: Path, *, sefaria_tag: str,
           fingerprint: str) -> tuple[dict | None, str]:
    if plan["changed"] or plan["removed"]:
        return None, "the plan has changed or removed books"
    if not published_path.is_file():
        return None, "no published_release.json yet"
    published = load_published(published_path)
    meta_bytes = meta_path.read_bytes()
    if hashlib.sha256(meta_bytes).hexdigest() != published["meta_sha256"]:
        return None, "meta.json is not the one published_release.json was committed with"
    meta = json.loads(meta_bytes.decode("utf-8"))
    expected = {
        "snapshot": {"sha256": plan["snapshot_sha256"], "book_count": len(plan["current_books"])},
        "sefaria": {"export_tag": sefaria_tag},
        "engine": {"ambiguity_policy": "drop", "bavli_convention": False,
                   "fingerprint": fingerprint},
    }
    for key, value in expected.items():
        if meta.get(key) != value:
            return None, f"lineage differs in {key}"
    return published, "identical lineage and an empty delta"


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("candidate", "decide"):
        pick = sub.add_parser(command)
        pick.add_argument("--plan", type=Path, required=True)
        pick.add_argument("--meta", type=Path, required=True)
        pick.add_argument("--published", type=Path, required=True)
        pick.add_argument("--sefaria-tag", required=True)
        pick.add_argument("--engine-fingerprint", required=True)
        pick.add_argument("--output", type=Path, required=True)
        if command == "decide":
            pick.add_argument("--release-json", type=Path, required=True,
                              help="`gh api` JSON of the published release; absent file = not found")
    check = sub.add_parser("verify")
    check.add_argument("--reuse", type=Path, required=True)
    check.add_argument("--release-json", type=Path, required=True)
    args = parser.parse_args()

    if args.command == "verify":
        published = load_published(args.reuse)
        why = release_matches(_load(args.release_json), published)
        if why:
            raise SystemExit(f"reuse refused: {why}")
        print(f"reuse verified: {published['release_tag']}")
        return 0

    published, reason = decide(
        _load(args.plan), args.meta, args.published,
        sefaria_tag=args.sefaria_tag, fingerprint=args.engine_fingerprint)
    if published is not None and args.command == "decide":
        if not args.release_json.is_file():
            published, reason = None, "published release not found"
        else:
            why = release_matches(_load(args.release_json), published)
            if why:
                published, reason = None, why
    if published is None:
        print(f"reuse: no ({reason})")
        return NO_REUSE
    args.output.write_text(
        json.dumps(published, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    label = "candidate (remote verification still required)" if args.command == "candidate" else "yes"
    print(f"reuse: {label} ({reason}) -> {published['release_tag']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
