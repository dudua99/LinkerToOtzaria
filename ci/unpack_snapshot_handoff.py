#!/usr/bin/env python3
"""Decompress the same-host snapshot handoff in place, verifying it in the same read.

The SeforimLibrary build leaves lines_snapshot.db.zst at a content-addressed path on
this host. Copying it into the workspace, hashing the copy and then decompressing it
wrote ~1.5 GB nobody needed and read it four times. Here ONE open file description
feeds both sha256 and zstd, so the decompressed bytes are exactly the bytes whose
digest was checked: a handoff pruned or replaced after the open cannot slip through,
and there is no hash-then-reread window at all. The output takes its final name only
after the digest matched and zstd exited cleanly. Anything else removes the partial
output and exits 1, and the caller downloads the release exactly as before.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
CHUNK_BYTES = 4 * 1024 * 1024


def unpack(source: Path, expected_sha256: str, destination: Path) -> str | None:
    """Return None on success, otherwise why the handoff cannot be used."""
    if not _HEX64.fullmatch(expected_sha256):
        return "expected digest is not 64 lowercase hex characters"
    temporary = destination.with_name(f".{destination.name}.tmp-{os.getpid()}")
    temporary.unlink(missing_ok=True)
    digest = hashlib.sha256()
    try:
        # O_NONBLOCK: a FIFO planted at the path must fail fast, not hang the job.
        fd = os.open(source, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError as error:
        return f"cannot open {source}: {error}"
    try:
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return f"{source} is not a regular file"
            with temporary.open("xb") as output:
                process = subprocess.Popen(["zstd", "-q", "-d", "-c"],
                                           stdin=subprocess.PIPE, stdout=output)
                try:
                    for chunk in iter(lambda: stream.read(CHUNK_BYTES), b""):
                        digest.update(chunk)
                        process.stdin.write(chunk)
                except BrokenPipeError:
                    pass  # zstd rejected the stream; its exit status says so below.
                finally:
                    try:
                        process.stdin.close()
                    except BrokenPipeError:
                        pass
                    code = process.wait()
        problems = []
        if code != 0:
            problems.append(f"zstd exited {code}")
        actual = digest.hexdigest()
        if actual != expected_sha256:
            problems.append(f"sha256 of the bytes read is {actual}, not the pinned {expected_sha256}")
        if problems:
            return "; ".join(problems)
        os.replace(temporary, destination)
        return None
    except OSError as error:
        return f"{type(error).__name__}: {error}"
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="the handoff lines_snapshot.db.zst")
    parser.add_argument("expected_sha256", help="the pinned digest of the compressed bytes")
    parser.add_argument("destination", type=Path, help="where lines_snapshot.db goes")
    args = parser.parse_args(argv)
    reason = unpack(args.source, args.expected_sha256, args.destination)
    if reason is not None:
        print(f"same-host snapshot handoff rejected: {reason}", file=sys.stderr)
        return 1
    print(f"decompressed {args.source} -> {args.destination} (sha256 {args.expected_sha256} verified in the same read)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
