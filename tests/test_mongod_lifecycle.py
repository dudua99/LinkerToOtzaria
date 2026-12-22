"""mongod must not outlive the job that started it.

Failed recovery attempt 34015274945 ended with the runner's generic reaper printing
`Terminate orphan process: pid (1413) (mongod)` in *Complete job* — that reaper runs
only on a clean exit, so a runner death or a hard cancel leaves the --fork daemon
behind.  ci/stop_mongod.sh is the owned stop path; these tests drive it against a stub
daemon in a sandbox and lock the two guards that keep it from stopping anything else.
"""
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
STOP = ROOT / "ci" / "stop_mongod.sh"
SCOPE_TOOL = ROOT / "ci" / "process_scope.py"


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@unittest.skipUnless(sys.platform.startswith("linux"), "process ownership is Linux-only")
class StopMongodTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cache = Path(self.temp.name)
        (self.cache / "mongo-data").mkdir()
        self.scope = self.cache / "mongod.scope.json"
        self.owner = self.cache / "mongod.owner"
        self.pidfile = self.cache / "mongod.pid"
        self.daemon = None
        self.addCleanup(self._kill_daemon)
        self.addCleanup(self.temp.cleanup)

    def _kill_daemon(self):
        if self.daemon is not None and self.daemon.poll() is None:
            self.daemon.kill()
            self.daemon.wait(timeout=10)

    def _start_daemon(self):
        """A stand-in for `mongod --fork`: its own session leader, carrying the same
        --dbpath argument the ownership scope is bound to."""
        stub = self.cache / "stub_mongod.py"
        stub.write_text("import time\nwhile True:\n    time.sleep(0.2)\n", encoding="utf-8")
        self.daemon = subprocess.Popen(
            [sys.executable, str(stub), "--dbpath", f"{self.cache}/mongo-data", "--fork"],
            start_new_session=True,
        )
        self.pidfile.write_text(str(self.daemon.pid), encoding="ascii")
        return self.daemon.pid

    def _record(self, pid):
        subprocess.run(
            [
                sys.executable, str(SCOPE_TOOL), "record",
                "--state", str(self.scope), "--pid", str(pid),
                "--kind", "mongod", "--expect", f"--dbpath {self.cache}/mongo-data",
            ],
            check=True,
        )

    def _stop(self, owner="42:1"):
        env = dict(os.environ, LINKER_CACHE_DIR=str(self.cache), LINKER_MONGO_OWNER=owner)
        result = subprocess.run(
            ["bash", str(STOP)], env=env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, result.stdout)
        return lines[0]

    def test_owned_daemon_is_stopped_and_named(self):
        pid = self._start_daemon()
        self._record(pid)
        self.owner.write_text("42:1", encoding="ascii")
        self.assertEqual(self._stop(), f"mongod: stopped pid {pid}")
        deadline = time.time() + 10
        while _alive(pid) and time.time() < deadline:
            time.sleep(0.05)
        self.daemon.wait(timeout=10)
        self.assertFalse(self.scope.exists())
        self.assertFalse(self.owner.exists())
        self.assertFalse(self.pidfile.exists())

    def test_no_recorded_daemon_says_so_instead_of_staying_silent(self):
        self.assertEqual(self._stop(), "mongod: not running")

    def test_another_runs_daemon_is_never_stopped(self):
        pid = self._start_daemon()
        self._record(pid)
        self.owner.write_text("99:1", encoding="ascii")
        self.assertEqual(
            self._stop(owner="42:1"),
            "mongod: owned by 99:1, not 42:1 — left running",
        )
        self.assertTrue(_alive(pid))
        self.assertTrue(self.scope.exists())

    def test_daemon_that_already_died_is_reported_as_not_running(self):
        pid = self._start_daemon()
        self._record(pid)
        self.owner.write_text("42:1", encoding="ascii")
        os.kill(pid, signal.SIGKILL)
        self.daemon.wait(timeout=10)
        self.assertEqual(self._stop(), "mongod: not running")
        self.assertFalse(self.scope.exists())


FAKE_MONGOD = """#!/usr/bin/env python3
import os, sys, time
args = sys.argv[1:]
value = lambda name: args[args.index(name) + 1]
cache = os.path.dirname(value("--dbpath"))
mode = os.environ.get("FAKE_MONGOD", "ok")
if "--fork" in args:
    # The real daemon forks twice around setsid, so it leads no process group.
    if os.fork():
        while not os.path.exists(cache + "/ready"):
            if os.path.exists(cache + "/failed"): os._exit(48)
            time.sleep(0.05)
        os._exit(0)
    os.setsid()
    if os.fork(): os._exit(0)
    for fd in (0, 1, 2): os.dup2(os.open(os.devnull, os.O_RDWR), fd)
with open(value("--logpath"), "w") as log: log.write("Address already in use" if mode == "fail" else "starting")
if mode == "fail":
    open(cache + "/failed", "w").close()
    sys.exit(48)
with open(value("--pidfilepath"), "w") as stream: stream.write(str(os.getpid()) + "\\n")
if mode != "hang":
    time.sleep(0.5)
    open(cache + "/ready", "w").close()
time.sleep(120)
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "process ownership is Linux-only")
class StartMongodTest(unittest.TestCase):
    """setup_stack.sh's own start block, then the real stop script, against a fake mongod."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.cache = Path(temporary.name)
        self.addCleanup(self._kill_all)
        binary = self.cache / "bin"
        binary.mkdir()
        # Only this sandbox's daemon: another mongod on the machine is not our subject.
        for name, body in {
            "mongod": FAKE_MONGOD,
            "mongosh": f'#!/bin/sh\n[ -e "{self.cache}/ready" ]\n',
            "pgrep": f'#!/bin/sh\n[ "$1" = -ax ] && list=-a\nexec /usr/bin/pgrep $list -f -- "[-]-dbpath {self.cache}/mongo-data"\n',
        }.items():
            (binary / name).write_text(body, encoding="utf-8")
            (binary / name).chmod(0o755)
        self.env = dict(os.environ, PATH=f"{binary}{os.pathsep}{os.environ['PATH']}",
                        LINKER_CACHE_DIR=str(self.cache), LINKER_MONGO_OWNER="42:1",
                        CACHE=str(self.cache), PROCESS_SCOPE=str(SCOPE_TOOL))
        setup = (ROOT / "ci/setup_stack.sh").read_text(encoding="utf-8")
        self.block = "  MONGO_CACHE_GB=" + setup.split("  MONGO_CACHE_GB=", 1)[1].split(
            '\nfi\nif [ "$STACK_ROLE" != ner ] && [ ! -f "$DUMP_MARKER" ]', 1)[0]

    def _pids(self):
        found = subprocess.run(["/usr/bin/pgrep", "-f", "--", f"[-]-dbpath {self.cache}/mongo-data"],
                               capture_output=True, text=True).stdout
        return [int(pid) for pid in found.split()]

    def _kill_all(self):
        for pid in self._pids():
            os.kill(pid, signal.SIGKILL)

    def _start(self, **env):
        return subprocess.run(["bash", "-euo", "pipefail", "-c", self.block], env=dict(self.env, **env),
                              cwd=self.cache, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=40)

    def _stop(self):
        return subprocess.run(["bash", str(STOP)], env=self.env, text=True, timeout=60,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout.strip()

    def test_started_daemon_is_ready_owned_and_really_stopped(self):
        # Runs 50684677833, 50650907718, 50122317201: "could not be bound", then
        # "not running" while the daemon lived on to the end of the job.
        result = self._start()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue((self.cache / "ready").exists())
        self.assertTrue((self.cache / "mongod.log").is_file())
        pid = int((self.cache / "mongod.pid").read_text())
        self.assertIn(f"mongod: owned pid {pid} (run 42:1)", result.stdout)
        # A second setup of the same run adopts it instead of starting another one.
        self.assertIn(f"mongod: owned pid {pid} (run 42:1)", self._start().stdout)
        self.assertEqual(self._stop(), f"mongod: stopped pid {pid}")
        self.assertEqual(self._pids(), [])
        self.assertEqual(self._stop(), "mongod: not running")

    def test_a_daemon_that_dies_on_start_fails_setup_with_its_reason(self):
        result = self._start(FAKE_MONGOD="fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::mongod", result.stdout)
        self.assertIn("Address already in use", result.stdout)

    def test_a_daemon_that_never_answers_is_bounded_and_not_left_behind(self):
        self.assertIn("LINKER_MONGO_START_SECONDS", self.block)
        result = self._start(FAKE_MONGOD="hang", LINKER_MONGO_START_SECONDS="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::mongod", result.stdout)
        self.assertEqual(self._pids(), [])

    def test_an_unowned_live_daemon_is_never_reported_as_not_running(self):
        (self.cache / "ready").touch()
        daemon = subprocess.Popen([str(self.cache / "bin/mongod"), "--dbpath", f"{self.cache}/mongo-data",
                                   "--logpath", f"{self.cache}/mongod.log",
                                   "--pidfilepath", f"{self.cache}/other.pid"])
        self.addCleanup(daemon.wait)
        self.addCleanup(daemon.kill)
        while not (self.cache / "other.pid").exists():
            time.sleep(0.05)
        self.assertEqual(self._stop(), f"mongod: pid {daemon.pid} is running without an ownership scope — left running")
        self.assertTrue(_alive(daemon.pid))

    def test_cancellation_during_startup_has_owned_cleanup(self):
        process = subprocess.Popen(
            ["bash", "-euo", "pipefail", "-c", self.block],
            env=dict(self.env, FAKE_MONGOD="hang"), cwd=self.cache,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 10
        while not (self.cache / "mongod.owner").exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(process.communicate()[0])
            time.sleep(0.05)
        self.assertTrue((self.cache / "mongod.scope.json").is_file())
        process.terminate()
        output, _ = process.communicate(timeout=15)
        self.assertEqual(process.returncode, 143, output)
        self.assertEqual(self._pids(), [])
        self.assertFalse((self.cache / "mongod.scope.json").exists())


class MongodOwnershipContractTest(unittest.TestCase):
    """The wiring itself: a stop path on every exit, and a pid worth stopping."""

    def setUp(self):
        self.workflow = (ROOT / ".github" / "workflows" / "relink.yml").read_text(encoding="utf-8")
        self.setup = (ROOT / "ci" / "setup_stack.sh").read_text(encoding="utf-8")

    def test_setup_stack_records_an_identity_bound_owner_for_the_daemon(self):
        self.assertIn('--pidfilepath "$MONGO_PIDFILE"', self.setup)
        self.assertRegex(
            self.setup,
            r'record --state "\$MONGO_SCOPE" --pid "\$MONGO_PID"',
        )
        self.assertIn('--kind mongod --expect "--dbpath $CACHE/mongo-data"', self.setup)
        self.assertIn('> "$MONGO_OWNER_FILE"', self.setup)

    def test_every_exit_path_of_a_mongod_job_stops_it(self):
        # Both owning steps have an EXIT trap, plus independent always() cleanup
        # steps for compute and resolver after an interrupted owning step.
        self.assertEqual(self.workflow.count("bash ci/stop_mongod.sh"), 4)
        for owner in ("finish_compute", "finish_resolver"):
            with self.subTest(owner=owner):
                trap = self.workflow.split(f"{owner}() {{", 1)[1].split(f"trap {owner} EXIT", 1)[0]
                self.assertIn("bash ci/stop_mongod.sh", trap)
        always_cleanups = re.findall(
            r"if: always\(\)(?:(?!- name:).)*?bash ci/stop_mongod\.sh",
            self.workflow,
            re.S,
        )
        self.assertEqual(len(always_cleanups), 2)

    def test_the_stop_script_prints_one_line_and_never_fails_the_job(self):
        script = STOP.read_text(encoding="utf-8")
        self.assertIn('echo "mongod: not running"', script)
        self.assertIn('echo "mongod: stopped pid $PID"', script)
        for exit_code in re.findall(r"^exit (\d+)$", script, re.M):
            self.assertEqual(exit_code, "0", script)


if __name__ == "__main__":
    unittest.main()
