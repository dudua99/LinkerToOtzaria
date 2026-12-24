#!/usr/bin/env python3
"""Prepare exact upstream sources for dependency-free CPU differential tests.

Downloads six files at the pinned Sefaria commit, then applies the known
production patch and the candidate patch separately. No database, model, GPU,
Sefaria runtime, or mutable upstream branch is required. The destination must be
empty; inputs and their digests are retained for an auditable comparison.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.request import urlopen

SEFARIA_COMMIT = "59291d9f8754de0062711bc1cd49214b0e618fc5"
BASELINE_COMMIT = "d32a1adba00867e5233f1666bb742e20a9a5fed9"
SOURCE_FILES = (
    "sefaria/model/text.py",
    "sefaria/model/linker/ref_resolver.py",
    "sefaria/model/linker/referenceable_book_node.py",
    "sefaria/model/linker/match_template.py",
    "sefaria/model/linker/linker.py",
    "sefaria/helper/normalization.py",
)
ROOT = Path(__file__).resolve().parents[1]


def fetch(url):
    with urlopen(url, timeout=30) as response:
        data = response.read(4 * 1024 * 1024 + 1)
    if not data or len(data) > 4 * 1024 * 1024:
        raise RuntimeError(f"empty or oversized pinned source: {url}")
    return data


def prepare(destination, candidate_patch, github_env=None):
    destination = Path(destination).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise RuntimeError("validation destination must be empty (inputs are not overwritten)")
    destination.mkdir(parents=True, exist_ok=True)
    baseline_patch = subprocess.run(
        ["git", "show", f"{BASELINE_COMMIT}:ci/sefaria_resolver.patch"],
        cwd=ROOT, capture_output=True, check=False,
    )
    baseline_bytes = baseline_patch.stdout if baseline_patch.returncode == 0 else fetch(
        f"https://raw.githubusercontent.com/Otzaria/LinkerToOtzaria/{BASELINE_COMMIT}/ci/sefaria_resolver.patch"
    )
    patches = {"baseline": baseline_bytes, "optimized": Path(candidate_patch).read_bytes()}
    urls = [f"https://raw.githubusercontent.com/Sefaria/Sefaria-Project/{SEFARIA_COMMIT}/{path}"
            for path in SOURCE_FILES]
    with ThreadPoolExecutor(max_workers=4) as executor:
        data = dict(zip(SOURCE_FILES, executor.map(fetch, urls)))
    for name, patch in patches.items():
        target = destination / name
        target.mkdir()
        for relative, content in data.items():
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        patch_path = destination / f"{name}.patch"
        patch_path.write_bytes(patch)
        subprocess.run(["git", "apply", "--check", str(patch_path)], cwd=target, check=True)
        subprocess.run(["git", "apply", str(patch_path)], cwd=target, check=True)
    metadata = {
        "sefaria_commit": SEFARIA_COMMIT,
        "baseline_linker_commit": BASELINE_COMMIT,
        "source_sha256": {key: hashlib.sha256(value).hexdigest() for key, value in data.items()},
        "patch_sha256": {key: hashlib.sha256(value).hexdigest() for key, value in patches.items()},
    }
    (destination / "validation_inputs.json").write_text(json.dumps(metadata, indent=2) + "\n")
    variables = {
        "SEFARIA_CPU_SOURCE": str(destination / "optimized"),
        "SEFARIA_CPU_BASELINE": str(destination / "baseline"),
        "REQUIRE_CPU_UPSTREAM_TESTS": "1",
    }
    text = "".join(f"{key}={value}\n" for key, value in variables.items())
    if github_env:
        with open(github_env, "a", encoding="utf-8") as stream:
            stream.write(text)
    print(text, end="")
    return variables


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--candidate-patch", default=str(ROOT / "ci/sefaria_resolver.patch"))
    parser.add_argument("--github-env", default=None,
                        help="append exact test environment to this GITHUB_ENV file")
    args = parser.parse_args()
    prepare(args.destination, args.candidate_patch, args.github_env)


if __name__ == "__main__":
    main()
