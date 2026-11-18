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
from threading import Event
import unittest
from unittest.mock import Mock, patch

from d0 import Pool
from native_test_paths import BUILD, native_executable, native_timeout
from pid import Limits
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
