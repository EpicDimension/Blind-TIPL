"""Exercise worker recovery and durable service data through the runtime."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from contextlib import closing
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from d0 import Pool
from native_test_paths import BUILD, native_executable, native_timeout
from pid import Limits
import lifetime
from pid_service import runtime
from pid_service.backup import backup_queue
from pid_service.cache import CacheCatalog
from pid_service.runtime import Slot, WorkerOptions, Workers, _forward_stderr
from pid_service.store import SQLiteStore
from lifetime import start_worker


def job(source):
    return {"project": "test", "payload": {
        "entry": "main.xd", "files": {"main.xd": source}, "optimize": False,
    }}


def move(x, y):
    return job(f"program $move(x,y) {{0=[x,y] (x||y)}}\n$move({x},{y})\n")


class ServiceRuntimeTests(unittest.TestCase):
    def setUp(self):
        BUILD.mkdir(exist_ok=True)
        temp = TemporaryDirectory(dir=BUILD, prefix="service-runtime-")
        self.directory = Path(temp.name)
        self.addCleanup(temp.cleanup)

    def native(self):
        program = native_executable("d0", variable="D0_CPP_EXE", require_override=True)
        if not program.is_file():
            self.skipTest("build d0 or set D0_CPP_EXE")
        return str(program)

    def options(self, **extra):
        return WorkerOptions(gmp=self.native(), work_dir=self.directory, checkpoint_every=1,
                             job_timeout=native_timeout(8), ipc_timeout=native_timeout(6), **extra)

    @staticmethod
    def evaluate(slot, source):
        return slot.execute(source, lambda: True, Event())

    def test_park_after_a_parse_error_keeps_the_confirmed_checkpoint(self):
        cache = self.directory / "park"
        with closing(Slot("worker", self.options(cache_dir=cache))) as slot:
            self.assertEqual(self.evaluate(slot, move(3, 4))["stdout"], "0 7\n")
            slot.park(Event())
            self.assertIsNone(slot.process)
            database, = cache.glob("*.sqlite")
            confirmed = database.read_bytes()
            self.assertEqual(self.evaluate(slot, job("program {"))["reason"], "script")
            slot.park(Event())
            self.assertIsNone(slot.process)
            self.assertEqual(database.read_bytes(), confirmed)
            self.assertEqual(self.evaluate(slot, move(9, 4))["stdout"], "0 13\n")

    def test_linux_park_signals_remaining_group_before_reaping_its_leader(self):
        events, observed = [], Event()
        child = Mock(pid=123, returncode=None)
        child.stdout.readline.return_value = b'{"checkpoint":false}\n'

        def reap(*args, **kwargs):
            events.append("reap")
            child.returncode = 0
            observed.set()
            return 0

        def observe(kind, pid, flags):
            self.assertEqual((kind, pid), (kernel.P_PID, child.pid))
            self.assertEqual(flags & ~kernel.WNOHANG, kernel.WEXITED | kernel.WNOWAIT)
            events.append("poll-exit" if flags & kernel.WNOHANG else "observe-exit")
            observed.set()
            return SimpleNamespace(si_pid=pid)

        def signal_group(pid, signum):
            self.assertEqual((pid, signum), (child.pid, 9))
            events.append("signal-after-reap" if child.returncode is not None else "signal-owned-group")

        child.wait.side_effect = child.poll.side_effect = reap
        kernel = SimpleNamespace(name="posix", environ={}, getpid=os.getpid, killpg=signal_group,
                                 P_PID=1, WEXITED=1, WNOWAIT=2, WNOHANG=4, waitid=observe)
        platform = SimpleNamespace(platform="linux", executable=sys.executable)
        slot = Slot("group-test", WorkerOptions(work_dir=self.directory))
        with (patch.object(lifetime, "sys", platform), patch.object(runtime, "sys", platform),
              patch.object(lifetime, "os", kernel), patch.object(runtime, "os", kernel),
              patch.object(runtime, "signal", SimpleNamespace(SIGKILL=9, SIGCHLD=17, SIG_IGN=1, getsignal=lambda _: 0)),
              patch.object(lifetime, "current_thread", return_value=object()),
              patch.object(runtime.subprocess, "Popen", return_value=child) as launch):
            slot._start("test")
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
            try:
                self.assertTrue(observed.wait(3))
                slot.park(Event())
                self.assertIsNone(slot.process)
            finally:
                slot.close(force=True)
        self.assertIn("observe-exit", events)
        self.assertIn("poll-exit", events)
        self.assertIn("signal-owned-group", events)
        self.assertLess(events.index("signal-owned-group"), events.index("reap"))
        self.assertNotIn("signal-after-reap", events)

    def test_linux_slot_signals_only_an_owned_group(self):
        kernel = Mock(name="linux")
        kernel.name = "posix"
        kernel.WEXITED, kernel.WNOWAIT, kernel.WNOHANG = 1, 2, 4
        with (patch.object(runtime, "os", kernel), patch.object(lifetime, "os", kernel),
              patch.object(runtime, "sys", SimpleNamespace(platform="linux")),
              patch.object(runtime, "signal", SimpleNamespace(SIGKILL=9))):
            for returncode, error, expected in ((None, None, 1), (0, None, 0),
                                                (None, ChildProcessError(), 0)):
                with self.subTest(returncode=returncode, error=error):
                    child = Mock(pid=123, returncode=returncode)
                    kernel.waitid.side_effect = error
                    kernel.waitid.return_value = None
                    kernel.killpg.reset_mock()
                    slot = Slot("group-test", WorkerOptions())
                    slot._kill(child)
                    slot._kill(child)
                    self.assertEqual(kernel.killpg.call_count, expected)

    def test_linux_graceful_close_signals_before_reaping_its_leader(self):
        for exited in (True, False, None):
            with self.subTest(exited=exited):
                slot = Slot("group-test", WorkerOptions(ipc_timeout=.01))
                slot.scratch, slot.process = Mock(), Mock(pid=123, returncode=None)
                child = slot.process
                events = []

                def reap(*, timeout):
                    events.append("reap")
                    child.returncode = 0
                    return 0

                child.wait.side_effect = reap
                kernel = SimpleNamespace(name="posix", killpg=lambda *_: events.append("signal"))
                with (patch.object(runtime, "os", kernel),
                      patch.object(runtime, "sys", SimpleNamespace(platform="linux")),
                      patch.object(runtime, "signal", SimpleNamespace(SIGKILL=9)),
                      patch.object(runtime, "linux_child_exited", return_value=exited)):
                    slot.close()
                self.assertEqual(events, ["reap"] if exited is None else ["signal", "reap"])

    @unittest.skipUnless(sys.platform == "linux", "Linux process groups required")
    def test_linux_graceful_close_retires_only_its_own_descendants(self):
        from select import select

        sleeper = [sys.executable, "-B", "-c", "import time; time.sleep(8)"]
        code = ("import subprocess, sys\n"
                "subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)\n"
                "print('ready', flush=True)\n"
                "sys.stdin.buffer.read()\n")
        slot = Slot("group-test", WorkerOptions(ipc_timeout=2))
        with (subprocess.Popen(sleeper, stdin=subprocess.DEVNULL) as unrelated,
              subprocess.Popen([sys.executable, "-B", "-c", code, *sleeper],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True) as process):
            try:
                slot.process, slot.scratch = process, Mock()
                self.assertTrue(select([process.stdout], [], [], 2)[0])
                self.assertEqual(process.stdout.readline(), b"ready\n")
                # The grandchild holds the writer. Keep a separate read end so
                # closing the Slot's pipes cannot itself produce this EOF.
                with os.fdopen(os.dup(process.stdout.fileno()), "rb", buffering=0) as reader:
                    slot.close()
                    self.assertEqual(process.returncode, 0)
                    self.assertTrue(select([reader], [], [], 2)[0])
                    self.assertEqual(reader.read(1), b"")
                    self.assertIsNone(unrelated.poll())
            finally:
                slot.close(force=True)
                unrelated.terminate()

    def test_linux_slot_rejects_automatic_reaping_before_launch(self):
        slot = Slot("group-test", WorkerOptions(work_dir=self.directory))
        with (patch.object(runtime, "sys", SimpleNamespace(platform="linux")),
              patch.object(runtime, "signal", SimpleNamespace(SIGCHLD=17, SIG_IGN=1, getsignal=lambda _: 1)),
              patch.object(runtime.subprocess, "Popen") as launch):
            with self.assertRaisesRegex(OSError, "SIGCHLD"):
                slot._start("test")
            launch.assert_not_called()

    def test_graceful_slot_close_waits_before_forcing_its_group(self):
        for expires in (False, True):
            with self.subTest(expires=expires):
                slot = Slot("group-test", WorkerOptions())
                slot.scratch, slot.process = Mock(), Mock()
                events = []

                def wait(*, timeout):
                    events.append(("wait", timeout))
                    if len(events) == 1 and expires:
                        raise subprocess.TimeoutExpired("slot", timeout)
                    return -9 if expires else 0

                slot.process.wait.side_effect = wait
                with (patch.object(runtime, "sys", SimpleNamespace(platform="win32")),
                      patch.object(slot, "_kill", side_effect=lambda _: events.append("signal"))):
                    slot.close()
                expected = [("wait", 5), "signal"] if expires else [("wait", 5)]
                self.assertEqual(events, [*expected, ("wait", lifetime._CLOSE_GRACE)])

    def test_stop_ends_the_grace_period_during_late_retirement(self):
        slot = Slot("stopping", WorkerOptions())
        slot.scratch, slot.process = Mock(), Mock()
        slot.release = release = Mock()
        child, stop = slot.process, Event()
        child.poll.return_value = None
        child.stdin.close.side_effect = stop.set
        with patch.object(runtime, "sys", SimpleNamespace(platform="win32")):
            slot.close(stop=stop)
        release.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=lifetime._CLOSE_GRACE)

    def test_park_keeps_only_a_retryable_reply_on_the_live_pipe(self):
        for frame, retire in ((b'{"checkpoint":false}\n', False), (b'{}\n', True),
                              (b'{"checkpoint":1}\n', True), (b'{"checkpoint":true}', True),
                              (b' ' * 256, True), (b'', True)):
            with self.subTest(frame=frame):
                slot = Slot("worker", WorkerOptions())
                slot.process = Mock()
                slot.process.poll.return_value = None
                slot.process.stdout.readline.return_value = frame
                with patch.object(slot, "close") as close, patch.object(runtime, "linux_child_exited", return_value=False):
                    slot.park(Event())
                if retire:
                    close.assert_called_once_with(force=True)
                else:
                    close.assert_not_called()

    def test_park_retires_a_slot_that_misses_its_ipc_deadline(self):
        slot = Slot("worker", WorkerOptions(ipc_timeout=.03))
        slot.process = process = Mock()
        slot.scratch = Mock()
        interrupted = Event()
        slot.release = Mock(side_effect=interrupted.set)

        def pending(_):
            self.assertTrue(interrupted.wait(2), "checkpoint deadline did not interrupt the pending read")
            return b'{"checkpoint":true}\n'

        process.stdout.readline.side_effect = pending
        with patch("pid_service.runtime.os.killpg", create=True) as kill_group:
            slot.park(Event())
        self.assertTrue(interrupted.is_set())
        self.assertIsNone(slot.process)
        process.kill.assert_not_called()
        kill_group.assert_not_called()

    def test_slot_retires_a_worker_with_an_incomplete_result(self):
        for frame in (b'{}\n', b'{"stdout":"7","stderr":"","returncode":false}\n'):
            with self.subTest(frame=frame):
                slot = Slot("worker", WorkerOptions())
                slot.project = "test"
                slot.process = Mock()
                slot.process.stdout.readline.return_value = frame
                with patch.object(slot, "close") as close:
                    result = self.evaluate(slot, job("7\n"))
                self.assertEqual(result["reason"], "worker_lost")
                self.assertEqual(slot.completed, 0)
                close.assert_called_once_with(force=True)

    def test_native_slot_keeps_confirmed_cache_across_oom_and_reopens(self):
        cache = self.directory / "live"
        options = self.options(cache_dir=cache)
        with (patch.dict(os.environ, PID_TEST_WORKER_REQUEST="applyl0 0 1 2 5 2",
                         PID_TEST_WORKER_BOUNDARY="before_checkpoint"),
              closing(Slot("worker", options)) as slot):
            self.assertEqual(self.evaluate(slot, move(3, 4))["stdout"], "0 7\n")
            supervisor = slot.process.pid
            error = self.evaluate(slot, move(5, 2))
            self.assertEqual((error["returncode"], error["reason"]), (2, "oom"))
            self.assertIn("ran out of memory", error["stderr"])
            self.assertEqual(slot.process.pid, supervisor)
            self.assertEqual(self.evaluate(slot, move(9, 4))["stdout"], "0 13\n")
        checkpoint, = cache.glob("*.sqlite")
        observed = Pool().load(checkpoint, programs=[7]).analyze(7).evaluate((3, 4), 90, stop_variable=0)
        self.assertEqual((observed.values, observed.first_zero, observed.terminated), ((0, 7), 1, True))
        with closing(Slot("worker", options)) as restored:
            self.assertEqual(self.evaluate(restored, move(9, 4))["stdout"], "0 13\n")

    def test_seed_shared_cache_through_legacy_sqlite(self):
        first_data = self.directory / "first"
        second_data = self.directory / "second"
        with closing(Slot("worker-a", self.options(cache_dir=first_data))) as first:
            self.assertEqual(self.evaluate(first, move(3, 4))["stdout"], "0 7\n")
        root = self.directory / "catalog"
        catalog = CacheCatalog(root)
        checkpoint, = first_data.glob("*.sqlite")
        digest = catalog.publish(checkpoint)
        options = self.options(cache_dir=second_data, cache_catalog=root, cache_seeds={"test": digest})
        with closing(Slot("worker-b", options)) as second:
            # PID 7 must already be cooked before this slot executes its first move.
            self.assertEqual(self.evaluate(second, job("17\n"))["stdout"], "17\n")
            seed, = second_data.glob("*.sqlite")
            loaded = Pool().load(seed, programs=[7])
            self.assertIn((7, Limits()), loaded._analyses)
            self.assertEqual(self.evaluate(second, move(9, 4))["stdout"], "0 13\n")

    def test_lease_is_renewed_during_project_switch_and_repair(self):
        for repairing in (False, True):
            with self.subTest(repairing=repairing):
                now = [100.]
                store = SQLiteStore(self.directory / f"lease-{repairing}.sqlite", clock=lambda: now[0])
                submitted = store.submit("test", None, job("7\n")["payload"])
                claimed = store.claim("worker", 1)
                workers = Workers(store, 1, "worker", WorkerOptions(lease_seconds=1, work_dir=self.directory))
                slot, = workers.slots
                self.addCleanup(slot.close)
                diagnostics = None
                if repairing and os.name != "nt":
                    # This peer may hit EPIPE when we deliberately close its reader.
                    diagnostics = TemporaryFile(dir=self.directory)
                    self.addCleanup(diagnostics.close)

                    def start_with_diagnostics(popen, command, **options):
                        options["stderr"] = diagnostics
                        return start_worker(popen, command, **options)

                    with patch("pid_service.runtime.start_worker", side_effect=start_with_diagnostics):
                        slot._start("test")
                else:
                    slot._start("test" if repairing else "old")
                if repairing:
                    slot.process.stdout.close()

                closing_slot, renewed = Event(), Event()

                def refresh():
                    ok = store.heartbeat(claimed["id"], claimed["attempt"], 1)
                    if ok and closing_slot.is_set():
                        renewed.set()
                    return ok

                close = slot.close

                def slow_close(*, force=False):
                    if not closing_slot.is_set():
                        now[0] = 100.75
                        closing_slot.set()
                        self.assertTrue(renewed.wait(native_timeout(5)), "lease was not renewed during close")
                        now[0] = 101.25
                    close(force=force)

                with patch.object(slot, "close", side_effect=slow_close):
                    workers._evaluate(slot, claimed, None, refresh)
                result = store.get("test", submitted["id"])
                detail = None
                if diagnostics is not None:
                    diagnostics.seek(0)
                    detail = diagnostics.read().decode("utf-8", errors="replace")
                self.assertEqual(result["state"], "failed" if repairing else "succeeded", detail)
                if repairing:
                    self.assertEqual(result["result"]["reason"], "worker_lost", detail)
                else:
                    self.assertEqual(result["result"]["stdout"], "7\n")

    def test_expired_startup_lease_skips_job_and_keeps_queue_reclaimable(self):
        now = [100.]
        store = SQLiteStore(self.directory / "expire.sqlite", clock=lambda: now[0])
        submitted = store.submit("test", None, job("7\n")["payload"])
        claimed = store.claim("worker", 4)
        workers = Workers(store, 1, "worker", WorkerOptions(lease_seconds=4, work_dir=self.directory))
        workers.on_finished = Mock()
        slot, = workers.slots
        self.addCleanup(slot.close)
        start = slot._start

        def lose_lease(project):
            start(project)
            now[0] = 104.
            # A process exists, but stdin must only be used to execute
            # if the post-start lease check accepts this attempt.
            self.assertIsNotNone(slot.process)

        with patch.object(slot, "_start", side_effect=lose_lease), patch("pid_service.runtime.encode") as encode:
            workers._evaluate(slot, claimed, "shape", lambda: store.heartbeat(
                claimed["id"], claimed["attempt"], 4))
            encode.assert_not_called()
        workers.on_finished.assert_not_called()
        self.assertFalse(slot.shapes)
        reclaimed = store.claim("replacement", 4)
        self.assertEqual(reclaimed["id"], submitted["id"])
        self.assertNotEqual(reclaimed["attempt"], claimed["attempt"])

    def test_expired_finish_leaves_affinity_and_publication_untouched(self):
        now = [100.]
        store = SQLiteStore(self.directory / "finish.sqlite", clock=lambda: now[0])
        store.submit("test", None, job("7\n")["payload"])
        claimed = store.claim("worker", 1)
        workers = Workers(store, 1, "worker", WorkerOptions(lease_seconds=1))
        workers.on_finished = Mock()
        slot, = workers.slots
        now[0] = 101.
        result = {"stdout": "7\n", "stderr": "", "returncode": 0}
        with patch.object(slot, "execute", return_value=result), patch.object(slot, "remember") as remember:
            workers._evaluate(slot, claimed, "shape", lambda: True)
            remember.assert_not_called()
        workers.on_finished.assert_not_called()

    def test_late_revocation_fences_result_and_preserves_gmp_learning(self):
        now = [100.]
        cache, queue = self.directory / "cache", self.directory / "queue.sqlite"
        store = SQLiteStore(queue, clock=lambda: now[0])
        submitted = store.submit("test", None, move(5, 2)["payload"])
        attempt = store.claim("old", 1)
        options = WorkerOptions(gmp=self.native(), work_dir=self.directory, cache_dir=cache,
                                job_timeout=native_timeout(8), ipc_timeout=native_timeout(6),
                                lease_seconds=1, checkpoint_every=16)
        workers = Workers(store, 1, "worker", options)
        workers.on_finished = Mock()
        slot, = workers.slots
        self.addCleanup(slot.close)
        self.assertEqual(self.evaluate(slot, move(3, 4))["stdout"], "0 7\n")
        checkpoint = slot._checkpoint_path("test")
        self.assertFalse(checkpoint.exists())
        response_seen, lease_replaced = Event(), Event()
        durable = {"stdout": "confirmed by replacement\n", "stderr": "", "returncode": 0}
        errors = []

        def trace(name, **details):
            if name == "slot.pipe":
                response_seen.set()
                self.assertTrue(lease_replaced.wait(5))

        def refresh():
            if not response_seen.is_set():
                return True
            try:
                now[0] = 101.
                replacement = store.claim("replacement", 1)
                self.assertEqual(replacement["id"], submitted["id"])
                self.assertNotEqual(replacement["attempt"], attempt["attempt"])
                self.assertTrue(store.finish(replacement["id"], replacement["attempt"], "succeeded", durable))
                return store.heartbeat(attempt["id"], attempt["attempt"], 1)
            except Exception as error:
                errors.append(error)
                return False
            finally:
                lease_replaced.set()

        with (patch.object(runtime, "TRACE", SimpleNamespace(event=trace)),
              patch.object(runtime, "trace_identifier", return_value=None)):
            workers._evaluate(slot, attempt, "shape", refresh)
        self.assertEqual(errors, [])
        workers.on_finished.assert_not_called()
        self.assertIsNone(slot.process)
        self.assertEqual(SQLiteStore(queue).get("test", submitted["id"])["result"], durable)
        self.assertTrue(checkpoint.is_file())
        learned = Pool().load(checkpoint, programs=[7])
        self.assertEqual(learned.analyze(7).apply((6, 4), 1), (0, 10))

    def test_blocked_heartbeat_does_not_delay_stop_or_job_deadline(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                slot = Slot("held", WorkerOptions(lease_seconds=.4, job_timeout=2 if cancelled else .25))
                slot.project, slot.process, slot.scratch = "test", Mock(), Mock()
                stop, renewing, release, killed = Event(), Event(), Event(), Event()
                slot.release = killed.set

                def refresh():
                    renewing.set()
                    self.assertTrue(release.wait(5))
                    return True

                def read(_):
                    killed.wait(5)
                    return b""

                slot.process.stdout.readline.side_effect = read
                answers = []
                runner = Thread(target=lambda: answers.append(slot.execute(job("7"), refresh, stop)))
                runner.start()
                try:
                    self.assertTrue(renewing.wait(2))
                    if cancelled:
                        stop.set()
                    self.assertTrue(killed.wait(1), "worker was still running behind the database call")
                    self.assertTrue(runner.is_alive(), "attempt returned with a live heartbeat")
                finally:
                    release.set()
                    killed.set()
                    runner.join(4)
                self.assertFalse(runner.is_alive())
                self.assertEqual(len(answers), 1)
                self.assertEqual(answers[0] if cancelled else answers[0]["reason"],
                                 None if cancelled else "timeout")

    def test_startup_fence_uses_one_renewer_and_checks_after_launch(self):
        slot = Slot("cold", WorkerOptions(lease_seconds=.4, job_timeout=3))
        first, launched, second = Event(), Event(), Event()
        release_first, release_second = Event(), Event()
        process = Mock()
        process.stdout.readline.return_value = b'{"stdout":"7","stderr":"","returncode":0}\n'
        slot.release = Mock()

        def start(project):
            self.assertTrue(first.wait(2))
            slot.project, slot.process, slot.scratch = project, process, Mock()
            launched.set()

        def refresh():
            if not first.is_set():
                first.set()
                return release_first.wait(3)
            second.set()
            return release_second.wait(3)

        results = []
        with patch.object(slot, "_start", side_effect=start):
            runner = Thread(target=lambda: results.append(slot.execute(job("7"), refresh, Event())))
            runner.start()
            try:
                self.assertTrue(launched.wait(2))
                self.assertFalse(second.wait(.15), "two heartbeats overlapped")
                release_first.set()
                self.assertTrue(second.wait(2))
                process.stdin.write.assert_not_called()
            finally:
                release_first.set()
                release_second.set()
                runner.join(4)
                slot.close()
        self.assertFalse(runner.is_alive())
        self.assertEqual(results, [{"stdout": "7", "stderr": "", "returncode": 0}])

    def test_startup_error_identifies_the_slot_in_the_service_log(self):
        workers = Workers(Mock(), 1, "test-worker", WorkerOptions())
        slot, = workers.slots
        with (patch.object(slot, "_start", side_effect=OSError("work directory unavailable")),
              self.assertLogs(level="ERROR") as logs):
            workers._evaluate(slot, dict(job("7"), id="job", attempt="attempt"), None, lambda: True)
        self.assertIn("test-worker-0", logs.output[0])
        self.assertIn("work directory unavailable", logs.output[0])
        result = workers.queue.finish.call_args.args[3]
        self.assertEqual(result["reason"], "worker_lost")
        self.assertNotIn("work directory", result["stderr"])

    def test_stderr_forwarder_releases_pipe_at_eof_and_on_read_failure(self):
        for error in (None, OSError("stream lost")):
            stream = Mock()
            stream.__enter__ = Mock(return_value=stream)
            stream.__exit__ = Mock(return_value=False)
            stream.read1.side_effect = error
            stream.read1.return_value = b""
            _forward_stderr(stream)
            stream.__exit__.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows Job Objects required")
    def test_configured_memory_limit_is_per_process(self):
        from pid_worker import _own_worker_windows

        code = (
            "import subprocess, sys\n"
            "sys.stdin.buffer.read(1)\n"
            "size = int(sys.argv[1])\n"
            "try:\n"
            "    block = bytearray(size << 20)\n"
            "except MemoryError:\n"
            "    sys.exit(71)\n"
            "if size == 55:\n"
            "    subprocess.run([sys.executable, '-B', '-c', 'block = bytearray(55 << 20)'],"
            " check=True, timeout=10)\n"
        )
        for size, status in ((55, 0), (95, 71)):
            with start_worker(subprocess.Popen, [sys.executable, "-B", "-c", code, str(size)],
                              stdin=subprocess.PIPE) as parent:
                release = _own_worker_windows(parent.pid, 80 << 20)
                try:
                    parent.communicate(b"!", timeout=native_timeout(15))
                    self.assertEqual(parent.returncode, status)
                finally:
                    release()

    def test_queue_backup_restores_confirmed_result_and_reclaims_expired_lease(self):
        live = self.directory / "queue.sqlite"
        snapshot = self.directory / "snapshot.sqlite"
        store = SQLiteStore(live, clock=lambda: 100)
        done = store.submit("test", "completed", job("7\n")["payload"])
        current = store.claim("old", 5)
        copied_result = {"stdout": "7\n", "stderr": "", "returncode": 0}
        self.assertTrue(store.finish(current["id"], current["attempt"], "succeeded", copied_result))
        pending = store.submit("test", "pending", job("9\n")["payload"])
        running = store.claim("old", 5)
        self.assertEqual(backup_queue(live, snapshot), snapshot)
        restored = SQLiteStore(snapshot, clock=lambda: 106)
        self.assertEqual(restored.get("test", done["id"])["result"], copied_result)
        self.assertEqual(restored.submit("test", "completed", done["payload"])["id"], done["id"])
        next_attempt = restored.claim("replacement", 5)
        self.assertEqual(next_attempt["id"], pending["id"])
        self.assertNotEqual(next_attempt["attempt"], running["attempt"])
        self.assertFalse(restored.finish(pending["id"], running["attempt"], "succeeded", copied_result))


if __name__ == "__main__":
    unittest.main()
