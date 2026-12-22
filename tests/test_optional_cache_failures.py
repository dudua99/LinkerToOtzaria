"""A cache write nobody needs for the result must not fail a relink that succeeded."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/relink.yml").read_text(encoding="utf-8")


class OptionalCacheFailureTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.binary = self.root / "bin"
        self.binary.mkdir()
        self.env = dict(os.environ, PATH=str(self.binary) + os.pathsep + os.environ["PATH"],
                        GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="1", LINKER_CACHE_DIR=str(self.root / "cache"),
                        RUN_DIR=str(self.root / "run"), TARGET="local")

    def stub(self, name, body):
        path = self.binary / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def bash(self, body):
        return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", body], cwd=self.root,
                              env=self.env, capture_output=True, text=True)

    def retain(self, recorded=None):
        payload = b"payload"
        digest = hashlib.sha256(payload).hexdigest()
        (self.root / "linker_links.zst").write_bytes(payload)
        (self.root / "linker_links.zst.sha256").write_text((recorded or digest) + "\n")
        self.stub("zstd", "exit 0")
        step = WORKFLOW.split("- name: Retain verified local artifact-store payload\n", 1)[1]
        body = textwrap.dedent(step.split("        run: |\n", 1)[1].split("\n      # ", 1)[0])
        return self.bash(body), self.root / "cache/artifact-store-releases" / digest

    def test_retained_payload_is_byte_exact(self):
        result, store = self.retain()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path.name for path in store.iterdir()], ["linker_links.zst"])
        self.assertEqual((store / "linker_links.zst").read_bytes(), b"payload")

    def test_full_disk_while_retaining_warns_and_leaves_no_partial_copy(self):
        self.stub("cp", 'printf pay > "${!#}"; echo "No space left on device" >&2; exit 1')
        result, store = self.retain()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::", result.stdout)
        self.assertEqual(list(store.iterdir()), [])

    def test_a_silently_short_copy_is_never_retained(self):
        self.stub("cp", 'printf pay > "${!#}"')
        result, store = self.retain()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::", result.stdout)
        self.assertEqual(list(store.iterdir()), [])

    def test_failed_optional_cleanup_does_not_override_success(self):
        self.stub("cp", 'printf pay > "${!#}"; exit 1')
        self.stub("rm", 'echo "Permission denied" >&2; exit 1')
        result, _store = self.retain()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::", result.stdout)

    def test_a_payload_that_differs_from_its_own_digest_still_fails(self):
        result, _store = self.retain(recorded="f" * 64)
        self.assertNotEqual(result.returncode, 0)

    def finish(self, rc, save):
        for name in ("checkpoints", "perf"):
            (self.root / "run" / name).mkdir(parents=True)
        (self.root / "run/changed_books.json").write_text("[]")
        (self.root / "ci").mkdir()
        for name in ("stop_ner.sh", "stop_mongod.sh"):
            (self.root / "ci" / name).write_text(f"echo {name}\n")
        body = WORKFLOW.split("          finish_compute() {\n", 1)[1].split("          trap finish_compute EXIT\n", 1)[0]
        return self.bash(
            f"save_local_checkpoint() {{ echo saved; return {save}; }}\ncapture_gpu_metrics() {{ :; }}\n"
            "finish_compute() {\n" + body + f"trap finish_compute EXIT\nexit {rc}\n")

    def test_failed_final_checkpoint_does_not_fail_a_finished_computation(self):
        result = self.finish(rc=0, save=1)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("::warning::", result.stdout)
        self.assertIn("stop_mongod.sh", result.stdout)

    def test_a_failed_computation_keeps_its_code_and_the_error(self):
        result = self.finish(rc=7, save=1)
        self.assertEqual(result.returncode, 7)
        self.assertIn("::error::failed to persist the exact local Linker checkpoint", result.stdout)


if __name__ == "__main__":
    unittest.main()
