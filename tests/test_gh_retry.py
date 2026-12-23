"""Release-input downloads survive a network blip and nothing else."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/relink.yml").read_text(encoding="utf-8")
HELPER = ROOT / "ci/gh_retry.sh"

# Serves assets from $ASSETS. Each line of $FAILURES is "asset<TAB>message" and is used
# up by one request, after half of the asset was already written, like a cut connection.
# "digest<TAB>absent": the release exists, but its asset is still being uploaded.
FAKE_GH = r'''#!/usr/bin/env python3
import hashlib, json, os, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ["ASSETS"])
def failure(name):
    path = Path(os.environ["FAILURES"])
    lines = path.read_text().splitlines()
    for index, line in enumerate(lines):
        asset, message = line.split("\t")
        if asset == name:
            path.write_text("".join(item + "\n" for item in lines[:index] + lines[index + 1:]))
            return message
def note(name):
    with open(os.environ["CALLS"], "a") as stream: stream.write(name + "\n")
def descriptor(name):
    data = (root / name).read_bytes()
    return {"name": name, "size": len(data), "id": 5, "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
if args[:2] == ["release", "download"]:
    target = Path(args[args.index("-D") + 1])
    for name in [args[i + 1] for i, value in enumerate(args) if value == "-p"]:
        note(name)
        if name == "lines_snapshot.db.zst" and "\tabsent" in Path(os.environ["FAILURES"]).read_text():
            sys.exit("no assets match the file pattern")
        out = target / name
        if out.exists() and "--clobber" not in args:
            sys.exit(f"{out} already exists (use `--clobber` to overwrite existing files)")
        data = (root / name).read_bytes()
        message = failure(name)
        out.write_bytes(data[:len(data) // 2] if message else data)
        if message: sys.exit(message)
elif args[0] == "api" and any("octet-stream" in item for item in args):
    note("asset")
    data = (root / "linker_links.zst").read_bytes()
    message = failure("asset")
    sys.stdout.buffer.write(data[:len(data) // 2] if message else data)
    sys.stdout.flush()
    if message: sys.exit(message)
elif args[0] == "api" and "--paginate" in args:
    note("listing")
    message = failure("listing")
    body = json.dumps([{"id": 1, "draft": False, "published_at": "2026", "assets": [descriptor("linker_links.zst")],
                        "tag_name": "linker-release-sha256-" + "a" * 64}])
    print(body)
    if message: sys.exit(message)
else:
    note("digest")
    message = failure("digest")
    if message == "absent": sys.exit(0)
    if message: sys.exit(message)
    print(descriptor("lines_snapshot.db.zst")["digest"])
'''
BLIP = "read tcp 10.0.0.1:1->1.1.1.1:443: read: connection reset by peer"


def step_script(name):
    block = WORKFLOW.split("      - name: " + name + "\n", 1)[1].split("        run: |\n", 1)[1]
    return textwrap.dedent(re.match(r"(?:          .*\n|\n)+", block).group())


class Sandbox(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(ROOT / "ci", self.root / "ci", ignore=shutil.ignore_patterns("__pycache__"))
        self.assets = self.root / "assets"
        self.assets.mkdir()
        binary = self.root / "bin"
        binary.mkdir()
        (binary / "gh").write_text(FAKE_GH)
        (binary / "sleep").write_text('#!/bin/sh\necho "sleep $1" >> "$SLEEPS"\n')
        for tool in binary.iterdir():
            tool.chmod(0o755)
        for name in ("calls", "sleeps", "failures"):
            (self.root / name).touch()
        (self.root / "temp").mkdir()
        self.env = dict(
            os.environ, PATH=f"{binary}{os.pathsep}{os.environ['PATH']}", ASSETS=str(self.assets),
            CALLS=str(self.root / "calls"), SLEEPS=str(self.root / "sleeps"),
            FAILURES=str(self.root / "failures"), RUNNER_TEMP=str(self.root / "temp"),
            GITHUB_OUTPUT=str(self.root / "output"), GITHUB_REPOSITORY="test/repo",
            GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1", RUN_DIR=str(self.root / "run"),
            LINKER_CACHE_DIR="")

    def inject(self, *failures):
        (self.root / "failures").write_text("".join(f"{a}\t{m}\n" for a, m in failures))

    def bash(self, *command):
        return subprocess.run(["bash", *command], cwd=self.root, env=self.env,
                              capture_output=True, text=True)

    def calls(self, name):
        return (self.root / "calls").read_text().split().count(name)

    def sleeps(self):
        return (self.root / "sleeps").read_text().splitlines()


@unittest.skipUnless(shutil.which("zstd"), "the inputs are zstd archives")
class ReleaseInputsTest(Sandbox):
    def setUp(self):
        super().setUp()
        changelog = b'{"books":{}}\n' * 50
        (self.assets / "changelog_diff.json").write_bytes(changelog)
        metadata = json.dumps({"changelog": {"sha256": hashlib.sha256(changelog).hexdigest()}}).encode()
        (self.assets / "release_metadata.json").write_bytes(metadata)
        self.database = os.urandom(200_000)
        raw = self.root / "raw.db"
        raw.write_bytes(self.database)
        snapshot = self.assets / "lines_snapshot.db.zst"
        subprocess.run(["zstd", "-q", str(raw), "-o", str(snapshot)], check=True)
        self.env.update(
            SEF_TAG="tag", LIBRARY_RUN_ID="7", PARENT_RUN_ATTEMPT="1",
            SNAPSHOT_SHA256=hashlib.sha256(snapshot.read_bytes()).hexdigest(),
            SEFARIA_METADATA_SHA256=hashlib.sha256(metadata).hexdigest(),
            LINKER_HANDOFF_DIR=str(self.root / "no-handoff"))
        self.routes = {
            "script": ["ci/fetch_relink_inputs.sh"],
            "workflow": ["-c", step_script(
                "Fetch inputs (snapshot = source clock; changelog = target-rewrite only)")]}

    def test_one_blip_per_input_does_not_fail_the_run(self):
        for route, command in self.routes.items():
            for name in ("changelog_diff.json", "release_metadata.json", "lines_snapshot.db.zst", "digest"):
                with self.subTest(route=route, name=name):
                    self.inject((name, BLIP))
                    result = self.bash(*command)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual((self.root / "inputs/lines_snapshot.db").read_bytes(), self.database)

    def test_wrong_bytes_are_never_fetched_twice(self):
        self.env["SNAPSHOT_SHA256"] = "b" * 64
        for route, command in self.routes.items():
            with self.subTest(route=route):
                before = self.calls("lines_snapshot.db.zst")
                self.assertNotEqual(self.bash(*command).returncode, 0)
                self.assertEqual(self.calls("lines_snapshot.db.zst") - before, 1)
        self.assertEqual(self.sleeps(), [])

    def test_a_rejected_handoff_waits_for_the_release_the_parent_is_still_uploading(self):
        # SeforimLibrary dispatches this run as soon as the handoff is written, and uploads
        # the same bytes meanwhile: a handoff that went bad must not fail the build.
        handoff = self.root / "handoff"
        bad = handoff / "snapshots" / self.env["SNAPSHOT_SHA256"] / "lines_snapshot.db.zst"
        bad.parent.mkdir(parents=True)
        bad.write_bytes(b"rotten")
        self.env["LINKER_HANDOFF_DIR"] = str(handoff)
        self.inject(("digest", "absent"), ("digest", "HTTP 502: Bad Gateway"), ("digest", "absent"))
        result = self.bash(*self.routes["workflow"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "inputs/lines_snapshot.db").read_bytes(), self.database)
        self.assertEqual(self.calls("lines_snapshot.db.zst"), 1)
        # An upload that never comes ends the wait, and the run.
        self.inject(*[("digest", "absent")] * 500)
        self.assertNotEqual(self.bash(*self.routes["workflow"]).returncode, 0)
        self.assertLess(self.calls("digest"), 200)

    def test_a_missing_handoff_also_waits_for_the_parents_upload(self):
        self.inject(("digest", "absent"), ("digest", "absent"))
        result = self.bash(*self.routes["workflow"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "inputs/lines_snapshot.db").read_bytes(), self.database)
        self.assertEqual(self.calls("lines_snapshot.db.zst"), 1)
        self.assertEqual(self.sleeps(), ["sleep 30", "sleep 30"])


@unittest.skipUnless(shutil.which("zstd"), "the inputs are zstd archives")
class ArtifactStoreTest(Sandbox):
    def setUp(self):
        super().setUp()
        store = self.root / "store"
        (store / "artifacts").mkdir(parents=True)
        (store / "artifacts/book.jsonl").write_text("{}\n" * 5000)
        (store / "meta.json").write_text("{}\n")
        subprocess.run(["tar", "-cf", str(self.root / "s.tar"), "-C", str(store), "artifacts", "meta.json"], check=True)
        subprocess.run(["zstd", "-q", str(self.root / "s.tar"), "-o", str(self.assets / "linker_links.zst")], check=True)
        self.script = step_script("Restore artifact store from the latest release")

    def test_blip_restores_the_exact_store_without_joining_two_attempts(self):
        for route, command, cache in (
                ("script", ["ci/restore_artifact_store.sh"], ""),
                ("workflow", ["-c", self.script], ""),
                ("workflow-cache", ["-c", self.script], str(self.root / "cache"))):
            for name in ("asset", "listing"):
                with self.subTest(route=route, name=name):
                    shutil.rmtree(self.root / "cache", ignore_errors=True)
                    self.env["LINKER_CACHE_DIR"] = cache
                    self.inject((name, BLIP))
                    result = self.bash(*command)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual((self.root / "artifacts/book.jsonl").read_text(), "{}\n" * 5000)
                    if cache:
                        kept = [path.name for path in (self.root / "cache").rglob("*") if path.is_file()]
                        self.assertEqual(kept, ["linker_links.zst"])


class HelperTest(Sandbox):
    def setUp(self):
        self.assertTrue(HELPER.is_file(), "no shared download retry exists")
        super().setUp()
        (self.assets / "a.bin").write_bytes(b"0123456789")

    DOWNLOAD = ("gh", "release", "download", "tag", "-p", "a.bin", "-D", ".", "--clobber")

    def test_attempts_are_bounded(self):
        self.inject(*[("a.bin", BLIP)] * 5)
        result = self.bash("ci/gh_retry.sh", *self.DOWNLOAD)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.calls("a.bin"), 3)
        self.assertEqual(self.sleeps(), ["sleep 10", "sleep 20"])
        self.assertIn("connection reset by peer", result.stderr)

    def test_transient_messages_are_retried(self):
        for message in ("HTTP 502: Bad Gateway (https://api.github.com/x)", "HTTP 429: too many",
                        'Get "https://x": EOF', "unexpected EOF", "net/http: TLS handshake timeout",
                        "stream error: stream ID 1; INTERNAL_ERROR; received from peer"):
            with self.subTest(message=message):
                self.inject(("a.bin", message))
                self.assertEqual(self.bash("ci/gh_retry.sh", *self.DOWNLOAD).returncode, 0)

    def test_refusals_and_unknown_errors_are_final(self):
        for message in ("HTTP 401: Bad credentials", "HTTP 403: Forbidden", "HTTP 404: Not Found",
                        "HTTP 403: API rate limit exceeded; timed out", "release not found", "disk full"):
            with self.subTest(message=message):
                before = self.calls("a.bin")
                self.inject(("a.bin", message))
                self.assertEqual(self.bash("ci/gh_retry.sh", *self.DOWNLOAD).returncode, 1)
                self.assertEqual(self.calls("a.bin") - before, 1)
        self.assertEqual(self.sleeps(), [])

    def test_failed_output_file_and_partial_stdout_are_never_exposed(self):
        (self.assets / "linker_links.zst").write_bytes(b"x" * 100)
        request = ("gh", "api", "-H", "Accept: application/octet-stream", "url")
        self.inject(("asset", "HTTP 404: Not Found"), ("asset", "HTTP 404: Not Found"))
        self.assertEqual(self.bash("ci/gh_retry.sh", "--output", "out", *request).returncode, 1)
        self.assertFalse((self.root / "out").exists())
        self.assertEqual(self.bash("ci/gh_retry.sh", *request).stdout, "")
        self.assertEqual(list((self.root / "temp").iterdir()), [])

    def test_download_that_could_not_be_repeated_is_rejected(self):
        self.assertEqual(self.bash("ci/gh_retry.sh", *self.DOWNLOAD[:-1]).returncode, 2)
        self.assertEqual(self.calls("a.bin"), 0)


class CoverageTest(unittest.TestCase):
    def test_every_release_input_download_uses_the_shared_retry(self):
        # The publish job is a short hosted job with its own rerun contract.
        sources = {"relink.yml": WORKFLOW.split("\n  publish:\n", 1)[0]}
        for name in ("fetch_relink_inputs.sh", "restore_artifact_store.sh", "restore_ner_checkpoint.sh"):
            sources[name] = (ROOT / "ci" / name).read_text(encoding="utf-8")
        for name, source in sources.items():
            commands = re.findall(r"^.*(?:gh release download|gh api -H 'Accept: application/octet).*$", source, re.M)
            self.assertTrue(commands, name)
            for command in commands:
                self.assertIn("bash ci/gh_retry.sh ", command, name)


if __name__ == "__main__":
    unittest.main()
